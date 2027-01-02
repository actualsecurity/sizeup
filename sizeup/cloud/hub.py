"""[cloud] role = "hub": the web UI and the CAD in the cloud, fed by the station. No radios, no
trunk-recorder, no whisper, no voice server: nothing here opens an SDR or starts a program, so it
runs on a bare Linux box with Python + numpy.

    POST /api/station/events      {epoch, station, events: [{seq, at, type, data, audio?}]} -> {acked, rejected?}
                                  applied in order through the same App code as on the station
                                  (_page_heard, _transcribed, _retext, the radio registry); each
                                  event once: the hub remembers the last seq per outbox epoch
                                  (hub.sqlite), and pages / transmissions are keyed by their ids.
                                  An event it can't parse or apply is skipped and listed in "rejected"
                                  ({i, seq, type, reason, error}); a batch it can't read at all is 413 / 400
                                  {error, reason}: the station splits it and quarantines the event (_events)
    POST /api/station/stt         each clip's speech-to-text input, gzipped (sizeup/cloud/sttinput.py): {v, station,
                                  items: [{n, id, kind, ..., stt}]} -> {ok, stored: [n], refused: [n]}: kept as clip
                                  "<id>.src" beside the clip (before or after its event); read_stt_audio reads it.
                                  Its own lane: never through the events' cursor
    POST /api/station/state       {at, boot_id?, wall_steps?, talking?, paging?, status?}: who is talking
                                  now and a page going out now (latest wins; paging: sizeup/radio/livepage.py) and the
                                  station's radio / SDR / STT / voice rows, talkgroups, re-run
                                  progress, outbox size, its version -> {ok, build, caps, station, services}:
                                  the hub's own build (SIZEUP_BUILD), which the station follows (autoupdate.py),
                                  and the id it took the post as, which the station adopts (stations.py);
                                  services: the admins' service per source (sourcekeys.set_service_overrides)
    GET  /api/station/jobs?wait=25   long poll: jobs for the station -> {jobs: [{id, type, args}]}
    POST /api/station/jobs/<id>   the station's answer {ok, error?, result?, label?, audio?}
                                  (jobs: tts, call, sources_reset: an incident source's reset(), #301)
    POST /api/station/aircraft    our ADS-B receiver on the station (#235, sizeup/cloud/aircraftlink.py): {v, epoch, seq,
                                  full, ac: [[hex, lat, lon, alt, gs, trk, vr, squawk, emergency, flight, seen_pos, seen,
                                  rssi, ...]], gone: [hex], rx?}, gzipped, every 1 s while someone looks at the map (or an
                                  emergency is on), else every 5 s; only what changed -> {ok, full, every}. Into the
                                  aircraft layer's "receiver" feed (sizeup/aircraft.py StationFeed), never the state push
    POST /api/station/vessels     our AIS receiver on the station (#402, sizeup/cloud/vessellink.py): {v, at, vessels:
                                  [vessel records], rx?}, gzipped, the whole list every 5 s while someone looks (or a
                                  marine call is open), else every 30 s -> {ok, n, every}. Into the Vessels layer's
                                  "receiver" feed (sizeup/vessels.py StationFeed), never the state push
    POST /api/station/logs        the station's journal, scrubbed, gzipped (sizeup/cloud/logship.py): {v, station, batch,
                                  lines: [[ms, unit, level, msg]]} -> {ok, accepted, config, retry_s?}: into CloudWatch
                                  Logs /sizeup/station (sizeup/cloud/cwlogs.py), or "not configured" until sizeup-aws
                                  step 25 has run (the station keeps its spool)
    POST /api/station/metrics     the station's signal metrics (sizeup/cloud/metrics.py), gzipped: {v, station,
                                  records: [{k, s, at, ...}]} -> {ok, accepted, skipped, resend_from?}: into
                                  metrics.sqlite (sizeup/cloud/metricstore.py), keyed by the authenticated station id.
                                  Taken from any station (like its logs), never through the events' cursor, never
                                  "seen" (a second station's metrics don't make the station look connected)
    POST /api/station/live        live audio from the key-up (#986, sizeup/cloud/liveaudio.py): the station's best-effort
                                  lane, {v, station, streams: [{sid, kind, key, ..., chunks: [{seq, t0, ms, codec, data}],
                                  end?}]} -> {ok, took, dropped, live_want}: into the in-memory ring only (never a store,
                                  a row, speech-to-text). Every answer to it, to /state and to /events carries live_want
                                  {rev, lease_s, channels}: what the signed-in listeners want streamed now
    GET  /api/station/builds     {key, secret, token, until}: its pass for the NixOS builds (buildspass.py)
    GET  /api/station/hello      {ok}: the token works (the station's Test connection; not counted as "seen")
    /api/station/stt/...         the GPU speech-to-text workers (#639, sizeup/cloud/sttworkers.py): their own tokens
                                 (sw1...), never a station's; claim / audio / extend / complete / release; logs
    GET  /api/station/status     read only, for the deploy check (tools/deploy_check.py): the hub's build, the
                                 station's version and last update, the health alerts (sizeup/cloud/health.py).
                                 A station's token or its status token, which opens nothing else; not "seen"

Every request needs `Authorization: Bearer <token>`: a station's own token (sz1.<id>.<secret>;
sizeup/cloud/stations.py; docs/cloud.md "How station authentication works"). _principal turns it into the station id it proves before any body is read, and the id a payload names must be
that one (STATION_ROUTES: every route here).
Jobs (the station only connects out):
    tts    the dispatch voice when the station makes it: [dispatch] tts_engine = "polly" (the
           default here) is rendered on the hub itself (sizeup/polly.py) and comes here only when
           Polly fails; any other engine always. Cad._render_remote -> render_voice() waits up to
           20 s for the station to render it with its Kokoro; offline or too slow -> text only,
           said so ("Voice unavailable — station offline"), never a hung request
    call   set_mode / set_talkgroup / set_talkgroup_group / retranscribe from this UI, run there;
           emergency_all_clear: an alarm's All clear, closing the station's emergency window (#128);
           set_channel_prefs: Settings > Radios > Channels (record / transcribe / engine), the tone pairs
           named from the console (#80), and whether
           Amazon Transcribe can take audio now, sent whenever the station's reported copy (its
           state's channels.sig) differs, so a station that was offline catches up (channels_check)
Amazon Transcribe ([stt] aws, sizeup/transcribe.py) runs here: a "traffic" / "page" event with
transcript_pending "aws" (the station skipped whisper) is shown as "Transcribing" and gets AWS's text
(_aws_start -> _retext); "both" gets AWS's text with the station's kept as alt_text. If AWS can't, the
station's whisper is asked for it (retranscribe), else it says "transcription failed".
Never left "Transcribing" (#195): an AWS job past its deadline fails as "AWS timed out" (sizeup/transcribe.py's
watchdog) and goes the same way, but only on pages, Fire/EMS 15, the firegrounds and the airband: a clip on any other channel
that timed out waits for AWS's late answer instead, which becomes its text (#300: a slow AWS never floods the
station's whisper); a late AWS answer after the whisper fallback is kept as alt_text (App._aws_late). Every SWEEP_S the
hub also looks for anything still pending "aws" (_aws_sweep): past its deadline + SWEEP_GRACE_S with no job
answering for it (a job lost, a thread gone) it is failed over too (the station's whisper, at live priority:
transcribe_now), and one the station's whisper was asked for that has no text FALLBACK_WAIT_S later says
"transcription failed" (flagged: its text still comes up if it arrives); a page waiting for the station's own
whisper is flagged the same way after PENDING_FLAG_S. After a restart (_aws_recover) what was waiting goes to
AWS again (less than RECOVER_S old) or to the station's whisper (waiting up to RECOVER_WAIT_S for the station
to reconnect). While AWS keeps failing its breaker is open, and past the monthly limit only the reserve
channels (pages, Fire/EMS 15) keep it: aws_ok() says so, the station is told (channels_check), and it runs
whisper on new clips itself. When AWS can take audio again (a new month, a higher limit, the breaker
closed) what is still waiting or failed from the last RESEND_S on an AWS channel goes to it (_aws_resend).

The monitor's state lives in hub.sqlite and the clips in audio.sqlite (hubstore.py), next to the
CAD's cad.sqlite: all of it under one state dir that Litestream replicates (deploy/hub/).
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import os
import re
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path
from typing import Callable

from sizeup import channels, sourcekeys, stt_alarmwords, stt_quality, stt_terms, tiers
from sizeup import tz, updatenotice
from sizeup import app as app_mod
from sizeup.cad import alarms, proof
from sizeup import fence as fence_mod
from sizeup.app import (AIRBAND_FIRST, CLIP_ID, PENDING_CAP, RENAMED, STATION_AWS, STATION_WHISPER, STT_FIRST,
                        WHISPER_FALLBACK_STATION, App, AwsJob, channels_model, traffic_key)
from sizeup.cad.dispatcher import AudioUnavailable
from sizeup.cad.radios import OTHER_P25, fm_system
from sizeup.audiostore import STT_SRC
from sizeup.cloud.buildspass import BuildsPass
from sizeup.cloud import client as wire, liveaudio, statusshape, sttinput
from sizeup.cloud.autoupdate import describe
from sizeup.cloud.choice import PART_S
from sizeup.cloud.compare import Compare
from sizeup.cloud.cutoff import CutOff
from sizeup.cloud.failover import Failover, NotNoted
from sizeup.cloud.health import StationHealth, status_token
from sizeup.cloud.hubstore import AudioDb, MonitorDb
from sizeup.cloud.listen import COMPARED, Listen, began
from sizeup.cloud.stations import FailLimit, Principal, Refused, StationRegistry
from sizeup.cloud.stationstate import StationState
from sizeup.cloud.stationview import StationView
from sizeup.cloud.turns import Turns
from sizeup.cloud.secondread import SAID, SecondReading
from sizeup.cloud import sttworkers as sttworkers_mod
from sizeup.cloud.tapout import API as TAPOUT_API, TapoutApi, TapoutKeys
from sizeup.cloud.sttworkers import API as STT_API, STATION_PREFIX, WorkerApi, WorkerRegistry
from sizeup.incidents import Traffic
from sizeup.radio.page import page_from_dict
from sizeup.sources import SourceError
from sizeup import stt_time, sttmodels, sttpool, sttroute, sttruns, sttscore
from sizeup.cloud import infer as infer_mod
from sizeup.stt import (CATCHUP, CATCHUP_NOTE, LIVE as LIVE_CLS, MAX_WAIT_S, RERUN as RERUN_CLS, SHED, URGENT, judge,
                        wav_bytes)
from sizeup.transcribe import RESERVE_CHANNELS, deadline_for

JSON = "application/json"
MAX_EVENTS_BODY = 32 * 1024 * 1024
MAX_STATE_BODY = 4 * 1024 * 1024
MAX_RESULT_BODY = 16 * 1024 * 1024
CLOCK_WAIT_S = 60.0                   # a new primary's events wait this long at most for its first state post
COPY_S = 1.5                          # two stations' starts of one transmission are this close
RESUME_CHUNKS = 10                    # a deleted station's rows: chunks (of 20,000) a janitor turn at most (#1113)
MAX_AIRCRAFT_BODY = 512 * 1024        # 300 aircraft as JSON are ~30 KB; gzipped, a few
MAX_VESSELS_BODY = 512 * 1024         # 500 vessel records as JSON are ~150 KB; gzipped, far less
MAX_LOGS_BODY = 4 * 1024 * 1024       # a station log batch, gzipped (sizeup/cloud/logship.py: ~512 KB before gzip)
MAX_METRICS_BODY = 2 * 1024 * 1024    # a metrics batch, gzipped (sizeup/cloud/metrics.py: 2000 records, ~250 KB before gzip)
MAX_METRICS_JSON = 4 * 1024 * 1024    # ... and unpacked
MAX_STT_BODY = 12 * 1024 * 1024       # STT inputs, gzipped (the station sends ~256 KB of FLAC a post; one may be 8 MB)
MAX_STT_JSON = 16 * 1024 * 1024       # ... and unpacked (base64)
STT_WAIT_MAX_S = 30.0                 # read_stt_audio's wait_s at most this
CURSOR_KEY = "station_cursor:"         # hub.sqlite: + a station's id: its outbox's cursor, [epoch, seq] (Hub._load_cursor)
CURSOR_OF = "station_cursor_of"        # ... whose cursor the keys of the builds before it hold (station_epoch / _seq)
UPDATE_KEY = "station_update:"         # ... + a station's id: its updater's last word (StationState.update)
KEPT_KEY = "talkgroups"                # hub.sqlite: the last talkgroup rows the station sent (#1248)
KEPT_NOT = ("count", "last", "dropped")   # ... without what changes with every transmission
TALKERS_KEPT_S, TALKERS_KEPT = 120.0, 300    # who has talked, for the phones' listens (RemoteLive.heard)
LIVE_STALE_S = 8.0       # a "talking now" snapshot older than this is dropped (the station resends every 2 s)
TTS_WAIT_S = 20.0        # the dispatch voice: the station renders it; longer than this = text only
CALL_WAIT_S = 12.0       # an SDR / talkgroup switch (the monitor's switch gives up at 15 s)
SWEEP_S = 15.0           # Amazon Transcribe (#195): how often the hub looks for what is still "Transcribing" ...
SWEEP_GRACE_S = 15.0     # ... failed over this long past its job's own deadline (the job's watchdog goes first)
FALLBACK_WAIT_S = 120.0  # the station's whisper asked and no text this long after: flagged "transcription failed"
PENDING_FLAG_S = 120.0   # a page waiting this long for the station's own whisper: flagged the same way
RESEND_S = 6 * 3600.0    # AWS back (a new month, a higher limit): what failed or waits from this far back goes to it
RESEND_MAX = 200         # ... at most this many, the newest first
RECOVER_S = 3600.0       # after a restart: what waited for AWS less than this goes to AWS again, older to whisper
RECOVER_WAIT_S = 120.0   # ... to whisper: waiting this long for the station to reconnect first
CATCHUP_STATUS_S = 30.0  # shed clips caught up: the station's whisper judged idle only on a report this fresh
POOL_CAP = "stt_pool"    # the hub takes clips a station hands to the pool (#639 phase 2: transcript_pending "pool")
GUARD_META = "stt_guard"  # the GPU workers' latency guard (#878, sizeup/sttroute.py EngineBook.state), kept across a restart
POOL_AUDIO_WAIT_S = 10.0  # a pool job's audio: the station's STT input waited for this long before the listening clip
CATCHUP_REFUSED_S = 600.0  # ... and a station that refuses the call (an older build) isn't asked again for this long
# (#927) a transmission the station sent at its close with no text yet is shed (the catch-up can run it from the hub's
# clip) only on evidence that its text isn't coming: sizeup on the station started again (a new `proc` in its state
# post: a crash, a kill, an update, a reboot) and the new process says it doesn't have the clip (stt_held "unknown");
# or, the backstop (an older station without the call), the row is older than whisper ever keeps a clip waiting
# (stt.MAX_WAIT_S) + STATION_GRACE_S. Never for being offline: a station cut off keeps its queue, and its fills come
# when it is back. Otherwise it stays "Transcribing" however long whisper is behind. Its text still fills it if it comes.
STATION_GRACE_S = 900.0
RESTART_RECHECK_S = 120.0   # ... the new process asked again this long after (the old one's events still in its outbox)
LATE_FILL_S = 120.0         # (#927) a fill this long after its transmission ended: its alarm is labelled late (#753)
STATION_ENGINES = (STATION_WHISPER, STATION_AWS)   # a station retext's engine (stt_runs), as it says
JOB_PATH = re.compile(r"/api/station/jobs/([0-9a-f]{16})")
# Every route Hub.handle serves, each behind _principal (tests/test_station_identity.py fails on one not listed here)
STATION_ROUTES = (("GET", "/api/station/status"), ("GET", "/api/station/hello"), ("GET", "/api/station/builds"),
                  ("GET", "/api/station/jobs"),
                  ("POST", "/api/station/events"), ("POST", "/api/station/state"), ("POST", "/api/station/aircraft"),
                  ("POST", "/api/station/vessels"), ("POST", "/api/station/logs"), ("POST", "/api/station/metrics"),
                  ("POST", "/api/station/stt"),
                  ("POST", "/api/station/jobs/0123456789abcdef"))
REFUSAL_LOG_S = 3600.0   # a refused station request: logged once per (reason, station) this often
MISMATCH_LOG_S = 60.0    # ... an id_mismatch this often (a live station locked out: its log says who it says it is)
TOKEN_ID = re.compile(r"sz1\.([a-z0-9][a-z0-9_-]{0,39})\.")    # the station id a refused own token names (for the log)
EXTRA = re.compile(r"[a-z][a-z0-9_]{0,30}")      # a transmission's field names, as the station sends them


LANDED = ("done", "no_speech", stt_quality.UNCLEAR)    # a transcript is in (unclear: its words kept apart, its text "")
UNCLEAR_TRIED_MAX = 5000      # clips an unclear transcript was asked again of another engine for, remembered (once each)
UNCLEAR_AWS_SHARE = 0.9       # ... of AWS only while its pool has spent under this share of its monthly limit


JANITOR_FIRST_S = 120.0       # the clean-up's first pass after a start, then every 10 min: before the next deploy of many


class StationOffline(RuntimeError):
    pass


def _part(status, key: str, kind: type = dict):
    """The station's status' `key` when the status is a dict and the value a `kind`, else None: a reader never gets a
    value of another type (each status is checked as it comes, sizeup/cloud/statusshape.py; this keeps the readers
    safe from a value stored otherwise)."""
    v = status.get(key) if isinstance(status, dict) else None
    return v if isinstance(v, kind) else None


def _json(code: int, obj) -> tuple[int, bytes, str]:
    return code, wire.dumps(obj, default=None), JSON      # strict JSON: a number that isn't finite goes as null


def _hhmm(t: float | None) -> str:
    return tz.hhmm(t)          # the console's time zone, not the container's UTC (#200)


class Jobs:
    """Hub -> one station's work (each StationState has its own: a job is only ever handed to the station it is for, and
    its result only taken from that one), handed out on the station's long poll, once each. A job nobody picked
    up before it expires is dropped (a station back after an hour doesn't replay old clicks)."""

    def __init__(self):
        self._cond = threading.Condition()
        self._jobs: OrderedDict[str, dict] = OrderedDict()
        self.closed = False             # the hub is draining (a deploy): the long polls return now, empty

    def put(self, kind: str, args: dict, ttl: float) -> dict:
        job = {"id": secrets.token_hex(8), "type": kind, "args": args, "expires": time.time() + ttl,
               "taken": False, "done": threading.Event(), "result": None}
        with self._cond:
            self._jobs[job["id"]] = job
            self._cond.notify_all()
        return job

    def _open(self) -> list[dict]:
        now = time.time()
        for jid in [j for j, x in self._jobs.items() if x["expires"] < now]:
            del self._jobs[jid]
        return [x for x in self._jobs.values() if not x["taken"]]

    def close(self) -> None:
        """Draining: every long poll returns at once with nothing; nothing more is handed out (a job waiting
        here is the next task's to give: the clicker's request fails and is tried again)."""
        with self._cond:
            self.closed = True
            self._cond.notify_all()

    def take(self, wait: float) -> list[dict]:
        with self._cond:
            self._cond.wait_for(lambda: self.closed or bool(self._open()), timeout=wait)
            if self.closed:
                return []
            out = self._open()
            for x in out:
                x["taken"] = True
            return [{"id": x["id"], "type": x["type"], "args": x["args"]} for x in out]

    def finish(self, jid: str, result: dict) -> bool:
        with self._cond:
            job = self._jobs.pop(jid, None)
        if job is None:
            return False
        job["result"] = result
        job["done"].set()
        return True

    def cancel(self, job: dict) -> None:
        with self._cond:
            self._jobs.pop(job["id"], None)

    def pending(self) -> int:
        with self._cond:
            return len(self._open())


def _until(e: dict) -> float:
    """An ended talker's / page's `until` (0: gone now): never a value of another type (statusshape.live_problem)."""
    u = e.get("until")
    return float(u) if isinstance(u, (int, float)) and not isinstance(u, bool) and math.isfinite(u) else 0.0


class RemoteLive:
    """The station's "talking now", standing in for LiveTalk on the hub. Rigs are looked up again
    in the hub's own radio registry (the one people edit here)."""

    def __init__(self, resolve: Callable[[str, str, str], dict | None], clock: Callable[[], float] = time.time):
        self.resolve, self.clock = resolve, clock
        self.on_change: Callable[[], None] = lambda: None
        self._lock = threading.Lock()
        self._entries: list[dict] = []
        self._paging: list[dict] = []
        self._at = 0.0
        self._heard: dict[tuple, tuple[float, str, dict]] = {}  # a talker's turn -> (when posted, channel, entry)
        self._by_channel: dict[str, tuple] = {}              # ... channel -> (its entries, their times sorted)

    def update(self, entries: list, at: float | None = None, paging: list | None = None) -> None:
        """A snapshot: who is talking, and (paging) the pages going out now; a station before #63 sends
        none, which is the same as none going out."""
        clean = [dict(e) for e in entries if isinstance(e, dict)][:50]
        pages = [dict(p) for p in (paging or []) if isinstance(p, dict) and isinstance(p.get("pairs"), list)][:8]
        with self._lock:
            changed = clean != self._entries or pages != self._paging
            self._entries, self._paging, self._at = clean, pages, self.clock() if at is None else at
            self._keep(clean, self._at)
        if changed:
            self.on_change()

    def _keep(self, entries: list, at: float) -> None:
        """(lock held) Each turn as first posted, by channel. An `ended` one is only a flash of who had not been shown:
        its time is not when they talked."""
        changed = set()
        for e in entries:
            turn = (str(e.get("key")), str(e.get("radio_id")), str(e.get("talk_since")))
            if not e.get("ended") and turn not in self._heard and (channel := statusshape.talker_channel(e)):
                self._heard[turn] = (at, channel, e)
                changed.add(channel)
        while self._heard:
            oldest = next(iter(self._heard))
            if len(self._heard) <= TALKERS_KEPT and at - self._heard[oldest][0] <= TALKERS_KEPT_S:
                break
            changed.add(self._heard.pop(oldest)[1])
        if not changed:
            return
        mine: dict[str, list] = {c: [] for c in changed}
        for _, channel, e in self._heard.values():
            if channel in mine:
                mine[channel].append(e)
        for channel, got in mine.items():
            if got:
                times = sorted(float(e["talk_since"]) for e in got if isinstance(e.get("talk_since"), (int, float)))
                self._by_channel[channel] = (tuple(got), tuple(times))
            else:
                self._by_channel.pop(channel, None)

    def heard(self, channel: str) -> tuple | None:
        """(who has talked on a channel lately, oldest first; their times, sorted), else None. The same object until
        that changes; not to be changed."""
        with self._lock:
            return self._by_channel.get(channel)

    def paging_state(self) -> list[dict]:
        """The station's pages going out now (a just-finished one until its `until`); [] once the
        snapshot is older than LIVE_STALE_S, like the talkers."""
        now = self.clock()
        with self._lock:
            if now - self._at > LIVE_STALE_S:
                return []
            return [dict(p) for p in self._paging if not (p.get("ended") and _until(p) <= now)]

    def state(self) -> list[dict]:
        now = self.clock()
        with self._lock:
            if now - self._at > LIVE_STALE_S:
                return []
            entries = [dict(e) for e in self._entries]
        out = []
        for e in entries:
            if e.get("ended") and _until(e) <= now:
                continue
            rid = str(e.get("radio_id") or "")
            if rid:
                try:
                    r = self.resolve(fm_system(rid) if e.get("system") == "fm" else "p25", rid, str(e.get("alias") or ""))
                except Exception:  # the registry must never break the indicator
                    r = None
                e["rig"], e["label"] = (r or {}).get("unit", e.get("rig", "")), (r or {}).get("label", e.get("label", ""))
            out.append(e)
        return out


def _of_primary(name: str) -> property:
    """The primary's own (StationState), as the Hub's: what its many readers mean by "the station"."""
    return property(lambda self: getattr(self._primary, name), lambda self, v: setattr(self._primary, name, v))


class Hub:
    status, status_at, status_refused, live_refused = map(_of_primary, ("status", "status_at", "status_refused",
                                                                        "live_refused"))
    last_seen, last_state, polling, skew = map(_of_primary, ("last_seen", "last_state", "polling", "skew"))
    cutoff, boot_id, proc, jobs, live = map(_of_primary, ("cutoff", "boot_id", "proc", "jobs", "live"))
    talkgroups, talkgroups_reported, _kept = map(_of_primary, ("talkgroups", "talkgroups_reported", "_kept"))
    errors, last_error, epoch, seq = map(_of_primary, ("errors", "last_error", "epoch", "seq"))
    _failed, _rejections = map(_of_primary, ("_failed", "_rejections"))

    def __init__(self, app: HubApp, cfg, log: Callable[[str], None] = print):
        self.app, self.log = app, log
        self.offline_s = cfg.cloud_offline_s
        self.own_voice = cfg.dispatch_tts_engine == "polly"   # the dispatch voice is the hub's (Polly), not the station's
        self.started = time.time()
        self.build = os.environ.get("SIZEUP_BUILD", "").strip()   # the git sha CI built this image from
        self.status_token = getattr(cfg, "cloud_status_token", "")   # [cloud] status_token: a read-only bearer
        # who each request is (sizeup/cloud/stations.py): stations' own tokens (hub.sqlite, made on first use)
        self.stations = StationRegistry(app.mdb, self.status_token, log=log)
        self.stations.on_delete = self._station_deleted
        self.stations.heard = self._heard_at
        self.builds_pass = BuildsPass()
        self._refused_said: dict[tuple[str, str], float] = {}
        self.fails = FailLimit()                 # failed station auth per client: a bare 429 past it (#1069)
        # each station's row on Settings > Station > Stations (#1069, sizeup/cloud/stationview.py): keyed by the token's id
        self.view = StationView(app.mdb, behind_after=lambda: float(getattr(self.health_, "behind_s", 0) or 3600.0))
        # the GPU speech-to-text workers' own tokens (#639, sizeup/cloud/sttworkers.py; hub.sqlite, made on first use)
        self.workers = WorkerRegistry(app.mdb, log=log)
        self.health_: StationHealth | None = None  # station health and alerts (HubApp sets it)
        self._kept_lock = threading.Lock()       # over a station's talkgroups and the saved copy together
        self._lock = threading.Lock()
        self._ingest = threading.Lock()
        # each station's own state (#1071 H1): the primary's ("" until the hub knows one), and those only shown
        self._primary = self._new_state(self.stations.primary_id())
        self._primary.epoch, self._primary.seq = self._load_cursor(self._primary.id)
        self.turns = Turns(app.mdb, self.taken, log=log)     # one station updates at a time (#1618)
        self._others: dict[str, StationState] = {}
        self._taking = threading.Lock()          # another station becoming the primary, one at a time
        self.listen = Listen(self)               # the stations let in to listen (#1071 H3b, sizeup/cloud/listen.py)
        self.copies = None                       # ... what compares their copies with the primary's: note(...)
        self.comparing = Compare(self, log)      # ... made while one listens (sizeup/cloud/compare.py)
        self.stations.on_listen = self.comparing.check
        self.failover = Failover(self, log)      # each channel from the station an admin chose (sizeup/cloud/failover.py)
        self.stations.on_carry = self.failover.set
        self._restore_talkgroups()
        self._wrong_results: set[tuple[str, str]] = set()     # (job, key) said once (_wrong_result)
        # live audio from the key-up (#986): who wants what, the ring; off with SIZEUP_LIVE_AUDIO=0 (no cap, no route)
        self.relay: liveaudio.Relay | None = None
        if liveaudio.enabled():
            self.relay = liveaudio.Relay(liveaudio.Want(record_ok=self._record_ok, known=self._live_known), log=log)
            self.relay.station_live = lambda: self.connected() and liveaudio.station_has(self.status)
            # (#1291) by its last status, connected or not: a short gap must not move phones back to the reservation
            self.relay.want.ranks_phones = lambda: liveaudio.PHONE_CAP in (_part(self.status, "caps", list) or ())
            self.relay.name_of = self._live_name
            self.relay.status_known = lambda: self.status is not None      # (this process's: never kept)
            self.relay.kind_of = self._live_kind

    def end_station_polls(self) -> None:
        """Draining (WebServer.drain): every station's long poll returns now, empty."""
        for me in (self._primary, *list(self._others.values())):
            me.jobs.close()

    def end_worker_polls(self) -> None:
        """Draining (WebServer.drain): the GPU workers' claims and watches return now (#1377)."""
        for pool in (getattr(self.app, "sttpool", None), getattr(self.app, "infer_lane", None)):
            if pool is not None:
                pool.end_polls()

    def _live_name(self, channel: str) -> str:
        """A live channel key's display name for the logs: its label, a talkgroup's name when the station lists one."""
        got = None if channel.startswith(("fm:", "airband:")) else sourcekeys.parse(channel)
        if got is not None:
            for r in self.talkgroups or []:
                if isinstance(r, dict) and r.get("tg") == got[1] and (r.get("system") or sourcekeys.COUNTY) == got[0]:
                    return str(r.get("name") or r.get("label") or channel)
        return liveaudio.channel_name(channel)

    def _live_kind(self, channel: str) -> str | None:
        """An fm: channel's configured kind (traffic, paging); None when the hub has none for it."""
        kinds = getattr(getattr(self.app, "cad", None), "fm_kinds", None)
        return kinds().get(channel[3:]) if kinds is not None else None

    def _live_known(self, channel: str) -> bool:
        """A live channel key this hub has: one of its FM (traffic, paging) or airband channels, or a talkgroup the
        station lists. A made-up key never reaches live_want."""
        kinds = getattr(getattr(self.app, "cad", None), "fm_kinds", None)
        kinds = kinds() if kinds is not None else {}
        if channel.startswith("fm:"):
            return kinds.get(channel[3:]) in ("traffic", "paging")
        if channel.startswith("airband:"):
            return kinds.get(channel[8:]) == "airband"
        got = sourcekeys.parse(channel)
        if got is None:
            return False
        return any(isinstance(r, dict) and r.get("tg") == got[1] and (r.get("system") or sourcekeys.COUNTY) == got[0]
                   for r in self.talkgroups or [])

    def _record_ok(self, key: str) -> bool:
        """Record on for this channel (Settings > Radios; a talkgroup's own switch): live audio only then."""
        pref = getattr(self.app, "channel_pref", None)
        return True if pref is None else bool(pref(key).get("record", True))

    # -- each station's state (#1071 H1, sizeup/cloud/stationstate.py) -----------------------------------

    def _new_state(self, sid: str) -> StationState:
        mdb = self.app.mdb

        def clock_key() -> str:                  # (the primary's under the key of the builds before this)
            return "station_clock" if me is getattr(self, "_primary", me) else f"station_clock:{sid}"
        me = StationState(self, sid, Jobs(), RemoteLive(self.app.radios.resolve),
                          CutOff(lambda: str(mdb.get(clock_key()) or ""),           # (#1594: a page from an outage)
                                 lambda clock: mdb.put(clock_key(), clock)))
        if sid:
            me.load_update(mdb.get(UPDATE_KEY + sid))
        return me

    def is_primary(self, me: StationState) -> bool:
        return me is self._primary

    def station(self, sid: str) -> StationState | None:
        """This station's state; None for an id the hub has none of."""
        me = self._primary if sid == self._primary.id else self._others.get(sid)
        return me if me is not None and sid and not me.deleted else None

    def station_states(self) -> list[StationState]:
        """Every station's, the primary's first."""
        with self._lock:                         # (a deleted one stays behind in _others: a batch of its may be under way)
            return [m for m in (self._primary, *self._others.values()) if m.id and not m.deleted]

    def taken(self) -> list[StationState]:
        """The stations whose posts the hub takes and that it gives work to: the primary, and once a channel is given to a
        station (sizeup/cloud/failover.py) the listening ones that can carry one."""
        return [self._primary] if not self.failover.on() else [self._primary, *self.failover.carriers(self.listening())]

    def listening(self) -> list[StationState]:
        """The stations let in to listen: posts taken, nothing applied, no work given."""
        return self.listen.states()

    def compare(self, me: StationState, kind: str, data: dict, audio: bytes | None) -> None:
        """A copy of a transmission or page, for self.copies: a listening station's, and the primary's while one listens.
        note() only queues (copies.py has the thread): never in the way of the ingest."""
        c = self.copies
        if c is None or kind not in COMPARED:
            return
        try:
            mine = self.is_primary(me)
            if not mine or self.stations.listening():
                c.note(me.id, mine, kind, data, audio, me.skew, time.time())
            else:
                self.comparing.check()           # (stopped from another process)
        except Exception as e:  # noqa: BLE001 - the event is applied: never counted as failed for this
            self.log(f"hub: copies: an event not handed on: {type(e).__name__}")

    def _state_of(self, p: Principal | None) -> StationState:
        """Whose state a request is about (None: a caller in this process, the primary's)."""
        if p is None or not p.id or p.id == self._primary.id:
            return self._primary
        with self._lock:
            me = self._others.get(p.id)
        if me is None:
            new = self._new_state(p.id)
            with self._lock:
                me = self._others.setdefault(p.id, new)
        return me

    def _cursor_row(self, sid: str) -> tuple[str, int] | None:
        try:
            epoch, seq = json.loads(self.app.mdb.get(CURSOR_KEY + sid) or "null")
            return str(epoch), int(seq)
        except (TypeError, ValueError, OverflowError):
            return None

    def _load_cursor(self, sid: str) -> tuple[str, int]:
        """The primary's cursor (epoch, seq) from hub.sqlite. Every batch writes it twice in one statement
        (_save_cursor): under the station's id, and in station_epoch / station_seq, all that a build before this has. So
        those two are the truth for the hub's station (after a rollback they are ahead of its own row; of one epoch, the
        higher seq), except when this build wrote them for another station: then its own row, or from the start. (Not
        told apart: a station an older build renamed while this one was rolled back. A rename is no longer made.)"""
        mdb = self.app.mdb
        old = (mdb.get("station_epoch"), int(mdb.get("station_seq", "0") or 0))
        of = mdb.get(CURSOR_OF)
        if of and of != sid and self._cursor_row(of) == old and of not in self._former(sid):
            return self._cursor_row(sid) or ("", 0)
        row = self._cursor_row(sid) if sid else None
        return row if row is not None and (not old[0] or row[0] == old[0] and row[1] > old[1]) else old

    def _former(self, sid: str) -> list[str]:
        """The primary's ids from before a rename: the same station, unless one has a token of its own now."""
        return [a for a in self.stations.aliases() if self.stations.row(a) is None] if sid else []

    def _save_cursor(self, me: StationState) -> None:
        own = {CURSOR_KEY + me.id: json.dumps([me.epoch, me.seq])} if me.id else {}
        # (the older builds' keys go with the row they are labelled with: a batch that was under way when another station
        # became the primary moves both, never the row alone)
        mine = me is self._primary or bool(me.id) and self.app.mdb.get(CURSOR_OF) == me.id
        old = {"station_epoch": me.epoch, "station_seq": str(me.seq), CURSOR_OF: me.id} if mine else {}
        if own or old:
            self.app.mdb.put_all({**own, **old})

    def _take(self, sid: str) -> StationState:
        """The state of the station this hub takes (sid: the registry's primary, posting now). Another one than before
        (the old one deleted, or its first post ever) gets its own: its cursor, its jobs, its talkers."""
        me = self._primary
        if me.id == sid and not me.deleted:
            return me
        with self._taking:
            was = self._primary
            if self.stations.primary_id() != sid:            # (it changed again since this request was let in)
                me = self._state_of(Principal(sid, "own"))
                if not me.epoch:                             # (first heard of since the hub started: its own cursor)
                    with self._ingest:
                        me.epoch, me.seq = self._load_cursor(sid) if self.app.mdb.get(CURSOR_OF) == sid else \
                            self._cursor_row(sid) or ("", 0)
                return me
            if was.id == sid or not was.id and sid not in self._others or was.id in self._former(sid):
                # the same station: known by its id now, renamed, or added again after a delete (its outbox may be too)
                if not was.id:
                    with self._ingest:
                        was.epoch, was.seq = self._load_cursor(sid)
                    was.load_update(self.app.mdb.get(UPDATE_KEY + sid))
                elif was.id != sid:              # (a rename: the cursor in memory is the newest there is)
                    was.update_kept = False
                was.id, was.deleted = sid, was.deleted and self.stations.row(sid) is None
                with self._lock:
                    self._others.pop(sid, None)
                return was
            me = self._state_of(Principal(sid, "own"))
            with self._ingest:                   # (never beside a batch that is moving a cursor)
                me.epoch, me.seq = self._load_cursor(sid)
            me.deleted, me._kept = me.deleted and self.stations.row(sid) is None, ""     # (the saved talkgroup rows may be another station's: written again)
            me.live.on_change = was.live.on_change
            if getattr(self.app, "live", None) is was.live:
                self.app.live = me.live
            with self._lock:
                self._others.pop(sid, None)
                self._primary = me
                if was.id:
                    self._others[was.id] = was
            self.log(f"stations: {sid} is the hub's station now")
            return me

    # -- health --------------------------------------------------------------------------------------

    def connected(self, me: StationState | None = None) -> bool:
        return (me or self._primary).connected(self.offline_s)

    def _heard_at(self, sid: str, now: float) -> tuple[float | None, float]:
        """(when this process last heard of a station, `now` while it is connected; its clock's skew)."""
        me = self.station(sid)
        return (None, 0.0) if me is None else (now if me.connected(self.offline_s) else me.last_seen, me.skew)

    @staticmethod
    def _clock_said(me: StationState, d: dict) -> tuple[tuple | None, tuple]:
        """What a state post says of its station's clock, (skew, boot_id, wall_steps), None for what it can't tell: (the
        post before's, this one's)."""
        boot, steps, at = d.get("boot_id"), d.get("wall_steps"), d.get("at")
        was, me.clock_said = me.clock_said, (
            me.skew if isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at) else None,
            boot[:64] if isinstance(boot, str) and boot else None,
            steps if isinstance(steps, int) and not isinstance(steps, bool) else None)
        return was, me.clock_said

    def _seen(self, me: StationState) -> None:
        me.last_seen = time.time()

    def health(self) -> dict:
        """{state, word, detail}: the "Station" row and the console's header pill."""
        now = time.time()
        name = _part(self.status, "name", str) or "the station"
        reg = getattr(self, "stations", None)
        if reg is not None and not reg.any():
            none = "no station has been added" if not reg.rows() else "every station token is revoked"
            return {"state": "down", "word": "no station",
                    "detail": f"{none} (Settings > Platform > Stations): nothing can connect"}
        if self.connected():
            ago = 0 if self.polling else int(now - (self.last_seen or now))
            q = (_part(self.status, "outbox") or {}).get("pending")
            q = q if isinstance(q, int) and not isinstance(q, bool) and q > 0 else 0
            # the seconds only once they matter (as the word does): a count ticking every second between two
            # polls would change the pushed state every second for nothing (#146)
            detail = (f"{name}: connected" + (f", last seen {ago} s ago" if ago >= 5 else "")
                      + (f" · {q} event(s) still on their way up" if q else "")
                      + (f" · clocks differ by {self.skew:+.0f} s (set both to network time)" if abs(self.skew) > 5 else "")
                      + (f" · {self.errors} event(s) failed to apply, last: {self.last_error}" if self.errors else "")
                      + (f" · refused (multi-station isn't on yet): {', '.join(sorted(others))}"
                         if reg is not None and (others := reg.others()) else ""))
            v = self.version()
            word = f"{ago} s" if ago >= 5 else ""
            if v is not None:
                detail += f" · version: {v['text']}"
                if not word and v["state"] in ("updating", "failed"):
                    word = "updating" if v["state"] == "updating" else "update failed"
            return {"state": "ok", "word": word, "detail": detail}
        if self.last_seen is None:
            return {"state": "down", "word": "waiting",
                    "detail": f"no station has connected since the hub started ({_hhmm(self.started)})"}
        since = self.last_seen
        return {"state": "down", "word": f"offline {_hhmm(since)}",
                "detail": f"{name}: offline since {tz.hhmmss(since)} "
                          f"(no contact for {int((now - since) // 60)} min): radios"
                          + (" and speech-to-text are" if self.own_voice else ", speech-to-text and the dispatch voice are")
                          + " unavailable until it's back; what it heard meanwhile comes up then"}

    def version(self) -> dict | None:
        """{state, text}: the station's version against this hub's build ("up to date", "updating",
        "update to abc1234 failed ..."), from what the station last reported; None from a station
        that doesn't report one."""
        v = _part(self.status, "version")
        if v is None:
            return None
        try:
            return describe(str(v.get("build") or ""), self.build, v.get("update") if isinstance(v.get("update"), dict) else {})
        except Exception as e:  # noqa: BLE001 - a report: never in the way of the routes that show it
            return {"state": "unknown", "text": f"the station's version not read ({type(e).__name__})"}

    def station_caps(self) -> frozenset:
        """What the station says it takes from the hub (its status' "caps", #927: "stt_held"): none from a station
        before it, or one not heard lately (its word may be stale)."""
        caps = _part(self.status, "caps", list) if self.connected() else None
        return frozenset(c for c in caps or () if isinstance(c, str))

    def station_row(self) -> dict:
        """The Station row of the radios (everyone's state push): its connection only. Its health alerts are the
        admins' (Settings > Station > Health, GET /api/cad/health, #203); the page links the row there for an admin."""
        h = self.health()
        return {"label": "Station", "mhz": None, "state": h["state"], "word": h["word"],
                "detail": h["detail"] + " · Station health: Settings > Platform > Health",
                "open": False, "quieting_db": None, "restarts": 0, "last_heard": self.last_seen,
                "link": "#settings/platform/health/health"}

    def radio_rows(self) -> list[dict]:
        """The Station row, then the station's own rows as it reported them, or, offline, marked
        unknown with what they last said (never a stale "ok")."""
        rows = [self.station_row()]
        on = self.connected()
        for r in _part(self.status, "radios", list) or []:
            if not isinstance(r, dict):
                continue
            r = dict(r)
            if not on:
                r.update(state="unknown", open=False, quieting_db=None, word="",
                         detail=f"station offline since {_hhmm(self.last_seen)}; last report: "
                                f"{r.get('state', '?')}: {r.get('detail') or ''}".rstrip(": "))
            rows.append(r)
        return rows

    def sdr(self) -> dict | None:
        """The station's SDR switches, only while it is there to switch them."""
        return _part(self.status, "sdr") if self.connected() else None

    def rerun(self) -> dict:
        r = _part(self.status, "rerun") if self.connected() else None
        return dict(r) if isinstance(r, dict) else {"total": 0, "done": 0, "changed": 0, "failed": 0, "pending": 0}

    def cad_cloud(self) -> dict:
        """The CAD state's cloud (everyone's state push): the station's connection, for the header pill. No health
        alerts here (#203): those are on the admins' Settings > Station > Health, from GET /api/cad/health."""
        h = self.health()
        return {"role": "hub", "state": h["state"], "word": h["word"], "detail": h["detail"],
                "health_url": "/cad#settings/platform/health/health"}

    # -- jobs ------------------------------------------------------------------------------------------

    def call(self, kind: str, args: dict, timeout: float, station: str | None = None) -> dict:
        """Run a job on a station (its id; None: the primary, never another) and wait for its answer. StationOffline when
        it isn't connected (at once: no waiting on a station that isn't there), isn't one this hub takes, or didn't
        answer in time."""
        if not self.stations.any():
            raise StationOffline("no station has a token (Settings > Platform > Stations)")
        me = self._primary if station is None else self.station(station)
        if me is None or me not in self.taken():
            raise StationOffline(f"{station}: not a station this hub takes")
        if not (self.connected() if station is None else self.connected(me)):
            raise StationOffline(f"station offline since {_hhmm(me.last_seen)}" if me.last_seen
                                 else "no station connected")
        jobs = me.jobs
        job = jobs.put(kind, args, ttl=timeout)
        if not job["done"].wait(timeout):
            jobs.cancel(job)
            raise StationOffline(f"the station didn't answer in {timeout:g} s")
        res = job["result"] or {}
        if not res.get("ok"):
            raise RuntimeError(str(res.get("error") or "the station couldn't do it"))
        return res

    def reset_source(self, source: str, by: str = "") -> dict:
        """POST /api/sources/reset (an admin, Settings > Station > Health): the station's incident source's reset() (#301), as a
        sources_reset job over the station's authenticated jobs channel. Logged with who asked (their Access
        identity; never a credential). ValueError for a bad source, StationOffline / RuntimeError from the station."""
        from sizeup.cloud.adapters import SOURCE_ID
        source = str(source or "").strip()
        if source and not SOURCE_ID.fullmatch(source):
            raise ValueError("source: a source id")
        self.log(f"incident sources: reset of {source or 'all'} asked by {by or 'someone (no sign-in)'}")
        res = self.call("sources_reset", {"source": source, "by": by}, 30.0)
        self.log(f"incident sources: reset of {source or 'all'}: {str(res.get('result') or 'done')[:200]}")
        return {"ok": True, "result": str(res.get("result") or "")[:300]}

    def render_voice(self, args: dict) -> tuple[bytes, str]:
        """Cad.remote_voice: the dispatch said by the station's voice, or AudioUnavailable (text only)."""
        try:
            res = self.call("tts", args, TTS_WAIT_S)
        except StationOffline as e:
            raise AudioUnavailable(f"Voice unavailable — {e}: text only") from None
        except RuntimeError as e:
            raise AudioUnavailable(f"Voice unavailable — station: {e}: text only") from None
        audio, label = res.get("audio"), res.get("label")
        if not isinstance(audio, (str, type(None))) or not isinstance(label, (str, type(None))):
            self._wrong_result("tts", "audio" if not isinstance(audio, (str, type(None))) else "label")
        try:
            wav = base64.b64decode(audio if isinstance(audio, str) else "", validate=True)
        except (binascii.Error, ValueError):
            wav = b""
        if wav[:4] != b"RIFF":
            raise AudioUnavailable("Voice unavailable — the station sent no audio: text only")
        return wav, (label if isinstance(label, str) and label else "Voice: rendered by the station")

    def _wrong_result(self, job: str, key: str) -> None:
        """A job's result with a wrong type where its caller reads it: taken as a station that sent nothing there. Said
        once per job and key."""
        if (job, key) not in self._wrong_results:
            self._wrong_results.add((job, key))
            self.log(f"hub: the station's {job} result has a wrong type in {key!r}: taken as nothing sent")

    def dismiss_rejected(self, kind: str, by: str = "") -> dict:
        """POST /api/cad/health/dismiss (an admin, Settings > Station > Health): the station drops its stuck and late
        quarantined events of this type (sizeup/cloud/outbox.py dismiss, by a quarantine_dismiss call), so their alert
        clears. Logged and audited (settings_audit, System) with who asked. ValueError for a bad type, StationOffline /
        RuntimeError from the station."""
        kind = str(kind or "").strip()
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", kind):
            raise ValueError("kind: an event type")
        n = int(self.remote("quarantine_dismiss", kind) or 0)
        who = by or "someone (no sign-in)"
        self.log(f"hub: the station's refused {kind} event(s) dismissed by {who}: {n}")
        from sizeup.cad.radios import audit
        store = self.app.cad.store
        with store.tx() as db:
            audit(db, time.time(), by, "system", f"health_dismiss:{kind}", "stuck / late on the station", f"dismissed ({n})")
        return {"ok": True, "dismissed": n}

    def remote(self, fn: str, *args, timeout: float = CALL_WAIT_S, station: str | None = None):
        """One of a station's switches (None: the primary's; StationOffline / RuntimeError with the reason)."""
        to = {} if station is None else {"station": station}
        return self.call("call", {"fn": fn, "args": list(args)}, timeout, **to).get("result")

    # -- HTTP --------------------------------------------------------------------------------------------

    def _principal(self, headers, read_only: bool = False) -> Principal | tuple[int, bytes, str]:
        """Who this request is (sizeup/cloud/stations.py), from its bearer alone, before any body is read; else the
        refusal: 401 {error, reason} (logged once per reason and station, never the token). read_only: GET
        /api/station/status, where a status token counts too."""
        h = (headers.get("Authorization") or "").strip()
        given = h[7:].strip() if h[:7].lower() == "bearer " else ""
        try:
            return self.stations.resolve(given, read_only)
        except Refused as e:
            # (counted only once refused: a valid token is never limited, sizeup/cloud/stations.py FailLimit; a known
            # station's revoked token always gets its reason, so the station says what to do)
            if e.reason in ("no_token", "token_unknown") and \
                    self.fails.failed((headers.get("CF-Connecting-IP") or "").strip()[:64] or "-"):
                return _json(429, {"error": "too many refused requests: wait a minute", "reason": "rate_limited"})
            m = TOKEN_ID.match(given)
            return self._refuse(e, m.group(1) if m and self.stations.row(m.group(1)) is not None else "")

    def _refuse(self, e: Refused, sid: str = "") -> tuple[int, bytes, str]:
        """The 401: {error, reason} (fixed text, never the token); in the log once per (reason, station) an hour, an
        id_mismatch once a minute with the two ids (Health's "Station rejected" too: StationRegistry.mismatch)."""
        now = time.time()
        every = MISMATCH_LOG_S if e.reason == "id_mismatch" else REFUSAL_LOG_S
        if sid and e.reason == "token_revoked":
            # its row on the Stations card: only a refusal of a token that proved itself (a revoked one matched its
            # hash). An unknown token names an id anyone can write: logged, never put on that station's row (an id
            # mismatch is counted in _claim, a second station in _other_station)
            self.stations.refused(sid, e.reason)
        if now - self._refused_said.get((e.reason, sid), 0.0) >= every:
            self._refused_said[(e.reason, sid)] = now
            m = self.stations.mismatch() if e.reason == "id_mismatch" else None
            self.log(f"hub: station request refused: {e.reason}" + (f" (station {sid})" if sid else "")
                     + (f": the station says {m['said'] or '?'}, the token is {m['token']}" if m else ""))
        return _json(401, {"error": str(e), "reason": e.reason})

    def _other_station(self, p: Principal, said: str = "", build: str = "") -> tuple[int, bytes, str]:
        """409 {error, reason: multi_station_off}: a station other than the one this hub takes (sizeup/cloud/stations.py
        primary), logged once an hour per station and shown on the Station row (Health). said: the id its status names
        when that isn't its token's (_other_status): an id mismatch, counted and raised as one (Health's "Station
        rejected"), so a token added under the wrong id is never only "another station". build: this hub's, for the
        station's own updates."""
        self.stations.refused_other(p.id)
        if said:
            self.stations.mismatched(said, p.id)
        self.stations.refused(p.id, "id_mismatch" if said else "multi_station_off", said)
        e = Refused("multi_station_off", f"it takes {self.stations.primary_id()}, not {p.id}")
        now = time.time()
        if now - self._refused_said.get((e.reason, p.id), 0.0) >= REFUSAL_LOG_S:
            self._refused_said[(e.reason, p.id)] = now
            self.log(f"hub: station request refused: {e.reason} (station {p.id})")
        return _json(409, {"error": str(e), "reason": e.reason, **({"build": build} if build else {})})

    def _other_status(self, sid: str, body) -> str:
        """A second station's state post (refused, multi_station_off): its status read for its row on the Stations
        card (sizeup/cloud/stationview.py) and its StationState (its turn()), and nothing else: no "seen", no talkers, no
        cursor, no jobs, nothing kept in hub.sqlite. Its own id only (the
        token's): of a status naming another only the id its config says goes on the token's row, and the id it named
        is returned, so the refusal is said as the id mismatch it is. Never in the way of the 409."""
        said = ""
        try:
            raw = body(MAX_STATE_BODY) if body is not None else None
            d = wire.loads(raw or b"{}") if raw is not None else None
            if not isinstance(d, dict):
                return ""
            st = d.get("status")
            if not isinstance(st, dict) or statusshape.problem(st):
                if not isinstance(st, dict) or st.get("id") in (None, "", sid):
                    self._shown(sid, d, None)
                return ""
            if isinstance(st.get("id"), str) and st["id"] not in ("", sid):
                said = re.sub(r"[^A-Za-z0-9_.-]", "?", st["id"][:40])
                cfg = st.get("config_id")
                self.view.claimed(sid, re.sub(r"[^A-Za-z0-9_.-]", "?", (cfg if isinstance(cfg, str) and cfg else said)[:40]))
                return said
            self.view.observe(sid, st, self._shown(sid, d, st).skew, self.build)
        except Exception as e:  # noqa: BLE001 - a display row: the station still gets its 409
            now = time.time()
            if now - self._refused_said.get(("status_unread", sid), 0.0) >= REFUSAL_LOG_S:
                self._refused_said[("status_unread", sid)] = now
                self.log(f"hub: station {sid}: status not read for its row: {type(e).__name__}")
        return said

    def _shown(self, sid: str, d: dict, st: dict | None) -> StationState:
        """A refused station's post into its own state, in memory (st: its status, when the hub can read it)."""
        me, now, at = self._state_of(Principal(sid, "own")), time.time(), d.get("at")
        me.last_state = now
        me.skew_known = isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at)
        me.skew = now - float(at) if me.skew_known else 0.0
        self._clock_said(me, d)
        for k in ("boot_id", "proc"):
            if isinstance(d.get(k), str) and d[k]:
                setattr(me, k, d[k][:64])
        me.deleted = self.stations.row(sid) is None      # (deleted while this post was on its way; or added again)
        if st is not None:
            if isinstance(st.get("talkgroups"), list):
                self._take_talkgroups(st["talkgroups"], me)
            me.status, me.status_at = {**{k: v for k, v in st.items() if k != "talkgroups"}, "id": sid}, now
            me.status_of = (me.boot_id, me.proc)
            me.take_update(me.status)
        return me

    def stations_view(self) -> dict[str, dict]:
        """Every station the hub knows now: id -> its row (station_live). The one read accessor for the Stations card
        (#1069)."""
        ids = [r["id"] for r in self.stations.rows()]
        primary = self.stations.primary_id()
        ids += [primary] if primary and primary not in ids else []
        return {sid: self.station_live(sid) for sid in ids}

    def station_live(self, sid: str) -> dict:
        """Settings > Station > Stations: one station's row (#1069). state: online | offline | refused (a second station
        until multi-station: seen, its posts refused) | never (not seen since the hub started)."""
        out = self.view.row(sid, self.build)
        now = time.time()
        if sid and sid == self.stations.primary_id():
            up = self.connected()
            out["primary"] = True
        else:
            up = out.get("accepted") is not False and (out.get("seen") or 0) > now - self.offline_s
        recent = (out.get("seen") or 0) > now - self.offline_s
        # its token's requests refused right now (any reason: an id mismatch, revoked, another station): said on its row
        rf = self.stations.refusals().get(sid)
        if rf is not None:
            out["refusal"] = rf
        if (on := self.listen.row(sid)) is not None:
            out["listening"] = on
        out["state"] = "online" if up else "refused" if rf is not None or (
            recent and out.get("accepted") is False) else "offline" if out.get("seen") else "never"
        return out

    def _claim(self, p: Principal, claimed) -> str:
        """The id this request acts as: the token's. Refused (id_mismatch) when the payload names another."""
        try:
            return self.stations.claim(p, claimed)
        except Refused as e:
            said = re.sub(r"[^A-Za-z0-9_.-]", "?", claimed[:40]) if isinstance(claimed, str) else ""
            if e.reason == "id_mismatch":
                self.stations.mismatched(said, p.id)
                self.stations.refused(p.id, "id_mismatch", said)      # its row on the Stations card, counted
            raise Refused(e.reason, f"the token is {p.id}, the request says {said}") from None

    def _station_deleted(self, sid: str) -> None:
        """A revoked station deleted (#1113, StationRegistry.delete): its row on the Stations card goes; its signal metrics
        in the background (HubApp.forget_station_metrics: chunked), never on the admin's request. Until then, and for a
        copy restored later that still has them, they are left out when read (StationRegistry.metrics_ignored). Its state
        goes too, all but its outbox's cursor: added again with the outbox it had, nothing of it is applied twice (one
        with a new outbox has a new epoch)."""
        self.view.forget(sid)
        self.listen.forget(sid)
        with self._lock:
            me = self._primary if self._primary.id == sid else self._others.get(sid)
        if me is not None:
            me.deleted, me.update, me.update_kept = True, {}, True
            if me is not self._primary:
                me.status = me.status_at = me.last_state = None
        try:
            with fence_mod.bookkeeping():
                self.stations.forget_meta(UPDATE_KEY + sid, f"station_clock:{sid}")
        except Exception as e:  # noqa: BLE001 - leftovers of an id nobody posts as
            self.log(f"stations: {sid}: its kept update not dropped: {type(e).__name__}")
        drop = getattr(self.app, "forget_station_metrics", None)
        if drop is not None:
            threading.Thread(target=drop, args=(sid,), name="station-delete", daemon=True).start()

    def handle(self, method: str, path: str, query: str, headers, body: Callable[[int], bytes | None] | None):
        if path.startswith(STT_API):                 # a GPU worker (#639): its own token, never a station's; not "seen"
            return self.app.stt_api.handle(method, path, headers, body)
        if path.startswith(TAPOUT_API):              # Tapout's own key (sizeup/cloud/tapout.py): not a station either
            return self.app.tapout_api.handle(method, path, headers, body)
        if path == "/api/station/status":            # read only (the deploy check): not "seen", nothing changes
            p = self._principal(headers, read_only=True)
            if not isinstance(p, Principal):
                return p
            if method != "GET":
                return _json(405, {"error": "GET only"})
            return _json(200, self.health_.status() if self.health_ is not None else
                         {"ok": True, "hub_build": self.build, "station": None, "alerts": []})
        p = self._principal(headers)
        if not isinstance(p, Principal):
            return p
        if method == "GET" and path == "/api/station/hello":
            # the station's Test connection: the token works (not "seen"), and as which station
            return _json(200, {"ok": True, "station": p.id, "token": p.via})
        if not self.app._may_write_audio():
            # not the leader (#501): nothing the station sends is taken here, and no job is handed out whose result
            # couldn't be kept: 503 + Retry-After (sizeup/web/server.py); its outbox sends it again, to the leader
            fence_mod.refuse(f"{method} {path}")
        if method == "GET" and path == "/api/station/builds":         # (one it doesn't take keeps up to date too)
            try:
                got = self.builds_pass.give(p.id)
            except Exception as e:  # noqa: BLE001 - Amazon's word stays here; the station asks again
                self.log(f"hub: no pass for the builds ({p.id}): {type(e).__name__}: {str(e)[:200]}")
                return _json(503, {"error": "the storage for builds doesn't answer"})
            return _json(200, got) if got else _json(404, {"error": "this hub has no storage for builds"})
        listens = False
        if path not in ("/api/station/logs", "/api/station/metrics") and p.id and p.id != self.stations.record_primary() \
                and not (listens := p.id in self.stations.listening()):
            # one station until multi-station (#1071 H3): a second one's copies would be applied and pushed again.
            # Not "seen"; on Health
            self.view.seen(p.id, p.via, accepted=False)
            said = self._other_status(p.id, body) if method == "POST" and path == "/api/station/state" else ""
            # (its status: its row on Settings > Station > Stations, nothing else; the build: it keeps up to date too)
            return self._other_station(p, said, build=self.build if path == "/api/station/state" and not said else "")
        me = None
        heard = self.listen.post                 # (a listening station's post: answered there, nothing of it applied)
        if path not in ("/api/station/logs", "/api/station/metrics"):
            # (its logs and metrics come from a thread of their own, and from any station: neither says the station's
            # link works, so a second station or a wedged primary never keeps "connected" up)
            me = self.listen.take(p.id) if listens else self._take(p.id) if p.id else self._primary
            self._seen(me)
            self.view.seen(p.id, p.via)
            if p.replaces and path in ("/api/station/state", "/api/station/events", "/api/station/jobs"):
                self.stations.settle(p)          # the station itself is on its new token: the rotated-out one ends
        self.stations.touch(p)
        try:
            if method == "GET" and path == "/api/station/jobs":
                return self._jobs(query, me)
            if method == "POST" and path == "/api/station/events":
                return heard("events", body(MAX_EVENTS_BODY), headers, p, me) if listens else \
                    self._with_want(self._events(body(MAX_EVENTS_BODY), p, me))
            if method == "POST" and path == "/api/station/state":
                return heard("state", body(MAX_STATE_BODY), headers, p, me) if listens else \
                    self._with_want(self._state(body(MAX_STATE_BODY), p, me))
            if method == "POST" and path == "/api/station/aircraft":
                return heard("aircraft", body(MAX_AIRCRAFT_BODY), headers, p, me) if listens else \
                    self._aircraft(body(MAX_AIRCRAFT_BODY), headers)
            if method == "POST" and path == "/api/station/vessels":
                return heard("vessels", body(MAX_VESSELS_BODY), headers, p, me) if listens else \
                    self._vessels(body(MAX_VESSELS_BODY), headers)
            if method == "POST" and path == "/api/station/logs":
                return self._logs(body(MAX_LOGS_BODY), headers, p)
            if method == "POST" and path == "/api/station/metrics":
                return self._metrics(body(MAX_METRICS_BODY), headers, p)
            if method == "POST" and path == "/api/station/stt":           # (sttinput.PATH)
                return heard("stt", body(MAX_STT_BODY), headers, p, me) if listens else \
                    self._stt_inputs(body(MAX_STT_BODY), headers, p)
            if method == "POST" and path == liveaudio.PATH and self.relay is not None:
                return heard("live", body(liveaudio.MAX_BODY), headers, p, me) if listens else \
                    self._with_want(self._live(body(liveaudio.MAX_BODY), headers, p))
            if method == "POST" and (m := JOB_PATH.fullmatch(path)):
                raw = body(MAX_RESULT_BODY)
                if raw is None:
                    return _json(413, {"error": "too large"})
                res = wire.loads(raw or b"{}")
                if not isinstance(res, dict):
                    return _json(400, {"error": "a JSON object"})
                return _json(200, {"ok": True}) if me.jobs.finish(m.group(1), res) else \
                    _json(404, {"error": "no such job (it timed out)"})
        except Refused as e:
            return self._refuse(e, p.id)
        except ValueError as e:
            return _json(400, {"error": f"bad request: {e}"})
        return _json(404, {"error": "not found"})

    def _with_want(self, resp: tuple[int, bytes, str]) -> tuple[int, bytes, str]:
        """live_want in every 2xx answer to the station's state, events and live posts (#986): an empty list is the
        explicit stop, so it always goes (never on a hub with live audio off)."""
        code, body, ctype = resp
        if self.relay is None or not 200 <= code < 300:
            return resp
        try:
            d = json.loads(body)
        except ValueError:
            return resp
        if not isinstance(d, dict):
            return resp
        d["live_want"] = self.relay.want.signal()
        return _json(code, d)

    def _live(self, raw: bytes | None, headers, p: Principal) -> tuple[int, bytes, str]:
        """POST /api/station/live (#986): chunks into the ring, nothing else (never a store, a row or STT)."""
        if raw is None:
            return _json(413, {"error": "too large"})
        if (headers.get("Content-Encoding") or "").strip().lower() == "gzip":
            import zlib
            z = zlib.decompressobj(wbits=31)
            try:
                raw = z.decompress(raw, liveaudio.MAX_BODY * 2)
            except zlib.error as e:
                return _json(400, {"error": f"bad gzip: {e}"})
            if z.unconsumed_tail:
                return _json(413, {"error": "too large"})
        d = wire.loads(raw or b"{}")
        if not isinstance(d, dict):
            raise ValueError("a JSON object")
        sid = self._claim(p, d["station"]) if isinstance(d.get("station"), str) and d["station"] else (p.id or "")
        return _json(200, self.relay.ingest(d, sid))

    def station_of(self, bearer: str) -> str | None:
        """The station id a station's token proves, None when it proves none: a station's
        whisper claims pool jobs as "station:<id>" (#639 phase 2). Never a status token."""
        try:
            p = self.stations.resolve(bearer)
        except Refused:
            return None
        # (never one that listens: its whisper would write the texts of our clips)
        return p.id if p.id and not p.read_only and p.id not in self.stations.listening() else None

    def _jobs(self, query: str, me: StationState) -> tuple[int, bytes, str]:
        from urllib.parse import parse_qs
        try:
            wait = min(30.0, max(0.0, float((parse_qs(query).get("wait") or ["0"])[0])))
        except ValueError:
            wait = 0.0
        with self._lock:
            me.polling += 1
        try:
            jobs = me.jobs.take(wait)
        finally:
            with self._lock:
                me.polling -= 1            # (not "seen" now: a poll that ran out on a dead connection proves nothing)
        return _json(200, {"jobs": jobs})

    def _state(self, raw: bytes | None, p: Principal | None = None,
               me: StationState | None = None) -> tuple[int, bytes, str]:
        """p: who sent it, me: its state as this request was let in (handle passes both always: looked up again by id,
        a station deleted since would get a new one; None only from a caller in this process, e.g. a test)."""
        if raw is None:
            return _json(413, {"error": "too large"})
        d = wire.loads(raw or b"{}")
        if not isinstance(d, dict):
            raise ValueError("a JSON object")
        me = me or self._state_of(p)
        mine = me is self._primary               # (what is the hub's own, not the station's, goes by the primary's word)
        claimed = d["status"].get("id") if isinstance(d.get("status"), dict) else None
        sid = self._claim(p, claimed) if p is not None else ""
        # What the hub can't read (sizeup/cloud/statusshape.py: a wrong-typed field stored broke every reader of it until
        # the next) is left out, never the post: a status of another shape is not taken (the last good one stays), a
        # talker / page going out of another shape is dropped (the others are taken). The heartbeat, the rest of the
        # post and the answer (its build: a station of any release still auto-updates) go on; the answer says what was
        # left out ("refused", "reason").
        who = sid or (p.id if p is not None else "")
        refused, why = [], []
        if d.get("status") is not None and (bad := statusshape.problem(d["status"])):
            self._refused(me, "status", bad, who)
            refused.append("status")
            why.append(bad)
            tgs = d["status"].get("talkgroups") if isinstance(d["status"], dict) else None
            if isinstance(tgs, list) and statusshape.problem({"talkgroups": tgs}) is None:
                self._take_talkgroups(tgs, me)      # (they ride in the status: a good list is still taken)
            d["status"] = None
        talking, paging, bad = statusshape.live_clean(d.get("talking"), d.get("paging"))
        if bad:
            self._refused(me, "live", bad, who)
            refused.append("live")
            why.append(bad)
        now = time.time()
        me.last_state = now
        if isinstance(d.get("at"), (int, float)) and not isinstance(d["at"], bool) and math.isfinite(d["at"]):
            me.skew = now - float(d["at"])       # (never NaN: wire.loads reads a bare NaN as None)
            me.skew_known = True
        was, said = self._clock_said(me, d)
        if mine and me.id:
            self.stations.primary_clock(me.id, was, said)
        me.clock = d.get("clock")                # (compare.py reads it)
        try:
            me.cutoff.posted(now, d.get("at"), d.get("boot_id"), d.get("wall_steps"))
        except Exception as e:  # noqa: BLE001 - never in the way of the station's post
            self.log(f"hub: the station's clock not kept: {type(e).__name__}")
        if isinstance(d.get("boot_id"), str) and d["boot_id"]:
            me.boot_id = d["boot_id"][:64]       # (#927: a reboot since a transmission came is the sweep's evidence)
        proc = d.get("proc")
        if isinstance(proc, str) and proc:
            # (kept in hub.sqlite: a station that started again across a hub deploy or a takeover is still asked)
            key = f"station_proc:{who}" if who else "station_proc"
            if not me.proc:
                me.proc = self.app.mdb.get(key) if getattr(self.app, "mdb", None) is not None else ""
            restarted = bool(me.proc) and proc[:64] != me.proc
            if proc[:64] != me.proc:
                me.proc = proc[:64]
                if getattr(self.app, "mdb", None) is not None:
                    self.app.mdb.put(key, me.proc)
        else:
            restarted = False
        if isinstance(d.get("status"), dict):
            st = dict(d["status"])
            if sid:
                st["id"] = sid                     # the authenticated id (what Health shows), never only the claimed one
            if who:
                try:
                    self.view.observe(who, st, me.skew, self.build)     # its row on the Stations card (#1069)
                except Exception as e:  # noqa: BLE001 - a display row, never in the way of the station's post
                    self.log(f"hub: station {who}: row not updated: {type(e).__name__}")
            if p is not None and p.via == "own" and p.id == self.stations.primary_id():
                self.stations.reconfigured(claimed, st.get("config_id"))   # posting as the current id from its config
            tgs = st.pop("talkgroups", None)
            if isinstance(tgs, list):
                self._take_talkgroups(tgs, me)
            me.status, me.status_at, me.status_refused, me.status_of = st, now, None, (me.boot_id, me.proc)
            me.take_update(st)
            if me.id and not me.update_kept and not me.deleted:
                try:
                    self.app.mdb.put(UPDATE_KEY + me.id, json.dumps(me.update, separators=(",", ":")))
                    me.update_kept = True
                except Exception as e:  # noqa: BLE001 - never in the way of the station's post
                    self.log(f"hub: station {me.id}: its update not kept: {type(e).__name__}")
        if mine and isinstance(d.get("status"), dict):
            box = st.get("outbox")
            if isinstance(box, dict) and type(box.get("pending")) is int and box["pending"] == 0:
                self.stations.backlog_over(me.id, "its outbox is empty")
            if self.health_ is not None:
                self.health_.observe(st)           # each channel's gaps, for the silence hints
            self.app.channels_check()          # the station runs other channel choices than these: send them
            self.app.alert_keys_check()        # ... and another revision of the pre-alerts' sources (#639 phase 2)
            self.app.stt_terms_check()         # ... or other term lists for whisper's prompt (sizeup/stt_terms.py)
            try:
                self.app.reception_seen(st.get("reception"))     # (#410) a reception test that ended: logged, once
            except Exception as e:  # noqa: BLE001 - a log row, never in the way of the station's report
                self.log(f"hub: reception test not logged: {type(e).__name__}: {e}")
        if not mine:
            pass                               # (the transmissions waiting for a text are the primary's)
        elif restarted and hasattr(self.app, "station_restarted"):  # (#927) after its status: the caps of the
            self.app.station_restarted()                               # process that started now
        elif hasattr(self.app, "station_posted"):
            self.app.station_posted()                                  # (... and until it has answered)
        if isinstance(talking, list):
            me.live.update(talking, now, paging if isinstance(paging, list) else None)
        # caps: what this hub knows (#409's other P25 systems; each clip's STT input, sizeup/cloud/sttinput.py)
        # station: the id the hub took it as (the station adopts it: StationLink.adopt; a rename never locks it out)
        # services: the admins' service per source (settings radio_services, sizeup/sourcekeys.py): the station tags
        # its rows (and picks its speech-to-text profile) as the hub does; a station before this ignores it
        # traffic_pending (#927): a transmission waiting for the station's whisper comes at its close, its text later
        # live_pcm16: the station may send pcm16_8k live chunks (a stream's codec is fixed at its start). Dropping this cap
        # later: keep pcm16_8k in liveaudio.CODECS (the relay) and the player's decode for at least a release after, so
        # streams begun before the station saw the change, and stations not yet refreshed, still play
        return _json(200, {"ok": True, "build": self.build, "caps": ["p25_systems", sttinput.CAP, POOL_CAP, PENDING_CAP]
                           + ([liveaudio.CAP, liveaudio.CAP_PCM16] if self.relay is not None else []),
                           "pool": self.app.pool_word(sid or (p.id if p is not None else "")),
                           "services": dict(getattr(getattr(self.app, "cad", None), "radio_services", None) or {}),
                           "turn": self.turns.word(me),       # (#1618; to go on an answer it got: never kept by it)
                           **({"station": sid or p.id} if p is not None and (sid or p.id) else {}),
                           **({"refused": refused, "reason": "; ".join(why)} if refused else {})})

    def _take_talkgroups(self, tgs: list, me: StationState | None = None) -> None:
        me = me or self._primary
        # the station's rows are TalkgroupPrefs.state(): "tier_set" (another system's talkgroup: a tier, never
        # Record / Main / Transcribe) as its own page has it (App.talkgroups_state), from the tier each carries
        rows = [dict(r, tier_set=r.get("tier") is not None) if isinstance(r, dict) and "tier_set" not in r
                else r for r in tgs]
        # the switches beside the tier (App.talkgroups_state): from its tier when a station from before them sent none
        rows = [r if not isinstance(r, dict) or "alerts" in r else
                dict(r, transcribe=r.get("tier") in tiers.TRANSCRIBED,
                     alerts=r.get("tier") == tiers.ALERT if r.get("tier_set") else None)
                for r in rows]
        with self._kept_lock:
            me.talkgroups, me.talkgroups_reported = rows, True
            if me is self._primary:
                self._keep_talkgroups()
        if rows and me is self._primary:      # a source's re-tag that waited for what the station lists (its automatic service)
            getattr(getattr(self.app, "cad", None), "retag_resume", lambda **k: None)(rows_came=True)

    def _keep_talkgroups(self) -> None:
        """(_kept_lock held) The rows to hub.sqlite for the next process (#1248), without what changes with every
        transmission (KEPT_NOT), and only when they differ: a post every few seconds writes nothing."""
        kept = sorted(({k: v for k, v in r.items() if k not in KEPT_NOT} for r in self.talkgroups
                       if isinstance(r, dict)), key=lambda r: str(r.get("source")))
        raw = json.dumps(kept, sort_keys=True, separators=(",", ":"))
        if raw == self._kept:
            return
        try:
            self.app.mdb.put(KEPT_KEY, raw)
            self._kept = raw
        except Exception as e:  # noqa: BLE001 - never in the way of the station's post
            self.log(f"hub: talkgroups not kept: {type(e).__name__}: {e}")

    def _restore_talkgroups(self) -> None:
        """Nothing kept, or unreadable: no talkgroups, as before the station's first report."""
        try:
            raw = self.app.mdb.get(KEPT_KEY)
            rows = json.loads(raw) if raw else []
            if isinstance(rows, list) and all(isinstance(r, dict) for r in rows):
                self.talkgroups = [dict(r, count=0, last=None, dropped=0) for r in rows]
                self._kept = raw
        except Exception as e:  # noqa: BLE001
            self.log(f"hub: kept talkgroups not read: {type(e).__name__}: {e}")

    def keep_off(self, match, tier: str | None) -> None:
        """A talkgroup is being turned off here (Record off; tier: off or activity only): its rows say so at once, in
        memory and in the saved copy, whether or not the station can be told. Off wins over a saved row; the station's
        next report is its word again."""
        def off(r):
            r = dict(r, record=False)
            if tier:
                r.update(tier=tier, transcribe=False, alerts=False if r.get("tier_set") else None)
            return r
        with self._kept_lock:
            self.talkgroups = [off(r) if isinstance(r, dict) and match(r) else r for r in self.talkgroups]
            self._keep_talkgroups()

    def _refused(self, me: StationState, part: str, why: str, sid: str = "") -> None:
        """A part of a state post left out for its shape ("status": the last good one stays; "live": that talker /
        page): logged once per reason an hour. Its status_refused / live_refused: {at, why, n, since} of the latest;
        status_refused is None again once a status is taken (Health's hint while it lasts)."""
        now = time.time()
        attr = "status_refused" if part == "status" else "live_refused"
        r = getattr(me, attr) or {}
        setattr(me, attr, {"at": now, "why": why, "n": int(r.get("n") or 0) + 1, "since": r.get("since") or now})
        if now - self._refused_said.get((f"{part}:{why}", sid), 0.0) >= REFUSAL_LOG_S:
            self._refused_said[(f"{part}:{why}", sid)] = now
            self.log(f"hub: station {'status' if part == 'status' else 'talker / page going out'} left out: {why}"
                     + (f" (station {sid})" if sid else "")
                     + (": the last good status kept" if part == "status" else "") + "; the rest of the post taken")

    def _aircraft(self, raw: bytes | None, headers) -> tuple[int, bytes, str]:
        """Our receiver's aircraft, forwarded by the station (#235): into the aircraft layer, nothing else."""
        if raw is None:
            return _json(413, {"error": "too large"})
        size = len(raw)
        if (headers.get("Content-Encoding") or "").strip().lower() == "gzip":
            import zlib
            z = zlib.decompressobj(wbits=31)
            try:
                raw = z.decompress(raw, MAX_AIRCRAFT_BODY * 4)
            except zlib.error as e:
                return _json(400, {"error": f"bad gzip: {e}"})
            if z.unconsumed_tail:
                return _json(413, {"error": "too large"})
        layer = getattr(self.app, "aircraft", None)
        if layer is None:
            return _json(404, {"error": "no aircraft layer here"})
        return _json(200, layer.station_ingest(wire.loads(raw or b"{}"), size))

    def _vessels(self, raw: bytes | None, headers) -> tuple[int, bytes, str]:
        """Our AIS receiver's vessels, forwarded by the station (#402): into the Vessels layer, nothing else."""
        if raw is None:
            return _json(413, {"error": "too large"})
        if (headers.get("Content-Encoding") or "").strip().lower() == "gzip":
            import zlib
            z = zlib.decompressobj(wbits=31)
            try:
                raw = z.decompress(raw, MAX_VESSELS_BODY * 4)
            except zlib.error as e:
                return _json(400, {"error": f"bad gzip: {e}"})
            if z.unconsumed_tail:
                return _json(413, {"error": "too large"})
        layer = getattr(self.app, "vessels", None)
        if layer is None:
            return _json(404, {"error": "no vessels layer here"})
        return _json(200, layer.station_ingest(wire.loads(raw or b"{}")))

    def _logs(self, raw: bytes | None, headers, p: Principal) -> tuple[int, bytes, str]:
        """The station's journal, scrubbed (sizeup/cloud/logship.py): into CloudWatch (sizeup/cloud/cwlogs.py), in the
        authenticated station's stream."""
        sink = getattr(self.app, "station_logs", None)
        if sink is None:
            return _json(404, {"error": "no station logs here"})
        try:
            code, out = sink.ingest(raw, headers, station=lambda claimed: self._claim(p, claimed))
        except Refused:
            raise
        except Exception as e:  # noqa: BLE001 - never in the way of the station's link
            self.log(f"station logs: {type(e).__name__}")
            return _json(503, {"error": f"station logs: {type(e).__name__}"})
        return _json(code, out)

    def _stt_inputs(self, raw: bytes | None, headers, p: Principal | None = None) -> tuple[int, bytes, str]:
        """The station's STT inputs (sizeup/cloud/sttinput.py): each kept beside its clip. stored / refused (a bad one,
        never sent again: whatever went wrong with one item, the rest still go); a write the fence refused fails the
        whole post (503: the station sends it to the leader)."""
        if raw is None:
            return _json(413, {"error": "too large"})
        if (headers.get("Content-Encoding") or "").strip().lower() == "gzip":
            import zlib
            z = zlib.decompressobj(wbits=31)
            try:
                raw = z.decompress(raw, MAX_STT_JSON)
            except zlib.error as e:
                return _json(400, {"error": f"bad gzip: {e}"})
            if z.unconsumed_tail:
                return _json(413, {"error": "too large"})
        if len(raw or b"") > MAX_STT_JSON:
            return _json(413, {"error": "too large"})
        d = wire.loads(raw or b"{}")
        if not isinstance(d, dict) or not isinstance(d.get("items"), list):
            raise ValueError("{items: [...]}")
        sid = ""
        if p is not None:
            # (the station a payload names must be the one its token proves; its id keys the arrival delays, #677)
            sid = self._claim(p, d.get("station")) or p.id
        stored, refused = [], []
        try:
            for it in d["items"][:200]:
                n = it.get("n") if isinstance(it, dict) else None
                if not isinstance(n, int) or isinstance(n, bool):
                    continue
                fenced = fence_mod.refused()
                try:
                    ok = self.app.put_stt_input(it, station=sid)
                except Exception as e:  # noqa: BLE001 - one malformed item never fails the post (nor stalls the lane)
                    if isinstance(e, fence_mod.FencedWrite) or fence_mod.refused() != fenced:
                        raise
                    self.app._stt_say(f"hub: speech-to-text input refused: {type(e).__name__}")
                    ok = False
                (stored if ok else refused).append(n)
        finally:
            if stored:
                self.app.stt_stored()               # the waiters (read_stt_audio's wait_s): once per post
        return _json(200, {"ok": True, "stored": stored, "refused": refused})

    def _metrics(self, raw: bytes | None, headers, p: Principal) -> tuple[int, bytes, str]:
        """The station's signal metrics (sizeup/cloud/metrics.py): into metrics.sqlite under the authenticated id."""
        from sizeup.cloud.metricstore import MetricsError
        if raw is None:
            return _json(413, {"error": "too large"})
        if (headers.get("Content-Encoding") or "").strip().lower() == "gzip":
            import zlib
            z = zlib.decompressobj(wbits=31)
            try:
                raw = z.decompress(raw, MAX_METRICS_JSON)
            except zlib.error as e:
                return _json(400, {"error": f"bad gzip: {e}"})
            if z.unconsumed_tail:
                return _json(413, {"error": "too large"})
        if len(raw or b"") > MAX_METRICS_JSON:
            return _json(413, {"error": "too large"})
        store = getattr(self.app, "metric_store", None)
        if store is None:
            return _json(404, {"error": "no station metrics here"})
        try:
            d = wire.loads(raw or b"{}")
        except (ValueError, RecursionError, OverflowError) as e:
            # a batch that isn't one: 400, which the station drops (never sent again and again)
            return _json(400, {"error": f"bad JSON: {type(e).__name__}"})
        if not isinstance(d, dict):
            return _json(400, {"error": "a JSON object"})
        sid = self._claim(p, d.get("station")) or p.id
        try:
            return _json(200, store.ingest(sid, d.get("records") if "records" in d else []))
        except MetricsError as e:
            return _json(400, {"error": str(e)})
        except fence_mod.FencedWrite:
            raise                                  # not the leader: 503 + Retry-After, the station sends it again
        except Exception as e:  # noqa: BLE001 - never in the way of the station's link
            self.log(f"station metrics: not kept: {type(e).__name__}: {e}")
            return _json(503, {"error": f"station metrics: {type(e).__name__}"})

    def _retry(self, me: StationState, seq: int) -> bool:
        """A source_event failed to apply: True while it still has tries left (left unacked, the station sends it
        again), False once it has had SOURCE_RETRIES (then skipped, like any other bad event)."""
        ep, s, n = me._failed
        n = n + 1 if (ep, s) == (me.epoch, seq) else 1
        me._failed = (me.epoch, seq, n)
        return n < SOURCE_RETRIES

    @staticmethod
    def _batch_what(raw: bytes | None, d=None) -> str:
        """What a refused batch was, for the log: its events' seq range and count when it parses, else its byte count
        (never any of its content)."""
        evs = d.get("events") if isinstance(d, dict) else None
        if isinstance(evs, list):
            seqs = [e["seq"] for e in evs if isinstance(e, dict) and isinstance(e.get("seq"), int)
                    and not isinstance(e["seq"], bool)]
            rng = f"seq {min(seqs)}-{max(seqs)}, " if seqs else ""
            return f"{rng}{len(evs)} event(s)"
        return f"{len(raw)} bytes" if raw is not None else "body over the limit"

    def _refused_batch(self, code: int, reason: str, error: str, what: str = "", **extra) -> tuple[int, bytes, str]:
        """A batch of events refused as a whole: {error, reason, ...} (the station splits it to find the event:
        sizeup/cloud/station.py _rejected), in the log once per reason every REFUSAL_LOG_S."""
        now = time.time()
        if now - self._refused_said.get(("events", reason), 0.0) >= REFUSAL_LOG_S:
            self._refused_said[("events", reason)] = now
            self.log(f"hub: refused a batch of the station's events: {code} {reason}" + (f" ({what})" if what else ""))
        return _json(code, {"error": error, "reason": reason, **extra})

    def _events(self, raw: bytes | None, p: Principal | None = None,
                me: StationState | None = None) -> tuple[int, bytes, str]:
        """p, me: who sent it and its state, as in _state().

        -> 200 {ok, acked, applied, rejected?: [{i, seq, type, reason, error}]}: each event it couldn't parse
        ("malformed") or apply ("apply_failed") is skipped, never blocking the ones behind it, and listed (by its index
        in the batch and its seq), so the station keeps it (sizeup/cloud/outbox.py quarantine). A batch it can't read
        at all: 413 {reason: too_large, max_bytes} / 400 {reason: bad_json | bad_batch}. A station from before this
        ignores "rejected"; a hub from before this sends none (and a 400 without a reason: the station splits it).

        A station that took over from another one may hold what it heard while that one was the primary: acked, never
        applied, when it began while the other was still there (StationRegistry.primary_since), or when it is the second
        copy of one that the old one sent and that alerted already (HubApp.old_copy). Without a usable time it is
        applied: a new page missed is worse than an old one shown. 503 until its first state post says its clock,
        CLOCK_WAIT_S at most."""
        got = self._batch(raw, p)
        if isinstance(got[0], int):
            return got
        epoch, events, rejected = got
        me = me or self._state_of(p)             # (its own cursor; _ingest: one station's batch at a time, as ever)
        before, now = self.stations._before(me.id), time.time()
        if before is not None and events and me.last_state is None:
            me.unheard_since = me.unheard_since or now
            if now - me.unheard_since < CLOCK_WAIT_S:
                return _json(503, {"error": "the station's clock isn't known yet: send it again after a state post"})
        if events and self.failover.waits(me, now):
            return _json(503, {"error": "the station's clock isn't known yet: send it again after a state post"})
        skew, old = me.skew if me.skew_known else None, 0
        with self._ingest:
            self._epoch(me, epoch)
            n, kept = 0, self.failover.due(now) if self.failover.on() else 0
            if before is not None:
                before = self.stations.primary_sent(me.id, self._own_ids(events, before, skew, now))
            first, held = me.seq, False
            for seq, i, ev in sorted(events, key=lambda x: (x[0], x[1])):
                if seq <= me.seq:
                    # delivered before (the station retried): already applied. One it couldn't apply is listed again
                    # (the post that said so may have ended in a 503 later on, never reaching the station)
                    if (me.epoch, seq) in me._rejections:
                        rejected.append(dict(me._rejections[(me.epoch, seq)], i=i))
                    continue
                if before is not None and (t := began(ev, skew, now)) is not None and (
                        t < before["at"] or t < before["until"] + COPY_S and self._copy(me, ev, t - before["skew"])):
                    me.seq = seq
                    old += 1
                    continue
                one = self._one(me, p, seq, i, ev, skew, now, rejected)
                if one is None:
                    held = str(ev.get("type")) not in SOURCE_KINDS
                    break                      # not acked: the station sends it again
                n += one
                me.seq = seq
            if n or kept or held:
                self.app.sync()                # (before the cursor: what is acked is written)
            self._save_cursor(me)
            if old:
                me.old += old
                self.log(f"hub: station {me.id}: {old} event(s) from before it was the hub's station dropped "
                         f"({me.old} so far)")
            if n or kept or held:
                me.live.on_change()         # push the display now, not on its next second
            if held and me.seq == first:
                return self._not_noted()
            return _json(200, {"ok": True, "acked": me.seq, "applied": n, **({"rejected": rejected} if rejected else {})})

    @staticmethod
    def _not_noted() -> tuple[int, bytes, str]:
        """Its first event must come again: in a second or two, not at once."""
        return _json(503, {"error": "not noted yet: send it again"})

    def _one(self, me: StationState, p: Principal | None, seq: int, i: int, ev: dict, skew: float | None, now: float,
             rejected: list) -> int | None:
        """(_ingest held) One event of a batch: applied (1) or not (0), one it couldn't apply listed in `rejected`. None: to be
        sent again (a source_event; one that failover.py couldn't note). FencedWrite: neither it nor anything after it is acked."""
        n = 0
        kind = str(ev.get("type"))
        refused = fence_mod.refused()
        try:
            if not isinstance(ev.get("data") or {}, dict):
                raise BadEvent("data: a JSON object")
            audio = base64.b64decode(ev["audio"]) if ev.get("audio") else None
            data = ev.get("data") or {}
            if p is not None and p.id and isinstance(data, dict) and kind in ("traffic", "page_text"):
                # whose clip it is, on the clip (a pool job never goes back to the station it came from)
                data = {**data, "origin_station": p.id}
            if kind == "source_event":
                # a copy the station's quarantine sends again (its qid): applied only over an older snapshot
                # (on_event); said by the hub alone, never taken from the station's data
                data = {**data, "resent": isinstance(ev.get("qid"), int) and not isinstance(ev["qid"], bool)}
            if self.failover.on() and kind not in SOURCE_KINDS:
                n = self.failover.take(me, kind, data, audio, began(ev, skew, now), now)
            else:
                self.app.apply(kind, data, audio)
                n = 1
            self.compare(me, kind, data, audio)
        except NotNoted:
            return None                # not acked: the station sends it again
        except Exception as e:  # one bad event must not block the ones behind it
            if isinstance(e, fence_mod.FencedWrite) or fence_mod.refused() != refused:
                raise fence_mod.FencedWrite(f"not the leader: {kind} #{seq} not acked") from e
            me.errors += 1
            # an incident source's event: its text may quote the county's data, so the type only (#297)
            said = "" if kind in SOURCE_KINDS else f": {e}"
            me.last_error = f"{kind} #{seq}: {type(e).__name__}{said}"[:200]
            self.log(f"hub: could not apply {kind} #{seq}: {type(e).__name__}")
            if kind == "source_event" and not isinstance(e, SourceError) and self._retry(me, seq):
                return None            # not acked: the station sends it again (a malformed one is skipped)
            # malformed: never applies, whenever it is sent (the station doesn't keep sending it); else it may
            # once the hub is fixed
            bad = {"seq": seq, "type": kind[:40],
                   "reason": "malformed" if isinstance(e, (BadEvent, SourceError)) else "apply_failed",
                   "error": f"{type(e).__name__}{said}"[:200]}
            rejected.append(dict(bad, i=i))
            me._rejections[(me.epoch, seq)] = bad
            while len(me._rejections) > REJECTIONS_KEPT:
                me._rejections.popitem(last=False)
        if fence_mod.refused() != refused or not self.app._may_write_audio():
            # a write of this event was refused (the lease went, #501), even if something on the way caught
            # it, or the lease is gone now: neither it nor anything after it is acked (seq stays), the
            # station sends them again, to the leader
            raise fence_mod.FencedWrite(f"not the leader: {kind} #{seq} not acked")
        return n

    @staticmethod
    def _own_ids(events: list, before: dict, skew: float | None, now: float) -> list[str]:
        """The ids in a new primary's batch that a later event of its could be taken for a copy of."""
        return [str(ev["data"]["id"]) for _, _, ev in events
                if ev.get("type") in ("traffic", "alarm") and isinstance(ev.get("data"), dict)
                and ev["data"].get("id") and ((t := began(ev, skew, now)) is None
                                              or before["at"] <= t < before["until"] + 2 * COPY_S)]

    def _copy(self, me: StationState, ev: dict, start: float) -> bool:
        """A new primary's event is its copy of one that the old one sent and that alerted (start: on the old one's clock):
        dropped. One that says more than the old one's goes to that one's alarm (its alarm_key)."""
        d = ev.get("data")
        try:
            before = self.stations._before(me.id)
            got = self.app.old_copy(str(ev.get("type")), d, start, before) if before and isinstance(d, dict) else None
            if got is None:
                return False
            old, drop = got
            if drop:
                self.stations.primary_copy(me.id, old, str(d.get("id") or ""))
            else:
                ev["data"] = {**d, "alarm_key": old}
            return drop
        except Exception as e:  # noqa: BLE001 - not sure: applied
            self.log(f"hub: a copy not looked for: {type(e).__name__}")
            return False

    def _epoch(self, me: StationState, epoch: str) -> None:
        """(_ingest held) A batch of this epoch comes."""
        if epoch != me.epoch:
            if me.epoch:
                self.log(f"hub: the station's outbox is new (epoch {epoch}): counting its events from the start")
            me.epoch, me.seq = epoch, 0

    def _batch(self, raw: bytes | None, p: Principal | None) -> tuple:
        """A post's (epoch, [(seq, i, event)], the ones without a seq), or the refusal (its code first)."""
        if raw is None:
            return self._refused_batch(413, "too_large", f"too large ({MAX_EVENTS_BODY // 1024 // 1024} MB max): "
                                                         "send smaller batches", what=self._batch_what(None),
                                         max_bytes=MAX_EVENTS_BODY)
        try:
            d = wire.loads(raw or b"{}")
        except (ValueError, RecursionError) as e:
            return self._refused_batch(400, "bad_json", f"bad request: not JSON ({type(e).__name__})",
                                       what=self._batch_what(raw))
        if not isinstance(d, dict) or not isinstance(d.get("events"), list):
            return self._refused_batch(400, "bad_batch", "bad request: {epoch, events: [...]}",
                                       what=self._batch_what(raw, d))
        if p is not None:
            self._claim(p, d.get("station"))
        epoch = str(d.get("epoch") or "")[:40]
        rejected: list[dict] = []
        events: list[tuple[int, int, dict]] = []
        for i, ev in enumerate(d["events"]):
            seq = ev.get("seq") if isinstance(ev, dict) else None
            if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
                # can't be acked or skipped by its seq: listed by its index, never moving the cursor
                rejected.append({"i": i, "seq": seq if isinstance(seq, int) and not isinstance(seq, bool) else None,
                                 "type": str(ev.get("type"))[:40] if isinstance(ev, dict) else "",
                                 "reason": "malformed", "error": "an event needs a seq (an integer from 1)"})
                continue
            events.append((seq, i, ev))
        return epoch, events, rejected


SOURCE_KINDS = ("source_event", "source_health", "source_seen")   # an external incident source's (#297)
SOURCE_RETRIES = 3          # a source_event that fails to apply (not a malformed one) is retried this often, then skipped
REJECTIONS_KEPT = 200       # the events it couldn't apply, remembered to say so again on a retried post (Hub._events)


class BadEvent(ValueError):
    """A station event that can never apply (a bad id, data that isn't an object): "malformed" in the answer."""
AUDIO_UPLOAD_S = 5.0        # the audio uploader's round (#414): the clips the ingest couldn't store, then the migration
AUDIO_UPLOAD_ROWS = (20, 200)   # rows a round: in the day, off-peak
SWEEP_LEADER_S = 24 * 3600   # the audio orphan sweep: only once this task has held the lease this long (#414)
WRITERS_STOP_S = 3.0         # HubApp.stop(): the radio log and address history threads get this long, joined
STOP_LAYERS_S = 5.0          # HubApp.stop(): the threads' stops get this long, then speech-to-text and the final sync
                             # go ahead anyway (#546: the 30 s drain once ran out before the sync)


def _bounded(steps: list, wait_s: float, log: Callable[[str], None]) -> str:
    """Run each (name, stop) in turn on a thread of their own, waiting for them at most wait_s. "" when all are done,
    else the name of the one still running (it carries on, a daemon). One that raises is logged and the rest still run."""
    at = [""]

    def run() -> None:
        for name, fn in steps:
            at[0] = name
            try:
                fn()
            except Exception as e:  # noqa: BLE001 - never keeps the next one from stopping
                log(f"hub: stop: {name}: {type(e).__name__}: {e}")
        at[0] = ""

    th = threading.Thread(target=run, name="hub-stop", daemon=True)
    th.start()
    th.join(wait_s)
    return at[0] if th.is_alive() else ""


def _our_tg(t) -> int | None:
    """A transmission's talkgroup for its clip's row, None for another P25 system's (#409): see _where."""
    return None if sourcekeys.is_context(t.__dict__) else t.talkgroup


def _radio_ids(said) -> set[str]:
    return {x.strip() for x in str(said or "").split(",") if x.strip()}


def _where(d: dict) -> dict:
    """A transmission's channel and talkgroup, for its clip's retention (#414). Another P25 system's (#409): its
    channel only, never a "tg:<n>" of ours (the same number there is another talkgroup)."""
    tg = None if sourcekeys.is_context(d) else d.get("talkgroup")
    return {"channel": str(d.get("source") or ""), "talkgroup": tg if isinstance(tg, int) and not isinstance(tg, bool) else None}


def clip_lag(app, kind: str, d: dict, audio: bytes | None) -> None:
    """#986: the clip reached the hub (and, with its audio, is playable) this long after its air start, by source kind
    only (sizeup/perf.py ClipLag): the "lag 1h:" log line and Health's Hub CPU card. A function, not a method: a test
    may call HubApp.apply on a stand-in."""
    perf = getattr(app, "perf", None)
    if perf is None:
        return
    try:
        from sizeup.perf import air_start, lag_kind
        cid = str(d.get("id") or "")
        tg = d.get("talkgroup")
        lk = lag_kind(kind == "page", str(d.get("system") or ""), tg if isinstance(tg, int) else None,
                      (getattr(app, "_kind", None) or {}).get(str(d.get("source") or ""), ""), sourcekeys.is_context(d))
        perf.lag.event(cid, lk, air_start(cid, d.get("start")), d.get("end"), bool(audio))
    except Exception:  # noqa: BLE001 - a measurement, never in an event's way
        pass


def _short_why(why: str, worker: str = "") -> str:
    """A pool fallback's reason as a route says it: "went gaming", "no text in time (its lease ran out)"."""
    why = re.sub(r"^GPU worker \S+:?\s*", "", str(why or "")) if why.startswith("GPU worker ") else str(why or "")
    return why[:80]


class HubApp(SecondReading, App):
    """App with no radios: the station's events go through the same code (apply), the station's
    switches through jobs, and the state lives in SQLite (hubstore.py)."""

    @property
    def clip_origin(self) -> str:
        """The station the catch-up's clips come from: the one station this hub takes until multi-station (a clip handed
        over carries its own, origin_station; the catch-up per station's rows is #725, with multi-station)."""
        hub = getattr(self, "hub", None)
        reg = getattr(hub, "stations", None)
        try:
            return reg.primary_id() if reg is not None else ""
        except Exception:  # noqa: BLE001 - none known
            return ""

    def __init__(self, cfg, log: Callable[[str], None] = print, fence=None):
        self._catchup_refused_until = 0.0              # the station refused catch_up (an older build): not asked before
        self._aws_since: dict[str, float] = {}         # id -> when Amazon Transcribe got it (the sweep's clock)
        self._aws_asked: dict[str, float] = {}         # id -> when the station's whisper was asked instead
        self._bg_asked: dict[str, float] = {}          # id -> when its station's whisper was asked for background work
        self._bg_placed: OrderedDict = OrderedDict()   # clip id -> (at, station | gpu | aws | back): 1 h (#896)
        self._bg_lock = threading.Lock()
        self._aws_late_wait: set[str] = set()          # timed out, not a priority channel: AWS's late answer is the text
        self._unclear_tried: dict[str, float] = {}     # id -> when its unclear transcript went to another engine (once)
        self._unclear_lock = threading.Lock()
        self._second_init()                            # our pages' second reading (sizeup/cloud/secondread.py)
        self._unclear_station: set[str] = set()       # ids re-asked of the station's whisper: its result is no re-run's
        self._pending_seen: dict[str, float] = {}      # page id -> when the sweep first saw it waiting for whisper
        self._aws_was_ok: bool | None = None           # AWS could take audio at the last sweep (_aws_resend)
        self._stt_cond = threading.Condition()          # an STT input stored (read_stt_audio's wait_s)
        state = Path(cfg.cad_db).parent if cfg.cad_db else None
        self.mdb = MonitorDb(state / "hub.sqlite" if state else ":memory:")
        # audio.sqlite: under the hub's supervisor (sizeup/handoff.py) the standby follows it with cad and hub, so
        # on a takeover it is current and opened at once; retention keeps it small (_audio_retention, #251). With
        # SIZEUP_AUDIO_BUCKET (#414) it keeps the metadata only, the bytes in S3 (sizeup/audiostore.py), recent clips
        # cached on the task's disk; only the leader writes (may_write: the fence, set below once App has it)
        from sizeup import audiostore
        store = audiostore.from_env(log)
        cache = audiostore.DiskCache(state / "audio-cache") if store is not None and state else None
        self.audio = AudioDb(state / "audio.sqlite" if state else ":memory:", int(cfg.cloud_audio_max_mb * 1024 * 1024),
                             store=store, cache=cache, log=log)
        if store is not None:
            log(f"audio: bytes in {store.name}, metadata in audio.sqlite")
        app_mod._mark("hub databases")
        # Nothing that could open an SDR or start a program: no dongles, no trunk-recorder or its
        # capture dir, no voice server, and no captures/ (its JSON files and WAVs live in SQLite here).
        super().__init__(replace(cfg, clips_dir="", p25_dir="", p25_recorder="", sdrs=(), sdr_auto=False,
                                 shared_device="", dispatch_tts_python=""), fence=fence)
        self.receivers, self.modes = [], []
        self.audio.may_write = self._may_write_audio
        self.mdb.may_write = self._may_write_audio       # hub.sqlite too: a fenced task writes neither (#501)
        self.mdb.db.log = self.audio.db.log = log
        if self.fence is not None:
            self.mdb.db.on_refuse = self.audio.db.on_refuse = self.fence.check    # refused: the process stops (#501)
        self.audio.may_delete = self._may_delete_audio
        self.hub = Hub(self, cfg, log)
        tapout = self.cad.tapout = TapoutKeys(self.mdb, log=log)      # Tapout's post to the hub; Settings > Stations > Tapout
        self.tapout_api = TapoutApi(tapout, lambda: self.prealert, self._may_write_audio, log)
        if self.prealert is not None:
            self.prealert.hub_key, tapout.on_revoke = tapout.active_id, self.prealert.hub_forget
        # the GPU worker pool (#639, sizeup/sttpool.py): AWS-channel clips and the shed clips' catch-up go to a worker
        # first while one is ready, else the way they went before; off with no worker added (Settings > Station > STT
        # workers). Every transcript is kept as written (sizeup/sttruns.py), its latency per channel on Health.
        reg = self.hub.workers
        self.sttpool = sttpool.Pool(enabled=reg.enabled, log=log, allowed=lambda wid: (
            reg.stations_on(wid.removeprefix(STATION_PREFIX)) if wid.startswith(STATION_PREFIX) else reg.active(wid)),
            on=lambda: bool(reg.pool_settings()["on"]))
        # the engine selector (#875, sizeup/sttroute.py): each clip's way while its text is coming, and each engine's
        # live latency with the GPU workers' guard (#878)
        self.stt_routes = sttroute.Routes()
        self.stt_engines = sttroute.EngineBook(log=log, on_change=self._guard_keep)
        try:                                       # (the guard's state from before a restart: #878)
            self.stt_engines.restore(json.loads(self.mdb.get(GUARD_META, "") or "{}"))
        except (ValueError, TypeError, AttributeError) as e:
            log(f"stt guard: the kept state can't be read ({type(e).__name__}): none")
        # a station's whisper is a pool worker under its own station identity (#639 phase 2): no token more to issue,
        # rotate or revoke; revoking the station ends its worker too
        self.stt_api = WorkerApi(reg, self.sttpool, self._may_write_audio, log, station=self.hub.station_of,
                                 src_fast=self._station_stt_fast)
        # each channel's speech model on the GPU workers (sizeup/sttmodels.py): the catalog in this build's models.json,
        # the choices in Settings > Radios; the workers hear which models to run in their hello and state answers
        self.stt_choices = sttmodels.Choices(self.mdb)
        self.stt_choices.is_airband = lambda key: self._kind.get(key) == "airband"
        if not self.stt_choices.catalog:
            log("hub: no speech model catalog (deploy/stt-worker/models.json): every clip goes to the workers' own model")
        self.stt_api.stt_models = self._stt_models_word
        self.cad.stt_models = self.stt_choices
        self.stt_champion_hooks: list = []         # intel's listeners on a champion change (stt_champion_change)
        self.cad.stt_champion_change = self.stt_champion_change
        # champion and challenger (#869, sizeup/sttscore.py): a channel's service as its clips are tagged (the admins'
        # choice over its own), the boards for Settings, the promote with its evidence
        self.stt_choices.service_of = lambda key: sourcekeys.overridden(*self._key_service(key)[:2])
        self.cad.stt_challenges = self._challenge_boards
        self.cad.stt_shadows = self._shadow_boards                 # (#878: AWS channels' GPU candidates vs AWS)
        self.cad.stt_promote = self.stt_promote
        from sizeup.cloud.metricsbackup import S3Copies
        self.stt_runs = sttruns.Runs(state / "stt.sqlite" if state else ":memory:", may_write=self._may_write_audio,
                                     backup=S3Copies.from_env("stt") if state else None, exists=self._clips_logged,
                                     log=log)
        self.stt_latency = sttruns.LatencyBook()
        # the LLM lane (sizeup/cloud/infer.py): a worker's local model for the intel engine's JSON classifications; its own
        # queue, after the pre-alert clips, off unless a worker advertises an LLM. Prompts and answers never kept
        self.infer_lane = infer_mod.Lane(stt_busy=self.sttpool.holds_prealert, may_write=self._may_write_audio, log=log,
                                         enabled=lambda: bool(self.hub.workers.pool_settings()["on"]),
                                         llm_on=self.hub.workers.llm_on)
        self.stt_api.infer = self.infer_lane
        # (#869: a challenger never holds nor preempts the LLM's work: none while LLM work is held or queued, and any
        # LLM work queued takes the challengers' GPUs back at once)
        self.sttpool.llm_busy = self.infer_lane.llm_busy
        self.infer_lane.on_queued = lambda: self.sttpool.preempt_challengers("LLM work came")
        self.hub.workers.listeners.append(self.infer_lane.switched)     # (a switch holds at once, not a second later)
        self.cad.stt_workers = self.hub.workers        # Settings > Station > STT workers (sizeup/cad/api.py; admins)
        self.hub.workers.gpu_total = self._worker_gpu_total     # (#968: a worker's VRAM settings within its GPU's)
        self.cad.stt_workers_live = self._worker_live
        self.cad.stt_pool_forget = lambda wid: (self.sttpool.forget(wid, "revoked"), self.infer_lane.forget(wid))[0]
        # station health (GitHub #79): the alerts, the admins' Settings > Station > Health (#203), the push to the status topic in effect (Settings, else
        # [alerts] status_topic, else ntfy_topic: notify.Pushes; never Tapout's): App.pushes' STATUS kind (the same
        # Notifier as the emergency alarms when both kinds share a topic: one queue in order)
        from sizeup.notify import STATUS
        notifier = self.pushes.notifier(STATUS)
        self.health = self.hub.health_ = StationHealth(self.hub, cfg, self.mdb, notifier, log)
        # a dongle swapped for a new one (sizeup/radio/replace.py): the station's offers on the console, and the
        # optional auto-replace for Fire/EMS 15 and paging (sizeup/cloud/dongleswap.py; Settings, off by default)
        from sizeup.cloud.dongleswap import AutoReplace
        self.cad.dongle_swaps_source = lambda: (self.hub.sdr() or {}).get("replace") or []
        self.swaps = AutoReplace(self.hub, self.cad, notifier, log, public_url=cfg.cloud_public_url or "")
        # The incident sources (#297): paging is a tier only while the station is connected; Settings > Station > Health shows them.
        self.cad.sources.paging_ok = lambda: self.hub.connected() or self.hub.failover.paging_ok()
        self.cad.sources.trigger = self._sources_poll_now      # a pre-alert here: the station's adapters poll now
        self.health.sources = self.cad.sources.panel
        self.health.tapout = lambda **kw: self.prealert.health_alert(**kw) if self.prealert is not None else None
        # the intel engine's counters, a line per pack: in scope / considered (sizeup/intel/counters.py); first, a warning
        # row when intel pushes go nowhere (no intel topic of its own, or one refused: notify.Pushes.intel_health); then
        # the Listen links' self-test and cleanup (sizeup/intel/listen.py health()); and last, the local model behind the
        # police rules (sizeup/intel/backing.py): PC worker ok / rules only
        lk = lambda: getattr(self.cad.intel, "listen", None)      # noqa: E731
        bk = lambda: getattr(self.cad.intel, "backing", None)     # noqa: E731
        # (then the push sources' text read late, by cause: engine.late_row; the radio IDs heard in two towns:
        # engine.talker_row)

        def intel_rows():
            c = self.cad.intel.counts()
            return ([r for r in (self.pushes.intel_health(), lk() and lk().health()) if r] + c["packs"]
                    + [r for r in (c["late"], c.get("talkers")) if r]
                    + ([bk().health_row()] if bk() is not None else []))
        self.health.intel = intel_rows
        # MTA TrainTime or its fallback (#362); Tapout's phone pre-alert (not configured until an admin sets the topic)
        # and each aircraft source with the FAA registry (#542: last good read, failures and back-off on hover)
        self.health.feeds = lambda: [self.trains.feed_health()] + ([self.prealert.feed_health(), self.prealert.device_row()] if self.prealert is not None else []) \
            + (self.aircraft.feed_health() if getattr(self, "aircraft", None) is not None else [])
        # the hub's own error spikes (#285, sizeup/errwatch.py): the same status notifier; main() tees the log into it
        from sizeup import errwatch
        pub = (cfg.cloud_public_url or "").rstrip("/")
        self.error_watch = errwatch.ErrorWatch(notifier, settings=lambda: self.cad.settings.section(errwatch.SECTION), log=log,
                                               click=f"{pub}/cad#settings/platform/health/health" if pub else "", db=self.mdb,
                                               muted=lambda: self.health.muted("hub_errors"))
        # an alert kind muted in Settings > Platform > Alerts > Pushes (#340): shown on Health, not pushed
        from sizeup.cloud.health import MUTE_SECTION
        self.health.mutes = lambda: self.cad.settings.section(MUTE_SECTION)
        self.health.errors = self.error_watch
        # the camera DVR (#550): Health's Camera DVR lines (how many record, the cameras parked as dead upstream)
        self.health.dvr = lambda: self.roads.dvr.panel() if getattr(self.roads, "dvr", None) is not None else None
        # the replicas as the supervisor last verified them (sizeup/replicawatch.py): Health's Replicas row and alert
        if os.environ.get("LITESTREAM_BUCKET", "").strip():
            from sizeup import replicawatch
            rw_state = Path(os.environ.get("SIZEUP_RUN_DIR", "/tmp/sizeup-run")) / replicawatch.STATE_FILE
            self.health.replicas = lambda: replicawatch.read_state(rw_state)
        if not notifier.enabled:
            log("health: no push for station alerts (no status or alerts topic in effect): Settings > Platform > Health and log only")
        self.live = self.hub.live                      # main() sets on_change to push the display
        self.cad.live = lambda: self.hub.live.state()          # (the primary's, whichever station that is by then)
        self.cad.live_talkers = lambda channel: self.hub.live.heard(channel)
        if self.hub.relay is not None:                 # live audio from the key-up (#986): the push's live_audio
            self.hub.relay.service_of = self._live_service
            self.hub.relay.ours_of = self.cad.row_ours
            self.cad.live_audio = self.hub.relay.state
            self.cad.live_relay = self.hub.relay                  # the app's listens (#564)
        # the Radio page's source tree (#415): the station's talkgroups and systems, as its state says them
        self.cad.source_rows = lambda: self.hub.talkgroups or []
        self.cad.rows_reported = lambda: self.hub.talkgroups_reported     # saved rows (#1248) start no re-tag
        # Our calls: another system's talkgroups with Main on, as the station's rows say (the county's Main is main_tg)
        self.cad.ours_others = lambda: sorted(
            (str(r["system"]), int(r["tg"])) for r in (self.hub.talkgroups or []) if isinstance(r, dict) and r.get("ours")
            and r.get("tier_set") and r.get("system") and r.get("system") != sourcekeys.COUNTY and isinstance(r.get("tg"), int))
        self.cad.source_systems = lambda: {self.tg.county: "County", **{
            str(x.get("name")): str(x.get("label") or x.get("name")) for x in (_part(self.hub.status, "p25_systems", list) or [])
            if isinstance(x, dict) and x.get("name")}}
        self.paging_state = lambda: self.hub.live.paging_state()     # the station's page going out now
        self.cad.remote_voice = self.hub.render_voice
        self.cad.audio_blobs = self.audio
        # the app's recordings (#564): a store that can't be read now is an error, never "no such clip"
        self.cad.clip_audio = lambda cid: ((self.audio.get(cid, strict=True) or self._incident_clip(cid))
                                           if self.has_clip(cid) else None)
        self.cad.station_here = self.hub.connected
        self.cad.second_owed = self.second_owed       # (a new page card's alert may wait for it: push/sources.py)
        self.cad.station_report = lambda: self.hub.status           # how each channel can be heard (#1394)
        self.cad.station_skew = lambda: self.hub.skew
        # a page from while the station was cut off (#1594)
        self.cad.heard_cut_off = lambda heard, now: self.hub.failover.cut_off(heard, now)
        self.cad.audio_keep_days = cfg.audio_keep_hours / 24          # Settings > Platform > Storage > Audio retention (#414)
        self.cad.audio_event_days = cfg.audio_keep_event_days
        self.cad.preview_blob_keep_s = cfg.audio_keep_hours * 3600     # unused dispatch previews: as long as the clips
        self.cad.comms.audio_default_days = cfg.audio_keep_hours / 24     # transcripts never before their audio (#414)
        if getattr(self, "attachments", None) is not None:
            # the incident's copy: a clip whose bytes can't be read from the store now raises (tried again later),
            # never taken for "no audio kept" (sizeup/attachments.py _copy_radio, #414)
            self.attachments.audio = lambda tid: self.audio.get(tid, strict=True) if CLIP_ID.fullmatch(tid) else None

            def drop(tids: list[str]) -> tuple[list[str], int]:    # (with each clip's speech-to-text input beside it)
                had = [t for t in tids if self.audio.has(t)]
                left = self.audio.delete_clips([x for t in tids for x in (t, t + STT_SRC)])[1]
                return [t for t in had if not self.audio.has(t)], left
            self.attachments.drop_audio = drop
        if store is not None and cfg.audio_keep_event_days == 0:
            log("audio: [storage] audio_keep_event_days = 0 (forever): in S3 the bucket's lifecycle still deletes clips "
                f"after {audiostore.HARD_MAX_DAYS} days (an incident's copy is kept until an admin deletes it)")
        self.cad.cloud = self.hub.cad_cloud
        app_mod._mark("hub")
        for d in self.mdb.load(self.store):
            self.pages.append(page_from_dict(d))
        app_mod._mark("hub rows")
        self._rematch_pages()                          # pairs named since they were heard (#80)
        for p in list(self.pages):                     # pages from before #64: rows in Radio too
            self._page_to_cad(p, replace=False)
        app_mod._mark("hub pages")
        self._clean_hub(audio=False)                   # (the audio's retention: the janitor's first pass, JANITOR_FIRST_S on)
        app_mod._mark("hub clean")
        # where the hub's CPU goes (#425, sizeup/perf.py): by thread, always on; a profile on demand; a log line an hour
        from sizeup.perf import Perf
        self.perf = Perf(log=log)
        self.perf.live_src = getattr(self.hub, "relay", None)       # the live-audio relay's counters (#1027)
        self._perf_sizes()
        # the station's logs into CloudWatch, and Settings > Station > Logs (sizeup/cloud/cwlogs.py): no AWS call until
        # the station sends a batch or an admin opens Logs; "not configured" until sizeup-aws step 25 has run
        from sizeup.cloud.cwlogs import SECTION as LOGS_SECTION, StationLogs
        from sizeup import logscrub, procenv
        procenv.register_secrets()                      # the hub's own secrets in its environment: never in a log row
        logscrub.secret(self.hub.status_token)
        self.station_logs = StationLogs(settings=lambda: self.cad.settings.section(LOGS_SECTION),
                                        station_status=lambda: self.hub.status, log=log)
        self.cad.station_logs = self.station_logs
        # the GPU workers' own logs (POST /api/station/stt/logs) into /sizeup/stt-worker: the same retention setting;
        # "not shipped: permission" on Health until the task role may write the group (deploy/stt-worker/README.md)
        from sizeup.cloud.cwlogs import WorkerLogs
        self.worker_logs = WorkerLogs(settings=lambda: self.cad.settings.section(LOGS_SECTION), log=log)
        self.stt_api.logs = self.worker_logs
        self.cad.stations = self.hub.stations          # Settings > Station > Stations (sizeup/cad/api.py; admins)
        self.cad.stations_live = lambda sid: self.hub.stations_view().get(sid) or {}     # ... each station's row (#1069)
        self.station_logs.on_lines = self.hub.view.log_lines    # ... its error lines in the last hour
        # the station's signal metrics (sizeup/cloud/metricstore.py): metrics.sqlite, its own file (not in Litestream:
        # copies in the backups bucket, sizeup/cloud/metricsbackup.py), opened at the first post; GET /api/cad/metrics
        from sizeup.cloud.metricsbackup import S3Copies
        from sizeup.cloud.metricstore import MetricStore
        self.metric_store = MetricStore(state / "metrics.sqlite" if state else ":memory:", may_write=self._may_write_audio,
                                        log=log, audit=self._metrics_audit, backup=S3Copies.from_env() if state else None)
        self.cad.station_metrics = self.metric_store
        # a revoked, deleted or unknown station's rows left out wherever they are read: the paging guard's "exactly one
        # station reports it", the suggestions, sparks, shifts, the STT arrival stats, the Signal graphs' station list
        self.metric_store.ignored = self.hub.stations.metrics_ignored
        self.health.metrics = self.metric_store.health     # Settings > Station > Health: a warning if copies stall
        # #606: the suggested squelch, Health's sparks (GET /api/cad/metrics?view=) and the shift warnings (Health hints)
        from sizeup.cloud.metricsinsight import SECTION as SIGNAL_SECTION, Insight
        self.metric_insight = Insight(self.metric_store, section=lambda: self.cad.settings.section(SIGNAL_SECTION), log=log)
        self.cad.station_metrics_insight = self.metric_insight
        self.health.shifts = self.metric_insight.hints
        # #677: each STT input's arrival after its event (sizeup/cloud/sttarrival.py): into the metrics store, on Health
        from sizeup.cloud.sttarrival import Arrival
        self.stt_arrival = Arrival()
        self._stt_arrival_cache = None
        self.health.stt_arrival = self.stt_arrival_stats
        self._renaming = threading.Lock()                  # apply_station_renames: one at a time
        self._forgetting = threading.Lock()                # forget_station_metrics: one at a time
        app_mod._mark("hub logs + metrics")

    def _perf_sizes(self) -> None:
        """How many things the main in-memory lists and caches hold (#425: a len() each, read once a minute), so
        what grows with uptime shows next to the CPU. A name that is gone is simply not listed."""
        def size(obj, attr: str):
            return lambda: len(v) if (v := getattr(obj, attr, None)) is not None else None

        dvr = getattr(self.roads, "dvr", None)
        for name, obj, attr in (
                ("pages", self, "pages"), ("monitor_incidents", self.store, "incidents"), ("monitor_traffic", self.store, "loose"),
                ("hubdb_written", self.mdb, "_written"),
                ("aws_waiting", self, "_aws_since"), ("camera_images", self.roads, "_images"),
                ("camera_segments", self.roads, "_segments"), ("camera_streams", self.roads, "_streams"),
                ("camera_health", self.roads, "_health"), ("dvr_cameras", dvr, "_cams"), ("gis_layers", self.gis, "_bytes"),
                ("radar_tiles", self.weather, "_tiles"), ("trains", self.trains, "_gtfs_pos"),
                ("aircraft", self.aircraft, "phases")):
            if obj is not None:
                self.perf.gauge(name, size(obj, attr))
        self.perf.gauge("station_jobs", lambda: sum(len(m.jobs._jobs) for m in self.hub.taken()))
        # context clips the station's whisper shed (#300, radio-intel PR 3): lost recall that would otherwise look quiet
        self.perf.gauge("stt_shed_context", lambda: q.get("shed_context") if isinstance(
            q := (_part(self.hub.status, "health") or {}).get("stt_queue"), dict) else None)
        # ... and caught up later (sizeup/sttcatchup.py): the backlog waiting, and caught up in the last 24 h
        self.perf.gauge("stt_catchup_waiting", lambda: self.catchup.stats().get("waiting"))
        self.perf.gauge("stt_caught_up_24h", lambda: self.catchup.stats().get("caught_24h"))
        self.perf.gauge("dvr_segments", lambda: sum(len(c.get("segs") or ()) for c in list(getattr(dvr, "_cams", {}).values()))
                        if dvr is not None else None)

    # -- the station's events ----------------------------------------------------------------------

    def renamed(self, kind: str, d: dict) -> dict:
        """#275: a station whose config isn't renamed yet (its update is deferred once) sends the old name: its
        transmissions are the renamed channel's here (airband, the pre-alerts, AWS); the id stays the station's."""
        if kind in ("traffic", "alarm") and d.get("source") in RENAMED and d["source"] not in self._kind \
                and RENAMED[d["source"]] in self._kind:
            return {**d, "source": RENAMED[d["source"]]}
        return d

    def apply(self, kind: str, d: dict, audio: bytes | None) -> None:
        d = self.renamed(kind, d)
        if kind in ("page", "traffic"):
            self.traffic_at = time.monotonic()       # the memory watchdog's quiet moment (sizeup/cloud/memwatch.py)
            (self._apply_page if kind == "page" else self._apply_traffic)(d, audio)
            arrival = getattr(self, "stt_arrival", None)
            if arrival is not None:                  # (#677: its STT input's arrival is measured from now)
                arrival.event(str(d.get("id") or ""))
        elif kind == "page_text":
            self._apply_page_text(d)
        elif kind == "retext":
            pid = self._id(d)
            if self._second_late_first(pid, str(d.get("text") or ""), str(d.get("model") or ""),
                                       str(d.get("status") or "done"), d.get("confidence")):
                return
            with self._lock:
                page = next((p for p in self.pages if p.id == pid), None)
            if page is not None and getattr(page, "stt", "") == "aws" and (
                    page.status == "pending" or getattr(page, "flagged", False)):
                # the station's whisper standing in for Amazon Transcribe: the page is read now
                page.raw, page.confidence = str(d.get("text") or ""), d.get("confidence")
                page.status, page.model = str(d.get("status") or "done"), str(d.get("model") or "")  # type: ignore[attr-defined]
                page.stt, page.flagged = "", False  # type: ignore[attr-defined]
                page.vocab_v = str(d.get("vocab_v") or "")[:80]  # type: ignore[attr-defined]
                self._transcribed(page)
                self._stt_ran(pid, "station-whisper", page.model, page.raw, page.status, page.confidence, item=page)
                return
            if d.get("fill") is True:                 # (#927) the text of a transmission that came at its close
                return self._apply_fill(pid, d)
            alt = d.get("alt") if isinstance(d.get("alt"), dict) else None
            # (standing in for AWS: the text of record; else a person's re-run, or the catch-up's)
            role = "catchup" if d.get("catchup") else "text" if pid in self._aws_asked or \
                self._bg_asked.pop(pid, None) is not None else "rerun"
            self._prompt_time(pid, d)               # (#727: whisper's prompt had the clip's own time)
            self._retext(pid, str(d.get("text") or ""), str(d.get("status") or "done"),
                         d.get("confidence"), str(d.get("model") or ""), alt=alt,
                         quiet=bool(d.get("catchup")),      # (a shed clip caught up: old words, nothing alerts)
                         vocab_v=str(d.get("vocab_v") or "")[:80],
                         late=bool(d.get("late")))          # (#747: a call from while the station was down: the same)
            if str(d.get("status") or "done") in ("done", "no_speech"):     # the station's whisper's text (#639)
                self._stt_ran(pid, self._engine_of(d), str(d.get("model") or ""), str(d.get("text") or ""),
                              str(d.get("status") or "done"), d.get("confidence"), role=role,
                              vocab_v=str(d.get("vocab_v") or "")[:80])
        elif kind == "rerun":                         # a re-run on the station is over (changed, same or failed)
            with self._unclear_lock:
                asked = self._id(d) in self._unclear_station
                self._unclear_station.discard(self._id(d))
            if not asked:                             # (an unclear clip re-asked by the hub: nobody's re-run)
                self._rerun_finish(self._id(d), str(d.get("result") or "")[:200], str(d.get("model") or "")[:80])
        elif kind == "alt_text":                      # "both" re-run: the station's whisper text, to compare
            if self._second_station_text(self._id(d), str(d.get("text") or ""), str(d.get("model") or "")[:80]):
                return
            self._set_alt(self._id(d), str(d.get("text") or ""), str(d.get("model") or "")[:80])
        elif kind == "alarm":                         # the P25 emergency button, ahead of its transcript (#128)
            self._apply_alarm(d, audio)
        elif kind in SOURCE_KINDS:                     # an external incident source on the station (#297)
            self.apply_source(kind, d)
        elif kind == "heard":
            if d.get("system") in ("mdc", "p25", "fleetsync", "mrrs"):     # (MRRS: heard rows, never a rig)
                self.radios.heard(d["system"], str(d.get("radio_id") or ""), str(d.get("alias") or ""), d.get("at"),
                                  str(d.get("channel") or ""))
        elif kind == "activity":                      # key-ups on an encrypted talkgroup (#409): counted, never rows
            self.cad.comms.activity(str(d.get("source") or ""), int(d.get("minute") or 0), int(d.get("calls") or 0),
                                    [str(x)[:12] for x in (d.get("radios") or [])][:40])
        else:
            self.hub.log(f"hub: ignoring event type {kind!r} (a newer station?)")
        if kind in ("page", "traffic", "alarm"):
            clip_lag(self, kind, d, audio)

    @staticmethod
    def _id(d: dict) -> str:
        cid = str(d.get("id") or "")
        if not CLIP_ID.fullmatch(cid) or ".." in cid:
            raise BadEvent(f"bad id {cid[:40]!r}")
        return cid

    def old_copy(self, kind: str, d: dict, start: float, before: dict) -> tuple[str, bool] | None:
        """A new primary's event (start: on the old one's clock) is its copy of one the OLD one sent: (that one's id, drop
        it). Only when that is sure, as a repeat is better than a loss: the same channel and moment, never an id the new
        one sent (before: StationRegistry._before), one copy for each. None: apply it as it is.
        A button or a transmission: from the same known radio, and the old one's raised an alarm before the Delete.
        Dropped when that alarm has all it says; else (False) its button or words go to that alarm.
        Never a page: the old one may have misread it, and a second copy joins the first one's call."""
        cid, sent, copies = str(d.get("id") or ""), set(before.get("sent") or []), before.get("copies") or {}
        ids = {cid, str(d.get("alarm_key") or cid)}

        def olds(oid: str) -> bool:
            return oid not in sent and oid not in ids and copies.get(oid, cid) in ids

        radios = _radio_ids(d.get("radio_id"))
        if kind not in ("traffic", "alarm") or not radios:
            return None
        src, db = str(d.get("source") or ""), self.cad.store
        if any(db.one("SELECT 1 AS x FROM alarms WHERE traffic_id = ?", (i,)) for i in ids):
            return None                                  # (it has its own alarm here)
        near = [a for a in db.q("SELECT * FROM alarms WHERE channel = ? AND talkgroup IS ? AND ABS(at - ?) <= ? AND "
                                "created_at <= ?", (RENAMED.get(src, src), d.get("talkgroup"), start, COPY_S,
                                                    before["deleted"]))
                if olds(a["traffic_id"]) and _radio_ids(a["radio_id"]) == radios
                and start < max(a["end"] or 0.0, a["at"] + 0.5)]       # (one radio's two transmissions never overlap)
        if not near:
            return None
        a = min(near, key=lambda a: abs(a["at"] - start))
        button = bool(d.get("emergency", kind == "alarm"))
        drop = bool(a["emergency"]) or not button
        if kind == "traffic" and drop:
            row = db.one("SELECT text, end FROM radio_traffic WHERE id = ?", (a["traffic_id"],))
            text = str(d.get("text") or "")
            words = alarms.find(text, self.cad.alarms.config()["keywords"])[0]
            length = float(d.get("end") or 0) - float(d.get("start") or 0)
            drop = (row is not None and bool((row["text"] or "").strip()) and (bool(text) or d.get("status") == "no_speech")
                    and row["end"] - a["at"] >= length - COPY_S
                    and set(words) <= set(json.loads(a["keywords"] or "[]")))
        return (a["traffic_id"], drop) if drop or a["clear_at"] is None else None

    def _apply_page(self, d: dict, audio: bytes | None) -> None:
        pid = self._id(d)
        with self._lock:
            have = next((p for p in self.pages if p.id == pid), None)
        if have is not None:
            # here before (its page_text came first: the page event was late, or sent again from the station's
            # quarantine): its clip, if it has none yet, and its row in Radio again (with play)
            if audio and not self.audio.has(pid):
                self.audio.put(pid, audio, "clip", at=have.end, channel=have.label)
                self._page_to_cad(have)
            return
        page = page_from_dict(d)
        if audio:
            self.audio.put(pid, audio, "clip", at=page.end, channel=page.label)
        heard = self._page_heard(page)
        if heard and getattr(page, "stt", "") == "aws":      # the station skipped whisper: Amazon Transcribe here
            self._aws_from_clip(page, audio, page.label)
        if heard:                                            # ... and, ours, the other engine beside it
            self._second_ask(page)

    def _apply_page_text(self, d: dict) -> None:
        pid = self._id(d)
        if self._second_late_first(pid, str(d.get("raw") or ""), str(d.get("model") or ""),
                                   str(d.get("status") or "done"), d.get("confidence")):
            return
        with self._lock:
            page = next((p for p in self.pages if p.id == pid), None)
        if page is None:                              # its "page" never came: take this one as it
            page = page_from_dict(d)
            with self._lock:
                self.pages.appendleft(page)
        elif (page.status != "pending" and not getattr(page, "flagged", False)) or getattr(page, "stt", "") in ("aws", "pool"):
            return                                    # applied before (or Amazon Transcribe or the pool reads it here)
        if str(d.get("stt") or "") == "pool" and not d.get("raw"):     # the station handed it to the pool (its restart)
            return self._pool_clip(page, page.label, self.audio.get(pid), "urgent")
        page.flagged = False  # type: ignore[attr-defined]   (flagged by the sweep: its text came after all)
        page.raw, page.confidence = str(d.get("raw") or ""), d.get("confidence")
        page.status, page.model = str(d.get("status") or "done"), str(d.get("model") or "")  # type: ignore[attr-defined]
        page.vocab_v = str(d.get("vocab_v") or "")[:80]  # type: ignore[attr-defined]
        self._transcribed(page)
        if page.status in LANDED:                        # the station's whisper's text (#639)
            self._stt_ran(pid, "station-whisper", page.model, page.raw, page.status, page.confidence, item=page)
        if str(d.get("stt") or "") == "both" and page.status in LANDED:
            self._aws_from_clip(page, self.audio.get(pid), page.label, both=True)

    def better_clip(self, cid: str, audio: bytes) -> None:
        """Another station's better recording of a page or transmission that is here already, in place of its own."""
        rows = self.audio._read("SELECT kind, note, at, channel, talkgroup FROM audio WHERE id = ?", (cid,))
        kind, note, at, channel, tg = rows[0] if rows else ("clip", "", time.time(), "", None)
        self.audio.put(cid, audio, kind, note, at=at, channel=channel or "", talkgroup=tg)

    def page_words(self, d: dict, got, last: bool = False) -> bool:
        """A page's words by choice.py's word (got: its Decision): its own station's, or another's copy's, which may come when
        the page has some already: added to them (got.more: of another part of it), or in their place when that copy is
        clearly longer. While the hub's own speech-to-text has the page they wait for that (False); last: no longer."""
        pid = self._id(d)
        with self._lock:
            page = next((p for p in self.pages if p.id == pid), None)
        words = str(d.get("raw") or "").strip()
        if page is not None and page.status == "pending" and getattr(page, "stt", "") in ("aws", "pool") and not last:
            return False
        if page is None or page.status == "pending" and getattr(page, "stt", "") not in ("aws", "pool") \
                or getattr(page, "flagged", False):
            self._apply_page_text(d)
            return True
        had = (page.raw or "").strip()
        longer = float(d.get("end") or 0.0) - float(d.get("start") or 0.0) - (page.end - page.start)
        if not words or words == had or had and not got.more and longer <= PART_S:
            return True                               # (read here: choice.py knows the stations' words only)
        if got.audio and not got.more:
            self.better_clip(pid, got.audio)
        status, model, conf = str(d.get("status") or "done"), str(d.get("model") or ""), d.get("confidence")
        vocab_v = str(d.get("vocab_v") or "")[:80]
        if not had:                                   # (nobody was heard talking in the copy that is here)
            page.raw, page.confidence, page.status, page.model = words, conf, status, model  # type: ignore[attr-defined]
            page.stt, page.vocab_v = "", vocab_v  # type: ignore[attr-defined]
            self._transcribed(page)
        else:
            if got.more:
                first = isinstance(d.get("start"), (int, float)) and d["start"] < page.start - 1.0
                words = f"{words} {had}" if first else f"{had} {words}"
            self._retext(pid, words, status, conf, model, why="another station's copy", vocab_v=vocab_v)
        if page.status in LANDED:
            self._stt_ran(pid, "station-whisper", model, str(d.get("raw") or ""), status, conf, item=page)
        return True

    def _shown_traffic(self, item) -> Traffic | None:
        """(#931 x #954) The transmission already on the timeline under this one's id: the row in memory (its row shown
        at its close, or by an earlier step of its route), or the item itself when it was read back from the radio log
        (log_only: a row no longer in memory, #927's fill by id). None: not shown yet."""
        if not isinstance(item, Traffic):
            return None
        if getattr(item, "log_only", False):
            return item
        return next((t for t in list(self.store.loose) + [t for i in self.store.incidents for t in i.traffic]
                     if t.id == item.id), None)

    def _late_fill(self, end) -> bool:
        """(#927) Words this long after air (LATE_FILL_S): their alarm is labelled late, and past the alarms' age a
        notice, never pushed (sizeup/cad/alarms.py)."""
        clip_end = self._hub_time(end)
        return clip_end is not None and time.time() - clip_end > LATE_FILL_S

    def _retext(self, cid: str, text: str, status: str, confidence, model: str, *a, **kw) -> bool:
        """App._retext, and the first words of a transmission whatever engine wrote them (the station's fill, the
        pool's, AWS's): labelled late when they came long after air (_late_fill), in one place. A transmission no longer
        in memory (#927: its row in the radio log only) still reaches the alarms and ATC with its new words, rebuilt
        from its row, as one in memory does."""
        quiet = bool(kw.get("quiet"))
        t = next((x for x in list(self.store.loose) + [x for i in self.store.incidents for x in i.traffic]
                  if x.id == cid), None)
        before = None
        if t is None:
            before = self.cad.store.one("SELECT text, status, end, model FROM radio_traffic WHERE id = ?", (cid,))
        mine = t is not None and "late_fill" not in t.__dict__ and not str(t.text or "").strip()
        if mine:                                  # (its first words: late when long after air)
            t.late_fill = self._late_fill(t.end)  # type: ignore[attr-defined]
        try:
            changed = super()._retext(cid, text, status, confidence, model, *a, **kw)
        finally:
            if mine:
                t.__dict__.pop("late_fill", None)
        if before is not None:
            row = self.cad.store.one("SELECT * FROM radio_traffic WHERE id = ?", (cid,)) or {}
            new = str(row.get("text") or "")
            words = new or (str(row.get("unclear_text") or "") if row.get("status") == stt_quality.UNCLEAR else "")
            if words and (new != str(before.get("text") or "") or not new):
                late = bool(kw.get("late"))
                tr = self._traffic_of_row(row)
                tr.late = late                                    # type: ignore[attr-defined]
                first = not str(before.get("text") or "").strip()
                tr.late_fill = first and self._late_fill(row.get("end"))      # type: ignore[attr-defined]
                if quiet:                                 # (#1697: the catch-up's: an alarm phrase only)
                    self._alarm_quiet(tr, words, model, (str(before.get("text") or ""), str(before.get("model") or "")))
                else:
                    self._alarm(tr, words, model, replaced=bool(new))
                if not late and new and not quiet:
                    self._atc(tr, new)
        return changed

    @staticmethod
    def _log_item(item) -> dict:
        """A pool job's extra for a transmission no longer in memory (log_only): the job keeps it, so its fallback still
        finds it by its id (the text itself goes to the radio log's row by id)."""
        return {"item": item} if getattr(item, "log_only", False) else {}

    def _job_item(self, job):
        """A pool job's transmission: the row in memory, else the one it was routed with from the radio log."""
        return self._find(job.id)[0] or job.extra.get("item")

    def _transcribed(self, item) -> None:
        """A row on the timeline once, whatever way its clip goes (#931 x #954): a transmission already shown (a re-route:
        Auto · normal's GPU -> stations -> AWS, a pool hand-over of a row shown at its close, the pool refusing it after
        all) is updated in place: its engine (status, model) on the same row, or its words as a retext; the traffic
        event, the CAD's row, the alarm and ATC hooks never run a second time for it."""
        have = self._shown_traffic(item)
        if have is None:
            super()._transcribed(item)
            if getattr(item, "second", None):             # (a page: its first reading is on it)
                self._second_first(item)
            return
        item.__dict__.pop("transcript_pending", None)
        if have is not item:                      # (another object for the same id: the shown one takes its engine)
            for k in ("status", "model", "stt", "raw", "confidence"):
                if k in item.__dict__:
                    setattr(have, k, item.__dict__[k])
        words = str(getattr(item, "raw", "") or getattr(item, "text", "") or "")
        if words or item.status not in ("pending", "remote"):
            alt = ({"text": str(getattr(item, "alt_text", "") or ""), "model": str(getattr(item, "alt_model", "") or "")}
                   if getattr(item, "alt_text", None) is not None else None)
            self._retext(item.id, words, item.status, getattr(item, "confidence", None),
                         str(getattr(item, "model", "") or ""), alt=alt, why="speech-to-text",
                         vocab_v=str(getattr(item, "vocab_v", "") or "")[:80])
        else:
            self._stt_row(item.id, item.status, str(getattr(item, "model", "") or ""))

    def _traffic_of(self, d: dict) -> Traffic:
        """The station's transmission as sent, its rig from the hub's radio registry (edited here)."""
        t = Traffic.from_dict({k: v for k, v in d.items() if EXTRA.fullmatch(str(k))})
        ids = [x.strip() for x in (t.radio_id or "").split(",") if x.strip()]
        pairs = d.get("pairs")
        system = str(getattr(t, "system", "") or "")
        if system:                                     # another P25 system's radio IDs (#409): never one of our rigs,
            t.rig = ""                                 # its talkers named from the registry here (an admin's MRRS names)
            if system in OTHER_P25:
                if isinstance(pairs, list):
                    got = [(str(p[0]), str(p[1])) for p in pairs if isinstance(p, list) and len(p) == 2]
                    t.unit = self.radios.talkers(system, got, t.unit)
                elif len(ids) == 1 and self.radios.name(system, ids[0]):     # a station from before it sent pairs
                    t.unit = self.radios.name(system, ids[0])
        elif t.talkgroup is None:
            t.rig = self.radios.rig_mdc(ids)
        elif isinstance(pairs, list):
            t.rig = self.radios.rig_p25([(str(p[0]), str(p[1])) for p in pairs if isinstance(p, list) and len(p) == 2])
        else:
            t.rig = self.radios.rig_for_names(t.unit, False)[0]
        return t

    def _apply_alarm(self, d: dict, audio: bytes | None) -> None:
        """The station flagged an emergency at the end of the call: the alarm now (and its clip, for Replay);
        the "traffic" event with the transcript follows and updates it."""
        tid = self._id(d)
        if audio and not self.audio.has(tid):
            self.audio.put(tid, audio, "clip", at=float(d.get("end") or time.time()), **_where(d))
        t = self._traffic_of(d)
        t.text = ""
        # the event's own flag (every station sends "emergency": true with an alarm; one without it is taken as one)
        t.emergency = bool(d.get("emergency", True))  # type: ignore[attr-defined]
        self._alarm(t, "")

    def _apply_traffic(self, d: dict, audio: bytes | None) -> None:
        tid = self._id(d)
        if any(t.id == tid for t in list(self.store.loose) + [t for i in self.store.incidents for t in i.traffic]):
            return
        if d.get("transcript_pending") == "station":
            r = self.cad.store.one("SELECT status, text FROM radio_traffic WHERE id = ?", (tid,))
            if r is not None:   # (#927) sent again after it left memory (1000 newer rows): the log has it, filled or not
                if r["status"] in ("pending", "remote") and not (r["text"] or "").strip():
                    self.mdb.wait_add(tid, time.time(), self.hub.boot_id)   # (a takeover: hub.sqlite behind cad.sqlite)
                return
        if audio:
            self.audio.put(tid, audio, "clip", at=float(d.get("end") or time.time()), **_where(d))
        # with the station's extras (raw, confidence, model, attach, pairs, ...): plain names only
        t = self._traffic_of(d)
        key = traffic_key(t)
        if d.get("transcript_pending") == "aws":            # the station skipped whisper: Amazon Transcribe here
            return self._aws_from_clip(t, audio, key)
        if d.get("transcript_pending") == "pool":           # a station handed it to the pool (#639 phase 2)
            return self._pool_clip(t, key, audio, d.get("stt_class"))
        if d.get("transcript_pending") == "station":        # (#927) at its close: the station's whisper has it
            t.__dict__.pop("transcript_pending", None)
            t.status = "pending"
            self.mdb.wait_add(tid, time.time(), self.hub.boot_id)    # (durable: the sweep and a fill after a restart)
            self._transcribed(t)                             # (on the timeline now; the "retext" with fill fills it)
            early = self.mdb.early_take(tid)
            if early is not None:                            # its fill came first (this event was held back): now
                self.hub.log(f"hub: {tid}: its text had come before it: applied now")
                self._apply_fill(tid, early)
            return
        self._transcribed(t)
        if t.status in LANDED:                                 # the station's whisper's text, as it came (#639)
            self._stt_ran(t.id, "station-whisper", str(getattr(t, "model", "") or ""), t.text, t.status,
                          getattr(t, "confidence", None), key=key, item=t, wait_s=d.get("stt_wait_s"),
                          run_s=d.get("stt_run_s"))
        if d.get("stt") == "both" and t.status in LANDED:
            self._aws_from_clip(t, audio, key, both=True)

    @staticmethod
    def _engine_of(d: dict) -> str:
        """A station retext's engine as it says (#927: its whisper, or AWS where it runs it), else its whisper."""
        e = d.get("engine")
        return e if e in STATION_ENGINES else STATION_WHISPER

    def _apply_fill(self, pid: str, d: dict) -> None:
        """(#927) The station's text for a transmission it sent at its close ("traffic", transcript_pending "station",
        shown "Transcribing on the station (whisper)"): the same row filled in place, never re-ordered (the radio log
        orders by air time). Everything the text sets off happens now, once: the text hooks (intel, status hints,
        possible incoming, the airport), the alarms' words (a mayday; the button alarmed at its close), the ATC watch,
        the unclear check, the station's run (stt_runs, its wait and run), "both"'s AWS. Handed to the hub's pool
        (transcript_pending "pool": whisper shed it, or the station stopped): a pool job, as a clip handed over at once.
        Durable: a row no longer in memory (1000 newer ones, a restart) is filled by its id in the radio log; a fill
        that came before its transmission (that event held back, sent again later) is kept (hub.sqlite early_fill) and
        applied when it comes. Only a row still waiting for it (station_wait) with no text: another engine's text that
        came first stays, and so does any text; this one is then a run of its own ("late")."""
        t, key = self._find(pid)
        if t is not None and not isinstance(t, Traffic):
            self.hub.log(f"hub: the station's fill for {pid} is a page's id: dropped")
            return
        text, status = str(d.get("text") or ""), str(d.get("status") or "done")
        model, conf = str(d.get("model") or "")[:200], d.get("confidence")
        conf = conf if isinstance(conf, (int, float)) and not isinstance(conf, bool) else None
        vocab_v = str(d.get("vocab_v") or "")[:80]
        row = None
        if t is None:
            row = self.cad.store.one("SELECT * FROM radio_traffic WHERE id = ?", (pid,))
            if row is None:
                self.mdb.early_put(pid, time.time(), d)
                self.hub.log(f"hub: the station's text for {pid} came before its transmission: kept until it comes")
                return
        have_text = str((t.text if t is not None else row["text"]) or "").strip()
        have_status = t.status if t is not None else str(row["status"] or "")
        have_model = str((getattr(t, "model", "") if t is not None else row["model"]) or "")
        # waiting for it: station_wait says so, or (a takeover: hub.sqlite behind cad.sqlite) the log's row is still
        # "Transcribing on the station" with no text
        waiting = not have_text and ((self.mdb.is_waiting(pid) and have_status in ("pending", "remote", "skipped", "error"))
                                     or (have_status in ("pending", "remote")
                                         and have_model.startswith(WHISPER_FALLBACK_STATION)))
        late_fill = self._late_fill(getattr(t, "end", None) if t is not None else row["end"])  # (words long after air)
        if not waiting:
            if status in LANDED:
                self._stt_ran(pid, self._engine_of(d), model, text, status, conf, key=key, item=t, role="late",
                              vocab_v=vocab_v)
            if text and status == "done":       # a late fill always reaches the alarms (a mayday; they dedupe by id)
                tr = t if t is not None else self._traffic_of_row(row)
                tr.late_fill = late_fill                      # type: ignore[attr-defined]
                try:
                    self._alarm(tr, text, model)
                finally:
                    tr.__dict__.pop("late_fill", None)
            self.hub.log(f"hub: the station's text for {pid}: another engine's first: kept as a run, not the text")
            return
        self.mdb.wait_drop([pid])
        held = t is not None                                  # (in memory: _retext reaches it, its alarm and ATC too)
        if t is None:
            t = self._traffic_of_row(row)
            t.log_only = True                                 # type: ignore[attr-defined]  (shown: never added again)
            key = traffic_key(t)
        t.flagged = False                                     # type: ignore[attr-defined]
        if d.get("transcript_pending") == "pool":
            if held:
                t.stt, t.status, t.model = "pool", "pending", sttpool.PENDING_MODEL    # type: ignore[attr-defined]
            self._stt_row(pid, "pending", sttpool.PENDING_MODEL)
            return self._pool_clip(t, key, self.audio.get(pid), d.get("stt_class"), fresh=False)
        if status == "pending":                              # (never from a station: a fill is its text)
            return
        self._prompt_time(pid, d)                            # (#727: whisper's prompt had the clip's own time)
        late = bool(d.get("late")) or bool(getattr(t, "late", False))
        # (its alarm labelled late when its words came long after air: _retext, for every engine's first words)
        self._retext(pid, text, status, conf, model, why="speech-to-text", vocab_v=vocab_v, late=late)
        if not held:                     # (by its id: its alarm's words and ATC came from the row, in _retext)
            now = self.cad.store.one("SELECT text, status FROM radio_traffic WHERE id = ?", (pid,)) or {}
            t.text, t.late = str(now.get("text") or ""), late   # type: ignore[attr-defined]
            t.status = str(now.get("status") or status)
        if status in LANDED:                                  # the station's whisper's text (#639), as it came
            self._stt_ran(pid, self._engine_of(d), model, text, status, conf, key=key, item=t,
                          wait_s=d.get("stt_wait_s"), run_s=d.get("stt_run_s"), vocab_v=vocab_v)
        if (d.get("stt") == "both" or getattr(t, "stt", "") == "both") and t.status in LANDED:
            self._aws_from_clip(t, self.audio.get(pid), key, both=True)

    # -- Amazon Transcribe here, for the station's clips --------------------------------------------------

    def _aws_from_clip(self, item, wav: bytes | None, key: str, both: bool = False) -> None:
        from sizeup.transcribe import wav_pcm
        pcm = wav_pcm(wav, getattr(item, "voice_offset_s", 0.0) if not isinstance(item, Traffic) else 0.0) if wav else None
        if both:
            if pcm is not None:
                self.stt_routes.choose(item.id, "AWS")     # (Compare: AWS's text is the text of record)
                self._aws_alt(item, pcm, key)
            return
        if pcm is None:                                    # no clip came (the outbox dropped it): the station's whisper
            item.status, item.raw, item.model, item.stt = "pending", "", channels_model(), "aws"
            if isinstance(item, Traffic):
                item.__dict__.pop("transcript_pending", None)
                self._transcribed(item)
            return self._aws_failed(AwsJob("traffic" if isinstance(item, Traffic) else "page", item.id, key,
                                           page=None if isinstance(item, Traffic) else item), "no audio came with it")
        self._aws_start(item, pcm, key)

    def _aws_start(self, item, pcm, key: str) -> None:
        if self._pool_first(item, pcm, key):       # a GPU worker ready (#639): it first, AWS if it can't
            return
        self.stt_routes.choose(item.id, "AWS" if self.aws is not None and self.aws.available(key)[0] else "station")
        self._aws_since[item.id] = time.time()
        self._aws_asked.pop(item.id, None)
        super()._aws_start(item, pcm, key)

    def _aws_done(self, job, text: str, conf) -> None:
        if job.proof:
            self._mayday_heard(job.id, text, channels_model(), "aws")
            return self.sync()
        if job.second:
            self._second_got(job.id, text, conf, "aws", channels_model(), job.vocab_v)
            return self.sync()
        since, ran = self._aws_since.get(job.id), time.time()
        super()._aws_done(job, text, conf)              # (the text first: the record never delays it)
        self._stt_ran(job.id, "aws", channels_model(), text, "done" if text else "no_speech", conf, key=job.channel,
                      item=job.page if job.kind == "page" else None, queued_at=since,
                      run_s=ran - since if since else None,     # (AWS's stream: its wait and run as one)
                      role="catchup" if job.catchup else "rerun" if job.rerun else "text", vocab_v=job.vocab_v)
        if job.alt is None and not job.rerun:
            self._aws_since.pop(job.id, None)
            self._aws_asked.pop(job.id, None)
        self.sync()
        if text and not job.catchup and not job.rerun and job.alt is None:
            try:                                    # (#878: its GPU candidates in shadow, AWS the reference)
                self._maybe_shadow(job, text)
            except Exception as e:  # noqa: BLE001 - a sample less, never the transcript's trouble
                self.hub.log(f"stt shadow: {type(e).__name__}")

    def _unclear(self, item, key: str, quiet: bool = False) -> None:
        """An unclear transcript (sizeup/stt_quality.py): said (App._unclear), then the clip asked ONCE of another engine
        that can take it now: a whisper's to Amazon Transcribe (its budget allowing), else (or AWS's) to the station's
        whisper as a re-run. Its answer is checked the same way; still unclear, it stays so. Never for a catch-up or a
        late call (old words), a "both" channel (AWS is asked already), a standby, or whisper's stock phrase on noise
        (stt_quality.REQUEUE: only a loop or too many words). AWS only under UNCLEAR_AWS_SHARE of its pool's monthly
        limit (live clips keep the rest). Its answer is no person's re-run: no re-run result on the row (AwsJob.requeue;
        the station's: _unclear_station)."""
        super()._unclear(item, key, quiet)
        if self._second_owed(item):
            return
        cid = str(getattr(item, "id", "") or "")
        if (quiet or not cid or getattr(item, "quality", "") not in stt_quality.REQUEUE or not self._may_write_audio()
                or self.channel_pref(key)["engine"] == "both"):
            return                             # (whisper's stock phrase on noise: no speech, nothing to ask again)
        with self._unclear_lock:
            if cid in self._unclear_tried:
                return
            self._unclear_tried[cid] = time.time()
            while len(self._unclear_tried) > UNCLEAR_TRIED_MAX:
                self._unclear_tried.pop(next(iter(self._unclear_tried)))
        engine = stt_quality.engine_of(str(getattr(item, "model", "") or ""))
        page = None if isinstance(item, Traffic) else item
        if engine != "aws" and self.aws is not None:
            from sizeup.transcribe import is_context
            ok, why = self.aws.available(key if is_context(key) else None)
            if ok:
                try:
                    from sizeup.transcribe import CONTEXT as CONTEXT_POOL
                    sp = self.aws.spent(CONTEXT_POOL if is_context(key) else "")
                    if float(sp["limit_usd"]) > 0 and float(sp["usd"]) >= UNCLEAR_AWS_SHARE * float(sp["limit_usd"]):
                        ok, why = False, f"re-asks stop at {UNCLEAR_AWS_SHARE:.0%} of the monthly limit"
                    elif self._hub_engine(key) in (sttroute.AUTO_BG, sttroute.AUTO_NORM) and not self._bg_aws_ok(key):
                        ok, why = False, "background: AWS over its background budget"      # (#896)
                except Exception:  # noqa: BLE001 - no spend known: AWS's own check stands
                    pass
            pcm = self._rerun_pcm(item) if ok else None
            if pcm is not None:
                self.aws.submit(key, AwsJob("traffic" if page is None else "page", cid, key, page=page, rerun=True,
                                            requeue=True), pcm)
                self.hub.log(f"speech-to-text {cid}: unclear from {engine}: asked of Amazon Transcribe")
                return
            self.hub.log(f"speech-to-text {cid}: unclear from {engine}: AWS can't take it "
                         f"({why if not ok else 'no clip here'})")
        if engine == "station-whisper":
            return                             # (no other whisper to ask: it stays unclear)
        with self._unclear_lock:
            self._unclear_station.add(cid)
        threading.Thread(target=self._unclear_rerun, args=(cid,), name="hub-unclear-rerun", daemon=True).start()
        self.hub.log(f"speech-to-text {cid}: unclear from {engine}: asked of the station's whisper")

    def _unclear_rerun(self, cid: str) -> None:
        """The station's whisper on an unclear clip: no re-run result either way (a failure: it stays unclear)."""
        try:
            n = self._station_rerun([cid])
        except ValueError as e:
            n = 0
            self.hub.log(f"speech-to-text {cid}: the station's whisper can't re-ask it: {str(e)[:120]}")
        if not n:
            with self._unclear_lock:
                self._unclear_station.discard(cid)

    def _aws_late(self, job, text: str, conf) -> None:
        if job.proof:
            return super()._aws_late(job, text, conf)
        if job.second:
            return                                     # (given up on: the page keeps its one reading)
        self._stt_ran(job.id, "aws", channels_model(), text, "done" if text else "no_speech", conf, key=job.channel,
                      role="late", vocab_v=job.vocab_v)
        if job.id in self._aws_late_wait and job.alt is None and not job.rerun:
            self._aws_late_wait.discard(job.id)     # nothing else was asked for it: AWS's late answer is the text
            item, _key = self._find(job.id)
            if item is not None and getattr(item, "status", "") == "pending":
                return self._aws_done(job, text, conf)
        super()._aws_late(job, text, conf)
        self.sync()

    def _aws_changed(self) -> None:
        """The breaker opened or closed: the station hears it now (AWS channels run its whisper, or AWS again)."""
        if getattr(self, "hub", None) is not None:
            self.channels_check(force=True)

    @staticmethod
    def _whisper_fallback(job, promoted=frozenset()) -> bool:
        """Does AWS timing out on it send it to the station's whisper? Pages, Fire/EMS 15, the firegrounds, a county
        talkgroup an incident of ours is worked on now (sizeup/cad/opchannel.py) and the airband (the ATC pre-alerts,
        #233; whisper sheds an airband clip that waits 5 min) only (#300): anything else waits for AWS's late answer
        (usually seconds after the deadline), so a slow AWS never floods the station's whisper with clips nobody is
        waiting on."""
        return (job.kind == "page" or job.channel in STT_FIRST or job.channel in RESERVE_CHANNELS
                or job.channel in AIRBAND_FIRST or job.channel in promoted)

    def _aws_failed(self, job, why: str) -> None:
        """Amazon Transcribe couldn't: the station's whisper does it (retranscribe, the text comes back as
        a retext event); a station that can't: "transcription failed", said on the transmission. Timed out on a
        channel that isn't a priority one: AWS's late answer is awaited instead (_whisper_fallback)."""
        if job.proof:
            return self._mayday_next(job.id, "aws")
        if job.second:
            return self._second_aws_failed(job.id, why)
        if job.catchup:                            # a shed clip caught up: still skipped, a failed try on its row
            self.hub.log(f"aws transcribe: catch-up {job.id}: {why}: left skipped")
            self._rerun_finish(job.id, f"failed: AWS: {why[:80]}")
            return self.sync()
        late = (job.alt is None and not job.rerun and not job.recovered and why.startswith("AWS timed out")
                and not self._whisper_fallback(job, self.promoted_keys()))
        self.hub.log(f"aws transcribe: {job.kind} {job.id}: {why}" + (
            "" if job.alt is not None else ": waiting for AWS's late answer (whisper is for pages, Fire/EMS 15, the "
                                           "firegrounds and the airband)" if late else ": asking the station's whisper"))
        if late:
            self._aws_asked[job.id] = time.time()  # (the sweep: no late answer in FALLBACK_WAIT_S -> failed)
            self._aws_late_wait.add(job.id)
            return
        if job.requeue:                            # an unclear transcript's second try (_unclear): it stays unclear,
            return self.sync()                     # no re-run result on a row nobody re-ran
        if job.rerun:                              # re-transcribe: the station's whisper instead, said so
            self._rerun_note[job.id] = f"AWS failed ({why[:80]})"
            threading.Thread(target=self._rerun_station, args=([job.id],), name="aws-fallback", daemon=True).start()
            return
        if job.alt is not None:                    # "both": the station's text stays
            return
        if not why.startswith(("GPU worker: ", "pool: ")):     # (said on its route already)
            self.stt_routes.note(job.id, "AWS", why)
        self.stt_routes.choose(job.id, "station")
        self._aws_asked[job.id] = time.time()      # (the sweep: no text from the station either -> failed)
        self._stt_state(job.page if job.kind == "page" and job.page is not None else self._find(job.id)[0], job.id,
                        "pending", f"{WHISPER_FALLBACK_STATION} (AWS failed: {why[:80]})")

        def ask() -> None:
            err = ""
            if job.recovered:                      # just restarted: the station is usually back within seconds
                end = time.time() + RECOVER_WAIT_S
                while not self.hub.connected() and time.time() < end and not self._stopping.wait(1.0):
                    pass
            try:
                try:                               # whisper at live priority, not behind live traffic (#195)
                    n = int(self._ask_origin("transcribe_now", job.id) or 0)
                except RuntimeError as e:
                    if "not allowed" not in str(e):
                        raise
                    n = int(self._ask_origin("retranscribe", job.id) or 0)   # an older station
            except (StationOffline, RuntimeError, TypeError, ValueError) as e:
                n, err = 0, str(e)
            if n:
                return
            item = job.page if job.kind == "page" and job.page is not None else self._find(job.id)[0]
            if item is not None and (getattr(item, "raw", "") or getattr(item, "text", "")
                                     or getattr(item, "status", "") not in ("pending", "remote")):
                return                             # its text came meanwhile (a late AWS answer, the station's whisper)
            note = f"{channels_model()} failed ({why[:80]}); station: {err or 'no recording to re-run'}"
            if job.kind == "page" and job.page is not None:
                job.page.status, job.page.model = "error", note
                self._stt_row(job.id, "error", note)
                self._second_first(job.page)
                self.sync()
            else:
                self._retext(job.id, "", "error", None, note, why="transcription failed:")
                self.sync()
        threading.Thread(target=ask, name="aws-fallback", daemon=True).start()

    def _ask_origin(self, fn: str, cid: str):
        """One of the station's calls about a clip, asked of the station that has its recording, under its id there."""
        sid, own = self.hub.failover.origin(cid)
        return self.hub.remote(fn, [own], timeout=CALL_WAIT_S, **({"station": sid} if sid else {}))

    def _stt_state(self, item, cid: str, status: str, model: str) -> None:
        """The page or transmission (in memory) and its log row (App._stt_row) say the same: which engine has it now,
        so a later write of the item to the log (_page_to_cad, _to_cad) never puts back "(AWS)"."""
        if item is not None and not (getattr(item, "raw", "") or getattr(item, "text", "")):
            item.status, item.model = status, model
        self._stt_row(cid, status, model)

    def _aws_pending(self) -> list[tuple[object, str, str]]:
        """Every page and transmission still waiting for Amazon Transcribe: (item, its channel key, kind)."""
        with self._lock:
            out = [(p, p.label, "page") for p in self.pages if p.status == "pending" and getattr(p, "stt", "") == "aws"]
        for t in list(self.store.loose) + [t for i in self.store.incidents for t in i.traffic]:
            if t.status == "pending" and getattr(t, "stt", "") == "aws":
                out.append((t, traffic_key(t), "traffic"))
        return out

    def _aws_recover(self) -> int:
        """After a restart (a redeploy, a crash) nothing that waited for Amazon Transcribe is left
        "Transcribing": less than RECOVER_S old with its clip here, to AWS again when it can take it; the
        rest (and all of it when AWS can't: the breaker, the limit, not set up) to the station's whisper. An Auto · normal
        clip goes its own way again (_norm_first: AWS only under its budget)."""
        from sizeup.transcribe import wav_pcm
        now = time.time()
        again = whisper = norm = 0
        for item, key, kind in self._aws_pending():
            # each item's own pool (a police source's budget is its own, radio-intel PR 3)
            ok, why = self.aws.available(key) if self.aws is not None else (False, "Amazon Transcribe isn't set up on the hub")
            page = item if kind == "page" else None
            wav = self.audio.get(item.id)
            pcm = wav_pcm(wav, getattr(item, "voice_offset_s", 0.0) if page is not None else 0.0) if wav else None
            if pcm is not None and item.end > now - RECOVER_S and self._hub_engine(key) == sttroute.AUTO_NORM:
                # an Auto · normal clip by its own rules: a GPU after the priority work, the stations, AWS only under
                # its budget (CATCHUP_AWS_PCT), else its own station: never AWS at full budget
                self._aws_since.pop(item.id, None)
                self._norm_first(item, pcm, key, self._pool_class(item, key),
                                 str(getattr(item, "origin_station", "") or self.clip_origin), handed=True)
                norm += 1
                continue
            if ok and pcm is not None and item.end > now - RECOVER_S:
                self._aws_since[item.id] = now
                self._stt_state(item, item.id, "pending", channels_model())    # the log says AWS again
                self.aws.submit(key, AwsJob(kind, item.id, key, page=page), pcm)
                again += 1
                continue
            reason = why if not ok else "no clip on the hub" if pcm is None else f"waiting over {RECOVER_S / 60:.0f} min"
            self._aws_failed(AwsJob(kind, item.id, key, page=page, recovered=True), f"the hub restarted ({reason})")
            whisper += 1
        if again or whisper or norm:
            self.hub.log(f"hub: after the restart, {again} waiting for Amazon Transcribe sent to it again, "
                         f"{whisper} to the station's whisper, {norm} Auto · normal routed again")
        return again + whisper + norm

    def _aws_sweep(self, now: float | None = None) -> int:
        """Anything still pending "aws" past its deadline (+ SWEEP_GRACE_S) is failed over, whatever became of
        its job (a thread gone, a job lost, a hub restart); one the station's whisper was asked for and that has
        no text FALLBACK_WAIT_S later says "transcription failed". How many it moved on."""
        now = time.time() if now is None else now
        n = self._flag_waiting(now)
        pending = self._aws_pending()
        ids = {item.id for item, _k, _kind in pending}
        for d in (self._aws_since, self._aws_asked):
            for cid in [c for c in d if c not in ids]:
                d.pop(cid, None)
        self._aws_late_wait.intersection_update(ids)
        for item, key, kind in pending:
            if self.sttpool.has(item.id):          # a GPU worker has it (#639): the pool's own clock falls it back
                continue
            asked = self._aws_asked.get(item.id)
            if asked is not None:
                if now - asked >= FALLBACK_WAIT_S:
                    self._aws_give_up(item, kind, (f"AWS timed out and sent no late answer in {FALLBACK_WAIT_S / 60:.0f} "
                                                   "min; it comes up if it arrives") if item.id in self._aws_late_wait else
                                      f"AWS failed and the station's whisper sent no text in "
                                      f"{FALLBACK_WAIT_S / 60:.0f} min; it comes up if it arrives")
                    n += 1
                continue
            since = self._aws_since.setdefault(item.id, now)    # (one nobody tracked: counted from now)
            clip_s = max(0.0, float(item.end) - float(item.start))
            limit = (self.aws.deadline_for(clip_s) if self.aws is not None else deadline_for(clip_s)) + SWEEP_GRACE_S
            if now - since < limit:
                continue
            why = f"AWS timed out: still no text after {now - since:.0f} s"
            self.hub.log(f"aws transcribe: {kind} {item.id}: {why} (the hub's sweep)")
            mine = (lambda x, cid=item.id: getattr(x, "id", None) == cid and getattr(x, "alt", None) is None
                    and not getattr(x, "rerun", False) and not getattr(x, "second", False))
            if self.aws is None or not self.aws.give_up(mine, why):
                self._aws_failed(AwsJob(kind, item.id, key, page=item if kind == "page" else None), why)
            n += 1
        return n

    def _aws_give_up(self, item, kind: str, why: str, model: str = "") -> None:
        """Flag it: "Transcription failed" with why, never "Transcribing" for good. flagged: a text that still
        comes (the station's whisper, late) is taken as it would have been."""
        self._aws_asked.pop(item.id, None)
        self._aws_since.pop(item.id, None)
        note = f"{model or channels_model()} failed ({why[:160]})"
        self.hub.log(f"{'aws transcribe' if not model else 'speech-to-text'}: {kind} {item.id}: {why}: flagged as failed")
        item.flagged = True
        if kind == "page":
            item.status, item.model = "error", note
            self._stt_row(item.id, "error", note)
            self._second_first(item)
        else:
            self._retext(item.id, "", "error", None, note, why="transcription failed:")
        self.sync()

    def _flag_waiting(self, now: float) -> int:
        """A page waiting for the station's own whisper (not AWS) PENDING_FLAG_S after the hub got it: flagged. A
        transmission the station sent at its close (#927, hub.sqlite station_wait: in memory or not) whose text isn't
        coming by the backstop (STATION_GRACE_S; a restarted station's own word: _station_held_check): marked shed, so
        the catch-up runs it from the clip here. Either one's text still fills it when it comes."""
        n = 0
        for tid, at, _boot in self.mdb.waiting():
            if now - at > MAX_WAIT_S + STATION_GRACE_S:       # (the backstop: whisper never keeps one waiting so long)
                n += self._station_gave_up(tid, f"no text from the station in {(MAX_WAIT_S + STATION_GRACE_S) / 3600:.2f} h")
        self.mdb.wait_prune(now)
        with self._lock:
            waiting = [p for p in self.pages if p.status == "pending" and getattr(p, "stt", "") not in ("aws", "pool")]
        ids = {p.id for p in waiting}
        for cid in [c for c in self._pending_seen if c not in ids]:
            self._pending_seen.pop(cid, None)
        for p in waiting:
            seen = self._pending_seen.setdefault(p.id, now)
            if now - seen >= PENDING_FLAG_S:
                self._pending_seen.pop(p.id, None)
                self._aws_give_up(p, "page", f"no text from the station's speech-to-text in {PENDING_FLAG_S / 60:.0f} min "
                                             "(it may be behind: Settings > Platform > Health); it comes up if it arrives",
                                  model="speech-to-text")
                n += 1
        return n

    def _station_gave_up(self, tid: str, why: str) -> int:
        """(#927) A transmission whose station text isn't coming: shed ("skipped", the catch-up's), never "error" (a
        flagged error is never run again), its station_wait kept (flagged) so its text still fills it. 1 if marked."""
        if not self.mdb.is_waiting(tid):          # (#1697: its text or its hand-over to the pool came while we asked)
            return 0
        item, _key = self._find(tid)
        if item is not None:
            if (getattr(item, "text", "") or "").strip() or item.status not in ("pending", "remote"):
                self.mdb.wait_drop([tid])
                return 0
        else:
            r = self.cad.store.one("SELECT text, status FROM radio_traffic WHERE id = ?", (tid,))
            if r is None or (r["text"] or "").strip() or r["status"] not in ("pending", "remote"):
                self.mdb.wait_drop([tid])
                return 0
        note = f"{WHISPER_FALLBACK_STATION} ({SHED}: {why}; the catch-up runs it)"
        self.hub.log(f"speech-to-text: traffic {tid}: no text from the station: {why}: marked shed")
        self.mdb.wait_flag(tid)
        self._retext(tid, "", "skipped", None, note, why="speech-to-text:")
        if item is not None:
            item.flagged = True                               # type: ignore[attr-defined]
        self.sync()
        return 1

    def _aws_resend(self, now: float | None = None) -> int:
        """AWS can take audio again (a new month, a higher limit, the breaker closed): what is still waiting or
        failed (no text) from the last RESEND_S on a channel set to AWS goes to it, the newest first, at most
        RESEND_MAX. Its text, when it comes, takes the place of the failure."""
        from sizeup.transcribe import wav_pcm
        if self.aws is None:
            return 0
        now = time.time() if now is None else now
        with self._lock:
            pages = [(p, p.label, "page") for p in self.pages]
        items = pages + [(t, traffic_key(t), "traffic")
                         for t in list(self.store.loose) + [t for i in self.store.incidents for t in i.traffic]]
        station_has = {r[0] for r in self.mdb.waiting()}      # (#927: shed by the sweep, it may go to AWS)
        todo = [(it, key, kind) for it, key, kind in items
                if it.end > now - RESEND_S and (it.status == "pending" or (it.status in ("error", "skipped") and not getattr(it, "text", "")
                                                                           and not getattr(it, "raw", "")))
                and (self.channel_pref(key)["engine"] in ("aws", sttroute.AUTO) or sttroute.is_pin(self.channel_pref(key)["engine"]))
                and self.aws.available(key)[0]
                and (it.id not in self._aws_since or it.id in self._aws_asked)     # (not one AWS is doing now)
                and it.id not in station_has                                         # (nor one the station's whisper has)
                and not self.sttpool.has(it.id)                                     # (nor one a GPU worker has)
                and self._rerun_note.get(it.id) != CATCHUP_NOTE]                    # (nor one the catch-up sent it)
        todo.sort(key=lambda x: -x[0].end)
        n = 0
        # the newest RESEND_MAX, sent oldest first (FIFO: a channel's texts come back in the order they were said)
        for it, key, kind in sorted(todo[:RESEND_MAX], key=lambda x: x[0].end):
            if not self.aws.available(key)[0]:
                continue
            wav = self.audio.get(it.id)
            pcm = wav_pcm(wav, getattr(it, "voice_offset_s", 0.0) if kind == "page" else 0.0) if wav else None
            if pcm is None:
                continue
            self._aws_since[it.id] = now
            self._aws_asked.pop(it.id, None)
            self.stt_routes.choose(it.id, "AWS")
            self.aws.submit(key, AwsJob(kind, it.id, key, page=it if kind == "page" else None), pcm)
            n += 1
        if n:
            self.hub.log(f"aws transcribe: AWS can take audio again: {n} waiting or failed from the last "
                         f"{RESEND_S / 3600:.0f} h sent to it")
        return n

    def _aws_check_resend(self) -> bool:
        """Either pool (ours, or the context pool's own budget: radio-intel PR 3) able to take audio again since the
        last sweep: what waited goes to AWS (_aws_resend sends each item only within its own pool). True if it did."""
        from sizeup.transcribe import CONTEXT
        if self.aws is None:
            return False
        now = {"": self.aws.available()[0], CONTEXT: self.aws.available("p25:")[0]}
        was = getattr(self, "_aws_pools_ok", {})
        back = any(ok and was.get(pool) is False for pool, ok in now.items())
        self._aws_pools_ok, self._aws_was_ok = now, now[""]
        if back:
            self._aws_resend()
        return back

    def _aws_watch(self) -> None:
        while not self._stopping.wait(SWEEP_S):
            try:
                self._aws_sweep()
                self._aws_check_resend()
            except Exception as e:  # the sweep must never die
                self.hub.log(f"hub: Amazon Transcribe sweep: {type(e).__name__}: {e}")

    # -- the GPU worker pool (#639, sizeup/sttpool.py) ---------------------------------------------------------------

    @staticmethod
    def _pool_wav(pcm) -> bytes:
        """A clip (int16, 8 kHz, as AWS takes it) as whisper-server takes it: 16 kHz with 0.5 s of silence each side,
        what the station's WhisperClient posts."""
        import numpy as np
        x = np.asarray(pcm, dtype=np.float32) / 32768.0
        if len(x) > 1:
            x = np.interp(np.arange(2 * len(x)) / 2.0, np.arange(len(x)), x).astype(np.float32)
        pad = np.zeros(8000, dtype=np.float32)
        return wav_bytes(np.concatenate([pad, x, pad]), 16000)

    def _pool_class(self, item, key: str) -> float:
        try:
            return self._stt_priority(item, key)
        except Exception:  # noqa: BLE001 - a talkgroup the hub can't place: live
            from sizeup.stt import LIVE
            return LIVE

    def _hub_engine(self, key: str) -> str:
        """The channel's engine as the hub routes a clip the station handed over (sizeup/sttroute.py): its choice, a
        promoted channel's (sizeup/cad/opchannel.py, an intel pre-alert's) Auto · background as Auto · priority and its
        Local as AWS (App.stt_engine). "aws" (an old station's word, a promoted Local) is pinned AWS (#896)."""
        try:
            eng = str(self.channel_pref(key).get("engine") or "local")
        except Exception:  # noqa: BLE001 - a channel the hub can't place: pinned AWS
            return sttroute.PIN_AWS
        if eng in ("local", sttroute.AUTO_BG, sttroute.AUTO_NORM) and key in self.promoted_keys():
            eng = "aws" if eng == "local" else sttroute.AUTO
        return sttroute.PIN_AWS if eng == "aws" else eng

    def _guard_avoid(self) -> dict:
        """{GPU worker: why} the latency guard keeps priority clips off now (#878; a probe due: not in it)."""
        out = {}
        for wid in list(self.sttpool.workers):
            why = self.stt_engines.tripped(wid)
            if why:
                out[wid] = why
        return out

    def _pool_first(self, item, pcm, key: str) -> bool:
        """A clip the station handed over the AWS way, routed by its channel's engine alone (#896, sizeup/sttroute.py:
        _engine_first). True: on its way (a GPU worker, its station's whisper); False: the caller goes on to AWS (its
        budget and reserve rules), then the station's whisper. The pool's per-class switches are gone: no second
        place decides where a clip goes."""
        if getattr(self, "sttpool", None) is None:
            return False
        eng = self._hub_engine(key)
        if not sttroute.is_new(eng):              # (a Local or Compare clip the AWS way: the maps disagreed: pinned AWS)
            eng = sttroute.PIN_AWS
        if pcm is None:
            self.stt_routes.start(item.id, sttroute.mode_label(eng))
            return False
        return self._engine_first(item, pcm, key, eng)

    def _engine_first(self, item, pcm, key: str, eng: str) -> bool:
        """A clip of a channel on Auto · priority or a pinned engine (sizeup/sttroute.py), handed over by its station:
        the pinned engine first, then a GPU worker (the priority order: one that holds nothing for a pre-alert class,
        never behind background work, none the latency guard keeps off), whatever the pool's class switches. Taken
        (True): shown as transcribing, and when no text comes in its class's time, AWS, then the station's whisper
        (_pool_fallback). False: none can take it now, each one passed over noted on its route: the caller goes on to
        AWS (its budget and reserve rules), then the station's whisper. Never dropped."""
        cls = self._pool_class(item, key)
        self.stt_routes.start(item.id, sttroute.mode_label(eng))
        pin = sttroute.pinned(eng)
        if sttroute.strict_aws(eng):              # pinned AWS: AWS while it can take it; the GPU only once it can't
            ok, why = self.aws.available(key) if self.aws is not None else (False, "not set up on the hub")
            if ok:
                return False
            self.stt_routes.note(item.id, "AWS", why)
            pin = ""
        if eng == sttroute.AUTO_BG:               # (a station's stale map: background's own way, never AWS first)
            return self._bg_first(item, pcm, key, cls)
        if eng == sttroute.AUTO_NORM:             # Auto · normal: a GPU after the priority work, the stations, AWS last
            return self._norm_first(item, pcm, key, cls)
        avoid = self._guard_avoid()               # (a tripped worker stays aside, a pinned one too: #878)
        self._guard_probe(item, pcm, key, cls, avoid)
        aws_ok = self.aws is not None and self.aws.available(key)[0]
        # (a pinned engine, then any GPU worker: Auto · priority's order; AWS out: a busy or slow GPU may still be
        # waited for its class's claim time rather than the clip going back to the station)
        tries = ([(pin, False)] if pin else []) + [("", False)] + ([("", True)] if not aws_ok else [])
        seconds = len(pcm) / 8000.0
        for p, queue in tries:
            gpu_job = not p.startswith(STATION_PREFIX)
            aside = avoid if gpu_job else {}
            ok, why = self.sttpool.ready_forced(cls, pin=p, avoid=aside, seconds=seconds, origin=self.clip_origin,
                                                queue_ok=queue)
            if not ok:
                self.stt_routes.note(item.id, p.removeprefix(STATION_PREFIX) or "GPU", why)
                continue
            if self._pool_submit(item, pcm, key, cls, forced=True, pin=p, gpu_only=gpu_job, avoid=aside,
                                 more={"queue_ok": True} if queue else None):
                return True
            self.stt_routes.note(item.id, p.removeprefix(STATION_PREFIX) or "GPU", "couldn't take it")
        return False

    def _guard_probe(self, item, pcm, key: str, cls, avoid: dict) -> None:
        """A tripped GPU worker due a probe (#878) gets a shadow copy of this priority clip, pinned to it, after every
        live clip (RERUN): its decode time is measured, its text never used. The clip itself goes its own way."""
        due = next((w for w in avoid if self.stt_engines.due(w)), "")
        if not due:
            return
        page = None if isinstance(item, Traffic) else item
        job = sttpool.Job(f"{item.id}~probe", RERUN_CLS, key, "page" if page is not None else "traffic", len(pcm) / 8000.0,
                          audio_wait=True, audio=self._pool_audio_of(item.id, page, pcm), on_done=self._probe_done,
                          on_fallback=self._probe_fell, pin=due, forced=True, extra={"probe": due, "shadow": True})
        self._pool_models(job, item, key)          # (timed on the channel's own model: what its clips would get)
        if self.sttpool.submit(job):
            self.stt_engines.probe(due)
            self.hub.log(f"stt guard: {due}: a probe (a shadow copy of {item.id})")

    def _probe_done(self, job: sttpool.Job, res: dict) -> None:
        run = (self.sttpool.clock() - job.claimed_at) if job.claimed_at else None
        self.stt_engines.add(job.worker or job.pin, run, ok=run is not None, gpu=True, probe=True, priority=False)

    def _probe_fell(self, job: sttpool.Job, why: str) -> None:
        if job.extra.get("fell") in ("unclaimed", "no_worker") or re.search(r"went (gaming|paused)", why):
            return                                 # (nobody took it, or the GPU is the game's: no word on its speed)
        self.stt_engines.add(job.worker or job.pin, None, ok=False, gpu=True, probe=True, priority=False)

    def _guard_keep(self, state: dict) -> None:
        """The guard's state kept across a restart (hub.sqlite meta), by the leader only."""
        if self._may_write_audio():
            self.mdb.put(GUARD_META, json.dumps(state, sort_keys=True))

    def _bg_first(self, item, pcm, key: str, cls) -> bool:
        """An Auto · background clip that came the AWS way (a station's map from before the change): its own station's
        whisper first (#896: stations first), never AWS first. True: on its way."""
        item.status, item.raw, item.model = "pending", "", WHISPER_FALLBACK_STATION
        item.stt = ""
        if isinstance(item, Traffic):
            item.__dict__.pop("transcript_pending", None)
            self._transcribed(item)
        else:
            self._save_page(item)
        self._bg_to_station(item.id, key)
        return True

    def _bg_to_station(self, cid: str, key: str) -> None:
        """Background work back to its station's whisper (at its own class: transcribe_now runs a clip at its channel's
        class, never ahead of fire traffic), off the caller's thread. Its text comes as a retext (the text of record:
        _bg_asked). The station can't: left for the catch-up (skipped, never dropped)."""
        from sizeup.stt import SHED
        self._bg_asked[cid] = time.time()
        self.stt_routes.choose(cid, "station")
        while len(self._bg_asked) > 2000:
            self._bg_asked.pop(next(iter(self._bg_asked)))

        def ask() -> None:
            err = ""
            try:
                n = int(self._ask_origin("transcribe_now", cid) or 0)
            except (StationOffline, RuntimeError, TypeError, ValueError) as e:
                n, err = 0, str(e)
            if n:
                return
            item = self._find(cid)[0]
            if item is None or getattr(item, "raw", "") or getattr(item, "text", ""):
                return
            self.hub.log(f"stt: background {cid}: the station's whisper can't ({err or 'no recording'}): the catch-up")
            self._stt_state(item, cid, "skipped", f"{sttpool.PENDING_MODEL} ({SHED}: background; the catch-up runs it)")
            self.sync()
        threading.Thread(target=ask, name="stt-bg-station", daemon=True).start()

    def _pool_submit(self, item, pcm, key: str, cls, more: dict | None = None, **kw) -> bool:
        """A clip to the pool, shown as transcribing first (as _pool_first does: its text may come back at once).
        False: the pool refused it after all (the caller goes on: the AWS path writes its own row)."""
        page = None if isinstance(item, Traffic) else item
        try:                                      # (its vocab_v: the term list in this very prompt, or none)
            prompt, vocab_v = self._pool_prompt_v(item)
        except Exception:  # noqa: BLE001 - no prompt is still a transcript
            prompt, vocab_v = "", ""
        job = sttpool.Job(item.id, cls, key, "page" if page is not None else "traffic", len(pcm) / 8000.0,
                          audio_wait=True, audio=self._pool_audio_of(item.id, page, pcm), on_done=self._pool_done,
                          on_fallback=self._pool_fallback, prompt=prompt, clip_end=self._hub_time(getattr(item, "end", None)),
                          extra={"pcm": pcm, "page": page, "vocab_v": vocab_v, **self._log_item(item),
                                 **(more or {})}, **kw)
        item.status, item.raw, item.confidence, item.model = "pending", "", None, sttpool.PENDING_MODEL
        # (still waiting for the AWS path: the sweep and a restart know it; an Auto · normal clip is the pool's: a restart
        # routes it by its own rules, _pool_recover, never to AWS at full budget)
        item.stt = "pool" if kw.get("norm") else "aws"
        if page is None:
            item.__dict__.pop("transcript_pending", None)
            self._transcribed(item)
        else:
            self._save_page(item)
            self._stt_row(item.id, "pending", sttpool.PENDING_MODEL)
        self._pool_models(job, item, key)
        if not self.sttpool.submit(job):
            return False
        self.stt_routes.choose(item.id, kw.get("pin") or ("pool" if kw.get("bg") else "GPU"))
        self.sync()
        return True

    def _pool_models(self, job: sttpool.Job, item, key: str) -> None:
        """A pool job's model and context (sizeup/sttmodels.py): the model its channel uses (a worker that has it loaded
        first), the list a llama-asr model gets (who keyed up by name, the channel's call signs, the aircraft near the
        field at the clip's time, the channel's top terms), the channel's call signs in whisper's prompt too, and the
        models its context is off for. Never in the way of the clip: no models named, as before."""
        ch = getattr(self, "stt_choices", None)
        if ch is None or not ch.catalog:
            return
        try:
            service = "fire" if job.kind == "page" else str(self._row_source(item).get("service") or "") \
                if isinstance(item, Traffic) else ""
            job.model = ch.model_for(key, service)
            calls = ch.callsigns(key)
            names = self._talker_names(item) if self.cfg.stt_talker_prompt != "off" else []
            planes: list[str] = []
            if self._kind.get(getattr(item, "source", "")) == "airband":
                from sizeup import atc
                planes = atc.spoken_callsigns(self._atc_planes(getattr(item, "source", ""),
                                                               self._hub_time(getattr(item, "end", None))),
                                              atc.telephony_words())
            ts = self._terms_for_item(item)
            kws = stt_alarmwords.of_app(self)          # (#1693: nothing that raises an alarm, from any of the four)
            names, calls, planes = (stt_alarmwords.clean_list(x, kws) for x in (names, calls, planes))
            terms = stt_alarmwords.clean_list(stt_terms.prompt_terms(ts.terms), kws, sttmodels.CONTEXT_MAX) \
                if ts is not None and ts.terms else []
            job.context = stt_alarmwords.clean_context(sttmodels.context_list(names, calls, planes, terms), kws)
            # (#869: what of the context names a unit or an aircraft: a ref among them never scores for a model)
            job.extra["ctx_names"] = [*names, *calls, *planes]
            if terms and any(t in job.context for t in terms):
                job.extra["list_vocab_v"] = ts.vocab_v
            job.plain = ch.plain(key)
        except Exception as e:  # noqa: BLE001 - the channel's model and context are a help, never a must
            self.hub.log(f"stt pool: {job.id}: its model and context: {type(e).__name__}")

    def _extra_prompt(self, item) -> str:
        """The channel's call signs (Settings: a dispatch console's "908"), in whisper's prompt with the rest (its
        budget counts them)."""
        ch = getattr(self, "stt_choices", None)
        if ch is None or item is None:
            return ""
        key = traffic_key(item) if isinstance(item, Traffic) else str(getattr(item, "label", "") or "")
        calls = ch.callsigns(key)
        return ", ".join(calls) + "." if calls else ""

    def _stt_models_word(self) -> dict | None:
        """What a GPU worker hears in its hello and state answers (sizeup/sttmodels.py): the catalog in this build (its
        commit on main and models.json's SHA-256: the worker fetches that file from GitHub itself) and the models the
        channels use, most important first (want: the champions, the resident plan); the LLM it should run (llm: an
        llm_models id, the admin's or today's 8B) and llm_priority, only as a hub-wide default an admin set (a worker's
        own per-worker setting wins over it, and it over worker.toml's: sttmodels.LLM_PRIORITIES). Without a build commit
        (a local run): only that default (the workers keep their own models and worker.toml's LLM)."""
        ch = self.stt_choices
        word: dict = {"llm_priority": ch.llm_priority()} if ch.llm_priority() else {}
        build = (self.stt_api.build or {}).get("commit", "")
        if not build or not ch.digest or not ch.catalog:
            return word or None
        services: dict = {}
        off_gpu: set = set()
        for key in ch.settings():
            try:
                services[key] = self._key_service(key)[1]
                if self._hub_engine(key) in (sttroute.PIN_AWS, "local", "both"):
                    off_gpu.add(key)              # (its model never decodes live on a GPU: not resident)
            except Exception:  # noqa: BLE001 - a channel the hub can't place: after the rest
                services[key] = ""
        want = ch.want(services, off_gpu)
        self.sttpool.resident = frozenset(want)   # (#869: a challenger never on a model live traffic decodes on)
        tries = ch.tries(services, want)          # (#869: the challengers, on demand only: never resident)
        now = time.time()
        for key, at in list(self.__dict__.get("_shadow_seen", {}).items()):   # (#878: an AWS channel's candidates,
            if now - at <= 3600.0:                                              # while its clips come)
                for m in ch.candidates(key, ch.service_of(key)):
                    if m in ch.catalog and m not in tries:   # (one served live: a separate try instance)
                        tries.append(m)
        word.update({"catalog": {"commit": build, "sha256": ch.digest}, "want": want,
                     "try": tries[:sttmodels.WANT_MAX]})
        if ch.llm():
            word["llm"] = ch.llm()
        return word

    def prealert_channel(self, key: str) -> bool:
        """A channel the radio pre-alerts push alerts from (sizeup/intel: is_push_source) or one they promote now: its
        champion changes only once intel is told (stt_champion_change)."""
        try:
            return bool(self.is_push_source(key, self._kind.get(key, ""))) or key in self.promoted_keys()
        except Exception:  # noqa: BLE001 - can't tell: treated as one (intel told for nothing, never missed)
            return True

    def stt_champion_change(self, key: str, old: str, new: str, operator: str, why: str) -> dict:
        """The hook every champion change goes through (Settings' channel model "settings", a promote, an automatic
        rollback: #728), called BEFORE it applies (the same request, ms before it is stored). Kept in hub.sqlite (table
        stt_champion: what intel reads, champion_changes), said in the hub's log (the channel key and model ids only,
        and how many listeners heard it), and passed to each listener in stt_champion_hooks (never in the way of the
        change). The audit entry is the caller's (Radios, by its operator)."""
        try:
            channel = self.channel_source(key)
        except Exception:  # noqa: BLE001 - the hub's own key then
            channel = str(key)
        row = {"at": time.time(), "channel": str(channel)[:80], "key": str(key)[:60], "old": str(old or "")[:48],
               "new": str(new or "")[:48], "why": str(why or "")[:20], "by": str(operator or "")[:60],
               "prealert": self.prealert_channel(key)}
        try:
            self.mdb.champion_add(**row)
        except Exception as e:  # noqa: BLE001 - said; the change still goes through the audit
            self.hub.log(f"stt models: a champion change not kept ({type(e).__name__})")
        told = 0
        for fn in list(self.stt_champion_hooks):
            try:
                fn(dict(row))
                told += 1
            except Exception as e:  # noqa: BLE001 - a listener's trouble is its own
                self.hub.log(f"stt models: a champion listener failed ({type(e).__name__})")
        self.hub.log(f"stt models: {row['key']}: champion {row['old'] or 'default'} -> {row['new'] or 'default'} "
                     f"({row['why']})" + (" on a pre-alert channel" if row["prealert"] else "")
                     + f"; kept for intel, {told} listener(s) told")
        return row

    def champion_changes(self, since: float | None = None, until: float | None = None,
                         channel: str | None = None) -> list[dict]:
        """Intel's read of the champion changes, oldest first: [{at, channel, old, new, why}]. at: epoch seconds when
        it took effect (stored in the same request, just after the hook); channel: the radio log's source key
        (radio_traffic.source: "p25:county:307", "fm:FG1", "air:HPN Tower": channel_source() maps a hub key to it);
        old/new: model ids ("" the default); why: "settings" (an admin's choice), "promote" or "rollback". since/until
        filter on at. Kept in hub.sqlite (litestream) at least 90 days, and each channel's last 20 whatever their age.
        Never words."""
        return [{k: r[k] for k in ("at", "channel", "old", "new", "why")}
                for r in self.mdb.champion_changes(since, until, channel)]

    def channel_source(self, key: str) -> str:
        """A hub channel key ("FG1", "tg:307", "p25:mrrs:9211") as the radio log's source key (radio_traffic.source):
        by App._source_key, the rule the rows are written by ("tg:<n>" is the county's talkgroup under the county
        system's name as configured here, never a hard-coded one)."""
        key = str(key or "")
        got = sourcekeys.parse(key, self.tg.county) if channels.is_tg(key) else None
        if got is not None:
            return self._source_key("", got[1], "" if got[0] == self.tg.county else got[0])
        label = key.split(":", 1)[1] if key.startswith(("fm:", "air:")) else key
        return self._source_key(label) if label else key

    def stt_chosen(self, cid: str) -> str:
        """The engine the route chose for this clip now (sizeup/sttroute.py Routes.chosen): "GPU" (any GPU worker), a
        pinned worker's id ("gpu-pc", "station:north"), "pool" (any worker: a GPU, another station's whisper), "AWS",
        "station" (its own station's whisper), "stations" (Auto · background: any pooled station's whisper); "" for a clip
        the hub never routed (its station's own text). A retext from
        another engine is provisional while this one's text is still to come."""
        return self.stt_routes.chosen(cid)

    def migrate_engines(self) -> dict | None:
        """App.migrate_engines, and the pool's per-class switches gone with it (#896): any an admin had switched off is
        said in the log and in the System audit, once (the saved switches are dropped from hub.sqlite)."""
        got = super().migrate_engines()
        try:
            reg = self.hub.workers
            saved = json.loads(reg.mdb.get(sttworkers_mod.META_POOL, "") or "{}")
            if isinstance(saved, dict) and "classes" in saved:
                off = sorted(k for k, v in (saved.get("classes") or {}).items() if v is False) \
                    if isinstance(saved.get("classes"), dict) else []
                if off:
                    self.cad.settings._commit([], "system: engine selector (#896)",
                                              [("system", f"stt workers/pool/{k}", "off", "gone (#896)") for k in off])
                    self.hub.log(f"stt pool: the per-class switches are gone (#896): {', '.join(off)} were off; a "
                                 f"channel's engine decides where its clips go now")
                reg.mdb.put(sttworkers_mod.META_POOL, json.dumps({k: v for k, v in saved.items() if k != "classes"},
                                                                 sort_keys=True))
        except Exception as e:  # noqa: BLE001 - said, tried again at the next start
            self.hub.log(f"stt pool: the old class switches not cleared: {type(e).__name__}: {e}")
        return got

    def _station_stt_fast(self) -> bool:
        """The station's STT lane is woken by the events' ack (#678: its last status says stt_input.wake_on_ack), so each
        STT input follows its event at once and a pool job's audio waits only its class's budget (sttpool.SRC_WAIT_S).
        A station from before it (the hub deploys first) sends the input ~2 s after its event: the old wait for it."""
        # TODO(multi-station): one station today, so its last status; with several, read the job's own station's
        st = self.hub.status
        si = st.get("stt_input") if isinstance(st, dict) else None
        return isinstance(si, dict) and si.get("wake_on_ack") is True

    def _pool_prompt_v(self, item) -> tuple[str, str]:
        """A pool job's whisper prompt and its vocab_v: none for the airband (an ATC prompt costs words and makes
        large-v3-turbo loop on a weak AM clip), else the source's own (_prompt_v). The station's own whisper keeps its."""
        if item is None or self._kind.get(getattr(item, "source", "")) == "airband":
            return "", ""
        return self._prompt_v(item)

    def _pool_audio_of(self, cid: str, page, pcm):
        """A pool job's audio, read when its worker asks (on that request's thread, never the events'): the station's
        own whisper input (#671's stt-src, waited for up to POOL_AUDIO_WAIT_S: it comes on its own lane) at 16 kHz with
        0.5 s of silence each side, exactly what whisper-server would get on the station; else the listening clip.
        audio.input: which it gave last ("stt-src" | "listening-8k" | ""), stamped on the run (#678)."""
        def audio(wait_s: float = 0.0) -> bytes | None:
            import numpy as np
            sa = None
            audio.input = ""
            try:
                sa = self.read_stt_audio(cid, float(getattr(page, "voice_offset_s", 0.0) or 0.0) if page is not None
                                         else 0.0, wait_s=min(POOL_AUDIO_WAIT_S, wait_s))
            except Exception as e:  # noqa: BLE001 - the listening clip then
                self.hub.log(f"stt pool: {cid}: no STT input ({type(e).__name__})")
            if sa is not None and sa.input == sttinput.INPUT_SRC and sa.rate == 16000:
                pad = np.zeros(8000, dtype=np.float32)
                audio.input = sttinput.INPUT_SRC
                return wav_bytes(np.concatenate([pad, np.asarray(sa.pcm, dtype=np.float32) / 32768.0, pad]), 16000)
            if pcm is not None or (sa is not None and sa.rate == 8000):
                audio.input = sttinput.INPUT_LISTENING
                return self._pool_wav(pcm if pcm is not None else sa.pcm)
            return None
        audio.input = ""
        return audio

    def pool_word(self, sid: str = "") -> dict:
        """The pool as a station hears it in its state answer (#639 phase 2): on (it may hand clips over and claim
        some), worker (its whisper may claim), and ready: how many workers other than its own whisper could take a
        context clip now (a station hands one over at once only when one could)."""
        reg = self.hub.workers
        try:
            word = self.sttpool.word(sid, avoid=self._guard_avoid())
        except Exception:  # noqa: BLE001 - none
            word = {"ready": 0, "max_s": 0.0, "gpu_idle": False, "gpu_idle_n": 0}
        return {"on": reg.enabled(sttpool.LOW), "worker": reg.stations_on(sid), **word}

    # -- a heard mayday's second model (#1664): the other model on the GPU, else AWS ----------------------------------

    def _mayday_steps(self, tid: str, info: dict) -> list:
        return [self._mayday_gpu, *super()._mayday_steps(tid, info)]

    def _mayday_gpu(self, tid: str, info: dict):
        """A model a ready GPU worker has loaded and that didn't write the text, ahead of the queue (URGENT). A GPU
        busy with a background clip refuses it for a moment: tried again, briefly, before AWS."""
        writer = sttpool.model_id(info["model"].split(" (")[0])
        loaded = [m for w in list(self.sttpool.workers.values()) if w.kind == "gpu" for m in w.models]
        model = next((m for m in loaded if sttpool.model_id(m) != writer
                      and not alarms.WEAK_MODEL.search(sttpool.model_id(m))), "")
        item = self._find(tid)[0]
        pcm = self._catchup_pcm(tid, info["key"], info["source"]) if model and item is not None else None
        if pcm is None:
            return False

        def done(job: sttpool.Job, res: dict) -> None:
            if self._model_id(res.get("model")) == writer:      # (the model is a preference: the first again is no
                self._mayday_next(tid, "gpu")                   # second opinion)
            else:
                self._mayday_heard(tid, str(res.get("text") or ""),
                                   sttpool.model_label(str(res.get("model") or ""), job.worker, "gpu"), "gpu")
            self.sync()
        job = sttpool.Job(f"{tid}~alarm", URGENT, info["key"], "traffic", len(pcm) / 8000.0, audio_wait=True,
                          audio=self._pool_audio_of(tid, None, pcm), on_done=done,
                          on_fallback=lambda job, why: self._mayday_next(tid, "gpu"), forced=True, gpu_only=True,
                          avoid=frozenset(self._guard_avoid()), extra={"clip": tid})
        self._pool_models(job, item, info["key"])
        job.model = model
        for again in range(4):
            if self.sttpool.submit(job):
                silent = threading.Timer(proof.GPU_WAIT_S, self._mayday_next, (tid,))   # (AWS beside it then)
                silent.daemon = True
                silent.start()
                return "gpu"
            if again == 3 or self._stopping.wait(0.5):
                break
        return False

    def _pool_clip(self, item, key: str, wav: bytes | None, cls_name=None, fresh: bool = True) -> None:
        """A clip a station handed to the pool (#639 phase 2: its whisper too busy to keep it, or the station stopping):
        shown as transcribing, a pool job (any worker: a GPU worker first, then an idle station's whisper), and when
        none takes it, the next way (_pool_elsewhere). Never dropped. fresh=False: one the pool held before a restart."""
        from sizeup.transcribe import wav_pcm
        page = None if isinstance(item, Traffic) else item
        pcm = wav_pcm(wav, getattr(item, "voice_offset_s", 0.0) if page is not None else 0.0) if wav else None
        cls = self._pool_class(item, key)
        eng = self._hub_engine(key)
        if pcm is not None and (eng == sttroute.AUTO or sttroute.is_pin(eng)):
            # its channel's engine decides (#896): Auto · priority, a pinned GPU worker, pinned AWS go their own order
            # (then AWS, then the station's whisper), never the generic pool's
            if page is None:
                item.__dict__.pop("transcript_pending", None)
            return self._aws_start(item, pcm, key)
        if pcm is not None and eng == sttroute.AUTO_NORM:     # Auto · normal handed over (its whisper behind): a GPU
            self._norm_first(item, pcm, key, cls, str(getattr(item, "origin_station", "") or self.clip_origin),
                             handed=True)                    # after the priority work, else another station, AWS
            return
        if fresh:
            item.status, item.raw, item.confidence, item.model = "pending", "", None, sttpool.PENDING_MODEL
            item.stt = "pool"
            if page is None:
                item.__dict__.pop("transcript_pending", None)
                self._transcribed(item)
            else:
                self._save_page(item)
                self._stt_row(item.id, "pending", sttpool.PENDING_MODEL)
        try:                                      # (its vocab_v: the term list in this very prompt, or none)
            prompt, vocab_v = self._pool_prompt_v(item)
        except Exception:  # noqa: BLE001 - no prompt is still a transcript
            prompt, vocab_v = "", ""
        seconds = len(pcm) / 8000.0 if pcm is not None else max(0.0, float(item.end) - float(item.start))
        origin = str(getattr(item, "origin_station", "") or self.clip_origin)
        # Auto · background (#896): its station couldn't start it in time: another station that can, else an idle GPU
        # (overflow), else AWS within its budget, else back to its own station's queue (_bg_place)
        bg = self._hub_engine(key) == sttroute.AUTO_BG
        place = ("", "")
        if bg:
            self.stt_routes.start(item.id, sttroute.mode_label(sttroute.AUTO_BG))
            self.stt_routes.note(item.id, f"station {origin}" if origin else "station", "behind its budget")
            budget = sttroute.bg_budget(cls)
            kind, wid, est = self.sttpool.bg_place(cls, seconds, origin, budget, self._guard_avoid())
            if not kind:
                return self._bg_elsewhere(item, page, pcm, key, cls, "no station can start it in time and no GPU is "
                                          f"free (best wait {est:.0f} s)" if est >= 0 else "no station or GPU free")
            place = (kind, wid)
        job = sttpool.Job(item.id, cls, key, "page" if page is not None else "traffic", seconds,
                          audio_wait=True, audio=self._pool_audio_of(item.id, page, pcm), on_done=self._pool_done,
                          on_fallback=self._pool_fallback, prompt=prompt, clip_end=self._hub_time(getattr(item, "end", None)),
                          forced=bg, bg=bg, gpu_only=place[0] == "gpu",
                          extra={"pcm": pcm, "page": page, "handed": True, "origin": origin, "vocab_v": vocab_v,
                                 **self._log_item(item),
                                 **({"station_only": True, "claim_wait": budget} if place[0] == "station" else {}),
                                 **({"overflow": True} if place[0] == "gpu" else {})})
        if place[0] != "station":
            self._pool_models(job, item, key)
        if not self.sttpool.submit(job):
            return self._pool_elsewhere(job, "busy with priority work" if bg else "no pool worker could take it now")
        if place[0]:
            self._bg_count(item.id, place[0])
        self.stt_routes.choose(item.id, "GPU" if place[0] == "gpu" else "stations" if place[0] else "pool")
        self.sync()

    def _bg_count(self, cid: str, how: str, mode: str = "") -> None:
        """Auto · background's hand-overs and Auto · normal's clips, where each went last (Health: the overflow rate;
        #896): one entry per clip, its last step (a station that fell back to the GPU counts once, as gpu). mode: "norm"
        for Auto · normal (else the clip's own, once set)."""
        now = time.time()
        with self._bg_lock:
            d = self._bg_placed
            was = d.pop(cid, None)
            d[cid] = (now, how, mode or (was[2] if was is not None and len(was) > 2 else "bg"))
            while d and now - next(iter(d.values()))[0] > 3600.0:
                d.pop(next(iter(d)))

    def bg_health(self) -> dict:
        """Health: the last hour's background hand-overs by where each clip went (station, gpu = overflow, aws, back to
        its station), each pooled station's estimated wait for a new clip, and the budgets."""
        now = time.time()
        out: dict[str, int] = {}
        norm: dict[str, int] = {}
        with self._bg_lock:
            rows = list(self._bg_placed.values())
        for at, how, mode in rows:
            if now - at <= 3600.0:
                d = norm if mode == "norm" else out
                d[how] = d.get(how, 0) + 1
        return {"h": out, "norm_h": norm, "norm_gpu_budget_s": sttroute.NORM_GPU_BUDGET_S,
                "stations": self.sttpool.station_waits(), "budget_s": sttroute.BG_BUDGET_S,
                "budgets": {"low": sttroute.BG_BUDGET_S, "context": sttroute.BG_BUDGET_FAST_S,
                            "live": sttroute.BG_BUDGET_LIVE_S}}

    def _bg_aws_ok(self, key: str) -> bool:
        """AWS for background work: it can take the clip, and its month (the context pool for another P25 system's
        talkgroup, ours else) is under CATCHUP_AWS_PCT: the rest is for what is heard live."""
        from sizeup.transcribe import is_context
        if self.aws is None or not self.aws.available(key)[0]:
            return False
        try:
            b = self.aws.context_budget() if is_context(key) else self.aws.budget()
            return float(b.get("pct") or 0.0) < app_mod.CATCHUP_AWS_PCT
        except Exception:  # noqa: BLE001 - no word on the budget: not for background
            return False

    def _station_own_wait(self) -> float | None:
        """Its own station's whisper's estimated wait for a new clip (its last report: the clips of ours and the context
        alert and low ones waiting, x its time per clip), None with no word."""
        if not self.hub.connected():
            return None
        q = (_part(self.hub.status, "health") or {}).get("stt_queue")
        if not isinstance(q, dict):
            return None
        n = sum(int(q.get(k) or 0) for k in ("live", "rerun", "context", "low"))
        return n * float(q.get("service_s") or 16.0)

    def _norm_first(self, item, pcm, key: str, cls, origin: str = "", handed: bool = False) -> bool:
        """Auto · normal: a GPU worker when one can start it within NORM_GPU_BUDGET_S (queued after every priority clip,
        before background work: sttpool.rank), else _norm_rest. Always on its way (True)."""
        if self.sttpool.has(item.id):                # (already on its way: never twice)
            return True
        self.stt_routes.start(item.id, sttroute.mode_label(sttroute.AUTO_NORM))
        avoid = self._guard_avoid()
        ok, why, _est = self.sttpool.norm_place(len(pcm) / 8000.0, avoid, sttroute.NORM_GPU_BUDGET_S)
        if ok and self._pool_submit(item, pcm, key, cls, forced=True, gpu_only=True, norm=True, avoid=avoid,
                                    more={"claim_wait": sttroute.NORM_GPU_BUDGET_S, "origin": origin,
                                          **({"handed": True} if handed else {})}):
            self._bg_count(item.id, "gpu", "norm")
            return True
        self.stt_routes.note(item.id, "GPU", why or "couldn't take it")
        self._norm_rest(item, pcm, key, cls, origin=origin, own=not handed)
        return True

    def _norm_rest(self, item, pcm, key: str, cls, origin: str = "", own: bool = True) -> None:
        """Auto · normal past the GPU: its own station's whisper when it can start it within NORM_STATION_BUDGET_S
        (own: not when it handed the clip over, behind), else a pooled station that can, else AWS within its budget,
        else back to its own station's queue. Never dropped."""
        page = None if isinstance(item, Traffic) else item
        origin = origin or self.clip_origin
        if not (getattr(item, "raw", "") or getattr(item, "text", "")):     # (its row shown first: transcribing)
            item.status, item.raw, item.confidence, item.model = "pending", "", None, sttpool.PENDING_MODEL
            if page is None:
                item.__dict__.pop("transcript_pending", None)
                self._transcribed(item)
            else:
                self._save_page(item)
                self._stt_row(item.id, "pending", sttpool.PENDING_MODEL)
        mine = self._station_own_wait() if own else None
        if mine is not None and mine <= sttroute.NORM_STATION_BUDGET_S:
            self._bg_count(item.id, "station", "norm")
            item.stt = ""
            if page is None:
                item.__dict__.pop("transcript_pending", None)
            self._stt_state(item, item.id, "pending", WHISPER_FALLBACK_STATION)
            self._bg_to_station(item.id, key)
            return self.sync()
        if own:
            self.stt_routes.note(item.id, f"station {origin}" if origin else "station",
                                 f"behind (~{mine:.0f} s)" if mine is not None else "no word")
        kind, _wid, est = self.sttpool.bg_place(cls, len(pcm) / 8000.0 if pcm is not None else 0.0, origin,
                                                sttroute.NORM_STATION_BUDGET_S, {}, gpu=False)
        if kind == "station":
            try:                                  # (its vocab_v: the term list in this very prompt, or none)
                prompt, vocab_v = self._pool_prompt_v(item)
            except Exception:  # noqa: BLE001 - no prompt is still a transcript
                prompt, vocab_v = "", ""
            item.stt = "pool"                     # (another station's: a restart routes it again, _pool_recover)
            job = sttpool.Job(item.id, cls, key, "page" if page is not None else "traffic", len(pcm) / 8000.0,
                              audio_wait=True, audio=self._pool_audio_of(item.id, page, pcm), on_done=self._pool_done,
                              on_fallback=self._pool_fallback, prompt=prompt,
                              clip_end=self._hub_time(getattr(item, "end", None)), forced=True, norm=True,
                              extra={"pcm": pcm, "page": page, "handed": True, "origin": origin, "vocab_v": vocab_v,
                                     **self._log_item(item),
                                     "station_only": True, "claim_wait": sttroute.NORM_STATION_BUDGET_S})
            if self.sttpool.submit(job):
                self._bg_count(item.id, "station", "norm")
                self.stt_routes.choose(item.id, "stations")
                return self.sync()
        self._bg_count(item.id, "aws", "norm")     # (as the mode's: _bg_elsewhere counts its own step)
        self._bg_elsewhere(item, page, pcm, key, cls, "no station can start it in time"
                           + (f" (best wait {est:.0f} s)" if est >= 0 else ""), hop="stations")

    def _bg_elsewhere(self, item, page, pcm, key: str, cls, why: str, hop: str = "GPU") -> None:
        """Background work no station or GPU took: AWS within its budget, else back to its own station's queue. Never
        dropped."""
        if pcm is not None and self._bg_aws_ok(key):
            self.stt_routes.note(item.id, hop, why)
            self._bg_count(item.id, "aws")
            item.stt = "aws"
            self._aws_since[item.id] = time.time()
            self._aws_asked.pop(item.id, None)
            self._stt_state(item, item.id, "pending", channels_model())
            self.stt_routes.choose(item.id, "AWS")
            self.aws.submit(key, AwsJob("page" if page is not None else "traffic", item.id, key, page=page), pcm)
            return self.sync()
        self.stt_routes.note(item.id, "AWS", "over its background budget" if self.aws is not None else "not set up")
        self._bg_count(item.id, "back")
        item.stt = ""
        self._stt_state(item, item.id, "pending", WHISPER_FALLBACK_STATION)
        self._bg_to_station(item.id, key)
        self.sync()

    def _pool_elsewhere(self, job: sttpool.Job, why: str) -> None:
        """A handed-over clip no pool worker transcribed: a live one to AWS (its budget allowing), else to the station's
        whisper at live priority (it waits for a station restarting to come back); a context or catch-up one marked
        shed, so the catch-up runs it once there is room. Nothing is dropped."""
        from sizeup.stt import HIGH, LIVE, SHED, URGENT
        page = job.extra.get("page")
        item = page if job.kind == "page" else self._job_item(job)
        if item is None or getattr(item, "raw", "") or getattr(item, "text", "") or \
                getattr(item, "status", "") not in ("pending", "remote"):
            return
        self.stt_routes.note(job.id, job.worker or "GPU", _short_why(why, job.worker))
        if job.bg:                                 # Auto · background: a station's fell back: an idle GPU (overflow) ...
            if job.extra.get("station_only"):
                kind, _wid, _est = self.sttpool.bg_place(job.cls, job.seconds, str(job.extra.get("origin") or ""),
                                                         0.0, self._guard_avoid(), stations=False)
                if kind == "gpu":
                    extra = {k: v for k, v in job.extra.items() if k not in ("station_only", "claim_wait", "fell", "kind")}
                    again = sttpool.Job(job.id, job.cls, job.channel, job.kind, job.seconds, audio_wait=True,
                                        audio=job.audio, on_done=self._pool_done, on_fallback=self._pool_fallback,
                                        prompt=job.prompt, clip_end=job.clip_end, forced=True, bg=True, gpu_only=True,
                                        model=job.model, context=list(job.context), plain=list(job.plain),
                                        extra={**extra, "overflow": True})
                    if not job.model:
                        self._pool_models(again, item, job.channel)
                    if self.sttpool.submit(again):
                        self._bg_count(job.id, "gpu")
                        self.stt_routes.choose(job.id, "GPU")
                        return self.sync()
            # ... else AWS within its budget, else back to its station
            self.hub.log(f"stt pool: background {job.kind} {job.id}: {why}: AWS within its budget, else its station")
            return self._bg_elsewhere(item, page, job.extra.get("pcm"), job.channel, job.cls, "")
        if job.cls in (URGENT, HIGH, LIVE):         # (a context class never at live priority, never past the
                                                   # catch-up's own AWS cap: the catch-up takes it, CATCHUP_AWS_PCT)
            item.stt = "aws"                       # (the AWS path's sweep and a hub restart know it from here)
            if job.extra.get("pcm") is not None and self.aws is not None and self.aws.available(job.channel)[0]:
                self.hub.log(f"stt pool: {job.kind} {job.id}: {why}: Amazon Transcribe")
                return self._pool_to_aws(job, why)
            self.hub.log(f"stt pool: {job.kind} {job.id}: {why}: the station's whisper")
            self._aws_failed(AwsJob(job.kind, job.id, job.channel, page=page, recovered=True), f"pool: {why[:80]}")
            return self.sync()
        self.hub.log(f"stt pool: {job.kind} {job.id}: {why}: left for the catch-up")
        self._stt_state(item, job.id, "skipped", f"{sttpool.PENDING_MODEL} ({SHED}: {why[:80]}; the catch-up runs it)")
        item.stt = ""
        self.sync()

    def _pool_recover(self) -> int:
        """After a restart: what the pool held for a station (stt "pool", still pending) goes the pool's way again (the
        pool empty at start: the next way, _pool_elsewhere). How many."""
        with self._lock:
            pages = [(p, p.label) for p in self.pages if p.status == "pending" and getattr(p, "stt", "") == "pool"]
        items = pages + [(t, traffic_key(t)) for t in list(self.store.loose) + [t for i in self.store.incidents
                                                                              for t in i.traffic]
                         if t.status == "pending" and getattr(t, "stt", "") == "pool"]
        for item, key in items:
            self._pool_clip(item, key, self.audio.get(item.id), fresh=False)
        if items:
            self.hub.log(f"hub: after the restart, {len(items)} clip(s) the pool held sent on again")
        return len(items)

    def _hub_time(self, t) -> float | None:
        """A station time on the hub's clock."""
        return float(t) + float(getattr(self.hub, "skew", 0.0) or 0.0) if isinstance(t, (int, float)) else None

    def _pool_done(self, job: sttpool.Job, res: dict) -> None:
        """A GPU worker's text: judged like the station's whisper (no speech, hallucinations), the raw words kept
        (stt_runs), then the same way AWS's text goes: the page read, the transmission's text, the catch-up's row."""
        raw = str(res.get("text") or "")
        probs = [float(w[1]) for w in res.get("words") or []
                 if isinstance(w[1], (int, float)) and math.isfinite(w[1]) and 0.0 <= w[1] <= 1.0]
        conf = round(sum(probs) / len(probs), 2) if probs else None
        vocab_v = str(job.extra.get("vocab_v") or "")       # a term list in its prompt: the read-back guard too
        if str(res.get("context") or "") == "list":
            vocab_v = str(job.extra.get("list_vocab_v") or "")   # (the list's own terms, when it had some)
        elif str(res.get("context") or "") == "none":
            vocab_v = ""                                    # (decoded without the prompt: no term list in it, #1730)
        kind = str(job.extra.get("kind") or "gpu")
        # the context it was decoded with (the worker says which form; an older worker's: the prompt it was sent)
        ctx = str(res.get("context") or "") or ("prompt" if job.prompt else "none")
        prompt_v, prompt_n = sttmodels.context_version(ctx, job.prompt, job.context)
        echo = ctx == "list" and sttmodels.context_echo(raw, job.context, job.seconds)   # (its context list read back)
        # a model stuck on a phrase (sizeup/stt_quality.py's loop): discarded, the next engine takes it (never a page or
        # an urgent clip: its words, whatever they are, go now; a "mayday" said again and again is real)
        if raw and job.cls != URGENT and (echo or stt_quality.assess(raw, job.seconds) == "repeated"):
            self._stt_ran(job.id, "station-whisper" if kind == "station" else "gpu-worker", str(res.get("model") or ""),
                          raw, "echo" if echo else "loop", None, key=job.channel, item=job.extra.get("page"),
                          role="discarded",
                          queued_at=job.queued_at, engine_start=job.claimed_at, worker=job.worker, cls=job.cls,
                          clip_end=job.clip_end, prompt_v=prompt_v, prompt_n=prompt_n, ctx=ctx, want=job.model)
            what = "its context read back" if echo else "a repetition loop"
            self.hub.log(f"stt pool: {job.kind} {job.id}: {what} from {job.worker}: the next engine")
            self.sttpool.discard(job, f"{what} (discarded)")      # (the next engine on the pool's fallback thread)
            return
        # (the read-back guard on the context it had: whisper's prompt, or a llama-asr model's list, which it can echo)
        sent = job.prompt if ctx == "prompt" else ", ".join(job.context) if ctx == "list" else ""
        text, status = judge(raw, job.seconds, prompt=sent, vocab_v=(vocab_v or "list") if ctx == "list" and sent
                             else vocab_v if ctx == "prompt" else "")
        model = sttpool.model_label(str(res.get("model") or ""), job.worker, kind)
        catchup = bool(job.extra.get("catchup"))
        done_at = time.time()
        if catchup:
            changed = self._retext(job.id, text, status, conf, model, why="pool worker catch-up", quiet=True,
                                   vocab_v=vocab_v)
            self._rerun_finish(job.id, "changed" if changed or text else "same", model)
        elif job.kind == "page" and job.extra.get("page") is not None:
            page = job.extra["page"]
            page.raw, page.confidence, page.status, page.model = text, conf, status, model
            page.stt = ""
            page.vocab_v = vocab_v  # type: ignore[attr-defined]
            self._transcribed(page)
        else:
            self._retext(job.id, text, status, conf, model, why="pool worker", vocab_v=vocab_v,
                         language=str(res.get("language") or ""))
        self._aws_since.pop(job.id, None)
        self._aws_asked.pop(job.id, None)
        self.sync()
        self._stt_ran(job.id, "station-whisper" if kind == "station" else "gpu-worker", str(res.get("model") or ""),
                      raw, status, conf, key=job.channel,                                                      # (after
                      item=job.extra.get("page"), role="catchup" if catchup else "text", words=res.get("words"),  # the text)
                      queued_at=job.queued_at, engine_start=job.claimed_at, worker=job.worker,
                      prompted=stt_time.prompted(job.prompt, job.clip_end) if ctx == "prompt" else False,   # (#727)
                      wait_s=job.claimed_at - job.queued_at if job.claimed_at else None,
                      run_s=done_at - job.claimed_at if job.claimed_at else None,
                      prompt_v=prompt_v, prompt_n=prompt_n, ctx=ctx, gate=str(res.get("gate") or ""), want=job.model,
                      cls=job.cls, clip_end=job.clip_end, vocab_v=vocab_v if ctx != "none" else "",
                      bg=job.bg or job.norm, stt_input=str(getattr(job.audio, "input", "") or ""),
                      language=str(res.get("language") or ""))
        if not catchup and kind == "gpu" and status == "done" and text:
            self._maybe_challenge(job, res, text)  # (#869: the champion's own text: its challenger, maybe, in shadow)

    def _pool_fallback(self, job: sttpool.Job, why: str) -> None:
        """No text from the pool in time: an AWS-channel clip the AWS way (and the station's whisper if AWS can't). A
        catch-up clip: back to the catch-up, no try burnt, when nobody took it (no worker, unclaimed, handed back); a
        lease lost or a result that couldn't be applied is a failed try on its row (a clip that kills workers ends)."""
        if job.extra.get("catchup"):
            if job.extra.get("fell") in ("lease", "error", "discarded"):
                self.hub.log(f"stt pool: catch-up {job.id}: {why}: a failed try")
                self._rerun_finish(job.id, f"failed: GPU worker: {why[:80]}")     # ("; catch-up try N": its note)
                return self.sync()
            self.hub.log(f"stt pool: catch-up {job.id}: {why}: back to the catch-up")
            self._rerun_note.pop(job.id, None)
            self.catchup.forget(job.id)
            return
        if job.worker and job.extra.get("kind") == "gpu" and sttpool.priority(job) and job.extra.get("fell") in (
                "lease", "error", "released") and not re.search(r"went (gaming|paused)|shutdown|stopping", why):
            self.stt_engines.add(job.worker, None, ok=False, gpu=True,      # (the latency guard's failures: #878)
                                 priority=job.cls in sttruns.TARGET_CLASSES + (LIVE_CLS,))
        if job.norm:                               # Auto · normal: its GPU (or its station placement) didn't: on its way
            page = job.extra.get("page")
            item = page if job.kind == "page" else self._job_item(job)
            if item is None or getattr(item, "raw", "") or getattr(item, "text", ""):
                return
            self.stt_routes.note(job.id, "stations" if job.extra.get("station_only") else job.worker or "GPU",
                                 _short_why(why, job.worker))
            if job.extra.get("station_only"):
                self._bg_count(job.id, "aws", "norm")
                return self._bg_elsewhere(item, page, job.extra.get("pcm"), job.channel, job.cls, why, hop="stations")
            return self._norm_rest(item, job.extra.get("pcm"), job.channel, job.cls,
                                   origin=str(job.extra.get("origin") or ""), own=not job.extra.get("handed"))
        if job.extra.get("handed"):               # a station handed it over (busy, or restarting): the next way on
            return self._pool_elsewhere(job, why)
        self.stt_routes.note(job.id, job.worker or job.pin.removeprefix(STATION_PREFIX) or "GPU", _short_why(why, job.worker))
        self.hub.log(f"stt pool: {job.kind} {job.id}: {why}: Amazon Transcribe")
        self._pool_to_aws(job, why)

    def _pool_to_aws(self, job: sttpool.Job, why: str) -> None:
        """The AWS path for a clip that was the pool's (its row already says it is transcribing): AWS if it can take
        it, else _aws_failed (the station's whisper, or "transcription failed")."""
        page = job.extra.get("page")
        item = page if job.kind == "page" else self._job_item(job)
        if item is None:
            return
        if (getattr(item, "raw", "") or getattr(item, "text", "")
                or getattr(item, "status", "") not in ("pending", "remote")):
            return                                 # its text came meanwhile
        aws_job = AwsJob(job.kind, job.id, job.channel, page=page)
        ok, awhy = self.aws.available(job.channel) if self.aws is not None else \
            (False, "Amazon Transcribe isn't set up on the hub")
        if not ok:
            self.stt_routes.note(job.id, "AWS", awhy)
            self._aws_failed(aws_job, f"GPU worker: {why[:80]}; {awhy}")
            return self.sync()
        self._aws_since[job.id] = time.time()
        self._aws_asked.pop(job.id, None)
        self._stt_state(item, job.id, "pending", channels_model())
        self.stt_routes.choose(job.id, "AWS")
        self.aws.submit(job.channel, aws_job, job.extra["pcm"])
        self.sync()

    def _catchup_route(self, key: str) -> str:
        """The GPU pool first for a shed clip while a worker is ready (#639), else as before (AWS on a context channel
        with budget, else the station's whisper)."""
        how = super()._catchup_route(key)
        # (a worker other than the clip's own station: its own whisper takes its own clips the catch-up's way, with its
        # quiet spell and its idleness rules)
        if how and getattr(self, "sttpool", None) is not None and self.sttpool.ready(CATCHUP, origin=self.clip_origin)[0]:
            return "pool"
        return how

    def _catchup_pool(self, row: dict) -> tuple[bool, str]:
        """One shed clip to the GPU pool (quiet: old words alert nothing). (sent, why it never can be)."""
        cid, key = str(row.get("id") or ""), str(row.get("key") or "")
        if not CLIP_ID.fullmatch(cid) or self.sttpool.has(cid):
            return False, ""
        pcm = self._catchup_pcm(cid, key, str(row.get("source") or ""))
        if pcm is None:
            return False, "no recording"
        item = self._find(cid)[0]
        try:                                      # (its vocab_v: the term list in this very prompt, or none)
            prompt, vocab_v = self._pool_prompt_v(item)
        except Exception:  # noqa: BLE001 - no prompt is still a transcript
            prompt, vocab_v = "", ""
        end = row.get("start")
        job = sttpool.Job(cid, CATCHUP, key, "traffic", len(pcm) / 8000.0, audio_wait=True, audio=self._pool_audio_of(cid, None, pcm),
                          on_done=self._pool_done, on_fallback=self._pool_fallback, prompt=prompt,
                          clip_end=self._hub_time(float(end) + float(row.get("seconds") or 0.0))
                          if isinstance(end, (int, float)) else None,
                          bg=True,       # (#878: on a GPU only while no priority work is there)
                          extra={"pcm": pcm, "catchup": True, "origin": self.clip_origin, "vocab_v": vocab_v})
        if item is not None:
            self._pool_models(job, item, key)
        self._rerun_note[cid] = CATCHUP_NOTE
        if not self.sttpool.submit(job):
            self._rerun_note.pop(cid, None)
            return False, ""
        return True, ""

    def _stt_ran(self, cid: str, engine: str, model: str, text: str, status: str, conf, *, key: str = "", item=None,
                 prompted: bool | None = None,
                 role: str = "text", words=None, queued_at=None, engine_start=None, worker: str = "", prompt_v: str = "",
                 cls=None, clip_end=None, wait_s=None, run_s=None, vocab_v: str | None = None, bg: bool = False,
                 stt_input: str | None = None, prompt_n: int | None = None, ctx: str = "", gate: str = "",
                 want: str = "", language: str = "") -> None:
        """A transcript as an engine wrote it, kept (sizeup/sttruns.py), and its latency (transmission end -> text
        here) counted for Health when it is the text of record, per channel and per engine (the GPU workers' latency
        guard: sizeup/sttroute.py; bg: background work, never the guard's). The text of record's way (its route:
        "auto·priority: gpu-pc → AWS (gpu-pc: gaming)") goes with the run and on its row. Never in the way of the
        transcript. stt_input: the audio it heard (#678; None: the engine's own, sttruns.engine_input)."""
        try:
            if item is None:
                item = self._find(cid)[0]
            if status == stt_quality.UNCLEAR and not text:      # (the item's text is "": the engine's words, kept apart)
                text = str(getattr(item, "unclear_text", "") or "")
            elif status == "done" and text and stt_quality.assess(text, App._clip_seconds(item) if item is not None
                                                                   else None, language, model):
                status = stt_quality.UNCLEAR                    # (a loop, noise: the run says so, with its engine)
            if (copies := self.hub.copies) is not None:       # (did it have words: sizeup/cloud/copies.py, only queued)
                copies.texted(cid, status, bool(text and text.strip()))
            if not key and item is not None:
                key = traffic_key(item) if isinstance(item, Traffic) else str(getattr(item, "label", "") or "")
            if clip_end is None and item is not None:
                clip_end = self._hub_time(getattr(item, "end", None))
            if cls is None and item is not None:
                cls = self._pool_class(item, key)
            check = self._time_check(key, item, text, clip_end, engine, prompted)
            now = time.time()
            if not self._may_write_audio():      # a standby (or a lease running out) writes nothing (#501)
                return
            corr = self._vocab_fix(key, text)
            if vocab_v is None:                  # (the item's own: whisper's prompt or AWS's stream, sizeup/stt_terms.py)
                vocab_v = str(getattr(item, "vocab_v", "") or "")
            route = ""
            if role == "text":
                name = sttroute.engine_name(engine, worker or (f"{STATION_PREFIX}{self.clip_origin}"
                                                               if engine == "station-whisper" and self.clip_origin else ""))
                route = self.stt_routes.finish(cid, name)
                if clip_end is not None:
                    self.stt_engines.add(name, now - clip_end, ok=True, gpu=engine == "gpu-worker",
                                         priority=not bg and cls is not None and cls in sttruns.TARGET_CLASSES + (LIVE_CLS,),
                                         engine_s=now - queued_at if queued_at else None)   # (the guard's: queued -> text)
                if route:
                    self._stt_route_row(cid, route)
            self.stt_runs.add(cid, engine, text=text, status=status, model=model, worker=worker, prompt_v=prompt_v,
                              vocab_v=vocab_v, route=route,
                              role=role, confidence=conf if isinstance(conf, (int, float)) else None, words=words,
                              channel=key, cls=sttpool.class_key(cls) if cls is not None else "", clip_end=clip_end,
                              queued_at=queued_at, engine_start=engine_start, done_at=now, wait_s=wait_s,
                              run_s=run_s if run_s is not None else (now - engine_start if engine_start else None),
                              keyup=getattr(item, "keyup", None),     # (a cut transmission's piece, the radio's split)
                              call_id=str(getattr(item, "call_id", "") or ""), turn=getattr(item, "turn", None),
                              check=check, corr=corr,
                              input=sttruns.engine_input(engine) if stt_input is None else stt_input,
                              prompt_n=prompt_n, ctx=ctx, gate=gate, want=want)
            if role == "text" and clip_end is not None:
                self.stt_latency.add(key, engine, now - clip_end, target=cls in sttruns.TARGET_CLASSES)
        except Exception as e:  # noqa: BLE001 - bookkeeping
            self.hub.log(f"stt runs: {cid}: {type(e).__name__}")

    def _stt_route_row(self, cid: str, route: str) -> None:
        """Its route on its log row (the transcript's hover); never in the way of the transcript."""
        try:
            page = self._second_page_of(cid)
            if page is not None and page.second.get("why") and SAID not in route and not route.startswith("second "):
                route += SAID + page.second["why"]
            self.cad.comms.set_route(cid, route)
        except Exception as e:  # noqa: BLE001 - bookkeeping
            self.hub.log(f"stt route: {cid}: {type(e).__name__}")

    # -- champion and challenger (#869, sizeup/sttscore.py) -------------------------------------------------------------
    #
    # The live path uses only the champion (the channel's model). A sampled clip's champion text, once it is the text of
    # record from the champion itself on a GPU worker, gets a challenger run: the SAME audio input and the SAME context
    # (prompt, list, plain), on the challenger model, as a pool job that ranks below everything (sttpool chall): an idle
    # GPU that has the model loaded on demand (the worker's stt_models.try, never its resident plan), no LLM work, taken
    # back at once by any other work, capped per hour per channel and per worker, never AWS, never a worker's failure,
    # never _pool_submit's show path, Routes or the EngineBook. Its text never reaches the row, the API or intel: a run
    # (role "challenger") with numbers-only scores against the champion's (refs in the context sent left out).

    CHALLENGE_FAILS = 5              # a channel's challenger failing this many times in a row: not sampled for ...
    CHALLENGE_PAUSE_S = 1800.0       # ... this long

    def _chall_exec(self, fn, *args) -> None:
        """Challenger work (refs, scores, the watch) on a thread of its own, never a worker's request thread."""
        ex = self.__dict__.get("_chall_ex")
        if ex is None:
            from concurrent.futures import ThreadPoolExecutor
            ex = self.__dict__.setdefault("_chall_ex", ThreadPoolExecutor(1, thread_name_prefix="stt-challenger"))

        def run():
            try:
                fn(*args)
            except Exception as e:  # noqa: BLE001 - a sample less, never the hub's trouble (its type only: no words)
                self.hub.log(f"stt challenger: {type(e).__name__}")
        ex.submit(run)

    @staticmethod
    def _model_id(model: str) -> str:
        """A worker's model as a catalog id ("ggml-large-v3-turbo-q5_0.bin" -> "large-v3-turbo-q5_0")."""
        return str(model or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1].removeprefix("ggml-").removesuffix(".bin")

    def _maybe_challenge(self, job: sttpool.Job, res: dict, text: str) -> bool:
        """The champion's text of record just came from a GPU worker: when its channel has a challenger and this clip is
        one of its share (sttscore.sampled), the challenger is queued (on the challenger thread). True when one was."""
        ch = getattr(self, "stt_choices", None)
        c = ch.challenger_for(job.channel) if ch is not None else None
        if c is None:
            return False
        why = self.__dict__.setdefault("_chall_why", {})
        if not job.model or self._model_id(res.get("model")) != job.model:
            why[job.channel] = (time.time(), "champion not decoded on a GPU worker")
            return False                            # (only the champion's own decode: a fallback compares nothing)
        chall, pct = c
        if chall == job.model or not sttscore.sampled(job.id, chall, pct):
            return False
        if time.time() < self.__dict__.setdefault("_chall_pause", {}).get(job.channel, 0.0):
            return False
        ok, said = self.sttpool.chall_ready(job.channel, chall, job.seconds)
        if not ok:
            why[job.channel] = (time.time(), said)  # (the hover of its evidence says why none is scored: terse, no words)
            return False
        why.pop(job.channel, None)
        self._chall_exec(self._challenge_queue, job, chall, text)
        return True

    def _chall_audio(self, cid: str, page, pcm, want: str):
        """A challenger's audio: exactly the input the champion decoded (#918's input: the station's STT input at 16 kHz,
        or the 8 kHz listening clip), never the other one; None when it can't be had (a sample less)."""
        def audio(wait_s: float = 0.0) -> bytes | None:
            import numpy as np
            if want == sttinput.INPUT_SRC:
                try:
                    sa = self.read_stt_audio(cid, float(getattr(page, "voice_offset_s", 0.0) or 0.0) if page is not None
                                             else 0.0, wait_s=0.0)
                except Exception:  # noqa: BLE001 - none: a sample less
                    return None
                if sa is None or sa.input != sttinput.INPUT_SRC or sa.rate != 16000:
                    return None
                pad = np.zeros(8000, dtype=np.float32)
                return wav_bytes(np.concatenate([pad, np.asarray(sa.pcm, dtype=np.float32) / 32768.0, pad]), 16000)
            if want == sttinput.INPUT_LISTENING and pcm is not None:
                return self._pool_wav(pcm)
            return None
        audio.input = want
        return audio

    def _challenge_queue(self, champ: sttpool.Job, chall: str, text: str) -> None:
        """The challenger's job: the champion's clip, input and context, on the challenger model (sttpool chall)."""
        page = champ.extra.get("page")
        item = page if page is not None else self._find(champ.id)[0]
        if item is None:
            return
        service = "fire" if page is not None else str(self._row_source(item).get("service") or "") \
            if isinstance(item, Traffic) else ""
        want = str(getattr(champ.audio, "input", "") or "")
        job = sttpool.Job(f"{champ.id}~ch", champ.cls, champ.channel, champ.kind, champ.seconds,
                          audio=self._chall_audio(champ.id, page, champ.extra.get("pcm"), want),
                          on_done=self._challenge_done, on_fallback=self._challenge_fell, prompt=champ.prompt,
                          clip_end=champ.clip_end, model=chall, context=list(champ.context), plain=list(champ.plain),
                          chall=True, bg=True, forced=True, gpu_only=True, avoid=frozenset(self._guard_avoid()),
                          extra={"clip": champ.id, "page": page, "vocab_v": champ.extra.get("vocab_v") or "",
                                 "list_vocab_v": champ.extra.get("list_vocab_v") or "", "champ_text": text,
                                 "champ_model": champ.model, "champ_prompted": stt_time.prompted(champ.prompt,
                                                                                                 champ.clip_end),
                                 "service": service, "input": want,
                                 "ctx_names": list(champ.extra.get("ctx_names") or ()),
                                 "refs": self._challenge_refs(item, champ.channel, service, champ.clip_end)})
        self.sttpool.submit(job)

    def _challenge_refs(self, item, key: str, service: str, clip_end) -> dict:
        """What is known about a clip when it is sampled, for its scores (never kept: only the scores are): the
        aircraft near the field (airband), the channel's terms (police). The CAD's: _cad_refs, when its text comes."""
        refs: dict = {}
        if service == "air" or self._kind.get(getattr(item, "source", "")) == "airband":
            from sizeup import atc
            refs["aircraft"] = atc.spoken_callsigns(self._atc_planes(getattr(item, "source", ""), clip_end),
                                                    atc.telephony_words(), cap=30)
        if service == "police":
            ts = self._terms_for_item(item)
            refs["terms"] = list(ts.terms[:300]) if ts is not None else []
        return refs

    def _cad_refs(self, at: float, window_s: float = 900.0) -> list[str]:
        """The county CAD feed's incidents open around a time (never one a page or the radio made: those come from the
        champion's own words): their units as said ("Engine 60") and their address's number and street words."""
        rows = self.cad.store.q(
            "SELECT i.id, i.address, u.name, u.spoken FROM incidents i LEFT JOIN assignments a ON a.incident_id = i.id "
            "LEFT JOIN units u ON u.id = a.unit_id WHERE i.source = 'CAD feed' AND i.created_at <= ? AND "
            "i.created_at >= ? AND (i.closed_at IS NULL OR i.closed_at >= ?) AND "
            "i.status IN ('queued', 'pending', 'active', 'closed') LIMIT 400",
            (at + window_s, at - 12 * 3600.0, at - window_s))
        out: list[str] = []
        for r in rows:
            for v in (r.get("spoken") or r.get("name"), " ".join(str(r.get("address") or "").split("@")[0].split()[:3])):
                if v and v not in out:
                    out.append(v)
        return out[:200]

    def _challenge_done(self, job: sttpool.Job, res: dict) -> None:
        self._chall_exec(self._challenge_score, job, dict(res))

    def _challenge_score(self, job: sttpool.Job, res: dict) -> None:
        """A challenger's words: kept as a run (role challenger: never the row, the API or intel; pruned with its
        transcript) with the input it heard, its vocabulary correction and its sample's scores against the champion's.
        A loop or its context read back is scored as no text; a text from another model isn't scored. Then the
        channel's promotion is watched (_challenge_watch)."""
        cid, raw = str(job.extra.get("clip") or ""), str(res.get("text") or "")
        used = self._model_id(res.get("model"))
        ctx = str(res.get("context") or "") or ("prompt" if job.prompt else "none")
        prompt_v, prompt_n = sttmodels.context_version(ctx, job.prompt, job.context)
        if raw and (stt_quality.assess(raw, job.seconds) == "repeated"
                    or (ctx == "list" and sttmodels.context_echo(raw, job.context, job.seconds))):
            text, status = "", "loop"
        else:
            sent = job.prompt if ctx == "prompt" else ", ".join(job.context) if ctx == "list" else ""
            vv = str(job.extra.get("list_vocab_v") or "") if ctx == "list" else str(job.extra.get("vocab_v") or "")
            text, status = judge(raw, job.seconds, prompt=sent,
                                 vocab_v=(vv or "list") if ctx == "list" and sent else vv if ctx == "prompt" else "")
        score = None
        self.__dict__.setdefault("_chall_fails", {})[job.channel] = 0
        item = job.extra.get("page") or self._find(cid)[0]
        if used == job.model:
            # (refs that were in the context sent never score: the ADS-B list, a talker's name, a call sign)
            sent = list(job.extra.get("ctx_names") or ())
            refs = sttscore.drop_context(dict(job.extra.get("refs") or {}), sent)
            if job.extra.get("service") in ("fire", "ems", "police") and isinstance(job.clip_end, (int, float)):
                refs["cad"] = sttscore.drop_context({"cad": self._cad_refs(float(job.clip_end))}, sent)["cad"]
            champ_text = str(job.extra.get("champ_text") or "")
            prompted = stt_time.prompted(job.prompt, job.clip_end) if ctx == "prompt" else False
            checks = (self._time_check(job.channel, item, champ_text, job.clip_end, "gpu-worker",
                                       bool(job.extra.get("champ_prompted"))) if champ_text else None,
                      self._time_check(job.channel, item, text, job.clip_end, "gpu-worker", prompted) if text else None)
            score = sttscore.sample(str(job.extra.get("service") or ""), champ_text, text, refs, checks)
            score.update(champion=str(job.extra.get("champ_model") or ""), challenger=job.model)
        done_at = time.time()
        self.stt_runs.add(cid, "gpu-worker", text=raw, status=status, model=used, worker=job.worker,
                          prompt_v=prompt_v, prompt_n=prompt_n, ctx=ctx, want=job.model, role="challenger",
                          channel=job.channel, cls="challenger", clip_end=job.clip_end, queued_at=job.queued_at,
                          engine_start=job.claimed_at, done_at=done_at, score=score, gate=str(res.get("gate") or ""),
                          run_s=done_at - job.claimed_at if job.claimed_at else None,
                          input=str(job.extra.get("input") or ""), corr=self._vocab_fix(job.channel, text))
        if score is not None:
            self._challenge_watch(job.channel)

    def _challenge_fell(self, job: sttpool.Job, why: str) -> None:
        """A challenger's run that didn't happen: a sample less (never AWS, never the station). One that failed on a
        worker (a lease lost, an error) counts toward the channel's pause: CHALLENGE_FAILS in a row and it isn't sampled
        for CHALLENGE_PAUSE_S. Taken back (preempted), not loaded, the LLM busy: no failure."""
        if job.extra.get("fell") in ("lease", "error"):
            fails = self.__dict__.setdefault("_chall_fails", {})
            fails[job.channel] = fails.get(job.channel, 0) + 1
            if fails[job.channel] >= self.CHALLENGE_FAILS:
                fails[job.channel] = 0
                self.__dict__.setdefault("_chall_pause", {})[job.channel] = time.time() + self.CHALLENGE_PAUSE_S
                self.hub.log(f"stt challenger: {job.channel}: {self.CHALLENGE_FAILS} failed in a row: not sampled for "
                             f"{self.CHALLENGE_PAUSE_S / 60:.0f} min")

    def challenge_board(self, key: str) -> dict:
        """A channel's champion and challenger: the current pair's samples (this NORM's) compared (sttscore.compare),
        people's edits scored in, the promotion being watched, and whether a promote has its evidence (promote_ok)."""
        ch = self.stt_choices
        c = ch.challenger_for(key)
        service = ch.service_of(key)
        champ = ch.model_for(key, service)
        promoted = ch.promoted(key)
        rolled = (ch.settings().get(key) or {}).get("rolled_back") or {}
        # (the current pair's samples only: since its promotion, and never the evidence a rollback reversed)
        since = max(float(promoted.get("at") or 0.0), float(rolled.get("at") or 0.0) if isinstance(rolled, dict) else 0.0)
        rows = [r for r in self.stt_runs.challenges(key, since)
                if c is not None and r["want"] == c[0] and r["score"].get("champion") == champ
                and r["score"].get("norm") == sttscore.NORM]
        edits = self._corrections([r["clip_id"] for r in rows])
        samples = []
        for r in rows:
            s = r["score"]
            if r["clip_id"] in edits:           # (the champion's text of record by its catalog id; a loop: no text)
                champ_text = next((str(x.get("text") or "") for x in reversed(self.stt_runs.of(r["clip_id"]))
                                   if x.get("role") == "text" and self._model_id(x.get("model")) == champ), "")
                s = sttscore.with_edit(s, champ_text, "" if r.get("status") == "loop" else r["text"],
                                       edits[r["clip_id"]])
            samples.append(s)
        out = sttscore.compare(samples)
        out.update(key=key, champion=champ, challenger=c[0] if c else "", pct=c[1] if c else 0.0,
                   domain=sttscore.DOMAINS.get(service, "other"),
                   promoted=promoted, rolled_back=(ch.settings().get(key) or {}).get("rolled_back") or {},
                   edits=sum(1 for r in rows if r["clip_id"] in edits), norm=sttscore.NORM,
                   paused=self.__dict__.get("_chall_pause", {}).get(key, 0.0) > time.time(),
                   why=self._chall_why_of(key))
        ok, said = sttscore.promote_ok(out)
        out.update(promote_ok=ok, evidence=said,
                   min_n=sttscore.MIN_N_PROMOTE.get(out["domain"], sttscore.MIN_N_PROMOTE["other"]))
        return out

    CHALL_WHY_S = 3600.0

    def _chall_why_of(self, key: str) -> str:
        """Why this channel's challenger last wasn't queued (an hour at most; "" none): for the hover when n stays 0."""
        at, said = self.__dict__.get("_chall_why", {}).get(key, (0.0, ""))
        return said if said and time.time() - at < self.CHALL_WHY_S else ""

    def _challenge_boards(self) -> list[dict]:
        """Every channel with a challenger, or a promotion being watched: its board (challenge_board)."""
        out = []
        for key, v in sorted(self.stt_choices.settings().items()):
            if v.get("challenger") or v.get("promoted") or v.get("rolled_back"):
                try:
                    out.append(self.challenge_board(key))
                except Exception as e:  # noqa: BLE001 - one channel's board never hides the others
                    self.hub.log(f"stt challenger: {key}: board: {type(e).__name__}")
        return out

    def _corrections(self, ids: list[str]) -> dict[str, str]:
        """People's corrections (sizeup/cad/sttfix.py) of these clips: {clip id: the words as said}."""
        out: dict[str, str] = {}
        for i in range(0, len(ids), 400):
            part = ids[i:i + 400]
            try:
                rows = self.cad.store.q(f"SELECT traffic_id, corrected FROM stt_corrections WHERE traffic_id IN "
                                        f"({', '.join('?' * len(part))})", tuple(part))
            except Exception:  # noqa: BLE001 - no corrections table yet: none
                return out
            out.update({r["traffic_id"]: r["corrected"] for r in rows if r.get("corrected")})
        return out

    def stt_promote(self, key: str, operator: str, confirm: bool = False) -> dict:
        """An admin's promote (#869): the channel's challenger becomes its champion, only on evidence (sttscore.promote_ok:
        enough samples of its domain and the verdict "challenger better"), shown before it is confirmed ({confirm:
        evidence} without confirm). Intel is told first (stt_champion_change); the API audits it. ValueError."""
        key = self.stt_choices.key_of(key)
        board = self.challenge_board(key)
        ok, said = sttscore.promote_ok(board)
        if not ok:
            raise ValueError(f"not enough evidence to promote: {said}")
        if not confirm:
            return {"confirm": said, "board": board}
        old, new = self.stt_choices.promote(       # (the pair the evidence was for; intel told before it is stored)
            key, why=f"by {operator}" if operator else "", expect=(board["champion"], board["challenger"]),
            before=lambda k, was, to: self.stt_champion_change(k, was, to, operator, "promote"))
        return {"old": old, "new": new, "evidence": said}

    def _challenge_watch(self, key: str) -> None:
        """After a promotion the model it replaced runs as the challenger: the two are compared at checkpoints (n = 20,
        40, 80 ...), and when the replaced one scores better (sttscore.should_roll_back) the promotion is undone:
        intel told first (stt_champion_change), audited (System: automatic rollback), the admins notified (a push on
        the status topic) and said in the log. Only while the pair is still the promotion's."""
        ch = self.stt_choices
        p = ch.promoted(key)
        c = ch.challenger_for(key)
        if not p or c is None or c[0] != p.get("from") or ch.model_for(key, ch.service_of(key)) != p.get("to"):
            return
        nxt = self.__dict__.setdefault("_watch_next", {})
        b = self.challenge_board(key)
        if b["n"] < nxt.get((key, p.get("at")), sttscore.MIN_N):
            return
        nxt[(key, p.get("at"))] = 2 * max(b["n"], sttscore.MIN_N)
        if not sttscore.should_roll_back(b):
            return
        why = (f"{b['challenger']} scored {b['chall']:.3f} against {b['champion']}'s {b['champ']:.3f} over {b['n']} "
               f"clips since the promotion")
        got = ch.roll_back(key, why, expect_to=str(p.get("to") or ""),   # (intel told before it is stored)
                           before=lambda k, was, to: self.stt_champion_change(k, was, to, "system: automatic rollback",
                                                                              "rollback"))
        if got is None:
            return
        old, new = got
        self.hub.log(f"stt challenger: {key}: promotion rolled back: {why}")
        try:
            self.cad.settings.note("system: automatic rollback", "radios", f"stt_models/{key}/model",
                                   old.get("model") or "", new.get("model") or "")
        except Exception as e:  # noqa: BLE001 - the rollback stands; the audit is said in the log
            self.hub.log(f"stt challenger: {key}: audit: {type(e).__name__}")
        n = getattr(getattr(self, "health", None), "notifier", None)
        try:
            if n is not None and n.enabled:
                n.send(f"STT rollback: {key}", f"{key}: back to {new.get('model') or 'default'}: {why}.", priority=3,
                       tags=("warning", "sizeup"))
        except Exception as e:  # noqa: BLE001 - the rollback stands; said in the log
            self.hub.log(f"stt challenger: {key}: notify: {type(e).__name__}")

    # -- shadow evidence against AWS (#878) -------------------------------------------------------------------------
    #
    # A channel on Amazon Transcribe (pinned AWS, or Auto · normal when its clip fell to AWS) has AWS as its champion,
    # so no challenger evidence comes from it. Its GPU candidates (sttmodels.candidates: the model it would run on a GPU,
    # and its challenger) decode a sampled share of its clips in shadow, with AWS's text as the reference: the very
    # input AWS heard (the 8 kHz listening clip) and the context the pool would send. The same rules as a challenger
    # (sttpool chall: last of all, an idle GPU with the model loaded on demand, taken back by any other work, the hourly
    # caps, never AWS); a run with role "shadow" and numbers-only scores. Settings shows the evidence on the channel's
    # Radios row and a recommendation; only an admin moves a channel off AWS.

    def _maybe_shadow(self, job, text: str) -> int:
        """AWS's text of record on an AWS channel: its candidates queued in shadow for a sampled clip. How many."""
        key = job.channel
        ch = getattr(self, "stt_choices", None)
        if ch is None or not ch.catalog or getattr(self, "sttpool", None) is None:
            return 0
        if self._hub_engine(key) not in (sttroute.PIN_AWS, sttroute.AUTO_NORM) or not ch.shadow_on(key):
            return 0
        self.__dict__.setdefault("_shadow_seen", {})[key] = time.time()   # (the workers load its candidates: try)
        page = job.page if job.kind == "page" else None
        item = page if page is not None else self._find(job.id)[0]
        if item is None:
            return 0
        service = ch.service_of(key)
        if time.time() < self.__dict__.setdefault("_shadow_pause", {}).get(key, 0.0):
            return 0
        seconds = max(0.0, float(getattr(item, "end", 0.0) or 0.0) - float(getattr(item, "start", 0.0) or 0.0))
        n = 0
        for model in ch.candidates(key, service):
            if not sttscore.sampled(job.id, f"aws|{model}", sttscore.SHADOW_PCT):
                continue
            if not self.sttpool.chall_ready(key, model, seconds)[0]:
                continue                           # (checked before any audio is read: on the AWS thread, cheap)
            self._chall_exec(self._shadow_queue, item, page, key, model, text, service)
            n += 1
        return n

    def _shadow_queue(self, item, page, key: str, model: str, text: str, service: str) -> None:
        cid = str(getattr(item, "id", "") or "")
        pcm = self._rerun_pcm(item)                 # (the listening clip AWS heard: read here, never on AWS's thread)
        if pcm is None:
            return
        sj = sttpool.Job(f"{cid}~sh~{model}", self._pool_class(item, key), key, "page" if page is not None else "traffic",
                         len(pcm) / 8000.0, audio=self._chall_audio(cid, page, pcm, sttinput.INPUT_LISTENING),
                         on_done=self._shadow_done, on_fallback=self._shadow_fell,
                         clip_end=self._hub_time(getattr(item, "end", None)), chall=True, bg=True, forced=True,
                         gpu_only=True, avoid=frozenset(self._guard_avoid()),
                         extra={"clip": cid, "page": page, "ref_text": text, "service": service, "shadow": True,
                                "input": sttinput.INPUT_LISTENING})
        try:                                        # (the context the pool would send this channel's clip)
            sj.prompt, sj.extra["vocab_v"] = self._pool_prompt_v(item)
        except Exception:  # noqa: BLE001 - no prompt is still a run
            sj.prompt = ""
        self._pool_models(sj, item, key)
        sj.model = model
        self.sttpool.submit(sj)

    def _shadow_fell(self, job: sttpool.Job, why: str) -> None:
        """A shadow run that didn't happen: a sample less. Failures on the worker count toward the channel's own shadow
        pause (never its challenger's)."""
        if job.extra.get("fell") in ("lease", "error"):
            fails = self.__dict__.setdefault("_shadow_fails", {})
            fails[job.channel] = fails.get(job.channel, 0) + 1
            if fails[job.channel] >= self.CHALLENGE_FAILS:
                fails[job.channel] = 0
                self.__dict__.setdefault("_shadow_pause", {})[job.channel] = time.time() + self.CHALLENGE_PAUSE_S
                self.hub.log(f"stt shadow: {job.channel}: {self.CHALLENGE_FAILS} failed in a row: not sampled for "
                             f"{self.CHALLENGE_PAUSE_S / 60:.0f} min")

    def _shadow_done(self, job: sttpool.Job, res: dict) -> None:
        self._chall_exec(self._shadow_score, job, dict(res))

    def _shadow_score(self, job: sttpool.Job, res: dict) -> None:
        """A GPU candidate's words on an AWS channel's clip: a run (role shadow: never the row, the API or intel) with
        the input it heard, its correction and its sample's scores against AWS's text."""
        cid, raw = str(job.extra.get("clip") or ""), str(res.get("text") or "")
        used = self._model_id(res.get("model"))
        ctx = str(res.get("context") or "") or ("prompt" if job.prompt else "none")
        prompt_v, prompt_n = sttmodels.context_version(ctx, job.prompt, job.context)
        if raw and (stt_quality.assess(raw, job.seconds) == "repeated"
                    or (ctx == "list" and sttmodels.context_echo(raw, job.context, job.seconds))):
            text, status = "", "loop"
        else:
            sent = job.prompt if ctx == "prompt" else ", ".join(job.context) if ctx == "list" else ""
            text, status = judge(raw, job.seconds, prompt=sent, vocab_v="list" if ctx == "list" and sent else
                                 str(job.extra.get("vocab_v") or "") if ctx == "prompt" else "")
        score = None
        self.__dict__.setdefault("_shadow_fails", {})[job.channel] = 0
        item = job.extra.get("page") or self._find(cid)[0]
        if used == job.model:
            ref = str(job.extra.get("ref_text") or "")
            prompted = stt_time.prompted(job.prompt, job.clip_end) if ctx == "prompt" else False
            checks = (self._time_check(job.channel, item, ref, job.clip_end, "aws", False) if ref else None,
                      self._time_check(job.channel, item, text, job.clip_end, "gpu-worker", prompted) if text else None)
            score = sttscore.vs_reference(str(job.extra.get("service") or ""), ref, text, checks, job.context,
                                          job.prompt)
            score.update(model=job.model)
        done_at = time.time()
        self.stt_runs.add(cid, "gpu-worker", text=raw, status=status, model=used, worker=job.worker,
                          prompt_v=prompt_v, prompt_n=prompt_n, ctx=ctx, want=job.model, role="shadow",
                          channel=job.channel, cls="shadow", clip_end=job.clip_end, queued_at=job.queued_at,
                          engine_start=job.claimed_at, done_at=done_at, score=score, gate=str(res.get("gate") or ""),
                          run_s=done_at - job.claimed_at if job.claimed_at else None,
                          input=str(job.extra.get("input") or ""), corr=self._vocab_fix(job.channel, text))

    def shadow_board(self, key: str, days: float = 30.0) -> dict:
        """An AWS channel's shadow evidence (#878): per GPU candidate, its samples against AWS (sttscore.shadow_summary,
        people's corrections scored in for both sides), and whether shadowing is on."""
        ch = self.stt_choices
        rows = [r for r in self.stt_runs.challenges(key, time.time() - days * 86400.0, role="shadow")
                if r["score"].get("norm") == sttscore.NORM]
        edits = self._corrections(sorted({r["clip_id"] for r in rows}))
        models: dict = {}
        for r in rows:
            models.setdefault(r["want"], []).append(r)
        out = []
        for m, rs in sorted(models.items()):
            pairs = []
            for r in rs:
                e = edits.get(r["clip_id"])
                if e:
                    a = sttscore.wer(e, self.stt_runs.text_of(r["clip_id"], channels_model()))
                    c = sttscore.wer(e, r["text"])
                    if a is not None and c is not None:
                        pairs.append((min(1.0, a), min(1.0, c)))
            out.append(dict(sttscore.shadow_summary([r["score"] for r in rs], pairs), model=m))
        return {"key": key, "on": ch.shadow_on(key), "models": out, "pct": sttscore.SHADOW_PCT,
                "min_n": sttscore.MIN_N_SHADOW}

    def _shadow_boards(self) -> list[dict]:
        """Every channel with shadow runs in the last 30 days, or AWS clips sampled in the last hour: its board."""
        keys = set(self.stt_runs.shadow_channels(time.time() - 30 * 86400.0))
        keys |= {k for k, at in self.__dict__.get("_shadow_seen", {}).items() if time.time() - at <= 3600.0}
        out = []
        for key in sorted(keys):
            try:
                out.append(self.shadow_board(key))
            except Exception as e:  # noqa: BLE001 - one channel's board never hides the others
                self.hub.log(f"stt shadow: {key}: board: {type(e).__name__}")
        return out

    def _time_check(self, key: str, item, text: str, clip_end, engine: str = "",
                    prompted: bool | None = None) -> stt_time.Check | None:
        """The dispatcher's trailing time (#727, sizeup/stt_time.py) on a configured channel, the dispatcher's (or a
        talker-less) transmission only: kept with the run, the raw text never changed. None: not checked (no clip
        found here, no end). prompted: the engine's prompt carried the clip's time (a GPU worker's: from its job's
        prompt); None: the station's whisper says so on the clip (stt_prompt_time), any other engine had none. Never in
        the way of the run: a failure is no check."""
        try:
            if item is None or not text or not stt_time.applies(key, str(getattr(item, "unit", "") or ""),
                                                                 self.cfg.stt_time_channels):
                return None
            if prompted is None:
                prompted = engine == "station-whisper" and bool(getattr(item, "stt_prompt_time", False))
            return stt_time.check(text, clip_end, prompted=bool(prompted))
        except Exception as e:  # noqa: BLE001 - bookkeeping
            self.hub.log(f"stt runs: trailing time: {type(e).__name__}")
            return None

    def _vocab_fix(self, key: str, text: str):
        """The post-ASR vocabulary correction of an engine's raw text on its channel (#879, sizeup/stt_correct.py):
        kept with the run, the raw text never changed (the text of record's is on its radio log row: App._corr_put).
        None: not on there (or no list); v PENDING: its list's matcher not built yet. Never on a standby."""
        if not self._may_write_audio():
            return None
        return self._corr_of(key, text)

    def _prompt_time(self, cid: str, d: dict) -> None:
        """The station's retext says whether whisper's prompt carried the clip's own time: kept on the transmission
        for its run's trailing-time check (_time_check)."""
        item = self._find(cid)[0]
        if item is not None:
            try:
                item.stt_prompt_time = bool(d.get("stt_prompt_time"))
            except AttributeError:
                pass

    def stt_time_health(self) -> dict | None:
        """Settings > Station > Health: the trailing-time match rate per channel, engine, model (and vocab_v), 24 h and
        TIME_DAYS days, a day at a time (sizeup/sttruns.py Runs.time_rates). None with nothing checked."""
        rows = self.stt_runs.time_rates()
        if not rows:
            return None
        info, names = self.cfg.p25_tg_info or {}, self.cfg.p25_talkgroups or {}
        for r in rows:                         # (a county talkgroup's name: "Fire/EMS 15")
            ch = str(r.get("channel") or "")
            n = int(ch[3:]) if ch.startswith("tg:") and ch[3:].isdigit() else None
            r["name"] = ((info.get(n) or {}).get("name") or names.get(n) or ch) if n is not None else ch
        return {"rows": rows, "rule": stt_time.RULE, "window_min": list(stt_time.WINDOW_MIN), "days": sttruns.TIME_DAYS}

    def _clips_logged(self, ids: list[str]) -> set:
        """Of these clip ids, the ones still in the radio log (a run goes with its transcript)."""
        out: set = set()
        for i in range(0, len(ids), 400):
            part = ids[i:i + 400]
            rows = self.cad.store.q(f"SELECT id FROM radio_traffic WHERE id IN ({', '.join('?' * len(part))})", tuple(part))
            out.update(r["id"] for r in rows)
        return out

    def _worker_live(self, wid: str) -> dict:
        """A worker's live state for Settings > Station > STT workers: with the speech models it has loaded (models) and
        each one it was asked for: ready, downloading, no room ... (stt_state; sizeup/sttmodels.py)."""
        w = self.sttpool.workers.get(wid)
        if w is None:
            return {"state": "offline"}
        now = self.sttpool.clock()
        lw = self.infer_lane.workers.get(wid)
        return {"state": self.sttpool.state_of(w, now), "model": w.model, "seen": w.seen, "gpu": dict(w.gpu),
                "version": w.version, "llm": lw.llm if lw is not None else "", "models": list(w.models),
                "stt_state": dict(w.stt_state), **self._update_view(wid, w.update),
                **self.stt_api.config_view(wid)}

    def _worker_gpu_total(self, wid: str) -> float | None:
        """A GPU worker's GPU memory (MB) as its last word said; None when not known."""
        w = self.sttpool.workers.get(wid)
        v = (w.gpu if w is not None else {}).get("mem_total_mb")
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None

    def _update_view(self, wid: str, update: dict) -> dict:
        """A GPU worker's self-update for Settings and Health: what it runs (update), what the hub wants it on
        (update_wanted: a sha256, "" for none) and whether that is what it runs (update_current; None: it can't say)."""
        if not update:
            return {}
        wanted = self.stt_api.wanted(wid).get("sha256", "")
        out = {"update": dict(update), "update_wanted": wanted,
               "update_current": (update.get("sha256") == wanted) if wanted and update.get("sha256") else None}
        behind = self.hub.workers.behind_of(wid, update.get("sha256") or "", wanted)     # (#1019: differing > 1 h)
        if behind:
            out["update_behind"] = behind
        failing = self.hub.workers.failing_of(wid, update, behind)     # (>24 h: Health's "update failing since")
        if failing:
            out["update_failing"] = failing
        return out

    def pool_health(self) -> dict | None:
        """Settings > Station > Health: the pool (its workers, queue, fallbacks, p50/p90) and every channel's latency.
        None while no worker was ever added and no transcript timed (nothing to show)."""
        lat = self.stt_latency.table()
        active = self.hub.workers.any() or bool(self.sttpool.workers)
        if not active and not self.sttpool.workers and not lat and self.stt_runs.health() is None:
            return None
        stats = self.sttpool.stats()
        wl = getattr(self, "worker_logs", None)
        for w in stats["workers"]:
            w |= self._update_view(w["id"], w.get("update") or {})
            if w.get("kind") != "station":
                w |= self.stt_api.config_view(w["id"])     # its settings from the hub (#968): "<rev> ✓", pending, ✗ key
            if wl is not None and w.get("kind") != "station":
                w["logs"] = wl.view(w["id"])          # its last log batch in CloudWatch, or why none goes
        return {"active": active, "settings": self.hub.workers.pool_settings(), **stats,
                "engines": self.stt_engines.table(),          # (#878: each engine's live latency, the GPU guard)
                "bg": self.bg_health(),                        # (#896: background hand-overs, the stations' waits)
                "second": self.stt_runs.picks(time.time() - 7 * 86400),   # our pages' two readings, by outcome
                "infer": self.infer_lane.stats() if self.infer_lane.any_llm() else None,
                "llm_setting": self.stt_choices.llm_panel() if self.stt_choices.llms else None,
                "latency": lat, "target": {"p50_s": sttruns.TARGET_P50_S, "p95_s": sttruns.TARGET_P95_S},
                "copies": self.stt_runs.health()}      # (stt.sqlite's copies in the bucket: unsettled since, last copy)

    # -- Settings > Radios > Channels on the station ----------------------------------------------------

    def channels_changed(self) -> None:
        super().channels_changed()
        self.channels_check(force=True)

    def channels_state(self) -> dict:
        """Settings > Radios > Channels, and the engine selector's dropdown (#875): each engine a channel can be set to,
        by its real id, with its live state (sizeup/sttroute.py)."""
        out = super().channels_state()
        try:
            out["engines"] = self.engine_options()
        except Exception as e:  # noqa: BLE001 - the static list then (radio-controls.js)
            self.hub.log(f"stt engines: {type(e).__name__}: {e}")
        return out

    def engine_options(self) -> dict:
        """{options: [{value, label, state, ok, title}], station, select_ok}: Auto · priority and Auto · background
        (where a clip goes now), this station (its whisper's queue), each GPU worker and each other station in the
        pool (its state: online, gaming, paused, cooling, offline, the latency guard), AWS (what is left of its month)
        and Compare. ok False: greyed, still selectable (the choice is kept; its fallbacks run meanwhile)."""
        pool, now = self.sttpool, self.sttpool.clock()
        sid = self.clip_origin or ""
        avoid = self._guard_avoid()
        on = bool(self.hub.workers.pool_settings()["on"])
        workers = {w.id: w for w in list(pool.workers.values())}
        gpus = sorted({*[w for w, x in workers.items() if x.kind == "gpu"],
                       *[r["id"] for r in self.hub.workers.rows() if r.get("revoked") is None]})
        aws_ok, aws_why = self.aws_ok()
        if self.aws is not None:
            b = self.aws.budget()
            left = max(0.0, float(b.get("limit_usd") or 0.0) - float(b.get("usd") or 0.0))
            aws_state = f"${left:.0f} left" if aws_ok else "off"
            aws_title = f"Amazon Transcribe: ${float(b.get('usd') or 0):.2f} of ${float(b.get('limit_usd') or 0):.0f} this month" \
                        + ("" if aws_ok else f"\nOff: {aws_why}")
        else:
            aws_state, aws_title = "not set up", "Amazon Transcribe isn't set up on the hub"
        q = (_part(self.hub.status, "health") or {}).get("stt_queue") if self.hub.connected() else None
        waiting = int(q.get("queued") or 0) if isinstance(q, dict) else None
        st_state = "offline" if not self.hub.connected() else f"{waiting} waiting" if waiting is not None else "online"
        opts = []

        def gpu_state(wid: str) -> tuple[str, bool]:
            w = workers.get(wid)
            if w is None:
                return "offline", False
            st = pool.state_of(w, now)
            if st == "online" and wid in avoid:
                return "guard", False
            return st, st == "online" and on
        ready = [w for w in gpus if gpu_state(w)[1]]
        first = ready[0] if ready else "AWS" if aws_ok else (sid or "station")
        opts.append({"value": sttroute.AUTO, "label": "Auto · priority", "state": first, "ok": True,
                     "title": "Idle GPU worker → AWS (budget, reserve) → station whisper. Never dropped"
                              + (f"\nNow: {first}" if first else "")})
        nok, nwhy, nest = pool.norm_place(0.0, avoid, sttroute.NORM_GPU_BUDGET_S)
        opts.append({"value": sttroute.AUTO_NORM, "label": "Auto · normal",
                     "state": (ready[0] if ready else "GPU") if nok else (sid or "station"), "ok": True,
                     "title": "GPU (after priority) → stations → AWS: a GPU worker that can start it within "
                              f"{sttroute.NORM_GPU_BUDGET_S:.0f} s (queued after every priority clip), else its station's "
                              f"whisper or another that can within {sttroute.NORM_STATION_BUDGET_S:.0f} s, else AWS "
                              "within its budget. Never dropped" + (f"\nNow: {nwhy}" if nwhy else "")})
        opts.append({"value": sttroute.AUTO_BG, "label": "Auto · background", "state": sid or "station", "ok": True,
                     "title": "Stations → GPU overflow → AWS: its station's whisper, another station's that can start "
                              f"it within {sttroute.BG_BUDGET_S:.0f} s, an idle GPU, AWS within its budget. Never dropped"})
        opts.append({"value": "local", "label": sid or "Station", "state": st_state, "ok": self.hub.connected(),
                     "title": f"Pinned: this station's whisper{f' ({sid})' if sid else ''}"
                              + (f"\n{waiting} clips waiting" if waiting is not None else "")})
        for wid in gpus:
            st, ok = gpu_state(wid)
            opts.append({"value": f"{sttroute.PIN}{wid}", "label": wid, "state": st, "ok": ok,
                         "title": f"Pinned: GPU worker {wid}, then Auto · priority's order"
                                  + (f"\n{avoid[wid]}" if wid in avoid else "") + ("" if on else "\nThe pool is off")})
        for wid, w in sorted(workers.items()):
            if w.kind != "station" or wid == f"{STATION_PREFIX}{sid}":
                continue
            st = pool.state_of(w, now)
            other = wid.removeprefix(STATION_PREFIX)
            opts.append({"value": f"{sttroute.PIN}{wid}", "label": other, "state": st, "ok": st == "online" and on,
                         "title": f"Pinned: station {other}'s whisper (the pool), then Auto · priority's order"})
        opts.append({"value": sttroute.PIN_AWS, "label": "AWS", "state": aws_state, "ok": aws_ok,
                     "title": "Pinned: Amazon Transcribe; a GPU worker only once AWS can't take the clip, then the "
                              "station's whisper\n" + aws_title})
        opts.append({"value": "both", "label": "Compare", "state": "station + AWS", "ok": True,
                     "title": "The station's whisper and AWS on every clip: AWS's text shown, whisper's kept (⇄)"})
        st_ch = _part(self.hub.status, "channels") or {}
        return {"options": opts, "station": sid, "select_ok": bool(st_ch.get("engine_select_ok")),
                "guard": self.stt_engines.guard()}

    def channel_desired(self, me: StationState | None = None) -> dict:
        """What a station should run (me; None: the primary): the admins' choices as that station can take them."""
        one, status = (() if me is None else (me,)), (me or self.hub).status
        ok, why = self.aws_ok()
        reserve = [] if ok or self.aws is None else [k for k in self.aws.s.reserve_channels if self.aws.available(k)[0]]
        # another P25 system's police (radio-intel PR 3): its own budget, apart from ours either way
        more, deny, deny_why = self.aws_split(ok)
        reserve += more
        if not self._deny_ok(*one):
            # a station from before deny would never echo it in its signature (a push every 10 s): it isn't sent; that
            # station runs its police channel on our pool's word until it updates
            deny = []
        st_ch = _part(status, "channels") or {}
        # + the hub's record_only (#201); the engine selector's engines only to a station that takes them (#875: one
        # from before refuses the whole map with one: it gets the nearest old engine, sizeup/sttroute.py legacy)
        prefs = channels.for_station(self._chan_ov, self.cfg.stt_record_only,
                                     select_ok=bool(st_ch.get("engine_select_ok")),
                                     norm_ok=bool(st_ch.get("engine_norm_ok")))
        if "p25_systems" not in (status or {}):
            # a station from before #409 refuses a whole map with a "p25:<system>:<tg>" key in it: left out for it
            prefs = {k: v for k, v in prefs.items() if not k.startswith("p25:")}
        # each FM channel's squelch: only to a station that takes it (one before it refuses a 4th argument)
        sq = None
        if self._squelch_ok(*one):      # what of it fits the station's channels, as it reported them (the station agrees)
            kinds = {r.get("label"): r.get("channel_kind") for r in _part(status, "radios", list) or []
                     if isinstance(r, dict) and r.get("channel_kind")}
            # (a paging channel's Open / Close only to a station that takes them: one from before leaves them out)
            sq = channels.fit_squelch(self._sq_ov, kinds, lambda key: self.squelch_defaults(key, *one),
                                      paging=bool(st_ch.get("squelch_paging_ok")))[0]
        # the county talkgroups an incident of ours is worked on now (sizeup/cad/opchannel.py): only to a station that
        # takes them (one from before would never echo them in its signature: a push every 10 s)
        promote = sorted((k for k in self.promoted_keys()
                          if k.startswith("tg:") or (k.startswith("p25:") and st_ch.get("promote_p25_ok"))),
                         key=lambda k: (not k.startswith("tg:"), k))[:channels.AWS_KEYS_MAX] if st_ch.get("promote_ok") else []
        # (our incidents' talkgroups first: past AWS_KEYS_MAX a crash pre-alert's channel goes, never one of ours)
        # (another system's talkgroup, a crash pre-alert's: only to a station that takes "p25:" keys in promote)
        since = {**self.intel_promoted(), **self.cad.opchan.promoted_since()} if promote else {}
        aws = {"ok": ok, "why": why, "reserve": reserve, **({"deny": deny, "deny_why": deny_why} if deny else {}),
               **({"promote": promote, "promote_since": {k: since[k] for k in promote if k in since}} if promote else {})}
        return {"prefs": prefs, "aws": aws, "tones": dict(self._tone_ov),
                "squelch": sq, "sig": channels.sig(prefs, ok, self._tone_ov, reserve, sq, deny, promote)}

    def promoted_changed(self) -> None:
        """An incident's operating channel came or went: the station hears it now (its whisper class, its engine)."""
        super().promoted_changed()
        if getattr(self, "hub", None) is not None:
            self.channels_check(force=True)

    def _aws_word_log(self, ok: bool, why: str, reserve: list, deny: list, deny_why: str) -> None:
        """A channel denied AWS (the monthly budget, the breaker; police past its own budget) is said in the log when
        it starts and when it ends (#639: the baseline's gap), never per clip."""
        word = (bool(ok), tuple(sorted(str(k) for k in reserve)) if not ok else (), tuple(sorted(str(k) for k in deny)))
        was = getattr(self, "_aws_word", None)
        self._aws_word = word
        if was is None or was == word:
            if was is None and (not ok or deny):
                self.hub.log(f"aws transcribe: denied now: {'our channels' if not ok else ''}"
                             f"{' and ' if not ok and deny else ''}{', '.join(word[2])}"
                             f" ({why if not ok else deny_why}); reserve: {', '.join(word[1]) or 'none'}")
            return
        if was[0] != word[0]:
            self.hub.log("aws transcribe: our channels " + ("may use AWS again" if ok else
                         f"denied AWS ({why}): the station's whisper; reserve kept: {', '.join(word[1]) or 'none'}"))
        if was[2] != word[2]:
            self.hub.log("aws transcribe: " + (f"denied AWS on its own budget: {', '.join(word[2])} ({deny_why})"
                                               if word[2] else "no channel denied on its own budget any more"))

    def squelch_defaults(self, key: str, me: StationState | None = None) -> dict:
        """A station's receiver defaults (None: the primary's), as it reported them (its config's, not the hub's)."""
        hub = getattr(self, "hub", None)          # (None while App's __init__ runs)
        rows = (_part(me.status, "radios", list) or [] if me is not None else hub.radio_rows()) if hub is not None else []
        row = next((r for r in rows if isinstance(r, dict) and r.get("label") == key), None) or {}
        d = row.get("squelch_default")
        return {f: d.get(f) for f in channels.SQUELCH} if isinstance(d, dict) else super().squelch_defaults(key)

    def _deny_ok(self, me: StationState | None = None) -> bool:
        return bool((_part((me or self.hub).status, "channels") or {}).get("deny_ok"))

    def _squelch_ok(self, me: StationState | None = None) -> bool:
        return bool((_part((me or self.hub).status, "channels") or {}).get("squelch_ok"))

    def channels_check_tones(self) -> None:
        """A pair named here: the station gets it with the next channel push (the signature changed)."""
        self.channels_check(force=True)

    def alert_keys_check(self) -> None:
        """The station has another revision of the pre-alerts' sources than the intel engine's (its status says which):
        sent (set_stt_alert_keys, a call job; one at a time). A station from before this reports none and is never sent
        them (it refuses the call)."""
        if not self._may_write_audio():                # a standby sends nothing (only the leader's word counts)
            return
        keys, rev = self._stt_alert_source()
        st = self.hub.status or {}
        if "stt_alert_rev" not in st or st.get("stt_alert_rev") == rev or not self.hub.connected():
            return
        if getattr(self, "_alert_push", False):
            return
        self._alert_push = True

        def push() -> None:
            try:
                self.hub.remote("set_stt_alert_keys", sorted(keys), rev, timeout=CALL_WAIT_S)
            except Exception as e:  # noqa: BLE001 - again at the next state post
                self.hub.log(f"hub: the pre-alerts' sources not sent to the station: {str(e)[:120]}")
            finally:
                self._alert_push = False
        threading.Thread(target=push, name="alert-keys", daemon=True).start()

    @property
    def _chan_push(self) -> dict:
        """The primary's push of its channel choices ({busy, at, error, again}; each station has its own)."""
        return self.hub._primary.chan_push

    def channels_check(self, force: bool = False) -> None:
        """Send each station the hub takes these choices when what it reports differs (a change here, a station that was
        offline, AWS's limit reached or a new month): one push at a time per station, at most every 10 s unless forced."""
        for me in self.hub.taken():
            self._channels_check(me, force)

    def _channels_check(self, me: StationState, force: bool) -> None:
        one = () if self.hub.is_primary(me) else (me,)
        want = self.channel_desired(*one)
        a = want["aws"]
        if not one:
            self._aws_word_log(a["ok"], a["why"], a["reserve"], a.get("deny") or [], a.get("deny_why") or "")
        got = _part(me.status, "channels") or {}
        if got.get("sig") == want["sig"] or not self.hub.connected(*one):
            return
        now = time.time()
        with self._lock:
            if me.chan_push["busy"]:
                me.chan_push["again"] = me.chan_push["again"] or force    # a change while one is on its way
                return
            if not force and now - me.chan_push["at"] < 10:
                return
            me.chan_push.update(busy=True, at=now, again=False)

        def push() -> None:
            try:
                res = self.hub.remote("set_channel_prefs", want["prefs"], want["aws"], want["tones"],
                                      *([want["squelch"]] if want["squelch"] is not None else []),
                                      **({} if self.hub.is_primary(me) else {"station": me.id}))
                if isinstance(res, dict) and me.status is not None \
                        and statusshape.problem({"channels": res}) is None:      # (of the shape a status' is)
                    me.status["channels"] = res
                me.chan_push["error"] = ""
            except (StationOffline, RuntimeError) as e:
                me.chan_push["error"] = str(e)
                self.hub.log(f"hub: channel choices not applied on the station: {e}")
            finally:
                with self._lock:
                    me.chan_push["busy"] = False
                    again, me.chan_push["again"] = me.chan_push["again"], False
                if again:
                    self._channels_check(me, True)
        threading.Thread(target=push, name="hub-channels", daemon=True).start()

    def stt_terms_check(self) -> None:
        """The station is sent the private term lists' top (whisper's prompt, sizeup/stt_terms.py) when the copy it reports
        differs: after a change here, or a station that restarted with none. A station from before this refuses the
        call: tried again a minute later, said once."""
        push = self.__dict__.get("_terms_push")
        if push is None:
            push = self._terms_push = stt_terms.StationPush(
                self.stt_terms_payload, lambda p: self.hub.remote("set_stt_terms", p), log=self.hub.log)
        push.check(_part(self.hub.status, "stt_terms"), self.hub.connected())

    def channels_sync(self) -> dict:
        want = self.channel_desired()
        got = _part(self.hub.status, "channels") or {}
        if not self.hub.status:
            return {"state": "offline", "detail": "No station has reported yet: these apply when it connects"}
        if got.get("sig") == want["sig"] and self._sq_ov and not self._squelch_ok():
            return {"state": "pending", "detail": "The station runs an older sizeup: update it to apply the squelch"}
        if got.get("sig") == want["sig"] and not got.get("squelch_paging_ok") and any(
                r.get("channel_kind") == "paging" and r.get("label") in self._sq_ov for r in self.hub.radio_rows()):
            return {"state": "pending", "detail": "The station runs an older sizeup: update it to apply the paging squelch"}
        if got.get("sig") == want["sig"]:
            return {"state": "applied", "detail": "Applied on the station"}
        if not self.hub.connected():
            return {"state": "offline", "detail": f"Station offline since {_hhmm(self.hub.last_seen)}: "
                                                  "these apply when it's back"}
        if "sig" not in got:
            return {"state": "pending", "detail": "The station runs an older sizeup: update it to apply these"}
        err = self._chan_push.get("error")
        return {"state": "pending", "detail": "Waiting for the station" + (f" ({err})" if err else "")}

    def sync(self) -> None:
        with self._lock:
            docs = [self._page_doc(p) for p in self.pages]
        self.mdb.sync(self.store, docs)

    # -- what App does with local radios -----------------------------------------------------------------

    def clip(self, cid: str) -> bytes | None:
        if not CLIP_ID.fullmatch(cid) or ".." in cid or cid.endswith(STT_SRC):   # (an STT input is no clip to play)
            return None
        wav = self.audio.get(cid)
        if wav is None:
            try:
                wav = self._incident_clip(cid)
            except OSError:
                return None
        return wav

    def _incident_clip(self, cid: str) -> bytes | None:
        """An incident's saved copy, once the live clip is gone (#440): it plays for as long as it is kept."""
        att = getattr(self, "attachments", None)
        return att.clip(cid) if att is not None and CLIP_ID.fullmatch(cid) else None

    def clip_local(self, cid: str) -> bytes | None:
        if not CLIP_ID.fullmatch(cid) or ".." in cid or cid.endswith(STT_SRC):
            return None
        return self.audio.local(cid)

    def has_clip(self, cid: str) -> bool:
        att = getattr(self, "attachments", None)
        return not cid.endswith(STT_SRC) and (self.audio.has(cid) or (att is not None and att.has(cid)))

    # -- the speech-to-text input (sizeup/cloud/sttinput.py) -------------------------------------------------------

    def put_stt_input(self, it: dict, station: str = "") -> bool:
        """One clip's STT input from POST /api/station/stt, beside its clip (the same channel, talkgroup and time: the
        same retention), whether its event came already or not. False: not one to keep (refused for good, logged; its
        STT consumers get the listening clip). A write the fence refused is raised (nothing acked). Its arrival after
        its event is measured (#677, sizeup/cloud/sttarrival.py), under `station` (the post's)."""
        try:
            cid = self._id(it)
            kind = it.get("kind")
            if kind not in ("traffic", "page"):
                raise ValueError(f"kind {str(kind)[:20]!r}")
            data, meta = sttinput.from_wire(it.get("stt"))
        except ValueError as e:
            self._stt_say(f"hub: speech-to-text input refused: {str(e)[:120]}")
            return False
        d = dict(it)
        if kind == "traffic" and d.get("source") in RENAMED and d["source"] not in self._kind \
                and RENAMED[d["source"]] in self._kind:
            d["source"] = RENAMED[d["source"]]                  # (#275, as apply() does for its event)
        end = d.get("end")
        at = float(end) if isinstance(end, (int, float)) and not isinstance(end, bool) else time.time()
        where = _where(d) if kind == "traffic" else {"channel": str(d.get("label") or "")}
        refused = fence_mod.refused()
        try:
            sttinput.store(self.audio, cid, data, meta, at, **where)
        except Exception as e:  # noqa: BLE001 - a store that fails never costs anything else (its clip is read)
            if isinstance(e, fence_mod.FencedWrite) or fence_mod.refused() != refused:
                raise
            self._stt_say(f"hub: speech-to-text input for {cid} not stored: {type(e).__name__}: {str(e)[:120]}")
            return False
        status = self.hub.status if isinstance(getattr(self.hub, "status", None), dict) else {}
        self.stt_arrival.blob(cid, station or str(status.get("id") or ""), kind, where.get("channel") or "")
        return True

    def stt_arrival_flush(self) -> int:
        """The STT input arrival delays measured since (#677) into the station metrics (kind "stt_in", the subject the
        channel): graphed on the Signal tab, Health's p50 / p95. On the metrics-backup thread, never a request's (a
        standby's write refused there must not fail a post): on a standby they are dropped (the leader measures its
        own). The records added."""
        got = self.stt_arrival.take()
        if not got:
            return 0
        n = 0
        for station, recs in got.items():
            try:
                n += int(self.metric_store.ingest(station, recs, tell=False).get("accepted") or 0)
            except fence_mod.FencedWrite:
                pass
            except Exception as e:  # noqa: BLE001 - a measurement, never in anything's way
                self._stt_say(f"hub: STT input arrival not kept: {type(e).__name__}: {str(e)[:120]}")
        if n:
            self._stt_arrival_cache = None
        return n

    def stt_arrival_stats(self, now: float | None = None) -> dict | None:
        """Health: the STT inputs' arrival after their events, p50 / p95 per kind and channel over 1 h and 24 h (#677).
        Read from the metrics store at most once a minute."""
        from sizeup.cloud import sttarrival
        now = time.time() if now is None else now
        hit = getattr(self, "_stt_arrival_cache", None)
        if hit is not None and 0 <= now - hit[0] < 60.0:
            return hit[1]
        out = sttarrival.stats(self.metric_store, now)
        self._stt_arrival_cache = (now, out)
        return out

    def stt_stored(self) -> None:
        """STT inputs were stored: wake read_stt_audio's waiters (once per post)."""
        with self._stt_cond:
            self._stt_cond.notify_all()

    def _stt_say(self, msg: str) -> None:
        now = time.monotonic()
        if now - getattr(self, "_stt_said", -1e9) >= 60.0:
            self._stt_said = now
            self.hub.log(msg)

    def read_stt_audio(self, cid: str, voice_offset_s: float | None = None,
                       wait_s: float = 0.0) -> sttinput.SttAudio | None:
        """The audio a speech-to-text engine on the hub should take for this transmission or page (Amazon Transcribe,
        a GPU worker): the station's own whisper input ("stt-src") when it came, else the listening clip ("listening-8k",
        a page's from its voice on), else None. voice_offset_s: a page's (None: looked up among the pages here).
        wait_s: the STT input comes on its own lane, usually a moment after its event: wait up to this long for it
        before taking the listening clip (0: never wait)."""
        if not CLIP_ID.fullmatch(cid) or ".." in cid:
            return None
        if voice_offset_s is None:
            with self._lock:
                page = next((p for p in self.pages if p.id == cid), None)
            voice_offset_s = float(page.voice_offset_s) if page is not None else 0.0
        wait_s = min(max(0.0, float(wait_s or 0.0)), STT_WAIT_MAX_S)
        if wait_s > 0:
            with self._stt_cond:
                self._stt_cond.wait_for(lambda: self.audio.has(sttinput.src_id(cid)), timeout=wait_s)
        return sttinput.read(self.audio, cid, voice_offset_s, log=self.hub.log)

    def radio_status(self) -> list[dict]:
        return self.hub.radio_rows()

    def sdr(self) -> dict | None:
        return self.hub.sdr()

    def state(self) -> dict:
        st = super().state()
        st["talkgroups"] = self.hub.talkgroups
        st["talkgroups_last_known"] = bool(self.hub.talkgroups) and not self.hub.talkgroups_reported   # (#1248)
        st["p25_systems"] = _part(self.hub.status, "p25_systems", list) or []      # (#409) the station's other P25 systems
        st["rerun"] = self.hub.rerun()
        st["cloud"] = self.hub.cad_cloud()
        return self._hide_context(st)       # (#419: the station's lists too, where nobody is signed in)

    def _sources_poll_now(self, reason: str) -> None:
        """A radio pre-alert or an airport alert on the hub: the station's adapters poll now (a job; never waits, never
        raises). Never the phone ring."""
        def send() -> None:
            try:
                self.hub.remote("sources_poll_now", reason, timeout=10.0)
            except Exception:  # noqa: BLE001 - offline or an older station: it polls on its own schedule
                pass
        if self.hub.connected():
            threading.Thread(target=send, name="sources-poll-now", daemon=True).start()

    def _switch(self, fn: str, *args) -> str | None:
        try:
            return self.hub.remote(fn, *args)
        except StationOffline as e:
            return f"{e}: switches work when it's back"
        except RuntimeError as e:
            return str(e)

    def set_mode(self, mode: str, sdr: str | None = None, confirm: bool = False) -> str | None:
        if confirm:                                    # (#409: a fire job's dongle to another system's job)
            return self._switch("set_mode", mode, sdr, "person", True)
        return self._switch("set_mode", mode, sdr)

    def _reception_send(self, body: dict, tid: str) -> str | None:
        """Settings > Radios here: a reception test starts, stops or is annotated on the station (#410). The station
        is sent the test's id only: who asked stays here (App.reception_post), for the row when it ends."""
        return self._switch("reception_post", body, "", tid)

    def reception_state(self) -> dict | None:
        """The station's reception tests as it last reported them (admins only: server.py); None while it is away."""
        rec = _part(self.hub.status, "reception")
        return rec if rec is not None and self.hub.connected() else None

    def reception_seen(self, rec) -> None:
        """The station's report: each test that ended since the last one, and each paused job that came back late,
        is a row in the activity of who started it, once (the hub's Stop doesn't wait for the restore; this is where
        its outcome is recorded)."""
        from sizeup.radio import reception
        rows = rec.get("history") if isinstance(rec, dict) else None
        if not isinstance(rows, list):
            return
        try:
            done = set(json.loads(self.cad.store.meta_get("reception_audited") or "[]"))
        except (ValueError, TypeError):
            done = set()
        new = []
        for h in rows:
            key = f"{h.get('id')}:{h.get('restored')}" if isinstance(h, dict) else ""
            if not key or key in done or not h.get("ended"):
                continue
            new.append(key)
            by = self._reception_who(str(h.get("id") or ""))
            if by:
                self.cad.activity.record(by, "action", "reception test", reception.ended_text(h), "",
                                         reception.restored_ok(h))
        if new:
            keep = [f"{h.get('id')}:{h.get('restored')}" for h in rows if isinstance(h, dict)]
            self.cad.store.meta_put("reception_audited", json.dumps(keep[:80]))

    def reception_sample(self, sid: str) -> bytes | None:
        """A call the station's reception test captured, fetched from it as it is asked for: never stored here."""
        try:
            wav = base64.b64decode(self.hub.remote("reception_sample_b64", str(sid)) or "", validate=True)
        except (StationOffline, RuntimeError, binascii.Error, ValueError, TypeError):
            return None
        return wav if wav[:4] == b"RIFF" else None

    def set_adsb_receiver(self, serial: str | None) -> str | None:
        """Settings > Radios here: the station's ADS-B dongle is named (or unnamed) on the station (#235)."""
        return self._switch("set_adsb_receiver", serial or "")

    def set_antenna_groups(self, groups, confirm: str = "") -> str | None:
        """Settings > Radios > Receivers here: the station's antenna groups, kept and applied on the station like a
        dongle's job (sizeup/radio/groups.py); what it runs comes back in its sdr state. confirm: the station's ask,
        word for word, as the person confirmed it (a save that stops a running fire job, or ranks fire jobs against
        the pinned order); the station refuses it if its ask has changed since."""
        return self._switch("set_antenna_groups", groups, str(confirm)) if confirm else \
            self._switch("set_antenna_groups", groups)

    def replace_sdr(self, missing: str, new: str = "", action: str = "use", by: str = "person") -> str | None:
        """Health / the console here: a gone dongle's jobs to a new one, Not now, or a gone dongle out of its group,
        done on the station (App.replace_sdr, sizeup/radio/replace.py); who asked is audited here (server.py)."""
        return self._switch("replace_sdr", str(missing or ""), str(new or ""), str(action or "use"), by)

    def set_talkgroup(self, tg: int, record: bool | None = None, main: bool | None = None,
                      tier: str | None = None, system: str = "", transcribe: bool | None = None,
                      alerts: bool | None = None) -> str | None:
        if tier is not None and (transcribe is not None or alerts is not None):
            return tiers.BOTH
        if tier is None and (transcribe is not None or alerts is not None):
            # the switches: written as the tier they make of the one the station last said (App.set_talkgroup), so a
            # station from before the switches takes them too
            if not system or system == sourcekeys.COUNTY:
                return (tiers.COUNTY_ALERTS if alerts is not None
                        else "the county's Transcribe is its channel choice: /api/cad/settings/channels")
            src = sourcekeys.p25(system, int(tg))
            row = next((r for r in self.hub.talkgroups if isinstance(r, dict) and r.get("source") == src), None)
            if row is None or not row.get("tier_set"):
                return f"no talkgroup {tg} on {system}"
            tier, why = tiers.from_switches(row.get("tier"), bool(row.get("encrypted")), record, transcribe, alerts)
            if why:
                return why
            record = None
        off = tier if tier in (tiers.IGNORE, tiers.ACTIVITY) else None
        keep_off = None
        if off or record is False:       # before and after: a report taken while the station was answering says "on"
            src = sourcekeys.p25(system or sourcekeys.COUNTY, int(tg))
            keep_off = lambda: self.hub.keep_off(lambda r: r.get("source") == src, off)
            keep_off()
        if system == sourcekeys.COUNTY and tier is None and "p25_systems" not in (self.hub.status or {}):
            system = ""                                # the county's, to a station from before #409: as it always went
        if tier is not None or system:                 # (#409: a station from before this refuses the extra arguments)
            err = self._switch("set_talkgroup", int(tg), record, main, tier, str(system or ""))
        else:
            err = self._switch("set_talkgroup", int(tg), record, main)
        if keep_off is not None:
            keep_off()
        return err

    def _all_clear_sent(self, a: dict) -> None:
        """An alarm's All clear here: the station decides what is kept (App._call), so its emergency window closes
        too (in the background: the person isn't kept waiting on the station). Offline or an older station: its
        window ends on its own ([p25] emergency_window_min)."""
        if a.get("talkgroup") is None or not a.get("emergency"):
            return
        ids = [x.strip() for x in str(a.get("radio_id") or "").split(",") if x.strip()]

        def send() -> None:
            err = self._switch("emergency_all_clear", int(a["talkgroup"]), ids)
            if isinstance(err, str):
                self.hub.log(f"hub: all clear {a.get('id')}: not sent to the station ({err}); its window ends on its own")
        threading.Thread(target=send, name="all-clear", daemon=True).start()

    def set_talkgroup_group(self, group: str, record: bool | None = None, main: bool | None = None) -> str | None:
        keep_off = lambda: self.hub.keep_off(lambda r: r.get("group") == str(group), None)
        if record is False:
            keep_off()
        err = self._switch("set_talkgroup_group", str(group), record, main)
        if record is False:
            keep_off()
        return err

    def retranscribe(self, ids: list[str] | None = None, as_alt: bool = False) -> int:
        """Each one the way its channel says now: "aws" with Amazon Transcribe here (on the clip in
        audio.sqlite), "both" AWS here and the station's whisper for the alternative, "local" (and every
        recording: ids None) the station's whisper. AWS unavailable (not set up, the monthly limit, no
        clip): the station's whisper, said in the result."""
        if ids is None:
            return self._station_rerun(None)
        n, local, alt = self._rerun_split(ids) if self.aws is not None else (0, list(ids), [])
        if self.aws is None:
            for cid in local:
                item, key = self._find(cid)
                if item is not None and sttroute.hub_aws(self.channel_pref(key)["engine"]):
                    self._rerun_note[cid] = "AWS unavailable (not set up on the hub)"
        if alt:
            threading.Thread(target=self._rerun_station, args=(alt, True), name="hub-rerun-alt", daemon=True).start()
        if not local:
            return n
        if n:                    # AWS took some: the rest go to the station without holding up the answer
            threading.Thread(target=self._rerun_station, args=(local,), name="hub-rerun", daemon=True).start()
            return n + len(local)
        err: ValueError | None = None
        try:
            got = self._station_rerun(local)
        except ValueError as e:
            got, err = 0, e
        if not got:
            for cid in local:
                self._rerun_note.pop(cid, None)
        if err is not None:
            raise err
        return got

    def _station_rerun(self, ids: list[str] | None, as_alt: bool = False) -> int:
        try:
            return int((self.hub.remote("retranscribe", ids, True) if as_alt else self.hub.remote("retranscribe", ids)) or 0)
        except (StationOffline, RuntimeError, TypeError, ValueError) as e:
            raise ValueError(f"speech-to-text runs on the station: {e}") from None

    def _rerun_station(self, ids: list[str], as_alt: bool = False) -> None:
        """In the background: the station's whisper for these; any it can't take finish failed (not for
        the alternative of a "both": AWS's result is the one said)."""
        try:
            n, err = self._station_rerun(ids, as_alt), ""
        except ValueError as e:
            n, err = 0, str(e)
        if n or as_alt:
            return
        for cid in ids:
            self._rerun_finish(cid, f"failed: {err or 'the station has no recording to re-run'}")
        self.sync()

    _held_want = False          # (#927) a new station process not yet asked what it holds (stt_held)
    _held_recheck_at = 0.0      # ... and when to ask it again (its old process's events still in the outbox)
    _held_busy = False

    def station_restarted(self) -> None:
        """(#927) sizeup on the station started again (a new proc): which of the transmissions waiting for its text it
        still has is asked now, and on each later state post until it answers (a station offline, a call timed out),
        then once more RESTART_RECHECK_S after the restart. In the background, one ask at a time (never on the state
        post's thread). A station without the call (an older one): the age backstop as ever."""
        self._held_want, self._held_recheck_at = True, time.time() + RESTART_RECHECK_S
        self._held_try()

    def station_posted(self) -> None:
        """(#927) Each state post: a station process still to be asked (the last try failed), or due its recheck."""
        if self._held_want or (self._held_recheck_at and time.time() >= self._held_recheck_at):
            self._held_try()

    def _held_try(self) -> None:
        with self._unclear_lock:                  # (a small lock of this app's: single-flight)
            if self._held_busy:
                return
            self._held_busy = True

        def run() -> None:
            try:
                due = bool(self._held_recheck_at) and time.time() >= self._held_recheck_at
                if self._station_held_check() >= 0:
                    self._held_want = False
                    if due:
                        self._held_recheck_at = 0.0
            except Exception as e:  # noqa: BLE001 - the backstop still holds; the next post tries again
                self.hub.log(f"speech-to-text: after the station's restart: {type(e).__name__}: {e}")
            finally:
                self._held_busy = False
        threading.Thread(target=run, name="hub-station-held", daemon=True).start()

    def _station_held_check(self) -> int:
        """The transmissions still waiting for the station's text that its process doesn't have (lost with a crash or a
        kill: no stt-queue.json): shed now, the catch-up's. Held or sent: left as they are. How many shed; -1 when the
        station couldn't be asked (offline, timed out: asked again on its next state post)."""
        if not self._may_write_audio():
            return 0
        if not self.hub.connected():
            return -1                             # (offline: asked when it is back)
        if "stt_held" not in self.hub.station_caps():
            return 0                              # (an older station: the age backstop)
        ids = [r[0] for r in self.mdb.waiting() if self.hub.failover.origin(r[0])[0] is None]    # (not another station's)
        n = 0
        for k in range(0, len(ids), 500):
            chunk = ids[k:k + 500]
            try:
                got = self.hub.remote("stt_held", chunk)
            except (StationOffline, RuntimeError) as e:
                self.hub.log(f"speech-to-text: after the station's restart: what it still has not asked ({str(e)[:120]})")
                return -1
            lost = [x for x in (got.get("unknown") if isinstance(got, dict) else None) or [] if x in set(chunk)]
            for tid in lost:
                n += self._station_gave_up(tid, "the station stopped (sizeup started again without it)")
        if n:
            self.hub.log(f"speech-to-text: the station started again without {n} waiting clip(s): marked shed")
        return n

    # -- shed clips caught up (sizeup/sttcatchup.py): driven here, the station's whisper runs them (catch_up) ------

    def _catchup_may_run(self) -> bool:
        """The leader with a fresh lease only (sizeup/fence.py): a standby changes no rows."""
        return self._may_write_audio() and not self._stopping.is_set()

    def _catchup_whisper_ready(self, after: float) -> tuple[bool, str]:
        """The station's whisper idle, by its last report, and that report sent after the last batch was handed over
        (so a batch still waiting there is seen before another goes)."""
        from sizeup.sttcatchup import whisper_idle
        if not self.hub.connected():
            return False, "station offline"
        last = getattr(self.hub, "status_at", None) or 0.0
        if last <= after or time.time() - last > CATCHUP_STATUS_S:
            return False, "waiting for the station's report"
        hl = _part(self.hub.status, "health") or {}
        wh = hl.get("whisper") if isinstance(hl.get("whisper"), dict) else {}
        if wh.get("state") not in (None, "ok"):
            return False, "whisper not ready"
        return whisper_idle(hl.get("stt_queue"))

    def _catchup_whisper(self, specs: list[dict]) -> dict | None:
        """The station's whisper (its catch_up call): {queued, refused, hold}. None: the call itself failed (offline,
        a network error, an older station that refuses it): no clip was tried, so none is counted as tried. A station
        that doesn't know the call isn't asked again for CATCHUP_REFUSED_S."""
        now = time.time()
        if now < self._catchup_refused_until:
            return None
        try:
            got = self.hub.remote("catch_up", specs, timeout=CALL_WAIT_S)
        except (StationOffline, RuntimeError, TypeError, ValueError) as e:
            if "not allowed" in str(e):
                self._catchup_refused_until = now + CATCHUP_REFUSED_S
            self.hub.log(f"speech-to-text catch-up: not sent to the station: {str(e)[:160]}"
                         + (f" (asked again in {CATCHUP_REFUSED_S / 60:.0f} min)" if "not allowed" in str(e) else ""))
            return None
        if not isinstance(got, dict):
            return None
        if not isinstance(got.get("queued"), (list, type(None))):
            self.hub._wrong_result("catch_up", "queued")
            return None                     # (as a call that failed: nothing counted as tried)
        refused = got.get("refused") if isinstance(got.get("refused"), dict) else {}
        return {"queued": [str(x) for x in got.get("queued") or [] if isinstance(x, str)],
                "refused": {str(k): str(v)[:160] for k, v in refused.items()}, "hold": str(got.get("hold") or "")[:160]}

    def _catchup_pcm(self, cid: str, key: str, source: str):
        from sizeup.transcribe import wav_pcm
        wav = self.audio.get(cid)
        return wav_pcm(wav, 0.0) if wav else None

    def _rerun_pcm(self, item):
        from sizeup.transcribe import wav_pcm
        wav = self.audio.get(item.id)
        return wav_pcm(wav, 0.0 if isinstance(item, Traffic) else getattr(item, "voice_offset_s", 0.0)) if wav else None

    def _live_service(self, st) -> str:
        """A live stream's service (#986), as its rows get it: a talkgroup's from the station's list, a channel's by its
        kind; the admins' choice wins."""
        if st.kind != "p25":
            return sourcekeys.service(kind={"airband": "airband", "paging": "paging"}.get(st.kind, "traffic"), key=st.source)
        for r in self.hub.talkgroups or []:
            if isinstance(r, dict) and r.get("tg") == st.talkgroup and (r.get("system") or sourcekeys.COUNTY) == st.system:
                if r.get("service"):
                    return sourcekeys.overridden(st.source, str(r["service"]))
                return sourcekeys.service(str(r.get("group") or ""), key=st.source)
        return sourcekeys.service(key=st.source)

    def _clean_hub(self, background: bool = False, now: float | None = None, audio: bool = True) -> None:
        """The hub's own history kept to its limit, and the audio retention. audio=False at the start: it took 3-4 s of
        every takeover with nobody served meanwhile, and nothing waits for it."""
        now = time.time() if now is None else now
        self.store.prune(now - self.keep_s)
        with self._lock:
            while self.pages and self.pages[-1].end < now - self.keep_s:
                self.pages.pop()
        if audio:
            self._audio_retention(now, background)
        self.sync()

    def offpeak(self, now: float) -> bool:
        """[storage] audio_offpeak: [start, end) in the console's time zone (2-5 am by default)."""
        from datetime import datetime
        a, b = self.cfg.audio_offpeak
        h = datetime.fromtimestamp(now, tz.TZ).hour
        return a <= h < b if a <= b else (h >= a or h < b)

    def _may_write_audio(self) -> bool:
        fence = getattr(self, "fence", None)
        return fence is None or fence.ok()

    def _may_delete_audio(self) -> bool:
        """Deletes from the audio store: only with a real lease, ours and fresh (sizeup/fence.py). No fence (a local
        hub, compose, a hub without its supervisor): never, whatever audio.sqlite says (#414)."""
        fence = getattr(self, "fence", None)
        ok = fence is not None and fence.ok()
        if ok and getattr(self, "_lead_since", None) is None:
            self._lead_since = time.monotonic()
        elif not ok:
            self._lead_since = None
        return ok

    def audio_keep(self):
        """The retention per channel / talkgroup (sizeup/audiostore.py Retention): Settings > Platform > Storage > Audio retention
        (#414), read now, over [storage] audio_keep_hours."""
        from sizeup import audiostore
        return audiostore.Retention(self.cad.settings.section(audiostore.RETENTION_SECTION), self.cfg.audio_keep_hours / 24)

    def _audio_retention(self, now: float, background: bool = False) -> int:
        """The audio retention (docs/cloud.md "Audio retention", #251, #46, #414): a clip goes once older than its
        channel's or talkgroup's retention (Settings > Platform > Storage > Audio retention, else [storage] audio_keep_hours; read at
        each pass, so a change applies to the clips already kept), but the ones on a CAD event, with an alarm or an
        emergency (Comms.kept_for_events), not before audio_keep_event_days either (0 = forever; their copy in the
        incident attachments is kept a year whatever this says); the size cap drops only clips that aren't a record.
        In small transactions; outside the off-peak hours at most 10 of them a pass (the backlog waits for the night),
        and the free pages are handed back (incremental vacuum) only off-peak. Nothing while the lease isn't ours and
        fresh."""
        if not self._may_write_audio():
            return 0                              # not the hub's leader with a fresh lease: no writes (sizeup/fence.py)
        cfg = self.cfg
        quiet = self.offpeak(now)
        days = cfg.audio_keep_event_days
        policy = self.audio_keep()
        comms = self.cad.comms            # a record, or still inside its tier's own retention (#409, sizeup/tiers.py)
        # Another P25 system's clips (#409) are context: a tier only keeps them past their usual retention, inside their
        # own budget ([storage] context_audio_max_mb); over the cap they go before any clip of ours (AudioDb.prune_clips)
        n = self.audio.prune_clips(now - policy.shortest_days() * 86400, kept=comms.kept_for_events,
                                   context=lambda ids: comms.context_clips(ids, cfg.tier_keep_days),
                                   context_max_bytes=int(cfg.context_audio_max_mb * 1024 * 1024),
                                   kept_older_than=(now - days * 86400) if days else None, batch=cfg.audio_prune_batch,
                                   pause_s=0.05 if background else 0.0, max_rows=None if quiet else 10 * cfg.audio_prune_batch,
                                   policy=policy, now=now, confirm=lambda ids: comms.kept_for_events(ids, sure=True))
        try:                                      # the transcripts and metadata: their own retention, never before the audio
            self.cad.comms.prune(pause_s=0.02 if background else 0.0)
        except Exception as e:  # noqa: BLE001 (the radio log's prune never stops the audio's)
            self.hub.log(f"hub: radio log prune: {type(e).__name__}: {e}")
        over = getattr(self.audio, "over_cap", 0)
        if over and over != getattr(self, "_over_said", 0):
            self._over_said = over
            self.hub.log(f"audio: the clips kept as records alone are {over / 1e6:.0f} MB, over [cloud] audio_max_mb: "
                         "kept (lower [storage] audio_keep_event_days to keep less)")
        if quiet and background:
            freed = self.audio.incremental_vacuum(max_pages=8192, step=128, pause_s=0.05)
            if freed:
                self.hub.log(f"audio: {freed} free page(s) of audio.sqlite handed back (incremental vacuum)")
            elif self.audio.compact():
                self.hub.log("audio: audio.sqlite rewritten small once its audio was in the store (VACUUM, #414)")
            if self._sweep_due(now):
                self._swept_at = now                  # once a night: objects no row names, a day old (#414)
                try:
                    gone = self.audio.sweep_orphans(pause_s=0.2, now=now, known=self._clip_known)
                except Exception as e:  # noqa: BLE001 (S3 down: the next night)
                    gone = 0
                    self.hub.log(f"audio: orphan sweep: {type(e).__name__}: {str(e)[:120]}")
                if gone:
                    self.hub.log(f"audio: {gone} object(s) in the store that no clip named, deleted")
                if self.audio.sweep_restored:
                    self.hub.log(f"audio: {self.audio.sweep_restored} clip row(s) audio.sqlite had lost made again from "
                                 "their objects (the radio log still knew them)")
                if self.audio.sweep_status:
                    self.hub.log(f"audio: orphan sweep stopped: {self.audio.sweep_status}")
                    try:
                        from sizeup.notify import STATUS
                        self.pushes.notifier(STATUS).send("sizeup: audio orphan sweep stopped", self.audio.sweep_status)
                    except Exception as e:  # noqa: BLE001 (the push is a courtesy; the log has it)
                        self.hub.log(f"audio: could not push the sweep's notice: {type(e).__name__}")
        return n

    def _sweep_due(self, now: float) -> bool:
        """The orphan sweep: once a night, only with a store, a real lease held for SWEEP_LEADER_S already (a takeover
        that restored an old audio.sqlite has a day to be noticed first) and the migration done."""
        if self.audio.store is None or now - getattr(self, "_swept_at", 0.0) < 20 * 3600 or not self._may_delete_audio():
            return False
        since = getattr(self, "_lead_since", None)
        return since is not None and time.monotonic() - since >= SWEEP_LEADER_S and not self.audio.pending()[0]

    def _clip_known(self, ids: list[str]) -> dict[str, tuple[str, int | None, float]]:
        """The clip ids the rest of the hub knows (the monitor's transmissions and pages, the CAD's radio log): {id:
        (channel, talkgroup, when it ended)}. The orphan sweep never deletes these (#414)."""
        want, out = set(ids), {}
        with self.store._lock:
            for t in list(self.store.loose) + [t for i in self.store.incidents for t in i.traffic]:
                if t.id in want:
                    out[t.id] = (t.source, _our_tg(t), t.end)
        with self._lock:
            for p in self.pages:
                if p.id in want:
                    out[p.id] = (p.label, None, p.end)
        rest = [i for i in ids if i not in out]
        for k in range(0, len(rest), 500):
            chunk = rest[k:k + 500]
            rows = self.cad.store.q(f"SELECT id, channel, CASE WHEN system IN {sourcekeys.OURS_SQL} THEN talkgroup END "
                                    f"AS talkgroup, end FROM radio_traffic WHERE id IN ({','.join('?' * len(chunk))})",
                                    chunk)
            out.update((r["id"], (r["channel"], r["talkgroup"], r["end"])) for r in rows)
        return out

    def _clip_channels(self, ids: list[str]) -> dict[str, tuple[str, int | None]]:
        """The channel and talkgroup of these clips (the migration's backfill, #414): the hub's transmissions and
        pages, then the CAD's radio log."""
        want, out = set(ids), {}
        with self.store._lock:
            for t in list(self.store.loose) + [t for i in self.store.incidents for t in i.traffic]:
                if t.id in want:
                    out[t.id] = (t.source, _our_tg(t))
        with self._lock:
            for p in self.pages:
                if p.id in want:
                    out[p.id] = (p.label, None)
        rest = [i for i in ids if i not in out]
        for k in range(0, len(rest), 500):
            chunk = rest[k:k + 500]
            try:
                rows = self.cad.store.q(f"SELECT id, channel, CASE WHEN system IN {sourcekeys.OURS_SQL} THEN talkgroup "
                                        f"END AS talkgroup FROM radio_traffic WHERE id IN ({','.join('?' * len(chunk))})",
                                        chunk)
            except Exception:  # noqa: BLE001 (a CAD without the radio log)
                break
            out.update((r["id"], (r["channel"], r["talkgroup"])) for r in rows if r["channel"])
        return out

    def _audio_uploader(self) -> None:
        """#414: woken by every new clip (AudioDb.wake), else every AUDIO_UPLOAD_S: the rows still holding their bytes
        into the store, newest first (the clips just in, then the rows from before: the migration), a few a round in
        the day, more off-peak; once, the old clips' channels. Leader only (AudioDb.may_write); nothing without a
        store. The ingest never waits for this: a page or a transmission is in audio.sqlite before any S3 call."""
        if self.audio.store is None:
            return
        named = False
        said = 0
        while not self._stopping.is_set():
            self.audio.wake.wait(AUDIO_UPLOAD_S)
            self.audio.wake.clear()
            if self._stopping.is_set():
                break
            try:
                if not self._may_write_audio():
                    continue
                if not named:
                    n = self.audio.backfill_channels(self._clip_channels)
                    named = True
                    if n:
                        self.hub.log(f"audio: {n} older clip(s) given their channel (the retention per channel)")
                rows = AUDIO_UPLOAD_ROWS[1] if self.offpeak(time.time()) else AUDIO_UPLOAD_ROWS[0]
                moved = self.audio.upload_pending(limit=rows, pause_s=0.02)
                if moved:
                    left = self.audio.pending()[0]
                    if not left or said == 0 or time.monotonic() - said > 600:
                        said = time.monotonic()
                        self.hub.log(f"audio: {moved} clip(s) moved into the store, {left} still in audio.sqlite")
            except Exception as e:  # never takes the hub down
                self.hub.log(f"audio: uploader error: {type(e).__name__}: {e}")

    def _metrics_audit(self, subject: str, t0: float, t1: float) -> list[dict]:
        """The Settings audit's changes to a channel (its squelch, its record / transcribe choices) in [t0, t1): the
        graphs' annotations beside the station's own events (sizeup/cloud/metricstore.py)."""
        return self.cad.store.q("SELECT at, operator, key, old, new FROM settings_audit WHERE section = 'radios' AND "
                                "key IN (?, ?) AND at >= ? AND at < ? ORDER BY at LIMIT 500",
                                (f"squelch/{subject}", f"channel/{subject}", t0, t1))

    def _memwatch(self):
        """The memory watchdog (sizeup/cloud/memwatch.py): notices on the status topic, a planned handover when high."""
        from sizeup.cloud.memwatch import MemWatch
        n = getattr(self.health, "notifier", None)

        def notify(title: str, body: str, priority: int) -> None:
            if n is not None:
                n.send(title, body, priority)

        def since_traffic() -> float | None:
            t = getattr(self, "traffic_at", None)
            return None if t is None else time.monotonic() - t
        self.memwatch = MemWatch(notify, since_traffic, self.hub.log, planned=self.cad.update_notice.planned,
                                 also=self.health.watchdog)   # the Health monitor's heartbeat and watchdog
        return self.memwatch

    def apply_station_renames(self) -> int:
        """Renames not yet moved (hub.sqlite meta "station_renames", StationRegistry.moves) applied to the station's
        signal metrics: each former id's rows from before its rename moved to the id it is now (a later row under it is
        another station's), in chunks, never on an admin's request. Run at the janitor's turn, and once
        the store settles (a takeover restores a copy that may be from before a rename: metrics.sqlite isn't
        replicated). The janitor's rollups wait while it runs (_renaming). Moved anything: a copy goes up soon. The
        rows moved."""
        store = getattr(self, "metric_store", None)
        if store is None or not store.settled or not self._renaming.acquire(blocking=False):
            return 0
        try:
            n = 0
            for old, (new, at) in self.hub.stations.moves().items():
                m = store.rename_station(old, new, before=at)     # (only its rows from before the rename)
                if m:
                    self.hub.log(f"stations: station metrics: {m} row(s) moved from {old} to {new}")
                    ins = getattr(self, "metric_insight", None)     # #606: its suggestions / sparks / shifts follow
                    if ins is not None:
                        ins.renamed(old, new)
                n += m
            if n:
                store.copy_soon()
            return n
        except fence_mod.FencedWrite:
            return 0                               # not the leader now: the next one does it
        finally:
            self._renaming.release()

    def forget_station_metrics(self, sid: str, max_chunks: int | None = None) -> int:
        """A deleted station's signal metrics removed (Hub._station_deleted, #1113), and what was worked out from them.
        Only while its deletion is pending (StationRegistry.pending_deletions), which it ends; on a standby (fenced), or
        when it fails, it stays pending (the leader's janitor resumes it: resume_station_deletions) and its rows stay
        ignored when read. The rows deleted."""
        from sizeup.cloud.metricstore import MetricsError
        reg = self.hub.stations
        store = getattr(self, "metric_store", None)
        if store is None:
            return 0
        with self._forgetting:                     # (the delete's thread and the janitor's resume: one at a time)
            if sid not in reg.pending_deletions():
                return 0
            try:
                n = store.forget_station(sid, max_chunks=max_chunks)
            except fence_mod.FencedWrite:
                return 0                           # not the leader: the next one's janitor resumes it
            except MetricsError as e:              # counted again (it is the hub's station now): kept
                self.hub.log(f"stations: {sid}: station metrics kept: {e}")
                reg.deletion_done(sid)
                return 0
            except Exception as e:  # noqa: BLE001 - its rows are ignored when read anyway; resumed at the next turn
                self.hub.log(f"stations: {sid}: station metrics not deleted: {type(e).__name__}: {e}")
                return 0
            if store.holds(sid):                   # (the turn's budget spent: the next turn goes on)
                return n
            reg.deletion_done(sid)
        ins = getattr(self, "metric_insight", None)
        if ins is not None:
            ins.forget_station(sid)
        if n:
            self.hub.log(f"stations: station metrics: {n} row(s) of deleted {sid} removed")
            store.copy_soon()
        self._stt_arrival_cache = None
        return n

    def resume_station_deletions(self) -> int:
        """Deleted stations whose rows weren't all removed (a restart, a failover, the CLI's delete): finished now (the
        janitor's turn), RESUME_CHUNKS chunks a station a turn at most (a backlog never holds up the turn's rollups:
        the next turn goes on). The rows deleted."""
        return sum(self.forget_station_metrics(sid, RESUME_CHUNKS) for sid in self.hub.stations.pending_deletions())

    def _metrics_backup(self) -> None:
        """The station metrics' copies (sizeup/cloud/metricstore.py backup_turn): settle from the bucket, then a copy
        every 3 h. The leader's only (the store checks); never takes anything down."""
        from sizeup.cloud.metricstore import BACKUP_TURN_S
        while not self._stopping.wait(BACKUP_TURN_S):
            try:                                   # (#677) the STT input arrival delays measured since: into the store
                self.stt_arrival_flush()
            except Exception as e:  # noqa: BLE001
                self.hub.log(f"metrics: STT input arrival: {type(e).__name__}: {e}")
            try:
                if self.metric_store.backup_turn() in ("restored", "none"):
                    self.apply_station_renames()   # settled from a copy: a rename since it was made, again
            except Exception as e:  # noqa: BLE001
                self.hub.log(f"metrics: backup error: {type(e).__name__}: {e}")
            try:                                  # every transcript as written (#639): stt.sqlite's copies, the same way
                self.stt_runs.backup_turn()
            except Exception as e:  # noqa: BLE001
                self.hub.log(f"stt runs: backup error: {type(e).__name__}: {e}")

    def _hub_janitor(self) -> None:
        first, wait = True, JANITOR_FIRST_S
        while not self._stopping.wait(wait):
            t0 = time.monotonic()
            try:
                self._clean_hub(background=True)
            except Exception as e:  # cleanup must never take the display down
                self.hub.log(f"hub: cleanup error: {type(e).__name__}: {e}")
            if (took := time.monotonic() - t0) >= 1:
                self.hub.log(f"hub: cleanup took {took:.1f} s")
            if first:                             # the rest from 10 min on: metrics.sqlite may still be restoring
                first, wait = False, 600.0 - JANITOR_FIRST_S
                continue
            wait = 600.0
            try:                                  # the app's ended sign-ins (#558), where the sign-in is built
                if prune := getattr(self, "mobile_prune", None):
                    prune()
            except Exception as e:  # noqa: BLE001 - never takes anything down
                self.hub.log(f"mobile sign-in: prune error: {type(e).__name__}: {e}")
            try:                                  # every transcript as written (#639): KEEP_DAYS, a batch a pass
                self.stt_runs.prune()             # (the leader's only: Runs checks)
            except Exception as e:  # noqa: BLE001 - never takes anything down
                self.hub.log(f"stt runs: prune error: {type(e).__name__}: {e}")
            try:                                  # the station metrics: renames, rollups, retention
                self.metrics_turn()
            except Exception as e:  # noqa: BLE001 - never takes anything down
                self.hub.log(f"metrics: maintenance error: {type(e).__name__}: {e}")
            try:                                  # ... then the shift checks (#606): Health's warnings, never a push
                self.metric_insight.turn()
            except Exception as e:  # noqa: BLE001 - never takes anything down
                self.hub.log(f"metrics: shift check error: {type(e).__name__}: {e}")

    def metrics_turn(self) -> dict | None:
        """The janitor's station-metrics turn: the renames, then the rollups and retention (maintain), which wait for
        the next turn while a move runs (a rollup of a move half done would be wrong). None: skipped for a move."""
        self.apply_station_renames()
        self.resume_station_deletions()
        if not self._renaming.acquire(blocking=False):
            return None
        try:
            return self.metric_store.maintain()
        finally:
            self._renaming.release()

    def start(self) -> HubApp:
        self.migrate_engines()                    # (#896: the engine selector's one-time migration, audited)
        self.hub.stations.record_primary()        # (the leader only; else at its first station request)
        threading.Thread(target=self._hub_janitor, name="hub-janitor", daemon=True).start()
        threading.Thread(target=self._audio_uploader, name="audio-uploader", daemon=True).start()
        threading.Thread(target=self._metrics_backup, name="metrics-backup", daemon=True).start()
        threading.Thread(target=self.health.run, args=(self._stopping,), name="station-health", daemon=True).start()
        threading.Thread(target=self.swaps.run, args=(self._stopping,), name="dongle-swap", daemon=True).start()
        threading.Thread(target=self.error_watch.run, args=(self._stopping,), name="hub-errors", daemon=True).start()
        threading.Thread(target=self._memwatch().run, args=(self._stopping,), name="memwatch", daemon=True).start()
        # "update coming" on the consoles: a standby's beacon read (sizeup/updatenotice.py; nothing without a bucket)
        threading.Thread(target=updatenotice.watch, args=(self._stopping, self.cad.update_notice),
                         kwargs={"log": self.hub.log},
                         name="update-notice", daemon=True).start()
        threading.Thread(target=self._aws_watch, name="aws-sweep", daemon=True).start()
        self.sttpool.start()                      # the GPU workers' queue (#639): empty, nothing written
        infer_mod.install(self.infer_lane.start())  # the LLM lane: sizeup.cloud.infer.submit() asks it from now on
        self.hub.failover.on()                    # (a channel given to a station: its thread)
        self.catchup.start()                      # its first look minutes from now: no writes at start
        # radio pre-alerts (sizeup/intel): the "intel" thread, as App.start() starts it. Without it every transcript
        # handed to the engine waited in its queue unread: no rule was ever tried on the hub
        self.cad.intel.start()
        self._alarm_recheck()
        self.perf.start()
        self._started = True                      # the phone pre-alert: the hub's own subscription
        self.prealert_sync()
        self.start_sources()                      # held reports and promotion (#297); the adapters are the station's
        self.start_layers()                       # the maps' data, as App starts it (road projects too: #225)
        if isinstance(self.stt_terms, stt_terms.TermStore):
            self.stt_terms.start()                # the private term lists (sizeup/stt_terms.py): now, then every 5 min
        self._terms_cleanup()                     # ([stt] terms_aws off: the term vocabularies made before deleted)
        if self.vocab is not None and self.vocab.state()["state"] == "PENDING":
            self.vocab.poll()
        try:
            self._aws_recover()
        except Exception as e:  # never in the way of starting
            self.hub.log(f"hub: could not resume Amazon Transcribe work: {type(e).__name__}: {e}")
        try:
            self._pool_recover()
        except Exception as e:  # never in the way of starting
            self.hub.log(f"hub: could not resume the pool's clips: {type(e).__name__}: {e}")
        try:
            self._second_recover()
        except Exception as e:  # never in the way of starting
            self.hub.log(f"hub: could not resume the second readings: {type(e).__name__}: {e}")
        return self

    def stop(self) -> None:
        from sizeup.timing import Phases
        t = Phases("stop")                             # the drain's share of a deploy (#264): where it goes
        self._stopping.set()
        self.hub.failover.stop()
        self.cad.intel.stop()                          # (a flag: the thread ends at its next wait)
        infer_mod.uninstall(self.infer_lane)
        self.infer_lane.stop()                         # (what it had: None at once; the intel engine goes on without)
        left = self.sttpool.stop(fall_back=False)   # (what a GPU worker had stays "pending": the next start routes it)
        if left:
            self.hub.log(f"stt pool: stopping with {left} clip(s) still out: the next start sends them the AWS way")
        steps = [("catch-up", self.catchup.stop), ("perf", self.perf.stop)]
        if self.prealert is not None:
            steps.append(("pre-alert", self.prealert.stop))
        # then what start_sources() started, as App.stop does (after the layers, which keep their turn in the time
        # given): the address history's thread, left running, kept the whole hub alive after its stop (#984: a test
        # worker kept every hub it had made, GBs, and CI's runner ran out of memory)
        steps += [("sources", self.cad.sources.stop), ("layers", self.stop_layers),
                  ("radio log", self.cad.radiolog.stop), ("address history", self.cad.addrs.stop),
                  ("copies", self.hub.comparing.stop)]       # (last: only a measurement)
        late = _bounded(steps, STOP_LAYERS_S, self.hub.log)
        # the writers to cad.sqlite that App.stop() stops too, with a budget of their own (they don't eat the layers'):
        # the radio log's worker and backfills joined (up to WRITERS_STOP_S), the address history's thread joined and its
        # connections closed, so nothing is left writing at the handover
        late_w = _bounded([("radio log", lambda: self.cad.radiolog.stop(WRITERS_STOP_S)),
                           ("address history", self.cad.addrs.stop)], WRITERS_STOP_S + 1.0, self.hub.log)
        if late_w:
            self.hub.log(f"hub: stop: {late_w} still stopping: going on without it")
        t.mark("layers")
        if late:                                       # (#546: a slow one never keeps the final sync from happening)
            self.hub.log(f"hub: stop: {late} still stopping after {STOP_LAYERS_S:g} s: going on without it")
        if self.aws is not None:
            self.aws.stop()
            t.mark("speech-to-text")
        try:
            self.sync()
        except Exception:
            pass
        t.mark("sync")
        self.hub.log(t.line())
