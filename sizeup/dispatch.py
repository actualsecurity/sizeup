"""Parse a transcribed dispatch page into structured fields.

    "Port Chester Fire Department, respond to an activated fire alarm. 209 West Chester
     Avenue, cross of Pearl Street, Port Chester. Time out 1432."
  -> departments ["Port Chester FD"], type "Fire alarm" (category fire), location text
     "209 West Chester Avenue", cross street "Pearl Street", time out "14:32"

A location qualifier said in front of the place ("across from 40 Example Avenue", "in front of the Sample Market": the CAD's
Settings > Lists > Location qualifiers, as said) is its own field (qualifier: the list's code), never part of the street
or the place.

The cross streets are the next two streets after the address; a street said with the address's own house number in
front ("47 Sample Avenue ... 47 Model Avenue": the page read again, misheard) is never one.

A rig asked for by its kind ("Port Chester, your Rescue": by_kind) and, with it, the other town the call is in ("...
Sampletown 40 Example Road": town, mutual aid) are their own fields; rejoin() puts back a house number said twice and
run together with digits lost ("3003 000"), only when the map has exactly one such number on that street.

The incident vocabulary is a first guess at 60 Control phrasing; it is meant to be tuned on
real captured pages (docs/PLAN.md). Unknown types are kept as "Unknown" with the raw text:
the display never invents a type.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from sizeup.geo.normalize import STREET_TYPES, street_key
from sizeup.geo import houserange

# (display type, category, phrases). First match wins, so specific before generic.
INCIDENT_TYPES: list[tuple[str, str, tuple[str, ...]]] = [
    # The airport's alert levels (#87: an Alert 2 or 3 brings Port Chester): the level is read again by
    # sizeup/cad/airport.py when the page becomes an event.
    ("Airport alert", "fire", ("alert 1", "alert one", "alert 2", "alert two", "alert 3", "alert three", "alert level",
                               "airport alert", "airport incident", "full emergency", "local standby", "aircraft accident",
                               "aircraft emergency", "inbound with an emergency", "declared an emergency", "emergency landing",
                               "aircraft crash", "plane crash", "aircraft down", "plane down", "aircraft in the water",
                               "plane in the water", "runway excursion", "off the runway", "disabled aircraft")),
    ("Working fire", "fire", ("10 75", "ten seventy five", "1075", "working fire", "working structure fire")),
    ("Structure fire", "fire", ("structure fire", "house fire", "building fire", "fire in a building",
                                "apartment fire", "commercial fire", "reported structure", "fire in the building")),
    ("Car fire", "fire", ("car fire", "vehicle fire", "auto fire", "truck fire")),
    ("Brush fire", "fire", ("brush fire", "grass fire", "mulch fire", "outside fire", "dumpster fire",
                            "rubbish fire", "garbage fire")),
    # A CO detector said with the words of a fire alarm's ("carbon monoxide smoke detector activation", #365): before
    # "Fire alarm". A plural ("smoke and carbon monoxide detectors sounding") is still a fire alarm's
    ("CO alarm", "hazard", ("carbon monoxide smoke detector", "carbon monoxide detector", "co detector activation",
                            "c o detector activation", "residential co", "commercial co")),
    ("Fire alarm", "fire", ("activated fire alarm", "fire alarm", "automatic alarm", "alarm activation",
                            "commercial alarm", "residential alarm", "commercial line",  # ASR of "commercial alarm"
                            "smoke detector", "smoke alarm", "pull station", "water flow alarm", "waterflow")),
    ("CO alarm", "hazard", ("carbon monoxide", "co alarm", "c o alarm", "co detector", "c o detector")),
    # "inside order gas" (60 Control 2026-10-15, #176): STT hears "odor of gas" as "order gas", "order of gas"
    ("Gas leak", "hazard", ("gas leak", "odor of gas", "smell of gas", "natural gas", "gas condition",
                            "propane", "odor gas", "order of gas", "order gas", "odor of natural gas", "gas odor",
                            "smell gas", "odors of gas", "orders of gas")),
    ("Smoke / odor", "fire", ("smoke condition", "odor of smoke", "smell of smoke", "odor investigation",
                              "smoke in the building", "smoke investigation")),
    ("Wires down", "hazard", ("wires down", "wire down", "transformer fire", "transformer", "pole fire",
                              "arcing wires", "electrical fire", "electrical odor")),
    ("MVA", "rescue", ("mva", "m v a", "motor vehicle accident", "motor vehicle collision", "car accident",
                       "auto accident", "vehicle accident", "rollover", "pin job", "entrapment")),
    ("Water condition", "service", ("water condition", "water leak", "flooding", "flooded basement",
                                    "water in the basement", "pumping", "water problem")),
    ("Elevator", "rescue", ("elevator", "stuck in an elevator", "elevator emergency")),
    ("Rescue", "rescue", ("rescue", "water rescue", "ice rescue", "confined space", "trench")),
    ("Hazmat", "hazard", ("hazmat", "haz mat", "hazardous materials", "fuel spill", "spill")),
    ("Lockout", "service", ("lockout", "lock out", "child locked", "locked in a vehicle")),
    ("EMS assist", "ems", ("ems", "e m s", "medical", "ambulance", "lift assist", "cardiac", "unconscious",
                           "difficulty breathing", "fall victim", "assist ems", "medical emergency")),
    ("Investigation", "service", ("investigation", "investigate", "check on", "unknown odor")),
    ("Mutual aid", "service", ("mutual aid", "standby", "stand by", "cover assignment", "fast team", "rit")),
]

DEPARTMENTS = {
    "Port Chester FD": ("port chester fire", "port chester fire department", "port chester department"),
    "Rye Brook FD": ("rye brook fire", "rye brook fire department", "rye brook"),
}

RESPOND = re.compile(r"\b(respond(?:ing)? to|for (?:an?|the)|report(?:ed|s)? of|reporting)\b", re.I)
TIME_OUT = re.compile(r"\btime\s*(?:out)?\s*(?:is\s*)?(\d{1,2})[:\s]?(\d{2})\b", re.I)
WORD_NUM = {"zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
            "six": "6", "seven": "7", "eight": "8", "nine": "9"}

# "CO" as speech-to-text hears it on a page ("a residential seal on", "see oh alarm"): only beside the words a CO call
# is said with (CO_HEARD_AFTER / CO_HEARD_BEFORE), so a seal or a "see" anywhere else stays as heard. heard_co().
CO_SAID = r"(?:seal\s+on|sealon|see\s+oh|sea\s+oh|c\s+oh|seal\s+o|ceo)"
CO_HEARD_AFTER = re.compile(rf"\b(residential|residence|commercial)\s+{CO_SAID}\b"
                            r"(?!\s+(?:the|a|an|of|on|to|door|doors|window|windows|roof|tank)\b)")
CO_HEARD_BEFORE = re.compile(rf"\b{CO_SAID}\s+(alarm|alarms|detector|detectors|activation|condition)\b")


# "Number four, Sample Drive": a house number said after "number", a comma (or the number again) before the street.
# Read only where a new thing is said: at the start, after a sentence or clause end, or after "to" / "at" / "for".
# "number" after any other word numbers that word ("pole number four", "Engine company number four")
_HOUSE = rf"(?:\d{{1,5}}|{'|'.join(WORD_NUM)})"
_RIG_WORD = r"(?:engine|ladder|tower|rescue|squad|truck|battalion|car|chief|ambulance|medic|utility|tanker|brush|unit)s?"
_NUMBERED = (rf"(?:{_RIG_WORD}|poles?|alarms?|box(?:es)?|buildings?|hydrants?|company|companies|stations?|firehouses?|"
             r"exits?|apartments?)")
# a clause that ends in one of those, or in its number or numbers ("engine number one, number four"): after a comma,
# the number is still its
_CLAUSE_NUMBERED = re.compile(rf"\b{_NUMBERED}(?: (?:(?:number|and) )?{_HOUSE},?)*,$")
_NUMBER_SAID = (
    r"(?:^|(?<=[.,;] )|(?<=\bto )|(?<=\bat )|(?<=\bfor ))"
    rf"number (?P<n>{_HOUSE})(?:[,.]? (?:number )?(?P=n)\b)*,? "
    rf"(?=(?:(?!(?:and|at|between|cross|for|on|respond|responding|to|number|{_RIG_WORD})\b)[a-z]+ ){{1,4}}?(?:%s)\b)")


def _numbered_house(text: str) -> str:
    """A normalised page's text with "number four, sample drive" as "4 sample drive" (_NUMBER_SAID)."""
    def say(m: re.Match) -> str:
        if _CLAUSE_NUMBERED.search(m.string[:m.start()].rstrip()):
            return m[0]
        return f"{WORD_NUM.get(m['n'], m['n'])} "
    return _number_said().sub(say, text)


@lru_cache(maxsize=1)
def _number_said() -> re.Pattern:
    return re.compile(_NUMBER_SAID.replace("%s", SUFFIX))          # (SUFFIX is made below)


# wires or what carries them, named: "electrical fire" is theirs, else a fire in a building
_WIRES_NAMED = re.compile(r"\b(?:wires?|power lines?|pole|transformer|manhole|vault|meter outside|car|vehicle|"
                          r"auto|truck|bus|van)\b")


def electrical_fire_as(text: str, words: str) -> str:
    """A normalised page's text with "electrical fire" said as `words`, unless it names wires, a pole, a transformer
    (a manhole, a vault, the meter outside, or a vehicle): then as it is. "No electrical fire" is none."""
    text = re.sub(r"\bno electrical fire\b", " ", text)
    if _WIRES_NAMED.search(UNIT.sub(" , ", text)):
        return text
    return re.sub(r"\belectrical fire\b", words, text)


def _landing_number(text: str) -> str:
    """"one sample landing" -> "1 sample landing" (a house number said as a word, before that street)."""
    return re.sub(rf"\b({'|'.join(WORD_NUM)})\s+(?={LANDING}\b)", lambda m: WORD_NUM[m.group(1)] + " ", text)


def heard_co(text: str) -> str:
    """A page's (normalised, lower case) text with "CO" put back where speech-to-text wrote it as words: "a residential
    seal on" -> "a residential co", "see oh alarm" -> "co alarm". Anything else as it is."""
    t = CO_HEARD_AFTER.sub(r"\1 co", text or "")
    return CO_HEARD_BEFORE.sub(r"co \1", t)


# Apparatus as dispatched: "Engine 25", "Tower Ladder 2", "Rescue 40", chiefs "2391".
UNIT = re.compile(r"\b(tower ladder|engine|ladder|tower|rescue|squad|truck|battalion|car|chief|"
                  r"ambulance|medic|utility|tanker|brush)\s+(\d{1,4})\b")
# Medical / fire priority dispatch codes as spoken: "30 Alpha 5", "69 Delta 6", "10 C 2".
EMD = re.compile(r"\b(\d{1,2})\s+(alpha|bravo|charlie|delta|echo|omega)\s*(\d{1,2})?\b")
# MPDS chief complaints (protocols 1-33).
MPDS = {1: "Abdominal pain", 2: "Allergic reaction", 3: "Animal bite", 4: "Assault", 5: "Back pain",
        6: "Breathing problem", 7: "Burns", 8: "CO / inhalation", 9: "Cardiac arrest", 10: "Chest pain",
        11: "Choking", 12: "Seizure", 13: "Diabetic", 14: "Drowning", 15: "Electrocution",
        16: "Eye problem", 17: "Fall", 18: "Headache", 19: "Heart problem", 20: "Heat / cold exposure",
        21: "Hemorrhage", 22: "Entrapment", 23: "Overdose / poisoning", 24: "Pregnancy / childbirth",
        25: "Psychiatric", 26: "Sick person", 27: "Stab / gunshot", 28: "Stroke", 29: "MVA",
        30: "Traumatic injury", 31: "Unconscious / fainting", 32: "Unknown problem", 33: "Transfer"}
_TYPES = ("street|st|avenue|ave|road|rd|drive|dr|lane|ln|place|pl|court|ct|boulevard|blvd|terrace|parkway|pkwy|way|"
          "circle|highway|turnpike|plaza|square|path|crescent|close|walk|trail|run|post road|ridge|hill|heights|"
          "extension|expressway|thruway")
# ... and the other ways one is written, as the gazetteer's reader knows them (sizeup/geo/normalize.py STREET_TYPES),
# but those that are words of ordinary radio talk ("av" block, "sq" feet, "the hwy", "route", "green", "mount")
_WRITTEN = {"ter", "cir", "cres", "trl", "plz", "tpke", "expy", "mews"}
_SHORT = "|".join(sorted(w for w in STREET_TYPES if STREET_TYPES[w] in _WRITTEN))
SUFFIX = rf"(?:{_TYPES}|{_SHORT})"
# A type word inside a street's own name ("Sample Ridge Drive", "Terrace Avenue", "Sample Hill Road"): the name runs
# on to the type right after it. Where an address is read; SUFFIX alone where a type is taken off a name
_INNER = "ridge|hill|heights|path|terrace|circle|crescent|close|court|plaza|square|trail|parkway"
_LAST = "street|st|avenue|ave|road|rd|drive|dr|lane|ln|place|pl|court|ct|boulevard|blvd"
# ... or a closing one ("Sample Ridge Circle", "Sample Hill Close": never "close to the school")
_CLOSING = "circle|cir|crescent|cres|plaza|plz|close(?!\\s+to\\b)"
# (a short form only after a word of a name: "80 ter" is no street)
_ENDS = rf"(?:(?:{_INNER})\s+(?=(?:{_LAST}|{_CLOSING})\b))?(?:{_TYPES}|(?<=[a-z]\s)(?:{_SHORT}))"
# The direction a street's name ends in ("Sample Road North"): only where the words end or go on to something else
# ("north of", "south main street", "southbound", "north side" and the next sentence are no part of the name; a stop
# set off by a space is where parse() blanked words like "north side of"), and never
# on a highway, where it is the way of travel
_POST = (r"(?:(?<!way)(?<!pike)(?<!hwy)(?<!expy)\s+(?:north|south|east|west)\b(?=[.,;:]|$|"
         r"\s+(?:apartment|apt|unit|suite|floor|cross|between|corner|off|near|for|time|port chester|rye brook)\b|"
         r"\s+\1\b))?")            # (\1: ADDRESS's house number, the address read again)
# (a house-number range, "14-16": _norm wrote it so; sizeup/geo/houserange.py)
# "Sample Landing" is a street; an aircraft's landing is not. After a house number only, with a word or two of a name
_NOT_NAME = (r"(?:emergency|forced|crash|hard|rough|safe|gear|aircraft|plane|jet|helicopter|chopper|engines?|unit|units|"
             r"make|makes|making|made|attempting|on|at|of|a|an|the|for|in|after|before|upon|is|was|and|with|to|its|"
             r"their|his|floor|stairs?|stairwell|flight|until|priority|expected|stat|medevac|minutes|souls|"
             r"clear|cleared|clearance|cle|final|full|stop|requesting|patrol|approach|runway|story|storey|building)")
LANDING = rf"(?:(?!{_NOT_NAME}\b)[a-z]+\s+){{1,2}}?landing(?!\s+(?:gear|zone|strip|area|pattern|light)s?\b)"
# Streets whose names end in no type word: after a house number only, like a landing
_ALONE = "broadway|crossway"                                   # a name by itself ("40 Broadway", "The Crossway")
_NAMED_ONLY = "hollow|bluff|roost|manor|pointe|oval|byway|driftway"
# what a number counts ("2 patients Broadway", "3 cars ..."): never a word of such a name
_COUNTED_NOUN = (r"(?:patients?|males?|females?|cars?|vehicles?|hours?|minutes?|years?|engines?|ladders?|units?|"
                 r"victims?|persons?|people|feet|foot|floors?)")
_NAME_WORD = rf"(?:(?!(?:{_NOT_NAME}|{_COUNTED_NOUN})\b)[a-z]+\s+)"
_UNTYPED = (rf"(?:the\s+)?{_NAME_WORD}?(?:{_ALONE})|{_NAME_WORD}{{1,2}}?(?:{_NAMED_ONLY})|the\s+pointe")
# (a typed street's words never run over one, unless a type follows: "Broadway Terrace")
_A_WORD = rf"(?:(?!(?:{_ALONE})\b(?!\s+{SUFFIX}\b))[a-z]+\s+)"
ADDRESS = re.compile(rf"\b(\d{{1,5}}(?:-\d{{1,5}})?[a-z]?)\s+({_A_WORD}{{0,4}}?{_ENDS}{_POST}|{LANDING}|{_UNTYPED})\b")
# "One Sample Landing": a house number said as one word (two or more in a row are _spoken_digits')
STREET = re.compile(rf"\b((?:[a-z]+\s+){{1,4}}?{_ENDS})\b")
STOP_WORDS = {"the", "a", "an", "and", "in", "at", "on", "of", "to", "for", "cross", "between", "corner",
              "respond", "responding", "report", "reported", "female", "male", "year", "old"}

# A bare number that is no engine: the dispatcher's own name ("60 Control, Port Chester ...": every page opens with it),
# also heard without its "Control" when the page opens with it ("60 to Port Chester", "60 0 Port Chester"), and an age.
# At the start it stays when more apparatus, another number or "respond" follows ("60, 63, Ladder 31").
NOT_ENGINES = re.compile(r"\b\d{1,2}(?:\s\d)?\s+(?:control|ctrl)\b|\b\d{1,3}\s+(?:year|yr|month|week|day)s?\s+old\b|"
                         r"^\W*60(?:\s0)?\b(?=[\s,.;:]+(?!and\b|respond|tower|engine|ladder|rescue|squad|truck|"
                         r"battalion|car\b|chief|ambulance|medic|utility|tanker|brush)[a-z])")


@dataclass
class Dispatch:
    text: str
    departments: list[str] = field(default_factory=list)
    incident_type: str = "Unknown"
    category: str = "unknown"      # fire | ems | rescue | hazard | service | unknown
    type_phrase: str = ""          # the words that set the type
    code: str = ""                 # priority dispatch code as heard, "30-A-5"
    units: list[str] = field(default_factory=list)   # "Engine 25"
    numbers: list[int] = field(default_factory=list)  # bare numbers in the unit list ("174, 175, Ladder 1")
    location: str = ""             # the address / place part, for the geocoder
    qualifier: str = ""            # where at it, as said in front of it ("across from"): its code ("ACROSS"), '' for none
    cross_street: str = ""
    time_out: str = ""             # "14:32"
    by_kind: list[list[str]] = field(default_factory=list)   # [our department, "rescue"]: rigs asked for by kind
    town: str = ""                 # another town the call is in (only beside by_kind): mutual aid from us

    def as_dict(self) -> dict:
        return dict(self.__dict__)


RANGE_DASH = "\u2012"     # a house-number range's dash while the text is normalised (every other "-" is a space)


def _norm(text: str) -> str:
    # a house-number range, written or said ("14-16", "14 to 16", "fourteen dash sixteen"): "14-16" (houserange)
    t = houserange.canonical(text.lower(), dash=RANGE_DASH).replace("-", " ")
    t = re.sub(r"\bc\.\s?o\.", " co ", t)                  # "C.O. detector": AWS's spelling of the acronym
    t = re.sub(rf"[^a-z0-9:.,; {RANGE_DASH}]+", " ", t).replace(RANGE_DASH, "-")
    return re.sub(r"\s+", " ", t).strip()


def _spoken_digits(text: str) -> str:
    """'time out one four three two' -> 'time out 1432'."""
    def join(m: re.Match) -> str:
        return "".join(WORD_NUM[w] for w in m.group(0).split())
    return re.sub(r"\b(?:(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)\s?){2,}\b",
                  lambda m: join(m) + " ", text, flags=re.I).strip()


# A house number the dispatcher said twice that speech-to-text ran together ("412, 412 Sample Road" heard as "412412
# Sample Road"): a number of six digits or more whose two halves are the same, three digits a half at least, before a
# word. Never a house number here (ADDRESS takes five digits at most: the address was lost, and the page matched on its
# street alone), so it is always the repeat. A four-digit doubling ("1717") may be a real number: it stays as heard and
# matching halves it (sizeup/cad/sources.py halved). "412 412" (two words) is parse()'s own repeat rule.
DOUBLED = re.compile(r"\b([1-9]\d{2,4})\1\b(?=[\s,.;:]+[A-Za-z])")


def undouble(text: str) -> str:
    """'412412 Sample Road' -> '412 Sample Road' (DOUBLED); anything else as it is. For a page's text only: parse()
    and the page locator (sizeup/geo/pagegeo.py locate_page) read it so."""
    return DOUBLED.sub(r"\1", text or "")


# -- a rig asked for by its kind -------------------------------------------------------------------------------------------

# Our departments' names right before "your", as speech-to-text writes them
ASKED = (("Port Chester", r"port ?chester|porchester|por chester|fort ?chester|for ?chester|4 chester"),
         ("Rye Brook", r"rye ?brook|ry ?brook"))
_YOUR = r"(?:your|you re|youre|you are)"
TOWNS_FILE = Path(__file__).resolve().parent.parent / "data" / "westchester_towns.txt"
# never "another town": our own, and "Rye" (Rye Brook with "Brook" lost; the Town of Rye holds our villages)
NOT_OTHER = {"port chester", "rye brook", "rye", "town of rye"}


@lru_cache(maxsize=1)
def _other_towns() -> dict[str, str]:
    """{a town as _norm writes it: as listed}, our own left out."""
    try:
        lines = TOWNS_FILE.read_text().splitlines()
    except OSError:
        return {}
    out = {_norm(x): x.strip() for x in lines if x.strip() and not x.startswith("#")}
    return {k: v for k, v in out.items() if k and k not in NOT_OTHER}


# A rig by kind: never one said with a number or "units" ("Tower Ladder 2" is that rig). An engine counts only as a
# request: "your engine(s) / engine company", or "one / two engine(s)" set apart as a unit by our name right before or
# after it ("respond", "we need" may stand between); "a / an engine" only when it is respond(ed), requested, needed or
# for mutual aid. "An engine smoking", "two engine aircraft", "one engine already on scene": none
_NUMWORD = (r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|"
            r"seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)")
_NOT_AFTER = rf"(?!\s+(?:\d|number\b|no\b|units?\b|compan|{_NUMWORD}\b))"
_ENGINE = rf"engines?(?: compan(?:y|ies))?\b{_NOT_AFTER}(?!\s+(?:fire|compartment|smoke|room|block)\b)"
_KIND = rf"(?:{_ENGINE}|(?:tower ladder|ladder|tower(?! ladder)|rescue|fast|f a s t|rit)\b{_NOT_AFTER})"
_KINDS = r"tower ladder|ladder|tower|engine|rescue|fast|f a s t|rit"
_COUNT = r"(?:one|won|1|two|2)"
_YOURS = rf"{_YOUR}(?: (?:one|1|first due|1st due|first))?"                  # "your one engine", "your first due engine"
# what may follow an engine asked for by count, or our name after it: the end, a stop, "to / for / respond", a number
_TOWN = "|".join(map(re.escape, sorted({*_other_towns(), *NOT_OTHER}, key=len, reverse=True)))
_OF = r"(?:the (?:town|village|city) of )?"
# never a request, a stop between or not: it says where an engine is or what it is doing
_NOT_ASKING = (r"(?![\s,]+(?:is )?(?:already|returning|in (?:service|quarters)|on fire|(?:on|at) (?:the )?(?:scene|location))"
               r"\b)")
# said of the engine: where it is to go, or that it is wanted
_SAID_OF = (rf"(?=\s+(?:mutual aid|for|respond|needed|requested|stand ?by)\b"
            rf"|\s+to (?:stand ?by|respond)\b"
            rf"|\s+(?:in|into|to|at) (?:\d|{_OF}(?:{_TOWN})\b|(?:[a-z]+ ){{1,4}}?{SUFFIX}\b)"
            rf"|\s+on (?:a|an|the) (?!scene\b|location\b)"
            rf"|\s+(?:{_TOWN})\b(?!\s+{SUFFIX}\b))")
_END = rf"{_NOT_ASKING}(?:(?=\s*(?:[.,;:!?]|$))|{_SAID_OF})"
_AFTER = rf"(?:{_END}|(?=\s+and (?:your|one|a)\b))"
_MORE = rf"(?:(?:\s*,)?(?: and)? (?:(?:{_YOUR}|one|a) )?{_KIND})*"
_SEND = r"(?:respond(?: with)?|we need|send(?: us)?)"
_NAMED = "|".join(f"(?P<d{i}>{heard})" for i, (_, heard) in enumerate(ASKED))
_ASKED_BY = rf"\b(?:{_NAMED})(?: (?:fire|department|dept|fd|village))*[\s,.:;]+"
_COUNTED = rf"{_COUNT} {_ENGINE}{_AFTER}"
BY_KIND = (
    # "Port Chester, your Rescue and Tower Ladder" / "Port Chester, one engine"
    re.compile(rf"{_ASKED_BY}(?:(?:{_SEND}|request(?:ing)?)[\s,]+(?={_YOUR} ))?(?P<kinds>{_YOURS} {_KIND}{_MORE})"),
    re.compile(rf"{_ASKED_BY}(?:{_SEND}[\s,]+)?(?P<kinds>{_COUNTED}{_MORE})"),
    # "Port Chester, an engine company mutual aid to Harrison" (a stop alone is not enough after "a / an")
    re.compile(rf"{_ASKED_BY}(?:{_SEND}[\s,]+)?(?P<kinds>an? engine compan(?:y|ies)\b{_NOT_ASKING}{_SAID_OF}{_MORE})"),
    # "Port Chester, respond an engine" / "Port Chester, an engine requested"
    re.compile(rf"{_ASKED_BY}{_SEND}[\s,]+(?P<kinds>an? {_ENGINE}{_AFTER}{_MORE})"),
    re.compile(rf"{_ASKED_BY}(?P<kinds>an? {_ENGINE})[\s,]+(?:is )?(?:requested|needed|to respond|respond|for mutual aid)\b"),
    # "... requesting an engine from Port Chester"
    re.compile(rf"\b(?:request(?:ing|s|ed)?|need(?:s|ing)?) (?P<kinds>(?:{_YOUR}|{_COUNT}|an?) {_ENGINE}) from (?:the )?"
               rf"(?:{_NAMED})\b"),
    # "One engine, Port Chester." as a sentence of its own, never "Harrison one engine, Port Chester your Rescue"
    re.compile(rf"(?:^|[.;!?])\s*(?:uh )?(?:{_SEND} )?(?P<kinds>{_COUNT} {_ENGINE})[\s,]+(?:{_NAMED})\b{_END}"
               rf"(?![\s,.:;]+(?:(?:fire|department)[\s,.:;]+)?(?:{_YOUR}|{_COUNT})\b)"),
)
# no name said: the page's own tones say whose (scope.kind_asked)
BY_TONES = re.compile(rf"\b(?:{_SEND}|requesting(?= {_YOUR} )) (?P<kinds>(?:{_YOURS}|{_COUNT}) {_ENGINE}{_AFTER})")
# "your engine 40 Sample Road": a number that is no rig on any board, before a street, is the address
_ENGINE_THEN = re.compile(rf"\b((?:your|you'?re|you are|{_COUNT}) engine) (\d+)(?=[\s,]+(?:[a-z]+\s+){{0,4}}?{SUFFIX}\b)",
                          re.I)
# "your <rig>" after our name, a numbered one too: said after a full department page, it takes nothing off
YOUR_RIG = re.compile(rf"{_ASKED_BY}{_YOURS} (?:{_KINDS})\b")
LISTS_FILE = Path(__file__).resolve().parent.parent / "data" / "cad_lists.json"
# A page that asks for a whole department anywhere is never narrowed by a kind ("full response with your Rescue first")
WHOLE = re.compile(r"\bfull\b|\bgeneral alarm\b|\ball hands\b|\ball companies\b|\bdepartment response\b|"
                   r"\ball (?:units|apparatus)\s*,?\s*(?:please )?respond\b")
KIND_NAMES = {"f a s t": "fast", "rit": "fast"}


@lru_cache(maxsize=1)
def _our_engines() -> frozenset:
    """The numbers of our departments' engines (the data file's "full_department")."""
    try:
        blocks = json.loads(LISTS_FILE.read_text())["full_department"].values()
        codes = [c for b in blocks for c in [*b.get("always", []), *b.get("spare_for_engines", []),
                                             *(x for pair in b.get("pairs", []) for x in pair)]]
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return frozenset()
    return frozenset(c[1:] for c in codes if re.fullmatch(r"E\d+", str(c)))


def engine_address(text: str) -> str:
    """text with a comma before a house number that reads as an engine's: "your engine 40 Sample Road", a number that is
    none of our departments' engines before a street, on a page asking us for one."""
    ours = _our_engines()
    if not ours or not _ENGINE_THEN.search(text):
        return text
    out = _ENGINE_THEN.sub(lambda m: m[0] if m[2] in ours else f"{m[1]}, {m[2]}", text)
    return out if by_kind(_norm(out)) else text


def by_kind(t: str) -> list[list[str]]:
    """[department, kind] for each rig a normalised page asks one of ours for by its kind; none when it asks for a whole
    department."""
    if WHOLE.search(t):
        return []
    out: list[list[str]] = []
    for m in (m for p in BY_KIND for m in p.finditer(t)):
        dept = next(name for i, (name, _) in enumerate(ASKED) if m.group(f"d{i}"))
        kinds = [KIND_NAMES.get(k, k) for k in re.findall(_KINDS, m.group("kinds"))]
        for k in kinds:
            if [dept, k] not in out:
                out.append([dept, k])
    if not out and (m := BY_TONES.search(t)):
        out.append(["", "engine"])
    return out


@lru_cache(maxsize=1)
def _town_said() -> tuple[re.Pattern, re.Pattern] | None:
    towns = _other_towns()
    if not towns:
        return None
    alts = "|".join(map(re.escape, sorted(towns, key=len, reverse=True)))
    return (re.compile(rf"\b({alts})\b[\s,.]+(?:\d+(?:-\d+)?[\s,.]+){{1,3}}(?:[a-z]+\s+){{0,3}}?{SUFFIX}\b"),
            re.compile(rf"\bin (?:the (?:town|village|city) of )?({alts})\b(?=\s*(?:[.,;]|$|on an?\b|for\b|mutual\b|\d))"))


_local_streets: frozenset = frozenset()


def set_local_streets(names) -> None:
    """The street names of our own towns (the gazetteer's): a town of the same name needs saying outright."""
    global _local_streets
    _local_streets = frozenset(_norm(re.sub(rf"(?i)\s+{SUFFIX}\s*$", "", n)) for n in names)


def _our_street_names() -> frozenset:
    return _local_streets


def other_town(t: str) -> str:
    """The one other town a normalised page says the call is in: "in <town>", or right before its house number and
    street; '' for none, or two different ones. Before a number, a town that is also a street of ours, or said after
    "to" ("to Purchase 100 Sample Road"), counts only with its own department named on the page."""
    pats = _town_said()
    if pats is None:
        return ""
    before_number, in_town = pats
    crossed = re.compile(r"\b(?:cross(?: street)? of|between(?:(?: [a-z]+){0,4} and)?|off(?: of)?)(?: the)? $")
    found = {m.group(1) for m in in_town.finditer(t) if not crossed.search(t[:m.start(1)])}
    for m in before_number.finditer(t):
        town = m.group(1)
        if crossed.search(t[:m.start()]):
            continue
        doubtful = town in _our_street_names() or re.search(r"\bto(?: the)? $", t[:m.start()])
        if not doubtful or re.search(rf"\b{re.escape(town)}(?: (?:fire|department|dept|fd))*[\s,.:;]+"
                                     rf"(?:{_YOUR}|{_COUNT}) (?:{_KINDS})\b", t):
            found.add(town)
    found = {_other_towns()[x] for x in found}
    if "West Harrison" in found:                 # a part of Harrison
        found = (found - {"West Harrison"}) | {"Harrison"}
    return found.pop() if len(found) == 1 else ""


# -- a house number said twice and run together ----------------------------------------------------------------------------

NUMBER_RUN = re.compile(rf"(?<![\w.:/#-])(?<!\d,)\d{{1,8}}(?:(?:\s*[,-]\s*|\s+)\d{{1,8}}){{0,3}}"
                        rf"(?=[\s,]+((?:[a-z]+\s+){{0,4}}?{SUFFIX})\b)", re.I)


def _twice(s: str) -> str:
    n = len(s) // 2
    return s[:n] if n and len(s) % 2 == 0 and s[:n] == s[n:] and s[0] != "0" else ""


def number_candidates(groups: list[str]) -> list[str]:
    """The house numbers a run of digit groups before a street may be, said twice: its halves when they agree, and, when
    the run ends in zeros that are no number of their own ("3003 000", "303,000", "3003-00"), a round number said twice
    with up to two of its zeros lost. A run that is a number as it stands (one group of five digits or fewer, or a last
    group not starting with 0: "Engine 30, 3000 ...") has none."""
    s = "".join(groups)
    if not (6 <= len(s) <= 10 if len(groups) == 1 else 4 <= len(s) <= 10 and groups[-1].startswith("0")):
        return []
    exact = _twice(s)
    if exact and len(groups) == 2 and groups[0] == groups[1]:
        return [exact]
    out = [exact] if exact else []
    if len(groups) > 1:
        grown = {s}
        for _ in range(2):
            grown = {x[:i] + "0" + x[i:] for x in grown for i in range(1, len(x) + 1)}
            out += sorted(n for n in map(_twice, grown) if len(n) >= 3 and n.endswith("0") and n not in out)
    return [n for n in dict.fromkeys(out) if len(n) <= 5]


def _runs(text: str):
    """(start of the run's last part that may be a doubled number, its end, the candidates, the street's words)."""
    for m in NUMBER_RUN.finditer(text or ""):
        parts = list(re.finditer(r"\d+", m.group(0)))
        for i, first in enumerate(parts):
            got = number_candidates([x.group(0) for x in parts[i:]])
            if got:
                yield m.start() + first.start(), m.end(), got, " ".join(m.group(1).split())
                break


def rejoin(text: str, exists) -> str:
    """text with a run-together house number (number_candidates) as the one it was. For a page with a rig by kind or
    another town only; else, and whenever it is less than certain, as it was. Certain: the digits as heard are no
    number on that street, one candidate is (exists(number, street words)), and the page says it again in a form that
    agrees. "1,001" is a thousand and one, never a doubling."""
    t = _norm(text or "")
    if not (by_kind(t) or other_town(t)):
        return text
    said: dict[str, list] = {}                                    # street -> what each mention may be
    for m in NUMBER_RUN.finditer(text):
        groups = re.findall(r"\d+", m.group(0))
        said.setdefault(" ".join(m.group(1).lower().split()), []).append(set(number_candidates(groups)) or {groups[-1]})
    out, at = [], 0
    for start, end, got, street in _runs(text):
        heard = text[start:end]
        if re.fullmatch(r"\d,\d{3}", heard) or exists(int("".join(re.findall(r"\d", heard))), street):
            continue
        hits = [n for n in got if exists(int(n), street)]
        if len(hits) == 1 and sum(hits[0] in x for x in said.get(street.lower(), [])) > 1:
            out += [text[at:start], hits[0]]
            at = end
    return "".join(out) + text[at:] if out else text


def doubled_candidates(text: str) -> set[str]:
    """Every number a run-together one in the text may be."""
    return {n for _s, _e, got, _street in _runs(text or "") for n in got}


def _clean_street(s: str) -> str:
    words = s.split()
    # right after the house number, "old" and "cross" may be the street's own word ("Old Sample Road", "Cross Street")
    if len(words) > 1 and (words[0] == "old" and words[1] not in STOP_WORDS
                           or words[0] == "cross" and len(words) == 2 and words[1] in _LAST.split("|")):
        return " ".join(words)
    while words and words[0] in STOP_WORDS:
        words.pop(0)
    return " ".join(words)


# The stop words that end whatever came before a road's name (#365): "co alarm between sample avenue" is Sample Avenue.
# "old" is often a road's own first word (and "year" / "male" / "female" never come before one)
ROAD_CUT = STOP_WORDS - {"old", "year", "female", "male"}


def _road(s: str, type_phrase: str = "") -> str:
    """A road as the pattern caught it, without the words before it that aren't its name: everything up to the last
    stop word, or to the end of this page's own type phrase where it stands whole ("co alarm example terrace"). Never
    a word of a road's own name that only looks like a call type ("Gas House Lane", "Smoke Rise Road"). '' when only
    the suffix is left."""
    words = s.split()
    cut = max((i for i, w in enumerate(words[:-1]) if w in ROAD_CUT), default=-1)
    tp = type_phrase.split()
    if tp:
        for i in range(len(words) - len(tp)):
            if words[i:i + len(tp)] == tp:
                cut = max(cut, i + len(tp) - 1)
    rest = words[cut + 1:]
    return " ".join(rest) if len(rest) >= 2 else ""


# A highway location by its mile marker or exit: a feed's "I-999 SB MM 5.7" (or a route, a direction and a decimal
# marker: "I999 SB 5.7"), "I-999 NB EXIT 4", a page's "I 999 southbound mile marker 5.7" (speech-to-text: "mild
# marker", "mile mark") or "Sample Parkway north at exit 4". highway() -> MilePlace; the place is the marker (or the
# exit: same_marker): one route, the same marker to the tenth (or the same exit), the same direction when both say
# one. A town (mutual aid on the same road in another town is the same place) or a name around it never matter, and a
# number after "exit" is never a house number (EXIT_NUMBER). Route names: the place search's own (sizeup/geo/places.py
# ROUTE_ALIASES, the roads it knows by name or bare number: one road however it is said), else "I-N", "US-N", "NY-N",
# "CR N", "Route N" (a "Route N" the place search doesn't know stays its own road: never taken for US-N or NY-N), or a
# named road's own words ("Sample Pkwy"; the words of a call type before it are not its name).
NUMBERED = re.compile(r"\b(interstate|i|u\s?s(?:\s+(?:route|rte|rt|highway|hwy))?|nys?(?:\s+(?:state\s+)?(?:route|rte|rt))?"
                      r"|state\s+(?:route|rte|rt|highway|hwy)|sr|county\s+(?:route|rte|road|rd)|cr|route|rte|rt"
                      r"|highway|hwy)(\s*-?\s*)(\d{1,3}[a-z]?)\b(?!\.\d|\s*(?:st|nd|rd|th)\b)", re.I)
NAMED = re.compile(r"\b(parkway|pkwy|expressway|expy|thruway|twy|turnpike|tpke|highway|hwy)\b", re.I)
ROUTE_SUFFIX = {"parkway": "Pkwy", "pkwy": "Pkwy", "expressway": "Expy", "expy": "Expy", "thruway": "Thruway",
                "twy": "Thruway", "turnpike": "Tpke", "tpke": "Tpke", "highway": "Hwy", "hwy": "Hwy"}
BOUND = {"eastbound": "EB", "westbound": "WB", "northbound": "NB", "southbound": "SB", "eb": "EB", "wb": "WB",
         "nb": "NB", "sb": "SB", "east": "EB", "west": "WB", "north": "NB", "south": "SB"}
_BOUND = r"(?:eastbound|westbound|northbound|southbound|eb|wb|nb|sb|east|west|north|south)"
_MILE = r"(\d{1,3}(?:\.\d{1,2})?)(?!\d|\.\d)"
MARKER = re.compile(rf"\b(?:mm|mp|milepost|mile\s*post|marker|mark)\s*(?:number\s*)?{_MILE}|\bmile\s+(\d{{1,3}}\.\d{{1,2}})\b"
                    rf"|\b{_BOUND}\s+(\d{{1,3}}\.\d{{1,2}})\b", re.I)
EXIT = re.compile(r"\b(?:exit|exits|interchange)\s*(?:number\s*|#\s*)?(\d{1,3}[a-z]?)\b", re.I)
# a spaced "i 2" is a route only when a direction, a marker or an exit follows ("i 2 cars at marker 3" is not one)
I_SPACED_NEXT = re.compile(rf"\s*,?\s*(?:{_BOUND}|mm|mp|mile|marker|exit|at|near)\b", re.I)
ROUTE_STOP = {"the", "a", "an", "on", "at", "of", "to", "in", "and", "for", "from", "near", "by", "mile", "marker", "exit",
              "with", "is", "into", "onto", "off", "past", "before", "after", "approaching", *BOUND}
MARKER_REACH = 60          # the marker (or exit) this far (characters) after the route's name at most
BOUND_BEFORE = 16          # a direction this far before the route's name ("southbound on I-999") counts too
EXIT_NUMBER = re.compile(r"\b(?:exit|exits|interchange)\s+\d{1,3}[a-z]?\b", re.I)


@dataclass(frozen=True)
class MilePlace:
    route: str             # "I-999", "Route 9", "Sample Pkwy"
    dir: str               # "EB" ... or ""
    mile: float | None     # the marker, None at an exit
    exit: str = ""         # the exit ("4", "4A"), "" at a marker
    start: int = 0         # where the route's name starts in the text given (the same text, its indices)

    def shown(self) -> str:
        """'I-999 SB MM 5.7', 'I-999 NB exit 4'."""
        at = f"MM {self.mile:g}" if self.mile is not None else f"exit {self.exit}"
        return " ".join(x for x in (self.route, self.dir, at) if x)


_ALIASES: dict[tuple, str] | None = None
_WORD_MAP: dict[str, str] = {}


def _aliases() -> dict[tuple, str]:
    """The place search's names for its roads (sizeup/geo/places.py ROUTE_ALIASES), as normalised word tuples."""
    global _ALIASES
    if _ALIASES is None:
        from sizeup.geo.places import _ALIAS_LIST, WORD_MAP    # (lazily: the place search's module is heavier)
        _WORD_MAP.update(WORD_MAP)
        _ALIASES = {a: r for a, r in _ALIAS_LIST}
    return _ALIASES


def _alias(text: str) -> str:
    """The place search's name for a road, '' when it has none (never by a bare number: _known)."""
    al = _aliases()
    words = tuple(_WORD_MAP.get(w, w) for w in re.findall(r"\d+\.\d+|\d+[a-z]?|[a-z]+", text.lower()))
    return "" if len(words) == 1 and words[0][0].isdigit() else al.get(words, "")


_TYPE_WORDS: set[str] = set()


def _type_words() -> set[str]:
    """Every word of a call type's phrases ("car", "fire", "accident"): never a road's name."""
    if not _TYPE_WORDS:
        _TYPE_WORDS.update(w for _, _, phrases in INCIDENT_TYPES for p in phrases for w in p.split())
    return _TYPE_WORDS


def _numbered(m) -> str:
    pre, n = " ".join(m.group(1).lower().split()), m.group(3).upper()
    head = pre.split()[0]
    if head in ("i", "interstate"):
        route = f"I-{n}"
    elif head in ("us", "u"):
        route = f"US-{n}"
    elif head in ("ny", "nys", "state", "sr"):
        route = f"NY-{n}"
    elif head in ("county", "cr"):
        route = f"CR {n}"
    else:
        return _alias(f"rte {n}") or f"Route {n}"
    return _alias(route) or route


def _named(t: str, m) -> tuple[str, int] | None:
    """A road named by words before its suffix ("the Sample Parkway"): (its name, where it starts), None without a
    name (the place search's own name for a lone word: "the Thruway")."""
    off = max(0, m.start() - 48)
    words = list(re.finditer(r"[a-z]+", t[off:m.start()], re.I))
    keep: list = []
    stop = _type_words() | ROUTE_STOP
    for w in reversed(words):
        gap = t[off + w.end():(off + keep[0].start()) if keep else m.start()]
        if gap.strip() or len(keep) == 3 or w.group(0).lower() in stop:
            break
        keep.insert(0, w)
    suffix = m.group(1).lower()
    for i in range(len(keep) + 1):                       # the place search's name, the longest first
        got = _alias(" ".join([*(w.group(0) for w in keep[i:]), suffix]))
        if got:
            return got, off + keep[i].start() if i < len(keep) else m.start()
    if not keep:
        return None
    return " ".join(w.group(0).capitalize() for w in keep) + " " + ROUTE_SUFFIX[suffix], off + keep[0].start()


def _known(t: str) -> list[tuple[int, int, str]]:
    """The roads the place search knows by name ("the Hutch", "Sample River Parkway" when it is one of them) or by a
    bare number followed by a direction, a marker or an exit ("999 eastbound"): (start, end, route)."""
    al = _aliases()
    toks = [(m.start(), m.end(), _WORD_MAP.get(m.group(0), m.group(0)))
            for m in re.finditer(r"\d+\.\d+|\d+[a-z]?|[a-z]+", t.lower())]
    words = [w for _, _, w in toks]
    longest = max((len(a) for a in al), default=0)
    out = []
    for i in range(len(toks)):
        for n in range(min(longest, len(toks) - i), 0, -1):
            route = al.get(tuple(words[i:i + n]))
            if route is None:
                continue
            if n == 1 and words[i][0].isdigit() and not (i + 1 < len(toks) and I_SPACED_NEXT.match(
                    t, toks[i][1])):
                break                                    # a bare number: a road only with a direction, marker, exit
            out.append((toks[i][0], toks[i + n - 1][1], route))
            break
    return out


def _routes(t: str) -> list[tuple[int, int, str]]:
    """The roads text names, in order: (start, end, route), one road per words (the longest reading first)."""
    found: list[tuple[int, int, str]] = []
    for m in NUMBERED.finditer(t):
        if m.group(1).lower() == "i" and m.group(2).strip(" -") == "" and " " in m.group(2) \
                and "-" not in m.group(2) and not I_SPACED_NEXT.match(t, m.end()):
            continue                                     # "i 2 cars": never I-2
        found.append((m.start(), m.end(), _numbered(m)))
    for m in NAMED.finditer(t):
        if re.match(r"\s*-?\s*\d", t[m.end():]):
            continue                                     # "US Highway 1", "Highway 9": numbered
        got = _named(t, m)
        if got is not None:
            found.append((got[1], m.end(), got[0]))
    found += _known(t)
    found.sort(key=lambda f: (f[0], -f[1]))
    kept: list[tuple[int, int, str]] = []
    for f in found:
        if not any(s <= f[0] < e for s, e, _ in kept):
            kept.append(f)
    return kept


def highway_exit(text: str, hw: MilePlace) -> str:
    """The exit text also names for the highway hw read at its marker ("I-999 NB 21.3 exit 40": "40"), '' for none:
    within MARKER_REACH of the route's name, before the next road named, and never an exit said to be another road's
    ("exit 3 of the Sample Pkwy", "exit 3 to Route 9")."""
    if hw.mile is None:
        return ""
    t = (text or "").replace("_", " ").replace("@", " ")
    kept = _routes(t)
    k = next((k for k, r in enumerate(kept) if r[0] == hw.start), None)
    if k is None:
        return ""
    end = kept[k][1]
    nxt = kept[k + 1][0] if k + 1 < len(kept) else len(t)
    ex = EXIT.search(t, end, min(end + MARKER_REACH, nxt))
    if ex is None or (nxt < len(t) and re.fullmatch(r"\W*(?:(?:of|to|onto|for|on|the)\W+)+", t[ex.end():nxt], re.I)):
        return ""
    return ex.group(1).upper()


def highway(text: str) -> MilePlace | None:
    """The first highway with a mile marker or an exit the text names ("I-999 SB MM 5.7", "i 999 southbound mile
    marker 5.7", "I999 SB 5.7", "Sample Pkwy NB MM 3.1", "I-999 north at exit 4"); None without a route or a marker or
    exit after it, and when another route is named between a route and the marker ("the Sample Parkway at the Model
    Parkway interchange, mile marker 0": whose marker?). Its start is an index into text as given."""
    t = (text or "").replace("_", " ").replace("@", " ")    # (the same length: indices hold)
    kept = _routes(t)
    pending = False                  # a route named just before, with no marker of its own before this one
    for k, (start, end, route) in enumerate(kept):
        nxt = kept[k + 1][0] if k + 1 < len(kept) else len(t)
        reach = min(end + MARKER_REACH, nxt)
        mk, ex = MARKER.search(t, end, reach), EXIT.search(t, end, reach)
        if mk is None and ex is None:
            pending = nxt < end + MARKER_REACH
            continue
        if pending:
            return None
        hit = mk if ex is None or (mk is not None and mk.start() < ex.start()) else ex
        b = (re.search(rf"\b{_BOUND}\b(?!\s+of\b)", t[end:hit.start() if hit is mk else hit.end()], re.I)
             or re.search(rf"\b{_BOUND}\b(?=\W*(?:on\s+|the\s+)*$)", t[max(0, start - BOUND_BEFORE):start], re.I))
        # ("north of exit 4": where on the road, never its carriageway)
        way = BOUND[b.group(0).lower()] if b else ""
        if hit is mk:
            if hit.lastindex == 3 and not way:           # "<dir> 5.7": the direction is the marker's own
                way = BOUND[re.match(_BOUND, hit.group(0), re.I).group(0).lower()]
            return MilePlace(route, way, float(next(g for g in mk.groups() if g)), "", start)
        return MilePlace(route, way, None, ex.group(1).upper(), start)
    return None


def same_road(a: MilePlace | None, b: MilePlace | None) -> bool:
    """One route, and one carriageway when both say one."""
    return a is not None and b is not None and a.route == b.route and (not a.dir or not b.dir or a.dir == b.dir)


def same_marker(a: MilePlace | None, b: MilePlace | None) -> bool:
    """One place on a highway: the same route, the same marker to the tenth (or the same exit), the same direction
    when both say one."""
    if not same_road(a, b):
        return False
    if a.mile is not None and b.mile is not None:
        return abs(a.mile - b.mile) < 0.05
    return a.mile is None and b.mile is None and a.exit == b.exit


def near_marker(a: MilePlace | None, b: MilePlace | None, miles: float = 1.0) -> bool:
    """The same road, the markers at most this far apart, or one said by its marker and the other by an exit (which is
    where, nobody can tell here): maybe the same call."""
    if not same_road(a, b):
        return False
    if a.mile is not None and b.mile is not None:
        return abs(a.mile - b.mile) <= miles
    return (a.mile is None) != (b.mile is None)


# The clause parse() falls back on when no street was heard: up to its first sentence break (never an abbreviation's
# dot: "St. Mary's") or unit, at most PLACE_CLAUSE_WORDS words, and a place only when something says so: "at" / "on" /
# "in" before it, "respond to", "to" / "in" before a name written with a capital, "the Town (City, Village) of ...", a
# name written with a capital after its last comma ("Sample Diner, Townville"), a word for a place (PLACE_WORDS), two
# names joined by "and" (an intersection), or a highway's words (a direction, a mile marker, an exit). Anything
# else is the page's own words ("smoke showing", "caller reports ..."): never an address. The event stays unlocated
# (its page's text is in its remarks).
PLACE_CLAUSE_WORDS = 10
PLACE_WORDS = {"school", "mall", "center", "centre", "building", "plaza", "park", "station", "church", "temple",
               "synagogue", "mosque", "hospital", "home", "house", "apartments", "apartment", "complex", "hotel",
               "motel", "restaurant", "store", "market", "supermarket", "bank", "library", "garage", "lot", "field",
               "club", "office", "offices", "airport", "terminal", "bridge", "pier", "marina", "beach", "hall", "academy",
               "college", "university", "factory", "warehouse", "diner", "deli", "pharmacy", "gym", "pool", "rink",
               "stadium", "theater", "theatre", "condos", "condominiums", "towers", "village", "court", "courts",
               "intersection", "corner", "playground", "cemetery", "firehouse", "headquarters", "nursing", "residence",
               "river", "lake", "reservoir", "brook", "pond", "creek", "commons", "estates", "gardens", "manor",
               "ramp", "overpass", "underpass", "tunnel", "trail", "woods", "preserve"}
ABBREVIATIONS = {"st", "mt", "ft", "ave", "av", "dr", "rd", "ln", "pl", "ct", "blvd", "jr", "sr", "no", "n", "s", "e", "w"}
NOT_A_PLACE = {"units", "unit", "ems", "police", "lights", "sirens", "caller", "callers", "patient", "patients", "victim",
               "victims", "people", "person", "persons", "cars", "vehicles", "vehicle", "injuries", "reports", "smoke",
               "flames", "fire", "standing", "by", "and"}
HIGHWAY_CUE = re.compile(r"\b(?:(?:north|south|east|west)bound|nb|sb|eb|wb|mile\s*marker|mm|exit)\b", re.I)


def place_clause(rest: str, located: bool = False, named=()) -> str:
    """The place the clause after a page's type names, '' when it names none. located: said after "respond to".
    named: the words the page wrote with a capital (lower case): "to Townville" names a place."""
    stop = len(rest)
    for m in re.finditer(r"[.;!?](?=\s|$)", rest):
        w = re.search(r"(\w+)$", rest[:m.start()])
        if m.group(0) == "." and w and w.group(1).lower() in ABBREVIATIONS:
            continue                                     # "st. mary's": never a sentence's end
        stop = m.start()
        break
    for pat in (r"\bcross", r"\bbetween\b", r"\btime\s*out\b", r"\btime \d"):
        mm = re.search(pat, rest)
        if mm:
            stop = min(stop, mm.start())
    u = UNIT.search(rest)
    if u is not None:
        stop = min(stop, u.start())
    loc = rest[:stop].strip(" .,;:")
    prep = re.match(r"(?:at|on|in|of|for|to)\s+", loc)
    if prep:
        loc = loc[prep.end():]
    loc = re.sub(r"\b(?:port chester|rye brook)(?: fire(?: department)?)?\s*$", "", loc).strip(" .,;:")
    words = loc.split()
    if not words or len(words) > PLACE_CLAUSE_WORDS:
        return ""
    bare = [w.strip(",.'") for w in words]
    p = prep.group(0).split()[0] if prep else ""
    corner = re.fullmatch(r"(?:[a-z']+ ){0,2}[a-z']+ and (?:[a-z']+ ){0,2}[a-z']+", loc) is not None and not any(
        w in _type_words() or w in NOT_A_PLACE for w in bare if w != "and")
    town = re.match(r"(?:the\s+)?(?:city|town|village)\s+of\s+[a-z]", loc) is not None   # "to the Town of Sample"
    tail = loc.rsplit(",", 1)[1].split() if "," in loc else []                             # "Sample Diner, Townville"
    said = (located or p in ("at", "on", "in") or any(w in PLACE_WORDS for w in bare) or corner or town
            or HIGHWAY_CUE.search(loc) is not None
            or (p in ("to", "in", "at") and bare[0] in named and bare[0] not in _type_words())
            or (bool(tail) and tail[0] in named and tail[0] not in _type_words() and tail[0] not in NOT_A_PLACE
                and len(tail) <= 3))
    return loc[:120] if said else ""


# "Engine 59/63", "Engines 59 / 63 / 65": one unit word for each number (read before "/" is normalised away).
UNIT_WORDS = ("tower ladder", "engine", "ladder", "tower", "rescue", "squad", "truck", "ambulance", "medic", "tanker")
UNIT_SLASH = re.compile(rf"\b({'|'.join(UNIT_WORDS)})s?\s+(\d{{1,4}}(?:\s*/\s*\d{{1,4}})+)\b", re.I)
STREET_WORDS = {"street", "st", "avenue", "ave", "av", "road", "rd", "place", "pl", "lane", "ln", "drive", "dr", "court",
                "ct", "boulevard", "blvd", "terrace", "ter", "parkway", "pkwy", "highway", "hwy", "way", "circle", "cir",
                "plaza", "turnpike", "tpke", "route", "rt"}


def _unit_norm(u: str) -> str:
    """'Engine 61' / 'E-61' -> 'E61' (as sizeup/cad/sources.py norm_unit)."""
    parts = re.findall(r"[A-Za-z]+|\d+", u or "")
    return "".join(p[0].upper() if len(p) > 2 else p.upper() for p in parts if p.isalpha()) + \
        "".join(p for p in parts if p.isdigit())


# A unit's number read out digit by digit ("Engine 6-2, 6-4", "Rescue 4-1"): one number, not Engine 6
UNIT_DIGITS = re.compile(rf"\b(?:{'|'.join(UNIT_WORDS)}|car|chief)s?\s+\d(?:-\d){{1,3}}(?![-\d])"
                         r"(?:\s*(?:,|and\b|,\s*and\b)\s*\d(?:-\d){1,3}(?![-\d]))*", re.I)


def _unit_digits(text: str) -> str:
    """"Engine 6-2, 6-4" -> "Engine 62, 64" (a house number after them read so too: "4-1-2 Sample Road" is 412)."""
    return UNIT_DIGITS.sub(lambda m: re.sub(r"(?<=\d)-(?=\d)", "", m.group(0)), text)


def _unit_slash(text: str, known=None) -> str:
    """"Engine 59/63" -> "Engine 59, Engine 63", only when every number after the first is a configured unit of that
    kind (known: the roster, as written anywhere) and no street word follows ("Engine 61 / 25 Example Street": a unit,
    then the house number). No roster: left as it is."""
    have = {_unit_norm(k) for k in known or () if isinstance(k, str)}

    def one(m: re.Match) -> str:
        word, nums = m.group(1), re.split(r"\s*/\s*", m.group(2))
        after = re.findall(r"[a-z]+", re.split(r"[,.;:]", text[m.end():m.end() + 60])[0].lower())[:3]
        if not have or any(w in STREET_WORDS for w in after) or \
                not all(_unit_norm(f"{word} {n}") in have for n in nums[1:]):
            return m.group(0)
        return ", ".join(f"{word} {n}" for n in nums)
    return UNIT_SLASH.sub(one, text)


def split_joined(units, known) -> list[str]:
    """Run-together apparatus numbers ("Engine 6158": Engine 61 and Engine 58 read as one) split in two, only when the
    whole is not a known unit, the word is an apparatus word (UNIT_WORDS, or E / L / TL / R: never "EMS 6158") and
    exactly one split gives two known units of the same kind (two digits a side at least). known: the configured apparatus, as written anywhere ("E61", "Engine 61"): compared as norm(). Order kept,
    no repeats."""
    norm = _unit_norm
    have = {norm(k) for k in known or () if isinstance(k, str)}
    out: list[str] = []
    for u in units or ():
        m = re.fullmatch(r"\s*(.*?\D)\s*(\d{4,8})\s*", str(u))
        parts = [u]
        if m and norm(u) not in have and m.group(1).strip().lower() in (*UNIT_WORDS, "e", "l", "tl", "r"):
            word, n = m.group(1).strip(), m.group(2)
            splits = [(n[:i], n[i:]) for i in range(2, len(n) - 1) if n[i] != "0"
                      and norm(f"{word} {n[:i]}") in have and norm(f"{word} {n[i:]}") in have]
            if len(splits) == 1:
                parts = [f"{word} {x}" if len(word) > 2 else f"{word}{x}" for x in splits[0]]
        for x in parts:
            if x not in out:
                out.append(x)
    return out


def _qualifiers(qualifiers) -> list[tuple[str, str]]:
    """{spoken form: code} (the CAD's list: Lists.qualifier_phrases; None: its defaults) -> [(phrase as _norm writes it,
    code)], longest first."""
    if qualifiers is None:
        from sizeup.cad.lists import DEFAULT_QUALIFIERS          # (lazily: sizeup.cad imports this module)
        qualifiers = {q["spoken"]: q["code"] for q in DEFAULT_QUALIFIERS}
    out = {_norm(p): c for p, c in (qualifiers or {}).items()
           if isinstance(p, str) and _norm(p) and c and _norm(p) not in NOT_QUALIFIERS}
    return sorted(out.items(), key=lambda x: -len(x[0]))


# "between" on a page names the two streets either side (the cross streets: parse reads it so), never where at one
NOT_QUALIFIERS = {"between"}


def _said_before(text: str, at: int, quals: list[tuple[str, str]]) -> str:
    """The qualifier said just before text[at:] ("across from | 40 example ave", "in front of the | sample market"):
    its code, else ''."""
    if not quals or at <= 0:
        return ""
    alts = "|".join(re.escape(p) for p, _ in quals)
    m = re.search(rf"\b({alts})\s*[,:]?\s*(?:the\s+)?$", text[:at])
    return dict(quals).get(m.group(1), "") if m else ""


# "2 patients in cir", "1 male trapped in the mews": people in a place, never a house number and its street
# (no word of a name between "in" and the type: "... inside sample terrace" stays as it was read)
_PEOPLE_IN = re.compile(rf"(?:patients?|males?|females?|victims?|persons?|people)\b(?:\s+[a-z]+)*?\s+(?:in|inside)\s+"
                        rf"(?:the\s+)?{SUFFIX}$")


# -- a direction after the street, with ordinary words after it -------------------------------------------------------------

# _POST takes it where the words stop or go on as a page does. With other words after it ("... north in rye brook",
# "... north reporting smoke") it may be the name's or say where at the place: the town's street list decides
_HEADING = "north|south|east|west"
_DIRECTED = re.compile(rf"\b\d[a-z0-9-]*\s+((?:[a-z]+\s+){{1,5}}?)({_HEADING})(?= )")
# never a name's end: "north side of", "north end", "north corner", "north bound", a part of the place
_PART_AFTER = re.compile(r" (?:side|of|end|corner|bound|wing|entrance|exit|door|building|bldg|tower|lot|parking|section|"
                         rf"part|face|basement|stair\w*|garage|rear|front|{_HEADING})\b")
# ... nor before another street's name ("12 sample road south main street"): words that aren't such a name's first
_STREET_AFTER = re.compile(rf" (?!(?:in|and|at|with|on|for|to|from|there|reporting|report|reports|caller|a|an|the)\b)"
                           rf"(?:[a-z]+ ){{0,2}}?(?:{SUFFIX})\b")
_town_streets: dict = {}                            # town as _norm writes it -> {street_key}
OUR_TOWNS = ("port chester", "rye brook", "rye")


def set_town_streets(by_town: dict) -> None:
    """Each town's street names (the gazetteer's streets_by_town())."""
    global _town_streets
    _town_streets = {_norm(town): frozenset(map(street_key, names)) for town, names in by_town.items()}


def direction_belongs(street: str, direction: str, after: str, page: str) -> bool:
    """Whether `direction` ends the name of `street` although `after` (the page's words from the space behind it) go on
    with something else: never before a part of a place, another street or a town that opens with it; else only where
    the town's list (the town the page says it is "in", else ours) has that street with it. A street the list has not
    (misheard, or no list loaded) is read without it, as before."""
    # (a stop, or words parse() blanked: as _POST reads it)
    if not re.match(r" [a-z0-9]", after) or _PART_AFTER.match(after) or _STREET_AFTER.match(after):
        return False
    said = direction + after
    if any(re.match(rf"{re.escape(town)}\b", said) for town in _other_towns()
           if town.split()[0] == direction):                             # "... north white plains"
        return False
    named = [t for t in _town_streets
             if re.search(rf"\bin (?:the (?:town|village|city) of )?{re.escape(t)}\b", page)]
    listed = set().union(*(_town_streets.get(t, ()) for t in named or OUR_TOWNS))
    return street_key(f"{street} {direction}") in listed


def _directions_kept(t: str) -> str:
    """t with a comma for the space behind each such direction that is the street's (so ADDRESS takes it)."""
    for m in _DIRECTED.finditer(t):
        name = _clean_street(" ".join(m.group(1).split()))
        if name and re.fullmatch(SUFFIX, name.split()[-1]) and len(name.split()) > 1 \
                and direction_belongs(name, m.group(2), t[m.end():], t):
            t = t[:m.end()] + "," + t[m.end() + 1:]
    return t


# "... Landing" is read only where the words have no address of another suffix, and never after 16 or 34 (the county
# airport's runway). A name with no type ("40 Broadway") comes after every other address said
def _addresses_in(t: str) -> list:
    t = _directions_kept(t)
    found = [m for m in ADDRESS.finditer(t)
             if not (m.group(2).endswith("landing") and m.group(1) in ("16", "34"))
             and not _PEOPLE_IN.match(m.group(2))]
    found = [m for m in found if not m.group(2).endswith("landing")] or found
    return sorted(found, key=lambda m: re.fullmatch(_UNTYPED, m.group(2)) is not None)


# A page opens with the dispatcher's own call sign, however garbled, and often "<town> full response" (garbled too):
# never where the call is. Only what is surely an opening is taken away: this runs on every page.
_CALL_SIGN = re.compile(r"^\W*(?:(?:\d+|sixty|one|two|three|four|five|six|seven|eight|nine)\s+\w*(?:control|ctrl)\b"
                        r"|(?:\w+\s+){0,2}\w*(?:control|ctrl)\W*$)")
_FULL_SAID = re.compile(r"\bfull\b|\ball respon")
_RESPONSE = re.compile(r"\brespon(?:se|d)\s*[.,;:!?]*$")


def _after_opening(t: str) -> str:
    """A page's words without its opening: each "... response" clause of the first three (six words at most, after the
    call sign or saying "full" or "all response"; not "at ..." nor one with a place's word, "sample towers full
    response") and the call-sign clauses by it. Any other clause stays:
    a place may be said first. No such clause: all the words (a call sign alone is not taken off: what is left of radio
    talk is no place)."""
    parts = re.split(r"(?<=[.,;:!?])\s+", t)
    signed = bool(parts) and _CALL_SIGN.search(parts[0]) is not None
    drop = {i for i, p in enumerate(parts[:3]) if len(p.split()) <= 6 and _RESPONSE.search(p)
            and (signed or _FULL_SAID.search(p)) and not p.startswith("at ")
            and not PLACE_WORDS & set(re.findall(r"[a-z]+", p))}
    if drop:
        last = max(drop) + 1
        for i, p in enumerate(parts):
            if i <= last and len(p.split()) <= 3 and _CALL_SIGN.search(p):
                drop.add(i)
                last = max(last, i + 1)
    return " ".join(p for i, p in enumerate(parts) if i not in drop)


def addresses(text: str) -> list[str]:
    """Every numbered street address the page's words say, in order, each once ("47473 Sample Ford Avenue ... repeating,
    473 Sampleford Avenue": both). parse() keeps the first."""
    t = _numbered_house(_spoken_digits(_norm(text or "")))
    t = undouble(re.sub(r"\b(\d+)(?:\s+\1\b)+", r"\1", _landing_number(t)))
    for p in (UNIT, EMD, TIME_OUT):
        t = p.sub(" , ", t)
    return list(dict.fromkeys(f"{m.group(1)} {_clean_street(m.group(2))}" for m in _addresses_in(t)))


def parse(text: str, known=None, qualifiers=None) -> Dispatch:
    """known: the configured apparatus (the station's roster), for "Engine 59/63" (_unit_slash). qualifiers: the
    location qualifiers as said -> their codes ({"across from": "ACROSS"}; None: the CAD's defaults)."""
    d = Dispatch(text)
    text = _unit_digits(text)
    # "16-10-191-22": 60 Control's run number, not engines (the normalising below turns "-" into spaces).
    t = _spoken_digits(_norm(_unit_slash(re.sub(r"\b\d{1,3}(?:\s*-\s*\d{1,3}){3,}(?=\s*[,.])", " , ", text), known)))
    t = re.sub(rf"\b({_YOUR} (?:engine|ladder|tower ladder|rescue)) (?:number|no\.?) (?=\d)", r"\1 ", t)
    t = engine_address(_landing_number(_numbered_house(t)))
    t = re.sub(r"\b(\d+)(?:\s+\1\b)+", r"\1", t)          # "42 42 stratton road": a repeat, not two numbers
    t = undouble(t)                                       # "412412 sample road": the repeat run together
    for name, phrases in DEPARTMENTS.items():
        if any(p in t for p in phrases):
            d.departments.append(name)
    for m in UNIT.finditer(t):
        u = f"{m.group(1).title()} {m.group(2)}"
        if u not in d.units:
            d.units.append(u)
    e = EMD.search(t)
    if e:
        proto = int(e.group(1))
        d.code = f"{proto}-{e.group(2)[0].upper()}" + (f"-{e.group(3)}" if e.group(3) else "")
        if proto in MPDS:
            d.incident_type, d.category, d.type_phrase = MPDS[proto], "ems", e.group(0)
        elif 50 <= proto <= 85:  # fire priority dispatch protocols: shown by code until mapped
            d.incident_type, d.category, d.type_phrase = f"Fire call {d.code}", "fire", e.group(0)
    d.by_kind = by_kind(t)
    if d.by_kind:
        d.town = other_town(t)
    # "carbon dioxide": STT's reading of "carbon monoxide" (#365), unless a CO2 system is meant
    tt = t if re.search(r"\b(?:system|discharge|suppression)\b", t) else re.sub(r"\bcarbon dioxide\b", "carbon monoxide", t)
    # the type is read with the apparatus taken out: "Rescue 7" / "Squad 5" named on a page is a unit, never the call
    if d.by_kind:                                   # "your Rescue" is a rig too
        tt = re.sub(rf"\b{_YOUR} rescue\b", " , ", tt)
    tt = heard_co(UNIT.sub(" , ", tt))
    heard_electrical = "electrical fire" in tt
    tt = electrical_fire_as(tt, "structure fire")
    if d.incident_type == "Unknown" or d.category == "fire" and d.incident_type.startswith("Fire call"):
        for label, cat, phrases in INCIDENT_TYPES:
            hit = next((p for p in phrases if re.search(rf"\b{re.escape(p)}\b", tt)), None)
            if hit:
                if label == "Structure fire" and heard_electrical and hit not in t:
                    hit = "electrical fire"                     # (the page's own words: where the place is read from)
                d.incident_type, d.category, d.type_phrase = label, cat, hit
                break
    m = TIME_OUT.search(t)
    if m:
        hh, mm = int(m.group(1)), int(m.group(2))
        if hh < 24 and mm < 60:
            d.time_out = f"{hh:02d}:{mm:02d}"
    if not d.time_out:
        # 60 Control ends a page with the time out run into other digits: "... ambulate. 153965."
        # (15:39). Taken only when it is a plausible HHMM.
        tail = re.search(r"\b(\d{4})\d{0,3}\D*$", t)
        if tail:
            hh, mm = int(tail.group(1)[:2]), int(tail.group(1)[2:])
            if hh < 24 and mm < 60:
                d.time_out = f"{hh:02d}:{mm:02d}"
    tw = d.type_phrase
    # Address: the first "number + street" that isn't a unit number, code or time.
    masked = UNIT.sub(" , ", t)
    masked = EMD.sub(" , ", masked)
    masked = TIME_OUT.sub(" , ", masked)
    hw = highway(masked)                                  # a highway's mile marker or exit: the place, unless an
    # "exit 4 to Sample Avenue": never 4 Sample Avenue (blanked to the same length: hw.start still indexes it)
    masked = EXIT_NUMBER.sub(lambda m: " ," + " " * (len(m.group(0)) - 2), masked)
    # "across from 40 sample avenue", "rear of sample avenue": the qualifier is never a word of the street (blanked to
    # the same length, as above); which one was said just before the place is read from what it was (said)
    quals = _qualifiers(qualifiers)
    said = masked
    if quals:
        # (never a word of a street's own name: "5 near street" is a street)
        qpat = re.compile(r"\b(?:" + "|".join(re.escape(p) for p, _ in quals) + rf")\b(?!\s+{SUFFIX}\b)")
        masked = qpat.sub(lambda m: (" ," + " " * (len(m.group(0)) - 2))[:len(m.group(0))], masked)
    a = next(iter(_addresses_in(masked)), None)           # address came first ("12 Example Ave, near I-999 MM 4")
    if hw is not None and a is not None and a.start() <= hw.start:   # ("120 North Ridge St": an address)
        hw = None
    if hw is not None:
        a = None
    # Bare numbers before the address are often engines read without the word ("174, 175, Ladder 1");
    # the app checks them against the apparatus roster.
    head = masked[: a.start()] if a else ""                  # (never before a highway: dates, times, run numbers)
    # ("260, 260 Sample Road": the house number said ahead of itself is no engine either)
    house = set(a.group(1).split("-")) if a else set()
    for n in re.findall(r"\b(\d{1,3})\b", NOT_ENGINES.sub(" , ", head)):
        if n not in house and int(n) not in d.numbers:
            d.numbers.append(int(n))
    # ("60,260 Sample Road": the house number said twice, the first one's start lost; only when it is the one number there)
    tail = re.search(r"\b(\d{2})[\s,.]*$", head)
    if tail and d.numbers == [int(tail.group(1))] and not d.units and any(
            len(h) > 2 and h.endswith(tail.group(1)) for h in house):
        d.numbers.clear()
    if hw is not None:                                    # a highway's marker or exit: the place
        d.location = hw.shown()
        d.qualifier = _said_before(said, hw.start, quals)
    elif a:
        d.location = f"{a.group(1)} {_clean_street(a.group(2))}".strip()
        d.qualifier = _said_before(said, a.start(), quals)
        after = masked[a.end():]
        crosses = []
        again = re.compile(rf"\b{re.escape(a.group(1))}\s+$")
        for sm in STREET.finditer(after[:160]):
            if again.search(after[:sm.start()]):
                continue                                   # the address read again, however misheard: never a cross
            name = _road(sm.group(1), tw)
            if name and name not in crosses and name != _clean_street(a.group(2)):
                crosses.append(name)
            if len(crosses) == 2:
                break
        d.cross_street = " and ".join(crosses)
    elif (roads := [r for r in dict.fromkeys(_road(m.group(1), tw) for m in STREET.finditer(masked)) if r]):
        # No house number (highways, intersections): the first named road, the next one as the cross.
        # "Sprain Brook Parkway southbound at the Bronx River Parkway interchange"
        d.location = roads[0]
        first = next((m for m in STREET.finditer(masked) if _road(m.group(1), tw) == roads[0]), None)
        if first is not None:
            d.qualifier = _said_before(said, first.end(1) - len(roads[0]), quals)
        d.cross_street = " and ".join(roads[1:3])          # "between Sample Avenue and Specimen Street": both
    else:
        # No street address heard: the clause after the type / "respond to" (place names, intersections).
        start, located = 0, False
        if d.type_phrase:
            start = t.find(d.type_phrase) + len(d.type_phrase)
        else:
            r = RESPOND.search(t)
            if r:
                start, located = r.end(), r.group(1).startswith("respond")
        named = {w.lower() for w in re.findall(r"\b[A-Z][a-z]+", text)}   # written with a capital: a name
        rest = t[start:] if start else _after_opening(t)
        if quals:                                          # "... in front of the sample market": a place, and where at it
            q = re.match(r"\s*[,.:;]?\s*(?:(?:at|on|to)\s+)?(" + "|".join(re.escape(p) for p, _ in quals) + r")\s+", rest)
            if q:
                rest, located = rest[q.end():], True
                d.qualifier = dict(quals)[q.group(1)]
        d.location = place_clause(rest, located, named)
        if rest != t and not start and not place_clause(t, located, named):
            d.location = ""                                # without its opening, chatter must not turn into a place
        if not d.location:
            d.qualifier = ""
        c = re.search(r"\b(?:cross(?:\s+street)?s?(?:\s+of|\s+is)?|between)\s+(.+?)(?:[.,;]|\s+(?:time|port chester|rye brook)\b|$)", t)
        if c:
            d.cross_street = c.group(1).strip(" .,")
    return d
