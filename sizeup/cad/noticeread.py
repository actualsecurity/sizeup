"""What a notice's comments say is out, and until when (rules only, no model). Pure: sizeup/cad/notices.py applies it.

    read([(at, text)], tz) -> Read | None

what     "Alarm offline", "System on test", "Sprinkler offline", "Offline", "Coverage", or one of TOPICS ("Road
         closure", ...); "Notice" when two fit; '' when none does
until    the end time (epoch), after the time of the comment that said it and at most MAX_AHEAD_S later
open_ended   out, with no end time given
ended    a later word ended it ("back online", "all clear", "off test"); never one naming hydrants or units, save
         that units back in service end a coverage notice
tied     it is about the building: anything but coverage (the department's) and news of units

Any clear "until <time>" is read, whatever it is about (what ''). The comments are read in time order. A time that
cannot be settled ("until 6", "until morning") after offline, test or shut words means out with no end given; anywhere
else it changes nothing. The feed's own system lines ("** ...") are skipped."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

MAX_AHEAD_S = 30 * 86400.0
TEXT_MAX = 500

_DAY_NAMES = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
_WEEKDAY = (r"(?P<{0}>MON(?:DAY)?|TUE(?:S(?:DAY)?)?|WED(?:NESDAY)?|THU(?:R(?:S(?:DAY)?)?)?|FRI(?:DAY)?|SAT(?:URDAY)?"
            r"|SUN(?:DAY)?)\b")
_TOMORROW = r"(?P<{0}>TOMORROW|TOMMORROW|TMRW|TMW)\b"
_DATE = r"(?P<{0}>\d{{1,2}}/\d{{1,2}}(?:/(?:\d{{4}}|\d{{2}}))?)(?![\d/])"


def _day(tag: str) -> str:
    return "(?:" + "|".join(p.format(f"{k}{tag}") for k, p in (("wd", _WEEKDAY), ("tm", _TOMORROW), ("md", _DATE))) + ")"


_HRS = r"(?:\s*H(?:OU)?R[SZ]*\b)"
_AMPM = r"(?:\s*(?P<ampm>[AP])\.?\s?M\b\.?)"
_CLOCK = (r"(?:(?P<named>(?:12\s*)?NOON|(?:12\s*)?MIDNIGHT)\b"
          rf"|(?P<h>\d{{1,2}}):(?P<m>\d{{2}})(?!\d){_AMPM.replace('ampm', 'ampm1')}?(?P<hrs1>{_HRS})?"
          rf"|(?P<mil>\d{{3,4}})(?!\d){_AMPM.replace('ampm', 'ampm2')}?(?P<hrs2>{_HRS})?"
          rf"|(?P<hh>\d{{1,2}}){_AMPM.replace('ampm', 'ampm3')})(?![A-Z0-9:])")
TIME = re.compile(r"^[\s:,~]*(?:(?:APPROX(?:IMATELY)?|APPX|ABOUT|AROUND|AT|THE)\b\.?\s*)*"
                  rf"(?:{_day('1')}\s*,?\s*(?:(?:AT\b|@)\s*)?)?(?:{_CLOCK})?(?:\s*,?\s*(?:ON\s+)?{_day('2')})?")
# more after the time that makes it two times ("1500-1600", "3 OR 4")
RANGE = re.compile(r"^\s*(?:-|/|&|OR\b|TO\b|AND\b)\s*\d")
# words about a time that rules can't settle
VAGUE = re.compile(r"^[\s:,~]*(?:(?:APPROX(?:IMATELY)?|ABOUT|AROUND|AT|THE|THIS|LATE|EARLY)\b\.?\s*)*"
                   r"(?:\d|MORNING|AFTERNOON|EVENING|TONIGHT|NIGHT|WEEKEND|WEEK\b|NEXT\b|END\b|LATER\b|DARK\b|DAY\b|"
                   r"TOMORROW|MONTH\b|CLOSE OF|COB\b|EOD\b|AM\b|PM\b)")
UNTIL = re.compile(r"\b(?:UNTILL?|TILL?|THRU|THROUGH)\b|'TIL\b")
FURTHER = re.compile(r"\bUFN\b|\bFURTHER NOTICE\b|\bINDEFINITELY\b")
BACK_AT = re.compile(r"\b(?:WILL|SHOULD|EXPECTED TO|TO)\b[^.;,]{0,20}?\bBACK (?:ONLINE|IN SERVICE)\s+(?:AT|BY)\b")
END = re.compile(r"\b(?:NOT|NO LONGER) OFFLINE\b|\bBACK ONLINE\b|\bBACK IN SERVICE\b|\bALL CLEAR\b|\bOFF TEST(?:ING)?\b|"
                 r"\b(?:RESTORED|RETURNED) TO (?:NORMAL|SERVICE)\b")
# a road open again, only when the words can't mean less (a closure wrongly ended is worse than one that stays):
# "ROAD REOPENED", "REOPENED", "SAMPLE RD BACK OPEN", "ROAD IS NOW OPEN", or "ROAD OPEN" and nothing else
_ROAD = r"(?:ROAD|ROADWAY|STREET|BRIDGE|RAMP|RD|ST|AVE)"
ROAD_OPEN = re.compile(rf"(?:^|\b{_ROAD}\b[^.;,]{{0,20}}?)\b(?:RE-?OPENED|BACK OPEN)\b|\b{_ROAD} IS NOW OPEN\b|"
                       r"^ROAD OPEN\W*$")
# ... never with a time, one to come, a limit, a denial, a question, or anything said to be closed
NOT_OPEN = re.compile(r"\b(?:AT|BY|UNTILL?|TILL?|ETA|EXPECT\w*|WILL|SHOULD|TO BE|WHEN|ONCE|IF|NOT|NO|LANES?|ALTERNAT\w*|"
                      r"LOCAL|ONE|OTHERS?|DETOUR\w*|PARTIAL\w*|PART|SOME|ONLY|EXCEPT|BUT|SIDE|DIRECTION|\w+BOUND|CLOSED|"
                      r"CLOSURE|SHUT|BLOCKED|UNABLE|CANNOT|TRYING|ASK\w*|REQUEST\w*|WHETHER)\b|^\W*(?:IS|ARE|HAS|GET|CAN)\b|"
                      r"N'T\b|\?|\b\d{1,2}:\d{2}\b|\b\d{4}\b")
SHUT_AGAIN = re.compile(r"\b(?:CLOSED|CLOSURE|RE-?CLOSED|SHUT)\b")      # after a reopening
UNIT_IS = re.compile(r"\b[A-Z]{1,3}\d{1,3}\b[^.;,]{0,10}\bI/S\b")
# whose "back in service" it is (_ends)
ALARM_WORDS = re.compile(r"\b(?:ALARMS?|SYSTEMS?|PANEL|SPRINKLERS?)\b")
UNIT_WORDS = re.compile(r"\bUNITS?\b|\b[A-Z]{1,3}\d{1,3}\b|^\W*\d{2,4}\W")
NOT_SUBJECT = re.compile(r"\bPER\b.*|^.*\b(?:ADVISE[SD]?|ADV|STATE[SD]?|REPORT[SED]*|SAYS|CALLED)\b|\bAS OF\b[\s\d:]*(?:HRS?)?|"
                         r"\b(?:AT|BY)\s+[\d:]+\s*(?:HRS?)?|\b(?:IT|IS|ARE|WAS|ALL|NOW|HAS|HAVE|BEEN|BEING|THE|A|AN|AND|"
                         r"PLACED|PUT|RESET|RESTORED|FIRE|UNIT IS)\b")
AFTER_OTHER = re.compile(r"^[\s:,-]*(?:(?:ON|FOR)\s+)?(?:(?P<hyd>HYDRANTS?\b|HYD\b)|(?P<unit>UNITS?\b|[A-Z]{1,3}\d{1,3}\b))")
# ... unless what comes before says it has not happened
NOT_YET = re.compile(r"\b(?:NOT|WILL|SHOULD|UNTIL|TIL|TILL|WHEN|ONCE|EXPECTED|IF|UNABLE|CANNOT|CAN'?T|WON'?T|AWAITING|"
                     r"BEFORE|TO BE)\b[^.;,]{0,28}$")
# ... or it is asked for, told to be done, or only partly so (when in doubt: not ended, and it runs to its time)
_DO = r"(?:PUT|PLACE|RESTORE|RESET|GET|BRING|RETURN|HAVE)\b"
ASKED = re.compile(rf"\b(?:TO\s+{_DO}|(?:PLEASE|PLS|PLZ)\s+(?:{_DO}|CALL\b)|MUST|NEEDS?|ASK(?:ED|ING)?|"
                   r"REQUEST(?:ED|ING|S)?|TRYING|PARTIAL(?:LY)?|PART OF|SOME|ONLY)\b|"
                   r"^\W*(?:PUT|PLACE|RESTORE|RESET AND)\b")
IN_PART = re.compile(r"\b(?:PARTIAL(?:LY)?|EXCEPT|BUT|ONLY)\b")
CLAUSE = re.compile(r"[.;,]|\s-\s")
OFFLINE = re.compile(r"\bOFFLINE\b")
ON_TEST = re.compile(r"\b(?:ON TEST(?:ING)?|IN TEST MODE|TEST MODE|(?:ALARM|SYSTEM|PANEL) TESTING)\b")
SHUT = re.compile(r"\b(?:ALARM|SYSTEM|SPRINKLERS?|PANEL)\b[^.;]{0,24}?\b(?:OUT OF SERVICE|OOS|SHUT ?DOWN|SHUT OFF|"
                  r"DISABLED|IS DOWN)\b")
COVERING = re.compile(r"\b(?:IS|ARE|WILL BE) COVERING\b|\bCOVERING\b[^.;]{0,80}?\b(?:UNTIL|TILL?)\b|\bCOVERAGE\b")
# the other kinds, by the names the notification sub-types have (lists.py DEFAULT_NOTIF_KINDS)
TOPICS = (
    ("Hydrants OOS", re.compile(r"\bHYD(?:RANT)?S?\b[^.;]{0,30}?\b(?:OOS|OUT OF SERVICE|SHUT|BROKEN|OFFLINE|DEFECTIVE)\b")),
    ("Road closure", re.compile(r"\b(?:ROAD|STREET|LANE|BRIDGE|RAMP|AVE|ST|RD)S?\b[^.;]{0,30}?\b(?:CLOSED|CLOSURE|SHUT)\b|"
                                r"\bCLOSED TO TRAFFIC\b")),
    ("Water main", re.compile(r"\bWATER MAIN\b|\bNO WATER\b|\bWATER\b[^.;]{0,20}?\b(?:OFF|SHUT|BREAK)\b")),
    ("Gas / utility work", re.compile(r"\bGAS\b[^.;]{0,25}?\b(?:WORK|LEAK|MAIN|REPAIRS?|BLEED\w*|VENTING)\b|\bVENTING\b|"
                                      r"\bUTILITY (?:WORK|CREWS?|REPAIRS?)\b")),
    ("Drill / training", re.compile(r"\b(?:DRILL|TRAINING)\b")),
)
SUBJECTS = (("Sprinkler", re.compile(r"\bSPRINKLERS?\b")), ("Alarm", re.compile(r"\b(?:ALARM|PANEL)\b")),
            ("System", re.compile(r"\bSYSTEM\b")))


@dataclass(frozen=True)
class Read:
    what: str = ""
    until: float | None = None
    open_ended: bool = False
    ended: bool = False
    tied: bool = True
    since: float | None = None       # when it was first said to be out
    said: float | None = None        # the time of the comment that last changed until / open_ended / ended
    by: int = -1                     # ... and its place in the list given
    alarm: str = ""                  # ended: what the ending words name, "Sprinkler" | "Alarm" | "System" | ''


def normal(text) -> str:
    """Upper case, one space, the leading mark off, "off line" / "on line" as one word."""
    s = " ".join(str(text or "")[:TEXT_MAX].upper().split()).lstrip("~-> ")
    s = re.sub(r"\bOFF[ -]LINE\b", "OFFLINE", s)
    return re.sub(r"\b(BACK )?ON[ -]LINE\b", lambda m: (m.group(1) or "") + "ONLINE", s)


def _at(day: date, hour: int, minute: int, tz, after: float) -> float | None:
    """That local time after `after` (a repeated hour: the first of the two that is), else None."""
    for fold in (0, 1):
        t = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz, fold=fold).timestamp()
        if t > after:
            return t
    return None


def _clock(m: re.Match) -> tuple[int, int] | None | bool:
    """(hour, minute); None: no time of day was written; False: one that can't be settled."""
    if m["named"]:
        return (12, 0) if "NOON" in m["named"] else (0, 0)
    ampm = m["ampm1"] or m["ampm2"] or m["ampm3"]
    if m["h"] is not None:
        hour, minute, raw = int(m["h"]), int(m["m"]), m["h"]
        clear = hour > 12 or raw.startswith("0") or bool(m["hrs1"])
    elif m["mil"] is not None:
        hour, minute = divmod(int(m["mil"]), 100)
        clear = len(m["mil"]) == 4 or bool(m["hrs2"])
    elif m["hh"] is not None:
        hour, minute, clear = int(m["hh"]), 0, False
    else:
        return None
    if minute > 59:
        return False
    if ampm:
        return (hour % 12 + (12 if ampm == "P" else 0), minute) if 1 <= hour <= 12 else False
    if not clear or hour > 24 or (hour == 24 and minute):
        return False
    return hour % 24, minute


def _when(rest: str, said: float, tz) -> tuple[str, float | None]:
    """The words after "until": ("at", time) | ("unsettled", None) | ("none", None): no time was written."""
    m = TIME.match(rest)
    clock = _clock(m)
    wd, tm, md = (m[f"{k}1"] or m[f"{k}2"] for k in ("wd", "tm", "md"))
    if clock is None and not (wd or tm or md):
        return ("unsettled" if VAGUE.match(rest) else "none"), None
    after = rest[m.end():]
    if clock is False or RANGE.match(after) or after[:1].isalnum():
        return "unsettled", None
    now = datetime.fromtimestamp(said, tz)
    hour, minute = clock if clock else (23, 59)          # a day alone: to its end
    if md:
        part = [int(x) for x in md.split("/")]
        year = now.year if len(part) < 3 else part[2] + (2000 if part[2] < 100 else 0)
        t = _at(date(year, part[0], part[1]), hour, minute, tz, said)
        if t is None and len(part) < 3:
            t = _at(date(year + 1, part[0], part[1]), hour, minute, tz, said)
    elif tm:
        t = _at(now.date() + timedelta(days=1), hour, minute, tz, said)
    elif wd:
        ahead = (_DAY_NAMES.index(wd[:3]) - now.weekday()) % 7
        t = _at(now.date() + timedelta(days=ahead), hour, minute, tz, said) if ahead or clock else None
        t = t or _at(now.date() + timedelta(days=ahead + 7), hour, minute, tz, said)
    else:
        t = _at(now.date(), hour, minute, tz, said) or _at(now.date() + timedelta(days=1), hour, minute, tz, said)
    if t is None or t - said > MAX_AHEAD_S:
        return "unsettled", None
    return "at", t


def _time(s: str, said: float, tz) -> tuple[str, float | None]:
    """What a comment says of the end: ("at", t) | ("open", None) | ("unsettled", None) | ("none", None)."""
    if FURTHER.search(s):
        return "open", None
    got = ("none", None)
    for m in [*BACK_AT.finditer(s), *UNTIL.finditer(s)]:
        kind, t = _when(s[m.end():], said, tz)
        if kind == "at":
            got = kind, t
        elif kind == "unsettled" and got[0] != "at":
            got = kind, t
    return got


def _ends(s: str, m: re.Match) -> str:
    """Whose end the words are: "yes" (the alarm's, or nothing else is named) | "units" (some rig's: it ends only a
    coverage notice) | "" (something else's)."""
    after = AFTER_OTHER.match(s[m.end():])
    if after:
        return "units" if after["unit"] else ""
    for part in reversed(re.split(r"[.;,]|\s-\s", s[:m.start()])):
        if ALARM_WORDS.search(part):
            return "yes"
        rest = NOT_SUBJECT.sub(" ", part)
        if re.search(r"[A-Z0-9]", rest):
            if re.search(r"\bHYD(?:RANT)?S?\b", rest):
                return ""
            return "units" if UNIT_WORDS.search(f" {rest} ".strip() + " ") else ""
    return "yes"


def _done(s: str, m: re.Match) -> bool:
    """The ending words say it has happened, all of it: not one to come, asked for, told to be done or in part."""
    return not (NOT_YET.search(s[:m.start()]) or ASKED.search(CLAUSE.split(s[:m.start()])[-1])
                or IN_PART.search(CLAUSE.split(s[m.end():])[0])
                or re.match(r"[^.;,]{0,40}\?", s[m.end():]))             # ... nor a question


_ALARM = r"(?:FIRE )?(?:ALARMS?|PANEL)(?: SYSTEMS?)?"
_SPR = r"SPRINKLERS?(?: SYSTEMS?)?"
_AND = r"\s*(?:\bAND\b|&|\+|/)\s*(?:THE )?"
BOTH = re.compile(rf"\b(?:{_ALARM}{_AND}{_SPR}|{_SPR}{_AND}{_ALARM})\b")


def _named_in(s: str, m: re.Match) -> str:
    """What the ending words name: their clause, else one before it that says nothing else."""
    after = CLAUSE.split(s[m.end():])[0]
    for i, part in enumerate(reversed(CLAUSE.split(s[:m.start()]))):
        words = f"{part} {m[0]} {after}" if not i else part
        name = "System" if BOTH.search(words) else next((n for n, rx in SUBJECTS if rx.search(words)), "")
        if name or re.search(r"[A-Z0-9]", NOT_SUBJECT.sub(" ", part)):
            return name
    return next((n for n, rx in SUBJECTS if rx.search(after)), "")


def _one(text, said: float, tz) -> tuple[str, str, str, tuple[str, float | None]]:
    """One comment: ("yes" | "units" | '' as _ends, "offline" | "on test" | "coverage" | '', its subject (of an end: what
    the ending words name), its end time)."""
    s = normal(text)
    if not s or s.startswith("**") or s == "(NONE)":
        return "", "", "", ("none", None)
    ends = [m for m in END.finditer(s) if _done(s, m)]
    starts = [(m.start(), kind) for kind, rx in (("offline", OFFLINE), ("offline", SHUT), ("on test", ON_TEST),
                                                 ("coverage", COVERING))
              for m in rx.finditer(s) if not any(e.start() <= m.start() < e.end() for e in ends)]
    last = max((e.start() for e in ends if not starts or e.start() > max(p for p, _ in starts)), default=None)
    whose = [_ends(s, e) for e in ends if last is not None and e.start() <= last]
    whose += ["units"] * bool(UNIT_IS.search(s))
    if "yes" in whose:
        return "yes", "", next((n for e in ends if (n := _named_in(s, e))), ""), ("none", None)
    if "units" in whose and not starts:
        return "units", "", "", ("none", None)
    kinds = [k for _, k in starts]
    state = next((k for k in ("offline", "on test", "coverage") if k in kinds), "")
    subject = next((name for name, rx in SUBJECTS if rx.search(s)), "")
    return "", state, subject, _time(s, said, tz)


def _name(state: str, subject: str, topics: set) -> str:
    """What to call it, never a guess: the one kind the words say, "Notice" when they say two, '' when none."""
    mine = "Coverage" if state == "coverage" else f"{subject} {state}" if state and subject else ""
    if mine:
        return "Notice" if topics else mine
    if len(topics) > 1:
        return "Notice"
    if topics:
        return next(iter(topics))
    return "Offline" if state == "offline" else "On test" if state else ""


def read(comments, tz) -> Read | None:
    """The comments [(at, text)] in time order. None: nothing in them says anything is out, or ends it."""
    rows = []
    for i, c in enumerate(comments or ()):
        try:
            said, text = float(c[0]), c[1]
            if math.isfinite(said):
                datetime.fromtimestamp(said + 2 * MAX_AHEAD_S, tz), datetime.fromtimestamp(said - 86400, tz)
                rows.append((said, i, text))
        except (TypeError, ValueError, OverflowError, OSError):
            continue
    state = subject = ""
    until = since = changed = None
    open_ended = ended = False
    alarm = ""
    by = -1
    topics: set[str] = set()
    units = False                                            # the "until" is some rig's
    opened = None                                            # (said, place in the list): the road is open again
    for said, i, text in sorted(rows, key=lambda r: r[:2]):
        try:
            ends, kind, name, (time, t) = _one(text, said, tz)
        except (ValueError, OverflowError, OSError):     # a date that is none ("2/30")
            s = normal(text)
            ends, kind, name, time, t = "", "offline" if OFFLINE.search(s) else "", "", "unsettled", None
            name = next((n for n, rx in SUBJECTS if rx.search(s)), "")
        s = normal(text)
        if not s.startswith("**"):
            found = {name_ for name_, rx in TOPICS if rx.search(s)}
            if ROAD_OPEN.search(s) and not NOT_OPEN.search(s):
                opened = said, i
            elif "Road closure" in found or opened and SHUT_AGAIN.search(s):
                if opened:
                    found.add("Road closure")                # "CLOSED AGAIN UNTIL 2000"
                opened = None
            topics |= found
        if ends == "yes" or ends == "units" and state == "coverage":
            ended, until, open_ended, since, changed, by = True, None, False, None, said, i
            alarm = name
            continue
        if kind:
            if ended or not state:
                ended, since, state = False, said, kind
            elif kind != "coverage":
                state = kind if state == "coverage" or kind == "offline" else state
            subject = name or subject
        elif time == "none" or time != "at" and (not state or ended):
            continue
        elif ended and not state:
            ended = False                                    # a plain "until" after an end: out again
        if time == "at":
            until, open_ended, changed, by = t, False, said, i
            units = bool(UNIT_WORDS.search(f"{normal(text)} "))
        elif time == "open" or (kind and kind != "coverage" and until is None and not open_ended):
            until, open_ended, changed, by = None, True, said, i      # no time, or one that can't be settled
    if opened and not state and topics <= {"Road closure"}:     # it ends a road closure, nothing else that is said
        return Read("Road closure" if topics else "", None, False, True, True, None, opened[0], opened[1], "Road")
    if not state and not ended and until is None and not topics:
        return None
    what = _name(state, subject, topics)
    tied = state != "coverage" and not (units and not state and not topics)
    return Read(what, until, open_ended, ended, tied, since, changed, by, alarm if ended else "")
