"""Station health (GitHub #79, #35): know when the station is behind, updating, failed or quiet, and say so.

The station (StationLink.status(), every 5 s with the rest of its state post) adds "health": this machine's
CPU, memory, disk, temperature, when sizeup and the machine last started, and each radio program as it
runs (station_metrics()). A station from before this sends none: the hub then works from its radio and
SDR rows alone.

The hub (StationHealth, on HubApp) builds one `station_health` structure from what the station sent (model())
and checks it every TICK_S for these conditions, each with a text, a severity, a start time, and a recovery
notice when it clears:

    silent        no state post for [alerts] silent_min (3)                                critical
    id_mismatch   "Station rejected: id mismatch (station says X, token is Y)": the        critical
                  station's posts refused (401 id_mismatch) in the last MISMATCH_HOLD_S
                  (sizeup/cloud/stations.py; two or more): it is up and trying, but the hub
                  won't take it (its [station] id isn't its token's). Decided on the hub's own
                  data; pushed once it has gone on MISMATCH_NOTIFY_S (45 s)
    behind        on another build than the hub's for behind_min (15)                      warning
    update        the update to the hub's build failed or was rolled back                  warning (critical:
                                                                                           the rollback failed too)
    sdr:<serial>  a dongle the station had is gone (unplugged): its job, a new dongle that    critical
                  fits (sizeup/radio/replace.py), its Receivers row (who.link, the push's
                  click); cleared by the dongle leaving the config: "removed from config",
                  never "Recovered" (_removed)
    noaudio:<serial> a dongle that opens but streams no audio (#703: out until it streams     critical
                  again, a person picks its job, or a replug); once, never per stall
    dup:<serial>  two or more dongles on the station share one serial (#242): nothing of  critical
                  ours opens that serial until one is renamed (sizeup-station sdr-serial)
    job:<job>     a dongle's job (a channel) not running for JOB_GRACE_S                   critical
    group:<name>  an antenna group short of dongles for JOB_GRACE_S (sizeup/radio/groups.py): warning
                  the jobs of its mapping left without one (its stand-ins run the higher ones); or
                  listing a job no dongle has as its own; or a dongle running a job against it
                  (kept at startup: a fire job is never turned off by a lock)
    group         the station's antenna groups file unreadable: dropped, every dongle unlocked     warning
    whisper       speech-to-text (whisper-server) down for down_min (2)                    warning
    recorder      trunk-recorder down for down_min while its dongle job is on              critical
    cover:<job>   "Fire/EMS 15 down: SDR V4 gone": our dispatch coverage lost (2026-11-24: the county   critical,
                  P25 job and South 2 lost ~6 h, only "Still:" pushes noticed): a dispatch job (P25_JOB,  urgent
                  trunk-recorder's; and each paging channel, kind "paging") this station runs and
                  nothing runs or hears, for COVER_DOWN_S (5 min), whatever the cause (a dongle gone,
                  trunk-recorder down, "P25 trunk silent", an antenna group short, no audio #703, held by
                  another app, its job down). See "Dispatch coverage" below
    cover:station the station silent past COVER_DOWN_S: all its dispatch jobs, one alert           critical, urgent
    stuck:<chan>  a channel's squelch open without a break (#116's flag)                   warning
    fault:<chan>  a channel's reader hitting processing errors (sizeup/radio/readerguard.py:   critical
                  FAULT_N a minute): it reads on, but transmissions may be cut or lost
    trunk         "P25 trunk silent" (#258): trunk-recorder running but no call on ANY       critical
                  talkgroup for the trunk window, or the control channel lost (its decode
                  rate under 2/s) for CC_LOST_S: see "The P25 trunk" below
    outbox        events waiting on the station for outbox_min (5): it couldn't reach the  warning
                  hub (invisible here until it comes back: worked out from the age of the
                  oldest event it reports)
    rejected:<type> "Station event rejected by hub: <type>": a page, its text, an alarm or an  critical
                  incident source's event the hub refuses for good, held in the station's
                  quarantine (sizeup/cloud/outbox.py): sent again slowly, then stuck until a
                  person drops it; "Station alarm delivered late, not raised" for one the hub
                  took too late (sizeup/cad/alarms.py MAX_AGE_S); also any other type (a
                  recording) refused as bad_json once it is stuck after its tries (RESEND_REASONS)
    rejected_minor:<type> another type refused, for REJECTED_RECENT_S after its last refusal,   warning
                  or refused as bad_json and still being sent again (its next try)
                  (its own mute kind: muting it never hides a critical one)
    disk          the station's disk over disk_pct (90) full                               warning (critical
                                                                                           from DISK_CRITICAL)
    stt_backlog   the station's whisper queue (sizeup/stt.py SttQueue, #195, #300): its oldest   warning
                  clip that matters (not a context talkgroup's, those are shed) waiting STT_BACKLOG_S
                  (10 min); one episode until it has been under STT_CLEAR_S (2 min) for
                  STT_CLEAR_HOLD_S (15 min). Pushed once, when the oldest has waited STT_NOTIFY_S
                  (20 min), with how many wait and the main cause; "Recovered" only for a pushed one
    transcribe    Amazon Transcribe on the hub failing long enough that its breaker is     warning
                  open (sizeup/transcribe.py, #195): AWS's reason (timed out, AccessDenied,
                  credentials, throttled, billing); the AWS channels run the station's
                  whisper meanwhile. Decided on the hub's own data, the station silent or not
    aws_budget80  this month's Amazon Transcribe cost at BUDGET_WARN (80 %) of the limit   warning
    aws_budget    ... at the limit: the AWS channels use the station's whisper (pages and   critical
                  Fire/EMS 15 keep AWS within the reserve, sizeup/transcribe.py)
    litestream    the hub's Litestream older than 0.5.18 (its supervisor says so: sizeup/handoff.py      warning
                  MIN_LITESTREAM, SIZEUP_LITESTREAM_WARNING): an image with the old pin
    replication_checks  the hub runs with SIZEUP_HANDOFF_SKIP_REPLICATION_CHECKS=1 (docs/cloud.md: an       warning
                  operator's override for a false positive, to be removed)
    adapter_twice:<id>  a listening station (sizeup/cloud/listen.py) sends incident-source events: its        critical
                  adapter polls beside the primary's. Dropped, never applied
    no_carrier:<unit>  a channel given to a station (sizeup/cloud/failover.py) whose carrier doesn't work,    critical
                  with no other to take it, for UNCOVERED_S
    tapout:<what> the ring detector posting to the hub (sizeup/prealert.py health_alert): detector (stuck or   critical
                  not armed) and ntfy (the crew page refused) are critical; page:<ring> (a ring not paged), silent and fault are warnings

While the station is silent (or before it first reports) the other conditions keep the state they had:
nothing starts or clears on old data.

One channel or talkgroup silent is never an alert (#258: fireground is quiet for hours, HPN Tower closes overnight,
Fire/EMS 15 can be quiet for an hour): it is a hint in the panel (Settings > Station > Health), with when it was last heard,
once it is silent HINT_FACTOR (3) times its usual gap and at least HINT_MIN_S (30 min). An FM channel whose squelch
opens on noise (CHATTER_PER_MIN short opens a minute, sizeup/radio/fm.py) is a hint too. The usual gap:

    learned  from the channel's own gaps between transmissions (the last GAPS_MAX; each also filed under the 6-hour
             part of the day it started in, station time: 00-06, 06-12, 12-18, 18-24), GAPS_MIN of them first
    usual    the 90th percentile gap (9 in 10 gaps are shorter) for each part of the day the silence spans, the
             largest of them (a silence from 22:55 is judged by the night's gaps too); a part of the day with fewer
             than QUIET_TOD_MIN gaps uses the whole day's
A talkgroup ("tg:307") is heard from the station's health["heard"] (its main talkgroups' last calls), its state the
P25 job's.

The P25 trunk (#258): the whole system silent is the alert. The P25 job's row hears a call on any talkgroup
trunk-recorder writes, so its last_heard is the system's last call:

    window   p25_silent_min (20 min) by day, p25_silent_night_min (60 min) for a silence that reaches 00-06; longer
             when learned: QUIET_FACTOR (4) times the system's usual gap (above, from QUIET_GAPS_MIN gaps) for the
             parts of the day it spans. Never shorter than the default: a county system with dozens of talkgroups
             doesn't go 20 min without a call by day, and the control channel (below) catches a fast outage
    from     its last call, and never before trunk-recorder was seen running (a recorder just back is given the
             window to hear one; down, it is the recorder alert's)
    control  the station's trunk-recorder log: a run of "Control Channel Message Decode Rate" lines under 2/s
             (sizeup/radio/recorder.py ControlChannel) lasting CC_LOST_S: the alert at once, whatever the window; with
             every rate logged ("controlWarnRate": -1, #547), none for CC_LOST_S is the same (its decoder stopped)
    clears   at the next call (or the control channel decoding again)

The radio pre-alerts' engine (sizeup/intel) is a line per pack on the panel, never an alert: transcripts in the pack's
scope / considered in 24 h and when one was last in scope, a warning once a pack that is on has had none for 24 h
(sizeup/intel/counters.py: no rule can match what is never in scope).

Each alert is logged once when it starts and once when it clears, shown to admins on Settings > Station > Health
(GET /api/cad/health, static/health.js; never in the state push nor as a banner, #203), and pushed to the
status topic ([alerts] status_topic, else ntfy_topic: sizeup/notify.py route()): at most one push per condition per repeat_min (15), plus its recovery (only for an episode that was pushed). A critical
one still on is pushed again ("Still: ...") every remind_min (180; 0: never), muted or panel-only ones not (#547).

Dispatch coverage (2026-11-24): the county P25 job or the paging channel not running is the one outage that matters
most, so it is its own alert, "cover:<job>", pushed at URGENT_PRIORITY (ntfy 5, "urgent": the only level a phone may
let through Do Not Disturb) once the job has been down COVER_DOWN_S (5 min) IN ALL within the last COVER_WINDOW_S
(10 min): 5 min straight, or a job flapping or crash-looping (_cover_step()). Then again ("Still: ...") every
COVER_REMIND_S (30 min, whatever remind_min), and "All clear: <job> back" only once it has run again COVER_SETTLE_S
(2 min) WITHOUT A BREAK: a short up never ends it. Its causes (its dongle's sdr / noaudio / dup, job:<job>, recorder,
trunk, an antenna group short only of lost dispatch jobs) are pushed as before until it fires (a dongle swap: "SDR
gone" at once, no urgent push); from then on they are said by it ("covered_by"), unless it is muted. The P25 job's
causes include "P25 trunk silent" (trunk-recorder runs, no call or the control channel lost: counted from its since, so
pushed when it starts); "SDR held by shortfinal" says who to switch it Off in. The station silent is STATION_COVER,
"Fire/EMS 15, South 2 down 5 min: station silent", counted the same way from its last post, "All clear: station back"
once it has reported 2 min straight; "Station silent" is its own condition, never pushed by itself (unless "Dispatch
coverage" is muted). Back from silent, a job already lost before it carries on (pushed at once); one lost only on the
first posts back ("starting") is given JOB_GRACE_S first. Not counted, its 5 min starting again after: the station's
update switch (_switch_window(): the updater's phase "switch", services stopping and restarting, and UPDATE_GRACE_S
after it ended, SWITCH_HOLD_MAX_S at most; never its build or the staged wait, when the radios keep running; the first
update to a release with phases runs on the old updater, so that one switch isn't known). The counting is kept in
hub.sqlite (a restart 4 min in still pushes at 5). Its own mute kind ("cover"), for a time only; a "silent" mute mutes
STATION_COVER too; a "trunk" (or "sdr" ...) mute doesn't mute cover:<job>.

Fire/EMS 15 or a paging channel the station has but nothing runs ("off:<job>"): "South 2 Off (set by person)" once
(priority 4, no reminders), "(no dongle runs it)" after a swap that left none; set Off by auto: urgent, as our dispatch
lost.

Every other P25 system the station runs (#409: MRRS, "context" or not) is a dispatch job of its own, "p25down:<label>"
("MRRS down: crash-looping"), counted, pushed (urgent), reminded and cleared exactly as the county's, muted apart
(kind "p25down": muting a known MRRS outage never mutes Fire/EMS 15 or paging, nor the reverse) (2026-12-03: MRRS
crash-looped and then hung for 4 h, unseen). Down is the station's P25 signal (status "p25": "down": trunk-recorder not
running, crash-looping or its service silent; "hung": running, its control channel under 2/s for a minute or nothing
logged; sizeup/radio/trunkrecd.py), else, only from a station that sends no "p25" at all, the system's row (down; its
control channel under 2/s a minute: hung; held by another app or off: neither). A system under a reception test is
never in it.
Never traffic: a quiet talkgroup is no fault. The county's own signal is one more cause of cover:Fire/EMS 15, never a
second alert.

A push that ntfy didn't take (the Notifier gave up after its retries) is tried again after PUSH_RETRY_S, up to
PUSH_RETRIES times: before, a lost first push was marked sent, so the next word was the "Still:" 3 h later. A first push
that failed after its alert cleared counts as never made (no "Recovered" for it); a recovery ("All clear",
"Recovered") ntfy didn't take is tried again the same way.

Flapping (#340), for every alert: one that clears is "settling" for SETTLE_S (15 min; SETTLE_FLAPPING_S, 30 min, once it
has come back FLAP_N (3) times within FLAP_WINDOW_S (1 h)). Back before it settles, it is the same episode: no second
push and no "Recovered"; "Recovered" is pushed only once it has settled (with how often it flapped). A flapping
episode's push says so. Each alert's own grace (held()) is as before.

Muted (#340, Settings > Platform > Alerts > Pushes, admins): an alert kind (MUTE_KINDS) muted, until a time or until
unmuted (settings section MUTE_SECTION, kind -> {"until": epoch | null}), is shown on Settings > Station > Health as before,
marked muted, and not pushed; one pushed before the mute still gets its "Recovered". The hub's own error spikes (sizeup/errwatch.py) are "hub_errors".
"metrics_shift" (#606, sizeup/cloud/metricsinsight.py: a channel's signal shifted after an event) is a hint, never pushed:
muted, it isn't shown.
Alerts and 24 h of their history are kept in hub.sqlite (meta "health"), so a redeploy neither forgets nor
repeats them.

    GET /api/cad/health        the panel (Settings > Station > Health): the model, the alerts, the history, the
                               thresholds; admins only (sizeup/cad/api.py ADMIN_READS, #203)
    GET /api/station/status    the deploy check (tools/deploy_check.py): the hub's build, the station's, its
                               update state and last update line, the alerts. Read only: the station token
                               or the status token (status_token()), which can do nothing else

    python -m sizeup.cloud.health status-token     the status token for SIZEUP_STATION_TOKEN (from the env)
"""

from __future__ import annotations

import hashlib
import hmac
import inspect
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from sizeup import tz
from sizeup.channels import CHATTER_PER_MIN
from sizeup.cloud.autoupdate import public, same_build, short
from sizeup.cloud.outbox import CRITICAL_KINDS

TICK_S = 5.0
JOB_GRACE_S = 60.0          # a dongle's job may be down this long (a restart, a switch) before it is an alert
DISK_CRITICAL = 97.0
HISTORY_S = 24 * 3600.0
HISTORY_MAX = 500
GAPS_MAX = 200              # per channel: the last this many gaps between transmissions
GAPS_MIN = 10               # ... at least this many before a silence hint
HINT_FACTOR = 3.0           # silent this many times its usual (90th percentile) gap
HINT_MIN_S = 30 * 60.0      # and at least this long
SAVE_GAPS_S = 600.0
QUIET_GAPS_MIN = 30         # gaps learned (the whole day) before the P25 trunk's own gaps lengthen its window
QUIET_TOD_MIN = 10          # ... in a part of the day before its own gaps are used (else the whole day's)
QUIET_FACTOR = 4.0          # the trunk silent this many times its usual gap for that time of day
TRUNK_DAY_S = 20 * 60.0     # [alerts] p25_silent_min: no call on any talkgroup this long is "P25 trunk silent"
TRUNK_NIGHT_S = 60 * 60.0   # [alerts] p25_silent_night_min: ... for a silence that reaches the night (00-06)
NIGHT_PART = 0              # the part of the day (00-06) the night window is for
CC_LOST_S = 120.0           # the control channel decoding under 2 messages / s this long: the trunk alert at once
CC_WARN = 10.0              # trunk-recorder's default controlWarnRate: a rate at or over it is a healthy one (#547)
CC_SILENT_NOTIFY_S = 300.0  # "no decode rate" pushed only this long after it began: the station's watchdog restarts a hung
                            # decoder at 2 min (sizeup/radio/trunkrecd.py), and one it healed is never a page (#547)
REMIND_S = 3 * 3600.0       # [alerts] remind_min: a pushed critical alert still on is pushed again this often (#547)
COVER_DOWN_S = 300.0        # a dispatch job (the county P25 job, a paging channel) not running this long: the urgent push
COVER_REMIND_S = 1800.0     # ... pushed again this often while it lasts (not remind_min)
COVER_SETTLE_S = 120.0      # ... "All clear" once it has run again this long without a break (a short up never settles it)
COVER_WINDOW_S = 600.0      # lost: down COVER_DOWN_S in all within the last this long (a flapping or crash-looping job too)
UPDATE_GRACE_S = 300.0      # the updater's switch (its phase "switch", services restarting) and this long after it ends:
SWITCH_HOLD_MAX_S = 600.0   # ... no dispatch coverage alert starts in it; the whole hold this long at most from the switch
STATION_COVER = "cover:station"   # the station silent: all its dispatch jobs, one urgent alert
URGENT_PRIORITY = 5         # ntfy "urgent" (max): the level a phone may let through Do Not Disturb
PUSH_RETRY_S = 60.0         # a push ntfy didn't take: tried again this long after ...
PUSH_RETRIES = 3            # ... at most this many times per alert
# the monitor's own heartbeat and watchdog (StationHealth.watchdog: run from the memory watchdog's thread, never this one's)
HEARTBEAT_S = 600.0         # "health: ok, N checks, M alerting, last run Xs ago" this often
WATCHDOG_S = 90.0           # no tick completed this long (3 of the memory watchdog's 30 s checks): "Health monitor
                            # stalled", critical, pushed past the monitor; "Recovered" once ticks complete again
WATCHDOG_PUSH_GAP_S = 600.0  # ... never pushed again sooner than this after its last "stalled" push (a flapping tick)
TOD_PARTS = 4               # 6-hour parts of the day for the learned gaps
NOT_CHANNELS = ("STT", "Voice", "Hub", "Station", "trunk-recorder")
REFUSED_HINT_S = 600.0           # a part of the station's post left out for its shape (Hub._refused): a hint this long
LINK_RESTART_HINT_S = 3600.0     # a station link thread that started again: a hint this long (StationLink.restarts)
OUTBOX_NOTE_HINT_S = 24 * 3600.0  # the station outbox's own note (a file set aside, a new epoch): a hint this long
STATUS_KEY = b"sizeup-status-token-v1"
P25_JOB = "Fire/EMS 15"
STT_BACKLOG_S = 600.0       # the station's whisper: its oldest live clip waiting this long is an alert (#195) ...
STT_CLEAR_S = 120.0         # ... until the oldest waits less than this ...
STT_CLEAR_HOLD_S = 900.0    # ... for this long: one episode, however the queue wobbles (#300)
STT_NOTIFY_S = 1200.0       # pushed only while the oldest has waited this long (a shorter one: the panel, no push)
MISMATCH_NOTIFY_S = 45.0    # "Station rejected": pushed only once it has gone on this long (a rename's in-flight post
                            # never pushes)
NOTIFY_AFTER = {"stt_backlog": STT_NOTIFY_S, "id_mismatch": MISMATCH_NOTIFY_S}   # pushed only this old (from since)
BUDGET_WARN = 0.8           # this month's AWS cost at this share of the limit: a warning (and a push)
SETTLE_S = 15 * 60.0        # #340: "Recovered" only once an alert has stayed clear this long; back sooner: one episode
SETTLE_FLAPPING_S = 30 * 60.0   # ... this long for one flapping:
FLAP_N = 3                  # back this many times ...
FLAP_WINDOW_S = 3600.0      # ... within this long
HUB_OWN = ("silent", "id_mismatch", "transcribe", "aws_budget80", "aws_budget", "mobile_config")   # decided on the hub's own data, the station silent or not
REPLICA_STALE = 3.0         # the Replicas row says "stale" when the last check is this many leader intervals old


def hub_own(key: str) -> bool:
    """Decided on the hub's own data (the replicas too: "replica:cad"), the station silent or not."""
    return key in HUB_OWN or str(key).startswith(("replica:", "tapout:", "adapter_twice:", "no_carrier:"))
MUTE_SECTION = "alert_mutes"    # the CAD settings section of the mutes (sizeup/cad/settings.py _mutes_op)
# The alert kinds an admin may mute (#340): the part of an alert's key before ":" (aws_budget80 is aws_budget's).
MUTE_KINDS = {"adsb": "ADS-B receiver down", "whisper": "Speech-to-text down", "stt_backlog": "Speech-to-text behind",
              "job": "Channel not running", "sdr": "SDR gone", "noaudio": "SDR no audio", "group": "Antenna group short", "dup": "Duplicate dongle serial",
              "recorder": "trunk-recorder down", "trunk": "P25 trunk silent", "stuck": "Channel stuck open",
              "fault": "Channel processing errors",
              "cover": "Dispatch coverage lost (urgent)", "p25down": "Other P25 system down (urgent)",
              "off": "Dispatch channel Off",
              "silent": "Station silent", "id_mismatch": "Station rejected (id mismatch)", "behind": "Station behind the hub", "update": "Station update failed",
              "outbox": "Station's events backing up", "rejected": "Station event rejected (critical)",
              "rejected_minor": "Station event rejected (other)",
              "disk": "Station disk full",
              "transcribe": "Amazon Transcribe failing", "aws_budget": "Amazon Transcribe monthly limit",
              "hub_errors": "Hub errors", "litestream": "Litestream too old",
              "replication_checks": "Takeover checks skipped",
              "tapout": "Tapout ring detector", "adapter_twice": "Incident adapter on a second station",
              "no_carrier": "Channel without a working station",
              "metrics_shift": "Signal shift warnings"}   # #606: Health hints only, never pushed; muted: not shown
MUTE_TIMED_ONLY = ("silent", "id_mismatch", "trunk", "job", "rejected", "cover", "p25down", "off", "tapout", "adapter_twice",
                   "no_carrier")   # critical ones: muted for a time
                                                                                   # only, never until unmuted
# the mute list's hover (Settings > Platform > Alerts > Pushes > Mute alerts)
MUTE_HINTS = {"cover": "Fire/EMS 15 or paging lost 5 min: urgent push. Muting its causes (SDR gone, trunk-recorder down, "
                       "P25 trunk silent ...) doesn't mute it: to silence dispatch-lost pushes, mute this. Planned dongle "
                       "work: mute this for the time it takes (two short swaps within 10 min count together)",
              "trunk": "This alert only: to silence dispatch-lost pushes, mute \"Dispatch coverage\"",
              "p25down": "Another P25 system (MRRS) down 5 min: urgent push. Fire/EMS 15 and paging stay on \"Dispatch "
                         "coverage\": muting one never mutes the other",
              "silent": "Also mutes the station's dispatch-lost push (\"station silent\")",
              "tapout": "All of the ring detector's alerts: silent, detector stuck or not armed, ntfy refusing the "
                        "crew page, faults",
              "off": "Fire/EMS 15 or paging switched Off: one push (urgent when auto set it Off)"}
COVER_KINDS = ("cover", "p25down")   # dispatch coverage's alerts: our dispatch (cover:<job>), another P25 system
                                     # (p25down:<label>): counted, pushed, reminded and cleared alike; muted apart
REJECTED_RECENT_S = 24 * 3600.0     # a non-critical event the hub refused: a warning this long after its last refusal


def _app(held_by) -> str:
    """Who holds a dongle (the station's held_by: {app, mode}, sizeup/radio/claims.py): "shortfinal"."""
    if isinstance(held_by, dict):
        return str(held_by.get("app") or "another app")[:40]
    return str(held_by or "another app")[:40]


def _takes_done(send) -> bool:
    """A notifier's send() that takes done= (sizeup/notify.py Notifier, KindNotifier: the push's outcome)."""
    try:
        ps = inspect.signature(send).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == "done" or p.kind is p.VAR_KEYWORD for p in ps)


def alert_kind(key: str) -> str:
    """An alert's key -> its kind for muting: "job:FG1" -> "job", "aws_budget80" -> "aws_budget"."""
    k = str(key).partition(":")[0]
    return "aws_budget" if k == "aws_budget80" else k


def _quarantine(q, skew: float = 0.0) -> dict:
    """The station's quarantine as it reported it (sizeup/cloud/outbox.py summary(): the events the hub refused), checked;
    its times on the hub's clock. A station from before this reports none: nothing."""
    q = q if isinstance(q, dict) else {}
    num = (lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None)
    rows = []
    for r in (q.get("rows") if isinstance(q.get("rows"), list) else [])[:20]:
        if not isinstance(r, dict) or not isinstance(r.get("kind"), str) or num(r.get("first_at")) is None:
            continue
        rows.append({"kind": r["kind"][:40], "reason": str(r.get("reason") or "")[:40],
                     "error": str(r.get("error") or "")[:200], "first_at": num(r["first_at"]) + skew,
                     "last_at": (num(r.get("last_at")) or num(r["first_at"])) + skew,
                     "tries": int(num(r.get("tries")) or 1), "critical": bool(r.get("critical")),
                     "state": str(r.get("state") or "held")[:10],
                     "next_at": num(r.get("next_at")) + skew if num(r.get("next_at")) is not None else None})
    kinds = {}
    for k, v in list((q.get("kinds") if isinstance(q.get("kinds"), dict) else {}).items())[:40]:
        if isinstance(k, str) and isinstance(v, dict):
            kinds[k[:40]] = dict({f: int(num(v.get(f)) or 0) for f in ("n", "critical", "stuck", "late")},
                                 **{f: num(v.get(f)) + skew if num(v.get(f)) is not None else None
                                    for f in ("critical_first", "minor_first", "minor_last")})
    return {"n": int(num(q.get("n")) or 0), "critical": int(num(q.get("critical")) or 0), "rows": rows, "kinds": kinds}


def _rejected_alerts(q: dict, now: float) -> dict[str, dict]:
    """The events the hub refused, per type, from the station's totals per type (its rows are a sample: the reason and
    the next try). "rejected:<type>" (critical) while a critical one (a page, its text, an alarm, an incident source's
    event) is held on the station: sent again slowly, stuck (no more tries), or an alarm the hub took too late to raise
    (LATE_KEEP_S on the station). Stuck and late ones carry "dismiss": an admin's Dismiss on Health
    (POST /api/cad/health/dismiss) or `sizeup-station quarantine drop`. "rejected_minor:<type>" (a warning, its own mute
    kind: muting it never hides a critical one) for another type refused in the last REJECTED_RECENT_S."""
    out: dict[str, dict] = {}
    rows = q.get("rows") or []
    for kind, c in (q.get("kinds") or {}).items():
        if kind not in CRITICAL_KINDS:
            out.update(_resent_alerts(kind, c, rows, now))
            continue
        crit = [r for r in rows if r["kind"] == kind and r["critical"]]
        if c["critical"]:
            late = c["late"] == c["critical"]
            last = max(crit, key=lambda r: r["last_at"]) if crit else None
            nxt = min((r["next_at"] for r in crit if r["next_at"] is not None), default=None)
            state = (f"{c['stuck']} stuck (no more tries)" if c["stuck"]
                     else "" if late else f"next try {_hhmm(nxt)}" if nxt else "")
            text = (f"{c['critical']} held on the station" + (f" · {last['reason']}" if last else "")
                    + (f": {last['error']}" if last and last["error"] else "") + (f" · {state}" if state else ""))
            out[f"rejected:{kind}"] = {
                "severity": "critical",
                "title": f"Station {kind} delivered late, not raised" if late else f"Station event rejected by hub: {kind}",
                "text": text, "since": c["critical_first"] or min((r["first_at"] for r in crit), default=now),
                **({"dismiss": kind} if c["stuck"] or c["late"] else {})}
        minor = c["n"] - c["critical"]
        if minor > 0 and c["minor_last"] is not None and now - c["minor_last"] <= REJECTED_RECENT_S:
            last = max((r for r in rows if r["kind"] == kind and not r["critical"]), key=lambda r: r["last_at"],
                       default=None)
            out[f"rejected_minor:{kind}"] = {
                "severity": "warning", "title": f"Station event rejected by hub: {kind}",
                "text": f"{minor} kept on the station, not sent again" + (f" · {last['reason']}" if last else "")
                        + (f": {last['error']}" if last and last["error"] else ""),
                "since": c["minor_first"] or c["minor_last"]}
    return out


def _resent_alerts(kind: str, c: dict, rows: list[dict], now: float) -> dict[str, dict]:
    """Another type (a recording, ...) refused: its rows sent again (any type the hub could not read, bad_json: outbox.py
    RESEND_REASONS) are a warning while they still have tries, with the next one, beside the ones kept and never sent
    again ("rejected_minor:<type>"); critical ("rejected:<type>", with Dismiss) only once one is stuck, no more tries."""
    out: dict[str, dict] = {}
    mine = [r for r in rows if r["kind"] == kind]
    stuck = c["stuck"]
    resending = max(0, c["critical"] - stuck - c["late"])
    minor = c["n"] - c["critical"]
    if stuck:
        last = max((r for r in mine if r["state"] == "stuck"), key=lambda r: r["last_at"], default=None)
        out[f"rejected:{kind}"] = {
            "severity": "critical", "title": f"Station event rejected by hub: {kind}",
            "text": f"{stuck} stuck on the station (no more tries)" + (f" · {last['reason']}" if last else "")
                    + (f": {last['error']}" if last and last["error"] else ""),
            "since": c["critical_first"] or min((r["first_at"] for r in mine if r["critical"]), default=now),
            "dismiss": kind}
    recent = minor > 0 and c["minor_last"] is not None and now - c["minor_last"] <= REJECTED_RECENT_S
    if resending or recent:
        parts = []
        if resending:
            nxt = min((r["next_at"] for r in mine if r["critical"] and r["next_at"] is not None), default=None)
            last = max((r for r in mine if r["critical"] and r["state"] == "held"), key=lambda r: r["last_at"],
                       default=None)
            parts.append(f"{resending} sent again" + (f" · {last['reason']}" if last else "")
                         + (f" · next try {_hhmm(nxt)}" if nxt else ""))
        if recent:
            last = max((r for r in mine if not r["critical"]), key=lambda r: r["last_at"], default=None)
            parts.append(f"{minor} kept on the station, not sent again" + (f" · {last['reason']}" if last else "")
                         + (f": {last['error']}" if last and last["error"] else ""))
        since = [t for t in ((c["critical_first"] if resending else None), (c["minor_first"] or c["minor_last"])
                             if recent else None) if t is not None]
        out[f"rejected_minor:{kind}"] = {"severity": "warning", "title": f"Station event rejected by hub: {kind}",
                                         "text": " · ".join(parts), "since": min(since, default=now)}
    return out


def active_mutes(section: dict | None, now: float) -> dict[str, float | None]:
    """The mutes in force at `now` from the settings section: {kind: until (None: until unmuted)}."""
    out: dict[str, float | None] = {}
    for k, v in (section or {}).items():
        if k in MUTE_KINDS and isinstance(v, dict):
            until = v.get("until")
            if until is None or (isinstance(until, (int, float)) and not isinstance(until, bool) and math.isfinite(until)
                                 and until > now):
                out[k] = None if until is None else float(until)
    return out


def status_token(station_token: str, configured: str = "") -> str:
    """The read-only bearer for GET /api/station/status: [cloud] status_token / SIZEUP_STATUS_TOKEN when set,
    else derived from the station token (HMAC-SHA256), so CI never holds a token that can post events."""
    if configured:
        return configured
    if not station_token:
        return ""
    return hmac.new(station_token.encode(), STATUS_KEY, hashlib.sha256).hexdigest()


def context_hints(sq: dict | None, tr: dict | None) -> list[dict]:
    """Settings > Station > Health hints for another P25 system's police (radio-intel PR 3), never alerts: context clips the
    station's whisper shed in the last hour (lost recall, not quiet), and the police AWS budget used up (whisper)."""
    out = []
    n = (sq or {}).get("shed_context_h")
    ctx = ((tr or {}).get("budget") or {}).get("context") or {}
    denied = bool(ctx) and ctx.get("ok") is False
    if isinstance(n, int) and n > 0:
        # on whisper only because its AWS budget is used up: its pre-alerts are being lost, a warning, not a note
        out.append({"channel": "PD", "level": "warn" if denied else "info",
                    "text": f"{n} context clip{'s' if n != 1 else ''} shed in the last hour (whisper busy"
                            + (", PD AWS budget used up" if denied else "") + "): not transcribed, pre-alerts "
                            + ("missed" if denied else "may be missed")})
    if ctx and ctx.get("ok") is False:
        out.append({"channel": "PD", "level": "info", "text": f"AWS budget used: ${ctx.get('usd', 0):.2f} / ${ctx.get('limit_usd', 0):g} in "
                                             f"{ctx.get('month', '')} · on the station's whisper (Settings > Platform > Speech-to-text > Channel engines)"})
    return out


def _hhmm(t: float | None) -> str:
    return tz.hhmm(t)          # the console's time zone, not the container's UTC (#200)


def _dur(s: float) -> str:
    s = max(0, int(s))
    if s < 90:
        return f"{s} s"
    if s < 5400:
        return f"{round(s / 60)} min"
    return f"{s // 3600} h {(s % 3600) // 60} min"


def _fit_name(o: dict) -> str:
    """The new dongle an offer names, by its name (as the card and the console say it): the pick, else the first."""
    c = next((c for c in o["choices"] if c["serial"] == o.get("pick")), o["choices"][0])
    return c["name"] or c["serial"]


def _swaps(sdr: dict | None, now: float, skew: float = 0.0) -> tuple[list[dict], list[dict]]:
    """A dongle swapped for a new one (sizeup/radio/replace.py): the station's offers, shaped for Health's card
    ("New SDR <serial> seen: use it for <jobs>?"), and a hint per antenna group member gone LONG_GONE_S ("<serial>
    missing 1 d: remove from group?", with its one-click action)."""
    from sizeup.radio.replace import LONG_GONE_S

    def rows(v) -> list:                            # (a value of another type, an older or broken station's: none)
        return v if isinstance(v, list) else []
    sdr = sdr if isinstance(sdr, dict) else {}
    offers = []
    for o in rows(sdr.get("replace")):
        if not isinstance(o, dict) or not o.get("missing"):
            continue
        ch = [{k: str(c.get(k) or "")[:64] for k in ("serial", "name", "product", "tuner")}
              for c in rows(o.get("choices")) if isinstance(c, dict) and c.get("serial")][:8]
        if ch:
            offers.append({"missing": str(o["missing"])[:64], "name": str(o.get("name") or o["missing"])[:64],
                           "jobs": [str(j)[:40] for j in rows(o.get("jobs"))][:4], "group": str(o.get("group") or "")[:40],
                           "pick": str(o.get("pick") or "")[:64], "only": bool(o.get("only")),
                           "critical": bool(o.get("critical")), "choices": ch,
                           "absent_s": o.get("absent_s") if isinstance(o.get("absent_s"), (int, float))
                           and not isinstance(o.get("absent_s"), bool) else None})
    hints = []
    for x in rows(sdr.get("missing")):
        at = x.get("last_seen") if isinstance(x, dict) else None
        if not isinstance(at, (int, float)) or isinstance(at, bool) or not x.get("group"):
            continue
        at += skew                                  # (the station's clock -> the hub's)
        if now - at < LONG_GONE_S:
            continue
        days = int((now - at) // 86400)
        serial = str(x.get("serial") or "")[:64]
        hints.append({"channel": f"Antenna group {str(x['group'])[:40]}", "level": "warn",
                      "text": f"{serial} missing {days} d: remove from group?",
                      "title": f"Last seen {_hhmm(at)}" + (f"; its job {', '.join(str(j) for j in rows(x.get('jobs')))} goes with it"
                                                          if rows(x.get("jobs")) else ""),
                      "action": {"label": "Remove", "missing": serial, "do": "drop"}})
    return offers[:8], hints[:8]


# -- the station's side --------------------------------------------------------------------------------------

def _read(path: str) -> str:
    try:
        return Path(path).read_text()
    except OSError:
        return ""


def _hold_until(upd: dict) -> dict:
    """A deferred switch's deadline (autoupdate.py "hold".until, the station's clock): {"hold_until": t} or {}."""
    h = upd.get("hold") if isinstance(upd.get("hold"), dict) else {}
    t = h.get("until")
    return {"hold_until": float(t)} if isinstance(t, (int, float)) and not isinstance(t, bool) else {}


def station_adapter(a) -> dict | None:
    """The station's incident-source adapter as it reported it (#301): state, short repo name, commit, text, and each
    source's health. Only these keys pass (the station sends no URL or credential; nothing else is shown either)."""
    if not isinstance(a, dict) or a.get("state") in (None, "", "off"):
        return None
    health = [{**{k: str(h.get(k) or "")[:120] for k in ("source", "label", "state", "reason")}, "until": _time(h.get("until"))}
              for h in (a.get("health") if isinstance(a.get("health"), list) else []) if isinstance(h, dict)][:10]
    out = {"state": str(a.get("state"))[:20], "repo": str(a.get("repo") or "")[:40],
           "commit": str(a.get("commit") or "")[:12], "text": str(a.get("text") or "")[:400], "health": health}
    # (#1112) a start held after restarts (when it goes ahead), and the log-ons a restart would spend
    if _time(a.get("start_hold")) is not None:
        out["start_hold"] = _time(a.get("start_hold"))
    lo = a.get("logons")
    if isinstance(lo, dict) and all(_int_ok(lo.get(k)) for k in ("left", "of")):
        out["logons"] = {"left": lo["left"], "of": lo["of"], "window_s": _time(lo.get("window_s")),
                         "low": lo.get("low") is True}
    return out


def _time(v) -> float | None:
    """A positive finite number (epoch seconds, or seconds), else None."""
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0 else None


def _int_ok(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 1000


class Metrics:
    """This machine, cheaply, for the state post every 5 s: stdlib only; Linux reads /proc and /sys, macOS
    (and anything else) gives what it can (load, disk) and None for the rest."""

    def __init__(self, disk_path: str = ".", proc: str = "/proc", sys_dir: str = "/sys"):
        self.disk_path, self.proc, self.sys = disk_path or ".", proc, sys_dir
        self._cpu: tuple[int, int] | None = None
        self._boot: float | None = None
        self._booted = False
        self.started = self._process_start() or time.time()

    def _btime(self) -> float | None:
        m = re.search(r"^btime (\d+)", _read(f"{self.proc}/stat"), re.M)
        return float(m.group(1)) if m else None

    def _process_start(self) -> float | None:
        """When this process started: /proc/self/stat's starttime (ticks after boot)."""
        raw, boot = _read(f"{self.proc}/self/stat"), self._btime()
        try:
            ticks = int(raw.rsplit(")", 1)[1].split()[19])
            return boot + ticks / os.sysconf("SC_CLK_TCK") if boot else None
        except (IndexError, ValueError, OSError, AttributeError):
            return None

    def boot(self) -> float | None:
        if not self._booted:
            self._booted = True
            self._boot = self._btime()
            if self._boot is None and sys.platform == "darwin":
                try:
                    out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=2).stdout
                    m = re.search(r"sec = (\d+)", out)
                    self._boot = float(m.group(1)) if m else None
                except (OSError, subprocess.SubprocessError):
                    self._boot = None
        return self._boot

    def cpu_pct(self) -> float | None:
        """Busy share of all CPUs since the last call (Linux /proc/stat); None the first time or elsewhere."""
        line = _read(f"{self.proc}/stat").split("\n", 1)[0].split()
        if not line or line[0] != "cpu":
            return None
        try:
            v = [int(x) for x in line[1:]]
        except ValueError:
            return None
        idle, total = v[3] + (v[4] if len(v) > 4 else 0), sum(v[:8])
        prev, self._cpu = self._cpu, (idle, total)
        if prev is None or total <= prev[1]:
            return None
        return round(100.0 * (1 - (idle - prev[0]) / (total - prev[1])), 1)

    def mem(self) -> tuple[float | None, int | None]:
        info = dict(re.findall(r"^(\w+):\s+(\d+) kB", _read(f"{self.proc}/meminfo"), re.M))
        try:
            total, avail = int(info["MemTotal"]), int(info["MemAvailable"])
        except (KeyError, ValueError):
            return None, None
        return (round(100.0 * (1 - avail / total), 1) if total else None), total * 1024

    def temp_c(self) -> float | None:
        """The hottest thermal zone (a Pi, a NUC); None without any (a VM, WSL, macOS)."""
        temps = []
        for p in Path(self.sys, "class", "thermal").glob("thermal_zone*/temp"):
            try:
                t = int(p.read_text().strip())
            except (OSError, ValueError):
                continue
            if 0 < t < 150000:
                temps.append(t / 1000.0)
        return round(max(temps), 1) if temps else None

    def sample(self) -> dict:
        try:
            du = shutil.disk_usage(self.disk_path)
            disk = {"disk_pct": round(100.0 * du.used / du.total, 1) if du.total else None,
                    "disk_free": du.free, "disk_total": du.total}
        except OSError:
            disk = {"disk_pct": None, "disk_free": None, "disk_total": None}
        try:
            load1 = round(os.getloadavg()[0], 2)
        except (OSError, AttributeError):
            load1 = None
        mem_pct, mem_total = self.mem()
        return {"started": self.started, "boot": self.boot(), "host": socket.gethostname()[:64],
                "cpu_pct": self.cpu_pct(), "load1": load1, "cpus": os.cpu_count(), "mem_pct": mem_pct,
                "mem_total": mem_total, "temp_c": self.temp_c(), "disk_path": str(self.disk_path)[:200], **disk}


# A recorder's detail for the health report: trunk-recorder's lines can name a radio (its ID); one copy (#547)
from sizeup.radio.trunkrecd import LONG_NUMBER, NOT_AN_ID, no_ids  # noqa: E402,F401


def station_metrics(app, metrics: Metrics) -> dict:
    """status["health"] in the station's state post: the machine, and each radio program as it really runs
    (the rows say "off" for a job no dongle has; here every job with whether it is expected to run)."""
    out = metrics.sample()
    shared = bool(getattr(app, "shared", False))
    assigned = set((getattr(app, "assign", None) or {}).values())
    jobs = {}
    for r in getattr(app, "receivers", []) or []:
        try:
            st = r.status()
        except Exception:  # a receiver mid-restart: next time
            continue
        jobs[st.get("label", "?")] = {"state": st.get("state"), "restarts": st.get("restarts", 0),
                                      "detail": str(st.get("detail") or "")[:200],
                                      "expected": (not shared) or st.get("label") in assigned}
    for rt in (getattr(app, "systems", None) or {}).values():      # (#409) each other P25 system's dongle jobs
        try:
            rs = rt.recorder.status()
        except Exception:  # noqa: BLE001
            continue
        for job in rt.system.jobs:
            # context: a context system's job is never an alert (the hub shows it in the panel only)
            jobs[job] = {"state": rs.get("state") if job in assigned else "off", "restarts": rs.get("restarts", 0),
                         "detail": no_ids(rs.get("detail")), "expected": (not shared) or job in assigned,
                         "context": True}
            if job in assigned and isinstance(rs.get("hold_until"), (int, float)):
                jobs[job]["hold_until"] = rs["hold_until"]   # (#637) held back after dropouts: no fault
    rec = getattr(app, "recorder", None)
    if rec is not None and getattr(app, "p25", None) is not None:
        rs = rec.status()
        out["recorder"] = {"state": rs.get("state"), "restarts": rs.get("restarts", 0),
                           "detail": no_ids(rs.get("detail")),
                           "expected": (not shared) or P25_JOB in assigned}
        cc = getattr(rec, "cc", None)
        if cc is not None:
            try:
                out["recorder"]["cc"] = cc.status()  # the control channel's decode rate from its log (#258)
            except Exception:  # noqa: BLE001 - a report, never in the way
                pass
    w = getattr(app, "whisper", None)
    if w is not None:
        out["whisper"] = {"state": getattr(w, "state", None), "detail": str(getattr(w, "detail", "") or "")[:200]}
    stt = getattr(app, "stt", None)
    if stt is not None and hasattr(stt, "stats"):
        try:
            out["stt_queue"] = stt.stats()          # depth, the oldest live clip's wait, what was dropped (#195)
        except Exception:
            pass
    out["jobs"] = jobs
    rx = getattr(app, "reception", None)
    if rx is not None:
        try:
            out["reception"] = rx.health()          # (#410) a job a reception test paused and didn't give back
        except Exception:  # noqa: BLE001 - a report, never in the way
            pass
    usb = getattr(app, "usb", None)
    if callable(usb):
        try:
            out["usb"] = usb()                      # the dongles on USB, and serials two of them share (#242)
        except Exception:  # noqa: BLE001 - a report, never in the way
            pass
    tg = getattr(app, "tg", None)
    if tg is not None and hasattr(tg, "heard"):
        try:
            out["heard"] = tg.heard(getattr(getattr(app, "cfg", None), "p25_incident_talkgroups", ()))
        except Exception:  # noqa: BLE001
            pass
    adsb = adsb_health(app)
    if adsb is not None:
        out["adsb"] = adsb
    return out


def adsb_health(app) -> dict | None:
    """Our ADS-B receiver (#235): the dongle named for it, its decoder (sizeup-adsb.service: running, messages / s,
    aircraft, the last message) and the forwarding to the hub. None while no dongle is named."""
    fn = getattr(app, "adsb_row", None)
    if fn is None or not getattr(app, "adsb_sdr", ""):
        return None
    try:
        row = fn()
    except Exception as e:  # noqa: BLE001 - a report, never in the way
        return {"state": "unknown", "detail": f"{type(e).__name__}: {e}"[:200]}
    dec = row.get("decoder") or {}
    fwd = row.get("forward") or {}
    return {"sdr": row.get("serial"), "name": row.get("name"), "present": row.get("present"), "held_by": row.get("held_by"),
            "installed": row.get("installed"), "state": dec.get("state") or ("down" if row.get("installed") else "missing"),
            "detail": str(dec.get("detail") or ("the decoder hasn't reported (systemctl status sizeup-adsb)"
                                                if row.get("installed") else "the decoder isn't installed here"))[:200],
            "messages_per_s": dec.get("messages_per_s"), "aircraft": dec.get("aircraft"),
            "with_pos": dec.get("with_pos"), "last_message_at": dec.get("last_message_at"), "restarts": dec.get("restarts"),
            "since": dec.get("since"), "gain": row.get("gain"), "bias_tee": row.get("bias_tee"),
            # why it failed (#262), when the decoder says: a cause word, who holds the dongle, readsb's last lines
            "cause": dec.get("cause") or "", "holder": str(dec.get("holder") or "")[:200],
            "tail": [str(x)[:160] for x in (dec.get("tail") or [])][-3:] if isinstance(dec.get("tail"), list) else [],
            "recovery": str(dec.get("recovery") or "")[:200],
            # the kernel's usbfs limit, MB (0: none; None: not reported) and readsb's USB transfer size when cut (#269)
            "usbfs_mb": dec.get("usbfs_mb") if isinstance(dec.get("usbfs_mb"), int) else None,
            "buffer_kib": dec.get("buffer_kib") if isinstance(dec.get("buffer_kib"), int) else None,
            "forward": {k: fwd.get(k) for k in ("ok", "every_s", "posts", "bytes", "dropped_posts", "aircraft", "error",
                                                 "last_ok")} if fwd else None}


# -- the hub's side ----------------------------------------------------------------------------------------------

P25_STATES = ("ok", "down", "hung")


CC_FALLBACK_HUNG_S = 60.0   # (a station before the signal) its control channel under 2/s this long: hung (trunkrecd's)


def _p25_model(st: dict, skew: float = 0.0, snow: float | None = None) -> dict[str, dict]:
    """Each P25 system the station runs: {name: {label, state: ok | down | hung, since (the hub's clock; None: not said),
    reason, signal}}. From status["p25"] (the station's own judgement, trunkrecd.py: its process, a crash loop, its
    control channel's decode rate; never traffic); for a system it doesn't name (a station before it), from its
    row in status["p25_systems"] (its state, its control channel) when a dongle runs one of its jobs, ONLY when the
    status has no "p25" at all: a station that sends it leaves out on purpose a system that is off, held by another app
    (a handover) or under a reception test. snow: the station's now (the fallback's grace). The county's
    ("westchester") is under its own name: its job is P25_JOB."""
    from sizeup import sourcekeys
    rows = {str(r.get("name")): r for r in st.get("p25_systems") or [] if isinstance(r, dict) and r.get("name")}
    sig = st.get("p25") if isinstance(st.get("p25"), dict) else {}
    out: dict[str, dict] = {}
    num = (lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v))

    def _jobs(r: dict) -> list[str]:
        return [str(j["job"])[:40] for j in r.get("jobs") or [] if isinstance(j, dict) and j.get("job")][:8]
    for name, v in sig.items():
        if not isinstance(v, dict) or v.get("state") not in P25_STATES:
            continue
        r = rows.get(str(name)) or {}
        label = P25_JOB if name == sourcekeys.COUNTY else str(r.get("label") or name)
        out[str(name)[:40]] = {"label": label[:40], "state": v["state"], "reason": str(v.get("reason") or "")[:160],
                               "since": float(v["since"]) + skew if num(v.get("since")) else None, "signal": True,
                               "jobs": _jobs(r)}
    for name, r in rows.items():
        if "p25" in st or not any(isinstance(j, dict) and j.get("sdr") for j in r.get("jobs") or []):
            continue                                     # (the station's own signal, or none of its jobs has a dongle)
        cc = r.get("cc") if isinstance(r.get("cc"), dict) else {}
        state = str(r.get("state") or "")
        if state in ("ok", "", "off", "held") or num(r.get("hold_until")):
            low = num(cc.get("low_since")) and snow is not None and snow - cc["low_since"] >= CC_FALLBACK_HUNG_S
            v = ("hung", "control channel not decoding") if state == "ok" and (low or num(cc.get("silent_since"))) \
                else ("ok", "")
        else:
            v = ("down", f"trunk-recorder {state}" + (f": {r['detail']}" if r.get("detail") else ""))
        out[name[:40]] = {"label": str(r.get("label") or name)[:40], "state": v[0], "reason": v[1][:160],
                          "since": None, "signal": False, "jobs": _jobs(r)}
    return out


def _p25_cause(s: dict) -> str:
    """A P25 system's down alert's cause, short (the push's title): "crash-looping", "control channel 0/s"."""
    reason = s.get("reason") or ""
    if s["state"] == "hung":
        return reason if 0 < len(reason) <= 32 else "not decoding"
    return "crash-looping" if reason.startswith("crash-looping") else "trunk-recorder down"


def _radio_model(st: dict, skew: float = 0.0) -> dict:
    """What a station's status says of its dongles, each with its job and whether that runs, its antenna groups and the
    serials two dongles share: the part of the model the coverage decision (job_lost) reads, for any station."""
    hl = st.get("health") if isinstance(st.get("health"), dict) else {}
    rows = [r for r in st.get("radios") or [] if isinstance(r, dict)]
    jobs = hl.get("jobs") if isinstance(hl.get("jobs"), dict) else {}
    sdr = st.get("sdr") if isinstance(st.get("sdr"), dict) else None
    dongles = []
    for d in (sdr or {}).get("sdrs") or []:
        if not isinstance(d, dict):
            continue
        job = str(d.get("mode") or "Off")
        js = jobs.get(job) or (hl.get("recorder") if job == P25_JOB else None) or \
            next((r for r in rows if r.get("label") == job), None) or {}
        dongles.append({"serial": str(d.get("serial") or ""), "name": str(d.get("name") or d.get("serial") or ""),
                        "present": bool(d.get("present")), "job": job, "set_by": d.get("set_by"),
                        "held_by": d.get("held_by"), "ambiguous": str(d.get("ambiguous") or "")[:300],
                        "context": bool(js.get("context")),      # another P25 system's job (#409): never an alert
                        # its antenna group; a stand-in's own job; the stand-in its own job runs on
                        "group": str(d.get("group") or "")[:40], "own": str(d.get("own") or "")[:40],
                        "on": str(d.get("on") or "")[:64],
                        "running": bool(d.get("present")) and job != "Off" and js.get("state") == "ok",
                        "state": js.get("state") if job != "Off" else "off", "restarts": js.get("restarts", 0),
                        "detail": str(js.get("detail") or "")[:200],
                        # (#637) a P25 system held back after dropouts: until when (the hub's clock)
                        "hold_until": js["hold_until"] + skew
                        if job != "Off" and isinstance(js.get("hold_until"), (int, float))
                        and not isinstance(js.get("hold_until"), bool) else None,
                        # (#703) out: it opens but streams no audio ({since: the hub's clock, job})
                        "noaudio": {"since": na["since"] + skew, "job": str(na.get("job") or "")[:40]}
                        if isinstance(na := d.get("noaudio"), dict) and isinstance(na.get("since"), (int, float))
                        else None})
    names = {d["serial"]: d["name"] for d in dongles}
    groups = [{"name": str(g.get("name") or "")[:40],
               "sdrs": [names.get(str(s), str(s))[:64] for s in g.get("sdrs") or []][:16],
               "usable": len(g.get("usable") or []), "jobs": [str(j)[:40] for j in g.get("jobs") or []][:24],
               "short": [str(j)[:40] for j in g.get("short") or []][:24],
               "unowned": [str(j)[:40] for j in g.get("unowned") or [] if j not in (g.get("parked") or [])][:24],
               "parked": [str(j)[:40] for j in g.get("parked") or []][:24],     # (#637) off on purpose
               "conflicts": {names.get(str(s), str(s))[:64]: str(j)[:40]
                             for s, j in list((g.get("conflicts") or {}).items())[:16]}
               if isinstance(g.get("conflicts"), dict) else {}}
              for g in (sdr or {}).get("groups") or [] if isinstance(g, dict)][:8]
    usb = hl.get("usb") if isinstance(hl.get("usb"), dict) else {}
    dups = usb.get("duplicates") if isinstance(usb.get("duplicates"), list) else (sdr or {}).get("duplicates") or []
    duplicates = [{"serial": str(x.get("serial") or ""),
                   "indexes": [i for i in x.get("indexes") or [] if isinstance(i, int)][:16],
                   "products": [str(p)[:64] for p in x.get("products") or []][:16],
                   "name": str(x.get("name") or x.get("serial") or "")[:64], "job": str(x.get("job") or "Off"),
                   "text": str(x.get("text") or "")[:400]}
                  for x in dups if isinstance(x, dict)][:8]
    return {"dongles": dongles, "groups": groups, "shared": bool(sdr and sdr.get("shared")), "duplicates": duplicates}


def coverage_model(st: dict, skew: float = 0.0, snow: float | None = None) -> dict:
    """What job_lost() reads, from any station's status alone (StationHealth._model has the same and much more)."""
    hl = st.get("health") if isinstance(st.get("health"), dict) else {}
    rows = [r for r in st.get("radios") or [] if isinstance(r, dict)]
    return dict(_radio_model(st, skew),
                channels=[{"label": str(r.get("label") or ""), "mhz": r.get("mhz"), "state": r.get("state"),
                           "kind": str(r.get("channel_kind") or "")[:20]} for r in rows
                          if str(r.get("label") or "") not in NOT_CHANNELS],
                processes={"recorder": hl.get("recorder") if isinstance(hl.get("recorder"), dict) else None},
                p25=_p25_model(st, skew, snow))


def station_jobs(m: dict) -> set[str]:
    """The jobs this station has: a dongle's job or its own job, a job of an antenna group (not parked), or (one dongle
    per channel) each channel."""
    jobs = {d["job"] for d in m["dongles"]} | {d["own"] for d in m["dongles"] if d.get("own") and d["job"] != "Off"}
    jobs |= {j for g in m.get("groups") or [] for j in g["jobs"] if j not in g["parked"]}
    if not m["shared"]:
        jobs |= {c["label"] for c in m["channels"] if c["mhz"]}
    return jobs


def job_lost(m: dict, job: str, rec: dict | None, trunk: dict | None = None,
             hl_jobs: dict | None = None) -> tuple[str, list[str], float | None] | None:
    """None: the job runs; else (the cause, as short as a push title wants it; the keys of the alerts that are its
    causes; since when, if the cause says). The one decision behind cover:<job> and a station's turn
    (sizeup/cloud/stationstate.py): a job runs when a dongle that is there runs it with audio (a stand-in counts; the
    P25 job only while trunk-recorder is ok and "P25 trunk silent" isn't on: no call, or the control channel lost), or,
    one dongle per channel, when its channel is ok. Never traffic: a quiet channel runs."""
    hl_jobs = hl_jobs or {}
    rec_bad = bool(rec and rec.get("expected") and rec.get("state") != "ok")
    mine = [d for d in m["dongles"] if job in (d["job"], d.get("own"))
            or (d.get("noaudio") or {}).get("job") == job]
    if m["shared"] or m["dongles"]:
        ok = any(d["job"] == job and d["present"] and d["running"] and not d.get("noaudio") for d in m["dongles"])
    else:                                        # one dongle per channel: its channel's state
        c = next((c for c in m["channels"] if c["label"] == job), None)
        j = hl_jobs.get(job) if isinstance(hl_jobs.get(job), dict) else {}
        ok = (j.get("state", c["state"]) == "ok" if c is not None
              else job == P25_JOB and bool(rec) and rec.get("state") == "ok")
    if job == P25_JOB and (rec_bad or trunk):
        ok = False
    if ok:
        return None
    short = [g for g in m.get("groups") or [] if job in g["short"]]
    gone = next((d for d in mine if not d["present"]), None)
    deaf = next((d for d in mine if d.get("noaudio") and d["present"]), None)
    held = next((_app(d["held_by"]) for d in mine if d.get("held_by") and d["job"] == job), "") or (
        _app(rec.get("held_by")) if job == P25_JOB and rec_bad and rec.get("held_by") else "")
    down = next((d for d in mine if d["job"] == job and d["present"]), None)
    on_trunk = job == P25_JOB and not rec_bad and trunk     # (trunk-recorder runs, nothing heard)
    # "SDR held by shortfinal": the admin switches it Off there to hand it back
    cause = (f"SDR {gone['name']} gone" if gone else f"SDR {deaf['name']} no audio" if deaf
             else f"SDR held by {held}" if held
             else f"trunk-recorder {rec.get('state') or 'down'}" if job == P25_JOB and rec_bad
             else trunk.get("short") or "P25 trunk silent" if on_trunk
             else f"antenna group {short[0]['name']} short" if short
             else f"SDR {down['name']}: {down['state'] or 'not running'}" if down else "not running")
    causes = [f"job:{job}"] + [f"{k}:{d['serial']}" for d in mine for k in ("sdr", "noaudio")]
    causes += [f"dup:{x['serial']}" for x in m.get("duplicates") or [] if x["job"] == job]
    causes += ["recorder", "trunk"] if job == P25_JOB else []
    return (cause, causes, float(trunk["since"]) if on_trunk and not (gone or deaf or held) else None)


def system_lost(s: dict) -> tuple[str, float | None] | None:
    """Another P25 system's decision (p25down:<label>), and the county's own signal: (its cause, since) when down or
    hung, None when it runs."""
    return (_p25_cause(s), s["since"]) if s["state"] in ("down", "hung") else None


def _cc_model(rec: dict, skew: float, snow: float) -> dict | None:
    """The control channel as trunk-recorder's log says it (rec: status.health.recorder), on the hub's clock."""
    cc = rec.get("cc") if isinstance(rec.get("cc"), dict) else None
    if cc is None:
        return None
    low = cc.get("low_since") if isinstance(cc.get("low_since"), (int, float)) else None
    mute = cc.get("silent_since") if isinstance(cc.get("silent_since"), (int, float)) else None
    rate = cc.get("rate")
    # (#547: every rate is logged now; the panel's "Low" is one under trunk-recorder's default warn rate)
    rate = rate if isinstance(rate, (int, float)) and rate < CC_WARN else None
    return {"rate": rate, "low_since": low + skew if low else None,
            "low_s": round(snow - low, 1) if low else None,
            "silent_since": mute + skew if mute else None,
            "silent_s": round(snow - mute, 1) if mute else None,
            "retunes": cc.get("retunes"),
            "last_retune": cc["last_retune"] + skew
            if isinstance(cc.get("last_retune"), (int, float)) else None}


TRUNK_TAIL = "(trunk-recorder running) · check P25 dongle, antenna, control channel"


def cc_lost(cc: dict | None) -> dict | None:
    """"P25 trunk silent" for a control channel lost for CC_LOST_S (cc: _cc_model), or None."""
    cc = cc or {}
    if cc.get("low_since") and (cc.get("low_s") or 0) >= CC_LOST_S:
        rate = cc.get("rate")
        return {"severity": "critical", "title": "P25 trunk silent",
                "text": "control channel lost: trunk-recorder decodes "
                        + (f"{rate:g} msg/s" if isinstance(rate, (int, float)) else "almost nothing")
                        + f" from it since {_hhmm(cc['low_since'])}"
                        + (f", {cc['retunes']} retunes" if cc.get("retunes") else "") + f" {TRUNK_TAIL}",
                "since": float(cc["low_since"]), "short": "P25 control channel lost"}
    if cc.get("silent_since") and (cc.get("silent_s") or 0) >= CC_LOST_S:
        # (#547) trunk-recorder logs its decode rate every 3 s; none since: it runs, but decodes nothing
        return {"severity": "critical", "title": "P25 trunk silent",
                "text": f"control channel: no decode rate from trunk-recorder since {_hhmm(cc['silent_since'])} "
                        f"{TRUNK_TAIL}",
                "since": float(cc["silent_since"]), "notify_after": CC_SILENT_NOTIFY_S,
                "short": "P25 control channel not decoded"}
    return None


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def switching(u: dict) -> bool:
    """The updater's switch is under way (its state's "since" is when it began)."""
    return u.get("state") == "updating" and u.get("phase") == "switch" and _is_num(u.get("since"))


def switch_began(u: dict, last) -> float | None:
    """When the station's last update switch began (station time): the one under way, else the last attempt's switch_at
    (an older station: its start + staged_s + waited_s); None when that attempt never switched, or doesn't say."""
    if switching(u):
        return float(u["since"])
    if not isinstance(last, dict) or not _is_num(last.get("at")):
        return None
    if _is_num(last.get("switch_at")):
        return float(last["switch_at"])
    if _is_num(last.get("staged_s")) and _is_num(last.get("waited_s")):
        return float(last["at"]) + float(last["staged_s"]) + float(last["waited_s"])
    return None


def switch_ended(last) -> float | None:
    """When the last attempt ended (station time)."""
    ok = isinstance(last, dict) and _is_num(last.get("at")) and _is_num(last.get("seconds"))
    return float(last["at"]) + float(last["seconds"]) if ok else None


def _part(t: float) -> int:
    """The 6-hour part of the day (station time zone) epoch t is in: 0 (00-06) .. 3 (18-24)."""
    from datetime import datetime
    return datetime.fromtimestamp(t, tz.TZ).hour * TOD_PARTS // 24


def _parts(t0: float, t1: float) -> list[int]:
    """The parts of the day a silence from t0 to t1 spans."""
    if t1 - t0 >= 24 * 3600:
        return list(range(TOD_PARTS))
    out, t = [], t0
    while True:
        p = _part(t)
        if p not in out:
            out.append(p)
        if t >= t1:
            return out
        t = min(t1, t + 3600.0)


def _p90(xs: list[float]) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, int(round(0.9 * (len(s) - 1))))] if s else 0.0


class StationHealth:
    """On the hub: the model, the alerts, their history and pushes. hub: sizeup/cloud/hub.py Hub; db: its
    MonitorDb (meta "health", "health_gaps"); notifier: sizeup/notify.py Notifier (or None: no push)."""

    def __init__(self, hub, cfg, db=None, notifier=None, log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.time):
        self.hub, self.db, self.notifier, self.log, self.clock = hub, db, notifier, log, clock
        self.silent_s = cfg.alerts_silent_min * 60
        self.behind_s = cfg.alerts_behind_min * 60
        self.down_s = cfg.alerts_down_min * 60
        self.outbox_s = cfg.alerts_outbox_min * 60
        self.disk_pct = cfg.alerts_disk_pct
        self.repeat_s = cfg.alerts_repeat_min * 60
        self.remind_s = float(getattr(cfg, "alerts_remind_min", REMIND_S / 60)) * 60   # 0: no reminders
        # the paging channels by the config's kind (the hub lists the station's channels for their kinds): with P25_JOB,
        # our dispatch coverage (cover:<job>); the station's rows say a channel's kind too
        self.paging = tuple(str(c.label) for c in getattr(cfg, "channels", None) or ()
                            if getattr(c, "kind", "") == "paging")
        self.public_url = (cfg.cloud_public_url or "").rstrip("/")
        self.mobile_note = str(getattr(cfg, "mobile_note", "") or "")     # what of the app's settings is not in effect
        self.errors = None          # the hub's own error lines (sizeup/errwatch.py ErrorWatch, #285): HubApp sets it
        self._lock = threading.RLock()
        self.active: dict[str, dict] = {}
        self.history: list[dict] = []
        self.last_push: dict[str, float] = {}
        self._first: dict[str, float] = {}           # when each held-off condition was first seen
        self._heard: dict[str, float] = {}           # each channel's last_heard as last seen
        self.gaps: dict[str, list[float]] = {}
        self.tod: dict[str, dict[str, list[float]]] = {}   # label -> part of the day -> gaps that started in it
        self.trunk_day_s = float(getattr(cfg, "alerts_p25_silent_min", TRUNK_DAY_S / 60)) * 60
        self.trunk_night_s = float(getattr(cfg, "alerts_p25_silent_night_min", TRUNK_NIGHT_S / 60)) * 60
        self._trunk_up: float | None = None         # when the hub first saw trunk-recorder running (this run of it)
        self._gaps_saved = 0.0
        self._adsb_said: tuple | None = None         # (cause, holder) of the station's ADS-B decoder as last logged (#262)
        self.sources: Callable[[], dict] | None = None   # the incident sources' panel (#297, sizeup/cad/sources.py)
        self.tapout: Callable[[], dict | None] | None = None     # the ring detector posting to the hub: HubApp sets it
        self.feeds: Callable[[], list] | None = None     # map feeds with a fallback (#362: MTA TrainTime -> GTFS-realtime)
        self.intel: Callable[[], list] | None = None     # the intel engine's line per pack (sizeup/intel/counters.py row())
        self._stt_oldest = 0.0                       # the whisper backlog's oldest clip's wait, as last reported
        self._stt_ok_since: float | None = None      # the whisper backlog under STT_CLEAR_S since (its hysteresis, #300)
        self._clear_at: dict[str, float] = {}        # an alert's real clear time when it clears later than that
        self.settling: dict[str, dict] = {}          # cleared, not yet settled (#340): back before SETTLE_S, one episode
        # dispatch coverage (cover:<job>, STATION_COVER): {key: {iv: [[down from, to | None]], fired: since | None,
        # ok: running again since | None, cause, label}}; kept in hub.sqlite (a restart 4 min in still pushes at 5)
        self._cover: dict[str, dict] = {}
        self._cover_saved = ""
        self._judged_prev: bool | None = None      # the last tick judged the station's data (False: it was silent)
        self._back_at: float | None = None          # when the station's data could be judged again (back, hub start)
        self._resend: list[dict] = []               # recoveries ntfy didn't take: tried again (PUSH_RETRY_S)
        self.mutes: Callable[[], dict] | None = None   # the mutes' settings section (#340): HubApp sets it
        self.replicas: Callable[[], dict | None] | None = None   # the supervisor's replica checks (sizeup/replicawatch.py)
        self.dvr: Callable[[], dict | None] | None = None        # the camera DVR's recording and parked cameras (#550)
        self.metrics: Callable[[], dict | None] | None = None    # the station metrics' copies (sizeup/cloud/metricstore.py)
        self.shifts: Callable[[], list] | None = None    # the signal shifts after an event (sizeup/cloud/metricsinsight.py)
        # each STT input's arrival after its event, p50 / p95 (#677, sizeup/cloud/sttarrival.py stats; HubApp sets it)
        self.stt_arrival: Callable[[float], dict | None] | None = None
        self.mono: Callable[[], float] = time.monotonic   # the watchdog's clock (tests set it)
        self._ran: float | None = None              # (mono) when the last tick completed
        self._born = self.mono()
        self._runs = 0                              # ticks completed since the last heartbeat
        self._beat = self._born
        self._stalled: float | None = None          # (mono) the watchdog said "stalled" at
        self._stall_pushed: float | None = None     # (mono) its last "stalled" push
        self._said_pushed = False                   # this stall was pushed: its "Recovered" is too
        self._stop: threading.Event | None = None   # run()'s stop: the hub stopping is no stall
        self._load()
        self._first_saved = {k: v for k, v in self._first.items() if k in self.settling}

    # -- persistence ---------------------------------------------------------------------------------------

    def _load(self) -> None:
        if self.db is None:
            return
        try:
            d = json.loads(self.db.get("health", "") or "{}")
            g = json.loads(self.db.get("health_gaps", "") or "{}")
        except ValueError:
            d, g = {}, {}
        if isinstance(d, dict):
            self.active = {k: v for k, v in (d.get("active") or {}).items() if isinstance(v, dict)}
            self.history = [h for h in d.get("history") or [] if isinstance(h, dict)]
            self.last_push = {k: float(v) for k, v in (d.get("last_push") or {}).items() if isinstance(v, (int, float))}
            self.settling = {k: v for k, v in (d.get("settling") or {}).items() if isinstance(v, dict) and v.get("cleared")}
            # held() counting a settling alert again: kept, so a takeover doesn't measure from itself (#340)
            self._first.update({k: float(v) for k, v in (d.get("first") or {}).items()
                                if k in self.settling and isinstance(v, (int, float))})
            self._cover = {k: v for k, v in (d.get("cover") or {}).items()
                           if isinstance(v, dict) and isinstance(v.get("iv"), list)}
        if isinstance(g, dict):
            self.gaps = {str(k): [float(x) for x in v if isinstance(x, (int, float))][-GAPS_MAX:]
                         for k, v in g.items() if isinstance(v, list)}
            self._heard = {str(k): float(v) for k, v in (g.get("_heard") or {}).items()} if isinstance(g.get("_heard"), dict) else {}
            self.gaps.pop("_heard", None)
            tod = g.get("_tod") if isinstance(g.get("_tod"), dict) else {}
            self.tod = {str(k): {str(b): [float(x) for x in xs if isinstance(x, (int, float))][-GAPS_MAX:]
                                 for b, xs in v.items() if isinstance(xs, list)}
                        for k, v in tod.items() if isinstance(v, dict)}

    def _save(self) -> None:
        if self.db is None:
            return
        try:
            self.db.put("health", json.dumps({"active": self.active, "history": self.history[-HISTORY_MAX:],
                                              "last_push": self.last_push, "settling": self.settling,
                                              "first": {k: v for k, v in self._first.items() if k in self.settling},
                                              "cover": self._cover},
                                             separators=(",", ":")))
            self._cover_saved = json.dumps(self._cover, sort_keys=True)
        except Exception as e:  # never in the way of the alerts themselves
            self.log(f"health: can't save the alerts: {type(e).__name__}: {e}")

    def _save_gaps(self, now: float) -> None:
        if self.db is None or now - self._gaps_saved < SAVE_GAPS_S:
            return
        self._gaps_saved = now
        try:
            self.db.put("health_gaps", json.dumps(dict(self.gaps, _heard=self._heard, _tod=self.tod), separators=(",", ":")))
        except Exception:
            pass

    # -- what the station sent -------------------------------------------------------------------------------

    def observe(self, status: dict | None) -> None:
        """A state post with a status: each channel's gap since it was last heard, for the silence hints."""
        if not isinstance(status, dict):
            return
        hl = status.get("health") if isinstance(status.get("health"), dict) else {}
        heard_tg = hl.get("heard") if isinstance(hl.get("heard"), dict) else {}
        radios = status.get("radios") if isinstance(status.get("radios"), list) else []
        seen = [(str(r.get("label") or ""), r.get("last_heard")) for r in radios
                if isinstance(r, dict) and str(r.get("label") or "") not in NOT_CHANNELS]
        seen += [(str(k), v.get("at") if isinstance(v, dict) else None) for k, v in heard_tg.items()]
        with self._lock:
            for label, heard in seen:
                if not label or not isinstance(heard, (int, float)) or heard <= 0:
                    continue
                prev = self._heard.get(label)
                if prev is not None and heard > prev + 1:
                    gap = round(heard - prev, 1)
                    self.gaps.setdefault(label, []).append(gap)
                    del self.gaps[label][:-GAPS_MAX]
                    part = self.tod.setdefault(label, {}).setdefault(str(_part(prev)), [])
                    part.append(gap)
                    del part[:-GAPS_MAX]
                if prev is None or heard > prev:
                    self._heard[label] = float(heard)

    def _station_now(self, now: float) -> float:
        return now - (self.hub.skew or 0.0)

    def model(self, now: float | None = None) -> dict:
        """station_health: everything the panel shows, from the station's last report. A report it can't read (a value
        of a type nothing expects: the hub checks each status as it comes, sizeup/cloud/statusshape.py, so a bug here)
        never takes Health, the deploy check or the watcher down: the model of no report, marked unreadable and said in
        the log once per error type."""
        now = self.clock() if now is None else now
        st = self.hub.status if isinstance(self.hub.status, dict) else {}
        try:
            out = self._model(now, st)
            self._model_said = None                     # (a later episode is said again)
            return out
        except Exception as e:  # noqa: BLE001 - a report: never in the way of the panel or the watcher
            why = f"{type(e).__name__}"
            if self.__dict__.get("_model_said") != why:
                self._model_said = why
                self.log(f"health: the station's report not read: {why}: {str(e)[:160]}")
            out = self._model(now, {})
            out["reported"], out["unreadable"] = False, why
            out["hints"].append({"channel": "Station", "level": "warn", "text": f"its last report unreadable ({why})"})
            return out

    def _model(self, now: float, st: dict) -> dict:
        hub = self.hub
        hl = st.get("health") if isinstance(st.get("health"), dict) else {}
        snow = self._station_now(now)
        last_state = hub.last_state
        out: dict = {"at": now, "reported": bool(st), "health_reported": bool(hl)}
        out["station"] = {"name": st.get("name") or "", "id": st.get("id") or "", "connected": hub.connected(),
                          "last_seen": hub.last_seen, "last_state": last_state,
                          "silent_s": round(now - last_state, 1) if last_state else None,
                          "skew_s": round(hub.skew, 1), "hub_started": hub.started,
                          "silent": self._silent(now)[0] is True}
        v = st.get("version") if isinstance(st.get("version"), dict) else {}
        desc = (hub.version() if st else None) or {"state": "unknown", "text": "the station doesn't report its version"}
        upd = v.get("update") if isinstance(v.get("update"), dict) else {}
        out["build"] = {"station": v.get("build") or "", "hub": hub.build, "state": desc["state"], "text": desc["text"],
                        "update": dict({k: upd.get(k) for k in ("state", "phase", "since", "to", "from", "paused")
                                        if k in upd},
                                       **_hold_until(upd)),
                        "last": upd.get("last") if isinstance(upd.get("last"), dict) else None,
                        "failed": upd.get("failed") if isinstance(upd.get("failed"), dict) else {},
                        "behind_since": self._first.get("behind"), "adapter": station_adapter(v.get("adapter"))}
        ob = st.get("outbox") if isinstance(st.get("outbox"), dict) else {}
        oldest = ob.get("oldest") if isinstance(ob.get("oldest"), (int, float)) else None
        out["outbox"] = {"pending": int(ob.get("pending") or 0), "oldest": oldest + hub.skew if oldest else None,
                         "age_s": round(snow - oldest, 1) if oldest and ob.get("pending") else None,
                         "dropped_audio": int(ob.get("dropped_audio") or 0)}
        si = st.get("stt_input") if isinstance(st.get("stt_input"), dict) else {}
        why = si.get("dropped") if isinstance(si.get("dropped"), dict) else {}
        why = {str(k)[:20]: int(v) for k, v in list(why.items())[:10] if isinstance(v, int) and not isinstance(v, bool) and v > 0}
        out["outbox"]["dropped_stt"] = sum(why.values())          # each clip's STT input (sizeup/cloud/sttinput.py)
        out["outbox"]["dropped_stt_why"] = why
        pre = si.get("dropped_pre")                                 # (#677) of them, the pre-alert channels'
        out["outbox"]["dropped_stt_pre"] = pre if isinstance(pre, int) and not isinstance(pre, bool) and pre > 0 else 0
        wk = si.get("worker") if isinstance(si.get("worker"), dict) else {}     # (#677) where NORMAL / LOW are made
        out["outbox"]["stt_worker"] = {"where": str(wk.get("where") or si.get("encoder") or "")[:120],
                                       "state": str(wk.get("state") or "")[:20], "detail": str(wk.get("detail") or "")[:300],
                                       "held": bool(si.get("held"))} if wk or si.get("encoder") else None
        lag = si.get("lag_s")                                       # (#986) the oldest STT input waiting, seconds
        out["outbox"]["stt_lag_s"] = round(float(lag), 1) if isinstance(lag, (int, float)) and not isinstance(lag, bool) \
            and 0 <= lag < 1e7 else None
        out["outbox"]["quarantine"] = _quarantine(ob.get("quarantine"), hub.skew)   # the events the hub refused
        fire = si.get("dropped_fire")                               # ... and fire traffic's
        out["outbox"]["dropped_stt_fire"] = fire if isinstance(fire, int) and not isinstance(fire, bool) and fire > 0 else 0
        rows = [r for r in st.get("radios") or [] if isinstance(r, dict)]
        sdr = st.get("sdr") if isinstance(st.get("sdr"), dict) else None
        out.update(_radio_model(st, hub.skew))             # dongles, antenna groups, shared, duplicates
        out["groups_problem"] = str((sdr or {}).get("groups_problem") or "")[:200]
        out["swaps"], gone_hints = _swaps(sdr, now, hub.skew)     # a dongle swapped for a new one (sizeup/radio/replace.py)
        rx = hl.get("reception") if isinstance(hl.get("reception"), dict) else None      # (#410)
        out["reception"] = ({"job": str(rx.get("job") or "")[:60], "sdr": str(rx.get("sdr") or "")[:60],
                             "text": str(rx.get("text") or "")[:300], "push": bool(rx.get("push")),
                             "since": rx.get("since") if isinstance(rx.get("since"), (int, float)) else None}
                            if rx and rx.get("text") else None)
        usb = hl.get("usb") if isinstance(hl.get("usb"), dict) else {}
        out["usb"] = [{k: x.get(k) for k in ("index", "product", "serial")} for x in usb.get("devices") or []
                      if isinstance(x, dict)][:32]
        chans = []
        p25row = next((r for r in rows if r.get("label") == P25_JOB), None) or {}
        heard_tg = hl.get("heard") if isinstance(hl.get("heard"), dict) else {}
        tg_rows = [{"label": str(k), "name": f"{v.get('name') or k} ({k})", "mhz": None, "state": p25row.get("state"),
                    "detail": f"a talkgroup on {P25_JOB}'s system", "last_heard": v.get("at"), "restarts": 0}
                   for k, v in list(heard_tg.items())[:40] if isinstance(v, dict)]
        for r in rows + tg_rows:
            label = str(r.get("label") or "")
            if label in NOT_CHANNELS:
                continue
            heard = r.get("last_heard") if isinstance(r.get("last_heard"), (int, float)) and r.get("last_heard") else None
            gaps = self.gaps.get(label) or []
            typical = _p90(gaps) if len(gaps) >= GAPS_MIN else None
            quiet = round(snow - heard, 1) if heard else None
            usual = self._usual(label, heard, snow, GAPS_MIN) if heard else None
            hint = ""
            if usual is not None and quiet is not None and r.get("state") == "ok" and label != P25_JOB \
                    and quiet > max(HINT_FACTOR * usual, HINT_MIN_S):      # (the whole system: the trunk alert's)
                hint = (f"quiet {_dur(quiet)} (last {_hhmm(heard + hub.skew)}; usual gap {_dur(usual)}) · "
                        + ("no alert: only the whole P25 system going quiet is one" if label.startswith("tg:") else
                           "no alert; if unexpected, check antenna and dongle"))
            short = r.get("short_per_min")
            if isinstance(short, (int, float)) and short >= CHATTER_PER_MIN and r.get("state") == "ok":
                # the squelch opening on noise (sizeup/radio/fm.py): nothing kept, never shown as talking
                # a traffic channel's Open is set there, and a paging channel's inside its guard (under the pages)
                fix = ("raise Open in Settings > Platform > Stations > Squelch" if r.get("channel_kind") in ("traffic", "paging")
                       else "noise on the channel: check antenna and dongle")
                hint = (hint + " · " if hint else "") + f"squelch chattering: {short:g} short opens/min · {fix}"
            chans.append({"label": label, "name": r.get("name") or label, "usual_now_s": usual,
                          "kind": str(r.get("channel_kind") or "")[:20],
                          "mhz": r.get("mhz"), "state": r.get("state"), "word": r.get("word") or "",
                          "detail": str(r.get("detail") or "")[:200], "open": bool(r.get("open")),
                          "open_s": r.get("open_s"), "stuck": bool(r.get("stuck")), "quieting_db": r.get("quieting_db"),
                          "faulted": bool(r.get("faulted")), "errors": r.get("errors") if isinstance(
                              r.get("errors"), int) and not isinstance(r.get("errors"), bool) else None,
                          "error": str(r.get("error") or "")[:200],
                          "short_per_min": short if isinstance(short, (int, float)) else None,
                          "restarts": r.get("restarts", 0), "last_heard": heard + hub.skew if heard else None,
                          "quiet_s": quiet, "typical_gap_s": typical, "gaps": len(gaps), "hint": hint})
        out["channels"] = chans
        stt = next((r for r in rows if r.get("label") == "STT"), None)
        wh = hl.get("whisper") if isinstance(hl.get("whisper"), dict) else (
            {"state": stt.get("state"), "detail": stt.get("detail")} if stt else None)
        rec = hl.get("recorder") if isinstance(hl.get("recorder"), dict) else None
        out["processes"] = {"whisper": dict(wh, down_since=self._first.get("whisper")) if wh else None,
                            "recorder": dict(rec, down_since=self._first.get("recorder")) if rec else None}
        sq = hl.get("stt_queue") if isinstance(hl.get("stt_queue"), dict) else None
        out["stt_queue"] = {k: sq.get(k) for k in ("queued", "urgent", "high", "live", "low", "rerun", "fallback", "stale",
                                                   "oldest_s", "oldest_low_s", "top", "in_h", "in_low_h", "in_fallback_h",
                                                   "in_top", "service_s", "out_h", "dropped", "skipped", "shed",
                                                   "shed_context", "shed_context_h", "catchup",
                                                   "last_drop", "last_error", "max", "working")} if sq else None
        out["stt_catchup"] = self._catchup()
        out["stt_pool"] = self._stt_pool()
        out["mayday_check"] = self._mayday_check()
        out["stt_time"] = self._stt_time()
        started = hl.get("started")
        out["system"] = {k: hl.get(k) for k in ("host", "cpu_pct", "load1", "cpus", "mem_pct", "mem_total", "temp_c",
                                                 "disk_pct", "disk_free", "disk_total", "disk_path")}
        out["system"].update(
            started=started + hub.skew if isinstance(started, (int, float)) else None,
            uptime_s=round(snow - started) if isinstance(started, (int, float)) else None,
            boot=hl["boot"] + hub.skew if isinstance(hl.get("boot"), (int, float)) else None)
        out["hints"] = [{"channel": c["label"], "text": c["hint"]} for c in chans if c["hint"]]
        out["hints"] += gone_hints
        out["trunk"] = self._trunk_model(p25row, hl, snow) if p25row else None
        out["p25"] = _p25_model(st, hub.skew, snow)
        ad = hl.get("adsb") if isinstance(hl.get("adsb"), dict) else None
        if ad is not None:                       # our ADS-B receiver (#235), its times on the hub's clock
            ad = dict(ad)
            for k in ("last_message_at", "since"):
                if isinstance(ad.get(k), (int, float)):
                    ad[k] = ad[k] + hub.skew
            sf = getattr(getattr(getattr(hub, "app", None), "aircraft", None), "station_feed", lambda: None)()
            ad["hub"] = sf.stats() if sf is not None else None
        out["adsb"] = ad
        out["transcribe"] = self._transcribe()
        out["hints"] += context_hints(out["stt_queue"], out["transcribe"])
        sr = getattr(hub, "status_refused", None)
        if isinstance(sr, dict) and now - float(sr.get("at") or 0) < REFUSED_HINT_S:   # (the hub's own clock)
            out["hints"].append({"channel": "Station", "level": "warn",
                                 "text": f"status left out since {_hhmm(sr.get('since'))}: {sr.get('why')} · last "
                                         f"taken {_hhmm(t) if (t := getattr(hub, 'status_at', None)) else 'never'}"})
        lv = getattr(hub, "live_refused", None)
        if isinstance(lv, dict) and now - float(lv.get("at") or 0) < REFUSED_HINT_S:
            out["hints"].append({"channel": "Station", "level": "warn",
                                 "text": f"talker / page going out left out at {_hhmm(lv.get('at'))}: {lv.get('why')}"})
        lr = hl.get("link_restarts") if isinstance(hl.get("link_restarts"), dict) else {}
        again = sorted(f"{str(k)[:40]} {v.get('n')}× ({str(v.get('why') or '?')[:40]}, {_hhmm(v['at'] + hub.skew)})"
                       for k, v in list(lr.items())[:12] if isinstance(v, dict) and isinstance(v.get("at"), (int, float))
                       and not isinstance(v.get("at"), bool) and 0 <= snow - v["at"] < LINK_RESTART_HINT_S)
        if again:                                   # the station link's threads that raised and started again
            out["hints"].append({"channel": "Station link", "level": "warn", "text": "restarted: " + ", ".join(again)})
        notes = ob.get("notes") if isinstance(ob.get("notes"), list) else []
        for n in notes[-3:]:                        # the outbox's own trouble (sizeup/cloud/outbox.py notes)
            if isinstance(n, dict) and isinstance(n.get("text"), str) and isinstance(n.get("at"), (int, float)) \
                    and not isinstance(n.get("at"), bool) and 0 <= snow - n["at"] < OUTBOX_NOTE_HINT_S:
                out["hints"].append({"channel": "Station outbox", "level": "warn",
                                     "text": f"{_hhmm(n['at'] + hub.skew)}: {n['text'][:200]}"})
        reg = getattr(hub, "stations", None)        # another station refused: the hub takes one until multi-station
        others = reg.others() if reg is not None and hasattr(reg, "others") else {}
        if others:
            out["hints"].append({"channel": "Stations", "level": "warn",
                                 "text": f"{', '.join(sorted(others))} refused: multi-station isn't on yet"})
        live = reg.live_ids() if reg is not None and hasattr(reg, "live_ids") else []
        if len(live) > 1 and hasattr(reg, "listening"):
            live = [s for s in live if s not in reg.listening()]
        if len(live) > 1:
            out["hints"].append({"channel": "Stations",
                                 "text": f"the hub takes {reg.primary_id()} only: multi-station isn't on yet"})
        try:                                        # the station metrics' copies (#605): a warning, never an alert
            mb = self.metrics(now) if self.metrics is not None else None
        except Exception:  # noqa: BLE001 - never in the way of the rest
            mb = None
        out["metrics_backup"] = mb
        if mb and mb.get("warn"):
            out["hints"].append({"channel": "Metrics", "level": "warn", "text": mb["warn"]})
        sc = (out.get("stt_pool") or {}).get("copies") if isinstance(out.get("stt_pool"), dict) else None
        if sc and sc.get("warn"):                   # the transcripts-as-written copies (#639): a warning, never an alert
            out["hints"].append({"channel": "Transcripts", "level": "warn", "text": sc["warn"]})
        try:                                        # #606: a channel's signal shifted after an event (a warning, no push)
            shifts = self.shifts() if self.shifts is not None and "metrics_shift" not in self._mutes(now) else []
        except Exception:  # noqa: BLE001 - never in the way of the rest
            shifts = []
        out["hints"] += shifts
        try:                                        # #677: the STT inputs' arrival on the hub after their events
            out["stt_arrival"] = self.stt_arrival(now) if self.stt_arrival is not None else None
        except Exception:  # noqa: BLE001 - never in the way of the rest
            out["stt_arrival"] = None
        return out

    def _usual(self, label: str, heard: float, snow: float, gaps_min: int) -> float | None:
        """The channel's usual gap for a silence from `heard` to `snow` (station time): the largest 90th-percentile
        gap of the parts of the day it spans (the whole day's for a part with under QUIET_TOD_MIN). None while
        fewer than gaps_min gaps are learned."""
        allday = self.gaps.get(label) or []
        if len(allday) < gaps_min:
            return None
        base, tod = _p90(allday), self.tod.get(label) or {}
        return max((_p90(tod.get(str(p)) or []) if len(tod.get(str(p)) or []) >= QUIET_TOD_MIN else base)
                   for p in _parts(heard, max(heard, snow)))

    def _trunk_window(self, t0: float, snow: float) -> tuple[float, float | None]:
        """(how long the P25 system may go without a call on any talkgroup from t0, station time; the learned usual
        gap that lengthened it, None while learning): the default for the parts of the day the silence spans (the
        night's when it reaches 00-06), or QUIET_FACTOR times the learned usual gap when that is longer."""
        floor = max(self.trunk_night_s if p == NIGHT_PART else self.trunk_day_s for p in _parts(t0, max(t0, snow)))
        usual = self._usual(P25_JOB, t0, snow, QUIET_GAPS_MIN)
        return (max(floor, QUIET_FACTOR * usual) if usual is not None else floor), usual

    def _trunk_model(self, p25row: dict, hl: dict, snow: float) -> dict:
        """The P25 system as a whole (#258): its last call on any talkgroup (the hub's clock), the control channel."""
        skew = self.hub.skew or 0.0
        row = p25row.get("last_heard") if isinstance(p25row.get("last_heard"), (int, float)) else None
        last = max([x for x in (row, self._heard.get(P25_JOB)) if x], default=None)   # station time
        rec = hl.get("recorder") if isinstance(hl.get("recorder"), dict) else {}
        window, usual = self._trunk_window(last if last else snow, snow)
        return {"last_call": last + skew if last else None, "quiet_s": round(snow - last, 1) if last else None,
                "window_s": window, "usual_s": usual, "gaps": len(self.gaps.get(P25_JOB) or []),
                "up_since": self._trunk_up,
                "cc": _cc_model(rec, skew, snow)}

    def _catchup(self) -> dict | None:
        """Shed clips caught up (sizeup/sttcatchup.py): on, the backlog waiting, caught up in the last 24 h."""
        cu = getattr(getattr(self.hub, "app", None), "catchup", None)
        if cu is None:
            return None
        try:
            return cu.stats()
        except Exception as e:  # never in the way of the rest
            return {"error": f"{type(e).__name__}: {e}"}

    def _stt_pool(self) -> dict | None:
        """The GPU worker pool (#639, HubApp.pool_health()): its workers, queue, fallbacks, and every channel's latency
        (transmission end -> text). None when there is nothing to show. A worker offline is never an alert."""
        fn = getattr(getattr(self.hub, "app", None), "pool_health", None)
        if fn is None:
            return None
        try:
            return fn()
        except Exception as e:  # never in the way of the rest
            return {"error": f"{type(e).__name__}: {e}"}

    def _mayday_check(self) -> dict | None:
        """What a heard mayday's second look cost (#1664, Alarms.check_stats), None with none."""
        try:
            return self.hub.app.cad.alarms.check_stats()
        except Exception:  # noqa: BLE001 - never in the way of the rest
            return None

    def _stt_time(self) -> dict | None:
        """The dispatcher's trailing-time match rate (#727, HubApp.stt_time_health()), None with nothing checked."""
        fn = getattr(getattr(self.hub, "app", None), "stt_time_health", None)
        if fn is None:
            return None
        try:
            return fn()
        except Exception as e:  # never in the way of the rest
            return {"error": f"{type(e).__name__}: {e}"}

    def _transcribe(self) -> dict | None:
        """Amazon Transcribe's health on the hub (HubApp.aws_health()), None when it isn't set up here."""
        fn = getattr(getattr(self.hub, "app", None), "aws_health", None)
        if fn is None:
            return None
        try:
            h = fn()
        except Exception as e:  # never in the way of the rest
            return {"on": True, "state": "unknown", "text": f"health: {type(e).__name__}: {e}"}
        return h if isinstance(h, dict) and h.get("on") else None

    # -- conditions ------------------------------------------------------------------------------------------------

    def _silent(self, now: float) -> tuple[bool | None, float | None]:
        """(silent?, since when): None = can't tell yet (the hub just started and nobody reported)."""
        last = self.hub.last_state
        if last is not None:
            return (now - last >= self.silent_s), last
        if now - self.hub.started >= self.silent_s:
            return True, self.hub.started
        return None, None

    def conditions(self, m: dict, now: float) -> tuple[dict[str, dict], bool]:
        """(the conditions holding now {key: alert}, whether the station's data can be judged at all: False
        while it's silent or hasn't reported, when only "silent" itself is decided)."""
        name = m["station"]["name"] or "the station"
        out: dict[str, dict] = {}
        if self.mobile_note:                                     # the hub's own too; the panel only, never pushed
            out["mobile_config"] = {"severity": "warning", "title": "App settings not all in effect",
                                    "text": self.mobile_note, "since": now, "quiet": True}
        tr = m.get("transcribe")                                 # the hub's own: decided even while the station is silent
        if tr and tr.get("state") in ("down", "retrying"):
            out["transcribe"] = {"severity": "warning", "title": "Amazon Transcribe failing",
                                 "text": f"{tr.get('text') or ''} · AWS channels on the station's whisper",
                                 "since": float(tr.get("failing_since") or now)}
        bud = (tr or {}).get("budget") or {}
        pct = bud.get("pct")
        if isinstance(pct, (int, float)) and pct >= BUDGET_WARN * 100:
            spent = f"${bud.get('usd', 0):.2f} / ${bud.get('limit_usd', 0):g} in {bud.get('month', '')}"
            out["aws_budget80"] = {"severity": "warning", "title": f"Amazon Transcribe at {BUDGET_WARN:.0%} of monthly limit",
                                   "text": f"{spent} · at the limit, AWS channels go to the station's whisper",
                                   "since": float(bud.get("warn_since") or now)}
            if pct >= 100:
                out["aws_budget"] = {"severity": "critical", "title": "Amazon Transcribe monthly limit reached",
                                     "text": f"{spent} · AWS channels on the station's whisper until next month or a "
                                             "higher limit (Settings > Platform > Speech-to-text > Channel engines)" + (f" · {bud['reserve_text']}"
                                                                                  if bud.get("reserve_text") else ""),
                                     "since": float(bud.get("limit_since") or now)}
        out.update(self._replica_alerts())                       # the hub's own too
        if self.tapout is not None:                              # ... and Tapout's own posts (sizeup/prealert.py)
            out.update(self.tapout(on=frozenset(self.active)) or {})
        lw = os.environ.get("SIZEUP_LITESTREAM_WARNING", "").strip()   # the hub's supervisor (sizeup/handoff.py)
        if lw:
            out["litestream"] = {"severity": "warning", "title": "Litestream too old", "text": lw[:300],
                                 "since": self.__dict__.setdefault("_litestream_since", now)}
        if os.environ.get("SIZEUP_HANDOFF_SKIP_REPLICATION_CHECKS", "").strip() == "1":   # the operator's override
            out["replication_checks"] = {
                "severity": "warning", "title": "Takeover checks skipped",
                "text": "SIZEUP_HANDOFF_SKIP_REPLICATION_CHECKS=1: the replica's checks at a takeover are off · remove "
                        "it in the next deploy", "since": self.__dict__.setdefault("_skip_since", now)}
        reg = getattr(self.hub, "stations", None)               # the hub's own: its posts refused as another id
        mm = reg.mismatch() if reg is not None and hasattr(reg, "mismatch") else None
        if mm and mm.get("n", 0) < 2:
            mm = None                                            # one refusal is no episode (a post in flight)
        if mm:
            out["id_mismatch"] = {
                "severity": "critical",
                "title": f"Station rejected: id mismatch (station says {mm['said'] or '?'}, token is {mm['token']})",
                "text": f"{mm['n']} post(s) refused since {_hhmm(mm['since'])} · Settings > Platform > Stations: "
                        "enrol the id it says, or set its [station] id to the token's",
                "since": float(mm["since"])}
        listen = getattr(self.hub, "listen", None)
        for sid, t in (listen.adapters(now) if listen is not None else {}).items():
            out[f"adapter_twice:{sid}"] = {
                "severity": "critical", "title": f"Incident adapter on a second station ({sid})",
                "text": f"{sid} only listens, its reports are dropped · turn its adapter off", "since": t,
                "who": {"station": sid}}
        fo = getattr(self.hub, "failover", None)                 # a channel given to a station, and none that works
        for unit, u in (fo.uncovered(now) if fo is not None else {}).items():
            out[f"no_carrier:{unit}"] = {
                "severity": "critical", "title": f"{u['name']}: no working station",
                "text": f"{u['station']}: {u['why'] or 'down'}" + (f" · only pages and emergencies from {', '.join(u['others'])}"
                                                                  if u["others"] else " · no other receives it"),
                "since": u["since"], "who": {"station": u["station"], "channel": u["name"]}}
        # the hub's station's token refused for another reason now (revoked, unknown): said on "silent"
        rf = None
        if not mm and reg is not None and hasattr(reg, "refusals") and hasattr(reg, "primary_id"):
            try:
                rf = reg.refusals().get(reg.primary_id())
            except Exception:  # noqa: BLE001 - a hint on an alert, never in its way
                rf = None
        silent, since = self._silent(now)
        if silent:
            out["silent"] = {"severity": "critical", "title": "Station silent",
                             "text": (f"no word from {name} since {_hhmm(since)} · radios and transcripts not reaching the hub"
                                      if self.hub.last_state else f"no station report since the hub started ({_hhmm(since)})")
                                     + (" · its posts are refused: id mismatch" if mm else
                                        f" · its posts are refused: {rf['reason']} ({rf['n']})" if rf else ""),
                             "since": since}
        if silent is None:
            out["silent"] = None                         # undecided: keep as it is
        if silent or not m["reported"]:
            if out.get("silent"):
                out["silent"]["who"] = self._who("silent", m)
            if silent is not None:
                self._station_cover(m, now, out, bool(silent), since)
            self._judged_prev = False
            return out, False
        if self._judged_prev is False:
            self._back_at = now                      # back from silent: a job "starting" is given its grace
            self._trunk_up = None                    # ... and the P25 trunk its window to hear a call, from now
        self._judged_prev = True
        self._station_cover(m, now, out, False, None)

        seen: set[str] = set()

        def held(key: str, hold_s: float, alert: dict, since: float | None = None) -> None:
            seen.add(key)
            if key in self.active:                       # on before (a hub restart): keep counting from then
                self._first.setdefault(key, float(self.active[key]["since"]))
            first = self._first.setdefault(key, now if since is None else since)
            if now - first >= hold_s:
                out[key] = dict(alert, since=first)

        b = m["build"]
        if b["state"] == "failed" or (isinstance(b["last"], dict) and b["last"].get("result") == "rollback failed"
                                      and same_build(b["last"].get("to"), b["hub"])):
            crit = isinstance(b["last"], dict) and b["last"].get("result") == "rollback failed"
            out["update"] = {"severity": "critical" if crit else "warning",
                             "title": "Station update failed" + (" and its rollback too" if crit else ""),
                             "text": b["text"] + (f" · {b['last']['line']}" if isinstance(b["last"], dict)
                                                  and b["last"].get("line") else ""),
                             "since": float((b["last"] or {}).get("at") or now) if isinstance(b["last"], dict) else now}
        if b["state"] in ("behind", "updating", "paused", "failed") and b["hub"]:
            # a deferred switch past its "by HH:MM" (autoupdate.py describe() says "behind" then): the updater died or
            # hangs, so at once, not behind_s later
            # (only its own deferral, to the hub's build, past "by HH:MM" + 2 min: a burst moving the hub on while it
            # waits, or a late station switching to the build it staged, is the usual behind_s)
            u = b["update"] if isinstance(b["update"], dict) else {}
            overdue = (u.get("state") == "deferred" and same_build(u.get("to"), b["hub"])
                       and isinstance(u.get("hold_until"), (int, float)) and self._station_now(now) > u["hold_until"] + 120)
            held("behind", 0 if overdue else self.behind_s,
                 {"severity": "warning", "title": "Station behind the hub",
                  "text": f"{b['text']} (the hub runs {short(b['hub'])})"
                          + (": its switch is overdue (sizeup-update on the station)" if overdue else "")})
        for x in m.get("duplicates") or []:
            on = f" {x['name']}'s job {x['job']} won't start until fixed." if x["job"] != "Off" else ""
            out[f"dup:{x['serial']}"] = {"severity": "critical", "title": f"Duplicate dongle serial {x['serial']}",
                                         "text": (x["text"] or f"{len(x['indexes'])} dongles share serial {x['serial']}") + "." + on,
                                         "since": now}
        rx = m.get("reception")
        if rx:
            # (#410) a job a reception test paused is still paused after the test (or wasn't given back): always in
            # the panel; pushed when it paused one of our jobs (a spare dongle left Off: the panel only)
            out["reception"] = {"severity": "critical" if rx["push"] else "warning", "title": "Reception test: job not restored",
                                "text": rx["text"], "since": rx["since"] or now, "quiet": not rx["push"]}
        for d in m["dongles"]:
            if d.get("noaudio") and d["present"]:
                # (#703) one alert while it is out, never one per stall; where its job runs now, if anywhere
                na = d["noaudio"]
                on = next((x for x in m["dongles"] if x["serial"] != d["serial"] and x["job"] == na["job"]
                           and x["running"]), None)
                held(f"noaudio:{d['serial']}", 0, {
                    "severity": "critical", "title": f"SDR {d['name']} no audio",
                    "text": f"dongle {d['name']} ({d['serial']}) opens but streams no audio since {_hhmm(na['since'])}"
                            + (f" · {na['job']} on SDR {on['name']}" if on else f" · {na['job']} not running")
                            + " · replug it, or pick its job once it is fixed"})
            if d.get("context"):
                continue                                 # a context system down is shown in the panel, never pushed
            if not d["present"]:
                on = next((x["name"] for x in m["dongles"] if x["serial"] == d.get("on")), "") if d.get("on") else ""
                fit = next((o for o in m.get("swaps") or [] if o["missing"] == d["serial"]), None)
                held(f"sdr:{d['serial']}", 0, {"severity": "critical", "title": f"SDR {d['name']} gone",
                                               "text": f"dongle {d['name']} ({d['serial']}) unplugged or not found"
                                                       + (f" · {d['job']} on SDR {on} ({d['group']})" if on else
                                                          f" · {d['job']} not running" if d["job"] != "Off" else "")
                                                       + (f" · new SDR {_fit_name(fit)} fits"
                                                          if fit and fit["choices"] else "")})
            elif d["job"] != "Off" and not d["running"] and (d["job"] != P25_JOB or m["processes"]["recorder"] is None):
                held(f"job:{d['job']}", JOB_GRACE_S, {"severity": "critical", "title": f"{d['job']} not running",
                                                     "text": f"{d['job']} on SDR {d['name']}: {d['state'] or '?'}"
                                                             + (f" ({d['detail']})" if d["detail"] else "")
                                                             + (f", {d['restarts']} restarts" if d["restarts"] else "")})
        for g in m.get("groups") or []:
            bits = ([f"{g['usable']} of {len(g['sdrs'])} SDRs · not running: {', '.join(g['short'])}"] if g["short"]
                    else []) + [f"SDR {s} runs {j} against the group (kept)" for s, j in g["conflicts"].items()] + (
                [f"no dongle has {', '.join(g['unowned'])}"] if g["unowned"] else [])
            if bits:
                held(f"group:{g['name']}", JOB_GRACE_S, {
                    "severity": "warning", "title": f"Antenna group {g['name']} " + ("short" if g["short"] else "check"),
                    "text": " · ".join(bits)})
        if m.get("groups_problem"):
            out["group"] = {"severity": "warning", "title": "Antenna groups dropped",
                                 "text": f"{m['groups_problem']} · every dongle unlocked until saved again", "since": now}
        if not m["shared"]:                              # one dongle per channel: each channel is a job
            hl_st = self.hub.status.get("health") if isinstance(self.hub.status, dict) else None
            hl_jobs = hl_st.get("jobs") if isinstance(hl_st, dict) else None
            for c in m["channels"]:
                j = hl_jobs.get(c["label"]) if isinstance(hl_jobs, dict) else None
                j = j if isinstance(j, dict) else {}
                state = j.get("state", c["state"])
                if state in ("down", "absent", "starting") and j.get("expected", True) and c["mhz"]:
                    held(f"job:{c['label']}", JOB_GRACE_S, {"severity": "critical", "title": f"{c['label']} not running",
                                                           "text": f"{c['label']}: {state}"
                                                                   + (f" ({c['detail']})" if c["detail"] else "")})
        wh = m["processes"]["whisper"]
        if wh and wh.get("state") not in ("ok", "off", None):
            held("whisper", self.down_s, {"severity": "warning", "title": "Speech-to-text down",
                                          "text": f"whisper-server: {wh.get('state')}"
                                                  + (f" ({wh['detail']})" if wh.get("detail") else "")
                                                  + " · no transcripts"})
        ad = m.get("adsb")
        if ad and ad.get("state") in ("down", "missing", "unplugged", "refused", "no_signal", "ambiguous"):
            # (held by another app is a handover, not a fault: the panel says who has it)
            held("adsb", self.down_s, {"severity": "warning", "title": "ADS-B receiver down",
                                       "text": f"the ADS-B decoder on {ad.get('name') or ad.get('sdr')}: {ad.get('state')}"
                                               + (f" ({ad['detail']})" if ad.get("detail") else "")
                                               + " · map on adsb.lol / adsb.fi"})
        sq = m.get("stt_queue")
        stt = self._stt_backlog(sq, now) if sq else None
        if stt:
            out["stt_backlog"] = stt
        rec = m["processes"]["recorder"]
        if rec and rec.get("expected") and rec.get("state") != "ok":
            held("recorder", self.down_s, {"severity": "critical", "title": "trunk-recorder down",
                                           "text": f"trunk-recorder: {rec.get('state')}"
                                                   + (f" ({rec['detail']})" if rec.get("detail") else "")
                                                   + f" · {P25_JOB} (P25) not heard"})
        trunk = self._trunk_alert(m, rec, now)
        if trunk:
            out["trunk"] = trunk
        for c in m["channels"]:
            if c["stuck"]:
                out[f"stuck:{c['label']}"] = {
                    "severity": "warning", "title": f"{c['label']} stuck open",
                    "text": f"{c['label']} squelch open since {_hhmm(now - float(c['open_s'] or 0))} · "
                            "likely noise (check squelch, antenna)",
                    "since": now - float(c["open_s"] or 0)}      # (no running duration in the text: the panel counts)
            if c.get("faulted"):
                out[f"fault:{c['label']}"] = {
                    "severity": "critical", "title": f"{c['label']} processing errors",
                    "text": f"{c['label']}: its reader keeps hitting errors ({c.get('errors') or '?'} so far; last: "
                            f"{c.get('error') or '?'}) · transmissions may be cut or lost; see the station log",
                    "since": now}
        ob = m["outbox"]
        if ob["pending"] and ob["age_s"] is not None and ob["age_s"] >= self.outbox_s:
            out["outbox"] = {"severity": "warning", "title": "Station's events backing up",
                             "text": f"{ob['pending']} event(s) waiting, oldest {_hhmm(ob['oldest'])} · not reaching the hub",
                             "since": ob["oldest"]}
        out.update(_rejected_alerts(ob.get("quarantine") or {}, now))
        disk = m["system"].get("disk_pct")
        if isinstance(disk, (int, float)) and disk >= self.disk_pct:
            out["disk"] = {"severity": "critical" if disk >= DISK_CRITICAL else "warning", "title": "Station disk full",
                           "text": f"disk {disk:.0f}% full" + (
                               f" ({m['system']['disk_free'] / 1e9:.1f} GB free)" if m["system"].get("disk_free") else ""),
                           "since": now}
        lost = self._coverage(m, rec, out)
        p25 = self._p25_lost(m, lost)
        others = {s["label"] for s in (m.get("p25") or {}).values() if s["label"] != P25_JOB} | set(p25)

        def key_of(job: str) -> str:
            """Our dispatch's cover:<job>; another P25 system's p25down:<label> (its own mute kind)."""
            return f"p25down:{job}" if job in others else f"cover:{job}"
        planned = self._planned(m, now)
        fresh = self._back_at is not None and now - self._back_at < JOB_GRACE_S
        sw = self._switch_window(m)
        sw = (sw[0] + (self.hub.skew or 0.0), sw[1] + (self.hub.skew or 0.0)) if sw is not None else None
        for key in sorted(set(self._cover) | {key_of(j) for j in lost}):
            if key == STATION_COVER:
                continue
            job = key.split(":", 1)[1]
            cause, causes, since = lost.get(job, ("", [], None))
            if key.startswith("p25down:") and since is not None and sw is not None and sw[0] <= since < sw[1]:
                since = sw[1]                            # (another P25 system's: never backdated into the update's
                                                         # switch; our dispatch's cover:<job> counts as it always did)
            c = self._cover.get(key) or {}
            going = bool(c.get("iv")) and c["iv"][-1][1] is None
            down = job in lost and (c.get("fired") is not None or not (
                planned or (fresh and not going)))     # the switch, or "starting" just back: not counted (yet)
            c = self._cover_step(key, down, since, now, cause=cause)
            if c is None:
                continue
            cause = c.get("cause") or cause or "not running"
            sys_ = p25.get(job) or c.get("p25")
            if sys_:
                c["p25"] = sys_                          # (kept for its text after it is back, until it settles)
            text = (f"{job} (P25) {sys_['state']}: {sys_['reason'] or cause} · since {_hhmm(c['fired'])}" if sys_
                    else f"{job} not running: {cause} · our dispatch not heard")
            out[key] = {"severity": "critical", "urgent": True, "title": f"{job} down: {cause}", "job": job,
                        "cause": cause, "since": c["fired"],
                        "text": text + ("" if job in lost else f" · running again since {_hhmm(c['ok'])}")}
        for job, (_cause, causes, _since) in lost.items():
            for k in causes:                             # once cover:<job> is pushed, not pushed each by itself
                if out.get(k) is not None:
                    out[k]["covered_by"] = key_of(job)
        self._off_alerts(m, rec, held)
        for k in [k for k in self._first if k not in seen]:
            del self._first[k]                          # not holding any more: its clock starts again
        for k, a in out.items():
            if a is not None:
                a["who"] = self._who(k, m)
        return out, True

    def dispatch_jobs(self, m: dict) -> list[str]:
        """Our dispatch coverage: the county P25 job (P25_JOB, trunk-recorder) and each paging channel (kind "paging" in
        the config's [radio.channels] or the station's rows), the ones this station runs: a dongle's job or its own
        job, a job of an antenna group (not parked), trunk-recorder expected, or (one dongle per channel) a channel."""
        paging = set(self.paging) | {c["label"] for c in m["channels"] if c.get("kind") == "paging"}
        jobs = station_jobs(m)
        rec = m["processes"]["recorder"]
        out = [P25_JOB] if P25_JOB in jobs or (rec and rec.get("expected")) else []
        return out + sorted(j for j in paging & jobs if j != P25_JOB)

    def _coverage(self, m: dict, rec: dict | None, conds: dict) -> dict[str, tuple[str, list[str], float | None]]:
        """The dispatch jobs nothing runs or hears now: {job: (the cause, as short as a push title wants it; the keys
        of the alerts that are its causes; since when, if the cause says: None from when it is first seen)}: job_lost()."""
        out: dict[str, tuple[str, list[str], float | None]] = {}
        trunk = conds.get("trunk")
        hl = self.hub.status.get("health") if isinstance(self.hub.status, dict) else None
        hl_jobs = hl.get("jobs") if isinstance(hl, dict) and isinstance(hl.get("jobs"), dict) else {}
        for job in self.dispatch_jobs(m):
            if (lost := job_lost(m, job, rec, trunk, hl_jobs)) is not None:
                out[job] = lost
        for g in m.get("groups") or []:                  # a group short only of lost dispatch jobs: theirs
            if g["short"] and all(j in out for j in g["short"]):
                out[g["short"][0]][1].append(f"group:{g['name']}")
        return out

    def _p25_lost(self, m: dict, lost: dict) -> dict[str, dict]:
        """Every other P25 system this station runs (#409: MRRS too, "context" or not) down or hung (m["p25"]: the
        station's signal, else its row) joins `lost` as a dispatch job of its own, "p25down:<its label>": ONE alert per
        system, counted, pushed (urgent), reminded and cleared exactly as the county's (its own mute kind) (2026-12-03: MRRS crash-looped,
        then hung at 0/s, for 4 h with no word). The county's signal (down, hung) is one more cause of its own
        cover:Fire/EMS 15, never a second alert. {label: its signal} for those that joined."""
        out: dict[str, dict] = {}
        for _name, s in (m.get("p25") or {}).items():
            if (why := system_lost(s)) is None:
                continue
            job = s["label"]
            if job == P25_JOB:
                if job not in lost and job in self.dispatch_jobs(m):
                    lost[job] = (why[0], [f"job:{job}", "recorder", "trunk"], why[1])
                continue
            jobs = s.get("jobs") or []
            causes = [f"job:{j}" for j in jobs] + [f"group:{g['name']}" for g in m.get("groups") or []
                                                   if g["short"] and all(x in jobs for x in g["short"])]
            lost[job] = (why[0], causes, why[1])
            out[job] = s
        return out

    def _station_cover(self, m: dict, now: float, out: dict, silent: bool, since: float | None) -> None:
        """The station silent: none of our dispatch is heard. One urgent alert for all its dispatch jobs
        (STATION_COVER, "Fire/EMS 15, South 2 down 5 min: station silent"), counted like a job's (_cover_step()) from
        its last post; not during its update's switch (counted from its end). "Station silent" itself is then pushed
        as that (unless "Dispatch coverage" is muted), never on its own: it is this alert's own condition."""
        if out.get("silent"):
            out["silent"]["covered_by"] = STATION_COVER
        c = self._cover.get(STATION_COVER) or {}
        start = float(since if since is not None else now)
        w = self._switch_window(m) if silent and c.get("fired") is None else None
        skew = self.hub.skew or 0.0
        if w is not None and w[1] + skew > start:
            silent = silent and now >= w[1] + skew       # the switch: its silence counted from its end
            start = max(start, w[1] + skew)
        jobs = (self.dispatch_jobs(m) if m["reported"] else []) or list(dict.fromkeys([P25_JOB, *self.paging]))
        c = self._cover_step(STATION_COVER, silent, start, now, cause="station silent", label=", ".join(jobs))
        if c is None:
            return
        label = c.get("label") or ", ".join(jobs)
        out[STATION_COVER] = {"severity": "critical", "urgent": True, "title": f"{label} down: station silent",
                              "job": label, "cause": "station silent", "since": c["fired"], "who": self._who("silent", m),
                              "text": f"{label} not heard: the station is silent · our dispatch not heard"
                                      + ("" if silent else f" · reporting again since {_hhmm(c['ok'])}")}

    def _cover_step(self, key: str, down: bool, since: float | None, now: float, cause: str = "",
                    label: str = "") -> dict | None:
        """One tick of a dispatch coverage alert: its down spells in the last COVER_WINDOW_S (one from `since` when
        the cause says when it began); lost once down COVER_DOWN_S IN ALL within them (5 min straight, or a job
        flapping or crash-looping); then on until it has run again COVER_SETTLE_S without a break (the cleared time:
        when it began to). Its state (the alert's) or None (no alert)."""
        c = self._cover.setdefault(key, {"iv": [], "fired": None, "ok": None})
        iv = c["iv"]
        if down:
            if not iv or iv[-1][1] is not None:
                iv.append([min(float(since), now) if since is not None else now, None])
            c["ok"] = None
            if cause:
                c["cause"] = cause
            if label:
                c["label"] = label
        else:
            if iv and iv[-1][1] is None:
                iv[-1][1] = now
            if c["ok"] is None:
                c["ok"] = now
        cut = now - COVER_WINDOW_S
        if c["fired"] is None:
            spent = sum(max(0.0, (e if e is not None else now) - max(b, cut)) for b, e in iv)
            if down and spent >= COVER_DOWN_S:          # (never on the tick it is back: that tick closes the spell)
                c["fired"] = min(b for b, e in iv if (e if e is not None else now) > cut)
            else:
                c["iv"] = [x for x in iv if x[1] is None or x[1] > cut]
                if not c["iv"]:
                    del self._cover[key]
                return None
        elif c["ok"] is not None and now - c["ok"] >= COVER_SETTLE_S:
            self._clear_at[key] = c["ok"]                # "back at" when it began to run again
            del self._cover[key]
            return None
        c["iv"] = c["iv"][-1:]                           # (lost: only the spell now matters)
        return c

    def _off_alerts(self, m: dict, rec: dict | None, held: Callable) -> None:
        """Fire/EMS 15 or a paging channel this station has but nothing runs (no dongle's job, own or group job): "South
        2 Off (set by person)", one push (priority 4); set Off by auto (a lock, a fallback): urgent, as our dispatch lost.
        A swap that left the old dongle removed and the new one Off: "(no dongle runs it)"."""
        if not m["dongles"]:
            return                                       # one dongle per channel: each channel is always a job
        have = ([P25_JOB] if rec is not None else []) + sorted(
            (set(self.paging) | {c["label"] for c in m["channels"] if c.get("kind") == "paging"}) - {P25_JOB})
        running = set(self.dispatch_jobs(m))
        for job in [j for j in have if j not in running]:
            offs = [d for d in m["dongles"] if d["job"] == "Off"]
            d = next((d for d in offs if d.get("own") == job), None)     # (only its own dongle says who: never a spare's)
            by = str((d or {}).get("set_by") or "")
            auto = by == "auto"
            title = f"{job} Off (set by {by})" if by in ("person", "auto") else f"{job} Off (no dongle runs it)"
            held(f"off:{job}", JOB_GRACE_S, {
                "severity": "critical", "once": not auto, "title": title,
                **({"urgent": True, "job": job, "cause": "set Off by auto"} if auto else {}),
                "text": f"{job}: no dongle runs it" + (f" · SDR {d['name']} Off, set by {by}" if d and by else
                                                       f" · SDR {d['name']} Off" if d else "")
                        + " · our dispatch not heard: pick its job in Settings > Platform > Stations > Receivers"})

    def _switch_window(self, m: dict) -> tuple[float, float] | None:
        """The station's update switch (station time): (start, end). Live (the updater "updating" in its phase
        "switch"): from its since, SWITCH_HOLD_MAX_S long; else from the last attempt's switch_at (an older station:
        its start + staged_s + waited_s) to UPDATE_GRACE_S after it ended, SWITCH_HOLD_MAX_S at most. The build and
        the wait for a quiet moment are not in it: the radios keep running."""
        u = m["build"]["update"] if isinstance(m["build"].get("update"), dict) else {}
        last = m["build"]["last"]
        start = switch_began(u, last)
        if start is None:
            return None
        if switching(u):
            return start, start + SWITCH_HOLD_MAX_S
        end = switch_ended(last)
        end = end + UPDATE_GRACE_S if end is not None else start
        return start, min(max(end, start), start + SWITCH_HOLD_MAX_S)

    def _planned(self, m: dict, now: float) -> bool:
        """Within the station's update switch (_switch_window()): no dispatch coverage alert starts."""
        w = self._switch_window(m)
        return w is not None and w[0] <= self._station_now(now) < w[1]

    def _replica_state(self) -> dict | None:
        if self.replicas is None:
            return None
        try:
            d = self.replicas()
        except Exception:  # noqa: BLE001 - never in the way of the rest
            return None
        return d if isinstance(d, dict) else None

    def _replica_alerts(self) -> dict[str, dict]:
        """"Replica corrupt" for each file the supervisor's last check found bad (or couldn't check twice running).
        Quiet: the supervisor pushed it already, at once (sizeup/replicawatch.py), with its own limit."""
        d = self._replica_state() or {}
        out: dict[str, dict] = {}
        for db, c in (d.get("checks") or {}).items():
            if not isinstance(c, dict) or db not in (d.get("failing") or {}):
                continue
            e = c.get("last_error") if c.get("ok") is not False and isinstance(c.get("last_error"), dict) else c
            corrupt = c.get("ok") is False
            out[f"replica:{db}"] = {
                "severity": "critical", "quiet": True,
                "title": f"Replica {'corrupt' if corrupt else 'follower failing' if c.get('follow_failed') else 'not verifiable'}: {db}.sqlite",
                "text": f"{e.get('mode') or 'check'}: {' · '.join(str(e.get('result') or '').splitlines()[:2])[:120]} · {e.get('by') or '?'} "
                        f"{_hhmm(e.get('at'))}" + (" · a fresh restore too" if e.get("confirmed") else "")
                        + " · a takeover from it would fail",
                "since": float((d.get("failing") or {}).get(db) or e.get("at") or 0) or self.clock()}
        for db, x in (d.get("suspect") or {}).items():       # Litestream restarted without a checkpoint of the file
            if isinstance(x, dict) and db in ("cad", "hub", "audio"):
                out[f"replica:{db}"] = {
                    "severity": "critical", "quiet": True, "title": f"Replica not verifiable: {db}.sqlite",
                    "text": f"Litestream restarted without a checkpoint ({str(x.get('why') or '?')[:80]}) · leader "
                            f"{_hhmm(x.get('at'))} · writes may be missing from it",
                    "since": float(x.get("at") or 0) or self.clock()}
        return out

    def replicas_panel(self, now: float) -> dict | None:
        """Settings > Station > Health's Replicas row: each file's last check (result, when, by whom), the last task failures."""
        d = self._replica_state()
        if d is None:
            return None
        every = float(d.get("leader_interval_s") or 900.0) or 900.0
        rows = []
        suspect = d.get("suspect") if isinstance(d.get("suspect"), dict) else {}
        for db in ("cad", "hub", "audio"):
            c = (d.get("checks") or {}).get(db)
            x = suspect.get(db)
            if isinstance(x, dict):                           # whatever its last check said: no check can tell
                c = c if isinstance(c, dict) else {}
                rows.append({"db": db, "state": "suspect", "at": c.get("at"), "mode": c.get("mode"), "by": c.get("by"),
                             "txid": c.get("txid"), "secs": c.get("secs"), "error_at": x.get("at"),
                             "result": "Litestream restarted without a TRUNCATE checkpoint: writes may be missing",
                             "error": str(x.get("why") or "")[:200]})
                continue
            if not isinstance(c, dict):
                rows.append({"db": db, "state": "none"})
                continue
            ok = c.get("ok")
            state = "ok" if ok is True else "corrupt" if ok is False else "error"
            if state == "error" and c.get("skipped") and db not in (d.get("failing") or {}):
                state = "skipped"                              # too slow this round: neutral until replicawatch.SKIP_ALERT_S
            if state == "ok" and now - float(c.get("at") or 0) > REPLICA_STALE * every * (4 if db == "audio" else 1):
                state = "stale"
            le = c.get("last_error") if isinstance(c.get("last_error"), dict) else None
            rs = (d.get("reseeds") or {}).get(db)               # the check copy drifted, the replica was fine
            rs = rs if isinstance(rs, dict) and now - float(rs.get("at") or 0) <= HISTORY_S else None
            rows.append({"db": db, "state": state, "at": c.get("at"), "result": str(c.get("result") or "")[:200],
                         "mode": c.get("mode"), "by": c.get("by"), "txid": c.get("txid"), "secs": c.get("secs"),
                         "error": str(le.get("result") or "")[:200] if le else "", "error_at": le.get("at") if le else None,
                         "confirmed": bool(c.get("confirmed")),
                         "reseeds": {"n": rs.get("n"), "at": rs.get("at"), "why": str(rs.get("why") or "")[:200]} if rs else None})
        events = [{k: e.get(k) for k in ("at", "kind", "why", "code")} for e in (d.get("events") or [])
                  if isinstance(e, dict) and now - float(e.get("at") or 0) <= HISTORY_S]
        return {"rows": rows, "events": events[-5:][::-1]}

    def _notify_ok(self, a: dict, now: float) -> bool:
        """Old enough to push (NOTIFY_AFTER); the whisper backlog only while it is still that far behind now, not one
        nearly caught up (#300)."""
        wait = max(NOTIFY_AFTER.get(a["key"], 0.0), float(a.get("notify_after") or 0.0))
        if now - float(a["since"]) < wait or a.get("quiet"):
            return False
        return a["key"] != "stt_backlog" or self._stt_oldest >= STT_NOTIFY_S

    def _stt_backlog(self, sq: dict, now: float) -> dict | None:
        """The whisper backlog alert with hysteresis (#300): on at STT_BACKLOG_S, off only once the oldest clip has
        waited under STT_CLEAR_S for STT_CLEAR_HOLD_S (its cleared time: when it caught up)."""
        oldest = self._stt_oldest = float(sq.get("oldest_s") or 0)
        on = self.active.get("stt_backlog")
        if oldest >= STT_BACKLOG_S:
            self._stt_ok_since = None
        elif on is None:
            self._stt_ok_since = None
            return None
        elif oldest < STT_CLEAR_S:
            ok = self._stt_ok_since = self._stt_ok_since or now
            if now - ok >= STT_CLEAR_HOLD_S:
                self._clear_at["stt_backlog"] = ok
                return None
        else:
            self._stt_ok_since = None
        return {"severity": "warning", "title": "Speech-to-text behind", "text": self._stt_text(sq),
                "since": float(on["since"]) if on else now - oldest}

    def _chan(self, key: str) -> str:
        """"tg:383" -> its talkgroup's name where the hub knows it."""
        if isinstance(key, str) and key.startswith("tg:"):
            try:
                return self.hub.app.tg.name(int(key[3:]))
            except Exception:  # noqa: BLE001 - no app, no such talkgroup: the key will do
                pass
        return str(key)

    def _stt_text(self, sq: dict) -> str:
        """One line, data first: how many wait (and how many urgent) and the main cause."""
        n, urgent = int(sq.get("queued") or 0), int(sq.get("urgent") or 0)
        head = f"{n} clips waiting" + (f" ({urgent} pages / Fire/EMS 15 / firegrounds)" if urgent else "")
        return f"{head}; cause: {self._stt_cause(sq)}"

    def _stt_cause(self, sq: dict) -> str:
        svc, in_h = sq.get("service_s"), sq.get("in_h")
        fb_h = sq.get("in_fallback_h") or 0
        wh = (self.hub.status or {}).get("health") or {}
        wh = wh.get("whisper") if isinstance(wh, dict) and isinstance(wh.get("whisper"), dict) else {}
        if wh and wh.get("state") not in ("ok", "off", None):
            return f"whisper-server {wh.get('state')}"
        if sq.get("last_error") and not svc:
            return f"whisper-server failing ({str(sq['last_error'])[:60]})"
        if in_h and fb_h * 3 >= in_h:
            return f"Amazon Transcribe falling back, {fb_h} of {in_h} clips/h"
        if isinstance(svc, (int, float)) and svc > 0 and in_h:
            cap = round(3600 / svc)
            top = sq.get("in_top") or []
            most = (f", most from {self._chan(top[0][0])} ({round(100 * top[0][1] / in_h)}%)"
                    if top and top[0][1] and in_h else "")
            if in_h > cap:
                return f"{in_h} clips/h in, {cap}/h out ({svc:.0f} s each){most}"
            return f"catching up, {in_h} clips/h in, {cap}/h out ({svc:.0f} s each){most}"
        top = sq.get("top") or []
        if top:
            return f"most waiting from {self._chan(top[0][0])} ({top[0][1]})"
        return "more clips than whisper can take"

    def _trunk_alert(self, m: dict, rec: dict | None, now: float, look: bool = False) -> dict | None:
        """"P25 trunk silent" (#258), or None: only while trunk-recorder runs (down or off is the recorder alert's,
        or nothing), and judged from its last call on ANY talkgroup, never from one talkgroup's.
        look: only asked (trunk_now), nothing kept."""
        tk = m.get("trunk")
        if not (tk and rec and rec.get("expected") and rec.get("state") == "ok"):
            if not look:
                self._trunk_up = None
            return None
        up = now if self._trunk_up is None or (look and self._judged_prev is False) else self._trunk_up
        if not look:
            self._trunk_up = up
        if (gone := cc_lost(tk.get("cc"))) is not None:
            return gone
        active = self.active.get("trunk")
        start = tk["last_call"] or 0.0
        if active is not None and not start:
            start = float(active["since"])               # on before a hub restart: no call since
        elif active is None:
            start = max(start, up)                       # a recorder just (back) up gets the window to hear a call
        quiet = now - start
        window, usual = self._trunk_window(start - (self.hub.skew or 0.0), self._station_now(now))
        if quiet <= window:
            return None
        return {"severity": "critical", "title": "P25 trunk silent",
                "text": f"no calls on any talkgroup since {_hhmm(start)} {TRUNK_TAIL} ("
                        + (f"usual gap {_dur(usual)}; " if usual else "")
                        + f"alert after {_dur(window)})",
                "since": start, "short": f"no P25 call since {_hhmm(start)}"}

    def trunk_now(self, st: dict, now: float) -> dict | None:
        """"P25 trunk silent" as the next tick would judge this status (the hub's station's), for its turn
        (sizeup/cloud/stationstate.py): nothing of the alerts changes."""
        hl = st.get("health") if isinstance(st.get("health"), dict) else {}
        rec = hl.get("recorder") if isinstance(hl.get("recorder"), dict) else None
        p25row = next((r for r in st.get("radios") or [] if isinstance(r, dict) and r.get("label") == P25_JOB), None)
        with self._lock:
            tk = self._trunk_model(p25row, hl, self._station_now(now)) if p25row else None
            return self._trunk_alert({"trunk": tk}, rec, now, look=True)

    def _who(self, key: str, m: dict) -> dict:
        """Who / where an alert is about (sizeup/notify.py Who): the station, the dongle, the channel."""
        kind, _, arg = key.partition(":")
        if kind == "replica":
            return {}                                    # the hub's own files: no station in it
        if kind == "adapter_twice":
            return {"station": arg}
        if kind == "no_carrier":
            return {"channel": self.hub.failover.name(arg)}
        w: dict = {"station": m["station"]["name"] or m["station"]["id"] or "the station"}
        if kind == "silent":
            last = self.hub.last_state
            w["detail"] = f"last heard {_hhmm(last)}" if last else "never reported"
        elif kind in ("sdr", "noaudio"):
            d = next((d for d in m["dongles"] if d["serial"] == arg), None)
            w["dongle"] = f"SDR {d['name'] if d else arg}"
            if d and d["job"] != "Off":
                w["channel"] = d["job"]
            w["link"] = f"#settings/platform/stations/receivers?sdr={quote(arg, safe='')}"    # (its row: reassign it there)
        elif kind == "job":
            w["channel"] = arg
            d = next((d for d in m["dongles"] if d["job"] == arg), None)
            if d:
                w["dongle"] = f"SDR {d['name']}"
        elif kind == "group":
            g = next((g for g in m.get("groups") or [] if g["name"] == arg), None)
            w["dongle"] = f"antenna group {arg}" if arg else "antenna groups"
            if g and (g["short"] or g["unowned"]):
                w["channel"] = ", ".join(g["short"] or g["unowned"])
        elif kind == "stuck":
            w["channel"] = next((c["name"] for c in m["channels"] if c["label"] == arg), arg)
        elif kind == "dup":
            x = next((x for x in m.get("duplicates") or [] if x["serial"] == arg), None)
            w["dongle"] = f"SDR {x['name'] if x else arg}"
            if x and x["job"] != "Off":
                w["channel"] = x["job"]
            if x:
                w["detail"] = "indexes " + ", ".join(str(i) for i in x["indexes"])
        elif kind == "adsb":
            ad = m.get("adsb") or {}
            w["dongle"] = f"SDR {ad.get('name') or ad.get('sdr') or '?'}"
            w["channel"] = "ADS-B"
        elif kind == "recorder":
            w["channel"] = P25_JOB
        elif kind == "trunk":
            w["channel"] = P25_JOB
            d = next((d for d in m["dongles"] if d["job"] == P25_JOB), None)
            if d:
                w["dongle"] = f"SDR {d['name']}"
            tk = m.get("trunk") or {}
            w["detail"] = f"last call {_hhmm(tk['last_call'])}" if tk.get("last_call") else "no call heard yet"
        elif kind in ("update", "behind"):
            w["detail"] = f"station {short(m['build']['station'])}, hub {short(m['build']['hub'])}"
        elif kind == "outbox":
            w["detail"] = f"{m['outbox']['pending']} event(s) waiting"
        elif kind == "disk" and isinstance(m["system"].get("disk_pct"), (int, float)):
            w["detail"] = f"disk {m['system']['disk_pct']:.0f}% full"
        elif kind == "transcribe":
            w["detail"] = "Amazon Transcribe" + (f": {(m.get('transcribe') or {}).get('reason_text')}"
                                                 if (m.get("transcribe") or {}).get("reason_text") else "")
        return w

    # -- the loop ---------------------------------------------------------------------------------------------------

    def tick(self, now: float | None = None) -> list[tuple[str, dict]]:
        """Check everything once: [("start" | "clear", alert)] for what changed."""
        now = self.clock() if now is None else now
        with self._lock:
            m = self.model(now)
            self._log_adsb(m.get("adsb"))
            try:
                conds, judged = self.conditions(m, now)
                self._conds_said = None
            except Exception as e:  # noqa: BLE001 - a report it can't judge: judged as none (silent still decided)
                why = type(e).__name__
                if self.__dict__.get("_conds_said") != why:
                    self._conds_said = why
                    self.log(f"health: the station's report not judged: {why}: {str(e)[:160]}")
                m = dict(m, reported=False)
                conds, judged = self.conditions(m, now)
            mutes = self._mutes(now)
            changes: list[tuple[str, dict]] = []
            settled = False
            for key, c in conds.items():
                if c is None:
                    continue
                a = self.active.get(key)
                back = self._first.get(key, float(c.get("since") or now))   # held(): from when it was first seen again
                if a is None and key in self.settling and \
                        min(now, back) - float(self.settling[key]["cleared"]) >= self._settle_s(self.settling[key]):
                    self._settle(key, now, mutes)        # it had settled (between ticks): that episode's recovery first
                    settled = True
                if a is None and key in self.settling:   # back before it settled (#340): the same episode, no push
                    a = self._resume(key, now)
                    self._escalate(a, c)
                    a.update(severity=c["severity"], title=c["title"], text=c["text"], who=c.get("who") or a.get("who") or {})
                    changes.append(("start", a))
                    self.log(f"health: back {a['title']} before it settled, {self._flaps(a, now)}× in 1 h "
                             f"(one episode since {_hhmm(a['since'])})")
                elif a is None:
                    a = {"key": key, "severity": c["severity"], "title": c["title"], "text": c["text"],
                         "since": float(c.get("since") or now), "raised": now, "pushed": False, "who": c.get("who") or {}}
                    self.active[key] = a
                    changes.append(("start", a))
                    self.log(f"health: ALERT {a['title']}: {a['text']} (since {_hhmm(a['since'])})")
                else:
                    self._escalate(a, c)
                    a.update(severity=c["severity"], title=c["title"], text=c["text"], who=c.get("who") or a.get("who") or {})
                if c.get("quiet"):
                    a["quiet"] = True                    # the panel only (#410: nothing of ours is affected)
                else:
                    a.pop("quiet", None)
                for f in ("urgent", "job", "cause", "covered_by", "once"):   # dispatch coverage; a cause of one
                    if c.get(f):
                        a[f] = c[f]
                    elif f != "cause" and f != "job":
                        a.pop(f, None)
                if c.get("notify_after"):
                    a["notify_after"] = float(c["notify_after"])   # pushed only once this old (#547)
                else:
                    a.pop("notify_after", None)
                if c.get("dismiss"):
                    a["dismiss"] = str(c["dismiss"])     # an admin may dismiss it (the station's stuck / late events)
                else:
                    a.pop("dismiss", None)
            for key in list(self.active):
                if key in conds:
                    continue
                if not hub_own(key) and not judged:
                    continue                             # the station's data is old: leave it as it was
                a = self.active.pop(key)
                a["cleared"] = self._clear_at.pop(key, now)
                self.history.append(a)
                if self._removed(key, a, m, now):        # a gone dongle out of the config: never "Recovered"
                    changes.append(("clear", a))
                    continue
                self.settling[key] = a                   # "Recovered" once it has settled (#340)
                changes.append(("clear", a))
                self.log(f"health: cleared {a['title']} (after {_dur(now - a['since'])})")
            cut = now - HISTORY_S
            self.history = [h for h in self.history if (h.get("cleared") or now) >= cut][-HISTORY_MAX:]
            for key, a in list(self.settling.items()):
                if (not hub_own(key) and not judged) or now - float(a["cleared"]) < self._settle_s(a) \
                        or key in self._first:          # (held() sees it again, within its grace: not clear)
                    continue                             # not settled yet (or can't tell: the station is silent)
                self._settle(key, now, mutes)
                settled = True
            # dispatch coverage first: a cause that fired it the same tick is then said by it alone
            for a in sorted(self.active.values(), key=lambda a: alert_kind(a["key"]) not in COVER_KINDS):
                if self._covered(a, mutes) or now < float(a.get("retry_at") or 0):
                    continue                             # a cause of lost dispatch coverage: pushed as that (cover:<job>)
                if (not a.get("pushed") and (a.get("escalated") or a.get("urgent")
                                             or now - self.last_push.get(a["key"], 0.0) >= self.repeat_s)
                        and self._notify_ok(a, now) and not self._is_muted(a["key"], mutes)):
                    self._push(a, now)
                elif self._remind_due(a, now, mutes):
                    self._push(a, now, reminder=True)
            for r in [r for r in self._resend if now >= r["at"]]:    # a recovery ntfy didn't take: again
                self._resend.remove(r)
                self._push(r["a"], now, recovered=True)
            first = {k: v for k, v in self._first.items() if k in self.settling}
            if changes or settled or first != self._first_saved or \
                    json.dumps(self._cover, sort_keys=True) != self._cover_saved:
                self._first_saved = first
                self._save()
            self._save_gaps(now)
        self._ran = self.mono()
        self._runs += 1
        return changes

    def _covered(self, a: dict, mutes: dict) -> bool:
        """A cause of lost dispatch coverage (covered_by) not pushed by itself once its cover:<job> has fired (and isn't
        muted); never before: until then (a flapping job, the first 5 min) its causes are pushed as before. "Station silent" is the
        station's cover's own condition: never pushed by itself unless "Dispatch coverage" is muted. Every job's
        cover is said by the station's while that one (pushed) is on."""
        cb = a.get("covered_by")
        if a["key"] == "silent" and cb:
            return "cover" not in mutes
        if cb and cb in self.active and not self._is_muted(cb, mutes):
            return True                                  # (fired: pushed now, before its causes, or already)
        st = self.active.get(STATION_COVER) or {}
        silent = (self._cover.get(STATION_COVER) or {}).get("ok") is None      # (not back yet)
        return alert_kind(a["key"]) in COVER_KINDS and a["key"] != STATION_COVER and bool(st.get("pushed")) and silent

    @staticmethod
    def _is_muted(key: str, mutes: dict) -> bool:
        """Muted now: its kind (alert_kind()); the station's dispatch coverage also by "Station silent" (a mute set
        before it was its own alert still holds). "P25 trunk silent" muted doesn't mute cover:Fire/EMS 15: our
        dispatch lost is muted as "Dispatch coverage" only."""
        return alert_kind(key) in mutes or (key == STATION_COVER and "silent" in mutes)

    def _removed(self, key: str, a: dict, m: dict, now: float) -> bool:
        """An "SDR gone" that clears because the station no longer has that dongle at all (its jobs moved to another one
        and it left the config: Use it, a group saved without it), not because it came back: said as such, pushed when
        the alert was, and never "Recovered"."""
        kind, _, serial = key.partition(":")
        if key.startswith("tapout:page:"):               # a ring the crew wasn't paged for is over, never "Recovered"
            a["removed"] = True
            return True
        if kind == "tapout":                             # gone because its key is, not because the fault is
            if self.tapout is not None and self.tapout() is not None:
                return False
            a["removed"] = True
            self.log(f"health: {a['title']}: the Tapout key is revoked: not a recovery")
            n = self.notifier
            if a.get("pushed") and n is not None and n.enabled:
                n.send(f"No longer watched: {a['title']}", f"Tapout key revoked. {a['title']} since "
                       f"{_hhmm(a['since'])} was not seen to end.", priority=3, tags=("information_source", "sizeup"),
                       who=a.get("who"))
            return True
        if kind != "sdr" or not m.get("shared") or not m.get("dongles") or not m.get("reported"):
            return False
        if any(d["serial"] == serial for d in m["dongles"]) or any(str(x.get("serial")) == serial for x in m.get("usb") or []):
            return False
        job = (a.get("who") or {}).get("channel") or ""
        on = [d["name"] for d in m["dongles"] if job and d["job"] == job and d["present"]]
        a["title"] = f"SDR {serial} removed from config"
        a["text"] = f"jobs now on SDR {', '.join(on)}" if on else (f"{job} on no dongle" if job else "it had no job")
        a["removed"] = True
        self.log(f"health: {a['title']} ({a['text']}): not a recovery")
        n = self.notifier
        if a.get("pushed") and n is not None and n.enabled:
            n.send(f"{a['title']} ({a['text']})", f"SDR {serial} gone since {_hhmm(a['since'])}, now out of the config: "
                                                   f"{a['text']}.", priority=3, tags=("information_source", "sizeup"),
                   click=f"{self.public_url}/cad#settings/platform/stations/receivers" if self.public_url else "", who=a.get("who"))
        return True

    def _resume(self, key: str, now: float) -> dict:
        """A settling alert back (#340): active again as the same episode (its since, whether it was pushed), out of
        the history, its flap counted."""
        a = self.settling.pop(key)
        self.history = [h for h in self.history if not (h.get("key") == key and h.get("raised") == a.get("raised"))]
        a.pop("cleared", None)
        a["flaps"] = [t for t in a.get("flaps") or [] if now - t < FLAP_WINDOW_S][-20:] + [now]
        a["flap_n"] = int(a.get("flap_n") or 0) + 1
        self.active[key] = a
        return a

    def _remind_due(self, a: dict, now: float, mutes: dict) -> bool:
        """#547: a critical alert pushed and still on (the P25 trunk silent for 22 h was pushed once): pushed again
        every remind_min (never sooner than repeat_min), unless muted or panel-only. Dispatch coverage lost: every
        COVER_REMIND_S, whatever remind_min."""
        every = COVER_REMIND_S if a.get("urgent") else max(self.remind_s, self.repeat_s) if self.remind_s > 0 else 0
        return (every > 0 and bool(a.get("pushed")) and a.get("severity") == "critical" and not a.get("quiet")
                and not (a.get("once") and not a.get("urgent"))
                and now - self.last_push.get(a["key"], 0.0) >= every
                and not self._is_muted(a["key"], mutes))

    @staticmethod
    def _escalate(a: dict, c: dict) -> None:
        """A pushed warning that is now critical (disk 92 % -> 98 %): pushed again at once, whatever repeat_min."""
        if a.get("pushed") and c["severity"] == "critical" and a.get("severity") != "critical":
            a["pushed"], a["escalated"] = False, True

    def _settle(self, key: str, now: float, mutes: dict) -> None:
        """Clear long enough (#340): the episode is over; "Recovered" if it was pushed (before any mute: a muted
        alert is never pushed, so one pushed is told it is over)."""
        a = self.settling.pop(key)
        if a.get("pushed") or a.get("escalated"):    # (escalated: pushed as a warning, its critical not yet)
            self._push(a, now, recovered=True)

    @staticmethod
    def _flaps(a: dict, at: float) -> int:
        """How often the alert came back in the hour before `at`."""
        return sum(1 for t in a.get("flaps") or [] if 0 <= at - t < FLAP_WINDOW_S)

    def _settle_s(self, a: dict) -> float:
        if alert_kind(a["key"]) in COVER_KINDS:
            return 0.0                                   # (it cleared only after running again COVER_SETTLE_S straight)
        return SETTLE_FLAPPING_S if self._flaps(a, float(a["cleared"])) >= FLAP_N else SETTLE_S

    def _mutes(self, now: float) -> dict[str, float | None]:
        """The alert kinds muted now (#340): {kind: until | None}; none when the settings can't be read."""
        if self.mutes is None:
            return {}
        try:
            return active_mutes(self.mutes(), now)
        except Exception:  # noqa: BLE001 - the CAD's settings unreadable: push as usual
            return {}

    def muted(self, key: str, now: float | None = None) -> bool:
        """This alert's (or kind's, e.g. "hub_errors") pushes muted now (#340)."""
        return self._is_muted(key, self._mutes(self.clock() if now is None else now))

    def _log_adsb(self, ad) -> None:
        """The station's ADS-B decoder: why it is down, logged once per change of cause (#262), and when it is back.
        A station from before #262 sends no cause: nothing is logged for it."""
        if not isinstance(ad, dict):
            return
        cause = str(ad.get("cause") or "") if ad.get("state") not in ("ok", "off", "starting") else ""
        key = (cause, str(ad.get("holder") or "")) if cause else None
        if key == self._adsb_said:
            return
        if key is not None:
            tail = " | ".join(str(x) for x in (ad.get("tail") or []) if x)
            self.log(f"health: ADS-B decoder on {ad.get('name') or ad.get('sdr') or '?'} {ad.get('state')}: {cause}"
                     + (f", held by {ad['holder']}" if ad.get("holder") else "")
                     + (f" ({ad['recovery']})" if ad.get("recovery") else "")
                     + (f" · readsb: {tail}" if tail else ""))
        elif self._adsb_said is not None and ad.get("state") == "ok":
            self.log(f"health: ADS-B decoder on {ad.get('name') or ad.get('sdr') or '?'} back: decoding")
        if key is not None or ad.get("state") == "ok":
            self._adsb_said = key

    def _push(self, a: dict, now: float, recovered: bool = False, reminder: bool = False) -> None:
        n = self.notifier
        if n is None or not n.enabled:
            return
        # (the old address, kept so the pushes are as they were: settings.js opens Settings > Station > Health from it, #203)
        click = f"{self.public_url}/cad#settings/platform/health/health" if self.public_url else ""
        click = f"{self.public_url}/cad{a['who']['link']}" if self.public_url and (a.get("who") or {}).get("link") else click
        who = a.get("who") or None
        if recovered:
            flap = f", back {a['flap_n']}× before it settled" if a.get("flap_n") else ""
            told = f", {a['reminders']} reminder(s) sent" if a.get("reminders") else ""
            took = _dur((a.get("cleared") or now) - a["since"])
            if a.get("urgent"):                          # dispatch coverage back: "All clear", high (not urgent)
                args = ("All clear: station back" if a["key"] == STATION_COVER
                        else f"All clear: {a.get('job') or a['title']} back",
                        f"{a.get('job') or a['title']} back at {_hhmm(a.get('cleared'))} after {took}"
                        + (f" ({a['cause']})" if a.get("cause") else "") + f"{flap}{told}.")
                kw = dict(priority=4, tags=("white_check_mark", "sizeup"), click=click, who=who)
            else:
                args = (f"Recovered: {a['title']}", f"{a['title']} cleared at {_hhmm(a.get('cleared'))} after "
                                                    f"{took}{flap}{told}.")
                kw = dict(priority=3, tags=("white_check_mark", "sizeup"), click=click, who=who)
            if _takes_done(n.send):
                kw["done"] = lambda out: self._recovery_delivered(a, out)
            if n.send(*args, **kw) is False:
                self._recovery_delivered(a, {"ok": False, "error": "not queued"})
            return
        if self._is_muted(a["key"], self._mutes(now)):   # muted since the tick began: not now
            return
        prev = self.last_push.get(a["key"])
        a["pushed"] = True
        a.pop("escalated", None)
        self.last_push[a["key"]] = now
        if reminder:
            a["reminders"] = int(a.get("reminders") or 0) + 1
            self.log(f"health: still {a['title']} after {_dur(now - a['since'])}: reminder {a['reminders']} pushed")
        long = now - a["since"]
        flaps = self._flaps(a, now)
        flap = f"; flapping, back {flaps}× in 1 h" if flaps >= FLAP_N else ""
        if a.get("urgent"):                              # "Fire/EMS 15 down 5 min: SDR V4 gone"
            title = f"{a.get('job')} down {_dur(long)}: {a.get('cause')}"
            prio, tags = URGENT_PRIORITY, ("rotating_light", "sizeup")
        else:
            title = a["title"] + (f" {_dur(long)}" if long >= 60 else "")
            prio = 4 if a["severity"] == "critical" else 3
            tags = ("rotating_light" if a["severity"] == "critical" else "warning", "sizeup")
        args = (("Still: " if reminder else "") + title, f"{a['text']} (since {_hhmm(a['since'])}{flap}).")
        kw = dict(priority=prio, tags=tags, click=click, who=who)
        if _takes_done(n.send):                          # (a notifier that tells how the push went)
            kw["done"] = lambda out: self._delivered(a, out, prev, reminder)
        if n.send(*args, **kw) is False:                 # not even queued (its queue full, no topic in effect now)
            self._delivered(a, {"ok": False, "error": "not queued"}, prev, reminder)
        self._save()

    def _recovery_delivered(self, a: dict, out: dict) -> None:
        """A recovery's ("All clear", "Recovered") outcome: one ntfy didn't take is tried again like a first push."""
        if not isinstance(out, dict) or out.get("ok"):
            return
        with self._lock:
            n = int(a.get("recover_failed") or 0)
            if n >= PUSH_RETRIES:
                return
            a["recover_failed"] = n + 1
            self._resend.append({"a": a, "at": self.clock() + PUSH_RETRY_S})
            self.log(f"health: the recovery of {a['title']} not delivered ({str(out.get('error') or '?')[:80]}): "
                     f"trying again in {_dur(PUSH_RETRY_S)}")

    def _delivered(self, a: dict, out: dict, prev: float | None, reminder: bool) -> None:
        """A push's outcome (the Notifier's thread): one ntfy didn't take is tried again after PUSH_RETRY_S, at most
        PUSH_RETRIES times an alert (before, a lost first push counted as sent: the next was "Still:" 3 h later). One
        that failed after its alert cleared: never delivered, so no recovery for it either."""
        if not isinstance(out, dict):
            return
        if out.get("ok"):
            a["delivered"] = True
            return
        with self._lock:
            if self.active.get(a["key"]) is not a:
                if not reminder and not a.get("delivered"):
                    a["pushed"] = False                  # (settling or settled: no "Recovered" for a push never made)
                    a.pop("escalated", None)
                    self._save()
                return
            if int(a.get("push_failed") or 0) >= PUSH_RETRIES:
                return
            a["push_failed"] = int(a.get("push_failed") or 0) + 1
            a["retry_at"] = self.clock() + PUSH_RETRY_S
            if reminder:
                a["reminders"] = max(0, int(a.get("reminders") or 0) - 1)
            else:
                a["pushed"] = False
            if self.last_push.get(a["key"]) is not None:
                if prev is None:
                    self.last_push.pop(a["key"], None)
                else:
                    self.last_push[a["key"]] = prev
            self.log(f"health: {a['title']} not delivered ({str(out.get('error') or '?')[:80]}): trying again in "
                     f"{_dur(PUSH_RETRY_S)}")
            self._save()

    def run(self, stop: threading.Event) -> None:
        self._stop = stop
        while not stop.wait(TICK_S):
            try:
                self.tick()
            except Exception as e:  # the watcher must never die
                self.log(f"health: {type(e).__name__}: {e}")

    def watchdog(self) -> str:
        """The monitor's heartbeat and watchdog, called from ANOTHER thread (the memory watchdog's loop, every 30 s;
        sizeup/cloud/memwatch.py): never takes self._lock (a tick stuck holding it is one thing it looks for), never
        ticks. Every HEARTBEAT_S one log line. No tick completed for WATCHDOG_S (the thread dead, stuck or never
        started): "health: WATCHDOG" in the log and a critical push straight to the notifier, once; "Recovered" when
        ticks complete again (a stall within WATCHDOG_PUSH_GAP_S of the last pushed one: the log only). The hub
        stopping (run()'s stop set) is none. "ok", "stalled" or "stopped"."""
        m = self.mono()
        if self._stop is not None and self._stop.is_set():
            return "stopped"                             # the hub stopping: its loop ended on purpose
        ago = m - (self._ran if self._ran is not None else self._born)
        stalled = ago > WATCHDOG_S
        if m - self._beat >= HEARTBEAT_S:
            self.log(f"health: {'STALLED' if stalled else 'ok'}, {self._runs} checks, {len(self.active)} alerting, "
                     f"last run {ago:.0f}s ago")
            self._beat, self._runs = m, 0
        n = self.notifier
        if stalled and self._stalled is None:
            self._stalled = m
            self.log(f"health: WATCHDOG: no Health check completed in {ago:.0f}s: no station alerts until one does")
            gap = self._stall_pushed is None or m - self._stall_pushed >= WATCHDOG_PUSH_GAP_S
            self._said_pushed = bool(n is not None and n.enabled and gap)
            if self._said_pushed:
                self._stall_pushed = m
                n.send("Health monitor stalled", f"No Health check completed in {_dur(ago)}: station alerts are off "
                       "until it runs again. Redeploy the hub if it doesn't recover.", priority=4,
                       tags=("rotating_light", "sizeup"))
        elif not stalled and self._stalled is not None:
            took = m - self._stalled + WATCHDOG_S
            self._stalled = None
            self.log(f"health: watchdog: the Health monitor resumed (stalled about {took:.0f}s)")
            if self._said_pushed and n is not None and n.enabled:
                n.send("Recovered: Health monitor", f"Health checks running again after about {_dur(took)} stalled.",
                       priority=3, tags=("white_check_mark", "sizeup"))
        return "stalled" if stalled else "ok"

    # -- what people and CI read ------------------------------------------------------------------------------------

    def alerts(self) -> list[dict]:
        """The active alerts, worst first then oldest (Settings > Station > Health, the deploy check)."""
        now = self.clock()
        mutes = self._mutes(now)
        with self._lock:
            out = [dict({k: a[k] for k in ("key", "severity", "title", "text", "since")}, who=a.get("who") or {},
                        **({"dismiss": a["dismiss"]} if a.get("dismiss") else {}),
                        flaps=self._flaps(a, now),                                  # back this often in 1 h (#340)
                        **({"muted": True, "muted_until": mutes.get(alert_kind(a["key"]), mutes.get("silent"))}
                           if self._is_muted(a["key"], mutes) else {}))
                   for a in self.active.values()]
        return sorted(out, key=lambda a: (a["severity"] != "critical", a["since"]))

    def copies(self) -> dict:
        """GET /api/cad/health/copies (sizeup/cloud/compare.py report())."""
        return self.hub.comparing.report()

    def carriers(self) -> dict:
        """GET /api/cad/health/carriers (sizeup/cloud/failover.py report())."""
        return self.hub.failover.report()

    def panel(self) -> dict:
        now = self.clock()
        with self._lock:
            hist = sorted(self.history, key=lambda h: -(h.get("cleared") or 0))
            hist = [h for h in hist if (h.get("cleared") or now) >= now - HISTORY_S]
            pushed = dict(self.last_push)
            pushed_now = {k for k, a in self.active.items() if a.get("pushed")}     # this episode reached the topic
        n = self.notifier
        try:
            sources = self.sources() if self.sources is not None else None    # incident sources (#297)
        except Exception as e:  # noqa: BLE001 - never in the way of the rest of the panel
            sources = {"error": type(e).__name__}
        try:
            feeds = self.feeds() if self.feeds is not None else None
        except Exception as e:  # noqa: BLE001 - never in the way of the rest of the panel
            feeds = [{"label": "feeds", "state": "error", "why": type(e).__name__}]
        try:        # radio pre-alerts: what each pack was handed (a pack on with nothing in scope for 24 h: "warn")
            intel = [{k: r.get(k) for k in ("pack", "label", "on", "level", "text", "title")} for r in self.intel()] \
                if self.intel is not None else None
        except Exception as e:  # noqa: BLE001 - never in the way of the rest of the panel
            intel = [{"pack": "intel", "label": "Intel", "on": True, "level": "warn", "text": type(e).__name__, "title": ""}]
        from sizeup import outbound
        return {"health": self.model(now), "sources": sources, "feeds": feeds, "intel": intel, "alerts": [dict(a, pushed=a["key"] in pushed_now) for a in self.alerts()],
                "outbound": outbound.status(),
                "history": [{k: h.get(k) for k in ("key", "severity", "title", "text", "since", "cleared", "pushed", "who")}
                            for h in hist],
                "notify": {"on": bool(n is not None and n.enabled),
                           "server": getattr(n, "server", "") if n is not None and n.enabled else "",
                           "sent": getattr(n, "sent", 0), "failed": getattr(n, "failed", 0),
                           "last_error": getattr(n, "last_error", ""), "last_push": max(pushed.values(), default=None),
                           "muted": [{"kind": k, "label": MUTE_KINDS[k], "until": u} for k, u in self._mutes(now).items()]},
                "errors": self.errors.panel() if self.errors is not None else None,
                "replicas": self.replicas_panel(now),
                "dvr": self._dvr(),
                "thresholds": {"silent_min": self.silent_s / 60, "behind_min": self.behind_s / 60,
                               "down_min": self.down_s / 60, "outbox_min": self.outbox_s / 60,
                               "disk_pct": self.disk_pct, "repeat_min": self.repeat_s / 60,
                               "job_grace_s": JOB_GRACE_S, "settle_min": SETTLE_S / 60,
                               "settle_flapping_min": SETTLE_FLAPPING_S / 60, "flap_n": FLAP_N,
                               "trunk": {"day_min": self.trunk_day_s / 60, "night_min": self.trunk_night_s / 60,
                                         "factor": QUIET_FACTOR, "gaps_min": QUIET_GAPS_MIN,
                                         "cc_lost_min": CC_LOST_S / 60},
                               "hint": {"factor": HINT_FACTOR, "min_min": HINT_MIN_S / 60}}}

    def _dvr(self) -> dict | None:
        """The camera DVR (sizeup/dvr.py panel(), #550): how many record, and the cameras parked (dead upstream)."""
        try:
            return self.dvr() if self.dvr is not None else None
        except Exception as e:  # noqa: BLE001 - never in the way of the rest of the panel
            return {"error": type(e).__name__}

    def status(self) -> dict:
        """GET /api/station/status: what the deploy check needs, nothing else (no names of people, no audio). The deploy
        check prints it into the PUBLIC GitHub Actions log: never the incident-source adapter (#301): no "adapter"
        record, no last.adapter_why, and no adapter commit in a release name (public()). The station keeps the
        adapter's reason, repo and commit out of last.line / last.why / its failures; they are on the Health page only."""
        now = self.clock()
        m = self.model(now)
        b = m["build"]
        last = b["last"] or {}
        return {"ok": True, "at": now, "hub_build": self.hub.build,
                "station": {"reported": m["reported"], "connected": m["station"]["connected"],
                            "last_state": m["station"]["last_state"], "silent": m["station"]["silent"],
                            "build": b["station"], "state": b["state"], "text": public(b["text"]),
                            "update": {k: public(v) if isinstance(v, str) else v for k, v in b["update"].items()},
                            "last": {k: public(v) if k in ("why", "line") and v else v
                                     for k in ("at", "from", "to", "result", "why", "seconds", "staged_s", "waited_s",
                                               "up_s", "radios_s", "line") for v in (last.get(k),)} if last else None},
                "alerts": self.alerts()}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args[:1] != ["status-token"]:
        print("usage: SIZEUP_STATION_TOKEN=<a station's token> python -m sizeup.cloud.health status-token", file=sys.stderr)
        return 2
    tok = os.environ.get("SIZEUP_STATION_TOKEN", "").strip()
    if not tok:
        print("set SIZEUP_STATION_TOKEN (a station's token) first", file=sys.stderr)
        return 2
    print(status_token(tok))
    return 0


if __name__ == "__main__":
    sys.exit(main())
