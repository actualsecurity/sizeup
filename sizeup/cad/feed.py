"""The pinned "60 Control · Fire/EMS 15" feed on the CAD console: the last few transmissions on the
county's incident talkgroup(s), so the desk always sees what 60 Control said, and which of them
were "talking to us" (Port Chester / Rye Brook); and every page on the paging channel(s) (South 2,
#80), each saying what it was (rows[i]["page"], sizeup/cad/comms.py page_kind): "ours" (PCFD's or Rye
Brook's tones: the event it opened is on the row, pc = the department), "other" (another department's
tones), "unknown" (tones nobody's code matches: an admin names them from the row), "none" (no tones
decoded). Only an "ours" page is an event to accept; the rest stay visible so nothing is lost.

Settings come from the data file (data/cad_lists.json, "comms_feed"):

    title        the panel's title ("60 Control · Fire/EMS 15")
    talkgroups   P25 talkgroups shown (default [307] Fire/EMS 15; add 333 for an Airport incident)
    limit        how many transmissions (default 6)
    phrases      words that mean a transmission is about us ("Port Chester", "PCFD", "headquarters" ...)
    raise_words  the words after a short name of ours that make it 60 Control raising us ("base", "command" ...)
    short_names  more short names of ours besides the home town's initials and the joint-response tags (PC, RB)

A transmission is "talking to us" (rows[i]["pc"] says why) when its transcript or talker names a
phrase, one of our short names raising us ("PC", "RB": Matcher._short_ours; at the addressee, "60 Control to PC", or
before a raise word, "PC base", "RB units"; comms_feed.raise_words), or one of PCFD's or Rye Brook's units by code or as said ("E60", "Engine 60", "23 91"),
or it is 60 Control's turn right before or after such a unit's turn in the same P25 call (looking past
the key-ups of unknown radios in between). A base phrase ("headquarters", "HQ", "base") counts only when it is ours:
bare ("60 Control to headquarters") or named ours ("Port Chester headquarters", "Rye Brook headquarters"), never
another town's or department's ("Rye headquarters", "Harrison base"; the CAD's towns and aliases and the county's
towns and departments; nor another service's: "Rye PD headquarters"). Whom it is to decides: a bare one among the
addressees is ours whatever other departments' bases follow ("60 Control to headquarters, ... cover Rye
headquarters", "Rye and headquarters, 60 Control, mutual aid"); with none there, a bare one in a transmission to
another department isn't ("Harrison, 60 Control, contact headquarters"). Speech-to-text's "right headquarters" /
"right face" at the addressee ("60s to right headquarters right face.") are read as Rye's for this (read_rye), never
an acknowledgement ("That's right headquarters"); the transcript stays as heard. The CAD feed's "PC" badge and the 60 Control column's "Possible incoming"
(sizeup/cad/sources.py consider_radio) both decide by Matcher.match.

A page whose tones aren't ours but whose text names our units (#115, South 2 2026-10-14 07:04: "6462 to rescue
40, ... Westchester County Airport", tones nobody's code matched) is flagged (rows[i]["names_ours"]: the unit
codes, Matcher.units_named: as written or said, "Engine 64", "E64", "Rescue 40", "23 91"; never a bare number alone,
"14, 4410 with ... EMS 31"; on unknown or no tones only, a list of two or more bare numbers all ours, "6462 to ...",
"64, 62 to ..."): it still never
queues an event (ours by our tones only, #80), but the desk sees it, with a phone pre-alert that rang in the minutes
before it and went unanswered (rows[i]["prealert"]).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from sizeup.sourcekeys import COUNTY
from sizeup.cad.comms import _tones, call_neighbour, call_order, events_of, with_alarms
from sizeup.cad.lists import HOME_DEPARTMENT, Lists, ListsError
from sizeup.cad.radios import PCFD_KINDS

DEFAULT_TITLE = "60 Control · Fire/EMS 15"
DEFAULT_TGS = (307,)
DEFAULT_LIMIT = 6
MAX_LIMIT = 50
DEFAULT_PHRASES = ("Port Chester", "Rye Brook", "PC dispatch", "Port Chester dispatch", "PCFD", "headquarters")
# The words after one of our short names ("PC", "RB": short_names) that make it 60 Control raising us ("60s to PC base",
# "PC Command", "RB units"); the data file's comms_feed.raise_words replaces them. Never EMS / ambulance: "PC Rye EMS"
# is another agency (the ambulance), not PCFD.
DEFAULT_RAISE_WORDS = ("base", "field", "fire", "FD", "F.D.", "department", "command", "units", "headquarters", "HQ",
                       "quarters", "station", "firehouse", "house", "dispatch", "central", "alarm", "desk", "chief",
                       "chiefs", "duty officer", "engine", "ladder", "rescue", "tower")
PREALERT_BEFORE_S, PREALERT_AFTER_S = 10 * 60, 60      # a ring this long before (after) a flagged page goes with it
# A chief's code (all digits, "2391") heard as a number is never a house number read out before a street ("2391 Example
# Drive", unless a command or status word follows: "2391 Example Drive command" is the chief naming his command), a
# "number 2391" / "#2391" / "box 2391", or another agency's ("EMS 2391", "PD-2391"). Only a chief's: an EMS unit's
# own code after "EMS" / "Medic" ("Port Chester EMS 7711") is that unit.
STREET_WORDS = (r"street|st|avenue|ave|road|rd|drive|dr|lane|ln|court|ct|place|pl|boulevard|blvd|terrace|ter|parkway|pkwy|"
                r"circle|cir|highway|hwy|turnpike|tpke|plaza|square|sq|alley|trail|crescent|extension|ext|way|walk|row|"
                r"path|park|point|pt|close|crossing|xing|green|heights|hts|hill|ridge|run|loop|bend|commons|mews|gardens|"
                r"gdns|landing|pike|expressway|expy|freeway|fwy|route|rte|ave\.|st\.|rd\.")
# a street's name before its suffix: 1-3 words, never "on the", "to the" ... ("2391 on the road" is the chief)
STREET_NAME = (r"(?:(?!(?:to|on|the|at|in|of|a|an|is|and|for|from|with|by|en|we|i|my|our|your|you|be|are|will|can|back|"
               r"engine|ladder|tower|rescue|utility|marine|medic|car|truck|squad|chief|battalion|"
               r"copy|roger|received|command)\b)[A-Za-z][\w'.-]*\s+){1,3}")
COMMAND_WORDS = (r"(?:(?:is|to|has|in|assuming|taking)\s+)?(?:command|establishing|on\s+location|on\s+scene|staging|staged|"
                 r"responding|en\s+route|in\s+service|available|arriving|on\s+the\s+air|returning)")
NOT_AFTER_WORDS = ("number", "no.", "no", "box", "apt", "apartment", "suite", "room", "ems", "pd", "medic",
                   "ambulance", "police")
NUMBER_GUARD_BEFORE = "(?<!#)(?<!# )" + "".join(f"(?<!\\b{re.escape(w)}{sep})" for w in NOT_AFTER_WORDS for sep in (" ", "-"))
NUMBER_GUARD_AFTER = (r"(?!\s*,?\s+" + STREET_NAME + r"(?:" + STREET_WORDS + r")(?!\w)(?![\s.,]*" + COMMAND_WORDS + r"\b))")
# 60 Control's bare numbers in a list ("64, 62 to ...", "6462 to Rescue 40"): Matcher.units_named(text, bare_lists=True)
BARE_RUN = re.compile(r"(?<![\w.,#-])(\d{2}|\d{4})((?:\s*(?:,|&|\band\b)?\s*(?:\d{2}|\d{4})(?![\w]))*)(?![\w])", re.I)
BARE_TOKEN = re.compile(r"\d{2,4}")
# ... never a time, a run / incident / phone / room number, a count of minutes, a house number read out:
BARE_NOT_AFTER = re.compile(r"(?:\b(?:number|no\.?|box|time(?:\s+out)?|hours?|incident|event|run|call(?:\s+back)?|"
                            r"rooms?|phone|apt|apartment|suite|unit)|#|\d[\s.-]*)$", re.I)
BARE_NOT_BEFORE = re.compile(r"\s*(?:control|minutes?|mins?|seconds?|secs?|hours?|hrs?)\b", re.I)
BARE_STREET = re.compile(r"\s*,?\s+" + STREET_NAME + r"(?:" + STREET_WORDS + r"|post)(?!\w)", re.I)
# a single "6462" read as 64 and 62 only in the #115 shape: "6462 to ...", "6462 Rescue 40", "6462, Ladder 31", "6462.";
# never right after to / at / respond(ing) to ("responding to 6462": an address)
SPLIT_NEXT = re.compile(r"\s*(?:to\b|,?\s*(?:engine|ladder|tower|rescue|utility|marine|medic|car|truck)\b|[.;!?]|$)", re.I)
SPLIT_NOT_AFTER = re.compile(r"\b(?:to|at)$", re.I)

# A "headquarters" phrase ("headquarters", "HQ", "base", "fire headquarters") is ours only when nothing makes it another
# department's (2026-11-17: 60 Control's "60s to right headquarters right face." and "16 Rye headquarters." were Rye
# FD's, flagged PC and raised "Possible incoming"): Matcher._base_ours. Bare, it is still ours ("60 Control to
# headquarters": how 60 Control calls our HQ), unless the transmission is to another department.
BASE_PHRASE = re.compile(r"(?:fire\s+)?(?:head\s*quarters?|h\.?\s?q\.?|base|quarters)", re.I)
BASE_WORD = r"(?:fire\s+)?(?:head\s*quarters|h\.?q\.?|base)"
# between a town and its base: "Rye FD headquarters", "Rye Fire Department base", "Rye's headquarters"
QUALIFIER_FILLER = {"fire", "fd", "f", "d", "department", "dept", "volunteer", "vol", "s"}
# ... another service's: "Rye PD headquarters", "Sample EMS base", "police headquarters" are never a fire department's
AGENCY_FILLER = {"pd", "p", "police", "ems", "vac", "ambulance"}
QUALIFIER_BREAK = re.compile(r"[,;:!?\n]|(?<!\b[A-Za-z])\.")     # never the dots of "F.D.", "H.Q."
WHOSE_WINDOW = 120                       # how far before a base its qualifier is looked for (characters)
# who a transmission is to: its first words, past 60 Control's own call ("60 Control to ...", "60's to ...", "60, ...")
ADDRESSEE = re.compile(r"^\W*(?:(?:60|sixty|6[\s-]0)(?:'?s)?(?:\s+control)?[\s,]*(?:to\b\s*)?)?", re.I)
# an apparatus by number: in words that name nothing of ours, another department's unit (Matcher.another_department)
OTHER_UNIT = re.compile(r"\b(?:engine|tower\s+ladder|ladder|truck|rescue|tanker|tender|quint|squad|ambulance|medic|ems|"
                        r"battalion|utility|car)[\s-]*\d+", re.I)
# for Matcher.calls_dept alone: the words that may open a call before the one called ("This is 60 Control for ...",
# "60 Control calling / paging ...", "Attention ...", "... to the ...")
CALLED = re.compile(r"^\W*(?:(?:attention|this\s+is|uh|um|the|calling|paging|for|to|(?:60|sixty|6[\s-]0)(?:'?s)?"
                    r"(?:\s+control)?)(?!\w)[\s,:.-]*)*", re.I)
# another agency of the same town: "PC PD", "RB Police", "PC EMS", "PC Ambulance", "PC Rye EMS" (the ambulance), and
# its radios' aliases with a number after ("PC-EMS5-M", "PC AMB 1", "PCPD3")
AGENCY_AFTER = re.compile(r"[\s-]*(?:rye\s+)?(?:P\.?\s?D\.?|police|E\.?\s?M\.?\s?S\.?|ambulance|ambo|amb|medic|"
                          r"V\.?A\.?C\.?)(?![A-Za-z])", re.I)
ADDRESSEE_STREET = re.compile(r"\s*(?:" + STREET_WORDS + r")(?!\w)", re.I)
# the words an addressee list is made of besides town names: "Rye and headquarters", "16 Rye FD headquarters"
ADDRESSEE_WORDS = QUALIFIER_FILLER | AGENCY_FILLER | {"and", "head", "headquarters", "quarters", "hq", "h", "q", "base"}
# Speech-to-text hears "Rye" as "right" before a base ("right headquarters", "right HQ", "right base"; "right face" for
# "Rye base"): read as Rye for this decision only (the stored transcript is never changed), and only where the
# addressee is: right after 60 Control's "60s to" / "60 Control to" / "60 to" ("60s to right headquarters right face."),
# or as the first words before a base ("Right headquarters, 60 Control"). Never an acknowledgement whose comma STT
# dropped: "That's right headquarters", "Copy right headquarters", "Right face, 60 Control to headquarters".
CALL_TO = re.compile(r"^\W*(?:60|sixty|6[\s-]0)(?:'?s)?(?:\s+control)?[\s,]*to\s+", re.I)
RIGHT_LEAD = re.compile(r"right(?=\s+" + BASE_WORD + r"(?!\w))", re.I)
RIGHT_CALLED = re.compile(r"right(?:\s+face)?(?=\s+(?:" + BASE_WORD + r")(?!\w)|\s*[,.;:!?]|\s*$)|right\s+face(?!\w)", re.I)
RIGHT_MORE = re.compile(r"(\s+)right\s+(?:face|base)(?!\w)", re.I)       # "... headquarters right face": Rye base too
LEAD_BASE = re.compile(r"\s+" + BASE_WORD + r"(?!\w)", re.I)


def _words(s: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[a-z0-9]+", s.lower()))


def read_rye(text: str) -> str:
    """The words as whose-base reads them: STT's "right" for Rye at the addressee ("60s to right headquarters right
    face." -> "60s to Rye headquarters Rye base."; "right headquarters, ..." at the start -> "Rye headquarters, ...").
    Anywhere else "right" stays ("That's right headquarters"). For this decision only: the stored transcript is never
    changed."""
    t = text or ""
    call = CALL_TO.match(t)
    at = call.end() if call else len(t) - len(t.lstrip())
    m = (RIGHT_CALLED if call else RIGHT_LEAD).match(t, at)
    if not m:
        return t
    face = m.group(0).lower().endswith("face")
    out = t[:at] + ("Rye base" if face else "Rye") + t[m.end():]
    pos = at + 3                                      # after "Rye": its base, then more of Rye's ("right face")
    while (b := LEAD_BASE.match(out, pos)) and (more := RIGHT_MORE.match(out, b.end())):
        out = out[:b.end()] + more.group(1) + "Rye base" + out[more.end():]
        pos = b.end() + len(more.group(1)) + 3
    return out


@lru_cache(maxsize=1)
def _county_qualifiers() -> dict[tuple[str, ...], str]:
    """The county's towns and departments (data/westchester_towns.txt, westchester_departments.csv and the EMS file's
    places: sizeup/cad/sources.py county_towns, sizeup/cad/tonelist.py county_places): {name words: name}."""
    from sizeup.cad.sources import county_towns
    from sizeup.cad.tonelist import county_places
    out = {k: v for k, v in county_towns().items() if k}
    for p in county_places():
        out.setdefault(_words(p), p)
    return {k: v for k, v in out.items() if k}


def qualifiers(lists: Lists | None = None) -> tuple[dict[tuple[str, ...], str], frozenset[str]]:
    """({name words: town or department}, the ones that are ours) for Matcher._base_ours: the county's, then the CAD's
    towns and aliases (geo_town_order, geo_town_aliases: "purchase" is Harrison, "rye neck" Mamaroneck, "city of rye"
    Rye). Ours: the home department's town and the joint-response towns (Port Chester, Rye Brook; "PC", "PCFD")."""
    home = re.sub(r"\s+(?:FD|Fire(?:\s+Department)?)$", "", HOME_DEPARTMENT).strip()
    joint = getattr(lists, "joint_response", None) if lists is not None else None
    ours = {home, *(joint if joint is not None else ("Rye Brook",))}
    towns = dict(_county_qualifiers())
    if lists is not None:
        for t in getattr(lists, "geo_town_order", ()) or ():
            towns[_words(t)] = t
        for a, t in (getattr(lists, "geo_town_aliases", None) or {}).items():
            towns[_words(a)] = t
    for t in ours:
        towns[_words(t)] = t
    initials = "".join(w[0] for w in home.split()).lower()
    towns[(initials,)] = towns[(initials + "fd",)] = home
    towns.pop((), None)
    return towns, frozenset(ours)


def short_names(lists: Lists | None = None, extra=()) -> tuple[str, ...]:
    """Our departments' short names: the home department's town's initials ("PC") and each joint-response town's tag
    (joint_response.<town>.tag, "RB"), then the data file's comms_feed.short_names."""
    home = re.sub(r"\s+(?:FD|Fire(?:\s+Department)?)$", "", HOME_DEPARTMENT).strip()
    joint = getattr(lists, "joint_response", None) if lists is not None else None
    tags = [str(j.get("tag") or "") for j in joint.values()] if joint is not None else ["RB"]
    return tuple(dict.fromkeys(n.upper() for n in ["".join(w[0] for w in home.split()), *tags, *extra] if n))


def _short_re(name: str) -> str:
    """'PC' -> P.C. / P C / PC, with an optional FD after ('PCFD', 'P.C.F.D.', 'PC FD'): capitals only, a token of its
    own (never inside "PCPD", "EPC" or "UPC")."""
    letters = r"\.?\s?".join(re.escape(ch) for ch in name) + r"\.?"
    return r"(?<![\w.])(?:" + letters + r")(?P<fd>[\s-]?F\.?\s?D\.?)?(?![\w])"


def _phrase_re(p: str) -> str:
    """'Port Chester' -> Port[\\s-]*Chester ('Portchester', 'Port-Chester'); an acronym 'PCFD' also
    matches 'P.C.F.D.' / 'P C F D'."""
    parts = []
    for w in p.split():
        if w.isupper() and w.isalpha() and len(w) <= 5:
            parts.append(r"[.\s]?".join(re.escape(ch) for ch in w) + r"\.?")
        else:
            parts.append(re.escape(w))
    return r"[\s-]*".join(parts)


def _number_re(n: str) -> str:
    """'60' -> 6[\\s-]?0 ('6-0', '6 0'); '2391' -> 23[\\s-]?91 too ('23-91', '23 91', '2391')."""
    return r"[\s-]?".join(re.escape(d) for d in n) if len(n) <= 2 else re.escape(n[:2]) + r"[\s-]?" + re.escape(n[2:])


def unit_forms(code: str, spoken: str = "", kind: str = "") -> list[str]:
    """Regex alternatives for a unit as it is written or said: 'E60' / 'E-60' / 'Engine 60' / 'Engine 6-0';
    '2391' / '23 91' / '23-91'; 'TL2' / 'Tower Ladder 2'. A code's letters only in capitals ('E60', never "I'm 60" as
    M60); a chief's code (kind "chief", digits only) never as a house number, "number ...", or another agency's
    ("EMS 2391"): NUMBER_GUARD_*.
    The patterns are compiled case-insensitive (re.I) by the callers."""
    out = []
    m = re.fullmatch(r"([A-Z]+)(\d+)", code)
    if m:
        out.append(r"(?-i:" + re.escape(m[1]) + r")[\s-]?" + _number_re(m[2]))
    elif code.isdigit() and kind == "chief":
        out.append(NUMBER_GUARD_BEFORE + _number_re(code) + NUMBER_GUARD_AFTER)
    elif code.isdigit():
        out.append(_number_re(code))
    else:
        out.append(re.escape(code))
    sp = (spoken or "").strip()
    if sp and sp != code:
        words = sp.split()
        if all(w.isdigit() for w in words):                 # "23 91"
            n = _number_re("".join(words))
            out.append(NUMBER_GUARD_BEFORE + n + NUMBER_GUARD_AFTER if kind == "chief" else n)
        else:
            out.append(r"[\s-]+".join(_number_re(w) if w.isdigit() else re.escape(w) for w in words))
    return list(dict.fromkeys(out))


@dataclass
class FeedCfg:
    title: str = DEFAULT_TITLE
    talkgroups: tuple[int, ...] = DEFAULT_TGS
    limit: int = DEFAULT_LIMIT
    phrases: tuple[str, ...] = DEFAULT_PHRASES
    units: dict[str, str] = field(default_factory=dict)      # code -> spoken: PCFD's and Rye Brook's units
    kinds: dict[str, str] = field(default_factory=dict)      # code -> kind ("chief", "engine" ...)
    towns: dict[tuple[str, ...], str] | None = None           # whose base: qualifiers(lists) (None: the county's)
    ours: frozenset[str] | None = None
    short: tuple[str, ...] | None = None                      # our short names: short_names(lists) ("PC", "RB")
    raise_words: tuple[str, ...] = DEFAULT_RAISE_WORDS


def load_cfg(lists: Lists) -> FeedCfg:
    """"comms_feed" from the data file (missing: the defaults). ListsError on a bad value."""
    where = lists.path or "cad_lists"
    try:
        d = json.loads(Path(lists.path).read_text()) if lists.path else {}
    except (OSError, ValueError):
        d = {}
    f = d.get("comms_feed") or {}
    if not isinstance(f, dict):
        raise ListsError(f"{where}: comms_feed: an object {{title, talkgroups, limit, phrases}}")
    tgs = f.get("talkgroups", list(DEFAULT_TGS))
    if (not isinstance(tgs, list) or not tgs
            or not all(isinstance(t, int) and not isinstance(t, bool) and 1 <= t <= 65535 for t in tgs)):
        raise ListsError(f"{where}: comms_feed.talkgroups: a list of P25 talkgroup numbers, e.g. [307, 333]")
    from sizeup import sourcekeys
    try:
        sourcekeys.refuse_context(tgs, f"{where}: comms_feed.talkgroups")
    except ValueError as e:
        raise ListsError(str(e)) from None
    limit = f.get("limit", DEFAULT_LIMIT)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
        raise ListsError(f"{where}: comms_feed.limit: a number from 1 to {MAX_LIMIT}")
    phrases = f.get("phrases", list(DEFAULT_PHRASES))
    if not isinstance(phrases, list) or not all(isinstance(p, str) and p.strip() for p in phrases):
        raise ListsError(f"{where}: comms_feed.phrases: a list of words or phrases")
    title = f.get("title", DEFAULT_TITLE)
    if not isinstance(title, str) or not title.strip():
        raise ListsError(f"{where}: comms_feed.title: text")
    raise_words = f.get("raise_words", list(DEFAULT_RAISE_WORDS))
    if not isinstance(raise_words, list) or not all(isinstance(p, str) and p.strip() for p in raise_words):
        raise ListsError(f"{where}: comms_feed.raise_words: a list of words or phrases (\"base\", \"command\" ...)")
    extra = f.get("short_names", [])
    if not isinstance(extra, list) or not all(isinstance(n, str) and re.fullmatch(r"[A-Za-z]{2,6}", n) for n in extra):
        raise ListsError(f"{where}: comms_feed.short_names: a list of 2-6 letter names (\"PC\")")
    joint = set(lists.joint_response)
    units = {c: str(u.get("spoken") or "") for c, u in lists.units.items()
             if u.get("kind", "agency") in PCFD_KINDS and not u.get("mutual_aid")
             and (not u.get("department") or u.get("department") in joint)
             and lists.response(c) == "fire"}           # answers as fire: an apparatus kind Settings marks mutual aid or
                                                         # another agency's (response) is not ours
    kinds = {c: str(lists.units[c].get("kind") or "") for c in units}
    towns, ours = qualifiers(lists)
    return FeedCfg(title.strip(), tuple(dict.fromkeys(tgs)), limit, tuple(p.strip() for p in phrases), units, kinds,
                   towns, ours, short_names(lists, extra), tuple(w.strip() for w in raise_words))


class Matcher:
    """Is a transmission about us? match(text, talker, rig) -> the reason ('Port Chester', 'E60'), or ''."""

    def __init__(self, phrases: tuple[str, ...] | list[str], units: dict[str, str], kinds: dict[str, str] | None = None,
                 towns: dict[tuple[str, ...], str] | None = None, ours: frozenset[str] | None = None,
                 short: tuple[str, ...] | None = None, raise_words: tuple[str, ...] | list[str] = DEFAULT_RAISE_WORDS):
        """towns, ours: qualifiers(lists) (None: the county's, Port Chester and Rye Brook ours); short: short_names(lists)
        (None: PC, RB); raise_words: the words after a short name that make it ours."""
        kinds = kinds or {}
        if towns is None or ours is None:
            towns, ours = qualifiers(None)
        self.towns, self.ours = towns, ours
        self.longest = max((len(k) for k in towns), default=1)
        short = short_names(None) if short is None else short
        self.short = [(n, re.compile(_short_re(n))) for n in short]
        self.town_words = {w for k in towns for w in k} | {x for n in short for x in (n.lower(), *n.lower())}
        words = sorted((w.strip() for w in raise_words if w.strip()), key=len, reverse=True)
        self.raise_re = re.compile(r"[\s-]*(?:" + "|".join(_phrase_re(w) for w in words) + r")(?![\w])", re.I) \
            if words else None
        self.phrases = [(p, re.compile(r"(?<![\w])" + _phrase_re(p) + r"(?![\w])", re.I),
                         bool(BASE_PHRASE.fullmatch(p.strip()))) for p in phrases]        # (phrase, regex, a base?)
        self.units = [(c, re.compile(r"(?<![\w])(?:" + "|".join(unit_forms(c, sp, kinds.get(c, ""))) + r")(?![\w])", re.I))
                      for c, sp in units.items()]
        self.codes = set(units)
        # a bare number in a list: an engine's ("64" = E64), a chief's 4 digits as said ("2391")
        self.bare = {c[1:]: c for c in units if re.fullmatch(r"E\d{2}", c)}
        self.bare.update({c: c for c in units if c.isdigit() and len(c) == 4})

    def units_named(self, text: str, bare_lists: bool = False) -> list[str]:
        """Every unit of ours the text names, in order, once each, as written or said ("E64", "Engine 64", "Rescue 40",
        "23 91"). A bare number never alone: "14, 4410 with ... EMS 31" names no unit (a run number, another department's
        or an EMS unit's number read as Rye Brook's Engine 14). bare_lists (a page whose tones are unknown or none, never
        a recognised other department's, #115): 60 Control's list of bare numbers counts when it has at least two and
        every one is ours ("64, 62 to ...", "6462 to Rescue 40": E64, E62); one number not ours and none of it does."""
        text = text or ""
        found = [(m.start(), c) for c, rx in self.units for m in rx.finditer(text)]
        if bare_lists:
            found += self._bare_lists(text)
        return list(dict.fromkeys(c for _, c in sorted(found)))

    def _bare_lists(self, text: str) -> list[tuple[int, str]]:
        out = []
        for m in BARE_RUN.finditer(text):
            before, after = text[:m.start()].rstrip(), text[m.end():]
            if BARE_NOT_AFTER.search(before) or BARE_NOT_BEFORE.match(after) or BARE_STREET.match(after):
                continue                                    # "time out 1458", "60, 62 minutes", "6462 Example Way"
            tokens = BARE_TOKEN.findall(m.group(0))
            if len(tokens) == 1 and (not SPLIT_NEXT.match(after) or SPLIT_NOT_AFTER.search(before)):
                continue                                    # "6462, Example Street", "responding to 6462": not a list
            codes: list[tuple[int, str]] = []
            for t in BARE_TOKEN.finditer(m.group(0)):
                n, at = t.group(0), m.start() + t.start()
                if len(n) == 4 and n not in self.bare:      # "6462": 64 and 62
                    codes += [(at, self.bare.get(n[:2], "")), (at + 2, self.bare.get(n[2:], ""))]
                else:
                    codes.append((at, self.bare.get(n, "")))
            if len({c for _, c in codes}) >= 2 and all(c for _, c in codes):     # two units: never "1414", "64, 64"
                out += codes
        return out

    def _whose(self, before: str) -> str:
        """The town or department named right before a base ("16 Rye headquarters": Rye; "Rye FD headquarters",
        "Rye's base", "Rye Brook headquarters": Rye Brook, the longest name), '' when none is (across a comma or a
        sentence's end it never is: "Rye. Headquarters ..."). Another service's ("Rye PD headquarters", "EMS base",
        "police headquarters") is never ours: "<town> PD" or "PD". before: the text just before the base (a window)."""
        cut = max((m.end() for m in QUALIFIER_BREAK.finditer(before)), default=0)
        w = list(_words(before[cut:]))[-(self.longest + 4):]
        agency = ""
        while w and w[-1] in QUALIFIER_FILLER | AGENCY_FILLER:
            if w[-1] in AGENCY_FILLER and w[-1] != "p":
                agency = "PD" if w[-1] in ("pd", "police") else "EMS"
            w.pop()
        for n in range(min(self.longest, len(w)), 0, -1):
            t = self.towns.get(tuple(w[-n:]))
            if t:
                return f"{t} {agency}" if agency else t
        return agency

    def _addressed_elsewhere(self, text: str) -> bool:
        """The transmission is to another department: its first words (past "60 Control to", "60's to") name another
        town or department ("Harrison, 60 Control ...", "60's to Rye ..."), never a street ("Harrison Avenue ...")."""
        rest = text[ADDRESSEE.match(text).end():]
        rest = rest[:next((m.start() for m in QUALIFIER_BREAK.finditer(rest)), len(rest))]
        w = _words(rest)
        for n in range(min(self.longest, len(w)), 0, -1):
            t = self.towns.get(w[:n])
            if t:
                end = re.match(r"\W*" + r"\W+".join(map(re.escape, w[:n])), rest, re.I)
                return t not in self.ours and not (end and ADDRESSEE_STREET.match(rest[end.end():]))
        return False

    def _addressee_end(self, text: str, lead: int) -> int:
        """Where the addressees end: only towns, departments, numbers, "and" and bases from the addressee's start
        ("60s to Rye headquarters Rye base", "Rye and headquarters, 60 Control", "16 Rye headquarters"), up to a comma,
        a sentence's end or any other word ("60 Control to headquarters relocate ...")."""
        stop = QUALIFIER_BREAK.search(text, lead)
        end = stop.start() if stop else len(text)
        for w in re.finditer(r"[a-z0-9]+", text[lead:end], re.I):
            x = w.group(0).lower()
            if not (x.isdigit() or x in ADDRESSEE_WORDS or x in self.town_words):
                return lead + w.start()
        return end

    def _base_ours(self, text: str, rx: re.Pattern) -> bool:
        """A base phrase ("headquarters", "HQ", "base") is ours when one is named ours ("Port Chester headquarters",
        "PC base", "Rye Brook headquarters"); else by whom the transmission is to: a bare base among its addressees
        is ours ("60 Control to headquarters, ... cover Rye headquarters", "Rye and headquarters, 60 Control, mutual
        aid"), only others' bases there never are ("60s to right headquarters right face.": read_rye, "16 Rye
        headquarters."). With no base among the addressees: ours when every one is bare and the transmission isn't
        to another department ("Harrison, 60 Control, contact headquarters" isn't)."""
        text = read_rye(text)
        hits = [m.start() for m in rx.finditer(text)]
        whose = [self._whose(text[max(0, at - WHOSE_WINDOW):at]) for at in hits]
        if not whose:
            return False
        if any(w in self.ours for w in whose):
            return True
        lead = ADDRESSEE.match(text).end()
        end = self._addressee_end(text, lead)
        addressed = [w for at, w in zip(hits, whose) if lead <= at < end]
        if addressed:
            return not all(addressed)
        return not any(whose) and not self._addressed_elsewhere(text)

    @classmethod
    def of(cls, cfg: FeedCfg) -> "Matcher":
        return cls(cfg.phrases, cfg.units, cfg.kinds, cfg.towns, cfg.ours, cfg.short, cfg.raise_words)

    def _short_ours(self, text: str, talker: bool = False) -> str:
        """One of our short names said as 60 Control raising us: "PC" / "RB" (as written or "P.C.", "P C") at the
        addressee ("60 Control to PC", "60s to RB", "PC, 60 Control", "Harrison and PC, 60 Control"), or followed by a
        raise word ("PC base", "P.C. Command", "RB units", "PC Ambulance"); with FD it is ours anywhere ("RBFD", "PC
        FD"). Never inside another word ("PCPD", "UPC"), another town's ("Rye PC base"), nor another agency ("PC PD",
        "PC EMS", "PC Ambulance", "PC Rye EMS"). talker: a radio's alias, never an addressee nor raising anyone: ours only
        with FD ("PCFD-2391", "PC-FD"), never "PC CAR 1" or "PC-EMS5-M" (the unit codes of ours: match's units)."""
        lead = end = None
        for n, rx in self.short:
            for m in rx.finditer(text):
                if AGENCY_AFTER.match(text, m.end()):
                    continue                                           # "PC PD", "PC EMS": another agency
                w = self._whose(text[max(0, m.start() - WHOSE_WINDOW):m.start()])
                if w and w not in self.ours:
                    continue                                           # another town's ("Rye PC base")
                if m.group("fd"):
                    return n + "FD"
                if talker:
                    continue
                if self.raise_re and self.raise_re.match(text, m.end()):
                    return n
                if lead is None:
                    lead = ADDRESSEE.match(text).end()
                    end = self._addressee_end(text, lead)
                if lead <= m.start() < max(end, lead + 1):
                    return n
        return ""

    def calls_dept(self, text: str) -> str:
        """The department or a headquarters of ours as the one being called: its name (a phrase or a short name) among
        the transmission's addressees, with no unit of ours named before it; '' for a call to a unit or to anyone else."""
        text = read_rye(text or "")
        lead = CALLED.match(text).end()
        end = max(self._addressee_end(text, lead), lead + 1)
        hits = [(m.start(), p) for p, rx, base in self.phrases for m in rx.finditer(text)
                if not base or self._base_ours(text, rx)]
        hits += [(m.start(), n + ("FD" if m.group("fd") else "")) for n, rx in self.short for m in rx.finditer(text)
                 if not AGENCY_AFTER.match(text, m.end())]
        for at, name in sorted(hits, key=lambda h: h[0]):
            w = self._whose(text[max(0, at - WHOSE_WINDOW):at])
            if lead <= at < end and (not w or w in self.ours) and not self.units_named(text[:at]):
                return name
        return ""

    def another_department(self, text: str) -> bool:
        """An announced page's words name another department and not us: another town of the lists (never a street's
        name, "Harrison Avenue") or a unit that isn't ours, and nothing of ours, our own towns' misheard forms
        included (cad/fulldept.py _MISHEARD). No name at all, or one not understood: False."""
        from sizeup.cad.fulldept import _MISHEARD
        heard = text or ""
        for name, forms in _MISHEARD:
            heard = re.sub(rf"\b(?:{forms})\b", name, heard, flags=re.I)
        if self.match(heard):
            return False
        if OTHER_UNIT.search(heard):
            return True
        found = list(re.finditer(r"[a-z0-9]+", heard, re.I))
        i = 0
        while i < len(found):
            for n in range(min(self.longest, len(found) - i), 0, -1):
                town = self.towns.get(tuple(m.group(0).lower() for m in found[i:i + n]))
                if town:
                    if town not in self.ours and not ADDRESSEE_STREET.match(heard, found[i + n - 1].end()):
                        return True
                    i += n - 1
                    break
            i += 1
        return False

    def match(self, text: str = "", talker: str = "", rig: str = "", short: bool = True) -> str:
        """short=False: our short names don't count (a page: judged by its tones, sizeup/cad/sources.py consider_radio;
        "6 PC Rye EMS ..." is the ambulance's page). The full names (phrases) and units do."""
        for r in (x.strip() for x in (rig or "").split(",")):
            if r in self.codes:
                return r
        hay = f"{talker or ''}\n{text or ''}"
        for p, rx, base in self.phrases:
            if (any(self._base_ours(s, rx) for s in (talker or "", text or "")) if base else rx.search(hay)):
                return p
        for s, alias in ((talker or "", True), (text or "", False)) if short else ():
            if s and (n := self._short_ours(s, alias)):
                return n
        found = [(m.start(), c) for c, rx in self.units if (m := rx.search(hay))]
        return min(found)[1] if found else ""          # the first one named


class Feed:
    def __init__(self, store, lists, has_clip=lambda cid: False, paging: tuple[str, ...] = ("South 2",)):
        """lists: the Lists, or a function returning the current ones (Settings edits replace them:
        the units matched follow). paging: the channels whose rows are pages."""
        self.store, self.has_clip, self.paging = store, has_clip, tuple(paging)
        self._lists = lists if callable(lists) else (lambda: lists)
        self._for = None
        self._refresh()

    def names_ours(self, text: str, bare_lists: bool = False) -> list[str]:
        self._refresh()
        return self.matcher.units_named(text, bare_lists)

    def _rings(self, start: float) -> list[dict]:
        """Phone pre-alerts (sizeup/prealert.py) that rang in the minutes around a flagged page and weren't matched."""
        try:
            return self.store.q("SELECT id, at, status FROM prealerts WHERE test = 0 AND status IN ('open', 'expired') "
                                "AND ntfy_id NOT LIKE 'button:%' "     # (the app's button only: no phone rang)
                                "AND at BETWEEN ? AND ? ORDER BY at", (start - PREALERT_BEFORE_S, start + PREALERT_AFTER_S))
        except Exception:
            return []                     # no pre-alerts here (a station, or not set up)

    def _refresh(self) -> None:
        L = self._lists()
        if L is not self._for:
            self.cfg = load_cfg(L)
            self.matcher = Matcher.of(self.cfg)
            self._for = L

    def shows(self, row: dict) -> bool:
        """Whether state()'s rows() may hold this transmission ({talkgroup, channel, system}): the same test as its query.
        Anything it can't tell: yes (Comms.record then rebuilds the console's state, as for any write)."""
        try:
            self._refresh()
            tg = row.get("talkgroup")
            if tg is None:
                return str(row.get("channel") or "") in self.paging
            return int(tg) in {int(x) for x in self.cfg.talkgroups} and str(row.get("system") or "") in ("", COUNTY)
        except Exception:  # noqa: BLE001
            return True

    def rows(self, limit: int | None = None, talkgroups: tuple[int, ...] | None = None) -> list[dict]:
        """The newest transmissions on the feed's talkgroups, newest first, each with pc (why it is
        talking to us, '' if not), has_audio and the events it is linked to."""
        self._refresh()
        tgs = tuple(talkgroups or self.cfg.talkgroups)
        n = max(1, min(int(limit or self.cfg.limit), MAX_LIMIT))
        pg = self.paging
        # (another P25 system's rows never: a talkgroup number alone doesn't say whose it is, #409)
        rows = self.store.q(f"SELECT * FROM radio_traffic WHERE (talkgroup IN ({','.join('?' * len(tgs))}) "
                            f"AND system IN ('', '{COUNTY}')) "
                            + (f"OR (talkgroup IS NULL AND channel IN ({','.join('?' * len(pg))})) " if pg else "")
                            + "ORDER BY start DESC, turn DESC LIMIT ?", (*tgs, *pg, n))
        if not rows:
            return rows
        calls = sorted({r["call_id"] for r in rows if r["call_id"]})
        turns: dict[str, list[dict]] = {}       # call id -> its rows in air order (call_order)
        if calls:
            for s in self.store.q(f"SELECT id, call_id, turn, start, talker, rig, radio_id, dispatcher, text "
                                  f"FROM radio_traffic WHERE call_id IN ({','.join('?' * len(calls))})", calls):
                turns.setdefault(s["call_id"], []).append(s)
            turns = {c: call_order(v) for c, v in turns.items()}
        ev = events_of(self.store, [r["id"] for r in rows])
        for r in rows:
            _tones(r, pg, self.matcher.units_named)
            if r["names_ours"]:
                rings = self._rings(r["start"])
                r["prealert"] = rings[-1] if rings else None
            r["pc"] = self.page_pc(r) if r["page"] else self.pc(r, turns)
            r["events"] = ev.get(r["id"], [])
            r["has_audio"] = self.has_clip(r["id"])
        return with_alarms(self.store, rows)       # the emergency button / a mayday on the row (#128)

    def page_pc(self, r: dict) -> str:
        """Why a page is to us: its tones' department(s) when they are ours; '' for any other page, whatever
        its text says ("Port Chester" on a Fairview page is mutual aid, not an event), so the accent means
        one thing in the feed: an event of ours."""
        if r["page"] == "ours":
            return ", ".join(dict.fromkeys(n for t in r["tones"] if t.get("ours") and not t.get("other_page")
                                           for n in t.get("names") or []))
        return ""

    def pc(self, r: dict, turns: dict[str, list[dict]]) -> str:
        why = self.matcher.match(r["text"], r["talker"], r["rig"])
        if why or not r["dispatcher"] or not r["call_id"] or r["turn"] is None:
            return why
        order = turns.get(r["call_id"]) or []
        i = next((n for n, s in enumerate(order) if s["id"] == r["id"]), None)   # (by id: a cut's pieces share a turn)
        if i is None:
            return ""
        for step in (-1, 1):                                  # 60 Control answering (or calling) one of ours
            s = call_neighbour(order, i, step)                # (an unknown radio's key-up looked past)
            if s and not s["dispatcher"]:
                w = self.matcher.match(s["text"], s["talker"], s["rig"])
                if w:
                    return f"answering {w}" if step < 0 else f"calling {w}"
        return ""

    def state(self) -> dict:
        rows = self.rows()
        tg = [r for r in rows if r["talkgroup"] is not None]
        ch = tg[0]["channel"] if tg else ""
        if tg and len(self.cfg.talkgroups) > 1:
            ch = next((r["channel"] for r in tg if r["talkgroup"] == self.cfg.talkgroups[0]), ch)
        return {"title": self.cfg.title, "talkgroups": list(self.cfg.talkgroups), "limit": self.cfg.limit,
                "channel": ch, "rows": rows}
