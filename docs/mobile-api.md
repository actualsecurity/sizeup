# Mobile app and `/api/v1`: design

> **Status:** design; parts are built, and sign-in and reads have been live since 2026-12-25. Decisions:
> [§11](#11-decisions), tracked in #556.
>
> **For:** a developer building the native iOS and Android app, and the maintainers who will build the API it uses.
> **Owners:** the hub, `/api/v1`, its OpenAPI specs, sign-in, pushes and the change log are **Platform** work, done by
> the existing maintainers. The native client is **App** work. The API contract belongs to the platform side and the app
> consumes it. Until the first specs land, the app developer can build the app shell, the sign-in UX against a mock of
> the auth endpoints ([§3.3](#33-auth-for-the-native-app)), and then generated clients as each spec merges.

Written from a read of `main` at `a3de36f` (2026-11-15). File:line references are to that commit and will drift.
**Unverified** marks anything not checked in code or measured.

Contents: [how to work on this](#how-to-work-on-this) · [1 current state](#1-current-state) ·
[2 a separate service?](#2-should-the-api-be-its-own-service-no-not-now) · [3 API strategy](#3-api-strategy) ·
[4 pushes](#4-pushes-to-the-app) · [5 media and maps](#5-audio-video-and-maps) · [6 location](#6-location-from-phones) ·
[7 OpenAPI](#7-openapi) · [8 everything else](#8-everything-else-a-second-consumer-needs) ·
[9 alignment](#9-alignment-with-other-work) · [10 plan](#10-phased-plan) · [11 decisions](#11-decisions) ·
[12 risks](#12-risks) · [could not verify](#could-not-verify) · [sources](#sources)

## Scope: read-only situational awareness

**The owner's rule: the mobile app is a situational-awareness tool.** It must not create or expose any way to
modify data in the hub or the Computer-Aided Dispatch (CAD) system, except the writes listed below.

- **The app may:** read incidents, units and alarms (`/api/v1`, read-only), and later receive notifications.
- **Out of scope until the owner says otherwise:** writes of any kind: unit status, acknowledgements, notes,
  dispatches and incident edits. There is no `writes` feature flag, so nothing can turn them on. The sections below that
  describe writes (idempotency, offline queues, `If-Match`, the writes pull request, issue #562) are **DEFERRED**, kept
  as design notes, not deleted.
- **The exact exception (decided by the admin, 2026-12-24).** Beside the app's own bookkeeping (sign-in sessions,
  push registration and a person's choice of notifications, in `hub.sqlite`), the app may write only:
  - a member's **own** status: their answer for a call, their duty
    ([§10.3](#103-responder-status-and-duty-567-spec-only)), and in or out of the area with the choice to share it
    ([§10.4](#104-in-the-area-d5-decided-2026-12-24)), and which firehouse their phone is at, which may set their duty
    ([§10.3](#103-responder-status-and-duty-567-spec-only), 2026-12-25). Every active member may set theirs;
  - a member's **own** company on their profile ([§10.5](#105-profiles-and-titles-1273)), never their rank,
    qualifications or app role;
  - for a member an admin has allowed to (**can send incoming page**, a permission of the person, not a role),
    **raising an incoming page** (a warning that a call is coming), and cancelling their own;
  - for a person an admin has **tied to a unit**, that rig's location while it is on a call, or that they are not in it
    ([§6.1](#61-rig-location-from-a-phone-1285)), kept in memory only.

  - for a person an admin has given **Add site information** (a permission of the person, whatever their role),
    a building's pre-plan points, address notes and site documents ([§5.4](#54-site-information-from-the-app-1327),
    2026-12-25; address notes 2026-12-27). This is the one write to the CAD's database the app makes, and only to those three kinds of record.

  Its bookkeeping also takes how long an alert took to reach the phone
  ([§4.3](#how-fast-alerts-reach-the-phone-1431), #1431), and the times it keeps name no person, phone or call.

  Nothing else on the hub. No write changes a unit, an incident, a note or an alarm.
- **Also written: the activity log.** The app's sign-ins and refusals are lines in the person's activity, and so is each
  place they look up ([§10.2.1](#1021-look-up-a-size-up-with-no-call-1257)).
- A read must not write either: `tests/test_api_v1_readonly.py` fingerprints every table of `cad.sqlite` around every
  read route and fails if one changes (for example, a person not yet on the user list is never added by a read).

**In one paragraph.** Do **not** break the API out into its own service. The hub is a single writer on SQLite with a
leader fence and 30 s Litestream replicas; a separate API task would either proxy every request to the leader (one more
hop, one more thing to hand over) or read data up to 30 s stale (unacceptable for dispatch). A volunteer department's
mobile load (tens of devices, a burst of a few requests a second at a tone-out) is small next to what the hub already
serves. Instead: a **versioned `/api/v1` surface inside the hub**, its own handler module with its own auth (hub-issued
per-device tokens after one Cloudflare Access sign-in), **resource-shaped** JSON described by **hand-written OpenAPI
3.1** with contract tests, a **cursor change log** (shared with a planned machine feed, `/api/feed/v1`) for resume,
**SSE in the foreground** and **APNs/FCM through Amazon SNS in the background**, and **short-lived signed media URLs**.
Headroom comes from moving the camera DVR out of the hub task or going to 1 vCPU (about +$15 a month), not from
splitting the API.

## How to work on this

For the app developer.

- **Run the hub locally:** [development.md](development.md) (setup, all-in-one, `tools/dev_seed.py` for invented
  calls). All-in-one has no Cloudflare Access, so every route is open: that is the place to prototype. For
  `/api/v1` itself, run `tools/mobile_hub.py`: it answers a made-up token, and runs the real sign-in (#558) with a
  made-up person in Cloudflare Access's place.
- **The contract:** `/api/v1` and its OpenAPI specs ([§7](#7-openapi)) live in this repo and are owned by the platform
  side. Generate the Swift and Kotlin clients from the specs at a pinned commit of this repo.
- **Changing the API:** open an issue here first that says what the app needs and why, then a spec-only PR (the YAML
  and its examples) for review. The handler follows in a separate PR, and the contract tests hold it to the spec. Don't
  build against an endpoint that is not in a merged spec, except the internal routes listed in
  [§10](#10-phased-plan) for throwaway prototypes.
- **Where the app lives:** a separate **private** repo (proposed, D10). It holds the hub hostname, bundle IDs, push
  setup and store metadata. App work is tracked there; this repo tracks the platform side.
- **Public repo:** this repo is public ([CLAUDE.md](../CLAUDE.md), "Public repo rules"). Specs, fixtures, issues and
  PRs here use synthetic data only: `example.org` hosts, made-up units and addresses. No hostnames, account IDs, keys
  or real incident data.
- **Never point a prototype at production.** Use a local hub (staging is deferred, D8; the production hub is shared only behind [the safeguards](#sharing-the-production-hub)).

---

## 1. Current state

### 1.1 The server

- Stdlib `http.server.ThreadingHTTPServer` with one `BaseHTTPRequestHandler` (`sizeup/web/server.py:380-1211`,
  `WebServer` 1214). No framework and no router table: `_get` (706-828) and `_post` (842-1047) are `if path ...`
  chains, and the CAD's routes are regexes in `sizeup/cad/api.py:315-345`. One thread per connection; each SSE stream
  holds a thread for its life.
- Dependencies: `numpy`, plus the optional `docs` and `intel-llm` extras (`pyproject.toml`). AWS calls are signed in
  the stdlib (`sizeup/aws.py:178 sign`, `202 presign`). There is no HTTP/2 client and no RSA *signing* (only
  verification in `access.py`). This matters for push ([§4](#4-pushes-to-the-app)).
- The route catalogue lives in module docstrings, not in a spec: `server.py:1-110`, `cad/api.py:1-300`,
  `cloud/hub.py:1-36`, `roads.py:95-113`, `dvr.py:34-45`, plus the layer modules.

### 1.2 Route inventory, by domain

About 117 documented routes in `cad/api.py`, 26 in `server.py`, 9 in `cloud/hub.py` and about 25 in the layer modules:
roughly 175. Auth is Cloudflare Access for people. GET routes are open to anyone signed in unless listed in
`ADMIN_READS` (`cad/api.py:351-365`). POST routes are checked against `WRITES` (`cad/api.py:370-401`; `needs()` 680,
`permit()` 695, `MAY` 403). Roles are viewer, dispatcher, app_admin and platform_admin (`sizeup/rbac.py`; the old `admin` is platform_admin). `/whoami` carries `may` (the role), `tier` (platform | app | dispatch | read) and the legacy `admin` boolean, true for a platform admin only; gate on `may`/`tier`, not on `admin`. The v1 reads give an app admin and a platform admin the same content (premise and pre-plan levels read both as admin); Settings and the station routes are never in v1.

| Domain | Main routes | Auth | Shape |
|---|---|---|---|
| Live console | `GET /api/cad/state`, `GET /api/cad/stream` (SSE) | signed in | **UI blob** (`Cad.state`, `cad/service.py:415-468`): about 30 top-level sections (lists, units, incidents, unit_log, run_cards, map, overview, talking, paging, prealert, airport_alerts, intel, status_hints, alarms, radio_ids, sources, revs) |
| Monitor (legacy) | `GET /api/state`, `/api/stream`, `/api/scene` (`POST /api/incident/<id>/close` is removed: 410) | signed in / dispatch | UI blob |
| Incidents | `GET /api/cad/incident/<id>`, `/history`, `/search` (paged), `/incident/<id>/here`; `POST /api/cad/incident` plus actions `/<id>/{accept,dismiss,close,reopen,note,recommend,preview,dispatch,upgrade,attach,link,unlink,keep,feed-use,auto-undo}` | read / dispatch | resource reads; **RPC-style action POSTs** (fine for mobile) |
| Units | `POST /api/cad/unit/<id>/status`, `/station`; `GET /api/cad/incident/<id>/units?q=`, `/api/cad/rigs` | dispatch / admin | units have no standalone GET; they come only in the blob |
| Dispatch | `POST /api/cad/dispatch-mode`; `GET /api/cad/dispatch/<id>.wav`, `/api/cad/audio/<key>.wav`, `/tts/voices` | dispatch | actions + WAV |
| Alerts | `POST /api/cad/{prealert,airport-alert,hint,alarm}/<id>/...`, `GET /api/cad/alarms`, `POST /api/cad/intel/<id>/{dismiss,feedback}`, `GET /api/cad/intel/events?since=` | dispatch / read | resources (intel events: `since` cursor) |
| Radio / audio | `GET /api/cad/comms` (cursor pages), `/comms/sources`; `GET /api/audio/<id>.wav`; `POST /api/cad/radio-id`, `/radios` | read / admin | resources; audio is **WAV only** |
| Map layers | `/api/cad/{roads,gis,gis/<key>?bbox=,roadprojects,trains,weather,radar tiles,vessels,aircraft,airport,geocode,places}` | read | reusable resources with ETag, gzip and max-age (`server.py:633-645`) |
| Cameras / DVR | `/api/cad/cameras[?for=,area=]`, `/<id>/image`, `/<id>/stream/*.m3u8,.ts`, `/<id>/dvr`, `/dvr/index.m3u8`; `POST .../dvr/{pin,clip}` | read / dispatch | HLS proxied through the hub, cookie auth; at most 8 live streams hub-wide (`roads.py:237 STREAM_MAX`) |
| Pre-plans / docs / premise | `/api/cad/preplan[?bbox=]`, `/preplan/docs[/<id>/file]`, `/premise`; POST variants; upload with `X-Sizeup-Doc` (25 MB) | read / dispatch; restricted kinds filtered per role | resources |
| Attachments | `/api/cad/incident/<id>/attachments`, `/attachments/<id>/{index.m3u8,<n>.ts,audio.wav,download}`, `export.zip` | read, audited / admin delete | resources |
| Settings / admin | `/api/cad/settings`, `/settings/<section>` (about 30 sections), `/whoami`, `/activity`, `/notify`, `/health`, `/perf`, `/datasources`, `/logs`, `/stt/*`, `/intel`, `/adapter-password`, CSV exports | admin mostly | **UI-panel shaped** |
| Station radio control | `POST /api/{talkgroup,talkgroup-group,mode,adsb-receiver,reception,retranscribe,airband-ab,sources/reset}` | admin | actions |
| Station link | `/api/station/{events,state,jobs,jobs/<id>,aircraft,vessels,logs,hello,status}` | **Bearer** the station's own token (`cloud/stations.py`), Access exempt (`server.py:483`) | machine protocol: epoch + seq, long poll |
| Health | `GET /healthz` | none | tiny JSON |

No route returns HTML fragments. Everything is JSON, WAV, HLS or files.

**Blob versus resources.** By route count the API is mostly resources and actions. By bytes on the wire and by what
drives the screen, it is **one blob**: the full console state is about 160 KB uncompressed (`server.py:226`, #137), and
the console takes everything live from it. A mobile app cannot use the blob as a contract. Its sections mirror panels
(`map.markers` with draw sizes, `overview`, `run_cards_default`, `audio.label`), change with the UI, and are the same for
every viewer (one shared `Broadcaster`), so they cannot be filtered per role or per device.

### 1.3 Live updates today

- `Broadcaster` (`server.py:222-333`) rebuilds the state every 1 s, or at once on `poke()` with at least 0.25 s between
  pushes. It keeps each top-level section's JSON with the seq it last changed at. A client gets the full state once,
  then `{"_delta":1, <changed sections>, "_gone":[...]}`. Idle, only `time` changes.
- Ids are `<boot>.<seq>`. SSE `id:` is resumed by `Last-Event-ID` or `?since=`; the polling fallback uses `?since=`
  with `X-State-Id` (`_state` 647, `_stream` 1157-1195). The stream is gzipped per stream (`Z_SYNC_FLUSH`), opens with
  `retry: 2000` and 2 KB of padding for proxies, and `live.js` falls back to polling.
- **Resume does not survive a task handoff.** `boot` is random per process (`server.py:235`), so after each deploy every
  client downloads the full state again. Resume holds no history: a client that was away gets the current state, not
  what happened meanwhile. Fine for a console, wrong for "what did I miss" on a phone.
- The CAD rev bumps on no-op commits (#446 item 1), so rebuilds happen more often than needed.

### 1.4 Identity today

- `AccessVerifier` (`sizeup/cloud/access.py:110-215`): RS256 against the team's certs, `aud`/`iss`/`exp`. The token
  comes from the `Cf-Access-Jwt-Assertion` header, else the `CF_Authorization` cookie (`identify` 202). Identity is the
  `email` claim. Service tokens give `Identity(service=...)`, `person=False`.
- `_admit` (`server.py:478-495`): with Access configured, everything except `/healthz` and `/api/station/` needs a person
  (401 otherwise). Each verified request goes to `cad.visit` (activity, `activity.py:74`).
- **Fail-open trap:** `CadApi.permit` checks nothing when `who` is None or has no email (`cad/api.py:697-699`), and
  without a verified person `operator` is whatever the client sent. That is right for all-in-one, but **any new auth
  path that reaches `CadApi` without a person `Identity` is an unrestricted admin.**
- `sourcekeys.request_context(who)` gates other P25 systems' traffic per request (`sourcekeys.py:56-68`). The shared
  stream carries it only because every listener is verified.
- CSRF: `cross_site` (`server.py:364`) applies to the station and all-in-one only (`same_origin_only = role != "hub"`,
  424). On the hub, Access's SameSite cookie is the protection (#447).

### 1.5 Pushes today

- ntfy only (`sizeup/notify.py`), three kinds: ALERTS (emergency buttons, mayday, aircraft emergencies, airport
  pre-alerts), STATUS (system health) and INTEL (radio pre-alerts) (`notify.py:21-37`, `KINDS` 107). Topic names are
  secrets kept in Settings, never in the repo or logs. The protected topics of the third-party pre-alert app (which
  sizeup only reads) are derived, with a hashed backstop (`notify.py:42-56, 78-81`).
- **sizeup does not push dispatches to the crew today.** The department's paging and the third-party app do that. An app
  that pushes dispatches would be a new responsibility (D3).
- Intel pushes are composed from an allow-list (`intel/push.py`): no transcript words, talkers or radio IDs among the
  fields. Since 2026-11-17 the scrub runs only with `push_pii` off (Settings > Platform > Alerts > Intel; on by default). Caps
  (`intel/policy.py` `DEFAULTS`): 30 an hour, 200 a day, 10 per category an hour, with quiet hours and a digest.
- Listen links (`intel/listen.py`) are random S3 keys behind a presigned GET for 20 min. Audio is AAC/M4A at 24 kbit/s
  where ffmpeg exists, else 8 kHz WAV. The hub image has no ffmpeg, so production serves WAV at about 1 MB a minute.
- The outbound guard (`sizeup/outbound.py`, PR #541; follow-ups #545): `notify.publish`, `aws.sign/presign`, Polly and
  Bedrock refuse when outbound is off. Any new push channel must sit behind it.

### 1.6 Maps, media, location

- Maps: MapLibre GL JS (`static/vendor/maplibre-gl.js`) with OpenFreeMap vector tiles and glyphs
  (`app.py:3977-3978`), attribution OpenFreeMap / OpenMapTiles / OSM (`map-style.js:38`). **The style is built
  client-side in JS** (`map-style.js:48-195`), so a native client would have to reimplement it.
- Media under Access by cookie: clip WAVs, dispatch WAVs, camera HLS (live, DVR, attachments), site documents
  (streamed, no links, `server.py:497`).
- Location: `Cad.positions` is the single hook (`cad/service.py:303-306`). Ingest shape
  `{unit, lat, lon, at, heading?, speed?, source}` (`cad/mapview.py:32-50`), with fresh, stale and ignored ages.
  **No provider exists.** "Unit" means an apparatus. There is **no concept of an individual responder** (a person's
  status or location) anywhere in the code (only #43 and [cad-plan.md](cad-plan.md)).

### 1.7 Capacity

- The task is 1024 CPU units with 3072 MB (512 / 2048 until 2026-12) (`deploy/aws/taskdef.json`), plus the cloudflared sidecar. CPU is estimated at
  about 50% of 0.5 vCPU, mostly the DVR (**not re-measured here**; `perf.py`, #425, has the real numbers). Open CPU
  items: #446.
- Writes go to the leader only: the `Gate`/fence answers a write on a non-leader with 503 + Retry-After
  (`server.py:335-361`, `fence.py:11-34`). Replicas lag up to 30 s (the Litestream interval).

---

## 2. Should the API be its own service? No, not now

| Option | What it takes | Verdict |
|---|---|---|
| **A. Separate API task reading replicas** | A Litestream restore loop on the API task, 0-30 s stale; writes proxied to the leader | Stale incidents and unit statuses in a dispatch app are a safety problem. **No.** |
| **B. Separate API task proxying to the leader** | Two hops per request, handoff awareness in both, a second auth boundary, a second deploy | Adds latency and failure modes; the hub still does the work. **No.** |
| **C. `/api/v1` module inside the hub** (recommended) | A new package `sizeup/api/` with its own handler, routed from `server.py` before `/api/cad/`; reuses `Cad` and the store | Cheapest, correct consistency, one deploy. **Yes.** |
| D. Read-only follower for heavy reads | Search, history and exports from a replica on a small task | Only if search or exports ever hurt. **Later, if measured.** |
| E. Move the DVR out | Its own Fargate task (0.25 vCPU / 1 GB, about $11 a month), the hub proxying playlists | **The best CPU lever** if the DVR is the main consumer. |
| F. Raise the task to 1 vCPU / 2 GB | One line in the task definition | About **+$15 a month** (≈ $21 → $36 at us-east-1 list prices, $0.04048 per vCPU-hour and $0.004445 per GB-hour; **from memory, check**). Simplest headroom. |

**Load a mobile app adds (estimate).** About 40 enrolled devices, about 25 in the foreground at a tone-out.

- Foreground streams: 25 threads. Each event is built once; the per-stream cost is a small gzip (idle about 50 B/s).
- At a tone-out: 25 × (one incident detail + one changes catch-up) in about 10 s, about 5 req/s for 10 s, then a few
  status or "responding" POSTs.
- Background: no requests (push only).
- Location while responding (if built): 25 × one fix per 5 s is 5 req/s for about 10 minutes. Kept **in memory**, never
  one SQLite write per fix ([§6](#6-location-from-phones)).

That fits one 0.5 vCPU process *if* #446 item 1 (no-op rev bumps) is fixed. Mobile clients must never be wired to
`comms_rev`. Re-measure with `perf.py` after the first mobile beta and decide E or F on the numbers.

**When to revisit:** more than about 200 concurrent streams, a second department, or an external integration with its
own SLA. Then the split is a stateless edge (auth, rate limiting, fan-out of the change log) in front of the single
writer, not a second writer.

---

## 3. API strategy

One strategy for every consumer.

### 3.1 Surfaces

| Surface | Consumer | Auth | Status |
|---|---|---|---|
| `/api/cad/*`, `/api/stream`, `/api/state` | the web console (first-party, same deploy) | Access cookie | **unversioned, internal**: changes with the page; never documented as public |
| `/api/v1/*` | the mobile app, future first-party clients | hub-issued device token ([§3.3](#33-auth-for-the-native-app)) | **versioned, OpenAPI, compatibility promised** |
| `/api/feed/v1/*` (planned) | machine consumers | Access service token + bearer + scopes | versioned |
| `/api/station/*` | stations | Access service token + bearer, one per station once there are several | versioned protocol (`v` fields exist) |

The web console is not migrated to `/api/v1`. It may adopt v1 endpoints where useful, but it keeps its blob stream.

### 3.2 Conventions for `/api/v1` (and `/api/feed/v1`)

- **Versioning:** the major version is in the path. Changes within v1 are additive only (new endpoints, new optional
  fields, new enum values). Clients ignore unknown fields and treat unknown enum values as "other". A breaking change
  means `/api/v2`, served beside v1 for at least **12 months** or until the minimum supported app version passes it.
  Deprecation is announced with `Deprecation` and `Sunset` headers and in `/api/v1/meta`.
- `GET /api/v1/meta` returns `{api: "1.x", min_app: {ios, android}, features: {...}, server_time, epoch}`. It drives
  forced upgrades and feature flags.
- Errors are always `{"error": {"code": "machine_code", "message": "human text", "retry_after_s"?}}`. The 503 during a
  handoff carries `Retry-After` as today.
- Ids are stable strings. Times are **unix seconds (float)**, with `server_time` in `meta` and in every SSE event for
  skew.
- Every mutable resource has a `rev` (per object, not the global `store.rev`), an `ETag` on GET, and `If-Match` on edits (the edits part is DEFERRED: writes are out of scope, see Scope).
- Lists use cursor pagination (`?after=<opaque>&limit=`, response `{items, next}`). No page numbers in v1.
- **DEFERRED (writes are out of scope, see Scope):** Writes take an `Idempotency-Key` (UUID) header, stored 24 h per principal, the first response replayed
  ([§8](#8-everything-else-a-second-consumer-needs)).
- Every request carries `X-Client: <app>/<version> (<platform>/<os>; build)` for metrics and min-version enforcement.

### 3.3 Auth for the native app

**Can people sign in through Cloudflare Access and come back into the app? Yes.** The app sends the person to
Cloudflare Access in a system browser sheet, and they sign in exactly as on the web. The hub sees the Access JWT it
already verifies and hands a one-time code back to the app. The app trades the code for **hub-issued per-device
tokens**. This is option **B** below, decided and deployed (D1).

**What Access is configured with today:** email one-time PIN, no identity provider ([architecture.md](architecture.md),
[ROADMAP.md](ROADMAP.md), `sizeup/cloud/access.py`; [cloud.md](cloud.md) names an identity provider only as an
option). The design does not depend on the identity source: if one is added to Access later, the app gets it for free,
because that step happens inside Access's page.

**Hub endpoints:** OAuth 2.0 authorization code + PKCE (RFC 6749 / 7636, native-app rules of RFC 8252), standard so the
app can use **AppAuth-iOS / AppAuth-Android** instead of hand-rolled code.

**The flow.**

1. The app generates `code_verifier` and `state` and opens `ASWebAuthenticationSession` (iOS,
   `prefersEphemeralWebBrowserSession = true`, so no Access cookie stays in Safari) or a Custom Tab (Android) at
   `https://<hub>/auth/v1/authorize?response_type=code&client_id=sizeup-ios&redirect_uri=https://<hub>/app/signed-in&code_challenge=<S256>&code_challenge_method=S256&state=…&device_name=…`
2. **That path is under the existing Access application** (the whole hostname), so it needs no Access change. Access
   shows its login page; the person enters their email and PIN (or later the identity provider). Access sends the
   browser on to the `authorize` URL, and the request reaches the hub with `Cf-Access-Jwt-Assertion`.
3. The hub, in a dedicated handler:
   - verifies the JWT with the existing `AccessVerifier`;
   - looks the person up in Settings > Users and refuses a deactivated or unknown one with a page, not a redirect;
   - checks `client_id` and `redirect_uri` against a fixed allow-list (exact match);
   - answers a **page** naming the app, the phone and the person, with one button. Nothing is stored yet;
   - when the person presses it (a POST from that page: same origin, bound to their Access session and to what the
     page showed), makes the same checks again, stores the code for 60 s and answers `302 <redirect_uri>?code=…&state=…`.
     No code is made without the person's action.
4. The app calls `POST /auth/v1/token` (`grant_type=authorization_code`, `code`, `code_verifier`, `client_id`,
   `redirect_uri`, plus `platform`, `app_version`). The hub checks `S256(verifier) == challenge`, that the code is
   unused and unexpired, and the client and redirect. It creates the `devices` row and returns
   `{access_token, expires_in: 900, refresh_token, device_id}`.
5. API calls send `Authorization: Bearer <access_token>`. Refresh (`grant_type=refresh_token`) is **silent, no
   browser**.

**Details.**

- A deployed hub accepts **only https redirects** (iOS Universal Link, Android App Link): an app link is tied to the app
  the association files name, a custom scheme is not. PKCE ties a code to whoever started the request, not to a
  particular app, which is why both this rule and the confirm page apply. A custom scheme (`<bundle id>:/callback`) works
  only on the local `tools/mobile_hub.py`, which serves its own machine. `ASWebAuthenticationSession` with an https
  callback needs **iOS 17.4+**, so that is the oldest iOS that can sign in to a deployed hub.
- **Apple's association file is the one thing public.** Apple's CDN fetches `/.well-known/apple-app-site-association`
  with no credential, so that exact path has an Access application of its own that lets everyone read it (team ID and
  bundle ID, public by nature). Nothing else under `/.well-known/` is open: `assetlinks.json` (Android) stays behind
  Access, so Android's app links are not set up.
- The code is bound to the PKCE challenge and is never reusable; the confirm page is bound to the Access session.
- Access's own JWT is **never** given to the app. The hub reads it once at enrollment and discards it.

**Token lifetimes, refresh, revocation, logout.**

| Item | Value | Notes |
|---|---|---|
| Authorization code | 60 s, single use | stored hashed |
| Access token | 15 min | Compact token signed **HMAC-SHA256** with a key from SSM (`kid` for rotation), carrying `sub` (email), `did`, `iat`, `exp`. Stdlib only. The alg is fixed and never read from the token |
| Refresh token | A new one on every use; **30 days idle, 180 days absolute** (idle: [see below](#how-long-a-session-lasts-1252)) | Stored hashed. At the absolute limit the person signs in through Access again (one PIN email) |
| Reuse detection | A refresh token presented after it is dead **revokes the device** | When one may be sent again: [below](#device-sign-in-558-what-shipped) |
| Per-request check | The device is active and the user is active; role from `standing()` | Cached by settings rev, so a revoke or deactivation takes effect on the **next request**, not at token expiry |
| Revoke (admin) | Settings > Users > the person > Phones > Revoke | Deletes refresh tokens and the push endpoint, writes the audit log. The app's next call gets `401 device_revoked` and the app wipes its cache |
| Revoke (self) | The app's "Sign out", or one's own page in Settings > Users on the web | the same |
| Deactivate a user | Revokes all their devices | This is how a member is removed: taking them out of Cloudflare Access does **not** end the app's sign-in |
| Logout | `POST /auth/v1/revoke` (RFC 7009) for the device's tokens and push endpoint | No Access logout needed: the ephemeral sheet kept no Access cookie |
| Audit | `activity.py` gets `device_enrolled`, `refresh` (once a day, not each), `revoked`, `refused`, with device id, app version, IP, UA | |

#### How long a session lasts (#1252)

Decided by the admin on 2026-12-24. A phone that exists to be alerted stays signed in although nobody opens the app.

- **Working alert registration:** the phone is registered for push, it last reported notifications as allowed, and Apple
  has not refused it.
- **While it has one, the 30-day idle expiry does not apply.** The session still ends on revoke or deactivation.
- **180 days** after the sign-in through Cloudflare Access the session ends. Nothing extends it: not a refresh, not the
  registration. No alert is sent to the phone after it. Signing in again, before or after, starts a new 180 days in the
  same device slot.
- **`session_expires_at`** (unix seconds) is in every token answer. The app warns 14, 3 and 1 days before, and offers to
  sign in again. It should schedule those warnings on the phone when it gets the value, so that they appear although the
  app is not opened.
- **When the registration stops working** (alerts turned off, app deleted, refused by Apple, or the hub stops sending
  alerts), the idle rule applies again from the last use, **but not sooner than 7 days after the registration was last
  seen working**, and never past the 180 days. So a phone that was not opened for more than 30 days is not signed out at
  that moment: opening the app within the 7 days keeps the session.
- **How:** hourly, for each phone with a working registration, the hub moves the stored idle limit of its live refresh
  tokens to 8 days from now when it is less than 7 days away (one write a day at most). Every check of the limit follows.
  Nothing is moved past the 180 days, nor once the limit has passed. Until device push supplies the registration check,
  no phone has one.
- **What the hub cannot see:** iOS reports neither a deleted app nor alerts turned off in iOS Settings. The hub learns of
  the first when Apple refuses a send, and of the second when the app next runs. Until then the registration counts as
  working; the 180 days still apply.
- **A person's phone list** (Settings > Users > the person) shows when each phone was last used and when its session ends if it is
  not used again: the 180-day date with a working registration, else the idle date when that is sooner. A session that
  has ended is not listed as active. A phone that should no longer have access is revoked there.

**Options considered.**

**(A) The app sends the Access token itself on every call. Rejected.**

- Cloudflare's CLI tutorial has `cloudflared access login <url>` fetch a token and send it in a `cf-access-token`
  header, so Access does accept a user's token that way.
- The app could only get it through cloudflared's token "transfer" flow, which comes from cloudflared's source
  (`token/transfer.go`) and is **not documented as a public API**; the tutorial says the token is intended only for a
  command-line tool. Scraping `CF_Authorization` out of a web view is worse.
- Lifetime is the Access session (24 h by default; this deployment: 2 weeks) with **no refresh**: on email PIN, another email every day or week,
  sooner or later in the middle of a call.
- Revocation is per user, not per device, and the token opens the **whole hostname** (web UI, every `/api/cad` route).

**(B) Access on the app's paths admits only the app; the hub enforces its own tokens. Decided and deployed.**
**No Access Bypass policy on an app path, ever: only authenticated requests, nothing open to the internet.**

- **Access configuration** (`36-cloudflare-app.py` in `sizeup-aws`):
  - An Access application of their own for `/api/v1`, `/auth/v1/token` and `/auth/v1/revoke`, whose **only** policy is
    **Service Auth** for the app's own service token. The app sends it on every request (`CF-Access-Client-Id` /
    `CF-Access-Client-Secret`); without it Access refuses before the hub sees anything, the token paths included. It is
    built into the app from private settings and says nothing about who is using it: the hub's per-device token does.
  - **`/auth/v1/authorize` stays under the main application.** That is the one place a person meets Access, once per
    sign-in.
  - Apple's association file, above.
- **Tunnel, web app, station:** unchanged.
- **The hub still trusts nothing from the edge on `/api/v1/`:**
  - **A strict verifier, before any body is read:** `Authorization: Bearer` only; a fixed format and alg;
    constant-time MAC compare; `exp` with at most 60 s leeway; known `kid`; device and user active. Anything else is
    `401` and the connection is closed (as `/api/station/` does).
  - **No fall-through:** on `/api/v1/` the resolver never consults `access is None` and never yields `who=None`, which
    closes the `CadApi.permit` trap ([§1.4](#14-identity-today)). Cookies are ignored on `/api/v1/` (so CSRF does not
    apply). Device tokens are refused on `/api/cad/*`, and Access cookies on `/api/v1/*`.
  - **Rate limits** in the hub, a token bucket per address for requests with no token the hub issued and per device for
    the rest (the sign-in's numbers: [what shipped](#device-sign-in-558-what-shipped)); 429 with `Retry-After`. A
    Cloudflare rate-limiting rule is not part of the setup (#580).
  - **Small surface:** without a device token only `/auth/v1/token`, `/auth/v1/revoke` and `/api/v1/meta` answer (to
    the app), and `meta` reveals nothing beyond versions.
  - **Tests, required in the PR:** every `/api/v1` route returns 401 without a token, and with an expired, tampered,
    wrong-`kid`, `alg`-swapped, revoked-device or deactivated-user token, and with a station bearer, a feed bearer or an
    Access cookie; every `/api/cad` route refuses a device bearer; a code replay, a wrong verifier and a wrong
    `redirect_uri` are refused; refresh-token reuse revokes the device; a route-table test that every `/api/v1` route
    declares its role.
  - **Monitoring:** 401 and 429 rates on Health; a status push on a spike, through the existing error watch.
  - **Key handling:** the signing key in SSM, rotated by `kid`, two keys valid during the overlap.

**(C) Cloudflare Access for SaaS (OIDC). Second choice.** Access can act as a standard OIDC provider with optional
PKCE, a configurable access-token lifetime and refresh tokens; a refresh re-checks the user against the policies with no
browser. The app would run AppAuth against Cloudflare, and the hub would verify Cloudflare-issued tokens against that
client's JWKS. `/api/v1/` would still need B's Access application. Second choice because revocation is per user session, not per
device (the hub still needs its `devices` table and per-request check); there are two token issuers to reason about; and
**unverified:** whether a public client without a secret is allowed, whether app-link redirect URIs are accepted, and
whether the account's Zero Trust plan includes it. Pick C over B only to avoid running a token issuer in the hub; the
hub-side work is almost the same.

**Rejected outright:** an Access service token as a person's sign-in (the app's one token is shared by every phone and
identifies nobody), and WARP device enrollment
on volunteers' own phones (too heavy; revisit for department-managed devices).

**What the app developer gets from the platform side.**

1. A staging hub hostname and a test account, plus Apple and Google review accounts, on staging (PR 3).
2. Client ids (`sizeup-ios`, `sizeup-android`) and the exact redirect URIs. The app side supplies the bundle ID, Apple
   Team ID and Android package with its signing-certificate SHA-256 for the hub's `apple-app-site-association` /
   `assetlinks.json` (config, not secret).
3. The endpoints, in the OpenAPI spec: `GET /auth/v1/authorize`, `POST /auth/v1/token` (code and refresh grants),
   `POST /auth/v1/revoke`, `GET /api/v1/meta`, `GET /api/v1/me` (email, name, role, device id). Error codes:
   `invalid_grant`, `device_revoked`, `user_inactive`, `rate_limited`, `upgrade_required`.
4. Token rules: the lifetimes above; refresh on 401 `token_expired` or at 80% of `expires_in`; single-flight refresh;
   on `invalid_grant` / `device_revoked` wipe local data and go back to sign-in.
5. Storage (App): the refresh token in the Keychain (`kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`, so a
   push-triggered fetch works while locked after first unlock) or Android Keystore-backed storage; never in backups.
6. AppAuth (iOS and Android) works with these endpoints unchanged.
7. Until PR 2 lands: a local all-in-one hub (no Access, everything open) and a stub or mock of the auth endpoints.

### 3.4 Live updates for mobile

**What phones allow (platform facts, not measured here).** iOS suspends a backgrounded app within seconds to about
30 s, and its sockets die. There is no long-lived background connection except VoIP/PushKit (forbidden for non-calls) or
background location. Android Doze defers network access; a foreground service needs a visible notification and a
declared type. So: **foreground stream + background push + cursor resume.**

| State | Mechanism |
|---|---|
| App in foreground | `GET /api/v1/stream?after=<seq>&epoch=<e>` (SSE). Events `change` = a reference `{seq, epoch, kind: incident\|unit\|alarm, id, rev, at, server_time}` (no payload, no `op`: a deletion, or an alarm no longer listed, is an empty `rev`), each with `id: <epoch>-<seq>` (`hello` has one too: the cursor the stream starts from); resume with `Last-Event-ID`. An `event: heartbeat` every 15 s (not 1 s state pushes). Filtered per principal (incidents, units and alarms, by the reads' role rule; 503 without the sign-in) |
| Backgrounded or killed | APNs/FCM ([§4](#4-pushes-to-the-app)). The push carries a reference (kind, id), not the object |
| Back to foreground | `GET /api/v1/changes?after=<cursor>&limit=500`, then reopen the stream. `410 {oldest}` means the cursor is too old: resnapshot with `GET /api/v1/snapshot` (active incidents, units, open alarms) |
| Bad network | The same `changes` endpoint as a long poll (`&wait=25`, under Cloudflare's 100 s) (planned, not in #561) |

**Why not reuse the console's `Broadcaster`:** its ids reset on every handoff; it holds no history; its payload is the
UI blob, the same for every viewer; and it pushes every second even when idle, which costs a phone radio wake-ups.

**Why not WebSockets:** nothing needs client-to-server streaming, SSE already passes the Cloudflare Tunnel in
production, and native SSE clients are small (URLSession bytes, OkHttp-sse).

**One change log** (`sizeup/api/v1/changelog.py`), built once and shared with the planned `/api/feed/v1`: references
`(seq, epoch, kind, id, rev, at)` hydrated at read time, an epoch, 7-day retention, 410 when a cursor is too old, 409 on an epoch
change, at-least-once delivery deduplicated by `(kind, id, rev)` (`rev` is compared, never computed: below). `/api/feed/v1/events`, `/api/v1/changes` and
`/api/v1/stream` are three views of it with different scopes and hydrators.

- The epoch is new at every start of the hub (a random token held in memory): a cursor from an earlier run answers 409
  and the app resnapshots once, so a restore (Litestream may give back a hub.sqlite a second behind) can never hand a
  phone a seq it already has. The log never writes to cad.sqlite.
- Writes to it are batched off the request path, and none happen at startup (the startup-writes rule, PR #507).
- **As built (#561):** `sizeup/api/v1/changelog.py` (the log, the recorder, the feed), `changes.py`, `stream.py`, `rev.py`.
  The log lives in `hub.sqlite`; kinds are `incident`, `unit`, `alarm`, `responders`, `duty`, `incoming_page`, `dispatching` and `prealert`
  (section 4.5; the radio log and positions are not logged); a deletion is a row with an empty `rev`. `410 cursor_too_old` carries `oldest` (the smallest cursor still
  served), `409 epoch_changed` the new `epoch`. Events: `hello`, `change`, `heartbeat`, `close`.
  **DEVIATION from the design:** the SSE `id` and `Last-Event-ID` carry `<epoch>-<seq>` (not a bare cursor), so
  EventSource's automatic resume gets epoch validation; the plain `after` + `epoch` form still works, and a seq with no
  epoch (`after=57`, `Last-Event-ID: 57`) is a 400 `bad_cursor`. A device over its two streams gets the newest: its oldest is
  closed with reason `superseded`, also at the global cap, and its connection is shut if it does not end at once (the only
  429 is the global cap with no stream of the device's own).
  `rev` is a hash of the whole row: a confirmation oracle only for a row someone could already guess, no practical attack.
  The log's `rev` equals the reads' `rev`: `cad_follow` hashes the output of the reads' serializers
  (`Reads.incident_parts`, `unit` through `rev_of`), never a raw row, so a log entry's `(kind, id, rev)` is the `rev` of that
  object in `GET /api/v1/incidents` (list items and the snapshot) and `GET /api/v1/units`. A column the API does not show
  (a unit's notes, a caller's name) is not a change. The single-incident GET serves a bigger object (chronology, building
  notes, the person's role view), so its `rev` is its own: the app treats a log entry as "refetch the detail" and never
  compares revs across the two. The summary carries the newest chronology event's id (`last_event_id`), so a note or any
  other event on a call is a log entry for that incident. The reads' lists have a 1 s rebuild floor, so the log can
  announce a change up to about a second before a list GET shows it: a client that gets a change event refetches the
  single object (the detail GET is not cached; a list refetch may be one rebuild late).
  **Not built:** the `wait=` long poll, `/api/v1/snapshot` (PR 4), the machine feed's view (the log takes kinds per
  consumer for it), `meta.epoch` (still null). **Who may hear** is the sign-in's (#558): `Feed.visible` is the reads' own
  rule (the person is active and may `read`, asked of Settings; incidents, units and alarms) and `Feed.valid` is
  `AuthService.valid` (the device still signed in, asked every 5 s). A revoke, a sign-out, the end of the sign-in (30 days
  idle, 180 in all), a deactivation and a demotion end an open stream (`close` `revoked`); an access token that only
  expired does not. After a demotion the app reopens it (every role may read). A stream also ends after 30 minutes at most
  (`close` `max_age`, each a little sooner): the app reconnects within 5 s with a fresh access token and resumes by its
  id. Without the sign-in (no token key or no Access) nobody can be signed in, so both routes answer 401, and a config with `stream` but not `auth` refuses to start. Details: [cloud.md](cloud.md#the-apps-change-log-apiv1changes-and-apiv1stream-561).
- **Unverified:** which sources besides `radio_changes.seq` already have a monotonic sequence.

---

## 4. Pushes to the app

**Provider: Amazon SNS mobile push** (platform applications for APNs and FCM) through the existing stdlib SigV4
(`aws.sign`), D2.

- **Why SNS:** a direct APNs client needs HTTP/2, and FCM HTTP v1 needs RS256 signing of a service-account JWT. The
  stdlib has neither, so direct pushes would mean new dependencies (`h2`/`httpx`, `cryptography`) in the hub. SNS also
  falls under the outbound guard automatically, because it goes through `aws.sign`.
- **Cost:** SNS mobile push is free for the first 1M publishes a month, then about $0.50 per million (**from memory,
  check**). APNs and FCM are free. Apple Developer Program $99 a year; Google Play $25 once.
- **Unverified:** that SNS passes the APNs `interruption-level` / critical `sound` dictionary and
  `apns-push-type`/`apns-priority` through unchanged, and the FCM v1 message shape (see 4.1: still unproven after PR 7;
  prove it on a real sandbox build and an Android device).

**Critical alerts.**

- **iOS:** the Critical Alerts entitlement needs Apple's approval, granted case by case to public-safety and medical
  apps. **Apply as soon as the bundle ID exists; it can take weeks and can be refused.** Fallback:
  `interruption-level: time-sensitive` (no entitlement; breaks through Focus if the user allows it, not the mute switch).
- **Android:** a high-priority FCM *data* message, a notification channel with `IMPORTANCE_HIGH` and an alarm sound, and
  optionally a full-screen intent. Android 14+ limits `USE_FULL_SCREEN_INTENT` to calling and alarm apps through Play
  policy, so expect review questions. "Override Do Not Disturb" is a per-channel user setting.

**Targeting:** per device, not per topic. In `notify.Pushes`, a kind's message goes to its ntfy topic (unchanged)
**and** to every active device subscribed to that kind whose role allows it:

| Kind | Who may receive it |
|---|---|
| alerts, intel | everyone signed in |
| status | admins |
| dispatch (new, D3) | everyone signed in, or chosen units and companies |

Per-kind device preferences and quiet hours are stored server-side. Fan-out is one SNS `Publish` per endpoint (40
devices, about 40 calls) on the Notifier thread.

**Content rules.**

- **One compose path for ntfy and the app.** Title and body come from the same allow-list and `scrub()` as today: no
  names, talkers, radio IDs or plates. Exact addresses are allowed.
- Payloads cross Apple's and Google's infrastructure, so they carry `{kind, id, title, body}` and nothing more. The app
  fetches details after unlock with its token. On iOS a Notification Service Extension can enrich the notification on
  the device.
- Caps: the intel caps stay for intel. Per-kind caps for dispatch and alerts, generous but present, so a loop cannot page
  40 phones a second.
- **Listen in the app:** the push deep-links to `/api/v1/listen/<event>`, which returns a fresh short-lived media URL
  ([§5](#5-audio-video-and-maps)). The presigned 20-min Listen link stays for ntfy.
- Device pushes never touch ntfy topics, so the protected-topic machinery is unaffected.

### 4.1 Incoming calls: the phone ring and the incoming-page button (#1229)

The app warns every member that **a call is coming**, before it is in the system. Two things say so: the station phone
ringing (today's pre-alert, `sizeup/prealert.py`) and one big button for a member allowed to press it. **The hub side is served,
off by default** (`[mobile] features = ["incoming_page"]`, with `[prealert]` on). Nothing is sent to phones until the
pushes of section 4.3 are.

**It reaches nobody who does not have the app.** The station phone's existing ring alert stays in place alongside it,
until the admin says otherwise; a member with both hears both. The hub publishes nothing for this on ntfy, and never
publishes to the phone ring device's topic or its status topic.

| Endpoint | Who | What |
|---|---|---|
| `GET /api/v1/incoming-page` | every member | what is open or just ended, may I raise |
| `PUT /api/v1/me/incoming-pages/{key}` | a member with **can send incoming page** | one press |
| `PUT /api/v1/me/incoming-pages/{key}/cancellation` | whoever pressed | cancel it |
| `PUT /api/v1/me/incoming-pages/{key}/details` | whoever pressed, while they may still send | say what it may be |

**Audience (decided 2026-12-24).** Every active member with the app signed in, on by default. A person changes it with
their push choice for `prealert` (`PUT /api/v1/me/push-choices`, section 4.3, #1236): `critical` (the default),
`ordinary` or `off`, for both sources together, on all their phones. There is no separate switch for incoming pages. The hub has no list of who gets the phone ring, so this is not that list.

**How the ring comes in today.** On the hub, `PreAlerts` reads the ring device's ntfy topic (GETs only). Each message
is one row in `prealerts`, deduplicated by its ntfy id: `open`, then `matched`, `dismissed` or `expired`. A `[TEST]`
ring is never matched, and one received after its window is recorded as expired. None of that changes. The app alert is
a new thing the hub does with the same row.

**One pre-alert, two sources.** The button is a second source of that pre-alert, so the console shows it in the same
place and it matches the call the same way. There is no console button. The console row must say an incoming page was
sent, and by whom, not "Phone ringing".

- A pre-alert holds at most one ring and one press. A press or a ring **joins** the newest one that lacks its kind
  only when the ring and the press are within 2 minutes of each other. A press joins an open one, or one already
  matched. A ring joins a press's matched one only if it rang before that call was entered: a later ring may be the next
  call, so it is its own pre-alert and alerts as a ring always has. Two rings stay two pre-alerts, as today.
- Each source restarts the window: it expires the pre-alert window after the newest one.
- A new pre-alert matches a call made up to 2 minutes before, as a ring does now. It still alerts the phones, since it
  may be a second call.
- A press that joins sends nothing new when the call is already in, and the answer says which. A sender who says it is
  **another call** (`another_call`, a new key) always gets a pre-alert of its own, which alerts: past an open incoming
  page, an unmatched ring or a call already in.
- A dismissed, cancelled or expired one is never joined. A test ring is never joined, and a test or late ring alerts
  nobody.
- One matched call takes one press: a second without `another_call` is `already_raised`.
- A key refused as `too_old` stays refused, so an earlier copy of that press arriving late raises nothing.
- With the feature listed, the hub refuses to start without `auth`, `push` and `[prealert]`.
- A cancelled press is replaced by the next one on the same pre-alert (one the phone rang for too).
- A press whose key was cancelled before it arrived is answered `cooling_down` with `retry_after_s` 0.

**What a phone shows** is the push of kind `prealert` in section 4.3 (#1236), which has the payload, the critical and
stopgap levels, the APNs headers and the offline behaviour. One notification per pre-alert, id and collapse id
`prealert:<id>`, updated in place. It sounds when the pre-alert first alerts, and once more when the first press joins a
ring that is still open (decided 2026-12-29). It names the source, never a person; who pressed is on the screen it opens.

That second sound is at the level a press on its own has, on every phone that has the ring, and replaces the
notification in place. Only that first press gives rise to it: not a change of type, another person's press, a
withdrawal or a ring that follows the press. A phone hears it once at most: a press after a withdrawal adds nothing on a
phone that has heard it. A phone it has not reached yet (the send was refused) hears it when a press stands again. None is
made once the call is in, the pre-alert has ended or while the press is withdrawn. A phone that never got the ring gets
one sound for both. A send SNS gave no answer to goes again without the sound.

A press matched to a call at once still warns: silently on a phone that has already sounded critically for that call,
critically otherwise. A press sent as **another call** sounds either way (the hub records that on the press). One person's presses sound critically once in 2 minutes on a phone; each further one still
arrives, with the ordinary sound. That limit covers the sound of a press that joins a ring. The station phone's ring is
never held back.

| State | Title | Body | `phase` | Level and sound |
|---|---|---|---|---|
| Phone rang | Possible call | Station phone ringing | `new` | the person's: critical (or the stopgap) or ordinary |
| Button pressed | Incoming call | Incoming page | `new` | the same |
| Button pressed on an open ring (first press) | Incoming call | Station phone ringing and incoming page | `new` | as a press alone |
| The ring arrives after the press | Incoming call | Station phone ringing and incoming page | `changed` | `active`, no sound |
| Cancelled, but the phone rang | Possible call | Station phone ringing | `changed` | `active`, no sound |
| Matched | The call is in | the source, as before | `ended` | `passive`, no sound; `incident` opens the call |
| Dismissed | Dismissed | the source | `ended` | `passive`, no sound |
| Cancelled | Cancelled | Incoming page | `ended` | `passive`, no sound |
| Expired | No call came | the source | `ended` | `passive`, no sound |

While a press stands, a type its sender gave is in the title ("Incoming call: Structure fire") and the body is the source
alone. Once the pre-alert has ended the title says how, and the type leads the body ("Structure fire · Incoming page").

It expires as section 4.3 says for `prealert` (5 minutes, the default pre-alert window); a second source restarts the
window, and the change carries the new `expires_at`. Changes and endings go to the phones that were alerted, for what is
left of it and at least 2 minutes. A match does not replace the dispatch alert itself, which is its own.

**Who may press: a permission, not a role (decided 2026-12-24).** **Can send incoming page** belongs to a person.

- It is off for everyone at first, admins and dispatchers included. A viewer may hold it. It gives nothing else.
- An admin turns it on per person in Settings > Users, under that page's rules (an app admin cannot change a platform
  admin's row). Each change is audited: who, whom, when.
- While there is no admin yet, nobody holds it and nobody can give it, although everyone may then do what an admin does.
- Deactivating a person, or changing their email, turns it off; it is not restored by itself. A settings import neither
  carries it nor grants it.
- **Fail closed.** An unknown or deactivated person, or a permission the hub cannot read, raises nothing.
- The hub reads it fresh for every new press, so taking it away stops new ones at once. `can_raise` reflects it; an
  app that has not refetched may still show the button, and the press is a 403 `forbidden`.
- A page the person already has open stays. They may still **cancel** it, since that only stands an alert down, and a
  retry of an accepted key still gets its answer, which sends nothing.

**Against the route table (#581, #1225).** The route's `role` stays the floor, `read`, on these routes: deactivated is a
403 `user_inactive` there. The permission is a second check, in the raise handler only, and is not a level in
`sizeup/rbac.py`. Cancel has the floor alone, and reaches only the person's own keys.

**A retry cannot alert twice.** The app makes a `key` for each press. The hub keeps each key's outcome (24 h at least)
and looks it up before anything else.

**No wait.** While an incoming page is open, another press by anyone without `another_call` raises nothing: `already_raised`, showing who
raised it and when, and what is known of the alerts. A second sender cannot cancel it from the app (it is not
theirs); a dispatcher or admin can dismiss it at the console, as with a ring. Whoever may send
may press again at once after a cancel, their own or anyone's (decided 2026-12-25): `cooldown_until` is always null.

**Details (decided 2026-12-25).** The sender may say what the call may be: an event type (one tap, from the list's
`types`) and a note of up to 200 characters. Both are optional, with the press or after it while the page is open, and
never hold up or refuse a press: a type the hub no longer has is left out, a long note is cut. Unconfirmed.

- The **type** is in the notification's title ("Incoming call: Structure fire"), and leads its body once it has ended.
  Given after the press, or changed, it changes the notification in place without a sound.
- The **note** is the sender's own words, so it is never in a notification: only in the app and at the console.
- Both go with a cancel, and are kept in the event log and the CSV export.
- An older hub has no `types`: the app then offers and sends none.

**Cancel.** Only one's own press, from any of one's phones (`my_key`). It tells the same phones that were alerted.

**What the answers claim.** `accepted_at` means the hub has it: the console shows it. `delivery` says what became of
the phone messages, at most `handed_off` to the push service. Nothing says delivered or seen.

**The hub cannot be reached.** The app does not queue a press. It retries the same key for up to 30 s, then says in
large type that there is **no answer and it may not have been sent: use the radio or the phone**. When the hub is
reachable it asks once more with the same key: it answers what happened, or 409 `too_old`, and raises nothing. A
cancel may be queued.

**Audit.** Who and when, for the press, the accept and the cancel, with the device: in the pre-alert's own records, a
line each in the event log (as rings have), and the person's activity. Refused presses are in the activity too. Kept as
pre-alerts are (90 days, in the CSV export).

**What it writes.** The pre-alert tables in `cad.sqlite` and their event-log lines, plus the line a match puts on the
incident as for a ring. No incident, unit, note or alarm is created or changed. This is one of the app's few allowed
writes (see Scope).

**What `delivery` answers**, read from section 4.3's outbox, never waiting for a send:

- `queued`: a message is still going to `phones` phones (`null`: not worked out yet).
- `handed_off`: the push service took one for `phones` phones. A phone it refused, or one still being tried again, is not counted.
- `none` (`phones` is `null`): no phone has one or is going to: push is off, no phone is registered, everyone chose off, the push service refused them all, or it has taken nothing 30 s after the hub took the press. What was answered `handed_off` stays so (the phone may sign out after), and a read that fails never answers `none`.

**Delivery** is section 4.3's, built. The `incoming_page` feature flag is off until it is switched on, and needs `[prealert]` and the `push` and `auth` features on.

**Live updates** (#561): a change kind `incoming_page` (id `current`); the app refetches the GET.

### 4.2 The ring device posts to the hub (#1230)

The ring device (Tapout) keeps publishing its crew page to ntfy, which reaches subscribers **without the hub**. With a
key made for it, it also posts each event to the hub. **With no active key nothing changes**, and the hub still never
publishes to the device's topics. Code: `sizeup/cloud/tapout.py` (key and routes), `sizeup/prealert.py` (pairing and
health).

**Routes.** `POST /api/station/tapout/events` and `GET /api/station/tapout/hello` (`{ok, device}`: the key works; writes
nothing and is not counted as heard). Under `/api/station/`, as the speech-to-text workers' routes are, so the edge's bot
rule already leaves them out; their own Cloudflare Access application and service token.

**Key.** `tp1.<id>.<secret>`, the scheme of the stations' and workers' tokens: a platform admin makes it (Settings >
Platform > Stations > Tapout), it is shown once and stored as a hash. Rotate: the old one works until the new one's first
event, 24 h at most. Revoke: refused from its next request. It opens those two routes and nothing else; no other token
opens them. One key is active at a time. It is not a station: it has no row, and no part in which station is the hub's,
in coverage or in updates.

**Event** (JSON, 4 KB at most).

```json
{"v": 1, "id": "7f3a9c21-184", "type": "ring", "ago_s": 0.8, "at": 1767120000, "test": false,
 "code": "", "title": "", "text": "", "status": {}}
```

- `type`: `ring`, `heartbeat`, `boot`, `fault`, `recovered`, `note`.
- `id`: at most 40 of letters, digits, `.`, `-`, `_`; random at each boot, then a counter. A retry sends the same one.
- `ago_s`: seconds since it happened (the hub's clock decides). `at`: the device's own clock for a ring, the same second
  its crew message names; left out while the clock isn't set.
- `code`: `line_stuck`, `not_armed`, `low_memory`, `page_failed`, `page_late`, `ntfy_refused`, `restart_unexpected`,
  `update`, `other` (one the hub doesn't know is taken as `other`). `title` (200) and `text` (1400).
- `status`, on every type: `version, up_s, boots, seq, armed, line (idle|active|stuck), rssi, wifi_drops, heap,
  heap_block, rings, ignored, ring_mode, ring_min_ms, ntfy (ok|refused), hub_failed`. Unknown fields are ignored; a known
  one of the wrong type refuses the event.

**Answer.** 200 `{ok, id, duplicate, prealert}` only once the leader has committed it (`prealert`: the pre-alert's id for
a ring, else null). 400 bad event (don't retry), 401 `{error, reason}` (`no_token`, `token_unknown`, `token_revoked`),
413, 429 (too many refused requests; a good key is always served), 503 (not the leader, or the pre-alert is off: send the
same `id` again).

**One ring, one pre-alert.** Whichever path's copy comes first makes the pre-alert (one row, one alert, one log line);
the other only records its arrival, and changes nothing of the row. With a key, a ring within 3 s of one already
recorded **is that ring**, whatever its path or id: after a restart the device may send it again under a new id, and it
can't page twice within 8 s of the line going quiet. The copies are paired:

- by the ring time both name (the hub event's `at`; in the ntfy message, "at YYYY-MM-DD HH:MM:SS EDT", read in the zone
  it names), at most 3 s apart;
- when one of the two names none, the newest unpaired copy of the other path that rang within 2 minutes;
- without a time, one to one and never more than 10 minutes apart; test rings only with test rings, always.

An `id` (or ntfy message id) seen before does nothing, also after a restart. A ring older than the pre-alert window is
recorded and alerts nobody. Both arrival times are kept (table `prealert_copies`); Settings shows which came first. A
press of the incoming-page button (4.1) joins the ring whichever copy makes it.

**Health.** A heartbeat every 5 minutes. The hub path is **in use** once the active key has posted. Then each of these
is its own Health alert, several at once if they hold, pushed to our own status topic (one alert kind, `tapout`, muted
for a time only):

| alert | severity | holds while |
|---|---|---|
| `tapout:detector` | critical | the detector can't see a ring: the line is stuck, or not armed. A heartbeat ends it only when it says `armed: true` and the line isn't stuck (#608) |
| `tapout:ntfy` | critical | ntfy refuses the crew page: from any event whose `status.ntfy` is `refused` until one says `ok`. Once the device has been silent on the hub path for 15 minutes it is worded as last reported, with the time |
| `tapout:page:<ring>` | warning | 15 minutes after the first report of a real ring the crew was not paged for, one alert a ring: `page_failed`, or by title "Pre-alert NOT sent", "Undelivered call before restart", "ntfy quota exceeded -- CREW PAGE LOST", "ALERT DELIVERY FAILED" (not of a simulated ring). The ring is told apart by the time its report names, else by the report's words; told again, or by the other path, it is not pushed again. Never "Recovered" |
| `tapout:silent` | warning | nothing heard by either path for 15 minutes, counted from no earlier than the hub's start; one already open stays open across a restart |
| `tapout:fault` | warning | the newest other fault, or an unexpected restart: the next heartbeat ends it. The restart report (a `fault`, `restart_unexpected`) counts as ntfy's "Tapout restarted UNEXPECTEDLY" does, and so for its crash report |

A heartbeat from a device up less than 60 s (`status.up_s`) that says "not armed" raises nothing: it arms after 3 s of
quiet line, and its own "Ring detector NOT armed" fault comes at 60 s. A status message that still comes by ntfy counts
as heard and changes neither the window nor which "last heard" is shown. Critical ones are reminded as other critical
alerts are. Revoking the key ends all of them ("No longer watched", not "Recovered"), and the health is what the ntfy
status topic says again.

**On the device** (its own repository). The crew page is sent first; the hub post starts once that first attempt has
ended and retries with the same `id` for 2 minutes. Status messages go to the hub, and to ntfy when the hub didn't take
them. With no key on the device none of this runs.

### 4.3 Device push: the contract (#563)

**Served, and nothing is sent until it is switched on** (4.4). The app is to replace ntfy for responders and runs **beside it** until the admin says otherwise. ntfy
does not change. Every alert's id, sound and text are below; **critical alerts are the requirement**, time-sensitive is
only the stopgap until Apple approves the entitlement.

| Endpoint | Who | What |
|---|---|---|
| `GET /api/v1/me/push` | every member | is this phone registered, my choices, is critical on |
| `PUT /api/v1/me/push` | every member | register this phone's token and report what it may do |
| `DELETE /api/v1/me/push` | every member | remove it (sign-out; a revoked device is removed by the hub) |
| `PUT /api/v1/me/push-choices` | every member | which alerts, and how loud (all my phones) |
| `PUT /api/v1/me/push-tests/{key}` | app admins | one test alert to this phone only |

This replaces `/api/v1/devices/{id}/push` of the first design: the phone is the token's device, and the app's writes are
under `/api/v1/me/`. It needs the `push` and `auth` features.

**Kinds.**

| Kind | What raises it | Default | Expires after | Updates and end (silent) |
|---|---|---|---|---|
| `dispatch` | a new call: from the county feed, a 60 Control page, or a call typed in (emergency or not) | critical; a non-emergency event ordinary | 10 min | corrected type or address; Call closed; Cancelled |
| `prealert` | the station phone ringing; the incoming-page button once built (#1229) | critical | 5 min | The call is in; Dismissed; No call came |
| `emergency` | an emergency button or a mayday that is ours (below; a drill is ordinary) | critical | 15 min | location linked; Acknowledged; Ended; All clear |
| `aircraft` | an HPN airport pre-alert the alerts topic gets (or would), an aircraft emergency squawk | ordinary | 15 min | newer words heard; how it ended |
| `radio` | a radio pre-alert the pre-alert policy pushes, whether or not ntfy took it | **off** | 10 min | none |

- The hub's own health (the status topic) is not sent to phones: it stays on ntfy.
- **A person's choice** is `critical`, `ordinary` or `off` for the first three, `ordinary` or `off` for the last two:
  lowering only. Before saving a lower choice for one of the first three the app must show, and have confirmed:
  "**You may miss a call. This phone will not sound for [dispatches] when it is muted or in a Focus.**" (`off`: "You will
  not be told about [dispatches] by this app.").
- `radio` is opt-in, and only for roles the admin allows (app admins by default): these carry police traffic.
- A person who is deactivated or whose device is revoked gets nothing, from the next send.

**When a phone gets critical.** All of: the hub's `[mobile] critical_alerts = true`, the phone's last report is
`critical: authorized`, the kind is critical and the person has not lowered it, and it is not a drill. Otherwise a
critical kind is `time-sensitive` (the stopgap), with the ordinary sound.

**The payload** (`schemas/PushPayload.yaml`, one example per kind in `examples/PushPayload*.yaml`). Critical:

```json
{"aps": {"alert": {"title": "Structure fire", "body": "12 Example St"},
         "sound": {"critical": 1, "name": "default", "volume": 1.0},
         "interruption-level": "critical", "thread-id": "dispatch", "content-available": 1},
 "sizeup": {"v": 1, "kind": "dispatch", "id": "dispatch:412", "rev": 1, "phase": "new", "incident": "412",
            "at": 1767225600.0, "sent_at": 1767225600.412, "expires_at": 1767226200.0, "drill": false, "test": false}}
```

`sent_at` (optional: an older hub's payload has none) is when the hub handed that send to Amazon SNS, epoch seconds with
milliseconds, new on every attempt. `at` is unchanged. It says nothing about delivery.

**When it leaves.** The hub looks for what to send as soon as the CAD commits it (the commits of one step, and a burst,
are read together: 0.15 s of quiet, 0.6 s at most), and once a second whether or not anything told it to.

| | New alert | Change | End |
|---|---|---|---|
| `interruption-level` | `critical` (stopgap `time-sensitive`); ordinary `active` | `active` | `passive` |
| `sound` | critical: the object above; else `"default"` | none | none |
| push type | `alert` | `alert` | `alert` |
| APNs priority | 10 | 10 | 5 |
| collapse id | the alert's `id` | the same | the same |
| expiry | the table above | what is left of it, at least 2 min | the same |

**Answering from the alert** (#1268). `aps.category` is `"call"` on a `dispatch` of an open call (`"notice"` where that
event is a notice, with Acknowledge instead: §10.3), on the new alert and on
each change (a change replaces the notification, and its buttons with it). It is absent on an ending, a drill, a test
alert and every other kind, and on everything while the `responders` feature is off, so nobody gets a button the hub
would refuse. Every account that can be sent a call may answer it (the `read` role).

The app registers the category `call` with three actions, To station, To scene and Not coming, which work on the lock
screen and on an Apple Watch. Each sends `PUT /api/v1/me/incidents/{sizeup.incident}/response` (section on responder
status): no other write. So the app must be able to read its token while the phone is locked. A call that closed
meanwhile answers `409 call_closed`; the app says the answer was not recorded. An answer that could not be sent is said
so too, never dropped silently. An app without the category shows the alert as before.

`content-available: 1` goes with every `dispatch`, `emergency` and `aircraft` push, changes and ends too: iOS then also
wakes the app, which reads the call again for its lock screen card. iOS doesn't after a force-quit or with Background App
Refresh off, and may hold it back. The push type stays `alert`.

**What a push may say:** the call's type and its address, unit ids for an emergency, the channel. **Never** comments or
notes, a caller, patient details, a dispatcher's or anyone's name, or what was heard on the radio, except on an airport
pre-alert (below). An address is only
one that parsed as an address, a known place or a map result: never free text. None: the type alone. Titles are fixed
words and the department's type names: an emergency is "MAYDAY", "Emergency button" or "Radio emergency"; an airport
pre-alert is "Airport pre-alert", "Airport alert level 2 (full emergency)" (the level's meaning is the department's own
list's) or "Aircraft emergency near HPN".

**Airport pre-alerts say what was heard** (the admin's decision, 2026-12-27: the app never says less than ntfy). The body
has ntfy's facts, in at most 200 characters: what it is about, the newest words heard on the radio, the aircraft, the
place, "not dispatched" while nobody is sent, and how sure it is (not for a declared level). The aircraft's lesser details
give way to the words. This is for airport pre-alerts only: still no county comments, callers or names from the CAD. An
aircraft's emergency squawk carries ntfy's line about it. An ending says how and when ("Aircraft landed 17:22", "Alert
canceled 17:22", "Dismissed 17:22"), never who dismissed it or the reason typed.

An open one is sent again, silently, when it has something new: another level at once (a higher one sounds, as before);
"not dispatched" gone, or new words matched on the radio, its aircraft or place, not before 5 minutes after the last sound,
whose notification it would replace on a phone out of reach, and at most once in 60 s; words, 10 times after each sound.
Its position, talk with nothing matched in it, and a level read back with no new fact send nothing; the next send has the
newest of them. "Not dispatched" is not said while any call at the airport is being run. After its end only the end is
sent. "Aircraft landed" is said only when a safe landing of the alert's own aircraft was heard (the airport watch's rule), or
its ADS-B says so; else "Alert canceled". A pre-alert that cannot be read whole is told by its level, or
as "Airport pre-alert" when that cannot be read either, and Health says so. One already told keeps its better words.

A mayday or an emergency button whose details cannot be read is told as "Radio emergency", at its usual level and with its
usual sound, and Health says so; one already told keeps its better words. The CAD's rule still decides whose it is, and when it cannot tell, the answer is yes. If its
time, its level or its All clear cannot be read, only Health says so.

**It reaches the phone with its sound, or an admin sees that it did not.** A duplicate is better than a miss.

- Whether a send sounds is decided when it is made, from two things only: what Amazon SNS has already accepted for
  that phone of this call (nothing, an ordinary sound, a critical one; when), and how the call stands then. So a send
  that failed or waited keeps its sound, however often the words change first, for as long as the call is news (the
  "keeps for" time, counted again from an upgrade, a new mayday or a reopening).
- **An open mayday keeps longer.** While nobody has pressed All clear (acknowledged is still open; a drill keeps the
  ordinary times), an alert started in time and not delivered may be tried again, critically, until 4 hours after it was
  heard, and its text says when that was ("heard 19:00"). A critical one waiting at Apple expires then too. After the 4
  hours it is shown without a sound.
- **A first alert of a radio alarm** starts no later than ntfy's would (`first_alert_until`, about 33 minutes after the
  alarm ended or was last pressed). One first due after the All clear is still sent when alarm words were heard: an
  ordinary alert, never critical, "Already cleared: MAYDAY ...". A button resolved with no words heard is not. The All
  clear is read again before every try, and an All clear has the same collapse id as the alert it replaces.
- A send whose outcome is not known (timed out, a server error) may be on the phone: later changes and the end are sent
  to that phone too.
- After 10 changes to one alert, further ones go only to phones that have heard less than it now calls for. An end is
  always sent.
- Everything but a refusal of the message itself is tried again until the alert expires. If the hub cannot tell whether
  a person may have it (a passing error), it stays queued; only a definite no drops it.
- No cap drops a `dispatch`, `prealert` or `emergency`: an unusual number is shown to admins and still sent. `aircraft`
  and `radio` have hourly caps.
- A phone SNS rejects is marked and shown to admins, not deleted: a bad key would reject all of them.

**Update in place.** The collapse id is the alert's id, so iOS shows one notification per alert. A change or an end has
no `sound`; an end never has one, whatever the phone had before. `rev` counts up: ignore an older one. An end goes only
to phones that were sent the alert. An alert **sounds again** (`phase: new`) when a non-emergency event becomes an
emergency (counted from the upgrade, however old the call), a mayday is heard on a radio whose button already alerted,
an airport alert level is declared or raised, the radio pre-alert is pushed again, an incoming page first joins a ringing
pre-alert (section 4.1), or a closed or dismissed call is
reopened 10 minutes or more after it last sounded (sooner: updated silently; a phone never reached still gets its
sound). A notice that becomes an alarm sounds then. When the CAD merges one incident into another, the notification
carries over to the one that survives: it never says Cancelled for a live call. It is silent for a phone that has heard
what the phone heard of either one counts: it is silent for a phone that has heard either as loudly as the survivor now
calls for, and sounds for one that has not.

**A silent update never follows a sound closely.** For a phone briefly out of reach Apple keeps only the newest
notification of a collapse id, so a silent one sent straight after could take the place of the one that sounds. A send
without a sound therefore waits until 3 s after SNS took the last send with a sound of that alert to that phone (one
whose outcome is not known counts, from when that was known), then goes once, as the alert stands by then: an ending or an All clear waits no
longer than that. A send with a sound never waits; other alerts and phones are not held up.

**Once per call.** A phone is told a call is an emergency with one critical sound: not again when its type goes to
non-emergency and back, or when the CAD merges a card that already sounded into the call. A mayday, a declared airport
level and a reopen (above) are new things to hear. **An emergency page on a call the county has as non-emergency**
(attached, swept or merged) makes it an emergency for alerts from then, titled with what the page said; the event's own
type is not changed. A page whose type was not recognized counts as an emergency, as its own card would. Two incidents
that each alerted before anything joined them have sounded twice.

**A call that turns worse** (`sizeup/cad/worse.py`). An open call of ours that becomes clearly worse (a structure or
working fire, a second or higher alarm, a person not breathing or in cardiac arrest, a gas leak or explosion on an alarm or
investigation, people trapped), by a new page's statement or a change of type, sounds again once for each such step, as an
upgrade does: the same `dispatch` alert, titled "Now: ...", with a new `time`. No new kind or field. Each page is read
once (a second reading of it never sounds). A page sending people to headquarters or quarters (or relocating them to a station) is a step only when it also says
the call's address or place. The words are read without punctuation. A county type change more than an hour after the call shows on the console
only, and a page saying it later still sounds. A card whose first alert named no type sounds the same way. The county's
comments are not read for this. Not another department's call, a notice, a closed call or a weak transcription; nothing
goes to ntfy.

**What is critical (decided 2026-12-24).** Among new calls only emergencies are critical by default: any other call
makes an ordinary sound, and becomes critical if it is upgraded to an emergency. A mayday or emergency button, the
station phone's ring and the incoming-page button are critical. A person may lower any of these, never raise.

**How a new call sounds, beside ntfy.** ntfy sends every new county-feed incident alike, emergency or not, at priority 4;
sizeup sends ntfy nothing for a page's own card. Phones sound for both, and only an emergency is critical.

**What the app shows when it cannot reach the hub:** the payload's own title and body as sent. Nothing is fetched to
display a notification, and no notification service extension is needed. Opening one while the hub is unreachable shows
that text, its time (`at`) and "Can't reach the hub: this may be out of date". After `expires_at`, show it as old.

**No delivery claims.** The most the hub knows is that Amazon SNS accepted a message. No answer says sent or delivered.

**Amazon SNS and Apple.**

| Needed | How SNS carries it | Documented? |
|---|---|---|
| the payload (`interruption-level`, the `sound` object) | the `APNS` / `APNS_SANDBOX` string of `Publish` (`MessageStructure=json`) | custom payloads: yes. These two keys are not named, and passing them **unchanged is not promised** |
| push type | attribute `AWS.SNS.MOBILE.APNS.PUSH_TYPE` | yes |
| priority | `AWS.SNS.MOBILE.APNS.PRIORITY` | yes |
| expiry | `AWS.SNS.MOBILE.APNS.TTL` (`APNS_SANDBOX.TTL`), seconds from publish; SNS passes on what is left | yes |
| collapse id | `AWS.SNS.MOBILE.APNS.COLLAPSE_ID` (APNs: at most 64 bytes) | listed by name; its behaviour is not described |

Sources: AWS SNS developer guide, "Amazon SNS message attributes" (reserved attributes for mobile push), "time to live
message attribute" and "platform-specific payloads"; Apple, "Sending notification requests to APNs" and "Generating a
remote notification" (read 2026-12-24). Nothing found says SNS cannot carry any of them. **None is proven**: before
anyone relies on this, a test alert to a real phone must show each one (the test path below). If a critical alert does
not arrive critical, SNS (D2) has to be reconsidered.

**Apple's side, and a new app version.** A critical alert needs (1) Apple's approval of the Critical Alerts entitlement
for the app, (2) **a build signed with it**, which asks the person for critical alerts, and (3) the person allowing it.
An installed build made before the approval cannot be given the entitlement, so **one new app version is needed**; the
hub side is then one config change. Written this way from the start, that version only adds the entitlement: the app
reports `criticalAlertSetting` and handles both levels already. Time-sensitive needs the app's "Time Sensitive
Notifications" capability, no approval.

**What the app must do.** Ask for alert, sound and (in a build with the entitlement) `criticalAlert` permission; register
for remote notifications; `PUT` the token and both permissions **at every launch**, at sign-in, on a new token and when
a permission changed (it also tells the push service to use a phone it had rejected);
`DELETE` at sign-out; show the person, plainly, when critical alerts are not allowed and how to allow them; offer the
choices with the warning above; show app admins "Send test alert"; open `incident` on a tap; no handling is needed for a
notification to update or stay silent.

**Test path.** An app admin presses "Send test alert" (level `critical`): one "TEST: critical alert" goes to that phone
only. It works while `critical_alerts` is still off, so it is proven before the switch. Check on a real phone with the
mute switch on and a Focus active: it sounds; a second test a moment later is a separate notification.

**What an admin sees.** Settings > Station > Health, "Phone alerts": phones registered, **who has not allowed critical
alerts**, phones the push service rejects, sends that failed or expired, and calls not sent (too old or first seen late,
over a cap, switched off, over before they could be sent), for the last 24 hours, kept across restarts.

#### How fast alerts reach the phone (#1431)

The app tells the hub how long an alert took from the hub to the phone, so the delay of Apple
and the phone can be told from our own. The hub adds `sizeup.sent_at` to the payload (unix seconds with milliseconds,
taken just before each send). An alert without it is never reported.

`PUT /api/v1/me/alert-times`, every member: `clock_offset` (the phone's clock minus the hub's `server_time`, seconds)
and `items`, 1 to 20 of:

| Field | What it is |
|---|---|
| `push_id`, `rev` | the alert's `sizeup.id` and `sizeup.rev` |
| `sent_at` | as the payload said, on the hub's clock |
| `received_at` | or null: when iOS woke the app for this alert, on the phone's clock |
| `delivered_at` | or null: iOS's own date on the alert, still in Notification Center when the app next ran, or as it was tapped or a button on it was used, phone's clock |

- **`received_at` is an upper bound** on when the alert arrived: iOS may wake the app late. Only `dispatch`, `emergency`
  and `aircraft` carry `content-available`. There is none after a force quit or with Background App Refresh off. Null does
  not mean the alert did not arrive.
- **`delivered_at` is when iOS says the alert was delivered**, not when anyone saw or heard it. An alert that is tapped,
  or has a button on it used, leaves Notification Center, and the app takes iOS's date from that. There is none for an
  alert cleared, or replaced (a later `rev`), before the app ran, so what is reported leans to alerts tapped or left
  unread. Null does not mean the alert did not arrive.

**Best effort.** The app sends after the call has loaded, in the background, and never before or in the way of a read,
an answer or duty. An item is for one send (`push_id`, `rev`, `sent_at`). The app reports what it has at once, and a
later report may add a time that is missing. What could not be sent is tried again later, and dropped after a day.

**The hub** answers 204, whatever it did with the items. It finds an item by the phone, `push_id`, `rev` and `sent_at` in
its own log of sends (one row per send, with the kind and the level as sent, kept 2 days). A retry has a new `sent_at`;
it keeps the `rev` after a refusal, but after a publish whose outcome isn't known it gets the next `rev`. The hub drops
an item it doesn't find, one of a drill or a test, and one with neither time or a time that makes no sense once
`clock_offset` is taken off: more than 2 s before `sent_at`, or over an hour after it. A time up to 2 s before counts as
`sent_at`, for clocks and iOS's rounding, or the fastest alerts would be thrown away. Each send counts once, also across
a restart: a later report fills in a time that was missing and never overwrites one. A later item with a time that makes
no sense is dropped whole, and what was kept stays.

**Kept, 30 days:** the alert's kind, the seconds taken, its level, the app's version (of the sign-in, at the first
report) and the UTC day it was sent. While the send is in the 2-day log, the log ties the kept times to the phone and the
alert; after that (or once the phone is unregistered) a kept row has only the kind, level, app version, the day and the
seconds taken: not the person, the device, the title, the address or the incident. On a day with one alert of a kind, or
when one person has that app version, who or which call it was can be inferred. Admins read it on Health: median and
slowest per kind over the last 7 days, `received_at` and `delivered_at` apart, as they do not mean the same.

**Switch.** `[mobile] features` `"alert_times"`, off in the code; needs `push` and `auth`. Off: the path is 404, and an app
that does not see the flag in `GET /api/v1/meta` sends nothing.

**As built.** The log is `push_sends` and the kept times `push_times`, both in hub.sqlite, written only with the flag on.
A send is logged once its outcome is recorded and its slot freed, best effort (`push: send not logged` in the hub's
log). A report that beats the log, after a publish that timed out, is dropped. A database that stays busy is a 503 with
`Retry-After`. Both are pruned hourly by the leader, also with push switched off. On Health: one row per kind in Feeds,
"Alert time: &lt;kind>", as median / slowest (count).

#### Lock screen card

One Live Activity per phone for all open calls. It is beside the dispatch alert, which stays what wakes people: the card
never delays or replaces it. Features `live_card` (updates and the end of a card the app started; needs `push` and
`auth`) and `live_card_start` (started by push; needs `live_card`, and stays off until a phone has shown that the start's
own alert is no second banner beside the critical one). Both off. **As built: registration only**; nothing is sent.

| Endpoint | What |
|---|---|
| `PUT /api/v1/me/card` | the card's update token, with `activity_id`, `incident`, `environment`, `seq` |
| `DELETE /api/v1/me/card?activity_id=&seq=` | removed only if it is that card's |
| `PUT /api/v1/me/card-start` | the phone's push-to-start token, with `environment`, `seq` |
| `DELETE /api/v1/me/card-start?seq=` | removed |

`seq` is the phone's counter for these writes: one older than what the hub has changes nothing, whatever order they
arrive in, and answers as usual. Both need the phone registered for alerts and die with that registration; tokens are never
answered or logged. They are kept as they are in hub.sqlite (the device token is not: SNS keeps that one).

**On the card:** type, street (never an apartment; only a place on the map), running time, my answer, how many are
coming, the rigs, a mayday line, "as of". Two calls, then "+N". Never a name, radio words or a comment. The rigs line
names only rigs on scene or responding ("E1 on scene · E2 responding", "not confirmed" in words); when too long, on
scene first, then "+N". Notices never.

**Who, when started by push:** everyone the dispatch alert goes to, after it; not one who said "Not coming" unless the
call turns emergency; only a phone with no card registered.

**Sending.** Every push carries the whole state and a timestamp. At once, priority 10 (counts against Apple's hourly
budget): start, a second call, the address, mayday, all clear, closed. Gathered 15 s, priority 5 (does not count): answers,
counts, rigs. A newer state replaces one still waiting. `stale-date` 8 min ahead, refreshed every 5 min while open: past
it the card says "Tap to update · as of HH:MM". `apns-expiration`: counts, rigs and refresh 60 s; start 2 min; address,
mayday, all clear 5 min; end 4 h; one attempt 10 s. State and attributes under 1 KB (Apple's limit 4 KB).

**The content-state.** `schemas/CardState.yaml` is what the hub sends; `examples/LockScreenCard.json` has one call,
two calls, a mayday, closed and TEST, and is read by the hub's tests and (vendored) the app's.

- Attributes: `attributes-type` `CallAttributes`, `attributes` `{"call": "<incident id, text>"}` (the call it was started for).
- State: `calls` (0 to 2), `more`, `asOf`, `alarm` (left out or null: none). A call: `id`, `type`, `address`,
  `isEmergency`, `opened`, `answer`, `coming`, `isGoing`, `rigs`. Limits and what null means are in the schema.
- **Times** are plain numbers, unix seconds (since 1970). There is no date field, so ActivityKit's default decoding of
  dates (seconds since 2001) never applies: never add one as a date.
- The app needs only `asOf`, `calls`, and each call's `id` and `type`; anything else may be left out or null. It ignores
  a field it doesn't know, so an older app shows a newer state without it. A missing needed field or a changed type
  makes iOS drop the whole update: never remove or retype one.
- Only an app that registers a token is sent anything, and the first such version already reads all of the above.
- `closed`: `event` `end` with no calls, `dismissal-date` past.
- TEST (card-test): the card's real content with `TEST · ` in front of each call's `type` (the whole cut to 60); a
  standing `alarm` stays. With no call open, one line of `type` `TEST`, no address, `opened` 0 (`test_no_call`). The
  real state follows after 20 s; the TEST one goes stale after 60 s. The app takes either for a test and replaces it at
  once on real news (address, mayday, a second call, all clear, closed).
- The app's own updates keep the last `rigs` it was sent. The rigs line shows when one call is open.

**Limits.** iOS ends a Live Activity after 8 h (gone from the lock screen within 12); opening the app starts a new one.
Apple says nothing of Low Power, a force-quit app or a reboot before unlock: to be tried on a phone.

### 4.4 Device push: as built (#563)

The hub side of 4.3 is `sizeup/push/`, started from #656 by @bentdoug. It is idle until ALL of: the app's sign-in is
on (#558), a platform application variable is set, `[mobile] enabled` with `features = ["auth", "push"]` (push without
auth does not start), and this hub is the leader. Tests use a fake SNS only: nothing here has met real SNS or Apple.

A registration belongs to the signed-in device. Sign-out, a revoke and a deactivation remove it at once (the sign-in's
revoke hook); a sign-in that has run out, which calls no hook, is asked about at every send, and gets nothing.

**A working registration** (`PushService.working(device_id)` in `sizeup/push/service.py`, for the sign-in: such a phone is
not to be signed out for being idle) is: push on, the phone registered and allowing notifications, not disabled or
refused by SNS or Apple since the app last registered it or a send was last accepted, and, within the last 30 days, registered by the app or sent
something SNS accepted. The expiry rule itself is the sign-in's and is not changed here.

| Setting | What it does |
|---|---|
| `SIZEUP_SNS_APNS_SANDBOX_ARN` | the APNs sandbox platform application (debug builds) |
| `SIZEUP_SNS_APNS_ARN` | the APNs production platform application (TestFlight, store) |
| `[mobile] critical_alerts`, or `SIZEUP_MOBILE_CRITICAL_ALERTS` on the hub | Apple approved the entitlement: critical instead of time-sensitive. Default false; a value in the environment that is not `true` means false (unset or `none`: the file's) |
| Settings `notify.devices` | `off` (all kinds), and per kind `on`, `per_hour`; `radio.min_role` (default admin) |

The hub's task role needs `sns:CreatePlatformEndpoint` on the two platform applications, and `sns:Publish`,
`sns:SetEndpointAttributes` and `sns:DeleteEndpoint` on those applications and their endpoints: never `"*"`. AWS's
reference names topics as SNS's only resource type ("Actions, resources, and condition keys for Amazon SNS"), but SNS's
refusals name the platform application, for calls on an endpoint too. That is from other people's reports, not AWS's
documentation (read 2026-12-25; one report each for the three endpoint actions), so the first test alert has to prove it:
a refusal is in the hub's log as `push: ...: AuthorizationError`.

A thread ("push-watch", about once a second) reads what the CAD recorded and compares it with what was already composed
(`push_alerts` in hub.sqlite), so no dispatch, console or ntfy code calls push. Settings > Station > Health has a "Phone
alerts" row while the feature is on: how many phones, who has not allowed critical alerts, and what was not sent.

- When the CAD folds a page's card or a feed's duplicate into another incident it records it (`incident_merges` in
  cad.sqlite, in the same transaction as the dismissal; a reopen takes it off). Push reads that, not the timeline.
- An upgrade to emergency is recorded the same way (`incident_upgrades`), so it counts from when it happened.
- An emergency page on a non-emergency open event is recorded in `incident_page_emergencies`, in the transaction that
  puts the page on it; undoing that page's merge takes the record off again.
- What each phone has been given is kept per call (`push_given`), written only when SNS accepted a send; the rule that
  reads it is `sizeup/push/rule.py`. While a send to a phone is on the wire, that phone's next send of the same call (a
  merged card's included) waits; other phones do not.
- A page shown inside a county call ("Same call?") is that call: one alert, and no second sound unless an emergency
  page is in a non-emergency call. Taken out as maybe another call, it is told as its own; taken out only because the
  call is over, it is not.
- A heard alarm is open until its All clear (`held_until_clear`, sizeup/cad/alarms.py). Whether one of our radio alarms
  alerts is the CAD's rule (`Alarms.push_decision`; [which ones](cloud.md#which-emergency-buttons-are-pushed)), the
  same as for ntfy: our own units and fireground, a radio on one of our open calls, a mayday that names us. Not another
  department's button, nor its mayday on a shared channel (also when only its talker alias says it is theirs) unless one
  of those holds; in doubt it alerts. It is asked when the alert is composed and before a phone's first send; a later
  yes alerts then, with its sound, within the limit on a first alert above. A yes the CAD has acted on
  (`Alarms.on_push`) is kept by push and not taken back.
- After a gap (the hub down, or push off), calls older than 4 hours are read once, not sent, and counted in Health, back
  to 7 days. Health is also not ok for calls that closed before they could be sent. A reader that fails keeps its own
  place, and is asked for a stretch longer than 4 hours only every 5 minutes.
- A non-emergency call (from the feed, a page or typed in; never a notice typed in) sounds, never critically: `NON_EMERGENCY_QUIET` in `sizeup/push/sources.py`.

Known limits:

- A hub that dies between SNS accepting a send and recording it sends again: one notification, possibly two sounds.
- A call that reaches the CAD twice as two incidents (a page and a later feed record that are not joined) alerts twice.
- Publishing is 16 at once, and 8 more for emergencies only; the next is chosen by urgency each time one ends.
- iOS only. Tokens are not stored, only the SNS endpoint.
- Not verified: that SNS passes `interruption-level` and the critical sound object through (its documentation names
  neither), and the wording of its "already exists" error for a token it knows.

---

### 4.5 Pre-alerts in the app (#1461)

An open pre-alert stands above the calls until a call comes in, it ends or it runs out; closing its screen doesn't take it
away. Airport pre-alerts (60 Control's alert levels, HPN ATC, ADS-B) and radio intel are one kind of thing: one list, one
detail, `source` (`airport`, `intel`) says which. Code: `sizeup/api/v1/prealerts.py`.

- **The list** is `prealerts` in `GET /api/v1/snapshot` (`Prealert.yaml`): the open ones and those ended in the last 24
  hours, open first, 50 at most. 24 hours because the closed calls are listed that long, and so is the console's airport
  list: "what was that last night" is answered for both. A row: `id` (the push's alert id, `aircraft:<n>` or `radio:<n>`,
  so an alert opens it), `kind`, `source_name`, `title`, `about` (one line), `at`, `status` (`open`, or how it ended),
  `ended_at`, `end_code` with fixed `end_text` (`context_bundle.ended`'s, as the console's, #1462), `incident_id`, and `alarm_id` where an ADS-B alarm says the same.
- **Above the calls**: `status` is `open` and `incident_id` is null. A call made from it takes it over, and
  closing that call doesn't give it back. Only when the call is dismissed (never a real call) is the open pre-alert back on
  top. When the call is merged, `incident_id` is the one it went into, open or closed; null when that one was dismissed. `near_incident_id` says a call of ours is at its place; such a pre-alert
  stands above the calls like any other. For an airport one that is an active airport call that came in around it by any way,
  made up to 20 minutes after its last word or 5 before it was raised (20 for a call that is an alert already), not one
  placed off the airport or for another aircraft; left out when more than one fits. Only the answer says so: nothing is
  linked by it.
- **Nobody sent yet**: `dispatched` is `false` on an open airport one only when the hub knows it: a county feed acts and has
  said "ok" since the hub started and in the last 3 minutes (`Sources.seen_until`), and no call at the airport can be the
  one: none open, in whatever status, nor one made from 20 minutes before it on and closed. Its own call doesn't count
  while it waits here, is in no feed and no page, and never had a unit. `true` once the call made from it is active. Left out otherwise, and a client
  never reads a missing one as `false`. A call is known when the feed has been read, some seconds after 60 Control makes it.
- **How sure**: the detail's `confidence` (`low`, `medium`, `high`) and, for an airport one, `confidence_percent`, as ntfy
  says them. It is the alert's own, not the aircraft's match, which is in `aircraft_words`.
- **An ADS-B emergency's push** has its alarm's id, `aircraft:squawk-<alarm id>`, not the pre-alert's. The app matches it to
  the row by `alarm_id`; the detail answers that id too while the pre-alert is listed.
- **The detail** is `GET /api/v1/prealerts/{id}` (`PrealertDetail.yaml`), also for one past the list's 24 hours: the row,
  facts, the place, the aircraft in words as last known, and its radio, oldest first: `evidence` (what raised it) or what
  came after, `phase`, and the clip's id where there is audio (`/api/v1/clips/{id}/audio`). `following` is the channel to
  open a live listen on, `moved` where its radio went, `radio_open` whether more may come.
- **Made field by field** from `context_bundle.build`, never passed through. Not sent: comments, callers, who dismissed or
  accepted it, reasons and notes as typed, rules and votes, radio IDs, an aircraft's operator, a site's history. The radio
  is the bundle's `radio` (#1462); where that is missing, what raised it and the bundle's radio after it.
- **An unconfirmed intel place** is no more exact than its push: the block or the street, and a point rounded to 3 decimals
  with a circle of at least 150 m.
- **Who sees which**: airport for everyone who may read calls. Intel for whom the app's `radio` alerts are allowed
  (Settings, `notify` > `devices` > `radio` > `min_role`: admins unless changed): the row, the detail and the stream's
  change. To anyone else it is a 404. An intel event nobody was told of (log only, shadow, held) is not here.
- **One event kept as both** (the tower's own pre-alert and intel's airport event) is one row, by the console's rule
  (`sizeup/intel/airrows.py` `twins`): the pre-alert's, or intel's when only intel pushed it, and then a person who may
  not see intel has the pre-alert's. The other id opens the one shown, while it is listed: the answer's `id` is that one's.
- **Live**: a `prealert` change says a row changed; read the snapshot again. Sent when one is raised, tied to a call, has one
  near it, is dispatched or ends, at once; and when an open one's title or line changes, at most once in 5 s for each. Its radio is not
  announced and sends none: the open screen reads the detail again every 5 s with `If-None-Match` while `radio_open`, and on a
  `prealert` change. The change with the id `access` says that who may see radio intel changed (the setting, or
  somebody's role): the snapshot has the person's rows as they are now.
- **Old apps** ignore the field, but not the kind: at a change of a kind they don't know they read the board and the
  followed calls again. That is why the changes above are few. **Later**: an `aircraft` object with a position and its time can be added
  to the detail; clients must ignore fields they don't know.
- **No switch of its own**: on with `reads`.
- **Cost**: the list is shared by everyone and read again only when the CAD or intel wrote, 5 s at the latest: three indexed
  queries without the JSON (one of them the last day's calls), one for the feeds' health while one is open, one for the calls they are tied to, one for the rows
  that changed, and one for the twins when an airport event of intel's is listed and one of them changed. A kept detail costs one or two small queries: whether its
  row is still the same. A detail is shared for up to 5 s. Measured
  with 50 rows, each tied to a call, on a busy Mac with a small database in memory: the list 3.7 ms and 4 queries the first
  time, 0.9 ms and 3 when nothing in it changed, none from the cache; a detail with 31 transmissions, tied to no
  call, 2.3 ms and 16 queries.

## 5. Audio, video and maps

| Media | Today | For the app |
|---|---|---|
| Clip / dispatch WAV | `GET /api/audio/<id>.wav`, `/api/cad/dispatch/<id>.wav` with the cookie | `GET /api/v1/media/clip/<id>` with a bearer returns `{url, expires_at}`: an **S3 presigned URL** (clips already in S3) or a **hub-signed media URL** (`/m/<token>`, HMAC, 5 min, bound to the device and the object). AVPlayer and ExoPlayer can't reliably send `Authorization` on streamed media, hence URLs |
| Live radio and clips | console only | [§5.1](#51-radio-audio-live-and-recorded-564): the token in a header, no signed URL |
| Listen | presigned S3, 20 min, random key | reused as is |
| Format | WAV (no ffmpeg in the hub image) | WAV is about 1 MB a minute. **ffmpeg in the hub image** (D11) gives AAC at 24 kbit/s, 0.18 MB a minute, before the app plays much audio on cellular. The image grows by about 40-80 MB (**unverified**) |
| Camera live HLS | proxied, cookie, 8 streams hub-wide | a hub-signed token in the path; the hub **rewrites playlists** so every chunklist and segment URL carries it. Mobile viewers count against `STREAM_MAX` (8), so the app shows "busy" gracefully. About 26 KB/s per stream |
| DVR / attachments HLS | `/dvr/index.m3u8`, `/attachments/<id>/index.m3u8`, audited | the same token rewriting; views still audited per person and device |
| Site documents | streamed, no links | [§5.2](#52-site-documents-1256): the token in a header, no signed URL, as recordings. Nothing kept past the call |
| Map | MapLibre GL JS + OpenFreeMap, style built in JS | **MapLibre Native** (iOS and Android, BSD) with the same tiles. The style moves to the server: `GET /api/v1/map/style.json`, generated from one source shared with `map-style.js`, so both clients match. OSM data is ODbL: attribution is required in the app |
| Layers | GeoJSON with ETag | the slow ones whole, by version ([§5.3](#53-map-layers-565)). Others (large or live) are not designed yet |

**Unverified:** OpenFreeMap's terms for app traffic and offline packs (free, keyless, no SLA; confirm before shipping
offline maps, or self-host PMTiles of the response area); the camera sources' terms for redistribution to mobile viewers.

### 5.1 Radio audio: live and recorded (#564)

A responder on the way hears the channel, on cellular, with the phone locked, often in a car. Speech-to-text mishears;
the recording is the truth. **Both halves are built, each behind its own feature:** the recordings (the list, a
channel's newest transmissions, a clip's audio and the rows' new fields) behind `media`, and live listening
(`sizeup/api/v1/listen.py`, over the console's live lane) behind `listen`, which needs `media`. `listen` is off until it
has been tried on a real phone (the spike below). All need a signed-in device with role `read`.

| Endpoint | What |
|---|---|
| `GET /api/v1/channels` | the channels the person may play, with a busy hint |
| `GET /api/v1/listen?channel=…` | listen live: one long NDJSON answer |
| `GET /api/v1/listen/{listen_id}/keep` | still listening |
| `GET /api/v1/listen/{listen_id}/end` | stop now |
| `GET /api/v1/channels/{key}/recordings` | a channel's newest transmissions (`limit`, `since`) |
| `GET /api/v1/clips/{id}/audio` | a recording |

All are GETs. A listen is a lease in the hub's memory: it changes no dispatch data and writes no database. The call's
transmissions are already in `GET /api/v1/incidents/{id}` (`radio`), each with `has_audio`, `duration_s`, `channel_key` and, for a page, `voice_at_s`.

**Who may hear what** is checked on the hub at each request, for the list, a channel's recordings, a call's rows, every
clip by its own id (and, when built, every new transmission of a listen). Encrypted, Record off, and tier off or
activity-only channels are refused: not listed, `has_audio` false, `channel_key` null, the clip a 404. So is a
talkgroup the station has not listed, since nothing says it may be played. After a hub restart the last talkgroup rows
the station sent are used until it reports again (#1248), so what was playable stays so with the station away; one
turned off from the hub meanwhile is refused at once. One turned off at the station itself while it can't reach the hub
is not known here until its next report. Another P25 system's traffic is
for signed-in people, and a device always is one. **One difference from the console:** its `/api/audio` still plays a
clip recorded before Record was turned off; the app does not.

**The live rules** (#986): the station streams a channel only while some listen or console listener holds it. Live
chunks are never stored, never shown as a recording, never sent to speech-to-text. The recording is the clip.

#### Live format

The hub already has the audio as 250 ms chunks of 8 kHz μ-law in a shared in-memory ring (`sizeup/cloud/liveaudio.py`).

| | Raw chunks + `AVAudioEngine` (**recommended**) | HLS + `AVPlayer` | Endless AAC/MP3/WAV + `AVPlayer` |
|---|---|---|---|
| Delay after key-up | about 1.3 to 2 s (#1036's budget, the web player) | 4 s at best with 1 s segments; 18 s or more with Apple's 6 s target | unknown: the player's own buffer |
| Data while talking | 11 KB/s (mu-law, base64, JSON), about 40 MB per hour of speech | at least 4 KB/s (AAC 32 kbit/s) plus playlists | 4 KB/s or more |
| Data while quiet | keep-alives and `keep`, about 1 MB an hour (estimate) | silent segments, about 14 MB an hour or more | silence, continuous |
| Hub CPU and memory | no encoding; see the cost below | an encoder and segmenter for each listened channel; ffmpeg in the image | an encoder for each channel |
| New hub code | a follow-many-streams reader over the ring | encoder, silence filler, segmenter, playlists, auth for media | encoder, silence filler |
| Sends the bearer header | yes (`URLSession`) | no supported way: needs a signed URL or cookie | the same |
| Locked screen | **must be proven on a phone** | the documented way | undocumented for live |

Why not HLS: Apple's authoring spec asks for 6 s target durations and at least six segments in a live playlist, and RFC
8216 has a player start three target durations from the end. Radio is silent most of the time, so the hub would have to
make and encode silence to keep the playlist moving. Why not an endless stream: Apple requires byte-range support of
servers for progressive media, and we found no Apple document of a live use of it.

**Battery.** A live listen keeps the cellular radio and the audio hardware awake in every option. That is the price of
listening, so the app ends the listen whenever nothing can be heard.

**What the app does.** It reads `listen` from `meta`; off, it offers no live listening. It opens one listen for all
its channels and reads the answer line by line as it arrives (`URLSession`, the bearer header), ignoring a line type it
does not know. It plays `audio` (mu-law 8 kHz, base64) through `AVAudioEngine`, one transmission at a time, Priority
first then in air-time order; calls `keep` every `keep_every_s` while the person can hear, and `end` or closes when they
cannot; on 12 s without a line or a new network path it opens again with `have=sid@seq`; says "Not live right now" for a
channel in `waiting` and when `live_available` is false; lowers live audio for an `alert` line; after an `end` with every
chunk heard, does not play that clip again. It needs the `audio` background mode.

**The spike that decides it, before `listen` is switched on.** On a real iPhone, locked, on cellular and in CarPlay, for
an hour with long quiet stretches: does the app stay running and receive, with the `audio` background mode, a `.playback`
session and the engine rendering zeros between transmissions? Apple's developer forum says playing silence to stay
alive is not a supported technique (read only as a search excerpt), and we found nothing on whether a quiet radio
being listened to counts. Also: does
`URLSession` deliver each line as it arrives with the `Authorization` header (Apple lists that header as reserved), and
what does a notification sound do to our audio? If it fails, the fallbacks are HLS from the same ring (slower, much
more hub code, a signed URL), or Apple's PushToTalk framework (unverified for receive-only use, needs its own pushes).

#### A listen's life

- **Open.** The first line names the listen, its channels and the lease (12 s, kept every 4 s). Lines follow: `stream`,
  `audio`, `end`, `alert`, `status`, `close`, and an empty line every 5 s when quiet. One connection carries every
  channel of the listen, so a new transmission costs no new request. The app plays one transmission at a time: Priority
  first, then in air-time order.
- **Keep.** Only while the person can hear it. A keep with an expired token is a 401: refresh and repeat (the refresh
  token must be readable with the phone locked: Keychain "after first unlock"). A revoked device or deactivated person
  stops within one lease.
- **End.** `end`, or close the connection. The app ends on: Listen off, pause, mute, a phone call or other
  interruption, headphones or the car disconnecting. It reopens after an interruption only if Listen is still on.
- **Lost signal.** The lease lapses 12 s after the last keep; the station then stops within a few seconds. The app, on
  12 s without a line or on `NWPathMonitor` reporting a new path, opens again (waits of 0.5, 1, 2, then 5 s) with the
  same channels and `have=`. The hub keeps an ended transmission's audio only about 10 s: what was missed longer ago is
  not replayed live. Its recording is in the call's radio.
- **Network change.** The same: the new listen supersedes the old one, which is often still open on the dead path.
- **Locked.** Nothing changes, if the spike holds.
- **Deploy.** The old hub sends `close` `handover`, or the connection drops. Opening may answer 503 `updating` with
  `Retry-After`; `keep` answers 404 `listen_ended`. The app opens again. The ring is the old hub's alone, so the
  transmission on the air may be lost live; its recording arrives at the new hub. The station may refuse that one
  transmission for 60 s if it posts before the app is back.
- **Recording or live.** After `end` `clip` with every `seq` heard, the clips are heard: don't play them again. With a
  gap, or `lost`, play the clip from where live stopped.
- **A quiet start.** A `stream` line may have `quiet_s` (#1494, optional, P25): the station left out that much of the start
  because nothing was said in it. The first `audio` line's `t0` is then `at` + `quiet_s`, and the beginning counts as heard.
  Without the field nothing changes.
- **Station away.** `live_available` is false and nothing streams. Recordings still work.

#### Who is talking

A `talker` line `{type, sid, unit, at}` names who is on a `stream`: sent once known, and again when another is. `unit`
is the words the radio rows use (the rig, else the name known for that radio; never a bare radio ID), `at` when they
began, on the stream's clock: the app shows the name when what it plays reaches `at`. No line: not known. A finished
transmission's `recording` line may carry `unit` too, from its row: the final word.

The station says who is talking at the grant, a second or more before the sound arrives (about 1.2 s on the county
system, up to 4 to 6 s on MRRS), so the line comes with the transmission's first sound. An analog radio's ID is decoded
0.3 to 0.8 s into its key-up, and some send none (or only as the key is let go). Airband has no IDs.

A talker is matched by channel (a talkgroup with its P25 system) and time, not as "the newest on the channel", which can
be the next transmission. P25: the one who began nearest the stream's `at` (1.5 s before to 0.5 s after it); a later
one only once the stream has sent 2 s of sound past them. Analog: the newest to begin inside the stream. A name the
matching can't give stays as the last one said, also when a second radio nothing names speaks in the same stream. The
hub keeps who has talked for 2 minutes, in memory, from what the station already posts.

#### Who is being paged

While a page goes out on a picked paging channel, a `page` line `{type, id, channel, departments: [{name, ours}], ours,
ended}` says which departments' tones have been heard so far: the facts of the console's live strip, in its words. Sent
when the first is heard, when one is added or corrected, and at the page's end; a listen opened in the middle of a page
is told at once. `name` is the department as the console shows it (`(heard)` dropped, `(est.)` kept, several places as
`+N`, a pair under two names as `A / B`); a pair nobody knows is `unknown` and its tones. Each name once, in the order
heard. A channel whose Record is turned off, or that leaves the listen, gets a last line with `ended` and no
departments. It is read from what the station already posts, in memory, on the listen's own turn: no new wait, no
database read. It is for the screen only: no alert or push comes from it.

#### When live doesn't reach the phone (#1394, feature `listen_clips`)

Built. A picked channel, or one transmission on it, can be silent in a listen: its receiver isn't there; it
was left out for room (the station streams 8 at once, all systems together, the consoles' included); its P25 system's
live switch is off; a stream was cut or lost, or never made. With live on for a system, its recordings are the fallback,
not the usual way. `[mobile] features` `"listen_clips"` (only with `"listen"`) adds two things. It goes on with the update that brings it; off is only the hub's fallback. The
station does not change, and the console neither.

**`hear` in `GET /api/v1/channels`** (and `hear_why`), under the list's `rev`. All of it is in what the station already
posts to `/api/station/state`. The first row that fits:

| `hear` | `hear_why` | When | Read from |
|---|---|---|---|
| left out | | the station has not reported to this hub process yet (a restart) | `Hub.status` is None |
| `none` | `station_away` | the station is not connected | `cad.station_here()` |
| `none` | `no_receiver` | its receiver's row says `off`, `absent`, `ambiguous` or `down` | `status.radios[]` |
| left out | | its receiver's row is missing or says anything else but `ok` | `status.radios[]` |
| `live` | | the station streams, and for a talkgroup its system does | `relay.station_live()` (`status.caps` has `live_audio`); `status.live_audio.p25.systems` |
| `after` | | otherwise: recordings only | |

- **An FM or airband channel's row** is one whose `label` is the channel's. One dongle may carry several airband
  channels: a row whose `freqs[]` has the label, not `elsewhere`, counts too. Any such row `ok` is a receiver.
- **An unplugged dongle reaches the hub** in that row: `absent` ("SDR ... not plugged in"), or `off` when its job has no
  dongle (an antenna group short of dongles). `status.sdr.missing[]` and `sdr.groups[].short` name the same jobs; the
  rows are enough.
- **A talkgroup's row** is its system's: the one whose `system` is the system's name; the county's is the one whose
  `label` is `P25_MODE`, with no `system`.
- **A system's live switch** is `live_audio.p25.systems`: the systems with `live` and `per_tx` on. No `p25` there (no
  system is on, or the station is older): no talkgroup streams (`contracts/schemas/station-state.schema.json`).
- A channel whose `hear` is `after` or `none` is not asked of the station for a phone, so it takes none of the phones' room and
  is not in `waiting`.
- Both fields are plain strings, not `enum`s, so a generated client does not fail on a later value.
- **Last heard** is `last_heard_at`, which the list already has: nothing to add on the hub.

**`recording` lines** in a listen opened with `recordings=true`. The line names the clip and the app fetches it as any
recording: the token in the header, the same checks, `Range`, mu-law. Sound in the line would have the listen read and
encode each clip for each listener, and hold live audio behind it.

- **Which.** A transmission on a channel of the listen whose audio the hub has and that this listen was not sent whole
  live, whatever the reason.
- **Never one heard live, however late its clip.** A clip can come well after its stream: some county transmissions get
  theirs only with the whole call's file. So the match is by channel and air time, not by the `end`'s ids, which a
  stream may never get. A listen remembers the parts of air time it was sent of each stream, from its pieces' own `t0` and
  `ms` (a bounded number, at least the last 60 s' worth; where one had to be forgotten early, nothing as old as it is
  sent). While a stream still sending covers a row, the row waits. One id is sent once.
- **Partly sent is named too** (#1406). A row gets a line when a part of it was not sent: more than 0.3 s at the stream's
  start, 0.75 s in its middle, or 1 s at the end; less is let go, and a clip may begin up to 1 s before its stream. In the
  middle it counts only where a `seq` is missing too: an FM stream's times also jump over a pause inside a transmission,
  with nothing lost. A pause between two transmissions in one recording is no gap. `from_s` is where the first missing
  part begins: 0 for a missed start. What the station left out at a start with nothing said in it (the stream's
  `quiet_s`) is not missed; without that field it counts as missed.
- **What the app plays of it.** From version 41 on, only what it hasn't heard, by position: it knows its own gaps, and
  `from_s` only when it knows nothing else of the transmission. An older one plays from `from_s` to the end, so after a
  missed start or a gap it says again what came live after it.
- **Over a reconnect** the app holds the same rule: a new listen remembers nothing but the pieces before the `have` it was
  opened with. The app keeps what it played in the last 60 s, live or recorded, and skips or starts later what overlaps.
- **A late clip not heard live** is sent only if its transmission ended at most 60 s ago (by the station's clock, set
  right by the skew the hub already keeps), and after the listen opened (or after `since`). Later than that it is not
  played by itself: it is in the channel's recordings (`/api/v1/channels/{key}/recordings`) and the call's radio. The
  app drops one still waiting 60 s after it ended, an emergency's excepted.
- **One queue.** The app puts it in the live queue by the same order (an emergency, then our fire and EMS, then air
  time): one sound at a time. An alert goes first: a recording is paused for it and resumed.
- **Fetching.** After a short random wait (under 1 s: many phones hear of one clip together); on 503 again after
  `Retry-After`, while it is still fresh.
- **When.** As the clip is stored: the row just written is handed to the listens, which are woken. The read below
  finds any that was not.
- **Hub work.** The radio log is read at most every 2 s for all listens together, by its start index, the newest rows of
  the last few minutes (bounded), and only while a listen with `recordings` is open. Nothing per channel, nothing added
  to the station's posts, no write. Who may hear each is checked as for the listen's channels.
- **Older apps** don't ask, so get none; their parser skips a line type it does not know.

#### A missed transmission, said early (#1509)

A transmission can miss live and be named as a recording only after the next one has played. So when a stream of a P25
talkgroup is first sent to a listen with recordings, the hub looks at who keyed up on that channel since the stream before
it (the station's talking-now posts, as for `talker`), and for each key-up with no stream sends
`{type: "coming", ref, channel, at, hold_s}`: after the stream's `stream` line, before its first audio, in one piece of
the answer. `at` is the missing one's key-up; `hold_s` counts from the later one's `at` (county 2.5, MRRS 8: one constant
each, `sizeup/api/v1/missed.py`). The app holds that channel only, until the `recording` line with the same `ref`,
`not_coming {ref}`, or the time; then plays what it has in order. The hub sends `not_coming` when the missing one's stream
comes after all (after that stream's lines), when the radio log has it with no audio, when the channel leaves the listen,
and at `hold_s`. A renewed listen says nothing of the old one's: the app lets go.

Nothing is delayed on the hub, and nothing is held where nothing follows. None for a key-up before the listen opened (the one before may have had it
live), for an emergency's stream, for analog or
airband (not every key-up there is posted), for a key-up over 30 s before the later one, or for a stream cut part way
(its recording comes with `from_s`). It rests on the recording being named as soon as its row is written (#1514).

**Counted** (`sizeup/api/v1/holdstats.py`), to see on real traffic whether a channel is held for nothing, whether or not
the app reads the lines: once per transmission however many listen, the hub log gets, while somebody listens on, at most
one line per 15 minutes, `api v1: listen holds, ...`, per system: streams first sent and how many had a hold; how the
holds ended (the best of the listens'; "recording named" is the line, the phone's fetch comes on top) with the median,
95 % and longest seconds from the later one's key-up; and recordings that came after time ran out. No radio IDs, names
or refs. When nobody listens any more, what has been counted is written about 90 s later, however short the time; a
deploy writes it as the hub drains. A restart for any other reason loses what was not yet written, and the totals start
over.

#### Cost and limits

Measured on 2026-12-24 on a development Mac over loopback (no TLS, no tunnel), with the real relay and ring, one
stream talking, mu-law, a thread per listener: 10 and 40 listeners added **0.3 to 0.7 MB each**; 60 joining a full
120 s ring added 48 MB, **0.8 MB each**, since a listener joining late is sent what the ring holds. CPU was about
**0.03 % of a core each** (1.8 % at 60). The audio ring is shared and already capped at 32 MB. Not measured: the Fargate
task (ARM, slower cores), kernel socket buffers behind `cloudflared`, `pcm16_8k`, the multi-channel reader (not built).

**Dispatch first on the station.** The station streams only so many transmissions at once (`sizeup/cloud/livelane.py`
`MAX_STREAMS`: a cap on streams with audio flowing, not on channels). So the hub asks it for every channel its listeners
want, and names those only phones want in `live_want.phone` (our fire and EMS dispatch and fireground among them in
`phone_first` as well). The station ranks them under every console's, Priority or Normal, emergencies too (an emergency
on one ranks above the rest of the phones'): phones use any idle slot and always lose to a console (#1291). Channels a
console hears are never changed by phones, and count no phone's Priority. A console that asks for a channel while its
transmission was refused or cut as a phones' gets it from that moment. A phones' transmission that gets no slot, or
loses it, comes as its recording.

**A slow uplink is the phones' first, beside a console.** While a console wants any channel: after one post over 1 s the
station admits no new phones' stream and cuts the lowest until the backlog is gone; after a failed post, one over 3 s or
a second slow one within 10 s (and at once for a console that starts listening in such a spell) it cuts every phones'
stream, admits none for 10 s, then one, and one more every 3 s. A stream cut is heard as its recording, and `waiting`
does not say so: the hub does not see it. With no console listening, phones' streams only meet the lane's ordinary pause
of new streams.

**`waiting`.** The station refuses such a transmission before it sends anything, so the hub judges by the streams it
has. A channel is named only once, for 8 s without a break, all the station's slots have had audio flowing, none of them
this channel's and none ranked under it. It stays named until a slot could be had for it for 5 s without a break. So a
name never comes or goes with one transmission, and one transmission lost in a short burst is never named. A channel
named may be quiet at that moment: a transmission on it would find no slot. The app says "Not live right now", and its
recordings come as usual. Nothing is named before the station's first status to this hub process (what it can do is not
known), nor an FM channel whose kind (traffic or paging) the hub has not got: paging outranks the rest.

**A station from before #1291** (no `live_phone` in its status' caps) cannot tell a phone's channel from a console's.
For it the hub asks for a channel that only phones want only while the whole set stays within `MAX_STREAMS`, and drops
it as the consoles take more: our fire and EMS dispatch and fireground first, then the channel with the most listeners,
then the one asked longest, so it does not flip back and forth. One left out is in `waiting` at once.

Caps: **1 listen per device, 2 per person, 60 on the hub**, apart from the console's 40. Sixty is meant to hold a large
fire. **Memory needed: budget 2 MB a listen, 120 MB at the cap** (of the task's 3 GB), and the handler sends a joiner's
backlog in pieces of at most 64 KB.

**Short of memory, new listens go first.** While the task's memory use is above 80 %, a new listen is refused (503
`busy`, `Retry-After`). This happens before dispatch, the console or anyone already listening feels anything: no
running listen is dropped to make room, and recordings still play. A test holds this.

A write that does not complete in 10 s drops the connection; there is no per-listener queue; a listen ends after 4
hours. The hub once ran out of memory from a slow leak: the handler's tests must open and drop thousands of listens and
show the relay's listeners, threads and slots back at zero, and Health shows open listens and refusals.

#### Recordings

Fetched with the token in a header, kept on the phone, played from the file. So **no signed URL is needed for audio**,
which replaces the signed media URL above for clips (cameras and HLS still need one, #564).

- **Size.** The WAV is 16 KB/s, about 1 MB a minute; an 8 s transmission is 128 KB. `format=mulaw` halves it and is made
  in the hub from the WAV on request (numpy, as the relay already converts live chunks), never stored. That `AVAudioPlayer`
  plays a mu-law WAV is part of the spike. AAC would be about five times smaller than WAV but needs ffmpeg in the image
  (D11): not needed for audio alone; decide again on measured use.
- **Fetch** what the person taps, and at most the next few. Not a whole call unasked. Honour Low Data Mode.
- **Cache.** `Cache-Control: private, max-age=86400`, with an ETag. Files stay out of backups and are deleted on sign-out
  and on `device_revoked`.
- **A slow phone** holds no v1 request slot and no lock, and about 32 KB of memory, not the file: the clip is put in an
  unnamed temporary file and sent in pieces, the mu-law form converted as it goes. Downloads have their own cap (4 a
  device, 64 on the hub: 503 `busy`). One that takes nothing for 120 s, or is still going at a deploy, is closed; the
  app resumes with `Range` and `If-Range`. Why 120 s: a socket reports room again only after much of its buffer has
  drained, and a phone reading steadily at 16 KB/s left one write waiting 35 s. Measured on a development Mac over
  localhost, 20 phones at once at 16 KB/s each, a 2-minute clip (1.9 MB; 0.96 MB as mu-law): all 20 whole; process
  memory up 6 to 8 MB in either form; `/api/v1/channels` answered in 1 to 9 ms meanwhile. The request slots (8) are held
  while the clip is read from the store, not while it is sent: of 20 asking in the same instant one got 503 `busy`, and
  none when spread over half a second. At most 3 clips are
  fetched from the store at once, so a slow store can't take all 8: the next is told 503 `busy` with `Retry-After`
  at once. A clip the hub already has (memory, its database or its disk cache) is not counted. Phones asking together
  for a clip it does not have each fetch it, so all but three are told to come back.
- **A download already running** asks again every 5 s, between pieces, whether the app's switch, the phone's sign-in,
  the person and the channel still allow it, and is cut if not.

#### Alerts, lock screen, CarPlay

- **Never over an alert.** The listen sends `alert` (a dispatch, an emergency alarm, an incoming page), so the app knows
  even though it may not learn of the push. For the alert's sound and any spoken announcement: live audio is turned down
  to a quarter, as the console does for its tone, never paused; a recording is paused and resumed. An emergency
  transmission is never turned down. The system's interruptions (a call, Siri) end the listen.
- **Now Playing.** Live: title = the channel's `name`, artist = "Live" and the key-up's time,
  `MPNowPlayingInfoPropertyIsLiveStream` = 1; commands play and pause (pause ends the listen). Quiet: the channels'
  names, "Listening". A recording: title = the channel, artist = its time, with duration and position; play, pause,
  previous and next in the call's list. No transcript, address or unit on the lock screen.
- **CarPlay** needs Apple's CarPlay audio entitlement (`com.apple.developer.carplay-audio`), asked for separately.
  Activate the audio session only when the person starts listening: it stops the car's own radio.

#### Hub work

The station does not change. On the hub: a reader that follows the streams of several channels, a lease per
listener, a streaming answer that holds no request slot, and `alert` lines. Both use device sign-in (#558):
`[mobile] features` takes `"media"` only together with `"auth"`, and `"listen"` only together with `"media"`, and the
hub refuses to start otherwise.

Sources: Apple, [playback category](https://developer.apple.com/documentation/avfaudio/avaudiosession/category-swift.struct/playback),
[HLS authoring specification](https://developer.apple.com/documentation/http-live-streaming/hls-authoring-specification-for-apple-devices),
[reserved headers](https://developer.apple.com/documentation/foundation/nsurlrequest),
[byte ranges](https://developer.apple.com/library/archive/documentation/AppleApplications/Reference/SafariWebContent/CreatingVideoforSafarioniPhone/CreatingVideoforSafarioniPhone.html),
[on playing silence](https://developer.apple.com/forums/thread/677098),
[CarPlay guide](https://developer.apple.com/download/files/CarPlay-Developer-Guide.pdf),
[live stream Now Playing](https://developer.apple.com/documentation/mediaplayer/mpnowplayinginfopropertyislivestream);
[RFC 8216](https://www.rfc-editor.org/rfc/rfc8216.txt).

---

### 5.2 Site documents (#1256)

The building's floor plans, site plans, pre-plan and inspection sheets, hazmat and contact sheets and photos (#459), as
the console shows them beside a call. Behind a feature of its own, `documents` (it needs `auth`; off by default), so an
admin can turn recordings on without these: they hold alarm, Knox and security layouts. A signed-in device, role `read`.
Pre-plan **points** and their notes are already in the incident's detail (`preplan`).

| Endpoint | What |
|---|---|
| `GET /api/v1/incidents/{id}/size-up` | `documents`: the list (`schemas/SiteDocument.yaml`) |
| `GET /api/v1/documents/{id}/pages/{page}?size=screen\|thumb` | one page as a small JPEG |
| `GET /api/v1/documents/{id}/file` | the file as stored |

- **Who sees what** is the console's rule: anyone signed in and active sees the documents, an admin-only one only an
  admin. To everyone else it is not in the list and its id is a 404.
- **The same way in as recordings** ([§5.1](#recordings)): the device's short-lived access token in a header. No signed or
  public URL, and no second scheme.
- **Slow connections are the normal case.** A file may be 25 MB: 4 minutes at 100 KB/s, 26 minutes at 16 KB/s. So the app
  shows the list at once (it is small), then the page picture of what the person taps (at most 2048 px on the longer side;
  a few hundred KB expected for a sheet or a photo, **not measured on real documents**), and fetches the file only when
  asked, for detail the picture doesn't show. Both take `Range`, so a cut download resumes. The hub allows a write 120 s,
  as for recordings, not the console's 30 s (#1249).
- **A share of their own.** At most 4 documents (pages and files) being sent to a device, and 16 in all; the next is 503
  `busy`. They are counted apart from recordings, so a slow document never holds one up. At most 2 documents are read from the store at
  once, apart from the recordings' reads; the next is 503 `busy` with `Retry-After`.
- **No call is needed.** Any signed-in active person may open any document the console would show them, whether or not a
  call is open there: site information is also read with no call. Looking around that way has a limit: a person may open
  200 different documents in 24 hours; the next is 429 `rate_limited` with `Retry-After`. **A document an open call lists is
  never refused by it and doesn't count**, nor do thumbnails or opening one again. The hub counts in memory.
- **Pages are drawn when asked**, in the same confined child process as an upload's check (no secrets, niced, limits), one
  at a time, and kept in the hub's memory only (at most 32 MB), so a tone-out draws a page once. Nothing new is stored and
  the console's uploads do not change. While one is being drawn, a request for
  another page not yet drawn (or the same one) is told 503 `busy` with `Retry-After` at once: no one waits holding a request
  slot. A PNG over 30 million pixels, or a JPEG over 50 million, is not drawn (422 `no_preview`): the file still opens.
- **What the app may keep: nothing past the call.** `Cache-Control: private, no-store`. The app may hold what it fetched
  while the call is open on the phone, in memory or in files of its own that stay out of backups. It deletes them when the
  call closes or leaves the phone, when the list no longer names the document, on sign-out, on `device_revoked` and on
  `user_inactive`, and at launch whatever was left. It offers no save, share or "open in". Keeping documents for offline
  use (D7: off by default, admins decide per kind) is not built; until the hub says otherwise the answer is no.
- **Opening is logged**: a line in the person's activity (kind `opened`, the document's number, never its title), once for
  a document and a phone in 10 minutes; a thumbnail in the list is not an opening, and a copy the phone already holds opened
  again is not seen by the hub. It is the only write an app's read makes to the CAD's database
  ([Scope](#scope-read-only-situational-awareness)). **On by default, the owner's decision still open:**
  `LOG_OPENS = False` in `sizeup/api/v1/documents.py` turns it off.
- **A download still being sent is cut off** when the phone's sign-in ends or the document stops being theirs to see.
- **Not here:** the floor plan drawn on the app's map (the plan's corners), and the rest of the Search page's documents.

### 5.3 Map layers (#565)

The slow-changing points the web map shows that the app does not ship with (`sizeup/api/v1/layers.py`). Behind
`reads`: every signed-in active person.

| Endpoint | What |
|---|---|
| `GET /api/v1/layers` | the layers the hub has: key, version, source, date, credit, count (`schemas/LayerList.yaml`) |
| `GET /api/v1/layers/{key}` | every point of one layer: lat, lon, kind, label (`schemas/LayerPoints.yaml`) |

| Key | Points | Kinds | The hub's copy | About |
|---|---|---|---|---|
| `rail-poles` | catenary structures: number, and the line across the tracks | `pole` | the rail assets copy (`[trains]`, `sizeup/railassets.py`) | 450 points, about 65 KB with the lines |
| `rail-mileposts` | rail mileposts and tenths | `milepost`, `tenth` | the same | 220 points, 15 KB, 3 KB gzipped |
| `highway-mileposts` | highway reference markers and tenth-mileposts, with `route` and `dir` | `milepost`, `tenth` | the gazetteer's mile markers in the `[roads]` area | 780 points, 68 KB, 9 KB gzipped |

- **The app keeps its own copy** of each layer. It reads the list (at sign-in and now and then), then only the layers
  whose version differs from its copy's. A layer no longer listed is not a reason to drop the copy.
- **A structure's line** (`tick`, two points) is the one the web map draws square across the tracks, worked out by
  the hub from the track data (`railassets.RailRef`). It is left out where there is none: a structure away from the
  line, or before the trains' line is loaded. The version covers it, so the app reads the layer again when a line
  appears or moves. Older apps ignore the field.
- **Nothing about the phone.** No bbox, address or call number in either request: a layer is read whole.
- **Version and ETag.** The version is made from the points alone, in a fixed order, so a restart, a deploy hand-over or
  a re-read of the same data does not change it. The layer's ETag is that version. The list has its own ETag. Both
  answer `304` to `If-None-Match`, say `Cache-Control: private, max-age=3600` and are gzipped when accepted.
- **No new work.** The hub builds each layer from what it already holds in memory or ships, once per change: no fetch
  from a source, nothing under the store's lock. No data for a layer: it is not listed and its read is `404`.
- **Credit** is shown with the layer. No data file is kept in the repository.
- **Not here:** what the app ships with (exits, mileposts and track numbers from OpenStreetMap), the large GIS layers
  and anything live.

### 5.4 Site information from the app (#1327)

Adding to a building's pre-plan (#456), address notes (#403) and site documents (#459) from a phone, at any address, with no call. Behind a
feature of its own, `site_info` (off by default; it needs `documents`, which serves the files it lists:
[§5.2](#52-site-documents-1256-spec-only)). `place` is an id of the place search (#1257, the `lookup` feature); any
other value is 404, and the app can use `lat` and `lon`.

| Endpoint | What |
|---|---|
| `GET /api/v1/me` | gains `site_info`: whether this person may add, and the kinds they may use, with no place |
| `GET /api/v1/site?place= \| lat=&lon=` | the building's points, address notes, documents and photos; what may be added, and by this person |
| `PUT /api/v1/me/site-points/{key}` | add a point |
| `PUT`, `DELETE /api/v1/me/site/points/{id}` | change or remove one |
| `PUT /api/v1/me/site-notes/{key}` | add an address note |
| `PUT`, `DELETE /api/v1/me/site/notes/{id}` | change or remove one (remove is the website's Expire) |
| `PUT /api/v1/me/site-documents/{key}` | add a photo, plan or document: the file is the body, its details a header |
| `PUT`, `DELETE /api/v1/me/site/documents/{id}` | change its details, place and direction, or remove it |

- **Finding the building** is the place search of #1257 (`/api/v1/places`), or a point on the app's map. There is no
  second search.
- **Which building it was** (`building` of `GET /api/v1/site`): `match` (`address`, `inside`, `nearest`, `none`), its
  `outline` to draw before anything is saved, and `choices`: the building found, and "Not on the map". An add may name
  one in `site.choice`. With none named, the building found is taken; a point in no outline is filed by its spot alone,
  never under the nearest building's address. A point moved from the app stays filed where it was. An addition can wait on a
  phone for days: a choice made before our buildings changed (#1181) still files under that building after an edit, a
  merge into another or an undo. One whose building was split or retired, or that the hub cannot tie to one building, is
  409 `building_changed`. The
  outlines are read in one place (`sizeup/cad/buildings.py`), where our own buildings (#1181) go.
- **Who may read:** every active member, as on the console. **Who may write from the app:** only a person given **Add
  site information** (Settings > Users, the person's page, off by default), whatever their role. With it a dispatcher or
  admin changes and removes anyone's items, anyone else only what they added; without it nobody adds, changes or removes.
  The permission neither gives nor takes anything on the website, whose editing is by role. A kind or document a person
  may not see is for them not there at all.
- **A retry never adds twice:** a new item is a `PUT` under a UUID the app makes, per person.
- **Nobody overwrites anybody:** every item has a `version`, raised by every change, the website's too. A change or
  removal names it; a stale one is 409 `version_conflict` and changes nothing. A change already made is 200.
- **Audit:** as the website's edits: the Settings audit log and the person's activity.
- **Address notes** are the website's own (Search > Notes, the call card), not the pre-plan points: an app note has a
  category, a priority and up to 500 characters, is filed like a point (`site`, `choice`; filed by its spot, it is
  matched by distance and labelled with its coordinates) and is on open calls there at once. Review and end dates are set
  on the website; the app is told them. A category kept to some roles (Settings > App > Console > General > Site notes) is, for anyone
  else, neither listed, offered nor changeable. A person adds at most 200 a day and a building holds 200 from the app.
- **Uploads:** JPEG, PNG or PDF by content, at most 25 MB; a picture's metadata is removed. Read to a file as it arrives,
  outside v1's request slots and the store's lock: up to four at once, one a person; then checked and stored one at a
  time, apart from the console's own two, so a slow phone never makes a dispatcher or another phone wait. A body must
  come at 8 KB a second or better after its first minute, with no pause over 30 s; there is no other time limit.
- **What the app can count on:** to a signed-in upload of at most 25 MB, every answer arrives (the body is read first,
  even when the answer is already known), so a stored file's resend is answered as stored. A 401, a body over 25 MB, a
  flag off, or more such answers at once than the hub reads for (four, one a person), may close the connection instead,
  and so may an `updating` or other answer while the hub is being replaced. The app checks the file's size and that it
  still holds a token before sending, and treats a lost connection as "send again" with a back-off; before every
  resend it asks `GET /api/v1/me` (401: sign in again; no `site_info.add`: stop). The details
  header is at most 8192 characters: a full note and title in non-Latin text are about 4500 once URI-encoded.
- **Limits:** per person a day, 100 files, 30 refused files and 200 points (429 `daily_limit` with the seconds until one
  more is taken, apart from ordinary throttling's `rate_limited`); per building 200 documents and 200 points, a moved
  point counting where it goes. A place is in our area (400 otherwise); a point, a photo's place and a move are within
  1000 m of the building.
- **With no signal:** `me.site_info` is what the app keeps to offer an add in a building. It is a hint: the write is
  checked again.
- **On a call:** the size-up's documents (#1256) gain optional `lat`, `lon`, `heading` and `note`.
- **Not here:** aligning a floor plan to the building (the website), replacing a file, offline drafts on the hub.

### 5.5 What is on the map with no call (#1709)

Behind `map_objects` (off by default; it needs `reads`). Signed-in app users only. `sizeup/cad/mapobjects.py` reads,
`sizeup/api/v1/mapobjects.py` shapes. Field names are a call's, so a thing reads the same on a call and on the map.

| Endpoint | What | Fresh |
|---|---|---|
| `GET /api/v1/map/roads` | road items in effect now and notices up now, each with its shape, point, or only its name | ETag, 30 s |
| `GET /api/v1/map/hydrants` | every hydrant: a call's hydrant fields without the lay and distance; `date` and `credit` | ETag, asked each time |
| `GET /api/v1/map/firehouses` | the firehouses | ETag, 1 h |
| `GET /api/v1/map/sites` | buildings with site information: id, outline id, point; nothing of what is there. Needs `site_info` | ETag, 60 s |

- **Not the change log** for closures and notices: road items come from outside feeds, which log nothing, and both end
  by the clock. The answer is small and an unchanged one is a 304.
- **Road items** are picked as a call's `around.roads` picks them: dated items in effect now from sources read lately,
  and road incidents that close a road; shoulder work and projects are left out. Items whose dates are only in their
  words (village notices) are not listed: `not_dated` counts them. Only `closure: full` is a closed road.
- **Shapes** are simplified to about 3 m, six decimals, 500 points at most; `lat`/`lon` is on the line, for its sign. A
  polygon's holes may be ignored. A shape that can't be read leaves that item `on_map: none`.
- **Null and a list:** `closures` is null ("Not available") when no source that can list a closure (511NY, the Thruway,
  a work-zone feed) was read lately, or `failed` names it (`failed` and `truncated`: `closures`, `notices`). A list, an
  empty one too, means at least one was. It may be incomplete ("List may not be complete") when any of `sources` has
  `current: false`, `local_checked` is false, `not_dated` is above 0, or `truncated` names `closures`.
- **Saying "none":** show `coverage` with the list; it is one sentence naming the roads checked, so an empty list reads
  "none listed" by those, not "no road is closed". `local_checked` needs 511NY and every work-zone feed that is on.
- **Reading the feeds:** with `map_objects` (and `reads`) on, the leading hub reads the road project and closure feeds
  on their own intervals with no console map and no call open. No phone's request makes it fetch. Off: as before, read
  only while a console map or a call asks.
- **Notices** are the incidents of the snapshot: `incident_id` is the incident's id, and only those the person's lists
  hold are sent. `on_map: none` where there is no confirmed spot, a street or block alone included.
- **Rights:** as on a call. Notices are every signed-in person's. A building is listed only for what the person may
  read there: address note categories and pre-plan kinds kept to some roles, and admin-only documents, do not count.
- **Sites** are opened with `GET /api/v1/site?lat=&lon=`: the point is inside the building's outline where one is
  found (`building`, else null), the same id as in the outline tiles. A note with no map point is not marked.
- **Sites need `map_objects` and `site_info`:** 404 is off; 503 with `Retry-After` is not built yet. Which outline each
  note, point and document stands in is worked out off the request threads, one pass at a time, and again only for a row
  that changed, started by the edit itself. Meanwhile the last answer serves; a row removed, expired or kept from a role
  goes at once, and one whose address or point changed is marked at its own new point with `building: null` until it is
  placed. A row whose outline could not be read is tried again a minute later at the earliest.
- **Firehouses:** `id` is the duty place's; `units` are the snapshot's unit ids of those whose home it is.
- **Limits:** 200 road items (full, ramp, detour, lanes, then others) and 100 notices, 500 points in one shape, 10000 hydrants, 2000
  buildings. Hydrants are built and serialized once for each change.
- **Size:** 5,000 invented hydrants are 679 KB of JSON and 42 KB gzipped. The answer is gzipped, as every v1 JSON answer
  is, for a client that sends `Accept-Encoding: gzip` (`Vary: Accept-Encoding`).
- **The county's hydrant data does not cover every town:** no hydrant on the map is not proof there is none.

### 5.6 Outlines for the map (#1709)

Building outlines with house numbers, driveways, parking lots and walls (`sizeup/api/v1/outlines.py`), from the county GIS
layers the hub already holds, the department's own buildings over the county's. Behind the `map_outlines` flag, off by default.

| Endpoint | What |
|---|---|
| `GET /api/v1/map/outlines` | every tile that has outlines: x, y, version, gzipped bytes, bbox; date and credit (`schemas/OutlineIndex.yaml`) |
| `GET /api/v1/map/outlines/15/{x}/{y}` | one tile (`schemas/OutlineTile.yaml`) |
| `GET /api/v1/map/outlines/all` | every tile in one gzip file, with Range |

- **Tiles:** Web Mercator, zoom 15 only: about 0.9 km a side here, so a call's surroundings are one to four tiles and our
  area about 200. Zoom 16 would be four times the requests and list entries for little saved; zoom 14 sends far more than
  a call needs. A shape is in one tile only, by the middle of its box: read every listed tile whose `bbox` touches the view.
- **Format `delta-1`:** each ring or line is a flat list of integers, the first point and then the steps, in 1/`scale`
  degree from the tile's `origin`; `scale` is in the answer. An area's `p` is its rings, the outside first, then holes;
  a wall's `p` is one line; a shape of several parts has the rest in `more`. `vectors/outlines.json` in the spec folder is a
  tile with what it decodes to: both sides test against it.
- **All at once:** `GET /api/v1/map/outlines/all` is one gzip file with every tile, made and gzipped with them, served with
  an ETag and Range as a document is (its own cap on downloads). Once, in the background; then the list (one `304`
  settles it) and only the tiles whose version changed.
- **The call's building:** `outline_ids` on a call's size-up and on a looked-up place's: the ids the website's highlight
  match (`sizeup/cad/footprints.py`) gives, without whatever would rest on a pin alone. With no house number: only the
  buildings holding the department's own points for the place's name (and their lot's), else the one building of the
  department's with that name. Empty when not sure. The website's highlight is not changed by this.
- **House numbers** are the ones a call's address lights the building for (the address points in it, the nearest good one
  for a point in none, its lot's other large buildings), with the point's place where the number is that building's own:
  `["25", x, y]`, else `["25"]`. At most 24, by street, then number.
- **Only** the outline, an id and the numbers: no county property is copied, so no owner's name can be.
- **A building's id** is the hub's ref, `buildings/@lat,lon/n` (the county's features carry no id: its first corner and
  corner count; `buildings/<id>` if one ever does; `buildings/own-<n>` for the department's). Where different buildings share a ref
  (attached houses), each id has a mark of its own shape, `…~1a2b3c`, so no id ever names another building. A redrawn
  building has a new id.
- **The copy:** a tile's version and ETag are made from its content, so only a changed tile is read again. `date` is the
  day the hub read the county's data. Keep the copy on any error.
- **Cost:** every tile is made and gzipped ahead, off the request threads, once per version of the data; a request reads
  from memory. A failed build is tried again after 3 minutes, doubling
  to an hour, the old copy serving. `503 unavailable` until the first is made after a start; `404 not_found` for a tile with nothing. A tile
  over 768 KB of JSON leaves whole kinds out (walls first) and names them in `left_out`.

### 5.7 The app's own base map (#1709)

Streets, names, water and rail in the app's own style, kept on the phone so that the map draws with no signal
(`sizeup/basemap.py`, `sizeup/api/v1/basemap.py`). Behind a feature of its own, `map_base` (it needs `auth`; off by
default). A signed-in device, role `read`.

| Endpoint | What |
|---|---|
| `GET /api/v1/map/base` | what there is: `version`, `date`, `bytes`, `sha256`, `credit`, `min_zoom`, `max_zoom` (`schemas/BaseMap.yaml`); 404 while the hub has no file |
| `GET /api/v1/map/base/{version}` | the file |

- **The file** is one PMTiles v3 file of gzipped vector tiles in the OpenMapTiles schema, zoom 0 to 14 (higher zooms
  are drawn from 14), without the `poi` layer (`housenumber` stays).
- **Buildings.** The app draws the hub's own outlines (the county's and the department's). The file's `building` layer
  (zoom 14 tiles only, plain shapes, no attributes; draw it from zoom 15, as the outlines) holds only the OpenStreetMap
  buildings the hub has **no** outline of, so that streets outside that area aren't bare. Each shape is decided by itself: one that overlaps an outline, lies in one,
  holds one or comes within 2 m of one is left out (the two sources are a metre or two apart: better one house missing
  than one drawn twice). A shape cut by a tile's edge is decided part by part. A building the department adds is taken
  into account at the next build (monthly, or Refresh now), not at once.
- **The app** asks for the version now and then, fetches a new one when it differs (a broken download goes on with
  `Range` and `If-Range`), checks the `sha256`, and keeps the old file until the new one is whole. A version's bytes
  never change (`private, max-age=31536000, immutable`). At most 2 downloads a device and 8 in all; the next is 503.
- **Credit**, shown with the map: "© OpenMapTiles © OpenStreetMap contributors". The data is ODbL (OpenStreetMap), the
  schema CC-BY (OpenMapTiles).
- **The source** is the weekly planet PMTiles file OpenFreeMap offers for download. Once a month the hub reads parts
  of it by HTTP ranges (only the box's tiles), on one paced connection, with a User-Agent that names no one. This is not
  an "offline download" in the sense of their [terms](https://openfreemap.org/tos/), which a user starts; the hub keeps
  itself to the numbers of those limits (at most 3,000 tiles and 50 MB) as a courtesy.
- **The box is private** and is in no file of this repository: `[mobile] map_box = [west, south, east, north]`, on the
  hub `SIZEUP_MAP_BOX` (`west,south,east,north`, an SSM parameter). A bad value leaves only the map unmade. Nothing
  logs it.
- **When:** Settings > Data sources > "Base map (the app's)": monthly, in the quiet hours (an admin can change the
  interval, or Refresh now); at once when there is no file, or the box, the file's format or the county's buildings
  changed. It waits until the county's buildings are loaded. Only the leading hub runs it, in a process of its own
  (niced, CPU, memory and time limited), never on a request. What it wrote is read back and checked (every tile of the
  box, the layers, the size) before it replaces the file in use; a failure keeps that file, says so in one log line and
  is tried again no sooner than a day later, across restarts too (Refresh now goes at once).
- **After a change of box** the old file is served until the new one is made: intended, a map of the old area is better
  than none.
- **Restarts:** the file is in the state folder (`basemap/base.pmtiles`) with a copy in S3 (`sizeup/cachesync.py`), so
  a new task fetches nothing.
- **By hand:** `python -m sizeup.basemap --out base.pmtiles --box W,S,E,N`.

**Switching on:** make the parameter `/sizeup-hub/map-box`, then name it in `deploy/aws/taskdef.json` as
`SIZEUP_MAP_BOX` (in that order: a task does not start while a parameter it names is missing), then add `map_base` to
`SIZEUP_MOBILE_FEATURES`.

---

## 6. Location from phones

What exists: `Cad.positions` with the generic fix shape and staleness; follow, routes and motion built on it (#358); a
plan for rig AVL from a vendor (no API access yet, #43). There is **no responder model**: no "I'm responding", no
person's location.

**Two different features.**

1. **Rig location from a phone signed in as that rig** (#1285; behind the `rigs` feature, off). Specified
   in [§6.1](#61-rig-location-from-a-phone-1285).
2. **Responder status ("I'm responding").** A new `responders` domain:
   - `POST /api/v1/incidents/{id}/responding {to: station|scene, eta_s?}` (with `Idempotency-Key`), plus cancel and
     arrived.
   - The list is shown on the incident to signed-in roles.
   - Optional location **only while responding**: fixes for at most 20 minutes or until arrival or clear, then the app
     stops by itself.
   - Status events are persisted (audit). Positions stay in memory, plus at most the last fix, purged at clear.

**Privacy (D5):** opt-in per person; never outside an active response; never in pushes; never in machine feeds unless
the department decides otherwise (default no); shown to signed-in roles only; a visible indicator in the app; retention
set by the department.

**Battery (App):** iOS "When In Use" plus background location during the response window (the blue indicator),
`distanceFilter` about 50 m, `activityType = .automotiveNavigation`; Android a foreground service of type `location`.
20 minutes of GPS costs a few percent of battery. No location at any other time.

**Since D4 (2026-12-24)** the status half of this is specified in [§10.3](#103-responder-status-and-duty-567-spec-only),
which replaces point 2 above and takes no location.

**D5 (decided 2026-12-24)** replaces the privacy paragraph above for status and for "in the area": see §10.3 and §10.4.

**Overlap (D4):** IamResponding or another vendor may already do (2) for the department (#43, [cad-plan.md](cad-plan.md)).
Building it duplicates a tool members may already use.

### 6.1 Rig location from a phone (#1285)

A stopgap until a vendor's feed (#43) or a login of each rig's own: a phone (later an iPad mounted in the rig) shows
where that rig is, on the console's map and in the app.

**Served behind the `rigs` feature, off by default:** `[mobile] features` with `auth` and `rigs`. Nothing is shared
until an admin also turns the master switch on in Settings and ties a person to a unit.

**What replaces the older design.** This section proposed a device enrolled as a unit, a `POST` naming the unit, and a
track point every 30 s. Now: an admin ties one signed-in **person** to one unit in Settings (nobody by default, one person
a unit, taken away with one click); the request names no unit; and **no track is kept**. It is also the one exception to
D5's "no position from a member's phone": a person tied to a unit, while that rig is on a call. **A person not tied to a
unit sends a location only by their own choice of a rig ([§6.2](#62-location-from-the-rig-choice-1380), a feature of
its own).**

| Endpoint | What |
|---|---|
| `GET /api/v1/snapshot` | optional `my_rig`: my unit and whether to share now |
| `PUT /api/v1/me/rig/position` | my rig's newest fixes; the answer says whether to go on |
| `PUT /api/v1/me/rig/phone` | use this phone for my rig, or "not in the rig" |
| `DELETE /api/v1/me/rig/phone` | stop using a phone for my rig (#1392) |
| `GET /api/v1/rigs` | where each unit is now, live or estimated |

**When to share** is the hub's decision (`share`): from the moment the unit is put on a call until it is back in
quarters. After it cleared, the return ends at the first of: the in-quarters status (not one set with the release itself,
#453), two fixes in a row at its own station (from a phone that counts, below), the estimated drive home plus a margin, or 60 min. A share while on a call
ends 6 h after the assignment, and a call closed later than that doesn't start one again. A cancelled rig is on its way
back like any other, except one taken off within 5 minutes that never responded, which doesn't share. A unit out of
service doesn't either. Taking the tie away, turning off the master switch (in Settings, off by default, apart from the
feature), deactivating the person or revoking the phone ends it at once.

**One phone.** Fixes count only from the one phone chosen to stand in for the rig, by a tap on that phone
(`in_rig: true`). A second phone on the same sign-in is refused and says so ("Another phone is sending this rig's
location"), however long the first has been quiet; moving the rig over is the same deliberate tap on the new phone.
Signing the chosen phone out or revoking it frees the choice, and the hub forgets the place it gave. With none chosen, no
phone sends. `my_rig.this_phone` tells a phone which it is. The chosen phone and "not in the rig" are kept across a hub
restart; a tap that isn't allowed changes nothing.

**From the firehouse with the rig (#1384).** Recommendations use these places, and a phone anywhere else would put
the rig there. So a phone gives its rig a place only once it has left the firehouse with it:

1. **Seen there:** two fixes in a row at least 5 s apart, taken during this share, within 150 m of the unit's station (any of ours for a
   unit with none).
2. **Left with it:** two such fixes in a row more than 250 m away, having left within 3 minutes before or after the
   unit went en route on that call. On scene with no en route recorded never does this by itself; an en route time
   entered later, earlier than the phone got there, makes it late.

A phone that got there after the rig had gone, or that stays, never counts by itself on that call. A phone that
doesn't count changes nothing: it doesn't end the trip home either, which is left to the status and the time estimate. The person's own tap
("use this phone" or "I'm in the rig", `in_rig: true`), made after it was seen there and once the unit is out, is their
word (on scene will do for "out" here), and counts once the phone is away; a tap before it was seen there never does. Until a phone counts, `share` stays
true, so the app goes on sending; a fix is answered `kept: false` and its place is kept nowhere: the unit is drawn by its
status, at the firehouse too. Once it counts it holds as long as the share goes on, to another call without a return and
on the way back. It is dropped when the share ends, on "Not in the rig", another phone, the tie changed, the switch
turned off, or the phone signed out or revoked. Where the hub can't tell, there is no place: a departure it didn't see
(more than 2 minutes without a fix, or a handover in between) never counts by itself. The hub keeps, across a handover,
who, which phone, unit and call, since when, when it left, the tap and whether it counts; never a place. The numbers are
first guesses, named `FOLLOW_*` in `sizeup/cad/rigs.py`, to be set after real calls.

**Only what was taken while sharing.** A fix counts only if it was taken after the unit was put on the call (for a
return, the call it is returning from), after the person's last tap, either way, and after the master switch was last
turned on, with 5 s of margin. An earlier one,
such as a place a phone had cached, is answered like any old one (`kept` false, go on). The hub keeps the times of the
last tap and of the switch, never a place, so this holds across a handover. An app drops such a location itself rather than send it.

**Taking the phone off (#1392).** "Not in the rig" is for one call. `DELETE /api/v1/me/rig/phone` leaves
my rig with no phone, at any time, on a call or not, whether the Settings switch is on or off. From the chosen phone it
takes that one off; from another phone of the same person it takes the chosen one off (a lost or old phone). The place
it gave goes at once, and so does everything the hub noted of it being at the firehouse: a phone chosen later, the same
one too, starts from nothing. The tie stays, since that is the admin's. Sent again, or by a person tied to no unit, it
changes nothing. The answer is `my_rig` as it now is, with `this_phone` null (no phone chosen): `share` is still about
the unit, and nothing is sent until someone taps "use this phone". A "not in the rig" already said stands until then.
Settings on the website shows the phone as cleared, and the change is audited as choosing one is.

The app stops reading the location at the tap. With no signal, or a 503 (a standby hub), it says it is not sent and says
it again, as with "not in the rig", and drops it once `my_rig.this_phone` is no longer what it was at the tap.

**A phone not in its rig matters.** Dispatch recommendations use these places, so a phone tied to a rig and somewhere
else could get the wrong unit sent. While sharing, the app says which rig the phone is acting as and that it must be in
it, with a large **Not in the rig** button. That stops it at once for this call and tells the hub (`in_rig: false`),
which forgets the place this phone gave rather than let it stand for 300 s. The app never starts silently: on each call
it says so plainly the first time.

**Starting.** The app learns `my_rig` from the snapshot it already reads, and each answer to a fix repeats `share`. It
starts only while the app is open (from the dispatch alert, say): iOS does not let an app with "While Using" permission
start location by itself while closed. Once started it goes on with the screen locked, with iOS's location indicator
showing, until `share` is false or the person stops it.

**Sending.** Every 5 to 10 s while moving and every 30 s when stopped (a place is drawn stale after 60 s). `age_s`, not a
phone time. After a dead spot, the last few (at most 10) in one request; only the newest is used, and one older than
300 s is not kept, nor one less accurate than 100 m, nor one arriving under 2 s after the last for the unit, nor one
farther from the last than a rig could have gone (a second that agrees with it is taken). With nothing reaching the hub the place goes stale, then (300 s) the unit is drawn by its status
again, as today.

**Refusals are answers.** A fix the hub won't use is a 200: stop (`share` false: not tied, not sharing, not this phone)
or drop it and go on (`kept` false: too old, too inaccurate, too often, an impossible jump). A negative heading or speed is dropped from the
fix, not the fix.

**On the hub.** The newest fix of the request goes into `Cad.positions`, in memory, on the leader; a handover loses it
until the next one. Nothing is written to SQLite per fix (no last-seen, no audit, no change-log entry). Which phone is
chosen is kept, that it was seen at the firehouse, and that a trip home ended; where it is, never. A standby hub answers a tap with 503. A request's body is never logged or put in the activity log: only the route, and the body is read before a slot is taken, so a slow phone holds up no read. A vendor's feed, when
there is one, feeds the same place; which wins is decided then.

**Who sees it.** Everyone who sees the console's map: `GET /api/v1/rigs` is that map's units, no more. Never in a push or
a machine feed.

**Where the places come from.** The console map's own placing, worked out without writing anything (`Cad.map_places`).
A rig on its way home is drawn along the road only once the console's own builds have routed that trip; else by the
straight-line estimate.

**Where a live one is drawn (#1661).** A live item carries `spot` (`schemas/RigSpot.yaml`) when the maps draw it
elsewhere than `lat`, `lon`, and `run: true` while it responds or returns (solid fire engine red, white outline). Both
are the console map's own (`Cad._on_street`, `mapview.map_slice`), and both are left out otherwise. The people on the way
get `spot` the same way, by the console's rule for people. Only the drawing: everything that decides uses `lat`, `lon`.

**The app's map.** It asks for places only while a map of an open call is on screen, about every 5 s with
`If-None-Match`. Places are in no other answer, so a moving rig changes neither the snapshot's `rev` nor a call's.

**Not verified:** anything on a real phone: background delivery, battery, and App Review.

### 6.2 Location from the rig choice (#1380)

Someone who says which rig they are getting is seen on their way to the firehouse in their own vehicle and, once in the
rig, stands for the rig as a tied phone does (6.1). The console's maps draw people on the way too (below).

**Behind the `response_location` feature,** which needs `rigs` and `rig_choice` (and what those need). It goes on with
the update that brings it; off is only what a hub does that doesn't name it. The Rig location setting on the website
stays the department's one off switch. Nothing is switched on for a person: their own yes is all it takes. Without the
feature, or with an older hub or app, the choice works as today.

**One sharing machine.** The app gets no second one. It is told `my_rig` as in 6.1, sends the same
`PUT /api/v1/me/rig/position`, obeys the same `share`, and says "in the rig" or not with the same
`PUT /api/v1/me/rig/phone`. The hub decides the phase. One route is new:

| Endpoint | What |
|---|---|
| `PUT /api/v1/me/rig/sharing` | new: my yes or no to sharing my location while responding |
| `GET /api/v1/snapshot` | optional `rig_sharing` (`unasked`, `on`, `off`) and, for a choice, `my_rig` |
| `PUT /api/v1/me/incidents/{id}/response` | the answer may carry `my_rig`, so the app starts at once |
| `PUT /api/v1/me/rig/position`, `.../rig/phone` | unchanged requests; `phase` and `ask` in what comes back |
| `GET /api/v1/rigs` | optional `people`: who is on the way or at a firehouse |

**Who.** A person who is asked which rig (10.3) and is **not** tied to a unit. A tied person has 6.1: they never stand
for another rig. On their way to the firehouse they can be shown in their own car, with their own yes (below).

**Consent.** `rig_sharing` is in the snapshot only for those people (and a tied person's chosen phone,
[below](#a-tied-person-on-their-way-in-their-own-car)), `unasked` from the start, before any pick. The app
asks once, up front, on its Calls screen in a quiet moment ("Share your location while responding?"), and says what is
shared, when, and who sees it: never on a call's page, and not while a call of ours is open. After that it is changed
only in the app's settings.

- **Kept** in `hub.sqlite`, the current value only, one row a phone. A new phone is asked again.
- **Yes** is for the phone that says it. **No takes back every phone of the person**, at once: the hub forgets the
  places, takes them off the list and answers `share` false. The app stops reading the location at the tap, whether or
  not the hub can be reached, and repeats the no until the hub has it. Writes go one at a time, in the order tapped.
- Deactivating the person or revoking the phone removes it, and ends sharing at once.
- Because only an app that knows this can say yes, **an older app is never sent a choice's `my_rig`.**

**What starts it.** The person's own standing answer on an open call is responding to the station with a `rig`, sent by
hand, from a phone whose sharing is `on`. That phone, and no other, is the one. Never "to station" alone, an `auto`
answer or an answer from the lock screen (the app isn't open). The firehouse is the answer's `place`, else the rig's
home station; with neither, nothing is shared. With two such answers on two calls, the later tap counts. The app starts
reading only while it is open and then goes on with the screen locked (6.1). Fixes count only from taken after the
pick, the yes and the switch.

**Phases** (`my_rig.phase`). "At" is two fixes in a row within 150 m of that firehouse, "away" two in a row farther
than 250 m. The rig is "out" when its status is en route or on scene on the picked call, never when only dispatched or
assumed on it.

| `phase` | When | What others see |
|---|---|---|
| `on_way` | from the pick until at the firehouse | in `people`, with the place |
| `at_firehouse` | at it, or the person answered `arrived` | in `people`, at that firehouse, **no place** |
| `left` | was at it, is away, and the hub doesn't know they are in the rig | nothing |
| `in_rig` | below | the rig, where this phone is (not listed in `people`) |

**At the firehouse the phone goes on sending, and the hub serves no place:** others see only that the person is there.
`share` is true in every phase, since the phone's fixes are how the hub sees it leave, and iOS would not let an app in
the background start again.

**"In the rig" only after the firehouse.** A phone gives a rig's place only if the hub has seen it at the firehouse on
this call: two fixes in a row there, at least 5 s apart. Neither an `arrived` answer nor a yes replaces that; a yes from a phone never seen
there changes nothing. Such a person stays `on_way` (or `at_firehouse`, by their answer) until it ends, and is never
asked. A phone that has been seen there is `in_rig` only once it is away from it, and then either:

- by the hub, when it left within 3 minutes before or after the rig went en route (the assignment's en route time
  only: on scene with none recorded never does this by itself). Not for one that got there after the rig had gone, or
  stayed (also when an en route time entered later shows it); and not for a departure the hub didn't see (more than 2
  minutes without a fix, or a handover in between);
- or by the person's own `in_rig: true`, made after being seen there, and either once the rig is out or once the phone
  is away (`left`: it answers the question, and feeds nothing until the unit shares).

**The app says so.** At the moment its phone starts to give the rig's place by the hub's own finding (`phase` `in_rig`,
`reason` not `standby`, no tap of theirs), the app raises a notification of its own, "You're shown as <rig>", with a
**Not in the rig** button that works on a locked phone. No push is involved.

**The rig says otherwise.** A phone `in_rig`, however it got there, stops being used for the rig at once, and goes to
`left` with `ask` true, when:

- the rig is on scene and two fixes in a row are more than 500 m from the call (not checked for a call with no map
  point);
- the rig is reported back in quarters and two fixes in a row are more than 250 m from its firehouse, or the report
  comes while the newest fix is. That report ends the rig's share as in 6.1, so a yes feeds nothing unless the rig
  shares again (the status set right, or another call).

A yes after that is the person's word: the same report is not held against them again.

**A yes given before the rig is out** is looked at again when the unit is dispatched: a phone then more than 1 km from
both its station and the call is not used and is asked again. A yes given with the rig out is taken as said.
**"Are you in <rig>?"** (`ask: true`). The hub never guesses. Of a phone it has seen at the firehouse, it asks when:

- the phone has left and no en route or on scene status came within 3 minutes, or the rig had been out longer than that
  already, or the rig is only assumed or dispatched;
- a rig this phone is in is put on a call other than the one picked (until answered, this phone does not give its place).

The question is on the screen only; the app may raise its own notification, the hub sends no push. A yes is `in_rig:
true`. **A tap on "Not in the rig" always wins.** It is `in_rig: false`, after which the hub neither asks nor finds any
phone of that person in that rig on that call, whatever they pick again (only their own yes undoes it), and sharing
ends (`share` false, `reason` `not_in_rig`, and "I'm in the rig" stays offered as in 6.1). The app offers both buttons
`at_firehouse`, `left` and `in_rig`, not `on_way`. If `left`, a question nobody answers for 15 minutes ends the share.
A yes about a rig on another call moves `incident_id` to that call.

**The rig's place.** A phone `in_rig` is one more source in `Cad.positions`, under 6.1's rules for which fixes are
taken and for when the unit shares (`on_call`, `returning`, ended by two fixes at its station, at most 6 h on a call and
60 min after clearing). A yes for a rig not yet put on the call is kept and feeds nothing until it is.

- **A tie or a vendor's feed goes before.** While the hub holds a place from one, the choice's is not used; the phone
  goes on sending and takes over if that one ages out (300 s).
- **A tied person who picks another rig** (someone whose tie is E99 answers with L99) stops their tie: E99 shares
  nothing from their phone while that answer stands on an open call (`reason` `getting_other`). Nothing starts for L99.
- **Two people in one rig:** the first `in_rig` gives the place; the other stands by (`share` true, `reason`
  `standby`), and takes over when the first is over 60 s old or says no. Both fresh and more than 300 m apart, after
  their accuracies: neither is used and both are asked, until one says no, or one says yes (the latest yes is used).
- **Another rig picked:** the old place goes at once and the new pick starts over at `on_way`. The same firehouse is
  seen again by the next two fixes.

**Ends.** Before `in_rig`: not coming, to the scene, Undo (`withdrawn`), another rig (starts over), the call closed or
dismissed, the rig out of service, `on_way` 45 minutes after the pick, and every phase 60 minutes after it.
Once `in_rig`, those times and the call's close no longer apply (also while asked about another call): the rig's own
ends above do, a changed answer (saying they arrived is not one), and "Not in the rig"; closing the call starts the way
back.
Always: the sharing taken back, either switch off, the person deactivated, the phone signed out or revoked. When a
choice no longer stands, `my_rig` is null and the position answer is `share` false.

**People on the way, for the map.** `GET /api/v1/rigs` gains `people`, a list of its own, **never among `items`**:
the person (name, callsign), the rig they are getting, the call, the firehouse, `on_way` or `at_firehouse`, and for
`on_way` the place and when it was true. Stale after 60 s; off the list after 300 s without a fix. `rev` covers it. The
console's maps get the same list from `GET /api/cad/rigs/people` (only while the feature is on; a signed-in, active
person), never in the state push, which everyone shares; asked every 5 s while a map is on screen. Its marker is a
person's, not a unit's, with a "People to the firehouse" switch in the map's Layers, on by default.

**Following changes.** Nothing new on the change stream or in the change log: a map on screen already asks for
`/api/v1/rigs` every 5 s with `If-None-Match` (the console: `/api/cad/rigs/people`), and nothing else shows these
people. The phone sharing learns its phase
from each position answer, and from the snapshot it reads anyway.

**No effect on dispatch.** A place of someone `on_way`, `at_firehouse` or `left` is held apart from `Cad.positions`
and reaches no recommendation, unit status, route, arrival time or chronology. It changes no answer either:
`at_firehouse` does not mark them `arrived`. Only `in_rig` feeds the rig, as a tied phone does.

**What is kept.** The newest place of each sharing phone, in memory, on the leader; no track. No place in SQLite,
logs, activity, audit, the change log, pushes or machine feeds, and it is dropped when its phase ends. In `hub.sqlite`:
the answers (10.3), the sharing yes or no, the person's own in-the-rig taps, and the marks "seen at the firehouse" and
"in the rig": person, phone, rig, call and since when, never a place. A mark is dropped when the share ends; what stays
says only that it ended (rig, call, when), so that the same answer does not start it again.

**Handover.** Choices, taps and two marks survive, "seen at the firehouse" and "in the rig" (person, phone, rig, call,
since when); places do not. A deploy during a call does not ask the crew again: a phone marked in the rig is `in_rig`
and gives the rig's place at its next fix, and the guards above apply as before. One marked only as seen at the
firehouse is `left` or `at_firehouse` again by its next fixes, and its departure, if the hub had seen it, is kept with
the mark (a time, no place). A standby answers writes with 503 and the app sends the
next fix.

**Limits.** As 6.1: every 5 to 10 s moving, 30 s stopped, at most 10 fixes a request, nothing older than 300 s or less
accurate than 100 m, at most one in 2 s for a phone, a jump refused once. The numbers of this section are **first
guesses, to be set after real calls,** and the hub holds them as named constants in one place (6.1 uses the same;
[#1401](#in-the-rig-until-they-arent-1401) adds two):

| Constant | Value | What |
|---|---|---|
| `FOLLOW_AT_M` | 150 m | at the firehouse |
| `FOLLOW_AWAY_M` | 250 m | away from it |
| `FOLLOW_FIXES` | 2 | fixes in a row that settle at, away or contradicted |
| `FOLLOW_BETWEEN_S` | 5 s | the least between those fixes' times |
| `FOLLOW_WENT_OUT_S` | 3 min | the rig going out, either side of the phone leaving |
| `FOLLOW_GAP_S` | 2 min | the longest silence across a departure that still tells when it was |
| `FOLLOW_ON_WAY_S` | 45 min | on the way, from the pick |
| `FOLLOW_PICK_S` | 60 min | a pick that never reached "in the rig" |
| `FOLLOW_ASK_S` | 15 min | an unanswered question after leaving |
| `FOLLOW_APART_M` | 300 m | two phones in one rig too far apart |
| `FOLLOW_SCENE_M` | 500 m | from the call with the rig on scene |
| `FOLLOW_YES_M` | 1 km | a yes given before the rig was out: from both its station and the call |

**Not verified:** background delivery and the notification's button on a real phone, and whether the numbers above suit
the department's firehouses and calls.

#### A tied person on their way, in their own car

Somebody tied to a rig (6.1's tie; not a chief's car, which is 10.3's) who answers "to the station" is shown on the way
exactly as somebody who picked a rig: in `people`, `on_way` with the place, `at_firehouse` without one.

**Consent of its own.** Being shown in one's own car is more than the rig's location, so it takes its own yes: the same
`rig_sharing` and `PUT /api/v1/me/rig/sharing`. **Only the chosen rig phone is given `rig_sharing`** (another phone of
theirs could not be listed, and keeps 6.1's screens). Without `on` for that phone everything is as in 6.1. An app from
before this asks the same question, whose words already say "on the way to the firehouse"; nothing is taken as a yes
that the person did not tap. **Their no takes them off the list and never stops or changes the rig's location.**

**The yes is for this tie alone.** It is kept apart from the rig pick's (person, phone, the unit tied to, yes or no,
when) and counts only while the person is tied to that unit. A yes said before the tie, to a rig pick or as a chief, or
for another rig, is not this one: the hub says `unasked` and they are asked again. A tied yes is never a rig pick's once
the tie goes. Untying or moving the tie removes it, so tying the same unit again asks again. A no is written for both. Signing out, revoking the phone and deactivating the person remove both.

**Listed** while all of this holds: their latest standing "responding" or "arrived" on an open call, by hand, is "to the
station" from the chosen phone, with their own rig or none (the rig shown is theirs; another rig picked is
`getting_other`, as above); that phone's sharing is `on`; the Settings switch is on; the rig is in service; and there is
a firehouse (the answer's `place`, else the rig's station). Fixes count only from taken after the answer, the yes and
the switch. `at_firehouse` is two fixes there, or their `arrived`.

**Off the list** once they are in the rig (the phone counts for it under 6.1, or "I'm in the rig" tapped after it was
seen at the firehouse), once it has left the firehouse, on "Not in the rig", when the answer no longer stands (not
coming, to the scene, withdrawn, the call closed, another rig), on a newer "not coming" to a call they had said they were coming to (a first no to a call they never
accepted changes nothing), and 45 minutes (`FOLLOW_ON_WAY_S`) after the "to the
station" tap.

**What the app is told.** `my_rig` says `sharing_own_car: true` to that phone, so the app knows its switch is not
the rig's: a no stops nothing but the showing, also while the hub can't be reached. `my_rig` and each position answer
carry `own_car` (`on_way` or `at_firehouse`) while they
are shown, with `my_rig.place`. `share` is then true for the chosen phone also while the unit does not share, so the app
sends; the answer's response carries that `my_rig`. `kept` stays about the rig's place alone. The app says "You're
shown on your way".

**The place** is held apart, as for anybody on the way: in memory, never in `Cad.positions`, and it reaches no
recommendation, status, route or time. Kept in `hub.sqlite`: that this answer's phone was seen at the firehouse, or
that the showing is over; ids and times, never a place.

#### In the rig until they aren't (#1401)

A crew takes a rig out (a drill, fuel, errands), or is on one call and is sent to another. The
rule: **a person is in a rig until they aren't.** Nobody is asked to say it again.

**Behind the `rig_follow` feature,** which needs `response_location`. A tied phone and a picked one are treated alike.
Where this differs from 6.1 and 6.2 above, this holds with the feature on.

**In**, two ways only:

1. As now: the phone was at the firehouse and left it with the rig (6.1, 6.2).
2. **"Responding with the rig"**, the person's own answer on the call: `{status: responding, to: scene, rig}`. Offered
   when `rig_choice.scene_rigs` is there: of their driver list (#1393, else of all the apparatus), those available, in
   quarters or already on this call, out or not. No new status or
   destination: older apps and the console show "to scene" with the rig beside it, as the console's list does today.
   - The answer is saved and shown as any other. It moves **no rig** and lends the phone's place to **no rig** by
     itself (#1656): it counts only together with the rig's radio.
   - **The place,** first, when location is allowed on the phone (`rig_sharing` `on`; for a tie, the chosen phone): its
     first place taken after the tap, reaching the hub within 2 minutes of it, is within 15 km of the call or the
     district (`FOLLOW_NEAR_M`). Farther: `share` false, `too_far`. No place in time: `no_place`. Either way the answer
     stands, the rig is not moved, and they tap again to try again.
   - **The radio,** before or after: a transmission that counts as [#1482's does](#responding-worked-out-from-the-signs-1482)
     (any radio the website gives the rig, whatever was said, on a county fire talkgroup or a fireground channel, not a
     dispatcher's and not a page, in a radio call the rig opened), from when the call came in up to the tap, or after it
     while that answer stands, the call is open and nobody has said "Not in the rig". Never one from before the call.
   - **Both: the phone is in the rig,** and the rig goes on as below. Until then `my_rig` has `share` true and no
     `phase`, so the app sends and says nothing yet. No further place is needed: a transmission minutes later, with the
     app in the background or gone quiet, counts on the place already seen. The places are asked for 60 minutes from
     the tap (`FOLLOW_PICK_S`); after that `share` is false (`not_on_call`) and the radio still counts.

**While in it, they go where it goes.** The rig is put on another call (by the county, a page or the console; a rig only
assumed by the full department rule does not count) while redirected, on scene, returning or just cleared:

- The pick moves to that call (`incident_id`) and the place goes on without a gap.
- Their answer there becomes responding, to the scene, with that rig, `by_hub`. An answer they have already given by
  hand on that call stands; a later tap of theirs replaces the hub's as any answer does.
- On the call they leave, if it is still open: where they had arrived, or the rig was on scene, their answer is
  `arrived`; otherwise it is withdrawn, so they are not listed. A closed call is left as it was.
- The app raises one quiet notification, "Responding with <rig>", with **Not in the rig**. No push.
- **How the phone learns of it:** each position answer says which call the rig is on (`incident_id`, null for none);
  when that changes the app reads the board once.

**Everyone else who said that rig** (#1689; with `rig_follow`): when a person moves a rig from one call to another on
the console, or a page's split does, the answers naming it go too, driver and crew, whether or not their phone is in it.

- What goes: "responding" with that rig, and "arrived" at the station (responding, to the scene, once the rig is out).
  "Arrived" at the scene, "Not in the rig" for it and an answer without a rig stay.
- It stays their own answer: the same `updated_at` and no new `by_hub`; the first driver is still the driver.
- An answer they gave on the new call by hand wins, however late it arrives. One tapped on the old call after the
  move stays there, unless it came within 3 minutes (a screen not yet updated) with the rig on the new call and not on
  the old one, and they answered the new call with nothing by hand.
- The old call closing right after the move loses nothing. "Arrived" made "responding" lasts from then, and its
  `updated_at` is that moment.
- They are never on neither call or on both, also after a failure or a hub handover. Nothing pushes or sounds for it.
  The app sees it as any change to the answers.
- A rig moved by an app answer or by the county's reports takes only the phones in it, as above.

**How long, and the location between calls.** As long as the rig's share goes on, which is no longer than today: on the
call, then back until the in-quarters status, two fixes at its station, the estimated drive home or 60 minutes after
clearing (6.1). The phone goes on sending meanwhile, so a call in that time takes them with no gap. When the share
ends the app stops reading the location and they are out of the rig; iOS does not let it start again by itself, so a
later call takes a new answer: one tap.

**Out**, three ways, besides the ends that exist (out of service, sharing taken back, a switch off, sign-out,
deactivation):

1. **The share ends** (above; the rig back in quarters).
2. **"Not in the rig"**, which always wins, or a changed answer by hand on the rig's call (not coming, another rig, no
   rig; "Arrived" is not one).
3. **The phone and the rig are clearly apart:** the rig is on scene and two fixes are more than 500 m from the call; or
   it is en route to another call and 3 minutes later the phone has not moved 100 m (`FOLLOW_STAYED_S`,
   `FOLLOW_MOVED_M`: they stayed, another crew took it); or two phones in one rig are more than 300 m apart. **The
   place stops feeding the rig first**, then the app asks "Still in <rig>?" (`ask`). This is the only time it asks.
   Yes: in again. No, or no answer in 15 minutes: out, and an answer the hub made goes with it.

**This replaces, with the feature on:** 6.2's "Are you in <rig>?" after leaving with no en route (the phone stays
`left`, with the quiet "I'm in the rig"), and when the rig is put on a call other than the one picked (it follows).
With #1422's chief cars, a picked rig left Dispatched is therefore said Responding by "I'm in the rig", or by the radio,
county or console: no question comes.

**Holds always.** A phone far from the call and the district never puts a rig anywhere. Nothing happens without the
person's yes to sharing. A duty alone never moves a rig. "Not in the rig" wins. No effect on dispatch beyond the
rig's place.

**The pair moves the rig** (#1656), for everyone "Responding with the rig" is offered to; the tap alone never does.
It is the same while PCFD is dispatching as under 60 Control.

**It lends the phone's place to the rig only if that phone was also seen at that rig's own firehouse for this call**
(#1482's proofs: one good place within 150 m, the last known one too, or automatic duty having them there), since the
call came in or at most 5 minutes before (`FOLLOW_BEFORE_S`), as known when the radio is heard. Otherwise the rig is
moved all the same, their answer stands as any other yes, and nothing says they are in it: `my_rig` has `share` false,
`reason` `not_at_station` and no `phase`, and arriving afterwards changes nothing until they tap again. A phone that is
already in the rig when its next call comes is not asked for this again. While the radio is all that is missing,
`my_rig.waits` is `radio`.

- A rig on no call is put on, and one already on it is moved **forward only**, to Responding, as #1482's step: source
  `rig`, "App and radio HH:MM", one click to undo, never again for that assignment once a person has undone it.
- It is **confirmed**, not app-only: a person's word and the radio. Its en route time is the start of the transmission
  that counted (the latest before the tap, else the first after it), never earlier than when the unit was put on the
  call, or than when the call came in where the pair puts it on.
- A rig already en route or Responding by anything else keeps its time and its status; nothing is written again, the
  unit is only confirmed on the call.
- One only assumed by the full department rule is made firm by the pair.
- "Not in the rig" takes back what the pair wrote and no more: the status and its time (not while another phone is in
  the rig, nor once the county or the radio has it responding), and then what the pair had put on or confirmed comes
  off or goes back to assumed. A changed answer afterwards takes nothing off.
- **A tap waiting for the radio is dead once that rig has been on another call since** (put on it since, or cleared
  from it since): a later key-up, "in quarters" say, is not about the first call. One only assumed by the full
  department rule, or only the app's, doesn't count, and a card merged into this one is the same call. `my_rig` then has
  `share` false, `reason` `not_on_call`; a new tap starts again.
- Known limits: "Not coming" after the pair takes nothing off (it is confirmed; "Not in the rig" does). A phone seen at
  the rig's firehouse that then drives off alone still lends its place when the radio is heard.
- A rig out of service is refused (`out_of_service`). One on another call is not moved, and they are asked "In <rig>?"
  once the radio has been heard.
- Before the radio, `my_unit` says `waiting` for a rig on no call and `on` for one already on it.
- An answer the hub wrote for somebody already in a rig (below) is not a tap: it does what it did before.

**From one call to the next.** What the pair wrote is confirmed, so a tap on another call, with its radio, does not
take that rig off the first (`busy`): the county, a page or the console move it, and the person goes with it. What only
the app put on (a pick to the station, still Dispatched) does leave the first call in the same write that puts the rig
on the second. If the second doesn't take it (closed, too late, out of service,
taken off by a person), nothing changes. A rig out of service or confirmed on another call is not moved and the answer
stands; its place is then not used until they answer "In <rig>?" (`ask`) with yes.

**The put and the flags.** It needs `rig_follow` alone: it works with `chief_cars` off, when nobody has a car and a
pick to the station writes nothing. With `driver_lists`, `scene_rigs` is of the person's list, with `from_list`, as
`rigs` is. `my_unit` says what became of the put under either flag. **Somebody else's standing answer that asks for the
unit keeps it on:** anybody's, so of two in one rig one may change their answer or say "Not in the rig" and the rig
stays. A tied person's rig that is on no call yet shares for 2 minutes after their tap, so that their first place can
be taken, and for 60 minutes once that place is near, waiting for the radio. A tied phone whose first place is too far gets `too_far` while the rig is on no call (on one, its tie
shares as before); one found apart from its rig stops feeding it and is asked, as a picked phone is.

---

#### Responding, worked out from the signs (#1482)

Two questions, apart. **Behind `rig_signs`** (needs `rig_follow`), off by default.

**Is the rig responding?** The app is never required: heard saying so, the county's time or a dispatcher, as today. None
of those uses a phone's place without the person's part below.

**Whose phone is the rig?** All three, for a unit already on the call (one only assumed doesn't count):

1. the person's newest pick on the call (to the station with this rig), or their own tied rig and "to the station";
2. their phone was at that firehouse, also if already there before the call, and then left it;
3. the rig's radio: heard responding (today's `left_with_it` window stands), or **any transmission at about the moment
   the phone left**, whatever was said.

All three also make the rig responding, when nothing else has. A tap alone gives neither responding nor a place. A phone
leaving without a transmission, or a transmission without the phone leaving, is not enough. A second phone leaving with
it replaces nothing: it only settles which phone gives the place and which stands by, as above.

**Sharing** starts at the answer for a tied person too, and the answer's response carries its `my_rig`. For them "to the station" need name no rig: with none it is their own (the first
tap, "Close", a tile), for 60 minutes from the tap (`FOLLOW_PICK_S`; an answer that names the rig has no such limit), while
the rig is in service. While the rig is on a call, their answer for that call comes before a newer one to another. An automatic answer
(`auto`) starts nothing. An answer from a lock screen is by hand and the hub can't tell it from one in the app: nothing
is read at the tap, because the app isn't open, and reading starts when it is next opened within that time. Until that phone
is the rig its place is used for this rule alone: not on any map and not as the rig's. A tied person is listed among
people on the way only with their own yes ([above](#a-tied-person-on-their-way-in-their-own-car)). It is kept as every other place is (memory only, never written).

**At the firehouse**, for somebody already there as well: two fixes there as above; or the first good one (within 150 m,
accurate to 50 m), from when sharing starts, or the phone's last known one sent with its true age (at most 300 s, proof
only, never served); or automatic duty already having them there (10.3, never anything typed).

**About the moment.** The departure is the first fix away (more than 250 m, later than the wheels moving). A
transmission counts when it starts from 90 s before the last fix near the firehouse (taken at most 2 minutes before the
departure; else before the departure itself) to 30 s after the departure (first guesses). A departure counts at most 15
minutes after the rig was put on the call, and not more than 3 minutes after its en route time. With no fix near the
firehouse for 2 minutes before it, it counts only if the first fix away is within 1 km of the firehouse and the next is
farther out: a phone found far off may be coming in. A transmission minutes later (on location) does not count.
**Missed it:** a phone that came to the firehouse from away on this pick, after the rig's en route time or after the
transmission that would count, is not the rig by the radio. One there from its first fix is.

**What the app is told.** A tied person's chosen phone gets `phase` as for a picked rig, in `my_rig` and in the answer
to each place: `on_way` with "to the station" standing and not yet seen there, `at_firehouse`, `left` (also one asked
"Still in <rig>?"), `in_rig`. It is read from the marks above, with no place; left out when the hub can't tell (no
standing answer and nothing seen, a chief's car). `yes_kept: true`, for a tied or a picked rig, says their yes is kept
while the rig isn't responding (up to the 15 minutes), so an app that restarts neither asks nor announces again. A picked
rig's `phase` is `in_rig` from that yes already.

**Arrivals** are kept by call, person and rig, as times alone, so a new answer or a restart loses none; arriving is
about the firehouse, so a rig picked afterwards that is kept there counts from the same arrival. "From away"
is two fixes away in a row, or one over 500 m off.

**A yes given before the rig is out** counts only if the rig goes out within 15 minutes of the phone leaving; later
they are asked again.

**Known limit:** with no en route time anywhere, a rig that keys up before a person reaches the firehouse and again from
the road as they leave makes them look to be on it.

**The transmission** is one logged to the unit (any radio the website gives it) on a county fire talkgroup or a
fireground channel, not a dispatcher's and not a page, in a radio call **the rig opened** (`turn` 0, or none). The unit
named only on a later part of another's call does not count: the log can put a rig's ID on another's voice.

**The status** goes through automation: source `rig`, "App and radio HH:MM", forward only, never over a newer status a
person set, out of service refused, only on a tracked call, one click to undo. The en route time, if the unit has none,
is the departure. While **PCFD dispatching** it is a suggestion for the dispatcher. **Not in the rig** takes back the
place and undoes that step.

**"In <rig>?"** (`ask: true`, from 30 s after leaving, the time a transmission takes to reach the log), on the screen and as the app's own notification, when the pick (or own rig) stands, the
rig isn't responding by any way, and either the phone left with no clean transmission, or it was never seen at the
firehouse but is moving away from near it (first fix within 1 km, the next at least 100 m farther) after the rig keyed
up. **A yes is kept and used only once the rig is responding**: it sets no status and gives no place before that. A phone
coming from somewhere else is not asked and never becomes the rig. A phone away from the firehouse that isn't the rig is
never told it will be shown once it leaves.

**Apart from "Responding with the rig"** (#1401): that tap has its own rules above, and takes the radio's part from
here (the same transmissions).

**"Not in the rig"** takes back the responding their own phone gave (when the last rider says no, whoever's it was),
not while another phone is in the rig, and not once the county's report has an en route time for the unit or the radio
has heard it responding; it marks nothing a person's, so the county and the radio go on. A status that failed to write
is tried again for 3 minutes, and not after their "no".

**Records** which signs there were and the seconds between the departure and the transmission, never a place, so the
limits can be set from real calls.

**Cost.** One read of the radio log by time (16 minutes of rows) for a call, at most every 2 s, and only when a phone with
a pick of a rig on it has left a firehouse or is moving near one. A phone at the firehouse, or nobody with a pick: none.

**The app** (optional for older ones): sends its last known fix when sharing starts; says "Are you in <rig>?" where it
now says "once you leave the firehouse"; raises the notification.


## 7. OpenAPI

**Where the specs live (proposed).** Hand-written OpenAPI 3.1 YAML, one file per domain, at the repo root so the app
repo can vendor one directory:

```
api/openapi/v1/openapi.yaml          # root: info, servers (placeholder hosts), security schemes
api/openapi/v1/paths/<domain>.yaml   # auth, meta, incidents, units, alarms, changes, media, push, map, ...
api/openapi/v1/schemas/*.yaml        # Incident, Unit, Alarm, Transmission, Error, ...
api/openapi/feed-v1/                 # the machine feed, sharing schemas/ with v1
```

The server is a hand-routed stdlib handler, so nothing can generate a spec from code.

**Checked in tests.**

- **Route table as code:** `sizeup/api/v1/routes.py` lists `(method, path template, handler, need)`. A test asserts
  that set equals the spec's `paths`, both ways, so neither can drift.
- **Contract tests (pytest)** with dev-only dependencies `jsonschema` and `openapi-spec-validator` (the hub image is
  unchanged). For every operation an in-process server with synthetic fixtures is called, and the status, headers and
  body are validated against the response schema. The spec's request examples are posted and must succeed. Negative
  tests: unknown fields ignored, missing required fields 400.
- **Synthetic examples only:** `example.org` hosts, 555 numbers, fictitious streets, made-up incident numbers and units
  (`E99`). A CI test greps the spec and fixtures for a denylist kept **outside the repo** (in CI secrets) plus generic
  patterns (emails not at `example.org`, real phone formats).
- **Breaking-change check:** a PR that changes the spec gets a `spec-diff` check (`oasdiff breaking`) that fails on a
  breaking change within v1.

**Versioning and deprecation:** as [§3.2](#32-conventions-for-apiv1-and-apifeedv1). Additive within v1; `/api/v2` beside
v1 for at least 12 months; `Deprecation` / `Sunset` headers and `meta`; `min_app` forces upgrades; the last two app
releases keep working.

**Clients (App):** Apple's `swift-openapi-generator` (SwiftPM plugin) and `openapi-generator` `kotlin` (OkHttp +
kotlinx.serialization). The app repo **vendors the spec at a pinned commit** of this repo and regenerates in CI.

**Domain order:** meta + auth + devices → incidents (read) + units (read) + alarms → changes / stream → writes
(status, responding, ack, note) → push registration → media → map style and layers → radio log → pre-plans and
documents → cameras. Settings and admin are **never** in v1: admins use the web.

---

## 8. Everything else a second consumer needs

| Concern | Proposal |
|---|---|
| Rate limiting | Per principal (device, station, feed token), an in-memory token bucket: reads 10/s burst 30, writes 2/s burst 10, 2 concurrent streams per device. 429 + `Retry-After`. No Cloudflare rate rule yet (#580). The existing `ResetLimit` is the per-action pattern |
| CORS | None for v1 (native apps don't need it). A future third-party web consumer gets an explicit allow-list, never `*`. The console's same-origin model is unchanged (#447) |
| Pagination | Cursor (`after`, `limit`, `next`) everywhere in v1. `/api/cad/search` keeps page numbers for the web |
| Idempotency (DEFERRED: writes are out of scope, see Scope) | `Idempotency-Key` on every v1 POST; table `(principal, key) → (status, body, at)` kept 24 h. "I'm responding", status and ack retried on a flaky network never apply twice. The same key with a different body gets 422 |
| Offline / queued actions (DEFERRED: writes are out of scope, see Scope) | The app queues writes with the key and its own `at`. On replay the server orders by receive time, records `client_at` in the chronology, and refuses actions that no longer make sense (incident closed, unit moved on) with 409 + the current object. The app shows "not applied: …". A dispatch is never auto-merged |
| Clock skew | `server_time` in `meta` and every SSE event; the app computes its offset. A `client_at` more than 5 min in the future is clamped and flagged |
| Concurrency (DEFERRED: writes are out of scope, see Scope) | `If-Match: <rev>` on incident edits (notes are append-only and need none); 412 with the current object. Needs a per-incident `rev` (today only the global `store.rev`) |
| Machine API keys | Not end-user tokens. Service token + bearer + scopes, one key per consumer in SSM, listed in Settings with last use, rotated by script. One token per station |
| Audit | `activity.py` gains `device_id`, `app_version` and `via` (web, ios, android). Every v1 write goes through `CadApi.did` as today |
| Observability | `perf.py` path families gain a client dimension `(via, app_version)`. Health tile: active devices, versions in the wild, push success and failure (SNS delivery logs), stream count |
| Backward compatibility | v1 additive only; `min_app` forces upgrades; the last two app releases keep working. App store review and rollout take 1-7 days and users update late |
| Feature flags | Server-side in `meta.features` (today code-driven behind `[mobile] enabled`; a source such as Settings or `[mobile] features` comes with the first feature), so a feature can be turned off without an app release. No third-party flag service |
| Staging | **Deferred** (D8, 2026-11-16): mobile is built on the production hub behind [the safeguards](#sharing-the-production-hub). Still needed before the first external build: a second small hub task (0.25-0.5 vCPU, about $11-21 a month) on its own hostname and Access app, synthetic data only, outbound guard on except SNS to a sandbox app. App review needs a working demo login: give Apple and Google a **review account on staging**, never production |
| Distribution | TestFlight (internal: up to 100 team members without review; external: beta review) and Play internal testing (up to 100 testers). Then a public listing, or Apple Business Manager custom apps for a private listing (**unverified** fit for volunteers' own phones) (D10) |
| Repos | The hub, the spec and the contract tests stay in this **public** repo. The app goes in a **private** repo (proposed, D10). The app binary holds no secrets: only the hub URL; everything else comes from enrollment |

---

## Sharing the production hub

Plan change 2026-11-16 (#619): no staging for now (D8 deferred), so the mobile code is merged and deployed to the hub
the dispatchers use. Every change stays inert or harmless to the browser console until it is switched on. What exists:

| Safeguard | Where |
|---|---|
| Master switch, off by default | `[mobile] enabled = false` ([cloud.md](cloud.md#the-apps-api-switches-mobile-619)). Off: every `/api/v1/*` path but `GET /api/v1/meta` is a 404 in v1's envelope; no database, token key or push is touched. Read once at start from the config: a change needs a restart (a Settings-backed switch, like intel's policy, is the planned follow-up) |
| Per-feature flags | `meta.features`: auth, reads, stream, push, media, responders, documents, site_info, auto_answers, profiles, response_location, alert_times, map_objects, map_outlines, map_base (there is no writes flag: see Scope), each off until proven, and switched on by `[mobile] features`, which accepts `auth`, `reads`, `stream` (only together with `auth`), `responders` (with `auth`), `media` (with `auth`), `listen` (with `media`), `rig_choice` (with `responders`) `incoming_page` (with `auth` and `push`) `documents` (with `auth`) and `site_info` (with `documents`), `profiles`, `alert_times` (with `auth` and `push`), `map_objects` (with `reads`), `map_base` (with `auth`), plus `auto_answers` (with `responders`); each later feature's pull request adds its own. A route names its flag (`routes.py`); flag off = as if absent. A test enforces that every route declares its flag and who may call it |
| A v1 failure stays in v1 | `handler.respond` runs every route inside one try/except: the exception class is logged (never a token, header or body) and the answer is a 500 in v1's envelope |
| Caps | v1's share of concurrent requests (a signed-in request over it waits up to 2 s, at most 512 at once, then 503 busy; the port queues 512 connections: an alert opens every phone at once, `tools/mobile_burst.py`). **The app, on a 503, 429 or a dropped connection, tries again after `Retry-After` plus a random 0 to 1 s, backs off to 5 s, keeps what it had, and never reads it as "no calls"**; per-principal token buckets (reads 10/s burst 30, writes 2/s burst 10: 429 + `Retry-After`; no principal: per address), 2 streams per device and a cap on all (`max_streams`); in memory, no thread, no database work |
| Console unchanged | `tests/test_console_pin.py` pins the `/api/cad`, `/api/station` and `/healthz` route tables and sample responses |
| Fail closed | `principal.py` is the resolver seam (section 1.4): a route that isn't `public` is a 401 without a person (the sign-in's resolver, #558, below) and a 403 for a deactivated one, one below its `role`, or one with no role to check (no CAD) (`handler.py`, the CAD API's rules); v1 never hands a handler a `CadApi`; a bearer is refused on `/api/cad/*`; Access is not v1's door (a cookie never makes a principal) |

Rollback: an older release refuses a config file that has `[mobile]`, so a rollback reverts the code and the config together. Turn it off: `[mobile] enabled = false` and a restart (`meta.features` then reads all false: no app release). Undo: revert
the pull request; a table a feature created lazily may stay, nothing reads it once the flag is off.

**No Cloudflare Access Bypass on the app's paths, ever.** At the edge `/api/v1`, `/auth/v1/token` and `/auth/v1/revoke`
let only the app's service token through, and behind that the hub checks its own per-device token
([§3.3](#33-auth-for-the-native-app)). `meta` too needs the service token there, although the hub itself and the spec
(`security: []`) ask nothing for it.

`tests/test_api_v1_safeguards.py` walks the route table: every route that isn't public is a 401 without a person and a
403 for a deactivated one, and roles are refused as the CAD API refuses them, so a new route is covered as it lands.

### Switching on (sign-in and reads)

The hub takes these from its environment (SSM parameters `/sizeup-hub/mobile-*`), each replacing the config file's key:
`SIZEUP_MOBILE_ENABLED` (`true` | `false`), `SIZEUP_MOBILE_FEATURES` (`auth,reads`; `auth,reads,stream` also switches on the live stream, which needs `auth`), `SIZEUP_MOBILE_CLIENTS` (the file's
`clients`, as JSON), `SIZEUP_MOBILE_APPLE_TEAM_ID`, `SIZEUP_MOBILE_APPLE_BUNDLE_IDS`, and the key
`SIZEUP_MOBILE_TOKEN_KEYS`. Unset or `none` leaves the file's value. A value that fails the file's checks leaves the app's
API off, logs `mobile: off: ...` and starts the hub as usual.

**A new feature goes on by merging it.** Its pull request (the one that finishes it) adds the name to `features_on` in
`deploy/hub/config.hub.toml`, and it is on with that update: no script, no second restart. Those names join
`SIZEUP_MOBILE_FEATURES` as long as `auth` is in it. To hold a feature back, leave it out of `features_on` and write the
reason there. To stop one without a release, put `-name` in `SIZEUP_MOBILE_FEATURES` (`auth,reads,-map_objects`) and
replace the task; it wins over both lists. One whose needed partner is off is left out by itself, and Health says so.

In this order. `<hub host>` is the hub's hostname.

1. **Parameters.** `bash 35-mobile.sh` (in `sizeup-aws`). It asks for the hostname, the Apple Team ID and the bundle ID,
   makes the signing key and leaves the switch at `false`.
2. **Merge** the pull request that reads these variables, then the one that names the parameters in
   `deploy/aws/taskdef.json`. Wait for the deploy.
3. **Cloudflare.** `python3 -I 36-cloudflare-app.py locked` (the app's service token, and the application that lets only
   it through on `/api/v1`, `/auth/v1/token` and `/auth/v1/revoke`), then `... apple` (Apple's association file alone).
   It puts the token in 1Password and in the app's private settings. Never add a Bypass policy for an app path.
4. **Check, still off.** "With the token" adds `-H "CF-Access-Client-Id: ..." -H "CF-Access-Client-Secret: ..."` to a
   plain `curl -si`; no cookie either way.

   | `https://<hub host>` + | must answer |
   |---|---|
   | `/api/cad/state`, `/auth/v1/authorize` | 302 to Cloudflare Access's login |
   | `/api/v1/meta`, `/api/v1/me`, `/auth/v1/token` (POST), without the token | Access's refusal, not the hub's answer |
   | `/api/v1/meta`, with the token | 200, every feature `false` |
   | `/api/v1/snapshot`, with the token | 404 `not_found` |
   | `/.well-known/apple-app-site-association`, without | 401 (the hub's "Sign in through Cloudflare Access") |

   If anything without the token is answered by the hub, other than the association file, switch nothing on.
5. **Switch on.** `bash 35-mobile.sh on`. The log must say `mobile sign-in: on`.
6. **Check, on:**

   | `https://<hub host>` + | must answer |
   |---|---|
   | `/api/cad/state`, `/auth/v1/authorize` | 302 to Cloudflare Access's login, as before |
   | `/api/v1/meta`, `/api/v1/me`, `/auth/v1/token`, `/auth/v1/revoke`, without the token | Access's refusal, as before |
   | `/api/v1/meta`, with the token | 200, `auth` and `reads` `true`, the rest `false` |
   | `/api/v1/me`, `/api/v1/snapshot`, with the token | 401 `unauthorized` |
   | `/.well-known/apple-app-site-association`, without | 200, JSON naming `<team id>.<bundle id>` |
   | `/auth/v1/token`, with the token, `-d grant_type=refresh_token -d refresh_token=x` | 400 `invalid_grant` |

7. **The phone.** Install from TestFlight now, not earlier (iOS reads the association file when an app is installed),
   and sign in. The person must be on Settings > Users.

**To close it fast:** `bash 35-mobile.sh off` (the parameter and a new hub task; no build). Off, every `/api/v1` path but
`meta` is a 404. To shut the app out at the edge too, delete the Access application for its paths: they then fall under
the main application, which wants a person's sign-in; `36-cloudflare-app.py locked` puts it back. Keep the service
token: a new one needs a new app build.

**`off` is a pause, not a sign-out.** Switching on again revives every session. To end a phone for good, revoke it
(Settings > Users > the person > Phones) or deactivate the person, **while it is on**. A person who leaves must be deactivated in
Settings > Users: removing them from Cloudflare Access alone doesn't end their phone's sign-in.

With `reads` alone and no device push, a phone not opened for 30 days signs in again.

**A long stream behind Access.** Every request on `/api/v1/` carries the app's service token, and the hub
gets an Access JWT of that other application with it, which `/api/v1` ignores: the device token
is the only identity. Access checks the service token when the stream **opens**, so changing or revoking it does not by
itself end an open stream. The next opening needs a good one, at most 30 minutes later (`max_age`). What ends one
person's stream is the hub's own checks (revoke, sign-out, deactivation, demotion), within about 5 s.

### Device sign-in (#558): what shipped

Built, inert until switched on (`[mobile] enabled`, `features = ["auth"]`, and the token key below). Code in `sizeup/api/v1/`:
`tokens.py` (HMAC tokens, opaque codes and refresh tokens), `devices.py` (the `hub.sqlite` tables), `auth.py` (the
endpoints and the resolver), `people.py` (who a person is now), `devadmin.py` (Settings), `wire.py` (builds it from the
hub's config); spec in `api/openapi/v1/auth.openapi.yaml` (the `/auth/v1` and `/.well-known/` paths) and `paths/me.yaml`.

The door is the hub's own; at the edge, see (B) above.

| Endpoint | Door | Notes |
|---|---|---|
| `GET /auth/v1/authorize` | Cloudflare Access (the main application) | Verifies Access's JWT with the console's `AccessVerifier`. Unknown or deactivated person, unknown client or redirect, a fourth device, a bad request: an HTML page, never a redirect. Success: the confirm page |
| `POST /auth/v1/authorize` | Cloudflare Access (the main application) | The confirm page's button: same origin, the page's tag; `302 <redirect_uri>?code=&state=` |
| `POST /auth/v1/token` | none (the code or token is the credential) | `authorization_code` + PKCE S256, and `refresh_token` (below). Limits below |
| `POST /auth/v1/revoke` | none | RFC 7009: the refresh or access token presented signs its device out; always 200 |
| `GET /.well-known/apple-app-site-association`, `/assetlinks.json` | none | From config; 404 until set |
| `GET /api/v1/me` | device token | `{email, name, role, tier, device_id}`; flag `auth`, role `read` |

While the sign-in is off (`[mobile] enabled`, `features` or the key), `/auth/v1/*` and `/.well-known/` are not served at
all (the hub answers them as it did before there was one) and `/api/v1/me` is a 404 or 401. On, they go through the same catch-all,
caps and rate limits as `/api/v1`, and never reaches `CadApi`. The token and revoke endpoints speak OAuth's error shape
(`{"error": "invalid_grant", "error_description"}`) because AppAuth parses that; every `/api/v1` error is the envelope.

**Decisions and deviations from the design text** (say so in review):

- **Who may enroll (D6):** everyone on Settings > Users who is not deactivated, whatever their role. An email that is
  not on the list is refused with a page ("open the console once ... or ask an admin"): `authorize` does not use
  `settings.standing()`, which ADDS an operator for an unseen email, because a device must never create a person. Opening
  the console once does add them (as a dispatcher), and then they can enroll.
- **One role check.** A `Principal` is `(device, email, name)` and carries no role. The handler asks Settings on every
  request (`standing_readonly`, `rbac.allows`: the console's rules, #581). The resolver only says who, and refuses
  (`Refusal(code, message)`, a 401) `token_expired`, `device_revoked` and `user_inactive`.
- **A code is spent on first presentation**, whatever else is wrong (wrong verifier, client or redirect). A replay of a
  spent code revokes the device it made.
- **Sending a refresh token again** (an answer that never arrived):
  - Exchanging token T1 issues a child. While no child of T1 has been presented, T1 may be sent again and gets another
    child; all of those are good.
  - The first child presented wins: T1 and its other children are dead from then on. Presenting anything dead is reuse
    and revokes the device.
  - T1 may be sent again for 24 hours from its first exchange (retries do not extend that); its idle and absolute expiry
    still apply. At most 5 children, then `429`, which revokes nothing. After the 24 hours T1 is dead.
  - Dead tokens stay in the table until the sign-in's 180 days end, so reuse is seen however late, and so `/revoke` still
    works with one. A retried refresh is logged, without token or email.
- **Re-sign-in keeps its slot:** `authorize` and `token` accept the app's own `device_id`, so signing in again at the
  180-day limit does not use a fourth slot. Revoked devices stay listed 30 days, then drop out of the list (rows stay).
- **No per-request database work beyond one indexed read** of the device (and the person from a cache keyed by the
  settings rev). `last_seen` is written at most every 5 minutes.
- **A device belongs to its person's row**, not just to an email: it is good only while that same Settings > Users row is
  active and still holds the email it was enrolled with. Deactivating, changing or clearing the email, an import, or the
  row going away ends it: Settings revokes at once (`Editor.on_people_change`), and the resolver, the refresh and the
  code exchange check the row on every use and revoke what they refuse.
- **The real code binding is PKCE.** The code row also carries the Access session id, but only for the activity log (the
  design text above says "bound to the Access session": it is not checked, a verifier proves the app). `device_name` is
  cut to 60 characters, not rejected.
- **The person must be on the list first.** An unseen email is refused with a page ("open the console once ... or ask an
  admin"). The console's `Settings.person()` auto-adds an unseen Access email as a DISPATCHER on its first request, so
  a person who opens the console becomes a dispatcher and can then sign in to the app; the app's sign-in itself never
  adds anyone. On the console's bootstrap rule (no active admin yet: everyone signed in counts as admin) every person is
  "admin" on `/api/cad/devices`; mobile itself never bootstraps.
- **Limits.** The sign-in's POSTs have their body read first (5 seconds for all of it, else `408`), then their own pool
  of 4 slots, waiting up to 2 seconds for one (`503`). At most 80 of their bodies are read at once from one address and
  200 in all; one more is answered at once (`429`, `503`). A request carrying a token the hub issued counts against that
  device alone (10 a minute); any other against its address, an IPv6 one by its /64 (120 at once, 2 a second), and then
  against a bucket all such requests share (600 at once, 50 a second). So phones behind one station-house address are not
  held up by each other or by anything else from it. A genuine access token that has expired counts against its device
  too. `GET /api/v1/meta` counts an address the same way (120 at once, 2 a second, an IPv6 one by its /64; all
  addresses together 600 at once, 50 a second). `429` and `503` carry `Retry-After`. At most 5 outstanding unexpired codes per person.
- **The device row is cached 5 seconds** in the process (so a request does not take the hub.sqlite lock). Every write
  clears the cache, and a read that began before a write never stores its row, so a revoke is immediate in this process.
  Another task's cache (a task draining across a handoff) can be at most 5 seconds stale. A task that lost the lease
  writes nothing, so a code or refresh token sent to it is not spent. `/api/v1` accepts an access token up to 30 seconds
  past its `exp`.
- `/api/cad/devices` (GET, POST `{action: revoke, id}`) is the console's side (Settings > Users: each person's phones,
  and one's own for anyone). Each row also says `rig` (the phone chosen for the person's rig) and, for an active one
  where push is on, `alerts`: `ok` (registered, nothing has refused it), `none`, `denied` (turned off on the phone) or
  `failing`. No push address or token. App admins see and revoke everyone's; a platform admin's device only a platform admin (or its owner). `AuthService.add_revoke_hook(fn(device))` registers a hook called when a device is revoked (a failing hook is
  logged and ignored): the push pull request removes the device's SNS endpoint there, and uses
  `AuthService.device_active(id)` before it sends (true only for a non-revoked device of an ACTIVE person, read from
  Settings now, so a deactivation counts even if the revoke that follows it failed).
- The activity log gains kinds `device_enrolled`, `refresh` (once a day per device), `revoked`; refusals are `refused`.
  Each carries the device id, address and browser (the app's version is in the device row and the summary).

**Config** (`[mobile]`, in `deploy/hub/config.hub.toml`, commented; unknown keys stay refused, so a rollback reverts the
code and the config together): `features = ["auth"]` (`"stream"` may join it, never without it), `clients = [{ id, platform = "ios"|"android", redirect_uris = [...] }]` (exact strings:
`https://host/path`, never a wildcard or http), `apple_team_id`, `apple_bundle_ids`,
`android_package`, `android_sha256`. The apple and android values are public, not secrets.

**Manual steps (a person). Step 1 can break every deploy if done out of order:**

1. **The signing key: SSM parameter first, then the taskdef line.** Create an SSM SecureString parameter (for example
   `/sizeup-hub/mobile-token-keys`) holding `k1:<43 random characters>`
   (`python3 -c "import secrets;print('k1:' + secrets.token_urlsafe(32))"`), then add one line
   to the container's `secrets` in `deploy/aws/taskdef.json`: `{"name": "SIZEUP_MOBILE_TOKEN_KEYS", "valueFrom": "<that
   parameter's ARN>"}`, in a separate pull request. Create the parameter FIRST: a secret naming a parameter that does not
   exist blocks every deploy (this pull request deliberately does not touch the task definition). Key format: a kid of
   1 to 16 characters `A-Za-z0-9_-`, a secret of at least 32 characters from `A-Za-z0-9_+/=.-` with at least 10
   different characters (a repeated character is refused); a malformed variable is the same as an unset one. Rotation: put
   `k2:<new>,k1:<old>` (the first signs, both verify), deploy, wait 15 minutes (the longest access token), then drop `k1`.
2. **Turn it on:** `[mobile] enabled = true`, `features = ["auth"]` and `clients` in the hub's config, and a restart. The
   sign-in is only built on the hub role with a hub database, with Cloudflare Access configured (`[cloud] access_team`
   and `access_aud`: authorize needs a verified person) and a usable key; otherwise it logs one line and stays off.
3. **Cloudflare** (a person): as in [Switching on](#switching-on-sign-in-and-reads), step 3. Never a Bypass policy on
   an app path.
4. **Link association** (needed before anyone can sign in). The redirect is exactly `https://<hub host>/app/signed-in`,
   listed like that in the iOS client's `redirect_uris`. From the app developer: the Apple Team ID and bundle id(s), the
   Android package and the signing certificate's SHA-256, into `apple_team_id`, `apple_bundle_ids`, `android_package`,
   `android_sha256`. The hub then serves `https://<hub host>/.well-known/apple-app-site-association` (the one public
   path):

   ```json
   {"applinks": {"details": [{"appIDs": ["<TEAM ID>.<bundle id>"], "components": [{"/": "/app/signed-in"}]}]},
    "webcredentials": {"apps": ["<TEAM ID>.<bundle id>"]}}
   ```

   The app lists `webcredentials:<hub host>` in its Associated Domains (`ASWebAuthenticationSession`'s https callback
   uses it) and may list `applinks:<hub host>`. The hub serves no page at `/app/signed-in`: the system hands that address
   to the app.

**Off and undo.** Turn off: take `"auth"` out of `features` (or `enabled = false`) and restart (no key is read, no token
is issued or accepted); or remove the key. Turning off does not revoke devices: that is Settings > Users. Undo: revert the pull request; the three `mobile_*` tables in
`hub.sqlite` may stay (nothing reads them). A person's or a device's access is revoked in Settings > Users.

**Notes for the app team:**

1. Refresh single-flight, and store the new refresh token before using the new access token. Keep the previous one. If
   an answer is lost, send the same token again. On `invalid_grant`, try the previous token once, only within 24 hours of
   its replacement, before signing out.
2. Use an ephemeral browser session (no Access cookie stays); the sign-in sheet shows an HTML page for every refusal.
3. Wipe local data and go back to sign-in on `invalid_grant` (after the one try above), `device_revoked` or
   `user_inactive` (from `/auth/v1/token`). From `/api/v1`: a 401 `token_expired` means refresh now; a 401
   `device_revoked` or `user_inactive` means refresh now (the answer says whether it is over); after any other 401 renew
   at most once a minute. A 403 means the account is off only with code `user_inactive`. After an admin or self revoke
   the device's refresh tokens are deleted, so a refresh answers `invalid_grant`.
4. Keep `device_id` when a sign-in ends and send it to both `/auth/v1/authorize` (query) and `/auth/v1/token` (form):
   signing in again then keeps its slot.
5. `device_limit` (403 at token, or a page at authorize): three devices are signed in; sign one out first.
6. `429` and `503` carry `Retry-After`: wait, then send the same request. `/auth/v1/token` and `/revoke` may also
   answer 500, 503 or 409 in the `/api/v1` envelope (`error` is an object, not a string). A 409 on a code exchange: start
   the sign-in again. `408`: send it again.
7. Signed out while offline? Call `/auth/v1/revoke` later with the old refresh token. It revokes the device even if the
   token is dead or idle by then, unless the device has signed in again since.
8. **Removing a member** is deactivating them in Settings > Users. Taking them out of Cloudflare Access stops the web
   console, not the app's sign-in.
9. Every token answer carries `session_expires_at` (#1252). Schedule warnings on the phone 14, 3 and
   1 days before it, replacing the earlier ones each time the value changes, and remove them at sign-out.

---

## 9. Alignment with other work

- **The machine feed (`/api/feed/v1`, planned):** shares the change log ([§3.4](#34-live-updates-for-mobile)), the
  envelope conventions (cursor, epoch, 410/409, `(kind, id, rev)`, additive versioning) and the schema files. The change
  log is built once (PR 5) with a scope set per consumer. Its handler, like v1's, never routes a non-person principal
  into `CadApi`.
- **More stations:** station identity becomes per station (a token each, the station id in the token table, jobs
  targeted at a station). One principal table for devices, stations and feed keys:
  `principals(id, kind: person-device|station|service, …)`, one revocation UI, one rate limiter, one audit dimension.
  Media served to the app comes from the hub's best copy, never from a station directly.
- **Outbound guard (PR #541, #545):** SNS goes through `aws.sign`, so it is guarded for free. Add a test that device
  pushes refuse when outbound is off, and that a hand-started hub with real data cannot push to real phones. Staging's
  SNS platform app uses the APNs development (sandbox) environment.
- **One principal resolver** in `server.py` replaces the scattered checks: the Access cookie or header gives a person
  (web); a device bearer gives a person plus a device (v1); a station bearer gives a station (`/api/station/`); a feed
  bearer gives a service (`/api/feed/`). Each surface accepts exactly one kind and refuses the rest, and that is tested.

---

## 10. Phased plan

**Owner:** **Platform** = the hub, API, auth, push, change log and specs (the existing maintainers). **App** = the
native client (private repo). **Both** = needs work or inputs from each side.

**What the app developer can start now (App).**

- The app shell, navigation, MapLibre Native with OpenFreeMap tiles, and a push spike against a throwaway Firebase /
  APNs sandbox.
- The sign-in UX with AppAuth against a mock of the auth endpoints in [§3.3](#33-auth-for-the-native-app).
- Prototypes against a **local all-in-one hub with invented data** ([development.md](development.md)). Without Access
  everything is open: `/api/cad/state` + `/api/cad/stream` (SSE, `_delta` merge), `/api/cad/incident/<id>`,
  `POST /api/cad/unit/<id>/status`. **These are internal and will change:** use them for UI exploration only, behind a
  thin repository layer that is swapped for the generated v1 client later.
- Long-lead paperwork (Both: the department's accounts): an Apple Developer organisation account (needs a D-U-N-S number;
  **unverified** whether the department has one), the Critical Alerts entitlement request, the Play Console, bundle IDs
  and Associated Domains for the https redirect.

**The PRs, in order.**

| # | PR | Owner | Unblocks | Issue |
|---|---|---|---|---|
| 1 | `sizeup/api/v1` skeleton: route table, error envelope, `GET /api/v1/meta`, OpenAPI root + contract-test harness + spec/route parity test + synthetic-example check | Platform | spec-first work in the app | #557 |
| 2 | Principal resolver in `_admit`; `devices` table; `/auth/v1/authorize` (behind Access) + `/auth/v1/{token,revoke}`; `/.well-known/` association files; the app's own Access application (service token only); HMAC tokens (key in SSM); Settings > Users devices and Revoke; fail-closed tests ([§3.3](#33-auth-for-the-native-app)) | Platform (App supplies bundle/team IDs, tests on a device) | sign-in on a real device | #558 |
| 3 | Staging hub: task, hostname, Access app, synthetic seed, review account | Platform | TestFlight / Play internal | #559 |
| 4 | Read resources: `/api/v1/snapshot`, `/incidents` (active + recent, cursor), `/incidents/{id}`, `/units`, `/alarms`, `/me`; per-object `rev` + ETag; role and sourcekeys filtering | Platform | the main screens | #560 |
| 5 | Change log (shared with the machine feed) + `/api/v1/changes` + `/api/v1/stream` (SSE, `Last-Event-ID`) | Platform | a live app, resume after background | #561 |
| 6 | **DEFERRED** (out of scope, see Scope; #562 is on hold) Writes: unit status, alarm ack, incident note; Idempotency-Key table; `If-Match`; activity with device and version | Platform | crew actions | #562 |
| 7 | Push: `/api/v1/devices/{id}/push` registration, SNS platform apps, `Pushes` fan-out by kind and role, preferences, caps, the shared scrub, outbound-guard tests | Both (App: APNs key / FCM project, token registration, notification handling) | background alerts | #563 |
| 8 | Media: signed media URLs, clip and Listen endpoints, HLS token rewriting for live, DVR and attachments; ffmpeg in the image for AAC | Platform | audio and cameras | #564 |
| 9 | Map: server-side `style.json` shared with the web, `/api/v1/layers/*` | Platform | matching maps | #565 |
| 10 | Per-principal rate limits, `perf.py` client dimension, Health tile, `min_app` enforcement, deprecation headers | Platform | production rollout | #566 |
| 11 | (after D4/D5) Responders: "I'm responding", optional location while responding; unit-bound device AVL into `Cad.positions` | Both | who is coming, AVL | #567 |
| — | In parallel: #446 item 1 (no-op rev bumps) before a mobile beta; then measure, then DVR out (E) or 1 vCPU (F) (D9) | Platform | headroom | #446 |

The app consumes each platform PR as it lands: regenerate the client from the merged spec, then build the screen.

### 10.1 Read resources as built (#560)

`GET /api/v1/{snapshot, incidents, incidents/{id}, units, alarms}` (`sizeup/api/v1/reads.py`, `serialize.py`,
`paging.py`, `rev.py`; the spec is `api/openapi/v1/`). Each needs a device, the `reads` flag and the `read` role; none
writes. A deactivated person gets 403 `user_inactive` from the next request. `/me` is PR 2's.

- **rev and ETag, no schema change.** `rev = sha256(json(obj without rev, sorted keys, compact, ensure_ascii=False))[:16]`
  (`rev_of`), per object; the ETag is that rev (a list's: a hash of its item revs and `next`; the snapshot's: of the
  three lists' revs). `If-None-Match` (weak, quoted, a list or `*`) answers 304 with no body. A role's detail has its own
  rev, because what a role may not see is not in what is hashed.
- **Cursor.** `?after=<next>&limit=`, response `{items, next}`. The cursor is opaque (a version, the list's name and the
  last row's sort key: `(created_at, id)` newest first for incidents, `(sort, id)` for units), a keyset and not an
  offset, so rows added or changed between pages move nothing already sent. A cursor of another list, or a malformed
  one, is 400 `bad_cursor`; a bad `limit` is 400 `bad_request`. Caps: incidents 50 by default and at most 200, units 100
  and 500; the snapshot has at most 200 open incidents; alarms are at most 100 and have no paging.
- **Who sees what.** The console's rules, for `Settings.standing(email)["may"]`: premise notes and pre-plan points by
  category and kind (`for_incident(inc, may)`), another P25 system's radio rows only through `sourcekeys.may_see_context`
  (a device is a signed-in person). **Never sent:** the caller's name, address and phone as fields, nor in the
  chronology (the "Caller info: ..." line is dropped; an "Edited ..." line that names a caller field is dropped whole,
  and the match is deliberately broad: any edit line containing "caller" or "phone" becomes "Edited caller details",
  which can hide an unrelated edit that mentions a phone); operators' sign-in emails (a `<casey@example.org>` is
  dropped and any other token holding an address becomes "an operator"; a standalone " @ " or an "@Sample" stays); a
  talker's radio ID. **Everything else arrives as written** (#737): "ceiling height <6 ft", "½ mile" and a mayday's
  words are what a responder acts on. The radio ID is recognised by what it is, not by how a number looks, because
  many units are named by a four-digit number: an alarm's `who` and `what` and a radio row's `unit` lose the row's own
  `radio_id`; an `alarm` chronology line, worded by the CAD and with no ID beside it, loses "radio 41228" and a bare
  4+ digit number that is no unit on the board. A number said on the air is never masked. `scrub` reads at most 20000
  characters of a text (`SCRUB_MAX_CHARS`; the rest is cut and the output ends with an ellipsis), treats the
  compatibility forms of "@", "<" and ">" as those, drops zero-width and direction marks, and is one linear pass per
  step, so a long note cannot stall a cache rebuild. Residual: an email written to defeat a pattern ("a%40x.org",
  "a&#64;x.org", "a (at) x.org").
  **Chronology text is an allow-list:** only the kinds in
  `serialize.EVENT_TEXT_KINDS` carry text; every other kind (system, feed, radio, prealert, any added later) is sent as
  kind, time and operator with an empty text. **Sent as written, unfiltered:** an incident's `remarks`, `type_note`,
  `place` and address; the dispatches' text; operators' notes; `status` events (a unit's radio transcript, "E60 on
  scene: <said>"); `tones` events (paging-feed lines up to 2000 characters from outside the CAD); an alarm's `text`,
  `what`, `who` and `subject`; the radio rows' `text` in a detail (transcripts); a premise note's `text`; a pre-plan point's `note`. ANY of these
  can contain a name, address or phone number that a human or a transcript put there, and the server does not filter
  them: the CAD does not write the caller's details into these fields itself, but a human or a transcript can. Unit names, the pre-plan `label`, `geo_label` and `town` are not scrubbed. Site
  documents and the radio log are not served by these routes. The snapshot and the lists are the same for every role;
  premise, pre-plan and radio are only in an incident's detail.
- **Chronology moves the rev.** The incident summary carries `last_event_id` (the largest chronology event id, an
  integer, null only for an incident with no events), so a note or any other event changes the incident's `rev` in
  lists, the snapshot and the detail, though the summary shows no event text.
- **An incident's `rev` covers its detail too.** In the lists, the snapshot and the log it moves when, and only when,
  something `GET /api/v1/incidents/{id}` returns does (its chronology, dispatches, place and aircraft facts, its radio
  rows with their `has_audio`); a dispatch's audio and transmit state are not returned, so they move nothing. It is
  therefore **not** the hash of the item's own fields: the app compares it and never computes it. Building notes and
  pre-plan points edited on their own are not announced (the app re-reads an open call anyway).
- **A clip stored after its radio row** is no CAD write: it is looked for every 5 s for 10 minutes from when the row
  was first seen without it, however old the row.
- **Radio rows alone announce a call at most once every 5 s** (every phone reads again on each change): the first after
  a quiet spell at once, a change to anything else on the call always at once.
- **A stream and the sign-in (#652).** An open stream asks every 5 s whether its device is still valid and its person
  still allowed: revoke, sign-out, the end of the session, deactivation and demotion end it (`revoked`). An access
  token that merely expires does not close an open stream.
- **Source of truth.** `reads.py` and `serialize.py` define the shapes and `rev` (`rev_of` over the serialized object,
  the `rev` key itself excluded; `with_rev` adds it). The stream's `(kind, id, rev)` (PR 5) and the write answers and
  `If-Match` (PR 6) must reuse `rev_of` and `with_rev` on these same shapes. `epoch` stays null until PR 5.
- **Freshness.** A list is rebuilt at most once a second, so after a write a list can be up to 1 s stale:
  read-your-writes is not guaranteed on lists, and a client must not treat a stale list as a conflict. The single
  incident read is uncached.
- **Cost.** The lists come from caches keyed on `store.rev` with a 1 s rebuild floor (also rebuilt without a write when
  an incident or unit list is 30 s old, for the closed-in-the-last-day window, and alarms after 1 s), rebuilt by one
  request at a time (a burst of writes costs one rebuild a second; a failed build is remembered for that second); role-dependent parts (premise, pre-plan, radio) are built per request for one incident
  only. `Cad.state()` is not used: it builds the console's shared stream and must not be called from a request thread.

---

**A call's pages (#1271).** The call detail has an optional `pages` list (`schemas/IncidentDetail.yaml`):
time, type, channel and words of each 60 Control page on the call, oldest first, which one made it, and which are only
nested ("Same call?", [#1228](https://github.com/actualsecurity/sizeup/pull/1228)): what the console's call shows, no
more. The list is under the call's `rev`: nesting, Separate and Merge change it without touching the call's own row,
and the change stream (#561) announces the call.
A clip put on the call as a page, by a person, or named by a page report on it is listed. One linked only because its
words name the address is listed when it can be told to be this call's page (#1371): our tones and no other town said;
tones nobody named, only when its words put it in the call's own town; the untoned voice half of our tones-only page.
A clip with our tones that says no town is also listed when those tones are on one of the call's own pages (a repeat on a
call out of town). Untoned talk is no page, and another event's page is never listed. A dismissed or merged card lists the page clips still linked to it, as any call does (`opened` only
while the card still holds the report of the page that made it). If the hub cannot read the pages, `pages` is left out,
not empty.

**What a unit's status means (#1237).** A unit has an optional `state` (`available | dispatched |
responding | on_scene | out_of_service | other`) and `status_name`, so the app keeps no list of codes of its own. The
hub works `state` out from the status's role in Settings > Lists as it is now: free is `available`, enroute is
`responding`, no role (and an unknown code) is `other`, and the other roles keep their meaning. Both are under the
unit's `rev`.

**Rigs assumed to be going.** A full department call puts its department's rigs on as dispatched, before
anything says which went. While nothing does (no en route or on location time, and no status, person, county listing or
page naming the rig since), the rig is assumed: the console and the app draw it lighter. A unit of a call
(`schemas/Assignment.yaml`, wherever a call is served: list, snapshot, detail, changes) and a unit of the board
(`schemas/Unit.yaml`) then carry `assumed: true`; the field is left out otherwise, and on a cleared row. The hub has one
rule for it (`assumed()` in `sizeup/cad/store.py`), the console's; the app never works it out from times or statuses.
It is under the call's and the unit's `rev`, and the change stream announces both when it changes. Neither the alert's
words nor the push payload changes, and the lock screen card is not asked to mark these rigs.

**Worked out, not confirmed (#1672, #1664).** A unit of a call (`schemas/Assignment.yaml`) carries
`unconfirmed: true` while its Responding or On scene was worked out and not said, and an alarm
(`schemas/Alarm.yaml`) while only one speech model heard a mayday; the field is left out otherwise. The API sends what
the row says, so the work that sets it (#1672 for units, #1676 for alarms) has to put it on the rows the API reads, not
only on the console's decorated copies. The app shows "not confirmed" and never styles such a status as a firm one; a
mayday stays as critical as any. An alarm the hub ends itself has its reason in `clear_by` and keeps the mark; a person's all clear drops it.

**Who is dispatching (#1398).** The snapshot has an optional `dispatching` (`schemas/Dispatching.yaml`), behind the
`[mobile]` feature `dispatching`, off by default: the department-wide mode of
[#311](https://github.com/actualsecurity/sizeup/issues/311) (`sizeup/cad/automode.py`), for every signed-in person, as
the console's header shows it to every role.

- `mode` is `60control` or `pcfd`. It is a plain string: a client ignores the whole object for a mode it doesn't know.
- `label` is the words to show: "60 Control is dispatching", "PCFD is dispatching".
- `since` is when the mode was last switched: the time stored with the mode in the CAD's database, so it is the same
  after a restart or a handover. Left out while there is no such record (never switched).
- Who switched it is not said.
- Left out with the feature off. An app shows nothing then: it never assumes 60 Control.
- **A switch reaches an open app at once.** The snapshot's `rev` and ETag cover `dispatching`, the hub reads it for
  each snapshot (not from a cached list, so a read made because of the change never gets the old mode), and the change
  stream and `GET /api/v1/changes` get a kind `dispatching`, id `current`, whose `rev` is the object's. The app then reads the
  snapshot again. The console's switch waits for none of this: the change log is written off the request's thread.
- **An older app** ignores the new field. It doesn't know the new change kind: it ignores it, or, as the iPhone app of
  2026-12 does, reads its lists once more.
- The switch itself sends no alert.

**Notices (#1349).** Settings > Lists marks event types nobody responds to (TYPE/SUBTYPE, then */SUBTYPE,
then TYPE, as `event_class`; the Notification type is one from the start). An incident of such a type carries
`notice: true` wherever it is served (list, snapshot, detail, changes); the field is left out otherwise. A rule counts
only while the type itself is non-emergency. An emergency, or an event the alerts treat as one (an emergency page on it
or nested in it, an emergency folded into it), is never a notice: a call upgraded to an emergency drops the field at once.
It is under the call's `rev`, so an upgrade or a changed setting moves it and the change stream announces the call. A client never works it out from the type. The app
lists notices apart from the calls, leaves them out of the number on Calls and off the widget's open call, starts no lock
screen card for one and ends an open card when a read says its call is now a notice. The hub starts no card itself, and
which alerts are sent, to whom, and what they say do not change.

**Acknowledging a notice (#1349).** A person says they have seen a notice:
`PUT /api/v1/me/incidents/{id}/acknowledgement` with `seq` and `age_s`, under the `responders` feature (no new feature
name), for every account with the `read` role, the person taken from the token.

- **A kind of its own.** Never among `responders`: not in its items or counts, not in the console's Responding, not in the
  `responders` change kind. An app that knows nothing of it ignores the new field and shows the notice as before.
- **Once.** A tap is dated receive time less `age_s`; a retry, a second press or another phone answers `unchanged`.
  The earliest tap counts: a second phone's earlier one that arrives later moves the time back to it, as long as it is
  sent within 24 h of the tap. There is no taking it back.
- **Refused** with 409 `call_closed` once the event is closed or dismissed, and 409 `not_notice` when it is no notice now
  (an emergency or one the alerts treat as such, an emergency type, or a changed rule). The app drops a queued one then
  and, as for answers from an alert, tells the person: it wasn't recorded, and for `not_notice`, that this is now a call,
  with the answer buttons. A retry of one already recorded is 200.
- **Answers on a notice** are still accepted while it is open, as older apps send them: listed and counted among the
  responders as on any call, the console's Responding included. They are not acknowledgements.
- **Served** as `acknowledged` on the incident, wherever a notice is served: each person (as `Person`, never an email)
  with their time, the reader included, the same for everyone signed in. `Me.person_id` says which one is the reader.
  Under the incident's `rev`; the change stream announces the incident. Left out while it is not a notice: earlier
  acknowledgements are kept, and show again if it goes back to one.
- **Two cards of one call** are read together, as answers are: each person once, the earliest time.
- **Kept** as answers are: in `hub.sqlite`, never `cad.sqlite`, every write kept for audit for 1 year. So, like an
  answer, it is not a line in the event's chronology.
- **From the alert.** A `dispatch` of an open notice has `aps.category` `"notice"` where a call's has `"call"` (same
  conditions: new or changed, not an ending, a drill or a test, `responders` on). The app registers the category `notice`
  with one action, Acknowledge, which works on a locked phone and does not open the app. An app that does not know the
  category shows a plain alert. Upgraded to an emergency, the next change of the alert has `call`, and its buttons.
- **No signal.** The app keeps it, shows it as not sent, and sends it later until a 200, a 400, a 404 or a 409. It
  drops one older than 24 h, which the hub would refuse with 400 for ever; the notice then shows as not acknowledged
  again.

**A notice that stays up.** A notice of any kind that says until when (a building's alarm offline until 18:00, a road
closed, gas work), written by the county or typed by a dispatcher; or one with no end that is offline or on test, or was
made by hand. The county closes its event at once; the hub keeps the notice up.

- **While it is up** the event keeps `notice: true` and stays in the open list, though the county has closed it. It can
  be acknowledged as any open notice can (a closed one still answers 409 `call_closed`).
- **`notice_info`** (`schemas/NoticeInfo.yaml`), on the notice: `what`, `title`, `until_at`, `open_ended`. `until_at` is
  epoch seconds on the hub's clock, as the other times, or null with `open_ended` true. Show `title` as the event's
  title. It is absent on a notice that says nothing of this kind, and is dropped when the notice ends or becomes a call.
- **`place_notices`** (`schemas/PlaceNotice.yaml`), on another open event at the same building: `incident_id`, `title`,
  `until_at`, `open_ended`. Left out when empty. A new call there has it from the start. One whose address is only a street
  or a crossing is a street notice (below); one about the department (another's rigs covering) is on no other event.
  Nor is news of units. `what` is "Notice" when the words say no one kind; it is never the county's category.
- **The title names the day** when the end is not today ("until Mon 08:00", "until 01/04 08:00" a week or more away). It
  turns at midnight by itself and travels as any change.
- **Changes** travel as any change to an event: a new time, a notice appearing, changing or ending moves the `rev` of the
  notice and of each event at that building, and the change stream announces them.
- **The same in every answer** that carries an incident: the list, the snapshot, the detail.
- **No alert changes.** A notice's alerts stay quiet, a changed time sends none, and the county's comment is in no push.

**A street notice** (#1437): a road closed, a water main, work in the road; its address is a street or a crossing.

- **On the same street**: in `place_notices` of each open event on that street, with `why: street` (`building`, or left
  out, for one at the same building). A crossing counts for both its streets. The same street means the same town too: an
  address whose town is not known matches nothing. Which kinds are about a street is their "About" in Settings >
  Lists (road closure, water main and gas or utility work to begin with). `title` ends with where on the street when the
  notice gives it ("Road closure until 18:00, Example St at Sample Rd"), and `place` has it alone.
- **On the way**: `route_notices` (`schemas/RouteNotice.yaml`) of an open event has each street notice on the likely
  route of a rig going to it, with `units`, those rigs. One already in `place_notices` is not repeated.
- **Who sees which.** Everyone sees `place_notices`. One in `route_notices` is shown only when the rig the person picked,
  or with none picked the rig or car they are tied to, is in its `units`. So with no rig there is none, and a pick shows
  it without a new read. Nobody has one for the way in their own car.
- **A chief's "to the scene"** is their car responding: its route counts as any rig's. It starts from where the car or
  the chief's shared location is; with neither there is no route, and only the notices of the street show.
- **`place`**: where it is, in a few words, as "Road closed until 18:00" alone says too little on a call elsewhere. Left
  out when it is not known. A notice that can't be put on the map is on no route.
- **Changes.** A rig's notice goes when it has passed it, is on location or is off the call, and does not come back by
  itself on the same trip. Only a changed list moves the event's `rev`, never a rig's movement alone.
- **A sure place only.** A notice is on a route when its crossing, its block between two streets or its house number
  is found on the road map by its own map point, in its town. A street with none of these, a notice with no map point
  or one the geocoder was unsure of is on no route (it still shows on calls on its street).
- **It informs only**: no route, recommendation or alert changes by it.
  It is read only where comments already are.
- **An older app** ignores both fields and shows the notice as before, open until the hub closes it.

**Names beside codes (#1440).** The lists are edited in Settings, so the app takes names from the hub, not from a list
of its own: `type_name`, `subtype_name`, `disposition_name` and `received_via_name` on an incident (list, snapshot,
detail), the first three on an earlier call and `type_name` in its by-type counts, and `status_name` and `status_role`
on a unit and on a unit on a call. A retired item keeps its name. A code with no name has no field: the app then shows
the code (or a built-in name, for an older hub). `status_role` "" is a status with no role, not an unknown one.

A rename or a new item needs no restart and no app update: the next read says it. Because the names are in the revs, an
edit also reaches open screens as ordinary `change` entries for the listed calls and the units whose answer it changed
(none for an edit nothing listed uses). The app only rings on these and reads once; a rename of a status that most of the
board is in can exceed one stream's queue (256), which ends that stream, and the app reconnects and reads once, as after
a deploy.

Sent by name already: ranks, qualifications, companies and app roles (10.5), an incoming page's `type_name`, channel
names. Left as codes because no one edits them in Settings: an incident's `status` and `source`, unit, rig and point
kinds, document kinds, premise categories, boards, `response`, radio `service`.

### 10.2 The size-up as built (#1215)

`GET /api/v1/incidents/{id}/size-up` answers `schemas/SizeUp.yaml`: the nearest hydrants, the building and the
department's earlier calls there. A device, the `reads` flag, the `read` role; the same for every role, as on the console.
`sizeup/cad/surroundings.py` finds the parts, `serialize.size_up` shapes them.

- **Site documents** ([§5.2](#52-site-documents-1256)) are in it when the `documents` feature is on, and are the one part
  that depends on the role.
- **Its own resource, not more fields on the detail:** the detail's rev moves with every note and radio row, this one
  rarely, so a phone that asks again gets a 304.
- **"None" and "not known" differ.** An empty list is a fact; null is a gap; a part that could not be read is also named
  in `failed`. The app words the three differently.
- **An assumed hydrant class is another field than a tested one.**
- **A hydrant's distance is a hose lay where one can be worked out** (the admin, 2026-12-24): along the street centreline
  on the road graph, one-ways ignored, plus the stretches at either end, as #797 has it. It is an estimate and called
  one. The straight line is a field of its own, so it is never taken for a lay.
- **Never sent:** the parcel owner's name, and an earlier call's caller, remarks or address.
- **When "none nearby" is said:** only where the hydrant layer has one within 1.5 km in the call's own town. Some towns are
  not in the layer at all, whatever stands across the line. Otherwise it is null. A county layer still loading is `failed`.
- **Hydrants with no known lay come after all that have one:** a short straight line may be a long way round.
- **The tax record is the lot's the call's point is in**, when the building stands on it. One roof may cover a row of
  houses, and a neighbour's record is worse than none. The living area is the lot's, and null when the record is a unit's.
- **The department's own building record** (the buildings editor, [docs/buildings-api.md](buildings-api.md)) is in
  `building`: optional `name`, `floors` and `notes`, left out when empty, and its height in place of the county's when it
  set one. One read for both size-ups and for any other screen (`OwnBuildings.facts`): the building that lists the
  address, else the one the point is in, never the nearest. It is there though the county has no outline or is not loaded.
  Anyone signed in reads it, as on the website. Older apps ignore the new fields.
- **An edit shows on the next ask** (the `rev` moves). No change event covers a size-up, for these or for the county's
  facts, so a phone is not told: it sees the edit when it asks again.
- **What is in the building's outline is at every address in it** (`sizeup/cad/atbuilding.py`, the console's rule too):
  premise notes, pre-plan points and documents, on a call, a look-up, a typed address and `/api/v1/site`. The outline
  is one only: the one an address point of that very number is in, or that one of our buildings listing it has; every
  number of a range with a point is in it; never the map point alone, never the nearest (a place with no house number:
  the one its point is in). When it can't be said which, nothing is added. An item filed under another
  of the building's addresses (or another shop under its roof) has `at_address` and `nearby: true`, comes after this
  address's own, and is never critical for this place: a size-up and a call's detail send its `priority` as 2 (site
  information, where it is edited, the recorded one).
  One of our own buildings that lists both addresses makes them one. With no footprints loaded: by address, as before.
- **An earlier call is one made before this one.** Left out: cards closed as DUPLICATE, and one still open made within 5
  minutes before (the same call on two cards). The console's History here still lists them.
- **A read writes nothing.** `AddressHistory.here()` keys calls as it reads; `past()` keys the few waiting for the answer only.
  During a backfill the part is `failed`, never a low count.
- **Cost:** a tone-out opens one call on every phone, so the hydrants and the building are worked out once and kept until
  the call moves or the data changes (64 answers at most). A request waits 3 s at most for another's answer, then says
  `failed`. An answer whose hose lays faulted is not kept.

#### Around the address (#1262)

`sizeup/cad/around.py`. An optional `around` on the same answer (`schemas/Around.yaml`), behind the `[mobile]` flag `around` as well as `reads`.
It holds what changes how a crew arrives or works, and nothing else:

| Part | What | From | Not known when |
|---|---|---|---|
| `weather` | wind and gust with the direction it blows from, temperature (flagged at 32 F or colder, 85 F or warmer), rain, snow, ice or fog | the hub's NWS station | the observation is over 2 h old; over 25 km from the hub's area |
| `alerts` | NWS alerts in force or starting within 6 h (with the start), at most 3 | our county's zones | not read for 15 min and none in force; outside the county |
| `roads` | closures and road works in effect now, at most 3 | 511NY and Thruway events, the road projects list | 511NY's events not read for 30 min and nothing to show; outside the county |
| `rail` | a railroad within 100 m | the county's layer | the layer is not loaded; outside the county |
| `highways` | a highway, parkway or ramp within 100 m | the road graph | no graph; off its area |

- **Near** for a road item: within 300 m of the map point, or on the call's own street within 1.5 km (as the console's
  incident line), or along the usual drive from one of our firehouses, for items within 3 km of the call. The drive is
  worked out on the road graph without regard to the closure, so what is closed on the way a crew would take shows up.
- **The drive in is worked out off the request.** The first answer for a new call may say `way_in_checked: false`;
  the app asks again, as it does anyway. It stays `false` until every firehouse has its route; a drive that missed
  one is tried again after a minute.
- **No new outside request.** A phone asking reads what the hub has in memory and does not wake a source that is read only
  while someone looks. Such a source's items count only when it was read in the last hour.
- **What is thin.** The road feeds are mostly about state roads; a village street closed for local work is usually in none.
  An empty list is worded "none reported by 511NY, Thruway", never "clear".
- **Not in it:** trains approaching (the MTA feed is read only while someone looks), village road notices and project
  lists (no dates), tides, vessels, aircraft, cameras, and the other GIS hazards of #797.

### 10.2.1 Look-up: a size-up with no call (#1257)

For a call that comes in by phone or radio before it is in the system, for a wrong address, and for learning buildings.
`GET /api/v1/places?q=` searches; `GET /api/v1/places/size-up?id=` gives one result's notes, pre-plan points, hydrants,
building and earlier calls, in the shapes of the incident's detail and size-up. A device, the `lookup` flag (off by
default), the `read` role.

- **`place_notices`** (`schemas/PlaceNotice.yaml`): the notices up at the place's building, by the rule and in the
  shape an event there has them ([§10.1](#101-types-statuses-and-kinds-are-named-by-the-hub)); left out when there are
  none. A hub that keeps no notices up sends none.
- **`around` (#1262) and `documents` (#1256) too**, each behind its own flag and in the shapes of the incident's
  size-up: a call not yet in the system gets the weather, the roads in and the building's plans.
- **The same sources as the console:** the place search behind `/api/cad/places` (the gazetteer in memory, the
  department's place names), the address keys behind History here, premise notes and pre-plan points with their role
  rules. No outside geocoder, at any keystroke.
- **A street alone is no result:** a size-up at an arbitrary point of it would read as facts about an address.
- **Our district first**, whatever else matches better elsewhere. Spelling is corrected only when nothing matches as
  typed, so a right address is never "corrected".
- **Never more than a role sees:** the console's place search, History here and premise notes are open to anyone signed
  in, by role for notes and points; site documents follow §5.2's rule. The radio log is not served. A place name's
  internal note is not sent by the search.
- **Address history is sensitive.** Per person, over all their devices: 30 different places in 10 minutes, 150 in a day
  (the numbers are the admin's to change); a place already opened that day is free. Each place opened is a line in the
  person's activity (kind `search`, at most once in 10 minutes for the same place), readable by them and the platform
  admins, kept 90 days, as a console search is. Keystrokes are not recorded, and the logs never hold an address. Reaching
  a limit is a `refused` line. The limits are counted by the running hub.
- **Cost:** a search is one pass of the index in memory, a few milliseconds of one core with about a thousand place
  names; one that finds nothing may cost a few tens of milliseconds while the misspelt word is looked for (4 a
  second per person at most). A place's size-up costs what an incident's does, and its hydrants and building are kept
  apart from the calls' (64 answers), so browsing never pushes out what a tone-out's phones are reading. With `around`,
  the drive in is worked out on a background worker of the look-up's own, never the one a live call waits on. At most 2
  places are sized up at once (503, ask again), so look-ups leave the app's other request slots to the calls.
- **The one write by a read** is that activity line (`user_activity`, beside the sign-in's lines). Nothing else changes.

### 10.3 Responder status and duty (#567)

To replace IamResponding in the app. **Served behind the `responders` feature, off by default:** `[mobile] features` with
`auth` and `responders` (the hub refuses to start with `responders` and no `auth`). The web console shows none of it
yet. The app hears of changes by the kinds below, and polls too.

| Endpoint | What |
|---|---|
| `GET /api/v1/incidents/{id}/responders` | who has answered for a call |
| `PUT /api/v1/me/incidents/{id}/response` | my answer: responding (to the station or the scene, with an optional ETA; to the station, also which firehouse and rig), arrived, not coming |
| `GET /api/v1/duty` | who is on duty now |
| `PUT /api/v1/me/duty` | my duty: on (optionally until a time) or off |

**Who.** A signed-in device, the `responders` flag, the `read` role: every active account, viewers too. The person is the
token's, never the body's, so nobody can set another's status. Everyone signed in reads both lists. A person is shown by
name and callsign, never email, so admins need to name members in Settings > Users first. A deactivated person drops off
both lists at once.

**Where it is kept.** New tables in `hub.sqlite`, never `cad.sqlite`: no incident, unit, chronology, alarm or `store.rev`
moves. Each change is kept for audit for 1 year (decided 2026-12-24); only the current value is served. The handler's write routes
are named in `DEVICE_BOOKKEEPING` (`tests/test_api_v1_readonly.py`), and a test there fingerprints `cad.sqlite` around
them too.

**Retries and two phones.** No `Idempotency-Key` here: replaying a stored first answer could show a value that has since
changed. A write is a `PUT` of the whole value with `seq` and `age_s`.

- The same phone and `seq` again: `unchanged`, nothing written. The same `seq` with anything but `age_s` changed: 422.
- One phone: a lower `seq` than the last one applied is `superseded`, however late it arrives.
- Two phones: the later tap wins, dated as receive time less `age_s`. A late delivery of an earlier tap is `superseded`.
  This is as exact as the time a request spends on the way, so the app gives up on a request after about 15 s and
  sends it again with a new `age_s`.
- The answer always carries `current`: the app shows that, not what it sent.
- **A counter that starts over.** The app keeps the counter with the device's tokens in the keychain. Every list and
  answer also carries `last_seq`, the highest the hub holds from this phone; the app counts on from whichever is higher,
  and if a change just made comes back `superseded` with nothing newer in `current`, sends it again above `last_seq`.
  Standing down (not coming, duty off, pause, off, out) is never refused for a low or reused `seq` when it was tapped
  more than 30 s after what that phone sent before.
- **A hub that went back** (its database restored from a little earlier). The app remembers the `updated_at` of the
  answer that acknowledged its change. If a later `current` (or `mine`) is missing or has an older `updated_at`, it
  sends the change again, once: the same `seq` with a new `age_s`.
  **Known limit:** until that phone's app next runs, a "not coming" the restore lost still shows the member as coming.

**Which rig (`rig_choice`, off by default, with `responders`).** A driver or an officer who is going to the station also
says which firehouse and which rig, so that everyone sees who is getting what. It goes by their profile (#1273), not by a
permission role: any rank is an officer, any qualification ticked as driving (one the admins add too) makes a
driver, and someone can be both. For everyone else "to the station" stays one tap.

- `ResponseList.rig_choice` is there only for the people asked, and only while the call is open. No `rig_choice` (the
  feature off, `profiles` off, an older hub, no profiles stored yet): the app asks nothing.
- **What is offered:** the department's apparatus that is available or in quarters and on no call, or dispatched to this
  call and not out yet (a page assigns the due rigs before anyone is in them). Never a chief's car, a placeholder or
  another agency's unit. A rig with no home firehouse set (Settings > Units) has `place_id` null and shows under every one.
  Those dispatched to the call come first and spares last. With `driver_lists`, a person with a list is offered only it
  and the unit they are tied to, their company's rigs first ([10.5](#105-profiles-and-titles-1273)).
- The answer's `PUT` takes optional `place` and `rig` with responding to the station. The app sends "to the station" at
  the first tap and again, with a new `seq`, as each is picked: a choice not finished never costs the answer.
- **Two people on one rig** are both kept: a driver and an officer ride together. The app shows who already has a rig.
- An unknown id, or one from a person who isn't asked, is left out and the answer stands. A rig that left after the tap
  still counts. `arrived` keeps both; to the scene and not coming drop them.
- `Response.place` and `Response.rig` go to everyone who reads the list. Nothing changes the unit, its status or the
  call's units, with two exceptions: a chief's car, below, and "Responding with the rig"
  ([#1401](#in-the-rig-until-they-arent-1401)).
- With `driver_lists`, a person with a list of the rigs they drive is offered only those
  ([§10.5](#105-profiles-and-titles-1273)).
- **Crew** (#1678). `Response.crew: true`: as far as is known, this answer is not the rig's driver. With `driver_lists`:
  the rig isn't on the person's driver list and isn't their own chief's car (also when they are the only one with it), or another of its drivers named
  it on this call before them and still does. Without it: somebody else named it first. "Before" is when each first
  named that rig on the call, so an answer sent again keeps its turn. One who stops coming, takes another rig or said
  "Not in the rig" no longer has it, and is `crew` itself: an answer naming the rig without `crew` is always its driver's.
  It can still be picked, and it changes nothing about the rig's place.

#### A chief's answer puts a unit on the call (#1422)

**Behind the `chief_cars` feature, off by default,** which needs `response_location` (and so `rigs`, `rig_choice` and
`responders`). Apart from "Responding with the rig" (#1401) it is the only case in which an answer writes to the call,
and only for a person **tied to a unit of the
chief officer kind** (6.1's tie, in Settings > Users: one person a car, one car a person). Under it nobody else's answer changes
anything, a driver's pick included. No request changes: the answer is the same `PUT`, and `my_unit` in its result and in
`ResponseList` says what became of it.

**Only with location allowed.** Nothing is put on unless the phone that answered has `rig_sharing` `on` (6.2's yes,
`PUT /api/v1/me/rig/sharing`), and the Settings rig location switch is on. Without it the answer is just the answer, as
today: the hub writes nothing to the call or its chronology, and `my_unit` says `not_put`, `no_location`. For this, a
person tied to a chief's car is given `rig_sharing` too, and their yes on a phone also chooses it as the car's phone
(6.1's "Use this phone") when none is chosen.

- They are asked as anyone is (6.2): once, up front, on the Calls screen, so `rig_sharing` is `unasked` for them before
  any pick; after that it is in the app's settings. Nothing here counts on a question put on a call's page.
- The app keeps `on` true only while iOS lets it read the location: it says `on: false` when the permission is taken
  away, and `on: true` again only if the person's own switch is still on.

| The person's standing answer on the call | The unit | When |
|---|---|---|
| responding, to the scene | their car | put on as Responding at once |
| responding, to the station, with a `rig` other than their car | that rig | put on as **Dispatched** once their phone is at the firehouse, Responding once it has left; never the car |
| responding, to the station, no `rig` | none | |

**Their pick is a pick like anyone's.** 6.2 starts nothing for a tied person who picks another rig. A person tied to a
chief's car is the exception: with their yes, their phone shares on the way to the firehouse for that pick, and may then
be in that rig, by 6.2's rules. Their car shows nothing meanwhile (`getting_other`).

**"At the firehouse"** is the phone's place only: two fixes in a row within 150 m of the picked firehouse (else the
rig's). An `arrived` answer is no substitute. Until then `my_unit.state` is `waiting`. The wait ends with the pick
(6.2's ends) and with the call.

**Never Responding while it is in the bay.** At the firehouse the rig goes on Dispatched. It becomes Responding when the
radio, the county or a person at the console says so, or on the person's own word that they are in it and out: their yes
to "Are you in <rig>?", or `in_rig: true`, once their phone has left (6.2, which is unchanged). The unit need not be en
route for that: a phone that has left with no en route from anyone is `left`, is asked within 3 minutes, and its yes
makes it `in_rig`. (The hub finds `in_rig` by itself only after an en route from the radio, the county or the console,
so the app never writes Responding on a finding of the hub's own.)

With `rig_follow`, that word confirms the rig only on the call of the person's **newest** standing answer that names it
(cards joined into one call count as that call), and only while the phone is in the rig for that call (#1584). Somebody
who answers one call "to the station", picks a rig and, before it leaves, answers another "with the rig" takes it to the
second: what the app put on the first is not confirmed by their word, and moves as it does before anybody is in the rig.
A second pick "to the station" moves nothing, so the rig stays Dispatched on the first, unconfirmed. Another person's
answer never moves it, and their own newest answer is what their word goes by. Where the newer answer was not put on
(`not_put`, other than `no_location`) and the phone is still in the rig for the first call, their word counts for the
first again.

**Allowed or taken away during a call.**

- **Allowed:** a picked rig whose pick still stands starts to wait, and goes on when fixes from after the yes show the
  phone at the firehouse. The car of a "to the scene" answer goes on only if the yes reaches the hub within the same 2
  minutes of the tap (below); later, the person answers again.
- **Taken away:** the places go at once and the sharing ends (6.2). A rig still waiting is not put on (`no_location`).
  A unit already on the call **stays on it**: it is the board's now, and the radio, the county or a person decide. A
  changed answer still takes off what the app put on, as below, with or without location.

**The write** is the console's own, `CadStore.assign` (and, for a rig's later Responding, its status write): the
store's one transaction, with its chronology line, the same in both dispatching modes, 60 Control and PCFD. It sends no
dispatch, keys no transmitter and raises no push.

**Its source is "app answer"** (`by="app"`, the line naming the person), never a person at the console:

- It sets no `manual_edits` (`mark_manual`), so the county and the radio go on moving the unit, older radio and county
  news is not outranked, no part of the automatic release is kept away, and a call a person accepted early stays
  tracked.
- It records **no dispatch, en route or on scene time**, for a car's Responding, a rig's Dispatched and a rig's
  Responding alike. So none of it feeds response times, the way back, or the quarters rules, nor reads as the rig going
  out to 6.1, 6.2 or the already-out offer. A time the county or the radio gives later is recorded as usual.

**The rules of a write.**

- **The answer first.** It is saved and answered as today. The unit is written afterwards, by the leader, on the thread
  that already follows answers, so the answer never waits for it and never fails with it; a write that fails is
  `not_put`, `failed`. The console's dispatch path takes no new lock and does no new work.
- **Once an answer.** The write belongs to the person's answer by its `seq`: a retry, a handover or a second look writes
  nothing again. A rig's Responding is one more write of the same answer, forward only, and not made over a status the
  radio, the county or a person has given it since.
- **Not from the past.** Only for an answer tapped at most **2 minutes** before the hub got it (`age_s`), on a call that
  is pending or active. A queued page, a closed or dismissed call, and a card that was merged away get nothing
  (`too_late`, `call_over`; for a queued page `not_put` without a `why`: it isn't over). An automatic answer (`auto`)
  puts nothing on. An answer from the lock screen is by hand and
  does.
- **Not moved.** A unit on another open call stays there (`busy`); this call's chronology says the person answered and
  the unit is still on the other. So does a unit On location on no call. A rig only assumed by the full department rule
  may be taken, as by anyone.
- **Already on this call:** nothing is added. A car goes forward to Responding if it was behind; a picked rig keeps its
  status until that phone is `in_rig`. "Responding with the rig" moves it forward only with the rig's radio
  ([#1401](#in-the-rig-until-they-arent-1401), #1656). A status is never set back.
- **Out of service** is refused, as for any automatic write (`out_of_service`), with the chronology line.
- **A person, the radio or the county decide afterwards.** Once any of them has taken it off this call, the app never
  puts it back on this call (`removed`).

**The mark.** An assignment the app made has a row in `cad.sqlite`: `app_units (assignment_id INTEGER PRIMARY KEY,
person, seq, added_at, confirmed_at)`, dropped with its assignment. It is **app-only** while `confirmed_at` is null and
the assignment has no en route or on location time: `app_only(a)` in `sizeup/cad/store.py`, beside `assumed(a)`. Only an assignment the app itself made has a row; a unit
already on the call gets none.

`confirmed_at` is set once, never cleared, by exactly what makes an assumed rig firm (`Store._firm`): a status from
the county, the radio or the console, the county listing or a page naming the unit, a person adding it or sending it
back. Also by the person's own word that they are in that rig and out (`in_rig`). The app's own first write, the car's
Responding and the rig's Dispatched, does not set it.

The mark goes with the unit's assignment when that gets a new row: an undo of an automatic close or release that puts
the unit back, and two events merged (where the unit was on both and anything but the app had said so of either, the one
kept is confirmed). The row stays after the unit is released, so `app_only()` answers for cleared assignments too.

The radio's "returning" takes a chief's car, and any app-put unit, off like any other; the app's own Responding is only
never the evidence for the quarters and way-back rules.

While 60 Control is dispatching, a call closed in CAD Times closes here and releases every unit on it, whoever put it
there; with PCFD dispatching CAD Times never closes ours. So the mark matters only for calls the county doesn't have or
hasn't closed.

**While app-only:**

- **The automatic close does not count it.** To the close it is as if the unit were not on the call: no waiting, no
  "close?". Closing the call, by hand or by itself, releases it like any unit.
- **A changed answer takes it off** (another destination, another rig, not coming, `withdrawn`), source "app answer":
  a unit that was Responding as Cancelled enroute; a rig that never left (still Dispatched as the app put it on, with no
  time) goes back to the status it had before. Not while somebody else's standing answer asks for that unit. The
  department's placeholder that only the app's Responding released goes back on the call with it. A confirmed one is
  never taken off by an answer, nor is a unit that was on the call before the answer. "Arrived" changes no status and
  takes nothing off, whatever destination it names.
- **For the rest of the CAD it is a unit on the call:** busy to recommendations, on for the full department rule (which
  neither adds it twice nor removes it) and for a pair's swap.

**The car's place** is with its owner, so under `chief_cars` the firehouse rule (#1384) does not apply to a tie to a
chief's car: while the car is on a call, the chosen phone gives its place at once. What still holds: location allowed, a
place shown only within 15 km of the call or the district (`FOLLOW_NEAR_M`), **Not in the rig**, the Settings switch,
and 6.2's `getting_other` (while they are getting another rig their car shows nothing). A car has no way back to show:
its share ends when it is cleared off the call, so nobody is followed home.

**Clocks.** No phone time is ever sent. `age_s` and `eta_s` are durations; `until` is picked on the phone and converted
to the hub's clock with `server_time`.

**No signal.** The app queues the latest change per call and one for duty, shows it as **not sent** until a 200, and
tells the member to use another way to say they are coming. It drops a queued change after 24 h. To others the member
looks as before: not listed (not heard from, never "not coming") or their earlier answer with its age. There is no
online or last-seen indicator.

**Call closed.** A new answer is a 409 `call_closed`. The list stays readable with `open: false`, as it was at the close.
A reopened call (a wrong close undone) shows the answers again, less those since expired.

**Two cards of one call.** An answer stays on the card it was given on. A page merged into or nested in the county's
card, a page card the hub attached to the call (dismissed, its page moved there), and a feed's duplicate, are read with
that call: each person once, by their latest tap on either card. A person
saying it is another call (Separate, or undoing a merge) parts them: each card then has the answers given on it. A nested
page taken back out for any other reason (the call was over, someone worked on the card, it may be another call, or no
reason recorded) keeps what was shown: an answer **tapped** while the two were one keeps counting on both, so nobody
vanishes, until that person next answers on the card it was given on; an answer tapped after it was taken out counts on
its own card only. If they become one call again, the latest tap counts on both. A card that then moves to another call
(a person merges it there, or the hub attaches its page there) is that call's: it and the call it was in before no longer
read each other's answers. **Nobody who stood down shows as responding again:** however two cards are split, a
`not_coming` tapped before the split still counts on the call the card left, until that person taps a newer answer there
(and on the card itself it replaces an older answer given on that card,
never one given on the call the card went to: that one counts there). A closed call reads as at its close.
The pair is on record even when nobody had answered or looked: the leader calls `settle()` within half a second of a
change to the CAD, on a thread of its own, so no CAD write waits for it.

**Duty.** An `until` may be at most 7 days after the tap. With no `until` it ends 24 h after the tap that set it (decided 2026-12-24), so a forgotten one does not stay on the list.

**Where (`place`).** Duty can say which of our firehouses, or none. `GET /api/v1/duty` lists them as `places` from
`data/firehouses.json`, as the maps load it, in the file's order; each has an `id` of its own in the file, which stays
when a name is reworded (an entry without one is not offered). The app suggests the nearest from the phone's location
**on the phone: the position is never sent**. This is not "in the area" (10.4). A change of place alone is an ordinary
change (`seq`, `age_s`) that keeps `since` and `until`. An id the hub does not know is taken as no place, so the duty is
never lost to it. A firehouse later taken off the list keeps the name it had on the duty. The place is kept in the
history as long as the duty is.

**Automatic duty (#1275, asked by the admin 2026-12-25).** This **replaces** two earlier rules: that duty is set only by
the person's tap, and (10.4) that the phone says only in or out. A phone whose owner has turned on in-the-area sharing
also says which firehouse it is at (`at` on `PUT /api/v1/me/area`), and the hub sets duty from that. It needs both the
`area` and `responders` flags. It is never sent by `PUT /api/v1/me/duty`, which stays the person's own hand.

The app gets seconds when it is woken, so the hub does the waiting, from the time the phone says a stay or an absence
began (`now - for_s`).

| What | Rule |
|---|---|
| Going on | 2 minutes after arriving (5 until the admin found that too long at a firehouse), still at it. `since` is the arrival; `place` the firehouse; `until` 12 h after the phone's last word that it is there (below) |
| A short visit | left less than 2 minutes after arriving: the duty ends at once, or never starts |
| Leaving | the duty ends 30 minutes after leaving (`until` says so at once); back inside that, it carries on |
| A department call | while a call of ours is open during those 30 minutes, they count from its close; never more than 4 h after leaving |
| Another firehouse | after 2 minutes there, the place changes; `since` stays; `until` follows the phone's last word there |
| Silence | it ends 12 h after the phone's last word that it is there; while the phone goes on saying so it stays, past 24 h too; a word after that puts them on again |
| A duty by hand runs out | still at a firehouse by the phone's word: automatic duty takes over then, with no 2 minutes to wait if they were there when it ran out |
| Paused or off | turning sharing off or pausing it ends an automatic duty at once. So does revoking the phone or deactivating the person |

**By hand wins.** A duty set through `PUT /api/v1/me/duty` (on or off, a changed place or end) is by hand, and arriving
or leaving never changes it, nor does silence: it keeps its own end. After "off" a stay starts automatic duty only if it
**began after** the tap. So "off" tapped at the firehouse holds until they have left and come back, and a late or
repeated report cannot undo it. An "on" that has **run out** holds nothing back (#1602): while the phone still says they
are at a firehouse, however the stay began, automatic duty takes over at that moment (the hub looks every 10 s). (The
phone counts an absence under 10 minutes as the same stay, so a wandering fix at the edge is not "leaving and coming
back".)

**How a duty by location ends** (the duty is the person's on the list, and the rig's in 10.6):

- **Leaving:** 30 minutes after, later while a department call is open (the table).
- **Silence:** 12 h after the phone last said it is at that firehouse.
- **Paused or off:** at once.
- **"Off duty" by hand:** at once, and off until they have left and come back.

**Two limits after silence (#1602).** A silent phone reads the same as a person still there, so each has its own constant
in `sizeup/responders.py`: how long they **count** for a manned rig (`DUTY_COUNTS_S`) and how long they are **shown** on
duty (`DUTY_SHOWN_S`), the first at most the second. Both are 12 h until the admin decides. "The phone's last word" is
when it found what its newest report with `at` says; a report without `at` does not move it. Others are never told it.

**What makes a phone that stays put say anything** (read from the app's code, 2026-12-28; not tried on a phone):

- The app coming to the front while signed in: it takes a look and sends, with a new `seq`. The look renews the finding
  only if iOS gives a fix within 50 m that is clear about the firehouse.
- iOS saying it is in or out of one of the watched circles. That happens at a crossing; nothing promises it while the
  phone stays put.
- With sizeup-ios #122, also a time iOS runs the app anyway: an alert's background wake (`content-available`), a
  background app refresh (asked for about hourly while automatic duty is on), a wake to send something waiting, an
  alert's answer button, a cold launch by a Shortcut, location updates while sharing for a rig. At most once an hour,
  and only from a fresh position within 50 m that by itself settles what is sent. An app without #122 sends from these
  only what had not got through, so it confirms nothing.
- None of it is promised. After a force-quit, or with Background App Refresh off, there is no wake; iOS may delay or
  drop any of them; a refresh may come hours later or never. Whether iOS gives a position in a background wake is not
  verified on a real phone.

So a quiet night can mean no word for more than 12 h from somebody still there, who then drops off. The hub sends no
silent push today. One would be the only way to ask a still phone to speak (hub work, not built; iOS allows a few an
hour at most).

**Two firehouses close together.** The phone decides which it sends: the one a fix clearly picks; else the person's home
firehouse (#1273, [§10.5](#105-profiles-and-titles-1273): their company's `home`) if it is one of them; else none, and no automatic duty. A stay already counted is kept while it could
still be that one.

**The phone's checks (#1680).** `PUT /api/v1/me/area/checks` takes what the app's checks found, several at once (when,
what woke it, which firehouse or in the area or outside or not known, what came of telling the hub, the app's version,
what location or background refresh it lacks, a pause or resume). Never a position. Sent while sharing is on or paused,
from the phone that reports; at most 20 a request. Kept 7 days, at most 500 a person, in their own table in
`hub.sqlite`, and deleted at once when sharing is turned off, the phone signs out or is revoked, or the person is
deactivated (their phones are revoked). The hourly sweep takes the old ones; with `area` and `responders` both off the hub
runs nothing for them, so they can't be read or added to and go at the next start with either on. Only a known
firehouse's id and a version are stored, nothing that could hold a position. App admins read them
(`GET /api/cad/area/checks?person=<id>`), in their activity. It decides nothing: no duty, area or manning reads it. A
phone that gets no signal, 429 or 503 keeps the batch and sends it at a later wake (never a retry loop); one that gets
400, 404 or 409 drops it.

**Kept (changed 2026-12-26).** An automatic duty, like a waiting arrival and the firehouse kept beside a duty by hand
that says none (10.6), is only in the area's overwritten object
(10.4), as it is now. Nothing of it is in `hub.sqlite`: apart from the phone's checks above (7 days, for admins), there is no history of when
anyone came or went. Duty set by
hand is kept 1 year as before. **What others see** of an automatic duty: that the person is on duty and where, with
`until` null; when it ends is told to that person only (`mine`).

**Live updates (#561).** Two change kinds, both visible to every signed-in person: `responders`
(id: the incident's) and `duty` (id: `roster`). The entry's `rev` hashes what everyone sees (the items), the duty entry's with a key the hub keeps only in memory, so that the rev, which is logged, can't be worked back to who is listed; the GET's `rev`
and `ETag` also cover `mine` (never `server_time`), so as with an incident's detail the app takes an entry as "refetch"
and does not compare the two. Expiry changes a list without a write, so the recorder also checks on a timer. A client
ignores a kind it does not know.

**Answers an automation sends (#1334).** The app can be told by an automation (Shortcuts) to answer a call.
Behind `auto_answers`, off by default, which needs `responders`. The rule (decided 2026-12-25): **an automation never
overrides an answer given by hand.** The app also offers it only for an open call from the last 30 minutes.

The hub refuses an `auto` answer with 409 `auto_not_allowed`, changing nothing, when the call it counts on now (after a
merge: the one the card went into) is a notice, is not ours (as the phones' alerts have it: the county feed's, a page's
or an emergency) or was opened more than 30 minutes ago. The age does not stop an automatic `arrived` from a person
whose automatic answer already says they are coming. A retry of one already taken is answered as before; answers by
hand and `withdrawn` are never refused for this. Choosing between two open calls, or asking, is the app's.

Known limit: on two joined cards with a hand answer on the other one, Undo is answered `superseded` and takes nothing
back, so the automatic answer shows again on its card if the two are parted.

`PUT /api/v1/me/incidents/{id}/response` takes `auto: true`, and the status `withdrawn`. The hub decides, over all the
cards of one call, as they are read together:

| Write | The person's answer now | Result |
|---|---|---|
| `auto` | none, or automatic | ordered as any other write (`seq`, the tap) |
| `auto` | given by hand, even one since expired; or withdrawn | `superseded` |
| by hand | automatic | `applied`, even if tapped earlier or sent with a lower `seq` |
| `withdrawn` | none, or automatic, expired too | `applied`: `current` is null |
| `withdrawn` | given by hand | `superseded` |

- **By hand** is every write without `auto: true`, so those of older apps too.
- **Withdrawn** is not "not coming": the person is not listed or counted, as before they answered. No automatic answer
  for that call applies afterwards, whenever it was tapped; an answer by hand does. It is taken when the automatic
  answer has not arrived yet, so an Undo is never lost to the order two sends arrive in. It is never 422 and never
  refused for a low `seq`; a call that has closed is 409 `call_closed` as for any new answer.
- **Two cards that become one call:** an answer by hand on either is the one shown, however late the automatic one on
  the other was tapped. A withdrawal on either holds for both.
- **Who knows it was automatic:** the person only (`mine.auto`, `current.auto`), as for automatic duty. To others it is
  an answer.
- **Off:** `auto: true` and `withdrawn` are 400 `bad_request`, so nothing automatic is ever stored as given by hand.
  `auto` is left out of answers. What was stored keeps its rules: a withdrawn answer stays gone.
- **Going back a version** is safe in any order for what is stored: a withdrawal is kept apart from the answers, and the automatic rows it
  takes back stop counting, so an older hub shows nothing for that person. (An older hub would fail on a status it does
  not know, so `withdrawn` is never stored as one.) An automatic answer that was not withdrawn reads there as an
  ordinary one.
  A write with `auto` sent **to** an older hub is taken there as given by hand (it does not know the field), and
  `withdrawn` is refused.

**Later, not designed:** schedules (fields on `DutyEntry`), messages (their own
resource), pushes for these, and showing them on the web console.

### 10.4 In the area (D5, decided 2026-12-24)

The list keeps itself up to date: the phone watches the circles the hub lists in `regions` (iOS region monitoring,
which needs "Always" and precise location) and tells the hub only **in** or **out**, and since #1275 which firehouse it
is at. No position is sent, and a body with any other field is refused.

**What replaced what (2026-12-25).** It was one circle and in or out only. Now `regions` has a circle for each
firehouse (10.3, automatic duty) and one or more for the area, and the report may carry `at` and `for_s`. `boundary`
stays, for a client built before this.

| Endpoint | What |
|---|---|
| `GET /api/v1/area` | who is in the area, my own sharing, the boundary, the regions to watch |
| `PUT /api/v1/me/area/sharing` | on (opt in or resume), paused, off |
| `PUT /api/v1/me/area` | in or out, and optionally which firehouse, from the phone |

- **Opt-in.** Off until the person turns it on, and that one yes covers automatic duty
  (10.3) too: the app says so before asking. Only the sharing route turns it on, so a late or repeated report cannot.
  Paused and off forget in or out at once, from any of their phones.
- **Regions.** At most 20, iOS's limit for one app. `kind` `firehouse` has the firehouse's id; `area` circles may be
  several, and the phone is in the area when it is in any of them or at a firehouse. Radius is the hub's to set (start at
  150 m for a firehouse). With no area circle set, only the firehouses are watched.
- **Confirming.** A phone with a newer finding sends it with a new `seq`, also when nothing changed.
- **One phone reports:** the one that last turned it on. Otherwise a tablet left at home would keep saying "in" while
  its owner is away. Another phone's report is a 409 `other_device`. Revoking that device turns sharing off. A new
  phone taking over the sharing ends an automatic duty until that phone reports a stay itself.
- **Age and expiry.** A value expires 12 h after it was found. The phone confirms it when it can run, which iOS does
  not promise (10.3, "What makes a phone that stays put say anything"), so a working phone that stays put can still
  expire. A phone that is dead or has no signal keeps its last value, with its age, until then.
- **Offline.** Only the newest report is queued. A pause or off made offline reaches the hub late: the app says it is
  not sent, and the others may still see the old value until it arrives or expires.
- **What can be relied on.** iOS wakes the app for a region, usually within minutes, with no promise. Do not rely on it
  after a force-quit, or after a restart until the phone is unlocked and the app has run. Not verified on a phone.
- **What others see:** only who is in. Out, paused, off and expired are the same: not listed. When a person was found
  there (`reported_at`, `expires_at`) is told to that person only.
- **Kept:** the current value only (in or out, the firehouse and since when), overwritten. No audit row, no change-log entry, and the value is never in
  `hub.sqlite`, whose replicas keep earlier versions. So that a deploy does not empty the list, it is one S3 object
  overwritten in place, in a bucket with versioning off (the handler's PR must check it). The choice to
  share, and which phone, are in `hub.sqlite`. Nothing is logged but the route.
- **What this does not hide:** access logs, the hub's and Cloudflare's, show that a phone called the route and when,
  which can hint at a crossing. They do not show in or out.
- **Live updates:** a stream event `area` with no data and no `id`, never in the change log. The app refetches, and also
  refetches when it comes to the foreground. It drops a row at its `expires_at` by itself.
- **Switch:** its own feature flag, `area`, apart from `responders`.
- **Area circles.** The hub works them out: it takes the smallest municipal boundary (else fire district) around the
  first firehouse of its list and covers it with what is left of the 20 after the firehouses, each circle reaching at
  most about 80 m past the edge. With no such layer only the firehouses are watched. `boundary` is null.
- **Storage setup.** `SIZEUP_AREA_BUCKET` names the bucket (versioning never enabled; the hub asks before first use and
  refuses one that keeps versions), object `area/current.json`; the task needs get and put on it,
  `s3:GetBucketVersioning`, and `s3:ListBucket` (else an object not there yet answers 403, not 404). Without the bucket
  the three routes answer 503.

---

### 10.5 Profiles and titles (#1273)

Everyone who signs in has a profile: the person in Settings > Users, with four more things.

- **Company** (or rig), from a list the admins keep. The person picks their own; an admin can set or correct it. A
  company has a home firehouse from duty's list (10.3, `DutySite`, same ids): that is the person's normal location.
  Choosing a company puts nobody on duty. Automatic duty (10.3, #1275) uses the home firehouse only to choose between
  two that are close together; the app reads it from `GET /api/v1/me/profile` (the `home` of the company whose id is
  `person.company.id`). No company, no home, or `profiles` off: as with no home firehouse.
- **Rank**, at most one (Chief, Assistant Chief, Captain, Lieutenant to start with).
- **Qualifications**, any number (ECC, LCC, RCC to start with: engine, ladder and rescue company chauffeur).
- **App role**, one, from a list the admins keep: Firefighter (the default: everyone's until an admin says otherwise),
  Chauffeur and Officer to start with. Admins add, rename, reorder and remove them; the default stays, and removing
  another puts its people on the default. An id stays when a role is renamed.

**Two roles, apart.** `role` is website access (platform admin, app admin, dispatcher, viewer), unchanged. `app_role`
is what someone is in the app, so that a member who also dispatches can be an officer, and more members can be added
without handing out website roles. What a role may do is in the server's code, never in the list: a role gets nothing by
its name or by being new. Every active member does in the app what is already decided: read calls, set their
own status and duty. Chauffeur may do the same as firefighter for now, and so may officer, until it is decided what an
officer may mark on a call. The server checks an app role in one place (`sizeup/rbac.py`, `app_allows`), deny by
default. "Can send incoming page" stays its own permission.

Only admins set ranks, qualifications and app roles, and edit the lists (ranks and qualifications: short form and full
name). Each qualification says whether it counts as a driver (ECC, LCC and RCC do to start with).
**A title gives no permission.** A rank or a qualification may name the app role to suggest with it (to start with:
a chauffeur qualification, Chauffeur; Lieutenant and up, Officer); the website suggests it when an admin gives the
title, and only the admin changes the role.

| Endpoint | What |
|---|---|
| `GET /api/v1/me/profile` | my company, rank and qualifications, and the companies to choose from |
| `PUT /api/v1/me/profile` | my company, or none |

`GET /api/v1/me` also says `app_role` (the role's id, an open string) and `app_role_name` (what to show). A client
treats an id it does not know as a role with no powers beyond a member's, and shows the name.

**Primary unit (#1438).** The unit shown with a person's name. An admin gives each company its rigs in order in
Settings > Users: the first, then the one used while the first is out of service, and so on (our own units on the boards,
not chiefs' cars or placeholders; empty until filled in; two companies may share one). A person's unit is the first of
these that gives one:

1. a chief officer's car: one set for them, else the car their phone is tied to (6.1);
2. their company's rig: the first on its list that is not out of service (an unmanned one is not: its members are the
   ones who would man it), the first on the list if all are;
3. one set for them (any of our units);
4. any other unit their phone is tied to.

It is worked out at each read, so a rig going in or out of service changes it with nothing written for the person.
The app's cached `/api/v1/area` list and `/me/profile` keep the old unit after a rig changes status until the next change.
One chief's car is set for one active person: setting it for a second is refused with the first one's name; a tie to it
doesn't block.
`Person` and `MyProfile` carry it as `primary_unit` (the board code), left out when there is none; the person cannot
write it, and older apps ignore it. A client shows name, unit, rank, qualifications ("Casey E99 LT ECC"), and a chief
officer's unit as name and number only. #1441 (which rigs are manned) will use it. It gives no permission, location,
recommendation or status. A unit retired or off the boards is passed over, and is
used again if restored; a deleted one is taken off every company and everyone.

**Feature `profiles`,** with `auth`, the `read` role. Wherever a person is listed (`Person`), `company`, `rank` and
`quals` are added, each left out when there is nothing to say. The app shows the short forms beside the name. A call's
`ResponseList` also gets `qual_counts`: of those coming, how many have each qualification, and how many of them are
going to the station. Older apps ignore all of it. With no company and no title, everything is as before.

**Driver lists (#1393). Behind the `driver_lists` feature, off by default,** which needs `rig_choice`. An admin gives a
person the rigs they drive, in Settings > Users beside the qualifications: any number of the department's own units of
any kind, utility and marine too; never a placeholder, another agency's unit or a chief's car (that is 6.1's tie).

- **What it does:** after "to the station" that person is offered only the units on their list that can be taken then
  (`rig_choice.rigs`, `from_list`). Having a list is enough to be asked, without a rank or a driving qualification.
- **Only the list makes a driver** (#1678). No company, rank, qualification (ECC, LCC, RCC are titles shown with the
  name), tie or unit shown with them does. A chief's own car is apart. `driverlists.drives()` says it, for manned rigs
  and crew. Who is offered a rig is a separate question, answered as the table below.
- **No list** (the start, for everyone): see the table below.
- **It puts nobody in a rig.** Which one they are in still comes from their pick and the firehouse rule.
- **Beside the tie (6.1).** The tie stays what it is, "this person's phone is that rig's", one person a unit; a list is
  who may be offered what, and many people can have the same rig. No tie is turned into a list. A tied person with a
  list is offered the list and the tied unit.
- **A unit removed or renamed.** A list holds board codes. A retired unit, or one that is no longer of the kinds above,
  is not offered and stays on the list, marked in Settings, so restoring it restores it. A deleted one is taken off
  every list. A new code is a new unit: an admin adds it. A list with nothing left to offer offers nothing and is not
  "no list"; Settings says so.
- **Who sets it:** admins, with the other titles' rules, audited under Users. It goes to no one else: the app sees only
  what it is offered; [`manning`](#106-which-rigs-are-manned-1441) does show who is on duty for a rig, so that much of a list
  is seen there. A deactivated person's list is kept with their profile.
- An answer naming a rig not on the list is taken and the rig left out, as for an unknown id; one picked before the list
  changed stands.

**The list decides (#1475).** With `driver_lists`, the rigs a person can be in are the same everywhere one is offered or
accepted: the rig choice, "to the station", "Responding with the rig" (#1401) and "In E99?". Several people can be on
one rig's list. A pick made before a list or a qualification changed stands.

| The person | Offered | Counts as driving |
|---|---|---|
| has a list | the list and the unit they are tied to | the list |
| no list, a rank or a driving qualification | every unit, as today | none |
| no list, neither | not asked (as today) | none |

Only a list narrows the choice. Without one, a rank or a title changes nothing in what is offered; a pick outside a
person's list is taken only as below, and alone never makes a rig manned.

- **A pick sent again** (a new ETA) keeps the rig of the standing answer on that call, whatever the list says by then.
  A rig no longer on the list is kept only while the standing answer still has it: "To station" said again without a rig
  drops it, and it can't then be picked again.
- **Order.** Dispatched to the call first, spares last, and between them a listed person's company rigs first.
- **A pick by someone who does not drive the rig** never says it is manned ([10.6](#106-which-rigs-are-manned-1441)):
  they are counted as crew.
- **A chief's own car** is as before: one set for them or tied, never on a list.
- **The unit shown with their name is not narrowed.** It says where a person belongs: a chief's own car first, else
  their company's rig (the backup while it is out of service), as above, whatever their list says. Nothing takes it
  for them when it is not on their list: after "to the station" or "with the rig" they are offered their list, their
  company's rigs in it first, in the company's order (after those dispatched to the call; spares last).
- **The tie** (6.1) stays. In what is offered it counts as one more rig on the list; it makes nobody its driver,
  except of a chief's own car.

The web console's On duty and Responding lists show the same (`GET /api/cad/responders`, #1342): the short forms after
the name, rank first, the full names and the company on hover. The wall board has neither list.

### 10.6 Which rigs are manned (#1441)

The Units list, in the app and on the website, says which rigs have somebody at the firehouse for them and which could.
**It only informs.** Feature `manning`, off by default.

**Never read by** recommendations and run cards, dispatch, paging, alarms or pushes, any automation (the automatic
mode and release, automatic answers, a chief's car, the rig choice and what it offers), any status write, or the full
department rule. A test holds that, over what imports it and what reads what it keeps.

**The object.** `Unit.manning`: `{state, by, coming, area, crew, crew_coming}`. `state` is an open string: `manned`
("Manned"), `coming` ("Driver coming"), `could_be` ("Could be manned") or `crew_coming` ("1 coming, no driver yet").
Where several apply to a rig, the first in this order wins, and only its people are named. No object means nothing is
known, never "unmanned": people may just not have said.

**Which units.** The department's apparatus on the boards (what driver lists take) and a chief's car that is tied to
somebody or that somebody counts for. Never a placeholder, another agency's or mutual aid unit. A rig has it only
while it **has not left**: in quarters, free, or dispatched and not yet out (acknowledged too, and assigned by the
full department rule too), and also while it is **unmanned**: its members on duty are exactly those who would man it,
and this is where who is there for it shows. It never changes the status. From Responding on it shows its status only,
as in every other status and out of service. A rig somebody is in (`in_rig`, or "Responding with the rig", #1401) has
left with them, whatever its status says yet. A **returning** one has none until it is back: in a free status other
than the in-quarters one, cleared less than an hour before (as long as
[6.1](#61-rig-location-from-a-phone-1285) follows a way back) off a call it went on (an en route or on location time, or
staging, out at or cancelled en route; the app's own word stamps none), one dispatched again meanwhile included. It is
back sooner once it has been in quarters since that clear: not by the status that comes with the clear or the call's
close, by the app's own word, or one that a later status puts it out again from.

**The unit a person counts for** (it makes nobody its driver, #1678) comes from one function, `profiles.primary_units()` (#1438), the
backup included: a chief officer's own car; else the first rig of their company that is not out of service or retired
(all out: the first); else the one set for them; else the one their phone is tied to. An unmanned rig stays its
members' unit. The function here takes its answer and works nothing out itself. With profiles off only the tie counts.

**Who drives a rig:** it is on their driver list (#1393), and nothing else says so (#1678): no company, rank,
qualification, tie or set unit. A chief's own car is apart: the chief it is set for or tied to drives it. Without
`driver_lists` there are no lists, so only chiefs' cars have a driver. The unit a person counts for only says which of
their rigs is first. **One person mans one rig.**

| The person | The rig they count for | Other rigs they drive |
|---|---|---|
| on duty at a firehouse, any of ours | `manned`, if they drive it | `could_be` |
| on duty at no firehouse, in the area (10.4) | `manned`, if they drive it | `could_be` |
| a duty by location silent longer than it counts (10.3), in the area | `could_be` | `could_be` |
| on duty at no firehouse, not known to be in the area | `could_be` | `could_be` |
| in the area, not on duty | `could_be` | `could_be` |
| a chief on duty (their car), wherever or nowhere | `manned` | `could_be` |
| a chief only in the area (their own car) | `manned`, with no `by` and no `area` | `could_be` |
| on a call, or their rig has left | nothing | nothing |

**On duty and near** (decided 2026-12-27): the driver of a primary unit mans it from any of our firehouses, not only the
rig's own, and from no firehouse ("Not at a firehouse") while the area (10.4) has them in. Only their phone says that:
with sharing off or paused, gone quiet, or the `area` flag off, such a duty is `could_be`. An automatic duty is always at
a firehouse, and stands there for its 30 minutes after leaving, so it mans the rig that long.

**Location counts as a tap does (#1602).** An automatic duty, from the moment it begins, mans what a duty tapped at that
firehouse would. So does a phone at a firehouse beside a duty by hand that says **no firehouse**: the list keeps what the
person said, and here they are at the firehouse (for `crew`, the only rig on their list there, and a station answer), by
the same times as an automatic duty (2 minutes there, 30 after leaving, the call hold, the limit after silence). When
they tapped plays no part: a new tap that still says no firehouse keeps it, and one that names a firehouse, or "off", ends
it. A duty by hand that names a firehouse stands as said. A duty by location silent for
longer than `DUTY_COUNTS_S` counts as no duty here, though it may still be listed: they are then like anyone in the area.

**A chief's own car is `manned` whenever its chief is in the area** (10.4), on duty or not, and also while they are on
their way to the station for it (decided 2026-12-27). It then has no `area`, and no `by` unless somebody mans it in
another way too: the area gives no names. What takes them off the car stays as below: "Not in the rig", an answer to
the scene, being in a rig, a pick of another rig, the rig their phone is tied to having left, and the car itself being
on a call, returning or out of service. It is only their own car (the unit they count for): a car they merely drive,
and every rig, goes by the table.

**An answer to an open call counts too,** as the call's list shows it (the latest one, where there are several; "not
coming" never takes the place of an answer to another call):

| The answer | Counts for | State until there | Once there |
|---|---|---|---|
| to the station with a rig picked | that rig only, no longer their company's or any other | `coming` | `manned` |
| to the station at a firehouse, no rig picked | the unit they count for, if it is kept at that firehouse (the rig's own or their company's home) and they drive it; nothing else there | nothing of the answer's own: they are taking no rig | `manned` |
| to the scene | nothing: they are on a call | | |

- **There:** they said they arrived, their phone was seen at the firehouse (6.2's finding, which a chief's car already
  goes by), or they are on duty at that firehouse (the one answered for; else where the rig is kept or, for the unit
  they count for, their company's home). Then `manned`.
- **A pick wins** over duty and the primary unit while that call is open. An answer with no rig changes nothing duty
  already says: on duty at the rig's firehouse stays `manned`.
- **`coming` ends with nobody there** when they cancel ("not coming", withdrawn) or change to "to the scene", when the
  call closes, or when the answer itself runs out, as answers do (2 h after the later of the tap and the ETA). Then
  the rig is back to what duty says. "Not in the rig" (6.1 or 6.2) cancels the pick, and whoever said it does not
  count for that unit in any way until their next answer or change of duty (an automatic one's too, but not its taking
  over from a duty by hand that ran out, which no person did; an answer an automation sent does not count), or until they say "I'm in the rig".
  **Said while the rig was on a call, it is about that run:** it is over once the rig is off that call (closed, cleared
  or moved to another), however long ago, and they say it again if it should hold for the next. The way back is as
  ever: the rig mans nothing until it is back. Said while the rig was on no call, only the above ends it. A rig that has left takes its people whatever
  they said. A station answer is left out a day after the tap; "to the scene" stands as long as the call is open.
  Location that stops arriving ends nothing by itself: that person is then like one who never shared it.
- **Without location** (never shared, refused, or gone quiet) `coming` becomes `manned` only by their own "arrived" or
  by duty at that firehouse. **Never by time:** an ETA passing changes nothing. "Arrived" that follows neither "to the
  station" nor a firehouse counts for nothing until they say more: they may be at the scene.
- **A pick by someone who does not drive that rig** (an officer) still counts for that rig, and for nothing else
  meanwhile, but never as a driver: while they are on their way they are in `crew_coming`, a number beside whatever
  state the rig has, and where nothing else is known about it the state is `crew_coming`. Never "Driver coming". There
  (as above) they leave that number, and are in none unless on duty, when `crew` counts them as anyone; a rig with
  nothing else known then has no object again.
- **A rig they count for and do not drive** (the company's rig is out of service and its backup is not on their list):
  they man none, and the rigs they do drive are `could_be`.
- **No unit to count for:** on duty at a firehouse where exactly one rig on their list is kept (not counting one out
  of service), that rig is `manned`; with several there, all are `could_be`.
- **One backup for several companies** (one spare is every engine company's): with the first rigs of Example Engine
  Co. 1 and 2 both out of service, both count E98. It has one object, with the drivers of both, each at E98's own
  firehouse or at their own company's home. E98's firehouse on record need not be either company's. Still one person,
  one rig.
- **Two drivers for one rig:** one object, both in `by`. A rig is `manned` if anyone mans it; `by` then names only
  those.
- **On a call, or left:** they answered an open call as going to the scene; or they are in a rig; or their chief's
  car, their picked rig, or with no pick the unit they count for, has left (above). Also when the rig their phone is
  tied to has left. With no unit to count for, when the only rig on their list at the firehouse they are on duty at
  has left, they count for none elsewhere. None of these is anybody's `crew`. A rig only dispatched has not left.
- **`crew`:** of a `manned` rig, others on duty at its own firehouse, wherever its driver is. Else others on duty at
  the firehouses where those in `by` are (with nobody in `by`, at the rig's own), and so for a manned rig with no
  firehouse on record. Somebody whose answer put them at a firehouse is there, wherever their duty says. None on a chief's car. **`area`:**
  those who drive it, in the area (10.4) and not on duty. Somebody shown as coming is in neither `area` nor
  `could_be`, and nor is somebody an answer has put at a firehouse in `area`.

**Names.** Everyone signed in already sees who is coming to a call, with the time and ETA, and who is on duty, so those
names stand here too.

**One pure function** decides it for every rig at once: `manning(units, people, duty, area, answers, now)` to `{unit:
Manning}`, where `people` carries each person's counted unit, the rigs they drive and their company's home. `GET
/api/v1/units`, the snapshot and the website all take its result.

**Cost.** Worked out on the responders' thread when something it reads has changed (units and calls, duty, answers,
what 6.2 has found of a picked rig's phone, the area, people and company rigs) or the next duty, limit on a duty by
location, area value or returning hour runs out: at once on the first change, then at most once a second. The number of reads does not grow
with the number of units (it does with open calls and the people who answered them), and every `GET` answers from
memory.

**How it changes.** An answer, an arrival and a call closing change it as duty does. A stream event `manning`, with no
data and no `id`, **never in the change log** (as `area`: a log of it would be a history of who came and went). It is
sent only when the result differs. The first change goes out at once; what follows within 10 s of a sent event is held
back and sent as one at the end of those 10 s. An app showing Units refetches `GET /api/v1/units` with `If-None-Match`
at once. One that is not showing them waits a random 0 to 5 s, or refetches when it next shows them; and every app on
coming to the foreground. `Unit.rev` does not cover `manning`, so no `unit` change is logged and apps without it are
not woken; the list's `ETag` and the snapshot's `rev` do. Duty that runs out, or an area left or expired, takes it off
by the hub's timer, with no action. An app with no live stream hides `manning` from a list fetched more than 5 minutes
ago. Duty is read as the duty list has it, so an automatic one still counts for the time it stays listed after the
person leaves (10.3): taking it off sooner would tell when they left. While the area can't be read the rest is worked
out without it; when nothing can be worked out for 30 s, no unit has `manning` and the event says so.

**How many requests.** An event costs each phone with a live stream at most one `GET` of the units (more only if the
list runs to more pages), so with 60 phones at most 60, those showing Units all at once and each answered from memory
(a 304 where nothing differs). A burst of changes is two events, so at most 120; changes that never stop are one event
every 10 s, at most 360 a minute. A phone with no live stream adds none.

**Who is in the area, on the website (#1602).** With `area` on, `GET /api/cad/responders` also has `area`: the people in
the area (10.4) who are not on duty, in the order of `GET /api/v1/area`, each by the fields that name a person on its
duty list (`name`, `callsign`, and with profiles on `company`, `rank`, `quals`, `primary_unit`) and nothing else: no
time, firehouse or position. Without the flag there is no `area` key. Its `ETag` moves as the area does.

**Who sees it:** whoever sees the units and the duty list today, which is everyone signed in. The website has it as
`manning` (unit id to the same object, names as that list shows them) in `GET /api/cad/responders`, where its duty list
comes from, so the board's own state and its speed are untouched. The wall board has no duty list and shows none.
The website draws it in the Units column beside the unit's status: a mark (filled: manned; half: driver coming; ring:
could be manned; square: crew coming) and the words, in the room the company's name gives up (on the Incident view's
tiles, the room before the timer). "Could be manned" and "Crew coming" are the mark alone where they don't fit. A click
shows who.

**The area is a number only,** also when it is 1. A rig with one driver and `area: 1` says that this person is in the
area. The app's area list already names everyone who is in to every signed-in member (10.4), so that much is not new
there; what can be read from the two together is that they drive the rig. The website lists the same names (above).
Accepted so that a lone driver nearby still shows. A chief's car is
one person's: `manned` with no `by` says, on the website too, that its chief is near or there. Accepted (2026-12-27). The same goes for a rig
`manned` by somebody on duty at no firehouse: with their name in `by`, it says they are in the area.

**Flags.** `manning` needs `responders` (duty): the hub refuses to start without it. It reads, when they are on:

| Flag | When off |
|---|---|
| `profiles` | no company or primary unit: a driver list and the unit counted for still do, and `by` has no titles |
| `driver_lists` | no lists: only a chief's own car has a driver |
| `area` | nobody counts as in the area; no `area` number |
| `rig_choice` | no rig is picked: answers count only by the no-rig row |
| `response_location` | no phone is seen at a firehouse and nobody is `in_rig`: only "arrived" or duty makes a comer `manned` |

With `manning` off no unit has the field and no `manning` event is sent.

---

## 11. Decisions

Tracked as a checklist in #556.

- **D1** Auth model: **decided, live since 2026-12-25.** (B): a person signs in through Access once, and the hub issues
  per-device tokens. The app's paths have their own Access application whose only policy is the app's service token
  (Service Auth); no Bypass, so only authenticated requests arrive ([§3.3](#33-auth-for-the-native-app)). (A) and (C) are
  not used. Still open: an identity provider in Access instead of email PIN.
- **D2** Push provider: SNS (recommended, no new hub dependencies) or direct APNs/FCM (new dependencies
  `h2`/`cryptography`).
- **D3** Does sizeup push **dispatches** to members' phones (a new responsibility next to the department's official
  paging and the third-party app), or only alerts, intel and status as today? If dispatches: the department's sign-off,
  and the critical-alert entitlement becomes essential.
- **D4** Responder status and location: build it in the app, or integrate a vendor (#43)? **Decided 2026-12-24: status is
  built in the app.**
- **D5** Location privacy: opt-in, response-only, retention (suggested: positions purged at clear, status kept with the
  incident). **Decided 2026-12-24:** no position from a member's phone at all. "In the area" is opt-in in or out only,
  expires after 12 h, keeps the current value in one overwritten S3 object and no history
  ([§10.4](#104-in-the-area-d5-decided-2026-12-24)). Status answers and duty are kept 1 year. **Since 2026-12-25** the
  phone also says which firehouse it is at, and duty follows from it (§10.3, automatic duty).
- **D6** Who may enroll a device: everyone with a sign-in, or per role? Devices per person (suggested limit: 3)?
- **D7** Offline caching of pre-plans and site documents on phones (useful at a scene; a lost-device exposure).
  Suggested: off by default, admins decide per document kind.
- **D8** Staging environment: approve about $11-21 a month.
- **D9** CPU headroom: the DVR in its own task, or 1 vCPU (+$15 a month), after re-measuring.
- **D10** The app repo private (recommended), and the distribution path (TestFlight / Play testing, then a public or a
  private listing).
- **D11** ffmpeg in the hub image (AAC audio for phones).

## 12. Risks

| Risk | Mitigation |
|---|---|
| A new auth path reaches `CadApi` without a person and is treated as unrestricted (`cad/api.py:697`) | The principal resolver; v1 handlers build a person `Identity` or answer 401; tests for every negative case |
| An app path opened to the internet | Never a Bypass: Access admits only the app's service token, and the hub still refuses any request without a device token, before any body is read; short tokens, reuse detection |
| A lost or stolen phone with a cached session | Revoke in Settings, role re-read per request, Keychain / Keystore, the app's cache wiped on `device_revoked`, no offline documents by default |
| Push content leaks through Apple / Google | References plus a scrubbed title and body only; the no-names rule enforced in the one compose path |
| Critical Alerts entitlement refused | Time-sensitive notifications and guidance to members. Don't promise "breaks through silent mode" until approved |
| Old app versions in the wild | v1 additive only, `min_app`, two releases supported, contract tests + `oasdiff` in CI |
| A loop pushes to every phone | Per-kind caps, a kill switch for every kind (intel's `policy` pattern), the outbound guard on non-production hubs |
| Hub CPU (DVR + streams) | Fix #446, measure with `perf.py`, then DVR out or 1 vCPU. Heartbeats every 15 s, not 1 s pushes |
| Change-log writes add Litestream frames and S3 cost | Batched off the request path, references only, created lazily, positions never logged |
| Real data in the public spec or fixtures | Synthetic examples, a CI denylist from secrets, PRs grepped for exact strings |
| No staging today, so app review hits production | Staging before the first external TestFlight build; the review account only on staging |
| Handoffs mid-stream | 503 + Retry-After already exists. The epoch is new at every hub start, so a reconnect after a handoff is one 409 and a resnapshot (not a silent gap after a restore) |

## Could not verify

- The hub's CPU split today (DVR versus the rest); `perf.py` in production has the answer.
- Exact Fargate, SNS and image-size numbers (list prices from memory).
- SNS passthrough of iOS `interruption-level`, the critical `sound` dictionary and the `AWS.SNS.MOBILE.APNS.*` message
  attributes (PUSH_TYPE, PRIORITY, TTL), and the FCM v1 wrapper's shape in `sizeup/push/content.py` `fcm()` (from memory:
  a wrong key means Android silently receives nothing): all unproven until tried on a real sandbox iOS build and an
  Android device (#563).
- OpenFreeMap's terms for native and offline use; the camera sources' redistribution terms.
- Cloudflare plan features (WAF rate limiting, Access for SaaS); whether Access for SaaS OIDC allows public clients and app-link redirect URIs.
- Whether the department will add an identity provider to Access (today: email PIN).
- Which hub tables already have monotonic change sequences for the shared change log.
- Whether the department can get an Apple organisation account (D-U-N-S) and the Critical Alerts entitlement.

## Sources

Cloudflare, checked 2026-11-15:

- CLI token and the `cf-access-token` header: https://developers.cloudflare.com/cloudflare-one/tutorials/cli/
- Authorization cookie and session durations (24 h default):
  https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/
- Service tokens: https://developers.cloudflare.com/cloudflare-one/identity/service-tokens/
- Access for SaaS, generic OIDC (PKCE, refresh tokens, endpoints):
  https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/saas-apps/generic-oidc-saas/
- The cloudflared token transfer flow: `token/transfer.go` in the cloudflared source (not official documentation).
