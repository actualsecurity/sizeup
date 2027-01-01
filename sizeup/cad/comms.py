"""Communications log: every transmission the monitor transcribed, tied to a rig and to CAD events.

    radio_traffic   one row per transmission (the monitor's clip id: its audio plays from
                    /api/audio/<id>.wav while its audio is kept: 30 days on the hub (audio_keep_hours = 720), 12 h all-in-one, a year on an event, docs/cloud.md
                    "Audio retention"; the transcript is copied here
                    and kept), with the rig(s) the registry resolved and the raw radio ID(s); an FG1
                    key-up with no ID says why (id_note, #163): none (no ID burst: the radio sent
                    none), undecoded (a burst that didn't decode), weak (too weak to tell), '' (not known).
                    emergency: the radio's emergency button was on it (the P25 call JSON's flag, an MDC-1200 /
                    FleetSync emergency packet: #128), kept on the row so the log shows it whatever became of
                    its alarm; evidence: for an emergency P25 call, trunk-recorder's own call record (its JSON:
                    srcList, freqList, the flags), kept for audit after the recorder's files are gone.
                    id_says, voice, id_talker (#1484, consolevoice.py): 60 Control's words under a rig's ID. voice
                    console: the row is 60 Control's (talker, dispatcher, no rig); unsure: no rig, no talker;
                    id_says: the rig the ID says; id_talker: its talker as sent; radio_id stays as received.
                    Read back, each row also carries its alarm when it raised one (with_alarms: alarm_id,
                    alarm_level alarm | notice, keywords, alarm_via, ack_by, ack_at, drill), so rows
                    logged before the flag was kept light up too.
    radio_links     transmission x event, and why:
                      unit        from a radio of a unit assigned to the event (dispatched or
                                  attached, until it cleared) at the time of the transmission: the
                                  radio ID is in the registry and names that unit. The only way a
                                  transmission on FG1 gets on an event by itself (#163: "these don't
                                  have radio ids and were added to this inc ... we should only add them
                                  if we know it, or ask if we see a new id"). A transmission with no ID
                                  stays in the Radio view; an ID the registry doesn't know is asked
                                  about (sizeup/cad/newids.py), and once it is named its transmissions
                                  are linked like any other (relink(): the ones already logged too).
                                  (Until #163, an unidentified FG1 radio was put on the one emergency
                                  event with units, why "channel"; those links are dropped on start.)
                      dispatcher  a 60 Control turn right before or after a linked unit's turn in the
                                  same P25 call on an incident talkgroup (Fire/EMS 15); a key-up of
                                  an unknown radio between them (no ID, issue #62) is looked past
                      airport     a P25 transmission on the Airport Incident talkgroup (333) while
                                  exactly one Airport event (type AIRPORT, #87) is open: the whole
                                  talkgroup is that incident's, whoever is talking, as long as the
                                  talker is identified (a radio ID or alias: a key-up with neither is
                                  not linked, #163). Two open: can't tell whose, no link; none open:
                                  nothing.
                      manual      put on the event by a person (a transmission's menu, "Add to event");
                                  unit = the operator who did it (also in the event's timeline)
                      page        a 60 Control page (South 2) on the event it opened, or a repeat of it
                                  (Cad.from_monitor): the event's page plays from the event itself
                      mention     the transcript names a unit on the event, its address or its place;
                      fireground  on the event's working fireground channel (sizeup/cad/radiolog.py, #311)
                      opchannel   on the county talkgroup the event is worked on (its operating channel), and not
                                  another call's as far as can be told (sizeup/cad/opchannel.py); unit = the channel
    A page is a row like any transmission (id = the page id, channel South 2, talker 60 Control), with
    its tone pairs (tones: [{a_hz, b_hz, names, ours}], JSON) and where the voice starts (voice_at, seconds
    into the clip: play skips the tones). Read back, each row says what kind of page it is (page, #80):
    "ours" (a pair names PCFD / Rye Brook: the event it opened is on it), "other" (another department's),
    "unknown" (a pair nobody's code matches: "Name these tones"), "none" (a paging channel's transmission
    with no tones decoded: voice only, or a missed decode), "" (not a page). tone_seq: every tone heard in
    order, {hz, start, dur, role: A | B | AB | long | ""} (#115: "" = in no pair, a broken one), read back as a
    list; names_ours: a page that isn't ours whose text names PCFD's or Rye Brook's units (#115's safety net,
    Comms.names_ours set by the app from the feed's unit matcher): [unit codes], else [].
    radio_link_exclusions  transmission x event a person took off ("Remove from 26-000007", user,
                    2026-10-08: "how do i remove things from an inc if it was added"): an auto link
                    (unit / dispatcher / airport) removed is remembered here so the auto-linker never
                    puts it back (the transcript coming again, the other turn of the call arriving);
                    a manual add clears it. A manual link removed is just gone.

Links are made when the transcript arrives and never moved afterwards (but by a person); a re-run of
speech-to-text updates the copied text. Adding and removing each write a line in the event's chronology.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Callable

from sizeup.logerr import kind as errkind
from sizeup import sourcekeys as sources
from sizeup import stt_correct
from sizeup.cad import airport, consolevoice
from sizeup.cad.radios import Registry, audit as audit_row, is_dispatcher
from sizeup.cad.store import TZ, assumed

TURN = re.compile(r"^(?P<call>.+)-t(?P<k>\d+)(?:c\d+)?$")    # (#986: "-t<k>c<j>", a transmission's cut piece: turn k)
NOTES = "Notes"          # the /comms "channel" of event notes tagged with a unit
ACTIVITY_RADIOS_S = 7 * 24 * 3600    # radio_activity: which radios keyed is kept this long (the counts longer)
ACTIVITY_KEEP_S = 90 * 24 * 3600     # radio_activity: its per-minute counts kept this long
# Transmissions on no event: their transcripts and metadata kept a year by default (90 days before #414), per channel /
# talkgroup in Settings > Platform > Storage > Audio retention ("transcript_retention"), never shorter than their audio
# ("audio_retention"); linked ones: always; a record (an emergency, a keep, an alarm) as long as the audio bucket keeps
# any clip (its lifecycle hard max; [storage] audio_keep_event_days is at most that).
# A hand-corrected transmission (sizeup/cad/sttfix.py: stt_corrections) is a keeper: never pruned here, and its audio a
# record like a clip on a CAD event (kept_for_events), while Settings > App > Console > Records > Transcript corrections > Keep corrected
# clips is on (the default): the corrected audio with its text is the speech-to-text training set.
CORRECTIONS_SECTION, CORRECTIONS_KEEP = "stt_corrections", "keep"
# A noted radio intel event's transmissions (sizeup/intel/notes.py: intel_notes) are keepers too while the note exists:
# a note's tags point at them (the speech-to-text side reads a garbled one's clips), so they never go stale.
NOTED = ("SELECT j.value FROM intel_notes n JOIN intel_events e ON e.id = n.event_id, json_each(e.traffic_ids) j")
KEEP_UNLINKED_S = 365 * 24 * 3600
KEEP_RECORD_S = 400 * 24 * 3600
MAX_ROWS = 500
MAIN_LIMIT, OTHER_LIMIT = 200, 300    # the Radio view's Main and Other: each its own newest N (#241)
# The Radio page's views (#415): a named filter each. ours: our fire channels (today's Main); a service's: every source
# of that service; all: everything not muted. One page of PAGE rows (at most PAGE_MAX), older ones by a keyset.
VIEWS = ("ours", "police", "ems", "transit", "air", "all")
SERVICE_VIEWS = ("police", "ems", "transit", "air")
PAGE, PAGE_MAX = 100, 200
SOURCES_MAX, MUTE_MAX = 200, 100      # ?source= and ?mute= keys taken per request (a view resolved to its sources)
UNITS_MAX = 20                        # ?unit= units taken per request (a view's units)
COUNT_MINUTES = 60                    # GET /api/cad/comms/sources: calls per minute over the last hour
SAFETY_WHERE = "t.safety != '' AND t.safety != 'dismissed'"     # as the partial index radio_traffic_safety is declared
BRANCH_MAX = 64                       # a group or tier resolved to its sources: at most this many index walks
RETAG_BATCH = 500                     # retag(): rows per transaction when a source's service changes
CHANGES_MAX = 400                     # ?changed=: more transmissions changed than this since the cursor: reload
CHANGES_KEPT = 50000                  # radio_changes rows kept (prune): a cursor older than those is told to reload
EM_WINDOW_S = 12 * 3600               # the sources' emergency mark: uncleared ones this recent
# Every change to what a row of the Radio page shows, in order (#415 ?changed=): the transmission itself (new, its
# transcript, a re-run, the alternative text, pruned), its links to incidents, a link kept, its alarm (raised, seen,
# cleared), and a note tagged with a unit ('note-...').
#
# The radio log is the record and this log is a convenience, so NOTHING on the write path depends on it: no trigger,
# no retry. A write site says which row it changed (Comms.touch, inside its transaction); the entries are written
# only after that transaction has committed, as their own statement in their own try (Comms.flush_changes, called by
# the store's tx()). Rolled back: the notes are dropped with it. A failure to write an entry is caught, logged once,
# and marks the log broken (every ?changed= answers reload) until an entry can be written again; it is never raised
# and never repeats a write. A write site that forgets to touch costs a late update on the page (its 30 s page is
# the backstop), never a row: tests/test_comms_changes.py walks every writer and fails for one that doesn't.
#
# seq only grows and SQLite has one writer at a time, so a reader that has seen seq N has seen everything up to N.
# system: the row's own, read when the entry is written (given by the writer for a row it deleted). A reader who may
# not see another P25 system's traffic is never told that one of its rows changed or went (its id says its
# talkgroup, time and frequency). NULL: not known: nobody's but a reader's who may see everything.
# oseq: a second sequence over only the entries every reader may know of (ours, a note, a reset; NULL for another
# system's or an unknown one's). Such a reader's cursor, its bounds and the trim of those entries are all in oseq, so
# nothing they are given or told (a cursor, its gaps, reload or not for any cursor) moves with another system's traffic.
CHANGES_SCHEMA = """
CREATE TABLE IF NOT EXISTS radio_changes (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  traffic_id TEXT NOT NULL,
  system TEXT,                          -- the transmission's system (sizeup/sourcekeys.py); '' a note
  gone INTEGER NOT NULL DEFAULT 0,      -- 1: the transmission was deleted
  oseq INTEGER                          -- every reader's own sequence; NULL: not every reader's to know of
);
CREATE INDEX IF NOT EXISTS radio_changes_id ON radio_changes(traffic_id);
CREATE INDEX IF NOT EXISTS radio_changes_oseq ON radio_changes(oseq) WHERE oseq IS NOT NULL;
"""
# the newest seq and oseq (each by its own key: oseq's index is partial, only the entries that have one)
TOPS = ("SELECT (SELECT MAX(seq) FROM radio_changes), "
        "(SELECT MAX(oseq) FROM radio_changes WHERE oseq IS NOT NULL)")
CURSOR = re.compile(r"(?P<kind>[so])(?P<n>\d{1,15})-(?P<run>[0-9a-f]{8})")
INSERT_CHANGE = ("INSERT INTO radio_changes (traffic_id, system, gone, oseq) VALUES (?, ?, ?, "
                 "CASE WHEN ? THEN (SELECT IFNULL(MAX(oseq), 0) + 1 FROM radio_changes WHERE oseq IS NOT NULL) END)")
# The triggers an earlier build of this branch hung on the tables: taken off at every start
OLD_CHANGE_TRIGGERS = tuple(f"radio_changes_{t}_{w}" for t, ws in (("t", "ins upd del"), ("l", "ins upd del"), ("k", "ins del"),
                                                                    ("n", "ins upd del"), ("a", "ins upd del")) for w in ws.split())
CHANGES_DEFER_S = 30.0                # entries that met a locked file are kept and written with the next, for up to this long
CHANGES_DEFER_EVERY_S = 1.0           # ... tried on a timer this often
CHANGES_DEFER_MAX = 5000              # ... and at most this many (more: the log goes off, readers reload)
CHANGES_RETRY_S = 60.0                # a broken change log is tried again after this long
CHANGES_BUSY_MS = 200                 # the change log waits this long for the database's write lock, no more
CHANGES_TRIM_EVERY = 500              # the change log is trimmed to CHANGES_KEPT every this many transmissions logged
LANDED = ("done", "no_speech", "unclear")    # a transcript is in (unclear: sizeup/stt_quality.py, its text "")
WAITING = ("pending", "remote")     # its transcript still to come (an engine has it): record() tells no text hook (#927)
UNCLEAR_MAX = 20000                         # an unclear transcript's words kept, at most (radio_traffic.unclear_text)
CUTS = ("grant",)    # why a P25 key-up starts where it does when its talker is not the voice channel's (radio_traffic.cut, #819)
ID_NOTES = ("none", "undecoded", "weak")    # why an FG1 key-up has no radio ID (radio_traffic.id_note, #163)
RELINK_MAX = 2000                           # a radio just named: at most this many of its unnamed transmissions
RERIG_DAYS = 30                             # a radio moved to another rig (#977): its rows of this many days back ...
RERIG_MAX = 2000                            # ... at most this many of them, newest first
EVIDENCE_MAX = 64 * 1024                    # an emergency's raw call record (radio_traffic.evidence), at most
# A unit filter (or PCFD only, #284): the rows it matches are looked up once on the partial index radio_traffic_rig; up to
# this many, each section asks for just those rows (a rare unit no longer reads the whole log to its end); more (a
# busy unit, or every row with a rig): the newest-first walk, which finds enough of them quickly.
RIG_ROWS_MAX = 3000
RIG_LIKE = "(',' || REPLACE({col}, ' ', '') || ',') LIKE ?"
# The Radio view's choices (Comms.facets), a skip along an index each: channel (radio_traffic_channel_start) and rig
# (radio_traffic_rig), one look-up per value.
CHANNELS_SQL = ("WITH RECURSIVE c(ch) AS (SELECT MIN(channel) FROM radio_traffic UNION ALL "
                "SELECT (SELECT MIN(channel) FROM radio_traffic WHERE channel > c.ch) FROM c WHERE c.ch IS NOT NULL) "
                "SELECT ch AS channel, (SELECT MAX(start) FROM radio_traffic WHERE channel = c.ch) AS m FROM c "
                "WHERE ch IS NOT NULL ORDER BY m DESC")
RIGS_SQL = ("WITH RECURSIVE g(rig) AS (SELECT MIN(rig) FROM radio_traffic WHERE rig != '' UNION ALL "
            "SELECT (SELECT MIN(rig) FROM radio_traffic WHERE rig != '' AND rig > g.rig) FROM g WHERE g.rig IS NOT NULL) "
            "SELECT rig FROM g WHERE rig IS NOT NULL")


def rig_rows_sql(n: int) -> str:
    """The rows whose rig names any of n units (n LIKE patterns), at most RIG_ROWS_MAX + 1: on radio_traffic_rig."""
    return ("SELECT rowid AS r FROM radio_traffic WHERE rig != '' AND (" + " OR ".join([RIG_LIKE.format(col="rig")] * n)
            + f") LIMIT {RIG_ROWS_MAX + 1}")
# A transmission that had the emergency button or raised an alarm (the Radio view's Emergency filter)
EMERGENCY_WHERE = "(t.emergency = 1 OR t.id IN (SELECT traffic_id FROM alarms))"
# Links the radio log made from words alone (#311, sizeup/cad/radiolog.py): they don't keep a transmission's audio or row
# past the normal retention until a person keeps them (radio_link_kept).
OPCHANNEL = "opchannel"     # on the incident's operating channel only (sizeup/cad/opchannel.py)
AUTO_UNSURE = ("mention", "fireground", OPCHANNEL)
KEPT_SCHEMA = """
CREATE TABLE IF NOT EXISTS radio_link_kept (
  traffic_id TEXT NOT NULL,
  incident_id INTEGER NOT NULL,
  at REAL NOT NULL,
  operator TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (traffic_id, incident_id)
);
-- Activity per source per minute (#409, #415): an encrypted talkgroup's key-ups are only ever here (never a
-- transmission row: nothing of it is recorded), with the radio IDs that keyed; every other source's are counted too.
CREATE TABLE IF NOT EXISTS radio_activity (
  source TEXT NOT NULL,                 -- p25:<system>:<tg> | fm:<label> | air:<label> (sizeup/sourcekeys.py)
  minute INTEGER NOT NULL,              -- unix time // 60
  calls INTEGER NOT NULL DEFAULT 0,
  seconds REAL NOT NULL DEFAULT 0,
  radios TEXT NOT NULL DEFAULT '',      -- radio IDs heard that minute, comma-separated (encrypted sources)
  PRIMARY KEY (source, minute)
);
CREATE INDEX IF NOT EXISTS radio_activity_minute ON radio_activity(minute);
"""
# A link that keeps its transmission: any but an unconfirmed mention / fireground / operating-channel one
SURE_LINK = ("(l.why NOT IN ('mention', 'fireground', 'opchannel') OR EXISTS (SELECT 1 FROM radio_link_kept k "
             "WHERE k.traffic_id = l.traffic_id AND k.incident_id = l.incident_id))")


def split_call(tid: str, p25: bool) -> tuple[str, int | None]:
    """'307-1790954731.970_476112500.0-call_11-t2' -> (call id, 2); '...-t2c1' (#986: the second piece of the call's
    transmission 2, cut) -> (call id, 2); a one-talker call -> (its id, 0)."""
    if not p25:
        return "", None
    m = TURN.match(tid)
    return (m.group("call"), int(m.group("k"))) if m else (tid, 0)


def call_order(rows) -> list:
    """(#986) A call's rows in air order: by turn, then start (the pieces of one transmission cut share its turn)."""
    return sorted((r for r in rows if r["turn"] is not None), key=lambda r: (r["turn"], r["start"], r["id"]))


def call_neighbour(order: list, i: int, step: int):
    """The row next to order[i] (step -1 before, 1 after) that names its radio (talker, radio ID or rig), looking past
    unknown radios' key-ups; None at a turn not logged yet (a jump in turn: it may be the one that was answered)."""
    at, j = order[i]["turn"], i + step
    while 0 <= j < len(order):
        r = order[j]
        if abs(r["turn"] - at) > 1:
            return None
        if r["talker"] or r["radio_id"] or r["rig"]:
            return r
        at, j = r["turn"], j + step
    return None


class Comms:
    def __init__(self, store, tactical: tuple[str, ...] = ("FG1",), incident_tgs: tuple[int, ...] = (307, 333),
                 clock=time.time, paging: tuple[str, ...] = ("South 2",), airport_tgs: tuple[int, ...] = (333,)):
        self.store, self.clock = store, clock
        self.tactical, self.incident_tgs, self.paging = set(tactical), set(incident_tgs), set(paging)
        self.airport_tgs = set(airport_tgs)      # the Airport Incident talkgroup(s): an open Airport event's (#87)
        self.rev = 0            # bumped on every new or changed transmission (the /comms page polls it)
        # Another P25 system's rows (#409) are only ever read out for a signed-in person (sourcekeys.may_see_context):
        # True here only when the server verifies every reader (the hub behind Access), for the state all share
        self.context_broadcast = False
        # The airband rows' ATC talker (sizeup/atc_talkers.py AtcTalkers.decorate, #252): set by the CAD; rows in place
        self.atc = None
        self.fix = None                 # rows -> rows: the status hints' decorate (sizeup/cad/statushints.py)
        # text -> text as shown: a stored transcript's vocabulary phrases without AWS's hyphens (transcribe.Display),
        # at read time: the rows written before the hub did it on arrival are never rewritten
        self.display = None
        # rows -> None: each row's talker label as Settings > Radios > Radio IDs names its radio IDs now
        # (Registry.show_talkers), at read time like display: a label added, changed or removed shows on every row
        # already logged. Set by the CAD; None: as stored
        self.talkers = None
        # (radio IDs, talker) -> the talker with its bare county IDs named (Registry.named_talker); set by the CAD
        self.named = None
        self.names_ours = None  # text -> [our unit codes] (the feed's matcher, #115): a page not ours naming them
        # () -> statushints.Phrases, the units the board knows: set by the CAD; None: no row is judged 60 Control's
        # (#1484, consolevoice.py)
        self.voice_units = None
        self.on_text = None     # traffic id -> None: a transcript arrived or changed (status suggestions, #37)
        # {id, source, system, talkgroup, channel, start, end, emergency, talker, radio_id, rig} -> None: a row was just written, so the app's
        # listens can name its recording at once (api/v1/listen.py). Runs on the writer's thread: it only hands on.
        self.on_row = None
        # {talkgroup, channel, system} -> whether the console's state shows such a row whatever its links (the 60 Control
        # feed's: Feed.shows), set by the CAD. None: every transmission is taken as shown (record() rebuilds the state)
        self.in_state = None
        # traffic id -> None: a transcript arrived or changed on another P25 system's row (context only; the intel
        # pre-alerts); never called for our rows. Called after the transaction has committed, never under store.lock.
        # May fire again for the same tid (replace re-records, the startup backfill of old rows): a consumer dedupes
        # by tid + text, ignores a stale `start`, and queues rather than blocks (it runs on the writer's thread).
        self.on_context_text = None
        # traffic id -> None: a transcript on one of our rows from a P25 call written while sizeup was down (#747,
        # "late"): only what keeps the record (the per-incident radio log), never on_text's consumers (status hints,
        # pre-alerts, possible incoming, the airport) nor on_context_text. Called after commit, like on_text.
        self.on_late_text = None
        # traffic id -> None: the radio pre-alerts only (IntelEngine.consider), for a quiet catch-up's or a late row's
        # text on one of our rows whose source intel pushes from (retext intel=True); never on_text's other consumers.
        self.on_intel_text = None
        # {channel, talkgroup, system} -> whether the radio pre-alerts push from that source (App._intel_source, set by
        # the app): a late row recorded already transcribed on one goes to intel too. None: never.
        self.intel_pushes = None
        # traffic id -> None: one of our rows logged with its text still to come (#927: status pending / remote, no
        # text): what needs no words (the per-incident radio log's rules: a fireground's links), never on_text's
        # consumers, which hear it once its text comes (retext). Called after commit, like on_text.
        self.on_keyup = None
        # (t, rigs) -> ({incident: (why, unit)}, {incident}): the operating channels' links for a transmission and the
        # "on this channel" links it must not keep (sizeup/cad/opchannel.py rule_links), asked before record()'s
        # transaction; None: none. on_pages_linked(iid, page ids): after link_pages committed.
        self.channel_links = None
        self.on_pages_linked = None
        self._revs: dict = {}   # name -> (rev, value): what _per_rev made
        self.changes_broken = False      # an entry couldn't be written: every ?changed= answers reload (flush_changes)
        self.changes_floor = 0           # cursors below this are told to reload (the log has a gap before it)
        self.changes_floor_o = 0         # the same in oseq (a reader who may not see another system's traffic)
        self._quiet = False              # the open transaction wrote only another system's data (quiet())
        self._tc = 0                     # the connection's total_changes when the last transaction was told of
        self._run = os.urandom(4).hex()  # this run, in every change cursor (cursor())
        self._trimmed = self._trimmed_o = 0     # the newest seq / oseq trimmed from the log (a cursor below: reload)
        self._pending: list = []         # (id, system | None, gone) touched in the open transaction
        self._deferred: list = []        # rows that met a locked file: tried again with the next flush (CHANGES_DEFER_S)
        self._defer_since = 0.0
        self._defer_timer: threading.Timer | None = None
        self._retry_at = 0.0             # a broken log: when to try writing to it again
        self._said_broken = False
        self.ours_rev = 0                # changes every reader may know of (rev_for)
        self.log = lambda m: None        # set by the CAD
        self._logged = {True: 0, False: 0}   # transmissions logged since the log was last trimmed, each kind (_everyones)
        with self.store.lock:
            self.store.db.executescript(KEPT_SCHEMA)
        self._open_changes()
        self._drop_channel_links()

    def _drop_channel_links(self) -> None:
        """The links the old FG1 channel rule made (an unidentified radio put on the one call with units): gone
        (#163). A person's own (manual) links stay."""
        try:
            with self.store.tx() as db:
                if db.execute("DELETE FROM radio_links WHERE why = 'channel'").rowcount:
                    self.touch_reset()
        except Exception:
            pass                # no comms tables yet (a fresh store migrates first)

    # -- writing --------------------------------------------------------------------------------

    def record(self, t: dict, replace: bool = True) -> list[int]:
        """One transmission: {id, start, end, source, talkgroup, unit (talker as heard), rig, radio_id,
        text, status, model, emergency?, evidence?, vocab_v? (the term list that biased its text: sizeup/stt_terms.py),
        late?, cut? ("grant": a P25 key-up cut where the control channel granted another radio mid-call, #819)}.
        Returns the event ids it is linked to. replace=False: skip one already logged (the startup backfill). An emergency once logged stays (a later write without the
        flag never clears it), and so does its evidence. late (#747: a P25 call from while sizeup was down): logged
        and linked by its rules like any, told to on_late_text (and, already transcribed on a push source, to the
        intel hook too: _late_for_intel); the row's late column 1 (never cleared). Another system's row re-recorded
        without the words it had (empty, unclear): on_context_text, so intel withdraws them.
        Must not be called with store.lock held: the
        hooks (on_text, on_context_text, on_late_text) run on the caller's thread after commit."""
        tid = str(t["id"])
        p25 = t.get("talkgroup") is not None
        call_id, turn = split_call(tid, p25)
        talker = t.get("unit") or ""
        if talker and self.named is not None and Registry.row_system(t) == "p25":
            try:                                # (a station that didn't know the name sends the bare radio ID)
                named = self.named(t.get("radio_id") or "", talker)
                if named != talker:
                    talker, t = named, dict(t, unit=named)
            except Exception as e:  # noqa: BLE001 - the transmission is logged as sent
                self.log(f"CAD: talker name: {type(e).__name__}")
        disp = int(p25 and bool(talker) and all(is_dispatcher(x) for x in talker.split(",")))
        now = self.clock()
        start = float(t["start"])
        rigs = [r.strip() for r in (t.get("rig") or "").split(",") if r.strip()]
        chan: tuple[dict, set] = ({}, set())
        if p25 and self.channel_links is not None and not sources.other_p25({"talkgroup": t.get("talkgroup"),
                                                                             "system": str(t.get("system") or "")}) \
                and (replace or self.store.one("SELECT 1 FROM radio_traffic WHERE id = ?", (tid,)) is None):
            try:                                # (outside the transaction: it reads the radio log's context)
                chan = self.channel_links(t, rigs)
            except Exception as e:  # noqa: BLE001 - the transmission is logged whatever this does
                self.log(f"CAD: operating channel: {type(e).__name__}")
        redo = ""                               # (#1484) the next turn, when this row changed what it is
        marked = False                          # (#1484) judged 60 Control's before this write
        with self.store.tx() as db:
            have = db.execute("SELECT talkgroup, channel, system, text, status, voice, "
                              "EXISTS (SELECT 1 FROM radio_links WHERE traffic_id = ?) AS linked "
                              "FROM radio_traffic WHERE id = ?", (tid, tid)).fetchone()
            if have and not replace:
                return []
            if have and (t.get("status") or "") in WAITING and not (t.get("text") or "").strip() \
                    and ((have["text"] or "").strip() or have["status"] in LANDED):
                return []       # (#927) a copy still "Transcribing" (sent again) never blanks the text it has now
            had_text = bool(have and (have["text"] or "").strip())
            tones = json.dumps(t["tones"]) if t.get("tones") else ""
            seq = json.dumps(t["tone_seq"]) if t.get("tone_seq") else ""
            known = bool(rigs) or bool(t.get("radio_id")) or bool(talker)
            note = "" if known else str(t.get("id_note") or "")
            note = note if note in ID_NOTES else ""
            ev = evidence_json(t.get("evidence"))
            mhz = t.get("mhz")                  # the frequency heard on (an airband row, #260); kept when not sent again
            mhz = round(float(mhz), 4) if isinstance(mhz, (int, float)) and not isinstance(mhz, bool) and mhz > 0 else None
            # its source, by its system (#409 / #415: sizeup/sourcekeys.py); another P25 system's is context only
            system = str(t.get("system") or "")
            other = sources.other_p25({"talkgroup": t.get("talkgroup"), "system": system})
            skey = str(t.get("source_key") or "") or sources.of_row(t.get("source") or "", t.get("talkgroup"), system,
                                                                    air=mhz is not None)
            system = system or (sources.COUNTY if p25 else "airband" if mhz is not None else "analog")
            # no service given (a caller from before #415): an airband row is air, an analog channel is ours: fire.
            # The admins' service for the source wins over either (sourcekeys.overridden: Settings > Radios > Channels)
            # (service_auto: what the source is with no choice, as the sender worked it out: a row tagged under a choice
            # since put back to automatic arrives right; a sender from before this sends only its service)
            given = str(t.get("service_auto") or t.get("service") or "") or ("" if p25 else "air" if mhz is not None else "fire")
            given = sources.overridden(skey, given)
            src = (skey, system, str(t.get("group") or "")[:60], given[:16],
                   int(bool(t.get("ours")) and not other), str(t.get("dept") or "")[:60], str(t.get("tier") or "")[:16])
            disp = 0 if other else disp          # "60 Ctrl ..." is the county's dispatcher, never another system's
            rigs = [] if other else rigs
            vals = (call_id, turn, start, float(t.get("end") or start), t.get("source") or "", t.get("talkgroup"),
                    talker, t.get("radio_id") or "", ", ".join(rigs), disp, t.get("text") or "", t.get("status") or "",
                    t.get("model") or "", tones, t.get("voice_at"), seq, note, int(bool(t.get("emergency"))),
                    str(t.get("kept") or "")[:40], ev, mhz, now)
            if have:
                marked = bool(have["voice"]) and self._voice_undo(db, tid)    # (#1484) as sent, judged again below
                db.execute("UPDATE radio_traffic SET call_id = ?, turn = ?, start = ?, end = ?, channel = ?, talkgroup = ?, "
                           "talker = ?, radio_id = ?, rig = ?, dispatcher = ?, text = ?, status = ?, model = ?, tones = ?, "
                           "voice_at = ?, tone_seq = ?, id_note = ?, emergency = MAX(emergency, ?), "
                           "kept = COALESCE(NULLIF(?, ''), kept), evidence = COALESCE(NULLIF(?, ''), evidence), "
                           "mhz = COALESCE(?, mhz), updated_at = ? WHERE id = ?", (*vals, tid))
                # (its tier, sizeup/tiers.py: only another P25 system's row has one, and a row recorded again without
                # it keeps the one it had)
                db.execute('UPDATE radio_traffic SET source = ?, system = ?, "group" = ?, service = ?, ours = ?, dept = ?, '
                           "tier = COALESCE(NULLIF(?, ''), tier) WHERE id = ?", (*src, tid))
            else:
                db.execute("INSERT INTO radio_traffic (call_id, turn, start, end, channel, talkgroup, talker, radio_id, rig, "
                           "dispatcher, text, status, model, tones, voice_at, tone_seq, id_note, emergency, kept, evidence, "
                           "mhz, updated_at, id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (*vals, tid))
                db.execute('UPDATE radio_traffic SET source = ?, system = ?, "group" = ?, service = ?, ours = ?, dept = ?, '
                           "tier = ? WHERE id = ?", (*src, tid))
                self._count(db, skey, start, max(0.0, float(t.get("end") or start) - start))
            vocab_v = str(t.get("vocab_v") or "")[:80]
            if vocab_v or have:                 # (its text written again: the version goes with it)
                db.execute("UPDATE radio_traffic SET vocab_v = ? WHERE id = ?", (vocab_v, tid))
            corr = corr_values(t)
            if any(corr) or have:               # (#879) its channel's terms put back: with its text, always
                db.execute("UPDATE radio_traffic SET corr_text = ?, corr_rules = ?, corr_v = ? WHERE id = ?",
                           (*corr, tid))
            # unclear words (sizeup/stt_quality.py: a loop, noise): apart from the text, shown dimmed; a row written
            # again as unclear without them keeps its own; any other status takes them off
            if (t.get("status") or "") == "unclear":
                db.execute("UPDATE radio_traffic SET quality = COALESCE(NULLIF(?, ''), quality), "
                           "unclear_text = COALESCE(NULLIF(?, ''), unclear_text) WHERE id = ?",
                           (str(t.get("quality") or "")[:20], str(t.get("unclear_text") or "")[:UNCLEAR_MAX], tid))
            elif have:
                db.execute("UPDATE radio_traffic SET quality = '', unclear_text = '' WHERE id = ? AND quality != ''",
                           (tid,))
            if t.get("late"):                   # (#747) on the row for intel; a later write without it never clears it
                db.execute("UPDATE radio_traffic SET late = 1 WHERE id = ? AND late = 0", (tid,))
            cut = str(t.get("cut") or "")
            if cut in CUTS:                     # (#819) cut at a mid-call grant: its talker is the granted radio
                db.execute("UPDATE radio_traffic SET cut = ? WHERE id = ?", (cut, tid))
            if (t.get("status") or "") in LANDED:     # its first transcript landed now (#639)
                db.execute("UPDATE radio_traffic SET text_at = ? WHERE id = ? AND text_at IS NULL", (now, tid))
            self.touch(tid)
            as_id = ""                                      # (#1484) the rig its ID says, when it is not the rig's
            if not other and len(rigs) == 1 and self._voice_may(t.get("talkgroup"), turn, rigs[0],
                                                                t.get("corr_text") or t.get("text")):
                as_id = self._voice_apply(db, tid)
            if marked and not as_id:
                self._voice_given_back(db, tid)
            disp = self._is_control(db, tid) if as_id else disp
            linked = db.total_changes
            if not other:
                # Another system's units never put traffic on our incidents by a rule (#415): no unit, airport or
                # dispatcher link. Only a person's own link does (link()).
                self._rule_links(db, tid, call_id, turn, p25, known, start, [] if as_id else rigs, t.get("talkgroup"),
                                 bool(disp), as_id)
                self._channel_apply(db, tid, *chan)
                # logged after the turn it came before (only our fire talkgroups' rows are ever judged)
                if disp and not as_id and t.get("talkgroup") in (self.incident_tgs | self.airport_tgs):
                    redo = self._voice_next(db, tid, call_id)
            self.rev += 1
            out = sorted(r[0] for r in db.execute("SELECT incident_id FROM radio_links WHERE traffic_id = ?", (tid,)))
            # On no incident, before or after (no link made, to it or to another turn of its call), and no row of the
            # 60 Control feed, before or after: the console's state shows nothing of it, so it rebuilds nothing
            # (one rebuild a transmission was most of the hub's CPU per transmission: native-notes FINDINGS §1.6)
            shown = self.in_state
            if shown is not None and not out and db.total_changes == linked and not (have and have["linked"]) \
                    and not shown({"talkgroup": t.get("talkgroup"), "channel": t.get("source") or "", "system": system}) \
                    and not (have and shown(dict(have))):
                self.store.quiet_for_state()
        if self.on_row is not None:
            try:
                self.on_row({"id": tid, "source": skey, "system": system, "talkgroup": t.get("talkgroup"),
                             "channel": t.get("source") or "", "start": start, "end": float(t.get("end") or start),
                             "emergency": bool(t.get("emergency")), "talker": talker,
                             "radio_id": t.get("radio_id") or "", "rig": ", ".join(rigs)})
            except Exception as e:  # noqa: BLE001 - the radio log never stops the write
                self.log(f"CAD: row told: {errkind(e)}")
        late = bool(t.get("late"))
        if redo and not late:                       # (#1484) what the hooks took from it is looked at again
            self._heard(redo)
        if other:
            if ((t.get("text") or "").strip() or t.get("status") == "unclear") and not late:
                self._heard_context(tid)            # committed: the intel pre-alerts, never our consumers (on_text);
                                                    # (unclear: words it had are withdrawn there, sizeup/stt_quality.py)
            elif late and self._late_for_intel(t, system):
                self._heard_context(tid)            # (intel scores it at air time, never pushes it)
            elif had_text and (not (t.get("text") or "").strip() or (t.get("status") or "") == "unclear"):
                self._heard_context(tid)            # its words gone (empty; a late one's unclear): intel withdraws them
            return out
        kind = self._everyones(tid, system)              # each kind trimmed by its own count: never by the other's
        self._logged[kind] += 1
        if self._logged[kind] >= CHANGES_TRIM_EVERY:
            self._logged[kind] = 0
            self._trim_changes(kind)
        if (t.get("status") or "") in WAITING and not (t.get("text") or "").strip():
            if self.on_keyup is not None:       # (#927) on the timeline, its text still to come: only what needs no
                try:                            # words now; the text hooks hear it with its text (retext)
                    self.on_keyup(tid)
                except Exception as e:  # noqa: BLE001 - the radio log never stops the write
                    self.log(f"CAD: key-up {tid}: {errkind(e)}")
            return out
        if late:
            self._heard_late(tid)
            if self._late_for_intel(t, system, had_text):
                self._heard_intel(tid)
        else:
            self._heard(tid)
        return out

    def _late_for_intel(self, t: dict, system: str, had_text: bool = False) -> bool:
        """A late row (#747) that came already transcribed (words, not unclear), or that had words and has none now
        (had_text: empty, unclear; intel withdraws them), on a source the pre-alerts push from (intel_pushes): intel
        hears it too, beside on_late_text. Never under store.lock (the check may read the store)."""
        words = bool((t.get("text") or "").strip()) and (t.get("status") or "") != "unclear"
        if self.intel_pushes is None or not (words or had_text):
            return False
        try:
            return bool(self.intel_pushes({"channel": t.get("source") or "", "talkgroup": t.get("talkgroup"),
                                           "system": system}))
        except Exception as e:  # noqa: BLE001 - the row is logged whatever this does
            self.log(f"CAD: late transcript's source: {type(e).__name__}")
            return False

    def _quiet_unless_shown(self, db, tid: str) -> None:
        """In a transaction that changed only this row of radio_traffic (its text, status, other transcript, re-run): the
        console's state rebuilds nothing for it when the row is on no incident and no row of the 60 Control feed
        (store.quiet_for_state; as record() does)."""
        if self.in_state is None:
            return
        r = db.execute("SELECT talkgroup, channel, system, EXISTS (SELECT 1 FROM radio_links WHERE traffic_id = ?) AS linked "
                       "FROM radio_traffic WHERE id = ?", (tid, tid)).fetchone()
        if r is not None and not r["linked"] and not self.in_state(dict(r)):
            self.store.quiet_for_state()

    def _rule_links(self, db, tid: str, call_id: str, turn, p25: bool, known: bool, start: float, rigs: list[str],
                    tg, disp: bool, as_id: str = "") -> None:
        """record()'s automatic links for one of our rows: a unit on the event, the airport talkgroup, dispatch."""
        off = {r[0] for r in db.execute("SELECT incident_id FROM radio_link_exclusions WHERE traffic_id = ?", (tid,))}
        links: dict[int, tuple[str, str]] = {}
        for rig in rigs:
            for r in db.execute(self.ON_EVENT_BY_UNIT, (rig, start, start)).fetchall():
                links.setdefault(r["incident_id"], ("unit", rig))
        # No ID, no link (#163): an unidentified FG1 radio stays in the Radio view, whoever's call is running.
        if p25 and known and tg in self.airport_tgs:
            open_ap = db.execute(self.OPEN_AIRPORT, (airport.TYPE, start, start)).fetchall()
            if len(open_ap) == 1:           # the Airport Incident talkgroup: the one open airport event's
                links.setdefault(open_ap[0]["id"], ("airport", ""))
        for iid, (why, unit) in links.items():
            if iid not in off:              # a person took it off that event: not again
                self._auto(db, tid, iid, why, unit)
        if as_id:           # (#1484) on the call it would be on by that unit, but as the dispatcher's
            unit = {}
            for r in db.execute(self.ON_EVENT_BY_UNIT, (as_id, start, start)).fetchall():
                unit[r["incident_id"]] = ("unit", as_id)
                if r["incident_id"] not in off:
                    self._auto(db, tid, r["incident_id"], "dispatcher", as_id)
            links, disp = {**links, **unit}, False      # (the turns beside it: linked as beside that unit's)
        if p25 and turn is not None and tg in self.incident_tgs:
            self._dispatcher_links(db, tid, call_id, turn, disp, links)

    def _channel_apply(self, db, tid: str, add: dict, drop) -> None:
        """The operating channels' links for one transmission (opchannel.py rule_links): an "on this channel" link that
        nobody kept dropped where it can be told to be another call's; the links to make, never over a link it has
        (but an "on this channel" one, which a unit link takes the place of), never where a person took it off."""
        for iid in drop:
            if db.execute("DELETE FROM radio_links WHERE traffic_id = ? AND incident_id = ? AND why = ? AND NOT EXISTS "
                          "(SELECT 1 FROM radio_link_kept k WHERE k.traffic_id = ? AND k.incident_id = ?)",
                          (tid, iid, OPCHANNEL, tid, iid)).rowcount:
                self.touch(tid)
        for iid, (why, unit) in add.items():
            had = db.execute("SELECT why FROM radio_links WHERE traffic_id = ? AND incident_id = ?", (tid, iid)).fetchone()
            if had is not None:
                if had[0] != OPCHANNEL or why == OPCHANNEL:
                    continue
                db.execute("DELETE FROM radio_links WHERE traffic_id = ? AND incident_id = ?", (tid, iid))
            elif why == OPCHANNEL and not db.execute(
                    "SELECT 1 FROM incident_channels c JOIN radio_traffic t ON t.talkgroup = c.talkgroup WHERE t.id = ? AND "
                    "c.incident_id = ? AND c.removed_at IS NULL", (tid, iid)).fetchone():
                continue                        # taken off meanwhile (a person, since it was worked out)
            self._auto(db, tid, iid, why, unit)

    @staticmethod
    def _count(db, source: str, at: float, seconds: float = 0.0, calls: int = 1, radios=()) -> None:
        """radio_activity: one more call on this source in the minute of `at`."""
        ids = ",".join(dict.fromkeys(str(x) for x in radios if x))
        cur = db.execute("SELECT radios FROM radio_activity WHERE source = ? AND minute = ?", (source, int(at // 60))).fetchone()
        if cur is None:
            db.execute("INSERT INTO radio_activity (source, minute, calls, seconds, radios) VALUES (?, ?, ?, ?, ?)",
                       (source, int(at // 60), calls, seconds, ids[:400]))
            return
        both = ",".join(dict.fromkeys([x for x in cur[0].split(",") if x] + [x for x in ids.split(",") if x]))
        db.execute("UPDATE radio_activity SET calls = calls + ?, seconds = seconds + ?, radios = ? WHERE source = ? "
                   "AND minute = ?", (calls, seconds, both[:400], source, int(at // 60)))

    def fix_air(self, labels) -> int:
        """Rows of the airband channels logged as analog (from before a row said which it was: no frequency on them):
        their source, system and service put right, and never "ours". The number changed."""
        labels = [str(x) for x in labels if x]
        if not labels:
            return 0
        with self.store.tx() as db:
            self.touch_reset()
            return db.execute("UPDATE radio_traffic SET source = 'air:' || channel, system = 'airband', service = 'air', "
                              f"ours = 0 WHERE talkgroup IS NULL AND system != 'airband' AND channel IN "
                              f"({','.join('?' * len(labels))})", labels).rowcount

    def retag(self, source: str, service: str, since: float, batch: int = RETAG_BATCH, pause: float = 0.0,
              stop: Callable[[], bool] | None = None) -> int:
        """A source's rows since `since` given `service` (an admin chose it, or put it back to automatic): only the rows
        that differ, walked along radio_traffic_source_start `batch` at a time (each batch its own transaction, carrying
        on after the last (start, rowid): the store's lock is let go between them). Once done, the Radio page's readers
        who may know of that source ask afresh, once (another P25 system's: only those who may see it). The number
        changed. stop: asked before each batch; True ends the walk there (the CAD shutting down, #740)."""
        if not source or service not in sources.SERVICES:
            return 0
        got = sources.parse(source)
        system = got[0] if got else "airband" if source.startswith("air:") else "analog"
        total, after = 0, (float(since), -1)
        while True:
            if stop is not None and stop():
                break
            with self.store.tx() as db:
                rows = db.execute("SELECT rowid, start FROM radio_traffic WHERE source = ? AND start >= ? "
                                  "AND (start, rowid) > (?, ?) ORDER BY start, rowid LIMIT ?",
                                  (source, float(since), after[0], after[1], int(batch))).fetchall()
                if rows:
                    self.quiet()                         # (no reader's rev moves batch by batch: once, at the end)
                    ids = [r[0] for r in rows]
                    total += db.execute(f"UPDATE radio_traffic SET service = ? WHERE rowid IN ({','.join('?' * len(ids))}) "
                                        "AND service != ?", (service, *ids, service)).rowcount
                    after = (rows[-1][1], rows[-1][0])
            if len(rows) < batch:
                break
            if pause:
                time.sleep(pause)
        if total:
            with self.store.tx():
                if sources.is_context({"system": system}):
                    self.touch("reset", system)          # (that system's readers only: rev_for, the change log)
                    self.quiet()
                else:
                    self.touch_reset()
                self.rev += 1
        return total

    def activity(self, source: str, minute: int, calls: int, radios=(), seconds: float = 0.0) -> None:
        """Key-ups on a source that leaves no transmission rows (an encrypted talkgroup, #409): {source, minute,
        calls, radios} as the station counted them, added to that minute."""
        if not sources.is_talkgroup(source) or calls <= 0:
            return
        with self.store.tx() as db:
            self._count(db, source, minute * 60.0, seconds, int(calls), radios)
            if self.in_state is not None:
                self.store.quiet_for_state()             # radio_activity: never in the console's state
            if sources.is_context({"system": (sources.parse(source) or ("", 0))[0]}):
                self.quiet()                             # another system's key-ups: no reader's rev but theirs moves

    def audio_per_day(self, days: float = 7.0) -> dict[str, float]:
        """Seconds of audio logged per day, per tier, over the last `days` (the expected storage, sizeup/tiers.py)."""
        since = self.clock() - days * 86400
        first = self.store.one("SELECT MIN(start) AS a FROM radio_traffic WHERE tier != '' AND start >= ?", (since,))
        span = max(3600.0, self.clock() - (first["a"] if first and first["a"] else since)) / 86400
        return {r["tier"]: (r["s"] or 0.0) / span for r in self.store.q(
            "SELECT tier, SUM(end - start) AS s FROM radio_traffic WHERE tier != '' AND start >= ? GROUP BY tier", (since,))}

    def context_clips(self, ids: list[str], days: dict[str, float]) -> dict[str, tuple[int, bool]]:
        """Of these clip ids, another P25 system's (#409): {id: (rank, extended)}. rank: what goes first when its audio
        has to (record 0, text 1, alert 2); extended: its tier's retention still keeps it. A clip on a CAD event, with
        an alarm or an emergency is a record like any other, not context: left out (kept_for_events)."""
        rank = {"record": 0, "text": 1, "alert": 2}
        tiered: dict[str, str] = {}
        for k in range(0, len(ids), 500):
            chunk = list(ids[k:k + 500])
            tiered.update((r["id"], r["tier"]) for r in self.store.look(
                f"SELECT id, tier FROM radio_traffic WHERE id IN ({','.join('?' * len(chunk))}) AND system NOT IN "
                "('', 'analog', 'airband', ?) AND talkgroup IS NOT NULL", (*chunk, sources.COUNTY)))
        if not tiered:
            return {}
        record = self.kept_for_events(list(tiered))
        ext = self.kept_for_tier([i for i in tiered if i not in record], days)
        return {i: (rank.get(t, 0), i in ext) for i, t in tiered.items() if i not in record}

    def kept_for_tier(self, ids: list[str], days: dict[str, float]) -> set[str]:
        """Of these clip ids, the ones a tier's own retention still keeps ([storage] tier_keep_days, sizeup/tiers.py)."""
        out: set[str] = set()
        now = self.clock()
        keep = {t: d for t, d in days.items() if d and d > 0}
        for k in range(0, len(ids), 500):
            chunk = list(ids[k:k + 500])
            for tier, d in keep.items():
                out.update(r["id"] for r in self.store.look(
                    f"SELECT id FROM radio_traffic WHERE id IN ({','.join('?' * len(chunk))}) AND tier = ? AND start >= ?",
                    (*chunk, tier, now - d * 86400)))
        return out

    def _heard(self, tid: str) -> None:
        if self.on_text is not None:
            try:
                self.on_text(tid)
            except Exception as e:  # noqa: BLE001 - a suggestion never stops the log
                print(f"CAD: status suggestion for {tid}: {errkind(e)}")

    def _heard_intel(self, tid: str) -> None:
        """on_intel_text, once the write has committed: whatever it does or raises never reaches the write."""
        if self.on_intel_text is not None:
            try:
                self.on_intel_text(tid)
            except Exception as e:  # noqa: BLE001 - a pre-alert never stops the log
                self.log(f"CAD: intel transcript {tid}: {type(e).__name__}")

    def _heard_late(self, tid: str) -> None:
        """on_late_text (#747), once the write has committed."""
        if self.on_late_text is not None:
            try:
                self.on_late_text(tid)
            except Exception as e:  # noqa: BLE001 - the radio log never stops the write
                self.log(f"CAD: late transcript {tid}: {errkind(e)}")

    def _heard_context(self, tid: str) -> None:
        """on_context_text, once the write has committed: whatever it does or raises never reaches the write."""
        if self.on_context_text is not None:
            try:
                self.on_context_text(tid)
            except Exception as e:  # noqa: BLE001 - a pre-alert never stops the log
                self.log(f"CAD: context transcript {tid}: {errkind(e)}")

    # A unit's assignment covering time T: from when it was put on the event until it cleared.
    ON_EVENT_BY_UNIT = ("SELECT DISTINCT a.incident_id FROM assignments a JOIN units u ON u.id = a.unit_id "
                        "WHERE u.name = ? AND a.assigned_at IS NOT NULL AND a.assigned_at <= ? "
                        f"AND (a.cleared_at IS NULL OR a.cleared_at >= ?) AND NOT {assumed('a')}")   # (never a rig only assumed there)
    # Airport events (#87) open at time T: created by then and not yet closed or dismissed (a late transcript
    # from while it was open still links).
    OPEN_AIRPORT = "SELECT id FROM incidents WHERE type = ? AND created_at <= ? AND (closed_at IS NULL OR closed_at >= ?)"
    # Calls (never notices) with any unit on them at time T: their tactical channel is in use. The alarms' FG1 mayday
    # with no ID (sizeup/cad/alarms.py), the new-ID prompt's "during 26-000016" (newids.py), status hints.
    @staticmethod
    def active_calls(store, at: float, open_only: bool = False) -> list[dict]:
        """[{id, emergency, ...}] newest first; the emergencies alone when there is one, so a non-emergency call beside
        it never makes it ambiguous. open_only: not closed or dismissed now."""
        rows = store.q("SELECT id, type, subtype, emergency FROM incidents WHERE id IN (SELECT a.incident_id FROM "
                       "assignments a WHERE a.assigned_at IS NOT NULL AND a.assigned_at <= ? "
                       "AND (a.cleared_at IS NULL OR a.cleared_at >= ?))"
                       + (" AND status NOT IN ('closed', 'dismissed')" if open_only else "")
                       + " ORDER BY created_at DESC", (at, at))
        store._mark_notices(rows)
        calls = [r for r in rows if not r["notice"]]
        return [r for r in calls if r["emergency"]] or calls

    def _dispatcher_links(self, db, tid: str, call_id: str, turn: int, disp: bool, mine: dict) -> None:
        """60 Control answering (or calling) a linked unit: the turn right before or after it in the
        same call. Either side may be transcribed first, so both directions are checked. A turn of an
        unknown radio (no talker, no ID) in between is looked past; one not logged yet stops the look
        (it may be the unit that was really answered), and when it comes in unknown it bridges the two."""
        order = call_order(db.execute(
            "SELECT id, turn, start, dispatcher, talker, radio_id, rig, id_says FROM radio_traffic WHERE call_id = ?",
            (call_id,)).fetchall())
        i = next((n for n, r in enumerate(order) if r["id"] == tid), None)   # (by id: a cut's pieces share a turn)
        if i is None:
            return
        me = order[i]

        def near(step: int):
            return call_neighbour(order, i, step)

        sib = [s for s in (near(-1), near(1)) if s is not None]
        if not (me["talker"] or me["radio_id"] or me["rig"]):
            # me: an unknown radio's key-up; the turns on either side may be 60 Control and a unit
            if len(sib) == 2 and sib[0]["dispatcher"] != sib[1]["dispatcher"]:
                d, u = sib if sib[0]["dispatcher"] else sib[::-1]
                for r in db.execute("SELECT incident_id, unit FROM radio_links WHERE traffic_id = ? AND why = 'unit'",
                                    (u["id"],)).fetchall():
                    self._auto(db, d["id"], r["incident_id"], "dispatcher", r["unit"])
            return
        for s in sib:
            if disp and (not s["dispatcher"] or s["id_says"]):   # me: dispatcher; neighbour: a unit linked by unit
                for r in db.execute("SELECT incident_id, unit FROM radio_links WHERE traffic_id = ? AND "
                                    "(why = 'unit' OR (why = 'dispatcher' AND unit = ?))",
                                    (s["id"], s["id_says"] or None)).fetchall():
                    self._auto(db, tid, r["incident_id"], "dispatcher", r["unit"])
            elif not disp and s["dispatcher"]:          # me: a unit; neighbour: the dispatcher
                for iid, (why, unit) in mine.items():
                    if why == "unit":
                        self._auto(db, s["id"], iid, "dispatcher", unit)

    def _auto(self, db, tid: str, iid: int, why: str, unit: str) -> None:
        """An auto link, unless a person took this transmission off that event (radio_link_exclusions)."""
        db.execute("INSERT OR IGNORE INTO radio_links (traffic_id, incident_id, why, unit) SELECT ?, ?, ?, ? "
                   "WHERE NOT EXISTS (SELECT 1 FROM radio_link_exclusions WHERE traffic_id = ? AND incident_id = ?)",
                   (tid, iid, why, unit, tid, iid))
        self.touch(tid)

    # -- 60 Control's words under a rig's ID (#1484, consolevoice.py) ---------------------------

    def _voice_may(self, talkgroup, turn, rig, words: str) -> bool:
        """What can be told without a read: a row this cannot be true of is never looked at."""
        return bool(self.voice_units is not None and talkgroup in (self.incident_tgs | self.airport_tgs)
                    and (turn or 0) >= 1 and rig and "," not in rig and consolevoice.ASK.search(words or ""))

    def _voice_case(self, db, r) -> tuple[str, str]:
        """(case, 60 Control's talker) for a row as sent: a county row on our fire talkgroups, a rig's, not its call's
        first turn, the turn right before it 60 Control's own, and words that are an ask to other units. The emergency
        button is the radio's own: such a row is always the rig's."""
        if not self._voice_may(r["talkgroup"], r["turn"], r["rig"], stt_correct.shown_text(dict(r))) \
                or (r["system"] or sources.COUNTY) != sources.COUNTY or r["emergency"]:
            return "", ""
        order = call_order(db.execute("SELECT id, turn, start, dispatcher, talker, id_says FROM radio_traffic "
                                      "WHERE call_id = ?", (r["call_id"],)).fetchall())
        i = next((n for n, x in enumerate(order) if x["id"] == r["id"]), 0)
        before = order[i - 1] if i else None
        if before is None or r["turn"] - before["turn"] > 1 or not before["dispatcher"] or before["id_says"]:
            return "", ""
        try:
            case = consolevoice.judge(stt_correct.shown_text(dict(r)), r["rig"], self.voice_units(), r["start"])
        except Exception as e:  # noqa: BLE001 - the transmission is logged as sent
            self.log(f"CAD: console voice: {type(e).__name__}")
            return "", ""
        return case, before["talker"]

    def _voice_apply(self, db, tid: str) -> str:
        """A row as sent, judged: when it is not the rig's, rewritten (so no reader of its rig need know), its unit
        links made the dispatcher's. Returns the rig its ID says then, else ""."""
        r = db.execute("SELECT * FROM radio_traffic WHERE id = ?", (tid,)).fetchone()
        if r is None:
            return ""
        case, control = self._voice_case(db, r)
        if not case:
            return ""
        console = case == consolevoice.CONSOLE
        db.execute("UPDATE radio_traffic SET id_says = rig, id_talker = talker, voice = ?, rig = '', talker = ?, "
                   "dispatcher = ? WHERE id = ?", (case, control if console else "", int(console), tid))
        db.execute("UPDATE radio_links SET why = 'dispatcher' WHERE traffic_id = ? AND why = 'unit' AND unit = ?",
                   (tid, r["rig"]))
        self.touch(tid)
        return r["rig"]

    def _voice_undo(self, db, tid: str) -> bool:
        """A row judged not the rig's, as sent again. False: it was not one."""
        r = db.execute("SELECT id_says FROM radio_traffic WHERE id = ? AND voice != ''", (tid,)).fetchone()
        if r is None:
            return False
        db.execute("UPDATE radio_traffic SET rig = id_says, talker = id_talker, dispatcher = 0, id_says = '', "
                   "id_talker = '', voice = '' WHERE id = ?", (tid,))
        db.execute("UPDATE radio_links SET why = 'unit' WHERE traffic_id = ? AND why = 'dispatcher' AND unit = ?",
                   (tid, r["id_says"]))
        self.touch(tid)
        return True

    def _voice_given_back(self, db, tid: str) -> None:
        """A row that is the rig's after all: the dispatcher's links only its mark brought it (another unit's turn beside
        it, taking it for 60 Control's) go. One a person kept stays; theirs (manual) and the ones taken off are untouched."""
        db.execute("DELETE FROM radio_links WHERE traffic_id = ? AND why = 'dispatcher' AND NOT EXISTS (SELECT 1 FROM "
                   "radio_link_kept k WHERE k.traffic_id = radio_links.traffic_id AND "
                   "k.incident_id = radio_links.incident_id)", (tid,))

    def _voice(self, db, tid: str, marked: bool = False) -> None:
        """Judged again from what the row says now (a new text, a radio renamed). marked: it was, and is undone."""
        marked = self._voice_undo(db, tid) or marked
        if not self._voice_apply(db, tid) and marked:
            self._voice_given_back(db, tid)

    def _is_control(self, db, tid: str) -> int:
        return db.execute("SELECT dispatcher FROM radio_traffic WHERE id = ?", (tid,)).fetchone()[0]

    def _voice_next(self, db, tid: str, call_id: str) -> str:
        """60 Control's row logged: the turn after it, if already logged, judged again. Its id when that changed."""
        if not call_id:
            return ""
        order = call_order(db.execute("SELECT id, turn, start, rig, voice FROM radio_traffic WHERE call_id = ?",
                                      (call_id,)).fetchall())
        i = next((n for n, x in enumerate(order) if x["id"] == tid), len(order))
        if i + 1 >= len(order) or not (order[i + 1]["rig"] or order[i + 1]["voice"]):
            return ""
        nxt, was = order[i + 1]["id"], order[i + 1]["voice"]
        self._voice(db, nxt)
        return nxt if db.execute("SELECT voice FROM radio_traffic WHERE id = ?", (nxt,)).fetchone()[0] != was else ""

    def relink(self, system: str, radio_id: str, unit: str) -> list[int]:
        """A radio ID just named (the new-ID prompt, sizeup/cad/newids.py, or Settings > Radios): each of its
        transmissions logged with no rig (newest RELINK_MAX) gets that rig, and goes on the events the unit was on
        when it was made, as record() would have put it (#163: "including that incident's recent ones"), unless a
        person took it off one. A row that already had a rig keeps it (named as it was then). Returns the event
        ids that got a transmission."""
        rid = str(radio_id or "").strip()
        rid = rid.upper() if system == "mdc" else rid
        unit = str(unit or "").strip()
        if not rid or not unit or not re.fullmatch(r"[0-9A-Za-z-]{1,12}", rid):
            return []
        fm = system in ("mdc", "fleetsync")
        got: set[int] = set()
        with self.store.tx() as db:
            rows = db.execute("SELECT id, call_id, turn, start, talkgroup, dispatcher FROM radio_traffic WHERE rig = '' AND "
                              "id_says = '' AND "
                              + ("talkgroup IS NULL" if fm else "talkgroup IS NOT NULL AND system IN ('', ?)")
                              + " AND (', ' || radio_id || ', ') LIKE ? ORDER BY start DESC LIMIT ?",
                              (*([] if fm else [sources.COUNTY]), f"%, {rid}, %", RELINK_MAX)).fetchall()
            for r in rows:
                db.execute("UPDATE radio_traffic SET rig = ?, id_note = '', updated_at = ? WHERE id = ?",
                           (unit, self.clock(), r["id"]))
                self.touch(r["id"])
                mine: dict[int, tuple[str, str]] = {}
                for e in db.execute(self.ON_EVENT_BY_UNIT, (unit, r["start"], r["start"])).fetchall():
                    mine[e["incident_id"]] = ("unit", unit)
                    db.execute("DELETE FROM radio_links WHERE traffic_id = ? AND incident_id = ? AND why = ?",
                               (r["id"], e["incident_id"], OPCHANNEL))       # its unit's now (opchannel.py)
                    before = db.total_changes
                    self._auto(db, r["id"], e["incident_id"], "unit", unit)
                    if db.total_changes != before:
                        got.add(e["incident_id"])
                if not fm and r["turn"] is not None and r["talkgroup"] in self.incident_tgs:
                    self._dispatcher_links(db, r["id"], r["call_id"], r["turn"], bool(r["dispatcher"]), mine)
                # a unit not on an incident it was folded on by its channel: another call's (opchannel.py), unless kept
                db.execute(f"DELETE FROM radio_links WHERE traffic_id = ? AND why = ? AND incident_id NOT IN "
                           f"({','.join('?' * len(mine)) or '-1'}) AND NOT EXISTS (SELECT 1 FROM radio_link_kept k WHERE "
                           f"k.traffic_id = radio_links.traffic_id AND k.incident_id = radio_links.incident_id)",
                           (r["id"], OPCHANNEL, *mine))
                self._voice(db, r["id"])
            if rows:
                self.rev += 1
        return sorted(got)

    def rerig(self, system: str, radio_id: str, old_unit: str, new_unit: str, operator: str = "") -> dict:
        """A radio ID moved to another rig, or taken off one, in Settings > Radios with "Also fix past transmissions"
        (#977): its rows of the last RERIG_DAYS (newest RERIG_MAX) logged on the old rig alone (rig == old_unit: a row
        that named two rigs is left as it is) take the new one ("" none); each one's automatic unit links follow (the
        old unit's why='unit' links go, unless a person kept the link; the new unit's events at the time the row was
        made are linked, as record() would have, unless a person took it off one). One audit row with the count
        (section radios, key <system>:<id>/past). -> {rows, linked: event ids that got a transmission}."""
        rid = str(radio_id or "").strip()
        rid = rid.upper() if system == "mdc" else rid
        old_unit, new_unit = str(old_unit or "").strip(), str(new_unit or "").strip()
        if not rid or not old_unit or old_unit == new_unit or not re.fullmatch(r"[0-9A-Za-z-]{1,12}", rid):
            return {"rows": 0, "linked": []}
        fm = system in ("mdc", "fleetsync")
        now = self.clock()
        got: set[int] = set()
        with self.store.tx() as db:
            rows = db.execute("SELECT id, start FROM radio_traffic WHERE ? IN (rig, id_says) AND start >= ? AND "
                              + ("talkgroup IS NULL" if fm else "talkgroup IS NOT NULL AND system IN ('', ?)")
                              + " AND (', ' || radio_id || ', ') LIKE ? ORDER BY start DESC LIMIT ?",
                              (old_unit, now - RERIG_DAYS * 86400.0, *([] if fm else [sources.COUNTY]), f"%, {rid}, %",
                               RERIG_MAX)).fetchall()
            for r in rows:
                marked = self._voice_undo(db, r["id"])
                db.execute("UPDATE radio_traffic SET rig = ?, updated_at = ? WHERE id = ?", (new_unit, now, r["id"]))
                db.execute("DELETE FROM radio_links WHERE traffic_id = ? AND why = 'unit' AND unit = ? AND NOT EXISTS "
                           "(SELECT 1 FROM radio_link_kept k WHERE k.traffic_id = radio_links.traffic_id AND "
                           "k.incident_id = radio_links.incident_id)", (r["id"], old_unit))
                self.touch(r["id"])
                if new_unit:
                    for e in db.execute(self.ON_EVENT_BY_UNIT, (new_unit, r["start"], r["start"])).fetchall():
                        before = db.total_changes
                        self._auto(db, r["id"], e["incident_id"], "unit", new_unit)
                        if db.total_changes != before:
                            got.add(e["incident_id"])
                self._voice(db, r["id"], marked)
            if rows:
                audit_row(db, now, operator, "radios", f"{system}:{rid}/past", old_unit,
                          f"{new_unit or 'no unit'}: {len(rows)} transmission{'s' if len(rows) != 1 else ''} "
                          f"of the last {RERIG_DAYS} days")
                self.rev += 1
        return {"rows": len(rows), "linked": sorted(got)}

    def radio_tg_counts(self, system: str, since: float) -> list[dict]:
        """Another P25 system's rows since then, per radio ID and talkgroup: [{radio_id, talkgroup, channel, dept, n}]
        (the Radio IDs list's "likely agency" hint, radios.agency_hints). On radio_traffic_system_start; recorded
        talkgroups only (an encrypted one is never a row). On its own read-only connection (WAL: it neither waits for
        nor holds the store's lock: a busy system's weeks of rows take a while); an in-memory store has only its own."""
        sql = ("SELECT radio_id, talkgroup, MAX(channel) AS channel, MAX(dept) AS dept, COUNT(*) AS n "
               "FROM radio_traffic WHERE system = ? AND start >= ? AND radio_id != '' GROUP BY radio_id, talkgroup")
        args = (str(system), float(since))
        if self.store.path == ":memory:":
            return self.store.q(sql, args)
        db = sqlite3.connect(Path(self.store.path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
        try:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute(sql, args)]
        finally:
            db.close()

    def id_stats(self, since: float, channels=None) -> list[dict]:
        """Per analog channel since then (Settings > Radios, #163): transmissions, how many had a radio ID, and of
        the rest how many sent none / had a burst that didn't decode / were too weak to tell / are from before."""
        chans = list(channels if channels is not None else self.tactical)
        if not chans:
            return []
        rows = self.store.q(f"SELECT channel, COUNT(*) AS n, SUM(radio_id != '' OR talker != '') AS with_id, "
                            f"SUM(radio_id = '' AND talker = '' AND id_note = 'none') AS none, "
                            f"SUM(radio_id = '' AND talker = '' AND id_note = 'undecoded') AS undecoded, "
                            f"SUM(radio_id = '' AND talker = '' AND id_note = 'weak') AS weak "
                            f"FROM radio_traffic WHERE talkgroup IS NULL AND start >= ? AND channel IN "
                            f"({','.join('?' * len(chans))}) GROUP BY channel ORDER BY channel", (since, *chans))
        out = []
        for r in rows:
            d = {k: int(r[k] or 0) for k in ("n", "with_id", "none", "undecoded", "weak")}
            d["unknown"] = d["n"] - d["with_id"] - d["none"] - d["undecoded"] - d["weak"]
            out.append({"channel": r["channel"], **d})
        return out

    def link_pages(self, iid: int, page_ids) -> int:
        """The 60 Control pages that opened (or repeated) an event, on it (why 'page'): each one already
        in the log, unless a person took it off. Returns how many are new on it."""
        n = 0
        with self.store.tx() as db:
            for pid in dict.fromkeys(str(p) for p in page_ids if p):
                if db.execute("SELECT 1 FROM radio_traffic WHERE id = ?", (pid,)).fetchone() is None:
                    continue
                n += db.execute("INSERT OR IGNORE INTO radio_links (traffic_id, incident_id, why, unit) SELECT ?, ?, 'page', '' "
                                "WHERE NOT EXISTS (SELECT 1 FROM radio_link_exclusions WHERE traffic_id = ? AND incident_id = ?)",
                                (pid, iid, pid, iid)).rowcount
                self.touch(pid)
            if n:
                self.rev += 1
        if self.on_pages_linked is not None:
            try:
                self.on_pages_linked(iid, [str(p) for p in page_ids if p])
            except Exception as e:  # noqa: BLE001 - the pages are on it whatever this does
                self.log(f"CAD: operating channel: {type(e).__name__}")
        return n

    def link(self, tid: str, iid: int, operator: str = "") -> dict:
        """A person puts a transmission on an event (why 'manual', unit = the operator), with a line in
        the event's timeline; one they took off before (an exclusion) may come back this way. One
        already on that event is left as it was."""
        with self.store.tx() as db:
            t = db.execute("SELECT * FROM radio_traffic WHERE id = ?", (tid,)).fetchone()
            if t is None:
                return {"linked": False, "error": "no such transmission"}
            old = db.execute("SELECT why FROM radio_links WHERE traffic_id = ? AND incident_id = ?", (tid, iid)).fetchone()
            if old is not None:
                return {"linked": False, "why": old["why"]}
            self.touch(tid)
            db.execute("DELETE FROM radio_link_exclusions WHERE traffic_id = ? AND incident_id = ?", (tid, iid))
            db.execute("INSERT INTO radio_links (traffic_id, incident_id, why, unit) VALUES (?, ?, 'manual', ?)",
                       (tid, iid, operator))
            # (another P25 system's row, #419: when and which channel only; the timeline is read without a sign-in)
            said = "" if sources.is_context(t) else (t["text"] or "").strip()
            self.store._event(db, iid, "radio", f"Radio traffic added: {_row_line(t)}"
                              + (f": \u201c{said[:160]}{'…' if len(said) > 160 else ''}\u201d" if said else ""), operator)
            self.rev += 1
        return {"linked": True, "why": "manual"}

    def unlink(self, tid: str, iid: int, operator: str = "") -> dict:
        """A person takes a transmission off an event: a manual link is deleted; an auto one (unit,
        channel, dispatcher) too, and remembered (radio_link_exclusions) so the auto-linker never puts it
        back. A line in the event's chronology either way. One not on that event: nothing changes."""
        with self.store.tx() as db:
            t = db.execute("SELECT * FROM radio_traffic WHERE id = ?", (tid,)).fetchone()
            if t is None:
                return {"unlinked": False, "error": "no such transmission"}
            old = db.execute("SELECT why, unit FROM radio_links WHERE traffic_id = ? AND incident_id = ?", (tid, iid)).fetchone()
            if old is None:
                return {"unlinked": False, "why": ""}
            self.touch(tid)
            db.execute("DELETE FROM radio_links WHERE traffic_id = ? AND incident_id = ?", (tid, iid))
            db.execute("DELETE FROM radio_link_kept WHERE traffic_id = ? AND incident_id = ?", (tid, iid))
            auto = old["why"] != "manual"
            if auto:
                db.execute("INSERT OR REPLACE INTO radio_link_exclusions (traffic_id, incident_id, at, operator, why, unit) "
                           "VALUES (?, ?, ?, ?, ?, ?)", (tid, iid, self.clock(), operator, old["why"], old["unit"]))
            name = re.sub(r"\s*<[^<>\s]+@[^<>\s]+>$", "", operator).strip()
            self.store._event(db, iid, "radio", f"Radio {_row_line(t)} removed from this event"
                              + (f" (auto: {why_text(old['why'], old['unit'])})" if auto else "")
                              + (f" by {name}" if name else ""), operator)
            self.rev += 1
        return {"unlinked": True, "why": old["why"], "excluded": auto}

    def retext(self, tid: str, text: str, status: str, model: str = "", alt: dict | None = None,
               notify: bool = True, vocab_v: str = "", late: bool = False, quality: str = "",
               unclear_text: str = "", corr: dict | None = None, intel: bool = False) -> bool:
        """New text for a transmission. alt {text, model}: the other engine's transcript, kept to compare
        ("both": Amazon Transcribe's is the text, whisper's the alternative). Another P25 system's row goes to
        on_context_text only, never to on_text (as in record()). Must not be called with store.lock held: the hooks
        run on the caller's thread after commit. notify=False: a shed clip caught up hours later
        (sizeup/sttcatchup.py): stored and in the change log like any text, but neither hook is told, so nothing
        that acts on what was just said (status hints, possible incoming, the airport, a dispatch mode's step, the
        context pre-alerts) acts on old words. vocab_v: the term list that biased the new text ("" none or unknown).
        late (#747: a P25 call from while sizeup was down): on_late_text only (another system's row: neither).
        quality / unclear_text: an unclear transcript's reason and words (sizeup/stt_quality.py; its text is ""); new
        words without them clear them. corr {corr_text, corr_rules, corr_v}: the new text's vocabulary correction (#879,
        sizeup/stt_correct.py), written with it in one statement (the search index's trigger sees both); none: the
        one before cleared. intel: a catch-up (notify=False) or a late row on a source the pre-alerts push from: the
        intel hook hears it too (on_context_text for another system's row, on_intel_text for ours), and no other hook
        beyond what notify / late already call, so a dispatch only caught up is still scored (at its air time; pushed
        only while fresh; a late one never pushed, the row's late column says so). Never clears late."""
        with self.store.tx() as db:
            self.touch(tid)
            if alt is not None:
                db.execute("UPDATE radio_traffic SET alt_text = ?, alt_model = ? WHERE id = ?",
                           (str(alt.get("text") or ""), str(alt.get("model") or ""), tid))
            n = db.execute("UPDATE radio_traffic SET text = ?, status = ?, model = ?, vocab_v = ?, updated_at = ?, "
                           "quality = ?, unclear_text = ?, corr_text = ?, corr_rules = ?, corr_v = ?, "
                           "stt_route = '', "      # (#875: a new text's route, if it has one, follows: set_route)
                           "text_at = CASE WHEN text_at IS NULL AND ? IN ('done', 'no_speech', 'unclear') THEN ? "
                           "ELSE text_at END "
                           "WHERE id = ?", (text, status, model, str(vocab_v or "")[:80], self.clock(),
                                            str(quality or "")[:20], str(unclear_text or "")[:UNCLEAR_MAX],
                                            *corr_values(corr or {}), status, self.clock(), tid)).rowcount
            row = db.execute("SELECT system, talkgroup, turn, rig, voice FROM radio_traffic WHERE id = ?",
                             (tid,)).fetchone() if n else None
            # (#1484) from the new text, before any hook reads the row
            if row is not None and (row["voice"] or self._voice_may(row["talkgroup"], row["turn"], row["rig"],
                                                                    (corr or {}).get("corr_text") or text)):
                self._voice(db, tid)
            if n:
                self.rev += 1
                self._quiet_unless_shown(db, tid)
        if n and notify:
            if row is not None and sources.other_p25(row):
                if not late:
                    self._heard_context(tid)
            elif late:
                self._heard_late(tid)
            else:
                self._heard(tid)
        if n and intel and (not notify or late):     # (notify, not late: _heard / _heard_context told intel already)
            if row is not None and sources.other_p25(row):
                self._heard_context(tid)
            else:
                self._heard_intel(tid)
        return bool(n)

    def set_stt(self, tid: str, status: str, model: str) -> bool:
        """Where a transmission's speech-to-text stands, its text left as it is: the status ("pending", "error") and
        the engine doing it or that failed (model), so the log never says "Transcribing on the hub (AWS)" for a clip
        whisper took over from AWS, or one that failed. Only a row still waiting (pending or remote, no text): a text
        that came first (a fast whisper, a late AWS answer) is never put back to waiting or failed."""
        with self.store.tx() as db:
            self.touch(tid)
            n = db.execute("UPDATE radio_traffic SET status = ?, model = ?, updated_at = ? WHERE id = ? "
                           "AND status IN ('pending', 'remote') AND text = ''",
                           (status, model, self.clock(), tid)).rowcount
            if n:
                self.rev += 1
                self._quiet_unless_shown(db, tid)
        return bool(n)

    def set_route(self, tid: str, route: str) -> bool:
        """The way its text of record went (#875, sizeup/sttroute.py: "auto·priority: gpu-pc → AWS (gpu-pc: gaming)"),
        shown in the transcript's hover. Nothing else on the row changes (no change-log entry: not the words)."""
        with self.store.tx() as db:
            self.touch(tid)
            n = db.execute("UPDATE radio_traffic SET stt_route = ? WHERE id = ?", (str(route or "")[:300], tid)).rowcount
            if n:
                self.rev += 1
        return bool(n)

    # -- shed clips caught up (sizeup/sttcatchup.py): read only; the re-run path writes ---------------------------
    # A try that failed is on the row (rerun_result "failed: why; catch-up try N", App._rerun_finish), so the count
    # outlives a restart and a hub handover.

    SHED_WHERE = "start >= ? AND status = 'skipped' AND model LIKE ?"
    TRY = re.compile(r"; catch-up try (\d+)$")

    @classmethod
    def catchup_tries_of(cls, result: str) -> int:
        m = cls.TRY.search(result or "")
        return int(m.group(1)) if m else 0

    def catchup_tries(self, tid: str) -> int:
        """How many catch-up tries of this row failed so far."""
        r = self.store.one("SELECT rerun_result FROM radio_traffic WHERE id = ?", (str(tid),))
        return self.catchup_tries_of((r or {}).get("rerun_result") or "")

    @staticmethod
    def _shed_row(r) -> dict:
        tg = r["talkgroup"]
        key = r["channel"] if tg is None else sources.channel_key(r["system"] or "", int(tg))
        return {"id": r["id"], "key": key, "source": r["channel"], "unit": r["talker"] or "",
                "start": r["start"], "seconds": max(0.0, float(r["end"] or r["start"]) - float(r["start"])),
                "service": r["service"] or "", "tier": r["tier"] or "",
                "tries": Comms.catchup_tries_of(r["rerun_result"] or ""), "tried_at": r["rerun_at"] or 0.0}

    # Transcripts to be read again (#1732): from 2026-12-30 to 2027-01-01 the fire list was one placeholder line, and the
    # model wrote it into what was said. Each read with that list (its version) and holding its term, by the same quiet
    # way as a shed clip, on a GPU worker only (the station's small model would be a step down). One read again has
    # another vocab_v, so it is done; one that failed its tries is left.
    MISREAD_V, MISREAD_TERM = "county_fire@28568e4757da", "Example Avenue"
    MISREAD_FROM, MISREAD_TO = 1798588800.0, 1798934400.0                  # 2026-12-30 .. 2027-01-03, UTC

    def misread_clips(self) -> list[dict]:
        """The rows left to read again, as shed_clips gives them, with reread True. None left: not asked again."""
        if getattr(self, "_misread_done", False):
            return []
        with self.store.lock:
            rows = [{**self._shed_row(r), "reread": True} for r in self.store.db.execute(
                "SELECT id, start, end, channel, talkgroup, talker, system, service, tier, rerun_result, rerun_at "
                "FROM radio_traffic WHERE start BETWEEN ? AND ? AND vocab_v = ? AND text LIKE ? "
                "AND COALESCE(rerun_result, '') NOT LIKE '%; catch-up try 2' ORDER BY start DESC",
                (self.MISREAD_FROM, self.MISREAD_TO, self.MISREAD_V, f"%{self.MISREAD_TERM}%"))]
        self._misread_done = not rows
        return rows

    def shed_clips(self, since: float, limit: int = 60, sort=None) -> tuple[list[dict], dict[str, int]]:
        """Rows still skipped because speech-to-text was busy (stt.SHED), heard since `since`: those a station stopped
        with first, then the alert tier, then the newest. Each {id, key (its speech-to-text channel key), source, unit, start, seconds, service, tier,
        tries, tried_at}. sort(row) -> a word for it ("" = eligible): every row is sorted before the limit, so one
        that can't be sent now (given up, not transcribed, too long) never keeps one further back from its turn.
        -> (the first `limit` eligible rows, how many rows got each word: {"": eligible, "gave up": ...})."""
        from sizeup.stt import SHED
        out, counts = [], {}
        with self.store.lock:
            cur = self.store.db.execute(
                "SELECT id, start, end, channel, talkgroup, talker, system, service, tier, rerun_result, rerun_at "
                # (a station's rows it stopped with first: they were heard live, often fire traffic; #549, #639 phase 2)
                f"FROM radio_traffic WHERE {self.SHED_WHERE} ORDER BY (model LIKE '%station stopped%') DESC, "
                "(tier = 'alert') DESC, start DESC",
                (float(since), f"%{SHED}%"))
            rows = [self._shed_row(r) for r in cur]
        for row in rows + self.misread_clips():                # (behind every shed one)
            word = sort(row) if sort is not None else ""
            counts[word] = counts.get(word, 0) + 1
            if not word and len(out) < int(limit):
                out.append(row)
        return out, counts

    def caught_up(self, since: float, heard_since: float) -> int:
        """Shed rows caught up (a re-run whose result says so, not failed) since `since`, heard since heard_since."""
        from sizeup.stt import CATCHUP_NOTE
        r = self.store.one("SELECT COUNT(*) AS n FROM radio_traffic WHERE start >= ? AND rerun_at >= ? AND rerun_result LIKE ? "
                           "AND rerun_result NOT LIKE 'failed%'", (float(heard_since), float(since), f"%; {CATCHUP_NOTE}"))
        return int((r or {}).get("n") or 0)

    def set_alt(self, tid: str, alt: dict) -> bool:
        """The other engine's text ("both"), the transcript left as it is."""
        with self.store.tx() as db:
            self.touch(tid)
            n = db.execute("UPDATE radio_traffic SET alt_text = ?, alt_model = ?, updated_at = ? WHERE id = ?",
                           (str(alt.get("text") or ""), str(alt.get("model") or ""), self.clock(), tid)).rowcount
            if n:
                self.rev += 1
                self._quiet_unless_shown(db, tid)
        return bool(n)

    def rerun_done(self, tid: str, result: str) -> bool:
        """A re-run (re-transcribe) is over: when, and what came of it (changed | same | failed: why),
        even when the text is the same, so the page that asked sees it end."""
        with self.store.tx() as db:
            self.touch(tid)
            n = db.execute("UPDATE radio_traffic SET rerun_at = ?, rerun_result = ?, updated_at = ? WHERE id = ?",
                           (self.clock(), result, self.clock(), tid)).rowcount
            if n:
                self.rev += 1
                self._quiet_unless_shown(db, tid)
        return bool(n)

    def _section(self, name: str) -> dict:
        out = {}
        for r in self.store.q("SELECT key, value FROM settings_overrides WHERE section = ?", (name,)):
            try:
                out[r["key"]] = json.loads(r["value"])
            except (TypeError, ValueError):
                continue
        return out

    # The audio's default days (the hub's [storage] audio_keep_hours / 24, set by sizeup/cloud/hub.py) and the floor of
    # a record's. None until the hub says: then the audio counts as kept as long as Settings allows (365 days), so
    # a prune never takes a transcript before its audio (the prune at start runs before the hub has said).
    audio_default_days: float | None = None
    PRUNE_BATCH = 500

    def policies(self):
        """(the transcripts' retention, the audio's) from Settings > Platform > Storage > Audio retention (#414,
        sizeup/audiostore.py): the transcripts default KEEP_UNLINKED_S, the audio the hub's default."""
        from sizeup import audiostore
        a_default = self.audio_default_days if self.audio_default_days is not None else audiostore.RETENTION_DAYS[1]
        return (audiostore.Retention(self._section(audiostore.TRANSCRIPT_SECTION), KEEP_UNLINKED_S / 86400),
                audiostore.Retention(self._section(audiostore.RETENTION_SECTION), a_default))

    def _groups(self, tpol, apol) -> list[tuple[str, tuple, float]]:
        """(an SQL condition, its parameters, the days kept) covering every row once: per talkgroup with days of its
        own (in either policy) by channel with days of its own, per such channel, the rest: each kept the longer of its
        transcripts' and its audio's days, by the same precedence as the prunes (talkgroup > channel > default)."""
        tgs = sorted(set(tpol.tg) | set(apol.tg))
        chs = sorted(set(tpol.ch) | set(apol.ch))
        days = lambda ch, tg: max(tpol.keep_days(ch, tg), apol.keep_days(ch, tg))   # noqa: E731
        no_ch = f"channel NOT IN ({','.join('?' * len(chs))})" if chs else "1"
        # "tg:<n>" is ours: another P25 system's row (#409, the same number is another talkgroup there) goes by its channel
        ours = f"system IN {sources.OURS_SQL}"
        no_tg = (f"(talkgroup IS NULL OR NOT {ours} OR talkgroup NOT IN ({','.join('?' * len(tgs))}))"
                 if tgs else "1")
        out = []
        for tg in tgs:
            for ch in chs:
                out.append((f"talkgroup = ? AND {ours} AND channel = ?", (tg, ch), days(ch, tg)))
            out.append((f"talkgroup = ? AND {ours} AND {no_ch}", (tg, *chs), days("", tg)))
        for ch in chs:
            out.append((f"channel = ? AND {no_tg}", (ch, *tgs), days(ch, None)))
        out.append((f"{no_tg} AND {no_ch}", (*tgs, *chs), days("", None)))
        return out

    def corrections_kept(self) -> bool:
        """Hand-corrected transmissions are keepers (CORRECTIONS_SECTION: on unless switched off), and there is a
        corrections table to say which."""
        if self._section(CORRECTIONS_SECTION).get(CORRECTIONS_KEEP, True) is False:
            return False
        return bool(self.store.q("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'stt_corrections'"))

    def noted_kept(self) -> bool:
        """There are intel notes to keep transmissions for (NOTED; tables made by sizeup/intel/events.py)."""
        return len(self.store.q("SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ('intel_notes', "
                                "'intel_events')")) == 2

    def prune(self, pause_s: float = 0.0) -> int:
        """Transmissions on no event, once older than the longer of their transcripts' retention (Settings, per channel /
        talkgroup, 365 days by default) and their audio's: a transcript never goes before its audio. A record
        (emergency, kept, an alarm) not before KEEP_RECORD_S either; one linked to an event, never; nor a hand-corrected
        one (corrections_kept). One indexed query
        per channel / talkgroup group ((talkgroup, start), (channel, start), (start)), deleted PRUNE_BATCH rows a
        transaction (the CAD's write lock held only that long), pause_s apart. The number deleted."""
        now = self.clock()
        with self.store.tx() as db:                    # radio_activity (encrypted talkgroups' counts): its own ages
            old, aged = int((now - ACTIVITY_KEEP_S) // 60), int((now - ACTIVITY_RADIOS_S) // 60)
            going = [r[0] for r in db.execute(
                "SELECT DISTINCT source FROM radio_activity WHERE minute < ? OR (radios != '' AND minute < ?)", (old, aged))]
            db.execute("DELETE FROM radio_activity WHERE minute < ?", (old,))
            db.execute("UPDATE radio_activity SET radios = '' WHERE radios != '' AND minute < ?", (aged,))
            if not any(self._everyones("", (sources.parse(k) or ("", 0))[0]) for k in going):
                self.quiet()                           # only another system's minutes went: no other reader's rev moves
        tpol, apol = self.policies()
        alarms = bool(self.store.q("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'alarms'"))
        record = "emergency = 1 OR kept != ''" + (" OR id IN (SELECT traffic_id FROM alarms)" if alarms else "")
        fixed = self.corrections_kept()
        not_fixed = " AND id NOT IN (SELECT traffic_id FROM stt_corrections)" if fixed else ""
        still_not_fixed = (" AND NOT EXISTS (SELECT 1 FROM stt_corrections c WHERE c.traffic_id = radio_traffic.id)"
                           if fixed else "")
        # a noted intel event's: kept while its note is. The ids read ONCE per prune into a set, skipped in Python: never
        # a subquery per row under the write lock (#913 re-check: 3-9 ms a row with a few thousand notes); a note added
        # between the look and the delete is a harmless race (its transmission was old enough to go anyway)
        keep_ids = {r["value"] for r in self.store.q(NOTED)} if self.noted_kept() else set()
        n = 0
        noted = {True: 0, False: 0}                    # rows noted one by one, each kind; past CHANGES_MAX: that kind's reset
        for cond, params, days in self._groups(tpol, apol):
            cutoff, after = now - days * 86400, float("-inf")
            while True:
                looked = self.store.look(
                    f"SELECT rowid AS r, id, system, start FROM radio_traffic WHERE {cond} AND start < ? AND start >= ? "
                    f"AND id NOT IN (SELECT l.traffic_id FROM radio_links l WHERE {SURE_LINK}){not_fixed} "
                    f"AND NOT (start >= ? AND ({record})) ORDER BY start LIMIT ?",
                    (*params, cutoff, after, now - KEEP_RECORD_S, self.PRUNE_BATCH))
                if not looked:
                    break
                rows = [r for r in looked if r["id"] not in keep_ids] if keep_ids else looked
                with self.store.tx() as db:            # the conditions again: a link confirmed since the look keeps it
                    for r in rows:
                        gone = db.execute(f"DELETE FROM radio_traffic WHERE rowid = ? AND NOT EXISTS (SELECT 1 FROM "
                                          f"radio_links l WHERE l.traffic_id = radio_traffic.id AND {SURE_LINK}) "
                                          f"AND NOT (start >= ? AND ({record})){still_not_fixed}",
                                          (r["r"], now - KEEP_RECORD_S)).rowcount
                        if not gone:
                            continue
                        n += 1
                        kind = self._everyones(r["id"], r["system"])
                        noted[kind] += 1
                        if noted[kind] <= CHANGES_MAX:  # (the change log: written after the commit, store.after_commit)
                            self.touch(r["id"], r["system"], gone=True)
                        elif noted[kind] == CHANGES_MAX + 1:
                            # a big clear-out: the pages ask afresh; of another system's rows: only the readers who may
                            # see them (that reset is theirs, so how many went is never told to anyone else)
                            self.touch_reset() if kind else self.touch("reset", r["system"])
                after = looked[-1]["start"]
                if len(looked) < self.PRUNE_BATCH:
                    break
                if pause_s:
                    time.sleep(pause_s)
        self._trim_changes()
        return n

    def kept_for_events(self, ids: list[str], sure: bool = False) -> set[str]:
        """Of these clip ids, the ones whose audio is a record (the hub's audio retention, #251): on a CAD event
        (radio_links, any why but an unconfirmed mention / fireground one, #311), with an alarm, or with the emergency button or an emergency window's keep;
        or hand-corrected (corrections_kept: the training set's audio), or a noted intel event's (NOTED).
        sure: read on the store's own connection, so a write under way is waited for (a few ids, just before a delete)."""
        out: set[str] = set()
        look = self.store.q if sure else self.store.look
        alarms = bool(look("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'alarms'"))    # (a CAD without it yet)
        fixed = self.corrections_kept()
        # read once, not per 500 ids: with thousands of notes that was most of a pass (7 of 10 s measured)
        noted = {r["value"] for r in look(NOTED)} if self.noted_kept() else set()
        for k in range(0, len(ids), 500):
            chunk = list(ids[k:k + 500])
            marks = ",".join("?" * len(chunk))
            sql = (f"SELECT l.traffic_id AS id FROM radio_links l WHERE l.traffic_id IN ({marks}) AND {SURE_LINK} "
                   f"UNION SELECT id FROM radio_traffic WHERE id IN ({marks}) AND (emergency = 1 OR kept != '')")
            out.update(r["id"] for r in look(sql, chunk * 2))
            if fixed:
                out.update(r["id"] for r in look(
                    f"SELECT traffic_id AS id FROM stt_corrections WHERE traffic_id IN ({marks})", chunk))
            out.update(noted.intersection(chunk))
            if alarms:
                out.update(r["id"] for r in look(f"SELECT traffic_id AS id FROM alarms WHERE traffic_id IN ({marks})", chunk))
        return out

    def retag_pages(self, match, is_ours) -> int:
        """Every page row's tone pairs matched again (#80: a pair named from one row is named on them all,
        older unknown rows included). match(a_hz, b_hz) -> names, is_ours(names) -> bool. Rows changed."""
        n = 0
        with self.store.tx() as db:
            for r in db.execute("SELECT id, tones FROM radio_traffic WHERE tones != ''").fetchall():
                try:
                    tones = json.loads(r["tones"])
                except (TypeError, ValueError):
                    continue
                new = []
                for t in tones:
                    names = list(match(float(t.get("a_hz") or 0), t.get("b_hz")))
                    new.append(dict(t, names=names, ours=bool(is_ours(names))))
                if new != tones:
                    db.execute("UPDATE radio_traffic SET tones = ?, updated_at = ? WHERE id = ?", (json.dumps(new), self.clock(), r["id"]))
                    self.touch(r["id"])
                    n += 1
        if n:
            self.rev += 1
            self.store.rev += 1
        return n

    # -- reading --------------------------------------------------------------------------------

    def for_incidents(self, ids: list[int], limit: int = 200) -> dict[int, list[dict]]:
        """Each event's radio traffic, newest first, each with every event it is on (events)."""
        out: dict[int, list[dict]] = {i: [] for i in ids}
        if not ids:
            return out
        rows = self.store.q(f"SELECT t.*, l.incident_id, l.why, l.unit AS link_unit, EXISTS (SELECT 1 FROM radio_link_kept k "
                            f"WHERE k.traffic_id = l.traffic_id AND k.incident_id = l.incident_id) AS link_kept FROM radio_links l "
                            f"JOIN radio_traffic t ON t.id = l.traffic_id WHERE l.incident_id IN ({','.join('?' * len(ids))}) "
                            + ("" if self._sees_context() else f"AND t.system IN {sources.OURS_SQL} ")
                            + "ORDER BY t.start DESC" + (" LIMIT ?" if len(ids) == 1 else ""),
                            [*ids, limit] if len(ids) == 1 else ids)      # (one event: no row past the limit is read)
        for r in rows:
            lst = out[r.pop("incident_id")]
            if len(lst) < limit:
                lst.append(_tones(r, self.paging, self.names_ours))
        shown = [r for lst in out.values() for r in lst]
        ev = self.events_of(list({r["id"] for r in shown}))
        for r in shown:
            r["events"] = ev.get(r["id"], [])
        with_alarms(self.store, shown)
        self._display(shown)
        if self.atc is not None:
            self.atc(shown)
        if self.fix is not None:
            self.fix(shown)
        return out

    def page_rows(self, ids: list[int]) -> list[dict]:
        """The page clips on these events, oldest first, each with its incident_id and the link's why, behind the same
        context gate and with the words as the console shows them (the app's list of a call's pages, #1271). Whatever
        the why: a page whose words name an open event's address is linked "mention" before it is processed, and stays
        so (link_pages). Another department's page is here only as a page or a person put it on."""
        if not ids:
            return []
        paging = sorted(self.paging)
        rows = self.store.q(f"SELECT t.*, l.incident_id, l.why FROM radio_links l CROSS JOIN radio_traffic t "   # (from the
                            f"ON t.id = l.traffic_id WHERE l.incident_id IN ({','.join('?' * len(ids))}) "     # links)
                            f"AND (l.why = 'page' OR t.tones != '' OR t.channel IN ({','.join('?' * len(paging))})) "
                            + ("" if self._sees_context() else f"AND t.system IN {sources.OURS_SQL} ")
                            + "ORDER BY t.start, t.id", [*ids, *paging])
        rows = [_tones(r, self.paging, self.names_ours) for r in rows]
        rows = [r for r in rows if r["why"] in ("page", "manual") or r["page"] not in ("", "other")]
        self._display(rows)
        if self.fix is not None:
            self.fix(rows)
        return rows

    def row(self, tid: str) -> dict | None:
        """One row of the radio log: what says which channel a clip is (the app's clip download, #564)."""
        return self.store.one("SELECT id, source, system, talkgroup, channel FROM radio_traffic WHERE id = ?", (tid,))

    def on_source(self, source: str, limit: int, since: float | None = None) -> list[dict]:
        """One source's newest rows, newest first, shown as on a call (for_incidents). The caller has checked that the
        reader may hear the source."""
        rows = self.store.q("SELECT t.* FROM radio_traffic t WHERE t.source = ? AND t.start > ? "
                            "ORDER BY t.start DESC LIMIT ?", (source, since or 0.0, max(1, int(limit))))
        rows = [_tones(r, self.paging, self.names_ours) for r in rows]
        with_alarms(self.store, rows)
        self._display(rows)
        if self.atc is not None:
            self.atc(rows)
        if self.fix is not None:
            self.fix(rows)
        return rows

    def newest(self, since: float, limit: int) -> list[dict]:
        """The rows keyed after `since`, newest first: what a phone's listen may name as recordings (#1394). On
        radio_traffic_start."""
        return self.store.q("SELECT t.id, t.source, t.system, t.talkgroup, t.channel, t.start, t.end, t.emergency, "
                            "t.talker, t.radio_id, t.rig FROM radio_traffic t WHERE t.start > ? ORDER BY t.start DESC LIMIT ?", (since, limit))

    def events_of(self, tids: list[str]) -> dict[str, list[dict]]:
        return events_of(self.store, tids)

    def query(self, unit: str = "", channel: str = "", event: str = "", pcfd: list[str] | None = None,
              since: float | None = None, until: float | None = None, limit: int = 300, kind: str = "",
              text: str = "", emergency: bool = False) -> list[dict]:
        """The CAD's Radio view: newest first, with the event numbers each transmission is linked to, and
        (kind '' or 'notes') the event notes tagged with a unit ("E63 stated that ..."), as kind 'note'
        rows on channel "Notes". pcfd: only these rigs (PCFD's own units). text: every word in the
        transcript / note (any case). emergency: only transmissions with the emergency button or an alarm
        (a mayday heard) on them, no notes."""
        limit = max(1, min(int(limit), MAX_ROWS))
        words = [w.lower() for w in text.split()][:8]
        notes = (self._notes(unit, event, pcfd, since, until, limit, words)
                 if kind in ("", "notes") and channel in ("", NOTES) and not emergency else [])
        radio = (self._radio(unit, channel, event, pcfd, since, until, limit, words, emergency)
                 if kind in ("", "radio") and channel != NOTES else [])
        return sorted(radio + notes, key=lambda r: -r["start"])[:limit]

    def _notes(self, unit, event, pcfd, since, until, limit, words=()) -> list[dict]:
        where, args = ["e.kind = 'note'", "e.units != ''"], []
        for w in words:
            _word_where(where, args, "e.text", w)
        if unit:
            units = [unit] if isinstance(unit, str) else list(unit)
            where.append("(" + " OR ".join(["(',' || e.units || ',') LIKE ?"] * len(units)) + ")")
            args += [f"%,{u},%" for u in units]
        if event:
            where.append("(i.number = ? OR CAST(i.id AS TEXT) = ?)")
            args += [event, event]
        if pcfd is not None:
            if not pcfd:
                return []
            where.append("(" + " OR ".join(["(',' || e.units || ',') LIKE ?"] * len(pcfd)) + ")")
            args += [f"%,{u},%" for u in pcfd]
        if since is not None:
            where.append("e.at >= ?")
            args.append(since)
        if until is not None:
            where.append("e.at <= ?")
            args.append(until)
        rows = self.store.q("SELECT e.id, e.at, e.text, e.operator, e.units, e.label, i.id AS iid, i.number, i.type, i.subtype, i.address "
                            "FROM events e JOIN incidents i ON i.id = e.incident_id WHERE " + " AND ".join(where)
                            + " ORDER BY e.at DESC LIMIT ?", (*args, limit))
        return [{"kind": "note", "id": f"note-{r['id']}", "start": r["at"], "end": r["at"], "channel": NOTES,
                 "talkgroup": None, "talker": r["operator"], "radio_id": "", "rig": r["units"].replace(",", ", "),
                 "dispatcher": 0, "text": r["text"], "status": "done", "operator": r["operator"],
                 "label": r["label"] or "",                          # after close: not a live note (store.AFTER_CLOSE)
                 "events": [{"id": r["iid"], "number": r["number"], "type": r["type"], "subtype": r["subtype"],
                             "address": r["address"], "why": "note", "unit": r["units"]}]} for r in rows]

    def split(self, main_tgs, not_main=(), ours_other=(), unit: str = "", channel: str = "", event: str = "", pcfd: list[str] | None = None,
              since: float | None = None, until: float | None = None, main_limit: int = MAIN_LIMIT, limit: int = OTHER_LIMIT,
              kind: str = "", text: str = "", emergency: bool = False) -> tuple[list[dict], list[dict]]:
        """The Radio view's two sections, each its own newest N with the same filters (#241: on a busy evening the
        other talkgroups filled the shared newest 300 and Main showed None): (main, other), newest first.
        Main: the FM channels (no talkgroup) but not_main (the airband, #233), the talkgroups in main_tgs and the
        notes, at most main_limit; Other: every other transmission, at most limit. Main asks once per talkgroup
        (and once for the FM channels) on radio_traffic_tg_start, so a quiet Main is found under any volume of
        other traffic; Other walks radio_traffic_start (or radio_traffic_channel_start, one channel asked)."""
        main_limit = max(1, min(int(main_limit), MAX_ROWS))
        limit = max(1, min(int(limit), MAX_ROWS))
        words = [w.lower() for w in text.split()][:8]
        main_tgs, not_main = sorted({int(t) for t in main_tgs}), tuple(dict.fromkeys(not_main))
        ours_other = sorted({(str(s), int(t)) for s, t in ours_other})
        notes = (self._notes(unit, event, pcfd, since, until, main_limit, words)
                 if kind in ("", "notes") and channel in ("", NOTES) and not emergency else [])
        main, other = [], []
        w = self._radio_where(unit, channel, event, pcfd, since, until, words, emergency) \
            if kind in ("", "radio") and channel != NOTES else None
        if w is not None:
            where, args = w
            fm = "t.talkgroup IS NULL" + (f" AND t.channel NOT IN ({','.join('?' * len(not_main))})" if not_main else "")
            county = f"+t.system IN ('', '{sources.COUNTY}')"      # (as view=ours will: never another system's number)
            for cond, extra in ([(fm, list(not_main))] + [(f"t.talkgroup = ? AND {county}", [tg]) for tg in main_tgs]
                                + [("t.talkgroup = ? AND t.system = ?", [tg, sy]) for sy, tg in ours_other]):
                main += self._fetch(where + [cond], args + extra, main_limit)
            # +t.talkgroup: no index on it, so the newest-first walk stays on the start (or channel) index; never NULL
            # inside the NOT (NULL IN (...) is NULL, and NOT NULL would drop an airband row from both sections)
            mine = "+t.talkgroup IS NULL" + (f" AND +t.channel NOT IN ({','.join('?' * len(not_main))})" if not_main else "")
            if main_tgs:
                mine = (f"({mine}) OR (+t.talkgroup IS NOT NULL AND +t.talkgroup IN ({','.join('?' * len(main_tgs))}) "
                        f"AND {county})")
            extra_args = list(not_main) + main_tgs
            for sy, tg in ours_other:
                mine += " OR (+t.talkgroup = ? AND +t.system = ?)"
                extra_args += [tg, sy]
            other = self._fetch(where + [f"NOT ({mine})"], args + extra_args, limit)
        main = sorted(main, key=lambda r: -r["start"])[:main_limit]
        self._decorate(main + other)
        main = sorted(main + notes, key=lambda r: -r["start"])[:main_limit]
        return main, other

    # ---- the Radio page's views (#415): one page of one filter, older pages by a keyset, changes by a cursor --------

    def _ours_branches(self, main_tgs, not_main, ours_other=()) -> list[tuple[str, list]]:
        """"Our calls" as index walks (as split()'s Main, #241): the analog channels but the airband, and each talkgroup
        marked Main, the county system's, and each (system, talkgroup) of another system's with Main on (its own Our-calls
        switch: a talkgroup number alone is never read, #409)."""
        fm = "t.talkgroup IS NULL" + (f" AND t.channel NOT IN ({','.join('?' * len(not_main))})" if not_main else "")
        return [(fm, list(not_main))] + [("t.talkgroup = ? AND t.system IN ('', ?)", [int(tg), sources.COUNTY])
                                         for tg in main_tgs] + [("t.talkgroup = ? AND t.system = ?", [int(tg), str(sy)])
                                                                for sy, tg in ours_other]

    # ---- the change log (radio_changes): told after the write, never part of it ----------------------------------

    def _open_changes(self) -> None:
        """The change log at the start: made, or made again when it is an older shape. An earlier build's triggers are
        taken off. Failing: no log, no harm."""
        db = self.store.db
        self.store.after_commit, self.store.after_rollback, self.store.touch = self.flush_changes, self._forget_changes, self.touch
        with self.store.lock:
            try:
                for name in OLD_CHANGE_TRIGGERS:
                    db.execute(f"DROP TRIGGER IF EXISTS {name}")
                cols = {r[1] for r in db.execute("PRAGMA table_info(radio_changes)")}
                if cols and not {"seq", "traffic_id", "system", "gone"} <= cols:
                    db.execute("DROP TABLE radio_changes")
                elif cols and "oseq" not in cols:
                    # the shape before oseq: the column added (its entries: NULL, nobody's but a reader's who may see
                    # everything), seq kept as it was so it only ever grows. Once; a start after writes nothing. Its
                    # index is partial (only entries with an oseq): adding it to a full log writes next to nothing.
                    db.execute("ALTER TABLE radio_changes ADD COLUMN oseq INTEGER")
                db.executescript(CHANGES_SCHEMA)            # (nothing is written here: a start leaves the database as it was)
                # A cursor from before this start: told to reload (what ran at the start, and any entry an earlier run
                # couldn't write, are not in the log): it names another run (cursor()). Read only.
                top = db.execute(TOPS).fetchone()
                self.changes_floor, self.changes_floor_o = int(top[0] or 0), int(top[1] or 0)
                self.changes_broken = False
            except Exception as e:  # noqa: BLE001 - the radio log itself is what matters
                self._changes_off(f"could not be made ({errkind(e)})")

    def _changes_off(self, why: str) -> None:
        self.changes_broken = True
        self._retry_at = time.monotonic() + CHANGES_RETRY_S
        if not self._said_broken:
            self._said_broken = True
            try:
                self.log(f"CAD: the Radio page's change log is off ({why}); pages ask afresh instead. Nothing of the radio "
                         "log is lost")
            except Exception:  # noqa: BLE001
                pass

    def touch(self, tid, system: str | None = None, gone: bool = False) -> None:
        """A row of the Radio page changed in the transaction now open: remembered, and written to the change log once
        that transaction has committed (flush_changes; dropped if it is rolled back). system: only for a row this
        writer deleted (it can't be read afterwards). Never raises."""
        try:
            self._pending.append((str(tid), system, bool(gone)))
        except Exception:  # noqa: BLE001
            pass

    def touch_reset(self) -> None:
        """Many rows changed at once, or which ones isn't known: every page asks afresh (one entry, and the floor)."""
        self.touch("reset", None)

    def note_change(self, tid, system: str | None = None, gone: bool = False) -> None:
        """touch() for a writer outside the store's tx(): written now, unless a transaction is open (then with it)."""
        self.touch(tid, system, gone)
        try:
            if not self.store.db.in_transaction:
                self.flush_changes()
        except Exception:  # noqa: BLE001
            pass

    def cursor(self, n: int, sees: bool) -> str:
        """A page's change cursor: which sequence it counts in (s: seq, a reader who may see everything; o: oseq), the
        entry, and this run (a cursor from before a start names another and is told to reload)."""
        return f"{'s' if sees else 'o'}{int(n)}-{self._run}"

    def _read_cursor(self, token, sees: bool) -> int | None:
        """The entry of a cursor this reader may be answered from; None: not one (another sequence or run, garbled)."""
        m = CURSOR.fullmatch(str(token or "").strip())
        if m is None or m["kind"] != ("s" if sees else "o") or m["run"] != self._run:
            return None
        return int(m["n"])

    def _forget_changes(self) -> None:
        self._pending, self._quiet = [], False

    def quiet(self) -> None:
        """The transaction now open writes only another P25 system's data (no row of ours, no incident): once
        committed it doesn't move the rev of a reader who may not see that system (rev_for). Never raises."""
        self._quiet = True

    @staticmethod
    def _everyones(tid: str, system) -> bool:
        """A change every reader may know of: ours, a note, a reset (not another P25 system's, nor an unknown one's)."""
        return (tid == "reset" and system is None) or (system is not None and system in sources.OURS_SYSTEMS)

    def flush_changes(self) -> None:
        """The change notes of the transaction just committed, written to the log: its own statements, after the fact.
        Any failure is caught here: the log is marked broken (readers reload) and tried again in CHANGES_RETRY_S.
        Nothing is raised and no write is repeated: what the notes are about is already stored."""
        notes, self._pending = self._pending, []
        quiet, self._quiet = self._quiet, False
        if not notes:
            try:
                tc = self.store.db.total_changes
                if not quiet and tc != self._tc:
                    # a write with no row of the Radio page (an incident, a unit, a setting): a row's event, status or
                    # address may have changed, so every reader's rev moves; nothing written, or another system's own
                    # data alone (quiet): not
                    self.ours_rev += 1
                self._tc = tc
            except Exception:  # noqa: BLE001
                pass
            return
        rows: list = []
        n_def = 0
        try:
            db = self.store.db
            with self.store.lock:
                rows = []
                for tid, system, gone in dict.fromkeys(notes):
                    if system is None and tid != "reset" and not tid.startswith("note-"):
                        r = db.execute("SELECT system FROM radio_traffic WHERE id = ?", (tid,)).fetchone()
                        system = r[0] if r is not None else None
                    elif tid.startswith("note-"):
                        system = ""
                    rows.append((tid, system, int(gone)))
                # a change every reader may know of (not another P25 system's alone): rev_for
                if any(self._everyones(tid, system) for tid, system, _ in rows):
                    self.ours_rev += 1
                rows = [(tid, system, gone, int(self._everyones(tid, system))) for tid, system, gone in rows]
                n_def = len(self._deferred)
                rows = self._deferred + rows                 # (earlier ones that met a locked file, in order)
                if self.changes_broken and time.monotonic() < self._retry_at:
                    return
                try:
                    self._write_log(db, rows, n_def)
                    if n_def:
                        self._tell_late()
                except Exception as e:  # noqa: BLE001 - never the writer's problem
                    # (still under the store's lock: the timer's write shares _deferred, one at a time, no row lost)
                    if not self._defer(rows, e):
                        self._deferred, self._defer_since = [], 0.0
                        self._changes_off(f"an entry could not be written ({errkind(e)})")
        except Exception as e:  # noqa: BLE001 - never the writer's problem (the reads before the write)
            self._changes_off(f"an entry could not be written ({errkind(e)})")
        finally:
            try:
                self._tc = self.store.db.total_changes      # this transaction's (and the log's own) writes: told of
            except Exception:  # noqa: BLE001
                pass

    def _write_log(self, db, rows, n_def: int = 0) -> None:
        """rows (deferred ones first) into the change log: with the caller's own transaction when one is open, else in
        its own, short (CHANGES_BUSY_MS). Under the store's lock. rows: the first n_def are the deferred ones (the head of
        self._deferred) and only those are dropped from it afterwards. Raises what the write raises."""
        if db.in_transaction:                   # (never from tx(); a caller's own transaction: with it)
            db.executemany(INSERT_CHANGE, rows)
        else:
            # Another process holding the write lock: give up at once (CHANGES_BUSY_MS, not the connection's
            # 5 s): the writer's thread, and the store's lock it holds, are never kept waiting for the log
            with self._quick(db):
                db.execute("BEGIN IMMEDIATE")
                try:
                    db.executemany(INSERT_CHANGE, rows)
                    top, top_o = db.execute(TOPS).fetchone()
                    db.execute("COMMIT")
                except BaseException:
                    try:
                        db.execute("ROLLBACK")
                    except Exception:  # noqa: BLE001
                        pass
                    raise
            if self.changes_broken or any(r[0] == "reset" for r in rows):
                # written again after a gap, or a reset: what was missed can't be told: older cursors reload
                # (in oseq only for a gap or every reader's reset: another system's is not the others' to know)
                self.changes_floor = int(top or 0)
                if self.changes_broken or any(r[0] == "reset" and r[3] for r in rows):
                    self.changes_floor_o = int(top_o or 0)
                self.changes_broken = self._said_broken = False
        if n_def:                                       # what had met a locked file is in now (both ways): once
            self.store.state_rev += 1                   # (and no commit says so: _tell_late)
            if any(r[3] for r in rows[:n_def]):
                self.ours_rev += 1                     # (readers see what landed late)
            self._deferred = self._deferred[n_def:]
            if not self._deferred:
                self._defer_since = 0.0

    def _flush_deferred(self) -> None:
        """Entries kept for a locked file (_defer), written now: on a timer, not only with the next flush that has notes.
        Never inside a transaction, never raises."""
        try:
            with self.store.lock:
                db = self.store.db
                if not self._deferred or db.in_transaction or not self.store.may_write():
                    return
                rows = list(self._deferred)
                try:
                    self._write_log(db, rows, len(rows))
                except Exception as e:  # noqa: BLE001
                    if not self._defer(rows, e):
                        self._deferred, self._defer_since = [], 0.0
                        self._changes_off(f"an entry could not be written ({errkind(e)})")
                    return
            self._tell_late()                           # outside the lock: the write is in whatever a listener does
        except Exception:  # noqa: BLE001
            pass

    def _tell_late(self) -> None:
        """Entries written late (deferred): the commit they are about poked the listeners before they were in, so they
        are poked again (the app's change log hashes what these entries say moved)."""
        for fn in self.store.commit_listeners:
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass

    def _schedule_deferred(self) -> None:
        t0 = self._defer_timer
        if t0 is not None and t0.is_alive() and t0 is not threading.current_thread():
            return                                       # (one pending; the timer's own run schedules the next)
        t = threading.Timer(CHANGES_DEFER_EVERY_S, self._flush_deferred)
        t.daemon = True
        self._defer_timer = t
        t.start()

    def _defer(self, rows, e: BaseException) -> bool:
        """A write that met another process's lock is no fault of the log: its entries are kept and written with the
        next flush (the writer is never kept waiting); only a lock held for CHANGES_DEFER_S, a pile over
        CHANGES_DEFER_MAX or any other error turns the log off. True: kept."""
        if not (isinstance(e, sqlite3.OperationalError) and any(w in str(e).lower() for w in ("locked", "busy"))):
            return False
        now = time.monotonic()
        if not self._deferred:
            self._defer_since = now
        if not rows or any(len(r) != 4 for r in rows) or now - self._defer_since > CHANGES_DEFER_S or len(rows) > CHANGES_DEFER_MAX:
            return False
        self._deferred = list(rows)
        self._schedule_deferred()
        return True

    @staticmethod
    @contextmanager
    def _quick(db):
        """The connection's busy timeout held to CHANGES_BUSY_MS for the change log's own statements, then put back."""
        was = db.execute("PRAGMA busy_timeout").fetchone()[0]
        db.execute(f"PRAGMA busy_timeout = {CHANGES_BUSY_MS}")
        try:
            yield
        finally:
            db.execute(f"PRAGMA busy_timeout = {int(was)}")

    def _trim_changes(self, kind: bool | None = None) -> None:
        """The change log held near its newest CHANGES_KEPT entries of each kind, every CHANGES_TRIM_EVERY transmissions
        of that kind logged and after a prune (never at the start: a start writes nothing). Every reader's entries by
        their own oseq, another system's by seq: how much of one is kept, and when it is trimmed, never depends on the
        other's volume. kind: True every reader's, False another system's, None both. Its own statements, after the
        write; a failure is only a longer log."""
        try:
            with self.store.lock:
                db = self.store.db
                if not db.in_transaction:
                    with self._quick(db):
                        cut = None if kind is False else db.execute(
                            "SELECT seq, oseq FROM radio_changes WHERE oseq <= (SELECT MAX(oseq) FROM radio_changes WHERE oseq IS NOT NULL) - ? "
                            "ORDER BY oseq DESC LIMIT 1", (CHANGES_KEPT,)).fetchone()
                        if cut is not None:
                            db.execute("DELETE FROM radio_changes WHERE oseq <= ?", (cut[1],))
                            self._trimmed, self._trimmed_o = max(self._trimmed, int(cut[0])), max(self._trimmed_o, int(cut[1]))
                        cut = None if kind is True else db.execute(
                            "SELECT seq FROM radio_changes WHERE oseq IS NULL ORDER BY seq DESC LIMIT 1 OFFSET ?",
                            (CHANGES_KEPT,)).fetchone()
                        if cut is not None:
                            db.execute("DELETE FROM radio_changes WHERE oseq IS NULL AND seq <= ?", (cut[0],))
                            self._trimmed = max(self._trimmed, int(cut[0]))
                        self._tc = db.total_changes            # the log's own writes: no reader's rev moves for them
        except Exception:  # noqa: BLE001
            pass

    def rev_for(self, sees: bool | None = None) -> str:
        """The radio log's rev as this reader may know it (GET /api/cad/comms's rev and the state's comms_rev: the page
        asks again when it moves). One who may see everything: the log's and the store's own counters. One who may not
        see another P25 system's traffic: a count of the changes they may know of (every writer notes its change, with
        its row's system: flush_changes, whether or not the change log itself can be written), so that system's
        activity never moves it."""
        if self._sees_context() if sees is None else sees:
            return f"{self.rev}.{self.store.rev}"
        return f"o{self.ours_rev}"

    def page(self, main_tgs, not_main=(), *, ours_other=(), view: str = "", system: str = "", group: str = "", source=(),
             service: str = "", tier: str = "", dept: str = "", safety: bool = False, mute=(),
             before: tuple[float, str] | None = None, changed: str | None = None, at: float | None = None,
             limit: int = PAGE, unit: str = "", channel: str = "", event: str = "", pcfd: list[str] | None = None,
             since: float | None = None, until: float | None = None, kind: str = "", text: str = "",
             emergency: bool = False, context: bool | None = None, linked: bool = False) -> dict:
        """One page of the radio log for the Radio page (#415), newest first: {rows, older, newer, next, cursor, reload,
        gone}.

        view: ours | police | ems | transit | air | all ("" = all). system / group / service / tier / dept: the row's
        own (sizeup/sourcekeys.py). source: only these sources (keys; past BRANCH_MAX one walk of the start index with
        the keys as a condition). unit: a unit, or a list (any of them). linked: only rows on an incident. safety: only scene-safety rows. mute: sources left
        out (not with source=): never one of Our calls, and never a row with the emergency button or an alarm. The
        older filters (unit, channel, event, pcfd, since, until, kind, text, emergency) as in query().
        context: whether the reader may see another system's traffic (None: #419's gate, _sees_context). False:
        those rows don't exist for this answer (left out in the SQL itself, before any search of the words).

        before (start, id): the rows older than that one (the keyset: `next` of the page before). at: a page around that
        time (half newer, half older). older / newer: there are more that way.
        changed: only what changed since that cursor (a page's `cursor`): rows new or whose transcript, alternative
        text, links, kept mark or alarm changed (radio_changes: every writer notes its change, Comms.touch), whatever their
        age; gone: the ids that were deleted or no longer match; reload: too many changed, a note changed, or the cursor
        is older than what is kept, from before this start, or not one this reader was given: ask afresh. A reader who
        may not see another system's traffic is given, and judged by, cursors in oseq (every reader's own sequence):
        no answer to any cursor of theirs depends on that system's traffic.

        Every view walks an index: ours one walk per channel kind and Main talkgroup (radio_traffic_tg_start), a service
        radio_traffic_service_start, a source radio_traffic_source_start (a group or a tier: its sources, resolved
        first), a system radio_traffic_system_start, a department radio_traffic_dept_start, safety its partial index;
        changes are looked up by id. Notes tagged with a unit ride with ours and all, as in Main."""
        limit = max(1, min(int(limit), PAGE_MAX))
        words = [w.lower() for w in text.split()][:8]
        main_tgs, not_main = sorted({int(t) for t in main_tgs}), tuple(dict.fromkeys(not_main))
        ours_other = sorted({(str(s), int(t)) for s, t in ours_other})
        srcs = list(dict.fromkeys(str(x) for x in source if x))[:SOURCES_MAX]
        muted = [] if srcs else list(dict.fromkeys(str(x) for x in mute if x))[:MUTE_MAX]
        sees = self._sees_context() if context is None else bool(context)
        # a cursor below the floor (this start, a gap) or below an entry trimmed since: told to reload. A reader who may
        # not see another system's traffic: all in oseq, every reader's own entries (that system's activity moves none)
        floor = max(self.changes_floor, self._trimmed) if sees else max(self.changes_floor_o, self._trimmed_o)
        try:
            hi = 0 if self.changes_broken else int(
                (self.store.one("SELECT MAX(seq) AS hi FROM radio_changes" if sees else
                                "SELECT MAX(oseq) AS hi FROM radio_changes WHERE oseq IS NOT NULL") or {}).get("hi") or 0)
        except sqlite3.Error:
            hi = 0
        cursor = hi
        narrowed = bool(srcs or system or group or service or tier or dept or safety or view in SERVICE_VIEWS)
        out = {"rows": [], "older": False, "newer": False, "next": "", "cursor": self.cursor(cursor, sees), "reload": False,
               "gone": []}

        cond, args = [], []
        if not sees:
            cond.append(f"+t.system IN {sources.OURS_SQL}")
            # Nothing is walked for rows this reader can't have: another system's sources are dropped before any SQL,
            # and a system, view or service with no source of ours answers at once, a department is walked along our
            # sources (no index walk over the hidden rows, whose number would show in how long it takes)
            if system and sources.is_context({"system": system}):
                return out
            seen = [r for r in self.sources_seen() if not sources.is_context(r)]
            srcs = [k for k in srcs if not sources.is_context({"system": (sources.parse(k) or ("", 0))[0]})]
            if source and not srcs:
                return out
            svc = service or (view if view in SERVICE_VIEWS else "")
            if svc and not srcs and not (group or tier):
                theirs = [r["source"] for r in seen if r["service"] == svc and (not system or r["system"] == system)]
                if not theirs:
                    return out
                if len(theirs) <= BRANCH_MAX:
                    srcs = theirs
            if dept and not srcs and not (group or tier):
                # a department is a row's own, not a source's: walked along our sources only (radio_traffic_dept_start
                # would walk another system's rows of that department too)
                mine_d = [r["source"] for r in seen if not system or r["system"] == system]
                if not mine_d:
                    return out
                if len(mine_d) <= BRANCH_MAX:
                    srcs = mine_d
        for col, val in (("t.system", system), ("t.service", view if view in SERVICE_VIEWS else ""), ("t.service", service)):
            if val:
                cond.append(f"{col} = ?")
                args.append(val)
        if dept:
            # as radio_traffic_dept_start is declared; walked by source instead for a reader who may not see another
            # system (+: not that index)
            cond.append("t.dept != '' AND t.dept = ?" if sees else "+t.dept != '' AND +t.dept = ?")
            args.append(dept)
        ours = self._ours_branches(main_tgs, not_main, ours_other)
        ours_sql = "(" + " OR ".join(f"({c})" for c, _ in ours) + ")"
        ours_args = [a for _, extra in ours for a in extra]
        if group or tier:
            # A group and a tier are a source's own: its sources first (one row each, per rev), then one index walk per
            # source. None: nothing can match, and nothing is read.
            mine = [r["source"] for r in (self.sources_seen() if sees else seen)
                    if (not group or r["group"] == group) and (not tier or r["tier"] == tier)
                    and (not srcs or r["source"] in srcs)]
            if not mine:
                return out
            if len(mine) <= BRANCH_MAX:
                srcs = mine
            for col, val in (('t."group"', group), ("t.tier", tier)):
                if val:
                    cond.append(f"+{col} = ?")
                    args.append(val)
        if muted:
            # a muted source's rows are left out, but never one of Our calls, never a fire channel of ours (fire
            # channels can't be muted) and never an emergency (#128)
            keep = ["+t.emergency = 1", ours_sql, f"(+t.service = 'fire' AND +t.system IN {sources.OURS_SQL})"] + (["t.id IN (SELECT traffic_id FROM alarms)"] if has_alarms(self.store) else [])
            cond.append(f"(+t.source NOT IN ({','.join('?' * len(muted))}) OR " + " OR ".join(keep) + ")")
            args += muted + ours_args
        if linked:                                     # only rows on an incident (a note always is)
            cond.append("t.id IN (SELECT traffic_id FROM radio_links)")
        hint = ""
        if safety:
            # few rows: from the safety index, the view and the sources as plain conditions on them
            hint = " INDEXED BY radio_traffic_safety"
            cond.append(SAFETY_WHERE)
            if srcs:
                cond.append(f"+t.source IN ({','.join('?' * len(srcs))})")
                args += srcs
            if view == "ours":
                cond.append(ours_sql.replace("t.talkgroup", "+t.talkgroup"))
                args += ours_args
            branches = [("1", [])]
        elif srcs and len(srcs) > BRANCH_MAX:
            # a view resolved to many sources: one walk along the start index, the keys a plain condition
            cond.append(f"+t.source IN ({','.join('?' * len(srcs))})")
            args += srcs
            branches = [("1", [])]
            if view == "ours":
                cond.append(ours_sql)
                args += ours_args
        elif srcs:
            branches = [("t.source = ?", [k]) for k in srcs]
            if view == "ours":
                cond.append(ours_sql)
                args += ours_args
        elif view == "ours":
            branches = ours
        else:
            branches = [("1", [])]

        w = self._radio_where(unit, channel, event, pcfd, since, until, words, emergency) \
            if kind in ("", "radio") and channel != NOTES else None
        notes_ok = kind in ("", "notes") and channel in ("", NOTES) and not emergency and not narrowed
        radio: list[dict] = []
        if changed is not None:
            changed = self._read_cursor(changed, sees)
            if changed is None or self.changes_broken or changed > hi or changed < floor:
                # not a cursor this reader was given in this run (another sequence, another start, another database),
                # no log now, a gap, or older than is kept
                return {**out, "reload": True}
            # Another system's changes are not this reader's to know of: not as rows, not as `gone`, not in the count
            # (nor an id with any entry of another system's, or of none: radio_changes_id)
            ours = sources.OURS_SQL
            key = "c.seq" if sees else "c.oseq"
            mine = "" if sees else (
                f" AND NOT EXISTS (SELECT 1 FROM radio_changes x WHERE x.traffic_id = c.traffic_id "
                f"AND x.traffic_id != 'reset' AND x.oseq IS NULL) AND NOT EXISTS (SELECT 1 FROM radio_traffic t "
                f"WHERE t.id = c.traffic_id AND t.system NOT IN {ours})")
            ids = [r["traffic_id"] for r in self.store.q(
                f"SELECT DISTINCT c.traffic_id FROM radio_changes c WHERE {key} > ? AND {key} <= ?{mine} LIMIT ?",
                (changed, hi, CHANGES_MAX + 1))]
            if "reset" in ids:
                return {**out, "reload": True}
            if len(ids) > CHANGES_MAX or (notes_ok and any(i.startswith("note-") for i in ids)):
                return {**out, "reload": True}
            ids = [i for i in ids if not i.startswith("note-")]
            if ids and w is not None:
                any_branch = "(" + " OR ".join(f"({c})" for c, _ in branches) + ")"
                radio = self.store.q(
                    # CROSS JOIN: the ids first, each row by its key, whatever index the view's own conditions offer
                    "SELECT t.*, 'radio' AS kind FROM json_each(?) j CROSS JOIN radio_traffic t ON t.id = j.value WHERE "
                    + " AND ".join(f"({x})" for x in w[0] + cond + [any_branch]),
                    (json.dumps(ids), *w[1], *args, *[a for _, extra in branches for a in extra]))
            have = {r["id"] for r in radio}
            out["gone"] = [i for i in ids if i not in have]      # deleted, or no longer what was asked: off the page
        elif w is not None:
            where, wargs = w[0] + cond, w[1] + args
            if at is not None:
                half = max(1, limit // 2)
                new = self._walk(branches, where + ["t.start >= ?"], wargs + [float(at)], half + 1, asc=True, hint=hint)
                old = self._walk(branches, where + ["t.start < ?"], wargs + [float(at)], limit - half + 1, hint=hint)
                out["newer"], out["older"] = len(new) > half, len(old) > limit - half
                radio = new[:half] + old[:limit - half]
            else:
                if before is not None:
                    where = where + ["(t.start < ? OR (t.start = ? AND t.id < ?))"]
                    wargs = wargs + [float(before[0]), float(before[0]), str(before[1])]
                radio = self._walk(branches, where, wargs, limit + 1, hint=hint)
                out["older"] = len(radio) > limit
                radio = radio[:limit]
        notes: list[dict] = []
        if notes_ok and changed is None:
            lo, hi = since, until
            if at is not None and radio:
                lo, hi = max(lo or 0.0, min(r["start"] for r in radio)), min(hi or 1e18, max(r["start"] for r in radio))
            elif before is not None:
                hi = min(hi or 1e18, float(before[0]) - 1e-6)
            notes = self._notes(unit, event, pcfd, lo, hi, limit + 1, words)
            if at is None:
                out["older"] = out["older"] or len(notes) > limit
                notes = notes[:limit]
        self._decorate(radio)
        mains, others_ours = set(main_tgs), set(ours_other)
        for r in radio:
            r["main"] = (r["channel"] not in not_main if r["talkgroup"] is None
                         else (r["talkgroup"] in mains and r["system"] in ("", sources.COUNTY))
                         or (r["system"], r["talkgroup"]) in others_ours)
        for r in notes:
            r["main"] = True
        rows = sorted(sorted(radio + notes, key=lambda r: r["id"], reverse=True), key=lambda r: -r["start"])
        if changed is None and at is None and len(rows) > limit:
            rows, out["older"] = rows[:limit], True
        out["rows"] = rows
        if rows:
            last = rows[-1]
            out["next"] = f"{last['start']!r},{last['id']}"
        return out

    def _walk(self, branches, where, args, limit: int, asc: bool = False, hint: str = "") -> list[dict]:
        """The newest (asc: the oldest) `limit` rows over these branches (one index walk each), in that order."""
        way = "ASC" if asc else "DESC"
        got: list[dict] = []
        for c, extra in branches:
            got += self.store.q(f"SELECT t.*, 'radio' AS kind FROM radio_traffic t{hint} WHERE "
                                + " AND ".join(f"({x})" for x in where + [c])
                                + f" ORDER BY t.start {way}, t.id {way} LIMIT ?", (*args, *extra, limit))
        if len(branches) > 1:
            seen: dict[str, dict] = {}
            for r in got:
                seen.setdefault(r["id"], r)
            got = sorted(seen.values(), key=lambda r: (r["start"], r["id"]), reverse=not asc)[:limit]
        return got

    def sources_seen(self) -> list[dict]:
        """Every source in the log or the activity table: [{source, channel, system, group, service, tier, talkgroup,
        last}] (last: its newest transmission or active minute, unix). A skip along radio_traffic_source_start and the
        activity table's key: one look-up per source, not a scan. Once per rev."""
        return self._per_rev("sources_seen", self._sources_seen)

    def _sources_seen(self) -> list[dict]:
        skip = ("WITH RECURSIVE g(k) AS (SELECT MIN(source) FROM {t} WHERE source > '' UNION ALL "
                "SELECT (SELECT MIN(source) FROM {t} WHERE source > g.k) FROM g WHERE g.k IS NOT NULL) "
                "SELECT k FROM g WHERE k IS NOT NULL")
        keys = dict.fromkeys(r["k"] for t in ("radio_traffic", "radio_activity") for r in self.store.q(skip.format(t=t)))
        out = []
        for k in keys:
            row = self.store.one('SELECT channel, system, "group" AS grp, service, tier, talkgroup, start FROM radio_traffic '
                                 "WHERE source = ? ORDER BY start DESC LIMIT 1", (k,)) or {}
            act = self.store.one("SELECT MAX(minute) AS m FROM radio_activity WHERE source = ?", (k,)) or {}
            last = max(float(row.get("start") or 0.0), float(act.get("m") or 0) * 60.0)
            out.append({"source": k, "channel": row.get("channel") or "", "system": row.get("system") or "",
                        "group": row.get("grp") or "", "service": row.get("service") or "", "tier": row.get("tier") or "",
                        "talkgroup": row.get("talkgroup"), "last": last or None})
        return out

    def minute_counts(self, now: float, minutes: int = COUNT_MINUTES) -> dict[str, list[list[int]]]:
        """{source: [[minutes ago, calls], ...]} over the last `minutes` (0: the minute of `now`), only the minutes with
        calls, newest first: from the activity table (radio_activity_minute). The sources' unread counts and the time
        bar (#415)."""
        end = int(now // 60)
        out: dict[str, list[list[int]]] = {}
        for r in self.store.q("SELECT source, minute, calls FROM radio_activity WHERE minute > ? AND minute <= ? "
                              "ORDER BY minute DESC", (end - minutes, end)):
            out.setdefault(r["source"], []).append([end - r["minute"], int(r["calls"])])
        return out

    def emergencies(self, now: float, window: float = EM_WINDOW_S) -> dict[str, dict]:
        """{source: {emergency: "ours" | "other", stuck}} for the sources with an alarm of ours still open: an alarm
        or a notice the CAD raised on a transmission in the last `window` (sizeup/cad/alarms.py) that nobody has
        cleared. ours: an alarm (alarm_level alarm); other: a notice (someone else's emergency button, #128; stuck: the
        radio its flag is stuck on, #190). Seen (acknowledged) but not cleared: still open, still marked.
        Only what has an alarm row, so every mark can be cleared (All clear); a bare emergency flag with no alarm, and
        any row of another P25 system (context: it never raises an alarm), marks nothing."""
        if not has_alarms(self.store):
            return {}
        rows = self.store.q("SELECT t.* FROM radio_traffic t WHERE t.id IN (SELECT traffic_id FROM alarms "
                            "WHERE at >= ? ORDER BY at DESC LIMIT 200)", (now - window,))
        with_alarms(self.store, rows)
        out: dict[str, dict] = {}
        for r in rows:
            if not r["alarm_id"] or r["clear_at"] or sources.is_context(r):
                continue
            e = out.setdefault(r["source"], {"emergency": "other", "stuck": ""})
            if r["alarm_level"] == "alarm":
                e["emergency"] = "ours"
            e["stuck"] = e["stuck"] or r["alarm_stuck"] or ""
        return out

    def source_names(self, context: bool = True) -> list[str]:
        """The channels in the log, newest heard first; context False: not another system's."""
        rows = [r for r in self.sources_seen() if context or not sources.is_context(r)]
        return [r["channel"] for r in sorted(rows, key=lambda r: -(r["last"] or 0)) if r["channel"]]

    def _radio(self, unit, channel, event, pcfd, since, until, limit, words=(), emergency=False) -> list[dict]:
        w = self._radio_where(unit, channel, event, pcfd, since, until, words, emergency)
        if w is None:
            return []
        rows = self._fetch(*w, limit)
        self._decorate(rows)
        return rows

    def _radio_where(self, unit, channel, event, pcfd, since, until, words=(), emergency=False):
        """The Radio view's filters as SQL (where, args); None: nothing can match (PCFD only, no PCFD units)."""
        where, args = [], []
        if emergency:
            where.append(EMERGENCY_WHERE if has_alarms(self.store) else "t.emergency = 1")
        for w in words:                         # (as heard, or as shown: its terms put back, #879)
            _word_where(where, args, "(t.text || char(10) || t.corr_text)", w)
        if unit:
            self._rig_where(where, args, [unit] if isinstance(unit, str) else list(unit))
        if channel:
            where.append("t.channel = ?")
            args.append(channel)
        if event:
            where.append("t.id IN (SELECT l.traffic_id FROM radio_links l JOIN incidents i ON i.id = l.incident_id "
                         "WHERE i.number = ? OR CAST(i.id AS TEXT) = ?)")
            args += [event, event]
        if pcfd is not None:
            if not pcfd:
                return None
            self._rig_where(where, args, pcfd)
        if since is not None:
            where.append("t.start >= ?")
            args.append(since)
        if until is not None:
            where.append("t.start <= ?")
            args.append(until)
        return where, args

    def _rig_where(self, where: list, args: list, units) -> None:
        """Rows whose rig names any of these units: by their rowids when few (RIG_ROWS_MAX), else by the rig itself."""
        pats = [f"%,{u},%" for u in units]
        rows = self.store.q(rig_rows_sql(len(pats)), pats)
        if len(rows) <= RIG_ROWS_MAX:
            where.append("t.rowid IN (SELECT value FROM json_each(?))")
            args.append(json.dumps([r["r"] for r in rows]))
        else:
            where.append("(" + " OR ".join([RIG_LIKE.format(col="t.rig")] * len(pats)) + ")")
            args += pats

    def _sees_context(self) -> bool:
        return sources.may_see_context(self.context_broadcast)

    def _fetch(self, where, args, limit, order: str = "DESC") -> list[dict]:
        """Rows by start, newest first (order "ASC": oldest first), behind the one context gate."""
        if order not in ("ASC", "DESC"):
            raise ValueError("order: ASC | DESC")
        if not self._sees_context():
            where = list(where) + [f"+t.system IN {sources.OURS_SQL}"]     # (+: the walk stays on its index)
        return self.store.q("SELECT t.*, 'radio' AS kind FROM radio_traffic t"
                            + (" WHERE " + " AND ".join(f"({w})" for w in where) if where else "")
                            + f" ORDER BY t.start {order} LIMIT ?", (*args, limit))

    def _decorate(self, rows) -> None:
        """Each row's events, its page kind and its alarm (in place)."""
        if rows:
            ev = self.events_of([r["id"] for r in rows])
            for r in rows:
                r["events"] = ev.get(r["id"], [])
                _tones(r, self.paging, self.names_ours)
            with_alarms(self.store, rows)
            self._display(rows)
            if self.atc is not None:
                self.atc(rows)
            if self.fix is not None:
                self.fix(rows)                  # status words put back after our callsigns (statusrepair.py)

    def _display(self, rows) -> None:
        """Each row's text and alternative as shown (display), and its talker label as the Radio IDs table gives it now
        (talkers); in place, the stored row untouched."""
        if self.talkers is not None:
            try:
                self.talkers(rows)
            except Exception:  # noqa: BLE001 - the labels as stored
                pass
        if self.display is None:
            return
        for r in rows:
            for k in ("text", "alt_text", "corr_text"):
                v = r.get(k)
                if v and "-" in v:
                    try:
                        r[k] = self.display(v)
                    except Exception:  # noqa: BLE001 - the row as stored
                        return

    def _per_rev(self, name: str, make):
        """make() once per rev (a new or changed transmission): every filter of the Radio view asks for these (#284)."""
        hit = self._revs.get(name)
        if hit is None or hit[0] != self.rev:
            hit = self._revs[name] = (self.rev, make())
        return hit[1]

    def talkgroups(self) -> list[int]:
        """Every talkgroup logged, by a skip along radio_traffic_tg_start (one look-up each, not a scan)."""
        return self._per_rev("talkgroups", self._talkgroups)

    def _talkgroups(self) -> list[int]:
        return [r["tg"] for r in self.store.q(
            "WITH RECURSIVE g(tg) AS (SELECT MIN(talkgroup) FROM radio_traffic UNION ALL "
            "SELECT (SELECT MIN(talkgroup) FROM radio_traffic WHERE talkgroup > g.tg) FROM g WHERE g.tg IS NOT NULL) "
            "SELECT tg FROM g WHERE tg IS NOT NULL")]

    def facets(self) -> dict:
        """The Radio view's choices: every channel, latest heard first, and every rig. Each by a skip along an index
        (radio_traffic_channel_start, radio_traffic_rig): one look-up per value, not a scan of the log (#284)."""
        return self._per_rev("facets", self._facets)

    def _facets(self) -> dict:
        chans, rigs = self.store.q(CHANNELS_SQL), self.store.q(RIGS_SQL)
        return {"channels": [r["channel"] for r in chans] + [NOTES],
                "rigs": sorted({x.strip() for r in rigs for x in r["rig"].split(",") if x.strip()})}


def events_of(store, tids: list[str]) -> dict[str, list[dict]]:
    """traffic id -> the events it is on [{id, number, type, subtype, address, status, why, unit}]."""
    ev: dict[str, list[dict]] = {}
    for k in range(0, len(tids), 500):
        part = tids[k:k + 500]
        for l in store.q(f"SELECT l.traffic_id, l.why, l.unit, i.id, i.number, i.type, i.subtype, i.address, i.status "
                         f"FROM radio_links l JOIN incidents i ON i.id = l.incident_id "
                         f"WHERE l.traffic_id IN ({','.join('?' * len(part))}) ORDER BY i.id", part):
            ev.setdefault(l.pop("traffic_id"), []).append(l)
    return ev


CORR_MAX = 20000                            # corr_text, at most (corr_rules is cut by whole corrections: stt_correct)


def corr_values(t: dict) -> tuple[str, str, str]:
    """(corr_text, corr_rules, corr_v) of a transmission dict (#879, sizeup/stt_correct.py: what the text of record was
    corrected to, the corrections as JSON and the version; "" each: none)."""
    return (str(t.get("corr_text") or "")[:CORR_MAX], str(t.get("corr_rules") or ""),
            str(t.get("corr_v") or "")[:80])


def evidence_json(ev) -> str:
    """An emergency's raw call record as kept (radio_traffic.evidence): JSON, at most EVIDENCE_MAX (too big: its
    lists left out, the flags kept); '' for none."""
    if not isinstance(ev, dict) or not ev:
        return ""
    try:
        s = json.dumps(ev, separators=(",", ":"))
        if len(s) > EVIDENCE_MAX:
            s = json.dumps({k: v for k, v in ev.items() if not isinstance(v, (list, dict))} | {"trimmed": True},
                           separators=(",", ":"))
    except (TypeError, ValueError):
        return ""
    return s if len(s) <= EVIDENCE_MAX else ""


def has_alarms(store) -> bool:
    """The alarms table is there (sizeup/cad/alarms.py makes it when the CAD starts)."""
    return store.one("SELECT 1 AS x FROM sqlite_master WHERE type = 'table' AND name = 'alarms'") is not None


ALARM_COLS = {"alarm_id": None, "alarm_level": "", "alarm_via": "", "ack_by": "", "ack_at": None, "clear_by": "",
              "clear_at": None, "drill": False, "alarm_stuck": ""}


def with_alarms(store, rows: list[dict]) -> list[dict]:
    """Each transmission row with the alarm it raised (one per transmission: alarms.traffic_id is unique):
    alarm_id, alarm_level (alarm | notice), keywords (the words heard), alarm_via (MDC / FleetSync / '' for P25),
    ack_by / ack_at (seen), clear_by / clear_at (all clear), drill, alarm_stuck (its flag turned out stuck, #190: on
    whom) (ALARM_COLS when none); emergency (0/1) from the row or its alarm; evidence as a dict (None when not kept)."""
    got: dict[str, dict] = {}
    rig_ours = getattr(store, "rig_ours", None)                # set by Alarms (sizeup/cad/alarms.py)
    tids = [r["id"] for r in rows if r.get("kind", "radio") == "radio"]
    if tids and has_alarms(store):
        cols = {r["name"] for r in store.q("PRAGMA table_info(alarms)")}
        clear = "clear_by, clear_at" if "clear_at" in cols else "'' AS clear_by, NULL AS clear_at"
        clear += ", stuck" if "stuck" in cols else ", '' AS stuck"
        for k in range(0, len(tids), 500):
            part = tids[k:k + 500]
            for a in store.q(f"SELECT traffic_id, id, level, emergency, keywords, via, ack_by, ack_at, {clear}, drill "
                             f"FROM alarms WHERE traffic_id IN ({','.join('?' * len(part))})", part):
                got[a["traffic_id"]] = a
    for r in rows:
        a = got.get(r["id"])
        r.update(ALARM_COLS)
        r["keywords"] = []
        if a is not None:
            try:
                kws = json.loads(a["keywords"] or "[]")
            except (TypeError, ValueError):
                kws = []
            r.update(alarm_id=a["id"], alarm_level=a["level"], keywords=kws if isinstance(kws, list) else [],
                     alarm_via=a["via"] or "", ack_by=a["ack_by"] or "", ack_at=a["ack_at"],
                     clear_by=a["clear_by"] or "", clear_at=a["clear_at"], drill=bool(a["drill"]),
                     alarm_stuck=a["stuck"] or "")
        r["emergency"] = int(bool(r.get("emergency")) or bool(a and a["emergency"]))
        # one of our rigs keyed it (the radio registry): its emergency stands out on any talkgroup (cad.js emLoud),
        # also a repeat press that has no alarm row of its own
        r["em_ours"] = bool((r["emergency"] or r.get("kept")) and rig_ours is not None and r.get("rig") and rig_ours(r["rig"]))
        try:
            r["evidence"] = json.loads(r["evidence"]) if r.get("evidence") else None
        except (TypeError, ValueError):
            r["evidence"] = None
    return rows


def why_text(why: str, unit: str = "") -> str:
    """Why an auto link was made, in words: 'E63 assigned', 'FG1, the only call with units' ..."""
    if why == "unit":
        return f"{unit or 'its unit'} assigned"
    if why == "channel":
        return "FG1, the only call with units"
    if why == "dispatcher":
        return f"60 Control answering {unit or 'a unit on it'}"
    if why == "page":
        return "the 60 Control page"
    if why == "airport":
        return "Airport Incident talkgroup, the open airport event"
    if why == "mention":
        return f"names its {unit}" if unit in ("address", "place") else f"names {unit or 'a unit on it'}"
    if why == "fireground":
        return f"its fireground channel {unit}".rstrip()
    if why == OPCHANNEL:
        return f"on its channel {unit}".rstrip()
    return why


def page_kind(tones: list[dict], channel: str = "", paging=()) -> str:
    """What a page's tones say (#80): ours | other | unknown | none; '' for a row that isn't a page. A pair marked
    other_page (an earlier page's tones in the same recording, #183) never makes it ours."""
    if tones:
        if any(t.get("ours") and not t.get("other_page") for t in tones):
            return "ours"
        return "unknown" if any(not t.get("names") for t in tones) else "other"
    return "none" if channel in paging else ""


def _tones(r: dict, paging=(), names_ours=None) -> dict:
    """A row's tone pairs as a list ([] for anything but a page), its page kind (page, #80), every tone heard
    (tone_seq) and, for a page that isn't ours, the units of ours its text names (names_ours, #115)."""
    for k in ("tones", "tone_seq"):
        try:
            r[k] = json.loads(r[k]) if r.get(k) else []
        except (TypeError, ValueError):
            r[k] = []
    r["page"] = page_kind(r["tones"], r.get("channel") or "", paging)
    bare = r["page"] in ("unknown", "none")       # a list of bare numbers counts only then (feed.Matcher.units_named)
    r["names_ours"] = (names_ours(r.get("text") or "", bare) if names_ours and r["page"] in ("other", "unknown", "none")
                       else [])
    return r


def _when(t) -> str:
    return datetime.fromtimestamp(t["start"], TZ).strftime("%H:%M:%S")


def _who(t) -> str:
    return t["rig"] or t["talker"] or t["radio_id"] or "radio"


def _row_line(t) -> str:
    """A transmission as an event's timeline names it: "14:02:11 E63 on FG1". Another P25 system's (#419): when and
    on which channel only, never who (its talker, its radio ID) nor what was said."""
    return f"{_when(t)} on {t['channel']}" if sources.is_context(t) else f"{_when(t)} {_who(t)} on {t['channel']}"


def _word_where(where: list, args: list, col: str, w: str) -> None:
    """One searched word against a text column, a hyphen and a space the same on both sides: "sample-street" finds
    "Sample Street" and the rows stored as AWS wrote them ("Sample-Street"), and the other way round. A word with no
    hyphen is one LIKE as before (it is found inside either spelling)."""
    if "-" not in w:
        where.append(f"LOWER({col}) LIKE ? ESCAPE '\\'")
        args.append(f"%{_like(w)}%")
        return
    where.append(f"(LOWER({col}) LIKE ? ESCAPE '\\' OR LOWER(REPLACE({col}, '-', ' ')) LIKE ? ESCAPE '\\')")
    args += [f"%{_like(w)}%", f"%{_like(w.replace('-', ' '))}%"]


def _like(w: str) -> str:
    """A word for LIKE: its own % and _ (and the escape) taken literally."""
    return w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
