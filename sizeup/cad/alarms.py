"""Life-safety alarms (GitHub #128): the P25 emergency button, and a mayday heard on our fire channels.

    emergency   the radio's emergency button. On an analog channel (FG1, and the PC fireground repeater
                when it is received: any FM traffic channel) an MDC-1200 emergency packet (Motorola) or a
                FleetSync one (Kenwood: radio/fleetsync.py), decoded by the live tap at the key-up
                (radio/tap.py) and again from the finished transmission: the alarm comes at the key-up,
                "emergency button (MDC)" / "(FleetSync)"; the transmission's clip and words join it.
                On P25, a transmission trunk-recorder flagged as an emergency (radio/p25.py: the call JSON's
                "emergency", or its srcList entry's). trunk-recorder 5.2.0 knows it from the control
                channel's grant, but the unit script it runs at the grant isn't told (plugins/unit_script
                passes the radio ID and talkgroup only), so sizeup learns it when the call's JSON is
                written: the station raises it then, before speech-to-text (App._call). It always counts
                when the radio is on one of our rigs (Settings > Units, the radio registry) or the
                talkgroup is one of our fire channels; on anyone else's talkgroup (a police one) it is
                a notice (`other`: "notice", the default; "alarm"; or "off").
    keyword     words in a transcript on one of our fire channels (`channels`: FG1 and the other FM
                traffic channels, Fire/EMS 15 = tg:307, Airport Incident = tg:333 by default), whole
                words, any case (KEYWORDS below; `keywords` in Settings). "..." in a phrase is up to
                GAP_WORDS words in between that don't say no ("PAR ... missing": "PAR, two missing" but not
                "PAR complete, nobody missing"). The split spelling "may day" counts only said twice
                ("may day, may day"): once it is a date.

One alarm per transmission (its traffic id): a later transcript (Amazon Transcribe after the station's
early flag, a re-run) updates the same alarm, never raises another. A transmission that ended more than
MAX_AGE_S ago raises nothing (a re-run of old traffic, a replay after a long outage): logged.

Each alarm is kept (table alarms in the CAD SQLite, 90 days) with what (the button, the words), who (talker
alias, rig, radio ID), the channel, the time, the transcript and where the words are in it, whether it was a
drill (Settings: `drill` on), the open event it belongs to and who acknowledged it when. The event: the one
the transmission is on in the communications log (comms.py: the rig's, or the one call on FG1), else an open
event the rig is assigned to; its chronology gets "EMERGENCY: E64 P1 mayday on FG1 at 14:32:10" and,
acknowledged, "...; acknowledged by Casey at 14:32:40" (kind "alarm").

An alarm stays on every console and wall board (/cad, /monitor: static/alarm.js) until someone acknowledges
it (POST /api/cad/alarm/<id>/ack: dispatchers and admins); a notice can be acknowledged the same way and
otherwise drops off after NOTICE_S. With an alerts topic ([alerts] ntfy_topic, else status_topic: notify.route())
each alarm, and its acknowledgement, is also pushed through ntfy (sizeup/notify.py; never Tapout's topics), set
by the app as `notifier` (App.notifiers' ALERTS one). Who is in it
(user, 2026-10-14: "we want it to include info on who was called or mentioned"): the talker (unit code and
name, radio ID), every unit of ours the transcript names, the channel, and the event's number and address
when it is linked: title "MAYDAY · E64 P1 (Engine 64) on FG1 · 26-000015 100 S Ridge St" (notify.Who),
body "heard: “mayday mayday, Engine 64 …” · units named: E64, L31". The screens show the same.

aircraft    an aircraft emergency near HPN from public ADS-B data (sizeup/aircraft.py, #155; user, 2026-10-14: "yes they
            should"): a squawk 7500 / 7600 / 7700 or the aircraft's own emergency status, inside the aircraft layer's
            radius below 18,000 ft. One alarm per aircraft per emergency (source "adsb", channel ADSB_CHANNEL), with its
            callsign or registration, type, what the squawk means, altitude, where it is from HPN and what it is doing
            (on_aircraft); when the emergency has not been seen for a minute it ends (aircraft_cleared): acknowledged as
            "ADS-B: squawk ended", with an "Ended" push. Marked everywhere as public ADS-B data, not an official
            notification. Drill mode marks it like any other alarm.

Runs on the CAD of record (all-in-one or the hub). A station forwarding to a hub raises nothing itself: it
sends the hub an "alarm" event for the button at the end of the call, and the transcripts as always.
"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime
from typing import Callable

from sizeup.logerr import kind as errkind
from sizeup import addrunit, logscrub, radionames
from sizeup.cad.store import OPERATOR_MAX, TZ, CadError

SECTION = "alarms"                         # settings_overrides section (audited under "system")
GAP = "..."
GAP_WORDS = 6
NEGATORS = frozenset({"no", "not", "none", "nobody", "nothing", "negative", "zero"})
KEYWORDS = ("mayday", "may day may day", "emergency traffic", "firefighter down", "fire fighter down", "member down",
            "lost firefighter", "lost fire fighter", "par ... missing", "par ... unaccounted")
OTHER = ("notice", "alarm", "off")         # the emergency button on a talkgroup that isn't ours, by someone not ours
MAX_KEYWORDS, MAX_PHRASE_CHARS, MAX_PHRASE_WORDS, MAX_CHANNELS = 50, 60, 8, 20
MAX_AGE_S = 30 * 60                        # a transmission that ended longer ago than this raises nothing
# (#927) words that came long after air (a station's fill: its whisper behind, the station cut off): an alarm labelled
# late up to MAX_AGE_S and LATE_FILL_SLACK more (#773's margin), past it a late notice (on the screens, never pushed)
LATE_FILL_SLACK = 1.1
REPEAT_S = 120                             # the same radio's button again on the same channel, its alarm still open:
                                           # the same alarm (radios repeat the emergency burst, key after key)
NOTICE_S = 15 * 60                         # a notice nobody acknowledged drops off after this
WINDOW_S = 10 * 60                         # the emergency window: its talkgroup and radio kept this long ([p25])
                                           # after the last real flag (user, 2026-10-14: "10 minutes or so")
# A flag that won't go away (#190: DOT Dispatch 1, TG 1325, kept 300 routine bus TX as an "emergency"). trunk-recorder
# 5.2.0 sets a call's flag from the grant that opened it (Call_impl's constructor; nothing sets it later, and every call
# is a new Call), so a flag on call after call is the system's: a radio left in emergency mode (each PTT is granted as
# an emergency until its user cancels it), or the talkgroup held in emergency until its console clears it. Someone
# else's (not our fire channel, not our rig): the first flags are real, then it is "stuck", raised once, and no longer
# renews the window. Our own flags are never second-guessed.
STUCK_WITHIN_S = 10 * 60                   # N: flags this close together are one radio (or talkgroup) repeating it
STUCK_REPEATS = 3                          # a radio's 3rd routine-length flag within N: stuck (the 1st and 2nd count:
                                           # an emergency is the alarm and a key-up or two, not a stream of them)
STUCK_TG_FLAGS = 6                         # 6 routine-length flags on one talkgroup within N, whatever radios: the
                                           # talkgroup is held in emergency (every grant flagged), not 6 emergencies
ROUTINE_CALL_S = 30                        # a flagged key-up this long or shorter is ordinary talk (#190's: 0-16 s);
                                           # a longer one (a hot mic held open) always counts as real
WINDOW_MAX_KEPT = 40                       # someone else's window keeps at most this many calls (with Record off):
                                           # 10 minutes of a busy dispatch talkgroup (DOT Dispatch 1: ~3 calls a
                                           # minute in #190) with room to spare; past it, routine traffic the Record
                                           # switch was set to drop. Ours: no cap.
LINKED_S = 12 * 3600                       # the app's list (unresolved): an acknowledged alarm with no all clear, on an open
UNLINKED_S = 2 * 3600                      # call this long at most (a call reopened days later), on no call this long
UNRESOLVED_MAX = 60                        # and at most this many: one is raised per transmission, and the first says who
RECENT_S = 10 * 60                         # acknowledged alarms listed this long (the screens say who and when)
KEEP_S = 90 * 86400
ADSB_CHANNEL = "ADS-B (public data)"
ADSB_NOTE = "Public ADS-B data, not official"
COLUMNS = (("source", "TEXT NOT NULL DEFAULT ''"), ("subject", "TEXT NOT NULL DEFAULT ''"),   # added after #128
           ("clear_by", "TEXT NOT NULL DEFAULT ''"), ("clear_at", "REAL"),                    # All clear, 2026-10-14
           ("stuck", "TEXT NOT NULL DEFAULT ''"),                                            # #190
           ("late", "REAL NOT NULL DEFAULT 0"),                                             # #747
           ("held", "INTEGER NOT NULL DEFAULT 1"))  # a heard mayday stays on the strip until All clear (below)
# The screens' "held" list: heard alarms acknowledged and not yet given the All clear. A database from before it holds
# every mayday ever acknowledged without one: those whose transmission ended over MAX_AGE_S before the upgrade (too old
# to raise, today) are left off (held = 0); they can still be cleared from their Radio row.
HELD_MAX = 100                             # the newest this many on the screens
WINDOW_SLACK_S = 5.0                       # a window that began later than this after an alarm ended isn't its own
TOKEN = re.compile(r"(?:[A-Za-z]\.){2,}|[A-Za-z0-9]+(?:['’][A-Za-z0-9]+)*")
CHANNEL = re.compile(r"tg:\d{1,9}|[A-Za-z0-9][A-Za-z0-9 ./_-]{0,39}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS alarms (
  id INTEGER PRIMARY KEY,
  traffic_id TEXT NOT NULL UNIQUE,      -- one alarm per transmission
  at REAL NOT NULL,                     -- the transmission's start
  end REAL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  level TEXT NOT NULL,                  -- alarm | notice
  emergency INTEGER NOT NULL DEFAULT 0, -- the emergency button (P25, MDC-1200, FleetSync)
  via TEXT NOT NULL DEFAULT '',         -- how the button came: "" (P25) | "MDC" | "FleetSync"
  keywords TEXT NOT NULL DEFAULT '[]',  -- the phrases heard (JSON list)
  spans TEXT NOT NULL DEFAULT '[]',     -- where in text: [[start, end], ...] (JSON)
  text TEXT NOT NULL DEFAULT '',
  named TEXT NOT NULL DEFAULT '[]',     -- our units the transcript names, in order (feed.py Matcher.units_named)
  channel TEXT NOT NULL DEFAULT '',     -- "FG1", "Fire/EMS 15"
  talkgroup INTEGER,
  unit TEXT NOT NULL DEFAULT '',        -- the talker as heard (P25 alias)
  rig TEXT NOT NULL DEFAULT '',
  radio_id TEXT NOT NULL DEFAULT '',
  drill INTEGER NOT NULL DEFAULT 0,
  incident_id INTEGER,
  ack_by TEXT NOT NULL DEFAULT '',
  ack_at REAL,
  source TEXT NOT NULL DEFAULT '',      -- "" (a transmission) | "adsb" (an aircraft emergency, sizeup/aircraft.py)
  subject TEXT NOT NULL DEFAULT '',     -- adsb: what the emergency is ("squawk 7700 (emergency)")
  clear_by TEXT NOT NULL DEFAULT '',    -- All clear: resolved (its emergency window closed), who and when
  clear_at REAL,
  stuck TEXT NOT NULL DEFAULT '',       -- the flag turned out stuck (#190): on whom, "BUS237 (21237)"
  late REAL NOT NULL DEFAULT 0,         -- #747: a P25 call from while sizeup was down: s after it ended it was raised
  held INTEGER NOT NULL DEFAULT 1       -- 0: from before the held list, too old to put on it
);
CREATE INDEX IF NOT EXISTS alarms_ack ON alarms(ack_at);
"""


# -- the words -----------------------------------------------------------------------------------------


def tokens(text: str) -> list[tuple[str, int, int]]:
    """(word, start, end) in text: lower case, "P.A.R." as "par", apostrophes kept ("don't")."""
    return [(m.group(0).replace(".", "").replace("’", "'").lower(), m.start(), m.end())
            for m in TOKEN.finditer(text or "")]


def phrase_items(phrase: str) -> list[str]:
    """A phrase as words and GAPs ("PAR ... missing" -> ["par", "...", "missing"])."""
    out: list[str] = []
    for part in str(phrase or "").replace("…", f" {GAP} ").split():
        if part == GAP:
            out.append(GAP)
        else:
            out += [w for w, _a, _b in tokens(part)]
    return out


def clean_phrase(phrase) -> str:
    """The phrase as kept ("PAR ... missing"); CadError with the reason."""
    if not isinstance(phrase, str):
        raise CadError("keywords: a list of phrases")
    p = " ".join(str(phrase).replace("…", f" {GAP} ").split())
    items = phrase_items(p)
    words = [w for w in items if w != GAP]
    if not words:
        raise CadError(f"keyword {phrase!r}: at least one word")
    if len(p) > MAX_PHRASE_CHARS or len(words) > MAX_PHRASE_WORDS:
        raise CadError(f"keyword {phrase[:30]!r}: at most {MAX_PHRASE_WORDS} words, {MAX_PHRASE_CHARS} characters")
    if items[0] == GAP or items[-1] == GAP or any(a == b == GAP for a, b in zip(items, items[1:])):
        raise CadError(f"keyword {phrase!r}: \"...\" goes between two words")
    return " ".join(items)


def _match_at(words: list[str], i: int, items: list[str]) -> list[int] | None:
    """The word positions items match starting at word i (GAP: up to GAP_WORDS words, none a "no")."""
    if not items:
        return []
    it = items[0]
    if it == GAP:
        for g in range(GAP_WORDS + 1):
            if i + g > len(words) or (g and words[i + g - 1] in NEGATORS):
                return None
            got = _match_at(words, i + g, items[1:])
            if got is not None:
                return got
        return None
    if i < len(words) and words[i] == it:
        rest = _match_at(words, i + 1, items[1:])
        return None if rest is None else [i, *rest]
    return None


def find(text: str, phrases) -> tuple[list[str], list[list[int]]]:
    """(the phrases heard, in the order given; the [start, end] of every matched word in text, merged)."""
    toks = tokens(text)
    words = [w for w, _a, _b in toks]
    heard: list[str] = []
    marks: set[int] = set()
    for phrase in phrases:
        items = phrase_items(phrase)
        if not items:
            continue
        hit = False
        for i in range(len(words)):
            got = _match_at(words, i, items)
            if got:
                hit = True
                marks.update(got)
        if hit:
            heard.append(" ".join(items))
    spans: list[list[int]] = []
    for k in sorted(marks):
        a, b = toks[k][1], toks[k][2]
        if spans and spans[-1][1] >= a - 1 and k - 1 in marks:     # neighbouring words: one mark
            spans[-1][1] = b
        else:
            spans.append([a, b])
    return heard, spans


def clean(key: str, value):
    """One setting as kept; CadError with the reason."""
    if key == "keywords":
        if not isinstance(value, list) or len(value) > MAX_KEYWORDS:
            raise CadError(f"keywords: a list of at most {MAX_KEYWORDS} phrases")
        out: list[str] = []
        for p in value:
            p = clean_phrase(p)
            if p not in out:
                out.append(p)
        return out
    if key == "channels":
        if not isinstance(value, list) or len(value) > MAX_CHANNELS:
            raise CadError(f"channels: a list of at most {MAX_CHANNELS} channels (\"FG1\", \"tg:307\")")
        out = []
        for c in value:
            c = " ".join(str(c).split()) if isinstance(c, (str, int)) else ""
            if c.isdigit():
                c = f"tg:{c}"
            if not CHANNEL.fullmatch(c):
                raise CadError(f"channels: {c!r} is not a channel label (\"FG1\") or talkgroup (\"tg:307\")")
            if c not in out:
                out.append(c)
        return out
    if key == "other":
        if value not in OTHER:
            raise CadError(f"other: {', '.join(OTHER)}")
        return value
    if key == "drill":
        if not isinstance(value, bool):
            raise CadError("drill: true or false")
        return value
    raise CadError("key: keywords, channels, other or drill")


def _hms(at: float | None) -> str:
    return datetime.fromtimestamp(at, TZ).strftime("%H:%M:%S") if at else ""


def who(a: dict) -> str:
    """The talker as the alarm names it: "E64 P1", "E64 (77A4)", "radio 41228", "an unidentified radio"."""
    unit, rig, rid = (a.get("unit") or "").strip(), (a.get("rig") or "").strip(), (a.get("radio_id") or "").strip()
    if unit == rid and rig:              # an analog radio's raw ID (no alias for it): the rig names it
        unit = ""
    if unit and rig and not unit.upper().startswith(rig.split(",")[0].strip().upper()):
        return f"{rig} ({unit})"
    return unit or rig or (f"radio {rid}" if rid else "an unidentified radio")


def what(a: dict) -> str:
    """"emergency button", "emergency button (MDC)", "mayday", "emergency button + mayday", "firefighter down";
    an aircraft: "aircraft emergency: squawk 7700 (emergency)"."""
    if a.get("source") == "adsb":
        return f"aircraft emergency: {a.get('subject') or 'emergency'}"
    kws = a.get("keywords") or []
    words = []
    for k in kws:
        w = "mayday" if k.replace(" ", "").startswith("mayday") else k.replace(f" {GAP} ", " … ")
        if w not in words:
            words.append(w)
    said = ", ".join(words)
    button = f"emergency button ({a['via']})" if a.get("via") else "emergency button"
    return " + ".join(x for x in (button if a.get("emergency") else "", said) if x)


def held_until_clear(alias: str = "a") -> str:
    """The SQL condition, on the alarms table under `alias`, for an alarm that stays listed until its All clear: a
    mayday-level alarm sizeup heard in the words (any alarm phrase, at the full alarm level), not yet cleared, and not
    from before the upgrade that began holding them. Not an aircraft's (it ends by itself), not a notice. Whether it
    was acknowledged is the caller's: the screens list it in "held" once it is."""
    x = alias
    return (f"{x}.clear_at IS NULL AND {x}.held = 1 AND {x}.level = 'alarm' AND {x}.source != 'adsb' "
            f"AND {x}.keywords != '[]'")


def late_note(a: dict) -> str:
    """"raised 4 min late" for an alarm raised late (#747: a P25 call written while sizeup was down, ingested at its next
    start), "" otherwise: how long after the transmission ended it was raised, true whenever it is read (the
    transmission's own time is shown next to it)."""
    late = a.get("late") or 0
    return f"raised {max(1, round(float(late) / 60))} min late" if late else ""


def line(a: dict) -> str:
    """The chronology's line: "EMERGENCY: E64 P1 mayday on FG1 at 14:32:10" (raised late, #747: "... at 14:32:10
    (raised 4 min late)": the transmission's own time, never when it was raised)."""
    note = late_note(a)
    return (("DRILL — " if a.get("drill") else "") + f"EMERGENCY: {who(a)} {what(a)} on {a.get('channel') or '?'} "
            f"at {_hms(a.get('at'))}" + (f" ({note})" if note else ""))


PHASES = {"departing": "departing HPN", "near": "near HPN", "ground": "on the ground at HPN", "low": "low in the area",
          "overflight": "passing over", "overhead": "overhead", "other_ground": "on the ground elsewhere"}


def aircraft_label(ev: dict) -> str:
    """The aircraft as the alarm names it: its callsign, else its registration, else its ICAO address."""
    return ev.get("callsign") or ev.get("reg") or str(ev.get("hex") or "?").lstrip("~").upper()


def aircraft_type(ev: dict) -> str:
    """"SR22, Cirrus Design Corp SR22" (the feed's designator, the FAA registry's make and model), or "type not known"."""
    return ", ".join(x for x in (ev.get("type"), ev.get("model")) if x) or "type not known"


def aircraft_alt(ev: dict) -> str:
    """"900 ft ↓500 fpm", "900 ft level", "GND", "alt unknown" (#278: numbers, short units)."""
    alt = ev.get("alt")
    alt_s = "GND" if alt == "ground" else f"{alt:,} ft" if isinstance(alt, (int, float)) else "alt unknown"
    vr = ev.get("vr")
    if isinstance(vr, (int, float)) and alt != "ground":
        alt_s += " level" if abs(vr) <= 300 else f" {'↑' if vr > 0 else '↓'}{abs(vr):,} fpm"
    return alt_s


def aircraft_doing(ev: dict) -> str:
    """"arriving HPN · ILS 34 · 1.4 nm", "departing HPN", "low in the area" (sizeup's reading of its track)."""
    ph = ev.get("phase") or ""
    if ph == "arriving":
        doing = "arriving HPN"
        if ev.get("approach"):
            doing += f" · {ev['approach']}"
        elif ev.get("runway"):
            doing += f" · RWY {ev['runway']}"
        if ev.get("dist_nm") is not None:
            doing += f" · {ev['dist_nm']} nm"
        return doing
    return PHASES.get(ph, ph)


def aircraft_who(ev: dict) -> str:
    """"N47DQ", "JBU123 (N123JB)": its callsign, with its registration when that differs."""
    label = aircraft_label(ev)
    if ev.get("callsign") and ev.get("reg") and ev["reg"] != ev["callsign"]:
        label += f" ({ev['reg']})"
    return label


def aircraft_text(ev: dict) -> str:
    """The alarm's line about the aircraft: who, what kind, the emergency, how high, where from HPN, what it is
    doing, which feed, and that this is public ADS-B data."""
    parts = [f"{aircraft_who(ev)}, {aircraft_type(ev)}", ev.get("meaning") or "emergency", aircraft_alt(ev),
             ev.get("where") or "", aircraft_doing(ev), f"via {ev.get('feed') or 'ADS-B'}"]
    return " · ".join(x for x in parts if x) + f". {ADSB_NOTE}."


# -- the alarms ------------------------------------------------------------------------------------------


class Windows:
    """The emergency window (user, 2026-10-14: "if emergencies bypass that record switch, it should record for 10
    minutes or so after the incident too or until an indication is made that things are 'ok' even if the record
    switch is off"). The P25 emergency button on a talkgroup opens it: every call on that talkgroup, and every call
    of the radio that pressed it on any talkgroup, is kept (recorded, transcribed, logged) until keep_s after the
    last emergency key-up, whatever the talkgroup's Record switch says ([p25] emergency_window_min, 10). Another
    emergency key-up extends it; the alarm's All clear ends it (Acknowledge doesn't: seen is not resolved).

    The keep / drop decision is the station's (App._call, where trunk-recorder's calls arrive; trunk-recorder records
    every talkgroup, sizeup drops the ones switched off): it opens its own windows from the call JSON's flag. The
    CAD of record (the hub, or all-in-one) opens the same windows from the alarms (on_traffic) to show them, and
    sends All clear to the station (App.emergency_all_clear). Kept in memory: a restart forgets an open window.

    Someone else's emergency (#190; `ours` False: not our fire channel, not our rig) is bounded: the station asks
    flag() about each flagged call first, and a flag that is stuck (a radio's STUCK_REPEATS-th routine-length flag
    within STUCK_WITHIN_S, or a talkgroup's STUCK_TG_FLAGS-th) neither opens nor extends a window; and its window
    keeps at most WINDOW_MAX_KEPT calls. Ours (open(ours=True)): as before, no cap and nothing called stuck."""

    def __init__(self, keep_s: float = WINDOW_S, clock: Callable[[], float] | None = None,
                 log: Callable[[str], None] = lambda m: None):
        self.keep_s = float(keep_s)
        self.clock = clock or time.time
        self.log = log
        self._lock = threading.Lock()
        self._tg: dict[int, dict] = {}            # talkgroup -> {talkgroup, channel, since, until, radios, alarm_id,
                                                  #               ours, kept}
        self._radio: dict[str, dict] = {}         # radio ID -> {until, talkgroup}: the radio that pressed it
        self._flags: dict[tuple, dict] = {}       # ("radio", id) | ("tg", tg) -> {last, times, stuck}: flag() history

    def flag(self, tg, radio_ids=(), at: float | None = None, length: float | None = None, ours: bool = False) -> dict:
        """A P25 call trunk-recorder flagged as an emergency, before it opens anything (the station, App._call):
        {"stuck": "" | "radio" | "talkgroup", "radios": the stuck radio IDs, "first": True the first time it is
        called stuck (log it, mark its alarm once)}. Not stuck: a real emergency (open() it). Ours: never stuck.
        A radio or talkgroup stays stuck until it has gone STUCK_WITHIN_S without a flag."""
        out = {"stuck": "", "radios": [], "first": False}
        if ours or tg is None or not str(tg).lstrip("-").isdigit():
            return out
        at = self.clock() if at is None else float(at)
        routine = length is None or float(length) <= ROUTINE_CALL_S
        ids = list(dict.fromkeys(str(r).strip() for r in radio_ids if str(r).strip()))
        with self._lock:
            for k in [k for k, h in self._flags.items() if at - h["last"] > STUCK_WITHIN_S]:
                del self._flags[k]                # quiet long enough: the next flag is a new emergency

            def note(key, limit):
                h = self._flags.setdefault(key, {"last": at, "times": [], "stuck": False})
                h["last"] = max(h["last"], at)
                if routine:
                    h["times"] = [x for x in h["times"] if at - x <= STUCK_WITHIN_S] + [at]
                was = h["stuck"]
                h["stuck"] = was or len(h["times"]) >= limit
                return h["stuck"], h["stuck"] and not was
            tg_stuck, tg_first = note(("tg", int(tg)), STUCK_TG_FLAGS)
            got = [(r, *note(("radio", r), STUCK_REPEATS)) for r in ids]
        if got and all(s for _r, s, _f in got):
            return {"stuck": "radio", "radios": ids, "first": any(f for _r, _s, f in got) and not tg_stuck}
        if tg_stuck:
            return {"stuck": "talkgroup", "radios": [], "first": tg_first}
        return out

    def open(self, tg, channel: str = "", radio_ids=(), at: float | None = None, alarm_id: int | None = None,
             ours: bool = True) -> dict | None:
        """An emergency key-up on talkgroup tg (at: when it ended): its window opened or extended. ours: our fire
        channel or rig (no cap on what it keeps); someone else's: at most WINDOW_MAX_KEPT calls."""
        if self.keep_s <= 0 or tg is None or not str(tg).lstrip("-").isdigit():
            return None
        tg = int(tg)
        at = self.clock() if at is None else float(at)
        until = at + self.keep_s
        ids = [str(r).strip() for r in radio_ids if str(r).strip()]
        with self._lock:
            w = self._tg.get(tg)
            if w is None or w["until"] < at:
                w = self._tg[tg] = {"talkgroup": tg, "channel": channel, "since": at, "until": until, "radios": [],
                                    "alarm_id": alarm_id, "ours": bool(ours), "kept": 0}
            w["until"] = max(w["until"], until)
            w["channel"] = w["channel"] or channel
            w["alarm_id"] = alarm_id or w["alarm_id"]
            w["ours"] = w["ours"] or bool(ours)
            for r in ids:
                if r not in w["radios"]:
                    w["radios"].append(r)
                cur = self._radio.get(r)
                self._radio[r] = {"until": max(until, cur["until"] if cur else 0.0), "talkgroup": tg}
            return dict(w, radios=list(w["radios"]))

    def link(self, tg, alarm_id: int) -> None:
        """The alarm the window's button raised (the screens' All clear goes to it)."""
        with self._lock:
            w = self._tg.get(int(tg)) if tg is not None and str(tg).lstrip("-").isdigit() else None
            if w is not None and not w["alarm_id"]:
                w["alarm_id"] = alarm_id

    def _room(self, w: dict | None) -> bool:
        """The window may keep one more call (and counts it): ours always; someone else's up to WINDOW_MAX_KEPT."""
        if w is None or w["ours"]:
            return True
        if w["kept"] >= WINDOW_MAX_KEPT:
            if w["kept"] == WINDOW_MAX_KEPT:      # said once
                self.log(f"emergency window on TG {w['talkgroup']} ({w['channel'] or '?'}): {WINDOW_MAX_KEPT} calls "
                         "kept, the most for someone else's emergency: Record off applies again")
                w["kept"] += 1
            return False
        w["kept"] += 1
        return True

    def keeps(self, tg, radio_ids=(), at: float | None = None) -> str:
        """Why a call on tg (radio_ids talking, starting at `at`) is kept by a window: "talkgroup", "radio" or "".
        Each call kept counts toward its window's cap (someone else's: WINDOW_MAX_KEPT)."""
        at = self.clock() if at is None else float(at)
        with self._lock:
            w = self._tg.get(int(tg)) if tg is not None else None
            if w is not None and at <= w["until"] and self._room(w):
                return "talkgroup"
            for r in radio_ids:
                x = self._radio.get(str(r).strip())
                if x is not None and at <= x["until"] and self._room(self._tg.get(x["talkgroup"])):
                    return "radio"
        return ""

    def relink(self, tg, old: int, new: int) -> None:
        """The window's alarm was cleared and another on it wasn't: the screens' All clear goes to that one."""
        with self._lock:
            w = self._tg.get(int(tg)) if tg is not None and str(tg).lstrip("-").isdigit() else None
            if w is not None and w["alarm_id"] in (old, None):
                w["alarm_id"] = new

    def clear(self, tg=None, radio_ids=()) -> bool:
        """All clear: the talkgroup's window and its radios (and these radios) closed now. True if one was open."""
        now = self.clock()
        ids = {str(r).strip() for r in radio_ids if str(r).strip()}
        with self._lock:
            w = self._tg.pop(int(tg), None) if tg is not None and str(tg).lstrip("-").isdigit() else None
            if w is not None:
                ids |= set(w["radios"])
            gone = [r for r in ids if r in self._radio]
            for r in gone:
                del self._radio[r]
            return (w is not None and w["until"] >= now) or bool(gone)

    def state(self, now: float | None = None) -> list[dict]:
        """The open windows, soonest to end first: [{talkgroup, channel, since, until, radios, alarm_id, ours, kept}]."""
        now = self.clock() if now is None else now
        with self._lock:
            for tg in [k for k, w in self._tg.items() if w["until"] < now]:
                del self._tg[tg]
            for r in [k for k, x in self._radio.items() if x["until"] < now]:
                del self._radio[r]
            return sorted((dict(w, radios=list(w["radios"])) for w in self._tg.values()), key=lambda w: w["until"])


class Alarms:
    """One per Cad (sizeup/cad/service.py: cad.alarms). The app feeds it transmissions (on_traffic) on the
    CAD of record and sets notifier ([alerts] ntfy_topic), on_change (push the screens now) and on_clear (an All
    clear: the station's window closed too). windows: the emergency windows (Windows)."""

    def __init__(self, cad, log: Callable[[str], None] = print):
        self.cad, self.store, self.log = cad, cad.store, log
        self.clock = cad.clock
        self._lock = threading.RLock()
        self.on_change: Callable[[], None] = lambda: None
        self.on_clear: Callable[[dict], None] = lambda a: None
        self.notifier = None                      # sizeup/notify.py Notifier, or None: no pushes
        self.public_url = ""                      # the CAD's address, for the push's link
        self.windows = Windows(clock=self.clock, log=log)
        self.store.rig_ours = self._ours          # comms.with_alarms: a row keyed by one of our rigs (its em_ours)
        with self.store.lock:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    self.store.db.execute(stmt)
            have = {r[1] for r in self.store.db.execute("PRAGMA table_info(alarms)")}
            for col, decl in COLUMNS:                   # a database from before the aircraft alarms / the All clear
                if col not in have and col != "held":
                    self.store.db.execute(f"ALTER TABLE alarms ADD COLUMN {col} {decl}")
        if "held" not in have:                          # (one transaction: never the column without its backfill)
            with self.store.tx() as db:
                db.execute(f"ALTER TABLE alarms ADD COLUMN held {dict(COLUMNS)['held']}")
                db.execute("UPDATE alarms SET held = 0 WHERE ack_at IS NOT NULL AND clear_at IS NULL "
                           "AND COALESCE(end, at) < ?", (self.clock() - MAX_AGE_S,))
        with self.store.lock:
            self.store.db.execute("DELETE FROM alarms WHERE created_at < ?", (self.clock() - KEEP_S,))

    # -- settings (Settings > System > Alarms; POST /api/cad/settings/alarms) -------------------------------

    def default_channels(self) -> list[str]:
        s = self.cad.s
        tgs = sorted(set(s.incident_talkgroups) | set(getattr(s, "airport_talkgroups", ())))
        return [*s.tactical, *(f"tg:{t}" for t in tgs)]

    def defaults(self) -> dict:
        return {"keywords": list(KEYWORDS), "channels": self.default_channels(), "other": "notice", "drill": False}

    def config(self) -> dict:
        ov = self.cad.settings.section(SECTION)          # every state push: never every override (#446)
        d = self.defaults()
        return {k: ov.get(k, v) for k, v in d.items()}

    def settings_page(self) -> dict:
        ov = self.cad.settings.section(SECTION)
        return {**self.config(), "defaults": self.defaults(), "edited": sorted(ov),
                "push": bool(self.notifier is not None and self.notifier.enabled), "gap_words": GAP_WORDS}

    def settings_op(self, action: str, body: dict, op: str) -> dict:
        """set {key: keywords | channels | other | drill, value} | reset {key}. Audited ("system")."""
        from sizeup.cad.settings import REMOVE
        key = body.get("key")
        if key not in ("keywords", "channels", "other", "drill"):
            raise CadError("key: keywords, channels, other or drill")
        cur = self.config()
        dflt = self.defaults()[key]
        if action == "set":
            v = clean(key, body.get("value"))
            if key == "channels":                    # our fire channels: never another P25 system's talkgroup (#409)
                from sizeup import sourcekeys
                try:
                    sourcekeys.refuse_context([int(c[3:]) for c in v if isinstance(c, str) and c.startswith("tg:")
                                               and c[3:].isdigit()], "channels")
                except ValueError as e:
                    raise CadError(str(e)) from None
                if any(isinstance(c, str) and c.startswith("p25:") for c in v):
                    raise CadError("channels: another P25 system's talkgroup is context only: it can't be listed here")
            new = REMOVE if v == dflt else v
        elif action == "reset":
            v, new = dflt, REMOVE
        else:
            raise CadError("action: set or reset")

        def shown(x):
            return f"{len(x)}: {', '.join(x)}"[:300] if isinstance(x, list) else x
        out = self.cad.settings._commit([(SECTION, key, new)], op, [("system", f"alarms/{key}", shown(cur[key]), shown(v))])
        if key == "drill":
            self.log(f"alarms: drill mode {'on' if v else 'off'}" + (f" ({op})" if op else ""))
        self.on_change()
        return {**out, "alarms": self.settings_page()}

    # -- what a transmission raises ----------------------------------------------------------------------

    @staticmethod
    def channel_key(t: dict) -> str:
        tg = t.get("talkgroup")
        from sizeup import sourcekeys
        if tg is not None and sourcekeys.is_context(t):       # another P25 system's talkgroup: never "tg:<n>" (#409)
            return sourcekeys.p25(str(t.get("system")), int(tg))
        return f"tg:{int(tg)}" if tg is not None and str(tg).lstrip("-").isdigit() else str(t.get("source") or "")

    def _named(self, text: str) -> list[str]:
        """Our units the transcript names ("Engine 64", "E64", 60 Control's "64, 62 ..."): the feed's matcher."""
        if not text:
            return []
        try:
            return list(self.cad.feed.names_ours(text))
        except Exception as e:  # noqa: BLE001 - the alarm stands without them
            self.log(f"alarms: units named: {errkind(e)}")
            return []

    def unit_name(self, code: str) -> str:
        """A unit's name as said ("Engine 64"), "" when the code isn't on the boards."""
        r = self.store.one("SELECT spoken, title FROM units WHERE name = ?", (code.strip(),)) if code else None
        return ((r or {}).get("spoken") or (r or {}).get("title") or "") if r else ""

    def who_of(self, a: dict) -> dict:
        """notify.Who's fields for an alarm: the talker as units [(alias, unit name)], the radio ID, the channel
        (and talkgroup), the event's number and address."""
        rig = (a.get("rig") or "").split(",")[0].strip()
        alias = (a.get("unit") or "").strip()
        if alias == (a.get("radio_id") or "").strip() and rig:   # a raw analog ID: the rig names it
            alias = ""
        label = alias or rig
        name = self.unit_name(rig) if rig else ""
        if alias and rig and not alias.upper().startswith(rig.upper()):
            label, name = rig, alias if not name else f"{name}, {alias}"
        units = [(label, name)] if label else []
        rid = (a.get("radio_id") or "").strip()
        # the admins' name for it (sizeup/radionames.py: one name everywhere), its talkgroup beside it
        channel = radionames.name(a) if (a.get("channel") or a.get("talkgroup") is not None) else ""
        if a.get("talkgroup") is not None and f"TG {a['talkgroup']}" not in channel:
            channel = f"{channel} (TG {a['talkgroup']})" if channel else f"TG {a['talkgroup']}"
        return {"units": units, "talker": f"radio {rid}" if rid and rid != label else ("" if units else "an unidentified radio"),
                "channel": channel, "incident": str(a.get("incident_number") or ""),
                "address": str(a.get("incident_address") or "")}

    def _ours(self, rig: str) -> bool:
        pcfd = set(getattr(self.cad.radios, "pcfd", ()) or ())
        return any(r.strip() in pcfd for r in (rig or "").split(",") if r.strip())

    def counts_as_ours(self, t: dict) -> bool:
        """Our emergency, whatever happens: on one of our fire channels (`channels`), or a radio on one of our rigs.
        Anyone else's (DOT Dispatch 1's buses, #190) is a notice, and its flag may turn out stuck (Windows.flag)."""
        return self.channel_key(t) in self.config()["channels"] or self._ours(str(t.get("rig") or ""))

    def on_traffic(self, t: dict) -> dict | None:
        """A transmission (new, or with new text): the alarm it raises or updates, None for none.
        t: {id, start, end, source, talkgroup, unit, rig, radio_id, text, emergency?}. The emergency button on a
        talkgroup also opens (or extends) its emergency window (Windows), whatever becomes of the alarm."""
        emergency = bool(t.get("emergency")) and bool(t.get("id"))
        if emergency and not self.store.one("SELECT 1 AS x FROM alarms WHERE traffic_id = ? AND clear_at IS NOT NULL",
                                            (str(t["id"]),)):        # (its transcript after the All clear: still clear)
            ids = [x.strip() for x in str(t.get("radio_id") or "").split(",") if x.strip()]
            self.windows.open(t.get("talkgroup"), str(t.get("source") or ""), ids,
                              float(t.get("end") or t.get("start") or self.clock()), ours=self.counts_as_ours(t))
        if t.get("stuck") and t.get("id"):
            self.stuck(t)
        a = self._on_traffic(t)
        if emergency and a is not None and a.get("emergency") and not a.get("clear_at"):
            self.windows.link(t.get("talkgroup"), a["id"])
        return a

    def _on_traffic(self, t: dict) -> dict | None:
        tid = str(t.get("id") or "")
        if not tid:
            return None
        now = self.clock()
        cfg = self.config()
        from sizeup import sourcekeys
        if sourcekeys.is_context(t):                 # another P25 system's transmission raises none of our alarms
            return None
        fire = self.channel_key(t) in cfg["channels"]
        emergency = bool(t.get("emergency"))
        text = str(t.get("text") or "")
        heard, spans = find(text, cfg["keywords"]) if fire and text else ([], [])
        named = self._named(text)
        start = float(t.get("start") or now)
        end = float(t.get("end") or start)
        rig = str(t.get("rig") or "")
        pushed = acked_line = None
        via = str(t.get("via") or "")
        with self._lock:
            cur = self.store.one("SELECT * FROM alarms WHERE traffic_id = ?", (tid,))
            key = str(t.get("alarm_key") or "")
            if cur is None and key and key != tid:      # raised at the key-up: the finished transmission takes it over
                cur = self.store.one("SELECT * FROM alarms WHERE traffic_id = ?", (key,))
                if cur is not None:
                    with self.store.tx() as db:
                        self._touch(key, tid)
                        db.execute("UPDATE alarms SET traffic_id = ?, end = ? WHERE id = ?", (tid, end, cur["id"]))
                    cur = self.store.one("SELECT * FROM alarms WHERE id = ?", (cur["id"],))
            rid = str(t.get("radio_id") or "")
            # a late one (#747: from while sizeup was down) is matched by when it was said, not when it arrived: an alarm
            # on that radio raised live before the restart (or since) within the window of this transmission's start
            late = bool(t.get("late"))
            near = ("(created_at >= ? OR COALESCE(end, at) >= ?)" if late else "(created_at >= ? OR 0 = ?)")
            if cur is None and emergency and rid:       # the same radio's button again, its alarm still open
                cur = self.store.one("SELECT * FROM alarms WHERE emergency = 1 AND ack_at IS NULL AND radio_id = ? "
                                     f"AND channel = ? AND {near} ORDER BY id DESC LIMIT 1",
                                     (rid, str(t.get("source") or ""), now - REPEAT_S, start - REPEAT_S if late else 1))
                if cur is None and not heard and not fire and not self._ours(rig):
                    # someone else's (#190): raised once while that radio keeps flagging, seen or not (not after All clear)
                    cur = self.store.one("SELECT * FROM alarms WHERE emergency = 1 AND clear_at IS NULL AND radio_id = ? "
                                         f"AND channel = ? AND {near} ORDER BY id DESC LIMIT 1",
                                         (rid, str(t.get("source") or ""), now - STUCK_WITHIN_S,
                                          start - STUCK_WITHIN_S if late else 1))
                if cur is not None:
                    self.log(f"alarms: {tid}: radio {rid}'s emergency button again: alarm {cur['id']}")
                    if not heard:
                        return self.get(cur["id"])
                    cur = None                          # new words: their own alarm
            if cur is None:
                if not emergency and not heard:
                    return None
                old = now - end > MAX_AGE_S * (LATE_FILL_SLACK if t.get("late_fill") else 1.0)
                if old and not t.get("late_fill"):
                    self.log(f"alarms: {tid} on {t.get('source')}: {'emergency button' if emergency else ', '.join(heard)} "
                             f"{(now - end) / 60:.0f} min after it ended: too old to raise now (logged only)")
                    return None
                level = "alarm" if heard or fire or self._ours(rig) else cfg["other"]
                if old and level != "off":
                    level = "notice"                    # (#927: its words came too late to push: on the screens only)
                if level == "off":
                    self.log(f"alarms: emergency button on {t.get('source')} (radio {t.get('radio_id') or '?'}): "
                             "not our channel or rig, notices off")
                    return None
                with self.store.tx() as db:
                    self._touch(tid)
                    aid = db.execute(
                        "INSERT INTO alarms (traffic_id, at, end, created_at, updated_at, level, emergency, via, keywords, spans, "
                        "text, named, channel, talkgroup, unit, rig, radio_id, drill, late) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (tid, start, end, now, now, level, int(emergency), via if emergency else "", json.dumps(heard),
                         json.dumps(spans), text,
                         json.dumps(named), str(t.get("source") or ""), t.get("talkgroup"), str(t.get("unit") or ""), rig,
                         str(t.get("radio_id") or ""), int(bool(cfg["drill"])),
                         max(1.0, now - end) if late else 0.0)).lastrowid
                a = self.get(aid)
                self.log(f"alarms: {'DRILL ' if a['drill'] else ''}{level.upper()} {line(a)}"
                         + (f" ({logscrub.said(text)})" if text else ""))     # (never the words)
                if level == "alarm":
                    pushed = a
            else:
                a = self._row(cur)
                kws = list(a["keywords"]) + [k for k in heard if k not in a["keywords"]]
                em = a["emergency"] or emergency
                level = a["level"]
                # (#927) a notice about words that came too late to push (past MAX_AGE_S and LATE_FILL_SLACK) stays one,
                # whatever later text comes for it (AWS's "both", a re-ask, a re-run): never a pushed alarm hours late
                stale = now - float(a.get("end") or a.get("at") or end) > MAX_AGE_S * LATE_FILL_SLACK
                if level == "notice" and not stale and (heard or (em and (fire or self._ours(rig or a["rig"])))):
                    level = "alarm"
                new_text = text if text else a["text"]
                new_spans = spans if text else a["spans"]
                new_named = named if text else a["named"]
                if (kws, em, level, new_text, new_spans, new_named) == (a["keywords"], a["emergency"], a["level"], a["text"],
                                                                        a["spans"], a["named"]) \
                        and (a["rig"] or not rig) and a["incident_id"]:
                    return a
                with self.store.tx() as db:
                    self._touch(aid=a["id"])
                    db.execute("UPDATE alarms SET keywords = ?, spans = ?, text = ?, named = ?, emergency = ?, level = ?, "
                               "updated_at = ?, via = CASE WHEN via = '' THEN ? ELSE via END, "
                               "rig = CASE WHEN rig = '' THEN ? ELSE rig END, "
                               "unit = CASE WHEN unit = '' THEN ? ELSE unit END WHERE id = ?",
                               (json.dumps(kws), json.dumps(new_spans), new_text, json.dumps(new_named), int(em), level, now,
                                via if emergency else "", rig,
                                str(t.get("unit") or ""), a["id"]))
                if level == "alarm" and a["level"] == "notice" and not a["clear_at"]:   # (resolved: never again)
                    pushed = self.get(a["id"])
                    self.log(f"alarms: notice {a['id']} is now an ALARM: {line(pushed)}")
                elif kws != a["keywords"]:
                    self.log(f"alarms: {a['id']} also heard {', '.join(k for k in kws if k not in a['keywords'])}")
                a = self.get(a["id"])
                acked_line = a if a["ack_at"] else None
            if not a["incident_id"]:
                a = self._link(a, acked_line is not None)
        if pushed is not None:
            self._push(self.get(pushed["id"]))
        self.on_change()
        return a

    def stuck(self, t: dict) -> dict | None:
        """A transmission whose emergency flag the station called stuck (Windows.flag; t["stuck"]: on whom,
        "BUS237 (21237)" or "DOT Dispatch 1 (TG 1325)"): not an emergency, no alarm of its own. The alarm its first
        flags raised is marked "emergency flag stuck on ..." once (a later one on the same alarm changes nothing).
        None when there is no such alarm (notices off, or it was given All clear)."""
        who_ = str(t.get("stuck") or "")[:80]
        tg = t.get("talkgroup")
        if not who_ or tg is None:
            return None
        since = self.clock() - STUCK_REPEATS * STUCK_WITHIN_S       # the flags that made it stuck: no older than this
        ids = [x.strip() for x in str(t.get("radio_id") or "").split(",") if x.strip()]
        with self._lock:
            rows = [r for r in self.store.q("SELECT * FROM alarms WHERE emergency = 1 AND talkgroup = ? AND clear_at IS NULL "
                                            "AND created_at >= ? ORDER BY id DESC", (tg, since))
                    if not self._ours(r["rig"])]           # never one of our rigs' alarms
            cur = next((r for r in rows if set(ids) & {x.strip() for x in (r["radio_id"] or "").split(",")}), None) \
                or (rows[0] if rows else None)
            if cur is None:
                self.log(f"alarms: emergency flag stuck on {who_} (TG {tg}): no alarm of it to mark")
                return None
            if cur["stuck"]:
                return self.get(cur["id"])
            with self.store.tx() as db:
                self._touch(aid=cur["id"])
                db.execute("UPDATE alarms SET stuck = ?, updated_at = ? WHERE id = ?", (who_, self.clock(), cur["id"]))
        a = self.get(cur["id"])
        self.log(f"alarms: {a['level']} {a['id']}: emergency flag stuck on {who_}: its later flags are not emergencies")
        self.on_change()
        return a

    # -- an aircraft emergency near HPN (sizeup/aircraft.py's watch) -------------------------------------------

    def on_aircraft(self, ev: dict, push: bool = True) -> int:
        """A squawk 7500 / 7600 / 7700 or an aircraft's own emergency status near HPN (AircraftLayer calls this once
        per aircraft per emergency): its alarm's id. On every console and wall board until acknowledged or ended,
        and pushed through [alerts] ntfy_topic when one is set (push False, #1070 "intel": the intel airport pack's
        squawk pre-alert is the push; the alarm stays on the consoles)."""
        now = self.clock()
        cfg = self.config()
        at = float(ev.get("at") or now)
        tid = f"adsb:{ev.get('hex')}:{ev.get('code')}:{int(at)}"
        with self._lock:
            cur = self.store.one("SELECT id FROM alarms WHERE traffic_id = ?", (tid,))
            if cur is not None:
                return cur["id"]
            with self.store.tx() as db:
                self._touch(tid)
                aid = db.execute(
                    "INSERT INTO alarms (traffic_id, at, end, created_at, updated_at, level, emergency, text, channel, unit, "
                    "drill, source, subject) VALUES (?, ?, ?, ?, ?, 'alarm', 0, ?, ?, ?, ?, 'adsb', ?)",
                    (tid, at, at, now, now, aircraft_text(ev), ADSB_CHANNEL, aircraft_label(ev), int(bool(cfg["drill"])),
                     str(ev.get("meaning") or "emergency"))).lastrowid
            a = self._link(self.get(aid))
        self.log(f"alarms: {'DRILL ' if a['drill'] else ''}ALARM {line(a)}: {a['text']}")
        if push:
            self._push(a, who={"units": [(aircraft_label(ev), ev.get("type") or "")], "channel": ADSB_CHANNEL,
                               "incident": str(a.get("incident_number") or ""), "address": str(a.get("incident_address") or "")})
        self.on_change()
        return aid

    def aircraft_push(self, aid: int, ev: dict) -> None:
        """The alarm's own push, late (#1070 review: the intel squawk push it left the page to never reached ntfy):
        as on_aircraft's."""
        try:
            a = self.get(aid)
        except Exception as e:  # noqa: BLE001 - the alarm is gone: nothing to push
            self.log(f"alarms: aircraft alarm {aid}: late push: {type(e).__name__}")
            return
        if a is None:
            return
        self.log(f"alarms: aircraft alarm {aid}: pushed (the intel push didn't go out)")
        self._push(a, who={"units": [(aircraft_label(ev), ev.get("type") or "")], "channel": ADSB_CHANNEL,
                           "incident": str(a.get("incident_number") or ""), "address": str(a.get("incident_address") or "")})

    def aircraft_cleared(self, ev: dict, aid: int, why: str, push: bool = True) -> dict | None:
        """The aircraft's emergency ended (its squawk changed back, or it is no longer reported, for a minute): an
        alarm nobody acknowledged is acknowledged as "ADS-B: <why>"; an "Ended" push either way."""
        now = self.clock()
        with self._lock:
            cur = self.store.one("SELECT * FROM alarms WHERE id = ? AND source = 'adsb'", (aid,))
            if cur is None:
                return None
            if cur["ack_at"] is None:
                with self.store.tx() as db:
                    self._touch(aid=aid)
                    db.execute("UPDATE alarms SET ack_by = ?, ack_at = ?, updated_at = ?, end = ? WHERE id = ?",
                               (f"ADS-B: {why}"[:OPERATOR_MAX], now, now, now, aid))
                a = self.get(aid)
                if a["incident_id"]:
                    with self.store.tx() as db:
                        self.store._event(db, a["incident_id"], "alarm", self._ack_line(a), "ADS-B", at=now)
            else:
                a = self.get(aid)
        self.log(f"alarms: aircraft alarm {aid} ended: {why}")
        if push:                                    # (#1070 "intel": the intel squawk event says it cleared)
            self._push(a, ended=why, who={"units": [(aircraft_label(ev), ev.get("type") or "")], "channel": ADSB_CHANNEL})
        self.on_change()
        return a

    # -- the event it belongs to ------------------------------------------------------------------------

    OPEN = "i.status NOT IN ('closed', 'dismissed')"

    def _incident_for(self, a: dict) -> int | None:
        st = self.store
        if a.get("source") == "adsb":            # an aircraft: the one open Airport event, when there is exactly one
            rows = st.q(f"SELECT i.id FROM incidents i WHERE {self.OPEN} AND i.type = 'AIRPORT' ORDER BY i.created_at DESC")
            return rows[0]["id"] if len(rows) == 1 else None
        r = st.one(f"SELECT l.incident_id AS id FROM radio_links l JOIN incidents i ON i.id = l.incident_id "
                   f"WHERE l.traffic_id = ? AND {self.OPEN} ORDER BY i.created_at DESC LIMIT 1", (a["traffic_id"],))
        if r:
            return r["id"]
        from sizeup.cad.comms import Comms
        at = a["at"]
        for rig in [x.strip() for x in (a["rig"] or "").split(",") if x.strip()]:
            r = st.one(f"SELECT i.id FROM incidents i WHERE {self.OPEN} AND i.id IN ({Comms.ON_EVENT_BY_UNIT}) "
                       "ORDER BY i.created_at DESC LIMIT 1", (rig, at, at))
            if r:
                return r["id"]
        if not a["rig"] and a["channel"] in set(self.cad.comms.tactical):
            rows = st.q(f"SELECT i.id FROM incidents i WHERE {self.OPEN} AND i.id IN ({Comms.ACTIVE_EVENTS})", (at, at))
            if len(rows) == 1:                  # FG1 with one call on it: the alarm is that call's (a mayday can't
                return rows[0]["id"]            # wait for an ID; the transmission itself isn't put on it, #163)
        return None

    def _link(self, a: dict, acked: bool = False) -> dict:
        iid = self._incident_for(a)
        if iid is None:
            return a
        with self.store.tx() as db:
            self._touch(aid=a["id"])
            db.execute("UPDATE alarms SET incident_id = ? WHERE id = ? AND incident_id IS NULL", (iid, a["id"]))
            self.store._event(db, iid, "alarm", line(a), at=self.clock())
            if a["clear_at"]:                   # linked only now: the chronology still says it is resolved
                self.store._event(db, iid, "alarm", self._clear_line(a), a["clear_by"], at=self.clock())
            elif acked:
                self.store._event(db, iid, "alarm", self._ack_line(a), a["ack_by"], at=self.clock())
        a = self.get(a["id"])
        self.log(f"alarms: {a['id']} on {a.get('incident_number') or f'event {iid}'}")
        return a

    @staticmethod
    def _ack_line(a: dict) -> str:
        name = re.sub(r"\s*<[^>]*>\s*$", "", a["ack_by"] or "") or a["ack_by"]
        return f"{line(a)}; acknowledged by {name} at {_hms(a['ack_at'])}"

    @staticmethod
    def _clear_line(a: dict) -> str:
        return f"{line(a)}; all clear from {a['clear_by']} at {_hms(a['clear_at'])}"

    # -- acknowledge ---------------------------------------------------------------------------------------

    def acknowledge(self, aid: int, body: dict) -> dict:
        """POST /api/cad/alarm/<id>/ack {operator}: who saw it, when (dispatchers and admins)."""
        op = body.get("operator")
        if not isinstance(op, str) or not op.strip():
            raise CadError("operator: who is acknowledging (enter your name)")
        op = op.strip()[:OPERATOR_MAX]
        with self._lock:
            cur = self.store.one("SELECT * FROM alarms WHERE id = ?", (aid,))
            if cur is None:
                raise CadError(f"no alarm {aid}")
            if cur["ack_at"] is not None:
                raise CadError(f"alarm {aid} was already acknowledged by {cur['ack_by']} at {_hms(cur['ack_at'])}")
            now = self.clock()
            with self.store.tx() as db:
                self._touch(aid=aid)
                db.execute("UPDATE alarms SET ack_by = ?, ack_at = ?, updated_at = ? WHERE id = ?", (op, now, now, aid))
            a = self.get(aid)
            if a["incident_id"]:
                with self.store.tx() as db:
                    self.store._event(db, a["incident_id"], "alarm", self._ack_line(a), op, at=now)
        self.log(f"alarms: {a['level']} {aid} acknowledged by {op}: {line(a)}")
        if a["level"] == "alarm":
            self._push(a, ack=True)
        self.on_change()
        return a

    def all_clear(self, aid: int, body: dict) -> dict:
        """POST /api/cad/alarm/<id>/clear {operator}: resolved ("things are ok"): who and when, in the event's
        chronology; the emergency window its button opened ends now (here and, through on_clear, on the station).
        Acknowledges it too when nobody had. Dispatchers and admins."""
        op = body.get("operator")
        if not isinstance(op, str) or not op.strip():
            raise CadError("operator: who is giving the all clear (enter your name)")
        op = op.strip()[:OPERATOR_MAX]
        with self._lock:
            cur = self.store.one("SELECT * FROM alarms WHERE id = ?", (aid,))
            if cur is None:
                raise CadError(f"no alarm {aid}")
            if cur["clear_at"] is not None:
                raise CadError(f"alarm {aid} was already cleared by {cur['clear_by']} at {_hms(cur['clear_at'])}")
            now = self.clock()
            with self.store.tx() as db:
                self._touch(aid=aid)
                db.execute("UPDATE alarms SET clear_by = ?, clear_at = ?, ack_by = CASE WHEN ack_at IS NULL THEN ? "
                           "ELSE ack_by END, ack_at = COALESCE(ack_at, ?), updated_at = ? WHERE id = ?",
                           (op, now, op, now, now, aid))
            a = self.get(aid)
            if a["incident_id"]:
                with self.store.tx() as db:
                    self.store._event(db, a["incident_id"], "alarm", self._clear_line(a), op, at=now)
        own = self._has_window(a, now)
        closed = own and self.windows.clear(a["talkgroup"], [x.strip() for x in (a["radio_id"] or "").split(",")])
        self.log(f"alarms: {a['level']} {aid} all clear from {op}: {line(a)}"
                 + (" (its emergency window closed)" if closed else ""))
        try:
            if own:
                self.on_clear(a)
        except Exception as e:  # noqa: BLE001 - the station's window then ends on its own
            self.log(f"alarms: all clear {aid}: the station's window: {errkind(e)}")
        self._push_all_clear(a)
        self.on_change()
        return a

    def _station_window_is(self, a: dict, end: float, now: float) -> bool:
        """No window known here (it ended, or a restart forgot it): is the station's, if one is open, this alarm's
        radio's alone? By the log's emergency-flagged calls on its talkgroup inside a window's length: any from another
        radio (or an unnamed one) and it is left; all its own (a repeat press, which never moves the alarm's end), it is
        closed. None logged: only while the alarm itself is that recent."""
        from sizeup import sourcekeys

        def ids(s):
            return {x.strip() for x in str(s or "").split(",") if x.strip()}
        try:
            rows = self.store.q("SELECT radio_id FROM radio_traffic WHERE emergency = 1 AND talkgroup = ? AND "
                                "system IN ('', ?) AND end >= ?",
                                (a.get("talkgroup"), sourcekeys.COUNTY, now - self.windows.keep_s))
        except Exception as e:  # noqa: BLE001 - can't tell: the station's window ends on its own
            self.log(f"alarms: all clear {a.get('id')}: the log: {errkind(e)}")
            return False
        if rows:
            return all(ids(r["radio_id"]) and ids(r["radio_id"]) <= ids(a.get("radio_id")) for r in rows)
        return now - end <= self.windows.keep_s

    def _has_window(self, a: dict, now: float) -> bool:
        """Whether this alarm's All clear may close an emergency window: only one its own button opened. A mayday heard
        (no button) opened none, and nor is a window that began after the alarm ended (a later emergency on the same
        talkgroup, perhaps another radio's) its own. No window known here (ended, or a restart forgot it): only while
        the station's could still be this one's. Wrong this way round, a window merely ends on its own."""
        if a.get("source") == "adsb" or not a.get("emergency"):
            return False
        end = float(a.get("end") or a.get("at") or 0)
        tg = a.get("talkgroup")
        w = next((w for w in self.windows.state(now) if w["talkgroup"] == tg), None)
        if w is not None and w["alarm_id"] != a["id"] and w["since"] > end + WINDOW_SLACK_S:
            return False
        if w is None and not self._station_window_is(a, end, now):
            return False
        # another emergency on it that nobody has cleared (a second radio's button): the window stays for that one
        since = (w["since"] if w is not None else now - self.windows.keep_s) - WINDOW_SLACK_S
        other = self.store.one("SELECT id FROM alarms WHERE emergency = 1 AND clear_at IS NULL AND id != ? AND "
                               "talkgroup = ? AND COALESCE(end, at) >= ? ORDER BY id DESC LIMIT 1", (a["id"], tg, since))
        if other is not None:
            self.windows.relink(tg, a["id"], other["id"])
            return False
        return True

    # -- the push (sizeup/notify.py) --------------------------------------------------------------------------

    def push_address(self, a: dict, address: str) -> str:
        """The incident's address as a push may carry it: '' when an external CAD feed set it (#297: the county's data
        never leaves the department; the push names the incident number only). '' too when that can't be told."""
        if not address or not a.get("incident_id"):
            return address
        try:
            if self.cad.sources.feed_address(int(a["incident_id"]), address):
                return ""
            return addrunit.shown(address, a.get("incident_unit") or "")      # a person's: "12 Sample St, Apt 3B"
        except Exception as e:  # noqa: BLE001 - when in doubt, no address
            self.log(f"alarms: push address: {type(e).__name__}")
            return ""

    # The All clear's push: all of it is this block and its one call in all_clear (and tests/test_all_clear_push.py).
    STILL_OPEN_S = 12 * 3600                  # an uncleared alarm older than this isn't counted as still open

    def _still_open(self, a: dict) -> str:
        """"STILL OPEN: 2 other alarms (another from E64: emergency button at 14:02:11)", "" for none: every other full
        alarm, heard or button, nobody has cleared, from the last STILL_OPEN_S; a drill only beside a drill. The one
        from the same unit or radio is named."""
        rows = [self._row(r) for r in self.store.q(
            "SELECT * FROM alarms WHERE clear_at IS NULL AND level = 'alarm' AND source != 'adsb' AND "
            "(emergency = 1 OR keywords != '[]') AND id != ? AND at >= ? AND (drill = 0 OR ?) ORDER BY at DESC",
            (a["id"], self.clock() - self.STILL_OPEN_S, int(a["drill"])))]
        if not rows:
            return ""

        def parts(x, key):
            return {p.strip().upper() for p in str(x.get(key) or "").split(",") if p.strip()}
        same = next((o for o in rows if any(parts(o, k) & parts(a, k) for k in ("unit", "rig", "radio_id"))), None)
        out = f"STILL OPEN: {len(rows)} other alarm{'s' if len(rows) > 1 else ''}"
        return out + (f" (another from {who(same)}: {what(same)} at {_hms(same['at'])})" if same else "")

    def _push_all_clear(self, a: dict) -> None:
        """A full alarm's All clear, once (all_clear refuses a second). Not a notice's, an aircraft's, or one from
        before the upgrade (held 0: old news)."""
        n = self.notifier
        if n is None or not n.enabled or a["level"] != "alarm" or a.get("source") == "adsb" or not a["held"]:
            return
        try:
            body = [self._still_open(a), f"{_hms(a['at'])}" + (f" · radio {a['radio_id']}" if a["radio_id"] else ""),
                    f"heard: \u201c{a['text'][:500]}\u201d" if a["text"] else "",
                    f"all clear from {a['clear_by']} at {_hms(a['clear_at'])}"]
            day, today = (datetime.fromtimestamp(x, TZ).date() for x in (a["at"], a["clear_at"]))
            if day != today:
                body.append(f"alarm of {day.isoformat()}")
            if a["drill"]:
                body.append("DRILL (training): not a real emergency")
            who_ = self.who_of(a)
            who_["address"] = self.push_address(a, who_.get("address") or "")
            n.send(("DRILL: " if a["drill"] else "") + "All clear: " + what(a).upper(), " · ".join(x for x in body if x),
                   3 if a["drill"] else 4, ["white_check_mark"],
                   f"{self.public_url.rstrip('/')}/cad" if self.public_url else "", who=who_)
        except Exception as e:  # noqa: BLE001 - a push never stands in the way of the all clear
            self.log(f"alarms: all clear push not sent: {errkind(e)}")

    def _push(self, a: dict, ack: bool = False, ended: str = "", who=None) -> None:
        """Title: what, then who / where (notify.compose: "MAYDAY · E64 P1 (Engine 64) on FG1 · 26-000015 100 S Ridge St");
        body: when, what was heard, the units it names, who acknowledged. An aircraft (source "adsb"): its line
        (aircraft_text), "Ended: ..." when its emergency ended. Never Tapout's topics (notify.py refuses them)."""
        n = self.notifier
        if n is None or not n.enabled:
            return
        adsb = a.get("source") == "adsb"
        head = what(a).upper()
        if late_note(a):                          # (#747) its own time in the body; how late, in the title
            head += f" ({late_note(a)})"
        title = ("DRILL: " if a["drill"] else "") + ("Ended: " if ended else "Acknowledged: " if ack else "") + head
        body = [f"{_hms(a['at'])}" + (f" · radio {a['radio_id']}" if a["radio_id"] else "")]
        if ended:
            body = [f"{ended} at {_hms(self.clock())}"]
        if a["text"] and adsb:
            body.append(a["text"][:600])
        elif a["text"]:
            body.append(f"heard: \u201c{a['text'][:500]}\u201d")
        if a.get("named"):
            body.append(f"units named: {', '.join(a['named'])}")
        if ack:
            body.append(f"acknowledged by {a['ack_by']} at {_hms(a['ack_at'])}")
        if a["drill"]:
            body.append("DRILL (training): not a real emergency")
        prio = 3 if a["drill"] or ended else (4 if ack else 5)
        tags = ["white_check_mark"] if ack or ended else (["construction"] if a["drill"] else ["rotating_light"])
        if adsb:
            tags = ["airplane", *tags]
        click = f"{self.public_url.rstrip('/')}/cad" if self.public_url else ""
        try:
            who = dict(who if who is not None else self.who_of(a))
            who["address"] = self.push_address(a, who.get("address") or "")
            n.send(title, " · ".join(body), prio, tags, click, who=who)
        except Exception as e:  # noqa: BLE001 - a push never stands in the way of the alarm
            self.log(f"alarms: push not sent: {errkind(e)}")

    # -- reading ---------------------------------------------------------------------------------------------

    def _row(self, r: dict) -> dict:
        a = dict(r)
        a["keywords"] = json.loads(a.get("keywords") or "[]")
        a["spans"] = json.loads(a.get("spans") or "[]")
        a["named"] = json.loads(a.get("named") or "[]")
        a["emergency"], a["drill"] = bool(a["emergency"]), bool(a["drill"])
        return a

    def _rows(self, where: str, args=(), limit: int = 50, order: str = "a.at, a.id") -> list[dict]:
        rows = self.store.q("SELECT a.*, i.number AS incident_number, i.address AS incident_address, i.unit AS incident_unit, "
                            "i.type AS incident_type FROM alarms a LEFT JOIN incidents i ON i.id = a.incident_id "
                            f"WHERE {where} ORDER BY {order} LIMIT ?", (*args, limit))
        out = []
        for r in rows:
            a = self._row(r)
            a["what"], a["who"] = what(a), who(a)
            if late_note(a):                      # (#747) the screens say it is late: "... (raised 4 min late)"
                a["what"] += f" ({late_note(a)})"
            a["talker"] = self.who_of(a)
            try:
                a["has_clip"] = bool(self.cad.has_clip(a["traffic_id"]))
            except Exception:  # noqa: BLE001
                a["has_clip"] = False
            out.append(a)
        return out

    def _touch(self, *tids, aid: int | None = None) -> None:
        """The transmission an alarm is on changed for the Radio page (its chip, who saw it, the all clear): noted for
        the page's change log (Comms.touch: written after this transaction commits). Never raises."""
        try:
            if aid is not None:
                r = self.store.one("SELECT traffic_id FROM alarms WHERE id = ?", (aid,))
                tids = (*tids, *([r["traffic_id"]] if r else []))
            for t in tids:
                if t:
                    self.cad.comms.touch(t)
        except Exception:  # noqa: BLE001
            pass

    def get(self, aid: int) -> dict:
        rows = self._rows("a.id = ?", (aid,), 1)
        if not rows:
            raise CadError(f"no alarm {aid}")
        return rows[0]

    def radio_ids_on(self, iid: int) -> list[str]:
        """The radio IDs behind an event's alarms, as stored ("41228", "41228, 41229"): what a reader who must not see
        an ID leaves out of the event's lines (sizeup/api/v1/serialize.py alarm_line)."""
        return [r["radio_id"] for r in self.store.q("SELECT DISTINCT radio_id FROM alarms WHERE incident_id = ? "
                                                    "AND radio_id != ''", (iid,))]

    def state(self, now: float | None = None) -> dict:
        """The screens' part of the CAD state: open alarms (until acknowledged), notices, the just acknowledged, and
        held: heard maydays acknowledged and not yet cleared (until All clear; in the database, so a restart keeps
        them)."""
        now = self.clock() if now is None else now
        notices = self._rows("a.ack_at IS NULL AND a.level = 'notice' AND a.created_at >= ?", (now - NOTICE_S,), 10)
        for a in notices:
            a["quiet"] = self._quiet(a["traffic_id"])
        windows = self.windows.state(now)
        for w in windows:
            w["quiet"] = not w.get("ours") and self._quiet(alarm_id=w.get("alarm_id"), tg=w.get("talkgroup"))   # (ours: never)
        return {"drill": bool(self.config()["drill"]),   # no clock here: the state has it, and the push sends what changed (#137)
                "open": self._rows("a.ack_at IS NULL AND a.level = 'alarm'", (), 20),
                "notices": notices,
                "recent": self._rows("a.ack_at >= ?", (now - RECENT_S,), 10),
                "held": self._rows(f"a.ack_at IS NOT NULL AND {held_until_clear('a')}", (), HELD_MAX,
                                   "a.at DESC, a.id DESC")[::-1],       # the newest HELD_MAX, oldest first
                "windows": windows}

    def unresolved(self, now: float | None = None) -> list[dict]:
        """Every alarm that is not over, the newest UNRESOLVED_MAX: for the app (sizeup/api/v1), which shows one until it
        is; the console keeps its own rules (state). Not acknowledged; or a heard mayday held until its All clear
        (held_until_clear, the newest HELD_MAX as on the console, and these first); or acknowledged with no all clear,
        while its call is open (LINKED_S at most) or, on no call, for UNLINKED_S. Of these last, a drill's and an
        aircraft's end with the acknowledgement, as a notice does. It only reads: nobody is alerted."""
        now = self.clock() if now is None else now
        held = f"SELECT h.id FROM alarms h WHERE h.ack_at IS NOT NULL AND {held_until_clear('h')} ORDER BY h.at DESC, h.id DESC LIMIT ?"
        return self._rows("a.id IN (SELECT x.id FROM alarms x LEFT JOIN incidents o ON o.id = x.incident_id "
                          f"WHERE x.id IN ({held}) OR (x.level = 'alarm' AND x.clear_at IS NULL AND (x.ack_at IS NULL OR (x.drill = 0 AND x.source != 'adsb' "
                          "AND ((o.status IN ('queued', 'pending', 'active') AND x.ack_at >= ?) OR (o.id IS NULL AND x.ack_at >= ?))))) "
                          f"ORDER BY x.id IN ({held}) DESC, x.at DESC, x.id DESC LIMIT ?)",
                          (HELD_MAX, now - LINKED_S, now - UNLINKED_S, HELD_MAX, UNRESOLVED_MAX), UNRESOLVED_MAX)

    def _quiet(self, traffic_id: str = "", alarm_id=None, tg=None) -> bool:
        """Someone else's emergency on a service Settings > Radios > Emergencies doesn't list (fire and EMS by default:
        a bus, DOT): the screens show no strip and no toast for it, only the muted EM on its row in Radio (cad.js
        emLoud, the same rule). By its transmission's row (traffic_id, an alarm's, or the newest on the talkgroup of the
        county system: a window is the county's). Quiet ONLY when that row's service is known and isn't listed. Never
        when unsure: the row isn't in the log, its service is blank, it is ours, one of our rigs keyed it, it is a
        scene-safety row, or its alarm is a full alarm ("Other agency's button: the full alarm"). Presentation only."""
        try:
            if alarm_id is not None:
                a = self.store.one("SELECT traffic_id, level, rig FROM alarms WHERE id = ?", (alarm_id,))
                if a is not None and (a["level"] == "alarm" or self._ours(a["rig"])):
                    return False
                traffic_id = traffic_id or (a or {}).get("traffic_id") or ""
            cols = "service, ours, safety, rig"
            if traffic_id:
                r = self.store.one(f"SELECT {cols} FROM radio_traffic WHERE id = ?", (traffic_id,))
            elif tg is not None:
                from sizeup import sourcekeys
                r = self.store.one(f"SELECT {cols} FROM radio_traffic WHERE talkgroup = ? AND system IN ('', ?) "
                                   "ORDER BY start DESC LIMIT 1", (tg, sourcekeys.COUNTY))
            else:
                r = None
        except Exception:  # noqa: BLE001 - no log table here: shown as before
            return False
        if r is None or not r["service"] or r["ours"] or (r["safety"] and r["safety"] != "dismissed") or self._ours(r["rig"]):
            return False
        loud = getattr(self.cad, "em_prominent", None)
        return r["service"] not in (("fire", "ems", "other") if loud is None else loud)

    def history(self, limit: int = 200) -> list[dict]:
        rows = self._rows("1 = 1", (), 100000)
        return list(reversed(rows))[:limit]
