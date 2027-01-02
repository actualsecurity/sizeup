"""The CAD service: what the web API and the monitor bridge call. Validates input (CadError =
a 400 with the reason), keeps the lists, store, run cards, dispatch audio and the transmitter together.

    monitor incident for Port Chester (60 Control page with PCFD's or Rye Brook's tones) -> from_monitor()
              -> queued CAD event (any other page stays a page row in the feed and Radio, #80)
    operator: Event info -> Accept event (numbered; a call -> Pending events, a notice -> its own list)
              -> recommend -> preview -> dispatch (assign, log, audio, NullTransmitter) -> Active events
              -> Close event with a disposition
    radio traffic (monitor) -> record_traffic(): the rig from the radio registry (radios.py), linked
              to the events its unit (or its tactical channel) was on (comms.py) -> /comms, event "Radio traffic"
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field, replace as replaced
from datetime import datetime
from pathlib import Path
from typing import Callable

from sizeup.logerr import kind as errkind
from sizeup import addrunit, phone as phones, polly, radionames, sourcekeys, tiers, updatenotice
from sizeup.cad import airport, commonplaces, dispatcher, eta, export, feedtypes, mapview, offcall, radiofolders, radioviews, runcards
from sizeup.cad import profiles as member_profiles
from sizeup.cad.automode import _key as unit_key
from sizeup.cad.store import APP_OPS
from sizeup.cad.activity import Activity
from sizeup.cad.prefs import Prefs
from sizeup.cad.alarms import Alarms
from sizeup.cad.automode import AutoDispatch
from sizeup.cad.comms import (COUNT_MINUTES, MAIN_LIMIT, MAX_ROWS, MUTE_MAX, OTHER_LIMIT, PAGE, PAGE_MAX, SOURCES_MAX,
                              UNITS_MAX, VIEWS, Comms)
from sizeup.cad.history import AddressHistory
from sizeup.cad.premise import Premise
from sizeup.cad.sttfix import SttCorrections
from sizeup.cad.siteinfo import SiteInfo
from sizeup.cad.hydrants import KEY_RE as HYDRANT_KEY
from sizeup.cad.hydrants import Hydrants
from sizeup.cad.around import Around
from sizeup.cad.surroundings import Surroundings
from sizeup.cad.lookup import Lookup, our_buildings
from sizeup.cad.notif import Notif
from sizeup.cad.mapobjects import MapObjects
from sizeup.cad.notices import Notices
from sizeup.cad.routenotices import RouteNotices
from sizeup.cad.testnotice import TestNotices
from sizeup.cad.footprints import LOTS, Footprints
from sizeup.cad import livespot
from sizeup.cad import routes as routes_mod
from sizeup.cad.ownbuildings import OwnBuildings
from sizeup.cad import streetspot
from sizeup.cad.preplan import Preplan
from sizeup.cad.preplan_docs import PreplanDocs
from sizeup.cad.reminders import Reminders
from sizeup.cad.feed import Feed
from sizeup.cad.newids import NewIds
from sizeup.cad.oos import OosNotices
from sizeup.cad.statushints import StatusHints
from sizeup.cad.sources import (MATCH_WINDOW_S, PAGING, PAGING_RANK, SAME_CALL_S, Sources, _dur, _hm, match_address, proper_case,
                                same_place, two_streets)
from sizeup.cad.radiolog import RadioLog
from sizeup.cad.opchannel import OpChannels
from sizeup.cad.outside import OutsideUnits
from sizeup.cad import pagenest, pageplace
from sizeup.cad import fulldept as fulldept_mod
from sizeup.cad import upgrade as upgrade_mod
from sizeup.cad import pagematch
from sizeup.cad import worse as worse_mod
from sizeup.cad import scope as scope_mod
from sizeup.cad.scope import Scope
from sizeup.cad import radios as radios_mod
from sizeup.cad.radios import OTHER_P25, Registry, RadioError, is_pcfd
from sizeup.cad.rigs import Rigs
from sizeup.cad import settings as settings_mod
from sizeup.cad import lists as lists_mod
from sizeup.cad.dispatcher import AudioUnavailable
from sizeup.cad.store import CLOSED_HOURS, OPERATOR_MAX, PERSON, TZ, UNTIL_GRACE_S, CadError, Store
from sizeup.cad.transmit import Transmitter, TxResult, make_transmitter
from sizeup.cad.voicequeue import VoiceQueue
from sizeup.fence import FencedWrite
from sizeup.dispatch import MilePlace, highway, highway_exit
from sizeup.geo.places import typed_range
from sizeup.radio.tones import base_name
from sizeup.timing import lap
from sizeup.tts import VoiceCfg
from sizeup.tts import voices as tts_voices

AUDIO_NAME = re.compile(r"[0-9a-f]{20}")
COMMS_CACHE_S, COMMS_CACHE_N = 10.0, 32     # GET /api/cad/comms: an answer reused this long, at most this many kept (#284)
# GET /api/cad/comms: any of these asks for a page of a view (#415, Cad._comms_page), none: Main and Other as before
COMMS_PAGE_PARAMS = ("view", "system", "group", "source", "service", "tier", "dept", "safety", "mute", "before", "changed", "at",
                     "linked")
# radio_traffic columns the Radio view never reads (#284: smaller answer); corr_*: sent as fixed_text / fixes (#879)
COMMS_UNSENT = ("call_id", "turn", "updated_at", "corr_text", "corr_rules", "corr_v")
FIRE_KINDS = ("chief", "engine", "ladder", "tower", "rescue", "utility", "marine")
PREVIEW_KEEP_S = 24 * 3600
RETAG_DAYS = 30            # a source's service changed: its rows this recent re-tagged (Cad.retag_services)
RETAG_PAUSE_S = 0.05       # ... between batches (the store's lock let go for live writers)
# A dispatch whose voice was never attached (#426): the row's audio_note, as "Voice unavailable — ...: text only".
VOICE_RESTARTED = "Voice not rendered — the hub restarted first: text only"
VOICE_BUSY = "Voice not rendered — too many dispatches waiting for theirs: text only"
VOICE_STOPPING = "Voice not rendered — the hub was stopping: text only"
VOICE_LATE = "Voice too late: text only"
VOICE_SLOW = "Voice too slow: text only"
# a page heard longer before it got here than PAGE_LATE_S (a station cut off, its backlog) is no new dispatch: as a
# county call first seen late. Longer than PAGE_LATE_MAX_S: no outage, a wrong clock, so it is taken as new
PAGE_LATE_S, PAGE_LATE_MAX_S = MATCH_WINDOW_S, 7 * 86400.0
VOICE_STALE_S = 45.0     # a voice not started this long after its dispatch is not rendered (it would play stale)
VOICE_BUDGET_S = 25.0    # one render, at most: Polly's retries plus the station's 20 s can't hold the queue longer
MAX_UNITS = 30
VOICE_SAMPLE = "Engine 60, respond to 1 Main Street, structure fire. Time out 14:32."   # Settings > Voice > Preview
GEO_WINDOW = 0.25        # suggestions this close to the best one are ordered by town first
PLACE_KINDS = ("address", "intersection", "street", "place", "milemarker", "exit", "hydrant")   # a note's "@" places
PLACE_FIELDS = ("kind", "label", "sub", "lat", "lon", "source", "category", "detail", "route", "dir", "value",
                "precision", "score", "at", "key", "hydrant")
HYDRANT_Q = re.compile(r"(?:hydrants?|hyd|fh)\b[\s#:.-]*", re.I)    # "@hydrant 9001", "@hyd oos": hydrants first (#840)


@dataclass
class Settings:
    db: str = ""                                   # "" = in memory (tests)
    audio_dir: str = ""                            # "" = next to the db (in memory: a temp dir)
    lists: str = ""                                # "" = data/cad_lists.json
    department: str = "Port Chester Fire"          # first words of every dispatch
    monitor_departments: tuple[str, ...] = ("Port Chester FD", "Rye Brook FD")   # their tones -> queued (#80)
    paging: tuple[str, ...] = ("South 2",)        # the paging channels: their rows are pages (the feed, Radio)
    tones: tuple[tuple[float, float], ...] = ((903.2, 1.0), (810.2, 3.0))
    voice: str = "Samantha"                        # tts_engine "say": a `say -v` voice; "kokoro": a Kokoro voice; "polly": "Matthew"
    rate_wpm: int = 0
    tts_engine: str = "say"                        # "kokoro" | "polly" | "say" | "none"; the config's default is kokoro, "say" here
    speed: float = 1.0                             # keeps tests off any running TTS server (sizeup/tts.py)
    tts_port: int = 8093
    fallback_voice: str = "Samantha"
    polly_region: str = ""                         # "" = AWS_REGION (sizeup/polly.py)
    repeat: int = 2
    transmit: bool = False
    channels: tuple[str, ...] = ("FG1", "PC repeater")
    tactical: tuple[str, ...] = ("FG1",)          # analog fireground channels: their traffic goes on the active events
    incident_talkgroups: tuple[int, ...] = (307, 333)   # P25: where 60 Control answers our units
    airport_talkgroups: tuple[int, ...] = (333,)        # P25 Airport Incident: an open Airport event's (#87)
    airband: tuple[str, ...] = ()                  # HPN ATC channels (#233): never Main in Radio (busy, not ours)
    radio_seed: str = ""                           # "" = data/radio_ids.json
    streetview_key: str = field(default="", repr=False)   # [streetview] google_key: GET /api/cad/streetview ("" = off)
    streetview_limit: int = 4500                           # [streetview] monthly_limit: panoramas opened per month (0 = no limit)


def _short(why: str, n: int = 160) -> str:
    return why if len(why) <= n else why[:n - 1].rstrip() + "…"


def _inner(note: str) -> str:
    """'Voice unavailable — station offline since 14:02: text only' -> 'station offline since 14:02'."""
    return note.removeprefix("Voice unavailable — ").removesuffix(": text only")


def _text(body: dict, key: str, max_len: int, required: bool = False) -> str:
    v = body.get(key, "")
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise CadError(f"{key}: text")
    v = v.strip()
    if required and not v:
        raise CadError(f"{key}: required")
    if len(v) > max_len:
        raise CadError(f"{key}: at most {max_len} characters")
    return v


def _num(body: dict, key: str, lo: float, hi: float) -> float | None:
    v = body.get(key)
    if v is None or v == "":
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise CadError(f"{key}: a number from {lo} to {hi}")
    return float(v)


def _count(body: dict, key: str, hi: int) -> int | None:
    """A whole number 0..hi (or a string of digits), None for none."""
    v = body.get(key)
    if v in (None, ""):
        return None
    if isinstance(v, str) and v.strip().isdigit():
        v = int(v.strip())
    if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= hi:
        raise CadError(f"{key}: a whole number up to {hi}")
    return v


MAP_LAYER_KEY = re.compile(r"[a-z][a-z0-9_:-]{0,47}")      # "cameras", "gis:hydrants"


def _map_layers(v) -> str:
    """An event's own map layer set (#111): {layer: true | false}, stored as sorted JSON; null / {} clears it
    (the viewer's default set again)."""
    if v is None or v == {}:
        return ""
    if not isinstance(v, dict) or len(v) > 64 or not all(isinstance(k, str) and MAP_LAYER_KEY.fullmatch(k) and isinstance(b, bool)
                                                         for k, b in v.items()):
        raise CadError("map_layers: {layer: true | false} (up to 64 layers), or null for the default")
    return json.dumps(dict(sorted(v.items())), separators=(",", ":"))

def _priority(body: dict) -> int | None:
    v = body.get("priority")
    if v in (None, ""):
        return None
    if isinstance(v, bool) or v not in (1, 2, 3, "1", "2", "3"):
        raise CadError("priority: 1, 2 or 3")
    return int(v)


def _bool(body: dict, key: str) -> bool | None:
    v = body.get(key)
    if v is None:
        return None
    if not isinstance(v, bool):
        raise CadError(f"{key}: true or false")
    return v


def services_rev(m: dict | None) -> str:
    """A short fingerprint of the admins' service choices ("" none): the pages ask again when it moves."""
    return hashlib.sha256(json.dumps(m, sort_keys=True).encode()).hexdigest()[:10] if m else ""



STATE_CLOCK_S = 60.0   # Cad.state / clears: rebuilt at least this often, a write or not (what ages with the clock)


def _readings(v) -> list[dict]:
    """An event's geo_alts, as its row (JSON) or a listed event (a list) has it."""
    if not isinstance(v, list):
        try:
            v = json.loads(v or "[]")
        except ValueError:
            return []
    return [a for a in v if isinstance(a, dict)] if isinstance(v, list) else []


def _shows(shown, address) -> bool:
    """The card's text `shown` already says `address`."""
    return bool(shown and address) and (shown == address or same_place(shown, address)
                                        and not two_streets(shown, address))


class Cad:
    @property
    def may_write(self) -> Callable[[], bool]:
        """The hub's single-writer fence (sizeup/fence.py; the App sets it): the store's, so that while it says False
        nothing at all is written to cad.sqlite, a GET's side effects included (#501)."""
        return self.store.may_write

    @may_write.setter
    def may_write(self, fn: Callable[[], bool]) -> None:
        self.store.may_write = fn

    def __init__(self, s: Settings, geocoder: Callable[[str], list[dict] | None] | None = None,
                 log: Callable[[str], None] = print, clock: Callable[[], float] = time.time):
        self.s, self.geocoder, self.log, self.clock = s, geocoder, log, clock
        self.profiles = False        # member profiles (#1273): [mobile] features "profiles", set by app.make_server
        self.driver_lists = False    # the rigs a person drives (#1393): [mobile] features "driver_lists", likewise
        self.update_notice = updatenotice.Notice()     # "update coming" on the consoles (sizeup/updatenotice.py)
        self._acks_good: dict | None = None            # the last notice_acks read, and whether reading them fails now
        self._acks_failed = False
        self.lists = lists_mod.load(s.lists or None)          # ListsError: the file says what's wrong
        self.store = Store(s.db or ":memory:", clock=clock, lists=self.lists)
        self.store.log = log
        for m in self.store.migrated:
            log(f"CAD: {m}")
        if s.audio_dir:
            self.audio_dir: Path | None = Path(s.audio_dir)
        elif s.db:
            self.audio_dir = Path(s.db).parent / "dispatch-audio"
        else:
            self.audio_dir = None                      # made on first render
        self.transmitter: Transmitter = make_transmitter(s.transmit, log)
        self._render_lock = threading.Lock()           # one `say` at a time
        # A dispatch answers before its voice is rendered (#426): the render, the key-up and the row's audio are a
        # job on one worker, in order (sizeup/cad/voicequeue.py). may_write: the hub's single-writer fence
        # (sizeup/fence.py; the App sets it); on_dispatch: push_now(), the web server's
        # poke (a dispatch is logged or its voice is on its row; a page made or changed a call).
        self.voice = VoiceQueue(self._voice_job, log)
        self._shut = False                             # shutdown() done
        self.may_write: Callable[[], bool] = lambda: True
        self.on_dispatch: Callable[[], None] | None = None
        self.voice_stale_s, self.voice_budget_s = VOICE_STALE_S, VOICE_BUDGET_S
        # A voice the last process never finished: too old now, failed (text only); a younger one is rendered by
        # resume_voice(), once the App has wired the voice (remote_voice, audio_blobs, the fence).
        swept = self.store.fail_pending_voice(VOICE_RESTARTED, before=self.clock() - self.voice_stale_s)
        if swept:
            log(f"CAD: {swept} dispatch(es) left waiting for their voice by a restart: marked failed (text only)")
        self._state: tuple[int, dict] | None = None
        self.firehouses = mapview.load_firehouses()          # the maps' stations (a unit's home station is one)
        self.eta = eta.Params()                              # the ETA estimates' settings (Settings > Dispatch)
        self.map_display = mapview.display_zooms()           # the rigs' zooms on the maps (Settings > App > Console > General > Map display, #376)
        self.em_prominent = list(settings_mod.EM_DEFAULT)    # the Radio page's loud emergencies (Settings > Radios)
        self.radio_folders: dict | None = None               # the Radio page's folders (#607): None the default
        self.radio_views: list | None = None                 # ... and its views (radioviews.py): None the coded ones
        self.radio_services: dict[str, str] = {}             # the admins' service per source (Settings > Radios)
        self.fm_main_over: dict[str, bool] = {}              # an FM / airband channel's Main switch, where not its default
        self._retag_lock = threading.Lock()                  # one re-tag at a time (retag_services)
        self.retag_thread: threading.Thread | None = None    # the last one started
        self._retags: list[threading.Thread] = []            # every one started and not yet joined (shutdown, #740)
        self.retag_waiting: set[str] = set()                 # sources whose re-tag waits for the station's talkgroups
        self._clears: tuple[int, dict] | None = None         # (rev, Store.recent_clears): returning rigs
        self.settings = settings_mod.Editor(self)           # the Settings page's edits over the data file
        # Per-person activity on the hub (sizeup/cad/activity.py): who signed in, did and was refused what.
        self.activity = Activity(self.store, lambda m: self.log(m))
        self.prefs = Prefs(self.store, self.settings)        # each person's own console choices (#823)
        self.settings.startup()
        n = self.store.sync_units()
        if n:
            log(f"CAD: added {n} units from {Path(self.lists.path).name}")
        self.store.quarters_status = lambda: self.eta.quarters_status    # where a released placeholder goes (AQ)
        self.store.back_s = lambda: self.eta.back_min * 60.0             # ... and a rig of ours, by itself (offcall.py)
        self.store.home_window = self._home_window
        released = self.store.release_stale()        # units left on a closed call's status (#232): back to free
        if released:
            log(f"CAD: released {len(released)} unit(s) left on a closed call's status: "
                + ", ".join(f"{r['unit']} {r['from']} -> {r['to']} ({r['number'] or 'no number'})" for r in released))
        freed = self.store.release_placeholders()    # a department's placeholder its unit already signed on for: back
        if freed:                                    # in quarters (the rule from now on, for calls open from before)
            log(f"CAD: released {len(freed)} department placeholder(s) a unit of theirs signed on for")
        nodept = self.lists.no_department()
        if nodept:                                   # never release a placeholder: no department to match
            log(f"CAD: {len(nodept)} board unit(s) name no department (never release a department placeholder): "
                + ", ".join(nodept[:10]))
        if runcards.seed(self.store, fill=bool(self.store.migrated)):
            log("CAD: seeded default run cards (a stand-in: edit them to PCFD policy)")
        self.radios = Registry(self.store, s.radio_seed or None)
        self._hints_lock = threading.Lock()                   # another system's "likely agency" hints, cached (radio_hints)
        self._hints: tuple[float, dict] | None = None
        n = self.radios.seed()
        if n:
            log(f"CAD: seeded {n} radio IDs ({len(self.radios.plan['conflicts'])} conflicts left unmapped)")
        self.comms = Comms(self.store, s.tactical, s.incident_talkgroups, clock=clock, paging=s.paging,
                           airport_tgs=s.airport_talkgroups)
        self.comms.log = self.log
        # talker labels from Settings > Radios > Radio IDs as they are now, on every row read (radios.show_talkers); an
        # edit there reloads the Radio pages' rows and rebuilds the state (_radio_labels_changed)
        self.radios.say = self.log
        self.comms.talkers = self.radios.show_talkers
        self.comms.named = self.radios.named_talker
        self.radios.on_change(self._radio_labels_changed)
        self.comms.prune()
        self._comms_cache: dict = {}       # GET /api/cad/comms answers by (filters, revs), COMMS_CACHE_S (#284)
        self._sources_cache: dict = {}     # GET /api/cad/comms/sources: {may see context: (rev, the tree)}
        # Who is talking on HPN Tower (#252, sizeup/atc_talkers.py): the callsign heard, matched to ADS-B, on each airband
        # row ("atc"), speech-derived (never a radio ID). The app hands it the transcripts and the Aircraft layer's pictures.
        from sizeup.atc_talkers import AtcTalkers
        self.atc_talkers = AtcTalkers(self, s.airband, log=log, clock=clock)
        self.comms.atc = self.atc_talkers.decorate
        # The 60 Control feed: the incident talkgroup(s) and every page on the paging channel(s) (#80).
        self.feed = Feed(self.store, lambda: self.lists, has_clip=lambda cid: self.has_clip(cid), paging=s.paging)
        self.comms.in_state = self.feed.shows            # a transmission on no incident, not the feed's: no rebuild
        # Unit statuses suggested from what is heard on our fire channels (#37): a dispatcher accepts or dismisses each.
        self.hints = StatusHints(self.store, lambda: self.lists, channels=s.tactical,
                                 talkgroups=tuple(dict.fromkeys((*s.incident_talkgroups, *s.airport_talkgroups))), log=log)
        # Out of service is a person's to end (sizeup/cad/oos.py): what automation was refused on such a unit, with
        # "In service?" for a person.
        self.oos = OosNotices(self)
        self.comms.on_text = self._on_text
        self.comms.voice_units = self.hints.units_known  # 60 Control's words under a rig's ID (#1484)
        self.comms.fix = self.hints.decorate             # the Radio rows: misheard status words put back, heard on hover
        # Incident sources, ranked (#297, sizeup/cad/sources.py): external CAD feeds first, the paging decoder the backup;
        # which may make an incident, whose fields win, the possible-incoming notices. The app starts its ticker.
        self.sources = Sources(self, clock=clock, log=log)
        self.store.feed_aliases = self.sources.feed_unit_aliases
        # Dispatch modes (#311, sizeup/cad/automode.py): 60 Control dispatching moves a feed's incident through the call
        # by itself (accept, units, statuses, close), PCFD dispatching leaves it queued. The per-incident radio log in
        # both (sizeup/cad/radiolog.py): transmissions naming its units, address or place, or on its fireground channel.
        self.auto = AutoDispatch(self, clock=clock, log=log)
        self.sources.on_possibly = self.auto.possibly
        # Another department's units on our calls (mutual aid, sizeup/cad/outside.py): from the feed's unit lists and the
        # radio, assigned beside ours, never board units
        self.outside = OutsideUnits(self, clock=clock)
        self.radiolog = RadioLog(self)
        # The county talkgroup an incident is worked on when it isn't ours (sizeup/cad/opchannel.py): from dispatch's
        # words, the feed, its units' radios or a person; its traffic goes on the incident, promoted in speech-to-text
        self.opchan = OpChannels(self)
        self.comms.channel_links = self.opchan.rule_links
        self.comms.on_pages_linked = lambda iid, ids: [self.opchan.heard(t) for t in ids]
        # A unit put on an incident (by a person, the feed or the radio): the radio log again for it, back to the
        # incident's dispatch (#370), off this thread
        self.store.on_assigned = lambda iid, names: self.radiolog.units_soon(iid)
        self.store.on_unassigned = self.radiolog.units_soon     # ... taken off before it went: its mentions there go
        # Full department or specific units (#370, sizeup/cad/scope.py): from the page, then the feed
        self.scope = Scope(self)
        self.sources.on_page_moved = self.scope.move
        self.sources.on_call_reported = self._split_joined
        self.sources.on_page_swept = self._page_swept       # ... and enriches it as a page that joined does
        # FG1 radio IDs nobody has named yet (#163): "Radio 1234 (MDC) on FG1: who is this?" on the console.
        self.newids = NewIds(self)
        # A dongle swapped for a new one (sizeup/radio/replace.py): the app sets where the offers are read (the station's
        # sdr state); the console asks "New SDR <serial>: use it for <jobs>?" (static/dongle-swaps.js)
        self.dongle_swaps_source: Callable[[], list] | None = None
        self.dongle_auto_replace = False      # Settings: dongle_swap/auto_critical (sizeup/cloud/dongleswap.py)
        # The emergency button and a mayday heard on our fire channels (sizeup/cad/alarms.py, #128): the app feeds it
        # transmissions on the CAD of record; every console and wall board shows them until acknowledged.
        self.alarms = Alarms(self, lambda m: self.log(m))
        self.pushes = None             # sizeup/notify.py Pushes (the app sets it): Settings > Platform > Alerts > Pushes
        # Set by the app: who is transmitting now (sizeup/radio/live.py) and whether a clip's audio is still kept.
        self.live: Callable[[], list[dict]] = lambda: []
        # live audio from the key-up (#986, sizeup/cloud/liveaudio.py Relay.state): the hub's; None elsewhere (no section)
        self.live_audio: Callable[[], dict] | None = None
        self.paging: Callable[[], list[dict]] = lambda: []      # a page going out now (sizeup/radio/livepage.py)
        self.has_clip: Callable[[str], bool] = lambda cid: False
        # the app's recordings (#564, sizeup/api/v1/audio.py), set by the app: a clip's bytes (OSError: not readable
        # now), a channel's Record switch and whether the station is there. Unset: nothing is played
        self.clip_audio: Callable[[str], bytes | None] = lambda cid: None
        self.clip_local: Callable[[str], bytes | None] = lambda cid: None     # ... only if no store need be asked
        self.channel_record: Callable[[str], bool] = lambda label: False
        self.station_here: Callable[[], bool] = lambda: False
        # (#1585) this page card's second reading is on its way (the hub sets it; None: no second reading here)
        self.second_owed: Callable[[str], bool] | None = None
        # Is this talkgroup "Main" (the station's switch, Settings > Radios)? The app sets it; alone: the incident talkgroups.
        self.main_tg: Callable[[int], bool] = lambda tg: tg in s.incident_talkgroups
        # Our calls = the county's Main (main_tg) + other systems' Main switches [(system, tg)]: nothing else reads these
        self.ours_others: Callable[[], list] = lambda: []
        self.live_relay = None               # the hub's live-audio relay (cloud/liveaudio.py), for the app's listens (#564)
        # the hub's: the station's last status (None: none yet) and its clock's distance from ours (#1394)
        self.station_report: Callable[[], dict | None] | None = None
        self.station_skew: Callable[[], float] | None = None
        # when something was heard, on this machine's clock, if that was while the station was cut off from it, else None
        # (the hub's: sizeup/cloud/cutoff.py). None: the radios are here, nothing gets here late
        self.heard_cut_off: Callable[[float, float], float | None] | None = None
        # The Radio page's source tree (#415, comms_sources): every known talkgroup as the monitor's state lists it
        # ([{source, system, name, group, service, tier, ours, encrypted, department, last}], App.talkgroups_state; the
        # hub: the station's), and each P25 system's label ({name: label}). Without them: what the log itself says.
        self.source_rows: Callable[[], list[dict]] = lambda: []
        # False while source_rows are only the last known ones (the hub after a restart): no re-tag acts on them
        self.rows_reported: Callable[[], bool] = lambda: True
        self.source_systems: Callable[[], dict[str, str]] = lambda: {}
        self.source_freqs: Callable[[], dict[str, str]] = lambda: {}      # an FM / airband channel's MHz, by its label
        # The maps (sizeup/cad/mapview.py): live unit positions {code: {lat, lon, at, heading?, speed?, source?}}.
        # The single input (#358): sizeup/cad/rigs.py, a rig's signed-in device (#1285) and any other source.
        self.rigs = Rigs(self)
        self.positions: Callable[[], dict[str, dict]] = self.rigs.positions
        # The probable path of each responding rig (#360, sizeup/cad/routes.py): the app sets it when the road graph
        # is on (sizeup/roadgraph.py); None: no routes, the maps draw the straight line and estimates stay straight-line.
        self.routes = None
        self.parking = streetspot.Parking()      # where rigs on location park on the street (the maps only)
        self._ways_out = None                    # firehouses_out's, kept
        # where a live rig, and a person in their own car, are drawn (#1661, sizeup/cad/livespot.py): in memory only
        self.livespots = livespot.Spots()
        self.peoplespots = livespot.Spots(park=False)
        self._parked_rows = None
        # [cloud] role = "hub" (sizeup/cloud/hub.py): the voice is Amazon Polly's, rendered here
        # (tts_engine "polly"), else the station's: remote_voice(job) -> (WAV bytes, "Voice: ...") or
        # AudioUnavailable, also Polly's fallback; audio_blobs keeps the dispatch audio in SQLite (the
        # hub's disk is thrown away on a redeploy). cloud(): the
        # station / hub connection for the console's header ({role, ...}), None all-in-one.
        self.remote_voice: Callable[[dict], tuple[bytes, str]] | None = None
        self.audio_blobs = None
        self.cloud: Callable[[], dict | None] = lambda: None
        # The phone pre-alert from Tapout (sizeup/prealert.py PreAlerts), set by the app on the CAD of
        # record (hub, all-in-one) when [prealert] is on; None: no pre-alerts here.
        self.prealert = None
        # Airport pre-alerts (sizeup/cad/airport_alerts.py, #233): HPN ATC's rule hits (sizeup/atc.py), and any other
        # source that hands one in (#235: our ADS-B receiver). Shown with the phone pre-alerts; accept makes a pending event.
        from sizeup.cad.airport_alerts import AirportAlerts
        self.airport_alerts = AirportAlerts(self, log=log)
        # ... and the ones that build up over several transmissions (#369, sizeup/airport_watch.py): an abnormal go-around
        # on HPN ATC followed through its frequency changes, "alert level N" on 60 Control's fire radio (_on_text)
        from sizeup.airport_watch import AirportWatch
        from sizeup.alert_aircraft import AlertAircraft
        self.airport_watch = AirportWatch(self.airport_alerts, s.airband,
                                          fire_talkgroups=(301, *s.incident_talkgroups, *s.airport_talkgroups),
                                          log=log, clock=clock)
        self.alert_aircraft = AlertAircraft(self)          # ... and an alert level's aircraft on ADS-B (#1463)
        # Radio pre-alerts (sizeup/intel, #411): police / fire chatter rules -> events, pushed on the INTEL kind. Fed by
        # _on_text (our channels) and Comms.on_context_text (other systems' rows, #483); the app starts its thread on the
        # CAD of record and sets its leader check, locator and notifier. Never writes incidents, links, incoming or alarms.
        from sizeup.intel.admin import IntelAdmin
        from sizeup.intel.engine import IntelEngine
        self.intel = IntelEngine(settings=lambda: {k: self.settings.section(k) for k in ("intel", "intel_packs", "intel_rules")},
                                 store=self.store, clock=clock, log=log, tz=TZ)
        self.intel.talkers.radios = self.radios          # who keyed up: Settings > Radios > Radio IDs' labels (#844)
        from sizeup.intel.infer import Inference           # the model behind the rules: off unless Settings turn it on
        self.intel.infer = Inference(settings=lambda: self.intel.policy.cfg, store=self.store, clock=clock, log=log, tz=TZ,
                                     worker=True)            # its calls on the "infer" thread, never the engine's
        # the local model behind the police rules (sizeup/intel/backing.py): the hub's GPU worker when one is there,
        # else rules only; its answers applied on its own thread, never the one that resolves them
        from sizeup.intel.backing import ModelBacking
        self.intel.backing = ModelBacking(settings=lambda: self.intel.policy.cfg, store=self.store, clock=clock, log=log,
                                          tz=TZ, worker=True)
        self.intel.backing.history = self.intel_site_lines
        self.intel_admin = IntelAdmin(self, self.intel)
        self.intel.incidents = self.intel_incidents             # an event at one of ours: linked, never a new lead
        self.intel.fire_incidents = self.intel_fire_incidents   # a fire-related one the FD is already at: no pre-alert
        self.comms.on_context_text = self.intel.consider      # comms.py calls it with the str tid, after commit (#483)
        self.comms.on_late_text = self._on_late_text          # a P25 call from while sizeup was down (#747)
        self.comms.on_intel_text = self.intel.consider        # a catch-up's text on a push source of ours: intel only
        self.comms.on_keyup = self._on_late_text              # a row still transcribing (#927): the same, no words yet
        # The place search (sizeup/geo/places.py, #67): the app sets place_source, a function that builds the
        # PlaceIndex over its gazetteer (once, on first use); None: no gazetteer, no place suggestions.
        self.place_source: Callable[[], object] | None = None
        self._place_ix = None
        self._places_map = None                # (the names' version, the GeoJSON, its ETag): places_map
        # A new call's location (#204), set by the app over the same gazetteer (sizeup/geo/pagegeo.py):
        # detail_source(suggestion) -> {place, street_address, address_checked, cross, block} (location_detail) and
        # here_source(lat, lon, places) -> what is at a point on the map (what_is_here). None: not here.
        self.detail_source: Callable[[dict], dict] | None = None
        self.here_source: Callable[..., dict] | None = None
        # The intersection search (#213, sizeup/geo/intersections.py): cross_source builds it over the same gazetteer
        # (once, on first use); "N Main St / Westchester Ave" in the location box. None: not here.
        self.cross_source: Callable[[], object] | None = None
        self._cross_ix = None
        # street_source() -> {town: [street name]}: the gazetteer's streets, for a page's misheard street (Sources:
        # snap_street, read once). None: no street list, no snapping.
        self.street_source: Callable[[], dict] | None = None
        self.ground_source = None        # the gazetteer itself: which two of those streets are one (sources.TWINS)
        self._cross_lock = threading.Lock()      # its own: the PlaceIndex is built with it (under _place_lock)
        self._details: dict[tuple, dict] = {}
        self._place_lock = threading.Lock()
        # The radios' side of Settings > Radios > Channels / Vocabulary (sizeup/channels.py): the app
        # (App) answers channels_locked(), set_talkgroup(tg, record), channels_changed(), aws_channels(), record_only(),
        # vocabulary_suggestions() / _push(phrases) / _state(), aws_status(), aws_limit_default(). None: alone.
        self.radio_ctx = None
        # The tone book's names for PCFD and Rye Brook ("Port Chester · Fire", #122): their pages are queued. The app sets it.
        self.monitor_names: set[str] = set()
        # Settings > App > Console > General > Camera wall (#125): every camera with where it falls in our area (sizeup/roads.py
        # Roads.settings_rows); the app sets it. None: no highway layers here.
        self.camera_area: Callable[[], dict] | None = None
        # The camera DVR's pins (#277, sizeup/dvr.py Dvr.pin(cid, on) -> its status); the app sets it.
        self.dvr_pin: Callable[[str, bool], dict] | None = None
        # Incident attachments (#323, sizeup/attachments.py Attachments); the app sets it. None: none here.
        self.attachments = None
        # Settings > Data sources (#186): the hub's data pulls (sizeup/datasources.py DataSources); the app sets it.
        # None: no data sources here (GET /api/cad/datasources says so).
        self.datasources = None
        # Metro-North's trains (#362): a counter that moves with each new read; the page reloads the layer when it does
        self.trains_rev: Callable[[], int | None] = lambda: None
        # GET /api/cad/tones (#80): the pairs named from the console and the names to pick from; the app sets it.
        self.tone_names: Callable[[], dict] = lambda: {"named": self.settings.tone_rows(), "names": list(s.monitor_departments),
                                                        "ours": list(s.monitor_departments)}
        # Address history and search (#403, sizeup/cad/history.py): each incident's address and building keys, History
        # here, the Search page and its FTS index; the app starts its background backfill (addrs.start()). Premise
        # notes (sizeup/cad/premise.py): what crews should know about a building, on every call there.
        self.addrs = AddressHistory(self, clock=clock, log=log)
        self.premise = Premise(self)
        # Pre-plan points (#456, sizeup/cad/preplan.py): where a building's Knox box, FDC, shutoffs ... are, on the map of
        # every call there. gis: the county layers (the app sets it: the building footprints a point is linked to).
        self.preplan = Preplan(self)
        # Hand-corrected transcripts (sizeup/cad/sttfix.py): the private reference set for speech-to-text evaluation (#428)
        self.stt_fix = SttCorrections(self)
        # The department's own buildings (#1181, sizeup/cad/ownbuildings.py): the layer over the county's footprints
        self.own_buildings = OwnBuildings(self)
        self.gis = None
        # Site documents (#459, sizeup/cad/preplan_docs.py): a building's floor plans (on the call's map) and other
        # documents; .store: where their bytes are (sizeup/docstore.py; the app sets it)
        self.preplan_docs = PreplanDocs(self)
        self.siteinfo = SiteInfo(self)                  # the app's reading and adding of both (#1327)
        # Hydrants (#799, sizeup/cad/hydrants.py): the department's overlay on the county's hydrant layer (status, flow,
        # class ...): the gis serves the layer through it (the app sets gis.overlays), each open call gets its nearest
        self.hydrants = Hydrants(self)
        self.surroundings = Surroundings(self)     # what a size-up shows around a call (sizeup/cad/surroundings.py)
        self.around = Around(self)                 # weather, road closures, rail and highways around it (#1262)
        self.lookup = Lookup(self)                 # an address or place looked up with no call (#1257)
        # A notification's sub-type and the hydrants out of service it names (sizeup/cad/notif.py): the admins' rules
        # over its comments; a hydrant linked to it keeps it open until back in service
        self.notif = Notif(self)
        self.notices = Notices(self)                  # ... and one that stays up until its time (notices.py)
        self.mapobjects = MapObjects(self)             # the app's map with no call open (#1709, mapobjects.py)
        self.route_notices = RouteNotices(self)       # a road closed on a rig's way to a call (routenotices.py)
        self.tests = TestNotices(self)                # a page that is only a test: a quiet notice (testnotice.py)
        # A call's building (sizeup/cad/footprints.py): the county footprint(s) its address, range or place name is, lit
        # whole on its maps; .gaz the gazetteer's address points (the app sets it)
        self.footprints = Footprints(self)
        # Reminders (sizeup/cad/reminders.py): a call or unit left too long in one state flashes; an OK is shared
        self.reminders = Reminders(self)

    @property
    def gis(self):
        return self._gis

    @gis.setter
    def gis(self, gis) -> None:
        """Its buildings layer is read with ours over it (every reader's: sizeup/cad/ownbuildings.py)."""
        self._gis = gis
        if hasattr(gis, "merges"):
            gis.merges["buildings"] = self.own_buildings
            self.own_buildings.county_changed()

    @classmethod
    def from_config(cls, cfg, geocoder=None, log=print) -> Cad:
        return cls(Settings(db=cfg.cad_db, lists=cfg.cad_lists, department=cfg.cad_department,
                            monitor_departments=tuple(cfg.cad_monitor_departments), tones=tuple(cfg.dispatch_tones),
                            voice=cfg.dispatch_voice, rate_wpm=cfg.dispatch_rate, repeat=cfg.dispatch_repeat,
                            tts_engine=cfg.dispatch_tts_engine, speed=cfg.dispatch_speed, tts_port=cfg.dispatch_tts_port,
                            fallback_voice=cfg.dispatch_fallback_voice, polly_region=cfg.dispatch_polly_region,
                            transmit=cfg.dispatch_transmit, channels=tuple(cfg.dispatch_channels),
                            tactical=tuple(c.label for c in cfg.channels if c.kind == "traffic") or ("FG1",),
                            paging=tuple(c.label for c in cfg.channels if c.kind == "paging") or ("South 2",),
                            airband=tuple(c.label for c in cfg.channels if c.kind == "airband"),
                            incident_talkgroups=tuple(sorted(cfg.p25_incident_talkgroups)),
                            streetview_key=cfg.streetview_google_key, streetview_limit=cfg.streetview_monthly_limit),
                   geocoder=geocoder, log=log)

    # -- state ----------------------------------------------------------------------------------

    def state(self) -> dict:
        """Pushed to /cad once a second; rebuilt only when something changed."""
        rev = self.store.rev
        # and the minute: what the build reads against the clock (the closed calls' 24 h, a premise note's expiry, the
        # returning rigs) is never more than a minute behind, with no write to move the rev (#446: no rev without one).
        # state_rev, not rev: a transmission on no incident and not in the feed moves rev (comms_rev) and rebuilds
        # nothing (Comms.record: quiet_for_state)
        # and the Radio IDs' labels (radios.labels_rev, #977): an edit there builds the incidents' Radio cards again
        key = (self.store.state_rev, int(self.clock() // STATE_CLOCK_S), self.own_buildings.gen, self.premise.gen,
               self.preplan.gen, self.preplan_docs.gen, self.radios.labels_rev)
        if self._state is None or self._state[0] != key:
            cards = runcards.cards(self.store)
            lap("run_cards")
            self.addrs.key_open()                         # a new or moved address keyed first: its notes show (#403)
            lap("addresses")
            incs = self._with_radio(self.store.incidents())
            lap("incidents")
            self.premise.decorate(incs)
            self.preplan.decorate(incs)                   # its building's pre-plan points (#456)
            self.hydrants.decorate(incs)                  # its nearest hydrants, the out-of-service ones (#799)
            self.notif.decorate(incs)                     # a notification's sub-type and its hydrants OOS (notif.py)
            self.notices.decorate(incs)                   # what is out until when, on it and at its building (notices.py)
            lap("buildings")
            self.footprints.decorate(incs)                # its building's footprint(s), lit on its maps
            lap("footprints")
            try:
                self.sources.decorate(incs)               # a feed's jurisdiction and run numbers on the incident (#297)
            except Exception as e:  # noqa: BLE001
                self.log(f"CAD: incident sources: {type(e).__name__}")
            lap("sources")
            self._decorate_auto(incs)
            lap("dispatch_mode")
            units = self.store.units()
            self._state = (key, {
                "department": self.s.department,
                "dispatch_mode": self.auto.state(),       # #311: the header's switch
                "lists": self.lists.public(),
                "units": units,
                "incidents": incs,
                # what has been left too long (Settings > Dispatch > Reminders): since / due by the hub's clock
                "reminders": self.reminders.state(incs, units),
                "closed_hours": CLOSED_HOURS,             # the queue's "Closed 24h" header
                "unit_log": self.store.unit_log(),
                "run_cards": cards,
                "run_cards_default": any(c["is_default"] for c in cards),
                "transmit": {"enabled": self.transmitter.enabled, "transmitter": self.transmitter.name,
                             "channels": list(self.s.channels),
                             "note": "Transmit off: logged, played here only"},
                "audio": {"tts": self.s.tts_engine in ("kokoro", "polly") or (self.s.tts_engine != "none" and bool(
                              shutil.which("say") and shutil.which("afconvert"))),
                          "engine": self.s.tts_engine, "voice": self.s.voice, "speed": self.s.speed,
                          "fallback_voice": self.s.fallback_voice, "label": self._voice().label(),
                          "tones": [list(t) for t in self.s.tones]},
                "geocoder": self.geocoder is not None,
                "operators": self.settings.operator_names(),
                "users_rev": self._users_rev(),
                "feed": self.feed.state(),
                "overview": mapview.overview(incs, self.s.tactical),
                "preplan": self.preplan.state(),          # #456: the write generation, the kinds kept to some roles
                "premise_levels": self.premise.visible(),  # the note categories kept to some roles: a page drops and reads again
                "site_gen": f"{self.own_buildings.gen}.{self.premise.gen}",    # #1478: a call reads its building again
                "places_rev": self.settings.places_rev(),  # the place names' version: the Common places layer asks again
                # the settings' own version: the Settings page reloads when it moves, not with every call (settings.js)
                "settings_rev": self.settings.settings_rev(),
                "preplan_docs": self.preplan_docs.state(),  # #459: the site documents' write generation
                "hydrants": self.hydrants.state(),        # #799: the overlay's write generation (the maps fetch the layer again)
                # Settings > Platform > Alerts > Intel > ATC talkers (#252): the switches, for the rows' chips and the map
                "atc": {"identify": self.atc_talkers.identify, "map": self.atc_talkers.on_map,
                        "channels": sorted(self.atc_talkers.channels)},
                # Settings > Radios > Emergencies: whose emergencies (not ours) stand out on the Radio page
                "radio_emergencies": {"prominent": list(self.em_prominent)},
                # the Radio page's folders (#607): only their rev ("" the default); the rail asks its sources again when
                # it moves (the folders themselves come with them, GET /api/cad/comms/sources)
                "radio_folders": radiofolders.rev(self.radio_folders),
                # ... and its views (sizeup/cad/radioviews.py): their rev ("" the default), the views with the sources
                "radio_views": radioviews.rev(self.radio_views),
                # one name per source (sizeup/radionames.py): only its rev ("" none); every page asks the names again
                "radio_names": radionames.rev(),
                # Settings > Radios > Radio IDs' edits (Registry.labels_rev): every row's talker label is read through
                # the table as it is now; the rows themselves come again with comms_rev (_radio_labels_changed)
                "radio_labels": self.radios.labels_rev,
                # the admins' service per source: only their rev ("" none); both pages ask again when it moves
                "radio_services": services_rev(self.radio_services),
                # the FM / airband channels' Main switches (Our calls): their rev; the rail and the player ask again
                "radio_main": self.fm_main_rev(),
                # the county talkgroups an incident may be moved to ("+ channel", sizeup/cad/opchannel.py)
                "op_channels": [{"tg": tg, "name": radionames.name({"talkgroup": tg, "channel": n})}
                                for tg, n in sorted(self.opchan.names().items())],
            })
            lap("lists")
        st = self._state[1]
        now = self.clock()
        pos = self._positions(now)
        lap("positions")
        # a sign-in's fix is on its map marker only: on the units too, every fix would send every page the unit list again
        shown = {k: v for k, v in pos.items() if v.get("source") != mapview.RIG_LOGIN}
        units = [dict(u, position=shown[u["name"]]) if u["name"] in shown else u for u in st["units"]] if shown else st["units"]
        # comms_rev: what GET /api/cad/comms calls its rev; the Radio view and the board ask again only when it moves (#137)
        return dict(st, units=units, map=self.map_slice(units, st["incidents"], pos, now), time=now, rev=rev,
                    comms_rev=self.comms.rev_for(),
                    **({"live_audio": self._live_audio()} if self.live_audio is not None else {}),
                    talking=self._talking(), paging=self.paging(), cloud=self.cloud(), prealert=self.prealert_state(now),
                    airport_alerts=self.airport_alerts_state(now), intel=self.intel_state(now),
                    status_hints=self.status_hints(), oos_notices=self.oos_notices(), alarms=self.alarms_state(now), radio_ids=self.radio_ids(now),
                    **self._notice_acks(st["incidents"]),
                    dongle_swaps=self.dongle_swaps(), sources=self.sources_state(now), trains_rev=self._trains_rev(),
                    build=os.environ.get("SIZEUP_BUILD", "").strip(),   # #1042: a tab on another build offers a reload
                    update=self.update_notice.current())               # "update coming" (sizeup/updatenotice.py)

    def _notice_acks(self, incidents: list[dict]) -> dict:
        """{"notice_acks": who has acknowledged each notice (#1349)}, {} on a hub that keeps none: the console then folds
        every notice, with no button. When reading them fails: the last good answer, else None, which is not the same:
        nobody knows who has seen what, so the console folds nothing away (and it never breaks the console)."""
        service = getattr(self, "responders", None)
        if service is None:
            return {}
        try:
            self._acks_good = service.notice_acks(incidents)
            if self._acks_failed:
                self._acks_failed = False
                self.log("CAD: acknowledgements: read again")
        except Exception as e:  # noqa: BLE001
            if not self._acks_failed:                    # once, until it reads again (this runs every second)
                self._acks_failed = True
                self.log(f"CAD: acknowledgements: {errkind(e)}")
        return {"notice_acks": self._acks_good}

    def _trains_rev(self) -> int | None:
        try:
            return self.trains_rev()
        except Exception:  # noqa: BLE001 - never breaks the console
            return None

    def sources_state(self, now: float | None = None) -> dict | None:
        """The incident sources (#297): the tiers, the acting primary, the possible-incoming notices (never breaks the
        console)."""
        try:
            return dict(self.sources.state(now), tests=self.tests.shown(now))
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: incident sources: {type(e).__name__}")
            return None

    def _on_text(self, tid: str) -> None:
        """A transcript arrived or changed: the per-incident radio log (#311), status suggestions (#37), taken at once
        for a tracked incident in 60 Control mode (#311), the radio pre-alerts (#297) and an airport alert level (#369)."""
        self.intel.consider(tid)                          # radio pre-alerts (sizeup/intel): queued, never waits
        try:
            self.radiolog.consider(tid)
            self.opchan.heard(tid)
        except Exception as e:  # noqa: BLE001 - the log never stops the transcript
            self.log(f"CAD: radio log: {type(e).__name__}")
        self.outside.heard(tid)                           # a mutual-aid unit's radio on one of our calls
        try:
            self.auto.before_words()                      # words may take back a status taken on the sound (talking.py)
            self.auto.on_hints(self.hints.consider(tid))
            self.auto.on_radio_text(tid)                  # 60 Control sends mutual aid back: offered (mareturn.py)
        finally:
            try:
                if not self.tests.quiet(tid):             # a test is never a "possible incoming" (testnotice.py)
                    self.sources.consider_radio(tid)
            except Exception as e:  # noqa: BLE001 - a notice never stops the transcript
                self.log(f"CAD: possible incoming: {errkind(e)}")
            try:                                          # "alert level N" for the airport (#369)
                t = self.store.one("SELECT id, channel, talkgroup, start, text, talker, dispatcher, system FROM radio_traffic WHERE id = ?", (tid,))
                if t and not sourcekeys.is_context(t) and self.airport_watch.active():   # not on a forwarding station
                    self._airport_radio(t)
            except Exception as e:  # noqa: BLE001 - a pre-alert never stops the transcript
                self.log(f"CAD: airport alert level: {errkind(e)}")

    def _airport_radio(self, t: dict) -> None:
        """A fire-radio transcript for the airport: an alert level (#369), then that alert's aircraft on ADS-B (#1463)."""
        row = self.airport_watch.heard_radio(t)
        self.alert_aircraft.heard(t, row)

    def _on_late_text(self, tid: str) -> None:
        """A transcript on a P25 call written while sizeup was down (#747): the per-incident radio log (#311) only. It is
        minutes old: no pre-alert, status suggestion, dispatch step, possible incoming or airport alert level from it."""
        try:
            self.radiolog.consider(tid)
            self.opchan.heard(tid)
        except Exception as e:  # noqa: BLE001 - the log never stops the transcript
            self.log(f"CAD: radio log: {type(e).__name__}")
        self.outside.heard(tid)                           # a mutual-aid unit's radio on one of our calls

    def _display_incs(self, incs: list[dict]) -> None:
        """A page's transcript in an event's remarks and timeline as shown: vocabulary phrases without AWS's hyphens
        (comms.display: transcribe.Display). At read time, in place on the copies served; nothing stored changes."""
        fn = self.comms.display
        if fn is None:
            return
        for inc in incs:
            if isinstance(inc.get("remarks"), str) and "-" in inc["remarks"]:
                inc["remarks"] = fn(inc["remarks"])
            for e in inc.get("events") or []:
                if isinstance(e, dict) and isinstance(e.get("text"), str) and "-" in e["text"]:
                    e["text"] = fn(e["text"])

    def _decorate_auto(self, incs: list[dict]) -> list[dict]:
        for inc in incs:                                  # the caller's number as shown; an old stored one that fails
            p = inc.get("phone") or ""                    # the checks stays as it is, flagged (phone_error) for the admin
            inc["phone_shown"], inc["phone_error"] = phones.display(p), phones.check(p)
        try:
            self._display_incs(incs)
        except Exception as e:  # noqa: BLE001 - as stored
            self.log(f"CAD: transcript display: {type(e).__name__}")
        try:
            self.auto.decorate(incs)                      # #311: each automatic step, its source and its undo
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: dispatch mode: {type(e).__name__}")
        try:
            self.scope.decorate(incs)                     # #370: full department or specific units
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: dispatch scope: {type(e).__name__}")
        try:
            self.outside.decorate(incs)                   # another department's units on it (mutual aid)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: outside units: {type(e).__name__}")
        return incs

    def source_event(self, d: dict) -> int | None:
        """A "source_event" on the CAD of record (#297), then the dispatch mode's part (#311). The incident id."""
        iid = self.sources.on_event(d)
        try:
            self.scope.on_feed(iid)                       # full department or specific units (#370)
        except Exception as e:  # noqa: BLE001 - the report stands whatever this does
            self.log(f"CAD: dispatch scope: {type(e).__name__}")
        self.auto.on_feed(iid)
        self.outside.sync(iid)                            # another department's units it lists (mutual aid)
        try:
            self.opchan.after_outside(iid)                # ... and what their radios already said on a channel
            self.opchan.scan_feed(iid)                    # the feed names the talkgroup it is worked on (opchannel.py)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: operating channel: {type(e).__name__}")
        return iid

    def dispatch_mode(self, body: dict) -> dict:
        """POST /api/cad/dispatch-mode {mode: 60control | pcfd, operator}: the header's switch (#311)."""
        return self.auto.set_mode(_text(body, "mode", 20, required=True), _text(body, "operator", OPERATOR_MAX))

    def auto_undo(self, iid: int, body: dict) -> dict:
        """POST /api/cad/incident/<id>/auto-undo {step, operator}: an automatic step taken back (#311)."""
        sid = body.get("step")
        if isinstance(sid, bool) or not isinstance(sid, int):
            raise CadError("step: a number")
        return self.auto.undo(iid, sid, _text(body, "operator", OPERATOR_MAX))

    def ma_return(self, iid: int, body: dict) -> dict:
        """POST /api/cad/incident/<id>/ma-return {step, release: true | false, operator}: "Mutual aid returned:
        release?" answered. release is required: without it nothing is dismissed."""
        sid, release = body.get("step"), _bool(body, "release")
        if isinstance(sid, bool) or not isinstance(sid, int):
            raise CadError("step: a number")
        if release is None:
            raise CadError("release: true or false")
        return self.auto.ma_return(iid, sid, release, _text(body, "operator", OPERATOR_MAX))

    def radio_responding(self, iid: int, body: dict) -> dict:
        """POST /api/cad/incident/<id>/radio-responding {step, responding: true | false, operator}: "talked with 60
        Control: responding?" answered (talking.py). responding is required."""
        sid, yes = body.get("step"), _bool(body, "responding")
        if isinstance(sid, bool) or not isinstance(sid, int):
            raise CadError("step: a number")
        if yes is None:
            raise CadError("responding: true or false")
        return self.auto.radio_responding(iid, sid, yes, _text(body, "operator", OPERATOR_MAX))

    def _recheck_from(self, iid: int, units: list[dict]) -> None:
        """Units moved here from other calls: a call of theirs waiting to close goes ahead once its last unit is off (#311)."""
        self.auto.recheck_close([u.get("incident_id") for u in units if u.get("incident_id") and u.get("incident_id") != iid])

    def _by_hand(self, iid: int | None, uids, operator: str) -> None:
        """A person put these units on (or moved them on) the incident: automation leaves them there alone (#311)."""
        if not iid:
            return
        by = {u["id"]: u["name"] for u in self.store.units()}
        self.auto.mark_units(iid, [by.get(i) for i in uids], operator)

    def radio_ids(self, now: float | None = None) -> list[dict]:
        """The FG1 radio IDs to ask about (#163, sizeup/cad/newids.py); a fault never breaks the console."""
        try:
            return self.newids.state(self.clock() if now is None else now)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: new radio IDs: {errkind(e)}")
            return []

    def dongle_swaps(self) -> list[dict]:
        """The new dongles offered for gone ones (sizeup/radio/replace.py), for the console's question; a fault never
        breaks the console."""
        try:
            rows = self.dongle_swaps_source() if self.dongle_swaps_source is not None else []
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: dongle swaps: {errkind(e)}")
            return []
        return [{k: o.get(k) for k in ("missing", "name", "jobs", "group", "pick", "choices")}
                for o in (rows if isinstance(rows, list) else []) if isinstance(o, dict)][:8]

    def name_radio(self, body: dict) -> dict:
        """POST /api/cad/radio-id {system, radio_id, unit? | label? | ignore?, operator}: who a new FG1 radio is."""
        try:
            r = self.newids.answer(body, _text(body, "operator", OPERATOR_MAX))
        except RadioError as e:
            raise CadError(str(e)) from None
        if r["linked"]:
            self.log(f"CAD: radio {r['radio']['system']} {r['radio']['radio_id']} named {r['radio']['unit']}: "
                     f"its transmissions -> {', '.join(r['linked'])}")
        return r

    def status_hints(self) -> list[dict]:
        """The radio's status suggestions to show now (#37); a broken one never breaks the console."""
        try:
            return self.hints.active()
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: status suggestions: {errkind(e)}")
            return []

    def hint(self, hid: int, action: str, body: dict) -> dict:
        """POST /api/cad/hint/<id>/accept | dismiss {operator}: a radio status suggestion taken or turned down."""
        op = _text(body, "operator", OPERATOR_MAX)
        if action != "accept":
            return self.hints.dismiss(hid, op)
        h = self.store.one("SELECT unit_id, incident_id, status FROM status_hints WHERE id = ?", (hid,))
        if h is not None:                                # out of service: only once the person said so (sizeup/cad/oos.py)
            u = self.store.unit(h["unit_id"])
            if self.lists.role(u["status"]) == "oos" and not _bool(body, "confirm"):
                L = self.lists
                onto = h["incident_id"] and u["incident_id"] != h["incident_id"] and L.role(h["status"]) not in ("free", "oos")
                raise CadError(f"{u['name']} is {L.status_phrase(u['status'])}: "
                               + ("put it on the call anyway?" if onto else f"set it {L.status_phrase(h['status'])} anyway?")
                               + " (confirm: true)")
        if h is not None:                                # a person's, before the write (#311 L4): where it was and goes
            was = self.store.unit(h["unit_id"])["incident_id"]
            for i in {was, h["incident_id"]}:
                self._by_hand(i, [h["unit_id"]], op)
        out = self.hints.accept(hid, op, by=PERSON)
        self._by_hand(out.get("incident_id"), [out["id"]], op)
        self.auto.recheck_close([was] if h is not None else [])   # a unit off a call that waits to close (#311 N1)
        self.auto.sweep()
        return out

    def oos_notices(self) -> list[dict]:
        """Automation refused on out-of-service units (sizeup/cad/oos.py); a fault never breaks the console."""
        try:
            return self.oos.active()
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: out-of-service notices: {errkind(e)}")
            return []

    def oos_notice(self, nid: int, action: str, body: dict) -> dict:
        """POST /api/cad/oos-notice/<id>/service | dismiss {operator}: the unit back in service (a person's), or left
        out of service."""
        return self.oos.act(nid, action, _text(body, "operator", OPERATOR_MAX))

    def alarms_state(self, now: float | None = None) -> dict | None:
        """Open alarms, notices and the just acknowledged (sizeup/cad/alarms.py; a fault never breaks the console)."""
        try:
            return self.alarms.state(now)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: alarms: {errkind(e)}")
            return None

    def alarm_ack(self, aid: int, body: dict) -> dict:
        return self.alarms.acknowledge(aid, body)

    def possible_dismiss(self, pid: int, body: dict) -> dict:
        return self.alarms.dismiss_possible(pid, body)

    def alarm_clear(self, aid: int, body: dict) -> dict:
        return self.alarms.all_clear(aid, body)

    def alarms_page(self) -> dict:
        """GET /api/cad/alarms: the state, every unacknowledged one, the settings, the last 200 (newest first)."""
        return {**(self.alarms_state() or {}), "all": self.alarms.unacknowledged(), "settings": self.alarms.settings_page(),
                "history": self.alarms.history()}

    def _users_rev(self) -> str:
        """Settings > Users as a short hash: the page asks whoami again only when it moves (a role changed, #137)."""
        rows = self.store.q("SELECT id, name, role, active, email, callsign, company, rank, quals, primary_unit, rig_unit "
                            "FROM operators ORDER BY id")
        if self.profiles:          # (their company's rig moves with its status, #1438: the profile menu's line)
            units = member_profiles.primary_units(self.store, self.settings.profile_lists()["companies"])
            rows = [*rows, sorted(units.items())]
        return hashlib.sha1(json.dumps(rows, separators=(",", ":"), default=str).encode()).hexdigest()[:12]

    def prealert_state(self, now: float | None = None) -> dict | None:
        """The phone pre-alerts and Tapout's health (a broken feed never breaks the console)."""
        if self.prealert is None:
            return None
        try:
            return self.prealert.state(now)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: pre-alert: {errkind(e)}")
            return None

    def _prealert_match(self, inc: dict) -> None:
        try:
            self.sources.created(inc)               # the possible-incoming notices it answers (#297)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: possible incoming: {errkind(e)}")
        if self.prealert is not None:
            try:
                self.prealert.match(inc)
            except Exception as e:  # noqa: BLE001 - the event stands whatever the pre-alert does
                self.log(f"CAD: pre-alert match: {errkind(e)}")
        try:
            self.airport_alerts.match(inc)          # an aircraft emergency's pre-alert joins an Airport event (#235)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: airport pre-alert match: {errkind(e)}")

    def intel_site_lines(self, place, at: float) -> list[str]:
        """Up to three short lines of the calls at an intel place before `at` (context_bundle.site_lines): the local
        model's site history (sizeup/intel/backing.py). A read on the intel thread."""
        from sizeup.context_bundle import site_lines
        return site_lines(self, place.label, place.lat, place.lon, at, precision=place.precision)

    def intel_incidents(self, now: float) -> list[dict]:
        """Our incidents that a county-wide pack's event may be (sizeup/intel/engine.py near_incident): emergency ones
        (never a notification or a closure), accepted (never a queued page nobody took, nor a dismissed one), placed,
        opened in the last INCIDENT_BEFORE_S and open, or closed within it. A read on the intel thread, only when such
        an event has a place; created_at first, so it walks incidents_created (sizeup/cad/history.py), not the table."""
        from sizeup.intel.engine import INCIDENT_BEFORE_S
        since = now - INCIDENT_BEFORE_S
        return [dict(r) for r in self.store.q(
            "SELECT id, lat, lon, geo_label AS label, created_at, closed_at FROM incidents WHERE created_at >= ? "
            "AND emergency = 1 AND status NOT IN ('queued', 'dismissed') AND accepted_at IS NOT NULL "
            "AND lat IS NOT NULL AND lon IS NOT NULL AND (closed_at IS NULL OR closed_at >= ?) "
            "ORDER BY created_at DESC LIMIT 200", (since, since))]

    def intel_fire_incidents(self, opened_since: float, closed_since: float) -> list[dict]:
        """Our incidents a fire-related PD event may be at (sizeup/intel/engine.py _fire): emergency ones (a person's, a
        page's, an incident source's: the county feed's too, queued ones included; never a dismissed one) made since
        opened_since and open, or closed since closed_since, with their type and where the FD is (fire_state). A read
        on the intel thread, only for such an event; created_at first (incidents_created), then the few incidents'
        assignments and reports."""
        rows = [dict(r) for r in self.store.q(
            "SELECT id, number, type, lat, lon, geo_label AS label, address, address_raw, created_at, closed_at "
            "FROM incidents WHERE created_at >= ? AND emergency = 1 AND status != 'dismissed' "
            "AND (closed_at IS NULL OR closed_at >= ?) ORDER BY created_at DESC LIMIT 200",
            (min(opened_since, closed_since), closed_since))]
        if not rows:
            return rows
        ids = [r["id"] for r in rows]
        marks = ",".join("?" * len(ids))
        ours: dict = {}
        for a in self.store.q(f"SELECT incident_id, onscene_at, cleared_at FROM assignments WHERE incident_id IN ({marks})", ids):
            ours.setdefault(a["incident_id"], []).append(dict(a))
        feeds: dict = {}
        for r in self.store.q(f"SELECT incident_id, data FROM source_reports WHERE incident_id IN ({marks}) "
                              "AND merged_into = '' AND source != ?", (*ids, PAGING)):
            try:
                d = json.loads(r["data"] or "{}")
            except ValueError:
                continue
            if isinstance(d, dict):
                feeds.setdefault(r["incident_id"], []).append(d)
        for r in rows:
            r["fd"], r["fd_at"] = fire_state(r, ours.get(r["id"], []), feeds.get(r["id"], []))
        return rows

    def intel_state(self, now: float | None = None) -> dict | None:
        """Radio pre-alerts for the console's card (sizeup/intel): signed-in viewers only; never breaks the console."""
        try:
            return self.intel_admin.state(now)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: intel: {type(e).__name__}")
            return None

    def airport_alerts_state(self, now: float | None = None) -> dict | None:
        """The airport pre-alerts (#233; a fault never breaks the console)."""
        try:
            return self.airport_alerts.state(now)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: airport pre-alerts: {errkind(e)}")
            return None

    def airport_alert(self, pid: int, action: str, body: dict) -> dict:
        """POST /api/cad/airport-alert/<id>/accept | dismiss {operator, reason?}: accept makes a PENDING event (never
        a dispatch); dismiss says it is nothing."""
        return self.airport_alerts.accept(pid, body) if action == "accept" else self.airport_alerts.dismiss(pid, body)

    def prealert_dismiss(self, pid: int, body: dict) -> dict:
        if self.prealert is None:
            raise CadError("no phone pre-alerts here ([prealert] is off, or this is a station: the hub has them)")
        return self.prealert.dismiss(pid, body)

    def _positions(self, now: float) -> dict[str, dict]:
        """The AVL hook's fresh fixes (a broken feed never breaks the console)."""
        try:
            raw = self.positions() or {}
        except Exception as e:  # noqa: BLE001 - whatever the feed raised
            self.log(f"CAD: unit positions: {errkind(e)}")
            return {}
        out = {}
        for code, p in raw.items() if isinstance(raw, dict) else ():
            f = mapview.fresh_position(p, now)
            if f:
                out[str(code)] = f
        return out

    def _feed_position(self, fix: dict) -> None:
        """Tests and local dev only (#358): one fix in mapview's ingest shape {unit, lat, lon, at, heading?,
        speed?, source}, as another source's (Rigs.put). Not a provider: nothing in the app calls it."""
        self.rigs.put(*mapview.ingest(fix))

    def map_slice(self, units: list[dict], incs: list[dict], pos: dict, now: float) -> dict:
        tags = {c: j["tag"] for j in self.lists.joint_response.values() for c in j["units"]}
        out = mapview.map_slice(units, incs, self.lists.role, self.firehouses, pos, now, joint=lambda c: tags.get(c, ""),
                                clears=self.clears(now), params=self.eta, display=self.map_display, lists=self.lists)
        out["stations"] = self.firehouses_out()
        self._on_street(out["markers"])
        if self.routes is not None:
            try:        # before for_map: an arrived rig's route, the way it came, is still there
                self.parking.apply(out, incs, self.routes.graph(), self.routes.call_of, self.routes.path_of,
                                   self._on_location)
            except Exception as e:  # noqa: BLE001 - at the calls' points then
                self.log(f"CAD: parking: {errkind(e)}")
            try:
                out.update(self.routes.for_map(out["markers"], now, incs))     # routes, trails (#360)
            except Exception as e:  # noqa: BLE001 - routing's trouble never breaks the console
                self.log(f"CAD: routes: {errkind(e)}")
            self.route_notices.look()
        return out

    def firehouses_out(self) -> list[dict]:
        """The firehouses as the maps and the app get them: each with "out", the way its rigs leave (routes.way_out),
        when that is known. Worked out again only when the road graph (loaded after a start) or the list changes."""
        g = self.routes.graph() if self.routes is not None else None
        key = (id(self.firehouses), id(g))
        if self._ways_out is None or self._ways_out[0] != key:
            rows = []
            for f in self.firehouses:
                try:
                    out = routes_mod.way_out(f, g)
                except Exception as e:  # noqa: BLE001 - its row then lies east-west
                    self.log(f"CAD: way out: {errkind(e)}")
                    out = None
                rows.append(f if out is None else dict(f, out=out))
            self._ways_out = (key, rows)
        return self._ways_out[1]

    def _on_street(self, markers: list[dict]) -> None:
        """A live rig's marker gets "spot", where it is drawn (#1661). lat / lon stay the fix: nothing decides from
        the spot."""
        try:
            homes = {f["name"]: f["ll"] for f in self.firehouses}
            live = [m for m in markers if m["place"] == "position"]
            spots = self.livespots.apply([(m["unit"], {k: m[k] for k in ("lat", "lon", "at", "speed", "heading") if k in m},
                                           homes.get(m["station"]), m["icon"]) for m in live], *self._ground())
            for m in live:
                if m["unit"] in spots:
                    m["spot"] = spots[m["unit"]]
        except Exception as e:  # noqa: BLE001 - drawn as reported then
            self.log(f"CAD: live places: {errkind(e)}")

    def _ground(self) -> tuple:
        """(the road graph or None, buildings(lat, lon), lot(lat, lon)) for livespot."""
        fp = self.footprints
        return (self.routes.graph() if self.routes is not None else None, fp.at_point,
                lambda lat, lon: any(fp.at_point(lat, lon, layer) for layer in LOTS))

    def street_people(self, people: list[dict]) -> list[dict]:
        """Follow.people() with "spot" on those drawn on the street (#1661): the same rule, never as a rig."""
        try:
            there = [p for p in people if p.get("lat") is not None]
            spots = self.peoplespots.apply([(p["person"]["id"], {k: p[k] for k in ("lat", "lon", "at")}, None, None)
                                            for p in there], *self._ground())
            return [dict(p, spot=spots[p["person"]["id"]]) if p.get("lat") is not None and p["person"]["id"] in spots
                    else p for p in people]
        except Exception as e:  # noqa: BLE001 - as reported then
            self.log(f"CAD: live places: {errkind(e)}")
            return people

    def look_routes(self) -> None:
        """The routes to the calls worked out with no console asking (notices.sweep: a street notice is up and a rig
        is going somewhere), so that the app is told of one on the way."""
        if self.routes is None or not (self.route_notices.shown or self.store.one(
                "SELECT 1 AS x FROM assignments a JOIN incidents i ON i.id = a.incident_id WHERE a.cleared_at IS NULL "
                "AND i.status IN ('queued', 'pending', 'active') LIMIT 1")):
            return
        now = self.clock()
        incs = self.store.q("SELECT * FROM incidents WHERE status IN ('queued', 'pending', 'active')")
        try:
            self.map_slice(self.store.units(), incs, self._positions(now), now)
        except Exception as e:  # noqa: BLE001 - never the sweep's other work
            self.log(f"CAD: routes: {errkind(e)}")

    def _on_location(self, ids: list[int]) -> list[dict]:
        """Store.on_location with each rig's icon, re-read only when something changed."""
        key = (self.store.state_rev, tuple(ids))
        if self._parked_rows is None or self._parked_rows[0] != key:
            self._parked_rows = (key, [dict(r, icon=mapview.icon_of({"name": r["unit"], "kind": r["kind"]}, self.lists))
                                       for r in self.store.on_location(ids)
                                       if not mapview.is_placeholder(r["unit"], self.lists)])
        return self._parked_rows[1]

    def quarters(self) -> dict[str, bool]:
        """unit id -> in quarters or not, for the units it is known of (mapview.quarters_of): the app's units (#1752)."""
        pos = self._positions(self.clock())
        if not pos:
            return {}
        by_name = {f["name"]: f for f in self.firehouses}
        out = {}
        for u in self.store.units():
            station = by_name.get(u.get("station") or "")
            known = mapview.quarters_of(mapview.look_of(self.lists.role(u["status"])), station and list(station["ll"]),
                                        pos.get(u["name"]))
            if known is not None:
                out[str(u["id"])] = known
        return out

    def map_places(self) -> list[dict]:
        """The maps' unit markers for the app (GET /api/v1/rigs), and nothing written: state() keys addresses and
        decorates calls as it builds, which a phone asking every few seconds must not do. Where state["map"] has a rig,
        with the trips home by road as far as the console's own builds have worked them out (_with_trips)."""
        now = self.clock()
        incs = self.store.q("SELECT id, number, status, lat, lon FROM incidents WHERE status IN ('queued', 'pending', 'active')")
        markers = mapview.map_slice(self.store.units(), incs, self.lists.role, self.firehouses, self._positions(now), now,
                                    clears=self.clears(now), params=self.eta, lists=self.lists)["markers"]
        self._on_street(markers)
        if self.routes is None:
            return markers
        trips = self._with_trips({m["unit"]: {"where": m["place"], "ll": [m["lon"], m["lat"]], "station": m["station"],
                                              "label": ""}
                                  for m in markers if m["place"] in ("returning", "station")}, now)
        return [dict(m, place=t["where"], lon=t["ll"][0], lat=t["ll"][1]) if (t := trips.get(m["unit"])) else m
                for m in markers]

    def clears(self, now: float) -> dict[int, dict]:
        """Each unit's latest cleared call (a returning rig's start), re-read only when something changed."""
        key = (self.store.state_rev, int(now // STATE_CLOCK_S))   # (and the minute: a clear ages out with no write)
        if self._clears is None or self._clears[0] != key:
            self._clears = (key, self.store.recent_clears(now - mapview.RECENT_S))
        # not the trips home a rig's own device has ended (rigs.py): it is at its station, not on an estimate
        return {k: c for k, c in self._clears[1].items() if not self.rigs.arrived(k, c["cleared_at"])}

    def locations(self, units: list[dict] | None = None, now: float | None = None) -> dict[str, dict | None]:
        """unit code -> where it is now, estimated (mapview.locate): AVL, on a call, returning, its station."""
        now = self.clock() if now is None else now
        units = self.store.units() if units is None else units
        incs = self.store.q("SELECT id, number, status, lat, lon FROM incidents WHERE status IN ('queued', 'pending', 'active')")
        # a sign-in's fix gone quiet (stale) places nothing for the recommendation: the estimate is the safer guess
        pos = {k: v for k, v in self._positions(now).items()
               if v.get("source") != mapview.RIG_LOGIN or not mapview.stale_position(v, now)}
        out = mapview.locations(units, incs, self.lists.role, self.firehouses, pos, now,
                                self.clears(now), self.eta, lists=self.lists)
        return self._with_trips(out, now) if self.routes is not None else out

    def _with_trips(self, where: dict, now: float) -> dict:
        """The maps' trips home by road (routes.py, #453) over mapview's straight-line return: the recommendation puts
        a rig where the map draws it (on the road: no turnout), and in quarters once the map has it home."""
        for code, loc in where.items():
            if not loc or loc["where"] not in ("returning", "near", "station"):
                continue
            try:
                t = self.routes.trip_at(code, now)
            except Exception as e:  # noqa: BLE001 - mapview's estimate then
                self.log(f"CAD: trips home: {errkind(e)}")
                return where
            if t is None:
                continue
            if t["home"]:
                where[code] = dict(loc, where="station", ll=loc.get("home") or t["ll"], on_road=False,
                                   label=f"from {loc['station']}" if loc.get("station") else loc["label"])
            else:
                where[code] = dict(loc, where="returning", ll=t["ll"], on_road=True,
                                   label=f"returning from {t['number'] or 'a call'}")
        return where

    def _with_radio(self, incs: list[dict], limit: int = 200) -> list[dict]:
        """Each event's radio traffic (newest first), with whether its audio is still kept."""
        by = self.comms.for_incidents([i["id"] for i in incs], limit)
        chans = self.opchan.of([i["id"] for i in incs])
        units = self.store.units()
        for i in incs:
            i["channels"] = chans.get(i["id"], [])          # its operating channels (opchannel.py)
            i["tag_units"] = self.tag_order(i["id"], units)
            rows = by.get(i["id"], [])
            for r in rows:
                r["has_audio"] = self.has_clip(r["id"])
            i["radio"] = rows
        return incs

    # -- events -----------------------------------------------------------------------------------

    def _fields(self, body: dict, partial: bool) -> dict:
        out: dict = {}
        for k, n in (("type", 24), ("subtype", 24), ("received_via", 40)):
            if not partial or k in body:
                out[k] = _text(body, k, n)
        for k, n in (("address", 200), ("cross_street", 200), ("caller_name", 120), ("caller_address", 200),
                     ("remarks", 4000), ("geo_label", 200)):
            if not partial or k in body:
                out[k] = _text(body, k, n)
        if not partial or "phone" in body:             # the caller's call-back number: E.164, never a short code
            try:
                out["phone"] = phones.normalize(_text(body, "phone", 60))
            except phones.PhoneError as e:
                raise CadError(str(e)) from None
        if "unit" in body:
            try:
                out["unit"] = addrunit.normalize(_text(body, "unit", 60))
            except addrunit.UnitError as e:
                raise CadError(str(e)) from None
        for k, n in (("place", 120), ("place_address", 200)):
            if k in body:
                out[k] = _text(body, k, n)
        if "emergency" in body:
            e = _bool(body, "emergency")
            if e is not None:
                out["emergency"] = e
        if not partial or "until_at" in body:
            out["until_at"] = _num(body, "until_at", 1e9, 1e10)
        if not partial or "priority" in body:
            out["priority"] = _priority(body)
        if not partial or "lat" in body or "lon" in body:
            lat, lon = _num(body, "lat", 40.0, 42.0), _num(body, "lon", -75.0, -72.0)
            if (lat is None) != (lon is None):
                raise CadError("lat and lon: both or neither")
            out["lat"], out["lon"] = lat, lon
            if lat is None:
                out["geo_label"] = ""
        self._airport_fields(body, partial, out)
        if "map_layers" in body:
            out["map_layers"] = _map_layers(body["map_layers"])
        return out

    @staticmethod
    def _airport_fields(body: dict, partial: bool, out: dict) -> None:
        """An Airport event's facts (#105): the tower's aircraft type, nature, minutes out, runway (16 / 34 / 11 / 29),
        souls on board, Level 1-5 (from the souls unless said), fuel, dangerous goods. Any event may carry them
        (the console shows them for type Airport); none given: left as they are (an edit) or empty (new)."""
        for k, n in (("acft_type", 40), ("acft_nature", 120), ("acft_fuel", 40), ("acft_cargo", 120)):
            if not partial or k in body:
                out[k] = _text(body, k, n)
        if not partial or "acft_runway" in body:
            rw = _text(body, "acft_runway", 8).upper().removeprefix("RWY").strip()
            if rw and rw not in airport.RUNWAYS:
                raise CadError("acft_runway: 16, 34, 11 or 29")
            out["acft_runway"] = rw
        for k, hi in (("acft_eta", 600), ("acft_souls", 999), ("acft_level", 5)):
            if not partial or k in body:
                out[k] = _count(body, k, hi)
        if out.get("acft_souls") is not None and ("acft_level" not in body or out.get("acft_level") is None):
            out["acft_level"] = airport.level(out["acft_souls"])      # the Level follows the souls unless said

    def _auto_geo(self, f: dict) -> None:
        """Location typed but no suggestion picked: place it if the gazetteer is sure; else no pin. A location that is
        a highway's mile marker or exit (dispatch.highway; nothing but an "@" before its route, whatever follows it)
        is placed at the place search's point for it first, as the location box offers it (highway_point): the
        gazetteer has no markers. One that only names a highway after something else ("600 Sample Ave by I-999 exit
        40"): the gazetteer first, the highway's point when it isn't sure."""
        if f.get("lat") is not None or not f.get("address") or self.geocoder is None:
            return
        hw = highway(f["address"])
        lead = hw is not None and not f["address"][:hw.start].strip(" @")
        h = self.highway_point(f["address"], hw) if lead else None
        if h:
            f["lat"], f["lon"], f["geo_label"] = h["lat"], h["lon"], h["label"]
            return
        q = f["address"] + (f" cross of {f['cross_street']}" if f.get("cross_street") else "")
        m = next(iter(self._ranked(q)), None)
        if m and m["confidence"] >= 0.6:
            f["lat"], f["lon"], f["geo_label"] = m["lat"], m["lon"], m["label"]
            return
        # "I287 EB MM 10.0", "Hutch SB exit 30": a highway marker the place search knows exactly (#67)
        h = next((h for h in self._place_hits(f["address"][:120], limit=2)
                  if h["kind"] in ("milemarker", "exit") and h["quality"] >= 0.95), None)
        if h is None and hw is not None and not lead:
            h = self.highway_point(f["address"], hw)
        if h:
            f["lat"], f["lon"], f["geo_label"] = h["lat"], h["lon"], h["label"]

    def highway_point(self, text: str, hw=None) -> dict | None:
        """The place search's mile marker or exit for a highway location (dispatch.highway), read from its normalised
        form ("I-999 NB MM 21.3"), as the location box offers it: the place search reads a highway only when nothing
        else is in the text, so a feed's "@" in front, a town after it, or a marker and an exit both found nothing as
        written. The marker first, then the exit the text also names, then the text itself; only a hit the place
        search is sure of (quality 0.95) on that route, whatever town it is in. None: not a highway, or no such marker
        or exit known. hw: the text's dispatch.highway, when read already."""
        hw = hw or highway(text or "")
        if hw is None:
            return None
        tries = [hw.shown()]
        ex = highway_exit(text or "", hw)
        if ex:                                       # a marker and an exit both: the exit when the marker isn't known
            tries.append(MilePlace(hw.route, hw.dir, None, ex).shown())
        tries.append(text or "")
        for q in dict.fromkeys(t[:120] for t in tries if t):
            for h in self._place_hits(q, limit=2):
                if h["kind"] in ("milemarker", "exit") and h["quality"] >= 0.95 and h.get("route") == hw.route:
                    return h
        return None

    def _qualifier(self, body: dict, f: dict, old: dict | None = None) -> None:
        """Where at the location (location_qualifier, Settings > Lists > Location qualifiers): a code of the list, or as
        picked or typed (its short form, name or spoken form); the one the event has stays even retired. None given and
        the address typed with one in front ("IFO 12 Sample St", "across from 40 Example Ave"): taken off the address,
        which alone is geocoded. Never the point: the address places the event, the qualifier only says where at it."""
        keep = (old or {}).get("location_qualifier") or ""
        if "location_qualifier" in body:
            try:
                f["location_qualifier"] = self.lists.qualifier_code(_text(body, "location_qualifier", 60), keep)
            except ValueError as e:
                raise CadError(str(e)) from None
        if f.get("address") and not f.get("location_qualifier"):
            code, rest = self.lists.split_qualifier(f["address"])
            if code:
                f["location_qualifier"], f["address"] = code, rest
        if "address" in f and not f["address"]:
            f["location_qualifier"] = ""               # no location: nothing to be in front of

    @staticmethod
    def _unit(body: dict, f: dict, old: dict | None = None) -> None:
        """The apartment / suite (incidents.unit, sizeup/addrunit.py): as given (f["unit"], validated by _fields), else an
        obvious one typed at the end of the address ("12 Sample St Apt 3B", "12 Sample St #5") taken off it: the street
        address alone is geocoded. Never without an address; the address cleared takes it with it."""
        if "unit" not in body and f.get("address"):
            street, unit = addrunit.split_trailing(f["address"])
            if unit:
                f["address"], f["unit"] = street, unit
        if old and "unit" not in f and f.get("address") and f["address"] != old.get("address") and old.get("unit"):
            f["unit"] = ""                              # another address: the old building's apartment goes
        if f.get("unit") and not (f["address"] if "address" in f else (old or {}).get("address")):
            raise CadError("unit: needs an address")
        if "address" in f and not f["address"]:
            f["unit"] = ""

    @staticmethod
    def _place(f: dict, old: dict | None = None) -> None:
        """A named place's location (#204): the address is shown "<street address> @ <place>" ("40 Example Rd @
        Sample Market"; "@ Sample Market" when the data has no street address), and the place and its street
        address are kept on their own (place, place_address). place given: the address made from it (place_address,
        else what the address says before the "@", else the address typed). An edit of the address alone keeps the place
        while the address still ends with "@ <place>" (the street address typed in front of it), or is as it was (a
        feed's "12 Example Ave (Sample Complex), Town"); else the place goes."""
        if "place" not in f and ("address" not in f or not (old or {}).get("place")):
            if old is None:                                 # a new event without one
                f["place"] = f["place_address"] = ""
            return
        if "place" not in f and f["address"] == old["address"]:
            return                                          # the address as it was: its place stays
        place = f["place"] if "place" in f else old["place"]
        addr = f.get("address", old["address"] if old else "") or ""
        tail = f"@ {place}"
        before = addr[:-len(tail)].strip() if place and addr.lower().endswith(tail.lower()) else None
        if not place or ("place" not in f and before is None):     # none, or the address no longer names it
            f["place"] = f["place_address"] = ""
            return
        street = (before if before is not None else (f.get("place_address") or addr)).strip()[:200]
        f["place"], f["place_address"] = place, street
        f["address"] = (f"{street} {tail}" if street else tail)[:200]

    def create(self, body: dict) -> dict:
        """Accept event (Event info): numbered at once; a call -> Pending events, a notice -> its own list."""
        f = self._fields(body, partial=False)
        if f.get("until_at") is not None and f["until_at"] < self.clock() - UNTIL_GRACE_S:
            raise CadError("Until is in the past: check the day (or leave it empty)")   # it would expire at once
        self._qualifier(body, f)
        self._unit(body, f)
        self._place(f)
        airport.default_location(f)            # an Airport event with no location: the terminal (#87)
        self._auto_geo(f)
        kind = _text(body, "kind", 24).upper()     # a Notification's sub-type, chosen with it (notif.py)
        if kind and not (self.lists.is_notification(f["type"])
                         and kind in {k["code"] for k in self.lists.notification_kinds if not k.get("retired")}):
            raise CadError(f"kind: {kind} is not a notification sub-type of this event")
        iid = self.store.create_incident(**f, source="manual", status="pending", operator=_text(body, "operator", OPERATOR_MAX))
        if kind:
            self.notif.set_kind(iid, {"kind": kind, "operator": _text(body, "operator", OPERATOR_MAX)})
        self.notif.scan(iid)                       # a notification typed in by hand: its remarks (notif.py)
        inc = self.store.incident(iid)
        self._prealert_match(inc)
        return inc

    def update(self, iid: int, body: dict) -> dict:
        """POST /api/cad/incident/<id>: an edit of its facts, never its status (Store.update_incident). quiet: true:
        the record put right, labelled "quiet edit" (a closed event: only so, "after close", and it stays closed)."""
        quiet = bool(_bool(body, "quiet"))
        if "phone" in body and isinstance(body["phone"], str):     # the console sends it back with every edit: what is
            if phones.same(body["phone"], self.store.incident(iid).get("phone")):    # stored (even an old one that fails
                body = {k: v for k, v in body.items() if k != "phone"}           # the checks) is no change
        f = self._fields(body, partial=True)
        if f.get("until_at") is not None:          # a past Until would close it within seconds: a wrong day, or Close
            old = self.store.incident(iid)           # (the console sends the Until with every edit: an unchanged one stays)
            if old["until_at"] is not None and f["until_at"] // 60 == old["until_at"] // 60:
                del f["until_at"]                    # the same minute back (the form has no seconds): no change at all
            elif f["until_at"] < self.clock() - UNTIL_GRACE_S:
                raise CadError("Until is in the past: check the day (or Close it)")
        if "location_qualifier" in body or f.get("address"):
            old = self.store.incident(iid)
            self._qualifier(body, f, old)
            self._unit(body, f, old)
            if "address" in f and "lat" not in f and f["address"] == old["address"] and "place" not in f:
                del f["address"]                       # "IFO" typed in front of the same address: the point stays
        elif "unit" in f or "address" in f:            # a unit alone, or the address cleared (its unit goes)
            self._unit(body, f, self.store.incident(iid))
        if "place" in f or "address" in f:
            self._place(f, self.store.incident(iid))
        if "address" in f and "lat" not in f:      # moved without a picked point: re-place or unpin
            f["lat"] = f["lon"] = None
            f["geo_label"] = ""
            self._auto_geo(f)
        if not f.get("address") and f.get("lat") is None and ("type" in f or "address" in f or "lat" in f):
            old = self.store.incident(iid)              # typed Airport, or an Airport event's location cleared: the terminal (#87)
            if f.get("type", old["type"]) == airport.TYPE and ("address" in f or not old["address"]) and ("lat" in f or old["lat"] is None):
                g = dict(f, type=airport.TYPE)
                if airport.default_location(g):
                    f.update(address=g["address"], lat=g["lat"], lon=g["lon"], geo_label=g["geo_label"])
        op = _text(body, "operator", OPERATOR_MAX)
        before = self.store.incident(iid)
        after = self.store.update_incident(iid, f, op, quiet=quiet)
        # a person set these (#297): a CAD feed only notes its own type / location / pin from now on
        hand = [g for g, ks in (("type", ("type", "subtype")), ("location", ("address", "cross_street", "place")),
                                ("pin", ("lat", "lon"))) if any(k in f and before[k] != after[k] for k in ks)]
        if "pin" in hand and ("lat" not in body or _bool(body, "geo_suggested")):
            hand.remove("pin")                       # re-placed from a typed address, or the location box's one sure
                                                     # reading saved (cad.js suggest): not a pin a person put down
        self.sources.mark_manual(iid, hand, op)
        if any(before[k] != after[k] for k in ("type", "subtype", "remarks")):
            self.notif.scan(iid)                   # made a notification, or its remarks changed (notif.py)
        return after

    def feed_use(self, iid: int, body: dict) -> dict:
        """POST /api/cad/incident/<id>/feed-use {field: type | location, operator}: the CAD feed's value over the
        one a person set (#297)."""
        return self.sources.feed_use(iid, _text(body, "field", 20, required=True), _text(body, "operator", OPERATOR_MAX))

    def merge(self, iid: int, body: dict) -> dict:
        """POST /api/cad/incident/<id>/merge {into, operator} | {undo: true, operator}: a page's own queued card merged
        into the CAD feed's incident it is (the card's "Merge into #N", sizeup/cad/pagematch.py), or that merge undone
        (the card back in the queue). Sources.merge_page / unmerge_page."""
        op = _text(body, "operator", OPERATOR_MAX)
        if body.get("undo") is True:
            return self.sources.unmerge_page(iid, op)
        into = body.get("into")
        if not isinstance(into, int) or isinstance(into, bool) or into <= 0:
            raise CadError("into: an event id")
        return self.sources.merge_page(iid, into, op, nested=body.get("nested") is True)

    def accept(self, iid: int, body: dict) -> dict:
        """A queued 60 Control page accepted (the type can be picked in the same call)."""
        op = _text(body, "operator", OPERATOR_MAX)
        f = {k: _text(body, k, 24) for k in ("type", "subtype") if k in body}
        if f:
            before = self.store.incident(iid)
            after = self.store.update_incident(iid, f, op)
            # a person changed it (#297: a feed only notes its own from then on). The console sends the type it shows
            # with every accept: the same type and subtype back is not an edit, and the feed keeps its authority
            if any(before[k] != after[k] for k in ("type", "subtype")):
                self.sources.mark_manual(iid, ["type"], op)
        out = self.store.accept(iid, op, also=self.auto.note_early)   # (before the feed: tracked when it comes)
        self.auto.accepted(iid)                              # #311: listed units dispatched, nothing replayed
        self.outside.sync(iid)                                # another department's units its feeds list
        try:
            self.opchan.after_outside(iid)
        except Exception as e:  # noqa: BLE001 - the accept stands whatever this does
            self.log(f"CAD: operating channel: {type(e).__name__}")
        return out

    def dismiss(self, iid: int, body: dict) -> dict:
        self.notif.close_check(iid, body)          # hydrants held OOS by it (an auto-applied rule): confirmed first
        out = self.store.dismiss(iid, _text(body, "operator", OPERATOR_MAX), _text(body, "reason", 200))
        self.sources.settle_nested()
        return out

    def close(self, iid: int, body: dict) -> dict:
        self.notif.close_check(iid, body)          # hydrants still OOS on a notification: the person confirms
        out = self.store.close(iid, _text(body, "disposition", 40), _text(body, "operator", OPERATOR_MAX))
        self.sources.settle_nested()                  # a call closed by a person: what was nested is full, for good
        return out

    def settle_unstaffed(self, now: float | None = None) -> list[int]:
        """Active events with no unit left on them back to pending (Store.settle_unstaffed; Sources' ticker calls this
        every TICK_S), unless 60 Control automation still has one (AutoDispatch.holds_active): under automation's lock,
        so its clear-then-assign never interleaves with the look. Each one a line in the hub log."""
        if not self.store.one("SELECT 1 AS x FROM incidents i WHERE i.status = 'active' AND NOT EXISTS (SELECT 1 FROM "
                              "assignments a WHERE a.incident_id = i.id AND a.cleared_at IS NULL) LIMIT 1"):
            return []                                    # (most looks: nothing, and no lock taken)
        with self.auto._lock:
            done = self.store.settle_unstaffed(now, hold=self.auto.holds_active)
        for iid in done:
            self.log(f"CAD: {self.store.incident(iid)['number'] or iid}: no units on it: pending")
        return done

    def to_quarters(self) -> list[str]:
        """Rigs of ours back from a call set At quarters (Store.to_quarters; Sources' ticker), each logged."""
        done = self.store.to_quarters(self.rigs._trips_ended(), self.rigs.away(self.store.units()))
        if done:
            self.log(f"CAD: back in quarters: {', '.join(done)}")
        return done

    def _home_window(self, station: str, ll: list) -> float | None:
        """How long after a release a rig with no position and nothing heard is still on its way home from ll: the maps'
        estimate (eta.return_window_s) with the status's own margin. None: no such station."""
        home = next((f["ll"] for f in self.firehouses if f["name"] == station), None)
        if home is None:
            return None
        margin = max(self.eta.return_margin_min, offcall.MARGIN_MIN)
        return eta.return_window_s(ll, home, replaced(self.eta, return_margin_min=margin))

    def expire_until(self, now: float | None = None) -> list[dict]:
        """Notices whose Until has passed closed (Store.expire_until; Sources' ticker calls this at its
        start and every TICK_S), each one a line in the hub log."""
        done = self.store.expire_until(now)
        self.notices.sweep()                          # "back online" closed; an unaccepted one that is over (notices.py)
        self.tests.sweep(now)                         # a test page's notice past its 30 minutes
        for d in done:
            until = datetime.fromtimestamp(d["until_at"], TZ).strftime("%m/%d %H:%M")
            self.log(f"CAD: {d['number'] or d['id']}: until {until} passed: "
                     + ("closed (Expired)" if d["closed"] else f"kept open ({d['held']})" if d.get("held")
                        else f"kept open, {', '.join(d['units'])} on it"))
        return done

    def reopen(self, iid: int, body: dict) -> dict:
        """A closed or dismissed event back on the boards (#89): see Store.reopen. A feed's in service no longer closes
        it by itself (#311)."""
        op = _text(body, "operator", OPERATOR_MAX)
        out = self.store.reopen(iid, op)
        self.notices.reopened(iid)
        self.sources.reopened(iid)                 # a page reopened by a person: its own full card
        self.sources.settle_nested()
        self.auto.mark(iid, ["close"], op)
        return out

    def note(self, iid: int, body: dict) -> dict:
        """A timeline comment. units: the unit tags picked with the autocomplete ("E63 stated that ..."):
        who said it, so the event can show that unit's notes with its radio traffic. places: the places
        picked after an "@" (#67), [{label, lat, lon, kind?, sub?, source?}], each kept only while its
        "@label" is in the text; shown as a chip that points at the spot. A place never moves the event."""
        text = _text(body, "text", 2000, required=True)
        places = self._note_places(body.get("places"), text)
        units = body.get("units") or []
        if not isinstance(units, list) or len(units) > 10 or not all(isinstance(u, str) for u in units):
            raise CadError("units: a list of up to 10 unit codes")
        codes = {u["name"].upper(): u["name"] for u in self.store.units() if u["board"] or u["incident_id"]}
        bad = [u for u in units if u.strip().upper() not in codes]
        if bad:
            raise CadError(f"units: {bad[0]!r} is not on the boards")
        tags = list(dict.fromkeys(codes[u.strip().upper()] for u in units))
        self.store.note(iid, text, _text(body, "operator", OPERATOR_MAX), units=tags, places=places)
        self.notif.scan(iid)                       # a notification's rules read the notes too (notif.py)
        return {"ok": True, "units": tags, "places": places}

    @staticmethod
    def _note_places(raw, text: str) -> list[dict]:
        if raw in (None, ""):
            return []
        if not isinstance(raw, list) or len(raw) > 10:
            raise CadError("places: a list of up to 10 places")
        out, seen, low = [], set(), text.lower()
        for p in raw:
            if not isinstance(p, dict):
                raise CadError("places: each one {label, lat, lon}")
            label = _text(p, "label", 200, required=True)
            lat, lon = _num(p, "lat", 40.0, 42.0), _num(p, "lon", -75.0, -72.0)
            if lat is None or lon is None:
                raise CadError(f"places: {label!r} needs lat and lon")
            kind = _text(p, "kind", 20)
            if kind and kind not in PLACE_KINDS:
                raise CadError(f"places: kind one of {', '.join(PLACE_KINDS)}")
            if f"@{label.lower()}" not in low or label.lower() in seen:
                continue                                 # its "@label" was edited away: not a mention any more
            seen.add(label.lower())
            out.append({"label": label, "lat": round(lat, 6), "lon": round(lon, 6), "kind": kind or "place",
                        "sub": _text(p, "sub", 80), "source": _text(p, "source", 40)})
            if kind == "hydrant":                        # #840: its key, so its chip opens its card (never its point)
                key = _text(p, "key", 20)
                if not HYDRANT_KEY.fullmatch(key):
                    raise CadError(f"places: {label!r}: a hydrant's key")
                out[-1]["key"] = key
        return out

    def tag_order(self, iid: int | None, units: list[dict] | None = None) -> list[str]:
        """The unit autocomplete's order: units on this event (as assigned) first, then PCFD's and
        Rye Brook's fire units (board order), then everyone else (police, EMS, agencies)."""
        units = units if units is not None else self.store.units()
        first = [r["name"] for r in self.store.q("SELECT u.name FROM assignments a JOIN units u ON u.id = a.unit_id "
                                                 "WHERE a.incident_id = ? ORDER BY a.cleared_at IS NOT NULL, a.id",
                                                 (iid,))] if iid else []
        fire = [u["name"] for u in units if u["board"] and u["kind"] in FIRE_KINDS and not u["mutual_aid"]]
        rest = [u["name"] for u in units if u["board"]]
        return list(dict.fromkeys(first + fire + rest))

    def suggest_units(self, iid: int | None, prefix: str, limit: int = 8) -> list[str]:
        """Codes starting with what was typed (any case), in tag_order: 'e6' -> E63 (on the event), E59, E60..."""
        p = (prefix or "").strip().lower()
        if not p:
            return []
        return [c for c in self.tag_order(iid) if c.lower().startswith(p)][:limit]

    def recommend(self, iid: int, body: dict) -> dict:
        inc = self.store.incident(iid)
        if self.store.notice(iid):
            on = [u["name"] for u in self.store.units() if iid in u["incident_ids"]]
            return {"card": None, "card_label": "", "units": [], "unfilled": [], "already": on,
                    "note": "Notice: no run card, no dispatch. Attach units if needed."}
        typ = _text(body, "type", 24) or inc["type"]
        sub = _text(body, "subtype", 24) if "type" in body else inc["subtype"]
        r = runcards.recommend(self.store, typ, sub, iid, where=self.locations(), params=self.eta,
                               road=self.routes.to_one if self.routes is not None else None,
                               read_as=self._co_read_as(inc, typ, sub))
        return dict(r, units=[{k: u[k] for k in ("id", "name", "kind", "spare", "status", "slot", "eta_s", "eta", "reason")} | {"how": u.get("how", "")}
                              for u in r["units"]])

    def _co_read_as(self, inc: dict, typ: str, sub: str) -> tuple[str, str] | None:
        """The card a CO page's own type is read by (runcards.co_stand_in). None for a type a feed gave or a person
        set: theirs is read as it is."""
        if (typ, sub) != (inc["type"], inc["subtype"]) or typ != runcards.CO_TYPE or "type" in self.sources.manual(inc["id"]):
            return None
        if any(self.sources.feed_type(json.loads(r["data"] or "{}"), r["label"])[0] for r in self.store.q(
                "SELECT label, data FROM source_reports WHERE incident_id = ? AND source != ?", (inc["id"], PAGING))):
            return None
        words = self.sources.page_said(inc["id"])
        return runcards.co_stand_in(self.store, typ, sub, words) if words else None

    def full(self, iid: int) -> dict:
        inc = self._decorate_auto(self._with_radio([self.store.full(iid)], limit=1000))[0]
        self.footprints.decorate([inc])                   # a closed call's building too
        self.notices.decorate([inc])
        return inc

    def history(self) -> dict:
        return {"incidents": self.store.history()}

    # -- street view's monthly limit (static/streetview.js; Google bills each panorama opened past its free 5,000) ----------
    def _streetview_key(self) -> str:
        """The counter's name: the month, in Pacific time (Google's billing month)."""
        try:
            from zoneinfo import ZoneInfo
            d = datetime.fromtimestamp(self.clock(), ZoneInfo("America/Los_Angeles"))
        except Exception:                      # no tz database: UTC, a few hours off at a month's edge
            d = datetime.utcfromtimestamp(self.clock())
        return f"streetview_opens:{d:%Y-%m}"

    def streetview_open(self, body: dict | None = None) -> dict:
        """POST /api/cad/streetview/open: the page asks before it makes a panorama. Counts one and says ok, or says no
        once the month's limit is reached. Fails closed: a store that can't write (a fenced hub, a full disk) is a no."""
        if not self.s.streetview_key:
            return {"ok": False, "why": "off", "used": 0, "limit": int(self.s.streetview_limit or 0)}
        limit = int(self.s.streetview_limit or 0)
        try:
            ok, used = self.store.counter_take(self._streetview_key(), limit)
        except Exception as e:                 # never the key; the class says enough
            self.log(f"street view: count failed ({type(e).__name__}): no panorama")
            return {"ok": False, "why": "unavailable", "used": 0, "limit": limit}
        return {"ok": ok, "used": used, "limit": limit, **({} if ok else {"why": "limit"})}

    def admin(self) -> dict:
        return export.admin(self.store)

    def export(self, name: str) -> bytes | None:
        if name == "prealerts.csv":
            return self.prealert.csv() if self.prealert is not None else None
        if name == "airport-alerts.csv":
            return self.airport_alerts.csv()
        if name == "status-hints.csv":
            return self.hints.csv()
        return export.export(self.store, name)

    # -- dispatch -------------------------------------------------------------------------------

    def _units_for(self, body: dict, dispatching: bool = True) -> list[dict]:
        ids = body.get("unit_ids")
        if not isinstance(ids, list) or not ids or len(ids) > MAX_UNITS:
            raise CadError(f"unit_ids: a list of 1 to {MAX_UNITS} unit ids")
        if not all(isinstance(i, int) and not isinstance(i, bool) for i in ids) or len(set(ids)) != len(ids):
            raise CadError("unit_ids: distinct unit ids (numbers)")
        by_id = {u["id"]: u for u in self.store.units()}
        missing = [i for i in ids if i not in by_id]
        if missing:
            raise CadError(f"unit_ids: no unit {missing[0]}")
        agency = [by_id[i]["name"] for i in ids if by_id[i]["response"] == "agency"]
        if dispatching and agency:
            raise CadError(f"Agency units: attach, don't dispatch ({', '.join(agency)})")
        ph = [by_id[i]["name"] for i in ids if by_id[i]["placeholder"]]
        if ph:                                           # the county's, never sent or attached by hand
            raise CadError(f"A department placeholder is assigned by the county only: {', '.join(ph)}")
        cant = [by_id[i]["name"] for i in ids if self.lists.role(by_id[i]["status"]) == "oos"
                and not (by_id[i]["response"] == "agency" and not dispatching)]
        if cant:
            raise CadError("Not available: " + ", ".join(by_id[i]["name"] + " " + by_id[i]["status"] for i in ids if by_id[i]["name"] in cant))
        return [by_id[i] for i in ids]

    def _channel(self, body: dict) -> str:
        ch = _text(body, "channel", 40) or (self.s.channels[0] if self.s.channels else "")
        if self.s.channels and ch not in self.s.channels:
            raise CadError(f"channel: one of {', '.join(self.s.channels)}")
        return ch

    def _voice(self) -> VoiceCfg:
        return VoiceCfg(self.s.tts_engine, self.s.voice, self.s.speed, self.s.tts_port, self.s.fallback_voice,
                        self.s.rate_wpm, region=self.s.polly_region)

    def tts_voices(self) -> dict:
        """GET /api/cad/tts/voices: the voices to pick from (Kokoro's, or Polly's with their engines,
        polly_engine: the one the voice last spoke with) and what's set now."""
        out = {"engine": self.s.tts_engine, "voice": self.s.voice, "speed": self.s.speed,
               "fallback_voice": self.s.fallback_voice}
        if self.s.tts_engine == "polly":
            return dict(out, voices=polly.voices(), polly_engine=polly.engine_in_use(self.s.voice, self.s.polly_region))
        return dict(out, voices=tts_voices(self.s.tts_port))

    def voice_preview(self) -> dict:
        """Settings > Dispatch > Voice > Preview: a short sample said by the voice set now, through the
        same render (and fallbacks) as a dispatch."""
        text = VOICE_SAMPLE
        path, note = self._render(text, tones=[])
        self._prune_audio()
        return {"text": text, "audio_url": self._audio_url(path), "audio_note": note}

    def _render(self, text: str, location: str = "", tones=None) -> tuple[Path | None, str]:
        """(the WAV, which voice said it: "Voice: Kokoro af_heart") or (None, why there's no audio).
        `location` is no longer needed: every number in the text is said the dispatch way."""
        if self.audio_dir is None:
            import tempfile
            self.audio_dir = Path(tempfile.mkdtemp(prefix="sizeup-cad-audio-"))
        if self.remote_voice is not None:
            return self._render_hub(text, tones)
        try:
            with self._render_lock:
                return dispatcher.render_dispatch(text, self.s.tones if tones is None else tones, self.audio_dir, self._voice(), self.s.repeat,
                                                  {c: u.get("spoken", "") for c, u in self.lists.units.items()},
                                                  log=self.log)
        except AudioUnavailable as e:
            return None, str(e)
        except OSError as e:
            return None, f"could not write the dispatch audio: {e}"

    def _render_hub(self, text: str, tones=None) -> tuple[Path | None, str]:
        """The hub's dispatch audio. Engine polly: Amazon Polly, here (no station needed); if Polly
        fails (no permission, network), the station's voice (_render_remote, its Kokoro with a man's
        voice); neither: text only, saying why ("Voice unavailable — Polly: AccessDeniedException:
        ...; station offline ...: text only"). Any other engine: the station, as before. The WAV
        is cached here and in audio_blobs by content either way.

        Seam: transmission stays station-local. When dispatches are transmitted (M2), the hub sends
        this same WAV to the station to key up and play; the voice is never made there for it."""
        v = self._voice()
        if v.engine != "polly":
            return self._render_remote(text, tones, v)
        groups = dispatcher.tone_groups(self.s.tones if tones is None else tones)
        spoken = {c: u.get("spoken", "") for c, u in self.lists.units.items()}
        key = dispatcher.dispatch_key(text, groups, v, self.s.repeat, spoken)
        path, label = self._cached(key)
        if path is not None:
            return path, label or v.label()
        try:
            with self._render_lock:
                path, label = dispatcher.render_dispatch(text, groups, self.audio_dir, v, self.s.repeat, spoken,
                                                         log=self.log, local_fallback=False)
        except AudioUnavailable as e:
            why = str(e)
            self.log(f"CAD: dispatch voice: {errkind(e)}; asking the station")
            station = VoiceCfg("kokoro", polly.STATION_VOICE, v.speed, v.port, v.fallback_voice, v.rate_wpm)
            path, note = self._render_remote(text, tones, station)
            if path is None:
                return None, f"Voice unavailable — {_short(why)}; {_inner(note)}: text only"
            return path, f"{note} (station: {_short(why, 80)})"
        except OSError as e:
            return None, f"could not write the dispatch audio: {e}"
        if self.audio_blobs is not None and self.may_write():      # (the voice worker's too: the writer's only)
            self.audio_blobs.put(key, path.read_bytes(), "dispatch", label)
        return path, label

    def _cached(self, key: str) -> tuple[Path | None, str]:
        """(the WAV, its note) already rendered on the hub: on disk, or in audio_blobs after a redeploy."""
        path = self.audio_dir / f"{key}.wav"
        blobs = self.audio_blobs
        if not path.is_file() and blobs is not None and (hit := blobs.get(key)) is not None:
            self.audio_dir.mkdir(parents=True, exist_ok=True)
            path.write_bytes(hit)
        if path.is_file():
            return path, blobs.note(key) if blobs is not None else ""
        return None, ""

    def _render_remote(self, text: str, tones=None, v: VoiceCfg | None = None) -> tuple[Path | None, str]:
        """The hub's dispatch audio from the station (same render_dispatch, its Kokoro): cached here
        and in audio_blobs by content, like a local render. No station, or no answer in time:
        (None, why) and the dispatch is text only (never a hang)."""
        v = v or self._voice()
        groups = dispatcher.tone_groups(self.s.tones if tones is None else tones)
        spoken = {c: u.get("spoken", "") for c, u in self.lists.units.items()}
        said = dispatcher.speech(text, spoken=spoken)
        key = dispatcher.audio_key(said + "\x00station", groups, v.engine, v.voice,
                                   v.speed if v.engine == "kokoro" else v.rate_wpm, self.s.repeat)
        path, label = self._cached(key)
        if path is not None:
            return path, label or v.label()
        try:
            wav, label = self.remote_voice({
                "text": text, "tones": [[list(t) for t in g] for g in groups], "repeat": self.s.repeat,
                "spoken": spoken, "voice": {"engine": v.engine, "voice": v.voice, "speed": v.speed,
                                            "fallback_voice": v.fallback_voice, "rate_wpm": v.rate_wpm}})
        except AudioUnavailable as e:
            return None, str(e)
        path = self.audio_dir / f"{key}.wav"
        try:
            self.audio_dir.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(wav)
            tmp.replace(path)
        except OSError as e:
            return None, f"could not write the dispatch audio: {e}"
        if self.audio_blobs is not None and self.may_write():
            self.audio_blobs.put(key, wav, "dispatch", label)
        return path, label

    def _phrase(self, typ: str, sub: str) -> str:
        """The run card's phrase for TYPE/SUBTYPE; else the data file's, a TYPE card's phrase standing
        for the type's (the subtype is always said: '{type} with multiple injuries')."""
        card = runcards.resolve(self.store, typ, sub) or {}
        if card.get("spoken") and card["type"] == lists_mod.key(typ, sub):
            return card["spoken"]
        return self.lists.phrase(typ, sub, base=card.get("spoken") or "")

    def _departments(self, units: list[dict]) -> tuple[list[str], bool]:
        """The joint-response towns among these units (in the data file's order) and whether one of
        PCFD's own (apparatus kinds, not mutual aid) is among them."""
        L = self.lists
        towns = {L.joint_town(u["name"]) for u in units} - {""}
        own = any(not L.joint_town(u["name"]) and not u.get("mutual_aid")
                  and (u["kind"] in L.full_response_kinds or not L.full_response_kinds) for u in units)
        return [t for t in L.joint_response if t in towns], own

    def _plan(self, inc: dict, units: list[dict], kind: str, full: bool) -> tuple[str, dict]:
        """Lead-in and alert tones for this transmission. Lead-in: by the units sent and those already on
        the event ('Port Chester and Rye Brook Fire', or 'Rye Brook Fire' if only theirs). Tones: the
        departments of the units sent (an upgrade or full response: also everyone on the event)."""
        L = self.lists
        units = [u for u in units if not L.placeholder(u["name"])]          # a placeholder is never said, nor toned
        sending = {u["id"] for u in units}
        on = [u for u in self.store.units() if u["incident_id"] == inc["id"] and u["id"] not in sending
              and not L.placeholder(u["name"])]
        joint, own = self._departments(units + on)
        lead = dispatcher.lead_in(self.s.department, joint, own, full, L.wording, L.lead_in_joint_only)
        t_joint, t_own = self._departments(units + on if kind == "upgrade" or full else units)
        home = dispatcher.HOME_MUNI
        groups = ([(home, list(self.s.tones))] if t_own or full or not t_joint else []) + \
                 [(t, L.dispatch_tones.get(t)) for t in t_joint]
        return lead, dispatcher.tone_plan(groups, home, list(self.s.tones))

    def _text_for(self, inc: dict, units: list[dict], kind: str, full: bool = False, info: str = "",
                  new_phrase: str = "", remarks: str = "") -> tuple[str, dict]:
        """The dispatch wording (data/cad_lists.json dispatch_wording) and its tone plan. An add-on says who
        is already on the event, by status (already_statuses), leaving out the units being sent."""
        L = self.lists
        lead, tones = self._plan(inc, units, kind, full)
        units = [u for u in units if not L.placeholder(u["name"])]          # a department placeholder is never said
        already = []
        if kind == "add_on":
            sending = {u["id"] for u in units}
            order = [r["unit_id"] for r in self.store.q("SELECT unit_id FROM assignments WHERE incident_id = ? AND "
                                                        "cleared_at IS NULL ORDER BY id", (inc["id"],))]
            on = sorted((u for u in self.store.units() if u["incident_id"] == inc["id"] and u["id"] not in sending
                         and u["response"] != "agency" and not u["placeholder"]),   # EMS / PD, placeholders: never said
                        key=lambda u: order.index(u["id"]) if u["id"] in order else len(order))   # in the order sent
            for st in L.already_statuses:
                names = [u["spoken"] or u["name"] for u in on if u["status"] == st]
                if names:
                    already.append((L.status_phrase(st), names))
        return dispatcher.compose(kind, department=lead, incident=inc,
                                  units=[u["spoken"] or u["name"] for u in units], phrase=self._phrase(inc["type"], inc["subtype"]),
                                  at=self.clock(), full=full, already=already, info=info, new_phrase=new_phrase,
                                  wording=L.wording, remarks=remarks,
                                  qualifier=(L.qualifier(inc.get("location_qualifier") or "") or {}).get("spoken", "")), tones

    def _dispatchable(self, inc: dict) -> None:
        if inc["status"] == "queued":
            raise CadError("Accept first")
        if inc["status"] not in ("pending", "active"):
            raise CadError(f"event is {inc['status']}")
        if self.store.notice(inc["id"]):
            raise CadError("Notice: attach units, no dispatch")

    def _audio_url(self, path: Path | None) -> str | None:
        return f"/api/cad/audio/{path.stem}.wav" if path else None

    @staticmethod
    def _remarks(body: dict) -> str:
        return dispatcher.clean_remarks(_text(body, "remarks", dispatcher.REMARKS_MAX))

    @staticmethod
    def _tones_text(plan: dict) -> str:
        """'Port Chester + Rye Brook (not set → PC). Rye Brook tones not set — played Port Chester's.'"""
        return ". ".join([plan["label"]] + plan["warnings"])

    def _shown(self, text: str, kind: str, path: Path | None, note: str, remarks: str, plan: dict) -> dict:
        """What a preview (and a dispatch) answers: the text and audio, the remarks and tones used."""
        return {"text": text, "kind": kind, "audio_url": self._audio_url(path), "audio_note": note, "remarks": remarks,
                "tones": plan["label"], "tone_warnings": plan["warnings"]}

    def _send(self, iid: int, text: str, units: list[dict], operator: str, channel: str, kind: str, moved=(),
              remarks: str = "", plan: dict | None = None) -> dict:
        """Log the dispatch and answer at once (#426): the row is "pending" and its voice a job on the voice queue
        (_voice_job: render, key up, attach, in the order sent). Nothing here waits for audio."""
        plan = plan or dispatcher.tone_plan([], dispatcher.HOME_MUNI, list(self.s.tones))
        tx = self.transmitter.expect()                 # transmit off: known now; a radio: after its audio (_voice_job)
        did = self.store.log_dispatch(iid, operator=operator, text=text, unit_ids=[u["id"] for u in units],
                                      audio_path="", audio_note="", transmitted=False,
                                      channel=channel, tx_note=tx.detail if tx else "", kind=kind, remarks=remarks,
                                      tones=self._tones_text(plan), audio_state="pending",
                                      audio_tones=json.dumps(plan["groups"]), tx_pending=tx is None)
        if not self.voice.put((did, text, plan["groups"], channel, time.monotonic() + self.voice_stale_s)):
            why = VOICE_STOPPING if self.voice.stopped else VOICE_BUSY
            self.store.fail_pending_voice(why, [did])
            self.log(f"CAD: dispatch #{did}: {why}")
        row = self.store.dispatch_row(did)             # pending; or done already (the same words just previewed: cached)
        self.push_now()
        return dict(self._shown(text, kind, None, row["audio_note"], remarks, plan), dispatch_id=did,
                    audio=row["audio_state"], audio_url=f"/api/cad/dispatch/{did}.wav" if row["audio_path"] else None,
                    transmitted=bool(row["transmitted"]), detail=row["tx_note"], channel=channel, moved=list(moved))

    def _render_in_time(self, text: str, tones) -> tuple[Path | None, str]:
        """_render within voice_budget_s: a render that takes longer is given up (text only) so the voices behind
        it don't wait on it; it ends by itself, its WAV cached for a replay of the same words."""
        box: list = []

        def run() -> None:
            try:
                box.append(self._render(text, tones=tones))
            except Exception as e:  # noqa: BLE001 - whatever the voice did, the row says so
                box.append((None, f"Voice failed — {type(e).__name__}: {_short(str(e))}: text only"))
        t = threading.Thread(target=run, name="dispatch-voice-render", daemon=True)
        t.start()
        t.join(self.voice_budget_s)
        return box[0] if box else (None, VOICE_SLOW)

    def _voice_job(self, job: tuple) -> None:
        """The voice worker's: a logged dispatch's audio, then its key-up (the transmitter needs the audio; in the
        order sent), then the row: ready with the WAV, or failed with why (the same notes as before #426:
        "Voice unavailable — ...: text only"). Too long after its dispatch (voice_stale_s, the voices before it
        were slow): not rendered, "Voice too late". Before the key-up and the write: still the writer (the
        fence) and the row still pending. A failure here never undoes the dispatch."""
        did, text, tones, channel, deadline = job
        if time.monotonic() > deadline:
            path, note = None, VOICE_LATE
        else:
            path, note = self._render_in_time(text, tones)
        if not self.may_write():                       # the lease isn't ours any more: the next leader's start has the row
            self.log(f"CAD: dispatch #{did}: voice not attached (this hub is no longer the writer)")
            return
        if not self.store.voice_pending(did):          # failed meanwhile (too late at a stop): nothing keyed, nothing written
            return
        try:
            tx = self.transmitter.transmit(path, channel, text)
        except Exception as e:  # noqa: BLE001
            tx = TxResult(False, f"transmit failed: {type(e).__name__}")
        if self.store.dispatch_voice(did, audio_path=str(path) if path else "", audio_note=note,
                                     transmitted=tx.transmitted, tx_note=tx.detail):
            self.push_now()

    def resume_voice(self) -> int:
        """At a start, once the voice is wired: the dispatches the last process left waiting for their voice (a
        deploy in the seconds after a dispatch) are rendered here, each within what is left of its voice_stale_s;
        the older ones were failed when the store opened. How many were queued."""
        now, n = self.clock(), 0
        for r in self.store.pending_voices():
            left = self.voice_stale_s - (now - r["at"])
            if left <= 0 or not self.voice.put((r["id"], r["text"], r["tones"], r["channel"], time.monotonic() + left)):
                self.store.fail_pending_voice(VOICE_RESTARTED, [r["id"]])
            else:
                n += 1
        if n:
            self.log(f"CAD: {n} dispatch voice(s) left by a restart: rendering now")
        return n

    def push_now(self) -> None:
        """The screens pushed now, not on their next round (on_dispatch: only sets a flag, never builds here)."""
        if self.on_dispatch is not None:
            try:
                self.on_dispatch()
            except Exception as e:  # noqa: BLE001 - the page gets it on the next second's push
                self.log(f"CAD: push: {type(e).__name__}")

    def stop_voice(self, wait_s: float = 6.0) -> None:
        """A drain (the hub's handover) or a stop: the voices still rendering get wait_s. What is left stays
        pending for the next start (resume_voice renders it there if it is still young enough; else it is failed
        there), so a dispatch in the last seconds before a deploy keeps its audio."""
        left = self.voice.stop(wait_s)
        if left:
            self.log(f"CAD: {len(left)} dispatch voice(s) not rendered before the stop: left for the next start")

    def shutdown(self, wait_s: float = 5.0) -> None:
        """Done with this CAD (a test's teardown, --init-state, a tool): the workers that write to the store stopped and
        joined (each step up to wait_s), then the store's connection closed, so no thread is left using it as it closes.
        Again: nothing. (Not close(): that one closes an incident.)"""
        if self._shut:
            return
        self._shut = True
        steps = (("service re-tags", lambda: self._join_retags(wait_s)),     # (they write: before the rest, #740)
                 ("incident sources", lambda: self.sources.stop(wait_s)),
                 ("radio log", lambda: self.radiolog.stop(wait_s, closing=True)),
                 ("address history", self.addrs.stop),
                 ("dispatch voice", lambda: (self.voice.stop(0.0), self.voice.join(wait_s))))   # a render ends by itself
        try:
            for name, stop in steps:         # one that fails never skips the rest, nor the close
                try:
                    stop()
                except Exception as e:  # noqa: BLE001
                    self.log(f"CAD: shutdown: {name}: {errkind(e)}")
        finally:
            self.store.shutdown()

    def _join_retags(self, wait_s: float) -> None:
        """The service re-tags under way (retag_services): each stops before its next batch once _shut says so (its
        source's mark kept, for the next start) and is joined, up to wait_s in all: none is left writing as the store
        closes (#740)."""
        end = time.monotonic() + max(wait_s, 0.0)
        for t in list(self._retags):
            t.join(max(end - time.monotonic(), 0.0))
        self._retags = [t for t in self._retags if t.is_alive()]

    def preview(self, iid: int, body: dict) -> dict:
        """The dispatch as it would go out now. Nothing is assigned or logged. An event that already had a
        dispatch gets the add-on wording. The text only, at once (#426); {"audio": true}: rendered too, to hear
        first (seconds: the page asks for it after it has shown the text)."""
        inc = self.store.incident(iid)
        if inc["status"] not in ("queued", "pending", "active"):
            raise CadError(f"event is {inc['status']}")
        if self.store.notice(inc["id"]):
            raise CadError("Notice: attach units, no dispatch")
        units = self._units_for(body)
        remarks = self._remarks(body)
        kind = "add_on" if self.store.has_dispatch(iid) else "new"
        text, plan = self._text_for(inc, units, kind, full=bool(_bool(body, "full")), remarks=remarks)
        if not _bool(body, "audio"):
            return self._shown(text, kind, None, "", remarks, plan)
        path, note = self._render(text, dispatcher.where(inc), plan["groups"])
        self._prune_audio()
        return self._shown(text, kind, path, note, remarks, plan)

    def dispatch(self, iid: int, body: dict) -> dict:
        """Dispatch the ticked units (full: 'full department response' instead of their names).
        An event that already had a dispatch: 'Engine 61, added to the assignment...'."""
        self.auto.hand_dispatch()                      # 60 Control dispatching: the county's, never from here
        inc = self.store.incident(iid)
        self._dispatchable(inc)
        operator = _text(body, "operator", OPERATOR_MAX, required=True)
        units = self._units_for(body)
        remarks = self._remarks(body)
        channel = self._channel(body)
        kind = "add_on" if self.store.has_dispatch(iid) else "new"
        text, plan = self._text_for(inc, units, kind, full=bool(_bool(body, "full")), remarks=remarks)
        self._by_hand(iid, [u["id"] for u in units], operator)
        moved = self.store.assign(iid, [u["id"] for u in units], operator,
                                  verb="added to the assignment" if kind == "add_on" else "", by=PERSON)
        self._recheck_from(iid, units)
        out = self._send(iid, text, units, operator, channel, "add-on" if kind == "add_on" else "dispatch", moved,
                         remarks, plan)
        self._answers_follow()                         # (#1689: after the alert)
        return out

    def upgrade(self, iid: int, body: dict) -> dict:
        """Re-dispatch with new information: optional new type/subtype, a line of new information,
        optional extra units, full department response. {"preview": true}: its text, nothing sent or logged.
        'Port Chester Fire, upgrade on your last alarm, 169 North Main Street. Smoke in the
        structure. Now a structure fire, full department response. Time out 15:20.'"""
        self.auto.hand_dispatch()                      # 60 Control dispatching: the county's, never from here
        inc = self.store.incident(iid)
        L = self.lists
        if inc["status"] not in ("pending", "active"):
            raise CadError("Accept first" if inc["status"] == "queued" else f"event is {inc['status']}")
        if not self.store.has_dispatch(iid):
            raise CadError("Dispatch first")
        typ, sub = (_text(body, "type", 24), _text(body, "subtype", 24)) if body.get("type") else (inc["type"], inc["subtype"])
        changed = (typ, sub) != (inc["type"], inc["subtype"])
        if changed:                                    # an old event's pair the map no longer allows: kept as it is
            try:
                L.check_type(typ, sub)
            except ValueError as e:
                raise CadError(str(e)) from None
        if self.store.notice(iid) and not (changed and L.is_emergency(typ, sub)):
            raise CadError("Notice: mark it emergency first")
        if changed and L.is_notice(typ, sub):
            raise CadError("That type is a notice: no dispatch")
        info = _text(body, "info", 300)
        remarks = self._remarks(body)
        full = bool(_bool(body, "full"))
        units = self._units_for(body) if body.get("unit_ids") else []
        if not (changed or info or full or units or remarks):
            raise CadError("Nothing to upgrade: add a type, info, remarks or units")
        text, plan = self._text_for(inc, units, "upgrade", full=full, info=info,
                                    new_phrase=self._phrase(typ, sub) if changed else "", remarks=remarks)
        if body.get("preview"):                        # the text only; {"audio": true}: rendered too (#426)
            path, note = self._render(text, dispatcher.where(inc), plan["groups"]) if _bool(body, "audio") else (None, "")
            return self._shown(text, "upgrade", path, note, remarks, plan)
        operator = _text(body, "operator", OPERATOR_MAX, required=True)
        channel = self._channel(body)
        what = []
        if changed:
            what.append(f"{L.type_label(inc['type'], inc['subtype'])} → {L.type_label(typ, sub)}")
            self.store.update_incident(iid, {"type": typ, "subtype": sub}, operator)
        if info:
            what.append(info)
        if full:
            what.append(L.wording["full_response"])
        self.store.note(iid, "Upgrade: " + "; ".join(what or ["more units"]), operator, kind="upgrade")
        self._by_hand(iid, [u["id"] for u in units], operator)
        moved = self.store.assign(iid, [u["id"] for u in units], operator, verb="dispatched (upgrade)", by=PERSON) if units else []
        self._recheck_from(iid, units)
        out = self._send(iid, text, units, operator, channel, "upgrade", moved, remarks, plan)
        self._answers_follow()
        return out

    def attach(self, iid: int, body: dict) -> dict:
        """Units on an event with no dispatch (a notice: a hydrant, a closure).
        status (RS, OL...: Assigned > Add unit): a unit heard on the air responding, or showing up,
        that nobody toned out (user, 2026-10-08: "we need to 'add someone responding' even if they
        were not on the original dispatch"). Any open event, emergency too; nothing is said on the air.
        Another agency's unit goes on as its set's first status (Dispatched), or status when that is one of its start
        statuses (Lists.start_statuses: Dispatched; a third party's Dispatch other too). A third-party unit (keyholder, utility,
        police: PCFD, 2026-11-17) never goes on Responding or On location: whatever status the rest of the units are
        added as, it is Dispatched ("we requested them, but we don't necessarily know if they're enroute").
        -> {ok, moved, status?, as: {unit: the status it went on as}}."""
        inc = self.store.incident(iid)
        if inc["status"] not in ("pending", "active"):
            raise CadError("Accept first" if inc["status"] == "queued" else f"event is {inc['status']}")
        units = self._units_for(body, dispatching=False)
        status = _text(body, "status", 40) if body.get("status") is not None else ""
        if body.get("status") is not None and status not in self.lists.status_ids:   # '' or unknown
            self._add_check(iid, [], status)                     # "status: RS (Responding) or OL (On location)"
        with self.auto._lock:                            # never between automation's look and its write (#1385)
            out = self._attach(iid, body, status, [self.store.unit(u["id"]) for u in units])
        self._answers_follow()
        return out

    def _answers_follow(self) -> None:
        """After a person's action that may have moved a rig: the answers naming it go now (follow.py, #1689)."""
        follow = getattr(self, "follow", None)
        if follow is None:
            return
        try:
            follow.moved_now()
        except Exception as e:  # noqa: BLE001 - what the person did stands; the next look follows
            self.log(f"CAD: moved answers: {type(e).__name__}")

    def _attach(self, iid: int, body: dict, status: str, units: list[dict]) -> dict:
        here = [u["name"] for u in units if iid in u["incident_ids"]]
        raced = [u for u in units if status and iid in u["incident_ids"] and u["response"] != "agency"
                 and not u["placeholder"] and self.auto.just_put(iid, u["id"])]   # automation had it a moment before
        if status and len(raced) != len(here):
            raise CadError(f"Already on this event: {', '.join(n for n in here if n not in {u['name'] for u in raced})}")
        if raced:
            self._add_check(iid, raced, status)                  # Responding / On location only
        units = [u for u in units if u["name"] not in here]    # a plain attach: one already on it stays as it is
        start = {u["id"]: self._agency_start(u, status) for u in units if u["response"] == "agency"}
        if status and any(u["id"] not in start for u in units):
            self._add_check(iid, [u for u in units if u["id"] not in start], status)   # ours: Responding / On location only
        op = _text(body, "operator", OPERATOR_MAX, required=bool(status))
        self._by_hand(iid, [u["id"] for u in [*units, *raced]], op)
        ours = [u["id"] for u in units if u["id"] not in start]
        moved, out = [], {}
        for u in raced:
            self.auto.add_heard(iid, u["id"], status, op)
            out[u["name"]] = status
        if ours:
            moved += self.store.assign(iid, ours, op, attach=not status, status=status, by=PERSON)
            out.update({u["name"]: status for u in units if u["id"] in ours and status})
        by_status: dict[str, list[int]] = {}
        for i, st in start.items():                          # "PCPD added: dispatched", "CONED-E added: dispatch other (DO)"
            by_status.setdefault(st, []).append(i)
        for st, ids in by_status.items():
            moved += self.store.assign(iid, ids, op, status=st, by=PERSON)
            out.update({u["name"]: st for u in units if u["id"] in ids})
        self._recheck_from(iid, units)
        self.auto.sweep()
        return {"ok": True, "moved": moved, "as": out, **({"status": status} if status else {})}

    def _agency_start(self, u: dict, status: str) -> str:
        """What another agency's unit goes on a call as: status when it is one of its start statuses (DP; a
        third party's DO), else, for a third party, its set's first (Dispatched: never Responding); for EMS and the
        other agencies the Responding / On location asked for (#220), else its set's first."""
        L = self.lists
        start = L.start_statuses(u["name"], u["board"])
        if status in start or (status in self.store.return_statuses() and not u["third_party"]
                               and status in L.unit_statuses_for(u["name"], u["board"])):
            return status
        if status and not u["third_party"]:
            raise CadError(f"Another agency's unit, not {L.name('unit_statuses', status)}: {u['name']}")
        return start[0]

    def _add_check(self, iid: int, units: list[dict], status: str) -> None:
        """Our units added with a status (Assigned > Add unit): Responding / On location only, never a placeholder."""
        L = self.lists
        ok = self.store.return_statuses()
        if status not in ok:
            raise CadError("status: " + " or ".join(f"{c} ({L.name('unit_statuses', c)})" for c in ok))
        ph = [u["name"] for u in units if u["placeholder"]]
        if ph:
            raise CadError(f"A department placeholder is never {L.name('unit_statuses', status)}: {', '.join(ph)}")

    def _prune_audio(self) -> None:
        """Previews nobody dispatched are dropped after a day; dispatch audio is kept with the log."""
        if self.audio_dir is None or not self.audio_dir.is_dir():
            return
        keep = {Path(r["audio_path"]).name for r in self.store.q("SELECT audio_path FROM dispatches WHERE audio_path != ''")}
        cutoff = time.time() - PREVIEW_KEEP_S
        if self.audio_blobs is not None:
            # the hub's copy of a preview: kept as long as the radio audio by default (#414: 30 days), the disk's a day
            keep_s = max(PREVIEW_KEEP_S, float(getattr(self, "preview_blob_keep_s", 0) or 0))
            self.audio_blobs.prune_dispatch({Path(k).stem for k in keep}, time.time() - keep_s)
        for f in self.audio_dir.glob("*.wav"):
            try:
                if f.name not in keep and f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass

    def dispatch_audio(self, did: int) -> bytes | None:
        row = self.store.dispatch_row(did)
        p = Path(row["audio_path"]) if row and row["audio_path"] else None
        if p and not p.is_file() and self.audio_blobs is not None:
            return self.audio_blobs.get(p.stem)          # the hub after a redeploy: kept in SQLite
        return p.read_bytes() if p and p.is_file() else None

    def preview_audio(self, name: str) -> bytes | None:
        if not AUDIO_NAME.fullmatch(name) or self.audio_dir is None:
            return None
        p = self.audio_dir / f"{name}.wav"
        if not p.is_file() and self.audio_blobs is not None:
            return self.audio_blobs.get(name)
        return p.read_bytes() if p.is_file() else None

    # -- units and run cards ----------------------------------------------------------------------

    def return_unit(self, iid: int, body: dict) -> dict:
        """POST incident/<id>/return {unit_id, status, operator}: a cleared unit goes back to it."""
        try:
            uid = int(body["unit_id"])
        except (KeyError, TypeError, ValueError):
            raise CadError("unit_id: required") from None
        op = _text(body, "operator", OPERATOR_MAX)
        self._by_hand(iid, [uid], op)
        out = self.store.return_to_incident(iid, uid, _text(body, "status", 40, required=True), op, by=PERSON)
        self.auto.sweep()
        return out

    def unit_status(self, uid: int, body: dict) -> dict:
        status = _text(body, "status", 40, required=True)
        op = _text(body, "operator", OPERATOR_MAX)
        u = self.store.unit(uid)
        if u["placeholder"]:
            return self._placeholder_status(u, status, body, op)
        was = u["incident_id"]
        self._by_hand(was, [uid], op)                    # a person's, before the write (#311 L4)
        if "incident_id" in body and body["incident_id"] is not None:   # the board's "which call?" answer
            try:
                iid = int(body["incident_id"])
            except (TypeError, ValueError):
                raise CadError("incident_id: a number (0 = no call)") from None
            self._by_hand(iid, [uid], op)
            out = self.store.set_unit_status_on(uid, status, iid, op, _text(body, "note", 200), by=PERSON)
        else:
            out = self.store.set_unit_status(uid, status, op, _text(body, "note", 200), by=PERSON)
        for i in {was, out.get("incident_id")}:          # a person's: automation leaves the unit alone there (#311)
            self._by_hand(i, [uid], op)
        if was and out.get("incident_id") != was:
            self.auto.recheck_close([was])               # the last unit off a call that waits to close (#311 N1)
        self.auto.sweep()                                # a rig's pair on a full department call (fulldept.py)
        self._answers_follow()
        return out

    def _placeholder_status(self, u: dict, status: str, body: dict, op: str) -> dict:
        """A department placeholder's status from a person: in quarters only (the county assigns it; never Dispatched by
        hand). From a call's unit row ("call"): off that call only; from the board: off every call it is on. Checked
        first; then each call it leaves is a person's for it (automation leaves it off) and may close now (#311 N1)."""
        q = self.store.placeholder_free(u["name"], u["board"])
        if status != q:
            raise CadError(f"{u['name']} is a department placeholder, assigned by the county: "
                           f"{self.lists.name('unit_statuses', q)} only")
        call = body.get("call")
        try:
            call = int(call) if call is not None else None
        except (TypeError, ValueError):
            raise CadError("call: a number") from None
        if call and call not in u["incident_ids"]:
            raise CadError(f"{u['name']} is not on this call")
        ids = [call] if call else list(u["incident_ids"])
        for i in ids:                                    # a person's, before the write (#311 L4)
            self._by_hand(i, [u["id"]], op)
        out = self.store.set_unit_status(u["id"], status, op, call=call, by=PERSON)
        self.auto.recheck_close(out.get("cleared_from") or ids)
        return out

    def unit_station(self, uid: int, body: dict) -> dict:
        """A unit's home firehouse (a name from data/firehouses.json; '' = not set). Stored as a Settings
        units override (sizeup/cad/settings.py, so Settings > Units shows and edits it too) over the data
        file's units[code].station, and audited in settings_audit (section "units", key CODE/station)."""
        u = self.store.unit(uid)
        self.settings.post("units", {"action": "station", "code": u["name"], "station": body.get("station"),
                                     "operator": body.get("operator")})
        return self.store.unit(uid)

    def run_cards(self) -> list[dict]:
        return runcards.cards(self.store)

    def save_run_card(self, body: dict) -> dict:
        k, rename = _text(body, "type", 50, required=True), _text(body, "rename_from", 50)
        old = runcards.card(self.store, rename or k)
        c = runcards.save(self.store, k, body.get("slots"), _text(body, "spoken", 120), rename,
                          remarks=_text(body, "remarks", runcards.MAX_REMARKS))
        self.settings.audit_card(_text(body, "operator", OPERATOR_MAX), old, c)
        return c

    def delete_run_card(self, body: dict) -> dict:
        k = _text(body, "type", 50, required=True)
        old = runcards.card(self.store, k)
        runcards.delete(self.store, k)
        self.settings.audit_card(_text(body, "operator", OPERATOR_MAX), old, None)
        return {"ok": True}

    # -- radios and communications ---------------------------------------------------------------

    def radio_registry(self) -> dict:
        """GET /api/cad/radios: the registry, and how many FG1 transmissions had an ID in the last 24 h (#163).
        Another system's radios (MRRS: its IDs, names, ranges and the "likely agency" hints) only for a signed-in
        person (sourcekeys.may_see_context), like that system's traffic; "context": False says they were left out."""
        out = self.radios.public()
        if not self.comms._sees_context():      # (the same gate as that system's rows: Comms._sees_context)
            other = set(radios_mod.OTHER_P25)
            out["radios"] = [r for r in out["radios"] if r["system"] not in other]
            out["ranges"] = []
            out["log"] = radios_mod.redact_audit(out["log"], False)
            return dict(out, id_stats=self.comms.id_stats(self.clock() - 24 * 3600), hints={}, context=False)
        return dict(out, id_stats=self.comms.id_stats(self.clock() - 24 * 3600), hints=self.radio_hints(), context=True)

    def radio_hints(self) -> dict:
        """Another system's "likely agency" hints ({system: {radio ID: hint}}), worked out at most once per
        radios_mod.HINT_CACHE_S (a scan of that system's rows of HINT_DAYS: never on every look at the list). The scan
        runs on its own read connection when the store has a file (never under the store's lock), else under it."""
        now = self.clock()
        with self._hints_lock:
            got = self._hints
            if got is not None and now - got[0] < radios_mod.HINT_CACHE_S:
                return got[1]
        hints = {}
        for system in radios_mod.OTHER_P25:      # another system's radios: the agency each is heard with most (a hint)
            try:
                hints[system] = radios_mod.agency_hints(
                    self.comms.radio_tg_counts(system, now - radios_mod.HINT_DAYS * 86400))
            except Exception as e:  # noqa: BLE001 - a hint, never in the way of the list
                self.log(f"CAD: radio hints for {system}: {errkind(e)}")
                hints[system] = {}
        with self._hints_lock:
            self._hints = (now, hints)
        return hints

    def _radio_labels_changed(self, keys) -> None:
        """Settings > Radios > Radio IDs changed a label shown (Registry.on_change: an entry, keys {(system, id)}; a
        range or the seed, None). The rows already logged show it at read time (Comms.talkers); here the pages are told.
        The state is built again by its key (labels_rev: moved before this is called). The Radio pages reload their
        rows: one change-log reset per system, another P25 system's for the readers who may see it (never another
        reader's rev), the county's and the fireground's for everyone; comms_rev moves. Under the store's lock, as
        every writer of the change log (flush_changes swaps what is pending)."""
        systems = set(OTHER_P25) if keys is None else {s for s, _rid in keys}
        with self.store.lock:
            for system in sorted(systems & set(OTHER_P25)):
                self.comms.rev += 1
                self.comms.note_change("reset", system)
            if systems - set(OTHER_P25):
                self.comms.rev += 1
                self.comms.note_change("reset", None)

    def save_radio(self, body: dict) -> dict:
        """Settings > Radios: add / edit one; a radio given a unit takes its unnamed transmissions with it (#163).
        fix_past (#977: "Also fix past transmissions", asked each time, default false: the admins' choice): true, a
        unit changed or cleared moves the rows of the last RERIG_DAYS logged on the old one, and their unit links, to
        the new one (Comms.rerig, audited with the count); false or left out: those rows keep the unit they were
        logged with (a radio that really moved rigs keeps its history). Labels follow the table either way. The row,
        with "past": how many rows moved."""
        fix_past = body.get("fix_past", False)
        if not isinstance(fix_past, bool):
            raise CadError("fix_past: true or false")
        operator = _text(body, "operator", OPERATOR_MAX)
        before = None
        try:
            system = str(body.get("system") or "")
            rid = str(body.get("radio_id") or "").strip()
            before = self.radios.get(system, rid.upper() if system == "mdc" else rid)
            row = self.radios.save(body, operator)
        except RadioError as e:
            raise CadError(str(e)) from None
        past = 0
        if row and "unit" in body and fix_past and before and before["unit"] and before["unit"] != row["unit"]:
            past = self.comms.rerig(row["system"], row["radio_id"], before["unit"], row["unit"], operator)["rows"]
        if row and row["unit"] and "unit" in body:
            self.comms.relink(row["system"], row["radio_id"], row["unit"])
        return dict(row, past=past) if row else row

    def delete_radio(self, body: dict) -> dict:
        try:
            self.radios.delete(_text(body, "system", 8, required=True), _text(body, "radio_id", 12, required=True),
                               _text(body, "operator", OPERATOR_MAX))
        except RadioError as e:
            raise CadError(str(e)) from None
        return {"ok": True}

    def save_radio_range(self, body: dict) -> dict:
        """Settings > Radios > Radio IDs: add / edit one of another system's ID ranges (MRRS: an agency's block)."""
        try:
            return self.radios.save_range(body, _text(body, "operator", OPERATOR_MAX))
        except RadioError as e:
            raise CadError(str(e)) from None

    def delete_radio_range(self, body: dict) -> dict:
        try:
            self.radios.delete_range(body.get("id"), _text(body, "operator", OPERATOR_MAX))
        except RadioError as e:
            raise CadError(str(e)) from None
        return {"ok": True}

    def record_traffic(self, t: dict, replace: bool = True) -> list[int]:
        """A transcribed transmission from the monitor: logged, and linked to the events its rig
        (or its tactical channel) was on. Returns the event ids."""
        iids = self.comms.record(t, replace=replace)
        try:
            self.opchan.after_record(t, iids)            # a move to another talkgroup heard (opchannel.py)
        except Exception as e:  # noqa: BLE001 - the transmission stands whatever this does
            self.log(f"CAD: operating channel: {type(e).__name__}")
        if iids and replace:
            nums = [r["number"] or str(r["id"]) for r in self.store.q(
                f"SELECT id, number FROM incidents WHERE id IN ({','.join('?' * len(iids))})", iids)]
            self.log(f"CAD: {t.get('source')} {t.get('rig') or t.get('unit') or 'transmission'} -> {', '.join(nums)}")
        return iids

    def comms_query(self, q: dict) -> dict:
        """GET /api/cad/comms: {rows, rev, channels, rigs, pcfd, talking, counts, limits}. ?rev=N: {unchanged: true}
        when nothing was logged since N (the CAD's Radio view polls). ?q=: words in the transcript or
        note. Each row says whether it is "main" (FG1 and the like, a talkgroup marked Main, a note):
        the Radio view puts those up front and folds the rest by talkgroup. Each is its own newest N (#241: the
        other talkgroups filled a shared newest 300 and Main showed None): ?main_limit= (MAIN_LIMIT) for Main,
        ?limit= (OTHER_LIMIT) for the rest, the same filters on both; rows: both, newest first; counts and
        limits: {main, other}. ?emergency=1: only transmissions with the emergency button or an alarm
        (comms.with_alarms puts the alarm on every row).

        The Radio page's views (#415), when any of these is asked (the answer is then one page: {rows, rev, older,
        newer, next, cursor, reload, view}; rows still say "main"):
          ?view=ours|police|ems|transit|air|all   ours: our fire channels (Main); a service's sources; all
          ?system= ?group= ?service= ?tier= ?dept=  the row's own
          ?source=<key>   only these sources (repeat it, or commas between keys: p25:<system>:<tg>, fm:<label>, air:<label>)
          ?safety=1       only scene-safety rows (suggested or confirmed)
          ?mute=<key>,..  sources left out (the viewer's muted ones)
          ?before=<start>,<id>  the page older than that row (a page's `next`)
          ?changed=<cursor>     only what changed since a page's `cursor` (new rows, a transcript, links, an alarm seen
                                or cleared); gone: ids deleted or no longer matching; reload: ask afresh
          ?at=<unix>      a page around that time
          ?limit=         rows a page (PAGE; at most PAGE_MAX)
        Another P25 system's traffic (context) is in an answer only when the reader may see it (#419's one gate,
        sourcekeys.may_see_context: a signed-in person). Otherwise those rows are not here at all (not their id, time,
        talker or radio ID), nor their channels and units in the choices; they are left out before the words are searched.
        Without any of the views' parameters the answer is as it always was, but for each row's `service`, now filled
        on the airband ("air") and the analog channels ("fire")."""
        def one(k: str) -> str:
            v = (q.get(k) or [""])[0].strip()
            if len(v) > 60:
                raise CadError(f"{k}: at most 60 characters")
            return v

        def when(k: str) -> float | None:
            v = one(k)
            if not v:
                return None
            try:
                return float(v)
            except ValueError:
                raise CadError(f"{k}: unix seconds") from None
        rev = one("rev")
        talking = self._talking()
        # (as this reader may know it: not moved by another P25 system's traffic for one who may not see it, #419)
        now_rev = self.comms.rev_for()
        if rev and rev == now_rev:
            return {"unchanged": True, "rev": rev, "talking": talking}
        # The same filters at the same revs (every screen asks when comms_rev moves; a filter tried again): the answer
        # made a moment ago, for COMMS_CACHE_S (#284). Only "talking" is live.
        pcfd = [u["name"] for u in self.radios.units if is_pcfd(u)]
        main_tgs = [tg for tg in self.comms.talkgroups() if self.main_tg(tg)]
        others = sorted(map(tuple, self.ours_others()))
        # (+ whether this reader may be shown another P25 system's rows, #419: an answer is never another reader's)
        context = self.comms._sees_context()
        # (kept by the log's and the store's own counters, not the reader's rev: a setting changed is a new answer)
        mark = (self.comms.rev, self.store.rev)
        key = (mark, context, tuple(pcfd), tuple(main_tgs), tuple(others),
               tuple(sorted((k, tuple(v)) for k, v in q.items() if k != "rev")))
        hit = self._comms_cache.get(key)
        if hit is not None and time.monotonic() - hit[0] < COMMS_CACHE_S:
            return {**hit[1], "talking": talking}
        if any((q.get(k) or [""])[0].strip() for k in COMMS_PAGE_PARAMS):
            out = self._comms_page(q, one, when, pcfd, main_tgs, now_rev, context, others)
            return {**self._comms_keep(key, mark, out), "talking": talking}
        try:
            limit = max(1, min(int(one("limit") or OTHER_LIMIT), MAX_ROWS))
            main_limit = max(1, min(int(one("main_limit") or MAIN_LIMIT), MAX_ROWS))
        except ValueError:
            raise CadError("limit, main_limit: numbers") from None
        main, other = self.comms.split(main_tgs, self.not_main(), ours_other=others,
                                       unit=one("unit"), channel=one("channel"), event=one("event"),
                                       pcfd=pcfd if one("pcfd") in ("1", "true", "on") else None,
                                       since=when("since"), until=when("until"), main_limit=main_limit, limit=limit,
                                       kind={"radio": "radio", "notes": "notes"}.get(one("type"), ""), text=one("q"),
                                       emergency=one("emergency") in ("1", "true", "on"))
        for r in main:
            r["main"] = True
        for r in other:
            r["main"] = False
        rows = sorted(main + other, key=lambda r: -r["start"])
        self._comms_rows(rows)
        out = {"rows": rows, "rev": now_rev, "pcfd": pcfd, **self._comms_facets(context),
               "counts": {"main": len(main), "other": len(other)}, "limits": {"main": main_limit, "other": limit},
               "events": self._comms_events(context)}
        return {**self._comms_keep(key, mark, out), "talking": talking}

    def _talking(self) -> list[dict]:
        """Who is talking now, as a reader of the radio log is told: never a talker on another P25 system for a reader
        who may not see its traffic (#419's gate). (Only the county's and the analog channels' feed this today.)"""
        live = self.live()
        if self.comms._sees_context():
            return live
        theirs = sourcekeys.context_talkgroups()
        return [e for e in live if not (
            sourcekeys.is_context({"system": e.get("p25_system") or ""})
            or (sourcekeys.parse(str(e.get("source") or "")) or (sourcekeys.COUNTY, 0))[0] != sourcekeys.COUNTY
            or (e.get("tg") is not None and not e.get("p25_system") and int(e["tg"]) in theirs))]

    def _live_audio(self) -> dict:
        """The live streams (#986) as the push carries them: another P25 system's only where every reader may see its
        traffic (#419's gate, as _talking)."""
        try:
            got = self.live_audio()
        except Exception as e:  # noqa: BLE001 - never breaks the console
            self.log(f"CAD: live audio: {type(e).__name__}")
            return {"on": False, "streams": []}
        if self.comms._sees_context():
            return got
        return {**got, "streams": [s for s in got.get("streams") or [] if not sourcekeys.is_context(s)]}

    def _comms_keep(self, key, mark, out: dict) -> dict:
        kept = {k: v for k, v in self._comms_cache.items() if k[0] == mark}     # an older rev's: never asked again
        if len(kept) >= COMMS_CACHE_N:
            kept = {}
        kept[key] = (time.monotonic(), out)
        self._comms_cache = kept
        return out

    # ---- Our calls: the channels and talkgroups with Main on (Settings > Radios > Channels), nothing else ------------
    def fm_kinds(self) -> dict[str, str]:
        """{label: traffic | paging | airband} for this hub's FM and airband channels."""
        return {**{c: "traffic" for c in self.s.tactical}, **{c: "paging" for c in self.s.paging},
                **{c: "airband" for c in self.s.airband}}

    def fm_main_default(self, label: str, kind: str = "") -> bool:
        """An FM channel's Main with no choice: on (firegrounds, paging); an airband channel's: off (busy, not ours)."""
        return kind != "airband" and label not in self.s.airband

    def fm_main_rev(self) -> str:
        """The FM / airband Main switches' choices as a short string ("" none): the state's radio_main, and part of the
        Radio tree's rev (a switch changed: every rail asks the tree again)."""
        return ",".join(f"{k}={int(v)}" for k, v in sorted(self.fm_main_over.items()))

    def ours_rev(self) -> str:
        """Other systems' Main switches as a short string ("" none): part of the Radio tree's rev, as fm_main_rev."""
        return "".join(f"+{s}:{t}" for s, t in sorted(map(tuple, self.ours_others())))

    def fm_main(self, label: str, kind: str = "") -> bool:
        """An FM / airband channel's Main switch: the admins' choice (settings radio_main), else its default."""
        return self.fm_main_over.get(label, self.fm_main_default(label, kind))

    def not_main(self) -> tuple[str, ...]:
        """The FM / airband channels whose Main is off: Comms leaves them out of Main and Our calls (#241, #415)."""
        return tuple(sorted({*self.s.airband, *(k for k, v in self.fm_main_over.items() if not v)}
                            - {k for k, v in self.fm_main_over.items() if v}))

    def ours_tg(self, tg: int, system: str = "") -> bool:
        """Whether a talkgroup is part of Our calls: the county's Main, or another system's Main switch (which means
        only this: the county's Main alone drives speech-to-text, automode and coverage, via main_tg)."""
        if system in ("", sourcekeys.COUNTY):
            return bool(self.main_tg(int(tg)))
        return (str(system), int(tg)) in set(map(tuple, self.ours_others()))

    def row_ours(self, r: dict, not_main=None) -> bool:
        """Whether a row of the radio log is Our calls now: its channel's or (the county's) talkgroup's Main switch, as
        the Radio page's Main and Our calls view read it (an FM row: its channel not in not_main()). The flag a station
        stamped when it was heard is not read: a switch changed since counts for every row."""
        if r.get("kind") == "note":
            return False
        tg, system = r.get("talkgroup"), str(r.get("system") or "")
        if tg is None:
            return str(r.get("channel") or "") not in (self.not_main() if not_main is None else not_main)
        return self.ours_tg(int(tg), system)

    def _comms_rows(self, rows: list[dict]) -> None:
        """Each row as it is sent: whether its audio is here, whether it is Our calls now, without the columns nobody
        reads."""
        nm = set(self.not_main())
        for r in rows:
            r["has_audio"] = r["kind"] == "radio" and self.has_clip(r["id"])
            if "ours" in r or r.get("kind") == "radio":
                r["ours"] = int(self.row_ours(r, nm))
            for k in COMMS_UNSENT:
                r.pop(k, None)

    def _comms_facets(self, context: bool) -> dict:
        """The Radio view's choices: {channels, rigs}. A viewer who may not see another system's traffic gets none of its
        channels, and only units of our own registry."""
        f = self.comms.facets()
        if context:
            return f
        ours = {u["name"] for u in self.radios.units}
        return {"channels": self.comms.source_names(False) + [f["channels"][-1]], "rigs": [r for r in f["rigs"] if r in ours]}

    def _comms_events(self, context: bool) -> list[dict]:
        """The Radio view's event choices: the incidents with a transmission on them. A reader who may not see another
        P25 system's traffic (#419's gate) is not told of an incident whose only links are that system's rows."""
        ours = "" if context else f"JOIN radio_traffic t ON t.id = l.traffic_id AND t.system IN {sourcekeys.OURS_SQL} "
        return [{"id": r["id"], "number": r["number"], "type": r["type"], "address": r["address"]}
                for r in self.store.q("SELECT DISTINCT i.id, i.number, i.type, i.address FROM incidents i WHERE i.id IN "
                                      f"(SELECT l.incident_id FROM radio_links l {ours}) "
                                      "ORDER BY i.id DESC LIMIT 100")]

    def _comms_page(self, q: dict, one, when, pcfd, main_tgs, now_rev: str, context: bool, others=()) -> dict:
        """comms_query's answer for the Radio page's views (#415): one page (Comms.page)."""
        def keys(k: str, most: int) -> list[str]:
            out = [x.strip() for v in q.get(k) or [] for x in v.split(",") if x.strip()]
            if len(out) > most or any(len(x) > 80 for x in out):
                raise CadError(f"{k}: at most {most} source keys")
            return out
        view = one("view").lower()
        if view and view not in VIEWS:
            raise CadError(f"view: one of {', '.join(VIEWS)}")
        service = one("service").lower()
        if service and service not in sourcekeys.SERVICES:
            raise CadError(f"service: one of {', '.join(sourcekeys.SERVICES)}")
        before = None
        token = (q.get("before") or [""])[0].strip()       # a page's `next`: "<start>,<id>", a P25 clip id is long
        if len(token) > 240:
            raise CadError("before: a page's next")
        if token:
            start, _, tid = token.partition(",")
            try:
                before = (float(start), tid)
            except ValueError:
                raise CadError("before: <start>,<id> (a page's next)") from None
        try:
            limit = max(1, min(int(one("limit") or PAGE), PAGE_MAX))
        except ValueError:
            raise CadError("limit: a number") from None
        changed, at = one("changed") or None, when("at")       # changed: a page's cursor, as it was given
        units = [x.strip() for v in q.get("unit") or [] for x in v.split(",") if x.strip()]    # a view's units: any of them
        if len(units) > UNITS_MAX or any(len(x) > 60 for x in units):
            raise CadError(f"unit: at most {UNITS_MAX} units")
        got = self.comms.page(
            main_tgs, self.not_main(), ours_other=others, view=view, system=one("system"), group=one("group"), source=keys("source", SOURCES_MAX),
            service=service, tier=one("tier").lower(), dept=one("dept"), safety=one("safety") in ("1", "true", "on"),
            mute=keys("mute", MUTE_MAX), before=before, changed=changed, at=at, limit=limit,
            unit=units[0] if len(units) == 1 else units, channel=one("channel"), event=one("event"),
            pcfd=pcfd if one("pcfd") in ("1", "true", "on") else None, since=when("since"), until=when("until"),
            kind={"radio": "radio", "notes": "notes"}.get(one("type"), ""), text=one("q"),
            emergency=one("emergency") in ("1", "true", "on"), context=context, linked=one("linked") in ("1", "true", "on"))
        self._comms_rows(got["rows"])
        out = {**got, "rev": now_rev, "view": view or "all", "pcfd": pcfd}
        if changed is None and before is None:           # a first page: the choices for the filters too
            out.update(self._comms_facets(context))
            out["events"] = self._comms_events(context)
        return out

    def comms_sources(self, q: dict | None = None) -> dict:
        """GET /api/cad/comms/sources?rev=: the Radio page's tree (#415), {rev, now, minutes, live: [keys], sources:
        [{key, system, system_label, group, name, service, tier, ours, mutable, encrypted, department, talkgroup, last,
        counts, emergency, stuck, mhz}], folders: {rev, folders, names?} | null}. mhz: an FM / airband channel's
        frequency (its hover, #607), null for a talkgroup. ?rev= a tree's rev: {unchanged: true, rev, live}
        while nothing was logged and the minute is the same (the page asks every few seconds).

        A source: every one in the log or the activity table, and every known talkgroup that is ours, was heard, or is
        another system's with a tier that isn't off. last: when it was last heard (unix). live: the sources transmitting
        now. counts: [[minutes ago, calls], ...] over the last hour, only the minutes with calls (the viewer's unread
        counts and the time bar come from these: no per-viewer state here). emergency: "ours" | "other": an emergency
        on it not yet cleared (Comms.emergencies). In the tree's order: system, group, name. Nothing of what
        was said. A reader who may not see another system's traffic (sourcekeys.may_see_context) gets none of its
        sources. folders: the admins' folders for the tree (#607, sizeup/cad/radiofolders.py; null: the automatic
        grouping), without another system's keys for such a reader. views: the rail's views ({rev, custom, views},
        sizeup/cad/radioviews.py; the coded ones while none are set), without another system's keys or systems."""
        context = self.comms._sees_context()
        now = self.clock()
        minute = int(now // 60)
        folders = self.radio_folders
        rev = (f"{self.comms.rev_for(context)}.{minute}.{int(bool(context))}.{services_rev(self.radio_services)}"
               f".{self.fm_main_rev()}{self.ours_rev()}.{radioviews.rev(self.radio_views)}.{radiofolders.rev(folders)}")
        live = set()
        for e in self._talking():
            if e.get("ended"):
                continue
            if e.get("source"):
                live.add(str(e["source"]))
            elif e.get("tg") is not None:
                live.add(sourcekeys.p25(str(e.get("p25_system") or sourcekeys.COUNTY), int(e["tg"])))
            elif e.get("channel"):
                live.update((f"fm:{e['channel']}", f"air:{e['channel']}"))
        mark = (self.comms.rev, self.store.rev, minute, self.ours_rev())
        hit = self._sources_cache.get(bool(context))
        if hit is None or hit[0] != mark:
            county = sourcekeys.COUNTY
            labels = {"analog": "Analog", "airband": "Airband", **{str(k): str(v) for k, v in self.source_systems().items()}}
            info = {str(r.get("source")): r for r in self.source_rows() if r.get("source")}
            try:
                freqs = self.source_freqs()
            except Exception:  # noqa: BLE001 - a hover's detail, never in the way of the tree
                freqs = {}
            seen = {r["source"]: r for r in self.comms.sources_seen()}
            try:                                   # a source still to re-tag: its rows' tag is not its automatic one
                stale = {r["key"] for r in self.store.q("SELECT key FROM radio_retag_pending")} | set(self.radio_services)
            except Exception:  # noqa: BLE001
                stale = set(self.radio_services)
            counts = self.comms.minute_counts(now)
            ems = self.comms.emergencies(now)
            out = []
            for key in dict.fromkeys([*seen, *info]):
                i, s = info.get(key, {}), seen.get(key, {})
                got = sourcekeys.parse(key)
                kind = "airband" if key.startswith("air:") else "" if got else "traffic"
                system = str(i.get("system") or s.get("system") or (got[0] if got else "airband" if kind == "airband" else "analog"))
                if not context and sourcekeys.is_context({"system": system}):
                    continue
                name = str(i.get("name") or s.get("channel") or key.split(":", 1)[-1])
                if got:
                    ours = self.ours_tg(got[1], system)
                else:
                    ours = self.fm_main(name, kind)
                tier = str(i.get("tier") or s.get("tier") or "")
                last = max(float(s.get("last") or 0.0), float(i.get("last") or 0.0)) or None
                if key not in seen and not ours and not last and (system == county or tier in ("", tiers.IGNORE)):
                    continue                             # a talkgroup only listed: never heard, not ours, not chosen
                group = str(i.get("group") or s.get("group") or ("Airband" if kind == "airband" else "Analog" if not got else ""))
                em = ems.get(key) or {}
                # automatic (the station's row, the log's while no admin chose one, the words), the admins' over it
                # (not known yet: no "Auto (...)" label, the row's tag for its service)
                auto = self.auto_service(key, i, group, kind, "" if key in stale else str(s.get("service") or ""),
                                         bool(info))
                svc = sourcekeys.overridden(key, auto or str(s.get("service") or ""))
                auto = auto or ""
                out.append({"key": key, "system": system, "system_label": labels.get(system, system), "group": group,
                            "name": name, "service": svc, "service_auto": auto,
                            "tier": tier, "ours": ours, "encrypted": bool(i.get("encrypted")),
                            # fire channels can't be muted: Our calls, and any fire source of ours (in All too)
                            "mutable": not (ours or (svc == "fire" and system in sourcekeys.OURS_SYSTEMS)),
                            "department": str(i.get("department") or ""), "talkgroup": got[1] if got else None,
                            "last": last, "counts": counts.get(key) or [], "emergency": em.get("emergency", ""),
                            "stuck": em.get("stuck", ""),
                            "mhz": None if got else freqs.get(key.split(":", 1)[-1])})
            order = {"analog": 1, "airband": 3}
            out.sort(key=lambda r: (0 if r["system"] == county else order.get(r["system"], 2), r["system"],
                                    not r["ours"], r["group"], r["name"]))
            hit = self._sources_cache[bool(context)] = (mark, out)
        shown = {r["key"] for r in hit[1]}
        live_keys = sorted(live & shown)
        if q and (q.get("rev") or [""])[0] == rev:
            return {"unchanged": True, "rev": rev, "live": live_keys}
        return {"rev": rev, "now": now, "minutes": COUNT_MINUTES, "live": live_keys, "sources": hit[1],
                "folders": radiofolders.for_viewer(folders, sees_context=bool(context),
                                                   hidden_labels=self.context_labels()),
                "services": self.settings.services_page(),
                # the rail's views: the department's ({rev, custom, views}; the coded ones while none are set)
                "views": radioviews.for_viewer(self.radio_views, sees_context=bool(context), sources=hit[1]),
                # a source's re-tag waiting for the station's talkgroups (its automatic service not known yet)
                "retag_waiting": sorted(k for k in self.retag_waiting if context or not radiofolders.context_key(k))}

    def auto_service(self, key: str, row: dict | None = None, group: str = "", kind: str | None = None,
                     logged: str = "", listed: bool | None = None) -> str | None:
        """A source's service with no admin's choice: the station's talkgroup row (its talkgroups file's column, else
        its group's words: service_auto, or service from a station before that), an FM channel's fire, an airband
        channel's air. A talkgroup the station doesn't list: `logged` (its newest row's tag, when that is no admin's),
        else its group's words (as given, or its newest row's), as the station would. None: not known yet (a
        talkgroup while no station has said what it lists: a hub just started, the station away) - never a guess."""
        rows = None
        if row is None:
            rows = self.source_rows()
            row = next((r for r in rows if str(r.get("source") or "") == key), None) or {}
        if row.get("service_auto") or row.get("service"):
            return str(row.get("service_auto") or row.get("service"))
        got = sourcekeys.parse(key)
        if kind is None:
            kind = "airband" if key.startswith("air:") else "" if got else "traffic"
        if kind:
            return sourcekeys.service(kind=kind)
        if logged in sourcekeys.SERVICES:
            return logged
        if not (listed if listed is not None else rows if rows is not None else self.source_rows()):
            return None
        if not group:
            r = self.store.one('SELECT "group" AS grp FROM radio_traffic WHERE source = ? ORDER BY start DESC LIMIT 1',
                               (key,)) or {}
            group = str(r.get("grp") or "")
        return sourcekeys.service(group)

    def retag_services(self, keys=None, operator: str = "", wait: bool = False) -> threading.Thread | None:
        """The sources whose service was chosen or put back (radio_retag_pending, written with the setting): each one's
        rows of the last RETAG_DAYS tagged with the service it has now (the admins', else automatic), off the
        caller's thread, one source at a time; its mark taken off and the count audited (radio_services/<key>/retag)
        once done. A talkgroup whose automatic service isn't known yet (no station has said what it lists) waits,
        marked, for its rows (retag_resume). Only the CAD of record writes: a fenced hub task leaves the marks for the
        task that takes over. keys, operator: (older callers; the marks say both). wait: in this thread (tests)."""
        def run() -> None:
            with self._retag_lock:
                if self._shut:
                    return
                try:
                    todo = self.store.q("SELECT key, at, operator FROM radio_retag_pending ORDER BY at, key")
                except Exception as e:  # noqa: BLE001
                    self.log(f"CAD: service re-tags not read ({errkind(e)})")
                    return
                for p in todo:
                    key = p["key"]
                    if self._shut or not self.may_write():
                        return
                    try:
                        chosen = self.radio_services.get(key)
                        auto = chosen                                    # (a choice needs no automatic service)
                        if auto is None and (sourcekeys.parse(key) is None or self.rows_reported()):
                            auto = self.auto_service(key)                # (a talkgroup's: the station's own rows)
                        if auto is None:
                            if key not in self.retag_waiting:
                                self.log(f"CAD: {key}: re-tag waits for the station's talkgroups (its automatic service)")
                                self.retag_waiting.add(key)
                                self.store.rev += 1         # (the pages: its hover says so)
                            continue
                        self.retag_waiting.discard(key)
                        want = chosen or auto
                        since = self.clock() - RETAG_DAYS * 86400
                        self.log(f"CAD: {key} is {want}: re-tagging its transmissions of the last {RETAG_DAYS} days")
                        n = self.comms.retag(key, want, since, pause=RETAG_PAUSE_S, stop=lambda: self._shut)
                        if self._shut:
                            return                          # (cut short by shutdown(): its mark kept for the next start)
                        with self.store.tx() as db:
                            self.settings._audit(db, self.clock(), p["operator"], "radios",
                                                 f"{settings_mod.SVC_SECTION}/{key}/retag", None,
                                                 {"service": want, "rows": n, "days": RETAG_DAYS})
                            # (marked again meanwhile, a newer choice: kept for the run that follows it)
                            db.execute("DELETE FROM radio_retag_pending WHERE key = ? AND at = ?", (key, p["at"]))
                        self.store.rev += 1                 # (the tree's Auto label: known again)
                        self.log(f"CAD: {key} is {want}: {n} transmission(s) re-tagged")
                    except Exception as e:  # noqa: BLE001 - the setting is saved; its mark stays for the next start
                        self.log(f"CAD: {key}: rows not re-tagged ({errkind(e)})")
        if self._shut:
            return None
        if wait:
            run()
            return None
        t = self.retag_thread = threading.Thread(target=run, name="cad-retag", daemon=True)
        self._retags = [x for x in self._retags if x.is_alive()] + [t]
        t.start()
        return t

    def retag_resume(self, rows_came: bool = False) -> threading.Thread | None:
        """The re-tags left marked: at the start of the CAD of record (a restart, a hub task that took over), and when
        the station's talkgroups arrive for one that waited for them (rows_came). Nothing marked: nothing started."""
        if rows_came and not self.retag_waiting:
            return None
        try:
            if not self.store.one("SELECT 1 AS x FROM radio_retag_pending LIMIT 1"):
                return None
        except Exception:  # noqa: BLE001
            return None
        return self.retag_services()

    def radio_names(self) -> dict:
        """GET /api/cad/radio-names: the names, shorts, system labels and frequencies every label on the page is made from
        (sizeup/radionames.py), as this reader may know them."""
        try:
            radionames.use(systems={"analog": "Analog", "airband": "Airband", **{str(k): str(v) for k, v in self.source_systems().items()}},
                           freqs=self.source_freqs())
        except Exception:  # noqa: BLE001 - a hover's detail, never in the way of the names
            pass
        return radionames.for_viewer(bool(self.comms._sees_context()), hidden_labels=self.context_labels())

    def context_labels(self) -> list[str]:
        """The other P25 systems' labels ("Metro"): a heading named so is not shown to a reader who may not see them."""
        try:
            return [str(v) for k, v in self.source_systems().items() if k not in sourcekeys.OURS_SYSTEMS]
        except Exception:  # noqa: BLE001 - a heading's name, never in the way of the tree
            return []

    def link_traffic(self, iid: int, body: dict) -> dict:
        """POST /api/cad/incident/<id>/link {traffic_id, operator}: "Add to event" in a transmission's menu."""
        inc = self.store.incident(iid)
        if inc["status"] == "dismissed":
            raise CadError("event is dismissed")
        r = self.comms.link(_text(body, "traffic_id", 200, required=True), iid, _text(body, "operator", OPERATOR_MAX))
        if r.get("error"):
            raise CadError(r["error"])
        if r.get("linked"):
            self.outside.heard(_text(body, "traffic_id", 200, required=True))   # a mutual-aid unit's radio on it
        return dict(r, incident_id=iid, number=inc["number"])

    def keep_traffic(self, iid: int, body: dict) -> dict:
        """POST /api/cad/incident/<id>/keep {traffic_id, undo?, operator}: an automatic mention / fireground link confirmed
        by a person (#311): its audio and row are kept like any on the event; undo: not kept any more."""
        inc = self.store.incident(iid)
        undo = _bool(body, "undo") or False
        r = self.radiolog.keep(_text(body, "traffic_id", 200, required=True), iid, _text(body, "operator", OPERATOR_MAX), undo)
        if r.get("error"):
            raise CadError(r["error"])
        return dict(r, incident_id=iid, number=inc["number"])

    def incident_channel(self, iid: int, body: dict) -> dict:
        """POST /api/cad/incident/<id>/channel {talkgroup, remove?, operator}: a person puts the incident on a county
        talkgroup it is worked on (its traffic goes on it from the call's dispatch; sizeup/cad/opchannel.py), or takes
        one off (no rule puts it back)."""
        inc = self.store.incident(iid)
        tg = body.get("talkgroup")
        if isinstance(tg, bool) or not isinstance(tg, int):
            raise CadError("talkgroup: a number")
        op = _text(body, "operator", OPERATOR_MAX)
        if _bool(body, "remove"):
            if not self.opchan.remove(iid, tg, op):
                raise CadError("not a channel of this event")
        else:
            if tg not in self.opchan.names():
                raise CadError(f"talkgroup {tg}: not a county fire talkgroup this event can be moved to")
            if inc["status"] == "dismissed":
                raise CadError("a dismissed event")
            from sizeup.cad.opchannel import LEAD_S
            self.opchan.assign(iid, tg, "manual", self.radiolog.dispatched_at(iid) - LEAD_S, operator=op)
        return {"channels": self.opchan.of([iid])[iid], "incident_id": iid, "number": inc["number"]}

    def unlink_traffic(self, iid: int, body: dict) -> dict:
        """POST /api/cad/incident/<id>/unlink {traffic_id, operator}: "Remove from 26-000007" in a
        transmission's menu. An auto link removed stays removed (comms.py radio_link_exclusions)."""
        inc = self.store.incident(iid)
        r = self.comms.unlink(_text(body, "traffic_id", 200, required=True), iid, _text(body, "operator", OPERATOR_MAX))
        if r.get("unlinked") and self.attachments is not None:
            self.attachments.unlinked(body["traffic_id"], iid)
        if r.get("error"):
            raise CadError(r["error"])
        return dict(r, incident_id=iid, number=inc["number"])

    def rig_list(self) -> dict:
        """GET /api/cad/rigs: the board units for the alert settings (PCFD's own flagged)."""
        return {"units": [{"name": u["name"], "kind": u["kind"], "pcfd": is_pcfd(u), "department": u["department"]}
                          for u in self.store.units() if u["board"]]}
    # -- settings (sizeup/cad/settings.py) ---------------------------------------------------------

    def settings_get(self, part: str | None = None) -> dict:
        return self.settings.page(part)

    def settings_post(self, section: str, body: dict, guard: bool = False, actor: str | None = None) -> dict:
        return self.settings.post(section, body, guard, actor)

    def settings_export(self) -> dict:
        return self.settings.export()

    def settings_audit_log(self, q: dict, may: str = "admin") -> dict:
        """may: the reader's standing; a premise note's rows of a category they may not see (now) without its text (#403)."""
        rows = self.premise.redact_audit(self.settings.audit_log((q.get("section") or [""])[0][:40]), may)
        rows = self.preplan.redact_audit(rows, may)                     # and a pre-plan point's (#456)
        rows = self.preplan_docs.redact_audit(rows, may)                # and an admin-only site document's (#459)
        rows = radios_mod.redact_audit(rows, self.comms._sees_context())   # and another system's radio names (MRRS)
        return {"audit": self.stt_fix.redact_audit(rows)}               # and a correction of another system's transmission

    # -- location suggestions -----------------------------------------------------------------------

    def _ranked(self, q: str) -> list[dict]:
        """The gazetteer's readings, ours first: a town typed in the box wins; then, among the
        readings about as good as the best one, the towns in geo_town_order (Port Chester, Rye
        Brook, the towns around); then the rest. Each says its town."""
        L = self.lists
        ms = [dict(m) for m in (self.geocoder(q) or [])] if self.geocoder else []
        if not ms:
            return ms
        typed = L.towns_typed(q)
        best = max(m["confidence"] for m in ms)
        for m in ms:
            m["town"] = L.town_of(m.get("municipality") or "")
            if m["town"] and not m["label"].lower().endswith(m["town"].lower()):
                m["label"] = f"{m['label']}, {m['town']}"
        return sorted(ms, key=lambda m: (m["town"] not in typed, m["confidence"] < best - GEO_WINDOW,
                                         L.town_rank(m["town"]), -m["confidence"]))

    def geocode(self, q: str) -> dict:
        """The location box. The gazetteer's readings, plus the place search's highway mile markers and
        exits (first: the gazetteer has none) and named places it doesn't know (#67); an address with the department's
        names at it: each name first ("12 Example Ave @ Sample Fitness"), then the address (``_places_at``)."""
        q = (q or "").strip()
        if not q or len(q) > 200:
            raise CadError("q: 1 to 200 characters")
        if self.geocoder is None:
            return {"matches": [], "error": "geocoder unavailable"}
        cross = self._crossings(q)
        if cross is not None:
            return cross
        ms = [m for m in self._ranked(q) if m["confidence"] >= 0.2]
        hits = self._place_hits(q, limit=8) if len(q) <= 120 else []
        if any(m.get("kind") == "address" for m in ms):    # a range the gazetteer placed: the box's answer as it was
            hits = [h for h in hits if not h.get("range")]
        else:                                             # ... one it did not (the street still being typed)
            ms = [dict(self._as_match(h), label=f"{h['label']}, {h['sub']}" if h["sub"] else h["label"],
                       precision=h["precision"], house_number=h["house_number"], street=h["street"])
                  for h in hits if h.get("range") and h["kind"] == "address"] + ms
        highway = [self._as_match(h) for h in hits if h["kind"] in ("milemarker", "exit")]
        known = {(m["label"].split(",")[0].strip().lower()) for m in ms}
        named = [self._as_match(h) for h in hits if h["kind"] == "place" and not h.get("at")
                 and h["label"].lower() not in known]
        rest = sorted(ms + named, key=lambda m: -m["confidence"]) if named else ms
        return {"matches": [self._detailed(m) for m in self._places_at(highway + rest, 6)]}

    def _places_at(self, ms: list[dict], limit: int) -> list[dict]:
        """Location suggestions with the department's names at each address right before it (the county's common
        places, a hand-made name pinned at an address: PlaceIndex.places_at), alphabetical; the rest in their order,
        limit in all. Each name: a place suggestion as by its name (place, place_address: the address typed, its point),
        at_address: that address."""
        ix = self.place_index()
        if ix is None or not hasattr(ix, "places_at"):
            return ms[:limit]
        extra, out = None, []
        for m in ms:
            if m.get("kind") == "address" and m.get("house_number") and m.get("street") and len(out) < limit - 1 \
                    and m.get("lat") is not None:
                if extra is None:
                    extra = self.local_places()
                address = f"{m['house_number']} {m['street']}"
                have = {((o.get("place") or "").lower(), o["lat"], o["lon"]) for o in out}
                for h in ix.places_at(address, m["lat"], m["lon"], extra, town=m.get("town") or "",
                                      town_of=self.lists.town_of)[:limit - 1 - len(out)]:
                    h["sub"] = self.lists.town_of(h["sub"]) or m.get("town") or ""
                    pm = dict(self._as_match(h), confidence=m["confidence"], at_address=address)
                    if (pm["place"].lower(), pm["lat"], pm["lon"]) not in have:
                        out.append(pm)
            out.append(m)
        mine = {(o["place"].lower(), o["lat"], o["lon"]) for o in out if o.get("at_address")}
        return [o for o in out if o.get("at_address") or not o.get("place")
                or ((o.get("place") or "").lower(), o["lat"], o["lon"]) not in mine][:limit]

    def _crossings(self, q: str) -> dict | None:
        """Two streets typed ("N Main St / Westchester Ave", "n main & west": #213): where they meet in our area,
        ours first, at most LIMIT with how many more ({matches, total, more}); a side under two letters: the error
        (what to type). None: not two streets, or nowhere they meet (the box's usual suggestions then)."""
        ix = self.crossings()
        if ix is None:
            return None
        try:
            found = ix.search(q, is_place=self._names_place)
        except Exception as e:                   # the usual suggestions, as before
            self.log(f"CAD: intersection search failed ({errkind(e)})")
            return None
        if found is None:
            return None
        if found.get("error"):
            return {"matches": [], "error": found["error"]}
        if not found["results"]:
            return None
        L = self.lists
        ms = [self._detailed(dict(r, town=L.town_of(r["municipality"]))) for r in found["results"]]
        return {"matches": ms, "total": found["total"], "more": found["more"]}

    def crossings(self):
        """The IntersectionSearch (built on first use: cross_source), or None without a gazetteer."""
        if self._cross_ix is None and self.cross_source is not None:
            with self._cross_lock:
                if self._cross_ix is None:
                    try:
                        self._cross_ix = self.cross_source()
                    except Exception as e:           # no intersection search, everything else as before
                        self.log(f"CAD: intersection search unavailable ({errkind(e)})")
                        self.cross_source = None
        return self._cross_ix

    def _names_place(self, text: str) -> bool:
        """What follows an "@" names a place (a named place's whole name, or one of the department's own)."""
        ix = self.place_index()
        return bool(ix is not None and getattr(ix, "names_place", None) and ix.names_place(text, self.local_places()))

    def _detailed(self, m: dict) -> dict:
        """A suggestion with what the new call's form fills from it (#204): place (a named place's name),
        street_address (an address's, or the place's from the places data; '' when there is none), address_checked
        (found in the address points), cross (the streets at each end of its block) and block (the map's)."""
        m = dict(m)
        kind = m.get("kind") or ""
        base = {"place": m.get("place") or "", "street_address": "", "address_checked": False, "cross": "", "block": None}
        if kind == "address":
            base["street_address"] = f"{m.get('house_number') or ''} {m.get('street') or ''}".strip()
        elif kind in ("landmark", "place"):
            base["street_address"] = (m.get("place_address") or "").strip()
        elif kind == "intersection" and m.get("streets"):    # its two streets are the cross streets (#213)
            base["cross"] = " and ".join(s for s in m["streets"] if s)
        if self.detail_source is not None and kind in ("address", "landmark", "place"):
            key = (kind, m.get("label"), m.get("lat"), m.get("lon"), m.get("place_address"), m.get("street"))
            got = self._details.get(key)
            if got is None:
                try:
                    got = self.detail_source(m) or {}
                except Exception as e:              # the suggestion as it was, without them
                    self.log(f"CAD: location detail failed ({kind}: {type(e).__name__})")     # (never the address)
                    got = {}
                if len(self._details) > 500:
                    self._details.clear()
                self._details[key] = got
            base.update({k: v for k, v in got.items() if k in base and (v or k in ("cross", "block"))})
        m.update(base)
        return m

    def here(self, query: dict) -> dict:
        """GET /api/cad/geocode/here?lat=&lon=: what is at a point of the new call's map (#204): the nearest address
        point, intersection and named place, each a location suggestion (with its cross streets), and the street under
        it (offered as a cross street). Read only."""
        def num(k: str, lo: float, hi: float) -> float:
            try:
                v = float((query.get(k) or [""])[0])
            except ValueError:
                raise CadError(f"{k}: a number") from None
            if not lo <= v <= hi:
                raise CadError(f"{k}: in the area")
            return v
        lat, lon = num("lat", 40.0, 42.0), num("lon", -75.0, -72.0)
        if self.here_source is None:
            return {"address": None, "intersection": None, "place": None, "street": None, "error": "geocoder unavailable"}
        ix = self.place_index()
        places = [{"name": p["name"], "address": p.get("address") or "", "muni": p.get("muni") or "", "lat": p["lat"],
                   "lon": p["lon"]} for p in (getattr(ix, "places", None) or [])]
        places += [{"name": r.get("label") or r["name"], "address": "", "muni": r.get("muni") or "", "lat": r["lat"],
                    "lon": r["lon"]} for r in self.local_places() if r.get("lat") is not None and r.get("lon") is not None]
        got = self.here_source(lat, lon, places)
        L = self.lists
        for k in ("address", "intersection", "place"):
            m = got.get(k)
            if m:
                m["town"] = L.town_of(m.get("municipality") or "")
                got[k] = self._detailed(m)
        # the department's names at that address point (the county's common places): each a choice of its own
        a, got["at_address"] = got.get("address"), []
        if a and a.get("house_number") and a.get("street") and ix is not None and hasattr(ix, "places_at"):
            address = f"{a['house_number']} {a['street']}"
            for h in ix.places_at(address, a["lat"], a["lon"], self.local_places(), town=a.get("town") or "",
                                  town_of=L.town_of):
                h["sub"] = L.town_of(h["sub"]) or a.get("town") or ""
                got["at_address"].append(self._detailed(dict(self._as_match(h), at_address=address)))
            p = got.get("place")
            if p and (p.get("place") or "").lower() in {x["place"].lower() for x in got["at_address"]}:
                got["place"] = None                   # the nearest named place is one of them: listed there
        return got

    # -- the place search: a note's "@", the location box (#67) -------------------------------------

    def place_index(self):
        """The PlaceIndex (built on first use: place_source), or None without a gazetteer."""
        if self._place_ix is None and self.place_source is not None:
            with self._place_lock:
                if self._place_ix is None:
                    try:
                        self._place_ix = self.place_source()
                    except Exception as e:           # no place suggestions, everything else as before
                        self.log(f"CAD: place search unavailable ({errkind(e)})")
                        self.place_source = None
        return self._place_ix

    def local_places(self) -> list[dict]:
        """The department's own names for places (Settings > Places), for the place search."""
        return self.settings.local_places()

    def local_addresses(self) -> tuple:
        """The department's own address points (Settings > Address points; sizeup/geo/localaddr.py), for the
        gazetteer: the same tuple while they don't change."""
        return self.settings.local_addresses()

    def _place_hits(self, q: str, near=None, limit: int = 8, at_address: bool = False) -> list[dict]:
        """The place search's hits, towns as the CAD names them. at_address: the names at an address typed before it
        (the place search's own answer only: GET /api/cad/places; the location box puts its own, _places_at)."""
        ix = self.place_index()
        if ix is None:
            return []
        L = self.lists
        hits = ix.search(q, near=near, limit=limit, extra=self.local_places(), priority=tuple(L.geo_town_order),
                         **({"at_address": True, "town_of": L.town_of} if at_address else {}),
                         **({"buildings": our_buildings(self)} if typed_range(q) else {}))
        for h in hits:
            h["sub"] = L.town_of(h["sub"])
        return hits

    def _as_match(self, h: dict) -> dict:
        """A place-search hit as a location box suggestion (the gazetteer's shape)."""
        conf = round(min(0.99, max(0.2, h.get("quality", 0.6))), 2)
        kind = {"milemarker": "mile marker"}.get(h["kind"], h["kind"])       # as the box shows it
        out = {"label": h["label"], "lat": h["lat"], "lon": h["lon"], "kind": kind, "municipality": h["sub"],
               "town": h["sub"], "precision": h.get("category") or h["kind"], "confidence": conf}
        if h["kind"] == "place":         # a named place: its name, and its street address from the data (#204)
            out["place"] = h["label"]
            # the department's own: none, or the county list's address (sizeup/cad/commonplaces.py)
            out["place_address"] = (proper_case(h.get("address") or "") if h.get("source") == "local"
                                    else (h.get("detail") or ""))
            if h.get("place_key"):       # which of them (settings_overrides "places"): an intel note's pick keeps it
                out["place_key"] = h["place_key"]
        return out

    def places_map(self) -> tuple[bytes, str]:
        """GET /api/cad/places/map: the department's located place names (the county's common places, hand-made ones) as
        GeoJSON for the maps' "Common places" layer (commonplaces.map_points) -> (body, ETag). Built again only when the
        names change (the state's places_rev moves with them); read only, like the place search."""
        rev = self.settings.places_rev()
        got = self._places_map
        if got is None or got[0] != rev:
            body = json.dumps(commonplaces.map_points(self.local_places()), separators=(",", ":")).encode()
            got = (rev, body, f'"cp-{hashlib.sha1(body).hexdigest()[:20]}"')
            self._places_map = got
        return got[1], got[2]

    def search_places(self, query: dict) -> dict:
        """GET /api/cad/places?q=&near=lat,lon&iid=: ranked places of every kind (addresses, intersections,
        streets, named places, mile markers, exits); near (else the event's own point) breaks ties."""
        def one(k: str) -> str:
            return (query.get(k) or [""])[0].strip()
        q = one("q")
        if not q or len(q) > 120:
            raise CadError("q: 1 to 120 characters")
        near = None
        if one("near"):
            try:
                lat, lon = (float(x) for x in one("near").split(","))
            except ValueError:
                raise CadError("near: lat,lon") from None
            if not (40.0 <= lat <= 42.0 and -75.0 <= lon <= -72.0):
                raise CadError("near: lat,lon in the area")
            near = (lat, lon)
        elif one("iid").isdigit():
            try:
                inc = self.store.incident(int(one("iid")))
                if inc["lat"] is not None and inc["lon"] is not None:
                    near = (inc["lat"], inc["lon"])
            except CadError:
                pass
        try:
            limit = max(1, min(int(one("limit") or 8), 20))
        except ValueError:
            raise CadError("limit: a number") from None
        # hydrants (#840): "@hydrant 9001" / "@hyd oos" asks for them first; else a number or an asset id typed whole
        # fills what the places leave of the limit (the places' ranking and limit as they were)
        m = HYDRANT_Q.match(q)
        hyd = []
        try:
            if m:
                hyd = self.hydrants.places(q[m.end():] or "hydrant", near, limit)
        except Exception as e:  # noqa: BLE001 - the places still answer
            self.log(f"CAD place search: hydrants: {errkind(e)}")
        ix = self.place_index() is not None
        hits = hyd + (self._place_hits(q, near, limit, at_address=True) if ix else [])
        if not m and len(hits) < limit:
            try:
                hits += self.hydrants.places(q, near, limit - len(hits), exact=True)
            except Exception as e:  # noqa: BLE001
                self.log(f"CAD place search: hydrants: {errkind(e)}")
        out = {"places": [{k: h[k] for k in PLACE_FIELDS if k in h} for h in hits[:limit]]}
        return out if ix or out["places"] else out | {"error": "place search unavailable"}

    # -- the bridge from the monitor ----------------------------------------------------------------

    def _ours(self, inc) -> bool:
        """A page for us: its tones name one of our departments (inc.tone_departments: PCFD, Rye Brook). Units
        or departments only heard in the text don't count (user, 2026-10-08), and the address never does
        (#80: a Fairview page geocoded weakly to Port Chester was queued; the monitor departments' tones only)."""
        mine = set(self.s.monitor_departments) | self.monitor_names
        return any(base_name(d) in mine for d in getattr(inc, "tone_departments", []))

    def from_monitor(self, inc) -> dict | None:
        """_from_monitor, then what the page's place was read from on the event's timeline, once each."""
        notes: list[str] = []
        owed = self._upgrades_owed(inc)
        last = self._last_worse()
        ev = self._from_monitor(inc, notes)
        if ev and owed:
            self._page_upgraded(ev["id"], inc, owed)
        if ev:
            self._page_trapped(ev["id"], inc, last)
            self._mark_said(ev["id"], inc)
            self._page_also(ev["id"], inc, notes)
            ev = self.store.incident(ev["id"])
        worse_mod.read_pages(self.store, getattr(inc, "pages", []) or [], getattr(inc, "page_text", []) or [])
        if ev and notes:
            with self.store.tx() as db:
                for x in notes:
                    if not db.execute("SELECT 1 FROM events WHERE incident_id = ? AND text = ?", (ev["id"], x)).fetchone():
                        self.store._event(db, ev["id"], "tones", x, "Paging", at=self.clock())
        return ev

    # -- "upgrade of your last alarm" (sizeup/cad/upgrade.py, #1650) -----------------------------------------------

    def _upgrades_owed(self, inc) -> list[tuple[str, str, float]]:
        """(page, its words, when it aired) for each page of this monitor incident that says upgrade and was not acted
        on yet."""
        try:
            pages, texts = list(getattr(inc, "pages", None) or []), list(getattr(inc, "page_text", None) or [])
            starts = list(getattr(inc, "page_starts", None) or []) or [inc.opened] * len(texts)
            return [(str(p), t, s) for p, t, s in zip(pages, texts, starts) if self._ours(inc)
                    and upgrade_mod.read_upgrade(t) == upgrade_mod.UPGRADE and not worse_mod.upgrade_read(self.store, p)]
        except Exception as e:  # noqa: BLE001 - the page stands whatever this does
            self.log(f"CAD: upgrade page: {type(e).__name__}")
            return []

    def _upgrade_data(self, inc) -> dict:
        """What Sources needs to tell which call a page on the last alarm is about."""
        texts = list(getattr(inc, "page_text", None) or [])
        tones = [t for t in getattr(inc, "tone_departments", None) or () if t]
        other = False
        try:
            full = self.auto.full
            ours = set(full._sets())
            said = [fulldept_mod.said_of(t, ours, full._other_towns(), toned=True) for t in texts]
            other = any(o for _, o in said)
        except Exception as e:  # noqa: BLE001 - unknown: the address still decides
            self.log(f"CAD: upgrade page: {type(e).__name__}")
        return {"words": texts, "other_town": other,
                "depts": sorted({scope_mod.dept_key(base_name(t)) for t in tones})}

    def _page_upgraded(self, iid: int, inc, owed: list[tuple[str, str, float]], card: int | None = None) -> None:
        """The pages that say upgrade, on the call they landed on: announced (worse.upgraded), their named rigs
        dispatched even where a person took one off. Its own new card needs no second alert."""
        try:
            cur = self.store.incident(iid)
            # the page whose own card this is (its alert is the card's own): that one only
            made_by = str((list(getattr(inc, "pages", None) or []) or [""])[0])
            first = (list(getattr(inc, "page_text", None) or []) or [""])[0]
            own_card = card is None and cur["source_ref"] == f"monitor:{inc.id}" \
                and upgrade_mod.read_upgrade(first) == upgrade_mod.UPGRADE
            for page, text, start in owed:
                if worse_mod.upgrade_read(self.store, page):
                    continue
                own = own_card and page == made_by
                if own or self.clock() - start > worse_mod.FRESH_S:
                    worse_mod.upgrade_seen(self.store, page, iid, own=own)
                    continue
                if cur["status"] == "closed":                  # not reopened by itself: a card with the question
                    self._upgrade_card(cur, inc, page, text, start)
                    continue
                units = scope_mod.latest_units(inc, self.scope.roster()) if text == inc.page_text[-1] else []
                full = scope_mod.said_full(text, [*(inc.tone_departments or []), *(inc.departments or [])])
                what = "full department response" if full else ", ".join(units)
                now_is = self.store.incident(iid)
                typ, sub = runcards.from_page(inc.incident_type, inc.category, text)[:2]
                if self.auto.mode() == "60control" and (other := self._other_kind(
                        iid, inc, {"type": typ, "subtype": sub})) and not worse_mod.newly(
                        self.store, now_is, worse_mod.word_steps(text, now_is["type"], now_is["subtype"]),
                        now_is["type"], "radio"):
                    # another kind of call: said, with the call it is said on (#1665)
                    what = ", ".join(x for x in (what if full else "", self._with_call(iid, other)) if x)
                worse_mod.upgraded(self, iid, page, text, what, card, monitor=str(inc.id))
                if card is None and units and cur["status"] in ("queued", "pending", "active"):
                    self.auto.on_page(iid, units, start, named=True)
        except FencedWrite:
            raise
        except Exception as e:  # noqa: BLE001 - the page stands whatever this does
            self.log(f"CAD: upgrade page: {type(e).__name__}")

    def _upgrade_card(self, call: dict, inc, page: str, text: str, start: float) -> None:
        """An upgrade of a call that closed (the monitor took the page for that call's own): its own card, asking."""
        ref = f"monitor:{inc.id}:{page}"
        if self.store.by_source_ref(ref) is not None:
            worse_mod.upgrade_seen(self.store, page, call["id"])
            return
        f = {k: call[k] or "" for k in ("type", "subtype", "address", "address_raw", "cross_street", "unit")}
        f.update(type_note="", remarks=f"60 Control page {_hm(start)}: {text}"[:4000], lat=call["lat"], lon=call["lon"],
                 geo_label=call["geo_label"] or "")
        data = {"f": f, "ref": ref, "pages": [page], "lines": [f["remarks"]]}
        with self.sources._lock:
            self.sources.ask_card(f"{inc.id}:{page}", start, data, call["id"],
                                  lambda: self._create_from_page(data))
            made = self.store.by_source_ref(ref)
            worse_mod.upgrade_seen(self.store, page, made["id"] if made else call["id"], own=made is not None)

    def _join_upgrade(self, how: str, into: int, card: int, inc, f: dict, lines: list[str], at: float,
                      owed: list[tuple[str, str, float]]) -> None:
        """The page's card put on the call it is about: an upgrade sounds it again, with its scope and rigs; news only
        puts the page there. One call of sources._lock from the card's making: no alert for a new call."""
        later, last = how == "later", self._last_worse()
        upgrade = how == upgrade_mod.UPGRADE or later
        before = self._open_rigs(into) if later else set()
        if later:
            self._page_again(into, inc, f, card)
        elif upgrade:
            self._page_upgraded(into, inc, owed, card=card)      # before the merge: what it says is said once
        self._page_worse(into, inc, f, card=card)   # news that makes it worse sounds too ("not breathing"): before the merge
        self._page_trapped(into, inc, last, card=card)
        self._mark_said(into, inc)                # under the lock: no county event takes the page from here on
        self.sources.join_upgrade(card, into)
        if upgrade:
            self._page_enrich(into, inc, f, lines)
            units = scope_mod.latest_units(inc, self.scope.roster())
            self.auto.on_page(into, units, at, named=True)
        else:
            have = {e["text"] for e in self.store.q("SELECT text FROM events WHERE incident_id = ? AND kind = 'tones'",
                                                    (into,))}
            with self.store.tx() as db:
                for x in dict.fromkeys(str(x)[:2000] for x in lines):
                    if x not in have:
                        self.store._event(db, into, "tones", x, "Paging", at=self.clock())
        self.sources.upgrade_applied(card, into)
        if later:
            page = self.sources.later_page(at, f["address_raw"] or f["address"],
                                           {"f": f, "words": inc.page_text, "units": inc.units})
            self.sources.record_join(card, into, page, sorted(self._open_rigs(into) - before))

    def _last_worse(self) -> int:
        return self.store.one("SELECT MAX(rowid) AS n FROM incident_worse")["n"] or 0

    def _mark_said(self, iid: int, inc) -> None:
        """This page's own words say somebody is trapped or call the full department, announced or not: it is never
        split off from the call it is on (#1665). What announces something worse marks it itself (worse.page_said)."""
        try:
            if self.auto.mode() != "60control" or not self.sources._has_feed(iid):
                return
            depts = [*(getattr(inc, "tone_departments", None) or []), *(getattr(inc, "departments", None) or [])]
            if not any(worse_mod.somebody_trapped(t) or scope_mod.said_full(t, depts)
                       for t in getattr(inc, "page_text", None) or []):
                return
            with self.store.tx() as db:
                worse_mod.page_said(db, iid, str(inc.id), self.clock())
        except FencedWrite:
            raise
        except Exception as e:  # noqa: BLE001 - the page stands whatever this does
            self.log(f"CAD: page said: {type(e).__name__}")

    def _page_trapped(self, iid: int, inc, last: int, card: int | None = None) -> None:
        """A page on a county call that says somebody is trapped, in any words, sounds it once, with the call (60
        Control dispatching): also where the page was otherwise silent, and beside what else was just announced (rows
        after `last`). On a page's own card its alert is the card's: only noted as heard."""
        try:
            if self.auto.mode() != "60control":
                return
            call = self.store.incident(iid)
            texts = list(getattr(inc, "page_text", None) or [])
            starts = list(getattr(inc, "page_starts", None) or []) or [inc.opened] * len(texts)
            fixed = self.store.one("SELECT at FROM incident_worse_fixed WHERE incident_id = ?", (iid,))
            for page, text, start in zip(getattr(inc, "pages", None) or [], texts, starts):
                words = worse_mod.somebody_trapped(text)
                if not words or self.clock() - start > worse_mod.FRESH_S or (fixed and start <= fixed["at"]) \
                        or worse_mod.assess(text) or worse_mod.elsewhere(text, call) \
                        or call["status"] not in worse_mod.OPEN or self.store.notice(iid) \
                        or worse_mod.said_trapped(self.store, call, str(page)):
                    continue
                now = self.clock()
                with self.store.tx() as db:
                    if not self.sources._has_feed(iid):
                        worse_mod.seen(db, iid, {f"{worse_mod.SOMEONE}:{page}": words}, now)
                        continue
                    # (before ". Page says <address>")
                    if db.execute("UPDATE incident_worse SET label = CASE instr(label, '. Page says ') WHEN 0 THEN label || "
                                  "', ' || ? ELSE substr(label, 1, instr(label, '. Page says ') - 1) || ', ' || ? || "
                                  "substr(label, instr(label, '. Page says ')) END WHERE incident_id = ? AND told = 1 AND "
                                  "rowid > ?", (words, words, iid, last)).rowcount == 0:
                        what = self._with_call(iid, words)
                        step = worse_mod.UPGRADE + str(page)
                        worse_mod.record(self.store, db, call, {step: f"Update: {what[0].upper()}{what[1:]}"}, now,
                                         "radio", "Paging", (call["type"], call["subtype"]))
                        if card is not None:
                            db.execute("UPDATE incident_worse SET src = ? WHERE incident_id = ? AND step = ?",
                                       (card, iid, step))
                    worse_mod.seen(db, iid, {worse_mod.SOMEONE: words}, now, src=card)
                    worse_mod.page_said(db, iid, str(inc.id), now)
        except FencedWrite:
            raise
        except Exception as e:  # noqa: BLE001 - the page stands whatever this does
            self.log(f"CAD: trapped page: {type(e).__name__}")

    def _open_rigs(self, iid: int) -> set[int]:
        return {r["unit_id"] for r in self.store.q(
            "SELECT unit_id FROM assignments WHERE incident_id = ? AND cleared_at IS NULL", (iid,))}

    def _page_again(self, iid: int, inc, f: dict, card: int) -> None:
        """A page put on a call by its place (#1665): it sounds "Update", or "Upgrade" when it says more is wanted or
        something worse (worse.py: the title says that, the type follows). Another kind of call is named beside the
        call's. Within the first minutes of the county's report, one that says nothing new (no rig, address, type or full
        department) is silent: the first alert said it."""
        try:
            page, text = str(inc.pages[-1]), str(inc.page_text[-1])
            start = (list(getattr(inc, "page_starts", None) or []) or [inc.opened])[-1]
            if self.clock() - start > worse_mod.FRESH_S:      # heard late: on the call, and no news
                worse_mod.upgrade_seen(self.store, page, iid)
                return
            full = scope_mod.said_full(text, [*(inc.tone_departments or []), *(inc.departments or [])])
            says, kind = self.sources.says(iid, self._page_seen(inc)), self._page_type(iid, f)
            other, cur = self._other_kind(iid, inc, f), self.store.incident(iid)
            worse = worse_mod.newly(self.store, cur, worse_mod.word_steps(text, cur["type"], cur["subtype"]),
                                    cur["type"], "radio")
            first = self.store.one("SELECT MIN(first_seen) AS t FROM source_reports WHERE incident_id = ? AND source != ?",
                                   (iid, PAGING))["t"]
            ours = self.auto._ours()
            named = {u["id"] for n in inc.units if (u := ours.get(unit_key(n)))}
            if first and start - first <= SAME_CALL_S and not (says or kind or worse
                                                               or named - self._open_rigs(iid) or full and not self._said_full(iid)):
                worse_mod.upgrade_seen(self.store, page, iid)     # nothing the first alert didn't say
                return
            what = self._with_call(iid, other or kind) if (other or kind) and not worse else ""
            worse_mod.upgraded(self, iid, page, text, what, card, head="Upgrade" if full else "Update", always=True,
                               note=f"Page says {says}" if says else "", say_worse=True, monitor=str(inc.id))
        except FencedWrite:
            raise
        except Exception as e:  # noqa: BLE001 - the page stands whatever this does
            self.log(f"CAD: later page: {type(e).__name__}")

    def _going_with(self, r: dict, d: dict, was: int, held: dict) -> list[int]:
        """The rigs that leave with a page split off: those it brought, and those responding since it aired that said
        its place on the radio, where that is not the old call's address too."""
        out = list(json.loads(r["rigs"]))
        place = self.sources.says(was, self.sources.later_page(r["at"], d["said"], {})).lower().split()[:2]
        if not place:
            return out
        for uid, x in held.items():
            if uid not in out and x["enroute_at"] and x["enroute_at"] >= r["at"] and any(
                    x["name"] in t["rig"].split(",") and set(place) <= set(re.findall(r"[a-z0-9]+", t["text"].lower()))
                    for t in self.store.q("SELECT rig, text FROM radio_traffic WHERE start >= ?", (r["at"],))):
                out.append(uid)
        return out

    def _page_seen(self, inc):
        """The monitor incident's latest page, as laterpage judges one."""
        heard = (inc.location or "").title()
        starts = list(getattr(inc, "page_starts", None) or []) or [inc.opened]
        return self.sources.later_page(starts[-1], heard, {"words": inc.page_text, "units": inc.units})

    def _page_type(self, iid: int, f: dict) -> str:
        """What the page said the call is, in the type lists' words, when that is not the call's type; else ""."""
        typ, sub = f.get("type") or "", f.get("subtype") or ""
        cur = self.store.incident(iid)
        if not typ or (typ == cur["type"] and sub in ("", cur["subtype"])):
            return ""
        names = [self.lists.name("event_types", typ), *([self.lists.name("event_subtypes", sub)] if sub else [])]
        return " · ".join(dict.fromkeys(names))

    def _other_kind(self, iid: int, inc, f: dict) -> str:
        """What the page says the call is, when that is another kind of call than the open one (no family in common):
        the type lists' words, else the page reader's; "" for the same kind, or when the page's can't be read."""
        typ, heard = f.get("type") or "", inc.incident_type or ""
        cur = self.store.incident(iid)
        words = self._page_type(iid, f) if typ else heard if heard != "Unknown" else ""
        mine = pagematch.families(typ, f.get("subtype") or "") if typ else {"ems"} if heard == "EMS assist" else set()
        names = {self.lists.name(t, c).casefold() for t, c in (("event_types", cur["type"]),
                                                                ("event_subtypes", cur["subtype"])) if c}
        if mine & pagematch.families(cur["type"], cur["subtype"]) or words.casefold() in names:
            return ""
        return words

    def _with_call(self, iid: int, words: str) -> str:
        """"Brush fire (Alarm · Commercial)": what a page says, and the call it is said on."""
        cur = self.store.incident(iid)
        names = [self.lists.name(t, c) for t, c in (("event_types", cur["type"]), ("event_subtypes", cur["subtype"]))
                 if c]
        call = " · ".join(dict.fromkeys(names))
        return f"{words} ({call})" if call and call != words else words

    def _said_full(self, iid: int) -> bool:
        """The county dispatched the full department, or a page on the call has said it outright (a page naming no rigs
        is not one saying it)."""
        for x in self.store.q("SELECT data FROM source_reports WHERE incident_id = ? AND source != ? AND merged_into = ''",
                              (iid, PAGING)):
            d = json.loads(x["data"] or "{}")
            got = scope_mod.from_units(d.get("units") or [], self.sources.department_units(),
                                       self.scope._placeholder_dept, d.get("comments") or [])
            if got and got[0] == scope_mod.FULL:
                return True
        return any(scope_mod.said_full(e["text"]) for e in self.store.q(
            "SELECT text FROM events WHERE incident_id = ? AND kind = 'tones'", (iid,)))

    def _page_news(self, iid: int, inc, f: dict, before: set[int], full: bool, began: float) -> None:
        """A page an older rule put on a county call that brings news (a rig of ours the call didn't have, the full
        department, another address): it sounds "Update" (#1665), naming another kind of call beside the call's. A worse
        kind sounds by itself (_page_worse). before,
        full: the call's rigs, and whether a page had said full department. began: when this ran (what sounded since is
        this page's)."""
        try:
            if self.auto.mode() != "60control" or not self.sources._has_feed(iid):
                return
            page, text = str(inc.pages[-1]), str(inc.page_text[-1])
            starts = list(getattr(inc, "page_starts", None) or []) or [inc.opened]
            if worse_mod.upgrade_read(self.store, page) or self.clock() - starts[-1] > worse_mod.FRESH_S:
                return
            says = self.sources.says(iid, self._page_seen(inc))
            if says and self.store.one("SELECT 1 AS x FROM events WHERE incident_id = ? AND text = ?",
                                       (iid, f"Page says {says}")):
                says = ""                                  # said already
            elif says and not self.sources.other_number(iid, self._page_seen(inc)):
                # the older rules took this street for the call's (misheard): shown, no second sound for it alone
                with self.store.tx() as db:
                    self.store._event(db, iid, "tones", f"Page says {says}", "Paging", at=self.clock())
                says = ""
            if not says:
                ours = {u["id"] for u in self.auto._ours().values()}
                said = scope_mod.said_full(text, [*(inc.tone_departments or []), *(inc.departments or [])])
                news = not full and (self._open_rigs(iid) - before & ours or said)
                if not news or self.store.one(
                        "SELECT 1 AS x FROM incident_worse WHERE incident_id = ? AND told = 1 AND at >= ?", (iid, began)):
                    return
            other = self._other_kind(iid, inc, f)          # (no news by itself: it words the alert there is)
            what = self._with_call(iid, other) if other else self._page_type(iid, f)
            worse_mod.upgraded(self, iid, page, text, what, None, head="Update", always=True,
                               note=f"Page says {says}" if says else "", monitor=str(inc.id))
        except FencedWrite:
            raise
        except Exception as e:  # noqa: BLE001 - the page stands whatever this does
            self.log(f"CAD: page news: {type(e).__name__}")

    def _split_joined(self, iid: int) -> None:
        """A county event that turns out to be the own event of a page put on another call (#1665): the page and the
        rigs it brought move to it. It sounds as the new call it is. 60 Control dispatching only."""
        if self.auto.mode() != "60control":
            return
        for r in self.sources.own_events(iid):
            card, was, d, moved = r["card_id"], r["into_id"], json.loads(r["page"]), []
            app = getattr(self, "responders", None)
            named = app.named_rigs(was, r["at"]) if app is not None else set()
            self.sources.split_join(card, was, iid,
                                    lambda db: moved.extend(self._move_rigs(db, r, d, was, iid, named)))
            if moved:
                self.store._unassigned(was)
                try:
                    if self.store.on_assigned is not None:
                        self.store.on_assigned(iid, [n for _, n in moved])
                except Exception as e:  # noqa: BLE001 - the move stands whatever a listener does
                    self.log(f"CAD: page split: {type(e).__name__}")
            self.auto.on_page(iid, d["units"], r["at"], named=True)
            if moved:                                   # after the new call's alert: it comes first
                try:
                    if app is not None:
                        app.rigs_moved(was, iid, [u for u, _ in moved])
                except Exception as e:  # noqa: BLE001 - the split is made: never undone for the answers
                    self.log(f"CAD: page split: answers: {type(e).__name__}")

    def _copy_marks(self, db, old: int, new: int, to: int) -> None:
        """What is kept about an assignment, copied to the split's new one: the old call's row keeps its own, or it
        would read as a run of a rig that perhaps never went."""
        there = {t[0] for t in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for table in ("full_rigs", "hand_rigs", "app_units", "app_firmed", "app_left", "auto_talking", "auto_onscene"):
            if table not in there:                              # (#1672's, not on every build)
                continue
            columns = [c[1] for c in db.execute(f"PRAGMA table_info({table})")]
            kept = [c for c in columns if c not in ("assignment_id", "incident_id")]
            moved = {"assignment_id": new, **({"incident_id": to} if "incident_id" in columns else {})}
            db.execute(f"INSERT OR REPLACE INTO {table} ({', '.join([*moved, *kept])}) SELECT "
                       f"{', '.join(['?'] * len(moved) + kept)} FROM {table} WHERE assignment_id = ?"
                       # (a radio question still open (no step) stays behind, closed with the old row: talking.py)
                       + (" AND step_id IS NOT NULL" if "step_id" in columns else ""), (*moved.values(), old))

    def _move_rigs(self, db, r: dict, d: dict, was: int, to: int, named: set[int]) -> list[tuple[int, str]]:
        """The split's rigs, moved inside the split's transaction, never off the old call without being on the new one:
        as a person's move (the old assignment closed, a new one: whoever is in the rig follows), with its times. An app
        tap or a status the radio set answered the page, so it goes too. Only the console's hand (a status, putting it
        on), an app answer naming the old call from before the page (named), or the county listing it there keeps a
        rig on the old call. -> (unit id, name) of those moved."""
        held = {x["unit_id"]: x for x in self.store.q(
            "SELECT a.*, u.name FROM assignments a JOIN units u ON u.id = a.unit_id WHERE a.incident_id = ? AND "
            "a.cleared_at IS NULL", (was,))}
        ours, listed = self.auto._ours(), set(named)
        for x in self.store.q("SELECT data FROM source_reports WHERE incident_id = ? AND source != ? AND merged_into = ''",
                              (was, PAGING)):
            listed |= {u["id"] for n in json.loads(x["data"] or "{}").get("units") or ()
                       if (u := ours.get(unit_key(n)))}
        now, out = self.clock(), []
        for uid in self._going_with(r, d, was, held):
            x = held.get(uid)
            if x is None or uid in listed or any(
                    not (h["operator"] or "").endswith(("· auto", *APP_OPS)) and h["operator"] != "Paging"
                    for h in self.store.q("SELECT operator FROM unit_history WHERE unit_id = ? AND at >= ?",
                                          (uid, r["at"]))):
                continue
            there = db.execute("SELECT 1 FROM assignments WHERE incident_id = ? AND unit_id = ? AND cleared_at IS NULL",
                               (to, uid)).fetchone()               # (a placeholder is on several)
            db.execute("UPDATE assignments SET cleared_at = ?, enroute_at = NULL, onscene_at = NULL WHERE id = ?",
                       (now, x["id"]))
            if not there:
                new = db.execute("INSERT INTO assignments (incident_id, unit_id, dispatched_at, enroute_at, onscene_at, "
                                 "assigned_at) VALUES (?, ?, ?, ?, ?, ?)",
                                 (to, uid, x["dispatched_at"], x["enroute_at"], x["onscene_at"], now)).lastrowid
                self._copy_marks(db, x["id"], new, to)
                if self.lists.response(x["name"]) != "agency":
                    db.execute("INSERT OR IGNORE INTO incident_worked (incident_id) VALUES (?)", (to,))
            self.store._event(db, was, "status", f"{x['name']} reassigned to another event", "Paging · auto", uid, now)
            self.store._event(db, to, "status", f"{x['name']} moved here with its page", "Paging · auto", uid, now)
            if not self.lists.placeholder(x["name"]):
                self.store.note_move(db, uid, was, to, now)
            out.append((uid, x["name"]))
        if out:
            self.store._staffed(db, to, "Paging · auto", now)
        return out

    def _from_monitor(self, inc, notes: list[str]) -> dict | None:
        """A monitor incident (60 Control page) for one of our departments -> a queued CAD event,
        once per monitor incident. A repeat of the page fills in what the first reading missed
        while it is still queued; nothing changes once a person has accepted it."""
        if not self._ours(inc):
            return None
        ref = f"monitor:{inc.id}"
        geo = inc.geo or {}
        heard = (inc.location or "").title()
        at = (inc.page_starts or [inc.opened])[0]
        for rig in self.scope.kind_rigs(inc):          # "your Rescue": the department's rig of that kind
            if rig not in inc.units:
                inc.units.append(rig)
        town = pageplace.said_town(inc, self.scope.roster())                # another town's call we are asked to: mutual aid
        if town:
            notes.append(f"Mutual aid: page names {town}")
            if geo.get("town") and geo["town"] != town:
                geo = dict(geo, confirmed=False)
        theirs = pageplace.other_page(self, inc, heard, town, at)
        if theirs is not None:
            geo, heard = self._adopt_place(theirs, geo, heard, notes)
        # A location the page's own words don't confirm (#176: no cross street fits, another town, two readings, a
        # sound-alike) is never placed: the card says "location unconfirmed" and offers the readings to pick.
        sure = bool(geo.get("label")) and geo.get("confirmed", True) is not False
        if sure:
            placed = ("address", "intersection", "landmark") + (("street",) if geo.get("confirmed") else ())   # a block
            address = geo.get("label") if geo.get("kind") in placed else heard
        else:
            address = heard or geo.get("label") or ""
        alts = [] if sure else [{k: a.get(k) for k in ("label", "lat", "lon", "town", "confidence", "why")}
                                for a in (geo.get("alts") or []) if a.get("label") and a.get("lat") is not None][:4]
        towns = self._page_towns(inc)
        if town:
            towns = (town, *towns)
        snap = self._snap_heard(heard, towns) if heard and not sure else None
        if snap is not None:                           # a misheard street: the map's spelling shown, its point a reading to
            if snap.get("alt") and not any(a["label"] == snap["alt"]["label"] for a in alts):   # pick; matched as heard
                alts = [snap["alt"], *alts][:4]
        if town and heard and town.lower() not in heard.lower():
            heard = f"{heard}, {town}"                 # its own town, never ours
            if not sure:
                address = heard
        cross = (inc.cross_street or "").title()
        if sure and geo.get("checked") == "all" and len(geo.get("crosses") or []) >= 2:
            cross = " and ".join(geo["crosses"][:2])          # as the map names them: "Clinton St and W William St"
        lines = []
        for pid_text, start in zip(inc.page_text, inc.page_starts or [inc.opened] * len(inc.page_text)):
            lines.append(f"60 Control page {datetime.fromtimestamp(start, TZ):%H:%M}: {pid_text}")
        facts = [f"type heard: {inc.incident_type}"]
        if inc.code:
            facts.append(f"code {inc.code}")
        if inc.units:
            facts.append(f"units named on the page: {', '.join(inc.units)}")
        if heard:
            if sure:
                checked = {"all": "cross streets " + " and ".join(geo.get("crosses") or []),
                           "partial": f"only {', '.join(geo.get('crosses') or [])} of the cross streets"}.get(geo.get("checked"), "")
                where = f" (map: {geo['label']}, {geo.get('confidence', 0):.2f}" + (f", {checked}" if checked else "") + ")"
            elif geo.get("label"):
                where = (f" (location unconfirmed: {geo.get('why') or 'not sure'}; best reading {geo['label']}, "
                         f"{geo.get('confidence', 0):.2f}: pick on the card)")
            else:
                where = " (not found on the map)"
            if snap is not None:
                where += f"; the map's street: {snap['address']}"
            facts.append(f"location as heard: {heard}{where}")
        if inc.time_out:
            facts.append(f"county time out {inc.time_out}")
        remarks = "\n".join(lines + ["; ".join(facts)])[:4000]
        typ, sub, note = runcards.from_page(inc.incident_type, inc.category, " ".join(inc.page_text))
        try:
            self.lists.check_type(typ, sub, required=False)
        except ValueError:
            try:                                       # the type fits, the subtype not (the map changed): keep the type
                self.lists.check_type(typ, required=False)
                sub, note = "", note or f"subtype heard as {sub}, not one for {self.lists.type_label(typ)}: pick the subtype"
            except ValueError:                         # a data file without that code: leave it to the operator
                typ, sub, note = "", "", note or f"type heard: {inc.incident_type}"
        if town:                                       # a mark, not the type: the county's type is matched against it
            note = f"mutual aid: {town}" + (f"; {note}" if note else "")
            facts.append(f"mutual aid: {town}")
            remarks = "\n".join(lines + ["; ".join(facts)])[:4000]
        if typ and not sub:                            # "... for a sprinkler": the one subtype of the type it names
            named = self.lists.subtypes_named(typ, self._page_words(inc, heard, cross, geo.get("label") or ""))
            if len(named) == 1:
                sub, note = named[0], f"mutual aid: {town}" if town else ""
        raw = (address or "")[:200]                    # matched as it is (sources.match_address); stored normalised
        f = {"type": typ, "subtype": sub, "type_note": note, "address": self._page_address(raw, geo if sure else {}, towns),
             "address_raw": raw, "unit": addrunit.split_trailing(raw)[1],    # (an obvious one, beside the heard words: kept)
             "cross_street": cross[:200], "remarks": remarks,
             "lat": geo.get("lat") if sure else None, "lon": geo.get("lon") if sure else None,
             "geo_label": (geo.get("label") or "")[:200] if sure else "", "geo_alts": json.dumps(alts) if alts else ""}
        q = getattr(inc, "qualifier", "") or ""        # where at it, as heard ("across from"): an active one of the list
        if q and f["address"] and q in self.lists.qualifier_phrases().values():
            f["location_qualifier"] = q
        if typ == airport.TYPE:                        # the tower's facts as the page says them (#105)
            f.update(airport.fields(" ".join(inc.page_text)))
        old = self.store.by_source_ref(ref)
        got = self.sources.paging_incident(str(inc.id))
        byid = False
        if old is None and got is None:                # this very page is on an incident already (its monitor incident is
            got = self.sources.page_incident(getattr(inc, "pages", []))     # gone: a restart, a failover, an hour on)
            byid = got is not None
        if got and (old is None or (old["status"] == "dismissed" and got != old["id"])):
            old = self.store.incident(got)             # attached to an incident a higher tier made (#297), or moved there
                                                       # from its own card (#365: rematch_page)
        if old is None:
            # The paging decoder is the backup (#297, sizeup/cad/sources.py): it attaches to the incident a feed has
            # for it, else makes its own at once (never held), noted "possibly the same as" a near one it may not join.
            data = {"f": f, "ref": ref, "pages": list(getattr(inc, "pages", []) or []), "type_heard": inc.incident_type,
                    "towns": list(towns), "lines": lines, **self._upgrade_data(inc)}
            late = self._page_late(inc)
            owed = self._upgrades_owed(inc)
            with self.sources._lock:                      # (a card put on its call at once: never seen as a new call)
                how, got = self.sources.page(str(inc.id), at, f["address_raw"] or heard, list(inc.units or []), data)
                if how in (upgrade_mod.UPGRADE, upgrade_mod.NEWS, "later"):
                    card = self._create_from_page(data, late)
                    self.sources.created_by_page(str(inc.id), card, [])
                    self._join_upgrade(how, got, card, inc, f, lines, at, owed)
                    return self.store.incident(got)
            if how == "attached":
                if self._page_finished_on(got, inc, lines):   # a finished call: its line and clip only
                    return self.store.incident(got)
                before, full, began = self._open_rigs(got), self._said_full(got), self.clock()
                self._page_enrich(got, inc, f, lines)         # its scope too (#370)
                self.auto.on_page(got, list(inc.units or []), at)   # 60 Control mode: "paged", its units (#311, #365)
                self._page_news(got, inc, f, before, full, began)
                return self.store.incident(got)
            if (typ, sub) == (airport.TYPE, "ALERT-1"):  # an HPN Alert 1 is a standby pre-alert, never an incident (#369)
                if late is not None:                       # ... and an old one is no news: in Radio only
                    self.log("CAD: Alert 1 page: heard while the station was cut off: no pre-alert")
                    return None
                try:
                    self.airport_watch.standby("60 Control page", str(inc.id), " ".join(inc.page_text)[:400], at)
                except Exception as e:  # noqa: BLE001 - the monitor goes on
                    self.log(f"CAD: Alert 1 page: {errkind(e)}")
                return None
            iid = self._create_from_page(data, late)
            # another address than a recent card's (closed too), not clearly another call (IncidentStore.on_page): noted on both
            near = self.page_card(inc.near, []) if getattr(inc, "near", "") else None
            if near and near["status"] in ("queued", "pending", "active", "closed") and all(x["id"] != near["id"] for x in got):
                got = [*got, near]
            self.sources.created_by_page(str(inc.id), iid, got)
            self._page_scope(iid, inc)
            return self.store.incident(iid)
        self.comms.link_pages(old["id"], getattr(inc, "pages", []))  # a repeat of the page: on it too, accepted or not
        if old["source_ref"] == ref and old["status"] == "queued" and not self.sources._has_feed(old["id"]):
            # its own card, made from less than it says now (the tones half, a first reading): matched again (#365)
            data = {"f": f, "ref": ref, "pages": list(getattr(inc, "pages", []) or []), "type_heard": inc.incident_type,
                    "towns": list(towns), "lines": lines, **self._upgrade_data(inc)}
            owed = self._upgrades_owed(inc)
            with self.sources._lock:
                how, got = self.sources.rematch_page(str(inc.id), old["id"], at, f["address_raw"] or heard,
                                                     list(inc.units or []), data)
                if how in (upgrade_mod.UPGRADE, upgrade_mod.NEWS, "later"):
                    self._join_upgrade(how, got, old["id"], inc, f, lines, at, owed)
                    return self.store.incident(got)
            if how == "attached":
                if self._page_finished_on(got, inc, lines):
                    return self.store.incident(got)
                before, full, began = self._open_rigs(got), self._said_full(got), self.clock()
                self._page_enrich(got, inc, f, lines)     # its scope too (#370)
                self.auto.on_page(got, list(inc.units or []), at)
                self._page_news(got, inc, f, before, full, began)
                return self.store.incident(got)
        if self._page_finished_on(old["id"], inc, lines):   # a finished call: its line and clip only, nothing else moves
            return self.store.incident(old["id"])
        if self.sources._has_feed(old["id"]) or self.sources.joined_onto(ref, old["id"]):   # a feed's incident: the repeat enriches it (#365), its scope (#370)
            before, full, began = self._open_rigs(old["id"]), self._said_full(old["id"]), self.clock()
            self._page_enrich(old["id"], inc, f, lines)
            self.auto.on_page(old["id"], list(inc.units or []), at)
            self._page_news(old["id"], inc, f, before, full, began)
        else:
            self._page_scope(old["id"], inc)
            self._page_worse(old["id"], inc, f)        # (before the repeat's words go on the card)
            old = self.store.incident(old["id"])
        if old["status"] == "queued" and old["source_ref"] != ref:   # read again under a new monitor id (a restart): the
            self.sources.reheard(old["id"], {"f": f, "lines": lines}, f["address_raw"] or heard)   # new words count too
        if byid and old["source_ref"] != ref:          # the same page again, on the card an earlier reading made: as it is
            return old
        if old["status"] != "queued" or self.sources.joined_onto(ref, old["id"]):
            return old                                 # (a page put on a page's card changes none of its fields)
        auth = self.sources.authority(old["id"])
        if auth is not None and auth < PAGING_RANK:    # a feed's fields rule it: the page's repeat changes nothing
            return old
        # the page's other reading was chosen (sizeup/pagepick.py): its own card, still as the page made it, takes its
        # confirmed place
        corrected = bool(getattr(inc, "picked", False) and sure and old["source_ref"] == ref
                         and not self.sources._touched_page(old["id"], ref))
        fill = {k: v for k, v in f.items() if k == "remarks" or
                (k not in ("type", "subtype", "type_note", "geo_alts") and v not in (None, "") and old[k] in (None, ""))}
        if "address" not in fill:                      # the text an address came from goes only with that address
            fill.pop("address_raw", None)
            fill.pop("location_qualifier", None)       # ... and where at it (as heard with it)
            fill.pop("unit", None)                     # ... and its apartment
        if corrected and f["address"] != old["address"]:    # the wrong reading's apartment goes with its address
            fill["unit"] = f["unit"]
        if corrected or (old["geo_alts"] and sure and old["lat"] is None):   # the repeat confirmed it (#176)
            fill.update(address=f["address"], address_raw=f["address_raw"], cross_street=f["cross_street"], lat=f["lat"], lon=f["lon"],
                        location_qualifier=f.get("location_qualifier", ""),
                        geo_label=f["geo_label"], geo_alts="")
        elif old["geo_alts"] and alts and old["lat"] is None:     # still unconfirmed: the readings as they stand now
            fill["geo_alts"] = f["geo_alts"]
        if not old["type"] and typ and not self._page_elsewhere(inc, old):      # the repeat said what it is
            fill.update(type=typ, subtype=sub, type_note=note)
        kept = [a for a in _readings(old["geo_alts"]) if a.get("second")]    # "Also heard" outlives the page's repeats
        if kept and ("geo_alts" in fill or "address" in fill or "lat" in fill):
            now = fill.get("address") or old["address"]
            kept = [a for a in kept if not (now and _shows(now, a["label"]))]
            fill["geo_alts"] = json.dumps(json.loads(fill.get("geo_alts") or "[]") + kept) if kept \
                or fill.get("geo_alts") else ""
        return self.store.update_incident(old["id"], fill, log=False, announce=False, unheard=True)

    def _page_also(self, iid: int, inc, notes: list[str]) -> None:
        """The other addresses the pages joined into this monitor incident said (Incident.also): each kept visible on
        the card, as a second reading is; where the card takes none (a feed's, a person's location, two already), a
        timeline line says it."""
        for a in getattr(inc, "also", []) or []:
            g = a.get("geo") or {}
            sure = bool(g.get("label")) and g.get("confirmed", True) is not False
            road = highway(a["location"])                       # (a highway position is written its one way)
            label = g["label"] if sure else road.shown() if road else \
                self._page_address(a["location"].title(), {}, self._page_towns(inc))
            alt = {"label": label, "lat": g.get("lat") if sure else None, "lon": g.get("lon") if sure else None,
                   "town": g.get("town", "") if sure else "", "why": "the other reading",
                   "kept": True}            # said by a joined page: no doubt about a confirmed place (streetnotices)
            card = self.store.incident(iid)
            if self.page_other_address(card, alt, a["location"]):
                continue
            shown = [match_address(card), card.get("address"), card.get("geo_label"),
                     *(x.get("label") for x in _readings(card.get("geo_alts")))]
            if not any(_shows(x, n) for x in shown for n in (label, a["location"])):
                notes.append(f"Also heard on a page: {label}")

    def page_card(self, monitor_id: str, pages) -> dict | None:
        """The event a monitor incident's page is on (from_monitor's ways of finding it), None for none."""
        old = self.store.by_source_ref(f"monitor:{monitor_id}")
        got = self.sources.paging_incident(str(monitor_id))
        if got is None and old is None:
            got = self.sources.page_incident(pages)
        if got and (old is None or (old["status"] == "dismissed" and got != old["id"])):
            old = self.store.incident(got)
        return old

    def page_card_fixed(self, card: dict) -> bool:
        """Its address is never changed by a second reading: accepted or later, a feed's, or worked on by anyone."""
        return (card["status"] != "queued" or self.sources._has_feed(card["id"])
                or "location" in self.sources.manual(card["id"])
                or (str(card["source_ref"] or "").startswith("monitor:")
                    and self.sources._touched_page(card["id"], card["source_ref"])))

    def page_other_address(self, card: dict, alt: dict, heard: str = "") -> bool:
        """A reading of its page named another place than the card shows: offered on it (geo_alts, "second": True)
        beside the address it keeps, two at most; lat None: not on the map. heard: the reading's own words. Never on
        a finished one, a feed's, or one whose location a person set."""
        if (card["status"] not in ("queued", "pending", "active") or self.sources._has_feed(card["id"])
                or "location" in self.sources.manual(card["id"])):
            return False
        have = _readings(card.get("geo_alts"))
        seconds = [a for a in have if a.get("second")]
        shown = [match_address(card), card.get("address"), card.get("geo_label"),
                 *(a.get("label") for a in seconds)]
        if any(_shows(x, n) for x in shown for n in (alt["label"], heard)):
            return False
        if len(seconds) >= 2:                     # no room beside the card: a timeline line, once per address
            line = f"Also heard on a page: {alt['label']}"
            with self.store.tx() as db:
                if not db.execute("SELECT 1 FROM events WHERE incident_id = ? AND text = ?", (card["id"], line)).fetchone():
                    self.store._event(db, card["id"], "tones", line, "Paging", at=self.clock())
            return False
        have = [a for a in have if not a.get("second")][:4] + seconds + [dict(alt, second=True)]
        self.store.update_incident(card["id"], {"geo_alts": json.dumps(have)}, operator="Paging", log=False)
        said = alt["label"] + ("" if alt.get("lat") is not None else " (not on the map)")
        with self.store.tx() as db:
            self.store._event(db, card["id"], "tones", f"Second reading heard: {said}", "Paging", at=self.clock())
        return True

    def _page_finished_on(self, iid: int, inc, lines: list[str]) -> bool:
        """A page on an incident already closed or dismissed (it aired before the call ended, processed after: an outage's
        backfill, a re-transcription): its transcript lines on the timeline, once each, and nothing else. It never
        reopens it, dispatches units (AutoDispatch.on_page), changes a status or a field, or says anything. True when
        the incident is finished."""
        cur = self.store.incident(iid)
        if cur["status"] not in ("closed", "dismissed") or not self.sources._has_feed(iid):
            return False
        self.comms.link_pages(iid, getattr(inc, "pages", []))
        have = {e["text"] for e in self.store.q("SELECT text FROM events WHERE incident_id = ? AND kind = 'tones'", (iid,))}
        new = [x for x in dict.fromkeys(str(x)[:2000] for x in lines) if x not in have]
        if new:
            with self.store.tx() as db:
                for x in new:
                    self.store._event(db, iid, "tones", x, "Paging", at=self.clock())
        return True

    def _page_address(self, raw: str, geo: dict, towns: tuple[str, ...]) -> str:
        """A page's location as the incident stores it (sources.normal_location): the town it names, else the map's
        reading's when it is sure of one. An unconfirmed location (#176) gets no town it doesn't name: never a street
        list's guess (and lists.event_town reads only the heard words, address_raw)."""
        from sizeup.cad.sources import checked_location, normal_location
        self.sources._towns()
        return checked_location(raw, normal_location(raw, geo_label=str(geo.get("label") or ""), within=towns,
                                                     guess=bool(geo.get("label"))))

    @staticmethod
    def _page_towns(inc) -> tuple[str, ...]:
        """The towns a page's tones name; our tones: the whole district (sizeup/geo/pagegeo.py's rule). Its implied
        town when it names none (Sources: a misheard street)."""
        from sizeup.geo.pagegeo import DISTRICT, home_towns
        towns = home_towns([*(getattr(inc, "tone_departments", None) or []), *(getattr(inc, "departments", None) or [])])
        if set(towns) & set(DISTRICT):
            towns = (*towns, *(t for t in DISTRICT if t not in towns))
        return tuple(towns)

    def _snap_heard(self, heard: str, towns: tuple[str, ...]) -> dict | None:
        """A page's heard location whose street the map spells otherwise ("220 Samplewerth Place"): {"address": with the
        gazetteer's street in the page's towns ("220 Sampleworth Pl, Rye Brook"), "alt": its map point as a reading to
        pick, when the gazetteer places it in one of those towns}; None unless exactly one known street is near it
        (sources.snapped). Shown only: the card keeps the heard location (matching uses it), never a pin by itself
        (#176: unconfirmed stays unconfirmed)."""
        from sizeup.cad.sources import snapped
        self.sources._towns()
        fixed = snapped(heard, towns) if towns else ""
        if not fixed:
            return None
        out: dict = {"address": fixed[:200]}
        try:
            m = next(iter(self._ranked(fixed)), None)
        except Exception:  # noqa: BLE001 - no reading: the spelling alone
            m = None
        if m and m.get("lat") is not None and m.get("confidence", 0) >= 0.6 and m.get("town") in towns:
            out["alt"] = {"label": m["label"], "lat": m["lat"], "lon": m["lon"], "town": m["town"],
                          "confidence": m["confidence"], "why": "the street as the map spells it"}
        return out

    def _page_swept(self, card: dict, iid: int, rec: dict) -> None:
        """A page's card a feed's event took (Sources._sweep_pages): as a page that joined it (_page_enrich): its
        transcript lines on the timeline (kind "tones", once each), its cross streets when the incident has none and no
        person set its location, and in 60 Control mode its units (AutoDispatch.on_page). Its scope moved already
        (Scope.move)."""
        lines = [str(x)[:2000] for x in rec.get("lines") or []] or [
            x for x in (card.get("remarks") or "").splitlines() if x.startswith("60 Control page ")]
        cur = self.store.incident(iid)
        # a card made after the call: the call turned worse by it, and its own alert said so: the type follows, silently
        # (a card from before the call: the county's type stands, as when the county's report attaches to it)
        if card.get("created_at", 0) > cur["created_at"]:
            try:
                worse_mod.follow_card(self, cur, card, lines)
            except (CadError, ValueError) as e:
                self.log(f"CAD: worse: {type(e).__name__}")
        cur = self.store.incident(iid)
        have = {e["text"] for e in self.store.q("SELECT text FROM events WHERE incident_id = ? AND kind = 'tones'", (iid,))}
        new = [x for x in dict.fromkeys(lines) if x not in have]
        urgent = card.get("emergency") and not cur["emergency"]
        if new or urgent:
            with self.store.tx() as db:
                for x in new:
                    self.store._event(db, iid, "tones", x, "Paging", at=self.clock())
                if urgent:
                    late = self.store.made_late(card)
                    self.store.page_emergency(db, iid, card.get("type") or "", card.get("subtype") or "",
                                              card["created_at"] if late else self.clock(), late=late)     # (old: no sound)
        cross = (card.get("cross_street") or "").strip()
        if (cross and not (cur["cross_street"] or "").strip() and cur["status"] in ("queued", "pending", "active")
                and "location" not in self.sources.manual(iid)):
            try:
                self.store.update_incident(iid, {"cross_street": cross}, operator="Paging", log=False)
            except CadError:
                pass
        self.auto.on_page(iid, list(rec.get("units") or []), rec.get("at") or self.clock())

    @staticmethod
    def _page_elsewhere(inc, card: dict) -> bool:
        """The latest page is a stand-by or relocation one that doesn't say this call's address (cad/worse.py)."""
        return worse_mod.elsewhere((list(getattr(inc, "page_text", None) or []) or [""])[-1], card)

    def _page_worse(self, iid: int, inc, f: dict, card: int | None = None) -> None:
        """A page's words on an open call: announced when they make it worse (cad/worse.py)."""
        try:
            worse_mod.on_page(self, iid, inc, f, card=card)
        except FencedWrite:
            raise
        except Exception as e:  # noqa: BLE001 - the page stands whatever this does
            self.log(f"CAD: worse: {type(e).__name__}")

    def _page_scope(self, iid: int, inc, note: bool = True) -> tuple[str, bool]:
        """Full department or specific units, as the page says it (#370: the page's stands over a feed's): (the
        feed's label when it says otherwise ("units"), else ""; whether the page's reading is new there). note: that
        disagreement is a timeline line of its own."""
        try:
            return self.scope.on_page(iid, inc, note=note)
        except Exception as e:  # noqa: BLE001 - the page stands whatever this does
            self.log(f"CAD: dispatch scope: {type(e).__name__}")
            return "", True

    def _page_enrich(self, iid: int, inc, f: dict, lines: list[str]) -> None:
        """A page on an incident a feed has (#365): never a card of its own, it enriches that one. Its clip is on it
        (Sources._page_attached, comms.link_pages); on the timeline (kind "tones"), once each: its transcript lines
        ("60 Control page 14:31: ...") and one line for who it paged (#370, scope.page_line: "Page: all PCFD", "Page:
        PCFD · units Engine 60, Ladder 31", with " · feed: units" when the feed's label says otherwise). In 60
        Control mode AutoDispatch.on_page dispatches the units it named that are on our boards; in PCFD mode they stay
        that line for a person. Its cross streets fill the incident's when it has none and no person set its
        location. The feed's type and location stand: the page's are only noted (Sources._page_attached); a feed
        with no type of ours gets the page's until it says one."""
        self._page_worse(iid, inc, f)                  # before its lines are on the call
        cur = self.store.incident(iid)
        have = {e["text"] for e in self.store.q("SELECT text FROM events WHERE incident_id = ? AND kind = 'tones'", (iid,))}
        depts = list(dict.fromkeys([*(getattr(inc, "tone_departments", None) or []), *(getattr(inc, "departments", None) or [])]))
        feed, _ = self._page_scope(iid, inc, note=False)
        texts = [x[:2000] for x in lines]
        base = self.scope.line(iid) or scope_mod.page_line(depts, scope_mod.latest_units(inc, self.scope.roster()),
                                                           getattr(inc, "tone_departments", ()), inc.incident_type,
                                                           text=(list(inc.page_text or []) or [""])[-1])
        if base and not any(x == base or x.startswith(base + " · feed: ") for x in have):   # once per reading
            texts.append(base + (f" · feed: {feed}" if feed else ""))   # (feed: "" when that disagreement is said)
        new = [x for x in dict.fromkeys(texts) if x not in have]
        # as its own card would be: an emergency unless its type says otherwise
        urgent = not cur["emergency"] and self.lists.is_emergency(f.get("type") or "", f.get("subtype") or "")
        late = self._page_late(inc) if urgent else None
        if new or urgent:
            with self.store.tx() as db:
                for x in new:
                    self.store._event(db, iid, "tones", x, "Paging", at=self.clock())
                if urgent:
                    self.store.page_emergency(db, iid, f.get("type") or "", f.get("subtype") or "",
                                              late or self.clock(), late=late is not None)      # (old: no sound)
        cross = (f.get("cross_street") or "").strip()
        if (cross and not (cur["cross_street"] or "").strip() and cur["status"] in ("queued", "pending", "active")
                and "location" not in self.sources.manual(iid)):          # a person's location: theirs, cross too
            try:
                self.store.update_incident(iid, {"cross_street": cross}, operator="Paging", log=False)
            except CadError:
                pass
        # The feed is the primary and the page its backup: a feed that gave no type of ours leaves the page's in (and
        # its subtype under the same type), until the feed says one (Sources._apply). Never over a person's.
        typ, sub = f.get("type") or "", f.get("subtype") or ""
        fill = {}
        if typ and not cur["type"]:
            fill = {"type": typ, "subtype": sub, "type_note": f.get("type_note") or ""}
        elif typ and sub and typ == cur["type"] and not cur["subtype"]:
            fill = {"subtype": sub, "type_note": ""}
        elif typ == runcards.CO_TYPE and sub in runcards.CO_SUBTYPES and cur["type"] == "ALARM" and not cur["subtype"]:
            # a bare alarm and a CO page saying the place: its CO alarm subtype, as for one saying nothing of symptoms
            if premises := runcards.co_premises(" ".join(inc.page_text)):
                fill = {"subtype": premises, "type_note": ""}
        elif cur["type"] and not cur["subtype"] and (not typ or typ == cur["type"]):
            # the feed's type with no subtype, the page's words naming exactly one of that type's subtypes ("... for a
            # sprinkler" on a Service call); never another type's
            named = self.lists.subtypes_named(cur["type"], self._page_words(inc, f.get("address_raw") or "",
                                                                             f.get("cross_street") or "",
                                                                             f.get("geo_label") or "", cur))
            if len(named) == 1:
                fill = {"subtype": named[0], "type_note": ""}
        if fill and cur["status"] in ("queued", "pending", "active") and "type" not in self.sources.manual(iid) \
                and not self._page_elsewhere(inc, cur):
            try:
                self.store.update_incident(iid, fill, operator="Paging", log=False, by="radio", announce=False,
                                           unheard=True)
            except (CadError, ValueError):
                pass

    @staticmethod
    def _page_words(inc, *places) -> str:
        """A page's words for its type: each clause after "respond to", "for a(n)", "report of" (up to a comma, a
        number or "at", "on", "in" ...: never the department's name before it, nor the address after it), the words of
        its location left out too (the address and cross streets heard, the map's reading; an incident's): "Water St"
        never names a Water subtype."""
        from sizeup.dispatch import RESPOND
        drop = set()
        for p in places:
            for v in ((p.get("address"), p.get("address_raw"), p.get("cross_street")) if isinstance(p, dict) else (p,)):
                drop |= set(re.findall(r"[a-z0-9]+", str(v or "").lower()))
        words: list[str] = []
        for text in getattr(inc, "page_text", None) or []:
            t = str(text).lower()
            for m in RESPOND.finditer(t):
                clause = re.split(r"[,.;:]|\d|\b(?:at|on|in|near|across|between|cross|time)\b", t[m.end():], maxsplit=1)[0]
                words += re.findall(r"[a-z]+", clause)[:8]
        return " ".join(w for w in words if w not in drop)

    def _adopt_place(self, theirs: dict, geo: dict, heard: str, notes: list[str]) -> tuple[dict, str]:
        """Another town's page for the same place (pageplace.other_page): its number as ours, its map point when the
        gazetteer is sure of that address in that town. (geo, heard)."""
        address = f"{theirs['number']} {theirs['street'].title()}"
        said = f"{theirs['town']} page" if theirs["town"] else "another town's page"
        notes.append(f"Address {'agrees with' if theirs['agrees'] else 'from'} {said} "
                     f"{datetime.fromtimestamp(theirs['at'], TZ):%H:%M}: {address}")
        sure = bool(geo.get("label")) and geo.get("confirmed", True) is not False
        if sure and geo["label"].startswith(f"{theirs['number']} "):
            return geo, address
        if theirs["town"]:
            try:
                m = next(iter(self._ranked(f"{address}, {theirs['town']}")), None)
            except Exception:  # noqa: BLE001 - no reading: the address alone
                m = None
            if (m and m.get("lat") is not None and m.get("confidence", 0) >= 0.75 and m.get("town") == theirs["town"]
                    and str(m.get("label") or "").startswith(f"{theirs['number']} ")):
                return {"label": m["label"], "lat": m["lat"], "lon": m["lon"], "kind": "address", "town": m["town"],
                        "confidence": m["confidence"], "confirmed": True}, address
        return ({} if not theirs["agrees"] else geo), address

    def _page_late(self, inc) -> float | None:
        """When a page was heard, if that is over PAGE_LATE_S ago and the station was cut off then (#1594); else None: it
        alerts as any page. Not sure is None too: an old page that alerts is better than a new one that doesn't."""
        if self.heard_cut_off is None:
            return None
        try:
            now = self.clock()
            heard = self.heard_cut_off(float(max(inc.page_starts or [inc.opened])), now)       # (its newest page)
            return heard if heard is not None and PAGE_LATE_S < now - heard <= PAGE_LATE_MAX_S else None
        except Exception as e:  # noqa: BLE001 - never a reason to keep an alert back
            self.log(f"CAD: a page's age: {errkind(e)}")
            return None

    def _create_from_page(self, data: dict, late: float | None = None) -> int:
        """A page's queued event (from_monitor's fields). late: when it was heard, if that is long ago (_page_late): the
        card is dated then, so its alert is past its time, and it says so."""
        f, ref = data["f"], data["ref"]
        old = self.store.by_source_ref(ref)
        if old is not None:
            return old["id"]
        via = "60 CONTROL" if "60 CONTROL" in self.lists.received_codes else ""
        iid = self.store.create_incident(**f, received_via=via, source="60 Control page", source_ref=ref, status="queued",
                                         heard_at=late)
        if late is not None:
            now = self.clock()
            with self.store.tx() as db:
                self.store._event(db, iid, "tones", f"60 Control page heard {_hm(late)}, first seen {_dur(now - late)} later: "
                                  "no phone alert", "Paging", at=now)
        self.log(f"CAD: from 60 Control: event {iid} queued ({'a location' if f['address'] else 'no location'})")   # (never its
        # type or address: logs go to CloudWatch, and an EMS type is a medical detail)
        self.comms.link_pages(iid, data.get("pages") or [])   # its page plays from the event (#64)
        self._prealert_match(self.store.incident(iid))
        return iid

    def map_type(self, raw: str, label: str = "", source: str = "", county: str = "") -> tuple[str, str, str]:
        """An external feed's event type -> (TYPE, SUBTYPE, note) (sizeup/cad/feedtypes.py): the department's Feed types
        row for the feed's own code (county: the adapter's extra "county_type", else raw) first; else automatically
        (_map_auto). Our TYPE with no subtype and a SUB in the feed's code ("TYPE,SUB", or the county's "MAIN,SUB"
        beside our TYPE): the one subtype of that TYPE it names (Lists.match_subtype); none or two: no subtype, noted
        (feedtypes.miss_note), never another type's."""
        raw, county = (raw or "").strip(), " ".join(str(county or "").split())
        L = self.lists
        rows = self._feed_type_rows() if source else {}
        hit = feedtypes.lookup(rows, source, county or raw, L)
        if hit is not None and (hit[2] or hit[1]):
            return hit[0], hit[1], ""
        if hit is not None:
            typ, sub, note = hit[0], "", ""
        elif not raw:
            return "", "", ""
        else:
            typ, sub, note = self._map_auto(raw, label)
        said = feedtypes.split(raw)[1] or feedtypes.split(county)[1]
        if typ and not sub and said and L.subtypes_for(typ):
            got, hits = L.match_subtype(typ, said)
            if got:
                return typ, got, ""
            if not hits and hit is None:                 # the words read like a page's, under this same type only
                t2, s2, _ = self._map_words(raw if feedtypes.split(raw)[1] else county, label)
                if t2 == typ and s2:
                    return typ, s2, ""
            note = feedtypes.miss_note(label, said, L.name("event_types", typ), hits)
        return typ, sub, note

    def _feed_type_rows(self) -> dict:
        ed = getattr(self, "settings", None)
        try:
            return ed.section(feedtypes.SECTION) if ed is not None else {}
        except Exception:  # noqa: BLE001 - the automatic mapping goes on
            return {}

    def _map_auto(self, raw: str, label: str = "") -> tuple[str, str, str]:
        """One of our codes as it is ("STRU", "ALARM/COMM"), else our TYPE with a SUB it doesn't allow (the subtype left
        to map_type), else a type moved under another as a subtype (moved_type: "DRILL" once Drill is retired and a
        Drill subtype of Notification), else read like a page's type (runcards.from_page); one nobody maps leaves the
        type to the operator."""
        typ, _, sub = re.sub(r"\s*,\s*", "/", raw.upper(), count=1).partition("/")   # "TYPE,SUBTYPE" too (#365)
        try:
            self.lists.check_type(typ.strip(), sub.strip(), required=True)
            return typ.strip(), sub.strip(), ""
        except ValueError:
            pass
        if typ.strip() in self.lists.type_codes:          # our TYPE, a SUB of the feed's own: map_type matches it
            return typ.strip(), "", ""
        moved = self.moved_type(typ)
        if moved[0]:
            return moved[0], moved[1], f"type from {label or 'the feed'}: {raw}"[:200] if sub.strip() else ""
        return self._map_words(raw, label)

    def _map_words(self, raw: str, label: str = "") -> tuple[str, str, str]:
        """A feed's type read like a page's (runcards.from_page)."""
        from sizeup.dispatch import parse
        d = parse(f"respond to {raw}")
        typ, sub, note = runcards.from_page(d.incident_type, d.category, re.sub(r"[/,]", " ", raw))
        for t, s in ((typ, sub), (typ, "")):
            try:
                self.lists.check_type(t, s, required=False)
                if t:
                    return t, s, note if s == sub else f"subtype not given by {label or 'the feed'}: {raw}"
            except ValueError:
                continue
        return "", "", f"type from {label or 'the feed'}: {raw}"[:200]

    def moved_type(self, code: str) -> tuple[str, str]:
        """A type the department moved under another as a subtype in Settings > Lists (Drill retired or deleted as a
        type, a Drill subtype added to Notification): code is that old type (retired, or one of the data file's types
        deleted since) and exactly one active type allows an active subtype whose code or name is the old type's code
        or name -> (TYPE, SUBTYPE). Else ("", ""): an active type, a word that was never a type, or two types offering
        it (a person picks). No table: the lists say it, so a feed that still sends the old code follows the move."""
        L = self.lists
        code = (code or "").strip().upper()
        if not code or code in L.type_codes:
            return "", ""
        base = getattr(getattr(self, "settings", None), "base", None)
        was = next((x for x in L.event_types if x["code"] == code and x.get("retired")), None) or next(
            (x for x in getattr(base, "event_types", ()) if x["code"] == code), None)
        if was is None:
            return "", ""

        def squash(s) -> str:
            return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())
        keys = {squash(code), squash(was.get("name"))} - {""}
        hits = [(t, s) for t in L.type_codes for s in L.subtypes_for(t)
                if squash(s) in keys or squash(L.name("event_subtypes", s)) in keys]
        return hits[0] if len(hits) == 1 else ("", "")


def fire_state(inc: dict, ours: list, feeds: list) -> tuple[str, float | None]:
    """(where the FD is at this incident, when it cleared) for intel's fire check (Cad.intel_fire_incidents):
        on_scene    a unit of ours on scene and not cleared, or a feed's unit (or event) on location and not in
                    service, on an open incident and an open feed event
        dispatched  a unit assigned or en route and not cleared (ours, or a feed's listed or timed unit not in
                    service), none on scene
        cleared     the incident closed, or every unit known cleared or in service, or every feed event closed
                    (at: the latest of those times)
        ""          no unit known yet (a page or a feed event with no units): not the FD there"""
    if inc.get("closed_at") is not None:
        return "cleared", float(inc["closed_at"])
    on = live = False
    done: list[float] = []
    for a in ours:
        if a.get("cleared_at") is not None:
            done.append(float(a["cleared_at"]))
        elif a.get("onscene_at") is not None:
            on = True
        else:
            live = True
    shut = bool(feeds)
    for d in feeds:
        ut = d.get("unit_times") if isinstance(d.get("unit_times"), dict) else {}
        times = {str(u): t for u, t in ut.items() if isinstance(t, dict)}
        whole = d.get("times") if isinstance(d.get("times"), dict) else {}
        if d.get("closed"):
            done += [float(t["in_service"]) for t in times.values() if t.get("in_service")]
            continue
        shut = False
        units = {str(u) for u in d.get("units") or []} | set(times)
        for u in units:
            t = times.get(u, {})
            if t.get("in_service"):
                done.append(float(t["in_service"]))
            elif t.get("on_location"):
                on = True
            else:
                live = True
        if whole.get("on_location") and not whole.get("in_service"):
            on = True
    if on:
        return "on_scene", None
    if live:
        return "dispatched", None
    if done or shut:
        return "cleared", max(done) if done else None
    return "", None
