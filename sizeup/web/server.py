"""Web server: stdlib HTTP + server-sent events (same approach as shortfinal).

GET  /                         -> /cad (the CAD is the front page)
GET  /monitor                  the wall board: the CAD page read-only, overview only, larger type (static/cad.html;
                               cad.js sees the path). For a second screen and for those not running the console.
GET  /api/scene                station, home view, firehouses (static per run)
GET  /api/state[?since=<id>]   current state (see STATE below); ?since=: only the sections changed since that
                               push (Broadcaster); X-State-Id: the push it is as of
GET  /api/stream[?since=<id>]  SSE: the whole state, then each second only the sections that changed (idle: the
                               clock); each event's id resumes a reconnect (Last-Event-ID); gzip when accepted
GET  /api/audio/<id>.wav       a page or transmission clip
GET  /api/live/<sid>?from=<seq>[&wait=0]  the hub only: a live stream from the key-up (#986, sizeup/cloud/liveaudio.py),
                               NDJSON, chunked, as it comes; behind Access and the same context gate as the clip (403);
                               at most 2 per person and 40 in all (429: the player plays the clip)
POST /api/live/want {id, seq?, sources, priority?}  the hub only: the Listen player's heartbeat, what this listener wants live
                               now (priority: those it holds at Priority, which win at the stream cap); a source this
                               person may not hear is left out and listed in the answer's "refused"
POST /api/incident/<id>/close  removed: 410 (the Paged incident card is gone; a page still makes its CAD event)
POST /api/talkgroup {"source": "p25:<system>:<tg>" | "tg": 307 (the county's), "record": bool?, "main": bool?, "tier": str?,
                     "transcribe": bool?, "alerts": bool?}
     per-talkgroup switches (state "talkgroups"; tier: #409); a bare number another system lists is refused.
     Another system's transcribe / alerts are written as its tier (sizeup/tiers.py from_switches); the county's are refused,
     and so is a tier with them (400: one or the other)
POST /api/talkgroup-group {"group": "County Police", "record": bool?, "main": bool?}  a whole section (the county's)
POST /api/mode {"mode": ...}  one shared dongle: hand it to a channel or trunk-recorder (state "sdr")
POST /api/adsb-receiver {"sdr": serial | "", "confirm": true}  admins: name (or unname) the station's ADS-B dongle
                        (#235; App.set_adsb_receiver; the hub sends it to the station): reserved for its decoder,
                        never one of the radios (state "sdr".adsb). Without "confirm": true it is refused
POST /api/sdr-replace {"missing": serial, "new"?: serial, "action"?: "use" | "not_now" | "drop"}  admins: a gone dongle's
                        jobs (and its place in its antenna group) to a new one that fits, its offer put off, or a gone
                        dongle out of its group (App.replace_sdr, sizeup/radio/replace.py; the hub sends it to the station)
POST /api/antenna-groups {"groups": [{"name", "sdrs": [serial], "jobs": [job, highest priority first]}], "confirm"?: the ask confirmed}  admins: the
                        station's antenna groups, all of them ([]: none) (App.set_antenna_groups, sizeup/radio/groups.py;
                        the hub sends it to the station): a grouped dongle runs only its group's jobs (state "sdr".groups)
POST /api/reception {"action": "start" | "stop" | "note", ...}  admins: a reception test (#410, sizeup/radio/reception.py:
                        one dongle lent to one side of another P25 system; state "reception"); the hub sends it to
                        the station
GET  /api/reception            its state: the running test and the history (admins); the list of captured calls only
                               to a verified, signed-in person (the hub), else just how many are kept (#419)
GET  /api/reception/sample?id=<id>  a call a reception test captured, while it is kept (minutes, then deleted): a
                               signed-in admin only, i.e. from the hub, which fetches it from the station; 403 on the
                               station's own page, all-in-one and a hub without Access
Every POST on the station (and all-in-one; not the hub, behind Cloudflare Access) is refused 403 when a browser says
it came from another site (#307: Sec-Fetch-Site not same-origin / none, else an Origin not this host): it binds
127.0.0.1, but a page open in the station PC's browser could still post. Its own page, and tools with neither header
(tools/airband_ab.py, curl), are unaffected.
GET|POST /auth/v1/..., GET /.well-known/{apple-app-site-association,assetlinks.json}   the app's sign-in
                                (sizeup/api/v1/auth.py, #558)
GET  /api/v1/...                the mobile app's versioned API (sizeup/api/v1, spec in api/openapi/v1/, #557): the hub only
                               (409 on the station), errors always {"error": {"code", "message", "retry_after_s"?}}
PUT|DELETE /api/v1/me/...      the app's push registration, alert choices and test alert (#563, sizeup/push/), how
                               long its alerts took to arrive (alert-times, #1431); its
                               adds to a building's points and documents, an upload read to a file (#1327)
GET  /healthz                   {"ok": true, version, build, role}: cheap, for the container health check
GET  /api/session               {"expires_at": unix s | null, "now": unix s}: when the console's Cloudflare Access sign-in
                               ends (the verified token's exp, nothing else from it; null without Access), for its
                               warning and re-sign-in (static/session.js, #818); never cached
GET  /reauth                    a tiny page (static/reauth.html) the console opens to sign in again through Access: it
                               tells the console (same origin only) and closes; it takes no parameters (no redirect)
GET  /reauth/start              before the sign-in ends: drops the Access cookie (a page of this hub's own, by
                               Sec-Fetch-Site) and -> /reauth, so the edge signs in again; reads no parameters
GET|POST /api/station/...      [cloud] role = "hub" only: the station's ingest and job queue, bearer token
                               (sizeup/cloud/hub.py)
GET  /api/station-mode         not the hub (409 there): forwarding to the hub, its status and where each
                               secret came from, never a secret (sizeup/cloud/stationmode.py)
POST /api/station-mode {"forward": bool?, "hub_url": str?, "operator": str?}  on / off while running
POST /api/station-mode/test {"hub_url": str?}  the hub's /healthz and station path with the token
GET  /cad                      the PCFD dispatch console (static/cad.html); its API is /api/cad/... (sizeup/cad/api.py).
                               Views: Dispatch, Overview, Radio (/cad#radio?unit=&channel=&event=&q=: every transmission
                               with its rig, radio ID, channel and events), Settings (/cad#settings/<section>).
                               Its scripts and stylesheets as one file each when the image built them
                               (static/bundle/, sizeup/web/bundle.py); /cad?bundle=0: the separate files
GET  /comms                    -> /cad#radio?<the same query> (the old communications page)
GET  /api/me/prefs             the signed-in person's own console choices (sizeup/cad/prefs.py, #823): the map layers'
                               sets, the Pre-plan layer; the hub only (404 on the station), never cached
PUT  /api/me/prefs/<ns>        one namespace of them replaced (JSON, at most 16 KB): their own only, viewers too
Caching (#137): /static/... named by version from the pages (?v=, kept a year), else revalidated (ETag, 304);
the layers' data (airport, GIS catalog and layers, roads) ETag + max-age, must-revalidate; text gzipped.
Timing (#284): every answer says how long it took (Server-Timing: app;dur=<ms>, gzip included); the access log too.
GET  /api/cad/roads, /api/cad/cameras, /api/cad/cameras/<id>/image
                               the map's highway layers and camera snapshots, proxied (sizeup/roads.py, #73)
GET  /api/cad/gis, /api/cad/gis/<key>[?bbox=]
                               the county GIS layers' catalog and each layer's GeoJSON (sizeup/gis.py, #91)
GET  /api/cad/roadprojects, /api/cad/roadprojects/near?lat=&lon=&address=&from=&to=
                               road projects & closures on the maps, and those near an event (sizeup/roadprojects.py, #185)
GET  /api/cad/trains, /api/cad/trains/near?lat=&lon=, /api/cad/trains/route?key=, /api/cad/trains/departures?station=
                               Metro-North's trains on the map, and those approaching an event (sizeup/trains.py, #131)
GET  /api/cad/weather[/speech?id=, /radar/frames, /radar/<frame>/<z>/<x>/<y>.png]
                               NWS alerts, conditions, radar tiles, NOAA tides (sizeup/weather.py, #132)
GET  /api/cad/vessels, /api/cad/vessels/near?event=
                               AIS vessels on western Long Island Sound, and those a marine call names or is nearest
                               (sizeup/vessels.py): polled only while the layer is on; ETag (304), never in the state push
GET  /api/cad/aircraft         aircraft near HPN, shortfinal's PCFD-focused picture (sizeup/aircraft.py, #155): polled by
                               the page only while the layer is on; ETag (304), never in the state push
GET  /api/cad/perf             the hub only: where its CPU goes (sizeup/perf.py, #425): by thread group over the last
                               minute, 5 min, 1 h and since the start, memory, threads, open files, the collector,
                               path families, the hourly trend, the clips' lag from their air start by source kind
                               (lag, #986); admins only (ADMIN_READS)
POST /api/cad/perf/profile {"seconds": 30, "hz": 25}  admins: sample every thread's stack for seconds (1-120), weighted
                               by the CPU each used; the answer is the summary and the folded stacks. One at a time
                               (409), a rest after each (429). Over PROFILE_WAIT_S (or "wait": false): 202 at once
GET  /api/cad/perf/profile[?format=folded]  the last profile again (folded: its stacks as text, for a flame graph)
POST /api/cad/health/dismiss {kind}  the hub only, admins: Health's Dismiss on a station event the hub refused (stuck,
                               or an alarm delivered late): the station drops those (Hub.dismiss_rejected), audited
GET  /api/cad/health           the hub only: Settings > Station > Health (sizeup/cloud/health.py, #79, #203): the station's
                               health, its alerts and 24 h of their history; admins only (sizeup/cad/api.py
                               ADMIN_READS), polled by the tab while open, never in the state push
GET  /api/cad/health/copies    the hub only: Settings > Platform > Stations' table while a second station listens: what each
                               heard and missed per channel (sizeup/cloud/compare.py); admins only (ADMIN_READS)
GET  /api/cad/health/carriers  the hub only: the same card's table of which station each channel is taken from, since when
                               and why, the last moves (sizeup/cloud/failover.py); admins only (ADMIN_READS)
GET  /api/cad/adapter-password the hub only: Settings > Station > Adapter's password card (sizeup/cloud/adapterpass.py):
                               its SSM version, when and who saved it, the next save, the adapter's state; admins only
                               (ADMIN_READS); never the value, which the hub can't read
POST /api/cad/adapter-password {"password", "again", "confirm"?}  admins, JSON with X-Sizeup-Action: adapter-password
                               only: one new SSM version (write-only). Refused before the body is read for anyone
                               else; at most one per 5 min; never logged, audited, answered or raised with the value
GET  /api/cad/datasources, POST /api/cad/datasources/<key>/refresh
                               Settings > Data sources (sizeup/datasources.py, #186): every data pull, Refresh now
                               (sizeup/cad/api.py); polled by the panel while open, never in the state push

[cloud] role = "station" (the PC with the dongles; user, 2026-10-13: "the local system doesnt show the cad
bits just things relevant to the sdr station"): the station page instead of the CAD (static/station.html):
GET  /, /station, /monitor     the station page: Radios (receivers, dongles, channels, speech-to-text),
                               Monitor (what this station heard), Settings (the hub link, this install)
GET  /cad, /comms              -> /?from=cad, /#monitor (the page says where the CAD is; its script maps the
                               CAD's old #settings/... and #radio links to its views)
     /api/cad/...              409 {"error": "this is the station: the CAD is on the hub", hub_url}, but for
                               what the station page's Radios uses (STATION_CAD below): Settings > Radios'
                               channel and vocabulary settings, which the station keeps for its own radios
                               (the hub sends its choices with set_channel_prefs). The CAD itself (the
                               store: the radio-ID registry, those settings, the communications log) keeps
                               running inside; only its pages and API are off, and its state push.

Hub with [cloud] access_team + access_aud (sizeup/cloud/access.py): every request but /healthz and
/api/station/... (the station's bearer token) needs a verified Cloudflare Access token from a person
(401 otherwise: defence in depth should the origin ever be reached around Access), and the CAD API
gets who it is (the operator on every write, GET /api/cad/whoami). Every POST is then checked against
that person's role (sizeup/cad/api.py WRITES: the CAD's own in CadApi.post, the rest here before
anything is read): the mode switch and retranscribe are platform admins' ("admin" below means that), a talkgroup's Main
is an app admin's, its record / tier / transcribe / alerts a platform admin's (rbac.talkgroup_need, checked in the handler).
Each verified request also goes to that person's activity (sizeup/cad/activity.py): their sign-in
(once per Access login), when they were last seen, what they did and what they were refused, with
the address (Cf-Connecting-Ip) and browser it came from.

STATE = {
  "time": unix s,
  "radios": [{"label", "mhz", "state", "detail", "open", "quieting_db", ...}],
  "incidents": [Incident.as_dict(), newest first],   # sizeup/incidents.py
  "pages": [Page.as_dict() + {"dispatch": Dispatch.as_dict() | None}, newest first, last 50],
  "loose_traffic": [Traffic.as_dict()],              # traffic with no active incident
  "prealert": {open, items, tapout, ...} | None,     # the phone pre-alert from Tapout (sizeup/prealert.py)
}
"""

from __future__ import annotations

import gzip
import hashlib
import html
import json
import math
import mimetypes
import os
import re
import secrets
import select
import socket
import threading
import time
import zlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qsl, unquote, urlsplit

from sizeup import fence as fence_mod
from sizeup import memdiag
from sizeup import sourcekeys
from sizeup.api.v1 import errors as v1_errors
from sizeup.api.v1.changelog import STREAM_WRITE_S, ChangeLog, Feed, alarm_follow, cad_follow, crew_follow, reads_visible
from sizeup.api.v1.handler import V1
from sizeup.api.v1.layers import Layers
from sizeup.api.v1.basemap import MapFiles
from sizeup.api.v1.outlines import Outlines
from sizeup.cad import prefs as prefs_mod
from sizeup import rbac
from sizeup.timing import SlowBuilds, build_parts, lap
from sizeup.web import bundle as bundle_mod

STATIC_DIR = Path(__file__).parent / "static"
MAX_CAD_BODY = 65536
HEALTH_DISMISS = "/api/cad/health/dismiss"   # Health's Dismiss (Hub.dismiss_rejected)
# Settings > Lists > Place names > Import (sizeup/cad/commonplaces.py): the spreadsheet as base64 in the JSON body
COMMON_PLACES_PATH = "/api/cad/settings/common_places"
MAX_COMMON_PLACES_BODY = 4608 * 1024
MAX_DOC_BODY = 25 * 1024 * 1024      # a site document upload (#459, sizeup/cad/preplan_docs.py MAX_BYTES)
# Settings > Hydrants > Import (#799, sizeup/cad/hydrants.py): the CSV's text in the JSON body (every hydrant: ~2 MB)
HYDRANT_IMPORT_PATH = "/api/cad/hydrants/import"
MAX_HYDRANT_IMPORT_BODY = 10 * 1024 * 1024     # (a 4 MB file, JSON-escaped)
# role = "station": the only CAD routes served, (method, path): what Settings > Radios (radio-controls.js) uses
# (not the squelch: set on the CAD of record only, Settings > Radios > Squelch; the station applies what the hub sends)
STATION_CAD = {("GET", "/api/cad/stt"), ("POST", "/api/cad/settings/channels"), ("POST", "/api/cad/settings/stt")}

# Caching (#137). Static files: the pages name each by its content (/static/cad.js?v=<hash>, rewritten as the
# page is served), and a named version is kept a year; a file asked for without it (or an old one) is
# revalidated each use (ETag -> 304). The pages themselves: revalidated each load, so a deploy shows at once.
# Data that changes on its own schedule: ETag and max-age (the layer's refresh, else 300 s), must-revalidate.
IMMUTABLE = "private, max-age=31536000, immutable"
REVALIDATE = "no-cache"
DATA_MAX_AGE = {"/api/cad/airport": 300, "/api/cad/gis": 300}      # path -> max-age, s (ETag from the body)
GZIP_MIN = 1024
COMPRESSIBLE = ("text/", "application/json", "application/javascript", "application/geo+json", "image/svg+xml")
VERSIONED = re.compile(r"""(["'(])/static/([A-Za-z0-9_\-./]+?\.(?:js|css|svg|png|ico|woff2?))(?=[#"')])""")


def etag_of(body: bytes) -> str:
    return '"' + hashlib.sha1(body).hexdigest()[:16] + '"'


def etag_matches(inm: str | None, etag: str) -> bool:
    """If-None-Match against our ETag (weak comparison, as for a GET)."""
    if not inm:
        return False
    bare = etag.removeprefix("W/")
    return inm.strip() == "*" or any(t.strip().removeprefix("W/") == bare for t in inm.split(","))


def accepts_gzip(headers) -> bool:
    return "gzip" in str(headers.get("Accept-Encoding") or "").lower()


def compressible(ctype: str) -> bool:
    return ctype.startswith(COMPRESSIBLE)


class Assets:
    """The static folder as served: each file's bytes, ETag, version (from its content) and gzip, re-read
    when it changes on disk. Pages (.html) and stylesheets have their /static/... references versioned
    (?v=<the file's version>), so a browser keeps each version for good and a deploy names new ones. A page's
    bundle blocks are replaced by their bundles when the image built them (sizeup/web/bundle.py), unless
    bundled=False (/cad?bundle=0)."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.bundles = bundle_mod.Bundles(self.root)
        self._cache: dict[str, tuple[tuple[int, int], dict]] = {}
        self._lock = threading.Lock()

    def get(self, rel: str, bundled: bool = True) -> dict | None:
        """{"body", "etag", "version", "ctype"} or None when it isn't a file under the folder."""
        target = (self.root / rel).resolve()
        if self.root not in target.parents:
            return None
        try:
            st = target.stat()
        except OSError:
            return None
        if not target.is_file():
            return None
        stamp, refs = (st.st_mtime_ns, st.st_size), target.suffix in (".html", ".css")
        key = rel if bundled or target.suffix != ".html" else rel + "#files"
        with self._lock:
            hit = self._cache.get(key)
        if hit and hit[0] == stamp and not refs:
            return hit[1]
        body = target.read_bytes()
        if refs:                        # what it names may have changed even if it didn't
            text = body.decode("utf-8")
            if target.suffix == ".html":
                text = bundle_mod.render(text, self.bundles if bundled else None)
                # the build this page is of (#1042: stale-tab.js compares it with the state's)
                text = text.replace("{{build}}", html.escape(os.environ.get("SIZEUP_BUILD", "").strip(), quote=True))
            body = VERSIONED.sub(self._ref, text).encode("utf-8")
            if hit and hit[0] == stamp and hit[1]["body"] == body:
                return hit[1]
        ctype = ("application/json" if target.suffix == ".map"         # a bundle's source map
                 else mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        etag = etag_of(body)
        a = {"body": body, "etag": etag, "version": etag.strip('"')[:10], "ctype": ctype, "gz": None}
        with self._lock:
            self._cache[key] = (stamp, a)
        return a

    def _ref(self, m: re.Match) -> str:
        a = self.get(m.group(2))
        return f"{m.group(1)}/static/{m.group(2)}?v={a['version']}" if a else m.group(0)

    def gz(self, a: dict) -> bytes:
        if a["gz"] is None:
            a["gz"] = gzip.compress(a["body"], 6)
        return a["gz"]


# A gzip stream's header as zlib writes it (no name, no mtime, OS unix): a gzipped SSE stream starts with it, then
# carries deflate_segment()s. The trailer (CRC, length) is never written: a stream ends by its connection closing,
# as it always has.
GZIP_HEAD = b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03"


def deflate_segment(raw: bytes, level: int = 6, after: bytes = b"") -> bytes:
    """raw as deflate blocks ended by a sync flush (byte-aligned, not final), so segments can follow one another on a
    gzip stream. They refer to nothing before them, so any number of them in any order make a valid deflate stream;
    or, with after (the bytes the stream decoded last: zlib's preset dictionary, its last 32 KB), back into those
    bytes too, which is right only on a stream whose last bytes are exactly those (as one zlib stream per page was:
    a section that changed a little since the last event costs a little)."""
    z = zlib.compressobj(level, zlib.DEFLATED, -15, zdict=after[-32768:]) if after else \
        zlib.compressobj(level, zlib.DEFLATED, -15)
    return z.compress(raw) + z.flush(zlib.Z_SYNC_FLUSH)


class _Event:
    __slots__ = ("mu", "raw", "gz")

    def __init__(self):
        self.mu = threading.Lock()
        self.raw: bytes | None = None
        self.gz: dict[tuple | None, bytes] = {}       # the event this one follows on the page (None: any) -> gzip


RANGE_POS = re.compile(r"[0-9]{1,15}")


def byte_range(header: str, size: int):
    """A Range header (spaces removed) against a body of `size` bytes, as RFC 9110 14.2 reads it: (first, last)
    inclusive for a 206; () when it can't be met (416, Content-Range: bytes */size); None when there is none, it is
    malformed or invalid (another unit, not digits, a last before its first) or asks for several ranges: the whole body,
    200, as if no Range was sent. A suffix longer than the body is the whole body (206)."""
    if not header[:6].lower() == "bytes=" or "," in header or size <= 0:
        return None
    first, sep, last = header[6:].partition("-")
    ok = all(not x or RANGE_POS.fullmatch(x) for x in (first, last))     # ASCII digits only ("²".isdigit() is True)
    if not sep or not (first or last) or not ok:
        return None
    if not first:                                   # the last n bytes
        n = int(last)
        return (max(0, size - n), size - 1) if n > 0 else ()
    lo = int(first)
    if last and int(last) < lo:                     # invalid: ignored
        return None
    hi = min(int(last), size - 1) if last else size - 1
    return (lo, hi) if lo < size else ()


class PushStats:
    """What the state push did, for the perf lines (#1100): per-minute buckets (the last 70 kept) of publishes by trigger,
    events sent (count, bytes, full vs delta), slow builds; the open streams now and the most in a bucket. Integers under
    one small lock; no state and no user data."""
    SLOW_S = 0.5
    KEEP = 70
    KEYS = ("loop", "get", "drain", "other", "ev", "bytes", "full", "delta", "slow")
    TRIGGERS = ("loop", "get", "drain")      # anything else counts as "other"

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock, self.t0 = clock, clock()
        self._mu = threading.Lock()
        self.streams = 0
        self._b: dict[int, dict] = {}        # minute -> counters

    def _bucket(self) -> dict:
        m = int((self.clock() - self.t0) // 60)
        b = self._b.get(m)
        if b is None:
            b = self._b[m] = dict.fromkeys(self.KEYS, 0)
            b["slow_ms"], b["streams_max"] = 0.0, self.streams
            for k in [k for k in self._b if k <= m - self.KEEP]:
                del self._b[k]
        return b

    def publish(self, trigger: str, seconds: float) -> None:
        with self._mu:
            b = self._bucket()
            b[trigger if trigger in self.TRIGGERS else "other"] += 1
            if seconds >= self.SLOW_S:
                b["slow"] += 1
                b["slow_ms"] = max(b["slow_ms"], seconds * 1000)

    def event(self, nbytes: int, full: bool) -> None:
        with self._mu:
            b = self._bucket()
            b["ev"] += 1
            b["bytes"] += nbytes
            b["full" if full else "delta"] += 1

    def stream(self, delta: int) -> None:
        with self._mu:
            b = self._bucket()
            self.streams = max(0, self.streams + delta)
            b["streams_max"] = max(b["streams_max"], self.streams)

    def stats(self, window_s: float) -> dict:
        """The window's totals (the last window_s, whole minutes, the open one included) and per-minute rates."""
        with self._mu:
            self._bucket()
            now_m = int((self.clock() - self.t0) // 60)
            n = max(1, min(int(window_s // 60), self.KEEP - 1))
            bs = [b for m, b in self._b.items() if m > now_m - n]
            t = {k: sum(b[k] for b in bs) for k in self.KEYS}
            t["slow_ms"] = max((b["slow_ms"] for b in bs), default=0.0)
            t["streams_max"] = max([b["streams_max"] for b in bs] + [self.streams])
            streams = self.streams
        mins = max(1 / 6, min(n * 60.0, self.clock() - self.t0) / 60)
        r = {k: round(t[k] / mins, 1) for k in ("loop", "get", "other", "ev", "bytes")}
        return {"window_s": n * 60, "pub_per_min": round((t["loop"] + t["get"] + t["drain"] + t["other"]) / mins, 1),
                "drain": t["drain"],
                "loop_per_min": r["loop"], "get_per_min": r["get"], "other_per_min": r["other"],
                "ev_per_min": r["ev"], "kb_per_min": round(r["bytes"] / 1024, 1), "streams": streams,
                "streams_max": t["streams_max"], "full": t["full"], "delta": t["delta"], "slow": t["slow"],
                "slow_max_ms": round(t["slow_ms"])}

    def line(self, window_s: float) -> str:
        """" push[pub=12/m(get=0.1 other=0) ev=30/m kb=48/m streams=3/5 full=1 slow=0/320ms]" (for the perf line); a
        drain's publishes (its "updating" push, sizeup/updatenotice.py) as a count, only when there were any:
        "(get=0.1 other=0 drain=2)"."""
        s = self.stats(window_s)
        drain = f" drain={s['drain']}" if s["drain"] else ""
        return (f" push[pub={s['pub_per_min']:g}/m(get={s['get_per_min']:g} other={s['other_per_min']:g}{drain}) "
                f"ev={s['ev_per_min']:g}/m kb={s['kb_per_min']:g}/m streams={s['streams']}/{s['streams_max']} "
                f"full={s['full']} slow={s['slow']}/{s['slow_max_ms']}ms]")


class Broadcaster:
    """The state, rebuilt every period_s (or at once on poke()), kept as sections: each top-level key
    serialized on its own, with the push (seq) it last changed at. A page is sent the whole state once
    and then only the sections that changed since what it has (#137: the CAD state is ~160 KB, most of
    it the unit list and the CAD lists, and it was sent whole every second to every open page, ~9 MB a
    minute each; idle, only "time" changes). Each push carries an id "<boot>.<seq>": the stream's SSE
    id (EventSource sends it back as Last-Event-ID when it reconnects) and the polling fallback's
    ?since= (X-State-Id on GET). A delta is {"_delta": 1, <changed sections>, "_gone": [removed keys]?};
    a page merges it into what it has (live.js). An id from another boot, or none: the whole state."""
    MIN_GAP_S = 0.25   # poke() pushes at once, but never more often than this
    EVENTS_KEPT = 64   # event(): (push, since) pairs kept, of the newest two pushes only (then: not kept)

    def __init__(self, state_fn: Callable[[], dict], period_s: float = 1.0, reuse: bool = False,
                 slow: SlowBuilds | None = None):
        self.slow = slow                      # the "slow build" log line (the hub)
        self.state_fn, self.period_s = state_fn, period_s
        # reuse: state_fn hands back the same object for a section that hasn't changed and never changes one in place
        # (Cad.state: its cached sections, rebuilt only on a new store.state_rev): that section's JSON is kept, not made again
        # each second (the incidents and units are most of ~400 KB; #446)
        self.reuse = reuse
        self._made: dict[str, tuple[object, bytes]] = {}     # key -> (the object last serialized, its JSON)
        self.boot = secrets.token_hex(4)
        self._wake = threading.Event()
        self._cond = threading.Condition()
        self._building = threading.Lock()     # one publish at a time (publish())
        self._first = threading.Lock()        # one first publish for those who ask before there is one (first())
        self._seq = 0
        self._sections: dict[str, tuple[bytes, int]] = {}     # key -> (JSON, the seq it last changed at)
        self._gone: dict[str, int] = {}                      # key -> the seq it went away at
        self._full: tuple[int, bytes] = (0, b"{}")
        self._ev_mu = threading.Lock()
        self._events: dict[tuple[int, int | None], _Event] = {}   # (seq, since) -> the event, made once (event())
        self._ev_top = 0
        self.stopped = False
        self.stats = PushStats()

    def start(self) -> None:
        threading.Thread(target=self._run, name="broadcast", daemon=True).start()

    def poke(self) -> None:
        """Something changed that should be on screen now (a radio keyed up): push early."""
        self._wake.set()

    def stop(self) -> None:
        self.stopped = True
        self._wake.set()
        with self._cond:
            self._cond.notify_all()

    def _run(self) -> None:
        while not self.stopped:
            self.publish(trigger="loop")
            time.sleep(self.MIN_GAP_S)
            self._wake.wait(max(0.0, self.period_s - self.MIN_GAP_S))
            self._wake.clear()

    def first(self) -> None:
        """A push now if there has been none: a GET or a stream that beats the broadcast thread's first build is
        never answered an empty state, {} (#1245)."""
        if self.snapshot()[0]:
            return
        with self._first:
            if not self.snapshot()[0]:
                self.publish(trigger="get")

    def publish(self, st: dict | None = None, trigger: str = "other") -> int:
        """Build the state now (or take st) and push it; returns its seq. One at a time (the broadcast thread's and a
        GET's, _state): a state built before something changed never lands after one built since."""
        t0 = time.monotonic()
        try:
            return self._publish(st)
        finally:
            self.stats.publish(trigger, time.monotonic() - t0)

    def _publish(self, st: dict | None) -> int:
        t0 = time.monotonic()
        with self._building:
            t1, c1 = time.monotonic(), time.thread_time()
            laps = build_parts() if self.slow is not None else None
            try:
                st = self.state_fn() if st is None else st
                if not isinstance(st, dict):
                    raise TypeError(f"state is a {type(st).__name__}, not a dict")
                lap("rest")
                parts = self._serialize(st)
                lap("json")
            except Exception as e:  # never let one bad state kill the display
                parts = {"time": json.dumps(time.time()).encode(), "error": json.dumps(f"{type(e).__name__}: {e}").encode()}
            with self._cond:
                seq, prev = self._seq + 1, self._sections
                sections = {k: (b, prev[k][1]) if k in prev and prev[k][0] == b else (b, seq) for k, b in parts.items()}
                gone = {k: n for k, n in self._gone.items() if k not in sections}
                gone.update({k: seq for k in prev if k not in sections})
                self._seq, self._sections, self._gone = seq, sections, gone
                self._cond.notify_all()
            if laps is not None:
                build_parts(False)
                try:
                    self.slow.note(t1 - t0, time.monotonic() - t1, time.thread_time() - c1, laps.parts)
                except Exception:  # noqa: BLE001 - a log line is never in the push's way
                    pass
            return seq

    def _serialize(self, st: dict) -> dict[str, bytes]:
        if not self.reuse:
            return {str(k): json.dumps(v, separators=(",", ":")).encode() for k, v in st.items()}
        made, out = {}, {}
        for k, v in st.items():
            k = str(k)
            was = self._made.get(k)
            # the same object (held here, so its id is never another's) and a container: its JSON as made last time.
            # A scalar or a new object: made again (cheap, or changed)
            b = was[1] if was is not None and was[0] is v and isinstance(v, (dict, list)) else \
                json.dumps(v, separators=(",", ":")).encode()
            made[k], out[k] = (v, b), b
        self._made = made
        return out

    # -- what a page is sent ----------------------------------------------------------------------------------

    def snapshot(self) -> tuple[int, dict[str, tuple[bytes, int]], dict[str, int]]:
        """(seq, sections, gone): the dicts are replaced on each push, never changed, so safe to read unlocked."""
        with self._cond:
            return self._seq, self._sections, self._gone

    def ident(self, seq: int) -> str:
        return f"{self.boot}.{seq}"

    def since(self, ident: str | None) -> int | None:
        """The seq a page's id names, if it is from this boot and not ahead of us; else None (send it all)."""
        boot, _, n = (ident or "").strip().partition(".")
        if boot != self.boot or not n.isdigit():
            return None
        n = int(n)
        with self._cond:
            return n if 0 < n <= self._seq else None

    def body(self, snap, since: int | None = None) -> bytes:
        """The whole state (since None) or what changed after since, as JSON."""
        seq, sections, gone = snap
        if since is None:
            with self._cond:
                if self._full[0] == seq and seq:
                    return self._full[1]
            out = b"{" + b",".join(json.dumps(k).encode() + b":" + b for k, (b, _) in sections.items()) + b"}"
            with self._cond:
                if seq >= self._full[0]:
                    self._full = (seq, out)
            return out
        parts = [b'"_delta":1'] + [json.dumps(k).encode() + b":" + b for k, (b, at) in sections.items() if at > since]
        went = [k for k, at in gone.items() if at > since]
        if went:
            parts.append(b'"_gone":' + json.dumps(went).encode())
        return b"{" + b",".join(parts) + b"}"

    def event(self, snap, since: int | None, gz: bool = False, after: tuple[int, int | None] | None = None) -> bytes:
        """The SSE event for snap as a page that has since gets it ("id: ...\\ndata: <body>\\n\\n"), made once per
        (push, since) and shared by every stream that asks: most pages are one push behind, so one delta and, gz, one
        compression serve them all, not one per page (with 200 pages and a change each second that was ~680 ms of CPU
        a second; native-notes FINDINGS §3.5). gz: the event as deflate blocks ended by a sync flush (GZIP_HEAD once,
        then these: deflate_segment), compressed against the event the page got last (after: its (seq, since), what
        this returned it) while that one is still kept, else against nothing, so it decodes the same on any page's
        stream. Concurrent askers wait for the first to make it rather than making it again.
        What makes the dictionary right: an event's bytes are a pure function of (seq, since) (body() of that push's
        sections, ident of this boot), and _stream writes nothing between two events."""
        seq, key = snap[0], (snap[0], since)
        e = self._events.get(key)                # (a dict read: safe without the lock; most pages find it here)
        if e is None:
            with self._ev_mu:
                e = self._events.get(key)
                if e is None:
                    if seq > self._ev_top:          # a new push: the ones before the last are nobody's any more
                        self._ev_top = seq
                        self._events = {k: v for k, v in self._events.items() if k[0] >= seq - 1}
                    e = _Event()
                    if len(self._events) < self.EVENTS_KEPT:   # full (pages at many places): made for this page alone
                        self._events[key] = e
        raw = e.raw
        if raw is None:
            with e.mu:
                if e.raw is None:
                    e.raw = b"id: " + self.ident(seq).encode() + b"\ndata: " + self.body(snap, since) + b"\n\n"
                raw = e.raw
        if not gz:
            return raw
        prev = self._events.get(after) if after is not None else None
        last = prev.raw if prev is not None else None
        on = after if last is not None else None
        out = e.gz.get(on)
        if out is None:
            with e.mu:
                out = e.gz.get(on)
                if out is None:
                    out = e.gz[on] = deflate_segment(raw, after=last or b"")
        return out

    def latest(self) -> tuple[int, bytes]:
        """(seq, the whole state)."""
        snap = self.snapshot()
        return snap[0], self.body(snap)

    def wait(self, seq: int, timeout: float = 15.0) -> int:
        """Until a push after seq (or timeout, or stop); returns the newest seq."""
        with self._cond:
            self._cond.wait_for(lambda: self._seq != seq or self.stopped, timeout)
            return self._seq


DRAIN_S = 10.0          # SIGTERM: requests in flight get this long to finish
DRAIN_NOTICE_S = 0.3    # ... after the push that says "updating", before the streams end
UPDATING = json.dumps({"error": "the hub is updating: back in a few seconds", "updating": True}).encode()
# #1100: a write refused after another write of the same request had landed (the lease lost part way): not "updating"
# (the console would send the whole request again: a second dispatch), a 409 the page doesn't retry; it reloads.
PARTIAL = json.dumps({"error": "Partly saved: reload", "partial": True}).encode()


class Gate:
    """Draining (SIGTERM: sizeup/handoff.py hands over to the next task) and the single-writer fence
    (sizeup/fence.py, the hub only). While draining every new request gets 503 + Retry-After (the CAD page and
    the station retry quietly) and those in flight finish; a write (POST) also gets it whenever the fence says
    the lease isn't ours and fresh."""

    def __init__(self, fence=None):
        self.fence = fence
        self.draining = threading.Event()
        self._mu = threading.Condition()
        self.inflight = 0

    def enter(self) -> None:
        with self._mu:
            self.inflight += 1

    def leave(self) -> None:
        with self._mu:
            self.inflight -= 1
            self._mu.notify_all()

    def wait_idle(self, timeout: float) -> bool:
        with self._mu:
            return self._mu.wait_for(lambda: self.inflight <= 0, timeout)

    def refuse(self, write: bool) -> bool:
        return self.draining.is_set() or (write and self.fence is not None and not self.fence.ok())


def cross_site(headers) -> str | None:
    """Why a POST is refused as cross-site (#307, CSRF), or None. A browser sends Sec-Fetch-Site (same-origin from the
    page itself; none: typed or a bookmark), else Origin, which must be this Host. Neither (curl, urllib): allowed."""
    site = (headers.get("Sec-Fetch-Site") or "").strip().lower()
    if site:
        return None if site in ("same-origin", "none") else f"refused: a cross-site request ({site})"
    origin = (headers.get("Origin") or "").strip()
    if not origin:
        return None
    host = (headers.get("Host") or "").strip().lower()
    got = urlsplit(origin)
    if origin.lower() == "null" or got.scheme not in ("http", "https") or got.netloc.lower() != host:
        return f"refused: a cross-site request (Origin {origin[:80]})"
    return None


def swap_audit(cad, missing: str) -> dict:
    """POST /api/sdr-replace's audit: the gone dongle's jobs and antenna group as the station's offer has them (the
    CAD state's dongle_swaps), never what the client sent. {"jobs": [], "group": ""} when none is offered."""
    try:
        rows = cad.cad.dongle_swaps() if cad is not None else []
    except Exception:  # noqa: BLE001 - the audit never stops the answer
        rows = []
    o = next((o for o in rows if isinstance(o, dict) and o.get("missing") == missing), None) or {}
    jobs = o.get("jobs") if isinstance(o.get("jobs"), list) else []
    return {"jobs": [str(j)[:40] for j in jobs][:4], "group": str(o.get("group") or "")[:40]}


BODY_READ_S = 30.0       # a request body that stops coming for this long is incomplete (408)
APP_BODY_S = 5.0         # ... and a POST to the app's API has this long for the whole of it


class _Incomplete(BaseException):
    """A request body shorter than its Content-Length: already answered 408 (Handler._read). A BaseException, so no
    `except Exception` in a handler (the hub's _other_status) swallows it and answers a second time."""


def make_handler(scene: bytes, b: Broadcaster, clip: Callable[[str], bytes | None],
                 set_mode: Callable[[str], str | None] | None = None,
                 set_talkgroup: Callable[..., str | None] | None = None,
                 set_talkgroup_group: Callable[..., str | None] | None = None, retranscribe=None,
                 cad=None, cad_b: Broadcaster | None = None, station=None, health: bytes = b'{"ok":true}',
                 access=None, access_log: Callable[[str], None] | None = None, station_mode=None,
                 role: str = "", roads=None, gis=None, trains=None, weather=None, station_health=None, stream_gzip: bool = True,
                 aircraft=None, roadwork=None, set_adsb: Callable[[str], str | None] | None = None, vessels=None,
                 set_groups: Callable[..., str | None] | None = None,
                 replace_sdr: Callable[..., str | None] | None = None,
                 airband_ab: Callable[..., str | None] | None = None, reception=None,
                 gate: Gate | None = None, health_fn: Callable[[], dict] | None = None, perf=None,
                 clip_context: Callable[[str], bool] | None = None, adapter_password=None, mobile=None,
                 mobile_resolver=None, live=None, mobile_auth=None):
    """live: the hub's live-audio relay (sizeup/cloud/liveaudio.py Relay, #986): GET /api/live/<sid>, POST /api/live/want.
    clip_context(id): the clip is another P25 system's (#419): served only to a signed-in person
    (sizeup/sourcekeys.py may_see_context), a 404 to anyone else. cad: a CadApi (sizeup/cad/api.py) and cad_b its own broadcaster (the console's state is
    small and separate from the monitor's, so neither page carries the other's). station: the hub's
    ingest (sizeup/cloud/hub.py Hub), which checks the station's token before reading any body.
    access: an AccessVerifier (sizeup/cloud/access.py): who signed in, required on the hub.
    station_mode: Settings > Station > Hub link (sizeup/cloud/stationmode.py StationMode), not on the hub.
    role: [cloud] role; "station" serves the station page and refuses the CAD's (see the top).
    roads: the highway layers (sizeup/roads.py Roads): /api/cad/roads, /api/cad/cameras..., GET only.
    gis: the county GIS layers (sizeup/gis.py Gis): /api/cad/gis..., GET only (ETag, gzip).
    trains: Metro-North's trains (sizeup/trains.py Trains): /api/cad/trains..., GET only.
    weather: weather and water (sizeup/weather.py Weather): /api/cad/weather..., GET only.
    aircraft: aircraft near HPN (sizeup/aircraft.py AircraftLayer): /api/cad/aircraft, GET only (ETag -> 304).
    vessels: AIS vessels (sizeup/vessels.py VesselLayer): /api/cad/vessels..., GET only (ETag -> 304).
    roadwork: road projects & closures (sizeup/roadprojects.py RoadProjects): /api/cad/roadprojects..., GET only (ETag -> 304).
    stream_gzip: the state streams gzipped to a browser that takes it (#137).
    station_health: the hub's StationHealth (sizeup/cloud/health.py): GET /api/cad/health.
    gate: draining and the hub's single-writer fence (Gate).
    health_fn: more for /healthz, asked on every check (cheap): the role, and what is still loading in the
        background (#251). /healthz is 200 as soon as this serves the CAD, whatever is still loading.
    adapter_password: the hub's (sizeup/cloud/adapterpass.py AdapterPassword): /api/cad/adapter-password."""
    assets = Assets(STATIC_DIR)
    gate = gate or Gate()
    hub_says = json.dumps({"error": "this is the hub: station forwarding is switched on the station"}).encode()
    station_ui = role == "station"

    from sizeup.cloud.adapters import SOURCE_ID, ResetLimit
    reset_limit = ResetLimit()             # POST /api/sources/reset: one per source per 5 min (#301)

    def station_says() -> bytes:
        url = (getattr(station_mode, "hub_url", "") or "") if station_mode is not None else ""
        return json.dumps({"error": "this is the station: the CAD is on the hub" + (f" ({url})" if url else ""),
                           "hub_url": url}).encode()

    same_origin_only = role != "hub"

    def cad_refused(method: str, path: str) -> bool:
        return station_ui and path.startswith("/api/cad/") and (method, path) not in STATION_CAD

    # /api/v1: the mobile app's versioned API (sizeup/api/v1, #557), before /api/cad/. mobile: its switches (#619)
    # mobile_auth: the app's sign-in (sizeup/api/v1/auth.py, #558): its routes and its resolver unless one is injected
    v1 = V1(switches=mobile, resolver=mobile_resolver, log=access_log, cad=getattr(cad, "cad", None), auth=mobile_auth)
    v1.layers = Layers(trains, roads, log=access_log)      # the app's map layers (#565), from what these already hold
    if role != "station" and getattr(cad, "cad", None) is not None:
        v1.outlines = Outlines(cad.cad, log=access_log)    # the app's building outlines (#1709), from the county layers
        if v1.switches.allows("map_outlines"):
            v1.outlines.start()                            # built ahead: a phone at a call never waits for the first one
    v1.map_files = MapFiles(getattr(getattr(cad, "cad", None), "base_map", None))     # its base map file (#1709)
    if cad is not None and role != "station" and getattr(getattr(cad.cad, "store", None), "path", ":memory:") != ":memory:":
        # the change log (#561): hub.sqlite beside the CAD's database, made on first use while the `stream` flag is on;
        # one line into the CAD (its commits poke the recorder, which does nothing with the flag off)
        who = v1.reads.responders()
        v1.changes = Feed(ChangeLog(Path(cad.cad.store.path).parent / "hub.sqlite",
                                    gate.fence.ok if gate.fence is not None else None),
                          cad_follow(v1.reads), lambda: v1.switches.allows("stream"),
                          fence_ok=gate.fence.ok if gate.fence is not None else None, report=access_log,
                          alarms=alarm_follow(v1.reads), alarms_changed=v1.reads.alarms_changed,
                          lists_changed=v1.reads.lists_changed,
                          crew=crew_follow(v1.reads, v1.switches.allows, access_log),
                          # (radio intel writes without a CAD commit: its rev says so, and on_listed below)
                          crew_version=lambda: (who.responders.version() if who is not None else 0, v1.reads.prealerts.rev()),
                          # (an acknowledgement moves a call's rev with no CAD commit)
                          version=None if who is None else
                          lambda: (cad.cad.store.state_rev, who.responders.ack_rev))
        if who is not None:                  # answers and duty are not CAD commits: their module says when it wrote
            who.responders.on_change = v1.changes.poke
            who.responders.on_area = v1.changes.area_changed
            if who.manning is not None:
                who.manning.on_change = v1.changes.manning_changed
        if (events := getattr(getattr(cad.cad, "intel", None), "events", None)) is not None:
            events.on_listed = v1.changes.crew_changed
        if mobile_auth is not None:       # without the sign-in the feed has neither check, and answers 503
            v1.changes.visible = reads_visible(v1.reads)
            v1.changes.valid = mobile_auth.valid
        v1.changes.attach(cad.cad.store)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        who = None                       # the verified Access identity of the current request (access set)
        t0 = 0.0                         # when the request was read (perf_counter): Server-Timing and the log (#284)
        c0 = 0.0                         # ... and this thread's CPU then (thread_time): the request's own CPU (#425)
        code = 0                         # the status last sent
        refused0 = 0                     # this thread's refused writes when the request began (sizeup/fence.py, #501)
        committed0 = 0                   # ... and its writes that landed (#1100: refused after one -> not retryable)
        answered = False                 # its status line is sent
        unread = 0                       # how much of its body is still on the connection (_measure)

        def parse_request(self) -> bool:
            """Every request, whatever its method and however many on one connection: its clock starts once its
            first line is in (not while a kept-alive connection sat idle)."""
            self.t0 = time.perf_counter()
            self.refused0, self.committed0 = fence_mod.refused(), fence_mod.committed()   # this request's own, from here
            if perf is not None:
                self.c0 = time.thread_time()
            self.unread = 0
            if not super().parse_request():
                return False
            self._measure()
            return True

        def _measure(self) -> None:
            """unread: this request's body in bytes. One whose length isn't one plain number (chunked, repeated, not
            digits) can't be known to be read to its end, so it counts as unread whatever a handler reads; so does one
            with headers left over (get_payload: the parser stops at a line it can't read, a length may be after it)."""
            if not hasattr(self.headers, "get_all"):     # HTTP/0.9: no headers, no body, always closed
                return
            lengths = self.headers.get_all("Content-Length") or []
            if self.headers.get("Transfer-Encoding") is not None or len(lengths) > 1 or self.headers.get_payload():
                self.unread = math.inf
            elif lengths:
                n = lengths[0].strip()
                self.unread = int(n) if n.isascii() and n.isdigit() and len(n) < 16 else math.inf

        def end_headers(self) -> None:
            """Says so when the connection ends for a body left unread, so nobody sends the next request on it."""
            if self.unread and self.request_version != "HTTP/0.9" and not any(
                    h.lower().startswith(b"connection:") for h in getattr(self, "_headers_buffer", [])):
                self.send_header("Connection", "close")
            super().end_headers()

        def handle_one_request(self) -> None:
            """A connection is used again only when all of the last request was read, whatever its method and route."""
            super().handle_one_request()
            if self.unread:
                self.close_connection = True

        def _account(self) -> None:
            """#425: this request's CPU and time, to its path family (sizeup/perf.py: never the query, never an id)."""
            try:
                perf.request(self.command, self.path, self.code, self._ms() / 1000, time.thread_time() - self.c0)
            except Exception:  # noqa: BLE001 - never in the way of an answer
                pass

        def _ms(self) -> float:
            return (time.perf_counter() - self.t0) * 1000 if self.t0 else 0.0

        def log_message(self, *a) -> None:
            pass

        def log_request(self, code="-", size="-") -> None:
            """access_log (the hub): one line per request, so what a browser behind someone else's
            proxy actually fetched can be seen (ECC workstation, 2026-10-08: the page arrived without
            its CSS and scripts). Routine traffic is left out: health checks, the 2 s state polls and
            the station's own posts when they succeed."""
            self.code = int(code) if str(code).isdigit() else 0
            if access_log is None:
                return
            path, code = urlsplit(self.path).path, int(code) if str(code).isdigit() else 0
            if path == "/healthz" or (code < 400 and (path in ("/api/state", "/api/cad/state", "/api/cad/whoami", "/api/cad/health", "/api/cad/health/copies", "/api/cad/health/carriers",
                                                                   "/api/cad/datasources", "/api/session", "/api/live/want",
                                                                   "/api/cad/responders")
                                                      or path.startswith("/api/station/"))):
                return
            h = self.headers
            who = getattr(self.who, "email", None) or ("token" if h.get("Cf-Access-Jwt-Assertion") else "no-token")
            access_log(f"http {self.command} {path} {code} {self._ms():.0f}ms ip={h.get('Cf-Connecting-Ip', '-')} {who} "
                       f"ray={h.get('Cf-Ray', '-')} ua={(h.get('User-Agent') or '-')[:90]}")

        def _admit(self, path: str) -> bool:
            """access set: a person with a verified token, else a 401 (and False). /healthz (the
            container health check) and /api/station/ (its own bearer token) are not for people."""
            self.who = None
            if v1.handles(path):             # the app's API: a device's own token is its only door (#619), never Access
                return True
            if (path.startswith(("/api/cad/", prefs_mod.PATH))
                    and (self.headers.get("Authorization") or "")[:7].lower() == "bearer "):
                # a device's token is not for the console: refused, whoever is signed in, and in the console's own
                # {"error": ...} shape, not v1's envelope
                self.close_connection = True
                self._send(401, b'{"error":"a device token is not for the console"}', "application/json")
                return False
            if access is None or path == "/healthz" or path.startswith("/api/station/"):
                return True
            who = access.identify(self.headers)
            if who is not None and who.person:
                self.who = who
                if cad is not None:
                    cad.visit(who, self._client(), f"{self.command} {path}")
                return True
            self.close_connection = True     # a POST's body is left unread
            if path.startswith("/api/v1/"):      # the app's API: its one error shape
                return self._send(*v1_errors.error(401, "unauthorized", "sign in")) or False
            if path.startswith("/api/"):
                return self._send(401, b'{"error":"sign in through Cloudflare Access"}', "application/json") or False
            return self._send(401, b"<!doctype html><meta charset=utf-8><title>Sign in</title>"
                                   b"<p>Sign in through Cloudflare Access to use sizeup: reload this page.</p>",
                              "text/html; charset=utf-8") or False

        def _v1(self, path: str, query: str, read: Callable | None = None) -> None:
            """/api/v1 (sizeup/api/v1): the hub's. A station has no CAD, so no API for the app: 409 in v1's envelope."""
            if station_ui:
                self.close_connection = True     # a POST's body is left unread
                return self._send(*v1_errors.error(409, "station", "this is the station: the app's API is on the hub"))
            res = v1.respond(self.command, path, query, self.headers, self._client()[0] or self.client_address[0], read)
            if getattr(res[1], "sse", False):          # /api/v1/stream (#561): headers now, events until it ends
                return self._v1_stream(*res)
            slow = getattr(res[1], "write_timeout", None)        # a clip sent in pieces (sizeup/api/v1/audio.py, #564)
            if slow is None:
                return self._send(*res)
            res[1].stop = gate.draining.is_set                   # cut between pieces once draining, and not counted
            gate.leave()                                         # as in flight: a deploy never waits on a slow phone
            self.left_gate = True
            before = self.connection.gettimeout()
            self.connection.settimeout(slow)
            try:
                return self._send(*res)
            finally:
                try:
                    self.connection.settimeout(before)
                except OSError:
                    pass

        def _v1_stream(self, status: int, body, ctype: str, headers: dict) -> None:
            """SSE for the app: a client that takes no bytes for STREAM_WRITE_S is dropped; the stream ends with a
            drain, a lost lease (the body's own checks too) and gives its slot back whatever happens."""
            try:
                self.answered = True
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                if self.command == "HEAD":
                    return
                if perf is not None:
                    threading.current_thread().name = "http-stream"
                self.connection.settimeout(STREAM_WRITE_S)

                def write(raw: bytes) -> None:
                    self.wfile.write(raw)
                    self.wfile.flush()

                # the app closed its end: its slot is free at once, not at the next heartbeat
                def gone() -> bool:
                    try:
                        if not select.select([self.connection], [], [], 0)[0]:
                            return False
                        return self.connection.recv(1, socket.MSG_PEEK) == b""
                    except BlockingIOError:
                        return False
                    except (OSError, ValueError):
                        return True

                def shut() -> None:          # (a newer stream of this device: a write blocked on this one ends)
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except (OSError, ValueError):
                        pass
                body.shut = shut

                def stop() -> bool:          # (a lost lease is the body's own check: its close reason is "handover")
                    return gate.draining.is_set() or gone()
                try:
                    body.run(write, stop)
                except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
                    pass
            finally:
                body.close()

        def _doc_file(self, path: str, query: str) -> None:
            """GET /api/cad/preplan/docs/<id>/file | plan (#459): streamed from the store; a client that takes no bytes
            for DOWNLOAD_WRITE_S is dropped (the store's connection and the download slot are let go: Stream.close)."""
            from sizeup.cad.preplan_docs import DOWNLOAD_WRITE_S
            before = self.connection.gettimeout()
            self.connection.settimeout(DOWNLOAD_WRITE_S)
            try:
                return self._send(*cad.get(path, query, self.who))
            finally:
                try:
                    self.connection.settimeout(before)
                except OSError:
                    pass

        def _upload_doc(self, path: str) -> None:
            """POST /api/cad/preplan/docs (#459): a site document, the file itself as the body (at most MAX_DOC_BODY),
            its details in X-Sizeup-Doc (a header a page elsewhere can't send without a CORS preflight). Who may is
            checked before the body is read; a refused or oversized one is never read."""
            if self.who is not None and (refused := cad.permit(path, self.who, client=self._client())):
                self.close_connection = True     # the body is left unread
                return self._send(*refused)
            if not self.headers.get("X-Sizeup-Doc"):
                self.close_connection = True
                return self._send(400, b'{"error":"X-Sizeup-Doc: the document\'s details"}', "application/json")
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if not 0 < n <= MAX_DOC_BODY:
                self.close_connection = True
                return self._send(413, b'{"error":"a file of at most 25 MB"}', "application/json")
            from sizeup.cad.preplan_docs import UPLOAD_WAIT_S, UPLOADS
            if not UPLOADS.acquire(timeout=UPLOAD_WAIT_S):  # a slot before the body is read (memory: 2 at most)
                self.close_connection = True     # the body is left unread
                return self._send(503, b'{"error":"Busy with other uploads: try again in a moment"}', "application/json",
                                  {"Retry-After": "5"})
            try:
                data = self._read_doc(n)
                if data is None:                 # stalled or cut short: the slot is let go, the connection closed
                    self.close_connection = True
                    return self._send(408, b'{"error":"the upload stalled: try again"}', "application/json")
                return self._send(*cad.upload(path, self.headers.get("X-Sizeup-Doc") or "", data, self.who,
                                              self._client()))
            finally:
                UPLOADS.release()

        def _read_doc(self, n: int) -> bytes | None:
            """The upload's n bytes, each read within UPLOAD_READ_S and all of them within UPLOAD_DEADLINE_S; None when
            the client stalls or stops short (it can't hold one of the two upload slots for long)."""
            from sizeup.cad.preplan_docs import UPLOAD_DEADLINE_S, UPLOAD_READ_S
            before = self.connection.gettimeout()
            self.connection.settimeout(UPLOAD_READ_S)
            end = time.monotonic() + UPLOAD_DEADLINE_S
            parts, got = [], 0
            try:
                while got < n:
                    if time.monotonic() > end:
                        return None
                    b = self.rfile.read1(min(65536, n - got))     # what has come, up to 64 KB (a read each)
                    if not b:
                        return None
                    parts.append(b)
                    got += len(b)
                    self.unread -= len(b)
                return b"".join(parts)
            except (TimeoutError, OSError):
                return None
            finally:
                try:
                    self.connection.settimeout(before)
                except OSError:
                    pass

        def _person(self) -> str:
            """Who a live listener is: the signed-in person, else (no Access: all-in-one, tests) the address."""
            e = getattr(self.who, "email", None)
            return f"who:{e}" if e else f"ip:{self._client()[0] or self.client_address[0]}"

        def _live_get(self, path: str, query: str) -> None:
            """GET /api/live/<sid> (#986): the stream as it comes, chunked NDJSON. The same gate as a clip: Access
            (_admit), another P25 system's only for a reader who may see it (403); a listener slot (429 past the caps:
            the player plays the clip). A client that takes nothing for WRITE_TIMEOUT_S is dropped."""
            from sizeup.cloud import liveaudio
            sid = unquote(path[len(liveaudio.STREAM_PREFIX):])
            if not liveaudio.SID.fullmatch(sid):
                return self._send(404, b'{"error":"no such stream"}', "application/json")
            with sourcekeys.request_context(self.who):
                context_ok = sourcekeys.may_see_context()
            st = live.visible(sid, True)
            if st is None:
                return self._send(404, b'{"error":"no such stream"}', "application/json")
            if not live.want.hears(st.channel, context_ok, self.who):     # as the clip: #419's gate, then the hook
                live.denied("get", station=st.station)
                return self._send(403, b'{"error":"sign in to hear this source"}', "application/json")
            q = dict(parse_qsl(query))
            try:
                frm = max(0, int(q.get("from") or 0))
            except ValueError:
                frm = 0
            wait = q.get("wait") != "0"
            person = self._person()
            if not live.admit(person):
                return self._send(429, b'{"error":"too many live listeners: the clip plays"}', "application/json",
                                  {"Retry-After": "5"})
            codecs = frozenset(c for c in (q.get("codecs") or "").split(",")[:8] if c in liveaudio.CODECS)
            live.fetched(person, sid)
            body = live.listen(sid, frm, wait, stop=gate.draining.is_set, codecs=codecs)
            try:
                self.answered = True
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                if self.command == "HEAD":
                    return
                before = self.connection.gettimeout()
                self.connection.settimeout(liveaudio.WRITE_TIMEOUT_S)
                try:
                    for piece in body:
                        if piece:
                            self.wfile.write(b"%x\r\n%b\r\n" % (len(piece), piece))
                    self.wfile.write(b"0\r\n\r\n")
                except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
                    self.close_connection = True     # the listener left (a closed tab, a skip)
                finally:
                    try:
                        self.connection.settimeout(before)
                    except OSError:
                        pass
            finally:
                body.close()
                live.release(person)

        def _live_want(self) -> None:
            """POST /api/live/want {id, seq?, sources, priority?, qos?} (#986): this listener's wanted sources now ([]: stopped);
            qos: how the streams it finished played (Relay.player_qos)."""
            from sizeup.cloud import liveaudio
            raw = self._body(64 * 1024)
            if raw is None:
                self.close_connection = True
                return self._send(413, b'{"error":"too large"}', "application/json")
            try:
                d = json.loads(raw or b"{}")
            except ValueError:
                d = None
            if not isinstance(d, dict) or not isinstance(d.get("id"), str) or not liveaudio.LID.fullmatch(d["id"]) \
                    or not isinstance(d.get("sources") or [], list):
                return self._send(400, b'{"error":"{id, sources: [source key]}"}', "application/json")
            with sourcekeys.request_context(self.who):
                context_ok = sourcekeys.may_see_context()
            refused: list = []
            got = live.want.heartbeat(d["id"], self._person(), d.get("sources") or [], context_ok,
                                      priority=d.get("priority") if isinstance(d.get("priority"), list) else None,
                                      who=self.who, refused=refused,
                                      seq=d["seq"] if type(d.get("seq")) is int and d["seq"] >= 0 else None)
            live.denied("want", len(refused))      # (each heartbeat: the count is beats x sources, never who or which)
            if d.get("qos") is not None:
                live.player_qos(d.get("qos"), self._person())   # (how the streams it opened played: numbers only)
            return self._send(200, json.dumps({"ok": True, "channels": len(got), "lease_s": liveaudio.LISTENER_LEASE_S,
                                               "every_s": liveaudio.WANT_EVERY_S,
                                               **({"refused": refused[:64]} if refused else {})}).encode(),
                              "application/json")

        def _client(self) -> tuple[str, str]:
            """(ip, browser) for the activity log: the visitor's address as Cloudflare saw it."""
            h = self.headers
            return (h.get("Cf-Connecting-Ip") or "")[:64], (h.get("User-Agent") or "")[:120]

        def _did(self, path: str, body: dict | None = None) -> None:
            """One of the POSTs below went through: in the signed-in person's activity."""
            if self.who is not None and cad is not None:
                cad.did(path, self.who, body, None, self._client())

        def _send(self, code: int, body: bytes, ctype: str, headers: dict | None = None, gz: bytes | None = None) -> None:
            """The answer. With an ETag the browser already has (If-None-Match): 304, no body. Text and JSON
            over GZIP_MIN go gzipped to a browser that takes it (gz: already compressed), unless the
            handler did that itself (Content-Encoding)."""
            if code < 400 and fence_mod.refused() != self.refused0:
                # a write this request made was refused (not the leader, #501), even if a handler caught it on the
                # way: never a success for it, a 503 to try again (with the leader); 409 if part of it landed (#1100)
                return self._refused_write()
            self.answered = True
            h = dict(headers or {})
            if code == 200 and h.get("ETag") and etag_matches(self.headers.get("If-None-Match"), h["ETag"]):
                code, body = 304, b""
            elif (code == 200 and isinstance(body, (bytes, bytearray, memoryview)) and len(body) >= GZIP_MIN
                  and compressible(ctype) and "Content-Encoding" not in h):    # (a streamed body goes as it is)
                h.setdefault("Vary", "Accept-Encoding")
                if accepts_gzip(self.headers):
                    body = gz if gz is not None else gzip.compress(body, 5)
                    h["Content-Encoding"] = "gzip"
            h.setdefault("Server-Timing", f"app;dur={self._ms():.1f}")     # the time to the answer, gzip included (#284)
            streamed = not isinstance(body, (bytes, bytearray, memoryview))   # sizeup/attachments.py Stream (#323)
            try:                                  # a streamed body is closed whatever happens from here (#459: the
                self.send_response(code)          # client gone before its headers too: its slot, its store connection)
                unsized = streamed and getattr(body, "length", 0) is None
                if code != 304:
                    self.send_header("Content-Type", ctype)
                    if unsized:                   # a body made as it goes (an export, #323): to the end of the connection
                        h["Connection"] = "close"
                        self.close_connection = True
                    else:
                        self.send_header("Content-Length", str(len(body)))
                for k, v in h.items():
                    self.send_header(k, v)
                if "Cache-Control" not in h:
                    self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if code == 304:
                    return
                if self.command != "HEAD":
                    try:
                        if streamed:
                            deadline = getattr(body, "deadline", None)    # a whole download, at most this (#459)
                            for piece in body:
                                if deadline is not None and time.monotonic() > deadline:
                                    self.close_connection = True
                                    break
                                self.wfile.write(piece)
                        else:
                            self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError, TimeoutError):
                        self.close_connection = True   # the client left first (a station restart, a closed tab)
            finally:
                if streamed:
                    body.close()

        def _data(self, path: str, query: str, resp: tuple) -> tuple:
            """A data answer with the caching DATA_MAX_AGE gives its path (an ETag from the body, unless the
            handler set its own); /api/cad/roads asked whole (not ?rev=): revalidated each time."""
            code, body, ctype, h = (*resp, {}) if len(resp) == 3 else resp
            h = dict(h)
            if code == 200 and "ETag" not in h:
                if path in DATA_MAX_AGE:
                    h.update({"ETag": etag_of(body), "Cache-Control": f"private, max-age={DATA_MAX_AGE[path]}, must-revalidate"})
                elif path == "/api/cad/roads" and not query:
                    h.update({"ETag": etag_of(body), "Cache-Control": REVALIDATE})
            elif code == 200 and "Cache-Control" in h and "must-revalidate" not in h["Cache-Control"] and "max-age" in h["Cache-Control"]:
                h["Cache-Control"] += ", must-revalidate"      # a GIS layer: its ETag, max-age its refresh
            return code, body, ctype, h

        def _state(self, bc: Broadcaster, query: str, fresh: bool = False) -> None:
            """GET the state: ?since=<id> (the polling fallback, live.js): only what changed since that push,
            as on the stream; else the whole state (fresh: built now, as a push of its own, else the latest push).
            X-State-Id: the push it is, for the next ?since=. The body is always exactly that push (#1096: a state
            built apart from the pushes, under the id of the push before it, left the page on a value that changed
            and changed back between two pushes: the stream's next delta, since that id, never carried it again)."""
            since = bc.since(next((v for k, v in parse_qsl(query) if k == "since"), None))
            if since is None and fresh:
                bc.publish(trigger="get")          # outside any request_context: the state every stream shares (#419)
            bc.first()
            snap = bc.snapshot()
            return self._send(200, bc.body(snap, since), "application/json", {"X-State-Id": bc.ident(snap[0])})

        def _redirect(self, where: str, headers: dict | None = None) -> None:
            self.answered = True
            self.send_response(302)
            self.send_header("Location", where)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def _updating(self) -> None:
            self.close_connection = True
            if v1.handles(urlsplit(self.path).path):     # the app's API: the same 503, in its one error shape
                return self._send(*v1_errors.error(503, "updating", "the hub is handing over: try again", 2,
                                                   {"Connection": "close"}))
            self._send(503, UPDATING, "application/json", {"Retry-After": "2", "Cache-Control": "no-store",
                                                           "Connection": "close"})

        def _refused_write(self) -> None:
            """A write refused part way through this request (the lease lost, sizeup/fence.py): 503 {updating} (sent
            again by the console: nothing of it was taken) unless a write of this same request had already landed
            (#1100): then 409 {partial}, never sent again by itself (a second dispatch, a note twice), the page reloads.
            A station's posts (/api/station/) keep the 503: its outbox resends them and the hub acks them by seq."""
            path = urlsplit(self.path).path
            if fence_mod.committed() == self.committed0 or path.startswith("/api/station/"):
                return self._updating()
            self.close_connection = True
            if v1.handles(path):
                return self._send(*v1_errors.error(409, "partial", "partly saved: reload", None,
                                                   {"Connection": "close"}))
            self._send(409, PARTIAL, "application/json", {"Cache-Control": "no-store", "Connection": "close"})

        def _fenced(self, call: Callable[[], None]) -> None:
            """call (the request's own handler); a write it made refused (FencedWrite: this task isn't the leader any
            more, sizeup/fence.py, #501): 503 + Retry-After, as the Gate answers (nothing was taken: the station's
            outbox, the console, send it again); 409 {partial} if a write of it had landed already (_refused_write)."""
            self.refused0, self.committed0, self.answered = fence_mod.refused(), fence_mod.committed(), False
            try:
                call()
            except _Incomplete:                  # (_read answered 408 already)
                self.close_connection = True
            except fence_mod.FencedWrite:
                if not self.answered:
                    return self._refused_write()
                self.close_connection = True

        def do_GET(self) -> None:
            if gate.refuse(write=False):
                return self._updating()
            gate.enter()
            try:
                self._fenced(self._get)
            finally:
                if not self.__dict__.pop("left_gate", False):    # (a clip download left it before streaming, _v1)
                    gate.leave()
                if perf is not None:
                    self._account()

        def do_POST(self) -> None:
            if gate.refuse(write=True):
                return self._updating()
            gate.enter()
            try:
                self._fenced(self._post)
            finally:
                gate.leave()
                if perf is not None:
                    self._account()

        def _get(self) -> None:
            url = urlsplit(self.path)
            path = url.path
            if not self._admit(path):
                return
            if v1.handles(path):
                return self._v1(path, url.query)
            if path == "/api/session":           # the console's sign-in warning (#818): when this Access sign-in ends
                exp = getattr(self.who, "exp", 0.0)
                return self._send(200, json.dumps({"expires_at": int(exp) if exp > 0 else None, "now": round(time.time(), 3)},
                                                  separators=(",", ":")).encode(), "application/json",
                                  {"Cache-Control": "no-store"})
            if path == "/reauth":                # signed in again through Access (#818): tells the console, closes
                return self._static("reauth.html")
            if path == "/reauth/start":
                # before the sign-in ends its cookie is still good, so the edge would hand /reauth over without a new
                # sign-in (the token's exp is fixed): it is dropped first, then /reauth goes through the Access login
                # (silently while the team's session lasts). Always to /reauth, nothing read from the request; dropped
                # only for this hub's own page (or a typed address), not when another site sends someone here.
                site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
                ours = site in ("", "same-origin", "none")
                return self._redirect("/reauth", {"Set-Cookie": DROP_ACCESS_COOKIE} if ours else None)
            if station_ui:
                if path in ("/", "/index.html", "/station", "/monitor"):
                    return self._static("station.html")
                if path in ("/cad", "/cad.html"):
                    return self._redirect("/?from=cad")
                if path in ("/comms", "/comms.html"):
                    return self._redirect("/#monitor")
                if cad_refused("GET", path):
                    return self._send(409, station_says(), "application/json")
            if path in ("/", "/index.html") and cad is not None:   # user, 2026-10-07: "make .../cad the default page"
                return self._redirect("/cad")
            if path in ("/cad", "/cad.html", "/monitor") and cad is not None:
                # one script and one stylesheet when the image built them (sizeup/web/bundle.py); ?bundle=0: the files
                return self._static("cad.html", bundled=("bundle", "0") not in parse_qsl(url.query))
            if path in ("/comms", "/comms.html") and cad is not None:   # Comms is the CAD's Radio view now
                return self._redirect("/cad#radio" + (f"?{url.query}" if url.query else ""))
            if path == "/api/cad/stream" and cad_b is not None:
                return self._stream(cad_b)
            if path == "/api/cad/state" and cad_b is not None and cad is not None:
                return self._state(cad_b, url.query, fresh=True)
            if roads is not None and roads.handles(path):        # the highway layers, camera snapshots (#73)
                return self._send(*self._data(path, url.query, roads.get(path, url.query, self.headers)))
            if gis is not None and gis.handles(path):            # the county GIS layers (#91)
                return self._send(*self._data(path, url.query, gis.get(path, url.query, self.headers)))
            if roadwork is not None and roadwork.handles(path):  # road projects & closures (#185)
                return self._send(*roadwork.get(path, url.query, self.headers))
            if trains is not None and trains.handles(path):      # Metro-North's trains (#131)
                return self._send(*trains.get(path, url.query, self.headers))
            if weather is not None and weather.handles(path):    # NWS alerts, conditions, radar; NOAA tides (#132)
                return self._send(*weather.get(path, url.query, self.headers))
            if aircraft is not None and aircraft.handles(path):  # aircraft near HPN (#155)
                return self._send(*aircraft.get(path, url.query, self.headers))
            if vessels is not None and vessels.handles(path):    # AIS vessels (sizeup/vessels.py)
                return self._send(*vessels.get(path, url.query, self.headers))
            if path == "/api/cad/health" and station_health is not None:
                if cad is not None and (no := cad.read_refused(path, self.who)) is not None:
                    return self._send(*no)
                return self._send(200, json.dumps(station_health.panel(), separators=(",", ":"), default=str).encode(),
                                  "application/json")
            if path == "/api/cad/health/copies" and station_health is not None:
                if cad is not None and (no := cad.read_refused(path, self.who)) is not None:
                    return self._send(*no)
                return self._send(200, json.dumps(station_health.copies(), separators=(",", ":")).encode(),
                                  "application/json", {"Cache-Control": "no-store"})
            if path == "/api/cad/health/carriers" and station_health is not None:
                if cad is not None and (no := cad.read_refused(path, self.who)) is not None:
                    return self._send(*no)
                return self._send(200, json.dumps(station_health.carriers(), separators=(",", ":")).encode(),
                                  "application/json", {"Cache-Control": "no-store"})
            if path in ("/api/cad/perf", "/api/cad/perf/profile", MEM_PATH) and perf is not None:     # #425, admins only
                if cad is not None and (no := cad.read_refused(path, self.who)) is not None:
                    return self._send(*no)
                if path == MEM_PATH:                     # what grows in memory (sizeup/memdiag.py)
                    out = memdiag.DIAG.status()
                elif path == "/api/cad/perf":
                    out = perf.snapshot()
                else:
                    out = perf.last_profile or {"error": "no profile yet"}
                    if ("format", "folded") in parse_qsl(url.query):
                        return self._send(200, (out.get("folded") or "").encode() + b"\n", "text/plain; charset=utf-8",
                                          {"Cache-Control": "no-store"})
                return self._send(200, json.dumps(out, separators=(",", ":")).encode(), "application/json",
                                  {"Cache-Control": "no-store"})
            if path == ADAPTER_PASSWORD and adapter_password is not None and cad is not None:
                if self.who is None:
                    return self._send(403, b'{"error":"sign in"}', "application/json")
                if (no := cad.read_refused(path, self.who)) is not None:
                    return self._send(*no)
                return self._send(200, json.dumps(adapter_password.status(cad.cad.store), separators=(",", ":")).encode(),
                                  "application/json", {"Cache-Control": "no-store"})
            if path.startswith("/api/cad/preplan/docs/") and path.endswith(("/file", "/plan")) and cad is not None:
                return self._doc_file(path, url.query)
            if path == prefs_mod.PATH and cad is not None and not station_ui:    # the caller's own choices (#823)
                return self._send(*prefs_mod.http_get(cad.cad.prefs, self.who))
            if path.startswith("/api/cad/") and cad is not None:
                return self._send(*self._data(path, url.query, cad.get(path, url.query, self.who)))
            if path.startswith("/static/"):
                return self._static(path[len("/static/"):], url.query)
            if path == "/api/scene":
                return self._send(200, scene, "application/json", {"ETag": etag_of(scene), "Cache-Control": REVALIDATE})
            if path == "/api/state":
                return self._state(b, url.query)
            if path == "/api/stream":
                return self._stream(b)
            if path == "/api/reception" and reception is not None:
                # the reception tests (#410): their state, history and sample list; admins only, never in /api/state
                if cad is not None and (no := cad.read_refused(path, self.who)) is not None:
                    return self._send(*no)
                rx = reception[2]()
                with sourcekeys.request_context(self.who):
                    seen = sourcekeys.may_see_context()
                if isinstance(rx, dict) and not seen:
                    # The numbers of a test (decode rate, signal, counts, history) carry no content and show where
                    # the test is run. The captured calls are another system's audio (#419): their list (talkgroup,
                    # time, id) only to a signed-in person, i.e. from the hub; here only how many are kept.
                    rx = dict(rx, samples=[], samples_kept=len(rx.get("samples") or []), samples_at="hub")
                return self._send(200, json.dumps({"reception": rx}, separators=(",", ":"), default=str).encode(),
                                  "application/json", {"Cache-Control": "no-store"})
            if path == "/api/reception/sample" and reception is not None:
                # a call a reception test captured (#410): admins only, never cached, gone after its minutes
                if cad is not None and (no := cad.read_refused(path, self.who)) is not None:
                    return self._send(*no)
                with sourcekeys.request_context(self.who):
                    seen = sourcekeys.may_see_context()
                if not seen:        # another system's audio: a verified, signed-in person only (#419): from the hub
                    return self._send(403, b'{"error":"listen to a captured call from the hub (signed in)"}',
                                      "application/json", {"Cache-Control": "no-store"})
                wav = reception[1](dict(parse_qsl(url.query)).get("id", ""))
                return (self._send(200, wav, "audio/wav", {"Cache-Control": "no-store"}) if wav
                        else self._send(404, b"no such sample\n", "text/plain"))
            if path.startswith("/api/live/") and live is not None:
                return self._live_get(path, url.query)
            if path.startswith("/api/audio/") and path.endswith(".wav"):
                cid = path[len("/api/audio/"):-4]
                with sourcekeys.request_context(self.who):
                    hidden = clip_context is not None and not sourcekeys.may_see_context() and clip_context(cid)
                wav = None if hidden else clip(cid)     # another system's audio: a signed-in person only (#419)
                rng = (self.headers.get("Range") or "").strip().replace(" ", "")
                if wav and perf is not None and self.command == "GET" and rng in ("", "bytes=0-"):
                    try:                                # (#986: its first fetch, from its air start; never a HEAD
                        perf.lag.fetched(cid)           # or a range probe such as Safari's bytes=0-1)
                    except Exception:  # noqa: BLE001 - a measurement, never in the audio's way
                        pass
                if not wav:
                    return self._send(404, b"no such clip\n", "text/plain")
                # a byte range (Range: bytes=a-b): without it a browser can't seek in the clip, so a clip played from
                # where live stopped (fix/live-lapse) or a page from its voice (#t=) would always play from its start
                try:
                    part = byte_range(rng, len(wav))
                except Exception:  # noqa: BLE001 - a Range this can't read is ignored: the whole clip
                    part = None
                if part is None:
                    return self._send(200, wav, "audio/wav", {"Accept-Ranges": "bytes"})
                if part == ():
                    return self._send(416, b"", "audio/wav", {"Content-Range": f"bytes */{len(wav)}"})
                lo, hi = part
                return self._send(206, wav[lo:hi + 1], "audio/wav",
                                  {"Accept-Ranges": "bytes", "Content-Range": f"bytes {lo}-{hi}/{len(wav)}"})
            if path == "/healthz":
                if health_fn is not None:
                    try:
                        more = health_fn()
                    except Exception as e:  # the health check never fails on a detail
                        more = {"loading_error": type(e).__name__}
                    return self._send(200, health[:-1] + b"," + json.dumps(more, separators=(",", ":"))[1:].encode()
                                      if more else health, "application/json")
                return self._send(200, health, "application/json")
            if path.startswith("/api/station/") and station is not None:
                return self._send(*station.handle("GET", path, url.query, self.headers, None))
            if path == "/api/station-mode":
                if station is not None:
                    return self._send(409, hub_says, "application/json")
                if station_mode is not None:
                    return self._send(200, json.dumps(station_mode.state()).encode(), "application/json")
            self._send(404, b"not found\n", "text/plain")

        def _body(self, limit: int, total_s: float | None = None) -> bytes | None:
            """The request body, or None when it's missing a length or bigger than limit. Fewer bytes than its
            Content-Length (the client went away, or stalled): never handed on, answered 408 (_Incomplete)."""
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            return self._read(n, total_s) if 0 <= n <= limit else None

        def _body_into(self, f, n: int, read_s: float, total_s: float, pace: float = 0.0, grace_s: float = 0.0) -> bool:
            """n bytes of the body into the file f as they arrive; False when the client stalls or stops short, or (after
            grace_s) has sent fewer than pace bytes for each second since."""
            before = self.connection.gettimeout()
            start, got = time.monotonic(), 0
            end = start + total_s
            try:
                while got < n:
                    now = time.monotonic()
                    if (left := end - now) <= 0 or got < pace * (now - start - grace_s):
                        return False
                    self.connection.settimeout(min(read_s, left))
                    b = self.rfile.read1(min(65536, n - got))
                    if not b:
                        return False
                    f.write(b)
                    got += len(b)
                    self.unread -= len(b)
                return True
            except (TimeoutError, OSError):
                return False
            finally:
                try:
                    self.connection.settimeout(before)
                except OSError:
                    pass

        def _app_body(self):
            """What /api/v1 reads a body with: read(limit) -> bytes, and read.into(file, n, ...) for a large one."""
            def read(limit: int):
                return self._body(limit, APP_BODY_S)
            read.into = self._body_into
            return read

        def _read(self, n: int, total_s: float | None = None) -> bytes:
            """n bytes of the body (n <= what the caller allows): all of them, or 408 {error: incomplete_body} and a
            line in the log (the path and the byte counts only), never a short body for a handler to call bad JSON (a
            400 is a refusal for good to a station: it would set its event aside, sizeup/cloud/station.py _rejected;
            408 it sends again unchanged). A caller that reads less than the Content-Length passes what it wants."""
            before = self.connection.gettimeout()
            parts, got = [], 0
            end = None if total_s is None else time.monotonic() + total_s
            try:
                self.connection.settimeout(BODY_READ_S)
                while got < n:                     # (a read that times out keeps what came before it, to be counted)
                    if end is not None:
                        if (left := end - time.monotonic()) <= 0:
                            break
                        self.connection.settimeout(left)
                    b = self.rfile.read1(min(65536, n - got))
                    if not b:
                        break
                    parts.append(b)
                    got += len(b)
            except (TimeoutError, OSError):
                pass
            finally:
                try:
                    self.connection.settimeout(before)
                except OSError:
                    pass
            data = b"".join(parts)
            self.unread -= len(data)
            if len(data) < n:
                msg = f"incomplete upload: {urlsplit(self.path).path} got {len(data)} of {n} bytes"
                (access_log or (lambda m: print(m, flush=True)))(msg)
                self.close_connection = True
                self._send(408, b'{"error":"incomplete_body"}', "application/json")
                raise _Incomplete
            return data

        def do_HEAD(self) -> None:
            """What GET would answer, without the body. Netskope's browser isolation checks a page with HEAD before
            loading it; it got 501 here (ECC workstation, 2026-10-08). Not the station API: a GET there does things
            (the job poll hands each waiting job out once; any route marks the station seen), so a HEAD (a probe, a
            proxy's health check) gets 405 and no handler runs. Every other GET is a read (the streams stop after
            their headers on HEAD; /api/v1 counts a HEAD as a read)."""
            if urlsplit(self.path).path.startswith("/api/station/"):
                self.close_connection = True
                return self._send(405, b'{"error":"GET or POST, not HEAD"}', "application/json", {"Allow": "GET, POST"})
            self.do_GET()

        def _other_method(self) -> None:
            """PUT, PATCH, DELETE, OPTIONS: nothing serves them but /api/v1, which answers in its own error shape (a
            405 or 404 today), and PUT /api/me/prefs/<ns> (#823). Every other path gets the same 501 as before
            (http.server's own answer)."""
            url = urlsplit(self.path)
            if (self.command == "PUT" and url.path.startswith(prefs_mod.PATH + "/") and cad is not None
                    and not station_ui):
                return self._put_prefs(url.path)
            if not v1.handles(url.path):
                return self.send_error(HTTPStatus.NOT_IMPLEMENTED, f"Unsupported method ({self.command!r})")
            if gate.refuse(write=True):
                return self._updating()
            gate.enter()                     # as do_POST: drained for, fenced, counted (#581)
            try:
                self._fenced(lambda: self._other_v1(url.path, url.query))
            finally:
                gate.leave()
                if perf is not None:
                    self._account()

        def _other_v1(self, path: str, query: str) -> None:
            self.close_connection = True     # a refused request's body is left unread
            if self._admit(path):
                self._v1(path, query, self._app_body())

        do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _other_method

        def _put_prefs(self, path: str) -> None:
            """PUT /api/me/prefs/<ns> (#823): the signed-in person's own; refused from another site (#307) and, as a
            POST is, while the hub hands over (503: the page sends it again)."""
            if gate.refuse(write=True):
                return self._updating()
            gate.enter()
            try:
                self._fenced(lambda: self._put_prefs_now(path))
            finally:
                gate.leave()
                if perf is not None:
                    self._account()

        def _put_prefs_now(self, path: str) -> None:
            if not self._admit(path):
                return
            if why := cross_site(self.headers):
                self.close_connection = True     # the body is left unread
                return self._send(403, json.dumps({"error": why}).encode(), "application/json")
            if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
                self.close_connection = True
                return self._send(415, b'{"error":"a JSON body (application/json)"}', "application/json")
            length = self.headers.get("Content-Length")
            if self.headers.get("Transfer-Encoding") or length is None or not length.strip().isdigit():
                self.close_connection = True     # a body this server can't measure: never read
                return self._send(411 if length is None else 400, b'{"error":"Content-Length"}', "application/json")
            raw = self._body(prefs_mod.MAX_BODY)
            if raw is None:
                self.close_connection = True     # too big: left unread
            self._send(*prefs_mod.http_put(cad.cad.prefs, self.who, path, raw, self.headers.get("X-Sizeup-Person")))

        def _post(self) -> None:
            path = urlsplit(self.path).path
            if not self._admit(path):
                return
            if same_origin_only and (why := cross_site(self.headers)):
                self.close_connection = True     # the body is left unread
                return self._send(403, json.dumps({"error": why}).encode(), "application/json")
            if path.startswith("/api/station/") and station is not None:
                code, body, ctype = station.handle("POST", path, "", self.headers, self._body)
                if code >= 400:              # the body may be unread (a refused token): don't reuse the connection
                    self.close_connection = True
                return self._send(code, body, ctype)
            if path == "/api/live/want" and live is not None:
                return self._live_want()
            if v1.handles(path):
                self.close_connection = True     # a refused POST's body is left unread (the sign-in reads its own)
                return self._v1(path, urlsplit(self.path).query, self._app_body())
            if cad_refused("POST", path):
                self.close_connection = True     # the body is left unread
                return self._send(409, station_says(), "application/json")
            if path == "/api/cad/perf/profile" and perf is not None:
                return self._profile(path)
            if path == MEM_PATH and perf is not None:
                return self._mem(path)
            if path == HEALTH_DISMISS and station is not None and cad is not None and hasattr(station, "dismiss_rejected"):
                return self._health_dismiss(path)
            if path == ADAPTER_PASSWORD and adapter_password is not None and cad is not None:
                return self._adapter_password(path)
            if path == "/api/cad/preplan/docs" and cad is not None:
                return self._upload_doc(path)
            if path.startswith("/api/cad/") and cad is not None:
                limit = MAX_CAD_BODY
                if path in (COMMON_PLACES_PATH, HYDRANT_IMPORT_PATH):   # a spreadsheet: admins, checked first
                    if self.who is not None and (refused := cad.permit(path, self.who, client=self._client())):
                        self.close_connection = True    # the body is left unread
                        return self._send(*refused)
                    limit = MAX_COMMON_PLACES_BODY if path == COMMON_PLACES_PATH else MAX_HYDRANT_IMPORT_BODY
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = -1
                if not 0 <= n <= limit:
                    return self._send(400, b'{"error":"bad or too large body (%d KB max)"}' % (limit // 1024),
                                      "application/json")
                return self._send(*cad.post(path, self._read(n), self.who, self._client()),
                                  {"Cache-Control": "no-store"} if path in ("/api/cad/stations", "/api/cad/stt-workers")
                                  else None)   # a new token
            if path not in BODY_TIERED and self.who is not None and cad is not None and (
                    refused := cad.permit(path, self.who, client=self._client())):
                self.close_connection = True     # the body is left unread
                return self._send(*refused)
            if path == "/api/talkgroup" and set_talkgroup is not None:
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self._read(min(n, 1024)) or b"{}")
                    if refused := self._permit_body(path, body):       # Main is the app tier's, the switches the platform's
                        return self._send(*refused)
                    # the switches beside the tier (only when sent: a setter from before them takes five arguments)
                    sw = {k: body[k] for k in ("transcribe", "alerts") if body.get(k) is not None}
                    if any(not isinstance(v, bool) for v in sw.values()):
                        raise ValueError("transcribe / alerts: true or false")
                    if sw and body.get("tier") is not None:     # never the tier silently over the switches
                        from sizeup import tiers as _tiers
                        raise ValueError(_tiers.BOTH)
                    if body.get("tier") is not None or body.get("system") or body.get("source"):
                        # another P25 system's talkgroup (#409): {"source": "p25:<system>:<tg>"} or {"tg", "system"}
                        from sizeup import sourcekeys as _sources
                        got = _sources.parse(str(body["source"])) if body.get("source") else (
                            str(body.get("system") or ""), int(body["tg"]))
                        if got is None:
                            raise ValueError("source: p25:<system>:<talkgroup>")
                        tier = body.get("tier")
                        # (the county's too: its system says it is the county's even where the number is also
                        # another system's; the hub sends it bare to a station from before #409)
                        err = set_talkgroup(got[1], body.get("record"), body.get("main"),
                                            None if tier is None else str(tier), got[0], **sw)
                    else:
                        err = set_talkgroup(int(body["tg"]), body.get("record"), body.get("main"),
                                            **(dict(tier=None, system="", **sw) if sw else {}))
                except (ValueError, KeyError, TypeError) as e:
                    err = f"bad request: {e}"
                if err:
                    return self._send(400, json.dumps({"error": err}).encode(), "application/json")
                self._did(path, body)
                return self._send(200, b'{"ok":true}', "application/json")
            if path == "/api/talkgroup-group" and set_talkgroup_group is not None:
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self._read(min(n, 1024)) or b"{}")
                    if refused := self._permit_body(path, body):
                        return self._send(*refused)
                    err = set_talkgroup_group(str(body["group"]), body.get("record"), body.get("main"))
                except (ValueError, KeyError, TypeError) as e:
                    err = f"bad request: {e}"
                if err:
                    return self._send(400, json.dumps({"error": err}).encode(), "application/json")
                self._did(path, body)
                return self._send(200, b'{"ok":true}', "application/json")
            if path == "/api/mode" and set_mode is not None:
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self._read(min(n, 1024)) or b"{}")
                    sdr_arg = str(body["sdr"]) if body.get("sdr") else None
                    # "confirm": a fire job's dongle given to another P25 system's job, said twice (#409)
                    err = (set_mode(str(body["mode"]), sdr_arg, confirm=True) if body.get("confirm") is True
                           else set_mode(str(body["mode"]), sdr_arg))
                except (ValueError, KeyError, TypeError) as e:
                    err = f"bad request: {e}"
                if err:
                    return self._send(400, json.dumps({"error": err}).encode(), "application/json")
                self._did(path, body)
                return self._send(200, b'{"ok":true}', "application/json")
            if path == "/api/airband-ab" and airband_ab is not None:
                # #275: an on-air A/B of an airband dongle, rtl_fm against the channelizer (tools/airband_ab.py)
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self._read(min(n, 1024)) or b"{}")
                    err = airband_ab(str(body["channel"]), float(body.get("minutes", 60)), float(body.get("phase_s", 300)))
                except (ValueError, KeyError, TypeError) as e:
                    err = f"bad request: {e}"
                if err:
                    return self._send(400, json.dumps({"error": err}).encode(), "application/json")
                self._did(path, body)
                return self._send(200, b'{"ok":true}', "application/json")
            if path == "/api/reception" and reception is not None:
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self._read(min(n, 2048)) or b"{}")
                    err = reception[0](body, getattr(self.who, "email", "") or "")
                except (ValueError, KeyError, TypeError) as e:
                    err = f"bad request: {e}"
                if err:
                    if self.who is not None and cad is not None and getattr(self.who, "email", ""):
                        cad.refused(path, self.who, str(err)[:160], self._client())      # a refused attempt: logged too
                    return self._send(400, json.dumps({"error": err}).encode(), "application/json")
                self._did(path, body)
                return self._send(200, b'{"ok":true}', "application/json")
            if path == "/api/adsb-receiver" and set_adsb is not None:
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self._read(min(n, 1024)) or b"{}")
                    if not isinstance(body, dict) or not isinstance(body.get("sdr", ""), str):
                        raise ValueError("{sdr: the dongle's serial, or \"\" for none, confirm: true}")
                    err = None if body.get("confirm") is True else \
                        "confirm: true (naming or unnaming the ADS-B dongle stops or frees a radio)"
                    err = err or set_adsb(body.get("sdr", ""))
                except (ValueError, TypeError) as e:
                    err = f"bad request: {e}"
                if err:
                    return self._send(400, json.dumps({"error": err}).encode(), "application/json")
                self._did(path, body)
                return self._send(200, b'{"ok":true}', "application/json")
            if path == "/api/antenna-groups" and set_groups is not None:
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self._read(min(n, 16384)) or b"{}")
                    if not isinstance(body, dict) or not isinstance(body.get("groups"), list):
                        raise ValueError("{groups: [{name, sdrs, jobs}]}")
                    # "confirm": the station's ask as the person confirmed it, word for word (a changed one is refused)
                    if body.get("confirm") is not None and not isinstance(body.get("confirm"), str):
                        raise ValueError("confirm: the text of the ask that was confirmed")
                    err = set_groups(body["groups"], confirm=body["confirm"][:1000]) if body.get("confirm") else \
                        set_groups(body["groups"])
                except (ValueError, TypeError) as e:
                    err = f"bad request: {e}"
                if err:
                    return self._send(400, json.dumps({"error": err}).encode(), "application/json")
                self._did(path, body)
                return self._send(200, b'{"ok":true}', "application/json")
            if path == "/api/sdr-replace" and replace_sdr is not None:
                # a gone dongle's jobs to a new one (sizeup/radio/replace.py): Health's / the console's Use it, Not now,
                # or a gone dongle out of its antenna group
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self._read(min(n, 1024)) or b"{}")
                    if not isinstance(body, dict) or not isinstance(body.get("missing"), str) \
                            or not isinstance(body.get("new", ""), str) or body.get("action", "use") not in ("use", "not_now", "drop"):
                        raise ValueError("{missing: serial, new?: serial, action?: use | not_now | drop}")
                    act = body.get("action", "use")
                    if act == "use" and not body.get("new"):
                        raise ValueError("new: the new dongle's serial")
                    said = swap_audit(cad, body["missing"])     # (what the station offered, before it goes)
                    err = replace_sdr(body["missing"][:64], body.get("new", "")[:64], act)
                except (ValueError, TypeError) as e:
                    err = f"bad request: {e}"
                if err:
                    return self._send(400, json.dumps({"error": err}).encode(), "application/json")
                if self.who is not None and cad is not None:
                    cad.did(path, self.who, body, said, self._client())
                return self._send(200, b'{"ok":true}', "application/json")
            if path == "/api/retranscribe" and retranscribe is not None:
                # {"ids": ["307-...", ...]} re-runs those; {"all": true} every recording still on disk
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self._read(min(n, 65536)) or b"{}")
                    ids = None if body.get("all") else [str(i) for i in body["ids"]][:2000]
                    with sourcekeys.request_context(self.who):
                        hidden = (ids is not None and clip_context is not None and not sourcekeys.may_see_context()
                                  and any(clip_context(i) for i in ids))
                    if hidden:                   # another P25 system's transmission (#419): a signed-in person only
                        return self._send(403, b'{"error":"sign in to re-run that transmission"}', "application/json")
                    queued = retranscribe(ids)
                except (ValueError, KeyError, TypeError, AttributeError) as e:
                    return self._send(400, json.dumps({"error": f"bad request: {e}"}).encode(), "application/json")
                self._did(path, body)
                return self._send(200, json.dumps({"queued": queued}).encode(), "application/json")
            if path == "/api/sources/reset" and (station is not None or station_mode is not None):
                # an incident source's reset() (#301): on the hub a platform admin's (cad.permit above: WRITES), sent to
                # the station as a job; on the station, sudo sizeup-station adapter reset. JSON with X-Sizeup-Action:
                # reset only (a page elsewhere can't send that without a CORS preflight), one per source per 5 min.
                ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if ctype != "application/json" or self.headers.get("X-Sizeup-Action") != "reset":
                    self.close_connection = True
                    return self._send(400, b'{"error":"JSON with X-Sizeup-Action: reset only"}', "application/json")
                raw = self._body(1024)
                try:
                    body = json.loads(raw or b"{}") if raw is not None else None
                    if not isinstance(body, dict):
                        raise ValueError("a JSON object, at most 1 KB")
                    src = str(body.get("source") or "").strip()
                    if src and not SOURCE_ID.fullmatch(src):
                        raise ValueError("source: a source id")
                except ValueError as e:
                    return self._send(400, json.dumps({"error": str(e)}).encode(), "application/json")
                if station is not None and cad is not None and body.get("confirm_refused") is not True:
                    # the hub's Reset keeps the refused SSM versions (the private adapter), but while there are any it is one
                    # more log-on on a shared account: an explicit confirm
                    from sizeup.cloud.adapterpass import station_sources
                    refused = max([s["refused"] for s in station_sources(cad.cad.store) if not src or s["source"] == src]
                                  + [0])
                    if refused:
                        return self._send(409, json.dumps({"error": f"{refused} password version(s) refused in 24 h: confirm",
                                                           "refused": refused}).encode(), "application/json")
                if (wait_s := reset_limit.take(src)) > 0:
                    return self._send(429, json.dumps({"error": f"reset again in {wait_s / 60:.0f} min (one per 5 min)"})
                                      .encode(), "application/json")
                try:
                    if station is not None and hasattr(station, "reset_source"):
                        out = station.reset_source(src, getattr(self.who, "email", "") or "")
                    elif station_mode is not None:
                        out = station_mode.sources_reset(body)
                    else:
                        reset_limit.finish(src, False)
                        return self._send(404, b'{"error":"not here"}', "application/json")
                except ValueError as e:
                    reset_limit.finish(src, False)
                    return self._send(400, json.dumps({"error": str(e)}).encode(), "application/json")
                except RuntimeError as e:            # (StationOffline too): the station couldn't
                    reset_limit.finish(src, False)
                    return self._send(503, json.dumps({"error": str(e)[:300]}).encode(), "application/json")
                except BaseException:
                    reset_limit.finish(src, False)
                    raise
                reset_limit.finish(src, True, [x.split(":", 1)[0] for x in str(out.get("result") or "").split("; ")])
                self._did(path, body)
                return self._send(200, json.dumps(out).encode(), "application/json")
            if path in ("/api/station-mode", "/api/station-mode/test") and (station is not None or station_mode is not None):
                raw = self._body(4096)
                if station is not None:
                    self.close_connection = True
                    return self._send(409, hub_says, "application/json")
                try:
                    body = json.loads(raw or b"{}") if raw is not None else None
                    if not isinstance(body, dict):
                        raise ValueError("a JSON object, at most 4 KB")
                    out = station_mode.test(body) if path.endswith("/test") else station_mode.set(body)
                except ValueError as e:
                    return self._send(400, json.dumps({"error": str(e)}).encode(), "application/json")
                self._did(path, body)
                return self._send(200, json.dumps(out).encode(), "application/json")
            if path.startswith("/api/incident/") and path.endswith("/close"):
                # removed (the monitor's "Paged incident" card): kept so an old page gets a clear answer; the permission
                # check (cad/api.py WRITES: dispatch) has run before this
                return self._send(410, b'{"error":"removed; nothing to close"}', "application/json")
            self._send(404, b"not found\n", "text/plain")

        def _permit_body(self, path: str, body) -> tuple | None:
            """cad.permit for a route whose tier depends on what the body sets (rbac.BODY_ROUTES: talkgroup Main is
            app, record / tier / transcribe / alerts platform); a body that isn't an object is the higher tier."""
            if self.who is None or cad is None:
                return None
            return cad.permit(path, self.who, body if isinstance(body, dict) else {}, client=self._client())

        def _mem(self, path: str) -> None:
            """POST /api/cad/perf/mem {"do": "start"|"snap"|"stop"} (sizeup/memdiag.py): an admin's. snap answers with
            the diff against the snapshot before it (file:line, type names and numbers only)."""
            raw = self._body(1024)
            try:
                body = json.loads(raw or b"{}") if raw is not None else None
                if not isinstance(body, dict) or body.get("do") not in ("start", "snap", "stop"):
                    raise ValueError('{"do": "start", "snap" or "stop"}')
            except (ValueError, TypeError) as e:
                self.close_connection = True
                return self._send(400, json.dumps({"error": f"bad request: {e}"}).encode(), "application/json")
            if self.who is not None and cad is not None and (refused := cad.permit(path, self.who, body, client=self._client())):
                return self._send(*refused)
            self._did(path, {"do": body["do"]})
            out = getattr(memdiag.DIAG, body["do"])()
            return self._send(400 if "error" in out else 200, json.dumps(out, separators=(",", ":")).encode(),
                              "application/json", {"Cache-Control": "no-store"})

        def _profile(self, path: str) -> None:
            """POST /api/cad/perf/profile (#425): an admin's, one at a time, a rest after each (sizeup/perf.py). The
            answer waits for it up to PROFILE_WAIT_S (a proxy in front gives up at 100 s); longer: 202, then GET."""
            from sizeup.perf import PROFILE_HZ, PROFILE_S, Busy, TooSoon
            raw = self._body(1024)
            try:
                body = json.loads(raw or b"{}") if raw is not None else None
                if not isinstance(body, dict):
                    raise ValueError("a JSON object, at most 1 KB")
                seconds, hz = float(body.get("seconds", PROFILE_S)), float(body.get("hz", PROFILE_HZ))
            except (ValueError, TypeError) as e:
                self.close_connection = True
                return self._send(400, json.dumps({"error": f"bad request: {e}"}).encode(), "application/json")
            if self.who is not None and cad is not None and (refused := cad.permit(path, self.who, body, client=self._client())):
                return self._send(*refused)
            try:
                p = perf.profile_start(seconds, hz)
            except Busy as e:
                return self._send(409, json.dumps({"error": str(e), "running": True}).encode(), "application/json")
            except TooSoon as e:
                return self._send(429, json.dumps({"error": str(e), "retry_s": round(e.retry_s)}).encode(), "application/json",
                                  {"Retry-After": str(max(1, round(e.retry_s)))})
            except ValueError as e:
                return self._send(400, json.dumps({"error": str(e)}).encode(), "application/json")
            self._did(path, p)
            out = perf.profile_wait(p["seconds"] + 5) if body.get("wait", True) and p["seconds"] <= PROFILE_WAIT_S else None
            if out is None:
                return self._send(202, json.dumps({"running": True, **p}).encode(), "application/json")
            self._send(200, json.dumps(out, separators=(",", ":")).encode(), "application/json", {"Cache-Control": "no-store"})

        def _health_dismiss(self, path: str) -> None:
            """POST /api/cad/health/dismiss {kind} (platform admins: cad.permit, WRITES; JSON with X-Sizeup-Action: dismiss
            only): Health's Dismiss on "Station event rejected by hub: <kind>" (or a late alarm). The station drops its
            stuck and late events of that kind (a quarantine_dismiss call); audited on the hub (Hub.dismiss_rejected)."""
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json" or self.headers.get("X-Sizeup-Action") != "dismiss":
                self.close_connection = True
                return self._send(400, b'{"error":"JSON with X-Sizeup-Action: dismiss only"}', "application/json")
            if self.who is not None and (refused := cad.permit(path, self.who, client=self._client())):
                self.close_connection = True     # the body is left unread
                return self._send(*refused)
            raw = self._body(1024)
            try:
                body = json.loads(raw or b"{}") if raw is not None else None
                if not isinstance(body, dict):
                    raise ValueError("a JSON object, at most 1 KB")
                out = station.dismiss_rejected(str(body.get("kind") or ""), getattr(self.who, "email", "") or "")
            except ValueError as e:
                return self._send(400, json.dumps({"error": str(e)}).encode(), "application/json")
            except RuntimeError as e:            # (StationOffline too): the station couldn't
                return self._send(503, json.dumps({"error": str(e)[:300]}).encode(), "application/json")
            self._did(path, body)
            self._send(200, json.dumps(out).encode(), "application/json")

        def _adapter_password(self, path: str) -> None:
            """POST /api/cad/adapter-password: an admin's new station adapter password, written to SSM (write-only).
            Who, the header and the length are checked before a byte of the body is read; the body is read into a
            bytearray, overwritten once parsed (best effort: Python can't wipe the strings it made); the values go on
            as Hidden and every reference is dropped at the end of the request. Every answer and log line here is fixed
            text or AWS's error code: never the body, never an exception's text."""
            from sizeup.cloud.adapterpass import Hidden, SaveRefused

            def no(code: int, msg: str, **more) -> None:
                self.close_connection = True
                return self._send(code, json.dumps({"error": msg, **more}).encode(), "application/json",
                                  {"Cache-Control": "no-store"})
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json" or self.headers.get("X-Sizeup-Action") != "adapter-password":
                return no(400, "JSON with X-Sizeup-Action: adapter-password only")
            if self.who is None:                  # never without a verified person (Cloudflare Access)
                return no(403, "sign in")
            if (refused := cad.permit(path, self.who, client=self._client())):
                self.close_connection = True      # (the body, unread)
                return self._send(*refused)
            try:
                n = int(self.headers.get("Content-Length") or "")
            except ValueError:
                n = -1
            if not 0 < n <= ADAPTER_PASSWORD_BODY:
                return no(400, "Bad or too large body")
            raw = bytearray(n)
            new = again = None
            try:
                view, got = memoryview(raw), 0
                while got < n:
                    k = self.rfile.readinto(view[got:])
                    if not k:
                        break
                    got += k
                    self.unread -= k
                view.release()
                if got != n:
                    return no(400, "Bad body")
                try:
                    body = json.loads(raw)
                except (ValueError, UnicodeDecodeError):
                    return no(400, "Bad JSON")
                finally:
                    raw[:] = bytes(len(raw))
                if not isinstance(body, dict) or not isinstance(body.get("password"), str) \
                        or not isinstance(body.get("again"), str):
                    return no(400, "Bad request")
                new, again = Hidden(body.pop("password")), Hidden(body.pop("again"))
                confirm = body.get("confirm") is True
                body.clear()
                email = getattr(self.who, "email", "") or ""
                try:
                    operator = cad.cad.settings.standing(email)["operator"] if email else ""
                except Exception:  # noqa: BLE001
                    operator = ""
                try:
                    out = adapter_password.save(new, again, confirm, email, operator, cad.cad.store)
                except SaveRefused as e:           # (its text is fixed: adapterpass.py)
                    if e.status in (409, 429):
                        cad.refused(path, self.who, str(e), self._client())
                    extra = {"wait_s": round(e.wait_s)} if e.wait_s else {}
                    if e.maybe_saved:
                        extra["maybe_saved"] = True
                    return self._send(e.status, json.dumps({"error": str(e), **extra}).encode(), "application/json",
                                      {"Cache-Control": "no-store"})
            except fence_mod.FencedWrite:   # the audit refused (not the leader any more, #509): 503 (_fenced), never
                raise                       # a quiet "Failed"; SSM's own last-modified still counts for the gap
            except Exception as e:  # noqa: BLE001 - never its text (a value could be in it)
                print(f"adapter password: save failed: {type(e).__name__}", flush=True)
                return no(500, "Failed")
            finally:
                for h in (new, again):
                    if h is not None:
                        h.drop()
                new = again = None
            cad.did(path, self.who, {}, out, self._client())
            return self._send(200, json.dumps({"ok": True, **out}).encode(), "application/json", {"Cache-Control": "no-store"})

        def _stream(self, b: Broadcaster) -> None:
            """SSE: the whole state first (or, with an id from this boot, only what changed since: Last-Event-ID
            when EventSource reconnects, ?since= when the page already has the state from a GET), then each push's changed sections (Broadcaster), each with its id. Nothing
            changed but the clock: {"_delta":1,"time":...}, so the page knows the stream is alive.
            gzip (a browser that takes it): one gzip stream, each event its own sync-flushed deflate blocks, compressed
            once per push for every page that is at the same place (Broadcaster.event)."""
            self.answered = True
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store, no-transform")
            self.send_header("X-Accel-Buffering", "no")       # proxies: pass events through, don't buffer
            self.send_header("Connection", "close")
            z = bool(stream_gzip and accepts_gzip(self.headers))
            if z:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.end_headers()
            self.close_connection = True
            if self.command == "HEAD":
                return
            if perf is not None:              # #425: a stream lives for hours; its CPU is counted apart from the requests'
                threading.current_thread().name = "http-stream"
            b.stats.stream(1)
            since = b.since(self.headers.get("Last-Event-ID")
                            or next((v for k, v in parse_qsl(urlsplit(self.path).query) if k == "since"), None))
            try:
                # Reconnect after 2 s; and 2 KB of comment so proxies that hold a response until they
                # have "enough" of it pass the first event straight on (pages also poll if this fails).
                # Gzipped, 2 KB of spaces would shrink to nothing: random hex instead.
                hello = b"retry: 2000\n:" + (secrets.token_hex(1024).encode() if z else b" " * 2048) + b"\n\n"
                self.wfile.write(GZIP_HEAD + deflate_segment(hello) if z else hello)
                last = None                       # the event this page got last: the next one compressed against it
                b.first()
                while not b.stopped:
                    snap = b.snapshot()
                    data = b.event(snap, since, z, last)
                    self.wfile.write(data)
                    self.wfile.flush()
                    b.stats.event(len(data), since is None)
                    last, since = (snap[0], since), snap[0]
                    b.wait(since)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass
            finally:
                b.stats.stream(-1)

        def _static(self, rel: str, query: str = "", bundled: bool = True) -> None:
            a = assets.get(rel, bundled)
            if a is None:
                return self._send(404, b"not found\n", "text/plain")
            v = next((x for k, x in parse_qsl(query) if k == "v"), "")
            cc = IMMUTABLE if v and v == a["version"] else REVALIDATE      # an old version asked for: this one, not kept
            gz = assets.gz(a) if len(a["body"]) >= GZIP_MIN and compressible(a["ctype"]) and accepts_gzip(self.headers) else None
            self._send(200, a["body"], a["ctype"], {"ETag": a["etag"], "Cache-Control": cc}, gz=gz)

    Handler.v1 = v1                  # (WebServer.drain: the change log's last batch is written)
    return Handler


# /reauth/start (#818): the Access app cookie (sizeup/cloud/access.py COOKIE) dropped, so the edge signs in again
DROP_ACCESS_COOKIE = "CF_Authorization=; Path=/; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Secure; HttpOnly; SameSite=None"
BODY_TIERED = rbac.BODY_ROUTES     # POSTs whose tier is told by the body: permitted inside their handler (_permit_body)
ADAPTER_PASSWORD = "/api/cad/adapter-password"
ADAPTER_PASSWORD_BODY = 65536   # two values of at most 4 KB each, JSON-escaped
PROFILE_WAIT_S = 60.0   # POST /api/cad/perf/profile answers with the profile up to this long; longer: 202, then GET
MEM_PATH = "/api/cad/perf/mem"   # what grows in the hub's memory (sizeup/memdiag.py): admins only

LISTEN_BACKLOG = 512     # the port's queue of connections not yet accepted: an alert's phones arrive at once


def backlog_note(path: str = "/proc/sys/net/core/somaxconn") -> str:
    """"" or why the port's queue is shorter than LISTEN_BACKLOG: the kernel cuts listen() down to somaxconn without
    saying. "" too where it can't be read (not Linux)."""
    try:
        with open(path) as f:
            found = int(f.read())
    except (OSError, ValueError):
        return ""
    if found >= LISTEN_BACKLOG:
        return ""
    return f"port queue: net.core.somaxconn is {found}, under the {LISTEN_BACKLOG} asked for (a burst of phones is cut there)"


class WebServer:
    def __init__(self, host: str, port: int, scene: dict, state_fn: Callable[[], dict],
                 clip: Callable[[str], bytes | None],
                 set_mode: Callable[[str], str | None] | None = None,
                 set_talkgroup: Callable[..., str | None] | None = None,
                 set_talkgroup_group: Callable[..., str | None] | None = None,
                 retranscribe: Callable[[list[str] | None], int] | None = None, cad=None, station=None,
                 health: dict | None = None, access=None, access_log: Callable[[str], None] | None = None,
                 station_mode=None, role: str = "", roads=None, gis=None, trains=None, weather=None, station_health=None,
                 aircraft=None, roadwork=None, set_adsb=None, fence=None, health_fn: Callable[[], dict] | None = None,
                 airband_ab=None, listener=None, vessels=None, perf=None, reception=None,
                 clip_context: Callable[[str], bool] | None = None, adapter_password=None, set_groups=None,
                 replace_sdr=None,
                 mobile=None, mobile_resolver=None, live=None, mobile_auth=None):
        """listener: a socket already bound and listening on (host, port) to serve from (sizeup/app.py run_gated: the
        hub's port answered "updating" while the app was built; the connections that came meanwhile are served)."""
        self.access = access
        # every page and API call is a verified, signed-in person's (Cloudflare Access): only then does the state all
        # clients share carry another P25 system's traffic (#419, sizeup/sourcekeys.py may_see_context)
        self.access_enforced = access is not None
        self.gate = Gate(fence)
        self.station = station
        slow = lambda what: SlowBuilds(what, access_log) if access_log is not None else None     # noqa: E731 (the hub)
        self.broadcaster = Broadcaster(state_fn, slow=slow("monitor"))
        # The CAD's own state push (the whole console rebuilt and sent once a second): not on a station,
        # whose page has no CAD (role = "station": its /api/cad/stream is refused).
        self.cad_broadcaster = (Broadcaster(cad.cad.state, reuse=True, slow=slow("cad"))
                                if cad is not None and role != "station" else None)
        self.cad_api = cad
        self.perf = perf                # sizeup/perf.py Perf (the hub, #425): each request thread's CPU as it ends
        if perf is not None and self.cad_broadcaster is not None:
            perf.push_src = self.cad_broadcaster.stats       # (#1100) the push counters on the perf lines

        class Httpd(ThreadingHTTPServer):
            # connections waiting to be accepted (Python's 5 reset some when every phone reconnects at once, and the
            # console's requests wait in the same queue)
            request_queue_size = LISTEN_BACKLOG

            def process_request_thread(self, request, client_address) -> None:
                try:
                    super().process_request_thread(request, client_address)
                finally:
                    if perf is not None:
                        perf.thread_exit()

        self.httpd = Httpd((host, port), bind_and_activate=listener is None, RequestHandlerClass=make_handler(
            json.dumps(scene, separators=(",", ":")).encode(), self.broadcaster, clip, set_mode,
            set_talkgroup, set_talkgroup_group, retranscribe, cad, self.cad_broadcaster, station,
            json.dumps(health or {"ok": True}, separators=(",", ":")).encode(), access, access_log, station_mode, role,
            roads, gis, trains, weather, station_health, aircraft=aircraft, roadwork=roadwork, set_adsb=set_adsb,
            vessels=vessels, set_groups=set_groups, replace_sdr=replace_sdr,
            airband_ab=airband_ab, reception=reception, gate=self.gate, health_fn=health_fn, perf=perf,
            clip_context=clip_context, adapter_password=adapter_password, mobile=mobile,
            mobile_resolver=mobile_resolver, live=live,
            mobile_auth=mobile_auth))
        if listener is not None:
            self.httpd.socket.close()                 # (the one TCPServer made, never bound)
            self.httpd.socket = listener
            listener.listen(LISTEN_BACKLOG)      # (it was opened with the "updating" answer's 5)
            self.httpd.server_address = listener.getsockname()
        self.httpd.daemon_threads = True

    @property
    def url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{'localhost' if host in ('127.0.0.1', '0.0.0.0') else host}:{port}/"

    def serve_forever(self) -> None:
        self.broadcaster.start()
        if self.cad_broadcaster:
            self.cad_broadcaster.start()
        try:
            self.httpd.serve_forever(poll_interval=0.5)
        finally:
            self.broadcaster.stop()
            if self.cad_broadcaster:
                self.cad_broadcaster.stop()
            self.httpd.server_close()

    def poke(self) -> None:
        self.broadcaster.poke()
        if self.cad_broadcaster:
            self.cad_broadcaster.poke()

    def drain(self, wait_s: float = DRAIN_S) -> None:
        """SIGTERM: new requests get 503 + Retry-After at once, the state streams and the station's long poll end
        (they reconnect, and get the 503 until the next task serves), what is in flight gets wait_s to finish;
        then the server stops (serve_forever returns, main() stops the app). Returns at once (a signal handler)."""
        if self.gate.draining.is_set():
            return
        self.gate.draining.set()
        notice = getattr(getattr(self.cad_api, "cad", None), "update_notice", None)
        if notice is not None:
            notice.draining()                    # the consoles' last push says "updating" (sizeup/updatenotice.py)

        def run() -> None:
            self._end_worker_polls()             # first: a job leased now could not be fetched (503), nor fall back
            if self.cad_broadcaster and notice is not None:
                self.cad_broadcaster.publish(trigger="drain")   # ... that push (after any build under way: serial),
                time.sleep(DRAIN_NOTICE_S)       # a moment for the streams to send it, and once more: whatever the
                self.cad_broadcaster.publish(trigger="drain")   # broadcast thread pushed meanwhile, the last says "now"
                time.sleep(DRAIN_NOTICE_S)
            self._end_long_polls()
            self.broadcaster.stop()
            if self.cad_broadcaster:
                self.cad_broadcaster.stop()
            if self.perf is not None:
                self.perf.profile_cancel()       # (a profile's answer is waiting on it)
            if getattr(self.httpd.RequestHandlerClass.v1, "changes", None) is not None:
                self.httpd.RequestHandlerClass.v1.changes.close()    # the app's streams end; the last batch is written
            if not self.gate.wait_idle(wait_s):
                print(f"sizeup: {self.gate.inflight} request(s) still in flight after {wait_s:.0f} s: stopping anyway", flush=True)
            listens = getattr(getattr(self.httpd.RequestHandlerClass.v1, "reads", None), "listens", None)
            if listens is not None:
                listens.flush()                  # the count of the listens' holds, in memory: a log line, no waiting
            self.httpd.shutdown()
        threading.Thread(target=run, name="drain", daemon=True).start()

    def _end_long_polls(self) -> None:
        """The station's and the GPU workers' long polls return now: each is a request in flight."""
        jobs = getattr(self.station, "jobs", None)
        if (end := getattr(self.station, "end_station_polls", None)) is not None:
            end()
        elif jobs is not None and hasattr(jobs, "close"):
            jobs.close()
        self._end_worker_polls()

    def _end_worker_polls(self) -> None:
        end = getattr(self.station, "end_worker_polls", None)
        if end is not None:
            end()

    def shutdown(self) -> None:
        """Stop serving (tests; a deploy drains instead). The station's long poll ends now, empty, as in drain():
        left waiting, its request thread would answer up to 25 s later, after the server was gone (#665). Every request
        after this one gets 503 and its connection closed (a station still running backs off; without it, on its
        kept-alive connection, it would poll again at once, get [] at once, and so on, thousands a second)."""
        self.gate.draining.set()
        self._end_long_polls()
        self.broadcaster.stop()
        if self.cad_broadcaster:
            self.cad_broadcaster.stop()
        threading.Thread(target=self.httpd.shutdown, daemon=True).start()
