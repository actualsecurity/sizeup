"""CAD store: PCFD's own events, units, run cards and dispatch log in one SQLite file.

    state/cad.sqlite        (not under captures/: the janitor there deletes old files)
      units         the two status boards (codes from data/cad_lists.json: E60, L31, 2398, 77A1...)
      incidents     the sheet's events, numbered YY-NNNNNN (26-000001) per local year:
                      queued    from a 60 Control page, waiting to be accepted (no number yet)
                      pending   accepted / entered, no units yet
                      active    units on it
                      closed    with a DISPOSITION;  dismissed: a queued page nobody took
                    a call, emergency or not: PENDING EVENTS -> ACTIVE EVENTS (run card, dispatch);
                    a notice (Lists.is_notice: emergency = 0 and marked so; notifications:
                    logged and tracked until closed, units attached but never dispatched)
      assignments   unit x incident, with dispatched / en route / on scene / cleared times
      run_cards     TYPE or TYPE/SUBTYPE -> ordered slots ("3 x engine", "2398")
      events        the chronology (and unit status changes with no incident)
      unit_history  every unit status change: old -> new, event, operator, why (out of service)
      oos_notices   automation refused on an out-of-service unit (sizeup/cad/oos.py: the gate, _oos_gated, is here)
      dispatches    what was (or, transmit off, would have been) sent, with its audio
      radios        radio ID -> rig (sizeup/cad/radios.py)
      settings_audit every change made in Settings (who, section, key, old -> new)
      radio_traffic every transcribed transmission, radio_links: which events it belongs to
                    (sizeup/cad/comms.py), radio_link_exclusions: auto links a person took off
      meta          small settings (the radio seed version)
      settings_overrides  the Settings page's edits, laid over data/cad_lists.json (sizeup/cad/settings.py)
      operators           the people at the console; on the hub behind Cloudflare Access, keyed by the
                          email they signed in with (sizeup/cloud/access.py, Settings._person); when each
                          was last seen and from where (last_seen / last_ip / last_ua)
      user_activity       each signed-in person's history on the hub: sign-ins, writes, refusals, kept
                          90 days (sizeup/cad/activity.py)
      addr_queue, here_rev, fts_incidents, fts_events, fts_radio(_queue)
                          address history and search (#403, sizeup/cad/history.py): incidents' address / building keys
                          (addr_key, bldg_key, addr_street, addr_how, addr_label), the FTS5 index; made on open there
      premise_notes, premise_acks   notes on a building, shown on every call there (#403, sizeup/cad/premise.py)
      preplan_points      a building's features at exact points (Knox box, FDC ...), on the map of every call there
                          (#456, sizeup/cad/preplan.py; made there)
      prealerts          phone pre-alerts from Tapout's ntfy feed and how each ended (sizeup/prealert.py,
                          made there; its events: kind 'prealert', in the event log, not the unit log)

The lists (types, subtypes, dispositions, unit statuses and what each one means) come from
sizeup/cad/lists.py. One connection, one lock: the web server is threaded and SQLite writes are
short. The schema version is PRAGMA user_version; _migrate() brings an older file up in place.
"""

from __future__ import annotations

import functools
import inspect
import json
import re
import sqlite3
import threading
import time
import weakref
from datetime import datetime
from pathlib import Path

from sizeup import tz
from sizeup.addrunit import shown as shown_address
from sizeup.cad import lists as lists_mod
from sizeup.cad import oos as oos_mod
from sizeup.cad import prefs as prefs_mod
from sizeup.cad import offcall
from sizeup.cad import radios as radios_mod
from sizeup.cad import reminders as reminders_mod
from sizeup.cad import worse as worse_mod
from sizeup.cad.lists import Lists
from sizeup.fence import FencedWrite, GuardedConnection, refuse

TZ = tz.TZ                  # America/New_York: the console's time zone (sizeup/tz.py)
# "Name <email>" when the operator signed in through Cloudflare Access (sizeup/cloud/access.py).
OPERATOR_MAX = 320
SCHEMA_VERSION = 10        # 6-9 unused (other branches); v10: the department's own codes

OPEN = ("queued", "pending", "active")
CALL_LIVE_S = 12 * 3600.0     # open_calls(): an open call nobody touched this long holds no station update
CARD_LIVE_S = 1800.0          # ... nor does a card nobody accepted, after this long
CALL_AUTO_S = 24 * 3600.0     # ... nor do automatic lines alone keep one longer than this after it was accepted
CALL_CHANGES = ("created", "accepted", "reopened", "dispatch", "status", "note", "remarks", "edit", "tones", "attach",
                "auto", "feed", "radio",
                "alarm")      # the timeline lines that are a change to a call (not "system", not "prealert")
# The queue's Closed section: closed or dismissed in the last CLOSED_HOURS, the newest CLOSED_MAX of them (a day
# here is well under that; the cap also bounds the radio links the state fetches for them, comms.for_incidents).
CLOSED_HOURS = 24
CLOSED_MAX = 40
# A notice's Until enforced (Store.expire_until): closed with this disposition, by this operator.
EXPIRED = "EXPIRED"
UNTIL_OPERATOR = "Until"
UNTIL_GRACE_S = 60.0       # an Until this far in the past still taken (the minute typed is the current one)
UNTIL_OPEN = "until_at IS NOT NULL AND status IN ('pending', 'active')"    # incidents_until_open's WHERE, and the look's
# An active event with no unit left on it goes back to pending (Store.settle_unstaffed, the incident sources' ticker):
# SETTLE_S after its last unit cleared, so a unit cleared and put back at once (moved, a mistaken click, automation's
# clear-then-assign) never flaps it. Its received time and elapsed clock stay (created_at is never touched).
SETTLE_S = 30.0            # (a person taking the wrong unit off, then putting the right one on, takes this long)
UNSTAFFED = "Event status: pending (no units)"
UNSTAFFED_NE = "Event status: open (no units)"   # a notice: "Open" on the boards
# A timeline line's label (events.label): recorded while the event was closed, or by a quiet edit (Edit with
# quiet: true): the record put right, not a live change (muted on the timeline, never "New" in the comments box)
AFTER_CLOSE, QUIET_EDIT = "after close", "quiet edit"
LIVE_KINDS = ("closed", "dismissed", "reopened", "alarm")     # never labelled: the close itself, a reopen, an emergency
SOURCES = ("manual", "60 Control page", "CAD feed", "60 Control radio")    # CAD feed: an external incident source (#297);
# 60 Control radio: an airport alert level declared on the fire radio (#369, sizeup/airport_watch.py)
ON_TIMES = {"dispatched": "dispatched_at", "enroute": "enroute_at", "onscene": "onscene_at"}
# A page card or a feed's duplicate folded into another incident: written in the same transaction as the card's
# dismissal or the duplicate's close, taken off by a reopen. Read by the app's alerts (sizeup/push/sources.py), which
# must never tell a phone "Cancelled" for a call that goes on elsewhere; nothing on the console reads it.
MERGE_SCHEMA = ("CREATE TABLE IF NOT EXISTS incident_merges (incident_id INTEGER PRIMARY KEY, into_id INTEGER NOT NULL, "
                "at REAL NOT NULL)")

# When an open event became an emergency by an edit (a person's, a feed's), written in the edit's transaction. Read by
# the app's alerts: the upgrade counts from then, however old the event.
UPGRADE_SCHEMA = "CREATE TABLE IF NOT EXISTS incident_upgrades (incident_id INTEGER PRIMARY KEY, at REAL NOT NULL)"

# An emergency page that landed on an open non-emergency event (joined, swept or merged into it): the event keeps its
# own type; the app's alerts treat it as an emergency from then, saying the page's type. Read by push alone.
PAGE_EMERGENCY_SCHEMA = ("CREATE TABLE IF NOT EXISTS incident_page_emergencies (incident_id INTEGER PRIMARY KEY, "
                         "at REAL NOT NULL, type TEXT NOT NULL DEFAULT '', subtype TEXT NOT NULL DEFAULT '')")
# An event a unit of ours was put on while it was a call (dispatched, or added responding / on location): its Until
# never closes it, whatever it is made later (a unit attached to a notice writes no row).
WORKED_SCHEMA = "CREATE TABLE IF NOT EXISTS incident_worked (incident_id INTEGER PRIMARY KEY)"
QUIET_OPEN = "t.emergency = 0 AND t.status IN ('queued', 'pending', 'active')"
# what the alerts' look reads by time (sizeup/push/sources.py): indexed, it runs every second under the CAD's lock
PUSH_INDEXES = ("CREATE INDEX IF NOT EXISTS incidents_created ON incidents(created_at)",
                "CREATE INDEX IF NOT EXISTS incident_upgrades_at ON incident_upgrades(at)",
                "CREATE INDEX IF NOT EXISTS incident_page_emergencies_at ON incident_page_emergencies(at)")
PLACEHOLDER_SCHEMA = """CREATE TABLE IF NOT EXISTS placeholder_releases (
    id INTEGER PRIMARY KEY, incident_id INTEGER NOT NULL, placeholder_id INTEGER NOT NULL, assignment_id INTEGER NOT NULL,
    by_unit_id INTEGER NOT NULL, at REAL NOT NULL, restored_at REAL)"""
# A source's service changed (settings radio_services): its recent rows still to re-tag, written with the setting and
# taken off when the re-tag is done (Cad.retag_services); a start of the CAD of record runs what is left
RETAG_SCHEMA = """CREATE TABLE IF NOT EXISTS radio_retag_pending (
    key TEXT PRIMARY KEY, at REAL NOT NULL, operator TEXT NOT NULL DEFAULT '')"""

# Rigs put on a call only by the full department rule (sizeup/cad/fulldept.py). One is "assumed" while nothing says it
# went: no en route / on location time, and no status, person, county listing or page naming it since (firm_at). An
# assumed rig shows as dispatched, but it is not committed: alerts, radio links, rig sharing and reports leave it out
# (assumed()). off: why it came off while assumed (swap | scope | moved); '' for anything else.
FULL_SCHEMA = ("CREATE TABLE IF NOT EXISTS full_rigs (assignment_id INTEGER PRIMARY KEY, prev TEXT NOT NULL DEFAULT '', "
               "added_at REAL NOT NULL, firm_at REAL, off TEXT NOT NULL DEFAULT '', "
               "prev_at REAL, taken_at REAL)")    # prev's own time; when the rule took it off (no unit report: rigs.py)
FULL_INDEX = "CREATE INDEX IF NOT EXISTS full_rigs_taken ON full_rigs(taken_at) WHERE taken_at IS NOT NULL"
# (rigs a person put on a call: the rule never adds its set to one)
HAND_SCHEMA = "CREATE TABLE IF NOT EXISTS hand_rigs (assignment_id INTEGER PRIMARY KEY)"
# (an assignment's id may be used again after a delete: its mark goes with it)
FULL_TRIGGER = ("CREATE TRIGGER IF NOT EXISTS full_rigs_gone AFTER DELETE ON assignments BEGIN "
                "DELETE FROM full_rigs WHERE assignment_id = old.id; "
                "DELETE FROM hand_rigs WHERE assignment_id = old.id; END")


# A rig moved from one call to another whose answers are to follow it (note_move, sizeup/follow.py)
MOVES_SCHEMA = ("CREATE TABLE IF NOT EXISTS rig_moves (unit INTEGER NOT NULL, was INTEGER NOT NULL, into_id INTEGER NOT "
                "NULL, at REAL NOT NULL, PRIMARY KEY (unit, was))")

# A unit the app put on a call by a chief's own answer (sizeup/chiefcars.py, docs/mobile-api.md section 10.3). It is
# "app-only" while nothing else has said it is on the call: confirmed_at is set, once, by exactly what makes an assumed
# rig firm (Store._firm) and by the person's own word that they are in it. The row stays after the unit is released.
APP_SCHEMA = ("CREATE TABLE IF NOT EXISTS app_units (assignment_id INTEGER PRIMARY KEY, person TEXT NOT NULL, "
              "seq INTEGER NOT NULL, added_at REAL NOT NULL, confirmed_at REAL)")
# (a full department rig one person's word made firm: assumed again if that word is taken back before anyone else's)
FIRMED_SCHEMA = "CREATE TABLE IF NOT EXISTS app_firmed (assignment_id INTEGER PRIMARY KEY, prev TEXT NOT NULL)"
FIRMED_TRIGGER = ("CREATE TRIGGER IF NOT EXISTS app_firmed_gone AFTER DELETE ON assignments BEGIN "
                  "DELETE FROM app_firmed WHERE assignment_id = old.id; END")
APP_TRIGGER = ("CREATE TRIGGER IF NOT EXISTS app_units_gone AFTER DELETE ON assignments BEGIN "
               "DELETE FROM app_units WHERE assignment_id = old.id; END")


# (a row the app itself took off while only it had put it on: it never was on that call, for automation)
LEFT_SCHEMA = "CREATE TABLE IF NOT EXISTS app_left (assignment_id INTEGER PRIMARY KEY)"
LEFT_TRIGGER = ("CREATE TRIGGER IF NOT EXISTS app_left_gone AFTER DELETE ON assignments BEGIN "
                "DELETE FROM app_left WHERE assignment_id = old.id; END")

# On scene taken from a rig's further exchange (talking.py). marked 1: shown unconfirmed
# ... and Responding from a rig's talk (talking.py): once per assignment. marked 1: shown unconfirmed
TALKING_SCHEMA = ("CREATE TABLE IF NOT EXISTS auto_talking (assignment_id INTEGER PRIMARY KEY, incident_id INTEGER NOT "
                  "NULL, unit_id INTEGER NOT NULL, step_id INTEGER, traffic_id TEXT NOT NULL, prev TEXT NOT NULL DEFAULT "
                  "'', prev_at REAL, marked INTEGER NOT NULL DEFAULT 0)")
ONSCENE_SCHEMA = ("CREATE TABLE IF NOT EXISTS auto_onscene (assignment_id INTEGER PRIMARY KEY, incident_id INTEGER NOT "
                  "NULL, unit_id INTEGER NOT NULL, step_id INTEGER, traffic_id TEXT NOT NULL, prev TEXT NOT NULL DEFAULT "
                  "'', prev_at REAL, marked INTEGER NOT NULL DEFAULT 0)")
ONSCENE_TRIGGER = ("CREATE TRIGGER IF NOT EXISTS auto_onscene_gone AFTER DELETE ON assignments BEGIN "
                   "DELETE FROM auto_onscene WHERE assignment_id = old.id; END")
# (the operator of the app's own writes ends with one of these: the answer's, and "Not in the rig" undoing a step)
APP_OPS = ("\u00b7 app answer", "\u00b7 app")


def app_left(a: str = "a") -> str:
    """SQL: the assignments row `a` is one the app put on and took off again, nothing else ever saying it was there."""
    return f"EXISTS (SELECT 1 FROM app_left WHERE assignment_id = {a}.id)"


def app_only(a: str = "a") -> str:
    """SQL: the assignments row `a` is one only the app has put on. (No en route or on location time, as assumed():
    a hub without this code, after a rollback, may have moved the unit since.)"""
    return (f"({a}.enroute_at IS NULL AND {a}.onscene_at IS NULL AND EXISTS (SELECT 1 FROM app_units WHERE "
            f"assignment_id = {a}.id AND confirmed_at IS NULL))")


def scene_unsure(a: str = "a") -> str:
    """SQL: the assignments row `a` is On scene on the radio's sound alone (talking.py): asked about, not kept, and no
    first-on-scene time."""
    return f"(EXISTS (SELECT 1 FROM auto_onscene WHERE assignment_id = {a}.id AND marked = 1))"


def live_guess(t: str = "t", s: str = "s", u: str = "u", a: str = "a") -> str:
    """SQL: the status a rig has is still only worked out (talking.py): marked on the row `t` (auto_talking or
    auto_onscene), its step `s` (auto_steps) not undone and still the status of the unit `u`, the assignment `a` open.
    The one rule: the rows the console and the app are sent (guessed()) and Talking._live() both use it."""
    return f"{t}.marked = 1 AND {s}.undone_at IS NULL AND {u}.status = {s}.status AND {a}.cleared_at IS NULL"


def guessed(a: str = "a", u: str = "u") -> str:
    """SQL: live_guess() of either table, for the assignments row `a` of the unit `u`."""
    return "(" + " OR ".join(f"EXISTS (SELECT 1 FROM {table} g JOIN auto_steps gs ON gs.id = g.step_id WHERE "
                             f"g.assignment_id = {a}.id AND {live_guess('g', 'gs', u, a)})"
                             for table in ("auto_talking", "auto_onscene")) + ")"


def assumed(a: str = "a") -> str:
    """SQL: the assignments row `a` is a full department rig nothing says went."""
    return (f"({a}.enroute_at IS NULL AND {a}.onscene_at IS NULL AND EXISTS "      # (a lookup by id: flat as rows pile up)
            f"(SELECT 1 FROM full_rigs WHERE assignment_id = {a}.id AND firm_at IS NULL))")


SCHEMA = """
CREATE TABLE units (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,            -- the board code: "E60", "2398", "77A1", "CONED-G"
  kind TEXT NOT NULL,                   -- engine | ladder | tower | rescue | ... (cad_lists.json unit_kinds)
  station TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL,                 -- one of cad_lists.json unit_statuses
  status_at REAL NOT NULL,
  out_of_service TEXT NOT NULL DEFAULT '',   -- why, while out of service
  spare INTEGER NOT NULL DEFAULT 0,
  notes TEXT NOT NULL DEFAULT '',
  sort INTEGER NOT NULL DEFAULT 0,      -- board order: recommendation picks in this order
  spoken TEXT NOT NULL DEFAULT '',      -- as the dispatch voice says it: "Engine 60", "23 98"
  title TEXT NOT NULL DEFAULT '',       -- "Duty Officer"
  board TEXT NOT NULL DEFAULT '',       -- main | other ('' = no longer on a board)
  department TEXT NOT NULL DEFAULT '',
  mutual_aid INTEGER NOT NULL DEFAULT 0 -- another department's (not joint response): never picked by kind
);
CREATE TABLE incidents (
  id INTEGER PRIMARY KEY,
  number TEXT UNIQUE,                   -- 26-000001; NULL while queued (dismissed pages never get one)
  type TEXT NOT NULL DEFAULT '',        -- EVENT TYPE ('' only while queued and the page didn't say)
  subtype TEXT NOT NULL DEFAULT '',     -- EVENT SUBTYPE
  type_note TEXT NOT NULL DEFAULT '',   -- why the type/subtype is blank or unsure (from a page)
  emergency INTEGER NOT NULL DEFAULT 1, -- 0: non-emergency (a call, or a notice: Lists.is_notice)
  received_via TEXT NOT NULL DEFAULT '',   -- PHONE | WALK-IN | RADIO | 60 CONTROL | ... (cad_lists.json)
  until_at REAL,                        -- a closure / hydrant out of service: until when (optional)
  priority INTEGER,
  address TEXT NOT NULL DEFAULT '',     -- LOCATION, as shown: "40 Example Rd @ Sample Market" for a named place (#204)
  place TEXT NOT NULL DEFAULT '',       -- the named place picked ("Sample Market"), '' for a plain address
  place_address TEXT NOT NULL DEFAULT '',   -- that place's street address ("40 Example Rd"), '' when the data has none
  cross_street TEXT NOT NULL DEFAULT '',
  location_qualifier TEXT NOT NULL DEFAULT '',  -- where at the location: a location_qualifiers code ("IFO"), shown before
                                        -- the address ("IFO 12 Sample St"); never the point (that is the address's)
  lat REAL, lon REAL, geo_label TEXT NOT NULL DEFAULT '',
  geo_alts TEXT NOT NULL DEFAULT '',    -- a page's location not confirmed (#176): JSON [{label, lat, lon, town, confidence, why}] to pick from
  address_raw TEXT NOT NULL DEFAULT '', -- the text a feed or page gave that address was made from (sources.normal_location):
                                        -- what matching reads (sources.match_address); '' when a person set the address
  address_alert TEXT NOT NULL DEFAULT '',  -- what an alert (ntfy pre-alert, the console's voice) may say of a feed's
                                        -- location: built only from what parsed (sources.alert_location); '' = none
  unit TEXT NOT NULL DEFAULT '',        -- apartment / suite at the address, normalised ("Apt 3B", sizeup/addrunit.py); never
                                        -- part of address (that alone is geocoded, keyed and matched); '' = none
  caller_name TEXT NOT NULL DEFAULT '', -- NAME
  caller_address TEXT NOT NULL DEFAULT '',   -- ADDRESS (the caller's)
  phone TEXT NOT NULL DEFAULT '',
  remarks TEXT NOT NULL DEFAULT '',
  disposition TEXT NOT NULL DEFAULT '',
  -- an Airport event (#105): what the tower passes (FAA AC 150/5200-31C); '' / NULL on any other event
  acft_type TEXT NOT NULL DEFAULT '',   -- "Boeing 737"
  acft_nature TEXT NOT NULL DEFAULT '', -- "unsafe gear"
  acft_eta INTEGER,                     -- minutes out
  acft_runway TEXT NOT NULL DEFAULT '', -- 16 | 34 | 11 | 29
  acft_souls INTEGER,                   -- souls on board
  acft_level INTEGER,                   -- the Westchester Level 1-5 (from the souls, or as said)
  acft_fuel TEXT NOT NULL DEFAULT '',   -- "12,000 lb"
  acft_cargo TEXT NOT NULL DEFAULT '',  -- dangerous goods: "none", "lithium batteries"
  map_layers TEXT NOT NULL DEFAULT '',  -- this event's map layer set (#111): JSON {layer: on}, '' = the viewer's default
  source TEXT NOT NULL,                 -- manual | 60 Control page | CAD feed | 60 Control radio
  source_ref TEXT UNIQUE,               -- the monitor incident id (dedupe)
  status TEXT NOT NULL,                 -- queued | pending | active | closed | dismissed
  created_at REAL NOT NULL, accepted_at REAL, closed_at REAL
);
CREATE TABLE seq (year INTEGER PRIMARY KEY, last INTEGER NOT NULL);
CREATE TABLE assignments (
  id INTEGER PRIMARY KEY,
  incident_id INTEGER NOT NULL REFERENCES incidents(id),
  unit_id INTEGER NOT NULL REFERENCES units(id),
  dispatched_at REAL, enroute_at REAL, onscene_at REAL, cleared_at REAL,
  assigned_at REAL                      -- put on the event (dispatched or attached): its radio traffic counts from here
);
CREATE INDEX assignments_open ON assignments(unit_id) WHERE cleared_at IS NULL;
CREATE TABLE run_cards (
  id INTEGER PRIMARY KEY,
  type TEXT NOT NULL UNIQUE,            -- "STRU" or "ALARM/COMM"
  spoken TEXT NOT NULL DEFAULT '',      -- '' = the data file's phrase for the type
  is_default INTEGER NOT NULL DEFAULT 0,   -- seeded stand-in, not yet edited to PCFD policy
  sort INTEGER NOT NULL DEFAULT 0,
  remarks TEXT NOT NULL DEFAULT ''      -- a line for the dispatcher ("Staging: ..."), shown, never spoken (#87)
);
CREATE TABLE run_card_slots (
  card_id INTEGER NOT NULL REFERENCES run_cards(id) ON DELETE CASCADE,
  pos INTEGER NOT NULL,
  kind TEXT NOT NULL DEFAULT '',        -- "engine", "ladder|tower" (either), "any"; "all": the full department
  count INTEGER NOT NULL DEFAULT 1,
  unit TEXT NOT NULL DEFAULT ''         -- or one named unit ("2398"); kind "all": the department ("Port Chester FD")
);
CREATE TABLE events (
  id INTEGER PRIMARY KEY,
  incident_id INTEGER REFERENCES incidents(id),   -- NULL: a unit status change off any incident
  unit_id INTEGER REFERENCES units(id),
  at REAL NOT NULL,
  kind TEXT NOT NULL,                   -- created | system | accepted | dismissed | note | dispatch | remarks | tones | attach | status | closed | reopened | edit | prealert
  text TEXT NOT NULL,
  operator TEXT NOT NULL DEFAULT '',
  units TEXT NOT NULL DEFAULT '',       -- a note's unit tags ("E63,L31": who said it), typed with the unit autocomplete
  places TEXT NOT NULL DEFAULT '',      -- a note's "@" places: JSON [{label, lat, lon, kind, sub, source}] (#67); '' none
  label TEXT NOT NULL DEFAULT ''        -- after close | quiet edit: not a live change (AFTER_CLOSE, QUIET_EDIT); '' live
);
CREATE INDEX events_incident ON events(incident_id);
CREATE TABLE unit_history (           -- every unit status change (the sheet's Unit History)
  id INTEGER PRIMARY KEY,
  at REAL NOT NULL,
  unit_id INTEGER NOT NULL REFERENCES units(id),
  old_status TEXT NOT NULL,
  new_status TEXT NOT NULL,
  incident_id INTEGER REFERENCES incidents(id),
  operator TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT ''         -- why: out of service / unmanned
);
CREATE TABLE dispatches (
  id INTEGER PRIMARY KEY,
  incident_id INTEGER NOT NULL REFERENCES incidents(id),
  at REAL NOT NULL,
  operator TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'dispatch', -- dispatch | add-on | upgrade
  text TEXT NOT NULL,
  unit_ids TEXT NOT NULL DEFAULT '[]',
  audio_path TEXT NOT NULL DEFAULT '',
  audio_note TEXT NOT NULL DEFAULT '',  -- why there's no audio (no `say` on this machine, ...)
  transmitted INTEGER NOT NULL DEFAULT 0,
  channel TEXT NOT NULL DEFAULT '',
  tx_note TEXT NOT NULL DEFAULT '',
  audio_state TEXT NOT NULL DEFAULT '', -- pending (the voice is rendering) | ready | failed; '' = before #426
  audio_tones TEXT NOT NULL DEFAULT ''  -- the tone groups its voice is rendered with (JSON): a restart renders it again
);
""" + """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS radios (
  system TEXT NOT NULL,                 -- mdc (FG1 MDC-1200, 4 hex digits) | fleetsync | p25 (county radio number) | mrrs
  radio_id TEXT NOT NULL,
  unit TEXT NOT NULL DEFAULT '',        -- the board code it's on ('' = no rig / not known)
  label TEXT NOT NULL DEFAULT '',       -- "Portable 1", "Mobile", the P25 alias
  source TEXT NOT NULL,                 -- confirmed | guessed | heard
  alias TEXT NOT NULL DEFAULT '',       -- P25: the talker alias the system sends with it
  notes TEXT NOT NULL DEFAULT '',
  edited INTEGER NOT NULL DEFAULT 0,    -- a person changed it: what is heard never overwrites it
  first_heard REAL, last_heard REAL, heard INTEGER NOT NULL DEFAULT 0,
  last_channel TEXT NOT NULL DEFAULT '', -- where it was last heard: FG1, Fire/EMS 15 (#163)
  updated_at REAL NOT NULL,
  hint INTEGER,                         -- speech-to-text context: 1 its name goes in, 0 never, NULL the default (radios.py)
  PRIMARY KEY (system, radio_id)
);
-- every change made in Settings: who, which section, what key, old -> new (shared with the settings branch: same shape)
CREATE TABLE IF NOT EXISTS settings_audit (id INTEGER PRIMARY KEY, at REAL NOT NULL, operator TEXT, section TEXT NOT NULL, key TEXT, old TEXT, new TEXT);
CREATE TABLE IF NOT EXISTS radio_traffic (
  id TEXT PRIMARY KEY,                  -- the monitor's clip id (/api/audio/<id>.wav while the audio is kept)
  call_id TEXT NOT NULL DEFAULT '',     -- P25: the call it was cut from, and the talker turn
  turn INTEGER,
  start REAL NOT NULL, end REAL NOT NULL,
  channel TEXT NOT NULL,                -- FG1, Fire/EMS 15, South 2 ...
  talkgroup INTEGER,
  talker TEXT NOT NULL DEFAULT '',      -- as heard: MDC alias / P25 alias
  radio_id TEXT NOT NULL DEFAULT '',    -- raw ID(s)
  rig TEXT NOT NULL DEFAULT '',         -- unit code(s), comma-separated
  dispatcher INTEGER NOT NULL DEFAULT 0,
  text TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
  id_note TEXT NOT NULL DEFAULT '',     -- an analog key-up with no radio ID: none | undecoded | weak (#163)
  id_says TEXT NOT NULL DEFAULT '',     -- 60 Control's words under a rig's ID (#1484): the rig the ID says
  voice TEXT NOT NULL DEFAULT '',       -- console or unsure (consolevoice.py), '' the radio's own
  id_talker TEXT NOT NULL DEFAULT '',   -- such a row's talker as sent
  emergency INTEGER NOT NULL DEFAULT 0, -- the radio's emergency button (P25 call JSON, MDC-1200, FleetSync: #128)
  evidence TEXT NOT NULL DEFAULT '',    -- an emergency's raw P25 call record (trunk-recorder's JSON, JSON), for audit
  kept TEXT NOT NULL DEFAULT '',        -- why it was kept on a talkgroup switched off: emergency (the window, #128)
  -- its source, by its system (#409, #415, sizeup/sourcekeys.py): talkgroup numbers repeat between P25 systems
  source TEXT NOT NULL DEFAULT '',      -- p25:<system>:<tg> | fm:<label> | air:<label>
  system TEXT NOT NULL DEFAULT '',      -- westchester | mrrs | analog | airband
  "group" TEXT NOT NULL DEFAULT '',     -- the talkgroup file's group (Police, Fire/EMS ...)
  service TEXT NOT NULL DEFAULT '',     -- fire | police | ems | transit | air | other
  ours INTEGER NOT NULL DEFAULT 0,      -- in "Our calls" (never another system's)
  dept TEXT NOT NULL DEFAULT '',        -- the talker's department (#412)
  tier TEXT NOT NULL DEFAULT '',        -- another system's talkgroup: alert | text | record (sizeup/tiers.py)
  safety TEXT NOT NULL DEFAULT '',      -- scene safety (#411): '' | suggested | confirmed | dismissed
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS radio_traffic_start ON radio_traffic(start);
CREATE INDEX IF NOT EXISTS radio_traffic_call ON radio_traffic(call_id);
-- the Radio view's Main and Other, each its own newest N (#241): by talkgroup (NULL: the FM channels) or channel, by time
CREATE INDEX IF NOT EXISTS radio_traffic_tg_start ON radio_traffic(talkgroup, start);
CREATE INDEX IF NOT EXISTS radio_traffic_channel_start ON radio_traffic(channel, start);
CREATE TABLE IF NOT EXISTS radio_links (
  traffic_id TEXT NOT NULL REFERENCES radio_traffic(id) ON DELETE CASCADE,
  incident_id INTEGER NOT NULL REFERENCES incidents(id),
  why TEXT NOT NULL,                    -- unit | channel | dispatcher | manual | page
  unit TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (traffic_id, incident_id)
);
CREATE INDEX IF NOT EXISTS radio_links_incident ON radio_links(incident_id);
"""
RADIO_SCHEMA = SCHEMA[SCHEMA.index("CREATE TABLE IF NOT EXISTS meta"):]

# v5: Settings. Every statement can run again (IF NOT EXISTS): the radio-ID work (v4) creates the
# same settings_audit table, and either can come first.
# An Airport event's facts (#105): added to an older database on open (old events keep none).
AIRPORT_COLUMNS = (("acft_type", "TEXT NOT NULL DEFAULT ''"), ("acft_nature", "TEXT NOT NULL DEFAULT ''"), ("acft_eta", "INTEGER"),
                   ("acft_runway", "TEXT NOT NULL DEFAULT ''"), ("acft_souls", "INTEGER"), ("acft_level", "INTEGER"),
                   ("acft_fuel", "TEXT NOT NULL DEFAULT ''"), ("acft_cargo", "TEXT NOT NULL DEFAULT ''"))

SETTINGS_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings_audit (id INTEGER PRIMARY KEY, at REAL NOT NULL, operator TEXT, section TEXT NOT NULL, key TEXT, old TEXT, new TEXT);
CREATE INDEX IF NOT EXISTS settings_audit_section ON settings_audit(section, at);
CREATE TABLE IF NOT EXISTS settings_overrides (
  section TEXT NOT NULL,                -- event_types | units | dispatch_wording | ... (sizeup/cad/settings.py)
  key TEXT NOT NULL,                    -- a code ("STRU"), "_order", "_boards", a template name, "tones"
  value TEXT NOT NULL,                  -- JSON: the item as edited
  updated_at REAL NOT NULL,
  operator TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (section, key)
);
CREATE TABLE IF NOT EXISTS operators (  -- who works the console
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  role TEXT NOT NULL DEFAULT 'viewer',       -- platform_admin | app_admin | dispatcher | viewer (legacy: admin)
  active INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  email TEXT NOT NULL DEFAULT '',            -- the Cloudflare Access sign-in, lower case ('' = none)
  callsign TEXT NOT NULL DEFAULT '',
  last_seen REAL,                            -- signed in, last request (at most a minute stale: activity.py)
  last_ip TEXT NOT NULL DEFAULT '',
  last_ua TEXT NOT NULL DEFAULT '',
  company TEXT NOT NULL DEFAULT '',          -- their profile (#1273, profiles.py): ids from the admins' lists
  rank TEXT NOT NULL DEFAULT '',
  quals TEXT NOT NULL DEFAULT '',            -- comma-joined
  app_role TEXT NOT NULL DEFAULT '',         -- the phone app's (an app role's id, '' is rbac.APP_DEFAULT): no website access
  rigs TEXT NOT NULL DEFAULT '',             -- the rigs they drive (#1393, driverlists.py): board codes, comma-joined
  primary_unit TEXT NOT NULL DEFAULT ''      -- the unit shown with their name (#1438, profiles.py): a board code
);
"""

# Per-person activity on the hub (sizeup/cad/activity.py). Like operators.email: made on every open,
# not by a schema version (other branches hold v6-9), and doing it twice changes nothing.
ACTIVITY_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_activity (
  id INTEGER PRIMARY KEY,
  at REAL NOT NULL,
  email TEXT NOT NULL,                  -- who: the verified Cloudflare Access email
  kind TEXT NOT NULL,                   -- signin | action | refused
  route TEXT NOT NULL DEFAULT '',       -- "POST /api/cad/incident/12/dispatch"
  summary TEXT NOT NULL DEFAULT '',     -- "Dispatched 26-000014: E60, L31"
  incident_number TEXT,                 -- 26-000014, when it was about one
  ok INTEGER NOT NULL DEFAULT 1,        -- 0: refused
  ip TEXT NOT NULL DEFAULT '',          -- Cf-Connecting-Ip
  ua TEXT NOT NULL DEFAULT '',          -- the browser (User-Agent, cut short)
  session TEXT NOT NULL DEFAULT ''      -- a sign-in's Access session (Identity.session): one row each
);
CREATE INDEX IF NOT EXISTS user_activity_email ON user_activity(email, at);
CREATE INDEX IF NOT EXISTS user_activity_at ON user_activity(at);
"""

# A transmission a person took off an event that the auto-linker had put on it (sizeup/cad/comms.py
# unlink): never linked to that event again by unit / channel / dispatcher; a manual add clears it. Made
# on every open, like user_activity (2026-10-08).
EXCLUSION_SCHEMA = """
CREATE TABLE IF NOT EXISTS radio_link_exclusions (
  traffic_id TEXT NOT NULL REFERENCES radio_traffic(id) ON DELETE CASCADE,
  incident_id INTEGER NOT NULL REFERENCES incidents(id),
  at REAL NOT NULL,
  operator TEXT NOT NULL DEFAULT '',    -- who took it off
  why TEXT NOT NULL DEFAULT '',         -- the auto link it was: unit | channel | dispatcher
  unit TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (traffic_id, incident_id)
);
"""

# Schema v1 (before the sheet's vocabulary) -> v2. Old call types -> (TYPE, SUBTYPE).
V1_TYPES = {"Structure fire": ("STRU", ""), "Fire alarm – commercial": ("ALARM", "COMM"),
            "Fire alarm – residential": ("ALARM", "RESD"), "CO alarm": ("ALARM", ""),
            "Odor of gas inside": ("HAZARD", "GAS"), "Outside fire / brush": ("BRUSH", ""), "MVA": ("MVA", ""),
            "MVA with entrapment": ("MVA", "EXTRI"), "Wires down": ("HAZARD", "WIRES"),
            "Water / marine rescue": ("RESCUE", "WATER"), "Mutual aid request": ("MA", "")}
V1_STATUS_ROLES = {"available": "free", "available-in-quarters": "free", "dispatched": "dispatched",
                   "enroute": "enroute", "onscene": "onscene", "out_of_service": "oos"}   # transporting: still committed
V1_UNIT = re.compile(r"(Tower Ladder|Engine|Ladder|Rescue|Marine|Utility) (\d+)")
V1_PREFIX = {"Tower Ladder": "TL", "Engine": "E", "Ladder": "L", "Rescue": "R", "Marine": "M", "Utility": "U"}


def _alts(v) -> list:
    """An event's geo_alts column: the readings of an unconfirmed page location ([] = none: confirmed or placed)."""
    try:
        out = json.loads(v) if v else []
    except ValueError:
        return []
    return out if isinstance(out, list) else []


def v1_unit_code(name: str) -> str:
    """'Engine 60' -> 'E60', '2398 Duty Officer' -> '2398'; anything else unchanged."""
    if m := V1_UNIT.fullmatch(name):
        return V1_PREFIX[m.group(1)] + m.group(2)
    if m := re.match(r"(\d{4})\b", name):
        return m.group(1)
    return name


# v10: the department's own unit status codes (its code sheet, 2026-10-07). UNMANNED stays.
V10_STATUS = {"AVAILABLE": "AV", "DISPATCHED": "DP", "DISPATCH OTHER": "DO", "ACKNOWLEDGED": "AK",
              "RESPONDING": "RS", "ON LOCATION": "OL", "OUT OF SERVICE": "OS"}
V10_RETIRED_UNITS = ("CODE_ENFORCE", "60CAD", "60CAD1", "60CAD2")     # not on the sheet: retired, history kept
V10_SAME_BOARDS = ("main",)            # the only board that means the same before and after v10


def v10_layout(old: list, boards, rows: dict) -> list[dict]:
    """A board layout saved in Settings (units/_boards) redone on the new boards. Only "main" means the
    same thing before and after (the old "agencies" and "other" boards are now EMS, the mutual-aid
    departments, the MA requests and agencies & resources), so: the main board keeps the old order of
    the units it had (in the places they hold); a unit the old layout had on main stays on main; a unit
    added in Settings goes to main if it was there, else to "agencies" (Other). Every other unit goes
    where the data file puts it. Applying it again changes nothing."""
    old_on = {}                                         # code -> (old board id, position)
    for b in old:
        if isinstance(b, dict):
            for i, c in enumerate(b.get("units") or []):
                if c:
                    old_on[c] = (str(b.get("id") or ""), i)
    new = [{"id": b["id"], "title": b["title"], "units": [c for c in b["units"] if c], **lists_mod.board_meta(b)}
           for b in boards]
    ids = {b["id"] for b in new}
    home = {c: b["id"] for b in new for c in b["units"]}
    for b in new:
        if b["id"] not in V10_SAME_BOARDS:
            continue
        mine = [c for c in b["units"] if old_on.get(c, ("",))[0] == b["id"]]
        it = iter(sorted(mine, key=lambda c: old_on[c][1]))
        b["units"] = [next(it) if c in mine else c for c in b["units"]]
    moved = []
    for c, (bid, i) in sorted(old_on.items(), key=lambda x: (x[1][0], x[1][1])):
        if c in V10_RETIRED_UNITS:
            continue
        same = bid if bid in V10_SAME_BOARDS and bid in ids else ""
        if c in home:
            if same and same != home[c]:
                moved.append((c, same))
            continue
        u = rows.get(("units", c))
        if isinstance(u, dict) and (u.get("deleted") or u.get("retired")):
            continue
        to = same or ("agencies" if "agencies" in ids else new[0]["id"])
        moved.append((c, to))
    for c, to in moved:
        for b in new:
            if c in b["units"]:
                b["units"].remove(c)
        next(b for b in new if b["id"] == to)["units"].append(c)
    return new


def ownbuildings_schema() -> tuple[str, ...]:
    from sizeup.cad.ownbuildings import SCHEMA as OWN_BUILDINGS     # (it imports this module)
    return OWN_BUILDINGS


class CadError(ValueError):
    """A request that can't be done as asked (shown to the operator as the 400 reason)."""


# Who writes a unit's status or puts it on a call (sizeup/cad/oos.py): PERSON is a person's own action through the API;
# anything else names the automation (radio | county | page), AUTO when it says nothing. Out of service is a person's
# to end: an automated write on an out-of-service unit is refused (fail closed).
PERSON = "person"
AUTO = "automation"
APP = "app"              # a chief's own answer in the app: automation, but it stamps no time and confirms nothing


class OosLocked(CadError):
    """An automated write refused: the unit is out of service (sizeup/cad/oos.py). notice: the notice kept for it."""

    def __init__(self, unit: str, status: str, notice: int):
        super().__init__(f"{unit} is {status}: only a person puts it back in service")
        self.unit, self.status, self.notice = unit, status, notice


def _oos_gated(units):
    """The one gate on the unit status write path: the decorated Store method takes by= (PERSON, or the automation's
    name; default AUTO) and cause= (sizeup/cad/oos.py cause(): what the automation was doing, for its notice). units(args)
    -> (unit ids, incident id, the status it would set) from the call's arguments. Checked under the store's lock, and
    the write made under it too, so a unit put out of service meanwhile is never written over by automation."""
    def deco(fn):
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def run(self, *a, **kw):
            c = kw.pop("cause", None)
            ba = sig.bind(self, *a, **kw)
            ba.apply_defaults()
            with self.lock:
                by = ba.arguments.get("by") or AUTO
                if by != PERSON:
                    uids, iid, wanted = units(ba.arguments)
                    self._oos_gate(uids, by, c, iid, wanted)
                return fn(self, *a, **kw)
        return run
    return deco


def local_year(at: float) -> int:
    return datetime.fromtimestamp(at, TZ).year


def event_number(year: int, n: int) -> str:
    """The sheet's EVENT #: 2-digit year, dash, 6-digit sequence (26-000001)."""
    return f"{year % 100:02d}-{n:06d}"


def _when(at: float, now: float) -> str:
    """A time on a timeline line: "13:37" on the day of now, else "11/17 13:37" (local)."""
    d = datetime.fromtimestamp(at, TZ)
    return d.strftime("%H:%M" if d.date() == datetime.fromtimestamp(now, TZ).date() else "%m/%d %H:%M")


BUSY_MS = 5000   # how long a write waits for another process (Litestream, a handoff) to let go of the file


class Store:
    def __init__(self, path: str | Path = ":memory:", clock=time.time, lists: Lists | None = None):
        self.path, self.clock = str(path), clock
        self.lists = lists or lists_mod.load()
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # GuardedConnection (sizeup/fence.py, #501): no write gets through while may_write() says False (the hub's
        # fence, set by the App), whoever makes it: a GET's side effects on a fenced task are skipped, never written
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, factory=GuardedConnection)
        self.db.row_factory = sqlite3.Row
        self.db.execute(f"PRAGMA busy_timeout = {BUSY_MS}")   # explicit (python's default is the same 5 s): a write waits, not "locked"
        self.db.execute("PRAGMA foreign_keys = ON")
        if self.path != ":memory:":
            self.db.execute("PRAGMA journal_mode = WAL")
        self.lock = threading.RLock()
        # what else keeps a non-emergency event open past its Until (sizeup/cad/notif.py: hydrants out of service linked
        # to a notification): fn(db, iid) -> "2 hydrants OOS" | '' (in the caller's transaction); None: nothing
        self.holds = None
        self.county_held = None      # (iid) -> the county's close left this notice up until its time (automode)
        self.clock_keeps = None      # (iid) -> this one's Until closes nothing: the county's words on a PCFD call (notices)
        self.db.close_lock = self.lock       # any close of it (shutdown(), a test's db.close()) waits for the lock (#740)
        self._closed = False
        self._look, self._look_shut, self._look_lock = None, False, threading.Lock()       # look()'s own connection
        end = weakref.WeakMethod(self._look_end)          # (weak: a store dropped unclosed is still freed at once)
        self.db.before_close = lambda: (fn := end()) and fn()
        # state_rev: what the console's state is built from (Cad.state): it moves with rev (and with every `rev += 1`
        # anywhere), except for a transaction that said its write is no part of that state (quiet_for_state(): a
        # transmission on no incident and not in the 60 Control feed), so such a write rebuilds nothing
        self.log = print
        self.state_rev = 0
        self._guess_tables = False          # auto_talking, auto_onscene and auto_steps are all there (_guess_column)
        self._state_quiet = False
        self._open_calls = (-1, 0.0, 0.0, 0)      # open_calls(): (rev, made at, good until, the count)
        self.rev = 0          # bumped on every committed change (a row written): the page refetches nothing, it's pushed
        # after a transaction is committed / rolled back (tx()); touch(id, system): a row of the radio log changed in
        # the open transaction (the Radio page's change notes: set by Comms, sizeup/cad/comms.py)
        self.after_commit = self.after_rollback = self.touch = None
        self._nests = False                               # page_merges seen (page_emergencies)
        # fn() after each committed transaction (the mobile change log, #561); a list because `after_commit` above
        # is Comms' single slot. Each is told with the lock held: it must only set an Event (a raising one is ignored).
        self.commit_listeners: list = []
        self.migrated: list[str] = []      # what a migration did, for the log
        self.on_assigned = None            # fn(incident id, [unit names]): units just put on it (assign); never raises here
        self.keeps_moves = False           # `rig_follow`: moved rigs are written down for their answers (note_move)
        self.on_unassigned = None          # fn(incident id): a unit just taken off it (cleared, moved); never raises here
        self.quarters_status = lambda: ""  # fn() -> the "in quarters" status (Settings > Dispatch): a released placeholder's
        self.back_s = lambda: 3600.0      # fn() -> seconds after a release a rig is at quarters by itself (0: off)
        self.home_window = lambda station, ll: None   # fn -> seconds from a call home, margin and all (service.py)
        self.feed_aliases = lambda: {}      # the CAD feeds' {code: our unit} (service.py, offcall.alone)
        self._back = None                 # (what to_quarters last looked at, when to look again)
        self._old_hand: dict = {}         # unit_history id -> a person's? (offcall.is_hand, rows from before unit_hand)
        self._migrate()

    def _migrate(self) -> None:
        with self.lock:
            v = self.db.execute("PRAGMA user_version").fetchone()[0]
            if v > SCHEMA_VERSION:
                raise RuntimeError(f"{self.path}: schema v{v} is newer than this sizeup (v{SCHEMA_VERSION})")
            if v == 0:
                self.db.executescript("BEGIN;" + SCHEMA + SETTINGS_SCHEMA + f"PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")
                return self._operator_identity()
            if v < SCHEMA_VERSION:
                self.db.execute("BEGIN IMMEDIATE")
                try:
                    if v == 1:
                        self._v1_to_v2(self.db)
                    self._v2_to_v3(self.db)
                    self._v3_to_v4(self.db)
                    self._v4_to_v5(self.db)
                    self._v9_to_v10(self.db)
                    self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                    self.db.execute("COMMIT")
                except BaseException:
                    self.db.execute("ROLLBACK")
                    raise
            self._operator_identity()

    def _operator_identity(self) -> None:
        """operators.email / callsign (Cloudflare Access sign-in, 2026-10-07), last_seen / ip / ua and
        user_activity (per-person activity, 2026-10-08). Checked on every open
        rather than a schema version (other branches hold v6-9): adding them twice changes nothing."""
        for stmt in (ACTIVITY_SCHEMA + EXCLUSION_SCHEMA).split(";"):   # per-person activity, removed links (2026-10-08)
            if stmt.strip():
                self.db.execute(stmt)
        self.db.execute(MERGE_SCHEMA)                     # which incident a card or duplicate was folded into
        self.db.execute(UPGRADE_SCHEMA)                   # when an event became an emergency
        # when non-emergency calls began to alert phones: one typed in before that never does (push/sources.py)
        self.db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('quiet_calls_from', ?)", (str(self.clock()),))
        self.db.execute(PAGE_EMERGENCY_SCHEMA)            # an emergency page on a non-emergency event
        if "late" not in {r["name"] for r in self.db.execute("PRAGMA table_info(incident_page_emergencies)")}:   # 2026-12-28
            self.db.execute("ALTER TABLE incident_page_emergencies ADD COLUMN late INTEGER NOT NULL DEFAULT 0")
        self.db.execute(WORKED_SCHEMA)                    # calls a unit of ours was put on
        for ddl in worse_mod.SCHEMA:                      # what each call has turned into (cad/worse.py)
            self.db.execute(ddl)
        for stmt in PUSH_INDEXES:
            self.db.execute(stmt)
        self.db.execute(offcall.SCHEMA)                  # free statuses a person set (#1655)
        self.db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)", (offcall.SINCE_KEY, str(self.clock())))
        self.db.execute(PLACEHOLDER_SCHEMA)               # which unit's sign-on released a placeholder (undo puts it back)
        self.db.execute(RETAG_SCHEMA)                     # a source's rows still to re-tag (settings radio_services)
        self.db.execute(FULL_SCHEMA)                      # full department rigs not yet heard from (fulldept.py)
        self.db.execute(HAND_SCHEMA)
        self.db.execute(MOVES_SCHEMA)
        self.db.execute(FULL_TRIGGER)
        self.db.execute(APP_SCHEMA)                       # units only the app has put on (chiefcars.py)
        self.db.execute(APP_TRIGGER)
        self.db.execute(LEFT_SCHEMA)
        self.db.execute(LEFT_TRIGGER)
        self.db.execute(FIRMED_SCHEMA)
        self.db.execute(FIRMED_TRIGGER)
        self.db.execute(FULL_INDEX)
        self.db.execute(TALKING_SCHEMA)
        self.db.execute(ONSCENE_SCHEMA)
        self.db.execute(ONSCENE_TRIGGER)
        for stmt in oos_mod.SCHEMA.split(";"):            # automation refused on an out-of-service unit (oos.py)
            if stmt.strip():
                self.db.execute(stmt)
        self.db.execute(prefs_mod.SCHEMA)                 # each person's own console choices (prefs.py, #823)
        self.db.execute(reminders_mod.SCHEMA)             # a reminder's OK, shared (reminders.py)
        for stmt in ownbuildings_schema():                # the department's own buildings (ownbuildings.py, #1181)
            self.db.execute(stmt)
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'unit_history'").fetchone():
            # a unit's latest status change (Close event's and the startup repair's look-up, #232), 2026-11-04
            self.db.execute("CREATE INDEX IF NOT EXISTS unit_history_unit ON unit_history(unit_id, id)")
        # the open events with an Until (expire_until's look, every 5 s: its WHERE says the same), 2026-11-17
        self.db.execute(f"CREATE INDEX IF NOT EXISTS incidents_until_open ON incidents(until_at) WHERE {UNTIL_OPEN}")
        dcols = {r["name"] for r in self.db.execute("PRAGMA table_info(dispatches)")}
        for col in ("audio_state", "audio_tones"):       # the voice rendered after the answer (#426): old rows keep ''
            if dcols and col not in dcols:
                self.db.execute(f"ALTER TABLE dispatches ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        ecols = {r["name"] for r in self.db.execute("PRAGMA table_info(events)")}
        if ecols and "places" not in ecols:              # a note's "@" places (#67), 2026-10-13: old notes keep ''
            self.db.execute("ALTER TABLE events ADD COLUMN places TEXT NOT NULL DEFAULT ''")
        if ecols and "label" not in ecols:               # after close | quiet edit, 2026-11-25: old lines keep '' (live)
            self.db.execute("ALTER TABLE events ADD COLUMN label TEXT NOT NULL DEFAULT ''")
        rcols = {r["name"] for r in self.db.execute("PRAGMA table_info(run_cards)")}
        if rcols and "remarks" not in rcols:              # a run card's remarks (#87), 2026-10-13: old cards keep ''
            self.db.execute("ALTER TABLE run_cards ADD COLUMN remarks TEXT NOT NULL DEFAULT ''")
        icols = {r["name"] for r in self.db.execute("PRAGMA table_info(incidents)")}
        for col, decl in AIRPORT_COLUMNS:                 # an Airport event's facts (#105), 2026-10-13: old events have none
            if icols and col not in icols:
                self.db.execute(f"ALTER TABLE incidents ADD COLUMN {col} {decl}")
        if icols and "map_layers" not in icols:          # an event's own map layers (#111), 2026-10-13
            self.db.execute("ALTER TABLE incidents ADD COLUMN map_layers TEXT NOT NULL DEFAULT ''")
        if icols and "geo_alts" not in icols:            # a page's unconfirmed location and its readings (#176), 2026-10-15
            self.db.execute("ALTER TABLE incidents ADD COLUMN geo_alts TEXT NOT NULL DEFAULT ''")
        for col in ("place", "place_address"):           # a location's named place and its street address (#204), 2026-11-02
            if icols and col not in icols:
                self.db.execute(f"ALTER TABLE incidents ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        if icols and "address_raw" not in icols:         # the text a normalised address came from, 2026-11-12: old rows ''
            self.db.execute("ALTER TABLE incidents ADD COLUMN address_raw TEXT NOT NULL DEFAULT ''")
        if icols and "location_qualifier" not in icols:  # where at the location ("IFO"), 2026-11-20: old rows ''
            self.db.execute("ALTER TABLE incidents ADD COLUMN location_qualifier TEXT NOT NULL DEFAULT ''")
        if icols and "unit" not in icols:                # the apartment / suite at the address (addrunit.py): old rows ''
            self.db.execute("ALTER TABLE incidents ADD COLUMN unit TEXT NOT NULL DEFAULT ''")
        if icols and "address_alert" not in icols:       # a feed location's parsed text for alerts: old rows ''
            self.db.execute("ALTER TABLE incidents ADD COLUMN address_alert TEXT NOT NULL DEFAULT ''")
        tcols = {r["name"] for r in self.db.execute("PRAGMA table_info(radio_traffic)")}
        for col in ("alt_text", "alt_model"):            # the second transcript ("both": whisper next to AWS), 2026-10-08
            if tcols and col not in tcols:
                self.db.execute(f"ALTER TABLE radio_traffic ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        for col, decl in (("rerun_at", "REAL"), ("rerun_result", "TEXT NOT NULL DEFAULT ''")):   # re-transcribe's
            if tcols and col not in tcols:                                                        # result, 2026-10-08
                self.db.execute(f"ALTER TABLE radio_traffic ADD COLUMN {col} {decl}")
        for col, decl in (("tones", "TEXT NOT NULL DEFAULT ''"), ("voice_at", "REAL"),   # pages in the log (#64)
                          ("tone_seq", "TEXT NOT NULL DEFAULT ''")):                      # every tone heard (#115)
            if tcols and col not in tcols:
                self.db.execute(f"ALTER TABLE radio_traffic ADD COLUMN {col} {decl}")
        if tcols:                                         # the Radio view's Main and Other, each its own newest N (#241)
            self.db.execute("CREATE INDEX IF NOT EXISTS radio_traffic_tg_start ON radio_traffic(talkgroup, start)")
            self.db.execute("CREATE INDEX IF NOT EXISTS radio_traffic_channel_start ON radio_traffic(channel, start)")
            # #284, each quick to build on a big log (150k rows): partial (~40 ms each): the rows with a rig (the
            # Radio view's unit filter and its unit choices) and the pages (Settings > Radios > Tones' "heard")
            self.db.execute("CREATE INDEX IF NOT EXISTS radio_traffic_rig ON radio_traffic(rig) WHERE rig != ''")
            self.db.execute("CREATE INDEX IF NOT EXISTS radio_traffic_tones ON radio_traffic(updated_at) WHERE tones != ''")
            # a channel filter's Main: one talkgroup's newest on that channel, not every row of the talkgroup (~90 ms to build)
            self.db.execute("CREATE INDEX IF NOT EXISTS radio_traffic_channel_tg_start ON radio_traffic(channel, talkgroup, start)")
        if tcols and "id_note" not in tcols:              # why an FG1 key-up has no radio ID (#163), 2026-10-14
            self.db.execute("ALTER TABLE radio_traffic ADD COLUMN id_note TEXT NOT NULL DEFAULT ''")
        for col in ("id_says", "voice", "id_talker"):     # 60 Control's words under a rig's ID (#1484), 2026-12-27
            if tcols and col not in tcols:
                self.db.execute(f"ALTER TABLE radio_traffic ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        if tcols and "emergency" not in tcols:            # the emergency button on the row itself, 2026-10-14
            self.db.execute("ALTER TABLE radio_traffic ADD COLUMN emergency INTEGER NOT NULL DEFAULT 0")
            # rows logged before it was kept: from their alarms (not in self.migrated: that refills run cards)
            if self.db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'alarms'").fetchone():
                self.db.execute("UPDATE radio_traffic SET emergency = 1 WHERE id IN "
                                "(SELECT traffic_id FROM alarms WHERE emergency = 1)")
        for col in ("evidence", "kept"):                  # an emergency's raw P25 call record; kept by its window, 2026-10-14
            if tcols and col not in tcols:
                self.db.execute(f"ALTER TABLE radio_traffic ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        if tcols and "mhz" not in tcols:                  # the frequency an airband row was heard on (#260: NY Approach
            self.db.execute("ALTER TABLE radio_traffic ADD COLUMN mhz REAL")   # changes by the time of day), 2026-11-06
        if tcols and "vocab_v" not in tcols:              # the term list / vocabulary that biased its text (sizeup/stt_terms.py:
            self.db.execute("ALTER TABLE radio_traffic ADD COLUMN vocab_v TEXT NOT NULL DEFAULT ''")   # vocab_v), 2026-11-16
        if tcols and "text_at" not in tcols:              # when its first transcript landed (#639: updated_at moves with
            self.db.execute("ALTER TABLE radio_traffic ADD COLUMN text_at REAL")   # every later edit), 2026-11-17
        if tcols and "cut" not in tcols:                  # a P25 key-up cut at a mid-call grant: "grant" (#819), 2026-11-19
            self.db.execute("ALTER TABLE radio_traffic ADD COLUMN cut TEXT NOT NULL DEFAULT ''")
        if tcols and "stt_route" not in tcols:            # the way its text went (#875: the engine selector), 2026-11-25
            self.db.execute("ALTER TABLE radio_traffic ADD COLUMN stt_route TEXT NOT NULL DEFAULT ''")
        for col in ("quality", "unclear_text"):           # status "unclear": why, and the engine's words kept apart from the
            if tcols and col not in tcols:                # text (sizeup/stt_quality.py: a loop, noise), 2026-11-25
                self.db.execute(f"ALTER TABLE radio_traffic ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        if tcols and "late" not in tcols:                 # a P25 call from while sizeup was down (#747): 1, kept on later
            self.db.execute("ALTER TABLE radio_traffic ADD COLUMN late INTEGER NOT NULL DEFAULT 0")   # writes, 2026-11-25
        for col in ("corr_text", "corr_rules", "corr_v"):  # the text of record's vocabulary correction beside the raw
            if tcols and col not in tcols:                 # text (#879, sizeup/stt_correct.py), 2026-11-25: old rows ''
                self.db.execute(f"ALTER TABLE radio_traffic ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        # Every row's source, qualified by its system (#409, #415: talkgroup numbers repeat between P25 systems), 2026-11-10.
        # "group" is the talkgroup file's; ours: in "Our calls"; dept / safety: for #412 / #411 (nothing writes them yet).
        for col, kind in (("source", "TEXT NOT NULL DEFAULT ''"), ("system", "TEXT NOT NULL DEFAULT ''"),
                          ('"group"', "TEXT NOT NULL DEFAULT ''"), ("service", "TEXT NOT NULL DEFAULT ''"),
                          ("ours", "INTEGER NOT NULL DEFAULT 0"), ("dept", "TEXT NOT NULL DEFAULT ''"),
                          ("tier", "TEXT NOT NULL DEFAULT ''"), ("safety", "TEXT NOT NULL DEFAULT ''")):
            if tcols and col.strip('"') not in tcols:
                self.db.execute(f"ALTER TABLE radio_traffic ADD COLUMN {col} {kind}")
        if tcols:
            self.db.execute("CREATE INDEX IF NOT EXISTS radio_traffic_source_start ON radio_traffic(source, start)")
            # The Radio page's views (#415), an index walk each: a service's, a system's, a department's and the scene-safety
            # rows (GET /api/cad/comms ?view= ?service= ?system= ?dept= ?safety=), 2026-11-10.
            self.db.execute("CREATE INDEX IF NOT EXISTS radio_traffic_service_start ON radio_traffic(service, start)")
            self.db.execute("CREATE INDEX IF NOT EXISTS radio_traffic_system_start ON radio_traffic(system, start)")
            self.db.execute("CREATE INDEX IF NOT EXISTS radio_traffic_dept_start ON radio_traffic(dept, start) WHERE dept != ''")
            self.db.execute("CREATE INDEX IF NOT EXISTS radio_traffic_safety ON radio_traffic(start) "
                            "WHERE safety != '' AND safety != 'dismissed'")
        if tcols and self.db.execute("SELECT 1 FROM radio_traffic WHERE source = '' LIMIT 1").fetchone():
            # The rows from before (source ''): all the county system's (the only one there was), or an analog
            # channel's (an airband row is the one with its frequency, #260; the airband rows from before that are
            # put right by the channel's label, Comms.fix_air). Every open, only the rows still without one: a
            # migration cut short is finished by the next start.
            from sizeup.sourcekeys import COUNTY
            self.db.execute("UPDATE radio_traffic SET system = ?, source = 'p25:' || ? || ':' || talkgroup "
                            "WHERE source = '' AND talkgroup IS NOT NULL", (COUNTY, COUNTY))
            self.db.execute("UPDATE radio_traffic SET system = 'airband', service = 'air', source = 'air:' || channel "
                            "WHERE source = '' AND talkgroup IS NULL AND mhz IS NOT NULL")
            self.db.execute("UPDATE radio_traffic SET system = 'analog', service = 'fire', ours = 1, "
                            "source = 'fm:' || channel WHERE source = '' AND talkgroup IS NULL AND mhz IS NULL")
            self.migrated.append("radio_traffic.source (every transmission's source, by its system)")
        radcols = {r["name"] for r in self.db.execute("PRAGMA table_info(radios)")}
        if radcols and "last_channel" not in radcols:        # where a radio was last heard (#163), 2026-10-14
            self.db.execute("ALTER TABLE radios ADD COLUMN last_channel TEXT NOT NULL DEFAULT ''")
        if radcols and "hint" not in radcols:                # its name as speech-to-text context or not (#639 models)
            self.db.execute("ALTER TABLE radios ADD COLUMN hint INTEGER")
        # another P25 system's ID ranges, an admin's (MRRS naming): a new table; the radios rows keep their keys
        # ("p25" the county's, "mdc" / "fleetsync" the fireground's), so nothing there moves
        self.db.execute(radios_mod.RANGES_SCHEMA)
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(operators)")}
        if not cols:
            return
        for col in ("email", "callsign"):
            if col not in cols:
                self.db.execute(f"ALTER TABLE operators ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
                self.migrated.append(f"operators.{col} (Cloudflare Access sign-in)")
        self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS operators_email ON operators(email) WHERE email != ''")
        # roles in tiers (2026-12-03, sizeup/rbac.py): every "admin" is a platform_admin. Checked on every open, like the
        # columns above: with none left it changes nothing, so running it again is safe (a standby replica never writes)
        if self.may_write() and self.db.execute("SELECT 1 FROM operators WHERE role = 'admin' LIMIT 1").fetchone():
            n = self.db.execute("UPDATE operators SET role = 'platform_admin' WHERE role = 'admin'").rowcount
            self.migrated.append(f"operators.role: {n} admin -> platform_admin")
        for col, decl in (("last_seen", "REAL"), ("last_ip", "TEXT NOT NULL DEFAULT ''"), ("last_ua", "TEXT NOT NULL DEFAULT ''"),
                          ("can_page", "INTEGER NOT NULL DEFAULT 0"),      # "can send incoming page" (#1229)
                          ("can_site", "INTEGER NOT NULL DEFAULT 0"),      # "add site information", from the app (#1327)
                          ("rig_unit", "TEXT NOT NULL DEFAULT ''"),        # whose rig their device is (#1285, cad/rigs.py)
                          ("rig_phone", "TEXT NOT NULL DEFAULT ''"),       # ... the one device chosen (its id)
                          ("rig_out", "TEXT NOT NULL DEFAULT ''")):        # ... the call it said "not in the rig" on
            if col not in cols:                          # when each was last seen (sizeup/cad/activity.py)
                self.db.execute(f"ALTER TABLE operators ADD COLUMN {col} {decl}")
        for col in ("company", "rank", "quals", "app_role", "rigs",
                    "primary_unit"):  # profiles (#1273), driver lists (#1393), the unit shown (#1438): old rows ''
            if col not in cols:
                self.db.execute(f"ALTER TABLE operators ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS operators_rig ON operators(rig_unit) WHERE rig_unit != ''")

    def _v2_to_v3(self, db) -> None:
        """unit_history.note: the reason given for out of service / unmanned. Old rows keep ''."""
        cols = {r["name"] for r in db.execute("PRAGMA table_info(unit_history)")}
        if "note" not in cols:
            db.execute("ALTER TABLE unit_history ADD COLUMN note TEXT NOT NULL DEFAULT ''")
            self.migrated.append("schema v2 -> v3 (unit history: out-of-service reason)")

    def _v3_to_v4(self, db) -> None:
        """Radio IDs, the communications log and its links to events; assignments.assigned_at
        (old rows: when dispatched, else when the event was accepted)."""
        if "units" not in {r["name"] for r in db.execute("PRAGMA table_info(events)")}:
            db.execute("ALTER TABLE events ADD COLUMN units TEXT NOT NULL DEFAULT ''")
        cols = {r["name"] for r in db.execute("PRAGMA table_info(assignments)")}
        if "assigned_at" not in cols:
            db.execute("ALTER TABLE assignments ADD COLUMN assigned_at REAL")
            db.execute("UPDATE assignments SET assigned_at = COALESCE(dispatched_at, (SELECT COALESCE(i.accepted_at, "
                       "i.created_at) FROM incidents i WHERE i.id = assignments.incident_id))")
        for stmt in RADIO_SCHEMA.split(";"):
            if stmt.strip():
                db.execute(stmt)
        self.migrated.append("schema v3 -> v4 (radio IDs, communications log)")

    def _v4_to_v5(self, db) -> None:
        """Settings: overrides over the data file, the audit log, operators. Safe to run again."""
        for stmt in SETTINGS_SCHEMA.split(";"):
            if stmt.strip():
                db.execute(stmt)
        self.migrated.append("schema v5 (settings: edits over the data file, audit log, operators)")

    def _v9_to_v10(self, db) -> None:
        """The department's own codes (its code sheet, 2026-10-07): unit statuses AQ, AV, DP ... OS.
        The old status codes become the new ones wherever a status is stored: the units, unit history
        (old and new), and the Settings edits keyed by status (unit_statuses items and order, status_flow
        rows and steps). The chronology's text ("E63 responding") is what was written: left as it is.
        Unit codes don't change; units off the sheet are retired by the data file (off the boards,
        history kept). A saved board layout (Settings) is redone on the new boards, keeping the edits it
        holds (order within a board, units moved to another board, units added). Every step checks
        first: running it again changes nothing."""
        done = []
        old_codes = list(V10_STATUS)
        marks = ",".join("?" * len(old_codes))
        case = "CASE {col} " + " ".join(f"WHEN '{o}' THEN '{n}'" for o, n in V10_STATUS.items()) + " END"
        n = db.execute(f"SELECT COUNT(*) FROM units WHERE status IN ({marks})", old_codes).fetchone()[0]
        if n:
            db.execute(f"UPDATE units SET status = {case.format(col='status')} WHERE status IN ({marks})", old_codes)
            done.append(f"{n} unit statuses")
        for col in ("old_status", "new_status"):
            n = db.execute(f"SELECT COUNT(*) FROM unit_history WHERE {col} IN ({marks})", old_codes).fetchone()[0]
            if n:
                db.execute(f"UPDATE unit_history SET {col} = {case.format(col=col)} WHERE {col} IN ({marks})", old_codes)
                done.append(f"{n} unit history {col.replace('_', ' ')}es")
        if db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'settings_overrides'").fetchone():
            done += self._v10_overrides(db)
        if done:
            now = self.clock()
            db.execute("INSERT INTO settings_audit (at, operator, section, key, old, new) VALUES (?, ?, ?, ?, ?, ?)",
                       (now, "", "system", "migration v10", "old unit status codes",
                        "the department's codes (" + ", ".join(f"{o} -> {n}" for o, n in V10_STATUS.items()) + "): "
                        + "; ".join(done)))
        self.migrated.append("schema v10 (the department's own codes: unit statuses "
                             + ", ".join(f"{o} -> {n}" for o, n in V10_STATUS.items()) + ")"
                             + (": " + "; ".join(done) if done else ": nothing to change"))

    def _v10_overrides(self, db) -> list[str]:
        """The Settings edits that name a status (or the old boards), mapped to the new codes."""
        done = []
        st = lambda c: V10_STATUS.get(c, c)

        def put(sec, key, val):
            db.execute("INSERT INTO settings_overrides (section, key, value, updated_at, operator) VALUES (?, ?, ?, ?, ?) "
                       "ON CONFLICT(section, key) DO UPDATE SET value = excluded.value", (sec, key, json.dumps(val), self.clock(), ""))

        def drop(sec, key):
            db.execute("DELETE FROM settings_overrides WHERE section = ? AND key = ?", (sec, key))
        rows = {(r["section"], r["key"]): json.loads(r["value"])
                for r in db.execute("SELECT section, key, value FROM settings_overrides")}
        for sec in ("unit_statuses", "status_flow"):
            for (s_, key), val in list(rows.items()):
                if s_ != sec:
                    continue
                new_key = st(key)
                new_val = val
                if sec == "status_flow" and isinstance(val, list):
                    new_val = list(dict.fromkeys(st(c) for c in val))
                if sec == "unit_statuses" and key == "_order" and isinstance(val, list):
                    new_val = list(dict.fromkeys(st(c) for c in val))
                if new_key == key and new_val == val:
                    continue
                if new_key != key and (sec, new_key) in rows:
                    done.append(f"{sec} edit {key} left as it is ({new_key} is edited too)")
                    continue
                if new_key != key:
                    drop(sec, key)
                    rows.pop((sec, key))
                put(sec, new_key, new_val)
                rows[(sec, new_key)] = new_val
                done.append(f"Settings {sec} {key}" + (f" -> {new_key}" if new_key != key else " (codes)"))
        L = self.lists
        for code in V10_RETIRED_UNITS:                    # an edited unit the data file now retires: retired too
            v = rows.get(("units", code))
            if isinstance(v, dict) and not v.get("deleted") and not v.get("retired"):
                put("units", code, dict(v, retired=True))
                done.append(f"Settings unit {code} retired (not on the department's sheet)")
        layout = rows.get(("units", "_boards"))
        if isinstance(layout, list):
            new = v10_layout(layout, L.unit_boards, rows)
            base = [{"id": b["id"], "title": b["title"], "units": list(b["units"]), **lists_mod.board_meta(b)}
                    for b in L.unit_boards]
            if new != layout:
                if new == base:
                    drop("units", "_boards")
                else:
                    put("units", "_boards", new)
                done.append("Settings board layout redone on the new boards (its edits kept)")
        return done

    def _v1_to_v2(self, db) -> None:
        """The sheet's vocabulary: numbers 26-000001, TYPE/SUBTYPE, caller fields, dispositions,
        emergency / non-emergency, unit codes and statuses from the data file. Old default run
        cards are replaced by the new defaults (seeded after); an edited one is kept under its new
        key when there is one."""
        L = self.lists
        for col in ("subtype", "type_note", "caller_name", "caller_address", "phone", "disposition", "received_via"):
            db.execute(f"ALTER TABLE incidents ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        db.execute("ALTER TABLE incidents ADD COLUMN emergency INTEGER NOT NULL DEFAULT 1")
        db.execute("ALTER TABLE incidents ADD COLUMN until_at REAL")
        db.execute("ALTER TABLE incidents RENAME COLUMN narrative TO remarks")
        db.execute("ALTER TABLE dispatches ADD COLUMN kind TEXT NOT NULL DEFAULT 'dispatch'")
        via = "60 CONTROL" if "60 CONTROL" in L.received_codes else ""
        db.execute(SCHEMA[SCHEMA.index("CREATE TABLE unit_history"):SCHEMA.index("CREATE TABLE dispatches")])
        for r in db.execute("SELECT id, number, type, status, source FROM incidents").fetchall():
            number = r["number"]
            if number and (m := re.fullmatch(r"PCFD-(\d{4})-(\d+)", number)):
                number = event_number(int(m.group(1)), int(m.group(2)))
            typ, sub = V1_TYPES.get(r["type"], ("", ""))
            try:
                L.check_type(typ, sub)
            except ValueError:
                typ, sub = "", ""
            note = "" if typ else (f"was {r['type']!r} before the sheet's types: pick the type" if r["type"] else "")
            status = {"pending": "queued"}.get(r["status"], r["status"])
            if status == "active" and not db.execute("SELECT 1 FROM assignments WHERE incident_id = ? AND cleared_at IS NULL",
                                                     (r["id"],)).fetchone():
                status = "pending"
            db.execute("UPDATE incidents SET number = ?, type = ?, subtype = ?, type_note = ?, status = ?, emergency = ?, "
                       "received_via = ? WHERE id = ?",
                       (number, typ, sub, note, status, int(L.is_emergency(typ, sub)),
                        via if r["source"] == "60 Control page" else "", r["id"]))
        for col, decl in (("spoken", "TEXT NOT NULL DEFAULT ''"), ("title", "TEXT NOT NULL DEFAULT ''"),
                          ("board", "TEXT NOT NULL DEFAULT ''"), ("department", "TEXT NOT NULL DEFAULT ''"),
                          ("mutual_aid", "INTEGER NOT NULL DEFAULT 0")):
            db.execute(f"ALTER TABLE units ADD COLUMN {col} {decl}")
        for u in db.execute("SELECT id, name, kind, status FROM units").fetchall():
            status = L.status_for(V1_STATUS_ROLES.get(u["status"], "dispatched"))
            db.execute("UPDATE units SET name = ?, kind = ?, status = ? WHERE id = ?",
                       (v1_unit_code(u["name"]), "marine" if u["kind"] == "boat" else u["kind"], status, u["id"]))
        db.execute("UPDATE run_card_slots SET kind = 'marine' WHERE kind = 'boat'")
        for s in db.execute("SELECT rowid, unit FROM run_card_slots WHERE unit != ''").fetchall():
            db.execute("UPDATE run_card_slots SET unit = ? WHERE rowid = ?", (v1_unit_code(s["unit"]), s["rowid"]))
        db.execute("DELETE FROM run_cards WHERE is_default = 1")
        for c in db.execute("SELECT id, type FROM run_cards").fetchall():
            typ, sub = V1_TYPES.get(c["type"], ("", ""))
            k = lists_mod.key(typ, sub)
            if typ and not db.execute("SELECT 1 FROM run_cards WHERE type = ?", (k,)).fetchone():
                db.execute("UPDATE run_cards SET type = ?, spoken = '' WHERE id = ?", (k, c["id"]))
                self.migrated.append(f"run card {c['type']!r} is now {k}")
            else:
                db.execute("DELETE FROM run_cards WHERE id = ?", (c["id"],))
                self.migrated.append(f"run card {c['type']!r} removed: no matching sheet TYPE (re-enter it)")
        db.execute("DELETE FROM run_card_slots WHERE card_id NOT IN (SELECT id FROM run_cards)")
        self.migrated.insert(0, "schema v1 -> v2 (the sheet's numbers, types, unit codes and statuses)")

    # -- plumbing -----------------------------------------------------------------------------------

    @property
    def may_write(self):
        """May this process write the file now (the hub's fence, sizeup/fence.py; always True without one)?"""
        return getattr(self, "_may_write", None) or self.db.may_write

    @may_write.setter
    def may_write(self, fn) -> None:
        self._may_write = self.db.may_write = fn

    @property
    def rev(self) -> int:
        return self._rev

    @rev.setter
    def rev(self, v: int) -> None:
        """Any change of rev (a commit, or a module's own `store.rev += 1`) moves state_rev too: only tx() itself, for a
        transaction that called quiet_for_state(), moves rev alone."""
        self._rev = v
        self.state_rev += 1

    def quiet_for_state(self) -> None:
        """In an open tx(), by its own thread: what this transaction writes is no part of the console's state (Cad.state
        never reads it), so its commit moves rev (the Radio page, comms_rev, every per-rev cache) and not state_rev.
        The caller vouches for every row the transaction wrote."""
        if not self.db.in_transaction:
            raise RuntimeError("quiet_for_state: only inside an open tx()")
        self._state_quiet = True

    def tx(self):
        """`with store.tx() as db:` one transaction under the lock."""
        store = self

        class _Tx:
            def __enter__(self):
                store.lock.acquire()
                try:
                    store.db.execute("BEGIN IMMEDIATE")
                    # what the connection had changed before: a transaction that changed no row (a feed's list with
                    # nothing new, an expiry with nothing due) is no CAD change, so no rev (#446: each bump rebuilds
                    # the whole console state and makes every open page ask again)
                    self.changes0 = store.db.total_changes
                    store._state_quiet = False
                except BaseException:
                    # Busy past the timeout, or a transaction already open: __exit__ never runs for a failed
                    # __enter__, so the lock is given back here (else every later write waits on it forever).
                    store.lock.release()
                    raise
                return store.db

            def __exit__(self, et, e, tb):
                done = keep = False
                try:
                    if et:
                        # The caller's error is the one raised: a ROLLBACK that fails too (FULL, IOERR: SQLite may
                        # have rolled back by itself already) never replaces it.
                        if store.db.in_transaction:
                            try:
                                store.db.execute("ROLLBACK")
                            except Exception:  # noqa: BLE001
                                pass
                    else:
                        # not ours any more, or a write in it refused or skipped (#501): rolled back, no rev, the
                        # rollback hook, and FencedWrite to the caller, bookkeeping or not (an end is never a quiet
                        # "committed"). Raised below, once the lock is given back.
                        keep = store.may_write() and not getattr(store.db, "tainted", False)
                        if not keep:
                            if store.db.in_transaction:
                                try:
                                    store.db.execute("ROLLBACK")
                                except Exception:  # noqa: BLE001
                                    pass
                        else:
                            try:
                                store.db.execute("COMMIT")
                            except BaseException:
                                # IOERR, FULL, BUSY, or the guard's FencedWrite (the lease ran out just now: it has
                                # rolled back already): a transaction still open on the connection is rolled back
                                # here, else the next autocommit write (meta_put, a prune) silently joins it after
                                # the lock is released. The COMMIT's error is the one raised.
                                if store.db.in_transaction:
                                    try:
                                        store.db.execute("ROLLBACK")
                                    except Exception:  # noqa: BLE001
                                        pass
                                raise
                            done = not store.db.in_transaction       # (a COMMIT that took)
                    if done and store.db.total_changes != self.changes0:
                        if store._state_quiet:
                            store._rev += 1             # rev alone: the console's state has nothing new
                        else:
                            store.rev += 1
                finally:
                    store._state_quiet = False
                    # What rides on a transaction without being part of it (the Radio page's change notes,
                    # sizeup/cad/comms.py): told only once the write is committed, or that it was not. Best effort:
                    # nothing it does or fails at reaches the caller, whose data is stored (or rolled back) by now.
                    if done:
                        for fn in store.commit_listeners:    # (a poke: it sets an Event and returns)
                            try:
                                fn()
                            except Exception:  # noqa: BLE001
                                pass
                    hook = store.after_commit if done else store.after_rollback
                    try:
                        if hook is not None:
                            hook()
                    except Exception:  # noqa: BLE001
                        pass
                    finally:                         # even a KeyboardInterrupt in a hook never keeps the lock
                        store.lock.release()
                if not et and not keep:
                    refuse("a transaction")
                return False
        return _Tx()

    def _look_end(self) -> None:
        """look()'s connection closed for good, before the writer (however that is closed): the writer's close is then
        the file's last one, which checkpoints and removes the WAL (a tidy stop: a takeover never counts on it,
        Litestream has the file open by then)."""
        with self._look_lock:
            look, self._look, self._look_shut = self._look, None, True
            if look is not None:
                look.close()

    def shutdown(self) -> None:
        """The connection closed, under the lock (no write is cut off halfway). Again: nothing. (Not close(): that one
        closes an incident.)"""
        with self.lock:
            if not self._closed:
                self._closed = True
                self.db.close()

    def meta_get(self, key: str) -> str | None:
        with self.lock:
            r = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return r[0] if r else None

    def meta_put(self, key: str, value: str) -> None:
        """A small value (AWS usage, the vocabulary's state): written at once, not a CAD change (no rev)."""
        with self.lock:
            self.db.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                            (key, value))

    def counter_take(self, key: str, limit: int) -> tuple[bool, int]:
        """Count one use of `key` unless `limit` (0 = none) is already reached: (taken, the count now). The read and
        the write are one step under the lock, so two requests never both take the last one. A fenced hub raises
        FencedWrite (nothing written): the caller treats that as "no"."""
        with self.lock:
            r = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            n = int(r[0]) if r and str(r[0]).isdigit() else 0
            if limit and n >= limit:
                return False, n
            self.db.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                            (key, str(n + 1)))
            return True, n + 1

    def q(self, sql: str, args=()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args)]

    def look(self, sql: str, args=()) -> list[dict]:
        """q() for the background's long reads (the audio retention's): what is committed, on a read-only connection of
        its own, so no page waits for them on the store's lock. Never inside a tx() that has to see its own writes."""
        if self.path == ":memory:":
            return self.q(sql, args)
        with self._look_lock:
            if self._look is None:
                if self._look_shut:
                    raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
                db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
                db.row_factory = sqlite3.Row
                db.execute(f"PRAGMA busy_timeout = {BUSY_MS}")
                db.execute("PRAGMA query_only = 1")
                self._look = db
            return [dict(r) for r in self._look.execute(sql, args)]

    def one(self, sql: str, args=()) -> dict | None:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def _event(self, db, iid, kind: str, text: str, operator: str = "", uid=None, at=None, units: str = "",
               places: str = "", label: str | None = None) -> None:
        """A timeline line. label None: AFTER_CLOSE when the event is closed (or dismissed) as it is written (but the
        close, a reopen or an emergency: LIVE_KINDS), else live ('')."""
        if label is None:
            label = ""
            if iid is not None and kind not in LIVE_KINDS:
                r = db.execute("SELECT status FROM incidents WHERE id = ?", (iid,)).fetchone()
                if r is not None and r[0] in ("closed", "dismissed"):
                    label = AFTER_CLOSE
        db.execute("INSERT INTO events (incident_id, unit_id, at, kind, text, operator, units, places, label) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (iid, uid, self.clock() if at is None else at, kind, text, operator, units, places, label))

    def _history(self, db, uid: int, old: str, new: str, iid, operator: str, at: float, note: str = "",
                 hand: bool = False) -> None:
        cur = db.execute("INSERT INTO unit_history (at, unit_id, old_status, new_status, incident_id, operator, note) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?)", (at, uid, old, new, iid, operator, note))
        if hand:
            db.execute("INSERT INTO unit_hand (history_id) VALUES (?)", (cur.lastrowid,))

    # -- leaving a call, back in quarters (offcall.py, #1655) --------------------------------------

    def _quarters_for(self, u) -> str:
        """The At quarters status of a rig of ours (u: a units row), '' for any other unit or with none set."""
        L, q = self.lists, self.quarters_status()
        return q if q and offcall.ours(L, u) and q in L.unit_statuses_for(u["name"], u["board"]) and L.role(q) == "free" else ""

    @staticmethod
    def _rows(db):
        return lambda sql, args=(): db.execute(sql, args).fetchall()

    def _leaving(self, db, uid: int, iid, now: float) -> tuple[str, bool]:
        """(the free status a unit gets off call iid, is it a person's)."""
        L = self.lists
        u = dict(db.execute("SELECT * FROM units WHERE id = ?", (uid,)).fetchone())
        free, q = L.free_for(u["name"], u["board"]), self._quarters_for(u)
        rows = self._rows(db)
        if not q or iid is None or offcall.went(rows, L, uid, iid, self.feed_aliases()) or offcall.out_from(
                rows, L, uid, iid, APP_OPS, self.feed_aliases()):
            return free, False
        hand, out = "", False
        h = offcall.before(self._rows(db), L, uid, iid)
        if h is not None:
            if offcall.is_hand(self._rows(db), h, APP_OPS, self._old_hand):
                hand = h["new_status"]
            else:
                out = (h["new_status"] == free and h["incident_id"] not in (None, iid)
                       and now - h["at"] < (self.back_s() or offcall.AWAY_S) and offcall.went(rows, L, uid, h["incident_id"], self.feed_aliases()))
        return offcall.left_to(False, free, q, hand, out)

    def _hand_back(self, db, uid: int, iid: int, status: str) -> bool:
        """Is status, restored as it was before this call, one a person had set?"""
        h = offcall.before(self._rows(db), self.lists, uid, iid)
        return h is not None and h["new_status"] == status and offcall.is_hand(self._rows(db), h, APP_OPS, self._old_hand)

    def _know_hand(self, iid: int) -> None:
        """Before a close's transaction: the slow answers _leaving will want (older rows), on the look() connection."""
        for a in self.look("SELECT unit_id FROM assignments WHERE incident_id = ? AND cleared_at IS NULL", (iid,)):
            h = offcall.before(self.look, self.lists, a["unit_id"], iid)
            if h is not None:
                offcall.is_hand(self.look, h, APP_OPS, self._old_hand)

    def status_by_hand(self, uid: int) -> bool:
        """Is the unit's latest status one a person set (not a release, not automation)?"""
        h = self.one("SELECT * FROM unit_history WHERE unit_id = ? ORDER BY id DESC LIMIT 1", (uid,))
        return h is not None and offcall.is_hand(self.q, h, APP_OPS, self._old_hand)

    def _drive_back_s(self, u) -> float | None:
        """The drive home from the call this release took it off (margin and all): None where it never went to it,
        the call has no point, or its station none."""
        c = self.look("SELECT a.incident_id, i.lat, i.lon FROM assignments a JOIN incidents i ON i.id = a.incident_id "
                      f"WHERE a.unit_id = ? AND a.cleared_at = ? AND NOT {assumed('a')} ORDER BY a.id DESC LIMIT 1",
                      (u["id"], u["status_at"]))
        if not c or c[0]["lat"] is None or c[0]["lon"] is None or not offcall.went(
                self.look, self.lists, u["id"], c[0]["incident_id"], self.feed_aliases()):
            return None
        return self.home_window(self.lists.station(u["name"]), [c[0]["lon"], c[0]["lat"]])

    def to_quarters(self, trips: dict | None = None, away: set | frozenset = frozenset()) -> list[str]:
        """Rigs of ours Available long enough after automation released them, or whose device is at the firehouse
        (trips: unit id -> the clear it came home from, rigs.py), set At quarters. away: the unit ids a fresh position
        has away from their firehouse, which no timer sets. Otherwise from stored rows alone; the leader only. -> their
        names."""
        if not self.may_write() or not self.quarters_status():
            return []
        now, back_s, trips = self.clock(), self.back_s(), trips or {}
        key = (self.state_rev, self.quarters_status(), back_s, tuple(sorted(trips.items())), tuple(sorted(away)))
        if self._back is not None and self._back[0] == key and now < self._back[1]:
            return []
        out, later, todo = [], float("inf"), []
        # (look(): the background's read, no page waits on it; one query: each Available unit off every call, its latest
        # history row and clear)
        for u in self.look(
                "SELECT u.*, h.id AS hid, h.at AS set_at, h.operator AS set_by, (SELECT MAX(cleared_at) FROM assignments a "
                f"WHERE a.unit_id = u.id AND NOT {assumed('a')}) AS clear FROM units u JOIN unit_history h ON h.id = "
                "(SELECT MAX(id) FROM unit_history WHERE unit_id = u.id) WHERE u.board = 'main' AND u.status = ? AND "
                "h.new_status = u.status AND u.status_at IS NOT NULL AND NOT EXISTS (SELECT 1 FROM assignments a WHERE a.unit_id = u.id AND "
                "a.cleared_at IS NULL) ORDER BY u.sort, u.id", (self.lists.status_for("free"),)):
            q = self._quarters_for(u)
            if not q:
                continue
            hand = offcall.is_hand(self.look, {"id": u["hid"], "unit_id": u["id"], "at": u["set_at"], "operator": u["set_by"]},
                                    APP_OPS, self._old_hand)
            said = offcall.heard(self.look, u["id"], u["status_at"])     # heard out since: from then, not home
            since = u["status_at"] if said is None else said
            cleared = trips.get(u["id"])
            arrived = said is None and cleared is not None and cleared == u["clear"]
            if u["id"] in away and not arrived:
                continue                                                 # (looked at again when away changes)
            back = back_s
            if said is None and not hand and back_s > 0 and u["status_at"] == u["clear"]:
                drive = self._drive_back_s(u)
                back = back_s if drive is None else min(back_s, drive)
            if offcall.due(since, now, back, arrived, hand, hand and u["set_at"] != u["clear"]):
                todo.append((u, q))
            elif not hand and back > 0:
                later = min(later, since + back)
        if todo:
            with self.tx() as db:
                for u, q in todo:
                    if db.execute("UPDATE units SET status = ?, status_at = ? WHERE id = ? AND status = ? AND status_at = ?",
                                  (q, now, u["id"], u["status"], u["status_at"])).rowcount:
                        self._history(db, u["id"], u["status"], q, None, offcall.OP, now)
                        out.append(u["name"])
        # (the key from before the look: a release committed since, by any thread, is looked at next time)
        self._back = (key, later)
        return out

    # -- units ------------------------------------------------------------------------------------

    def sync_units(self) -> int:
        """The boards from the data file: a unit not in the table is added (available); every
        unit's kind, spoken name, title, spare flag and board position follow the file (there is
        no unit editor: the file is the roster). A unit no longer on the boards keeps its row and
        history, off the boards. A status the file no longer lists becomes the nearest one.
        Returns how many units were added."""
        L = self.lists
        free, dispatched = L.status_for("free"), L.status_for("dispatched")
        now = self.clock()
        added = 0
        with self.tx() as db:
            have = {r["name"]: r for r in db.execute("SELECT * FROM units")}
            on_boards = set()
            for code, board, sort in L.board_units():
                on_boards.add(code)
                u = L.unit(code)
                vals = (u["kind"], u["spoken"], u["title"], int(u["spare"]), u["department"], int(u["mutual_aid"]), board, sort)
                if code in have:
                    db.execute("UPDATE units SET kind = ?, spoken = ?, title = ?, spare = ?, department = ?, mutual_aid = ?, "
                               "board = ?, sort = ? WHERE id = ?", (*vals, have[code]["id"]))
                else:
                    db.execute("INSERT INTO units (name, kind, spoken, title, spare, department, mutual_aid, board, sort, "
                               "status, status_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (code, *vals, free, now))
                    added += 1
            for name, r in have.items():
                if name not in on_boards:
                    db.execute("UPDATE units SET board = '', sort = ? WHERE id = ?", (100000 + r["id"], r["id"]))
                if r["status"] not in L.status_ids:
                    busy = db.execute("SELECT 1 FROM assignments WHERE unit_id = ? AND cleared_at IS NULL", (r["id"],)).fetchone()
                    db.execute("UPDATE units SET status = ? WHERE id = ?", (dispatched if busy else free, r["id"]))
        return added

    def units(self) -> list[dict]:
        rows = self.q("SELECT u.*, a.incident_id, i.number AS incident_number, a.assigned_at FROM units u "
                      "LEFT JOIN assignments a ON a.id = (SELECT MAX(id) FROM assignments b WHERE b.unit_id = u.id "
                      "AND b.cleared_at IS NULL) "     # one row per unit: a placeholder on several calls shows its latest
                      "LEFT JOIN incidents i ON i.id = a.incident_id ORDER BY u.sort, u.id")
        maybe, firm = {}, {}
        for r in self.q(                                 # (CROSS JOIN: from the open assignments, never every old row)
                "SELECT a.unit_id, a.enroute_at, a.onscene_at, f.prev, f.firm_at FROM assignments a CROSS JOIN full_rigs f "
                "ON f.assignment_id = a.id WHERE a.cleared_at IS NULL"):
            if r["firm_at"] is not None:
                firm[r["unit_id"]] = r["firm_at"]
            elif r["enroute_at"] is None and r["onscene_at"] is None:
                maybe[r["unit_id"]] = r["prev"]
        for r in rows:
            if r["id"] in firm:
                r["firm_at"] = firm[r["id"]]            # added by the rule, then really on it from then (rigs.py)
            r["assumed"] = r["id"] in maybe             # on its call only by the full department rule (fulldept.py)
            if r["assumed"]:
                r["assumed_from"] = maybe[r["id"]]      # the free status it had: where the maps keep it
            r["incident_ids"] = [r["incident_id"]] if r["incident_id"] else []
            r["placeholder"] = self.lists.placeholder(r["name"])
            if r["placeholder"]:                         # the one status offered for it (cad.js)
                r["quarters"] = self.placeholder_free(r["name"], r["board"])
        if any(r["placeholder"] for r in rows if r["incident_id"]):     # one on several calls: all of them
            on: dict[int, list[int]] = {}
            for a in self.q("SELECT unit_id, incident_id FROM assignments WHERE cleared_at IS NULL ORDER BY id"):
                on.setdefault(a["unit_id"], []).append(a["incident_id"])
            for r in rows:
                r["incident_ids"] = on.get(r["id"], [])
        for r in rows:
            r["spare"], r["mutual_aid"] = bool(r["spare"]), bool(r["mutual_aid"])
            r["response"] = self.lists.response(r["name"])       # fire | mutual_aid | agency
            r["status_set"] = self.lists.agency_set(r["name"], r["board"])   # another agency's: its statuses (#219)
            r["third_party"] = self.lists.third_party(r["name"], r["board"])    # keyholder, utility, police: never Responding on add
            r["start"] = list(self.lists.start_statuses(r["name"], r["board"]))  # what Add unit puts it on as (DP; DO)
            r["station"] = self.lists.station(r["name"])    # home firehouse: the data file, or Settings
        return rows

    def last_clears(self, since: float) -> dict[int, dict]:
        """unit id -> the latest call it cleared since then, reached or not {incident_id, number, lat, lon,
        assigned_at, enroute_at, cleared_at, onscene_at} (rigs.py: a device shares on the way back from any call)."""
        rows = self.q("SELECT a.unit_id, a.incident_id, a.assigned_at, a.enroute_at, a.cleared_at, a.onscene_at, i.number, i.lat, i.lon "
                      "FROM assignments a "
                      "JOIN incidents i ON i.id = a.incident_id WHERE a.cleared_at >= ? "
                      f"AND NOT {assumed('a')} ORDER BY a.cleared_at, a.id", (since,))   # (one that never went: no way back)
        return {r["unit_id"]: r for r in rows}           # the latest wins

    def manning_clears(self, since: float, later: list[str], app_taken: float) -> list[dict]:
        """For the manned rigs (sizeup/manning.py), oldest first: every call cleared since then, {unit_id,
        incident_id, assigned_at, cleared_at, closed_at, went: an en route or on location time (the app's own word stamps none), or
        one of the statuses `later` on the call}. Without the full department rigs nothing says went, and those only
        the app put on and took off again within `app_taken`."""
        marks = ",".join("?" * len(later))
        return self.q(
            "SELECT a.unit_id, a.incident_id, a.assigned_at, a.cleared_at, i.closed_at, (a.enroute_at IS NOT NULL OR a.onscene_at IS "
            "NOT NULL OR EXISTS (SELECT 1 FROM unit_history h WHERE h.id IN (SELECT id FROM unit_history WHERE unit_id "
            "= a.unit_id ORDER BY id DESC LIMIT 60) AND h.incident_id = a.incident_id AND h.new_status IN "
            f"({marks}))) AS went FROM assignments a JOIN incidents i ON i.id = a.incident_id WHERE a.cleared_at >= ? "
            f"AND NOT {assumed('a')} AND NOT ({app_only('a')} AND a.cleared_at - a.assigned_at <= ?) "
            "ORDER BY a.cleared_at, a.id", (*later, since, app_taken))

    def runs_of(self, units: list[str], after: float) -> list[dict]:
        """{unit, assigned_at, cleared_at} of every call these units (by code) are on, or came off after `after`."""
        return self.q("SELECT u.name AS unit, a.assigned_at, a.cleared_at FROM units u JOIN assignments a ON "
                      f"a.unit_id = u.id WHERE u.name IN ({','.join('?' * len(units))}) AND "
                      "(a.cleared_at IS NULL OR a.cleared_at > ?)", (*units, after))

    def manning_history(self, since: float) -> list[dict]:
        """The newest status changes of every unit that cleared a call since then, oldest first; not those of the
        full department rule taking a rig off (no report of the unit's)."""
        return self.q(
            "SELECT h.unit_id, h.new_status, h.at, h.incident_id, h.operator FROM (SELECT DISTINCT unit_id FROM "
            "assignments WHERE cleared_at >= ?) c JOIN unit_history h ON h.unit_id = c.unit_id AND h.id IN (SELECT id "
            "FROM unit_history WHERE unit_id = c.unit_id ORDER BY id DESC LIMIT 60) WHERE NOT EXISTS (SELECT 1 FROM "
            "full_rigs f JOIN assignments x ON x.id = f.assignment_id WHERE f.taken_at = h.at AND x.unit_id = "
            "h.unit_id) ORDER BY h.id", (since,))

    def recent_clears(self, since: float) -> dict[int, dict]:
        """unit id -> the latest call it cleared since then, having been on location there
        {incident_id, number, lat, lon, cleared_at} (where a returning rig drives home from:
        sizeup/cad/mapview.py locate()). A call it was cancelled from en route doesn't count."""
        return {k: r for k, r in self.last_clears(since).items() if r["onscene_at"] is not None}

    def on_location(self, ids: list[int]) -> list[dict]:
        """Every time a unit went on location at these calls, {incident_id, unit, kind, onscene_at, cleared_at} (the
        maps' parking order: sizeup/cad/streetspot.py)."""
        return self.q("SELECT a.incident_id, u.name AS unit, u.kind, a.onscene_at, a.cleared_at FROM assignments a "
                      f"JOIN units u ON u.id = a.unit_id WHERE a.incident_id IN ({','.join('?' * len(ids))}) "
                      "AND a.onscene_at IS NOT NULL ORDER BY a.onscene_at, a.id", tuple(ids))

    def unit(self, uid: int) -> dict:
        u = next((u for u in self.units() if u["id"] == uid), None)
        if u is None:
            raise CadError(f"no unit {uid}")
        return u

    def _take_command(self, db, iid: int, uid: int, name: str, operator: str, now: float) -> tuple[str, list[str]]:
        """uid takes incident command on iid (user, 2026-10-08: "there also can only be one inc commander, so
        the option should minus from others if its set on someone new"): whoever held it there goes back to
        on location, the status command is taken from, in the caller's transaction.
        -> ("Command: E63 (from 2392)", the units relieved)."""
        L = self.lists
        back = next((s["code"] for s in L.unit_statuses if s.get("role") == "onscene" and not s.get("retired")
                     and s["code"] != L.command_status), L.status_for("onscene"))
        held = db.execute("SELECT u.id, u.name, u.status FROM assignments a JOIN units u ON u.id = a.unit_id "
                          "WHERE a.incident_id = ? AND a.cleared_at IS NULL AND u.status = ? AND u.id != ? ORDER BY a.id",
                          (iid, L.command_status, uid)).fetchall()
        for h in held:
            db.execute("UPDATE units SET status = ?, status_at = ? WHERE id = ?", (back, now, h["id"]))
            self._history(db, h["id"], h["status"], back, iid, operator, now, f"command to {name}")
        was = [h["name"] for h in held]
        return f"Command: {name}" + (f" (from {', '.join(was)})" if was else ""), was

    def _release_placeholders(self, db, iid, uid: int, status: str, operator: str, now: float) -> list[str]:
        """A unit of a department signed on or responds on this call (status: an en route / on location one): that
        department's placeholders on it (Lists.placeholder: "department dispatched, no unit yet") go back to the
        in-quarters status (else their free one), in the caller's transaction, one terse line each ("DPTA at quarters:
        E60 responding"). Whatever set the status: the feed, a page, the radio, a person. -> the placeholders released."""
        L = self.lists
        if not iid or L.role(status) not in ("enroute", "onscene"):
            return []
        me = db.execute("SELECT name FROM units WHERE id = ?", (uid,)).fetchone()
        dept = L.department_of(me["name"]) if me is not None and not L.placeholder(me["name"]) else ""
        if not dept:
            return []
        out = []
        for r in db.execute("SELECT a.id AS aid, u.id, u.name, u.board, u.status FROM assignments a JOIN units u ON u.id = a.unit_id "
                            "WHERE a.incident_id = ? AND a.cleared_at IS NULL AND u.id != ? ORDER BY a.id", (iid, uid)).fetchall():
            if not L.placeholder(r["name"]) or L.department_of(r["name"]) != dept:
                continue
            db.execute("UPDATE assignments SET cleared_at = ? WHERE id = ?", (now, r["aid"]))
            db.execute("INSERT INTO placeholder_releases (incident_id, placeholder_id, assignment_id, by_unit_id, at) "
                       "VALUES (?, ?, ?, ?, ?)", (iid, r["id"], r["aid"], uid, now))
            free = self._placeholder_off(db, r, iid, operator, now, f"{me['name']} signed on")
            said = L.status_phrase(free, r["name"], r["board"]) if free else "off this call"
            self._event(db, iid, "status", f"{r['name']} {said}: {me['name']} {L.status_phrase(status, me['name'])}",
                        operator, r["id"], now)
            out.append(r["name"])
        return out

    def placeholder_free(self, name: str, board: str | None = None) -> str:
        """The one free status a placeholder takes: in quarters (Settings > Dispatch), else its free one."""
        L = self.lists
        q = self.quarters_status()
        return q if q in L.unit_statuses_for(name, board) and L.role(q) == "free" else L.free_for(name, board)

    def _placeholder_off(self, db, r, iid, operator: str, now: float, note: str = "") -> str:
        """A placeholder just cleared off one call (r: its units row: id, name, board, status): back to the in-quarters
        status (else its free one) once it is on no other call; still on one, it stays Dispatched. -> the status it
        went to, '' when it stays."""
        L = self.lists
        if db.execute("SELECT 1 FROM assignments WHERE unit_id = ? AND cleared_at IS NULL", (r["id"],)).fetchone():
            return ""
        free = self.placeholder_free(r["name"], r["board"])
        if r["status"] != free and L.role(r["status"]) != "oos":
            db.execute("UPDATE units SET status = ?, status_at = ?, out_of_service = '' WHERE id = ?", (free, now, r["id"]))
            self._history(db, r["id"], r["status"], free, iid, operator, now, note)
        return free

    def placeholder_off_call(self, iid: int, uid: int, operator: str = "", why: str = "") -> bool:
        """A placeholder taken off this one call (the call's in service, an undone dispatch): its other calls keep it.
        -> whether it was on the call."""
        now = self.clock()
        with self.tx() as db:
            r = db.execute("SELECT a.id AS aid, u.id, u.name, u.board, u.status FROM assignments a JOIN units u ON u.id = a.unit_id "
                           "WHERE a.incident_id = ? AND a.unit_id = ? AND a.cleared_at IS NULL", (iid, uid)).fetchone()
            if r is None:
                return False
            db.execute("UPDATE assignments SET cleared_at = ? WHERE id = ?", (now, r["aid"]))
            free = self._placeholder_off(db, r, iid, operator, now, why)
            said = self.lists.status_phrase(free, r["name"], r["board"]) if free else "off this call"
            self._event(db, iid, "status", f"{r['name']} {said}" + (f" ({why})" if why else ""), operator, uid, now)
        self._unassigned(iid)
        return True

    def dept_signed_on(self, iid: int, ph: str, ever: bool = True, db=None) -> bool:
        """A unit (not a placeholder) of placeholder ph's department that signed on or responded on this call (an en route
        or on location time; ever: cleared since too, else on it now)."""
        L = self.lists
        dept = L.department_of(ph)
        sql = ("SELECT u.name FROM assignments a JOIN units u ON u.id = a.unit_id WHERE a.incident_id = ? "
               "AND (a.enroute_at IS NOT NULL OR a.onscene_at IS NOT NULL)" + ("" if ever else " AND a.cleared_at IS NULL"))
        if db is not None:                     # inside the caller's tx(): its lock is held already
            rows = db.execute(sql, (iid,)).fetchall()
        else:
            with self.lock:
                rows = self.db.execute(sql, (iid,)).fetchall()
        return bool(dept) and any(not L.placeholder(r["name"]) and L.department_of(r["name"]) == dept for r in rows)

    # -- full department rigs (fulldept.py) -----------------------------------------------------------------

    def _firm(self, db, aid: int, now: float) -> None:
        """In the caller's transaction (a feed's, a person's): a fault here never takes their write with it."""
        try:
            db.execute("UPDATE full_rigs SET firm_at = ? WHERE assignment_id = ? AND firm_at IS NULL", (now, aid))
        except sqlite3.Error as e:
            self.log(f"CAD: full department: {type(e).__name__}")
        self._app_confirm(db, aid, now)

    def app_firm(self, aid: int, person: str, seq: int) -> bool:
        """An assumed rig made firm on the word of one person in it: marked as only the app's word, as one it put on
        (app_units). False: it is not assumed, nothing written."""
        now = self.clock()
        with self.tx() as db:
            r = db.execute("SELECT u.status FROM assignments a JOIN units u ON u.id = a.unit_id WHERE a.id = ? AND "
                           f"a.cleared_at IS NULL AND {assumed('a')}", (aid,)).fetchone()
            if r is None:
                return False
            self._firm(db, aid, now)
            db.execute("INSERT OR REPLACE INTO app_units (assignment_id, person, seq, added_at) VALUES (?, ?, ?, ?)",
                       (aid, person, seq, now))
            db.execute("INSERT OR REPLACE INTO app_firmed (assignment_id, prev) VALUES (?, ?)", (aid, r["status"]))
        return True

    def app_unfirm(self, aid: int, operator: str, why: str) -> bool | None:
        """That word is taken back: assumed again, with the status it had. None: not one the app made firm; False:
        something else has since said it is there, and it stays."""
        now = self.clock()
        if self.one("SELECT 1 AS x FROM app_firmed WHERE assignment_id = ?", (aid,)) is None:
            return None
        with self.tx() as db:
            r = db.execute("SELECT a.incident_id AS iid, a.unit_id AS uid, u.name, u.status, f.prev FROM assignments a "
                           "JOIN units u ON u.id = a.unit_id JOIN app_firmed f ON f.assignment_id = a.id WHERE a.id = ? "
                           f"AND a.cleared_at IS NULL AND {app_only('a')}", (aid,)).fetchone()
            if r is None:
                return False
            db.execute("UPDATE full_rigs SET firm_at = NULL WHERE assignment_id = ?", (aid,))
            db.execute("DELETE FROM app_units WHERE assignment_id = ?", (aid,))
            db.execute("DELETE FROM app_firmed WHERE assignment_id = ?", (aid,))
            if r["status"] != r["prev"]:
                db.execute("UPDATE units SET status = ?, status_at = ? WHERE id = ?", (r["prev"], now, r["uid"]))
                self._history(db, r["uid"], r["status"], r["prev"], r["iid"], operator, now)
            self._event(db, r["iid"], "status", f"{r['name']} not confirmed on this call. {why}", operator, r["uid"], now)
        return True

    def _app_confirm(self, db, aid: int, now: float) -> None:
        """Something other than the app says this unit is on the call: no longer app-only (never cleared again), and
        the call was worked."""
        try:
            if db.execute("UPDATE app_units SET confirmed_at = ? WHERE assignment_id = ? AND confirmed_at IS NULL",
                          (now, aid)).rowcount:
                r = db.execute("SELECT incident_id AS iid FROM assignments WHERE id = ?", (aid,)).fetchone()
                if r is not None and not self.notice(r["iid"]):
                    db.execute("INSERT OR IGNORE INTO incident_worked (incident_id) VALUES (?)", (r["iid"],))
        except sqlite3.Error as e:
            self.log(f"CAD: app unit: {type(e).__name__}")

    def _app_leaves(self, db, aid: int) -> None:
        """In the app's own write that takes a unit off (before it clears the row): one only it had put on."""
        db.execute(f"INSERT OR IGNORE INTO app_left (assignment_id) SELECT a.id FROM assignments a WHERE a.id = ? AND "
                   f"{app_only('a')}", (aid,))

    def app_put_since(self, uid: int, at: float) -> bool:
        """The app alone has this unit on a call it put it on after `at`."""
        return self.one(f"SELECT 1 AS x FROM assignments a JOIN app_units p ON p.assignment_id = a.id WHERE a.unit_id = ? "
                        f"AND a.cleared_at IS NULL AND p.added_at > ? AND {app_only('a')}", (uid, at)) is not None

    def app_heard(self, iid: int, uid: int) -> None:
        """The county or the radio has a status of this unit on the call: a unit the app put there is confirmed."""
        r = self.one("SELECT a.id FROM assignments a JOIN app_units p ON p.assignment_id = a.id WHERE a.incident_id = ? "
                     "AND a.unit_id = ? AND a.cleared_at IS NULL AND p.confirmed_at IS NULL", (iid, uid))
        if r is not None:
            with self.tx() as db:
                self._app_confirm(db, r["id"], self.clock())

    def app_dispatched(self, iid: int, uid: int, t: float | None, operator: str) -> None:
        """A real dispatch (the console, the county, a page) of a unit the app had already put on the call, which
        assign() and automation skip as there already: its dispatch time is recorded and it is confirmed."""
        r = self.one("SELECT a.id, u.name, u.board FROM assignments a JOIN app_units p ON p.assignment_id = a.id "
                     "JOIN units u ON u.id = a.unit_id WHERE a.incident_id = ? AND a.unit_id = ? AND a.cleared_at IS "
                     "NULL AND a.dispatched_at IS NULL", (iid, uid))
        if r is None:
            return
        with self.tx() as db:
            self._app_dispatched(db, iid, uid, r, t, operator)

    def _app_dispatched(self, db, iid: int, uid: int, r, t: float | None, operator: str) -> None:
        now = self.clock()
        db.execute("UPDATE assignments SET dispatched_at = ? WHERE id = ? AND dispatched_at IS NULL", (t or now, r["id"]))
        self.dispatch_not_after_status(db, r["id"])
        self._app_confirm(db, r["id"], now)
        said = self.lists.status_phrase(self.lists.status_for("dispatched"), r["name"], r["board"])
        self._event(db, iid, "status", f"{r['name']} {said}", operator, uid, now)

    def app_adopt(self, iid: int, uid: int, t: float) -> None:
        """The full department rule's set has a rig the app already put on: dispatched then, and the rule's from here,
        as one a person's word made firm (app_firm): a changed answer makes it assumed again, never takes it off."""
        r = self.one(f"SELECT a.id, u.name, u.board FROM assignments a JOIN units u ON u.id = a.unit_id WHERE "
                     f"a.incident_id = ? AND a.unit_id = ? AND a.cleared_at IS NULL AND {app_only('a')} AND NOT EXISTS "
                     "(SELECT 1 FROM full_rigs f WHERE f.assignment_id = a.id)", (iid, uid))
        if r is None:
            return
        now = self.clock()
        with self.tx() as db:
            was = db.execute("SELECT old_status, at FROM unit_history WHERE unit_id = ? AND incident_id = ? AND "
                             "operator LIKE ? ORDER BY id DESC LIMIT 1", (uid, iid, f"%{APP_OPS[0]}")).fetchone()
            free = self.lists.free_for(r["name"], r["board"])
            prev = was["old_status"] if was and self.lists.role(was["old_status"]) == "free" else free
            db.execute("INSERT INTO full_rigs (assignment_id, prev, prev_at, added_at, firm_at) VALUES (?, ?, ?, ?, ?)",
                       (r["id"], prev, was["at"] if was else now, now, now))
            db.execute("INSERT OR REPLACE INTO app_firmed (assignment_id, prev) VALUES (?, ?)",
                       (r["id"], self.lists.status_for("dispatched")))
            db.execute("UPDATE assignments SET dispatched_at = COALESCE(dispatched_at, ?) WHERE id = ?", (t, r["id"]))
            self.dispatch_not_after_status(db, r["id"])

    def said_at(self, uid: int, status_at: float) -> float:
        """Since when the unit's status is anybody's word but the app's. An app write never outranks radio or county
        news: when it was the last one, the one before it (0: none)."""
        def apps(x) -> bool:
            return x["operator"].endswith(APP_OPS)
        rows = self.q("SELECT at, operator FROM unit_history WHERE unit_id = ? ORDER BY id DESC LIMIT 20", (uid,))
        if not rows or not apps(rows[0]):
            return status_at
        return next((x["at"] for x in rows if not apps(x)), 0.0)

    def _app_carry(self, db, iid: int, uid: int, aid: int) -> None:
        """A new assignment row for a unit that had a marked one on this call (an undo): the mark goes with it."""
        try:
            db.execute("INSERT OR IGNORE INTO app_units (assignment_id, person, seq, added_at, confirmed_at) "
                       "SELECT ?, p.person, p.seq, p.added_at, p.confirmed_at FROM app_units p JOIN assignments a ON "
                       "a.id = p.assignment_id WHERE a.incident_id = ? AND a.unit_id = ? AND a.id != ? "
                       "ORDER BY a.id DESC LIMIT 1", (aid, iid, uid, aid))
        except sqlite3.Error as e:
            self.log(f"CAD: app unit: {type(e).__name__}")

    def app_merged(self, db, old: int, kept: int, now: float) -> None:
        """One unit on two calls that become one (old: the assignment cleared): anything but the app's word on the old
        one holds for the kept one too."""
        try:
            if db.execute(f"SELECT 1 FROM assignments a WHERE a.id = ? AND NOT {app_only('a')}", (old,)).fetchone():
                self._app_confirm(db, kept, now)
        except sqlite3.Error as e:
            self.log(f"CAD: app unit: {type(e).__name__}")

    def app_undo(self, aid: int, operator: str, why: str) -> bool:
        """A rig only the app put on that never left (still Dispatched as the app set it, no time): off the call and
        back to the status it had before, not Cancelled enroute, so that it can be offered again. False: not such a
        one, nothing written."""
        L, now = self.lists, self.clock()
        with self.tx() as db:
            r = db.execute("SELECT a.incident_id AS iid, a.unit_id AS uid, u.name, u.board, u.status FROM assignments a "
                           f"JOIN units u ON u.id = a.unit_id WHERE a.id = ? AND a.cleared_at IS NULL AND {app_only('a')}",
                           (aid,)).fetchone()
            if r is None or L.role(r["status"]) != "dispatched":
                return False
            h = db.execute("SELECT old_status, new_status, operator FROM unit_history WHERE unit_id = ? ORDER BY id DESC "
                           "LIMIT 1", (r["uid"],)).fetchone()
            if h is None or h["new_status"] != r["status"] or not h["operator"].endswith("· app answer"):
                return False
            was = h["old_status"]
            if L.role(was) == "dispatched":                  # (taken from a full department set: as it was before that)
                f = db.execute("SELECT f.prev FROM full_rigs f JOIN assignments a ON a.id = f.assignment_id WHERE "
                               "a.unit_id = ? AND f.off = 'moved' ORDER BY a.id DESC LIMIT 1", (r["uid"],)).fetchone()
                was = f["prev"] if f is not None else ""
            if was not in L.status_ids or L.role(was) in ("dispatched", "oos"):
                was = L.status_for("free")
            db.execute("UPDATE units SET status = ?, status_at = ? WHERE id = ?", (was, now, r["uid"]))
            self._app_leaves(db, aid)
            db.execute("UPDATE assignments SET cleared_at = ? WHERE id = ?", (now, aid))
            self._event(db, r["iid"], "status", f"{r['name']} off this call, {L.status_phrase(was, r['name'], r['board'])}. "
                        f"{why}", operator, r["uid"], now)
            self._history(db, r["uid"], r["status"], was, r["iid"], operator, now,
                          hand=self._hand_back(db, r["uid"], r["iid"], was))
        self._unassigned(r["iid"])
        return True

    def full_firm(self, iid: int, uid: int) -> None:
        """The county lists it, a page names it, or a person keeps it: the unit is really on this call."""
        try:
            r = self.one("SELECT f.assignment_id AS id FROM full_rigs f JOIN assignments a ON a.id = f.assignment_id "
                         "WHERE a.incident_id = ? AND a.unit_id = ? AND a.cleared_at IS NULL AND f.firm_at IS NULL",
                         (iid, uid))
            if r is None:                                # (or one only the app put on)
                r = self.one(f"SELECT a.id FROM assignments a WHERE a.incident_id = ? AND a.unit_id = ? AND "
                             f"a.cleared_at IS NULL AND {app_only('a')}", (iid, uid))
            if r is not None:
                with self.tx() as db:
                    self._firm(db, r["id"], self.clock())
        except sqlite3.Error as e:
            self.log(f"CAD: full department: {type(e).__name__}")

    def _full_may_take(self, db, iid: int, u, a, rule: dict) -> bool:
        """In assign's own transaction: may the rule still put this rig on? A person's dispatch never waits for the
        rule's lock, so what it picked from may be gone, or the call closed. a: its open assignment elsewhere."""
        inc = db.execute("SELECT status FROM incidents WHERE id = ?", (iid,)).fetchone()
        if inc is None or inc["status"] not in ("pending", "active"):
            return False
        role = self.lists.role(u["status"])
        if role == "oos" or (a is None and role != "free"):
            return False
        if a is not None and rule.get("free"):               # an engine asked for: from no open call
            return False
        if a is not None and db.execute(f"SELECT 1 FROM assignments a WHERE a.id = ? AND {assumed('a')}",
                                        (a["id"],)).fetchone() is None:
            return False
        last = db.execute("SELECT f.off FROM assignments a LEFT JOIN full_rigs f ON f.assignment_id = a.id WHERE "
                          f"a.incident_id = ? AND a.unit_id = ? AND NOT {app_left('a')} ORDER BY a.id DESC LIMIT 1",
                          (iid, u["id"])).fetchone()
        if last is not None and last["off"] == "moved":
            return True
        manual = db.execute("SELECT 1 FROM manual_edits WHERE incident_id = ? AND field = ?",
                            (iid, f"unit:{u['name']}")).fetchone()
        return manual is None and (last is None or bool(last["off"]))

    def is_assumed(self, iid: int, uid: int) -> bool:
        return self.one(f"SELECT 1 AS x FROM assignments a WHERE a.incident_id = ? AND a.unit_id = ? AND a.cleared_at IS NULL "
                        f"AND {assumed('a')}", (iid, uid)) is not None

    def full_dropped(self, iid: int, uid: int) -> bool:
        """The unit's latest time on this call was the rule's own, taken off again by automation: it may go back on."""
        r = self.one("SELECT f.off FROM assignments a LEFT JOIN full_rigs f ON f.assignment_id = a.id WHERE "
                     f"a.incident_id = ? AND a.unit_id = ? AND NOT {app_left('a')} ORDER BY a.id DESC LIMIT 1", (iid, uid))
        return bool(r and r["off"])

    def full_off(self, iid: int, uid: int, operator: str, why: str, off: str) -> bool:
        """An assumed rig off the call, back to the free status it had (no timeline line: the caller's one line)."""
        L = self.lists
        now = self.clock()
        with self.tx() as db:
            r = db.execute("SELECT a.id AS aid, f.prev, f.prev_at, u.name, u.board, u.status FROM assignments a JOIN units u ON "
                           "u.id = a.unit_id JOIN full_rigs f ON f.assignment_id = a.id WHERE a.incident_id = ? AND "
                           f"a.unit_id = ? AND a.cleared_at IS NULL AND {assumed('a')}", (iid, uid)).fetchone()
            if r is None:
                return False
            db.execute("UPDATE assignments SET cleared_at = ? WHERE id = ?", (now, r["aid"]))
            db.execute("UPDATE full_rigs SET off = ?, taken_at = ? WHERE assignment_id = ?", (off, now, r["aid"]))
            back = r["prev"] if L.role(r["prev"]) == "free" else L.free_for(r["name"], r["board"])
            if L.role(r["status"]) != "oos":
                db.execute("UPDATE units SET status = ?, status_at = ? WHERE id = ?",    # as it was, and since when
                           (back, r["prev_at"] or now, uid))
                self._history(db, uid, r["status"], back, iid, operator, now, why, hand=self._hand_back(db, uid, iid, back))
        self._unassigned(iid)
        return True

    def restore_placeholders(self, iid: int, uid: int, operator: str = "") -> list[str]:
        """The sign-on of unit uid on this call was undone: each placeholder of its department released there (by it or
        another of its units) goes back on the call (Dispatched) once no unit of that department is still signed on
        there; while one is, the release waits for that unit's undo."""
        L = self.lists
        out = []
        now = self.clock()
        with self.tx() as db:
            me = db.execute("SELECT name FROM units WHERE id = ?", (uid,)).fetchone()
            dept = L.department_of(me["name"]) if me is not None else ""
            for r in db.execute("SELECT p.id, p.assignment_id, u.id AS uid, u.name, u.status FROM placeholder_releases p "
                                "JOIN units u ON u.id = p.placeholder_id WHERE p.incident_id = ? AND p.restored_at IS NULL "
                                "ORDER BY p.id", (iid,)).fetchall():
                if not dept or L.department_of(r["name"]) != dept:
                    continue                             # another department's: its own units' undo
                if self.dept_signed_on(iid, r["name"], ever=False, db=db):
                    continue                             # still signed on: kept for that unit's undo (restored_at NULL)
                db.execute("UPDATE placeholder_releases SET restored_at = ? WHERE id = ?", (now, r["id"]))
                if db.execute("SELECT 1 FROM assignments WHERE incident_id = ? AND unit_id = ? AND cleared_at IS NULL",
                              (iid, r["uid"])).fetchone():
                    continue                             # back on it already
                dp = L.status_for("dispatched")
                db.execute("UPDATE assignments SET cleared_at = NULL WHERE id = ?", (r["assignment_id"],))
                if r["status"] != dp:
                    db.execute("UPDATE units SET status = ?, status_at = ? WHERE id = ?", (dp, now, r["uid"]))
                    self._history(db, r["uid"], r["status"], dp, iid, operator, now, "sign-on undone")
                self._event(db, iid, "status", f"{r['name']} back on this call (sign-on undone)", operator, r["uid"], now)
                out.append(r["name"])
        return out

    def _placeholder_status(self, uid: int, status: str, iid: int | None, operator: str, by: str = AUTO) -> dict:
        """A placeholder's status from the board or a call's unit row: only Dispatched (put on that call, its other calls
        kept) or a free one (off that call; from the board, iid None: off every call)."""
        L = self.lists
        u = self.unit(uid)
        role = L.role(status)
        if role not in ("dispatched", "free") or (role == "free" and status != self.placeholder_free(u["name"], u["board"])):
            raise CadError(f"{u['name']} is a department placeholder: "
                           f"{L.name('unit_statuses', self.placeholder_free(u['name'], u['board']))} only")
        if role == "dispatched":
            if not iid:
                raise CadError(f"{u['name']} is a department placeholder: Dispatched only on a call")
            self.assign(iid, [uid], operator, by=by)
            return self.unit(uid)
        if iid:
            if not self.placeholder_off_call(iid, uid, operator):
                raise CadError(f"{u['name']} is not on this call")
            return dict(self.unit(uid), cleared_from=[iid])
        now = self.clock()
        with self.tx() as db:
            calls = [r["incident_id"] for r in db.execute("SELECT incident_id FROM assignments WHERE unit_id = ? "
                                                          "AND cleared_at IS NULL ORDER BY id", (uid,)).fetchall()]
            db.execute("UPDATE assignments SET cleared_at = ? WHERE unit_id = ? AND cleared_at IS NULL", (now, uid))
            db.execute("UPDATE units SET status = ?, status_at = ?, out_of_service = '' WHERE id = ?", (status, now, uid))
            for c in calls:
                self._event(db, c, "status", f"{u['name']} {L.status_phrase(status, u['name'], u['board'])}", operator, uid, now)
            self._history(db, uid, u["status"], status, calls[-1] if calls else None, operator, now)
            if not calls:
                self._event(db, None, "status", f"{u['name']} {L.status_phrase(status, u['name'], u['board'])}", operator, uid, now)
        for c in calls:
            self._unassigned(c)
        return dict(self.unit(uid), cleared_from=calls)

    def release_placeholders(self) -> list[str]:
        """Once at start: a placeholder still on an open call that a unit of its department already signed on or
        responded to (an assignment with an en route or on location time) goes back to free, as if released then.
        A closed call's were freed by its close. -> "<placeholder> (#<incident id>)" for the log."""
        L = self.lists
        out = []
        with self.tx() as db:
            rows = db.execute("SELECT a.incident_id, a.unit_id, u.name, u.status, a.onscene_at, a.enroute_at FROM assignments a "
                              "JOIN units u ON u.id = a.unit_id JOIN incidents i ON i.id = a.incident_id WHERE a.cleared_at IS NULL "
                              f"AND i.status IN ({','.join('?' * len(OPEN))}) ORDER BY a.id", OPEN).fetchall()
            held = {(r["incident_id"], L.department_of(r["name"])) for r in rows if L.placeholder(r["name"])}
            now = self.clock()
            for r in rows:
                if (r["incident_id"], L.department_of(r["name"])) not in held or L.placeholder(r["name"]):
                    continue
                if r["enroute_at"] is None and r["onscene_at"] is None:
                    continue
                role = "onscene" if r["onscene_at"] is not None else "enroute"
                got = self._release_placeholders(db, r["incident_id"], r["unit_id"], L.status_for(role), "sizeup", now)
                out += [f"{n} (#{r['incident_id']})" for n in got]
        return out

    @staticmethod
    def dispatch_not_after_status(db, aid: int) -> None:
        """An assignment's dispatch time never after its own earliest status time on the call: a unit can't respond
        before it is dispatched (a unit put on a call by its own "responding" heard on the radio was dispatched when
        added, ~seconds after the transmission it was added for)."""
        db.execute("UPDATE assignments SET dispatched_at = MIN(dispatched_at, COALESCE(enroute_at, dispatched_at), "
                   "COALESCE(onscene_at, dispatched_at)) WHERE id = ? AND dispatched_at IS NOT NULL", (aid,))

    def _oos_gate(self, uids, by: str, cause: dict | None, iid, wanted: str) -> None:
        """An automated write (by: not PERSON) on an out-of-service unit: refused, with its notice kept
        (sizeup/cad/oos.py). The caller holds the lock (_oos_gated)."""
        L = self.lists
        for uid in uids:
            u = self.db.execute("SELECT id, name, status, status_at, board FROM units WHERE id = ?", (uid,)).fetchone()
            if u is None or L.role(u["status"]) != "oos":
                continue
            with self.tx() as db:
                nid, _ = oos_mod.record(self, db, u, by, cause, iid, wanted, self.clock())
            raise OosLocked(u["name"], L.status_phrase(u["status"]), nid)

    def _unhear(self, db, aid: int, role: str) -> None:
        """A person moves a rig back from a status taken on the radio's sound alone (talking.py): its time goes with
        it, so the real one is stamped later, and so does the mark."""
        for table, col, back in (("auto_onscene", "onscene_at", ("dispatched", "enroute")),
                                 ("auto_talking", "enroute_at", ("dispatched",))):
            if role in back and db.execute(f"UPDATE {table} SET marked = 0 WHERE assignment_id = ? AND marked = 1",
                                           (aid,)).rowcount:
                db.execute(f"UPDATE assignments SET {col} = NULL WHERE id = ?", (aid,))

    @_oos_gated(lambda a: ([a["uid"]], a["call"], a["status"]))
    def set_unit_status(self, uid: int, status: str, operator: str = "", note: str = "", why: str = "",
                        call: int | None = None, by: str = AUTO, release: bool = False, then=None) -> dict:
        """The status dropdown. A free or out-of-service status clears the unit off its event;
        dispatched, en route and on scene stamp the assignment's times. why: where the status came from, after the
        chronology line ("Status from radio (heard ...)": a suggestion accepted, sizeup/cad/statushints.py).
        by: PERSON, or the automation writing (refused on an out-of-service unit: _oos_gated, sizeup/cad/oos.py).
        release: taken off its call, not said to be Available: status gives way to the one it leaves with (_leaving)."""
        L = self.lists
        if status not in L.status_ids:
            raise CadError(f"unknown status {status!r}; one of {', '.join(L.status_ids)}")
        role = L.role(status)
        u = self.unit(uid)
        if u["placeholder"]:                             # not a rig: Dispatched or in quarters, per call
            return self._placeholder_status(uid, status, call, operator, by)
        if u["response"] == "agency" and status not in L.unit_statuses_for(u["name"], u["board"]):
            ok = [L.label(s, u["name"], u["board"]) for s in L.unit_statuses_for(u["name"], u["board"])]
            raise CadError(f"{u['name']} is another agency's unit: {', '.join(ok[:-1])} or {ok[-1]}" if len(ok) > 1
                           else f"{u['name']} is another agency's unit: only {''.join(ok)}")
        if u["response"] != "agency" and status in L.third_party_only:        # DO: a third party's only
            raise CadError(f"{L.name('unit_statuses', status)} is for third-party units (keyholders, utilities, police)")
        now = self.clock()
        with self.tx() as db:
            a = db.execute("SELECT * FROM assignments WHERE unit_id = ? AND cleared_at IS NULL", (uid,)).fetchone()
            hand = by == PERSON and role == "free" and not release
            if release and a is not None:
                status, hand = self._leaving(db, uid, a["incident_id"], now)
                role = L.role(status)
            db.execute("UPDATE units SET status = ?, status_at = ?, out_of_service = ? WHERE id = ?",
                       (status, now, note if role == "oos" else "", uid))
            if a is not None:
                if role not in ("free", "oos") and by != APP:      # a status on the call: it is really on it
                    self._firm(db, a["id"], now)
                if by == PERSON:
                    self._unhear(db, a["id"], role)
                if role in ON_TIMES and by != APP:       # (the app's own word stamps no time)
                    db.execute(f"UPDATE assignments SET {ON_TIMES[role]} = COALESCE({ON_TIMES[role]}, ?) "
                               "WHERE id = ?", (now, a["id"]))
                if role in ("free", "oos"):
                    if by == APP:
                        self._app_leaves(db, a["id"])
                    db.execute("UPDATE assignments SET cleared_at = ? WHERE id = ?", (now, a["id"]))
            text = f"{u['name']} {'cleared' if u['response'] == 'agency' and role == 'free' and status not in L.release_on_close else L.status_phrase(status, u['name'], u['board'])}" \
                + (f" ({status})" if status in L.third_party_only else "") + (f" ({note})" if note and role == "oos" else "")
            iid = a["incident_id"] if a is not None else None
            relieved = []
            if iid is not None and status == L.command_status:      # one line: "Command: E63 (from 2392)"
                text, relieved = self._take_command(db, iid, uid, u["name"], operator, now)
            self._event(db, iid, "status", f"{text}. {why}" if why else text, operator, uid, now)
            self._history(db, uid, u["status"], status, iid, operator, now, note if role == "oos" else "", hand=hand)
            freed = self._release_placeholders(db, iid, uid, status, operator, now)
            if then is not None:                         # what goes with it, or neither (talking.py)
                then(db)
        if a is not None and (role in ("free", "oos") or freed):
            self._unassigned(a["incident_id"])
        out = self.unit(uid)
        if relieved:
            out["command_from"] = relieved
        return out

    @_oos_gated(lambda a: ([a["uid"]], a["incident_id"], a["status"]))
    def set_unit_status_on(self, uid: int, status: str, incident_id: int, operator: str = "", note: str = "",
                           why: str = "", by: str = AUTO) -> dict:
        """The board's working statuses ask which call (user, 2026-10-07: "it should prompt us ... to
        select the call they are now responding to and remove them from the old call if they were
        on one"). incident_id > 0: put the unit on that call first (moved off any other, noted on both
        chronologies); 0: on no call (cleared off the one it was on). Then the status. A placeholder: that call only."""
        L = self.lists
        if self.lists.placeholder(self.unit(uid)["name"]):
            return self._placeholder_status(uid, status, incident_id or None, operator, by)
        if L.role(status) in ("free", "oos"):
            return self.set_unit_status(uid, status, operator, note, why, by=by)
        u = self.unit(uid)
        now = self.clock()
        if incident_id:
            inc = self.q("SELECT status FROM incidents WHERE id = ?", (incident_id,))
            if not inc:
                raise CadError(f"no incident {incident_id}")
            if inc[0]["status"] not in ("pending", "active"):
                raise CadError("that call isn't open")
            self.assign(incident_id, [uid], operator, by=by)
            if status == L.status_for("dispatched") and not (by == PERSON and u["incident_id"] == incident_id
                                                             and u["status"] != status):
                return self.unit(uid)                       # assign() already set and logged it
                # (a person's, on a rig already on the call: assign() left its status, so it is set below)
        else:
            with self.tx() as db:
                a = db.execute("SELECT a.id, a.incident_id FROM assignments a WHERE a.unit_id = ? AND a.cleared_at IS NULL",
                               (uid,)).fetchone()
                if a is not None:
                    db.execute("UPDATE assignments SET cleared_at = ? WHERE id = ?", (now, a["id"]))
                    self._event(db, a["incident_id"], "status", f"{u['name']} off this call ({L.status_phrase(status)} elsewhere)",
                                operator, uid, now)
            if a is not None:
                self._unassigned(a["incident_id"])
        return self.set_unit_status(uid, status, operator, note, why, by=by)

    def _unassigned(self, iid) -> None:
        if iid and self.on_unassigned is not None:
            try:
                self.on_unassigned(iid)
            except Exception:  # noqa: BLE001 - the change stands whatever a listener does
                pass

    def _staffed(self, db, iid: int, operator: str, now: float) -> bool:
        """In the caller's transaction: a pending event with a unit on it now (dispatched, attached, returned, put back
        by an undo) is active, "Event status: active" on its timeline. True: it changed."""
        if db.execute("UPDATE incidents SET status = 'active' WHERE id = ? AND status = 'pending' AND EXISTS "
                      "(SELECT 1 FROM assignments a WHERE a.incident_id = incidents.id AND a.cleared_at IS NULL)",
                      (iid,)).rowcount:
            self._event(db, iid, "status", "Event status: active", operator, at=now)
            return True
        return False

    def staffed(self, iid: int, operator: str = "") -> bool:
        """_staffed in a transaction of its own (automode's undo of a close, which puts units back by itself)."""
        with self.tx() as db:
            return self._staffed(db, iid, operator, self.clock())

    def settle_unstaffed(self, now: float | None = None, hold=None) -> list[int]:
        """An active event with no unit left on it back to PENDING (the admin, 2026-11-25: "an active incident with no
        units assigned should drop back to pending, even after being reopened, and keep its elapsed time"): whoever
        cleared the last one (a person, automation, the unit going available or in service elsewhere), once SETTLE_S
        has passed since (a unit cleared and put back within it: never flapped). "Event status: pending (no units)" on
        its timeline; created_at (received, the elapsed clock), accepted_at and its number stay. Emergency or not (a
        notice is "Open" again). Never a queued, closed or dismissed one. hold(iid) -> True: leave it active
        for now (60 Control automation still has it: AutoDispatch.holds_active), looked at again on the next sweep.
        The leader only (may_write). The incident sources' ticker runs it every TICK_S. -> the ids it moved."""
        now = self.clock() if now is None else now
        if not self.may_write():
            return []
        rows = self.q("SELECT i.id, (SELECT MAX(a.cleared_at) FROM assignments a WHERE a.incident_id = i.id) AS last "
                      "FROM incidents i WHERE i.status = 'active' AND NOT EXISTS (SELECT 1 FROM assignments a "
                      "WHERE a.incident_id = i.id AND a.cleared_at IS NULL) ORDER BY i.id")
        out = []
        for r in rows:
            if r["last"] is not None and now - r["last"] < SETTLE_S:
                continue                                 # just cleared: a unit may be on its way back
            if hold is not None and hold(r["id"]):
                continue
            with self.tx() as db:                        # the same look again, under the write
                if db.execute("UPDATE incidents SET status = 'pending' WHERE id = ? AND status = 'active' AND NOT EXISTS "
                              "(SELECT 1 FROM assignments a WHERE a.incident_id = incidents.id AND a.cleared_at IS NULL)",
                              (r["id"],)).rowcount:
                    self._event(db, r["id"], "status", UNSTAFFED_NE if self.notice(r["id"]) else UNSTAFFED, AUTO, at=now)   # (signed: _worked reads it as no person's)
                    out.append(r["id"])
        return out

    def return_statuses(self) -> tuple[str, ...]:
        """What a cleared unit can go back to a still-open call as: the responding / on-location statuses."""
        L = self.lists
        return tuple(c for c in L.status_ids if L.role(c) in ("enroute", "onscene")
                     and not any(s["code"] == c and s.get("retired") for s in L.unit_statuses))

    @_oos_gated(lambda a: ([a["uid"]], a["iid"], a["status"]))
    def return_to_incident(self, iid: int, uid: int, status: str, operator: str = "", by: str = AUTO) -> dict:
        """A unit that cleared a call that is still open goes back to it (user, 2026-10-07: "after units
        clear an alarm that is still opened, we need a way to send them back en route and then on
        scene"). Its assignment on that call is reopened; the first times it recorded are kept."""
        L = self.lists
        ph = L.placeholder(self.unit(uid)["name"])       # a placeholder goes back Dispatched, its other calls kept
        if ph and L.role(status) != "dispatched":
            raise CadError(f"{self.unit(uid)['name']} is a department placeholder: back on a call as "
                           f"{L.name('unit_statuses', L.status_for('dispatched'))} only")
        if not ph and status not in self.return_statuses():
            raise CadError("a unit goes back to a call as " + " or ".join(L.name("unit_statuses", s)
                                                                           for s in self.return_statuses()))
        u = self.unit(uid)
        if status not in L.unit_statuses_for(u["name"], u["board"]):
            raise CadError(f"{u['name']} is another agency's unit: not {L.name('unit_statuses', status)}")
        now = self.clock()
        with self.tx() as db:
            inc = db.execute("SELECT status FROM incidents WHERE id = ?", (iid,)).fetchone()
            if inc is None:
                raise CadError(f"no incident {iid}")
            if inc["status"] in ("closed", "dismissed"):
                raise CadError("Incident closed")
            busy = db.execute("SELECT a.incident_id, i.number FROM assignments a JOIN incidents i ON i.id = a.incident_id "
                              "WHERE a.unit_id = ? AND a.cleared_at IS NULL" + (" AND a.incident_id = ?" if ph else ""),
                              (uid, iid) if ph else (uid,)).fetchone()
            if busy is not None:
                raise CadError(f"{u['name']} on {busy['number'] or busy['incident_id']}: clear it there")
            if L.role(u["status"]) == "oos":
                raise CadError(f"{u['name']} is {L.status_phrase(u['status'])}")
            a = db.execute("SELECT id FROM assignments WHERE incident_id = ? AND unit_id = ? AND cleared_at IS NOT NULL "
                           "ORDER BY cleared_at DESC, id DESC LIMIT 1", (iid, uid)).fetchone()
            if a is None:
                raise CadError(f"{u['name']} was not on this incident")
            col = ON_TIMES[L.role(status)]          # (Dispatched: dispatched_at, kept)
            db.execute(f"UPDATE assignments SET cleared_at = NULL, {col} = COALESCE({col}, ?) WHERE id = ?", (now, a["id"]))
            self._app_confirm(db, a["id"], now)          # sent back: no longer only the app's word
            db.execute("UPDATE units SET status = ?, status_at = ?, out_of_service = '' WHERE id = ?", (status, now, uid))
            self._event(db, iid, "status", f"{u['name']} returned ({L.status_phrase(status, u['name'], u['board'])})", operator, uid, now)
            self._history(db, uid, u["status"], status, iid, operator, now)
            if status == L.command_status:
                self._event(db, iid, "status", self._take_command(db, iid, uid, u["name"], operator, now)[0], operator, uid, now)
            freed = self._release_placeholders(db, iid, uid, status, operator, now)
            self._staffed(db, iid, operator, now)           # back to pending without units: active again with it
        if freed:
            self._unassigned(iid)
        return self.unit(uid)

    # -- incidents --------------------------------------------------------------------------------

    def _next_number(self, db, at: float) -> str:
        year = local_year(at)
        db.execute("INSERT INTO seq (year, last) VALUES (?, 1) ON CONFLICT(year) DO UPDATE SET last = last + 1", (year,))
        n = db.execute("SELECT last FROM seq WHERE year = ?", (year,)).fetchone()[0]
        return event_number(year, n)

    def create_incident(self, *, type: str = "", subtype: str = "", type_note: str = "", emergency: bool | None = None,
                        received_via: str = "", until_at: float | None = None, address: str = "",
                        cross_street: str = "", caller_name: str = "", caller_address: str = "", phone: str = "",
                        remarks: str = "", lat: float | None = None, lon: float | None = None, geo_label: str = "",
                        priority: int | None = None, source: str = "manual", source_ref: str | None = None,
                        status: str = "pending", operator: str = "", acft_type: str = "", acft_nature: str = "",
                        acft_eta: int | None = None, acft_runway: str = "", acft_souls: int | None = None,
                        acft_level: int | None = None, acft_fuel: str = "", acft_cargo: str = "", geo_alts: str = "",
                        place: str = "", place_address: str = "", address_raw: str = "",
                        location_qualifier: str = "", unit: str = "", address_alert: str = "",
                        heard_at: float | None = None) -> int:
        """ACCEPT EVENT: entered by a person, numbered at once, PENDING until units go (or, a
        non-emergency one, listed under NON-EMERGENCY EVENTS until closed). One from a 60 Control
        page waits as queued, with no number, until someone accepts it. emergency None = from the
        type (cad_lists.json event_class). heard_at: a page that got here late is dated when it was heard (#1594); its
        "created" line keeps when the card was made."""
        if source not in SOURCES:
            raise CadError(f"source: one of {', '.join(SOURCES)}")
        if status not in ("queued", "pending"):
            raise CadError("a new event is queued or pending")
        try:
            self.lists.check_type(type, subtype, required=status == "pending")
        except ValueError as e:
            raise CadError(str(e)) from None
        if received_via and received_via not in self.lists.received_codes:
            raise CadError(f"received_via: one of {', '.join(self.lists.received_codes)}")
        if emergency is None:
            emergency = self.lists.is_emergency(type, subtype)
        now = self.clock()
        with self.tx() as db:
            number = self._next_number(db, now) if status == "pending" else None
            cur = db.execute(
                "INSERT INTO incidents (number, type, subtype, type_note, emergency, received_via, until_at, priority, "
                "address, cross_street, lat, lon, geo_label, caller_name, caller_address, phone, remarks, source, "
                "source_ref, status, created_at, accepted_at, acft_type, acft_nature, acft_eta, acft_runway, acft_souls, "
                "acft_level, acft_fuel, acft_cargo, geo_alts, place, place_address, address_raw, location_qualifier, unit, "
                "address_alert) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                "?, ?, ?)",
                (number, type, subtype, type_note, int(bool(emergency)), received_via, until_at, priority, address,
                 cross_street, lat, lon, geo_label, caller_name, caller_address, phone, remarks, source, source_ref,
                 status, now if heard_at is None else heard_at, now if number else None, acft_type, acft_nature, acft_eta,
                 acft_runway, acft_souls, acft_level, acft_fuel, acft_cargo, geo_alts, place, place_address, address_raw if address else "",
                 location_qualifier, unit, address_alert))
            iid = cur.lastrowid
            worse_mod.first_alert(db, iid, type, subtype, remarks, now)
            L = self.lists
            what = (L.type_label(type, subtype) or "type not set") + (
                f" at {L.qualified(location_qualifier, shown_address(address, unit))}" if address else "")
            if type_note:
                what += f" ({type_note})"
            if received_via:
                what += f"; received via {L.name('received_via', received_via)}"
            kind = ("pending" if emergency else
                    "non-emergency" if self.lists.is_notice(type, subtype) else "pending, non-emergency")
            head = (f"Event created ({kind})" if number
                    else f"From {source}, waiting to be accepted")
            self._event(db, iid, "created", f"{head}: {what}", operator, at=now)
            if caller_name or caller_address or phone:
                self._event(db, iid, "system", "Caller info: " + " · ".join(x or "—" for x in (caller_name, caller_address, phone)),
                            operator, at=now)
        return iid

    def by_source_ref(self, ref: str) -> dict | None:
        return self.one("SELECT * FROM incidents WHERE source_ref = ?", (ref,))

    def incident(self, iid: int) -> dict:
        inc = self.one("SELECT * FROM incidents WHERE id = ?", (iid,))
        if inc is None:
            raise CadError(f"no event {iid}")
        return inc

    EDITABLE = ("type", "subtype", "type_note", "emergency", "received_via", "until_at", "priority", "address",
                "cross_street", "lat", "lon", "geo_label", "caller_name", "caller_address", "phone", "remarks",
                *(c for c, _ in AIRPORT_COLUMNS), "map_layers", "geo_alts", "place", "place_address", "address_raw",
                "location_qualifier", "unit", "address_alert")
    # changed, not spelled out in the log (place / place_address: the location's own line says them, #204; the
    # qualifier: said with the location, "location: IFO 12 Sample St")
    QUIET = ("lat", "lon", "geo_label", "remarks", "type_note", "until_at", "map_layers", "geo_alts", "place", "place_address",
             "address_raw", "location_qualifier", "address_alert")

    def update_incident(self, iid: int, fields: dict, operator: str = "", log: bool = True, quiet: bool = False,
                        by: str = "", worse: dict | None = None, announce: bool = True, unheard: bool = False) -> dict:
        """Edit an event's facts. A new TYPE/SUBTYPE re-sorts it emergency / non-emergency from the
        lists unless the same edit sets emergency itself. Never its status (the admin, 2026-11-25: "editing an
        incident should leave its status alone"): accept, close and reopen are their own actions.
        quiet: the record put right, not a live change: its line labelled QUIET_EDIT. A closed event is edited only
        quietly (Quiet edit: it stays closed, its line labelled AFTER_CLOSE); a dismissed page not at all.
        A type that makes the call worse is announced with it (cad/worse.py; never quiet, never with announce False).
        worse: the steps a page's words already made it worse by; by: county | radio for an automatic change.
        unheard: a type a second reading filled in, which the phones were not told."""
        inc = self.incident(iid)
        closed = inc["status"] == "closed"
        if inc["status"] not in OPEN and not (closed and quiet):
            raise CadError(f"event is {inc['status']}" + (": reopen it, or Quiet edit" if closed else ""))
        fields = dict(fields)
        if "emergency" in fields:
            fields["emergency"] = int(bool(fields["emergency"]))
        changes = {k: v for k, v in fields.items() if k in self.EDITABLE and inc[k] != v}
        if ("type" in changes or "subtype" in changes) and changes.get("type", inc["type"]) and "type_note" not in fields:
            changes["type_note"] = ""                 # a person picked the type: the page's doubt is settled
        if "address" in changes and "location_qualifier" not in fields and inc["location_qualifier"]:
            changes["location_qualifier"] = ""        # another address (a feed's, a page's): where at the old one goes
        if "address" in changes and "address_raw" not in fields and inc["address_raw"]:
            changes["address_raw"] = ""               # the address is no longer the one that text made (a person's): theirs
        if "address" in changes and "address_alert" not in fields and inc["address_alert"]:
            changes["address_alert"] = ""             # not the address that was parsed any more (a person's)
        if inc.get("geo_alts") and ("lat" in changes or "address" in changes) and "geo_alts" not in fields:
            changes["geo_alts"] = ""                  # a person placed it: the page's location doubt is settled (#176)
        t, s = changes.get("type", inc["type"]), changes.get("subtype", inc["subtype"])
        if "type" in changes or "subtype" in changes:
            try:
                self.lists.check_type(t, s, required=inc["status"] != "queued")
            except ValueError as e:
                raise CadError(str(e)) from None
            if "emergency" not in fields and t:
                e = int(self.lists.is_emergency(t, s))
                if e != inc["emergency"]:
                    changes["emergency"] = e
        if changes.get("received_via") and changes["received_via"] not in self.lists.received_codes:
            raise CadError(f"received_via: one of {', '.join(self.lists.received_codes)}")
        # now a non-emergency event (unticked, or a type that is one) with an Until already passed: expire_until would
        # close it on its next look, so the Until goes, said on the timeline (a new one is set with Edit)
        now, passed = self.clock(), None
        until = changes.get("until_at", inc["until_at"])
        if until is not None and until <= now and not closed and (
                (changes.get("emergency") == 0 and inc["emergency"])
                or (self.lists.is_notice(t, s, bool(changes.get("emergency", inc["emergency"]))) and not self.notice(iid))):
            passed, changes["until_at"] = until, None
        had, retyped = {}, ("type" in changes or "subtype" in changes)
        if retyped and announce and not (quiet or closed):
            had = worse_mod.type_steps(inc["type"], inc["subtype"])
        may = announce and not (quiet or closed) and (by or now - inc["created_at"] <= worse_mod.PERSON_S)
        if not changes and not worse:
            return inc
        with self.tx() as db:
            worse_mod.seen(db, iid, had, now)             # what it was before counts as said
            if unheard and retyped:
                worse_mod.unheard(db, iid, t, s, now)
            if retyped and announce and not by and inc["type"] and worse_mod.corrects(db, inc, t, s):
                worse_mod.corrected(db, iid, now)         # a person put it right
            # decided and written in this one transaction: two hubs, or two threads, never both
            found = {**(worse_mod.type_steps(t, s) if retyped and may else {}), **(worse or {})}
            got = worse_mod.newly(self, inc, found, t, by) if found else {}
            if changes:
                db.execute(f"UPDATE incidents SET {', '.join(f'{k} = ?' for k in changes)} WHERE id = ?",
                           (*changes.values(), iid))
            if changes.get("emergency") == 1 and not closed:
                db.execute("INSERT OR REPLACE INTO incident_upgrades (incident_id, at) VALUES (?, ?)", (iid, now))
            parts = []
            if "type" in changes or "subtype" in changes:
                parts.append(f"type: {self.lists.type_label(t, s) or '(none)'}")
            if "emergency" in changes:
                parts.append("now " + ("an emergency" if changes["emergency"] else "a non-emergency") + " event")
            labels = {"address": "location", "caller_name": "caller", "caller_address": "caller address",
                      "received_via": "received via", "acft_type": "aircraft", "acft_nature": "nature", "acft_eta": "minutes out",
                      "acft_runway": "runway", "acft_souls": "souls on board", "acft_level": "level", "acft_fuel": "fuel",
                      "acft_cargo": "dangerous goods"}
            if changes.get("received_via"):
                changes_shown = dict(changes, received_via=self.lists.name("received_via", changes["received_via"]))
            else:
                changes_shown = changes
            if "location_qualifier" in changes:          # the location as shown: "IFO 12 Sample St"
                where = self.lists.qualified(changes["location_qualifier"], changes.get("address", inc["address"]))
                changes_shown = dict(changes_shown, address=where)
                if "address" not in changes:
                    parts.append(f"location: {where or '(none)'}")
            elif "address" in changes and changes["address"] and inc["location_qualifier"]:
                changes_shown = dict(changes_shown, address=self.lists.qualified(inc["location_qualifier"], changes["address"]))
            parts += [f"{labels.get(k, k.replace('_', ' '))}: {changes_shown[k] if changes[k] not in (None, '') else '(none)'}"
                      for k in changes if k not in self.QUIET and k not in ("type", "subtype", "emergency")]
            if "remarks" in changes:
                parts.append("remarks updated")
            if "map_layers" in changes:                   # the set itself stays out of the log (#111)
                parts.append("map layers: " + ("chosen for this event" if changes["map_layers"] else "the default again"))
            if passed is not None:
                parts.append(f"until {_when(passed, now)} (passed) cleared")
            elif "until_at" in changes:
                parts.append("until: " + (datetime.fromtimestamp(changes["until_at"], TZ).strftime("%m/%d %H:%M")
                                          if changes["until_at"] else "(none)"))
            if log and not parts and (closed or quiet):  # a pin, a qualifier alone: still said, it isn't live
                parts = list(dict.fromkeys("pin" if k in ("lat", "lon", "geo_label") else labels.get(k, k.replace("_", " "))
                                           for k in changes))
            if log and parts:
                self._event(db, iid, "edit", "Edited " + "; ".join(parts), operator,
                            label=AFTER_CLOSE if closed else QUIET_EDIT if quiet else "")
            elif passed is not None:                      # a quiet edit (a page's type): this one is said anyway
                self._event(db, iid, "edit", f"Until {_when(passed, now)} (passed) cleared: now a non-emergency event",
                            operator)
            if got:
                worse_mod.record(self, db, inc, got, now, by, operator, (t, s),
                                 sounded=changes.get("emergency") == 1 and not inc["emergency"])
        return self.incident(iid)

    def accept(self, iid: int, operator: str = "", also=None) -> dict:
        """A queued page accepted: numbered; a call goes to PENDING EVENTS to be dispatched, a notice to its own list.
        also(db, iid): written with it (AutoDispatch.note_early; never raises)."""
        inc = self.incident(iid)
        if inc["status"] != "queued":
            raise CadError(f"Event {inc['status']}: not a page")
        if not inc["type"]:
            raise CadError("Pick a type")
        now = self.clock()
        kind = "pending" if inc["emergency"] else "non-emergency" if self.notice(iid) else "pending, non-emergency"
        with self.tx() as db:
            number = self._next_number(db, now)
            db.execute("UPDATE incidents SET status = 'pending', number = ?, accepted_at = ? WHERE id = ?", (number, now, iid))
            self._event(db, iid, "accepted", f"Accepted as {number}: event created "
                        f"({kind}): {self.lists.type_label(inc['type'], inc['subtype'])}",
                        operator, at=now)
            if also is not None:
                also(db, iid)
        return self.incident(iid)

    def _merged(self, db, iid: int, into: int, now: float) -> None:
        db.execute("INSERT OR REPLACE INTO incident_merges (incident_id, into_id, at) VALUES (?, ?, ?)", (iid, into, now))
        # an emergency (or one a page made so) folded into a non-emergency event: that one is urgent from now (a page's
        # that got here late: from when it was heard)
        folded = self.incident(iid)
        late = self.made_late(folded)
        if folded["emergency"]:
            self.page_emergency(db, into, folded["type"], folded["subtype"], folded["created_at"] if late else now, late)
        for p in db.execute("SELECT at, type, subtype, late FROM incident_page_emergencies WHERE incident_id = ?", (iid,)).fetchall():
            self.page_emergency(db, into, p[1], p[2], p[0] if p[3] else now, bool(p[3]))
        card = db.execute("SELECT type, subtype FROM incidents WHERE id = ?", (iid,)).fetchone()
        if card is not None:                         # what the folded card said, the phones heard: not said again
            worse_mod.merged(db, iid, into, card[0], card[1], now)

    def page_emergency(self, db, iid: int, typ: str, subtype: str, now: float, late: bool = False) -> None:
        """An emergency page is on event iid: recorded when that is an open non-emergency one (the first time). late: one
        that got here long after it was heard (now: when), told to no phone: the next one is the first again (#1594)."""
        if not late:
            db.execute("DELETE FROM incident_page_emergencies WHERE incident_id = ? AND late = 1", (iid,))
        db.execute("INSERT OR IGNORE INTO incident_page_emergencies (incident_id, at, type, subtype, late) SELECT t.id, ?, ?, ?, ? "
                   f"FROM incidents t WHERE t.id = ? AND {QUIET_OPEN}", (now, typ, subtype, int(late), iid))

    def made_late(self, card: dict) -> bool:
        """Is this a page's card made long after the page was heard (#1594)? Its created_at is when it was heard, its
        "created" line when it was made."""
        if card.get("source") != "60 Control page":
            return False
        made = self.one("SELECT MIN(at) AS at FROM events WHERE incident_id = ? AND kind = 'created'", (card["id"],))
        return bool(made and made["at"]) and made["at"] - card["created_at"] > 60

    def page_emergencies(self, ids: list[int]) -> dict[int, dict]:
        """{event id: the emergency page on it} for those of `ids` that have one: recorded (page_emergency, an emergency
        folded in), else a nested page card that is an emergency, the first of them. {at, type, subtype, nested}. With
        the event's own `emergency` this is the whole of "an emergency" as the alerts take it (sizeup/push/sources.py)
        and what keeps it from being a notice. One query for all of them."""
        if not ids:
            return {}
        given = json.dumps(list(ids))
        sql = ("SELECT incident_id AS id, at, type, subtype, 0 AS nested, late FROM incident_page_emergencies "
               "WHERE incident_id IN (SELECT value FROM json_each(?))")
        args = [given]
        if self._nests or self.one("SELECT 1 AS x FROM sqlite_master WHERE name = 'page_merges'"):
            self._nests = True                               # (the table is Sources': a store alone has none)
            sql += (" UNION ALL SELECT m.into_id, c.created_at, c.type, c.subtype, 1, 0 FROM page_merges m JOIN incidents c "
                    "ON c.id = m.card_id WHERE m.nested = 1 AND c.emergency AND m.into_id IN (SELECT value FROM json_each(?))")
            args.append(given)
        out: dict[int, dict] = {}
        for r in self.q(sql + " ORDER BY late, nested, at", args):     # (a late one hides no newer one)
            out.setdefault(r.pop("id"), r)
        return out

    def notice(self, iid: int) -> bool:
        """Is the event a notice now (#1349)."""
        rows = self.q("SELECT id, type, subtype, emergency FROM incidents WHERE id = ?", (iid,))
        self._mark_notices(rows)
        return bool(rows and rows[0]["notice"])

    def open_calls(self) -> int:
        """Calls of ours open now, for the stations' updates (never notices): accepted and opened or changed (units,
        status, comments) in the last CALL_LIVE_S, or a card nobody accepted yet in its first CARD_LIVE_S. Past
        CALL_AUTO_S after it was accepted, only a change by hand (a signed-in person's, the app's) in the last
        CALL_LIVE_S keeps it: radio, feed and automation lines can come for ever."""
        with self.lock:                  # (asked by every station post: counted again on a change, or as one runs out)
            now = self.clock()
            rev, at, until, n = self._open_calls
            if rev != self.rev or not at <= now < until:
                kinds = ",".join("?" * len(CALL_CHANGES))
                last = f"(SELECT MAX(at) FROM events e WHERE e.incident_id = i.id AND e.kind IN ({kinds})"
                hand = (" AND e.operator NOT LIKE '%\u00b7 auto' AND (e.operator LIKE '%<%@%>%' OR "
                        + " OR ".join(f"e.operator LIKE '%{x}'" for x in APP_OPS) + ")")
                rows = self.q("SELECT id, type, subtype, emergency, status, created_at, accepted_at, "
                              f"{last}) AS changed_at, {last}{hand}) AS hand_at FROM incidents i "
                              "WHERE status IN ('queued', 'pending', 'active')", CALL_CHANGES * 2)
                self._mark_notices(rows)
                ends = [r["created_at"] + CARD_LIVE_S if r["status"] == "queued" else
                        max((r["hand_at"] or -CALL_LIVE_S) + CALL_LIVE_S,
                            min(max(r["created_at"], r["changed_at"] or 0) + CALL_LIVE_S,
                                (r["accepted_at"] or r["created_at"]) + CALL_AUTO_S)) for r in rows if not r["notice"]]
                live = [t for t in ends if t > now]
                n = len(live)
                self._open_calls = (self.rev, now, min([*live, now + 60.0]), n)     # (60 s: the notice types may change)
            return n

    def _mark_notices(self, events: list[dict]) -> None:
        """`notice` on each event (#1349): a type marked so, and no emergency by the event or by a page on it."""
        for r in events:
            r["notice"] = self.lists.is_notice(r["type"], r.get("subtype") or "", bool(r["emergency"]))
        paged = self.page_emergencies([r["id"] for r in events if r["notice"]])
        for r in events:
            r["notice"] = r["notice"] and r["id"] not in paged

    def dismiss(self, iid: int, operator: str = "", reason: str = "", into: int | None = None) -> dict:
        inc = self.incident(iid)
        if inc["status"] != "queued":
            raise CadError(f"Event {inc['status']}: not a page")
        now = self.clock()
        with self.tx() as db:
            names = self._release_all(db, iid, operator, now)      # a queued page has none: the same rule as Close
            db.execute("UPDATE incidents SET status = 'dismissed', closed_at = ? WHERE id = ?", (now, iid))
            if into is not None:
                self._merged(db, iid, into, now)
            self._event(db, iid, "dismissed", "Dismissed" + (f": {reason}" if reason else "")
                        + (f"; cleared {', '.join(names)}" if names else ""), operator, at=now)
        return self.incident(iid)

    def _left_on(self, db, iid: int) -> list:
        """The units off the call whose status is still the one they were put in on it (#232): E63 Cancelled
        enroute there (cleared off the call at once, a free status) and on no call since. The unit's latest
        history row is on this call and says its current status; a status that doesn't belong to a call
        (Available, At quarters, Out of service: Lists.call_bound) is left alone."""
        rows = db.execute("SELECT u.id, u.name, u.status, u.board FROM units u "
                          "JOIN unit_history h ON h.id = (SELECT MAX(id) FROM unit_history WHERE unit_id = u.id) "
                          "WHERE h.incident_id = ? AND h.new_status = u.status AND NOT EXISTS "
                          "(SELECT 1 FROM assignments a WHERE a.unit_id = u.id AND a.cleared_at IS NULL) "
                          "ORDER BY u.sort, u.id", (iid,)).fetchall()
        return [r for r in rows if self.lists.call_bound(r["status"])]

    def _release_all(self, db, iid: int, operator: str, now: float) -> list[str]:
        """The call is closing (or dismissed): every unit still on it is cleared and back in service, out of
        service ones keep that; and every unit left in a status set on it (Cancelled, Cancelled enroute: #232)
        goes back to free too. In the caller's transaction. -> their names, for the closing line."""
        L = self.lists
        on = db.execute("SELECT a.id, a.unit_id, u.name, u.status, u.board FROM assignments a JOIN units u ON u.id = a.unit_id "
                        "WHERE a.incident_id = ? AND a.cleared_at IS NULL", (iid,)).fetchall()
        left = self._left_on(db, iid)
        for a in on:
            self._app_leaves(db, a["id"])            # (one only the app put there: never on it, if it is reopened)
            db.execute("UPDATE assignments SET cleared_at = ? WHERE id = ?", (now, a["id"]))
        for r in [dict(a, id=a["unit_id"]) for a in on] + [dict(u) for u in left]:
            if L.placeholder(r["name"]):                 # back in quarters once on no other call
                self._placeholder_off(db, r, iid, operator, now)
                continue
            to, hand = self._leaving(db, r["id"], iid, now)
            if L.role(r["status"]) != "oos" and r["status"] != to:
                db.execute("UPDATE units SET status = ?, status_at = ? WHERE id = ?", (to, now, r["id"]))
                self._history(db, r["id"], r["status"], to, iid, operator, now, hand=hand)
        return [a["name"] for a in on] + [u["name"] for u in left]

    def release_stale(self) -> list[dict]:
        """The startup repair (#232): a unit left in a status that belongs to a call that is closed (or
        dismissed, or no longer there): E63 on Cancelled enroute after its call was closed, from before Close
        released those. Set back to free, "released: call 26-000123 was closed" in its history and on the unit
        log. Conservative: only a unit on no open call whose status is call_bound (never Available, At
        quarters, Out of service or a status that isn't the one its last history row set); a dangling
        assignment on a closed call is cleared. Idempotent: run on every start, a second run finds nothing.
        -> [{unit, from, to, number}] of what it changed."""
        with self.lock:
            return self._release_stale()

    def _release_stale(self) -> list[dict]:
        L = self.lists
        closed = "(i.id IS NULL OR i.status IN ('closed', 'dismissed'))"
        busy = ("EXISTS (SELECT 1 FROM assignments b JOIN incidents j ON j.id = b.incident_id "
                "WHERE b.unit_id = u.id AND b.cleared_at IS NULL AND j.status NOT IN ('closed', 'dismissed'))")
        dangling = self.q(f"SELECT a.id, a.incident_id, u.id AS unit_id, u.name, u.status, u.board, i.id AS iid, i.number, "
                          f"i.status AS istatus FROM assignments a JOIN units u ON u.id = a.unit_id "
                          f"LEFT JOIN incidents i ON i.id = a.incident_id WHERE a.cleared_at IS NULL AND {closed} "
                          f"AND NOT {busy} ORDER BY a.id")
        stale = self.q(f"SELECT u.id AS unit_id, u.name, u.status, u.board, h.incident_id, i.id AS iid, i.number, "
                       f"i.status AS istatus FROM units u "
                       f"JOIN unit_history h ON h.id = (SELECT MAX(id) FROM unit_history WHERE unit_id = u.id) "
                       f"LEFT JOIN incidents i ON i.id = h.incident_id WHERE h.incident_id IS NOT NULL "
                       f"AND h.new_status = u.status AND {closed} AND NOT {busy} "
                       f"AND NOT EXISTS (SELECT 1 FROM assignments c WHERE c.unit_id = u.id AND c.cleared_at IS NULL) "
                       f"ORDER BY u.sort, u.id")
        todo: dict[int, dict] = {}
        for r in dangling + stale:
            free = L.free_for(r["name"], r["board"])
            if L.call_bound(r["status"]) and r["status"] != free:
                to, hand = self._leaving(self.db, r["unit_id"], r["iid"], self.clock())
                todo.setdefault(r["unit_id"], dict(r, to=to, hand=hand))
        if not dangling and not todo:
            return []
        now = self.clock()
        out = []
        with self.tx() as db:
            for r in dangling:
                db.execute("UPDATE assignments SET cleared_at = ? WHERE id = ? AND cleared_at IS NULL", (now, r["id"]))
            for r in todo.values():
                call = r["number"] or (f"#{r['iid']}" if r["iid"] else "")
                why = (f"released: call {call} was {'dismissed' if r['istatus'] == 'dismissed' else 'closed'}" if r["iid"]
                       else "released: its call is no longer there")
                db.execute("UPDATE units SET status = ?, status_at = ?, out_of_service = '' WHERE id = ? AND status = ?",
                           (r["to"], now, r["unit_id"], r["status"]))
                self._history(db, r["unit_id"], r["status"], r["to"], r["iid"], "", now, why, hand=r["hand"])
                self._event(db, None, "status", f"{r['name']} {L.status_phrase(r['to'], r['name'], r['board'])} ({why})",
                            "", r["unit_id"], now)
                out.append({"unit": r["name"], "from": r["status"], "to": r["to"], "number": r["number"] or ""})
        return out

    def close(self, iid: int, disposition: str, operator: str = "") -> dict:
        """CLOSE EVENT, with a DISPOSITION. Every unit still on it is cleared and back in service, and so is one
        left Cancelled / Cancelled enroute from it (#232: _release_all)."""
        inc = self.incident(iid)
        if inc["status"] not in ("pending", "active"):
            raise CadError(f"Event {inc['status']}" + (": accept or dismiss" if inc["status"] == "queued" else ""))
        if not disposition:
            raise CadError("Pick a disposition")
        if disposition not in self.lists.disposition_codes:
            raise CadError(f"disposition: {disposition!r} is not one of the dispositions")
        now = self.clock()
        self._know_hand(iid)
        with self.tx() as db:
            self.close_in(db, iid, disposition, operator, now)
        return self.incident(iid)

    def close_in(self, db, iid: int, disposition: str, operator: str, now: float, into: int | None = None,
                 why: str = "", also: list | tuple = ()) -> None:
        """close() in the caller's transaction (sizeup/cad/sources.py _merge: a duplicate closed with the move of its
        units, one transaction); the caller has checked the status and the disposition. why: the line's words in place
        of "Event closed: <disposition>"; also: units that came off just before, named on it with the rest."""
        names = ", ".join(dict.fromkeys([*also, *self._release_all(db, iid, operator, now)]))
        db.execute("UPDATE incidents SET status = 'closed', closed_at = ?, disposition = ? WHERE id = ?",
                   (now, disposition, iid))
        if into is not None:
            self._merged(db, iid, into, now)
        self._event(db, iid, "closed", (why or f"Event closed: {self.lists.name('dispositions', disposition)}")
                    + (f"; cleared {names}" if names else ""), operator, at=now)

    def expire_until(self, now: float | None = None) -> list[dict]:
        """A notice's Until (a closure, a hydrant out of service, a notification) enforced: every open
        one whose until_at has passed is closed, disposition EXPIRED, "Event closed: Expired at 13:37 (until
        13:37)" on its timeline by UNTIL_OPERATOR. Derived from the stored until_at alone, so a restart, a takeover
        or a sleep only makes it later, never forgotten (Sources' ticker runs it at its start and every TICK_S). A
        unit still on the event (anything attached: our rigs, agencies, keyholders) keeps it open (a clock never
        takes a unit off a call): one line "Until 13:37 passed: open while E60 is on it", and it closes on the sweep
        after the last one clears. A call (emergency or not: Until is only a reminder there), one ever worked as a call
        (was_worked; unless the county's close left it up until then: county_held), or a queued page: never. The leader
        only (may_write): a standby neither looks nor writes. Reads decide; a transaction only for a write (a held event that was
        already said costs no commit, no rev). The lease lost part way (FencedWrite): what was committed before it
        is returned, the rest left to the next leader.
        -> [{id, number, until_at, closed, units (still on it)}] of what it acted on."""
        now = self.clock() if now is None else now
        if not self.may_write():
            return []
        rows = self.q(f"SELECT id FROM incidents WHERE {UNTIL_OPEN} AND until_at <= ? AND emergency = 0 "
                      "ORDER BY until_at, id", (now,))
        out = []
        for r in rows:
            try:
                d = self._expire_one(r["id"], now)
            except FencedWrite:                          # not the leader any more: the rest is the next one's
                break
            if d is not None:
                out.append(d)
        return out

    def _on_it(self, db, iid: int) -> list[str]:
        """The units still on an event (an open assignment), board order."""
        return [a["name"] for a in db.execute(
            "SELECT u.name FROM assignments a JOIN units u ON u.id = a.unit_id "
            "WHERE a.incident_id = ? AND a.cleared_at IS NULL ORDER BY u.sort, u.id", (iid,))]

    def _expire_one(self, iid: int, now: float) -> dict | None:
        def due(inc) -> bool:
            return (inc is not None and inc["status"] in ("pending", "active") and not inc["emergency"]
                    and inc["until_at"] is not None and inc["until_at"] <= now
                    and self.notice(inc["id"])          # never a call, or one that was, unless the county's close left it up
                    and (not self.was_worked(inc["id"]) or (self.county_held is not None and self.county_held(inc["id"])))
                    and not (self.clock_keeps is not None and self.clock_keeps(inc["id"])))

        def held_line(inc, on) -> str:
            if on and isinstance(on[-1], tuple):         # what else holds it (self.holds): "2 hydrants OOS"
                return f"Until {_when(inc['until_at'], now)} passed: open while {on[-1][0]}"
            return (f"Until {_when(inc['until_at'], now)} passed: open while {', '.join(on)} "
                    f"{'is' if len(on) == 1 else 'are'} on it")

        def kept(db, iid) -> list:
            on = self._on_it(db, iid)
            maybe = {r["name"] for r in db.execute("SELECT u.name FROM assignments a JOIN units u ON u.id = a.unit_id WHERE "
                                                   f"a.incident_id = ? AND a.cleared_at IS NULL AND {assumed('a')}", (iid,))}
            on = [n for n in on if n not in maybe]
            if not on and self.holds is not None and (why := self.holds(db, iid)):
                return [(why,)]
            return on

        def said(db, inc, text) -> bool:
            return db.execute("SELECT 1 FROM events WHERE incident_id = ? AND kind = 'system' AND text = ?",
                              (inc["id"], text)).fetchone() is not None

        look = "SELECT id, number, until_at, status, emergency FROM incidents WHERE id = ?"
        with self.lock:                                  # reads first: most looks write nothing
            inc = self.db.execute(look, (iid,)).fetchone()
            if not due(inc):
                return None
            on = kept(self.db, iid)
            if on and said(self.db, inc, held_line(inc, on)):
                return None                              # held, and said so already
        with self.tx() as db:                            # the same checks again, under the write
            inc = db.execute(look, (iid,)).fetchone()
            if not due(inc):
                return None
            on = kept(db, iid)
            d = {"id": iid, "number": inc["number"], "until_at": inc["until_at"], "closed": not on,
                 "units": [u for u in on if isinstance(u, str)], "held": next((u[0] for u in on if isinstance(u, tuple)), "")}
            if on:                                       # said once per set of units, then left to them
                text = held_line(inc, on)
                if said(db, inc, text):
                    return None
                self._event(db, iid, "system", text, UNTIL_OPERATOR, at=now)
                return d
            names = ", ".join(self._release_all(db, iid, UNTIL_OPERATOR, now))
            db.execute("UPDATE incidents SET status = 'closed', closed_at = ?, disposition = ? WHERE id = ?",
                       (now, EXPIRED, iid))
            self._event(db, iid, "closed", f"Event closed: Expired at {_when(now, now)} (until "
                        f"{_when(inc['until_at'], now)})" + (f"; cleared {names}" if names else ""), UNTIL_OPERATOR, at=now)
        return d

    def reopen(self, iid: int, operator: str = "") -> dict:
        """A closed or dismissed event back on the boards, its number kept (#89). Closed: Pending (a notice: open
        again), since no unit comes back by itself (the admin, 2026-11-25: an active one with no units is
        pending, "even after being reopened"); a unit put on it makes it active as on any call. The disposition is
        cleared and kept in the chronology ("Reopened by JD; was Complete at 16:46"); its received time and elapsed
        clock stay. Dismissed: back to the 60 Control queue, to accept or dismiss."""
        inc = self.incident(iid)
        if inc["status"] not in ("closed", "dismissed"):
            raise CadError(f"Event {inc['status']}: not closed")
        now = self.clock()
        if inc["status"] == "dismissed":
            status, was = "queued", "dismissed"
        else:
            status = "pending"                           # no unit on it (Close cleared them): pending until one goes
            was = self.lists.name("dispositions", inc["disposition"]) or inc["disposition"] or "closed"
        if inc["closed_at"]:
            then, today = datetime.fromtimestamp(inc["closed_at"], TZ), datetime.fromtimestamp(now, TZ)
            at = then.strftime("%H:%M" if then.date() == today.date() else "%m/%d %H:%M")
        else:
            at = "?"
        who = re.sub(r"\s*<[^<>]*>\s*$", "", operator).strip()       # "Name <email>" (api.py): the name
        # an Until already passed would close it again on the next sweep (expire_until): taken off, said so; a new
        # one is set with Edit
        gone = inc["until_at"] is not None and inc["until_at"] <= now
        with self.tx() as db:
            db.execute("UPDATE incidents SET status = ?, closed_at = NULL, disposition = ''"
                       + (", until_at = NULL" if gone else "") + " WHERE id = ?", (status, iid))
            db.execute("DELETE FROM incident_merges WHERE incident_id = ?", (iid,))
            self._event(db, iid, "reopened", f"Reopened{f' by {who}' if who else ''}; was {was} at {at}"
                        + (f"; until {_when(inc['until_at'], now)} (passed) cleared" if gone else ""), operator, at=now)
            if status == "pending":
                self._staffed(db, iid, operator, now)    # (a unit somehow still on it: active, as before)
        return self.incident(iid)

    def note(self, iid: int, text: str, operator: str = "", kind: str = "note", units: list[str] | tuple = (),
             places: list[dict] | tuple = ()) -> None:
        """A chronology entry: an operator's comment (note), or kind 'upgrade'. places: its "@" places
        (Cad.note checks them), kept as JSON with the note; they never move the event."""
        self.incident(iid)
        with self.tx() as db:
            self._event(db, iid, kind, text, operator, units=",".join(units),
                        places=json.dumps(list(places), separators=(",", ":")) if places else "")
            if units and self.touch is not None:        # a note tagged with a unit is a row of the Radio page
                self.touch("note-new", "")

    def was_worked(self, iid: int) -> bool:
        """Was it ever a call that was worked: a dispatch logged, a unit of ours put on it as a call (WORKED_SCHEMA),
        or, for rows from before that table, one of ours with a dispatch time."""
        if self.has_dispatch(iid) or self.one("SELECT 1 AS x FROM incident_worked WHERE incident_id = ?", (iid,)):
            return True
        sent = self.q("SELECT u.name FROM assignments a JOIN units u ON u.id = a.unit_id WHERE a.incident_id = ? "
                      "AND a.dispatched_at IS NOT NULL", (iid,))
        return any(self.lists.response(r["name"]) != "agency" for r in sent)

    def has_dispatch(self, iid: int) -> bool:
        return self.one("SELECT 1 AS x FROM dispatches WHERE incident_id = ? LIMIT 1", (iid,)) is not None

    # (an automated dispatch of an out-of-service unit is refused with a notice; the full department rule skips it quietly)
    @_oos_gated(lambda a: ([] if a["rule"] else list(a["unit_ids"]), a["iid"],
                a["status"] or ("" if a["attach"] else a["self"].lists.status_for("dispatched"))))
    def assign(self, iid: int, unit_ids: list[int], operator: str = "", attach: bool = False, verb: str = "",
               quiet: bool = False, status: str = "", by: str = AUTO, rule: dict | None = None,
               app: dict | None = None) -> list[str]:
        """Units dispatched to the event (PENDING -> ACTIVE), or, attach=True, attached with no
        dispatch (a notice: logged on the chronology, unit status unchanged). A unit
        committed elsewhere is moved (its old assignment cleared, noted on both chronologies);
        one already on this event stays. verb: how the chronology says it ("added to the assignment");
        default the dispatched status ("E63 dispatched").
        status (a responding / on-location code): on the event with no dispatch in that status, its
        time stamped and Disp left empty ("2395 added responding (not dispatched)").
        rule (the full department's set, fulldept.py): {"at": {unit id: its dispatch time}}: assumed, in this same
        write; no line per unit (the caller writes one for the set), and one line on each
        call they are taken from. A rig it may no longer take (_full_may_take) is skipped: nothing written.
        app (by=APP, with a status): {person, seq, why, ours: assignment ids the app itself took off, moving?: app-only
        ones the unit leaves for this call, in this same write}. Checked in this
        same write; refused -> app["said"] is "call_over" | "busy" (app["number"]) | "removed" | "on" (there already).
        Made -> app["aid"]. No time is stamped, and the assignment is marked app-only (app_units)."""
        now = self.clock()
        dispatched = self.lists.status_for("dispatched")
        moved, added, left, hand = [], [], [], []
        taken: dict[int, list] = {}
        with self.tx() as db:
            for uid in unit_ids:
                u = db.execute("SELECT * FROM units WHERE id = ?", (uid,)).fetchone()
                a = db.execute("SELECT a.*, i.number FROM assignments a JOIN incidents i ON i.id = a.incident_id "
                               "WHERE a.unit_id = ? AND a.cleared_at IS NULL", (uid,)).fetchone()
                if a is not None and self.lists.placeholder(u["name"]):      # not a rig: on several calls at once
                    a = db.execute("SELECT a.*, i.number FROM assignments a JOIN incidents i ON i.id = a.incident_id "
                                   "WHERE a.unit_id = ? AND a.incident_id = ? AND a.cleared_at IS NULL", (uid, iid)).fetchone()
                if app is not None and (said := self._app_refused(db, iid, uid, a, app)):
                    app["said"] = said
                    continue
                if a is not None and a["incident_id"] == iid:
                    if by == PERSON:
                        self._firm(db, a["id"], now)
                    if app is None and rule is None and not attach and not status and a["dispatched_at"] is None \
                            and db.execute("SELECT 1 FROM app_units WHERE assignment_id = ?", (a["id"],)).fetchone():
                        self._app_dispatched(db, iid, uid, {"id": a["id"], "name": u["name"], "board": u["board"]},
                                             None, operator)
                    continue
                if rule is not None and not self._full_may_take(db, iid, u, a, rule):
                    continue
                prev, was = u["status"], None             # (was: the call a set's rig is taken from)
                prev_at = u["status_at"]
                if a is not None and rule is not None:       # from an older call's set: free there as it was
                    r = db.execute(f"SELECT f.prev, f.prev_at FROM full_rigs f JOIN assignments a ON a.id = f.assignment_id WHERE "
                                   f"a.id = ? AND {assumed('a')}", (a["id"],)).fetchone()
                    if r is not None:
                        prev, prev_at, was = r["prev"], r["prev_at"], a["incident_id"]
                if a is not None:
                    db.execute(f"UPDATE full_rigs SET off = 'moved' WHERE assignment_id IN (SELECT a.id FROM assignments a "
                               f"WHERE a.id = ? AND {assumed('a')})", (a["id"],))
                    if by != PERSON:                       # (a move by automation: it may come back)
                        self._app_leaves(db, a["id"])
                    if app is not None:
                        app.setdefault("cleared", []).append(a["id"])
                    db.execute("UPDATE assignments SET cleared_at = ? WHERE id = ?", (now, a["id"]))
                    if by == PERSON and not self.lists.placeholder(u["name"]):
                        self.note_move(db, uid, a["incident_id"], iid, now)
                    if was is None:
                        self._event(db, a["incident_id"], "status", f"{u['name']} reassigned to another event", operator, uid, now)
                    else:
                        taken.setdefault(a["incident_id"], []).append(u["name"])
                    moved.append(f"{u['name']} (from {a['number']})")
                    left.append(a["incident_id"])
                cur = db.execute("INSERT INTO assignments (incident_id, unit_id, dispatched_at, assigned_at) VALUES (?, ?, ?, ?)",
                                 (iid, uid, None if attach or status else now, now))
                if app is None and self.lists.response(u["name"]) != "agency" and not self.notice(iid):   # (app: once confirmed)
                    db.execute("INSERT OR IGNORE INTO incident_worked (incident_id) VALUES (?)", (iid,))
                if by == PERSON:
                    hand.append(cur.lastrowid)
                if app is None and rule is None:          # (an undo's new row keeps the app's mark, confirmed)
                    self._app_carry(db, iid, uid, cur.lastrowid)
                    self._app_confirm(db, cur.lastrowid, now)
                if status and self.lists.placeholder(u["name"]):
                    raise CadError(f"{u['name']} is a department placeholder: never {self.lists.name('unit_statuses', status)}")
                if status:
                    # Responding / On location (#220): that time, Disp left empty. Another agency's unit put on as
                    # Dispatched or Dispatch other (a third party's: requested, dispatched by someone else): Disp.
                    role = self.lists.role(status)
                    col = ON_TIMES.get(role) or "dispatched_at"
                    if app is None:
                        db.execute(f"UPDATE assignments SET {col} = ? WHERE id = ?", (now, cur.lastrowid))
                    db.execute("UPDATE units SET status = ?, status_at = ?, out_of_service = '' WHERE id = ?", (status, now, uid))
                    said = self.lists.status_phrase(status, u["name"], u["board"])
                    if app is not None:
                        app["aid"] = cur.lastrowid
                        db.execute("INSERT OR REPLACE INTO app_units (assignment_id, person, seq, added_at) VALUES "
                                   "(?, ?, ?, ?)", (cur.lastrowid, app["person"], app["seq"], now))
                    self._event(db, iid, "status", f"{u['name']} {said} ({app['why']})" if app is not None
                                else f"{u['name']} added {said} (not dispatched)" if role in ("enroute", "onscene")
                                else f"{u['name']} added: {said}" + (f" ({status})" if status in self.lists.third_party_only else ""),
                                operator, uid, now)
                    self._history(db, uid, u["status"], status, iid, operator, now)
                    if status == self.lists.command_status:
                        self._event(db, iid, "status", self._take_command(db, iid, uid, u["name"], operator, now)[0],
                                    operator, uid, now)
                    if self._release_placeholders(db, iid, uid, status, operator, now):
                        left.append(iid)
                elif not attach:
                    db.execute("UPDATE units SET status = ?, status_at = ? WHERE id = ?", (dispatched, now, uid))
                    if rule is None:
                        self._event(db, iid, "status", f"{u['name']} {verb or self.lists.status_phrase(dispatched, u['name'], u['board'])}",
                                    operator, uid, now)
                    self._history(db, uid, u["status"], dispatched, iid, operator, now)
                    if rule is not None:
                        db.execute("INSERT OR REPLACE INTO full_rigs (assignment_id, prev, prev_at, added_at) "
                                   "VALUES (?, ?, ?, ?)", (cur.lastrowid, prev, prev_at, now))
                        db.execute("UPDATE assignments SET dispatched_at = ? WHERE id = ?", (rule["at"][uid], cur.lastrowid))
                        self.dispatch_not_after_status(db, cur.lastrowid)
                added.append(u["name"])
            for old, names in taken.items():
                self._event(db, old, "status", f"{', '.join(names)} reassigned to another event", operator, at=now)
            if added or rule is None:
                self._staffed(db, iid, operator, now)
            if attach and added and not quiet:
                self._event(db, iid, "attach", f"Attached {', '.join(added)}", operator, at=now)
        if hand:                                  # after the person's write, never part of it (fulldept.py reads it)
            try:
                with self.tx() as db:
                    db.executemany("INSERT OR IGNORE INTO hand_rigs (assignment_id) VALUES (?)", [(x,) for x in hand])
            except Exception as e:  # noqa: BLE001
                self.log(f"CAD: full department hand: {type(e).__name__}")
        for old in dict.fromkeys(left):
            self._unassigned(old)
        if added and self.on_assigned is not None:
            try:
                self.on_assigned(iid, added)
            except Exception:  # noqa: BLE001 - the assignment stands whatever a listener does
                pass
        return moved

    def note_move(self, db, uid: int, was: int, to: int, at: float) -> None:
        """A rig moved from one call to another, by a person or a page's split: the answers naming it are to follow
        (follow.py, #1689), in the move's own write. An earlier move of it leads on to where it is now. None without
        `rig_follow`, or off a call that was over already."""
        if not self.keeps_moves or db.execute("SELECT COUNT(*) FROM incidents WHERE id IN (?, ?) AND status NOT IN "
                                              "('closed', 'dismissed')", (was, to)).fetchone()[0] < 2:
            return
        db.execute("DELETE FROM rig_moves WHERE unit = ? AND was IN (?, ?)", (uid, was, to))
        db.execute("UPDATE rig_moves SET into_id = ? WHERE unit = ? AND into_id = ?", (to, uid, was))
        db.execute("INSERT INTO rig_moves (unit, was, into_id, at) VALUES (?, ?, ?, ?)", (uid, was, to, at))

    def _app_refused(self, db, iid: int, uid: int, a, app: dict) -> str | None:
        """Why the app may not put this unit on the call (assign(app=...)), in the write's own transaction; a: the
        unit's open assignment, if any. "on": it is on it already."""
        inc = db.execute("SELECT status FROM incidents WHERE id = ?", (iid,)).fetchone()
        if inc is None or inc["status"] not in ("pending", "active"):
            return "call_over"
        if a is not None and a["incident_id"] == iid:
            return "on"
        if a is None:
            u = db.execute("SELECT status FROM units WHERE id = ?", (uid,)).fetchone()
            if u is not None and self.lists.role(u["status"]) == "onscene":
                app["number"] = ""                               # on location somewhere, on no call: not moved
                return "busy"
        elif not db.execute(f"SELECT 1 FROM assignments a WHERE a.id = ? AND ({assumed('a')} OR a.id IN "
                            f"(SELECT value FROM json_each(?)) AND {app_only('a')})",
                            (a["id"], json.dumps(app.get("moving") or []))).fetchone():
            app["number"] = a["number"] or f"#{a['incident_id']}"
            return "busy"
        for r in db.execute(f"SELECT a.id, f.off FROM assignments a LEFT JOIN full_rigs f ON f.assignment_id = a.id "
                            f"WHERE a.incident_id = ? AND a.unit_id = ? AND a.cleared_at IS NOT NULL AND NOT "
                            f"{app_left('a')}", (iid, uid)):
            if r["id"] not in app["ours"] and not r["off"]:      # a person, the radio or the county took it off
                return "removed"
        return None

    DISPATCH_KINDS = {"dispatch": "Dispatch", "add-on": "Add-on dispatch", "upgrade": "Upgrade"}

    def log_dispatch(self, iid: int, *, operator: str, text: str, unit_ids: list[int], audio_path: str,
                     audio_note: str, transmitted: bool, channel: str, tx_note: str, kind: str = "dispatch",
                     remarks: str = "", tones: str = "", audio_state: str = "", audio_tones: str = "",
                     tx_pending: bool = False) -> int:
        """The dispatch row and its chronology entry, then (same time, right after it: the dispatch's,
        see _attach) "Dispatch remarks: ..." and "Tones: Port Chester + Rye Brook ..." when given.
        audio_state "pending": logged before its voice is rendered (#426); dispatch_voice() finishes it
        (audio_tones: what it is rendered with). tx_pending (a transmitter that keys the audio): the entry says
        "to transmit on FG1" and dispatch_voice() adds how that went."""
        now = self.clock()
        with self.tx() as db:
            cur = db.execute("INSERT INTO dispatches (incident_id, at, operator, kind, text, unit_ids, audio_path, "
                             "audio_note, transmitted, channel, tx_note, audio_state, audio_tones) "
                             "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             (iid, now, operator, kind, text, json.dumps(unit_ids), audio_path, audio_note,
                              int(transmitted), channel, tx_note, audio_state, audio_tones))
            how = (f"to transmit on {channel}" if tx_pending else f"transmitted on {channel}" if transmitted
                   else f"not transmitted ({tx_note})")
            self._event(db, iid, "dispatch", f"{self.DISPATCH_KINDS.get(kind, kind)}, {how}: {text}", operator, at=now)
            for k, label, v in (("remarks", "Dispatch remarks", remarks), ("tones", "Tones", tones)):
                if v:
                    self._event(db, iid, k, f"{label}: {v}", operator, at=now)
            return cur.lastrowid

    def dispatch_row(self, did: int) -> dict | None:
        return self.one("SELECT * FROM dispatches WHERE id = ?", (did,))

    def dispatch_voice(self, did: int, *, audio_path: str, audio_note: str, transmitted: bool | None = None,
                       tx_note: str = "") -> bool:
        """A pending dispatch's voice, rendered after the answer (#426): the row is ready (audio_path) or failed
        (audio_note says why), in one change. transmitted (a transmitter that keys the audio; None: as logged): the
        row's, and a chronology line when it differs from what was logged (or nothing was known then: tx_note '').
        False, nothing written: the row isn't pending any more (failed as too late, or at a restart)."""
        if not self.voice_pending(did):
            return False                                 # (no transaction: nothing changed, nothing to push)
        with self.tx() as db:
            row = db.execute("SELECT incident_id, operator, transmitted, channel, tx_note FROM dispatches WHERE id = ? AND "
                             "audio_state = 'pending'", (did,)).fetchone()
            if row is None:
                return False
            db.execute("UPDATE dispatches SET audio_state = ?, audio_path = ?, audio_note = ? WHERE id = ?",
                       ("ready" if audio_path else "failed", audio_path, audio_note, did))
            if transmitted is not None and (bool(transmitted) != bool(row["transmitted"]) or not row["tx_note"]):
                db.execute("UPDATE dispatches SET transmitted = ?, tx_note = ? WHERE id = ?", (int(transmitted), tx_note, did))
                how = f"transmitted on {row['channel']}" if transmitted else f"not transmitted ({tx_note})"
                self._event(db, row["incident_id"], "system", f"Dispatch #{did} {how}", row["operator"])
            return True

    def voice_pending(self, did: int) -> bool:
        return self.one("SELECT 1 AS x FROM dispatches WHERE id = ? AND audio_state = 'pending'", (did,)) is not None

    def pending_voices(self) -> list[dict]:
        """The dispatches still waiting for their voice, oldest first: {id, at, text, channel, tones (the groups)}."""
        out = self.q("SELECT id, at, text, channel, audio_tones FROM dispatches WHERE audio_state = 'pending' ORDER BY id")
        for r in out:
            try:
                r["tones"] = json.loads(r.pop("audio_tones") or "[]")
            except ValueError:
                r["tones"] = []
        return out

    def fail_pending_voice(self, why: str, ids: list[int] | None = None, before: float | None = None) -> int:
        """Every dispatch still waiting for its voice (ids: only these; before: only those sent before then) is
        failed with the reason: too late, refused by the queue, or left by a process that is gone. How many."""
        with self.lock:
            sql, args = "SELECT id FROM dispatches WHERE audio_state = 'pending'", []
            if ids is not None:
                sql += f" AND id IN ({','.join('?' * len(ids))})"
                args = list(ids)
            if before is not None:
                sql += " AND at < ?"
                args.append(before)
            pending = [r["id"] for r in self.db.execute(sql, args)]
        if not pending:
            return 0
        with self.tx() as db:
            cur = db.execute(f"UPDATE dispatches SET audio_state = 'failed', audio_path = '', audio_note = ? WHERE "
                             f"audio_state = 'pending' AND id IN ({','.join('?' * len(pending))})", [why] + pending)
            return cur.rowcount

    @staticmethod
    def _mark_assumed(a: dict) -> dict:
        """An assignment row with `assumed: True` while only the full department rule has it on the call (assumed()),
        else without the key: what the console and the app draw lighter. `unconfirmed: True` the same way while its
        status is only worked out (live_guess())."""
        for key in ("assumed", "unconfirmed"):
            if a.pop(key, None):
                a[key] = True
        return a

    def _guess_column(self) -> str:
        """The `unconfirmed` column of an assignments query (rows a, units u). 0 on a database without the tables yet
        (one no new build has started on); looked for again until it has them, then never."""
        if not self._guess_tables:
            self._guess_tables = len(self.q("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name IN "
                                            "('auto_talking', 'auto_onscene', 'auto_steps')")) == 3
        return f"{guessed() if self._guess_tables else 0} AS unconfirmed"

    def _attach(self, rows: list[dict], max_events: int = 300) -> list[dict]:
        """Each event with its assignments, chronology and dispatch log."""
        if not rows:
            return rows
        ids = [r["id"] for r in rows]
        marks = ",".join("?" * len(ids))
        assigns = self.q(f"SELECT a.*, u.name, u.kind, u.status, u.board, a.cleared_at IS NULL AND {assumed('a')} AS assumed, "
                         f"{self._guess_column()} FROM assignments a JOIN units u ON u.id = a.unit_id "
                         f"WHERE a.incident_id IN ({marks}) ORDER BY a.id", ids)
        events = self.q(f"SELECT * FROM events WHERE incident_id IN ({marks}) ORDER BY at, id", ids)
        disp = self.q(f"SELECT id, incident_id, at, operator, kind, text, unit_ids, audio_path != '' AS has_audio, audio_note, "
                      f"transmitted, channel, tx_note, audio_state AS audio FROM dispatches WHERE incident_id IN ({marks}) ORDER BY at, id", ids)
        by = {r["id"]: dict(r, emergency=bool(r["emergency"]), assignments=[], events=[], dispatches=[],
                            map_layers=json.loads(r["map_layers"]) if r.get("map_layers") else None,   # (#111)
                            geo_alts=_alts(r.get("geo_alts"))) for r in rows}                          # (#176)
        latest = {}                        # (incident, unit) -> its last assignment row
        for a in assigns:
            latest[(a["incident_id"], a["unit_id"])] = a["id"]
        back = list(self.return_statuses())
        for a in assigns:
            self._mark_assumed(a)
            a["next"] = [] if a["cleared_at"] else list(self.lists.next_statuses(a["status"], a["name"], a["board"]))
            a["status_set"] = self.lists.agency_set(a["name"], a["board"])    # another agency's (#219): its labels
            # A cleared unit, now free, on a call that is still open: it can go back to it (an agency's: in its set).
            mine = self.lists.unit_statuses_for(a["name"], a["board"])
            a["return"] = [c for c in back if c in mine] if (a["cleared_at"] and latest[(a["incident_id"], a["unit_id"])] == a["id"]
                                                             and by[a["incident_id"]]["status"] not in ("closed", "dismissed")
                                                             and self.lists.role(a["status"]) == "free") else []
            by[a["incident_id"]]["assignments"].append(a)
        for e in events:
            e["places"] = json.loads(e["places"]) if e.get("places") else []     # a note's "@" places (#67)
            by[e["incident_id"]]["events"].append(e)
        for d in disp:
            d["transmitted"], d["has_audio"] = bool(d["transmitted"]), bool(d["has_audio"])
            d["audio"] = d["audio"] or ("ready" if d["has_audio"] else "")     # pending | ready | failed | '' (none)
            d["unit_ids"] = json.loads(d["unit_ids"])
            d["remarks"] = d["tones"] = ""
            by[d["incident_id"]]["dispatches"].append(d)
        for r in by.values():
            n = -1                                       # remarks / tones follow their dispatch's entry
            for e in r["events"]:
                n += e["kind"] == "dispatch"
                if e["kind"] in ("remarks", "tones") and 0 <= n < len(r["dispatches"]):
                    r["dispatches"][n][e["kind"]] = e["text"].split(": ", 1)[-1]
        self._mark_notices(list(by.values()))
        for iid, w in worse_mod.told(self, ids).items():     # "Now: Structure fire" on the card (cad/worse.py)
            by[iid]["worse"] = w
        for r in by.values():
            r["events"] = r["events"][-max_events:]
            r["town"] = self.lists.event_town(r)
            r["joint_call"] = self.lists.joint_call(r)      # "Rye Brook": their call (their units first)
        return list(by.values())

    def incident_rows(self, closed_s: float = CLOSED_HOURS * 3600, closed_max: int = CLOSED_MAX) -> list[dict]:
        """The rows incidents() starts from: every open one (queued, pending, active: however old, a road closure can
        last days), plus those closed or dismissed in the last closed_s. No assignments, chronology or dispatches."""
        cutoff = self.clock() - closed_s
        rows = self.q("SELECT * FROM incidents WHERE status IN ('queued', 'pending', 'active') ORDER BY created_at DESC")
        rows += self.q("SELECT * FROM incidents WHERE status IN ('closed', 'dismissed') AND closed_at >= ? "
                       "ORDER BY closed_at DESC LIMIT ?", (cutoff, closed_max))
        return rows

    def incidents(self, closed_s: float = CLOSED_HOURS * 3600, closed_max: int = CLOSED_MAX) -> list[dict]:
        """Every open one (queued, pending, active: however old, a road closure can last days),
        plus those closed or dismissed in the last closed_s."""
        return self._attach(self.incident_rows(closed_s, closed_max))

    def incidents_lean(self) -> list[dict]:
        """incidents() with only what the app's lists and the change log need (#561; sizeup/api/v1/serialize.py
        incident_item): `assignments` (unit, name, status, times), `events` as just the newest id, `dispatches` without
        their audio and transmit state (the app is never sent those), and `radio_key`: what moves when the call's radio
        rows may have (None: none linked). No chronology row and no radio row is read here: the newest event id is one
        index lookup per call (events_incident ends in the rowid), so a long call costs what a short one does."""
        rows = self.incident_rows()
        if not rows:
            return rows
        ids = json.dumps([r["id"] for r in rows])
        by = {r["id"]: dict(r, emergency=bool(r["emergency"]), assignments=[], events=[], dispatches=[], radio_key=None)
              for r in rows}
        self._mark_notices(list(by.values()))
        for a in self.q("SELECT a.incident_id, a.unit_id, a.dispatched_at, a.enroute_at, a.onscene_at, a.cleared_at, "
                        f"u.name, u.status, a.cleared_at IS NULL AND {assumed('a')} AS assumed, {self._guess_column()} "
                        "FROM assignments a JOIN units u ON u.id = a.unit_id "
                        "WHERE a.incident_id IN (SELECT value FROM json_each(?)) ORDER BY a.id", (ids,)):
            by[a["incident_id"]]["assignments"].append(self._mark_assumed(a))
        for e in self.q("SELECT j.value AS incident_id, (SELECT MAX(id) FROM events WHERE incident_id = j.value) "
                        "AS newest FROM json_each(?) j", (ids,)):
            if e["newest"] is not None:
                by[e["incident_id"]]["events"] = [{"id": e["newest"]}]
        for d in self.q("SELECT incident_id, id, at, operator, kind, text, unit_ids FROM dispatches "
                        "WHERE incident_id IN (SELECT value FROM json_each(?)) ORDER BY at, id", (ids,)):
            by[d["incident_id"]]["dispatches"].append(dict(d, unit_ids=json.loads(d["unit_ids"] or "[]")))
        # the radio log's change log (comms.py): every writer of a row or a link notes it there; a "reset" entry when
        # many rows changed at once (a radio renamed: the talker shown on rows already logged)
        logged = self.q("SELECT 1 FROM sqlite_master WHERE name = 'radio_changes'")
        newest = "(SELECT MAX(seq) FROM radio_changes c WHERE c.traffic_id = l.traffic_id)" if logged else "NULL"
        reset = self.one("SELECT MAX(seq) AS s FROM radio_changes WHERE traffic_id = 'reset'")["s"] if logged else None
        for r in self.q(f"SELECT incident_id, COUNT(*) AS n, MAX({newest}) AS newest FROM radio_links l "
                        "WHERE incident_id IN (SELECT value FROM json_each(?)) GROUP BY incident_id", (ids,)):
            by[r["incident_id"]]["radio_key"] = (r["n"], r["newest"], reset)
        return list(by.values())

    def full(self, iid: int) -> dict:
        """One event with everything (the Incident Database opens old ones this way)."""
        return self._attach([self.incident(iid)])[0]

    def history(self, limit: int = 500) -> list[dict]:
        """The Incident Database: every numbered event, newest first, with the units sent."""
        rows = self.q("SELECT id, number, type, subtype, emergency, received_via, address, status, disposition, source, "
                      "created_at, closed_at FROM incidents WHERE number IS NOT NULL ORDER BY created_at DESC, id DESC "
                      "LIMIT ?", (limit,))
        if rows:
            ids = [r["id"] for r in rows]
            names: dict[int, list[str]] = {}
            for a in self.q(f"SELECT a.incident_id, u.name FROM assignments a JOIN units u ON u.id = a.unit_id "
                            f"WHERE a.incident_id IN ({','.join('?' * len(ids))}) ORDER BY a.id", ids):
                lst = names.setdefault(a["incident_id"], [])
                if a["name"] not in lst:
                    lst.append(a["name"])
            for r in rows:
                r["units"], r["emergency"] = names.get(r["id"], []), bool(r["emergency"])
            self._mark_notices(rows)
        return rows

    def unit_log(self, limit: int = 50) -> list[dict]:
        """Status changes with no incident (out of service, back in quarters)."""
        return self.q("SELECT * FROM events WHERE incident_id IS NULL AND kind != 'prealert' ORDER BY at DESC, id DESC LIMIT ?",
                      (limit,))
