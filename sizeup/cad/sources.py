"""Incident sources, ranked (#297): which reports attach to which incident, whose fields win, and what each source saw
first. On the CAD of record (the hub, or all-in-one). The station's adapters: sizeup/sources/ (the interface) and
sizeup/sources/runner.py (they come here as "source_event" / "source_health" through the station's outbox).

    tiers      every external CAD feed that reported its health (rank 1 = the primary, 2, 3 ...), then the paging decoder
               (PAGING_RANK: below every feed). A feed is healthy while its last report says "ok" and is under
               REPORT_STALE_S old (older: "stale"); paging is healthy while the station is connected (paging_ok). The
               acting primary is the first healthy tier, promoted and demoted automatically (the console's pill and
               Settings > Station > Health say which). Hysteresis: a feed shown ok goes bad (and the acting primary moves) only
               once a bad run has lasted DEMOTE_S (an ok that hasn't held PROMOTE_S doesn't end the run), and is ok
               again only after PROMOTE_S of "ok" (a station restart's "no list yet" for one runner cycle never flips
               it). Shown at once: the adapter's own "failing" (it stopped) and no report for REPORT_STALE_S; a row
               silent since before this hub started is unknown, its first report taken as it is. The pill's hover has
               what was reported meanwhile and, when not plainly ok, the last ok report's age
    create     never delayed: a page for us makes its incident at once whatever the feeds' health (an occasional
               duplicate is acceptable, a delay is not), and so does a feed's new event, unless it attaches (below).
               A feed event already closed (or in service) when first seen is recorded and never makes an incident
    match      an OPEN incident (queued, pending, active; never closed or dismissed) created within MATCH_WINDOW_S of the
               report, with no report of the same source on it (one at the same place that has: "possibly the same", never
               silent). When both have a location, the same place is required (street_part() then same_place: house
               number and street, direction and suffix; an intersection never equals a numbered address), whatever
               units they share; and when both name units, at least one in common (one building, two calls: an
               apartment, a school) or the same type within SAME_CALL_S, else "possibly the same". A feed's unit codes go through the
               data file's "feed_unit_aliases" first. A unit in common (assignments not cleared, and
               the reports' units) never joins two reports on its own, with or without locations. Two incidents sharing units in the
               window that may not be joined are noted "possibly the same as #N" on both: a duplicate is never silent
    twins      one street the map lists under two spellings (two sources' names on the same ground: set_streets,
               TWINS, from the gazetteer's lines and address points) is one street to every rule here; the county's
               spelling (most address points there) is the one snapped to
    more page  a further page for a call that has one joins it only when it says nothing the call hasn't: the county's
               numbered address exactly within SAME_CALL_S, its apparatus some of the call's, no word left beyond 60
               Control's boilerplate, the units, the address and town, cross streets and times, and no other call at
               that place (_more_page); else "possibly the same"
    street only  (#365) a report with a street and no house number ("Example Terrace") and an open incident with a
               numbered address on that street ("9 EXAMPLE TER"), or the other way round (a feed's numbered event and a
               page's street-only incident), created within SAME_CALL_S of each other: the same street strictly (name,
               directions before and after, suffix and EXT; a street with no suffix never), no two different known
               towns. It joins when that incident is the only open one on that street in SAME_CALL_S, unless both
               types are known and differ, or both name units, none in common and the types differ (noted). Two or more open on that street: never joined,
               "possibly the same" on every one. The rest of "match" (same call, attach, the source's own) still holds
    doubled    (#365) a house number a page's speech-to-text heard doubled ("17, 17 Example Lane" read as "1717 Example
               Lane"; two digits a half at least, 11 is never 1) against its half on that street: joins under the same
               terms as "street only" (within SAME_CALL_S, types not different, units not disjoint), never while an
               incident at the number as written is open (then noted). A feed's typed number is never halved
    misheard   a page against a feed's incident (either order) whose street speech-to-text misspelled ("220 Samplewerth
               Place" for "20 SAMPLEWORTH PL": heard_place, sizeup/cad/fuzzy.py): the heard name not the typed one but
               alike (name_sim >= STREET_SIM: case, spaces and doubled letters folded, sound-alikes), the suffix agreeing,
               no known street of that exact name in the page's towns (its tones': the whole district for ours) or
               the feed's. The type never matters. It joins only when the heard street snaps to the feed's
               (snap_street over the gazetteer's streets, set_streets: one clear best; never with no street list), the
               directions are the same on both sides, the house number is the same, misread (a digit inserted or
               dropped: only ever for a misheard street; an exactly right street with another number is another
               place, the strict rules decide) or halved, the page's town (named, else its tones' towns) and the feed's
               don't differ, at least FUZZY_UNITS apparatus are shared (department entries never; run-together numbers
               split when both halves are on the board: split_units), the page came at most SAME_CALL_S before and
               PAGE_LAG_S after the feed's dispatch (that window is this rule's only: match_all marks the match
               "_misheard"), and no other open incident qualifies too (two: a person picks). Less (one unit shared,
               another number, too late, not snapped, a direction missing) is "possibly the same"; another number with
               nothing shared, nothing. A page's own card keeps the heard location (matching uses it); the gazetteer's
               spelling is shown (remarks) and its point offered as a reading to pick, never a pin. A feed event made or
               changed (units, location) sweeps a page card left queued for it, as "closed" does, only when this match
               meets the join bar (never a note's evidence), with one line on the incident; the CAD enriches it as for
               a page that joined (on_page_swept)
    scored     (sizeup/cad/pagematch.py) a page none of the above joins is scored against the open feed incidents
               dispatched up to pagematch.WINDOW_S before it. It joins only the one such incident, on exactly its
               street (or one letter off it, the map holding no other street that close, the number exact and the
               same family of call: one_letter_street), with a house number, from a fresh feed, within SAME_CALL_S, nothing against it, and the place
               itself on the page: its name (the feed's "@NAME", the common place at its address, #575) or its house
               number (the same, or said twice). A cross street, the family of call or being the only call never
               suffice. "Page hh:mm matched by: ..." on its timeline (page, rematch_page, a card swept when the feed
               comes after it). Weaker but plausible: the card is made exactly as before and offers "Merge into #N"
               (page_merges only: no note; merge_page, a person; unmerge_page undoes it).
               A strict rules' match is never joined when the page is mutual aid to an event that isn't, says it is in
               or goes to another town, or (no house number in common) names another of the department's places on
               that street (_vetoed: noted)
    same call  a match must also be the same call (SAME_CALL_S; PAGE_LAG_S after for a "misheard" one): a page joins a feed's incident only when the feed's
               dispatch is within 5 min of it (the same type is not enough), and never one the feed has in service. A
               feed event never joins an incident made after it ended, nor one made more than SAME_CALL_S after its
               dispatch (an earlier call, open or not); one first seen closed only when dispatched at most
               SAME_CALL_BEFORE_S before the incident's creation and SAME_CALL_S after; one first seen open but late
               (an outage) within SAME_CALL_S either way. Candidates rank by time first, shared units second; with two at the
               place, the nearest must be within SAME_CALL_S. An event first seen closed is recorded only; one first
               seen late but still open makes its incident, noted "first seen N after its dispatch"
    attach     a page attaches only to an incident a feed has. A feed event attaches to any match (always a strict
               same place): a page that beat the feed gets the feed's report, not a duplicate. A person's type and
               location stand (manual_edits; an incident a person made counts as theirs). Any other near match: the
               report makes its own incident, noted "possibly the same as #N" on both
    authority  the best-ranked report's type and location are applied to a field no person has edited, whatever the
               status (manual_edits: type, location, pin); otherwise a timeline note, and the incident view
               offers "Use <feed>'s <field>" (feed_use). A pin a person set is never cleared. An incident with no
               type at all, on a feed whose type field gives none of ours: a comment that is a type line gives it
               (dispatch_lines: marked or the first, short, nothing taken back; _comment_type), never over a type
               already set by anyone; else the page's type fills in (Cad._page_enrich: the backup). The feed's own
               type field still wins when it says one
    timeline   every change a feed reports is an entry on the incident (kind "feed"): type, location, units, each time
               (per unit too), each new comment at its own time (not an empty one, nor the same words within
               COMMENT_REPEAT_S), closed
               or reopened, each extra
    merge      a feed's event naming other ids of the same source in its aliases: each alias's report is retired
               (merged_into) with a note on both incidents and in the log. The alias's incident is dismissed when it
               is still queued AND that same source made it (its report then moves onto the event). Made by that
               source and accepted by automation (60 Control mode), only automation's work on it (_worked: decided
               positively; a person's edit, note, status, alarm, kept transmission, page merge, attachment or an
               unsigned line of theirs is work), while the event's incident is accepted too (pending, active), it is
               closed DUPLICATE in one transaction with the move: its report, page, automatic radio links (never one
               a person took off the kept call) and units (status and times as they are, a unit history line,
               automation's steps for them: _move_units) go onto the event's incident; another feed's report of it
               is retired into that feed's report there (never ruling it), else stays on the duplicate. Otherwise a
               note ("kept: check it")
    same event one county event, one incident, however many runs: a new event of a source whose event number
               (feed_event_number: the report's extra "event_number", else its id without an adapter's "-2", "-3"
               for another run; only an id of one letter and at least RUN_ID_DIGITS digits, so another adapter's
               "T1-2" or "F26-12" is never cut) is that of an open incident's report attaches there, never a new
               incident: another run number, another agency (a re-dispatch). The current run is the higher run
               suffix ("-3" over "-2" over none; else the one dispatched last), never the one that arrived last: the
               other's report is retired into it (its later reports change nothing: its in service never closes the
               call; an earlier run arriving after is retired at once, silently), both runs' numbers stay on the
               incident (decorate: run_numbers, event_id the event number), "Redispatched: <agency> → <agency>
               (<feed>: run ...)" on its timeline and the change (units, location, type) as any report's. The new
               report and the retirement are one transaction (a takeover or a retry never leaves two runs ruling).
               Never a run first seen over (closed, in service), never an incident closed (a later run is a new
               call); two events never join on a run number, a place or a time, however near. A page for the new
               run (_new_run_page): it joins although a page is on the incident only when no page there is nearer in
               time to that run's dispatch than to an earlier run's, it came within SAME_CALL_S of it and names that
               run's place exactly; a second page for one run never does
    cross town one call run in two of the department's own towns (own_towns: the county gives each town's run its own
               event number, both live at once): a live report of a source joins another report of that source
               (_cross_town) when both towns are ours and differ, both were dispatched within CROSS_TOWN_S, their
               types are one type family (the mapped TYPE), the other's incident is accepted (pending, active) and
               the place is proven one: the same exit or markers within CROSS_TOWN_SAME_MILES on the same route and
               direction, or the same number and street when that street is in only one of the two towns' street
               lists; a place that may be one (markers within CROSS_TOWN_MILES, the same number and street in both
               towns' lists or in neither) needs a unit on both runs too. Exactly one such call: both runs stay live
               on it ("Also run in <Town>"; sizeup/cad/automode.py co-runs: the units of either dispatched, each
               run's in service releasing what it alone lists, the call closing when every run is over). Two or
               more, or a place unproven: "possibly the same", never joined. A feed's own merge wins
    highway    a highway location is its route, direction and mile marker or exit (sizeup/dispatch.py highway: "I-999
               SB MM 5.7", "I-999 NB EXIT 4", a page's "i 999 southbound mile marker 5.7"): the same place only at
               the same marker to the tenth (or the same exit), the same direction when both say one (same_marker),
               whatever the town (mutual aid on that road in another town is the same place); one that says no
               direction against two calls there on both carriageways is "possibly the same" with each; a marker
               within a mile, one said by marker and the other by exit, or units shared, is "possibly the same",
               never joined; never a misheard street. A feed incident's own report locations count too (each run's, whatever its address shows: a
               person's edit). A page with no place said (no address, street, place phrase or marker) is unlocated:
               never its words as the address (dispatch.place_clause), its text in the remarks
    closed     the feed closed an event (its in-service or cleared time): a queued incident only that event made, and
               nobody touched, is dismissed; any other gets the timeline line. A page's own card still queued for that
               call moves onto it and is dismissed (#365, _sweepable): untouched, no "possibly the same" note on
               another open incident, and its page matched again now takes this incident, for the same call. In 60 Control
               mode it also closes a tracked call and releases everything on it (sizeup/cad/automode.py "close"); a report
               closed only because it dropped off the list (extra "gone") is not the county's close
    stale      the station sends the ids still in each feed's snapshot ("source_seen"): an open report the feed no
               longer lists is noted once on its incident and flagged in Settings > Station > Health; a 60 Control call
               with no live run still listed asks "close?" (automode.on_gone)
    address    a feed's or a page's location is stored normalised (normal_location): its streets as the gazetteer
               spells them, else suffixes and directions abbreviated, in proper case, an intersection "A Rd & B Ave",
               and its town ("12 Example Ave, Sample Village"; out of area too, from the feed's town token). Every
               view reads that. The text it came from is kept as address_raw and matching reads that (match_address):
               exactly what it read before, and so does where the call is (lists.event_town, the joint call: never
               a town the address only shows, a jurisdiction or a street list's guess; an unconfirmed page gets no
               guessed town at all). A reading that isn't the same place is never stored (checked_location). A
               person's address has none. A unit, floor and named place beside the street stay in the address
               (location_extras); a feed's own town is shown as given, known here or not, and nothing is guessed
               over it. The address keys (addrkey.py) are made from the form stored before (key_address), so no
               key changes: backfill_key_check counts what would, before a row is touched (0, or nothing is done).
               Rows stored before are normalised once, in the background: on a thread of
               their own from BACKFILL_DELAY_S after the start (nothing at start), BACKFILL_BATCH rows at a time,
               open ones first, the leader only (a refused write, FencedWrite, stops it until this is the leader
               again), going on where it was after a restart (backfill_run / backfill_addresses: never a person's,
               a failing row marked, counts logged). The addresses a feed put on an
               incident are recorded (feed_addresses) so a push never carries them (alarms.push_address)
    point      a feed's location is placed as a typed one is (Cad._auto_geo): a highway's marker or exit first, from its
               normalised form (Cad.highway_point: an "@" in front, a town after it, a marker and an exit both: the
               point the location box shows), else the gazetteer (its street part: never a place's name or unit),
               else the common place named at the address ("12 EXAMPLE AVE : @SAMPLE COMPLEX"). A later report at
               another place moves it; an open incident at its ruling report's place with no point (a highway, or a
               page's address the gazetteer wasn't sure of) gets one on the next report, and once from the
               start's backfill (backfill_points, after backfill_addresses); never over a person's location or pin. A
               highway left with no point is logged once per incident, with why
    logs       our incident ids and the source's label only: never the feed's ids, types, locations or an exception's text
    departments a feed's department entries (department_units(): {code: department}, Settings' "department_units"
               over the data file's; #370) are a whole department paged, never a unit: never a unit in common here,
               never dispatched (automode.py), the incident's "Full department" label (sizeup/cad/scope.py). A
               department's placeholder (cad_lists.json unit_placeholders) is never a unit in common either
               (is_placeholder: the one test, drop_departments)
    measure    each report's first-seen time; per incident and source the earliest, and the lead over paging
    trigger    paging tones, a radio pre-alert, the phone ring: poke() tells the adapters to poll now
    alert      an airport alert level 2 / 3 declared on the fire radio makes a queued Airport incident (#369,
               sizeup/airport_watch.py, ALERT_SOURCE): the county's event or the page for the airport attaches to it
               (alert_incident) when nothing else matches, the same rules after that (a feed's fields win, 60 Control
               mode tracks it); never one naming another aircraft (a type or a tail both said: other_aircraft, #380)
    incoming   pre-alerts never make an incident: a "possible incoming" notice for INCOMING_S, when it is worth one
               (#1624): an announced page ("incoming additional alarm", "stand by for a page"), whoever says it and
               whenever: on the 60 Control feed's talkgroups with or without a name of ours (speech-to-text loses it),
               unless it names another town or another's unit and nothing of ours; each one its own card, a repeat too (it
               may be an escalation); on a paging channel naming us. Else, on the 60 Control feed's talkgroups, 60 Control calling the department or a
               headquarters of ours (never a unit) to open an exchange, never a release, and only while no call of ours
               opened in the last CALL_OPEN_S is pending or active (notices aren't calls). Kept KEEP_EVENTS_S for the Intel page (sizeup/intel/prerows.py)
               (the phone pre-alert has its own list)

"Upgrade of your last alarm" (#1650, sizeup/cad/upgrade.py): a page that says so goes onto the call it is about before
any of the rules above (the address it says, its own page or not and whatever its type; with no usable address the
newest open paged call), as a merge a person can undo; the call sounds again (worse.upgraded) and gets the full
department. An address elsewhere, two calls it could be, or a call just closed: its own card, "Upgrade of #N?".

In 60 Control dispatching (#1665, sizeup/cad/laterpage.py) a page none of the strict or scored rules join, at the place
of an open county call, is that call's whatever its type and age (and close by, under terms): page_call. The call
sounds again, "Update"/"Upgrade". Should the county then show its own event for that page (own_event), the page and
the rigs it brought move there (split_join) and it sounds as a new call. The record is page_joins.

Every page is also rated against the open calls (#1707, laterpage.rate; either dispatch mode), before any join and again,
while its card waits, when the county reports: page_ratings, shown on its card and on the call it is on, with what
became of it (rule, person, split, undone, alone, dismissed). Nothing reads a rating to join or alert.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import re
import sqlite3
import threading
import time
from pathlib import Path
from datetime import datetime
from collections import OrderedDict
from statistics import median
from types import SimpleNamespace
from typing import Callable

from sizeup.logerr import kind as errkind
from sizeup.cad import worse as worse_mod
from sizeup.cad import feedtypes, pagematch, pagenest, pagerequests, runcards
from sizeup.cad.pagenest import TOWNS_SAID
from sizeup.cad.fuzzy import SNAP_MARGIN, STREET_SIM, fold, misread, name_sim, snap
from sizeup.cad.store import APP_OPS, OPEN, TZ, CadError, assumed
from sizeup.dispatch import (SUFFIX, _after_opening, _norm, addresses, highway, near_marker, other_town, parse, same_marker,
                             split_joined)
from sizeup.fence import FencedWrite
from sizeup.incidents import SPLIT_PAGE_S
from sizeup.intel.events import KEEP_EVENTS_S
from sizeup import addrunit
from sizeup.geo import houserange
from sizeup.notify import about
from sizeup.sources import EXTRA_SHOWN, HEALTH_STATES, SOURCE_ID, TIME_KEYS, FeedEvent, SourceError

PAGING, PAGING_RANK, PAGING_LABEL = "paging", 1000, "Paging"
PAGE_REPORT_S = 3600.0      # a paging report's clips aired this close to its first_seen (incidents.REPEAT_S, with room)
LOOSE_CACHE = 5000          # call_pages' answers kept, one per clip and incident (the least lately asked go)
FEED_SOURCE = "CAD feed"               # incidents.source of one an external feed made
DUPLICATE = "DUPLICATE"                # the disposition an incident a feed merged away closes with (_merge)
PAGE_SOURCE = "60 Control page"
UPGRADE_BY = "Paging · auto"              # page_merges.merged_by of a page put on its call by itself (#1650)
SAME_PLACE = "the same number and street"  # page_merges.why of a second page nested in a call that has one (#1650)
ALERT_SOURCE = "60 Control radio"     # incidents.source of an airport alert level declared on the fire radio (#369)
MATCH_WINDOW_S = 20 * 60.0
SNAPSHOT_SKEW_S = 120.0    # on_event: a feed report older than the applied one by more than this is ignored (a replay)
ALERT_WINDOW_S = MATCH_WINDOW_S        # an airport alert (#369) and a report that is an alert already: this far apart
FINISHED = ("closed", "dismissed")
SAME_CALL_S = 5 * 60.0                 # a report's dispatch this close to an incident's creation: the same call
PAGE_LAG_S = 8 * 60.0                  # a "misheard" page this long after the feed's dispatch: still the same call
FUZZY_UNITS = 2                        # apparatus a page and a feed's incident share for a misheard street to join
SAME_CALL_BEFORE_S = 60.0              # ... and an event first seen closed or old: dispatched at most this before it
REPORT_STALE_S = 180.0
DEMOTE_S = 90.0                        # a feed shown ok goes bad only after a bad run this long (hysteresis)
PROMOTE_S = 60.0                       # ... and a bad one is ok again only after this long of "ok"
FORGET_S = 24 * 3600.0                 # a feed silent this long is off the tiers (taken off the station)
INCOMING_S = 300.0
TYPE_COMMENT_WORDS = 5                 # a feed's comment this short may be its type line ("general fire alarm")
# ... never one that takes something back or reports on it ("NOT A STRUCTURE FIRE", "HOLD FOR MVA", "CANCEL FIRE
# ALARM", "CAR FIRE EXTINGUISHED", "ALARM RESET PER THE KEYHOLDER")
COMMENT_NOT_A_LINE = re.compile(r"\b(?:cancel\w*|not|no|hold\w*|out|extinguished|reset|per|disregard\w*)\b", re.I)


def dispatch_lines(comments) -> list[str]:
    """A feed's comments that may be a line of the dispatch itself (its type, who it is for), their leading mark
    dropped: marked ("~...") or the event's first comment, at most TYPE_COMMENT_WORDS words, and none of
    COMMENT_NOT_A_LINE's. Any other comment is a narrative or a status note: never read for a type or a scope."""
    out = []
    for i, c in enumerate(comments or ()):
        raw = str(c[1] if isinstance(c, (list, tuple)) and len(c) > 1 else c).strip()
        words = re.sub(r"^[^A-Za-z0-9]+", "", raw).strip()
        if not words or not (i == 0 or raw.startswith("~")):
            continue
        if len(words.split()) <= TYPE_COMMENT_WORDS and not COMMENT_NOT_A_LINE.search(words):
            out.append(words)
    return out
COMMENT_REPEAT_S = 600.0               # a feed's comment with the same words this soon after: not a new line
TICK_S = 5.0
BACKFILL_DELAY_S = 300.0               # old addresses' backfill: nothing until this long after the start ...
BACKFILL_BATCH = 50                    # ... then this many rows at a time (backfill_addresses) ...
BACKFILL_PAUSE_S = 0.5                 # ... with this pause between batches: the console's requests come first
BACKFILL_RETRY_S = 30.0                # ... and, not the leader (FencedWrite): looked at again this often
PANEL_MAX = 50
RATING_SETTLES_S = 48 * 3600.0         # a page's rating's outcome is looked at again this long (#1707)
CROSS_CACHE = 256                      # the map's block cross streets kept for this many incidents (pagematch)
MANUAL_FIELDS = ("type", "location", "pin")

SCHEMA = """
CREATE TABLE IF NOT EXISTS source_health (
  source TEXT PRIMARY KEY,              -- the adapter's source id
  label TEXT NOT NULL,
  rank INTEGER NOT NULL,
  state TEXT NOT NULL,                  -- ok | backing_off | failing | stale (as the station reported it)
  reason TEXT NOT NULL DEFAULT '',
  since REAL,
  at REAL NOT NULL,                     -- when the station reported it (the station's clock)
  received REAL,                        -- when the hub got it (the hub's clock: the stale check's)
  bad_since REAL,                       -- the hub's clock: a bad run's start, cleared once ok has held (hysteresis)
  ok_since REAL,                        -- ... the current ok run's start
  held_state TEXT,                      -- ... the bad state shown when it began: shown until the ok run has held
  held_reason TEXT,
  ok_at REAL,                           -- the hub's clock: the last "ok" report (the pill's hover)
  stopped INTEGER,                      -- 1: the adapter's own health() said "failing" (shown at once)
  until REAL                            -- when its stop lifts, the adapter's own word (#1112; the station's clock)
);
CREATE TABLE IF NOT EXISTS source_reports (
  source TEXT NOT NULL,                 -- the adapter's source id, or 'paging'
  ref TEXT NOT NULL,                    -- the feed's event id; paging: the monitor incident id
  rank INTEGER NOT NULL,
  label TEXT NOT NULL DEFAULT '',
  incident_id INTEGER,                  -- NULL: recorded only (closed or old when first seen)
  first_seen REAL NOT NULL,             -- when this source first had it (the station's clock)
  updated_at REAL NOT NULL,
  data TEXT NOT NULL DEFAULT '{}',      -- the report as last seen (a feed: FeedEvent.as_dict; paging: the page's fields)
  merged_into TEXT NOT NULL DEFAULT '', -- the feed merged this event into that one (its aliases): retired, ignored after
  gone_at REAL,                         -- the feed's snapshot stopped listing it while it was open here (source_seen)
  seen_at REAL,                         -- the station's seen_at of the snapshot applied last: an older one is ignored
  over_at REAL,                         -- the newest seen_at of a snapshot applied that had the event over (closed)
  PRIMARY KEY (source, ref)
);
CREATE INDEX IF NOT EXISTS source_reports_incident ON source_reports(incident_id);
CREATE INDEX IF NOT EXISTS source_reports_paged ON source_reports(first_seen) WHERE source = 'paging';  -- (call_pages)
CREATE TABLE IF NOT EXISTS kept_cards (       -- queued cards the county's close never takes off (_keep_card)
  incident_id INTEGER PRIMARY KEY,
  county_closed REAL                    -- when the county closed it (NULL: not closed: live, or only off its list)
);
CREATE TABLE IF NOT EXISTS manual_edits (     -- a person set this field: a feed only notes its own (#297)
  incident_id INTEGER NOT NULL,
  field TEXT NOT NULL,                  -- type | location | pin
  at REAL NOT NULL,
  operator TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (incident_id, field)
);
CREATE TABLE IF NOT EXISTS feed_addresses (   -- an address a feed put on an incident: never in a push (#297)
  incident_id INTEGER NOT NULL,
  address TEXT NOT NULL,
  PRIMARY KEY (incident_id, address)
);
CREATE TABLE IF NOT EXISTS incoming (
  id INTEGER PRIMARY KEY,
  ref TEXT NOT NULL UNIQUE,             -- the transmission (radio_traffic.id)
  at REAL NOT NULL,
  kind TEXT NOT NULL,                   -- radio
  source TEXT NOT NULL DEFAULT '',      -- the channel
  text TEXT NOT NULL,
  until REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'open',  -- open | matched | expired
  incident_id INTEGER
);
CREATE TABLE IF NOT EXISTS page_joins (       -- a page that joined a county call by its place (#1665, laterpage.py)
  card_id INTEGER PRIMARY KEY,          -- the page's card, dismissed into it
  into_id INTEGER NOT NULL,
  at REAL NOT NULL,                     -- when the page aired
  page TEXT NOT NULL,                   -- {said, text, units}
  rigs TEXT NOT NULL DEFAULT '[]',      -- the units it brought onto the call
  known INTEGER NOT NULL,               -- the newest event's id then: only a later one can be the page's own
  split_into INTEGER                    -- the county's own event for it, once it showed one
);
CREATE TABLE IF NOT EXISTS page_merges (      -- a page's own card and the feed's incident it may be (pagematch.py)
  card_id INTEGER NOT NULL,             -- the page's card
  into_id INTEGER NOT NULL,             -- the feed's incident
  ref TEXT NOT NULL,                    -- the page's report (source_reports, source 'paging')
  why TEXT NOT NULL DEFAULT '',         -- the evidence, as the card says it
  offered_at REAL NOT NULL,
  merged_at REAL,                       -- a person merged it (merge_page); NULL: offered, or the merge undone
  merged_by TEXT NOT NULL DEFAULT '',
  undone_at REAL,
  undone_by TEXT NOT NULL DEFAULT '',
  undo TEXT NOT NULL DEFAULT '',        -- what the merge changed on the feed's incident, to put back (unmerge_page)
  nested INTEGER NOT NULL DEFAULT 0,    -- 1: shown inside the feed's card as "Same call?" (pagenest.py)
  separate_at REAL,                     -- a person said it is another call (Separate): its own card, never nested again
  separate_by TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (card_id, into_id)
);
CREATE TABLE IF NOT EXISTS page_ratings (     -- how likely a page is each open call's (#1707, laterpage.rate): kept KEEP_EVENTS_S
  ref TEXT NOT NULL,                    -- the page's report (source_reports, source 'paging')
  call_id INTEGER NOT NULL,
  card_id INTEGER,                      -- the page's own card; NULL: it made none
  level TEXT NOT NULL,                  -- very likely | likely | possible
  score INTEGER NOT NULL,
  reasons TEXT NOT NULL,                -- [words]
  unsure INTEGER NOT NULL,              -- laterpage.unsure, of this page's whole rating
  at REAL NOT NULL,
  current INTEGER NOT NULL DEFAULT 1,   -- 0: a later rating of the page no longer lists this call
  outcome TEXT NOT NULL DEFAULT '',     -- rule | person (joined) | split | undone | alone (accepted on its own) |
  --                                       dismissed (a false page, say: not against the rules); '': still waiting
  outcome_call INTEGER,                 -- the call it was joined to, split to or taken out of
  PRIMARY KEY (ref, call_id)
);
CREATE INDEX IF NOT EXISTS page_ratings_at ON page_ratings(at);
CREATE TABLE IF NOT EXISTS page_full (        -- a page's card that has been a full card: never nested again (pagenest.py)
  card_id INTEGER PRIMARY KEY,
  at REAL NOT NULL,
  into_id INTEGER,                      -- the call it was shown inside just before; NULL: it never was
  why TEXT NOT NULL DEFAULT ''          -- pagenest NEVER, MAYBE_OTHER, CALL_OVER, PERSON, SEPARATED
);
"""

TIME_WORDS = {"dispatched": "dispatched", "responding": "responding", "on_location": "on location",
              "en_route_to": "en route to", "out_at": "out at", "in_service": "in service"}
ABBR = {"street": "st", "avenue": "ave", "av": "ave", "road": "rd", "drive": "dr", "lane": "ln", "place": "pl",
        "court": "ct", "boulevard": "blvd", "terrace": "ter", "parkway": "pkwy", "highway": "hwy", "route": "rt",
        "north": "n", "south": "s", "east": "e", "west": "w", "saint": "st", "mount": "mt", "circle": "cir", "terr": "ter"}
SUFFIXES = {"st", "ave", "rd", "dr", "ln", "pl", "ct", "blvd", "ter", "pkwy", "hwy", "cir", "way", "sq", "plz", "lndg"}
LANDING = ("landing", "ldg")        # "lndg", a street's suffix only as its last word ("Sample Landing Rd" is a Road)
DIRECTIONS = {"n", "s", "e", "w", "ne", "nw", "se", "sw"}
NOISE = {"the", "of"}
INTERSECTION = re.compile(r"\s(?:&|and|/|at)\s|&|/", re.I)
UNIT_TAIL = re.compile(r"(?:\b(?:apt|apartment|unit|ste|suite|fl|flr|floor|rm|room|bldg|building)\b|#).*$", re.I)
FLOOR = re.compile(r"\b\d+(?:st|nd|rd|th)\s+(?:fl|flr|floor)\b.*$", re.I)
HOUSE_NO = re.compile(r"\d+[a-z]?|\d+-\d+[a-z]?", re.I)   # a house number as a word: 12, 12A, a range 14-16 (16A)


def _house_no(w: str) -> bool:
    """A word that is a house number: '12', '12A', or a building's range ('14-16': sizeup/geo/houserange.py)."""
    return bool(HOUSE_NO.fullmatch(w)) and ("-" not in w or houserange.parse_number(w) is not None)
# A transmission announcing a page or an alarm to come (a pre-alert: never an incident)
_TO_COME = (r"\b(?:incoming|stand\s*-?\s*by\s+for|standby\s+for)\b[^.?!]{0,40}?\b(?:alarm|page|tones?|call|"
            r"assignment|box)\b|\b(?:about|going)\s+to\s+(?:be\s+)?(?:page|paged|tone|toned)\b")
INCOMING = re.compile(_TO_COME + r"|\b(?:additional|second|2nd|third|3rd|fourth|4th)\s+alarm\b", re.I)
# ... with no name of ours: only words that say one is coming ("transmit a second alarm" is anybody's request)
TO_COME = re.compile(_TO_COME, re.I)


CALL_OPEN_S = 6 * 3600.0           # a call opened longer ago than this, left Pending or Active, silences no plain call
# units sent back to service: never a possible incoming from a plain call
RELEASE = re.compile(r"\bin[\s-]+service\b|\breleased\b", re.I)


def _is_alert(sub: str) -> bool:
    """An airport alert's subtype (#369): ALERT-1/2/3."""
    return str(sub or "").startswith("ALERT-")


def heard_aircraft(data: dict) -> str:
    """The aircraft a report names (#380): a page's (its fields' acft_type), a feed's (its type and comments, read as a
    page's are: sizeup/cad/airport.py fields); "" when it names none."""
    from sizeup.cad import airport
    f = data.get("f")
    if isinstance(f, dict):
        return str(f.get("acft_type") or "")
    text = " ".join([str(data.get("type") or "")] + [str(c[1]) for c in data.get("comments") or []
                                                      if isinstance(c, (list, tuple)) and len(c) > 1])
    return airport.fields(text).get("acft_type", "")


def norm_unit(u: str) -> str:
    """'Engine 61' / 'E-61' / 'e61' -> 'E61'; 'Tower Ladder 2' -> 'TL2'; '23 91' -> '2391'."""
    parts = re.findall(r"[A-Za-z]+|\d+", u or "")
    letters = "".join(p[0].upper() if len(p) > 2 else p.upper() for p in parts if p.isalpha())
    digits = "".join(p for p in parts if p.isdigit())
    return letters + digits


UNIT_ALIASES: dict[str, str] = {}    # a feed's unit code -> our board code, both normalised (the data file's
                                      # "feed_unit_aliases", as the dispatch mode reads it; set_unit_aliases)


def set_unit_aliases(aliases: dict | None) -> None:
    global UNIT_ALIASES
    UNIT_ALIASES = {norm_unit(k): norm_unit(v) for k, v in (aliases or {}).items()
                    if isinstance(k, str) and isinstance(v, str) and norm_unit(k) and norm_unit(v)}


DEPARTMENT_CODES: set[str] = set()  # a feed's department entries ("department_units": a whole department, not a unit),
                                     # as dept_code() writes them (set_department_codes): never a unit in common


def dept_code(u) -> str:
    """A department entry's code compared as written: spaces, dashes and case aside (never shortened as norm_unit)."""
    return re.sub(r"[\s-]+", "", str(u or "")).upper()


def set_department_codes(codes) -> None:
    global DEPARTMENT_CODES
    DEPARTMENT_CODES = {dept_code(k) for k in codes or () if isinstance(k, str) and dept_code(k)}


PLACEHOLDER: Callable[[str], bool] = lambda code: False   # the lists' placeholder() (set_placeholders)


def set_placeholders(test) -> None:
    global PLACEHOLDER
    PLACEHOLDER = test or (lambda code: False)


def is_placeholder(u) -> bool:
    """A department, not a unit: a feed's department entry (department_units) or a department's placeholder code
    (cad_lists.json unit_placeholders, Lists.placeholder). Never apparatus in common, nor "Specific units" (scope.py)."""
    return dept_code(u) in DEPARTMENT_CODES or PLACEHOLDER(str(u or ""))


def drop_departments(units) -> list[str]:
    """A unit list without its department entries and placeholders (#370, is_placeholder)."""
    return [u for u in units or () if not is_placeholder(u)]


def _unit(x: str) -> str:
    n = norm_unit(x)
    return UNIT_ALIASES.get(n, n)


def tower_ladder(units, data: dict | None = None) -> list[str]:
    """A page's units with "Tower 2" / "Ladder 2" read as our Tower Ladder 2, when the board has no unit of that name.
    Not when the page's words (data: its record) make it a building ("Sample Towers, Tower 2") or another town's truck
    ("Harrison Ladder 2"). Only for a call whose house number the page says, or for nesting: never the units' join."""
    text = " . ".join(pagenest.transcript((data or {}).get("lines"))).lower()
    ours = {str(t).lower() for t in (data or {}).get("towns") or ()}
    out = []
    for u in units or ():
        n = norm_unit(u)
        m = re.fullmatch(r"[TL](\d+)", n)
        if m and n not in APPARATUS and f"TL{m.group(1)}" in APPARATUS:
            said = rf"(?:tower|ladder) {m.group(1)}\b"
            others = "|".join(re.escape(" ".join(k)) for k, v in TOWN_OF.items() if v not in ours)
            if not re.search(rf"\b(?:towers{'|' + others if others else ''})[\s,.]+{said}", text):
                u = f"TL{m.group(1)}"
        out.append(u)
    return out


def units_match(a, b) -> set[str]:
    """The units two lists have in common (normalised, a feed's code through UNIT_ALIASES); a bare number matches a unit
    with that number. A department entry is never one (#370)."""
    a, b = drop_departments(a), drop_departments(b)
    na, nb = {_unit(x) for x in a if _unit(x)}, {_unit(x) for x in b if _unit(x)}
    out = na & nb
    for x in na:
        for y in nb:
            dx, dy = re.sub(r"\D", "", x), re.sub(r"\D", "", y)
            if dx and dx == dy and len(dx) >= 2 and (x.isdigit() or y.isdigit()):
                out.add(y)
    return out


TOWNS: tuple[tuple[str, ...], ...] = ()      # known town names as word tuples, longest first (set_towns)
TOWN_OF: dict[tuple[str, ...], str] = {}       # ... and the town each one means (an alias's town)
TOWN_NAME: dict[tuple[str, ...], str] = {}     # a listed town's own spelling, for display ("Sample Village")
LISTED: frozenset = frozenset()                # the listed towns' keys (geo_town_order), not the aliases
EXT = {"ext": "ext", "extension": "ext", "extn": "ext"}
PLACE_ABBR = {"st": "saint", "mt": "mount", "ft": "fort"}   # a place's name: "@ST PAUL CHURCH" = "@SAINT PAUL CHURCH"


def set_towns(names, aliases: dict | None = None) -> None:
    """The towns a location may end with ("12 King St <town>"): the lists' geo_town_order and geo_town_aliases. Only
    these are dropped as a town (two different ones named: two places); any other trailing word stays."""
    global TOWNS, TOWN_OF, TOWN_NAME, LISTED
    key = lambda n: tuple(re.findall(r"[a-z0-9]+", str(n).lower()))
    TOWN_OF = {key(n): str(n).lower() for n in names if key(n)}
    TOWN_NAME = {key(n): str(n).strip() for n in names if key(n) and str(n).strip() != str(n).strip().lower()}
    LISTED = frozenset(key(n) for n in names if key(n))
    for a, town in (aliases or {}).items():
        if key(a):
            TOWN_OF[key(a)] = str(town).lower()
    TOWNS = tuple(sorted(TOWN_OF, key=len, reverse=True))


def _strip_town(words: list[str]) -> tuple[list[str], str]:
    """(the words without a known town at the end, that town or '')."""
    for t in TOWNS:
        if len(words) > len(t) and tuple(words[-len(t):]) == t:
            rest, _ = _strip_town(words[:-len(t)])
            return rest, TOWN_OF[t]
    return words, ""


def _town(s: str) -> str:
    """The known town a location names: after a comma, in parentheses, or at its end."""
    s = s or ""
    for part in [*re.findall(r"\(([^)]*)\)", s), *s.split(",")[1:2]]:
        t = TOWN_OF.get(tuple(re.findall(r"[a-z0-9]+", part.lower())))
        if t:
            return t
    words = re.findall(r"[a-z0-9]+", street_part(s).lower())
    return _strip_town(words[1:] if words and words[0].isdigit() else words)[1]


def _street(s: str) -> tuple[str, frozenset, str, frozenset, frozenset]:
    """'12 N Example Ave Apt 3' -> ('12', {'n'}, 'ave', {'example'}, {}): house number, directions before the name, suffix,
    name words, directions after the suffix ("12 Main St W"). After the suffix only a direction and EXT ("12 Park Ave
    Ext") are kept; a known town at the end is dropped. A name made only of suffix or direction words is the name
    ("12 Court St", "12 North St")."""
    lead = houserange.at_start(s)
    if lead is not None:                                   # "14-16 SAMPLE AVE": the range is the number
        num, raw = lead[0].written.lower(), re.findall(r"[a-z0-9]+", s[lead[1]:].lower())
    else:
        raw = re.findall(r"[a-z0-9]+", s.lower())
        num = raw.pop(0) if raw and re.fullmatch(r"\d+[a-z]?", raw[0]) else ""
    raw = _strip_town(raw)[0]
    words = [ABBR.get(w, w) for w in raw]
    if len(words) >= 2 and words[-1] in LANDING:
        words[-1] = "lndg"
    if len(raw) >= 2 and raw[0] in ("st", "saint") and words[1] not in SUFFIXES:
        words[0] = "saint"                                 # "St Marys Pl": Saint, part of the name
    cut = next((i for i, w in enumerate(words) if w in SUFFIXES
                and any(x not in DIRECTIONS and x not in SUFFIXES for x in words[:i])), None)
    if cut is None and len(words) >= 2 and words[-1] in SUFFIXES:
        cut = len(words) - 1                               # "Court St", "North St", "Place Rd"
    before, after = (words[:cut], words[cut + 1:]) if cut is not None else (words, [])
    suffix = words[cut] if cut is not None else ""
    pre = frozenset(w for w in before if w in DIRECTIONS)
    name = [w for w in before if w not in DIRECTIONS and w not in NOISE]
    if not name:                                           # "North St": the direction is the name
        name, pre = [w for w in before if w not in NOISE], frozenset()
    post = frozenset(w for w in after if w in DIRECTIONS)
    name += [EXT[w] for w in after if w in EXT]
    return num, pre, suffix, frozenset(name), post


def _snake_town(m) -> str:
    words = tuple(m.group(0).lower().split("_"))
    return " " + " ".join(words) + " " if words in TOWN_OF else " "


def _joined_range(s: str) -> tuple[str, tuple | None]:
    """A location starting with a building's range written with spaces ("12 - 14 EXAMPLE AVE") as "12-14 EXAMPLE AVE":
    never the " - " that ends a location. (the text, houserange.at_start's (range, end) or None)"""
    lead = houserange.at_start(s)
    if lead is None:
        return s, None
    return f"{lead[0].written} {s[lead[1]:].lstrip()}", lead


def street_part(s: str) -> str:
    """The street part of a location: '12 EXAMPLE AVE : @SAMPLE PLACE' -> '12 EXAMPLE AVE'; '@SAMPLE PLACE (12 EXAMPLE
    AVE)' -> '12 EXAMPLE AVE'; '12-14 EXAMPLE AVE 3RD FL' -> '12-14 EXAMPLE AVE'. A named place, ' - ...', ';...', '(...)',
    '[...]', the town after a comma, UPPER_SNAKE town tokens, floors, units and apartments are left out. A building's
    range (sizeup/geo/houserange.py: "12-14", "12 - 14", "149-51") is kept as written, spaces dropped; any other two
    numbers ("10-200", "16-14") are the first number. '' for a place only."""
    s = (s or "").strip()
    m = re.match(r"^\s*@[^(]*\(([^)]*)\)", s)
    if m:                                                   # @PLACE (ADDRESS)
        s = m.group(1)
    s, lead = _joined_range(s)
    s = re.split(r"\s:\s|\s*:\s*@", s)[0]
    s = s.split("@")[0].split(";")[0]
    s = re.split(r"\s+-\s+", s)[0]
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", s).split(",")[0]
    s = re.sub(r"\b[A-Z0-9]+(?:_[A-Z0-9]+)+\b", _snake_town, s)     # EXAMPLE_TOWN: a known town kept, else dropped
    s = FLOOR.sub("", s)
    s = UNIT_TAIL.sub("", s)
    if lead is None:
        s = re.sub(r"^\s*(\d+)[a-z]?\s*-\s*\d+[a-z]?\b", r"\1", s, flags=re.I)
    return " ".join(s.split())


def shown_location(s: str) -> str:
    """A feed's location as the console shows it and the voice says it, in proper case (proper_case): its street part
    and the known town it names, as the map's labels are written ('12 EXAMPLE AVE SAMPLE_VILLAGE' -> '12 Example Ave,
    Sample Village'), else its named place ('@ Sample School'), else the text as given. Never the feed's whole raw
    string. Display only: matching reads the raw text (street_part, same_place: lower case throughout)."""
    s = (s or "").strip()
    part = street_part(s)
    if part:
        street, town = _split_town(part)
        town = town or _town_text(s)
        return (proper_case(street) + (f", {town}" if town else ""))[:200]
    name = _at_name(s)
    return (f"@ {proper_case(name)}" if name else proper_case(s))[:200]


def _at_name(s: str) -> str:
    """The named place a location gives after its "@" ('@SAMPLE SCHOOL - REAR' -> 'SAMPLE SCHOOL'), '' for none."""
    m = re.search(r"@\s*([^():;\[\],@]+)", s or "")
    return " ".join(re.split(r"\s+-\s+", m.group(1))[0].split()) if m else ""


STREET_NAME_MAX = 3       # alert_location: a street's name words before its suffix (a longer one only a known street's)
PLACE_WORDS_MAX = 5       # ... an "@" place's words looked up (a known place's only: alert_location's place)
ALERT_MAX = 120           # ... and its text (the push's cap)
_SAFE_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9'.]*(?:-[A-Za-z0-9][A-Za-z0-9'.]*)*|#[A-Za-z0-9-]+", re.ASCII)
_ALERT_UNIT = frozenset({"Apt", "Unit", "Ste", "Rm", "Fl", "Bldg"})
# words never in a street's name that is not a known one (set_streets): a sentence's ("12 CARS ON FIRE DR", "5 PEOPLE
# IN ST", "12 BURNING CAR ST"); a known street with one of them is read as known first. Not "the": "The Avenue" is
# a street the street lists cannot index (its name is only "the")
STREET_STOP = frozenset({
    "in", "on", "at", "of", "to", "from", "near", "by", "with", "and", "or", "for", "into", "onto", "off", "is",
    "are", "was", "were", "has", "have", "no", "not", "says", "said", "say", "reports", "reported", "report", "states",
    "stated", "state", "advises", "advised", "caller", "callers", "smoke", "smoking", "fire", "fires", "burning",
    "flames", "car", "cars", "vehicle", "vehicles", "people", "person", "persons", "pt", "patient", "fell", "fall",
    "odor", "smell", "alarm", "trapped", "outside", "inside", "behind", "front", "rear", "across", "next", "unknown",
    "unk", "possible", "poss", "male", "female", "victim", "injured", "injury", "unconscious", "sick", "gas", "leak",
    "water", "wires", "wire", "down", "tree", "accident", "mva", "crash", "help", "call", "calling", "home", "house",
})


def _unit_value_ok(u: str) -> bool:
    """A unit's identifier is one: it has a digit, or is a single letter ("Apt 3B", "#5", "Apt C"); never a word
    ("Apt SMOKE", "Fl BASEMENT", "#SMOKE")."""
    ident = u[1:] if u.startswith("#") else u.split(" ", 1)[1] if " " in u else ""
    return bool(ident) and (any(c.isdigit() for c in ident) or (len(ident) == 1 and ident.isalpha()))


def _town_key(words) -> tuple[str, ...] | None:
    """A known town's key (TOWN_OF) for these words ("SAMPLE VILLAGE", the county's "SAMPLE_V" split), else None."""
    low = [w.lower() for w in words]
    if len(low) >= 2 and low[-1] in TOWN_KIND:
        low = [*TOWN_KIND[low[-1]], *low[:-1]]
    key = tuple(low)
    return key if key and key in TOWN_OF else None


def _known_street(words: list[str]) -> bool:
    """These words are exactly a known street (set_streets), its directions and suffix as listed (a missing suffix
    fine), with no town folded into them."""
    raw = [w.lower() for w in words]
    if not raw or _strip_town(raw)[1]:
        return False
    _, pre, suffix, name, post = _street(" ".join(words))
    if not name:                       # "The Avenue": no name words to index it by (set_streets): as written, exactly
        said = " ".join(raw)
        return any(n.lower() == said for n in _UNINDEXED)
    return any(st[2] == name and _fits((pre, suffix, name, post), st) for _, st, _ in _by_name(name))


def _alert_tail(words: list[str]) -> tuple[str, str] | None:
    """The words after a street: only a known town, a unit (addrunit: Apt / Unit / Ste / Rm / Fl / Bldg / #) and a
    state code, in any order -> (town as shown, unit as normalised); None for any other word."""
    town = unit = ""
    i = 0
    while i < len(words):
        for n in (3, 2, 1):
            chunk = words[i:i + n]
            if len(chunk) < n:
                continue
            key = _town_key(chunk)
            if key is not None and not town:
                town, i = _title_town(list(key)), i + n
                break
            try:
                u = addrunit.normalize(" ".join(chunk))
            except addrunit.UnitError:
                u = ""
            if u and not unit and (u.startswith("#") or u.split(" ", 1)[0] in _ALERT_UNIT):
                unit, i = (u if _unit_value_ok(u) else "", i + n)   # a word for its identifier: the unit dropped
                break
        else:
            if words[i].lower() in STATE_CODES:
                i += 1
                continue
            return None
    return town, unit


def _alert_street(piece: str, need_number: bool, last: bool, known_only: bool = False) -> tuple[str, str, str] | None:
    """One street of a location, read strictly -> (its text, a known town after it, a unit after it); None when it
    is not one. A house number (need_number: an intersection's side may have none) and then a known street
    (set_streets) or (not known_only) a suffix after at most STREET_NAME_MAX name words, none of them STREET_STOP;
    after it only a direction, EXT, and (last: the location's final street) a known town, a unit, a state code.
    Never anything else of the text."""
    toks = piece.split()
    if not toks or not all(_SAFE_WORD.fullmatch(t) for t in toks):
        return None
    num = toks.pop(0) if _house_no(toks[0]) or houserange.at_start(toks[0]) else ""
    for end in range(len(toks), 0, -1):                    # a known street, the longest that fits
        if _known_street(toks[:end]):
            cut_end = end
            break
    else:
        if (need_number and not num) or known_only:
            return None
        mapped = [ABBR.get(w.lower(), w.lower()) for w in toks]
        cut = _cut(mapped)
        if cut is None or not 1 <= len([w for w in mapped[:cut] if w not in DIRECTIONS]) <= STREET_NAME_MAX:
            return None
        if any(w in STREET_STOP for t in toks[:cut] for w in re.findall(r"[a-z0-9]+", t.lower())):
            return None                                     # a sentence's words, not a street's name
        cut_end = cut + 1
        while cut_end < len(toks) and (mapped[cut_end] in DIRECTIONS or mapped[cut_end] in EXT):
            cut_end += 1
    if need_number and not num and not _known_street(toks[:cut_end]):
        return None
    rest = toks[cut_end:]
    if rest and not last:
        return None
    tail = _alert_tail(rest)
    if tail is None:
        return None
    return " ".join(x for x in (num, proper_case(" ".join(toks[:cut_end]))) if x), tail[0], tail[1]


def _alert_place(text: str, known: Callable[[str], str] | None) -> str:
    """'@SAMPLE SCHOOL ...' -> 'Sample School': the named place at the very start of the text, ONLY when it is a known
    place (known: its name as the department lists it, '' for none: Sources.common_place); '' for anything else (a
    name nobody listed may be any words: "@CALLER SAYS SMOKE"). At most PLACE_WORDS_MAX words are looked up."""
    m = re.match(r"@\s*([^():;\[\],@]+)", text)
    if not m or known is None:
        return ""
    words = re.split(r"\s+-\s+", m.group(1))[0].split()
    if not 1 <= len(words) <= PLACE_WORDS_MAX or not all(_SAFE_WORD.fullmatch(w) for w in words):
        return ""
    try:
        return " ".join(str(known(" ".join(words)) or "").split())
    except Exception:  # noqa: BLE001 - a lookup that fails: no place said
        return ""


def alert_location(s: str, town: str = "", place: Callable[[str], str] | None = None) -> str:
    """The location an alert may say (the ntfy pre-alert, the console's voice): built ONLY from what parsed, never
    the feed's text as given (its free text, comments, notes). '' when nothing parsed: the alert then says the type
    alone (the console still shows the location as before). Parsed:
      a highway's marker or exit ("I-999 SB MM 5.7");
      a house number and a street (_alert_street), or an intersection of streets ("Example Ave & Sample St"), with
      only a known town, a unit, a direction after it ("12 Example Ave, Apt 3B, Sample Village");
      an "@" place only where the county writes one: at the start ("@SAMPLE SCHOOL", "@SAMPLE SCHOOL (12 EXAMPLE
      AVE)") or after " : " following a parsed street ("12 EXAMPLE AVE : @SAMPLE PLACE"), and only a known one
      (place: a name -> its listed name, '' for none; None: no place is ever said). An unknown one is left out.
    With the street lists loaded (set_streets: the hub, app.py street_source) every street must be a known one: a
    street outside them is not said (the alert says the type alone). Only with no lists: a suffix after a short name
    with no STREET_STOP word.
    Anything after " - ", ";", in parentheses or brackets, after a comma (but a known town) is left out. town: the
    feed's own town field, said only when it is a known town and the text names none."""
    s = " ".join(str(s or "").split())
    if not s:
        return ""
    hw = highway(s)
    if hw is not None:
        return hw.shown()[:ALERT_MAX]
    known, place, head = place, "", s
    if s.startswith("@"):                                   # @PLACE, @PLACE (ADDRESS)
        place = _alert_place(s, known)
        m = re.match(r"@[^()]*\(([^)]*)\)", s)
        head = m.group(1) if m else ""                  # @PLACE (ADDRESS): the address, the place said if known
    else:
        parts = re.split(r"\s:\s*|\s*:\s*(?=@)", s, maxsplit=1)
        head = parts[0]
        rest = parts[1].strip() if len(parts) > 1 else ""
        if rest.startswith("@"):
            place = _alert_place(rest, known)
        elif rest:                                          # "12 EXAMPLE AVE :APT 3B": a unit, and only a unit
            tail = _alert_tail(rest.split())
            if tail is not None and tail[1] and not tail[0]:
                head = f"{head} {rest}"
    head = re.split(r"\s+-\s+|;|@|\(|\[", head)[0]
    head, *after = head.split(",")
    said_town = ""
    if after:
        key = _town_key(re.findall(r"[A-Za-z0-9]+", after[0].replace("_", " ")))
        said_town = _title_town(list(key)) if key else ""

    def snake(m) -> str:
        nonlocal said_town
        key = _town_key(m.group(0).split("_"))
        if key and not said_town:
            said_town = _title_town(list(key))
        return " "
    head = re.sub(r"\b[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+\b", snake, head)
    head = _joined_range(head.strip())[0]
    street = ""
    if head.strip():
        pieces = [p.strip() for p in INTERSECTION.split(head)]
        if any(not p for p in pieces):
            return ""
        cross = len(pieces) > 1
        got = [_alert_street(p, need_number=not cross, last=i == len(pieces) - 1, known_only=bool(STREETS))
               for i, p in enumerate(pieces)]
        if any(g is None for g in got):
            return ""
        street = " & ".join(g[0] for g in got)
        unit = got[-1][2]
        said_town = got[-1][1] or said_town
        if unit:
            street = f"{street}, {unit}"
    elif not s.startswith("@"):
        return ""
    if not said_town and town:
        key = _town_key(_feed_town(town))
        said_town = _title_town(list(key)) if key else ""
    if not street and not place:
        return ""
    text = f"{street} @ {place}" if street and place else street or f"@ {place}"
    return (text + (f", {said_town}" if said_town and street else ""))[:ALERT_MAX]


def _town_shown(words) -> str:
    """A known town's words as shown: the listed spelling ("Sample Village"), else the words in proper case."""
    key = tuple(re.findall(r"[a-z0-9]+", " ".join(words).lower()))
    return TOWN_NAME.get(key) or proper_case(" ".join(words))


def _title_town(words) -> str:
    """The town a title shows: as _town_shown, but none for a "Town of ..." alias that is not a listed town itself (a
    town can hold villages of its own: the address may be in one of them, not the town's own name)."""
    key = tuple(re.findall(r"[a-z0-9]+", " ".join(words).lower()))
    if key[:2] == ("town", "of") and key not in LISTED:
        return ""
    return _town_shown(words)


def _split_town(part: str) -> tuple[str, str]:
    """('12 EXAMPLE AVE', 'Sample Village') for a street part ending with a known town ('12 EXAMPLE AVE sample village');
    the town is split off only when a word that is not a number is left before it."""
    toks = part.split()
    for t in TOWNS:
        n = len(t)
        if len(toks) > n and tuple(w.lower() for w in toks[-n:]) == t \
                and any(not _house_no(w) for w in toks[:-n]):
            return " ".join(toks[:-n]), _title_town(toks[-n:])
    return part, ""


def _town_text(s: str) -> str:
    """The known town a location names after a comma, in parentheses, or as a town token before its place or after its
    unit ('12 EXAMPLE AVE APT 3 SAMPLE_VILLAGE'), as shown; '' for none."""
    s = s or ""
    head = re.split(r"\s:\s|@", s)[0]
    for part in [*re.findall(r"\(([^)]*)\)", s), *s.split(",")[1:2],
                 *(t.replace("_", " ") for t in re.findall(r"\b[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+\b", head))]:
        words = re.findall(r"[A-Za-z0-9]+", part)
        if words and tuple(w.lower() for w in words) in TOWN_OF:
            return _title_town(words)
    return ""


# -- the stored address (normal_location) ----------------------------------------------------------------------------
# An incident's address is stored normalised; the text it came from is kept beside it (incidents.address_raw) and that
# is what matching reads (match_address). A county town token's kind: SAMPLE_V a village, SAMPLE_C a city (both the
# name alone), SAMPLE_T the town ("Town of Sample").
TOWN_KIND = {"v": (), "c": (), "t": ("town", "of")}
# words typed after a street's suffix that are never its town: a part of a building, a direction of travel, a kind of
# place, a unit; and state codes ("... SAMPLE RD OTHERTOWN CT": the town before them)
NOT_TOWN = {"ext", "extn", "extension", "north", "south", "east", "west", "rear", "front", "side", "back", "top",
            "bottom", "upper", "lower", "middle", "corner", "roof", "attic", "basement", "bsmt", "cellar", "garage", "yard",
            "driveway", "porch", "deck", "lobby", "hallway", "hall", "stairs", "stairwell", "elevator", "apt", "apts",
            "unit", "units", "bldg", "building", "fl", "flr", "floor", "suite", "ste", "rm", "room", "lot", "annex",
            "office", "offices", "school", "house", "home", "condo", "condos", "complex", "parking", "plaza", "mall",
            "store", "shop", "church", "park", "field", "bridge", "ramp", "exit", "entrance", "entry", "nb", "sb", "eb",
            "wb", "northbound", "southbound", "eastbound", "westbound", "inbound", "outbound", "bound", "lane", "shoulder",
            "median", "overpass", "underpass", "tunnel", "area", "section", "wing", "tower", "vacant", "block", "int",
            "intersection", "opposite", "opp", "near", "across", "behind", "next", "to", "and", "of", "the", "at", "by"}
STATE_CODES = {"ny", "ct", "nj", "pa", "ma", "usa"}


EXTRA_TOWNS: frozenset = frozenset()          # more towns a location may name (set_known_towns: the joint-response towns)
COUNTY_TOWNS_FILE = Path(__file__).resolve().parents[2] / "data" / "westchester_towns.txt"
_COUNTY: dict = {}                            # the county's towns (COUNTY_TOWNS_FILE): {name words: name as shown}


def county_towns() -> dict[tuple[str, ...], str]:
    """Every Westchester municipality, its postal hamlets and Greenwich, CT (data/westchester_towns.txt), read once."""
    global _COUNTY
    if not _COUNTY:
        out = {}
        try:
            for line in COUNTY_TOWNS_FILE.read_text().splitlines():
                name = line.split("#")[0].strip()
                if name:
                    out[tuple(re.findall(r"[a-z0-9]+", name.lower()))] = name
        except OSError:
            pass
        _COUNTY = out or {(): ""}
    return _COUNTY


OWN_TOWNS: frozenset | None = None             # the department's own towns, lower case (set_own_towns; None: its district)
CROSS_TOWN_S = 10 * 60.0                       # two of our towns' runs of one call: dispatched this close at most
CROSS_TOWN_MILES = 1.0                         # ... on a highway, markers this close: one place only with a unit on both
CROSS_TOWN_SAME_MILES = 0.1                    # ... markers this close: one place (a town line between two towns' markers)


def set_own_towns(names) -> None:
    """The department's own towns (one call may be run in each of them under its own county event: "cross town")."""
    global OWN_TOWNS
    OWN_TOWNS = None if names is None else frozenset(str(n).strip().lower() for n in names if str(n).strip())


def own_towns() -> frozenset:
    if OWN_TOWNS is None:
        from sizeup.geo.pagegeo import DISTRICT
        return frozenset(t.lower() for t in DISTRICT)
    return OWN_TOWNS


def set_known_towns(names) -> None:
    global EXTRA_TOWNS
    EXTRA_TOWNS = frozenset(k for k in (tuple(re.findall(r"[a-z0-9]+", str(n).lower())) for n in names or ()) if k)


def known_town(text: str) -> bool:
    """A town this CAD knows: a listed town or alias (set_towns), a town of the street lists (set_streets: the
    gazetteer's, neighbours included), a joint-response town (set_known_towns), one of the county's (county_towns: any
    Westchester municipality or postal hamlet, Greenwich, CT), or "Town of X" for one of those. Words
    typed after a street, or a feed's town, are a town only then ("12 SAMPLE AVE CLUBHOUSE" never is)."""
    key = tuple(re.findall(r"[a-z0-9]+", str(text or "").lower().replace("_", " ")))
    if len(key) >= 2 and key[-1] in TOWN_KIND:          # SAMPLE_V, SAMPLE_T: the county's village / town of Sample
        key = (*TOWN_KIND[key[-1]], *key[:-1])
    if not key or any(w in NOT_TOWN for w in key[-1:]):
        return False
    streets = {tuple(re.findall(r"[a-z0-9]+", t)) for t in STREETS}
    known = lambda k: k in TOWN_OF or k in streets or k in EXTRA_TOWNS or k in county_towns()
    return known(key) or (key[:2] == ("town", "of") and len(key) > 2 and known(key[2:]))


def _tail_town(tail: list[str]) -> tuple[str, list[str]]:
    """(the town a typed location's words after its suffix name, the words that stay on the street): a known town
    (known_town; "OTHERTOWN CT": the state code dropped); ('', tail) for anything else ("REAR", "MAIN", "REAR
    OTHERTOWN", "NB", a town this CAD doesn't know)."""
    words = list(tail)
    while len(words) > 1 and words[-1].lower() in STATE_CODES:
        words.pop()
    if words and all(w.isalpha() for w in words) and known_town(" ".join(words)) \
            and not any(w.lower() in NOT_TOWN | STATE_CODES for w in words):
        return town_label(" ".join(words)), []
    return "", list(tail)


def town_label(text: str) -> str:
    """A town as shown, from any spelling: 'RYE_BROOK' / 'rye brook' -> 'Rye Brook' (a listed town as the list spells
    it; an alias as its town), 'SAMPLE_V' -> 'Sample', 'SAMPLE_T' -> 'Town of Sample', 'OTHERTOWN' -> 'Othertown' (one
    not known: its words in proper case); '' for none."""
    low = [w.lower() for w in re.split(r"[_\s,]+", str(text or "").strip()) if w]
    if len(low) >= 2 and low[-1] in TOWN_KIND:
        low = [*TOWN_KIND[low[-1]], *low[:-1]]
    key = tuple(re.findall(r"[a-z0-9]+", " ".join(low)))
    if not key:
        return ""
    if key in TOWN_OF and key not in LISTED and key[:2] != ("town", "of"):   # an alias: its town ("rye city" -> "Rye";
        key = tuple(re.findall(r"[a-z0-9]+", TOWN_OF[key]))                  # never a town's own villages' alias)
    return TOWN_NAME.get(key) or county_towns().get(key) or proper_case(" ".join(key))


def _cut(words: list[str]) -> int | None:
    """The suffix's index in a street's words (ABBR applied), as _street finds it; None for none."""
    cut = next((i for i, w in enumerate(words) if w in SUFFIXES
                and any(x not in DIRECTIONS and x not in SUFFIXES for x in words[:i])), None)
    if cut is None and len(words) >= 2 and words[-1] in SUFFIXES:
        cut = len(words) - 1
    return cut


def _street_words(piece: str, spell: bool = False) -> tuple[str, list[str], list[str]]:
    """'12 NORTH EXAMPLE AVENUE EXTENSION OTHERTOWN' -> ('12', ['n', 'EXAMPLE', 'ave', 'ext'], ['OTHERTOWN']): the
    house number, the street's words with its suffix and directions abbreviated (a direction only beside a name of
    other words: "NORTH ST" stays), and the words after the suffix that are neither a direction nor EXT (the tail: a
    typed location's town). A suffix word is abbreviated only after a name ("THE CIRCLE" stays: it is the name).
    spell: a direction before the name stays a word ("EAST END AVE", a known street written so: _spelled)."""
    toks = re.findall(r"[A-Za-z0-9]+(?:['\u2019.-][A-Za-z0-9]+)*", piece)
    num = toks.pop(0) if toks and _house_no(toks[0]) else ""
    mapped = [ABBR.get(w.lower(), w.lower()) for w in toks]
    cut = _cut(mapped)
    end = cut if cut is not None else len(toks)
    named = any(m not in DIRECTIONS and m not in SUFFIXES for m in mapped[:end])
    out, tail = [], []
    for i, (w, m) in enumerate(zip(toks, mapped)):
        if cut is not None and i > cut:
            if tail or (m not in DIRECTIONS and w.lower() not in EXT):
                tail.append(w)
            else:
                out.append(EXT.get(w.lower(), m))
        elif i == cut and w.lower() != "saint" and any(x not in NOISE for x in mapped[:cut]):
            out.append(m)
        elif (m in DIRECTIONS and named and not spell and w.lower() != m and (i == 0 or mapped[i - 1] in DIRECTIONS)
              and (i + 1 >= len(mapped) or mapped[i + 1] not in NOISE)):
            out.append(m)                                  # NORTH EXAMPLE AVE -> N Example Ave (never "South of ...")
        else:
            out.append(w)
    return num, out, tail


_NAMES: tuple = (None, {})                         # (the STREETS it indexes, {name words: [(town, street, as written)]})


def _by_name(name: frozenset) -> list[tuple[str, tuple, str]]:
    """The known streets with these name words, in any town (STREETS indexed once per list, not scanned per call)."""
    global _NAMES
    if _NAMES[0] is not STREETS:
        idx: dict[frozenset, list] = {}
        for t, rows in STREETS.items():
            for _, st, w in rows:
                idx.setdefault(st[2], []).append((t, st, w))
        _NAMES = (STREETS, idx)
    return _NAMES[1].get(name, [])


def _canonical(num: str, words: list[str], towns: list[str]) -> str:
    """The gazetteer's spelling of this street (set_streets) in those towns ('Example Ave'), with its house number;
    '' when it isn't exactly one of their streets (the same name, directions and suffix; never a fuzzy match: a
    misheard street stays as heard)."""
    _, pre, suffix, name, post = _street(" ".join(words))
    if not name:
        return ""
    look = set(t for t in towns if t in STREETS) or (set() if not suffix else set(STREETS))
    got = {w for t, st, w in _by_name(name) if t in look and "(" not in w
           and st[0] == pre and st[3] == post and (st[1] == suffix or not suffix)}
    return f"{num} {got.pop()}".strip() if len(got) == 1 else ""


def _street_towns(piece: str) -> list[str]:
    """The towns whose street lists have this street exactly (set_streets)."""
    k = place_key(piece)
    if k is None or k[0] != "addr" or not k[3]:
        return []
    known: dict[str, list] = {}
    for t, st, _ in _by_name(k[4]):
        known.setdefault(t, []).append(st)
    return sorted(t for t, streets in known.items() if _listed(k[2:], streets))


def _spelled(words: list[str]) -> bool:
    """A known street (any town's list) with this name, directions and suffix is written with its direction as a word
    ("East End Ave"): the direction is part of how the street is known, never abbreviated."""
    _, pre, suffix, name, post = _street(" ".join(words))
    if not name or not pre:
        return False
    return any(st[0] == pre and st[3] == post and (st[1] == suffix or not suffix)
               and re.match(r"(?:north|south|east|west)\b", w, re.I) for _t, st, w in _by_name(name))


FRACTION = re.compile(r"^(\d+)\s+(1/2|\u00bd)(?=\s)")
UNIT_MAX, HEARD_UNIT_WORDS = 40, 4
UNIT_SHORT = {"apartment": "Apt", "floor": "Fl", "flr": "Fl", "suite": "Ste", "building": "Bldg", "room": "Rm"}
NO_TOWN = {"unknown", "unk", "none", "na", "tbd", "other", "county"}     # a feed's town field saying it has none


def location_extras(s: str, typed: bool = True) -> tuple[str, str]:
    """(unit, place) a location names beside its street: '12 EXAMPLE AVE :APT 3B REAR SAMPLE_V' -> ('Apt 3B Rear', '');
    '12 EXAMPLE AVE : @SAMPLE DINER' -> ('', 'Sample Diner'). The unit: the apartment, floor, suite or building
    (UNIT_TAIL, FLOOR) and what follows it, else a feed's words after a ':' ("REAR"); no town token, no known town at
    its end; at most UNIT_MAX characters (heard words: HEARD_UNIT_WORDS words, else none). The place: the name after
    '@', as shown_location reads it. ('', '') for a place only ("@SAMPLE SCHOOL", "@SAMPLE SCHOOL (12 EXAMPLE AVE)")."""
    s = " ".join(str(s or "").split())
    if not s or s.startswith("@") or not street_part(s):
        return "", ""
    s = _joined_range(s)[0]
    snake = r"\b[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+\b"
    m = re.search(r"@\s*([^():;\[\],@]+)", s)
    place = re.sub(snake, " ", re.split(r"\s+-\s+", m.group(1))[0]) if m else ""
    place = proper_case(" ".join(place.split()))
    seg = re.split(r"@|;|\s+-\s+", s)[0]
    seg = re.sub(snake, " ", re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", seg).split(",")[0])
    hits = [x for x in (FLOOR.search(seg), UNIT_TAIL.search(seg)) if x]
    if hits:
        unit = seg[min(x.start() for x in hits):]
    else:
        unit = seg.split(":", 1)[1] if typed and ":" in seg else ""
    words = _strip_town([""] + re.sub(r"[:#]", lambda x: " #" if x.group(0) == "#" else " ", unit).split())[0][1:] \
        if unit.strip() else []
    low = [w.lower() for w in words]
    for t in TOWNS:                                        # "... APT 3 rye brook": the town isn't the unit's
        if len(low) > len(t) and tuple(low[-len(t):]) == t:
            words = words[:-len(t)]
            break
    if not words or (not typed and len(words) > HEARD_UNIT_WORDS):
        return "", place
    unit = proper_case(" ".join(UNIT_SHORT.get(w.lower(), w) for w in words)).replace("# ", "#")
    return (unit if len(unit) <= UNIT_MAX else ""), place


def _feed_town(town: str) -> list[str]:
    """A feed's own town field as words, its state code dropped ("STAMFORD CT" -> ["stamford"]); [] when it names no
    town (empty, numbers, a word that is never a town)."""
    words = [w.lower() for w in re.split(r"[_\s,]+", str(town or "").strip()) if w]
    while len(words) > 1 and words[-1] in STATE_CODES - set(TOWN_KIND):
        words.pop()
    if not words or not all(re.fullmatch(r"[a-z][a-z'.-]*", w) for w in words) or words[-1] in NOT_TOWN \
            or (len(words) == 1 and words[0] in NO_TOWN):
        return []
    return words


def _town_token(x: str) -> bool:
    """A town in a location's text: a known one ('rye brook'), or the county's town token ('SAMPLE_V', 'OTHER_TOWN')."""
    key = tuple(w.lower() for w in re.findall(r"[A-Za-z0-9]+", x))
    return bool(key) and (key in TOWN_OF or "_" in x)


def normal_location(s: str, *, town: str = "", geo_label: str = "", within=(), fallback: str = "",
                    typed: bool = False, guess: bool = True) -> str:
    """A location as an incident stores it: '12 NORTH EXAMPLE AVENUE RYE_BROOK' -> '12 N Example Ave, Rye Brook';
    'EXAMPLETON RD/SAMPLE AVE OTHERTOWN' (typed) -> 'Exampleton Rd & Sample Ave, Othertown'. Its street part
    (street_part: no named place, unit or floor), each street as the gazetteer spells it when it is exactly one of
    its streets (else its suffix and directions abbreviated), in proper case (proper_case), an intersection's streets
    joined " & ", then ", " and its town: the one the text names (a known town, a town token), else the feed's (town:
    its town token), else the words a typed location has after its last street's suffix, else the map's (geo_label
    "..., Town"), else the one town whose streets have it (among within when given: a page's tones' towns), else
    fallback (a feed's jurisdiction); guess False: neither of those last two (an unconfirmed page). The town shown is
    never read as where the call is unless its source text names it (lists.event_town reads address_raw). A named
    place alone: "@ Sample School, Town". The unit, floor and named place a location has beside its street are kept
    (location_extras): "12 Example Ave Apt 3B Rear (Sample Diner), Town". A feed's own town (town) is shown as given
    even when this CAD doesn't know it ("STAMFORD CT" -> "Stamford"), and then nothing is guessed: never a local
    town for a call the feed put elsewhere. "12 1/2" is a house number, never two streets. Display and search only:
    matching reads the text it came from (match_address), the address keys the form stored before (key_address)."""
    s = " ".join(str(s or "").split())
    if not s:
        return ""
    m = re.fullmatch(r"(.+?)\s+between\s+(.+?)\s+and\s+([^,]+?)(,\s*.+)?", s, re.I)
    if m and not typed:                                    # a block, as the map names it: "A St between B St and C Ave, Town"
        whole = normal_location(m.group(1) + (m.group(4) or ""), town=town, geo_label=geo_label, within=within,
                                fallback=fallback)
        a, _, where = whole.partition(", ")
        b, c = (normal_location(x).partition(", ")[0] for x in (m.group(2), m.group(3)))
        return (f"{a} between {b} and {c}" + (f", {where}" if where else ""))[:200]
    if not typed and "," in s and not _town_token(s.split(",", 1)[1]) and "@" not in s:
        return proper_case(s)[:200]                        # words after a comma that aren't a town: not an address, as said
    part = street_part(s)
    found = ""
    toks = part.split()
    for t in TOWNS:                                        # a known town at its end
        n = len(t)
        if len(toks) > n and tuple(w.lower() for w in toks[-n:]) == t \
                and any(not _house_no(w) for w in toks[:-n]):
            part, found = " ".join(toks[:-n]), town_label(" ".join(toks[-n:]))
            if not typed:                                  # heard "... Example Avenue in Rye Brook": no stray "In"
                part = re.sub(r"[\s,]+in(?:\s+the\s+(?:village|town|city)\s+of)?$", "", part, flags=re.I)
            break
    if not found:
        head = re.split(r"\s:\s|@", s)[0]
        found = next((town_label(x) for x in [*re.findall(r"\(([^)]*)\)", s), *s.split(",")[1:2],
                                              *re.findall(r"\b[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+\b", head),
                                              *re.findall(r"\b[A-Z0-9]+(?:_[A-Z0-9]+)+\s*$", s)]   # "... : @PLACE TOWN_V"
                      if _town_token(x)), "")
    hint = _feed_town(town)
    named_elsewhere = bool(hint) and not known_town(" ".join(hint))    # the feed's own town, one this CAD doesn't know
    if hint and (not found or named_elsewhere):            # a feed's town: as given, known here or not
        toks = part.split()
        while named_elsewhere and len(toks) > len(hint) + 1 and toks[-1].lower() in STATE_CODES \
                and [w.lower() for w in toks[-len(hint) - 1:-1]] == hint:
            toks = toks[:-1]                               # "... STAMFORD CT": the state after the town
        rest = " ".join(toks[:-len(hint)]) if len(toks) > len(hint) else ""
        if [w.lower() for w in toks[-len(hint):]] == hint and (place_key(rest) or (None,))[0] in ("addr", "x") \
                and (place_key(rest)[0] == "x" or place_key(rest)[4]):
            part = rest                                    # the feed's town typed at the end: said once (a named street left)
        if not found:
            found = town_label(" ".join(hint)) if named_elsewhere else town_label(town)
    frac = FRACTION.match(part)                            # "12 1/2 EXAMPLE AVE": a house number, not an intersection
    if frac:
        part = f"{frac.group(1)}{part[frac.end():]}"
    parsed = [_street_words(p) for p in INTERSECTION.split(part) if p.strip()] if part else []
    parsed = [_street_words(p, spell=True) if w and w[0] in DIRECTIONS and _spelled(w) else (n, w, t)
              for p, (n, w, t) in zip([p for p in INTERSECTION.split(part) if p.strip()], parsed)]
    if frac and parsed and parsed[0][0]:
        parsed[0] = (f"{parsed[0][0]} 1/2", *parsed[0][1:])
    if not typed and parsed and not any(num or _cut([ABBR.get(w.lower(), w.lower()) for w in words])
                                        for num, words, _ in parsed):   # heard words with no house number and no
        return (proper_case(s) + (f", {found}" if found and not s.lower().endswith(found.lower()) else ""))[:200]  # suffix
    if typed and not found and parsed and parsed[-1][2]:
        found, rest = _tail_town(parsed[-1][2])            # "... SAMPLE AVE OTHERTOWN": the county types the town last
        parsed[-1] = (parsed[-1][0], parsed[-1][1], rest)
    if not found and "," in (geo_label or ""):
        found = town_label(geo_label.rsplit(",", 1)[1])
    guess = guess and not named_elsewhere                  # (the feed named its town: nothing is guessed over it)
    if not found and parsed and guess:
        inside = {str(t).lower() for t in within or ()}
        where = [t for t in _street_towns(" ".join(x for x in (parsed[0][0].split(" ")[0], *parsed[0][1]) if x))
                 if not inside or t in inside]
        found = town_label(where[0]) if len(where) == 1 else ""
    if not found and guess and str(fallback or "").strip():
        found = town_label(fallback)
    look = [t for t in dict.fromkeys([found.lower(), *(str(t).lower() for t in within or ())]) if t]
    streets = []
    for num, words, tail in parsed:
        if words or num:
            text = _canonical(num, words, look) or proper_case(" ".join(x for x in (num, *words) if x))
            streets.append(text + (f" {proper_case(' '.join(tail))}" if tail else ""))
    if streets:
        text = " & ".join(streets)
        unit, place = location_extras(s, typed)
        more = text + (f" {unit}" if unit else "")
        if unit and not text.lower().endswith(unit.lower()) and same_place(more, text) \
                and place_key(more) == place_key(text):
            text = more                                    # (only a unit that leaves the street what it is)
        if place and place.lower() not in text.lower():
            text += f" ({place})"
    else:
        m = re.search(r"@\s*([^():;\[\],@]+)", s)
        name = " ".join(re.split(r"\s+-\s+", m.group(1))[0].split()) if m else ""
        text = f"@ {proper_case(name)}" if name else proper_case(s)
    if found and text.lower().endswith(", " + found.lower()):
        found = ""                                         # it says so already
    return (text + (f", {found}" if found else ""))[:200]


def checked_location(raw: str, normal: str) -> str:
    """normal_location's result when it is the same place as the text it came from (same_place, or both no place at
    all) with the same house numbers ("12 1/2" never becomes "12 1 & 2"), else the text as shown_location writes it:
    a reading that would move the call is never stored."""
    if normal and (same_place(raw, normal) or (place_key(raw) is None and place_key(normal) is None)) \
            and _numbers(raw) == _numbers(normal):
        return normal
    return shown_location(raw)


def _numbers(s: str) -> list[str]:
    """The house numbers of a location's street part, as written: '12 1/2 EXAMPLE AVE' -> ['12 1/2']; '12A SAMPLE LN &
    3RD ST' -> ['12a', '']: one per street, '' for none (a street's own digits, "3RD", "US 1", are its name)."""
    part = street_part(s)
    for t in TOWNS:
        toks = part.split()
        if len(toks) > len(t) and tuple(w.lower() for w in toks[-len(t):]) == t:
            part = " ".join(toks[:-len(t)])
            break
    f = FRACTION.match(part)
    if f:
        return [f"{f.group(1)} 1/2"]
    out = []
    for piece in INTERSECTION.split(part):
        m = re.match(r"\s*(\d+[a-z]?(?:-\d+[a-z]?)?)\s+\S", piece, re.I)
        out.append(m.group(1).lower() if m and _house_no(m.group(1)) else "")
    return out


def key_address(inc, fed: bool) -> str:
    """The location an incident's address keys are made from (sizeup/cad/addrkey.py, AddressHistory.key_of): exactly
    what its address was before addresses were stored normalised, so no key changes. A feed's (fed): shown_location of
    its text; a page's: its heard words; a person's (no address_raw): the address itself."""
    try:
        raw = inc["address_raw"]
    except (KeyError, IndexError):
        raw = ""
    if not raw:
        return inc["address"] or ""
    return shown_location(raw) if fed else raw


def match_address(inc) -> str:
    """The location matching reads for an incident: the text its address was made from (address_raw: a feed's, a
    page's), else its address (a person's, or one from before address_raw)."""
    try:
        raw = inc["address_raw"]
    except (KeyError, IndexError):
        raw = ""
    return raw or inc["address"] or ""


# Display casing (proper_case): words kept upper case, a few lower case inside a name, route designators, "Mac" names
# that are surely "Mac" (most "MAC..." words are not: Mack, Macy, Macon), and the endings an ordinal takes.
CASE_UPPER = {"n", "s", "e", "w", "ne", "nw", "se", "sw", "nb", "sb", "eb", "wb", "mm", "ymca", "ywca", "usps", "po",
              "hq", "ii", "iii", "iv"}
CASE_LOWER = {"of", "the", "and", "at", "on", "in", "by", "for", "to"}
ROUTE_PREFIX = {"us", "ny", "nys", "rt", "rte", "sr", "cr", "ct", "i"}
MAC_NAMES = {"macarthur", "macdonald", "macdougal", "macdougall", "macgregor", "maclean", "macleod", "macneil"}
_WORD = re.compile(r"[A-Za-z0-9]+(?:['\u2019_][A-Za-z0-9]+)*")


def _cap(w: str) -> str:
    """One plain word: 'EXAMPLE' -> 'Example', 'MCKINLEY' -> 'McKinley', '1ST' -> '1st', '12A' -> '12A'."""
    low = w.lower()
    if re.fullmatch(r"\d+(?:st|nd|rd|th)", low):
        return low
    if any(c.isdigit() for c in w):
        return w.upper()
    if low in CASE_UPPER or len(w) == 1:
        return w.upper()
    if low.startswith("mc") and len(low) > 3:
        return "Mc" + low[2:].capitalize()
    if low in MAC_NAMES:
        return "Mac" + low[3:].capitalize()
    return low.capitalize()


def _case_word(w: str, first: bool, prev: str, nxt: str) -> str:
    if "_" in w:                                           # SAMPLE_VILLAGE: a town token, its words
        return _town_shown(w.split("_"))
    if "'" in w or "\u2019" in w:                         # O'BRIEN -> O'Brien, MARY'S -> Mary's
        q = "'" if "'" in w else "\u2019"
        head, _, tail = w.partition(q)
        if len(head) == 1 and head.lower() in ("o", "d"):
            return head.upper() + q + _cap(tail)
        return _cap(head) + q + tail.lower()
    low = w.lower()
    if low in ROUTE_PREFIX and re.fullmatch(r"\d+[a-z]?", nxt, re.I) and not (prev and prev.isalpha()):
        return w.upper()                                   # US 1, NY 120A, RT 1, I 287 (not '12 SAMPLE CT 3')
    m = re.fullmatch(r"(i|us|ny|rt|rte|sr|cr)(\d+[a-z]?)", low)
    if m:                                                  # I287 -> I287, US1 -> US1
        return w.upper()
    if low in CASE_LOWER and not first:
        return low
    return _cap(w)


def proper_case(s: str) -> str:
    """A location as people write it, for display: '12 N EXAMPLE AVE APT 3B' -> '12 N Example Ave Apt 3B', 'A AVE / B
    ST' -> 'A Ave / B St', '1ST ST' -> '1st St', 'MCKINLEY PL' -> 'McKinley Pl', "O'BRIEN LN" -> "O'Brien Ln", 'US 1',
    'I-287', 'NY 120A' as they are, 'SAMPLE_VILLAGE' / 'sample village' -> 'Sample Village' (a listed town as the list
    spells it). A word already in mixed case ('McKinley') is left as it is. Spaces collapsed."""
    s = " ".join((s or "").split())
    words = list(_WORD.finditer(s))
    out, at = [], 0
    for i, m in enumerate(words):
        gap, w = s[at:m.start()], m.group(0)
        first = (i == 0 or bool(re.search(r"[@:/&(\[;,]", gap)) or gap == " - "    # a name starts: "12 The Crossway"
                 or (gap == " " and bool(re.fullmatch(r"\d+[a-z]?", words[i - 1].group(0), re.I))))
        prev = words[i - 1].group(0) if i and not gap.strip() else ""
        nxt = words[i + 1].group(0) if i + 1 < len(words) and s[m.end():words[i + 1].start()] in (" ", "-") else ""
        out.append(gap + (_case_word(w, first, prev, nxt) if w in (w.upper(), w.lower()) else w))
        at = m.end()
    return "".join(out) + s[at:]


def _place_only(s: str) -> frozenset:
    """'@SAMPLE SCHOOL' / '12 : @SAMPLE SCHOOL - ...' -> {'sample', 'school'}: a named place's words, when that is all."""
    m = re.search(r"@\s*([^():;\[\],@]+)", s or "")
    if not m:
        return frozenset()
    name = re.split(r"\s+-\s+", m.group(1))[0]
    return frozenset(PLACE_ABBR.get(w, w) for w in re.findall(r"[a-z0-9]+", name.lower()) if w not in NOISE)


def place_key(s: str):
    """('addr', number, pre, suffix, name, post) for a street address, ('x', {streets}) for an intersection, ('place',
    {words}) for a named place with no street ("@SAMPLE SCHOOL"), None for nothing usable (street_part() first)."""
    part = street_part(s)
    if part:
        parts = [p for p in INTERSECTION.split(part) if p.strip()]
        if len(parts) >= 2:
            streets = frozenset(x[1:] for x in (_street(p) for p in parts) if x[3])
            return ("x", streets) if len(streets) >= 2 else None
        num, pre, suffix, name, post = _street(part)
        if name:
            return ("addr", num, pre, suffix, name, post)
    words = _place_only(s)
    return ("place", words) if words else None


# a numbered road or a parkway: the direction after it is the way of travel, never part of the street's name
ROAD_WORDS = frozenset("route rt rte highway hwy parkway pkwy interstate expressway expy thruway".split())


def _way_of_travel(street: tuple) -> bool:
    _, suffix, name, _ = street
    return suffix in ("hwy", "pkwy") or any(w.isdigit() or w in ROAD_WORDS for w in name)


def _either_end(a: tuple, b: tuple) -> bool:
    """(pre, suffix, name, post) twice: a direction before the name and after the suffix say the same of both ("N
    Sample Dr", "Sample Dr N"): not on a numbered road or a parkway, nor when either has one at each end."""
    return not ((a[0] and a[3]) or (b[0] and b[3]) or _way_of_travel(a) or _way_of_travel(b))


def same_dirs(a: tuple, b: tuple) -> bool:
    """(pre, suffix, name, post) twice: the same directions said on both, at either end (_either_end)."""
    return (a[0], a[3]) == (b[0], b[3]) or (_either_end(a, b) and a[0] | a[3] == b[0] | b[3])


def dirs_agree(a: tuple, b: tuple) -> bool:
    """(pre, suffix, name, post) twice: no two directions against each other. At either end (_either_end) one may be
    missing on one side; on a numbered road or a parkway only one before the name may."""
    (pa, _, _, qa), (pb, _, _, qb) = a, b
    if (not pa or not pb or pa == pb) and qa == qb:
        return True
    da, db = pa | qa, pb | qb
    return _either_end(a, b) and (not da or not db or da == db)


def _listed(street: tuple, known: list) -> tuple | None:
    """A said street (pre, suffix, name, post) among a street list's of its name: as said, else with its direction at
    the other end; None when the list has neither."""
    if street in known:
        return street
    return next((st for st in known if st[1] == street[1] and same_dirs(st, street)), None)


def _mapped_apart(a: tuple, b: tuple, towns=()) -> bool:
    """Directions said differently (one missing counts), and a town's street list (these towns'; with none said, any)
    has each as a street of its own ("Sample St" and "Sample St N"): two streets, never the same place. A direction at
    the other end of the one the list has is still that street (_listed)."""
    if (a[0], a[3]) == (b[0], b[3]):
        return False
    said = [str(t).lower() for t in towns or () if t]
    suffix = a[1] or b[1]
    by: dict[tuple, list] = {}                       # (town, suffix) -> the streets of these names
    for name in {a[2], b[2]}:
        for t, st, _ in _by_name(name):
            if (not said or t in said) and (not suffix or st[1] == suffix):
                by.setdefault((t, st[1]), []).append((st[0], st[1], a[2], st[3]))
    for (_, kind), known in by.items():
        one, other = _listed((a[0], kind, a[2], a[3]), known), _listed((b[0], kind, a[2], b[3]), known)
        if one is not None and other is not None and one != other:
            return True
    return False


def twin_names(a: tuple, b: tuple, towns=()) -> bool:
    """(pre, suffix, name, post) twice: the two names are one street's two spellings (set_streets: TWINS), in one of
    these towns; with none said, in some town, and no town listing both names has them as two streets."""
    (pa, sa, na, qa), (pb, sb, nb, qb) = a, b
    if na == nb or not TWINS:
        return False
    if qa != qb and dirs_agree(a, b):          # the lists have one end: ask with both written each way
        return any(twin_names((p, sa, na, q), (p, sb, nb, q), towns) for p, q in ((pa, qa), (pb, qb)) if p or q)

    def twins(t: str) -> bool:
        got = TWINS.get(t, {})
        x = got.get((pa or pb, sa or sb, qa, na))
        return x is not None and x == got.get((pb or pa, sb or sa, qb, nb))

    said = [str(t).lower() for t in towns or () if t]
    if said:
        return any(twins(t) for t in said)
    return any(twins(t) for t in TWINS) and all(
        twins(t) or not {na, nb} <= {st[2] for _, st, _ in rows} for t, rows in STREETS.items())


def _same_street(a, b, towns=()) -> bool:
    """(pre, suffix, name, post) twice: the same name (or one street's two spellings in towns: twin_names); no two
    directions against each other (dirs_agree), and none said differently where the map has both (_mapped_apart); a
    missing suffix is fine, two different ones are not."""
    (_, sa, na, _), (_, sb, nb, _) = a, b
    return (dirs_agree(a, b) and (not sa or not sb or sa == sb) and (na == nb or twin_names(a, b, towns))
            and not _mapped_apart(a, b, towns))


def same_place(a: str, b: str) -> bool:
    """Strict: the same house number and street ('12 Example Ave' = '12 EXAMPLE AVENUE APT 3'), the same intersection,
    or the same named place; never '14 Example Ave', 'S Example Ave' for 'N Example Ave' or for 'Example Ave N', '12
    Park Ave Ext' for '12 Park Ave', 'Example Ave' for '12 Example Ave', an intersection or a named place for a
    numbered address. 'N Example Ave' is 'Example Ave N' and 'Example Ave' (dirs_agree), unless a town's map has the two
    as streets of their own (_mapped_apart).
    Two highway locations by mile marker (sizeup/dispatch.py highway: 'I-999 SB MM 5.7' and 'I999 SB 5.7'): the same
    route and marker, and direction when both say one (same_marker), whatever the town."""
    ha, hb = highway(a), highway(b)
    if ha is not None and hb is not None:
        return same_marker(ha, hb)
    ka, kb = place_key(a), place_key(b)
    if ka is None or kb is None or ka[0] != kb[0]:
        return False
    ta, tb = _town(a), _town(b)
    if ta and tb and ta != tb:
        return False                                       # the same address in two known towns
    if ka[0] == "place":
        return ka[1] == kb[1]
    towns = (ta or tb,)
    if ka[0] == "x":
        return len(ka[1]) == len(kb[1]) and all(any(_same_street(x, y, towns) for y in kb[1]) for x in ka[1])
    if not houserange.same_number(ka[1], kb[1]):
        return False                                       # (a range holds each of its numbers: "14-16" is 16's)
    return _same_street(ka[2:], kb[2:], towns)


def two_streets(a: str, b: str) -> bool:
    """Two addresses on streets that differ only by a direction ("12 Sample St" / "12 North Sample Street", "12 Sample
    St North"), each a street of its own on the map: same_place takes them for one, and whoever keeps what was heard
    must not."""
    x, y = place_key(a), place_key(b)
    if x is None or y is None or x[0] != "addr" or y[0] != "addr" or x[4] != y[4] or (x[2], x[5]) == (y[2], y[5]):
        return False
    known = [st for _t, st, _w in _by_name(x[4])]
    one, other = _listed(x[2:], known), _listed(y[2:], known)
    return one is not None and other is not None and one != other


def street_of(s: str) -> tuple[bool, tuple] | None:
    """(has a house number, (pre, suffix, name, post)) for a street address with a suffix ('9 Example Ter', 'Example
    Terrace'); None for anything else (an intersection, a named place, a street with no suffix: too loose)."""
    k = place_key(s)
    if k is None or k[0] != "addr" or not k[3]:
        return None
    return bool(k[1]), k[2:]


# a page's words naming an aircraft ("Tower 2", a rig, is taken out first: no control tower)
AIRCRAFT = re.compile(r"\b(?:aircraft|airplane|airliner|plane|jet|helicopter|chopper|cessna|boeing|airbus|gulfstream|"
                      r"learjet|pilot|inbound|on final|on approach|runway|taxiway|tarmac|hangar)\b")
# "man down", "male down": only "down"; EMS asked for, not a call for it
PERSON_DOWN = re.compile(r"\b(?:man|mail|male|woman|female|person|party|subject|patient|worker) (?:is )?down\b")
ASKS_EMS = re.compile(r"\b(?:request\w*|need\w*)(?: for)? ems\b")
PAIN = re.compile(r"(?<!chest )\bpains?\b")              # ... its pain, in the same phrase as the person down


def page_kind(data: dict) -> tuple[str, str]:
    """A page's (type, subtype) as matching reads it: ('', '') for an Airport type that came only from the page naming the
    airport ("County Airport parking garage, commercial alarm": a place), with no alert, aircraft or airport event."""
    f = data.get("f") or {}
    typ, sub = str(f.get("type") or ""), str(f.get("subtype") or "")
    if typ == "AIRPORT" and not sub and str(f.get("type_note") or "").startswith("airport named on the page") \
            and data.get("type_heard") != "Airport alert" \
            and not AIRCRAFT.search(pagenest.APPARATUS_SAID.sub(" , ", _norm(" . ".join(data.get("lines") or [])))):
        return "", ""
    return typ, sub


def halved(s: str) -> str | None:
    """A house number heard doubled ("17, 17 Example Lane" read as "1717 Example Lane"): the location with its half
    ("17 Example Lane"); None when the number isn't an exact doubling (abab -> ab) of at least two digits each (11 is
    never 1). Only ever for a page's (speech-to-text) location, never a feed's typed one (same_place_halved)."""
    part = street_part(s)
    m = re.match(r"(\d+)(\s.*)$", part)
    if not m:
        return None
    n = m.group(1)
    h = len(n) // 2
    if len(n) < 4 or len(n) % 2 or n[:h] != n[h:] or n[0] == "0":
        return None
    return n[:h] + m.group(2)


def same_place_halved(a: str, b: str, heard_a: bool = True, heard_b: bool = True) -> bool:
    """Not the same place as written, but the same once one side's doubled house number is halved (#365). heard_x: that
    location came from a page (speech-to-text); a feed's typed number is never halved."""
    if same_place(a, b):
        return False
    ha, hb = halved(a) if heard_a else None, halved(b) if heard_b else None
    return bool((ha and same_place(ha, b)) or (hb and same_place(a, hb)))


_CROSS: dict = {}                                  # cross_as_mapped's answers per street list ("of": that list, None: its names)
# a further page's words that say nothing new (_more_said): the dispatcher's name, "cross streets", these words, and
# the time and dispatcher number the page ends on ("1845 691", "time out 1431")
MORE_PLAIN = re.compile(r"\b(?:(?:60|6|6th|six|sixth) )?control\b|\bcross(?:es)? streets?\b|\bfire department\b")
MORE_END = re.compile(r"(?:\btime(?: out)? )?\b(?:[01]\d|2[0-3]):?[0-5]\d\b(?: hours\b)?(?:[ ,.:;]*\d+)*[ ,.:;]*$")
MORE_WORDS = frozenset("respond responding to at on in the of and between".split())
MORE_DIRECTIONS = {w: f"(?:{a}|{b})" for a, b in (("n", "north"), ("s", "south"), ("e", "east"), ("w", "west"))
                   for w in (a, b)}                             # a direction as written and as said
STREETS: dict[str, list[tuple[str, tuple, str]]] = {}   # town -> [(name words, (pre, suffix, name, post), as written)]: the gazetteer's
_UNINDEXED: frozenset = frozenset()    # known streets whose name is only "the" and a suffix ("The Avenue"), as written
                                                   # streets (set_streets); empty: no street list, no snapping
APPARATUS: set[str] = set()                        # the board's units, norm_unit (set_apparatus): run-together splits
# town -> {(pre, suffix, post, name words): the county's name words}: the names that are one street's two spellings there
TWINS: dict[str, dict[tuple, frozenset]] = {}       # (of the STREETS there now; empty until they are worked out)
_SWAP = threading.Lock()                           # held only while the lists or their twins are put in place
_asked, _in = 0, 0                                 # set_streets calls so far, and the one whose lists are STREETS
TWIN_PACE_N = 32                                   # _find_twins: names between two calls of pace()


def _twin_spelling(a: frozenset, b: frozenset) -> bool:
    """Two names near enough to be one street's two spellings: one letter apart (pagematch.one_letter_name), or the
    same letters once split words are joined and doubled letters folded ("Sample Wood" / "Samplewoodd"). Never digits."""
    if pagematch.one_letter_name(a, b):
        return True
    sa, sb = pagematch.spellings(a), pagematch.spellings(b)
    return all(x.isalpha() for x in sa | sb) and bool({fold(x) for x in sa} & {fold(y) for y in sb})


def _find_twins(town: str, rows: list, ground, pace=None) -> dict[tuple, frozenset]:
    """One town's twins (TWINS' value) from its streets (rows: STREETS'): names with the same directions and suffix,
    _twin_spelling, on the same ground (ground.same_ground: the gazetteer's lines and address points). The county's
    spelling: the one with most of its address points there. pace(): called every TWIN_PACE_N names."""
    kinds: dict[tuple, dict[frozenset, list[str]]] = {}
    for _, (pre, suffix, name, post), written in rows:
        kinds.setdefault((pre, suffix, post), {}).setdefault(name, []).append(written)
    out: dict[tuple, frozenset] = {}
    for (pre, suffix, post), names in kinds.items():
        size = {n: len("".join(n)) for n in names}
        order = sorted(names, key=lambda n: (size[n], sorted(n)))
        group = {n: {n} for n in order}
        for i, a in enumerate(order):
            if pace is not None and i % TWIN_PACE_N == 0:
                pace()
            for b in order[i + 1:]:
                if size[b] - size[a] > 2:                  # (by length: nothing longer is a spelling of it)
                    break
                if _twin_spelling(a, b) and ground.same_ground(town, names[a], names[b]):
                    both = group[a] | group[b]
                    for n in both:
                        group[n] = both
        for n in order:
            if len(group[n]) > 1:
                county = max(group[n], key=lambda x: (ground.address_points(town, names[x]), sorted(x)))
                out[(pre, suffix, post, n)] = county
    return out


def _street_rows(by_town) -> tuple[dict, frozenset]:
    """(STREETS' value, _UNINDEXED's) for {town: [street name]}, with the towns known now (set_towns)."""
    out: dict[str, list[tuple[str, tuple, str]]] = {}
    unindexed: set[str] = set()
    for town, names in (by_town or {}).items():
        for n in names or ():
            num, pre, suffix, name, post = _street(str(n))
            if name and not num:
                out.setdefault(str(town).lower(), []).append((" ".join(sorted(name)), (pre, suffix, name, post), str(n).strip()))
            elif not name and not num and str(n).strip():
                unindexed.add(str(n).strip())      # "The Avenue": known, as written (alert_location's _known_street)
    return out, frozenset(unindexed)


def _all_twins(rows: dict, shown: dict, ground, pace=None) -> dict[str, dict[tuple, frozenset]]:
    """TWINS' value for these rows (STREETS'). shown: {town: as the ground writes it}."""
    return {t: got for t, r in rows.items() if (got := _find_twins(shown[t], r, ground, pace))}


def _shown_towns(by_town) -> dict[str, str]:
    return {str(t).lower(): t for t in by_town or {}}


def warm_twins(by_town, ground, pace=None) -> tuple:
    """The twins worked out ahead (the hub's standby: sizeup/app.py warm_matching), with what they were made from: for
    set_streets, which uses them only for the same ground and the same streets. Nothing is put in place here."""
    rows, shown = _street_rows(by_town)[0], _shown_towns(by_town)
    return ground, shown, rows, _all_twins(rows, shown, ground, pace)


def _rest() -> None:
    time.sleep(0.005)


def set_streets(by_town, ground=None, warm: tuple | None = None, background: bool = False,
                log: Callable[[str], None] = print) -> threading.Thread | None:
    """The known streets of each town ({town: [street name]}, the gazetteer's: sizeup/geo/gazetteer.py), in place at
    once. ground: what says two of them lie on each other (the gazetteer: same_ground, address_points) for TWINS; None:
    no twins. The twins take seconds: from warm (warm_twins) when it is these streets on this ground, else worked out
    here, or with background on a thread of their own (returned), and put in place whole when done. Until then there are
    none: two spellings are two streets. Twins are never put beside another list than theirs, nor a list over a later one."""
    global STREETS, TWINS, _UNINDEXED, _asked, _in
    with _SWAP:
        _asked += 1
        mine = _asked
    rows, unindexed = _street_rows(by_town)
    shown = _shown_towns(by_town)
    ready = warm is not None and ground is not None and warm[0] is ground and warm[1] == shown and warm[2] == rows
    with _SWAP:
        if mine < _in:
            return None                            # a later call's lists are in already
        _in = mine
        TWINS = {}                                 # (first: the old list's never go with the new list)
        STREETS, _UNINDEXED = rows, unindexed
        if ready:
            TWINS = warm[3]
    if ground is None or ready:
        return None

    def work(pace=None) -> None:
        global TWINS
        got = _all_twins(rows, shown, ground, pace)
        with _SWAP:
            if STREETS is rows:                    # (else: another list came meanwhile)
                TWINS = got

    def behind() -> None:
        t0 = time.monotonic()
        try:
            work(_rest)
            log(f"incident sources: street twins worked out in {time.monotonic() - t0:.1f} s, after the street lists")
        except Exception as e:  # noqa: BLE001 - no twins: two spellings stay two streets
            log(f"incident sources: street twins: {type(e).__name__}")
    if not background:
        work()
        return None
    th = threading.Thread(target=behind, name="street-twins", daemon=True)
    th.start()
    return th


def set_apparatus(codes) -> None:
    global APPARATUS
    APPARATUS = {norm_unit(c) for c in codes or () if isinstance(c, str) and norm_unit(c)}


def split_units(units) -> list[str]:
    """A unit list with run-together apparatus split ("Engine 6158": Engine 61 and Engine 58, both on the board)."""
    return split_joined(units, APPARATUS) if APPARATUS else list(units or ())


def _fits(a: tuple, b: tuple) -> bool:
    """(pre, suffix, name, post) twice, the names aside: directions and suffix as _same_street has them."""
    return dirs_agree(a, b) and (not a[1] or not b[1] or a[1] == b[1])


def snap_street(location: str, town: str | tuple = "") -> tuple[str, tuple | None]:
    """The known street (pre, suffix, name, post) a location's street is, in that town (or towns; any known town's
    when none given): ("snap", street) for one clear best (fuzzy.snap), ("ambiguous", None) for two near it, ("none", None) for
    nothing close, ("unknown", None) with no street list there."""
    k = place_key(location)
    if k is None or k[0] != "addr":
        return "none", None
    towns = ([str(t).lower() for t in town] if isinstance(town, (tuple, list)) else [town.lower()] if town else
             sorted(t for t in STREETS if not TOWN_OF or t in TOWN_OF.values()) or sorted(STREETS))
    fits = [(t, n, st) for t in towns for n, st, _ in STREETS.get(t, ()) if _fits(k[2:], st)]
    exact = {(t, st[1], st[2]) for t, _, st in fits if same_dirs(k[2:], st)}    # (else "Sample St" is near two)
    known = [(n, (st[0], st[1], TWINS.get(t, {}).get((st[0], st[1], st[3], st[2]), st[2]), st[3]))   # twins: one street
             for t, n, st in fits if same_dirs(k[2:], st) or (t, st[1], st[2]) not in exact]
    if not any(t in STREETS for t in towns):
        return "unknown", None
    return snap(" ".join(sorted(k[4])), known)


def snapped(location: str, town: str | tuple = "") -> str:
    """A heard location with its street as the gazetteer spells it ("220 Samplewerth Place" -> "220 Sampleworth Pl,
    Rye Brook": the town too when that street is in only one of the towns looked in), only for one clear best; ""
    otherwise (none close, two near, the same already, no street list)."""
    how, st = snap_street(location, town)
    k = place_key(location)
    if how != "snap" or k is None or _same_street(k[2:], st):
        return ""
    looked = ([str(t).lower() for t in town] if isinstance(town, (tuple, list)) else [town.lower()] if town else list(STREETS))
    where = [t for t in looked if any(s2 == st for _, s2, _ in STREETS.get(t, ()))]
    written = next((w for t in where for _, s2, w in STREETS[t] if s2 == st), "")
    if not written:
        return ""
    there = f", {where[0].title().replace(' Of ', ' of ')}" if len(where) == 1 and not _town(location) else ""
    return f"{k[1]} {written}".strip() + there


def heard_place(heard: str, typed: str, towns=()) -> str:
    """A page's heard address against a typed one (a feed's) whose street speech-to-text misheard: the heard name is
    not the typed one but alike (fuzzy.name_sim), suffix agreeing. towns: where the page may be (its tones' towns, the
    feed's town): the heard street is snapped over their known streets (snap_street).
      "num"    may join: the heard street snaps to the feed's street ("snap", never "unknown"), the directions are the
               same on both sides (none missing), and the house number is the same, misread (fuzzy.misread: a digit
               inserted or dropped), halved, or missing on one side
      "other"  that misheard street, another house number
      "weak"   alike, but not sure it is that street (no street list, two near it, a direction missing): a note at most
      ""       not a misheard street: the same name as typed (an exactly right street with another number is another
               place: the strict rules decide), another street, another town, a known street the page names exactly that
               isn't the feed's, an intersection or a named place"""
    kh, kt = place_key(heard), place_key(typed)
    if not kh or not kt or kh[0] != "addr" or kt[0] != "addr" or not _towns_agree(heard, typed):
        return ""
    hn, tn = " ".join(sorted(kh[4])), " ".join(sorted(kt[4]))
    where = tuple(dict.fromkeys(t for t in (_town(heard), *towns, _town(typed)) if t))
    if hn == tn or twin_names(kh[2:], kt[2:], where) or not _fits(kh[2:], kt[2:]) or name_sim(hn, tn) < STREET_SIM:
        return ""                                          # (one street as typed: the strict rules decide)
    if any(n == hn and not _same_street(st, kt[2:], where) for t in where for n, st, _ in STREETS.get(str(t).lower(), ())):
        return ""                                          # the page names another known street, as it is spelled
    how, st = snap_street(heard, where)
    if how == "snap":
        how_t, st_t = snap_street(typed, where)
        if (st_t if how_t == "snap" else None) != st and not _same_street(st, kt[2:], where):
            return ""                                      # the heard street is another known one
    nh, nt = kh[1], kt[1]
    half = halved(heard)
    nh2 = place_key(half)[1] if half else ""
    if not (houserange.same_number(nh, nt) or not nh or not nt or any(misread(a, b) for a, b in _number_pairs(nh, nt))
            or (nh2 and houserange.same_number(nh2, nt))):
        return "other"
    sure = how == "snap" and same_dirs(kh[2:], kt[2:])
    return "num" if sure else "weak"


def _number_pairs(heard: str, typed: str) -> list[tuple[str, str]]:
    """A heard and a typed house number as pairs of single numbers: a range (sizeup/geo/houserange.py) as each of its
    numbers ("16", "14-16" -> ("16", "14"), ("16", "16"))."""
    rh, rt = houserange.parse_number(heard), houserange.parse_number(typed)
    hs = sorted(rh.labels()) if rh else [heard]
    ts = sorted(rt.labels()) if rt else [typed]
    return [(a, b) for a in hs for b in ts]


def one_letter_street(heard: tuple, typed: tuple, towns) -> bool:
    """A page's street (place_key) one letter off a feed's (pagematch.one_letter_name), sure enough to join on
    (pagematch one_letter): the same directions before and after and the same suffix, said on both; a street list for
    every one of those towns (one without: nobody can tell it isn't another street there) and the feed's street on it;
    and no other street there (any suffix) as close to the heard name, either run together in any order
    (pagematch.spellings: "Sample Fird" is "Samplefird"): the same, one edit or the same folded, or within SNAP_MARGIN
    of the feed's street's similarity (fuzzy.name_sim)."""
    if heard is None or typed is None or heard[0] != "addr" or typed[0] != "addr":
        return False
    (_, _, _, hs, hn, _), (_, _, _, ts, tn, _) = heard, typed
    if not (hs and hs == ts and same_dirs(heard[2:], typed[2:])) or not pagematch.one_letter_name(hn, tn):
        return False
    towns = list(dict.fromkeys(str(x).lower() for x in towns or () if x))
    if not towns or any(t not in STREETS for t in towns):
        return False                                       # a town with no street list: unsure
    known = [st for t in towns for _, st, _ in STREETS[t]]
    if not any(st[2] == tn and _same_street(st, typed[2:], towns) for st in known):
        return False                                       # the feed's street not on the map there: unsure
    said = pagematch.spellings(hn)
    near = max(name_sim(a, b) for a in said for b in pagematch.spellings(tn))
    return not any(a == b or pagematch.one_edit(a, b) or fold(a) == fold(b) or name_sim(a, b) >= near - SNAP_MARGIN
                   for st in known if st[2] != tn and not twin_names(st, typed[2:], towns)
                   for b in pagematch.spellings(st[2]) for a in said)


def cross_as_mapped(name: frozenset):
    """A cross street a page says (_street's name words) as the map spells it: the name when the map has it (any
    town), else the one known street it snaps to (fuzzy.snap); the name as said when two are near it or there is no
    street list; None when it is near no known street (garbled: no evidence)."""
    if not STREETS:
        return name
    if _CROSS.get("of") is not STREETS:                    # another street list: answered afresh
        _CROSS.clear()
        _CROSS["of"], _CROSS[None] = STREETS, {st[2] for rows in STREETS.values() for _, st, _ in rows}
    if name not in _CROSS:                                 # (each name once per street list: snap reads them all)
        known = _CROSS[None]
        if name in known:
            _CROSS[name] = name
        else:
            how, got = snap(" ".join(sorted(name)), [(" ".join(sorted(k)), k) for k in known])
            _CROSS[name] = got if how == "snap" else name if how == "ambiguous" else None
        while len(_CROSS) > CROSS_CACHE + 2:               # bounded (the list and its names stay)
            _CROSS.pop(next(k for k in _CROSS if k not in (None, "of")))
    return _CROSS[name]


def _town_near(towns, street: tuple, ours=()) -> bool:
    """Two (or more) towns one call may be named by (pagematch "units"): all of them our tones' towns (ours, lower
    case), or the street ((pre, suffix, name, post)) on every one's street list (a border street: the county types one
    town, 60 Control says the other). Unknown towns or no street lists: never."""
    towns = {str(t).lower() for t in towns or () if t}
    ours = {str(t).lower() for t in ours or () if t}
    if len(towns) < 2:
        return False
    if ours and towns <= ours:
        return True
    return all(t in STREETS and any(_same_street(st, street, (t,)) for _, st, _ in STREETS[t]) for t in towns)


def _towns_agree(a: str, b: str) -> bool:
    ta, tb = _town(a), _town(b)
    return not (ta and tb and ta != tb)


def _shown(v) -> str:
    """An extra's value for people: {"Fire": "26-0012"} -> "Fire 26-0012"; [a, b] -> "a, b"; None -> "(none)"."""
    if v is None or v == "" or v == [] or v == {}:
        return "(none)"
    if isinstance(v, dict):
        return "; ".join(f"{k} {_shown(x)}" for k, x in v.items())
    if isinstance(v, list):
        return ", ".join(_shown(x) for x in v)
    return str(v)


def _hm(t: float | None) -> str:
    return datetime.fromtimestamp(t, TZ).strftime("%H:%M:%S") if t else "—"


def _dur(s: float) -> str:
    s = abs(int(round(s)))
    return f"{s // 60}:{s % 60:02d}" if s >= 60 else f"{s} s"


def _ref(inc: dict) -> str:
    return f"#{inc['number'] or inc['id']}"


# One county event, however many runs (see the module's "same event"): its event number is the report's extra
# "event_number" when the adapter gives it, else its event id without the "-2", "-3" an adapter adds for another run
# of one event (another run number, another agency). Only an id of one letter and RUN_ID_DIGITS digits or more, and
# no other dash ("F0000123", "F0000123-2"): a bare number ("26-12"), a short one ("T1-2", "F26-12": another adapter's
# own numbering) is never cut.
RUN_ID_DIGITS = 5
EVENT_ID = re.compile(rf"([A-Za-z]\d{{{RUN_ID_DIGITS},}})(?:-(\d{{1,2}}))?")


def county_type(data: dict | None) -> str:
    """A feed report's own code beside our type: the adapter's extra "county_type" ("MAIN,SUB"), spaces folded."""
    x = (data or {}).get("extra")
    return " ".join(str(x.get("county_type") or "").split()) if isinstance(x, dict) else ""


def feed_event_number(ref: str, data: dict | None = None) -> str:
    """The county event a feed's report is a run of ("F0000123" for "F0000123-2"); "" when it can't be told."""
    x = ((data or {}).get("extra") or {}).get("event_number")
    if isinstance(x, str) and x.strip():
        return x.strip()
    m = EVENT_ID.fullmatch(ref or "")
    return m.group(1) if m else ""


def later_run(ref: str, data: dict, other_ref: str, other: dict) -> bool:
    """Is (ref, data) a later run of its event than (other_ref, other)? Within one id's runs, the higher run suffix
    ("-3" > "-2" > none: the adapter numbers its runs in the order it saw them, whatever time the county stamps on a new
    run); else (another event number, or one suffix) the one dispatched later; else (no times) yes. Never which one
    arrived here last."""
    def disp(d: dict):
        t = d.get("times") or {}
        x = t.get("dispatched") or (min(t.values()) if t else None)
        return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None

    def suffix(r: str) -> int:
        m = EVENT_ID.fullmatch(r or "")
        return int(m.group(2)) if m and m.group(2) else 1

    one, two = EVENT_ID.fullmatch(ref or ""), EVENT_ID.fullmatch(other_ref or "")
    if one and two and one.group(1) == two.group(1) and suffix(ref) != suffix(other_ref):
        return suffix(ref) > suffix(other_ref)                 # (only within one event number: never across two)
    a, b = disp(data), disp(other)
    if a is not None and b is not None and a != b:
        return a > b
    return True


def _report_town(data: dict) -> str:
    """The town a feed's report is in: its extra "town" when the adapter gives one, else the known town its location
    names; '' when neither says."""
    x = (data.get("extra") or {}).get("town") if isinstance(data, dict) else None
    if isinstance(x, str) and x.strip():
        return re.sub(r"(?i)^village of\s+", "", x.strip())     # "Village of Sample": the village's own name
    return _town(str((data or {}).get("location") or ""))


def cross_town_place(a: str, b: str, town_a: str = "", town_b: str = "") -> str:
    """One call run in two of our towns ("cross town"): "same" when the place is proven one (the same exit, or markers
    within CROSS_TOWN_SAME_MILES, on one route and direction both say; the same number and street when that street is in
    only one of the two towns' street lists), "near" when it may be (markers within CROSS_TOWN_MILES; the same number
    and street in both towns' lists or in neither: two streets of one name, or one along the town line), else ""."""
    ha, hb = highway(a), highway(b)
    if ha is not None or hb is not None:
        if ha is None or hb is None or ha.route != hb.route or not ha.dir or ha.dir != hb.dir:
            return ""
        if ha.mile is not None and hb.mile is not None:
            d = abs(ha.mile - hb.mile)
            return "same" if d <= CROSS_TOWN_SAME_MILES + 1e-9 else "near" if d <= CROSS_TOWN_MILES else ""
        return "same" if ha.mile is None and hb.mile is None and ha.exit == hb.exit else ""
    ka, kb = place_key(a), place_key(b)
    if not (ka is not None and kb is not None and ka[0] == kb[0] == "addr" and houserange.same_number(ka[1], kb[1])
            and _same_street(ka[2:], kb[2:])):
        return ""
    has = set(_street_towns(a)) | set(_street_towns(b))
    one = {town_a.lower(), town_b.lower()} & has
    return "same" if town_a and town_b and len(one) == 1 else "near"


def county_ended(data: dict) -> bool:
    """The county closed it: over, and not merely dropped off the list (extra "gone", no in-service time)."""
    return _is_over(data) and ((data.get("times") or {}).get("in_service") is not None
                               or not (data.get("extra") or {}).get("gone"))


def _is_over(data: dict) -> bool:
    """A report of an event not live in its feed any more: closed, or with an in-service time."""
    return bool(data.get("closed")) or (data.get("times") or {}).get("in_service") is not None


def _runs(extra: dict) -> list[str]:
    """'GROUP run' for each run number a report's extra names."""
    r = extra.get("run_numbers") if isinstance(extra, dict) else None
    return [f"{g} {n}" for g, n in r.items() if n] if isinstance(r, dict) else []


class Sources:
    def __init__(self, cad, clock: Callable[[], float] = time.time, log: Callable[[str], None] = print):
        self.cad, self.store, self.clock, self.log = cad, cad.store, clock, log
        self._lock = threading.RLock()
        self._resent_said: set[tuple[str, str]] = set()     # (source, event id): a re-sent older report dropped, said
        self._unplaced_said: set[tuple[int, str]] = set()   # (incident, location): a highway left with no point, said
        self._unplaced_tried: dict[tuple[int, str], tuple] = {}   # ... and the searches it was tried with (_apply)
        # Is the paging decoder up? The hub sets it (the station connected); alone, always.
        self.paging_ok: Callable[[], bool] = lambda: True
        # trigger(reason): tell the station's adapters "poll now" (the app sets it: the runner here, or a job to the
        # station from the hub); None: nothing to tell
        self.trigger: Callable[[str], None] | None = None
        # on_possibly(new_id, other_id): told when two incidents are noted "possibly the same" (#311: the dispatch mode
        # leaves such an incident for a person); None: nobody listens
        self.on_possibly: Callable[[int, int], None] | None = None
        # on_page_moved(card id, incident id): a page's card moved onto another incident (rematch_page, _sweep_pages;
        # #370: its full department / specific units reading goes with it); None: nobody listens
        self.on_page_moved: Callable[[int, int], None] | None = None
        self.on_call_reported = None           # (incident id): a county report was applied to it (#1665)
        # on_page_swept(card, incident id, page record): a page's card a feed's event took (_sweep_pages): the CAD
        # enriches the incident as for a page that joined it (transcript, cross streets, 60 Control mode's units)
        self.on_page_swept: Callable[[dict, int, dict], None] | None = None
        # on_new_feed(type, subtype, address): a feed's NEW event just made an incident (never an update); exactly
        # those three strings (the type's and subtype's names), by design: the ntfy pre-alert (sizeup/cad/feedping.py)
        # carries type and address only
        self.on_new_feed: Callable[[str, str, str], None] | None = None
        # keeps_card(iid, data): is a queued card whose county event is over kept for a person (AutoDispatch.keep_card)
        self.keeps_card: Callable[[int, dict], bool] | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._backfill_thread: threading.Thread | None = None
        with self.store.lock:
            self.store.db.executescript(SCHEMA)
            self.store.db.executescript(feedtypes.SCHEMA)
            for table, col in (("source_health", "received REAL"), ("source_reports", "gone_at REAL"),
                               ("source_reports", "seen_at REAL"),
                               ("source_reports", "over_at REAL"),
                               ("source_health", "bad_since REAL"), ("source_health", "ok_since REAL"),
                               ("source_health", "held_state TEXT"), ("source_health", "held_reason TEXT"),
                               ("source_health", "ok_at REAL"), ("source_health", "stopped INTEGER"),
                               ("source_health", "until REAL"), ("page_merges", "nested INTEGER NOT NULL DEFAULT 0"),
                               ("page_merges", "separate_at REAL"), ("page_merges", "separate_by TEXT NOT NULL DEFAULT ''")):
                have = {r[1] for r in self.store.db.execute(f"PRAGMA table_info({table})")}
                if col.split()[0] not in have:
                    self.store.db.execute(f"ALTER TABLE {table} ADD COLUMN {col}")
        self._towns_for = None
        self._loose: OrderedDict = OrderedDict()     # (clip, incident) -> (digest of what was weighed, the answer)
        self._loose_env: tuple = ()                  # ... and the lists it was weighed with
        self._loose_lock = threading.Lock()
        self._seen_cache: tuple = (None, [])        # feed_types_seen: (what it was worked out from, the rows)
        self._acting_logged: tuple | None = None   # (source, label) of the acting primary last logged
        self._started = clock()                    # a row silent since before this: unknown, not bad (on_health)
        try:
            self._note_acting()
        except Exception:  # noqa: BLE001 - only the log's starting point
            pass
        self._streets_loaded, self._streets_lock = False, threading.Lock()
        self.warm_twins: tuple | None = None       # the standby's (warm_twins), for load_streets; the app sets it
        self.twins_thread: threading.Thread | None = None      # the twins being worked out (load_streets), else None
        self._common: tuple[tuple | None, object] = (None, None)
        self._towns()

    # -- a location that is a place's name (the department's own, the county's common place names among them) ---------

    def _alert(self, loc: str, data: dict | None) -> str:
        """What an alert may say of a feed's location (alert_location): its town field when known, and an "@" place
        only when it is a known one (common_place), by its listed name."""
        def known(name: str) -> str:
            cp = self.common_place("@" + name, data)
            return (cp.get("label") or proper_case(cp.get("name") or "")) if cp else ""
        return alert_location(loc, str(((data or {}).get("extra") or {}).get("town") or ""), place=known)

    def common_place(self, loc: str, data: dict | None = None) -> dict | None:
        """The department's place name a feed's location is, when it is only a name ("@SAMPLE MARINA", "SAMPLE MARINA
        SAMPLE_VILLAGE": nothing else in it) and that name has an address or a point (Settings > Place names, the
        county's common place names: sizeup/cad/commonplaces.py Lookup.find). Never another town's: a town in the text,
        or the feed's own town field (data), must be the name's. None: an address or intersection, or no such name."""
        if not (loc or "").strip() or re.match(r"\s*\d", loc):       # a numbered address: as it is
            return None
        fn = getattr(self.cad, "local_places", None)
        if fn is None:
            return None
        try:
            rows = fn()
        except Exception:  # noqa: BLE001 - no names: the location as it is
            return None
        from sizeup.cad.commonplaces import Lookup
        sig = tuple((r.get("key"), r.get("name"), tuple(r.get("aliases") or ()), r.get("address"), r.get("lat"),
                     r.get("lon"), r.get("muni"), r.get("label"), r.get("at"), r.get("site")) for r in rows)
        if sig != self._common[0]:
            self._common = (sig, Lookup(rows))
        self._towns()

        def strip(words):                              # a known town at the end, or the whole of it
            whole = TOWN_OF.get(tuple(words))
            return ([], whole) if whole else _strip_town(list(words))
        code = str(((data or {}).get("extra") or {}).get("town") or "")
        rest, town = strip(re.findall(r"[a-z0-9]+", code.lower().replace("_", " "))) if code else ([], "")
        if rest or not town:
            town = ""                                  # no town field, or one we don't know: not held against it
        return self._common[1].find(loc, strip, town)

    def _match_location(self, loc: str, data: dict | None = None) -> str:
        """What matching reads for a feed's location: a place's name as its address (common_place), else the text."""
        cp = self.common_place(loc, data)
        return (cp.get("address") or loc) if cp else loc

    def _common_fields(self, loc: str, data: dict | None, pin: bool) -> dict | None:
        """A feed's location that is a place's name (common_place): the address "<its address> @ <the name>" with the
        place and its address kept on their own (place, place_address: matching reads that), and its point when
        pin (no person set one). The feed's own text stays address_raw. None: not a place's name."""
        cp = self.common_place(loc, data)
        if cp is None:
            return None
        name = cp.get("label") or proper_case(cp.get("name") or "")
        street = self.normal(cp["address"], data) if cp.get("address") else ""
        f = {"address": (f"{street} @ {name}" if street else f"@ {name}")[:200], "address_raw": loc, "place": name,
             "place_address": street, "geo_alts": ""}
        f["address_alert"] = f["address"]                 # a known place's own address and name: the alert may say it
        if pin and cp.get("lat") is not None and cp.get("lon") is not None:
            muni = cp.get("muni") or ""
            at = cp.get("at") or street or name
            f.update(lat=cp["lat"], lon=cp["lon"], geo_label=f"{at}, {muni}" if muni and not at.endswith(muni) else at)
        elif pin:                                    # no point for it (its address not found): the address placed as usual
            g = {"address": shown_location(cp.get("address") or ""), "lat": None, "lon": None, "geo_label": ""}
            self.cad._auto_geo(g)
            f.update(lat=g["lat"], lon=g["lon"], geo_label=g["geo_label"])
        return f

    def load_streets(self) -> None:
        """The gazetteer's streets, once. What an alert may say of an address (alert_location) differs with and without
        them, so the push looks only after this (sizeup/push/sources.py current). The twins never hold anyone up: the
        standby's when they fit, else worked out on a thread of their own (set_streets)."""
        src = getattr(self.cad, "street_source", None)
        if src is None or self._streets_loaded:
            return
        with self._streets_lock:         # (its own: whoever asks may hold the store's)
            if self._streets_loaded:
                return
            try:
                self.twins_thread = set_streets(src(), getattr(self.cad, "ground_source", None), self.warm_twins,
                                                background=True, log=self.log)
            except Exception as e:  # noqa: BLE001 - no street list: no snapping, matching goes on
                self.log(f"incident sources: street list: {type(e).__name__}")
            self._streets_loaded, self.warm_twins = True, None

    def _towns(self) -> None:
        """The known towns from the lists, again whenever Settings > Lists replaced them."""
        L = self.cad.lists
        if L is not self._towns_for:
            set_towns(getattr(L, "geo_town_order", ()), getattr(L, "geo_town_aliases", {}))
            try:
                set_apparatus([u[0] for u in L.board_units()])
            except (AttributeError, TypeError):
                set_apparatus(())
            self._towns_for = L
        self.load_streets()
        set_unit_aliases(self.feed_unit_aliases())
        set_department_codes(self.department_units())
        set_known_towns(getattr(L, "joint_response", None) or ())
        set_placeholders(getattr(L, "placeholder", None))

    def _data_file(self, name: str, values=str) -> dict:
        """A {str: values} map from the data file, read again whenever the file changes."""
        path = getattr(self.cad.lists, "path", None)
        try:
            key = (path, Path(path).stat().st_mtime_ns) if path else None
        except OSError:
            key = None
        if key != getattr(self, "_file_key", ()):
            try:
                d = json.loads(Path(path).read_text()) if key else {}
            except (OSError, ValueError):
                d = {}
            self._file = d if isinstance(d, dict) else {}
            self._file_key = key
        a = self._file.get(name)
        return {k: v for k, v in (a.items() if isinstance(a, dict) else ()) if isinstance(k, str) and isinstance(v, values)}

    def feed_unit_aliases(self) -> dict[str, str]:
        """The data file's "feed_unit_aliases" {feed code: board code}: the one place they are read (matching here, the
        dispatch mode's units, #311), again whenever the file changes."""
        return self._data_file("feed_unit_aliases")

    def _department_entries(self) -> dict[str, dict]:
        """{code: {"name": department, "accepts": bool}}: the data file's "department_units", under Settings' (section
        "department_units": the hub's own, never in the repo). A value is the department's name, or {"name",
        "accepts"}."""
        raw = self._data_file("department_units", (str, dict))
        try:
            raw.update(self.cad.settings.section("department_units"))
        except AttributeError:
            pass
        out = {}
        for k, v in raw.items():
            if isinstance(v, str):
                v = {"name": v}
            if isinstance(k, str) and k.strip() and isinstance(v, dict) and isinstance(v.get("name"), str) and v["name"].strip():
                out[k] = {"name": v["name"].strip(), "accepts": v.get("accepts") is True}
        return out

    def department_units(self) -> dict[str, str]:
        """A feed's department entries {code: department name} (#370): a code in its unit list that means a whole
        department was paged, not one unit."""
        return {k: v["name"] for k, v in self._department_entries().items()}

    def department_accepts(self) -> set[str]:
        """The department entry codes set to accept a call by themselves in 60 Control mode ("accepts": true; default
        off: a department entry alone never does, a page attached does)."""
        return {k for k, v in self._department_entries().items() if v["accepts"]}

    # -- health and tiers ----------------------------------------------------------------------------------------------

    def on_health(self, d: dict) -> None:
        """A "source_health" from the station: kept when newer than the one we have. The hysteresis' clocks (the hub's):
        bad_since, the start of a bad run, cleared only once "ok" has held PROMOTE_S (an ok that hasn't never resets
        it); ok_since, the start of the current ok run; held_*, the bad state shown when that ok run began (still shown
        until it has held). stopped: the adapter's own health() says "failing" (shown at once). until: when its stop
        lifts, the adapter's word (#1112). A report the station's clock dates before the one kept is refused, unless the
        kept one is REPORT_STALE_S old on the hub's clock: a station clock stepped back never silences it (#788)."""
        src = str(d.get("source") or "")
        state = str(d.get("state") or "")
        at = d.get("at")
        if not SOURCE_ID.fullmatch(src) or src == PAGING or state not in HEALTH_STATES or not isinstance(at, (int, float)):
            raise SourceError(f"bad source_health {src!r} {state!r}")
        rank = d.get("rank") if isinstance(d.get("rank"), int) and 1 <= d.get("rank") <= 99 else 1
        label = str(d.get("label") or src)[:60]
        reason = str(d.get("reason") or "")[:200]
        until = d.get("until")
        until = (float(until) if isinstance(until, (int, float)) and not isinstance(until, bool) and math.isfinite(until)
                 and until > 0 else None)
        ok = state == "ok"
        with self._lock:
            now = self.clock()
            old = self.store.one("SELECT *, COALESCE(received, at) AS got FROM source_health WHERE source = ?", (src,))
            if old is not None and float(at) < old["at"] and now - old["got"] <= REPORT_STALE_S:
                return                                       # an older report arriving late: the newer one stands
            fresh = (None if ok else now - DEMOTE_S), (now if ok else None), None, None   # bad_since, ok_since, held:
            #                                                                    nothing shown before, so shown as it is
            if old is None or (now - old["got"] > REPORT_STALE_S and old["got"] < self._started):
                bad_since, ok_since, held_state, held_reason = fresh   # nothing known (a cold hub): taken as it is
            elif now - old["got"] > REPORT_STALE_S:          # silent while this hub ran: shown stale, so bad already
                bad_since = min(x for x in (old["bad_since"], now - DEMOTE_S) if x is not None)
                ok_since, (held_state, held_reason) = (now if ok else None), (("stale", self._reported(old, now)[1])
                                                                              if ok else (None, None))
            else:
                bad_since, ok_since, held_state, held_reason = (old["bad_since"], old["ok_since"], old["held_state"],
                                                                old["held_reason"])
                was_ok = old["state"] == "ok"
                if ok and not was_ok:                        # an ok run starts: what was shown stays until it holds
                    shown = self._shown(old, now)
                    ok_since = now
                    held_state, held_reason = (shown[0], shown[1]) if shown[0] != "ok" else (None, None)
                elif ok and bad_since is not None and now - (ok_since or now) >= PROMOTE_S:
                    bad_since, held_state, held_reason = None, None, None    # ok has held: clean
                elif not ok and was_ok:
                    if bad_since is None or (ok_since is not None and now - ok_since >= PROMOTE_S):
                        bad_since = now                      # a new bad run (an ok that hadn't held keeps the old one)
                    ok_since, held_state, held_reason = None, None, None
                if not ok and self._shown(old, now)[0] != "ok":
                    # bad was on screen already (a stopped "failing" is shown at once): a milder bad report after it
                    # never flips it back to ok. Only "ok" held for PROMOTE_S does
                    bad_since = min(now - DEMOTE_S, bad_since if bad_since is not None else now)
            with self.store.tx() as db:
                db.execute("INSERT INTO source_health (source, label, rank, state, reason, since, at, received, bad_since, "
                           "ok_since, held_state, held_reason, ok_at, stopped, until) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                           "ON CONFLICT(source) DO UPDATE SET label = excluded.label, rank = excluded.rank, "
                           "state = excluded.state, reason = excluded.reason, since = excluded.since, at = excluded.at, "
                           "received = excluded.received, bad_since = excluded.bad_since, ok_since = excluded.ok_since, "
                           "held_state = excluded.held_state, held_reason = excluded.held_reason, ok_at = excluded.ok_at, "
                           "stopped = excluded.stopped, until = excluded.until",
                           (src, label, rank, state, reason, d.get("since") if isinstance(d.get("since"), (int, float))
                            else None, float(at), now, bad_since, ok_since, held_state, held_reason,
                            now if ok else (old["ok_at"] if old is not None else None),
                            1 if state == "failing" and d.get("stopped") is True else 0, until))
            self._note_acting(now)

    @staticmethod
    def _reported(r: dict, now: float) -> tuple[str, str]:
        """What the station last said, or "stale" when it has said nothing for REPORT_STALE_S (the hub's own clock: a
        station's skew never hides it)."""
        if now - r["got"] > REPORT_STALE_S:
            return "stale", f"no report since {_hm(r['got'])}"
        return r["state"], r["reason"]

    @staticmethod
    def _shown(r: dict, now: float) -> tuple[str, str, bool]:
        """(state, reason, settled) after the hysteresis: bad is shown once the bad run (bad_since) is DEMOTE_S old while
        the reports still say so, ok again once it has held PROMOTE_S; until then what was shown, its reason saying what
        was reported. Shown at once: the adapter's own "failing" (stopped) and silence for REPORT_STALE_S. Once bad
        has been shown, any bad report after it is shown too (on_health dates the bad run back): "failing" (stopped)
        then "backing_off" stays bad until "ok" has held PROMOTE_S."""
        state, reason = Sources._reported(r, now)
        if now - r["got"] > REPORT_STALE_S:
            return state, reason, True
        bad_since = r["bad_since"]
        if state == "ok":
            ok_for = now - (r["ok_since"] if r["ok_since"] is not None else r["got"])
            if bad_since is None or ok_for >= PROMOTE_S or not r["held_state"]:
                return state, reason, True               # shown as reported (a bad run's clock may still be running)
            return r["held_state"], "; ".join(x for x in (f"ok {_dur(ok_for)}", r["held_reason"] or "") if x)[:200], False
        if (r["stopped"] and state == "failing") or bad_since is None or now - bad_since >= DEMOTE_S:
            return state, reason, True
        return "ok", (f"{state.replace('_', ' ')} {_dur(now - bad_since)}" + (f": {reason}" if reason else ""))[:200], False

    def tiers(self, now: float | None = None) -> list[dict]:
        """Every tier, best first: {source, label, rank, state, reason, at, ok_at, healthy, acting, until}. A feed's
        state is _shown()'s (the hysteresis); ok_at: when its last "ok" report came (the hub's clock); until: when its
        stop lifts, the adapter's word (#1112), only while it is not ok and the time is still to come."""
        now = self.clock() if now is None else now
        out = []
        for r in self.store.q("SELECT *, COALESCE(received, at) AS got FROM source_health WHERE COALESCE(received, at) >= ? "
                              "ORDER BY rank, source", (now - FORGET_S,)):
            state, reason, settled = self._shown(r, now)
            until = r["until"] if state not in ("ok", "stale") and r["until"] and r["until"] > now else None
            out.append({"source": r["source"], "label": r["label"], "rank": r["rank"], "state": state, "reason": reason,
                        "at": r["at"], "ok_at": r["ok_at"], "settled": settled, "healthy": state == "ok", "until": until})
        try:
            pok = bool(self.paging_ok())
        except Exception:  # noqa: BLE001
            pok = False
        out.append({"source": PAGING, "label": PAGING_LABEL, "rank": PAGING_RANK, "state": "ok" if pok else "failing",
                    "reason": "" if pok else "station offline", "at": now, "ok_at": None, "settled": True, "healthy": pok,
                    "until": None})
        acting = next((t for t in out if t["healthy"]), None)
        for t in out:
            t["acting"] = t is acting
        return out

    def _note_acting(self, now: float | None = None) -> None:
        """Log the acting primary when it changes (a report, or a flip settling with time: the ticker)."""
        a = self.acting(now)
        now_is = ((a or {}).get("source"), (a or {}).get("label", "none"))
        was, self._acting_logged = self._acting_logged, now_is
        if was is not None and was[0] != now_is[0]:
            self.log(f"incident sources: acting primary {was[1]} -> {now_is[1]}")

    def acting(self, now: float | None = None) -> dict | None:
        return next((t for t in self.tiers(now) if t["acting"]), None)

    def seen_until(self, now: float | None = None) -> float | None:
        """Until when this hub can say that the county has sent nobody because it knows of no call; None: it can't now.
        Only a feed that acts and last said "ok" to this very run of the hub: not paging alone, not one stale, failing,
        backing off or only just ok again (tiers), and none before its first report after a restart."""
        a = self.acting(now)
        if a is None or a["source"] == PAGING or not a["settled"] or (a["ok_at"] or 0.0) < self._started:
            return None
        return a["ok_at"] + REPORT_STALE_S

    # -- reports -------------------------------------------------------------------------------------------------------

    def _report(self, source: str, ref: str) -> dict | None:
        return self.store.one("SELECT * FROM source_reports WHERE source = ? AND ref = ?", (source, ref))

    def _put(self, source: str, ref: str, rank: int, label: str, first_seen: float, data: dict,
             incident_id: int | None = None, seen_at: float | None = None, db=None) -> None:
        """seen_at: the station's seen_at of this snapshot (a feed's event), kept to refuse an older one (on_event).
        db: in the caller's transaction."""
        if db is None:
            with self.store.tx() as db:
                self._put(source, ref, rank, label, first_seen, data, incident_id, seen_at, db)
            return
        now = self.clock()
        if seen_at is not None and _is_over(data):
            over_at = seen_at
        else:
            over_at = None
        db.execute("INSERT INTO source_reports (source, ref, rank, label, incident_id, first_seen, updated_at, data, "
                   "seen_at, over_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(source, ref) DO UPDATE SET "
                   "rank = excluded.rank, label = excluded.label, "
                   "incident_id = COALESCE(source_reports.incident_id, excluded.incident_id), "
                   "first_seen = MIN(source_reports.first_seen, excluded.first_seen), updated_at = excluded.updated_at, "
                   "data = excluded.data, seen_at = COALESCE(excluded.seen_at, source_reports.seen_at), "
                   "over_at = COALESCE(MAX(excluded.over_at, source_reports.over_at), excluded.over_at, source_reports.over_at)",
                   (source, ref, rank, label, incident_id, first_seen, now,
                    json.dumps(data, separators=(",", ":"), default=str), seen_at, over_at))

    def _units_of(self, iid: int) -> list[str]:
        """The units on an incident now: assignments not cleared, and the units its reports name."""
        out = [r["name"] for r in self.store.q("SELECT u.name FROM assignments a JOIN units u ON u.id = a.unit_id "
                                               f"WHERE a.incident_id = ? AND a.cleared_at IS NULL AND NOT {assumed('a')}", (iid,))]
        for r in self.store.q("SELECT data FROM source_reports WHERE incident_id = ? AND merged_into = ''", (iid,)):
            out += list(json.loads(r["data"] or "{}").get("units") or [])
        return out

    def _new_run_page(self, iid: int, location: str, at: float) -> bool:
        """A page for another run of the county event on iid (_redispatched): a page is on it already, but each one
        is nearer in time to an earlier run's dispatch than to the latest run's (a page's clock and the feed's differ
        by a little: a page just before that dispatch is that run's), fewer pages than runs, this one within
        SAME_CALL_S of the latest run's dispatch, at that run's own place exactly. One page per run: never a second
        page for the same run."""
        events: dict[tuple, list] = {}                     # one feed's runs of one county event (another feed's
        for r in self.store.q("SELECT source, ref, data, first_seen FROM source_reports WHERE incident_id = ? "
                              "AND source != ?", (iid, PAGING)):   # report of the same run is never a run of its own)
            d = json.loads(r["data"] or "{}")
            if key := feed_event_number(r["ref"], d):
                events.setdefault((r["source"], key), []).append((self._disp(d) or r["first_seen"], d))
        runs = sorted(max(events.values(), key=len, default=[]), key=lambda x: x[0])
        if len(runs) < 2:
            return False
        disp, d = runs[-1][0], runs[-1][1]
        rows = self.store.q("SELECT first_seen, data FROM source_reports WHERE incident_id = ? AND source = ?",
                            (iid, PAGING))
        pages = [r["first_seen"] for r in rows]
        if sum(not json.loads(r["data"] or "{}").get("more") for r in rows) >= len(runs):   # (_more_page's: no run's)
            return False

        def nearest(p: float) -> float:
            return min((t for t, _ in runs), key=lambda t: abs(p - t))

        return (all(nearest(p) != disp for p in pages) and abs(at - disp) <= SAME_CALL_S
                and same_place(location, str(d.get("location") or "")))

    def _feed_locations(self, iid: int) -> list[str]:
        """The location text of every feed report on the incident (a re-dispatch's earlier run too): what the county
        says, whatever its address shows now (a person's edit)."""
        return [loc for r in self.store.q("SELECT data FROM source_reports WHERE incident_id = ? AND source != ?",
                                          (iid, PAGING))
                if (loc := str(json.loads(r["data"] or "{}").get("location") or "").strip())]

    def _has_feed(self, iid: int) -> bool:
        return self.store.one("SELECT 1 AS x FROM source_reports WHERE incident_id = ? AND source != ? AND merged_into = '' "
                              "LIMIT 1", (iid, PAGING)) is not None

    def _calls_only(self, rows: list[dict], typ: str = "") -> list[dict]:
        """rows without the notices kept up (notices.py): one is out for hours or days, and a call or page at its building
        is never the same call as it. typ: the incoming report's; a notification is matched against them as ever."""
        notices = getattr(self.cad, "notices", None)
        if notices is None or typ and self.cad.lists.is_notification(typ):
            return rows
        held = notices.up() if rows else {}
        return [r for r in rows if r["id"] not in held]

    def match(self, source: str, at: float, location: str, units, typ: str = "") -> tuple[dict | None, dict | None]:
        """(the open incident this report may attach to, else the nearest one it is possibly the same as): match_all."""
        best, nears = self.match_all(source, at, location, units, typ)
        return best, (nears[0] if nears else None)

    def match_all(self, source: str, at: float, location: str, units, typ: str = "",
                  exclude: int | None = None, towns=(), finished: bool = False,
                  data: dict | None = None) -> tuple[dict | None, list[dict]]:
        """(the open incident this report may attach to, else every one it is possibly the same as, nearest first): see
        the module's "match", "street only" and "misheard". Whether it may attach there is also the caller's (see
        "attach"). One found by "misheard" comes back marked "_misheard": True (its own time window: PAGE_LAG_S).
        towns: a page's tones' towns ("misheard"). finished: the closed and dismissed incidents instead of the open
        ones (page_finished: a page that aired before its run ended, processed after)."""
        self._towns()
        states = FINISHED if finished else OPEN
        units = split_units(drop_departments(units))         # a department entry says nothing about which call (#370)
        taken = {r["incident_id"] for r in self.store.q(
            "SELECT incident_id FROM source_reports WHERE source = ? AND incident_id IS NOT NULL", (source,))}
        here = place_key(location) is not None
        hw = highway(location)                               # a highway's mile marker: the marker decides
        done = self._done_cards()                            # (queued, but finished: kept cards the county closed)
        looked = (*OPEN, *FINISHED) if finished else states
        rows = self.store.q(f"SELECT * FROM incidents WHERE created_at BETWEEN ? AND ? AND status IN "
                            f"({','.join('?' * len(looked))})", (at - MATCH_WINDOW_S, at + MATCH_WINDOW_S, *looked))
        if finished:
            rows = [dict(r, closed_at=done[r["id"]]) if r["id"] in done else r for r in rows
                    if r["status"] in FINISHED or r["id"] in done]
        else:
            rows = [r for r in rows if r["id"] not in done]
        rows = self._calls_only([r for r in rows if r["id"] != exclude], typ)   # not the report's own (rematch_page)
        street = self._on_street(location, at, rows)
        marks = {r["id"]: [h for h in map(highway, [*(x for x in (match_address(r), r["place_address"], r["geo_label"])
                                                          if place_key(x) is not None), *self._feed_locations(r["id"])])
                           if h is not None] for r in rows} if hw else {}
        # a marker said with no direction, two calls there on both carriageways: which one? "possibly the same", each
        both_ways = hw is not None and not hw.dir and len({h.dir for hs in marks.values() for h in hs
                                                           if h.dir and same_marker(hw, h)}) > 1
        exact = here and any(inc["id"] not in taken and any(same_place(location, x) for x in
                             (match_address(inc), inc["place_address"], inc["geo_label"]) if place_key(x) is not None)
                             for inc in rows)
        best = None
        bkey = None
        nears: list[tuple[tuple, dict]] = []
        fuzzy: list[tuple[tuple, dict]] = []                 # a misheard street, FUZZY_UNITS shared (heard_place)
        again: list[dict] = []                               # a call with a page already: this page is more of it
        places = 0
        for inc in rows:
            on = split_units(drop_departments(self._units_of(inc["id"])))
            common = units_match(units, on)
            theirs = [x for x in (match_address(inc), inc["place_address"], inc["geo_label"]) if place_key(x) is not None]
            same = here and bool(theirs) and any(same_place(location, x) for x in theirs)
            hws = marks.get(inc["id"]) or []
            if hws:                                          # on a highway both: its marker (a feed's own text too)
                same = any(same_marker(hw, h) for h in hws)
            heard = inc["source"] == PAGE_SOURCE and not self._has_feed(inc["id"])   # its location is a page's
            half = here and not same and any(same_place_halved(location, x, source == PAGING, heard) for x in theirs)
            if source == PAGING and (same or half):          # the page's house number: its "Tower 2" is our TL2
                common = units_match(tower_ladder(units, data), on)
            # another type: a page's type is a guess (a unit's name, a cross street, a misheard word), so between a page
            # and a feed's incident it never keeps them apart while they share pagematch.UNITS_OTHER apparatus, or one
            # not our own (the feed's type wins after); ours go to every call: two of them may be another call there
            kinds_differ = bool(typ and inc["type"] and typ != inc["type"])
            if kinds_differ and (len(common) >= pagematch.UNITS_OTHER or common - self._own_units()) and (
                    (source != PAGING and heard) or (source == PAGING and self._has_feed(inc["id"]))):
                kinds_differ = False                         # a page's guess against the feed's, the units agree
            if inc["id"] in taken:                           # this source has it already: another call there, noted
                if not same:
                    continue
                score = 10 + len(common) if source == PAGING and self._new_run_page(inc["id"], location, at) else -1
                if score < 0 and source == PAGING and not finished and self._more_page(inc, location, at, units, data):
                    again.append(inc)
            elif hws:                                        # both on a highway by mile marker (never a misheard street)
                if same and (both_ways or units and on and not common and not (
                        typ and typ == inc["type"] and abs(inc["created_at"] - at) <= SAME_CALL_S)):
                    score = -1                               # two calls at one marker (other units, either way): noted
                elif same:
                    score = 10 + len(common)
                elif common or any(near_marker(hw, h) for h in hws):
                    score = -1                               # near on that highway, or units shared: noted, both kept
                else:
                    continue
            elif half:                                       # a doubled house number against its half (#365)
                if exact or abs(inc["created_at"] - at) > SAME_CALL_S or kinds_differ:
                    score = -1                               # that number exists too, too far apart, another type
                elif units and on and not common and not (typ and typ == inc["type"]):
                    score = -1                               # other units: maybe another call there, noted
                else:
                    score = 5 + len(common)
            elif not same and street.get(inc["id"]):         # street only against a numbered address on it (#365)
                if len(street) > 1:
                    score = -1                               # two or more calls on that street: a person picks, noted
                elif kinds_differ:
                    score = -1                               # another kind of call on that street (a page's guess:
                    #                                          unless the units agree, above)
                elif units and on and not common and not (
                        typ and typ == inc["type"] and abs(inc["created_at"] - at) <= SAME_CALL_S):
                    score = -1                               # other units: maybe another call there, noted
                else:
                    score = 5 + len(common)
            elif here and theirs and not same and (fz := self._heard(source, location, inc, theirs, heard, at, towns)):
                if fz[0] == "num" and fz[1] and len(common) >= FUZZY_UNITS:
                    fuzzy.append(((abs(inc["created_at"] - at), -len(common)), inc))
                    continue                                 # joins when it is the only one (below)
                if fz[0] == "other" and not common:
                    continue                                 # another house on that street, nothing shared
                score = -1                                   # a misheard street, too little to join: noted
            elif here and theirs:
                if same and units and on and not common and not (
                        typ and typ == inc["type"] and abs(inc["created_at"] - at) <= SAME_CALL_S):
                    score = -1                               # one building, two calls (another unit, apartment...)
                elif same:
                    score = 10 + len(common)
                elif common:                                 # two places sharing units: never joined, never silent
                    score = -len(common)
                else:
                    continue
            elif common:                                     # units alone never join two reports: noted, both kept
                score = -len(common)
            else:
                continue
            k = (abs(inc["created_at"] - at), -abs(score))   # the nearest in time first; shared units break ties
            if score > 0:
                places += 1
                if bkey is None or k < bkey:
                    if best is not None:
                        nears.append((bkey, best))
                    best, bkey = inc, k
                else:
                    nears.append((k, inc))
            else:
                nears.append((k, inc))
        if best is not None and places > 1 and bkey[0] > SAME_CALL_S:
            nears.append((bkey, best))                       # two calls at the place, neither near in time: a person picks
            best = None
        if best is None and len(fuzzy) == 1:                 # one misheard street, apparatus shared: the call
            best = dict(fuzzy[0][1], _misheard=True)
        elif fuzzy:                                          # two equally good (or a better match): a person picks
            nears += fuzzy
        if best is None and not fuzzy and len(again) == 1 and not any(     # only when no other call there at all
                i["id"] != again[0]["id"] and any(same_place(location, x) for x in
                                                  (match_address(i), i["place_address"], i["geo_label"])) for i in rows):
            best = again[0]
            data["more"] = True                              # (kept on its report: no run's page, _new_run_page)
        if best is not None:
            return best, []
        if len(street) > 1 and any(street.values()):         # street only, two or more on it: each one noted (#365)
            nears += [((abs(i["created_at"] - at), 0), i) for i in rows if i["id"] in street]
        out, seen = [], set()
        for _, inc in sorted(nears, key=lambda p: p[0]):
            if inc["id"] not in seen:
                seen.add(inc["id"])
                out.append(inc)
        return None, out

    def _heard(self, source: str, location: str, inc: dict, theirs: list[str], heard: bool, at: float,
               towns=()) -> tuple[str, bool] | None:
        """A page and a feed's incident at a street speech-to-text misheard (heard_place): (the best reading, "num" >
        "weak" > "other"; whether the page came within -SAME_CALL_S..PAGE_LAG_S of the feed's incident). None when it
        isn't a page against a feed's (either way round), the page's town (named, else its tones' towns) and the
        feed's differ, or no reading fits. towns: the page's tones' towns (page(); a page card's from its report)."""
        if source == PAGING and self._has_feed(inc["id"]):
            raw = [json.loads(r["data"] or "{}").get("location") or "" for r in self.store.q(
                "SELECT data FROM source_reports WHERE incident_id = ? AND source != ? AND merged_into = ''", (inc["id"], PAGING))]
            pages, typed, lag = [location], [*theirs, *raw], at - inc["created_at"]
        elif source != PAGING and heard:
            reps = [json.loads(r["data"] or "{}") for r in self.store.q(
                "SELECT data FROM source_reports WHERE incident_id = ? AND source = ?", (inc["id"], PAGING))]
            pages = [*theirs, *(d.get("location") or "" for d in reps)]
            towns = [t for d in reps for t in d.get("towns") or ()]
            typed, lag = [location], inc["created_at"] - at
        else:
            return None
        tp = {t for t in map(_town, pages) if t} or {str(t).lower() for t in towns}
        tt = {t for t in map(_town, typed) if t}
        if tp and tt and not tp & tt:
            return None                                      # two towns: never the same call by a misheard street
        got = {heard_place(h, t, tuple(towns)) for h in pages for t in typed
               if place_key(h) is not None and place_key(t) is not None} - {""}
        best = next((g for g in ("num", "weak", "other") if g in got), None)
        return (best, -SAME_CALL_S <= lag <= PAGE_LAG_S) if best else None

    def _more_page(self, inc: dict, location: str, at: float, units, data: dict | None) -> bool:
        """A further page for a call that has one (inc: a feed's) that says nothing the call hasn't: a numbered address
        that is the county's exactly, within SAME_CALL_S of its dispatch, its apparatus all on the call (at least one),
        and no word left over (_more_said). Any other word may be another call there: its own card."""
        if data is None or not self._has_feed(inc["id"]):
            return False
        kp = place_key(location)
        if kp is None or kp[0] != "addr" or not kp[1] or not self._page_same_call(inc, at, ""):
            return False
        on = split_units(drop_departments(self._units_of(inc["id"])))
        if not units or not all(units_match([u], on) for u in units):
            return False
        lines = pagenest.transcript(data.get("lines"))
        return bool(lines) and not self._more_said(inc, location, data, lines)

    def _more_said(self, inc: dict, location: str, data: dict, lines: list[str]) -> list[str]:
        """The words of a further page left after what says nothing new: 60 Control's boilerplate, the apparatus, the
        department's name, the call's address and town, the cross streets, the time and dispatcher number at the end."""
        addresses = [x for x in (location, match_address(inc), inc["address"]) if x]
        towns = {_norm(t) for t in [*map(_town, addresses), getattr(self.cad.s, "department", "").split(" F")[0]] if t}
        crosses = [y for x in (inc["cross_street"], (data.get("f") or {}).get("cross_street"))
                   for y in re.split(r"\band\b|&|/", _norm(str(x or ""))) if y.strip()]
        streets = []                                            # (house number or "", name words as said)
        for x in [*map(street_part, addresses), *crosses]:
            m = re.match(r"\s*(\d[\d-]*)?\s*(.*?)\s*$", _norm(x))
            name = re.sub(rf"\s+{SUFFIX}\.?$", "", m.group(2).strip(" .,"))
            if name:
                streets.append((m.group(1) or "", name))
        left: list[str] = []
        for line in lines:
            t = pagenest.APPARATUS_SAID.sub(" , ", pagenest._without_units(line, self._is_unit)[0])
            t = MORE_END.sub(" ", t)
            for number, name in sorted(streets, key=lambda s: (-len(s[1]), not s[0])):
                head = rf"(?:\b{re.escape(number)}\b[ ,.]*)*" if number else ""
                words = " ".join(MORE_DIRECTIONS.get(w, re.escape(w)) for w in name.split())
                t = re.sub(rf"{head}\b{words}\b(?: {SUFFIX}\b\.?)?", " , ", t)
            for town in towns:
                t = re.sub(rf"\b{re.escape(town)}\b(?: fire(?: department| district)?\b)?", " , ", t)
            t = MORE_PLAIN.sub(" , ", t)
            left += [w for w in re.findall(r"[a-z0-9]+", t) if w not in MORE_WORDS]
        return left

    @staticmethod
    def _on_street(location: str, at: float, rows) -> dict[int, bool]:
        """Street only (#365): when one side has a street and no house number and the other a numbered address on that
        street. {incident id: it pairs with this report} for every open incident on the report's street (strictly: the
        same name, directions and suffix, no two different known towns) created within SAME_CALL_S of it; it pairs when
        one side is numbered and the other not. Empty when the report has no such street."""
        mine = street_of(location)
        out: dict[int, bool] = {}
        if mine is None:
            return out
        for inc in rows:
            if abs(inc["created_at"] - at) > SAME_CALL_S:
                continue
            for x in (match_address(inc), inc["place_address"], inc["geo_label"]):
                s = street_of(x)
                if s is not None and _towns_agree(location, x) and (s[1] == mine[1] or (        # (or a twin spelling)
                        s[1][1] == mine[1][1] and same_dirs(s[1], mine[1])
                        and _same_street(s[1], mine[1], (_town(location) or _town(x),)))):
                    out[inc["id"]] = out.get(inc["id"], False) or s[0] != mine[0]
        return out

    def authority(self, iid: int) -> int | None:
        r = self.store.one("SELECT MIN(rank) AS r FROM source_reports WHERE incident_id = ? AND merged_into = ''", (iid,))
        return r["r"] if r else None

    def _possibly(self, new_id: int, other: dict) -> None:
        """Not attached, but it may be the same call: a note on both."""
        new = self.store.incident(new_id)
        now = self.clock()
        with self.store.tx() as db:
            self.store._event(db, new_id, "feed", f"Possibly the same as {_ref(other)}: {other['address'] or '(no location)'}",
                              at=now)
            self.store._event(db, other["id"], "feed", f"Possibly the same as {_ref(new)}: {new['address'] or '(no location)'}",
                              at=now)
        self.log(f"incident sources: event {new_id} possibly the same as event {other['id']}")
        if self.on_possibly is not None:
            self.on_possibly(new_id, other["id"])

    # -- manual edits ---------------------------------------------------------------------------------------------------

    def mark_manual(self, iid: int, fields, operator: str = "") -> None:
        """A person set these (type, location, pin): a feed only notes its own from now on."""
        fields = [f for f in dict.fromkeys(fields) if f in MANUAL_FIELDS]
        if not fields:
            return
        now = self.clock()
        with self.store.tx() as db:
            for f in fields:
                db.execute("INSERT INTO manual_edits (incident_id, field, at, operator) VALUES (?, ?, ?, ?) "
                           "ON CONFLICT(incident_id, field) DO UPDATE SET at = excluded.at, operator = excluded.operator",
                           (iid, f, now, operator))

    def manual(self, iid: int) -> set[str]:
        return {r["field"] for r in self.store.q("SELECT field FROM manual_edits WHERE incident_id = ?", (iid,))}

    def _best_feed(self, iid: int) -> dict | None:
        return self.store.one("SELECT * FROM source_reports WHERE incident_id = ? AND source != ? AND merged_into = '' "
                              "ORDER BY rank, first_seen LIMIT 1", (iid, PAGING))

    def _location_fields(self, iid: int, loc: str, data: dict | None = None, label: str = "") -> dict:
        """The fields for a feed's location: the address (normalised, with the feed's text it came from), and a new pin
        only when no person set one. A place's name (common_place): its address, the name kept as the place."""
        named = self._common_fields(loc, data, "pin" not in self.manual(iid))
        if named is not None:
            return named
        f = {"address": "", "address_raw": loc, "place": "", "place_address": "", "geo_alts": "",
             "address_alert": self._alert(loc, data)}
        geo = self.store.incident(iid)["geo_label"]
        if "pin" not in self.manual(iid):
            g = self._point(iid, loc, data, label)
            f.update(lat=g["lat"], lon=g["lon"], geo_label=g["geo_label"])
            geo = g["geo_label"]
        f["address"] = self.normal(loc, data, geo)
        f.update(self._named_at(f["address"], loc))
        unit = addrunit.split_trailing(loc)[1]               # (the feed's own text stays in address_raw and the remarks)
        if unit:
            f["unit"] = unit                                 # (none read: a person's unit is left)
        return f

    @staticmethod
    def _named_at(address: str, loc: str) -> dict:
        """A street address with a place's name at it ("12 EXAMPLE AVE : @SAMPLE GREEN COMPLEX SAMPLE_V", stored
        "12 Example Ave (Sample Green Complex), Sample"): the name kept as the incident's place, the address without
        it as place_address (the radio log reads both); {} for none, or a name the address doesn't show."""
        name = location_extras(loc)[1]
        shown = f"({name})"
        at = address.lower().find(shown.lower()) if name else -1
        if at < 0:
            return {}
        street = " ".join((address[:at] + address[at + len(shown):]).split()).replace(" ,", ",")
        return {"place": name, "place_address": street[:200]}

    def _point(self, iid: int, loc: str, data: dict | None = None, label: str = "") -> dict:
        """A feed's location's map point {lat, lon, geo_label} (None, None, '' when not found): a place's name
        (common_place) its point, else as a typed location is placed (Cad._auto_geo: a highway's marker or exit from
        its normalised form first, "@" and a town after it or not; its street part only: never the place's name
        or unit), else the point of the common place named at the address ("12 EXAMPLE AVE : @SAMPLE
        COMPLEX": _named_point). A highway left with no point: said once (why)."""
        cp = self._common_fields(loc, data, True)
        if cp is not None:                                   # a place's name: its point or none, never its name's guess
            return {"lat": cp.get("lat"), "lon": cp.get("lon"), "geo_label": cp.get("geo_label") or ""}
        g = {"address": shown_location(loc), "lat": None, "lon": None, "geo_label": ""}
        self.cad._auto_geo(g)
        if g["lat"] is None:
            g.update(self._named_point(loc, data))
        if g["lat"] is None:
            self._unplaced(iid, loc, label)
        return {"lat": g["lat"], "lon": g["lon"], "geo_label": g["geo_label"]}

    def _named_point(self, loc: str, data: dict | None = None) -> dict:
        """The point of the common place a street address names after its "@" ("12 EXAMPLE AVE : @SAMPLE COMPLEX
        SAMPLE_V"), when the address itself found none: {lat, lon, geo_label}, {} for none (no name, no such common
        place, or one with no point). Never another town's (common_place)."""
        m = re.search(r"@\s*([^():;\[\],@]+)", loc or "")
        if not m or not street_part(loc):
            return {}
        cp = self._common_fields("@" + re.split(r"\s+-\s+", m.group(1))[0].strip(), data, True)
        if not cp or cp.get("lat") is None or cp.get("lon") is None:
            return {}
        return {"lat": cp["lat"], "lon": cp["lon"], "geo_label": cp.get("geo_label") or ""}

    @staticmethod
    def _here(loc: str, inc: dict) -> bool:
        """A feed's location is the incident's own place: the text it was made from, or the same place (same_place)."""
        at = match_address(inc).strip()
        return bool(at) and (loc.strip().lower() == at.lower() or same_place(loc, at))

    def _geo_sources(self) -> tuple:
        """Which gazetteer, place search and place names a point was looked for with: tried again only when one
        changed (a common place added: _named_point)."""
        cad = self.cad                                       # (never building the place search to ask)
        try:
            names = cad.settings.places_rev()
        except Exception:  # noqa: BLE001 - no place names: as none
            names = ""
        return (*(id(getattr(cad, k, None)) for k in ("geocoder", "place_source", "_place_ix")), names)

    def _retry_point(self, iid: int, loc: str) -> bool:
        """Look again for the point of an incident left with none (_apply): a highway's location (a marker or an exit),
        or a street address the feed's report is the same place as (a page's location the gazetteer wasn't sure of,
        and the feed's attach kept that address), but not with the same gazetteer and place search it was looked for
        with already (each report would)."""
        return self._unplaced_tried.get((iid, loc)) != self._geo_sources()

    def _unplaced(self, iid: int, loc: str, label: str = "") -> None:
        """A feed's location that got no map point: not looked for again with the same searches (_retry_point). A
        highway's (a marker or an exit): said once per incident and location, and why (the incident's id, never the
        location: "logs")."""
        hw = highway(loc)
        key = (iid, loc)
        if len(self._unplaced_tried) >= 500:
            self._unplaced_tried.clear()
        self._unplaced_tried[key] = self._geo_sources()     # (_retry_point: not again with the same ones)
        if hw is None:
            return
        if key in self._unplaced_said:
            return
        if len(self._unplaced_said) >= 500:
            self._unplaced_said.clear()
        self._unplaced_said.add(key)
        cad = self.cad
        why = ("no geocoder" if getattr(cad, "geocoder", None) is None
               else "no place search" if getattr(cad, "place_index", lambda: None)() is None
               else "no such marker or exit in the place search")
        self.log(f"incident sources: {label or 'a feed'}: event {iid}: a highway location left with no map point "
                 f"({why})")

    def normal(self, loc: str, data: dict | None = None, geo_label: str = "") -> str:
        """A feed's location as the incident stores it (normal_location): the town its text names, else the feed's town
        token, else the words it types after the street, else the map's, else the street lists', else its
        jurisdiction."""
        self._towns()
        x = (data or {}).get("extra") or {}
        return checked_location(loc, normal_location(loc, town=str(x.get("town") or ""), geo_label=geo_label, typed=True,
                                                     fallback=str(x.get("jurisdiction") or "")))

    def feed_use(self, iid: int, field: str, operator: str = "") -> dict:
        """'Use <feed>'s type / location': the best feed's value over a person's, logged as theirs."""
        from sizeup.cad.store import CadError
        if field not in ("type", "location"):
            raise CadError("field: type or location")
        r = self._best_feed(iid)
        if r is None:
            raise CadError("no CAD feed on this event")
        d = json.loads(r["data"] or "{}")
        if field == "type":
            typ, sub, note = self.feed_type(d, r["label"])
            if not typ:
                raise CadError(f"{r['label']}'s type isn't one of ours: {d.get('type') or '(none)'}")
            f = {"type": typ, "subtype": sub, "type_note": note}
        else:
            loc = (d.get("location") or "").strip()
            if not loc:
                raise CadError(f"{r['label']} has no location")
            f = self._location_fields(iid, loc, d, r["label"])
        inc = self.store.update_incident(iid, f, operator=operator)
        if field == "location":
            self._fed_address(iid)
        with self.store.tx() as db:
            db.execute("DELETE FROM manual_edits WHERE incident_id = ? AND field = ?", (iid, field))
            self.store._event(db, iid, "feed", f"Used {r['label']}'s {field}", operator, at=self.clock())
        return inc

    # -- addresses a feed set (never in a push) ---------------------------------------------------------------------

    def _fed_address(self, iid: int) -> None:
        """The incident's address now came from a feed: on record, so no push carries it."""
        addr = (self.store.incident(iid)["address"] or "").strip()
        if addr:
            with self.store.tx() as db:
                db.execute("INSERT OR IGNORE INTO feed_addresses (incident_id, address) VALUES (?, ?)", (iid, addr))

    def feed_address(self, iid: int, address: str) -> bool:
        """This address on this incident came from a feed (alarms.push_address leaves it out of a push)."""
        return self.store.one("SELECT 1 AS x FROM feed_addresses WHERE incident_id = ? AND address = ?",
                              (iid, (address or "").strip())) is not None

    # -- a feed's event ----------------------------------------------------------------------------------------------

    def apply(self, kind: str, d: dict) -> None:
        """One of the station's (or this machine's runner's) source_event / source_health / source_seen."""
        if kind == "source_event":
            self.on_event(d)
        elif kind == "source_health":
            self.on_health(d)
        elif kind == "source_seen":
            self.on_seen(d)

    def on_event(self, d: dict) -> int | None:
        """_on_event, then what is nested in a county call's card looked at again (the call may no longer fit it)."""
        with self._lock:
            try:
                iid = self._on_event(d)
                if iid and self.on_call_reported is not None:
                    try:
                        self.on_call_reported(iid)            # may be the own event of a page on another call (#1665)
                    except FencedWrite:
                        raise
                    except Exception as e:  # noqa: BLE001 - the report stands whatever a listener does
                        self.log(f"incident sources: call reported: {type(e).__name__}")
                return iid
            finally:
                self.settle_nested(recheck=True)
                self._rate_waiting()

    def _on_event(self, d: dict) -> int | None:
        """A "source_event" from the station: applied as a change, attached, created, or (closed or old) recorded only.
        The incident id (None: recorded only)."""
        ev = FeedEvent.from_dict(d.get("event") or {})
        rank = d.get("rank") if isinstance(d.get("rank"), int) and 1 <= d.get("rank") <= 99 else 1
        label = str(d.get("label") or ev.source)[:60]
        now = self.clock()
        seen = float(d.get("first_seen") or d.get("seen_at") or now)
        snap = d.get("seen_at") if isinstance(d.get("seen_at"), (int, float)) and not isinstance(d.get("seen_at"), bool) \
            else None                                       # when the station read this snapshot (its clock)
        data = ev.as_dict()
        self._towns()                                        # the towns and streets the address is written with
        with self._lock:
            rep = self._report(ev.source, ev.event_id)
            if rep and rep["merged_into"] and rep["merged_into"] in (data.get("aliases") or []):
                with self.store.tx() as db:                  # a run retired here (_redispatched) the feed itself now
                    db.execute("UPDATE source_reports SET merged_into = '' WHERE source = ? AND ref = ?",   # keeps:
                               (ev.source, ev.event_id))     # it rules again, the other retired into it (_merge)
                rep = self._report(ev.source, ev.event_id)
            if rep and rep["merged_into"]:                   # retired: the feed merged it into another event
                into = self._report(ev.source, rep["merged_into"])
                return into["incident_id"] if into else None
            resent = d.get("resent") is True             # a copy the station's quarantine sends again (the hub marks it)
            if rep and snap is not None and rep.get("seen_at") is not None and resent and snap < rep["seen_at"]:
                # a re-sent copy older than the snapshot applied, by however little: never put back over it (a newer
                # one may have come from a build without the station's own check, source_latest). Said once per event
                key = (ev.source, ev.event_id)
                if key not in self._resent_said:
                    self._resent_said.add(key)
                    self.log(f"incident sources: {label}: a re-sent older report of an event dropped (a newer one is "
                             "applied)")
                return rep["incident_id"]
            if rep and snap is not None and rep.get("seen_at") is not None and snap < rep["seen_at"] - SNAPSHOT_SKEW_S:
                # an older snapshot than the one applied (the station's quarantine sending one again: 10 min stale at
                # least): applying it would put back what the feed has changed since (type, location, units). Within
                # SNAPSHOT_SKEW_S it is applied: the station's clock stepping back (NTP, a reboot) never drops a newer
                # one (the runner doesn't send an unchanged event again); the station drops its own replays anyway
                # (outbox.py source_latest)
                self.log(f"incident sources: {label}: an older report of an event ignored (a newer one is applied)")
                return rep["incident_id"]
            prev = json.loads(rep["data"]) if rep else None
            if rep and snap is not None and _is_over(data) and not _is_over(prev) and rep.get("over_at") is not None \
                    and snap <= rep["over_at"] and snap < rep["seen_at"]:
                # a close already had, sent again after the event was shown open: the newest report decides
                self.log(f"incident sources: {label}: an older close of an event ignored (it has been open since)")
                return rep["incident_id"]
            if rep and rep["incident_id"]:
                closing = data["closed"] and not (prev or {}).get("closed")
                cards = self._sweepable(rep["incident_id"]) if closing else []   # while the call is still open here
                self._put(ev.source, ev.event_id, rank, label, seen, data, seen_at=snap)
                if rep["gone_at"] is not None:                # listed again
                    with self.store.tx() as db:
                        db.execute("UPDATE source_reports SET gone_at = NULL WHERE source = ? AND ref = ?",
                                   (ev.source, ev.event_id))
                self._apply(rep["incident_id"], prev, data, label, rank, report=(ev.source, ev.event_id))
                self._merge(ev.source, ev.event_id, rep["incident_id"], data, label)
                self._keep_card(rep["incident_id"], data, label)
                if data["closed"] and not (prev or {}).get("closed"):
                    self._feed_closed(rep["incident_id"], ev.source, ev.event_id, label)
                    self._sweep_pages(rep["incident_id"], cards)
                elif not data["closed"] and (list(data["units"]) != list((prev or {}).get("units") or [])
                                             or data["location"] != (prev or {}).get("location")):
                    # its units or location changed: a page card left queued for this call may match it now
                    self._sweep_pages(rep["incident_id"], self._sweepable(rep["incident_id"]), closed=False)
                return rep["incident_id"]
            at = min(data["times"].values()) if data["times"] else seen
            inc = self._alias_incident(ev.source, data)
            run = None                                   # another run of a county event open here: that incident
            co, maybe = None, []                         # one call in two of our towns (_cross_town); possibly ones
            if inc is None and not data["closed"] and data["times"].get("in_service") is None:   # (a live run only)
                run = self._same_event(ev.source, ev.event_id, data)
                if run is None:
                    co, maybe = self._cross_town(ev.source, ev.event_id, data, label)
                if run is not None or co is not None:
                    inc = self.store.incident((run or co)["incident_id"])
            similar: list[dict] = []
            if inc is None:
                # a match is always the same place (match): attach, whoever made the incident and whatever its status
                # (open), so a page that beat the feed gets the feed's report, not a duplicate
                typ, sub = self.feed_type(data, label)[:2] if data["type"] else ("", "")
                inc, similar = self.match_all(ev.source, at, self._match_location(data["location"], data), data["units"],
                                              typ)
                lag = PAGE_LAG_S if inc is not None and inc.get("_misheard") else SAME_CALL_S
                if inc is not None and not self._same_call(inc, data, now, lag):
                    inc, similar = None, [inc]               # another call there (one that ended before, an old one)
                if inc is not None and not self._has_feed(inc["id"]) and self._card_differs(inc, typ, sub, data):
                    inc, similar = None, [inc]               # a page's card: its words say another emergency
                if inc is None:                              # the airport alert 60 Control declared on the radio (#369)
                    al = self.alert_incident(ev.source, at, typ, data["location"], sub, heard_aircraft(data))
                    if al is not None and self._same_call(al, data, now, ALERT_WINDOW_S if _is_alert(sub) else SAME_CALL_S):
                        inc, similar = al, []
            if inc is not None and co is not None:       # another of our towns' run: both live on the call
                self._co_run(ev.source, ev.event_id, inc["id"], data, label, rank, seen, snap)
                self._apply(inc["id"], None, data, label, rank, attach=True, report=(ev.source, ev.event_id))
                self._merge(ev.source, ev.event_id, inc["id"], data, label)
                self._sweep_pages(inc["id"], self._sweepable(inc["id"]), closed=False)
                return inc["id"]
            if inc is not None and run is not None:      # a re-dispatch: the same incident, the earlier run retired
                was = json.loads(run["data"] or "{}")
                if not later_run(ev.event_id, data, run["ref"], was):
                    # an earlier run than the one ruling, arriving after it (a restart, the feed's own order): retired
                    # into it at once, nothing applied (its in service never closes the call)
                    with self.store.tx() as db:
                        self._put(ev.source, ev.event_id, rank, label, seen, data, incident_id=inc["id"], seen_at=snap,
                                  db=db)
                        db.execute("UPDATE source_reports SET merged_into = ? WHERE source = ? AND ref = ?",
                                   (run["ref"], ev.source, ev.event_id))
                    self.log(f"incident sources: {label}: an earlier run of the county event on {inc['id']}: retired")
                    return inc["id"]
                self._redispatched(ev.source, run, ev.event_id, inc["id"], data, label,
                                   lambda db: self._put(ev.source, ev.event_id, rank, label, seen, data,
                                                        incident_id=inc["id"], seen_at=snap, db=db))
                self._apply(inc["id"], was, data, label, rank)
                self._merge(ev.source, ev.event_id, inc["id"], data, label)
                self._keep_card(inc["id"], data, label)
                self._sweep_pages(inc["id"], self._sweepable(inc["id"]), closed=False)
                return inc["id"]
            if inc is not None:
                if inc["source"] == "manual":                # a person typed its type and location: theirs stand
                    self.mark_manual(inc["id"], [f for f, k in (("type", "type"), ("location", "address")) if inc[k]])
                self._put(ev.source, ev.event_id, rank, label, seen, data, incident_id=inc["id"], seen_at=snap)
                self._attached(inc, ev.source, label, rank, seen)
                self._apply(inc["id"], None, data, label, rank, attach=True)
                self._merge(ev.source, ev.event_id, inc["id"], data, label)
                self._keep_card(inc["id"], data, label)
                return inc["id"]
            self._put(ev.source, ev.event_id, rank, label, seen, data, seen_at=snap)
            disp = data["times"].get("dispatched") or (min(data["times"].values()) if data["times"] else None)
            ended = data["closed"] or data["times"].get("in_service") is not None
            if ended:                                        # over before we heard of it: on record, no incident
                if rep is None:
                    self.log(f"incident sources: {label}: an event recorded only (closed)")
                return None
            if self._standby(ev.source, ev.event_id, data, label, at, prev if rep else None):
                return None                                  # an HPN Alert 1: the standby pre-alert, never an incident
            iid = self._create_feed(ev.source, ev.event_id, data, label)
            if disp is not None and now - disp > MATCH_WINDOW_S:  # still open, first seen late (an outage, a first run)
                with self.store.tx() as db:
                    self.store._event(db, iid, "feed", f"{label}: first seen {_dur(now - disp)} after its dispatch", at=now)
            elif self.on_new_feed is not None:               # new and not a late first sight: the ntfy pre-alert
                self._announce(iid)
            others = list(similar)
            for o in maybe:                              # one call in two of our towns, perhaps: a person decides
                if all(x["id"] != o["id"] for x in others):
                    others.append(o)
            for other in others:
                self._possibly(iid, other)
            self._merge(ev.source, ev.event_id, iid, data, label)
            self._sweep_pages(iid, self._sweepable(iid), closed=False)   # a page card it didn't take (matched from the page)
            self.settle_nested(recheck=True)                 # a second call it could be: what was nested is full
            self._nest_late_safe(iid)                        # a page's card just made, not proven: into this one's
            return iid

    def _standby(self, source: str, ref: str, data: dict, label: str, at: float, prev: dict | None) -> bool:
        """A county event for an HPN Alert 1 that joined no incident: never an incident of its own (the department: an
        Alert 1 is a standby pre-alert, #369), so never one 60 Control mode takes as active either. It goes to the airport
        watch's Alert 1 pre-alert (sizeup/airport_watch.py standby: the open one, or one raised from it; never pushed:
        the county's details stay in the CAD), once per type it says; recorded here with no incident, so the event
        makes one when it becomes an Alert 2 / 3."""
        typ, sub = (self.feed_type(data, label)[:2] if data["type"] else ("", ""))
        if (typ, sub) != ("AIRPORT", "ALERT-1"):
            return False
        watch = getattr(self.cad, "airport_watch", None)
        if watch is not None and (prev or {}).get("type") != data["type"]:
            try:
                watch.standby(label, ref, f"{label}: {data['type']}", at, push=False)
            except Exception as e:  # noqa: BLE001 - the feed goes on
                self.log(f"incident sources: {label}: Alert 1 standby: {type(e).__name__}")
        self.log(f"incident sources: {label}: an Alert 1 (standby): no incident")
        return True

    @staticmethod
    def _disp(data: dict) -> float | None:
        t = data.get("times") or {}
        return t.get("dispatched") or (min(t.values()) if t else None)

    def _same_call(self, inc: dict, data: dict, now: float, before_s: float = SAME_CALL_S) -> bool:
        """May this feed event attach to that incident? Never when it ended (in service) before the incident was made: a
        different call. Never when it was dispatched more than SAME_CALL_S before the incident was made: an earlier call,
        open or not. An event first seen closed (or in service) only when dispatched at most SAME_CALL_BEFORE_S before
        the incident's creation and SAME_CALL_S after; one first seen open but late (an outage) within SAME_CALL_S
        either way: the same call, recovered. before_s: how long before the incident an open event may be dispatched
        (ALERT_WINDOW_S for an airport alert's: #369). Never one naming another aircraft (#380: other_aircraft)."""
        if self.other_aircraft(inc, heard_aircraft(data)):
            return False
        made = inc["created_at"]
        ended = (data.get("times") or {}).get("in_service")      # the event's own (a unit's may be an early cancel)
        if ended is not None and ended < made:
            return False
        disp = self._disp(data)
        if data.get("closed") or ended is not None:           # first seen over: only the same call, strictly
            return disp is not None and -SAME_CALL_BEFORE_S <= disp - made <= SAME_CALL_S
        if disp is not None and disp - made < -before_s:
            return False                                       # dispatched well before the incident: an earlier call
        if disp is not None and now - disp > MATCH_WINDOW_S:   # open, first seen late (an outage): within SAME_CALL_S
            return disp - made <= SAME_CALL_S
        # a page's card that got here late sounded nothing: only its own call's event joins it, a newer one is a new call
        return not self.store.made_late(inc) or (disp is not None and disp - made <= SAME_CALL_S)

    def _create_feed(self, source: str, ref: str, data: dict, label: str) -> int:
        typ, sub, note = self.feed_type(data, label)
        loc = data["location"].strip()
        f = {"type": typ, "subtype": sub, "type_note": note, "address": shown_location(loc)}
        named = self._common_fields(loc, data, True)         # a place's name: its address, the name as the place
        if named is not None:
            f.update(named)
        else:
            self.cad._auto_geo(f)                            # placed as before: the feed's street part and known town
            if f.get("lat") is None:                         # else the common place named at the address
                f.update(self._named_point(loc, data))
            f.update(address=self.normal(loc, data, f.get("geo_label") or ""), address_raw=loc,   # (shown as before)
                     address_alert=self._alert(loc, data))
            f.update(self._named_at(f["address"], loc))      # the name at it kept as the place
            f["unit"] = addrunit.split_trailing(loc)[1]      # an obvious apartment / suite, beside the text it is in
        # the remarks keep the feed's whole text (its unit, floor and named place), as they always have
        f["remarks"] = (f"{label} event {ref}: {data['type'] or 'type not given'} at {proper_case(loc) or '(no location)'}"
                        + (f"; units {', '.join(data['units'])}" if data["units"] else ""))[:4000]
        via = ""                     # never "60 Control": the console says the feed's label (the sheet has no code for it)
        iid = self.store.create_incident(**f, received_via=via, source=FEED_SOURCE, source_ref=f"feed:{source}:{ref}",
                                         status="queued")
        with self.store.tx() as db:
            db.execute("UPDATE source_reports SET incident_id = ? WHERE source = ? AND ref = ?", (iid, source, ref))
        self._fed_address(iid)
        self.log(f"incident sources: {label}: new event {iid}")
        if f.get("lat") is None:                             # (a highway: by its normalised marker or exit, _auto_geo)
            self._unplaced(iid, loc, label)
        rep = self._report(source, ref)
        self._apply(iid, None, data, label, rep["rank"] if rep else 1, created=True)
        self.cad._prealert_match(self.store.incident(iid))      # the phone pre-alert and the notices it answers
        return iid

    def _announce(self, iid: int) -> None:
        """The ntfy pre-alert (feedping.py) for a new feed incident: its type and subtype (their names, as the console
        shows them) and its address_alert (alert_location: built only from what parsed, with its unit; '' for none),
        nothing else of it, picked here by name: never the address as shown (a feed's free text may be in it). Never
        raises: a push never stands in the way of the incident."""
        try:
            made = self.store.incident(iid) or {}
            addr = str(made.get("address_alert") or "")    # what parsed (alert_location), never the feed's text
            typ, sub, L = str(made.get("type") or ""), str(made.get("subtype") or ""), self.cad.lists
            with about(f"dispatch:{iid}"):
                self.on_new_feed(L.name("event_types", typ) if typ else "", L.name("event_subtypes", sub) if sub else "",
                                 addr)
        except Exception as e:  # noqa: BLE001
            self.log(f"incident sources: feed pre-alert: {type(e).__name__}")

    def _move_units(self, db, old: int, iid: int, label: str, now: float) -> list[str]:
        """In the caller's transaction (_merge): the units automation put on old (a feed's duplicate) moved onto iid as
        they are: status, times, a unit history line on iid, automation's steps for them (undo there). One on both (a
        department placeholder too): cleared off old. iid pending -> active, as a dispatch makes it. A line on each."""
        names = []
        for a in db.execute("SELECT a.id, a.unit_id, u.name, u.status FROM assignments a JOIN units u ON u.id = a.unit_id "
                            "WHERE a.incident_id = ? AND a.cleared_at IS NULL ORDER BY a.id", (old,)).fetchall():
            kept = db.execute("SELECT id FROM assignments WHERE incident_id = ? AND unit_id = ? AND cleared_at IS NULL",
                              (iid, a["unit_id"])).fetchone()
            if kept:
                self.store.app_merged(db, a["id"], kept["id"], now)
                db.execute("UPDATE assignments SET cleared_at = ? WHERE id = ?", (now, a["id"]))
            else:
                db.execute("UPDATE assignments SET incident_id = ? WHERE id = ?", (iid, a["id"]))
                db.execute("UPDATE auto_steps SET incident_id = ? WHERE incident_id = ? AND unit_id = ? AND kind IN "
                           "('assign', 'status') AND undone_at IS NULL", (iid, old, a["unit_id"]))
                self.store._history(db, a["unit_id"], a["status"], a["status"], iid, label, now,
                                    f"moved from {_ref(self.store.incident(old))}: the same county event")
            names.append(a["name"])
        if names:
            if db.execute("UPDATE incidents SET status = 'active' WHERE id = ? AND status = 'pending'", (iid,)).rowcount:
                self.store._event(db, iid, "status", "Event status: active", label, at=now)
            i, o = self.store.incident(iid), self.store.incident(old)
            self.store._event(db, iid, "feed", f"{label}: {', '.join(names)} moved here from {_ref(o)} (the same "
                              "county event)", at=now)
            self.store._event(db, old, "feed", f"{label}: {', '.join(names)} moved to {_ref(i)}", at=now)
        return names

    def _retire_others(self, db, old: int, iid: int, source: str, alias: str) -> None:
        """A fold (_merge), in its transaction: another feed's live report on the duplicate is retired into that feed's
        report on the kept call (merged_into: it never rules the kept call, its in service never closes it); with no
        report of that feed there, it stays on the closed duplicate. Reports already retired stay as they are."""
        for r in db.execute("SELECT source, ref FROM source_reports WHERE incident_id = ? AND source != ? AND "
                            "merged_into = '' AND NOT (source = ? AND ref = ?)", (old, PAGING, source, alias)).fetchall():
            keep = db.execute("SELECT ref FROM source_reports WHERE incident_id = ? AND source = ? AND merged_into = '' "
                              "ORDER BY rank, first_seen LIMIT 1", (iid, r["source"])).fetchone()
            if keep is not None:
                db.execute("UPDATE source_reports SET merged_into = ?, incident_id = ? WHERE source = ? AND ref = ?",
                           (keep["ref"], iid, r["source"], r["ref"]))

    # Events automation writes with no operator (a feed's lines, the card's creation): anything else unsigned on an
    # incident is a person's (or unknown): worked
    AUTO_UNSIGNED = ("created", "feed", "system", "prealert", "auto")

    def _worked(self, iid: int) -> bool:
        """Not an incident only automation worked on. Decided positively: automation accepted it (60 Control mode:
        tracked, its "accept" step not undone), and nothing on it is a person's: no edit, note, alarm, radio linked or
        kept, page merge, attachment, reopen or close, and every timeline line signed by a feed, the page, the radio or
        "... · auto" (an unsigned one only of AUTO_UNSIGNED's kinds). Anything else (a blank operator too): worked."""
        one = self.store.one
        try:
            auto = (one("SELECT 1 AS x FROM auto_incidents WHERE incident_id = ? AND tracked_at IS NOT NULL", (iid,))
                    and one("SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND kind = 'accept' AND undone_at IS NULL",
                            (iid,)))
        except sqlite3.OperationalError:                     # no dispatch mode here: never automation's alone
            auto = None
        if not auto:
            return True
        if (self.manual(iid)
                or one("SELECT 1 AS x FROM alarms WHERE incident_id = ? LIMIT 1", (iid,))
                or one("SELECT 1 AS x FROM radio_links WHERE incident_id = ? AND why = 'manual' LIMIT 1", (iid,))
                or one("SELECT 1 AS x FROM page_merges WHERE (card_id = ? OR into_id = ?) AND merged_at IS NOT NULL "
                       "LIMIT 1", (iid, iid))):
            return True
        for q in ("SELECT 1 AS x FROM radio_link_kept WHERE incident_id = ? LIMIT 1",
                  "SELECT 1 AS x FROM attachments WHERE incident_id = ? LIMIT 1"):
            try:
                if one(q, (iid,)):
                    return True
            except sqlite3.OperationalError:                 # that feature's table not here: nothing of it
                pass
        bots = {PAGING_LABEL, "Paging", "Radio", "automation", *(r["label"] for r in self.store.q(
            "SELECT DISTINCT label FROM source_reports WHERE incident_id = ?", (iid,)))}
        for e in self.store.q("SELECT kind, operator FROM events WHERE incident_id = ?", (iid,)):
            op = (e["operator"] or "").strip()
            if e["kind"] in ("note", "dispatch", "remarks", "edit", "alarm", "upgrade", "reopened", "closed"):
                return True
            if not op:
                if e["kind"] not in self.AUTO_UNSIGNED:
                    return True
            elif op not in bots and not op.endswith(("· auto", *APP_OPS)):
                return True
        return False

    def _same_event(self, source: str, ref: str, data: dict) -> dict | None:
        """The report of another run of this county event (event_number: a re-dispatch, another agency or run number)
        on an open incident, this source's, not retired: the latest seen. None without one."""
        key = feed_event_number(ref, data)
        if not key:
            return None
        for r in self.store.q(f"SELECT r.* FROM source_reports r JOIN incidents i ON i.id = r.incident_id WHERE "
                              f"r.source = ? AND r.ref != ? AND r.merged_into = '' AND i.status IN "
                              f"({','.join('?' * len(OPEN))}) ORDER BY r.first_seen DESC", (source, ref, *OPEN)):
            if feed_event_number(r["ref"], json.loads(r["data"] or "{}")) == key:
                return r
        return None

    def _cross_town(self, source: str, ref: str, data: dict, label: str) -> tuple[dict | None, list[dict]]:
        """(the report of this source this live report is another of our towns' run of, else None; the incidents it is
        only possibly the same as): the module's "cross town". Two or more that fit: none joined, each possibly."""
        mine = _report_town(data)
        ours = own_towns()
        if not mine or mine.lower() not in ours:
            return None, []
        disp = self._disp(data)
        typ = self.feed_type(data, label)[0] if data["type"] else ""
        if disp is None or not typ:
            return None, []
        loc = str(data.get("location") or "")
        units = split_units(drop_departments(data.get("units") or []))
        fit: dict[int, dict] = {}
        maybe: dict[int, dict] = {}
        for r in self.store.q("SELECT r.* FROM source_reports r JOIN incidents i ON i.id = r.incident_id WHERE "
                              "r.source = ? AND r.ref != ? AND r.merged_into = '' AND i.status IN ('pending', 'active') "
                              "ORDER BY r.first_seen DESC", (source, ref)):
            d = json.loads(r["data"] or "{}")
            town, t = _report_town(d), self._disp(d)
            if (not town or town.lower() not in ours or town.lower() == mine.lower() or t is None
                    or abs(t - disp) > CROSS_TOWN_S or d.get("closed")
                    or (d.get("times") or {}).get("in_service") is not None):
                continue
            if (self.feed_type(d, label)[0] if d.get("type") else "") != typ:
                continue
            q = cross_town_place(loc, str(d.get("location") or ""), mine, town)
            shared = units_match(units, split_units(drop_departments(d.get("units") or [])))
            if q == "same" or (q == "near" and shared):
                fit.setdefault(r["incident_id"], r)
            elif q:
                maybe.setdefault(r["incident_id"], r)
        if len(fit) == 1:                                # another open call of ours there as well: which one?
            for i in self.store.q("SELECT * FROM incidents WHERE status IN ('pending', 'active') AND created_at "
                                  "BETWEEN ? AND ?", (disp - CROSS_TOWN_S, disp + CROSS_TOWN_S)):
                if i["id"] not in fit and any(cross_town_place(loc, x) for x in
                                              (match_address(i), i["place_address"], i["geo_label"]) if x):
                    maybe[i["id"]] = {"incident_id": i["id"]}
        if len(fit) == 1 and not maybe:
            return next(iter(fit.values())), []
        return None, [self.store.incident(i) for i in dict.fromkeys([*fit, *maybe])]

    def _co_run(self, source: str, ref: str, iid: int, data: dict, label: str, rank: int, seen: float, snap) -> None:
        """Another of our towns' run of the call on iid (_cross_town): kept live beside the other (both rule it:
        sizeup/cad/automode.py co-runs), one line "Also run in <Town>"."""
        town = _report_town(data)
        town = town if any(c.isupper() for c in town) else proper_case(town)
        with self.store.tx() as db:
            self._put(source, ref, rank, label, seen, data, incident_id=iid, seen_at=snap, db=db)
            self.store._event(db, iid, "feed", f"Also run in {town or '(no town)'} ({label})", at=self.clock())
        self.log(f"incident sources: {label}: another of our towns' run of the call on {iid}: both kept")

    def _redispatched(self, source: str, run: dict, ref: str, iid: int, data: dict, label: str, put) -> None:
        """Another run of the county event on iid (_same_event): the earlier run's report retired into this one (its
        later reports go to iid and change nothing: merged_into, as an alias's), kept on iid with its run numbers
        (decorate), and one line: "Redispatched: <agency> → <agency>" with the new run numbers. put(db): this run's
        report, written in the same transaction (never one run kept without the other retired)."""
        old = json.loads(run["data"] or "{}")
        ox, nx = old.get("extra") or {}, data.get("extra") or {}
        a, b = str(ox.get("jurisdiction") or ""), str(nx.get("jurisdiction") or "")
        new = [x for x in _runs(nx) if x not in _runs(ox)]
        text = (f"Redispatched: {a or '(no agency)'} → {b or '(no agency)'}" if a != b else "Redispatched") \
            + f" ({label}" + (f": run {', '.join(new)}" if new else "") + ")"
        with self.store.tx() as db:
            put(db)
            db.execute("UPDATE source_reports SET merged_into = ?, incident_id = ? WHERE source = ? AND ref = ?",
                       (ref, iid, source, run["ref"]))
            self.store._event(db, iid, "feed", text, at=self.clock())
        self.log(f"incident sources: {label}: another run of the county event on {iid}: the same incident")

    def _alias_incident(self, source: str, data: dict) -> dict | None:
        """The open incident one of this event's aliases already has (the event it was merged from)."""
        for a in data.get("aliases") or []:
            r = self._report(source, a)
            if r and r["incident_id"]:
                inc = self.store.incident(r["incident_id"])
                if inc["status"] in OPEN:
                    return inc
        return None

    def _merge(self, source: str, ref: str, iid: int, data: dict, label: str) -> None:
        """The feed merged its aliases into this event (see the module's "merge")."""
        for a in data.get("aliases") or []:
            r = self._report(source, a)
            if r is not None and r["merged_into"]:
                continue
            old = r["incident_id"] if r else None
            now = self.clock()
            dismiss = fold = False
            if old and old != iid:
                o = self.store.incident(old)
                mine = o["source"] == FEED_SOURCE and o["source_ref"] == f"feed:{source}:{a}"
                dismiss = o["status"] == "queued" and mine
                # accepted by automation only (60 Control mode), nobody working it: closed as a duplicate of this
                # one, its reports, page and units moved here (one a person worked on: kept, noted)
                # (and only into an accepted call: a queued or closed one keeps both, noted)
                fold = (not dismiss and mine and o["status"] in ("pending", "active")
                        and self.store.incident(iid)["status"] in ("pending", "active")
                        and DUPLICATE in self.store.lists.disposition_codes and not self._worked(old))
            if dismiss and self._must_stay(old, data):   # never gone with nothing left of it
                if self.store.incident(iid)["status"] not in OPEN:
                    dismiss = False
                    self._keep_row(old)
                elif self.store.incident(iid)["status"] == "queued":
                    self._keep_row(iid)                  # the card it goes into is kept in its place
            pages: list = []
            rank = self._report(source, ref)["rank"]
            with self.store.tx() as db:
                if r is None:                                # never seen here: on record, so it is ignored if it comes
                    db.execute("INSERT INTO source_reports (source, ref, rank, label, incident_id, first_seen, updated_at, "
                               "data, merged_into) VALUES (?, ?, ?, ?, NULL, ?, ?, '{}', ?)",
                               (source, a, rank, label, now, now, ref))
                else:                                        # its report moves only with a dismissed (or no) incident
                    move = old is None or dismiss or fold
                    db.execute("UPDATE source_reports SET merged_into = ?, incident_id = ? WHERE source = ? AND ref = ?",
                               (ref, iid if move else old, source, a))
                if dismiss or fold:                          # a page on the dismissed one moves with it
                    for p in db.execute("SELECT data FROM source_reports WHERE incident_id = ? AND source = ?",
                                        (old, PAGING)).fetchall():
                        pages += list(json.loads(p[0] or "{}").get("pages") or [])
                    db.execute("UPDATE source_reports SET incident_id = ? WHERE incident_id = ? AND source = ?",
                               (iid, old, PAGING))
                if dismiss or fold:                          # a person's Separate from it holds for the call kept
                    db.execute("INSERT INTO page_merges (card_id, into_id, ref, why, offered_at, separate_at, separate_by) "
                               "SELECT card_id, ?, ref, why, offered_at, separate_at, separate_by FROM page_merges WHERE "
                               "into_id = ? AND separate_at IS NOT NULL ON CONFLICT(card_id, into_id) DO UPDATE SET "
                               "nested = 0, separate_at = excluded.separate_at, separate_by = excluded.separate_by",
                               (iid, old))
                if fold:                                     # another feed's report of it, the automatic radio, units
                    self._retire_others(db, old, iid, source, a)
                    radio = [x[0] for x in db.execute("SELECT traffic_id FROM radio_links WHERE incident_id = ? AND "
                                                      "why != 'manual'", (old,)).fetchall()]
                    db.execute("INSERT OR IGNORE INTO radio_links (traffic_id, incident_id, why, unit) SELECT l.traffic_id, "
                               "?, l.why, l.unit FROM radio_links l WHERE l.incident_id = ? AND l.why != 'manual' AND NOT "
                               "EXISTS (SELECT 1 FROM radio_link_exclusions x WHERE x.traffic_id = l.traffic_id AND "
                               "x.incident_id = ?)", (iid, old, iid))  # never one a person took off this call
                    db.execute("DELETE FROM radio_links WHERE incident_id = ? AND why != 'manual'", (old,))
                    for x in radio:
                        self.cad.comms.touch(x)              # (inside its transaction: comms.py)
                    if radio:
                        self.cad.comms.rev += 1
                    self._move_units(db, old, iid, label, now)
                if old and old != iid:
                    o, i = self.store.incident(old), self.store.incident(iid)
                    self.store._event(db, iid, "feed", f"{label}: merged {_ref(o)} into this", at=now)
                    self.store._event(db, old, "feed", f"{label}: merged into {_ref(i)}"
                                      + ("" if dismiss or fold else " (kept: check it)"), at=now)
                if fold:                                     # closed in the same transaction as the move
                    self.store.close_in(db, old, DUPLICATE, label, now, into=iid)
            self.log(f"incident sources: MERGE {label}: event {old or 'none'} -> {iid}"
                     + (", dismissed" if dismiss else ", closed as a duplicate" if fold else ""))
            if dismiss:
                self.store.dismiss(old, operator=label, reason=f"merged into {_ref(self.store.incident(iid))}", into=iid)
            if fold:
                self._full_hook("fold", old, iid, now)        # the full department's state, after the merge's write
                self.cad.radiolog.units_soon(iid)            # the units moved: their radio since dispatch here
            if (dismiss or fold) and pages:
                self.cad.comms.link_pages(iid, pages)

    def _full_hook(self, name: str, *args) -> None:
        """A full department rule hook (sizeup/cad/fulldept.py), after the write it follows: its fault is logged and
        nothing else."""
        full = getattr(getattr(self.cad, "auto", None), "full", None)
        if full is None:
            return
        try:
            getattr(full, name)(*args)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: full department {name}: {type(e).__name__}")

    def _attached(self, inc: dict, source: str, label: str, rank: int, seen: float) -> None:
        """A note on the incident: this source has it too, how long after (or before) the one that made it."""
        first = self.store.one("SELECT source, label, MIN(first_seen) AS t FROM source_reports WHERE incident_id = ? "
                               "AND source != ?", (inc["id"], source))
        rel = ""
        if first and first["t"] is not None:
            gap = seen - first["t"]
            rel = f" {_dur(gap)} {'after' if gap >= 0 else 'before'} {first['label'] or first['source']}"
        auth = self.authority(inc["id"])
        lead = " · authoritative" if auth == rank and rank != PAGING_RANK else ""
        with self.store.tx() as db:
            self.store._event(db, inc["id"], "feed", f"{label} attached{rel}{lead}", at=self.clock())

    def _apply(self, iid: int, prev: dict | None, new: dict, label: str, rank: int, attach: bool = False,
               created: bool = False, report: tuple[str, str] | None = None) -> None:
        """A feed's event onto its incident: its fields where it is the authority and no person set them (see
        "authority"), and a timeline entry per change."""
        inc = self.store.incident(iid)
        auth = rank <= (self.authority(iid) or rank)
        if auth and report is not None:            # one call in two towns: the run first seen sets its fields, never
            first = self.store.one("SELECT ref FROM source_reports WHERE incident_id = ? AND source = ? AND merged_into "
                                   "= '' ORDER BY first_seen, ref LIMIT 1", (iid, report[0]))   # both, by turns
            auth = first is None or first["ref"] == report[1]
        hand = self.manual(iid)                    # a person's edit stands whatever the status, queued too
        old = prev or {"type": "", "location": "", "units": [], "times": {}, "unit_times": {}, "comments": [], "closed": False}
        notes: list[tuple[float, str]] = []
        now = self.clock()
        pre = label if auth else f"{label} (secondary)"
        fields: dict = {}
        code = county_type(new) or new["type"]
        if code and (prev is None or code != (county_type(old) or old["type"])):
            self._type_seen(new, code, label)
        if new["type"] and (new["type"] != old["type"] or county_type(new) != county_type(old) or attach):
            typ, sub, note = self.feed_type(new, label)
            named = feedtypes.split(new["type"])[1] or feedtypes.split(county_type(new))[1]
            if typ and typ == inc["type"] and not sub and inc["subtype"] and (not named or prev is None):
                # a subtype the feed's code doesn't contradict (a page's, the feed naming no SUB): kept; a SUB the feed
                # changed to one that names none of ours clears it (the line below says so)
                sub, note = inc["subtype"], inc["type_note"]
            if (typ == "ALARM" and not sub and (not named or prev is None) and inc["type"] == runcards.CO_TYPE
                    and inc["subtype"] in runcards.CO_SUBTYPES
                    and (premises := runcards.co_premises(self.page_said(iid)))):
                sub, note = premises, ""     # a CO page's place, kept under a bare alarm as its CO alarm subtype was
            differs = bool(typ) and (typ, sub) != (inc["type"], inc["subtype"])
            if auth and typ and not differs and prev is None and not created and "type" not in hand:
                # its first word on a card a second reading had typed: the phones are told now
                worse_mod.apply(self.cad, inc, worse_mod.type_steps(typ, sub), "county", label)
            if auth and differs and "type" in hand:
                notes.append((now, f"{label}: type {new['type']} (kept the type set by hand)"))
                if not created and new["type"] != old["type"]:      # worse: said, the type still the person's
                    had = worse_mod.type_steps(*self.feed_type(old, label)[:2]) if prev and old["type"] else {}
                    worse_mod.apply(self.cad, inc, {k: v for k, v in worse_mod.type_steps(typ, sub).items() if k not in had},
                                    "county", label)
            elif not created and new["type"] != old["type"]:
                notes.append((now, f"{pre}: type {new['type']}"))
            if auth and differs and "type" not in hand:
                fields.update(type=typ, subtype=sub, type_note=note)
            if (auth and feedtypes.is_miss(note) and "type" not in hand and typ == fields.get("type", inc["type"])
                    and not fields.get("subtype", inc["subtype"])
                    and not self.store.one("SELECT 1 AS x FROM events WHERE incident_id = ? AND text = ? LIMIT 1",
                                           (iid, note[:2000]))):
                notes.append((now, note))                    # "... subtype X not in Service's subtypes": once
        if ("type" not in fields and auth and "type" not in hand and not inc["type"]
                and not self.feed_type(new, label)[0]):
            # the incident has no type at all and the feed's type field gives none of ours: a comment that is a type
            # line gives it ("authority"). Never over a type already set, whoever set it
            typ, sub, note = self._comment_type(new["comments"], label)
            if typ:
                fields.update(type=typ, subtype=sub, type_note=note)
        loc = new["location"].strip()
        if loc and (loc != old["location"].strip() or attach):
            differs = not created and not same_place(loc, match_address(inc))
            shown = self.normal(loc, new, inc["geo_label"])
            if auth and differs and "location" in hand:
                notes.append((now, f"{label}: location {shown} (kept the location set by hand)"))
            elif not created:
                notes.append((now, f"{pre}: location {shown}"))
            if auth and differs and "location" not in hand:
                fields.update(self._location_fields(iid, loc, new, label))
        if (loc and auth and not created and "lat" not in fields and inc["lat"] is None and inc["status"] in OPEN
                and not {"pin", "location"} & hand and self._retry_point(iid, loc) and self._here(loc, inc)):
            # an open incident at this report's place with no map point (a page's location the gazetteer wasn't sure
            # of, a highway's text the place search once read as nothing): its point now, the address as it is
            g = self._point(iid, loc, new, label)
            if g["lat"] is not None:
                fields.update(g, geo_alts="")                # (a page's unsure readings: the feed's point is sure)
                notes.append((now, f"{label}: map point {g['geo_label']}"))
        if new["units"] != list(old["units"]):
            added = [u for u in new["units"] if u not in old["units"]]
            gone = [u for u in old["units"] if u not in new["units"]]
            notes.append((now, f"{pre}: units {', '.join(new['units']) or '(none)'}"
                          + (f" (+{', '.join(added)})" if added and old["units"] else "")
                          + (f" (-{', '.join(gone)})" if gone else "")))
        for k in TIME_KEYS:
            t = new["times"].get(k)
            if t is not None and t != old["times"].get(k):
                notes.append((t, f"{pre}: {TIME_WORDS[k]} {_hm(t)}"))
        for u, ts in new["unit_times"].items():
            was = old["unit_times"].get(u) or {}
            for k in TIME_KEYS:
                t = ts.get(k)
                if t is not None and t != was.get(k):
                    notes.append((t, f"{pre}: {u} {TIME_WORDS[k]} {_hm(t)}"))
        had = {(float(a), b) for a, b in old["comments"]}
        said: dict[str, float] = {}                          # the words -> when last shown (the old ones replayed)
        for a, b in sorted(old["comments"], key=lambda c: float(c[0])):
            w = " ".join(str(b).split())
            if w not in said or abs(float(a) - said[w]) > COMMENT_REPEAT_S:
                said[w] = float(a)
        for a, text in new["comments"]:
            if (float(a), text) in had:
                continue
            words = " ".join(str(text).split())
            last = said.get(words)
            if not re.sub(r"[\W_]+", "", words) or (last is not None and abs(float(a) - last) <= COMMENT_REPEAT_S):
                continue                                     # nothing said, or the same words again soon: one line (#365)
            said[words] = float(a)
            notes.append((float(a), f"{label} comment: {text}"))
        was_x, now_x = old.get("extra") or {}, new.get("extra") or {}
        for k in sorted(set(was_x) | set(now_x)):
            if was_x.get(k) != now_x.get(k):
                notes.append((now, f"{pre}: {k.replace('_', ' ')} {_shown(now_x.get(k))}"))
        if bool(new["closed"]) != bool(old["closed"]):
            notes.append((now, f"{pre}: {'closed' if new['closed'] else 'reopened'}"))
        if fields and inc["status"] in OPEN:
            try:
                self.store.update_incident(iid, fields, operator=label, log=False, by="county", announce=not created)
                if "address" in fields:
                    self._fed_address(iid)
            except Exception as e:  # noqa: BLE001 - a field the lists refuse: the timeline still says it
                notes.append((now, f"{label}: not applied ({type(e).__name__})"))
        if notes:
            with self.store.tx() as db:
                for at, text in notes:
                    self.store._event(db, iid, "feed", text[:2000], at=at)
        notif = getattr(self.cad, "notif", None)
        if notif is not None and (notes or fields):
            notif.scan(iid)                                  # a notification's comments: its sub-type, hydrants (notif.py)

    def feed_type(self, data: dict, label: str) -> tuple[str, str, str]:
        """A feed report's type as ours (Cad.map_type): its type, its feed and its own code (extra "county_type")."""
        return self.cad.map_type(str(data.get("type") or ""), label, source=str(data.get("source") or ""),
                                 county=county_type(data))

    def _type_seen(self, data: dict, code: str, label: str) -> None:
        """A feed's code counted for Settings > Lists > Feed types (feedtypes.note_seen). Never fails the report."""
        try:
            with self.store.tx() as db:
                feedtypes.note_seen(db, str(data.get("source") or ""), code, label, str(data.get("type") or ""),
                                    self.clock())
        except FencedWrite:
            raise                                            # not the leader: the report isn't ours to apply either
        except Exception as e:  # noqa: BLE001 - only the Settings list
            self.log(f"incident sources: {label}: feed type not counted ({type(e).__name__})")

    def feed_types_seen(self) -> list[dict]:
        """Settings > Lists > Feed types: the codes seen lately that nothing maps fully (no type of ours, or our type
        with no subtype for the code's SUB when that type has subtypes and no exact row says "none"), newest first, with
        what they map to now. Worked out again only when a code is seen, the rows or the lists change (every Settings
        read asks)."""
        L = self.cad.lists
        rows = self.cad._feed_type_rows()
        mark = self.store.one("SELECT COUNT(*) AS n, MAX(last_at) AS at, TOTAL(n) AS events FROM feed_types_seen")
        ed = getattr(self.cad, "settings", None)
        key = (tuple(mark.values()) if mark else (), ed.settings_rev() if ed is not None else id(L),
               int(self.clock() // 3600))
        if self._seen_cache[0] == key:
            return [dict(r) for r in self._seen_cache[1]]
        since = self.clock() - feedtypes.SEEN_DAYS * 86400
        out = []
        for r in self.store.q("SELECT * FROM feed_types_seen WHERE last_at >= ? ORDER BY last_at DESC", (since,)):
            hit = feedtypes.lookup(rows, r["source"], r["code"], L)
            if hit is not None and (hit[2] or hit[1]):
                continue                                     # the department's row says it all
            typ, sub, _ = self.feed_type({"type": r["sent"], "source": r["source"],
                                          "extra": {"county_type": r["code"]}}, r["label"])
            if typ and (sub or not feedtypes.split(r["code"])[1] or not L.subtypes_for(typ)):
                continue                                     # mapped in full now (or a type with no subtypes)
            out.append({"source": r["source"], "label": r["label"], "code": r["code"], "n": r["n"],
                        "last_at": r["last_at"], "type": typ, "subtype": sub, "state": "partly" if typ else "unmapped"})
            if len(out) >= feedtypes.SHOWN:
                break
        self._seen_cache = (key, out)
        return [dict(r) for r in out]

    def page_said(self, iid: int) -> str:
        """The words of the pages on an incident."""
        return " . ".join(x for r in self.store.q("SELECT data FROM source_reports WHERE incident_id = ? AND source = ?",
                                                  (iid, PAGING))
                          for x in pagenest.transcript(json.loads(r["data"] or "{}").get("lines")))

    def _comment_type(self, comments, label: str) -> tuple[str, str, str]:
        """(TYPE, SUBTYPE, note) from a feed's comment that is a type line (dispatch_lines: "~GENERAL FIRE ALARM")
        and a type of ours as Cad.map_type reads it. ("", "", "") without one."""
        for words in dispatch_lines(comments):
            typ, sub, note = self.cad.map_type(words, label)
            if typ:
                return typ, sub, note
        return "", "", ""

    def _feed_closed(self, iid: int, source: str, ref: str, label: str) -> bool:
        """The feed closed its event: the queued incident only it made, untouched by anyone, is dismissed. True if so.
        Never one kept for a person (_keep_card)."""
        inc = self.store.incident(iid)
        if not (inc["status"] == "queued" and inc["source"] == FEED_SOURCE and inc["source_ref"] == f"feed:{source}:{ref}"):
            return False
        if self.store.one("SELECT 1 AS x FROM kept_cards WHERE incident_id = ?", (iid,)):
            return False
        touched = (self.manual(iid)
                   or self.store.one("SELECT 1 AS x FROM source_reports WHERE incident_id = ? AND merged_into = '' "
                                     "AND NOT (source = ? AND ref = ?) LIMIT 1", (iid, source, ref))
                   or self.store.one("SELECT 1 AS x FROM assignments WHERE incident_id = ? LIMIT 1", (iid,))
                   or self.store.one("SELECT 1 AS x FROM events WHERE incident_id = ? AND kind IN ('note', 'dispatch', "
                                     "'remarks', 'tones', 'attach', 'status', 'edit', 'alarm', 'prealert') LIMIT 1", (iid,))
                   or self.store.one("SELECT 1 AS x FROM alarms WHERE incident_id = ? LIMIT 1", (iid,))
                   or self.store.one("SELECT 1 AS x FROM radio_links WHERE incident_id = ? LIMIT 1", (iid,)))
        notices = getattr(self.cad, "notices", None)
        if touched:
            return False
        if notices is not None and notices.waits(iid):                 # PCFD dispatching: a person takes it off
            return False
        if notices is not None and notices.holds_queued(iid):          # still out: it stays up (notices.py)
            notices.stays(iid, label)
            return False
        self.store.dismiss(iid, operator=label, reason=f"closed in {label}")
        self.log(f"incident sources: {label}: event {iid} dismissed (closed in the feed)")
        return True

    def _kept(self, iid: int) -> bool:
        return self.store.one("SELECT 1 AS x FROM kept_cards WHERE incident_id = ?", (iid,)) is not None

    def _keep_row(self, iid: int) -> None:
        with self.store.tx() as db:
            db.execute("INSERT OR IGNORE INTO kept_cards (incident_id) VALUES (?)", (iid,))

    def _must_stay(self, iid: int, data: dict) -> bool:
        """Kept already, or one the county's word would keep (PCFD dispatching now, or it began under it)."""
        return self._kept(iid) or (self.keeps_card is not None and self.keeps_card(iid, data))

    def _keep_card(self, iid: int, data: dict, label: str) -> None:
        """A queued card the county's close and a drop-off never take off the queue (the admin, 2026-12-27): one that
        came in under PCFD dispatching, or whose county event is over while PCFD dispatches (keeps_card). Only a person
        accepts or dismisses it, from then on in either mode. While the county has it closed, the card says so: no
        "not accepted" reminder, and a later event or page is not matched to it (_done_cards)."""
        inc = self.store.incident(iid)
        if inc["status"] != "queued":
            return
        row = self.store.one("SELECT county_closed FROM kept_cards WHERE incident_id = ?", (iid,))
        if row is None and not (_is_over(data) and self.keeps_card is not None and self.keeps_card(iid, data)):
            return
        runs = [json.loads(r["data"] or "{}") for r in self.store.q(
            "SELECT data FROM source_reports WHERE incident_id = ? AND source != ? AND merged_into = ''", (iid, PAGING))]
        had = row["county_closed"] if row else None
        closed = had
        if runs and all(county_ended(d) for d in runs):      # (two towns: every run)
            times = [t for d in runs if (t := (d.get("times") or {}).get("in_service")) is not None]
            closed = had if had is not None else max(times, default=self.clock())
        elif not all(_is_over(d) for d in runs):             # the county shows it open again
            closed = None
        with self.store.tx() as db:
            db.execute("INSERT INTO kept_cards (incident_id, county_closed) VALUES (?, ?) ON CONFLICT(incident_id) DO "
                       "UPDATE SET county_closed = excluded.county_closed", (iid, closed))
            if closed is not None and had is None:
                self.store._event(db, iid, "feed", f"County closed {datetime.fromtimestamp(closed, TZ):%H:%M} ({label})",
                                  at=self.clock())

    def county_closed(self) -> dict[int, float]:
        """{event id: when} for the kept cards the county has closed, accepted or dismissed since or not."""
        return {r["incident_id"]: r["county_closed"] for r in self.store.q(
            "SELECT incident_id, county_closed FROM kept_cards WHERE county_closed IS NOT NULL")}

    def _done_cards(self) -> dict[int, float]:
        """Those still queued. To a new report they are finished calls, not open ones: another event or page at the
        address is its own; only one heard late for that same run still joins (page_finished)."""
        return {r["incident_id"]: r["county_closed"] for r in self.store.q(
            "SELECT k.incident_id, k.county_closed FROM kept_cards k JOIN incidents i ON i.id = k.incident_id "
            "WHERE k.county_closed IS NOT NULL AND i.status = 'queued'")}

    def on_seen(self, d: dict) -> int:
        """A "source_seen" from the station: the ids in the feed's last snapshot. An open report on an open incident
        that the feed no longer lists is noted once (gone_at); one listed again is cleared. How many newly gone."""
        src = str(d.get("source") or "")
        ids = d.get("ids")
        if not SOURCE_ID.fullmatch(src) or src == PAGING or not isinstance(ids, list):
            raise SourceError(f"bad source_seen {src!r}")
        if not d.get("complete", True):
            return 0                                         # a cut list: nothing can be told missing
        listed = {str(x) for x in ids}
        label = str(d.get("label") or src)[:60]
        now, n = self.clock(), 0
        gone: list[int] = []
        with self._lock:
            rows = self.store.q(f"SELECT r.ref, r.incident_id, r.data, r.gone_at FROM source_reports r JOIN incidents i "
                                f"ON i.id = r.incident_id WHERE r.source = ? AND r.merged_into = '' AND i.status IN "
                                f"({','.join('?' * len(OPEN))})", (src, *OPEN))
            with self.store.tx() as db:
                for r in rows:
                    if r["ref"] in listed:
                        if r["gone_at"] is not None:
                            db.execute("UPDATE source_reports SET gone_at = NULL WHERE source = ? AND ref = ?", (src, r["ref"]))
                        continue
                    if r["gone_at"] is not None or json.loads(r["data"] or "{}").get("closed"):
                        continue
                    db.execute("UPDATE source_reports SET gone_at = ? WHERE source = ? AND ref = ?", (now, src, r["ref"]))
                    self.store._event(db, r["incident_id"], "feed", f"{label}: no longer listed (open here)", at=now)
                    if (json.loads(r["data"] or "{}").get("times") or {}).get("in_service") is None:
                        gone.append(r["incident_id"])    # (one in service: its own close is under way)
                    n += 1
        if n:
            self.settle_nested()                             # a nested page's call dropped off: a full card, for good
            self.log(f"incident sources: {label}: {n} open no longer listed")
        auto = getattr(self.cad, "auto", None)
        for iid in dict.fromkeys(gone):                      # (outside this lock: automation takes its own)
            if auto is not None and not self.store.one(
                    "SELECT 1 AS x FROM source_reports WHERE incident_id = ? AND source != ? AND merged_into = '' AND "
                    "gone_at IS NULL AND NOT json_extract(data, '$.closed') AND "
                    "json_extract(data, '$.times.in_service') IS NULL", (iid, PAGING)):
                auto.on_gone(iid, now, label)                # no live run of it still listed: a person closes it
        rel, at = getattr(auto, "rel", None), d.get("at")    # a unit these calls' unchanged reports still leave out
        if rel is not None and isinstance(at, (int, float)) and not isinstance(at, bool):
            rel.still_listed(src, sorted(listed), float(at))
        return n

    # -- the paging decoder -------------------------------------------------------------------------------------------

    def paging_incident(self, ref: str) -> int | None:
        r = self._report(PAGING, ref)
        return r["incident_id"] if r else None

    def _reading(self, at: float, location: str, units, typ: str, data: dict, exclude: int | None = None) -> str:
        """The address to match a page on: as read (its first), or another its own words also say, when that one is an
        open county call's and the first is no open incident's. 60 Control says the address twice, and speech-to-text may
        garble one of them. Two readings of one address only: said in the same page, on a like street or with the same
        number. The county's number exactly, the same kind of call, and every rule a join has (match_all or the score's
        "strong", the time window, the veto); two calls it could be: as read.
        A corner read as the address: the number the words say on one of its streets ("1212 Sample Road", also
        doubled), by the same rules, and never a call in a town the page's tones aren't for."""
        kp = place_key(location)
        corner = kp is not None and kp[0] == "x"
        if not corner and (kp is None or kp[0] != "addr" or not kp[1]):
            return location
        others = []
        for line in pagenest.transcript(data.get("lines")):
            said = addresses(line)
            if corner or any(same_place(location, x) for x in said):
                others += [x for x in said if not same_place(location, x)]
        others = [x for x in dict.fromkeys(others) if (k := place_key(x)) is not None and k[0] == "addr"
                  and (any(self._like_street(k[4], st[2]) for st in kp[1]) if corner
                       else k[1] == kp[1] or self._like_street(k[4], kp[4]))]
        if not others:
            return location
        for inc in self.store.q(f"SELECT * FROM incidents WHERE status IN ({','.join('?' * len(OPEN))}) AND created_at "
                                "BETWEEN ? AND ?", (*OPEN, at - MATCH_WINDOW_S, at + MATCH_WINDOW_S)):
            if inc["id"] != exclude and inc["id"] not in self._done_cards() and any(
                    place_key(x) is not None and same_place(location, x)
                    for x in (match_address(inc), inc["place_address"], inc["geo_label"])):
                return location                              # an open incident at the address as read
        found = {}
        for x in others:
            rec = dict(data, location=x, units=list(units or []), at=at)
            inc, _ = self.match_all(PAGING, at, x, units, typ, exclude=exclude, towns=data.get("towns") or (), data=rec)
            if inc is None or not self._has_feed(inc["id"]):
                ev = self.page_feed(at, x, rec, exclude=exclude)
                inc = ev.inc if ev is not None and ev.decision == "strong" else None
            if inc is None or not self._page_same_call(inc, at, typ) or self._vetoed(inc, x, rec):
                continue
            d = json.loads(self._best_feed(inc["id"])["data"] or "{}")
            fits = ("exact", "doubled") if corner else ("exact",)
            raw = str(d.get("location") or "")               # not read as the page's address: never another town's call
            town = _town(raw) or _town(match_address(inc)) or _town(inc["address"] or "")
            ours = {str(t).lower() for t in data.get("towns") or ()}
            if corner and town and ours and town not in ours:
                continue
            if self._number_fit_of(inc, d, x) in fits and self._kind_fits(inc, typ):
                found.setdefault(inc["id"], x)
        return next(iter(found.values())) if len(found) == 1 else location

    # -- "upgrade of your last alarm" (sizeup/cad/upgrade.py, #1650) ------------------------------------------------------

    def upgrade_calls(self, at: float, exclude: int | None = None) -> list:
        """The calls a page on the last alarm may be about: open ones and ones closed a short while ago."""
        from sizeup.cad.upgrade import CLOSED_ASK_S, UPGRADE_S, Call
        self._towns()
        states = (*OPEN, "closed")
        rows = self.store.q(f"SELECT * FROM incidents WHERE status IN ({','.join('?' * len(states))}) AND created_at "
                            "BETWEEN ? AND ?", (*states, at - UPGRADE_S, at + MATCH_WINDOW_S))
        nested = {r["card_id"] for r in self.store.q("SELECT card_id FROM page_merges WHERE nested = 1")}
        done, out = self._done_cards(), []
        for r in self._calls_only(rows):
            closed = done.get(r["id"]) or (r["closed_at"] if r["status"] == "closed" else None)
            if r["id"] == exclude or r["id"] in nested or closed is not None and at - closed > CLOSED_ASK_S:
                continue
            pages = [json.loads(x["data"] or "{}") for x in self.store.q(
                "SELECT data FROM source_reports WHERE source = ? AND incident_id = ?", (PAGING, r["id"]))]
            places = [match_address(r), r["address"], r["place_address"], r["geo_label"], *self._feed_locations(r["id"]),
                      *(d.get("location") for d in pages)]
            out.append(Call(r["id"], tuple(dict.fromkeys(str(x) for x in places if x)), r["created_at"],
                            bool(pages) or r["source"] == PAGE_SOURCE,
                            tuple(sorted({x for d in pages for x in d.get("depts") or ()})), closed))
        return out

    def upgrade_choice(self, at: float, location: str, data: dict, exclude: int | None = None):
        """(what the page's words are: "upgrade" | "news" | "", which_call's answer for those two, else None)."""
        from sizeup.cad import upgrade
        words = [str(x) for x in data.get("words") or []]
        read = [upgrade.read_upgrade(x) for x in words]
        kind = "" if upgrade.CANCEL in read else next((k for k in (upgrade.UPGRADE, upgrade.NEWS) if k in read), "")
        if not kind:
            return "", None
        said = [location, *(a for line in words for a in addresses(line))]
        return kind, upgrade.which_call(said, at, self.upgrade_calls(at, exclude), data.get("depts") or (),
                                        bool(data.get("other_town")))

    def join_upgrade(self, card: int, into: int) -> None:
        """The page's own card put on the call it upgrades, at once: a merge like a person's, so the same Undo takes it
        apart. Callers hold self._lock from the card's creation, so nothing sees it as a call of its own."""
        with self._lock, self._joining(card, into):
            self._merge_page(card, into, UPGRADE_BY, False, upgrade=True)

    def joined_onto(self, ref: str, iid: int) -> bool:
        """This monitor incident's own card (source_ref ref) is merged into that call: its repeats enrich the call."""
        return self.store.one("SELECT 1 AS x FROM page_merges m JOIN incidents c ON c.id = m.card_id WHERE "
                              "c.source_ref = ? AND m.into_id = ? AND m.merged_at IS NOT NULL AND m.undone_at IS NULL "
                              "LIMIT 1", (ref, iid)) is not None

    def ask_card(self, ref: str, at: float, data: dict, into: int, make) -> None:
        """A page's own card (make()) with "Upgrade of #N?", its report under ref."""
        self._put(PAGING, ref, PAGING_RANK, PAGING_LABEL, at, dict(
            data, at=at, location=data["f"]["address"], units=[], full=True,
            merge_offer={"into": into, "why": ["upgrade: closed"]}))
        self.created_by_page(ref, make(), [])

    # -- how likely a page belongs to which open call (laterpage.rate, #1707): shown and stored, never acted on -----------

    def _rate(self, ref: str, at: float, location: str, data: dict, card: int | None = None,
              calls: list | None = None) -> None:
        """This page against the open calls, kept in page_ratings. It never stops or changes the page."""
        from sizeup.cad import laterpage
        try:
            said, choice = self.upgrade_choice(at, location, data, exclude=card)
            last = (choice.join or choice.ask) if said == "upgrade" and choice is not None else None
            chosen = last is not None and choice.join is not None
            theirs = bool(data.get("other_town")) or str((data.get("f") or {}).get("type_note") or "").startswith("mutual aid")
            got = laterpage.rate(self.later_page(at, location, data),
                                 self._rated_calls(card) if calls is None else [c for c in calls if c.id != card],
                                 theirs, last, chosen)
            self._keep_rating(ref, card, got, laterpage.unsure(got))
        except FencedWrite:
            raise
        except Exception as e:  # noqa: BLE001 - the page goes on without a rating
            self.log(f"incident sources: page not rated: {type(e).__name__}")

    def _rated_calls(self, card: int | None = None) -> list:
        """The open calls a page may be rated against: never a notice, nor a page's card still waiting."""
        waiting = {r["id"] for r in self.store.q("SELECT id FROM incidents WHERE status = 'queued' AND source = ?",
                                                 (PAGE_SOURCE,)) if not self._has_feed(r["id"])}
        return [c for c in self.open_calls() if c.id != card and c.id not in waiting]

    def _keep_rating(self, ref: str, card: int | None, got: list, unsure: bool) -> None:
        had = {r["call_id"]: r for r in self.store.q("SELECT * FROM page_ratings WHERE ref = ?", (ref,))}
        rows = {r.id: (r.level, r.score, json.dumps(r.reasons), int(unsure)) for r in got}
        now_ = {k: (r["level"], r["score"], r["reasons"], r["unsure"]) for k, r in had.items() if r["current"]}
        if rows == now_:
            return
        now = self.clock()
        with self.store.tx() as db:
            db.execute("UPDATE page_ratings SET current = 0 WHERE ref = ?", (ref,))
            for call, row in rows.items():
                db.execute("INSERT INTO page_ratings (ref, call_id, card_id, level, score, reasons, unsure, at) VALUES "
                           "(?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(ref, call_id) DO UPDATE SET level = excluded.level, "
                           "score = excluded.score, reasons = excluded.reasons, unsure = excluded.unsure, at = excluded.at, "
                           "current = 1, card_id = COALESCE(excluded.card_id, card_id)", (ref, call, card, *row, now))
        best = f"best event {got[0].id} {got[0].level}" if got else "no call now"
        self.log(f"incident sources: page {ref} rated: {len(got)} calls, {best}, unsure {'yes' if unsure else 'no'}")

    def _rate_waiting(self) -> None:
        """A county report was applied: the pages' cards still waiting are rated against the calls as they are now."""
        try:
            rows = self.store.q("SELECT c.id, r.ref, r.first_seen, r.data FROM incidents c JOIN source_reports r ON "
                                "r.incident_id = c.id AND r.source = ? WHERE c.status = 'queued' AND c.source = ?",
                                (PAGING, PAGE_SOURCE))
            rows = [r for r in rows if not self._has_feed(r["id"])]
            if not rows:
                return
            calls = self._rated_calls()
        except Exception as e:  # noqa: BLE001 - the county's event is kept whatever this does
            self.log(f"incident sources: pages not rated: {type(e).__name__}")
            return
        for r in rows:
            d = json.loads(r["data"] or "{}")
            self._rate(r["ref"], r["first_seen"], d.get("location") or "", d, card=r["id"], calls=calls)

    def _outcome(self, ref: str, card: int | None) -> tuple[str, int | None]:
        """What became of a rated page, from what the joins themselves keep."""
        merges = self.store.q("SELECT * FROM page_merges WHERE card_id = ?", (card,)) if card else []
        merged = next((m for m in merges if m["merged_at"] is not None), None)
        if merged is None and (m := next((m for m in merges if m["undone_at"] is not None), None)):
            return "undone", m["into_id"]
        if card and (j := self.store.one("SELECT split_into FROM page_joins WHERE card_id = ?", (card,))) and j["split_into"]:
            return "split", j["split_into"]
        if merged is not None:
            return "rule" if merged["merged_by"] == UPGRADE_BY else "person", merged["into_id"]
        rep = self._report(PAGING, ref)
        on = rep["incident_id"] if rep else None
        if on and on != card:
            return "rule", on
        if m := next((m for m in merges if m["separate_at"] is not None), None):
            return "split", m["into_id"]
        if card and (status := self.store.incident(card)["status"]) != "queued":
            return "dismissed" if status == "dismissed" else "alone", None
        return "", None

    def _settle_ratings(self, now: float) -> None:
        try:
            if self.store.q("SELECT 1 FROM page_ratings WHERE at < ? LIMIT 1", (now - KEEP_EVENTS_S,)):
                with self.store.tx() as db:
                    db.execute("DELETE FROM page_ratings WHERE at < ?", (now - KEEP_EVENTS_S,))
            # every row of a page looked at lately: a call rated after its outcome settled gets it too
            pages: dict[str, list] = {}
            for r in self.store.q("SELECT ref, card_id, outcome, outcome_call FROM page_ratings WHERE ref IN "
                                  "(SELECT ref FROM page_ratings WHERE at > ?)", (now - RATING_SETTLES_S,)):
                pages.setdefault(r["ref"], []).append(r)
            for ref, rows in pages.items():
                got = self._outcome(ref, next((r["card_id"] for r in rows if r["card_id"]), None))
                if any(got != (r["outcome"], r["outcome_call"]) for r in rows):
                    with self.store.tx() as db:
                        db.execute("UPDATE page_ratings SET outcome = ?, outcome_call = ? WHERE ref = ?", (*got, ref))
        except FencedWrite:
            return                                           # not the leader: the leader's to write, nothing to say
        except Exception as e:  # noqa: BLE001 - a record only: the ticker goes on
            self.log(f"incident sources: page ratings: {type(e).__name__}")

    def _rating_state(self, incs: list[dict]) -> None:
        """For the screens (decorate): rating [{into, ref, level, reasons, merge}] on a page's own open card, and
        page_ratings [{at, level, reasons, card}] on an open call for each page now on it."""
        by = {i["id"]: i for i in incs if i.get("status") in OPEN}
        if not by:
            return
        done = self._done_cards()
        ids = list(by)
        for k in range(0, len(ids), 500):
            part = ids[k:k + 500]
            marks = ",".join("?" * len(part))
            for r in self.store.q(f"SELECT * FROM page_ratings WHERE current = 1 AND card_id IN ({marks}) "
                                  "ORDER BY score DESC", part):
                card, t = by[r["card_id"]], by.get(r["call_id"])
                rep = self._report(PAGING, r["ref"])
                if t is None or r["call_id"] in done or card.get("source") != PAGE_SOURCE or not rep \
                        or rep["incident_id"] != card["id"]:
                    continue
                card.setdefault("rating", []).append(
                    {"into": t["id"], "ref": _ref(t), "level": r["level"], "reasons": json.loads(r["reasons"]),
                     "merge": card["status"] == "queued" and self._has_feed(t["id"])})
            for r in self.store.q(f"SELECT p.*, s.first_seen FROM page_ratings p JOIN source_reports s ON s.source = ? "
                                  f"AND s.ref = p.ref AND s.incident_id = p.call_id WHERE p.current = 1 AND "
                                  f"p.call_id IN ({marks}) ORDER BY s.first_seen", (PAGING, *part)):
                by[r["call_id"]].setdefault("page_ratings", []).append(
                    {"at": _hm(r["first_seen"])[:5], "level": r["level"], "reasons": json.loads(r["reasons"]),
                     "card": r["card_id"]})

    # -- a page at the place of a county call (sizeup/cad/laterpage.py, #1665) ----------------------------------------------

    def _open_call(self, r: dict):
        from sizeup.cad.laterpage import Open
        feeds = [json.loads(x["data"] or "{}") for x in self.store.q(
            "SELECT data FROM source_reports WHERE source != ? AND incident_id = ?", (PAGING, r["id"]))]
        best = self._best_feed(r["id"])
        disp = (self._disp(json.loads(best["data"] or "{}")) or best["first_seen"]) if best else r["created_at"]
        places = [match_address(r), r["address"], r["place_address"], r["geo_label"], *self._feed_locations(r["id"])]
        named = [str(x) for x in (*places, *(d.get("location") for d in feeds)) if x]
        names = [m.strip() for x in named for m in re.findall(r"@([^:,@()]+)", x)]
        units = [x["name"] for x in self.store.q(
            "SELECT u.name FROM assignments a JOIN units u ON u.id = a.unit_id WHERE a.incident_id = ? AND "
            "a.cleared_at IS NULL", (r["id"],))]
        return Open(r["id"], tuple(dict.fromkeys(str(x) for x in places if x)), disp, best is not None,
                    frozenset([*units, *(u for d in feeds for u in d.get("units") or ())]), str(r["cross_street"] or ""),
                    tuple(dict.fromkeys(names)), pagematch.families(r["type"], r["subtype"]))

    def open_calls(self) -> list:
        import dataclasses
        self._towns()
        rows = self.store.q(f"SELECT * FROM incidents WHERE status IN ({','.join('?' * len(OPEN))})", OPEN)
        nested = {r["card_id"] for r in self.store.q("SELECT card_id FROM page_merges WHERE nested = 1")}
        done = self._done_cards()
        out = []
        for r in self._calls_only(rows):
            if r["id"] in done or r["id"] in nested:
                continue
            if self.cad.lists.is_notification(r["type"]) or self.store.notice(r["id"]):
                continue                                    # nobody goes to it: a page is never part of it
            call, best = self._open_call(r), self._best_feed(r["id"])
            # with a feed down or silent, or the event off its list, nobody can say the county has nothing newer
            live = best is not None and self._feed_fresh(best["source"]) and self._live_feed(r["id"])
            out.append(dataclasses.replace(call, county=live))
        return out

    def later_choice(self, at: float, location: str, data: dict, exclude: int | None = None) -> int | None:
        """The county call this page is part of by its place (laterpage.page_call). 60 Control dispatching only."""
        from sizeup.cad import laterpage
        auto = getattr(self.cad, "auto", None)
        if auto is None or auto.mode() != "60control":
            return None
        page = self.later_page(at, location, data)
        theirs = bool(data.get("other_town")) or str((data.get("f") or {}).get("type_note") or "").startswith("mutual aid")
        got = laterpage.page_call(page, [c for c in self.open_calls() if c.id != exclude], theirs)
        if got is None or (data.get("f") or {}).get("type") == "AIRPORT" \
                and self.store.incident(got.id)["type"] != "AIRPORT":     # an aircraft is not the building's call
            return None
        if self._vetoed(self.store.incident(got.id), location, data):     # another town, mutual aid, another place
            return None
        return got.id

    def later_page(self, at: float, location: str, data: dict):
        from sizeup.cad.laterpage import Page
        f = data.get("f") or {}
        return Page(location, at, " ".join(str(x) for x in data.get("words") or ()), frozenset(data.get("units") or ()),
                    tuple(data.get("towns") or ()), pagematch.families(f.get("type") or "", f.get("subtype") or ""))

    def says(self, iid: int, page) -> str:
        """laterpage.says for this call."""
        from sizeup.cad import laterpage
        self._towns()
        return laterpage.says(page, self._open_call(self.store.incident(iid)))

    def other_number(self, iid: int, page) -> bool:
        """The page's house number is none of this call's."""
        from sizeup.cad import laterpage
        return laterpage.other_number(page, self._open_call(self.store.incident(iid)))

    def record_join(self, card: int, into: int, page, rigs: list[int]) -> None:
        with self.store.tx() as db:
            db.execute("INSERT OR REPLACE INTO page_joins (card_id, into_id, at, page, rigs, known) VALUES "
                       "(?, ?, ?, ?, ?, (SELECT MAX(id) FROM incidents))",
                       (card, into, page.at, json.dumps({"said": page.said, "text": page.text, "towns": page.towns,
                                                         "units": sorted(page.units), "family": sorted(page.family)}),
                        json.dumps(rigs)))

    def own_events(self, iid: int) -> list[dict]:
        """The joined pages that county event iid turns out to be the own event of: their page_joins rows."""
        from sizeup.cad import laterpage
        rows = self.store.q("SELECT * FROM page_joins WHERE split_into IS NULL AND known < ? AND into_id != ?", (iid, iid))
        if not rows:
            return []
        self._towns()
        event = self.store.incident(iid)
        if event["status"] not in OPEN or not self._has_feed(iid) or self.store.notice(iid):
            return []
        event, out = self._open_call(event), []
        for r in rows:
            d = json.loads(r["page"])
            page = laterpage.Page(d["said"], r["at"], d["text"], frozenset(d["units"]), tuple(d.get("towns") or ()),
                                  frozenset(d.get("family") or ()))
            joined = self.store.incident(r["into_id"])
            if self._said_worse(r["card_id"], r["into_id"]):
                continue                          # what it said stays with the call it was said on: nothing is undone
            if laterpage.own_event(page, self._open_call(joined), event) and self.store.one(
                    "SELECT 1 AS x FROM page_merges WHERE card_id = ? AND into_id = ? AND merged_at IS NOT NULL AND "
                    "undone_at IS NULL", (r["card_id"], r["into_id"])):
                out.append(r)
        return out

    def _said_worse(self, card: int, into: int) -> bool:
        """The page on `into` (its monitor incident) announced something worse or somebody trapped there."""
        ref = str(self.store.incident(card)["source_ref"] or "").split(":")           # "monitor:<incident>"
        return len(ref) > 1 and self.store.one("SELECT 1 AS x FROM incident_worse WHERE incident_id = ? AND step = ? "
                                               "AND undone_at IS NULL", (into, f"{worse_mod.PAGE_SAID}:{ref[1]}")) is not None

    def split_join(self, card: int, into: int, to: int, move=None) -> None:
        """The page's reports and what they did taken off `into` and put on `to`, its own county event: the card stays
        dismissed, merged into that one. move(db): the caller's rigs, in the same transaction: all of it or nothing."""
        with self._lock:
            m = self.store.one("SELECT * FROM page_merges WHERE card_id = ? AND into_id = ?", (card, into))
            c, t, new = self.store.incident(card), self.store.incident(into), self.store.incident(to)
            undo, now = json.loads(m["undo"] or "{}"), self.clock()
            had = self._scope_row(to)
            with self.store.tx() as db:
                for ref in undo.get("refs") or [m["ref"]]:
                    db.execute("UPDATE source_reports SET incident_id = ? WHERE source = ? AND ref = ? AND incident_id = ?",
                               (to, PAGING, ref, into))
                db.execute("DELETE FROM page_merges WHERE card_id = ? AND into_id = ?", (card, into))
                db.execute("INSERT OR REPLACE INTO page_merges (card_id, into_id, ref, why, offered_at, merged_at, "
                           "merged_by, undo) VALUES (?, ?, ?, '', ?, ?, ?, ?)",
                           (card, to, m["ref"], now, now, UPGRADE_BY,
                            json.dumps(dict(undo, cross_before=new["cross_street"] or "", cross_after=new["cross_street"] or "",
                                            scope_before=had, scope_after=had, links=[]), default=str)))
                db.execute("UPDATE incident_merges SET into_id = ? WHERE incident_id = ?", (to, card))
                db.execute("UPDATE page_joins SET split_into = ? WHERE card_id = ?", (to, card))
                if move is not None:
                    move(db)
                self.store._event(db, into, "feed", f"Page card {_ref(c)} moved to {_ref(new)}: the county has its own "
                                  "event for it", "Paging", at=now)
                self.store._event(db, to, "feed", f"Page card {_ref(c)} (first put on {_ref(t)}) is this call's", "Paging",
                                  at=now)
            self._put_back(t, undo)
            rep = self._report(PAGING, m["ref"])
            rec = json.loads(rep["data"] or "{}") if rep else {}
            self._full_hook("unmerged", card, into, rec.get("pages") or [])
            for step in (lambda: worse_mod.unmerge(self.cad, into, card),
                         lambda: self._page_urgency_undone(into, c, m["ref"])):
                try:
                    step()
                except FencedWrite:
                    raise
                except Exception as e:  # noqa: BLE001 - the move stands whatever this does
                    self.log(f"incident sources: page split: {type(e).__name__}")
            if rep:
                self._page_attached(new, dict(rec, at=rep["first_seen"]))
            self._moved(card, to)
            self.log(f"incident sources: page event {card} moved from event {into} to its own county event {to}")

    def upgrade_applied(self, card: int, into: int) -> None:
        """What the page changed on the call after the join (its scope, cross street), kept for the Undo."""
        r = self.store.one("SELECT undo FROM page_merges WHERE card_id = ? AND into_id = ?", (card, into))
        if r is None:
            return
        t = self.store.incident(into)
        undo = dict(json.loads(r["undo"] or "{}"), cross_after=t["cross_street"] or "", scope_after=self._scope_row(into))
        with self.store.tx() as db:
            db.execute("UPDATE page_merges SET undo = ? WHERE card_id = ? AND into_id = ?",
                       (json.dumps(undo, default=str), card, into))

    def page(self, ref: str, at: float, location: str, units, data: dict) -> tuple[str, list[dict] | int]:
        """A page for us that made no incident yet: ("upgrade" | "news", id) of the call a page on the last alarm is
        about (upgrade.which_call: the caller makes the card and puts it on that call, join_upgrade()), ("attached",
        id) to the incident a feed has for it, else
        ("create", the incidents it may be the same as, nearest first): the caller makes it now, then
        created_by_page()."""
        units = list(units or [])
        rec = dict(data, location=location, units=units, at=at)
        with self._lock:
            rep = self._report(PAGING, ref)
            if rep and rep["incident_id"]:
                return "attached", rep["incident_id"]
            known = self.page_incident(data.get("pages") or ())
            if known is not None:                            # this very page is on an incident already (its monitor
                return "attached", known                     # incident gone: a restart, a failover, an hour later)
            typ = page_kind(data)[0]
            location = rec["location"] = self._reading(at, location, units, typ, data)
            self._rate(ref, at, location, rec)                # (#1707: before any join puts its rigs on a call)
            said, choice = self.upgrade_choice(at, location, rec)
            if said and choice.join is not None:
                self._put(PAGING, ref, PAGING_RANK, PAGING_LABEL, at, rec)
                return said, choice.join
            if said == "upgrade" and choice.ask is not None:       # its own card, with the question
                rec.update(full=True, merge_offer={"into": choice.ask, "why": [f"upgrade: {choice.why}"]})
                self._put(PAGING, ref, PAGING_RANK, PAGING_LABEL, at, rec)
                return "create", []
            inc, similar = self.match_all(PAGING, at, location, units, typ, towns=data.get("towns") or (), data=rec)
            open_hit = inc is not None
            if inc is not None and self._has_feed(inc["id"]) and not self._page_same_call(inc, at, typ):
                inc, similar = None, [inc]                   # another call there: the page's own incident, noted
            if inc is not None and self._has_feed(inc["id"]) and self._vetoed(inc, location, rec):
                inc, similar = None, [inc]                   # another business, another town, mutual aid: noted
            if not (inc is not None and self._has_feed(inc["id"])):
                al = self.alert_incident(PAGING, at, str((data.get("f") or {}).get("type") or ""), location,  # the alert
                                         str((data.get("f") or {}).get("subtype") or ""), heard_aircraft(data))   # (#369)
                if al is not None:
                    self._put(PAGING, ref, PAGING_RANK, PAGING_LABEL, at, rec, incident_id=al["id"])
                    self._page_attached(al, rec)
                    return "attached", al["id"]
            if inc is not None and self._has_feed(inc["id"]):
                self._put(PAGING, ref, PAGING_RANK, PAGING_LABEL, at, rec, incident_id=inc["id"])
                self._page_attached(inc, rec)
                return "attached", inc["id"]
            ev = self.page_feed(at, location, rec)           # the strict rules found none: scored (pagematch)
            if ev is not None and ev.decision == "strong":
                self._put(PAGING, ref, PAGING_RANK, PAGING_LABEL, at, rec, incident_id=ev.inc["id"])
                self._page_attached(ev.inc, rec)
                self._matched_by(ev, rec)
                return "attached", ev.inc["id"]
            if (later := self.later_choice(at, location, rec)) is not None:     # its place is a county call's (#1665)
                self._put(PAGING, ref, PAGING_RANK, PAGING_LABEL, at, rec)
                return "later", later
            if ev is not None:                               # weak: the card offers the merge, nothing else changes
                rec["merge_offer"] = {"into": ev.inc["id"], "why": ev.why}    # (created_by_page: page_merges only)
            elif not open_hit and inc is None and (fin := self.page_finished(at, location, units, typ, data)) is not None:
                self._put(PAGING, ref, PAGING_RANK, PAGING_LABEL, at, rec, incident_id=fin["id"])
                self._page_attached(fin, rec)                # the call it paged, finished before it was processed
                return "attached", fin["id"]
            nest, could = self._nest_safe(at, location, rec)   # not proven, a tie and nothing against: in its card
            if nest is None and could:
                rec["full"] = True                           # decided: a full card, for good (created_by_page)
            if nest is not None:                             # (the score's evidence stays when it named the same call)
                why = ev.why if ev is not None and ev.inc["id"] == nest[0]["id"] and nest[1][0] != SAME_PLACE \
                    else nest[1]
                rec["merge_offer"] = {"into": nest[0]["id"], "why": why, "nest": True}
            self._put(PAGING, ref, PAGING_RANK, PAGING_LABEL, at, rec)
            return "create", ([inc] if inc is not None else similar)

    def aircraft_named(self, inc: dict) -> list[str]:
        """The aircraft an incident names: its own (acft_type: the alert level's, a page's) and each report's on it."""
        names = [str(inc.get("acft_type") or "")] + [
            heard_aircraft(json.loads(r["data"] or "{}"))
            for r in self.store.q("SELECT data FROM source_reports WHERE incident_id = ?", (inc["id"],))]
        return [n for n in names if n]

    def other_aircraft(self, inc: dict, said: str) -> bool:
        """An Airport incident for another aircraft than the one a report or a declaration names (#380): both name one
        (a type or a tail) and every one the incident names differs (sizeup/airport_watch.py other_aircraft). Either
        unknown: not known to differ (the same call may still join)."""
        from sizeup.airport_watch import other_aircraft
        from sizeup.cad import airport
        if not said or inc.get("type") != airport.TYPE:
            return False
        names = self.aircraft_named(inc)
        return bool(names) and all(other_aircraft(n, said) for n in names)

    def alert_incident(self, source: str, at: float, typ: str, location: str, sub: str = "",
                       aircraft: str = "") -> dict | None:
        """The open Airport incident an alert level declared on the fire radio made (#369, source ALERT_SOURCE), that this
        source has no report on yet: a county event (also the same call, _same_call) or a page of the Airport type
        attaches to it instead of making another. When: made within MATCH_WINDOW_S before this report or SAME_CALL_S
        after it (60 Control often opens its event before or while the car talks, and speech-to-text lags); a report
        that is an alert already (ALERT-*) within ALERT_WINDOW_S either way. Never a report dispatched after 60 Control
        canceled that alert (another call); one dispatched before the cancel, seen late, is still the same call. Never
        one for another aircraft than the report names (aircraft: a type or a tail; #380, other_aircraft)."""
        from sizeup.cad import airport
        if typ != airport.TYPE:                          # an Airport / alert / aircraft type: never an EMS call at the terminal
            return None
        after = ALERT_WINDOW_S if _is_alert(sub) else SAME_CALL_S
        rows = self.store.q(
            f"SELECT * FROM incidents i WHERE i.source = ? AND i.type = ? AND i.status IN ({','.join('?' * len(OPEN))}) "
            "AND i.created_at BETWEEN ? AND ? AND NOT EXISTS (SELECT 1 FROM source_reports r WHERE r.incident_id = i.id "
            "AND r.source = ?) AND NOT EXISTS (SELECT 1 FROM airport_alerts a WHERE a.incident_id = i.id AND "
            "a.status = 'ended' AND a.note LIKE '60 Control:%' AND a.outcome_at < ?) ORDER BY i.created_at DESC",
            (ALERT_SOURCE, airport.TYPE, *OPEN, at - MATCH_WINDOW_S, at + after, source, at))
        return next((r for r in rows if not self.other_aircraft(r, aircraft)), None)

    def _page_same_call(self, inc: dict, at: float, typ: str) -> bool:
        """A page joins a feed's incident only for the same call: the feed's dispatch within SAME_CALL_S of the page (the
        same type is not enough: a second alarm there later is another call); one match_all found by "misheard" (a
        misheard street, FUZZY_UNITS apparatus shared) up to PAGE_LAG_S after that dispatch (60 Control pages a while
        after the county dispatched); never one the feed has in service."""
        best = self._best_feed(inc["id"])
        runs = self.store.q("SELECT * FROM source_reports WHERE incident_id = ? AND source = ? AND merged_into = ''",
                            (inc["id"], best["source"])) if best else []   # every live run (one call, two towns)
        after = PAGE_LAG_S if inc.get("_misheard") else SAME_CALL_S
        for r in runs or [None]:
            d = json.loads(r["data"] or "{}") if r else {}
            ended = (d.get("times") or {}).get("in_service")
            if d.get("closed") or (ended is not None and ended < at):
                continue
            disp = self._disp(d) or (r["first_seen"] if r else None)
            if disp is not None and -SAME_CALL_S <= at - disp <= after:
                return True
        return False

    def page_incident(self, page_ids) -> int | None:
        """The incident this very page (its transmission id) is already on: the paging report that names it, else the
        page's radio link. One only: none, or more than one (a person's doubt): None, the page makes a card."""
        ids: set[int] = set()
        for pid in dict.fromkeys(str(p) for p in page_ids or () if p):
            ids |= {r["incident_id"] for r in self.store.q(
                "SELECT r.incident_id FROM source_reports r, json_each(r.data, '$.pages') j WHERE r.source = ? AND "
                "r.incident_id IS NOT NULL AND j.value = ? AND NOT EXISTS (SELECT 1 FROM radio_link_exclusions x WHERE "
                "x.traffic_id = j.value AND x.incident_id = r.incident_id)", (PAGING, pid))}
        if not ids:
            for pid in dict.fromkeys(str(p) for p in page_ids or () if p):
                ids |= {r["incident_id"] for r in self.store.q(
                    "SELECT incident_id FROM radio_links WHERE traffic_id = ? AND why = 'page'", (pid,))}
        ids = {i for i in ids if self.store.incident(i)["status"] != "dismissed"}   # (a dismissal says the card was wrong,
        return next(iter(ids)) if len(ids) == 1 else None                       # not that the page is done)

    def page_finished(self, at: float, location: str, units, typ: str, data: dict,
                      exclude: int | None = None) -> dict | None:
        """The feed's incident already closed (or dismissed) a page is the call of: it aired (at: its AIR time, never
        when it was processed) within SAME_CALL_S of that run's dispatch and before that run ended (an outage's
        backfill, a re-transcription, a restart), at that run's own place exactly, the same call by every rule an open
        one needs (match_all, the veto). Never when any open incident is at that place in the window (a second alarm
        there), the page is a misheard street or a street only, or the incident has a page already. None: the page
        stays a new card, as ever."""
        if place_key(location) is None:
            return None
        rec = dict(data, location=location, units=list(units or []), at=at)
        rows = self.store.q(f"SELECT * FROM incidents WHERE created_at BETWEEN ? AND ? AND status IN "
                            f"({','.join('?' * len(OPEN))})", (at - MATCH_WINDOW_S, at + MATCH_WINDOW_S, *OPEN))
        rows = self._calls_only(rows, typ)
        if any(place_key(x) is not None and (same_place(location, x) or same_place_halved(location, x, True, False))
               for r in rows if r["id"] != exclude and r["id"] not in self._done_cards()
               for x in (match_address(r), r["place_address"], r["geo_label"])):
            return None                                      # another call at this place, still open: the card
        inc, _ = self.match_all(PAGING, at, location, units, typ, towns=data.get("towns") or (), finished=True, data=data)
        if inc is None or inc.get("_misheard") or not self._has_feed(inc["id"]):
            return None
        places = [*(match_address(inc), inc["place_address"], inc["geo_label"]), *self._feed_locations(inc["id"])]
        if not any(place_key(x) is not None and same_place(location, x) for x in places):
            return None                                      # (a street only, a half number: a person's call)
        if not self._finished_same_call(inc, at) or self._vetoed(inc, location, rec):
            return None
        return inc

    def _finished_same_call(self, inc: dict, at: float) -> bool:
        """A finished incident's run the page aired within SAME_CALL_S of (_page_same_call's window) and before it ended:
        the event's own in-service time, never a guess (no time: no). Never one a person ended earlier (closed before
        the page aired) or dismissed before the feed ended it (a duplicate, not ours: nobody would see the page)."""
        best = self._best_feed(inc["id"])
        if best is None:
            return False
        for r in self.store.q("SELECT * FROM source_reports WHERE incident_id = ? AND source = ? AND merged_into = ''",
                              (inc["id"], best["source"])):
            d = json.loads(r["data"] or "{}")
            disp = self._disp(d) or r["first_seen"]
            ended = (d.get("times") or {}).get("in_service")
            shut = inc["closed_at"]
            if ended is None or disp is None or shut is None:
                continue
            if inc["status"] == "dismissed" and shut < ended:
                continue                                     # dismissed by a person while the call ran
            if -SAME_CALL_S <= at - disp <= SAME_CALL_S and at < min(ended, shut):
                return True
        return False

    def page_agrees(self, at: float, location: str, units, typ: str, data: dict) -> str:
        """Read only: does a page's reading agree with a county call in its time window? The call's own place exactly,
        the same call by the rules a join needs (open: _page_same_call; finished: _finished_same_call; the veto), or
        the score's "strong" (page_feed). Whether that call has a page already doesn't matter here. Never a county call
        of another kind than the reading says (both known): a misheard number with an ambulance on it proves nothing.
        "open" (the call is), "finished", or "" (none agrees)."""
        if place_key(location) is None:
            return ""
        found = ""
        self._towns()
        rec = dict(data, location=location, units=list(units or []), at=at)
        rows = self.store.q(f"SELECT * FROM incidents WHERE created_at BETWEEN ? AND ? AND status IN "
                            f"({','.join('?' * len(OPEN + FINISHED))})",
                            (at - MATCH_WINDOW_S, at + MATCH_WINDOW_S, *OPEN, *FINISHED))
        done = self._done_cards()
        for inc in rows:
            if not self._has_feed(inc["id"]):
                continue
            if inc["id"] in done:
                inc = dict(inc, status="closed", closed_at=done[inc["id"]])
            places = [match_address(inc), inc["place_address"], inc["geo_label"], *self._feed_locations(inc["id"])]
            if not any(place_key(x) is not None and same_place(location, x) for x in places):
                continue
            same = self._page_same_call(inc, at, typ) if inc["status"] in OPEN else self._finished_same_call(inc, at)
            if same and self._kind_fits(inc, typ) and not self._vetoed(inc, location, rec):
                if inc["status"] in OPEN:
                    return "open"
                found = "finished"
        ev = self.page_feed(at, location, rec)
        return "open" if ev is not None and ev.decision == "strong" and self._kind_fits(ev.inc, typ) else found

    @staticmethod
    def _kind_fits(inc: dict, typ: str) -> bool:
        ours, theirs = pagematch.families(typ), pagematch.families(inc["type"], inc["subtype"])
        return not ours or not theirs or bool(ours & theirs)

    def created_by_page(self, ref: str, iid: int, similar: dict | list | None = None) -> None:
        """The page made its own incident: on its report, and noted "possibly the same" as each near one (page())."""
        with self.store.tx() as db:
            db.execute("UPDATE source_reports SET incident_id = ? WHERE source = ? AND ref = ?", (iid, PAGING, ref))
            db.execute("UPDATE page_ratings SET card_id = ? WHERE ref = ?", (iid, ref))
        for other in ([similar] if isinstance(similar, dict) else similar or []):
            self._possibly(iid, other)
        rep = self._report(PAGING, ref)
        data = json.loads(rep["data"] or "{}") if rep else {}
        with self._lock:
            if data.get("full"):
                self._pop(iid, pagenest.NEVER)
            if rep is not None:
                self._second_page(iid, rep, data)
        offer = data.get("merge_offer")
        if isinstance(offer, dict) and isinstance(offer.get("into"), int):   # the score's "weak": a merge offered
            try:
                self._offer(iid, self.store.incident(offer["into"]), ref, list(offer.get("why") or []),
                            nested=offer.get("nest") is True)
            except CadError:
                pass

    def rematch_page(self, ref: str, iid: int, at: float, location: str, units, data: dict) -> tuple[str, int | None]:
        """A repeat of a page that made its own incident (iid) with less than it says now (#365: the tones half, a
        first reading with no location or units): matched again. When it now joins an incident a feed has (the same
        call), or the airport alert level's (alert_incident, as page() does: #369), and its own is still queued, made by it and untouched by anyone, its report moves there and its own is
        dismissed: one card ("attached", that id). Otherwise each one it may be the same as is noted, once
        ("possibly", n noted)."""
        from sizeup.cad import upgrade
        units = list(units or [])
        rec = dict(data, location=location, units=units, at=at)
        with self._lock:
            rep = self._report(PAGING, ref)
            own = self.store.incident(iid)
            if rep is None or rep["incident_id"] != iid or own["status"] != "queued" or self._has_feed(iid):
                return "own", None
            typ = page_kind(data)[0]
            location = rec["location"] = self._reading(at, location, units, typ, data, exclude=iid)
            self._rate(ref, at, location, rec, card=iid)
            said, choice = self.upgrade_choice(at, location, rec, exclude=iid)
            full = self.store.one("SELECT why FROM page_full WHERE card_id = ?", (iid,))
            # a card an earlier, plain page made (the monitor took both for one call) is that call: it moves only onto
            # the county's at the address said
            first = (data.get("words") or [""])[0]
            sure = upgrade.read_upgrade(first) == upgrade.UPGRADE or (
                choice is not None and choice.why == "the address" and self._has_feed(choice.join))
            if (said and choice.join is not None and sure and choice.join not in self._separated(iid)
                    and (full is None or full["why"] != pagenest.SEPARATED)
                    and not self._touched_page(iid, data.get("ref") or "")):
                self._put(PAGING, ref, PAGING_RANK, PAGING_LABEL, at, rec)
                return said, choice.join
            inc, similar = self.match_all(PAGING, at, location, units, typ, exclude=iid, towns=data.get("towns") or (), data=rec)
            open_hit = inc is not None
            if inc is not None and self._has_feed(inc["id"]) and not self._page_same_call(inc, at, typ):
                inc, similar = None, [inc]
            if inc is not None and self._has_feed(inc["id"]) and self._vetoed(inc, location, rec):
                inc, similar = None, [inc]
            if not (inc is not None and self._has_feed(inc["id"])):
                al = self.alert_incident(PAGING, at, str((data.get("f") or {}).get("type") or ""), location,   # (#369)
                                         str((data.get("f") or {}).get("subtype") or ""), heard_aircraft(data))
                if al is not None and al["id"] != iid:
                    inc = al
            ev = None
            join = inc if inc is not None and (self._has_feed(inc["id"]) or inc["source"] == ALERT_SOURCE) else None
            if join is None:
                ev = self.page_feed(at, location, rec, exclude=iid)     # scored (pagematch), as page() does
                if ev is not None and ev.decision == "strong":
                    join = ev.inc
            if join is None and (full is None or full["why"] != pagenest.SEPARATED) \
                    and not self._touched_page(iid, data.get("ref") or ""):
                later = self.later_choice(at, location, rec, exclude=iid)
                if later is not None and later not in self._separated(iid):
                    self._put(PAGING, ref, PAGING_RANK, PAGING_LABEL, at, rec)
                    return "later", later
                elif ev is None and not open_hit and inc is None:
                    join = self.page_finished(at, location, units, typ, rec, exclude=iid)
            apart = self._separated(iid)                     # a person's Separate: never joined into that call
            if join is not None and join["id"] in apart:
                join = None
            if ev is not None and ev.inc["id"] in apart:
                ev = None
            if join is not None and not self._touched_page(iid, data.get("ref") or ""):
                with self._joining(iid, join["id"]):
                    self._put(PAGING, ref, PAGING_RANK, PAGING_LABEL, at, rec)
                    with self.store.tx() as db:
                        db.execute("UPDATE source_reports SET incident_id = ? WHERE source = ? AND ref = ?", (join["id"], PAGING, ref))
                        self.store._event(db, iid, "feed", f"Page attached to {_ref(join)}", at=self.clock())
                    self._page_attached(join, rec)
                    if ev is not None and ev.decision == "strong":
                        self._matched_by(ev, rec, card=iid)
                    self._moved(iid, join["id"])
                    self.store.dismiss(iid, operator=PAGING_LABEL, reason=f"attached to {_ref(join)}", into=join["id"])
                    self.log(f"incident sources: page event {iid} attached to event {join['id']}, dismissed")
                    return "attached", join["id"]
            if ev is not None:                               # weak, or strong on a card a person touched: the button
                self._offer(iid, ev.inc, ref, ev.why)        # only (page_merges); the notes below are main's
            self._recheck_safe(iid, rec, location)           # nested: the new words may take it out (never put in)
            n = 0
            for other in ([inc] if inc is not None else similar):
                if not self._noted(iid, other):
                    self._possibly(iid, other)
                    n += 1
            return "possibly", n

    def _sweepable(self, iid: int) -> list[dict]:
        """A feed is closing the event on this incident (still open here): the page cards left queued for that call
        (#365: they never joined). Only a page's own card, untouched by anyone (_touched_page), with no "possibly the
        same" note on another open incident, whose page matched again now (match_all, its own card left out) takes
        THIS incident as the one to attach to, for the same call (_page_same_call). Also when the feed made or changed
        the event: a card noted "possibly the same" as it then is taken only now that this match meets the join bar
        (match_all's best: never a note's evidence)."""
        inc = self.store.incident(iid)
        out = []
        with self._lock:
            for p in self.store.q("SELECT * FROM incidents WHERE status = 'queued' AND source = ? AND id != ? AND "
                                  "created_at BETWEEN ? AND ?", (PAGE_SOURCE, iid, inc["created_at"] - MATCH_WINDOW_S,
                                                                 inc["created_at"] + MATCH_WINDOW_S)):
                rep = self.store.one("SELECT * FROM source_reports WHERE source = ? AND incident_id = ?", (PAGING, p["id"]))
                if rep is None or self._has_feed(p["id"]) or self._touched_page(p["id"], p["source_ref"]):
                    continue
                if iid in self._separated(p["id"]):
                    continue                                 # a person said it is another call than this one
                others = self.store.q(f"SELECT * FROM incidents WHERE id NOT IN (?, ?) AND status IN "
                                      f"({','.join('?' * len(OPEN))})", (iid, p["id"], *OPEN))
                others = self._calls_only(others)
                if any(self._noted(p["id"], o) for o in others):
                    continue                                 # possibly another open call: a person decides
                d = json.loads(rep["data"] or "{}")
                raw_typ = str((d.get("f") or {}).get("type") or p["type"] or "")
                typ = page_kind(d)[0] if d.get("f") else raw_typ
                where = self._reading(rep["first_seen"], d.get("location") or match_address(p), d.get("units") or [], typ, d,
                                      exclude=p["id"])
                best, _ = self.match_all(PAGING, rep["first_seen"], where, d.get("units") or [], typ,
                                         exclude=p["id"], towns=d.get("towns") or (), data=d)
                if best is not None and best["id"] == iid and self._page_same_call(best, rep["first_seen"], typ) \
                        and not self._evidence(best, json.loads(self._best_feed(iid)["data"] or "{}"), where,
                                               d, cross=False).emergency:
                    out.append(p)
                elif inc["source"] == ALERT_SOURCE:          # the airport alert level's incident (#369): as page() joins it
                    al = self.alert_incident(PAGING, rep["first_seen"], raw_typ, d.get("location") or match_address(p),
                                             str((d.get("f") or {}).get("subtype") or p["subtype"] or ""),
                                             heard_aircraft(d) or str(p.get("acft_type") or ""))
                    if al is not None and al["id"] == iid:
                        out.append(p)
                elif (best is None or not self._has_feed(best["id"])) and inc["source"] != ALERT_SOURCE:
                    rec = dict(d, at=rep["first_seen"])      # scored (pagematch), as page() does
                    ev = self.page_feed(rep["first_seen"], where, rec, exclude=p["id"])
                    if ev is not None and ev.inc["id"] == iid:
                        if ev.decision == "strong":
                            out.append(dict(p, _scored=ev))
                        else:
                            self._offer(p["id"], ev.inc, rep["ref"], ev.why)
        return out

    def _sweep_pages(self, iid: int, cards: list[dict], closed: bool = True) -> int:
        """The feed closed the event on this incident (closed), or made it or changed its units or location (not
        closed): each card _sweepable() found (before the close) moves onto it and is dismissed, when still queued and
        untouched. How many."""
        inc = self.store.incident(iid)
        n = 0
        with self._lock:
            for p in cards:
                scored = p.get("_scored")                    # pagematch's "strong": the evidence goes on the timeline
                p = self.store.incident(p["id"])
                rep = self.store.one("SELECT * FROM source_reports WHERE source = ? AND incident_id = ?", (PAGING, p["id"]))
                if p["status"] != "queued" or rep is None or self._touched_page(p["id"], p["source_ref"]):
                    continue
                rec = dict(json.loads(rep["data"] or "{}"), at=rep["first_seen"])
                self._rate(rep["ref"], rep["first_seen"], rec.get("location") or "", rec, card=p["id"])
                with self.store.tx() as db:
                    db.execute("UPDATE source_reports SET incident_id = ? WHERE source = ? AND incident_id = ?",
                               (iid, PAGING, p["id"]))
                    self.store._event(db, p["id"], "feed", f"Page attached to {_ref(inc)}" + (" (closed there)" if closed else ""),
                                      at=self.clock())
                    why = (" (closed here)" if closed else
                           " (possibly the same before, the feed's update matches it now)" if self._noted(p["id"], inc)
                           else " (the feed's event matches it)")
                    self.store._event(db, iid, "feed", f"Page card {_ref(p)} merged into this: the same call{why}",
                                      at=self.clock())
                self._page_attached(inc, rec)
                if scored is not None:
                    self._matched_by(scored, rec, card=p["id"])
                self._moved(p["id"], iid)
                if self.on_page_swept is not None:
                    try:
                        self.on_page_swept(p, iid, rec)
                    except Exception as e:  # noqa: BLE001 - the move stands whatever a listener does
                        self.log(f"incident sources: page swept: {type(e).__name__}")
                self.store.dismiss(p["id"], operator=PAGING_LABEL, into=iid,
                                   reason=f"the same call as {_ref(inc)}" + (", closed" if closed else ""))
                self.log(f"incident sources: page event {p['id']} attached to {'closed ' if closed else ''}event {iid}, dismissed")
                n += 1
        return n

    def _moved(self, card: int, iid: int) -> None:
        if self.on_page_moved is not None:
            try:
                self.on_page_moved(card, iid)
            except Exception as e:  # noqa: BLE001 - the move stands whatever a listener does
                self.log(f"incident sources: page moved: {type(e).__name__}")

    def _noted(self, iid: int, other: dict) -> bool:
        return self.store.one("SELECT 1 AS x FROM events WHERE incident_id = ? AND kind = 'feed' AND text LIKE ? LIMIT 1",
                              (iid, f"Possibly the same as {_ref(other)}:%")) is not None

    def _touched_page(self, iid: int, source_ref: str) -> bool:
        """A page's own queued incident someone (or something but its page) has worked on: never dismissed for a match."""
        inc = self.store.incident(iid)
        return bool(inc["source_ref"] != source_ref or self.manual(iid)
                    or self.store.one("SELECT 1 AS x FROM assignments WHERE incident_id = ? LIMIT 1", (iid,))
                    or self.store.one("SELECT 1 AS x FROM events WHERE incident_id = ? AND kind IN ('note', 'dispatch', "
                                      "'remarks', 'attach', 'status', 'edit', 'alarm', 'upgrade', 'reopened') LIMIT 1", (iid,))
                    or self.store.one("SELECT 1 AS x FROM alarms WHERE incident_id = ? LIMIT 1", (iid,))
                    or self.store.one("SELECT 1 AS x FROM radio_links WHERE incident_id = ? AND why != 'page' LIMIT 1", (iid,)))

    def _page_attached(self, inc: dict, rec: dict) -> None:
        self.cad.comms.link_pages(inc["id"], rec.get("pages") or [])
        first = self.store.one("SELECT label, MIN(first_seen) AS t FROM source_reports WHERE incident_id = ? AND source != ?",
                               (inc["id"], PAGING))
        rel = ""
        if first and first["t"] is not None:
            gap = rec["at"] - first["t"]
            rel = f" ({_dur(gap)} {'after' if gap >= 0 else 'before'} {first['label']})"
        with self.store.tx() as db:
            self.store._event(db, inc["id"], "feed", f"Page {_hm(rec['at'])} attached{rel}: "
                              + "; ".join(x for x in (rec.get("type_heard", ""), rec.get("location", "")) if x), at=self.clock())
        for r in self.store.q("SELECT card_id FROM page_merges WHERE into_id = ? AND nested = 1 AND why NOT LIKE ?",
                              (inc["id"], SAME_PLACE + "%")):
            self._pop(r["card_id"], pagenest.MAYBE_OTHER)    # the call has its page: any other nested in it is full

    # -- a page scored against the feed's incident (sizeup/cad/pagematch.py) -------------------------------------------

    def page_feed(self, at: float, location: str, data: dict, exclude: int | None = None) -> pagematch.Evidence | None:
        """The feed's incident a page is, scored (pagematch: "strong" joins, "weak" offers a merge), after the strict
        rules found none: on the place, else on what the page asks departments for. None: no open feed incident in the
        window, or nothing ties the page to one."""
        self._towns()
        rows = self.store.q(f"SELECT * FROM incidents WHERE status IN ({','.join('?' * len(OPEN))}) AND created_at "
                            "BETWEEN ? AND ?", (*OPEN, at - MATCH_WINDOW_S, at + MATCH_WINDOW_S))
        done = self._done_cards()
        rows = [r for r in rows if r["id"] not in done]
        cands = []
        for inc in rows:
            if inc["id"] == exclude:
                continue
            r = self._best_feed(inc["id"])
            if r is None:
                continue
            d = json.loads(r["data"] or "{}")
            ended = (d.get("times") or {}).get("in_service")
            if d.get("closed") or (ended is not None and ended < at):
                continue                                     # over: another call
            disp = self._disp(d) or r["first_seen"]
            if -pagematch.STRONG_S <= at - disp <= pagematch.WINDOW_S:
                cands.append((inc, r, d, at - disp))
        evs = []
        for inc, r, d, lag in [c for c in cands if c[3] >= -pagematch.AFTER_S]:
            e = self._evidence(inc, d, location, data)
            e.lag_s, e.fresh = lag, self._feed_fresh(r["source"])
            evs.append(e)
        ev = pagematch.decide(evs) if evs else None
        if ev is None or ev.decision != "strong":
            asked = self._by_requests(at, location, data, [c for c in cands if c[3] <= pagematch.STRONG_S], exclude)
            if asked is not None and (ev is None or asked.decision == "strong"):
                return asked
        return ev

    def _by_requests(self, at: float, location: str, data: dict, near: list,
                     exclude: int | None = None) -> pagematch.Evidence | None:
        """The page's requests against the one open county call dispatched about when it was heard (pagematch
        "asked"; two such calls: a person picks)."""
        if len(near) != 1:
            return None
        inc, r, d, lag = near[0]
        e = self._asked(inc, d, location, data, lag=lag, exclude=exclude)
        if e is None:
            return None
        e.lag_s, e.fresh = lag, self._feed_fresh(r["source"])
        return pagematch.by_requests(e)

    def _asked(self, inc: dict, d: dict, location: str, data: dict, placed: bool = True, lag: float | None = None,
               exclude: int | None = None) -> pagematch.Evidence | None:
        """What the page asks departments for that this county call lists (and what it doesn't). None: nothing asked
        is listed, or something says another call; placed: or the page states another place (lag, the page's time
        after the dispatch, given: unless only the street's name was misheard)."""
        lines = pagenest.transcript(data.get("lines"))
        if not lines:
            return None
        units, numbers = self.cad.outside.county()
        if not numbers:
            return None
        departments = pagerequests.Departments(numbers.values())
        asked, rest = pagerequests.read(" . ".join(lines), departments)
        if not asked:
            return None
        aliases, L = self.feed_unit_aliases(), self.cad.lists
        codes = [aliases.get(u, u) for u in self._units_of(inc["id"])]
        pairs, depts = pagerequests.listed(codes, numbers,
                                           lambda c: units.get(c) or (L.department_of(c) if c in L.units else ""))
        got, unlisted = pagerequests.compare(asked, pairs, depts)
        if not got:
            return None
        typ, sub, text = inc["type"], inc["subtype"], " . ".join(lines)
        e = self._evidence(inc, d, location, data, cross=False)
        kinds, theirs = pagematch.families(*page_kind(data)), pagematch.families(typ, sub)
        f = data.get("f") or {}
        far = None not in (f.get("lat"), f.get("lon"), inc["lat"], inc["lon"]) and \
            pagenest.metres((f["lat"], f["lon"]), (inc["lat"], inc["lon"])) > pagenest.FAR_M
        if (e.town == "differ" or e.other_place or e.elsewhere_near or far or (kinds and theirs and not kinds & theirs)
                or self._another_address(inc, d, location, lines) or pagenest.second_alarm(text)
                or pagenest.another_call(data.get("lines"), typ, sub)
                or pagenest.emergency(rest, typ, sub, self._is_unit, near_misses=False)):
            return None
        window = 0.0
        if placed and not self._same_place(inc, d, location, lines, departments):
            rigs = [x for x in got if not x.endswith("full response")]
            if lag is None or unlisted or len(rigs) < pagematch.REQUESTS_MIN or abs(lag) > pagematch.MISHEARD_S \
                    or not self._misheard_street(inc, d, location, asked, numbers, units, lag, exclude):
                return None
            window = pagematch.MISHEARD_S
        return pagematch.Evidence(inc=inc, taken=e.taken, asked=got, unlisted=unlisted, window=window)

    def _misheard_street(self, inc: dict, d: dict, location: str, asked, numbers: dict, units: dict,
                         lag: float, exclude: int | None) -> bool:
        """The page's address is the county call's in all but the street's name, and that name is no street: the same
        house number and suffix, the call's town with a street list (so that is known), no listed street of any town
        like it under that suffix, and no other open incident with that number and suffix or with all the units asked
        for. A name like a listed street's under another suffix may be that street: only with three departments' rigs
        (pagematch LIKE_*), heard right at the dispatch."""
        kp = place_key(location)
        if kp is None or kp[0] != "addr" or not kp[1] or not kp[3]:
            return False

        def fits(x: str) -> bool:
            k = place_key(x)
            return k is not None and k[0] == "addr" and k[1] == kp[1] and k[3] == kp[3]

        theirs = [k for k in map(place_key, self._call_addresses(inc, d)) if k is not None and k[0] == "addr"]
        town = _report_town(d).lower()
        town = TOWN_OF.get(tuple(re.findall(r"[a-z0-9]+", town)), town)
        if not theirs or any((k[1], k[3]) != (kp[1], kp[3]) for k in theirs) or not STREETS.get(town):
            return False
        calls = {n for k in theirs for n in pagematch.spellings(k[4])}
        like = {st[1] for rows in STREETS.values() for _, st, _ in rows
                if st[2] not in calls and self._like_street(kp[4], st[2])}
        if kp[3] in like:
            return False
        if like:
            rigs = [names for names, kind in asked if kind != pagerequests.FULL]
            if len(rigs) < pagematch.LIKE_REQUESTS_MIN or len(set(rigs)) < pagematch.LIKE_DEPARTMENTS_MIN \
                    or abs(lag) > pagematch.LIKE_S:
                return False
        aliases, L = self.feed_unit_aliases(), self.cad.lists
        for other in self.store.q(f"SELECT * FROM incidents WHERE status IN ({','.join('?' * len(OPEN))})", OPEN):
            if other["id"] in (inc["id"], exclude):
                continue
            if any(fits(x) for x in (match_address(other), other["geo_label"] or "") if x):
                return False
            listed = pagerequests.listed([aliases.get(u, u) for u in self._units_of(other["id"])], numbers,
                                         lambda c: units.get(c) or (L.department_of(c) if c in L.units else ""))
            if not pagerequests.compare(asked, *listed)[1]:
                return False
        return True

    def _same_place(self, inc: dict, d: dict, location: str, lines: list[str], departments) -> bool:
        """The page states no place, or one that agrees in part with this county call's: a street like it, neither its
        house number nor its suffix another (a house number alone is no agreement). Requests alone never outvote a place the page states, and a place may be any words (a business, a
        name): with no address read, every word must be a request's, a town's or the call's own kind's."""
        streets = self._call_streets(inc, d)
        kp = place_key(location)
        if kp is not None and kp[0] in ("addr", "x"):
            said = [kp[4]] if kp[0] == "addr" else [x[2] for x in kp[1]]
            suffixes = {kp[3]} if kp[0] == "addr" else {x[1] for x in kp[1]}
            keys = [k for k in map(place_key, self._call_addresses(inc, d)) if k is not None and k[0] == "addr"]
            theirs = [k[3] for k in keys]
            if self._number_fit_of(inc, d, location) == "other" or \
                    (any(suffixes) and theirs and all(theirs) and not suffixes & set(theirs)):
                return False
            return any(self._like_street(a, b) for a in said for b in streets)
        known = {w for st in streets for w in st}
        for line in lines:
            if re.search(r"\bat\b", _norm(line)):              # "at ..." no address was read from: a place all the same
                return False
            rest = pagerequests.read(line, departments)[1]
            left = pagenest.explained(_after_opening(rest), inc["type"], inc["subtype"], self._is_unit,
                                      set(streets), [inc["place"] or ""])[1]
            if any(w not in known and w not in SUFFIXES and w not in LANDING for w in left):
                return False
        return True

    def _another_address(self, inc: dict, d: dict, location: str, lines: list[str]) -> bool:
        """The page says an address on the map (a street of the lists, by its name and suffix) that isn't the county
        call's: another street, or that street with another number. No street list: any street counts."""
        mine = [k for k in map(place_key, self._call_addresses(inc, d)) if k is not None and k[0] == "addr"]
        if self.__dict__.get("_named_for") is not STREETS:   # every street of the lists, once per list
            self._named_for = STREETS
            self._named = {(st[1], name) for streets in STREETS.values() for _, st, _ in streets
                           for name in pagematch.spellings(st[2])}
        known = self._named
        road = highway(location)                             # a mile marker or exit: the call's, or another place
        if road is not None and not any((x := highway(a)) is not None and same_marker(road, x)
                                        for a in self._call_addresses(inc, d)):
            return True
        for said in [location, *(x for line in lines for x in addresses(line))]:
            k = place_key(said)
            if k is None or k[0] not in ("addr", "x"):
                continue
            number = k[1] if k[0] == "addr" else ""
            for suffix, name in ([(k[3], k[4])] if k[0] == "addr" else [(x[1], x[2]) for x in k[1]]):
                if known and not any((suffix, n) in known for n in pagematch.spellings(name)):
                    continue                                 # no such street: speech-to-text's
                same = [m for m in mine if self._like_street(name, m[4])]
                if not same or all(pagematch.number_fit(number, m[1]) in ("other", "near") for m in same):
                    return True
        return False

    def _feed_fresh(self, source: str) -> bool:
        """The feed's last report says "ok" and came within REPORT_STALE_S (the hub's clock): not backing off, failing
        or silent. A strong join needs it: with a stale feed the page's own event may simply not be listed yet."""
        r = self.store.one("SELECT state, COALESCE(received, at) AS got FROM source_health WHERE source = ?", (source,))
        return r is not None and r["state"] == "ok" and self.clock() - r["got"] <= REPORT_STALE_S

    def _vetoed(self, inc: dict, location: str, rec: dict) -> bool:
        """A strict rules' match a page's own words say is another call (never joined, noted). Always: a town the page
        says the call is in or goes to ("in Sample Village", "to the Town of Sample, ...", "412 Sample Rd, Sample")
        that isn't the event's (nor, when the event names none, one of our tones' towns), whatever else matches; but
        two of our own tones' towns are one for our exact (or doubled) house number (a second municipality of ours
        often shares the first's postal town: the county's town field and the spoken one differ for one building).
        Unless the house number is ours exactly or the county lists a unit the page names that isn't one of our own
        (ours are on both for any call of ours: no proof; another department's is, the county may keep the other
        town's type when it adds ours): a mutual-aid page ("mutual aid") with no town stated against an event that
        isn't; another of the department's places on that street named (the common places, #575); or the feed's own
        name, said without our number, when the places list has it on that street too or in a town the page names.
        Cheap: no cross streets."""
        r = self._best_feed(inc["id"])
        if r is None:
            return False
        return self._says_another(self._evidence(inc, json.loads(r["data"] or "{}"), location, rec, cross=False))

    @staticmethod
    def _says_another(e: pagematch.Evidence) -> bool:
        """_vetoed's rules on the evidence already weighed."""
        if e.emergency:
            return True                                      # units alone, and another emergency said
        # mutual aid: never over our own number, nor when the county lists a unit the page names (it may keep the
        # other town's type when it adds ours)
        if e.town == "differ" and not (e.town_ours and e._own_number()) and not (
                e.town_near and e.corroborated_units()
                and (e._own_number() if e.town_border else e.number in pagematch.FITS)):
            return True                                      # another town said: whatever else matches (two of our
        #                                                      own towns for our exact number: the same building; a
        #                                                      border street with the page's units dispatched there)
        proof = e.number == "exact" or e.units == "common"   # (a unit of ours on both proves nothing: "own")
        return not proof and (e.mutual == "differ" or bool(e.other_place) or e.elsewhere_near)

    def _evidence(self, inc: dict, d: dict, location: str, data: dict, cross: bool = True) -> pagematch.Evidence:
        """One feed incident against a page (data: the page's record: f, lines, towns, units). cross False: no cross
        streets (the map's block is never read). A town counts only where the page says the call is."""
        e = pagematch.Evidence(inc=inc)
        f = data.get("f") or {}
        text = " ".join(str(x) for x in data.get("lines") or []) or str(data.get("text") or "")
        towns = tuple(data.get("towns") or ())
        raw = str(d.get("location") or "")
        e.taken = self.store.one("SELECT 1 AS x FROM source_reports WHERE incident_id = ? AND source = ? LIMIT 1",
                                 (inc["id"], PAGING)) is not None
        if pagematch.mutual_aid(text, f.get("type") or "") and not pagematch.mutual_aid(str(d.get("type") or ""),
                                                                                         inc["type"]):
            e.mutual = "differ"
        ft = _town(raw) or _town(match_address(inc)) or _town(inc["address"] or "")
        ours = {str(t).lower() for t in towns}
        where, named = self._said_towns(text, [*towns, *([ft] if ft else [])])   # only where the call is ("in / to
        said = {*where, *([_town(location)] if _town(location) else [])}         # <town>"): a landmark is no evidence
        home = {ft} if ft else ours
        if said and home and said - home:
            e.town = "differ"
            e.town_ours = bool(ours) and said | home <= ours     # both ours: one building, two municipalities' names
        theirs = [x for x in dict.fromkeys([match_address(inc), inc["place_address"] or "", inc["geo_label"] or "", raw,
                                            self._match_location(raw, d) if raw else ""])
                  if x and (place_key(x) or (None,))[0] == "addr"]
        kp = place_key(location)
        if kp is None or kp[0] != "addr":
            return e
        mine = [place_key(x) for x in theirs if _towns_agree(location, x)]
        if not mine and _town(location):                     # the page's address in another town: only our other
            mine = [place_key(x) for x in theirs if _town_near({_town(location), _town(x)}, place_key(x)[2:], ours)]
            #                                                  town, or a border street's other side (_town_near)
        where_t = tuple(dict.fromkeys(t for t in (_town(location), *towns, *(_town(x) for x in theirs)) if t))
        mapped = [{st for _, st, _ in STREETS.get(str(t).lower(), ())} for t in where_t or STREETS]
        on = [kt for kt in mine
              if pagematch.exact_street(kp[2:], kt[2:], mapped, twin_names(kp[2:], kt[2:], where_t))]
        if on:
            e.street = "same"
        else:
            one = [kt for kt in mine if one_letter_street(kp, kt, where_t)]   # one letter off, nothing else as close
            how, st = snap_street(location, where_t)
            on = one or [kt for kt in mine if how == "snap" and pagematch.exact_street(st, kt[2:], mapped)]
            if on:
                e.street, e.one_letter = "snapped", bool(one)
        if not e.street:
            return e
        if e.town == "differ":                               # both ours, or the feed's street runs in both: a border
            e.town_near = e.town_ours or _town_near({*said, *home}, on[0][2:], ours)
            e.town_border = e.town_near and not e.town_ours
        # the feed's town one this page may be in (pagematch "units"): its tones', one it says, else a border street's
        # other side; and a misheard street's directions as said ("Sample Ave" is not "S Sample Ave")
        e.feed_town_ok = not ft or not ours or ft in ours | said
        e.feed_town_border = not e.feed_town_ok and any(_town_near({ft, t}, on[0][2:]) for t in ours)
        e.dirs_same = any(same_dirs(kp[2:], kt[2:]) for kt in on)
        e.feed_numbered = any(kt[1] for kt in on)
        half = halved(location)
        hn = (place_key(half) or ("", ""))[1] if half else ""
        fits = {pagematch.number_fit(kp[1], kt[1], hn) for kt in on}
        e.number = next((x for x in ("exact", "doubled", "range", "misread", "near", "other") if x in fits), "")
        # the named place: the feed's own ("@NAME"), the department's common place at its address (and its aliases)
        words = pagematch.name_words(text)
        street = kp if e.street == "same" else (*kp[:2], *on[0][2:])   # misheard: the places on the feed's street
        ours, other, ambiguous, near = self._place_names(inc, raw, d, theirs, street, {*where, *named, *said})
        e.place = next((n for n in ours if pagematch.says_name(words, n)), "")
        if not e.place:
            e.other_place = next((n for n in other if pagematch.says_name(words, n)), "")
        if not e.place and not e.other_place and not e._own_number():
            e.elsewhere = next((n for n in ambiguous if pagematch.says_name(words, n)), "")
            e.elsewhere_near = bool(e.elsewhere) and any(pagematch.says_name(words, n) for n in near)
        mine_x = self._cross_names(f.get("cross_street") or "") if cross else set()
        if mine_x:                                           # the feed's only when the page says some
            feed_x = self._cross_names(inc["cross_street"] or "") or self._cross_names(self._block_cross(inc))
            mine_x = {y for y in map(cross_as_mapped, mine_x) if y} if feed_x else mine_x   # as the map spells
            if feed_x and mine_x:                                                          # them; near none: garbled
                e.cross = "match" if mine_x & feed_x else "differ"
        pf, ff = pagematch.families(*page_kind(data)), pagematch.families(inc["type"], inc["subtype"])
        if pf and ff:
            e.family = "same" if pf & ff else "differ"
        heard = data.get("units") or []
        if e.number in pagematch.PLACE_NUMBER:
            heard = tower_ladder(heard, data)
        mu = split_units(drop_departments(heard))
        fu = split_units(drop_departments(self._units_of(inc["id"])))
        if mu and fu:
            common = units_match(mu, fu)                     # differ: one building, two calls; own: only ours shared
            e.units = "common" if common - self._own_units() else "own" if common else "differ"
            mine_u = {_unit(x) for x in mu if _unit(x)}             # each of the page's apparatus once ("E61" and
            e.shared = sum(1 for u in mine_u if units_match([u], fu))   # a bare "61" on the feed: one engine)
            e.page_units = len(mine_u)
        if e.shared >= pagematch.UNITS_MIN and not e._the_place():     # (the units would be what carries it)
            e.emergency = pagenest.another_call(data.get("lines"), inc["type"], inc["subtype"])
        return e

    WHO = {"fire", "department", "departments", "fd", "police", "pd", "ambulance", "ems", "volunteer", "vac"}

    @staticmethod
    def _said_towns(text: str, longer=()) -> tuple[set, set]:
        """(the known towns a page's words say the call is in or goes to; every known town it names anywhere else).
        Where: "in / to (the) (city / town / village of) <town>", or a street then ", <town>" ("412 Sample Rd,
        Sample", "Sample Rd, City of Sample"), with the town ending the phrase: then a comma, a
        stop, the end, a house number, "for" or "mutual aid" ("in Sample Village.", "to the City of Sample, ...", "to
        Sample for a cover"). A town followed by a noun is a landmark, not where ("to the Sample Ridge plaza", "the
        Sample Brook side of the building", "by the Sample border"): named only. Never who ("Sample Village Fire
        Department", "Sample and Other Village fire departments": a department word right after it, or after "and
        <town>"; never "..., structure fire" past a comma), nor
        a street of that name ("Sample Village Road"). longer: town names (our tones' towns, the feed's) a town
        read here may be the first part of, its rest heard after a stop or a comma ("Sample. Brook." / "Sample,
        Brook" for Sample Brook): read as that longer town."""
        toks = re.findall(r"[a-z0-9]+|[.,;:!?]", (text or "").lower())
        longs = sorted({tuple(re.findall(r"[a-z0-9]+", str(x).lower())) for x in longer or ()} - {()}, key=len,
                       reverse=True)
        street = {*ABBR, *SUFFIXES, "lane", "terrace", "plaza", "square", "way", "turnpike", "crescent"}
        where, named = set(), set()
        i = 0
        while i < len(toks):
            t = next((t for t in TOWNS if tuple(toks[i:i + len(t)]) == t), None)    # longest first
            if t is None:
                i += 1
                continue
            j = i + len(t)
            for big in longs:                                # a longer town of ours split by speech-to-text
                if len(big) > len(t) and big[:len(t)] == t:
                    rest, m = list(big[len(t):]), j
                    while rest and m < len(toks):
                        if not toks[m].isalnum():
                            m += 1
                        elif toks[m] == rest[0]:
                            rest.pop(0)
                            m += 1
                        else:
                            break
                    if not rest and m > j:
                        t, j = big, m
                        break
            nxt = toks[j] if j < len(toks) else ""
            seq = []                                         # the words after it, to the next stop or comma
            for w in toks[j:j + 4]:
                if not w.isalnum():
                    break
                seq.append(w)
            who = bool(seq) and (seq[0] in Sources.WHO or (seq[0] == "and" and bool(Sources.WHO & set(seq[1:]))))
            if not who and nxt not in street:
                k = i                                        # "(the) city / town / village of" before it
                if k >= 2 and toks[k - 1] == "of" and toks[k - 2] in ("village", "town", "city"):
                    k -= 2
                if k >= 1 and toks[k - 1] == "the":         # (also a town listed as "city of ...")
                    k -= 1
                ends = nxt == "" or not nxt.isalnum() or nxt.isdigit() or nxt == "for" or toks[j:j + 2] == ["mutual", "aid"]
                lead = toks[k - 1] if k >= 1 else ""
                after_street = lead == "," and k >= 2 and toks[k - 2] in street   # "412 Sample Rd, Sample"
                (where if (lead in ("in", "to") or after_street) and ends else named).add(TOWN_OF.get(t, " ".join(t)))
            i = j
        return where, named

    def _place_names(self, inc: dict, raw: str, d: dict, theirs: list[str], kp: tuple,
                     towns=()) -> tuple[list[str], list[str], list[str], list[str]]:
        """(the names of the feed's place: its "@NAME", the incident's place, the common places at its address and
        their aliases, each only when it names that place alone; the common places' names elsewhere on the page's
        street; the feed's names the places list also has at another address, anywhere: ambiguous; those of them
        with that other address on the page's street or in one of the towns the page names: ambiguous here). A name
        that is only town names, department or agency words, or the page's street's words ("PORT CHESTER", "SAMPLE
        POST" on Sample Post Rd, "FIRE DEPARTMENT") is never a place's name here."""
        ours = [x for x in (inc["place"] or "", location_extras(raw)[1] if raw else "") if x]
        cp = self.common_place(raw, d) if raw else None
        if cp:
            ours += [cp.get("label") or "", cp.get("name") or "", *(cp.get("aliases") or [])]
        fn = getattr(self.cad, "local_places", None)
        try:
            rows = fn() if fn is not None else []
        except Exception:  # noqa: BLE001 - no names: nothing said either way
            rows = []
        numbered = [x for x in theirs if (place_key(x) or ("", ""))[1]]
        street = {*kp[4], *(w for w in (kp[3],) if w)}
        towns = {str(t).lower() for t in towns or () if t}
        key = lambda n: pagematch.name_key_of(n) if self._names_a_place(n, street) else ""
        elsewhere: set[str] = set()                          # names at another address than the feed's, anywhere
        near: set[str] = set()                               # ... on the page's street or in a town it names
        other: list[str] = []
        for r in rows or ():
            addr = str(r.get("address") or "")
            names = [r.get("label") or "", r.get("name") or "", *(r.get("aliases") or [])]
            if addr and any(same_place(addr, x) for x in numbered):
                ours.extend(names)
                continue
            k = place_key(addr) if addr else None
            on_street = k is not None and k[0] == "addr" and _same_street(k[2:], kp[2:])
            in_town = bool(towns & {str(r.get("muni") or "").lower(), _town(addr)} - {""})
            for n in names:
                if key(n):
                    elsewhere.add(key(n))
                    if on_street or in_town:
                        near.add(key(n))
            if on_street:
                other.extend(names)
        ours = [n for n in dict.fromkeys(ours) if key(n)]
        mine = {key(n) for n in ours}
        return ([n for n in ours if key(n) not in elsewhere],
                [n for n in dict.fromkeys(other) if key(n) and key(n) not in mine],
                [n for n in ours if key(n) in elsewhere], [n for n in ours if key(n) in near])

    def _own_units(self) -> set[str]:
        """Our own apparatus on the boards (normalised): no department or joint town of another, not mutual aid."""
        L = self.cad.lists
        out = set()
        try:
            for code, _b, _k in L.board_units():
                u = L.unit(code)
                if not u.get("department") and not u.get("joint") and not u.get("mutual_aid"):
                    out.add(norm_unit(code))
        except (AttributeError, TypeError):
            pass
        return out

    AGENCY = {"fire", "department", "departments", "dept", "fd", "police", "pd", "ambulance", "ems", "volunteer", "vac",
              "village", "town", "city", "county", "hall", "station", "hq", "headquarters", "engine", "ladder",
              "rescue", "company", "co", "corps", "control", "dispatch", "center", "centre"}

    @staticmethod
    def _names_a_place(name: str, street: set) -> bool:
        """A name with a word of its own: not only town names (the lists' and the county's), department or agency
        words (and their codes: "PCFD", "RBPD"), or the street's own words (street: its name words and suffix;
        suffixes and their words too)."""
        towns = {w for k in (*TOWN_OF, *county_towns()) for w in k}
        plain = street | SUFFIXES | set(ABBR) | set(ABBR.values())
        agency = lambda w: w in Sources.AGENCY or bool(re.fullmatch(r"[a-z]{1,4}(?:fd|pd|vac|ems)", w))   # PCFD, RBPD
        return any(w not in towns and not agency(w) and w not in plain for w in pagematch.name_words(name))

    @staticmethod
    def _cross_names(text: str) -> set:
        """'Example Avenue and Specimen Street' -> {the two streets' names} (_street's name words)."""
        out = set()
        for piece in re.split(r"\s+(?:and|&)\s+|\s*[&/,]\s*", text or "", flags=re.I):
            name = _street(piece)[3] if piece.strip() else frozenset()
            if name:
                out.add(name)
        return out

    def _block_cross(self, inc: dict) -> str:
        """The cross streets of the feed's address's block, from the map (Cad.detail_source), as found before; ''
        until then. Never looked up here (under the lock, a first page building the map's blocks): a thread of its own
        finds it, once per incident and address, for the next page."""
        src = getattr(self.cad, "detail_source", None)
        if src is None or inc["lat"] is None or inc["lon"] is None:
            return ""
        key = (inc["id"], inc["address"] or "", inc["lat"], inc["lon"])
        cache = self.__dict__.setdefault("_crosses", OrderedDict())
        if key in cache:
            cache.move_to_end(key)
            return cache[key] or ""
        cache[key] = None                                    # asked: found by the thread
        while len(cache) > CROSS_CACHE:                      # bounded: the least recently asked go
            cache.popitem(last=False)
        street = re.sub(r"^\s*\d+\S*\s+", "", street_part(inc["address"] or "").split(",")[0])

        def find() -> None:
            try:
                got = str((src({"kind": "address", "lat": key[2], "lon": key[3], "street": street}) or {})
                          .get("cross") or "")
            except Exception:  # noqa: BLE001 - no block: no cross streets to compare
                got = ""
            if key in cache:                                 # (not dropped meanwhile)
                cache[key] = got
        threading.Thread(target=find, name="page-cross", daemon=True).start()
        return ""

    def _matched_by(self, ev: pagematch.Evidence, rec: dict, card: int | None = None) -> None:
        """A page joined a feed's incident on the score (pagematch): the evidence on its timeline; the log has the
        kinds only (never a location)."""
        with self.store.tx() as db:
            self.store._event(db, ev.inc["id"], "feed", f"Page {_hm(rec['at'])} matched by: {', '.join(ev.why)}"[:2000],
                              at=self.clock())
        self.log(f"incident sources: page {'card ' + str(card) + ' ' if card else ''}attached to event {ev.inc['id']} "
                 f"(scored: {', '.join(ev.kinds())})")

    def _offer(self, card: int, into: dict, ref: str, why: list[str], nested: bool = False) -> None:
        """A page's card may be the feed's incident (pagematch "weak"): the card offers "Merge into #N", once. Only
        page_merges: never a timeline line or a "possibly the same" note (the dispatch mode and the sweeps read
        those: they stay as they would be without the offer)."""
        with self.store.tx() as db:
            db.execute("INSERT OR IGNORE INTO page_merges (card_id, into_id, ref, why, offered_at) VALUES (?, ?, ?, ?, ?)",
                       (card, into["id"], ref, "; ".join(why)[:500], self.clock()))
            if nested:                                       # shown inside that call's card, unless a person said Separate
                db.execute("UPDATE page_merges SET nested = 0 WHERE card_id = ? AND into_id != ?", (card, into["id"]))
                db.execute("UPDATE page_merges SET nested = 1, why = ? WHERE card_id = ? AND into_id = ? AND "
                           "separate_at IS NULL AND merged_at IS NULL", ("; ".join(why)[:500], card, into["id"]))

    def _pop(self, card: int, why: str) -> None:
        """This page's card is a full card, for good (pagenest "one way"): kept with why (the first reason stands, but
        a person's "two calls"), and never nested again."""
        popped = self.__dict__.setdefault("_popped", {})     # kept here first: a write that fails hides nothing
        row = None
        try:
            row = self.store.one("SELECT into_id FROM page_merges WHERE card_id = ? AND nested = 1", (card,))
        except Exception as e:  # noqa: BLE001 - which call: unknown
            self.log(f"incident sources: nesting: {errkind(e)}")
        into, first = popped.get(card) or (row["into_id"] if row else None, why)
        popped[card] = into, why = (into, why if why == pagenest.SEPARATED else first)
        try:
            with self.store.tx() as db:
                db.execute("INSERT OR IGNORE INTO page_full (card_id, at, into_id, why) VALUES (?, ?, ?, ?)",
                           (card, self.clock(), into, why))
                if why == pagenest.SEPARATED:
                    db.execute("UPDATE page_full SET why = ? WHERE card_id = ?", (why, card))
                db.execute("UPDATE page_merges SET nested = 0 WHERE card_id = ? AND nested = 1", (card,))
        except Exception as e:  # noqa: BLE001 - full all the same; settle_nested writes it again
            self.log(f"incident sources: nesting: {errkind(e)}")

    def _full(self, card: int) -> bool:
        if card in self.__dict__.get("_popped", ()):
            return True
        return self.store.one("SELECT 1 AS x FROM page_full WHERE card_id = ?", (card,)) is not None

    def _why_out(self, card: dict, t: dict) -> str:
        """Why a nested page is no longer shown inside its call (page_full.why)."""
        if card["status"] != "queued" or card.get("assignments") or self._touched_page(card["id"], card["source_ref"]):
            return pagenest.PERSON
        if t["status"] not in OPEN or not self._live_feed(t["id"]) or self.store.one(
                "SELECT 1 AS x FROM events WHERE incident_id = ? AND kind IN ('closed', 'reopened') LIMIT 1", (t["id"],)):
            return pagenest.CALL_OVER
        return pagenest.MAYBE_OTHER

    def settle_nested(self, recheck: bool = False) -> None:
        """Every nested page that is no longer shown inside its call is a full card for good (so nothing brings it back:
        a run listed again, a call reopened). recheck: also each one that would not be put there now (the county
        corrected the call, a second call it could be). Never raising."""
        try:
            with self._lock:
                for r in self.store.q("SELECT * FROM page_merges WHERE nested = 1"):
                    try:
                        card, t = self.store.incident(r["card_id"]), self.store.incident(r["into_id"])
                    except CadError:
                        self._pop(r["card_id"], pagenest.CALL_OVER)
                        continue
                    if not self._shown_nested(card, r, t):
                        self._pop(r["card_id"], self._why_out(card, t))
                    elif recheck:
                        self._recheck_safe(r["card_id"])
        except Exception as e:  # noqa: BLE001 - the county's event is kept whatever this does
            self.log(f"incident sources: nesting: {errkind(e)}")

    def _page_record(self, card: int, rec: dict | None = None) -> tuple[dict, dict] | None:
        """(a page's own report, its record as read now): the report's, the words its card has had since (a repeat's
        are on the card, not the report) and rec's (a repeat being read)."""
        p = self.store.incident(card)
        rep = self.store.one("SELECT * FROM source_reports WHERE source = ? AND incident_id = ?", (PAGING, card))
        if rep is None:
            return None
        d = json.loads(rep["data"] or "{}")
        new = dict(rec or {})
        heard = [x for x in str(p.get("remarks") or "").splitlines() if x.startswith("60 Control page ")]
        lines = list(dict.fromkeys([*(d.get("lines") or []), *heard, *(new.get("lines") or [])]))
        f = {**(d.get("f") or {}), **{k: v for k, v in (new.get("f") or {}).items() if v not in (None, "")}}
        return rep, dict(d, f=f, lines=lines, at=rep["first_seen"])

    def _recheck_safe(self, card: int, rec: dict | None = None, location: str = "") -> None:
        """A nested page looked at again: a full card unless the same call would still take it."""
        row = self.store.one("SELECT into_id FROM page_merges WHERE card_id = ? AND nested = 1", (card,))
        if row is None:
            return
        try:
            got = self._page_record(card, rec)
            nest = None
            if got is not None:
                d = got[1]
                where = location or d.get("location") or match_address(self.store.incident(card))
                nest, _ = self._nest_safe(d["at"], where, d, card)
        except Exception as e:  # noqa: BLE001 - unsure: a full card
            self.log(f"incident sources: nesting: {errkind(e)}")
            nest = None
        if nest is None or nest[0]["id"] != row["into_id"]:
            self._pop(card, pagenest.MAYBE_OTHER)

    def reopened(self, iid: int) -> None:
        """A page's card dismissed and reopened by a person: full."""
        if self.store.incident(iid)["source"] == PAGE_SOURCE:
            self._pop(iid, pagenest.PERSON)

    def reheard(self, card: int, rec: dict, location: str) -> None:
        """A page read again on a queued card, under whatever monitor id (a restart): new words may take it out."""
        with self._lock:
            self._recheck_safe(card, rec, location)

    def _second_page(self, card: int, rep: dict, data: dict) -> None:
        """Another page's card was made: what is nested in a call this one is tied to, or has emergency words that
        call's type does not cover, is a full card too (two pages, or the first one again saying more)."""
        rec = dict(data, at=rep["first_seen"])
        where = data.get("location") or ""
        for r in self.store.q("SELECT * FROM page_merges WHERE nested = 1 AND card_id != ?", (card,)):
            try:
                t = self.store.incident(r["into_id"])
                best = self._best_feed(t["id"])
                d = json.loads(best["data"] or "{}") if best else {}
                if self._nest_tie(t, d, where, rec) or self._asked_tie(t, d, where, rec, placed=False) or pagenest.emergency(
                        " . ".join(pagenest.transcript(rec.get("lines"))), t["type"], t["subtype"], self._is_unit):
                    self._pop(r["card_id"], pagenest.MAYBE_OTHER)
            except Exception as e:  # noqa: BLE001 - unsure: a full card
                self.log(f"incident sources: nesting: {errkind(e)}")
                self._pop(r["card_id"], pagenest.MAYBE_OTHER)

    @staticmethod
    def _page_words_said(rec: dict) -> str:
        return " ".join(str(x) for x in rec.get("lines") or []) or str(rec.get("type_heard") or "")

    @staticmethod
    def _is_unit(u: str) -> bool:
        return norm_unit(u) in APPARATUS

    def _separated(self, card: int) -> set[int]:
        """The calls a person Separated this page's card from."""
        return {r["into_id"] for r in self.store.q(
            "SELECT into_id FROM page_merges WHERE card_id = ? AND separate_at IS NOT NULL", (card,))}

    def _shown_in(self, card: int) -> int | None:
        """The call this page's card is shown inside, or last was (page_full.into_id); None: it never was."""
        r = self.store.one("SELECT into_id FROM page_merges WHERE card_id = ? AND nested = 1", (card,))
        if r is not None:
            return r["into_id"]
        popped = self.__dict__.get("_popped", {}).get(card)  # (a page_full write that failed)
        if popped and popped[0] is not None:
            return popped[0]
        r = self.store.one("SELECT into_id FROM page_full WHERE card_id = ?", (card,))
        return r["into_id"] if r else None

    def _kept_as(self, iid: int) -> list[int]:
        """This call, then each one the feed has since folded it into (its own report retired and moved there)."""
        out = [iid]
        while True:
            i = self.store.one("SELECT source_ref FROM incidents WHERE id = ?", (out[-1],))
            kind, _, rest = str(i["source_ref"] if i else "").partition(":")
            source, _, ref = rest.partition(":")
            r = self.store.one("SELECT incident_id AS x FROM source_reports WHERE source = ? AND ref = ? AND "
                               "merged_into != '' AND incident_id IS NOT NULL", (source, ref)) if kind == "feed" else None
            if r is None or r["x"] in out:
                return out
            out.append(r["x"])

    def separate_page(self, card: int, operator: str = "") -> dict:
        """A person says a page shown inside a county call's card, now or before, is another call ("Separate"): its
        own card from now on, never nested again, and no automatic step joins it into that call, or the one the feed
        folded it into (page_merges.separate_at). Queued or accepted: its units, status and address are not touched.
        Its "Merge into #N" stays. Said already: nothing changes. Refused: a card that isn't an open page's own one, or
        was never shown inside a call."""
        with self._lock:
            c = self.store.incident(card)
            if c["source"] != PAGE_SOURCE or self._has_feed(card):
                raise CadError("Not a page's own card")
            if c["status"] not in OPEN:
                raise CadError(f"Event {c['status']}: nothing changed")
            into = self._shown_in(card)
            full = self.store.one("SELECT why FROM page_full WHERE card_id = ?", (card,))
            done = bool(self._separated(card))
            if into is None and not done:
                raise CadError("This page was never shown inside another call")
            if done or (full is not None and full["why"] == pagenest.SEPARATED):
                return c                                     # a second tap, a stale screen, a merge undone
            now = self.clock()
            who = re.sub(r"\s*<[^<>]*>\s*$", "", operator or "").strip()
            rep = self.store.one("SELECT ref FROM source_reports WHERE source = ? AND incident_id = ?", (PAGING, card))
            with self.store.tx() as db:
                for call in self._kept_as(into):
                    db.execute("INSERT INTO page_merges (card_id, into_id, ref, why, offered_at, separate_at, separate_by) "
                               "VALUES (?, ?, ?, '', ?, ?, ?) ON CONFLICT(card_id, into_id) DO UPDATE SET "
                               "separate_at = excluded.separate_at, separate_by = excluded.separate_by",
                               (card, call, rep["ref"] if rep else c["source_ref"], now, now, operator or ""))
                self.store._event(db, card, "feed", "Kept as its own call" + (f" by {who}" if who else ""), operator or "", at=now)
            self._pop(card, pagenest.SEPARATED)
            self.log(f"incident sources: page event {card} kept separate")
            return self.store.incident(card)

    def _nest_safe(self, at, location, rec, exclude=None) -> tuple[tuple[dict, list[str]] | None, int]:
        """_nest_target, never raising: any trouble is "its own card", decided (a county call is never lost to it)."""
        try:
            return self._nest_target(at, location, rec, exclude=exclude)
        except Exception as e:  # noqa: BLE001
            self.log(f"incident sources: nesting: {errkind(e)}")
            return None, 1

    def _nest_target(self, at: float, location: str, rec: dict,
                     exclude: int | None = None) -> tuple[tuple[dict, list[str]] | None, int]:
        """(the one open county call a page not proven to be it may still be (sizeup/cad/pagenest.py): its incident and
        why; None when there is none, how many calls have a tie to the page and nothing against them)."""
        self._towns()
        rows = self.store.q(f"SELECT * FROM incidents WHERE status IN ({','.join('?' * len(OPEN))}) AND created_at "
                            "BETWEEN ? AND ?", (*OPEN, at - MATCH_WINDOW_S, at + MATCH_WINDOW_S))
        done = self._done_cards()
        rows = [r for r in rows if r["id"] not in done]
        could = []
        for inc in self._calls_only(rows):
            if inc["id"] == exclude:
                continue
            r = self._best_feed(inc["id"])
            if r is None:
                continue
            d = json.loads(r["data"] or "{}")
            ended = (d.get("times") or {}).get("in_service")
            if d.get("closed") or (ended is not None and ended < at):
                continue                                     # over: another call
            disp = self._disp(d) or r["first_seen"]
            again = self._paged_again(inc, d, location)
            if not again and not -pagematch.STRONG_S <= at - disp <= pagematch.STRONG_S:
                continue
            tie = self._nest_tie(inc, d, location, rec)
            if tie == "the street" and self._other_suffix(inc, d, location):
                tie = ""                                     # "... Avenue" is not "... Landing"
            if not tie and abs(at - disp) <= pagematch.REQUESTS_S:
                tie = self._asked_tie(inc, d, location, rec)
            against = tie and self._nest_different(inc, d, location, rec)
            if again and against == "another kind of call":        # whatever its type (#1650)
                against = ""
            if tie and not against and not self._words_against(inc, d, location, rec):
                could.append((inc, at - disp, SAME_PLACE if again else tie))
        if len(could) != 1:
            return None, len(could)                          # none, or two calls it could be: its own full card
        inc, lag, tie = could[0]
        if not self._live_feed(inc["id"]):
            return None, 1                                   # dropped off the feed's list: not live
        if tie != SAME_PLACE and self.store.one("SELECT 1 AS x FROM source_reports WHERE incident_id = ? AND source = ? "
                                                "LIMIT 1", (inc["id"], PAGING)) is not None:
            return None, 1                                   # a page is on that call already
        if self.store.one("SELECT 1 AS x FROM page_merges m JOIN incidents c ON c.id = m.card_id WHERE m.into_id = ? AND "
                          "m.nested = 1 AND m.separate_at IS NULL AND m.merged_at IS NULL AND c.status = 'queued' AND "
                          "c.id != ? LIMIT 1", (inc["id"], exclude or 0)) is not None:
            return None, 1                                   # another page is nested there: two pages, a person looks
        return (inc, [tie, f"{round(abs(lag) / 60)} min from its dispatch"]), 1

    def _paged_again(self, inc: dict, d: dict, location: str) -> bool:
        """A second page at an open call's own house number and street: asked "Same call?" in its card whatever its
        type, a page on it already or not (#1650)."""
        kp = place_key(location)
        return bool(kp is not None and kp[0] == "addr" and kp[1]
                    and self._number_fit_of(inc, d, location) in ("exact", "doubled")
                    and any(self._like_street(kp[4], x) for x in self._call_streets(inc, d))
                    and self.store.one("SELECT 1 AS x FROM source_reports WHERE incident_id = ? AND source = ? LIMIT 1",
                                       (inc["id"], PAGING)) is not None)

    def may_be_a_county_call(self, card: dict) -> bool:
        """(#1585) This page's new card, its location not confirmed, may yet turn out to be an open county call of ours:
        one dispatched within STRONG_S of it with no page on it, and nothing the page says that call does not cover.
        False for anything a person should hear of at once: mayday and any other emergency word the county's type
        doesn't cover, mutual aid, a second alarm, another town, a card a person has worked on."""
        iid, ref = card["id"], str(card["source_ref"] or "")
        if self._touched_page(iid, ref):
            return False
        rep = self._report(PAGING, ref.removeprefix("monitor:"))
        data = json.loads(rep["data"] or "{}") if rep else {}
        text = " ".join(pagenest.transcript(data.get("lines"))) or str(data.get("text") or "")
        if not text or pagenest.second_alarm(text) or pagematch.mutual_aid(text, card["type"] or "") \
                or str(card["type_note"] or "").startswith("mutual aid:") or other_town(_norm(text)):
            return False
        at = float(card["created_at"])
        rows = self.store.q(f"SELECT * FROM incidents WHERE status IN ({','.join('?' * len(OPEN))}) AND id != ? AND "
                            "created_at BETWEEN ? AND ?", (*OPEN, iid, at - MATCH_WINDOW_S, at + MATCH_WINDOW_S))
        done = self._done_cards()
        for inc in self._calls_only([r for r in rows if r["id"] not in done]):
            r = self._best_feed(inc["id"])
            if r is None:
                continue
            d = json.loads(r["data"] or "{}")
            if d.get("closed") or (d.get("times") or {}).get("in_service") is not None:
                continue
            if abs(at - (self._disp(d) or r["first_seen"])) > pagematch.STRONG_S:
                continue
            if self.store.one("SELECT 1 AS x FROM source_reports WHERE incident_id = ? AND source = ? UNION ALL "
                              "SELECT 1 FROM page_merges WHERE into_id = ? AND nested = 1 AND separate_at IS NULL AND "
                              "card_id != ? LIMIT 1", (inc["id"], PAGING, inc["id"], iid)) is not None:
                continue                                     # a page is on that call already
            if not pagenest.emergency(text, inc["type"], inc["subtype"], self._is_unit):
                return True
        return False

    def _asked_tie(self, inc: dict, d: dict, location: str, rec: dict, placed: bool = True) -> str:
        """The tie a page's requests are (pagematch "asked"): one of a rig's kind at least ("full response" alone is
        on every page of its town), no more unlisted than listed. '' none."""
        e = self._asked(inc, d, location, rec, placed)
        if e is None or len(e.unlisted) > len(e.asked) or all(x.endswith("full response") for x in e.asked):
            return ""
        return f"asked for {', '.join(e.asked)}"

    def _call_addresses(self, inc: dict, d: dict) -> list[str]:
        raw = str(d.get("location") or "")
        return [x for x in dict.fromkeys([match_address(inc), inc["place_address"] or "", inc["geo_label"] or "", raw,
                                          self._match_location(raw, d) if raw else ""]) if x]

    def _number_fit_of(self, inc: dict, d: dict, location: str) -> str:
        """number_fit's word for the page's house number against the county call's ('' when either has none)."""
        kp = place_key(location)
        if kp is None or kp[0] != "addr" or not kp[1]:
            return ""
        half = halved(location)
        hn = (place_key(half) or ("", ""))[1] if half else ""
        keys = [place_key(x) for x in self._call_addresses(inc, d)]
        fits = {pagematch.number_fit(kp[1], k[1], hn) for k in keys if k is not None and k[0] == "addr" and k[1]}
        return next((x for x in ("exact", "doubled", "range", "misread", "near", "other") if x in fits), "")

    @staticmethod
    def _like_street(a: frozenset, b: frozenset) -> bool:
        """Two streets' name words the same or similar."""
        return bool(pagematch.spellings(a) & pagematch.spellings(b)) or pagematch.one_letter_name(a, b) \
            or name_sim(" ".join(sorted(a)), " ".join(sorted(b))) >= STREET_SIM

    def _call_streets(self, inc: dict, d: dict) -> set[frozenset]:
        """The county call's address's streets (name words)."""
        out = set()
        for x in self._call_addresses(inc, d):
            k = place_key(x)
            if k is not None and k[0] == "addr":
                out.add(k[4])
            elif k is not None and k[0] == "x":
                out |= {st[2] for st in k[1]}
        return out

    def _strong_tie(self, inc: dict, d: dict, location: str) -> bool:
        """The house number fits AND the street is the same or similar (else a tie is weak: the words must then say
        the county call's own kind of call)."""
        kp = place_key(location)
        return self._number_fit_of(inc, d, location) in ("exact", "doubled", "range", "misread") and \
            any(self._like_street(kp[4], x) for x in self._call_streets(inc, d))

    def _card_differs(self, card: dict, typ: str, sub: str, data: dict) -> bool:
        """A county event about to take a page's card without saying its house number, on the units they share: not
        when the page's words are plainly another call's (pagenest.another_call)."""
        r = self.store.one("SELECT data FROM source_reports WHERE incident_id = ? AND source = ?", (card["id"], PAGING))
        if r is None:
            return False
        rec = json.loads(r["data"] or "{}")
        said, typed = rec.get("location") or "", self._match_location(data["location"], data)
        if same_place(said, typed) or same_place_halved(said, typed, True, False):
            return False
        if len(units_match(rec.get("units") or [], data["units"])) < pagematch.UNITS_MIN:
            return False
        place = location_extras(str(data.get("location") or ""))[1]
        if place and pagematch.says_name(pagematch.name_words(self._page_words_said(rec)), place):
            return False                                     # the place named: not the units alone
        return pagenest.another_call(rec.get("lines"), typ, sub)

    def _words_against(self, inc: dict, d: dict, location: str, rec: dict) -> str:
        """What the page's words say against this county call ('' nothing): no transcript; an emergency word its type
        does not cover; a repeat naming another address; and on a weak tie, no phrase of its own kind of call."""
        heard = pagenest.transcript(rec.get("lines"))
        if not heard:
            return "no words"
        text = " . ".join(heard)
        f = rec.get("f") or {}
        call = self._call_streets(inc, d)
        known = set(call) | {st[2] for rows in STREETS.values() for _, st, _ in rows}
        known |= self._cross_names(inc["cross_street"] or "")
        kp = place_key(location)
        own = [kp[4]] if kp is not None and kp[0] == "addr" else [st[2] for st in kp[1]] if kp and kp[0] == "x" else []
        own += self._cross_names(f.get("cross_street") or "")
        known |= {x for x in own if len(x) <= 2 and not pagenest.emergency(" ".join(x), "", "", self._is_unit)}
        first = (kp[1], kp[4]) if kp is not None and kp[0] == "addr" else None
        for line in heard[1:]:                               # a repeat naming another address than the call's
            said = parse(line).location or ""
            k = place_key(said)
            if k is None or k[0] != "addr" or (k[1], k[4]) == first:
                continue
            if (k[1] and self._number_fit_of(inc, d, said) not in ("exact", "doubled", "range", "misread")) \
                    or not any(self._like_street(k[4], x) for x in call):
                return "another address"
        units = self._units_tie(inc, d, location, rec)
        also, said = (), text
        if units:
            said = self._without_department(text, rec.get("towns") or ())
            if inc["type"] == "RESCUE":                      # a person down, and EMS asked for: the rescue's own words
                said = re.sub(r"[^.,;:]+", lambda m: PAIN.sub(" ", m[0]) if PERSON_DOWN.search(m[0]) else m[0],
                              _norm(said))
                also, said = ("down",), ASKS_EMS.sub(" , ", PERSON_DOWN.sub(" down ", said))
        if pagenest.emergency(said, inc["type"], inc["subtype"], self._is_unit, known, also):
            return "an emergency word"
        if not units and not self._strong_tie(inc, d, location):
            raw = str(d.get("location") or "")
            names = [x for x in (inc["place"] or "", location_extras(raw)[1] if raw else "") if x]
            if not pagenest.explained(text, inc["type"], inc["subtype"], self._is_unit, known, names)[0]:
                return "words not this call's"
        return ""

    def _units_tie(self, inc: dict, d: dict, location: str, rec: dict) -> bool:
        """The county gives the call no street at all ("@SAMPLE BRIDGE"), the page no house number, every unit the page
        names (UNITS_OTHER at least) is on the call, and the page says a word of the call's place or line name: then the
        units tie them (nested, never joined)."""
        kp = place_key(location)
        if self._call_streets(inc, d) or (kp is not None and kp[0] == "addr" and kp[1]):
            return False
        mine = {_unit(x) for x in split_units(drop_departments(rec.get("units") or [])) if _unit(x)}
        theirs = split_units(drop_departments(self._units_of(inc["id"])))
        return len(mine) >= pagematch.UNITS_OTHER and all(units_match([u], theirs) for u in mine) \
            and self._says_the_name(inc, d, location, rec)

    def _says_the_name(self, inc: dict, d: dict, location: str, rec: dict) -> bool:
        """The page says a word of the county call's place or line name ("Signal"), or the words its abbreviation
        stands for ("SLRR": "Sample Line Rail Road"). A town's, a department's or the page's own street's word is none."""
        raw = str(d.get("location") or "")
        name = " ".join([raw.split("@", 1)[-1], inc["place"] or ""]).lower().replace("_", " ")
        kp = place_key(location)
        street = {*kp[4], kp[3]} if kp is not None and kp[0] == "addr" else set()
        said = _norm(TOWNS_SAID.sub(" , ", _norm(self._page_words_said(rec))))
        words = set(re.findall(r"[a-z]+", said))
        initials = ["".join(w[0] for w in phrase.split())
                    for phrase in re.split(r"[.,;:]", said.replace("railroad", "rail road"))]
        return any((len(w) >= 4 and self._names_a_place(w, street))
                   and (w in words or any(w in x for x in initials)) for w in re.findall(r"[a-z]+", name))

    @staticmethod
    def _without_department(text: str, towns) -> str:
        """The page's words without one of its tones' own departments ("Port Chester EMS,"), the town's name run together
        or a letter off ("Rybrook Fire," for Rye Brook): no fire, no EMS call. Only where the name ends its phrase."""
        names = {re.sub(r"[^a-z]", "", str(t).lower()) for t in towns}

        def drop(m) -> str:
            words = m.group(1).split()
            for i in range(len(words)):                      # the last word, or the last two
                said = "".join(words[i:])
                if any(said == n or pagematch.one_edit(said, n) for n in names):
                    return " ".join(words[:i]) + " ,"
            return m.group(0)
        return re.sub(r"\b((?:[a-z]+ )?[a-z]+) (?:fire|ems)(?=\s*(?:[,.;:]|$))", drop, _norm(text))

    def _other_suffix(self, inc: dict, d: dict, location: str) -> bool:
        """The page's street is like the county call's only under another suffix, both stated."""
        kp = place_key(location)
        if kp is None or kp[0] != "addr" or not kp[3]:
            return False
        theirs = set()
        for k in map(place_key, self._call_addresses(inc, d)):
            if k is not None and k[0] == "addr" and self._like_street(kp[4], k[4]):
                theirs.add(k[3])
            elif k is not None and k[0] == "x":
                theirs |= {st[1] for st in k[1] if self._like_street(kp[4], st[2])}
        return bool(theirs) and all(theirs) and kp[3] not in theirs

    def _nest_tie(self, inc: dict, d: dict, location: str, rec: dict) -> str:
        """What ties the page to THIS county call ('' nothing: never nested, whatever else is open)."""
        if self._number_fit_of(inc, d, location) in ("exact", "doubled", "range", "misread"):
            return "the house number"
        kp = place_key(location)
        theirs = set()
        for x in self._call_addresses(inc, d):
            k = place_key(x)
            if k is not None and k[0] == "addr":
                theirs.add(k[4])
            elif k is not None and k[0] == "x":
                theirs |= {st[2] for st in k[1]}
        like = self._like_street
        if kp is not None and kp[0] == "addr" and any(like(kp[4], x) for x in theirs):
            return "the street"
        f = rec.get("f") or {}
        crossed = self._cross_names(f.get("cross_street") or "")
        if kp is not None and kp[0] == "x":
            crossed |= {st[2] for st in kp[1]}
        if crossed:
            if any(like(a, b) for a in crossed for b in theirs):
                return "a cross street is the call's street"
            if crossed & (self._cross_names(inc["cross_street"] or "") or self._cross_names(self._block_cross(inc))):
                return "a cross street of the call's"
            if None not in (f.get("lat"), f.get("lon"), inc["lat"], inc["lon"]) and \
                    pagenest.metres((f["lat"], f["lon"]), (inc["lat"], inc["lon"])) <= pagenest.NEAR_M:
                return "by the call's place"
        raw = str(d.get("location") or "")
        cp = (self.common_place(raw, d) if raw else None) or {}
        names = [inc["place"] or "", location_extras(raw)[1] if raw else "", cp.get("label") or "", cp.get("name") or "",
                 *(cp.get("aliases") or [])]
        words = pagematch.name_words(self._page_words_said(rec))
        street = {w for x in theirs for w in x}
        if any(n and self._names_a_place(n, street) and pagematch.says_name(words, n) for n in names):
            return "the place named"
        if self._units_tie(inc, d, location, rec):
            return "the units dispatched"
        return ""

    def _nest_different(self, inc: dict, d: dict, location: str, rec: dict) -> str:
        """Why the page is clearly another call than this county call ('' when it may be that one): pagenest.different."""
        e = self._evidence(inc, d, location, rec)
        f = rec.get("f") or {}
        raw = str(d.get("location") or "")
        kp = place_key(location)
        fit = self._number_fit_of(inc, d, location)
        if e._number_against():                              # on the county's street: the house next door, a digit off
            fit = "other"
        ours = {str(t).lower() for t in rec.get("towns") or ()}
        ft = _town(raw) or _town(match_address(inc)) or _town(inc["address"] or "")
        town = ""
        if e.town == "differ":                               # a town the page says: another call, whatever matches
            town = "differ"
        elif ft and ours and ft not in ours and _town(location) != ft:
            town = "differ"                                  # the call is in a town the page's tones aren't for
        text = self._page_words_said(rec)
        other_street = False
        # a street of ours, spelled right, that isn't the county's (none to differ from on a call tied by its units)
        if kp is not None and kp[0] == "addr" and not e.street and not self._units_tie(inc, d, location, rec):
            where = tuple(dict.fromkeys(str(t).lower() for t in (_town(location), *ours, ft) if t))
            if any(st[2] == kp[4] and st[1] == kp[3] and _fits(kp[2:], st) for t in where for _, st, _ in STREETS.get(t, ())):
                other_street = True
        mutual = e.mutual == "differ" or (inc["type"] == "MA" and not pagematch.mutual_aid(text, f.get("type") or ""))
        far = False
        if fit not in ("exact", "doubled", "range") and None not in (f.get("lat"), f.get("lon"), inc["lat"], inc["lon"]):
            far = pagenest.metres((f["lat"], f["lon"]), (inc["lat"], inc["lon"])) > pagenest.FAR_M
        hw = highway(location)
        hws = [h for h in map(highway, [match_address(inc), raw, *self._feed_locations(inc["id"])]) if h is not None]
        marker = "far" if hw is not None and hws and not any(near_marker(hw, h) for h in hws) else ""
        pf, ff = pagematch.families(*page_kind(rec)), pagematch.families(inc["type"], inc["subtype"])
        if pf == {"rescue"} and pagenest.rescue_is_a_unit(text, self._is_unit):
            pf = frozenset()                                 # "Rescue 41" is a rig, not a rescue
        kind = page_kind(rec)[0].upper() == "AIRPORT" or bool(pf and ff and not pf & ff)
        business = bool(e.other_place) or self._vetoed(inc, location, rec) or self._other_business(inc, d, location, rec)
        return pagenest.different(kind=kind, business=business, number=fit, street=bool(e.street), town=town, mutual=mutual,
                                  second=pagenest.second_alarm(text), far=far, marker=marker, other_street=other_street)

    def _other_business(self, inc: dict, d: dict, location: str, rec: dict) -> bool:
        """The page names one of the department's places (Settings > Places) that is not the county call's. Whatever
        street the page was read with (the strict join's veto looks only where the street is the county's)."""
        words = pagematch.name_words(" ".join(str(x) for x in rec.get("lines") or []) or str(rec.get("text") or ""))
        fn = getattr(self.cad, "local_places", None)
        rows = fn() if fn is not None else []
        if not rows or not words:
            return False
        raw = str(d.get("location") or "")
        numbered = [x for x in (match_address(inc), inc["place_address"], inc["geo_label"], raw)
                    if x and (place_key(x) or ("", ""))[1]]
        street = {w for x in (location, *numbered) for k in [place_key(x)] if k is not None and k[0] == "addr"
                  for w in (*k[4], k[3]) if w}
        cp = (self.common_place(raw, d) if raw else None) or {}
        ours = [inc["place"] or "", location_extras(raw)[1] if raw else "", cp.get("label") or "", cp.get("name") or "",
                *(cp.get("aliases") or [])]
        other = []
        for r in rows:
            names = [r.get("label") or "", r.get("name") or "", *(r.get("aliases") or [])]
            addr = str(r.get("address") or "")
            (ours if addr and any(same_place(addr, x) for x in numbered) else other).extend(names)
        mine = {pagematch.name_key_of(n) for n in ours if n}
        return any(self._names_a_place(n, street) and pagematch.name_key_of(n) not in mine
                   and pagematch.says_name(words, n) for n in other if n)

    def _nest_late_safe(self, iid: int) -> None:
        try:
            self._nest_late(iid)
        except Exception as e:  # noqa: BLE001 - the county's event is kept whatever this does
            self.log(f"incident sources: nesting: {errkind(e)}")

    def _nest_late(self, iid: int) -> None:
        """A county call just arrived: a page's card made within ARRIVE_S (by the clock now), never yet decided, may
        be shown inside it. One that could be two calls now is decided: full, for good."""
        with self._lock:
            for p in self.store.q("SELECT * FROM incidents WHERE status = 'queued' AND source = ? AND id != ? AND "
                                  "created_at >= ?", (PAGE_SOURCE, iid, self.clock() - pagenest.ARRIVE_S)):
                if self._full(p["id"]) or self._has_feed(p["id"]) or self._touched_page(p["id"], p["source_ref"]) or \
                        self.store.one("SELECT 1 AS x FROM page_merges WHERE card_id = ? AND nested = 1", (p["id"],)):
                    continue
                got = self._page_record(p["id"])
                if got is None:
                    continue
                rep, d = got
                nest, could = self._nest_safe(d["at"], d.get("location") or match_address(p), d, p["id"])
                if nest is not None and nest[0]["id"] == iid:
                    self._offer(p["id"], nest[0], rep["ref"], nest[1], nested=True)
                elif could:
                    self._pop(p["id"], pagenest.NEVER)

    def merge_page(self, card: int, into: int, operator: str = "", nested: bool = False) -> dict:
        """A person merges a page's own card into the feed's incident (the card's "Merge into #N"): its page report
        moves there (its clip, transcript, tones, cross streets: as a page that joined; 60 Control mode's units as
        AutoDispatch.on_page does for any page), the card is dismissed, both timelines say who. Refused: a card that
        isn't a page's own queued one, one with units on it (dismissing would clear them), an incident with no feed or
        not open. What it changes on the incident (its cross street, its scope, the page's audio links) is kept in
        page_merges.undo for unmerge_page. nested: asked from the "Same call?" row inside that call's card: refused
        when it is no longer shown there (a screen behind another's Separate)."""
        with self._lock, self._joining(card, into):
            return self._merge_page(card, into, operator, nested)

    @contextlib.contextmanager
    def _joining(self, card: int, into: int):
        """While a page's card shown inside a call is being put onto it, in several writes: it stays shown there until it
        is dismissed, never for a moment as a card of its own (merge_state). It failed part way: a full card."""
        row = self.store.one("SELECT * FROM page_merges WHERE card_id = ? AND into_id = ? AND nested = 1", (card, into))
        joins = self.__dict__.setdefault("_joins", {})
        if row is not None and self._shown_nested(self.store.incident(card), row, self.store.incident(into)):
            joins[card] = into
        try:
            yield
        except BaseException:
            if joins.pop(card, None) is not None:
                self._pop(card, pagenest.PERSON)
                with self.store.lock:
                    self.store.rev += 1                     # the screens were told it is still inside
            raise
        finally:
            joins.pop(card, None)

    def _merge_page(self, card: int, into: int, operator: str, nested: bool, upgrade: bool = False) -> dict:
        """merge_page, its lock held."""
        with self._lock:
            c, t = self.store.incident(card), self.store.incident(into)
            rep = self.store.one("SELECT * FROM source_reports WHERE source = ? AND incident_id = ?", (PAGING, card))
            if card == into or c["source"] != PAGE_SOURCE or rep is None or self._has_feed(card):
                raise CadError("Not a page's own card")
            if c["status"] != "queued":
                raise CadError(f"Event {c['status']}: only a queued page merges")
            if nested:
                m = self.store.one("SELECT * FROM page_merges WHERE card_id = ? AND into_id = ?", (card, into))
                if m is None or not self._shown_nested(c, m, t):
                    why = "Kept as its own call" if card and into in self._separated(card) else \
                        f"No longer shown inside {_ref(t)}"
                    raise CadError(f"{why}: not merged. Use Merge on the page's own card")
            asked = self.store.one("SELECT 1 AS x FROM page_merges WHERE card_id = ? AND into_id = ? AND why LIKE "
                                   "'upgrade:%'", (card, into)) is not None
            closed = t["status"] == "closed" or into in self._done_cards()
            if t["status"] not in (*OPEN, "closed") or not (upgrade or asked or self._has_feed(into)):
                raise CadError(f"{_ref(t)}: not an open CAD feed event")
            if self.store.one("SELECT 1 AS x FROM assignments WHERE incident_id = ? AND cleared_at IS NULL LIMIT 1", (card,)):
                raise CadError("Units are on this page: clear them first")
            now = self.clock()
            who = re.sub(r"\s*<[^<>]*>\s*$", "", operator or "").strip()
            by = f" by {who}" if who else ""
            rec = dict(json.loads(rep["data"] or "{}"), at=rep["first_seen"])
            reps = self.store.q("SELECT ref, data FROM source_reports WHERE source = ? AND incident_id = ?", (PAGING, card))
            pages = [str(x) for r in reps for x in json.loads(r["data"] or "{}").get("pages") or [] if x]
            had = self._page_links(into, pages)
            scope_before = self._scope_row(into)
            with self.store.tx() as db:
                db.execute("UPDATE source_reports SET incident_id = ? WHERE source = ? AND incident_id = ?",
                           (into, PAGING, card))
                self.store._event(db, card, "feed", f"Merged into {_ref(t)}{by}", operator or "", at=now)
                self.store._event(db, into, "feed", f"Page card {_ref(c)} merged into this{by}", operator or "", at=now)
            self._pop(card, pagenest.PERSON)                 # merged by a person (before the call's own look)
            self._page_attached(t, rec)
            self._moved(card, into)
            if self.on_page_swept is not None and not closed and not upgrade:     # (the caller says an upgrade's)
                try:
                    self.on_page_swept(c, into, rec)
                except Exception as e:  # noqa: BLE001 - the merge stands whatever a listener does
                    self.log(f"incident sources: page merged: {type(e).__name__}")
            after = self.store.incident(into)
            undo = {"cross_before": t["cross_street"] or "", "cross_after": after["cross_street"] or "",
                    "scope_before": scope_before, "scope_after": self._scope_row(into),
                    "links": sorted(set(self._page_links(into, pages)) - set(had)),
                    "refs": [r["ref"] for r in reps]}
            with self.store.tx() as db:
                db.execute("INSERT INTO page_merges (card_id, into_id, ref, why, offered_at, merged_at, merged_by, undo) "
                           "VALUES (?, ?, ?, '', ?, ?, ?, ?) ON CONFLICT(card_id, into_id) DO UPDATE SET merged_at = "
                           "excluded.merged_at, merged_by = excluded.merged_by, undone_at = NULL, undone_by = '', "
                           "ref = excluded.ref, undo = excluded.undo",
                           (card, into, rep["ref"], now, now, operator or "", json.dumps(undo, default=str)))
            self.store.dismiss(card, operator=operator or "", reason=f"merged into {_ref(t)}", into=into)
            self.log(f"incident sources: page event {card} merged into event {into} by a person")
            return self.store.incident(into)

    def _page_links(self, iid: int, pages: list[str]) -> list[str]:
        """The page clips (radio_links why 'page') of these on the incident."""
        if not pages:
            return []
        return [r["traffic_id"] for r in self.store.q(
            f"SELECT traffic_id FROM radio_links WHERE incident_id = ? AND why = 'page' AND traffic_id IN "
            f"({','.join('?' * len(pages))})", (iid, *pages))]

    def _scope_row(self, iid: int) -> dict | None:
        try:
            r = self.store.one("SELECT * FROM dispatch_scope WHERE incident_id = ?", (iid,))
        except Exception:  # noqa: BLE001 - no scope table (a bare store): nothing to put back
            return None
        return dict(r) if r is not None else None

    def unmerge_page(self, card: int, operator: str = "") -> dict:
        """A merge undone (merge_page): the page's report back on its own card, the card back in the queue (queued,
        to accept or dismiss), and what the merge changed on the feed's incident put back when nothing changed it
        since: its cross street, its scope (full department / units, #370), the page's audio links. What stays, and
        why: the timeline lines (the record of what happened, and a line saying it was undone), and units 60 Control
        mode dispatched there (that call is real: a person clears them)."""
        with self._lock:
            m = self.store.one("SELECT * FROM page_merges WHERE card_id = ? AND merged_at IS NOT NULL AND undone_at IS NULL "
                               "ORDER BY merged_at DESC LIMIT 1", (card,))
            c = self.store.incident(card)
            if m is None or c["status"] != "dismissed":
                raise CadError("Not a merged page")
            t = self.store.incident(m["into_id"])
            now = self.clock()
            who = re.sub(r"\s*<[^<>]*>\s*$", "", operator or "").strip()
            by = f" by {who}" if who else ""
            with self.store.lock:                            # (reentrant: no other write between the three)
                if self.store.one("SELECT 1 AS x FROM source_reports WHERE source = ? AND ref = ? AND incident_id = ?",
                                  (PAGING, m["ref"], m["into_id"])) is None:
                    raise CadError(f"The page is no longer on {_ref(t)}: nothing to undo")
                self.store.reopen(card, operator or "")     # the card first: never a report on a dismissed card
                with self.store.tx() as db:
                    for ref in json.loads(m["undo"] or "{}").get("refs") or [m["ref"]]:
                        db.execute("UPDATE source_reports SET incident_id = ? WHERE source = ? AND ref = ? AND "
                                   "incident_id = ?", (card, PAGING, ref, m["into_id"]))
            undo = json.loads(m["undo"] or "{}")
            self._put_back(t, undo)
            rep = self._report(PAGING, m["ref"])
            self._full_hook("unmerged", card, m["into_id"], json.loads(rep["data"] or "{}").get("pages") or [] if rep else [])
            with self.store.tx() as db:
                db.execute("UPDATE page_merges SET merged_at = NULL, merged_by = '', undone_at = ?, undone_by = ? "
                           "WHERE card_id = ? AND into_id = ?", (now, operator or "", card, m["into_id"]))
                self.store._event(db, card, "feed", f"Merge into {_ref(t)} undone{by}: on its own again", operator or "", at=now)
                self.store._event(db, t["id"], "feed", f"Page card {_ref(c)} taken back out{by}", operator or "", at=now)
            self._pop(card, pagenest.SEPARATED)              # undone: a person says two calls
            try:
                worse_mod.unmerge(self.cad, t["id"], card)
            except FencedWrite:
                raise
            except Exception as e:  # noqa: BLE001 - the undo stands whatever this does
                self.log(f"incident sources: event {t['id']} worse not undone: {type(e).__name__}")
            self.log(f"incident sources: page event {card} merge into event {t['id']} undone")
            try:                                             # last, and its own: it never leaves an undo half done
                self._page_urgency_undone(t["id"], c, m["ref"])
            except Exception as e:  # noqa: BLE001 - only the app's alerts read this record
                self.log(f"incident sources: event {t['id']} page urgency record not updated: {type(e).__name__}")
            return self.store.incident(card)

    def _page_urgency_undone(self, iid: int, card: dict, ref: str) -> None:
        """The record that the merged card's page made this event an emergency for the app's alerts (store.py
        page_emergency), taken off with the page; made again when a page still on the event is one."""
        was = self.store.one("SELECT at, type, subtype, late FROM incident_page_emergencies WHERE incident_id = ?", (iid,))
        if was is None:
            return
        page = self._report(PAGING, ref)
        f = (json.loads(page["data"] or "{}").get("f") or {}) if page else {}
        theirs = {(card["type"] or "", card["subtype"] or ""), (f.get("type") or "", f.get("subtype") or "")}
        if (was["type"], was["subtype"]) not in theirs:       # another page's, or a duplicate's
            return
        left = [json.loads(r["data"] or "{}").get("f") or {} for r in self.store.q(
            "SELECT data FROM source_reports WHERE source = ? AND incident_id = ?", (PAGING, iid))]
        with self.store.tx() as db:
            db.execute("DELETE FROM incident_page_emergencies WHERE incident_id = ?", (iid,))
            for f in left:
                typ, sub = f.get("type") or "", f.get("subtype") or ""
                if self.cad.lists.is_emergency(typ, sub):
                    self.store.page_emergency(db, iid, typ, sub, was["at"], bool(was["late"]))
                    break

    def _put_back(self, t: dict, undo: dict) -> None:
        """unmerge_page: the feed's incident as it was before the merge, field by field, where nothing changed since."""
        iid = t["id"]
        if (undo.get("cross_after") or "") != (undo.get("cross_before") or "") \
                and (t["cross_street"] or "") == undo.get("cross_after") and "location" not in self.manual(iid):
            try:
                self.store.update_incident(iid, {"cross_street": undo.get("cross_before") or ""}, operator="Paging", log=False)
            except CadError:
                pass
        sc = getattr(self.cad, "scope", None)
        before, after = undo.get("scope_before"), undo.get("scope_after")
        if before != after and self._scope_row(iid) == after:
            full = sc.full(iid) if sc is not None else False
            with self.store.tx() as db:
                if before is None:
                    db.execute("DELETE FROM dispatch_scope WHERE incident_id = ?", (iid,))
                else:
                    cols = list(before)
                    db.execute(f"INSERT OR REPLACE INTO dispatch_scope ({', '.join(cols)}) VALUES "
                               f"({', '.join('?' * len(cols))})", [before[k] for k in cols])
            if sc is not None and full and not sc.full(iid):
                sc._narrowed(iid)                            # what only the full department linked, taken back
        links = [str(x) for x in undo.get("links") or []]
        if links:
            comms = self.cad.comms
            with self.store.tx() as db:
                n = db.execute(f"DELETE FROM radio_links WHERE incident_id = ? AND why = 'page' AND traffic_id IN "
                               f"({','.join('?' * len(links))})", (iid, *links)).rowcount
                for x in links:
                    comms.touch(x)                           # (inside its transaction: comms.py)
                if n:
                    comms.rev += 1

    def _live_feed(self, iid: int) -> bool:
        """The county's event on this incident is still open: a run of it still on the feed's list (no gone_at), not
        closed, not in service. A nested page stays in its card only while it is."""
        best = self._best_feed(iid)
        if best is None:
            return False
        for r in self.store.q("SELECT data, gone_at FROM source_reports WHERE incident_id = ? AND source = ? AND "
                              "merged_into = ''", (iid, best["source"])):
            d = json.loads(r["data"] or "{}")
            if r["gone_at"] is None and not d.get("closed") and (d.get("times") or {}).get("in_service") is None:
                return True
        return False

    def _shown_nested(self, card: dict, m: dict, t: dict) -> bool:
        """The page's card is inside this call's card now: nested there, undecided, the call live and with no page of
        its own (one from another page: this one is a full card again)."""
        return bool(m["nested"] and m["separate_at"] is None and m["merged_at"] is None and card["status"] == "queued"
                    and t["status"] in OPEN and not card.get("assignments") and self._live_feed(t["id"])
                    and not self._full(card["id"])
                    and not self._touched_page(card["id"], card["source_ref"])   # a person worked on it: full
                    and self.store.one("SELECT 1 AS x FROM events WHERE incident_id = ? AND kind IN ('closed', 'reopened') "
                                       "LIMIT 1", (t["id"],)) is None     # ... a call once closed takes nothing back
                    and (m["why"].startswith(SAME_PLACE) or self.store.one(
                        "SELECT 1 AS x FROM source_reports WHERE incident_id = ? AND source = ? LIMIT 1",
                        (t["id"], PAGING)) is None))

    def call_pages(self, ids: list[int]) -> dict[int, list[dict]]:
        """{incident id: its 60 Control pages, oldest first} for those of `ids` that have one (#1271), as the console
        shows them on the call: the clips linked to it (opened by one, or attached or merged into it), and the clips of
        each page card shown inside it as "Same call?" (merge_state's own rule). {at, type, channel, text, opened,
        nested, incident_id (a nested one's own card)}. The words are as heard: the caller scrubs them."""
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        inside: dict[int, int] = {}                          # a nested page's card -> the call it is shown in
        cards = []
        for r in self.store.q(f"SELECT DISTINCT card_id FROM page_merges WHERE nested = 1 AND into_id IN ({marks})",
                              list(ids)):
            try:
                card = self.store.incident(r["card_id"])
                self.merge_state([card])                     # (one at a time: a report that can't be read, its alone)
            except CadError:
                continue
            except Exception as e:  # noqa: BLE001 - that card only
                self.log(f"incident sources: call pages: {errkind(e)}")
                continue
            cards.append(card)
        for c in cards:
            into = (c.get("nested_in") or {}).get("into")
            if into in ids:
                inside[c["id"]] = into
        rows = self.cad.comms.page_rows([*ids, *inside])
        if not rows:
            return {}
        holders = sorted({r["incident_id"] for r in rows})
        marks = ",".join("?" * len(holders))
        heard: dict[str, str] = {}                           # clip -> the kind of call its page said
        first: dict[int, set] = {}                           # call -> the clips of the page that made it
        reported: dict[int, set] = {}                        # event -> the clips its paging reports hold
        made = {r["id"]: r["source_ref"] for r in self.store.q(
            f"SELECT id, source_ref FROM incidents WHERE source = ? AND id IN ({marks})", (PAGE_SOURCE, *holders))}
        for r in self.store.q(f"SELECT incident_id, data FROM source_reports WHERE +source = ? AND incident_id IN "
                              f"({marks}) ORDER BY first_seen", (PAGING, *holders)):
            try:
                d = json.loads(r["data"] or "{}")
                said = str((d.get("f") or {}).get("type") or "") if d.get("type_heard") not in ("", None, "Unknown") else ""
                clips = [str(x) for x in d.get("pages") or ()]
            except (ValueError, TypeError, AttributeError) as e:     # that report only: its clips by their links
                self.log(f"incident sources: call pages: report: {errkind(e)}")
                continue
            for x in clips:
                heard[x] = said or heard.get(x, "")
            reported.setdefault(r["incident_id"], set()).update(clips)
            if made.get(r["incident_id"]) and d.get("ref") == made[r["incident_id"]]:
                first[r["incident_id"]] = set(clips)

        def its_own(r) -> bool:                              # put on it as a page, or by a person, or in its report
            return r["why"] in ("page", "manual") or r["id"] in reported.get(r["incident_id"], ())

        # linked some other way only (the words named its address), on the call or on a card inside it: listed only
        # when it can be told to be this call's page (_loose_page_fits), never when it is another event's page
        loose = {r["id"]: r["start"] for r in rows if not its_own(r)}
        elsewhere: dict[str, set] = {}
        if loose:
            given, timed = json.dumps(list(loose)), json.dumps(list(loose.items()))
            sql = ("SELECT traffic_id AS clip, incident_id FROM radio_links WHERE why = 'page' AND traffic_id IN "
                   "(SELECT value FROM json_each(?)) UNION SELECT j.value, s.incident_id FROM json_each(?) c CROSS "
                   "JOIN source_reports s {index} ON s.source = 'paging' AND s.first_seen BETWEEN "
                   "json_extract(c.value, '$[1]') - ? AND json_extract(c.value, '$[1]') + ? CROSS JOIN "
                   "json_each(CASE WHEN json_valid(s.data) THEN s.data ELSE '{{}}' END, '$.pages') j WHERE "
                   "s.incident_id IS NOT NULL AND j.value = json_extract(c.value, '$[0]')")
            args = (given, timed, PAGE_REPORT_S, PAGE_REPORT_S)
            try:                                             # (only the reports of that clip's own time, by index)
                found = self.store.q(sql.format(index="INDEXED BY source_reports_paged"), args)
            except sqlite3.OperationalError as e:            # no such index: slower, the same answer
                self.log(f"incident sources: call pages: {errkind(e)}")
                found = self.store.q(sql.format(index=""), args)
            for r in found:
                elsewhere.setdefault(str(r["clip"]), set()).add(r["incident_id"])

        own: dict[int, set] = {}                             # incident -> our tones' names on its own pages
        for r in rows:
            if its_own(r):
                own.setdefault(r["incident_id"], set()).update(self._our_tones(r["tones"]))
        holding: dict = {}                                   # what the weighing reads, read once a build

        def listed(r, call: int) -> bool:
            if its_own(r):
                return True
            if elsewhere.get(r["id"], set()) - {call, r["incident_id"]}:
                return False
            try:
                return self._loose_page_fits(r, rows, own.get(r["incident_id"], set()), holding)
            except Exception as e:  # noqa: BLE001 - it can't be told: left out, the others listed
                self.log(f"incident sources: call pages: {errkind(e)}")
                return False

        def rank(r) -> int:                                  # which of two links of one clip is told
            return 1 if r["incident_id"] in inside else 0 if its_own(r) else 2

        out: dict[int, list] = {}
        seen: set = set()
        for r in sorted(rows, key=lambda r: (rank(r), r["start"], r["id"])):
            card = r["incident_id"] if r["incident_id"] in inside else None
            call = inside.get(r["incident_id"], r["incident_id"])
            if (call, r["id"]) in seen or not listed(r, call):
                continue
            seen.add((call, r["id"]))
            out.setdefault(call, []).append({
                "at": r["start"], "type": heard.get(r["id"], ""), "channel": r.get("channel") or "",
                "text": r.get("fixed_text") or r.get("text") or "", "opened": False, "nested": card is not None,
                "incident_id": card, "clip": r["id"]})
        for call, pages in out.items():
            pages.sort(key=lambda p: (p["at"], p["clip"]))
            opener = next((p for p in pages if not p["nested"] and p["clip"] in first.get(call, ())), None)
            if opener is not None:
                opener["opened"] = True
            for p in pages:
                del p["clip"]
        return out

    @staticmethod
    def _our_tones(tones: list[dict]) -> list[str]:
        """The names of our departments a page's tones carry (an earlier page's in the same recording aside)."""
        return sorted({str(n) for t in tones if t.get("ours") and not t.get("other_page") for n in t.get("names") or ()})

    def _loose_page_fits(self, r: dict, rows: list[dict], own: set, holding: dict) -> bool:
        """A page row (comms.page_rows) on an incident by its words alone: is it that incident's page? As paging
        decides it: ours is by the tones only (#80), and another town is another call (_vetoed; the tones' towns:
        _nest_different). Our tones: unless its words say another call. Tones nobody named: only when its words put
        it in the call's own town. No tones: talk, not a page. The voice half of our tones-only page on the incident
        (app.py SPLIT_PAGE_S) is our page. own: our tones' names on the incident's own pages (a repeat with those,
        saying no town, is one of them, wherever the call is). The weighing is kept (_weigh)."""
        iid = r["incident_id"]
        ours = r["page"] == "ours"
        tones = r["tones"]
        if not ours:
            half = next((h for h in rows if h["incident_id"] == iid and h["why"] == "page" and h["page"] == "ours"
                         and h["status"] == "no_voice" and h["channel"] == r["channel"]
                         and 0 <= r["start"] - h["end"] < SPLIT_PAGE_S), None)
            if half is not None:
                ours, tones = True, half["tones"]
            elif r["page"] != "unknown":
                return False
        if None not in holding:                              # (once a build, not a clip: it reads files and Settings)
            self._towns()
            fn = getattr(getattr(self.cad, "settings", None), "places_rev", None)
            holding[None] = env = (self.cad.lists, STREETS, TWINS, TOWNS, fn() if fn is not None else "")
            with self._loose_lock:
                if env != self._loose_env:
                    self._loose.clear()
                    self._loose_env = env
        env = holding[None]
        if iid not in holding:
            best = self._best_feed(iid)
            inc, feed = self.store.incident(iid), (best["data"] if best else "") or "{}"
            holding[iid] = inc, feed, repr((sorted(inc.items()), feed, sorted(own))).encode()
        inc, feed, call = holding[iid]
        text = r.get("fixed_text") or r.get("text") or ""
        names = self._our_tones(tones) if ours else []
        key = (r["id"], iid)
        said = hashlib.blake2b(call + repr((text, ours, names)).encode(), digest_size=16).digest()
        with self._loose_lock:
            kept = self._loose.get(key)
            if kept is not None and kept[0] == said:
                self._loose.move_to_end(key)
                return kept[1]
        fits = self._weigh(inc, json.loads(feed), text, ours, names, own)
        with self._loose_lock:
            if env == self._loose_env:
                self._loose[key] = said, fits
                self._loose.move_to_end(key)
                while len(self._loose) > LOOSE_CACHE:
                    self._loose.popitem(last=False)
        return fits

    def _weigh(self, inc: dict, d: dict, text: str, ours: bool, names: list[str], own: set) -> bool:
        """_loose_page_fits' weighing of one clip's words and tones against one incident and its feed's data."""
        location = parse(text).location or ""
        towns = self.cad._page_towns(SimpleNamespace(tone_departments=names)) if names else ()
        rec = {"lines": [text], "towns": list(towns), "units": [], "f": {}}
        if self._says_another(self._evidence(inc, d, location, rec, cross=False)):
            return False
        ft = _town(str(d.get("location") or "")) or _town(match_address(inc)) or _town(inc["address"] or "")
        said = {*self._said_towns(text, [*towns, *([ft] if ft else [])])[0],
                *([_town(location)] if _town(location) else [])}
        if not ours:
            return bool(ft) and said == {ft}
        mine = {str(t).lower() for t in towns}
        if not (ft and mine and ft not in mine and ft not in said):
            return True
        return not said and bool(own & set(names))       # a town our tones aren't for, unsaid: as the call's own page

    def merge_state(self, incs: list[dict]) -> None:
        """Each page card's merge (decorate): merge_offer {into, ref, address, why} on a queued one the score offered
        it for (the incident still open), merged_into {into, ref} on one a person merged (its undo), apart {into, ref}
        on one taken out of an open call's card that no person has decided about (its "Separate")."""
        self._apart_state(incs)
        self._upgrade_state(incs)
        ids = [i["id"] for i in incs if i.get("source") == PAGE_SOURCE and i.get("status") in ("queued", "dismissed")]
        if not ids:
            return
        by = {i["id"]: i for i in incs}
        rows = []
        for k in range(0, len(ids), 500):
            part = ids[k:k + 500]
            rows += self.store.q(f"SELECT * FROM page_merges WHERE card_id IN ({','.join('?' * len(part))}) "
                                 "ORDER BY offered_at", part)
        for r in rows:
            card = by[r["card_id"]]
            t = by.get(r["into_id"])
            if t is None:
                try:
                    t = self.store.incident(r["into_id"])
                except CadError:
                    continue
            said = r["why"] == "" and r["separate_at"] is not None      # only a record of a Separate: no offer
            if card["status"] == "queued" and r["merged_at"] is None and t["status"] in (*OPEN, "closed") \
                    and "merge_offer" not in card and not said:
                card["merge_offer"] = {"into": t["id"], "ref": _ref(t), "address": t["address"] or "", "why": r["why"],
                                       **({"upgrade": True} if r["why"].startswith("upgrade:") else {}),
                                       **({"closed": t["closed_at"]} if t["status"] == "closed" else {}),
                                       # closed while the card waited: never counted as new (offer_closed)
                                       **({"answered": True} if t["status"] == "closed"
                                          and (t["closed_at"] or 0) >= card["created_at"] else {})}
            if self._shown_nested(card, r, t) or (
                    card["status"] == "queued" and (self.__dict__.get("_joins", {}).get(card["id"]) == t["id"]
                                                     or self._just_joined(card, r))):
                card["nested_in"] = {"into": t["id"], "ref": _ref(t), "address": t["address"] or "", "why": r["why"]}
            elif card["status"] == "dismissed" and r["merged_at"] is not None and r["undone_at"] is None:
                card["merged_into"] = {"into": t["id"], "ref": _ref(t)}

    def offer_closed(self) -> set[int]:
        """The page cards still waiting, untouched, whose offered call ("Same call?") closed after they were made."""
        if not self.store.one("SELECT 1 AS x FROM sqlite_master WHERE name = 'page_merges'"):
            return set()
        return {r["id"] for r in self.store.q(
            "SELECT c.id FROM incidents c JOIN page_merges m ON m.card_id = c.id JOIN incidents t ON t.id = m.into_id "
            "WHERE c.status = 'queued' AND c.source = ? AND m.separate_at IS NULL AND m.merged_at IS NULL AND "
            "m.why != '' AND t.status = 'closed' AND t.closed_at >= c.created_at", (PAGE_SOURCE,))}

    def _upgrade_state(self, incs: list[dict]) -> None:
        """upgraded_by [{card}] on an open call a page's card was put on by itself: its one tap apart (the merge's
        undo)."""
        by = {i["id"]: i for i in incs if i.get("status") in OPEN}
        ids = list(by)
        for k in range(0, len(ids), 500):
            part = ids[k:k + 500]
            for r in self.store.q(f"SELECT card_id, into_id FROM page_merges WHERE into_id IN "
                                  f"({','.join('?' * len(part))}) AND merged_by = ? AND merged_at IS NOT NULL AND "
                                  "undone_at IS NULL ORDER BY merged_at", (*part, UPGRADE_BY)):
                by[r["into_id"]].setdefault("upgraded_by", []).append({"card": r["card_id"]})

    def _just_joined(self, card: dict, m: dict) -> bool:
        """A state being made read this card as queued just before the merge that dismissed it was done: it is still
        inside the call in that state, not for one push a card of its own."""
        if m["separate_at"] is not None or not self._full(card["id"]):
            return False
        try:
            return self.store.incident(card["id"])["status"] == "dismissed"
        except CadError:
            return False

    def _apart_state(self, incs: list[dict]) -> None:
        by = {i["id"]: i for i in incs
              if i.get("source") == PAGE_SOURCE and i.get("status") in OPEN}
        ids = list(by)
        for k in range(0, len(ids), 500):
            part = ids[k:k + 500]
            for r in self.store.q(
                    f"SELECT card_id, into_id FROM page_full f WHERE card_id IN ({','.join('?' * len(part))}) AND "
                    "into_id IS NOT NULL AND why != ? AND NOT EXISTS (SELECT 1 FROM page_merges m WHERE "
                    "m.card_id = f.card_id AND m.separate_at IS NOT NULL)", (*part, pagenest.SEPARATED)):
                if self._has_feed(r["card_id"]):
                    continue
                try:
                    t = self.store.incident(self._kept_as(r["into_id"])[-1])
                except CadError:
                    continue
                if t["status"] in OPEN and t["id"] != r["card_id"]:
                    by[r["card_id"]]["apart"] = {"into": t["id"], "ref": _ref(t)}

    # -- the ticker ----------------------------------------------------------------------------------------------------

    def tick(self, now: float | None = None) -> int:
        """Open incoming notices past their time: expired. How many."""
        now = self.clock() if now is None else now
        with self._lock:
            self._note_acting(now)                       # a flip settling with time (hysteresis) is logged too
            self.settle_nested()
            self._settle_ratings(now)
            if not self.store.q("SELECT 1 FROM incoming WHERE status = 'open' AND until < ? LIMIT 1", (now,)):
                return 0
            with self.store.tx() as db:
                return db.execute("UPDATE incoming SET status = 'expired' WHERE status = 'open' AND until < ?", (now,)).rowcount

    def run(self) -> None:
        self._expire()                                   # at the start: an Until that passed while it was down
        while not self._stop.wait(TICK_S):
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - the ticker never dies
                self.log(f"incident sources: {type(e).__name__}")
            self._expire()
            self._settle()
            self._full_rigs()
            self._quarters()

    def _full_rigs(self) -> None:
        """Full department rigs (sizeup/cad/fulldept.py): no page yet, a restart, a unit gone out of service."""
        auto = getattr(self.cad, "auto", None)
        if auto is not None and self.cad.may_write():
            auto.sweep()

    def _quarters(self) -> None:
        """Rigs of ours back from a call set At quarters (Cad.to_quarters, from the stored rows)."""
        fn = getattr(self.cad, "to_quarters", None)
        if fn is None:
            return
        try:
            fn()
        except FencedWrite:                              # not the leader (any more)
            pass
        except Exception as e:  # noqa: BLE001 - the ticker never dies
            self.log(f"back in quarters: {type(e).__name__}")

    def _settle(self) -> None:
        """Active events with no unit left on them back to pending (Cad.settle_unstaffed, from the stored assignments)."""
        fn = getattr(self.cad, "settle_unstaffed", None)
        if fn is None:
            return
        err = ""
        try:
            fn()
        except FencedWrite:                              # not the leader (any more): the leader's ticker does it
            pass
        except Exception as e:  # noqa: BLE001 - the ticker never dies
            err = errkind(e)[:200]
        if err != getattr(self, "_settle_err", ""):      # once per new error (and once when it works again)
            self.log(f"CAD: back to pending: {err or 'working again'}")
        self._settle_err = err

    def _expire(self) -> None:
        """Notices past their Until closed (Cad.expire_until, from the stored until_at: nothing in memory)."""
        fn = getattr(self.cad, "expire_until", None)
        if fn is None:
            return
        err = ""
        try:
            fn()
        except FencedWrite:                              # not the leader (any more): the leader's ticker does it
            pass
        except Exception as e:  # noqa: BLE001 - the ticker never dies
            err = errkind(e)[:200]
        if err != getattr(self, "_expire_err", ""):      # once per new error (and once when it works again)
            self.log(f"CAD: until expiry: {err or 'working again'}")
        self._expire_err = err

    def start(self, backfill_delay_s: float | None = BACKFILL_DELAY_S) -> Sources:
        """The ticker, and the old addresses' backfill on a thread of its own, backfill_delay_s after this (None: no
        backfill): nothing of it at start."""
        self._thread = threading.Thread(target=self.run, name="incident-sources", daemon=True)
        self._thread.start()
        if backfill_delay_s is not None:
            self._backfill_thread = threading.Thread(target=self.backfill_run, args=(backfill_delay_s,),
                                                     name="address-backfill", daemon=True)
            self._backfill_thread.start()
        return self

    def backfill_run(self, delay_s: float = BACKFILL_DELAY_S, retry_s: float = BACKFILL_RETRY_S) -> None:
        """The backfill's thread: nothing until delay_s after the start (a takeover's start writes nothing of it:
        docs/cloud.md "Writing a migration"), then backfill_addresses in batches, only while this is the leader
        (store.may_write, the hub's fence). A write refused on the way (FencedWrite: the lease ran out) stops it,
        said once; it looks again every retry_s and goes on from the rows still to do once this is the leader again.
        Ends when no row is left, on stop(), or on an error (the addresses stay as they were; the next start goes on)."""
        if self._stop.wait(delay_s):
            return
        waiting = False
        while not self._stop.is_set():
            if self.store.may_write():
                try:
                    self.backfill_addresses(pause=BACKFILL_PAUSE_S)
                    try:
                        self.backfill_points()
                    except FencedWrite:
                        raise
                    except Exception as e:  # noqa: BLE001 - the points stay as they were; the feeds go on
                        self.log(f"incident sources: map point backfill: {type(e).__name__}")
                    return
                except FencedWrite:
                    pass                                     # the lease ran out in this pass: as below
                except Exception as e:  # noqa: BLE001 - the addresses stay as they were; the feeds go on
                    self.log(f"incident sources: address backfill: {type(e).__name__}")
                    return
            elif waiting:
                if self._stop.wait(retry_s):
                    return
                continue
            waiting = True
            self.log("incident sources: address backfill: stopped until this is the leader again")
            if self._stop.wait(retry_s):
                return

    def backfill_points(self) -> int:
        """Open incidents a feed reports on with no map point whose ruling report's location places now (_point: a
        highway's "@" / town / marker-and-exit text the place search read as nothing before): each given that point,
        the address as it is, a timeline line. Never one a person set the location or the pin of, nor one whose
        report is another place than its location (_here). Only where the point is still empty, so a second pass
        places nothing again (the rest still don't place). Only the leader writes (FencedWrite). How many placed."""
        if not self.store.may_write():
            raise FencedWrite("not the leader: map point backfill stopped (nothing written)")
        self._towns()
        rows = self.store.q(
            f"SELECT i.id FROM incidents i WHERE i.lat IS NULL AND i.status IN ({','.join('?' * len(OPEN))}) "
            "AND EXISTS (SELECT 1 FROM source_reports r WHERE r.incident_id = i.id AND r.source != ? AND r.merged_into = '') "
            "AND NOT EXISTS (SELECT 1 FROM manual_edits m WHERE m.incident_id = i.id AND m.field IN ('pin', 'location')) "
            "ORDER BY i.id", (*OPEN, PAGING))
        n = 0
        for row in rows:
            if self._stop.is_set():
                break
            with self._lock:                                 # (a feed's event on it meanwhile: one at a time)
                iid = row["id"]
                inc, rep = self.store.incident(iid), self._best_feed(iid)
                if (inc is None or rep is None or inc["lat"] is not None or inc["status"] not in OPEN
                        or {"pin", "location"} & self.manual(iid)):
                    continue
                d = json.loads(rep["data"] or "{}")
                loc = str(d.get("location") or "").strip()
                if not loc or not self._here(loc, inc):
                    continue
                g = self._point(iid, loc, d, rep["label"])
                if g["lat"] is None:
                    continue
                self.store.update_incident(iid, dict(g, geo_alts=""), operator=rep["label"], log=False)
                with self.store.tx() as db:
                    self.store._event(db, iid, "feed", f"{rep['label']}: map point {g['geo_label']}", at=self.clock())
                n += 1
        if n:
            self.log(f"incident sources: map point backfill: {n} open incident(s) placed from their feed's location")
        return n

    def backfill_addresses(self, pause: float = 0.0) -> int:
        """The addresses a feed or a page wrote before they were stored normalised (address_raw ''), open ones first,
        then closed: each normalised (normal_location; a feed's from its report's text, town token and jurisdiction),
        the old address kept as address_raw, so matching reads exactly what it read before. Never one a person set
        (manual_edits "location", or an incident a person made), nor one whose normal form isn't the same place
        (checked_location). The address is written only when it changes (the address history's trigger fires on it).
        A row that fails is marked done as it is (address_raw = its address: never retried).

        BACKFILL_BATCH rows are read at a time and each row is its own short transaction (the store's lock is never
        held across rows), with pause between batches. A row done is out of the next read (address_raw set), so a
        pass cut short (stop(), a restart, FencedWrite) goes on from the rows still to do, and a second pass finds
        nothing. Only the leader writes: FencedWrite is raised (never swallowed) when this isn't it, before a batch
        or from a row's write. The log says how many, nothing else. How many changed."""
        self._towns()
        n = failed = 0
        seen: set[int] = set()
        moved = self.backfill_key_check()                    # read-only, before a row is touched
        if moved:
            return 0                                         # (said in the log: nothing is normalised over a moved key)
        try:
            while not self._stop.is_set():
                if not self.store.may_write():
                    raise FencedWrite("not the leader: address backfill stopped (nothing written)")
                rows = self.store.q(
                    "SELECT i.* FROM incidents i WHERE i.address_raw = '' AND i.address != '' AND i.source IN (?, ?) "
                    "AND NOT EXISTS (SELECT 1 FROM manual_edits m WHERE m.incident_id = i.id AND m.field = 'location') "
                    f"ORDER BY i.status IN ({','.join('?' * len(OPEN))}) DESC, i.id DESC LIMIT ?",
                    (FEED_SOURCE, PAGE_SOURCE, *OPEN, BACKFILL_BATCH))
                todo = [r for r in rows if r["id"] not in seen]
                if not todo:                                 # none left (or only rows this pass couldn't mark): done
                    break
                for inc in todo:
                    seen.add(inc["id"])
                    old = inc["address"]
                    try:
                        n += self._backfill_one(inc)
                    except FencedWrite:
                        raise
                    except Exception:  # noqa: BLE001 - one bad row never stops the rest, nor every start after
                        failed += 1
                        try:
                            with self.store.tx() as db:
                                db.execute("UPDATE incidents SET address_raw = ? WHERE id = ? AND address = ? AND "
                                           "address_raw = ''", (old, inc["id"], old))
                        except FencedWrite:
                            raise
                        except Exception:  # noqa: BLE001
                            pass
                if len(rows) < BACKFILL_BATCH or (pause and self._stop.wait(pause)):
                    break
        finally:
            if n or failed:
                self.log(f"incident sources: {n} stored addresses normalised"
                         + (f", {failed} left as they were (failed)" if failed else ""))
        return n

    KEYED = (("premise_notes", "premise notes"), ("preplan_points", "pre-plan points"), ("preplan_docs", "pre-plan documents"))

    def backfill_key_check(self) -> int:
        """Read-only, before the backfill writes: how many premise notes, pre-plan points and pre-plan documents are
        stored under the building key of a row still to do whose key would change once it is normalised. The keys are
        made from the form stored before (key_address), so this is 0; it is counted and logged all the same, and the
        backfill does nothing while it isn't. Only rows whose building key something is stored under are looked at."""
        tables = [t for t, _ in self.KEYED
                  if self.store.one("SELECT 1 AS x FROM sqlite_master WHERE type = 'table' AND name = ?", (t,))]
        used: dict[str, int] = {}
        for t in tables:
            for r in self.store.q(f"SELECT bldg_key AS k, count(*) AS n FROM {t} WHERE bldg_key != '' GROUP BY bldg_key"):
                used[r["k"]] = used.get(r["k"], 0) + r["n"]
        moved, rows_seen = set(), 0
        keys = list(used)
        for i in range(0, len(keys), 400):
            part = keys[i:i + 400]
            for inc in self.store.q(
                    "SELECT i.* FROM incidents i WHERE i.address_raw = '' AND i.address != '' AND i.source IN (?, ?) "
                    "AND NOT EXISTS (SELECT 1 FROM manual_edits m WHERE m.incident_id = i.id AND m.field = 'location') "
                    f"AND i.bldg_key IN ({','.join('?' * len(part))})", (FEED_SOURCE, PAGE_SOURCE, *part)):
                rows_seen += 1
                fed = inc["source"] == FEED_SOURCE or self.feed_address(inc["id"], inc["address"])
                after = {**inc, "address_raw": inc["address"]}
                if key_address(after, fed) == inc["address"]:
                    continue                                 # the same input: the same key
                was, now = self.cad.addrs.key_of(inc), self.cad.addrs.key_of(after, fed=fed)
                if (was.addr_key, was.bldg_key) != (now.addr_key, now.bldg_key):
                    moved.add(inc["bldg_key"])
        count = sum(used[k] for k in moved)
        self.log(f"incident sources: address backfill: {count} premise notes / pre-plan rows whose address key would "
                 f"change ({rows_seen} keyed rows checked)" + ("; nothing normalised" if count else ""))
        return count

    def _backfill_one(self, inc: dict) -> bool:
        """One old row (backfill_addresses): True when its address changed."""
        old = inc["address"]
        fed = inc["source"] == FEED_SOURCE or self.feed_address(inc["id"], old)
        if fed:
            r = self._best_feed(inc["id"])
            d = json.loads(r["data"] or "{}") if r else {}
            text = (d.get("location") or "").strip()
            new = self.normal(text if text and same_place(text, old) else old, d, inc["geo_label"])
        else:
            rep = self.store.one("SELECT data FROM source_reports WHERE incident_id = ? AND source = ?", (inc["id"], PAGING))
            towns = (json.loads(rep["data"] or "{}").get("towns") or []) if rep else []
            sure = inc["lat"] is not None and not inc["geo_alts"]
            new = normal_location(old, geo_label=inc["geo_label"] if sure else "", within=towns, guess=sure)
        if not new or not (same_place(old, new) or (place_key(old) is None and place_key(new) is None)):
            new = old                                        # not sure it is the same place: as it was
        with self.store.tx() as db:
            if new != old:
                cur = db.execute("UPDATE incidents SET address = ?, address_raw = ? WHERE id = ? AND address = ? AND "
                                 "address_raw = ''", (new, old, inc["id"], old))
            else:                                            # as it was: marked done, the address left alone
                cur = db.execute("UPDATE incidents SET address_raw = ? WHERE id = ? AND address = ? AND "
                                       "address_raw = ''", (old, inc["id"], old))
            if fed and cur.rowcount:
                db.execute("INSERT OR IGNORE INTO feed_addresses (incident_id, address) VALUES (?, ?)", (inc["id"], new))
        return bool(cur.rowcount) and new != old

    def stop(self, wait_s: float = 0.0) -> None:
        """The ticker ends after its tick, the address backfill after its row; wait_s: each joined for up to that long
        (Cad.shutdown, before the store closes)."""
        self._stop.set()
        for t in (self._thread, self._backfill_thread):
            if wait_s and t is not None and t is not threading.current_thread():
                t.join(wait_s)

    def poke(self, reason: str) -> None:
        """Paging tones, a radio pre-alert, an airport alert: the adapters poll now (never raises). Not the phone ring."""
        if self.trigger is None:
            return
        try:
            self.trigger(reason)
        except Exception as e:  # noqa: BLE001
            self.log(f"incident sources: poll now ({reason}): {type(e).__name__}")

    def decorate(self, incs: list[dict]) -> list[dict]:
        """Each incident a feed has: incident["feed"] = {label, event_id, jurisdiction, run_numbers, group_units, use}
        from its best-ranked feed (None without one); use: the fields a person set that the feed says otherwise
        ({"type": "...", "location": "..."}: the incident view's "Use <feed>'s <field>")."""
        self._towns()
        ids = [i["id"] for i in incs]
        best: dict[int, dict] = {}
        runs: dict[tuple, list] = {}                         # (incident, source) -> each report's run numbers
        hand: dict[int, set] = {}
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            marks = ",".join("?" * len(part))
            for r in self.store.q(f"SELECT incident_id, source, ref, rank, label, data, merged_into FROM source_reports "
                                  f"WHERE source != ? AND incident_id IN ({marks}) ORDER BY rank, first_seen", (PAGING, *part)):
                x = (json.loads(r["data"] or "{}").get("extra") or {}).get("run_numbers")
                if isinstance(x, dict):
                    runs.setdefault((r["incident_id"], r["source"]), []).append(x)
                if not r["merged_into"]:
                    best.setdefault(r["incident_id"], r)
            for r in self.store.q(f"SELECT incident_id, field FROM manual_edits WHERE incident_id IN ({marks})", part):
                hand.setdefault(r["incident_id"], set()).add(r["field"])
        done = self._done_cards()
        for inc in incs:
            if inc["id"] in done:                            # "County closed 14:32" on its card
                inc["county_closed"] = done[inc["id"]]
            r = best.get(inc["id"])
            if r is None:
                inc["feed"] = None
                continue
            d = json.loads(r["data"] or "{}")
            x = d.get("extra") or {}
            use = {}
            h = hand.get(inc["id"], set())
            if "type" in h and d.get("type"):
                typ, sub, _ = self.feed_type(d, r["label"])
                if typ and (typ, sub) != (inc["type"], inc["subtype"]):
                    use["type"] = d["type"]
            loc = (d.get("location") or "").strip()
            if "location" in h and loc and not same_place(loc, match_address(inc)):
                use["location"] = self.normal(loc, d)        # shown (the button's hover): as it would be stored
            inc["feed"] = {"label": r["label"], "event_id": feed_event_number(r["ref"], d) or r["ref"],
                           **{k: x[k] for k in EXTRA_SHOWN if k in x}, "use": use}
            every = runs.get((inc["id"], r["source"])) or []
            if len(every) > 1:                               # a re-dispatch: every run of the event, the earlier first
                both: dict[str, list] = {}
                for rn in every:
                    for g, n in rn.items():
                        if n and str(n) not in both.setdefault(str(g), []):
                            both[str(g)].append(str(n))
                inc["feed"]["run_numbers"] = {g: (v[0] if len(v) == 1 else v) for g, v in both.items() if v}
        self.merge_state(incs)                               # a page card's "Merge into #N" and its undo
        self._rating_state(incs)
        return incs

    # -- pre-alerts: possible incoming ------------------------------------------------------------------------------------

    def consider_radio(self, tid: str) -> dict | None:
        """A transcript on the 60 Control feed's talkgroups (or a paging channel's voice): a possible-incoming notice
        when it is worth one (the module doc, "incoming")."""
        t = self.store.one("SELECT * FROM radio_traffic WHERE id = ?", (tid,))
        if not t or not (t["text"] or "").strip():
            return None
        from sizeup import sourcekeys
        if sourcekeys.is_context(t):                 # another P25 system's (#409): never a possible-incoming of ours
            return None
        feed = self.cad.feed
        feed._refresh()
        if t["talkgroup"] not in feed.cfg.talkgroups and not (t["talkgroup"] is None and t["channel"] in feed.paging):
            return None
        from sizeup.cad.comms import page_kind
        try:
            tones = json.loads(t["tones"] or "[]")
        except (TypeError, ValueError):
            tones = []
        page = bool(page_kind(tones, t["channel"] or "", feed.paging))
        why = feed.matcher.match(t["text"], short=not page)       # a page: by its tones, never "PC ..." (PC Rye EMS's)
        ann = INCOMING.search(t["text"])
        if ann and t["talkgroup"] is not None:                    # 60 Control announcing: no name of ours needed
            if not why and (not TO_COME.search(t["text"]) or feed.matcher.another_department(t["text"])):
                return None
        elif not why:
            return None
        if not ann:                                          # plain "calling us"; an announced page is always kept
            if not t["dispatcher"]:
                return None
            if t["call_id"] and t["turn"] is not None and self.store.one(
                    "SELECT 1 AS x FROM radio_traffic WHERE call_id = ? AND turn < ? LIMIT 1", (t["call_id"], t["turn"])):
                return None                                  # dispatch answering, not opening the call
            if t["talkgroup"] is None:                       # a paging channel
                busy = {r["name"] for r in self.store.q(
                    "SELECT u.name FROM assignments a JOIN units u ON u.id = a.unit_id JOIN incidents i ON i.id = "
                    f"a.incident_id WHERE a.cleared_at IS NULL AND i.status IN ('pending', 'active') AND NOT {assumed('a')}")}
                if why in busy:
                    return None                              # a unit already on a call: traffic about it
            else:                                            # 60 Control's talkgroups (#1624)
                why = "" if RELEASE.search(t["text"]) else feed.matcher.calls_dept(t["text"])
                if not why or any(not self.store.notice(r["id"]) for r in self.store.q(
                        "SELECT id FROM incidents WHERE status IN ('pending', 'active') AND created_at >= ?",
                        (t["start"] - CALL_OPEN_S,))):
                    return None                              # not to the department, or said during a call of ours
        said = t["text"].strip()
        text = ("" if ann else f"Calling {why}: ") + (said if len(said) <= 140 else said[:139] + "…")
        with self.store.tx() as db:
            db.execute("DELETE FROM incoming WHERE at < ?", (t["start"] - KEEP_EVENTS_S,))     # (as the events)
            cur = db.execute("INSERT OR IGNORE INTO incoming (ref, at, kind, source, text, until) VALUES (?, ?, 'radio', ?, ?, ?)",
                             (tid, t["start"], t["channel"], text, t["start"] + INCOMING_S))
        if cur.rowcount:
            self.log(f"incident sources: possible incoming ({t['channel']}): {tid}")     # (never the words)
            self.poke("radio pre-alert")
        return self.store.one("SELECT * FROM incoming WHERE ref = ?", (tid,))

    def created(self, inc: dict) -> None:
        """An incident was made (any way): the open notices before it are answered."""
        with self.store.tx() as db:
            db.execute("UPDATE incoming SET status = 'matched', incident_id = ? WHERE status = 'open' AND at >= ? AND at <= ?",
                       (inc["id"], inc["created_at"] - INCOMING_S, inc["created_at"] + 5))

    def incoming(self, now: float | None = None) -> list[dict]:
        """The possible-incoming notices now, newest first (radio pre-alerts)."""
        now = self.clock() if now is None else now
        return [{"kind": "radio", "id": f"r{r['id']}", "at": r["at"], "source": r["source"], "text": r["text"]}
                for r in self.store.q("SELECT * FROM incoming WHERE status = 'open' AND until >= ? ORDER BY at DESC", (now,))]

    # -- what the console and Settings > Station > Health show --------------------------------------------------------------------

    def state(self, now: float | None = None) -> dict:
        """The CAD state push: the tiers in short, the acting primary, the possible-incoming notices."""
        now = self.clock() if now is None else now
        tiers = self.tiers(now)
        acting = next((t for t in tiers if t["acting"]), None)
        return {"tiers": [dict({k: t[k] for k in ("source", "label", "rank", "state", "reason", "acting")},
                               ok_s=None if t["ok_at"] is None or (t["state"] == "ok" and t["settled"])
                               else max(0, round(now - t["ok_at"]))) for t in tiers],
                "acting": acting["label"] if acting else "", "feeds": sum(1 for t in tiers if t["source"] != PAGING),
                "incoming": self.incoming(now)}

    def panel(self, now: float | None = None) -> dict:
        """Settings > Station > Health: the tiers, and per incident each source's first-seen time and its lead over paging."""
        now = self.clock() if now is None else now
        rows = self.store.q("SELECT r.incident_id, r.source, r.label, MIN(r.first_seen) AS first, MAX(r.gone_at) AS gone, "
                            "i.number, i.address, i.status, i.created_at FROM source_reports r JOIN incidents i "
                            "ON i.id = r.incident_id GROUP BY r.incident_id, r.source ORDER BY i.created_at DESC")
        by: dict[int, dict] = {}
        for r in rows:
            e = by.setdefault(r["incident_id"], {"id": r["incident_id"], "number": r["number"], "address": r["address"],
                                                 "created_at": r["created_at"], "seen": []})
            e["seen"].append({"source": r["source"], "label": r["label"], "first_seen": r["first"],
                              "gone_at": r["gone"] if r["status"] in OPEN else None})   # open here, the feed no longer lists it
        leads: dict[str, list[float]] = {}
        for e in by.values():
            e["seen"].sort(key=lambda s: s["first_seen"])
            page = next((s["first_seen"] for s in e["seen"] if s["source"] == PAGING), None)
            for s in e["seen"]:
                s["lead_s"] = None if page is None or s["source"] == PAGING else round(page - s["first_seen"], 1)
                if s["lead_s"] is not None:
                    leads.setdefault(s["label"], []).append(s["lead_s"])
        incs = list(by.values())[:PANEL_MAX]
        return {"tiers": self.tiers(now), "stale_s": REPORT_STALE_S, "incidents": incs,
                "lead": [{"label": k, "n": len(v), "median_s": round(median(v), 1), "min_s": min(v), "max_s": max(v)}
                         for k, v in sorted(leads.items())]}
