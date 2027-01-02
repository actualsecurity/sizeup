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

Proof for a heard mayday (#1664, sizeup/cad/proof.py: the table). One alarm word in one model's text raises nothing by
itself. With the button near, the word twice, a second transmission with alarm words, or a drill, it alarms at once.
Else it is kept aside (table mayday_checks: not an alarm, so nothing shows, pushes or touches a call) and `ask_second`
has another model transcribe the clip: it hears it, the alarm is raised at the time it was said; both texts are bare
(proof.clears), nothing but the Intel page's "possible mayday, not confirmed". With no answer in time
(proof.WAIT_S from the text) it is raised marked "not confirmed"
(`unconfirmed`), but for 60 Control's own console saying a time or an acknowledgement. A check left pending by a restart
or a handover is settled by the new leader at once. Later proof takes the mark off; another model's new transcript
bare by the same rule ends an alarm still unconfirmed, unacknowledged, on no call and
without other proof. The station's whisper and small models only ever confirm.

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
            "ADS-B: squawk ended", with an "Ended" push. Back within 30 minutes it is the same alarm, on again
            (aircraft_again). Marked everywhere as public ADS-B data, not an official
            notification. Drill mode marks it like any other alarm.

Which alarms are pushed (the owner, 2026-12-25: "only push pcfd emergency button pushes to the phones or
rigs related to our calls"; and another department's spoken mayday on Fire/EMS 15 while we aren't on that call: "for
now it should not"): Alarms.push_decision. It decides the pushes only: every console and wall board shows,
sounds, acknowledges and clears an alarm the same either way (the card adds "No push: not ours"). An aircraft alarm, a
drill and a mayday heard on one of our own analog channels are pushed as always. A mayday heard on a shared channel
(a county talkgroup, paging) is pushed when the radio or its unit is ours or on an open call, the words name our units,
department or towns, or we have an open call (emergency or not, never a notice) that may be on that channel (the setting
shared_mayday_ours_only, on by default; off: every heard mayday is pushed). A button alone (no alarm words heard) is pushed when its radio is
one of the department's units; or its unit or radio is on one of the open calls; or nothing names its unit and it is on
one of our own analog fireground channels, or on a shared channel an open call is operating on (a call with nothing on it
for STALE_CALL_S no longer stands for "any open call"). A radio whose talker alias names a unit or department that isn't ours
is another department's (_other_department): pushed, button or mayday, only when it is on an open call (also by its
alias's unit code or department: the county feed's list, outside and mutual-aid units), when a mayday's words name us,
or, a mayday only, while a call of ours has other departments on it or is mutual aid. When that can't be told
(an error, missing data) it is pushed. One not pushed is looked at again (recheck, every RECHECK_S, and on each new
transcript) and pushed once, late, if it becomes ours, up to MAX_AGE_S * LATE_FILL_SLACK after it ended.

Runs on the CAD of record (all-in-one or the hub). A station forwarding to a hub raises nothing itself: it
sends the hub an "alarm" event for the button at the end of the call, and the transcripts as always.
"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime
from typing import Callable, NamedTuple

from sizeup.logerr import kind as errkind
from sizeup import addrunit, logscrub, radionames, stt_quality
from sizeup.cad import proof
from sizeup.cad.outside import _abbrev, _key, dept_key
from sizeup.cad.lists import HOME_DEPARTMENT
from sizeup.cad.pagematch import mutual_aid
from sizeup.cad.radios import fm_system, is_dispatcher
from sizeup.cad.sources import PAGING
from sizeup.cad.store import OPERATOR_MAX, TZ, CadError, assumed
from sizeup.talkers import spoken

SECTION = "alarms"                         # settings_overrides section (audited under "system")
GAP = "..."
GAP_WORDS = 6
NEGATORS = frozenset({"no", "not", "none", "nobody", "nothing", "negative", "zero"})
KEYWORDS = ("mayday", "may day may day", "emergency traffic", "firefighter down", "fire fighter down", "member down",
            "lost firefighter", "lost fire fighter", "par ... missing", "par ... unaccounted")
SETTING_KEYS = ("keywords", "channels", "other", "drill", "shared_mayday_ours_only")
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
COLUMNS = (("repeat_at", "REAL"), ("pushed", "INTEGER"), ("push_note", "TEXT NOT NULL DEFAULT ''"),        # push_decision
           ("source", "TEXT NOT NULL DEFAULT ''"), ("subject", "TEXT NOT NULL DEFAULT ''"),   # added after #128
           ("clear_by", "TEXT NOT NULL DEFAULT ''"), ("clear_at", "REAL"),                    # All clear, 2026-10-14
           ("stuck", "TEXT NOT NULL DEFAULT ''"),                                            # #190
           ("late", "REAL NOT NULL DEFAULT 0"),                                             # #747
           ("held", "INTEGER NOT NULL DEFAULT 1"),  # a heard mayday stays on the strip until All clear (below)
           ("unconfirmed", "INTEGER NOT NULL DEFAULT 0"),                                    # #1664
           ("ended_at", "REAL"), ("ended_why", "TEXT NOT NULL DEFAULT ''"),                  # #1467
           ("ntfy_word", "TEXT NOT NULL DEFAULT ''"), ("ntfy_word_at", "REAL"), ("ntfy_due", "REAL"),
           ("ntfy_lost", "INTEGER NOT NULL DEFAULT 0"), ("lost_first_at", "REAL"),
           ("acft", "TEXT NOT NULL DEFAULT ''"), ("heard_at", "REAL"),
           ("ntfy_hush", "INTEGER NOT NULL DEFAULT 0"))
# The screens' "held" list: heard alarms acknowledged and not yet given the All clear. A database from before it holds
# every mayday ever acknowledged without one: those whose transmission ended over MAX_AGE_S before the upgrade (too old
# to raise, today) are left off (held = 0); they can still be cleared from their Radio row.
HELD_MAX = 100                             # the newest this many on the screens
# The screens' open list and notices (state). Never left out: a mayday (any alarm phrase but "emergency traffic" alone),
# the emergency button, an aircraft emergency. The rest (those, and drills) fill what room is left, the newest, and the
# newest REST_MIN of them always; "more" says how many are not listed.
OPEN_MAX = 20
REST_MIN = 3
NOTICE_MAX = RECENT_MAX = 10
UNACKED = "a.ack_at IS NULL AND a.level = 'alarm'"
NEVER_LEFT_OUT = """a.drill = 0 AND (a.emergency = 1 OR a.source = 'adsb' OR a.keywords NOT IN ('[]', '["emergency traffic"]'))"""
RECHECK_S = 5.0                            # an alarm not pushed yet is looked at again this often (Alarms.watch)
SETTLE_S = 0.5                             # ... and a mayday waiting for its second model this often (#1664)
WORD_GONE = "new transcript: no mayday"    # who cleared an unconfirmed alarm a new transcript took the word from
UNCONFIRMED = " (not confirmed)"
POSSIBLE_S, POSSIBLE_MAX = 600.0, 5        # how long, and how many, "possible mayday" lines
WEAK_MODEL = re.compile(r"tiny|base|small")
SAME_S = 0.5                               # two transmissions starting this close are two copies of one
CHECK_STATS_S = 30 * 86400                 # Health's second looks
# Alarms.push_decision's reasons. Push:
PUSH_AIRCRAFT = "aircraft"                 # an aircraft emergency (ADS-B)
PUSH_HEARD = "heard"                       # mayday words on our own analog channel (or shared_mayday_ours_only off)
PUSH_NAMES_US = "names_us"                 # a shared channel's mayday naming our unit, department or town
PUSH_OPEN_EMERGENCY = "open_emergency"     # a shared channel's mayday while a call of ours may be on it
PUSH_DRILL = "drill"                       # drill mode: as before, never filtered
PUSH_OUR_UNIT = "our_unit"                 # the radio is on one of the department's units
PUSH_ON_OUR_CALL = "on_our_call"           # its unit or radio is assigned or linked to an open call
PUSH_OUR_FIREGROUND = "our_fireground"     # an unidentified radio on our own analog channel
PUSH_CALL_ON_CHANNEL = "call_on_channel"   # an unidentified radio on a shared channel an open call is operating on
PUSH_NAMED = "named"                       # a radio a person named in Settings, with no unit: may be one of ours
PUSH_OUTSIDE_SCENE = "outside_scene"       # another department's mayday; a call of ours has other departments on it
PUSH_UNSURE = "unsure"                     # it couldn't be told (an error, missing data): push
# No push:
NOPUSH_NOT_OURS = "not_ours"               # another department's radio, on none of the open calls
NOPUSH_NO_CALL = "no_call"                 # an unidentified radio on a shared channel no open call is on
NOPUSH_OTHER_DEPT = "not_ours_alias"       # its talker alias names another department's radio, on none of the open calls
NOPUSH_MAYDAY = "no_mayday"                # a shared channel's mayday that isn't ours
NOPUSH_LATE_WORDS = "late_words"           # a notice: alarm words that came too late to push
PUSH_WHY = {
    PUSH_AIRCRAFT: "aircraft emergency", PUSH_HEARD: "alarm words heard", PUSH_DRILL: "drill",
    PUSH_NAMES_US: "the words name us", PUSH_OPEN_EMERGENCY: "we have an open call",
    NOPUSH_MAYDAY: "Mayday on a shared channel: not our radio, on none of our open calls, not naming us, and no "
                   "call of ours on that channel",
    PUSH_OUR_UNIT: "our unit", PUSH_ON_OUR_CALL: "on one of our open calls",
    PUSH_OUR_FIREGROUND: "unidentified radio on our fireground channel",
    PUSH_CALL_ON_CHANNEL: "unidentified radio on a channel one of our open calls is using",
    PUSH_NAMED: "a radio named in Settings with no unit, or aliased as ours: may be ours",
    PUSH_UNSURE: "couldn't tell whose it is",
    PUSH_OUTSIDE_SCENE: "we have an open call with other departments",
    NOPUSH_OTHER_DEPT: "Another department's radio",
    NOPUSH_NOT_OURS: "Another department's radio, on none of our open calls",
    NOPUSH_NO_CALL: "Unidentified radio on a shared channel none of our open calls is using",
    NOPUSH_LATE_WORDS: "Alarm words heard too late to push"}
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
  ended_at REAL,                        -- adsb: when the emergency ended, whoever had acknowledged it (#1467)
  ended_why TEXT NOT NULL DEFAULT '',   -- ... and "ADS-B: <why>"
  ntfy_word TEXT NOT NULL DEFAULT '',   -- adsb: ntfy's last word: "" on | "lost" | "left" | "ended" (_aircraft_word)
  ntfy_word_at REAL,                    -- ... when it last said lost, left or heard again
  ntfy_due REAL,                        -- ... and when a held one is looked at again
  ntfy_lost INTEGER NOT NULL DEFAULT 0, -- ... 1: its one sounding loss has been said
  lost_first_at REAL,                   -- adsb: its first "no longer heard" or "left the area" (the app's one sound)
  acft TEXT NOT NULL DEFAULT '',        -- adsb: the aircraft as the watch last gave it (JSON), for a restart
  heard_at REAL,                        -- ... and when it was last heard, NULL: from before this was kept
  ntfy_hush INTEGER NOT NULL DEFAULT 0, -- 1: this ending was found at a start after a long stop: said silently
  stuck TEXT NOT NULL DEFAULT '',       -- the flag turned out stuck (#190): on whom, "BUS237 (21237)"
  late REAL NOT NULL DEFAULT 0,         -- #747: a P25 call from while sizeup was down: s after it ended it was raised
  held INTEGER NOT NULL DEFAULT 1,      -- 0: from before the held list, too old to put on it
  repeat_at REAL,                       -- the button's last repeat press merged into this one (the late push's age)
  pushed INTEGER,                       -- ntfy's alert: 1 sent, 0 not, NULL not recorded (an older row, an aircraft)
  push_note TEXT NOT NULL DEFAULT '',   -- the push_decision reason
  unconfirmed INTEGER NOT NULL DEFAULT 0  -- #1664: raised on one model's word, no second answer
);
CREATE INDEX IF NOT EXISTS alarms_ack ON alarms(ack_at);
CREATE TABLE IF NOT EXISTS mayday_checks (    -- #1664: a heard mayday that needed proof (never an alarm by itself)
  traffic_id TEXT PRIMARY KEY,
  at REAL NOT NULL,
  channel TEXT NOT NULL DEFAULT '',     -- channel_key
  created_at REAL NOT NULL,
  t TEXT NOT NULL,                      -- the transmission as on_traffic had it (JSON)
  model TEXT NOT NULL DEFAULT '',       -- which wrote its text
  second TEXT NOT NULL DEFAULT '',
  second_model TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL,                  -- pending | raised | quiet
  reason TEXT NOT NULL DEFAULT '',      -- proof.py's
  decided_at REAL,
  dismissed INTEGER NOT NULL DEFAULT 0  -- its "possible mayday" line, put away
);
CREATE INDEX IF NOT EXISTS mayday_checks_state ON mayday_checks(state, at);
"""


def _county() -> str:
    from sizeup import sourcekeys
    return sourcekeys.COUNTY


# -- the words -----------------------------------------------------------------------------------------

# Whether words name us, for the push only (the feed's matcher, made to miss less: a needless push costs far less
# than a missed one): "PC" / "P.C." anywhere (never another agency's), and numbers said as words.
BARE_PC = re.compile(r"(?<![\w.-])P\.?\s?C\.?(?![\w-])(?!\s*(?:PD|P\.D|EMS|E\.M\.S|police|ambulance)(?![a-z]))", re.I)
_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
         "seventeen eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_NUM = "|".join(sorted([*_ONES, *_TENS, "oh"], key=len, reverse=True))
NUMBER_WORDS = re.compile(rf"(?<![a-z])(?:(?:{'|'.join(_TENS)})[\s-]+(?:{'|'.join(_ONES[1:10])})(?![a-z])|(?:{_NUM})(?![a-z]))", re.I)


def number_forms(text: str) -> list[str]:
    """text as written, with number words as digits ("twenty three ninety one" -> "23 91"), and with neighbouring
    numbers run together ("six four" -> "64", "2391")."""
    def digits(m):
        got = [w for w in re.split(r"[\s-]+", m.group(0).lower()) if w]
        return str(sum(0 if w == "oh" else _ONES.index(w) if w in _ONES else 10 * (_TENS.index(w) + 2) for w in got))
    said = NUMBER_WORDS.sub(digits, text or "")
    return list(dict.fromkeys([text or "", said, re.sub(r"(?<=\d)[\s-]+(?=\d)", "", said)]))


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
    if key in ("drill", "shared_mayday_ours_only"):
        if not isinstance(value, bool):
            raise CadError(f"{key}: true or false")
        return value
    raise CadError(f"key: {', '.join(SETTING_KEYS)}")


def _model_name(model: str) -> str:
    """The model in a row's label, whatever ran it: "large-v3 (GPU pc)" -> "large-v3"."""
    name = str(model or "").split(" (")[0].strip().lower()
    return name.rsplit("/", 1)[-1].removeprefix("ggml-").removesuffix(".bin")


def other_model(a: str, b: str) -> bool:
    """Two row labels name two different models (not known: no)."""
    return bool(_model_name(a) and _model_name(b)) and _model_name(a) != _model_name(b)


def may_clear(model: str, writer: str) -> bool:
    """A second text that can clear a mention, or end an alarm: another model we would ask (the GPU's other one, AWS).
    Never the station's whisper or a small one: those can only confirm."""
    return (other_model(model, writer) and stt_quality.engine_of(model) != "station-whisper"
            and not WEAK_MODEL.search(_model_name(model)))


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
    if said and a.get("unconfirmed"):
        said += UNCONFIRMED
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


NOT_HEARD = "no longer reported"      # (the watch's: an ending we know nothing more of)
LEFT = "left the area"                # (... and one still in emergency, outside the area watched)
AIRCRAFT_WORD_S = 600.0               # ntfy says lost, left or heard again once in this long, per alarm


def _aircraft_state(ended_at, ended_why: str) -> str:
    """"" on | "lost" | "left" | "ended" (a real end: the squawk changed, it landed)."""
    if ended_at is None:
        return ""
    why = str(ended_why).removeprefix("ADS-B: ")
    return "lost" if why.startswith(NOT_HEARD) else "left" if why.startswith(LEFT) else "ended"


def _last_heard(ev: dict) -> str:
    """" · last heard 17:21 at 900 ft", as far as known."""
    seen, alt = ev.get("pos_at"), ev.get("alt")
    at = f"{_hms(seen)[:5]}" if seen else ""
    high = "on the ground" if alt == "ground" else f"{alt:,} ft" if isinstance(alt, (int, float)) else ""
    if at:
        return f" · last heard {at}" + (f" at {high}" if high else "")
    return f" · last altitude {high}" if high else ""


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


# "Any open call" (an unidentified radio's) is one with something on it this recently (Alarms._live)
STALE_CALL_S = 6 * 3600.0
STALE_ASSIGNED_S = 24 * 3600.0          # ... or this recently, while a unit of ours is still on it
# A talker alias that names nobody: the words radios are filled with before anyone names them, and their numbers
GENERIC_ALIAS = re.compile(r"(?:unknown|unk)(?![a-z]).*|(?:(?:mrrs|radio|portable|port|mobile|mob|subscriber|unit|spare|loaner|cache|test|"
                           r"user|talker|console|consolette|disp|base|default|new|temp|id|rid|p25|p|fd|fire|ems|fg|tac|"
                           r"ops|channel|ch)(?![a-z])[\s#\-_.:/]*\d*[\s#\-_.:/]*)+", re.I)
PORTABLE_SUFFIX = re.compile(r"(?<=\d)[\s\-]*(?:PORTABLE|PORT|PT|P|MOBILE|MOB)[\s#.\-]*\d*$", re.I)


# the department's own name at the start of an alias, however it is cut short ("PC12", "PC-FD", "PT CHESTER 12")
HOME_ALIAS = re.compile(r"^\W*(?:P[\s._-]*C(?:[\s._-]*F[\s._-]*D)?(?![A-Za-z])|P(?:OR)?T[\s._-]*CH[A-Za-z]*)"
                        r"(?![\s._-]*(?:PD|EMS|POLICE|AMB))", re.I)
ROLE_SUFFIX = re.compile(r"(?<=\d)[\s\-]*(?:FF|OFF|OIC|LT|CPT|CAPT)\d*$", re.I)
DEPARTMENT_WORDS = {"fd", "fire", "dept", "department", "ems", "chief", "car"}      # (says_department)
PERSON_WORDS = {"lt", "lieutenant", "capt", "cpt", "captain", "ff", "firefighter", "chief", "asst", "ast", "deputy",
                "off", "officer", "oic", "sgt", "medic", "emt", "probie", "mr", "ms", "mrs"}
NOT_A_TOWN = {"fire", "department", "dept", "fd", "district", "volunteer", "vol", "company", "co", "the", "of"}


def says_department(alias: str, department: str, as_department: bool = False) -> bool:
    """The alias names the department or its town: "SAMPLETOWN FF", "RB CHIEF" (Rye Brook).

    as_department, to call a radio another department's: a town is often a surname too, so the name counts only with a
    word that makes it a department before or after it (DEPARTMENT_WORDS, a unit code or number), and never after an
    initial, a rank or a role (CHIEF with no number): "J SAMPLETOWN" may be our own firefighter."""
    town = [w for w in re.findall(r"[a-z]+", str(department or "").lower()) if w not in NOT_A_TOWN]
    if not town:
        return False
    said = re.findall(r"[a-z0-9]+", str(alias or "").lower())
    short = "".join(w[0] for w in town)
    forms = [town] + ([[short], [short + "fd"]] if len(town) > 1 else [])

    def number(i: int) -> bool:
        return 0 <= i < len(said) and any(c.isdigit() for c in said[i])
    for form in forms:
        for i in range(len(said) - len(form) + 1):
            j = i + len(form)
            if said[i:j] != form:
                continue
            if not as_department:
                return True
            before = said[i - 1] if i else ""
            after = said[j] if j < len(said) else ""
            if before == "chief" and number(i - 2):
                return True
            if before in PERSON_WORDS or (len(before) == 1 and before.isalpha()):
                continue
            if (len(town) > 1 and form == [short + "fd"]) or after in DEPARTMENT_WORDS or number(j) \
                    or before in DEPARTMENT_WORDS or number(i - 1):
                return True
    return False


def real_alias(alias: str, radio_id: str) -> bool:
    """Does a talker alias name someone? Not empty, the ID itself, a long bare number, a console's or a filler."""
    a = " ".join(str(alias or "").split())
    rid = str(radio_id or "").strip()
    if not a or (rid and rid.upper() in a.upper()) or is_dispatcher(a) or GENERIC_ALIAS.fullmatch(a):
        return False
    return any(c.isalpha() for c in a) or 0 < sum(c.isdigit() for c in a) <= 5


def alias_codes(alias: str) -> list[str]:
    """The ways a talker alias may hold a unit code: any run of its words ("E88 P1", "FD CHIEF 2421"), a portable or
    role suffix off ("E88FF2")."""
    words = [w for w in re.split(r"[\s/_.,()]+", str(alias or "")) if w]
    runs = [" ".join(words[i:j]) for i in range(len(words)) for j in range(i + 1, min(len(words), i + 4) + 1)]
    return list(dict.fromkeys(x for r in runs for x in (r, PORTABLE_SUFFIX.sub("", r), ROLE_SUFFIX.sub("", r)) if x))


def first_alert_until(a: dict) -> float:
    """When it is too late for an alarm's FIRST alert, for every sender (ntfy, the phone app): about 33 minutes after it
    ended, or was last pressed. a: an alarm's row. (Alarms.recheck's query keeps the same limit.)"""
    return float(a["repeat_at"] or a["end"] or a["at"]) + MAX_AGE_S * LATE_FILL_SLACK


class PushDecision(NamedTuple):
    """Alarms.push_decision's answer. reason: one of the PUSH_* / NOPUSH_* constants (PUSH_WHY: in words).
    incident_id: the open call that made it ours, when one did."""
    push: bool
    reason: str
    incident_id: int | None = None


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
        self._unsure: set[tuple[str, str]] = set()      # push_decision's errors already logged
        self.clock = cad.clock
        self._lock = threading.RLock()
        self.on_change: Callable[[], None] = lambda: None
        self.on_clear: Callable[[dict], None] = lambda a: None
        # (ev, again, why, first loss) -> True: the intel squawk push said it, so the alarm doesn't (sizeup/intel/airport.py)
        self.aircraft_say: Callable[[dict, bool, str, bool], bool] | None = None
        self._acft: dict[int, dict] = {}          # the alarm's aircraft, as the watch last gave it
        # THE moment an alarm's alert becomes due: at once, or late (a radio identified, a unit assigned, words heard).
        # Called once per alarm (per run of the process), with the alarm and its PushDecision, whatever ntfy is set
        # to; never for one push_decision says no to. A second sender (the app's) hooks this and keeps its own record.
        self.on_push: Callable[[dict, PushDecision], None] = lambda a, d: None
        self._hooked: set[int] = set()
        self._unrecorded: set[int] = set()        # pushed, but the record couldn't be written: never twice
        # #1664, set by the app. ask_second(tid, {model, source, talkgroup, key}) -> another model was asked about the
        # clip (its answer comes to second(); it never blocks); None / False: there is none to ask.
        self.ask_second: Callable[[str, dict], bool] | None = None
        # on_proof(tid, "confirmed" | "quiet", the second text, its model): the Intel page's entry
        self.on_proof: Callable[[str, str, str, str], None] = lambda tid, how, text, model: None
        self._asked: set[str] = set()             # checks this process asked for (another's: settled at once)
        self._raising: set[str] = set()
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
            self.store.db.execute("DELETE FROM mayday_checks WHERE created_at < ?", (self.clock() - KEEP_S,))

    # -- settings (Settings > App > Console > Alerts > Emergency alarms; POST /api/cad/settings/alarms) -------------------------------

    def default_channels(self) -> list[str]:
        s = self.cad.s
        tgs = sorted(set(s.incident_talkgroups) | set(getattr(s, "airport_talkgroups", ())))
        return [*s.tactical, *(f"tg:{t}" for t in tgs)]

    def defaults(self) -> dict:
        return {"keywords": list(KEYWORDS), "channels": self.default_channels(), "other": "notice", "drill": False,
                "shared_mayday_ours_only": True}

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
        if key not in SETTING_KEYS:
            raise CadError(f"key: {', '.join(SETTING_KEYS)}")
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

    def says(self, text: str) -> bool:
        """These words hold one of the alarm phrases (as set in Settings)."""
        return bool(find(text, self.config()["keywords"])[0])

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
        todo: list[Callable[[], object]] = []      # #1664: asks and follow-ups, out of the lock
        a = self._on_traffic(t, todo)
        if emergency and a is not None and a.get("emergency") and not a.get("clear_at"):
            self.windows.link(t.get("talkgroup"), a["id"])
        if a is not None and self._announce(a["id"]):
            self.on_change()
            a = self.get(a["id"])
        for job in todo:
            try:
                job()
            except Exception as e:  # noqa: BLE001 - a check left pending is settled by settle()
                self.log(f"alarms: mayday check: {type(e).__name__}")
        if todo:                                   # (a check may have been settled meanwhile)
            row = self.store.one("SELECT id FROM alarms WHERE traffic_id = ?", (str(t.get("id") or ""),))
            a = self.get(row["id"]) if row is not None else a
        return a

    def _on_traffic(self, t: dict, todo: list) -> dict | None:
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
        acked_line = None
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
                    # still pressing: not too old to push yet; a rig named since it was raised is said
                    if cur["pushed"] == 0 or (rig and not cur["rig"]):
                        with self.store.tx() as db:
                            self._touch(aid=cur["id"])
                            db.execute("UPDATE alarms SET repeat_at = MAX(COALESCE(repeat_at, 0), ?), "
                                       "rig = CASE WHEN rig = '' THEN ? ELSE rig END, updated_at = ? WHERE id = ?",
                                       (end, rig, now, cur["id"]))
                    if not heard:
                        return self.get(cur["id"])
                    cur = None                          # new words: their own alarm
            unconfirmed = False
            if cur is None:
                if not emergency:
                    chk = self._check_of(tid)
                    if chk is not None and chk["state"] == "pending":
                        self._answered(chk, t, text, heard, todo)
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
                if t.get("proven") is not None:
                    unconfirmed = not t["proven"]
                elif heard and not emergency and not old:      # (#1664: one word, one model: proof first)
                    try:
                        verdict = self._prove(t, tid, text, cfg, now, todo)
                    except Exception as e:  # noqa: BLE001 - never lost for a failed check
                        self.log(f"alarms: {tid}: mayday check: {type(e).__name__}")
                        verdict = proof.Verdict(proof.RAISE, proof.NO_ANSWER)
                    if verdict.action != proof.RAISE:
                        return None
                    unconfirmed = not verdict.confirmed
                elif heard and not emergency:      # (too late to push, so nobody is asked: what is known decides, #1697)
                    verdict = self._late_verdict(t, tid, text, cfg)
                    if verdict.action != proof.RAISE:
                        self.log(f"alarms: {tid} on {t.get('source')}: possible mayday, {(now - end) / 60:.0f} min after it "
                                 f"ended, not confirmed ({verdict.reason}): logged only")
                        return None
                    unconfirmed = not verdict.confirmed
                if heard and not unconfirmed:           # (the intel entry of the same words, if held: let go)
                    todo.append(lambda: self.on_proof(tid, "confirmed", "", ""))
                if emergency or heard:
                    todo.append(lambda: self._proof_for_others(tid, t, start, emergency, bool(heard)))
                with self.store.tx() as db:
                    self._touch(tid)
                    aid = db.execute(
                        "INSERT INTO alarms (traffic_id, at, end, created_at, updated_at, level, emergency, via, keywords, spans, "
                        "text, named, channel, talkgroup, unit, rig, radio_id, drill, late, pushed, unconfirmed) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
                        (tid, start, end, now, now, level, int(emergency), via if emergency else "", json.dumps(heard),
                         json.dumps(spans), text,
                         json.dumps(named), str(t.get("source") or ""), t.get("talkgroup"), str(t.get("unit") or ""), rig,
                         str(t.get("radio_id") or ""), int(bool(cfg["drill"])),
                         max(1.0, now - end) if late else 0.0, int(unconfirmed))).lastrowid
                    db.execute("UPDATE mayday_checks SET state = 'raised', decided_at = ? WHERE traffic_id = ? AND "
                               "state != 'raised'", (now, tid))
                a = self.get(aid)
                self.log(f"alarms: {'DRILL ' if a['drill'] else ''}{level.upper()} {line(a)}"
                         + (f" ({logscrub.said(text)})" if text else ""))     # (never the words)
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
                if a["unconfirmed"]:
                    self._later(a, t, text, emergency, cfg, todo)
                elif emergency and not a["emergency"]:
                    todo.append(lambda: self._proof_for_others(tid, t, start, True, False))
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
                    with self.store.tx() as db:     # (a notice was never pushed, whatever its row says: now due)
                        db.execute("UPDATE alarms SET pushed = 0 WHERE id = ?", (a["id"],))
                    self.log(f"alarms: notice {a['id']} is now an ALARM: {line(self.get(a['id']))}")
                elif kws != a["keywords"]:
                    self.log(f"alarms: {a['id']} also heard {', '.join(k for k in kws if k not in a['keywords'])}")
                a = self.get(a["id"])
                acked_line = a if a["ack_at"] else None
            if not a["incident_id"]:
                a = self._link(a, acked_line is not None)
        self._announce(a["id"])                      # (before the screens' look: the card says what became of it)
        a = self.get(a["id"])
        self.on_change()
        return a

    # -- a heard mayday's proof (#1664, proof.py) --------------------------------------------------------

    def _check_of(self, tid: str) -> dict | None:
        return self.store.one("SELECT * FROM mayday_checks WHERE traffic_id = ?", (tid,))

    def _button_near(self, t: dict, at: float) -> bool:
        tg, rid = t.get("talkgroup"), str(t.get("radio_id") or "")
        where = "talkgroup = ?" if tg is not None else "talkgroup IS NULL AND channel = ?"
        if self.store.one(f"SELECT 1 AS x FROM alarms WHERE emergency = 1 AND ABS(at - ?) <= ? AND (({where}) OR "
                          "(radio_id != '' AND radio_id = ?)) LIMIT 1",
                          (at, proof.BUTTON_NEAR_S, tg if tg is not None else str(t.get("source") or ""), rid)):
            return True
        return tg is not None and any(w["talkgroup"] == tg and w["since"] - proof.BUTTON_NEAR_S <= at <= w["until"]
                                      for w in self.windows.state(at))

    def _others(self, tids: tuple, t: dict, at: float) -> int:
        """Other transmissions with alarm words on this channel within proof.OTHER_S."""
        tg = t.get("talkgroup")
        where = "talkgroup = ?" if tg is not None else "talkgroup IS NULL AND channel = ?"
        a = self.store.one(f"SELECT COUNT(*) AS n FROM alarms WHERE keywords != '[]' AND {where} AND ABS(at - ?) <= ? "
                           "AND ABS(at - ?) >= ? AND traffic_id NOT IN (?, ?)",
                           (tg if tg is not None else str(t.get("source") or ""), at, proof.OTHER_S, at, SAME_S, *tids))["n"]
        c = self.store.one("SELECT COUNT(*) AS n FROM mayday_checks WHERE channel = ? AND ABS(at - ?) <= ? AND "
                           "ABS(at - ?) >= ? AND traffic_id NOT IN (?, ?)",
                           (self.channel_key(t), at, proof.OTHER_S, at, SAME_S, *tids))["n"]
        return a + c

    @staticmethod
    def _second_of(t: dict) -> str | None:
        """The other engine's words already with this transmission ("both")."""
        text = str(t.get("alt") or "")
        return text if text and other_model(t.get("alt_model"), t.get("model")) else None

    def _prove(self, t: dict, tid: str, text: str, cfg: dict, now: float, todo: list) -> proof.Verdict:
        """One transmission's alarm words, not yet an alarm (under our lock): raise now, or kept in mayday_checks."""
        start = float(t.get("start") or now)
        chk = self._check_of(tid)
        second, second_model = self._second_of(t), str(t.get("alt_model") or "")
        if chk is not None and other_model(t.get("model"), chk["model"]):
            second, second_model = text, str(t.get("model") or "")     # (this text is the other model's)
        # (the writer's model reading its clip again is no proof, for or against: the words first heard stand)
        said = text if chk is None or other_model(t.get("model"), chk["model"]) else json.loads(chk["t"]).get("text") or text
        args = dict(text=said, keywords=cfg["keywords"], end=float(t.get("end") or start), who=proof.who_said(str(t.get("rig") or ""), str(t.get("unit") or "")),
                    button_near=self._button_near(t, start),
                    others=self._others((tid, str(t.get("alarm_key") or tid)), t, start), drill=bool(cfg["drill"]))
        if second and not proof.hears(second, cfg["keywords"]) and not (      # (nothing to go on: still asked)
                may_clear(second_model, chk["model"] if chk else str(t.get("model") or ""))
                and proof.clears(said, second, cfg["keywords"], args["who"], args["end"])):
            second = None
        if chk is not None and chk["state"] == "quiet":
            v = proof.decide(second=second, waited_s=float("inf"), **args)
            if v.confirmed:                            # (a later yes, or later proof)
                todo.append(lambda: self.on_proof(tid, "confirmed", second or "", second_model))
                return v
            return proof.Verdict(proof.QUIET, chk["reason"])
        v = proof.decide(second=second, waited_s=max(0.0, now - chk["created_at"]) if chk else 0.0, **args)
        if chk is None and v.action == proof.RAISE:
            return v                                   # (proof at once: no check)
        if chk is None:
            with self.store.tx() as db:
                db.execute("INSERT INTO mayday_checks (traffic_id, at, channel, created_at, t, model, state) VALUES "
                           "(?, ?, ?, ?, ?, ?, 'pending')",
                           (tid, start, self.channel_key(t), now, json.dumps(t),
                            str(t.get("model") or "")))
        if v.action == proof.RAISE:                    # (the alarm's insert marks it raised)
            with self.store.tx() as db:
                db.execute("UPDATE mayday_checks SET reason = ?, second = ?, second_model = ? WHERE traffic_id = ?",
                           (v.reason, second or "", second_model if second else "", tid))
        elif v.action == proof.QUIET:
            self._quiet_check(tid, v.reason, second, second_model, todo)
        elif chk is None:
            self.log(f"alarms: {tid} on {t.get('source')}: an alarm word, one model: asking a second")
            todo.append(lambda: self._ask(tid, t))
        return v

    def _late_verdict(self, t: dict, tid: str, text: str, cfg: dict) -> proof.Verdict:
        """Alarm words that came too late to push (a notice on the screens): the proof there is now, with no second model
        asked. Without any it says "not confirmed"; quiet only when another engine already read it as something else."""
        try:
            start = float(t.get("start") or 0.0)
            end, who, second = float(t.get("end") or start), self._who(t), self._second_of(t)
            if second and not proof.hears(second, cfg["keywords"]) and not (
                    may_clear(str(t.get("alt_model") or ""), str(t.get("model") or ""))
                    and proof.clears(text, second, cfg["keywords"], who, end)):
                second = None
            v = proof.decide(text, cfg["keywords"], who, button_near=self._button_near(t, start), end=end, second=second,
                             others=self._others((tid, str(t.get("alarm_key") or tid)), t, start),
                             waited_s=float("inf"), drill=bool(cfg["drill"]))
            if v.confirmed or second:
                return v
        except Exception as e:  # noqa: BLE001 - never lost for a failed check
            self.log(f"alarms: {tid}: mayday check: {type(e).__name__}")
        return proof.Verdict(proof.RAISE, proof.NO_ANSWER)

    def _set_check(self, tid: str, state: str, reason: str, second: str | None = None, model: str = "") -> None:
        with self.store.tx() as db:
            db.execute("UPDATE mayday_checks SET state = ?, reason = ?, second = CASE WHEN ? = '' THEN second ELSE ? END, "
                       "second_model = CASE WHEN ? = '' THEN second_model ELSE ? END, decided_at = ? "
                       "WHERE traffic_id = ?",
                       (state, reason, second or "", second or "", model if second else "", model, self.clock(), tid))

    def _quiet_check(self, tid: str, reason: str, second: str | None, model: str, todo: list) -> None:
        self._set_check(tid, "quiet", reason, second, model)
        self.log(f"alarms: {tid}: possible mayday, not confirmed ({reason}): no alarm")
        todo.append(lambda: self.on_proof(tid, "quiet", second or "", model))
        todo.append(lambda: self.on_change())

    def _answered(self, chk: dict, t: dict, text: str, heard: list, todo: list) -> None:
        """A pending check's transmission again, without the alarm words (under our lock): another model's text is the
        second answer; its own model's is none."""
        tid = chk["traffic_id"]
        second, model = self._second_of(t), str(t.get("alt_model") or "")
        if text and other_model(t.get("model"), chk["model"]):
            second, model = text, str(t.get("model") or "")
        if not heard and second and self._clears(chk, second, model):
            self._quiet_check(tid, proof.NOT_HEARD, second, model, todo)

    def _clears(self, chk: dict, second: str, model: str) -> bool:
        """proof.clears, against the words first heard, by a model whose word counts for that."""
        t = json.loads(chk["t"])
        return may_clear(model, chk["model"]) and proof.clears(
            str(t.get("text") or ""), second, self.config()["keywords"], self._who(t), float(t.get("end") or chk["at"]))

    def _later(self, a: dict, t: dict, text: str, emergency: bool, cfg: dict, todo: list) -> None:
        """An unconfirmed alarm's transmission again (under our lock): proof takes the mark off; a new transcript
        without the word ends it, unless somebody has it in hand (acknowledged)."""
        chk = self._check_of(a["traffic_id"])
        first = chk["model"] if chk else ""
        second = self._second_of(t)
        aid = a["id"]
        if (emergency or t.get("proven")
                or (second and proof.hears(second, cfg["keywords"]))
                or (other_model(t.get("model"), first) and proof.hears(text, cfg["keywords"]))):
            todo.append(lambda: self._confirm(aid))
        elif text and t.get("replaced"):
            todo.append(lambda: self._word_gone(aid, text, str(t.get("model") or "")))

    def _confirm(self, aid: int) -> None:
        with self._lock:
            a = self.get(aid)
            if not a["unconfirmed"]:
                return
            now = self.clock()
            with self.store.tx() as db:
                self._touch(aid=aid)
                db.execute("UPDATE alarms SET unconfirmed = 0, updated_at = ? WHERE id = ?", (now, aid))
                if a["incident_id"]:
                    self.store._event(db, a["incident_id"], "alarm", line(dict(a, unconfirmed=0)) + "; confirmed", at=now)
        self.log(f"alarms: {aid}: confirmed")
        self.on_proof(a["traffic_id"], "confirmed", "", "")
        self.on_change()

    def _word_gone(self, aid: int, second: str, model: str) -> None:
        """A late second text ends a sounding, unconfirmed alarm: by the same both-bare rule only, and never one a
        person has in hand, a call was changed for, or that has other proof."""
        a = self.get(aid)
        if a["clear_at"] or a["ack_at"] or a["incident_id"] or a["emergency"] or not a["unconfirmed"]:
            return
        chk = self._check_of(a["traffic_id"])
        if chk is None or not self._clears(chk, second, model):
            return
        t = json.loads(chk["t"])
        tids = (a["traffic_id"], str(t.get("alarm_key") or a["traffic_id"]))
        if self._others(tids, t, float(chk["at"])) or self._button_near(t, float(chk["at"])):
            return
        self.all_clear(aid, {"operator": WORD_GONE})
        self._set_check(a["traffic_id"], "quiet", proof.NOT_HEARD, second, model)
        self.on_proof(a["traffic_id"], "quiet", second, model)

    def _proof_for_others(self, tid: str, t: dict, at: float, button: bool, words: bool) -> None:
        """This transmission (a button, or alarm words) is proof for others near it on the channel, or the radio's."""
        span = proof.BUTTON_NEAR_S if button else proof.OTHER_S
        key, rid = self.channel_key(t), str(t.get("radio_id") or "")
        states = ("pending", "quiet") if button else ("pending",)
        for c in self.store.q(f"SELECT * FROM mayday_checks WHERE state IN ({','.join('?' * len(states))}) AND "
                              "ABS(at - ?) <= ? AND traffic_id != ?", (*states, at, span, tid)):
            if not button and abs(c["at"] - at) < SAME_S:
                continue
            if c["channel"] == key or (button and rid and str(json.loads(c["t"]).get("radio_id") or "") == rid):
                self._raise_check(c["traffic_id"], True, proof.BUTTON if button else proof.OTHER_TX, states)
        if not (button or words):
            return
        for a in self.store.q("SELECT id, traffic_id, radio_id FROM alarms WHERE unconfirmed = 1 AND clear_at IS NULL "
                              "AND ABS(at - ?) <= ? AND traffic_id != ?", (at, span, tid)):
            chk = self._check_of(a["traffic_id"])
            if (chk and chk["channel"] == key) or (button and rid and a["radio_id"] == rid):
                self._confirm(a["id"])

    def _ask(self, tid: str, t: dict) -> None:
        """Another model for this clip; none to ask: settled now."""
        self._asked.add(tid)
        asked = False
        try:
            if self.ask_second is not None:
                asked = bool(self.ask_second(tid, {"model": str(t.get("model") or ""), "source": str(t.get("source") or ""),
                                                   "talkgroup": t.get("talkgroup"), "key": self.channel_key(t)}))
        except Exception as e:  # noqa: BLE001 - nothing to wait for then
            self.log(f"alarms: {tid}: second model: {type(e).__name__}")
        if not asked:
            self.second(tid, None)

    def second(self, tid: str, text: str | None, model: str = "") -> bool:
        """Another model's words for a transmission (the one ask_second asked, or any that came): None, none will
        come. False: they settle nothing (garbled, the writer's own model, or one that may only confirm)."""
        cfg = self.config()
        todo: list = []
        raise_ = None
        with self._lock:
            chk = self._check_of(tid)
            if chk is None or not self.store.may_write():
                return True
            if text is not None and _model_name(chk["model"]) and not other_model(model, chk["model"]):
                return False                           # (the writer's own reading: no second one)
            yes = text is not None and proof.hears(text, cfg["keywords"])
            clear = text is not None and not yes and self._clears(chk, text, model)
            if text is not None and not yes and not clear and not (       # (a waiting one hears other words: it alarms)
                    chk["state"] == "pending" and may_clear(model, chk["model"]) and proof.words_of(text)):
                return False
            if chk["state"] == "raised":
                a = self.store.one("SELECT id FROM alarms WHERE traffic_id = ? AND unconfirmed = 1", (tid,))
                if a is not None and yes:
                    todo.append(lambda: self._confirm(a["id"]))
                elif a is not None and clear:
                    todo.append(lambda: self._word_gone(a["id"], text, model))
            elif chk["state"] == "quiet":
                if yes:                                # (late, and it heard it: raised all the same)
                    raise_ = (True, proof.HEARD, ("quiet",))
            elif chk["state"] == "pending":
                v = self._decide_check(chk, cfg, text, float("inf") if text is None else 0.0)
                if v.action == proof.RAISE:
                    raise_ = (v.confirmed, v.reason, ("pending",))
                elif v.action == proof.QUIET:
                    self._quiet_check(tid, v.reason, text, model, todo)
            if raise_ is not None and text is not None:
                with self.store.tx() as db:
                    db.execute("UPDATE mayday_checks SET second = ?, second_model = ? WHERE traffic_id = ?",
                               (text, model, tid))
        if raise_ is not None:
            self._raise_check(tid, *raise_)
        for job in todo:
            job()
        return True

    def _decide_check(self, chk: dict, cfg: dict, second: str | None, waited: float) -> proof.Verdict:
        t = json.loads(chk["t"])
        tid, at = chk["traffic_id"], float(chk["at"])
        return proof.decide(str(t.get("text") or ""), cfg["keywords"],
                            proof.who_said(str(t.get("rig") or ""), str(t.get("unit") or "")),
                            button_near=self._button_near(t, at), end=float(t.get("end") or at),
                            others=self._others((tid, str(t.get("alarm_key") or tid)), t, at),
                            second=second, waited_s=waited, drill=bool(cfg["drill"]))

    def _raise_check(self, tid: str, confirmed: bool, reason: str, states: tuple) -> None:
        """A check becomes its alarm, at the time it was said. The alarm's insert marks it raised (one transaction):
        one that fails stays as it was and is tried again."""
        with self._lock:
            chk = self._check_of(tid)
            if chk is None or chk["state"] not in states or tid in self._raising:
                return
            self._raising.add(tid)
        try:
            with self.store.tx() as db:
                db.execute("UPDATE mayday_checks SET reason = ? WHERE traffic_id = ?", (reason, tid))
            self.on_traffic(dict(json.loads(chk["t"]), proven=confirmed))
            self._set_check(tid, "raised", reason)      # (none raised: too old by now, or off)
        finally:
            self._raising.discard(tid)

    def settle(self) -> None:
        """The checks whose second model is due: waited out, or asked by a process that is gone (a restart, a
        handover), decided as with no answer. The CAD of record's."""
        if not self.store.may_write():
            return
        now = self.clock()
        cfg = None
        for chk in self.store.q("SELECT * FROM mayday_checks WHERE state = 'pending' ORDER BY at"):
            tid = chk["traffic_id"]
            if tid in self._raising or (tid in self._asked and now - float(chk["created_at"]) < proof.WAIT_S):
                continue
            try:
                try:
                    cfg = cfg or self.config()
                    v = self._decide_check(chk, cfg, None, float("inf"))
                    if now - float(chk["at"]) > MAX_AGE_S:           # (a long outage: too late to alarm, never lost:
                        v = proof.Verdict(proof.QUIET, v.reason)     #  the console's line and the Intel entry)
                    if v.action != proof.RAISE:
                        todo: list = []
                        with self._lock:
                            self._quiet_check(tid, v.reason, None, "", todo)
                        for job in todo:
                            job()
                        continue
                except Exception as e:  # noqa: BLE001 - never pending for ever: it alarms
                    self.log(f"alarms: {tid}: mayday check: {type(e).__name__}")
                    v = proof.Verdict(proof.RAISE, proof.NO_ANSWER)
                self._raise_check(tid, v.confirmed, v.reason, ("pending",))
            except Exception as e:  # noqa: BLE001 - tried again
                self.log(f"alarms: {tid}: mayday alarm: {type(e).__name__}")

    @staticmethod
    def _who(t: dict) -> str:
        return proof.who_said(str(t.get("rig") or ""), str(t.get("unit") or ""))

    def possible(self, now: float) -> list[dict]:
        """The console's silent lines: a single mention from a rig's or an unknown radio that a second model cleared,
        for POSSIBLE_S, until dismissed. Never an alarm: no sound, no push, nothing on a call."""
        rows = self.store.q("SELECT c.rowid AS id, c.traffic_id, c.at, c.t, c.second, c.decided_at FROM mayday_checks c "
                            "WHERE c.state = 'quiet' AND c.dismissed = 0 AND c.decided_at >= ? AND NOT EXISTS "
                            "(SELECT 1 FROM alarms a WHERE a.traffic_id = c.traffic_id) ORDER BY c.at DESC LIMIT ?",
                            (now - POSSIBLE_S, POSSIBLE_MAX))
        out = []
        for r in rows:
            t = json.loads(r["t"])
            if self._who(t) == proof.CONSOLE:
                continue
            try:
                clip = bool(self.cad.has_clip(r["traffic_id"]))
            except Exception:  # noqa: BLE001
                clip = False
            out.append({"id": r["id"], "traffic_id": r["traffic_id"], "at": r["at"], "until": r["decided_at"] + POSSIBLE_S,
                        "who": who(t), "channel": str(t.get("source") or ""), "talkgroup": t.get("talkgroup"),
                        "text": str(t.get("text") or ""), "second": r["second"], "has_clip": clip})
        return out

    def dismiss_possible(self, pid: int, body: dict) -> dict:
        with self.store.tx() as db:
            n = db.execute("UPDATE mayday_checks SET dismissed = 1 WHERE rowid = ?", (pid,)).rowcount
        if not n:
            raise CadError("no such possible mayday", 404)
        self.on_change()
        return {"id": pid}

    def standing(self, tid: str) -> str:
        """A transmission's heard mayday: "confirmed", "unconfirmed" (not yet, not at all, or raised marked so), or ""
        (no question: no alarm words on one of our fire channels). For the intel pre-alerts, which read the same words."""
        a = self.store.one("SELECT keywords, unconfirmed, clear_by FROM alarms WHERE traffic_id = ?", (tid,))
        if a is not None:
            if a["keywords"] == "[]":
                return ""
            return "unconfirmed" if a["unconfirmed"] or a["clear_by"] == WORD_GONE else "confirmed"
        chk = self._check_of(tid)
        if chk is not None:
            return "confirmed" if chk["state"] == "raised" else "unconfirmed"
        try:                                     # (read before the alarms were: judged by the words alone)
            r = self.store.one("SELECT channel, talkgroup, system, text FROM radio_traffic WHERE id = ?", (tid,))
        except Exception:  # noqa: BLE001 - no log here
            return ""
        cfg = self.config()
        if r is None or self.channel_key({**r, "source": r["channel"]}) not in cfg["channels"]:
            return ""
        return "unconfirmed" if proof.mentions(r["text"] or "", cfg["keywords"]) == 1 else ""

    def check_stats(self) -> dict | None:
        """Health: what the second look cost over CHECK_STATS_S (s from the text to the decision)."""
        rows = self.store.q("SELECT state, reason, created_at, decided_at FROM mayday_checks WHERE created_at >= ?",
                            (self.clock() - CHECK_STATS_S,))
        if not rows:
            return None
        took = sorted(max(0.0, r["decided_at"] - r["created_at"]) for r in rows if r["decided_at"] is not None)
        return {"n": len(rows), "quiet": sum(r["state"] == "quiet" for r in rows),
                "no_answer": sum(r["reason"] == proof.NO_ANSWER for r in rows),
                "p50_s": round(took[len(took) // 2], 1) if took else None,
                "max_s": round(took[-1], 1) if took else None}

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
        self._hook(a, PushDecision(True, PUSH_AIRCRAFT))
        if push:
            self._push(a, who={"units": [(aircraft_label(ev), ev.get("type") or "")], "channel": ADSB_CHANNEL,
                               "incident": str(a.get("incident_number") or ""), "address": str(a.get("incident_address") or "")})
        self.aircraft_heard(aid, ev)              # (after the push: nothing here may stand in its way)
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

    def aircraft_again(self, ev: dict, within: float) -> int | None:
        """The same aircraft and emergency back within `within` s of its alarm's end (a gap in what is heard, or the
        squawk set again; also after a restart): that alarm is on again, never a second one (#1467). Its end is taken
        back, and an acknowledgement ADS-B's ending made (never a person's). Its id; None: there is no such alarm."""
        now = self.clock()
        with self._lock:
            cur = self.store.one("SELECT id, ack_by FROM alarms WHERE source = 'adsb' AND traffic_id LIKE ? AND "
                                 "COALESCE(ended_at, CASE WHEN ack_by LIKE 'ADS-B%' THEN ack_at END) >= ? "
                                 "ORDER BY id DESC LIMIT 1",
                                 (f"adsb:{ev.get('hex')}:{ev.get('code')}:%", now - within))
            if cur is None:
                return None
            auto = int(str(cur["ack_by"]).startswith("ADS-B"))
            with self.store.tx() as db:
                self._touch(aid=cur["id"])
                db.execute("UPDATE alarms SET ended_at = NULL, ended_why = '', updated_at = ?, "
                           "ack_by = CASE WHEN ? THEN '' ELSE ack_by END, ack_at = CASE WHEN ? THEN NULL ELSE ack_at END, "
                           "end = CASE WHEN ? THEN at ELSE end END WHERE id = ?", (now, auto, auto, auto, cur["id"]))
        self.log(f"alarms: aircraft alarm {cur['id']}: the emergency is heard again")
        self._acft[cur["id"]] = ev
        self.aircraft_heard(cur["id"], ev)
        self.on_change()
        self._aircraft_word(cur["id"])
        return cur["id"]

    def aircraft_heard(self, aid: int, ev: dict) -> None:
        """The aircraft as it is now and that it is heard, kept for a restart (aircraft_open). Nothing a console shows;
        a failed write is logged, never raised."""
        try:
            with self._lock, self.store.tx() as db:
                self.store.quiet_for_state()
                db.execute("UPDATE alarms SET acft = ?, heard_at = ? WHERE id = ?",
                           (json.dumps(ev, default=str), self.clock(), aid))
        except Exception as e:  # noqa: BLE001
            self.log(f"alarms: aircraft alarm {aid}: last heard not kept: {errkind(e)}")

    def aircraft_open(self) -> list[tuple[dict, int, float]]:
        """(aircraft, alarm, last heard) of each emergency still on. One from before this was kept is left alone."""
        rows = self.store.q("SELECT id, acft, heard_at FROM alarms WHERE source = 'adsb' AND ended_at IS NULL AND "
                            "heard_at IS NOT NULL AND ack_by NOT LIKE 'ADS-B%'")
        return [(json.loads(r["acft"]), r["id"], r["heard_at"]) for r in rows]

    def aircraft_cleared(self, ev: dict, aid: int, why: str, push: bool = True, quiet: bool = False) -> dict | None:
        """The aircraft's emergency ended (its squawk changed back, or it landed), or only isn't heard or left the area:
        an alarm nobody acknowledged is acknowledged as "ADS-B: <why>", and ntfy is told (_aircraft_word). ended_at
        says when, whoever acknowledged it: what the app's API and its push go by (#1467). quiet: an ending found at a
        start, of one not heard since: when it was last heard, and no sound."""
        now = self.clock()
        with self._lock:
            cur = self.store.one("SELECT * FROM alarms WHERE id = ? AND source = 'adsb'", (aid,))
            if cur is None:
                return None
            if cur["ended_at"] is None:
                more = ""
                if why == NOT_HEARD:
                    more = _last_heard(ev)
                elif why.startswith(LEFT):
                    more = "".join(f" · {x}" for x in (ev.get("where"), f"{aircraft_alt(ev)} at {_hms(now)[:5]}") if x)
                with self.store.tx() as db:
                    self._touch(aid=aid)
                    at = (cur["heard_at"] or now) if quiet else now
                    lost = why == NOT_HEARD or why.startswith(LEFT)
                    db.execute("UPDATE alarms SET ended_at = ?, ended_why = ?, updated_at = ?, lost_first_at = "
                               "COALESCE(lost_first_at, ?), ntfy_hush = ? WHERE id = ?",
                               (at, f"ADS-B: {why}{more}"[:OPERATOR_MAX], now,
                                at if lost and not quiet else None, int(quiet), aid))       # (quiet uses up no sound)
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
        self._acft[aid] = ev
        self.on_change()
        if push:
            self._aircraft_word(aid)
        return a

    def aircraft_due(self) -> None:
        """What ntfy was not told yet because it had just been told something: looked at again when its time is up."""
        for r in self.store.q("SELECT id FROM alarms WHERE ntfy_due IS NOT NULL AND ntfy_due <= ?", (self.clock(),)):
            self._aircraft_word(r["id"])

    def _aircraft_word(self, aid: int) -> None:
        """ntfy's word on an aircraft emergency after its first push, made to match what is true now. A real end is
        said at once. "No longer heard", "Left the area" and "Heard again" are, together, one message in
        AIRCRAFT_WORD_S at most (an aircraft at the edge of reception comes and goes every minute or two): what is held
        back is looked at again when that is over, and said if it then differs from the last word."""
        with self._lock:
            r = self.store.one("SELECT ended_at, ended_why, ntfy_word, ntfy_word_at, ntfy_lost, ntfy_hush FROM alarms WHERE id = ?", (aid,))
            if r is None:
                return
            now, state = self.clock(), _aircraft_state(r["ended_at"], r["ended_why"])
            word, last = state, r["ntfy_word_at"]
            due = None
            if state != r["ntfy_word"] and "ended" not in (state, r["ntfy_word"]) and last is not None and 0 <= now - last < AIRCRAFT_WORD_S:
                word, due = r["ntfy_word"], last + AIRCRAFT_WORD_S
            say = word != r["ntfy_word"]
            if say and state != "ended":
                last = now
            first = say and state in ("lost", "left") and not (r["ntfy_lost"] or r["ntfy_hush"])   # (its one loss with sound)
            with self.store.tx() as db:
                self.store.quiet_for_state()                       # (ntfy's own bookkeeping: on no screen)
                db.execute("UPDATE alarms SET ntfy_word = ?, ntfy_word_at = ?, ntfy_due = ?, ntfy_lost = ? WHERE id = ?",
                           (word, last, due, int(bool(r["ntfy_lost"]) or first), aid))
        if not say:
            return
        a = self.get(aid)
        why = a["ended_why"].removeprefix("ADS-B: ").partition(" · ")[0]
        ev = self._acft.get(aid)
        try:
            if ev is not None and self.aircraft_say is not None and self.aircraft_say(ev, not state, why, first):
                return
        except Exception as e:  # noqa: BLE001 - the alarm pushes it instead
            self.log(f"alarms: aircraft alarm {aid}: intel push: {errkind(e)}")
        who = {"units": [(a["unit"], (ev or {}).get("type") or "")], "channel": ADSB_CHANNEL}
        self._push(a, ended=why, again=not state, who=who, first=first)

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
        if a["emergency"]:                      # a button just after the county closed the call: still which call it was
            for rig in [x.strip() for x in (a["rig"] or "").split(",") if x.strip()]:
                iid = self._just_closed(rig, at)
                if iid is not None:
                    return iid
        if not a["rig"] and a["channel"] in set(self.cad.comms.tactical):
            rows = Comms.active_calls(st, at, open_only=True)
            if len(rows) == 1:                  # FG1 with one call on it: the alarm is that call's (a mayday can't
                return rows[0]["id"]            # wait for an ID; the transmission itself isn't put on it, #163)
        return None

    JUST_CLOSED_S = 600.0

    def _just_closed(self, rig: str, at: float) -> int | None:
        """The unit's latest call, when the county closed it (automode "close") within JUST_CLOSED_S before at and
        the unit was on it until within JUST_CLOSED_S of the close (a rig only assumed there never was)."""
        if not self.store.one("SELECT 1 AS x FROM sqlite_master WHERE name = 'auto_steps'"):
            return None
        r = self.store.one("SELECT s.incident_id AS id, s.cleared_at AS off FROM assignments s JOIN units u ON "
                           f"u.id = s.unit_id WHERE u.name = ? AND NOT {assumed('s')} ORDER BY s.assigned_at DESC, s.id DESC "
                           "LIMIT 1", (rig,))
        if r is None or r["off"] is None:
            return None
        r = self.store.one("SELECT i.id FROM incidents i JOIN auto_steps c ON c.incident_id = i.id AND c.kind = 'close' "
                           "AND c.source = 'county' AND c.undone_at IS NULL WHERE i.id = ? AND i.status = 'closed' AND "
                           "i.closed_at >= ? AND i.closed_at - ? <= ?", (r["id"], at - self.JUST_CLOSED_S, r["off"], self.JUST_CLOSED_S))
        return r["id"] if r else None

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
        if a["level"] == "alarm" and a["pushed"] != 0:       # (only for an alarm whose alert went out; None: older)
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

    # -- whether it is pushed ---------------------------------------------------------------------------------

    def push_decision(self, alarm) -> PushDecision:
        """Should this alarm's alert go to phones, as the facts are NOW? alarm: an id or a row (read again by its id).
        A pure read: no writes, no sends, nothing remembered; ask as often as wanted. It answers for every kind
        (button, heard mayday, both, aircraft, notice, drill) and says nothing of whether it was sent, is cleared or is
        too old: those are the sender's.

        Push: PUSH_AIRCRAFT, PUSH_HEARD, PUSH_NAMES_US, PUSH_OPEN_EMERGENCY, PUSH_DRILL, PUSH_OUR_UNIT, PUSH_ON_OUR_CALL, PUSH_OUR_FIREGROUND,
        PUSH_CALL_ON_CHANNEL, PUSH_NAMED, PUSH_OUTSIDE_SCENE,
        PUSH_UNSURE (any error or missing data).
        No push: NOPUSH_NOT_OURS, NOPUSH_OTHER_DEPT, NOPUSH_NO_CALL, NOPUSH_MAYDAY, NOPUSH_LATE_WORDS.
        Words and the button on one alarm: pushed if either says so. A notice is pushed only for a positive PUSH_*
        reason (it then becomes an alarm): when that can't be told it stays a notice, never pushed, as before."""
        notice = False
        try:
            a = self.get(int(alarm["id"] if isinstance(alarm, dict) else alarm))
            notice = a["level"] == "notice"
            if a["source"] == "adsb":
                return PushDecision(True, PUSH_AIRCRAFT)
            if a["keywords"]:
                if notice:
                    return PushDecision(False, NOPUSH_LATE_WORDS)
                if a["drill"]:
                    return PushDecision(True, PUSH_DRILL)
                heard = self._heard_decision(a)
                if heard.push or not a["emergency"]:
                    return heard
                button = self._button_decision(a, False)
                return button if button.push else heard
            if a["drill"] and not notice:
                return PushDecision(True, PUSH_DRILL)
            if not a["emergency"]:
                raise ValueError("neither the button nor words")
            return self._button_decision(a, notice)
        except Exception as e:  # noqa: BLE001 - when in doubt, push
            why = (str(alarm["id"] if isinstance(alarm, dict) else alarm), type(e).__name__)
            if why not in self._unsure:                 # (the app's push asks at every look: said once)
                self._unsure.add(why)
                self.log(f"alarms: push decision: {why[1]}: {'a notice stays one' if notice else 'pushing'}")
            return PushDecision(False, NOPUSH_NOT_OURS) if notice else PushDecision(True, PUSH_UNSURE)

    def _identity(self, a: dict) -> tuple[list[str], bool, bool, bool]:
        """(the units behind an alarm's radio, as logged and as the radios list has them now; one of them is the
        department's; a radio of it that nothing names; a radio of it a person named with no unit)."""
        radios = self.cad.radios
        if not getattr(radios, "pcfd", None):
            raise LookupError("no unit list")

        def split(s):
            return [x.strip() for x in str(s or "").split(",") if x.strip()]
        named = split(a["rig"])
        ids = split(a["radio_id"])
        unresolved, labelled = 0, False
        for rid in ids:
            system = fm_system(rid) if a["talkgroup"] is None else "p25"
            hit = radios.resolve(system, rid)
            if hit:
                named.append(hit["unit"])
            else:
                unresolved += 1
                row = radios.get(system, rid.upper() if system == "mdc" else rid)
                labelled = labelled or bool(row and row["edited"] and row["label"] and not row["unit"])
        for alias in split(a["unit"]):
            hit = radios.unit_for_alias(alias.removesuffix(" EMERGENCY"))
            if hit:
                named.append(hit[0])
        units, ours = [], False
        for u in dict.fromkeys(named):
            r = self.store.one("SELECT board, department, mutual_aid FROM units WHERE name = ?", (u,))
            # the department's own: its apparatus and chiefs, and its other codes on the main board (ROAD239, ...)
            mine = self._ours(u) or bool(r and r["board"] == "main" and not r["department"] and not r["mutual_aid"])
            if mine or (r and r["board"]):
                units.append(u)
                ours = ours or mine
        unknown = not units or (len(ids) > 1 and unresolved > 0)
        if not ours and self._ours_by_alias(a):
            ours = True
        return units, ours, unknown, labelled and unknown

    def _button_decision(self, a: dict, notice: bool) -> PushDecision:
        units, ours, unknown, labelled = self._identity(a)
        if ours:
            return PushDecision(True, PUSH_OUR_UNIT)
        now, at = self.clock(), float(a["at"])
        calls = self._open_calls(at)
        iid = self._on_call(a, units, calls, at, now)
        if iid is None:
            iid = self._on_call_by_alias(a, units, calls, at)
        if iid is not None:
            return PushDecision(True, PUSH_ON_OUR_CALL, iid)
        other = self._other_department(a, labelled)
        if not unknown:
            return PushDecision(False, NOPUSH_OTHER_DEPT if other else NOPUSH_NOT_OURS)
        if not notice and (labelled or self._names_us(a, words=False)):
            return PushDecision(True, PUSH_NAMED)
        if other:
            return PushDecision(False, NOPUSH_OTHER_DEPT)
        fire = a["channel"] in self.config()["channels"]
        tg = a["talkgroup"]
        if tg is None:
            if not a["channel"]:
                raise LookupError("no channel")
            if a["channel"] not in {*self.cad.s.paging, *self.cad.s.airband} and (fire or not notice):
                return PushDecision(True, PUSH_OUR_FIREGROUND)        # our own receiver's fireground: nobody else's
            key = a["channel"]
        else:
            key = f"tg:{int(tg)}"
        working: set[int] = set()                  # the calls whose operating channel is known
        marks = ",".join("?" * len(calls))
        if calls:
            for r in self.store.q(f"SELECT incident_id, talkgroup FROM incident_channels WHERE removed_at IS NULL AND "
                                  f"incident_id IN ({marks})", tuple(calls)):
                if r["talkgroup"] == tg:
                    return PushDecision(True, PUSH_CALL_ON_CHANNEL)
                working.add(r["incident_id"])
            if tg is not None and self.store.one(          # one of its units, or a person, put that channel on it
                    f"SELECT 1 AS x FROM radio_links l JOIN radio_traffic t ON t.id = l.traffic_id WHERE l.incident_id IN "
                    f"({marks}) AND l.why IN ('unit', 'manual') AND t.talkgroup = ? AND t.system IN ('', ?) LIMIT 1",
                    (*calls, tg, _county())):
                return PushDecision(True, PUSH_CALL_ON_CHANNEL)
        # which channel a call uses isn't known: on a fire channel (ours, paging, the county's fire talkgroups; never
        # police or another service's), any open call (not a notice). Dispatch and airport talkgroups carry every call.
        channels = self.config()["channels"]
        if a["channel"] in channels or key in channels or a["channel"] in self.cad.s.paging \
                or (tg is not None and tg in self.cad.opchan.names()):
            always = tg in {*self.cad.s.incident_talkgroups, *self.cad.s.airport_talkgroups}
            if any(not c["notice"] and (always or i not in working) and self._live(i, at) for i, c in calls.items()):
                return PushDecision(True, PUSH_CALL_ON_CHANNEL)
        return PushDecision(False, NOPUSH_NO_CALL)

    # -- whose the alias says it is ---------------------------------------------------------------------------

    def _aliases(self, a: dict) -> list[str]:
        """Each radio ID's talker alias, as sent with this transmission or else as the radios list has it; '' for one
        that names nobody (real_alias). P25 only: an analog radio's names are the department's own settings."""
        if a["talkgroup"] is None:
            return []
        ids = [x.strip() for x in str(a["radio_id"] or "").split(",") if x.strip()]
        said = [x.strip().removesuffix(" EMERGENCY") for x in str(a["unit"] or "").split(",") if x.strip()]
        out = []
        for k, rid in enumerate(ids):
            alias = said[k] if len(said) == len(ids) else ""
            if not alias or alias.upper() == rid.upper():
                alias = (self.cad.radios.get("p25", rid) or {}).get("alias") or ""
            out.append(alias if real_alias(alias, rid) else "")
        return out

    def _said_aliases(self, a: dict) -> list[str]:
        """Every alias there is for the alarm's radios: the transmission's and the radios list's."""
        said = [x.strip().removesuffix(" EMERGENCY") for x in str(a["unit"] or "").split(",") if x.strip()]
        return list(dict.fromkeys([*said, *(x for x in self._aliases(a) if x)]))

    def _forms(self, code: str, board: dict) -> set[str]:
        """A unit code as compared: as written, abbreviated ("Engine 9901": E9901) and as the board unit it is."""
        out = {_key(code), _key(_abbrev(str(code)))}
        u = board.get(_key(code)) or board.get(_key(_abbrev(str(code))))
        if u:
            out |= {_key(u["name"]), _key(u["spoken"]), _key(_abbrev(u["spoken"] or ""))}
        return out - {""}

    def _alias_forms(self, a: dict, board: dict) -> set[str]:
        return {f for alias in self._said_aliases(a) for c in alias_codes(alias) for f in self._forms(c, board)}

    def _ours_by_alias(self, a: dict) -> bool:
        """The alias holds a code of the department's own, written another way ("E64P1", "Engine 64 Mobile")."""
        said = self._said_aliases(a)
        if not said:
            return False
        board = self.cad.outside._board()
        own = self._own_units()
        if self._alias_forms(a, board) & {f for code in own for f in self._forms(code, board)}:
            return True
        return any(rx.search(x) for code in own for rx in [self._own_rx(code, board)] for x in said)

    def _own_units(self) -> set[str]:
        """The department's own: its apparatus and chiefs, and its other codes on the main board (_identity)."""
        return {*self.cad.radios.pcfd, *(r["name"] for r in self.store.q(
            "SELECT name FROM units WHERE board = 'main' AND department = '' AND mutual_aid = 0"))}

    def _own_rx(self, code: str, board: dict):
        """Our unit's code anywhere in an alias, whatever is stuck to it: "E64FF1", "ENG64", "C2391", "2391A"."""
        u = board.get(_key(code)) or {}
        names = [code, u.get("spoken") or ""]
        alts = []
        for n in names:
            m = re.fullmatch(r"\s*([A-Za-z][A-Za-z ]*?)[\s\-]*(\d+)\s*", n)
            if m:
                word, num = m[1], m[2]
                for w in {word, word[:3], word[:4]} if " " not in word else {word}:
                    alts.append(r"(?<![A-Za-z0-9])" + w.replace(" ", r"[\s\-_.]*") + r"[\s\-_.]*" + num + r"(?!\d)")
            elif n.strip().isdigit():
                alts.append(r"(?<!\d)" + n.strip() + r"(?!\d)")
        return re.compile("|".join(alts) or r"(?!)", re.I)

    def _names_a_unit(self, alias: str) -> bool:
        """The alias holds a unit's designation or names a department as one. A person's ("J SMITH", "LT JONES", a
        surname that is a town) is not evidence of whose radio it is: it may well be ours."""
        outside = self.cad.outside
        board = outside._board()
        runs = alias_codes(alias)
        whole = " ".join(str(alias or "").split())       # a board code with no number ("PCPD"): only as the whole alias
        if any(spoken(r) or spoken(r.upper()) or outside.county_dept(r)
               or (_key(r) in board and (r == whole or any(c.isdigit() for c in r))) for r in runs):
            return True
        units, numbers = outside.county()
        names = {*units.values(), *numbers.values(), *self.store.lists.joint_response}
        return any(says_department(alias, d, as_department=True) for d in names)

    def _other_department(self, a: dict, labelled: bool) -> str:
        """The aliases when the radio is identified as another department's: every ID on the transmission has one that
        names a unit or a department, and none of them, nor a label or range a person gave, may be ours. '' otherwise."""
        aliases = self._aliases(a)
        if labelled or not aliases or not all(x and self._names_a_unit(x) for x in aliases):
            return ""
        self.cad.feed._refresh()
        ids = [x.strip() for x in str(a["radio_id"] or "").split(",") if x.strip()]
        ranges = [(self.cad.radios.range_of("p25", rid) or {}).get("label") or "" for rid in ids]
        if any(x and (BARE_PC.search(x) or HOME_ALIAS.search(x) or self.cad.feed.matcher.match(talker=x))
               for x in [*self._said_aliases(a), *ranges]):
            return ""
        return ", ".join(dict.fromkeys(aliases))

    # -- who is on a call of ours besides us ------------------------------------------------------------------

    def _feed_codes(self, iid: int) -> list[str]:
        """Every unit code the call's county-feed reports list, ours or not."""
        out: list[str] = []
        for r in self.store.q("SELECT data FROM source_reports WHERE incident_id = ? AND source != ? AND merged_into = ''",
                              (iid, PAGING)):
            d = json.loads(r["data"] or "{}")
            groups = (d.get("extra") or {}).get("group_units")
            out += d.get("units") or []
            if isinstance(groups, dict):
                out += [c for cs in groups.values() if isinstance(cs, list) for c in cs]
        return [c for c in out if isinstance(c, str)]

    def _outside_on(self, iid: int, at: float, ctx: dict) -> tuple[bool, set[str]]:
        """(another department is working on the call, which departments as compared): its outside units not taken off
        or cleared before `at`, the ones a live feed run lists, mutual-aid units put on it and departments asked for."""
        outside = self.cad.outside
        working, depts = False, []
        for r in self.store.q("SELECT o.department, o.shown_dept FROM outside_assignments a JOIN outside_units o ON "
                              "o.id = a.outside_id WHERE a.incident_id = ? AND a.removed_at IS NULL AND "
                              "(a.cleared_at IS NULL OR a.cleared_at >= ?)", (iid, at)):
            working = True
            depts += [r["department"], r["shown_dept"]]
        for x in outside.listed(iid, ctx)[0].values():
            if x["live"]:
                working = True
                depts.append(x["department"])
        ours = outside._ours()
        for r in self.store.q("SELECT u.name, u.department FROM assignments s JOIN units u ON u.id = s.unit_id WHERE "
                              f"s.incident_id = ? AND (s.cleared_at IS NULL OR s.cleared_at >= ?) AND NOT {assumed('s')}", (iid, at)):
            m = re.fullmatch(r"DPT(\d{3,4})|(\d{3,4})_\w+", r["name"])
            if m:                                         # a department asked for as a whole
                dept = r["department"] or outside.county()[1].get(m.group(1) or m.group(2), "")
            elif self.store.lists.response(r["name"]) == "mutual_aid":
                dept = self.store.lists.department_of(r["name"]) or outside.county_dept(r["name"])
            else:
                continue
            if dept_key(dept) not in ours:
                working = True
            depts.append(dept)
        depts += [r["department"] for r in self.store.q(              # joint towns too: theirs, not ours, on the call
            "SELECT u.department FROM assignments s JOIN units u ON u.id = s.unit_id WHERE s.incident_id = ? AND "
            f"(s.cleared_at IS NULL OR s.cleared_at >= ?) AND NOT {assumed('s')}", (iid, at))]
        return working, {d for d in depts if d and dept_key(d) not in self._home() | {""}}

    def _home(self) -> set[str]:
        return {dept_key(HOME_DEPARTMENT)}

    def _on_call_by_alias(self, a: dict, units: list[str], calls: dict, at: float) -> int | None:
        """The open call that the alias's unit code is on (the county feed's list, outside and mutual-aid units), or
        that the alias's department is on (another of its apparatus or chiefs, or its name)."""
        if not calls or not (units or self._said_aliases(a)):
            return None
        outside = self.cad.outside
        board = outside._board()
        mine = self._alias_forms(a, board) | {f for u in units for f in self._forms(u, board)}
        said = self._said_aliases(a)
        theirs = {dept_key(outside.county_dept(c)) for x in said for c in alias_codes(x)}
        theirs -= self._home() | {""}
        ctx = outside.context()
        for iid in calls:
            codes = self._feed_codes(iid)
            for r in self.store.q("SELECT o.code, o.unit, o.name FROM outside_assignments a JOIN outside_units o ON "
                                  "o.id = a.outside_id WHERE a.incident_id = ? AND a.removed_at IS NULL", (iid,)):
                codes += [r["code"], r["unit"], r["name"]]
            codes += [r["name"] for r in self.store.q(
                "SELECT u.name FROM assignments s JOIN units u ON u.id = s.unit_id WHERE s.incident_id = ? AND "
                f"(s.cleared_at IS NULL OR s.cleared_at >= ?) AND NOT {assumed('s')}", (iid, at))]
            if mine & {f for c in codes if c for f in self._forms(c, board)}:
                return iid
            if said:
                depts = self._outside_on(iid, at, ctx)[1]
                if theirs & {dept_key(d) for d in depts} or any(says_department(x, d) for x in said for d in depts):
                    return iid
        return None

    def _outside_scene(self, calls: dict, at: float) -> int | None:
        """A live call of ours (never a notice) that other departments are working on, or that is itself mutual aid."""
        ctx = None
        for iid, c in calls.items():
            if c["notice"] or not self._live(iid, at):
                continue
            i = self.store.incident(iid)
            if mutual_aid(" ".join(str(i[k] or "") for k in ("subtype", "type_note", "remarks", "address")), i["type"]):
                return iid
            ctx = ctx or self.cad.outside.context()
            if self._outside_on(iid, at, ctx)[0]:
                return iid
        return None

    def _live(self, iid: int, at: float) -> bool:
        """Not plainly stale: the call was made or accepted, or had a timeline line, a unit status change, a unit's
        time or a transmission linked to it, within STALE_CALL_S before `at` (or since); with a unit of ours still
        assigned and not cleared, within STALE_ASSIGNED_S. An error: live."""
        try:
            last = self.store.one(
                "SELECT MAX(t) AS t FROM ("
                "SELECT MAX(created_at, COALESCE(accepted_at, 0)) AS t FROM incidents WHERE id = ? "
                "UNION ALL SELECT MAX(at) FROM events WHERE incident_id = ? "
                "UNION ALL SELECT MAX(at) FROM unit_history WHERE incident_id = ? "
                "UNION ALL SELECT MAX(MAX(COALESCE(assigned_at, 0), COALESCE(dispatched_at, 0), COALESCE(enroute_at, 0), "
                "COALESCE(onscene_at, 0), COALESCE(cleared_at, 0))) FROM assignments WHERE incident_id = ? "
                "UNION ALL SELECT MAX(MAX(COALESCE(assigned_at, 0), COALESCE(dispatched_at, 0), COALESCE(enroute_at, 0), "
                "COALESCE(onscene_at, 0), COALESCE(command_at, 0), COALESCE(cleared_at, 0))) FROM outside_assignments "
                "WHERE incident_id = ? "
                "UNION ALL SELECT MAX(r.start) FROM radio_links l JOIN radio_traffic r ON r.id = l.traffic_id "
                "WHERE l.incident_id = ?)", (iid,) * 6)["t"]
            if last is None or float(last) >= at - STALE_CALL_S:
                return True
            if float(last) < at - STALE_ASSIGNED_S:
                return False
            own = self._own_units()                    # a long, quiet job we are still on
            return any(r["name"] in own for r in self.store.q(
                "SELECT u.name FROM assignments s JOIN units u ON u.id = s.unit_id WHERE s.incident_id = ? AND "
                f"s.assigned_at IS NOT NULL AND s.cleared_at IS NULL AND NOT {assumed('s')}", (iid,)))
        except Exception as e:  # noqa: BLE001 - when in doubt, the call is live
            self.log(f"alarms: call age: {type(e).__name__}")
            return True

    def _open_calls(self, at: float) -> dict:
        """The calls not closed or dismissed (or closed only since `at`), newest first."""
        rows = self.store.q(
            "SELECT id, type, subtype, emergency, created_at FROM incidents WHERE status != 'dismissed' AND "
            "(status != 'closed' OR closed_at >= ?) ORDER BY created_at DESC", (at,))
        self.store._mark_notices(rows)                 # (a notice is no call: never counts as one of ours open)
        return {r["id"]: r for r in rows}

    def _heard_decision(self, a: dict) -> PushDecision:
        """A heard alarm. Our own analog channels: always (and anything that can't be classed as shared). A county
        talkgroup or paging: only when it is ours (the module's notes)."""
        tg = a["talkgroup"]
        shared = tg is not None or a["channel"] in {*self.cad.s.paging, *self.cad.s.airband}
        if not shared or self.config()["shared_mayday_ours_only"] is False:
            return PushDecision(True, PUSH_HEARD)
        units, ours, _unknown, labelled = self._identity(a)
        if ours:
            return PushDecision(True, PUSH_OUR_UNIT)
        now, at = self.clock(), float(a["at"])
        calls = self._open_calls(at)
        iid = self._on_call(a, units, calls, at, now)
        if iid is None:
            iid = self._on_call_by_alias(a, units, calls, at)
        if iid is not None:
            return PushDecision(True, PUSH_ON_OUR_CALL, iid)
        if a["named"] or self._names_us(a):
            return PushDecision(True, PUSH_NAMES_US)
        if labelled:
            return PushDecision(True, PUSH_NAMED)
        if self._other_department(a, labelled):
            iid = self._outside_scene(calls, at)
            if iid is not None:                       # on our scene, maybe, and not listed
                return PushDecision(True, PUSH_OUTSIDE_SCENE, iid)
            return PushDecision(False, NOPUSH_OTHER_DEPT)
        emergencies = [i for i, c in calls.items() if not c["notice"] and self._live(i, at)]    # any call of ours
        if emergencies:
            # paging, dispatch and airport talkgroups carry every call; else a call known to work elsewhere isn't this
            if tg is None or tg in {*self.cad.s.incident_talkgroups, *self.cad.s.airport_talkgroups}:
                return PushDecision(True, PUSH_OPEN_EMERGENCY)
            working: dict[int, set] = {}
            for r in self.store.q(f"SELECT incident_id, talkgroup FROM incident_channels WHERE removed_at IS NULL AND "
                                  f"incident_id IN ({','.join('?' * len(emergencies))})", emergencies):
                working.setdefault(r["incident_id"], set()).add(r["talkgroup"])
            if any(i not in working or tg in working[i] for i in emergencies):
                return PushDecision(True, PUSH_OPEN_EMERGENCY)
        return PushDecision(False, NOPUSH_MAYDAY)

    def _names_us(self, a: dict, words: bool = True) -> bool:
        """The talker's alias ("PC-FD 12") or, with words, any transcript of it names our units, department or towns
        (the dispatch feed's matcher; Rye Brook's too)."""
        self.cad.feed._refresh()
        matcher = self.cad.feed.matcher
        alias = str(a["unit"] or "").replace(" EMERGENCY", "")
        if matcher.match(talker=alias) or BARE_PC.search(alias) or any(HOME_ALIAS.search(x.strip())
                                                                       for x in alias.split(",")):
            return True
        if not words:
            return False
        texts = [a["text"]]
        for r in self.store.q("SELECT text, alt_text, corr_text FROM radio_traffic WHERE id = ?", (a["traffic_id"],)):
            texts += r.values()                       # the other model's words, an earlier or corrected transcript
        return any(BARE_PC.search(x) or any(matcher.match(f) or matcher.units_named(f) for f in number_forms(x))
                   for x in texts if x)

    def _on_call(self, a: dict, units: list[str], calls: dict, at: float, now: float) -> int | None:
        """The open call the alarm's unit or radio is on: the alarm's own link, an assignment (or its feed's unit list)
        covering the button or since, or a transmission of theirs linked to it. None: none."""
        if a["incident_id"] in calls:
            return a["incident_id"]
        r = self.store.one("SELECT incident_id FROM radio_links WHERE traffic_id = ? AND incident_id IN "
                           f"({','.join('?' * len(calls)) or 'NULL'}) LIMIT 1", (a["traffic_id"], *calls))
        if r:
            return r["incident_id"]
        if not calls:
            return None
        marks, um = ",".join("?" * len(calls)), ",".join("?" * len(units))
        if units:
            r = self.store.one(
                f"SELECT s.incident_id FROM assignments s JOIN units u ON u.id = s.unit_id WHERE u.name IN ({um}) AND "
                f"s.incident_id IN ({marks}) AND s.assigned_at IS NOT NULL AND (s.cleared_at IS NULL OR s.cleared_at >= ?) "
                f"AND NOT {assumed('s')} "
                "LIMIT 1", (*units, *calls, at))
            if r:
                return r["incident_id"]
            ctx = self.cad.radiolog.context(at, now)        # (the feeds' unit lists too)
            for iid in calls:
                if set(units) & self.cad.radiolog._units_on(ctx, iid, now):
                    return iid
            iid = self._requested(units, calls, ctx, now)
            if iid is not None:
                return iid
            r = self.store.one(f"SELECT incident_id FROM radio_links WHERE why = 'unit' AND unit IN ({um}) AND "
                               f"incident_id IN ({marks}) LIMIT 1", (*units, *calls))
            if r:
                return r["incident_id"]
        fm = a["talkgroup"] is None
        for rid in [x.strip() for x in str(a["radio_id"] or "").split(",") if x.strip()]:
            r = self.store.one(
                f"SELECT l.incident_id FROM radio_links l JOIN radio_traffic t ON t.id = l.traffic_id WHERE l.incident_id "
                f"IN ({marks}) AND (', ' || t.radio_id || ', ') LIKE ? AND "
                + ("t.talkgroup IS NULL" if fm else "t.talkgroup IS NOT NULL AND t.system IN ('', ?)") + " LIMIT 1",
                (*calls, f"%, {rid}, %", *([] if fm else [_county()])))
            if r:
                return r["incident_id"]
        return None

    def _requested(self, units: list[str], calls: dict, ctx: dict, now: float) -> int | None:
        """The open call that asked for the department of one of these units as a whole: its request code ("242_FAST",
        "266_Eng") or its placeholder ("DPT242") is on it. Whose "242" is: the department of unit DPT242 or 2421..."""
        theirs = {r["department"] for u in units
                  for r in self.store.q("SELECT department FROM units WHERE name = ?", (u,)) if r["department"]}
        if not theirs:
            return None
        for iid in calls:
            codes = {r["name"] for r in ctx["assigns"].get(iid, [])
                     if r["cleared_at"] is None} | self.cad.radiolog._units_on(ctx, iid, now)
            for code in codes:
                m = re.fullmatch(r"DPT(\d{3,4})[A-Z]*|(\d{3,4})_\w+", code)
                if not m:
                    continue
                n = m.group(1) or m.group(2)
                if any(r["department"] in theirs for r in self.store.q(
                        "SELECT department FROM units WHERE name = ? OR name GLOB ?", (f"DPT{n}", f"{n}[0-9]"))):
                    return iid
        return None

    def _hook(self, a: dict, d: PushDecision) -> None:
        if a["id"] in self._hooked:
            return
        self._hooked.add(a["id"])
        try:
            self.on_push(a, d)
        except Exception as e:  # noqa: BLE001 - another sender never stands in the way of this one
            self.log(f"alarms: {a['id']}: on_push: {errkind(e)}")

    def _announce(self, aid: int) -> bool:
        """The one place a transmission's alarm is pushed, at once or late: not yet pushed (pushed = 0), young enough,
        and push_decision says so. Recorded before it is sent, so it goes once, through a restart too. True when the
        alarm's row changed. Never raises."""
        try:
            a = self.get(aid)
            now = self.clock()
            if a["pushed"] != 0 or a["source"] == "adsb" or aid in self._unrecorded \
                    or now > first_alert_until(a) \
                    or a["clear_by"] == WORD_GONE \
                    or (a["clear_at"] and not a["keywords"]):        # a button resolved: never. Words: still told
                return False
            d = self.push_decision(aid)                              # (outside our lock: it only reads)
            late = now - float(a["created_at"]) > 2 * RECHECK_S or bool(a["push_note"])
            units = ""
            if d.push and not a["rig"]:
                try:
                    units = ", ".join(self._identity(a)[0])          # named since it was raised: the push says who
                except Exception:  # noqa: BLE001 - the push names the radio
                    pass
            with self._lock:
                a = self.get(aid)
                if a["pushed"] != 0 or aid in self._unrecorded or a["clear_by"] == WORD_GONE \
                        or (a["clear_at"] and not a["keywords"]):
                    return False
                if not d.push:
                    note = d.reason if a["level"] == "alarm" else ""
                    if note == a["push_note"]:
                        return False
                    with self.store.tx() as db:
                        self._touch(aid=aid)
                        db.execute("UPDATE alarms SET push_note = ? WHERE id = ?", (note, aid))
                    self.log(f"alarms: {aid}: no push: {PUSH_WHY.get(note, note)}")
                    return True
                try:
                    with self.store.tx() as db:
                        self._touch(aid=aid)
                        db.execute("UPDATE alarms SET pushed = 1, push_note = ?, level = 'alarm', updated_at = ?, "
                                   "rig = CASE WHEN rig = '' THEN ? ELSE rig END WHERE id = ?", (d.reason, now, units, aid))
                        if d.incident_id and not a["incident_id"]:
                            db.execute("UPDATE alarms SET incident_id = ? WHERE id = ?", (d.incident_id, aid))
                            self.store._event(db, d.incident_id, "alarm", line(a), at=now)
                            if a["ack_at"]:
                                self.store._event(db, d.incident_id, "alarm", self._ack_line(a), a["ack_by"], at=now)
                except Exception as e:  # noqa: BLE001 - not recorded: pushed all the same, once in this run
                    self._unrecorded.add(aid)
                    self.log(f"alarms: {aid}: push not recorded: {type(e).__name__}")
                a = self.get(aid)
            if late:
                self.log(f"alarms: {aid}: pushed late: {PUSH_WHY.get(d.reason, d.reason)}")
            note = ""
            if late:
                waited = max(0, now - float(a["at"]))
                waited = f"{round(waited)} s" if waited < 90 else f"{round(waited / 60)} min"
                note = f"sent {waited} after: {PUSH_WHY.get(d.reason, d.reason)}"
                if a["ack_at"]:
                    note += f" · acknowledged by {a['ack_by']} at {_hms(a['ack_at'])}"
                if a["clear_at"]:
                    note += f" · all clear from {a['clear_by']} at {_hms(a['clear_at'])}"
            self._hook(a, d)
            try:
                sent = self._push(a, note=note)
            except Exception as e:  # noqa: BLE001 - tried again, never left marked as pushed
                self.log(f"alarms: {aid}: push: {errkind(e)}")
                sent = False
            if not sent and aid not in self._unrecorded:
                with self.store.tx() as db:           # not queued: tried again (recheck)
                    db.execute("UPDATE alarms SET pushed = 0 WHERE id = ?", (aid,))
            return True
        except Exception as e:  # noqa: BLE001 - the alarm stands; recheck tries again
            self.log(f"alarms: {aid}: push: {type(e).__name__}")
            return False

    def recheck(self) -> None:
        """The alarms not pushed, looked at again: a radio named, a unit assigned, a channel put on a call since."""
        if not self.store.may_write():
            return
        rows = self.store.q("SELECT id FROM alarms WHERE pushed = 0 AND source != 'adsb' AND COALESCE(repeat_at, end, at) >= ? "
                            "AND (clear_at IS NULL OR keywords != '[]') ORDER BY id",
                            (self.clock() - MAX_AGE_S * LATE_FILL_SLACK,))
        if sum([self._announce(r["id"]) for r in rows]):
            self.on_change()

    def watch(self, stop: threading.Event, active: Callable[[], bool] = lambda: True) -> None:
        """settle every SETTLE_S and recheck every RECHECK_S until stop (the app's "alarm-recheck" thread; active: the
        CAD of record)."""
        step = min(SETTLE_S, RECHECK_S)
        n, every = 0, max(1, round(RECHECK_S / step))
        while not stop.wait(step):
            n += 1
            try:
                if active():
                    self.settle()
                    if not n % every:
                        self.recheck()
            except Exception as e:  # noqa: BLE001 - tried again
                self.log(f"alarms: recheck: {type(e).__name__}")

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
        alarm, heard or button, nobody has cleared, from the last STILL_OPEN_S, but never a button whose alert wasn't
        pushed (push_decision: not ours); a drill only beside a drill. The one from the same unit or radio is named."""
        rows = [self._row(r) for r in self.store.q(
            "SELECT * FROM alarms WHERE clear_at IS NULL AND level = 'alarm' AND source != 'adsb' AND "
            "(emergency = 1 OR keywords != '[]') AND (COALESCE(pushed, 1) != 0 OR keywords != '[]') AND "
            "id != ? AND at >= ? AND (drill = 0 OR ?) ORDER BY at DESC",
            (a["id"], self.clock() - self.STILL_OPEN_S, int(a["drill"])))]
        if not rows:
            return ""

        def parts(x, key):
            return {p.strip().upper() for p in str(x.get(key) or "").split(",") if p.strip()}
        same = next((o for o in rows if any(parts(o, k) & parts(a, k) for k in ("unit", "rig", "radio_id"))), None)
        out = f"STILL OPEN: {len(rows)} other alarm{'s' if len(rows) > 1 else ''}"
        return out + (f" (another from {who(same)}: {what(same)} at {_hms(same['at'])})" if same else "")

    def _push_all_clear(self, a: dict) -> None:
        """A full alarm's All clear, once (all_clear refuses a second). Not a notice's, an aircraft's, one whose alert
        wasn't pushed, or one from before the upgrade (held 0: old news)."""
        n = self.notifier
        if n is None or not n.enabled or a["level"] != "alarm" or a.get("source") == "adsb" or not a["held"] \
                or a["pushed"] == 0:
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

    def _push(self, a: dict, ack: bool = False, ended: str = "", who=None, note: str = "", again: bool = False,
              first: bool = False) -> bool:
        """Title: what, then who / where (notify.compose: "MAYDAY · E64 P1 (Engine 64) on FG1 · 26-000015 100 S Ridge St");
        body: when, what was heard, the units it names, who acknowledged. An aircraft (source "adsb"): its line
        (aircraft_text), "Ended: ..." when its emergency ended, "No longer heard: ...", "Left the area, ..." (the first of
        these with sound: priority 3; else, and a real end, silent: 2) and "Heard again: ..." (_aircraft_word). Never Tapout's topics (notify.py refuses them).
        A first alert after its All clear (it turned out to be ours, or its words came after): "Already cleared: ...",
        one priority down: people should know, not run. False: it couldn't be queued (nothing to send counts as True)."""
        n = self.notifier
        if n is None or not n.enabled:
            return True
        adsb = a.get("source") == "adsb"
        cleared = bool(a.get("clear_at")) and not ack and not ended and not again
        head = what(a).upper()
        if late_note(a):                          # (#747) its own time in the body; how late, in the title
            head += f" ({late_note(a)})"
        gone = "No longer heard: " if ended == NOT_HEARD else f"L{ended[1:]}: " if ended.startswith(LEFT) else "Ended: "
        title = ("DRILL: " if a["drill"] else "") + ("Heard again: " if again else gone if ended else
                                                     "Acknowledged: " if ack else "Already cleared: " if cleared else "") + head
        body = [f"{_hms(a['at'])}" + (f" · radio {a['radio_id']}" if a["radio_id"] else "")]
        if ended:
            body = [f"{ended} at {_hms(a.get('ended_at') or self.clock())}"]
            more = str(a.get("ended_why") or "").partition(" · ")[2]
            if more:
                body.append(more)
        if again:
            body = [f"heard again, as of {_hms(self.clock())}"]       # (not the first text: its place is old)
        elif a["text"] and adsb:
            body.append(a["text"][:600])
        elif a["text"]:
            body.append(f"heard: \u201c{a['text'][:500]}\u201d")
        if a.get("named"):
            body.append(f"units named: {', '.join(a['named'])}")
        if ack:
            body.append(f"acknowledged by {a['ack_by']} at {_hms(a['ack_at'])}")
        if note:
            body.append(note)
        if a.get("unconfirmed") and not adsb:
            body.append("not confirmed: one speech model heard it, no second answer")
        if a["drill"]:
            body.append("DRILL (training): not a real emergency")
        prio = (3 if first else 2) if ended else 3 if a["drill"] else \
            (4 if ack or cleared or (again and a.get("ack_at")) else 5)
        tags = ["white_check_mark"] if ack or ended else (["construction"] if a["drill"] else ["rotating_light"])
        if adsb:
            tags = ["airplane", *tags]
        click = f"{self.public_url.rstrip('/')}/cad" if self.public_url else ""
        try:
            who = dict(who if who is not None else self.who_of(a))
            who["address"] = self.push_address(a, who.get("address") or "")
            return n.send(title, " · ".join(body), prio, tags, click, who=who) is not False
        except Exception as e:  # noqa: BLE001 - a push never stands in the way of the alarm
            self.log(f"alarms: push not sent: {errkind(e)}")
            return False

    # -- reading ---------------------------------------------------------------------------------------------

    def _row(self, r: dict) -> dict:
        a = dict(r)
        a["keywords"] = json.loads(a.get("keywords") or "[]")
        a["spans"] = json.loads(a.get("spans") or "[]")
        a["named"] = json.loads(a.get("named") or "[]")
        a["emergency"], a["drill"] = bool(a["emergency"]), bool(a["drill"])
        a["unconfirmed"] = bool(a.get("unconfirmed"))
        return a

    def _rows(self, where: str, args=(), limit: int = 50, order: str = "a.at, a.id") -> list[dict]:
        rows = self.store.q("SELECT a.*, i.number AS incident_number, i.address AS incident_address, i.unit AS incident_unit, "
                            "i.type AS incident_type FROM alarms a LEFT JOIN incidents i ON i.id = a.incident_id "
                            f"WHERE {where} ORDER BY {order} LIMIT ?", (*args, limit))
        out = []
        for r in rows:
            a = self._row(r)
            a["what"], a["who"] = what(a), who(a)
            if a.get("push_note", "").startswith(("not_", "no_")) and a.get("pushed") == 0:
                a["push_why"] = PUSH_WHY.get(a["push_note"], "")    # the card: "No push: not ours", this in its hover
                if a["push_note"] == NOPUSH_OTHER_DEPT:
                    try:
                        a["push_why"] += ": " + ", ".join(dict.fromkeys(x for x in self._aliases(a) if x))
                    except Exception:  # noqa: BLE001 - the reason without the alias
                        pass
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
        them). Every list here keeps the newest when it is full, and is in the order heard."""
        now = self.clock() if now is None else now
        open_, more = self._open()
        notices, loud_more = self._notices(now)
        windows = self.windows.state(now)
        for w in windows:
            w["quiet"] = not w.get("ours") and self._quiet(alarm_id=w.get("alarm_id"), tg=w.get("talkgroup"))   # (ours: never)
        return {"drill": bool(self.config()["drill"]),   # no clock here: the state has it, and the push sends what changed (#137)
                "open": open_, "more": more,
                "notices": notices, "notices_more": loud_more,
                "recent": sorted(self._rows("a.ack_at >= ?", (now - RECENT_S,), RECENT_MAX, "a.ack_at DESC, a.id DESC"),
                                 key=lambda a: (a["at"], a["id"])),
                "held": self._rows(f"a.ack_at IS NOT NULL AND {held_until_clear('a')}", (), HELD_MAX,
                                   "a.at DESC, a.id DESC")[::-1],       # the newest HELD_MAX, oldest first
                "possible": self.possible(now),
                "windows": windows}

    def _open(self, limit: int = OPEN_MAX) -> tuple[list[dict], int]:
        """(the unacknowledged alarms listed, how many are not): NEVER_LEFT_OUT all of them, the newest of the rest."""
        rows = self._rows(f"{UNACKED} AND {NEVER_LEFT_OUT}", (), -1)
        rows += self._rows(f"{UNACKED} AND NOT ({NEVER_LEFT_OUT})", (), max(REST_MIN, limit - len(rows)), "a.at DESC, a.id DESC")
        total = self.store.one(f"SELECT COUNT(*) AS n FROM alarms a WHERE {UNACKED}")["n"]
        return sorted(rows, key=lambda a: (a["at"], a["id"])), max(0, total - len(rows))

    def _notices(self, now: float, limit: int = NOTICE_MAX) -> tuple[list[dict], int]:
        """(the notices listed, how many shown ones are not): the newest `limit` a screen shows, and of the quiet ones
        (no strip: _quiet) the newest `limit` apart, so they never take another's place."""
        rows = self.store.q("SELECT id, traffic_id FROM alarms WHERE ack_at IS NULL AND level = 'notice' AND "
                            "created_at >= ? ORDER BY at DESC, id DESC", (now - NOTICE_S,))
        quiet = {r["id"]: self._quiet(r["traffic_id"]) for r in rows}
        loud = [r["id"] for r in rows if not quiet[r["id"]]]
        ids = loud[:limit] + [r["id"] for r in rows if quiet[r["id"]]][:limit]
        out = self._rows(f"a.id IN ({','.join('?' * len(ids)) or 'NULL'})", ids, -1)
        for a in out:
            a["quiet"] = quiet[a["id"]]
        return out, max(0, len(loud) - limit)

    def unacknowledged(self, now: float | None = None) -> dict:
        """Every unacknowledged alarm and notice: the console's "N more"."""
        now = self.clock() if now is None else now
        return {"open": self._open(10 ** 9)[0], "notices": self._notices(now, 10 ** 9)[0]}

    def unresolved(self, now: float | None = None) -> list[dict]:
        """Every alarm that is not over, the newest UNRESOLVED_MAX: for the app (sizeup/api/v1), which shows one until it
        is; the console keeps its own rules (state). Not acknowledged; or a heard mayday held until its All clear
        (held_until_clear, the newest HELD_MAX as on the console, and these first); or acknowledged with no all clear,
        while its call is open (LINKED_S at most) or, on no call, for UNLINKED_S. A call the county's close closed counts
        as open here (it is no person's word on the emergency: sizeup/cad/automode.py). Of these last, a drill's and an
        aircraft's end with the acknowledgement, as a notice does. It only reads: nobody is alerted."""
        now = self.clock() if now is None else now
        held = f"SELECT h.id FROM alarms h WHERE h.ack_at IS NOT NULL AND {held_until_clear('h')} ORDER BY h.at DESC, h.id DESC LIMIT ?"
        return self._rows("a.id IN (SELECT x.id FROM alarms x LEFT JOIN incidents o ON o.id = x.incident_id "
                          f"WHERE x.id IN ({held}) OR (x.level = 'alarm' AND x.clear_at IS NULL AND (x.ack_at IS NULL OR (x.drill = 0 AND x.source != 'adsb' "
                          "AND (((o.status IN ('queued', 'pending', 'active') OR (o.status = 'closed' AND EXISTS (SELECT 1 FROM "
                          "auto_steps s WHERE s.incident_id = o.id AND s.kind = 'close' AND s.source = 'county' AND "
                          "s.undone_at IS NULL))) AND x.ack_at >= ?) OR (o.id IS NULL AND x.ack_at >= ?))))) "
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
