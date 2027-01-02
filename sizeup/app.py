"""sizeup service: receivers -> transcription -> incidents -> web display.

    python -m sizeup --config config.toml        # open http://localhost:8090/

    paging channel (South 2) --squelch--> transmission --tones?--> Page (held a few seconds in case the
        carrier comes back after a fade: radio/page.py PageHold, GitHub #61)
        page whose tones are one of ours (#80) --STT--> dispatch parse --> incident (geocoded)
        voice-only transmission --STT--> dispatcher traffic (the loose list),
            or the voice half of a tones-only page sent as a separate transmission
    traffic channels (FG1)    --squelch--> transmission --STT--> traffic (the loose list)
    P25 (trunk-recorder dir)  --call--> STT --> traffic (the loose list; unit IDs kept)
    incident for Port Chester --> an event in the CAD (/cad, sizeup/cad/) waiting for a person to accept it
    every transmission: its radio ID (MDC / P25) -> the rig it's on (sizeup/cad/radios.py) -> the CAD's
        communications log, linked to the events that rig is assigned to (/cad#radio, sizeup/cad/comms.py)
    who is keying up now (squelch + live MDC decode on FG1; trunk-recorder's grants + log for P25):
        sizeup/radio/live.py -> "talking" in both pages' state
    a page going out now on South 2 (tone pairs as they decode, then "voice"): sizeup/radio/livepage.py
        -> "paging"; it and FG1's live MDC both come from the live tap on each FM receiver's frames
        (sizeup/radio/tap.py). Each page is also a row in the communications log, linked to the event
        it opened (comms.py why "page"): it plays from the Radio view and the event.
    [cloud] role = "station": every finished page / transmission / transcript / radio ID heard also
        goes to the hub through a durable outbox (_emit, sizeup/cloud/station.py); role = "hub": no
        radios at all, the same state fed by the station (sizeup/cloud/hub.py). docs/cloud.md
        Forwarding is switched on and off while running in Settings > Station > Hub link
        (sizeup/cloud/stationmode.py; state/cloud.json then wins over the role here).
    [roads]: 511NY's cameras, incidents, roadwork and message signs for the maps' Layers, camera
        snapshots proxied by this process (sizeup/roads.py)
    [roadwork]: road projects & closures for the maps and the incident view: the Thruway's and 511NY's
        roadwork, the villages' road notices, WZDx feeds (sizeup/roadprojects.py)
    [gis]: Westchester County GIS datasets (parcels, boundaries, utilities ...) for the maps' Layers,
        fetched and served by this process (sizeup/gis.py)
    [weather]: NWS alerts, conditions and radar, NOAA tides for the banner, the header, the maps and
        marine calls, fetched and served by this process (sizeup/weather.py)
    [prealert]: Tapout's ntfy feed (the HQ phone ringing), read only, on the CAD of record (all-in-one
        or the hub) -> a pre-alert at the top of the CAD's 60 Control column (sizeup/prealert.py)
    per channel (Settings > Radios, sizeup/channels.py): record / transcribe / engine (local whisper,
        Amazon Transcribe on the hub, or both): _stt() routes each transmission; AWS results come back
        through _aws_done -> _retext (sizeup/transcribe.py)
"""

from __future__ import annotations

import argparse
import atexit
import gc
import select as select_mod
import json
import math
import uuid
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import wave
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

from sizeup.api.v1.switches import Switches
from sizeup.config import P25_JOB, Config, ConfigError, airband_owner, load
from sizeup import janitor, logscrub, sttroute, tz
from sizeup.cad import Cad
from sizeup.cad.alarms import STUCK_WITHIN_S
from sizeup.cad.api import CadApi
from sizeup.dispatch import parse, rejoin, split_joined
from sizeup.incidents import SPLIT_PAGE_S, IncidentStore, Traffic
from sizeup.radio.fm import (CLOSE_DB, MIN_OPEN_S, RATE, Channel, NfmReceiver, Segment, ctcss_estimate, id_burst_frames,
                              pl_text, safe_pl_tag, speech_seconds, voice_floor_db)
from sizeup.radio.fm import SegmentWorkers
from sizeup.radio.fm import _mmss as fm_mmss
from sizeup.radio import fm as fm_mod
from sizeup.radio.am import AmReceiver
from sizeup.radio.am import Extra as AmExtra
from sizeup.radio.am import Schedule as AmSchedule
from sizeup.radio.mdc1200 import decode as mdc_decode
from sizeup.radio import fleetsync
from sizeup.radio import quality
from sizeup.cad import radios as radios_mod
from sizeup.cad.radios import fm_system
from sizeup.radio.p25 import GRANT_CUT, Call, CallIngest, Piece, split_call
from sizeup.radio import claims
from sizeup.radio.live import LiveTalk
from sizeup.radio.livepage import HOLD_S, LivePaging
from sizeup.radio import sdr as sdr_lookup
from sizeup.radio import adsbd
from sizeup.radio import recorder as trunk_recorder
from sizeup.radio import reception
from sizeup.radio import systems as p25_systems
from sizeup.radio import groups as antenna
from sizeup.radio import usbreset
from sizeup.radio import replace as swap
from sizeup.radio.page import VOICE_GUARD_S, Page, PageHold, assemble, decode_tones, page_from_dict, recording_note
from sizeup.radio.liveab import LiveAB
from sizeup.radio.liveaudio import LiveAudio, mark_clip
from sizeup.radio.tap import LiveTap
from sizeup.cad import tonelist
from sizeup.radio.tones import ToneEvent, TonePlan, base_name
from sizeup.talkers import hint_names, talker_prompt
from sizeup import channels, stt_alarmwords, stt_quality, stt_terms
from sizeup.cad import proof
from sizeup import stt_correct
from sizeup.stt import (CATCHUP, CATCHUP_MAX_CLIP_S, CATCHUP_NOTE, CLASS_NAMES, CONTEXT, CONTEXT_FALLBACK, HIGH, LIVE, LOW,
                        RERUN, SHED, URGENT, Transcriber, WhisperClient, radio_voice, radio_voice_gain, wav_bytes)
from sizeup.talkgroups import TalkgroupPrefs
from sizeup import sourcekeys as sources, tiers
from sizeup.tts import TtsService
from sizeup.web.server import WebServer, backlog_note
from sizeup.procenv import child_env

ROOT = Path(__file__).resolve().parent.parent
# MTA TrainTime's fast rate (#362): emergency incidents, active or pending, created or changed (anything logged) since ?
HOT_INCIDENTS_SQL = ("SELECT i.lat, i.lon FROM incidents i WHERE i.status IN ('active', 'pending') AND i.emergency = 1 "
                     "AND i.lat IS NOT NULL AND i.lon IS NOT NULL AND MAX(i.created_at, COALESCE((SELECT MAX(e.at) FROM events e "
                     "WHERE e.incident_id = i.id), 0)) >= ?")
# Vessels (sizeup/vessels.py): an open marine or water call keeps aisstream.io connected: vessels.is_marine()'s rule (a
# boat subtype, a water rescue, an aircraft in the water, never NOTIF/WATER; or a marine unit on it, never a DPT placeholder)
MARINE_OPEN_SQL = ("SELECT 1 FROM incidents i WHERE i.status IN ('queued', 'pending', 'open', 'active') AND ("
                   "UPPER(COALESCE(i.subtype, '')) = 'BOAT' "
                   "OR (UPPER(COALESCE(i.type, '')) = 'RESCUE' AND UPPER(COALESCE(i.subtype, '')) = 'WATER') "
                   "OR (UPPER(COALESCE(i.type, '')) = 'AIRPORT' AND UPPER(COALESCE(i.subtype, '')) = 'ACFT-WATER') "
                   "OR EXISTS (SELECT 1 FROM assignments a JOIN units u ON u.id = a.unit_id WHERE a.incident_id = i.id "
                   "AND u.kind = 'marine' AND a.cleared_at IS NULL AND UPPER(u.name) NOT LIKE 'DPT%')) LIMIT 1")
HUB_SWITCH_S = 0.001    # the hub's GIL switch interval (sys.setswitchinterval; Python's default 0.005), start_app() (#284)
STATION_SWITCH_S = 0.001    # ... and a station's: its radio readers (start_app())
PROFILE_NAMES = 4          # a police profile's prompt: at most this many talkers' names after it (its budget)
ATC_CONTEXT_AGE_S = 120.0  # an airband clip older than this gets no aircraft in its context (a catch-up, a re-run)
# The gazetteer names a town only from this confidence up (#80: "34 Longdale Avenue" read as Port Chester at
# 0.34 was a street near Fairview). The point and label stay for the map; the town is never a trigger anyway.
TOWN_CONFIDENCE = 0.6


def geo_of(m) -> dict | None:
    """A gazetteer match as the page / incident carries it: {lat, lon, label, kind, town, confidence}."""
    if m is None:
        return None
    conf = round(float(m.confidence), 2)
    return {"lat": m.lat, "lon": m.lon, "label": m.label, "kind": m.kind,
            "town": m.municipality if conf >= TOWN_CONFIDENCE else "", "confidence": conf}
# Channels renamed by an update (#275, sizeup/cloud/configupdate.py "airband-names"): a dongle's job saved under the old
# name (state/sdr_modes.json) is the renamed channel's.
RENAMED = {"NY Approach": "NY App 126.4/120.8", "NY Approach 124.65": "NY App 124.65"}
def traffic_key(t) -> str:
    """Where a transmission's speech-to-text choices are (sizeup/channels.py): its channel, "tg:<n>" for the county
    system's talkgroup, "p25:<system>:<n>" for another system's (#409)."""
    if t.talkgroup is None:
        return t.source
    return sources.channel_key(getattr(t, "system", ""), t.talkgroup)


P25_MODE = P25_JOB         # the shared-dongle mode that runs trunk-recorder ("Fire/EMS 15")
OFF_MODE = "Off"           # the shared dongle released for other programs (sizeup keeps running)
SWITCH_PAUSE_S = 1.0       # between stopping one program on the shared dongle and starting the next
SDR_WATCH_S = 3.0          # [radio] auto_assign: how often the plugged-in dongles are looked at
SDR_FAILING_RESTARTS = 3   # an auto job that has restarted this often and is down: logged once, left as is
SEEN_WRITE_S = 600.0       # sdr_seen.json (each dongle's last sight): written this often when nothing else changed
SDR_SETTLE_S = 60.0        # after startup, Off dongles wait this long for the ones that had jobs (USB attach order)
STILL_HERE_DIP_S = 15.0    # (#1633) a dongle missing from USB's list: the county's control channel lost this long is stuck
GROUP_HOLD_S = 10.0        # antenna groups: a dongle gone (or back) this long before its job moves (or comes back)
GROUP_RETRY_S = 60.0       # ... a stand-in that didn't start: that dongle isn't tried again for this long
GROUP_FLAP_S = 1800.0      # ... gone again this soon after it came back: a flapping dongle, and its next return
GROUP_BACK_HOLD_S = (120.0, 600.0, 1800.0)   # ... counts only once it has stayed this long (per flap in a row)
# A dongle that opens but streams no audio (#703): rtl_fm starts without an error and not a byte comes ("stalled")
NOAUDIO_STALLS = 3         # this many such stalls in a row ...
NOAUDIO_WINDOW_S = 120.0   # ... within this long (after one USB reset, where there is one): the dongle counts as failed
NOAUDIO_GRACE_S = 120.0    # after startup (a restart, an update): stalls not counted, dongles may still be attaching
NOAUDIO_PROBE_S = (120.0, 600.0, 1800.0)   # a failed dongle, idle, tried again this long after (per try in a row)
NOAUDIO_PROBE_LEN_S = 8.0  # ... with rtl_fm on it: audio this long from its first byte (that within STALL_S) and it is back
NOAUDIO_SINCE_MIN = 1577836800.0   # (2020-01-01) a saved "since" before this, or past tomorrow: not one
EVIDENCE_LIST = 200        # an emergency call's record (App._p25_evidence): at most this many srcList / freqList entries
# Speech-to-text first on the station's whisper (#195): pages, Fire/EMS 15 and our firegrounds, ahead of the rest.
STT_FIRST = ("tg:307", "FG1", "FG2")
PROMOTE_CACHE_S = 5.0             # the CAD of record's promoted talkgroups (sizeup/cad/opchannel.py) read this often
AIRBAND_FIRST: set[str] = set()   # ... and the airband channels (HPN ATC, #233: the pre-alerts), filled by App
ATC_CEILING_FT = 10000   # the station's own ADS-B: aircraft above this aren't talking to HPN Tower (the ATC prompt, #257)
CATCHUP_BATCH_MAX = 10     # catch_up(): at most this many shed clips a call (sizeup/sttcatchup.py)
STOP_URGENT_S = 8.0        # stopping: pages and Fire/EMS clips still waiting get this long with whisper (App._stt_settle)
STOP_WATCH_S = 2.0         # ... a page its watcher is finishing just then: this long, inside those seconds (App._watch_fm)
STOP_MARK_S = 10.0         # ... and the clips still waiting then are marked within this long (TimeoutStopSec is 45 s)
CATCHUP_QUEUED_S = 1800.0  # a page queued (nobody took it yet) this recently is an open event: the catch-up waits
CATCHUP_PAUSE_MAX_S = 12 * 3600.0   # an open event or alarm created or updated longer ago than this no longer pauses it
CATCHUP_AWS_PCT = 80.0     # the catch-up stops using the police AWS budget at this much of its month
# The hub's speech-to-text pool (#639 phase 2): a station hands its context clips to it rather than queue them for long
# or shed them, and everything still waiting when it stops (a restart, an update: nothing waiting is lost)
OFFLOAD_CLASSES = (LOW, CONTEXT, CONTEXT_FALLBACK)
OFFLOAD_WAIT_S = 60.0      # a context clip goes to the pool at once when its own queue is this far behind and a worker
                           # elsewhere could take it now (the hub's word)
PUSH_CACHE_S = 5.0         # the pre-alerts' push sources read from the intel engine at most this often
STT_QUEUE_FILE = "stt-queue.json"   # ... and what still waits, saved here for the next start (beside clips/)
MIN_SPEECH_S = 0.15      # less sound than this above the dead-air floor (and no tones) = a mic click
STATIC_LOG_S = 300.0     # a paging channel's dropped static opens (App._static_open): said at most this often
CARRIER_MODEL = "carrier with no tones or speech: not transcribed"   # a Page.carrier row's model (App._page_heard)
LIVE_WATCH_S = 0.2       # FG1 talking watcher: how often the squelch is looked at (the MDC ID: radio/tap.py)
ID_EDGE_S = 1.0          # an FG1 key-up with no ID: a burst is looked for this close to either end of the carrier (#163)
NO_ID_MIN_QUIETING_DB = 20.0   # ... and "no ID sent" is said only of a carrier this strong (PCFD radios: ~40 dB at
                               # the station); weaker, a burst may be lost in the hiss: "weak", nothing said either way
CATEGORIES = {"fire": "#ff4d3d", "ems": "#4da3ff", "rescue": "#ffb020", "hazard": "#c86bff",
              "service": "#3ddc97", "unknown": "#9aa0b4"}


def log(msg: str) -> None:
    # one write per message (print writes the text and the newline apart: another thread's line could fall between)
    sys.stdout.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
    sys.stdout.flush()


quality.LOG = log                  # (#1071: a quality number that could not be measured is said here)


# -- warm before the takeover (GitHub #264) ---------------------------------------------------------------------
# The hub's supervisor (sizeup/handoff.py) starts the app while its task stands by, gated: everything that needs
# no database (the imports, the gazetteer, the map providers and their caches, the ATC rules) is built then
# (prewarm), and App.__init__ takes it from here instead of building it again after the takeover.
_WARM: dict[str, object] = {}
_STARTUP = None                         # a sizeup.timing.Phases while main() builds the app: App marks its phases


def _mark(name: str) -> None:
    if _STARTUP is not None:
        _STARTUP.mark(name)


def _warm_for(cfg: Config) -> tuple:
    return (cfg.cad_db, cfg.cloud_role)


def _take_warm(key: str, cfg: Config):
    """What prewarm() built for this config (the same state dir), once."""
    if _WARM.get("_for") != _warm_for(cfg):
        return None
    return _WARM.pop(key, None)


def make_providers(cfg: Config, gaz) -> dict:
    """The map's data providers (constructed, not started: App.start_layers starts them), each having read its cache
    from the state dir. The county GIS layers' own cache (~50 MB) is read later, in the background (_load_layers)."""
    from sizeup.aircraft import AircraftLayer
    from sizeup.cad.footprints import LAYER, PARCELS, index_layer
    from sizeup.gis import Gis
    from sizeup.roadgraph import RoadGraph
    from sizeup.roadprojects import RoadProjects
    from sizeup.roads import Roads
    from sizeup.trains import Trains
    from sizeup.vessels import VesselLayer
    from sizeup.weather import Weather
    roads = Roads.from_config(cfg, log=log)
    gis = Gis.from_config(cfg, log=log, load=False)
    gis.indexers = {LAYER: index_layer, PARCELS: index_layer}
    return {"roads": roads, "gis": gis,
            "roadwork": RoadProjects.from_config(cfg, roads=roads, gaz=gaz, log=log),
            "trains": Trains.from_config(cfg, log=log),
            "aircraft": AircraftLayer.from_config(cfg, log=log, devices=lambda: sdr_lookup.devices(cfg.rtl_fm)),
            "vessels": VesselLayer.from_config(cfg, log=log),
            "weather": Weather.from_config(cfg, log=log), "_gaz": gaz,
            "roadgraph": RoadGraph.from_config(cfg, log=log)}      # its graph read later, in the background


def _load_atc_rules(cfg: Config):
    from sizeup.atc import Rules
    return Rules.load(cfg.atc_rules or None)


def prewarm(cfg: Config, phases=None) -> None:
    """What the app can build before it may touch a database: never writes anything (the standby's task holds no
    lock). Whatever fails here is simply built again by App.__init__ (and fails there, as it always did)."""
    mark = phases.mark if phases is not None else (lambda name: None)
    _WARM.clear()
    _WARM["_for"] = _warm_for(cfg)
    try:
        import sizeup.atc, sizeup.cachesync, sizeup.cloud.access, sizeup.datasources, sizeup.fence  # noqa: E401,F401
        import sizeup.notify, sizeup.prealert, sizeup.transcribe  # noqa: E401,F401
        if cfg.cloud_role == "hub":
            import sizeup.cloud.hub, sizeup.cloud.hubstore  # noqa: E401,F401
        from sizeup.geo import intersections, pagegeo, places  # noqa: F401
        mark("imports")
        gaz = App._load_gazetteer()
        _WARM["gaz"] = gaz
        mark("gazetteer")
        _WARM["providers"] = make_providers(cfg, gaz)
        mark("providers")
        _WARM["providers"]["roadgraph"].load_cache()        # the road graph (#360): a second of CPU, here while we wait
        mark("road graph")
        if cfg.atc_enabled and any(c.kind == "airband" for c in cfg.channels):
            _WARM["atc_rules"] = (cfg.atc_rules, _load_atc_rules(cfg))
            mark("atc rules")
    except Exception as e:  # never fatal: App.__init__ builds what isn't here
        log(f"sizeup: warm-up incomplete ({type(e).__name__}: {e}): the rest is built at the takeover")


class _TakenOver(Exception):
    pass


def warm_matching(cfg: Config, stop: Callable[[], bool] = lambda: False) -> str:
    """What the first call, page and push look of a hub need from the gazetteer and take seconds: the streets under two
    spellings (sizeup/cad/sources.py TWINS) and the address points' index (sizeup/cad/footprints.py). After prewarm() and
    its "warm", so nothing waits for it: stop() (the takeover has begun) ends it, and what is missing is built by the app,
    the twins behind the calls. No database, nothing written: the towns are the lists file's (a town order edited in
    Settings that reads a street otherwise: sources.set_streets sees it and works them out again). For the log: how it went."""
    gaz = _WARM.get("gaz")
    if gaz is None:
        return "nothing (no gazetteer)"

    def pace() -> None:
        if stop():
            raise _TakenOver
    t0 = time.monotonic()
    try:
        from sizeup.cad import footprints, lists, sources as cad_sources
        L = lists.load(cfg.cad_lists or None)
        cad_sources.set_towns(L.geo_town_order, L.geo_town_aliases)        # (set again by the CAD, from its own lists)
        _WARM["twins"] = cad_sources.warm_twins(gaz.streets_by_town(), gaz, pace)
        _WARM["addresses"] = (gaz, *footprints.index_addresses(gaz, pace))
    except _TakenOver:
        return f"cut short by the takeover after {time.monotonic() - t0:.1f} s"
    except Exception as e:  # noqa: BLE001 - the app builds what isn't here
        return f"incomplete ({type(e).__name__})"
    return f"ready in {time.monotonic() - t0:.1f} s"


def warm_layers(cfg: Config, stop: Callable[[], bool] = lambda: False) -> str:
    """The county GIS layers' cache files (~50 MB) read and indexed while the hub stands by, after "warm" as
    warm_matching(): read after the takeover, they slowed the first state and the first pushes. _load_layers puts them in,
    each only while its file is the same, and reads what is missing. For the log: how it went."""
    gis = (_WARM.get("providers") or {}).get("gis")
    if gis is None or not gis.configured:
        return "nothing (no layers)"

    def pace() -> None:
        if stop():
            raise _TakenOver
    t0 = time.monotonic()
    try:
        n = gis.read_ahead(pace)
    except _TakenOver:
        return f"cut short by the takeover after {time.monotonic() - t0:.1f} s"
    except Exception as e:  # noqa: BLE001 - the app reads what isn't here
        return f"incomplete ({type(e).__name__})"
    return f"{n} ready in {time.monotonic() - t0:.1f} s"


def renamed_overrides(ov: dict, kinds: dict) -> dict:
    """Settings > Radios > Channels choices saved under a channel's old name (#275: RENAMED) count for its new one, unless
    the new one has its own, or the old one is still a channel here. The old name's is then dropped (#307: a channel
    given that name later doesn't inherit it); App._channel_overrides saves that."""
    out = dict(ov)
    for old, new in RENAMED.items():
        if old in out and old not in kinds and new in kinds:
            moved = out.pop(old)
            out.setdefault(new, moved)
    return out


def plan_text(c) -> str:
    """A channel's frequencies by the hours (#260 schedule, #275 also): '118.575 + 120.8 23:00-07:00'."""
    head = AmSchedule(c.schedule).describe() if getattr(c, "schedule", ()) else f"{c.mhz:g}"
    return " + ".join([head, *(AmExtra(f, label, a, b).describe() for f, a, b, label in getattr(c, "also", ()))])


def keyup_link(label: str, seg) -> dict | None:
    """A piece of a recording cut at key-ups (radio/fm.py, am.py): {parent: the clip id of the recording's first piece
    (the first piece: its own), prev: the piece before's ("" for the first), split: why it was cut (gap | id | level; ""
    for the first)}. None for a transmission that wasn't cut."""
    first = getattr(seg, "first_start", None)
    if first is None:
        return None
    cid = lambda t: f"{label.replace(' ', '')}-{int(t * 1000)}"     # noqa: E731  (as the transmission's own id)
    prev = getattr(seg, "prev_start", None)
    return {"parent": cid(first), "prev": cid(prev) if prev is not None else "", "split": getattr(seg, "split", "")}


def make_receiver(cfg: Config, c, device, on_segment, covered=None) -> NfmReceiver:
    """The receiver for one [[radio.channels]] entry: AM with the carrier squelch on an airband channel (HPN ATC, #233:
    sizeup/radio/am.py), else NFM with the noise squelch."""
    if c.kind == "airband":     # a schedule (#260, NY Approach): retuned by the time of day, between transmissions
        # also (#275): other channels' frequencies on the same dongle, each heard as its own channel's (channelize.py)
        return AmReceiver(cfg.rtl_fm, device, c.gain_db, Channel(c.mhz, c.label), on_segment, log, open_db=c.squelch_db,
                          schedule=getattr(c, "schedule", ()) or None,
                          also=[AmExtra(f, label, a, b) for f, a, b, label in getattr(c, "also", ())],
                          owner=lambda mhz: airband_owner(cfg.channels, mhz), covered=covered,
                          multichannel=getattr(cfg, "airband_multichannel", False),
                          split_s=getattr(c, "split_s", 0.0) or 0.0, jump_db=getattr(c, "jump_db", None) or None)
    return NfmReceiver(cfg.rtl_fm, device, c.gain_db, Channel(c.mhz, c.label), on_segment, log, open_db=c.squelch_db,
                       drop_db=c.drop_db, hang_s=c.hang_s, continue_s=c.continue_s, keyups=getattr(c, "keyups", ""),
                       split_s=getattr(c, "split_s", 0.0) or 0.0, jump_db=getattr(c, "jump_db", None) or None)


def whisper_threads() -> int:
    """whisper-server's threads at most: one fewer than the CPUs (#300). whisper.cpp's threads wait on each other at
    every step, so one preempted by the radios stalls them all: more threads than free cores is slower, not faster."""
    return max(1, cpus() - 1)


def cpus() -> int:
    """The CPUs this process may run on (its affinity: a container's or a cgroup's share), else the machine's."""
    if hasattr(os, "sched_getaffinity"):
        try:
            return len(os.sched_getaffinity(0)) or 1
        except OSError:
            pass
    return os.cpu_count() or 4


class WhisperService:
    """Keep whisper-server running (model stays loaded). A server sizeup started earlier (recorded
    in state_path) is reused when its model/flags still match the config and replaced when they
    don't; a server on the port that sizeup didn't start is used as-is, never killed.
    SIZEUP_STT_EXTERNAL=1 (the Linux station: sizeup-whisper.service runs it, so restarting sizeup
    for an update doesn't reload the model): never started here, only waited for."""

    def __init__(self, binary: str, model: str, port: int, threads: int, beam_size: int = 0,
                 state_path: str | Path | None = None):
        threads = min(int(threads or 0) or whisper_threads(), whisper_threads())   # (start-whisper does the same, #300)
        self.argv = [binary, "-m", model, "--host", "127.0.0.1", "--port", str(port), "-l", "en", "-t", str(threads)]
        if beam_size > 1:
            self.argv += ["-bs", str(beam_size)]
        self.port, self.state, self.detail = port, "starting", ""
        self.state_path = Path(state_path) if state_path else None
        self._proc: subprocess.Popen | None = None
        self._stop = threading.Event()
        self.external = os.environ.get("SIZEUP_STT_EXTERNAL", "") == "1"

    def _ours(self) -> tuple[int, list[str]] | None:
        """(pid, argv) of the whisper-server sizeup last started, if that process is still it."""
        try:
            d = json.loads(self.state_path.read_text()) if self.state_path else None
            pid, argv = int(d["pid"]), list(d["argv"])
            args = subprocess.run(["ps", "-ww", "-o", "args=", "-p", str(pid)], capture_output=True, text=True,
                                  timeout=5).stdout.strip()
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            return None
        return (pid, argv) if "whisper-server" in args and f"--port {self.port}" in args else None

    def _replace_stale(self) -> None:
        ours = self._ours()
        if not ours or ours[1] == self.argv:
            return
        log(f"whisper-server: config changed ({' '.join(ours[1][2:3])} -> {' '.join(self.argv[2:3])}), restarting it")
        try:
            os.kill(ours[0], signal.SIGTERM)
        except OSError:
            return
        for _ in range(40):
            if not self.up():
                return
            time.sleep(0.5)

    def up(self) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=2):
                return True
        except OSError:
            return False

    def start(self) -> WhisperService:
        threading.Thread(target=self._run, name="whisper", daemon=True).start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    def _run(self) -> None:
        backoff = 2.0
        if not self.external:
            self._replace_stale()
        while not self._stop.is_set():
            if self.up():
                self.state, self.detail, backoff = "ok", "speech-to-text ready", 2.0
            elif self.external:
                self.state, self.detail = "starting", "waiting for whisper-server (sizeup-whisper.service)"
            elif self._proc is None or self._proc.poll() is not None:
                try:
                    self._proc = subprocess.Popen(self.argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                  env=child_env())
                    self.state, self.detail = "starting", "loading model"
                    if self.state_path:
                        try:
                            self.state_path.write_text(json.dumps({"pid": self._proc.pid, "argv": self.argv}))
                        except OSError:
                            pass
                except OSError as e:
                    self.state, self.detail = "down", f"cannot start whisper-server: {e}"
                    backoff = min(backoff * 2, 30)
            self._stop.wait(backoff)



CLIP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}")


def split_turns(call: Call) -> list[Piece]:
    """One Piece (id, start, end, talker, audio, pairs, stt) per key-up: radio/p25.py split_call."""
    return split_call(call, RATE)


@dataclass
class AwsJob:
    """A transmission or page sent to Amazon Transcribe (sizeup/transcribe.py hands it back)."""
    kind: str                 # "traffic" | "page"
    id: str
    channel: str
    alt: dict | None = None   # "both": the local model's {text, model}, kept next to AWS's text
    page: object = None
    rerun: bool = False       # a person asked for it again (re-transcribe): the text is replaced, the result said
    recovered: bool = False   # left waiting by a restart (the hub): its fallback waits for the station to reconnect
    catchup: bool = False     # a shed clip caught up (sizeup/sttcatchup.py): quiet (no alerts), a failed try on its row
    vocab_v: str = ""         # the vocabulary its stream used (AwsTranscriber sets it): the transcript's vocab_v
    requeue: bool = False     # (with rerun) an unclear transcript asked again by the hub itself: no re-run result said
    second: bool = False      # our page's second reading (sizeup/cloud/secondread.py): never the row's text by itself
    proof: bool = False       # a heard mayday's second model (#1664): never the row's text


@dataclass
class Rerun:
    """A speech-to-text re-run of a recording already on screen (a transmission or a page)."""
    id: str
    kind: str                 # "traffic" | "page"
    fm: bool                  # FM audio still needs de-emphasis (False for P25 and for saved listening clips)
    low_energy: bool = False
    unit: str = ""            # talkers, for the speech-to-text hint (same as the live pass)
    start: float | None = None
    status: str = "pending"
    raw: str = ""
    confidence: float | None = None
    as_alt: bool = False      # "both" re-run: this text is the alternative to compare, not the text
    source_key: str = ""      # its channel key ("p25:mrrs:9211"): another P25 system's profile (data/stt/profiles.json)
    service: str = ""
    catchup: bool = False     # a shed clip caught up (sizeup/sttcatchup.py): quiet, not in a person's re-run progress


def _page_tone_hz(page) -> tuple[float, ...]:
    """Every page tone in a paging clip: radio_voice must not notch them as whine. The decoded pairs and every tone
    heard, wherever it is (a lone tone is no pair and may follow the voice), incl. a continuation's (heard_hz). The cost
    of a spurious run is one +/-15 Hz whine line left in."""
    hz = [h for t in page.tones for h in (t.a_hz, t.b_hz) if h]
    hz += [float(r["hz"]) for r in (page.tone_seq or []) if r.get("hz")]
    hz += [float(h) for h in getattr(page, "heard_hz", ())]
    return tuple(hz)


class App:
    def __init__(self, cfg: Config, fence=None):
        self.cfg = cfg
        self.plan = TonePlan(list(cfg.tones))
        self.whisper = WhisperService(cfg.stt_server, cfg.stt_model, cfg.stt_port, cfg.stt_threads, cfg.stt_beam_size,
                                      (Path(cfg.clips_dir).parent / "whisper-server.json") if cfg.clips_dir else None)
        # The dispatch voice (Kokoro, sizeup/tts.py), kept warm the same way; dispatches use `say` while it's down.
        self.tts = (TtsService(cfg.dispatch_tts_python, cfg.dispatch_tts_port, cfg.dispatch_voice,
                               (Path(cfg.clips_dir).parent / "tts-server.json") if cfg.clips_dir else None, log=log)
                    if cfg.dispatch_tts_engine == "kokoro" and cfg.dispatch_tts_python else None)
        self.stt = Transcriber(WhisperClient(f"http://127.0.0.1:{cfg.stt_port}/inference"), self._transcribed,
                               prompt=self._prompt, on_drop=self._stt_dropped)
        _mark("init")
        gaz = _take_warm("gaz", cfg)
        self.gaz = gaz if gaz is not None else self._load_gazetteer()
        _mark("gazetteer")
        if self.gaz is not None:           # a town that is also a street of ours needs saying outright (dispatch.py)
            from sizeup.dispatch import set_local_streets, set_town_streets
            streets = self.gaz.streets_by_town()
            set_town_streets(streets)      # ... and a direction after one of them is the name's or not (dispatch.py)
            set_local_streets(n for t in ("Port Chester", "Rye Brook", "Rye") for n in streets.get(t, ()))
        self.keep_s = cfg.keep_hours * 3600
        self._lock = threading.Lock()
        self.storage: dict | None = None
        self._rerun_ids: set[str] = set()
        self.rerun = {"total": 0, "done": 0, "changed": 0, "failed": 0}
        self._catchup_ids: set[str] = set()       # the re-runs in _rerun_ids that are the catch-up's (no person's)
        self._rerun_note: dict[str, str] = {}     # id -> why a re-run didn't go the channel's way ("AWS unavailable ...")
        # (station) the transmissions landed "Transcribing" at their close (_land_pending): their text goes up as a fill,
        # once
        self._landed: OrderedDict[str, None] = OrderedDict()
        self._sent: OrderedDict[str, None] = OrderedDict()     # (station) landed ones whose fill went up
        self._landed_lock = threading.Lock()
        self.clips: OrderedDict[str, tuple[np.ndarray, float]] = OrderedDict()   # id -> (pcm, saved at)
        self.clips_dir = Path(cfg.clips_dir) if cfg.clips_dir else None
        if self.clips_dir:
            self.clips_dir.mkdir(parents=True, exist_ok=True)
        # Pages, incidents and traffic survive restarts (storage.keep_hours); old clips are pruned.
        self.store = IncidentStore(set(cfg.ours), geocode=self._geocode, keep_s=self.keep_s,
                                   path=(self.clips_dir.parent / "incidents.json") if self.clips_dir else None)
        if cfg.cloud_role == "station":   # (#927: each transmission saved at its close and on its text: one write)
            self.store.save_delay = STORE_SAVE_S
        self.pages: deque[Page] = deque(maxlen=1000)
        self._load_pages()
        self.tg = TalkgroupPrefs(cfg.p25_tg_info or {k: {"name": v} for k, v in cfg.p25_talkgroups.items()},
                                 set(cfg.p25_incident_talkgroups),
                                 (self.clips_dir.parent / "talkgroups.json") if self.clips_dir else None,
                                 others={x.name: x.talkgroups for x in cfg.p25_systems})   # (#409: MTA MRRS)
        for t in list(self.store.loose) + [t for i in self.store.incidents for t in i.traffic]:
            if t.talkgroup is not None:
                self.tg.seed(t.talkgroup, t.end, getattr(t, "system", ""))
        # (after the seed: a county talkgroup heard in the history is the county's, whatever another system lists)
        for tg, owner, was in self.tg.drop_orphans(cfg.p25_tg_file_rows > 0):   # the old page's, by number alone (once)
            log(f"talkgroups: county choice for {tg} dropped ({', '.join(f'{k}={v}' for k, v in sorted(was.items()))}; "
                f"kept in talkgroups_migrated.json): {tg} is {owner}'s talkgroup, never heard on the county")
        self._last_tones_only: Page | None = None
        self.pagehold = PageHold(self.plan)   # paging: a page waits out its continuation window
        self.receivers = [make_receiver(cfg, c, c.device, self._segment, self._heard_elsewhere) for c in cfg.channels]
        # trunk-recorder: sizeup's child, or on the Linux station its own service (sizeup-trunk-recorder, #71), which an
        # update of sizeup leaves running on its control channel (sizeup/radio/recorder.py make)
        self.recorder = (trunk_recorder.make(cfg.p25_recorder, cfg.p25_recorder_dir or ".", log)
                         if cfg.p25_recorder else None)
        # Switchable dongles ([radio] sdrs, by exact serial): each runs one mode at a time, picked in
        # the web app; a channel / Fire/EMS 15 runs on at most one of them.
        # sdrs = "auto": every RTL-SDR plugged in gets a row. A listed serial is always shown. sdr_ignore
        # hides a dongle for good. [radio] auto_assign (default on): a dongle that appears with no job
        # a person chose gets the first job in auto_assign_order no plugged-in dongle has (_arrive);
        # off, new ones start Off and sizeup never grabs a dongle by itself.
        # The ADS-B dongle (#235: behind a 1090 MHz filter and an LNA, "cant auto assign"): [aircraft.receiver] sdr, or
        # the one Settings > Radios named (an admin, with a confirm; state/adsb_receiver.json, which the station's
        # decoder reads too: sizeup/radio/adsbd.py). Never shown as a radio, never auto-assigned, never given a job.
        self._adsb_file = (Path(cfg.cad_db).parent / Path(adsbd.OVERRIDE).name) if cfg.cad_db else None
        self.adsb_sdr = self._load_adsb()
        self._ignore_base = frozenset(x for x in cfg.sdr_ignore if x != cfg.aircraft_sdr)
        # The AIS dongle ([vessels.receiver] sdr, sizeup/radio/aisd.py): reserved the same way, never a radio or a job
        self._ignore_base |= {cfg.vessels_sdr} if getattr(cfg, "vessels_sdr", "") else frozenset()
        self._listed: list[str] = [sd for sd in (list(cfg.sdrs) or ([cfg.shared_device] if cfg.shared_device else []))
                                   if not self._sdr_ignored(sd)]
        self.shared = bool(self._listed) or cfg.sdr_auto
        # More P25 systems (#409, sizeup/radio/systems.py: MTA MRRS): each its own trunk-recorder, on the sources a
        # dongle was given for in Settings > Radios (one job per source; never auto-assigned). None on the hub.
        self.systems: dict[str, p25_systems.Runtime] = {}
        if cfg.p25_recorder and cfg.p25_dir:
            for sysd in cfg.p25_systems:
                self.systems[sysd.name] = p25_systems.Runtime(
                    sysd, trunk_recorder.make_system(sysd.name, sysd.label, cfg.p25_recorder, sysd.dir, log), self.tg,
                    self._call_system, log, self.clips_dir.parent if self.clips_dir else None,
                    on_activity=self._p25_activity, on_part=self._part_system)
        sources.set_context_talkgroups(tg for x in cfg.p25_systems for tg in x.talkgroups)
        for why in cfg.p25_system_problems:       # a system directory that can't be used: said, the rest runs
            log(f"p25 systems: left out: {why}")
        self._sys_jobs: dict[str, tuple[p25_systems.Runtime, int]] = {
            x.job: (rt, x.index) for rt in self.systems.values() for x in rt.system.sources}
        # live audio for P25 (#1036, radio/livep25.py): the station's receiver of its trunk-recorders' live tap, and the
        # wanted file they read. Only on the station (trunk-recorder its own service, whose supervisor passes
        # SIZEUP_TR_LIVE), only for a system whose config.json says live "on" and per_tx "on"; None otherwise. The hub
        # link starts it (sizeup/cloud/station.py): with no link nothing is wanted.
        self.live_p25 = None
        self.live_p25_clips = None            # (#1036 PR 3) its streams' ends: the clips their transmissions became
        if self.recorder is not None and os.environ.get(trunk_recorder.UNIT_ENV) == "1":
            from sizeup.radio import livep25
            self.live_p25 = livep25.make(cfg.p25_recorder_dir or ".", cfg.p25_systems, self.tg, log)
            if self.live_p25 is not None:
                self.live_p25_clips = livep25.ClipHandoff(self.live_p25)
        self._booting = False                 # start(): each system's dongles are handed over together
        # The reception test (#410, sizeup/radio/reception.py): one dongle lent to one side of such a system for a
        # while, measured instead of kept; the job it paused comes back after (and at a restart: start()).
        self.reception = reception.Tests(self, Path(cfg.clips_dir).parent if cfg.clips_dir else None, log)
        self.reception.on_end = self._reception_ended
        # Every reader of this server is a verified, signed-in person (the hub behind Cloudflare Access: make_app).
        # Only then is another system's traffic in the state all clients share (sizeup/sourcekeys.py may_see_context).
        self.access_enforced = False
        self.modes = [c.label for c in cfg.channels] + ([P25_MODE] if self.recorder else []) + list(self._sys_jobs)
        if self.shared:
            self.modes.append(OFF_MODE)
        self.reception.setup_probes()         # (#436) the county's P25 sites, probe-only: never a mode here
        first = cfg.start_mode if cfg.start_mode in self.modes else (self.modes[0] if self.modes else OFF_MODE)
        self.assign: dict[str, str] = {sd: (first if k == 0 else OFF_MODE) for k, sd in enumerate(self._listed)}
        # Who set each dongle's mode: "person" (the web app, here or the hub's) or "auto" (_auto_assign).
        # Missing = a default, or saved before this was recorded: auto-assign may fill it when it's Off.
        self.set_by: dict[str, str] = {}
        # What was picked in the web app wins over start_mode, so a restart doesn't move a dongle.
        self._mode_file = (Path(cfg.clips_dir).parent / "sdr_modes.json") if cfg.clips_dir else None
        self._load_modes()
        # Antenna groups (sizeup/radio/groups.py): dongles locked to jobs, by priority. None saved: as before.
        self._groups_file = self._mode_file.with_name(antenna.FILE) if self._mode_file and self.shared else None
        self.groups, self._groups_problem = antenna.load(self._groups_file)
        self._kind = {c.label: c.kind for c in cfg.channels}     # (also below; _parkable needs it now)
        self._kind_set = {c.label for c in cfg.channels if getattr(c, "kind_set", True)}   # (kind given in the config)
        self._unpark_unparkable()
        if self._groups_problem:               # never silently: the dongles run unlocked until the groups are saved
            log(f"sdr: CRITICAL antenna groups dropped: {self._groups_problem}; every dongle runs unlocked until "
                "they are saved again (Settings > Platform > Stations > Receivers)")
        self._own: dict[str, str] = {}        # a grouped dongle standing in for another's job: its own (saved instead)
        self._gseen: dict[str, tuple[bool, float]] = {}   # each grouped dongle: usable at the last look, since when
        self._gusable: dict[str, bool] = {}   # ... as the plan takes it (a change counts once held GROUP_HOLD_S)
        self._gfail: dict[str, float] = {}    # a stand-in that didn't start there: not tried again until then
        self._gshort: dict[str, list[str]] = {}   # each group's wanted jobs that have no dongle now
        self._gflap: dict[str, tuple[int, float | None]] = {}   # each grouped dongle: (flaps in a row, back since)
        # (#703) dongles that open but stream no audio: each one's stalls without audio (monotonic), the ones a USB
        # reset was tried on, and the ones out ("no audio"): {serial: {since, job, tries, next, usb, reset}}
        self._stalls: dict[str, list[float]] = {}
        self._reset_tried: set[str] = set()
        self._noaudio: dict[str, dict] = {}
        self._noaudio_lock = threading.Lock()
        self._probing: set[str] = set()
        self._started_mono: float | None = None   # start(): stalls count only NOAUDIO_GRACE_S after it
        self._watching = False                # the sdr-watch thread runs
        self._lock_saved()
        self._load_standins()
        self._load_noaudio()                  # (#703) the dongles out for no audio when sizeup stopped stay out
        # Each serial's product while it was the only dongle with it (#242): {serial: product}. When a second dongle
        # turns up with the same serial (a factory 00000001), the one whose product differs is the newcomer: the
        # alert suggests renaming that one, and sizeup-station sdr-serial knows which physical dongle a job meant.
        self._products_file = self._mode_file.with_name("sdr_products.json") if self._mode_file else None
        self._products: dict[str, str] = self._load_products()
        self._ambiguous: dict[str, str] = {}  # serials two or more plugged-in dongles share now -> why (logged once)
        # A dongle swapped for a new one (sizeup/radio/replace.py): each serial's last sight (sdr_seen.json: when, its
        # USB port, the tuner rtl_fm reported), the dongles with jobs gone in this run (monotonic, since), the offers
        # put off ("Not now": until, monotonic), and the offers made at the last look
        self._seen_file = self._mode_file.with_name("sdr_seen.json") if self._mode_file else None
        self._last_seen: dict[str, dict] = self._load_seen()
        self._seen_flushed = 0.0
        self._absent: dict[str, float] = {}
        self._swap_later: dict[str, float] = {}
        self.swap_offers: list[dict] = []
        self._swap_said: set[tuple[str, str]] = set()
        self._swap_lock = threading.RLock()   # replace_offers runs from the status post and from sdr() (two threads)
        self._swap_fault = ""                 # the last fault in the offers, said once (_swap_state)
        if self.recorder is not None:         # a config.json source naming a shared serial is left out (recorder.py)
            self.recorder.ambiguous_fn = lambda serial: self._ambiguity(serial, sdr_lookup.devices(cfg.rtl_fm, fresh=True))
        if not self.shared:                   # one dongle per channel: its serial is checked before each start too
            for k, c in enumerate(cfg.channels):
                if isinstance(c.device, str) and c.device and not c.device.isdigit():
                    self.receivers[k].device = self._guarded(c.device)
        self._seen: set[str] = set()          # dongles plugged in at the last look (new ones = arrivals)
        self._auto_skip: set[str] = set()     # an auto job failed to start on it: not tried again this run
        self._failing: set[str] = set()       # auto job down after restarts: logged once
        self._p25_skip = ""                   # why P25 isn't auto-assigned (logged when it changes)
        self._deferred: set[str] = set()      # Off arrivals waiting for the startup settle (_sdr_arrivals)
        self._settle_until = 0.0
        self._mode_lock = threading.RLock()
        self.switching = False
        self._kind = {c.label: c.kind for c in cfg.channels}
        self._kind_set = {c.label for c in cfg.channels if getattr(c, "kind_set", True)}
        # (#747: its high-water mark beside the station's state, so calls written while sizeup was down come in late)
        self.p25 = (CallIngest(cfg.p25_dir, cfg.p25_talkgroups, self._call, {**cfg.unit_callsigns, **cfg.p25_aliases}, on_event=log,
                               name=P25_MODE,
                               mark_path=(self.clips_dir.parent / "p25_ingest_mark.json") if self.clips_dir else None)
                    if cfg.p25_dir else None)
        # PCFD's own dispatch console: incidents, units, run cards (state/cad.sqlite).
        self.cad = Cad.from_config(cfg, geocoder=self._geocode_text if self.gaz is not None else None, log=log)
        self.cad.dongle_swaps_source = lambda: self.swap_offers     # a gone dongle's jobs offered to a new one
        if getattr(cfg, "streetview_key_bad", False):   # never the value (static/streetview.js: off)
            log("street view off: SIZEUP_GOOGLE_MAPS_KEY / [streetview] google_key is not a Google API key")
        _mark("cad")
        if self.gaz is not None:           # the place search over the same gazetteer (a note's "@", #67)
            from sizeup.geo.intersections import IntersectionSearch
            from sizeup.geo.places import PlaceIndex
            # two streets typed, "N Main St / Westchester Ave" (#213): where they meet, in [geo] search_towns
            self.cad.cross_source = lambda: IntersectionSearch(self.gaz, towns=cfg.geo_search_towns, hq=cfg.geo_hq)
            self.cad.place_source = lambda: PlaceIndex(self.gaz, crossings=self.cad.crossings())
            self.cad.street_source = self.gaz.streets_by_town     # a page's misheard street: the one it snaps to
            self.cad.ground_source = self.gaz                     # one street under two spellings (sources.TWINS)
            self.cad.sources.warm_twins = _take_warm("twins", cfg)
            self.cad.footprints.gaz = self.gaz                    # a call's building: its address points' footprints
            self.cad.footprints.warm_addr = _take_warm("addresses", cfg)
            # a new call's location: its place's address, its block's cross streets, what is at a map click (#204)
            from sizeup.geo.pagegeo import location_detail, what_is_here
            self.cad.detail_source = lambda m: location_detail(self.gaz, m)
            self.cad.here_source = lambda lat, lon, places: what_is_here(self.gaz, lat, lon, places)
            # the department's own place names (Settings, the county's common places among them): read by a page's
            # locator and the radio's (sizeup/geo/pagegeo.py, sizeup/intel/place.py) as named places
            from sizeup.geo.pagegeo import set_local_source
            set_local_source(self.gaz, self.cad.local_places)
            # the department's own address points (Settings > Address points): found like the address points' own
            from sizeup.geo.localaddr import set_local_addresses
            set_local_addresses(self.gaz, self.cad.local_addresses)
        # Radio ID -> rig, and who is transmitting right now (both pages' "talking").
        self.radios = self.cad.radios
        self.catchup = self._catchup_make()        # shed clips caught up later (sizeup/sttcatchup.py), from start()
        self.live = LiveTalk(resolve=self.radios.resolve, tg_name=self.tg.name, main=self.tg.main,
                             learn=lambda src, alias, at: self._heard("p25", src, alias, at), debug=log,
                             known=lambda src: self.radios.learned("p25", src))
        if self.p25 is not None:        # a finished call's key-ups checked against the live grants (issue #62)
            self.p25.grants = self.live.grants
            self.p25.alias_of = lambda src: self.live.alias(src)
            self.p25.fill_tags = True      # the county's: a key-up sent without its tag is named too
            # the grant split (#819): the county's config.json "sizeup" {"grant_split"} (off unless it says)
            if self.recorder is not None:
                p25_systems.wire_grant_split(self.p25, self.live, p25_systems.sizeup_block(cfg.p25_recorder_dir or "."),
                                             cfg.p25_recorder_dir or ".", getattr(self.recorder, "state_path", None), "",
                                             self.tg.county)
                # each transmission as it ends (#986): the county's config.json "sizeup" {"per_tx"} (off unless it says)
                self.p25.per_tx = p25_systems.per_tx_of(p25_systems.sizeup_block(cfg.p25_recorder_dir or "."))
                self.p25.on_part = self._part
        # [cloud] role = "station": the hub link (sizeup/cloud/station.py) sets these; None = all-in-one.
        self.events: Callable[[str, dict, str | None], None] | None = None   # (type, data, clip id)
        self.link = None
        # the signal metrics for the hub (sizeup/cloud/metrics.py Collector, set by the hub link): None = not collected
        self.metrics = None
        # Settings > Station > Hub link turns that link on and off while running (sizeup/cloud/stationmode.py).
        self.station = None
        self._heard_sent: dict[tuple[str, str, str], float] = {}
        self.cad.live = self.live.state
        # A page going out now (South 2: who is being paged, pair by pair) and the MDC pre-ID at key-up
        # (FG1): one live tap on every FM receiver's frames (radio/tap.py, radio/livepage.py).
        # It outlasts a paging channel's continuation window (#61: a page is held continue_s after its
        # carrier drops, then finalised through _page_done -> _page_heard, which ends the live state).
        cont = [c.continue_s or 0.0 for c in cfg.channels if c.kind == "paging"]
        self.paging = LivePaging(self.plan, set(cfg.ours) | set(cfg.cad_monitor_departments),
                                 hold_s=max(HOLD_S, max(cont, default=0.0) + 1.0))
        self.paging_state: Callable[[], list[dict]] = self.paging.state    # the hub: the station's (cloud/hub.py)
        self.tap = LiveTap(lambda label: self._kind.get(label, ""), self.paging, self.live, mdc=lambda a: self._mdc_at(a),
                           log=log)
        self.tap.on_emergency = self._fm_emergency      # the emergency button at the key-up (#128)
        # live audio from the key-up (#986, radio/liveaudio.py): only while the hub link says someone listens to the
        # channel (its live_want) and its Record switch is on; never the clip, which goes as always at the close
        # (each stream at the gain its channel's clips were given, #1050: learnt in _keep_clip, kept across restarts)
        self.live_audio = LiveAudio(lambda label: self._kind.get(label, ""),
                                    lambda label: self.channel_pref(label)["record"], log=log,
                                    gains_path=(self.clips_dir.parent / "live_gains.json") if self.clips_dir else None,
                                    kind_set=lambda label: label in self._kind_set)
        # ... and, on a sample of what was listened to, measured against its clip (radio/liveab.py: numbers in the log)
        self.live_audio.ab = LiveAB(self._clip_pcm, log=log) if getattr(cfg, "live_ab", True) else None
        self.tap.audio = self.live_audio
        if self.live_p25 is not None:     # (#1495) P25's streams: the same book of gains (per talkgroup), the same A/B
            self.live_p25.gains, self.live_p25.ab = self.live_audio.gains, self.live_audio.ab
        # each channel's finished transmissions, off its reader (radio/fm.py SegmentWorkers): one per channel, kept for
        # every receiver made of it (a dongle move), so they are handled in order and never two at once
        self._seg_workers: dict[str, SegmentWorkers] = {}
        for r in self.receivers:
            self._wire_receiver(r)
        self.cad.paging = lambda: self.paging_state()
        self.cad.has_clip = self.has_clip
        self.cad.clip_audio = self.clip                                    # the app's recordings (#564)
        self.cad.clip_local = self.clip_local
        self.cad.channel_record = lambda label: self.channel_pref(label).get("record", True)
        self.cad.station_here = lambda: True
        # A page that isn't ours naming our units is flagged (#115's safety net): the feed's unit matcher, for the
        # Radio view's rows too.
        self.cad.comms.names_ours = self.cad.feed.names_ours
        self.cad.comms.intel_pushes = self._intel_source      # a late row already transcribed on a push source: intel
        self.cad.main_tg = self.tg.main            # the county's Main (incident talkgroups: automode, coverage, STT class)
        self.cad.ours_others = self.tg.ours_others  # Our calls: the county's Main (above) and these (views, Listening)
        # the Radio page's source tree (#415, Cad.comms_sources): the talkgroups as Settings > Radios lists them, and each
        # system's label (the county's is its name: it has none of its own)
        self.cad.source_rows = self.talkgroups_state
        self.cad.source_systems = lambda: {self.tg.county: "County", **{x.name: x.label for x in self.cfg.p25_systems}}
        # ... and each FM / airband channel's frequency, for its hover there (#607)
        self.cad.source_freqs = lambda: {c.label: f"{c.mhz:g}" for c in self.cfg.channels}
        # an incident's operating channel came or went (sizeup/cad/opchannel.py): speech-to-text reads the set again
        self.cad.opchan.on_change = self.promoted_changed
        # Per-channel record / transcribe / engine (Settings > Radios, sizeup/channels.py) and Amazon
        # Transcribe where this process may call it ([stt] aws: the hub; sizeup/transcribe.py).
        self.cad.radio_ctx = self
        self._chan_ov: dict = self._channel_overrides()
        self._sq_ov: dict = channels.norm_squelch(self.cad.settings.squelch_overrides())   # each FM channel's squelch
        # each traffic channel's recent key-ups (end, s, quieting dB, CTCSS Hz, ID, speech): Settings > Radios > Squelch
        self._keyups: dict[str, deque] = {}
        self._keyup_pl: dict[str, tuple] = {}    # a kept key-up's PL estimate, for its "no speech" log line
        self._static_n: dict[str, int] = {}      # each paging channel's static opens dropped since start (_static_open)
        self._static_said: dict[str, float] = {}
        # the PL estimate's own thread: never on the close (the live entry's end, the ID flash, the clip)
        self._keyup_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="keyup-pl")
        self._apply_squelch()
        # Tone pairs named from the console (Settings "tones", #80): merged into the plan, with the names
        # that count as ours; the hub sends them to the station with the channel choices.
        self._tone_ov: dict = {}
        self.cad.settings.use_tone_list(cfg.tones, set(cfg.ours) | set(cfg.cad_monitor_departments),
                                        (self.clips_dir.parent / "unknown_tones.jsonl") if self.clips_dir else None)
        self._apply_named_tones()
        self.cad.tone_names = self.tone_names
        self._hub_aws = self._load_hub_aws()
        self._aws_wait: dict[str, tuple[np.ndarray, str]] = {}
        self._vocab_suggest: list[str] | None = None
        self.aws = self.vocab = self.atc_vocab = self.pd_vocab = None
        self.display = None                     # vocabulary phrases without AWS's hyphens (transcribe.Display)
        self.pd_sources: list[str] = []
        _mark("radio")
        if cfg.stt_aws:
            self._aws_setup()
            _mark("speech-to-text")
        self._terms_setup()
        # The phone pre-alert from Tapout's ntfy feed (sizeup/prealert.py), read only, on the CAD of
        # record: all-in-one or the hub. While this station forwards to a hub it is off here (the hub
        # subscribes: one alert): prealert_sync() follows Settings > Station > Hub link.
        self.prealert = None
        self._started = False
        # External incident sources (#297, sizeup/sources/): the station's read-only CAD feed adapters, found and
        # started in start() (never on the hub: it has none). Their events go to the hub's outbox, or the CAD here.
        self.sources_runner = None
        self.sources_loaded = threading.Event()   # their load is over (a runner or none): station logs wait for it (#548)
        # (#1112) their start times across restarts (sizeup/sources/starts.py, set in start_sources), and when a start
        # held after restarts goes ahead (None: none held)
        self.source_starts = None
        self.sources_hold_until: float | None = None
        self.sources_loads = 0                    # loads begun: the log shipper builds its adapter names again (#548)
        # The map caches kept across hub restarts (sizeup/cachesync.py, #229): on a new Fargate task, the county GIS
        # layers, the camera lists, Metro-North's stations and the FAA registry come back from the S3 backups bucket.
        # Since #251 that happens in the background after the CAD serves (start_layers -> _load_layers), and the
        # providers below read (or read again) their caches once it is over. The hub only (LITESTREAM_BUCKET set);
        # local only everywhere else.
        self.cache_mirror = None
        self.fence = None                         # the hub's single-writer lease (sizeup/fence.py), under its supervisor
        if cfg.cloud_role != "station" and cfg.cad_db:
            from sizeup.cachesync import CacheMirror
            from sizeup.fence import Fence
            # the hub's single-writer lock (sizeup/handoff.py): uploads only while ours. The one fence of this process
            # (#501): main / run_gated hand it here through serve, so the Gate and the databases never disagree
            fence = fence if fence is not None else Fence.from_env(log=log)
            self.fence = fence
            if fence is not None:                 # a dispatch's voice, attached after the answer (#426): the writer's only
                self.cad.may_write = fence.ok     # ... and every write to cad.sqlite, a GET's side effects too (#501)
                self.cad.store.db.log = log
                self.cad.store.db.on_refuse = fence.check     # a write refused: Litestream killed, the process gone
            self.cache_mirror = CacheMirror.from_env(Path(cfg.cad_db).parent, log=log, fence=fence.ok if fence else None)
        self._layers_lock = threading.Lock()
        self._layers_on = False                   # start_layers() asked for, stop_layers() not since
        self._layers_thread: threading.Thread | None = None
        self.layers_ready = threading.Event()     # the map caches read: the providers run (Settings, /healthz "loading")
        # The map's highway layers (sizeup/roads.py, #73): 511NY's cameras, incidents and signs where
        # it is configured, the gazetteer's mile markers and exits everywhere. Its place search is a
        # provider for the "@" place search (#67's Cad.search_places asks cad.place_providers).
        prov = _take_warm("providers", cfg)
        if not isinstance(prov, dict) or prov.get("_gaz") is not self.gaz:
            prov = make_providers(cfg, self.gaz)
        self.roads = prov["roads"]
        self.cad.place_providers = [self.roads.search_places]
        # The county GIS layers (sizeup/gis.py, #91): parcels, boundaries, utilities, facilities ... fetched
        # from Westchester County GIS by the CAD of record, served to the maps from here.
        self.gis = prov["gis"]                     # its cache (28 layers, ~50 MB) read in _load_layers
        # The camera wall's area (#125): our fire districts from the county layer, the Settings edits
        # ("camera_wall": margin, include, exclude), our departments for the municipal fallback; Settings >
        # App > Console > General > Camera wall shows every camera with where it falls (cad.camera_area).
        self.roads.gis = self.gis
        self.cad.gis = self.gis                    # pre-plan points: the building footprint a point is in (#456)
        self.gis.overlays["hydrants"] = self.cad.hydrants   # the department's hydrant data over the county's (#799)
        self.roads.ours = tuple(cfg.cad_monitor_departments)
        self.roads.wall_settings = lambda: self.cad.settings.section("camera_wall")
        self.cad.camera_area = self.roads.settings_rows
        self.cad.cameras_near = lambda lat, lon: self.roads.nearest(lat, lon, n=3)   # a pre-alert's More info (context_bundle)
        # The camera DVR (#277, sizeup/dvr.py): live cameras' segments on this task's disk, on demand (the always list,
        # pins, an open event's cameras, the ones watched); the pins in the CAD store so a deploy keeps them.
        # On shared storage (#322: EFS mounted at the DVR's folder, or [roads] dvr_shared = true) the recording outlives a
        # deploy: the response area's cameras 24/7, a 12 h window, and only the lease holder writes (self.fence). This
        # is the leader's app: the standby's warm app (prewarm) never gets here.
        # Only with a folder for it (#661): the state folder's dvr/ (cad_db) or dvr_dir; an in-memory app (cad_db "",
        # the tests) has none, and never records into the working directory.
        if cfg.roads_dvr and cfg.roads_enabled and (cfg.roads_dvr_dir or cfg.cad_db):
            from sizeup.dvr import WORKERS, MAX_WORKERS, Dvr, shared_mount
            root = Path(cfg.roads_dvr_dir) if cfg.roads_dvr_dir else Path(cfg.cad_db).parent / "dvr"
            fs = shared_mount(root) if cfg.roads_dvr_shared == "auto" else ""
            shared = cfg.roads_dvr_shared == "on" or bool(fs)
            if shared:
                log(f"dvr: {root} is shared storage ({fs or 'dvr_shared = true'}): the response area's cameras, "
                    f"{cfg.roads_dvr_shared_window_s / 3600:.0f} h, only while this task holds the lease")
            cams = cfg.roads_dvr_shared_max_cameras if shared else cfg.roads_dvr_max_cameras
            self.roads.dvr = Dvr(self.roads, root,
                                 window_s=cfg.roads_dvr_shared_window_s if shared else cfg.roads_dvr_window_s,
                                 max_bytes=cfg.roads_dvr_shared_max_bytes if shared else cfg.roads_dvr_max_bytes,
                                 near_m=cfg.roads_dvr_near_m, always=cfg.roads_dvr_always, linger_s=cfg.roads_dvr_linger_s,
                                 max_cameras=cams, log=log, area=(cfg.roads_dvr_area or ()) if shared else (), shared=shared,
                                 area_wall=shared and cfg.roads_dvr_area is None, area_extra_m=cfg.roads_dvr_extra_m,
                                 workers=min(MAX_WORKERS, max(WORKERS, cams // 2)) if shared else WORKERS,
                                 may_write=self.fence.ok if self.fence is not None else None)
            store = self.cad.store
            self.roads.dvr.incidents = lambda: store.q(
                "SELECT lat, lon, address FROM incidents WHERE status IN ('queued', 'pending', 'active') "
                "AND lat IS NOT NULL AND lon IS NOT NULL")
            self.roads.dvr.load_pins = lambda: json.loads(store.meta_get("dvr_pins") or "[]")
            self.roads.dvr.save_pins = lambda pins: store.meta_put("dvr_pins", json.dumps(pins))
            self.cad.dvr_pin = self.roads.dvr.pin
        # Incident attachments (#323, sizeup/attachments.py): camera clips saved from the DVR and every transmission
        # linked to an event, copied to the private S3 bucket (SIZEUP_ATTACHMENTS_BUCKET) and kept a year; only the
        # lease holder writes. Without the bucket: "not configured", nothing copied.
        from sizeup.attachments import Attachments
        self.attachments = Attachments.from_env(self.cad.store, log=log,
                                                may_write=self.fence.ok if self.fence is not None else None)
        self.attachments.dvr = lambda: self.roads.dvr
        self.attachments.camera = self.roads.camera
        self.attachments.audio = self.clip
        self.cad.attachments = self.attachments
        # Pre-plan site documents (#459, sizeup/docstore.py): the bucket on the hub; off the hub a folder beside the CAD
        # (a hub's own disk doesn't outlive a deploy: none there without the bucket)
        from sizeup import docstore
        self.cad.preplan_docs.store = docstore.from_env(
            log=log, default_dir=None if cfg.cloud_role == "hub" or not cfg.cad_db else Path(cfg.cad_db).parent / "preplan-docs")
        if self.fence is not None:
            self.cad.preplan_docs.may_write = self.fence.ok      # only the leader sweeps the store
        if cfg.cloud_role == "hub":
            from sizeup.docfiles import no_dump
            no_dump()               # a PDF renderer (same user) can't read this process's environ or memory (#459)
        # Road projects & closures (sizeup/roadprojects.py, #185): the Thruway's and 511NY's roadwork through roads,
        # the villages' road notices (placed by the gazetteer, or listed), any WZDx feed configured; read while someone looks.
        self.roadwork = prov["roadwork"]
        # The road graph and the rigs' probable paths (#360, sizeup/roadgraph.py, sizeup/cad/routes.py): the graph is
        # read in the background (the standby's prewarm, or _load_layers), fetched on Settings > Data sources' schedule;
        # until it is there the maps draw straight lines and the estimates are straight-line ones.
        self.roadgraph = prov.get("roadgraph")
        if self.roadgraph is None:
            from sizeup.roadgraph import RoadGraph
            self.roadgraph = RoadGraph.from_config(cfg, log=log)
        if self.roadgraph.configured:
            from sizeup.cad.routes import SAVE_KEY, Routes
            store = self.cad.store                    # the trips home and the moves kept across a restart (#453)
            self.cad.routes = Routes(self.roadgraph.ready, lambda: self.cad.eta, self._route_closures,
                                     lambda: self.cad.firehouses, log=log,
                                     persist=(lambda: store.meta_get(SAVE_KEY), lambda v: store.meta_put(SAVE_KEY, v)),
                                     keep=lambda u, at=None: self.cad.rigs.keep(u, at))
        # Metro-North's trains (sizeup/trains.py, #131): the MTA's feeds, read by the CAD of record while
        # someone looks at the Trains layer or an event near the tracks.
        self.trains = prov["trains"]
        # one station, one mark (#162): the county's Train stations leave out the ones the Trains layer draws
        self.gis.train_stations = self.trains.stations
        # TrainTime's fast rate for an active incident near the line (#362); each new read pushed (trains_rev)
        from sizeup.traintime import HOT_AGE_S
        self.trains.hot_points = lambda: [(r["lat"], r["lon"]) for r in self.cad.store.q(HOT_INCIDENTS_SQL,
                                                                                            (time.time() - HOT_AGE_S,))]
        self.cad.trains_rev = lambda: self.trains.rev
        # Aircraft near HPN (sizeup/aircraft.py, #155): shortfinal's PCFD-focused picture, read by the CAD of record
        # while someone looks at the Aircraft layer. It never opens a dongle: a receiver's aircraft.json is only read.
        self.aircraft = prov["aircraft"]
        # Vessels on western Long Island Sound (sizeup/vessels.py, AIS): aisstream.io while someone looks or a marine
        # call is open, and our own receiver when the station has one; never opens a dongle here.
        self.vessels = prov["vessels"]
        self.vessels.hot = lambda: bool(self.cad.store.q(MARINE_OPEN_SQL))
        self.vessels.lookup = lambda iid: self.cad.store.full(iid)
        self.vessels.leader = self._atc_leader              # hot/cold: only the lease holder connects to aisstream.io
        # Weather and water (sizeup/weather.py, #132): NWS alerts, conditions and radar, NOAA tides; a warning
        # said by the dispatch voice when Settings > Dispatch allows it (played where the console is open).
        self.weather = prov["weather"]
        _mark("providers")
        self.weather.speak_on = lambda: bool(getattr(self.cad, "weather_speak", False))
        self.weather.speaker = self._weather_voice
        # the app's size-up (#1262): what these already hold, around a call
        self.cad.around.connect(weather=self.weather, roads=self.roads, roadwork=self.roadwork)
        if cfg.prealert_enabled:
            from sizeup.prealert import PreAlerts
            # the topics: env over Settings (the DB) over the config file (Pushes.prealert_topics); none set: the feed is off
            def _pa_topics():
                p = getattr(self, "pushes", None)          # built just below: no topic until then
                t = p.prealert_topics() if p is not None else {"ring": {"topic": ""}, "status": {"topic": ""}}
                return t["ring"]["topic"], t["status"]["topic"]
            if cfg.prealert_config_note:
                log(f"prealert: config: {cfg.prealert_config_note}")
            self.prealert = PreAlerts(self.cad, cfg.prealert_server, "", "", cfg.prealert_expire_min,
                                      cfg.prealert_heartbeat_stale_min, log=log, topics=_pa_topics,
                                      heartbeat_every_min=cfg.prealert_heartbeat_every_min)
            if cfg.mobile_enabled and "incoming_page" in cfg.mobile_features:    # the app's button (#1229)
                from sizeup.incoming import IncomingPages
                self.prealert.page = IncomingPages(self.prealert)
            self.prealert_sync()
        # Pushes (sizeup/notify.py Pushes, [alerts]): our own ntfy topics by kind: the emergency alarms
        # (sizeup/cad/alarms.py, #128, aircraft squawks too) to the alerts topic; station health and Amazon
        # Transcribe (sizeup/cloud/health.py, the hub) to the status topic. Only one set: both go there.
        # Settings > Platform > Alerts > Pushes (the CAD settings' "notify") win over env / SSM over the file,
        # looked up at every push: a change there needs no restart.
        from sizeup import notify
        env_is = "ssm" if cfg.cloud_role == "hub" else "env"      # the hub's env comes from SSM (deploy/aws/taskdef.json)
        def src(s: str) -> str:
            return env_is if s == "env" else (s or "config")
        self.pushes = notify.Pushes(
            cfg.alerts_ntfy_server, cfg.alerts_ntfy_topic, cfg.alerts_status_topic,
            sources={notify.ALERTS: src(cfg.alerts_ntfy_topic_source), notify.STATUS: src(cfg.alerts_status_topic_source),
                     notify.INTEL: src(cfg.alerts_intel_topic_source)},
            intel_topic=cfg.alerts_intel_topic,
            server_source=src(cfg.alerts_ntfy_server_source) if cfg.alerts_ntfy_server_source != "default" else "default",
            settings=lambda: self.cad.settings.section(notify.SECTION),
            also_forbidden=(cfg.prealert_ring_topic, cfg.prealert_status_topic),
            prealert={"ring": (cfg.prealert_ring_topic, cfg.prealert_ring_source),
                      "status": (cfg.prealert_status_topic, cfg.prealert_status_source)}, log=log)
        self.cad.pushes = self.pushes
        self.cad.tests.again = self._page_test_said        # a person's correction of a test page (testnotice.py)
        self.cad.alarms.notifier = self.pushes.notifier(notify.ALERTS)
        # a heard mayday's second look (#1664): another model on the one clip, and the Intel page's entry
        self._mayday_left: dict[str, tuple[dict, list]] = {}      # tid -> (what is asked, the engines not yet tried)
        self.cad.alarms.ask_second = self._mayday_ask
        from sizeup.cad.feedping import FeedPing          # an ntfy pre-alert (type and address only) for a new county-feed incident
        self.cad.sources.on_new_feed = FeedPing(self.pushes.notifier(notify.ALERTS), cfg.cloud_public_url, log=log).ping
        # Radio pre-alerts (sizeup/intel, #411): pushed on the INTEL kind (its own topic only: none, no push), by the
        # CAD of record holding the lease only; located over the gazetteer (read only). Its thread starts in start().
        intel = self.cad.intel
        intel.notifier, intel.public_url, intel.leader = self.pushes.notifier(notify.INTEL), cfg.cloud_public_url, self._atc_leader
        intel.active = lambda: not self.forwarding()      # a station forwarding to the hub queues nothing (no thread)
        if self.gaz is not None:
            from sizeup.intel.place import Locator
            intel.locate = Locator(self.gaz, places=self.cad.place_index)      # exits and markers too
            # a highway crash's place (sizeup/intel/highway.py): the same markers, our district's shapes (roads.py)
            from sizeup.intel.highway import LiveCorridor
            intel.highway = LiveCorridor(self.cad.place_index, lambda: self.roads.area_shapes()
                                         if getattr(self, "roads", None) is not None else None)
        # a crash pre-alert promoted its channel (engine.promoted_since): speech-to-text hears it now (the station too)
        intel.on_promote = self.promoted_changed
        intel.proof, self.cad.alarms.on_proof = self.cad.alarms.standing, self._mayday_proof
        intel.listen = self._intel_listen(intel)
        # HPN ATC as intel (#1070, sizeup/intel/airport.py): the airport pack's aircraft (the Aircraft layer's picture,
        # as the ATC watch matches it) and who pushes the airport's pre-alerts ([atc] prealerts, Settings over it)
        from sizeup.intel.airport import AirportContext
        # ... with the layer's history (where the aircraft was at the event's time, its trail: sizeup/intel/airtrail.py)
        # and the frequency's attributions (sizeup/atc_talkers.py: a probable aircraft when no callsign was heard)
        intel.airport = AirportContext(aircraft=self._atc_aircraft, log=log, layer=lambda: getattr(self, "aircraft", None),
                                       talkers=self.cad.atc_talkers.attributed)
        intel.airport_default = getattr(cfg, "atc_prealerts", "legacy")
        intel.reload()
        # speech-to-text's priority hook (sizeup.intel.push_sources()): the sources intel could push from, over every
        # source known here: the talkgroups as the CAD lists them (the hub: its station's), then this process's own
        # talkgroups files, and the configured channels
        from sizeup.intel import engine as intel_engine
        intel.sources = lambda: intel_engine.source_rows([*self.cad.source_rows(), *self.tg.state()], self.cfg.channels,
                                                         self.tg.county)
        intel_engine.set_live(intel)
        if cfg.alerts_config_note:
            log(f"notify: config: {cfg.alerts_config_note}")
        log(self.pushes.line())
        _mark("prealert + pushes")
        self.cad.alarms.public_url = cfg.cloud_public_url
        # Airport pre-alerts (sizeup/cad/airport_alerts.py, #233): pushed to the alerts topic; HPN ATC's watch
        # (sizeup/atc.py) reads every airband transcript on the CAD of record (_atc).
        aa = self.cad.airport_alerts
        aa.dedupe_s, aa.expire_s, aa.max_per_hour = cfg.atc_dedupe_min * 60, cfg.atc_expire_min * 60, cfg.atc_max_per_hour
        aa.notifier, aa.public_url = self.pushes.notifier(notify.ALERTS), cfg.cloud_public_url
        self.atc = None
        self._atc_vocab: dict | None = None
        airband = [c.label for c in cfg.channels if c.kind == "airband"]
        AIRBAND_FIRST.update(airband)
        if airband and cfg.atc_enabled:
            from sizeup.atc import AtcWatch
            try:
                warm = _take_warm("atc_rules", cfg)
                rules = warm[1] if isinstance(warm, tuple) and warm[0] == cfg.atc_rules else _load_atc_rules(cfg)
                self.atc = AtcWatch(aa, airband, rules, aircraft=self._atc_aircraft,
                                    context=cfg.atc_context, context_s=cfg.atc_context_s, log=log,
                                    prealerts=self.cad.intel.airport_pushing,  # #1070: "intel": unpushed here
                                    on_pushed=self.cad.intel.legacy_pushed)    # a legacy push: that call's intel event
                log(f"atc: airport pre-alerts from {', '.join(airband)} ({len(self.atc.rules.rules)} rules)")
            except (OSError, ValueError, KeyError) as e:
                log(f"atc: WARNING the pre-alert rules didn't load ({type(e).__name__}): no HPN ATC pre-alerts")   # (never {e}: rule text)
        # ... and the ones that build up over several transmissions (#369, sizeup/airport_watch.py): an abnormal
        # go-around followed through its frequency changes (_atc, _atc_view), "alert level N" on 60 Control (the CAD's)
        self.cad.airport_watch.active = lambda: not self.forwarding()   # the hub raises it, from the forwarded transcript
        self.cad.airport_watch.configure(cfg.channels, self._atc_aircraft, cfg.atc_alert_level_incident,
                                         enabled=cfg.atc_enabled, airport_names=cfg.atc_airport_names)
        # #1070: "intel" mode: its go-around story pushed by the intel airport pack (sizeup/intel/airport.py) instead
        self.cad.airport_watch.prealerts = self.cad.intel.airport_pushing     # (intel unable to push: this watch does)
        self.cad.airport_watch.on_pushed = self.cad.intel.legacy_pushed
        self.cad.airport_watch.to_intel = lambda tid, ac: self.cad.intel.detected(tid, "air.abnormal", ac)
        # The emergency window (alarms.Windows): the button's talkgroup and radio kept this long, Record off or on
        self.cad.alarms.windows.keep_s = cfg.p25_emergency_window_min * 60
        self.cad.alarms.on_clear = self._all_clear_sent
        # An aircraft emergency near HPN (a 7500 / 7600 / 7700 squawk, #155) raises the same alarm and push, on the
        # CAD of record only (a station forwarding to the hub leaves it to the hub).
        self.cad.aircraft_layer = self.aircraft      # Settings > App > Console > General > Aircraft area, live (sizeup/cad/settings.py)
        self.aircraft.apply_area(getattr(self.cad, "aircraft_area_over", None))
        # #1070: the alarm and the intel airport pack's squawk event (sizeup/intel/airport.py wire_squawks): a squawk
        # ALWAYS pages by some path: the intel push when it is the push and went out ("intel" mode, Settings'
        # squawk_topic "intel"), else the alarm's (the alerts topic, as before); its end the same way
        from sizeup.intel.airport import wire_squawks
        wire_squawks(self.aircraft, self.cad.alarms, self.cad.intel, forwarding=self.forwarding)
        # ... and an airport pre-alert in the queue with everything known about the aircraft (#235): HPN ATC's kind
        # (#233, sizeup/cad/airport_alerts.py, source "adsb"), one per emergency, beside its alarm. The API feeds are
        # read for the watch only on the CAD of record: a station forwarding to the hub leaves that to the hub.
        from sizeup.cad.airport_alerts import AircraftPreAlerts
        self.aircraft.prealerts = AircraftPreAlerts(self.cad.airport_alerts, self.cad)
        self.aircraft.active = lambda: not self.forwarding()
        # Who is talking on HPN Tower (#252, sizeup/atc_talkers.py): every picture kept a few minutes (a callsign heard is
        # matched against what was near HPN around its transmission), and the map's "talking" ring; the CAD of record only.
        talkers = self.cad.atc_talkers
        talkers.aircraft = self._atc_aircraft
        self.aircraft.on_view = lambda view, now: None if self.forwarding() else self._atc_view(view, now)
        # ... and the sizeup-atc vocabulary kept up with the operators seen (#257, sizeup/atc_vocab.py): the leader only
        self.atc_refresh = None
        if getattr(self, "atc_vocab", None) is not None:
            from sizeup import atc as atc_mod
            from sizeup.atc_vocab import Refresher
            self.atc_refresh = Refresher(self.atc_vocab, talkers.operators, lambda: atc_mod.vocabulary()["phrases"],
                                         enabled=lambda: bool(getattr(self.cad, "atc_vocab_refresh", True)),
                                         leader=self._atc_leader, on_pending=self._atc_vocab_pending, log=log)
        self.aircraft.extra = lambda: None if self.forwarding() else talkers.map_payload()
        if self.recorder is not None:
            self.recorder.on_line = self.live.feed_line
        # Settings > Data sources (sizeup/datasources.py, #186): every pull above with its status, Refresh now and,
        # for the slow ones, the schedule the registry keeps (the admins' choices in the CAD settings).
        # The app's own base map file (sizeup/basemap.py, #1709): made monthly by the registry below, served by /api/v1
        from sizeup.basemap import BaseMap
        self.base_map = BaseMap.from_config(cfg, gis=self.gis, may_write=self.fence.ok if self.fence is not None else None)
        self.cad.base_map = self.base_map
        from sizeup import datasources
        self.datasources = datasources.build(self, log=log, choices=lambda: self.cad.settings.section(datasources.SECTION))
        self.cad.datasources = self.datasources
        self._fm_live: dict[str, dict] = {}
        self._stopping = threading.Event()
        self._fm_watcher: threading.Thread | None = None      # _watch_fm's, while started
        _mark("atc + data sources")
        self._backfill()
        _mark("backfill")

    # -- geocoding ------------------------------------------------------------------------------

    @staticmethod
    def _load_gazetteer():
        try:
            from sizeup.geo.gazetteer import Gazetteer
            return Gazetteer()
        except Exception as e:  # missing data / module: incidents still open, just without a map point
            log(f"geocoder unavailable ({type(e).__name__}: {e}); incidents won't be placed on the map")
            return None

    def _geocode(self, d, tone_departments=()) -> dict | None:
        """A page's location (#176, sizeup/geo/pagegeo.py): every address, read-back and named place in the page,
        checked against its cross streets and held to the towns of its tones; "confirmed" False = the card offers
        the readings to pick from and doesn't set the map."""
        if self.gaz is None or not d.location:
            return None
        try:
            from sizeup.geo.pagegeo import locate_page
            return locate_page(self.gaz, d.text, tone_departments).as_geo()
        except Exception as e:
            log(f"geocode error ({len(d.location or '')} characters): {type(e).__name__}")     # (never the address)
            return None

    def _geocode_text(self, q: str) -> list[dict]:
        """The CAD location box: every reading of what was typed, best first (the CAD orders them by town)."""
        try:
            return [{k: getattr(m, k) for k in ("label", "lat", "lon", "kind", "municipality", "precision")}
                    | {"confidence": round(float(m.confidence), 2)} | self._geocode_parts(m) for m in self.gaz.candidates(q)[:20]]
        except Exception as e:
            log(f"geocode error ({len(q or '')} characters): {type(e).__name__}")   # (never what was typed: an address)
            return []

    @staticmethod
    def _geocode_parts(m) -> dict:
        """An address's street and number; a landmark's name and its street address as the data has it (#204)."""
        if m.kind == "landmark":
            town = f", {m.municipality}" if m.municipality else ""
            name = m.label[:-len(town)] if town and m.label.endswith(town) else m.label
            return {"place": name, "place_address": m.street or ""}
        if m.kind == "intersection":         # both streets: the cross streets when it is picked (#213)
            return {"street": m.street or "", "house_number": "", "streets": [m.street or "", m.cross_street or ""]}
        return {"street": m.street or "", "house_number": m.house_number or ""}

    # -- persistence ----------------------------------------------------------------------------

    def _load_pages(self) -> None:
        if not self.clips_dir:
            return
        cutoff = time.time() - self.keep_s
        self._clean()
        loaded = []
        for f in self.clips_dir.glob("*.page.json"):
            try:
                d = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            if d.get("end", 0) >= cutoff:
                loaded.append(page_from_dict(d))
        for p in sorted(loaded, key=lambda p: p.start, reverse=True):
            self.pages.append(p)
        if loaded:
            log(f"reloaded {len(loaded)} page(s) from the last {self.cfg.keep_hours:g} h")

    def _clean(self) -> None:
        """Enforce the storage limits (sizeup/janitor.py) and drop expired history from memory."""
        if not self.clips_dir:
            return
        audio_s, history_s = self.cfg.audio_keep_hours * 3600, self.keep_s
        self.storage = janitor.clean(self.clips_dir.parent, self.clips_dir,
                                     Path(self.cfg.p25_dir) if self.cfg.p25_dir else None, audio_s, history_s)
        # (#409) each other system's own capture and temp directories (never on the hub: it has no recorder)
        for sysd in (self.cfg.p25_systems if self.cfg.p25_recorder and self.cfg.p25_dir else ()):
            got = janitor.clean_system(Path(sysd.capture_dir), audio_s)
            self.storage["deleted"] = self.storage.get("deleted", 0) + got["deleted"]
            if got["over"]:
                log(f"storage: {sysd.label}'s captures were over {janitor.SYSTEM_MAX_BYTES / 1e6:.0f} MB: "
                    f"{got['over']} oldest call(s) removed")
        now = time.time()
        with self._lock:
            for cid in [c for c, (_, t) in self.clips.items() if now - t > audio_s]:
                del self.clips[cid]
            while self.pages and self.pages[-1].end < now - history_s:
                self.pages.pop()
        if hasattr(self, "store"):
            self.store.prune(now - history_s)
        if self.storage.get("deleted"):
            log(f"storage: removed {self.storage['deleted']} expired file(s); "
                f"{self.storage['bytes'] / 1e6:.1f} MB in captures/")

    def _janitor(self) -> None:
        while not self._stopping.wait(600):     # ends at stop(): left sleeping, it kept the whole app alive (#984)
            try:
                self._clean()
            except Exception as e:  # cleanup must never take the display down
                log(f"storage cleanup error: {type(e).__name__}: {e}")

    @staticmethod
    def _page_doc(page: Page) -> dict:
        """A page as saved (and as sent to the hub): Page.as_dict + what the pipeline added."""
        d = dict(page.as_dict(), dispatch=getattr(page, "dispatch", None),
                 history=getattr(page, "history", None) or [], rerun_at=getattr(page, "rerun_at", None),
                 rerun_result=getattr(page, "rerun_result", ""),
                 model=getattr(page, "model", ""), stt=getattr(page, "stt", ""),
                 read_twice=page.read_twice, vocab_v=getattr(page, "vocab_v", "") or "")
        if getattr(page, "second", None):                # our page's two readings (sizeup/cloud/secondread.py)
            d["second"] = dict(page.second)  # type: ignore[attr-defined]
        if getattr(page, "quality", ""):                 # unclear words (sizeup/stt_quality.py), kept apart
            d.update(quality=page.quality, unclear_text=getattr(page, "unclear_text", ""))  # type: ignore[attr-defined]
        if getattr(page, "alt_model", ""):
            d.update(alt_text=getattr(page, "alt_text", ""), alt_model=page.alt_model)  # type: ignore[attr-defined]
        for k in ("keyup", "radio_id", "unit"):          # a unit's key-up cut from a page (radio/page.py PageHold)
            if getattr(page, k, None):
                d[k] = getattr(page, k)
        if (q := quality.page_q(page)) is not None:  # (#1071: how well this station heard it, radio/quality.py)
            d["q"] = q
        return d

    def _save_page(self, page: Page) -> None:
        if not self.clips_dir:
            return
        try:
            (self.clips_dir / f"{page.id}.page.json").write_text(json.dumps(self._page_doc(page)))
        except OSError:
            pass

    # -- the hub link ([cloud] role = "station") ------------------------------------------------------

    def _emit(self, kind: str, data: dict, clip: str | None = None) -> None:
        """Hand one finished thing to the hub link (a no-op all-in-one). Never raises into the radio path."""
        if self.events is None:
            return
        try:
            self.events(kind, data, clip)
        except Exception as e:  # the outbox must never stop the monitor
            log(f"hub link: could not queue {kind}: {type(e).__name__}: {e}")

    def _heard(self, system: str, radio_id: str, alias: str = "", at: float | None = None, channel: str = "") -> None:
        """A radio heard on the air (P25, and an MDC / FleetSync ID on FG1 alike, #163): into the registry, and
        (station) to the hub's registry, once per radio/alias every few minutes (P25 lists the same talkers on
        every call)."""
        self.radios.heard(system, radio_id, alias, at, channel)
        if self.events is None or not radio_id:
            return
        key, now = (system, str(radio_id), alias or ""), time.time()
        if now - self._heard_sent.get(key, 0) < 300:
            return
        self._heard_sent[key] = now
        if len(self._heard_sent) > 5000:
            self._heard_sent = {k: v for k, v in self._heard_sent.items() if now - v < 300}
        self._emit("heard", {"system": system, "radio_id": str(radio_id), "alias": alias or "", "at": at, "channel": channel})

    # -- clips ----------------------------------------------------------------------------------

    def _keep_clip(self, cid: str, audio: np.ndarray, processed: bool = False, protect: tuple[float, ...] = (),
                   live: str = "", voice_only: bool = False) -> None:
        # Stored as heard through a radio speaker (de-emphasis, voice band, steady loudness),
        # not the raw discriminator output, which is quiet and dominated by CTCSS + hiss.
        # live: the channel's label, its live voice learns the clip's gain (#1050; an FM clip: its input is the live's;
        # voice_only: a paging channel's transmission without tones), after the clip is kept
        z, g = (audio, None) if processed else radio_voice_gain(audio, protect=protect)
        pcm = (np.clip(z, -1, 1) * 32767).astype(np.int16)
        with self._lock:
            self.clips[cid] = (pcm, time.time())
            while len(self.clips) > 400:
                self.clips.popitem(last=False)
        if self.clips_dir:
            try:
                (self.clips_dir / f"{cid}.wav").write_bytes(wav_bytes(pcm, RATE))
            except OSError:
                pass
        if live and g:
            self._learn_live(live, cid, g, z, voice_only=voice_only)

    def _learn_live(self, label: str, cid: str, gain: float, clip: np.ndarray, **kw) -> None:
        """(#1050) the channel's live voice learns this clip's gain; never in the clip's way."""
        try:
            self.live_audio.learn(label, cid, gain, clip, **kw)
        except Exception as e:  # noqa: BLE001
            log(f"{label}: live gain not learnt: {type(e).__name__}: {e}")

    def _prompt(self, item) -> str:
        """whisper's prompt for one recording (_prompt_v); item.vocab_v: which list went in ("" none)."""
        text, vocab_v = self._prompt_v(item)
        try:
            item.vocab_v = vocab_v
        except AttributeError:
            pass
        return text

    def _prompt_v(self, item) -> tuple[str, str]:
        """(whisper's prompt, its vocab_v) for one recording: the source's own (_base_prompt), with the top of its
        private term list ahead of it in what that leaves of the budget (sizeup/stt_terms.py; [stt] terms_whisper, the
        station's from the hub). The pair from one return, never through the item (another thread may prompt it)."""
        try:
            ts = self._terms_for_item(item)
        except Exception as e:  # noqa: BLE001 - the source's own prompt then
            log(f"speech-to-text terms: {type(e).__name__}")
            ts = None
        base = self._base_prompt(item, short=ts is not None)
        extra = self._extra_prompt(item)
        if extra:
            base = f"{base} {extra}" if base else extra     # (in what the terms leave: with_terms counts it)
        try:
            text, vocab_v = stt_terms.with_terms(base, ts)
        except Exception as e:  # noqa: BLE001 - the source's own prompt then
            log(f"speech-to-text terms: {type(e).__name__}")
            text, vocab_v = base, ""
        # (#1693: no word that raises an alarm is ever suggested to a model, wherever it came from)
        try:
            return stt_alarmwords.clean_text(text, stt_alarmwords.of_app(self)), vocab_v
        except Exception as e:  # noqa: BLE001 - no prompt is still a transcript
            log(f"speech-to-text: a prompt not checked for alarm words, not sent: {type(e).__name__}")
            return "", ""

    def _base_prompt(self, item, short: bool = False) -> str:
        """The source's own prompt: the configured text, plus (stt.talker_prompt) the talkers on this call as they're
        said on the air; airband and another system's police have their own. short: a term list goes with it, so a
        police profile's prompt keeps only its towns' busiest streets (stt_terms.PROFILE_STREETS: the addresses that
        matter; its 30 alone filled most of whisper's budget), the list the rest."""
        if self._kind.get(getattr(item, "source", "")) == "airband":
            return self._atc_prompt(getattr(item, "source", ""), at=self._hub_time(getattr(item, "end", None)))
        prof = self._stt_profile(item)
        if prof is not None:          # another P25 system's police (radio-intel PR 3): its own words, and of its talkers
            if not short:             # only a radio's exact name with its hint on (a dispatch console's: hint_names)
                base = self._profile_prompt(prof)
            else:
                n = min(int(prof.get("prompt_streets") or 0), stt_terms.PROFILE_STREETS)
                base = self._profile_prompt(dict(prof, prompt_streets=n, name=f"{prof.get('name')}:{n}"))
            names = self._talker_names(item)[:PROFILE_NAMES] if self.cfg.stt_talker_prompt != "off" else []
            return " ".join(p for p in (base, ", ".join(names) + "." if names else "") if p)
        parts = [self.cfg.stt_prompt]
        if self.cfg.stt_talker_prompt != "off" and str(getattr(item, "system", "") or "") in radios_mod.OTHER_P25:
            names = self._talker_names(item)[:PROFILE_NAMES]   # (another system's without a profile: its exact named
            if names:                                          # radios only, never its talker text: range labels)
                parts.append(", ".join(names) + ".")
        elif self.cfg.stt_talker_prompt != "off":
            named, blocked = self._talker_hints(item)
            parts.append(talker_prompt(getattr(item, "unit", "") or "", getattr(item, "start", None),
                                       with_time=self.cfg.stt_talker_prompt == "ids+time",
                                       rig=str(getattr(item, "rig", "") or ""),
                                       radio_ids=str(getattr(item, "radio_id", "") or ""), named=named, blocked=blocked))
        return " ".join(p for p in parts if p)

    def _extra_prompt(self, item) -> str:
        """More of whisper's prompt for a clip, counted in its budget: none here (the hub: the channel's call signs)."""
        return ""

    @staticmethod
    def _hub_time(t) -> float | None:
        """A clip's time on this machine's clock (the hub corrects a station's skew)."""
        return float(t) if isinstance(t, (int, float)) else None

    def _talker_hints(self, item) -> tuple[list[str], list[str]]:
        """(named, blocked) of the radios that keyed up (sizeup/cad/radios.py Registry.hints): the exact names that go
        in as context, and what of a radio whose hint is off stays out."""
        reg = getattr(self, "radios", None)
        rids = [r.strip() for r in str(getattr(item, "radio_id", "") or "").split(",") if r.strip()]
        if reg is None or not rids or isinstance(item, Page):
            return [], []
        system = str(getattr(item, "system", "") or "")
        try:
            if system in radios_mod.OTHER_P25:
                return reg.hints(system, rids)
            if getattr(item, "talkgroup", None) is not None:
                return reg.hints("p25", rids)
            named, blocked = [], []
            for rid in rids:
                n, b = reg.hints(radios_mod.fm_system(rid), [rid])
                named += n
                blocked += b
            return named, blocked
        except Exception as e:  # noqa: BLE001 - no names is still a prompt
            log(f"speech-to-text: talker hints: {type(e).__name__}")
            return [], []

    def _talker_names(self, item) -> list[str]:
        """Who keyed up on this clip, said the way it's said on the air, names only (sizeup/talkers.py hint_names)."""
        if isinstance(item, Page):
            return []
        named, blocked = self._talker_hints(item)
        if str(getattr(item, "system", "") or "") in radios_mod.OTHER_P25:
            return named          # another system's: only its radios' exact names (its talker text holds range labels)
        return hint_names(getattr(item, "unit", "") or "", str(getattr(item, "rig", "") or ""),
                          str(getattr(item, "radio_id", "") or ""), named, blocked)

    @staticmethod
    def _stt_profile(item) -> dict | None:
        """The speech-to-text profile (data/stt/profiles.json) of another P25 system's source, None for any of ours."""
        key = str(getattr(item, "source_key", "") or "")
        got = sources.parse(key) if key else None
        if got is None or got[0] == sources.COUNTY:
            return None
        from sizeup import stt_vocab
        return stt_vocab.profile(sources.p25(*got), str(getattr(item, "service", "") or ""))

    def _profile_prompt(self, prof: dict) -> str:
        """whisper's prompt for a profile (stt_vocab.police_prompt: phrasing, the headquarters, the towns' streets),
        worked out once per profile."""
        cache = self.__dict__.setdefault("_profile_prompts", {})
        name = str(prof.get("name") or "")
        if name not in cache:
            from sizeup import stt_vocab
            try:
                cache[name] = stt_vocab.police_prompt(prof)
            except Exception as e:  # noqa: BLE001 - a missing gazetteer: the profile's own words only
                log(f"speech-to-text: profile {name}: {type(e).__name__}: {e}")
                cache[name] = str(prof.get("prompt") or "")
        return cache[name]

    def _atc_prompt(self, channel: str = "", at: float | None = None) -> str:
        """whisper's prompt on an airband channel (#233): HPN's words, then the callsigns of the aircraft nearest the field
        as said on the air (shortfinal stt_prompt.py), from the Aircraft layer when it has a fresh picture here; only the
        ones that can be on that frequency (#260, sizeup/atc_scope.py: Ground the field, Approach out to 40 NM). at: the
        clip's end; a clip older than ATC_CONTEXT_AGE_S gets no callsigns (the aircraft now aren't the ones then)."""
        from sizeup import atc
        if self._atc_vocab is None:
            self._atc_vocab = atc.vocabulary()
        return atc.whisper_prompt(self._atc_vocab["prompt"], self._atc_planes(channel, at), atc.telephony_words())

    def _atc_planes(self, channel: str = "", at: float | None = None) -> list[dict]:
        """The aircraft that can be on this frequency now (#260), none for a clip older than ATC_CONTEXT_AGE_S."""
        from sizeup.atc_scope import planes_for
        if isinstance(at, (int, float)) and time.time() - at > ATC_CONTEXT_AGE_S:
            return []
        return planes_for(channel, self._atc_aircraft())

    def _atc_aircraft(self) -> list[dict]:
        """The aircraft the Aircraft layer has near HPN now (sizeup/aircraft.py: its last picture, read every 15 s while the
        emergency watch runs), for matching a callsign heard on ATC; none when that picture is over a minute old.
        A station forwarding to the hub doesn't read the layer (the hub does): its whisper prompt (the fallback when
        Amazon Transcribe can't) takes the callsigns from the station's own ADS-B receiver instead (#257)."""
        layer = getattr(self, "aircraft", None)
        fetched = layer.st.get("fetched") if layer is not None else None
        if not fetched or time.time() - fetched > 60:
            return self._receiver_aircraft()
        at = layer.st.get("at")      # the picture's feed time: a position's time is that less its age (atc.adsb_check)
        with layer._lock:      # ... and the wider set while NY Approach is heard (#260; each channel takes its own)
            return [dict(a, pos_at=at - a["age"]) if isinstance(at, (int, float)) and isinstance(a.get("age"), (int, float))
                    else dict(a) for a in layer.view + getattr(layer, "wide", [])]

    def _receiver_aircraft(self, max_age_s: float = 30.0) -> list[dict]:
        """The station's own ADS-B picture (sizeup/cloud/aircraftlink.py, read every second to forward to the hub): the
        aircraft with a callsign within RADIUS_NM of HPN and under ATC_CEILING_FT (or on the ground), nearest first."""
        fwd = getattr(getattr(self, "station", None), "aircraft", None)
        last = getattr(fwd, "last", None)
        if not last or time.time() - last[1] > max_age_s:
            return []
        from sizeup.aircraft import ARP, RADIUS_NM, nm
        radius = getattr(getattr(self, "aircraft", None), "radius_nm", RADIUS_NM)      # Settings > Aircraft area
        out = []
        for p in last[0].planes:
            if p.lat is None or p.lon is None or not (p.flight or "").strip():
                continue
            alt = p.alt_baro
            if alt != "ground" and isinstance(alt, (int, float)) and alt > ATC_CEILING_FT:
                continue
            d = nm(ARP[0], ARP[1], p.lat, p.lon)
            if d <= radius:
                out.append({"hex": p.hex, "flight": p.flight.strip(), "reg": p.reg, "dist": round(d, 1),
                            "phase": "ground" if alt == "ground" else ""})
        return sorted(out, key=lambda a: a["dist"])

    def _atc(self, t: Traffic, text: str | None = None) -> None:
        """An airband transcript (new, or new text) to the HPN ATC pre-alert watch (sizeup/atc.py, #233): on the CAD of
        record only (a station forwarding to a hub leaves it to the hub, which has the same transcript). Never a late
        transmission (#747: from while sizeup was down)."""
        if self.forwarding() or getattr(t, "late", False):
            return
        from sizeup import atc_scope
        if self._kind.get(t.source) == "airband" and atc_scope.facility(t.source) == "approach" \
                and getattr(self, "aircraft", None) is not None:
            self.aircraft.widen(atc_scope.APPROACH_NM)    # NY Approach's traffic is 10-40 NM out (#260)
        txt = t.text if text is None else text
        if not txt:
            return
        from sizeup.atc_normalize import normalize
        txt = normalize(txt)     # the written form (#257: "RNAV Yankee 34", "TWORF", "cleared to land"); the raw text is kept
        w = self.atc
        if w is not None and w.handles(t.source):
            try:
                w.heard({"id": t.id, "source": t.source, "start": t.start, "end": t.end, "text": txt})
            except Exception as e:  # the pre-alerts must never stop the monitor
                log(f"atc: {t.id}: {type(e).__name__}: {e}")
        # ... and who is talking (#252, sizeup/atc_talkers.py: the callsign heard, matched to ADS-B; speech-derived)
        talkers = getattr(self.cad, "atc_talkers", None)
        rec = None
        if talkers is not None and talkers.handles(t.source):
            try:
                rec = talkers.heard({"id": t.id, "source": t.source, "start": t.start, "end": t.end, "text": txt,
                                     "carrier_db": getattr(t, "carrier_db", None)})
            except Exception as e:  # never stops the monitor
                log(f"atc talkers: {t.id}: {type(e).__name__}: {e}")
        # ... and an abnormal go-around built up over several transmissions (#369, sizeup/airport_watch.py)
        aw = getattr(self.cad, "airport_watch", None)
        if aw is not None and aw.enabled and self._kind.get(t.source) == "airband":
            try:
                aw.heard_atc({"id": t.id, "source": t.source, "start": t.start, "end": t.end, "text": txt}, rec)
            except Exception as e:  # never stops the monitor
                log(f"airport watch: {t.id}: {type(e).__name__}: {e}")

    def _keep_source(self, cid: str, audio: np.ndarray | None) -> None:
        """The exact audio speech-to-text was given (before the listening filter), kept with the
        clip for the same time so a re-run sees what the live pass saw."""
        if not self.clips_dir or audio is None or not len(audio):
            return
        try:
            pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
            (self.clips_dir / f"{cid}.src.wav").write_bytes(wav_bytes(pcm, RATE))
        except OSError:
            pass

    def _clip_pcm(self, cid: str) -> np.ndarray | None:
        """A clip's PCM as kept in memory (_keep_clip: int16, RATE), or None (the live A/B: never from disk)."""
        with self._lock:
            hit = self.clips.get(cid)
        return None if hit is None else hit[0]

    def clip(self, cid: str) -> bytes | None:
        # P25 ids carry trunk-recorder's timestamp ("307-1790954731.970_476112500.0-call_11-t2"):
        # dots are allowed, but nothing that could leave the clips folder.
        if not CLIP_ID.fullmatch(cid) or ".." in cid:
            return None
        with self._lock:
            hit = self.clips.get(cid)
        if hit is not None:
            return wav_bytes(hit[0], RATE)
        p = self.clips_dir / f"{cid}.wav" if self.clips_dir else None
        return p.read_bytes() if p and p.is_file() else None

    # -- radio events -----------------------------------------------------------------------------

    def _mdc(self, *audios) -> list[tuple[str, bool]]:
        """(radio ID, emergency) for each radio ID found in these pieces of audio, in order: MDC-1200 (Motorola,
        "6401") and FleetSync (Kenwood, "167-1002": radio/fleetsync.py). An emergency packet is the radio's
        emergency button (#128); MDC's emergency acknowledge (the console's answer) is not."""
        out: list[tuple[str, bool]] = []
        for b in audios:
            for h, e, _at in self._mdc_at(b):
                if (h, e) not in out:
                    out.append((h, e))
        return out

    @staticmethod
    def _mdc_at(b: np.ndarray) -> list[tuple[str, bool, float]]:
        """_mdc for one piece of audio, each ID with where its packet's sync begins (s into b): the live tap places an
        ID in its look-back or its buffer by it (radio/tap.py, #706). MDC-1200's first, then FleetSync's."""
        found: list[tuple[str, bool, float]] = []
        try:
            found += [(p.unit_hex, p.kind == "emergency", p.start_s) for p in mdc_decode(b, RATE)
                      if p.kind in ("pre-id", "post-id", "emergency")]
        except Exception:
            pass
        try:            # a long transmission: its first and last 3 s (where a radio sends its ID)
            edge = 3 * RATE
            for at, part in ([(0, b)] if len(b) <= 2 * edge else [(0, b[:edge]), (len(b) - edge, b[-edge:])]):
                found += [(p.id, p.emergency, at / RATE + p.start_s - len(fleetsync.SYNC) / p.baud)
                          for p in fleetsync.decode(part, RATE) if p.kind in ("pre-id", "post-id", "emergency")]
        except Exception:
            pass
        return found

    def _units(self, seg: Segment, found: list[tuple[str, bool]] | None = None) -> list[str]:
        """Who keyed up: MDC-1200 PTT-IDs in the bursts cut from the transmission's ends, and anywhere
        in the transmission itself (a burst the edge cut missed still names the radio; packets are
        CRC-checked, so this can't invent an ID)."""
        out: list[str] = []
        for hexid, emergency in (self._mdc(*seg.bursts, seg.audio) if found is None else found):
            name = self.cfg.mdc_aliases.get(hexid, hexid)
            name = f"{name} EMERGENCY" if emergency else name
            if name not in out:
                out.append(name)
        return out

    def _id_note(self, label: str, seg: Segment, units: list[str]) -> str:
        """Why an analog key-up has no radio ID, when it hasn't (#163; stored on the transmission, radio_traffic.id_note):

            undecoded   an MDC / FleetSync burst was there (both tones of a pair, well over the dead air: radio/fm.py
                        id_burst_frames) at the key-up (the live tap's window, pre-roll included) or at either end of
                        the carrier (the bursts the squelch cut off), or an MDC sync there failed its CRC: "ID not decoded"
            none        no burst anywhere in a strong transmission: the radio sent none ("No ID sent": PTT ID off in
                        its codeplug, a radio from elsewhere)
            weak        no burst, but the carrier quieted the hiss under NO_ID_MIN_QUIETING_DB: a burst may be lost in
                        the noise, so nothing is said either way
            ''          the squelch cut something data-like off an edge (most of it at 1000-2100 Hz) that isn't both
                        tones of a pair and has no MDC sync: a roger beep, or a burst too broken to tell. No claim.

        A burst anywhere else (mid-transmission) is not counted (a siren, a tone): it says nothing about the key-up."""
        if units:
            return ""
        floor = voice_floor_db(seg.audio)
        edge = int(ID_EDGE_S * RATE)        # a FleetSync 2400 burst (1200/2400 Hz): the squelch's edge cut leaves it
        seen = (self.tap.burst(label, seg.start, seg.end) or any(any(id_burst_frames(b, floor)) for b in seg.bursts)
                or any(any(id_burst_frames(x, floor)) for x in (seg.audio[:edge], seg.audio[-edge:])))
        bad = 0
        for b in seg.bursts:
            try:
                bad += sum(not p.crc_ok for p in mdc_decode(b, RATE, only_valid=False))
            except Exception:
                pass
        if seen or bad:
            log(f"{label}: radio ID burst heard but not decoded ({len(seg.bursts)} cut burst(s)"
                + (f", {bad} MDC sync hit(s) failed the CRC" if bad else "") + ")")
            return "undecoded"
        if seg.bursts:
            return ""
        return "none" if seg.quieting_db >= NO_ID_MIN_QUIETING_DB else "weak"

    def _keep_bursts(self, cid: str, seg: Segment) -> None:
        """The cut-off MDC bursts, next to the clip (same 12 h limit), so the ID can be decoded again."""
        if not self.clips_dir or not seg.bursts:
            return
        gap = np.zeros(RATE // 20, dtype=np.float32)
        audio = np.concatenate([x for b in seg.bursts for x in (np.asarray(b, np.float32), gap)])
        try:
            (self.clips_dir / f"{cid}.mdc.wav").write_bytes(wav_bytes((np.clip(audio, -1, 1) * 32767).astype(np.int16), RATE))
        except OSError:
            pass

    def _metric_tx(self, label: str, kind: str, seg: Segment, ids: bool = False, am: bool = False,
                   classified: bool = False, cont: bool | None = None, tones: bool = False) -> None:
        """A transmission's numbers for the hub's signal metrics (sizeup/cloud/metrics.py): a dict queued, nothing else;
        never in the way of the transmission. classified: a paging channel's, sorted by _page_metric_kind; tones: a tone
        pair or a lone tone heard in it (a weak page that lost its B tone too: the paging guard's Open ceiling counts
        only those)."""
        m = self.metrics
        if m is None:
            return
        try:
            m.tx(label, kind, seg, ids=ids, am=am, **({"classified": True} if classified else {}),
                 **({"cont": cont} if cont is not None else {}), **({"tones": True} if tones else {}))
        except Exception:  # noqa: BLE001 - a metric, never the radio path's problem
            pass

    def _segment_live(self, ch: Channel, seg: Segment) -> None:
        """_segment, then its live stream (if it was streamed, #986) told it was handled: the clips it became, or none."""
        try:
            self._segment(ch, seg)
        finally:
            self.live_audio.settle(seg)

    def _segment(self, ch: Channel, seg: Segment) -> None:
        if self._kind.get(ch.label) == "paging":
            return self._page_segment(ch, seg)
        if self._kind.get(ch.label) == "airband":
            return self._airband_segment(ch, seg)
        found = self._mdc(*seg.bursts, seg.audio)
        # An ID decoded live at key-up (radio/tap.py: a pre-ID the squelch cut off the segment) first, then
        # the segment's own (its edges, a post-ID at release): different ones are all kept, never one picked.
        pre = self.tap.ids(ch.label, seg.start, seg.end)
        found = pre + [x for x in found if x not in pre]
        units = self._units(seg, found)
        record = self.channel_pref(ch.label)["record"]
        id_note = "" if not record else self._id_note(ch.label, seg, units)
        # Weak signals: speech can sit only 2-6 dB over the dead air (FG1 bench, indoor antenna),
        # so nothing is skipped on energy. Everything is transcribed; a result that is one of
        # whisper's dead-air phrases ("Thank you.", "Yes.") on audio with no voice energy is a
        # mic click (stt.Transcriber), dropped in _transcribed.
        low_energy = speech_seconds(seg.audio) < MIN_SPEECH_S
        ids = list(dict.fromkeys(h for h, _e in found))
        self._metric_tx(ch.label, "burst" if seg.bursts and not np.any(seg.audio) else
                        "noise" if low_energy and not ids else "voice", seg, ids=bool(ids))
        for h in ids:
            self._heard(fm_system(h), h, at=seg.end, channel=ch.label)
        self.live.fm_segment(ch.label, ids, seg.start, seg.end)
        tid = f"{ch.label.replace(' ', '')}-{int(seg.start * 1000)}" if record else ""
        try:
            self._keyup_pool.submit(self._keyup, ch.label, seg, bool(ids), not low_energy, tid)   # after the close
        except RuntimeError:            # shut down (a flush at exit): no estimate, nothing else changes
            pass
        emergency = any(e for _h, e in found)        # the radio's emergency button (MDC / FleetSync, #128)
        live_key = self.tap.alarm_key(ch.label, seg.start, seg.end) if emergency else ""
        if not record:              # squelch, MDC IDs and "talking now" stay live; nothing is kept
            if emergency and not live_key:      # ... but the button still alarms (the tap missed it live)
                self._fm_emergency(ch.label, seg.start, found)
            return
        t = Traffic(f"{ch.label.replace(' ', '')}-{int(seg.start * 1000)}", ch.label, seg.start, seg.end,
                    "", status="pending", unit=", ".join(units), rig=self.radios.rig_mdc(ids), radio_id=", ".join(ids))
        t.low_energy = low_energy  # type: ignore[attr-defined]
        if (q := quality.segment_q(seg, "fm")) is not None:
            t.q = q                # type: ignore[attr-defined]  (#1071: how well this station heard it, radio/quality.py)
        mark_clip(seg, t.id, seg.start, seg.end)        # (#986: its live stream hands over to this clip)
        if (link := keyup_link(ch.label, seg)) is not None:
            t.keyup = link         # type: ignore[attr-defined]  (a piece of a recording cut at key-ups, radio/fm.py)
        if id_note:
            t.id_note = id_note    # type: ignore[attr-defined]
        self._keep_bursts(t.id, seg)
        t.raw_audio = seg.audio    # type: ignore[attr-defined]  (saved if it turns out to be a click)
        self._keep_clip(t.id, seg.audio, live="" if low_energy else ch.label)
        self._keep_source(t.id, seg.audio)
        if emergency:
            t.emergency = True                                   # type: ignore[attr-defined]
            t.emergency_via = self._via(found)                   # type: ignore[attr-defined]
            if live_key:
                t.alarm_key = live_key                           # type: ignore[attr-defined]  (the alarm raised at key-up)
            self._alarm_now(t)          # its clip now; one alarm per transmission (the key-up's, if there was one)
        self._stt(t, seg.audio, self.stt_engine(ch.label), ch.label)

    def _airband_segment(self, ch: Channel, seg: Segment) -> None:
        """A transmission on an airband channel (HPN ATC, #233): AM (no de-emphasis), no radio IDs, kept and transcribed
        like traffic (Settings > Radios: AWS by default). A weak carrier (sizeup/radio/am.py MIN_CARRIER_DB, 3 dB) is kept
        and playable but not transcribed: speech-to-text invents words from noise (shortfinal's rule); Re-transcribe can.
        A marginal one (under MARGINAL_DB, 6 dB) is transcribed and flagged (#257)."""
        self._metric_tx(ch.label, "voice", seg, am=True)
        if not self.channel_pref(ch.label)["record"]:
            return
        t = Traffic(f"{ch.label.replace(' ', '')}-{int(seg.start * 1000)}", ch.label, seg.start, seg.end, "", status="pending")
        mark_clip(seg, t.id, seg.start, seg.end)        # (#986: its live stream hands over to this clip)
        t.fm = False                                      # type: ignore[attr-defined]
        t.mhz = round(float(ch.mhz), 4)                   # type: ignore[attr-defined]  (the frequency it was heard on: #260)
        t.carrier_db = round(float(seg.quieting_db), 1)   # type: ignore[attr-defined]  (the tower's is steady: #252)
        if (link := keyup_link(ch.label, seg)) is not None:
            t.keyup = link                                # type: ignore[attr-defined]  (cut at a key-up, radio/am.py)
        # #270: the level, the floor and the voice's SNR of each transmission, sent to the hub with it (its traffic doc),
        # so a weak transmitter can be told from a missing one there; and one line here
        for k in ("carrier_dbfs", "snr_db", "opened"):
            if getattr(seg, k, None) is not None:
                setattr(t, k, getattr(seg, k))
        if getattr(seg, "tones", None):
            # #263: the tones notched out (not "tones": on a row that is a page's tone pair)
            t.notched_hz = list(seg.tones)                # type: ignore[attr-defined]
        if seg.hiss_db is not None:
            t.floor_dbfs = round(float(seg.hiss_db), 1)   # type: ignore[attr-defined]
        if (q := quality.segment_q(seg, "airband")) is not None:
            t.q = q                                       # type: ignore[attr-defined]  (#1071, radio/quality.py)
        log(f"{ch.label}: carrier {t.carrier_db:+.1f} dB over the floor"
            f" ({getattr(t, 'carrier_dbfs', '?')} / {getattr(t, 'floor_dbfs', '?')} dBFS), voice SNR "
            f"{'?' if getattr(t, 'snr_db', None) is None else f'{t.snr_db:.1f} dB'}, {seg.end - seg.start:.1f} s"
            + (", opened on a sustained weak carrier" if getattr(seg, "opened", "") == "sustained" else "")
            + (f", tones notched {', '.join(f'{f:g}' for f in seg.tones)} Hz" if getattr(seg, "tones", None) else ""))
        t.low_energy = speech_seconds(seg.audio) < MIN_SPEECH_S   # type: ignore[attr-defined]
        z, g = radio_voice_gain(seg.audio, deemph=False)
        self._keep_clip(t.id, z, processed=True)
        if not t.low_energy and not getattr(seg, "weak", False) and getattr(seg, "carrier_dbfs", None) is not None:
            self._learn_live(ch.label, t.id, g, z, carrier_dbfs=seg.carrier_dbfs)    # (#1050: its live gain)
        self._keep_source(t.id, seg.audio)
        if getattr(seg, "weak", False):
            t.stt = ""                                    # type: ignore[attr-defined]
            t.raw, t.confidence, t.status = "", None, "off"   # type: ignore[attr-defined]
            t.model = f"weak signal (carrier {seg.quieting_db:.1f} dB): not transcribed"   # type: ignore[attr-defined]
            return self._transcribed(t)
        # A marginal carrier (seg.marginal, #257) is transcribed like the rest: Amazon Transcribe answers nothing for
        # noise rather than invent words, and the row says the words may be wrong (sizeup/atc_talkers.py decorate)
        self._stt(t, seg.audio, self.stt_engine(ch.label), ch.label)

    def _page_segment(self, ch: Channel, seg: Segment) -> None:
        """A transmission on a paging channel: a new page, or (after a fade) more of the one before.
        A page shows as pending at once; it is finalised (_page_done) when the squelch's continuation
        window has passed (PageHold, GitHub #61), or at once when there is none. Static (_static_open): a "noise"
        metric only, as on a traffic channel: no page, no Radio row, no speech-to-text."""
        decoded = decode_tones(seg.audio, self.plan)
        if self._static_open(ch.label, seg, decoded):
            self._metric_tx(ch.label, "noise", seg, classified=True)
            self._static_dropped(ch.label, seg)
            return
        # (a new page keyed inside the last one's continuation window, its own tones: not a continuation, its level
        # at open is a page's own: PageHold makes it a page of its own too)
        self._metric_tx(ch.label, self._page_metric_kind(seg, decoded), seg, classified=True,
                        cont=bool(seg.cont and not decoded[0]), tones=bool(decoded[0] or decoded[1]))
        if not self.channel_pref(ch.label)["record"]:   # Settings > Radios: not recorded (receiver keeps running)
            log(f"{ch.label}: {assemble(ch.label, ch.mhz, seg, self.plan, *decoded).kind} not recorded "
                "(Record is off in Settings > Platform > Speech-to-text > Channel engines)")
            return
        done, touched = self.pagehold.add(ch.label, ch.mhz, seg, decoded)
        if seg.split and touched and not touched[0][1]:
            # a unit's key-up cut from a page (radio/fm.py keyups): who keyed it, as on a traffic channel
            found = self.tap.ids(ch.label, seg.start, seg.end)
            found += [x for x in self._mdc(*seg.bursts) if x not in found]
            ids = list(dict.fromkeys(h for h, _e in found))
            if ids:
                page = touched[0][0]
                page.radio_id = ", ".join(ids)          # type: ignore[attr-defined]
                page.unit = ", ".join(self._units(seg, found))   # type: ignore[attr-defined]
                for h in ids:
                    self._heard(fm_system(h), h, at=seg.end, channel=ch.label)
        finished = {id(p) for p in done}
        for page, joined in touched:
            mark_clip(seg, page.id, page.start, page.end)   # (#986: its live stream hands over to the page)
            # joined: the clip grows with the page (#1050: a page with tones and a voice-only one teach apart; any tone
            # heard, a continuation's too, makes it a page's)
            hz = _page_tone_hz(page)
            self._keep_clip(page.id, page.audio, protect=hz, live=ch.label, voice_only=not hz)
            if joined:
                continue
            log(f"{ch.label}: {page.kind} " + (", ".join(t.describe() for t in page.tones) or "voice"))
            if id(page) not in finished:
                self._show_page(page)                   # pending until its window passes
        for page in done:
            self._page_done(page)

    def _static_open(self, label: str, seg: Segment, decoded: tuple) -> bool:
        """A paging squelch open that is static, not a page (sizeup/channels.py PAGING_STATIC_MAX_S): no tone heard at
        all (decoded: decode_tones' pairs and every tone heard: a lone tone before a fade counts), under PAGING_SPEECH_S
        of speech, shorter than PAGING_STATIC_MAX_S, and its strongest quieting under channels.static_db(the running
        Open): Open + 4 dB, never over 15. Never a continuation (a page back after a fade), a piece cut at a key-up, or
        one with an ID burst: those stay what they were."""
        tones, heard = decoded
        if tones or heard or seg.cont or seg.split or seg.bursts or seg.end - seg.start >= channels.PAGING_STATIC_MAX_S:
            return False
        r = self._receiver(label)
        sq = getattr(r, "squelch", None)
        open_db = sq.params[0] if sq is not None and hasattr(sq, "params") else self.squelch_defaults(label)["open_db"]
        peak = seg.q_max if getattr(seg, "q_max", None) is not None else seg.quieting_db
        if peak >= channels.static_db(open_db):
            return False
        return speech_seconds(seg.audio) < channels.PAGING_SPEECH_S      # (last: the costliest look)

    def _page_metric_kind(self, seg: Segment, decoded: tuple) -> str:
        """A paging transmission's kind in the signal metrics (the station's page level, sizeup/cloud/metricsinsight.py):
        "tones_other" when its only content is a tone pair none of ours names (no speech after the last tone: a weak
        transmitter's periodic tone, #973, kept for learning, is no weak page); "noise" when it has no tone and no
        speech (a carrier or static kept as a row: 2 s or longer, or strong); else "page". A continuation with no tones of its own is "page"."""
        tones, heard = decoded
        if seg.cont and not tones:
            return "page"
        if tones:
            if self.paging.is_ours([n for t in tones for n in t.names]):
                return "page"
            after = seg.audio[int(min(len(seg.audio), (max(t.end for t in tones) + VOICE_GUARD_S) * RATE)):]
            return channels.TONES_OTHER if speech_seconds(after) < channels.PAGING_SPEECH_S else "page"
        if not heard and not seg.bursts and speech_seconds(seg.audio) < channels.PAGING_SPEECH_S:
            return "noise"
        return "page"

    def _static_dropped(self, label: str, seg: Segment) -> None:
        """A static open dropped: counted, and said in the log at most every STATIC_LOG_S (static comes in bursts)."""
        now = time.time()
        with self._lock:
            n = self._static_n[label] = self._static_n.get(label, 0) + 1
            said = self._static_said.get(label, 0.0)
            if now - said < STATIC_LOG_S:
                return
            self._static_said[label] = now
        peak = seg.q_max if getattr(seg, "q_max", None) is not None else seg.quieting_db
        log(f"{label}: static open dropped ({seg.end - seg.start:.1f} s, no tones, peak {peak:.1f} dB): "
            f"{n} since start, not a page")

    def _show_page(self, page: Page) -> None:
        with self._lock:
            if not getattr(page, "shown", False):
                page.shown = True  # type: ignore[attr-defined]
                self.pages.appendleft(page)

    def _page_done(self, page: Page) -> None:
        """A paging recording is complete: save it, send it to the hub, transcribe it."""
        note, audio = recording_note(page), page.audio     # (its PL is estimated after the page is sent: _page_pl)
        heard = self._page_heard(page)
        eng = self._stt_way(self.stt_engine(page.label), page.label) if heard else ""
        eng = "local" if eng == "local_bg" else eng         # (a page is never handed over as background work)
        page.stt = eng if eng in ("aws", "both") else ""  # type: ignore[attr-defined]
        if eng == "aws" and self.forwarding():
            page.status = "remote"          # the hub transcribes it (Amazon Transcribe)
        self._emit("page", self._page_doc(page), page.id)
        self._keyup_pool.submit(self._page_pl, note, audio)     # after the hub has it: never in its way
        if not heard:
            return
        self._keep_source(page.id, page.voice)
        self._stt(page, page.voice, eng, page.label)

    def _page_pl(self, note: str, audio) -> None:
        """The recording-end line with the CTCSS estimate of the page's audio (on the key-up pool, log only)."""
        try:
            log(f"{note} · {safe_pl_tag(audio)}")
        except Exception as e:  # noqa: BLE001 - a diagnostic: say so, never lose the line
            log(f"{note} · PL ? ({type(e).__name__})")

    def _release_pages(self, now: float | None = None) -> None:
        """Pages whose continuation window has passed (or is still being added to, while the squelch
        is open on the continuation): finalise them."""
        if not self.pagehold.held:
            return

        def busy(label: str) -> bool:
            r = self._receiver(label)
            # (a continuation that has closed but is still waiting for its worker, radio/fm.py SegmentWorkers: the page
            # isn't finished until it has been added to it)
            return r is not None and ((r.squelch.open and r.squelch.continuing) or r.pending(label))
        for page in self.pagehold.due(time.time() if now is None else now, busy):
            try:                       # (due() took them all out: one that fails must not take the others with it)
                self._page_done(page)
            except Exception as e:
                log(f"page hold: {page.label} page not finalised: {type(e).__name__}: {e}")

    def _page_heard(self, page: Page) -> bool:
        """A page just off the air (here, or on the hub from the station). False = tones only:
        nothing to transcribe (kept as the tones half of a page whose voice comes separately)."""
        self._show_page(page)
        self.paging.finished(page.label, page.id, page.end)   # the page going out live hands over to this one
        if any(not t.names for t in page.tones):
            self._unknown_tones(page)                   # once per page (the live display never logs)
        if page.carrier:
            # a carrier with nothing on it (radio/page.py Page.carrier): its row, never speech-to-text (on the hub too,
            # whatever the station sent), never the voice half of a tones-only page
            page.raw, page.confidence, page.status = "", None, "no_speech"
            page.stt, page.model = "", CARRIER_MODEL   # type: ignore[attr-defined]
            self._page_to_cad(page)
            self._save_page(page)
            return False
        self._page_to_cad(page)                         # a row in Radio, with play, from now on (#64)
        if page.tones:
            # The tones a voice-only transmission after this may belong to: the last tones heard, whoever's (#183: a
            # voice after West Harrison's tones-only page never takes Port Chester's from the one before it)
            self._last_tones_only = page if page.status == "no_voice" else None
        if page.status != "no_voice":
            return True
        self._save_page(page)
        return False

    def _unknown_tones(self, page: Page) -> None:
        """Pairs nobody's code matches, kept to be named later (data/westchester_tones.csv): the log, and
        a line per page in unknown_tones.jsonl next to the clips {at, channel, page, pairs, named}."""
        unknown = [t for t in page.tones if not t.names]
        log(f"  {page.label}: unknown tone pair(s) kept for learning: "
            + ", ".join(f"{t.a_hz:.1f}/{(t.b_hz or 0):.1f} Hz" for t in unknown))
        if not self.clips_dir:
            return
        row = {"at": round(page.start, 2), "time": tz.clock(page.start, "%Y-%m-%d %H:%M:%S"),
               "channel": page.label, "page": page.id,
               "pairs": [[round(t.a_hz, 1), round(t.b_hz, 1) if t.b_hz else None] for t in unknown],
               "named": [n for t in page.tones for n in t.names]}       # stacked with these (who else was paged)
        try:
            with open(self.clips_dir.parent / "unknown_tones.jsonl", "a") as f:
                f.write(json.dumps(row) + "\n")
        except OSError:
            pass

    def _page_to_cad(self, page: Page, replace: bool = True) -> None:
        """A page into the CAD's communications log: a row in Radio like any transmission (talker 60
        Control, its tone pairs, where the voice starts), so it plays there and from the event it opens. A pair from
        a page before this one's message (one recording of two pages, made before #183) is marked other_page: shown,
        never what makes the row ours (comms.page_kind)."""
        own = page.message_tones
        try:
            self.cad.record_traffic({"id": page.id, "start": page.start, "end": page.end, "source": page.label,
                                     "talkgroup": None, "unit": getattr(page, "unit", "") or ("60 Control" if page.tones else ""),
                                     "rig": "", "radio_id": getattr(page, "radio_id", ""),
                                     "text": page.raw, "status": page.status, "model": getattr(page, "model", ""),
                                     "quality": getattr(page, "quality", ""), "unclear_text": getattr(page, "unclear_text", ""),
                                     "tones": [{"a_hz": round(t.a_hz, 1), "b_hz": round(t.b_hz, 1) if t.b_hz else None,
                                                "names": list(t.names), "ours": self.paging.is_ours(t.names)}
                                               | ({} if any(t is m for m in own) else {"other_page": True})
                                               for t in page.tones],
                                     "tone_seq": list(getattr(page, "tone_seq", None) or []),
                                     "vocab_v": getattr(page, "vocab_v", "") or "",
                                     "voice_at": round(page.voice_offset_s, 2) if page.tones else None},
                                    replace=replace)
        except Exception as e:  # the CAD must never stop the monitor
            log(f"CAD: could not log a page: {type(e).__name__}: {e}")

    def _late_dup(self, call: Call) -> bool:
        """A call written while sizeup was down (#747, Call.late) that this app took before the restart after all (the
        ingest mark is written every few seconds: a crash between two writes): dropped, never a second row. Each of a
        call's key-ups is a row of its own (its id "<call id>-t<k>"; split "on" makes more of them, #647): one taken
        part way (a crash, or a handler that failed after its first parts) brings in only the parts not logged yet
        (call.late_taken: the ids left out). Rows of the call this cut doesn't make (cut otherwise before): all of it
        taken, as before. (#986) A call some of whose transmissions were taken as parts before the restart (Call.parts,
        from the ingest's journal and the store: _parts_before): its rows are named by transmission, so the rest is
        made by transmission (split_call's part_rest), never by comparing these ids; all of them taken: dropped."""
        if not getattr(call, "late", False):
            return False
        if call.parts:                                  # (_parts_before has added the store's)
            if call.turns and all(t.tx in call.parts for t in call.turns):
                log(f"p25: {call.label} {call.id}: from while sizeup was down, but taken before the restart: not again")
                self._drop_recorder_files(call, False)
                return True
            return False
        have = {t.id for t in list(self.store.loose) + [t for i in self.store.incidents for t in i.traffic]
                if t.id == call.id or t.id.startswith(f"{call.id}-t")}
        if not have:
            return False
        ids = [pc.id for pc in split_turns(call)] if call.audio is not None else [call.id]
        if have <= set(ids) and not set(ids) <= have:
            call.late_taken = have                       # type: ignore[attr-defined]
            log(f"p25: {call.label} {call.id}: from while sizeup was down, {len(have)} of its {len(ids)} key-ups taken "
                f"before the restart: the other {len(ids) - len(have)} now")
            return False
        log(f"p25: {call.label} {call.id}: from while sizeup was down, but taken before the restart: not again")
        self._drop_recorder_files(call, False)
        return True

    def _parts_before(self, call: Call) -> None:
        """(#986) A call that was going on when this sizeup started, with the per-transmission hand-off on
        (Call.straddles: one ending while sizeup was down, late, too): its transmissions taken as parts before the
        restart, rows "<id>-t<k>" in the store, go with Call.parts (as the ingest's journal's do), so its end never
        makes a second row of one, journal or not."""
        if not getattr(call, "straddles", False) and not (call.late and call.parts):
            return
        pre = f"{call.id}-t"
        have = {t.id[len(pre):] for t in list(self.store.loose) + [t for i in self.store.incidents for t in i.traffic]
                if t.id.startswith(pre)}
        ks = {int(x) for x in have if x.isdigit()}
        if ks:
            call.parts = frozenset(call.parts | ks)
            log(f"p25: {call.label} {call.id}: {len(ks)} of its transmissions taken before the restart: not again")

    def _part(self, call: Call) -> bool:
        """(#986) One transmission of a county call still going on (Call.part), as it ended: its row now, as the call's
        end would have made it, when its talkgroup is recorded. Anything else (Record off, kept only for an emergency
        window) is left to the call's end, as before. True: taken."""
        if not self.tg.record(call.talkgroup):
            return False
        self._call(call)
        return True

    def _part_system(self, rt, call: Call) -> bool:
        """(#986) The same for another system's call (_call_system): taken when its talkgroup's tier records it and no
        reception test could claim the call; else left to the call's end."""
        if self.reception.busy(rt) or call.encrypted or \
                self.tg.tier(call.talkgroup, rt.system.name) not in tiers.RECORDED:
            return False
        self._call_system(rt, call)
        return True

    def _call(self, call: Call) -> None:
        # late (#747): written while sizeup was down, ingested at this start. Its rows go to the radio log, speech-to-text
        # and the hub like any (t.late on each), and no pre-alert hears it (_atc, Comms.record / retext with "late": no
        # status hint, dispatch step, possible incoming or airport level; intel only on a source it pushes from, which
        # scores it at its air time and never pushes it, radio_traffic.late). The one exception is an emergency: its
        # button or a mayday still alarms and pushes (_alarm_now, _alarm), labelled late, at its own time
        # (alarms.late_note), and deduped with an alarm the same call or radio raised live before the restart
        late = bool(getattr(call, "late", False))
        part = call.part is not None           # (#986) one transmission as it ended: the call's end counts the call
        self._parts_before(call)
        if self._late_dup(call):
            return
        flagged = call.emergency or any(t.emergency for t in call.turns)    # trunk-recorder's flag on this call itself
        windows = self.cad.alarms.windows
        emergency, stuck, keep_record = flagged, "", flagged
        taken = getattr(call, "late_taken", None) or set()     # (#747) its key-ups logged before the restart
        if flagged and not taken:                    # (taken part way: its flag was counted then)
            # 5.2.0's flag is the call's, from the grant that opened it: its first key-up's radio (srcList's own
            # flags, when a later trunk-recorder fills them, name theirs)
            first = next((t for t in call.turns if t.src), None) if call.emergency else None
            turns = [t for t in call.turns if t.emergency and t.src] + ([first] if first is not None else [])
            pressed = list(dict.fromkeys(t.src for t in turns))
            ours = self._p25_ours(call, turns)
            v = windows.flag(call.talkgroup, pressed, call.end, self._flag_length(call), ours)
            if v["stuck"]:
                # Someone else's flag on call after call (#190): a radio left in emergency mode, or a talkgroup the
                # system holds in emergency. Raised once (its first flags); now it is ordinary traffic, kept only as
                # Record (or a window still running) says, and it renews nothing.
                emergency = False
                names = {t.src: t.talker for t in call.turns if t.src}
                stuck = (f"{call.label} (TG {call.talkgroup})" if v["stuck"] == "talkgroup"
                         else ", ".join(f"{names[r]} ({r})" if names.get(r) and names[r] != r else r for r in v["radios"]))
                keep_record = v["first"]                # its record: the one that showed it stuck, for audit
                if v["first"]:
                    log(f"p25: {call.label} {call.id}: emergency flag STUCK on {stuck}: not an emergency from now on "
                        f"(no new alarm, the window not renewed) until it has been quiet {STUCK_WITHIN_S // 60:.0f} min")
                    # its alarm marked now, whether or not this call is kept (here, or the hub: an "alarm" event that
                    # says it isn't one, carrying the mark)
                    mark = Traffic(call.id, call.label, call.start, call.end, "", status="pending",
                                   unit=", ".join(call.units), talkgroup=call.talkgroup, radio_id=", ".join(v["radios"]))
                    mark.emergency, mark.flag_stuck = False, stuck  # type: ignore[attr-defined]
                    mark.late = late  # type: ignore[attr-defined]
                    self._alarm_now(mark)
            else:
                log(f"p25: {call.label} {call.id}: EMERGENCY flag (radio {', '.join(call.units) or 'unknown'})"
                    + (f" (from while sizeup was down: raised {max(1, round((time.time() - call.end) / 60))} min late)"
                       if late else ""))
                # The emergency window (alarms.Windows): this talkgroup, and the radio that pressed it anywhere, kept
                # for [p25] emergency_window_min after this call (someone else's: at most WINDOW_MAX_KEPT calls).
                windows.open(call.talkgroup, call.label, pressed, call.end, ours=ours)
        kept = ""
        if not self.tg.record(call.talkgroup):  # switched off in the web app: dropped on arrival ...
            # ... but an emergency call is kept whatever the switch says (issue #128), and so is everything on its
            # talkgroup or from its radio until the window ends (All clear, or emergency_window_min later)
            why = "button" if emergency else windows.keeps(call.talkgroup, [t.src for t in call.turns if t.src], call.start)
            if not why:
                self.tg.seen(call.talkgroup, dropped=True)
                self._drop_recorder_files(call, keep_record)
                self._p25_live_clips(self.tg.county, call, [])
                return
            kept = "emergency"
            if not emergency:
                log(f"p25: {call.label} {call.id}: Record is off, kept: emergency window "
                    f"({'its talkgroup' if why == 'talkgroup' else 'the radio that pressed it'})")
        evidence = self._p25_evidence(call) if emergency else None
        if not part:
            self.tg.seen(call.talkgroup)
        for _name, (src, tag) in call.ids.items():      # radio ID <-> alias, kept for lookups without the alias
            self._heard("p25", src, tag, call.start, call.label)
        key = channels.tg_key(call.talkgroup)
        eng = self.stt_engine(key)
        made: list = []
        if call.audio is not None:
            # One row per key-up (issue #62): 60 Control and the unit it's talking to, a unit keying
            # twice, a radio with no ID; each piece is transcribed with only its own talker as the hint.
            for k, pc in enumerate(split_turns(call)):
                if pc.id in taken:
                    continue
                made.append(pc)
                t = Traffic(pc.id, call.label, pc.start, pc.end, "", status="pending", unit=pc.talker,
                            talkgroup=call.talkgroup, rig=self.radios.rig_p25(pc.pairs),
                            radio_id=", ".join(src for src, _t in pc.pairs if src))
                t.fm = False  # decoded P25 voice: no FM de-emphasis  # type: ignore[attr-defined]
                # the whole call it is a key-up of (= cad/comms.py split_call); a part's turn is its transmission's (#986)
                t.call_id, t.turn = call.id, (pc.turn if pc.turn is not None else k)  # type: ignore[attr-defined]
                t.pairs = pc.pairs  # (radio ID, alias) per talker, for the hub's own rig lookup  # type: ignore[attr-defined]
                if pc.q is not None:
                    t.q = pc.q  # (#1071) trunk-recorder's errors, frequency, radio ID ...  # type: ignore[attr-defined]
                if pc.via == GRANT_CUT:
                    t.cut = "grant"  # cut at a mid-call grant (#819): its talker is the granted radio  # type: ignore[attr-defined]
                if late:
                    t.late = True  # from while sizeup was down (#747): no pre-alert; an emergency alarms, labelled late  # type: ignore[attr-defined]
                self._keep_p25(self.tg.county, call, t.id, pc.audio)
                if kept:
                    t.kept = kept  # on a talkgroup switched off: kept for the emergency  # type: ignore[attr-defined]
                if pc.emergency and stuck:
                    t.flag_stuck = stuck  # flagged, but stuck (#190): its alarm is marked, once  # type: ignore[attr-defined]
                elif pc.emergency:
                    t.emergency = True  # the P25 emergency button (#128)  # type: ignore[attr-defined]
                    if evidence:
                        t.evidence = evidence  # trunk-recorder's call record, for audit  # type: ignore[attr-defined]
                    self._alarm_now(t)      # before speech-to-text: the alarm doesn't wait for the words
                if pc.stt and late and not flagged:   # (#747) after the live traffic in whisper's queue
                    self._stt(t, pc.audio, eng, key, late=True)
                elif pc.stt:
                    self._stt(t, pc.audio, eng, key)
                else:                   # under 0.25 s, or under 0.3 s with no voice (p25.MIN_STT_S): kept, not transcribed
                    t.raw, t.confidence, t.status, t.model = "", None, "no_speech", ""  # type: ignore[attr-defined]
                    t.stt = ""  # type: ignore[attr-defined]
                    self._transcribed(t)
        self._p25_live_clips(self.tg.county, call, made)
        self._drop_recorder_files(call, keep_record)  # sizeup's clip is the one copy kept

    def _call_system(self, rt, call: Call) -> None:
        """A finished call on another P25 system (#409, sizeup/radio/systems.py), by its talkgroup's tier
        (sizeup/tiers.py). Context only: never Main, never on our incident; its radio IDs are another system's, so
        never on one of our rigs; its emergency flags raise none of our alarms. Its radios are learned into the
        registry under their own system ("mrrs": heard rows, last heard, the talkgroup, the alias the system sent;
        never a unit), and each row's talker is the department's name for its radio (sizeup/cad/radios.py talker:
        an ID's label, its range's, the alias, else "unknown MRRS radio"), each split part by its own radio ID."""
        name, tg = rt.system.name, call.talkgroup
        part = call.part is not None                 # (#986) one transmission as it ended (_part_system checked it)
        self._parts_before(call)
        if self._late_dup(call):                     # (#747)
            return
        if not part and self.reception.on_call(rt, call):   # a reception test (#410): counted there, nothing of it kept
            self._p25_live_clips(name, call, [])
            return self._drop_recorder_files(call, False)
        tier = self.tg.tier(tg, name)
        if call.encrypted and tier in tiers.RECORDED:
            # the call says it was encrypted, whatever the file says of its talkgroup: nothing of it is kept
            log(f"p25 {name}: {call.label} {call.id}: encrypted call on a talkgroup listed as clear: not kept")
            tier = tiers.ACTIVITY
        if tier not in tiers.RECORDED:               # off, or encrypted (never recorded: nothing to keep)
            self.tg.seen(tg, dropped=True, system=name)
            self._drop_recorder_files(call, False)
            self._p25_live_clips(name, call, [])
            return
        if not part:
            self.tg.seen(tg, system=name)
        if name in radios_mod.OTHER_P25:             # its radios, as heard (recorded talkgroups only: never encrypted)
            for _talker, (src, tag) in call.ids.items():
                self._heard(name, src, tag if tag != src else "", call.start, call.label)
        info = rt.system.talkgroups.get(tg, {})
        key = sources.channel_key(name, tg)
        eng = "off" if tier == tiers.RECORD else channels.effective(
            dict(self.channel_pref(key), transcribe=True), self.aws_ok(key)[0])
        made: list = []
        if call.audio is not None:
            taken = getattr(call, "late_taken", None) or set()     # (#747) its key-ups logged before the restart
            for k, pc in enumerate(split_turns(call)):
                if pc.id in taken:
                    continue
                made.append(pc)
                talker = (self.radios.talkers(name, pc.pairs, pc.talker) if name in radios_mod.OTHER_P25 else pc.talker)
                t = Traffic(pc.id, call.label, pc.start, pc.end, "", status="pending", unit=talker,
                            talkgroup=call.talkgroup, rig="", radio_id=", ".join(src for src, _t in pc.pairs if src))
                t.fm = False  # type: ignore[attr-defined]
                t.pairs = pc.pairs  # (radio ID, alias) per talker: the hub names them from its own registry  # type: ignore[attr-defined]
                if pc.q is not None:
                    t.q = pc.q  # (#1071) trunk-recorder's errors, frequency, radio ID ...  # type: ignore[attr-defined]
                t.call_id, t.turn = call.id, (pc.turn if pc.turn is not None else k)  # type: ignore[attr-defined]
                if pc.via == GRANT_CUT:
                    t.cut = "grant"  # cut at a mid-call grant (#819): its talker is the granted radio  # type: ignore[attr-defined]
                # the row's source (#415): its system, never a talkgroup number alone; context, so never "ours"
                t.system, t.tier, t.ours = name, tier, False  # type: ignore[attr-defined]
                t.source_key = self._source_key(call.label, tg, name)  # type: ignore[attr-defined]
                # its service: the admins' for this source (Settings > Radios > Channels; its speech-to-text profile
                # and this station's page), else its file's (#409); service_auto, the file's, goes to the hub with it
                # (the hub applies the choice it has then: one put back to automatic meanwhile is not the row's)
                t.group = info.get("group") or ""  # type: ignore[attr-defined]
                t.service_auto = info.get("service") or "other"  # type: ignore[attr-defined]
                t.service = sources.overridden(t.source_key, t.service_auto)  # type: ignore[attr-defined]
                t.dept = info.get("department") or ""  # type: ignore[attr-defined]
                if getattr(call, "late", False):
                    t.late = True  # from while sizeup was down (#747): no intel pre-alert or push  # type: ignore[attr-defined]
                self._keep_p25(name, call, t.id, pc.audio)
                if pc.stt and getattr(call, "late", False):     # (#747) after the live traffic in whisper's queue
                    self._stt(t, pc.audio, eng, key, late=True)
                elif pc.stt:
                    self._stt(t, pc.audio, eng, key)
                else:
                    t.raw, t.confidence, t.status, t.model = "", None, "no_speech", ""  # type: ignore[attr-defined]
                    t.stt = ""  # type: ignore[attr-defined]
                    self._transcribed(t)
        self._p25_live_clips(name, call, made)
        self._drop_recorder_files(call, False)

    def _keep_p25(self, system: str, call: Call, cid: str, audio: np.ndarray) -> None:
        """A P25 row's clip and its source. (#1495) A part's gain is learnt for its talkgroup's live voice: a part is the
        transmission's own WAV, what the live tap sends; a whole call's WAV has been through ffmpeg's loudnorm."""
        z, g = radio_voice_gain(audio, deemph=False)
        self._keep_clip(cid, z, processed=True)
        self._keep_source(cid, audio)
        if self.live_p25 is not None and call.part is not None:
            self.live_p25.learn(system, call.talkgroup, cid, audio, g)

    def _p25_live_clips(self, system: str, call: Call, made: list) -> None:
        """(#1036 PR 3, radio/livep25.py ClipHandoff) The P25 live streams of this call's transmissions end with the
        clips they became (made: the pieces that became rows, in this part or at this call's end; [] at an end that
        kept nothing). Nothing without the live receiver; never in the way of the recording."""
        h = self.live_p25_clips
        if h is not None:
            h.call(system, call, made)

    def _p25_activity(self, source: str, minute: int, calls: int, radios: list[str]) -> None:
        """A minute's key-ups on an encrypted talkgroup (#409): to the radio log's activity table (the hub's, from a
        station). Never a transmission row: nothing of it is recorded."""
        if self.forwarding():
            return self._emit("activity", {"source": source, "minute": minute, "calls": calls, "radios": radios})
        try:
            self.cad.comms.activity(source, minute, calls, radios)
        except Exception as e:  # noqa: BLE001 - the CAD must never stop the monitor
            log(f"CAD: could not log activity on {source}: {type(e).__name__}: {e}")

    def talkgroups_state(self) -> list[dict]:
        """TalkgroupPrefs.state(), each row with a tier: its own (another system's), else what its switches amount to
        (sizeup/tiers.py derived; "tier_set": False: changed by Record / Transcribe, not by a tier)."""
        rows = self.tg.state()
        for r in rows:
            r["tier_set"] = r["tier"] is not None
            if r["tier"] is None:
                tx = bool(self.channel_pref(r["key"])["transcribe"])
                r["tier"] = tiers.derived(r["record"], tx, r["encrypted"])
                # the switches beside the tier (Settings > Radios): the county's Transcribe is its channel choice and
                # it has no Alerts (None: its pre-alerts are the intel packs', tiers.COUNTY_ALERTS)
                r["transcribe"], r["alerts"] = tx, None
            else:
                sw = tiers.switches(r["tier"])
                r["transcribe"], r["alerts"] = sw["transcribe"], sw["alerts"]
        return rows

    def p25_status(self) -> dict:
        """The station status's "p25" (Health's "<system> down"): {<system>: {state: ok | down | hung, since, reason}}
        for each P25 system this station runs: the county's while its job is expected, another while one of its jobs
        has a dongle and no reception test has it (trunk_recorder.p25_signal). {} with none."""
        out: dict[str, dict] = {}
        assigned = set((self.assign or {}).values())
        if self.recorder is not None and self.p25 is not None and (not self.shared or P25_MODE in assigned):
            if (sig := trunk_recorder.p25_signal(self.recorder)) is not None:
                out[sources.COUNTY] = sig
        for rt in self.systems.values():
            if rt.probe is not None:
                continue                                 # (#410) a reception test has it: a weak site is no outage
            if rt.running(assigned) and (sig := trunk_recorder.p25_signal(rt.recorder)) is not None:
                out[rt.system.name] = sig
        return out

    def p25_systems_state(self) -> list[dict]:
        """state()["p25_systems"] (#409): each other system with its jobs and dongles, what runs, its control channel,
        the unknown talkgroups seen on it and its encrypted activity. [] with none (the hub shows its station's)."""
        return [rt.state(self.assign) for rt in self.systems.values()]

    def reception_post(self, body: dict, by: str = "", tid: str = "") -> str | None:
        """POST /api/reception (#410): start, stop or annotate a reception test. None, or why not. by: who asked: kept
        HERE, in the CAD of record, under the test's id (for the activity row when it ends), never with the test
        itself: a station gets only the id the hub made (tid) and stores no person."""
        start = isinstance(body, dict) and body.get("action") == "start"
        if not reception.SAMPLE_ID.fullmatch(str(tid or "")):
            tid = uuid.uuid4().hex[:12] if start else ""
        err = self._reception_send(body, tid)
        if start and not err and by:
            self._reception_who(tid, str(by))
        return err

    def _reception_send(self, body: dict, tid: str) -> str | None:
        return self.reception.post(body, tid)

    def _reception_who(self, tid: str, by: str | None = None) -> str:
        """Who started test `tid` (by given: remember it; the last 80 are kept, in the CAD's own store)."""
        try:
            m = json.loads(self.cad.store.meta_get("reception_by") or "{}")
            m = m if isinstance(m, dict) else {}
            if by:
                m[tid] = by[:200]
                self.cad.store.meta_put("reception_by", json.dumps(dict(list(m.items())[-80:])))
            return str(m.get(tid) or "")
        except Exception as e:  # noqa: BLE001 - a log row's name, never in the way
            log(f"reception test: who started {tid} not kept: {type(e).__name__}")
            return ""

    def reception_state(self) -> dict | None:
        """GET /api/reception: the reception tests' state (admins: its history and sample list are never in the
        state everyone gets)."""
        return self.reception.state()

    def _reception_ended(self, t: dict) -> None:
        """A reception test is over (or its paused job is back at last): in the activity of who started it. On a
        station the hub writes it, from the station's report (sizeup/cloud/hub.py)."""
        by = "" if self.cfg.cloud_role == "station" else self._reception_who(str(t.get("id") or ""))
        if not by:
            return
        try:
            self.cad.activity.record(by, "action", "reception test", reception.ended_text(t), "",
                                     reception.restored_ok(t))
        except Exception as e:  # noqa: BLE001 - a log row, never in the way
            log(f"reception test: activity row not written: {type(e).__name__}: {e}")

    def reception_sample(self, sid: str) -> bytes | None:
        """GET /api/reception/sample?id=: a call a reception test captured, while it is kept."""
        return self.reception.sample(sid)

    def reception_sample_b64(self, sid: str) -> str:
        return self.reception.sample_b64(sid)

    def set_talkgroup_tier(self, tg: int, tier: str, system: str = "") -> str | None:
        err = self.tg.set_tier(int(tg), str(tier), system)
        if not err:
            log(f"talkgroup {system}:{tg} ({self.tg.name(int(tg), system)}): tier={self.tg.tier(int(tg), system)} "
                f"ours={self.tg.ours(int(tg), system)}")
        return err

    def _p25_ours(self, call: Call, turns) -> bool:
        """The flag is ours (alarms.counts_as_ours): its talkgroup is one of our fire channels, or the radio that
        flagged is on one of our rigs. Never second-guessed (Windows.flag)."""
        rig = self.radios.rig_p25([(t.src, t.tag or t.talker) for t in turns if t.src])
        try:
            return self.cad.alarms.counts_as_ours({"talkgroup": call.talkgroup, "source": call.label, "rig": rig})
        except Exception as e:  # noqa: BLE001 - when in doubt, ours: an emergency is never dropped for a lookup
            log(f"p25: {call.id}: ours? {type(e).__name__}: {e}")
            return True

    @staticmethod
    def _flag_length(call: Call) -> float:
        """How long the flagged key-up ran (5.2.0: the call's first; srcList's own flags: the longest of them), the
        whole call when the key-ups have no lengths: a routine-length one counts toward a stuck flag."""
        first = call.turns[0] if call.emergency and call.turns else None
        lens = [t.length for t in call.turns if (t.emergency or t is first) and t.length is not None]
        return max(lens) if lens else max(0.0, call.end - call.start)

    # -- the emergency alarms (sizeup/cad/alarms.py, #128) ------------------------------------------------

    def _alarm_recheck(self) -> None:
        """An emergency button not pushed is looked at again (alarms.push_decision): the CAD of record's."""
        threading.Thread(target=self.cad.alarms.watch, args=(self._stopping, lambda: not self.forwarding()),
                         name="alarm-recheck", daemon=True).start()

    # -- a heard mayday's second model (#1664, sizeup/cad/proof.py) ---------------------------------------

    def _mayday_ask(self, tid: str, info: dict) -> bool:
        """Another model for this one clip, off the caller's thread. False: there is none to ask."""
        steps = [] if self.forwarding() else self._mayday_steps(tid, info)
        if not steps:
            return False
        self._mayday_left[tid] = (info, steps, set())     # (the engines to try, those asked and not yet answered)
        threading.Thread(target=self._mayday_next, args=(tid,), name="mayday-check", daemon=True).start()
        return True

    def _mayday_steps(self, tid: str, info: dict) -> list:
        """The ways to another model than the one that wrote the text, the quickest first: each step(tid, info) is the
        engine's name when asked. (The station's whisper is too slow to be one.)"""
        return [self._mayday_aws] if stt_quality.engine_of(info["model"]) != "aws" and self.aws is not None else []

    def _mayday_next(self, tid: str, gone: str = "") -> None:
        """The next engine for a check's clip (gone: the one that just failed); none left and none still out: the
        alarms settle it with no second answer."""
        left = self._mayday_left.get(tid)
        if left is None:
            return
        info, steps, out = left
        out.discard(gone)
        while steps:
            step = steps.pop(0)
            try:
                if name := step(tid, info):
                    out.add(name)
                    return
            except Exception as e:  # noqa: BLE001 - the next one
                log(f"mayday check {tid}: {type(e).__name__}")
        if not out:
            self._mayday_none(tid)

    def _mayday_none(self, tid: str) -> None:
        self._mayday_left.pop(tid, None)
        try:
            self.cad.alarms.second(tid, None)
        except Exception as e:  # noqa: BLE001 - settle() does it when the wait is over
            log(f"mayday check {tid}: {type(e).__name__}")

    def _mayday_heard(self, tid: str, text: str, model: str, name: str) -> None:
        """A second model's words: to the alarms (which settle on them, late ones too), and kept beside the text."""
        if self.cad.alarms.second(tid, text, model):
            self._mayday_left.pop(tid, None)
        elif (left := self._mayday_left.get(tid)) is not None:       # (nothing to go on)
            left[1].clear()                             # (it answered: no other is asked, one already out is waited for)
            self._mayday_next(tid, name)
        if text.strip():
            self._set_alt(tid, text, model)

    def _mayday_aws(self, tid: str, info: dict):
        pcm = self._catchup_pcm(tid, info["key"], info["source"])
        if pcm is None or not self.aws.available(info["key"])[0]:
            return False
        # a stream of its own: never behind the channel's own transmissions
        self.aws.submit(info["key"], AwsJob("traffic", tid, info["key"], proof=True), pcm, lane="mayday")
        return "aws"

    def _mayday_proof(self, tid: str, how: str, text: str, model: str) -> None:
        self.cad.intel.mayday(tid, how, text)

    def _alarm(self, t: Traffic, text: str | None = None, model: str | None = None, replaced: bool = False,
               was: tuple[str, str] = ("", "")) -> None:
        """A transmission (new, or new text) to the alarms: the CAD of record raises them. A station forwarding
        to a hub doesn't (the hub does, from the same transmission). Another P25 system's (#409) raises none,
        whichever way it comes (new, a re-run's text, the hub's copy). A late one (#747: from while sizeup was down) still
        does, labelled late (the alarms dedupe it by its id, and by its radio at the time it was said)."""
        if self.forwarding() or getattr(t, "system", ""):
            return
        d = {"id": t.id, "start": t.start, "end": t.end, "source": t.source, "talkgroup": t.talkgroup, "unit": t.unit,
             "rig": t.rig, "radio_id": t.radio_id, "text": t.text if text is None else text,
             "emergency": bool(getattr(t, "emergency", False)), "via": getattr(t, "emergency_via", ""),
             "alarm_key": getattr(t, "alarm_key", ""), "stuck": getattr(t, "flag_stuck", ""),
             "late": bool(getattr(t, "late", False) or getattr(t, "late_fill", False)),
             # (#1664: which model wrote the text, the other engine's words, and whether this text replaced the row's)
             "model": str(getattr(t, "model", "") or "") if model is None else model,
             "alt": str(getattr(t, "alt_text", "") or ""), "alt_model": str(getattr(t, "alt_model", "") or ""),
             "replaced": replaced}
        if not d["alt"].strip() and was[0].strip():      # (#1697: what another engine read there before)
            d["alt"], d["alt_model"] = was
        if getattr(t, "late_fill", False):
            d["late_fill"] = True       # (#927: words that came long after air: labelled late; too old, a notice)
        d["unit"] = ", ".join(x.removesuffix(" EMERGENCY") for x in (t.unit or "").split(", ") if x)
        try:
            self.cad.alarms.on_traffic(d)
        except Exception as e:  # the alarms must never stop the monitor (it logs; the next text tries again)
            log(f"alarms: {t.id}: {type(e).__name__}: {e}")

    def _alarm_quiet(self, t: Traffic, words: str, model: str, was: tuple[str, str] = ("", "")) -> None:
        """The catch-up's words (#1697): to the alarms only when they hold an alarm phrase, by the alarms' own rules for
        late words (labelled late; too old to push, a notice or nothing; never twice for one transmission). Any other
        words of a caught-up clip set off nothing, its emergency button (alarmed at its close) neither. The same proof as
        a live one's (#1664). was: the row's text before and its model (another engine read the clip meanwhile): the
        second answer, when it is another model's."""
        try:
            if words and self.cad.alarms.says(words):
                self._alarm(t, words, model, replaced=True, was=was)
        except Exception as e:  # the alarms must never stop the monitor
            log(f"alarms: {t.id}: {type(e).__name__}: {e}")

    def _alarm_now(self, t: Traffic) -> None:
        """The emergency button (P25 at the end of its call; MDC / FleetSync at the key-up and again at the end
        of the transmission): raised here, or sent to the hub at once (an "alarm" event with its clip when
        there is one yet, ahead of the transcript). A late one (#747: from while sizeup was down) too: a firefighter in
        trouble during a restart is never left unalarmed; "late" goes with it and the alarm says so."""
        if self.forwarding():
            self._emit("alarm", {k: v for k, v in t.as_dict().items() if k not in ("pairs", "raw_audio")}
                       | {"pairs": [list(p) for p in getattr(t, "pairs", None) or []]},
                       t.id if self.has_clip(t.id) else None)
        else:
            self._alarm(t, "")

    @staticmethod
    def _via(found: list[tuple[str, bool]]) -> str:
        em = [h for h, e in found if e]
        return "FleetSync" if em and fm_system(em[0]) == "fleetsync" else "MDC"

    def _fm_emergency(self, label: str, since: float, found: list[tuple[str, bool]]) -> str:
        """An emergency packet on an analog channel (the live tap, at the key-up; or the end of a transmission
        that isn't kept): the alarm now. Its key is the carrier's; the finished transmission takes it over."""
        ids = list(dict.fromkeys(h for h, _e in found))
        em = [h for h, e in found if e]
        names = list(dict.fromkeys(self.cfg.mdc_aliases.get(h, h) for h in em + ids))
        key = f"{label.replace(' ', '')}-live-{int(since * 1000)}"
        t = Traffic(key, label, since, max(since, time.time()), "", status="pending", unit=", ".join(names[:1]),
                    rig=self.radios.rig_mdc(em or ids), radio_id=", ".join(em or ids))
        t.emergency, t.emergency_via = True, self._via(found)   # type: ignore[attr-defined]
        log(f"{label}: EMERGENCY button ({t.emergency_via}) from {', '.join(em)} at key-up")
        self._alarm_now(t)
        return key

    def _drop_recorder_files(self, call: Call, keep_record: bool | None = None) -> None:
        """trunk-recorder's WAV and JSON, once sizeup has its own clip. An emergency call's JSON is kept instead, in
        captures/emergency/ (janitor.EMERGENCY_KEEP_S, 90 days, like its alarm): the raw record to audit it by.
        keep_record: whether to (None: any flagged call; a stuck flag's: only the call that showed it stuck)."""
        if not self.clips_dir or not call.wav_path:  # without our own clip store, keep the originals
            return
        wav = Path(call.wav_path)
        meta = wav.with_suffix(".json")
        if keep_record is None:
            keep_record = call.emergency or any(t.emergency for t in call.turns)
        if keep_record:
            keep = self.clips_dir.parent / janitor.EMERGENCY_DIR
            try:
                keep.mkdir(parents=True, exist_ok=True)
                shutil.move(str(meta), str(keep / meta.name))
                log(f"p25: {call.id}: emergency call record kept: {keep / meta.name}")
            except OSError as e:
                log(f"p25: {call.id}: emergency call record not kept: {type(e).__name__}: {e}")
        for f in (wav, meta):
            try:
                f.unlink()
            except OSError:
                pass

    @staticmethod
    def _p25_evidence(call: Call) -> dict | None:
        """An emergency call's own record from trunk-recorder (its JSON: srcList with every radio ID and its emergency
        flag, freqList, the call's flags), carried with the flagged transmission to the CAD (radio_traffic.evidence)
        so it can be audited on the hub too; the lists at most EVIDENCE_LIST entries."""
        if not call.wav_path:
            return None
        meta = Path(call.wav_path).with_suffix(".json")
        try:
            d = json.loads(meta.read_text())
        except (OSError, ValueError):
            return None
        if not isinstance(d, dict):
            return None
        for k in ("srcList", "freqList"):
            if isinstance(d.get(k), list):
                d[k] = d[k][:EVIDENCE_LIST]
        d["file"] = meta.name
        return d

    def emergency_all_clear(self, tg=None, radio_ids=None) -> bool:
        """The alarm's All clear (from the hub, or this CAD): the emergency window on talkgroup tg and its radio(s)
        closed now, so a talkgroup switched off is dropped again. True when one was open here."""
        ids = [str(r) for r in radio_ids or [] if str(r).strip()]
        closed = self.cad.alarms.windows.clear(tg, ids)
        log(f"emergency window: all clear for TG {tg}" + (f", radio {', '.join(ids)}" if ids else "")
            + ("" if closed else " (none open here)"))
        return closed

    def _all_clear_sent(self, a: dict) -> None:
        """Alarms.on_clear: all-in-one, the window here is the alarms' own (closed already); a hub sends it on."""
        return None

    def _transcribed(self, item) -> None:
        self._transcribed_one(item)
        wait = (self._aws_wait.pop(getattr(item, "id", ""), None)
                if self._aws_wait and not isinstance(item, Rerun) else None)
        if wait is not None and getattr(item, "status", "") in ("done", "no_speech", stt_quality.UNCLEAR):
            self._aws_alt(item, *wait)          # "both": the local text is in; Amazon Transcribe's next

    def _transcribed_one(self, item) -> None:
        if isinstance(item, Traffic) and item.id in self._landed and item.status != "pending":
            return self._fill_pending(item)        # (station) landed "Transcribing" at its close: its text fills that row
        if isinstance(item, Traffic) and item.id in self._sent:
            log(f"speech-to-text: {item.id}: a second answer after its text went up: dropped")   # (#927: first wins)
            return
        if isinstance(item, Traffic):
            # any engine's words checked first (sizeup/stt_quality.py): a loop or noise is "unclear", its text ""
            item.raw, item.status, _q = self._screen(
                item, getattr(item, "raw", ""), item.status,
                model=str(getattr(item, "model", "") or "") or Path(self.cfg.stt_model).name)     # (as it is said below)
            item.text = getattr(item, "raw", "")
            # attach: the station's talkgroup choice when this came from one (hub); pairs: P25 talkers
            attach = item.__dict__.pop("attach", None)
            other = getattr(item, "system", "")          # another P25 system's (#409): never attached
            attach = (not other and (item.talkgroup is None or self.tg.main(item.talkgroup))) if attach is None \
                else bool(attach) and not other
            if item.talkgroup is not None:
                item.ours = attach  # type: ignore[attr-defined]   (in "Our calls", #415: the station's Main choice)
            pairs = item.__dict__.pop("pairs", None)
            if item.status == "no_speech":
                # A key-up with nothing said (mic click): still shown, as who keyed and when, with
                # its clip; just no transcript.
                item.text = ""
                with self._lock:
                    pl = self._keyup_pl.pop(item.id, None)
                log(f"{item.source}: key-up ({item.end - item.start:.1f} s, no speech"
                    + (f", {pl_text(pl)}" if pl else "") + ")"
                    + (f" · unit {item.unit}" if item.unit else ""))
            if hasattr(item, "raw_audio"):
                del item.raw_audio
            # which model wrote this text (the station's, when the hub replays it)
            item.model = getattr(item, "model", "") or Path(self.cfg.stt_model).name  # type: ignore[attr-defined]
            # its channel's terms put back (#879): beside the raw text before anything stores or reads it
            self._corr_put(item, self._corr_of(traffic_key(item), item.text))
            self._emit("traffic", dict(item.as_dict(), attach=attach, pairs=pairs), item.id)
            # (#927: a station's row at its close, loose, is written with its fill: one write of incidents.json)
            self.store.on_traffic(item, save=getattr(item, "transcript_pending", "") != "station")
            self._to_cad(item)
            if not getattr(item, "system", ""):      # another system's traffic (#409) raises none of our alarms
                self._alarm(item, getattr(item, "unclear_text", None) if item.status == stt_quality.UNCLEAR else None)
            self._atc(item)
            if item.status == stt_quality.UNCLEAR:      # (a late call's old words: never asked again, #747)
                self._unclear(item, traffic_key(item), quiet=bool(getattr(item, "late", False)))
            # (its words never in a log: CloudWatch, #419; a row still transcribing is said with its fill, #927)
            if item.status not in ("no_speech", "pending"):
                log(f"{item.source}: transmission {item.id} ({item.status}, {logscrub.said(item.text)})"
                    + (f" · unit {item.unit}" if item.unit and not other else ""))
            return
        if isinstance(item, Rerun):
            return self._rerun_done(item)
        page: Page = item
        page.model = getattr(page, "model", "") or Path(self.cfg.stt_model).name  # type: ignore[attr-defined]
        page.raw, page.status, _q = self._screen(page, page.raw, page.status)    # (never parsed when unclear)
        d = self._dispatch(page.raw)
        page.dispatch = d.as_dict() if d else None  # type: ignore[attr-defined]
        self._save_page(page)
        self._page_to_cad(page)                     # its text in the log (before an event links it)
        self._emit("page_text", self._page_doc(page))
        log(f"{page.label} {page.kind} {page.id}: {page.status}, {logscrub.said(page.raw)}"     # (never its words)
            + {True: " [read twice]", False: " [not read twice]"}.get(page.read_twice, ""))
        if page.status == stt_quality.UNCLEAR:
            self._unclear(page, page.label)
        if d is None:
            return
        # Ours by this page's own tones (#183): the group its message answers, never a page's before it
        depts = page.message_departments
        if len(page.message_tones) < len(page.tones):
            log(f"  {page.label}: tones of an earlier page in this recording left out: "
                + ", ".join(t.describe() for t in page.tones if not any(t is m for m in page.message_tones)))
        tones_half = None
        if page.kind == "voice" and not page.carrier:     # (a carrier with nothing on it never takes them)
            prev = self._last_tones_only
            if prev and prev.label == page.label and page.start - prev.end < SPLIT_PAGE_S:
                depts = prev.message_departments  # the voice half of a tones-only page
                self._last_tones_only = None
                tones_half = prev
        # Ours only by our tones (#80: never by the address or the units named); anything else stays a page
        # row in Radio and the feed (and a voice-only page is traffic too).
        inc = self._page_incident(page, depts, d, tones_half)
        if inc is None and page.kind == "voice":
            t = Traffic(page.id, page.label, page.start, page.end, page.raw)
            self.store.on_traffic(t)
            self._to_cad(t)
            return
        if inc is None and depts and not self.store.is_ours(depts):
            log(f"{page.label}: {', '.join(depts)} paged: not ours")

    # -- (station) a transmission on the radio timeline at its close, its text after (FIFO, #927) ---------------------

    def _pending_first(self, item) -> bool:
        """(station) Does this transmission, about to wait for this station's whisper, go up now as "Transcribing" (its
        text following as a fill)? Only to a hub that says it takes that (PENDING_CAP); an older hub gets the one event
        after the text, as before. A page never (its PageHold has its own way)."""
        if not isinstance(item, Traffic) or not self.forwarding() or item.id in self._landed:
            return False
        return PENDING_CAP in (getattr(self.link, "hub_caps", None) or ())

    def _land_pending(self, item: Traffic) -> None:
        """(station) The transmission to the hub now, at its close, with everything known but its words: its clip, talker
        and radio IDs, emergency flags, call and key-up, late. Status "pending", shown "Transcribing on the station
        (whisper)" there and "Transcribing" here; this station's own store and radio log get the row the same way. No
        alarm or pre-alert hears it (the button's alarm went up already: _alarm_now). Its text, when whisper gives it
        (or sheds it, or hands it to the pool), fills the same row (_fill_pending)."""
        item.raw, item.confidence, item.status, item.model = "", None, "pending", WHISPER_FALLBACK_STATION
        item.transcript_pending = "station"    # type: ignore[attr-defined]  (the text follows: the hub waits for it)
        try:
            self._transcribed_one(item)
        finally:
            item.__dict__.pop("transcript_pending", None)
        with self._landed_lock:
            self._landed[item.id] = None
            while len(self._landed) > LANDED_MAX:          # (a clip whisper never answered for: forgotten at last)
                self._landed.popitem(last=False)

    def _fill_pending(self, item: Traffic) -> None:
        """(station) The text of a transmission landed at its close: the same row filled in place, here (the store, the
        radio log) and on the hub (a "retext" with fill: never a second "traffic", which the hub drops). Whatever
        whisper made of it: words, no speech, an error, shed ("skipped"), or handed to the hub's pool. Once: a second
        answer for it (a stop handing on a clip whisper finished meanwhile) is dropped, as the hub keeps the first."""
        with self._landed_lock:
            if self._landed.pop(item.id, 0) is not None:
                return                                    # (its text went up already)
            self._sent[item.id] = None                    # (any later answer for it: dropped, stt_held says "sent")
            while len(self._sent) > LANDED_MAX:
                self._sent.popitem(last=False)
        item.text = getattr(item, "raw", "") or ""
        if item.status == "no_speech":
            item.text = ""
            with self._lock:
                pl = self._keyup_pl.pop(item.id, None)
            log(f"{item.source}: key-up ({item.end - item.start:.1f} s, no speech" + (f", {pl_text(pl)}" if pl else "")
                + ")" + (f" · unit {item.unit}" if item.unit else ""))
        if hasattr(item, "raw_audio"):
            del item.raw_audio
        if getattr(item, "model", "") in ("", WHISPER_FALLBACK_STATION):
            item.model = Path(self.cfg.stt_model).name   # type: ignore[attr-defined]
        pool = getattr(item, "transcript_pending", "") == "pool"
        item.__dict__.pop("transcript_pending", None)
        self.store.retext(item.id, item.text, item.status, getattr(item, "confidence", None), item.model)
        self._to_cad(item)
        self._emit("retext", self._fill_doc(item, pool))
        if item.status != "no_speech":         # (its words never in a log: CloudWatch, #419)
            log(f"{item.source}: transmission {item.id} ({item.status}, {logscrub.said(item.text)})"
                + (f" · unit {item.unit}" if item.unit and not getattr(item, "system", "") else ""))

    @staticmethod
    def _fill_doc(item: Traffic, pool: bool = False) -> dict:
        """The "retext" that fills a landed transmission (station-events' retext, `fill`): its words, status, model and
        engine, and what the single "traffic" event used to carry with them (its whisper wait and run, the prompt's
        time, the term list, "both", late); handed to the hub's pool: transcript_pending "pool" and its class."""
        d = {"id": item.id, "text": item.text, "status": item.status, "confidence": getattr(item, "confidence", None),
             "model": str(getattr(item, "model", "") or ""), "engine": STATION_WHISPER, "fill": True}
        if pool:
            d["transcript_pending"] = "pool"
        for k in ("stt_wait_s", "stt_run_s"):
            v = getattr(item, k, None)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                d[k] = v
        if getattr(item, "stt_class", ""):              # (whisper's class; handed to the pool: its class there, if one)
            d["stt_class"] = str(item.stt_class)
        if getattr(item, "stt_prompt_time", False):
            d["stt_prompt_time"] = True
        if getattr(item, "vocab_v", ""):
            d["vocab_v"] = str(item.vocab_v)
        if getattr(item, "stt", "") == "both":
            d["stt"] = "both"
        if getattr(item, "late", False):
            d["late"] = True
        return d

    def stt_held(self, ids) -> dict:
        """(station; the hub's call, #927, read only) After this process started again: which of these clips, sent at
        their close, it still has for whisper (saved at the stop and queued again, or new): held; whose text went up
        (or is about to: still in the outbox, from the process before this one too, #1697): sent; and the ones it doesn't
        know (lost with a crash): unknown, the hub marks them shed at once. Nothing is withdrawn.
        -> {held, sent, unknown}."""
        if not isinstance(ids, list) or len(ids) > HELD_MAX or not all(isinstance(x, str) for x in ids):
            raise ValueError(f"ids: a list of clip ids (at most {HELD_MAX})")
        out: dict[str, list[str]] = {"held": [], "sent": [], "unknown": []}
        with self._landed_lock:
            for cid in dict.fromkeys(ids):
                out["held" if cid in self._landed else "sent" if cid in self._sent else "unknown"].append(cid)
        outbox = getattr(self.link, "outbox", None)
        if out["unknown"] and outbox is not None:
            queued = outbox._ids_waiting("retext")      # (what the stopping process handed over, not on the hub yet)
            out["sent"] += [cid for cid in out["unknown"] if cid in queued]
            out["unknown"] = [cid for cid in out["unknown"] if cid not in queued]
        return out

    def _page_reread(self, page_id: str, d, picked: str = "") -> None:
        """A page's text read again (a re-run, Transcribe) that now says another location: its monitor incident takes the
        better reading (IncidentStore.reread) and the CAD matches it again (Cad.from_monitor: its own still-queued,
        untouched card joins the feed's incident, Sources.rematch_page). Nothing alerts; never raises. picked: what
        chose this reading over the page's other one (sizeup/pagepick.py): the card takes it (from_monitor)."""
        try:
            if self._page_test_reread(page_id, d):
                return
            inc = self.store.reread(page_id, d, picked=picked)
            if inc is not None:
                inc.picked = bool(picked)
                try:
                    self.cad.from_monitor(inc)
                finally:
                    del inc.picked
                self.cad.push_now()
        except Exception as e:  # the CAD must never stop the monitor
            log(f"CAD: could not match a page read again: {type(e).__name__}: {e}")

    def _page_test_reread(self, page_id: str, d) -> bool:
        """A page read again, where a test is in it (testnotice.py reread). True: dealt with."""
        with self._lock:
            page = next((p for p in self.pages if p.id == page_id), None)
        return page is not None and self.cad.tests.reread(      # words: the card from the reading that is no test
            self.store, page, d, lambda words: self._page_incident(page, page.message_departments,
                                                                   self._dispatch(words) if words else d))

    def _page_test_said(self, page_id: str, words: str) -> None:
        """A person's correction of a page noted as a test (testnotice.py said)."""
        self._page_test_reread(page_id, self._dispatch(words))

    def _page_incident(self, page: Page, depts: list[str], d, tones_half: Page | None = None):
        """The page into the monitor's incidents and, through it, the CAD's queue: only when its tones
        name one of ours (IncidentStore.on_page). Returns the incident, or None. A page that is only a test goes no
        further than its notice (sizeup/cad/testnotice.py, #1682)."""
        noted = self.cad.tests.has(page.id)
        if self.store.is_ours(depts) and not any(page.id in i.pages and i.status == "active" for i in self.store.incidents) \
                and self.cad.tests.take(page, depts, d, lambda: self.store._geocode(d, depts)):
            return None
        inc = self.store.on_page(page.id, depts, d, at=page.start, alone=noted)
        if inc:
            # (never its type, its address or its words in a log: an EMS type is a medical detail)
            log(f"INCIDENT {inc.id} · {inc.category or 'call'} · "
                f"{('location unconfirmed' if inc.geo.get('confirmed') is False else 'located') if inc.geo else 'no location'}"
                f" · {', '.join(inc.departments)}")
            try:
                ev = self.cad.from_monitor(inc)
                if ev and tones_half is not None:       # its tones came as a transmission of their own
                    self.cad.comms.link_pages(ev["id"], [tones_half.id])
            except Exception as e:  # the CAD must never stop the monitor
                log(f"CAD: could not open a pending incident: {type(e).__name__}: {e}")
            # on screen now: a page read by Amazon Transcribe or the GPU pool comes with no batch from the station
            self.cad.push_now()
        return inc

    # -- tone pairs named from the console (Settings "tones", #80) ------------------------------------------

    def _apply_named_tones(self) -> None:
        """The plan = the tone book (sizeup/cad/tonelist.py, #122): the config's codes read as entities (places +
        service), with the edits from Settings > Radios > Tones on them and the pairs named there, each pair named
        "Places · Service[ · Role]"; ours = the ours entities' names (+ the config's), the CAD's queue = PCFD's and
        Rye Brook's (monitor_names)."""
        self._tone_ov = self.cad.settings.tone_overrides()
        book = self.cad.settings.tone_book(self._tone_ov)
        self.plan.replace(book.codes())
        ours = book.ours_names()
        self.store.ours = ours
        self.paging.ours = {base_name(n) for n in ours}
        self.cad.monitor_names = {base_name(n) for n in book.monitor_names()}
        self._rematch_pages()

    def _rematch_pages(self) -> None:
        """The pages on screen matched against the plan as it is now (names learned since they were heard)."""
        with self._lock:
            for p in self.pages:
                self.plan.match_all(p.tones)

    def _match_pair(self, a_hz: float, b_hz: float | None) -> list[str]:
        return list(self.plan.match(ToneEvent("two_tone" if b_hz else "long_tone", a_hz, b_hz, 0.0, 0.0)).names)

    def tones_changed(self, page_id: str = "") -> None:
        """Settings: a pair was named (or its name removed). The plan changes at once, every page row with the
        pair says the name, and the page it was named from is read again (its tones now say who it was for,
        so a page of ours becomes a pending event)."""
        self._apply_named_tones()
        log("tone pairs named or edited from the console: " + (", ".join(
            f"{k} " + ("taken out" if v.get("deleted") else str(v.get("name") or tonelist.display(v.get("places") or [],
                                                                                                  v.get("service", ""), v.get("role", ""))))
            + (" (ours)" if v.get("ours") else "")
            for k, v in sorted(self._tone_ov.items())) or "none"))
        try:
            n = self.cad.comms.retag_pages(self._match_pair, self.paging.is_ours)
            if n:
                log(f"  {n} page row(s) in Radio say the name now")
        except Exception as e:  # the CAD must never stop the monitor
            log(f"CAD: could not retag the page rows: {type(e).__name__}: {e}")
        if page_id:
            self.reevaluate_page(page_id)
        self.channels_check_tones()

    def tone_list_source(self) -> tuple:
        """Settings > Data sources' Tone list row (sizeup/datasources.py tones_source): (the file, the codes now, its
        Reload: the file read again under the config's [[tones]], then applied as a Settings edit is)."""
        path = Path(self.cfg.tones_file) if self.cfg.tones_file else None

        def reload() -> bool:
            from sizeup.config import read_tones_file
            st = self.cad.settings
            codes = read_tones_file(path) + [c for c in st.base_tones if c.source == "config"]
            st.use_tone_list(codes, st.base_ours, st.unknown_log)
            self.tones_changed()
            return True
        return path, lambda: list(self.cad.settings.base_tones), reload if path is not None else None

    def channels_check_tones(self) -> None:
        """The hub sends the named pairs to the station with the channel choices (HubApp)."""

    def reevaluate_page(self, page_id: str) -> bool:
        """One page matched against the plan as it is now: its rows (Radio, the feed, the station page) show
        the names, and the page -> incident path runs again. False when there is no such page."""
        with self._lock:
            page = next((p for p in self.pages if p.id == page_id), None)
        if page is None:
            return False
        self.plan.match_all(page.tones)
        self._save_page(page)
        self._page_to_cad(page)
        if page.kind == "page" and page.status in ("done", "no_speech") and page.raw:
            d = self._dispatch(page.raw)
            if d is not None:
                page.dispatch = d.as_dict()  # type: ignore[attr-defined]
                self._page_incident(page, page.message_departments, d)
        return True

    def reread_tones(self, page_id: str) -> dict:
        """Settings "tones" reread (#115): the page's recording through the tone decoder again (a page decoded before
        a decoder fix), its pairs matched against the plan as it is now and the page read again (reevaluate_page:
        a page of ours queues its event). {pairs, sequence}. ValueError: no such page, or no recording of it."""
        with self._lock:
            page = next((p for p in self.pages if p.id == page_id), None)
        if page is None:
            raise ValueError(f"no page {page_id!r} here")
        wav = self.clip(page_id)
        audio = None
        if wav:
            import io
            try:
                with wave.open(io.BytesIO(wav)) as w:
                    if w.getframerate() == RATE and w.getsampwidth() == 2 and w.getnchannels() == 1:
                        audio = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768.0
            except (wave.Error, EOFError):
                audio = None
        if audio is None:
            raise ValueError("no recording of that page left (audio is kept 12 h)")
        tones, seq = decode_tones(audio, self.plan)
        before = [(round(t.a_hz, 1), round(t.b_hz, 1) if t.b_hz else None) for t in page.tones]
        page.tones, page.tone_seq = tones, seq
        if tones:
            page.kind = "page"
        log(f"{page.label}: page {page_id} tones re-read: " + (", ".join(t.describe() for t in tones) or "none")
            + f" (were {before})")
        self.reevaluate_page(page_id)
        return {"pairs": [{"a_hz": round(t.a_hz, 1), "b_hz": round(t.b_hz, 1) if t.b_hz else None, "names": list(t.names)}
                          for t in tones], "sequence": seq}

    def tone_names(self) -> dict:
        """GET /api/cad/tones: the pairs named here and what to pick from (#122): choices (every entity, the county's
        agencies: [{key, name, places, service, aliases, ours}]), places (one canonical list), services; names: the
        choices' names; ours: the ours entities'."""
        got = self.cad.settings.tone_choices()
        return {"named": self.cad.settings.tone_rows(), "names": [c["name"] for c in got["choices"]], **got,
                "ours": sorted(c["name"] for c in got["choices"] if c["ours"])}

    def _to_cad(self, t: Traffic, replace: bool = True) -> None:
        """A transmission into the CAD's communications log (linked to its rig's events)."""
        try:
            self.cad.record_traffic({"id": t.id, "start": t.start, "end": t.end, "source": t.source,
                                     "talkgroup": t.talkgroup, "unit": t.unit, "rig": t.rig, "radio_id": t.radio_id,
                                     "text": t.text, "status": t.status, "model": getattr(t, "model", ""),
                                     # unclear words (sizeup/stt_quality.py): shown dimmed, never the text
                                     "quality": getattr(t, "quality", ""), "unclear_text": getattr(t, "unclear_text", ""),
                                     "id_note": getattr(t, "id_note", ""),
                                     # the emergency button (#128), its raw call record, kept by its window
                                     "emergency": bool(getattr(t, "emergency", False)),
                                     "evidence": getattr(t, "evidence", None), "kept": getattr(t, "kept", ""),
                                     # (#747) from while sizeup was down: logged, never told to what alerts
                                     "late": bool(getattr(t, "late", False)),
                                     "vocab_v": getattr(t, "vocab_v", "") or "",     # the term list that biased it
                                     # (#879) its channel's terms put back, beside the raw text (_corr_put)
                                     **{k: str(getattr(t, k, "") or "") for k in stt_correct.NO_CORR},
                                     "cut": getattr(t, "cut", "") or "",     # (#819) cut at a mid-call grant
                                     # #409: the P25 system it was heard on ("": the county's, or FM) and its tier
                                     **self._row_source(t)},
                                    replace=replace)
        except Exception as e:  # the CAD must never stop the monitor
            log(f"CAD: could not log a transmission: {type(e).__name__}: {e}")

    def _source_key(self, label: str, talkgroup: int | None = None, system: str = "") -> str:
        """The radio log's source key of a transmission (radio_traffic.source, #409): a talkgroup's under its system
        (system "": the county's, by the name this station's talkgroups go by: self.tg.county), an analog channel's
        by its kind ("air:" an airband channel, else "fm:"). The one rule _row_source writes and channel_source reads
        a hub channel key back by (intel joins the two)."""
        if talkgroup is not None:
            return sources.p25(system or self.tg.county, int(talkgroup))
        return sources.fm(label, next((c.kind for c in self.cfg.channels if c.label == label), ""))

    def _row_source(self, t: Traffic) -> dict:
        """A transmission's source for the radio log (#409 / #415, sizeup/sourcekeys.py): {source_key, system, group,
        service, ours, dept, tier}. Another P25 system's row carries its own (App._call_system); the county's
        talkgroups and the analog channels are worked out here."""
        if getattr(t, "system", ""):
            # its service with no choice (service_auto; a station before that: its service, which never had one) and
            # the admins' choice of now over it (Comms.record applies it)
            auto = getattr(t, "service_auto", "") or getattr(t, "service", "")
            return {"source_key": getattr(t, "source_key", ""), "system": t.system, "group": getattr(t, "group", ""),
                    "service": sources.overridden(getattr(t, "source_key", ""), auto), "service_auto": auto,
                    "ours": False, "dept": getattr(t, "dept", ""),
                    "tier": getattr(t, "tier", "")}
        if t.talkgroup is None:
            kind = next((c.kind for c in self.cfg.channels if c.label == t.source), "")
            air = kind == "airband"
            return {"source_key": self._source_key(t.source), "system": "airband" if air else "analog",
                    "group": "Airband" if air else "Analog",
                    "service": sources.service(kind=kind or "traffic", key=sources.fm(t.source, kind)),
                    "service_auto": sources.service(kind=kind or "traffic"),
                    "ours": not air, "dept": "", "tier": ""}
        info = self.tg.info.get(t.talkgroup, {})
        return {"source_key": self._source_key(t.source, t.talkgroup), "system": self.tg.county,
                "group": info.get("group") or "",
                "service": sources.service(info.get("group") or "", key=sources.p25(self.tg.county, t.talkgroup)),
                "service_auto": sources.service(info.get("group") or ""),
                "ours": bool(getattr(t, "ours", self.tg.main(t.talkgroup))), "dept": "", "tier": ""}

    def _backfill(self) -> None:
        """Traffic saved before radio IDs were tied to rigs: the rig from its talker text, and every
        transmission still in the history into the communications log (ones already there are left)."""
        try:        # airband rows from before a row said so (#409's source columns): never analog, never "ours"
            fixed = self.cad.comms.fix_air([c.label for c in self.cfg.channels if c.kind == "airband"])
            if fixed:
                log(f"CAD: {fixed} earlier airband transmission(s) given their source")
        except Exception as e:  # noqa: BLE001 - the CAD must never stop the monitor
            log(f"CAD: airband sources not fixed: {type(e).__name__}: {e}")
        rows = list(self.store.loose) + [t for i in self.store.incidents for t in i.traffic]
        n = 0
        for t in rows:
            # (never another P25 system's row: its talkers are another agency's, never one of our rigs, whatever
            # its alias says; told by its system, or by its talkgroup for a row from before rows said so)
            other = t.talkgroup is not None and (
                sources.other_p25({"talkgroup": t.talkgroup, "system": str(getattr(t, "system", "") or "")})
                or t.talkgroup in sources.context_talkgroups())
            if not t.rig and t.unit and not other:
                rig, ids = self.radios.rig_for_names(t.unit, t.talkgroup is None, self.cfg.mdc_aliases)
                t.rig = rig
                t.radio_id = t.radio_id or ids
            if t.status != "pending":
                before = self.cad.comms.rev
                self._to_cad(t, replace=False)
                n += self.cad.comms.rev != before
        with self._lock:
            pages = list(self.pages)
        for p in pages:                                   # pages from before #64: rows in Radio too
            before = self.cad.comms.rev
            self._page_to_cad(p, replace=False)
            n += self.cad.comms.rev != before
        if n:
            log(f"CAD: {n} earlier transmission(s) added to the communications log")

    # -- who is talking now (FG1) ------------------------------------------------------------------

    def _watch_fm(self) -> None:
        """While a traffic channel's squelch is open it is "talking" (opened at once by the live tap,
        radio/tap.py, which also decodes the MDC pre-ID as the frames come in); this watcher ends it
        when the squelch closes, or when its dongle is switched to something else."""
        while not self._stopping.wait(LIVE_WATCH_S):
            try:
                self._watch_fm_once()
            except Exception as e:  # never let the indicator take anything down
                log(f"talking watcher error: {type(e).__name__}: {e}")
            try:
                self._release_pages()
            except Exception as e:
                log(f"page hold error: {type(e).__name__}: {e}")

    def _watch_fm_once(self, now: float | None = None) -> None:
        for r in list(self.receivers):
            label = r.channel.label
            if self._kind.get(label) != "traffic":
                continue
            sq = r.squelch
            # keyed: the carrier held min_open_s (radio/fm.py): a noise opening is never "talking"
            on = sq.open and bool(getattr(sq, "keyed", True)) and (not self.shared or label in self.assign.values())
            st = self._fm_live.get(label)
            if not on:
                if st is not None:
                    del self._fm_live[label]
                    self.live.fm_close(label)
                continue
            since = sq._start
            if st is None or st["since"] != since:
                st = self._fm_live[label] = {"since": since}
                self.live.fm_open(label, since)

    def _rejoined(self, raw: str) -> str:
        """A house number said twice and run together ("3003 000"), read as the one the map has (dispatch.rejoin)."""
        gaz = getattr(self, "gaz", None)
        if gaz is None:
            return raw
        try:
            from sizeup.geo.pagegeo import page_house_exists
            return rejoin(raw, page_house_exists(gaz, raw, ("Port Chester", "Rye Brook")))
        except Exception as e:  # noqa: BLE001 - the page as heard
            log(f"page: house number: {type(e).__name__}")
            return raw

    def _dispatch(self, raw: str):
        cad = getattr(self, "cad", None)              # the location qualifiers as said (Settings > Lists): the CAD's
        quals = cad.lists.qualifier_phrases() if cad is not None and getattr(cad, "lists", None) is not None else None
        d = parse(self._rejoined(raw), self.cfg.unit_departments, quals) if raw else None
        if d is not None:
            d.text = raw  # units dispatched name their department ("Engine 61" -> Port Chester FD)
            # "Engine 6158": Engine 61 and Engine 58 run together, split when the roster has both
            d.units = split_joined(d.units, self.cfg.unit_departments)
            named = list(d.units)   # said with the word ("Engine 61"): these name a department
            for n in d.numbers:  # "174, 175, Ladder 1": engines read without the word, if the roster has them
                u = f"Engine {n}"
                if u in self.cfg.unit_departments and u not in d.units:
                    d.units.append(u)
            for cs, name in self.cfg.unit_callsigns.items():  # chiefs by callsign: "2398 respond to ..."
                if re.search(rf"\b{cs}\b", raw) and name not in d.units:
                    d.units.append(name)
                    named.append(name)
            # A bare number is only a guess at an engine: shown with the page, but it doesn't make the page
            # some department's (2026-10-08: "16-10-191-22" read as Engine 16 and 191 queued a Rye call for PCFD).
            for u in named:
                dep = self.cfg.unit_departments.get(u)
                if dep and dep not in d.departments:
                    d.departments.append(dep)
        return d

    # -- speech-to-text re-runs ----------------------------------------------------------------------

    def _read_clip(self, name: str) -> np.ndarray | None:
        p = self.clips_dir / name if self.clips_dir else None
        if not p or not p.is_file():
            return None
        try:
            with wave.open(str(p)) as w:
                if w.getframerate() != RATE or w.getsampwidth() != 2:
                    return None
                return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768.0
        except (OSError, EOFError, wave.Error):
            return None

    def _rerun_audio(self, cid: str, fm: bool, voice_offset_s: float = 0.0) -> tuple[np.ndarray, bool] | None:
        """(audio, needs FM de-emphasis). The saved STT input when there is one; otherwise the saved
        listening clip (already de-emphasised and filtered; pages: tones cut off by voice_offset_s)."""
        src = self._read_clip(f"{cid}.src.wav")
        if src is not None:
            return src, fm
        with self._lock:
            hit = self.clips.get(cid)
        audio = hit[0].astype(np.float32) / 32768.0 if hit is not None else self._read_clip(f"{cid}.wav")
        if audio is None:
            return None
        return audio[int(voice_offset_s * RATE):], False

    def retranscribe(self, ids: list[str] | None = None, as_alt: bool = False) -> int:
        """Run speech-to-text again (ids=None: every recording still on disk, with the local model).
        Each one the way its channel says now (Settings > Radios > Engine): "aws" with Amazon Transcribe
        when it is set up here (else the local model, the reason kept for the result), "both" with AWS
        for the text and the local model for the alternative, otherwise the local model. as_alt: the
        hub's "both" re-run asking this station's whisper for the alternative. Every one finishes with
        a result on the transmission (rerun_at, rerun_result: changed | same | failed: why): the
        Re-transcribe menu item waits for it."""
        if ids is None or as_alt or self.aws is None or self.forwarding():
            return self._rerun_local(ids, as_alt)
        n, local, alt = self._rerun_split(ids)
        n += self._rerun_local(local) if local else 0
        if alt:
            self._rerun_local(alt, as_alt=True)
        return n

    def _find(self, cid: str):
        """(page or transmission, its channel key: "FG1", "South 2", "tg:307") or (None, "")."""
        with self._lock:
            page = next((p for p in self.pages if p.id == cid), None)
        if page is not None:
            return page, page.label
        t = next((t for t in list(self.store.loose) + [t for i in self.store.incidents for t in i.traffic] if t.id == cid), None)
        if t is None:
            return None, ""
        return t, traffic_key(t)

    def _rerun_pcm(self, item) -> np.ndarray | None:
        """A recording as Amazon Transcribe takes it (int16, 8 kHz), or None."""
        from sizeup.transcribe import pcm8k
        if isinstance(item, Traffic):
            got = self._rerun_audio(item.id, getattr(item, "fm", True))
        else:
            got = self._rerun_audio(item.id, True, item.voice_offset_s)
        return pcm8k(radio_voice(got[0], deemph=got[1], nr=False), RATE) if got else None

    def _rerun_split(self, ids: list[str]) -> tuple[int, list[str], list[str]]:
        """The ids whose channel is on AWS go to it now: (how many, the ones for the local model, the ones
        whose local text is the alternative ("both"))."""
        from sizeup.transcribe import is_context
        ok0, why0 = self.aws.available() if self.aws is not None else (False, "Amazon Transcribe isn't set up here")
        n, local, alt = 0, [], []
        for cid in dict.fromkeys(ids):
            item, key = self._find(cid)
            eng = self.channel_pref(key)["engine"] if item is not None else ""
            if sttroute.hub_aws(eng) and eng != "both" and not sttroute.pinned(eng).startswith(sttroute.STATION_PIN):
                eng = "aws"                     # (Auto, pinned AWS or a GPU worker: a person's re-run on AWS, as "aws")
            if eng not in ("aws", "both"):
                local.append(cid)
                continue
            ok, why = self.aws.available(key) if self.aws is not None and is_context(key) else (ok0, why0)
            pcm = self._rerun_pcm(item) if ok else None
            if pcm is None:
                self._rerun_note[cid] = f"AWS unavailable ({why if not ok else 'no recording for it here'})"
                local.append(cid)
                continue
            page = None if isinstance(item, Traffic) else item
            self.aws.submit(key, AwsJob("traffic" if page is None else "page", cid, key, page=page, rerun=True), pcm)
            n += 1
            if eng == "both":
                alt.append(cid)
        if n:
            log(f"speech-to-text re-run: {n} recording(s) to Amazon Transcribe")
        return n, local, alt

    def transcribe_now(self, ids: list[str]) -> int:
        """The hub's fallback for live clips Amazon Transcribe couldn't do (#195): the local model on them at
        live priority (pages, Fire/EMS 15 and the firegrounds first), not behind live traffic like a re-run."""
        return self._rerun_local(list(ids or []), live=True)

    def catch_up(self, specs: list) -> dict:
        """Shed clips caught up on the local model (sizeup/sttcatchup.py; the hub's call to its station): each
        {id, key, source, unit, start, service} queued as a re-run in the CATCHUP class, under every other clip and
        started only once no clip of ours has come in for a while (sizeup/stt.py). The transmission's own fields when
        it is still in memory, else the spec's (a station restarted since).
        -> {queued: [ids], refused: {id: why} (no recording here, too long: they stay skipped), hold: why none was
        taken now ("" = taken)}."""
        out: dict = {"queued": [], "refused": {}, "hold": ""}
        hold = self._update_waiting()
        if hold:                                           # an update never waits on the catch-up: it yields
            for item in self.stt.withdraw_catchup():
                self._catchup_forget(getattr(item, "id", ""))
            out["hold"] = hold
            return out
        for d in list(specs or [])[:CATCHUP_BATCH_MAX]:
            if not isinstance(d, dict):
                continue
            cid = str(d.get("id") or "")
            if not CLIP_ID.fullmatch(cid) or ".." in cid:
                continue
            with self._lock:
                if cid in self._rerun_ids:                 # here already (the last batch's, or a person's re-run)
                    out["queued"].append(cid)
                    continue
            if cid in self._landed:                        # (#927) still in whisper's queue for its first text: never twice
                out["refused"][cid] = "still waiting for whisper here (its text comes as ever)"
                continue
            t, key = self._find(cid)
            if t is not None and not isinstance(t, Traffic):
                continue                                   # (pages are never shed)
            key = key or str(d.get("key") or "")[:60]
            source = t.source if t is not None else str(d.get("source") or "")[:60]
            fm = getattr(t, "fm", None) if t is not None else None
            if fm is None:
                fm = not channels.is_tg(key) and self._kind.get(source) != "airband"
            got = self._rerun_audio(cid, bool(fm))
            if not got:
                out["refused"][cid] = "no recording on the station"
                continue
            if len(got[0]) / RATE > CATCHUP_MAX_CLIP_S:
                out["refused"][cid] = f"longer than {CATCHUP_MAX_CLIP_S:g} s"
                continue
            start = t.start if t is not None else d.get("start")
            job = Rerun(cid, "traffic", got[1], speech_seconds(got[0]) < MIN_SPEECH_S,
                        (t.unit if t is not None else str(d.get("unit") or ""))[:120],
                        float(start) if isinstance(start, (int, float)) else None, source_key=key,
                        service=(getattr(t, "service", "") if t is not None else str(d.get("service") or ""))[:16] or "",
                        catchup=True)
            with self._lock:
                if cid in self._rerun_ids:
                    out["queued"].append(cid)
                    continue
                self._rerun_ids.add(cid)
                self._catchup_ids.add(cid)
            self._rerun_note[cid] = CATCHUP_NOTE
            self.stt.submit(job, got[0], priority=CATCHUP)     # (dropped at once: _stt_dropped says so on its row)
            out["queued"].append(cid)
        if out["queued"]:
            log(f"speech-to-text catch-up: {len(out['queued'])} shed clip(s) queued")
        return out

    def _catchup_forget(self, cid: str) -> None:
        """A catch-up re-run taken back before it ran (an update is waiting): as if never asked, no try counted."""
        with self._lock:
            self._rerun_ids.discard(cid)
            self._catchup_ids.discard(cid)
        self._rerun_note.pop(cid, None)

    def _update_waiting(self) -> str:
        """The station's auto-update waiting for a quiet moment (or switching now): why the catch-up holds, else ""."""
        try:
            upd = self.station.updates.status().get("update") or {} if self.station is not None else {}
        except Exception:  # noqa: BLE001 - a status that can't be read is no reason to hold
            return ""
        return "a station update is waiting" if upd.get("state") in ("waiting", "updating") else ""

    # -- shed clips caught up (sizeup/sttcatchup.py): the CAD of record drives it, the station's whisper runs it ------

    def _catchup_make(self):
        from sizeup import sttcatchup
        comms = self.cad.comms
        oldest = sttcatchup.MAX_AGE_RANGE_H[1] * 3600.0
        return sttcatchup.CatchUp(settings=self.cad.settings.stt_catchup, may_run=self._catchup_may_run,
                                  pause=self._catchup_pause, scan=comms.shed_clips,
                                  caught=lambda since: comms.caught_up(since, since - oldest),
                                  route=self._catchup_route, whisper_ready=self._catchup_whisper_ready,
                                  aws_idle=self._catchup_aws_idle, to_whisper=self._catchup_whisper,
                                  to_aws=self._catchup_aws, give_up=self._catchup_give_up, log=log,
                                  to_pool=self._catchup_pool)

    def _catchup_pool(self, row: dict) -> tuple[bool, str]:
        """One shed clip to the GPU worker pool (the hub's, sizeup/sttpool.py): none here."""
        return False, ""

    def _catchup_may_run(self) -> bool:
        """All-in-one only: a station forwarding to a hub is caught up by the hub (its catch_up call). Under a lease
        (sizeup/fence.py): only while it is ours and fresh."""
        fence = getattr(self, "fence", None)
        return not self.forwarding() and (fence is None or fence.ok())

    def _catchup_pause(self) -> str:
        """Why nothing is caught up now ("" = go): fire work comes first, whichever engine would run the catch-up.
        An event of ours open (an emergency one: pending or active, or a page just queued), an alarm not yet
        acknowledged (either one created or updated in the last 12 h) or an emergency window open, a carrier open or someone talking on the station."""
        now = time.time()
        store = self.cad.store
        # (bounded: an event nobody closed or an alarm nobody acknowledged, untouched for CATCHUP_PAUSE_MAX_S, no longer
        # pauses it, so the catch-up can't starve for ever)
        cut = now - CATCHUP_PAUSE_MAX_S
        if store.one("SELECT 1 AS x FROM incidents i WHERE emergency = 1 AND ((status IN ('pending', 'active') "
                     "AND (created_at >= ? OR accepted_at >= ? OR EXISTS (SELECT 1 FROM events e WHERE e.incident_id = i.id "
                     "AND e.at >= ?))) OR (status = 'queued' AND created_at >= ?)) LIMIT 1",
                     (cut, cut, cut, now - CATCHUP_QUEUED_S)):
            return "an event is open"
        if store.one("SELECT 1 AS x FROM alarms WHERE ack_at IS NULL AND level = 'alarm' "
                     "AND (created_at >= ? OR updated_at >= ?) LIMIT 1", (cut, cut)):
            return "an alarm is open"
        if self.cad.alarms.windows.state(now):
            return "an emergency window is open"
        try:
            rows = self.radio_status()
        except Exception:  # noqa: BLE001 - a status that can't be read: not known to be quiet
            return "the radios' status isn't known"
        opened = [str(r.get("label")) for r in rows if r.get("open")]
        if opened:
            return "carrier open on " + ", ".join(opened)
        if self.live.state():
            return "someone is talking"
        return ""

    def _catchup_route(self, key: str) -> str:
        """aws | whisper | "" (not transcribed now): AWS only on another system's talkgroup (police) set to AWS while
        its own budget has room and is under CATCHUP_AWS_PCT of its month (the rest is for what is heard live),
        never our pool nor its reserve; otherwise the local model."""
        from sizeup.transcribe import is_context
        p = self.channel_pref(key)
        if not p.get("transcribe", True):
            return ""
        if ((p.get("engine") in ("aws", "both") or sttroute.hub_aws(p.get("engine", "")))
                and is_context(key) and self.aws is not None
                and self.aws.available(key)[0] and self.aws.context_budget()["pct"] < CATCHUP_AWS_PCT):
            return "aws"
        return "whisper"                       # (Auto · background: the stations first, #896; the hub puts the pool ahead)

    def _catchup_whisper_ready(self, after: float) -> tuple[bool, str]:
        from sizeup.sttcatchup import whisper_idle
        if getattr(self.whisper, "state", "ok") != "ok":
            return False, "whisper not ready"
        return whisper_idle(self.stt.stats())

    def _catchup_aws_idle(self, key: str) -> bool:
        return self.aws is not None and self.aws.open_jobs(key) == 0

    def _catchup_whisper(self, specs: list[dict]) -> dict | None:
        """{queued, refused, hold} (catch_up), None when the call itself failed (the hub: its station)."""
        return self.catch_up(specs)

    def _catchup_pcm(self, cid: str, key: str, source: str):
        """A shed clip as Amazon Transcribe takes it (int16, 8 kHz), or None."""
        from sizeup.transcribe import pcm8k
        got = self._rerun_audio(cid, not channels.is_tg(key) and self._kind.get(source) != "airband")
        return pcm8k(radio_voice(got[0], deemph=got[1], nr=False), RATE) if got else None

    def _catchup_aws(self, row: dict) -> tuple[bool, str]:
        """One shed clip to Amazon Transcribe (a context channel, its own budget): the re-run path (AwsJob rerun).
        (sent, why it never can be: no recording)."""
        cid, key = str(row.get("id") or ""), str(row.get("key") or "")
        if self.aws is None or not CLIP_ID.fullmatch(cid) or not self.aws.available(key)[0]:
            return False, ""
        pcm = self._catchup_pcm(cid, key, str(row.get("source") or ""))
        if pcm is None:
            return False, "no recording"
        self._rerun_note[cid] = CATCHUP_NOTE
        self.aws.submit(key, AwsJob("traffic", cid, key, rerun=True, catchup=True), pcm)
        return True, ""

    def _catchup_give_up(self, cid: str, why: str) -> None:
        """A shed clip that can never be caught up (no recording, too long): said on its row, counted as given up."""
        from sizeup.fence import FencedWrite
        from sizeup.sttcatchup import MAX_TRIES
        try:
            self.cad.comms.rerun_done(cid, f"failed: {why[:160]}; {CATCHUP_NOTE} try {MAX_TRIES}")
        except FencedWrite:     # not the leader any more (sizeup/fence.py): the catch-up stops (CatchUp.tick)
            raise
        except Exception as e:  # the CAD must never stop the monitor
            log(f"CAD: could not note a catch-up: {type(e).__name__}: {e}")

    def _rerun_local(self, ids: list[str] | None = None, as_alt: bool = False, live: bool = False) -> int:
        """The local model again on recordings still on disk (ids=None: all of them). Queued behind live
        traffic (live: as live traffic, for the hub's fallback); results replace the text and keep the old
        one in history."""
        want = set(ids) if ids is not None else None
        jobs: list[tuple[float, Rerun, np.ndarray]] = []
        seen: set[str] = set()
        promoted = 0
        if want is not None and not as_alt and not live:
            # one the catch-up holds, asked for by a person: now a re-run of theirs (RERUN: ahead of the context clips)
            with self._lock:
                mine = [c for c in want if c in self._catchup_ids]
            for cid in mine:
                item = self.stt.promote(lambda it, c=cid: isinstance(it, Rerun) and it.id == c)
                with self._lock:
                    self._catchup_ids.discard(cid)
                if item is not None:
                    item.catchup = False
                    self._rerun_note.pop(cid, None)
                promoted += 1                       # (running right now: its result is the one the person waits for)
        with self._lock:
            pages = [p for p in self.pages if p.status != "no_voice" and not p.carrier]
            busy = set(self._rerun_ids)
        for p in pages:
            if (want is None or p.id in want) and p.id not in busy and p.id not in seen:
                got = self._rerun_audio(p.id, True, p.voice_offset_s)
                if got:
                    jobs.append((p.start, Rerun(p.id, "page", got[1], start=p.start, as_alt=as_alt), got[0]))
                    seen.add(p.id)
        traffic = list(self.store.loose) + [t for i in self.store.incidents for t in i.traffic]
        keys: dict[str, str] = {}           # live: each one's channel, for its class (_stt_priority)
        for t in traffic:
            if (want is None or t.id in want) and t.id not in busy and t.id not in seen:
                keys[t.id] = traffic_key(t)
                got = self._rerun_audio(t.id, getattr(t, "fm", self._kind.get(t.source) != "airband"))
                if got:
                    low = speech_seconds(got[0]) < MIN_SPEECH_S  # same mic-click rule as the live pass
                    jobs.append((t.start, Rerun(t.id, "traffic", got[1], low, t.unit, t.start, as_alt=as_alt,
                                                source_key=keys[t.id], service=getattr(t, "service", "") or ""), got[0]))
                    seen.add(t.id)
        jobs.sort(key=lambda j: -j[0])  # newest first: what's on screen updates first
        with self._lock:
            if not self._rerun_ids - self._catchup_ids:  # a new batch: restart the progress count
                self.rerun = {"total": 0, "done": 0, "changed": 0, "failed": 0}
            n = promoted
            for _start, job, audio in jobs:
                key = keys.get(job.id, "")
                prio = RERUN if not live else self._stt_priority(job, key)
                if self.stt.submit(job, audio, priority=prio, channel=(key or None) if live else None, fallback=live):
                    self._rerun_ids.add(job.id)
                    n += 1
            self.rerun["total"] += n
        if n:
            log(f"speech-to-text re-run: {n} recording(s) queued")
        return n

    def _rerun_done(self, job: Rerun) -> None:
        text = job.raw if job.status == "done" else ""
        model = Path(self.cfg.stt_model).name
        changed = False
        if job.as_alt:
            if job.status != "error":
                self._set_alt(job.id, text, model)
        elif job.status != "error":
            # (a shed clip caught up hours later: its words are old, nothing that alerts hears them; intel only, on a
            # source it pushes from: scored at air time, pushed only while fresh)
            changed = self._retext(job.id, text, job.status, job.confidence, model, quiet=job.catchup,
                                   vocab_v=getattr(job, "vocab_v", ""),
                                   prompted=bool(getattr(job, "stt_prompt_time", False)))
            # (a restarted station no longer has the transmission to compare: a skipped clip with words now has changed)
            changed = changed or (job.catchup and bool(text))
        with self._lock:
            self._rerun_ids.discard(job.id)
            self._catchup_ids.discard(job.id)
            if not job.catchup:               # (a catch-up is no person's re-run: not in its progress)
                self.rerun["done"] += 1
                self.rerun["changed"] += changed
                self.rerun["failed"] += job.status == "error"
        if not job.as_alt:
            self._rerun_finish(job.id, "failed: speech-to-text error" if job.status == "error"
                               else "changed" if changed else "same", model)

    def _rerun_finish(self, cid: str, result: str, model: str = "") -> None:
        """A re-run is over, whatever came of it: changed | same | failed: why (and, after "; ", why it
        didn't run the channel's way). On the transmission (rerun_at, rerun_result) and the page, and to
        the hub (a "rerun" event): the Re-transcribe menu item shows it."""
        note = self._rerun_note.pop(cid, "")
        tail = f"; {CATCHUP_NOTE}"
        if note == CATCHUP_NOTE or result.endswith(tail):
            # a shed clip caught up: "changed; catch-up", and a failed try numbered on the CAD of record (the count is
            # the row's own: it outlives a restart and a handover)
            result = result.removesuffix(tail)[:240] + tail
            if result.startswith("failed") and not self.forwarding():
                try:
                    result += f" try {self.cad.comms.catchup_tries(cid) + 1}"
                except Exception:  # noqa: BLE001 - the count never stops the result
                    result += " try 1"
        else:
            if note and not result.startswith("failed"):
                note += ": the local model ran"
            result = (result + (f"; {note}" if note else ""))[:300]
        with self._lock:
            page = next((p for p in self.pages if p.id == cid), None)
        if page is not None:
            page.rerun_at, page.rerun_result = time.time(), result  # type: ignore[attr-defined]
        try:
            self.cad.comms.rerun_done(cid, result)
        except Exception as e:  # the CAD must never stop the monitor
            log(f"CAD: could not note a re-run: {type(e).__name__}: {e}")
        log(f"re-run {cid}: {result}" + (f" ({model})" if model else ""))
        self._emit("rerun", {"id": cid, "result": result, "model": model})

    def _set_alt(self, cid: str, text: str, model: str) -> None:
        """The alternative transcript ("both": the local model's next to AWS's), the text left as it is."""
        with self._lock:
            page = next((p for p in self.pages if p.id == cid), None)
        item = page if page is not None else next(
            (x for x in list(self.store.loose) + [x for i in self.store.incidents for x in i.traffic] if x.id == cid), None)
        alt = self._screen_alt(item, {"text": text, "model": model})
        text, model = alt["text"], alt["model"]
        if page is not None:
            page.alt_text, page.alt_model = text, model  # type: ignore[attr-defined]
            self._save_page(page)
            if self.cad.tests.has(cid):      # the other engine hears something else: a card (testnotice.py)
                self._page_test_reread(cid, self._dispatch(page.raw))
        self.store.set_alt(cid, alt)
        try:
            self.cad.comms.set_alt(cid, alt)
        except Exception as e:  # the CAD must never stop the monitor
            log(f"CAD: could not update the communications log: {type(e).__name__}: {e}")
        if text and not self.forwarding():      # (another engine's words: a second answer for a mayday check)
            try:
                self.cad.alarms.second(cid, text, model)
            except Exception as e:  # noqa: BLE001 - never in the way of the text
                log(f"mayday check {cid}: {type(e).__name__}")
        self._emit("alt_text", {"id": cid, **alt})

    # -- unclear transcripts (sizeup/stt_quality.py) -----------------------------------------------------------------

    @staticmethod
    def _clip_seconds(item) -> float | None:
        """The clip's length for the words-a-second check: a transmission's, a page's voice (after its tones)."""
        try:
            s = float(item.end) - float(item.start) - float(getattr(item, "voice_offset_s", 0.0) or 0.0)
        except (AttributeError, TypeError, ValueError):
            return None
        return s if s > 0 else None

    def _screen(self, item, text: str, status: str, language: str = "", model: str = "") -> tuple[str, str, dict]:
        """Any engine's words on the CAD of record (a station forwarding to a hub leaves it to the hub, which sees every
        engine's words): (text, status, {}) as they stand, or ("", "unclear", {quality, unclear_text}) for a loop, more
        words than the clip holds or whisper's stock phrase on noise (sizeup/stt_quality.py). The words are kept on the
        item apart from its text (shown dimmed, on hover), so nothing that reads the text acts on them: intel and its
        model, the pre-alerts, page parsing, incident matching, search. New words take the old flag off."""
        if item is not None and status != stt_quality.UNCLEAR:
            for k in ("quality", "unclear_text"):
                vars(item).pop(k, None)
        if status == stt_quality.UNCLEAR and item is not None:      # (a page or row read again: as it was)
            return text, status, {"quality": str(getattr(item, "quality", "") or ""),
                                  "unclear_text": str(getattr(item, "unclear_text", "") or "")}
        if status != "done" or not text or self.forwarding():
            return text, status, {}
        why = stt_quality.assess(text, self._clip_seconds(item) if item is not None else None, language,
                                 model or str(getattr(item, "model", "") or ""))
        if not why:
            return text, status, {}
        if item is not None:
            item.quality, item.unclear_text = why, text  # type: ignore[attr-defined]
        return "", stt_quality.UNCLEAR, {"quality": why, "unclear_text": text}

    def _screen_alt(self, item, alt: dict | None) -> dict | None:
        """The other engine's words ("both") through the same check: unclear ones are no alternative (the intel packs
        read it too), the model says why."""
        if alt is None or self.forwarding() or not str(alt.get("text") or ""):
            return alt
        why = stt_quality.assess(str(alt["text"]), self._clip_seconds(item) if item is not None else None,
                                 model=str(alt.get("model") or ""))
        if not why:
            return alt
        return {**alt, "text": ""}            # (its model kept as it is: an engine's name, sttfix keys on it)

    def _intel_pushes(self, cid: str, scored: bool) -> bool:
        """The radio pre-alerts push from this transmission's source (is_push_source), read from the CAD's row (a clip
        caught up hours later may no longer be in memory), and it has words for intel (scored: new words or old ones
        in memory; else the row's text before this retext). False for a page, or when it can't be told."""
        try:
            r = self.cad.store.one("SELECT channel, talkgroup, system, text FROM radio_traffic WHERE id = ?", (cid,))
            return bool(r) and bool(scored or r["text"]) and self._intel_source(r)
        except Exception:  # noqa: BLE001 - a source that fails: quiet, as before
            return False

    def _intel_source(self, r) -> bool:
        """A radio_traffic row's source ({channel, talkgroup, system}) is one the pre-alerts push from: is_push_source
        with its speech-to-text key and, for an analog channel, its kind (Comms.intel_pushes too)."""
        if r["talkgroup"] is None:
            return self.is_push_source(r["channel"] or "", getattr(self, "_kind", {}).get(r["channel"] or "", ""))
        return self.is_push_source(sources.channel_key(r["system"] or "", int(r["talkgroup"])))

    def _unclear(self, item, key: str, quiet: bool = False) -> None:
        """An unclear transcript on the CAD of record: said in the log (which engine, why; never its words). The hub asks
        another engine once (HubApp._unclear)."""
        log(f"speech-to-text {getattr(item, 'id', '')}: {stt_quality.label(getattr(item, 'quality', '')).lower()} "
            f"from {getattr(item, 'model', '') or 'unknown'}")

    @staticmethod
    def _traffic_of_row(r: dict) -> Traffic:
        """A transmission as the radio log has it (#927: one no longer in memory), for its alarm and ATC."""
        t = Traffic(str(r["id"]), str(r.get("channel") or ""), float(r.get("start") or 0.0), float(r.get("end") or 0.0),
                    str(r.get("text") or ""), status=str(r.get("status") or ""), unit=str(r.get("talker") or ""),
                    talkgroup=r.get("talkgroup"), rig=str(r.get("rig") or ""), radio_id=str(r.get("radio_id") or ""))
        t.emergency = bool(r.get("emergency"))                # type: ignore[attr-defined]
        if sources.other_p25(r):
            t.system = str(r.get("system") or "")             # type: ignore[attr-defined]
        return t

    def _retext(self, cid: str, text: str, status: str, confidence: float | None, model: str,
                alt: dict | None = None, why: str = "re-run", quiet: bool = False, vocab_v: str = "",
                prompted: bool = False, late: bool = False, language: str = "", reread_page: bool = True,
                picked: str = "") -> bool:
        """New text for a page or transmission already on screen (a re-run here, or one the station
        sent the hub, or Amazon Transcribe's), the old text kept in its history. True = the text changed.
        alt {text, model}: the other engine's transcript, kept to compare ("both"). quiet: a shed clip caught up
        (sizeup/sttcatchup.py): its words may be hours old, so the text, history and change log are written as ever
        but nothing that alerts hears it: no ATC or airport pre-alert, no status hint, possible incoming or dispatch step
        (Comms.retext notify=False), here and on the hub ("catchup" on the retext event); only the alarms, when the words
        hold an alarm phrase (#1697, _alarm_quiet: a mayday first read by the catch-up is still one), and intel, on a
        source it pushes from (Comms.retext intel=True), which scores it at its air time and pushes only while fresh
        (a row that had words and has none now: intel too, to withdraw them). vocab_v: the term
        list or vocabulary that biased the new text (sizeup/stt_terms.py), on the row and the event. late: a P25
        reread_page False: a page whose card is fixed (accepted, edited, a feed's): the words only, its incident's
        location never read again. picked: as _page_reread. late: a P25
        call from while sizeup was down (#747; the row's own t.late says so too): no pre-alert either (no ATC, and
        Comms.retext late: the per-incident radio log, and intel as above, which never pushes a late row), but its
        words still go to the alarms (a mayday that only
        AWS heard alarms, labelled late; the same transmission's alarm is updated, never raised twice); "late" on the
        retext event. language: the engine's detected language, when it said (sizeup/stt_quality.py)."""
        changed = False
        reread = None
        with self._lock:
            page = next((p for p in self.pages if p.id == cid), None)
        item = page if page is not None else next(
            (x for x in list(self.store.loose) + [x for i in self.store.incidents for x in i.traffic] if x.id == cid), None)
        had = item is not None and getattr(item, "status", "") == "done" and bool(
            getattr(item, "raw" if page is not None else "text", ""))
        was = (str(getattr(item, "text", "") or ""), str(getattr(item, "model", "") or ""))     # (what it said before)
        text, status, unclear = self._screen(item, text, status, language, model)    # (sizeup/stt_quality.py)
        if unclear and had:                  # a re-run (or a late engine) that looped never blanks clean words: they
            for k in ("quality", "unclear_text"):      # stay; only its run is kept (stt_runs, "unclear")
                vars(item).pop(k, None)
            log(f"{why} {cid}: {stt_quality.label(unclear['quality']).lower()} from {model or 'unknown'}: "
                "the text it had stays")
            return False
        alt = self._screen_alt(item, alt)
        # its channel's terms put back (#879), before the row is written; a page: never (its own parser reads it)
        corr = None if page is not None else self._corr_of(self._corr_key(cid, item), text)
        if isinstance(item, Traffic):
            self._corr_put(item, corr)
        if page is not None:
            if page.raw != text and (page.raw or page.status not in ("pending", "remote")):
                hist = list(getattr(page, "history", None) or [])
                hist.append({"text": page.raw, "at": time.time(), "model": getattr(page, "model", "") or ""})
                page.history = hist[-5:]  # type: ignore[attr-defined]
                changed = True
            page.raw, page.confidence = text, confidence
            page.rerun_at, page.model, page.vocab_v = time.time(), model, vocab_v  # type: ignore[attr-defined]
            if alt is not None:
                page.alt_text, page.alt_model = str(alt.get("text") or ""), str(alt.get("model") or "")  # type: ignore[attr-defined]
            page.status = "done" if text else stt_quality.UNCLEAR if unclear else "no_speech"
            d = self._dispatch(text)
            page.dispatch = d.as_dict() if d else None  # type: ignore[attr-defined]
            self._save_page(page)
            reread = d
        old = next((t.text for t in list(self.store.loose) + [t for i in self.store.incidents for t in i.traffic]
                    if t.id == cid), None)
        changed = changed or (old is not None and old != text)
        self.store.retext(cid, text, status, confidence, model, alt=alt)
        if page is not None and reread is not None and reread_page:
            self._page_reread(cid, reread, picked)
        t = next((x for x in list(self.store.loose) + [x for i in self.store.incidents for x in i.traffic]
                  if x.id == cid), None)
        late = late or bool(getattr(t, "late", False))
        # a catch-up's or a late row's words on a source the pre-alerts push from still reach intel (only intel: it
        # scores them at air time, pushes only while fresh, a late one never); everything else stays as it was. No
        # words (empty, unclear) on a row that had some: intel too, to withdraw what it scored from them
        intel = (quiet or late) and self._intel_pushes(cid, bool(text) or bool(old))
        try:
            self.cad.comms.retext(cid, text, status, model, alt, notify=not quiet, vocab_v=vocab_v, late=late,
                                  quality=unclear.get("quality", ""), unclear_text=unclear.get("unclear_text", ""),
                                  corr=stt_correct.columns(corr), intel=intel)
        except Exception as e:  # the CAD must never stop the monitor
            log(f"CAD: could not update the communications log: {type(e).__name__}: {e}")
        if t is not None and (text or unclear) and not quiet:
            # the words came later (Amazon Transcribe, a re-run); unclear ones still reach the alarms (a looped
            # "mayday" is never dropped), nothing else
            self._alarm(t, text or unclear["unclear_text"], model, replaced=bool(text))
            if not late and text:
                self._atc(t, text)
        elif t is not None and quiet:
            self._alarm_quiet(t, text or (unclear or {}).get("unclear_text", ""), model, was)
        if changed:
            # (no transcript's words are ever in a log: CloudWatch; #419 masked only another P25 system's)
            log(f"{why} {cid}: text changed ({logscrub.said(text)}{', unclear' if unclear and not text else ''}, "
                f"{model or '?'})")
        self._emit("retext", {"id": cid, "text": text, "status": status, "confidence": confidence, "model": model,
                              # (#927) the engine that wrote it, for the hub's choice between engines' texts
                              "engine": STATION_AWS if model.startswith(channels_model()) else STATION_WHISPER,
                              **({"stt_prompt_time": True} if prompted else {}),    # (whisper's prompt had its time, #727)
                              **({"alt": alt} if alt is not None else {}), **({"catchup": True} if quiet else {}),
                              **({"vocab_v": vocab_v} if vocab_v else {}), **({"late": True} if late else {})})
        if unclear and item is None and not quiet:     # (#927: a row no longer in memory, re-asked by its id)
            r = self.cad.store.one("SELECT * FROM radio_traffic WHERE id = ?", (cid,))
            if r is not None:
                item = self._traffic_of_row(r)
                item.quality, item.model = unclear.get("quality", ""), model    # type: ignore[attr-defined]
        if unclear and item is not None:
            self._unclear(item, traffic_key(item) if isinstance(item, Traffic) else str(getattr(item, "label", "")),
                          quiet=quiet or late)
        return changed


    # -- post-ASR vocabulary correction (#879, sizeup/stt_correct.py) ---------------------------------------
    stt_correct = None

    def _corr_of(self, key: str, text: str):
        """The text of record's correction on its channel (a stt_correct.Result; v PENDING: its list's matcher not built
        yet), None: off there, no list, no text. Never builds a matcher (Corrector.warm does, on the lists' thread)."""
        c = self.stt_correct
        if c is None or not text:
            return None
        return c.correct(text, key)

    def _corr_key(self, cid: str, item) -> str:
        """A transmission's channel key: its own, else its radio log row's (a row no longer held here)."""
        if isinstance(item, Traffic):
            return traffic_key(item)
        if self.stt_correct is None:
            return ""
        try:
            r = self.cad.store.one("SELECT channel, talkgroup, system FROM radio_traffic WHERE id = ?", (cid,))
            return stt_correct.row_key(dict(r)) if r is not None else ""
        except Exception:  # noqa: BLE001 - no key: no correction
            return ""

    def _corr_put(self, item, res) -> None:
        """The correction kept on the transmission (corr_text, corr_rules, corr_v), what _to_cad writes beside the raw
        text; the one before cleared (a new text). Nothing when this process corrects nothing (a station)."""
        if self.stt_correct is None and not getattr(item, "corr_v", ""):
            return
        cols = stt_correct.columns(res)
        for k in ("corr_text", "corr_rules", "corr_v"):      # (spelled out: tests/test_contracts_events.py reads them)
            setattr(item, k, cols[k])

    # -- per-channel speech-to-text (Settings > Radios, sizeup/channels.py) --------------------------------

    def channel_pref(self, key: str) -> dict:
        """{record, transcribe, engine} for "FG1" / "South 2" / "tg:307" (a talkgroup's record is its own switch)."""
        p = channels.pref(key, self._chan_ov, self.cfg.stt_aws_channels, self.cfg.stt_record_only, self.context_tg)
        if channels.is_tg(key):
            tsys, tgn = channels.tg_of(key)
            p["record"] = self.tg.record(tgn, tsys)
            tier = self.tg.tier(tgn, tsys)
            if tier is not None:                 # another system's talkgroup (#409): Transcribe is its tier's
                p["transcribe"] = tier in tiers.TRANSCRIBED
        return p

    def aws_ok(self, key: str | None = None) -> tuple[bool, str]:
        """Can Amazon Transcribe take audio now (from that channel: past the monthly limit the pages and
        Fire/EMS 15 keep it within the reserve)? Forwarding to a hub: what the hub last said (it runs it);
        else this process's own (the hub; all-in-one with [stt] aws and credentials)."""
        if self.forwarding():
            if key is not None and key in (self._hub_aws.get("deny") or ()):    # the police budget used up (PR 3)
                return False, str(self._hub_aws.get("deny_why") or self._hub_aws.get("why") or "")
            ok = bool(self._hub_aws.get("ok")) or (key is not None and key in (self._hub_aws.get("reserve") or ()))
            return ok, "" if ok else str(self._hub_aws.get("why") or "")
        if self.aws is None:
            return False, "Amazon Transcribe isn't set up here ([stt] aws): the local model is used"
        return self.aws.available(key)

    def stt_engine(self, key: str) -> str:
        """off | local | aws | both | auto | auto_bg | pin:<id>: what runs for this channel now ("aws" falls back to local
        without AWS; the selector's own engines have their own order: _stt_way). A county talkgroup an incident of ours
        is worked on now (sizeup/cad/opchannel.py) is transcribed, and by Amazon Transcribe while AWS can take it
        (within the monthly limit: never its reserve), like Fire/EMS 15; one on Auto · background goes Auto · priority."""
        p = self.channel_pref(key)
        if key in _promoted(self):
            eng = p.get("engine", "local")
            p = dict(p, transcribe=True, engine=channels.PIN_AWS if eng in ("local", "aws") else sttroute.AUTO
                     if eng in (sttroute.AUTO_BG, sttroute.AUTO_NORM) else eng)
        return channels.effective(p, self.aws_ok(key)[0])

    def _stt_way(self, eng: str, key: str) -> str:
        """What this process does with a clip of a channel on `eng` now, as an engine of before the selector (#875,
        sizeup/sttroute.py): the old ones as they are. A station: Auto · priority, a pinned GPU worker or another
        station "aws" (the hub routes it by the channel's choice: a GPU worker, AWS, then this station's whisper) while
        the hub said lately a GPU worker is ready or AWS can take it, else "local" at once (no round trip for nothing);
        pinned to this station "local"; Auto · background "local_bg": this station's whisper first, handed to the hub
        when its estimated wait is over the class's budget (_bg_over_budget: the hub places it on another station that
        can start it in time, else an idle GPU, else AWS within its budget, else back here). No hub (all-in-one): AWS
        when it can take it (never for background), else local."""
        if not sttroute.is_new(eng):
            return eng
        pin = sttroute.pinned(eng)
        if not self.forwarding():
            return "aws" if eng not in (sttroute.AUTO_BG, sttroute.AUTO_NORM) and self.aws_ok(key)[0] else "local"
        link = self.link
        if pin.startswith(sttroute.STATION_PIN) and pin.removeprefix(sttroute.STATION_PIN) == getattr(link, "station_id", None):
            return "local"
        if eng == sttroute.AUTO_BG:
            return "local_bg"
        gpu = link is not None and hasattr(link, "pool_gpu_ready") and link.pool_gpu_ready()
        if eng == sttroute.AUTO_NORM:          # Auto · normal: the hub's while a GPU is ready (it queues it after the
            return "aws" if gpu else "local_bg"   # priority work), else this station's whisper first, the hub's way once behind
        return "aws" if gpu or pin.startswith(sttroute.STATION_PIN) or self.aws_ok(key)[0] else "local"
        # (pinned AWS: "aws" too: the hub runs AWS, a GPU worker only when AWS can't take it)

    _promo_cache: tuple = (0.0, frozenset())

    def promoted_keys(self) -> frozenset:
        """The county talkgroups transcribed like ours now ("tg:N"): an incident of ours is worked on them
        (sizeup/cad/opchannel.py); and the channels a live highway-crash pre-alert promotes for a few minutes
        (sizeup/intel/engine.py promoted_since: "tg:N" or "p25:<system>:N"). A station: the hub's word
        (set_channel_prefs' aws.promote); the CAD of record: its own, read at most every PROMOTE_CACHE_S."""
        if self.forwarding():
            return frozenset((getattr(self, "_hub_aws", None) or {}).get("promote") or ())
        at, keys = self._promo_cache
        if at and time.monotonic() - at < PROMOTE_CACHE_S:
            return keys
        try:
            op = getattr(getattr(self, "cad", None), "opchan", None)
            keys = frozenset(channels.tg_key(tg) for tg in op.promoted()) if op is not None else frozenset()
        except Exception as e:  # noqa: BLE001 - none promoted then: the class it had
            log(f"speech-to-text: operating channels: {type(e).__name__}: {e}")
            keys = frozenset()
        keys = keys | frozenset(self.intel_promoted())
        self._promo_cache = (time.monotonic(), keys)
        return keys

    def intel_promoted(self) -> dict:
        """{channel key: since} a live highway-crash pre-alert promotes now (sizeup/intel/engine.py promoted_since);
        {} without an engine (a station: its engine is idle)."""
        eng = getattr(getattr(self, "cad", None), "intel", None)
        try:
            return dict(eng.promoted_since()) if eng is not None and hasattr(eng, "promoted_since") else {}
        except Exception as e:  # noqa: BLE001 - none then
            log(f"speech-to-text: intel promotion: {type(e).__name__}")
            return {}

    def promoted_changed(self) -> None:
        """An incident's operating channel came or went: read again at once (the hub pushes its station: HubApp)."""
        self._promo_cache = (0.0, frozenset())

    def _stt(self, item, audio: np.ndarray, eng: str, key: str, late: bool = False) -> None:
        """One transmission or page to speech-to-text the way its channel says (audio: whisper's 16 kHz input). late: a
        P25 key-up from while sizeup was down with no emergency (#747): whisper's RERUN class at the highest (_late_prio),
        so the live fire traffic after a restart never waits behind up to REPLAY_S of it."""
        eng = self._stt_way(eng, key)           # (the selector's engines as this process runs them now: #875)
        bg = eng == "local_bg" and not late and isinstance(item, Traffic)
        if eng == "local_bg":
            eng = "local"
        item.stt = eng if eng in ("aws", "both") else ""
        if self._late_prio(self._stt_priority(item, key), late) in (URGENT, HIGH, LIVE):
            self.stt.ours_heard()              # ours, whichever engine takes it (AWS too): the catch-up's quiet spell
        if eng == "off":                       # kept, not transcribed
            item.raw, item.confidence, item.status = "", None, "off"
            item.model = ""
            return self._transcribed(item)
        self._stt_input(item, audio, key)      # (station) the same audio for the hub's engines, queued, never made here
        if eng == "aws" and self.forwarding():
            # The hub runs Amazon Transcribe on the clip it gets: no whisper here.
            item.raw, item.confidence, item.status, item.model = "", None, "remote", channels_model()
            if isinstance(item, Traffic):
                item.transcript_pending = "aws"
                return self._transcribed(item)
            return self._save_page(item)
        if eng == "aws" or (eng == "both" and not self.forwarding()):   # (both, forwarding: the hub adds AWS)
            from sizeup.transcribe import pcm8k
            pcm = pcm8k(radio_voice(audio, deemph=getattr(item, "fm", True), nr=False), RATE)
            if eng == "aws":
                return self._aws_start(item, pcm, key)
            self._aws_wait[item.id] = (pcm, key)
        prio = self._late_prio(self._stt_priority(item, key), late)
        if bg:                                 # Auto · background (#896): here first, the hub's way once behind budget
            over = self._bg_over_budget(prio)
            if over and self._stt_offload(item, key, prio, f"background: whisper ~{over:.0f} s behind", bg=True):
                return
        elif eng == "local" and self._offload_now(prio, len(audio) / RATE) and \
                self._stt_offload(item, key, prio, "whisper behind here"):
            return                             # (#639 phase 2: another worker of the pool takes it now)
        if self._pending_first(item):
            self._land_pending(item)           # (#927) on the hub's radio timeline now; whisper's text fills it in place
        self.stt.submit(item, audio, prio, key)    # (dropped: _stt_dropped says so on it)

    @staticmethod
    def _late_prio(prio, late: bool):
        """A late clip's whisper class (#747): RERUN, or its own when that is lower still (a context talkgroup). Not live:
        never "behind", never stale, after every live clip; a late emergency is not demoted (its caller says late=False)."""
        return max(prio, RERUN) if late else prio

    def _offload_now(self, prio, seconds: float | None = None) -> bool:
        """(station) Hand this clip to the hub's pool now rather than queue it: a context class, this station's whisper
        OFFLOAD_WAIT_S behind, and the hub says a worker elsewhere could take it now (#639 phase 2)."""
        link = self.link
        if prio not in OFFLOAD_CLASSES or link is None or not self.forwarding() or not hasattr(link, "pool_has_room"):
            return False
        if prio in (CONTEXT, CONTEXT_FALLBACK) and not (hasattr(link, "pool_gpu_idle") and link.pool_gpu_idle()):
            return False                       # (police alert: only a GPU worker takes it; else it'd go to the catch-up)
        if not link.pool_has_room(seconds):
            return False
        st = self.stt.stats()
        return int(st.get("queued") or 0) * float(st.get("service_s") or 16.0) > OFFLOAD_WAIT_S

    def _bg_over_budget(self, prio) -> float:
        """(station) This station's whisper's estimated wait for a new clip (queued x its measured time per clip) when
        it is over the class's background budget (sttroute.bg_budget: the clip couldn't START in time here), else 0."""
        st = self.stt.stats()
        ahead = int(st.get("live") or 0) + (int(st.get("rerun") or 0) if prio >= RERUN else 0) \
            + (int(st.get("context") or 0) if prio >= CONTEXT_FALLBACK else 0) + (int(st.get("low") or 0) if prio >= LOW else 0)
        try:                                   # (+ the decode in progress)
            ahead += max(0, int(self.stt.busy()) - int(st.get("queued") or 0))
        except Exception:  # noqa: BLE001 - the queue alone then
            pass
        est = ahead * float(st.get("service_s") or 16.0)    # (never the catch-up's: it yields)
        return est if est > sttroute.bg_budget(prio) else 0.0

    def _stt_offload(self, item, key: str, prio, why: str, bg: bool = False) -> bool:
        """(station) A transmission to the hub's pool instead of this station's whisper (#639 phase 2): sent as
        transcript_pending "pool" with its clip (its STT input went up on its own lane already); the hub transcribes it
        on a pool worker, else AWS or this station's whisper later (the catch-up). False: the hub doesn't take them.
        bg: an Auto · background channel's, behind its budget here (the hub places it: another station, an idle GPU,
        AWS, else back here; any hub that takes handed-over clips)."""
        link = self.link
        if not isinstance(item, Traffic) or link is None or not self.forwarding():
            return False
        if not (link.pool_takes_bg() if bg and hasattr(link, "pool_takes_bg") else
                not bg and hasattr(link, "pool_takes") and link.pool_takes()):
            return False
        item.raw, item.confidence, item.status, item.model = "", None, "remote", "pool"
        item.transcript_pending = "pool"                       # type: ignore[attr-defined]
        item.stt_class = CLASS_NAMES.get(prio, str(prio)) if prio is not None else ""   # type: ignore[attr-defined]
        log(f"speech-to-text: {item.id} to the hub's pool ({why})")
        self._transcribed(item)
        return True

    def _stt_queue_file(self) -> Path | None:
        """Where a stop saves what still waits for whisper (_stt_handoff) and the next start finds it (_stt_resume)."""
        return self.clips_dir.parent / STT_QUEUE_FILE if self.clips_dir else None

    def _handover_ok(self, prio, item, fast_left: list | None = None) -> bool:
        """(station, stopping) Hand this clip to the hub's pool rather than save it for the next start: a pre-alert class
        (pages, Fire/EMS, airband, police alert) only while the hub said lately a GPU worker is idle and quick on them,
        one such clip per such worker (fast_left: [how many more], counted down here); any other while a worker
        elsewhere could take a clip this long now."""
        link = self.link
        if prio in (URGENT, HIGH, CONTEXT, CONTEXT_FALLBACK):
            if fast_left is None:
                return bool(link.pool_gpu_idle()) if hasattr(link, "pool_gpu_idle") else False
            if fast_left[0] <= 0:
                return False
            fast_left[0] -= 1
            return True
        return link.pool_has_room(max(0.0, float(getattr(item, "end", 0.0)) - float(getattr(item, "start", 0.0))))

    def _has_text(self, cid: str, item=None) -> bool:
        """This clip has its transcript already (a page read, a row with text or "no speech"): a saved entry for it is
        stale (whisper finished it while the station stopped)."""
        if item is not None and getattr(item, "status", "") in ("done", "no_speech", stt_quality.UNCLEAR) and (
                getattr(item, "raw", "") or getattr(item, "status", "") != "done"):
            return True
        try:
            r = self.cad.store.one("SELECT status FROM radio_traffic WHERE id = ?", (cid,))
        except Exception:  # noqa: BLE001 - no log here: not known
            return False
        return bool(r) and r.get("status") in ("done", "no_speech", stt_quality.UNCLEAR)

    def _stt_resume(self) -> int:
        """Starting: the clips a stop saved (_stt_handoff) queued again at their own class, each with its saved
        audio (its STT input, else its listening clip), transcribed and acted on as if just heard. How many."""
        f = self._stt_queue_file()
        if f is None or not f.is_file():
            return 0
        try:
            saved = json.loads(f.read_text())
        except (OSError, ValueError) as e:
            bad = f.with_suffix(".bad")
            log(f"speech-to-text: the saved queue can't be read ({type(e).__name__}): kept as {bad.name}")
            try:
                f.replace(bad)
            except OSError:
                pass
            return 0
        f.unlink(missing_ok=True)
        n = 0
        for e in saved if isinstance(saved, list) else []:
            try:
                cid = str(e.get("id") or "")
                if not CLIP_ID.fullmatch(cid):
                    continue
                if e.get("kind") == "page":
                    with self._lock:
                        item = next((p for p in self.pages if p.id == cid), None)
                    got = self._rerun_audio(cid, True, getattr(item, "voice_offset_s", 0.0)) if item else None
                else:
                    item = Traffic.from_dict(e["doc"]) if isinstance(e.get("doc"), dict) else None
                    got = self._rerun_audio(cid, bool(e.get("fm", True))) if item else None
                if item is None or got is None:
                    log(f"speech-to-text: saved clip {cid} has no recording here: not queued again")
                    continue
                if self._has_text(cid, item):
                    continue                           # (whisper finished it during the stop: never twice, no alarm again)
                item.fm = got[1]                                   # type: ignore[attr-defined]
                item.status = "pending"
                if isinstance(item, Traffic) and e.get("landed") is True:
                    with self._landed_lock:
                        self._landed[cid] = None                # (#927) its row is on the hub: the text fills it
                elif self._pending_first(item):
                    self._land_pending(item)                   # (#927) on the hub's timeline now, at its own time
                self.stt.submit(item, got[0], e.get("class") if isinstance(e.get("class"), (int, float)) else LIVE,
                                str(e.get("channel") or "") or None)
                n += 1
            except Exception as ex:  # noqa: BLE001 - the next one still goes
                log(f"speech-to-text: saved clip not queued again: {type(ex).__name__}: {ex}")
        if n:
            log(f"speech-to-text: {n} clip(s) saved at the last stop queued again")
        return n

    def _stt_input(self, item, audio: np.ndarray | None, key: str = "") -> None:
        """(station) The audio this transmission or page gets from speech-to-text, to the hub on its own lane, whichever
        engine takes it (sizeup/cloud/sttinput.py): the hub's engines then transcribe exactly what whisper does here.
        Only a reference is queued: the FLAC is made on the link's own low-priority thread, the pre-alert channels'
        first (_stt_lane)."""
        link = self.link
        if link is None or audio is None or not hasattr(link, "stt_input"):
            return
        try:
            link.stt_input(item, audio, self._stt_lane(item, key))
        except Exception as e:  # never in the radio path's way (the hub falls back to the clip)
            log(f"hub link: speech-to-text input for {getattr(item, 'id', '?')}: {type(e).__name__}: {e}")

    def _stt_lane(self, item, key: str) -> int:
        """Its priority in the STT input lane to the hub (#677, sizeup/cloud/sttinput.py), from whisper's own classes
        (_stt_priority): PRE the pre-alerts (a page; another system's talkgroup of the alert tier: PD dispatch), FIRE our
        fire traffic (URGENT: Fire/EMS 15, the firegrounds), NORMAL the airband (HIGH) and other live traffic, LOW a
        talkgroup heard only as context (dropped first when the outbox is pressed). The airband never outranks fire.
        An alert-tier talkgroup is PRE also when the pre-alerts push from it (PD dispatch: whisper's HIGH then)."""
        from sizeup.cloud import sttinput
        if not isinstance(item, (Traffic, Rerun)) or getattr(item, "kind", "") == "page":
            return sttinput.PRE
        p = self._stt_priority(item, key)
        if p in (CONTEXT, CONTEXT_FALLBACK) or App._stt_class(self, item, key) in (CONTEXT, CONTEXT_FALLBACK):
            return sttinput.PRE                                 # an alert-tier talkgroup
        if key.startswith("p25:") and key in _promoted(self):
            return sttinput.PRE                                 # a crash pre-alert's channel (sizeup/intel/engine.py)
        if p == URGENT:
            return sttinput.FIRE
        return sttinput.LOW if p == LOW else sttinput.NORMAL

    def _stt_priority(self, item, key: str) -> int:
        """The class (_stt_class), raised to HIGH at least for a source the radio pre-alerts push alerts from: their
        clips are never left in LOW and shed as context, whatever their display tier (police dispatch at HIGH, with the
        airband: under our pages and fire traffic). The station's queue and the hub's pool alike."""
        prio = App._stt_class(self, item, key)
        if prio <= HIGH:
            return prio
        try:
            push = self.is_push_source(key, self._kind.get(key, "") if hasattr(self, "_kind") else "")
        except Exception:  # noqa: BLE001 - a source that fails raises nothing
            push = False
        return HIGH if push else prio

    def is_push_source(self, key: str, kind: str = "") -> bool:
        """Do the radio pre-alerts push alerts from this source? key: the queue's channel key ("tg:307" the county's,
        "p25:mrrs:9212", a bare "FG1" / airband label). On the CAD of record: sizeup.intel.is_push_source (its engine's
        set, cached there, normalised as rows are keyed). On a station: the hub's set (set_stt_alert_keys), the key
        normalised the same way (sizeup.intel.engine.source_key). Never under a queue's lock."""
        if not self.forwarding():
            from sizeup import intel
            return bool(intel.is_push_source(key, kind))
        keys = self._stt_alert_from_hub
        if not keys:
            return False
        from sizeup.intel.engine import source_key
        return any(k in keys for k in source_key(key, kind))

    stt_alert_rev = 0                       # the revision of the alert sources this station has (set_stt_alert_keys)
    _stt_alert_from_hub: frozenset = frozenset()
    _push_cache: tuple = (0.0, frozenset(), 0)

    def _push_set(self) -> frozenset:
        """The push sources (row-style keys): a station's from the hub; the CAD of record's from the intel engine."""
        if self.forwarding():
            return self._stt_alert_from_hub
        return self._stt_alert_source()[0]

    def _stt_alert_source(self) -> tuple[frozenset, int]:
        """(keys, revision) from the intel engine's accessor (sizeup.intel.push_sources(): row-style keys, a stable
        revision, 0 = no engine), cached PUSH_CACHE_S; (frozenset(), 0) without one."""
        at, keys, rev = self._push_cache
        if time.monotonic() - at < PUSH_CACHE_S and at:
            return keys, rev
        try:
            from sizeup import intel
            fn = getattr(intel, "push_sources", None)
            keys, rev = fn() if fn is not None else (frozenset(), 0)
            keys, rev = frozenset(str(k) for k in keys), int(rev or 0)
        except Exception:  # noqa: BLE001 - no hook, no raised class
            keys, rev = frozenset(), 0
        self._push_cache = (time.monotonic(), keys, rev)
        return keys, rev

    def set_stt_alert_keys(self, keys, rev) -> dict:
        """(station) The hub's alert sources (a call job): kept in memory (a restart reports revision 0, and the hub
        sends them again). {ok, rev}."""
        if not isinstance(keys, list) or len(keys) > 500 or not isinstance(rev, int) or isinstance(rev, bool):
            raise ValueError("keys: a list of source keys; rev: a number")
        self._stt_alert_from_hub = frozenset(str(k)[:64] for k in keys if isinstance(k, str))
        self.stt_alert_rev = rev
        log(f"speech-to-text: {len(self._stt_alert_from_hub)} pre-alert source(s) from the hub (rev {rev}): HIGH at least")
        return {"ok": True, "rev": rev}

    def _stt_class(self, item, key: str) -> int:
        """The whisper queue's class (strict, sizeup/stt.py, #300): pages, Fire/EMS 15 and the firegrounds first
        (URGENT), the airband pre-alerts (HIGH), other live traffic (LIVE), and last a talkgroup heard only as
        context (LOW: not "main" in Settings > Radios), which is shed when whisper is behind."""
        if not isinstance(item, (Traffic, Rerun)) or getattr(item, "kind", "") == "page" or key in STT_FIRST:
            return URGENT
        if key in _promoted(self):             # a county talkgroup an incident of ours is worked on now (opchannel.py)
            return promoted_class(key)         # (another system's: a crash pre-alert's, HIGH: never beside Fire/EMS 15)
        if key in AIRBAND_FIRST:
            return HIGH
        if channels.is_tg(key) and (tier := self.tg.tier(*channels.tg_of(key)[::-1])) is not None:
            # another system's talkgroup (#409): by its tier, in classes under every one of ours and shed when
            # they wait (sizeup/stt.py CONTEXT): fire traffic never queues behind police. One set to AWS that AWS can't
            # take now (its own budget used up, radio-intel PR 3): whisper is its only text, CONTEXT_FALLBACK
            if tier != tiers.ALERT:
                return LOW
            return CONTEXT_FALLBACK if self._aws_fallback(key) else CONTEXT
        if channels.is_tg(key) and not self.tg.main(*channels.tg_of(key)[::-1]):
            return LOW
        return LIVE

    def _aws_fallback(self, key: str) -> bool:
        """A channel set to AWS (or both) that AWS can't take now: whisper is all it gets."""
        return sttroute.hub_aws(self.channel_pref(key).get("engine", "")) and not self.aws_ok(key)[0]

    def _stt_dropped(self, item, why: str) -> None:
        """The whisper queue dropped or skipped it (sizeup/stt.py SttQueue, #195): it says so ("Transcription
        failed", the reason in its model line), never left "Transcribing"; Re-transcribe can still run it."""
        log(f"speech-to-text: {getattr(item, 'id', '?')} not transcribed: {why}")
        if isinstance(item, Rerun):
            with self._lock:
                had = item.id in self._rerun_ids
                self._rerun_ids.discard(item.id)
                self._catchup_ids.discard(item.id)
                if had and not item.catchup:    # (the catch-up's: still skipped, a failed try on its row, tried again)
                    self.rerun["done"] += 1
                    self.rerun["failed"] += 1
            if not item.as_alt:
                self._rerun_finish(item.id, f"failed: {why}"[:200])
            return
        shed = why.startswith(SHED)             # whisper was busy (#300): a quiet "skipped", still re-runnable
        link = self.link
        if shed and isinstance(item, Traffic) and link is not None and hasattr(link, "pool_has_room") and \
                link.pool_has_room(max(0.0, float(item.end) - float(item.start))) and \
                self._stt_offload(item, traffic_key(item), None, "shed here"):
            return                              # (#639 phase 2: a worker elsewhere takes it now rather than skip it)
        item.raw, item.confidence, item.status = "", None, "skipped" if shed else "error"
        item.model = f"{Path(self.cfg.stt_model).name} ({why if shed else 'not transcribed: ' + why})"[:200]
        self._transcribed(item)

    # -- Amazon Transcribe (the hub; all-in-one with [stt] aws) ---------------------------------------------

    def _aws_setup(self) -> None:
        from sizeup import aws as aws_mod
        from sizeup.transcribe import (PD_VOCABULARY, AwsTranscriber, Display, Settings as AwsSettings, Usage, Vocabulary,
                                       respell)
        cfg, store = self.cfg, self.cad.store
        reg = aws_mod.region(cfg.stt_aws_region)
        self.aws_usage = Usage(store.meta_get, store.meta_put)
        self.vocab = Vocabulary(reg, store.meta_get, store.meta_put, cfg.stt_aws_vocabulary, cfg.stt_aws_api_endpoint,
                                log=log, on_ready=self._vocab_ready)
        # HPN ATC (#233): the airband channels keep AWS past the monthly limit (with the pages and Fire/EMS 15), and
        # stream with their own vocabulary (sizeup-atc: data/atc/vocabulary.json), pushed with the PCFD one
        from sizeup.transcribe import RESERVE_CHANNELS
        airband = tuple(c.label for c in cfg.channels if c.kind == "airband")
        self.atc_vocab = None
        if airband:
            from sizeup.atc import VOCABULARY as ATC_VOCABULARY
            self.atc_vocab = Vocabulary(reg, store.meta_get, store.meta_put, ATC_VOCABULARY, cfg.stt_aws_api_endpoint,
                                        log=log, on_ready=self._atc_vocab_ready, key="aws_vocabulary_atc")
        self.aws = AwsTranscriber(AwsSettings(region=reg, endpoint=cfg.stt_aws_endpoint, api_endpoint=cfg.stt_aws_api_endpoint,
                                              idle_s=cfg.stt_aws_idle_s, pace=cfg.stt_aws_pace, vocabulary=cfg.stt_aws_vocabulary,
                                              reserve_channels=tuple(dict.fromkeys((*RESERVE_CHANNELS, *airband)))),
                                  self.aws_usage, self._aws_done, self._aws_failed, log=log,
                                  limit_usd=self.cad.settings.aws_limit,
                                  context_limit_usd=self.cad.settings.aws_context_limit,
                                  respell=lambda t: respell(t, self.vocab.state()["respell"]),
                                  on_late=self._aws_late, on_change=self._aws_changed, display=self._display_setup(Display))
        if self.vocab.ready():
            self.aws.vocabulary = cfg.stt_aws_vocabulary
        if self.atc_vocab is not None and self.atc_vocab.ready():
            self._atc_vocab_ready(self.atc_vocab.name)
        # Police on another P25 system (radio-intel PR 3): their own vocabulary (sizeup-pd, stt_vocab.police_phrases) and
        # respelling on their sources only, pushed with the PCFD one; never the fire vocabulary on them, nor theirs on ours
        from sizeup import stt_vocab
        self.pd_sources = stt_vocab.vocabulary_sources(PD_VOCABULARY)
        self.pd_vocab = None
        if self.pd_sources:
            self.pd_vocab = Vocabulary(reg, store.meta_get, store.meta_put, PD_VOCABULARY, cfg.stt_aws_api_endpoint,
                                       log=log, on_ready=self._pd_vocab_ready, key="aws_vocabulary_pd")
            for k in self.pd_sources:
                self.aws.channel_respell[k] = lambda t: respell(t, self.pd_vocab.state()["respell"])
            if self.pd_vocab.ready():
                self._pd_vocab_ready(self.pd_vocab.name)
        log(f"speech-to-text: Amazon Transcribe streaming ({reg}) for the channels set to AWS in Settings > Platform > Speech-to-text > Channel engines")

    def _atc_view(self, view, now) -> None:
        """A new Aircraft layer picture on the CAD of record: to the ATC talkers, and a look at the vocabulary (#257)."""
        self.cad.atc_talkers.observe(view, now)
        try:                         # the airport intel events' aircraft: identified late, their trails grown and frozen
            self.cad.intel.air_tick(now)
        except Exception as e:  # noqa: BLE001 - the aircraft layer goes on
            log(f"intel: air tick: {type(e).__name__}")
        aw = getattr(self.cad, "airport_watch", None)
        if aw is not None and aw.enabled:
            try:                     # an open pre-alert's aircraft followed (#369): kept open, ended when it lands
                aw.tick(self._atc_aircraft(), now)
            except Exception as e:  # noqa: BLE001 - the aircraft layer goes on
                log(f"airport watch: {type(e).__name__}: {e}")
        finder = getattr(self.cad, "alert_aircraft", None)
        if finder is not None:       # a 60 Control alert level's aircraft, found and followed (#1463; never raises)
            finder.tick(self._atc_aircraft, now)
        r = getattr(self, "atc_refresh", None)
        if r is not None:
            try:
                r.tick()
            except Exception as e:  # noqa: BLE001 - the aircraft layer goes on
                log(f"atc vocabulary: {type(e).__name__}")   # (never {e}: it can quote a term)

    def _intel_listen(self, intel):
        """The pre-alert pushes' "Listen" link (sizeup/intel/listen.py): the transmissions around it, stitched, behind a
        short-lived presigned URL on the audio bucket's listen/ prefix. No bucket: off ("not configured")."""
        from sizeup.intel.listen import Listen, S3ListenStore
        bucket = os.environ.get("SIZEUP_AUDIO_BUCKET", "").strip()
        store = S3ListenStore(bucket) if bucket else None
        cad = self.cad

        def rows(sources, t0, t1):
            src = [str(x) for x in sources if x][:8]
            if not src:
                return []
            return cad.store.q(f"SELECT id, start, tier, source FROM radio_traffic WHERE source IN ({','.join('?' * len(src))}) "
                               "AND start BETWEEN ? AND ? ORDER BY start LIMIT 200", (*src, t0, t1))
        def tiers(ids):
            ids = [str(x) for x in ids][:40]
            if not ids:
                return {}
            return {r["id"]: r["tier"] for r in cad.store.q(
                f"SELECT id, tier FROM radio_traffic WHERE id IN ({','.join('?' * len(ids))})", ids)}
        # leader: the engine's lease, so only the hub that leads deletes listen/ files (listen.py, the cleanup)
        return Listen(store, rows, self.clip, settings=lambda: intel.policy.cfg, log=log, tiers=tiers,
                      leader=lambda: intel.leader())

    def _atc_leader(self) -> bool:
        """The CAD of record holding the hub's lease (#254: sizeup/fence.py), or all-in-one (no fence)."""
        fence = getattr(self, "fence", None)
        return not self.forwarding() and (fence is None or fence.ok())

    def _atc_vocab_pending(self) -> None:
        """The HPN ATC vocabulary is being updated (PENDING): new airband streams open without it until it is READY
        again (_atc_vocab_ready), so none asks AWS for a vocabulary it is still building; open streams keep theirs."""
        if self.aws is None:
            return
        for c in self.cfg.channels:
            if c.kind == "airband" and self.aws.channel_vocabulary.pop(c.label, None):
                log(f"aws transcribe: {c.label}: new streams without the custom vocabulary until the update is READY")

    def _atc_vocab_ready(self, name: str) -> None:
        """The HPN ATC vocabulary is READY: the airband channels' next streams use it (the rest keep sizeup-pcfd)."""
        if self.aws is None:
            return
        for c in self.cfg.channels:
            if c.kind == "airband" and self.aws.channel_vocabulary.get(c.label) != name:
                self.aws.channel_vocabulary[c.label] = name
                log(f"aws transcribe: custom vocabulary {name} in use on {c.label} from its next stream")

    def _pd_vocab_pending(self) -> None:
        """sizeup-pd is being updated: the police sources' new streams go without it until it is READY again."""
        if self.aws is None:
            return
        for k in getattr(self, "pd_sources", ()):
            self.aws.channel_vocabulary.pop(k, None)

    def _pd_vocab_ready(self, name: str) -> None:
        """sizeup-pd is READY: the police sources' next streams use it (and only theirs)."""
        if self.aws is None:
            return
        for k in getattr(self, "pd_sources", ()):
            if self.aws.channel_vocabulary.get(k) != name:
                self.aws.channel_vocabulary[k] = name
                log(f"aws transcribe: custom vocabulary {name} in use on {k} from its next stream")

    def _display_setup(self, Display):
        """AWS writes a vocabulary phrase back with its hyphens ("Example-Post-Road"): each result as it comes in
        (AwsTranscriber.display) and the transcripts stored before, when they are read (the Radio log's rows, an
        event's remarks and timeline, the monitor's pages), get the phrase as written. From the lists as they are:
        nothing sent to AWS, nothing stored rewritten."""
        self.display = Display(self._display_lists, log=log)
        self.cad.comms.display = self.store.display = self.display
        return self.display

    def _display_lists(self) -> list[str]:
        """Every phrase a vocabulary pushed from here can hold: the list as edited, the suggestions it started from,
        the police sources' own."""
        out = [*self.cad.settings.vocabulary(), *self.vocabulary_suggestions()]
        if getattr(self, "pd_sources", None):
            out += self.police_vocabulary()
        if getattr(self, "term_vocabs", None) is not None:      # the private term lists' (sizeup/stt_terms.py)
            for ts in self.stt_terms.sets().values():
                out += stt_terms.aws_phrases(ts.terms)
        return out

    def police_vocabulary(self) -> list[str]:
        """sizeup-pd's phrases (stt_vocab.police_phrases over the police profile's towns), worked out once."""
        if getattr(self, "_pd_phrases", None) is None:
            from sizeup import stt_vocab
            prof = (stt_vocab.profiles()["profiles"].get("police") or {})
            self._pd_phrases = stt_vocab.police_phrases(tuple(prof.get("towns") or ("Port Chester", "Rye", "Rye Brook")))
        return list(self._pd_phrases)

    def _vocab_ready(self, name: str) -> None:
        if self.aws is not None and self.aws.vocabulary != name:
            self.aws.vocabulary = name
            log(f"aws transcribe: custom vocabulary {name} in use from the next stream")

    # -- private term lists per kind of source (sizeup/stt_terms.py, the STT plan's step 3a) -----------------------

    def _terms_setup(self) -> None:
        """A station keeps what the hub sends it (set_stt_terms). The hub reads the lists from its backups bucket, all-in-one
        from [stt] terms_dir; with neither (or both switches off) nothing changes. [stt] terms_aws: per (list, the
        channel's own vocabulary) one Amazon Transcribe vocabulary, the own phrases first, made by the leader, used on
        those channels once READY; off, any made before are deleted (term_cleanup, once this task leads)."""
        self.stt_terms = None
        self.stt_correct = None
        self.term_vocabs = None
        self.term_cleanup = None
        if self.aws is not None:                  # every AWS transcript says which vocabulary its stream used
            self.aws.vocab_version = self._vocab_version
        if self.cfg.cloud_role == "station":
            self.stt_terms = stt_terms.Pushed()
            return
        if self.aws is not None:
            store = self.cad.store
            tv = stt_terms.TermVocabularies(self.aws.region, store.meta_get, store.meta_put, self._own_vocab_phrases,
                                            self.cfg.stt_aws_api_endpoint, log=log, leader=self._atc_leader)
            if not self.cfg.stt_terms_aws:
                self.term_cleanup = tv if tv.pairs() else None
        if not (self.cfg.stt_terms_whisper or self.cfg.stt_terms_aws):
            return
        files = stt_terms.files_from(os.environ, self.cfg.stt_terms_dir)
        if files is None:
            return
        self.stt_terms = stt_terms.TermStore(files, log=log, on_read=self._terms_read,
                                             keep=lambda terms: stt_alarmwords.clean_list(terms, stt_alarmwords.of_app(self)))
        # post-ASR vocabulary correction (#879, sizeup/stt_correct.py): the text of record corrected before its radio
        # log row is written (_corr_put), each engine's run records its own (HubApp._vocab_fix)
        self.stt_correct = stt_correct.Corrector(lambda: self.stt_terms, self._own_for_key,
                                                 self.cfg.stt_correct_channels, self.cfg.stt_correct_towns, log=log)
        if self.cfg.stt_terms_aws and self.aws is not None:
            self.term_vocabs = tv
            self.aws.term_vocabulary = self._term_vocab_for
            self.aws.vocab_respell = lambda name: self.term_vocabs.respell(name)

    def _terms_cleanup(self) -> None:
        """[stt] terms_aws off: the term vocabularies made before deleted, once this task leads (a thread; at most an
        hour of looking)."""
        tv = self.term_cleanup
        if tv is None:
            return

        def run():
            for _ in range(60):
                if self._stopping.is_set():
                    return
                if self._atc_leader():
                    tv.cleanup()
                    return
                self._stopping.wait(60.0)
        threading.Thread(target=run, name="stt-terms-cleanup", daemon=True).start()

    def _terms_read(self, store, changed: bool) -> None:
        """After each read of the lists: the AWS vocabularies made for their versions (an API error tried again), and the
        station sent the new prompts' terms."""
        if self.term_vocabs is not None:
            self.term_vocabs.sync(store.sets())
        if changed:
            self.stt_terms_check()
        if self.stt_correct is not None:            # (each list's matcher built here, never on a reader's request)
            self.stt_correct.warm(self.cfg.stt_correct_channels)

    def stt_terms_check(self) -> None:
        """The hub sends the station the lists' top terms when its copy differs (HubApp)."""

    def stt_terms_payload(self) -> dict | None:
        """What a station is sent (set_stt_terms): nothing while terms_whisper is off; None (send nothing) until the
        lists' first read is over."""
        if self.cfg.stt_terms_whisper and isinstance(self.stt_terms, stt_terms.TermStore):
            return self.stt_terms.payload() if self.stt_terms.loaded else None
        return {"v": "", "sets": {}}

    def set_stt_terms(self, payload) -> dict:
        """The hub's lists for whisper's prompt (a call from the hub): kept in memory. {v, sets}: what is applied."""
        if not isinstance(self.stt_terms, stt_terms.Pushed):
            raise RuntimeError("not a station: the term lists are read here")
        st = self.stt_terms.apply(payload)
        log("speech-to-text terms from the hub: " + (", ".join(f"{k} ({v})" for k, v in st["sets"].items()) or "none"))
        return st

    def stt_terms_applied(self) -> dict:
        """What the station reports in its status ({v}): the hub sends the lists again when it differs."""
        return self.stt_terms.state() if isinstance(self.stt_terms, stt_terms.Pushed) else {"v": ""}

    def _terms_for_item(self, item):
        """The term set for whisper's prompt on this recording, None for none (off, no list, transit ...)."""
        terms = getattr(self, "stt_terms", None)
        if terms is None or (isinstance(terms, stt_terms.TermStore) and not self.cfg.stt_terms_whisper):
            return None
        return terms.get(self._own_for_item(item))

    def _own_for_item(self, item) -> str | None:
        """Which list a recording takes (stt_terms.own_for): a page the paging one, a transmission by its source."""
        if isinstance(item, Page) or getattr(item, "kind", "") == "page":
            return "county_fire"
        if isinstance(item, Traffic):
            src = self._row_source(item)
            kind = self._kind.get(item.source, "") if item.talkgroup is None else ""
            return stt_terms.own_for(src["source_key"], src["service"], kind) or self._own_for_key(traffic_key(item))
        key = str(getattr(item, "source_key", "") or "")
        service = str(getattr(item, "service", "") or "")
        return stt_terms.own_for(key, service, self._kind.get(key, "")) if service else self._own_for_key(key)

    def _own_for_key(self, key: str) -> str | None:
        """Which list a channel key takes ("South 2", "HPN Tower", "tg:307", "p25:mrrs:9211"): a talkgroup's service from
        its group where it is known here; a county incident talkgroup (307, 333) is fire dispatch
        (stt_terms.own_for_channel: tools/stt_correct_eval.py takes the same rule)."""
        key, service, kind = self._key_service(key)
        return stt_terms.own_for(key, service, kind)

    def _key_service(self, key: str) -> tuple[str, str, str]:
        """A channel key's (qualified source key, service, kind): a talkgroup's service from its group where it is known
        here (a county incident talkgroup: fire), an analog channel's from its kind (stt_terms.key_service)."""
        key = str(key or "")
        group, listed = None, ""
        got = sources.parse(key) if channels.is_tg(key) else None
        if got is not None:
            system, tg = got
            if system == sources.COUNTY:
                group = (self.tg.info.get(tg) or {}).get("group") or ""
            else:
                rt = getattr(self, "systems", {}).get(system)
                info = (rt.system.talkgroups.get(tg) or {}) if rt is not None else {}
                listed = str(info.get("service") or "")
        return stt_terms.key_service(key, self._kind.get(key, ""), group, listed, self.cfg.p25_incident_talkgroups)

    def _own_vocab(self, channel: str) -> str:
        """The channel's own AWS vocabulary (whether READY or not): airband sizeup-atc, a profiled police source sizeup-pd,
        another system's other talkgroups none, ours sizeup-pcfd."""
        from sizeup.transcribe import PD_VOCABULARY, is_context
        if self._kind.get(channel) == "airband" and getattr(self, "atc_vocab", None) is not None:
            return self.atc_vocab.name
        if channel in getattr(self, "pd_sources", ()) and getattr(self, "pd_vocab", None) is not None:
            return PD_VOCABULARY
        return "" if is_context(channel) else self.cfg.stt_aws_vocabulary

    def _own_vocab_phrases(self, base: str) -> list[str]:
        """An own vocabulary's phrases: Settings > Radios > Vocabulary's list as it is (edits included), the ATC list as
        sizeup-atc last got it (_atc_pushed_phrases), the police one."""
        if not base:
            return []
        if getattr(self, "atc_vocab", None) is not None and base == self.atc_vocab.name:
            return self._atc_pushed_phrases()
        if getattr(self, "pd_vocab", None) is not None and base == self.pd_vocab.name:
            return self.police_vocabulary()
        if base == self.cfg.stt_aws_vocabulary:
            return list(self.cad.settings.vocabulary())
        return []

    ATC_PUSHED = "stt_terms_atc_base"

    def _atc_pushed_phrases(self) -> list[str]:
        """sizeup-atc's phrases as AWS last got them (#257's refresher pushes the operators seen when they change), so the
        airband term vocabulary changes only when sizeup-atc does, never with every operator seen or gone. The refresher
        keeps no copy: the list now is kept (in the CAD's meta, by the leader) when its signature is sizeup-atc's; until
        one is, the copy kept before, else the fixed list."""
        import hashlib
        from sizeup import atc
        from sizeup.transcribe import build_vocabulary
        store = self.cad.store
        try:
            kept = json.loads(store.meta_get(self.ATC_PUSHED) or "{}")
        except ValueError:
            kept = {}
        sig = self.atc_vocab.state().get("sig") or ""
        if sig and kept.get("sig") == sig:
            return [str(p) for p in kept.get("phrases") or ()]
        r = getattr(self, "atc_refresh", None)
        now = list(r.phrases()) if r is not None else list(atc.vocabulary()["phrases"])
        if sig and hashlib.sha1(json.dumps(build_vocabulary(now)["phrases"]).encode()).hexdigest()[:12] == sig:
            if self._atc_leader():
                store.meta_put(self.ATC_PUSHED, json.dumps({"sig": sig, "phrases": now}))
            return now
        return [str(p) for p in kept.get("phrases") or ()] or list(atc.vocabulary()["phrases"])

    def _term_vocab_for(self, channel: str) -> str:
        """The AWS vocabulary of a channel's term list and own vocabulary once READY ("" for none: it keeps its own);
        the first time a pair is asked for, the leader makes it."""
        own = self._own_for_key(channel)
        if self.term_vocabs is None or self.stt_terms is None or self.stt_terms.get(own) is None:
            return ""
        base = self._own_vocab(channel)
        name = self.term_vocabs.ready(own, base)
        if not name:
            self.term_vocabs.want(own, base)
        return name

    def _vocab_version(self, name: str) -> str:
        """vocab_v of a vocabulary a stream used: a term vocabulary's "<list>+<own vocabulary>@<version>", another one's
        "<name>@<its sig>"."""
        v = stt_terms.vocab_v_of(name)
        if v:
            return v
        for vb in (self.vocab, getattr(self, "atc_vocab", None), getattr(self, "pd_vocab", None)):
            if vb is not None and vb.name == name:
                sig = vb.state().get("sig") or ""
                return f"{name}@{sig}" if sig else name
        return name

    def _aws_start(self, item, pcm: np.ndarray, key: str) -> None:
        """Amazon Transcribe for a transmission (shown at once as "Transcribing", the text follows) or a
        page (its dispatch is read when the text comes)."""
        item.status, item.raw, item.confidence, item.model = "pending", "", None, channels_model()
        item.stt = "aws"
        if isinstance(item, Traffic):
            item.__dict__.pop("transcript_pending", None)
            self._transcribed(item)
            job = AwsJob("traffic", item.id, key)
        else:
            self._save_page(item)
            job = AwsJob("page", item.id, key, page=item)
        ok, why = self.aws.available(key) if self.aws is not None else (False, "Amazon Transcribe isn't set up here")
        if not ok:
            return self._aws_failed(job, why)
        self.aws.submit(key, job, pcm)

    def _aws_alt(self, item, pcm: np.ndarray, key: str) -> None:
        """"both": the local text is in; Amazon Transcribe's becomes the text, the local one the alternative."""
        from sizeup.transcribe import is_context
        if self.aws is None or not self.aws.available(key if is_context(key) else None)[0]:
            return
        alt = {"text": getattr(item, "text", "") if isinstance(item, Traffic) else getattr(item, "raw", ""),
               "model": getattr(item, "model", "") or ""}
        self.aws.submit(key, AwsJob("traffic" if isinstance(item, Traffic) else "page", item.id, key, alt,
                                    None if isinstance(item, Traffic) else item), pcm)

    def _aws_done(self, job: AwsJob, text: str, conf: float | None) -> None:
        if job.proof:
            return self._mayday_heard(job.id, text, channels_model(), "aws")
        status = "done" if text else "no_speech"
        if job.rerun:
            changed = self._retext(job.id, text, status, conf, channels_model(), why="AWS Transcribe re-run",
                                   quiet=job.catchup, vocab_v=job.vocab_v)
            if job.requeue:
                return None                    # (nobody asked: no result on the row)
            return self._rerun_finish(job.id, "changed" if changed else "same", channels_model())
        if job.kind == "page" and job.alt is None:
            page = job.page
            page.raw, page.confidence, page.status, page.model = text, conf, status, channels_model()
            page.vocab_v = job.vocab_v  # type: ignore[attr-defined]
            self._transcribed(page)
        else:
            self._retext(job.id, text, status, conf, channels_model(), alt=job.alt, why="AWS Transcribe",
                         vocab_v=job.vocab_v)

    def _aws_failed(self, job: AwsJob, why: str) -> None:
        """Never dropped: the local model takes it ("both": the local text simply stays)."""
        if job.proof:
            return self._mayday_next(job.id, "aws")
        if job.catchup:                       # still skipped: a failed try on its row, the catch-up tries it again later
            log(f"aws transcribe: catch-up {job.id}: {why}: left skipped")
            return self._rerun_finish(job.id, f"failed: AWS: {why[:80]}")
        log(f"aws transcribe: {job.kind} {job.id}: {why}" + ("" if job.alt is not None else ": using the local model"))
        if job.rerun:
            self._rerun_note[job.id] = f"AWS failed ({why[:80]})"
            if not self._rerun_local([job.id]):
                self._rerun_note.pop(job.id, None)
                self._rerun_finish(job.id, f"failed: AWS: {why[:80]}; no recording here for the local model")
            return
        if job.alt is not None:
            return
        if job.kind == "page":
            page = job.page
            if page.audio is not None:
                page.status, page.model, page.stt = "pending", "", ""
                self._stt_row(page.id, "pending", f"{WHISPER_FALLBACK} (AWS failed: {why[:80]})")
                self.stt.submit(page, page.voice, URGENT, job.channel)
                return
            page.status, page.model = "error", f"{channels_model()} (failed: {why[:80]})"  # type: ignore[attr-defined]
            self._stt_row(page.id, "error", page.model)
            self._save_page(page)
            return
        # (said first: a fast whisper finishing before this line would otherwise be put back to "Transcribing")
        self._stt_row(job.id, "pending", f"{WHISPER_FALLBACK} (AWS failed: {why[:80]})")
        if not self._rerun_local([job.id]):
            self._retext(job.id, "", "error", None, f"{channels_model()} (failed: {why[:80]})", why="AWS Transcribe")

    def _stt_row(self, cid: str, status: str, model: str) -> None:
        """The log's row says where its speech-to-text stands now (Comms.set_stt): which engine has it, or that it
        failed, while its text is still to come (the text, when it comes, says which engine wrote it)."""
        try:
            self.cad.comms.set_stt(cid, status, model[:200])
        except Exception as e:  # the CAD must never stop the monitor
            log(f"CAD: could not update the communications log: {type(e).__name__}: {e}")

    def _aws_late(self, job: AwsJob, text: str, conf: float | None) -> None:
        """AWS answered after the job's deadline (#195): its fallback ran already, so the late text never takes
        the place of whisper's. It is kept as the alternative transcript (alt_text, model "aws-transcribe
        (late)"), next to whisper's, like a "both" channel; only when the fallback found no text at all (the
        item says "transcription failed") does it become the text. Nothing said: dropped."""
        if job.proof:                          # (a late yes still raises)
            return self._mayday_heard(job.id, text, channels_model(), "aws") if text else None
        if not text:
            log(f"aws transcribe: {job.kind} {job.id}: a late answer with no words: dropped")
            return
        item, _key = self._find(job.id)
        if item is None:
            return
        if getattr(item, "status", "") in ("error", "skipped") and job.alt is None and (not job.rerun or job.catchup):
            log(f"aws transcribe: {job.kind} {job.id}: a late answer, and the fallback had none: it is the text")
            return self._aws_done(job, text, conf)
        log(f"aws transcribe: {job.kind} {job.id}: a late answer, kept as the alternative ({logscrub.said(text)})")
        self._set_alt(job.id, text, f"{channels_model()} (late)")

    def _aws_changed(self) -> None:
        """Amazon Transcribe's breaker opened or closed (sizeup/transcribe.py): aws_ok() says so from now on."""

    def aws_health(self) -> dict:
        """Amazon Transcribe's health (AwsTranscriber.health()): station health and Settings > Data sources."""
        if self.aws is not None:
            return self.aws.health()
        return {"on": False, "state": "off",
                "why": "runs on the hub" if self.forwarding() else "Amazon Transcribe isn't set up here ([stt] aws)"}

    # -- the radios' side of Settings > Radios (Cad.radio_ctx) ---------------------------------------------

    def channels_locked(self) -> str:
        if self.forwarding():
            return ("Channels are set on the hub (the CAD of record) while this station forwards to it: "
                    "change them there")
        return ""

    def aws_channels(self) -> tuple[str, ...]:
        return self.cfg.stt_aws_channels

    def record_only(self) -> tuple[str, ...]:
        return self.cfg.stt_record_only

    def aws_limit_default(self) -> float:
        return float(self.cfg.stt_aws_limit_usd)

    def aws_context_limit_default(self) -> float:
        return float(self.cfg.stt_aws_context_limit_usd)

    def context_aws_keys(self) -> list[str]:
        """Another P25 system's talkgroups set to AWS or both (their own budget, transcribe.CONTEXT), and those a crash
        pre-alert promotes now (forced to AWS: stt_engine): the ones the station must hear about separately when only
        one of the two budgets is used up (deny: whisper at once, never a round trip to the hub's refusal per clip)."""
        from sizeup.transcribe import is_context
        keys = {*self._chan_ov, *self.cfg.stt_aws_channels}
        promoted = {k for k in _promoted(self) if is_context(k)}     # a crash pre-alert's: forced to AWS (stt_engine)
        return sorted({k for k in keys if is_context(k) and sttroute.hub_aws(self.channel_pref(k).get("engine", ""))}
                      | promoted)

    def aws_split(self, ok: bool) -> tuple[list[str], list[str], str]:
        """(context keys that keep AWS while ours can't, context keys that can't while ours can, why): the police
        budget and ours are apart (radio-intel PR 3), so one running out never moves the other's channels."""
        ctx = self.context_aws_keys() if self.aws is not None else []
        if not ctx:
            return [], [], ""
        cok, cwhy = self.aws.available(ctx[0])        # one pool, one breaker: the same answer for every context key
        if ok and not cok:
            return [], ctx, cwhy
        if not ok and cok:
            return ctx, [], ""
        return [], [], ""

    def _channel_overrides(self) -> dict:
        """The channel choices (renamed_overrides), the old names' moved and dropped in the store too (#307)."""
        stored = self.cad.settings.channel_overrides()
        out = renamed_overrides(stored, self._kind)
        if out != stored:
            try:
                self.cad.settings.replace_channels(out, "rename")
                log("channel choices: moved from the old names: " + ", ".join(sorted(set(stored) - set(out))))
            except Exception as e:  # noqa: BLE001 - never in the way: still used as moved, saved next time
                log(f"channel choices: couldn't save the move from the old names ({type(e).__name__}: {e})")
        return out

    def context_tg(self, key: str) -> bool:
        """A context or neighbour talkgroup (its default engine Auto · background, #896): another P25 system's, or a county
        talkgroup not Main. Never in the way: a talkgroup that can't be placed is not one."""
        try:
            if key.startswith("p25:"):
                return True
            if key.startswith("tg:"):          # (the Main the CAD serves: Our calls' own, Cad.main_tg, #939)
                tsys, tgn = channels.tg_of(key)
                main = getattr(getattr(self, "cad", None), "main_tg", None) or self.tg.main
                return not (main(tgn, tsys) if tsys else main(tgn))
        except Exception:  # noqa: BLE001 - the plain default then
            pass
        return False

    def migrate_engines(self) -> dict | None:
        """(the CAD of record's start) The engine selector's one-time migration (#896, Editor.migrate_engines): a
        channel's engine alone decides where its audio goes, so "aws" becomes pinned AWS. Logged with its counts; never
        in the way of starting."""
        if self.forwarding():
            return None
        try:
            known = [str(r.get("key") or channels.tg_key(r["tg"])) for r in (self.tg.state() or [])
                     if isinstance(r, dict) and (r.get("key") or isinstance(r.get("tg"), int))]
            known += [k for k in self._channel_overrides() if channels.is_tg(k)]     # (a stored one the hub doesn't list)
            got = self.cad.settings.migrate_engines(context_keys=[k for k in known if self.context_tg(k)])
        except Exception as e:  # noqa: BLE001 - tried again at the next start
            log(f"speech-to-text: the engine migration (#896) failed: {type(e).__name__}: {e}")
            return None
        if got is not None:
            log(f"speech-to-text: engine migration (#896): {len(got['migrated'])} channel(s) set to AWS moved to pinned "
                f"AWS ({', '.join(got['migrated']) or 'none'}); {len(got['default'])} on the default AWS, now pinned "
                f"AWS ({', '.join(got['default']) or 'none'}); {len(got['background'])} context talkgroup(s) set to "
                f"the station's whisper and {len(got['background_default'])} on it by default now Auto · background")
            try:
                self.channels_changed()
            except Exception as e:  # noqa: BLE001 - the next push sends them
                log(f"speech-to-text: channels after the migration: {type(e).__name__}: {e}")
        return got

    def channels_changed(self) -> None:
        self._chan_ov = self._channel_overrides()
        self._sq_ov = channels.norm_squelch(self.cad.settings.squelch_overrides())
        self._apply_squelch()
        log("speech-to-text channels: " + (", ".join(f"{k} {v}" for k, v in sorted(self._chan_ov.items())) or "the defaults"))

    def vocabulary_suggestions(self) -> list[str]:
        if self._vocab_suggest is None:
            streets: list[str] = []
            if self.gaz is not None:
                ours = ("Port Chester", "Rye Brook")
                ranked = sorted(self.gaz.streets.values(),
                                key=lambda st: -sum(len(v) for m, v in st.addrs.items() if m in ours))
                streets = [st.name for st in ranked if any(m in ours for m in st.addrs)]
            from sizeup import stt_vocab                         # 60 Control and the Fire/EMS channels: the county's
            county = stt_vocab.county_phrases(self.cad.lists.units, self.cad.lists.geo_town_aliases,
                                              battalions=stt_vocab.SUGGEST_BATTALIONS)
            self._vocab_suggest = channels.vocabulary_suggestions(self.cad.lists.units, streets, county=county)
        return list(self._vocab_suggest)

    def vocabulary_push(self, phrases: list[str]) -> dict:
        if self.vocab is None:
            return {"state": "error", "reason": "Amazon Transcribe isn't set up here: push the vocabulary on the hub"}
        st = self.vocab.push(phrases)
        if getattr(self, "atc_vocab", None) is not None:       # HPN ATC's own (#233), from data/atc/vocabulary.json
            from sizeup import atc
            r = getattr(self, "atc_refresh", None)             # ... with the operators seen near HPN lately (#257)
            self._atc_vocab_pending()
            st = dict(st, atc=self.atc_vocab.push(r.phrases() if r is not None else atc.vocabulary()["phrases"]))
        if getattr(self, "pd_vocab", None) is not None:        # the police sources' own (radio-intel PR 3)
            self._pd_vocab_pending()
            st = dict(st, pd=self.pd_vocab.push(self.police_vocabulary()))
        return st

    def vocabulary_state(self) -> dict:
        if self.vocab is None:
            return {"name": self.cfg.stt_aws_vocabulary, "state": "none", "reason": "", "phrases": 0, "sig": ""}
        st = self.vocab.state()
        st.pop("respell", None)
        if getattr(self, "atc_vocab", None) is not None:
            a = self.atc_vocab.state()
            a.pop("respell", None)
            st["atc"] = a
        if getattr(self, "pd_vocab", None) is not None:
            a = self.pd_vocab.state()
            a.pop("respell", None)
            st["pd"] = a
        if getattr(self, "term_vocabs", None) is not None:      # one per private term list (no terms, only states)
            st["terms"] = self.term_vocabs.state()
        return st

    def aws_status(self) -> dict:
        """Where Amazon Transcribe runs and what it cost this month (the cost line)."""
        ok, why = self.aws_ok()
        if self.aws is None:
            return {"enabled": False, "where": "hub" if self.forwarding() else "none", "ok": ok, "why": why}
        return {"enabled": True, "where": "here", "ok": ok, "why": why, **self.aws.spent(),
                "price_per_min": self.aws.s.price_per_min, "context": self.aws.context_budget(), **self.aws.status()}

    # -- the hub's choices on the station (the set_channel_prefs job) ------------------------------------------

    def _load_hub_aws(self) -> dict:
        try:
            d = json.loads(self.cad.store.meta_get("hub_aws") or "{}")
        except ValueError:
            d = {}
        return {"ok": bool(d.get("ok")), "why": str(d.get("why") or "the hub hasn't said whether it can use AWS yet"),
                "reserve": [str(k) for k in (d.get("reserve") or [])],
                **({"deny": [str(k) for k in d["deny"]], "deny_why": str(d.get("deny_why") or "")}
                   if d.get("deny") else {}),
                # the promoted talkgroups (sizeup/cad/opchannel.py) as last sent: a restart keeps them (the same sig, and
                # nothing raised again when the hub's next push agrees)
                **({"promote": [str(k) for k in d["promote"]],
                    "promote_since": {str(k): float(v) for k, v in (d.get("promote_since") or {}).items()
                                      if isinstance(v, (int, float)) and not isinstance(v, bool)}}
                   if d.get("promote") else {})}

    def set_channel_prefs(self, prefs: dict, aws: dict | None = None, tones: dict | None = None,
                          squelch: dict | None = None) -> dict:
        """From the hub (CAD of record): its whole channel map, whether it can take AWS audio now, the
        tone pairs named there (#80; a hub from before sends none: this station's stay) and the FM channels'
        squelch (none from a hub before it: this station's stay). Applied here and kept (this station's own
        Settings overrides, audited as "hub"); the squelch at once, on the running receivers."""
        clean = channels.check_map(prefs)
        sq = self._check_squelch(squelch) if squelch is not None else None
        if sq is not None and self.cad.settings.replace_squelch(sq, "hub"):
            self._sq_ov = channels.norm_squelch(self.cad.settings.squelch_overrides())
            self._apply_squelch()
        changed = self.cad.settings.replace_channels(clean, "hub")
        self._chan_ov = self._channel_overrides()
        if isinstance(tones, dict) and self.cad.settings.replace_tones(tones, "hub"):
            self._apply_named_tones()
            changed = True
        if isinstance(aws, dict):
            new = channels.hub_aws(aws)
            if new != self._hub_aws:
                up = set(new.get("promote") or ()) - set(self._hub_aws.get("promote") or ())
                self._hub_aws = new
                for k in sorted(up):                   # promoted: what waits as context since the move goes with it
                    n = self.stt.raise_channel(k, promoted_class(k), (new.get("promote_since") or {}).get(k)) \
                        if hasattr(self.stt, "raise_channel") else 0
                    log(f"speech-to-text: {k} transcribed like ours (an incident is worked on it)"
                        + (f"; {n} waiting clip(s) raised" if n else ""))
                self.cad.store.meta_put("hub_aws", json.dumps(new))
                changed = True
        if changed:
            log(f"speech-to-text channels from the hub: {len(clean)} set; AWS {'on' if self._hub_aws['ok'] else 'off'}"
                + (f" ({self._hub_aws['why']})" if not self._hub_aws["ok"] and self._hub_aws["why"] else ""))
        return self.channels_applied()

    def channels_applied(self) -> dict:
        """What this station runs (its state push: the hub compares sig)."""
        return {"prefs": self._chan_ov, "aws": dict(self._hub_aws), "tones": len(self._tone_ov),
                "squelch": self._sq_ov, "squelch_ok": True,       # (takes the squelch: a hub sends it)
                "squelch_paging_ok": True,                        # (... a paging channel's Open / Close too)
                "deny_ok": True,                                  # (takes aws.deny: radio-intel PR 3)
                "promote_ok": True,                               # (takes aws.promote: sizeup/cad/opchannel.py)
                "promote_p25_ok": True,                           # (... with another system's "p25:" keys: intel)
                "engine_select_ok": True,                         # (takes auto, auto_bg, pin:<id>: sizeup/sttroute.py)
                "engine_norm_ok": True,                           # (takes auto_norm: Auto · normal)
                "sig": channels.sig(self._chan_ov, self._hub_aws["ok"], self._tone_ov, self._hub_aws.get("reserve"),
                                    self._sq_ov, self._hub_aws.get("deny"), self._hub_aws.get("promote"))}

    # -- an FM channel's squelch (Settings > Radios > Squelch; sizeup/radio/fm.py) ---------------------------

    def squelch_defaults(self, key: str) -> dict:
        """The receiver's own: open at the config's squelch_db, close CLOSE_DB, MIN_OPEN_S (the hub: the station's)."""
        c = next((c for c in self.cfg.channels if c.label == key and c.kind != "airband"), None)
        return {"open_db": float(c.squelch_db) if c is not None else 10.0, "close_db": CLOSE_DB, "min_open_s": MIN_OPEN_S}

    def _check_squelch(self, m) -> dict:
        """The hub's squelch map against this station's channels (channels.fit_squelch): traffic channels, and a
        paging channel's Open / Close (the hub guarded them: sizeup/cad/settings.py _paging_guard), close under open
        with this station's own defaults. What doesn't fit is left out and logged, never refused: the rest of the push
        still applies."""
        kept, why = channels.fit_squelch(m, self._kind, self.squelch_defaults, paging=True)
        if why:
            log("squelch from the hub: left out " + "; ".join(why))
        return kept

    def _apply_squelch(self) -> None:
        """Each FM receiver's squelch as set (else its default), on the running squelch: no restart."""
        for r in getattr(self, "receivers", []):
            label = r.channel.label
            if self._kind.get(label) not in ("traffic", "paging") or isinstance(r, AmReceiver):
                continue                    # airband: its own squelch
            s = {**self.squelch_defaults(label), **(self._sq_ov.get(label) or {})}
            if r.set_squelch(s["open_db"], s["close_db"], s["min_open_s"]) and label in self._sq_ov:
                log(f"{label}: squelch opens at {s['open_db']:g} dB, closes under {s['close_db']:g} dB, "
                    f"keeps {s['min_open_s']:g} s or more")

    def _keyup(self, label: str, seg: Segment, has_id: bool, speech: bool, tid: str = "") -> tuple:
        """A traffic channel's transmission, for telling real key-ups from interference: its length, quieting,
        estimated CTCSS tone (radio/fm.py ctcss_estimate), ID, speech. On its own thread (_keyup_pool)."""
        try:
            est = ctcss_estimate(seg.audio)
        except Exception:  # noqa: BLE001 - a diagnostic, never in the way of the transmission
            est = ("unsure", None)
        with self._lock:
            self._keyups.setdefault(label, deque(maxlen=300)).append(
                (seg.end, round(seg.end - seg.start, 1), round(float(seg.quieting_db), 1), est[0], est[1], has_id, speech))
            if tid:
                if len(self._keyup_pl) > 500:
                    self._keyup_pl.clear()
                self._keyup_pl[tid] = est
        return est

    def keyups(self, label: str, now: float | None = None, window_s: float = 3600.0) -> dict:
        """The last hour's key-ups on a channel: how many, without speech, by estimated CTCSS tone ("none": no line,
        "unsure"), the lengths and quieting of the ones without speech, and the last few
        ([end, s, quieting, verdict, Hz, ID, speech])."""
        now = time.time() if now is None else now
        with self._lock:
            rows = [k for k in self._keyups.get(label, ()) if now - k[0] <= window_s]
        tones: dict[str, int] = {}
        for k in rows:
            key = f"{k[4]:g}" if k[3] == "tone" else k[3]
            tones[key] = tones.get(key, 0) + 1
        bare = [k for k in rows if not k[6] and not k[5]]
        return {"n": len(rows), "no_speech": len(bare), "tones": tones,
                "bare_s": sorted(k[1] for k in bare)[:50], "bare_q": sorted(k[2] for k in bare)[:50],
                "recent": [list(k) for k in rows[-8:]]}

    def squelch_state(self) -> dict:
        """GET /api/cad/squelch: each FM channel's squelch as set, as running, its noise floor and short opens."""
        rows = []
        for r in self.radio_status():
            if not isinstance(r, dict) or "min_open_s" not in r:
                continue
            key = r.get("label")
            kind = r.get("channel_kind") or ""
            rows.append({"key": key, "mhz": r.get("mhz"), "state": r.get("state"), "open": bool(r.get("open")),
                         "kind": kind, "editable": kind in ("traffic", "paging"),
                         "set": dict(self._sq_ov.get(key) or {}),
                         "default": r.get("squelch_default") or self.squelch_defaults(key),
                         "running": {f: r.get(f) for f in channels.SQUELCH},
                         "hiss_db": r.get("hiss_db"), "quieting_db": r.get("quieting_db"), "floor_db": r.get("floor_db"),
                         "carrier_db": r.get("carrier_db"),
                         "short_per_min": r.get("short_per_min"), "keyups": r.get("keyups")})
        ed = {r["key"] for r in rows if r["editable"]}
        orphans = [{"key": k, "set": v} for k, v in sorted(self._sq_ov.items()) if k not in ed]   # renamed, gone, paging
        return {"channels": rows, "orphans": orphans, "sync": self.channels_sync(),
                "chatter_per_min": channels.CHATTER_PER_MIN,
                "ranges": {f: list(v) for f, v in channels.SQUELCH.items()}}

    def channels_sync(self) -> dict:
        if self.forwarding():
            return {"state": "hub", "detail": "Set on the hub (the CAD of record) and applied here"}
        return {"state": "local", "detail": ""}

    def channels_state(self) -> dict:
        """Settings > Radios > Channels: the choices, what AWS can do, where they stand, the cost."""
        ok, why = self.aws_ok()
        reserve = ([k for k in channels_reserve(self) if self.aws_ok(k)[0]] if not ok else [])
        if self.forwarding():
            deny = list(self._hub_aws.get("deny") or [])
            reserve += [k for k in self._hub_aws.get("reserve") or [] if k not in reserve] if not ok else []
        else:
            more, deny, _why = self.aws_split(ok)
            reserve += more
        return {"prefs": self._chan_ov, "aws_channels": list(self.cfg.stt_aws_channels),
                "record_only": list(self.cfg.stt_record_only), "aws_ok": ok, "aws_why": why,
                "aws_reserve": reserve, "aws_deny": deny,
                # each channel's Main switch (Our calls, settings radio_main) where there is a CAD to keep it
                "fm": [{"key": c.label, "kind": c.kind, "mhz": c.mhz,
                        **({"main": self.cad.fm_main(c.label, c.kind)} if getattr(self, "cad", None) is not None else {}),
                        **({"schedule": plan_text(c)} if getattr(c, "schedule", ()) or getattr(c, "also", ()) else {})}
                       for c in self.cfg.channels],
                "sync": self.channels_sync(), "aws": self.aws_status(), "tiers": self.tiers_state()}

    def tiers_state(self) -> dict:
        """The talkgroup tiers (#409, sizeup/tiers.py): how long each tier's audio is kept ([storage] tier_keep_days)
        and the storage that comes to, from the audio logged per tier in the last 7 days (worked out every 10 minutes)."""
        days = self.cfg.tier_keep_days
        at, per_day = getattr(self, "_tier_audio", (0.0, {}))
        if time.monotonic() - at > 600 or not at:
            try:
                per_day = self.cad.comms.audio_per_day() if self.cfg.p25_systems else {}
            except Exception:  # noqa: BLE001 - an estimate, never in the way of the state
                per_day = {}
            self._tier_audio = (time.monotonic(), per_day)
        return {"keep_days": days, "labels": tiers.LABELS,
                "storage": tiers.storage(per_day, days, self.cfg.audio_keep_hours)}

    # -- state --------------------------------------------------------------------------------------

    # -- switchable dongles ------------------------------------------------------------------------

    @property
    def sdrs(self) -> list[str]:
        """The dongles shown now: listed ones, every one plugged in (auto), and any unplugged one
        still assigned a mode (so you can see what stopped). Plug order; listed first."""
        out = list(self._listed)
        here = [s for _i, _p, s in sdr_lookup.devices(self.cfg.rtl_fm)] if self.cfg.sdr_auto else []
        for sd in here + [sd for sd, m in self.assign.items() if m != OFF_MODE]:
            if sd and sd not in out and not self._sdr_ignored(sd):
                out.append(sd)
        return out

    @property
    def mode(self) -> str:
        """The first dongle's mode (one-dongle setups)."""
        rows = self.sdrs
        return self.assign.get(rows[0], OFF_MODE) if rows else OFF_MODE

    def _load_modes(self) -> None:
        """sdr_modes.json: {serial: mode, ..., "_set_by": {serial: "person" | "auto"}}. Files from before
        "_set_by" (just {serial: mode}) still load: every mode in them counts as not set by a person."""
        saved: dict = {}
        try:
            if self._mode_file and self._mode_file.is_file():
                saved = json.loads(self._mode_file.read_text())
            elif self._mode_file and self._listed and self._mode_file.with_name("sdr_mode.txt").is_file():
                saved = {self._listed[0]: self._mode_file.with_name("sdr_mode.txt").read_text().strip()}  # one-dongle era
        except (OSError, ValueError):
            saved = {}
        saved = saved if isinstance(saved, dict) else {}
        by = saved.pop("_set_by", None)
        by = by if isinstance(by, dict) else {}
        taken: set[str] = set()
        # Two dongles saved on one job (a person's kept while a replacement ran it): the person's wins,
        # the other starts Off (and auto-assign gives it the next job).
        for sd in sorted(dict.fromkeys([*self._listed, *saved]), key=lambda sd: by.get(sd) != "person"):
            if self._sdr_ignored(sd):
                continue
            m = saved.get(sd, self.assign.get(sd, OFF_MODE))
            m = RENAMED.get(m, m) if m not in self.modes else m     # #275: a job saved under a channel's old name
            m = m if m in self.modes and (m == OFF_MODE or m not in taken) else OFF_MODE
            self.assign[sd] = m
            if by.get(sd) in ("person", "auto") and RENAMED.get(saved.get(sd), saved.get(sd)) == m:
                self.set_by[sd] = by[sd]
            taken.add(m)

    def sdr_name(self, serial: str) -> str:
        return self.cfg.sdr_names.get(serial) or serial

    # -- two dongles, one serial (#242) ---------------------------------------------------------------------

    def _load_products(self) -> dict[str, str]:
        try:
            d = json.loads(self._products_file.read_text()) if self._products_file else {}
        except (OSError, ValueError):
            d = {}
        return {str(k): str(v) for k, v in d.items() if isinstance(v, str)} if isinstance(d, dict) else {}

    def _note_products(self, devs: list[tuple[int, str, str]]) -> None:
        """Remember each serial's product while it is the only dongle with it (sdr_products.json). A serial seen alone
        with two different products (a dongle swapped, or the old and the new one unplugged in turn) gets "": which
        one it meant is then never guessed (sizeup/radio/sdrserial.py prints what to set instead)."""
        dup = sdr_lookup.duplicates(devs)
        new = {}
        for _i, p, s in devs:
            if s and p and s not in dup:
                was = self._products.get(s)
                want = p if was is None else was if was == p else ""
                if want != was:
                    new[s] = want
        if not new or self._products_file is None:
            return
        self._products.update(new)
        try:
            tmp = self._products_file.with_name(f".{self._products_file.name}.{os.getpid()}")
            tmp.write_text(json.dumps(self._products, indent=1, sort_keys=True))
            os.replace(tmp, self._products_file)
        except OSError:
            pass

    def _duplicates(self, devs: list[tuple[int, str, str]]) -> dict[str, list[tuple[int, str]]]:
        """sdr.duplicates, less the ones "without a serial" that only didn't answer just now (#1633): a dongle of ours is
        missing from this list while the kernel has it (/sys)."""
        dup = sdr_lookup.duplicates(devs)
        if "" in dup and (self.assign.keys() & usbreset.ports().keys()) - {s for _i, _p, s in devs}:
            del dup[""]
        return dup

    def usb(self, devs: list[tuple[int, str, str]] | None = None) -> dict:
        """The dongles on USB now and the serials two or more of them share: {"devices": [{index, product, serial}],
        "duplicates": [{serial, indexes, products, name, job, text}]} (the station's health, Settings > Radios)."""
        devs = sdr_lookup.devices(self.cfg.rtl_fm) if devs is None else devs
        self._note_products(devs)
        dups = []
        for serial, entries in self._duplicates(devs).items():
            dups.append({"serial": serial, "indexes": [i for i, _p in entries], "products": [p for _i, p in entries],
                         "name": self.sdr_name(serial), "job": self.assign.get(serial, OFF_MODE),
                         "rename": sdr_lookup.rename_index(serial, entries, self._products),
                         "was": self._products.get(serial, ""),
                         "text": sdr_lookup.duplicate_text(serial, entries, self._products)})
        return {"devices": [{"index": i, "product": p, "serial": s} for i, p, s in devs], "duplicates": dups}

    def _ambiguity(self, serial: str, devs: list[tuple[int, str, str]] | None = None) -> str:
        """Why nothing of ours may open `serial` now (two or more dongles have it), or ""."""
        if not serial:
            return ""
        devs = sdr_lookup.devices(self.cfg.rtl_fm) if devs is None else devs
        return sdr_lookup.ambiguity(serial, devs, self._products)

    def _watch_ambiguous(self, devs: list[tuple[int, str, str]]) -> list[str]:
        """Log each serial that turns ambiguous (once) and each that is unique again; the ones unique again."""
        now = {s: sdr_lookup.duplicate_text(s, e, self._products) for s, e in self._duplicates(devs).items()}
        for s, text in now.items():
            if s not in self._ambiguous:
                job = self.assign.get(s, OFF_MODE)
                log(f"sdr: CRITICAL {text}"
                    + (f". {job} doesn't (re)start on it until then: a program already running keeps the dongle it "
                       "opened" if job != OFF_MODE else ""))
        back = [s for s in self._ambiguous if s not in now]
        for s in back:
            log(f"sdr: serial {s} is on one dongle again ({self._sdr_tag(s)}): usable")
        self._ambiguous = now
        return back

    # -- the ADS-B dongle (#235) ------------------------------------------------------------------------------------

    def _sdr_ignored(self, sd: str) -> bool:
        """[radio] sdr_ignore, and the dongle named for ADS-B: never one of sizeup's radios."""
        return sd in self._ignore_base or (bool(self.adsb_sdr) and sd == self.adsb_sdr)

    def _load_adsb(self) -> str:
        """The dongle named for ADS-B: Settings' choice (state/adsb_receiver.json), else [aircraft.receiver] sdr."""
        try:
            d = json.loads(self._adsb_file.read_text()) if self._adsb_file else None
        except (OSError, ValueError):
            d = None
        if isinstance(d, dict) and isinstance(d.get("sdr"), str) and not adsbd.serial_problem(d["sdr"].strip()):
            sd = d["sdr"].strip()
            if sd == getattr(self.cfg, "vessels_sdr", ""):     # the AIS receiver's now: never both
                # (logged only for a dongle: #542 found "Settings named , now the AIS receiver's dongle" on every
                # start when neither named one; Settings' "none" with no AIS dongle still falls to the config)
                if sd:
                    log(f"ADS-B: Settings named {sd}, now the AIS receiver's dongle ([vessels.receiver] sdr): "
                        "using [aircraft.receiver] sdr instead")
            else:
                return sd
        return self.cfg.aircraft_sdr

    def set_adsb_receiver(self, serial: str | None) -> str | None:
        """Settings > Radios (POST /api/adsb-receiver {sdr, confirm: true}; admins; the hub sends it here as a job):
        name the dongle for ADS-B ("" = none). A job it was running stops first; from then on it is the decoder's only
        (sizeup-adsb.service) and never one of the radios. A dongle unnamed is Off, set by a person: auto-assign never
        gives it a job by itself (it still has the filter and LNA on it). None, or why not (like set_mode)."""
        serial = (serial or "").strip()
        if serial:
            if why := adsbd.serial_problem(serial):
                return why
            if serial in (list(self.cfg.sdrs) + ([self.cfg.shared_device] if self.cfg.shared_device else [])):
                return f"{serial} is one of the radios listed in [radio] sdrs: take it out there first"
            if serial == getattr(self.cfg, "vessels_sdr", ""):
                return f"{serial} is the AIS receiver's dongle ([vessels.receiver] sdr): ADS-B needs its own"
            held = claims.other(serial)
            if held and held.get("mode") != adsbd.MODE:
                return f"SDR {self.sdr_name(serial)} is in use by {held.get('app', 'another app')} ({held.get('mode', '?')})"
            if why := self._ambiguity(serial):
                return f"SDR {self.sdr_name(serial)}: {why}"
            if self.reception.holds(serial):
                return f"SDR {self.sdr_name(serial)} is lent to a reception test: stop it first"
            if g := antenna.of_sdr(self.groups, serial):
                return f"SDR {self.sdr_name(serial)} is in antenna group {g.name}: take it out of the group first"
        old = self.adsb_sdr
        if serial == old:
            return None
        if self._adsb_file is None:
            return "no state folder here to keep the choice in ([cad] db)"
        with self._mode_lock:
            if serial and self.shared and self.assign.get(serial, OFF_MODE) != OFF_MODE:
                err = self.set_mode(OFF_MODE, serial, by="person")
                if err:
                    return f"its job couldn't be stopped first: {err}"
            try:
                tmp = self._adsb_file.with_name(f".{self._adsb_file.name}.{os.getpid()}")
                tmp.write_text(json.dumps({"sdr": serial, "at": time.time(), "by": "settings"}))
                os.replace(tmp, self._adsb_file)
            except OSError as e:
                return f"couldn't keep the choice: {e}"
            self.adsb_sdr = serial
            if serial:
                self._guard_adsb()                    # whatever ran there, assigned or not (#262)
                self.assign.pop(serial, None)
                self.set_by.pop(serial, None)
                self._listed = [sd for sd in self._listed if sd != serial]
            if old:
                self._auto_skip.add(old)
                if self.shared:
                    self.assign[old], self.set_by[old] = OFF_MODE, "person"
                self._seen.add(old)
            self._save_modes()
        log(f"sdr: ADS-B receiver: {self._sdr_tag(serial) if serial else 'none'}"
            + (f" (was {self._sdr_tag(old)}, now Off: never given a job by itself)" if old else "")
            + (" -> the decoder (sizeup-adsb) runs on it; sizeup's radios never use it" if serial else ""))
        return None

    def adsb_row(self, plugged: dict | None = None) -> dict:
        """Settings > Radios' "ADS-B receiver (reserved)" row: the dongle (or none), its decoder's state
        (sizeup/radio/adsbd.py's status), who holds it, and the forwarding to the hub."""
        sd = self.adsb_sdr
        if plugged is None:
            plugged = {s: p for _i, p, s in sdr_lookup.devices(self.cfg.rtl_fm)}
        st = adsbd.read_status() or {}
        if st and st.get("sdr") != sd:
            st = {}                                   # the decoder hasn't caught up with the change yet
        h = claims.holder(sd) if sd else None
        fwd = getattr(getattr(self, "link", None), "aircraft", None)
        src = "settings" if self._adsb_file and self._adsb_file.is_file() and sd != self.cfg.aircraft_sdr else (
            "config" if sd else "")
        return {"serial": sd, "name": self.sdr_name(sd) if sd else "", "present": sd in plugged if sd else None,
                "product": plugged.get(sd, "") if sd else "", "source": src,
                "held_by": {"app": h.get("app"), "mode": h.get("mode")} if h else None,
                "installed": Path(adsbd.READSB).exists() or bool(st),
                "gain": self.cfg.aircraft_gain, "bias_tee": self.cfg.aircraft_bias_tee,
                "decoder": {k: st.get(k) for k in ("state", "detail", "since", "messages_per_s", "aircraft", "with_pos",
                                                    "last_message_at", "restarts", "gain", "bias_tee",
                                                    # why it failed (#262): an older decoder has none of these
                                                    "cause", "holder", "tail", "recovery",
                                                    # the kernel's usbfs limit and readsb's USB transfers (#269)
                                                    "usbfs_mb", "buffer_kib")} if st else None,
                "forward": fwd.stats() if fwd is not None else None}

    def _save_modes(self) -> None:
        if self._mode_file:
            try:
                by = {sd: b for sd, b in self.set_by.items() if sd in self.assign}
                modes = dict(self.assign)
                modes.update(getattr(self, "_own", {}))   # a group's stand-in is saved on its own job (_groups_apply)
                lent = self.reception.lent()        # (#410) a dongle lent to a reception test is saved on its own job
                if lent is not None:
                    modes[lent[0]] = lent[1]
                    by.pop(lent[0], None)
                    if lent[2]:
                        by[lent[0]] = lent[2]
                self._mode_file.write_text(json.dumps({**modes, "_set_by": by}))
                self._save_standins()
            except OSError:
                pass

    def _sdr_tag(self, serial: str) -> str:
        name = self.sdr_name(serial)
        return f"{name} ({serial})" if name != serial else serial

    def _plugged(self) -> list[str]:
        """Serials plugged in now that sizeup may use (listed, or any with sdrs = "auto"; not ignored)."""
        devs = sdr_lookup.devices(self.cfg.rtl_fm)
        self._note_products(devs)
        here = dict.fromkeys(s for _i, _p, s in devs)
        return [s for s in here if s and not self._sdr_ignored(s) and (self.cfg.sdr_auto or s in self._listed)]

    def _covered(self, but: str = "") -> set[str]:
        """The jobs running now: on a dongle that is plugged in (a job whose dongle is gone is free)."""
        return {self.assign.get(sd, OFF_MODE) for sd in self._seen if sd != but} - {OFF_MODE}

    def _next_job(self, sd: str) -> str | None:
        """The first job in [radio] auto_assign_order no plugged-in dongle has and that can run on one dongle."""
        have = self._covered(but=sd)
        g = antenna.of_sdr(self.groups, sd)
        if g is not None:            # a grouped dongle: its group's first job no dongle of the group has as its own
            mine = {self._own_of(s) for s in g.sdrs if s != sd}
            return next((j for j in g.jobs if j in self.modes and j not in mine and j not in have
                         and j not in g.parked and self._group_runnable(j, have | {j})), None)
        for job in self.cfg.sdr_auto_order:
            if job == OFF_MODE or job not in self.modes or job in have or antenna.of_job(self.groups, job):
                continue                # (a group's job: only ever on its own dongles)
            if job == P25_MODE:
                ok, why = self.recorder.one_dongle()
                if why != self._p25_skip:
                    self._p25_skip = why
                    if why:
                        log(f"sdr: auto-assign skips {P25_MODE}: {why}")
                if not ok:
                    continue
            return job
        return None

    def _program_on(self, mode: str) -> str | None:
        """The dongle the program for `mode` (its rtl_fm, or trunk-recorder) is running on, if any."""
        if mode == P25_MODE:
            return self.recorder.on() if self.recorder is not None else None
        if mode in self._sys_jobs:
            rt, k = self._sys_jobs[mode]
            return rt.recorder.source_on(k)
        r = self._receiver(mode)
        return getattr(r.device, "serial", None) if r is not None and not r._stop.is_set() else None

    def _auto_assign(self, sd: str, head: str = "") -> str | None:
        """A dongle just appeared (or was there at startup): if it has no job and a person didn't
        choose Off for it, give it the next job (_next_job). A job whose dongle is unplugged is free:
        its program stops waiting there and runs here. Never a dongle another app holds, never one
        whose auto job already failed to start this run. The job it got, or None."""
        if not (self.shared and self.cfg.sdr_auto_assign):
            return None
        head = head or f"sdr: {self._sdr_tag(sd)}"
        with self._mode_lock:
            if self.assign.get(sd, OFF_MODE) != OFF_MODE or sd in self._auto_skip:
                return None                       # has a job (picked, auto or saved): _arrive
            if self.set_by.get(sd) == "person":
                log(f"{head} stays Off (set by a person)")
                return None
            held = claims.other(sd)
            if held:
                log(f"{head} in use by {held.get('app', 'another app')} ({held.get('mode', '?')}), not auto-assigned")
                return None
            if self._ambiguity(sd):
                log(f"{head} not auto-assigned: {self._ambiguity(sd)}")
                return None
            job = self._next_job(sd)
            if job is None:
                jobs = [j for j in self.cfg.sdr_auto_order if j in self.modes]
                log(f"{head} → Off (auto: {', '.join(jobs) or 'no jobs'} already covered)")
                return None
            self.switching = True
            try:
                for o in [o for o, m in self.assign.items() if m == job and o != sd]:   # unplugged ones
                    log(f"sdr: {job}'s dongle {self._sdr_tag(o)} is unplugged: {job} goes to {self.sdr_name(sd)}")
                    self._stop_mode(job, f"moved to SDR {self.sdr_name(sd)}", o)
                ok = self._start_mode(job, sd)
            finally:
                self.switching = False
            if not ok:
                self._auto_skip.add(sd)
                log(f"{head} → {job} (auto) didn't start: left Off")
                return None
            self.assign[sd], self.set_by[sd] = job, "auto"
            self._save_modes()
            log(f"{head} → {job} (auto)")
            return job

    def _arrive(self, sd: str) -> str | None:
        """One dongle plugged in (or there at startup). Off: _auto_assign. With a job that no other
        plugged-in dongle runs: it resumes here. With a job a replacement took while it was gone: set
        by auto, it is looked at like a new dongle; set by a person, it keeps it (warned)."""
        job = self.assign.get(sd, OFF_MODE)
        if job == OFF_MODE and sd not in self._own:
            return self._auto_assign(sd)
        if antenna.of_sdr(self.groups, sd) is not None or sd in self._own:
            return None                 # an antenna group's: its jobs come back by its plan (_groups_reconcile)
        tag = self._sdr_tag(sd)
        with self._mode_lock:
            if self.assign.get(sd, OFF_MODE) != job:
                return None
            other = next((o for o in sorted(self._seen) if o != sd and self.assign.get(o) == job), None)
            if other is None:
                on = self._program_on(job)
                if on != sd:                            # it ran on a replacement that is gone now: back here
                    if on is not None:
                        self._stop_mode(job, f"back on SDR {self.sdr_name(sd)}", on)
                    if not self._start_mode(job, sd):
                        self.assign[sd] = OFF_MODE
                        self.set_by.pop(sd, None)
                        self._save_modes()
                    log(f"sdr: {tag} back: {job} runs here again")
                return None
            if self.set_by.get(sd) == "person":
                log(f"sdr: WARNING {tag} back with {job} (set by a person), which {self.sdr_name(other)} also has now: "
                    f"kept; {job} runs on {self.sdr_name(self._program_on(job) or other)} until a job is picked in the web app")
                return None
            self.assign[sd] = OFF_MODE                 # its program already went to the replacement
            self.set_by.pop(sd, None)
            claims.release(sd)
            self._save_modes()
            return self._auto_assign(sd, head=f"sdr: {tag} back; {job} is on {self.sdr_name(other)}")

    def _sdr_arrivals(self) -> list[str]:
        """Look at what's plugged in: every dongle not there last time is an arrival (_arrive).
        Unplugging moves nothing. Right after startup, Off dongles wait (SDR_SETTLE_S) for the ones
        that had jobs, so the order USB attaches them in doesn't move jobs around. The jobs given."""
        with self._mode_lock:
            self._guard_adsb()
        here = self._plugged()
        again = [s for s in self._watch_ambiguous(sdr_lookup.devices(self.cfg.rtl_fm)) if s in here and s in self._seen]
        new = [s for s in here if s not in self._seen] + again
        gone = self._seen - set(here)
        self._seen = set(here)
        # auto_assign off, this watch runs for the antenna groups only: nothing else of it changes (_groups_reconcile)
        auto = self.cfg.sdr_auto_assign
        if auto:
            self._departures(gone)
        waiting = time.monotonic() < self._settle_until and any(
            m != OFF_MODE and sd not in self._seen for sd, m in self.assign.items())
        if waiting:
            for sd in [s for s in new if self.assign.get(s, OFF_MODE) == OFF_MODE]:
                log(f"sdr: {self._sdr_tag(sd)} waits up to {SDR_SETTLE_S:.0f} s for the dongles that had jobs")
                self._deferred.add(sd)
                new.remove(sd)
        else:
            new = [s for s in sorted(self._deferred) if s in self._seen] + new
            self._deferred.clear()
        given = [j for sd in new if (auto or antenna.of_sdr(self.groups, sd)) and (j := self._arrive(sd))]
        if auto:
            self._watch_failing()
        self._watch_noaudio(gone)
        if self.groups or self._own:
            self._groups_reconcile(settling=waiting)
        return given

    def _departures(self, gone: set[str]) -> None:
        """A dongle unplugged: nothing is reassigned. Only when its job is also kept on a plugged-in
        dongle (a person's, beside a replacement) does the job's program go to that one."""
        with self._mode_lock:
            for g in sorted(gone):
                job = self.assign.get(g, OFF_MODE)
                if job == OFF_MODE or self._program_on(job) != g:
                    continue
                if antenna.of_job(self.groups, job) is not None or g in self._own:
                    continue            # an antenna group's: its plan moves it (_groups_reconcile)
                o = next((o for o in sorted(self._seen) if self.assign.get(o) == job), None)
                if o is not None:
                    self._stop_mode(job, f"SDR {self.sdr_name(g)} unplugged", g)
                    if self._start_mode(job, o):
                        log(f"sdr: {self._sdr_tag(g)} unplugged: {job} runs on {self.sdr_name(o)}, which also has it")

    def _watch_failing(self) -> None:
        """An auto job whose program keeps failing on its dongle is logged once and left where it is:
        jobs aren't moved around between running dongles."""
        for sd, m in list(self.assign.items()):
            if m == OFF_MODE or self.set_by.get(sd) != "auto" or self._program_on(m) != sd:
                self._failing.discard(sd)
                continue
            r = self.recorder if m == P25_MODE else self._sys_jobs[m][0].recorder if m in self._sys_jobs \
                else self._receiver(m)
            st = r.status() if r is not None else {}
            if st.get("state") == "down" and st.get("restarts", 0) >= SDR_FAILING_RESTARTS:
                if sd not in self._failing:
                    self._failing.add(sd)
                    log(f"sdr: {self._sdr_tag(sd)} → {m} (auto) keeps failing ({st.get('detail', '')}); "
                        f"left as is: pick its job in the web app")
            elif st.get("state") == "ok":
                self._failing.discard(sd)

    # -- a dongle that opens but streams no audio (#703) --------------------------------------------------------------

    def _noaudio_quiet(self, sd: str) -> str:
        """Why a stall on this dongle doesn't count now (rtl_fm stopped or held on purpose), or ""."""
        if self._stopping.is_set():
            return "stopping"
        if self._started_mono is None or time.monotonic() - self._started_mono < NOAUDIO_GRACE_S:
            return "startup"
        if self.switching:
            return "a switch under way"
        upd = getattr(getattr(self, "station", None), "updates", None)
        try:
            if upd is not None and (upd.state() or {}).get("state") == "updating":
                return "an update under way"
        except Exception:  # noqa: BLE001 - a look, never in the way
            pass
        if claims.other(sd):
            return "another app holds it"
        return ""

    def _on_stall(self, r) -> None:
        """(the receiver's thread) Its rtl_fm opened the dongle and not a byte of audio came (fm.py, on_stall).
        NOAUDIO_STALLS of them within NOAUDIO_WINDOW_S: one USB reset (usbreset.py; none under WSL), then, at the next
        NOAUDIO_STALLS, the dongle is out ("no audio"): its antenna group runs its job on a healthy dongle if one can
        take it (_groups_reconcile; an out dongle is a last resort, never left idle with a job nowhere). Said once;
        Health alerts once (noaudio:<serial>). The reset runs outside the lock (it can take a second or two)."""
        sd = getattr(r.device, "serial", None)
        if not sd or not self.shared:
            return
        if self._noaudio_quiet(sd):
            self._stalls.pop(sd, None)
            return
        now = time.monotonic()
        with self._noaudio_lock:
            if sd in self._noaudio:
                return
            q = [t for t in self._stalls.get(sd, []) if now - t < NOAUDIO_WINDOW_S] + [now]
            self._stalls[sd] = q
            if len(q) < NOAUDIO_STALLS:
                return
            self._stalls.pop(sd, None)
            reset = sd not in self._reset_tried
            self._reset_tried.add(sd)
        head = f"sdr: SDR {self.sdr_name(sd)} ({r.channel.label}): {len(q)} stalls with no audio in {now - q[0]:.0f} s"
        if reset:
            why = usbreset.reset(sd)
            if not why:
                log(f"{head}: USB reset; it is out at the next {NOAUDIO_STALLS} like these")
                return
            log(f"{head}: no USB reset ({why})")
        with self._noaudio_lock:
            if sd in self._noaudio:
                return
            self._noaudio[sd] = {"since": time.time(), "job": r.channel.label, "tries": 0,
                                 "next": time.monotonic() + NOAUDIO_PROBE_S[0], "usb": usbreset.ident(sd), "gone": 0}
        self._save_noaudio()
        g = antenna.of_sdr(self.groups, sd)
        log(f"sdr: CRITICAL SDR {self.sdr_name(sd)} streams no audio ({r.channel.label}): out "
            + (f"of antenna group {g.name}: its job runs on a healthy dongle of it if one can take it, else stays and "
               "retries here; " if g else "(no antenna group: nothing to move to); ")
            + f"back when it streams again (tried in {NOAUDIO_PROBE_S[0] / 60:.0f} min), a person picks its job, or it "
            "is plugged in again")

    def _on_audio(self, r) -> None:
        """(the receiver's thread) Audio from the dongle: its stalls forgotten, and a dongle out for no audio is back."""
        sd = getattr(r.device, "serial", None)
        if not sd:
            return
        self._stalls.pop(sd, None)
        self._reset_tried.discard(sd)
        self._noaudio_clear(sd, f"streams again ({r.channel.label})")

    def _noaudio_clear(self, sd: str, why: str) -> bool:
        with self._noaudio_lock:
            st = self._noaudio.pop(sd, None)
            self._stalls.pop(sd, None)
            self._reset_tried.discard(sd)
        if st is not None:
            log(f"sdr: SDR {self.sdr_name(sd)} {why}: back after {fm_mmss(time.time() - st['since'])} of no audio")
            self._save_noaudio()
        return st is not None

    NOAUDIO_FILE = "antenna_noaudio.json"   # the dongles out for no audio ({serial: {since, job, usb}}): kept over a restart

    def _noaudio_path(self) -> Path | None:
        return self._mode_file.with_name(self.NOAUDIO_FILE) if self._mode_file else None

    def _save_noaudio(self) -> None:
        p = self._noaudio_path()
        if p is None:
            return
        with self._noaudio_lock:
            cur = {sd: {"since": st["since"], "job": st["job"], "usb": list(st["usb"]) if st["usb"] else None}
                   for sd, st in self._noaudio.items()}
        try:
            if cur:
                tmp = p.with_name(f".{p.name}.{os.getpid()}.{threading.get_ident()}")   # (two threads may save at once)
                tmp.write_text(json.dumps(cur))
                os.replace(tmp, p)
            else:
                p.unlink(missing_ok=True)
        except OSError as e:
            log(f"sdr: couldn't keep the no-audio dongles ({p.name}): {e}")

    def _load_noaudio(self) -> None:
        """At startup: the dongles that were out for no audio when sizeup stopped stay out (a restart or an update
        never hands a job back to a dead dongle for another round of stalls), each only if it is plugged in at the
        same USB address (none to compare: kept); a replug since, or one not there, starts fresh."""
        p = self._noaudio_path()
        try:
            d = json.loads(p.read_text()) if p and p.is_file() else {}
        except (OSError, ValueError):
            d = {}
        here = {s for _i, _p, s in sdr_lookup.devices(self.cfg.rtl_fm) if s} if d else set()
        for sd, st in (d.items() if isinstance(d, dict) else ()):
            try:                                     # (one bad entry never keeps the station's radios from starting)
                since = st.get("since") if isinstance(st, dict) else None
                if sd not in here or not isinstance(since, (int, float)) or isinstance(since, bool) \
                        or not math.isfinite(since) or not NOAUDIO_SINCE_MIN <= since <= time.time() + 86400:
                    continue
                usb = tuple(st["usb"]) if isinstance(st.get("usb"), list) and len(st["usb"]) == 2 else None
                now_at = usbreset.ident(sd)
                if usb is not None and now_at is not None and now_at != usb:
                    log(f"sdr: SDR {self.sdr_name(sd)} was out for no audio; on a new USB address now: tried again")
                    continue
                self._noaudio[sd] = {"since": float(since), "job": str(st.get("job") or "")[:60], "tries": 0,
                                     "next": time.monotonic() + NOAUDIO_PROBE_S[0], "usb": usb, "gone": 0}
                self._gusable[sd], self._gseen[sd] = False, (False, time.monotonic())
                log(f"sdr: SDR {self.sdr_name(sd)} still out for no audio (since "
                    f"{time.strftime('%H:%M', time.localtime(since))}, as when sizeup stopped)")
            except Exception as e:  # noqa: BLE001
                self._noaudio.pop(sd, None)
                log(f"sdr: {self.NOAUDIO_FILE}: entry {str(sd)[:40]!r} skipped ({type(e).__name__})")
        if d and not self._noaudio:
            self._save_noaudio()

    def _watch_noaudio(self, gone: set[str], here: list[str] | None = None) -> None:
        """(the sdr-watch thread) Each dongle out for no audio: plugged in again ends it (missing from two looks in a
        row that listed other dongles, then back; or a new USB device number); an idle one (its job runs on a healthy
        dongle, or none) is tried again with rtl_fm at NOAUDIO_PROBE_S (_probe), never while another app or a
        reception test has it."""
        now = time.monotonic()
        trusted = bool(self._seen)              # (an empty look, librtlsdr failing: never "unplugged")
        for sd, st in list(self._noaudio.items()):
            if sd not in self._seen:
                if trusted:
                    st["gone"] = st.get("gone", 0) + 1
                continue
            if st.get("gone", 0) >= 2:
                self._noaudio_clear(sd, "plugged in again")
                continue
            st["gone"] = 0
            if st["usb"] is not None and (u := usbreset.ident(sd)) is not None and u != st["usb"]:
                self._noaudio_clear(sd, "on a new USB address (replugged)")
                continue
            if sd in self._probing or now < st["next"]:
                continue
            if any(m != OFF_MODE and self._program_on(m) == sd for m in self.modes):
                continue                    # it runs a job (a last resort): its first audio ends it (_on_audio)
            lent = self.reception.lent()
            if claims.other(sd) or self.reception.holds(sd) or (lent and lent[0] == sd):
                st["next"] = now + NOAUDIO_PROBE_S[0]       # (not a try)
                continue
            self._probing.add(sd)
            threading.Thread(target=self._probe_noaudio, args=(sd,), name="sdr-probe", daemon=True).start()

    def _probe_noaudio(self, sd: str) -> None:
        try:
            ok = self._probe(sd)
        except Exception as e:  # noqa: BLE001 - a try, never in the way
            ok = False
            log(f"sdr: SDR {self.sdr_name(sd)} no-audio probe: {type(e).__name__}: {e}")
        finally:
            self._probing.discard(sd)
        if ok:
            self._noaudio_clear(sd, "streams again (tried with rtl_fm)")
            return
        with self._noaudio_lock:
            st = self._noaudio.get(sd)
            if st is None:
                return
            if ok is None:                                  # couldn't try (another app's claim): not a try
                st["next"] = time.monotonic() + NOAUDIO_PROBE_S[0]
                return
            st["tries"] += 1
            st["next"] = time.monotonic() + NOAUDIO_PROBE_S[min(st["tries"], len(NOAUDIO_PROBE_S) - 1)]
            first = st["tries"] == 1
        if first:
            log(f"sdr: SDR {self.sdr_name(sd)} still streams no audio: tried again every "
                f"{', '.join(f'{x / 60:.0f}' for x in NOAUDIO_PROBE_S[1:])} min")

    def _probe(self, sd: str) -> bool | None:
        """rtl_fm on this idle dongle for NOAUDIO_PROBE_LEN_S, on its job's frequency: True when audio came the whole
        time (no gap over a second, about half the bytes at least), False when not, None when it couldn't be tried
        (not found, another app's claim). sizeup's claim is held meanwhile and let go after, only if it took it."""
        idx = sdr_lookup.resolve(sd, self.cfg.rtl_fm)
        if idx is None:
            return None
        if claims.other(sd):
            return None
        took = claims.holder(sd) is None                    # (a claim of ours already there: left as it is)
        if took and not claims.claim(sd, "no-audio test"):
            return None
        job = (self._noaudio.get(sd) or {}).get("job", "")
        mhz = next((c.mhz for c in self.cfg.channels if c.label == job and c.mhz), 460.0)
        p = None
        try:
            p = subprocess.Popen(self._probe_argv(idx, mhz), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 start_new_session=True, env=child_env())
            # the first bytes within STALL_S (a dongle can be slow to open, over usbipd), then audio for
            # NOAUDIO_PROBE_LEN_S from that first byte with no gap over a second
            opened, first, last, got = time.monotonic(), None, None, 0
            while p.poll() is None:
                now = time.monotonic()
                if first is None and now - opened > fm_mod.STALL_S:
                    return False                            # never started
                if first is not None and now - first >= NOAUDIO_PROBE_LEN_S:
                    break
                r, _w, _x = select_mod.select([p.stdout], [], [], 0.25)
                if r:
                    chunk = os.read(p.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    got, last = got + len(chunk), time.monotonic()
                    first = first if first is not None else last
                elif last is not None and time.monotonic() - last > 1.0:
                    return False                            # a gap: not streaming
            return first is not None and time.monotonic() - first >= NOAUDIO_PROBE_LEN_S \
                and got >= 24000 * NOAUDIO_PROBE_LEN_S      # (half its 2 bytes a sample at least)
        except OSError:
            return False
        finally:
            if p is not None and p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                    p.wait(timeout=3)
                except Exception:  # noqa: BLE001
                    try:
                        os.killpg(p.pid, signal.SIGKILL)
                    except Exception:  # noqa: BLE001
                        pass
            if took and not any(m != OFF_MODE and self._program_on(m) == sd for m in self.modes):
                claims.release(sd)

    def _probe_argv(self, idx, mhz: float) -> list[str]:
        return [self.cfg.rtl_fm or "rtl_fm", "-d", str(idx), "-f", f"{mhz * 1e6:.0f}", "-s", "24000", "-"]

    def noaudio_row(self, sd: str) -> dict | None:
        st = self._noaudio.get(sd)
        return ({"since": st["since"], "job": st["job"], "retry_min": [round(x / 60) for x in NOAUDIO_PROBE_S]}
                if st else None)

    # -- antenna groups (sizeup/radio/groups.py) ---------------------------------------------------------------------

    def _own_of(self, sd: str) -> str:
        """A dongle's own job, the one picked for it: a stand-in keeps it aside (_own) while it runs another's."""
        return self._own.get(sd, self.assign.get(sd, OFF_MODE))

    def _lock_saved(self) -> None:
        """At startup: a saved job the groups don't allow there (a dongle renamed by hand, a job renamed since, a groups
        file put back): a fire job runs where it was saved, said loudly and shown (groups_state "conflicts", Health);
        any other starts Off, said once. A fire job is never turned off by a lock."""
        for sd, m in list(self.assign.items()):
            why = (self._locked(m, sd) or self._parked(m)) if m != OFF_MODE else ""
            if why and self.fire_job(m):
                log(f"sdr: CRITICAL {self._sdr_tag(sd)} runs {m} against the antenna groups ({why}): kept running; "
                    "fix the group in Settings > Platform > Stations > Receivers")
            elif why:
                log(f"sdr: {self._sdr_tag(sd)}: {m} not started: {why}")
                self.assign[sd] = OFF_MODE
                self.set_by.pop(sd, None)

    def _load_standins(self) -> None:
        """At startup: the stand-ins that ran when sizeup stopped (antenna_standins.json, _save_standins) run again
        where they ran, before anything else starts: an update or a restart in a shortage never gives the job back to
        the dongle that is still gone (the county's trunk-recorder service keeps running on the stand-in, #71). Its
        owner counts as gone until it has been back GROUP_HOLD_S. One whose stand-in dongle isn't plugged in now, or
        that no longer fits the groups, is dropped."""
        p = self._mode_file.with_name(antenna.STANDINS) if self._mode_file else None
        try:
            d = json.loads(p.read_text()) if p and p.is_file() else {}
        except (OSError, ValueError):
            d = {}
        mono = time.monotonic()
        here = {s for _i, _p, s in sdr_lookup.devices(self.cfg.rtl_fm) if s} if d else set()
        for sd, job in (d.items() if isinstance(d, dict) else ()):
            if sd not in here:                 # the stand-in itself gone now: the owner runs its own job, as saved
                continue
            g = antenna.of_sdr(self.groups, sd)
            own = self.assign.get(sd, OFF_MODE)
            owners = [o for o in (g.sdrs if g else ()) if o != sd and self.assign.get(o) == job]
            if g is None or job not in g.jobs or job in g.parked or not owners or \
                    (own != OFF_MODE and own not in g.jobs) or any(o in self._own for o in owners):
                continue
            self._own[sd], self.assign[sd] = own, job
            for o in owners:
                self._gusable[o], self._gseen[o] = False, (False, mono)
            log(f"sdr: group {g.name}: SDR {self.sdr_name(sd)} runs {job} again for SDR "
                f"{', '.join(self.sdr_name(o) for o in owners)} (as when sizeup stopped)")

    def _save_standins(self) -> None:
        p = self._mode_file.with_name(antenna.STANDINS) if self._mode_file else None
        if p is None:
            return
        cur = {sd: self.assign.get(sd, OFF_MODE) for sd in getattr(self, "_own", {})}
        if cur:
            tmp = p.with_name(f".{p.name}.{os.getpid()}")
            tmp.write_text(json.dumps(cur))
            os.replace(tmp, p)
        else:
            p.unlink(missing_ok=True)

    def _locked(self, mode: str, sdr: str, gs: list | None = None) -> str:
        """Why `mode` may not run on `sdr` under the antenna groups `gs` (default: the groups now), or ""."""
        gs = self.groups if gs is None else gs
        if mode == OFF_MODE:
            return ""
        g, gj = antenna.of_sdr(gs, sdr), antenna.of_job(gs, mode)
        if g is not None and mode not in g.jobs:
            return f"SDR {self.sdr_name(sdr)} is locked to {g.name}: {', '.join(g.jobs)}"
        if gj is not None and sdr not in gj.sdrs:
            return f"{mode} is locked to {gj.name}: SDR {', '.join(self.sdr_name(s) for s in gj.sdrs)}"
        return ""

    def _parkable(self, job: str) -> bool:
        """(#637) A job a group may park: never the county's trunk-recorder or paging (fire coverage)."""
        return job != P25_MODE and self._kind.get(job) != "paging"

    def _parked(self, mode: str, gs: list | None = None) -> str:
        """Why `mode` may run on no dongle: parked in its antenna group (#637: switched off there on purpose), or "".
        Never the county's or paging (_parkable): a person can always pick those, whatever a file says."""
        if mode == OFF_MODE or not self._parkable(mode):
            return ""
        g = antenna.of_job(self.groups if gs is None else gs, mode)
        return f"{mode} is parked in {g.name}: unpark it first" if g is not None and mode in g.parked else ""

    def _unpark_unparkable(self) -> None:
        """At startup: a parked job that may not be parked (the county's, paging) in the groups file (edited by hand,
        a backup put back, a fireground made a paging channel since) is unparked, said CRITICAL once, and the file
        written again: its "no dongle has" warning is back, and nothing keeps a person from picking it."""
        out, dropped = [], []
        for g in self.groups:
            bad = [j for j in g.parked if not self._parkable(j)]
            dropped += [(g.name, j) for j in bad]
            out.append(dataclasses.replace(g, parked=tuple(j for j in g.parked if j not in bad)) if bad else g)
        if not dropped:
            return
        self.groups = out
        for name, j in dropped:
            log(f"sdr: CRITICAL antenna group {name}: {j} can't be parked (fire coverage): unparked")
        try:
            if self._groups_file is not None:
                antenna.save(self._groups_file, out)
        except OSError as e:
            log(f"sdr: antenna groups: couldn't write the unparked groups back: {e}")

    def _group_runnable(self, job: str, on: set[str]) -> bool:
        """A job a group may give a dongle, beside the jobs `on`: the county's trunk-recorder only when one dongle
        runs its config; another system's side only when the sides that would run cover a control channel of it
        (trunkrecd.covers: MRRS 770 alone decodes the 770 side's)."""
        if job == P25_MODE:
            return self.recorder is not None and self.recorder.one_dongle()[0]
        if job in self._sys_jobs:
            rt = self._sys_jobs[job][0]
            return bool(rt.system.covered([k for j, (r, k) in self._sys_jobs.items() if r is rt and j in on]))
        return job in self.modes

    def _group_usable_now(self, sd: str, here: set[str], devs, last_resort: bool = False) -> bool:
        """A grouped dongle can run a job now: plugged in, not reserved, not lent to a reception test, not another
        app's, its serial on one dongle, and no stand-in failed to start on it lately; and streaming audio (#703:
        one out for no audio is out, as one unplugged, unless last_resort: then only that is overlooked)."""
        if sd not in here or self._sdr_ignored(sd) or self.reception.holds(sd) or (sd in self._noaudio and not last_resort):
            return False
        lent = self.reception.lent()
        if lent is not None and lent[0] == sd:
            return False
        if self._gfail.get(sd, 0.0) > time.monotonic() or claims.other(sd):
            return False
        if self._ambiguity(sd, devs):
            # #242: a program already running keeps the dongle it opened; only one that can't start there is moved
            job = self.assign.get(sd, OFF_MODE)
            return job != OFF_MODE and self._program_on(job) == sd and self._job_state(job) == "ok"
        return True

    def _job_state(self, job: str) -> str:
        r = self.recorder if job == P25_MODE else self._sys_jobs[job][0].recorder if job in self._sys_jobs \
            else self._receiver(job)
        try:
            return str((r.status() if r is not None else {}).get("state") or "")
        except Exception:  # noqa: BLE001 - a look, never in the way
            return ""

    def _group_view(self, sd: str, now: bool) -> bool:
        """Usable as the plan takes it. The first look takes it as usable (a dongle still attaching moves nothing);
        a change counts once it has held: gone GROUP_HOLD_S; back GROUP_HOLD_S, or longer for a dongle that went
        again soon after it came back (GROUP_BACK_HOLD_S per flap in a row, GROUP_FLAP_S): a flapping dongle's
        job stays on its working stand-in instead of moving back and forth."""
        mono = time.monotonic()
        if sd not in self._gusable:
            self._gusable[sd], self._gseen[sd] = True, (True, mono)
        was = self._gseen.get(sd)
        if was is None or was[0] != now:
            self._gseen[sd] = was = (now, mono)
        flaps, back_at = self._gflap.get(sd, (0, None))
        hold = GROUP_HOLD_S if not now or not flaps else max(
            GROUP_HOLD_S, GROUP_BACK_HOLD_S[min(flaps, len(GROUP_BACK_HOLD_S)) - 1])
        if self._gusable[sd] != now and mono - was[1] >= hold:
            self._gusable[sd] = now
            if now:
                self._gflap[sd] = (flaps, mono)
            else:
                flaps = flaps + 1 if back_at is not None and mono - back_at < GROUP_FLAP_S else 0
                self._gflap[sd] = (flaps, None)
                if flaps:
                    nxt = max(GROUP_HOLD_S, GROUP_BACK_HOLD_S[min(flaps, len(GROUP_BACK_HOLD_S)) - 1])
                    log(f"sdr: SDR {self.sdr_name(sd)} gone again {mono - back_at:.0f} s after it came back: its job "
                        f"comes back to it only once it has stayed {nxt:.0f} s")
        return self._gusable[sd]

    def _groups_reconcile(self, settling: bool = False) -> None:
        """Each antenna group's plan (groups.plan), applied: while one of its dongles can't run, the rest run the
        highest-priority jobs of the admin's mapping; once it is back, each runs its own job again. settling: right
        after startup, while the dongles that had jobs may still be attaching: looked at, nothing moved."""
        if not self.shared:
            return
        with self._mode_lock:
            devs = sdr_lookup.devices(self.cfg.rtl_fm)
            here = {s for _i, _p, s in devs if s}
            lent = self.reception.lent()
            moves: dict[str, str] = {}
            for sd in [s for s in self._own if antenna.of_sdr(self.groups, s) is None]:
                if lent and lent[0] == sd or self._gfail.get(sd, 0.0) > time.monotonic():
                    continue
                if sd in here:                      # its group is gone (groups changed): its own job again
                    moves[sd] = self._own[sd]
                else:
                    self._settle_own(sd)
            for g in self.groups:
                usable = [s for s in g.sdrs if self._group_view(s, self._group_usable_now(s, here, devs))]
                if settling:
                    continue
                # (#703) out for no audio, but there and otherwise fine: a last resort for a job no healthy dongle can
                # take (it keeps retrying there), never left idle with its job nowhere
                spare_out = [s for s in g.sdrs if s not in usable and s in self._noaudio
                             and self._group_usable_now(s, here, devs, last_resort=True)]
                for s in [s for s in g.sdrs if s not in usable and s not in spare_out and s in self._own
                          and not (lent and lent[0] == s)]:
                    self._settle_own(s)             # a stand-in gone: back on its own job, where it waits
                own = {s: self._own_of(s) for s in g.sdrs if not (lent and lent[0] == s)}
                # a dongle on a job outside its group or parked there (kept at startup, _lock_saved): left as it is,
                # never planned
                for s in [s for s, m in own.items() if m != OFF_MODE and (m not in g.jobs or m in g.parked)]:
                    own.pop(s)
                    usable = [x for x in usable if x != s]
                # (a group is the admin's consent to moves inside it: spares with auto_assign off too)
                spares = [s for s in usable if own.get(s) == OFF_MODE and self.set_by.get(s) != "person"
                          and s not in self._auto_skip]
                plan, short = antenna.plan(g, own, usable, spares, dict(self.assign), self.fire_job,
                                           self._group_runnable)
                for job in list(short):             # (#703) the last resort, highest job first: the out dongle that
                    # runs it now, else its own, else any out one free in the plan
                    free = sorted([s for s in spare_out if s not in plan],
                                  key=lambda s: (self.assign.get(s) != job, own.get(s) != job))
                    if free and self._group_runnable(job, (set(plan.values()) - {OFF_MODE}) | {job}):
                        plan[free[0]] = job
                        short.remove(job)
                if short != self._gshort.get(g.name, []):
                    gone = [self.sdr_name(s) for s in g.sdrs if s not in usable and own.get(s, OFF_MODE) != OFF_MODE]
                    log(f"sdr: group {g.name}: " + (f"short of dongles (SDR {', '.join(gone) or '?'}): "
                                                    f"{', '.join(short)} not running" if short else "every job running"))
                self._gshort[g.name] = short
                for s, job in plan.items():      # (also its own job, there but not running on it: started)
                    p = self._program_on(job) if job != OFF_MODE else s
                    if lent and p == lent[0]:
                        continue                    # (#410) a reception test has that job's program: never taken
                    if self.assign.get(s, OFF_MODE) != job or p != s:
                        moves[s] = job
            if moves:
                self._groups_apply(moves)
            for s in [s for s, m in self._own.items() if self.assign.get(s, OFF_MODE) == m]:
                del self._own[s]                    # (a person picked the job it stood in with: its own now)

    def _settle_own(self, sd: str) -> None:
        """A stand-in that can't run any more (unplugged, or its group gone while it is): what it ran stops there and
        it is back on its own job, which waits for it like any other."""
        cur, own = self.assign.get(sd, OFF_MODE), self._own.pop(sd)
        if cur != OFF_MODE and self._program_on(cur) == sd:
            self._stop_mode(cur, f"SDR {self.sdr_name(sd)} gone", sd)
        self.assign[sd] = own
        self._save_modes()

    def _groups_apply(self, moves: dict[str, str]) -> None:
        """Switch the dongles a plan changed (under the mode lock): every program that leaves a dongle stops first,
        then each starts on its new one. A stand-in's own job is kept aside (_own): saved, shown, and given back."""
        own = {sd: self._own_of(sd) for sd in moves}
        stops: list[tuple[str, str]] = []
        for sd, job in moves.items():
            old = self.assign.get(sd, OFF_MODE)
            p = self._program_on(job) if job != OFF_MODE else None
            for x in ((old, sd) if old != OFF_MODE else None, (job, p) if p is not None and p != sd else None):
                if x is not None and x not in stops:
                    stops.append(x)
        self.switching = True
        for rt in self.systems.values():           # (trunkrecd: a group's move keeps a flapping system's hold)
            rt.recorder.group_move = True
        try:
            for job, sd in stops:
                self._stop_mode(job, f"antenna group: {job} off SDR {self.sdr_name(sd)}", sd)
            if stops:
                time.sleep(SWITCH_PAUSE_S)         # let the dongles go before the next programs open them
            # (#637) the county's trunk-recorder is asked for first: another system's start in the same step then
            # finds it on and waits until it is up (trunkrecd.SystemSupervisor._county_first), whatever the order
            # of the groups
            for sd, job in sorted(moves.items(), key=lambda m: m[1] != P25_MODE):
                old = self.assign.get(sd, OFF_MODE)
                ok = job == OFF_MODE or self._start_mode(job, sd)
                self.assign[sd] = job if ok else OFF_MODE
                if self.assign[sd] == own[sd]:
                    self._own.pop(sd, None)
                else:
                    self._own[sd] = own[sd]
                g = antenna.of_sdr(self.groups, sd)
                head = f"sdr: group {g.name if g else '(none)'}: SDR {self.sdr_name(sd)}: {old} -> {job}"
                if not ok:
                    self._gfail[sd] = time.monotonic() + GROUP_RETRY_S
                    self._gusable[sd], self._gseen[sd] = False, (False, time.monotonic())   # (not tried every tick)
                    log(f"{head} didn't start: Off, tried again in {GROUP_RETRY_S:.0f} s")
                elif job == own[sd]:
                    log(f"{head} (its own job again)")
                else:
                    who = [self.sdr_name(o) for o in (g.sdrs if g else ()) if o != sd and self._own_of(o) == job]
                    log(f"{head} (for SDR {', '.join(who) or '?'}; its own {own[sd]} until then)")
            # a job a stand-in gave up whose dongle is in no group now (groups changed during a shortage): its program
            # waits on that dongle again, as any job's does, and resumes when it is plugged back in
            for job in {j for j, _sd in stops} - set(self.assign[s] for s in moves):
                o = next((o for o, m in self.assign.items() if m == job and antenna.of_sdr(self.groups, o) is None
                          and o not in self._own), None)
                if o is not None and self._program_on(job) is None and self._start_mode(job, o):
                    log(f"sdr: {job} waits on SDR {self.sdr_name(o)} again (no antenna group)")
        finally:
            self.switching = False
            for rt in self.systems.values():
                rt.recorder.group_move = False
        self._save_modes()

    def _fire_rank(self, job: str) -> int | None:
        """The pinned order of fire jobs within a group: the county's trunk-recorder, paging, a fireground."""
        if job == P25_MODE:
            return 0
        kind = self._kind.get(job)
        return 1 if kind == "paging" else 2 if kind == "traffic" else None

    def _running_after(self, gs: list) -> set[str]:
        """The jobs that would run on the dongles there now under the groups `gs` (each group's plan as it would be
        made now; a dongle in no group: its own job)."""
        devs = sdr_lookup.devices(self.cfg.rtl_fm)
        here = {s for _i, _p, s in devs if s}
        lent = self.reception.lent()
        out = set()
        for sd in sorted(set(self.assign) | set(self._own)):
            m = self._own_of(sd)
            if sd in here and antenna.of_sdr(gs, sd) is None and m != OFF_MODE and not (lent and lent[0] == sd) \
                    and not self._locked(m, sd, gs):
                out.add(m)
        for g in gs:
            own = {s: self._own_of(s) for s in g.sdrs if not (lent and lent[0] == s)}
            usable = [s for s in g.sdrs if s in here and self._gusable.get(s, True) and own.get(s, OFF_MODE) in
                      (OFF_MODE, *g.jobs) and own.get(s, OFF_MODE) not in g.parked]
            spares = [s for s in usable if own.get(s) == OFF_MODE and self.set_by.get(s) != "person"]
            plan, _ = antenna.plan(g, own, usable, spares, dict(self.assign), self.fire_job, self._group_runnable)
            out |= set(plan.values()) - {OFF_MODE}
        return out

    def set_antenna_groups(self, raw, confirm: str = "") -> str | None:
        """Settings > Radios > Receivers (POST /api/antenna-groups {groups: [{name, sdrs, jobs}], confirm?}; admins; the
        hub sends it here as a job): the antenna groups, all of them ([]: none, as before). Refused while what is
        picked now wouldn't fit them (a grouped dongle on a job outside its group, a group's job on a dongle outside
        it): the person switches that first. A save that would stop a running fire job (in a shortage: a group deleted,
        a stand-in taken out) or ranks fire jobs against the pinned order (the county's trunk-recorder, paging,
        firegrounds) is asked ("confirm: <ask>") and goes through only with confirm = that very <ask>: if what it
        would stop changed in between (a dongle dropped), the new ask comes back instead. None, or why not."""
        if not self.shared:
            return "each channel has its own dongle: nothing to group"
        if self._groups_file is None:
            return "no state folder here to keep the groups in ([storage] clips_dir)"
        gs, why = antenna.parse(raw)
        if why:
            return why
        with self._mode_lock:
            known = set(self.sdrs) | {s for g in self.groups for s in g.sdrs}
            for g in gs:
                bad = next((j for j in g.jobs if j not in self.modes), None)
                if bad:
                    return f"{g.name}: no job {bad!r} here"
                for s in g.sdrs:
                    if s == self.adsb_sdr or self._sdr_ignored(s):
                        return f"SDR {self.sdr_name(s)} is reserved (ADS-B, AIS or sdr_ignore): never in a group"
                    if s not in known:
                        return f"{g.name}: no SDR {s!r} here"
            # (#637) never parked: the county's trunk-recorder and paging (the alert that no dongle has one stays);
            # a reception test's job while it runs
            for g in gs:
                if bad := next((j for j in g.parked if not self._parkable(j)), None):
                    return f"{bad} can't be parked (fire coverage): take it out of {g.name}, or give it a dongle"
            t = getattr(self.reception, "active", None)
            testing = set(t.get("plan") or []) if isinstance(t, dict) else set()
            if bad := next((j for g in gs for j in g.parked if j in testing), None):
                return f"a reception test runs {bad}: stop it before parking {bad}"
            lent = self.reception.lent()
            for sd in sorted(known | set(self.assign)):
                m = lent[1] if lent and lent[0] == sd else self._own_of(sd)
                g, gj = antenna.of_sdr(gs, sd), antenna.of_job(gs, m)
                if m == OFF_MODE:
                    continue
                if g is not None and m not in g.jobs:
                    return f"SDR {self.sdr_name(sd)} runs {m}: add {m} to {g.name}, or switch SDR {self.sdr_name(sd)} first"
                if gj is not None and sd not in gj.sdrs:
                    return f"{m} runs on SDR {self.sdr_name(sd)}: add it to {gj.name}, or switch it first"
                if gj is not None and m in gj.parked:       # (#637) parking never stops a job: Off first
                    return f"SDR {self.sdr_name(sd)} runs {m}: switch it Off before parking {m}"
            asks = [f"{w}: in a fallback the higher one takes the other's dongle"
                    for g in gs if (w := antenna.fire_order(g, self._fire_rank))]
            was = {j for g in self.groups for j in g.parked}
            if fire := [j for g in gs for j in g.parked if j not in was and self.fire_job(j)]:
                # (#637) a fireground parked: no warning that no dongle has it any more, asked once when parked
                asks.append(f"Parking {', '.join(fire)} keeps a fire channel off with no warning")
            here = {s for _i, _p, s in sdr_lookup.devices(self.cfg.rtl_fm) if s}
            now = {m for sd, m in self.assign.items() if m != OFF_MODE and sd in here and self._program_on(m) == sd}
            stops = sorted(j for j in now - self._running_after(gs) if self.fire_job(j))
            if stops:
                asks.insert(0, f"Saving stops {', '.join(stops)} (a dongle of its group is gone)")
            ask = ". ".join(asks) + "." if asks else ""
            if ask and confirm != ask:
                if confirm:
                    log(f"sdr: antenna groups not saved: confirmed {confirm!r}, the station now asks {ask!r}")
                return self.CONFIRM + ask
            if ask:
                log(f"sdr: antenna groups saved with a confirm: {ask}")
            try:
                antenna.save(self._groups_file, gs)
            except OSError as e:
                return f"couldn't keep the groups: {e}"
            self.groups, self._groups_problem = gs, ""
            self._gshort = {k: v for k, v in self._gshort.items() if any(g.name == k for g in gs)}
            for s in [s for s in self._gseen if antenna.of_sdr(gs, s) is None]:
                self._gseen.pop(s, None)
                self._gusable.pop(s, None)
            log("sdr: antenna groups: " + ("; ".join(
                f"{g.name}: SDR {', '.join(self.sdr_name(s) for s in g.sdrs)} · {' > '.join(g.jobs)}"
                + (f" · parked {', '.join(g.parked)}" if g.parked else "") for g in gs)
                or "none"))
            self._groups_reconcile()
        if self.groups and self._started:
            self._start_watch()
        return None

    def _group_row(self, sd: str) -> dict:
        """A dongle's row in sdr(), for its antenna group: {"group"}; a stand-in's {"own": its own job, "for": the
        dongles it stands in for}; one whose job runs on a stand-in: {"on": that dongle}. {} outside groups."""
        g = antenna.of_sdr(self.groups, sd)
        if g is None:
            return {}
        out: dict = {"group": g.name}
        job = self.assign.get(sd, OFF_MODE)
        if sd in self._own:
            out["own"] = self._own[sd]
            out["for"] = [o for o in g.sdrs if o != sd and self._own_of(o) == job and job != OFF_MODE]
        elif job != OFF_MODE:
            on = next((o for o in g.sdrs if o != sd and o in self._own and self.assign.get(o) == job), None)
            if on:
                out["on"] = on
        return out

    def groups_state(self) -> list[dict]:
        """sdr()["groups"]: each group, its dongles that can run now, its wanted jobs without a dongle ("short"), the
        jobs it lists that are no dongle's own anywhere and not parked ("unowned"), its parked jobs ("parked", only
        when there are), and the dongles that run a job against it ("conflicts": {serial: job}, kept at startup:
        _lock_saved)."""
        owns = {self._own_of(s) for s in set(self.assign) | set(self._own)}
        out = []
        for g in self.groups:
            conf = {s: m for s in set(self.assign) | set(self._own)
                    if (m := self._own_of(s)) != OFF_MODE and (self._locked(m, s) or self._parked(m))
                    and (s in g.sdrs or m in g.jobs)}
            out.append({**g.row(), "usable": [s for s in g.sdrs if self._gusable.get(s)],
                        "short": list(self._gshort.get(g.name, [])),
                        # (#637) a parked job is switched off on purpose: never "no dongle has it"
                        "unowned": [j for j in g.jobs if j not in owns and j not in g.parked], "conflicts": conf})
        return out

    # -- a dongle swapped for a new one (sizeup/radio/replace.py) ----------------------------------------------------

    def _load_seen(self) -> dict[str, dict]:
        try:
            d = json.loads(self._seen_file.read_text()) if self._seen_file else {}
        except (OSError, ValueError):
            d = {}
        return {str(k): v for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}

    def _note_seen(self, devs: list[tuple[int, str, str]], ports: dict[str, str] | None = None) -> None:
        """Each dongle plugged in now (its serial on one dongle): seen now, on its USB port, with the tuner rtl_fm
        reported on it; a serial never seen before also gets "first" (when it first appeared: auto-replace takes only
        a dongle that appeared after the gone one was last seen, never an old spare). sdr_seen.json is written when one
        of those changes, else every SEEN_WRITE_S."""
        now = time.time()
        tuners = {sd: r.tuner for r in self.receivers
                  if (sd := getattr(r.device, "serial", None)) and getattr(r, "tuner", "")}
        ports = usbreset.ports() if ports is None else ports
        dup = sdr_lookup.duplicates(devs)
        with self._swap_lock:
            changed = False
            for _i, p, sd in devs:
                if not sd or sd in dup:
                    continue
                was = self._last_seen.get(sd)
                row = dict(was or {}, at=round(now, 1))
                if was is None:
                    row["first"] = round(now, 1)
                if p:
                    row["product"] = p
                if ports.get(sd):
                    row["port"] = ports[sd]
                if t := swap.tuner_name(tuners.get(sd, "")):
                    row["tuner"] = t
                changed = changed or {k: v for k, v in row.items() if k != "at"} != \
                    {k: v for k, v in (was or {}).items() if k != "at"}
                self._last_seen[sd] = row
            if self._seen_file is None or not (changed or now - self._seen_flushed >= SEEN_WRITE_S):
                return
            self._seen_flushed = now
            text = json.dumps(self._last_seen, indent=1, sort_keys=True)
        try:
            tmp = self._seen_file.with_name(f".{self._seen_file.name}.{os.getpid()}.{threading.get_ident()}")
            tmp.write_text(text)
            os.replace(tmp, self._seen_file)
        except OSError:
            pass

    def _swap_caps(self, sd: str, product: str = "") -> dict:
        """A dongle's {"caps", "port", "bus"} for the pairing, from what is known of it now or at its last sight."""
        was = self._last_seen.get(sd) or {}
        port = str(was.get("port") or "")
        return {"serial": sd, "caps": swap.caps(product or self._products.get(sd) or str(was.get("product") or ""),
                                                str(was.get("tuner") or "")),
                "port": port, "bus": port.split("-", 1)[0] if port else ""}

    def _job_needs(self, job: str) -> dict:
        """What a job needs of a dongle (swap.needs): its frequencies and the sample rate it takes."""
        if job in self._sys_jobs:
            rt, k = self._sys_jobs[job]
            src = next((x for x in rt.system.sources if x.index == k), None)
            return swap.needs([src.center / 1e6] if src else [], src.rate if src else 0.0)
        if job == P25_MODE:
            try:
                srcs = json.loads((Path(self.cfg.p25_recorder_dir) / "config.json").read_text()).get("sources") or []
                x = srcs[0] if srcs and isinstance(srcs[0], dict) else {}
                return swap.needs([float(x["center"]) / 1e6] if x.get("center") else [], float(x.get("rate") or 0.0))
            except (OSError, ValueError, TypeError, KeyError):
                return swap.needs()
        c = next((c for c in self.cfg.channels if c.label == job), None)
        if c is None:
            return swap.needs()
        fs = [c.mhz] + [a[0] for a in c.also]
        span = (max(fs) - min(fs)) * 1e6 if len(fs) > 1 and self.cfg.airband_multichannel else 0.0
        return swap.needs(fs, span * 1.25 if span else 0.0)

    def _critical_job(self, job: str) -> bool:
        """Auto-replace's jobs (Settings, off by default): the county's trunk-recorder and paging, nothing else."""
        return job == P25_MODE or self._kind.get(job) == "paging"

    def _gone_jobs(self) -> dict[str, tuple[str, str]]:
        """The dongles that have a job of their own or are in an antenna group: {serial: (own job, group name)}."""
        out = {sd: (self._own_of(sd), "") for sd in set(self.assign) | set(self._own)
               if self._own_of(sd) != OFF_MODE}
        for g in self.groups:
            for sd in g.sdrs:
                out[sd] = (self._own_of(sd), g.name)
        return {sd: v for sd, v in out.items() if not self._sdr_ignored(sd)}

    def missing_rows(self) -> list[dict]:
        """sdr()["missing"]: every dongle with a job or in a group that isn't plugged in, as replace_offers() last
        looked: {serial, name, jobs, group, absent_s (this run), last_seen (wall clock, None: never seen)}."""
        mono = time.monotonic()
        rows = []
        for sd, (job, g) in sorted(self._gone_jobs().items()):
            with self._swap_lock:
                since = self._absent.get(sd)
                at = (self._last_seen.get(sd) or {}).get("at")
            if since is None:
                continue
            rows.append({"serial": sd, "name": self.sdr_name(sd), "jobs": [job] if job != OFF_MODE else [], "group": g,
                         "absent_s": round(mono - since),
                         "last_seen": at if isinstance(at, (int, float)) and not isinstance(at, bool) else None})
        return rows

    def _new_free(self, sd: str, devs, lent) -> bool:
        """A dongle plugged in that a gone one's jobs may be offered to: no job, in no group, not switched Off by a
        person (handed to another app, or parked), not another app's, not out for no audio, not lent, one serial."""
        return (self.assign.get(sd, OFF_MODE) == OFF_MODE and sd not in self._own
                and antenna.of_sdr(self.groups, sd) is None and self.set_by.get(sd) != "person"
                and not claims.other(sd) and sd not in self._noaudio and not self.reception.holds(sd)
                and not (lent and lent[0] == sd) and not self._ambiguity(sd, devs))

    def replace_offers(self, devs=None) -> list[dict]:
        """sdr()["replace"]: each dongle with a job (or in an antenna group) gone swap.MISSING_S, with the new dongles
        that fit its jobs (swap.pair): {missing, name, jobs, group, absent_s, pick (the new one the pairing decided, or
        "": ask), choices: [{serial, name, product, tuner}], only (exactly one fits), critical (the county's or
        paging), auto (the hub's auto-replace may move it: _auto_ok), why: {new serial: why it doesn't fit}}. Never one
        put off with Not now, never one whose job already runs on another dongle as that dongle's own (auto-assign,
        or a person, gave it a replacement: nothing is left to ask)."""
        if not self.shared:
            return []
        devs = sdr_lookup.devices(self.cfg.rtl_fm) if devs is None else devs
        with self._swap_lock:
            ports = usbreset.ports()
            self._note_seen(devs, ports)
            mono = time.monotonic()
            here = {s for _i, _p, s in devs if s}
            gone = self._gone_jobs()
            for sd in [s for s in self._absent if s in here or s not in gone]:
                self._absent.pop(sd, None)
            for sd in gone:
                if sd not in here:
                    self._absent.setdefault(sd, mono)
            products = {s: p for _i, p, s in devs if s}
            lent = self.reception.lent()
            new = [self._swap_caps(s, products.get(s, "")) for s in self._plugged()
                   if self._new_free(s, devs, lent)]
            # every gone dongle with a job, however long gone, Not now included: auto-replace's "fits no other"
            gone_jobs = {sd: job for sd, (job, _g) in gone.items() if sd in self._absent and job != OFF_MODE}
            missing = []
            for sd, (job, g) in sorted(gone.items()):
                if mono - self._absent.get(sd, mono) < swap.MISSING_S or self._swap_later.get(sd, 0.0) > mono:
                    continue
                if job == OFF_MODE and not g:
                    continue
                if job != OFF_MODE and self._job_taken(job, sd, here):
                    continue                     # its job is another dongle's own now: no question left
                missing.append(dict(self._swap_caps(sd), job=job, group=g,
                                    needs=[self._job_needs(job)] if job != OFF_MODE else []))
            offers = swap.pair(missing, new) if missing and new else []
            by = {m["serial"]: m for m in missing}
            names = {n["serial"]: n for n in new}
            out = []
            for o in offers:
                m = by[o["missing"]]
                out.append({"missing": m["serial"], "name": self.sdr_name(m["serial"]),
                            "jobs": [m["job"]] if m["job"] != OFF_MODE else [], "group": m["group"],
                            "absent_s": round(mono - self._absent.get(m["serial"], mono)), "pick": o["pick"],
                            "only": o["only"], "critical": m["job"] != OFF_MODE and self._critical_job(m["job"]),
                            "auto": self._auto_ok(m, o["choices"], names, gone_jobs, ports, here),
                            "choices": [{"serial": n, "name": self.sdr_name(n), "product": names[n]["caps"]["product"],
                                         "tuner": names[n]["caps"]["tuner"]} for n in o["choices"]],
                            "why": o["why"]})
                for n in o["choices"]:
                    if (m["serial"], n) not in self._swap_said:
                        self._swap_said.add((m["serial"], n))
                        log(f"sdr: new SDR {self._sdr_tag(n)} fits {self._sdr_tag(m['serial'])}'s "
                            f"{m['job'] if m['job'] != OFF_MODE else 'place in ' + m['group']} (gone "
                            f"{mono - self._absent.get(m['serial'], mono):.0f} s): offered, never moved by itself")
            self.swap_offers = out
            return out

    def _swap_state(self, devs) -> dict:
        """sdr()'s "replace" and "missing". A fault in them is logged once and leaves both empty: sdr() is in every
        status post (Link.status), which must never stop over this."""
        try:
            out = {"replace": self.replace_offers(devs), "missing": self.missing_rows()}
            self._swap_fault = ""
            return out
        except Exception as e:  # noqa: BLE001 - the talkers and pages go up regardless
            why = f"{type(e).__name__}: {e}"
            if why != self._swap_fault:
                self._swap_fault = why
                log(f"sdr: dongle swap offers left out: {why}")
            return {"replace": [], "missing": []}

    def _job_taken(self, job: str, sd: str, here: set[str]) -> bool:
        """`job` is another plugged-in dongle's own (auto-assign gave it, or a person picked it): not a group's
        stand-in, which only covers for the gone one."""
        return any(o != sd and o in here and m == job and o not in self._own for o, m in list(self.assign.items()))

    def _auto_ok(self, m: dict, choices: list[str], new: dict[str, dict], gone_jobs: dict[str, str],
                 ports: dict[str, str], here: set[str]) -> bool:
        """The hub's auto-replace (Settings, off by default) may move the gone dongle `m`'s job by itself only when
        every one of these holds, else a person decides: the job is the county's or paging; exactly one new dongle
        fits it, and that one fits no other gone dongle with a job (however long gone, Not now included); it is on
        exactly the USB port the gone one last used (no ports known, as on macOS: never); it first appeared after the
        gone one was last seen (an old idle spare never); the job runs on no dongle now (no stand-in, no replacement
        auto-assign gave); and, when both tuners are known, the same tuner."""
        job, sd = m["job"], m["serial"]
        if job == OFF_MODE or not self._critical_job(job) or len(choices) != 1:
            return False
        n = choices[0]
        caps = (new.get(n) or {}).get("caps") or {}
        if any(o != sd and swap.fits(caps, self._job_needs(j)) == "" for o, j in gone_jobs.items()):
            return False
        old = self._last_seen.get(sd) or {}
        if not old.get("port") or ports.get(n) != old["port"]:
            return False
        first, last = (self._last_seen.get(n) or {}).get("first"), old.get("at")
        if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (first, last)) or first <= last:
            return False
        if self._program_on(job) not in (None, sd) or \
                any(o != sd and o in here and j == job for o, j in list(self.assign.items())):
            return False
        a = m.get("caps") or {}
        return not (a.get("known") and caps.get("known") and a.get("tuner") != caps.get("tuner"))

    def replace_sdr(self, missing: str, new: str = "", action: str = "use", by: str = "person") -> str | None:
        """POST /api/sdr-replace {missing, new?, action} (admins; the hub sends it here as a job, and its auto-replace
        with by "auto"): action "use": the gone dongle's job (and its place in its antenna group) goes to the new one,
        which must be one replace_offers() offers it now; "not_now": its offer isn't made again for swap.NOT_NOW_S;
        "drop": a gone dongle taken out of its antenna group. None, or why not."""
        if not self.shared:
            return "each channel has its own dongle: nothing to replace"
        missing, new, action = str(missing or "").strip(), str(new or "").strip(), str(action or "use")
        by = "auto" if by == "auto" else "person"
        if action == "not_now":
            self._swap_later[missing] = time.monotonic() + swap.NOT_NOW_S
            log(f"sdr: SDR {self._sdr_tag(missing)}'s new dongle: not now (asked again in "
                f"{swap.NOT_NOW_S / 3600:.0f} h)")
            return None
        if action == "drop":
            return self._drop_gone(missing)
        if action != "use":
            return "action: use, not_now or drop"
        with self._mode_lock:
            offer = next((o for o in self.replace_offers() if o["missing"] == missing), None)
            if offer is None:
                return f"SDR {self.sdr_name(missing)}: no new dongle offered for it now"
            if new not in [c["serial"] for c in offer["choices"]]:
                return f"SDR {self.sdr_name(new)} doesn't fit SDR {self.sdr_name(missing)}'s jobs (or isn't free)"
            if by == "auto" and not (offer.get("auto") and [c["serial"] for c in offer["choices"]] == [new]):
                return f"SDR {self.sdr_name(missing)}: not one to replace by itself (a person decides)"
            job = self._own_of(missing)
            g = antenna.of_sdr(self.groups, missing)
            if g is not None:
                err = self._replace_in_group(g, missing, new, job, by)
            else:
                had = (self.assign.get(missing, OFF_MODE), self.set_by.get(missing))
                err = self.set_mode(job, new, by=by, confirm=True)
                if err is None:
                    self._forget_gone(missing)
                    self._save_modes()
                elif self.assign.get(missing, OFF_MODE) != had[0]:
                    # (set_mode puts the gone one Off before the new one starts: never the job on no dongle)
                    self.assign[missing] = had[0]
                    if had[1] is not None:
                        self.set_by[missing] = had[1]
                    self._save_modes()
            if err is None:
                with self._swap_lock:
                    self._absent.pop(missing, None)
        log(f"sdr: SDR {self._sdr_tag(missing)} replaced by SDR {self._sdr_tag(new)} ({by}): "
            + (job if job != OFF_MODE else "no job") + (f", group {g.name}" if g is not None else "")
            + (f": {err}" if err else ""))
        return err

    def _replace_in_group(self, g, missing: str, new: str, job: str, by: str) -> str | None:
        """Use it for a grouped dongle (under _mode_lock): the new serial in the gone one's place, its job started
        there; the groups file is written only once that worked. Anything that fails puts everything back as it was
        (the group's plan runs its jobs on the dongles it has, a stand-in included)."""
        was = (self.groups, dict(self.assign), dict(self._own), dict(self.set_by),
               {id(d): (d, dict(d)) for d in (self._gseen, self._gusable, self._gflap, self._gfail)})
        with self._noaudio_lock:
            noaudio = self._noaudio.get(missing)
        ran = {m: self._program_on(m) for m in self.modes if m != OFF_MODE}   # each job's dongle before

        def back(why: str) -> str:
            # first every program that moved on the way stops (a stand-in's own job started where the county's ran:
            # two programs on one dongle once the plan puts the county's back), then the records, then the plan
            for m, was_on in ran.items():
                now_on = self._program_on(m)
                if now_on is not None and now_on != was_on:
                    self._stop_mode(m, f"Use it for SDR {self.sdr_name(missing)} undone", now_on)
            self.groups = was[0]
            for live, saved in ((self.assign, was[1]), (self._own, was[2]), (self.set_by, was[3])):
                live.clear()
                live.update(saved)
            for d, saved in was[4].values():
                d.clear()
                d.update(saved)
            if noaudio is not None:
                with self._noaudio_lock:
                    self._noaudio[missing] = noaudio
            self._save_modes()
            self._groups_reconcile()
            return why

        gs = [dataclasses.replace(x, sdrs=tuple(new if s == missing else s for s in x.sdrs)) if x is g else x
              for x in self.groups]
        self.groups = gs
        self._forget_gone(missing)
        if job != OFF_MODE:
            err = self._set_group_mode(antenna.of_sdr(gs, new), job, new, by)
            if err is None and self._program_on(job) != new:
                err = f"{job} didn't start on SDR {self.sdr_name(new)}"
            if err is not None:
                return back(err)
        else:
            self._save_modes()
            self._groups_reconcile()
        if self._groups_file is not None:
            try:
                antenna.save(self._groups_file, gs)
            except OSError as e:
                return back(f"couldn't keep the groups: {e}")
        if job != OFF_MODE:
            self.reception.switched(new, job)
        return None

    def _forget_gone(self, sd: str) -> None:
        """A gone dongle replaced or taken out of its group: no job, no stand-in, nothing of the group's left on it."""
        cur = self.assign.get(sd, OFF_MODE)
        if cur != OFF_MODE and self._program_on(cur) == sd:
            self._stop_mode(cur, f"SDR {self.sdr_name(sd)} replaced", sd)
        self._own.pop(sd, None)
        if sd in self._listed:
            self.assign[sd] = OFF_MODE          # (listed in [radio] sdrs: its row stays, Off)
        else:
            self.assign.pop(sd, None)
        self.set_by.pop(sd, None)
        for d in (self._gseen, self._gusable, self._gflap, self._gfail):
            d.pop(sd, None)
        with self._noaudio_lock:
            self._noaudio.pop(sd, None)          # (a gone serial's "no audio" ends with it)
        self._swap_said = {x for x in self._swap_said if x[0] != sd}

    def _drop_gone(self, sd: str) -> str | None:
        """Health's "missing 1 d: remove from group?": a gone dongle out of its antenna group (its job with it)."""
        with self._mode_lock:
            g = antenna.of_sdr(self.groups, sd)
            if g is None:
                return f"SDR {self.sdr_name(sd)} is in no antenna group"
            if sd in {s for _i, _p, s in sdr_lookup.devices(self.cfg.rtl_fm)}:
                return f"SDR {self.sdr_name(sd)} is plugged in: change its group in Receivers"
            if len(g.sdrs) == 1:
                return f"SDR {self.sdr_name(sd)} is {g.name}'s only dongle: delete the group in Receivers"
            gs = [dataclasses.replace(x, sdrs=tuple(s for s in x.sdrs if s != sd)) if x is g else x for x in self.groups]
            if self._groups_file is not None:
                try:
                    antenna.save(self._groups_file, gs)
                except OSError as e:
                    return f"couldn't keep the groups: {e}"
            job = self._own_of(sd)
            self.groups = gs
            self._forget_gone(sd)
            with self._swap_lock:
                self._absent.pop(sd, None)
            self._save_modes()
            self._groups_reconcile()
        log(f"sdr: SDR {self._sdr_tag(sd)} taken out of antenna group {g.name} (gone)"
            + (f": {job} has no dongle of its own there now" if job != OFF_MODE else ""))
        return None

    def _start_watch(self) -> None:
        """The sdr-watch thread, once: auto-assign's, and the antenna groups' (also with auto_assign off)."""
        if not self._watching:
            self._watching = True
            threading.Thread(target=self._watch_sdrs, name="sdr-watch", daemon=True).start()

    def _watch_sdrs(self) -> None:
        while not self._stopping.wait(SDR_WATCH_S):
            try:
                self._sdr_arrivals()
            except Exception as e:  # the watcher must never die
                log(f"sdr: auto-assign watch: {type(e).__name__}: {e}")

    def _dongle(self, serial: str):
        def find() -> str | None:
            i, why = sdr_lookup.lookup(serial, self.cfg.rtl_fm)
            find.why = self._ambiguity(serial) if why else ""  # type: ignore[attr-defined]
            return None if i is None else str(i)
        find.serial = serial  # type: ignore[attr-defined]
        find.why = ""  # type: ignore[attr-defined]
        find.label = self.sdr_name(serial)  # type: ignore[attr-defined]
        return find

    def _guarded(self, serial: str):
        """One dongle per channel ([[radio.channels]] device): passed to rtl_fm as configured, as before, unless two
        plugged-in dongles share that serial (#242): then nothing starts (None, and why)."""
        def find() -> str | None:
            find.why = self._ambiguity(serial, sdr_lookup.devices(self.cfg.rtl_fm, fresh=True))  # type: ignore[attr-defined]
            return None if find.why else serial  # type: ignore[attr-defined]
        find.serial, find.label, find.why = serial, self.sdr_name(serial), ""  # type: ignore[attr-defined]
        return find

    def _receiver(self, label: str) -> NfmReceiver | None:
        return next((r for r in self.receivers if r.channel.label == label), None)

    def _fresh_receiver(self, old: NfmReceiver, serial: str) -> NfmReceiver:
        c = next(c for c in self.cfg.channels if c.label == old.channel.label)
        r = make_receiver(self.cfg, c, self._dongle(serial), self._segment, self._heard_elsewhere)
        r.on_stall = lambda r=r: self._on_stall(r)        # (#703) a dongle that opens but streams no audio
        r.on_audio = lambda r=r: self._on_audio(r)
        self._wire_receiver(r)
        self.receivers[self.receivers.index(old)] = r
        self._apply_squelch()
        return r

    def _wire_receiver(self, r: NfmReceiver) -> None:
        """The live tap on a receiver, and its channel's workers (the same for the receiver it replaces)."""
        self.tap.attach(r)
        label = r.channel.label
        if label not in self._seg_workers:
            self._seg_workers[label] = SegmentWorkers(label, lambda ch, seg: self._segment_live(ch, seg), log)
        r.workers = self._seg_workers[label]

    def _running(self, r) -> bool:
        """A receiver with its program up on a dongle (its job assigned, when the dongles are switchable)."""
        return (not r._stop.is_set() and r.state == "ok"
                and (not self.shared or r.channel.label in self.assign.values()))

    def airband_ab(self, label: str, minutes: float = 60.0, phase_s: float = 300.0) -> str | None:
        """POST /api/airband-ab (#275, tools/airband_ab.py): an on-air A/B of that airband channel's dongle, rtl_fm
        against the channelizer (radio/am.py AbTest); its numbers are in the channel's Radios row ("ab") and logged at
        the end. None, or why not."""
        r = self._receiver(label)
        if not isinstance(r, AmReceiver):
            return f"no airband channel {label!r}"
        if not self._running(r):
            return f"{label} isn't running on a dongle: pick it for one first"
        if not 2 <= float(minutes) <= 24 * 60:
            return "minutes: 2 to 1440"
        return r.ab_start(float(minutes), float(phase_s))

    def _heard_elsewhere(self, mhz: float, me) -> bool:
        """#275: a frequency another running dongle has (Ground's on 124.65 overnight, and NY App 124.65's own) is kept
        by one: the dongle of the channel it belongs to, else the first one in the config. True: `me` leaves it (an
        `also` frequency isn't taken at all, radio/am.py plan_at; a transmission both had is dropped)."""
        key = round(float(mhz), 6)
        owner = airband_owner(self.cfg.channels, mhz)
        others = [r for r in list(self.receivers) if r is not me and self._running(r)
                  and key in {round(f, 6) for f in getattr(r, "active", (r.channel.mhz,))}]
        if not others or me.channel.label == owner:
            return False
        if any(r.channel.label == owner for r in others):
            return True
        order = list(self.receivers)
        mine = order.index(me) if me in order else len(order)
        return any(order.index(r) < mine for r in others)

    def _start_mode(self, mode: str, serial: str) -> bool:
        if mode == OFF_MODE:
            log(f"SDR {self.sdr_name(serial)} released: nothing of ours on it (switch it back on in the web app)")
            return True
        if getattr(self.cfg, "vessels_sdr", "") and serial == self.cfg.vessels_sdr:   # reserved for AIS (sizeup-ais)
            log(f"SDR {self.sdr_name(serial)} is reserved for the AIS receiver: {mode} not started on it")
            return False
        if self.adsb_sdr and serial == self.adsb_sdr:     # reserved for the ADS-B decoder (#235, #262): never a job
            log(f"SDR {self.sdr_name(serial)} is reserved for the ADS-B receiver: {mode} not started on it")
            return False
        if not claims.claim(serial, mode):   # another app (shortfinal) holds it: leave it alone
            c = claims.other(serial) or {}
            log(f"SDR {self.sdr_name(serial)}: in use by {c.get('app', 'another app')} ({c.get('mode', '?')}), not starting {mode}")
            return False
        if mode == P25_MODE:
            self.recorder.device_fn, self.recorder.device_name = self._dongle(serial), self.sdr_name(serial)
            self.recorder.start()
        elif mode in self._sys_jobs:                # one source of another system (#409): its trunk-recorder (re)starts
            rt, k = self._sys_jobs[mode]
            rt.recorder.give(k, self._dongle(serial), mode, apply=not self._booting)
        else:
            r = self._receiver(mode)
            if r is not None:
                if not r._stop.is_set():
                    # Still running (on another dongle): stop it before it is replaced, or its rtl_fm runs on there
                    # with nothing left that can reach it (#262: FG1's old rtl_fm kept the dongle reserved for ADS-B).
                    # (One never started, from before any dongle had the job: stopping it does nothing.)
                    if (was := getattr(r.device, "serial", None)) and was != serial:
                        log(f"sdr: {mode}'s program on SDR {self.sdr_name(was)} stopped: {mode} moves to SDR "
                            f"{self.sdr_name(serial)}")
                    r.stop()
                self._fresh_receiver(r, serial).start()
        return True

    def _guard_adsb(self) -> None:
        """A reserved dongle never runs a job (#262): any of our programs found on the ADS-B dongle is stopped."""
        sd = self.adsb_sdr
        if not sd:
            return
        for m in [m for m in self.modes if m != OFF_MODE]:
            try:
                on = self._program_on(m)
            except Exception:  # noqa: BLE001 - a guard, never in the way
                continue
            if on == sd:
                log(f"sdr: {m} was running on SDR {self.sdr_name(sd)}, the ADS-B receiver's dongle: stopped")
                self._stop_mode(m, f"SDR {self.sdr_name(sd)} is reserved for ADS-B", sd)

    def _stop_mode(self, mode: str, why: str, serial: str, release: bool = True) -> None:
        """Stop `mode`'s program if it runs on this dongle (not when it runs on another one: two dongles
        can hold one job, a person's kept beside a replacement's) and release the dongle (release False: sizeup's
        claim on it stays, for the program that takes it next: a reception test's hand-off, #410)."""
        on = self._program_on(mode) if mode != OFF_MODE else None
        if on is None or on == serial:
            if mode == P25_MODE:
                self.recorder.stop(why)
            elif mode in self._sys_jobs:
                rt, k = self._sys_jobs[mode]
                rt.recorder.take(k, why)                 # the system runs on with its other source(s), or stops
            elif mode != OFF_MODE:
                r = self._receiver(mode)
                if r is not None:
                    r.stop()
        if release:
            claims.release(serial)

    CONFIRM = "confirm: "       # what a refusal that only needs the person's confirm starts with (the UI asks, then resends)

    def fire_job(self, mode: str) -> bool:
        """A job of ours a dongle shouldn't lose by one click: the county's trunk-recorder, paging, a fireground."""
        return mode == P25_MODE or any(c.label == mode and c.kind in ("paging", "traffic") for c in self.cfg.channels)

    def quarantine_dismiss(self, kind: str) -> int:
        """The hub's Dismiss on Health (a quarantine_dismiss call, sizeup/cloud/hub.py dismiss_rejected): this station's
        stuck and late events of this type the hub refused (sizeup/cloud/outbox.py dismiss). How many went."""
        link = getattr(self, "link", None)
        return int(link.outbox.dismiss(str(kind))) if link is not None else 0

    def set_mode(self, mode: str, sdr: str | None = None, by: str = "person", confirm: bool = False) -> str | None:
        """Give dongle `sdr` (default: the first) a channel, Fire/EMS 15 (trunk-recorder) or Off.
        A mode already running on another dongle moves here (that dongle goes Off, which auto-assign
        may fill on its next start: a person didn't choose that Off). `by` is recorded per dongle;
        a person's choice, Off included, is never changed by auto-assign."""
        err = self._set_mode(mode, sdr, by, confirm)
        if err is None:                 # (#410) only a switch that worked ends what a reception test still owed it
            rows = self.sdrs
            self.reception.switched(sdr or (rows[0] if rows else ""), mode)
        return err

    def _set_mode(self, mode: str, sdr: str | None, by: str, confirm: bool) -> str | None:
        if not self.shared:
            return "each channel has its own dongle: nothing to switch"
        rows = self.sdrs
        sdr = sdr or (rows[0] if rows else "")
        if sdr not in rows:
            return f"no SDR {sdr!r} plugged in" + (f"; one of {', '.join(rows)}" if rows else "")
        if mode not in self.modes:
            return f"unknown mode {mode!r}; one of {', '.join(self.modes)}"
        if why := self._locked(mode, sdr) or self._parked(mode):   # antenna groups: never off its own antenna,
            return why                             # never a job parked there (#637)
        # (#410) a dongle lent to a reception test: any switch of it ends the test and its paused job comes back
        # (said in the answer); one still owed its job: that job picked is "restore now"
        lent = self.reception.person_switch(mode, sdr)
        if lent is not None:
            return lent or None
        was = self.assign.get(sdr, OFF_MODE)
        if mode in self._sys_jobs and self.fire_job(was) and not confirm:
            # (#409) another system's job never takes a dongle off the fire side without the person saying so
            return f"{self.CONFIRM}SDR {self.sdr_name(sdr)} runs {was}. Giving it to {mode} stops {was} on it."
        held = claims.other(sdr) if mode != OFF_MODE else None
        if held:
            return f"SDR {self.sdr_name(sdr)} is in use by {held.get('app', 'another app')} ({held.get('mode', '?')})"
        why = self._ambiguity(sdr) if mode != OFF_MODE else ""
        if why:
            return f"SDR {self.sdr_name(sdr)}: {why}"
        if by == "person" and self._noaudio_clear(sdr, f"picked by a person ({mode})"):
            # (#703) a person's pick ends its "no audio": trusted at once (its next stalls count again)
            if sdr in self._gusable:
                self._gusable[sdr], self._gseen[sdr] = True, (True, time.monotonic())
        g = antenna.of_sdr(self.groups, sdr)
        if g is not None:
            return self._set_group_mode(g, mode, sdr, by)
        if sdr in self._own:                     # a stand-in whose group is gone: its own job first, then as always
            self._groups_reconcile()
        with self._mode_lock:
            dup = mode != OFF_MODE and any(o != sdr and m == mode for o, m in self.assign.items())
            if self.assign.get(sdr, OFF_MODE) == mode and not dup:
                if self.set_by.get(sdr) != by:           # a person confirmed what auto picked: theirs now
                    self.set_by[sdr] = by
                    self._save_modes()
                return None
            self.switching = True
            try:
                for other in [o for o, m in self.assign.items() if o != sdr and m == mode != OFF_MODE]:
                    log(f"SDR {self.sdr_name(other)}: {mode} -> {OFF_MODE} (moving to {self.sdr_name(sdr)})")
                    self._stop_mode(mode, f"moved to SDR {self.sdr_name(sdr)}", other)
                    self.assign[other] = OFF_MODE
                    self.set_by.pop(other, None)
                log(f"SDR {self.sdr_name(sdr)}: {self.assign.get(sdr, OFF_MODE)} -> {mode}")
                self._stop_mode(self.assign.get(sdr, OFF_MODE), f"SDR {self.sdr_name(sdr)} on {mode}", sdr)
                time.sleep(SWITCH_PAUSE_S)  # let the dongle go before the next program opens it
                ok = self._start_mode(mode, sdr)
                self.assign[sdr] = mode if ok else OFF_MODE
                if ok:
                    self.set_by[sdr] = by
                else:
                    self.set_by.pop(sdr, None)
                self._save_modes()
                if not ok:
                    return f"SDR {self.sdr_name(sdr)} was just taken by another app"
            finally:
                self.switching = False
        return None

    def _set_group_mode(self, g, mode: str, sdr: str, by: str) -> str | None:
        """set_mode on a grouped dongle: the pick is its own job (the admin's mapping), and the group's plan runs it
        (_groups_reconcile): at once, or once the dongle a higher job is missing from is back. The job picked here
        leaves the group's other dongle that had it (that one goes Off, as anywhere)."""
        with self._mode_lock:
            if self._own_of(sdr) == mode and self.assign.get(sdr, OFF_MODE) == mode:
                if self.set_by.get(sdr) != by:           # a person confirmed what auto picked: theirs now
                    self.set_by[sdr] = by
                    self._save_modes()
                if mode != OFF_MODE and self._program_on(mode) != sdr:
                    self._groups_reconcile()             # (#703) its job on a stand-in: back here, if it can be
                return None
            for o in [o for o in (g.sdrs if g else ()) if o != sdr and mode != OFF_MODE and self._own_of(o) == mode]:
                log(f"SDR {self.sdr_name(o)}: {mode} -> {OFF_MODE} (moving to {self.sdr_name(sdr)})")
                if o in self._own:
                    self._own[o] = OFF_MODE
                else:
                    self.assign[o] = OFF_MODE
                    if self._program_on(mode) == o:
                        self._stop_mode(mode, f"moved to SDR {self.sdr_name(sdr)}", o)
                self.set_by.pop(o, None)
            log(f"SDR {self.sdr_name(sdr)}: {self._own_of(sdr)} -> {mode}" + (f" (group {g.name})" if g else ""))
            self._own[sdr] = mode
            if self.assign.get(sdr, OFF_MODE) == mode:
                del self._own[sdr]                       # it stood in with that job: its own now
            self.set_by[sdr] = by
            self._gfail.pop(sdr, None)
            if g is None or not self._group_view(sdr, self._group_usable_now(
                    sdr, {s for _i, _p, s in sdr_lookup.devices(self.cfg.rtl_fm) if s}, None)):
                self._settle_own(sdr)                    # not usable now: its new job waits for it there
            self._save_modes()
            self._groups_reconcile()
            if g is not None and mode != OFF_MODE and self.assign.get(sdr) == OFF_MODE and sdr in self._own:
                return f"SDR {self.sdr_name(sdr)} was just taken by another app"
        return None

    def set_talkgroup(self, tg: int, record: bool | None = None, main: bool | None = None,
                      tier: str | None = None, system: str = "", transcribe: bool | None = None,
                      alerts: bool | None = None) -> str | None:
        """POST /api/talkgroup: record = keep its calls; main = main list. Another system's
        talkgroup (#409: `system`, "" = the county's): tier = alert | text | record | off | activity, or the switches
        transcribe / alerts (with record), written as the tier they make (tiers.from_switches). The county's
        Transcribe is its channel choice (/api/cad/settings/channels) and it has no Alerts: refused here."""
        if not self.p25:
            return "no P25 configured"
        qualified = system == self.tg.county             # sent as the county's source ("p25:westchester:<n>"): no doubt
        system = "" if system == self.tg.county else str(system or "")
        if system and not self.tg.known(int(tg), system):
            return f"no talkgroup {tg} on {system}"
        if tier is not None and (transcribe is not None or alerts is not None):
            return tiers.BOTH
        if tier is not None:
            return self.set_talkgroup_tier(tg, tier, system)
        if transcribe is not None or alerts is not None:
            if not system:
                return (tiers.COUNTY_ALERTS if alerts is not None
                        else "the county's Transcribe is its channel choice: /api/cad/settings/channels")
            t, why = tiers.from_switches(self.tg.tier(int(tg), system), bool(self.tg.info[(system, int(tg))].get(
                "encrypted")), record, transcribe, alerts)
            return why or self.set_talkgroup_tier(tg, t, system)
        if not system and not qualified and (owners := self.tg.elsewhere(int(tg))):
            # a bare number is the county's: this one is another system's talkgroup (its Main / Record would have
            # landed on a county talkgroup that doesn't exist, an "Unknown" card): never written
            return f"talkgroup {tg} is {owners[0]}'s, not the county's: send its source (p25:{owners[0]}:{int(tg)})"
        if system and main is not None and self.tg.sealed(int(tg), system):
            return f"{self.tg.name(int(tg), system)} is encrypted or Activity only: never Our calls"
        self.tg.set(int(tg), record, main, system)
        if system:
            log(f"talkgroup {system}:{tg} ({self.tg.name(int(tg), system)}): tier={self.tg.tier(int(tg), system)} "
                f"ours={self.tg.ours(int(tg), system)}")
            return None
        log(f"talkgroup {tg} ({self.tg.name(int(tg))}): record={self.tg.record(int(tg))} main={self.tg.main(int(tg))}")
        return None

    def _off_detail(self) -> str:
        many = len(self.sdrs) > 1
        on = [f"SDR {self.sdr_name(sd)} on {m}" if many else f"SDR on {m}" for sd, m in self.assign.items() if m != OFF_MODE]
        return "; ".join(on) if on else ("SDRs released (Off)" if many else "SDR released (Off)")

    def set_talkgroup_group(self, group: str, record: bool | None = None, main: bool | None = None) -> str | None:
        """POST /api/talkgroup-group: a whole section of the county's on/off in one go (never another system's section
        of the same name: those have a tier each)."""
        if not self.p25:
            return "no P25 configured"
        n = self.tg.set_group(str(group), record, main)
        if not n:
            return f"no talkgroups in group {group!r}"
        log(f"talkgroup group {group} ({n}): record={record} main={main}")
        return None

    def _still_here(self, sd: str) -> bool:
        """(#1633) A dongle missing from librtlsdr's list, which asks each one for its serial over USB and leaves out one
        that can't answer just then (the PC busy for some seconds): not gone while the kernel has it (/sys: what it read
        when the dongle was plugged in; a dongle pulled out leaves it at once) and its job, if any, runs. False without
        /sys (not Linux). For the status and its alert: no job is moved by it.
        The county's trunk-recorder being up isn't enough (it can stay up on a stuck dongle): it must decode, a dip of
        STILL_HERE_DIP_S aside. Another P25 system's dongles never count: two can share one trunk-recorder, whose state
        doesn't say which of them is stuck."""
        if sd not in usbreset.ports():
            return False
        job = self.assign.get(sd, OFF_MODE)
        if job == OFF_MODE:
            return True
        r = self.recorder if job == P25_MODE else None if job in self._sys_jobs else self._receiver(job)
        if r is None or self._program_on(job) != sd or r.status().get("state") != "ok":
            return False
        if job != P25_MODE:
            return True                 # (its receiver is down after a few seconds without audio)
        cc = r.cc.status()              # (it logs a rate every 3 s; "rate" None: none for 15 s, or none yet)
        low = cc["low_since"]
        return cc["rate"] is not None and (low is None or r.cc.clock() - low <= STILL_HERE_DIP_S)

    def sdr(self) -> dict | None:
        if not self.shared:
            return None
        devs = sdr_lookup.devices(self.cfg.rtl_fm)
        plugged = {s: p for _i, p, s in devs}
        rows = self.sdrs
        usb = self.usb(devs)
        # #275: what each airband job is on now ("126.4", "118.575 CTAF + 120.8"), for its button
        now = {r.channel.label: r.status().get("now", "") for r in self.receivers if isinstance(r, AmReceiver)}
        return {"shared": True, "mode": self.assign.get(rows[0], OFF_MODE) if rows else OFF_MODE, "modes": self.modes,
                "now": {k: v for k, v in now.items() if v},
                "switching": self.switching, "adsb": self.adsb_row(plugged),
                "duplicates": usb["duplicates"],          # two dongles, one serial (#242): Settings > Radios shows the fix
                "sdrs": [{"serial": sd, "name": self.sdr_name(sd), "product": plugged.get(sd, ""),
                          "mode": self.assign.get(sd, OFF_MODE), "present": sd in plugged or self._still_here(sd),
                          "ambiguous": self._ambiguity(sd, devs),   # "" or why nothing of ours opens it now
                          "set_by": self.set_by.get(sd),       # "person", "auto" or None (a default / unknown)
                          "lent": self.reception.lent_row(sd),  # (#410) lent to a reception test: {paused, owed}
                          "held_by": ({"app": c.get("app"), "mode": c.get("mode")} if (c := claims.other(sd)) else None),
                          "noaudio": self.noaudio_row(sd),     # (#703) out: opens but streams no audio {since, job}
                          **self._group_row(sd)}
                         for sd in rows],
                "groups": self.groups_state(),       # antenna groups: [] when there are none
                # a dongle swapped for a new one: the new dongles that fit a gone one's jobs, and every gone dongle
                **self._swap_state(devs),
                "no_park": [m for m in self.modes if m != OFF_MODE and not self._parkable(m)],   # (#637) the editor
                "groups_problem": self._groups_problem}   # the groups file dropped (unreadable): "" when fine

    def radio_status(self) -> list[dict]:
        out = []
        for r in self.receivers:
            st = r.status()
            if "min_open_s" in st:                   # the noise squelch: its defaults, for Settings on the hub
                st["squelch_default"] = self.squelch_defaults(r.channel.label)
                st["channel_kind"] = self._kind.get(r.channel.label, "")    # traffic: every field; paging: Open / Close
                if self._kind.get(r.channel.label) == "traffic":
                    st["keyups"] = self.keyups(r.channel.label)
            if self.shared and r.channel.label not in self.assign.values():
                st.update(state="off", detail=self._off_detail(), open=False, quieting_db=None, open_s=None, stuck=False)
            elif self.shared and (sd := getattr(r.device, "serial", None)) in self._noaudio and not r._stop.is_set():
                # (#703) its dongle opens but streams no audio: one steady state, not ok/down at every retry
                st.update(state="down", word="no audio", detail=f"SDR {self.sdr_name(sd)} streams no audio "
                                                                f"({st.get('restarts', 0)} restarts)")
            out.append(st)
        if self.p25:
            st = self.p25.status()
            if self.recorder is not None:
                rs = self.recorder.status()
                if self.shared and P25_MODE not in self.assign.values():
                    st.update(state="off", detail=self._off_detail())
                elif rs["state"] != "ok":
                    st.update(state=rs["state"], detail=rs["detail"])
                else:
                    st["detail"] = rs["detail"] + (" · " + st["detail"] if st.get("detail") else "")
            out.append(st)
        for rt in self.systems.values():                # (#409) one row per other system
            out.append(rt.status(self.assign.values()))
        out.append({"label": "STT", "mhz": None, "state": self.whisper.state, "detail": self.whisper.detail,
                    "open": False, "quieting_db": None, "restarts": 0, "last_heard": None})
        engine = self.cfg.dispatch_tts_engine
        out.append(self.tts.status() if self.tts else TtsService.polly_status(self.cfg.dispatch_voice)
                   if engine == "polly" else TtsService.none_status() if engine == "none"
                   else TtsService.say_status(self.cfg.dispatch_voice))
        hub = self.station.hub_row() if self.station is not None else (self.link.status_row() if self.link else None)
        if hub is not None:
            out.append(hub)                          # [cloud] station: the hub connection
        return out

    def _hide_context(self, st: dict) -> dict:
        """The state as served where nobody is signed in (the station's own page, all-in-one, a hub without Access;
        sizeup/sourcekeys.py may_see_context, #419): none of another system's traffic, nothing its control channel
        showed, and no activity on its talkgroups (count, last heard, dropped: their names and tiers stay). In place;
        the hub calls it again after it puts the station's lists in."""
        if sources.may_see_context(self.access_enforced):
            return st
        st["loose_traffic"] = [t for t in st.get("loose_traffic") or [] if not sources.is_context(t)]
        for inc in st.get("incidents") or []:
            inc["traffic"] = [t for t in inc.get("traffic") or [] if not sources.is_context(t)]
        st["p25_systems"] = [dict(x, unknown=[], encrypted=[], last_heard=None, cc=None)
                             for x in st.get("p25_systems") or [] if isinstance(x, dict)]
        st["talkgroups"] = [dict(r, count=0, last=None, dropped=0) if isinstance(r, dict) and sources.is_context(r) else r
                            for r in st.get("talkgroups") or []]
        st["radios"] = [dict(r, last_heard=None, detail="") if isinstance(r, dict) and r.get("system") else r
                        for r in st.get("radios") or []]
        return st

    def clip_is_context(self, cid: str) -> bool:
        """This clip is another P25 system's (#419: served only to a signed-in person). By its row here, by the
        radio log's, else by the talkgroup its id starts with ("9211-..."). A row that says so is context even when its
        talkgroup has since left the file. (An id has dots of its own, "9211-1790954731.970_770181250.1-call_5": only
        the source copy's ".src" is taken off.)"""
        base = cid[:-4] if cid.endswith(".src") else cid
        for t in list(self.store.loose) + [t for i in self.store.incidents for t in i.traffic]:
            if t.id == base:
                return sources.is_context(t.__dict__)
        try:
            row = self.cad.store.one("SELECT system FROM radio_traffic WHERE id = ?", (base,))
        except Exception:  # noqa: BLE001 - no log to ask: by its id
            row = None
        if row is not None:
            return sources.is_context(row)
        m = re.match(r"(\d{1,9})-", base)
        return bool(m) and int(m.group(1)) in sources.context_talkgroups()

    def clip_local(self, cid: str) -> bytes | None:
        """A clip read without asking a store (the hub's differs): here every clip is in memory or on disk."""
        return self.clip(cid)

    def has_clip(self, cid: str) -> bool:
        with self._lock:
            if cid in self.clips:
                return True
        return bool(self.clips_dir and (self.clips_dir / f"{cid}.wav").is_file())

    def state(self) -> dict:
        with self._lock:
            pages = [dict(p.as_dict(), dispatch=getattr(p, "dispatch", None), history=getattr(p, "history", None) or [],
                          rerun_at=getattr(p, "rerun_at", None))
                     for p in list(self.pages)[:50]]
        st = {"time": time.time(), "radios": self.radio_status(), **self.store.state(), "pages": pages, "sdr": self.sdr(),
              "storage": getattr(self, "storage", None),
              "rerun": dict(self.rerun, pending=len(self._rerun_ids)),
              "talkgroups": self.talkgroups_state() if self.p25 else [],
              "p25_systems": self.p25_systems_state(),
              "talking": self.live.state(),
              "paging": self.paging_state(),
              "prealert": self.cad.prealert_state(),
              "channels": self.channels_state()}
        self._hide_context(st)
        # Tell the display which entries have a recording (so ▶ isn't a dead button).
        with self._lock:
            busy = set(self._rerun_ids)
        for p in st["pages"]:
            p["has_audio"] = self.has_clip(p["id"])
            p["rerun_pending"] = p["id"] in busy
            for t in p.get("tones") or []:
                t["ours"] = self.paging.is_ours(t.get("names") or [])
        for t in st["loose_traffic"]:
            t["has_audio"] = self.has_clip(t["id"])
            t["rerun_pending"] = t["id"] in busy
        for inc in st["incidents"]:
            for t in inc["traffic"]:
                t["has_audio"] = self.has_clip(t["id"])
                t["rerun_pending"] = t["id"] in busy
            for e in inc["page_entries"]:
                e["has_audio"] = self.has_clip(e["id"])
        return st

    def scene(self) -> dict:
        from sizeup.roads import AREA_BBOX
        fh = json.loads((ROOT / "data" / "firehouses.json").read_text())["firehouses"]
        cad = getattr(self, "cad", None)
        ways = {f["name"]: f["out"] for f in (cad.firehouses_out() if cad else ()) if "out" in f}
        fh = [dict(f, out=ways[f["name"]]) if f["name"] in ways else f for f in fh]
        lon, lat, zoom = self.cfg.home
        # home.bounds [w, s, e, n]: our area, Port Chester and Rye Brook; the Overview frames it and the open calls in
        # it (cadmap.js areaBounds, #218)
        return {"station": {"id": self.cfg.station_id, "name": self.cfg.station_name},
                "timezone": tz.TZ_NAME,
                "home": {"center": [lon, lat], "zoom": zoom, "bounds": list(AREA_BBOX)}, "incident_zoom": 17.2,
                "tiles": "https://tiles.openfreemap.org/planet",
                "glyphs": "https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf",
                "firehouses": fh, "categories": CATEGORIES}

    def start(self) -> App:
        self.migrate_engines()                    # (#896: once, on the CAD of record; a station: nothing)
        self.whisper.start()
        if self.tts:
            self.tts.start()
        self.stt.start()
        try:
            self._stt_resume()                    # what the last stop saved, queued again (#549, #639 phase 2)
        except Exception as e:  # noqa: BLE001 - never in the way of starting
            log(f"speech-to-text: the saved queue not resumed: {type(e).__name__}: {e}")
        self.catchup.start()                      # its first look minutes from now: nothing written at start
        threading.Thread(target=self._janitor, name="janitor", daemon=True).start()
        if isinstance(self.stt_terms, stt_terms.TermStore):
            self.stt_terms.start()                # the private term lists, read now and every few minutes
        self._terms_cleanup()
        if not self.forwarding():
            self.cad.intel.start()                # radio pre-alerts (sizeup/intel): the "intel" thread
        self._alarm_recheck()
        self.attachments.start()                  # linked transmissions copied to the attachments bucket (#323)
        self.cad.preplan_docs.start()             # site documents: objects no document names, swept (#459)
        threading.Thread(target=self.cad.place_index, name="places", daemon=True).start()   # built before the first "@"
        self._fm_watcher = threading.Thread(target=self._watch_fm, name="talking", daemon=True)
        self._fm_watcher.start()
        self._started_mono = time.monotonic()     # (#703) stalls count only NOAUDIO_GRACE_S after this
        if self.shared:
            self.reception.recover()          # (#410) a test that never ended: its dongle starts on its own job
            self._booting = True
            try:
                for sd, m in list(self.assign.items()):  # each dongle runs what was picked for it
                    if m != OFF_MODE and sd not in self._own and any(
                            self.assign.get(o) == m for o in self._own if o != sd):
                        continue                            # an antenna group's stand-in runs it (_load_standins)
                    if not self._start_mode(m, sd):         # held by shortfinal now: don't fight for it
                        self.assign[sd] = OFF_MODE
                        self.set_by.pop(sd, None)
            finally:
                self._booting = False
            self._save_modes()
            for rt in self.systems.values():            # (#409) each system once, on all the dongles it has
                if rt.recorder.sources:
                    rt.recorder.start()
                elif getattr(rt.recorder, "unit", False):
                    rt.recorder.stop(f"no dongle on {rt.system.label}")
            if getattr(self.recorder, "unit", False) and P25_MODE not in self.assign.values():
                # trunk-recorder's own service may still run what the sizeup before this one asked: no dongle has it now
                self.recorder.stop(f"no dongle on {P25_MODE}")
            if self.cfg.sdr_auto_assign or self.groups:  # unassigned ones now, new ones as they're plugged in
                self._settle_until = time.monotonic() + SDR_SETTLE_S
                self._sdr_arrivals()
                self._start_watch()
        else:
            for r in self.receivers:
                r.start()
            if self.recorder:
                self.recorder.start()
        if self.p25:
            self.p25.start()
        for rt in self.systems.values():
            rt.ingest.start()
        if self.systems or self.reception.probes:
            self.reception.start_thread()
        if self.vocab is not None and self.vocab.state()["state"] == "PENDING":
            self.vocab.poll()
        if getattr(self, "atc_vocab", None) is not None and self.atc_vocab.state()["state"] == "PENDING":
            self.atc_vocab.poll()
        if getattr(self, "pd_vocab", None) is not None and self.pd_vocab.state()["state"] == "PENDING":
            self.pd_vocab.poll()
        if self.station is not None:
            self.station.start()
        elif self.link is not None:
            self.link.start()
        self._started = True
        self.prealert_sync()
        self.start_sources()
        if self.cfg.cloud_role != "station":   # the station page has no maps: don't spend 511NY calls there
            self.start_layers()
        return self

    def start_layers(self) -> None:
        """The maps' data: one list for the all-in-one app and the hub (sizeup/cloud/hub.py HubApp), so
        neither can miss one (#225: the hub never started the road projects reader).
        The first time, in the background (#251): the caches restored from S3, the county GIS layers read from
        disk, then the providers started (_load_layers); the CAD serves meanwhile, each layer saying "loading"."""
        with self._layers_lock:
            self._layers_on = True
            if not self.layers_ready.is_set():
                if self._layers_thread is None:
                    self._layers_thread = threading.Thread(target=self._load_layers, name="layers-load", daemon=True)
                    self._layers_thread.start()
                return
        self._start_providers()

    def _load_layers(self) -> None:
        """start_layers()'s first time, off the request path. Never raises; whatever fails, the providers start."""
        t0 = time.monotonic()
        restored = 0
        try:
            if self.cache_mirror is not None:
                restored = self.cache_mirror.restore()
            if restored:
                self._reread_caches()
            if self.roadgraph.graph is None:
                self.roadgraph.cache_loaded = False        # (cachesync may have just put it back)
            self.roadgraph.load_cache()
            self.gis.load_cache()
        except Exception as e:  # never in the way of the layers starting: they fetch from their sources
            log(f"layers: map caches not all read ({type(e).__name__}: {e}); fetched from their sources")
        finally:
            with self._layers_lock:
                self.layers_ready.set()
                on = self._layers_on
            if getattr(self, "cad", None) is not None:   # a call's building: its footprints indexed ahead, on their own
                threading.Thread(target=self.cad.footprints.warm, name="footprints-warm", daemon=True).start()
                if on:                  # Settings, a while after a start: its first reader finds it warm
                    threading.Thread(target=self.cad.settings.warm, args=(self._stopping,), name="settings-warm",
                                     daemon=True).start()
            log(f"layers: map caches read in {time.monotonic() - t0:.1f} s"
                + (f" ({restored} restored from S3)" if restored else "") + ("" if on else "; layers stopped meanwhile"))
            with self._layers_lock:                 # asked again: a stop since `on` was read finds nothing started after it
                if on and self._layers_on:
                    self._start_providers()

    def _route_closures(self) -> list[dict]:
        """The road closures and roadwork the routes avoid (#360): asked for only while a rig is going to a call, so
        the sources are read then too (RoadProjects reads them while someone looks)."""
        self.roadwork.ask()
        return self.roadwork.items()

    def _reread_caches(self) -> None:
        """The small providers read their caches when they were made, before cachesync put a new task's back: again."""
        for name, fn in (("roads", lambda: self.roads._load()), ("roadwork", lambda: self.roadwork._load()),
                         ("trains", lambda: (self.trains._load(), self.trains._load_points(None), self.trains.tt._load_routes(),
                                             self.trains.assets.reload())),
                         ("weather", lambda: self.weather._load()),
                         ("aircraft", lambda: self.aircraft.registry.con is None and self.aircraft.registry._open())):
            try:
                fn()
            except Exception as e:  # one provider's cache: never the others'
                log(f"layers: {name} cache not read again ({type(e).__name__}: {e})")

    def health_extra(self, fence=None) -> dict:
        """/healthz beyond the static part (#251): "hub_role" under the hub's supervisor (the app runs only as the
        leader: "active", "fenced" once the lease isn't ours and fresh; a standby task has no app: its supervisor's
        control port says "standby"), that the CAD serves, and what is still loading in the background."""
        out: dict = {"serving": True, "loading": self.loading()}
        from sizeup import outbound
        ob = outbound.status()
        if not ob["on"]:                          # only when off: production's /healthz is as before
            out["outbound"] = f"off: {ob['why']}"
        if fence is not None:
            out["hub_role"] = "active" if fence.ok() else "fenced"
        return out

    def loading(self) -> list[str]:
        """What is still loading in the background (/healthz, the log): never the CAD itself."""
        return [] if self.layers_ready.is_set() or not self._layers_on else ["map layers"]

    def _start_providers(self) -> None:
        self.roads.start()                        # 511NY's and the Thruway's layers (sizeup/roads.py)
        self.roadwork.start()                     # road projects & closures (sizeup/roadprojects.py)
        self.gis.start()                          # the county GIS layers (sizeup/gis.py)
        self.trains.start()                       # Metro-North's trains (sizeup/trains.py)
        self.aircraft.start()                     # aircraft near HPN, while someone looks (sizeup/aircraft.py)
        self.vessels.start()                      # AIS vessels, while someone looks (sizeup/vessels.py)
        self.weather.start()                      # NWS alerts, conditions, radar; NOAA tides (sizeup/weather.py)
        self.datasources.start()                  # the slow pulls' schedule, Settings > Data sources
        if self.cache_mirror is not None:
            self.cache_mirror.start()             # their caches kept in S3 as they change (sizeup/cachesync.py)

    def stop_layers(self) -> None:
        with self._layers_lock:
            self._layers_on = False
        self.roads.stop()
        self.roadwork.stop()
        self.gis.stop()
        self.trains.stop()
        self.aircraft.stop()
        self.vessels.stop()
        self.weather.stop()
        self.datasources.stop()
        if self.cache_mirror is not None:
            self.cache_mirror.stop()

    def start_sources(self) -> None:
        """The incident sources (#297): the CAD's ticker (held reports, promotion) and this machine's adapters."""
        self.cad.sources.start()
        self.cad.radiolog.start()                 # open calls' units matched again (#370: what a restart left)
        self.cad.addrs.start()                    # address keys and the search index, backfilled and kept up (#403)
        if self.cfg.cloud_role == "hub":         # station only: the hub gets their events through the outbox
            self.sources_loaded.set()
            return
        from sizeup.sources.runner import SourceRunner, context_for, load_adapters, require_station
        role = self.cfg.cloud_role or ""
        require_station(role)                      # HubRefused: a hard check, before anything is looked at
        root = Path(self.cfg.cad_db).parent if self.cfg.cad_db else Path(".")
        env = dict(os.environ)                     # as it is now: the thread may start late
        from sizeup.cloud.logship import adapters_expected
        from sizeup.sources.starts import FILE as STARTS_FILE, StartLog
        self.source_starts = StartLog(Path(self.cfg.cloud_outbox).with_name(STARTS_FILE) if self.cfg.cloud_outbox
                                      else root / STARTS_FILE, log=log)

        def load() -> None:                        # off the start path: a slow or hanging factory never holds it up
            try:
                if self._sources_restart_hold():   # (#1112) the app stopped during the hold
                    return
                # kept before any factory is called (one may log on at once), when there is an adapter to start
                started = self.source_starts.record() if adapters_expected(env=env) else None
                self.sources_loads += 1            # (#548) the log shipper holds again and names them anew
                ctx_for, called = context_for(root, log), []

                def ctx(where):                    # asked right before each factory is called
                    called.append(where)
                    return ctx_for(where)
                adapters = load_adapters(ctx, log=log, env=env, role=role)
                if adapters:
                    self.source_starts.learn(adapters)
                elif started is not None and not called:
                    # no factory was called: nothing spent. One that ran (and raised) may have logged on: it counts
                    self.source_starts.forget(started)
                if adapters and not self._stopping.is_set():
                    self.sources_runner = SourceRunner(adapters, self._source_out, log=log, role=role,
                                                       target=self.forwarding, env=env).start()
                    self.paging.on_ours = lambda: self.sources_poll_now("paging tones")
                    self.cad.sources.trigger = self.sources_poll_now      # a pre-alert on this CAD (all-in-one)
            except KeyboardInterrupt:
                raise
            except BaseException as e:  # noqa: BLE001 - never in the way of the station
                log(f"incident sources: not loaded: {type(e).__name__}")
            finally:
                self.sources_loaded.set()          # after sources_runner: the log shipper's markers are complete
        threading.Thread(target=load, name="sources-load", daemon=True).start()

    def _sources_restart_hold(self) -> bool:
        """(#1112) The adapters' first start after restarts waits while the recent starts crowd their log-on budget
        (sizeup/sources/starts.py; never the first starts of a window: a boot, a restart). Said once, with when it lifts;
        the station's log shipper goes on meanwhile (nothing of an adapter is loaded yet). True: the app stopped."""
        starts = self.source_starts
        until = starts.hold_until() if starts is not None else 0.0
        if not until:
            return False
        _, w = starts.budget()
        self.sources_hold_until = until
        log(f"incident sources: start held until about {tz.hhmm(until)}: {len(starts.recent())} starts in the last "
            f"{w / 60:g} min (each restart spends a log-on)")
        self.sources_loaded.set()                  # (none loaded yet: no adapter name to keep out of the logs)
        end = time.monotonic() + max(0.0, until - time.time())     # (a wall clock stepped meanwhile never moves it)
        try:
            while not self._stopping.is_set() and (left := end - time.monotonic()) > 0:
                self._stopping.wait(min(left, 60.0))
        finally:
            self.sources_hold_until = None
        if self._stopping.is_set():
            return True
        self.sources_loaded.clear()                # the load holds the log shipper again until it is over (#548)
        log("incident sources: start hold over")
        return False

    def sources_poll_now(self, reason: str = "") -> int:
        """Paging tones of ours, a radio pre-alert, an airport alert (here, or the hub's job): the adapters poll now
        (never the phone ring: SourceRunner.trigger refuses it)."""
        r = self.sources_runner
        return r.trigger(str(reason or "")[:40]) if r is not None else 0

    def _source_out(self, kind: str, data: dict) -> None:
        """An adapter's event or health: to the hub (a station forwarding), else the CAD here."""
        if self.forwarding():
            self._emit(kind, data)
        else:
            self.apply_source(kind, data)

    def apply_source(self, kind: str, data: dict) -> None:
        """A "source_event" / "source_health" / "source_seen" on the CAD of record (the hub applies the station's the
        same way)."""
        if kind == "source_event":
            self.cad.source_event(data)              # the incident sources (#297), then the dispatch mode (#311)
        else:
            self.cad.sources.apply(kind, data)

    def forwarding(self) -> bool:
        """This app sends what it hears to a hub, which is then the CAD of record."""
        if self.station is not None:
            return bool(self.station.forward)
        return self.cfg.cloud_role == "station"

    def prealert_sync(self) -> None:
        """The phone pre-alert on while this is the CAD of record, off while forwarding to a hub
        (at start, and on every Settings > Station > Hub link change)."""
        pa = self.prealert
        if pa is None:
            return
        if self.forwarding():
            if pa.running or self.cad.prealert is not None:
                log("prealert: off here: this station forwards to a hub, which subscribes to Tapout's feed")
            pa.stop()
            self.cad.prealert = None
            return
        self.cad.prealert = pa
        if self._started and not pa.running:
            pa.start()

    def stop(self) -> None:
        self._stopping.set()
        self.catchup.stop()
        if isinstance(getattr(self, "stt_terms", None), stt_terms.TermStore):
            self.stt_terms.stop()
        held: list = []                        # (filled as it goes: an error in the wait loses none of them)
        try:                                   # (#1623) whisper's seconds first, the radios still on: no silence for them
            self._stt_settle(held)
        except Exception as e:  # noqa: BLE001 - never in the way of stopping
            log(f"speech-to-text: waiting at stop: {type(e).__name__}: {e}")
        self.cad.stop_voice()                # dispatch voices still rendering get a moment (#426); the rest: the next start's
        self.reception.shutdown()              # (#410) a running reception test ends here: its dongle back on its job
        self.attachments.stop()
        self.cad.preplan_docs.stop()
        for r in self.receivers:
            r.stop()
        # what each squelch held at the stop and every transmission still waiting for its worker (radio/fm.py
        # SegmentWorkers), handled before the pages still held are finalised: 10 s for them all at most
        drain_until = time.monotonic() + 10.0
        for r in self.receivers:
            if not r.drain(max(0.0, drain_until - time.monotonic())):
                log(f"{r.channel.label}: stopped with transmissions still being handled")
        for label, w in self._seg_workers.items():   # (a receiver replaced at a dongle move: its queue is in these)
            if not w.drain(max(0.0, drain_until - time.monotonic())):
                log(f"{label}: stopped with transmissions still being handled")
            w.close()
        for page in self.pagehold.flush():   # pages still in their continuation window: as they are
            try:
                self._page_done(page)
            except Exception as e:
                log(f"page hold: {page.label} page not finalised: {type(e).__name__}: {e}")
        try:
            self.live_audio.gains.flush()   # (#1050) each channel's live gain, learnt since the last write
        except Exception as e:  # noqa: BLE001
            log(f"live gains not saved: {type(e).__name__}: {e}")
        if self.recorder:
            self.recorder.shutdown()           # its own service (the station) keeps running: the next sizeup adopts it
        if self.p25:
            self.p25.stop()
        for rt in self.systems.values():
            rt.recorder.shutdown()
            rt.ingest.stop()
            rt.activity.flush(everything=True)
            rt.activity.save()
        self.tg.save_unknown()
        for sd in list(self.assign):
            claims.release(sd)
        try:
            self._stt_handoff(held=held)       # (before the outbox closes: nothing waiting for whisper is lost on a restart)
        except Exception as e:  # noqa: BLE001 - never in the way of stopping
            log(f"speech-to-text: handing over at stop: {type(e).__name__}: {e}")
        self.store.flush()                     # (a coalesced save still waiting: on disk before the exit)
        self.whisper.stop()
        if self.aws is not None:
            self.aws.stop()
        if self.tts:
            self.tts.stop()
        if self.station is not None:
            self.station.stop()
        elif self.link is not None:
            self.link.stop()
        if self.prealert is not None:
            self.prealert.stop()
        if self.sources_runner is not None:
            self.sources_runner.stop()
        self.cad.sources.stop()
        self.cad.radiolog.stop()
        self.cad.addrs.stop()
        self.cad.intel.stop()                  # (its thread, left waiting for rows, kept the whole app alive: #984)
        self.stop_layers()
        self.store.flush()                     # (#927: a fill whisper finished while it stopped, on disk too)

    def _stt_settle(self, held: list, wait_s: float = STOP_URGENT_S) -> None:
        """Stopping, step 1 (#1623), while the radios still receive: pages and Fire/EMS clips (URGENT) waiting get wait_s
        with whisper (when it is up), with the one in flight and a page still in its continuation window (_watch_fm, which
        finishes those, ends with the stop: the one it is at gets STOP_WATCH_S, the rest are done here). Every other clip, also one that comes meanwhile, is taken out so that
        it doesn't use those seconds, and added to held for _stt_handoff (what is URGENT and not done stays in the queue:
        it takes that itself)."""
        stt = self.stt
        if not hasattr(stt, "withdraw") or not hasattr(stt, "stop"):
            return
        end = time.monotonic() + wait_s
        if self._fm_watcher is not None and self._fm_watcher.is_alive():
            self._fm_watcher.join(STOP_WATCH_S)     # (a page it took out of the hold is in neither the hold nor the queue)
        while True:
            for p in CLASS_NAMES:
                if p != URGENT:
                    held += stt.withdraw(p)
            if getattr(self.whisper, "state", "") != "ok" or time.monotonic() >= end:
                return
            for step in (self._watch_fm_once, self._release_pages):
                try:
                    step()
                except Exception as e:  # noqa: BLE001 - the clips waiting still get their seconds
                    log(f"stopping: {step.__name__}: {type(e).__name__}: {e}")
            if not stt.busy() and not self.pagehold.held:
                return
            time.sleep(0.1)

    def _stt_handoff(self, wait_s: float = STOP_URGENT_S, mark_s: float = STOP_MARK_S, held: list | None = None) -> dict:
        """Stopping (an update's restart, a reboot): the whisper queue (sizeup/stt.py) lives in memory only, so a clip
        still in it would be lost without a trace (no row here, nothing on the hub: a transmission's event goes up only
        once it is transcribed). The radios are stopped by now, so nothing new comes. Through the queue's public API
        (Transcriber.withdraw / stop):
            1. every clip waiting is taken out; pages and Fire/EMS clips (URGENT) got their seconds with whisper before
               the radios stopped (held: what _stt_settle took out; None: it is done here, for wait_s). Whisper takes
               nothing more (stop) and the one still on it, if any, is handed on too (its text, if whisper still gives
               it before the exit, goes up first: the hub keeps the first text of a transmission, so there is never a
               second). What the radios' own stop queued (a page cut off, the last transmission) is not waited for
            2. each transmission or page then goes to the hub's pool (#639 phase 2) when the hub, heard lately, has a
               worker for it now (a pre-alert class: an idle quick GPU worker; any other: room elsewhere), through the
               outbox, which outlives the restart; otherwise it is saved (stt-queue.json beside clips/, fsync'd) and
               queued again at its own class at the next start (_stt_resume): Fire/EMS first, alerts as ever, never the
               quiet catch-up. Only when it can't be saved is it marked "skipped: busy" (stt.SHED: "the station
               stopped"), like a shed clip: its row goes up and the CAD of record's catch-up takes it (stopped-station
               rows first)
            3. a person's re-run is failed, a catch-up clip forgotten (asked for again)
        Marking stops after mark_s (the rest counted as lost). -> the counts."""
        stt = self.stt
        if not hasattr(stt, "withdraw") or not hasattr(stt, "stop"):
            return {}
        if held is None:
            held = []
            self._stt_settle(held, wait_s)
        cur = stt.stop(0.0)
        items = stt.withdraw(URGENT) + sorted(                 # (best class first, the longest waiting first within it)
            held + [x for p in CLASS_NAMES if p != URGENT for x in stt.withdraw(p)], key=lambda x: (x[0], x[4] or 0.0))
        if cur is not None:
            items.insert(0, (*cur, None))
        n = {"waiting": len(items), "skipped": 0, "pages": 0, "reruns": 0, "catchup": 0, "unmarked": 0,
             "in_flight": int(cur is not None), "pool": 0, "saved": 0}
        if not items:
            return n
        link = self.link
        fwd = self.forwarding() and link is not None and hasattr(link, "pool_has_room")
        f = self._stt_queue_file()
        keep, mark = [], []
        fast_left = [int(link.pool_gpu_idle_n()) if fwd and hasattr(link, "pool_gpu_idle_n") else 0]
        end = time.monotonic() + mark_s
        for i, (prio, item, _audio, ch, queued) in enumerate(items):
            if time.monotonic() > end:
                n["unmarked"] = len(items) - i
                break
            try:
                if isinstance(item, Rerun) and item.catchup:
                    self._catchup_forget(item.id)
                    n["catchup"] += 1
                elif isinstance(item, Rerun):
                    self._stt_dropped(item, "the station stopped before it ran")
                    n["reruns"] += 1
                elif fwd and isinstance(item, Traffic) and self._handover_ok(prio, item, fast_left) and \
                        self._stt_offload(item, ch or traffic_key(item), prio, "the station is stopping"):
                    n["pool"] += 1
                elif fwd and isinstance(item, Page) and self._handover_ok(URGENT, item, fast_left):
                    item.stt, item.status, item.raw = "pool", "pending", ""      # type: ignore[attr-defined]
                    self._emit("page_text", self._page_doc(item))
                    n["pool"] += 1
                elif f is not None:
                    keep.append(({"kind": "page" if isinstance(item, Page) else "traffic", "id": item.id,
                                  "class": prio, "channel": ch or "", "queued_at": queued,
                                  "fm": bool(getattr(item, "fm", True)),
                                  # (#927) on the hub already, "Transcribing": its text is a fill after the restart too
                                  **({"landed": True} if isinstance(item, Traffic) and item.id in self._landed else {}),
                                  "doc": item.as_dict() if isinstance(item, Traffic) else None}, item))
                else:
                    mark.append(item)
            except Exception as e:  # noqa: BLE001 - one clip's trouble never keeps the others from going on
                log(f"speech-to-text: {getattr(item, 'id', '?')} not handed over: {type(e).__name__}: {e}")
        if keep:
            try:
                tmp = f.with_suffix(".tmp")
                with open(tmp, "w") as out:
                    out.write(json.dumps([e for e, _it in keep], default=str))
                    out.flush()
                    os.fsync(out.fileno())             # (on disk before it takes the name: a power cut keeps one or the other)
                tmp.replace(f)
                n["saved"] = len(keep)
            except OSError as e:
                log(f"speech-to-text: the queue not saved ({type(e).__name__}): marked for the catch-up instead")
                mark += [it for _e, it in keep]
        why = (f"{SHED}: the station stopped (an update or a restart) with {len(items)} clip(s) waiting "
               "(Re-transcribe it if it matters)")
        for item in mark:
            try:
                self._stt_dropped(item, why)
                n["pages" if isinstance(item, Page) else "skipped"] += 1
            except Exception as e:  # noqa: BLE001
                log(f"speech-to-text: {getattr(item, 'id', '?')} not marked: {type(e).__name__}: {e}")
        log(f"speech-to-text: stopping with {n['waiting']} clip(s) waiting: {n['pool']} to the hub's pool, {n['saved']} "
            f"saved for the next start, {n['skipped'] + n['pages']} marked skipped (caught up later), {n['reruns']} "
            f"re-run(s) failed, {n['catchup']} catch-up clip(s) given back"
            + (f", {n['unmarked']} not handled in time (lost)" if n["unmarked"] else "")
            + (" (one was still on whisper: handed on with them)" if n["in_flight"] else ""))
        return n

    def _weather_voice(self, text: str) -> tuple[str | None, str]:
        """A weather warning said by the dispatch voice, no tones (sizeup/weather.py Weather.speech): (its
        audio URL, which voice) or (None, why not). Played in the browser; never keyed."""
        path, note = self.cad._render(text, tones=[])
        return (self.cad._audio_url(path), note) if path else (None, note)


def promoted_class(key: str) -> int:
    """The whisper class of a promoted channel: URGENT for a county talkgroup an incident of ours is worked on (#801:
    like Fire/EMS 15); HIGH for another system's a crash pre-alert promotes (sizeup/intel/engine.py promoted_since: not
    our incident, so never beside our fire traffic; above every live and context class, never shed as context)."""
    return HIGH if str(key).startswith("p25:") else URGENT


def _promoted(app) -> frozenset:
    """app.promoted_keys(), or none (a stand-in App without it: the class it always had)."""
    fn = getattr(app, "promoted_keys", None)
    try:
        return fn() if fn is not None else frozenset()
    except Exception:  # noqa: BLE001
        return frozenset()


def channels_reserve(app) -> tuple:
    """The channels that keep AWS past the monthly limit (sizeup/transcribe.py RESERVE_CHANNELS)."""
    aws = getattr(app, "aws", None)
    if aws is not None:
        return tuple(aws.s.reserve_channels)
    from sizeup.transcribe import RESERVE_CHANNELS
    return RESERVE_CHANNELS


# The model a row shows while whisper does a clip AWS couldn't (the station's on the hub): "Transcribing (whisper)" in
# the log, never "(AWS)"; whisper's own model name replaces it with the text (cad.js sttSaid).
WHISPER_FALLBACK = "whisper"
WHISPER_FALLBACK_STATION = "whisper on the station"
# (#927) The hub takes a transmission at its close, "Transcribing", and its text later as a retext that fills it: a
# station lands its whisper clips that way only for a hub whose state answer says this (else one event after the text)
PENDING_CAP = "traffic_pending"
STATION_WHISPER = "station-whisper"     # a station retext's engine: its whisper (the hub's stt_runs engine name) ...
STATION_AWS = "station-aws"             # ... or Amazon Transcribe run where the station is the CAD of record
STORE_SAVE_S = 1.5      # (#927) a station's incidents.json written at most this often (IncidentStore.save_delay)
LANDED_MAX = 20000      # landed transmissions remembered for their fill (whisper's queue holds at most 2000)
HELD_MAX = 500          # clip ids in one stt_held


def channels_model() -> str:
    from sizeup.transcribe import MODEL
    return MODEL


def make_app(cfg: Config, fence=None) -> App:
    """The app for this config's role: the hub (no radios: fed by the station, sizeup/cloud/hub.py),
    or all-in-one, forwarding to the hub as the station when that is on (config.toml's [cloud] role
    = "station" until Settings > Station > Hub link changes it: sizeup/cloud/stationmode.py)."""
    if cfg.cloud_role == "hub":
        from sizeup.cloud.adapters import hub_guard
        from sizeup.cloud.hub import HubApp
        hub_guard(cfg.cloud_role, log)     # incident-source adapters: the station's only (#301), never loaded here
        return HubApp(cfg, log=log, fence=fence)
    # the incident-source adapter's credentials (#301): files under $CREDENTIALS_DIRECTORY only, out of os.environ before
    # anything is started (sizeup/procenv.py)
    from sizeup.procenv import take_credentials
    take_credentials(cfg.adapter_env)
    app = App(cfg, fence=fence)
    from sizeup.cloud.stationmode import StationMode
    StationMode(app, cfg, log=log)     # on: sets app.events / app.link now, so nothing is missed
    app.prealert_sync()                # state/cloud.json may say otherwise than config.toml
    return app


def start_app(cfg: Config, fence=None) -> App:
    """make_app() and start it; the hub's log is read for its own error spikes first (#285, sizeup/errwatch.py)."""
    if cfg.cloud_role == "hub":
        # #284: Python's sqlite3 lets the GIL go at every row it steps, and waits up to the switch interval to get it
        # back while another thread computes (a GIS layer's refresh, the state push): 5 ms a row by default, so a
        # 500-row Radio view took 1-2 s whenever anything else was busy. 1 ms: about 5x less, for a little switching.
        sys.setswitchinterval(HUB_SWITCH_S)
    else:
        # A station's (and all-in-one's) receivers: each reads its rtl_fm pipe every 50 ms, and at Python's default 5 ms
        # a frame waited behind any busy thread (a transmission's worker, whisper's queue, the hub link): 8 ms late at
        # the median, 47 ms at p99 with one busy thread on a fast PC; under 1 ms at 1 ms
        sys.setswitchinterval(STATION_SWITCH_S)
    app = make_app(cfg, fence)
    if getattr(app, "error_watch", None) is not None:      # the hub: its own error spikes to the status topic
        from sizeup import errwatch
        errwatch.install(app.error_watch)
    return app.start()


def adapter_password(cfg: Config):
    """The hub's write-only station adapter password (sizeup/cloud/adapterpass.py), an optional feature: its SSM name
    and key are looked up in SSM at first use (nothing is asked here); None off the hub."""
    if cfg.cloud_role != "hub":
        return None
    from sizeup.cloud.adapterpass import AdapterPassword
    return AdapterPassword(log=log)


def make_server(app: App, fence=None, listener=None) -> WebServer:
    cfg = app.cfg
    access = access_verifier(cfg)
    mobile = Switches(lambda: cfg.mobile_enabled, lambda: {f: True for f in cfg.mobile_features},
                      max_requests=cfg.mobile_max_requests, max_streams=cfg.mobile_max_streams)
    if cfg.mobile_note:
        log(f"mobile: {cfg.mobile_note}")
    from sizeup.api.v1.wire import keep_roads_read, make_auth, make_responders   # each None unless [mobile] turns it on
    mobile_auth = make_auth(cfg, app, access, mobile, log)       # the app's sign-in (#558)
    make_responders(cfg, app, mobile, mobile_auth, log)          # responder status, duty, in the area (#567)
    keep_roads_read(cfg, app, mobile, fence, log)               # the road feeds, for the app's map (#1709)
    if cfg.cloud_role == "hub" and mobile.allows("site_info") and getattr(app, "cad", None) is not None:
        app.cad.site_info = True            # Settings > Users offers "Add site information" (#1327)
    if cfg.cloud_role == "hub" and (short := backlog_note()):
        log(short)                              # (said once, so a deploy shows what the task allows)
    app.cad.profiles = cfg.mobile_enabled and "profiles" in cfg.mobile_features      # the website's part (#1273)
    app.cad.driver_lists = cfg.mobile_enabled and "driver_lists" in cfg.mobile_features
    server = WebServer(cfg.host, cfg.port, app.scene(), app.state, app.clip, app.set_mode,
                       app.set_talkgroup, app.set_talkgroup_group, app.retranscribe, cad=CadApi(app.cad),
                       station=getattr(app, "hub", None), health=health_info(cfg), access=access,
                       access_log=log if cfg.cloud_role == "hub" else None, station_mode=app.station,
                       role=cfg.cloud_role, roads=app.roads, gis=app.gis,
                       trains=app.trains, weather=app.weather, station_health=getattr(app, "health", None),
                       aircraft=app.aircraft, roadwork=app.roadwork, set_adsb=app.set_adsb_receiver,
                       set_groups=app.set_antenna_groups, replace_sdr=app.replace_sdr,
                       vessels=app.vessels,
                       airband_ab=app.airband_ab if cfg.cloud_role != "hub" else None,
                       reception=(app.reception_post, app.reception_sample, app.reception_state),
                       fence=fence, health_fn=lambda: app.health_extra(fence), listener=listener,
                       perf=getattr(app, "perf", None), clip_context=app.clip_is_context,
                       adapter_password=adapter_password(cfg),
                       mobile=mobile, mobile_auth=mobile_auth,
                       live=getattr(getattr(app, "hub", None), "relay", None))
    if cfg.cloud_role != "station":      # alerts to the app (#563): idle without the app's sign-in
        from sizeup.push.wire import wire as wire_push
        wire_push(app, mobile, signin=mobile_auth, draining=server.gate.draining.is_set, log=log)
    # another system's traffic in the shared state only where every reader is verified (#419)
    app.access_enforced = app.cad.comms.context_broadcast = server.access_enforced

    def changed() -> None:             # a new talker is pushed at once, not on the next second
        server.poke()
        link = app.link                # (the hub link comes and goes: Settings > Station > Hub link)
        if link is not None:
            link.live_changed()
    app.live.on_change = changed
    app.paging.on_change = changed     # each tone pair of a page going out, as it decodes
    if app.prealert is not None:
        app.prealert.on_change = server.poke             # so is the phone ringing
    app.cad.alarms.on_change = server.poke               # and an emergency alarm (#128)
    app.cad.on_dispatch = server.poke                    # and a dispatch, then its voice once rendered (#426)
    app.cad.resume_voice()                               # ... and the voices a restart cut short, now that all is wired
    app.cad.retag_resume()                               # ... and a source's rows a restart left to re-tag (its service)
    app.cad.airport_alerts.on_change = server.poke       # and an airport pre-alert (#233)
    app.trains.on_change = server.poke                   # and Metro-North's trains, each TrainTime read (#362)
    relay = getattr(getattr(app, "hub", None), "relay", None)
    if relay is not None:
        relay.on_change = server.poke                    # and a live stream's start and end (#986)
    return server


def access_verifier(cfg: Config):
    """The hub behind Cloudflare Access with its team and AUD tag set: who signed in
    (sizeup/cloud/access.py), required on every page and the CAD API. Anything else: None (as before)."""
    if cfg.cloud_role != "hub":
        return None
    if not (cfg.cloud_access_team and cfg.cloud_access_aud):
        if cfg.cloud_access_team or cfg.cloud_access_aud:
            log("cloudflare access: identity OFF: set both [cloud] access_team and access_aud "
                "(SIZEUP_ACCESS_TEAM / SIZEUP_ACCESS_AUD); the Operator field is free text")
        return None
    from sizeup.cloud.access import AccessVerifier
    log(f"cloudflare access: identity on (team {cfg.cloud_access_team}): the operator is who signed in")
    return AccessVerifier(cfg.cloud_access_team, cfg.cloud_access_aud, log=log)


def health_info(cfg: Config) -> dict:
    """/healthz: cheap, always 200 while the process serves (the container health check). The app serves the CAD
    before the map layers and the hub's audio are loaded (#251): "loading" lists what is still on its way
    (["map layers", "audio"], [] once all is in), and is never a reason for an unhealthy answer."""
    try:
        from importlib.metadata import version
        ver = version("sizeup")
    except Exception:
        from sizeup import __version__ as ver
    return {"ok": True, "version": ver, "build": os.environ.get("SIZEUP_BUILD", ""),
            "role": cfg.cloud_role or "all-in-one", "station": cfg.station_id,
            **({"public_url": cfg.cloud_public_url} if cfg.cloud_public_url else {})}


def init_state(cfg: Config) -> list[str]:
    """--init-state: create / migrate the databases, nothing else (#251: it used to build the whole app, the GIS
    layers and the S3 cache restore included, ~15 s on Fargate; the hub's supervisor runs it at every takeover,
    sizeup/handoff.py). The names of the databases."""
    made: list[str] = []
    if not cfg.cad_db:
        return made
    Cad.from_config(cfg, log=log).shutdown()           # the schema, its migrations, the seeded lists
    made.append(cfg.cad_db)
    if cfg.cloud_role == "hub":
        from sizeup.cloud.hubstore import AudioDb, MonitorDb
        state = Path(cfg.cad_db).parent
        MonitorDb(state / "hub.sqlite").db.close()
        AudioDb(state / "audio.sqlite").db.close()
        made += [str(state / "hub.sqlite"), str(state / "audio.sqlite")]
    return made


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sizeup", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--init-state", action="store_true",
                    help="create / migrate the databases and exit (never on a replicated file Litestream isn't "
                         "replicating: docs/cloud.md \"Replicate before migrate\")")
    args = ap.parse_args(argv)
    try:
        cfg = load(args.config)
    except (ConfigError, FileNotFoundError) as e:
        print(f"config: {e}", file=sys.stderr)
        return 2
    from sizeup import outbound
    log(outbound.arm(cfg.cloud_role))            # a hub on a restored copy reaches nothing outside (sizeup/outbound.py)
    if args.init_state:
        init_state(cfg)
        log(f"sizeup: databases ready ({cfg.cad_db or 'in memory'})")
        return 0
    # The hub under its supervisor (sizeup/handoff.py), started while its task stands by: warm up, then wait for the
    # takeover (#264).
    gate = os.environ.get("SIZEUP_APP_GATE", "").strip()
    if gate:
        return run_gated(cfg, Path(gate))
    # The hub under its supervisor: the lease must stay ours and fresh, or this process stops writing at once
    # (sizeup/fence.py); SIGTERM drains: new requests get 503 + Retry-After, those in flight finish, then it exits
    # (the supervisor then puts the last changes in S3 and hands over).
    from sizeup.fence import Fence
    fence = Fence.from_env(log=log)
    if fence is not None:
        if not fence.ok():
            log("fence: started without a fresh lease: not starting")
            return 75
        fence.watch()
    return serve(cfg, fence)


GATE_POLL_S = 0.05


def _gate_says(gate: Path) -> str:
    try:
        return gate.read_text().strip()
    except OSError:
        return ""


def _wait_gate(gate: Path, want: tuple[str, ...]) -> str:
    while True:
        said = _gate_says(gate)
        if said in want:
            return said
        time.sleep(GATE_POLL_S)


def _answer_gate(gate: Path, text: str) -> None:
    out = Path(f"{gate}.answer")
    tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
    tmp.write_text(text + "\n")
    os.replace(tmp, out)


def run_gated(cfg: Config, gate: Path) -> int:
    """The hub's app started by its supervisor while the task stands by (sizeup/handoff.py, #264). Nothing here may
    write until the supervisor says so through the gate file (and the lease file says the lock is ours):

        (standby)  prewarm(): imports, the gazetteer, the map providers and their caches, the ATC rules; "warm"; then
                   warm_matching() (and warm_layers(), off) until the gate says something; then wait
        "init"     the takeover: the databases promoted and Litestream already replicating each (the supervisor
                   confirmed it: docs/cloud.md "Replicate before migrate"). --init-state's work, here (no new Python
                   to start): the migrations; the answer ("ok" / "error: ...") in <gate>.answer; then wait while the
                   supervisor confirms they are in S3
        "run"      the port listens at once ("updating": the supervisor starts the connector beside it), the app is
                   built and takes the socket over: the CAD serves

    "run" without "init" (a retake): straight to serving. Each step's time is logged (startup timing)."""
    from sizeup.fence import Fence
    from sizeup.timing import Phases
    warm = Phases("warm-up")
    prewarm(cfg, warm)
    _answer_gate(gate, "warm")
    log(warm.line("waiting for the takeover"))
    log(f"warm-up: street twins and address points: {warm_matching(cfg, lambda: bool(_gate_says(gate)))}")
    # Off: on the hub (2026-12-28) the two starts that read the layers ahead took 24 and 30 s to take over, the 23 before
    # them 10 to 14 s: the check of the databases waited for the disk. The app reads the layers once it serves.
    if os.environ.get("SIZEUP_WARM_LAYERS") == "1":
        log(f"warm-up: map layers: {warm_layers(cfg, lambda: bool(_gate_says(gate)))}")
        # What was read ahead (hundreds of MB) stays: out of the collector's sight, or its next full pass goes over all of
        # it and stops every thread for about half a second, just between the gate and the CAD serving. Not gc.collect():
        # that is the same stop, and a takeover can come during it.
        gc.freeze()
    said = _wait_gate(gate, ("init", "run"))
    t = Phases("startup")
    fence = Fence.from_env(log=log)
    if fence is None or not fence.ok():
        _answer_gate(gate, "error: no fresh lease")
        log("fence: told to start without a fresh lease: not starting")
        return 75
    fence.watch()
    if said == "init":
        try:
            init_state(cfg)
        except Exception as e:
            _answer_gate(gate, f"error: {type(e).__name__}: {e}"[:300])
            log(f"sizeup: the databases didn't open ({type(e).__name__}: {e})")
            return 1
        _answer_gate(gate, "ok")
        log(f"sizeup: databases ready ({cfg.cad_db or 'in memory'})")
        t.mark("init-state")
        _wait_gate(gate, ("run",))
        t.mark("replicated")                      # (the supervisor confirms the migrations are in S3 meanwhile)
    early = None
    try:
        from sizeup.web.updating import serve_updating
        early = serve_updating(cfg.host, cfg.port)
    except OSError as e:  # the real server binds it below, as it always did (and says why if it can't)
        log(f"sizeup: port {cfg.port} not taken early ({e})")
    t.mark("listen")
    return serve(cfg, fence, t, early)


def serve(cfg: Config, fence=None, phases=None, early=None) -> int:
    """Build the app, start it, serve until SIGTERM drains it. early: the "updating" server already on the port (its
    socket is taken over, nothing refused in between)."""
    global _STARTUP
    from sizeup.timing import Phases
    t = phases if phases is not None else Phases("startup")
    _STARTUP = t
    try:
        app = start_app(cfg, fence)               # make_app, the hub's errwatch on its log (#285), start
    finally:
        _STARTUP = None
    t.mark("start")
    listener = None
    if early is not None:
        early.shutdown()                          # stops answering; the socket stays open, connections queue on it
        listener = early.socket
    server = make_server(app, fence, listener)
    t.mark("server")
    if threading.current_thread() is threading.main_thread():
        def term(*_a) -> None:
            # (#410) a running reception test ends NOW, in its own thread: its dongle is back on its job while the
            # requests in flight drain (up to 10 s), not after; App.stop() then finds nothing left to end
            threading.Thread(target=app.reception.shutdown, name="reception-stop", daemon=True).start()
            server.drain()
        signal.signal(signal.SIGTERM, term)
    sm = app.station
    role = (" · hub (fed by the station, no radios)" if cfg.cloud_role == "hub"
            else f" · station, forwarding to {sm.hub_url}" if sm is not None and sm.forward else "")
    log(f"sizeup: {cfg.station_name} · {len(cfg.channels)} channel(s)"
        + (f" · P25 {cfg.p25_dir}" if cfg.p25_dir and cfg.cloud_role != "hub" else "") + role
        + (f" · station page {server.url} (the CAD is on the hub)" if cfg.cloud_role == "station"
           else f" · {server.url} · CAD {server.url}cad" + f" ({cfg.cad_db or 'in memory'}; transmit off)"))
    log(t.line())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        t0 = time.monotonic()
        from sizeup.push import service as push_service
        if push_service.installed() is not None:
            push_service.installed().close()      # what is being published records its answer before the lease goes
        app.stop()
        _log_exit(time.monotonic() - t0)
    return 0


def _log_exit(stopped_s: float) -> None:
    """"stopped in" is not the end: the process still joins its pool threads and tears down, and the supervisor's
    "drain timing: app" counts that too (#1377). Said here: how long the stop took, the threads still running, and
    (at exit, after the pools are joined) how long that took."""
    done = time.monotonic()
    left = sorted(t.name for t in threading.enumerate()
                  if t is not threading.current_thread() and not t.daemon and t.is_alive())
    log(f"sizeup: stopped in {stopped_s:.1f} s" + (f"; threads still running: {', '.join(left)}" if left else ""))
    if threading.current_thread() is threading.main_thread():
        atexit.register(lambda: log(f"sizeup: exiting, {time.monotonic() - done:.1f} s after the stop"))
