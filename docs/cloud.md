# sizeup in the cloud: hub and station

The operations and architecture reference for the hub, the station link, the deploys and the cloud features.
The system in one page: [docs/architecture.md](architecture.md). Installing and running a station:
[deploy/station/README.md](../deploy/station/README.md).

To try the CAD with firefighters who aren't at the firehouse, sizeup runs in two places from the
same code and the same entry point (`python -m sizeup --config ...`), chosen by `[cloud] role`:

| | **station** (the machine with the SDRs) | **hub** (the cloud) |
|---|---|---|
| Radios, trunk-recorder, MDC decode | yes | none: nothing opens an SDR or starts a program |
| whisper (3.8 GB), Kokoro voice (1.4 GB) | yes | none |
| Dispatch voice | its Kokoro (all-in-one; the hub's fallback) | **Amazon Polly**, made on the hub ([below](#the-dispatch-voice-amazon-polly)) |
| Web UI | the **station page** `/` ([below](#the-station-page)): Radios, Monitor, Settings (the hub link). No CAD | CAD `/cad` (Overview, Incident, Radio, Settings), wall board `/monitor`: **the CAD of record** |
| CAD database | its own `state/cad.sqlite`, not synced: the radio-ID registry (talker names), the channel and speech-to-text settings the hub sends, the vocabulary | `cad.sqlite` (+ `hub.sqlite`, `audio.sqlite`) |
| Network | outbound HTTPS to the hub only | reached only through Cloudflare Tunnel |

No `[cloud]` section = today's all-in-one, unchanged.

```
 station                                                             hub (Fargate task)
 ┌──────────────────────────────────────────┐   HTTPS, outbound   ┌──────────────────────────────────┐
 │ receivers → STT → App (as all-in-one)    │   Bearer token      │ cloudflared ──► sizeup (HubApp)  │
 │   _emit ─► outbox.sqlite ─► forwarder ───┼──── POST events ───►│   same App code applies events   │
 │   talking now / status ─────────────────┼──── POST state ────►│   monitor, CAD comms, 60 Control │
 │   job runner ◄── long poll ─────────────┼──── GET jobs ◄──────│   jobs: switches, re-runs, voice │
 │     Kokoro: the voice if Polly fails ────┼──── POST result ───►│   SQLite ─► Litestream ─► S3     │
 └──────────────────────────────────────────┘                     │ dispatch voice ─► Amazon Polly   │
                                                                  └──────────────────────────────────┘
```

## At a glance

| | |
|---|---|
| Roles | `[cloud] role`: `station`, `hub`, or no `[cloud]` section (all-in-one) |
| Hub | one Fargate task (1 vCPU, 3 GB, arm64), desired count 1; containers `hub` (the supervisor, Litestream, the app) and `cloudflared`. Reached only through Cloudflare Tunnel, behind Cloudflare Access |
| Station → hub | outbound HTTPS with a bearer token (and an Access service token): events through a durable outbox, state every 5 s, jobs by a 25 s long poll, aircraft / vessels live, logs in batches |
| Data | `cad.sqlite`, `hub.sqlite`, `audio.sqlite` under `/data`, replicated by Litestream 0.5.18 to S3. Clip and dispatch audio bytes in the audio bucket, incident attachments in their own locked bucket, the camera DVR on EFS, the map caches gzipped in the backups bucket |
| One writer | the S3 lock `leader.json`: lease 30 s, renewed every 10 s; the holder stops writing 20 s after its last renew, anyone else may take it at 35 s. The app's fence refuses writes without it |
| Deploy | merge to main → `test` → `deploy`: the SSM guard, the image, a hot/cold handoff (the new task stands by warm, the old one drains), then the replica check and the station check |
| A takeover | followers caught up → promoted → `litestream replicate` confirmed (120 s a file, 150 s in all) → migrate → confirmed again → serve |
| Speech-to-text | whisper on the station; Amazon Transcribe on the hub for the channels set to AWS ($0.01 a minute; $25 a month, police $15 on its own budget) |
| Voice | Amazon Polly on the hub; the station's Kokoro if Polly fails; else text only |
| Pushes | ntfy, three kinds: alerts, status, intel. Topics from SSM or Settings, never in the repo |
| Watching it | Settings > Station > Health (admins); the replica watch (every 15 min on the leader, a full check daily); CloudWatch alarms for a hub that can't speak for itself |

## Contents

<!-- contents: start -->
- [At a glance](#at-a-glance)
- [Operations runbook](#operations-runbook)
- [The station page](#the-station-page)
- [What flows](#what-flows)
- [On screen](#on-screen)
- [Failure behaviour](#failure-behaviour)
- [Station updates: it follows the hub's build](#station-updates-it-follows-the-hubs-build)
- [Station health and alerts](#station-health-and-alerts)
  - [What each Health row means](#what-each-health-row-means)
  - [The alert and status topics (ntfy)](#the-alert-and-status-topics-ntfy)
  - [A deploy that checks itself](#a-deploy-that-checks-itself)
  - [Back-to-back merges](#back-to-back-merges)
- [Auth and security](#auth-and-security)
- [How station authentication works](#how-station-authentication-works)
  - [The tokens and where each lives](#the-tokens-and-where-each-lives)
  - [Each channel from one station (#1071, step 3)](#each-channel-from-one-station-1071-step-3)
  - [What happens on each request](#what-happens-on-each-request)
  - [Managing stations](#managing-stations)
  - [Moving the existing station to its own token](#moving-the-existing-station-to-its-own-token)
  - [Cloudflare Access: a service token per station (an operator step)](#cloudflare-access-a-service-token-per-station-an-operator-step)
  - [What a leaked token can and cannot do](#what-a-leaked-token-can-and-cannot-do)
- [The dispatch voice (Amazon Polly)](#the-dispatch-voice-amazon-polly)
- [Who is signed in (the operator from Cloudflare Access)](#who-is-signed-in-the-operator-from-cloudflare-access)
  - [Roles: who may change what](#roles-who-may-change-what)
  - [Activity log](#activity-log)
  - [Your own choices: map layers (#823)](#your-own-choices-map-layers-823)
- [Config](#config)
- [Speech-to-text per channel: whisper on the station, Amazon Transcribe on the hub](#speech-to-text-per-channel-whisper-on-the-station-amazon-transcribe-on-the-hub)
- [Phone pre-alert (Tapout)](#phone-pre-alert-tapout)
- [Incident sources: external CAD feeds, paging as the backup (#297)](#incident-sources-external-cad-feeds-paging-as-the-backup-297)
  - [Dispatch modes and the per-incident radio log (#311)](#dispatch-modes-and-the-per-incident-radio-log-311)
- [Highway layers: cameras, incidents, signs, mileposts (the Thruway, 511NY)](#highway-layers-cameras-incidents-signs-mileposts-the-thruway-511ny)
  - [Sources](#sources)
  - [Cameras that are down](#cameras-that-are-down)
  - [Live video](#live-video)
  - [Camera DVR (#277)](#camera-dvr-277)
  - [Camera wall (#125)](#camera-wall-125)
  - [How the highway layers work](#how-the-highway-layers-work)
- [Road projects & closures (#185)](#road-projects--closures-185)
- [The airport (HPN): the Airport layer, places, alerts](#the-airport-hpn-the-airport-layer-places-alerts)
- [County GIS layers (Westchester County GIS)](#county-gis-layers-westchester-county-gis)
- [Metro-North trains (the MTA)](#metro-north-trains-the-mta)
  - [Source and terms](#source-and-terms)
  - [What the feed gives (decoded 2026-10-14)](#what-the-feed-gives-decoded-2026-10-14)
  - [Real and estimated](#real-and-estimated)
  - [Positions: what the feed really gives, and what we do with it](#positions-what-the-feed-really-gives-and-what-we-do-with-it)
  - [How the trains layer works](#how-the-trains-layer-works)
  - [MTA TrainTime: GPS, cars, load, milepost, track (#362)](#mta-traintime-gps-cars-load-milepost-track-362)
  - [Numbered tracks, catenary poles, mileposts (#371)](#numbered-tracks-catenary-poles-mileposts-371)
- [More P25 systems: MTA MRRS (#408, #409)](#more-p25-systems-mta-mrrs-408-409)
  - [The system (as listed, community-maintained)](#the-system-as-listed-community-maintained)
  - [How it runs](#how-it-runs)
  - [Tiers](#tiers)
  - [Who sees it](#who-sees-it)
  - [Source keys (#415)](#source-keys-415)
  - [Settings > Radios > Channels by system](#settings--radios--channels-by-system)
  - [The Radio page's views and its change log (#415, #441, #484)](#the-radio-pages-views-and-its-change-log-415-441-484)
  - [Emergencies that aren't ours (#514)](#emergencies-that-arent-ours-514)
  - [The rail's folders (#607)](#the-rails-folders-607)
  - [A source's service, chosen by the admins](#a-sources-service-chosen-by-the-admins)
- [Aircraft near HPN (shortfinal's picture)](#aircraft-near-hpn-shortfinals-picture)
  - [Feeds and their terms](#feeds-and-their-terms)
  - [Our own receiver on the station (#235)](#our-own-receiver-on-the-station-235)
  - [How the aircraft layer works](#how-the-aircraft-layer-works)
  - [Emergency squawks: the alarm and the push](#emergency-squawks-the-alarm-and-the-push)
  - [The airport pre-alert (#235, in #233's model)](#the-airport-pre-alert-235-in-233s-model)
- [Vessels (AIS)](#vessels-ais)
- [Weather and water (NWS alerts, conditions, radar; NOAA tides)](#weather-and-water-nws-alerts-conditions-radar-noaa-tides)
- [Incident attachments (#323)](#incident-attachments-323)
- [Radio pre-alerts (intel)](#radio-pre-alerts-intel)
- [Pre-plan points and site documents (#456, #459)](#pre-plan-points-and-site-documents-456-459)
- [Station logs (CloudWatch)](#station-logs-cloudwatch)
- [Station metrics: signal over time](#station-metrics-signal-over-time)
- [Where the hub's CPU goes (#425)](#where-the-hubs-cpu-goes-425)
- [The hub's storage](#the-hubs-storage)
  - [How often the replica is written](#how-often-the-replica-is-written)
  - [Litestream started again under the app](#litestream-started-again-under-the-app)
  - [Audio retention](#audio-retention)
  - [Audio in S3 (#414)](#audio-in-s3-414)
  - [Starting: the CAD first (#251)](#starting-the-cad-first-251)
- [Deploys: the hot/cold handoff](#deploys-the-hotcold-handoff)
  - [Fenced writes (#501, #509)](#fenced-writes-501-509)
  - [Fail-safe](#fail-safe)
  - [Rolling out hot/cold deploys](#rolling-out-hotcold-deploys)
  - [Back to stop-then-start](#back-to-stop-then-start)
  - [Replicate before migrate](#replicate-before-migrate)
  - [Reseeding a replica](#reseeding-a-replica)
- [Replica checks](#replica-checks)
- [AWS setup scripts](#aws-setup-scripts)
- [Packaging and the Fargate task](#packaging-and-the-fargate-task)
  - [The hub container's environment](#the-hub-containers-environment)
- [Code](#code)
<!-- contents: end -->

## Operations runbook

| When | Go to |
|---|---|
| Deploying | [A deploy that checks itself](#a-deploy-that-checks-itself) (the four steps and what fails each), [Back-to-back merges](#back-to-back-merges) (which commit a deploy picks, and sending an urgent fix out now), [Deploys: the hot/cold handoff](#deploys-the-hotcold-handoff) (what a person sees, the timing lines) |
| A deploy with a migration | [Writing a migration](#writing-a-migration), [After a takeover: let the first snapshot finish](#after-a-takeover-let-the-first-snapshot-finish) |
| The deploy's SSM step is red | [A deploy that checks itself](#a-deploy-that-checks-itself): create the parameter (sizeup-aws), then deploy again |
| The deploy's replica step is red | [Replica checks](#replica-checks): "corrupt" or "not verifiable" is real; "not verified within 10 min" may be a slow first restore |
| A takeover is refused, the hub crash-loops | [When a new image's takeover fails](#when-a-new-images-takeover-fails): roll the task definition back first; [The operator's override](#the-operators-override) only for a proven false positive |
| Rolling back | the task definition (the previous image takes over from the replica); [Back to stop-then-start](#back-to-stop-then-start) for code without the lock; [Audio in S3](#audio-in-s3-414) "Rollback" for a release from before #414 |
| A replica no longer restores | [Reseeding a replica](#reseeding-a-replica) (by hand, the hub stopped) |
| A push: "Replica corrupt", "Replica not verifiable", "Hub takeover failed", "Hub crash-looping" | [Replica checks](#replica-checks): the push kinds, the record, the CloudWatch alarms |
| A push: "Hub Litestream restarted", or a replica shown as unverified | [Litestream started again under the app](#litestream-started-again-under-the-app): the TRUNCATE rule, the retries, what an unclean release means |
| What a killed hub loses; the S3 request bill; `SIZEUP_LITESTREAM_SYNC_S` | [How often the replica is written](#how-often-the-replica-is-written) |
| Reading Settings > Station > Health | [What each Health row means](#what-each-health-row-means), [the alerts](#station-health-and-alerts) |
| The station is offline, behind or failed an update | [Failure behaviour](#failure-behaviour), [Station updates](#station-updates-it-follows-the-hubs-build); its logs: [Station logs](#station-logs-cloudwatch) |
| Setting up or changing the push topics | [The alert and status topics (ntfy)](#the-alert-and-status-topics-ntfy) |
| The first rollout of hot/cold deploys (a new environment) | [Rolling out hot/cold deploys](#rolling-out-hotcold-deploys) |
| Which AWS setup step does what | [AWS setup scripts](#aws-setup-scripts) |
| Where the hub's CPU goes | [Where the hub's CPU goes](#where-the-hubs-cpu-goes-425) |


## The station page

With `role = "station"` the station's own web page (http://localhost:8091 on the station PC) is about
the station only (user, 2026-10-13: "the local system doesnt show the cad bits just things relevant to
the sdr station data pulling/pushing, and maybe the monitor page too"): `static/station.html`,
`station.js`. The header says it is the station: "Station", its name (the id on hover, #271), the hub link's state ("Hub
connected" / "Hub unreachable" / "Hub not sending" / "Not forwarding") and a link to the CAD on the hub.

| view | what's on it |
|---|---|
| **Radios** (`/`, `#radios`) | the CAD's Settings > Radios (`radio-controls.js`): receivers, speech-to-text and the Hub row; each dongle's job (and who else holds it: shortfinal's claims); Channels (record, transcribe, engine; set on the hub while forwarding, then locked here); vocabulary; re-run speech-to-text; the disk |
| **Monitor** (`#monitor`, also `/monitor`) | the pages and transmissions this station heard, newest first: play, time, talker (rig and radio ID), channel, the transcript and the model that wrote it ("Transcribed on the hub (AWS)" for channels on AWS); search and a channel filter |
| **Settings** (`#settings`) | the **Hub link** card (`hublink.js`, the same card as the CAD's Settings → Platform → Stations → Hub link): Forward to hub on / off, the hub URL, Test connection, the status, the last contact, what waits in the outbox, the last error, where each secret came from (never a value); **This station**: id, name, role, version, build, and the `sizeup-station` commands for the rest (`status`, `doctor`, `logs -f`) |

What it doesn't have: the dispatch console, events, run cards, the CAD's lists and users, the dispatch
voice settings, the wall board. `/cad` redirects to the station page (`/?from=cad`, which then says
"This is the station. The CAD is on the hub: <hub URL>/cad"; the console's old links land on the
matching view: `#settings/radios` on Radios, `#settings/...` on Settings, `#radio` on Monitor).
Every `/api/cad/...` route answers `409 {"error": "this is the station: the CAD is on the hub
(<hub URL>)", "hub_url"}`, the mirror of the hub's `409` on `/api/station-mode`, but for the three
Settings > Radios uses (`GET /api/cad/stt`, `POST /api/cad/settings/channels`, `POST
/api/cad/settings/stt`: `sizeup/web/server.py` `STATION_CAD`).

The CAD itself still runs inside the station process: its store holds what the station's radios use
(the radio-ID registry for talker names, the channel and speech-to-text choices the hub sends with
`set_channel_prefs`, the vocabulary, the communications log), and the hub's `tts` jobs render through
it. What doesn't start on a station is the CAD's state push (the whole console rebuilt and sent to
`/api/cad/stream` once a second), which nothing there would read. Hub and all-in-one are unchanged.

**Station on / off from the UI** (user, 2026-10-08: "how do we turn on and off station mode though? id like that to be
easy to do from the ui"): on any machine that isn't the hub, **Settings → Station → Hub link** (#493; on a station:
the station page's **Settings**) has a *Forward to hub* switch, the hub URL, the link's status, where each secret came
from and *Test connection* (`sizeup/cloud/stationmode.py`). Switching starts or stops only the link (forwarder, state,
job long poll) and the station-only parts (the "CAD of record is the hub" banner, the Hub row and pill): radios,
speech-to-text and the voice keep running. Off keeps the outbox: what was queued goes up first when it's back on; what
is heard while off is not queued (all-in-one). The choice is kept in `state/cloud.json` and from the first change wins
over `[cloud] role` / `hub_url`, which are only the default. Each change is in the Settings audit (section system)
with the Operator's name. The hub can't be switched (a cloud deployment): `GET|POST /api/station-mode` answers 409
there. API: `GET /api/station-mode` → `{forward, hub_url, from, running, status: {state, text, detail, waiting,
last_error, ...}, secrets: {token, access_id, access_secret: {set, source}}, keychain}`; `POST /api/station-mode
{forward?, hub_url?, operator}`; `POST /api/station-mode/test {hub_url?}` → `{ok, status, text}` (the hub's
`/healthz`, then `GET /api/station/hello` with the token: nothing sent, the hub doesn't count it as "seen").

Secrets on the station: the environment, else `[cloud]`, else the **macOS Keychain**
(`security find-generic-password -s <service> -w`; services `sizeup-station-token`,
`sizeup-access-id`, `sizeup-access-secret`, renamed with `[cloud] keychain_prefix` or
`keychain_token` / `keychain_access_id` / `keychain_access_secret`). Never logged or shown: only
"set (Keychain)" / "set (env)" / "missing". See `deploy/station/README.md`. A Linux station (Windows
via WSL2, or a Raspberry Pi: `deploy/station/install-windows.ps1` / `install-linux.sh`) has them in
`/etc/sizeup/station.env`, which its systemd unit loads into the environment; it has no voice
(`[dispatch] tts_engine = "none"`), so a dispatch Polly can't say is text only.

## What flows

**Station → hub, in order, durable** (`POST /api/station/events`, batched): the station emits at the
same places it updates its own state (`sizeup/app.py`), and the hub applies each event through the
same App code, so the hub's monitor and CAD come out as they would locally.

| event | emitted in | carries | the hub does |
|---|---|---|---|
| `page` | `_segment` (paging channel) | the page (tones, departments, times) + its clip; `stt: "aws"` (no `page_text` follows) / `"both"` | `_page_heard`: listed; a tones-only page waits for its voice; "aws": Amazon Transcribe reads the voice, then the dispatch is parsed |
| `page_text` | `_transcribed` | the page's transcript | `_transcribed`: parses the dispatch itself → monitor incident → **pending CAD event** (`from_monitor`) |
| `traffic` | `_transcribed` | a finished transmission: times, channel / talkgroup, talker, radio IDs (P25: ID + alias per talker), transcript, model, whether it is Main (`attach`: kept on the event, ignored by the monitor) + its clip; `transcript_pending: "aws"` (no text: the station skipped whisper) or `stt: "both"` | rig from the **hub's** radio registry, then `_transcribed`: monitor + CAD communications log (links to events); "aws" / "both": Amazon Transcribe on the clip (below) |
| `retext` | `_retext` | new text for a page / transmission (a re-run) | `_retext`: monitor, page dispatch, CAD log; old text kept in history |
| `rerun` | `_rerun_finish` | a re-run is over, whatever came of it: `result` changed / same / failed: why | `_rerun_finish`: the transmission's `rerun_at` / `rerun_result` (the ⋯ menu's Re-transcribe waits for it) |
| `alt_text` | `_set_alt` | "both" re-run: the station's whisper text as the alternative | `_set_alt`: kept to compare, the text (AWS's) stays |
| `heard` | `_heard` | a radio ID (and P25 alias) heard on the air | the hub's radio registry learns it |
| `alarm` | `_call`, `_fm_emergency`, `_segment` (`_alarm_now`) | the emergency button: a P25 key-up trunk-recorder flagged (the call JSON's `emergency`), at the end of its call; an MDC-1200 / FleetSync emergency packet on a fireground channel (FG1, FG2) at the key-up (the live tap; id `FG1-live-<ms>`, no clip yet), then the finished transmission (`alarm_key`: the key-up's) with its clip; before speech-to-text | the emergency alarm at once (sizeup/cad/alarms.py, #128); its `traffic` event follows with the words and updates the same alarm. An older hub ignores it (the `traffic` event still carries `emergency`) |
| `activity` | another P25 system's ingest (#409) | key-ups on an encrypted talkgroup, per minute, with the radio IDs | counted (`radio_activity`); never a row, nothing recorded or decoded |
| `source_event`, `source_health`, `source_seen` | the incident-source runner (`sizeup/sources/runner.py`) | an external feed's event, its health, the ids still in its snapshot | [Incident sources](#incident-sources-external-cad-feeds-paging-as-the-backup-297); a `source_event` that couldn't be applied is retried |

Clips go as 8 kHz mono WAV (already band-limited to 300-3300 Hz, so nothing audible changes; half
the upload). Each event has a `seq` from the station's outbox; the hub remembers the last one applied
per outbox `epoch` (in `hub.sqlite`), so a retried batch is applied once, and pages / transmissions are
also keyed by their ids.

**A seq is never handed out twice under one epoch.** The outbox runs WAL with `synchronous = NORMAL`, so a power cut
can set the file back past seqs the hub already has. Each opener leaves a marker in the file (a synced commit) and
takes it out when the station stops in order. A marker found at start that is nobody's (another boot, a process that is
gone, a copy taken while open) gets the file a **new epoch**: the hub counts it from the start, and the few events it
had but had not acked are applied again (keyed by id), never skipped. One fsync per start, not one per event.

**The outbox's own damage never stops the station.** A row it cannot read back (its data not JSON, its audio stored as
text) goes to the quarantine as `unreadable` and the rest go on. A file SQLite cannot open is moved aside (kept as
`outbox.sqlite.unreadable-<time>`, with its `-wal`) and a new outbox starts. Both are in the log and a hint on Health.

**An event the hub refuses never blocks the rest.** The hub skips an event it can't parse or apply and lists it in its
answer (`rejected: [{i, seq, type, reason, error}]`). `reason` is `malformed` (a bad id, data that isn't an object, a
source error: it never applies) or `apply_failed` (it may apply once the hub is fixed). It is listed again if the
station resends the post. The hub refuses a whole batch only when it can't read it: `413 {reason: too_large,
max_bytes}` or `400 {reason: bad_json | bad_batch}`.

The station treats 400 / 413 / 422 as "refused for good", except `400 bad_json` first: the station always writes JSON,
so the body was damaged on the way (a restart once cut an upload mid-body, #1110). A batch of two or more events with
no quarantined copy in it goes again whole and unchanged once, at once (never a wait: every event behind it, a new page
too, would wait with it); then it is split as below. The hub never parsed it, and it skips any event at or under its
cursor, so a resend never applies an event twice. A body the hub got cut short is `408 incomplete_body` (#1111),
retried unchanged like a 5xx: never split or quarantined.

- It splits the batch in halves (by size too, for a 413) until the refused event is alone. Everything behind it goes
  on in order.
- Before it quarantines anything, it checks that the hub takes an empty batch. A hub that refuses everything is an
  outage: every event waits as before.
- An event too large only because of its clip goes without the clip (the station keeps the clip).
- The refused event moves to the outbox's quarantine table with the hub's reason and error, kept across restarts. Over
  500 rows the oldest non-critical go; over 50 MB of clips the oldest clips go (the rows stay); a clip over 8 MB isn't
  kept.
- A page, its text, an alarm or a `source_event` (not one the hub calls malformed) is critical: it is sent again as a
  new event after 10 min, 30 min, then hourly, for 8 tries or 24 h, then "stuck" until a person drops it. Any other
  event refused as `bad_json`, a recording too, is sent again the same way (never its fault, never stranded): a
  warning on Health with its next try while it has tries, critical once stuck. At most 100 of those are being sent
  again at once (the oldest beyond go stuck, said in the log), and a stuck one may go to keep the quarantine at 500
  rows (the station's own store keeps its clip). A copy sent again goes as a new event, so it can reach the hub after
  later events (a late `retext`, `heard` or `activity`; the hub handles a late one).
- A `source_event` is a snapshot. A quarantined one is dropped once the feed has sent a newer report of the same event,
  and the hub ignores a report more than 2 min older than the one it applied (`source_reports.seen_at`; within 2 min
  it is applied, so the station's clock stepping back never drops a newer one). A copy the quarantine sends again
  carries its `qid`, and the hub applies it only over an older snapshot, however close (a newer one may have come from a
  build that didn't note it in `source_latest`). The cost: a re-sent copy that was in fact the newer one, behind only
  because the station's clock stepped back, is dropped too, and the hub keeps the older report until the feed changes.
- An alarm the hub takes too late to raise (`alarms.MAX_AGE_S`, 30 min) stays as "late" for 24 h, then clears.
- A page event whose `page_text` came first still brings its clip.

Health shows **Station event rejected by hub: *type*** (`rejected:<type>`, critical) for those, **Station alarm
delivered late, not raised** for a late alarm, and a warning for other types for 24 h (`rejected_minor:<type>`: muting
it never hides a critical one). A stuck or late one has **Dismiss** on Health (admins; `POST /api/cad/health/dismiss`,
audited): the station drops those. `sudo sizeup-station quarantine` lists them; `... drop ID` (or `drop all`) drops
one, with any copy queued to go again.
5xx, network errors and refused tokens are retried as before, with backoff. Older releases on either side keep
working: an older hub's bare 400 is split the same way, and an older station ignores `rejected`.

**The speech-to-text input** (`sizeup/cloud/sttinput.py`). Each transmission's and page's exact whisper input
(`radio_voice(audio, deemph=<FM>, nr=False)` at 16 kHz, int16; FM de-emphasis already applied; a page's voice without
its tones) goes to the hub too, as lossless FLAC (`sizeup/cloud/flac.py`, numpy only), on a lane of its own:

- `App._stt` only queues a reference to the audio. One low-priority thread (`hub-stt-input`) makes the FLAC, so a radio
  thread never waits. Its queue is bounded (200 items, 600 s of audio, about 77 MB: the frames are float64 and are kept
  as they are, since the FLAC must be whisper's input bit for bit); when it is full the input is dropped and counted.
- **Where it is made** (#677, `sizeup/cloud/sttencode.py`): about 40 ms of CPU an audio-second on the station's i5,
  so never at the station's own weight. A thread (or child) of sizeup-station competes at its `CPUWeight=500`, above
  whisper's 100, whatever its niceness. So by default (`SIZEUP_STT_ENCODER=auto`) the station hands each clip to the
  `sizeup-stt-encode` service (`python -m sizeup.cloud.sttencode --serve /run/sizeup-stt-encode/encode.sock`: same
  user, no privilege, its own cgroup at `CPUWeight=10`, `Nice=19`: `deploy/station/systemd/sizeup-stt-encode.service`,
  installed and started by `install-linux.sh`, `PartOf=sizeup-station.service` so both always run the same release,
  #709; `MemoryMax=1G`: a 300 s clip peaks at ~420 MB while it is made, plus 4 connections' 40 MB frames;
  `OOMScoreAdjust=500`, `ProtectSystem=strict`, `PrivateDevices=yes`, `RestrictAddressFamilies=AF_UNIX`). Where that
  socket isn't there (a station not updated yet, the service restarting, macOS, the tests) the station's own thread
  makes them, as before, and looks for it again every 10 s for 5 min after the station starts or the worker dies, then
  every 5 min. The station's status says which (`stt_input.encoder`: `service`, `process` or `thread (<why>)`), and
  the worker's state (`stt_input.worker`: `ok`, `slow`, `unhealthy`, `dead` or `thread`, with what was said of it):
  Health's "STT encoder" row (Outbox and system: terse, the detail on hover), so a wedged but alive service is seen.
  The bytes are the same either way.
  - The socket is 0600 in a 0700 directory, and each side checks the other's uid (`SO_PEERCRED`; elsewhere the
    socket file's owner). No pickle: fixed frames, a JSON header (`proto`, `op`, `rate`, `samples`, `dtype`) and the
    raw float64 (or float32) samples one way, the FLAC the other, a frame at most 40 MB, refused from its 8-byte
    lengths and its header before the samples are read.
  - A hello carries a hash, made at import, of the code that makes the bytes (`sttencode`, `sttinput`, `flac`,
    `stt`), numpy's version and Python's: a worker of another release refuses, and the station's helper thread makes
    them until the service restarts with it (it is `PartOf=sizeup-station.service`), said once. The service takes at
    most 4 connections, each closed after 5 min of silence.
  - **PRE and FIRE never go to the worker**: the encoder thread makes them at once, on the station (small and cheap).
    NORMAL and LOW go to a helper thread, one in flight on one connection, so nothing the worker does can delay a
    page or fire traffic.
  - **Slow** (no answer in 30 s + 4 s an audio-second, at most 120 s): the helper goes on waiting on the same
    connection; the clip is never sent again, so never encoded twice. After 3 such waits in a row, or 10 min without
    an answer, the worker is **unhealthy**: NORMAL and LOW wait queued, subject to the priority eviction, never made
    on the station for it, until it answers again. A **dead** worker (not there, refused, reset): the helper makes that
    clip; 3 in a row, the helper makes them for 5 min. Each change of state is logged once. `stop()` shuts the socket,
    so it returns at once.
- **Held while whisper is behind on live traffic** (`Transcriber.behind_live()`): the oldest clip of a live class
  (`URGENT`, `HIGH`, `LIVE`; never a context talkgroup's, kept up to 15 or 30 min by design, nor a re-run's or the
  catch-up's) has waited more than `stt.BEHIND_S` (120 s). `PRE` and `FIRE` are never held. `NORMAL` and `LOW` wait,
  bounded and with their priorities, and drain highest first once whisper has caught up, or after 5 min of one hold
  (`stt_input.held`). Any error asking it: not held.
- The FLAC waits in the outbox's `stt_inputs` table. It has its own budget (30 % of `outbox_max_mb`) and is dropped
  before any clip. Its order is an index (`stt_inputs_order`): a batch picks its rows from the index and reads each
  FLAC on its own, so an event's `add()` (the emergency button's too) never waits on the lane.
- **Priority** (#677, `App._stt_lane`, from whisper's own classes in `_stt_priority`):

  | | what | whisper's class |
  |---|---|---|
  | `PRE` | pages; another system's talkgroups of the `alert` tier (PD dispatch) | a page; `CONTEXT` / `CONTEXT_FALLBACK` |
  | `FIRE` | our fire traffic: Fire/EMS 15 (`tg:307`), the firegrounds | `URGENT` |
  | `NORMAL` | the airband and other live traffic | `HIGH`, `LIVE` |
  | `LOW` | a context talkgroup of another tier, one not on Main | `LOW` |

  The encoder makes the highest first. The lane sends the highest first; within `PRE` and `FIRE` the fresh ones
  (queued within 5 min) go before the stale, so a fresh page isn't behind an outage's backlog; otherwise oldest first.
  Under pressure (a full encoder queue, the lane over its budget) the lowest goes first, the oldest within it: the
  airband never costs a fireground clip. A pre-alert one goes only when nothing lower is left, counted as
  `dropped_pre` ("· N pre-alert" on Health; a too long or failed one isn't counted there), and fire traffic's as
  `dropped_fire` ("· N fire"). The wire is unchanged.
- The `hub-stt` thread posts it to `POST /api/station/stt`, gzipped, about 256 KB at a time (small: a post already on its way when a page starts shares the uplink with it). It posts only while no
  event waits, so a page or a transmission never queues behind one. It posts only to a hub whose state answer lists
  `stt_input` in its caps; an older hub never gets them.

```json
{"v": 1, "station": "st-hq", "items": [{"n": 12, "id": "<clip id>", "kind": "traffic",
  "source": "FG1", "talkgroup": null, "system": "", "end": 1790000000.5,
  "stt": {"v": 1, "format": "flac", "input": "stt-src", "kind": "traffic", "rate": 16000, "samples": 48000,
          "audio": "<base64 FLAC>"}}]}
-> {"ok": true, "stored": [12], "refused": []}
```

- A page's item has `label` in place of `source` / `talkgroup` / `system`, and `voice_offset_s` in its `stt`: where the
  voice starts in its listening clip.
- The hub checks each one before keeping it. Its FLAC header must match the metadata's rate and sample count. It must
  be at most 300 s long and carry its MD5.
- The hub stores it as clip `<id>.src`, whenever it comes, before or after its event. The S3 key is
  `audio/clip/<yyyy>/<mm>/<dd>/<id>.src.flac`, with the clip's channel and retention. It is never served by
  `/api/audio`.
- The hub's engines read it with `HubApp.read_stt_audio(id, wait_s=...)`. `input` is `stt-src`, or `listening-8k` when
  only the listening clip is there.
- Drops are counted by reason (`queue`, `too_big`, `failed`, `outbox`, `refused`). Health shows them under Outbox:
  "STT inputs dropped".
- **Arrival delay** (#677, `sizeup/cloud/sttarrival.py`). The hub measures each STT input against its event, on its own
  clock: stored minus applied, in seconds. It is negative when the STT input came first. Each clip counts once; one
  whose other half never comes within an hour gives no sample. The samples go into the station metrics as kind `stt_in`
  (the subject is the channel, with `delay` and `kind`), rolled up hourly as `stt_delay`, with p95. They are written
  on the metrics-backup thread every 30 s, never in a station's request; a standby drops them. Health has "STT input
  arrival (hub)": p50 / p95 over 1 h and 24 h per kind and per channel. The Signal tab graphs it under each channel.
  A talkgroup with no signal metrics of its own gets a card with that chart only.

**Station → hub, latest wins** (`POST /api/station/state`): who is talking now and a page going out now
on South 2 (`paging`: each tone pair as it decodes, then "voice", then ended for 4 s once the page is
built; sizeup/radio/livepage.py), pushed the moment it changes (sub-second; re-sent every 2 s while
someone talks or a page goes out; the hub drops a snapshot older than 8 s; a hub from before ignores
`paging`, a station from before sends none),
and every 5 s the station's radio / SDR / STT / voice rows, SDR switches, re-run progress, outbox
size and its version (also the heartbeat). The talkgroup list goes every 30 s or when a switch
changes. The hub answers `{ok, build}`: its own build, which the station follows
([Station updates](#station-updates-it-follows-the-hubs-build)). Beside `at`, every post carries `boot_id` (Linux's
boot id; null elsewhere, and with no state folder to keep the count in) and `wall_steps`: how often the wall clock stepped by more than 5 s against the boot clock
in this boot (sampled every second; #788's 2-5 % drift and ~2 s corrections never count). It is kept across a restart
of sizeup (`wall_clock.json` beside the outbox, with the clocks' offset: a step while sizeup was stopped counts too),
so it never goes down within one `boot_id` unless those saves fail (logged, and a note on Health); a reboot starts
it from 0. `at` and the count come from one reading, so a post right after a step carries it. For judging the clock skew (#773, #776); the hub does not read them yet
(sizeup/cloud/wallclock.py).

**Hub → station, jobs** (`GET /api/station/jobs?wait=25`, the station's long poll; the answer comes
back as `POST /api/station/jobs/<id>`), handed out once, dropped if not picked up in time:

| job | from | the station | if the station is offline / slow |
|---|---|---|---|
| `tts` | a dispatch / preview / upgrade on the hub when Polly failed (`Cad._render_hub` → `_render_remote`), or always with an engine other than `polly` | renders it with `render_dispatch` and its Kokoro (`say` as its fallback), returns the WAV | at once (offline) or after 20 s: **text only**, the note says why: "Voice unavailable — Polly: AccessDeniedException: …; station offline since 14:02: text only" (or "didn't answer in 20 s"); never a hung request |
| `call` `set_mode`, `set_talkgroup`, `set_talkgroup_group` | the hub's SDR / talkgroup switches | runs it, returns its own refusal if any | the switch is refused with the reason ("station offline since 12:03") |
| `call` `retranscribe` | Re-transcribe on the hub for a channel on the local model (one on "aws" runs Amazon Transcribe on the hub's clip; "both": AWS here, this for the alternative, args `[ids, true]`; AWS unavailable: here, said in the result), or Amazon Transcribe failing for a clip the station didn't run whisper on | queues it; new text comes back as `retext`, then always a `rerun` (changed / same / failed) | refused: speech-to-text runs on the station (a failed AWS clip then says "transcription failed"; a re-run ends "failed: ...") |
| `call` `set_channel_prefs` | Settings > Radios > Channels on the hub, or the station reporting other choices than the hub's (`channels.sig` in its state) | applies the whole map + whether AWS can take audio now, keeps it (its own Settings overrides, audited as "hub"), reports `{prefs, aws, sig}` | sent when it's back: the Channels card says "Station offline ...: these apply when it's back" |
| `call` `emergency_all_clear` | an alarm's **All clear** on the hub (`Alarms.all_clear` → `HubApp._all_clear_sent`, in the background) | closes its emergency window for that talkgroup and radio (`App.emergency_all_clear`) | logged on the hub; the station's window then ends on its own (`[p25] emergency_window_min` after the last emergency key-up). A station from before refuses it the same way |
| `call` `transcribe_now` | Amazon Transcribe couldn't (failed, timed out: #195) | whisper on that clip at live priority | "transcription failed" on the row |
| `call` `catch_up` | the hub's [catch-up](#speech-to-text-per-channel-whisper-on-the-station-amazon-transcribe-on-the-hub) of shed clips | whisper, under every other class, at most 10 clips a call | counts for nothing; a station that refuses it isn't asked again for 10 min |
| `call` `set_adsb_receiver` | Settings > Radios on the hub (`POST /api/adsb-receiver`) | names or releases the ADS-B dongle | refused with the reason |
| `call` `sources_poll_now` | a pre-alert on the hub | its feed adapters poll now, within their own limits | nothing: they poll on their schedule |
| `call` `reception_post`, `reception_sample_b64` | a reception test from Settings > Radios (#410, [docs/reception-test.md](reception-test.md)) | runs it; a captured call to listen to (never stored on the hub) | refused with the reason |
| `sources_reset` | an admin's Reset on Settings > Station > Health (`POST /api/sources/reset`, one per source per 5 min) | queues the adapter's `reset()` for its own thread | refused with the reason |

**Station → hub, live, never queued**: `POST /api/station/aircraft` ([our ADS-B
receiver](#our-own-receiver-on-the-station-235)) and `POST /api/station/vessels` ([docs/vessels.md](vessels.md)). **In
batches from a spool of its own**: `POST /api/station/logs` ([Station logs](#station-logs-cloudwatch)). `GET
/api/station/hello` tests the token; `GET /api/station/status` is the deploy check's read-only view. All take the
station's bearer token.

**The emergency window** (#128, 2026-10-14). trunk-recorder records every talkgroup (`recordUnknown`, every
row of `talkgroups.csv` mode `T`); the **station** drops the calls of a talkgroup whose Record switch is off
(`App._call`). The P25 emergency button opens a window there: every call on its talkgroup, and every call of
the radio that pressed it on any talkgroup, is kept until `[p25] emergency_window_min` (10) after its last
emergency key-up, Record off or on; another emergency key-up extends it. The hub opens the same windows from
the alarms (to show "Recording until 20:09 (emergency)" on the alarm, the strip and the Radio view's talkgroup
head) and sends All clear to the station. Acknowledge (seen) leaves the window running; All clear (resolved)
ends it. Calls kept only by the window carry `kept: "emergency"` (the row says "kept: emergency window").
Windows live in memory: a restart of the station forgets an open one. An emergency call's own trunk-recorder
JSON is kept in `captures/emergency/` on the station (90 days) and its contents ride with the flagged
transmission to the hub (`radio_traffic.evidence`).

Settings, run cards, units, radio IDs and every CAD record stay on the hub. The station has no CAD
pages of its own ([the station page](#the-station-page)).

## On screen

* Hub, Settings > Radios, Receivers: a **Station** row ("3 s" / "offline 12:03"; the tooltip says "connected, last
  seen 3 s ago" or "offline since 12:03:41", and the station's version: "up to date (abc1234)",
  "updating ...", "update to abc1234 failed (...)"; the word says "updating" / "update failed"), then the station's rows as it reported them. Offline,
  those rows turn *unknown* with what they last said: never a stale "ok". The SDR switches only show
  while the station is connected. A dongle whose job the station gave it by itself (`[radio]
  auto_assign`, deploy/station/README.md) reads "· FG1 · auto" (the row's `set_by`: "person", "auto",
  or missing from an older station, which then shows no "auto").
* Hub, CAD header: "Station connected" / "Station offline 12:03". No health banner under it, for anyone
  (#203): the station health alerts are on the admins' Settings → **Station → Health** ([Station health and
  alerts](#station-health-and-alerts)); for an admin the Station row opens it.
* Station page, Radios, Receivers: a **Hub** row (connected, or offline with how many events are waiting;
  "not sending" when forwarding is on without a token; its version against the hub's, as above). Its header: the "Hub connected" / "Hub
  unreachable" / "Not forwarding" pill and a link to the CAD on the hub. Settings: the last contact
  and what waits in the outbox.
* An all-in-one machine forwarding from Settings → Station → Hub link: the same Hub row, and on its
  `/cad` the pill and the banner with the hub's URL. They go when forwarding is switched off and come
  back when it's on.

## Failure behaviour

| what fails | what happens |
|---|---|
| Internet / hub down | The station runs on as all-in-one. Events wait in `state/outbox.sqlite` (committed as they happen) and go up in order when the hub is back, also after either side restarts. The hub shows "Station offline since ...". |
| Outbox grows huge | Over `outbox_max_mb` of queued audio, the speech-to-text inputs go first (the hub transcribes the listening clip instead), then the oldest clips (the event stays, marked); transcripts, pages and radio IDs are never dropped. |
| A batch is delivered twice | Applied once (seq per epoch, ids). |
| One event can't be applied | Logged and counted in the Station row; the ones behind it still apply. |
| Station offline during a dispatch | Text-only dispatch with the reason, immediately. |
| Station slow to render | After 20 s, text only; a late answer is discarded. |
| Hub redeployed | A hot/cold handoff ([Deploys](#deploys-the-hotcold-handoff)): the new task waits warm beside the old one, which drains, puts its last changes in S3 and hands over. The page shows "Reconnecting… (update in progress)" for the drain plus the takeover (about 35–60 s, see "What a person sees" under Deploys) and carries on; the station retries within seconds. Nothing written is lost (every change is confirmed in S3 before the lock is released). Lost: the in-memory "talking now" and station status (back within 5 s), a tones-only page waiting for its separate voice transmission. Received clips survive (in `audio.sqlite`: [Audio retention](#audio-retention)). The new app serves the CAD at once and reads the map layers' caches (already restored by the standby) in the background: each layer says "loading" for a few seconds. A hub that crashes: the lease runs out in 35 s and a standby (if any) takes over; else ECS starts a task that restores cold (as before: minutes). Either way a crash (not a deploy) loses up to ~30 s of the newest writes: [How often the replica is written](#how-often-the-replica-is-written). |
| Clocks differ | Transmission times are the station's clock; the hub warns in the Station row above 5 s. Keep both on NTP. |
| Late delivery | Events that arrive after an outage are applied as they arrive: the monitor lists traffic loose (it files under no incident); the CAD links by the transmission's own time. |
| A station update doesn't come up | Switched back to the release that ran before within 90 s; that build isn't tried again until the hub moves on. The Station row says "update to ... failed". |
| A station update fails its preflight | Never switched to: the station keeps running, untouched. Same report. |
| The station goes quiet, falls behind, a dongle or program stops | An alert: Settings → Station → Health (admins), log, push to the status topic, a recovery notice when it's back ([Station health and alerts](#station-health-and-alerts)). |

## Station updates: it follows the hub's build

The Linux station (deploy/station/README.md "Updating") runs exactly the commit the hub runs:

* The hub's image is built with `SIZEUP_BUILD` = the full git sha (`.github/workflows/deploy.yml`);
  `/healthz` and every `POST /api/station/state` answer carry it. No build (a local hub): stations
  do nothing.
* The station (`sizeup/cloud/autoupdate.py`, `Watch`) writes that build to
  `/run/sizeup/update-wanted` once the hub has said it for 30 s. That file is all the sizeup user
  does; `sizeup-update.path` starts the root updater outside the sizeup process.
* The updater only takes a commit that is on `origin/main`; builds it **beside** the running one
  (`/opt/sizeup/releases/<sha>`: the code, its venv, as hard links when the requirements didn't
  change; trunk-recorder / whisper.cpp / rtl-sdr only when their pins changed); preflights it
  (imports, the config, the databases in a scratch dir, the units, the programs); waits for the moment
  to switch (the hub's build held still 10 min, so a burst of deploys is one restart; no page, dispatch,
  carrier or talker; few transcriptions waiting; at most 45 min behind, or at once for an urgent build:
  deploy/station/README.md "Updating"); swaps
  `/opt/sizeup/current` by rename and restarts once; and swaps back if `/healthz` doesn't answer with
  the new build within 90 s. A failed build is not tried again until the hub moves on. 3 releases kept.
* A commit that changes nothing the station runs (docs, tests, CI, the hub's files) doesn't restart
  it: the station counts as up to date with it. A build that breaks for a passing reason (apt lock,
  network, disk) is retried after 5, 15, 60, 60 minutes, then recorded as failed.
* Paused: `sizeup-station autoupdate off`, `[station] auto_update = false`, a station on another
  `--ref` than main, or one installed from a folder. The hub out of reach: the station stays put.
* What it did goes up in the station's status (`version`: its build, the updater's state, last
  result, recent failures) and shows in the hub's Station row (above).
* Nothing heard is lost across the restart: the outbox is on disk (`state/outbox.sqlite`, committed
  per event) and goes up first. whisper-server runs as its own service on the station, so an update
  doesn't reload the model; trunk-recorder still restarts with sizeup (#71).

## Station health and alerts

> "make it so we are aware/know when the station is updated/not, if it's behind, etc, so we know if/when we
> push changes if there are issues… add some better healthchecking" (user, 2026-10-13; GitHub #79, #35)

The hub watches the station (`sizeup/cloud/health.py`) from what it already sends: every 5 s the station's
state post carries its radio and SDR rows, its version and the updater's last result, its outbox, and now
`health`: this machine's CPU (Linux; the load average elsewhere), memory, disk, temperature (where the
machine has a sensor), when sizeup and the machine last started, and each radio program as it really runs
(each dongle's job, trunk-recorder, whisper). A station from before this sends no `health`: the hub then
works from the rows alone and the panel says so.

**Alerts.** Each has a text, a severity, a start time, and clears by itself with a recovery notice:

| alert | when | severity |
|---|---|---|
| Station silent | no state post for `silent_min` (3 min); after a hub restart, 3 min with no station at all | critical |
| Station behind the hub | on another build than the hub's (behind, still updating, paused, failed) for `behind_min` (15 min); a docs-only build the station recorded as equivalent is not behind | warning |
| Station update failed | the update to the hub's build failed or was rolled back (critical when the rollback failed too); the text has the updater's log line | warning |
| SDR gone | a dongle the station had isn't plugged in / not found | critical |
| Duplicate dongle serial | two or more dongles on the station share one serial (#242: a new dongle on its factory `00000001`): "Two dongles share serial 00000001 (indexes 1 and 4): sizeup can't tell them apart. Fix: sizeup-station sdr-serial 4 <new-serial> ...". Nothing of ours (a job, trunk-recorder, readsb) opens that serial until one is renamed ([the station's README](../deploy/station/README.md#two-dongles-one-serial)) | critical |
| *job* not running | a dongle's job (a channel) isn't running for 60 s (a restart or a switch is quicker); one dongle per channel: each channel | critical |
| Speech-to-text down | whisper-server not up for `down_min` (2 min) | warning |
| trunk-recorder down | trunk-recorder not up for `down_min` while its dongle job is on | critical |
| *channel* stuck open | the squelch open without a break (#116's `stuck`, 2 min) | warning |
| P25 trunk silent | trunk-recorder running but no call on **any** talkgroup for `p25_silent_min` (20 min; `p25_silent_night_min`, 60 min, for a silence that reaches 00-06; longer when the system's learned gaps say so), or trunk-recorder losing the control channel (decode rate under 2/s) for 2 min (below) | critical |
| Station's events backing up | the oldest event waiting on the station is `outbox_min` (5 min) old: it couldn't reach the hub. The hub can't see that while it happens, so it shows when the station is back, from the age of the oldest event it reports, and clears as it drains | warning |
| Station event rejected by hub: *type* | a page, its text, an alarm or an incident source's event the hub refuses for good (or another type refused as `bad_json`, once stuck after its tries; a warning while it is still sent again), held in the station's quarantine ([What flows](#what-flows)): sent again every 10 min to 1 h, then stuck until `sizeup-station quarantine drop`; "Station alarm delivered late, not raised" for one taken too late | critical |
| Station event rejected by hub: *type* (other) | another type refused, for 24 h after it was refused (`rejected_minor`) | warning |
| Station disk full | over `disk_pct` (90%) full; critical from 97% | warning |
| Speech-to-text behind | the station's whisper queue: its oldest clip that matters (not a shed context clip) waiting 10 min; one episode until it has been under 2 min for 15 min. Pushed once, when the oldest has waited 20 min | warning |
| ADS-B receiver down | the station's decoder down for `down_min` ([our receiver](#our-own-receiver-on-the-station-235)) | warning |
| Amazon Transcribe failing | its breaker on the hub is open (AWS's reason: timed out, AccessDenied, credentials, throttled, billing); the AWS channels run the station's whisper meanwhile | warning |
| Amazon Transcribe at 80 % of monthly limit / monthly limit reached | this month's cost against `aws_monthly_limit_usd` | warning / critical |
| Replica corrupt / not verifiable: *file* | the supervisor's last check of a replica ([Replica checks](#replica-checks)); shown here, pushed by the supervisor | critical |
| Litestream too old | the image's Litestream is older than 0.5.18 | warning |
| Takeover checks skipped | `SIZEUP_HANDOFF_SKIP_REPLICATION_CHECKS=1` is set ([the override](#the-operators-override)) | warning |

The last five are decided on the hub's own data, whether the station reports or not.

While the station is silent (or before it first reports after a hub restart) the other alerts keep the
state they had: nothing starts or clears on old data. **Per-channel silence** is a hint, not an alert: each
channel's gaps between transmissions are learned (the last 200, kept across redeploys), and a channel quiet
for 3 times its usual gap for that time of day (90th percentile) and at least 30 min says so in the panel:
"nothing heard for 2 h (last heard 13:05); at this time of day it usually hears something within 25 min". That
holds for every conventional channel (FG1, FG2, South 2, HPN Tower) and every main talkgroup (`tg:307`, from the
station's `health.heard`): never an alert, never a push (#258: fireground is quiet for hours, HPN Tower closes
23:00-06:00, Fire/EMS 15 can be quiet for an hour). Each gap is also filed under the part of the day it started in
(00-06, 06-12, 12-18, 18-24, station time); the usual gap is the 90th percentile of that part's gaps (the whole
day's while it has fewer than 10), and for a silence that spans several parts the largest of them.

**The whole P25 system silent is the alert** ("P25 trunk silent", critical). The P25 job's row hears a call on
any talkgroup trunk-recorder writes, so its last call is the system's:

* no call on any talkgroup for `p25_silent_min` (20 min) by day, `p25_silent_night_min` (60 min) for a silence
  that reaches 00-06. With 30 gaps of the system learned, 4 times its usual gap for that time of day when that is
  longer (a station that records few talkgroups), never shorter: a county system with dozens of talkgroups doesn't
  go 20 min without a call by day, and the control channel (next) catches a fast outage;
* the control channel lost: trunk-recorder logs "Control Channel Message Decode Rate: N/sec" every 3 s while it
  decodes under its warn rate, and retunes under 2/s; the station follows its log (`sizeup/radio/recorder.py`
  `ControlChannel`) and reports a run under 2/s (`health.recorder.cc`); 2 min of it is the alert at once;
* only while trunk-recorder runs (down is the trunk-recorder alert) and the station reports; a trunk-recorder just
  back up gets the window to hear a call; it clears at the next call (or the control channel decoding again).
  "P25 trunk silent 25 min: no calls on any talkgroup since 13:05 (trunk-recorder running): check the P25
  dongle/antenna, control channel (alert past 20 min)".

`[alerts] main_channels` (#242's per-channel silence alerts) is no more: an older config with it still loads, and
it changes nothing.

**Where they show.**

* Settings → **Station → Health**, admins only (#203: "we dont need things like that shown to other people"): one row
  per alert, critical (red) first, with its severity, start time and how long, where, and whether it was
  pushed (a recovery notice follows one that was). Never a banner under the header on `/cad` or `/monitor`,
  and nothing of it in the state push: a dispatcher or a viewer neither sees nor receives it.
* The hub's log: `health: ALERT ...` once when it starts, `health: cleared ...` once when it clears.
* A push to the alert topic (below): at most one per alert per `repeat_min` (15 min), plus its recovery
  ("Recovered: ..."); an alert that came back within the 15 min shows on screen at once and is pushed when
  the 15 min are up if it is still on. The title says who and where (`sizeup/notify.py` Who), e.g.
  "Station silent 4 min · Port Chester FD · last heard 14:32", "South 2 not running · PCFD · SDR 101 on South 2";
  the push opens the panel (with `[cloud] public_url` set). A critical alert still on is pushed again every
  `remind_min` (180 min; 0: never), titled "Still: ..." (#547: "P25 trunk silent" was pushed once in 22 h); a muted
  one isn't, and its "Recovered" says how many reminders went. A push ntfy didn't take is tried again after 1 min
  (3 times at most), as the same push: a lost first push is no longer followed only by the "Still:" 3 h later.
* **Dispatch coverage lost (`cover:<job>`, urgent).** Fire/EMS 15 (the county P25 job, trunk-recorder) or a paging
  channel (kind `paging`: South 2) not running or not heard for 5 min in all within the last 10 min (5 min straight,
  or flapping / crash-looping), whatever the cause (its dongle gone, trunk-recorder down, "P25 trunk silent": no call
  or the control channel lost, an antenna group short, no audio #703, its job down, or its dongle held by another app:
  "Fire/EMS 15 down 5 min: SDR held by shortfinal", switch it Off there): one push at ntfy priority 5 ("urgent", the
  level a phone can let through Do Not Disturb), "Fire/EMS 15 down 5 min: SDR V4 gone", then "Still: ..." every 30 min
  while it lasts (not `remind_min`), and "All clear: Fire/EMS 15 back" (priority 4) only once it has run again 2 min
  without a break. Its causes are pushed as before until it fires ("SDR gone" at once), and from then on said by it.
  "P25 trunk silent" counts from its own start, so it is pushed when it comes on (20 min without a call by day).
  The station silent is one such alert for all its dispatch jobs (`cover:station`, "Fire/EMS 15, South 2 down 5 min:
  station silent", "All clear: station back" once it has reported 2 min straight); "Station silent" itself stays on
  Health and isn't pushed. Back from silent, a job already lost before it carries on at once; one only "starting" on
  the first posts back gets its 60 s. Only the station update's **switch** doesn't count: the updater's phase `switch`
  (state.json, from the switch until the result: services stopping and restarting), and 5 min after it ended, 10 min
  at most; the 5 min start after it. Its build and the staged wait for a quiet moment do count: the radios keep
  running. (The first update to a release with phases runs on the old updater: that one switch isn't known.) The
  counting survives a hub restart. 2026-11-24: Fire/EMS 15 and South 2 lost ~6 h, and the pushes were the usual
  priority 4 ones.
* **Dispatch channel Off (`off:<job>`).** Fire/EMS 15 or a paging channel that no dongle runs: "South 2 Off (set by
  person)" on Health and one push (priority 4); "(no dongle runs it)" after a swap that left the old dongle removed
  and the new one Off; set Off by auto: urgent, as dispatch lost.
* Alerts and 24 h of their history are in `hub.sqlite`: a redeploy neither forgets an alert nor pushes it again.
* **Flapping (#340).** "Recovered" is pushed only once an alert has stayed clear 15 min (30 min once it came back 3
  times within an hour). Back before then, it is the same episode: no second push, no "Recovered", one row in the
  history. A push for a flapping one says so ("flapping, back 4× in 1 h"); its "Recovered" says how often it came
  back. E.g. an ADS-B dongle that wedges every 15 min for hours: one push, then one "Recovered" once it settles.
  While an alert's hold (e.g. down_min) is counting it again, it isn't clear. A pushed warning back as critical
  (disk 92 % -> 98 %) is pushed again at once.
* **Muted (#340).** Settings → Platform → Alerts → Pushes → Mute alerts (admins): each alert kind (ADS-B, whisper,
  channel jobs, P25 trunk silent, station silent, dispatch coverage, hub errors ...), until unmuted or for 1 h / 24 h /
  7 days (station silent, P25 trunk silent, channel jobs and dispatch coverage: for a time only). Muting a cause
  ("P25 trunk silent", "SDR gone" ...) doesn't mute our dispatch lost: to silence dispatch-lost pushes, mute "Dispatch
  coverage" (the list's hover says so). Planned dongle work: mute "Dispatch coverage" for the time it takes (two
  short swaps within 10 min count together as 5 min of 10); muting "Station silent" mutes the station's ("station silent"). A muted alert
  still shows on Health ("Muted", and the muted kinds in its header); it isn't pushed. One pushed before it was muted still gets its "Recovered". Audited as
  System. Default: none.

**The panel:** Settings → **Platform → Health**, shown to platform admins on the hub (also the Station row in
Settings → Platform → Stations → Receivers; the old links `#settings/health`, `#settings/system/health` and `#settings/station/health` land there: settings.js `S_LEGACY` maps every old `#settings/...` hash): links
to Push notifications and Amazon Transcribe's row in Data sources, then the alerts now, the hints, then the station (connected, last state post,
clock difference, sizeup and machine up since), the version (station and hub builds, the state, the last
update with its timings and log line, failed builds), the outbox and the system (CPU, load, memory, disk,
temperature), the programs (whisper, trunk-recorder), each dongle (plugged in, job, running, restarts),
each channel (state, last heard, quiet for, its usual gap, squelch open / stuck, quieting, restarts, hint),
and the alert history of the last 24 h (started, recovered, how long, where, whether it was pushed).
`GET /api/cad/health`: admins only (`sizeup/cad/api.py` `ADMIN_READS`; a 403 for a dispatcher or a viewer),
polled every 5 s while the tab is open and not otherwise.

### What each Health row means

Settings > Station > Health (`static/health.js`), top to bottom. A row with nothing to show is left out.

| Row | Shows | Look here when |
|---|---|---|
| New dongles | "New dongle *serial* seen — use it for *jobs*?": Use it, Not now ([A dongle swapped for a new one](#a-dongle-swapped-for-a-new-one)) | a dongle was replaced |
| Alerts now | each alert that is on: severity, since when, where, pushed or muted | anything is red |
| Hints | a channel quiet for longer than usual, a squelch opening on noise, context clips shed, the police budget used up | never pushed: read with the Channels row |
| Incident sources | each source's tier, state (ok, backing off, failing, stale), reason, last report, which one is the acting primary; each source's lead over paging; reports a feed no longer lists | the console pill says "Paging primary" |
| Feeds | feeds with a fallback (MTA TrainTime, else GTFS-realtime) and the phone pre-alert (Tapout; "not configured" until its topic is set): ok / fallback and why, last read | the trains look coarse |
| Intel | each rule pack's in scope / considered (24 h), and a warning row "Intel pushes: no intel topic set" (or "refused: same as the alerts or status topic") while pre-alerts have no topic of their own: never pushed | pre-alerts reach nobody's phone |
| Station | connected or offline, last state post, clock skew, sizeup and machine up since, host | "Station offline" |
| Version | station and hub builds, the update state, the last update with its timings and log line, failed builds, the adapter (with Reset when a source is failing) | after a deploy; "Station behind" |
| Outbox and system | events waiting and the oldest, clips dropped, CPU, load, memory, disk, temperature | "events backing up", "disk full" |
| Programs | whisper and trunk-recorder: state, restarts, down since | "Speech-to-text down", "trunk-recorder down" |
| ADS-B receiver (station) | the dongle, the decoder's state and cause, messages a second, aircraft, gain and bias-tee, the forwarding to the hub | "ADS-B receiver down" |
| Speech-to-text queue (station) | waiting by class, the oldest live clip, the pace, dropped / skipped / shed, and **Catch-up**: "4 waiting · 12 caught up (24 h) · 1 gave up · paused: …" | "Speech-to-text behind"; clips "Skipped: busy" |
| Amazon Transcribe (hub) | state, last answer, failing since and why, the breaker (closed, open until, half-open), waiting for AWS, counts, this month against the limit | "Amazon Transcribe failing", the budget alerts |
| Hub errors | the error rate, since the start, whether a push is on, the last notices, the top signatures | a "Hub errors" push |
| Replicas | each file: ok, corrupt, not verifiable, stale (no check for 3 leader intervals) or not checked (no check yet), when it was verified and by whom; unverified when Litestream was started again without a checkpoint of it; the task events of the last 24 h (failures, and every Litestream restart) | any replica push; before a risky deploy |
| Dongles | each dongle: plugged in, its job, running, restarts | "SDR gone", "*job* not running" |
| P25 trunk | the system's last call, the window in effect, the control channel's decode rate | "P25 trunk silent" |
| Channels | each channel: state, last heard, quiet for, its usual gap, squelch, quieting, restarts, hint | one channel seems dead |
| Alert history (24 h) | started, recovered, how long, severity, where, pushed | what happened overnight |
| Hub CPU | CPU by thread now / 1 h / since the start, "Profile 30 s" ([Where the hub's CPU goes](#where-the-hubs-cpu-goes-425)) | the hub is slow |

**The hub's own errors (#285, `sizeup/errwatch.py`):** the hub reads its own log (stdout and stderr, queued and read
on its own thread): error lines ("aircraft: OverflowError: ...", "aws transcribe ...: Connection: BlockingIOError:
...", "ERROR", "error:") and tracebacks (a chained one once). Each is counted under a signature of (source, type),
both from fixed lists: the source is a sizeup module or a known log prefix (else "hub"), the type a known exception
name (else "error"), so nothing a request or a message carries can be named in a notice. One signature more than 10
times in 5 min, or more than 100 error lines of any kind in 5 min, pushes one short notice to the status topic, e.g.
"Hub errors: aircraft OverflowError ×1,480 in 25 min · since 16:13": at most one per signature (and for the total) an
hour, then "Hub errors back to normal" once it has been at or under its threshold 15 minutes. What was pushed is kept
in `hub.sqlite` (meta "errwatch"), so a redeploy doesn't push a running fault again. Settings → Platform → Alerts → Pushes → **Hub error
alerts** (admins, the hub): on / off and the two numbers; Settings → Platform → Health: **Hub errors**, the rate and
the top signatures with their last message (admins only). The access log (`http ...` lines) is not counted.

### A dongle swapped for a new one

New dongles (new serials) put in for old ones leave the jobs on the old serials: nothing moves them by itself
(2026-11-25: hours without coverage). The station now says so (`sizeup/radio/replace.py`, `App.replace_offers`):
a dongle with a job, or in an antenna group, gone 60 s, and a new dongle plugged in with no job, in no group, not
switched Off by a person, not another app's (the shared claims), not out for no audio, that **fits** the gone one's
jobs: each frequency in its tuner's range (R820T / R828D / E4000 / FC0012 / FC0013 / FC2580: the tuner rtl_fm reported
on it, else its USB product, else taken as an R820T), HF only with direct sampling (Blog V3/V4), the sample rate the
job takes. Several gone and several new: paired by the same tuner, then the same product, then the USB port (or bus)
the gone one was on (`sdr_seen.json`); when that can't tell, each new dongle that fits is offered and a person picks.

- **Health** (New dongles) and **the console** (under the radio, like the new radio IDs): "New dongle *serial* seen —
  use it for Fire/EMS 15?". **Use it** (admins, `POST /api/sdr-replace`, in their activity) moves the gone dongle's
  job there, and its place in its antenna group (replaced, never added beside it). **Not now**: asked again in 6 h.
- **"SDR *x* gone"** names its job, says when a new dongle fits, and links to the dongle's row in Settings > Radios >
  Receivers (the push too). When the dongle leaves the station's config (Use it, a group saved without it) the alert
  clears as "SDR *x* removed from config (jobs now on *y*)", never "Recovered".
- A group's dongle missing for a day: a Health hint "*serial* missing 1 d: remove from group?" with **Remove**.
- **No question left**: a gone dongle whose job already runs on another dongle as that dongle's own (auto-assign gave
  it a replacement, or a person picked it) is not offered. A group's stand-in only covers: its gone dongle is offered.
- **Use it** that fails (the new dongle doesn't start the job) puts everything back: the job stays the gone dongle's,
  and an antenna group and its file are only changed once the job runs on the new dongle.
- **Auto-replace** (Settings > Radios > Receivers, *New dongles*, off by default): 60 s after the old one went, the
  hub moves it (`sizeup/cloud/dongleswap.py`), audits it ("auto-replace", Radios) and pushes "Auto-replaced SDR *x*"
  to the status topic, only when the station marks the offer `auto` (`App._auto_ok`), which needs all of:
  Fire/EMS 15 or paging; exactly one new dongle fits, and it fits no other gone dongle with a job (however long gone,
  Not now included); it is on exactly the USB port the gone one last used (no ports known, as on macOS: never; the
  port is a path, not the dongle: a hub moved or renumbered can put another new dongle on the old path, so this rule
  is only as good as the ports staying put); it first appeared after the gone one was last seen (`sdr_seen.json`
  `first`: an old idle spare never); the job runs on no dongle now (no stand-in, no auto-assigned replacement); the
  same tuner when both are known. The station checks it again before it moves anything. Anything less is asked.

### The alert and status topics (ntfy)

Pushes go to **topics of our own** on ntfy.sh, never Tapout's: the pre-alert ring topic pages the fire
crew's phones and the status topic is Tapout's own health feed. The refusal covers a derived **protected set** (the
`[prealert]` topics, the env topics, the Settings pre-alert topics, plus an admin "Protected" list in Settings >
Platform > Alerts > Pushes), checked in config, in Settings and by `sizeup/notify.py` before every request against the live set
(unreadable set: nothing is published). Under the derived set sits a static backstop (`notify.py`
`PROTECTED_SHA256`, `always_protected()`): the SHA-256 of a few names refused always, whatever was derived (nothing
yet, Settings unread, a caller that passes no set), in `topic_problem()`, in `publish()` itself, by the Notifier and
by the replica watch. Only hashes are in the code, never the names; the derived set stays the mechanism. The refusal is by
exact name: a topic of ours with "status" in it is fine. No topic: no push (banner and log only); that is
the default.

Three kinds (`sizeup/notify.py` `route()`):

| Kind | Setting (hub: SSM) | What |
|---|---|---|
| alerts | `[alerts] ntfy_topic` / `SIZEUP_ALERT_TOPIC` (`/sizeup-hub/alert-topic`) | Emergency buttons (P25, MDC, FleetSync), the fireground mayday, aircraft emergency squawks; their acknowledgements, all clears and "Ended" notices; the airport pre-alerts (HPN ATC, #233), once each |
| status | `[alerts] status_topic` / `SIZEUP_STATUS_TOPIC` (`/sizeup-hub/status-topic`) | Station health (silent, behind, update failed, dongle gone, job / whisper / trunk-recorder down, stuck channel, outbox, disk, whisper queue), "Amazon Transcribe failing", its monthly budget at 80 % / 100 %, the hub's own error spikes (#285), the replica and task-failure pushes ([Replica checks](#replica-checks)), and every recovery notice |
| intel | `[alerts] intel_topic` / `SIZEUP_INTEL_TOPIC` (no SSM parameter yet; set it in Settings) | [Radio pre-alerts](#radio-pre-alerts-intel) (`sizeup/intel`, #486): what police / fire chatter reported and where. A channel of its own only (admin, 2026-11-17): no intel topic, no intel pushes |

Only one of alerts / status set: both kinds go to it. Intel never falls back: with no topic of its own its pushes are
not sent (each event counted "held", unsent), the startup line says "intel → off (no intel topic set)", and
Settings > Station > Health shows a warning row "Intel pushes: no intel topic set" (never a push about it). An intel
topic equal to the alerts or status topic (trimmed, case aside) is refused: Settings won't save it ("the intel topic
must differ from the alerts and status topics"), nor an alerts / status topic equal to the intel one; one from SSM /
env / the config file is dropped at startup with a log line ("notify: config: ... refused"), and the sender refuses
the pair again at every push. The app logs at startup where each kind goes
("notify: alerts → topic set (SSM), status → topic set (SSM), intel → off (no intel topic set)"), never the names.

**Settings > Platform > Alerts > Pushes** (admins only) changes each topic, and the ntfy server, without a
restart: a value set there wins over SSM / the environment, which win over the config file; empty means "use
that default"; **Turn off** stops that kind's pushes. Each kind shows the topic in effect, where it came from
(Settings, SSM, config file, shared with the other kind, off), and its last push and result. **Send test push**
sends "sizeup test: status topic" (or alerts) to the topic in effect. The same validation as the config: Tapout's
topics and the `[prealert]` ones refused by exact name, 12 to 64 letters, digits, `-` and `_`. Every change
and every test push goes into the Settings audit log with who and when, the topic as a fingerprint
("topic #3f9c27"): the audit log, the activity, the settings export (which leaves the section out; an import
keeps it), `/api/station/status` and the logs never carry a name. `GET /api/cad/notify` is admins only.

1. **Choose the name.** ntfy topics are public by name: anyone who knows it can read and post. Make it long
   and random, e.g. `python3 -c "import secrets; print('sizeup-health-' + secrets.token_hex(8))"` →
   `sizeup-health-3f9c27d1a0b84e65`. At least 12 characters (letters, digits, `-`, `_`).
2. **Subscribe on your phone:** the ntfy app (iOS / Android) → **+** → topic name → server `ntfy.sh` →
   Subscribe. Allow its notifications; a critical alert is sent at high priority, our dispatch coverage lost at
   urgent (5): to hear that one at night, allow the topic to override Do Not Disturb (ntfy: the topic's settings). To test, publish one by
   hand to *your* topic only: `curl -d "test" ntfy.sh/<your topic>`.
3. **Give them to the hub** (secrets by name, so not in the repo):
   `aws ssm put-parameter --name /sizeup-hub/alert-topic --type SecureString --value '<your alerts topic>'`
   and the same for `/sizeup-hub/status-topic`, then, and only then (a task whose secret is missing doesn't
   start), the hub container's `secrets` in `deploy/aws/taskdef.json` (and `sizeup-aws/7-deploy-pr.sh`'s copy)
   name both:
   `{"name":"SIZEUP_ALERT_TOPIC","valueFrom":"arn:aws:ssm:us-east-1:<account>:parameter/sizeup-hub/alert-topic"}`,
   `{"name":"SIZEUP_STATUS_TOPIC","valueFrom":"arn:aws:ssm:us-east-1:<account>:parameter/sizeup-hub/status-topic"}`.
   Elsewhere: `SIZEUP_ALERT_TOPIC=...` / `SIZEUP_STATUS_TOPIC=...` or `[alerts] ntfy_topic` / `status_topic`
   in the config. The health panel says "Push on" once the hub has a topic for status.

```toml
[alerts]                           # sizeup/cloud/health.py; leave out: these defaults, no push
ntfy_topic = ""                    # the alarms; or env SIZEUP_ALERT_TOPIC (the hub: SSM /sizeup-hub/alert-topic); never Tapout's
status_topic = ""                  # health / status; or env SIZEUP_STATUS_TOPIC (the hub: SSM /sizeup-hub/status-topic)
ntfy_server = "https://ntfy.sh"
silent_min = 3                     # no state post from the station this long
behind_min = 15                    # on another build than the hub this long
down_min = 2                       # whisper or trunk-recorder down this long
outbox_min = 5                     # the oldest event waiting on the station this old
disk_pct = 90                      # the station's disk this full
repeat_min = 15                    # at most one push per alert this often (plus its recovery)
```

`sizeup/notify.py` is the one place sizeup publishes anything: `publish()` / `Notifier.send()` with a title,
a body, a priority, tags, a click URL and a `who` (units with their names, the talker, the channel, the
incident number and address, the station, the dongle, a detail), rendered after the title the same way for
every caller ("MAYDAY · E64 P1 (Engine 64) on FG1 · 26-000015 1 Main Street"). The mayday alarm (#128)
uses it too.

### A deploy that checks itself

`.github/workflows/deploy.yml` runs after the `test` workflow passes on main (or by hand), one deploy at a time.
First it picks the commit: the newest one on main that passed `test` ([Back-to-back merges](#back-to-back-merges)).
It ends with the roll. Its end starts `.github/workflows/deploy-checks.yml` (steps 3 and 4, side by side), which is in
no queue: the next deploy can start while they wait. So a green `deploy` run says the new hub serves; the `deploy
checks (deploy run <id>)` run after it says whether the replicas and the station are good, and is the one that goes red.

| Step | What | Fails when |
|---|---|---|
| 0. Pick and guard | `tools/deploy_check.py pick`: the newest commit on main that passed `test`, or nothing if it (or a newer one) was the last deploy; the deploy job is named `deploy <sha>`. Then, with the AWS credentials, `pick --guard`: what ECS runs (the PRIMARY deployment's hub image tag) must be this commit or an ancestor of it | GitHub or ECS can't be read, or a commit is unknown: nothing is deployed (red). The guard: ECS runs something newer, or a commit off main |
| 1. SSM guard (#469) | `tools/taskdef_params.py` lists every SSM parameter `deploy/aws/taskdef.json` names (each a full ARN in the deploy's region and account); `aws ssm describe-parameters` must find them all. Names only, never a value (`ssm:DescribeParameters`: sizeup-aws `23-deploy-ssm-describe.sh`) | one is missing ("Missing SSM parameter"), or AWS couldn't be asked ("Could not check SSM"): nothing is built or deployed. A task whose secret is missing never starts |
| 2. Build and roll | the arm64 image to ECR with `SIZEUP_BUILD` = the full sha, both containers rendered, the service updated, waiting for stability | ECS's circuit breaker rolls back |
| 3. Replicas | `tools/deploy_check.py replicas --build <sha> --timeout 600` ([Replica checks](#replica-checks)) | a replica is corrupt or not verifiable, or a file got no check in 10 min |
| 4. Station | `tools/deploy_check.py --url <hub> --build <sha> --timeout 900` (below) | the station's update failed, was rolled back or is paused; the token is refused; 15 min pass |

**Why two workflows (#1515).** Steps 3 and 4 can't stop a release (the new hub already serves), but as steps of the
deploy job they held the queue: 309 to 601 s, 531 on average, over 29 deploys in December 2026. With a workflow of their
own the queue, pick and the guard stay exactly as they were: a deploy run is complete once it has rolled, which is what
the next `pick` reads.

**When a newer build takes over first.** Both checks ask GitHub whether the build they now see is a descendant of theirs.
If so they say "A newer build took over" and end green: that build's own checks follow. In a run of quick merges only the
last deploy may therefore get a full replica check. Two things stay red: a file the record holds as failing (corrupt, a
failed restore, a follower that can't apply), whichever build found it; and an older build serving (a rollback), which
is waited past and then fails.

**A red check.** The hub already serves the new build, and later deploys are not held back. A red replica check: fix it
before the next deploy, whose takeover would restore from that replica (set `DEPLOY_PAUSED`; see [Replica
checks](#replica-checks)). "Re-run failed jobs" on a `deploy checks` run checks again and deploys nothing. If a deploy
has no `deploy checks` run after it at all, it wasn't checked: look at Settings > Station > Health.

Tests: `tests/test_deploy_ssm_guard.py`, `tests/test_deploy_check.py`, `tests/test_replicawatch.py`.

### Back-to-back merges

PRs can be merged one after another without waiting for each deploy (about 7 min; its checks run after it, outside the
queue):

* **Every merge is tested to the end.** `test` runs on main are never cancelled or queued behind each other
  (`.github/workflows/test.yml`: each has its own concurrency group). A PR's own runs still cancel each other.
* **Deploys queue, one at a time.** Each `test` run that passes on main starts a `deploy` run. They share the `deploy`
  concurrency group, where every run keeps its place (`queue: max`; by default GitHub cancels an older waiting run for a
  newer one, a deploy by hand too). A run that finds its commit already deployed ends in seconds. A run for a failed or
  cancelled `test` run is skipped in a group of its own.
* **A deploy deploys the newest tested commit, when it starts.** Its first job, `pick`, takes main from the commit
  that started it up to the tip and chooses the newest commit whose `test` push run passed (`tools/deploy_check.py
  pick`, GitHub API reads only). Nothing, when that commit or a newer one was the last deploy: the last deploy run whose
  `deploy <sha>` job got past "Roll the ECS service" (even if its replica or station check failed after). Automatic
  deploys come only from a push run on main.
* **A group of merges is one restart (#1600).** Each deploy restarts the hub, so `pick` first waits for commits merged
  after this one that are still in their tests, and then takes the newest that passed. It waits at most 30 min after
  this commit's own tests passed (`--hold 30`), and only for commits merged within 30 min after it. When they fail or
  are cancelled, it goes on at once with the newest that passed. The run's log says what it waits for and until when.
  Replayed over the last 100 merges (2026-12-26 to 28), with 20 min: 35 restarts instead of 57. It is 30 since a group
  of seven merged within a minute, whose tests ended 21 min apart, restarted the hub twice (2026-12-29).
* **Only the last of a group is tested.** On main, `test` waits 90 s before its tests begin (job `settle`). If main has a
  newer commit by then, the run steps aside: it cancels itself, and the newer commit, which holds it, is tested. Once its
  tests have begun, a run is never cancelled. A red run stands for every merge since the last green one: `git bisect` by
  hand finds which. To test an older merge anyway: Re-run all jobs on its run.
* **An urgent fix, now.** Actions → deploy → Run workflow, on main: it deploys main's tip, tested or not. Automatic runs
  ahead of it make way: a waiting one within about half a minute, the others as they start. One already building
  finishes first (about 7 min). If your run fails or you cancel it, start a new one: the runs that made way deployed
  nothing. Use Run workflow again, not Re-run: a re-run keeps the old commit (the guard stops it when something newer
  runs).
* **When a roll fails** ("Roll the ECS service" red), the commit doesn't count as deployed, so each waiting run tries it
  again. Pause and cancel the waiting runs until main is good.
* **The guard reads ECS, not the run history.** Before anything is built, `pick --guard` reads what ECS runs (the
  service's PRIMARY deployment → task definition → the hub image's sha tag) and lets the deploy go on only if the
  picked commit is that one or a descendant of it, by git ancestry (GitHub's compare API). So an older commit never
  goes over a newer one, whatever order runs, re-runs or attempts happen in ("Re-run failed jobs" on an old run keeps
  its old pick: the guard stops it; re-run all jobs to pick again). It fails closed: if ECS or GitHub can't be read,
  or the image isn't tagged with a sha, nothing is deployed and the run is red.
* **By hand** (Actions → deploy → Run workflow, on main): deploys main's tip now, with no pick. The deploy
  role trusts only `refs/heads/main`, and the guard checks a re-run, so this can't deploy an older commit: it is not a
  rollback.
* **Pause.** The repository variable `DEPLOY_PAUSED` = `true` (Settings → Secrets and variables → Actions →
  Variables) stops automatic deploys. Each passing merge still starts `pick`, outside the deploy queue, which warns
  "Deploys paused" and deploys nothing, so a forgotten pause shows on every merge. A deploy by hand still works.
  Delete the variable (or set it to `false`) to resume: nothing deploys at once; the next merge that passes deploys
  the newest tested commit (or run deploy by hand).
* **Rollback.** Set the `DEPLOY_PAUSED` variable to `true`, and cancel every deploy run under way or waiting in Actions (one
  already in or past pick still deploys). Then either merge a revert PR (tested, deploys normally) or have an admin run
  `aws ecs update-service --task-definition <previous revision>`; unpause once main is good.

Three merges a minute apart: when the first passes, its run waits for the other two and deploys the third; their own runs
then find it deployed and do nothing. A merge whose test failed (a flake, then re-run): when the re-run passes, its
deploy picks the newest tested commit; if something newer is already on ECS it does nothing.

**Flaky tests.** Known flakes are marked `@pytest.mark.flaky(issue=NNN)` and retried once when they fail
(`tests/conftest.py`; docs/development.md "Known failures and flakes"), so one doesn't hold back a deploy. Any other
failure is final.

**The merge queue (not enabled).** `test.yml` already has the `merge_group` trigger (inert without a ruleset). To
turn it on: Settings → Rules → Rulesets (or Branches → the rule for `main`): "Require merge queue" (merge method,
build concurrency, "Only merge non-failing pull requests"), with `pytest` and `image` as required status checks. The
queue then tests each PR on top of the ones ahead of it before merging; the deploy still starts from the push to main.

**The station step.** After the hub is deployed, `deploy-checks.yml` waits up to 15 min for the station to report the
new build (`tools/deploy_check.py`, polling `GET /api/station/status` every 15 s) and prints the station's
update log line ("update abc1234 -> def5678: ok in 674 s (built 40 s, waited 10 min: settle 10 min; went: a quiet
moment; web back 6 s after the switch)"). A docs-only deploy counts as soon as the station records it as "no runtime
change", and a deferred one as soon as the station has built and preflighted it ("staged, switching by HH:MM": the
switch waits for the hub to settle and for a quiet moment, 45 min at most; the hub's "behind" alert covers one that
doesn't come).
The step **fails** when the update failed or was rolled back, when auto-update is paused on the station, when
the token is refused, or when 15 min pass; a failed workflow emails as usual, and the hub's own "behind"
alert follows. Without the secrets the step is skipped with a warning.

`GET /api/station/status` is read only: the hub's build, the station's build, update state, last update
(with its log line) and the alerts; nothing else. It takes a station's token or a **status token**, which
opens nothing else (posting events, state or jobs with it is a 401). Each station has its own status token, derived from
its token (HMAC-SHA256) and shown with it when it is issued; `SIZEUP_STATUS_TOKEN` / `[cloud] status_token` on the hub
sets one more, besides those ([How station authentication works](#how-station-authentication-works)).

**GitHub secrets to add** (Settings → Secrets and variables → Actions → New repository secret):

| secret | value |
|---|---|
| `SIZEUP_STATUS_TOKEN` | the station's status token: shown with its token when one is issued (Add / Rotate), or `python -m sizeup.cloud.health status-token` with that station's token in `SIZEUP_STATION_TOKEN` |
| `SIZEUP_ACCESS_CLIENT_ID` | a Cloudflare Access service token's Client ID that the `/api/station/` Access application lets through (the station's, or better a second one for CI: Zero Trust → Access → Service auth → Create, then add it to that application's Service Auth policy) |
| `SIZEUP_ACCESS_CLIENT_SECRET` | its Client Secret |

The hub's URL is `https://sizeup.actualsecurity.org` unless the repository variable `SIZEUP_HUB_URL` says
otherwise.

## Auth and security

* Every `/api/station/*` request carries `Authorization: Bearer <token>`: the station's own token. The hub turns it
  into a station id in constant time and refuses everything else (401). On the station the token comes from
  `SIZEUP_STATION_TOKEN` (preferred; `[cloud] token` also works). A refused request never has its body
  read. All of it: [How station authentication works](#how-station-authentication-works).
* The station needs `https://` for the hub (plain http only to this machine, for tests) and never
  listens for the hub: no inbound ports, no port forwarding.
* **Cloudflare Access** in front of the hub's hostname for people (email one-time PIN or the
  department's identity provider). `/api/station/*` is an Access application of its own, on
  `<host>/api/station/`, with a *Service Auth* policy for service tokens. The station sends
  `CF-Access-Client-Id` / `CF-Access-Client-Secret` (`SIZEUP_ACCESS_CLIENT_ID` /
  `SIZEUP_ACCESS_CLIENT_SECRET`) **and** the bearer token: two independent gates, and nothing reaches the
  hub without the service token. No Access *Bypass* policy, on this path or any other: nothing is open
  without a sign-in or a service token. The rest of the hostname (UI, CAD API) is behind sign-in. Access
  answering the station with its login page shows up on the station as "hub sent something that isn't
  JSON: is Cloudflare Access letting the station through?".
* **Cloudflare's bot protection** comes before Access and answers a program with a challenge only a browser passes (403,
  header `cf-mitigated: challenge`), whatever its tokens. `/api/station/*` must be left out of it. A station that meets
  it says "Cloudflare is blocking this station (bot protection)" in its log, on its page and in `sizeup-station doctor`,
  goes on recording and tries again as in any outage.
* The hub binds `127.0.0.1` inside the task: only the cloudflared sidecar reaches it.
* With `access_team` + `access_aud` set, the hub itself also checks every person's Access token
  (below): reaching the origin around Access gets a 401, not the CAD.
* Transmit stays off on both (`NullTransmitter`): the hub has no radio at all.

## How station authentication works

A station proves who it is to the hub twice on every request:

1. **At Cloudflare's edge**, with a Cloudflare Access service token (`CF-Access-Client-Id` / `-Secret`). Only
   Cloudflare checks it; the hub never sees it. Without it nothing reaches the hub.
2. **At the hub**, with a bearer token (`Authorization: Bearer ...`). The hub turns it into a **station id**,
   and from then on that request acts as that station and no other. Code: `sizeup/cloud/stations.py` (the
   registry, the CLI) and `Hub._principal` in `sizeup/cloud/hub.py`.

### The tokens and where each lives

| token | looks like | on the station | on the hub | opens |
|---|---|---|---|---|
| A station's own token | `sz1.<id>.<secret>`: the format version, the station id, 43 random characters (256 bits) | `SIZEUP_STATION_TOKEN` in `/etc/sizeup/station.env` (root 0600), as before | only its SHA-256, in `hub.sqlite` table `stations` | every `/api/station/` route, as station `<id>` |
| Its status token | 64 hex digits: HMAC-SHA256 of the token (`python -m sizeup.cloud.health status-token`) | nowhere: it is the deploy check's GitHub secret `SIZEUP_STATUS_TOKEN` | only its SHA-256, same row | `GET /api/station/status` only |
| Cloudflare Access service token | a Client ID and Secret | `SIZEUP_ACCESS_CLIENT_ID` / `_SECRET` in `station.env` | nothing (Cloudflare checks it) | the `/api/station/` path at the edge |
| A speech-to-text worker's token | `sw1.<id>.<secret>` | (on the GPU worker) | SHA-256, `stt_workers` | `/api/station/stt/` only |
| Tapout's key (the ring detector, not a station) | `tp1.<id>.<secret>`, made in Settings > Platform > Stations > Tapout | (on the device) | SHA-256, `tapout_keys`, made by the first add | `POST /api/station/tapout/events` and `GET .../hello` only; its own Access service token ([mobile-api.md](mobile-api.md) 4.2) |

The hub never stores a station's token, only `sha256(token)`. A hash of 256 random bits can't be turned back or
guessed, so a slow password hash or a pepper would add nothing: those protect secrets a person chose. A copy of
`hub.sqlite` (or its S3 replica) therefore holds nothing that opens the station path. Every comparison is
`hmac.compare_digest`, and an unknown station id is compared against a dummy hash, so the time a refusal takes says
nothing about the token. The token is shown **once**, when it is issued, and can't be read back: lose it and you
Rotate.

**One station until multi-station.** The hub keeps each station's state apart (`sizeup/cloud/stationstate.py`, #1071
H1): its status, clock, outbox cursor, talkers and job queue, so a job goes to one station (the primary unless another
is named) and only that one can answer it. It still takes one station, its **primary**, until #1071 H3: another station's events, state, jobs, aircraft and vessels are refused
with `409` reason `multi_station_off`, logged once an hour, and shown on Settings > Platform > Health and the Stations
card. Its hello, status and logs (its own stream) still go through, and its status is shown, nothing more. The refusal of its state
names the hub's build, and it can ask for its builds pass, so it keeps up to date too.

**A second station that listens.** An admin can let such a station in with **Let it listen** on its row (Settings >
Platform > Stations, audited; **Stop listening** refuses it again). The hub then takes its posts and nothing it hears
changes anything: no page, call, push, transcript, live sound or map layer (`sizeup/cloud/listen.py`). Its row shows it
online with the word "listening". Its events are acked under a cursor of its own and counted per type. What began before
it was let in is dropped, since a refused station keeps everything and would send it all at once. It is answered with
`role: "listening"`, the hub's build, so it updates, and without the caps for speech-to-text inputs, the pool and live
audio. After a Revoke of the primary its events are refused (409) and it holds them: it may be the next primary. If its
incident adapter runs, its reports are dropped and Health raises a critical alert. Kept in `hub.sqlite` meta
`station_listen` (`{id: {at, by}}`, none by default); a revoke or a delete ends it, and so does becoming the primary.

**Which hears better.** While one listens, the hub pairs both stations' copies of each transmission and counts, per
channel, what each heard, missed and received better (`sizeup/cloud/copies.py`, made and ended by
`sizeup/cloud/compare.py`; nothing with one station). It only measures: nothing acts on it. A miss counts only when the
station is known to have run the channel then (its status under 15 s old, the channel's Record on, its outbox under 30 s
behind, its clock good) and the transmission was real (text, page tones or a radio id); anything else is "unsure". A
channel without speech-to-text or radio ids therefore shows no misses ("no text" in Best's hover). The table is on
Settings > Platform > Stations (`GET /api/cad/health/copies`, admins); counts are kept 7 days in `hub.sqlite`
`station_copies`, without ids, words or radio ids.

`Hub.station(id).turn()` says what a restart of that station would mean now: what each channel and dongle does (the
coverage alerts' own decision), its update, and what it is busy with (`status.hold`, its live talkers and pages). What isn't known is null, never
"working" or "idle".

Kept in `hub.sqlite` meta: `station_cursor:<id>` (`[epoch, seq]`) with, for the primary, `station_epoch` /
`station_seq` and `station_cursor_of` in the same statement, so a hub rolled back to a build before this goes on from
the same event; `station_update:<id>`, its updater's last word, for a takeover in the middle of a switch.

Which one is the primary is kept in `hub.sqlite` meta `station_legacy_id` (the key is named for the shared token the
hub once had, and an older build reads it after a rollback). With no record, the primary is the station added first
among those whose token isn't revoked, whichever posts first; it is written down by the leader as soon as it is known
(at its start, else at the first station request), and then stays through a revoke. With more than one live station,
Health and the Stations card say which one the hub takes. A record naming a station
that has no token yet still stands: Add that id (the card's Add form starts with it). To move the hub to another station: Revoke the old one, then Delete it (which clears the record).
The new one's outbox may hold what it heard before. Events that began more than 2 min before the old one's Revoke are
acked and dropped, never applied as new. If the old one was silent by then, it is 2 min before it was last heard, or 12
min before the Revoke when that was longer ago or this hub process never heard it. In those 2 min both may have sent the
same page or button. A repeat is better than a loss. Pages are always applied: the old one may have misread it, and a
second copy joins the call. Phones sound again only if it changes the call's type. A button or a transmission is dropped
only when it is surely one the old station sent: same channel, moment and known radio, and an alarm raised before the
Delete. Words the old one never sent go to that alarm.
An event without a usable time is applied. Its events get a 503 until its first state post says its clock, a minute at
most. The rule (`hub.sqlite` meta `station_primary_before`) ends once its outbox is empty, when its clock is set (by more
than 60 s, or before its first post after a reboot), or an hour after its first state post as the hub's station. It
never applies to the same station added again.

### Each channel from one station (#1071, step 3)

`sizeup/cloud/choice.py` decides which station a channel is taken from when several receive it, moves it when that one is
down or hears it worse, and says what becomes of the others' events. A page lost is the worst outcome, one alerted twice
the second worst. `sizeup/cloud/failover.py` carries that out on the hub; with no channel given to a station nothing of it
runs or is written.

- **Unit:** `fm:<label>`, `airband:<label>`, `p25:<system>` (a whole system, its talkgroups, ids and activity). Each is the
  primary's until an admin sets it: to a station (a pin; `failover`, on unless taken off, lets it move while that one is
  down), or to `auto` with an order. A unit nobody set costs and changes nothing.
- **Moves:** at once when the carrier is unheard or its job doesn't work and another is *known* to work; for reception
  only on `Copies.best()` (a system: best on talkgroups with 2/3 of the transmissions compared); back, and for reception,
  after 10, 30, then 60 min of working without a break. Each is kept with from, to, when and why.
  A trunked system's carrier that says it works and sends nothing while another sends five transmissions in a row (radio ids, talkgroups it is known to send), is down too, from its last sign of life, until it sends something again.
- **Events** go by who carried the unit when they were on the air, on the hub's clock. The carrier's are applied, unless
  another's copy was: then they join it. Another's are kept 5 min, a trunked
  system's up to 2 h while its carrier sends nothing (3000 events, 36 MB of sound in all). At a move, what it heard since the
  carrier last provably worked is applied in order, as `filled`. An old carrier's backlog fills what nobody else heard.
- **A page or an emergency only another station heard** is applied 2 s after the carrier's copy should have been there (a
  page: 5 s after its end, the station's own hold), at once when the carrier is down. A late copy joins and never alerts.
  One that can't be applied is tried again, every 30 s in the end, for 7 days. An emergency is a button, or a
  transmission with one of the alarms' words (`cad/proof.py`'s `hears`), from the moment its text says so.
- **In doubt** whether two are one, a page or an emergency is applied and names what it may repeat (`maybe`); traffic is a
  repeat. So a page's event with tones that are in nothing applied, named or not, or going on 8 s past it without its tones
  and start, alerts. A button
  is its radio's: a station may send `emergency_id`, the radio that pressed; without it any of the event's ids may have.
- **Words of a copy that joined** go under the applied one's id: a page's when that one has none or was clearly shorter (with
  its sound), and any with an alarm word it lacks (a `retext` with `fill`, which the alarms read and the row keeps out).
  Another radio's mayday in it, or clearly other words when the ids don't tell, is a transmission of its own, with `maybe`.
- **After a takeover:** the choices, timelines, what was applied and what is kept and what is being applied are in
  `hub.sqlite`; `due()` gives the last again, first, under the same id. The sound of what is kept is in memory and lost. A
  kept choice that can't be read counts as never set, and is logged.
- **Records:** one per station, id, and alarm or body, in one state: waits, given (until `done()`), applied, joined or let go,
  with the words that followed it and aren't applied yet. One given 5 s ago without a `done()` is given again by `due()`
  under the same id, until somebody says how it went; another station's then waits no longer.
- **Order of `due()`:** the units with a page, a button or a mayday waiting first; inside a unit as they were heard.
- **Writes:** what one call changes is written at its end, all of it or nothing. Refused (`FencedWrite`): nothing is acked and
  the call was never made, in memory either. A database that is busy or a full disk holds up no alert:
  each call tries its own rows, `step()` writes the rest, 200 a second.
- **After `unset()`** the primary's own pages and emergencies are applied also from when another carried the unit.

**On the hub** (`failover.py`; pages, alarms and traffic):

| Where | What |
|---|---|
| Settings > Platform > Stations, **Taken from** | a station or `auto` per unit, who carries it, since when and why; the last moves on hover (`GET /api/cad/health/carriers`, `POST /api/cad/stations {action: carry, unit, station, failover?}`). Empty: the hub's station, as if never set |
| `Hub._events`, `Listen._events` | each event is decided, then applied or not; the cursor as ever. A station whose clock isn't known yet gets a `503`, 15 s at most |
| The `failover` thread | every second `step()` and `due()`, with a sync of its own; only while a unit is set, on the leader. A backlog is applied 0.5 s at a time (0.1 s before a batch), so a page that comes meanwhile waits for none of it |
| Errors | not decided: the primary's as they came, from others the pages and alarms. No event is acked before its `done()`: when that (or `decide()`) fails, the batch stops there, the event comes again and isn't applied twice. Three times at most, then it is acked, and none is held for that for a minute: paging never stops for it. `due()` failing 10 times in a row: what waits of pages and emergencies as it came. A refused write acks nothing |
| Times | another station's are put on the primary's clock when applied; whether a page waited out an outage goes by its own station's (`cut_off`) |
| `HubApp.page_words` | another copy's words for a page that is here; they wait (10 min at most, in memory) while the hub's own speech-to-text has it |
| `Hub.taken()`, `turn()` | the listening stations that can carry a set unit are in: both get the channel choices, and only one is updated at a time; each job says `carries` |
| Health | `no_carrier:<unit>` (critical): its carrier hasn't worked for 60 s and no other took over |
| The incident source "paging" | ok while the hub's station is offline, when every paging channel comes from another that is there |

**Still the primary's alone:**

| Where | What |
|---|---|
| `RemoteLive`: `cad.live`, `cad.live_talkers`, `paging_state` | talkers and the tones going out, per unit from its carrier |
| `Hub.relay` (`_live`, `may_stream`, `live_want`, `station_live`) | live sound from each unit's carrier; ids mapped through `Decision.to` at the hand-over to the clip |
| `HubApp.state` radio rows, `cad.station_report` | each channel's row from its carrier, and which station that is |
| Health (coverage alerts, `trunk_now`) | a job down on one station while another carries it: a warning that says who |
| Re-runs, `stt_held` of another station, `_flag_waiting` | asked of the station the clip came from (`Failover.origin`; the hub's fallback to a station's whisper does already) |
| `Hub.talkgroups` (`cad.source_rows`, `state`) | the rows of the system's carrier; a switch goes to both |
| `_stt_inputs`, `station_of`, the pool, `stt_queue` | inputs, caps and the queue per station |
| `maybe` | logged, not shown |
| The primary's token revoked | the others' events are held, as without this |

Tests: `tests/test_failover.py`, `tests/test_choice.py`; `python -m tests.choice_sim 300` runs two stations with everything that goes wrong.

### What happens on each request

1. Cloudflare checks the Access service token and passes the request down the tunnel.
2. `Hub.handle` calls `_principal` **before reading the body**:
   - a bearer starting `sz1.`: the id from the token picks the row; `sha256(bearer)` must equal the row's hash (or,
     after a Rotate, the previous one until the station first comes on the new one, 24 hours at most). A revoked row:
     refused;
   - else a status token, on `GET /api/station/status` only.
   Anything else: `401 {"error", "reason"}`.
3. The body is read. The id the payload names (`station` on events and logs, the status `id` on state) must be the
   token's, or be absent (an older station leaves it out of some posts), or, from the primary, one of its
   [former ids](#former-ids). Another id
   is a `401` with reason `id_mismatch`, logged at most once a minute with both ids (never the token), and Health
   raises **Station rejected: id mismatch (station says X, token is Y)** (critical) while it goes on (from the second
   refusal; pushed once it has gone on 45 s).
4. What follows uses the **authenticated** id: the CloudWatch log stream (`<id>-<date>`, `cwlogs.py`), the station
   id Health shows. A claimed id alone is never trusted.
5. Last used: kept in memory and written to `hub.sqlite` at most every 5 minutes.

Every route goes through steps 2-3 (`STATION_ROUTES` in `hub.py`; `tests/test_station_identity.py` fails on a
route that isn't listed):

| route | the payload's id checked |
|---|---|
| `POST /api/station/events` (pages, transmissions and their clips, re-runs, alarms, source reports) | `station` |
| `POST /api/station/state` (talking now, status) | status `id` |
| `POST /api/station/logs` | `station` (and names the log stream) |
| `GET /api/station/jobs`, `POST /api/station/jobs/<id>` | none sent |
| `POST /api/station/aircraft`, `POST /api/station/vessels` | none sent |
| `GET /api/station/hello` (Test connection; answers `{station, token: own}`) | none sent |
| `GET /api/station/status` (the deploy check; status tokens too) | none sent |

**Refusals** (`401`, `reason`): `no_token`, `token_unknown` (wrong, mistyped, or a rotated one the station has
replaced, or past its 24 hours), `token_revoked` (said only to the right token, so a guess learns nothing), `read_only` (a status token on a write), `id_mismatch`; and `409` `multi_station_off` (a
second station, below). The station logs the reason and what to
do, once when it starts and again if it changes (`hub link: HubError 401: hub refused this station (token_revoked) · <what to do>`: the error's type, our word for the reason and our hint, never the hub's text;
`sizeup/cloud/client.py`), never the token. A hub with no station added answers `401` to everything here; its
Station row says no station has been added.

**Failed attempts** (#1069, `FailLimit` in `stations.py`): past 20 refusals in a minute from one client
(Cloudflare's `CF-Connecting-IP`), that client's further unknown tokens are a `429` (`reason: rate_limited`, not
logged; the station's log says to check its token). A known station's revoked token always gets its own
`401` reason. The token is checked first, so a valid one is always served: a station behind the same NAT as a
misconfigured one, or one that was just given its right token, is never limited. (The secret is 256 random bits behind
Cloudflare Access, so guessing was never possible: the limit bounds the noise.)

### Managing stations

**Settings > Platform > Stations** (admins with a verified sign-in, the hub only): one row per station. Each
station's row shows it the way Settings > Station > STT workers shows a worker (#1069,
`sizeup/cloud/stationview.py`, `Hub.station_live`), one fact per cell, the details on hover:

| column | from |
|---|---|
| State | `online` / `offline <since>` / `refused` (a second station until multi-station: its posts get `409`) / `never` (not seen since the hub started) |
| Version | its build (`status.version.build`) against the hub's; green when the same, `· behind` once it has differed for Health's behind threshold (15 min; since when: `hub.sqlite` meta `station_behind`, kept across hub deploys, as #1032 keeps a GPU worker's) |
| Up | since sizeup started on it (`status.health.started`) |
| CPU · mem · disk | `status.health` |
| Dongles | running / present (each dongle's job state) |
| Outbox | events waiting to go up · the oldest's age; STT inputs and their lag on hover |
| Live | the live-audio lane (#986): off / on / streams now; its counts and the station's caps on hover |
| Errors 1h | error lines in the logs it shipped in the last hour (`—`: no logs from it, e.g. shipping off) |
| Token | `own`, `rotated · old until …`, `revoked` |

Everything is keyed by the token's station id. A second station (its own token, refused until multi-station) still
gets its row: its state post's status is read for the row only, nothing of it applied. The actions (Rename, Rotate,
Revoke, Whisper in pool; New token, Delete on a revoked row) are in each row's ⋯ menu. Revoke asks, and says so when
it is the only station with a token (or the primary).

| action | what happens |
|---|---|
| Add | a new id and name; the token and its status token are shown once, with Copy buttons, then never again |
| Rename | the display name only; the id never changes |
| Rotate | a new token **and a new status token** (shown once). The old token keeps working until the station itself first posts on the new one (its state, events or job poll; a Test connection / hello doesn't count), 24 hours at most (#1069: never a lockout while someone gets to the station's PC). Rotated again before that, the station's token still opens (the never-used one in between ends); the old status token the whole 24 hours: put the new one in the GitHub secret `SIZEUP_STATUS_TOKEN` within that (the card says so), or the next deploy check is refused. A leaked token: Revoke (at once), then New token |
| Revoke | refused from the station's next request, its previous token and status token too. New token (Rotate) brings it back with a fresh token. Its signal metrics stop counting at once (kept, not deleted): a revoked, deleted or unknown station id never stands beside the real one in the paging guard's "one station reports it", the suggestions, sparks, shifts, the STT arrival stats or the Signal graphs (`StationRegistry.metrics_ignored`) |
| Delete (revoked only, #1113) | its entry and token hash go (a minimal record keeps its token refused as revoked), and its signal metrics are removed in the background (resumed by the leader's janitor after a restart, a failover or the CLI's `delete`; the id can't be added again until that is done). The primary's also clears the record, so another station can take over |

Each one is in the Settings audit (System, key `stations/<id>`) and the person's activity: who, what, which station;
never a token. The answer carrying a new token is sent `Cache-Control: no-store`.

**The CLI**, for an emergency inside the hub task (`aws ecs execute-command ... --command "python -m
sizeup.cloud.stations list"`). Every change checks that **this task holds the leader's lease now**: the supervisor
writes it to `<SIZEUP_RUN_DIR>/lease.json` (`/tmp/sizeup-run` in the task), and the CLI reads that file itself (only the
supervisor's app child gets `SIZEUP_LEASE_FILE`). No lease, or one that isn't current (a standby, a task being
replaced): refused, exit 3; run it in the other task. `--no-lease` is only for a hub without the hot/cold supervisor
(compose, a Mac) and never overrides a lease file. It writes the same Settings audit:

```sh
python -m sizeup.cloud.stations list
python -m sizeup.cloud.stations add st-hq --name "HQ"           # prints the token and status token once
python -m sizeup.cloud.stations rotate st-hq
python -m sizeup.cloud.stations revoke st-hq
python -m sizeup.cloud.stations rename st-hq "Headquarters"
```

`--state` defaults to `SIZEUP_STATE_DIR` (`/data` in the task). The running hub reads the table on each request,
so a CLI revoke takes effect at the station's next request too.

**After a deploy, check revokes again.** A revoke made in the seconds before a hot/cold handover can be inside the
replication lag and missing on the new task. Open Settings > Platform > Stations once the deploy is done and redo
anything that isn't there.

### Former ids

A hub before this one could rename its station. Where such a rename happened, `hub.sqlite` still holds the former ids
(meta `station_legacy_aliases`): they are taken from the primary's own token as the current id, so a station whose
`[station] id` still says one keeps working (the hub answers each state post with the current id and the station adopts
it, `StationLink.adopt`). One that is another station's own (not revoked) id is never taken. They are dropped once the
station has posted as the current id, with its config saying it too, for an hour. Nothing makes new ones. Signal
metrics of such a rename not moved yet (meta `station_renames`) are still moved at the janitor's turns.

### Cloudflare Access: a service token per station (an operator step)

The edge gate is outside this repo. For each station: Zero Trust → Access → Service auth → Create a service token
named `sizeup-station-<id>`; add it to the Service Auth policy of the `/api/station/` Access application; put its
Client ID and Secret in that station's `station.env` (`sizeup-station secrets`). Revoking a station then also
means revoking its Access service token, which shuts it out at the edge before the hub sees anything. The existing
station keeps the service token it has.

### What a leaked token can and cannot do

- **A station's own token** (with the Access service token): it can post as that station:
  pages and transmissions (which can open a paging incident), state, logs into that station's stream; take the
  station's jobs off the long poll and read the station status. It **cannot** post as any other station (the id is
  checked), sign in to the CAD or read it (that is behind Access for people), or reveal another station's token.
  Revoke it (immediate), Rotate, put the new one on the station; revoke its Access service token too if that leaked.
- **A status token:** builds, update state and alerts from `GET /api/station/status`; nothing else.
- **A copy of `hub.sqlite`:** hashes only; no token can be made from them.
- **Another station's token** (one an admin added for an id other than the existing station's): until multi-station
  its events, state, jobs, aircraft and vessels are refused (`multi_station_off`), so it can't take the existing
  station's jobs or overwrite its state.

## The dispatch voice (Amazon Polly)

> "voice unavailable... that should be server side not station local, only the transmission when
> we get there should be station local" (user, 2026-10-08) — Amazon Polly, "with a male voice".

The hub makes the dispatch voice itself with **Amazon Polly** (`[dispatch] tts_engine = "polly"`,
`voice = "Matthew"` in `deploy/hub/config.hub.toml`): a dispatch, preview or upgrade no longer needs
the station. `sizeup/polly.py` calls `SynthesizeSpeech` (`POST https://polly.<region>.amazonaws.com/v1/speech`,
16 kHz 16-bit PCM) signed with SigV4 in the standard library (no boto3); `render_dispatch` puts the
tones in front and reads it twice with the time out once, exactly as with Kokoro.

* **Credentials:** the task role, from the ECS container credentials endpoint
  (`AWS_CONTAINER_CREDENTIALS_RELATIVE_URI`), cached until 5 min before they expire;
  `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` / `AWS_SESSION_TOKEN` win when set (running a hub
  elsewhere). **Region:** `[dispatch] polly_region`, else `AWS_REGION` (the task definition sets it), else
  `us-east-1`. Timeouts: 3 s to connect, 10 s to answer.
* **Permission:** the task role (`sizeup-hub-task`) needs `polly:SynthesizeSpeech`, nothing else:
  run `sizeup-aws/11-polly.sh` once (an inline policy `polly`); it applies from the next task start.
* **Voices** (US English, Settings → Dispatch → Voice lists them, men first): Matthew (generative,
  neural, standard), Stephen (generative, neural), Gregory (neural), Joey (neural, standard); also
  Joanna, Ruth, Danielle. A voice is tried on its best engine first; if Polly answers that the
  engine (or the SSML) isn't supported for it — `EngineNotSupportedException` / `ValidationException` /
  `InvalidSsmlException`
  — the next one is used, logged once and remembered (`GET /api/cad/tts/voices` → `polly_engine`).
  Which voices have the generative engine in us-east-1 is Amazon's list and changes; the fallback
  covers an entry here that is off.
* **Speed:** `speed` (0.92) is said as SSML `<prosody rate="92%">`; an engine that rejects it says
  the text at its own pace. Over 2900 characters (Polly bills and caps 3000 a request) the text is
  split at sentence ends and the pieces joined.
* **Cache:** the WAV is keyed by the words, tones, `polly`, the voice and its first engine
  (`Matthew:generative`), speed and repeat, on disk and in `audio.sqlite` like the station's renders:
  a preview and the dispatch right after share it, and nothing is rendered twice.
* **When Polly fails** (no permission yet, network, Polly's own error), the hub asks the station
  (`tts` job, its Kokoro with a man's voice, `am_michael`): the note says so, "Voice: Kokoro
  am_michael (station: Polly: AccessDeniedException: …)". No station either: **text only**, "Voice
  unavailable — Polly: AccessDeniedException: …; no station connected: text only". The next dispatch
  tries Polly again.
* **Preview:** Settings → Dispatch → Voice → *Preview* says "Engine 60, respond to 1 Main Street,
  structure fire. Time out 14:32." through the same path (`POST /api/cad/settings/dispatch
  {action: "voice_preview"}`).
* Stations and all-in-one keep Kokoro (`tts_engine = "kokoro"`); `polly` works there too with AWS
  credentials in the environment, falling back to macOS `say` like Kokoro does. All-in-one also needs
  `SIZEUP_ALLOW_OUTBOUND=1` for Polly, Transcribe, S3 and pushes (`sizeup/outbound.py`: outbound is off for any
  `python -m sizeup` that is neither the hub under its supervisor nor a station).
* **After the answer (#426):** a dispatch, add-on or upgrade is logged and answered at once (a few ms; it
  used to wait 2-3 s for Polly). Its row starts `audio: "pending"`; one worker (`sizeup/cad/voicequeue.py`,
  at most 32 waiting) renders the voices in the order sent, hands each to the transmitter, then writes the
  row (`ready` with the WAV, or `failed` with the same notes as above) and pushes the state. The page shows
  the dispatch with "Voice…"; each voice it waits for plays once, in the order sent, whatever is selected by
  then. A preview answers with the text only; the page asks for its audio in a second call (`{"audio": true}`).
  **Never stale:** a voice not started 45 s after its dispatch is not rendered ("Voice too late: text only"), one
  render gets 25 s at most ("Voice too slow: text only"), and the page never plays by itself a voice that comes
  more than 45 s after its dispatch. **Handover:** the key-up and every write (the row, `audio.sqlite`) are the
  lease holder's only (`Cad.may_write`, the fence), checked before them. At a drain the voices get 6 s; what is
  left stays pending, and the next task renders it at its start (`Cad.resume_voice`, the tones kept in
  `dispatches.audio_tones`) if it is still under 45 s old, else fails it ("Voice not rendered — the hub
  restarted first: text only"). The dispatch itself is never lost: only, at worst, its audio.

**Seam for transmission (M2, not built):** keying a radio stays on the station. The hub already
stores and serves the rendered WAV for every dispatch (`dispatch-audio/` + `audio.sqlite`, `GET
/api/cad/dispatch/<id>.wav`); when transmit is turned on, the hub's transmitter will hand that same
WAV to the station (a job, like `tts` in reverse) for it to key up and play. The voice is never
re-made on the station for that. Until then transmit stays off (`NullTransmitter`).

## Who is signed in (the operator from Cloudflare Access)

> "can we get the auth info from the cloudflare access auth to identify email that was authed with
> one time code to set the operators name dynamically?" (user, 2026-10-07)

Access sends every request it lets through to the origin with a signed JWT
(`Cf-Access-Jwt-Assertion`; the browser also holds it as the `CF_Authorization` cookie). With
`[cloud] access_team` and `access_aud` set, the hub (`sizeup/cloud/access.py`, stdlib only):

* **verifies it**: RS256 signature against the team's keys from
  `https://<access_team>/cdn-cgi/access/certs` (cached an hour; fetched again for an unknown key id,
  at most every 30 s; the cached keys are kept if a fetch fails), `aud` contains the AUD tag, `iss`
  is `https://<access_team>`, `exp` / `nbf` with 60 s leeway. Any other algorithm (`none`, `HS256`)
  is refused. The `Cf-Access-Authenticated-User-Email` header is never trusted on its own. A token
  that passed is kept (its SHA-256, the last 1,024) so later requests skip the RSA check: `exp` /
  `nbf` are still checked on every request, and a key the refresh no longer has ends its tokens.
* **requires it** on every page and API except `/healthz` (the health check) and `/api/station/*`
  (the station's bearer token): 401 otherwise. A service token's JWT (no email, `common_name` =
  client id: the station) is a machine and never an operator.
* **uses the email as the operator**: every CAD write (events, notes, dispatches, unit status, run
  cards, radio IDs, Settings edits and their audit) records the signed-in person, whatever the page
  sent (`CadApi.post`). The name comes from **Settings → Users**, where an operator can have a
  sign-in email and a callsign; someone signing in for the first time is added under their email
  as a viewer, "not named yet", for an admin to name and give a role. Recorded as `Alex <alex@example.org>` (just the email
  until named): the chronology shows "Alex" with the email as its tooltip, the audit log and CSV
  exports the whole thing.
* **shows it**: `GET /api/cad/whoami` → `{email, name, callsign, source: "access" | "none", role,
  enforced}` (with Access also `active`, `may`, `bootstrap`, `admins`); the CAD's Operator field then
  shows the name, read-only ("Signed in with Cloudflare Access as ...").
* **warns before it ends** (#818): how long a sign-in lasts is the Access application's *Session Duration*
  (Zero Trust → Access → Applications → sizeup), not a sizeup setting; the console reads the token's `exp`
  (`GET /api/session`); the header's profile button (top right: initials, its menu: who, "Sign-in until 14:32", or "tomorrow 14:32" / "Wed Dec 16, 14:32" when not today,
  Re-sign in) gets an amber ring and "9 min · Re-sign in" from 10 min before, a red ring and "Signed out · Re-sign in"
  after (the read-only Operator field is folded into it), and *Re-sign in* signs in again in a pop-up (`/reauth`; before the end `/reauth/start` first drops the
  still-good `CF_Authorization` cookie, as nothing renews a token early) without reloading the page or its audio.

Without both keys (all-in-one, the station, local dev, a hub not set up yet) nothing changes: the
Operator field is typed or picked, as before. The hub logs which it is at startup.

**The AUD tag:** Cloudflare dashboard → Zero Trust → Access controls → Applications → **sizeup** →
Overview → *Application Audience (AUD) Tag* (64 hex digits). Use the `sizeup` application's (the
hostname's), not the `api/station` service-token application's. Not a secret: it goes in
`deploy/hub/config.hub.toml` (`access_aud`) or `SIZEUP_ACCESS_AUD`.

### Roles: who may change what

> "admins should be able to set users, dispatchers should not, but first login should be able to set
> whatever i guess... [once there is an admin] i should only be able to be the one to make changes?"
> (user, 2026-10-08)

Each user in **Settings → Users** has a role. On the hub with Access on, it is **enforced** for the
signed-in person (their row, by email), server-side, on every POST (`sizeup/cad/api.py` `WRITES`,
checked in `CadApi.post` and, for the monitor's own POSTs, in `server.py`):

| Role | May |
|---|---|
| platform_admin | everything: the hub itself (push topics and other secrets, station / STT-worker / adapter tokens, AWS spend and engine per channel, audio and transcript retention, logs, receivers and radio hardware, data-source schedules, import, deleting attachments, the radio pre-alert rules and settings and the ATC talkers switches (Platform > Alerts > Intel), every platform admin's account) |
| app_admin | the department's own: Settings lists, run cards, units, dispatch wording and tones, places and addresses, hydrants, radio names / services / folders / views / Main, alarms, map and display, premise levels, transcript corrections, the vocabulary phrases, and users **below** platform (add / edit / deactivate dispatchers, viewers and app admins). Everything a dispatcher may. Never grants platform_admin, never touches a platform admin's row |
| dispatcher | run calls: create / edit / accept / dismiss / close events, notes, recommend, preview, dispatch, upgrade, attach, return, put a transmission on an event, unit status on the board. **No** Settings of any kind (lists, run cards, units and their home station, dispatch wording / tones / channels / voice / arrival estimates, users, import, reset), the radio-ID registry, the talkgroup / mode switches or re-running speech-to-text |
| viewer | look only (no writes) |
| deactivated (any role) | look only, "Your account is deactivated" |

**Profiles** (#1273, `[mobile] features` with `"profiles"`, off by default): each person has a company (with its home
firehouse), at most one rank, qualifications and an **app role** (Firefighter, the default; Chauffeur and Officer to
start with). App
admins and up set them on the person's page ([Settings → Users](#settings--users)), and keep the lists under Settings >
Users > Companies and titles: companies, ranks, qualifications and app roles. Each qualification has a tick for whether
it counts as a driver (ECC, LCC and RCC to start with), and each rank and qualification may name an app role to suggest
(to start with: Lieutenant and up, Officer; a chauffeur qualification, Chauffeur), only one listed after what the person
has, and an admin confirms. Removing an app role puts its people on Firefighter, which can be renamed, not removed.
What a role may do is in the code (`rbac.APP_MAY`), by id: a role an admin adds does only what every member does.
Only a platform admin sets a platform admin's titles, and an app admin cannot remove a
company, rank, qualification or app role that a platform admin has. Renaming and reordering a list entry is fine for an app admin.
Each person a removal clears gets their own line in the audit log. Company, rank and qualifications show to everyone
signed in; app roles only to admins, and each person their own. Each signed-in person picks their own
company in the profile menu > My profile (`/api/cad/profile`). A title or an app role gives no website access. The
settings export carries none of it, and an import keeps what is there. **Off**, none of this shows: no tab, no fields,
nothing on the list's lines; the hub refuses writes to it, and titles stored earlier count for nothing (nobody is asked
which rig). They stay stored and count again when it is back on.

To remove a member, deactivate them in Settings > Users. Removing them from Cloudflare Access does not end the
phone app's sign-in ([mobile-api.md](mobile-api.md#device-sign-in-558-what-shipped)).

Each POST needs a level: `read` < `active` < `dispatch` < `app` < `platform`. platform_admin has all five,
app_admin up to `app`, dispatcher up to `dispatch`, a viewer `read` (an active viewer also `active`: a vote
or a note on a radio pre-alert). `sizeup/rbac.py` holds the tables: `SECTION_TIER` (every
`/api/cad/settings/<section>`), `READ_TIER` (the GETs above read) and the mixed routes by what the body sets
(`stt`: the vocabulary phrases are `app`, the push and the AWS limits `platform`; `/api/talkgroup`,
`/api/talkgroup-group`: Main is `app`, record / tier / transcribe / alerts `platform`). A refused write is a
`403 {"error": "Platform admins only (you: app_admin)"}` (and the like), logged on the hub and in the person's
activity (below: `CAD activity: <email>: Refused: settings/notify (needs platform; app_admin) (POST
/api/cad/settings/notify) ip=...`). A write route, settings section or read not classified is `platform`
(deny by default); `tests/test_roles_tiers.py` fails when one has no explicit tier. The users section checks the
actor again where the row changes (`Settings._users_op`): an app admin can't create or promote to
platform_admin, nor edit, rename, re-email, demote or deactivate one; a role change to or from platform_admin
has its own entry in the users audit. Import is platform only.

`/api/cad/whoami` says `may` (the role that counts now), `tier` (platform | app | dispatch | read) and the
legacy `admin` boolean, true for a platform admin only (never for an app admin, so a client reading `admin`
neither gains nor loses; an old console page left open that compares `may` to `"admin"` shows read-only until it
is reloaded, the server's checks are unchanged). The mobile API (`/api/v1`) gates on those levels and gives
an app admin and a platform admin the same content (premise and pre-plan levels read both as `admin`).
Existing `admin` users became `platform_admin` in the store (`operators.role`, on open: idempotent); an
import of a file from before (role `admin`) maps to platform_admin, an export writes the new names. A few reads are
limited (`READ_TIER`: the push topics, health, perf, stations, STT workers, the adapter password, metrics, reception
the activity of others and the intel rules page are platform; the intel export, the hydrant list, the search and
pre-plan CSVs and the transcript corrections are app). The rest are not: everyone
signed in sees the console, Settings (read-only), the records and the settings
export (the same users and emails Settings already shows them).

**Rollback hazard (2026-12-03):** the store rewrites `operators.role` `admin` to `platform_admin` when it opens.
A build from before the tiers, run on that database (a rollback, or a Litestream restore of a file migrated by
this build), finds no `admin`, so it is in the "no admin yet" state below: **everyone signed in may change
everything**. Do not roll back or restore to a pre-tier build after the migration without first resetting the roles
(`UPDATE operators SET role = 'admin' WHERE role = 'platform_admin'; UPDATE operators SET role = 'viewer' WHERE role = 'app_admin';`
on the file the old build will open), before it starts.

**No admin yet:** until there is an *active platform admin with a sign-in email*, anyone signed in may do what
a platform admin does, so the first person can set things up (Settings says "No admin yet: anyone signed in
can change settings. Make someone an admin."). Someone signing in for the first time is added as a
viewer (read-only), for an admin to raise in Settings > Users, where new people are listed first. **No lockout:** once there is such an admin, the last one can't be demoted, deactivated or
have their email removed, and a settings import can't leave none (`409`, dry run included): make
someone else an admin first.

The console shows it (`cad.js` `canDo`, `applyRoles`; the server is the check, the page only hides or disables): an
app admin sees the platform-only cards disabled or gone and no platform_admin choice in the role picker. For a dispatcher Settings is read-only (every control
off but the section tabs, filters, records and export) under "Settings are read-only for dispatchers
— ask an admin (Alex)"; for a viewer or a deactivated user every action on the dispatch screen is
off too, under a banner. Without Access (all-in-one, the station, a hub without the keys) the role is
recorded, not enforced: a typed or picked name is no proof of who is at the console.

### Activity log

> "lets add some per user logging too" (user, 2026-10-08)

With Access on, the hub keeps one history per signed-in person (`sizeup/cad/activity.py`, the
`user_activity` table in `state/cad.sqlite`, so Litestream backs it up), each row with the time, the
route, the incident number when there is one, the visitor's address (`Cf-Connecting-Ip`) and browser:

| Kind | When | Summary, e.g. |
|---|---|---|
| `signin` | once per Access login (the token's `jti` / `nonce` / `iat`), not per request | Signed in |
| `action` | every write that went through (`CadApi.post`, and the monitor's own POSTs) | Created 26-000015 STRU/RESD at 1 Main Street · Dispatched 26-000014: E60, L31 · Set E60 to OS (pump) · Changed settings: users/Sam role · Talkgroup 307: record on |
| `refused` | every 403 from the roles above, and the last-admin 409 | Refused: settings/users (needs app; dispatcher) |
| `search` | a Search page query or its CSV (#403), the pre-plan CSV | the filters and the count |

Summaries name what changed, never whole bodies or setting values (those stay in the settings
audit); previews and recommendations change nothing and aren't logged. Each row is also one line in
the server log (`CAD activity: <email>: <summary> [<number>] (<route>) ip=<ip>`), so CloudWatch has it.
Each person's *last seen* (time, address, browser) is kept on their Users row, written at most once a
minute. Rows older than **90 days** are dropped (on start and daily). All-in-one, the station or a hub
without Access record nothing here: the chronology and the settings audit are unchanged.

`GET /api/cad/activity?email=&kind=&since=&limit=` (newest first) and
`GET /api/cad/export/activity.csv`: an admin reads anyone's (no `email`: everyone's) and exports
it; anyone else reads only their own (`403` for someone else's, and for the CSV). **Settings → Users**
has an **Activity** list (a kind filter, *All users* and CSV for platform admins; *My activity* for everyone else),
and each person's page shows their last five lines and the address they were last seen from, to who may read them.

### Settings → Users

The list is one line a person (name, callsign, role, rig, phones signed in, last seen, new or inactive); a new
sign-in is on top. A line says *Alerts not set up* when none of the person's signed-in phones has its alerts set up.
A line opens that person's page (`#settings/app/users/<id>`): name, email, callsign, role,
activate / deactivate, *Incoming page*, their rig, their phones and their recent activity. With profiles on it also
has company, home firehouse, app role, rank and qualifications (the role is then *Website role*), and the list's line
shows rank and company. **Add** opens the new
person's page. A part the viewer may not see is left out: phones are everyone's for an app admin and above, else
one's own; activity is anyone's for a platform admin, else one's own.

- **Rig:** "No phone signed in", "Their phone isn't chosen for this rig yet. It is chosen on the phone.", or "Rig
  phone: <its name>". An admin can clear the choice, never make it.
- **Phones:** name, app version, last seen, when the sign-in ends, Revoke, and what the hub knows of its alerts:
  *set up* (registered and nothing has refused it, which is not proof that an alert arrives), *not set up*, *turned
  off on the phone* or *failing*. No word where push is off.
- A phone whose sign-in email is on nobody listed is under the list, to revoke.

### Your own choices: map layers (#823)

The map layers a person turns on and off (the Overview / large map / wall board set, the event-map set, the Layers
box's folded groups, *hide down cameras*) and the Pre-plan layer follow the signed-in person to any browser or device.
They are kept on the hub (`sizeup/cad/prefs.py`, the `person_prefs` table in `state/cad.sqlite`, replicated with
everything else), under the person's **Settings → Users** row (its id: a renamed person or a changed sign-in email keeps
them).

- `GET /api/me/prefs`: the caller's own, all namespaces (`{signed_in, id, prefs}`). `PUT /api/me/prefs/<ns>`
  (`map_layers`, `preplan`): one namespace replaced. Only ever the caller's own (nothing in the request can name
  someone else), viewers too; never in `/api/v1`. Only booleans in the known shapes; 16 KB per namespace, 32 KB per
  person. Written without a CAD rev (no console state is rebuilt for it); a hub task that isn't the leader answers
  503 and the page sends it again.
- The page (`static/me-prefs.js`): this browser's copy (localStorage) first, so the map never flashes the defaults;
  the hub's copy then wins. A change goes to the hub a second later, as one write for a burst of clicks. A browser's
  choices from before this are sent once, the first time its person has none on the hub. Signed out, offline or a
  handover: kept here and sent again; nothing waits on it. Another open console takes a change on its next load.
- **Shared screens.** Each browser remembers whose its copy is: a different person signing in on it gets their own
  choices (or the defaults), never the last person's. **/monitor** (the wall board) uses the *overview* set of
  whoever is signed in on that screen: sign it in with the account whose layers the board should show (a change made
  on the board is that account's everywhere).
- An event's own layer set (a dispatcher's change on its map) stays the event's, for everyone who opens it.
- All-in-one, or a hub without Access: nobody to keep them for; the browser keeps them, as before.

### Live audio on every view: the live player and Listening

Live radio follows the dispatcher around the console (`static/live-player.js`): **Listen** in the header (the one
control; the Radio view has none of its own) turns it on with one click (the browser's autoplay rule), and a strip under
every view (Overview, Incident, Radio, Search, Settings) shows what plays: service, channel, talker, elapsed, how many
wait, play / pause, skip (`]`), mute (`M`), volume, *<Our calls view> only*, **Listening** and *Go to* (its row on the
Radio view). The page never reloads between views, so a clip is never restarted. /monitor keeps its own **Sound**.

- **What plays** is each person's own (`PUT /api/me/prefs/listen`, validated in `sizeup/cad/prefs.py`): a level
  (*Priority*, *Normal*, *Off*) per target. A channel's or frequency's own level first (also from each row of the Radio
  rail); then the person's **views**, the same ones as the Radio rail's VIEWS (the department's and their own, their
  names, badges and order, the hidden ones left out): the first view that holds the transmission and has a level
  decides; then a system's. A new person: the Our calls view Priority, the rest Off. Volume, mute and on/off are the
  device's own. Rename, reorder, add or hide a view and Listening follows at once: there is no second list.
- **Our calls** is the seeded view with id `ours` (whatever it is named now: *Our calls only* takes its name). What it
  holds is its filter (✎ on the Radio rail, or Settings > Radios > Views); the filter's *Our calls* item is the channels
  and talkgroups with **Main** on in Settings > Radios > Channels, and nothing else: FM channels have the switch too
  (settings `radio_main`; on by default, an airband channel's off), a talkgroup's is its own. The hub decides it for
  every row it serves (`ours`, `Cad.row_ours`) and for the Radio page's Main and Our calls view (`Cad.not_main`), so a
  switch changed counts at once, for old rows too. The hovers list those channels by their one name.
- Rules from before the views (`ours`, `svc:<service>`) move to the seeded view of the same id where it still exists;
  one without (Fire, Other) is kept and still applied, after the views and systems, unshown. *Mute police* is gone (a
  view can hold police): an earlier page's `mute_police` is taken and dropped.
- **Priority** plays first and, while listening, is never dropped for age; over a Normal one it interrupts (the Normal
  one resumes after, unless too old), ducks it or waits, as chosen. **Normal** ones queue oldest first and are dropped
  once older than *Max age* (60 s, from the start: when they come, when they come up to play) or when 15 wait. An
  emergency (the row's `emergency` flag or an alarm, `alarm_level`) on a channel you listen to plays as Priority.
  Key-ups never play.
- **After a pause or a hold** (Pause, the sign-in hold, a clip played by hand; never a re-arm or a sign-in alone), on
  resume: a Normal one older than Max age goes, and a Priority one that **ended** more than Max age ago (its clip's
  arrival when it has no end) goes, so a long dispatch just over stays. An emergency never goes; nor the clip the
  sign-in held (#818), nor a stream still on the air.
- **Skip to now** (the dock's ⏭⏭ beside Next, or `}`): disabled with nothing queued; its badge is the count, its hover
  the oldest one's age. It drops the backlog as skipped (never heard), all but an emergency and a Priority one newer
  than Max age, which play first in air-time order; then the present: a stream on the air, joined live (or kept, if it
  is playing), else the next transmission. Paused, it plays on. A clip of a transmission over before the click that
  arrives later is skipped too. An alarm that comes later
  (from the transcript) counts: a queued row is refreshed by its next delivery.
- **Load**: no timer of its own. When the state push's `comms_rev` moves, one
  `GET /api/cad/comms?view=all&type=radio&changed=<cursor>` (what changed since; the hub's #419 gate decides what this
  person may hear), only while it is on. A clip played by hand holds it until that clip ends or is paused.
- **Live** (the dock's quick toggle, the person's own: `listen.live`, default on, kept on the hub with the rest of
  Listening): off, the player plays finished clips only, as before #1006, and sends no live demand (`/api/live/want`
  with `sources: []` once, then nothing) and no `GET /api/live/<sid>`. Off mid-stream: the stream stops at once and its
  clip plays from where live stopped. On again: from the next key-up, never a transmission already on the air. The same
  browser's other tabs follow at once (the storage event); other devices on their next load.

### Live audio from the key-up (#986): the station's side

FM traffic (FG1, FG2), South 2 paging and airband can be heard from the key-up, not only once the clip is whole (a page
is ~36 s to first audio as a clip, ~2 s live). The admin's rule: **only for someone listening**. The hub works out the
channels its listeners want (the global player on, a Listening level of Priority or Normal) and says so in every
answer to the station (`live_want`: `{rev, lease_s, channels: ["fm:FG1", "fm:South 2", ...]}`). The station streams
those, and only those, while the lease holds. With nothing wanted, an expired lease or no hub, it encodes nothing and
sends nothing. A channel with Record off is never streamed. **Live chunks are never the clip.** The clip, the row, STT,
intel and the archive come from the complete recording posted at the close, exactly as before.

- **Capture** (`sizeup/radio/liveaudio.py`): on the live tap, after the squelch. A stream starts once the squelch has
  keyed, so a noise opening makes no stream, and its chunk 0 begins at the 0.2 s pre-roll. It runs in 250 ms chunks of
  8 kHz G.711 mu-law (the clip's band filter and de-emphasis, and one gain per stream: the gain the channel's last
  clips were given, from the first sample (a paging channel: its pages', apart from its voice-only transmissions),
  drifting at most 6 dB at 1 dB/s by the speech it hears, tones left out, and down fast only while speech is being
  soft-clipped; a paging stream with 3 s of speech and no tones moves its range to the voice-only clips' gain and
  comes up to it at 2 dB/s, and tones after that bring it straight back down; kept in `live_gains.json` beside the
  clips; #1050, #1059). The sid is `<label>-<start ms>`, the row's id. At the end it sends `clip` (the clips it became, with offsets), `dropped` (no row) or `lost` (stopped, the
  want lapsed, or cut for the cap). Key-up cuts and a paging continuation stay in one stream. It costs about 1.2 ms of
  one core per second of streamed audio on a current laptop, and about 0.01 ms with nothing wanted.
- **Lane** (`sizeup/cloud/livelane.py`, thread `hub-live`): `POST /api/station/live` every 250 ms with every stream,
  one POST in flight, a 2 s timeout. It is best effort: a chunk is never resent and never sent after 2 s, and an end is
  resent for up to 10 s. Only a key the hub wants now is streamed. The cap is 8 streams with audio flowing (a `closed`
  one, its end pending, holds no slot; 8 x 128 kbit/s of 16-bit PCM, ~180 KB/s in the POSTs), ranked by the key's level
  (Priority in `live_want.priority`, else Normal; an emergency ranks as Priority, but only on a wanted key: an
  emergency nobody wants is never streamed), then paging > fire traffic = P25 > airband. A key only the app's listens
  want (`live_want.phone`, ours also in `phone_first`, #1291) ranks under Normal, emergencies too (above the other
  phones' ones); while a console wants any channel, a slow or failed POST cuts phones' streams (one slow POST: the lowest, for at most 10 s without another; worse: all, back one at a time), and a stream
  refused or cut as a phones' is offered again once a console asks for its channel; the hub sends these
  only to a station with `live_phone` in its caps, and asks an older one for phones' keys only while the whole set stays
  within 8. A higher rank cuts the
  lowest rank's newest stream (`lost`: the clip plays); at an equal rank the new one is refused. A POST over 1 s
  pauses new streams (a console's takes the lowest phones' one's place). It holds while an event has waited 1 s in the outbox. The STT lane waits for live, except a
  pre-alert or fireground input, which waits only for the POST in flight, and it still gets a POST every second.
  Counts are in the status (`live_audio`), and so is the STT lane's lag (`stt_input.lag_s`).
  A console that joins a P25 transmission late may hear its tail again in the clip, as late FM joins do.
- **Stop**: the answer to a live POST may carry `stop: [sid, ...]` (at most 64): streams the hub will not take. The station
  cuts each at once (nothing more encoded, queued chunks dropped) and sends nothing more for it, not even an end. A
  hub without `stop` changes nothing.
- **Poll**: while the hub has `live_audio` the state post goes at least every 3 s (about 0.2 KB), so the first listener
  waits at most that long.
- Contracts: `station-live`, `station-live-answer` (contracts/); the route is listed as `designed` until the hub
  serves it.
- **Live vs clip, measured** (`sizeup/radio/liveab.py`, `[radio] live_ab`, on by default): at most one stream per
  channel per 2 minutes (FG1 and FG2 share one: the log's repeat limit folds digits), of those someone listened to,
  keeps the audio it sent in memory (60 s at most, mu-law or 16-bit PCM). A clip that does not correlate with it (under
  0.3) is counted `unaligned` and left out. At its end it is
  compared with its clip (the PCM the clip's WAV got, from memory) on a worker thread, and both are dropped. One
  `live A/B ...` line per stream (its longest clip) in the station log (level, gain pumping and attack, octave tilt, residual tones,
  chunk-edge steps, the limiter, the floor), and a `live A/B hour ...` line of medians per channel. A sampled stream that is not compared gets a
  `live A/B <label> <sid> <kind>: not compared: <why>` line (ended without a clip, clip missing, under 1 s of overlap,
  unaligned with its r). An hour after the first admitted stream, `live A/B hour: <n> sampled, <k> compared ...` gives the count
  for each reason and the streams not sampled for the channel's 2 min slot. It is a `live A/B warning: ...` when none was compared. Nothing is stored.
  Counts are in the status (`live_audio.ab`).

### P25 live (#1036)

Digital talkgroups use the same lane as FM, from the key-up. The patched trunk-recorder sends each transmission of a
wanted talkgroup as it is written (`deploy/trunk-recorder/README.md`, "Live tap"); `sizeup/radio/livep25.py` receives it.

- **Wanted.** A talkgroup is wanted when a listener has it at Priority or Normal and the lane is on: the hub puts
  `p25:<system>:<tg>` in `live_want.channels` (Record on, a tier that records, not encrypted). The station writes the
  system's wanted talkgroups to `live_want.json` for trunk-recorder. Nothing wanted or a lapsed lease: nothing sent. An
  emergency streams only on a wanted key (it then ranks as Priority); on an unwanted key it never streams.
- **Switches.** Per system, in its trunk-recorder `config.json`: `"sizeup": {"live": "on"}` (default `off`), **and**
  `per_tx: on` (a stream's id is its part's, `<call>-t<k>`). `per_tx` `log`/`off` means no stream for that system.
- **Clip hand-off.** A stream ends with its clip: `clip` (id, `offset_s`: the clip's air start minus the stream's start,
  at least -0.3 s), so the player never plays both. A closed stream with no clip ends `lost` after 180 s (CLOSED_HOLD_S). A key-up or fragment that is no row of its own ends `dropped`; an
  encrypted call ends `dropped` at once; a gap, a cut or a lapsed want ends `lost`.
- **Start.** A stream starts after 0.16 s of voice over -45 dBFS or 0.32 s of sound over -56 dBFS (#1598: a talker whose radio
  comes in low), measured before any gain. One begun on faint sound is lifted to the clip's level by what it has heard so
  far (a steady noise is not), no 20 ms of it more than 5 dB over that level (`LowVoice`).
- **Cap and tiers.** 8 streams in all, FM and P25 together (#1145). At the cap a new stream of a higher rank cuts the
  newest of the lowest rank (it ends `lost`); at an equal rank the new one is refused. Rank is the listener's level
  (Priority > Normal), then the kind: paging > FM = P25 > airband. A closed stream (audio over, end pending) holds no slot.
- **Logs.** Station: `p25 live: on for <systems>` at start and an hourly `p25 live: last hour: N datagrams (bad),
  N streams announced (N on faint sound), N never announced (N with a little sound, the rest silent), N refused; ended: ...; started over 1.5 s late: ...` (counts only), and
  `p25 live: a stream started N s late: <reason> (N s); wanted for N s`, a line per reason a minute at most: a quiet start; a
  faint one (speech under the announce level); the tap gave it late; the lane refused it first; its audio came late; its
  first POST was slow or failed. One of a second or more in which too little was heard to start: `p25 live: a transmission
  of N s not announced: N s of it came, loudest N dBFS, N s over -45, N s over -56` (before any gain; little of it came: its
  audio got lost on the way, not too faint), one a minute at most. One the lane refused and never took: `p25 live: a transmission of N s never went live:
  <reason>; a phones' key; N up; over N s later` (how long the lane went on refusing after it; FM and airband: `<label>: live
  wanted, no stream: ...` with the same). The lane itself: `live lane: slow uplink: a POST took N s (N KB of audio, N
  streams); phones' streams held off for N s`, `live lane: slow uplink over after N s: ...`, `live lane: a stream let in never went
  live: ...`. The hourly line has the live delay (`first sound N s after the key-up, slowest N s`: the first chunk with the
  lane, typical and slowest) and ends with the lane's refusals by reason, chunks dropped late, slow POSTs and the longest.
  trunk-recorder logs
  `sizeup live: last hour: ...` (sent, dropped, ended encrypted). **Health:** Settings > Station > Stations, Live column
  (streams now; sent, failed, refused on hover). The station state `live_audio` carries the P25 counts.
- **A quiet start** (#1494). At most 1 s is held before a stream is announced. When the station had the transmission from its
  first sample and what it left out is near digital silence (under -75 dBFS but for a click), the stream says so (`quiet_s`, also in the app's `stream` line)
  and the player takes that start as heard. Any other late start: the clip plays whole.
- **Level** (#1495). One gain per stream, a mix of what the talkgroup's last clips were given (`live_gains.json`, as FM's) and
  the clip's own measure of the speech so far, so it is right within the first second and moves at most 1 dB/s after. Its
  difference from the clip per talkgroup: the `live A/B ... p25` lines.
- **On or off for a system.** Edit its `config.json` `live` and deploy. MRRS (`deploy/trunk-recorder/systems/mrrs`):
  only its trunk-recorder restarts, between calls. The county (`deploy/trunk-recorder/config.json`): the whole
  sizeup-trunk-recorder service restarts at the update (MRRS with it). Every deploy restarts sizeup-station (one county
  adapter log-on, [restarts spend log-ons](../deploy/station/README.md)); the receiver binds `live.sock` at that start.
  Off: the key is removed and the next start does not bind it. Still needs `per_tx: on`.

## Config

Station (optional: the station page's Settings does the same; see `deploy/station/README.md`):

```toml
[cloud]
role = "station"           # the default until the switch is first used (state/cloud.json then wins)
hub_url = "https://sizeup.example.org"
# token: env SIZEUP_STATION_TOKEN or Keychain sizeup-station-token; Access service token: env
# SIZEUP_ACCESS_CLIENT_ID / _SECRET or Keychain sizeup-access-id / sizeup-access-secret
# keychain_prefix = "sizeup"
# outbox = "state/outbox.sqlite"
# outbox_max_mb = 300
```

Hub (`deploy/hub/config.hub.toml`, baked into the image; no secrets in it):

```toml
[cloud]
role = "hub"
public_url = ""          # or SIZEUP_PUBLIC_URL
offline_after_s = 15
audio_max_mb = 500
access_team = "<team>.cloudflareaccess.com"   # or SIZEUP_ACCESS_TEAM
access_aud = ""          # the sizeup Access app's AUD tag (or SIZEUP_ACCESS_AUD); empty = identity off

[cad]
db = "cad.sqlite"        # under SIZEUP_STATE_DIR (/data in the image)
```

Environment overrides (any role): `SIZEUP_HOST`, `SIZEUP_PORT`, `SIZEUP_STATE_DIR` (where relative
storage paths go: `cad.db`, `storage.clips_dir`, `cloud.outbox`), `SIZEUP_STATION_TOKEN` (station only),
`SIZEUP_PUBLIC_URL`, `SIZEUP_HUB_URL`, `SIZEUP_ACCESS_CLIENT_ID` / `_SECRET`, `SIZEUP_ACCESS_TEAM` /
`SIZEUP_ACCESS_AUD`, `SIZEUP_STATUS_TOKEN`. `[cloud]` values are
only read with a `[cloud]` section: all-in-one ignores them. Everything the hub's task sets:
[the hub container's environment](#the-hub-containers-environment). The shipped `deploy/hub/config.hub.toml` carries
the real `access_team` and `access_aud` (neither is a secret); the block above is the shape.

Run a hub on any machine without radios:

```sh
export SIZEUP_STATE_DIR=$(mktemp -d)
python -m sizeup --config deploy/hub/config.hub.toml          # http://localhost:8090/cad, /healthz
# a second shell, same SIZEUP_STATE_DIR, for a station's token:
python -m sizeup.cloud.stations --no-lease add <station id>
```

### The app's API switches (`[mobile]`, #619)

Alerts to the app (push through Amazon SNS; its switches, caps and the optional `SIZEUP_SNS_*` variables):
[mobile-api.md section 4.4](mobile-api.md#44-device-push-as-built-563).

The mobile API (`/api/v1`, [mobile-api.md](mobile-api.md)) is built on this hub, so it is inert until switched on:

```toml
[mobile]
enabled = false      # the master switch: off, /api/v1/* is a 404 in v1's envelope beside GET /api/v1/meta
# max_requests = 8   # v1's share of concurrent requests (1 to 64): over it, a 2 s wait, then 503 busy + Retry-After
# max_streams = 128  # v1's share of open streams (0 to 128; 2 a device; the console's streams are not counted)
```

- A hub (or all-in-one) key, never a station's: a station's config refuses the section, and an older release refuses
  a key it doesn't know. Unknown keys are refused. The config is read once at start: a change is one line and a restart.
- Off: nothing reads a token key, creates a table or sends a push, and `meta.features` reports every flag false.
- Per-feature flags (auth, reads, stream, writes, push, media, responders) are in `meta.features`, each off until its
  pull request is proven (`[mobile] features`: `auth`, `reads`, `stream` (with `auth`) and `incoming_page` so far; a settings
  policy); a route whose flag is off answers as if it did not exist.
- Rate limits are in memory per device (reads 10/s burst 30, writes 2/s burst 10: 429 + `Retry-After`), and per
  address for requests with no device token.
- The console refuses a device bearer on `/api/cad/*`. The hub's own Access check is skipped on `/api/v1/*` (a device
  token is the only identity there), but Cloudflare Access at the edge still applies to it, and admits only the
  app's service token: **no Access Bypass for the app's paths** ([mobile-api.md](mobile-api.md#33-auth-for-the-native-app)).
- The app's device sign-in (`/auth/v1/*`, the token key `SIZEUP_MOBILE_TOKEN_KEYS`, Settings > Users devices, the manual steps): [mobile-api.md](mobile-api.md#device-sign-in-558-what-shipped).

### The app's change log, `/api/v1/changes` and `/api/v1/stream` (#561)

One append-only log of references `(seq, epoch, kind, id, rev, at)` (no payload, no position, no transcript) in
`hub.sqlite`, behind the `stream` flag; the app's two views are the cursor read and the SSE stream
([mobile-api.md](mobile-api.md#34-live-updates-for-mobile)).

- **Tables** (`mobile_changelog`, `_head`, `_meta`) are made on first use while the flag is on (by the recorder's first
  run, never by a GET), in `hub.sqlite` only; a start writes nothing and an older release opens the file as before
  (`tests/test_startup_writes.py`, and a test in `tests/test_api_v1_changes.py`). With mobile or the flag off nothing creates
  them. **The log never writes to `cad.sqlite`** (a test compares every table before and after): it only reads it.
- **One line into the CAD:** `Store.commit_listeners`, called after each committed transaction with the CAD's lock held;
  it only sets an Event. A thread (`v1-changelog`, started by the first poke with the flag on, no timer) waits one second
  so a burst of commits is one transaction, serializes what the reads list (`Store.incidents_lean()`, the same scan the
  reads use: the open and last-day-closed incidents with their assignments and the newest chronology id of each, one
  index lookup per call, never the chronologies; and the units) and hashes it with `rev_of` outside the CAD's lock,
  compares with the last rev it logged and appends what differs. It skips a flush when nothing the console's state is
  built from has changed (`store.state_rev`: a transmission on no incident does not). Request threads never write. The first reader is told
  503 `unavailable` + `Retry-After: 1` until the recorder has made the tables and the baseline (the heads of what is on the
  board), so the first commit after the flag went on is a change. The lock order is in `changelog.py`'s docstring.
- **Alarms** (`kind: alarm`) are the items of `GET /api/v1/alarms`, built by the reads' own function, so the ids and revs
  are the list's: raised, acknowledged, cleared, put on a call and dropped from the list are each an entry (`rev: ""` for
  dropped). They have their own thread (a second `v1-changelog`) with no batch window, so a mayday is never held behind the
  unit scan: it scans on the commit, at most once per 0.2 s, and drops the reads' cached alarm list before it says
  anything. While anything is listed it also looks every 5 s (an alarm leaves the list by time alone), and a scan that
  fails is tried again after 1 s; a list that cannot be built is never read as empty. **The app still polls
  `GET /api/v1/alarms` about every 30 s in the foreground**: a mayday must not depend on one path.
- **Phones after a deploy.** Every connected phone's stream closes at once and each gets a 409. v1 serves `[mobile]
  max_requests` (8) requests at a time; a signed-in request over that waits up to 2 s for a slot (at most 512 wait)
  before 503 `busy`, so 64 phones reading at once measured none. Each phone costs a few ms of
  CPU. **So the app waits a random 0 to 5 s before reconnecting** after `close` `stopping`, `handover`,
  `epoch_changed` or `max_age`, a 409 or a 503 (not after its own network drop), then does it all at once: `/changes`, `/alarms`, the
  stream, the snapshot with the `If-None-Match` it has (a 304 when nothing changed, else about 75 KB uncompressed).
  `[mobile] max_streams` (128 by default, which is also the most) is how many phones can be connected at all; a stale
  stream the hub has not noticed yet counts until it does.
- **A new epoch at every start.** The epoch is a random token made when the hub process starts (held in memory), and a
  cursor is `<epoch>-<seq>`, so a cursor from an earlier run answers 409 `epoch_changed` and the app resnapshots. This is what
  makes a restore safe with nothing to check: after a crash failover Litestream may restore `hub.sqlite` about a second
  behind with a lower `sqlite_sequence`, and without a new epoch the new process would number entries a stream already sent.
  **Cost: every hub restart or deploy makes each connected app resnapshot once** (a 409 and one snapshot read). **Runbook
  after restoring `hub.sqlite` or `cad.sqlite`: nothing to do**: the restart that follows a restore is a new epoch. Rows of
  an earlier run stay until retention prunes them and are never served (a new epoch's cursors start above them). The heads
  are rebuilt from the CAD at each start.
- **After a handoff, a stream reconnects**, gets one 409 for its old cursor, takes a snapshot, and follows from the new
  head. A drain does not write what is still waiting (no cursor could reach it: the next run is a new epoch). A fenced task answers the existing 503 and writes nothing.
- **Retention:** 7 days and at most 100,000 rows, pruned hourly in passes of 5,000 rows; an older cursor is a 410 (`oldest`),
  another epoch (or a cursor ahead of the log) a 409.
- **Streams:** 2 per device (a third replaces the device's oldest, which ends with reason `superseded`: a phone that
  changed networks leaves a stale stream open) and `[mobile] max_streams` overall (the only 429 `too_many_streams`), 15 s heartbeats, a bounded queue
  per stream (256: a slow client is closed and resumes from the database), a 10 s write timeout, and each ends on a drain, a
  lost lease, the flag or the switch going off, an epoch change, a revoked or signed-out device, a person deactivated,
  demoted or no longer allowed the route, or the client closing. Every 5 s it asks `Feed.valid` and the handler's own rule
  (`V1._forbidden`: `reads.standing`, the route's `role`); a check that fails ends the stream (`revoked`). `hello` and `change` carry the SSE id the client resumes from. Who may ask is handler.py's, by the
  route's `need` and `role`, as for the reads (403 `user_inactive` or `forbidden`). A stream is in the
  server's `gate.inflight` until it ends; the drain closes the feed first, so `wait_idle` does not run to its timeout.
- **Cost** (`tests/test_api_v1_changes.py`, seeded `hub.sqlite`): WAL frames 100 changes in one batch 4, one transaction per
  change about 3 each, first use about 10. Read cost: each flush runs a few small queries (the open incidents, their
  assignments, the newest chronology id of each, the units), hashed outside the CAD's lock. A test counts SQLite's work
  for 20 calls at 10 and at 2,000 chronology events each and finds it the same. On an M-series Mac with the full unit
  list a flush is about 8 ms of CPU, nearly all of it the units (`store.units()`), at 0 or 2,000 events; the longest
  the CAD's lock is held is about 1.5 ms. At one flush a second at most, **the hub's slower, shared CPU needs a soak and
  CPU check (#446) before the `stream` flag is turned on.**
- **Who may hear (#558, #652):** `Feed.visible` is the reads' rule (active, may `read`; kinds incident, unit, alarm) and
  `Feed.valid` is `AuthService.valid`: the device not revoked, the person still theirs and active, and a refresh token
  still good (not signed out, not idle 30 days, not 180 days old). Both only read. A demotion also ends a stream. The log's
  references are a side channel for anything a person may not see: `visible` hides the entries but not that `head` and
  `cursor` moved, gets the reference and not the object, and an incident's `last_event_id` moves for every chronology
  event. Today every signed-in person reads every incident and unit, so this hides nothing yet; settle it before something
  is hidden.
- **Before turning `stream` on in production:** `features = ["auth", "stream"]` (`stream` without `auth` refuses to
  start) and the soak and CPU check above.
- **Not built:** the `wait=` long poll, `/api/v1/snapshot` (PR 4), the machine feed's view, `meta.epoch` (still null).
- **Off / undo:** take `"stream"` out of `[mobile] features` (off by default, and in the shipped configs). The tables may stay.

## Speech-to-text per channel: whisper on the station, Amazon Transcribe on the hub

> "lets try it [AWS Transcribe], but lets make it configurable, which channel in the settings gets
> recorded ... and of which, which gets transcribed, and which transcription to use, that will let us
> test aws transcribe on the important channels like South 2 paging, Fire/EMS 15 and our fireground for
> now, and use the existing model infra for the other channels" (user, 2026-10-08)

**Settings → Radios → Channels** (admins; `sizeup/channels.py`): one row per FM channel (FG1, FG2, South 2,
at the top) and per talkgroup, each with

| switch | on | off |
|---|---|---|
| Record | the transmission is kept (clip, monitor, CAD log) and forwarded | FM: the receiver keeps running (squelch, MDC IDs, Talking now stay live), nothing is kept or forwarded. Talkgroup: its existing Record switch (calls dropped on arrival) |
| Main | (talkgroups) up front in Radio | folded under Other talkgroups |
| Transcribe | speech-to-text with the Engine | kept without text ("Not transcribed") |
| Engine | **Local**: whisper.cpp large-v3 on the station (whisper-server, `127.0.0.1:8179`). **AWS**: Amazon Transcribe streaming, called from the hub with its task role; the station skips whisper and sends the clip with `transcript_pending: "aws"`. **Both**: whisper on the station and AWS on the hub; AWS's text is the transcript, whisper's is kept (`alt_text`, `alt_model`) and shown with ⇄ in the Radio view | |

Defaults (`[stt] aws_channels`): **South 2, FG1, FG2, Fire/EMS 15 (TG 307) and HPN Tower (#233): record,
transcribe, AWS**; HPN Tower (every airband channel) streams with its own vocabulary `sizeup-atc`
(data/atc/vocabulary.json, pushed with the PCFD one) and keeps AWS past the monthly limit with the pages and
Fire/EMS 15, because its transcripts are the airport pre-alerts, made on the hub (sizeup/atc.py: never on a station
that forwards); every other talkgroup as before (its Record switch, transcribe, local). Stored as CAD settings
overrides (section `channels`: only what differs from the default), audited under Radios, in the
settings export / import. Group switches (Record: all / none per talkgroup section) work as before.

**Where they apply.** The hub is the CAD of record: its choices go to the station as a `call`
`set_channel_prefs` job (the whole map, and whether the hub can take AWS audio now), whenever the
`sig` the station reports in its state push differs from the hub's — after a change, after the
station was offline or restarted, when the monthly limit is reached or a new month starts. The card
says *Applied on the station*, *Waiting for the station* or *Station offline 12:03: these apply when
it's back*. On a station that forwards, the channels are read-only ("set on the hub"). All-in-one:
applied at once, AWS only if that machine has `[stt] aws` and credentials.

**An AWS channel uses whisper whenever AWS can't take audio**: the hub without `[stt] aws`, no
credentials, or **the monthly limit** (`aws_monthly_limit_usd`, default $25, editable under Vocabulary)
reached: the station is told (`aws.ok = false`) and runs whisper; the row says "AWS off: local (why)".
The cost line: *AWS this month: 214 min ≈ $2.14 of $25 limit · PD 90 min ≈ $0.90 of $15* (billed seconds per month
in the CAD database, `meta` `aws_usage:YYYY-MM` with each channel's share; a new month starts at zero).

**Police on another P25 system** (radio-intel PR 3): PD dispatch on MTA MRRS (`p25:mrrs:9211`) defaults to AWS
(`[stt] aws_channels`; Settings > Radios switches it to Local or Both like any channel). It has **its own monthly
budget**, `aws_context_budget_usd` (default $15, Settings > Radios > Vocabulary "PD $"), counted apart
(`meta` `aws_usage_context:YYYY-MM`): police never spends the fire limit or its reserve, and the fire limit running out
never stops police. Past its own limit the hub tells the station (`aws.deny`), which runs whisper on it (never
silence), and Settings > Station > Health shows a hint. On whisper for that reason its clips queue in their own class
(`CONTEXT_FALLBACK`: above the other context clips, still below every fire class and re-runs) and wait 30 min, not 10,
before they are shed; a shed while its budget is used up is a warning hint. Size the budget from real volumes with
`tools/stt_cost.py` on a local restore. Each source's profile (`data/stt/profiles.json`) gives whisper a short
police prompt (phrasing, the headquarters' callsigns from `data/pd_units.json`, the towns and their busiest streets;
never a talker's name) and AWS its own vocabulary **`sizeup-pd`** (`stt_vocab.police_phrases()`: the headquarters'
callsigns, 10-codes, police phrasing, the towns, every street of Port Chester, Rye and Rye Brook as said, their public
landmarks; from the gazetteer at runtime), pushed with the PCFD one (Push to AWS; the task role's `sizeup-*`
vocabulary permission covers it). The fire vocabulary and its respelling are never used on a police source, nor
sizeup-pd's on ours: a police "266" never becomes a fire callsign. Context clips the station's whisper sheds
(`stt_shed_context`, #300) are counted and shown as a Health hint, so lost recall never looks like quiet.
`tools/stt_cost.py` gives minutes a day and the AWS and S3 cost per source (aggregates only).

**How the hub streams** (`sizeup/transcribe.py`, stdlib: RFC 6455 WebSocket, AWS event-stream framing
with CRC32, SigV4 query signing in `sizeup/aws.py`): Transcribe streaming bills **$0.01 a minute in us-east-1,
per second with no minimum** (#423; it was $0.024 with a 15 s minimum per stream when this was built), and there is
**one long-lived stream per channel** (`wss://transcribestreaming.
<region>.amazonaws.com:8443/stream-transcription-websocket`, en-US, PCM, 8 kHz = the clips the hub
gets, `vocabulary-name` once the vocabulary is ready). Transmissions are fed back to back (100 ms
chunks at 2× real time, `aws_pace`) with 0.3 s of silence between them; each one's place in the
stream is kept, and the words of the final results (their start time) go to the transmission they
fall in, so a result that runs over two transmissions is split correctly. A transmission is done
when no open result starts inside it and a final result ended past it, or 1.5 s after its audio went;
a result still open gets up to 1.5 s more silence, then the stream is ended (which finalizes it).
The stream is ended `aws_idle_s` (120 s) after the channel's last transmission and opened again on
the next; while it waits it gets 0.1 s of silence every 10 s (Transcribe closes a stream with no
audio for 15 s; billed as audio: ~1 % of the idle time). Near the 4-hour stream limit a new stream is
opened between transmissions. Errors (BadRequest, LimitExceeded, ServiceUnavailable, a dropped
connection): what wasn't done is tried once more in a new stream after a backoff, then the
fallback; a 403 (no permission) falls back at once.

**Never dropped.** A transmission waiting for AWS shows at once as "Transcribing"; AWS's text comes
in like a re-run (`_retext`, model `aws-transcribe`). A page waits
for AWS's text before its dispatch is parsed. AWS failing: the hub asks the station's whisper
(`retranscribe`: the station keeps every clip's whisper input); the station unreachable too: the row
says "Transcription failed" with the reason in its model. "Both": AWS failing leaves whisper's text.
After a hub redeploy what was still waiting for AWS goes to it again (or to the station).

**Catch-up** (`sizeup/sttcatchup.py`). A context clip that whisper shed while it was busy ("Skipped:
busy") is run again later. The hub does this (all-in-one: the app itself), on its own thread, a few
clips at a time. Nothing is read or written for 5 min after the start.

- **Which clips.** The alert tier first, then the newest. Clips older than the max age (6 h by default)
  stay skipped. Rows that can't go now (given up, not transcribed, too long) are sorted out before the
  limit, so the clips behind them get their turn.
- **Fire first.** Nothing is caught up, on whisper or on AWS, while an emergency event is pending or
  active (or a page was queued in the last 30 min), an alarm is unacknowledged (either one created or
  updated in the last 12 h, so a forgotten one never starves it), an emergency window is
  open, a carrier is open or someone is talking. After that, whisper is used only once the station
  reports no fire, airband, live or alert clip waiting and at most 5 clips in its queue.
- **On the station** a catch-up clip sits under every other class (`stt.CATCHUP`). It starts only after
  90 s with no clip of ours heard (a clip that went to AWS counts, and so does the start of the
  process). It gets one greedy pass, one try, a 20 s timeout and no backoff, and clips over 30 s are
  refused. A fire clip never waits behind a queued catch-up clip; at most it waits for the one pass
  already running.
- **Engine and budget.** A police channel set to AWS goes to AWS on its own budget, up to 80 % of its
  month, never our budget or its reserve. Everything else goes to the station's whisper (`catch_up`).
  A catch-up clip failing on AWS never counts toward the breaker.
- **Quiet.** It uses the re-run path, so the text, model, history and change log behave like any
  re-run and the result reads `changed; catch-up`. But the words may be hours old, so nothing that
  alerts hears them: no alarm, ATC or airport pre-alert, status hint, possible incoming or dispatch step
  (`App._retext(quiet=True)`, `Comms.retext(notify=False)`, `catchup` on the station's `retext` event).
  The ATC watch also ignores any transcript of a transmission that ended more than 15 min ago.
- **Tries.** A failed try is written on the row (`failed: why; catch-up try N`), so the count survives
  a restart and a handover. It is tried again after 15 min, at most twice. A station call that itself
  failed counts for nothing; a station that refuses the call (an older build) isn't asked again for
  10 min.
- **People and updates.** Re-transcribe on a clip the catch-up holds promotes it to a normal re-run.
  Catch-up work never counts as "busy" for a station update, and the station takes none while an update
  is waiting.
- Settings → Radios → Speech-to-text: on/off and the max age. Settings → Station → Health → Speech-to-text
  queue: waiting, caught up in the last 24 h, given up, and why it is paused (also the perf gauges
  `stt_catchup_waiting` and `stt_caught_up_24h`).

**Vocabulary** (Settings → Radios → Vocabulary; `sizeup-pcfd`): the phrases AWS should expect —
seeded from the boards' spoken unit names (Engine 60, Ladder 31, Tower Ladder 2, Rescue 40, 23 98 …),
PCFD words (60 Control, Port Chester, Rye Brook, Fire EMS 15 …) and the 60 busiest Port Chester /
Rye Brook streets as said ("North Main Street"). AWS's rules for a phrase list: letters, apostrophes
and periods only, the words of a phrase joined by hyphens, ≤ 256 characters, **no digits**: numbers
are spelled out as said on the air ("Engine 60" → `Engine-sixty`, "23 98" →
`twenty-three-ninety-eight`), and Transcribe's "Engine sixty" is written back as "Engine 60".
*Push* sends it (`CreateVocabulary`, or `UpdateVocabulary` when it exists, SigV4 JSON API), polls
`GetVocabulary` until READY / FAILED, and new streams use it once READY.

AWS permissions: the hub's task role, from `sizeup-aws/12-transcribe.sh`
(`transcribe:StartStreamTranscription*`, the `sizeup-*` vocabularies). Credentials: `sizeup/aws.py`
(the environment, else the ECS container credentials endpoint, refreshed before they expire) —
written to be shared with the Polly voice. Config: `[stt] aws = true` on the hub
(`deploy/hub/config.hub.toml`); `aws_region`, `aws_channels`, `aws_monthly_limit_usd`, `aws_idle_s`,
`aws_pace`, `aws_vocabulary`; `aws_endpoint` / `aws_api_endpoint` point at a local fake
(`python -m tests.fake_transcribe`) for tests and dev.

`[stt] record_only` (#201): channels and talkgroups recorded but not transcribed unless Settings >
Radios > Channels says otherwise. The hub ships `[383, 3127]` (WCPD Ch 1, LLT Supervisor 1: about
1,800 clips a day off the station's whisper). The station's own config doesn't carry it: the hub
folds it into the channel map of the `set_channel_prefs` job (`channels.for_station()`, as
`{"transcribe": false}` per channel unless a Settings choice says otherwise), so any station,
including one on an older build, applies it as a plain choice and reports the same signature.

### GPU speech-to-text workers (#639)

GPU workers connect **out** to the hub, never the other way: a long poll for jobs, then the clip's audio, then the
text. The admin's gaming PC is the first worker, a dedicated box later. Each worker comes and goes as it likes, so a
clip waits for one only as long as its class allows. After that the clip goes the way it went before.

| file | what it does |
|---|---|
| `sizeup/sttpool.py` | the queue, with the whisper queue's strict classes; leases; the per-class budgets; the numbers |
| `sizeup/cloud/sttworkers.py` | the workers' tokens (`sw1.<id>.<secret>`, hash only, made on first use); the pool's switches; the API under `/api/station/stt/` |
| `sizeup/cloud/hub.py` | the routing (`_pool_first`, `_pool_done`, `_pool_fallback`, the catch-up's `pool` route) |
| `sizeup/sttruns.py` | every transcript as written, plus the latency per channel |
| `sizeup/cloud/infer.py` | the LLM lane: a worker's local model for the intel engine's JSON classifications (`submit`, `available`) |

- **Which clips:**
  - AWS-channel clips go to a ready worker first, then AWS, then the station's whisper.
  - Shed clips go to a ready worker first, before the station's whisper idles. Fire work doesn't pause them; they stay quiet (old words alert nothing). A clip the pool hands back is routed again next tick, with no try burnt.
- **When the pool is off:** with no worker added, or the pool switched off, nothing changes. A clip also skips the pool when its estimated wait (work ahead × the median service time) is over the class's budget.
- **Pre-alert clips** (pages, Fire/EMS 15, firegrounds, airband, police alert talkgroups) go to the pool only when all of these hold:
  - a worker is idle now: in a claim, with no job;
  - no other pre-alert clip waits;
  - the workers' recent time from claim to text on these classes is under 3 s.

  Otherwise they go to AWS, as before.
- **Catch-up:** fire work pauses it, on the pool too, so a worker busy on old clips never stands between a pre-alert and the pool.
- **Budgets per class:** `sttpool.BUDGETS` sets three limits for each class: how long a clip waits for a claim, the first lease, and the lease cap.
  - The pre-alert classes wait 2.5 s and get a 4 s first lease, renewable to an absolute 8 s from the claim. The deadline doesn't grow with the clip's length, and the job is decoded in one greedy pass (`fast`).
  - The pre-alert target is p50 ≤ 5 s and p95 ≤ 15 s, from the end of the transmission to its text.
- **Leases:**
  - Any of these sends the job to the next engine at once:
    - a lease that runs out;
    - a worker unheard for 12 s;
    - a job handed back (`release`);
    - a worker that starts gaming or pauses (its pre-alert jobs);
    - a revoked worker.
  - A worker holds at most 2 jobs at once, and a pre-alert job only when it holds none.
  - The heartbeat contract: a worker sends a request (state, extend or claim) at least every 6 s, during a decode too.
  - A pre-alert lease that is lost or handed back counts in the "quick" gate as its whole cap.
  - Repeated cooldowns double, up to 30 min, until a job is done.
  - A late `complete` gets 409 and is counted. It is never applied.
  - The queue lives in memory on the leader. After a restart, an AWS-channel clip is still `pending` on its row, and `_aws_recover` routes it.
- **States:**
  - `online`: takes jobs.
  - `gaming` and `paused`: no new jobs. A clip waiting with no other worker ready falls back at once.
  - `offline`: no word for 30 s.
  - `cooling`: three jobs lost in a row, so no new jobs for 60 s.
- **Admin:** Settings > Station > STT workers manages tokens and the switches (Add, Rotate, Revoke, Pool on/off, per class). Every change goes to the Settings audit (System). Settings > Station > Health has a "GPU workers (hub)" row and "Speech-to-text latency" by channel.
- **The LLM lane** (`sizeup/cloud/infer.py`): a worker that also serves a local LLM (llama.cpp's `llama-server`, next to its whisper; no cloud model) answers the intel engine's short JSON classifications.
  - `submit(task, messages, schema, deadline_s=20, priority=0, meta=False)` returns a Future: a dict that validates against the schema, or `None` (no worker, gaming, the deadline, an invalid answer). `meta=True` adds `{model, model_version, worker, latency_ms, tokens_in, tokens_out, why}`. It never raises and never blocks. `available()`: a worker advertising an LLM is ready.
  - Off unless a worker advertises one: every request may carry `models: {stt, llm, llm_version}`; `llm` empty means none now (a gaming worker stops its `llama-server`).
  - Its own queue (priority, then the oldest) and leases, at `/api/station/stt/infer/*` with the same token. A worker takes an infer job only while it holds no pre-alert lease, one at a time; infer leases never count in the STT pool's limits or estimates. A pre-alert clip that comes mid-generation makes the worker abort and hand the job back; it is leased again while 1 s of its deadline is left.
  - The lease is the job's own deadline. A worker gone gaming or paused, its LLM stopped, unheard for 12 s or revoked: the job goes back to the queue. Three invalid answers or lost leases in a row: no infer jobs for 2 min.
  - Switches: the pool's On (Settings > Station > STT workers) turns the lane off too (`available()` false, no claims). Each GPU worker has an "LLM jobs" switch there, on by default and audited; off, it gets no prompts (a job it holds goes back to the queue). Only a GPU worker's own token (`sw1`) reaches `/api/station/stt/infer/*`: anything else (a station's whisper in the pool) gets 403 and never sees a prompt.
  - Futures are resolved on the lane's own result thread, never on a worker's request thread or under a lock; a job is answered at its deadline (the lane wakes for the earliest one). A done-callback must not log the answer.
  - `available()` and `submit()` never wait: they read what the lane last worked out (set on every worker request, switch, lease change and tick, under a lock that never does I/O). The switches are read from hub.sqlite outside the lane's lock (the tick at most once a second, a worker new to the lane, and at once on an admin's change), and a claim asks the STT pool before taking the lane's lock.
  - The worker side (`deploy/stt-worker/worker.py`, `llm_url`): llama.cpp's `llama-server` on 127.0.0.1, its GGUF checked against a pinned SHA-256, a random API key per start, constrained output (`response_format: json_schema`); a pre-alert clip, gaming or a pause aborts a generation and hands the job back; gaming stops llama-server after 60 s. The model chosen: Qwen3-8B Q4_K_M, thinking off (the comparison: `tools/stt_worker/llm_eval/`).
  - Privacy: prompts and answers exist only in memory on their way to the worker and back. They are never logged, never in Health, `stt_runs` or a database. Health ("GPU workers: LLM") shows each worker's STT and LLM models, and per task the jobs an hour, p50 / p95, token counts and the failures by why.
- **Cloudflare:** each worker needs a Cloudflare Access service token. The recommended setup is a Cloudflare Access application of its own, scoped to `/api/station/stt/*`, so that token reaches nothing of the station's. This is an operator step.
- **Every transcript is kept:** the hub appends each one to `stt_runs`, from every engine (the GPU worker, AWS, the station's whisper).
  - The table lives in its own file, `stt.sqlite`, which is not in cad.sqlite and not in Litestream, so the handover never carries it.
  - Copies go to `s3://<backups>/<path>/stt/`, by the station metrics' scheme, every hour. They are not made at the hub's stop, because a deploy's drain has no seconds to spare.
  - A new task restores the same way the metrics store does (a shared helper): the newest copy, or the next readable one, merged column by column. Until that works it uploads nothing; Health shows "Transcript copies" and warns after 6 h.
  - A deploy can lose at most the last hour of run records. The transcripts themselves are in cad.sqlite.
  - Runbook, when Health keeps saying "not restored" because every copy is unreadable: delete the bad copies with an admin's credentials (`aws s3 rm s3://<backups>/<path>/stt/copy-<n>.sqlite.gz`; for the metrics, `.../metrics/copy-<n>.sqlite.gz`). With no copy left, the next turn settles empty and copies start again.
  - A run goes with its radio log row (that channel's transcript retention), and is kept 90 days at most.

  Each row holds:
  - the engine, model, worker and prompt hash;
  - the role (`text`, `alt`, `late`, `rerun` or `catchup`);
  - the raw text, the confidence and the words;
  - the class;
  - the clip's end, when it was queued, when the engine started and when it finished;
  - the wait and the run time;
  - the P25 `call_id` and `turn`, and the radio's `keyup` split.

  The station's whisper measures its own wait and run (`Transcriber._timing`) and sends them with the transmission. `radio_traffic.text_at` is when a row's first text landed (`updated_at` moves with every edit).
- **Station metrics:** each minute the station sends an `stt` record (sizeup/cloud/metrics.py, into metrics.sqlite: `stt_queued`, `stt_oldest_s`, `stt_shed`, `stt_done`, `stt_wait_p50` / `p95`, `stt_run_p50`). It holds the whisper queue's depth by class, its oldest waits, the clips shed, and the transcripts' wait and run.
- **AWS denied:** the hub logs when a channel loses AWS to the budget or the breaker, and when it gets AWS back.

### Whisper capacity across the cluster (#639 phase 2)

A station's whisper can be a worker in the hub's pool, so a clip from one station can be transcribed on another.

**Off by default, per station.** An admin turns it on per station: Settings > Station > Stations, "Whisper in pool" on that station's row, audited. Until then nothing changes.

The order is:
1. a GPU worker;
2. an idle station's whisper;
3. AWS, as its budget allows;
4. the catch-up.

#### A station's whisper as a worker

`sizeup/cloud/stationworker.py`, under the station's own identity (#555, "station:<id>"). There is no extra token, and revoking the station ends its worker.

Its own radios always come first, because whisper-server takes one request at a time. It claims only when all of these hold:
- none of its own clips wait;
- none of its own has been heard for 90 s;
- its CPU is under 85 %, measured from `/proc/stat` (on WSL that is the Linux side).

Limits on what it takes:
- only clips it decodes in 8 s at its own measured pace. It tells the hub `max_s`, and the hub never hands it a longer one;
- always one greedy pass;
- never a pre-alert clip, an AWS channel's clip, or its own station's;
- a GPU worker idle now gets each job first.

It re-checks right after a claim, and hands the job back if its own work came. While it decodes, if one of its own urgent, high or live clips comes, it closes the decode's connection and hands the job back. whisper-server stops a request whose client went away: "client disconnected, aborted processing", checked on whisper.cpp 1.9.4. Its own page then gets its text within a second of its normal time.

#### What a station hands to the hub's pool

`transcript_pending: "pool"`:
- A context clip, when its own queue is 60 s behind and the hub says a worker elsewhere could take a clip that long now.
- A clip it would shed, under the same condition. Otherwise it is skipped here as before; there is never a round trip back to the sender.
- First, at a stop, pages (one in its continuation window too) and Fire/EMS clips still waiting get up to 8 s with the station's whisper while the radios still
  receive (`App._stt_settle`, #1623). Once the FM and airband receivers are off, nothing waits for whisper any more.
- What it stops with (`App._stt_handoff`, #712's stop path). Pre-alert classes go only when the hub said lately that a GPU worker is idle and quick, one clip per such worker. Anything else goes while there is room. The rest is saved to `stt-queue.json` (written with fsync, and an unreadable one is kept as `.bad`). The next start queues it again at its own class, alerts as ever; a saved clip that already has its text is skipped. **A clip saved at stop reaches the hub only after the station restarts.**

  The clip whisper is on gets 3 s. If whisper finishes it before the exit, its text goes up first and the hub keeps that one: a transmission is applied once.

On the hub, a handed-over clip the pool can't take:
- a live class goes to AWS, else to the station's whisper;
- a context class goes to the catch-up, which keeps its own AWS cap (`CATCHUP_AWS_PCT`).

The pool's catch-up keeps the catch-up's bounds on any worker:
- one greedy pass;
- 20 s at most;
- clips of 30 s at most;
- paused by fire work;
- a station's whisper never gets its own station's clips.

#### Pre-alert sources

The sources the radio pre-alerts push alerts from are HIGH at least, in the station's queue and the pool, whatever their tier. On the hub they come from `sizeup.intel.is_push_source` or `push_sources()`.
- The hub's leader sends them to the station (`set_stt_alert_keys`) when the revision the station reports differs.
- The station compares its channel keys normalised the same way (`sizeup.intel.engine.source_key`: "tg:<n>" becomes "p25:westchester:<n>", a label becomes "fm:" or "air:"). A test checks that the station and the hub agree on every kind of key.
- The set is cached (5 s), never computed per clip under a lock.

#### Public API and Health

- `Transcriber.withdraw()`, `current()`, `stop(timeout)`, `behind_live()`.
- The catch-up takes the rows a stopped station left before other shed clips.
- Health lists every worker, GPU or station, with its state, load, jobs/h and losses.

### The engine selector (#875, #878)

Settings > Radios > Channels picks each channel's engine (a group heading's "Engine: all…" sets a whole group).
`sizeup/sttroute.py` is the vocabulary; the hub routes, the pool (`sizeup/sttpool.py`) leases.

| engine | order |
|---|---|
| Auto · priority (`auto`) | an idle GPU worker → AWS (budget, reserve) → the station's whisper |
| Auto · normal (`auto_norm`) | a GPU worker that can start it within 25 s (queued after every priority clip, before background work; FIFO within its class) → its own station's whisper, or a pooled station that can start it within 90 s → AWS within its budget (under 80% of its month) → else back to its own station's queue. A GPU gaming, offline, cooling or kept off by the guard is skipped at once. Never dropped |
| Auto · background (`auto_bg`) | the stations first: its own station's whisper, or (when its estimated wait is over the class's budget: 90 s for context talkgroups, 60 s for context alert classes) another pooled station's that can start it in time → an idle GPU as overflow (no priority work on it) → AWS within its budget (under 80% of its month) → else back to its own station's queue. Never dropped. The default of every context or neighbour talkgroup (another system's, or a county one not Main) |
| pinned (`pin:gpu-pc`, `pin:station:<id>`, `pin:aws`) | that engine → Auto · priority's order; pinned AWS uses a GPU worker only when AWS can't take the clip |
| this station (`local`) | today's Local |
| Compare (`both`) | today's Both |

- **The engine alone decides (#896):** the pool's per-class switches (Settings > Station > STT workers) are gone, and
  no worker-side class opt-out replaces them. A clip a station hands over when its whisper is behind goes its channel's
  way; the catch-up goes Auto · background's way. The pool's on/off switch holds for all of it.
- **Migration (once, audited):** on the CAD of record's first start with it (`Editor.migrate_engines`, cad meta
  `channels_engine_896`), a stored `aws` becomes `pin:aws`, and the `[stt] aws_channels` default is `pin:aws`. A
  context or neighbour talkgroup on its station's whisper (stored `local`, or the default) goes to Auto · background,
  its default now.
- **Background overflow on Health:** the last hour's hand-overs by where they went (station, GPU, AWS, back) and each
  pooled station's estimated wait (queue x its measured time per clip). Overflow to the GPU or AWS often means more
  stations are needed; each new station in the pool takes its share by itself. Each
  channel is in the Radios audit (operator "system: engine selector (#896)"); the log line has the counts. `aws` is
  never stored again (a Settings write of it is `pin:aws`); a station from before the selector is still sent it.
- **The station:** on Auto · priority or a pinned GPU worker it skips its whisper and sends the clip at once, as for
  AWS, while the hub's pool word says a GPU worker is ready (`gpu_ready`) or AWS can take it. Otherwise it runs its own
  whisper at once. On Auto · background it hands a clip over only while the hub says a GPU is free for it (`gpu_bg`).
  A station without `engine_select_ok` is sent the nearest old engine (`aws`, or `local` for background), and the hub
  still routes its clips by the channel's own choice.
- **Priority first (#878):** background and catch-up jobs come after every other job. They go to a GPU worker only
  while it holds nothing and no other job waits. A pre-alert clip never queues behind them: with the GPU busy it goes
  to AWS at once, and its route says "busy (background)".
- **Latency guard (#878):** Health lists each engine's live latency (transmission end to text) and failures. A GPU
  worker trips when its priority clips' median queued-to-text time (its own: not the clip close or transit to the hub) is over 4 s, or a third of its priority jobs fail (at least 4 clips in
  10 min; RERUN, LOW and background failures never count). Every Auto and pinned channel (a channel pinned to it too)
  then goes to AWS and says so on the route, and the dropdown shows "guard". After the hold (5 min, doubling for each
  trip within an hour, up to 1 h) it gets one probe a minute: a shadow copy of a priority clip, pinned to it, its text
  never used (never a live clip). 3 probes decoded within 3 s in a row clear it. Its state is kept in hub.sqlite (meta
  `stt_guard`) across a restart.
- **The pool's pre-alert speed gate** (a worker slow on pre-alert clips lately gets none) holds for Auto and pinned
  channels too. Only when AWS can't take the clip either may a pre-alert clip wait for a slow or busy GPU, rather than
  go back to the station.
- **A worker decodes one clip at a time:** one holding background work is busy for every priority class, LIVE
  included (the clip goes to AWS, never behind it).
- **Route:** each transcript records the way it went in `stt_runs.route` and on its row (`stt_route`), for example
  "auto·priority: gpu-pc → AWS (gpu-pc: went gaming)". The Radio page shows it in the transcript's hover.
- **Later:** the shadow-evidence summary (a channel's GPU candidates against AWS on the same clips), so an admin can
  move a channel off AWS on evidence. Nothing switches a channel by itself.

### Whisper clips on the radio timeline at their close (#927)

A transmission that waits for the station's whisper goes to the hub at its close, not once its text is in. The row is
then on the radio timeline at air time, with its audio, talker, radio IDs, emergency flags, call and key-up, and late
flag. It shows "Transcribing on the station (whisper)", and the text fills the same row later.

- **At the close:** a `traffic` event with `status: "pending"`, `transcript_pending: "station"` and its clip
  (`App._land_pending`). The station's own store and radio log get the row the same way.
- **The text:** a `retext` with `fill: true` (`App._fill_pending`). It carries the words, status, model, `engine` and
  whisper's wait and run. It covers whatever whisper made of the clip: words, no speech, an error, shed (`skipped`), or
  handed to the pool (`transcript_pending: "pool"`). It is never a second `traffic`, because the hub drops a resent id.
  A second answer for the same clip (a stop handing on a clip whisper finished) is dropped on the station.
- **Once, on the text:** the text hooks (intel, status hints, possible incoming, the airport), the alarms' words, the
  ATC watch, the unclear check and the run in `stt_runs`. `Comms.record` tells no hook about a row still `pending` or
  `remote` with no text. The emergency button still alarms at the close (the `alarm` event), and the words update that
  same alarm. A late call (#747) is late on both events.
- **First text wins:** a fill for a row whose text came another way first is kept as a `late` run, not the text.
- **Durable:** the rows waiting for their text are in hub.sqlite (`station_wait`), not only in memory. A fill for a
  row that has left memory (1000 newer rows, a hub restart) fills the radio log by its id, and its mayday still
  alarms. A fill that comes before its transmission (that event held back and sent again later) is kept
  (`early_fill`, 6 h) and applied when the transmission comes. A copy still "Transcribing" that is sent again never
  blanks a row that has its text.
- **Never stuck, never shed early:** a row is marked shed (`skipped`, so the catch-up runs it from the hub's clip)
  only on evidence that its text isn't coming. When sizeup on the station starts again (a new `proc` in its state
  post: a crash, a kill, an update, a reboot), the hub asks the new process which waiting clips it still has
  (`stt_held`, again 2 min later) and sheds the ones it doesn't know. One whose text or hand-over to the pool still waits
  in the station's outbox (queued by the process that stopped) counts as sent, and stays as it is (#1697).
  The backstop, for an older station too: a row older than whisper ever keeps a clip waiting (`MAX_WAIT_S`, 3 h) + 15 min. A station that is only offline is never
  shed: its queue lives on and its fills come when it is back. Its text still fills a shed row if it comes. A clip
  saved at a stop keeps `landed` in `stt-queue.json`, so after the restart its text is a fill too, and the new
  process says it holds it. The station refuses a catch-up of a clip still waiting for its first text.
- **Late words still alarm:** the catch-up is quiet, except for an alarm phrase in what it reads (#1697). a fill whose row has a text already (another engine's, the catch-up's) is a run, not
  the text, but its words still reach the alarms (deduped by id). Words that come over 2 min after air alarm labelled
  late ("raised N min late", at the transmission's own time); past the alarms' age (30 min + 10 %) they are a notice,
  never pushed.
- **Writes:** a loose row at its close is written to the station's `incidents.json` with its fill, and the station
  coalesces those writes (at most one each 1.5 s). The radio log's rules that need no words (a fireground's links)
  run at the close.
- **Gated:** only for a hub whose caps say `traffic_pending`. An older hub gets the one `traffic` after the text. Pages
  keep their own way (PageHold, `page_text`).
- **Volume:** one more event per whisper clip (about 7–10k a day), each a `retext` of about 350 bytes with no audio.
  The audio moves to the event at the close.

### Per-channel speech models (#639)

Each channel has its own speech-to-text model on the GPU workers (`sizeup/sttmodels.py`; the catalog is
`deploy/stt-worker/models.json` `stt_models`, the worker side is `deploy/stt-worker/README.md`, Speech models).

- **Which model:** Settings > Radios > Channels, per channel; else today's large-v3-turbo q5_0 on every channel. The
  live model never changes by itself: an admin switches a channel once the evidence is there (challenger scores).
  Settings recommends by service (fire, EMS and police: Qwen3-ASR-1.7B; airband: the ATC whisper, large-v3-turbo with
  the US ATC LoRA), and the workers load a model only once a channel uses it (or trials it as a challenger).
- **Which models a worker runs:** every hello and state answer names the catalog (the hub's build commit and
  `models.json`'s SHA-256) and the models wanted, fire's first, then police, airband, then challengers. The worker loads
  them in that order while they fit its VRAM.
- **Routing:** a clip names its channel's model. A worker that has it loaded and is free takes it first; another
  worker waits at most `MODEL_DEFER_S` (1 s) for it, then takes it on its own model. The classes stay strict, so a fire
  clip never waits behind a model preference. Without any worker the clip goes the way it always did (AWS, then the
  station's whisper). The run records the model asked for (`want`) and the one that wrote the text (`model`).
- **Context, built on the hub as the station builds it:** whisper's prompt (`App._prompt_v`), and for a llama-asr model
  a ranked list of at most 12 spoken forms: who keyed up by name, the channel's call signs (Settings: "908",
  "Headquarters": a dispatch console's), the aircraft near the field at the clip's time (none for a clip older than 2
  min; only to a model that takes a list: an airband whisper model never gets a prompt, its context switch on or not),
  then the channel's top terms. Names that identify one unit only: fire/EMS units as said ("Engine 63", on by default
  for an entry with a unit), aliases as said ("77 Alpha 4"); another P25 system's radio (MRRS: agencies' and roles'
  labels, officers swap radios) only with its "use as hint" switch turned on by an admin (Settings > Radios > Radio
  IDs: a dispatch console's exact name), off by default; never a range's label, an agency or a role; never a raw
  radio ID. Another P25 system's clip gives only its
  radios' exact names (its talker text can hold a range's label). The station's own whisper prompt uses the same rules
  on its own radio registry: the hint switches and MRRS names set on the hub reach only what the hub builds. The hub's `[stt] talker_prompt` is `ids`
  (never `ids+time` until every station runs #736). **A GPU worker's whisper gets no prompt at all** (#1730,
  `sttpool.Job.public`): that model knows many languages, and with a prompt ("60 Control.") it wrote Icelandic on weak
  clips, `language=en` or not. A station's own whisper (English only) keeps its prompt, also for a pool job; a list
  model keeps its list. Context is on or off per model (the ATC whisper's is off by
  default: a prompt raised its repetition loops) and per channel (an A/B). A run keeps its context's hash, length
  and form (`prompt_v`, `prompt_n`, `ctx`), never the content.
- **AWS:** Amazon Transcribe streaming takes no prompt and no per-request phrases: only a custom vocabulary (or a
  vocabulary filter) by name per stream, made ahead of time (minutes to build, a few per account). sizeup already gives
  each channel its own (sizeup-pcfd, sizeup-pd, sizeup-atc and the term lists'). Per-clip names, call signs and
  aircraft can't reach it.
- **Context read back:** every phrase of the text a context item, and 3 or more of them, or 2 that are too few words
  for a long clip (8 s or more, under 0.3 a second: a 15 s clip "read" as two names). A real call-up of two names ("60 Control, Engine
  63" in 2 s) is kept (`sttmodels.context_echo`).
- **No alarm words (#1693):** the alarm phrases (the built-in ones always, and Settings' own) and the airband's distress
  words never go in a prompt or a context list, whichever source they come from: `sizeup/stt_alarmwords.py`. A model
  given "Mayday" wrote it over ordinary clips. Amazon Transcribe asked for the second opinion on a heard mayday (#1664)
  opens its stream without a vocabulary (`transcribe.PLAIN_LANES`): the channels' hold "Mayday".
- **The workers' LLM (Settings > Station > Health, beside its status):** the hub names it (`stt_models.llm`, an
  `llm_models` id of `models.json`; today's Qwen3-8B by default). Its VRAM priority (`llm_priority`: "yield", speech
  first; "keep", the LLM first) has one source per worker: the worker's own per-worker hub setting (#968's config doc),
  else the hub-wide default an admin set here (`stt_models.llm_priority`, never sent unless set), else worker.toml's
  ("yield"). The worker downloads, checks and swaps the model; its state ("unavailable: gave its VRAM to the speech
  models") shows in the GPU workers' LLM table. Audited as System.
- **A champion change** (Settings' model "settings", a promote, an automatic rollback) goes through
  `HubApp.stt_champion_change` BEFORE it applies (the same request, ms before it is stored). It is kept in hub.sqlite
  (table `stt_champion`, replicated with the rest), said in the hub's log (the channel key, model ids and how many
  listeners heard it), and passed to each listener in `stt_champion_hooks`. Intel reads it with
  `HubApp.champion_changes(since=None, until=None, channel=None)`: `[{at, channel, old, new, why}]`, `at` epoch
  seconds when it took effect, `channel` the radio log's source key (`radio_traffic.source`: `p25:<system>:<tg>`,
  `fm:<label>`, `air:<label>`; `HubApp.channel_source(key)` maps a hub key to it), `why` one of `settings`, `promote`,
  `rollback`. Kept at least 90 days, and each channel's last 20 whatever their age. Model ids, keys and reasons only.
- **Logs:** no text, prompt or context in a log line on these paths: an error says its type only
  (`tests/test_no_words_in_logs.py`).
- **Discarded:** a repetition loop (`sizeup/stt_quality.py`, `repeated`), or a llama-asr model's context read back as the text, is kept as a run (role
  `discarded`) and the clip goes to the next engine (a catch-up clip: a failed try). Never an urgent clip's text (a
  page, the firegrounds: a "mayday" said again and again is real). A clip the worker finds near-silent isn't decoded
  (no speech).

### Champion and challenger (#639, #869)

An admin can trial another catalog model on a channel (`sizeup/sttscore.py`): Settings > Radios > Channels, on the
channel's row, beside its speech model ("vs <model>"; the evidence terse on the row, the rest in its hover; Promote
only once the evidence is there). The live path uses only the champion (the channel's model).

- **Sampled:** the channel's challenger and its share (10% by default, `pct`). A clip whose text of record came from the
  champion itself on a GPU worker is sampled by its id's hash, so the choice is the same every time. Clips over 30 s
  aren't sampled.
- **Never slows live traffic** (`sttpool` `chall` jobs, the admin's rules):
  - it ranks below everything, background and the catch-up too, and goes only to a GPU worker that has the model
    loaded, holds nothing and finds nothing else waiting, never within 10 s of another clip coming in
    (`CHALL_QUIET_S`), never while LLM work is held by that worker or queued (`infer.Lane.llm_busy`);
  - at most 30 runs an hour per channel and 60 per worker (`CHALL_CAP_CHANNEL_H`, `CHALL_CAP_WORKER_H`);
  - any other job (priority, normal, background) or LLM work takes it back at once (`preempt_challengers`): the
    worker's long poll `POST /api/station/stt/jobs/<lease>/watch` answers `{live: false}` and it stops the decode. A
    worker holding only a challenger counts as free for everything else (`_free`), so no clip ever waits behind one;
  - its model is never in the worker's resident plan: the hub names it in `stt_models.try`, and the worker loads it
    only while idle, beside the champions and the LLM, and unloads it under pressure (the worker side: #964);
  - one greedy pass (`greedy`, never the pre-alert `fast`: the LLM's work is never preempted for it), never AWS,
    never a worker's failure or cooldown, never its pre-alert speed record, never `_pool_submit`, `Routes` or the
    EngineBook, never in the pool's numbers (Health: challengers done / skipped / taken back). A challenger that fails
    on the worker 5 times in a row on a channel isn't sampled there for 30 min (taken back, not loaded, the LLM busy:
    no failure). Its refs and scores are worked out on a thread of their own, never on a worker's request.
- **The same input:** the same audio input the champion decoded (#918: the station's STT input at 16 kHz, or the 8 kHz
  listening clip; never the other one) and the same prompt, context list and `plain`.
- **Kept privately:** the challenger's words are a run in `stt_runs` (role `challenger`, with its `input` and `corr`),
  pruned with the transcript, never on the radio log, in an API or for intel. Each holds its sample's scores (numbers
  only, `score`).
- **Scored per domain**, after the pinned folding `norm/2` (lower case, spelled numbers in digits, ten-codes, street
  suffixes in full; its version carries a hash of its rules and number words, and the board compares one version's
  samples only):
  - fire/EMS: the dispatcher's trailing time (#727), and the county CAD feed's units and address found (only incidents
    the feed made; read when the challenger's text comes);
  - police: the channel's terms found;
  - airband: the ADS-B aircraft near the field at the clip's time found;
  - any domain: once a person corrects the clip, word error and identifier recall against the correction.
  A ref that was in the context sent (the ADS-B list, a talker's name, a call sign) never scores (`drop_context`).
  "Found" means of what either side found, and each side is averaged over the metrics both have. A loop or a read-back
  context scores as no text. Agreement is shown, never ranked.
- **The board:** per channel, n, each side's mean, the difference and its 95% interval. The verdict is "challenger
  better" or "champion better" only with 20 samples or more and an interval clear of 0.
- **Promote** (an admin's action, audited as Radios): only on evidence, at least 40 scored samples of the channel's
  domain (30 for other channels, `MIN_N_PROMOTE`) and the verdict "challenger better" (`promote_ok`). The hub shows the
  evidence before the admin confirms (`promote` without `confirm` answers `{confirm: <the evidence>}`). Intel is told
  first (`HubApp.stt_champion_change`). The challenger becomes the channel's model, and the model it replaced becomes
  the challenger at the same share.
- **Automatic rollback:** the hub compares the two at checkpoints (n = 20, 40, 80, ...). When the replaced model scores
  better and even the low end of a 99% interval of the difference is past 0.02, it rolls the promotion back: intel told
  first, audited ("system: automatic rollback"), the admins notified (a push on the status topic) and said in the log.
  Any other change of the channel's model or challenger ends the watch.

### Shadow evidence against AWS (#878)

A channel on Amazon Transcribe (pinned AWS, or Auto · normal when its clip fell to AWS) has AWS as its champion, so
no challenger evidence comes from it. Its GPU candidates (`sttmodels.candidates`: the model it would run on a GPU, and
its challenger) decode a sampled share of its clips in shadow, AWS's text the reference (`HubApp._maybe_shadow`).

- **The same no-slowdown rules** as a challenger (`sttpool` `chall` jobs: last of all, an idle GPU with the model
  loaded on demand, taken back by any other work or LLM work, the hourly caps, never AWS, never a worker's failure).
  The candidates go to the workers in `stt_models.try` while the channel's clips come (an hour), never in `want`.
- **The same input** AWS heard (the 8 kHz listening clip) and the context the pool would send the channel's clip. A
  GPU live would get the station's 16 kHz input, so the evidence understates the GPU. An unconfigured channel's
  candidate is today's whisper, every worker's primary: it runs on the worker's separate try instance of it (caps
  `challenger_same_model`, `try_loaded`), never on the live server.
- **Sampled:** 10% of its clips (`sttscore.SHADOW_PCT`), on by default; an admin turns it off per channel (`shadow`).
- **Scored against AWS** (role `shadow` in `stt_runs`, numbers only, `sttscore.vs_reference`): identifier recall
  (AWS's identifiers the candidate has; one that was in the context sent never counts for it), agreement (1 - word
  error against AWS), the dispatcher's trailing time (each side's match), and edit-WER of each side once a person
  corrected the clip.
- **Settings:** on the channel's Radios row, "vs AWS n/40" (the best candidate's, a check once one matches), each
  candidate's numbers with their sample counts in the hover; a click turns its shadow runs off or on (audited as
  Radios). Agreement 0.8 or more means it matches AWS, not that it beats it. A recommendation, "model X matches or
  beats AWS on N clips" (40 samples, identifier recall 0.9 or more,
  agreement 0.8 or more, and no worse than AWS on the time and the edits where there are 10 of them), or "not yet".
  Only an admin moves a channel off AWS: nothing here switches a channel.

### Second reading for our pages

A page whose tones are ours is read by two engines (`sizeup/cloud/secondread.py`, the hub). The channel's engine goes
first and its text is shown as ever. The other one is asked beside it and never waited for: after a whisper (GPU or
station), Amazon Transcribe on a stream of its own, only under the monthly limit (never the reserve); after Amazon
Transcribe, a GPU worker that can start it, else the station's whisper once AWS's text is in.

The better reading is chosen by evidence (`sizeup/pagepick.py`): words at all, a confirmed address, agreement with a
county call in the page's window, a number and street heard, the call type; a tie is Amazon Transcribe's. It goes
through the re-read path: a queued, untouched card may be corrected or join the county's call; an accepted or edited
card keeps its address; nothing alerts again. When the two name different places and no open county call decides it,
the one not used stays on the card as "Also heard" (two at most), on the map or not: one the map lacks sets the address
text only, never a pin. The transcript's hover says which and why; `stt_runs` keeps both (role `second`), and
Health counts the outcomes. Settings > Radios: "2nd reading" on the paging channel (on by default; platform admins). A
`both` channel already has two readings and is left as it is.

### Test pages: a quiet notice, never a card (#1682)

A page of ours that is only a test ("on a test, test only") makes no card, no alert sound, no push and no "possible
incoming". The console shows "Test page · Port Chester Fire · 18:12" with the words and Play, at the top of the 60
Control column (the board: above its feed), for 30 minutes. One department's tests inside that time are one notice. The
page is in Radio and search like any other. Both dispatch modes. Settings > Dispatch > Test pages, on by default.

- **The rule** (`sizeup/cad/testpage.py`, pure): the words say test ("test only", "only test", "on a test", or "test"
  twice), there is no call type, address, street, place on the map, cross street or rig, and nothing else is said but
  the departments on the tones, the time and a count. Up to 2 unknown words (speech-to-text losing the lead-in) pass
  only with the test said twice or as "test only"; never a word the CAD has for a call or its page rules read as an
  emergency, a street, place, unit or town, or a word right after a number. In doubt it is a real page.
- **Every other reading counts** (`sizeup/cad/testnotice.py`): the other engine's, later words, a person's correction.
  Any of them that is not itself a test makes the card, with its alert (up to 4 hours after the page); empty or garbled
  words are no reading. That card is its own, never joined to an open call unless it says the same address. A garble
  that makes a card is the accepted price.
- **The other way:** a card made from words that now say only a test (and no reading that says otherwise) is dismissed
  and becomes the notice, unless a person or a feed has touched it. Dismissed as a person's dismissal is: the screens
  drop it and a phone that was alerted gets the quiet "Cancelled" update, no second sound.
- The pages taken for tests are kept in `cad.sqlite` (`test_pages`, 7 days), so a restart or takeover keeps them.

## Phone pre-alert (Tapout)

> "can we bake in the ntfy.sh feed from tapout into this? lets receive that feed as a possible
> pre-alert of a possible incoming call" (user, 2026-10-08)

Tapout (repo `firehouse-ring-alerter`) is an ESP32 on the PCFD headquarters phone line. When the
line rings it posts to ntfy.sh; sizeup reads that feed (`sizeup/prealert.py`, `[prealert]` in the
config) and shows each ring as a **pre-alert**: a possible incoming call, often before 60 Control
pages it.

**The website's title** (#1624, `static/prealert.js` `title()`: the card, the header, the toast with the chime, the Intel
page's row and the pre-alert's page): "Phone ringing"; once somebody presses the incoming page, "Incoming call: <type>"
(no type chosen: "Incoming call"), with "Phone ringing + incoming page", who and their words below; withdrawn, the
ring's words again. The chime sounds once per pre-alert and once more when the first press joins a ring already heard.

**Read only.** The ring topic is the fire crew's real alert channel (its name lives in Settings, not in the repo): sizeup only subscribes
(every request is a `GET`, checked by `tests/test_prealert.py`) and never publishes to it or to any
ntfy topic. Don't post to it by hand "to test" either: it pages the crew. Tests use a local fake
ntfy server only.

**Topics live in the database, not the repo.** Admins set them in Settings > Platform > Alerts > Pushes:
"Pre-alert ring topic" (`prealert_ring`), "Pre-alert status topic" (`prealert_status`) and "Protected" (extra
topics never published to). Precedence: env `SIZEUP_PREALERT_RING_TOPIC` / `SIZEUP_PREALERT_STATUS_TOPIC`, then
Settings, then `[prealert]` in the config; a change applies within ~2 s, no restart. Unset: the feed is off (no
request, no retry), the 60 Control header says "Tapout: not configured" and Health > Feeds shows the same.

| topic | Tapout sends | sizeup does |
|---|---|---|
| `ring_topic` | title `STATION PHONE RINGING`, max priority, message `Incoming call on the station line at 2026-10-08 14:03:21 EDT.` (late: `Phone rang ~45s ago at ... (alert delayed by network).`); a commissioning test is `[TEST] STATION PHONE RINGING` | a pre-alert {at, source "Tapout HQ phone", message, ntfy id}; a test is shown as "Test ring" and never matched |
| `status_topic` | `Tapout heartbeat` every 6 h (`heartbeat_every_min`; it was hourly) (`... seq 12 ...`), `Tapout restarted` at boot, warnings (`Detector line STUCK active`, `ALERT DELIVERY FAILED`, `Low memory`), OTA lifecycle | Tapout's health: "Tapout: ok, heartbeat 12 min ago" (any status message proves it is alive: "ok, heard 3 min ago"); a device fault (priority 4+, e.g. "ALERT DELIVERY FAILED, 3 min ago"; not `OTA REJECTED` for an image no newer than the running one) or `Tapout restarted UNEXPECTEDLY` ("restarted unexpectedly 2 min ago") in warning until the next heartbeat or restart, its recovery (`Detector line recovered`, `... armed`) or the stale window (a heartbeat doesn't prove the detector is armed: the tooltip says so); header order: no heartbeat, ring feed offline, device fault; nothing for `heartbeat_stale_min` (left out: the period + 10 % + 15 min, 411; set: at least 1.05 × the period, else logged and derived) "no heartbeat for 7 h" in warning; never heard: "no heartbeat yet" |

**Where it runs:** the CAD of record only: the **hub**, or all-in-one. While a station forwards to a hub it doesn't
subscribe (logged): the hub does on its own, so it works whether or not the station is connected, and nobody gets two
alerts. Switching forwarding (Settings > Station > Hub link, or the station page's Settings) starts or stops it at
once (`App.prealert_sync`; a restart resumes after the last message).

**The stream:** one thread per topic on `GET <server>/<topic>/json` (ntfy's line-per-event JSON:
`open`, `keepalive` about every 45 s, `message`). A dropped stream reconnects with backoff (1 s
doubling to 60 s; a `429` waits at least 2 min, or `Retry-After`, up to 10) and resumes with
`since=<last message id>`. The first connection asks `since=10m` for rings (a ring just before a
restart isn't lost, old ones aren't news) and `since=540m` for the status topic: a heartbeat period and a half, at
least `heartbeat_stale_min`, so a fresh start finds the last heartbeat ("ok, heartbeat 5 h ago", not "no heartbeat
yet" for up to 6 h). ntfy.sh keeps messages about 12 h; a longer look-back just gets what it still has. Tapout's last
heartbeat is also kept in the CAD database, so a restart or deploy shows it at once.
Rings are deduplicated by ntfy id in the database; one received more than `expire_min` after it rang
is recorded as expired ("received late"), never shown as live.

**On screen:** the open pre-alerts sit at the top of the CAD's **60 Control** column, a red blinking
row "Phone ringing · Tapout HQ phone · 14:03:21", its age ticking, with **Dismiss**; Tapout's health
is in that column's header (its tooltip: the last heartbeat and restart, a recent warning, a feed
that isn't connected). The header shows a **Phone ringing 0:42** badge.
Sound: the header's **Alerts** panel has *Phone pre-alert* (on by default, this browser): a toast, and
the chime when *Chime* is on. The wall board (`/monitor`) has the
same header badge and the open pre-alerts, read-only, above its 60 Control feed.

**How each ends** (each in the CAD event log, kind `PRE-ALERT` in `event-log.csv`):

| outcome | when |
|---|---|
| matched | a 60 Control page for Port Chester (`Cad.from_monitor`) or a new emergency event (`Cad.create`) is made while it is open (within `expire_min`), or up to 2 min before the ring. Every open pre-alert is linked to that event, whose chronology says "Phone pre-alert: HQ phone rang, 95 s before this event", stamped when the phone rang (an incoming page nobody's phone rang for: when it was sent), so it stands there in time order, however late the event was made or the ring arrived. When it was matched stays on the pre-alert (`outcome_at`, the CSV). An airport pre-alert joining an event is stamped the same way. Notices don't match. |
| dismissed | `POST /api/cad/prealert/<id>/dismiss {reason?}`: dispatchers and admins (hub with Access: enforced, the person's activity says "Dismissed the phone pre-alert of 14:03:21") |
| expired | nothing within `expire_min` (5) |

Pre-alerts are in `cad.sqlite` (`prealerts`, so Litestream keeps them): the last 24 h in the state,
90 days kept. **Records → CSV → Phone pre-alerts** (`/api/cad/export/prealerts.csv`): each ring with
its outcome, when, the seconds from ring to outcome and the event number, for reviewing ring → call.

```toml
[prealert]                       # leave the section out: off
enabled = true
server = "https://ntfy.sh"       # SIZEUP_PREALERT_SERVER overrides (a local test server)
ring_topic = ""                  # set in Settings > Platform > Alerts > Pushes (or env)
status_topic = ""
expire_min = 5
heartbeat_every_min = 360        # Tapout's heartbeat period (6 h)
# heartbeat_stale_min = 411      # left out: the period + 10 % + 15 min
```

## Incident sources: external CAD feeds, paging as the backup (#297)

Incidents come in from ranked sources. The interface is in `sizeup/sources/__init__.py`, the station's runner in
`sizeup/sources/runner.py` and the rules in `sizeup/cad/sources.py`.

- **External CAD feeds** are the primary (rank 1, then 2, 3 ...). They are read-only adapters in a private package
  installed on the station, outside this repo. The station finds them by the entry point group
  `sizeup.incident_sources`, or by `SIZEUP_INCIDENT_SOURCES="pkg.mod:factory"` plus `SIZEUP_INCIDENT_SOURCES_PATH` in
  `/etc/sizeup/station.env`. A directory on that path outlives a release's venv being rebuilt, and nothing goes in
  `config.toml`, so switching back to an older release stays safe. Their events and health go to the hub through the
  outbox as `source_event` / `source_health` / `source_seen`.
- **Adapter rules** (the source is someone else's system): read only (never acknowledge, write or mark anything there;
  closure comes from the feed's own in-service or cleared time), gentle (poll every 30 to 60 s; `poll_now` never
  bypasses that), honest (the client's real name as its user agent; no spoofing or anti-detection), and the feed's
  data stays in the department (never in logs beyond receipt, pushes, issues, PRs or CI output).
- **How often `poll()` is called:** every `poll_s`, never under 30 s. The one exception is an adapter whose `poll()`
  makes no request at all and only reads a snapshot it keeps in memory (a thread of its own talks to the source at its
  own pace): the runner reads that one every `poll_s` down to 1 s, so a new event reaches the hub within `poll_s` of
  the adapter having it. The adapter says so itself (`local_poll = True`; an adapter with `local_poll = False` keeps the
  floor whatever the station says), or the station's admin does for one without the attribute, with `SIZEUP_INCIDENT_SOURCES_SNAPSHOT="source-id,..."` in `/etc/sizeup/station.env` (off unless set; only
  for an adapter known to ask nothing in `poll()`). Only the reads get faster: `health()` is asked at the 30 s pace,
  `poll_now` comes no sooner or oftener, a `poll()` that raises backs off from 30 s, and a read with nothing new sends
  and logs nothing. Those intervals run on the monotonic clock, so a wall clock stepped back or forward never pauses
  health reports or triggers; the times sent are the wall clock's. The start-up line in the station's log says the interval really used (`every 30 s (the floor;
  poll_s 5 s)`, `memory read every 5 s (...)`).
- **Nothing waits.** A page for us makes its incident at once, whatever the feeds' health. An occasional duplicate
  is acceptable; a delay is not. A feed's new event does the same unless it attaches. An event already closed (or in
  service) when first seen is recorded and never makes an incident. One first seen more than 20 min after its dispatch
  but still open (an outage, a first run) makes its incident, noted "first seen N after its dispatch".
  A 60 Control page heard more than 20 min before it got here (a station cut off, its backlog, #1594) makes its card the
  same way: dated when it was heard, noted "first seen N later", no phone alert; a county event joins that card only as the
  same call (within 5 min), so a new call there alerts. Only when the hub is sure (`sizeup/cloud/cutoff.py`): the station
  was out of contact when the page was heard, its clock was compared again since, and that clock made no step meanwhile.
  Else it alerts as any page.
- **Health:** a feed reports `ok`, `backing_off`, `failing` or `stale`, and a feed with no report for 3 min counts as
  stale (by the hub's clock). Paging is healthy while the station is connected. The first healthy tier is the acting primary. The console
  pill shows it (`County feed · backing off · Paging primary`), and so does Settings > Station > Health. Hysteresis: a feed shown
  ok goes bad (and the acting primary moves) only once a bad run has lasted 90 s (an `ok` that hasn't held 60 s
  doesn't end the run), and is ok again only after 60 s of `ok`. Shown at once: `failing` from the adapter itself
  (it stopped) and no report for 3 min. Once bad has been shown, any bad report after it is shown too: a stopped
  `failing` followed by `backing_off` stays bad until `ok` has held 60 s. A feed silent since before the hub started is unknown, and its first report
  is taken as it is. A `poll()` that raises is `backing_off` (the exception's type), `failing` from the third in a
  row. A station restart's one-cycle "no list yet" never flips it. The pill's hover has what was reported meanwhile
  and, when the feed isn't plainly ok, the last ok report's age.
- **Matching:** only an open incident (queued, pending or active) created within 20 min, with nothing on it from the
  same source.
  - Locations are first cut to their street part. A named place after `:` or `@`, `;…`, `(…)`, `[…]`, the town after a
    comma or after the street's suffix, `UPPER_SNAKE` town tokens, floors and units are dropped, and a range becomes
    its first number (`12-14 EXAMPLE AVE 3RD FL` becomes `12 EXAMPLE AVE`). The console shows, and the voice says,
    that street part (or `@ <place>`), never the feed's whole string.
  - When both sides have a location, they must be the same place: house number and street, direction and suffix. An
    intersection never matches a numbered address. Shared units never override two different places.
  - One building can hold two calls (an apartment, a school): when both sides name units, they must share at least one;
    otherwise (unless the types agree within 5 min) "Possibly the same as #N". A same-place incident the source already has is noted
    the same way, never skipped silently. A feed's unit codes go through the data file's `feed_unit_aliases` first (read again when the file changes; the
    dispatch mode reads them from the same place).
  - The same place is not enough: it must be the same call. A page joins a feed's incident only when the feed's dispatch
    is within 5 min of the page (the same type is not enough), and never one the feed has in service. A feed event
    never joins an incident made after it ended, nor one made more than 5 min after its dispatch (an earlier call, open
    or not). One first seen closed joins only an incident made at most 1 min after and 5 min before its dispatch; one
    first seen open but late (an outage) one within 5 min either way. Candidates rank by time first, shared units second; with
    two at the place, the nearest must be within 5 min.
  - A named place with no street (`@SAMPLE SCHOOL`) has its own key: it matches the same place name and never an
    address. A direction after the suffix (`12 Main St W`) and `EXT` are part of the street. A name made only of
    suffix words is the name (`12 Court St`). Only known towns (the lists' `geo_town_order` and aliases, reloaded when
    Settings > Lists change) are dropped from the end, an `UPPER_SNAKE` token included (`EXAMPLE_TOWN`), and two different
    known towns are two places. Place names use Saint/Mount for `ST`/`MT`.
  - A unit in common (cleared assignments don't count) never joins two reports on its own, with or without locations.
  - Two incidents in the window that share units but may not be joined are noted "Possibly the same as #N" on both,
    so a duplicate is never silent.
- **Attaching:** a page attaches only to an incident a feed has. A feed event attaches to any open incident at the same
  place, accepted or not, so a page that beat the feed gets the feed's report rather than a duplicate. An incident a
  person made keeps their type and location. Any other near match makes its own incident, noted "Possibly the same
  as #N" on both.
- **Authority:** the best-ranked feed's type and location apply to a field no person has edited, whatever the
  incident's status. Otherwise there is a timeline note, and the incident view offers "Use County feed's type / location"
  (`POST /api/cad/incident/<id>/feed-use`). A pin a person set is never cleared. Accepting with the type the console
  shows is not an edit; only a changed type or subtype is. Every change and comment from a feed goes on the timeline
  (kind `feed`).
- **Closure and gone events:** when a feed closes an event, a queued incident that only that event made, and that
  nobody touched, is dismissed. Any other gets a "closed" line. Every 2 min the station sends the ids still in each
  feed's snapshot (`source_seen`); an open report the feed no longer lists gets one "no longer listed" line and is
  flagged in Settings > Station > Health.
- **Pushes:** an address a feed put on an incident is recorded (`feed_addresses`), and an alarm push names only the
  incident number for it. Logs name our incident id and the source's label only, and exceptions by type.
- **Merges and extras:**
  - When a feed says event B is now part of A (`aliases`), B is retired, with a note on both incidents and in the log.
    B's incident is dismissed only if it is still queued and the same source made it. Otherwise it keeps B's report
    and gets a note.
  - An adapter's `extra` fields go on the timeline. The incident shows the jurisdiction, run numbers and each
    group's units.
- **Poll now and reset:** paging tones of ours, a radio pre-alert or an airport alert wakes each adapter. The phone
  ring (Tapout) never does: it is not a reason to check the feed early, and the runner refuses it before it counts. The adapter's
  own thread then calls its optional `poll_now(reason)` and polls; `trigger()` never runs adapter code. Triggers stay
  gentle: at most one per max(`poll_s`, 30 s), at most 4 in 10 min, never sooner than 30 s after the last poll, and none
  while an adapter is failing or its health isn't `ok`. For a memory-read adapter "the last poll" is its last read at
  the 30 s pace, not every read, and the runner reads it once more 2 s after `poll_now` (memory only). A remote reset
  (#305) is queued in the runner's `Resets` (`sizeup/sources/resets.py`) and runs `reset()` on the adapter's own thread before its next poll.
- **Station only:** the hub refuses to load or run adapters (`HubRefused`). It only applies the station's forwarded
  events. The hub only ever sees an exception's type, never its text.
- **Credentials (#417):** an adapter reads its credentials from systemd's credstore on the station (`sudo
  sizeup-station adapter setup`). One that changes now and then can instead be a SecureString in the department's SSM,
  `/sizeup-station/adapter/<NAME>`, under a KMS key of its own (`sizeup/cloud/adapterssm.py`: stdlib, one signed
  `GetParameter`, the value only in memory). The station reads it with an IAM user of its own, whose access key is
  itself a credstore credential (`SIZEUP_SSM_KEY_ID`, `SIZEUP_SSM_SECRET`, `SIZEUP_SSM_REGION`). The hub never holds
  that key, never relays a value, and its roles are denied the prefix and the key. AWS side: sizeup-aws
  `15-station-adapter.sh` (the key, the user, the parameter, the hub's deny), `16-adapter-password.sh` (change a
  value), `17-adapter-rotate-key.sh` (rotate the station's access key). How the adapter uses it, and its stop after
  refused log-ons: [the station's README](../deploy/station/README.md#incident-source-adapter-station-only).
- **Reset:** an adapter that stopped itself is reset by an admin on Settings > Station > Health (`POST
  /api/sources/reset`, a `sources_reset` job, at most one per source per 5 min) or on the station (`sudo
  sizeup-station adapter reset`); it runs on the adapter's own thread before its next poll (`sizeup/cloud/adapters.py`).
- **The adapter's password, set from the hub (write-only):** Settings > Station > Adapter, admins only
  (`sizeup/cloud/adapterpass.py`, `POST /api/cad/adapter-password`). A new password typed twice becomes the next
  version of the station's SSM SecureString (`ssm:PutParameter` with the adapter's own KMS key); the station picks it up
  as it does any new version (about 5 min). The hub can't read it back: its roles keep an explicit Deny on
  `GetParameter*`, history, delete and label for `/sizeup-station/*` and on `kms:Decrypt` for the key; it may only
  `PutParameter` that one parameter, `kms:Encrypt` through SSM for it, and `ssm:DescribeParameters` (metadata: the
  version and when). It is optional and the task definition doesn't know about it: at first use the hub reads the
  parameter's name and the key from two plain String parameters of its own, `/sizeup-hub/adapter-password-param` and
  `/sizeup-hub/adapter-password-key` (names only, `ssm:GetParameter` on exactly those two), cached 10 min; absent or
  unreadable, the card says "Not configured", a save is refused, and it is asked again at most every 3 min. The real
  names never appear in the repo. Each save is one log-on attempt on the shared county account, so: at most one save per 5 min (after
  the last save here or the last change in SSM), and while a source is stopped on refused log-ons ("login ...") only
  with an explicit confirm. Each save is in the settings audit (who, when, the version) and the person's activity;
  a save AWS didn't answer is audited as "no answer" and counts. The value is never logged, audited, answered or put
  in an exception's text (AWS's own error message isn't kept, only its code). A value about to be sent (the gap and the
  confirm passed; 6 characters or more) is registered with the log scrub (`logscrub.secret`, in memory only), so a log line holding it is
  dropped from the station's shipped logs and the Logs view. The hub never logs into the county app.
  The department's CLI script still works the same; the card then shows the version as "not from the hub".
  No save while SSM can't say the version (DescribeParameters failing, other than "not there yet"): without its
  last-modified time the gap would count only the hub's own saves. Resets: the station tells the adapter where a
  reset came from (`reset(origin="hub" | "local")`, through `Resets`); the county adapter keeps the refused SSM versions on
  a reset from the hub, so 3 refused in 24 h stay MANUAL until a reset AT THE STATION, and a hub reset never resends
  a password already refused (it keeps a "login" stop until SSM has a new version). While its Health says
  "refused versions 24 h: N", the hub's Reset asks for an explicit confirm (409 without `confirm_refused`).
- **Measurement:** each source's first-seen time per incident, and its lead over paging. Settings > Station > Health
  shows both. A feed's first-seen time is the adapter's own (`FeedEvent.first_seen`, the station's clock) when it gives
  a believable one (not later than the hand-off, at most 15 min before it), else when the runner got the event.
- **Pre-alerts never make an incident.** These are the phone ring, the incoming page and "Possible incoming", at the
  top of the 60 Control column. "Possible incoming" only when it is worth it (#1624): an announced page
  ("incoming additional alarm", "stand by for a page"), whoever says it, also during a call (on the feed's talkgroups
  no name of ours is needed, speech-to-text loses it; only one naming another town or another's unit and nothing of ours
  is left out; each one is a card of its own; on a paging channel it must name us); else, on the
  feed's talkgroups, 60 Control calling the department or a headquarters of ours (never a unit) to open an exchange,
  never a release ("all units in service"), and only while no call of ours opened in the last 6 hours is pending or
  active (notices aren't calls).
- **Each has a page and stays on the Intel page** (#1624, `sizeup/intel/prerows.py`): possible incoming
  (`/cad#prealert/radio/<id>`), phone ringing and incoming page (`/cad#prealert/phone/<id>`; a ring and a press joined are
  one). Their cards open it. Rows of the Intel page's list, filters, counts, paging and Search, read from their own tables
  (no copy in `intel_events`), signed in as that page is, kept 90 days as the events are; test rings are not listed.

### Dispatch modes and the per-incident radio log (#311)

`sizeup/cad/automode.py` and `sizeup/cad/radiolog.py`, on the CAD of record.

- **The mode** is department-wide, switched in the header (`POST /api/cad/dispatch-mode`, dispatchers and admins, with a
  confirm). Each switch is a Settings audit row (section `dispatch`) with the Access identity. The default is 60 Control
  dispatching. It is never exported and is kept through an import. The wall board (`/monitor`) shows it as a read-only
  pill.
- **60 Control dispatching:** a feed incident first reported while queued in this mode is tracked. One already accepted
  at the feed's first report stays manual (that report is only its baseline), except a 60 Control page a person accepted
  in this mode before that report: tracked like any other (#1385). When another feed's report starts to rule an incident, its times
  and statuses are the new baseline; its listed units are still dispatched and its close still closes the call.
  - It is accepted only when the feed lists one of our units (exact board codes, spoken names or the data file's
    `feed_unit_aliases`) or a page attached, and never while it is "possibly the same as" an open accepted incident.
    When a person accepts one that waited, the units the feed lists then are dispatched (no times replayed).
  - Newly listed units are dispatched at the feed's time; unknown codes are listed on the timeline, never dispatched.
  - Units on the call move forward from the feed's per-unit times and the radio's status hints. Automation never puts
    back a unit that was on the call and cleared. The radio places a unit on no call only by a "responding" said on
    its own identified rig (never 60 Control or another rig), when exactly one incident is open from the last 20
    minutes and it is tracked.
  - **The county's close is the last word, in 60 Control mode only.** When the report shows the call over (its
    in-service time, or `closed`, both from the county's own in-service field), the call closes at once, Complete, and
    every unit on it is released, whoever put it there (county, radio, a person, the app, full department, assumed,
    placeholder), with no question. Each released unit's time on the call ends at the county's in-service time; no on
    scene or return time is made up. A unit also on another call keeps that one. The timeline says "Closed: <feed> in
    service 14:32:10; cleared E60, R40", and one undo puts all of it back.
    - Never: a call that only dropped off the feed's list (the adapter sends it `closed` with `extra.gone`; asked
      "<feed> no longer lists it: close?"), a failed or empty read, or a report never seen open here (asked, below). A
      report that was attached while open and whose end arrives late, after an outage, closes.
    - **PCFD dispatching: the county's close never closes, releases or asks.** The dispatcher does it. The mode is the
      one when the close is applied: a close applied in PCFD mode (or while the mode can't be read) never closes the
      call later, only a newer one does.
    - **A call that began under PCFD dispatching is never closed or released by the county or a timer, and never asked
      about, in either mode, also once 60 Control takes over.** It began under PCFD when the event here or the county's
      dispatched time falls under it (by the dispatch mode's audit record; before any record, unknown counts as PCFD),
      or while a card which did is merged into it (unmerged, the county may close it again, and a close that came meanwhile applies). Units the county adds,
      their other statuses and everything else go on as for any call; only closing, releasing and asking are left out.
    - Held open, with one line "<feed> in service 14:32:10: kept open until 18:00" and no "close?": a notification
      holding hydrants out of service (the units listed are released), and a notice whose Until is still ahead (every
      unit comes off; the Until closes it). An Until past or none, or a regular call's: it closes. The reasons are in
      `AutoDispatch._hold_reason`.
    - One call run in two of our towns closes only when every run is over; a run that ends alone releases what it alone
      lists. A run that dropped off the list releases nothing, and the call is asked about.
    - Reopened by a person: only a close with a later in-service time closes it again. If the county shows the event
      open again after its close, the call reopens once with everything the close released back on it, as its undo
      would, and a unit of ours it newly lists is dispatched. A unit that did anything else since the close stays where
      it is, and more than 30 minutes after the close the call reopens without its units. An older close sent again
      after that is ignored.
    - **A queued county card from PCFD dispatching stays until a person takes it.** One that came in under PCFD, or
      whose county event is closed or drops off the list while PCFD dispatches, is never dismissed by the county or a
      timer, in either mode from then on. While the county has it closed, the card says "County closed 14:32": no
      "not accepted" reminder, nothing more is pushed about it, and a later event or page at the address is its own
      (the same event shown again, or its page heard late, still joins the card). When the county folds its event into
      another, the card goes only into one that is open (which is then kept in its place); else it stays. Accepted later it is a person's call:
      no rigs, no timers, no new alert. A card that came in under 60 Control and closes under it is dismissed as before.
    - A close the hub stored and died before applying is applied once after the restart, under the same rules; not
      after a spell of PCFD dispatching since.
    - An emergency button within 10 minutes of the county's close, from a unit that was on the call until within 10
      minutes of that close (not one only assumed there), is shown on that call; the alarm itself is handled as before.
    - An emergency button or mayday on the call is not touched: its banner stays until a person acknowledges it (a
      heard mayday until All clear), and the app keeps listing one with no All clear on a call the county closed.
  - Released by themselves (#1385, `sizeup/cad/autorelease.py`, `mareturn.py`), each step with its undo: a unit that says
    it is returning, in service or available, one 60 Control clears by name, ones still dispatched or responding when
  "all units" (or "all others", "the remaining units", "the balance", "everybody else") are said to go back, return, be in
  service, clear, available, 10-8 or going "on service" by 60 Control, or by a unit 60 Control then repeats or acknowledges, and the speaker,
  a unit named, the radio log or the call's own channel ties it to the call (`grouprelease.py`; never the speaker, a unit
  named or a kind of unit named; an order to continue or come in keeps that unit, before or just after; by itself only when those words end their sentence with nobody tasked or checked, else
  asked; nothing for a question, a condition, a check of a place or people, or another command), one the feed gives an in-service time or
    has taken off its list (still off in a report or poll 25 s later; a list with no apparatus takes nobody off), and, when
    all mutual aid is sent back, our units still dispatched or responding. One on location then is asked: "Mutual aid
    returned: release R40?". News older than a person's last action on the unit, and an undone release, never count.
  - Closed by themselves without the county's close, Complete, with one undo, only when every rig that was on the call is accounted for: a mutual aid
    call 2 minutes after our last unit came off; our own call the county never put in service, 10 minutes after the radio
    or the feed freed the last unit and the last thing said about it. Asked instead ("All units back · close?") after the
    same time: an open county report still lists one of our units with no in-service time, only assumed rigs or a
    placeholder are left ("Units heard are back · close?"), a person cleared the last unit of our own call, it was paged
    again since, automation reopened it before, or it was empty since before the last mode switch or the first start of
    this version. Never with a unit on it, a call that had none of ours, one a person reopened, a notice, or in the first
    30 s after a start. A unit the county gives a dispatch time newer than its release always
    goes back on, once per time. Merely listed anew: one the county's list alone took off goes back on, at most twice per
    call; one the radio, a person or "mutual aid returned" freed once per call, and only after 5 minutes off the list.
    Otherwise one timeline line, "County lists R40 again", and the close is asked as above. One only the list took off is
    never left off while the county lists it: after 2 steady minutes it goes back on and the list takes it off no more on
    this call. Going back on reopens a call its timer closed, once. A unit whose dispatch a person undid, or that a person
    touched after its release, stays off: a newer dispatch time is then its own line, "County dispatched R40 again
    14:12:05: left off", as on a call that may not reopen. One the county merely goes on listing 2 minutes after the radio
    freed it is one line too: "County still lists R40".
  - Only a report seen open here at least once releases units or closes a call. A report first seen
    closed, or more than 20 min after its dispatch, records its times and asks "close?" (one click), never closing it.
  - Each step is an `auto_steps` row with its source (county, radio) and a one-click undo
    (`POST /api/cad/incident/<id>/auto-undo`); undoing a close puts back the units it released.
  - **Responding from talking** (#1614, `sizeup/cad/talking.py`, its own switch in Settings > Dispatch, on): a
    Dispatched rig of ours whose own radio talks with 60 Control after the page (60 Control answers within 20 s, or
    called it) goes Responding at that time, also when its words weren't understood or there are none; shown
    "unconfirmed" until its words, the county, a person or its location agree. Not set when the exchange
    or a line before it says something else (the rig's words, or anybody telling it or all units to hold, stay, cancel
    or go back), or 60 Control holds or cancels in it. Once set, only a corrected text of those, the radio turning out
    to be another rig's, or the rig itself saying it isn't going takes it back.
    More than 10 minutes after the rig was on the call, or when the call it means isn't clear, it is asked ("E61
    responding?"). The place said picks between calls. A rig put on a call later gets its earlier exchanges since the
    page on the call's radio log, and the same rule over them. Undo holds; a person's change wins.
  - **On scene from talking** (#1614, same module, its own switch, on): a Responding rig whose own radio talks with
    60 Control again, once half the drive to the call has passed (the maps' road estimate, or a live fix at the call),
    goes On scene at that time, "unconfirmed". Its own words saying "location" with no other unit named need no
    answer; too early for the drive, they are asked ("E61 on scene?"). A live fix alone sets nothing. A release of
    all other units asks about an unconfirmed one, and the export counts no unconfirmed on-scene time.
- **A person wins:** a unit a person touches on an incident (marked before the change), and an incident a person reopens,
  are left alone by automation from then on (`manual_edits`, `unit:<code>` / `close`), but for a release newer than what
  the person did with the unit (above).
- **PCFD dispatching:** feed incidents are queued only. A switch affects only what comes after it.
- **Out of service is a person's to end (`sizeup/cad/oos.py`).** Every unit status write and every put-on-a-call goes
  through the store's gate (`set_unit_status`, `set_unit_status_on`, `assign`, `return_to_incident`), which says who
  is writing: `by=PERSON` for a person's own action through the API, otherwise the automation's name (`radio`,
  `county`, `page`). Leaving `by` out counts as automation. While a unit is out of service (a status with role `oos`:
  Out of service, Unmanned), an automated write is refused and nothing about the unit changes. This covers the radio's
  status hints taken in 60 Control mode, the feed's listed units and unit times, and a page's named units. The refusal
  is kept as a notice instead: one line in the unit log, one on the call's timeline when it was about a call, and a
  chip under the unit's board row ("Radio heard “responding” · In service?"). ✓ puts the unit in service (its free status) and
  ✕ keeps it out (`POST /api/cad/oos-notice/<id>/service | dismiss`, dispatchers and admins, in the person's
  activity). The chip shows for 5 minutes after its last repeat (`NOTICE_S`), and only while the call it was about is
  open. Then it lapses, and the unit stays exactly as it was. There is one notice per unit and reason within that
  window; a repeat is only counted. Only notices from the unit's current out-of-service spell count. ✓ or ✕ ends every
  open notice of that unit, and after ✕ the unit stays quiet for 5 minutes (while that notice's call is open). Notices
  are never pushed. The radio's status suggestion for an out-of-service unit is never taken by automation. A person's
  ✓ on it asks first ("E62 is out of service: put it on the call anyway?", `confirm: true`). Left alone, it expires
  and the unit stays as it was. A transmission from a radio on an out-of-service rig is still that rig's (radio log,
  transcript, suggestion). A radio a person moves to another unit (Settings > Radios) works as that unit's from then
  on. Another agency's unit that a person attached to a call while it was out of service stays on it: the feed's in
  service can't release it, so the automatic close becomes "close?" for a person (fail-safe). Close, the startup
  repair and placeholder release already left out-of-service units alone; an undo refuses a unit put out of service
  since.
- **Radio log (both modes):** a transmission goes on an open incident when it names one of its board units, its address or
  its place, or is on its fireground channel when the feed names one. Only our dispatch and fire channels count, with the
  guards listed in `radiolog.py`. One click removes it. These links don't extend the audio's retention until a person
  keeps them ("Keep", `POST /api/cad/incident/<id>/keep`).
- **Units added later (#370):** when an incident gains units (the feed lists them, the radio or a person puts them on),
  the radio log is matched again for those units from its dispatch (the feed's dispatched time, else the page's, else
  when it was made) less a minute, on a worker. Every guard holds; nothing is linked twice.
- **Full department or specific units (#370, `sizeup/cad/scope.py`):** the page sets it first. Apparatus named:
  "Specific units". None named: "Full department (<dept>)" for each department whose tones were heard, when the page
  gives a call type or says "full department" (as speech-to-text hears it too: "full of pots"), or, with neither, when
  the tones are a department's own all-call and the words hold a place and nothing of a test, meeting or advisory. The
  page is the dispatch: its reading stands on every path, and the latest page wins (an upgrade to the full department
  widens the radio log's backfill to every unit from the call's dispatch). The feed's reading is the label only when
  the page gave none: a department entry on its unit list, a department's placeholder with no apparatus listed, or a
  comment that is a line of the dispatch and says so ("full department", "all companies"). Apparatus the page named is
  never overridden; a disagreement is one timeline line ("Page: all PCFD · feed: units").
- **Call type from the other source.** A feed incident with no type of ours, whose type field gives none, takes one from
  a comment that is a type line (marked `~` or the first comment, at most 5 words, none that takes it back such as
  "not", "cancel", "hold"; `sources.dispatch_lines`), never over a type already set; failing that, the page's type
  fills in until the feed says one (`Cad._page_enrich`). The feed's own type field still wins. A feed's department entries are configured on the hub
  (`POST /api/cad/settings/department_units {action: set, key: <code>, value: <department>}`, admins; never in the
  repo). They are never a unit: never dispatched (the timeline says "<dept> paged"; our department's accepts the call)
  and never a unit in common between two reports.

## Highway layers: cameras, incidents, signs, mileposts (the Thruway, 511NY)

> "it looks like this has location data of all the highway things, including cameras, that would be
> nice to add in for the ability to @ and then also, click on camera feeds available from the maps
> (maybe there is a layers option to turn on these overlays too on the map)" (user, 2026-10-13, on the
> Thruway's traveler map; GitHub #73). Then, #86: "they exist on that other website so we should be
> able to enumerate them without ny511".

**What a map looks at** (#218): an event's map frames the call and the stations its rigs come from. A map with no
call open (the Overview, `/monitor`) frames our area, Port Chester and Rye Brook (`/api/scene` `home.bounds`,
`roads.AREA_BBOX`), and the open calls with a real point within 12 km of home: never a layer's features (the county's
district polygons run out over the Sound), never a point at 0 or one across the water (a call placed on Long Island
had the Overview showing all of it). It frames again when the calls change, as *Recenter* does; a map the viewer moved
stays where it was across a view switch.

Every CAD map (the event's, the large map, the Overview, `/monitor`) has a **Layers** button:
*Cameras*, *Incidents & closures*, *Message signs* (from the sources below; their roadwork is in
*Road projects & closures*, [below](#road-projects--closures-185)), *Mileposts*
and *Exits* (from the gazetteer, #67, #83), and *Airport* with *Approaches*
([the airport](#the-airport-hpn-the-airport-layer-places-alerts), #87); the Overview's map adds *Camera overlay*
(live camera views on the map, off at first; [Camera wall](#camera-wall-125), #168). Each is on or off per viewer (this browser's
`localStorage`, key `sizeup.mapLayers`); cameras and incidents start on. Signs show from zoom 11,
exits and whole mileposts from 12, the tenths from 14. A camera opens the **camera viewer**: live video where the source streams
(the Thruway's cameras; muted, see below), else the snapshot, with its name, road, direction and
milepost, which source it is from and when the image was taken, a new snapshot every 10 s while it
is open and the tab is visible (paused when hidden); it fits a 390 px phone. An incident, closure or sign opens a small box with what the source says and
when it was updated. An event with a map point has a **Cameras** panel under its map (#95: "add
that as an automatic option on the incident viewer to show the camera live feed, even if it's just
past or just before where it came in, as immediate reference points"): on a highway we have mile
markers for (I-95, I-287, the Hutch, US-1, I-684, the 120s: the location is a marker or exit, or
the point is within 150 m of the road's markers), the camera **just before** and **just after** the
event along the road, by our markers, in its direction of travel when the location says one ("0.3 mi
before (SB) · I-95 at Interchange 21"; a camera over the event's carriageway wins over one up to
0.3 mi nearer and is marked as facing), else each side by compass ("0.4 mi south"); within 2 mi,
nothing shown beyond that. Then **Nearby**, lower: cameras within 300 m as the crow flies (off a
highway, that alone). The panel is collapsible, open while the event is open, with live snapshots
(a new one every 10 s while the page is visible); a click opens the viewer. The wall board shows
the two along the road for the active highway event, small, above its cards.
`GET /api/cad/cameras?for=lat,lon&label=&address=` → `{highway: {road, dir, mile} | null, cameras:
[{..., rel: before | after | at | side | nearby, miles, side, facing, km}]}` (`Roads.cameras_for`). The Layers box names each source that is on and when it
last read: *Data: New York State Thruway Authority, updated 16:48*, *powered by 511NY, updated 16:49*.

### Sources

Two providers (`sizeup/roads.py` `Provider`), read side by side and merged (`Roads.merged`): when
both are on, **511NY wins per item**: a Thruway camera, sign or event within 50 m of a 511NY one (the
same layer, for events) is left out as the same thing. Every item carries its `source` (`"511NY"` or
`"Thruway"`), shown on the map, in the camera viewer and in "Cameras nearby".

**The New York State Thruway Authority** (`[roads] thruway = true`, the default; no key): the public
data host its traveler map reads, `webdataapi.thruway.ny.gov/api/data/<feed>/xml`
(<https://www.thruway.ny.gov/developers>): `trafficcameras` (the camera list, with each camera's
snapshot and video URLs, milepost and which way it looks), `events` (incidents and roadwork; a
closure is read from the wording: "all lanes closed", "ramp closed", "closure"), `dmsstatus` (the
message signs' text). I-95 (New England Thruway) and I-287 (Cross Westchester Expressway) are
Thruway roads, so this covers our two highways with no sign-up at all: 15 cameras, 8 signs and the
day's events in our area on 2026-10-13. Checked that day: all three feeds (and the interchange and
milepost ones) answered a plain client, `curl` and Python's `urllib`, with the User-Agent below, HTTP
200 with no key, cookie or browser headers; so did the snapshot host (`nyssnapshot.com`, one
redirect, `image/png`, with a `Last-Modified`). Nothing is done to look like a browser: if the host
ever refuses plain clients, that feed stays off and the log says so.
*Terms:* the site's [disclaimer](https://www.thruway.ny.gov/legal/disclaimer) says the data "is not
to be sold, or used in any process for resale as a value added product, or otherwise distributed for
profit"; this is a fire department's non-commercial dispatch tool, shown to its members, with the
source named on the map, in the Layers box and in the viewer ("Data: New York State Thruway
Authority", linked). Polled gently: the camera list hourly, events every 2 min, signs every 5, with a
real User-Agent, `sizeup/<version> (Port Chester FD dispatch; contact
https://github.com/actualsecurity/sizeup)`. The Thruway's **milepost and interchange feeds are not
read** for the map: the gazetteer's own mile markers are (#67, #83; the Thruway's were used once to
cross-check them, see #83).

**Westchester County DPW** (`[roads] county = true`, the default; no key): the county's traffic
cameras, from the public ArcGIS feature layer its map reads
(`giswww.westchestergov.com/arcgis/rest/services/MappingWestchesterCounty/MapServer/124`, no token;
public viewer <https://www.westchestergov.com/trafficcamera>), 51 cameras countywide, 26 in our
area: the King St / Willett Ave / N Pearl St approaches on the Port Chester–Rye Brook line, Playland
Pkwy at Forest Ave, Mamaroneck Ave at the Hutch ramps, I-287 at White Plains Ave, the Bronx River
Pkwy set. The list is read daily; the images (`www.westchestergov.com/cctv/camera<id>.jpg`,
1280×960, a new one every 8 s with its `Last-Modified`) go through the proxy like the others. A dead
county camera serves a placeholder last modified in 2021, or a 404: the hub never shows those (below).
Each camera's direction comes from the layer's description ("Traffic Approaching the Camera is
going South on King St"). *Terms:* the ArcGIS item's disclaimer (a public service, no liability, not
recorded), no reuse restriction; the county's own release says the cameras are for rapid response
to accidents and weather emergencies. Attribution "Westchester County DPW" in the Layers box and the
map. 511NY's CARS-Hub lists some of the county's cameras too (the King St SB approach): the same camera
(`same_camera`: within 150 m, the same name off a highway) is shown once, ours unless only 511NY's has live video.

**511NY** (NYSDOT, on Castle Rock's **CARS** platform since 2026-09-30; #73, #188). One username and password for
everything that needs a login (env `SIZEUP_511NY_USER` / `SIZEUP_511NY_PASS`; the hub: SSM `/sizeup-hub/511ny-user`,
`/sizeup-hub/511ny-pass`, SecureString; locally the Keychain, account `pcfd`, `sizeup-511ny-carshub-user` /
`-pass`, for `tools/ny511_probe.py --keychain`). Every feed at most once every 5 minutes (511NY's recommendation; the
config refuses faster), with `If-None-Match` / `If-Modified-Since` where the feed serves validators, and gzip:

| Feed | Address | Auth | What we take | Schedule |
|---|---|---|---|---|
| Message signs | `https://nyapi.carsprogram.org/signs.json` (~940 KB statewide, 110 KB gzipped; ETag, Last-Modified) | none | our area's signs: name, road, direction, mile, status (on / blank / fault), each page's lines, `lastUpdated` | every 5 min, on by default |
| Events | `https://nysdot.carsprogram.org/carsapi_v1/api/events` (Swagger 2.0, `carsapi_v1/console/carsapi-definition.json`; filters only `eventClassifications`, `routeDesignator`, paging `limit` / `offset`) | HTTP Basic | incidents and closures (roads.py) and planned work and construction (roadprojects.py): times, lanes, full closure, detour, scheduled occurrences, line, cross streets | every 5 min |
| WZDx | `.../carsapi_v1/api/wzdx` | HTTP Basic | work zones for road projects, folded into 511NY's events | every 5 min while someone looks |
| CARS-Hub CCTV | `https://nysdot.carsprogram.org/hub/data/cctv.xml` (TMDD's `schemas/CCTV.xsd`; ~3 MB, no validators) | HTTP Basic (realm "Hub") | cameras: still (public.carsprogram.org JPEG), HLS (`*.nysdot.skyvdn.com`) | hourly |

The CARS-Hub (`/hub/index.jsf`) is a public page listing its feeds and schemas, not a login: FEU-t/-g/-m/-w (the
CARS events again as TMDD Full Event Updates), their indexed variants, CCTV and Waze CIFS. We read the CCTV feed; the
events come from the API's JSON (the same CARS events). The signs' `lastUpdated` for New York City's region ran 5 h
ahead of the file (Eastern time written as UTC) on 2026-11-04: each agency's times are put right against the file's
Last-Modified. The public copy is CloudFront-cached and was 5.7 h old when read that day (`Age: 20600`): the Layers
box says how old the signs are when the copy is older than 30 min. CARS events whose access level is for the
originating agency or selected agencies only are left out (public-domain and all-agency ones are shown). The
CARS-Hub's cameras are compared with ours (`same_camera`) and the count of new ones, by road, is logged and shown in
Settings > Data sources; the new ones join the map, the camera wall and the overlay under the same snapshot proxy
and stream cap (`[roads] carshub_imagery = false`: counted only). *Terms* (511NY's Developer Access Agreement,
<https://511ny.org/help/24>): no fee; we may "redistribute, enhance, repackage, and add value to the data" but not
alter what a report says; we "must display the time at which the data was published or last updated wherever [we]
present it" (every event, sign and snapshot shows its time); acknowledged as "powered by 511NY" with a link. The old
511ny.org developer API (`511ny.org/api/getcameras?key=`) and its key (`SIZEUP_511NY_KEY`, `[roads] key`,
`cameras_url`) are gone: the config says so if they are still set.

Considered and not used:

| source | why not |
|---|---|
| 511ny.org's own map endpoints (`api-511x-nysdot.carsprogram.org`) | undocumented: the site's, not for us |
| data.ny.gov | Thruway interchanges (`7jkf-259w`), travel plazas, gantries; archived 511 events: no live cameras or events, and the static data is the gazetteer's |
| NYSDOT Reference Markers (ArcGIS) | mile markers: static, in the gazetteer (#67, #83) |
| CTroads (Connecticut, I-95 in Greenwich) | the same kind of keyed developer API (events, signs, advisories, 10 calls a minute); its API documents no cameras and its terms page could not be read: later, if CTDOT confirms |

Camera video (HLS) is not proxied from either source: snapshots only (neither source's terms speak
to re-serving video, and every segment would come through the hub).

### Cameras that are down

A camera is **down** when its latest image is older than 5 min (by `Last-Modified`: the county's 2021
placeholders) or its snapshot fetch fails 3 times running (a 404, a timeout); a fresh image brings
it back on its own. The hub looks at every camera every 15 min (`Roads.sweep`), so the map knows
before anyone opens one. Down cameras are obvious and out of the way: on the map the icon is dim
with a small red "!" badge (and *Hide down cameras (N)* in the Layers box hides them, off by
default, per viewer); in the incident viewer's Cameras panel and the before/after picker they are
never shown as a stale thumbnail: the live ones come first and the down ones fold into a one-line
"N cameras down" row (expandable, each with how far and since when); the viewer shows *Down since
hh:mm (last image hh:mm)* rather than the old picture (`GET .../image` answers 404 `{error: "no
current image", down, down_since, last_image}`). Each camera in `/api/cad/roads` carries `down`,
`down_since`, `last_image` and `cadence` (how often its source's snapshots change: the county 8 s,
the Thruway and 511NY about 60 s; the viewer says *Snapshot, updated every N s*).

### Live video

> "can we do live feeds, instead of just screenshots?" (user, 2026-10-13; #101)

Per provider: the **Thruway**'s camera list gives each camera an HLS stream (`videourl`, on
`nysdot.skyvdn.com`: 512×288 H.264, about 205 kbit/s, 6 s segments; it answers a plain client with
no key, CORS open); checked 2026-10-13. **511NY**'s inventory has a `VideoUrl` for some cameras
(kept as `video`; untested until access is approved). The **county**'s cameras are JPEG only, every
8 s. The terms are those of the pictures (the Thruway's disclaimer: no resale or redistribution for
profit); the stream is re-served only to signed-in members, only while one of them is watching.

The viewer plays a stream **muted** (hls.js 1.6 from cdnjs, or Safari's own HLS), through the hub:
`GET /api/cad/cameras/<id>/stream/playlist.m3u8` (the camera's master playlist), `.../<chunklist>.m3u8`,
`.../<segment>.ts` (`Roads.stream`). The hub fetches only what a playlist named, as a plain file name
in the stream's own folder; a playlist that names anything else is refused. A playlist request opens
or keeps the camera's stream; segments are served only while one was asked for within 30 s, so a
closed viewer stops the flow by itself (the player stops polling); a hidden tab pauses the player
and its polling. **At most `[roads] stream_max` streams at once, hub-wide** (8 by default since #125, was 4; a
camera watched by several pages is one stream: the next camera gets 429 and that viewer shows snapshots); the
viewer itself shows one camera at a time. Each page names itself (`?v=<token>` on the playlist; the hub names
the chunklist with it) and says when it stops watching (`GET .../stream/close?v=`): the stream and its pump
stop at once when nobody else watches, instead of after the 30 s idle timeout. A second page watching a
camera already open gets the same origin session (the hub's copy of the master playlist), so every page's
chunklist is the pump's one copy. Any failure (no HLS support, a stream that
won't play, the cap) falls back to the snapshots and says so for a few seconds. The viewer always
says which it shows: **Live** (only once the video is actually playing), or **Snapshot, updated
every N s** with the source's real cadence (the county 8 s, the Thruway and 511NY about 60 s).
Thumbnails (the Cameras panel, the board) stay snapshots.

**Smoothness** (refs #101, after a user report of a "stop-motion" feed on *I-287 Just East of
Interchange 9*): measured at the origin, that camera (TA_012) encodes at **1 fps** (4 frames per 4 s
segment, ~3 KB/s) while a smooth one (TA_006) is 15 fps: the source itself is low-rate (a night /
low-light setting). The hub now measures each open stream's frame rate from the segments it relays
(`sizeup/hlsseg.py`: the video PES packets; `GET .../stream/status` → `{open, fps, ahead, target_s,
source_down}`), and the viewer says *Live · low frame rate from the source (~1 fps)* rather than
pretending. Failed playlists before a success were **origin outages on particular cameras**: idle
Thruway streams answered their first playlist with the origin's own 504 after 30 s or hung (TA_005,
TA_011, TA_057 one night), which the hub turned into a 502 after its 10 s timeout and hls.js retried.
Now the first playlist gets 6 s (`STREAM_OPEN_TIMEOUT_S`); a source that doesn't answer is
remembered for 5 min (`STREAM_RETRY_S`, 503 `{source_down: true}` at once) and the viewer shows
snapshots immediately with "no live video from the source right now"; the player doesn't retry the
manifest. **Relay latency**: while a stream is open a pump thread keeps its chunklist fresh (served
from the hub's copy when under 2 s old) and the newest 3 segments fetched ahead of the player
(`Roads.pump_once`), so a segment is one local hop rather than a fetch from the origin per 6 s; the
player sits 3 segments behind the live edge with up to 30 s buffered, and a stall shows *Buffering…*
instead of silent stop-motion.

**Snapshots at the source's cadence**: a snapshot-only camera is polled at its own cadence (the
county's 8 s, the Thruway's about a minute when no stream plays), with `If-None-Match` against the
proxy's `ETag` (the picture's time; also `Last-Modified` and `?since=`): 304 when the hub's picture
is no newer, so no bytes move for nothing; the hub itself asks a camera again after half its cadence
(`Roads.image_ttl`: the county's every 4 s, 15 s at most). The age under the picture ticks.

Measured 2026-10-13 on a Mac, a hub with the real Thruway feeds and two streams open for 60 s
through the proxy (a client polling each chunklist every 6 s and fetching each new segment, like
hls.js): 13 segments, 1.15 MB served, 18.7 KB/s; the hub process used 2.7 s of CPU over the 95 s run
including its feed refreshes and health sweep, about 3% of one core; memory steady around 300 MB
RSS. Each stream is at most ~26 KB/s (205 kbit/s) each way, so the 4-stream cap is ~105 KB/s out
and in, well within a 0.25 vCPU Fargate task (the hub's size then; it is 1 vCPU now); the pass-through does no
decoding. One stream origin
answered 502 at open during the run: that is the fallback path (snapshots) working.

### Camera DVR (#277)

`sizeup/dvr.py`: the live cameras' segments kept on the hub's disk so the viewer can scrub back. Copies, no
re-encode: each segment as the hub serves it live (checked and repaired, #276). On demand only, at most
`[roads] dvr_max_cameras` (12) at once, in this order: `dvr_always`; an open CAD event's cameras (within
`dvr_near_m`, and the ones just before / at / after it along the road); the cameras a dispatcher **Keep**s in the
viewer for 24 h (`POST /api/cad/cameras/<id>/dvr/pin {on}`, dispatchers and admins, in their activity; kept in the
CAD store's meta `dvr_pins`, so a deploy keeps them); the ones someone is watching live, and for `dvr_linger_min`
(30) after. Snapshot-only cameras (the county's) are not recorded. Eight workers record side by side, each camera
on its own 4 s cadence (measured: 12 cameras keep up with no gaps). A camera's own session never goes through the
live viewers' segment cache. A chunklist that fails is asked again at once with a new session; three failures in
a row, the camera waits (15 s doubling to 5 min; to 60 s for one recorded in the last hour). A source that stops
answering while other cameras record is one line when it stops and one when it is back, not a hub error (#1608);
Settings > Station > Health shows the minutes lost per camera. A stream whose sequence starts over is carried on.

A rolling window per camera (`dvr_window_min`, 120), a cap over all (`dvr_max_gb`, 6) and 3 GB of disk always
left free, made room for before each write: the oldest go first; when nothing more can go, recording stops and
the viewer says so ("Rec stopped", the reason in its tooltip) until there is room. Measured 2026-11-07: about 150-200 kbit/s per camera, 130-175 MB per 2 h; 12
cameras, about 2 GB. Files under the state folder's `dvr/<camera>/<seq>_<start ms>_<duration ms>.ts`, written
whole (temp file, rename); the index is the file names (an app restart finds them).

`GET /api/cad/cameras/<id>/dvr` (`{recording, why, pinned, from, to, segments, bytes, window_s, gaps}`),
`.../dvr/index.m3u8` (a VOD playlist, `EXT-X-PROGRAM-DATE-TIME` on every segment, a discontinuity at a gap),
`.../dvr/<seq>.ts`. Behind Cloudflare Access like the rest of `/api/cad`; no share links, nothing public.
The viewer: ● Rec (why, in the tooltip), the timeline, the time showing, **Live**, **Keep**.

A segment's time is when it first appears in the chunklist, less the durations listed after it; after the first,
each begins where the one before ended, as long as that lies between the earliest and the latest it can have begun
(#597). It can be off by up to a round (4-8 s) from the camera's own clock, never more.

**Network**: the service runs in the default VPC's subnets with a public IP (sizeup-aws `9-service.sh`:
`assignPublicIp=ENABLED`), so the recording's ~1.6 GB a day per camera comes in through the internet gateway, not a
NAT gateway: no data-processing charge.

**A deploy** (`sizeup/handoff.py`): the recordings are on the task's ephemeral disk: the new task starts with
none (a standby task doesn't run the app, so it doesn't record either), and there is a gap from the old task's
DRAINING to the new one's app serving. The pins carry over (the CAD store, Litestream).

**Terms**: 511NY's Developer Access Agreement (https://511ny.org/help/24, last updated 2026-09-18) has no clause on
storing or recording; it allows us to "redistribute, enhance, repackage, and add value to the data", not to alter
"the substance of a report", and asks the time of the data wherever it is shown (the timeline shows it). It also
asks that NYSDOT be kept informed of material changes in use. The Thruway's disclaimer: no resale or
redistribution for profit. Recordings stay department-internal.

**Since #322/#323** we record our response area's cameras around the clock (a 12 h window) and keep **incident
clips** for a year (below). That is a material change in use: tell 511NY's program manager (24/7 recording of the
area's cameras, saved clips attached to incidents, kept a year, department-internal, never redistributed).

#### Shared storage: 12 h of our response area (#322)

With `dvr_dir` on storage shared between tasks (EFS: `[roads] dvr_shared = "auto"` sees an `nfs4` mount there;
`true` / `false` force it), the recording outlives a deploy, so:

- the cameras with video in our **response area** are recorded around the clock (reason `always`), on top of the
  on-demand ones. The same Settings decide it as for the camera wall (Settings > App > Console > General > Camera wall, `Roads.area_rows`): inside
  our fire districts or within its `margin_m` (1000) of them, its includes, never its excludes, and `[roads]
  dvr_extra_m` (1000) beyond that margin for the ones just outside. **8 cameras** with the defaults in the camera
  lists captured 2026-11-07 (5 with no extra, 7 with 500 m, 15 with 1500 m; `tests/test_dvr_shared.py`'s replay
  test). `[roads] dvr_area` (a polygon or bbox) only as an override;
- the window is `dvr_shared_window_min` (720), the cap `dvr_shared_max_gb` (25) over `dvr_shared_max_cameras` (20),
  and the workers scale with it. Measured on the captured segments: ~190 kbit/s, **~1 GB per camera per 12 h**: ~8 GB
  for the area;
- only the lease holder writes or deletes (the app's fence, `sizeup/fence.py`), and a camera merge's folder rename
  (`follow()`, #324) only on it and never while a clip of either camera is being saved (`may_move`); the standby's
  warm app never makes a DVR. The leader keeps each camera's last key, end and sequence offset in a small state
  file beside the recordings (`.dvr-state.json`, `sizeup/dvrstate.py`, #596: written whole every 5 s and on a clean
  stop). The offset outlives the task (#597): with it a restart or a short handover neither says "started over" again
  nor records the chunklist's segments a second time; with no state at all, only the entries that begin after the
  recording's end are taken as new. A new leader resumes from it and records at once; it reads the index in the background (the file names
  carry the size, `key_t0_dur_bytes[_n].ts`, so no stat per file over NFS; the older forms still read). Until that
  is done a camera's own folder is read when its recording is asked for (playback, a clip, Keep), nothing is evicted
  and the cap is weighed against the bytes the state counted (2 % over at most). No state, or one over 10 min old:
  the index is read first, as before (measured on EFS: ~11-20 s for ~128,000 files). For 5 min after the start it
  lists the folders again every 30 s, off the recording's thread, taking in what the draining leader wrote after
  the first look and dropping what it evicted; another writer's temp file (temp names carry the writer's token) is
  left alone until it is 60 s old;
- without shared storage nothing changes: local disk, 2 h, the on-demand cameras only.

The infra is sizeup-aws `14-dvr-storage.sh` (EFS, encrypted, General Purpose, **Bursting** throughput, no lifecycle,
no backups: ~$2.50/month for 8 GB; mount targets in the service's subnets; NFS only from the task's security group;
an access point `/dvr` as the container's user; a file system policy: TLS, the task role through the access point
only). The task definition then mounts it at `/data/dvr` (the default `dvr_dir`): that change deploys only after the
script has run.

### Camera wall (#125)

> "on the monitor page and the overview page, can we add a way to look at all of the cameras in our
> jurisdiction live? somehow turn that on and off so we can visually see all of them" (user, 2026-10-14);
> then "we should show all the live feeds we can, more is better; there are not that many in our
> jurisdiction that are purely live".

The Overview (the console's and the wall board's, `/monitor`) can show a grid of every camera in our area
in place of the map, beside it or under it (*Layouts*, below), or on it (*Camera overlay*). The grid takes
its columns from its own width: 2 (3 on a wide one) on the dispatch screen, 4 to 6 on the wall board (whose
cards column narrows while the cameras are on), 1 on a phone (`static/camwall.js`, `cadmap.css` `.cw-*`).

**Layouts** (#147: "I'd like to be able to show them side by side: map/cameras/incidents, or map/cameras on
the left above/below and incidents on the right... or overlay the cameras on the map too"): the button became a
picker in the Overview's head, the same on the wall board: **Map** · **Cameras** · **Side by side** (map | cameras) ·
**Stacked** (map over the cameras, or under them with *Swap*). The wall board keeps its events column on the right;
the console's Overview has none (#217: the queue on the left lists the calls on every view, with who is talking on
each and, on the Overview, its newest transmission and note), so the map and the cameras take its width. Remembered per screen
(`localStorage` `sizeup.overviewLayout` `{overview, monitor: {mode, swap, side, stacked}}`; #125's switch is read
once as *Cameras*). Side by side and Stacked have a divider between the map and the cameras (the #139 separator: drag,
the arrow keys, Home or a double-click for half and half, each pane at least 200 px, the map resizing live), its
share remembered per layout. A phone (640 px and under) has Map and Cameras only. An active highway event's
before / after cameras stand out in every layout: highlighted tiles on the wall and the overlay, ringed and
labelled on the map without the overlay.

**Camera overlay** (#147, a Layers toggle since #168: "overlay should only be an option in layers, not here"):
*Camera overlay* at the top of the Overview map's Layers box (the console's and the wall board's), off by default,
per viewer (the box's "overview" set in `sizeup.mapLayers`, key `camoverlay`). On, each camera in our area is a
small tile at its spot on the map wherever the map shows (Map, Side by side, Stacked; `static/camoverlay.js`):
nudged apart with a leader line to the exact spot, sized by zoom from 72 px at zoom 10 to 208 px at 15, hidden
under zoom 10, live where it streams under the same budget and rules as the wall (a camera live on the wall is a
snapshot on the map, one stream and one slot), down cameras as the dim "!" only. The event's map has no overlay
(its Cameras panel shows the event's own). A screen whose saved layout was the old *Overlay* opens as *Map* with
the toggle on, once.

**The area** (`GET /api/cad/cameras?area=ours`, `Roads.area`): every camera inside our fire districts (the
county GIS layer, ours by `[cad] monitor_departments`; the county's 2011 polygons put Rye Brook inside
"PORT CHESTER FD") or within a margin of them (1000 m by default) so the I-95 cameras at interchange 21 and
the ramp count; down cameras too, flagged. Before the district layer is loaded: our municipal boundaries
(Port Chester, Rye Brook), else a box around both, and the wall says so. **Settings >
App > Console > General > Camera wall** (admins; overrides section `camera_wall`, audited, exported and imported with the rest): the margin,
and any camera put on (*Always*) or taken off (*Never*) by hand, with every camera we have listed with
where it falls. With the cached data on 2026-10-14: **9 cameras** (3 Thruway on I-95, all streaming; 6
county DPW at King St / Willett Ave / N. Pearl St and Westchester Ave at Purchase St, snapshots every 8 s);
the next one out is *I-287 Just East of Interchange 9* at 1.25 km (*Always*, or a 1300 m margin, adds it).

**A tile** plays live video where the source streams (muted, `playsinline`, hls.js through the hub with the
page's token), else the snapshot at the source's cadence, fetched only when newer (`If-None-Match`); its
name, road, direction and milepost, the picture's age, *Live* only while the video plays, a small note when
the source's frame rate is low or the stream fell back to snapshots (the hub's cap: 429, retried in a
minute; the source down: 503, retried after the hub's 5 min). A click opens the camera viewer. Sorted by
road then mileage (our mile markers, the before / after picker's); an active (else pending) emergency on a
highway pins its camera just before / at / just after first, highlighted ("Before · 0.2 mi"), even from
outside the area. Down cameras fold into one *N cameras down* tile that opens in place.

**Bandwidth**: only tiles on screen play or refresh (an `IntersectionObserver`); a tile that leaves the
screen stops its stream at the hub too (`stream/close`), and the whole wall stops while the page is hidden
or the Overview isn't shown (an incident open). At most `streams.per_viewer` live tiles per page: `[roads]
wall_streams`, or 0 (the default) for every streaming camera in the area (3 today).

**Measured** 2026-10-14 on a Mac (M5 Pro), the hub's `Roads` with the real Thruway origins, a simulated player per
stream polling its chunklist every 2 s and fetching each new segment, for 60 s (`/tmp`-only script, not in the repo):
the area's **3 streams**: 0.31 s of CPU (0.5 % of a core; 0.17 % per stream for the relay alone), 64 KB/s in from the
origins (21 KB/s per stream, the first minute's prefetch included), 56 KB/s out to one page; **every streaming Thruway
camera in our bbox** (15 listed, 11 answering; 4 dead at the source got 503 and held no slot): 3.2 % of a core, 608
KB/s in during the first minute (the pump's start-up prefetch; ~26 KB/s per stream steady), 308 KB/s out. The earlier
#101 figure, a whole hub process with its feeds, sweep and HTTP serving, was ~1.4 % of a core per stream; on the hub's
0.25 vCPU Fargate task of that time (1 vCPU now) that makes 16 streams ~90 % of the task, which is too much, so the
cap is **8** (~45 % of the task at worst; the area's 3 streams are ~17 %, about 80 KB/s in and 80 KB/s out per page
watching). Several pages watching the same cameras (the console and the wall board) share the streams: one origin
session each, the output scales with the pages (~26 KB/s per stream per page).

### How the highway layers work

Each provider fetches its feeds on its own schedule and keeps only our area (`[roads] bbox`: Port
Chester, Rye Brook and the mutual-aid neighbours with a margin, Greenwich included); one disk cache
(`roads511.json` in the state dir) holds what each kept, items only, so a restart spends no calls.
A refused key (401 / 403) waits 30 min, a 429 5 min, anything else backs off 1 min doubling to 15,
never under the feed's floor; one provider's error never touches the other's data.

**The 511NY key never leaves the hub.** It is not in any response, the cache, an error or the log
(`_redact`; `tests/test_roads.py` checks each). **The browser never talks to a provider or a
camera**: `GET /api/cad/cameras/<id>/image` is fetched by the hub from the camera's snapshot URL as
its provider lists it, kept 15 s (one fetch however many are watching; four cameras at a time at
most), and served with `X-Image-Time` (the camera's `Last-Modified`, else when the hub fetched it).
A camera that stops answering gets its last snapshot for up to 10 min, marked stale. So the key
stays private, and there is no mixed content or cross-origin request behind Cloudflare Access.
Anyone signed in may look (viewers too): these are all GETs.

| | |
|---|---|
| `GET /api/cad/roads[?rev=]` | `{configured, note, sources: [{name, short, label, link, configured, at, status: {cameras, events, signs: {on, at, n, error}}}], rev, cameras, events, signs, mileposts, exits, highway_places}`; the same `rev`: `{rev, same: true}` (the pages poll each minute). `configured`: any source is on; `note`: why 511NY isn't, when it isn't. Each camera, event and sign has `source` and, from the Thruway, `mile`. |
| `GET /api/cad/cameras?q=&near=lat,lon&n=` | `{cameras}`: cameras for the place search, or the nearest to a point |
| `GET /api/cad/cameras/<id>/image` | the snapshot (`image/*`), `X-Image-Time`, `X-Image-Stale: 1` when old; 404 no source on / no such camera, 502 the camera didn't answer |

**@ cameras.** `Roads.search_places(q)` answers "@I-95 exit 21 camera", "@287 mile 2.5 camera" in
the place search's shape (`{kind: "camera", label, sub, lat, lon, source, camera}`), and the app
hands it to the CAD as `cad.place_providers`, for #67's `/api/cad/places` to ask. In the page,
`MapLayers.searchPlaces(q)` and `MapLayers.openPlace(place)` do the same, and any element with
`data-camera="<id>"` (a camera chip in a note) opens the viewer.

**Without any source** (`thruway = false`, `county = false`, `ny511 = false`) nothing is fetched, the log says so
once, the four layers are greyed in the Layers box with the reason, and the mileposts and exits still work. Without
511NY's username and password the signs still come (public) and the box says *511NY incidents and closures: waiting
for credentials (SSM /sizeup-hub/511ny-user and /sizeup-hub/511ny-pass)*; Settings > Data sources lists each 511NY
feed (every 5 min; the CARS-Hub's cameras hourly) with the same words.

**Setting up 511NY:**

1. The username and password into SSM (done 2026-11-04): `/sizeup-hub/511ny-user`, `/sizeup-hub/511ny-pass`,
   SecureString. `deploy/aws/taskdef.json` passes them to the hub as `SIZEUP_511NY_USER` / `SIZEUP_511NY_PASS`
   (a task whose `secrets` name a missing parameter doesn't start: add a reference only once its parameter exists).
   The execution role reads `/sizeup-hub/*` (`2-iam.sh`).
2. Try them locally first, one request per feed: `.venv/bin/python tools/ny511_probe.py --keychain [--hub] [--save DIR]`.
3. Nothing to set in `deploy/hub/config.hub.toml`: 511NY's addresses are the defaults.

```toml
[roads]                          # sizeup/roads.py; leave out: the Thruway, the county and 511NY on
thruway = true                   # the NYS Thruway Authority's public feeds: I-95, I-287 (no key)
county = true                    # Westchester County DPW's cameras (no key)
ny511 = true                     # 511NY: signs (public); events and CARS-Hub cameras with the username and password
events_url = ""                  # "" = the CARS API's /events, "off" = none
signs_url = ""                   # "" = https://nyapi.carsprogram.org/signs.json, "off" = none
ny511_hub = ""                   # "" = https://nysdot.carsprogram.org/hub/ (its data/cctv.xml), "off" = none
carshub_imagery = true           # the CARS-Hub's new cameras shown (false: counted against ours only)
bbox = [-73.80, 40.92, -73.56, 41.10]   # west, south, east, north
events_every_s = 300             # 511NY; at least 300 (the Thruway: every 2 min, fixed)
signs_every_min = 5              # at least 5
cameras_every_min = 60           # at least 10 (the CARS-Hub's CCTV)
# username, password: env SIZEUP_511NY_USER / SIZEUP_511NY_PASS only; enabled = false turns everything off
```

## Road projects & closures (#185)

> "can we add road projects/etc when roads might be closed etc what dates/times and all that and include that as a
> layer?" (user, 2026-10-15)

A **Road projects & closures** group in every map's Layers box (`roadprojects.js`, key `roadwork`: the old *Roadwork*
layer's, so each viewer's and event's choice carries over; the Thruway's roadwork is drawn here, once). A stretch of road
is a line, a project's footprint a faint area with a dashed edge, a point a mark. **Active now** is solid in the
closure's colour (full closure `--err`, lanes and the rest `--warn`); **upcoming** is dashed / hollow in `--info`. A
**Today / This week / All** filter (per viewer). Today and This week show only **dated** items (#237): the source gives a
start (a date or a time), and its dates (with an end, its daily hours, or open-ended from that start) overlap the window.
An item with no start, or only a completion or target date (the NYSDOT, Thruway and CTDOT capital projects, a village
notice whose dates are in its words, the Thruway's "Until further notice" roadwork), is shown under **All** only; the
panel's line counts dated items only and adds how many are without dates (*2 active · 1 upcoming this week · undated:
2 projects, 3 notices (in All)*). A click (#278: one fact a line): what, where, in effect now or when it starts, its dates
and daily hours as the source gives them ("start ?", "Until further notice", the source's own words in quotes), lanes,
detour, the source's own text, a link to the source's page; the source and when it updated the item in the foot, how it
was placed and the time zone behind its "i". Notices that name
no place we can find are listed in the box (title, date, link), never put on the map by guess.

**Incident view:** under the address, a line for each dated closure whose window covers the event's time, within 300 m
of its point, or on its own street within 1.5 km: *Road closed: Westchester Ave between N Pearl St and King St until
3:00 PM (511NY)*. Undated projects and notices are never named there (#237).

| Source | Endpoint | Auth | Status |
|---|---|---|---|
| Thruway roadwork | `webdataapi.thruway.ny.gov/api/data/events/xml` (through `roads.py`, no second read) | none | used |
| Thruway capital program | `webdataapi.thruway.ny.gov/api/data/capitalprogram/xml` (active projects, completion year) | none | used |
| NYSDOT capital projects | `gis.dot.ny.gov/.../CapitalProgramProjects/FeatureServer/4` (In Construction footprints) | none | used |
| CTDOT project work areas | `services1.arcgis.com/.../CTDOT_Project_Work_Areas/FeatureServer/0` (Greenwich, in construction) | none | used |
| Village notices | Port Chester (CivicPlus Alert Center, News Flash), Rye Brook (WordPress), Greenwich (CivicPlus) RSS | none | used |
| 511NY events | the CARS API's `/carsapi_v1/api/events` through `roads.py` (start, end when given, lanes, full closure, scheduled occurrences, detour, line, cross streets) | HTTP Basic (`SIZEUP_511NY_USER` / `_PASS`) | with the credentials |
| 511NY WZDx | the CARS API's `/carsapi_v1/api/wzdx` (`[roadwork] wzdx = true`) | HTTP Basic | with the credentials |
| Another WZDx | `[roadwork] wzdx_url` (public) | none | off until set |
| Thruway lane-closure schedule | `content3.thruway.ny.gov/travelers/laneclosures/` (HTML only) | n/a | not read: ask the Thruway for a feed |
| CTroads events | `ctroads.org/api/v2/get/event?key=` | key + CTDOT's written consent | waiting |
| Waze for Cities | partner feed | agreement | waiting |

Read only while someone looks (an ask within an hour), with `If-None-Match` / `If-Modified-Since`: the notices every
20 min, the capital programs daily, a WZDx feed every 5 min. Cached under the state dir (`roadprojects.json`: items,
never a key or an address). Nothing goes into the CAD's state push (#146). Two sources' records of one work zone (the
same road, within 60 m, at overlapping times) are drawn once, 511NY's first; a notice is never folded into another.
`GET /api/cad/roadprojects` (ETag, 304) and `GET /api/cad/roadprojects/near?lat=&lon=&address=&from=&to=`.

## The airport (HPN): the Airport layer, places, alerts

> "the airport is part of Port Chester / Rye Brook area, we respond (Port Chester) to their L2+ alerts"
> (user, 2026-10-13; GitHub #87)

**On the map.** The Layers box has **Airport** (the field's outline at any zoom; from zoom 12 the runways
with their numbers at the ends, the taxiways, the aprons; from 13 the hangars and other buildings and the
points of interest: the terminal, the FBOs, the control tower, the Command Post / EOC staging area, the
two entrances) and, under it, **Approaches** (off by default: the final approach paths to runways 16 and 34
from the FAA CIFP and the fixes on them, labelled, CZIMR and ISLET among them, so "inside CZIMR" can be
read against the map). Both are remembered per viewer like the other layers; the Airport layer also comes
on by itself, on that map only, for an event at the airport (within 1.5 km of the field, or typed Airport),
marked "event here" in the box until unticked, and the event's map takes in the whole field. The data is
`data/khpn_airport.geojson` (`GET /api/cad/airport`; `tools/fetch_airport.py` from the OSM and FAA files in
`data/airport/`, sources in the README), drawn by `sizeup/web/static/airport.js`, which `maplayers.js` lists
and switches.

**Places.** The "@" search and the location box know the airport's places (category *airport*): `@hpn`
lists them all; `@staging way`, `@airport command post` or `@airport EOC` find the **Airport Command Post /
EOC (staging)** at 1 Airport Emergency Staging Way (the NYS address point: the spot is to be confirmed on
the ground); `@runway 16`, `@taxiway B`, `@gate C`, `@million air`, `@terminal`, `@airport entrance`. The
ARFF station and Signature's office are not in the data: add them in Settings > Places when known.

**The event.** Type **Airport** with the FAA's three alerts (AC 150/5200-31C, *Airport Emergency Plan*,
para 7-1-4a) and the other calls PCFD has had at the field: *Alert 1 (local standby)* (an operational defect
that should not normally cause serious difficulty: notification only, ARFF stands by; PCFD normally not due,
to confirm; no run card), *Alert 2 (full emergency)* (a defect with danger of an accident: fire on board,
unsafe gear, hydraulics, an engine out; all units to their positions, the airport closed after the landing),
*Alert 3 (aircraft accident)* (an accident on or in the vicinity of the airport), *Aircraft accident off
airport* (Rye Lake 2023; dispatched as an Alert 3 or as a normal call: to confirm), *Aircraft in the water /
water rescue* (Rye Lake, Kensico, Blind Brook), *Fuel spill / hazmat* (the tanker rollover of December 2025),
*Aircraft fire / ground emergency* (APU, brakes, a cabin fire at the gate), *Structural fire on the airport*
(terminal, hangar, fuel farm), *Disabled aircraft / runway excursion* (2021), *Bomb threat / security*,
*Hijack* (whether FD is dispatched: to confirm), *Other*. Each subtype carries its definition (`help` in
`data/cad_lists.json`): on the subtype pick-list as a hover, behind "?" on the event and in Settings. The
list and the wording are a proposal marked "to confirm" like the other guesses (#105); the spoken phrases are
terse ("an Alert 2, full emergency, at Westchester County Airport", "an aircraft accident near the airport",
"an aircraft in the water", "a fuel spill at the airport").

**Alert vs Level.** The alert is the FAA's (1 / 2 / 3). Westchester responders overlay a **Level 1–5** on
the souls on board (1–2 / 3–10 / 11–25 / 26–50 / 51+, reported by responders, unofficial), so "Alert 2 Level
3" can be heard. The CAD keeps both and never derives one from the other: "Level N" alone is the souls
Level, never the alert; the dispatcher picks the alert.

**Run cards** (the department, 2026-10-13: "put Engine 64, 62 and Rescue 40 on the Alert Level 2, and FDR on
the 3 and up"): **Alert 2** = Engine 64, Engine 62, Rescue 40, by name, in that order; **Alert 3** = the full
department response. Both are the department's own (`confirmed` in the data file: seeded as not a default,
shown with a *department* chip instead of *default* / *edited*, no "not PCFD policy" banner for them; Reset
puts them back as given; a database seeded with #96's stand-ins gets them on the next open unless someone
edited those). "And up": *Aircraft accident off airport* and *Aircraft in the water* take Alert 3's card
(plus Marine 40 for the water) as a proposal, marked to confirm. Alert 1 has no card. Every card's remarks
line carries "Staging: Airport Command Post / EOC, 1 Airport Emergency Staging Way" (the NYS address point,
to be confirmed on the ground). The dispatch for an Alert 2 reads "Port Chester Fire, Engine 64, Engine 62,
Rescue 40, respond to 240 Airport Road, for an Alert 2, full emergency, at Westchester County Airport. Time
out 14:32."

**What the tower passes.** An Airport event carries the ARFF notification (AC 150/5200-31C): **aircraft
type**, **nature of the emergency**, **minutes out**, **runway** (16 / 34 / 11 / 29), **souls on board** with
the **Level** it implies (set from the souls unless said), **fuel on board**, **dangerous goods**. The event
view shows them in one compact row under the location ("Aircraft Boeing 737 · Nature unsafe gear · ETA 12 min
· RWY 16 · 140 souls (Level 5) · 12,000 lb fuel · DG: none"), with the subtype's definition behind "?"; Edit
(dispatchers and admins; the new-event form too) has a field for each, the Level following the souls as they
are typed. The queue and the wall board's cards show the same line ("Alert 2 · Boeing 737 ·
unsafe gear · 12 min · RWY 16 · 140 souls (Level 5)"); `incidents.csv` has it as a last column, *Airport*.
Stored on the event (`acft_*` columns, added to an older database on open; older events have none) and in
`POST /api/cad/incident` as `acft_type`, `acft_nature`, `acft_eta`, `acft_runway`, `acft_souls`, `acft_level`,
`acft_fuel`, `acft_cargo`.

**Pages and the talkgroup.** A 60 Control page for us (by tones, #84) or a Fire/EMS dispatch that names the
airport ("Westchester County Airport", "the airport", "HPN"), an alert ("Alert 2", "alert two", "Alert II",
"alert level 2", "full emergency", "local standby") or an aircraft emergency ("inbound with an emergency",
"declared an emergency", "emergency landing", "unsafe gear", "engine out", "smoke in the cockpit", "hydraulic
failure", "bird strike") opens the queued event as Airport (`sizeup/cad/airport.py` `heard()`): the alert
when one was said; an accident ("plane down", "aircraft accident", "crash") as an Alert 3 on or near the
field, *off airport* when the page puts it off the field (Rye Lake, Kensico, "near the airport", a street),
*in the water* when it does; a fuel spill, a hazmat condition, an aircraft fire on the ground, a hangar or
terminal fire, an aircraft off the runway, a bomb threat, a suspicious package, a hijack: that subtype. An
aircraft emergency with no alert said is left for the dispatcher with the nature as the note ("unsafe gear:
alert level not stated"); "Level 3" alone adds "the souls-on-board level, not an alert". The page's facts fill
the fields (`fields()`: "a Boeing 737", "12 minutes out", "runway 16", "140 souls on board" / "POB" /
"persons on board" / "48 pax 4 crew", "12,000 pounds of fuel", "no dangerous goods"); a repeat of the page
fills what was still empty. "240 Airport Road" alone is not the airport: a fire alarm at the terminal stays
an alarm. While exactly one Airport event is open, every transmission on the **Airport Incident** talkgroup
(333) is linked to it (reason "Airport TG"), whoever is talking; two open and it can't tell whose, so none; a
link a person removes is not put back.

**The airport's own units.** Airport 7, Airport 11, Airport 17 (ARFF, Airport Operations, county department
259) and Car 2591 are on a folded *Westchester County Airport (ARFF)* board as mutual-aid units (never on a
PCFD run card, never picked by kind), so a P25 talker alias "AP7" or "Airport 7" on the Airport Incident
talkgroup resolves to the unit and the boards say "Airport 7" is talking. Their P25 radio IDs are not known:
nothing is guessed; a radio heard with such an alias gets a "heard" row in the registry, mapped when a person
confirms it.

## County GIS layers (Westchester County GIS)

> "add Westchester County GIS open-data datasets as map layers ... there are a lot of data points,
> let's focus on the important ones for fire service" (user, 2026-10-13; GitHub #91)

Every CAD map's **Layers** box has a **County GIS** group: Westchester County GIS open data as map
layers, one toggle per dataset under a folding sub-heading (*Parcels*, *Boundaries*, *Utilities*,
*Facilities*, *Hazards*, *Site details*, *Transportation*), each on or off per viewer (this browser's
`localStorage`, key `sizeup.gisLayers`; the folds are remembered too). Only the fire districts start
on. A layer with a minimum zoom says "zoom in" below it. A click on a feature opens the same small box
the highway layers use, with the configured fields as the county names them (a parcel: address, unit,
municipality, owner, class, acres, living area, year built, style, heat, fuel, tax map number), the
dataset's date and the source line. Our own fire district (`[cad] monitor_departments`: Port Chester
FD, Rye Brook FD) is drawn in the department's red; a fire station of ours likewise. *Buildings* can
be extruded by their height: the "3D" row in the group tilts the map. The attribution "Westchester
County GIS" is on the group and in the map's corner.

**One station, one mark** (#162). While a map's Trains layer is on, the county's *Train stations* leave
out the stations that layer draws from the MTA's data: a county station within 250 m of one, or within
1 km of one with the same name (`trains_field`; measured 2026-10-14, the New Haven Line's are 20 m to
215 m from the MTA's stop, and the nearest other station is 1.5 km away). So Rye and Port Chester show
once, as the Trains layer's station with the line's details. The Harlem Line's (White Plains, North
White Plains) always show, and with the Trains layer off, or `[trains] enabled = false`, every county
station does. The hub marks the copies when it serves the layer (`_trains`); the cached file stays as
the county gave it.

**Source: Westchester County GIS** (<https://gis.westchestercountyny.gov>, an ArcGIS Hub; the data
from the county's ArcGIS Server at `giswww.westchestergov.com/arcgis/rest/services/`). Surveyed
2026-10-13; the portal's categories are Basemap Planimetrics, Boundary, Tax Parcels, Infrastructure,
Environment & Planning, Transportation, Demographics (skipped) and Community Facilities.

**Terms.** The portal has no terms page and no licence statement; every dataset is public under the
county's disclaimer, on the portal's home page: *"the geographic information and all downloadable data
is provided "as is" to the public for general information, and are not accurate to surveying or
engineering standards, and not suitable for site-specific purposes. The County of Westchester hereby
disclaims any liability for any and all damage, loss, or liability which may result, directly or
indirectly, from the use of this GIS mapping system and downloadable data."* Some items carry that text
as their licence, some none; none restricts reuse, and `accessInformation` asks for "Westchester
County, NY GIS" as the source (given). The tax parcels carry the NYS ITS parcel terms as well: *"as
is", no warranty, "the User ... assumes all risks associated with its use"*, and the county's note that
the data is for general reference and the tax maps of record are each assessor's. Each entry in
`sizeup/gis.py DEFAULT_LAYERS` records its terms (`licence`) and its portal page (`page`).

**The starter set** (the dataset, its service layer, its date as the county states it, the fields shown):

| group | layer | the county's layer | date | on a click |
|---|---|---|---|---|
| Parcels | Tax parcels (zoom 15+, Port Chester, Rye Brook, Rye and Harrison only, weekly) | `DataHub_TaxParcels/0` (NYS schema, 258 k parcels countywide) | 2025 roll, May 2026 | address, unit, municipality, owner(s), class (NYS code), acres, living sq ft, year built, style, heat, fuel, tax map |
| Boundaries | Fire districts (on at first; ours in red) | `Datahub_Boundaries/153` | Feb 2011 | district, number |
| | EMS districts | `Datahub_Boundaries/152` | Feb 2011 | district |
| | Municipal boundaries | `Datahub_Boundaries/163` | | municipality, square miles |
| Utilities | Hydrants (zoom 14+) | `DataHub_Infrastructure/147` (22 k, from 50 departments, some partial) | Oct 2015 | fire district, hydrant number, municipality |
| | Petroleum bulk storage | `DataHub_EnvironmentandPlanning/165` (NYSDEC PBS) | June 2017 | facility, address, PBS number |
| | Tanks, towers, antennas | `DataHub_BasemapPlanimetrics/14` (structures with codes TANK / TOWER / ANTENNA) | per feature (photo date) | structure, height, top elevation |
| | Bridges & tunnels | `DataHub_BasemapPlanimetrics/16` (footprints: BRIDGE / TUNNEL / RAIL_BRIDGE / PEDESTRIAN_BRIDGE) | per feature | structure, photo date; the county publishes no load or clearance limits |
| Facilities | Fire stations (ours in red) | `DataHub_CommunityFacilities/183` | Dec 2015 | department, address, phone |
| | Police stations | `DataHub_CommunityFacilities/167` | | station, address, phone |
| | Hospitals | `DataHub_CommunityFacilities/178` (NYS DOH) | Apr 2020 | hospital, address, phone |
| | Nursing homes | `DOHdata/1` (hosted, NYS DOH) | Sept 2020 | facility, address, phone, occupied beds, operator |
| | Assisted living & adult care | `DOHdata/0` (hosted, NYS DOH) | Sept 2020 | facility, address, phone, beds, type, operator |
| | Public schools | `DataHub_CommunityFacilities/162` | | school, address, district, phone |
| | Houses of worship | `DataHub_CommunityFacilities/176` | | congregation, address |
| | Volunteer ambulance corps | `DataHub_CommunityFacilities/150` | 2016 | corps, address, phone |
| Hazards | Flood plains (FEMA) | `DataHub_EnvironmentandPlanning/157` (FEMA DFIRM: 100- and 500-year) | | flood plain (year) |
| | Wetlands | `DataHub_EnvironmentandPlanning/154` (USFWS National Wetlands Inventory) | May 2021 | type, NWI code, acres |
| Site details | Buildings (zoom 15+, our four towns; 3D by height) | `DataHub_BasemapPlanimetrics/5` (278 k footprints countywide) | per feature (photos 2000-2023) | height, roof and base elevation, photo date |
| | Driveways (zoom 16+) | `DataHub_BasemapPlanimetrics/10` | per feature | surface, photo date |
| | Parking lots (zoom 16+) | `DataHub_BasemapPlanimetrics/9` | per feature | surface, photo date |
| | Walls & guard rails (zoom 16+) | `DataHub_BasemapPlanimetrics/12` (guard rails, road barriers, stone / concrete / retaining / noise walls) | per feature | barrier, photo date |
| | Streams | `DataHub_BasemapPlanimetrics/0` | | stream, kind |
| | Lakes & ponds | `DataHub_BasemapPlanimetrics/11` | | water, kind |
| Transportation | Railroads (zoom 13+) | `DataHub_BasemapPlanimetrics/1` (the county's rail lines; no owner or electrification field: the New Haven Line's catenary is a fixed note) | | line, kind |
| | Train stations (the New Haven Line's left out while the Trains layer is on: it draws them) | `DataHub_Transportation/156` | | station |
| | Bee-Line bus routes | `DataHub_Transportation/154` | Apr 2022 | route, name |
| | Bee-Line bus stops (zoom 15+) | `DataHub_Transportation/153` | | stop, on, at, routes |

**Looked for and not on the portal** (Hub search and every service enumerated): water mains, gas
transmission, electric substations and lines, dams, railroad grade crossings, cell towers (only the
TOWER / ANTENNA footprints above), sewer pump stations (only treatment plants, mains and manholes),
emergency shelters, airports / heliports (that folder needs a token), a fire response-area layer other
than the fire districts, swimming pools, fences, stairs, overhead wires, curbs (the edge-of-pavement
polygons are the *Roadways* layer), building storeys or use (the parcel has style and year built),
private schools, a Greenwich edge (the county's data stops at the state line). Not included on
purpose: school districts, demographics, utility poles (188 k points from 2004), the storm-drain and
sewer layers, zip codes, zoning, land use. Worth adding later with one entry each: the EPA hazardous
waste / TRI facilities (hosted `EPAdata`), the hurricane storm-surge and planning zones, water districts
(the supplier per fire district, with a phone), police districts, traffic cameras (the county's copy of
511NY's), 2-ft contours, the 2025 aerial photo service.

**How it works** (`sizeup/gis.py`): the hub (or all-in-one; a station has no maps) fetches each layer
through the ArcGIS REST query API (`<layer>/query?f=geojson&outSR=4326&geometry=<bbox>&outFields=...`),
paged with `resultOffset` and never more than the service's `maxRecordCount` a page, with only the
configured fields and only our area (`[gis] bbox`, or the layer's own: the parcels and the planimetrics
keep to Port Chester, Rye Brook, Rye and Harrison with a margin, and the parcels add
`MUNI_NAME IN (...)`), the geometry rounded to 6 decimals and simplified (Douglas-Peucker, the entry's
`simplify_m`: 0.5 m for parcels, 0.3 m for the planimetrics, 1 m for water). What is kept is cached on
disk (`gis/<key>.geojson` under the state dir, with the config it was fetched for: a changed entry is
fetched afresh), so a restart fetches nothing, and fetched again on the entry's schedule (parcels
weekly, the rest monthly; `hourly` and `daily` exist); a failed fetch backs off 5 min doubling to 6 h.
The request names us: `User-Agent: sizeup/<version> (Port Chester FD dispatch; contact ...)`. The log
says each layer's size when fetched. Measured 2026-10-13: parcels 20,903 features, 11.9 MB (1.4 MB gzip);
buildings 42,352, 16.8 MB (2.6 MB); driveways 30,304, 12.9 MB (2.1 MB); parking 1,898, 2.4 MB; hydrants 7,042,
1.2 MB (0.08 MB); flood plains 747, 1.7 MB (0.4 MB); bus routes 41, 1.5 MB; the rest under 0.5 MB each; about
40 MB on disk in all.

**Only what changed** (#229). A scheduled look at a layer we hold reads its description (`<layer>?f=json`) first:

| how | when | what is downloaded |
|---|---|---|
| unchanged | the layer's `editingInfo` (`dataLastEditDate`, else `lastEditDate`) is the one recorded with our copy | nothing: the look is recorded (`checked`), `at` stays the data's fetch time |
| incremental | editor tracking: `editFieldsInfo.editDateField` (or a date field named like one, `last_edited_date` / `EditDate` ...) and object ids | the features edited since our copy's newest edit (less 36 h, for the service's time zone), paged, plus `returnIdsOnly` in our box for the deletions; merged by id, each tidied, marked `_ours` or left out (`drop_ours`) as in a full read. An id we can't account for (drift) or the service refusing the query: a full download instead; a network error keeps the old copy |
| full | no copy yet, no `editingInfo`, every 90 days for a layer read the other two ways (drift), or Refresh now | the whole layer, as before |

Surveyed 2026-11-03 (`?f=json` of each starter layer): none of the county's own MapServer layers has
`editingInfo` or `editFieldsInfo`, so they stay "full" on their schedule; the NYS DOH layers on ArcGIS Online
(nursing homes, adult care) have a `lastEditDate` (Sept 2020) and so are "unchanged" from the second look on.
A `returnCountOnly` / id-hash check was not added for the rest: ids and a count see a feature added or
removed, never a hydrant moved or a parcel's new owner, so they could never say "unchanged". Settings > Data
sources shows each layer's download time, its last look and what that did; the next one is due from the look.

**A new hub task starts with the layers** (#229): the cache files are kept in the S3 backups bucket and put
back right after the hub serves (`sizeup/cachesync.py`, [the hub's storage](#the-hubs-storage); the CAD first:
[Starting](#starting-the-cad-first-251)). A layer the hub has no data for yet says **loading** by its toggle in
the Layers box (the catalog's `loading`), and the page asks for the catalog every 5 s until it has it.

**The browser never talks to the county.** Everything comes from the hub, to anyone signed in (viewers
too; all GET), with an `ETag` (a 304 for `If-None-Match`) and gzip when the browser accepts it:

| | |
|---|---|
| `GET /api/cad/gis` | the catalog: `{configured, source, attribution, link, terms, rev, layers: [{key, label, group, kind, style, icon, sub, minzoom, fields, on, refresh, tiled, licence, page, asof, note, at, n, bytes, error, updated, rev, checked, how, loading}]}` (the pages poll it every 5 min; every 15 s while a layer is loading) |
| `GET /api/cad/gis/<key>` | the whole layer as GeoJSON (`Cache-Control: private, max-age=300`), one fetch for every map on the page |
| `GET /api/cad/gis/<key>?bbox=w,s,e,n` | only the features touching the box (`max-age=60`): how a **tiled** layer is served. The parcels and the planimetrics are too big to send whole (21 k parcels, 42 k buildings in our area), so the page asks for its viewport, padded, from the layer's minimum zoom, and again only when the map leaves that box; a box over 0.25° a side is refused |

**Adding a dataset is one config entry** (`[[gis.layers]]`, no code): its key, label and group, the
layer's REST URL (`.../MapServer/<n>` or `.../FeatureServer/<n>`), the fields to show (the first is the
title), a style (colors as design tokens: `--info`, `--warn`, `--err`, `--ok`, `--dim`, `--text-2`, or
hex; `fill`, `width`, `radius`, `dash`, a `label` field and `labelzoom`, a `height` field with
`height_scale` for 3D), an `icon` for a point layer (a mark from `static/icons.svg`: `hydrant`, `fire-station`,
`police`, `hospital`, `nursing-home`, `school`, `worship`, `ambulance`, `train`, `bus`, `petroleum`, `tank`; none: a
dot; `size` in the style scales it), a `sub` line for the click box, `minzoom`, `refresh`, `tiled` for a big one, `simplify_m`, a `bbox` or `where`,
`on`, and its `licence`, `page`, `asof` and `note`. An entry with a starter key changes only what it
sets; `enabled = false` drops one. `config.example.toml` has a worked example. The config refuses a
plain-http URL, an unknown key, a bad zoom or refresh.

**Fire districts as "ours".** The hub keeps the fire-district polygons, so `gis.district_at(lat, lon)`
answers which district a point is in (`{FIRENAME, FIREID, _ours}`); a follow-up issue wires it into the
page / event "ours" checks and the geocoder's town threshold. Note the county's 2011 boundaries put Rye
Brook inside the Port Chester FD district.

```toml
[gis]                            # sizeup/gis.py; leave out: the starter set
enabled = true
bbox = [-73.80, 40.92, -73.56, 41.10]
[[gis.layers]]
key = "hydrants"
on = true                        # one line changes one thing
```

### Hydrants: the department's data over the county layer (#799)

`sizeup/cad/hydrants.py`. The county layer has hydrant points and numbers only (as of 2015). The department's own
data is an overlay in the hub's CAD database (the `hydrants` table, replicated by Litestream with the rest of the
CAD; never in the repo): status (in service, out of service, restricted, dry) with reason and dates, flow and the
pressures, the NFPA 291 class (taken from the flow at 20 psi residual, or set by hand), thread, outlets, main, owner,
body colour, the water company's asset id, location, inspection date, notes, a nudged point, hydrants the county
lacks, and county hydrants removed from the maps.

- **The key.** The county layer has no hydrant id (its fields: OBJECTID, DISTRICT, MUNCIPALIT, HYD_NUMBER, FIRENAME),
  and numbers repeat within a district, so a county hydrant is `c<OBJECTID>`. The overlay also keeps an anchor (the
  district, number and point when it was first edited). If the county ever renumbers its ids, each overlay is bound
  again by that anchor (the same district and number within 150 m, or the same point within 3 m). If no hydrant
  matches, the overlay is kept and flagged "missing from county". Hub hydrants are `h<n>`.
- **Served as the layer.** `Gis.overlays["hydrants"]` applies the overlay when the layer is served. The cached county
  file is unchanged, and a failed merge serves the county's layer as it is. The rev and ETag include the overlay's
  write generation, so every page fetches the layer again after an edit (the state push carries
  `hydrants.gen`).
- **Who.** Admins edit (WRITES). Everyone signed in sees the marks, the card and a call's nearest hydrants. The
  list and the CSV are for admins (ADMIN_READS). Every change is in the Settings audit log (section `hydrants`,
  key: the hydrant's key). That log is also the hydrant's history in its card. Hydrant data is no secret:
  anyone signed in can read the cards and that log.
- **CSV.** The export has every overlay column, keyed by `key`. An import changes only the columns the file has
  (an empty cell clears that field) and shows a preview first. If any row is in error, nothing is applied.

### Notifications: sub-type and hydrants out of service

`sizeup/cad/notif.py`, `static/notif.js`. A Notification gets a sub-type (Settings > Lists > Notification sub-types:
Hydrants OOS, Hydrants back in service, Road closure, Water main, Other), shown after its type as an Airport event
shows its alert ("Notification / Fire · Hydrants OOS"). It comes from the admins' rules or is set by hand on the event.

- **Rules.** Settings > Lists > Notification rules (admins, audited as Lists; settings section `notif_rules`). Each rule
  is a regular expression over the notification's remarks, feed comments and notes, the sub-type it sets, and whether
  the hydrant numbers it names are out of service or back in service. None ship in the repo: the department's
  comment formats are entered there (a Test box shows what a text gives). The hub reads the comments the station's
  adapter already sends; the adapter needs no change.
- **Numbers to hydrants.** Each number is matched to the hydrant list (the number shown, the county number or the asset
  id, leading zeros aside). One near the call: Mark OOS, or Link when it is already out of service. Only elsewhere: the
  distance and where, and a person confirms. Not listed: an admin can add it. Admins apply (as every hydrant edit), and
  it is audited as one; auto-apply per rule is off by default and never takes a number found elsewhere.
- **Held open.** A linked hydrant keeps its notification open: the county's in service and an Until never close it,
  and a person's Close asks first. Back in service (the event, the hydrant's card, a CSV, or a later "back in service"
  notification) releases it; once all are back the notification asks to be closed, or closes (`auto_close`).

## Metro-North trains (the MTA)

> "Metro-North New Haven Line runs through Port Chester and Rye (stations, grade crossings, catenary).
> Show approaching trains for calls on or near the tracks." (GitHub #131)

**What it shows.** A *Trains* group in every map's Layers box (off by default; in the viewer's or the
event's layer set like the rest): the New Haven Line from Mount Vernon East to Stamford (about 31 km, New
Rochelle to Greenwich either side of Rye and Port Chester, so a train shows ten to twenty minutes before it
gets here; `[trains] bbox`), its stations, and every train on it now **drawn as a train** (#151): a cab with
its windscreen and the body behind, lying flat along the line the way it is going, its number and (from
zoom 13) where it is headed beside it, the two directions' labels on opposite sides. **Filled** when the
MTA reports where it is, **hollow** when the position is our estimate. Every train is drawn the same
length: the feed doesn't say how many cars a train has (see *What the feed gives* below); should it, that
many cars are drawn. The heading is the line's own over about a train's length there. A click
on a train: line and destination, direction (*Toward New York* / *Toward New Haven*), next stop and time,
track, delay, status, reported or estimated (*Stale · hh:mm:ss* up top in the warning colour on an old feed); on a
station or the line: the catenary on one line, *⚡ 12.5 kV catenary + 3rd rail · treat as live*, with the full note
(*12.5 kV AC catenary + third rail at stations. Treat all wires as live until Metro-North confirms de-energized and
grounded.*) on hover and in the ⓘ (#375; the same hazard as the county *Railroads* layer, whose drawing of the tracks
stays where it is in *County GIS*). A click on a train also **follows** it (`mapfollow.js`, as aircraft and our
rigs): centred at street zoom and kept centred as it glides, a chip at the foot (*Following 9901 · NH west · 67 mph
· 3 s ago*, ✕); any pan of the viewer's (a mouse or one-finger drag, the arrow keys, a sideways trackpad swipe),
Recenter or ✕ lets go, a zoom keeps it. The box stays live while open: each new fix's speed, lateness, next stop and
track, the place line (the milepost where the train is drawn now: with #374's poles, the pole and GIS milepost at the
drawn position, else TrainTime's milepost carried along with it), the fix's age, the subtitle and the ⓘ, once a
second. A GPS fix over 20 s old: the train is drawn a little faded; over 30 s old: hollow, and the box and chip say
*Predicted · N s ago*.

**Trains approaching.** Under an open event's map, for an event within **150 m of the tracks or a
station** (measured against the line's GTFS shape and the stations): the next trains each way in the next
**15 minutes**, at most three a direction, at the nearest station (within 150 m) or else the event's own
point on the tracks (*"on the tracks 820 m east of Rye station"*): minutes away, *stops* (with its track)
or *passes, no stop*, the time, the delay. Asked again every 30 s while the event is open and the page is
visible; hidden for any other event. The tracks are the reference whatever is there (a crossing, a bridge,
an embankment), so the panel doesn't depend on a list of crossings.

### Source and terms

| | |
|---|---|
| Realtime | GTFS-realtime for Metro-North: <https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/mnr%2Fgtfs-mnr> (protobuf, about 150 KB; trip updates **and** vehicle positions, plus the MTA railroad extension's track and status per stop) |
| Static | GTFS for Metro-North: <https://rrgtfsfeeds.s3.amazonaws.com/gtfsmnr.zip> (about 4 MB, updated about weekly) |
| Developer page | <https://www.mta.info/developers> (checked 2026-10-14) |
| Terms | <https://www.mta.info/developers/terms-and-conditions> (updated 2024-03-13) |
| Key | **none** (2026-10-14: the developer page says the subway, LIRR and Metro-North realtime feeds need no key; bus feeds still do) |

The terms, and how we keep them: the data is free; we **keep it on our own server and serve our users
from it** (the hub fetches; the browsers only ever ask the hub, never the MTA's server); we don't alter it
(we select from it, and what we work out ourselves is labelled *estimated*); we don't say or imply the MTA
licenses or endorses us and show no MTA logo (the source is named as text: *MTA Metro-North Railroad*);
where the data may lag more than a minute we must say it may not be real time: the layer and the panel say
*"Times from the MTA; may not be real time"* with the feed's own time. Provided as is; the MTA may end
access at any time (the layer then says why: the fetch error).

### What the feed gives (decoded 2026-10-14)

A vehicle position (30 of 310 entities in the live feed that afternoon) carries the trip id, latitude and
longitude, the time, the vehicle's id and label (the train number), and for a few the current status
(*incoming at* / *stopped at* / *in transit to*) and the stop. **No bearing, no speed, no odometer, no
occupancy, and no consist** (`multi_carriage_details`): nothing says how many cars a train has, and the
static GTFS has no length either (`trips.txt`: route, service, trip, headsign, train number, direction,
shape, wheelchair access, peak / off-peak). A trip update carries every remaining stop's predicted arrival
and departure and the MTA railroad extension's track and status; no stop sequence. So the map's heading is
the line's, and every train one length; `cars` is read from `multi_carriage_details` only if the MTA ever
sends it.

### Real and estimated

* **Real (from the MTA):** a train's position when the feed has one (about 17 of 120 New Haven Line trains
  in the recorded feed: those running), its predicted arrival and departure at the stations it stops at
  (the schedule plus the delay), the delay, track and status (*On-Time*, *Arriving*, *Departed*, *Late*).
* **Estimated (ours):** a train's position when the feed has none we accept, on its run from the stop it
  left to the next (`profile_s`: away from the stop at its departure, up to speed, braking into the next at
  its predicted arrival; an express cruises past the stations it doesn't stop at), and only once the feed
  says it left (the stop's *Departed*, or the vehicle *in transit* to the next): until then it stands at the
  stop. A train the feed doesn't follow at all (no vehicle, no status) runs on its predicted times. And the
  time a train passes a point it doesn't stop at (an express through Port Chester, or any train at an
  event's point between stations), by the line's
  run times: from the static schedule, how long a train that doesn't stop takes between each pair of
  neighbouring stations (the locals' median run less what a stop costs, about a minute, measured from the
  expresses), so an express's time between its stops is shared out the way the line runs (Park Avenue and
  the Bronx slow, Connecticut fast). When the MTA reports the train's position between those stations, the
  passing time is worked out from there. A stop marked *Departed*, or a reported position already beyond
  the point, means the train has passed.

### Positions: what the feed really gives, and what we do with it

Decoded 2026-10-14 (the fixtures in `tests/fixtures/mta/`, and 40 minutes of live reads):

* **Quantized:** a vehicle position is not a GPS track. It snaps to fixed reporting points on the line, about
  1 to 1.6 km apart (3.3 km at most), the same points both ways; about 75 between Grand Central and New
  Haven seen in 40 minutes.
* **No age:** the vehicle's timestamp is always the header's, and the MTA rebuilds the feed about every 12 s
  (no ETag or Last-Modified), so how old a position is the feed never says. We stamp each one ourselves:
  `fix_at`, the feed time it first appeared (unchanged while it stays; `fix_age_unknown` when it was already
  there at our first read).
* **Bogus fixes:** a point by Stamford (41.047958, -73.539017) given for trains really at Rye or Port
  Chester (a 12 to 14 km jump and back), a point 3.2 km off the line by Mount Vernon West (40.941681,
  -73.835236, on the Harlem Line), and steps back of 0.5 to 1 km. Each read, each position is judged
  (`Tracker`): refused when more than 300 m off the line, outside the stretch between the stop the train
  last left and the one it is going to (the vehicle's stop id, else the trip's statuses) by more than
  500 m, more than 100 m backwards, or faster than 45 m/s once one reporting point's spacing (3.5 km) is
  allowed for. A refused position is never drawn: the train stays at its last good fix (3 minutes at most;
  then it is estimated), counted (`rejected`, `rejected_why`) and logged now and then. The vehicle's
  current status (STOPPED_AT, INCOMING_AT, IN_TRANSIT_TO) and stop id are read too.
* **Reporting points learned:** every good fix that appeared while we watched teaches us a point (fixes
  within 25 m along the line are one); seen twice, it is known. Kept in `trains/points.json` under the state
  dir, seeded from `data/mnr_reporting_points.json` (`tools/learn_trains_points.py` over recorded reads).
  `hold_s`, how far the page may carry a train on past its last fix: the next known point ahead (within
  3 km), never past the next stop it stops at; no point known, 1.5 km on, still not past the stop
  (`hold_kind`: reporting_point, stop, fallback). The page also stops 120 s after the fix
  (`predict_until`), and freezes the trains when the feed is a minute old (`stale`).
* **Each direction on its own track:** `data/mnr_tracks.json` (`tools/fetch_train_tracks.py`; OpenStreetMap,
  ODbL): the New Haven Line's outer tracks through our area, sampled along the MTA's line. The MTA's own
  track numbers at our stations say inbound trains stop on track 3 (the north side) and outbound on 4 (the
  south), so each train is drawn on its direction's track at its distance along the line (`s`), never two
  directions on one centre line. A train is drawn once (a reported one over an estimate of it).

### How the trains layer works

`sizeup/trains.py` (`Trains`), on the hub (or all-in-one; never a station):

* **The static feed weekly** (and at start when there is no cache): only `routes`, `trips`, `shapes`,
  `stops` and `stop_times` are read; the New Haven Line's longest shape is the line (Grand Central to New
  Haven, simplified to 3 m), every station within 300 m of it is on it (its distance along the line), and
  the run times are built from the stop times. What we keep is cached in `trains/static.json` under the
  state dir, so a restart fetches nothing.
* **The realtime feed only while someone looks:** a page with the Trains layer on (it asks the hub every
  5 s) or an event panel near the tracks keeps it coming every 5 s (`[trains] rt_every_s`, 5 to 300) for
  two minutes after the last ask; otherwise nothing is fetched. About 170 KB a read; a read whose header
  time hasn't moved changes nothing. A first ask with nothing fresh waits up to 5 s for the fetch it wakes.
* Protobuf: a small reader for the few GTFS-realtime fields used (no protobuf dependency). Trains are known
  by their number (the MTA's realtime trip ids don't match the static feed's).
* Backoff: realtime 10 s doubling to a minute (the page's poll too), static 5 min doubling to 6 h; a 401 / 403 waits 30 min and
  says a key may now be needed; a 429 5 min. Every request carries the shared User-Agent (sizeup and a
  contact).

| | |
|---|---|
| `GET /api/cad/trains[?have=static_at]` | `{configured, note, source, label, link, terms, disclaimer, at (the feed's time), fetched (= fetched_at), age, stale, every_s, error, rejected, rejected_why, points (known reporting points), points_seen, profile {accel, decel, vmax, predict_s, stale_s}, static_at, line, stations, lanes {outbound, inbound: [[lon, lat, s]...]}, trains: [{id, train, line, headsign, dir, dir_label, d, lat, lon, bearing, estimated, mode (reported \| estimated \| stopped), s, fix_at, fix_age_unknown, vehicle_status, vehicle_stop_id, next {stop_id, name, s, arr, dep, status, track}, prev_s, hold_s, hold_kind, predict_until, segment {from, to, s0, s1, t_dep, t_arr, accel, decel, vmax}, lag_s, next_stop, next_time, track, delay_s, status[, cars]}], catenary, bbox}`; with `have` the static_at the page already holds: no `line`, `stations` or `lanes` (`static_same: true`). Positions to 5 decimals (about 1 m), on the train's own track. A poll is then only the trains: a few KB every 5 s while the layer is on (the first, with the line and lanes, about 30 KB). Not on the event stream: nothing is pushed |
| `GET /api/cad/trains/near?lat=&lon=` | `{near: false}` (more than 150 m from the tracks and any station), or `{near: true, ref: {kind: station \| track, name, station, m, lat, lon[, station_m, side]}, window_min, inbound, outbound, dir_labels}`; each train `{train, headsign, line, eta, min, stops, estimated, delay_s, track, status, reported}` |

**Setup:** nothing: on by default, no key. `[trains] enabled = false` turns it off (the box says so). Should
the MTA require a key again (the layer's note then says *"the MTA refused the request ... a key may be
needed now"*):

1. Register at <https://api.mta.info/> and copy the key.
2. Into SSM: `aws ssm put-parameter --name /sizeup-hub/mta-key --type SecureString --value '<the key>'`.
3. Add it to the hub's task definition secrets (`deploy/aws/taskdef.json`):
   `{"name":"SIZEUP_MTA_KEY","valueFrom":"arn:aws:ssm:us-east-1:<account>:parameter/sizeup-hub/mta-key"}`,
   and redeploy. It is sent as the `x-api-key` header.

```toml
[trains]                         # sizeup/trains.py; leave out: on, the MTA's feeds
enabled = true
bbox = [-73.845, 40.900, -73.530, 41.060]   # the stretch of line the map shows (Mount Vernon East to Stamford)
# rt_url, gtfs_url: "" = the MTA's; key: env SIZEUP_MTA_KEY (the hub: SSM /sizeup-hub/mta-key)
```

Tests: `tests/test_trains.py` on fixtures recorded 2026-10-14 11:33 EDT (`tests/fixtures/mta/`, trimmed
by `tools/record_trains_fixtures.py`; run it to re-record).

### MTA TrainTime: GPS, cars, load, milepost, track (#362)

> "MTA's public train map (radar.mta.info, no login) uses the TrainTime backend ... keyless, takes the header
> `Accept-Version: 3.0`, allows CORS from any origin, and is undocumented." (GitHub #362)

**Undocumented API: it may change or go away without notice.** sizeup treats it as a bonus on top of
GTFS-realtime, never as the source the layer depends on (`sizeup/traintime.py`).

| Endpoint (`https://backend-unified.mylirr.org`, header `Accept-Version: 3.0`) | Use |
|---|---|
| `/locations?geometry=TRACK_TURF&railroad=MNR` | **The poll.** Every live Metro-North train (85), no polylines, with `details.turf` (measured 2026-11-09: 29,190 bytes gzip on the wire, 330,976 unpacked). `geometry=NONE` drops `turf` and saves ~1 KB; `geometry=TRACK` (or none given) adds each train's route polyline (~1 MB gzip, 5.5 MB); `railroad=BOTH` adds the LIRR. |
| `/locations?geometry=TRACK&railroad=MNR` | Route lines: `details.polyline`, Google encoded polyline at **precision 6**, the train's whole route. Daily, or at most hourly while a train in our area runs a route we have no line for; clipped to the area and cached (`trains/traintime_routes.json`). |
| `/countdown/<code>?include_passed=false&hours=1.0` | A station's next hour (code = the GTFS `stop_code`: `2PC` Port Chester, `2RY` Rye). Only while that station's box is open on a page (the page asks every 30 s; the hub reads it when asked and older than 30 s). |
| `/health` | `{<feed>: {healthy, age}}`. Not read: an answer in the known shape is the health that matters. |

What a train record gives (checked against a capture of radar.mta.info and three single requests, 2026-11-09):
`location` (lat / lon, `timestamp`, `source` GPS / SIGNAL / OPER / SCHED / WMDS, `speed` in **mph**, `heading` in
degrees true, where **0.0 also means "not given"**), `consist` (fleet, `actual_len` / `sched_len`, occupancy,
per car: number, type, `loading` EMPTY / MANY_SEATS / FEW_SEATS / SRO / NO_DATA, `passengers`), `status` (`otp` in
seconds, **negative = late**; held; canceled), `details.stops` (code, scheduled and actual times, `stop_status`,
`sign_track` / `t2s_track`, `posted`), `details.turf.location_mp` (miles along **the train's own route** from
its first stop: a railroad milepost only for a train from Grand Central eastbound, or `length - location_mp`
westbound to it) and `alerts` (with `branches`, e.g. `NH`). Speed units: 2,900 consecutive GPS pairs in the
capture, reported speed / (distance / time) = 2.236 (mph is 2.237, km/h 3.6).

**How it is used.** Adaptive, like the aircraft layer: **every 5 s** (`[trains] traintime_every_s`, 5 to 60)
while a page has the Trains layer on, or an emergency incident (active or pending, created or changed in the
last 2 h) is within 1 km of the line (our stretch has no grade crossings); **every 30 s** while someone looks
otherwise (the GTFS-realtime feed's rule: a page asked within 2 min); **not at all** with nobody looking and no
such incident. Fast polling is only with the small answer (TRACK_TURF, ~30 KB on the wire): should the poll ever
come back over 2 MB unpacked (the polylines back in it), it drops to every 30 s and the Data sources row says why. Back-off and a 429 override the rate. One request at a time on its own thread
(polls, route lines and countdowns alike, and a manual Refresh now), the User-Agent
`Port Chester Fire Department - sizeup emergency situational awareness application (github.com/actualsecurity/sizeup)`.
Each read is pushed at once: the CAD state stream carries `trains_rev`, and a page with the layer on fetches
the trains when it moves.

**Along the track, never jumping.** A GPS fix is projected onto the line (cross-track error dropped; the train is
drawn on its own direction's track at that distance, so never off it) and filtered along it
(`trains.along_filter`: an alpha-beta filter on distance against the fix's own time, the feed's speed blended
in): never backwards (a miss behind holds the train), a smooth speed. Under about 1 mph it is stopped and stays
put through GPS jitter; the first stopped fix after it moved is taken as where it stopped (forward only), and the
same GPS position again with a newer time counts as stopped whatever speed it says (a SIGNAL location, a fixed point,
does not: #379). Each speed reading is checked against the distance moved along the track between two GPS fixes over
their own times (`trains.speed_check`): a reading that disagrees with that and with the last reading, or changes
faster than any train can (1.5 m/s²), is set aside until a second reading agrees (#379: one bad reading is no stop);
a fall in speed is braked on only when it is steep (1 mph/s) and the distance moved agrees, or two readings fall in a
row (±1 mph of reading noise is not braking). The filter also sends its acceleration (`a`), the speed's basis
(`v_basis`: the box's hover says *45 mph (GPS 44 · moved 45)*) and what the consist can do (`dyn`, `trains.consist`:
per fleet, M8 / M7 / diesel push-pull, from published figures or, where none are published, assumed, with sources
in the code; an EMU's limits don't depend on its length, a diesel's do). The page runs a fix on at its speed, with
no slowing on age alone (#390: slowing from 8 s of age made a steady 45 mph train go quick, slow, hollow and quick
again), and slows only on evidence: a confirmed fall in speed (braked at that rate to a stop, which becomes its
limit), its next scheduled stop (braked into it at an ordinary stop's 0.8 m/s²), or no news (a fix over 20 s old,
past the oldest a fix normally is when read, eased to a stop at the consist's service brake). A fix over 20 s old
is drawn a little faded; over 30 s, hollow (*Predicted · N s ago*). Smoothness comes first. The drawn train keeps a
speed of its own that closes on the prediction: the train's speed plus the gap over 6 s, within ±15 % of its speed
(+0.5 m/s) for gaps under 30 m and a little more beyond, never faster than the consist can speed up or brake, its
change eased (1.5 m/s³), so a new fix's error is absorbed over a few seconds with no surge. A correction no such
change of pace can make is glided: as an aircraft eases onto a new fix, but on a quintic from where and how fast the
train is drawn to rest on the fix (no jump, no step in speed, no jolt at either end), as slow as it must be: never
faster than the train + 25 % + 2 m/s going on (acceleration at most 1.5 m/s², 3 to 20 s), nor 25 m/s going back
(at most 3 m/s², up to 26 s: about 330 m, every no-evidence stop at 20-60 mph); faintly ringed meanwhile. One that
would take longer (in practice over about 330 m back, or over 400 m on), or is over 600 m, is faded out where the
train is drawn and in at the fix (0.8 s) instead. Any catch-up is held to the same 1.25× + 2 m/s (and the consist's vmax). A train drawn past where a fix says
it stopped (or will stop) is braked hard to rest (up to 4 m/s², eased in), then glided back (the user: "I'm fine
with an overshoot if we keep it smooth"); a fix more than 400 m ahead (a GTFS-realtime report too: under that, the
band closes it, 150 m in about 35 s, 300 m in about 65 s) or the first real fix of a train drawn on our estimate is
glided (or faded) on to. A new fix mid-glide that moves the target is taken into the glide as a smooth shift, never
re-planned, so a glide never ends in a fade or a hitch. An ease for want of
news is no data: the drawn train follows it to rest without a nudge back. Measured with synthetic fixes at the real
cadence (a fix every 3 to 12 s, 3 to 16 s old when read, ±10 m GPS noise): a steady 45 mph train is drawn at 39-51
mph (coefficient of variation 0.03-0.06, the same with ±1 mph of speed noise; #378's: 0-110 mph, 0.45-0.69, hollow
6-12 % of the time), never hollow, never faster than 1.12× the train. The trade-off: a stop with no sign before the
feed goes quiet is drawn on until its fix is 20 s old, then eased (20/30/45/60 mph: about 150-330 m past), then
glided back; a brake seen in the next fix overshoots by what the train was drawn ahead when that fix came plus the
hard stop (see #392 for the numbers), then glides back gently or fades (`Motion.rail` / `railFollow`; `tests/test_train_live.py` holds it to the measured shape). A fix no newer than the last one changes
nothing. The distance along the line comes from the projection, not `turf.location_mp`: the projection
is in the same geometry the train is drawn on, while turf counts along each train's own route (see above) and
would have to be calibrated to it. The milepost shown is turf's when the train's route starts (eastbound) or
ends (westbound) at Grand Central; otherwise, for a train drawn at TrainTime's position, the distance along our
line from Grand Central in miles; else none. A TrainTime position replaces GTFS-realtime's only when it is at
least as new and under 40 s old. Each train is shown stale by its own freshest source, so a stale GTFS-realtime
feed doesn't freeze trains TrainTime still reports.
Kept: Metro-North's New Haven Line (`branch_id` NH) and any other Metro-North train inside the map's area.
Merged into the GTFS-realtime trains by **train number and run date**: the position (GPS or SIGNAL, under
2 min old) replaces the GTFS one (judged like any fix, but it teaches no reporting points), and the train
gains its cars (actual / scheduled, fleet), occupancy and per-car load and passengers, speed, heading,
milepost, next stop and its track (posted or planned), OTP, held / cancelled; the branch's alerts go with
the layer. A train TrainTime has and GTFS-realtime hasn't is drawn from TrainTime alone when its position
is good: Amtrak's trains on the New Haven Line (TrainTime's branch `AM`; never in Metro-North's GTFS-realtime), whose
box says *Amtrak*, not *Metro-North*, and whose next stop and its limit are TrainTime's own.

**SIGNAL locations.** TrainTime's `SIGNAL` location (Amtrak's trains, or a Metro-North train whose GPS is out) is
where Metro-North's signal system has the train: the block it entered, timed when it entered it, unchanged until it
enters the next one 1 to 3 km on (a minute or more; minutes at a red signal). It is taken as it is, not filtered (the
GPS filter drew it halfway between two signals); the same signal again is the train still in that block (its time
stays when it got there); a jump to the next block is expected (a block, 3.5 km, plus 100 mph over the time since is
allowed; further, or back, is refused). Its speed is the feed's when it gives one, else the mean over the block it
just ran (*~45 mph* on the box, *between its last two signals* on hover), else none: then it is held at the signal,
*At signal · 42 s ago*, unpredicted. With a speed it is carried on at that speed with no "no news" ease, to the end
of its block (as long as the block it just ran, plus 10 s of its travel for the next fix's lateness; 1.5 km before a
block is known), never past its next stop, and not braked for the block's end: the next signal's fix normally comes as
it gets there, and is closed smoothly, never snapped back. Held at a red signal, it is drawn on through the block's end
by about that slack and a hard stop, then glided back. After 3 min with no new signal it is drawn dimmed, *At signal ·
4 min ago* (not the feed's *Stale*). A train TrainTime alone has keeps its signal location 10 min from when it first
had that signal (however often TrainTime re-stamps it; a GPS location: 40 s, as before), so it no longer drops off the
map 40 s after each signal. A Metro-North train reporting SIGNAL takes the same path while its TrainTime position is
used (under 40 s old and as new as GTFS-realtime's), which is rare. #589's GPS rules are unchanged; signal fixes add
nothing to the prediction residuals. The train's box: one data line (e.g. *NH west · 6 cars (M8) · 11 min late · MP 23.0 · next Rye trk
3*), then *Predicted · 52 mph · 3 s ago* (or *Reported*, *Stopped*), the cars as load bars (each car on hover),
source and time in the footer; its route is drawn thin and dashed while the box is open (TrainTime's line is a few
metres off the rails: a route, not a track; the tracks themselves are #371). Port Chester's and Rye's boxes list their next departures.

**Validation and fallback.** Each record is checked field by field; one missing a required field (train
number, run date, railroad, lat / lon / timestamp, direction) or with the wrong type is dropped, and an odd
optional value is ignored. An answer that isn't a list of records, or in which more than half the records
fail, is a **change of shape** and counts as a bad poll, like an HTTP error or a timeout. The last good read
stays merged for up to 90 s; after **3 bad polls in a row** (`FALLBACK_AFTER`) the layer is GTFS-realtime
alone, exactly as before #362, until a poll reads again. Settings > Data sources (*Metro-North GPS, cars,
load (MTA TrainTime)*: the reason as its error) and Settings > Station > Health (*Feeds*: ok / fallback and why)
show it. A failure backs off (20 s doubling to 10 min; a 429 5 min; 401 / 403 30 min).

```toml
[trains]
traintime = true                 # false: GTFS-realtime only
traintime_url = ""               # "" = https://backend-unified.mylirr.org; a test server's address
traintime_every_s = 5            # the fast rate (layer on, or an emergency near the line), 5 to 60 s; else 30 s while viewed
```

Tests: `tests/test_traintime.py` on a **synthetic** fixture with the API's shape
(`tests/fixtures/mta/traintime-locations.json`: made-up train and car numbers placed on the recorded line):
parse, validation, the merge, fallback, a change of shape, back-off, route lines and departures. No test
reaches the MTA (`tests/conftest.py`).

### Numbered tracks, catenary poles, mileposts (#371)

> "Snap each train to its numbered track ... Show the track in the popup ('Trk 2') ... catenary structure (pole)
> numbers and mileposts ... An incident near the tracks shows the nearest pole and milepost: useful for telling
> Metro-North where crews are." (GitHub #371)

`sizeup/railassets.py`. **Source:** Metro-North's own GIS, a public ArcGIS Online feature service of the MTA's
(`ROWAccessPoints/FeatureServer`, no key): layer 6 *MNR Railroad Track* (`TrkName` 1..4 on the main line here),
7 *Catenary Bridge* (`CB_ID`, e.g. `CB-249`), 2 *Milepost* (`LineCode` NHV or NHL: both asked for) and 3
*Tenth Milepost*. Coverage checked 2026-11-09,
Rye station to just past Greenwich: 4 main tracks, 149 catenary structures (CB-185..CB-317), 8 whole and 65
tenth mileposts; over the layer's area 9 numbered tracks, 453 structures, 224 mileposts. OpenStreetMap has the
four tracks (`railway:track_ref`) but **no catenary numbers** and mileposts only every few miles, so it isn't
used. Fetched **monthly** by the Data sources registry (*Metro-North tracks, poles, mileposts (MTA GIS)*), one
layer at a time, an envelope query for the area only (the tracks thinned server-side to ~10 cm, so they are
straight or smoothly curved at street zoom: ~480 KB read in all, ~130 KB kept), kept in `trains/rail_assets.json`
and S3. A copy thinned otherwise (the first one, at 0.5 m) is used but due again.

**Track:** each track is measured along the static feed's line (its `s`), so the motion code keeps one
distance and only the drawing changes. Each feature (and each part of one) is its own run, broken where it
leaves the line: nothing is drawn across a gap. A train's track is the one said for the stop it last left or
the one it is going to, whichever is nearer, and only within 1.5 km of that stop: TrainTime's posted track
(`sign_track`) over its planned one (`t2s_track`) over GTFS-realtime's. The hub remembers it per train
(by number, forgotten an hour after it was last drawn, so a merge flipping between TrainTime and GTFS-realtime
doesn't move it) and changes it only on better stop-track evidence: for the same stop an equal or better word
(the same track from a weaker source keeps the stronger one), for another stop only one ahead of the old one in
the direction of travel. Between stations it is held, up to 4 km from the stop that said it (beyond, an express
may have crossed over). Nothing says: the direction's outer track (4 outbound, 3 inbound), only so the train
lies on a drawn track; not known. An express (#451: a station lies between the stop it left and its next, which it
skips; with no stop left, its next stop lies beyond the nearest station ahead) is drawn on the direction's inner track instead (2 outbound, 1 inbound; 3, 1, 2, 4 north to south), not known
either; its next stop's posted track is never taken for its own (it may cross over before it). No GPS guess: the tracks are 4 m apart, closer than a phone-grade fix can
tell. A track we have no line for (Stamford's 5) is ignored. The box: *Trk 2 · near pole 249 · MP 25.3* within
1.5 km of the stop that said it (who said it, for which stop, on hover); *Trk 2?* held ("Track: last said for
<stop>"); *track not known* on the default ("Track not known; drawn on outer track 3", or "express track 1"
for an express). The next stop's track reads with the stop, *next Rye (trk 2)*, never as the train's (#451). A held or default train is
drawn with a dashed stripe down its body (faded is for a stale feed only). No GIS milepost where it is drawn:
the train's own (TrainTime's, or the line's).

**Smooth tracks (#374):** a run keeps the service's own point order (turned to run up the line, its `s` held
where it steps back). Sorted by `s`, it zig-zagged wherever the static line's kinks put nearby points' `s` out of
order. The service's few digitising slips (hairpins doubling back 3-9 m, 1 cm steps at right angles) are dropped
(a vertex turning more than 45°), and the page gets the tracks to 1 cm (at 1 m, tracks 4 m apart wobble). From
zoom 15 the basemap's own rail line (OpenStreetMap's, drawn dashed between our tracks) is masked out of a
corridor around them (`within`, on the style's `rail` layer while the trains layer is on); it stays elsewhere
and zoomed out.

**Poles and mileposts:** the nearest structure along the line (within 150 m), and the milepost read off the
two either side (straight between; a milepost out of order along the line is left out). A train's box, and
the event's *Trains approaching* panel for an incident within 150 m of the line, say them (a train's at the
point it is drawn now: the layer sends each pole's and milepost's `s`). *Poles · mileposts* is a layer in the
Trains group of the Layers box (`railref`; off until a viewer turns it on, then kept per viewer like every
layer, and per event on an event's map), drawn from `GET /api/cad/trains/railref`. Each structure is drawn as
Metro-North's TrainTime draws it: a thin light line square to the tracks (their bearing there, from the
numbered tracks within 30 m), across all of them and 3 m past the outer ones (no track near: 9 m each side,
square to the line), with its number on a yellow tag just past its east end (a milepost's label reads to the
west of its post, and the posts stand by the tracks' middle, mostly within 30 m of a structure); from zoom 16. A
tag outranks a milepost's label; a tag that would overlap another tag is left out. Whole mileposts from 12,
tenths from 15.

A 429 or a refusal (401 / 403) rests 30 min (Data sources says *resting*); other failures back off 5 min
doubling to 6 h; the copy we had stays.

Tests: `tests/test_rail_assets.py`, all synthetic geometry (four parallel tracks, a portal every 100 m, a
milepost every tenth, also laid along the recorded static feed's line); no Metro-North features in the repo.

## More P25 systems: MTA MRRS (#408, #409)

A second trunked system beside the county's: Metro-25 / MTA MRRS, for Port Chester / Rye / Rye Brook PD, their EMS
talkgroup, Metro-North and MTA PD. Its traffic is **pre-alert and safety context only**: its Main switch is Our calls only (never the county's Main), never on our
incident by a rule, never an incident source.

### The system (as listed, community-maintained)

| | |
|---|---|
| System | Metro-25 / MTA MRRS, P25 Phase II (TDMA), 700 MHz, system IDs 26D and 26E, WACN 91FE8 |
| Site | Zone 3 Simulcast (southern Westchester), RFSS 81, site 81, NAC 051 |
| Frequencies | 769.90625, 770.18125, 770.46875, 770.71875, 772.48125, 773.03125, 773.68125 MHz. Which are control channels is not confirmed (769.90625 was the last one reported): trunk-recorder tries the list |
| Span | ~3.8 MHz: two 2.4 MHz RTL-SDRs (jobs `MRRS 770` and `MRRS 773`, centers 770.521875 and 772.721875 MHz), or one wider SDR |
| Voice heard | 771.13, 771.23, ~771.78, 772.03, 772.48, 772.97, 773.22 MHz (measured; not listed). Covered too, see below |

All of it is data, in `deploy/trunk-recorder/systems/mrrs/`: `config.json` (trunk-recorder's config plus a `"sizeup"`
block with the label, one job name per source and the site facts) and `talkgroups.csv`. Another system is another
directory. Adding a talkgroup is one line.

**Hardware**: two more RTL-SDRs and a 700 MHz antenna. The site is simulcast, so `modulation: qpsk` (CQPSK/LSM) as on
the county system, and Phase II (TDMA). Reception of this site is marginal at the station: a 700/800 MHz antenna on
its own feed (no shared UHF splitting) put the control channel about +20 dB over the floor at gain 40 and decoded
reliably; the shared antenna through splitters gave about +12 dB and did not decode. An LNA near the 700 MHz cell
bands may make it worse. Some traffic is carried over LTE and is never on RF. Try the reception first (#410).

**Tuning**: trunk-recorder records a channel on the first source (in `config.json` order) whose window takes it in,
center ± (rate/2 − 50 kHz) at 2.4 MS/s. The two centers are chosen so every listed and heard frequency lands on a
source at least 150 kHz in from that dongle's edge (the RTL-SDR roll-off) and over 25 kHz from its center (the DC
spike); the one 100 kHz band where source 0 hands over (771.57–771.67 MHz) sits in the gap between 771.23 and 771.78.
`tests/test_p25_systems.py` checks it. The job names keep their old "770" / "773" (claims and assignments on the
station carry them).

### How it runs

- Each system has its own trunk-recorder process, working directory, log and capture directory
  (`captures/p25-<name>`). On the station it is a second supervisor inside `sizeup-trunk-recorder`
  (`trunkrecd.py SystemSupervisor`), told through `state/p25_recorder.<name>.json`. The county's trunk-recorder is
  never restarted for another system's sake.
- **Settings > Radios** gives a dongle one of the system's jobs (one per source). The system runs on the sources that
  have a dongle, with the control channels those cover; with none, nothing runs. These jobs are never auto-assigned,
  so MRRS is off until a person gives it dongles.
- The shared dongle claims hold: each dongle is claimed under its job, a dongle another app holds is never taken, and
  then nothing of that system starts.
- Its calls come in through their own ingest: only the talkgroups in its file. `recordUnknown` is off.

### Tiers

A talkgroup of another system has a tier, not Record / Main / Transcribe (`sizeup/tiers.py`):

| Tier | Kept | Speech-to-text | STT class |
|---|---|---|---|
| `alert` | audio + text | yes; may raise a pre-alert (#411) | context: under every class of ours, shed after 10 min |
| `text` | audio + text | yes | low: shed when whisper is behind |
| `record` | audio | no | none |
| `off` | nothing | no | none |
| `activity` | when it was active, which radios | never (encrypted) | none |

- The default is the file's `Tier` column. With none, a talkgroup is `record` (no STT cost) and an encrypted one is
  `activity`. Settings > Radios > Channels changes it per talkgroup.
- Settings > Radios > Channels shows it as the same switches as every other talkgroup: Record, Transcribe, Alerts
  (`alert`), Main (another system's: never, shown disabled). A switch is written as the tier it makes
  (`tiers.from_switches`): Alerts on turns on Transcribe and Record, Record off turns the others off. The page's Record
  on is `record` only (it sends `{"record": true, "transcribe": false}`), so one tap never turns on Transcribe or
  Alerts. `record` alone (the API, a whole section's switch) is the file's tier if that records, else `record`. An
  encrypted talkgroup has only "Activity only" (`activity` / `off`). `POST /api/talkgroup` takes `transcribe` /
  `alerts` instead of `tier` (both in one request: 400, "send tier or switches, not both"), and the state's talkgroup
  rows carry `transcribe` and `alerts` beside `tier`. The county's talkgroups keep Record / Main / Transcribe; their
  `alerts` is null (the switch has no knob, disabled): their pre-alerts are the intel packs' (scoped by service and
  source), not a per-talkgroup choice.
- An encrypted talkgroup is only ever `activity` or `off`. Nothing of it is recorded or decoded. Its key-ups are
  counted per minute with the radio IDs (`radio_activity`), from the control channel's grants.
- Neither tier is ever ahead of the pages, Fire/EMS 15, the firegrounds, the airband, a Main talkgroup or a
  person's re-run. Fire traffic never queues behind police.
- A talkgroup granted on the system that is not in the file is counted as unknown (count, last heard), shown on
  Settings > Radios, so the file can grow from real traffic.

**Retention**: `[storage] tier_keep_days` (default `{ alert = 30, text = 0, record = 7 }`; 0 = the usual
`audio_keep_hours`). A clip on a CAD event, with an alarm or an emergency is a record as before. Settings > Radios
shows the expected storage, from the last 7 days of audio per tier.

**It never costs our own audio anything**
- Hub: a tier only keeps a clip past the usual hours. Context clips have their own budget
  (`[storage] context_audio_max_mb`, default 8000), and over the audio cap every context clip goes before any clip of
  ours (lowest tier, then oldest, first). The budget counts their bytes wherever kept, S3 included, so it is a
  runaway bound sized for `tier_keep_days`: 30 days of PD alert audio at 1-4 h a day is 1.7-7 GB (about $0.04-0.16
  a month in S3 Standard). It was 100 MB (about 1.7 h of audio) until radio-intel PR 3.
- Station outbox: context audio waits in a fifth of the outbox's audio limit and is dropped first, so a hub outage
  never costs a fire clip.
- Station disk: the janitor cleans each system's capture and temp directories, 200 MB at most per system.
- CPU: its trunk-recorder runs niced below the county's.
- Health: a context system down is shown in the panel only, never an alert or a push. Status rows carry no radio IDs.
- A system directory that can't be used (a bad file, a talkgroup number or a name of ours used again) is left out and
  logged. The rest starts.
- Version skew: a hub from before this is not sent another system's rows; a station from before this is not sent
  `p25:` channel keys.

### Who sees it

Another system's transcripts and audio are served only to a verified, signed-in person: the hub behind Cloudflare
Access. One predicate decides (`sourcekeys.may_see_context`), by the row's system, not its service word.

- The station's own page, an all-in-one install and a hub without Access serve none of it: no rows, text, ids or
  audio in `/api/state`, `/api/stream`, `/api/cad/state`, `/api/cad/comms`,
  `/api/cad/incident/<id>` (a row a person linked is left out) or `/api/audio/<id>.wav` (404).
- The station still records it and forwards it to the hub.
- Its words are never written to a log.

### Source keys (#415)

Talkgroup and radio IDs are only unique inside one system, so every source has a qualified key
(`sizeup/sourcekeys.py`):

| Key | Source |
|---|---|
| `p25:<system>:<tg>` | a talkgroup: `p25:westchester:307`, `p25:mrrs:9211` |
| `fm:<label>`, `air:<label>` | an analog channel, an airband channel |

- `tg:307` still means the county's talkgroup 307, and the county's settings stay saved under the old names, so a
  release from before this reads them back. Another system's are only ever written qualified
  (`talkgroups_systems.json`, the `p25:<system>:<tg>` channel keys).
- Every row of the radio log carries `source`, `system`, `group`, `service` (fire / police / ems / transit / air /
  other), `ours`, `dept`, `tier` and `safety`. Rows from before were given their source when the columns were added.
- Until every reader of a bare `talkgroup` number is qualified (the 60 Control feed, the alarm windows, the status
  hints, the health hints), a system that lists a talkgroup number already used here is left out when the config
  loads.
- Another system's radio IDs are never one of our rigs. The registry keeps them under that system's own key
  (`mrrs`: MRRS radio N is not county radio N), as heard rows (last heard, talkgroup, alias; never a unit). An admin
  names them in Settings > Radios > Radio IDs (system MRRS): a label per ID (an agency or role) or a range of IDs
  (lo-hi, never overlapping another; an ID's own label wins). A row's talker is that label, else the alias the system
  sent, else "unknown MRRS radio" (the raw ID stays in `radio_id`); the hub names its station's rows from its own
  registry (the row's `pairs`). The list's "likely agency" hint (the talkgroup's department, heard most) is never
  applied. Another system's radios in the registry, and their rows in the Settings audit log, are served only to a
  signed-in person, like its traffic. Its units
  never link a transmission to our incident by the unit, dispatcher or mention rule. A person's own link still does.

### Settings > Radios > Channels by system

`static/radio-controls.js`, `sizeup/talkgroups.py`, `sizeup/cloud/hub.py`.

The Channels tab lists **Analog FM** (FG1, FG2, South 2...), **Airband**, **County P25**, then each other P25 system
by its label (**MRRS P25**), each with its groups (the talkgroups file's `Tag`) under it.

| | |
|---|---|
| A talkgroup's switches | sent and kept by its source: `POST /api/talkgroup {source: "p25:mrrs:9211", ...}`. The county's are still saved under the bare number (`talkgroups.json`, `tg:307`), so switching back is safe. Another system's talkgroup has its **tier**, never Record / Main / Transcribe |
| A bare number | always the county's. One the county neither lists nor has heard, but another system lists, is refused (`App.set_talkgroup`). Sent as the county's source (`p25:westchester:<n>`), it is the county's whatever another system lists |
| Old orphans | a county choice saved under another system's number (the bug below) is dropped **once per station**, after it has loaded its history. Only a number the county neither lists nor has heard is dropped, and only when the county's talkgroups file gave rows. `talkgroups_migrated.json` is the marker and holds what was dropped. It is written first (temp file, then replaced); if it can't be written, nothing is dropped. One that can't be read is moved aside (`.corrupt-<time>`) and counts as done. Later starts never drop anything. Numbers can repeat across systems: config load refuses only a number the county lists |
| Record for several at once | (`channels` `set_many`) each talkgroup's Record is applied in turn and audited. If one is refused, the ones before it stay applied and audited, and the error names that key |
| A section's Record switch | the county's section only, never another system's section with the same name |
| The hub's rows | the station's `TalkgroupPrefs.state()`. The hub adds `tier_set` from each row's tier as they arrive |
| **Rename** (pencil, admins) | the channel's display name, up to 40 characters, blank for its own. Stored with the rail's names (`radio_folders`, `layout.names`, `POST /api/cad/settings/radio_folders {action: name, key, name}`), audited as Radios (`radio_folders/names/<key>`). A name set here shows on the rail and the other way round. Display only, like the rail's. The hover shows the real name and its TG number or frequency. Not on the station's own page |

The bug this fixed: the hub's rows had no `tier_set`, so the page showed MRRS "PD Dispatch" (TG 9211) with the
county's switches. Main sent `{"tg": 9211}`, which wrote a county talkgroup 9211 that doesn't exist. That showed up as
an "Unknown — TG 9211 · MAIN" card, and PD Dispatch stayed as it was. Tests: `tests/test_channels_by_system.py`.

### The Radio page's views and its change log (#415, #441, #484)

`sizeup/cad/comms.py` (`Cad.comms_query`, `Cad.comms_sources`), `static/radio-nav.js`, `static/radio-view.js`.

| | |
|---|---|
| `GET /api/cad/comms/sources?rev=` | the page's tree: `{live, sources: [{key, system, group, name, service, tier, ours, last, counts, emergency}]}` |
| `GET /api/cad/comms?view=ours\|police\|ems\|transit\|air\|all` (also `system`, `group`, `source`, `service`, `tier`, `dept`, `safety=1`, `mute`) | one page of one filter: `{rows, older, newer, next, cursor, reload}`. `before=` pages back by a keyset; `changed=<cursor>` returns only what changed since |

- **The change log** is the table `radio_changes` in `cad.sqlite`: one entry per transmission written, re-texted,
  linked or removed. It is written after the write's transaction has committed, as its own statement
  (`Store.after_commit`), never as part of it: a change-log failure never fails or delays the write. It waits at most
  200 ms for the write lock; broken, it is tried again after 60 s and every `changed=` answers `reload` meanwhile.
- **Bounds:** more than 400 transmissions changed since a cursor, or a cursor older than the 50,000 entries kept:
  `reload` (the page reads its view again).
- **Who sees what:** another system's rows only to a viewer who may see them ([Who sees it](#who-sees-it)); each
  reader's cursor only counts changes that reader may know of.
- Tests: `tests/test_comms_views.py`, `tests/test_comms_changes.py` (it walks every writer of the radio log and fails
  for one that leaves no entry), `tests/test_radio_nav.py`.

### Which emergency buttons are pushed

The owner, 2026-12-25: *"only push pcfd emergency button pushes to the phones or rigs related to our calls"*.
The rule decides **pushes only**. Every console and wall board shows, sounds, acknowledges and clears an alarm
as before; one not pushed says **No push: not ours** on its card, the reason in the hover.

**Proof before a heard mayday alarms** (#1664, `sizeup/cad/proof.py`). One alarm word in one model's text raises
nothing by itself; the button near, the word twice, a second transmission or a drill do at once. Else another speech
model reads the clip, 8 s at most from the text's arrival. It hears the word: raised. Only two bare texts keep it
quiet (an Intel entry; for a radio also a silent line on the console). Anything else raises, marked **not confirmed**;
with no answer, 60 Control saying the word beside only a time or an acknowledgement stays quiet. A check still
waiting when the hub is back after more than 30 minutes doesn't sound any more; it is shown as such a line.

| what each text may hold | a rig's or an unknown radio | 60 Control's console |
|---|---|---|
| the first | the word, a time that fits, closed filler; never the word alone | the word, and only a time, an acknowledgement, closed filler |
| the second | a time that fits, closed filler | the same, or a bare acknowledgement (not when the first is the word alone) |

"Every alarm" and "always pushed" below are about a mayday that was raised.

**Always pushed, as before:** an aircraft alarm, every alarm in drill mode, and a mayday heard on one of our own
analog channels (whoever said it).

**A heard mayday on a shared channel** (any alarm phrase on a county talkgroup or the paging channel). The owner,
2026-12-25, of another department's mayday on Fire/EMS 15 while we aren't on that call: *"for now it should
not"*. It is pushed when any of these is true, else not (the card says **No push: not ours**):

- the radio is ours (or a person named it in Settings with no unit);
- its unit or radio is on one of our open calls;
- the words name one of our units, our department or our towns (the same matcher as the dispatch feed: Port
  Chester and Rye Brook). For this check it also takes a bare "PC" anywhere, numbers said as words ("Engine sixty
  four"), the talker's alias and every transcript kept of the transmission;
- we have an open call (emergency or not, never a notice) that may be on that channel: any on the dispatch and airport
  talkgroups and on paging; on another talkgroup, one working there or whose channel isn't known. Not for another
  department's radio (below);
- another department's radio: an open call of ours has other departments on it, or is mutual aid.

The switch: Settings > App > Console > Alerts > Emergency alarms, **Shared-channel maydays: push only ours** (`shared_mayday_ours_only`,
on by default). Off: every heard mayday is pushed, as before. A mayday not pushed is pushed late, once, when a
call of ours opens, a unit of ours is put on it, the radio is named or a better transcript names us, an All clear
given in the meantime notwithstanding (the push says who gave it). With the button and words on one alarm, either rule pushes it.

**A button alone** (no alarm words heard) is pushed when:

| Its radio | Pushed when |
|---|---|
| on one of the department's units (apparatus, chiefs, and the other codes on the main board) | always |
| its unit or radio on an open call: assigned, in the feed's unit list, or a transmission of it linked (mutual aid and neighbours too) | always |
| a unit of a department an open call asked for as a whole (`242_FAST`, `266_Eng`, `DPT242`) | always |
| another department's unit, on no open call | never |
| a radio a person named in Settings with no unit, or whose alias names us ("PC-FD 12"): a member's own, perhaps | always |
| nothing names its unit, on our own analog channel (FG1, FG2, the PC repeater: any FM channel that isn't a paging or airband one; one taken off the Settings fire channels gives a notice, never pushed) | always |
| nothing names its unit, on a shared channel (every county talkgroup, the paging channel) | an open call operates on it: its operating channel, or one of its units heard there. On a fire channel (the alarm channels, paging, the county's fire talkgroups) where a call's channel isn't known: any open call (the dispatch and airport talkgroups: any open call) |

**Another department's radio** (button or mayday): every radio ID on the transmission has a talker alias that names
a unit or a department ("E88 P1", "77A2", a chief's number, "SAMPLETOWN FD"; a town name or its initials only with
FD, FIRE, DEPT, EMS, CHIEF, CAR or a unit number beside it, and not after an initial, rank or role, since towns are
surnames too; not empty, the ID, a filler such as
"Portable 1", a console's, or only a person's name, which may be one of ours), and none of them, nor a label a person
gave, is ours. Only P25. It is pushed when it is on an open call: as above, or its alias's unit code (portable
suffix aside) is on the call's county-feed unit list, its outside units or a unit put on it, or the alias's
department (county mutual aid plan) is working on the call. A mayday also when the words name us, or under the
rule above. Else the card's hover says **Another department's radio: <alias>**.
A mutual-aid **button** whose department isn't on the call is not pushed; only a mayday is.

**Any open call** (not a notice) is one with a transmission linked, a unit status or time, or a timeline line in the
6 hours before the alarm (or since); a call made that recently counts. With a unit of ours still assigned and not
cleared it counts until 24 hours after its last activity. If that can't be told it counts.

A call entered after the button counts too, while the button is young enough to push.
**In doubt it pushes**: any error or missing data in the decision (logged).

**Late:** one not pushed is looked at again every 5 s and on each new transcript (the CAD of record). A radio
named, a unit assigned, a call opened or moved onto its channel, or mayday words in its transcript push it once, up to 33
minutes after it ended or was last pressed again (`MAX_AGE_S` x `LATE_FILL_SLACK`); the push says how long after, and why. After an All
clear only mayday words still push a button.

**Acknowledged** and **All clear** pushes go only for an alarm whose alert was pushed, and **STILL OPEN** counts
only those, plus any heard mayday. Alarms from before this have no record and behave as before.

In the code: `Alarms.push_decision(id or row)` (`sizeup/cad/alarms.py`), a pure read giving
`PushDecision(push, reason, incident_id)`; `Alarms.on_push(alarm, decision)` is called once when an alarm's
alert becomes due, for another sender to hook. Columns `alarms.pushed` and `alarms.push_note` are ntfy's own
record.

### Emergencies that aren't ours (#514)

An emergency button on someone else's talkgroup is recorded, kept and alarmed as before
(Settings > App > Console > Alerts > Emergency alarms, `other`: notice, alarm or off); whether it is pushed:
[Which emergency buttons are pushed](#which-emergency-buttons-are-pushed). How loud it is **on screen** is a setting: Settings > Radios > Emergencies
(admins, audited as Radios; section `radio_emergencies`, key `prominent`).

| | |
|---|---|
| Prominent services (default) | `fire`, `ems`, `other` (Trunk Ops, Interop, Special Events, OEM: where a mutual-aid firefighter or an unmapped portable of ours could be) |
| A prominent one | a banner, a highlighted row, the full "Emergency (not ours)" chip, the CAD-wide notice strip and its toast |
| A quiet one (a known service not listed: police, transit, air) | a muted "EM" chip on its row only: no strip, no toast, no line for its window. Acknowledged and cleared from its row's menu on the Radio page |
| Never quiet | ours (our fire channels, our rigs, scene safety); a full alarm's window; a window one of our rigs keyed; a row or source whose service isn't known |

Presentation only. Tests: `tests/test_radio_emergency.py`.

### The rail's folders (#607)

> "the radio rail grouping, id like those to be editable by the user, so we can group them in specific ways? or edit
> the names of folders/etc? we can leave the initial, but the rest should be customizable. and order etc. and also the
> folders should be able to tab to show all or minimize"

`sizeup/cad/radiofolders.py`, `static/radio-nav.js`.

The rail's channel tree is headings and folders. **Default (the automatic grouping):** a heading per system (County,
another P25 system such as Metro, Analog, Airband), a folder per group under it (a talkgroup's `Tag` in its
trunk-recorder `talkgroups.csv`; `Analog` and `Airband` for the FM and airband channels), the channels in the hub's
order (ours first, then by name). A heading with one folder of its own name (Analog, Airband) is shown once.

| | |
|---|---|
| **Edit** (on the rail, admins) | rename, add (**+ Folder**), delete an empty folder, the **heading** over a folder (folders in a row with the same heading share it; blank: none), drag a folder or a channel by its ⠿ (desktop), or ▲ ▼ and **Move to** (touch, keyboard). **Reset**: the automatic grouping. Nothing changes until **Save**; **Cancel** drops the draft |
| Saved | for the whole department: settings section `radio_folders`, key `layout` (`POST /api/cad/settings/radio_folders {action: set, folders, base} \| {action: reset, base}`), audited as Radios (each folder's name and channel count, before and after), exported and imported with the rest. `base`: the rev the edit started from; someone else saved meanwhile: refused, nothing written. If only names changed meanwhile (the folders are the same), the rail merges them (its own name changes win) and saves once more |
| **Channel names** (Edit) | each channel's row is a text box: the name the rail shows for it (up to 40 characters; blank: its own). Shown on the rail's rows, the crumb, the emergency line and the channel chip of the rail's list; the real name with its talkgroup number or frequency (`mhz`, from the config's channels) in the hover. **Display only:** source keys, the radio log, recordings, the station's config, alarms, pre-alert / intel rules, exports and every match keep the real label and number. Reset restores them; saved, audited and version-checked with the folders; a name for a key that isn't a channel is dropped, one for a talkgroup not heard lately kept. Also set one at a time from Settings > Radios > Channels (`{action: name}`, [above](#settings--radios--channels-by-system)) |
| Stored | `{folders: [{id, name, section, items: [source keys]}], names?: {source key: name}}`. `id`: `d:<system>:<group>` (a default folder, renamed or moved) or `u:<random>` (made by an admin) |
| A channel in no folder | a talkgroup heard for the first time, one never placed: its default folder (`d:<system>:<group>`) if listed, else that folder made again after the last folder under its heading. **Nothing ever drops off the rail** |
| A key with no source now | kept, not shown (a talkgroup not heard lately comes back where it was); one that isn't a source key, or a channel listed twice: dropped (the first folder wins), not an error |
| Who sees it | everyone with the rail on. The folders come with the tree (`GET /api/cad/comms/sources`: `folders`, null for the default); a reader who may not see another system's traffic ([Who sees it](#who-sees-it)) gets none of its keys, and no folder that held only those. The state push carries their rev (`radio_folders`): every open rail asks for the tree again when an admin saves |
| **Fold** (every viewer) | a folder's head shows all / minimizes it; ⊟ / ⊞ minimizes / shows them all. Folded: its name, how many channels, the new calls, an emergency (as its channels show one) and a live dot (not for a muted channel). The channel on screen stays under its folded folder. Remembered per browser (`localStorage` `sizeup.cad.radio.nav`, `folds`), never on the hub |

Pinned (on top), mutes, the views, selection, Live (Our calls) and the emergency marks work as before, whatever the
folders. Tests: `tests/test_radio_folders.py` (the setting, and the rail in node), `tests/test_radio_nav.py`.

### A source's service, chosen by the admins

`sizeup/sourcekeys.py` (`set_service_overrides`, `overridden`), settings section `radio_services`
(`sizeup/cad/settings.py`), `Cad.retag_services` / `Comms.retag`, `static/radio-controls.js`, `static/radio-nav.js`.

A source's service (fire, police, EMS, transit, air, other) puts it in a view (Police, EMS, Transit, Air), the filters,
the emergency prominence and intel's scopes. Automatic: the talkgroups file's `Service` column, else the group's words
(`SERVICE_WORDS`); an FM channel is fire, an airband one air. An admin can choose it per source instead.

| | |
|---|---|
| Where | a small select beside the rename pencil in Settings > Radios > Channels (one at a time), and on each channel's row in the rail's Edit (sent with Save, before the folders). **Auto (Transit)** names what automatic gives. Admins only; never on the station's own page |
| Stored | settings section `radio_services`: `{qualified source key: service}` (`p25:<system>:<tg>`, `fm:<label>`, `air:<label>`; `tg:307` is kept as `p25:westchester:307`). The same number on two systems is two keys. `POST /api/cad/settings/radio_services {action: set, key, service} \| {action: set_many, services}`; `automatic` removes the choice. Audited as Radios (`radio_services/<key>`, old → new), exported and imported with the rest |
| Wins over | the file's column and the words, wherever a service is worked out: `Comms.record` (every row written), `App._row_source`, `App._call_system` (another system's rows, and so its speech-to-text profile), `TalkgroupPrefs.state()` (`service`, with `service_auto` beside it), `Cad.comms_sources` (`service`, `service_auto`; `services`: the choices this reader may know of) |
| The station | the hub's answer to `POST /api/station/state` carries `services`. The station tags its rows and picks its speech-to-text profile by them, keeps them in `hub_services.json` beside the outbox (a start while the hub is away tags as before), and from then on never takes its own CAD's. A hub before this sends none (kept as they were); a station before this ignores them, and the hub applies them to its rows anyway |
| Re-tag | a change (or an import) marks that source in `radio_retag_pending`, in the setting's own transaction. Off the request's thread, one source at a time, only on the CAD of record, its rows of the last 30 days (`RETAG_DAYS`) are re-tagged, 500 a transaction along `(start, rowid)`; then the mark is taken off and the count audited (`radio_services/<key>/retag`: `{service, rows, days}`). A start of the CAD of record (a restart, a task that took over) runs what is still marked; a fenced task leaves the marks. Back to automatic recomputes them (the station's row: the file's column, else the words). A talkgroup whose automatic service isn't known yet (no station has said what it lists: a hub just started) waits, marked and logged, until the station's talkgroups arrive. The Radio page's readers are told to ask afresh once (another system's: only those who may see it). Older rows keep their tag |
| On the wire | the station sends each row's `service_auto` (the file's) beside its `service` (with its choice, for its speech-to-text profile and its own page). The hub records the choice it has then over `service_auto`, so a row queued under a choice since put back to automatic is recorded automatic |
| Import | an export always has `radio_services` (`{}` with no choices): its choices replace these and re-tag what moved. Only a file from before them (no section) keeps the ones here |
| Waiting | a re-tag waiting for the station's talkgroups is listed in the tree's `retag_waiting`; the select's hover says "Re-tag waits for the station", and its Auto has no label until the service is known |
| Mute | a source of ours (county, analog, airband) set to Fire can't be muted on the rail (the existing rule for fire channels of ours); the hover says so |
| Who sees it | the choices come with the tree; another system's only for a reader who may see it. The state push carries their rev (`radio_services`): the rail and the Channels tab ask again when it moves |

Tests: `tests/test_service_override.py`.

## Aircraft near HPN (shortfinal's picture)

> "can we pull in the shortfinal components into this as additional layers? the way we implemented the data
> and airplane tracking in there was focused on PCFD so we should keep to that design here, and include both
> api data and specific SDR adsb with LNA if / when we get there, we might need to name an SDR specifically
> for that in the future as well, but not yet" (GitHub #155; builds on #88 and the Airport layer, #87)

**What it shows.** An *Aircraft* group in every map's Layers box (off by default; in the viewer's or the
event's set like the rest; **on by itself for an event at the airport**, like the Airport layer). It shows
what matters to Port Chester / Rye Brook and HPN, as shortfinal does, not a world flight tracker:

| Phase (shortfinal's rules) | Drawn | |
|---|---|---|
| **arriving** | green | on a published approach (FAA CIFP, incl. the curved RNAV (RNP) Z lineups over Port Chester), lined up on a runway end within 12 nm, or inbound, descending, slow and low enough to land here (the altitude-for-distance gate that tells HPN arrivals from LGA arrivals passing over); an arrival turning or climbing close in stays an arrival (vectors, the pattern, a go-around) |
| **departing** | blue | close in, low and climbing away, or seen on our ground / departing and still climbing out (15 min, under 18,000 ft, inside the radius) |
| **ground** | grey | on the surface within 2 nm of HPN |
| **low** | amber | below 6,000 ft MSL inside 15 nm: LGA arrivals over Port Chester, helicopters, light aircraft |
| emergency | red, first | squawk 7500 / 7600 / 7700 or the aircraft's own emergency status, whatever it is doing |
| overflight, other airports' ground traffic | not drawn | |

Each aircraft is drawn as shortfinal draws it: a jet, light-aircraft or helicopter silhouette (by the feed's
emitter category) turned to its track and sized by phase (an emergency largest and red, over the other aircraft), the callsign with the approach or departure and the
altitude, speed and type beneath it on a dark chip, and **a short trail for every aircraft drawn** (its real
fixes over the last 90 s: a point every 60 m or 15 s, as shortfinal's track store keeps them; shortfinal shows 10
minutes) while the layer is on. They stay beneath the apparatus, stations and events.

**Motion** (`static/glide.js` with `static/motion.js`'s predictor, shortfinal's `web/static/app.js` `positionNow`;
#179): between fixes the mark moves on along its track at its ground speed, bent round its turn (the hub's `tr`:
the feed's `track_rate`, else the change of track between its last two fixes, clamped to a standard-rate 3 °/s),
from the time the fix was true, never more than 10 s past it, not on the ground or under 30 kt. A new fix moves
that estimate, not the mark: the mark is drawn on from where it was, **slower while it is ahead of the estimate
(down to half its speed, never backwards) and faster while it is behind (up to half as fast again)**, drifting
across onto the track, closing the miss over about 3 s. Only a real reason jumps: a miss over 0.3 nm or 4 s of
its travel (whichever is less: a re-acquired target or a bad fix, which would still be being worked off at the
next fix), a heading off by more than 45°, a new aircraft, or going stale / fresh. It is redrawn on animation
frames while something moves on a visible map: as often as the fastest mark moves ¾ px at that map's zoom, at
most 20 times a second, at least 4. **A position older than 15 s is not moved on**: it is drawn hollow where it
really was, fading until the hub drops it 60 s after its last position. No age is printed on the map; the click
says when a position is stale, and when the mark is drawn at an estimate between reports. **The trail** is the
hub's reported fixes joined to the mark where it is drawn, every frame (no gap; the newest fixes wait while the
mark is still catching up to them), smoothed by Chaikin's corner cutting (corners rounded, the curve always
inside them, never overshooting a reported fix), with the marks in one source so the two move together. The hub
stamps each answer when the feeds answered, not before it asked them (stamped before, a slow answer made every
position look older and the page drew each aircraft too far on, then pulled it back).
A click: what it is (the feed's ICAO
type designator; the FAA registry's make and model, marked so; the airline from FAA JO 7340.2), what it is
doing (the approach, the distance to go; the ETA as distance / speed, labelled an estimate; never from a
stale position), altitude, vertical rate, speed, squawk, registration, and how it was located (ADS-B, MLAT
or TIS-B). It stays live while open (#375, `mapfollow.js` `LiveInfo`, shared with the trains): each new fix, the
distance from where the mark is glided now, and the fix's age in the foot (*adsb.lol · 2 s ago*), once a second,
only the lines that changed swapped. The box lists emergencies first, then HPN's movements (arriving, departing, on the ground: a click
opens one), how many are low in the area, the source and its licence and the feed's time; "No new aircraft
data since ..." when the hub stops answering.

### Feeds and their terms

The user, 2026-10-14 (#161): *"adsb.lol as primary or adsb.fi whichever gives the most data, and then keep that
data, but poll between the two as needed if one loses or is rate limited, this is personal non commercial use, we
are not charging for this"*, and *"primary local SDR on ADSB, secondary the above sources"*. So:

* **Every feed's latest answer is kept and combined** (`combine()`): the union by ICAO address, one record per
  aircraft with **the freshest position** any feed has, except that **our receiver's position wins for any
  aircraft it has a position for no older than 10 s** (#235: "unless we lose the plane"), while it is healthy (an
  answer within 10 s). A field only one feed has (callsign, type) is kept. Each aircraft says which feed its
  position came from: *our receiver*, *adsb.lol* or *adsb.fi*.
* **The primary API** is the first *clean* one in a stable preference order: **adsb.fi, then adsb.lol**
  (`[aircraft] prefer = [...]` changes it, `[aircraft] primary` pins one first; the order of `feeds` no longer
  decides, leaving a feed out of `feeds` turns it off, and a `prefer` entry not in `feeds` is ignored with one log
  line). Clean: not resting, its read not stuck, no failure in
  the last 10 min, and a good answer since its last failure. While someone has the layer on: **the primary every
  5 s, the other every 10 s, our receiver every 2 s** (adsb.fi's public limit is 1 request a second; adsb.lol
  limits by load and was fine at 5 s in shortfinal; at most 18 requests a minute to the two together). Nobody
  looking: the emergency watch, **the primary every 15 s** (and the receiver), and **the other every 60 s**, a
  probe so that a feed that recovered is proven back and a replacement is known to answer.
* **Failover:** a feed that errors, times out, trickles past its whole-read deadline or answers 429 **rests** —
  its `Retry-After` when it sends one (capped at 1 h; adsb.lol's 429 sent none in our tests), else 5 s doubling to
  5 min (a 429 at least 10 s) — and the next API in the order becomes the primary and is read at once (unless its
  last answer is fresher than 5 s). **One provider is never asked twice within 1 s**, whatever the schedule.
  **Hysteresis:** the feed that failed takes the primary back only once it has answered again and 10 min have gone
  by without a failure, so one that fails now and then never takes it back and forth. With none clean (both failing
  now and then: a network wobble), the primary stays where it is through a short rest (its first failure in a row,
  back within 5 s) and moves only when it is stuck or rests longer. Log: a line per change
  (`primary adsb.lol (was adsb.fi: rate limited …)`, `primary adsb.fi (was adsb.lol: steady again)`), at most one
  every 5 min, with how many more changes since.
* **No source answering** — every API feed tried and failed (resting, stuck, or no good answer since its last
  failure) and our receiver silent: one log line (`no source answering (…each one's reason…)`), one row first in
  Settings > Station > Health (*Aircraft: no source answering*, red; the reasons on hover; *idle* instead while
  nothing is read: the map closed and alarms off), the box says
  *"no feed answering"*, and the aircraft on the map go stale (hollow, with their age). The emergency watch keeps
  trying each feed as its rest ends; the first to answer carries the map and the watch, and one line says so
  (`adsb.lol answering again after 50 s with no source`). A feed not tried yet (the next one after a primary that
  just failed) is not "down": it is read next.
* **Our receiver stale or down:** the two APIs carry everything, as above.

| Feed | Terms (checked 2026-10-14) | Use |
|---|---|---|
| **adsb.lol** `api.adsb.lol/v2/point/<lat>/<lon>/<nm>` | keyless; the data under the **ODbL 1.0** (use, operational too, with attribution; share-alike only if we published a derived database) | **on.** Credited in the map corner and the box. It rate-limits per address, and shortfinal on the same machine polls it too |
| **adsb.fi** `opendata.adsb.fi/api/v3/lat/<lat>/lon/<lon>/dist/<nm>` | "personal, non-commercial use only", cite adsb.fi; 1 request a second | **on: the user's decision, 2026-10-14, that this is personal, non-commercial use (the department charges nothing for it).** Credited in the map corner and the box |
| OpenSky Network | non-profit research / education, internal evaluation, "government purposes"; live operational use needs a written agreement; its credits are far too few for a 5 s refresh | **not used** (user, 2026-10-14: it adds nothing over adsb.lol, adsb.fi and our receiver) |
| FAA Releasable Aircraft Database `registry.faa.gov/database/ReleasableAircraft.zip` | public domain (US government) | types by ICAO address for US aircraft: weekly once someone has looked (~70 MB), kept in SQLite (`aircraft/faa_registry.sqlite` in the state dir). Only the N-number, make, model, year, kind and engines are kept: **never the owner's name or address** |
| FAA JO 7340.2 airline designators | public domain | `data/airport/airlines.csv` (shortfinal's `tools/fetch_airlines.py`) |
| **our receiver** | ours | below: first, when there is one |

### Our own receiver on the station (#235)

> "in a bit ill plug in another SDR for ADSB too, this one we will have to be specific about and cant auto assign
> because itll have a filter LNA in line ... i want us to default to pull from live ADSB unless we lose the plane and
> ADSB.lol or another source still has the plane, and also pull the plane details from adsb.lol ... and associating
> it to the plane that we are location tracking from the raw local adsb... also squawk codes for emergencies should
> give us a prealert with details" (user, GitHub #235)

**The dongle.** One RTL-SDR, behind a 1090 MHz filter and an LNA, chosen **by its exact USB serial only**
(`[aircraft.receiver] sdr` in the station's config, or Settings > Radios: an admin, with a confirm; that choice is
kept in `state/adsb_receiver.json` and wins). An all-digit serial is refused (readsb and the rtl tools read it as
an index: give it a name first, `rtl_eeprom -d <index> -s adsb1090`). Named, it is **never one of sizeup's radios**:
not shown as a radio row, never given a job by auto-assign or by a button, its running job stopped when it is named.
Released, it stays Off, set by a person, so auto-assign never gives it a job by itself either (it still has the
filter on it). Settings > Radios shows it as **ADS-B receiver (reserved)** with its decoder's state.

**The decoder** (`sizeup/radio/adsbd.py`, `sizeup-adsb.service`; deploy/station/README.md "ADS-B receiver"):
**readsb** (wiedehopf v3.16.21, pinned to its commit and built by install-linux.sh against the rtl-sdr-blog
librtlsdr, like trunk-recorder) on that dongle and no other: `--device <its index>` (looked up by its serial before
every start; readsb would also match a serial by prefix), `--gain auto` unless `gain` says otherwise (an LNA makes a
fixed high gain overload: shortfinal's bench), `--enable-biastee` only with `bias_tee = true` (power up the coax for
an LNA that takes it; **off by default**), aircraft.json every second to `/run/sizeup-adsb/json` (tmpfs), no network
ports. With no dongle named it runs nothing and touches no dongle. It holds the dongle's claim in
`~/.local/state/rtl-claims` while readsb runs; **if shortfinal holds it, nothing starts**: the status says who has
it, and it is tried again every few seconds. A readsb that exits is restarted (2 s doubling to 30 s), one that stops
writing or whose dongle stops sending samples at once, one that decodes nothing for 2 minutes says *no signal* (check
the antenna, the filter, the LNA, the bias-tee) and is restarted on a slow schedule. It is its own service: an update
restarts it only when its supervisor, readsb or its unit changed. Readsb vs dump1090-fa: readsb is what shortfinal
runs (the lessons came with it), has auto gain and the bias-tee switch built in, the same aircraft.json, and builds
from one pinned source tree here; dump1090-fa is packaged for FlightAware's own repository.

**Station health** reports it (the hub's Settings > Station > Health, "ADS-B receiver (station)"): the dongle, the
decoder's state, messages a second, aircraft (with a position), the last message, gain and bias-tee, and how the
forwarding to the hub is doing. *ADS-B receiver down* is a warning after 2 minutes; a dongle shortfinal holds is
shown, not alerted (a handover).

**Forwarding to the hub** (`sizeup/cloud/aircraftlink.py`, `POST /api/station/aircraft` with the station token;
`sizeup/aircraft.py` `StationFeed` on the hub). The station reads aircraft.json every second and sends what
changed, gzipped: per aircraft its ICAO address, position (5 decimals), altitude, ground speed, track, vertical
rate, squawk, emergency, callsign, the position's and the last message's age, signal, emitter category. Only what
the map and the emergency watch can use (a position within 22.5 nm of HPN, below 20,000 ft or on the ground), at
most 300, nearest first; an unchanged aircraft goes again only every 5 s; gone ones once. **Every 1 s while someone
has the map open or an emergency is on, every 5 s otherwise** (the hub's answer says which); an emergency squawk
goes at once. **About 55 bytes an aircraft gzipped** (the recorded 10: 550 bytes a post, plus the request's
headers): 1 to 1.6 KB/s for 10 to 20 moving aircraft while someone looks, a fifth of that otherwise. **Hub
offline: nothing queues** (live data; never the outbox): the post is dropped, the next try backs off (1 s doubling
to 30 s) and the first one through is a full list. Never in any state push (#146).

**The merge.** On the hub the forwarded aircraft are the **receiver** feed, first (#169's rules): **our position
for any aircraft our receiver has a position for no older than 10 s**; older (we lost it: out of range, behind the
hills, the dongle unplugged) the freshest position any feed has, so adsb.lol / adsb.fi take over that one aircraft
and our receiver keeps the rest. No word from the station for 10 s: the APIs carry everything. The API feeds keep
their rates while the map is open or the watch runs (5 s / 10 s, the watch's 15 s), receiver or not, so they have
the plane when we lose it; the station feed is in memory (read every 1 to 2 s, free). A station forwarding to the
hub no longer reads adsb.lol for the watch at all (the hub does). The click says where the position came from
(its foot: *Our receiver* / *adsb.lol* / *adsb.fi* and the time; how, behind its "i") and the box shows the station's
receiver and its forwarding.

**Details by ICAO address.** readsb's records carry no registration, type or owner. The API feeds' records do
(adsb.lol / adsb.fi `r`, `t`, `desc`, `ownOp`, `year`): the hub keeps them by ICAO address for 6 hours, so a plane
only our receiver hears (or hears first) gets its registration and type from them ("Type and registration from
adsb.lol, matched by its ICAO address"), with the FAA registry's make and model as before. **Operator:** the airline
its callsign names (FAA JO 7340.2); else the feeds' owner / operator **only when the FAA registry lists the
registrant as a corporation, an LLC, a government or a non-citizen corporation** (the registry's *type of
registrant*, kept now; never its name), so a private person's name is never shown (#161's rule). Routes: adsb.lol's
point answers carry none, and the adsb.im route lookup stays out (#161: community data with unclear terms).

**All-in-one** (no hub): `[aircraft.receiver] enabled = true` with the dongle named reads the decoder's file itself;
`json_1090` / `json_978` still read any other decoder's aircraft.json (a path or an http(s) URL), merged by ICAO
address.

### How the aircraft layer works

`sizeup/aircraft.py` (`AircraftLayer`), on the hub (or all-in-one; never a station):

* **While someone looks.** The page asks `GET /api/cad/aircraft` every 2 s while a map has the layer on and
  the page is visible; each ask keeps the feeds at their full rates for 60 s. Otherwise only the emergency watch
  reads (below). A first ask with nothing fresh waits up to 5 s for the read it wakes. The feeds themselves are
  still read at their own rates (the primary API every 5 s, the secondary every 10 s, our receiver every 2 s): the
  2 s ask only shortens the wait for a read already made (a 304 between).
* **Never in the state push** (#146 kept the idle stream tiny). Each answer carries an ETag from its body:
  an unchanged answer is a 304. The recorded traffic (6 aircraft drawn) is 3.1 KB, 1.1 KB gzipped (positions
  to 5 decimals; trails to 4, for every aircraft drawn, the last 90 s, at most 30 points, thinned keeping the
  newest).
* Ported from shortfinal (branch `plan`): `classify()` and its memory, `Procedures.match()` on the CIFP
  paths already in `data/airport/khpn_procedures.geojson`, the track store's glitch filter (a jump faster
  than max(300 kt, 2 x speed + 100 kt) is held back until it repeats three times) and fade / drop by the
  feed's own clock. Left in shortfinal: ATC audio and speech-to-text, callsign attribution, adsb.im routes,
  the window view, recording / replay, the readsb supervisor.

### Emergency squawks: the alarm and the push

User, 2026-10-14 (#161): *"yes they should"* (raise sizeup's alarm and send a push). A **squawk 7500 / 7600 /
7700**, or the aircraft's **own emergency status** (minimum fuel, no radio, medical ...), **within 15 nm of HPN
below 18,000 ft** (or on the ground), from a message no older than 15 s, raises **the emergency alarm**
(`sizeup/cad/alarms.py`, #128: every console and wall board, the alarm sound, acknowledged by a dispatcher)
and **its push** to the alerts topic (`[alerts] ntfy_topic`, else `status_topic`) when one is set (never Tapout's pre-alert topics: refused in the protected set, checked in config, Settings and before every send; no topic: the alarm only). It works while nobody looks at the map:
the emergency watch reads the primary feed every 15 s (`[aircraft] alarms = false` turns it off).

* **One alarm per aircraft per emergency.** Still squawking: the same alarm. Not seen in emergency for a
  minute: it **ends** — acknowledged as *"ADS-B: squawk ended (now 1200)"* (or *"no longer reported"*), with an
  *Ended* push; a flicker inside the minute changes nothing. The same aircraft and emergency again within 30
  minutes raises nothing new. At most 6 aircraft alarms an hour (more are logged).
* **Drill mode** (Settings > App > Console > Alerts > Emergency alarms) marks it like any other alarm: *DRILL* on the screens, *"DRILL:"*
  and *"not a real emergency"* in the push, priority 3.
* With exactly one open **Airport** event, the alarm joins it (its chronology).
* **What it says** (the push; the alarm card shows the same line), always marked as public data (here with the
  FAA registry loaded, which adds the make and model):

  ```
  AIRCRAFT EMERGENCY: SQUAWK 7700 (EMERGENCY) · N47DQ (SR22) on ADS-B (public data)
  14:38:30 · N47DQ, SR22, Cirrus Design Corp SR22 · squawk 7700 (emergency) · 900 ft, descending 500 ft/min ·
  1.9 nm SE of HPN · arriving HPN on the ILS 34, 1.4 nm to go · via adsb.lol. From public ADS-B data, not an
  official notification.
  ```

  Priority 5 (an alarm), tags airplane + rotating_light; *Ended: ...* priority 3; *Acknowledged: ...* when a
  dispatcher acknowledges it.

### The airport pre-alert (#235, in #233's model)

The same emergency also raises **an airport pre-alert** with source `"adsb"`, in #233's model
(`sizeup/cad/airport_alerts.py`, `static/airport-alerts.js`): the same queue card as HPN ATC's, at the top of the
60 Control column on the console and above the feed on the wall board, beside the alarm, not instead of it.
`AircraftPreAlerts` (the same module) turns the watch's event into one.

* **One item per emergency**, its subject `<ICAO address>:<code>`. These all bring back the same item, never a second:
  * a flicker;
  * the end, then the same emergency again within 30 minutes (`reopen_s`);
  * a hub restart while it still squawks.
* **Its alarm.** The card says whether the alarm is still open or who acknowledged it, so one event shows once.
  It isn't pushed, because the alarm already was.
* **#169's limits and drill mode.** It is raised only with an alarm (6 an hour; it isn't counted against ATC's
  `max_per_hour`), and drill mode marks it *DRILL*.
* **While it lasts and after.** Its details are updated in place every 15 s (`update()`). When the emergency ends,
  the item ends (`end()`: *"ADS-B: squawk ended (now 1200)"*).
* **Airport events.** With one Airport event open it is on that event, still open. An Airport event made while it is
  open takes it too (`match()`); ATC's are left to Accept.
* **What a dispatcher does**, as with ATC's: **Accept** makes a pending Airport event whose remarks carry the details;
  **Dismiss** says it is nothing.
* **Export.** Every pre-alert, ATC's and ADS-B's, is in `GET /api/cad/export/airport-alerts.csv` (90 days).

What it says:

| | |
|---|---|
| title | AIRCRAFT EMERGENCY · N47DQ · squawk 7700 (emergency) |
| Aircraft | the callsign (registration) · the type designator, the FAA registry's make and model |
| Operator | the airline its callsign names, or a company's / government's from the feeds; never a person's name |
| Emergency | squawk 7500 (hijack) / 7600 (radio failure) / 7700 (emergency), or the aircraft's own status |
| Altitude | 900 ft, descending 500 ft/min, 80 kt |
| Position | 1.9 nm SE of HPN · 0.6 nm from the runway 34 end |
| Phase | arriving HPN on the ILS 34, 1.4 nm to go (sizeup's reading of its track) |
| Source | our receiver on the station, or adsb.lol / adsb.fi (public data); where the details came from |
| Time | the data's time (and its position's) · the ICAO address |

**What #235 added to #233's model** (all optional, off by default, so ATC's pre-alerts are as before):
* `AirportAlert` fields:
  * `lines`: labelled details;
  * `alarm_id`;
  * `drill`;
  * `reopen_s`: the same subject, even an ended one, is the same item;
  * `join_event`;
  * `limit=False`: the source limits itself;
  * `push=False`, which `raise_alert` now honours.
* Methods: `update(source, subject, ...)`, `end(source, subject, why)`, `match(inc)` and `csv()`.
* The card shows `lines`, the alarm's state and DRILL.

| | |
|---|---|
| `GET /api/cad/aircraft` | `{configured, note, feed: the primary {key, label, link, licence, terms, credit}, feeds: [{key, label, credit, terms, role: receiver \| primary \| secondary, n, fresh, ok, at, shown, resting, healthy}], credit, at (the newest feed's time), fetched, error, stale_s, drop_s, airport, registry: {at, n, error, credit}, receiver: null \| {enabled, sdr, name, present, held_by, bands, note; on the hub: station, decoder, forwarding}, aircraft: [{hex, cs, flight, reg, reg_src, type, model, model_src, kind, cat, airline, op, op_src, det, year, lat, lon, alt, gs, trk, tr, vr, sq, emerg, phase, rwy, appr, dist, eta, age, pos, band, src, trail}], counts}` |
| `POST /api/station/aircraft` | the station's receiver (station token, gzip): `{v, epoch, seq, full, ac: [[hex, lat, lon, alt, gs, trk, vr, squawk, emergency, flight, seen_pos, seen, rssi, category, pos, band, track_rate]], gone, rx?}` -> `{ok, full, every}` |
| `POST /api/adsb-receiver` | `{sdr, confirm: true}`: admins name (or, `""`, release) the station's ADS-B dongle; the hub sends it to the station |

```toml
[aircraft]                       # sizeup/aircraft.py; leave out: on, adsb.lol + adsb.fi, 15 nm, the alarm on
feeds = ["adsblol", "adsbfi"]    # combined; "receiver" (when enabled) always first
alarms = true                    # a 7500 / 7600 / 7700 squawk near HPN raises the alarm (and the push)
radius_nm = 15
ceiling_ft = 6000
registry = true

[aircraft.receiver]              # the station's ADS-B dongle (#235): named, the decoder runs on it and only on it
sdr = ""                         # its exact serial, never all digits; or name it in Settings > Radios
gain = "auto"                    # readsb --gain: auto, or dB
bias_tee = false                 # true only for an LNA powered up the coax
enabled = false                  # all-in-one: this process's map reads the receiver itself
json_1090 = ""                   # default with a dongle named: the decoder's /run/sizeup-adsb/json/aircraft.json
json_978 = ""                    # dump978-fa aircraft.json
```

Tests: `tests/test_aircraft.py` on adsb.lol answers recorded 2026-10-14 14:38 EDT, adsb.lol and adsb.fi answers
recorded together at 15:44 EDT, and the FAA registry of
2026-10-13 trimmed to those aircraft, owner columns blanked (`tests/fixtures/aircraft/`,
`tools/record_aircraft_fixtures.py`); the receiver fixtures are derived (readsb) or hand-built (dump978)
until there is a receiver to record. `tests/test_adsb_receiver.py`: the decoder (a fake readsb, a list of dongles,
a tmp claims folder), the reserved dongle, the forwarding (deltas, the cap, offline drops, its cost), the hub's
merge, details by ICAO address, the pre-alert beside the alarm, station health, the station's config update.

## Vessels (AIS)

Ships and boats on western Long Island Sound (#402): **docs/vessels.md** (sources, setup, the API, the limits of
AIS). In short, the hub reads aisstream.io (key: SSM `/sizeup-hub/aisstream-key` → `SIZEUP_AISSTREAM_KEY`; none:
off) only while the layer is open or a marine call is open, and the station's own receiver (AIS-catcher,
`sizeup-ais.service`, off until the hardware is in) posts `POST /api/station/vessels`, never queued.

## Weather and water (NWS alerts, conditions, radar; NOAA tides)

> "Public, free data: National Weather Service alerts ... as a banner on /cad and /monitor ... spoken once
> for warnings. Current conditions ... in the header; wind arrow on the map near an active fire. A radar
> layer ... NOAA tides & currents for the nearest stations ... All through the hub (cache, shared
> USER_AGENT)." (GitHub #132)

**On screen.** The NWS's alerts for our zones show as a **banner** under the header on the console and
the wall board (in the shared alert-banner box, `#alert-banners`; station health is never there, #203): one line per alert, most serious first, in its level's colour (a *warning* red, a *watch* or an
*advisory* amber, a *statement* blue), the headline and when it ends; more than two fold behind
"+N more"; a click opens the full text (what, what to do, onset, until, area, issuing office). The
**header** shows the current conditions at Westchester County Airport, "75°F · W 10 G 18 mph", with an
arrow the way the wind blows (the time, humidity, visibility and sky in its tooltip; dimmed when the
observation is over 2 h old). Every map's **Layers** box has a **Weather** group: **Radar** (off by
default; in the viewer's or the event's layer set as `wx:radar`) and **Animate the last hour** (a frame
every 10 min, per viewer); an active or pending event's map has a small **wind** indicator in its corner.
A **marine call** (RESCUE / WATER, AIRPORT / ACFT-WATER, a BOAT fire, or any marine unit on it: Marine
40) shows the **tides** on the event, and the wall board has a **Marine** block: the level at Rye Beach
now, rising or falling, the next high and low with times, the Kings Point gauge and how far the water
runs above or below the table, and any marine alert (a Small Craft Advisory: marine alerts stay out of
the banner).

**Spoken warnings.** Settings → Dispatch → *Weather warnings* (off by default; the CAD's settings,
`dispatch.weather_speak`, audited like any setting). With it on, each **warning** (not a watch, advisory
or statement) is said once by the dispatch voice, no tones: "Weather alert. The National Weather Service
has issued a Severe Thunderstorm Warning for Southern Westchester, until 1745." The hub renders it with
the CAD's own voice (Polly, or the station's); it is played by the browser where the console is open
(and on the wall board while its Sound is on), once per alert per browser (`localStorage`
`sizeup.wxSpoken`). Nothing is keyed on a radio: transmit stays off.

**Sources** (surveyed 2026-10-14):

| | source | where | how often |
|---|---|---|---|
| Alerts | api.weather.gov `/alerts/active?zone=NYZ071,NYC119,NYZ211,ANZ335` | `/points/41.00,-73.67` puts Port Chester in forecast zone **NYZ071** (Southern Westchester), county zone **NYC119** (Westchester) and fire weather zone **NYZ211** (Red Flag Warnings); the harbour opens on marine zone **ANZ335** (Long Island Sound west of New Haven CT / Port Jefferson NY). WFO Upton (OKX) | every 2 min |
| Conditions | api.weather.gov `/stations/KHPN/observations/latest` | **KHPN**, Westchester County Airport: the first of the gridpoint's (OKX 43,57) stations, 7 km from Port Chester | every 10 min |
| Tide predictions | CO-OPS `datagetter` `product=predictions` (`interval=hilo`, `h`), MLLW, ft, GMT | **8518091 Rye Beach NY**, 4 km south (Playland): the nearest station; a harmonic one, so hourly predictions too. There is no CO-OPS station in Port Chester harbour or the Byram River (Cos Cob Harbor 8469549, 6 km, is a subordinate station: highs and lows only) | every 6 h (3 days around now) |
| Water level | CO-OPS `product=water_level&date=latest`, and the gauge's own 6-min predictions | **8516945 Kings Point NY**, 23 km: the nearest live water-level gauge on the Sound (the next: The Battery, Bridgeport, 45 km). Its reading minus its table is the surge or set-down now | every 10 min |
| Radar | NWS OGC service `opengeo.ncep.noaa.gov/geoserver/conus/conus_bref_qcd/ows` (WMS 1.3.0, `GetMap`, EPSG:3857) | **MRMS base reflectivity**, the quality-controlled CONUS composite radar.weather.gov draws, 1 km; time-enabled (a frame every 2 min, 2 h kept) | tiles as the maps ask (the latest kept 2 min, a past frame 1 h); the frame list at most every 5 min |

**Terms.** All NOAA / NWS data is a US Government work, in the public domain (weather.gov's disclaimer:
"The information on government servers are in the public domain, unless specifically annotated
otherwise"); no key, no fee. api.weather.gov asks every client for a User-Agent that identifies the
application with contact details (ours: `sizeup.USER_AGENT`, the department's mailbox) and to cache (we
poll at most every 2 min and keep what we read). CO-OPS asks API users to name their application
(`application=sizeup_pcfd`). The radar WMS's capabilities say `Fees: none`, `AccessConstraints: none`.
Attribution, given though not required: "NOAA/NWS MRMS radar" (linked to radar.weather.gov) in the map's
corner and the Layers box; "National Weather Service" on an alert's text and the conditions' tooltip; "NOAA
Tides & Currents, MLLW" (linked to the station) under the tides. Not used: **RainViewer** (its API is
"available for personal and educational use only", with no availability guarantee: not for a fire
department's console), and mapservices.weather.noaa.gov's radar (the same MRMS composite but not
time-enabled: no animation).

**How it works** (`sizeup/weather.py`): the hub (or all-in-one; a station has no maps) reads each feed on
its own schedule with its own backoff (1 min doubling to 15; 30 min after a 403), keeps the last good
answer through a failure, and caches what it read on disk (`weather.json` under the state dir, with the
zones and stations it was read for: another config reads afresh), so a restart spends no calls. Only
alerts with status *Actual* are kept; a *Cancel*, an expired one and one another message replaces are
dropped, and a cached alert ages out when it ends. The browser never talks to NOAA: everything comes from
the hub, to anyone signed in (viewers too; all GET):

| | |
|---|---|
| `GET /api/cad/weather` | `{configured, alerts, marine_alerts, banner, conditions, tides, radar, speak, sources, link, ...}` (the pages poll it every minute) |
| `GET /api/cad/weather/speech?id=<alert>` | `{id, text, audio_url, audio_note}`: an active warning said by the dispatch voice, rendered once (403 while the setting is off) |
| `GET /api/cad/weather/radar/frames` | `{frames: [{id, t}], at, error}`: the animation's frames, oldest first |
| `GET /api/cad/weather/radar/<now or frame>/<z>/<x>/<y>.png` | a 256 px radar tile, zoom 3 to 10 (the maps overzoom past 10); the last good one if NOAA doesn't answer |

```toml
[weather]                        # sizeup/weather.py; leave out: these
enabled = true
radar = true
zones = ["NYZ071", "NYC119", "NYZ211"]
marine_zones = ["ANZ335"]
station = "KHPN"
tide_station = "8518091"         # Rye Beach (predictions)
gauge_station = "8516945"        # Kings Point (the gauge)
```

## Incident attachments (#323)

`sizeup/attachments.py`: what is attached to an incident is kept the same way whatever its kind, in a private S3
bucket (`SIZEUP_ATTACHMENTS_BUCKET`, sizeup-aws `14-dvr-storage.sh`: Block Public Access, SSE-S3, versioning, TLS
only, Object Lock in governance mode for 365 days; lifecycle, sizeup-aws `19-incident-audio-forever.sh`: only objects
tagged `keep=1y` expire, and the hub tags none, so S3 removes nothing on its own), under
`attachments/<incident id>/<attachment id>/`. Radio audio stays until an admin deletes it (#440); camera clips are
listed and played for a year.

- **camera**: a range of a DVR recording (at most 60 min, within what is recorded), saved by a dispatcher or admin
  (`POST /api/cad/cameras/<id>/dvr/clip {from, to, incident_id, note}`): the recorded segments concatenated as they
  are (no re-encode) into parts of at most 8 MB, then `manifest.json` (camera, range, incident, who and when, the
  note, every segment's place in the parts, every object's sha256). Uploaded in the background (two at a time); one
  a deploy interrupted is uploaded again by the next leader under the same id, if its range is still recorded.
- **radio**: every transmission linked to an incident (by hand or by the auto-linking) 5 min after it ended: its
  `audio.wav`, `transmission.json` (transcript and the alternative one, talker, radio ID, rig, channel, talkgroup)
  and `manifest.json`. Once per incident and transmission (a deleted one is never copied again). A failed copy is
  tried again after 60 s doubling to an hour; S3's own trouble (network, 5xx, 403) never counts, a refusal counts
  (5 at most); a round stops at its first failure. However old the transmission; with no live clip left, the audio is
  taken from another incident's copy (a merge, a later link).

**How long radio audio is kept** (#440): a copy on an incident never expires (`expires_at` 0), whatever
`audio.sqlite`'s retention, and it plays in the incident and the radio log (`/api/audio/<id>.wav`) once the live clip
is gone. A person taking a transmission off an incident deletes nothing: the copy gets a date, a year from when it was
saved and 30 days from the unlink at least; linked again, it is kept for good again. Links dropped by the app itself
(a merge, re-linking, an operating channel taken off) leave the copy kept. Copies from before #440 are set the same
way by the first sweep. **Delete audio** on the incident (platform admins, asked first;
`POST /api/cad/incident/<id>/audio/delete`): that incident's radio copies (and those of the incidents merged into it)
and live clips, for good, audited; a transmission another incident still has (a copy there that isn't deleted, or on it
and not deleted there) keeps its live clip and that copy, and the answer says which; transcripts, camera clips and
another system's audio stay.
Another P25 system's audio is never copied and follows its own retention.

Every PUT has SSE, Content-MD5 and the SHA-256 checksum. The CAD store has the record (`attachments`: kind, source,
range, sha256 of every object, who and when, note, status) and the audit (`attachment_audit`: attach, view,
download, export, delete, failed; never pruned). Views, downloads and exports are also in the person's activity.

Through the hub only (behind Access; no share links, no presigned URLs): `GET /api/cad/incident/<id>/attachments`
(also in the incident's own GET), `GET /api/cad/attachments/<id>/index.m3u8` (a camera clip as a VOD playlist; its
segments are byte ranges of the parts), `.../audio.wav`, `.../download` (one `.ts`, streamed; or the `.wav`),
`GET /api/cad/incident/<id>/export.zip` (every object, with `manifest.json`: each file's sha256 checked against the
one recorded when it was attached; streamed as it is made, nothing on the disk, one export at a time). Anyone signed in views; dispatchers and admins save clips; **admins delete**
(`POST /api/cad/attachments/<id>/delete`): every version written for it (a retry's too, recorded at each PUT, and
whatever else is listed under its prefix: a PUT whose answer was lost) is deleted by its version id past the governance lock (`x-amz-bypass-governance-retention`; the task role's
`s3:DeleteObjectVersion` + `s3:BypassGovernanceRetention`, sent by nothing else), so the bytes are really gone; the
row stays "deleted" and the audit keeps what was deleted with every sha256. A delete that fails part way is audited
and can be asked again.

**Who can get past the lock** (owner's decision, 2026-11-07): the hub's own task role, for the audited admin delete
only, so an admin's delete really removes the bytes; no separate role, no hide-only delete. The trade-off: the lock
then protects against mistakes and against anyone without the task role, but not against a compromised hub, which
could delete attachments with the same permission. The app's audit (`attachment_audit`, in the Litestream-replicated
CAD store) and S3's own records (CloudTrail data events, if turned on) are what show such a delete. Only the lease holder writes. Without the bucket:
"Incident attachments not configured", nothing copied, the lists read empty.

## Radio pre-alerts (intel)

`sizeup/intel/` (#411; the INTEL push kind: #486; the core: #492). Rules over radio transcripts raise **pre-alert
events**: what police or fire chatter said is happening, and where. It runs on the CAD of record (the hub, or
all-in-one; a station forwarding to a hub queues nothing), on its own `intel` thread, on the leader only. Intel
never writes incidents, radio links, "possible incoming" or alarms.

**In this tree:** the rule engine, the event store, the place reading (spoken intersections, blocks, relative cues,
highway exits and markers), the push policy and composer, the Listen link, the inference stage, Settings and the
console's card. **Not in this tree yet** (planned): a map layer over the events API.
sizeup-aws `26-intel-bedrock.sh` and `27-listen-links.sh` prepare AWS for inference and Listen; both are run by a
person ([Listen](#listen-links-and-inference-intel) below).

| Part | File | What |
|---|---|---|
| Packs | `data/intel/*.json` (`police.json`: 12 categories, 21 rules, Port Chester / Rye / Rye Brook PD only; the log-only `county_police.json`, `ems.json`, `fire.json` and `neighbor_police.json`, below; generic phrases only), Settings laid over them | which sources a pack reads (source keys or globs, services), its categories (label, priority, time to live, mode), phrase rules with weights, "suppress" phrases ("disregard", "training") |
| Speech-to-text table | `data/intel/tables/stt.json` (`rules.py` `Normalizer`) | for a pack that says `"normalize": "stt"`: sound-alikes with their context ("order of gas" is "odor of gas"), split and merged words, number words as digits. Each reading (as transcribed, and fixed) is judged on its own, so the table only ever adds hits (below). `police.json` has no table and matches as before |
| Engine | `engine.py` | a row joins its source's window (`window_s`, 120); per category the rules' weights combine (noisy-OR, dampers); at the threshold (0.6) it is an event: the open one of that pack, category and source, or the one at the same place, else a new one |
| Place | `place.py` | the window's words through the page locator, held to the source's home towns, after callsigns, car numbers, 10-codes, plates and times are taken out. Also "X and Y" / "corner of" through the intersection search, "the 100 block of X", "rear of / across from" (radius widened), highway exits and mile markers (the place search), and a headquarters callsign said alone narrows to its town. Police text confirms at a higher score than a page (`DOMAIN_PARAMS`). An address confirms by its cross street only within `corner_m` (200 m) of where they meet; a number far from the corner is taken as misheard. Precision: address, intersection, block, landmark or street; unconfirmed is never exact |
| Policy | `policy.py` | whether a change is pushed: the mode ladder, the kill switch, quiet hours, the caps (below) |
| Push | `push.py` | composed from an allow-list of fields; with `push_pii` off, then scrubbed, failing closed |
| Listen | `listen.py` | a link in the push to the audio around it ([below](#listen-links-and-inference-intel)) |
| Inference | `infer.py` | an LLM behind the rules, off by default, capped ([below](#listen-links-and-inference-intel)) |
| Store | `events.py` | `intel_events` (90 days), `intel_hits` (every hit, 30 days), `intel_feedback` (a year) in `cad.sqlite`: no transcript text, transmissions by id. `intel_infer` (90 days, made on first use by the leader) holds the model's calls |
| Settings, API, card | `admin.py`, `static/intel.js` | Settings > Platform > Alerts > Intel; the 60 Control column's card |

**The log-only packs.** Four more packs read what the hub already transcribes (`neighbor_police` differs: its row). The pack, every category and every
rule of each is written at `log`: an event in `intel_events`, its hits in `intel_hits` and a line in the log, and
never the map's events, the console's card or a push. The engine takes the lowest of the three modes, so no single
switch turns one on: a platform admin raises the pack, the category and the rule in Settings > Platform > Alerts > Intel. Settings
saved before they existed name only `police` and its rules, and change nothing here. They never ask the model
(`"infer": false`).

| Pack | Reads (scope: service and source-key glob, never a talkgroup number) | Raises |
|---|---|---|
| `county_police` | the county system's police talkgroups | smoke or fire, the fire department asked for, a fire alarm, gas / wires / CO, a critical patient, EMS asked for with what it is for, a crash with EMS or injuries (rollover, pedestrian struck, entrapment, a vehicle into a building, a pursuit ending in a crash), a person or vehicle in water, an elevator / lock-in / someone trapped, shots or a weapon, a barricade |
| `ems` | the county system's Fire/EMS talkgroups (EMS is dispatched and worked there) and another system's EMS talkgroups | cardiac arrest / unresponsive / overdose, a serious crash, several patients, the fire department asked for (lift assist, forcible entry, a landing zone), a burn or smoke patient, an exposure / CO with symptoms / electrical contact, water, an elevator or a fall from height, a scene that is not safe |
| `fire` | every fire source: the county system's Fire/EMS talkgroups and the analog fire channels | a mayday or a firefighter down, evacuate / going defensive, a collapse, people trapped, a working fire, a 2nd alarm or more units, a water supply problem, mutual aid that names Port Chester or Rye Brook |
| `neighbor_police` ("Area PD") | every MRRS police talkgroup but the `police` pack's own (Harrison PD, MTA PD, the interop talkgroups: `"exclude"`) | the `police` pack's categories and rules, read from `police.json` at load (`"rules_from": "police"`, rule ids `area.<id>`, labels `Area PD: <label>` in Settings, the plain label beside the pack's in a push and on the card), so the two never drift; only the pack is written at `log`, so raising the pack alone in Settings turns it on |

Each strong phrase family is a rule of its own, at or over the threshold alone. That includes `cpd.ems_request`
(0.6): on the county police talkgroups "EMS en route" or "ambulance is being sent" is an event by itself, the most
frequent one there. The weaker ones (a bare "MVA", a bare "fire alarm", a patient's age, extra manpower, a staging
call) only add up with another rule in the window. Replay them on a restored copy before raising anything
(`tools/intel_replay.py`; rows stored before the radio log carried a service take it from the talkgroups files, so a
replay over the history is scoped as live rows are). Tests: `tests/test_intel_packs.py`.

**The three switches, and the mode an event gets.** An event's mode is the lowest of three: the pack's, the
category's, and the rules' rung. The rung is the highest mode M at which the rules set to M or above, on their own
(their weights, every cue whatever its mode, every damper), still reach the threshold. So:

- nothing is pushed until an admin raises the pack, the category and enough of its rules;
- raising one weak rule (`cpd.mva_word`) to push never makes a strong log rule beside it (`cpd.mva_serious`) push:
  "crash, vehicle rollover" is then an event at log, carried by the rule at log;
- rules at push that only reach the threshold together (a crash said, then EMS asked for) push together;
- with every rule of a category at one mode, as every pack ships, the rung is that mode. The police pack behaves as
  before unless an admin has set its rules to different modes; then an event no longer rises above the rules that
  carry it.

**Held at log** (`intel_events.suppressed`), whatever the switches say. Only the packs with an `area`: `county_police`,
`ems` and `fire`; a `"place": true` category of any pack (the `police` pack's `fire_call`), which is held while it has no address; and a `"fire_related"` category of any pack (the `police` pack's `fire_report`, `fire_call`, `hazmat`, `alarm`) when the FD is already there (`fd_*` below). The `police` pack's events are linked only in a fire-related category. An event already pushed is never held (its mode
never goes down, so it stays on the map and the console), and when a hold ends (read back at one of our streets) the
event gets back the mode its rules give.

| Why | When |
|---|---|
| `out_of_area` | a pack with an `area` (the three above: Port Chester, Rye Brook, Rye, Harrison with Purchase and West Harrison, Greenwich with Byram; Settings `intel_packs.<pack>.area`, an empty list = the file's): the event is placed in another town, or, with no place, its words say it is in towns and none of the area's: a town after "in", "at", "on" or "the area of", never after "to", "from", "transporting" or "units from" (the hospital, the units coming), and a town before a street word is a street. No place and no such town: not held. A safety category with no place is never held for a town said. The gazetteer holds our area only, so a county-wide source's street read UNCONFIRMED into one of our towns is no place at all (a replay found most such readings were a same-named street elsewhere); a confirmed one places it |
| `town` | a pack with `map_only_towns` (the `police` pack: `["Rye"]`; Settings `intel_packs.<pack>.map_only_towns`, an empty list = off; `map_only_near_m`, default 400): a non-safety event whose only town is one of them (its place's town, else the one town its words say) stays at map: no push, still on the console, the map and the Intel page. Never a safety category, never an event with no known town or one already pushed, and never one whose point is within `map_only_near_m` of our district (or when our district isn't known). Replaces a policy hold (`off`, `quiet`, ...) so it can't push later. A later move near the district or a safety rise lets it go through the usual path |
| `near_incident` | its place is one of our own incidents' (the same gazetteer label, or within 150 m plus half the reading's radius): an emergency incident (never a notification or closure), accepted (never a queued page), opened up to 6 hours before the event or 30 minutes after it, and not closed before it. Linked (`near_incident`), never a new lead. A safety category is linked and NOT held: `county_police` weapons and barricade, `ems` weapons (scene not safe), `fire` mayday, evacuate and collapse. Whether a mayday, evacuation or collapse at our own fireground should be held instead is the user's call; they are not held for now |
| `fd_on_scene` | a `"fire_related"` category (admin, 2026-11-17: a pre-alert is a jump on a call; PD's dispatch of a fire the FD is already working is not one), with one of our fire incidents at its place: the CAD's own or an incident source's (the county feed's too, queued ones included; never a dismissed one or a notification), of a type the pack's `fd_present.types` allows for the category (STRU, ALARM, BRUSH, MVF, HAZARD, INVEST, MA, or none yet; gas: HAZARD, INVEST; alarms: ALARM, STRU, INVEST; never an aided, MVA, service call, rescue, drill or airport event), open and made up to 12 hours before the event (a long fire) or closed within `fd_window_min` (60), at the same address or the same block of the same street (and within the radius when both have a point), or, for a confirmed address or intersection, within `fd_radius_m` (150 m) plus half the reading's radius; never two known towns. With no place, an open one whose street (name and suffix) the words say, in its town (named, or the source's own; never with another town named). A unit on scene (ours on scene and not cleared, or the feed's on location and not in service): held, unless the words are a safety change (the pack's `fd_present.safety`: a weapon on scene, violence, an explosion or collapse, an officer or firefighter down): then an FYI at `safety_priority` (4). Linked either way (`near_incident`, `fd`) |
| `fd_dispatched` | as above, units assigned or en route and not cleared, or no unit known yet on an open incident made at most 30 minutes before (a page's own card: the FD already toned out): held, unless the words add something (`fd_present.add_info`: people inside or trapped, injuries, spread or exposure, hazmat): then an FYI at `fyi_priority` (2); a safety change: at `safety_priority`. An FYI's title starts "FYI", its body ends "FD on scene · #26-000123"; the console row and the More info page say the same. A pushed FYI keeps its FYI priority on later updates |
| `fd_there` | as `fd_dispatched`, with no incident of ours on scene or dispatched but the words saying the FD is there (`fd_present.there`: the FD, the fire department, the engine or the fire chief on scene, on location, working, already there; a bare "the chief" on a PD channel is theirs: another department's call, not in our feed). "FD notified", "FD en route", a caller's "fire there" are not: still a pre-alert. An event pushed as a pre-alert before the FD was known is linked only, never lowered |
| `fd_late` | held for the FD, then let go because its incident is gone (dismissed, no longer at the place) more than 5 minutes after the call: stays at log, as `placed_late`. The FD cleared instead (the incident closed, every unit cleared or in service), before the call or after it while the call was held (a rekindle merged into the held call): no hold, a pre-alert as usual, its body ending "FD here HH:MM · #26-000123" |
| `unplaced` | a category with `"place": true` (the `police` pack's `fire_call`: a burning smell or smoke complaint, the FD being notified): no place a crew can drive to yet (an address, intersection, block or landmark; a street or a town alone is not one). Only its own words place it, or a read-back of the held call within 5 minutes: no other job's cue (no other category's rule, no dispatch cue, no unit the call never named), said by the call's talker (the dispatcher repeating the address) or a unit it named, and the address alone (with "copy", "that's going to be", "correction"); never the talker's next job. Placed within 5 minutes of the call-out it gets back the mode its rules raised it at and pushes; later, `placed_late`: updated at log, never pushed. With no place it stays at log until it expires: the tick never lets it go. Placed outside the source's towns (`towns`, else the pack's `area`): `out_of_area`. One pre-alert per call: `fire_call` defers to `fire_report` (`"defer_to"`): not raised beside it at the same place (or where either has none), and taken over by it; an open `fire_report` with no place takes the `fire_call`'s address (its place-found push) |

The area is set in the pack files and through the API (`POST /api/cad/settings/intel {action: "pack", pack, area:
[...]}`); Settings > Platform > Alerts > Intel does not show it yet. A town name in Settings that no longer compiles drops that
one override (logged), never the others.

**The address lookup's cost.** The gazetteer is asked only for a row whose hits could carry a category to the
threshold with the window's (a cue or a damper alone never makes an event), and for a pack with an area only in
those towns and the towns said (`pagegeo.locate(only=True)`; pages are read as before). Over 4,000 generated
county rows the engine's CPU per transcript went from 10.7 to 15.5 ms to 1.7 ms.

**The speech-to-text table.** Each reading (as transcribed, and after the table) is judged on its own: a rule hits
when, in one reading, a phrase is found and none of its "not" phrases is. A table never takes a hit away, and an
entry that would remove a negation word ("zero" -> "0") is refused.

**How it is fed (the context text hook, #483).** `Comms.record()` and `Comms.retext()` tell one of two hooks once
the write has committed, on the caller's thread: `on_text` for our channels (the alarms, the status hints, the radio
log's matching, and intel), `on_context_text` for another P25 system's rows (intel only: `IntelEngine.consider`,
which queues the id and never waits). A context transcript never reaches our consumers; whatever a hook does or
raises never reaches the write; a catch-up's quiet re-text tells neither. A transmission older than `max_age_min`
(15) is never a pre-alert, so a restart or a late re-record replays nothing. Test: `tests/test_context_text_hook.py`.

**Modes**, lowest wins among the pack's, the category's and the best rule's: `off` (no event), `shadow` (stored,
never shown or pushed), `log`, `map`, `push`. Every shipped category is at `push`; a rule an admin adds starts in
`shadow`.

**The policy's defaults** (Settings > Platform > Alerts > Intel, section `intel`):

| Key | Default | |
|---|---|---|
| `enabled` | on | the whole pipeline |
| `push` | on | the kill switch: off, detection goes on, nothing is pushed |
| `push_pii` | on | "PII": intel pushes skip the PII scrub (admin decision, 2026-11-17: access to the output is limited instead). Off: the scrub withholds a push as before. The INTEL kind only; ntfy topics are readable by anyone who knows the name |
| `per_hour` / `per_day` / `per_category_hour` | 30 / 200 / 10 | push caps. Over one: the event is kept with suppressed "rate"; a digest (counts only, priority 2) goes every `digest_min` (15) |
| `repush_min`, `max_repush` | 10, 2 | an escalation (a higher level, a place found or confirmed) pushes again at most this often, this many times |
| `place_repush_min` | 5 | the place first heard this soon after the first push pushes once more |
| `merge_min` | 20 | a new mention joins an open event of the same pack, category and source this recent: updated, not pushed again |
| `mute_min` | 15 | a new report this soon after an event ended or was dismissed re-opens it |
| `move_min` | 5 | a moving incident pushes its new place at most this often |
| `quiet_from`, `quiet_to` | none | local "HH:MM": no pushes in between |

**The push** goes on the INTEL kind ([the topics](#the-alert-and-status-topics-ntfy): its own topic only; none set,
no push): title "PD · Smoke / fire reported · *town*"; body the gazetteer's address when the words confirm it, else
the street and block with "(unconfirmed)", else "location not heard", then the time and the level (low, medium,
high) on a second line; the 0 block (house numbers under 100) reads as the street alone. Not among its fields:
transcript words, a talker, a radio ID, a plate, a date of birth, a person's name. With `push_pii` on (the default) nothing is scrubbed: a name or a plate in those fields goes out. With it off, a push that
fails the scrub is not sent (suppressed "scrub", logged without the text). Nothing scrubs what is stored or shown:
transcripts are kept and shown as heard; only the model's input (`infer.py` `clean_text`) has plates and IDs taken out.
It opens
`<public url>/radio?view=police&intel=<id>`, behind Cloudflare Access. With Listen on, a tap plays the Listen link
instead, the push has a "Listen" button and the hub's page moves to an "Open" button (ntfy `click` and `view` actions,
https only, in ntfy's JSON publish); the link is never in the text. The link plays for `listen_expiry_min` and its file
is uploaded just after the push: a tap after it expired (or before the upload) gets S3's error, so use "Open" then.

**Who sees it:** everyone signed in with a verified sign-in (`sourcekeys.may_see_context`, as for context traffic);
no one on a station page, an all-in-one or a hub without Access.

| | |
|---|---|
| `GET /api/cad/intel` | Settings > Platform > Alerts > Intel: packs, categories and rules with their modes, weights and 7-day hits, the policy; platform admins |
| `GET /api/cad/intel/events?since=&bbox=&mode=&status=open\|all&limit=` | the events (for a map layer) |
| `POST /api/cad/intel/<id>/dismiss` | a pre-alert that is nothing: dispatchers and admins |
| `POST /api/cad/intel/<id>/feedback {verdict}` | useful, noise, wrong_place, wrong_type, late, missed: anyone signed in |
| `POST /api/cad/settings/intel {action: set \| pack \| category \| rule \| local \| reset}` | platform admins, audited as System; every change is compiled first (a bad phrase: 400) |

The console's card (the 60 Control column): one row per open event at `map` or `push`: category and town, the place
(a hollow "?" when unconfirmed), play its clips, Useful / Noise, Dismiss. Tests: `tests/test_intel.py`.

### Listen links and inference (intel)

**Listen** (`sizeup/intel/listen.py`; #499). The transmissions of the event, plus every transmission on the same source
from `listen_before_s` (45) before the first to `listen_after_s` (60) after the last, oldest first with a short gap
between, stitched into one mono file: AAC in M4A at `listen_kbps` (24) when ffmpeg is there, else 8 kHz 16-bit WAV
(the hub image has no ffmpeg; about 1 MB a minute). Sources that are record-only, encrypted or activity tier are
never included, nor a row whose audio is gone.

| | |
|---|---|
| Where | the audio bucket (`SIZEUP_AUDIO_BUCKET`), prefix `listen/`, key `listen/<32 random characters>.<ext>`, no metadata. The task role needs Put / Get on `listen/*` (and Delete on `listen/*`, List on the `listen/` prefix for the cleanup); a one-day lifecycle rule is the backstop (`sizeup-aws/27-listen-links.sh`, run by a person) |
| Link | a presigned GET, valid `listen_expiry_min` (60), **with no sign-in**: a bearer URL for that window (whoever holds the push can play it); the key is unguessable. Signed with credentials that outlive it. A push that goes out late (slow speech-to-text) leaves less of the window |
| Self-test | after the first upload in a process (and, while not ok, after a later upload at most every 15 min) the link a push carries is fetched as a phone would (GET, `Range: bytes=0-0`, 5 s, its own thread): ok, refused (the HTTP status and S3's code, e.g. SignatureDoesNotMatch) or unchecked. One log line on the first result and each change (`intel: listen links ok` / `refused (…)`), never the URL; Settings > Station > Health, Intel: "Listen links" |
| Cleanup | each file is deleted 2 min after the last link to it expired (a refreshed key is signed again: only its last expiry counts), on the `listen` thread, in DeleteObjects batches of up to 1000, only while this hub leads. A key that keeps failing goes to the back and is left to the lifecycle rule after 5 tries. Nothing is stored: after a restart or a takeover, once no link the last leader signed could still play (judged by the longest `listen_expiry_min` allows, 720 min, since it may have signed with a longer one than is set now), `listen/` is listed and what was written before is deleted. Until the grant is there, an AccessDenied logs `intel: listen cleanup not permitted, relying on the 1-day lifecycle` once, shows on the Health row and rests an hour. Never run an all-in-one with outbound on (`SIZEUP_ALLOW_OUTBOUND=1`) against the production audio bucket: it would lead its own engine and sweep production's `listen/` files |
| Updates | while the after-window is open (and 3 min more, transcripts come late) the file is stitched again under the same key whenever the set of transmissions changes, so the link already on a phone plays the newest |
| Failure | never delays the push (stitching and upload are on the `listen` thread). A 403 (the grant isn't there) shows "not configured" and is retried after an hour; anything else after a minute. No bucket: off |
| Settings | Platform > Alerts > Intel: Listen on / off, minutes, seconds before and after, kbps (`listen`, `listen_expiry_min`, `listen_before_s`, `listen_after_s`, `listen_kbps`) |

**Inference** (`sizeup/intel/infer.py`; #504). Off by default (`infer`, Settings > Platform > Alerts > Intel). The rules decide
first; the model is asked only where they are unsure: a category scoring between `infer_low` (0.3) and its threshold, an
event whose place is unheard or unconfirmed (at most once per 10 min per event), or a sample (`infer_sample_pct`,
default 0: asked and recorded, never acted on). It runs on the `infer` thread with a 12 s timeout and no retries, so it
never holds the engine; a failure is logged by type and the rules carry on.

| | |
|---|---|
| Provider | `bedrock`: Amazon Bedrock in the department's own AWS account, through the Anthropic SDK with the hub task role; `infer_model` (default `anthropic.claude-haiku-5-5`), `infer_region` (`us-east-1`). The SDK and boto3 are the image's `intel-llm` extra, pinned in `deploy/hub/constraints-intel-llm.txt`. AWS side: `sizeup-aws/26-intel-bedrock.sh`, run by a person |
| Sent | the window's transcript (at most 4,000 characters) with radio IDs (6+ digits) and plate-like tokens taken out, the pack's category names and the source's towns. Never talkers or aliases |
| Category | one more hit, rule `infer.<provider>`, weight confidence x `infer_weight` (0.6). It may push only when it **agrees** with the category the rules were unsure about, their own score is at least `infer_agree_min` (0.5), its confidence at least `infer_agree_conf` (0.8) and `infer_agree_push` is on. Otherwise (a category it alone brings, a stronger one than the rules') it is held to `infer_alone_mode` (`map`): the card shows "model: MVA with injuries?", no push |
| Place | only if its street words are in the transcript and the gazetteer finds them; always unconfirmed (street and block in the push, never a house number it gave); never over a place the rules confirmed |
| Summary | kept in `intel_infer` for the console and evaluation; never in a push |
| Cost | `infer_daily_cap` (200 calls a day) and `infer_budget_usd` ($5 a month), counted from the tokens each call reports at the model's price (known ids in `infer.PRICES`; for another id set `infer_usd_in` / `infer_usd_out` first, or Settings refuses the model). Roughly $0.0003 a call on Haiku, so a full day of calls is about $2 a month |
| Status | the Settings row shows ready / held / off, calls today and spend this month |

## Site information (#1448)

**Search, Site information** (`/cad#search?tab=site`) is the one place for what is kept about a building: its record
([the buildings' API](buildings-api.md)), site notes (premise notes, #403), pre-plan points and documents.

- **A page per building**, on one map: an address searched, a row, or a building on the map. Sections *Building*,
  *Notes*, *Pre-plan*, *Documents*, each with its own add button. App admins' *Edit* opens the buildings editor there
  (`static/bldg-edit.js`); a new call, a page on an open one or an alarm puts it aside with a bar to Resume.
- **With nothing picked, a list**: Notes (expired too), Pre-plan, Documents, Buildings; app admins also Not on map,
  Retired, County changed and History. Every pre-plan point or document at once, and the points' CSV: app admins.
- **Who reads and adds** each part is unchanged (below, and the API's table): a restricted kind or an Admin only
  document isn't there for others; adding is for dispatchers and admins, the building record's for app admins.
  *Add site information* is the app's permission and adds nothing on the web.
- An old `tab=notes` or `tab=preplan` link opens that list.

## Pre-plan points and site documents (#456, #459)

What a crew needs to know about a building, on the map of every call there. Both are in `cad.sqlite`; both link to a
building by its address key and the county's building footprint ([County GIS
layers](#county-gis-layers-westchester-county-gis)).

**Points** (`sizeup/cad/preplan.py`, `static/preplan.js`; #456, PR #458): the Knox box, the FDC, the shutoffs and
the like, each exactly placed, with a kind, a label, a note, a level, a priority and a review-by date.

- **The building:** a point inside a county footprint takes its parcel's address key; outside every footprint, the
  nearest one within 30 m; else the call's building; else it is matched by where it is.
- **Where it shows:** an open incident's points ride on the state push (only the kinds everyone may see); the
  restricted kinds (the Knox box, gate access: Settings > App > Console > General > Site notes) are read per person. The map's
  *Pre-plan* layer reads a viewport (at most 0.05° a side).
- `GET /api/cad/preplan?bbox= | incident= | where=` (every point, and `preplan.csv`: admins),
  `POST /api/cad/preplan`, `POST /api/cad/preplan/<id>` (edit, move, delete; restore: admins): dispatchers and admins. Every
  change is in the Settings audit log (section `preplan`).

**Site documents** (`sizeup/cad/preplan_docs.py`, `static/preplan-docs.js`; #459, PR #464): floor plans, overlaid
on the map of every call at the building once aligned to its footprint, and other documents (pre-plan and
inspection sheets, hazmat / Tier II, contact sheets, photos), opened in the app.

| | |
|---|---|
| Stored | `sizeup/docstore.py`: the backups bucket (`SIZEUP_PREPLAN_DOCS_BUCKET`), prefix `preplan-docs/`: `<ref>/original.<pdf\|png\|jpg>` and a plan's `plan.png`. SSE-S3 and checksums on every PUT. Off the hub: a local folder (`SIZEUP_PREPLAN_DOCS_DIR`). No bucket: uploads say "not configured" |
| AWS | nothing new: the task role's `backups` policy already covers the prefix. sizeup-aws `22-preplan-docs.sh` only checks (read-only) that the bucket blocks public access, is versioned and encrypts by default |
| Served | by the hub only, streamed in pieces to the person signed in (`GET /api/cad/preplan/docs/<id>/file`, `/plan`): no presigned or public links, `nosniff`, `no-store`, `Content-Disposition`, a CSP that runs nothing; 503 when busy; in the person's activity |
| Uploads | `POST /api/cad/preplan/docs`: the file as the body, at most 25 MB, PDF, PNG or JPEG **by its first bytes**, never its name (`sizeup/docfiles.py`) |
| Cleaning | a JPEG without EXIF / GPS (the orientation kept), a PNG's image chunks only, a PDF saved again with only its pages: no actions, scripts, embedded files or metadata; attachments, XFA and encryption are refused. A plan is rendered to a PNG of at most 4096 px a side |
| Where the parsing runs | a child process with an environment of its own (no secrets), niced, under CPU and memory limits, one at a time, 45 s at most: a malformed file can crash or stall the child, not the hub |
| **The PDF recheck** | before a cleaned PDF is stored, the hub checks the child's copy again in a second small process (`sizeup/pdfcheck.py`: standard library only, nothing imported from sizeup): a strict, linear parser of exactly the shape pypdf writes. Anything else, or 20 s without an answer, is a refusal |
| Deleting | the row is marked deleted, then its objects go. The bucket is versioned: the bytes are really gone 30 days later (its lifecycle rule) |
| Who | anyone signed in sees a building's documents; an admin-only one exists only for admins. Dispatchers and admins upload, edit, align and delete; only an admin makes one admin-only. Audited (section `preplan_docs`); the server log never gets a title, a file name or a corner |

The hub image carries pypdf, PDFium and Pillow for this (the `docs` extra: the `Dockerfile` runs
`pip install ".[docs,intel-llm]"`); without them a PDF is refused.
Tests: `tests/test_preplan.py`, `tests/test_preplan_docs.py`.

## A call's building on its maps

The county footprint(s) of the building a call is at, lit whole on the call's map, the large map, the Overview and the
wall board (`sizeup/cad/footprints.py`, `static/bldg-highlight.js`). The county's footprints carry no address (OBJECTID,
DESCRIPTION, FEA_CODE, PHOTO_DATE, the elevations and ACTUAL_HEIGHT in feet: the numbers drawn on them), so the
address comes from the gazetteer's address points and the tax parcels:

- **An address:** every footprint holding an address point of its number on its street (one building with several
  numbers lights up for any of them); a range "40-44": each of its numbers. A point in no footprint: the nearest
  within 15 m that faces the street on that side, with no other as near; no point for the number: the footprint the
  pin is in. A lot that is the address (PARCEL_ADDR) adds its other large footprints (a campus).
- **A named place** with no street address: its polygon (a place name's `geometry`), else the footprints its points
  are in.
- **Never:** an intersection, a highway, an exit, a mile marker, a bare pin, or anything ambiguous.
- Resolved on the hub once per location and data version, the footprints, parcels and address points indexed on a grid
  once per layer rev; each open call carries `building: {how, footprints: [{ref, geometry, addrs}]}` on the state push
  (a closed one on its full read), so the maps draw it at every zoom. Tests: `tests/test_footprints.py`.

## Station logs (CloudWatch)

The station's journal goes to CloudWatch Logs in the department's own AWS account, beside the hub's own logs (#494).
The whole of it is in **[docs/station-logs.md](station-logs.md)**: the path, the scrub, the settings, querying.

| | |
|---|---|
| Path | journald → `sizeup-logread` (its own user, no network) → the station's shipper (filter, scrub, cut repeats; `sizeup/cloud/logship.py`) → `POST /api/station/logs` over the link the station already has → the hub scrubs again and writes (`sizeup/cloud/cwlogs.py`) |
| Where | log group `/sizeup/station` (Infrequent Access class, 30 days by default), streams `<station>-<YYYY-MM-DD>`. The hub's own logs: `/ecs/sizeup-hub` |
| Keys | none on the station: the hub writes with its task role. No third-party log service |
| AWS | sizeup-aws `25-station-logs.sh` (the group, the task role's policy). Until it has run the hub answers "not configured" and the station keeps its spool (capped) |
| Reading | Settings > Station > Logs (admins, #493): `GET /api/cad/logs?source=station\|hub\|all&unit=&level=&q=&start=&end=&limit=`, a bounded Logs Insights query, one at a time |
| Settings | Settings > Station > Logs (section `station_logs`, audited as System): on / off, the least level, units, retention (7 days to a year), and whether the adapter's own lines are shipped (off by default) |
| Off | `SIZEUP_LOG_SHIP=off` in the station's `station.env`, or the Settings switch |

The GPU STT workers' own `worker.log` goes the same way: `deploy/stt-worker/worker.py` LogShip (scrubbed, gzipped,
spooled on the PC, deleted once accepted) → `POST /api/station/stt/logs` (the worker token) → `sizeup/cloud/cwlogs.py`
WorkerLogs → log group `/sizeup/stt-worker`, a stream per worker id, the stations' retention. The hub makes the group
on first use; the task role needs the `stt-worker-logs` policy (sizeup-aws `31-stt-worker-logs.sh`, step 31; [deploy/stt-worker/README.md](../deploy/stt-worker/README.md#logs-cloudwatch)),
and until it has it Health shows `not shipped: permission` and the workers keep their batches.

## Station metrics: signal over time

So the squelch and the gain of each channel can be tuned from weeks of numbers instead of one log line (a rewire that
raises a channel's noise floor, a splitter that costs a paging channel its quieting, a P25 system decoding fewer
control messages a second than it should). The station measures; the hub keeps and serves. The station's log lines
stay exactly as they were (they still go to CloudWatch); this adds numbers beside them.

| | |
|---|---|
| Station | `sizeup/cloud/metrics.py`. A thread looks at each running channel's squelch once a second (attributes the receivers keep anyway: never a dongle) and at what changed every 5 s; each transmission's numbers are handed over as its squelch closes it (`App._segment`: a dict queued, no I/O) |
| Records | `floor` a channel a minute: idle quieting p50 / p90 / max, the FM hiss (relative dB) or the AM floor (dBFS), seconds open, noise opens, and its squelch, dongle, gain (sent when they change and every 15 min). `tx` each transmission: kind (voice, page, burst, noise), length, quieting / carrier, at open and close, the hiss or floor, carrier dBFS and voice SNR (airband), why it ended. `cc` each P25 system a minute: decode rate (avg, low, high), retunes, grants on uncovered frequencies. `ev` what explains a shift: start, sdr, squelch, gain, unplug, back, stall, down, up, off, on, cc_lost, cc_back, dropped |
| Path | `POST /api/station/metrics` (gzipped, every minute, at most 2,000 records, at most 4 MB unpacked), on its own thread and connection: never the outbox, so pages and transmissions never queue behind it. Never counted as the station being seen (a second station's, or a wedged primary's, metrics don't keep "connected" up). A malformed batch is a 400, which the station drops; a hub that isn't the leader answers 503 and the batch is sent again. While the hub is away records wait in memory, at most 20,000 (about a day and a half): past that the oldest go, counted, and one `dropped` event says so when the hub is back. Taken from any authenticated station, under its own id |
| Hub | `sizeup/cloud/metricstore.py`: `metrics.sqlite`, its own file, so it can't bloat or slow cad.sqlite / hub.sqlite. Raw records 30 days; hourly rollups (n, min, median, p90, p95, max per metric; p95 since #677) and events a year. The hub adds its own `stt_in` records, each STT input's arrival delay (#677; `stt` is the whisper queue's, #639). Rollups and retention run from the hub's janitor; an hour is rolled again when late records for it arrive |
| Durability | Not in Litestream (nothing added to a drain or a takeover). Copies in the backups bucket (`sizeup/cloud/metricsbackup.py`): `metrics/copy-0..7.sqlite.gz`, round-robin over the oldest, so the last 8 are always there and one bad copy can't take the history with it. A new leader first *settles*: it lists the copies and merges the newest (and the largest) in, or sees, from a listing that succeeded, that there are none; a failed listing or download is retried (30 s doubling to 30 min) and nothing is uploaded until it settles. Then a copy 15 min later and every 3 h (SQLite's backup API: the ingest isn't held up). Once settled its answer to each station carries `resend_from` (when the merged copy was made) and the station sends again what was acked since (kept 6 h; duplicates are ignored). Lost at worst: what the old task took after its last copy, when the station was away for that whole time or settling took longer than 6 h; never what a copy already holds. A copy that can't be read (torn, another release's schema without a key column) is skipped for the next older one; one with a column more or less merges column by column. Settings > Station > Health shows a Metrics warning when it hasn't settled in 6 h or kept no copy in 12 h. Each copy is made in memory (~80 MB at steady state, briefly) |
| Size | Measured (tests/test_station_metrics.py): a day of 6 channels, 2 P25 systems and 2,000 transmissions is ~13,500 records, ~1.7 MB; ~50 MB at 30 days of raw and ~30 MB for a year of rollups |
| Reading | `GET /api/cad/metrics?subject=FG1&from=&to=&res=raw\|hour\|auto&station=&kind=&metric=`: raw (a week at most) or hourly, with the events, the station's and the Settings audit's changes to that channel; no subject: the series there are. A signed-in admin only, on the hub only: closed without a verified sign-in |

Why the hub and not CloudWatch metrics: the graphs and the suggested squelch (#606) need fast range queries joined with
the Settings audit, per-transmission detail, several stations, and nothing to pay.

### Graphs, suggested squelch, shift warnings (#606)

`sizeup/cloud/metricsinsight.py` reads the store back; the hub's, admins only, nothing on the alert path.

| | |
|---|---|
| Graphs | Settings > Radios > **Signal** (`signal-panel.js`, `signal-chart.js`: small SVG charts, no library). One row above them: 6 h / 24 h / 7 d / 30 d, Raw (up to 7 d) or Hourly, a channel. FM: idle quieting p50–p90 band and max, Open / Close as running, the suggested Open, each transmission (paging: at open, and at close on the hourly view); noise opens a minute; transmissions by kind (voice, page, ID burst, noise); the 7-day distribution the suggestion comes from. AM: floor and each carrier (SNR on hover). P25: decode rate with its low–high band, control channel lost shaded, grants on uncovered frequencies. Each event (sdr, gain, squelch, unplug, back, stall, start, a Settings squelch change) a tick on top; ticks closer than 8 px are one, with the count; hover gives the detail. One y axis a chart (two measures: two charts over the same time axis) |
| Health | Settings > Station > Health: a 24 h spark (idle q90 and noise opens; AM: floor) on each channel's row and the decode rate under P25 trunk (`?view=spark`, half hours, kept 5 min); each links to its charts |
| Suggested squelch | `?view=squelch` (kept 10 min; again at once after a newer event), on the Squelch card beside Open / Close. **It never makes a channel worse: when in doubt the running Open stays and Apply isn't offered.** Window: the last 7 days, or from the channel's last SDR or gain change, or a station restart after which its dongle or gain differs from before it (a change made while the station was down sends no event of its own); back from Off (a shared dongle handed over) or plugged back in only counts on another dongle than before (or when either has no serial), so a channel handed over every few hours on the same dongle still gets one (under 24 h since: "not enough data since <event>"). A station with no floor data of the channel in the window (an old or renamed id) is left out. noise = p90 of the idle minutes' q90; Open = ceil(noise + margin), margin 3 dB. No real transmission (voice, ID burst, page; at its quieting at open) may be under it by default: when the weakest are under noise + margin, "weak traffic overlaps the noise" and the running Open stays. A raise needs 20 real transmissions and leaves none under it; a raised Close stays under the real tails' quieting at close. A lower one stays over the idle max and moves at most 2 dB a step. Chattering (noise opens' median since the last squelch change ≥ 2/min): never lower, +1 dB. 6 h after a squelch change: settling, no Apply. Close keeps the running hysteresis. Apply (admins, traffic channels) sends the Open / Close the suggestion was worked out for (its own, not what the card shows), and the hub refuses it if another runs now, if the channel's suggestion no longer offers Apply, or if it now suggests another Open / Close than the one being set; audited like an edit on the card. A station squelch event within 5 min of its restart that only puts back what ran before it is no squelch change (the station keeps the hub's squelch and runs it from its first look, so a normal restart logs none). AM: the numbers only. Paging: advisory, never Apply (set by hand, below); above its running Open only when static opens are frequent (12 a day, or chattering): over the static's p90 peak + 1 dB, at or under the guard's `open_ceiling`. Static recorded as a "page" before the static gate counts as static, never as a page (`channels.real_page`) |
| Shift warnings | Every 10 min (the hub janitor), for each event of the last 48 h (sdr, gain, squelch, unplug, back, on, start, a Settings squelch change; within 10 min: one): the 6 h after it (from 5 min after, at least 30 min of data) against the 24 h before it; neither window crosses another event, and a shift must still show from the newest event on (a dongle moved back: no warning). An SDR change with a squelch edit minutes later is still checked. FM idle q90 median up > 3 dB, noise opens a minute ×3 and ≥ 0.5 (the median of half-hour means; neither after a squelch change alone), kept voice quieting down > 3 dB (the median of half-hour medians, ≥ 3 half hours each side: a fire's hour of portables never moves it; a cable or splitter's loss, also after a restart alone: what changed while the station was down shows only as its restart; too few half hours with traffic: an info hint "level not checked: too little traffic", why on hover), transmissions an hour ÷3 from ≥ 4/h or noise key-ups ×3 to ≥ 4/h (medians of half-hour counts, against the same clock hours the day before), AM floor up > 3 dB, pages at open down > 3 dB (≥ 3 pages; windows 7 d / 72 h), P25 decode rate down > 30%. Without an event, once a day: the last 7 days' hourly medians against the 21 before. A Health hint ("FG1: idle quieting +4.2 dB since 14:05 (SDR change)", with a Chart link), never a push; "Signal shift warnings" can be muted like an alert (muted: not shown) |
| Limit | The quieting is measured against the receiver's own hiss reference, which follows the floor (`radio/fm.py`): a uniform rise of the noise moves both, so the idle quieting can read a shift as smaller than it is. The AM floor (dBFS) and the transmissions' own level (the kept voice quieting check) don't have that limit |
| Thresholds | Settings > Radios > Signal > Thresholds (`signal_metrics`, audited as Radios): margin, % real allowed under (default 0), shift dB, noise opens ×, transmissions ×, decode drop % |
| Reading | `GET /api/cad/metrics?view=squelch\|spark\|shifts` (the same admin check as the rest); `metric=` takes several, comma-separated. The rollups gained `sq_open` / `sq_close` (the squelch as running, for the hourly view's steps) |


### The paging channel's squelch: set by hand inside a guard; static opens are not pages

The paging channel (South 2) used to run its receiver's Open / Close and nothing else (a high Open mutes pages). After a
dongle swap its static could open the squelch at 9–13 dB of quieting against the default Open of 10, and each such open
became a "voice" page: a Radio row, an AWS transcription.

| | |
|---|---|
| Static gate | `App._static_open`: a paging open is static only when **no tone was heard at all** (no pair and no lone tone: `decode_tones`' sequence is empty), it has **under 0.15 s of speech** (`speech_seconds`; static measures 0.0, a short spoken "disregard" ~0.6, a 0.6 s weak word ~0.27), it is **shorter than 2 s**, and its **strongest quieting is under min(running Open + 4, 15) dB** (raising the Open never widens the gate). It is recorded as a `noise` metric only: no page, no Radio row, no speech-to-text, no incident. A continuation (a page back after a fade), a piece cut at a key-up or one with an ID burst is never static. Counted per channel and logged at most every 5 min. Constants: `channels.PAGING_STATIC_*`, `PAGING_SPEECH_S` |
| Metric kinds (#973) | Each paging transmission's metric is sorted (`App._page_metric_kind`, marked `pc`): `page`; `tones_other`, whose only content is a tone pair none of ours names with nothing said after it (a weak transmitter's periodic tone, kept with its clip and the unknown-pair learning, drawn in its own colour on Settings > Radios > Signal); `noise`, no tone and no speech (static, a silent carrier). Only `page` makes the page level, the shift check and the "Pages at open" rollups. Once 10 sorted pages are in the window, only sorted ones count, so older long unknown-tone or silent "pages" no longer drag the level down. A sorted page always counts, however short and weak (the gate already kept it: a spoken word, a lone tone); a new page keyed inside the last one's continuation window with tones of its own is a page's own opening, never a continuation, in the metrics |
| Open / Close | Settings > Radios > Squelch, admins only (`POST /api/cad/settings/squelch`), audited as Radios (who, when, old → new). Paging takes Open and Close only (Min stays the receiver's). Open alone keeps a Close set before while it still fits, else Open less the default hysteresis (under the tails' ceiling), but never under the Close running now and always under the Open. Empty Open or Default: back to the receiver's |
| Guard | `Settings._paging_guard`, from the hub's signal metrics for the channel (`Insight.paging_levels`: the last 7 days, or since its last SDR or gain change). **Only a raise is checked: lowering (or keeping) the Open is always allowed** (a too-low Open costs static rows, which the static gate drops; a too-high one costs pages). A raise needs an Open ceiling, and Open ≤ `open_ceiling` = min(the weakest toned page at open, their median − 6) − 3 dB. Toned pages: `tn` 1 (a tone pair or a lone tone heard, any department), pooled across every station that reports the channel (one with a few weak ones pulls it down; a station with none, such as an id seen once, changes nothing). Never a voice-only key-up (`tn` 0), `tones_other` or a continuation. Held, left out: measured against a hiss reference relearned from a carrier (6 dB or more under the channel's own) *and* with a body 10 dB over the others' ceiling. The minimum, not a percentile: one real weak page is never voted out. No ceiling, so no raise over the running Open (or the default), while: page records with no `tn` at all are in the window (a station from before the flag, and the 7 days after it updates: a week's weak pages never drop out because a few hours of strong flagged ones arrived); under 24 h since an SDR / gain change; over 10 % of the toned pages held; under 10 toned pages. The refusal names the weakest page and the real span: "Open 13 dB is over 4.5 dB: the weakest page in 7 d opened at 7.7 dB (14:05); pages could be missed". A raise is also at most +3 dB a day (below). Close (when raised over the running one) ≤ `close_ceiling` = every page's quieting at close, p10 − 3 dB. Warnings, never refusals (`guard.warn`, the card must show them): an Open under the idle max + 2 dB; a raise that stops recording tone-only signals none of ours (the 990 Hz beacon). An import is held to the same guard |
| Raises | At most +3 dB over the lowest Open of the last 24 h (the channel's audit rows, read by key; a row with no Open of its own, as an import's has no old value, counts as the receiver's default). The refusal says until when ("Open up to 13 dB until 14:05 tomorrow"). The metrics only hold pages that opened the squelch: after a raise the weak ones under it are gone, and the next ceiling would be higher. Steps a day apart keep each raise checked against pages heard at the Open before it |
| Warning | On the card, an Open input running within 6 dB of the pages' median is amber; the guard and the levels are on its hover |
| Station | Sent with the channel choices (`set_channel_prefs`' squelch) and applied on the running receiver at once, the other channels untouched. Only to a station whose status says `channels.squelch_paging_ok`; an older one is sent the traffic channels' squelch only, and the card says "update it to apply the paging squelch" |

## Where the hub's CPU goes (#425)

`sizeup/perf.py`, the hub only. Three parts, none of them an AWS change:

- **By thread, always on.** Once a minute each thread's CPU time is read from the kernel
  (`/proc/self/task/<tid>/schedstat`, else `.../stat`) and added to its *group*: the thread's name with whatever was
  made at run time cut off (`ntfy-<topic>` is `ntfy`, `stream-<camera>` is `stream`). Request threads are `http`
  (each reports its own CPU as it ends), the state streams `http-stream`. An hour of minutes is kept, and the sums
  since the start. With it: memory, threads, open files, the garbage collector's count and time, and how many things
  the main in-memory lists hold (`HubApp._perf_sizes`). Each answered request's CPU goes to its route: the family is
  made from the route that matched (the server's own paths and regexes), so only the words a route spells out stay and
  every id, slug and file name is `:id`; a request that was refused or found nothing is only `(refused)` /
  `(not found)` / `(error)`, whatever was asked. At most 400 families; the one unused the longest makes room.
- **A profile on demand.** `POST /api/cad/perf/profile {"seconds": 30}` (1 to 120 s, `"hz"` 5 to 100, default 25):
  a thread reads every thread's stack, but counts a stack only for a thread whose CPU clock moved in the 1 ms
  before *and* the 1 ms after it was taken, so the ~50 threads asleep in a wait count nothing. Each group's total is
  then set to the CPU it really used meanwhile. The answer: CPU by thread (`caught`: how many times it was seen
  computing: few means its split by function is rough), by function (`self`, `cumulative`), by line, and `folded`
  (`thread;caller;...;function microseconds`, for flamegraph.pl or speedscope). One at a time (409), a rest of 30 s
  after each (429), at most 4000 stacks of 48 frames. Over 60 s the answer is 202 at once and
  `GET /api/cad/perf/profile` has the result (`?format=folded`: the stacks as text). **It is not free**: every sample
  reads every thread's clock twice, about 3.7% of one core at 50 Hz on a laptop, so expect around a tenth of the task's
  1 vCPU while it runs at the default 25 Hz (twice that at 50). Its real cost is in each answer (`overhead`) and in
  the log (`perf profile: ... overhead=1.9% of 1 core`).
- **A line an hour** in the log (CloudWatch), and one 5 minutes after the start to compare with:
  `perf 1h: cpu=41.2% of 1 vCPU top[broadcast=12.3 http-stream=8.1 ...] gc=0.8% rss_mb=412 threads=53 fds=88 up_h=5.0`
  The top 8 thread groups, as shares of the task's CPU (ECS says how much that is; else of one core).
- **A slow state build** (the hub), a line when one takes 0.5 s or more, at most one every 20 s (`more=`: those not
  said): `slow build: cad up=8.5s wait=0.0 build=8.5 cpu=2.1 top[sources=5.9 footprints=1.2]`. `wait` is for the build
  before it, `cpu` its own thread's; the parts are fixed names (`sizeup/timing.py` `lap`). And `push look: waited 1.2 s
  for the street lists`, over 0.2 s.
- **Audio lag** (#986), a line after it whenever a clip came in the hour:
  `lag 1h: county[n=120 dur=4.1/9.0 air_hub=8.2/13.6 end_hub=0.6/1.2 audio=8.2/13.6 play=13.3/30.6 played=40] paging[...] ...`
  Seconds, median/p90, by source kind (`county`, `mrrs`, `p25-other`, `paging`, `airband`, `fm`; never a channel,
  talkgroup or id): `dur` the clip's length (end - air start), `air_hub` air start → event applied on the hub,
  `end_hub` clip end → event applied (the upload itself), so `air_hub` is `end_hub` plus about `dur`, not a transit
  gap; `audio` air start → its audio stored (playable), `play` air start → the first `GET /api/audio/<id>.wav` (once
  per clip, within 2 min of playable; includes the player's queue, so an upper bound). The air start is the event's
  `start`, else the epoch ms its id ends with. The card's columns: Length, Air→hub, End→hub, Air→playable, Air→first play.
  Over 10 min (an outbox backlog) is `late`, never in the percentiles. The newest 512 per kind and stage, 4000 clips
  remembered. Also `lag` in `GET /api/cad/perf` and the "Audio lag 1 h" table under Hub CPU.

Admins only (`ADMIN_READS`, `WRITES`), on Settings > Station > Health ("Hub CPU": threads now / 1 h / since start,
"Profile 30 s"). Nothing in any of it but thread groups, function names, file:line and path families.

**Reading it.** A thread whose "Now" is above its "Since start" has grown with uptime; the hourly lines show the
same per thread, hour on hour (`GET /api/cad/perf` → `hours` keeps 72 of them, with the sizes at each). In a
profile, time inside one C call is its Python caller's: `Store.q` is SQLite, `compress` zlib, `Perf._gc` the garbage
collector. `(short bursts, not caught)` is a thread that used CPU but was never seen computing.

## The hub's storage

Everything the hub keeps is SQLite under `SIZEUP_STATE_DIR`, so Litestream can replicate it:

| file | holds |
|---|---|
| `cad.sqlite` | the CAD: events, units, run cards, dispatch log, settings and their audit, radio registry, communications log and its change log, phone and airport pre-alerts, alarms, the activity log, attachment records and their audit, pre-plan points and site-document records, intel events |
| `hub.sqlite` | the monitor: incidents, transmissions, pages (one row each, written only when changed), and the station events applied so far |
| `audio.sqlite` | received clips ([Audio retention](#audio-retention) below) and the dispatch audio (Polly's or the station's; kept with the dispatch log; unused previews a day). With `SIZEUP_AUDIO_BUCKET` (#414): their metadata only, the bytes in S3 ([Audio in S3](#audio-in-s3-414)) |

Beyond the three files:

| Where | Holds |
|---|---|
| The backups bucket (`LITESTREAM_BUCKET`, prefix `LITESTREAM_PATH`) | Litestream's replica of each file (`<db>.sqlite/`), the lock `leader.json`, the replica watch's record `replica-watch.json`, the map caches (`cache/`); and, under their own prefix `preplan-docs/`, [site documents](#pre-plan-points-and-site-documents-456-459). Versioned: old versions go after 30 days |
| The audio bucket (`SIZEUP_AUDIO_BUCKET`) | clip and dispatch audio bytes ([Audio in S3](#audio-in-s3-414)). Not versioned |
| The attachments bucket (`SIZEUP_ATTACHMENTS_BUCKET`) | [incident attachments](#incident-attachments-323). Versioned, Object Lock |
| EFS at `/data/dvr` | the camera DVR's 12 h ([Shared storage](#shared-storage-12-h-of-our-response-area-322)) |
| The task's own disk | the standby's copies (`/data/standby`), the leader's check copies (`/data/.replica-check`), `dispatch-audio/`, `audio-cache/`, the map caches: gone with the task |
| CloudWatch Logs | `/ecs/sizeup-hub` (the hub's own log), `/sizeup/station` ([Station logs](#station-logs-cloudwatch)), `/sizeup/stt-worker` (the GPU workers') |

The hub has no `captures/`. Dispatch WAVs are also cached in `dispatch-audio/` on the task's disk; after a
redeploy they're served from `audio.sqlite` (or its S3 bucket).

**The map caches** (#229, `sizeup/cachesync.py`) are files beside them, fetched from their sources; each is
kept gzipped in the same bucket, `s3://$LITESTREAM_BUCKET/$LITESTREAM_PATH/cache/<file>.gz`:

| file | holds | uploaded |
|---|---|---|
| `gis/<key>.geojson` | a county GIS layer and what it was fetched with (its `lastEditDate`, newest edit, ids left out) | within a minute of a (re)download |
| `gis/checks.json` | when each layer was last looked at, and how (unchanged / incremental / full) | at most every 10 min |
| `roads511.json` | each highway provider's camera list, incidents and signs | at most hourly (it is saved on every events read) |
| `roadprojects.json` | road projects & closures | at most hourly |
| `trains/static.json`, `trains/points.json` | Metro-North's stations and line; the reporting points learned | at once; at most hourly |
| `trains/traintime_routes.json` | Metro-North route lines from MTA TrainTime, clipped to the area (#362) | at once |
| `trains/rail_assets.json` | Metro-North's numbered tracks, catenary poles and mileposts in the area (#371) | at once |
| `aircraft/faa_registry.sqlite` | the FAA registry as built (~weekly) | at once |

On start (in the background after the CAD serves, #251: `App.start_layers` → `_load_layers`, before the
providers start and read their caches again) every copy whose file is missing is fetched (six at once, 45 s at
most in all; the rest are fetched from their sources as before). Afterwards a thread looks at the files every
minute and uploads one whose sha256 isn't the one last uploaded or restored; those sha256s are kept in
`cachesync.json` in the state dir, and a file this process knows nothing about is first compared with S3's
copy (its gzip is made the same way each time, so its MD5 is the plain ETag the listing gave): unchanged, it isn't
sent. A failed upload is logged and tried again later (5 min doubling to 6 h), never fatal. Credentials: the task role, signed with
`sizeup/aws.py` (no boto, no keys). The task role's `backups` policy (`sizeup-aws/2-iam.sh`) already allows
`s3:GetObject` / `s3:PutObject` on every key of the bucket and `s3:ListBucket` on it: **no IAM change**. Off
without `LITESTREAM_BUCKET` (compose, a Mac) or with `SIZEUP_CACHE_S3=off`: the caches are then local only.
Camera snapshots and the weather's radar tiles are not kept (minutes old at most, fetched again at once).

### How often the replica is written

**Durability.** A deploy or any clean handover loses **nothing**: the draining leader asks Litestream for a sync of
each file (`litestream sync -wait`), which reads the WAL and uploads everything at once, and releases the lock with
those exact positions; the new task catches up to them before it promotes anything. A hub that is **killed** (a
crash, an OOM, a fence, the host gone) loses what it wrote since Litestream's last *successful* sync: **up to
~30 s while Litestream is healthy** (it was ~1 s). It can be more: after a sync error (S3 unreachable or refusing,
the disk full) Litestream waits one interval more, then twice that, and so on up to 5 minutes between tries, for
both the read of the WAL and the upload; and while Litestream itself is down (it exited: the supervisor starts it
again after 2 s, doubling to 60 s) nothing is replicated at all. Neither loses anything by itself: the next sync
that works carries everything. Only a hub killed in that stretch loses that much.

**Why.** Every object Litestream writes to S3 and every listing it makes is a billed request (S3's
"Requests-Tier1": PUT and LIST). At Litestream's defaults it read each database's WAL every second and uploaded one
small file per read that found changes, around the clock, for three databases, and listed the replica every 15 s
whether anything had changed or not: the hub ran at about 200,000 such requests a day. Measured against a counting
stand-in for S3 (two databases written all the time, one idle, 640 s from a fresh start): 1,287 PUTs and listings
at the defaults (174,000 a day), 163 with the settings below (22,000 a day; start-up aside, about 12,000).

**What is set** (`deploy/hub/litestream.yml`; Litestream 0.5.18, read from its source and measured):

| key | value | default | what it does |
|---|---|---|---|
| `monitor-interval` (each database) | `SIZEUP_LITESTREAM_SYNC_S` s (30) | 1 s | How often Litestream reads the WAL into a new L0 LTX file. **This is the cadence**: one file, one PUT, per read that found changes. |
| `sync-interval` (each replica) | 1 s | 1 s | How soon a finished LTX file is uploaded. Left alone on purpose: every L0 file is uploaded, one PUT each, whenever this fires, so raising it saves nothing (measured: 61 uploads in 65 s at `sync-interval: 30s` alone, 65 at the defaults, 3 with `monitor-interval: 30s`) and would add its length to what a crash can lose. |
| `levels` | 5 min, 30 min, 1 h | 30 s, 5 min, 1 h | L0 files are merged into L1, L1 into L2, L2 into L3. At 30 s an L1 file would be a copy of each L0 file, and each merge costs a PUT and three or more listings. |
| `l0-retention-check-interval` | 5 min | 15 s | Looks for merged L0 files older than `l0-retention` (5 min, the default: the followers read L0). Two or more listings per database each time, changes or not; L0 files are also cleared after every L1 merge. |

Unchanged: a full snapshot of each file daily, kept a day (with every level's files since it). A restore, a
follower and the takeover's plan read whatever files are there, of every level, so replicas written before this
and after it restore alike, and an older image can follow and restore a replica this one wrote. Restoring to a
moment in the past (`litestream restore -timestamp` / `-txid`) lands on a file boundary: every 30 s for the last
5 to 10 minutes, every 5 minutes before that (it was every second, then every 30 s).

`SIZEUP_LITESTREAM_SYNC_S` (whole seconds, 1 to 300) is set to 30 in the image (the `Dockerfile`'s `ENV`, so every
process in the container has it: Litestream refuses a config whose interval is empty), defaulted again by the
entrypoint and checked by the supervisor (not a number: 30, said in the log). Put it in the task definition's
environment to change it: no code change. Smaller: less lost in a crash, more requests (about 2,900 PUTs a day per
database at 30 s, 86,400 at 1 s).

**Nothing in a handoff waits for the 30 s** (`sizeup/handoff.py`; `tests/test_litestream_takeover.py` runs a drain
and a takeover against the real Litestream with this very file):

| step | how it gets its answer |
|---|---|
| The takeover's two confirms (Litestream's first position of each promoted file; again after the migrations) | `litestream sync`: Litestream reads the file and its WAL when asked. Its budgets (120 s a file, 150 s in all) are for a big file's snapshot. |
| The drain's last sync (45 s in all) | `litestream sync -wait`: reads the WAL and uploads every file not in S3 yet before it answers. |
| The standby's catch-up | Its followers ask S3 every second (`-follow-interval 1s`), whatever the leader's cadence; the release's positions are in S3 before the lock says so. |
| A retake | The replica's position is read (`restore -dry-run`), Litestream confirmed with `litestream sync`. |
| Litestream started again under the serving app (it exited) | Asked for a sync of each file at once; by itself it would first read the WAL a whole interval later. |
| A first lock ever in a bucket | The one real wait: 40 s (above), because a writer from before the lock can't be asked. |
| The fence (20 s to stop writing, 35 s before anyone takes over) | Nothing to do with Litestream's cadence: the app and Litestream are killed. |
| The replica checks ([below](#replica-checks)) | The followers poll at their own interval and apply whatever is there; nothing compares a replica's age in seconds. |

**By hand.** Any `litestream ... -config /app/deploy/hub/litestream.yml` needs `SIZEUP_LITESTREAM_SYNC_S` in its
environment, like `LITESTREAM_BUCKET` / `LITESTREAM_PATH` / `LITESTREAM_REGION` (a restore too: the whole file is
parsed). The image sets it; anywhere else: `SIZEUP_LITESTREAM_SYNC_S=30 litestream restore ...`. Without it
Litestream stops at once with a YAML error about the duration `s`.

**A canary in the log.** Litestream reads a database for the first time at its first tick, 30 s after it starts,
unless it is asked sooner; the supervisor always asks (`litestream sync`: at a takeover, a retake, and after it
starts Litestream again). Litestream's `timeout waiting for db initialization` (repeated by the supervisor as
`handoff: LITESTREAM NOT READY`) therefore means a database sat unreplicated for 30 s after a start: something
started Litestream without asking. Worth a CloudWatch metric filter beside "replica check FAILED".

**What a standby costs.** A follower that finds no new L0 file looks through every other level too (nine or more
listings instead of one). With the leader writing every 30 s that is most of a standby's one-second polls: a few
thousand listings per deploy (a few cents), only while a standby runs.

### Litestream started again under the app

**The hazard** (found in review of #522, in Litestream 0.5.18; it was there at the 1 s cadence too). While
Litestream runs, its read lock keeps SQLite from restarting the WAL past what Litestream has read. If Litestream
exits while the app serves (a crash, an OOM kill, even a clean SIGTERM), that lock is gone: the app's autocheckpoint
moves the frames written meanwhile into the main file and the WAL starts again from its beginning. A Litestream
started then can find the frame it last read still lying in the WAL file, past the new and shorter WAL, conclude
that nothing was missed (`verifyWithExecutor` / `detectFullCheckpoint`) and carry on from the new WAL's start
**without a snapshot**. Every page written in the gap is then stale in the replica for good, and nothing says so:
`integrity_check` of a restore is ok, `litestream sync -wait` answers 0, no error is logged. Removing Litestream's
state (`.cad.sqlite-litestream`) does not help.

**The rule: TRUNCATE before Litestream is started again.** Before the supervisor starts Litestream again on files
the app has open (`sizeup/handoff.py` `_restart_litestream`), it runs `PRAGMA wal_checkpoint(TRUNCATE)` on each
(a short-lived connection, a busy timeout, tried again while a reader or writer is in its way, 20 s in all) and
goes on only when it completed (busy 0). After that the WAL is empty, or its frame at the offset Litestream
remembers carries a new salt; either way Litestream's first sync of the file is a **full snapshot** in the same
chain of files the followers apply. Litestream 0.5.18 has no command to force a snapshot from a running
`replicate` (`-force-snapshot` is for `-once` only and writes a snapshot-level file that followers don't apply);
this is the way. Then Litestream is asked for a sync at once.
`tests/test_litestream_takeover.py` kills the real Litestream under an app, lets the WAL restart, and compares a
restore with the live file: it fails without the checkpoint.

**When the checkpoint can't be done** (20 s of a reader or writer in its way): Litestream is started all the
same, since no replication at all is worse, and the file is **suspect**:

* the log says `WARNING: REPLICA UNVERIFIED` and `replica check FAILED: not verifiable` (the CloudWatch filter's
  words); a status push "Replica not verifiable: cad.sqlite" (4); Settings > Station > Health > Replicas shows the file as
  **unverified**, whatever its last check said (a stale page passes `quick_check`), with a critical alert;
* the supervisor tries again every minute (doubling to 10 min): Litestream stopped, the checkpoint, started. Once
  it completes: "Replica OK again";
* at a drain, with the app stopped, nothing can be in the checkpoint's way: Litestream is stopped, the file
  checkpointed, Litestream started, and its `sync -wait` uploads the snapshot before the release;
* a file still suspect after that: the release is **unclean** (no positions, the old task never takes it back,
  "Hub released unclean"). The next task serves what the replica has; what was written in the gap can then be
  missing, and the record says so ("took over from a replica not verifiable ...").

**Every restart is said.** Each time Litestream is started again under the serving app: a status push "Hub
Litestream restarted" (4, its own slot) and a line in Health's Replicas row, also when the checkpoint was done and
nothing is wrong: it should never happen, and it is the moment to look.

**Where Litestream is started, and on what:**

| where | the files | safe because |
|---|---|---|
| A takeover (`_start_writer`) | just promoted, untouched (checked: no `-wal`, the same size, mtime and header), no Litestream state | its first sync is a snapshot of each file |
| While serving, after it exited (`active`) | the app is writing them | **the TRUNCATE rule above** |
| A suspect file's retries, and the drain's (`active`, `_heal_at_drain`) | as above; at the drain nothing has them open | the TRUNCATE itself |
| A retake of our own release (`_retake`) | exactly as Litestream left them: the app had exited before its last sync, and nothing ran since | nothing was written that it didn't read; a release with a suspect file is unclean and never taken back |
| A retake after a taker's pristine release (`_retake`) | our own, with nothing open | checkpointed (TRUNCATE) and Litestream's state removed: a snapshot |
| `tools/reseed_replica.py` | a copy in a scratch folder, no state | a snapshot |
| The followers (`restore -f`: a standby's, the replica checks') | they only read the replica | they never write it |

### Audio retention

`audio.sqlite` and its S3 bucket (the hub; `sizeup/cloud/hub.py` `_audio_retention`, `hubstore.py`
`AudioDb.prune_clips`), every 10 min, the first 2 min after a start (never before the hub serves: it took 3-4 s of each
takeover). Its look-ups in `cad.sqlite` read on a connection of their own (`Store.look`), so no page waits for them; a
pass over 1 s logs `hub: cleanup took N s`. **The defaults** (`[storage]`, #251; the policy itself is #46's, to be settled
with the department):

| what | kept | setting |
|---|---|---|
| a clip on no event | **30 days** on the hub (12 h before #414), or its channel's / talkgroup's days | `audio_keep_hours = 720` (`deploy/hub/config.hub.toml`); **Settings > Platform > Storage > Audio retention** (#414) |
| a clip that is a record: on a CAD event (any link: unit, dispatcher, airport, manual, page), with an alarm, or with the emergency button / an emergency window's keep | **365 days**, or its channel's days if longer | `audio_keep_event_days = 365` (0..400; 0 = forever, in S3 the bucket's 400-day hard max) |
| a clip whose transcript an admin corrected (`stt_corrections`, below) | a record like the row above, while **Keep corrected clips** is on (the default) | **Settings > App > Console > Records > Transcript corrections** |
| a clip on an incident | its copy in the attachments bucket: until an admin deletes it ([Incident attachments](#incident-attachments-323)), whatever this says | |
| dispatch audio (with the dispatch log) | forever (unchanged); unused previews as long as the clips (30 days; the task's disk copy a day) | |
| the size cap `[cloud] audio_max_mb` (500) | the bytes **still in `audio.sqlite`** (all of them without S3): drops the oldest clips **that aren't records** only; records over it are kept and the log says so | |

**Per channel / talkgroup** (#414, Settings > Platform > Storage > Audio retention, admins; `POST
/api/cad/settings/audio_retention`, audited as System): a default and a number of days (0.5 to 365) for any channel
(`FG1`, `South 2`, `HPN Tower`) or talkgroup (`tg:307`); a talkgroup's own beats its channel's, which beats the
default, which beats `audio_keep_hours`. The card lists every channel and talkgroup with clips kept (count, size).
Each clip's retention is worked out **at every prune** from its own channel and talkgroup (stored with it), so a
change applies to the clips already kept (retroactively), at the next pass: shorter deletes the older ones,
longer keeps what is still there. Clips from before #414 are given their channel once (from the hub's transmissions,
pages and the CAD's radio log); the few that can't be named keep the default. Until `SIZEUP_AUDIO_BUCKET` is set the
30 days are bounded by the size cap (500 MB of clips in `audio.sqlite`, about a day): the oldest non-records go first.

**Transcripts and metadata have their own retention, never shorter than the audio** (#414): a clip's transcript,
talker, radio ID, rig and channel are in the CAD's radio log (`cad.sqlite` `radio_traffic`, `sizeup/cad/comms.py`
`prune`, run at start and with the hub's audio retention every 10 min). The same card sets their days, a default
(**365 days**; 90 before #414) and per channel / talkgroup (`POST /api/cad/settings/transcript_retention`, 1 to 3,650
days, audited as System, retroactive). A row goes once older than **the longer** of its transcripts' and its audio's
days, so a transcript can outlive its audio but never goes first. A record (an emergency, a keep, an alarm) is kept as
long as the audio bucket keeps any clip (400 days); a transmission linked to an event, with its links, always. A row
whose audio is gone shows **"Audio expired"** (a dash in place of the play button). The hub's monitor history
(`hub.sqlite`: the live display, `[storage] keep_hours`, 24 h) is the display, not the record: unchanged.

**A corrected clip is a keeper** (#487, the corrections side of #428; `sizeup/cad/sttfix.py`). An admin corrects a
transmission's transcript from its "⋯" menu on the Radio page (**Correct transcript**: the words as said, tagged
spans, Reference). The corrected audio with its text is the speech-to-text training and evaluation set, so while
**Settings > App > Console > Records > Transcript corrections > Keep corrected clips** is on (the default; `POST
/api/cad/settings/stt_corrections {action: set, key: keep, value}`, admins, audited as System):

- the transmission is **never pruned** from the radio log, whatever its channel's transcript retention
  (`Comms.prune`), like one linked to an event;
- its audio is **a record** (`Comms.kept_for_events`): kept as a clip on a CAD event is (`audio_keep_event_days`,
  and never dropped by the size cap). In S3 the bucket's 400-day hard max still applies: longer needs #428's bundles.

The card shows how many corrected clips are kept. Switched off, a corrected transmission and its audio go by their
channel's retention again at the next pass (retroactively), and the correction goes with its transmission (`ON
DELETE CASCADE`). An admin's **Delete** in the dialog removes a correction at once; its clip is then an ordinary one.
This holds for another system's (police) transmissions too: a corrected one is kept past its tier's retention.

The corrections live in `cad.sqlite` (`stt_corrections`), keyed by the clip id (`traffic_id` = `radio_traffic.id` =
#428's `clip_id`), not in `hub.sqlite`: the transcripts they correct and both prunes' decisions are there. The table
is created `IF NOT EXISTS` at open (no schema bump, no backfill). Saves and deletes are admin-only, fenced (a task
that is not the leader answers 503) and in the Settings audit log under the admin, with counts only: never the
words nor a hash of them; a correction of another system's transmission is redacted there for a reader without a
verified sign-in. They leave the hub only through the admin-only JSONL export (`GET
/api/cad/stt/corrections.jsonl`: #428's line shape plus `system`, `service` and `correction.based_on`; past 50,000
clips it says so and `?since=` continues), which is recorded in the person's activity.

**What it costs**: the card's first line is what is kept now: the live audio (clips, GB, its S3 Standard storage a
month at $0.023/GB), the transcripts (rows) and the incident audio (radio clips copied to incidents' attachments:
count, GB, a month), so it shows when it gets expensive; the uploads (~$1 a month) are in the hover.

**Format**: the clips are kept as the station sends them, WAV (8 kHz mono 16-bit PCM, uncompressed). The card's
`Format` (`_format` in the same settings section, admins) accepts only `wav` for now: it is where a lossless (FLAC) or
lossy (Opus) encoding would be chosen once one is written.

**Keeping longer**: the Settings maximum (365 days) and the bucket's lifecycle hard max (400 days on clips) stay
consistent. Retention beyond about a year will go through the daily-bundle archive (#428) into S3 Glacier Instant
Retrieval or Deep Archive, not per-clip lifecycle transitions (at ~50 KB a clip, per-object transition and storage
minimums cost more than they save).

Deletes go `audio_prune_batch` rows (200) per transaction with a short pause between, so the station's clips
and the players never wait on a long write lock; outside the off-peak hours (`audio_offpeak = [2, 5]`, 2-5 am
New York time) at most 10 transactions a pass, the backlog left to the night. Free pages are handed back to the
file system (`PRAGMA incremental_vacuum`, 128 pages at a time) only off-peak, and only in an `audio.sqlite`
made with `auto_vacuum = INCREMENTAL` (every new one since #251). An older file keeps `auto_vacuum` off: turning
it on takes a whole `VACUUM` (a long lock and a full copy through Litestream), which is never done by itself;
its free pages are reused by new clips instead, so it stops growing once the retention is in steady state.
With S3, once every row's bytes are out, that older file is rewritten small once (below).
Nothing here runs anywhere but in the hub, on its own schedule; the tests use their own files.

### Audio in S3 (#414)

`sizeup/audiostore.py`, `hubstore.py` `AudioDb`. With `SIZEUP_AUDIO_BUCKET` set, the bytes of every clip and the
dispatch audio live in a private bucket (sizeup-aws `18-audio-storage.sh`: Block Public Access, SSE-S3, TLS only,
versioning off), under `audio/<clip|dispatch>/<yyyy>/<mm>/<dd>/<id>.wav` (the clip's own UTC date, so a key never
changes). `audio.sqlite` keeps one row each: kind, channel, talkgroup, at, duration, bytes, key, ETag (the MD5),
`stored` (`db` | `store`). The format is unchanged: the WAV as the station sent it (8 kHz mono 16-bit PCM, 57.6 MB
per hour of speech; measured 2026-11-10: ~8,600 clips and ~385 MB a day, ~3 s each). Without the variable: as before,
the bytes in `audio.sqlite` (`SIZEUP_AUDIO_DIR=<folder>` puts them in a local folder instead, for a dev hub).

* **Writes never wait on S3**: `put()` writes the row with its bytes (`stored = 'db'`) and wakes the
  `audio-uploader` thread, so a page or a transmission is never held up by S3. **`audio.sqlite` is the spool**
  (Litestream has it: a crash or a handover loses nothing). The uploader (leader only, the fence; one at a time) moves
  the rows still holding bytes, newest first (20 a round in the day, 200 off-peak; at once when woken, else every
  5 s; 5 s doubling to 5 min after a failure): PUT (SSE, Content-MD5, the SHA-256 checksum), then switches the row to
  its key (`wav = x''`) only once the object is there and only if the row still holds those very bytes (a
  compare-and-set: a station resending the clip with other bytes meanwhile keeps the row `db`, uploaded next round).
  A crash between the PUT and the switch leaves the row holding its bytes; the next round PUTs the same key again
  (idempotent). A row never points at nothing.
* **Reads**: the newest clips from memory (16 MB) — so speech-to-text, re-runs and the "both" comparison read a clip
  the moment it arrives — then a row still holding its bytes, then a disk cache of recent clips (`state/audio-cache/`,
  256 MB, least recently used out by file mtime, so the order holds over a restart; lost at a deploy), then S3 (a 15 s
  timeout, then cached). `AudioDb.get` / `has` / `note` and `HubApp.clip` / `has_clip` keep their names. Reads go
  through their own read-only connections (WAL), so they never wait for the prune. When S3 can't be read, a player
  gets "no audio" for now, and **the incident attachments copy gets an error** (`get(..., strict=True)`, a
  `StoreError`): it is tried again later and never stored as "no audio kept". **Playback goes through the hub only**
  (`/api/audio/<id>.wav` behind Cloudflare Access): no presigned or public URLs, the bucket's name never leaves it.
* **S3 errors**: the task role may list the bucket, so a missing key answers 404; a 403 is an error, never "not
  found", and only an expired or invalid token (`ExpiredToken`, `InvalidToken`, `TokenRefreshRequired`,
  `InvalidAccessKeyId`) makes the credentials be fetched again.
* **Deletes**: the retention works out every clip's cutoff in SQL (one `CASE` over talkgroup and channel, the same
  precedence as Settings), reading the clips 5,000 at a time by index, only the due ones coming back. It deletes the
  objects first — every key a row names, a `db` row's too (its bytes may have been uploaded before a crash) — in
  `DeleteObjects` calls of at most 1000 keys, then the rows whose objects S3 confirmed gone (an answer that isn't a
  `<DeleteResult>` counts as nothing deleted; a refused key keeps its row), `audio_prune_batch` rows a transaction.
  **Nothing is ever deleted from the store without a real lease** (the hub's fence, ours and fresh): a hub without
  its supervisor (compose, a Mac with the bucket set) keeps every clip whatever its retention, and says so. A clip
  whose object is really gone (S3's `NoSuchKey`) plays as "no audio" and its incident copy is saved with the
  transcript only (not retried forever; one summary line in the log); any other error is retried, and a store that
  refuses reads (`NoSuchBucket`, `AccessDenied`, another 404) is said loudly in the log as a setup error.
* **Orphans**: once a night (off-peak) the leader lists `audio/clip/` (ListObjectsV2) and deletes clip objects a day
  old that no row names (a crash between a delete's two halves, a rollback's prune). Never dispatch audio, never a
  date folder older than the oldest clip `audio.sqlite` knows (the lifecycle's), never an object uploaded within an
  hour of the newest clip it knows (a restore a little behind), never a key a row names, and never a clip whose id the
  rest of the hub still knows (the CAD's radio log, the monitor): that one's row is **made again** from its key and
  what is known (channel, when), so it plays and its retention applies. Only with a
  real lease held 24 hours already and the migration done. It looks first, over the whole listing: more than 200
  orphans, or more than 2 % of the clip objects looked at (at least 20), or no clip rows at all, and **nothing is
  deleted**: the log and the status topic say so (an empty, old or wrong `audio.sqlite` would otherwise empty the
  bucket). Each batch is looked at again under the uploader's lock before it goes.
* **The bucket's lifecycle**: a **hard max of 400 days** on `audio/clip/`. Settings allows at most 365 days per
  channel, and `[storage] audio_keep_event_days` at most 400 (the config refuses more); `0` (forever) is forever in
  `audio.sqlite` only: in S3 the lifecycle still ends it at 400 days, and the hub says so at start (the incident's
  copy is kept until an admin deletes it, in its own bucket). Dispatch audio has none (kept with the dispatch log; its orphans
  stay: the sweep never touches them). Incomplete uploads aborted after a day. No cheaper storage class: at ~50 KB a clip,
  Standard-IA's 128 KB minimum and 30-day minimum would cost more than they save.
* **The migration**: the rows from before #414 are the uploader's backlog, moved by the leader only, throttled as
  above (the ~4,400 clips of a typical 12 h: ~20 minutes in the day). Resumable at any point: the state is the rows;
  a handover mid-upload leaves at most one object PUT twice (same key, same bytes). Clips already past their
  retention are pruned, not uploaded. Once no row holds bytes, an `audio.sqlite` from before #251 (`auto_vacuum`
  off) is rewritten once, off-peak, when that is worth it (at least 32 MB free and at least as much free as live),
  with `auto_vacuum = INCREMENTAL`; from then on its free pages go back by incremental vacuum.
* **Size at scale** (synthetic, metadata only): **30 days of every channel (260,000 clips)**: 49 MB, opened in 0.14 s
  with no per-row memory (`has()` keeps only the ids it saw lately: 5 µs for any other); a full prune scan 0.7 s, one
  that deletes 22,000 clips (a channel cut to 10 days) 1.7 s, the Settings counts 0.5 s; peak RSS of the benchmark
  68 MB. **A million clips**: ~190 MB, a full scan 5.4 s, deleting 85,000 9.5 s, the counts 1.6 s (kept 5 min). Both on
  their own connection: a `put()` + `has()` meanwhile 0.4 ms (max 5 ms). With the 30-day default and no shorter
  override the scan only reads the clips older than 30 days.
* **Rollback**: the columns are added with `ALTER TABLE` (defaults), so the release before #414 opens the file, its
  inserts (five named columns) still work and it reads a row in S3 as a clip with no audio (`wav` is `x''`: a 404
  "no such clip", never a crash). Its own new clips go into `audio.sqlite` as before; rolled forward again, they are
  migrated like the rest. While rolled back, its retention deletes rows but not their objects: the orphan sweep (once
  rolled forward) and the lifecycle's hard max remove those. To roll back for good, accept that clips already in S3
  don't play on the old release.
* **Costs** (us-east-1; measured over 7 days to 2026-11-10: ~6,700 clips and ~300 MB a day, busier evenings ~385 MB):
  at the **30-day default** ~9-11.5 GB stored, **~$0.21-0.27/month**, plus PUTs ~200-260k a month, **~$1.00-1.30**: about
  **$1.50 a month** in all; at a year for every channel ~110-140 GB, ~$2.50-3.20/month; GETs
  (playback that misses the cache), the nightly listing and deletes: pennies / free. Today: Litestream keeps ~4.7 GB
  for `audio.sqlite` (its levels and a 270 MB snapshot, ~$0.11/month) and a cold restore or a standby has to bring
  ~270 MB back; with S3 the file holds only metadata (49 MB at 30 days of every channel). **Every clip still passes
  through `audio.sqlite` and Litestream's WAL once** (it is written there first, the spool, then uploaded and its pages
  reused): ~300-385 MB a day shipped as before, but no longer kept in the snapshots and levels.
* **The radio log at a year** (the transcripts' default): `cad.sqlite` grows with it, about 4× the 90 days it kept
  before: ~2.4 million transmissions, roughly 0.8-1 GB (synthetic rows: ~310 bytes each; the real ones a little more).
  The standby follows it continuously, so a handover only applies the last changes; a cold restore of ~1 GB from S3
  (267 MB took 6-23 s) is about 30-90 s, well inside the 600 s limit. Its prune: one indexed query per channel /
  talkgroup group, 500 rows a transaction: a million rows' first prune (278,000 deleted) 18 s with a CAD write
  meanwhile at most 83 ms; a pass with nothing due, a few ms.

**Deploy** (done: `SIZEUP_AUDIO_BUCKET` is in `deploy/aws/taskdef.json` since #454; the order, for a new environment):

1. Merge the code. Without `SIZEUP_AUDIO_BUCKET` nothing changes: the hub keeps the audio in `audio.sqlite`, the new
   columns are added and filled for new clips, and the per-channel retention applies.
2. Run `bash 18-audio-storage.sh` in sizeup-aws: the bucket, its lifecycle and the task role's `audio-storage`
   policy (S3 Get/Put/Delete on `audio/*` of that bucket only, List on the bucket).
3. Then `{"name": "SIZEUP_AUDIO_BUCKET", "value": "sizeup-audio-<account>"}` in the hub container's
   environment in `deploy/aws/taskdef.json`. Once deployed, the log says `audio: bytes in s3://...` and then
   `audio: N clip(s) moved into the store, M still in audio.sqlite` until M is 0, and later (2-5 am)
   `audio: audio.sqlite rewritten small once its audio was in the store (VACUUM, #414)`.

### Starting: the CAD first (#251)

The app serves the CAD as soon as its databases are open; the rest follows in the background. Under the hub's
supervisor ([Deploys](#deploys-the-hotcold-handoff)) the app runs only after a takeover, so everything it writes
(cache uploads, retention, the providers' cache files) is the leader's; the standby only reads and warms.

* **The standby follows all three files**, `audio.sqlite` included (the big one: it has the time), so on a takeover
  each needs only its last few changes and the app opens audio at once. All three are in `litestream.yml`, are
  replicated by the leader's one `litestream replicate`, and are synced and given positions on the release. A cold
  start (no standby before it) waits for the full restore of all three before the writer starts: the single-writer
  rule (no replication of a file not restored yet) wins over the start time there.
* **The standby warms the map caches** (`sizeup/cachesync.py` restore: read-only toward S3, files on its own disk;
  the manifest and `cachesync.json` tell the app's mirror their sha256, so nothing is sent back).
* `--init-state`'s work (at every takeover) only creates and migrates the databases; it no longer builds the whole
  app (the GIS layers, the S3 cache restore: ~15 s on Fargate). Since #264 the warm app does it itself (no new
  Python process to start).
* **The standby warms the app** (#264): once the caches are back its supervisor starts the app gated
  (`SIZEUP_APP_GATE`, `sizeup/app.py run_gated`): it imports everything and builds what needs no database (the
  gazetteer, the map providers with their caches, the ATC rules), says "warm" and waits; the standby is healthy
  only then. It has no lease file and is told nothing until the takeover. After "warm", while it waits, it works out
  the streets under two spellings and the address points' index (`warm_matching`; the log's `warm-up: street twins and
  address points: ready in ...`), which no health check and no takeover waits for: cut short, or with no standby at all,
  the app loads the street lists at once and works the twins out behind the calls (`incident sources: street twins
  worked out in ...`). In those seconds a page and the county's event for one call on such a street may be two cards;
  they become one when the page repeats or the county changes the call's units or location, or closes it.
  It can also read the county GIS layers' cache files and index the buildings and parcels (`warm_layers`), but that is
  off (`SIZEUP_WARM_LAYERS=1` turns it on). On the hub, 2026-12-28, the first state came 1 to 2 s sooner with it, but
  the takeover took 24 and 30 s instead of 10 to 14 s: the check of the databases waited for the disk.
* **In the app, after it serves**: the map caches' restore (whatever the standby didn't bring), the county GIS
  layers' cache (28 layers, ~50 MB of GeoJSON, read in small bites, paced so requests keep going), then the providers (roads, road
  projects, trains, aircraft, weather, the data sources' schedule, the cache mirror): `App._load_layers`. Until a
  layer is read the catalog says `"loading": true` (the Layers box: "loading", asked again every 5 s) and the layer
  answers 503 `{"error":"loading"}` with `Retry-After: 5` and `Cache-Control: no-store`, never an empty layer the
  browser would keep.
* **Writes only with the lease**: the cache mirror uploads nothing and the audio retention deletes nothing while
  the fence says the lease isn't ours and fresh (`sizeup/fence.py`), on top of the app being SIGKILLed then.
* **`/healthz`**: the app's answers 200 as soon as the CAD serves, with `"serving": true`, `"loading":
  ["map layers"]` (`[]` once all is in) and, under the supervisor, `"hub_role": "active"`. The supervisor's
  (port 8089, the task's health check: every 10 s, timeout 5 s, 3 retries, start period 300 s) has `"role"`
  (`standby`, `takeover`, `active`, `draining`, ...), `"serving"` and the app's `"loading"`; a standby is healthy
  once warm, an active task once its app serves the CAD, whatever is still loading.
* `tools/startup_bench.py --caches DIR` times a local start of the app with recorded caches (no network, no AWS).

## Live audio from the key-up (#986)

Best effort, beside the clip, never instead of it (`sizeup/cloud/liveaudio.py`; the station's lane is the radio side).

- **Demand first.** The console's Listen player, while on and armed with WebAudio (not paused, nor held for a clip
  played by hand or a sign-in: then `[]` at once, and clips until the next transmission after it plays again), posts `POST /api/live/want {id,
  sources}` every 2 s (at once on a change, `[]` when Listen goes off or the tab closes): the sources its person's
  Listening holds at Priority or Normal. A listener counts for 6 s after its last heartbeat. Each heartbeat carries
  `seq`, the tab's count: one overtaken by a later one (a closing tab's `[]` handled before its last beat) is dropped,
  never putting the tab back for a lease. The union, as the
  station's channel keys (`fm:<label>`, `airband:<label>`, `p25:<system>:<tg>`; Record off never in it), goes to the
  station as `live_want {rev, lease_s: 8, channels}` in every answer to its state, events and live posts. `rev` is a
  millisecond epoch that only goes up, so a new leader after a handover never answers a lower one.
- **The lane.** `POST /api/station/live`: ~250 ms chunks of 8 kHz audio per stream: `pcm16_8k` (int16 little-endian,
  the clip's own format; a station sends it only to a hub advertising the `live_pcm16` cap) or `mulaw8k` (G.711, the
  first; still taken). A POST is at most 2 MB. The hub keeps them in memory only
  (per stream 120 s or 3 MB, 32 MB in all, ended and closed streams' audio going first; at most 16 active streams, ended and closed ones not counted, at most 32 closed ones (the oldest ends lost), 64 kept in all (an ended one, then a closed one makes room, never an active one); an ended stream's ring 10 s, then freed; a closed stream (its audio complete, its end pending: a P25 emergency call's) waits 180 s for its end, then ends lost, and the player counts its clip heard if it played it whole; at the cap a stream wanted at Priority by anyone, or an emergency on a channel someone hears, beats one wanted only at Normal, then the kind (paging, FM and P25, airband); on a tie the active stream stays; a displaced stream gets `stop`, and an emergency nobody wants is refused as any unwanted stream); a channel nobody wants (3 s grace), Record off, another
  codec or a bad chunk is dropped and counted. A stream refused at its start stays refused (60 s, never created from a later chunk), and the answer's `stop: [sid]` names every sid the hub refused or no longer takes. Nothing of it is written to a store, a row, speech-to-text, intel,
  search or an export: the clip that comes at the close stays the record.
- **The console.** The CAD push carries `live_audio {on, streams}`; `GET /api/live/<sid>` streams a ring as NDJSON
  (chunked) behind Access and the same context gate as the clip (403; `Want.may_hear` is the hook for role-limited sources later; the want heartbeat leaves such a source out and lists it in `refused`), at most 2 per person and 40 in all (429: the
  clip plays). The player decodes each chunk by its codec, resamples the stream to the AudioContext's rate as one
  signal (a windowed sinc; WebAudio's own per-buffer resampling was linear and clicked at every 250 ms join) and plays
  it sample after sample, its source's lead behind its first chunk (0.4 s to start with; learned per source in the
  browser: grown by an underrun, shrunk slowly while steady, 0.15-0.8 s, fading back over a day). After an underrun it
  plays again 0.1 s behind the late chunk (a second one: the grown lead). It asks for `codecs=pcm16_8k`; a GET without it
  (a tab on an older player) gets 16-bit chunks as mu-law. Each stream
  it finished goes to the hub on the next want heartbeat as `qos` (underruns, the silence put in, chunks missing or
  unreadable, the spread of the chunks' lateness, and a stream it ended by a watchdog (`gu`, `why`: get / end / gone, `gaveup=` in the line); only for streams that person's GETs opened; no person), counted
  per station in the live line's `player[...]`. At the
  stream's end: `clip` marks its clips heard (a gap: the clip plays from where live stopped), `dropped` stops it with no
  clip, `lost` (or a handover, which drops every ring) plays the clip when it comes.
- **Off.** `SIZEUP_LIVE_AUDIO=0` on the hub: no `live_audio` cap, no route, no `live_want`. A station without the cap,
  or a browser without WebAudio, keeps today's clip playback.

## Deploys: the hot/cold handoff

GitHub #247. A deploy used to stop the hub, then start the new one (minimum healthy 0 %, maximum 100 %: two hubs
writing the same Litestream replica would corrupt it): 2–3 minutes of Cloudflare error 1033 and the station
buffering. Now the ECS service runs the new task beside the old one (minimum healthy 100 %, maximum 200 %), and a
**lock** in the backups bucket makes sure only one of them ever writes.

**The lock** (`sizeup/leaderlock.py`): `s3://$LITESTREAM_BUCKET/$LITESTREAM_PATH/leader.json`, changed only with
S3 conditional writes (`If-None-Match: *` to create, `If-Match: <ETag>` to renew or release; never a delete), signed
with the task role (`sizeup/aws.py`). It holds the holder (the ECS task ARN), a fencing **generation** (+1 on
every take), `expires_at`, the holder's phase (`starting`, `serving`, `draining`, `released`) and, on a release,
the replica's final position of each file. The lease is 30 s, renewed every 10 s:

* the holder may write until **20 s** after its last successful renew was *sent* (its own monotonic clock);
* anyone else may take it only **35 s** after it (`expires_at` + 5 s), or at once once released;
* a renew answered 412 (someone else wrote the lock) means the lease is lost **now** (unless the object there is
  our own earlier write whose answer was lost: each write carries a nonce).

The task role's `backups` policy already allows `s3:GetObject` and `s3:PutObject` on the bucket's keys, which is
all conditional writes need: **no IAM change, no new AWS resource**. (The bucket is versioned: a renew every 10 s
is ~8,600 small versions a day, expired after 30 days by the bucket's lifecycle rule.)

**The roles** (`sizeup/handoff.py`, the hub container's main process):

```mermaid
stateDiagram-v2
    [*] --> STARTING
    STARTING --> TAKEOVER: lock free (none yet, released, expired) - take it, generation + 1
    STARTING --> STANDBY: lock held by another
    STANDBY --> TAKEOVER: lock released, or expired + 5 s
    STANDBY --> [*]: SIGTERM (lock untouched)
    TAKEOVER --> ACTIVE: followers caught up and stopped cleanly, promoted, litestream replicate (confirmed in S3), gate "init" (init-state), confirmed in S3 again, gate "run" (the port answers: leader file), app healthy, connector up, "serving"
    TAKEOVER --> RELEASED: can't (bad copy, no backup, replica moved, file written before Litestream, Litestream disagrees) - released, exit 1
    ACTIVE --> DRAINING: SIGTERM (ECS - the new task is healthy)
    ACTIVE --> RELEASED: the app exited - drained, exit 1
    DRAINING --> RELEASED: app exited, litestream sync -wait for each file, Litestream stopped, lock released with positions
    RELEASED --> DONE: the new leader says "serving", or 180 s / shortly before ECS's SIGKILL - leader file removed (the old connector stops)
    RELEASED --> ACTIVE: nobody took it in 20 s, or it was given back unused - taken back until shortly before the SIGKILL
    ACTIVE --> FENCED: lease not renewed for 20 s, or the lock written by another
    TAKEOVER --> FENCED
    DRAINING --> FENCED
    FENCED --> [*]: app and Litestream SIGKILLed, leader file removed, exit 3
    DONE --> [*]
```

* **STANDBY** never opens a database for writing, never runs `litestream replicate`, never starts the connector
  and never writes the lock. It runs `litestream restore -f` (follow mode) for each file into `/data/standby/`,
  which keeps applying the leader's changes, and restores the map caches (`sizeup/cachesync.py`; a manifest tells
  the app's own mirror not to upload them again). Its `/healthz` (port 8089, the task's health check) answers 200
  only once every file is restored and the caches are back: ECS stops the old task only then. That can take
  minutes (`audio.sqlite` is the big one): the health check's start period is 300 s.
* **TAKEOVER** reads the replica's last position (`litestream restore -dry-run`, the three files at once); the lock
  is held, so nothing can move it. The followers (asking S3 every second, whatever the leader's cadence) need only the last few changes: **seconds, not a restore**. A follower that doesn't get
  there in 30 s falls back to a full restore. Refused, never promoted: a replica behind the release; no backup at
  all although a leader ran before (an empty start would be replicated over the real data); a replica that moves
  while this task holds the lock (another writer: e.g. a hub from before the lock); a follower that needed a
  SIGKILL to stop, a `-wal` / `-shm` beside a staged copy, a failed quick_check (a normal read-only open). Then
  `litestream replicate` starts and each promoted file is confirmed in S3 at a position past the one promoted
  ([Replicate before migrate](#replicate-before-migrate)); only then is the warm app told "init" through its gate
  file (it checks the lease file first, like its fence, and opens / migrates the databases); every file is confirmed
  in S3 again (the migrations included), and the gate says "run": the app's port answers at once ("update in
  progress", 503 + Retry-After), so the `leader` file goes in then and the new connector registers while the app
  is built; the real server takes the same socket over (nothing refused in between). "serving" goes in the lock
  once the app's /healthz is 200 and the connector is up.
* **DRAINING** confirms every change is in S3 (`litestream sync -wait`: Litestream reads the WAL and uploads at
  once, whatever its intervals; the replica's position must reach the database's) before the lock is released. Port 8090 answers 503 + Retry-After ("update in progress") from the
  moment the draining app lets go of it (it used to refuse connections for ~11 s while the app stopped:
  Cloudflare's 502).
* **RELEASED**: the old connector stays up (answering "update in progress") until the new leader says "serving"
  (its app answers and its own connector is connected): two connectors on the tunnel for a moment, never none
  (#264: a fixed 45 s cut it before the new one was up, 5–7 s of Cloudflare error 1033). At most 180 s, and never
  past 3 s before ECS's SIGKILL (stopTimeout 120 s, Fargate's maximum). If nobody took the lock within 20 s, or a new task took it and gave it back without
  writing (the replica still exactly at our release), the old task takes it back and serves until shortly before
  ECS kills it, then drains again. A new task that wrote and then failed: the old one never resumes from its own
  (now older) files; ECS's next task restores.

**Never two writers.** A task writes only between taking the lock and releasing it, and never past 20 s after its
last successful renew; a taker waits 35 s. The supervisor SIGKILLs the app and Litestream the moment that runs
out, and so does the app's own watchdog from inside (`sizeup/fence.py`, from the lease file the supervisor
rewrites at each renew); the web server refuses writes (POST: 503) while the lease isn't fresh; the cache mirror
uploads nothing. The release happens only after the app and Litestream have exited.

### Fenced writes (#501, #509)

`sizeup/fence.py`: the app's side of the lock. The supervisor rewrites the lease file at each renew
(`SIZEUP_LEASE_FILE`; without it there is no fence: a station, a Mac, the hub in compose). `Fence.ok()` reads it at
most every 0.5 s and is sticky: once the lease was ours and then isn't, it stays false for that process (a takeover
or a retake is a new process).

| Layer | While the lease isn't ours and fresh |
|---|---|
| The watchdog (`Fence.watch`) | kills Litestream (its pid is in the lease file) and the app itself (exit 75), even if the supervisor were wedged |
| The web server (`Gate`) | a POST answers 503 + `Retry-After: 2` ("update in progress") |
| The databases (`GuardedConnection`: `cad.sqlite`, `hub.sqlite`, `audio.sqlite`) | an INSERT / UPDATE / DELETE / DDL, a writing PRAGMA or an `executescript` raises `FencedWrite`; a COMMIT becomes a ROLLBACK. Reads go on |
| A request whose write was refused | 503 + Retry-After, also when an `except Exception` on the way swallowed the error (refusals are counted per thread): no data path answers 2xx after a refused write |
| The station's ingest (`Hub._events`) | acks nothing a refused write touched: the station's outbox keeps the event and sends it to the next leader |
| A GET's bookkeeping (the activity log, last seen, an attachment view's audit: `with bookkeeping():`) | skipped: no write, nothing raised, said in the log at most once a minute. The page still loads |
| The cache mirror, the audio uploader and retention, the DVR, attachments, the STT catch-up, the voice queue | write nothing (`may_write`) |

**`Store.tx()`** (`sizeup/cad/store.py`, #497): one transaction under the store's lock (`BEGIN IMMEDIATE`).

- A `BEGIN` that fails (busy past the timeout) gives the lock back: later writes don't wait on it for ever.
- The caller's error is the one raised: a ROLLBACK that fails too never replaces it.
- A COMMIT that fails (I/O, disk full, busy, the fence) rolls back what is still open, so the next autocommit write
  never joins a half-finished transaction.
- Not the leader any more, or a write in it was refused or skipped: rolled back, no revision bump, and `FencedWrite`
  to the caller. An end is never a quiet "committed".
- `after_commit` / `after_rollback` (the Radio page's change log) run once the outcome is known, best effort; the
  lock is released whatever they do.
- `Store.shutdown()` closes the connection under the lock, once (`close()` closes an incident, not the store).

Tests: `tests/test_fenced_reads.py`, `tests/test_store_tx_robust.py`, `tests/test_handover_overlap.py`.

**Where the time goes** (#264): one log line each, `handoff: drain timing: app … · sync … · litestream … · release
… (…; N s since SIGTERM)` on the old task, `handoff: takeover timing: plan … · catch-up … · verify … · promote … ·
litestream … · init-state … · replicated … · listen … · app … · connector …` on the new one, and in the app `warm-up timing:`
(standby), `startup timing:` (gate to serving, App.__init__'s parts: cad, providers, speech-to-text, hub, hub rows / pages / clean, …) and
`stop timing:`.

**What a person sees.** Measured on the first deploys (taskdef 65, 69): about 70 s in all, ~20 s of the old app's
drain and sync, ~50 s from the takeover to serving, then 5–7 s of Cloudflare error 1033 (no connector) and ~11 s of
502s during the drain. Since #264: no 1033 and no 502, a small "Reconnecting… (update in progress)" pill on the CAD
page for the drain plus the takeover (expected ~35–45 s on the 0.25 vCPU of that time, before the takeover also waited
for Litestream: [Replicate before migrate](#replicate-before-migrate); the timing lines above say where it goes). The
page keeps what it shows; its state stream is opened again (a browser gives up on a 502 / 503 / 530 answer), it polls
meanwhile, and an API call the hub answered "updating" (refused before anything was done) is sent again; a write that
may have reached the hub is never sent twice. A page loaded during the gap gets a short "Reconnecting…" page that
reloads itself. The station's link retries 1, 2, 4, 5, 5 … s (the hub's Retry-After when it gives one) for the first 3
minutes of a failure, then backs off to 30–60 s; its outbox keeps everything.

**Expected per deploy:** the deploy itself takes longer (the standby restores and warms first, minutes), the
gap users see is the handoff only.

### Fail-safe

| what | what happens |
|---|---|
| The new task can't restore / warm | It never reports healthy; ECS never stops the old one; the circuit breaker rolls back. |
| The new task fails after taking the lock | It hands the lock back (released). Unused: the old task takes it back. Used: ECS's next task (or the rollback's) restores and takes over. |
| The leader crashes or freezes | Its lease runs out: it has stopped writing 20 s after its last renew; a standby takes over at 35 s, else ECS's replacement starts cold. What it wrote since Litestream's last sync (up to ~30 s) isn't in S3: [How often the replica is written](#how-often-the-replica-is-written). |
| S3 unreachable for the leader | The same: it fences itself (exit 3) after 20 s; nobody else can write either until the lock is readable. |
| A stale leader (split brain) | Its next renew is refused (412): it is killed at once. Its generation is behind; it can't release or renew. |
| A cold start (no lock object yet) | Created with `If-None-Match: *` (generation 1); the replica must hold still for 40 s first: longer than one Litestream sync interval (`SIZEUP_LITESTREAM_SYNC_S` + 10 s), so a hub from before the lock, still writing, would show. Only ever on the first start in a bucket; a takeover from a release never waits. |

### "Update coming" on the consoles

The consoles are told before a handover, not by the dropped connection (`sizeup/updatenotice.py`,
`static/update-notice.js`). Warn only: nothing holds or delays a deploy.

* **The signal.** A new task's supervisor writes `standby.json` beside the lock every 5 s while it starts and stands
  by (holder, build, role, time), and `role: gone` once it stops standing by (it took over, or ECS stopped it). The
  serving leader's app reads it every 5 s. Measured over 37 handovers (2026-11-23 to 12-03): the standby's start is a
  median **64 s** (52–105 s) before its takeover; its app is warm a median 44 s before. ECS's roll itself is ~98 s
  ahead, but reading it needs `ecs:DescribeServices` on the task role: the beacon needs no IAM change (the
  `backups` policy already covers the key).
* **soon** (the top banner): a fresh beacon of another task (or a memwatch planned handover, as it asks ECS):
  "sizeup will update in about a minute — it only takes a few seconds; nothing you're doing will be lost".
* **now**: the leader drains; the drain's last push says so (published as trigger `drain`: the perf line's
  `push[... drain=N]`), then the streams end. The top banner goes; the page tells the connection bar
  (`LiveConn.updating(true)`, #1092), which says "sizeup is updating — back in a few seconds" whatever answers
  meanwhile (Cloudflare's 502 / 530 too). Pushes lost after "soon" with no "now" stay the bar's "Connection lost".
* Then the next task's first push: "Updated" (the top banner), the bar told it's over, and the new build's chip and
  safe reload (#1042).
* **Called off**: a beacon that says `gone` or isn't written for 20 s clears it (no "Updated"); a standby still there
  after 5 min isn't announced again. Standbys are kept per holder (two writing the one key in turn: a `gone` ends
  only its own). A memwatch "soon" with no standby beacon behind it clears after 3 min, or at once on a fresh `gone`
  written since. Beacons older than 20 s (the key keeps its last write) are ignored.
* The first deploy of this feature announces nothing (the old leader doesn't read the beacon yet).

### Rolling out hot/cold deploys

For a new environment, or after a spell on stop-then-start (sizeup-aws `9-service.sh` creates the service hot/cold).
The order matters: old code with `maximumPercent=200`
would run two writers.

1. Deploy this code with the service still at minimum 0 % / maximum 100 % (stop, then start, as before). Check
   the log: `leader: took the lock, generation 1 (created)`, then `handoff: active: serving`.
2. Then: `aws ecs update-service --cluster sizeup-hub --service sizeup-hub --deployment-configuration
   'minimumHealthyPercent=100,maximumPercent=200,deploymentCircuitBreaker={enable=true,rollback=true}'`
3. The next deploy is hot/cold.

### Back to stop-then-start

The command of step 2 above with `minimumHealthyPercent=0,maximumPercent=100` (sizeup-aws `9-service.sh` has both).
The lock-aware code works either way (with 0/100 the old task releases, and the new one, started after it stopped,
takes the lock at once). Set 0/100 **before** deploying any code without the lock.

### Replicate before migrate

#### What happened (2026-11)

A deploy carried a schema migration of the radio log: 8 `ALTER TABLE … ADD COLUMN`,
a new index and 3 full-table `UPDATE`s of the transmissions, in autocommit. The takeover ran it the way every
takeover then ran `--init-state`: on the promoted copy of the replica, **before** `litestream replicate` started.
SQLite's WAL autocheckpoints moved the migration's pages into the main file, so Litestream never saw them as
changes in a WAL: it started with no state of its own (`detected database behind replica db_txid=0`) and had to
snapshot a file that already differed from the replica's last position. The replica ended up with pre- and
post-migration pages mixed (an interior b-tree page out of order: a few dozen garbage rows in the radio log). That
task served on; every later takeover restored the replica, failed quick_check and gave up, so the hub crash-looped
(Cloudflare 1033) until the replica was repaired by hand. (The exact path inside Litestream was not reproduced
with a local file replica on 0.5.17 or 0.5.18; 0.5.18 fixes two bugs in exactly this area, litestream#1547 — a
snapshot taken from a stale WAL position dropped the frames before it — and #1579 — the read lock that keeps
checkpoints from running under Litestream could be dropped after a `litestream sync` request. The image now pins
0.5.18.)

#### The rule: Litestream first

**Nothing writes a database before Litestream replicates it** (#507). `sizeup/handoff.py` `_start_writer`:

1. The promoted files must be **untouched** since they were verified: no `-wal` / `-shm` / `-journal` beside them,
   the same size, mtime and 100-byte header (`fingerprint`). Else `REFUSED: cad.sqlite was written before
   Litestream replicates it`.
2. `litestream replicate` starts. For each promoted file `litestream sync` (the control socket, no `-wait`) must
   answer a position **past** the one promoted: Litestream's own first snapshot of the untouched file, read under
   its read lock (from here every write goes through the WAL it reads). Else `REFUSED: Litestream's position of …
   doesn't follow the position promoted`. The upload goes on in the background (a release waits for all of it,
   `sync -wait`): waiting for it here would add the whole snapshot's upload to every takeover.
3. Litestream's stderr is watched: one `detected database behind replica` per promoted file is expected (no
   local state, `db_txid=0`, the replica exactly at the position promoted). Any other (a local position that isn't
   0, a replica somewhere else) is fatal: `REFUSED: Litestream found … behind its replica`.
4. Only then does the app migrate (`init`), every page of it through the WAL Litestream reads. Then every file is
   confirmed again (new files of a very first start included: Litestream's first sync of a file with no replica is
   a full snapshot from WAL offset 0) before the gate says `run`. Each file has its own budget (`REPLICATING_S`,
   120 s). All three are needed before `init`: `--init-state` opens hub and audio too (`journal_mode = WAL` on a
   follower's copy writes its header).

**What it costs.** Litestream snapshotted the promoted files at every takeover before too, only after `run`, beside
the app's start; now that snapshot comes before `init`. Measured with a local file replica (an M-series Mac, NVMe),
cad 900 MB + audio 275 MB + hub: **~9 s** until Litestream has all three synced locally, ~9.5 s with the upload.
The snapshot is the whole file (2.2 GB of LTX for two of them: barely compressed). On Fargate (1 vCPU now, its
ephemeral disk, S3 at tens of MB/s) expect **~15–30 s** before `init` (an estimate: not measured there), within the
old connector's overlap (it stays until the new leader serves, at most until 3 s before ECS's SIGKILL at 120 s;
the drain takes ~20 s and a takeover ~50 s).

A refusal in 2 or 3 SIGKILLs Litestream (no last sync of a file it disagrees with) and releases the lock unclean;
the task exits 1 and nothing is served from it. A retake (the old task taking its lock back) confirms its own
Litestream at its release before its app starts.

#### When a new image's takeover fails

Its Litestream has already put a snapshot in the replica (position + 1)
before `init`, so the replica has "moved on" from the old leader's release. What happens then:

* **It failed before its app wrote anything** (never told `init`, or its migration raised before writing: every
  file still at Litestream's first position after the last sync): its release says `"pristine_from": <the
  positions it promoted>`, and the replica holds nothing but a snapshot of the old leader's own files. The old
  leader takes the lock back from its own files (each checkpointed, `PRAGMA wal_checkpoint(TRUNCATE)`, and its
  Litestream state dropped: a fresh snapshot of them on top) and serves until shortly before ECS's SIGKILL, as any
  retake: **at most ~30–50 s more service** (stopTimeout 120 s, less the drain and the failed takeover).
* **Otherwise** (its migration wrote: autocommit, part of it applied; or it failed later): the old leader doesn't
  take it back (its files are behind the replica) and exits as before. ECS starts the new image again, which fails
  again, until the **circuit breaker rolls the deploy back**; the rolled-back image's task then takes over from the
  replica normally. The hub is down (Cloudflare 1033) for that time. That image opens the newer build's
  half-applied migration (extra columns, indexes, tables: `tests/test_startup_writes.py`); it can't open a newer
  `user_version` (the store refuses a schema newer than its own), so **a migration must not bump `user_version`**
  unless its rollback is planned.

#### The operator's override

`SIZEUP_HANDOFF_SKIP_REPLICATION_CHECKS=1` in the hub container's environment skips
the checks above (untouched files, Litestream's positions, "database behind replica", the followers' clean stop),
said as a `WARNING` at every takeover and in the supervisor's `/healthz` (`"replication_checks": "skipped"`). The
order itself (Litestream before `init`) stays. Runbook: a takeover refused by one of these checks → **roll the
task definition back first** (the old image takes over as before); set the override only if a check is
demonstrably a false positive, and remove it in the next deploy.

The override is also on the app's Health panel while it is set (`replication_checks`, a warning).

**Each takeover's confirmations** have their own budget per file (`REPLICATING_S`, 120 s) and one overall cap
(`REPLICATION_TOTAL_S`, 150 s, both rounds): a hung Litestream fails the takeover within a few minutes, not
indefinitely.

#### After a takeover: let the first snapshot finish

At the first rollout of this, and after any takeover: the new leader's first snapshot of every file (the
whole file: ~1.2 GB) goes to S3 in the background after it serves. **Let it finish before any further deploy**:
wait ~5 minutes after `active: serving`, or until `litestream restore -dry-run` (read-only) shows the replica past
the takeover's `its first positions …` line for each file. A drain that logs
`<db> not confirmed in S3` means its release was **unclean** (no positions): the next takeover still restores what
the replica has, but nothing vouches that the last changes reached it.

**Litestream's version.** The supervisor says `WARNING: Litestream 0.5.17 is older than 0.5.18 …` at start if the
image carries an older one, and the Health panel shows it (`litestream`, a warning).

**The staged copy** is checked before it is promoted: its follower must have stopped cleanly (exit 0 on SIGTERM;
a SIGKILL may have cut an LTX file half-written into it), no `-wal` / `-shm` / `-journal` beside it (a follower
writes the main file only), and `PRAGMA quick_check` through a normal read-only open (it used to be `immutable=1`,
which reads the main file alone).

#### Writing a migration

It runs at the takeover, after Litestream has the file: safe for the replica, but it costs
the takeover its time (`INIT_S` 300 s) and S3 the rewritten pages (`REPLICATING_S`). Keep it one-time (nothing left
for the next start: `tests/test_startup_writes.py` fails when a start on an up-to-date database writes more than a
few pages), and keep big backfills out of the start (in the background, in batches, after "run"). Never run
`--init-state` on a hub's replicated file by hand. Tests: `tests/test_handoff.py` (the order, every refusal, a
failed migration taken back from, the override),
`tests/test_litestream_takeover.py` (a takeover with the real Litestream and a #419-sized migration: the replica
restores to exactly the live files; skipped without `litestream` on PATH), `tests/test_deploy_handoff.py`,
`tests/test_startup_writes.py`. CI installs the image's Litestream pin, sha256-checked, before the tests
(`.github/workflows/test.yml`, #511, #512), so the real-Litestream takeover and reseed tests run on every push.

### Reseeding a replica

When a replica no longer restores to a good file (every takeover refuses it), and only then: an operator's
procedure, never run by the hub or any workflow. `tools/reseed_replica.py` writes **one new full snapshot** of a
verified file on top of the replica (Litestream's own "database behind replica" path, on a copy with nothing else
writing): a restore of the latest is then exactly that file. Nothing is deleted or overwritten; the old history
stays (`litestream restore -txid <old position>` gives the state before), and the bucket is versioned.

1. Stop the hub: `aws ecs update-service --cluster sizeup-hub --service sizeup-hub --desired-count 0`, and wait
   for its task to stop (the lock says `released`, or expires 35 s after its last renew).
2. Get a good file: `litestream restore -o /tmp/cad.sqlite -txid <a position from before the damage>` (or the
   latest, repaired), with the same config the hub uses. Check it: `PRAGMA integrity_check` = ok, the row counts
   you expect. No `-wal` beside it (checkpoint it into the file on a copy first).
3. With the hub's `LITESTREAM_BUCKET` / `LITESTREAM_PATH` / `LITESTREAM_REGION` and credentials in the environment
   (`eval "$(aws configure export-credentials --format env)"`), Litestream 0.5.18 or later on PATH:
   `python tools/reseed_replica.py --db cad --file /tmp/cad.sqlite`. Read-only: it checks the file again, reads the
   lock and the replica's position, and prints exactly what it would write: the lock taken (generation + 1), the
   Litestream config, the new snapshot's key (`<path>/cad.sqlite/ltx/0/<N+1>-<N+1>.ltx`), the lock released with
   that position.
4. If that is right: the same with `--apply` (it asks you to type the database's name). It holds the lock while it
   works, waits for `litestream sync -wait`, restores the replica into its scratch dir and compares it with the
   file (integrity_check, the content), then releases the lock with the new position. Any failure: the lock is
   released unclean and it says so; the old history is untouched either way.
5. Start the hub again (`--desired-count 1`). Its takeover restores the reseeded replica and quick-checks it.

There is no "undo" of a reseed as such: restore the state wanted (`-txid <old position>`), verify it, and reseed
again from that file (a second new snapshot on top). The old history isn't kept for ever either: Litestream's
retention (the hub's, from its next start) prunes old LTX files (L0 files once compacted, snapshots past a day);
then only the bucket's noncurrent versions (30 days, its lifecycle rule) still hold them.

`tests/test_reseed_replica.py` rehearses it against a local file replica (`--file-replica DIR`).

## Replica checks

GitHub #506. On 2026-11-13 a corrupt `cad.sqlite` replica sat unnoticed for ~110 min, until the next deploy's takeover
failed its quick_check. Then every new task crash-looped for ~35 min (Cloudflare 1033) until someone opened a browser
([what happened](#what-happened-2026-11), and the rule that came of it). These layers now catch both cases
(`sizeup/replicawatch.py`, run on a thread of the supervisor; tests `tests/test_replicawatch.py`):

| what | when | how |
|---|---|---|
| **Leader check** (the main one: desired count 1, so normally no standby runs) | `SIZEUP_REPLICA_LEADER_FIRST_MIN` (3) after the leader serves, then every `SIZEUP_REPLICA_LEADER_CHECK_MIN` (360: 6 h) plus up to 10 % at random; a file not restored yet is looked at again each minute. **Never while the hub is busy** (2026-12-02: checks every 15 min, ~75 s of full-file reads each, starved the serving app: clients fell to polling, CAD writes "database is locked"): the container's working set (cgroup `memory.current` less `inactive_file` of `memory.max`, as ECS's MemoryUtilization and #1010's memory watchdog count it: page cache from our own restores never counts) over `SIZEUP_REPLICA_MAX_MEM_PCT` (85: the memory-high alarm's level, below the 92 % watchdog; prod runs 67–79 % with the known leak), real memory pressure (cgroup v2 `memory.pressure` "some avg10" over `SIZEUP_REPLICA_MAX_PSI` (10); skipped where the file is missing), or its CPU over the last minute over `SIZEUP_REPLICA_MAX_CPU_PCT` (60) of its vCPUs (0 turns a gate off). A round due then is deferred: said once in the log, "deferred" in the record (Health: skipped), looked at again every 5 min; the threshold is applied again between files (memory only), and the files left wait. The first round after it serves (and its retries) is held back only by a working set over 92 %: the deploy waits for that verdict, and the leader's own first restores load the CPU and page cache. A look that only finds a follower not restored yet reads nothing and is never held back. Every look also checks for a file without a verdict for 24 h, whatever kept it from one. A file with no verdict for 24 h (skipped or deferred since) is pushed "Replica not verifiable". A drain kills a check, restore or follower in flight at once (`ReplicaWatch.halt()`). | The leader runs its own low-rate followers of all three files into `/data/.replica-check`, at nice 19 in the idle IO class: `litestream restore -f -follow-interval SIZEUP_REPLICA_FOLLOW_S` (60 s). They start 3 min after it serves, out of its busiest minute, and one at a time (cad, then hub, then audio): each starts once the one before has done its first restore. Only the first restore is full; after that they apply only new changes. After a retake (the role back to active), they start again from scratch. For each check, a follower is stopped, its file checked and the follower started again (it resumes from its `-txid`), which is the same path a takeover depends on. Each follower is stopped half a follow interval past its own last poll (see [A drifted check copy](#a-drifted-check-copy-2026-11-15)), and a failing check copy is confirmed from a fresh restore before anything is said; in the first round after a deploy a copy stopped mid-apply is only looked at again a minute later. A follower that exits non-zero with Litestream error output (an LTX checksum mismatch, ...) is reported at once as "restore failed (possible corruption)". One killed by a signal (OOM, a SIGTERM from elsewhere) or exiting silently is "not verifiable". A follower with no file means there is no backup: not verifiable. A file not restored after 10 min is also not verifiable. |
| **Standby check** (while one runs) | 3 min after its followers restored, then every `SIZEUP_REPLICA_CHECK_MIN` (10); never during a takeover or a drain | It copies each followed file in 8 MB pieces. The copy counts only if the `-txid` sidecar, size and mtime don't change while it is made, so the follow the takeover needs never pauses. The copy stops the moment the role changes. A file the standby's follower found no backup of is not verifiable. |
| **Confirm** (leader and standby) | a check copy that fails its check, or (leader) one written after its `-txid` (its follower stopped part way through applying) | A fresh `litestream restore` from S3 into the work dir, at nice 19, checked the same way. Fresh ok: the copy drifted, the replica is fine: the result is ok, counted in the record (`reseeds`), no push, no "replica check FAILED" line; on the leader the fresh file becomes the follower's copy (it resumes from its txid). Unless its follower logged apply errors, or (standby) the copy is the takeover's own: then "Replica follower failing", with the FAILED line. Re-seeded 2 rounds running or more than 4 times a day: "keeps drifting". Fresh fails the check: "Replica corrupt" (the push says a fresh restore fails it too). The restore itself fails: "restore failed (possible corruption)". |
| **The check** | | It runs read-only (not immutable) on a copy, never the live file, in a child process at nice 19 and in the idle IO class (`ionice -c3`, else `ioprio_set` itself), with a 2 MB page cache, no mmap, and the copy's pages dropped from the OS page cache every 2 s and after (`posix_fadvise DONTNEED`). It is killed when the role changes, a drain starts or the task stops. It runs `quick_check`, and `integrity_check` once every `SIZEUP_REPLICA_FULL_H` (24) hours per file. |
| **Task failure** | a takeover fails, the app exits, the task is fenced, a release is unclean, the supervisor crashes | The event goes into S3 and is pushed before the task exits, all within 20 s (DNS included). Three or more failures in 10 min send a separate push, "Hub crash-looping". The next task that serves pushes "Hub serving again". |
| **Deploy check** | after each deploy (`deploy-checks.yml`, outside the deploy queue) | `tools/deploy_check.py replicas` reads **only** `replica-watch.json`; no database ever reaches a GitHub runner. It waits until the leader of this build has recorded that it serves and every file has a check after that. The job fails if one of those checks is failing (corrupt, a failed restore, or not verifiable), or if a file has no check at all within 10 min. A file whose check was only *skipped* (too slow on a busy new task: no verdict, no fault) lets the job pass with a warning in its summary: at once when the hub's next round is past the window (6 h, so nothing more would come), at the end of the 10 min when a file was *deferred* (the hub looks again in about 5 min). A newer build taking over ends the job well unless the record holds a file as failing ([A deploy that checks itself](#a-deploy-that-checks-itself)) (2026-12-02: audio "skipped: too slow" on a saturated new task marked a good deploy failed). The new leader's first round checks hub, then cad, then audio (the cheapest first). It records each result the moment it is known, and gives each quick_check its share of what is left until 540 s after it serves (`FIRST_DEADLINE_S`): at most 240 s (`FIRST_BUDGET_S`), at least 30 s. Later rounds give 90 s. So even when every check is slow, each file has a verdict or a skip inside the 10 min. An older leader's results still in the record are waited past, never judged (2026-11-15: the old leader's "corrupt" failed a deploy in 0 s while the new leader's first check passed). |

#### A drifted check copy (2026-11-15)

At 16:32 UTC the leader's check of `cad.sqlite` failed ("wrong # of entries in index ...") and "Replica corrupt" was
pushed, while a fresh restore of the same replica minutes later passed. The replica was fine; the leader's check copy
was not. Litestream's follower (0.5.18 `restore -f`) applies a round of LTX files page by page, syncs, and only then
writes its `-txid` sidecar. A SIGTERM cancels its context, which cuts the S3 read of the file it is applying part way:
the copy is left with some pages of the next position and the rest of the last one, which is exactly an index that
doesn't match its table. The checks were every 900 s and the followers poll every 60 s, and each follower is started
again right after its check, so every check stopped its follower within a second or two of a poll, when it applies
what it found. Reproduced with real Litestream 0.5.18 against a local replica read through an S3 endpoint: 5 of 30
checks at that phase failed, each one a copy written after its sidecar; every copy whose sidecar was newer passed, and
the follower healed on its next start (it re-applies from its sidecar). Now: each follower is stopped half a poll past its own last poll, a copy
written after its sidecar is never checked as it is, and any failing copy is confirmed from a fresh restore (above).
A takeover never used this copy: `/data` is the task's own (only `/data/dvr` is EFS), a new task's followers restore
from S3 into `/data/standby`, and the takeover stops them only once they reached the released position (nothing left
to apply), refuses one that didn't exit 0 and quick_checks what it promotes.

**A red replica check that may be spurious.** The deploy check allows 10 min from its own start, just
after the deploy run ends. The
leader's followers start 3 min after it serves and restore one at a time, so if the first restore of `cad.sqlite`
takes longer than ~8 min (a big file, slow S3), the check times out with "not verified within 10 min … hasn't verified
cad yet" although nothing is wrong. That message is not a failure of the replica. Look at Settings > Station > Health
> Replicas: `ok` for all three with a time after the deploy settles it. "Re-run failed jobs" on
that `deploy checks` run checks again and deploys nothing (never re-run the `deploy` run for this: that deploys again).
Or run the check by hand with AWS credentials that
may read the record: `python3 tools/deploy_check.py replicas --build <sha>`. A message naming a file as **corrupt** or
**not verifiable** is never a timeout: treat it as real.

* **Pushes** go to the STATUS topic, from the env (SSM `/sizeup-hub/status-topic`, else the alerts topic) or the config
  file. A Settings override is in the CAD database, which the supervisor never opens. The `[prealert]` topics of the env and the
  config file are refused by exact name. Pre-alert topics and the protected list kept only in Settings are not
  visible to the supervisor: against those only the static hash backstop stands (`notify.always_protected()`), so a
  topic protected only in Settings is not refused here. Each kind has its own slot, so one kind never holds back another, and each is pushed at most
  once per `SIZEUP_REPLICA_PUSH_MIN` (30):
  * `replica_corrupt` "Replica corrupt: cad.sqlite" (5; a check copy and a fresh restore from S3 both failed);
  * `replica_restore` "Replica restore failed (possible corruption)" (5, on the first occurrence);
  * `replica_unverifiable` "Replica not verifiable" (4, after 2 rounds);
  * `replica_follow` "Replica follower failing" (4, at once): a fresh restore passes, but the leader's follower logged
    apply errors (an LTX file it can't apply), or the standby's own copy (the takeover's) failed its check;
  * `replica_drift` "Replica check copy keeps drifting" (4): re-seeded 2 rounds running, or more than 4 times in 24 h;
  * `litestream` "Hub Litestream restarted" (4: it exited under the serving app and was started again), and
    `replica_suspect` "Replica not verifiable" (4, at once) when that was without a checkpoint of the file
    ([Litestream started again under the app](#litestream-started-again-under-the-app));
  * `task` "Hub takeover failed", ... (4);
  * `task_loop` "Hub crash-looping" (5);
  * "Replica OK again" and "Hub serving again" (3, no limit).

  A push's time is recorded in S3 only after ntfy took it (one retry). If S3 is unreadable, the push is sent anyway.
* **The shared record** is `s3://<bucket>/sizeup-hub/replica-watch.json`: the last check per file, the files failing,
  the last 30 task events, the push times and the leader serving now (task, build, since). It uses conditional writes,
  like `leader.json`, under the task role's existing `backups` policy. The leader copies it to
  `$SIZEUP_RUN_DIR/replica-watch.json` every minute for the app.
* **Settings > Station > Health** shows the **Replicas** row: each file's result (ok, corrupt, not verifiable, stale), when it
  was verified and by whom (unverified: Litestream was started again without a checkpoint of it), plus the task
  events of the last 24 h (failures, and every Litestream restart). A failing file also shows as the critical alert
  "Replica corrupt" or "Replica not verifiable". The panel only shows that alert: the supervisor has already pushed it.
* **CloudWatch** is the backstop for a task that dies without pushing (`sizeup-aws/28-replica-watch.sh`). It adds
  metric filters on `/ecs/sizeup-hub` and alarms on step 13's SNS → `sizeup-hub-alarm-ntfy` path:
  * `sizeup-hub-replica-bad`: a "replica check FAILED" line in any of the last 8 periods of 15 min, so it pages once
    per incident;
  * `sizeup-hub-task-churn`: more than 3 task starts in 10 min.

  The same script lets the deploy role GetObject the record (that one key).
* **Budget on the leader** (1 vCPU, 3 GB, 20 GB ephemeral disk):
  * **Disk:** a second copy of each file in `/data/.replica-check`, as big as the files.
  * **Memory:** three `litestream restore -f` processes, tens of MB each.
  * **CPU:** following costs almost nothing after the first restore. Each `quick_check` reads the whole file at nice
    19, every 15 min; `integrity_check` runs once a day. The check log line gives each one's seconds.
  * **S3:** each follower LISTs its replica every 60 s, roughly 3 × 1,440 polls a day, about $0.65–1.30 a month at
    $0.005/1,000. A confirming fresh restore, only when a check copy fails: about 10 LISTs and a GET per file of its
    restore plan (tens of requests, well under a cent) and, on the leader, the follower's usual restart.
  * **Deploy:** one GetObject of a few KB.

## AWS setup scripts

The AWS side is set up by numbered scripts in a private folder, `sizeup-aws/`, outside this repo (they hold the
account's own values). Each is run by hand, once unless noted, and is safe to run again. There is no step 24.

| Step | Script | Sets up | Used by |
|---|---|---|---|
| 1 | `1-base.sh` | the backups bucket's settings, the log group, the ECS cluster, a security group with no inbound rules | [The hub's storage](#the-hubs-storage) |
| 2 | `2-iam.sh` | the task's two roles (execution: image, logs, `/sizeup-hub/*` secrets; task: its bucket), GitHub's OIDC provider, the deploy role | the task, [the deploy](#a-deploy-that-checks-itself) |
| 3 | `3-station-token.sh` | the one token every station request once shared, into SSM and the station's Keychain; the hub no longer reads it | nothing (each station has its own token) |
| 4 | `4-tunnel.sh` | the Cloudflare Tunnel; its token into SSM | the `cloudflared` container |
| 5 | `5-access-keychain.sh` | the Access service token into the station's Keychain | [Auth and security](#auth-and-security) |
| 6 | `6-github-vars.sh` | the repository variables the deploy workflow reads | `deploy.yml` |
| 7 | `7-deploy-pr.sh` | the task definition and the deploy workflow, as a PR | first setup |
| 8 | `8-first-deploy.sh` | merges it: the first image and task definition | first setup |
| 9 | `9-service.sh` | the ECS service: minimum healthy 100 %, maximum 200 % | [Rolling out hot/cold deploys](#rolling-out-hotcold-deploys) |
| 10 | `10-budget.sh` | an email when the month's AWS cost is forecast over its budget | |
| 11 | `11-polly.sh` | `polly:SynthesizeSpeech` for the task role | [The dispatch voice](#the-dispatch-voice-amazon-polly) |
| 12 | `12-transcribe.sh` | Transcribe streaming and the `sizeup-*` vocabularies for the task role | [Speech-to-text per channel](#speech-to-text-per-channel-whisper-on-the-station-amazon-transcribe-on-the-hub) |
| 13 | `13-alarms.sh` | CloudWatch alarms → SNS → a Lambda → the status topic: no running task, no logs at all, an error flood | a hub that can't speak for itself; step 28 builds on it |
| 14 | `14-dvr-storage.sh` | EFS for the DVR; the attachments bucket (Object Lock) | [Shared storage](#shared-storage-12-h-of-our-response-area-322), [Incident attachments](#incident-attachments-323) |
| 15 | `15-station-adapter.sh` | the adapter's credential in SSM: its KMS key, the station's IAM user, the hub's deny | [Incident sources](#incident-sources-external-cad-feeds-paging-as-the-backup-297) |
| 16 | `16-adapter-password.sh` | changes an adapter credential (any time) | the same |
| 17 | `17-adapter-rotate-key.sh` | rotates the station's access key, in two runs (any time) | the same |
| 18 | `18-audio-storage.sh` | the audio bucket, its lifecycle, the task role's policy | [Audio in S3](#audio-in-s3-414) |
| 19 | `19-incident-audio-forever.sh` | the attachments bucket's lifecycle by a `keep` tag, and tagging for the task role | [Incident attachments](#incident-attachments-323): radio audio stays until an admin deletes it |
| 20 | `20-hub-password-write.sh` | lets the hub write (never read) the adapter's password | Settings > Station > Adapter (`sizeup/cloud/adapterpass.py`, #465) |
| 21 | `21-google-maps-key.sh` | a street-view browser key into SSM | not used by this tree yet |
| 22 | `22-preplan-docs.sh` | changes nothing: checks the backups bucket is fit for site documents | [Pre-plan points and site documents](#pre-plan-points-and-site-documents-456-459) |
| 23 | `23-deploy-ssm-describe.sh` | `ssm:DescribeParameters` for the deploy role | [the deploy's SSM guard](#a-deploy-that-checks-itself) |
| 25 | `25-station-logs.sh` | the log group `/sizeup/station`, the task role's policy | [Station logs](#station-logs-cloudwatch) |
| 26 | `26-intel-bedrock.sh` | a model grant for pre-alert inference | [Listen links and inference](#listen-links-and-inference-intel); inference stays off until Settings turn it on |
| 27 | `27-listen-links.sh` | a `listen/` prefix in the audio bucket, with a one-day lifecycle rule, for the push's Listen link | [Listen links and inference](#listen-links-and-inference-intel) |
| 28 | `28-replica-watch.sh` | the deploy role may read `replica-watch.json`; metric filters and alarms for a bad replica and task churn | [Replica checks](#replica-checks) |

Also there: `status.sh` (read-only: where the setup stands) and `env.sh` (the names the steps share). A step that adds a
secret the task definition names must run **before** the deploy that names it
([the SSM guard](#a-deploy-that-checks-itself) refuses otherwise).

## Packaging and the Fargate task

`Dockerfile`: `python:3.14-slim`, linux/arm64 (amd64 builds too), non-root user `sizeup` (uid 10001), `pip install
".[docs,intel-llm]"` (pypdf, PDFium and Pillow for [site documents](#pre-plan-points-and-site-documents-456-459); the
Anthropic SDK with boto3 for the intel inference stage, pinned by `deploy/hub/constraints-intel-llm.txt`), `data/`
included, Litestream 0.5.18 pinned and sha256-checked, health check on `/healthz` (a Python one-liner: slim has no
curl). `/healthz` answers 200 with `{ok, version, build, role, station, public_url}` while the process serves (it
doesn't depend on the station). Build with `--build-arg SIZEUP_BUILD=$(git rev-parse HEAD)`: the full sha (the deploy
workflow passes it); stations follow it.

One task (1 vCPU, 3 GB, arm64, Fargate's default 20 GB ephemeral disk: `deploy/aws/taskdef.json`), desired count 1:

* **hub** container (this image); its task role may call `polly:SynthesizeSpeech` (`11-polly.sh`). Entrypoint `deploy/hub/entrypoint.sh`:
  * `LITESTREAM_BUCKET` set: `python -m sizeup.handoff`, the supervisor ([Deploys](#deploys-the-hotcold-handoff)):
    the leader lock, the standby's followers, then `litestream replicate` (no `-exec`) and `python -m sizeup` as
    its children, with `deploy/hub/litestream.yml` (bucket from `LITESTREAM_BUCKET`, prefix `LITESTREAM_PATH`
    default `sizeup-hub`, region `LITESTREAM_REGION` default `AWS_REGION`, a control socket for `litestream sync`,
    the WAL read into a file for S3 every `SIZEUP_LITESTREAM_SYNC_S` seconds, default 30, set in the image:
    [How often the replica is written](#how-often-the-replica-is-written);
    credentials from the **task role**, no keys). Its `/healthz` is on port 8089 (the task's health check).
  * unset: just `python -m sizeup` (local dev).
  * Environment and secrets: [the table below](#the-hub-containers-environment). The image sets
    `SIZEUP_STATE_DIR=/data`, `SIZEUP_CONFIG`, `SIZEUP_PORT=8090` and `SIZEUP_BUILD`.
  * Volumes: `shared` at `/run/sizeup-shared` (both containers) and `dvr`, the EFS access point, at `/data/dvr`
    ([Shared storage](#shared-storage-12-h-of-our-response-area-322)).
* **cloudflared** container: the same image, `deploy/hub/connector.sh` (cloudflared 2026.10.7, pinned and
  sha256-checked in the Dockerfile), `TUNNEL_TOKEN` secret from SSM. It starts cloudflared only when the hub's
  supervisor writes `/run/sizeup-shared/leader` (a task volume both mount). awsvpc: it reaches the hub at
  `http://localhost:8090` (the tunnel's public hostname points there). No published ports, no load balancer.
* `stopTimeout` 120 s on both (the handoff's bound), the init process on (signals, zombies), no `dependsOn`.
* The deploy workflow puts the new image in both containers (`.github/workflows/deploy.yml`, two render steps).

`deploy/hub/compose.yaml` is a local convenience only (hub + cloudflared sharing a network
namespace, a named volume for `/data`, no Litestream).

### The hub container's environment

What `deploy/aws/taskdef.json` sets (values and SSM names are in that file), and what the code reads beyond it:

| Variable | From | For |
|---|---|---|
| `LITESTREAM_BUCKET`, `LITESTREAM_PATH`, `AWS_REGION` | task definition | the backups bucket: Litestream, `leader.json`, `replica-watch.json`, the map caches. Set: the supervisor runs |
| `SIZEUP_PUBLIC_URL` | task definition | links in pushes, `/healthz` |
| `SIZEUP_SHARED_DIR` | task definition (both containers) | the `leader` file the connector waits for |
| `SIZEUP_ATTACHMENTS_BUCKET` | task definition | [Incident attachments](#incident-attachments-323) |
| `SIZEUP_AUDIO_BUCKET` | task definition (#454) | [Audio in S3](#audio-in-s3-414) |
| `SIZEUP_PREPLAN_DOCS_BUCKET` | task definition | [site documents](#pre-plan-points-and-site-documents-456-459), prefix `preplan-docs/` |
| `SIZEUP_ALERT_TOPIC`, `SIZEUP_STATUS_TOPIC` | SSM secrets | [the push topics](#the-alert-and-status-topics-ntfy) |
| `SIZEUP_511NY_USER`, `SIZEUP_511NY_PASS` | SSM secrets | [511NY](#highway-layers-cameras-incidents-signs-mileposts-the-thruway-511ny) |
| `SIZEUP_AISSTREAM_KEY` | SSM secret | [Vessels](#vessels-ais) |
| `TUNNEL_TOKEN` | SSM secret (the cloudflared container) | the Cloudflare Tunnel |
| `SIZEUP_ACCESS_TEAM`, `SIZEUP_ACCESS_AUD` | optional (the config file has both) | Cloudflare Access identity |
| `SIZEUP_INTEL_TOPIC`, `SIZEUP_MTA_KEY`, `SIZEUP_STATUS_TOKEN` | optional, not set today | a topic for intel alone; an MTA key; another status token |
| `SIZEUP_HANDOFF_SKIP_REPLICATION_CHECKS` | optional, an operator's override | [the override](#the-operators-override) |
| `SIZEUP_REPLICA_CHECK_MIN`, `_LEADER_CHECK_MIN`, `_LEADER_FIRST_MIN`, `_FOLLOW_S`, `_FULL_H`, `_PUSH_MIN`, `_MAX_MEM_PCT`, `_MAX_PSI`, `_MAX_CPU_PCT` | optional | [Replica checks](#replica-checks): 10, 360, 3, 60, 24, 30, 85, 10, 60 |
| `SIZEUP_STATION_LOG_GROUP`, `SIZEUP_HUB_LOG_GROUP` | optional | [station logs](#station-logs-cloudwatch): `/sizeup/station`, `/ecs/sizeup-hub` |
| `SIZEUP_CACHE_S3=off` | optional | the map caches local only |
| `SIZEUP_LEASE_FILE`, `SIZEUP_APP_GATE`, `SIZEUP_RUN_DIR`, `SIZEUP_CONTROL_PORT`, `LITESTREAM_SOCKET` | the supervisor and the entrypoint | the fence, the warm app's gate, the run dir (`/tmp/sizeup-run`), the control port (8089) |

A secret named in the task definition must exist in SSM before the deploy: step 1 of
[the deploy's checks](#a-deploy-that-checks-itself) refuses otherwise.

## Code

`sizeup/cloud/`: `station.py` (StationLink: outbox, forwarder, state, jobs), `autoupdate.py` (the station follows the
hub's build: `Watch` in the station, the root updater), `stationmode.py` (Settings → Station → Hub link and the
station page's hub link: on / off at runtime, state/cloud.json, the Keychain), `outbox.py`, `client.py` (kept-alive
HTTPS), `hub.py` (Hub: ingest, health, jobs; HubApp; the audio retention and uploader; the audio's S3 store is
`sizeup/audiostore.py`, tests `tests/test_audio_store.py`), `health.py` (station health: the model, the alerts,
`/api/cad/health`, `/api/station/status`; `sizeup/notify.py` the pushes, `health.js` / `health.css` Settings → Station
→ Health, `tools/deploy_check.py` the deploy check), `hubstore.py` (hub.sqlite, audio.sqlite), `access.py` (Cloudflare
Access identity; the gate is in `sizeup/web/server.py`, the operator in `sizeup/cad/api.py` and `Settings.person`; the
activity log in `sizeup/cad/activity.py`). Seams in `sizeup/app.py`: `_emit`, `_heard`, `_page_heard`, `_retext`,
`_stt`, `_aws_start` / `_aws_done` / `_aws_failed`, `set_channel_prefs`, `make_app`; in `sizeup/cad/service.py`:
`remote_voice`, `_render_hub`, `audio_blobs`, `cloud`, `radio_ctx`. The voice: `sizeup/polly.py`. Speech-to-text per
channel: `sizeup/channels.py`, `sizeup/transcribe.py`, `sizeup/aws.py`. The station page:
`sizeup/web/static/station.html`, `station.js`, `hublink.js`, `station.css`; its routes in `sizeup/web/server.py`.
Tests: `tests/test_station_page.py`, `tests/test_polly.py`, `tests/test_cloud.py`, `tests/test_stationmode.py`,
`tests/test_access.py`, `tests/test_roles.py`, `tests/test_activity.py`, `tests/test_channels.py`,
`tests/test_transcribe.py` (fakes: `tests/fake_transcribe.py`), `tests/test_autoupdate.py`,
`tests/test_station_install.py`. The county GIS layers: `sizeup/gis.py` (`tests/test_gis.py`, fixtures
`tests/fixtures/wcgis/`; only what changed: `tests/test_gis_cache.py`), `sizeup/web/static/gislayers.js` (a group in
maplayers.js's Layers box). The map caches' S3 copies: `sizeup/cachesync.py` (`tests/test_gis_cache.py`). The hot/cold
deploy (#247): `sizeup/handoff.py` (the supervisor), `sizeup/leaderlock.py` (the S3 lock), `sizeup/fence.py` (the
app's side), `deploy/hub/connector.sh`, the drain in `sizeup/web/server.py` (`Gate`, `WebServer.drain`), the pill in
`sizeup/web/static/live.js` (`LiveConn`), the station's `Backoff` in `sizeup/cloud/client.py`
(`tests/test_handoff.py`, `tests/test_deploy_handoff.py`). Metro-North's trains: `sizeup/trains.py`
(`tests/test_trains.py`, fixtures `tests/fixtures/mta/`), `sizeup/web/static/trains.js` (a group in the Layers box,
and the event's "Trains approaching" panel). Aircraft near HPN: `sizeup/aircraft.py` (`tests/test_aircraft.py`,
fixtures `tests/fixtures/aircraft/`), `sizeup/web/static/aircraft.js` (a group in the Layers box). Weather and water:
`sizeup/weather.py` (`tests/test_weather.py`, fixtures `tests/fixtures/weather/`), `sizeup/web/static/weather.js` (the
banner, the header, the tides, a group in the Layers box).

Since then: the replica watch `sizeup/replicawatch.py` (`tests/test_replicawatch.py`), the reseed tool
`tools/reseed_replica.py` (`tests/test_reseed_replica.py`), the deploy's checks `tools/taskdef_params.py` and
`tools/deploy_check.py` (`tests/test_deploy_ssm_guard.py`, `tests/test_deploy_check.py`), the STT catch-up
`sizeup/sttcatchup.py` (`tests/test_stt_catchup.py`), radio pre-alerts `sizeup/intel/` (`tests/test_intel.py`), the
station's logs `sizeup/cloud/logread.py`, `logship.py`, `cwlogs.py`, `sizeup/logscrub.py`
(`tests/test_station_logs.py`), the adapter's SSM credential `sizeup/cloud/adapterssm.py`
(`tests/test_adapter_ssm.py`), pre-plans `sizeup/cad/preplan.py`, `preplan_docs.py`, `sizeup/docstore.py`,
`docfiles.py`, `pdfcheck.py`, the audio's S3 store `sizeup/audiostore.py`, incident attachments
`sizeup/attachments.py`, the hub's CPU `sizeup/perf.py`.
