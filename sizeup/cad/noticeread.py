"""What a notice's comments say is out, and until when (rules only, no model). Pure: sizeup/cad/notices.py applies it.

    read([(at, text)], tz) -> Read | None

what     "Alarm offline", "System on test", "Sprinkler offline", "Offline", "Coverage"; '' when nothing of the kind
until    the end time (epoch), after the time of the comment that said it and at most MAX_AHEAD_S later
open_ended   out, with no end time given
ended    a later word ended it ("back online", "all clear", "off test")
tied     it is about the building (False: about the department, as another's rigs covering)

The comments are read in time order. A time that cannot be settled ("until 6", "until morning") changes nothing: the
comment is only shown. The feed's own system lines ("** ...") are skipped."""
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
END = re.compile(r"\b(?:NOT|NO LONGER) OFFLINE\b|\bBACK ONLINE\b|\bBACK IN SERVICE\b|\bALL CLEAR\b|\bOFF TEST(?:ING)?\b")
# ... unless what comes before says it has not happened
NOT_YET = re.compile(r"\b(?:NOT|WILL|SHOULD|UNTIL|TIL|TILL|WHEN|ONCE|EXPECTED|IF|UNABLE|CANNOT|CAN'?T|WON'?T|AWAITING|"
                     r"BEFORE|TO BE)\b[^.;,]{0,28}$")
OFFLINE = re.compile(r"\bOFFLINE\b")
ON_TEST = re.compile(r"\b(?:ON TEST(?:ING)?|IN TEST MODE|TEST MODE|(?:ALARM|SYSTEM|PANEL) TESTING)\b")
SHUT = re.compile(r"\b(?:ALARM|SYSTEM|SPRINKLERS?|PANEL)\b[^.;]{0,24}?\b(?:OUT OF SERVICE|OOS|SHUT ?DOWN|SHUT OFF|"
                  r"DISABLED|IS DOWN)\b")
COVERING = re.compile(r"\b(?:IS|ARE|WILL BE) COVERING\b|\bCOVERING\b[^.;]{0,80}?\b(?:UNTIL|TILL?)\b|\bCOVERAGE\b")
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


def _one(text, said: float, tz) -> tuple[bool, str, str, tuple[str, float | None]]:
    """One comment: (it ends it, "offline" | "on test" | "coverage" | '', its subject, its end time)."""
    s = normal(text)
    if not s or s.startswith("**") or s == "(NONE)":
        return False, "", "", ("none", None)
    ends = [m for m in END.finditer(s) if not NOT_YET.search(s[:m.start()])
            and not re.match(r"[^.;,]{0,40}\?", s[m.end():])]                 # ... nor a question
    starts = [(m.start(), kind) for kind, rx in (("offline", OFFLINE), ("offline", SHUT), ("on test", ON_TEST),
                                                 ("coverage", COVERING))
              for m in rx.finditer(s) if not any(e.start() <= m.start() < e.end() for e in ends)]
    if ends and (not starts or max(e.start() for e in ends) > max(p for p, _ in starts)):
        return True, "", "", ("none", None)
    kinds = [k for _, k in starts]
    state = next((k for k in ("offline", "on test", "coverage") if k in kinds), "")
    subject = next((name for name, rx in SUBJECTS if rx.search(s)), "")
    return False, state, subject, _time(s, said, tz)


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
    by = -1
    for said, i, text in sorted(rows, key=lambda r: r[:2]):
        try:
            ends, kind, name, (time, t) = _one(text, said, tz)
        except (ValueError, OverflowError, OSError):     # a date that is none ("2/30")
            s = normal(text)
            ends, kind, name, time, t = False, "offline" if OFFLINE.search(s) else "", "", "unsettled", None
            name = next((n for n, rx in SUBJECTS if rx.search(s)), "")
        if ends:
            ended, until, open_ended, since, changed, by = True, None, False, None, said, i
            continue
        if kind:
            if ended or not state:
                ended, since, state = False, said, kind
            elif kind != "coverage":
                state = kind if state == "coverage" or kind == "offline" else state
            subject = name or subject
        elif not state or ended or time == "none":
            continue
        if time == "at":
            until, open_ended, changed, by = t, False, said, i
        elif time == "open" or (kind and time == "none" and until is None and not open_ended):
            until, open_ended, changed, by = None, True, said, i
    if not state and not ended:
        return None
    what = "" if not state else "Coverage" if state == "coverage" else (
        f"{subject} {state}" if subject else "Offline" if state == "offline" else "On test")
    return Read(what, until, open_ended, ended, state != "coverage", since, changed, by)
