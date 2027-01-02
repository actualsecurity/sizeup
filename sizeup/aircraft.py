"""Aircraft near HPN on the CAD maps (GitHub #155; builds on #88 and the Airport layer, #87).

User (#155): "can we pull in the shortfinal components into this as additional layers? the way we implemented the
data and airplane tracking in there was focused on PCFD so we should keep to that design here, and include both api
data and specific SDR adsb with LNA if / when we get there, we might need to name an SDR specifically for that in
the future as well, but not yet".

What comes from shortfinal (the PCFD firehouse ADS-B + KHPN display; its branch `plan`, ported, not imported):

  the area        what matters to Port Chester / Rye Brook and HPN, not a world flight tracker: the feed is asked
                  for RADIUS_NM around the field, and only our traffic is drawn (below).
  the phase       shortfinal's classify() (common/phase.py) and its memory (core/state.py _phase), unchanged in
                  their rules: arriving (on a published approach, lined up on a runway end, or inbound, descending
                  and low enough to land here: the altitude-for-distance gate that tells HPN arrivals from LGA
                  arrivals passing over at 4,000 ft), departing (close in, low, climbing away; or seen on our
                  ground / departing and still climbing out), ground (on the surface at HPN), low (below the
                  ceiling inside the radius: LGA arrivals over Port Chester, helicopters), overflight, and
                  other_ground (on the surface somewhere else). Overflights and other fields' ground traffic are
                  not drawn; an emergency is drawn whatever its phase. That is one snapshot's reading; what is shown
                  is confirmed over the recent reports (PhaseMemory, #279): the vertical rate, the distance to the
                  field closing or opening, and whether it was on the field lately. Lining up with a runway or an
                  approach never decides arriving vs departing alone (a departure off 34 shares the 34 final's
                  heading), and when the signals disagree it is "near" (near HPN), not a guess.
  the approaches  shortfinal's Procedures.match() on the FAA CIFP paths already in data/airport/
                  khpn_procedures.geojson (finals and transitions, incl. the curved RNAV (RNP) Z lineups over
                  Port Chester): "ILS 34", "RNAV (RNP) Z 34" ...
  the track store the glitch filter (a position jump faster than max(300 kt, 2 x speed + 100 kt) is held back
                  until it repeats 3 times), fade and drop by the feed's own clock, and its trails (a point every
                  60 m or 15 s, a parked one not stacked) for every aircraft drawn, kept short here: TRAIL_S.
  the alerts      squawk 7500 / 7600 / 7700 and the aircraft's own emergency status: always shown, first.
  the airlines    data/airport/airlines.csv: FAA JO 7340.2 designators (public domain, shortfinal's
                  tools/fetch_airlines.py): JBU123 -> "JetBlue Airways".

Left in shortfinal: ATC audio and speech-to-text, callsign attribution, adsb.im routes (community data), the
"window" view, ntfy pushes, the replay/recorder. (Its readsb supervisor came over for the station's decoder in #235:
sizeup/radio/adsbd.py.)

Feeds, behind one interface (Feed.read() -> Snapshot). User, 2026-10-14 (#161): "adsb.lol as primary or adsb.fi
whichever gives the most data, and then keep that data, but poll between the two as needed if one loses or is rate
limited, this is personal non commercial use, we are not charging for this"; and "primary local SDR on ADSB,
secondary the above sources". So every feed's latest answer is kept and combined (combine(): the union by ICAO
address, the freshest position per aircraft, our receiver's position first for any aircraft it hears):

  receiver  our own ADS-B receiver (#235): the dongle named for ADS-B ([aircraft.receiver] sdr, or Settings > Radios)
            behind a 1090 MHz filter and an LNA; on the station its own service runs readsb on it
            (sizeup/radio/adsbd.py: auto gain, bias-tee only when set) and the station forwards what it hears to the
            hub (sizeup/cloud/aircraftlink.py -> StationFeed, below). All-in-one, ReceiverFeed reads readsb / dump1090's
            aircraft.json (1090 MHz) and dump978-fa's (978 MHz UAT), each a file path or an http(s) URL, merged by ICAO
            address, every RECEIVER_POLL_S. Its position wins for an aircraft while that position is fresh
            (RECEIVER_LOST_S; user, #235: "default to pull from live ADSB unless we lose the plane and ADSB.lol or
            another source still has the plane"), and while the receiver is healthy (an answer within RECEIVER_KEEP_S);
            stale or down, the APIs carry everything. This module never starts a decoder or opens a dongle; the named
            dongle is kept out of sizeup's radios (sizeup/app.py), and the layer says whether it is plugged in and who
            holds it (the shared claims, ~/.local/state/rtl-claims, sizeup/radio/claims.py).
            Details by ICAO address: the API feeds' registration, type and owner / operator are kept (DETAILS_KEEP_S)
            and attached to a plane only our receiver hears (Plane.details says which feed); the operator is shown
            only for a company or a government by the FAA registry's type of registrant (operator_for()).
  adsblol   adsb.lol's point query (https://api.adsb.lol/v2/point/<lat>/<lon>/<nm>): keyless, the data under the
            Open Database License (ODbL 1.0): attribution (the map corner and the box name it and the licence).
  adsbfi    adsb.fi's open data API, same JSON: "personal, non-commercial use only", attribution. The user decided
            (2026-10-14) that this is personal, non-commercial use: the department charges nothing for it. On.
  The APIs: the PRIMARY is the first clean one (not resting, not stuck, no failure in FLAKY_S, a good answer since
  its last failure) in a stable order ([aircraft] primary, [aircraft] prefer, else PREFERENCE: adsb.fi, adsb.lol),
  asked every PRIMARY_S while someone looks (WATCH_S for the emergency watch); the others every SECONDARY_S (their
  aircraft join the union), or every PROBE_S while only the watch reads, so a feed that recovered is proven back.
  None clean: the one chosen last while it is up, else the one that answered last. That is the hysteresis: a feed
  that failed takes the primary back once only, after FLAKY_S clean. Every API feed tried and failed and our
  receiver silent: "no source answering", logged once, one Health row, until one answers. Each is read on a thread of its own (tick(parallel=True), #542: adsb.lol's TLS handshakes timing out held
  the one thread 10 s at a time, adsb.fi and the map with it) over its own kept-open connection (KeepAlive: 4 s for
  the connect and handshake, 8 s for the answer). A feed that errors, times out or answers 429 rests (at least its
  Retry-After, else 5 s doubling to 5 min) and the other becomes the primary; it comes back on its first good answer.
  Both stay well inside their limits (adsb.fi: 1 request a second; adsb.lol: by load, 5 s was fine for shortfinal).
  (OpenSky) not used: its licence needs a written agreement for live operational use, its credits are far too
            few for a 5 s refresh, and it adds nothing over these.

The emergency watch: a squawk 7500 / 7600 / 7700, or the aircraft's own emergency status, inside the radius of HPN
below the squawk push ceiling (WATCH_CEILING_FT by default), from a message no older than STALE_S, raises one alarm and one airport pre-alert in the queue
(sizeup/cad/airport_alerts.py, source "adsb", #235: with everything known about the aircraft; the same item for the same emergency)
(sizeup/cad/alarms.py, its push
to the alerts topic, [alerts] ntfy_topic, when one is set) per aircraft per emergency, cleared when it has not
been seen for CLEAR_HOLD_S (a flicker doesn't re-alarm), not raised again within REALARM_S, at most MAX_ALARMS an hour
(never a squawk: those are "gospel"), and only once a second, distinct ADS-B message says it within CONFIRM_S of the first
(#1070: one garbled decode never pages; a message is its feed's own time of it, so a cached snapshot or a feed's skewed
clock is never a second one; the feed that reported it is read again every CONFIRM_RECHECK_S meanwhile; none newer and
none saying otherwise by CONFIRM_S: it alarms anyway). An emergency squawk always pages by some path
(sizeup/intel/airport.py wire_squawks): the intel airport pack's squawk pre-alert (on_squawk, engine.squawk) when it is
the push ("intel" mode, Settings' squawk_topic "intel") and it went out, else the alarm's push; its end the same way.
Above the push ceiling inside the radius, an emergency is shown (the map, the Intel page) and never pushed; one alarmed
that climbs over the ceiling stays alarmed. So the
alarm works while nobody looks at the map, the primary feed (and the receiver) are read every WATCH_S then.

Types: the feed's ICAO type designator ("t": E75L) when it has one; the make and model from the FAA Releasable
Aircraft Database (public domain, registry.faa.gov/database/ReleasableAircraft.zip) by the aircraft's ICAO
address, for US aircraft: Registry, fetched by the hub weekly once someone has looked at the layer, kept in
SQLite (aircraft/faa_registry.sqlite in the state folder). Only the N-number, the make / model, the year and the
kind are kept: never the owner's name or address. Nothing is guessed: no type, no registration -> none shown.

Nothing fake: positions are the feed's (ADS-B, MLAT or TIS-B as it says), and so are the trails (only the fixes
the track store accepted). Each aircraft carries the age of its position at the feed's time ("at") and how fast it
is turning ("tr", deg/s: the feed's track_rate, else from its last two fixes, clamped to a standard-rate turn).
Between fixes the page moves the mark on along its track and speed, bent by that turn, for at most 10 s after the
fix and never once it is stale (shortfinal's dead reckoning, web/static/app.js positionNow; motion.js), and meets
each new fix by drawing it a little slower or faster, never backwards (glide.js, #179), unless it is far off. Anything older than STALE_S is drawn hollow, at its last real position,
fading until the hub drops it after DROP_S. The ETA is distance / ground speed, labelled as such. The phase is our
reading of the track (shortfinal's rules), never ATC's word.

Traffic (#146 kept the state push tiny): aircraft never go into the state push. The page asks GET
/api/cad/aircraft every 2 s only while a map has the layer on and the page is visible (the feeds are still read at
their own rates: the ask only shortens the wait for a read already made); the hub reads the feeds at the rates above
while asked (DEMAND_S), else only the emergency watch's; every answer has an ETag (304 when unchanged).

HTTP (sizeup/web/server.py; any signed-in person, GET only):
    GET /api/cad/aircraft   {configured, note, feed: the primary {key, label, link, licence, terms, credit} | null,
                            feeds: [{... role, n, fresh, ok, at, shown, resting, healthy}], credit, at (the newest feed
                            time), fetched, error, stale_s, drop_s, airport, registry, receiver,
                            aircraft: [{hex, cs, flight, reg, reg_src, type, model, model_src, kind, cat, airline, lat, lon,
                            alt, gs, trk, tr, vr, sq, emerg, sos (a CONFIRMED emergency now), phase, rwy, appr, dist, eta, age, pos, band, src, trail}],
                            counts, atc: who talked on HPN Tower (#252, sizeup/atc_talkers.py map_payload) | null,
                            sos_trails: [{hex, cs, on, pts: [[lon, lat]]}] each confirmed emergency's whole history in the radius}
"""

from __future__ import annotations

import csv
import hashlib
import http.client
import io
import ipaddress
import json
import math
import re
import socket
import sqlite3
import ssl
import threading
import time
import traceback
import zipfile
import zlib
from collections import deque
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from sizeup import USER_AGENT as UA
from sizeup import tz

ROOT = Path(__file__).resolve().parent.parent
PROCEDURES_FILE = ROOT / "data" / "airport" / "khpn_procedures.geojson"
AIRLINES_FILE = ROOT / "data" / "airport" / "airlines.csv"
ADSBLOL_URL = "https://api.adsb.lol/v2/point/{lat}/{lon}/{radius}"
ADSBFI_URL = "https://opendata.adsb.fi/api/v3/lat/{lat}/lon/{lon}/dist/{radius}"
API_FEEDS = ("adsbfi", "adsblol")     # the API feeds (another one: here, api_url(), FEEDS, config's AIRCRAFT_FEEDS)
PREFERENCE = ("adsbfi", "adsblol")    # the primary: the first steady one in this order ([aircraft] prefer / primary)
FAA_URL = "https://registry.faa.gov/database/ReleasableAircraft.zip"
FEEDS = {
    "adsblol": {"label": "adsb.lol", "link": "https://adsb.lol", "licence": "ODbL 1.0",
                "terms": "https://opendatacommons.org/licenses/odbl/1-0/", "credit": "adsb.lol (ODbL)"},
    "adsbfi": {"label": "adsb.fi", "link": "https://adsb.fi", "licence": "personal, non-commercial use only",
               "terms": "https://github.com/adsbfi/opendata", "credit": "adsb.fi open data"},
    "receiver": {"label": "our ADS-B receiver", "link": "", "licence": "ours", "terms": "", "credit": "our ADS-B receiver"},
}


def api_url(key: str) -> str:
    """An API feed's public address (looked up when used: the tests blank them, conftest.py)."""
    return {"adsbfi": ADSBFI_URL, "adsblol": ADSBLOL_URL}.get(key, "")


REGISTRY_CREDIT = "Types: FAA aircraft registry (public domain)"

# HPN (FAA Chart Supplement via shortfinal's data/khpn.toml, checked 2026-09-30)
ICAO, IATA = "KHPN", "HPN"
ARP = (41.0669531, -73.7075661)
ELEV_FT = 439.0
RUNWAY_ENDS = (("16/34", "16", 41.07555312, -73.71330558), ("16/34", "34", 41.06000083, -73.70140237),
               ("11/29", "11", 41.06705197, -73.71576050), ("11/29", "29", 41.06442797, -73.69999812))

RADIUS_NM = 15.0              # the defaults of Settings > App > Console > General > Aircraft area (and [aircraft] radius_nm / ceiling_ft);
CEILING_FT = 6000.0           # what runs is the layer's radius_nm / ceiling_ft / watch_ceiling_ft (AircraftLayer.apply_area)
# Settings > App > Console > General > Aircraft area (section "aircraft_area", sizeup/cad/settings.py): the feed is asked for radius_nm
# around HPN; inside it, below ceiling_ft (MSL) is local ("low") traffic, above it overhead (small, light grey, no label),
# and the emergency watch alarms below watch_ceiling_ft (0 = no limit). Allowed (min, max) per key; 0 also for the watch.
AREA_SECTION = "aircraft_area"
AREA_KEYS = {"radius_nm": "Radius (nm)", "ceiling_ft": "Local ceiling (ft MSL)", "watch_ceiling_ft": "Squawk push ceiling (ft MSL)"}
AREA_LIMITS = {"radius_nm": (3.0, 40.0), "ceiling_ft": (1000.0, 18000.0), "watch_ceiling_ft": (1000.0, 60000.0)}


def area_value(key: str, v) -> float:
    """One Aircraft area value, checked: a number in AREA_LIMITS (watch_ceiling_ft also 0 = no limit). ValueError."""
    if key not in AREA_KEYS:
        raise ValueError(f"key: {', '.join(AREA_KEYS)}")
    lo, hi = AREA_LIMITS[key]
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        raise ValueError(f"{key}: a number")
    if not (lo <= v <= hi or (key == "watch_ceiling_ft" and v == 0)):
        raise ValueError(f"{key}: {lo:g} to {hi:g}" + (" (0: no limit)" if key == "watch_ceiling_ft" else ""))
    return float(v)
FINAL_NM = 12.0               # lined up on a runway end this close: on final
ARRIVAL_NM = 15.0             # inbound, descending and low enough this close: arriving
RECEIVER_POLL_S = 2.0         # our receiver's files: cheap, local (the API feeds' rates: PRIMARY_S, SECONDARY_S below)
DEMAND_S = 60.0               # a viewer's ask keeps the feed coming this long
WAIT_FIRST_S = 5.0            # an ask with nothing fresh waits this long for the read it wakes
QUIET_STOP_S = 300.0          # an emergency last heard this long before a start: its ending then is silent
STALE_S = 15.0                # a position older than this is drawn hollow, with its age
DROP_S = 60.0                 # ... and gone after this (shortfinal's drop_after_s)
FEED_STALE_S = 30.0           # a receiver file whose own clock is older than this: its decoder has stopped
BACKOFF_S = (5.0, 300.0)      # a feed that fails: 5 s doubling to 5 min (a 429: its Retry-After when it sends one)
TIMEOUT_S = 10.0
CONNECT_S = 4.0               # an API feed: the TCP connect and the TLS handshake together (KeepAlive) ...
READ_S = 8.0                  # ... then the answer (adsb.lol / adsb.fi answer in well under a second)
MAX_FEED_BYTES = 4 * 1024 * 1024
REGISTRY_EVERY_S = 7 * 86400.0
REGISTRY_BACKOFF_S = (600.0, 86400.0)
REGISTRY_REFUSED_S = 86400.0  # the FAA site refused us (401 / 403 / 451: its bot protection): once a day, not sooner
REGISTRY_LOG_S = 86400.0      # the same registry error: logged once, then at most this often
MAX_REGISTRY_BYTES = 200 * 1024 * 1024
TRAIL_S = 90.0                # trail kept and sent (feed seconds): short (shortfinal keeps 10 min; this map is busier)
TRAIL_SPACING_M = 60.0        # a trail point after moving this far (shortfinal's TRAIL_SPACING_M) ...
TRAIL_MAX_GAP_S = 15.0        # ... or after this long, so slow movers still get points (shortfinal's TRAIL_MAX_GAP_S)
TRAIL_POINTS = 30             # per aircraft per answer, every one drawn; more are thinned, the newest kept
# The emergency trail: every aircraft in the radius keeps a long, sparse history (so a squawk's trail can start from the
# first time the hub saw it, not from the squawk), bounded: one point at most every HIST_SPACING_S, HIST_POINTS at most
# (720 x 5 s = 1 h; the oldest let go), cleared when it leaves the radius, gone with its track after DROP_S.
HIST_SPACING_S = 5.0
HIST_POINTS = 720
TURN_GAP_S = (1.0, 20.0)      # a turn rate from two fixes this far apart (closer: noise; further: it may have turned back)
MAX_TURN_DPS = 3.0            # a standard-rate turn; a sharper reading is clamped to it
JUMP_MIN_M = 1500.0
JUMP_KT_FLOOR = 300.0
JUMP_ACCEPT_AFTER = 3
JSON_TYPE = "application/json"
PATH = "/api/cad/aircraft"

EMERGENCY_SQUAWKS = {"7500": "squawk 7500 (hijack)", "7600": "squawk 7600 (radio failure)",
                     "7700": "squawk 7700 (emergency)"}
EMERGENCY_STATUS = {"general": "general emergency", "lifeguard": "medical (lifeguard)", "minfuel": "minimum fuel",
                    "nordo": "no radio", "unlawful": "unlawful interference", "downed": "downed aircraft",
                    "reserved": "emergency"}
POSITION_SOURCES = {"adsb_icao": "adsb", "adsb_icao_nt": "adsb", "adsb_other": "adsb", "adsr_icao": "adsr",
                    "adsr_other": "adsr", "tisb_icao": "tisb", "tisb_other": "tisb", "tisb_trackfile": "tisb",
                    "mlat": "mlat", "mode_s": "modes", "adsc": "adsc", "other": "other", "unknown": "other"}
NM_M = 1852.0

# ---- geometry ----------------------------------------------------------------------------------------------------


def metres(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p = math.pi / 180
    a = math.sin((lat2 - lat1) * p / 2) ** 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2
    return 2 * 6371008.8 * math.asin(min(1.0, math.sqrt(a)))


def nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    return metres(lat1, lon1, lat2, lon2) / NM_M


def bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p = math.pi / 180
    y = math.sin((lon2 - lon1) * p) * math.cos(lat2 * p)
    x = math.cos(lat1 * p) * math.sin(lat2 * p) - math.sin(lat1 * p) * math.cos(lat2 * p) * math.cos((lon2 - lon1) * p)
    return math.degrees(math.atan2(y, x)) % 360


def wrap180(deg: float) -> float:
    return (deg + 180.0) % 360.0 - 180.0


# ---- one aircraft, as a feed reports it ----------------------------------------------------------------------------


def finite(v) -> float | None:
    """v as a float when it is a finite number, else None. An int too big for a float (JSON allows any number of
    digits: 1e999 written out) is None, never an OverflowError: math.isfinite(int) and float(int) raise one (#269)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        f = float(v)
    except OverflowError:
        return None
    return f if math.isfinite(f) else None


def _num(d: dict, key: str) -> float | None:
    return finite(d.get(key))


@dataclass(frozen=True)
class Plane:
    hex: str                          # ICAO address, lower case; "~" first: not an ICAO address (TIS-B / ADS-R)
    flight: str = ""
    reg: str = ""
    type: str = ""                    # ICAO type designator, from the feed ("t")
    desc: str = ""                    # the feed's own type description, when it sends one
    alt_baro: int | str | None = None  # feet, or "ground"
    alt_geom: float | None = None
    gs: float | None = None
    track: float | None = None
    baro_rate: float | None = None
    geom_rate: float | None = None
    squawk: str = ""
    lat: float | None = None
    lon: float | None = None
    seen: float = 0.0
    seen_pos: float | None = None
    emergency: str = ""
    category: str = ""
    sel_heading: float | None = None
    track_rate: float | None = None   # deg/s, + right: the feed's own, when it sends one (readsb "track_rate")
    source: str = ""                  # how the position was found: adsb, mlat, tisb, adsr ...
    band: str = ""                    # our receiver: "1090" or "978"
    feed: str = ""                    # the feed the position came from: receiver, adsblol, adsbfi (combine())
    owner_op: str = ""                # adsb.lol / adsb.fi "ownOp": the registered owner or operator (shown only for a
                                      # company or government, never a private person: operator_for())
    year: str = ""                    # the feeds' "year" (built)
    rssi: float | None = None         # our receiver: the signal, dBFS
    details: str = ""                 # where reg / type / owner came from when not this record: an API feed's key

    @classmethod
    def from_json(cls, d: dict, band: str = "") -> Plane:
        alt = d.get("alt_baro")
        if alt != "ground":
            alt = finite(alt)
            alt = int(alt) if alt is not None and -2000 <= alt <= 200000 else None
        lat, lon = _num(d, "lat"), _num(d, "lon")
        if lat is not None and lon is not None and not (-90 <= lat <= 90 and -180 <= lon <= 180):
            lat = lon = None
        kind = str(d.get("type") or d.get("addrtype") or "")
        src = POSITION_SOURCES.get(kind, "")
        if isinstance(d.get("mlat"), list) and "lat" in d["mlat"]:
            src = "mlat"
        elif isinstance(d.get("tisb"), list) and "lat" in d["tisb"]:
            src = "tisb"
        return cls(hex=str(d.get("hex", "")).strip().lower(), flight=str(d.get("flight") or "").strip(),
                   reg=str(d.get("r") or "").strip(), type=str(d.get("t") or "").strip().upper(),
                   desc=str(d.get("desc") or "").strip(), alt_baro=alt, alt_geom=_num(d, "alt_geom"), gs=_num(d, "gs"),
                   track=_num(d, "track") if "track" in d else _num(d, "true_heading"),
                   baro_rate=_num(d, "baro_rate"), geom_rate=_num(d, "geom_rate"), squawk=str(d.get("squawk") or "").strip(),
                   lat=lat, lon=lon, seen=_num(d, "seen") or 0.0, seen_pos=_num(d, "seen_pos"),
                   emergency=str(d.get("emergency") or "").strip().lower(), category=str(d.get("category") or "").strip(),
                   sel_heading=_num(d, "nav_heading"), track_rate=_num(d, "track_rate"), source=src or ("adsb" if band else ""), band=band,
                   owner_op=str(d.get("ownOp") or "").strip()[:80], year=str(d.get("year") or "").strip()[:4],
                   rssi=_num(d, "rssi"))

    @property
    def has_position(self) -> bool:
        return self.lat is not None and self.lon is not None

    @property
    def vertical_rate(self) -> float | None:
        return self.baro_rate if self.baro_rate is not None else self.geom_rate

    @property
    def altitude_ft(self) -> float | None:
        if self.alt_baro == "ground":
            return 0.0
        if isinstance(self.alt_baro, int):
            return float(self.alt_baro)
        return self.alt_geom

    @property
    def emergency_text(self) -> str:
        if self.squawk in EMERGENCY_SQUAWKS:
            return EMERGENCY_SQUAWKS[self.squawk]
        if self.emergency and self.emergency != "none":
            return EMERGENCY_STATUS.get(self.emergency, self.emergency)
        return ""


@dataclass(frozen=True)
class Snapshot:
    now: float                        # the feed's own time, unix s
    planes: tuple[Plane, ...]


def parse_snapshot(data: dict, band: str = "") -> Snapshot:
    """readsb / dump1090 / dump978 aircraft.json ({now: s, aircraft: []}) or adsb.lol / adsb.fi ({now: ms, ac: []})."""
    if not isinstance(data, dict):
        raise ValueError("not an aircraft list")
    if "ac" in data:
        now, records = (finite(data.get("now")) or 0.0) / 1000.0, data.get("ac") or []
    elif "aircraft" in data:
        now, records = finite(data.get("now")) or 0.0, data.get("aircraft") or []
    else:
        raise ValueError("no aircraft list (ac / aircraft)")
    if not now or not isinstance(records, list):
        raise ValueError("no time (now) or no aircraft list")
    planes = []
    for r in records:
        if not isinstance(r, dict) or not r.get("hex"):
            continue
        try:
            planes.append(Plane.from_json(r, band))
        except (TypeError, ValueError, OverflowError, AttributeError):   # one odd record: that aircraft only (#269)
            continue
    return Snapshot(now, tuple(planes))


def merge(parts: list[Snapshot]) -> Snapshot:
    """1090 and 978 by ICAO address: the fresher position wins; a field only the other band heard is kept from it."""
    if len(parts) == 1:
        return parts[0]
    now = max(p.now for p in parts)
    best: dict[str, tuple[float, Plane]] = {}
    for snap in parts:
        for pl in snap.planes:
            # rebase the ages onto the merged clock
            seen_pos = None if pl.seen_pos is None else pl.seen_pos + (now - snap.now)
            pl = replace(pl, seen=pl.seen + (now - snap.now), seen_pos=seen_pos)
            if not pl.has_position:
                when = -1e18                     # no position: loses to any that has one
            else:
                when = now - (pl.seen_pos if pl.seen_pos is not None else pl.seen)
            have = best.get(pl.hex)
            if have is None:
                best[pl.hex] = (when, pl)
                continue
            keep, other = (pl, have[1]) if when > have[0] else (have[1], pl)
            keep = replace(keep, **{k: getattr(other, k) for k in ("flight", "squawk", "category", "reg", "type")
                                     if not getattr(keep, k) and getattr(other, k)})
            best[pl.hex] = (max(when, have[0]), keep)
    return Snapshot(now, tuple(p for _, p in best.values()))


# ---- the published approaches (shortfinal common/procedures.py) ------------------------------------------------------

NM_PER_DEG_LAT = 60.0
FINAL_LATERAL_NM = 0.6
TRANSITION_LATERAL_NM = 1.0
TRACK_TOLERANCE_DEG = 35.0
GLIDE_FT_PER_NM = 350.0       # ~3.3 deg, a little steeper than a 3 deg ILS to allow for slack
MIN_FT_PER_NM = 150.0


@dataclass(frozen=True)
class OnApproach:
    name: str          # "ILS 16"
    runway: str        # "16"
    to_go_nm: float    # along the path to the threshold
    segment: str       # "final" | "transition"


class Procedures:
    """Which published approach (FAA CIFP) an aircraft is flying: laterally close to the path, tracking along it
    toward the runway, and neither far too high nor far below it for where it is on the path."""

    def __init__(self, path: str | Path | None = PROCEDURES_FILE, lat0: float = ARP[0], lon0: float = ARP[1]):
        self.lat0, self.lon0 = lat0, lon0
        self._k = math.cos(math.radians(lat0)) * NM_PER_DEG_LAT
        self.paths: list[tuple[str, str, str, list[tuple[float, float]], list[float]]] = []
        try:
            gj = json.loads(Path(path).read_text()) if path else {}
        except (OSError, ValueError):
            gj = {}
        finals: dict[str, float] = {}
        raw = [f for f in gj.get("features", []) if f.get("properties", {}).get("kind") == "approach_path"
               and f["properties"].get("segment") in ("final", "transition")]
        for f in sorted(raw, key=lambda f: f["properties"]["segment"] != "final"):   # finals first: their lengths
            p = f["properties"]
            pts = [self._xy(lon, lat) for lon, lat in f["geometry"]["coordinates"]]
            seglen = [math.dist(a, b) for a, b in zip(pts, pts[1:])]
            tail = 0.0 if p["segment"] == "final" else finals.get(p["name"], 0.0)
            to_go = [tail + sum(seglen[i:]) for i in range(len(pts))]
            if p["segment"] == "final":
                finals[p["name"]] = to_go[0]
            self.paths.append((p["name"], p["runway"], p["segment"], pts, to_go))

    def _xy(self, lon: float, lat: float) -> tuple[float, float]:
        return ((lon - self.lon0) * self._k, (lat - self.lat0) * NM_PER_DEG_LAT)

    def __len__(self) -> int:
        return len(self.paths)

    def match(self, lat: float, lon: float, track: float | None, agl_ft: float | None, vrate: float | None) -> OnApproach | None:
        if not self.paths or track is None or agl_ft is None or (vrate is not None and vrate > 500):
            return None
        p = self._xy(lon, lat)
        best: tuple[float, OnApproach] | None = None
        for name, runway, segment, pts, to_go_at in self.paths:
            limit = FINAL_LATERAL_NM if segment == "final" else TRANSITION_LATERAL_NM
            for i, (a, b) in enumerate(zip(pts, pts[1:])):
                dx, dy = b[0] - a[0], b[1] - a[1]
                seg2 = dx * dx + dy * dy
                if seg2 == 0:
                    continue
                t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / seg2))
                lateral = math.dist(p, (a[0] + t * dx, a[1] + t * dy))
                if lateral > limit:
                    continue
                if abs(wrap180(track - math.degrees(math.atan2(dx, dy)) % 360)) > TRACK_TOLERANCE_DEG:
                    continue
                to_go = to_go_at[i] - t * math.sqrt(seg2)
                if agl_ft > GLIDE_FT_PER_NM * to_go + 1500:
                    continue          # far too high for this point: passing over
                if to_go > 3 and agl_ft < MIN_FT_PER_NM * to_go - 300:
                    continue          # far below it: low VFR traffic or a helicopter under it
                score = lateral + (0 if segment == "final" else 0.3)
                if best is None or score < best[0]:
                    best = (score, OnApproach(name, runway, round(to_go, 2), segment))
        return best[1] if best else None


# ---- what each aircraft is doing at HPN (shortfinal common/phase.py) ---------------------------------------------------

ARRIVING, DEPARTING, GROUND, OTHER_GROUND, LOW, OVERFLIGHT = "arriving", "departing", "ground", "other_ground", "low", "overflight"
OVERHEAD = "overhead"          # inside the radius, above the local ceiling: its own light grey mark (public()'s "overhead")
NEAR = "near"                  # by HPN, arriving or departing not clear from its track (#279: PhaseMemory)
SHOWN = (ARRIVING, DEPARTING, NEAR, GROUND, LOW)      # drawn; an emergency is drawn whatever its phase
GROUND_RADIUS_NM = 2.0
# On the ground with no ground flag (a light aircraft's transponder often has no squat switch): inferred only within
# GROUND_RADIUS_NM, and only when level-ish (|rate| under GROUND_LEVEL_FPM, or no rate): a descending or climbing
# aircraft is never on the ground by inference, however low and slow (a C172 on short final at 58 kt, -576 ft/min).
# Then: this low (by GNSS height when sent, else the uncorrected pressure altitude) at under ROLLOUT_MAX_KT (the
# landing roll), or taxi slow within the pressure altitude's error (a few hundred feet on the day: RUNWAY_AGL_FT for a
# fixed-wing, LOW_SLOW_AGL_FT otherwise).
GROUND_LEVEL_FPM = 200.0
GROUND_AGL_FT = 50.0
ROLLOUT_MAX_KT = 80.0
TAXI_KT = 35.0
# A helicopter (or anything ROTOR_LIKE) flies slow and low: on the ground by inference only when all but still, and
# this low by GNSS height (by the pressure altitude, within its error: LOW_SLOW_AGL_FT; parked on the ramp with no flag)
HOVER_KT = 5.0
HOVER_AGL_FT = 15.0
# GNSS height (readsb's alt_geom) is above the WGS84 ellipsoid; the geoid (MSL) is about 32.6 m below it at HPN (EGM96)
GEOID_FT = -107.0


@dataclass(frozen=True)
class Phase:
    kind: str
    runway: str | None = None
    dist_nm: float | None = None      # to the threshold (on final / on an approach) or to the field
    eta_s: float | None = None        # distance / ground speed: an estimate
    approach: str | None = None       # the published approach it is on: "ILS 34"


def _eta(d: float, gs: float | None) -> float | None:
    return d / gs * 3600 if gs and gs > 30 else None


def _runway_ends():
    for name, end, lat, lon in RUNWAY_ENDS:
        _, other, olat, olon = next(r for r in RUNWAY_ENDS if r[0] == name and r[1] != end)
        yield end, lat, lon, bearing(lat, lon, olat, olon)      # landing on 16: heading ~150


def _on_final(ac: Plane, agl: float, lat: float, lon: float, landing: float) -> float | None:
    """Its distance to a runway end's threshold when lined up on that end's final: on the approach side, within the
    final's width, tracking the landing heading, under its glide band; else None."""
    dt = nm(lat, lon, ac.lat, ac.lon)
    if dt > FINAL_NM or agl > GLIDE_FT_PER_NM * dt + 800:
        return None
    off = abs(wrap180(bearing(lat, lon, ac.lat, ac.lon) - (landing + 180)))   # the approach side
    lateral = dt * math.sin(math.radians(min(off, 90)))
    if off < 90 and lateral < max(0.6, 0.12 * dt) and abs(wrap180(ac.track - landing)) < 35:
        return dt
    return None


def lined_up(ac: Plane, end: str | None) -> bool:
    """Lined up on runway `end`'s final (classify()'s test), whatever matched it to that runway."""
    agl = None if ac.altitude_ft is None else ac.altitude_ft - ELEV_FT
    if end is None or agl is None or ac.track is None or not ac.has_position:
        return False
    return any(_on_final(ac, agl, lat, lon, landing) is not None for e, lat, lon, landing in _runway_ends() if e == end)


def _level(vr: float | None) -> bool:
    return vr is None or abs(vr) < GROUND_LEVEL_FPM


def ground_agl(ac: Plane) -> float | None:
    """Its height over HPN's field for the on-the-ground test: by GNSS height when sent (WGS84, less the geoid), else
    the pressure altitude (not corrected for the day's altimeter setting: off by up to a few hundred feet)."""
    if ac.alt_geom is not None:
        return ac.alt_geom - GEOID_FT - ELEV_FT
    return None if ac.altitude_ft is None else ac.altitude_ft - ELEV_FT


def _ground_by_inference(ac: Plane) -> bool:
    """On HPN's surface with no ground flag (GROUND_LEVEL_FPM's note): level-ish and either this low below rollout
    speed or taxi slow; a rotorcraft only when all but still and this low."""
    gs, vr, agl = ac.gs, ac.vertical_rate, ground_agl(ac)
    if not _level(vr) or agl is None:
        return False
    if ac.category in ROTOR_LIKE:                       # by pressure altitude, parked can't be told from a low hover
        return gs is not None and gs < HOVER_KT and agl < (HOVER_AGL_FT if ac.alt_geom is not None else LOW_SLOW_AGL_FT)
    if gs is not None and gs < TAXI_KT:                 # too slow to fly: within the pressure altitude's error
        return agl < (RUNWAY_AGL_FT if ac.category in FIXED_WING else LOW_SLOW_AGL_FT)
    return agl < GROUND_AGL_FT and (gs is None or gs < ROLLOUT_MAX_KT)


def classify(ac: Plane, procedures: Procedures | None = None, ceiling_ft: float = CEILING_FT,
             radius_nm: float = RADIUS_NM, infer_ground: bool = True) -> Phase:
    """One snapshot's reading: shortfinal's rules, but on the ground only by the flag or GROUND_LEVEL_FPM's inference
    (infer_ground=False: by the flag only). PhaseMemory.phase() confirms it from the recent reports."""
    if not ac.has_position:
        return Phase(OVERFLIGHT)
    d = nm(ARP[0], ARP[1], ac.lat, ac.lon)
    alt = ac.altitude_ft
    agl = None if alt is None else alt - ELEV_FT
    gs, trk, vr = ac.gs, ac.track, ac.vertical_rate
    if ac.alt_baro == "ground":                         # the transponder's own air/ground state: authoritative
        return Phase(GROUND if d <= GROUND_RADIUS_NM else OTHER_GROUND, dist_nm=d)
    if infer_ground and d <= GROUND_RADIUS_NM and _ground_by_inference(ac):
        return Phase(GROUND, dist_nm=d)
    if infer_ground and d > GROUND_RADIUS_NM and _level(vr) and gs is not None and gs < TAXI_KT \
            and ac.category not in ROTOR_LIKE and agl is not None and agl < 150:
        return Phase(OTHER_GROUND, dist_nm=d)           # taxiing elsewhere (HPN's elevation says little there)
    if procedures is not None and agl is not None and ac.category != "A7":     # A7: rotorcraft
        m = procedures.match(ac.lat, ac.lon, trk, agl, vr)
        if m is not None:
            return Phase(ARRIVING, runway=m.runway, dist_nm=m.to_go_nm, eta_s=_eta(m.to_go_nm, gs), approach=m.name)
    if agl is not None and trk is not None and (vr is None or vr < 500):
        for end, lat, lon, landing in _runway_ends():
            dt = _on_final(ac, agl, lat, lon, landing)
            if dt is not None:
                return Phase(ARRIVING, runway=end, dist_nm=dt, eta_s=_eta(dt, gs))
    if agl is not None and trk is not None and vr is not None:
        to_field = bearing(ac.lat, ac.lon, ARP[0], ARP[1])
        from_field = (to_field + 180) % 360
        # Inbound, descending and low enough to land here, not pass over: pointed here (and set to keep pointing
        # here, when the selected heading is sent: an LGA arrival on a downwind tracks our way for a while), and
        # slow enough (an LGA arrival crossing 3-6 NM east at 250 kt points our way and descends, RPA4550).
        pointed = abs(wrap180(trk - to_field)) < 50 and (ac.sel_heading is None or abs(wrap180(ac.sel_heading - to_field)) < 50)
        slow_enough = gs is None or gs <= 180 + 10 * d
        if d <= ARRIVAL_NM and vr < -300 and agl < GLIDE_FT_PER_NM * d + 1500 and pointed and slow_enough:
            return Phase(ARRIVING, dist_nm=d, eta_s=_eta(d, gs))
        if d <= 8 and vr > 300 and agl < 5000 and abs(wrap180(trk - from_field)) < 60:
            return Phase(DEPARTING, dist_nm=d)
    if alt is not None and d <= radius_nm:
        return Phase(LOW if alt < ceiling_ft else OVERHEAD, dist_nm=d)
    return Phase(OVERFLIGHT, dist_nm=d)


# ---- beyond the map: HPN's traffic on NY Approach (#260) -------------------------------------------------------------
# While an Approach channel is heard (AircraftLayer.widen: sizeup/atc_scope.py APPROACH_NM, 40 NM), the feeds are asked
# for that much and the aircraft the map doesn't draw that may be talking to NY Approach about HPN are kept apart
# (AircraftLayer.wide, never drawn, never in the emergency watch): inbound (pointed at HPN, descending, low and slow
# enough to be landing here) and outbound (seen departing HPN lately, or close in, climbing away from it).
INBOUND, OUTBOUND = "inbound", "outbound"
WIDE_HOLD_S = 30 * 60.0        # the feeds stay widened this long after an Approach transmission
WIDE_CEILING_FT = 17000.0      # N90's airspace (and HPN's arrivals and departures in it): under this
WIDE_POINTED_DEG = 40.0        # inbound: its track within this of the bearing to HPN
WIDE_AWAY_DEG = 60.0           # outbound: its track within this of the bearing away from HPN
WIDE_CLOSE_NM = 12.0           # outbound with no departure seen: this close and climbing away
WIDE_MAX_KT = 320.0            # inbound: slower than this (under 10,000 ft it is 250 kt anyway)


def approach_phase(ac: Plane, departed_at: float | None, now: float, radius_nm: float) -> str:
    """inbound | outbound | '' for an aircraft the map doesn't draw, out to radius_nm (the module's #260 notes)."""
    if not ac.has_position or ac.alt_baro == "ground":
        return ""
    d = nm(ARP[0], ARP[1], ac.lat, ac.lon)
    alt, trk, vr = ac.altitude_ft, ac.track, ac.vertical_rate
    if d > radius_nm or trk is None or (alt is not None and alt >= WIDE_CEILING_FT):
        return ""
    to_field = bearing(ac.lat, ac.lon, ARP[0], ARP[1])
    agl = None if alt is None else alt - ELEV_FT
    if vr is not None and vr < -200 and abs(wrap180(trk - to_field)) < WIDE_POINTED_DEG \
            and (agl is None or agl < GLIDE_FT_PER_NM * d + 4000) and (ac.gs is None or ac.gs < WIDE_MAX_KT):
        return INBOUND
    away = abs(wrap180(trk - (to_field + 180) % 360)) < WIDE_AWAY_DEG
    departed = departed_at is not None and now - departed_at < DEPARTED_KEEP_S
    if away and (vr is None or vr > 0) and departed:
        return OUTBOUND
    if away and vr is not None and vr > 300 and d <= WIDE_CLOSE_NM:
        return OUTBOUND
    return ""


PHASE_HOLD_S = 20.0           # keep an arriving reading through brief ambiguous updates (not while climbing or opening)
DEPARTED_KEEP_S = 15 * 60.0   # an HPN departure stays "departing" this long ...
DEPARTED_MAX_FT = 18000.0     # ... while below this and inside the radius
INBOUND_KEEP_S = 10 * 60.0    # seen arriving within this long and not landed since ...
MANEUVER_NM = 12.0            # ... still this close ...
MANEUVER_MAX_AGL = 5000.0     # ... this low ...
MANEUVER_MAX_KT = 210.0       # ... and this slow: an arrival being vectored or going around (near, unless closing in)
# Which way it is going (#279): a departure off 34 shares the runway's heading with an arrival on the 34 final, so the
# runway or approach a track lines up with never says which on its own. These do:
VS_FPM = 300.0                # climbing past +this, descending past -this; level between
STRONG_CLIMB_FPM = 800.0      # climbing this hard and opening, never once seen descending in: not an arrival after all
VS_FROM_ALT_S = (30.0, 60.0)  # no vertical rate reported: a least-squares slope of the altitudes over at least 30 s
VS_FROM_ALT_FT = 200.0        # ... (Mode C reports in 100 ft steps), level unless they change by this much
VS_SMOOTH_S = 15.0            # a reported rate: the mean of the reports this far back (light aircraft's rates jump
                              # +-600 ft/min report to report: real feeds, #279's replay)
VS_ALT_CHECK_S = 20.0         # ... and the altitude itself: up or down VS_FROM_ALT_FT within this overrides a rate
                              # that says level or the other way (a feed's rate stuck at +128 through a takeoff)
SWITCH_S = 10.0               # arriving / departing / near / low: a new reading shown once it has held this long
DEBOUNCED = frozenset({"arriving", "departing", "near", "low"})
FLYING_KT = 60.0              # departing needs flight: this fast, climbing, or above its ground band (not a taxi)
LOW_SLOW_AGL_FT = 150.0       # a helicopter, an ultralight or an unknown category is only on the ground below this:
FIXED_WING = {"A1", "A2", "A3", "A4", "A5", "A6"}    # ... these may read on the ground up to RUNWAY_AGL_FT
ROTOR_LIKE = {"A7", "B1", "B2", "B3", "B4", "B5", "B6", "B7"}   # never taken for a fixed-wing
TREND_S = (15.0, 90.0)        # the distance to the field now against a report this far back (the latest such) ...
TREND_NM = 0.15               # ... closer by more than this: closing; further: opening; else steady or not known
TO_GO_NM = 0.05               # on a published approach: its distance to go down by this since the last reading
HISTORY_S = 120.0             # reports kept per aircraft for the trends
FIELD_RECENT_S = 5 * 60.0     # on the field this recently: a departure (or the pattern), unless it comes back to land
SHORT_FINAL_NM = 1.0          # this close to a threshold, lined up: an arrival only while descending
# On the runway: pressure altitude is not corrected for the day's altimeter setting (+/- a few hundred feet), so the
# runway's own outline decides, not "AGL": on its centreline between the ends (with a margin), this low by the
# uncorrected reading, moving, not climbing or descending: the takeoff roll, the landing roll, a touch-and-go.
RUNWAY_HALF_NM = 0.05         # ~90 m either side of the centreline
RUNWAY_MARGIN_NM = 0.15       # past either end
RUNWAY_AGL_FT = 400.0         # by the uncorrected pressure altitude
RUNWAY_MIN_KT = 40.0
ROLL_MAX_KT = 100.0           # a fixed-wing on the centreline this fast is a roll only while it speeds up (else a low pass)
ROLL_ACCEL_KT = 10.0          # ... by this much against a report ROLL_ACCEL_S back
ROLL_ACCEL_S = (4.0, 20.0)
RUNWAY_ALIGN_DEG = 30.0       # a roll is along the runway (either way): a crossing is not
FIXED_WING_ARRIVAL_KT = 70.0  # no category: on a runway's final this fast, it is flown as a fixed-wing (the 400 ft band)
LANDED_KT = 50.0              # an arrival on the runway counts as down only by the ground flag or this slow ...
LIFTOFF_S = 30.0              # just off the runway: closing on the field over it is not coming back (only descending)
RETURN_HOLD_S = 10.0          # a departure turns "near" only after it has been coming back this long


def _flat(lat: float, lon: float) -> tuple[float, float]:
    return ((lon - ARP[1]) * math.cos(math.radians(ARP[0])) * NM_PER_DEG_LAT, (lat - ARP[0]) * NM_PER_DEG_LAT)


def on_runway(lat: float, lon: float, track: float | None = None) -> bool:
    """On (or just past an end of) one of HPN's runways' centrelines; with a track, moving along it (either way)."""
    p = _flat(lat, lon)
    for name in {r[0] for r in RUNWAY_ENDS}:
        a, b = (_flat(r[2], r[3]) for r in RUNWAY_ENDS if r[0] == name)
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        along = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length
        lateral = abs((p[0] - a[0]) * dy - (p[1] - a[1]) * dx) / length
        if not (-RUNWAY_MARGIN_NM <= along <= length + RUNWAY_MARGIN_NM and lateral <= RUNWAY_HALF_NM):
            continue
        heading = math.degrees(math.atan2(dx, dy))
        if track is None or min(abs(wrap180(track - heading)), abs(wrap180(track - heading - 180))) <= RUNWAY_ALIGN_DEG:
            return True
    return False


def past_threshold(lat: float, lon: float, end: str | None) -> bool:
    """Beyond runway `end`'s landing threshold, over the runway: no longer approaching it."""
    for e, tlat, tlon, landing in _runway_ends():
        if e == end:
            d = nm(tlat, tlon, lat, lon)
            off = math.radians(wrap180(bearing(tlat, tlon, lat, lon) - landing))
            return d * math.cos(off) > 0.02 and abs(d * math.sin(off)) < 0.3
    return False


class PhaseMemory:
    """What each aircraft is doing at HPN from its recent reports, not one snapshot (#279; shortfinal core/state.py
    _phase(), without its route lookups, then reworked). classify() gives the snapshot's reading (p); _phase()
    confirms it. The rules, in the order _phase() applies them (the first that fits decides):

      0. Signals. vr: the reported rate, else a least-squares slope of the altitudes over 30-60 s (climbing / level /
         descending at +-VS_FPM). trend: the distance to the field against a report 15-90 s back (closing / opening).
         to-go: on a published approach, its distance to go against a reading 15-90 s back (getting closer).
         from_field: on the field in the last FIELD_RECENT_S. was_inbound: confirmed arriving in the last
         INBOUND_KEEP_S (descended: seen descending while arriving). fixed: a fixed-wing category, or no category
         but flown onto a runway's final at FIXED_WING_ARRIVAL_KT (band: RUNWAY_AGL_FT, else LOW_SLOW_AGL_FT).
      1. p is other_ground, or no position: p.
      2. p is ground (the ground flag, or level and low or slow on the field: classify()): ground; landed (arrival
         memory cleared). Not by inference alone for a descended arrival at LANDED_KT or more (a float, a low
         approach): p is read again without the inference, and rule 5 decides.
      3. Arrived before but never seen descending, now climbing hard (STRONG_CLIMB_FPM) and opening: the arrival
         memory is cleared (a departure misread).
      4. p is arriving, not climbing: arriving, when descending or getting closer (to the field, or along its
         approach; opening vetoes only off a published approach); after being on the field, only descending and
         getting closer both, or descending lined up on a runway end's final (back to land: a tight turn-back is
         down before the trend shows, #313). A first reading never past the threshold, nor on a short final
         (SHORT_FINAL_NM) without descending.
      5. On a runway's centreline, along it, under its band, not climbing: ground (the takeoff roll, the landing
         roll). A descended arrival only below LANDED_KT (a balked landing is not down); anything else at
         RUNWAY_MIN_KT or more, not descending, and speeding up for a fixed-wing (a low pass is not a roll: with no
         earlier speed to judge by, ground for this report only), under ROLL_MAX_KT or speeding up otherwise.
      5b. Climbing low over a runway, along it, under its band (not a descended arrival: a go-around): a lift-off;
         on the field now (to 7).
      6. On the airport, under its band, below LANDED_KT, not climbing, after landing or taking off here: ground
         (taxiing, parked with no ground flag).
      7. From the field, in the area (within LIFTOFF_S of the runway never coming back unless descending): _leaving(): not flying (FLYING_KT, climbing, above its band): ground; coming
         back (closing, or descending and not opening): near once that has lasted RETURN_HOLD_S; else departing
         (from near only once climbing or opening).
      8. Was inbound: closing (or getting closer on its approach), not climbing or opening: arriving; else the held
         reading for PHASE_HOLD_S; else near when close in or p is arriving / departing (a go-around, vectors); else p.
      9. p is departing: _leaving() with closing as coming back.
     10. p is arriving (not confirmed in 4): near: lined up alone never decides.
     11. Departed in the last DEPARTED_KEEP_S, in the area, p low / overflight: _leaving().
     12. p (low, overflight).
    Then phase(): a change between arriving, departing, near and low is shown once it has held SWITCH_S (never held
    for an emergency: the alarm and the pre-alert read it at once), the held phase with this report's distance; a
    departure at flying speed is not taken back to the ground without the ground flag.
    """

    def __init__(self, procedures: Procedures | None, ceiling_ft: float = CEILING_FT, radius_nm: float = RADIUS_NM):
        self.procedures, self.ceiling_ft, self.radius_nm = procedures, ceiling_ft, radius_nm
        self._held: dict[str, tuple[Phase, float]] = {}
        self._departed: dict[str, float] = {}
        self._inbound: dict[str, float] = {}
        self._descended: dict[str, bool] = {}          # an arrival seen descending in (not only lined up)
        self._on_field: dict[str, float] = {}
        self._history: dict[str, deque] = {}           # (time, distance to the field, altitude, ground speed, reported rate)
        self._fixed: dict[str, bool] = {}              # no category, but flown onto a runway as a fixed-wing
        self._to_go: dict[str, deque] = {}           # (time, approach, distance to go)
        self._last: dict[str, str] = {}
        self._shown: dict[str, Phase] = {}
        self._pending: dict[str, tuple[str, float]] = {}
        self._returning: dict[str, float] = {}

    def forget(self, live: set[str]) -> None:
        for memory in (self._held, self._departed, self._inbound, self._descended, self._on_field, self._history,
                       self._to_go, self._last, self._returning, self._fixed, self._shown, self._pending):
            for h in [h for h in memory if h not in live]:
                del memory[h]

    def _record(self, h: str, now: float, d: float, alt: float | None, gs: float | None, vr: float | None) -> deque:
        hist = self._history.setdefault(h, deque())
        if not hist or now > hist[-1][0]:
            hist.append((now, d, alt, gs, vr))
        while hist and now - hist[0][0] > HISTORY_S:
            hist.popleft()
        return hist

    @staticmethod
    def _trend(hist, now: float, d: float, trail=()) -> str:
        """closing | opening | '': the distance to the field now against the latest report at least TREND_S[0] and at
        most TREND_S[1] back (this memory's, else the track's trail, which carries only positions)."""
        then = [(t, x) for t, x, *_ in hist if TREND_S[0] <= now - t <= TREND_S[1]]
        if not then:
            then = [(t, nm(ARP[0], ARP[1], lat, lon)) for t, lat, lon in trail if TREND_S[0] <= now - t <= TREND_S[1]]
        if not then:
            return ""
        delta = d - max(then)[1]
        return "closing" if delta < -TREND_NM else "opening" if delta > TREND_NM else ""

    @staticmethod
    def _vrate(ac: Plane, hist, now: float) -> float | None:
        """ft/min: the mean of the reported rates of the last VS_SMOOTH_S, else the least-squares slope of the altitude
        reports of the last VS_FROM_ALT_S[1] when they span VS_FROM_ALT_S[0] (never from one 100 ft step: level
        unless the fit changes by VS_FROM_ALT_FT). Either way, the altitude up (down) by VS_FROM_ALT_FT within
        VS_ALT_CHECK_S makes it a climb (descent)."""
        rates = [v for t, _, _, _, v in hist if v is not None and now - t <= VS_SMOOTH_S]
        if rates:
            vr = sum(rates) / len(rates)
        else:
            vr = None
            pts = [(t, a) for t, _, a, *_ in hist if a is not None and now - t <= VS_FROM_ALT_S[1]]
            if len(pts) >= 3 and pts[-1][0] - pts[0][0] >= VS_FROM_ALT_S[0]:
                mt = sum(t for t, _ in pts) / len(pts)
                ma = sum(a for _, a in pts) / len(pts)
                slope = sum((t - mt) * (a - ma) for t, a in pts) / sum((t - mt) ** 2 for t, _ in pts)      # ft/s
                vr = slope * 60 if abs(slope * (pts[-1][0] - pts[0][0])) >= VS_FROM_ALT_FT else 0.0
        alt = ac.altitude_ft if ac.alt_baro != "ground" else None
        recent = [(t, a) for t, _, a, *_ in hist if a is not None and 0 < now - t <= VS_ALT_CHECK_S]
        if alt is not None and recent:
            lo, hi = min(recent, key=lambda x: x[1]), max(recent, key=lambda x: x[1])
            if alt - lo[1] >= VS_FROM_ALT_FT and (vr is None or vr <= VS_FPM):
                vr = max(VS_FPM + 1, (alt - lo[1]) / (now - lo[0]) * 60)
            elif hi[1] - alt >= VS_FROM_ALT_FT and (vr is None or vr >= -VS_FPM):
                vr = min(-VS_FPM - 1, (alt - hi[1]) / (now - hi[0]) * 60)
        return vr

    @staticmethod
    def _accelerating(hist, now: float, gs: float | None) -> bool:
        """Faster by ROLL_ACCEL_KT than ROLL_ACCEL_S back: a takeoff roll, not a pass at a steady speed."""
        then = [(t, g) for t, _, _, g, _ in hist if g is not None and ROLL_ACCEL_S[0] <= now - t <= ROLL_ACCEL_S[1]]
        return gs is not None and bool(then) and gs - max(then)[1] >= ROLL_ACCEL_KT

    @staticmethod
    def _can_judge(hist, now: float) -> bool:
        """An earlier ground speed ROLL_ACCEL_S back to tell a roll from a pass by."""
        return any(g is not None and ROLL_ACCEL_S[0] <= now - t <= ROLL_ACCEL_S[1] for t, _, _, g, _ in hist)

    def _approaching(self, h: str, now: float, p: Phase) -> bool:
        """Its distance to go along the same published approach is down by TO_GO_NM against the latest reading
        TREND_S[0]..TREND_S[1] back (not the last report: a repeated position or a short step says nothing)."""
        if not p.approach or p.dist_nm is None:
            self._to_go.pop(h, None)
            return False
        q = self._to_go.setdefault(h, deque())          # by approach: overlapping ones (ILS 34 / RNP Z 34) alternate
        if not q or now > q[-1][0]:
            q.append((now, p.approach, p.dist_nm))
        while q and now - q[0][0] > TREND_S[1]:
            q.popleft()
        then = [x for t, a, x in q if now - t >= TREND_S[0] and a == p.approach]
        return bool(then) and then[-1] - p.dist_nm > TO_GO_NM

    def phase(self, ac: Plane, now: float, trail=()) -> Phase:
        p = self._phase(ac, now, trail)
        if not ac.has_position:
            return p
        h = ac.hex
        shown = self._shown.get(h)
        if shown is not None and shown.kind == DEPARTING and p.kind == GROUND and ac.alt_baro != "ground" \
                and ac.gs is not None and ac.gs >= FLYING_KT:
            return self._fresh(shown, ac)       # just lifted off, a rate missing or stuck: not back on the ground
        # an emergency's phase goes to the alarm and the pre-alert as it is (AircraftLayer._event): never held
        if shown is not None and shown.kind != p.kind and shown.kind in DEBOUNCED and p.kind in DEBOUNCED \
                and not ac.emergency_text:
            pend = self._pending.get(h)
            if pend is None or pend[0] != p.kind:
                pend = self._pending[h] = (p.kind, now)
            if now - pend[1] < SWITCH_S:        # not yet: noise across a boundary is not a change of mind
                return self._fresh(shown, ac)
        self._pending.pop(h, None)
        self._shown[h] = p
        self._last[h] = p.kind
        return p

    @staticmethod
    def _fresh(held: Phase, ac: Plane) -> Phase:
        """A held phase with the distance (and ETA) of this report: to its runway's threshold, else to the field."""
        d = None
        if held.runway:
            d = next((nm(lat, lon, ac.lat, ac.lon) for e, lat, lon, _ in _runway_ends() if e == held.runway), None)
        if d is None:
            d = nm(ARP[0], ARP[1], ac.lat, ac.lon)
        return replace(held, dist_nm=d, eta_s=_eta(d, ac.gs) if held.eta_s is not None else None)

    def _leaving(self, h: str, now: float, fd: float, returning: bool, climbing: bool, opening: bool,
                 flying: bool = True) -> Phase:
        """Departing or near for an aircraft that left HPN, with hysteresis: no flapping as it turns. Not flying (a
        taxi, parked with no ground flag): on the ground."""
        if not flying:
            if fd <= GROUND_RADIUS_NM:
                self._on_field[h] = now
                return Phase(GROUND, dist_nm=fd)
            return Phase(LOW, dist_nm=fd)
        last = self._last.get(h)
        if returning:
            since = self._returning.setdefault(h, now)
            if last == DEPARTING and now - since < RETURN_HOLD_S:
                return Phase(DEPARTING, dist_nm=fd)
            return Phase(NEAR, dist_nm=fd)
        self._returning.pop(h, None)
        if last == NEAR and not (climbing or opening):
            return Phase(NEAR, dist_nm=fd)
        self._departed[h] = now
        return Phase(DEPARTING, dist_nm=fd)

    def _phase(self, ac: Plane, now: float, trail=()) -> Phase:
        if not ac.has_position:
            return classify(ac, self.procedures, self.ceiling_ft, self.radius_nm)
        h = ac.hex
        fd = nm(ARP[0], ARP[1], ac.lat, ac.lon)
        alt = ac.altitude_ft if ac.alt_baro != "ground" else None
        hist = self._record(h, now, fd, alt, ac.gs, ac.vertical_rate)
        vr = self._vrate(ac, hist, now)
        smooth = ac if vr == ac.vertical_rate else replace(ac, baro_rate=vr, geom_rate=None)
        p = classify(smooth, self.procedures, self.ceiling_ft, self.radius_nm)     # the snapshot, on the smoothed rate
        if p.kind == OTHER_GROUND:
            return p
        was_inbound = now - self._inbound.get(h, -1e9) < INBOUND_KEEP_S
        if p.kind == GROUND and ac.alt_baro != "ground" and was_inbound and self._descended.get(h) \
                and (ac.gs is None or ac.gs >= LANDED_KT):
            # an arrival read on the ground by inference alone at flying speed: a float or a low approach (level a
            # few feet up, or a few hundred on a high-pressure day) is not down; rule 5 decides, below LANDED_KT
            p = classify(smooth, self.procedures, self.ceiling_ft, self.radius_nm, infer_ground=False)
        trend = self._trend(hist, now, fd, trail)
        to_go_dec = self._approaching(h, now, p)
        if p.kind == GROUND:
            self._inbound.pop(h, None)          # landed: whatever it does next is a departure
            self._descended.pop(h, None)
            self._held.pop(h, None)
            self._on_field[h] = now
            return p
        agl = None if alt is None else alt - ELEV_FT
        climbing = vr is not None and vr > VS_FPM
        descending = vr is not None and vr < -VS_FPM
        closing, opening = trend == "closing", trend == "opening"
        from_field = now - self._on_field.get(h, -1e9) < FIELD_RECENT_S
        near = Phase(NEAR, dist_nm=fd)
        # a strong climb away from an "arrival" never once seen descending in: it was a departure misread
        if was_inbound and not self._descended.get(h) and vr is not None and vr > STRONG_CLIMB_FPM and opening:
            self._inbound.pop(h, None)
            self._held.pop(h, None)
            was_inbound = False
        if p.kind == ARRIVING and not climbing:
            getting_closer = closing or to_go_dec or (was_inbound and bool(p.approach))   # still flying its approach
            first = not was_inbound
            blocked = first and p.runway is not None and (
                past_threshold(ac.lat, ac.lon, p.runway)
                or (p.dist_nm is not None and p.dist_nm < SHORT_FINAL_NM and not descending))
            vetoed = opening and not p.approach        # an approach may lead away before it turns in: its to-go says
            # back to land after being on the field: descending and closing in, or descending lined up on a runway
            # end's final (a tight turn-back is down before 15 s of closing can show, #313)
            if from_field:
                ok = descending and (getting_closer or lined_up(ac, p.runway))
            else:
                ok = descending or getting_closer
            if ok and not blocked and not vetoed:
                self._held[h] = (p, now)
                self._departed.pop(h, None)
                self._inbound[h] = now
                self._descended[h] = self._descended.get(h, False) or descending
                if p.runway and ac.gs is not None and ac.gs >= FIXED_WING_ARRIVAL_KT and ac.category not in ROTOR_LIKE:
                    self._fixed[h] = True
                self._on_field.pop(h, None)     # came back to land: what it does next is up to it
                return p
        fixed = ac.category in FIXED_WING or self._fixed.get(h, False)
        band = RUNWAY_AGL_FT if fixed else LOW_SLOW_AGL_FT
        runway = on_runway(ac.lat, ac.lon, ac.track) and (agl is None or agl < band) and not climbing
        tentative = False
        if runway and was_inbound and self._descended.get(h):
            runway = ac.gs is not None and ac.gs < LANDED_KT       # a balked landing at 50 ft is not down
        elif runway:
            moving = (ac.gs is None or ac.gs >= RUNWAY_MIN_KT) and not descending
            if fixed:
                # a roll speeds up; a low pass along the runway (never seen descending) holds its speed. With no
                # earlier speed to judge by, it reads on the ground but is not taken as on the field yet.
                rolling = moving and self._accelerating(hist, now, ac.gs)
                tentative = moving and not rolling and not self._can_judge(hist, now) \
                    and (ac.gs is None or ac.gs < ROLL_MAX_KT)
                runway = rolling
            else:
                runway = moving and (ac.gs is None or ac.gs < ROLL_MAX_KT or self._accelerating(hist, now, ac.gs))
        # slow and low on the airport after landing or taking off here: taxiing, parked (no ground flag). Only with
        # that evidence, and for a helicopter (it flies slow and low) only below LOW_SLOW_AGL_FT.
        if not runway and fd <= GROUND_RADIUS_NM and agl is not None and agl < band and ac.gs is not None \
                and ac.gs < LANDED_KT and not climbing and (from_field or (was_inbound and self._descended.get(h))):
            runway = True
        if not runway and climbing and on_runway(ac.lat, ac.lon, ac.track) and agl is not None and agl < band \
                and (ac.gs is None or ac.gs >= RUNWAY_MIN_KT) and not (was_inbound and self._descended.get(h)):
            self._on_field[h] = now             # lifting off: first seen climbing low over the runway, along it
            self._inbound.pop(h, None)
            self._held.pop(h, None)
            from_field, was_inbound = True, False
        if tentative and not runway:
            return Phase(GROUND, dist_nm=fd)
        if runway:                              # the takeoff roll, a landing roll, a touch-and-go, the taxiways
            self._on_field[h] = now
            self._inbound.pop(h, None)
            self._descended.pop(h, None)
            self._held.pop(h, None)
            return Phase(GROUND, dist_nm=fd)
        in_area = fd <= self.radius_nm and (alt is None or alt < DEPARTED_MAX_FT)
        returning = (closing and not climbing) or (descending and not opening)   # climbing out over the runway closes too
        flying = (ac.gs is not None and ac.gs >= FLYING_KT) or climbing or (agl is not None and agl > band)
        if from_field and in_area:
            if now - self._on_field.get(h, -1e9) <= LIFTOFF_S and not descending:
                returning = False               # over the rest of the runway after lift-off: it closes on the field
            return self._leaving(h, now, fd, returning, climbing, opening, flying)
        close_in = fd <= MANEUVER_NM and (agl is None or agl < MANEUVER_MAX_AGL) and (ac.gs is None or ac.gs <= MANEUVER_MAX_KT)
        if was_inbound:
            if not climbing and not opening and (closing or to_go_dec):
                self._inbound[h] = now
                if p.kind == ARRIVING:
                    return p
                return Phase(ARRIVING, dist_nm=fd, eta_s=_eta(fd, ac.gs))          # vectored, level or descending in
            held = self._held.get(h)
            if held and now - held[1] < PHASE_HOLD_S and not climbing and not opening:
                return Phase(held[0].kind, held[0].runway, p.dist_nm, held[0].eta_s, held[0].approach)
            self._held.pop(h, None)
            if close_in or p.kind in (ARRIVING, DEPARTING):
                return near                     # a go-around, a missed approach, vectors away
            return p
        if p.kind == DEPARTING:
            return self._leaving(h, now, fd, closing, climbing, opening)
        if p.kind == ARRIVING:
            return near                         # lined up, but level and not closing yet, or climbing, or opening
        if now - self._departed.get(h, -1e9) < DEPARTED_KEEP_S and in_area and p.kind in (LOW, OVERHEAD, OVERFLIGHT):
            return self._leaving(h, now, fd, returning, climbing, opening, flying)
        return p


# ---- the track store (shortfinal common/models.py TrackStore, by the feed's clock) ---------------------------------------


@dataclass
class Track:
    plane: Plane
    pos_time: float | None
    msg_time: float
    trail: deque = field(default_factory=deque)        # (feed time, lat, lon), oldest first
    # the long, sparse one (HIST_SPACING_S): (feed time, lat, lon, alt, track, gs), alt "ground" on the ground
    hist: deque = field(default_factory=lambda: deque(maxlen=HIST_POINTS))
    jumps: int = 0
    turn: float | None = None                           # deg/s (+ right): the feed's, else from its last two fixes


class Tracks:
    def __init__(self, radius_nm: float = RADIUS_NM, drop_s: float = DROP_S):
        self.radius_nm, self.drop_s = radius_nm, drop_s
        self.hist_nm: float | None = None               # the Setting's radius: the history is kept inside it (None: radius_nm)
        self.tracks: dict[str, Track] = {}
        self.now: float | None = None

    def update(self, snap: Snapshot) -> None:
        if self.now is not None and snap.now - self.now > self.drop_s:
            self.tracks.clear()                         # nobody looked for a while: start afresh
        self.now = max(snap.now, self.now or 0.0)
        for ac in snap.planes:
            if ac.has_position and nm(ARP[0], ARP[1], ac.lat, ac.lon) > self.radius_nm * 1.5:
                self.tracks.pop(ac.hex, None)
                continue
            pos_time = (snap.now - (ac.seen_pos if ac.seen_pos is not None else ac.seen)) if ac.has_position else None
            t = self.tracks.get(ac.hex)
            if t is None:
                t = self.tracks[ac.hex] = Track(ac, pos_time, snap.now - ac.seen)
                t.turn = self._turn(None, None, ac, pos_time)
            else:
                if pos_time is not None and t.pos_time is not None and pos_time < t.pos_time:
                    ac, pos_time = replace(ac, lat=t.plane.lat, lon=t.plane.lon, source=t.plane.source, band=t.plane.band, feed=t.plane.feed), None   # an older fix than ours
                elif pos_time is not None and self._jumped(t, ac, pos_time):
                    ac, pos_time = replace(ac, lat=t.plane.lat, lon=t.plane.lon, source=t.plane.source, band=t.plane.band, feed=t.plane.feed), None   # a glitch: keep the last good
                if pos_time is not None and pos_time != t.pos_time:      # a new fix (none across a jump: its trail is gone)
                    t.turn = self._turn(t.plane, t.pos_time, ac, pos_time) if t.trail else self._turn(None, None, ac, pos_time)
                t.plane = ac
                t.msg_time = snap.now - ac.seen
                if pos_time is not None:
                    t.pos_time = pos_time
            if ac.has_position and pos_time is not None:
                self._trail(t, pos_time, ac)
                self._hist(t, pos_time, ac)
        for h, t in list(self.tracks.items()):
            last = t.pos_time if t.pos_time is not None else t.msg_time
            if self.now - last > self.drop_s:
                del self.tracks[h]

    @staticmethod
    def _jumped(t: Track, ac: Plane, when: float) -> bool:
        prev = t.plane
        if not (prev.has_position and t.pos_time is not None):
            return False
        moved = metres(prev.lat, prev.lon, ac.lat, ac.lon)
        if moved < JUMP_MIN_M:
            t.jumps = 0
            return False
        dt = max(when - t.pos_time, 1.0)
        gs = ac.gs if ac.gs is not None else prev.gs
        limit = max(JUMP_KT_FLOOR, 2 * gs + 100) if gs is not None else 800.0
        if moved / dt <= limit * NM_M / 3600:
            t.jumps = 0
            return False
        t.jumps += 1
        if t.jumps < JUMP_ACCEPT_AFTER:
            return True
        t.jumps = 0
        t.trail.clear()              # it really is there: start its trail over, no spike
        t.hist.clear()
        return False

    @staticmethod
    def _turn(prev: Plane | None, prev_time: float | None, ac: Plane, when: float | None) -> float | None:
        """How fast it is turning, deg/s (+ right): the feed's track_rate, else the change of track between its last
        two fixes. None when neither says (no track, the fixes too close or too far apart in time). The page bends
        its short prediction by it (aircraft.js); it is never shown as a number."""
        if ac.track_rate is not None:
            return max(-MAX_TURN_DPS, min(MAX_TURN_DPS, ac.track_rate))
        if prev is None or prev_time is None or when is None or prev.track is None or ac.track is None:
            return None
        dt = when - prev_time
        if not TURN_GAP_S[0] <= dt <= TURN_GAP_S[1]:
            return None
        return max(-MAX_TURN_DPS, min(MAX_TURN_DPS, wrap180(ac.track - prev.track) / dt))

    @staticmethod
    def _trail(t: Track, when: float, ac: Plane) -> None:
        """shortfinal's TrackStore._extend_trail: a point after TRAIL_SPACING_M or TRAIL_MAX_GAP_S, a parked one
        refreshed in place (no stack of points), the oldest let go after TRAIL_S."""
        trail = t.trail
        last = trail[-1] if trail else None
        moved = metres(last[1], last[2], ac.lat, ac.lon) if last else None
        if last is None or (moved >= 1.0 and (moved >= TRAIL_SPACING_M or when - last[0] >= TRAIL_MAX_GAP_S)):
            trail.append((when, ac.lat, ac.lon))
        elif moved < 1.0 and when - last[0] >= TRAIL_MAX_GAP_S:
            trail[-1] = (when, last[1], last[2])
        while trail and when - trail[0][0] > TRAIL_S:
            trail.popleft()

    def _hist(self, t: Track, when: float, ac: Plane) -> None:
        """The long history (the emergency trail): a point at most every HIST_SPACING_S, a parked one refreshed in place,
        none outside the radius (and what it had is let go: it left)."""
        hist = t.hist
        if nm(ARP[0], ARP[1], ac.lat, ac.lon) > (self.radius_nm if self.hist_nm is None else self.hist_nm):
            hist.clear()
            return
        last = hist[-1] if hist else None
        if last is not None and when - last[0] < HIST_SPACING_S:
            return
        alt = ac.alt_baro if ac.alt_baro is not None else _r(ac.alt_geom)
        if last is not None and metres(last[1], last[2], ac.lat, ac.lon) < 1.0:
            hist[-1] = (when, last[1], last[2], alt, ac.track, ac.gs)
        else:
            hist.append((when, ac.lat, ac.lon, alt, ac.track, ac.gs))

    def live(self) -> list[Track]:
        return [t for t in self.tracks.values() if t.plane.has_position and t.pos_time is not None]


# ---- facts ADS-B doesn't carry: the airline (FAA JO 7340.2), the make and model (the FAA registry) ------------------------

AIRLINE_CALLSIGN = re.compile(r"^([A-Z]{3})(\d[0-9A-Z]{0,3})$")    # DAL2300, RPA5840, EJA14


def load_airlines(path: str | Path | None = AIRLINES_FILE) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        with open(path, newline="") as f:
            for row in csv.DictReader(f):
                if row.get("designator") and row.get("company"):
                    out[row["designator"]] = re.sub(r"\s*\([^)]*\)\s*$", "", row["company"]).title()   # "(INDIANAPOLIS, IN)" off
    except (OSError, TypeError):
        pass
    return out


KINDS = {"1": "glider", "2": "balloon", "3": "blimp", "4": "airplane", "5": "airplane", "6": "helicopter",
         "7": "weight-shift", "8": "powered parachute", "9": "gyroplane", "H": "hybrid lift", "O": "other"}
ENGINES = {"0": "", "1": "piston", "2": "turboprop", "3": "turboshaft", "4": "turbojet", "5": "turbofan", "6": "ramjet",
           "7": "2-cycle", "8": "4-cycle", "10": "electric", "11": "rotary"}


# The FAA's TYPE REGISTRANT: kept (never the name) so an operator name from a feed is shown only for a company or a
# government, never for a private person (#161's rule, #235): 1 individual, 2 partnership, 4 co-owned, 9 non-citizen
# co-owned are people; these are not.
COMPANY_REGISTRANTS = {"3": "corporation", "5": "government", "7": "LLC", "8": "non-citizen corporation"}


def build_registry(blob: bytes, con: sqlite3.Connection) -> int:
    """MASTER.txt and ACFTREF.txt from ReleasableAircraft.zip into `con`: the N-number, model code, year and the type of
    registrant (individual, corporation ...: COMPANY_REGISTRANTS) by ICAO address; make, model, kind and engines by model
    code. Never a name or an address. Returns the aircraft read."""
    z = zipfile.ZipFile(io.BytesIO(blob))
    names = {n.upper(): n for n in z.namelist()}
    if "MASTER.TXT" not in names or "ACFTREF.TXT" not in names:
        raise ValueError("not the FAA registry (no MASTER.txt / ACFTREF.txt)")
    con.executescript("DROP TABLE IF EXISTS aircraft; DROP TABLE IF EXISTS models;"
                      "CREATE TABLE aircraft (hex TEXT PRIMARY KEY, n TEXT, mdl TEXT, year TEXT, kind TEXT, eng TEXT, "
                      "reg_type TEXT);"
                      "CREATE TABLE models (code TEXT PRIMARY KEY, mfr TEXT, model TEXT, kind TEXT, eng TEXT, engines INTEGER);")

    def rows(name: str):
        with z.open(names[name]) as f:
            r = csv.reader(io.TextIOWrapper(f, encoding="utf-8-sig", errors="replace", newline=""))
            head = [h.strip().upper() for h in next(r)]
            for row in r:
                yield {h: (row[i].strip() if i < len(row) else "") for i, h in enumerate(head) if h}

    n = 0
    batch = []
    for d in rows("MASTER.TXT"):
        hx = d.get("MODE S CODE HEX", "").lower()
        if not re.fullmatch(r"[0-9a-f]{6}", hx) or not d.get("N-NUMBER"):
            continue
        batch.append((hx, "N" + d["N-NUMBER"], d.get("MFR MDL CODE", ""), d.get("YEAR MFR", ""),
                      d.get("TYPE AIRCRAFT", ""), d.get("TYPE ENGINE", ""), d.get("TYPE REGISTRANT", "")[:1]))
        n += 1
        if len(batch) >= 5000:
            con.executemany("INSERT OR REPLACE INTO aircraft VALUES (?,?,?,?,?,?,?)", batch)
            batch = []
    con.executemany("INSERT OR REPLACE INTO aircraft VALUES (?,?,?,?,?,?,?)", batch)
    models = []
    for d in rows("ACFTREF.TXT"):
        if d.get("CODE"):
            try:
                engines = int(d.get("NO-ENG") or 0)
            except ValueError:
                engines = 0
            models.append((d["CODE"], d.get("MFR", ""), d.get("MODEL", ""), d.get("TYPE-ACFT", ""), d.get("TYPE-ENG", ""), engines))
    con.executemany("INSERT OR REPLACE INTO models VALUES (?,?,?,?,?,?)", models)
    con.commit()
    if not n:
        raise ValueError("no aircraft in MASTER.txt")
    return n


def _build_into(blob: bytes, con: sqlite3.Connection, at: float) -> int:
    n = build_registry(blob, con)
    con.executescript("DROP TABLE IF EXISTS meta; CREATE TABLE meta (at REAL, n INTEGER);")
    con.execute("INSERT INTO meta VALUES (?, ?)", (at, n))
    con.commit()
    return n


def build_registry_file(blob: bytes, path: str | Path, at: float | None = None) -> int:
    """ReleasableAircraft.zip -> the registry's SQLite file (aircraft/faa_registry.sqlite in the state folder), built
    beside it and swapped in. The number of aircraft. Also `python -m sizeup.aircraft build-registry <zip> <out>`:
    registry.faa.gov refuses scripted downloads (HTTP 403 from its bot protection, 2026-11), so a copy downloaded in
    a browser can be built by hand and put where the hub restores its caches from (sizeup/cachesync.py)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(str(tmp))
    try:
        n = _build_into(blob, con, time.time() if at is None else at)
    except BaseException:
        con.close()
        tmp.unlink(missing_ok=True)              # never a half-built file left beside it
        raise
    con.close()
    tmp.replace(path)
    return n


def read_bounded(path: str | Path, limit: int) -> bytes:
    """A local file, at most `limit` bytes (a FIFO, /dev/zero or a huge file: ValueError, not all of memory)."""
    with open(path, "rb") as fh:
        blob = fh.read(limit + 1)
    if len(blob) > limit:
        raise ValueError(f"{Path(path).name}: larger than {limit // (1024 * 1024)} MB")
    return blob


class _SafeRedirect(HTTPRedirectHandler):
    """The registry download's redirects: https only, and never to this machine, a private network or a link-local
    address (169.254.169.254: the cloud's metadata service)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        why = unsafe_url(newurl)
        if why:
            raise URLError(f"redirect refused: {why}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def unsafe_url(url: str) -> str:
    """Why `url` isn't one the registry may be fetched from, "" when it may: https, a public address."""
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname:
        return f"not https ({url[:80]})"
    try:
        addrs = {ai[4][0] for ai in socket.getaddrinfo(u.hostname, u.port or 443, proto=socket.IPPROTO_TCP)}
    except OSError as e:
        return f"{u.hostname}: {e}"
    for a in addrs:
        ip = ipaddress.ip_address(a.split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return f"{u.hostname} is {a}, not a public address"
    return ""


def registry_get(url: str, timeout: float, limit: int, headers: dict | None = None) -> tuple[int, dict, bytes]:
    """The FAA registry's download (or [aircraft] registry_url's https copy): like http_get, its redirects checked
    (_SafeRedirect)."""
    req = Request(url, headers={"User-Agent": UA, **(headers or {})})
    with build_opener(_SafeRedirect).open(req, timeout=timeout) as r:
        body = r.read(limit + 1)
        if len(body) > limit:
            raise ValueError(f"more than {limit // (1024 * 1024)} MB")
        return r.status, {k.lower(): v for k, v in r.headers.items()}, body


def _span(s: float) -> str:
    return f"{s / 3600:.0f} h" if s >= 3600 else f"{s / 60:.0f} min" if s >= 60 else f"{s:.0f} s"


def _title(s: str) -> str:
    """BOMBARDIER INC -> Bombardier Inc; model codes (CL-600-2B16, ERJ 170-200 LR) as they are."""
    return " ".join(w if any(c.isdigit() for c in w) else w.title() for w in s.split())


class Registry:
    """The FAA Releasable Aircraft Database, by ICAO address. Fetched by the hub weekly once someone has looked."""

    def __init__(self, url: str = "", cache_dir: str | Path | None = None, fetch: Callable | None = None,
                 log: Callable[[str], None] = print, clock: Callable[[], float] = time.time):
        self.url = url
        self.path = Path(cache_dir) / "faa_registry.sqlite" if cache_dir else None
        self.fetch, self.log, self.clock = fetch, log, clock
        self._lock = threading.Lock()
        self.con: sqlite3.Connection | None = None
        self.st = {"at": None, "error": "", "next": 0.0, "fails": 0, "n": 0, "retry_at": None}
        self._logged: tuple[str, float] | None = None      # the last error logged, and when (REGISTRY_LOG_S)
        self._busy = False
        self._open()

    def _open(self) -> None:
        if not self.path or not self.path.is_file():
            return
        try:
            con = sqlite3.connect(str(self.path), check_same_thread=False)
            at, n = con.execute("SELECT at, n FROM meta").fetchone()
            self.con = con
            self.st.update(at=float(at), n=int(n), next=float(at) + REGISTRY_EVERY_S)
            if "reg_type" not in {r[1] for r in con.execute("PRAGMA table_info(aircraft)")}:
                self.st["next"] = 0.0           # built before #235: kept for the types, fetched afresh when next looked at
        except (sqlite3.Error, TypeError, ValueError) as e:
            self.log(f"aircraft: FAA registry cache not read ({type(e).__name__}); fetching afresh")

    def _can(self) -> bool:
        return bool(self.url) and (self.fetch is not None or "://" not in self.url)    # (a file needs no fetch)

    def due(self) -> bool:
        return self._can() and not self._busy and self.clock() >= self.st["next"]

    def refresh(self) -> bool:
        """Fetch and build now. True when read. Never raises."""
        if not self._can() or self._busy:
            return False
        self._busy = True
        now = self.clock()
        try:
            if "://" not in self.url:             # [aircraft] registry_url: a zip downloaded by hand (the FAA site
                blob = read_bounded(self.url, MAX_REGISTRY_BYTES)    # refuses scripts: see build_registry_file)
            else:
                code, _, blob = self.fetch(self.url, 300.0, MAX_REGISTRY_BYTES, {})
                if code != 200:
                    raise HTTPError(self.url, code, f"HTTP {code}", None, None)
            if self.path:
                n = build_registry_file(blob, self.path, now)
                con = sqlite3.connect(str(self.path), check_same_thread=False)
            else:
                con = sqlite3.connect(":memory:", check_same_thread=False)
                n = _build_into(blob, con, now)
        except Exception as e:  # network, a bad zip, a full disk: try again later, the layer works without it
            self.st["fails"] += 1
            refused = isinstance(e, HTTPError) and e.code in (401, 403, 451)
            wait = REGISTRY_REFUSED_S if refused else \
                min(REGISTRY_BACKOFF_S[1], REGISTRY_BACKOFF_S[0] * 2 ** min(self.st["fails"] - 1, 30))
            err = f"{type(e).__name__}: {getattr(e, 'reason', e)}"[:160]
            self.st.update(error=err, next=now + wait, retry_at=now + wait)
            # The FAA's bot protection refused us every hour for weeks: one line the first time, then once a day
            # while it goes on (the copy we have, if any, is still used: self.con is kept)
            if self._logged is None or self._logged[0] != err or now - self._logged[1] >= REGISTRY_LOG_S:
                kept = f"; using the copy of {tz.clock(self.st['at'], '%Y-%m-%d')}" if self.con is not None and self.st["at"] else \
                    "; no copy yet: types from the feeds only"
                self.log(f"aircraft: FAA registry not read: {err}{kept}; next try in {_span(wait)}"
                         + (" (refused: the FAA site blocks scripted downloads; [aircraft] registry_url can name a "
                            "copy downloaded by hand)" if refused else ""))
                self._logged = (err, now)
            return False
        finally:
            self._busy = False
        with self._lock:
            old, self.con = self.con, con
        if old is not None:
            try:
                old.close()
            except sqlite3.Error:
                pass
        self.st.update(at=now, n=n, error="", fails=0, next=now + REGISTRY_EVERY_S, retry_at=None)
        self._logged = None
        self.log(f"aircraft: FAA registry: {n} US aircraft")
        return True

    def lookup(self, hex_: str) -> dict | None:
        """{n, make, model, year, kind, engines, company} for a US aircraft, else None. company: what kind of company or
        government the registrant is ("LLC", "corporation" ...), "" for a person (or not known): never a name."""
        if not re.fullmatch(r"[0-9a-f]{6}", hex_ or ""):
            return None
        with self._lock:
            if self.con is None:
                return None
            try:
                row = self.con.execute("SELECT a.n, a.year, a.kind, a.eng, m.mfr, m.model, m.kind, m.engines, a.reg_type "
                                       "FROM aircraft a LEFT JOIN models m ON m.code = a.mdl WHERE a.hex = ?",
                                       (hex_,)).fetchone()
            except sqlite3.OperationalError:          # a cache from before #235 (no reg_type): fetched afresh soon
                try:
                    row = self.con.execute("SELECT a.n, a.year, a.kind, a.eng, m.mfr, m.model, m.kind, m.engines, '' "
                                           "FROM aircraft a LEFT JOIN models m ON m.code = a.mdl WHERE a.hex = ?",
                                           (hex_,)).fetchone()
                except sqlite3.Error:
                    return None
            except sqlite3.Error:
                return None
        if not row:
            return None
        n, year, kind, eng, mfr, model, mkind, engines, reg_type = row
        return {"n": n, "make": _title(mfr or ""), "model": (model or "").strip(), "year": year or "",
                "kind": KINDS.get((kind or mkind or "").strip(), ""), "engine": ENGINES.get((eng or "").strip(), ""),
                "engines": engines or 0, "company": COMPANY_REGISTRANTS.get((reg_type or "").strip(), "")}

    def public(self) -> dict:
        return {"at": self.st["at"], "n": self.st["n"], "error": self.st["error"], "credit": REGISTRY_CREDIT if self.st["at"] else ""}

    def health(self) -> dict:
        """Settings > Station > Health's row: ok (with its date), or why not and when it tries again."""
        st = self.st
        state = "off" if not self.url else "error" if st["error"] else "ok" if st["at"] else "starting"
        why = st["error"] + (" (the copy we have is used)" if st["error"] and self.con is not None else "")
        title = " · ".join(x for x in (f"{st['n']} US aircraft" if st["at"] else "",
                                       f"{st['fails']} failure(s) in a row" if st["fails"] else "",
                                       f"next try {tz.clock(st['retry_at'], '%m-%d %H:%M')}" if st["error"] and st["retry_at"] else "") if x)
        return {"key": "aircraft:registry", "label": "Aircraft: FAA registry", "state": state, "why": why, "at": st["at"],
                "fallback": "types from the feeds", "title": title}


# ---- the feeds -----------------------------------------------------------------------------------------------------------


class RateLimited(Exception):
    """HTTP 429. retry_after_s: the server's Retry-After, None when it sent none (then we back off exponentially)."""

    def __init__(self, retry_after_s: float | None):
        super().__init__("rate limited (HTTP 429)" + (f", Retry-After {retry_after_s:.0f} s" if retry_after_s else ""))
        self.retry_after_s = retry_after_s


class Feed:
    """One source of aircraft: read() -> Snapshot, or raises. st: its schedule and health (AircraftLayer). local: ours
    (a file here, or the station's forwarded copy): cheap to read, never rested long."""
    key = ""
    st: dict = {}
    local = False

    def read(self) -> Snapshot:
        raise NotImplementedError

    def meta(self) -> dict:
        return {"key": self.key, **FEEDS[self.key]}


class ApiFeed(Feed):
    """adsb.lol or adsb.fi: a point query around HPN (same readsb-like JSON)."""

    def __init__(self, key: str, url_template: str, radius_nm: float, fetch: Callable | None = None):
        self.key = key
        self.template, self.radius_nm = url_template, float(radius_nm)   # radius_nm: the layer widens it (#260)
        self.fetch = fetch or KeepAlive()        # its own connection, kept open between reads (one TLS handshake)

    @property
    def url(self) -> str:
        return self.template.format(lat=f"{ARP[0]:.4f}", lon=f"{ARP[1]:.4f}", radius=int(math.ceil(self.radius_nm)))

    @staticmethod
    def _retry_after(headers) -> float | None:
        try:
            retry = float((headers or {}).get("Retry-After", "") or (headers or {}).get("retry-after", "") or 0)
        except (TypeError, ValueError, AttributeError):
            retry = 0.0
        if retry != retry:                       # NaN
            return None
        # capped (#542 review): "1e12", "inf" or "1e400" rested a feed for ever, and two such answers stopped the
        # layer and the emergency watch
        return min(retry, RETRY_AFTER_MAX_S) if retry > 0 else None

    def read(self) -> Snapshot:
        try:
            code, headers, body = self.fetch(self.url, TIMEOUT_S, MAX_FEED_BYTES, {"Accept": "application/json"})
        except HTTPError as e:
            if e.code == 429:
                raise RateLimited(self._retry_after(e.headers)) from e
            raise
        if code == 429:
            raise RateLimited(self._retry_after(headers))
        if code != 200:
            raise HTTPError(self.url, code, f"HTTP {code}", None, None)
        return parse_snapshot(json.loads(body))


class KeepAlive:
    """An API feed's HTTP client: one connection kept open between reads (adsb.lol's failures from the hub were TLS
    handshakes timing out: one handshake now, not one every 5 s), the connect and the handshake bounded by CONNECT_S
    and the answer by READ_S (urllib gave each step the whole 10 s, and a new handshake every read). A connection
    the server closed meanwhile is opened again once. GET only; (status, headers lower-cased, body) for any status,
    errors as URLError (where it failed: "connect" or "read") or OSError. One read at a time: a second caller while
    one is in flight gets its own one-off connection."""

    def __init__(self, connect_s: float | None = None, read_s: float | None = None, context: ssl.SSLContext | None = None):
        self.connect_s = CONNECT_S if connect_s is None else connect_s
        self.read_s = READ_S if read_s is None else read_s
        self.context = context
        self.conn: http.client.HTTPConnection | None = None
        self.origin: tuple | None = None
        self._lock = threading.Lock()
        self.opened = 0                          # connections made (the tests: reuse)

    def close(self) -> None:
        c, self.conn, self.origin = self.conn, None, None
        if c is not None:
            try:
                c.close()
            except OSError:
                pass

    def _open(self, u, origin) -> http.client.HTTPConnection:
        if u.scheme == "https":
            ctx = self.context or ssl.create_default_context()
            c = http.client.HTTPSConnection(u.hostname, u.port, timeout=self.connect_s, context=ctx)
        else:
            c = http.client.HTTPConnection(u.hostname, u.port, timeout=self.connect_s)
        try:
            c.connect()                          # TCP and TLS, both within connect_s
        except (OSError, http.client.HTTPException) as e:
            c.close()
            raise URLError(f"connect: {getattr(e, 'reason', None) or e or type(e).__name__}") from e
        c.sock.settimeout(self.read_s)
        self.opened += 1
        return c

    def __call__(self, url: str, timeout: float, limit: int, headers: dict | None = None) -> tuple[int, dict, bytes]:
        if not self._lock.acquire(blocking=False):
            return KeepAlive(self.connect_s, self.read_s, self.context)._get(url, limit, headers, keep=False)
        try:
            return self._get(url, limit, headers, keep=True)
        finally:
            self._lock.release()

    def _get(self, url: str, limit: int, headers: dict | None, keep: bool) -> tuple[int, dict, bytes]:
        u = urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise URLError(f"not an http(s) address: {url[:80]}")
        origin = (u.scheme, u.hostname, u.port)
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        hdrs = {"User-Agent": UA, "Accept-Encoding": "gzip", **(headers or {})}
        # The whole read, connect to last byte, within connect_s + read_s: the socket timeout bounds each recv only,
        # so a server trickling a byte every few seconds (headers or body) would hold the feed for ever (#542 review:
        # the emergency watch stuck on a trickling primary). Past the deadline a timer shuts the socket down.
        total = self.connect_s + self.read_s
        deadline = time.monotonic() + total
        for attempt in (0, 1):
            reused = self.conn is not None and self.origin == origin
            if not reused:
                self.close()
                self.conn, self.origin = self._open(u, origin), origin
            conn, late = self.conn, threading.Event()

            def cut(conn=conn, late=late) -> None:
                late.set()
                try:
                    if conn.sock is not None:
                        conn.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            timer = threading.Timer(max(0.01, deadline - time.monotonic()), cut)
            timer.daemon = True
            timer.start()
            try:
                self.conn.request("GET", path, headers=hdrs)
                r = self.conn.getresponse()
                body = r.read(limit + 1)
            except (OSError, http.client.HTTPException) as e:
                self.close()
                if late.is_set():
                    raise URLError(f"read: no whole answer within {total:g} s") from e
                # a kept connection the server had closed (idle): once more on a new one. Not after a timeout.
                if reused and attempt == 0 and not isinstance(e, TimeoutError) and not isinstance(e, socket.timeout):
                    continue
                raise URLError(f"read: {getattr(e, 'reason', None) or e or type(e).__name__}") from e
            finally:
                timer.cancel()
            if late.is_set():                    # cut just as the last byte came: not to be trusted, nor kept
                self.close()
                raise URLError(f"read: no whole answer within {total:g} s")
            hs = {k.lower(): v for k, v in r.getheaders()}
            if not keep or r.will_close:
                self.close()
            if hs.get("content-encoding", "").lower() == "gzip":
                d = zlib.decompressobj(16 + zlib.MAX_WBITS)
                body = d.decompress(body, limit + 1)
            if len(body) > limit:
                self.close()
                raise ValueError(f"more than {limit // (1024 * 1024)} MB")
            return r.status, hs, body
        raise URLError("read: no answer")       # (not reached)


class ReceiverFeed(Feed):
    """Our receiver: readsb / dump1090 (1090 MHz) and dump978-fa (978 MHz UAT) aircraft.json, each a path or an
    http(s) URL, merged by ICAO address. Read only: this never starts a decoder or opens a dongle (the station's own
    decoder is its own service: sizeup/radio/adsbd.py)."""
    key = "receiver"
    local = True

    def __init__(self, src_1090: str, src_978: str, fetch: Callable, clock: Callable[[], float] = time.time):
        self.srcs = {b: s for b, s in (("1090", src_1090), ("978", src_978)) if s}
        self.fetch, self.clock = fetch, clock
        self.bands = {b: {"src": s, "at": None, "n": 0, "error": ""} for b, s in self.srcs.items()}

    def _get(self, src: str) -> bytes:
        if urlsplit(src).scheme in ("http", "https"):
            code, _, body = self.fetch(src, TIMEOUT_S, MAX_FEED_BYTES, {"Accept": "application/json"})
            if code != 200:
                raise HTTPError(src, code, f"HTTP {code}", None, None)
            return body
        p = Path(src)
        if p.stat().st_size > MAX_FEED_BYTES:
            raise ValueError("aircraft.json larger than 4 MB")
        return p.read_bytes()

    def read(self) -> Snapshot:
        parts, why = [], []
        now = self.clock()
        for band, src in self.srcs.items():
            st = self.bands[band]
            try:
                snap = parse_snapshot(json.loads(self._get(src)), band)
            except (OSError, ValueError, HTTPError, URLError) as e:
                st["error"] = f"{type(e).__name__}: {getattr(e, 'reason', e)}"[:120]
                why.append(f"{band}: {st['error']}")
                continue
            st.update(at=snap.now, n=len(snap.planes))
            if now - snap.now > FEED_STALE_S:
                st["error"] = f"not updated for {now - snap.now:.0f} s (is the decoder running?)"
                why.append(f"{band}: {st['error']}")
                continue
            st["error"] = ""
            parts.append(snap)
        if not parts:
            raise RuntimeError("receiver: " + ("; ".join(why) or "no source"))
        return merge(parts)


def http_get(url: str, timeout: float, limit: int, headers: dict | None = None) -> tuple[int, dict, bytes]:
    """(status, headers, body): urllib, GET only, the shared User-Agent. Errors as HTTPError / URLError / OSError."""
    req = Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urlopen(req, timeout=timeout) as r:
        body = r.read(limit + 1)
        if len(body) > limit:
            raise ValueError(f"more than {limit // (1024 * 1024)} MB")
        return r.status, {k.lower(): v for k, v in r.headers.items()}, body


# ---- the provider -----------------------------------------------------------------------------------------------------


def _thin(points: tuple, limit: int) -> tuple:
    """At most `limit` points, evenly thinned, always keeping the newest (shortfinal core/state.py _thin)."""
    if len(points) <= limit:
        return points
    step = len(points) / (limit - 1)
    return tuple(points[int(i * step)] for i in range(limit - 1)) + (points[-1],)


def _r(x: float | None, nd: int = 0):
    if x is None:
        return None
    return round(x, nd) if nd else int(round(x))


def _fix(p: tuple) -> dict:
    """A history point (Track.hist) as a fix: {lat, lon, alt, trk, gs, at}."""
    return {"lat": round(p[1], 5), "lon": round(p[2], 5), "alt": p[3], "trk": _r(p[4]), "gs": _r(p[5]),
            "at": round(p[0], 1)}


COMPASS =("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def where_from_hpn(lat: float, lon: float) -> str:
    """"1.4 nm SE of HPN"; "over the field" inside a quarter mile."""
    d = nm(ARP[0], ARP[1], lat, lon)
    if d < 0.25:
        return "over the field at HPN"
    return f"{d:.1f} nm {COMPASS[int((bearing(ARP[0], ARP[1], lat, lon) + 22.5) // 45) % 8]} of HPN"


DETAIL_FIELDS = ("flight", "squawk", "category", "reg", "type", "desc", "owner_op", "year")


def runway_relation(lat: float, lon: float) -> str:
    """"0.6 nm from the runway 34 end": the nearest runway end (FAA's threshold points, RUNWAY_ENDS)."""
    best = min(RUNWAY_ENDS, key=lambda r: nm(r[2], r[3], lat, lon))
    d = nm(best[2], best[3], lat, lon)
    return f"at the runway {best[1]} end" if d < 0.1 else f"{d:.1f} nm from the runway {best[1]} end"


def combine(snaps: list[tuple[str, Snapshot]], prefer: str = "receiver", lost_s: float | None = None) -> Snapshot:
    """The union of every feed's latest snapshot, one record per ICAO address: `prefer`'s (our receiver's) position
    for any aircraft it hears with a position no older than lost_s (RECEIVER_LOST_S; user, #235: "default to pull from
    live ADSB unless we lose the plane and ADSB.lol or another source still has the plane"), else the freshest
    position any feed has; a field only another feed has is kept (its details: the feed it came from). Each record
    says which feed its position came from (Plane.feed). Ages are rebased onto the newest clock."""
    lost_s = RECEIVER_LOST_S if lost_s is None else lost_s
    if not snaps:
        raise ValueError("no snapshot")
    now = max(s.now for _, s in snaps)
    best: dict[str, tuple[tuple, Plane]] = {}
    for key, snap in snaps:
        for pl in snap.planes:
            shift = now - snap.now
            pl = replace(pl, seen=pl.seen + shift, seen_pos=None if pl.seen_pos is None else pl.seen_pos + shift, feed=key)
            if pl.has_position:
                age = pl.seen_pos if pl.seen_pos is not None else pl.seen
                when = now - age
                rank = (1, 1 if key == prefer and age <= lost_s else 0, when)   # positioned; ours while fresh; freshest
            else:
                rank = (0, 1 if key == prefer else 0, now - pl.seen)
            have = best.get(pl.hex)
            if have is None:
                best[pl.hex] = (rank, pl)
                continue
            keep, other = (pl, have[1]) if rank > have[0] else (have[1], pl)
            fill = {k: getattr(other, k) for k in DETAIL_FIELDS if not getattr(keep, k) and getattr(other, k)}
            if fill.keys() & {"reg", "type", "desc", "owner_op"} and not keep.details:
                fill["details"] = other.feed
            keep = replace(keep, **fill)
            best[pl.hex] = (max(rank, have[0]), keep)
    return Snapshot(now, tuple(p for _, p in best.values()))


def operator_for(ac: Plane, reg: dict | None, airlines: dict[str, str]) -> tuple[str, str]:
    """(who operates it, where that came from): the airline its callsign names (FAA JO 7340.2: "airline"), else the
    feeds' owner / operator (ownOp: the feed's key) only when the FAA registry lists the registrant as a company or a
    government (COMPANY_REGISTRANTS); a private person's name is never shown (#161, #235). ("", "") otherwise."""
    m = AIRLINE_CALLSIGN.match(ac.flight or "")
    if m and airlines.get(m.group(1)):
        return airlines[m.group(1)], "airline"
    if ac.owner_op and reg and reg.get("company"):
        return _company(ac.owner_op), ac.details or ac.feed or "feed"
    return "", ""


ABBREVIATIONS = {"LLC", "LP", "LLP", "PLLC", "USA", "US", "NY", "NJ", "CT", "FAA", "NYPD", "FDNY", "NYS", "II", "III", "IV"}


def _company(s: str) -> str:
    """HEAVY METAL AIR LLC -> Heavy Metal Air LLC (the feeds write registrants in capitals)."""
    if s != s.upper():
        return s.strip()
    return " ".join(w if w in ABBREVIATIONS or any(c.isdigit() for c in w) else w.title() for w in s.split())


# ---- our receiver on the station, forwarded to the hub (#235) ------------------------------------------------------------
#
# The station reads its decoder's aircraft.json every second (sizeup/cloud/aircraftlink.py) and POSTs the hub
# /api/station/aircraft (the station token) with what changed: one compact list per aircraft (WIRE, ages in seconds
# before the post's own time, so the two clocks needn't agree), the ICAO addresses gone since, and a full list after
# anything went wrong. The hub keeps them (StationFeed) as the "receiver" feed: the same rules as a local receiver.

WIRE = ("hex", "lat", "lon", "alt", "gs", "trk", "vr", "sq", "em", "fl", "sp", "s", "rssi", "cat", "pos", "band", "tr")
WIRE_MAX = 300                 # aircraft per post (and kept on the hub): the nearest to HPN first
FORWARD_FAST_S = 1.0           # the station posts at most this often while someone looks (or an emergency is on) ...
FORWARD_SLOW_S = 5.0           # ... else this often (the emergency watch; an emergency squawk goes up at once)
FORWARD_AREA = 1.5             # x the radius around HPN: what the hub's track store keeps (Tracks); the station sends it for the largest radius
HEX = re.compile(r"~?[0-9a-f]{6}")


def _rnd(x, nd):
    return None if x is None else round(x, nd)


def wire(p: Plane) -> list:
    """One aircraft as the station sends it (WIRE's order): position to 5 decimals (~1 m), ages to 0.1 s."""
    return [p.hex, _rnd(p.lat, 5), _rnd(p.lon, 5), p.alt_baro if p.alt_baro is not None else _r(p.alt_geom),
            _rnd(p.gs, 1), _rnd(p.track, 1), _r(p.vertical_rate), p.squawk, p.emergency if p.emergency != "none" else "",
            p.flight, _rnd(p.seen_pos, 1), _rnd(p.seen, 1), _rnd(p.rssi, 1), p.category, p.source, p.band,
            _rnd(p.track_rate, 2)]


def _wnum(v, lo: float, hi: float) -> float | None:
    v = finite(v)
    return v if v is not None and lo <= v <= hi else None


def _wstr(v, n: int) -> str:
    return v.strip()[:n] if isinstance(v, str) else ""


def unwire(rec) -> dict | None:
    """A forwarded aircraft back as fields; None when it isn't one (the hub never trusts the shape)."""
    if not isinstance(rec, list) or len(rec) < 12:
        return None
    rec = rec + [None] * (len(WIRE) - len(rec))
    d = dict(zip(WIRE, rec))
    hx = d["hex"].lower() if isinstance(d["hex"], str) else ""
    if not HEX.fullmatch(hx):
        return None
    alt = d["alt"] if d["alt"] == "ground" else _wnum(d["alt"], -2000, 60000)
    lat, lon = _wnum(d["lat"], -90, 90), _wnum(d["lon"], -180, 180)
    if lat is None or lon is None:
        lat = lon = None
    return {"hex": hx, "lat": lat, "lon": lon, "alt": int(alt) if isinstance(alt, float) else alt,
            "gs": _wnum(d["gs"], 0, 2000), "trk": _wnum(d["trk"], 0, 360), "vr": _wnum(d["vr"], -20000, 20000),
            "sq": _wstr(d["sq"], 4), "em": _wstr(d["em"], 20).lower(), "fl": _wstr(d["fl"], 10),
            "sp": _wnum(d["sp"], 0, 3600), "s": _wnum(d["s"], 0, 3600) or 0.0, "rssi": _wnum(d["rssi"], -100, 10),
            "cat": _wstr(d["cat"], 4), "pos": _wstr(d["pos"], 8), "band": _wstr(d["band"], 4),
            "tr": _wnum(d["tr"], -30, 30)}


class StationFeed(Feed):
    """The hub's copy of our receiver on the station (#235): what the station forwarded, as the "receiver" feed. Its
    aircraft are kept by the hub's own clock (each age taken off the time the post arrived), dropped DROP_S after they
    were last heard; with no post for RECEIVER_KEEP_S it is stale and the APIs carry everything (read() raises)."""
    key = "receiver"
    local = True

    def __init__(self, clock: Callable[[], float] = time.time):
        self.clock = clock
        self._lock = threading.Lock()
        self.recs: dict[str, dict] = {}
        self.epoch, self.seq = "", -1
        self.last: float | None = None             # the last post (hub clock)
        self.posts = self.bytes = self.bad = 0
        self.rx: dict = {}                         # the station's word on its receiver: {sdr, name, state, detail ...}
        self.rate: deque = deque()                 # (when, bytes) of the last minute's posts

    def ingest(self, d: dict, size: int = 0) -> dict:
        """One post: {v, epoch, seq, full, ac: [WIRE lists], gone: [hex], rx?}. {ok, full: send everything next time}."""
        if not isinstance(d, dict) or not isinstance(d.get("ac", []), list) or not isinstance(d.get("gone", []), list):
            raise ValueError("an aircraft post: {epoch, seq, full, ac: [], gone: []}")
        now = self.clock()
        epoch, seq = str(d.get("epoch") or "")[:40], d.get("seq")
        seq = int(seq) if isinstance(seq, int) and not isinstance(seq, bool) else -1
        with self._lock:
            want_full = False
            if d.get("full") is True:
                self.recs = {}
            elif epoch != self.epoch or seq != self.seq + 1:
                want_full = True                   # a post missed (or the hub restarted): apply it, ask for all
            self.epoch, self.seq = epoch, seq
            for raw in d.get("ac", [])[:WIRE_MAX]:
                try:
                    r = unwire(raw)
                except (TypeError, ValueError, OverflowError, AttributeError):   # that aircraft only (#269)
                    r = None
                if r is None:
                    self.bad += 1
                    continue
                r["t_seen"] = now - r["s"]
                r["t_pos"] = None if r["sp"] is None or r["lat"] is None else now - r["sp"]
                self.recs[r["hex"]] = r
            for h in d.get("gone", [])[:WIRE_MAX * 4]:
                if isinstance(h, str):
                    self.recs.pop(h.lower(), None)
            for h in [h for h, r in self.recs.items() if now - r["t_seen"] > DROP_S]:
                del self.recs[h]
            if len(self.recs) > WIRE_MAX:          # never more than a post carries (the nearest kept)
                far = sorted(self.recs, key=lambda h: -nm(ARP[0], ARP[1], self.recs[h]["lat"] or 0, self.recs[h]["lon"] or 0))
                for h in far[:len(self.recs) - WIRE_MAX]:
                    del self.recs[h]
            if isinstance(d.get("rx"), dict):
                self.rx = {k: v for k, v in d["rx"].items() if k in RX_KEYS}
            self.last = now
            self.posts += 1
            self.bytes += size
            self.rate.append((now, size))
            while self.rate and now - self.rate[0][0] > 60:
                self.rate.popleft()
        return {"ok": True, "full": want_full}

    def read(self) -> Snapshot:
        now = self.clock()
        with self._lock:
            if self.last is None:
                raise RuntimeError("receiver: nothing from the station's receiver yet")
            if now - self.last > RECEIVER_KEEP_S:
                raise RuntimeError(f"receiver: no word from the station's receiver for {now - self.last:.0f} s")
            recs = list(self.recs.values())
        planes = []
        for r in recs:
            planes.append(Plane(hex=r["hex"], flight=r["fl"], alt_baro=r["alt"], gs=r["gs"], track=r["trk"],
                                baro_rate=r["vr"], squawk=r["sq"], lat=r["lat"], lon=r["lon"], seen=max(0.0, now - r["t_seen"]),
                                seen_pos=None if r["t_pos"] is None else max(0.0, now - r["t_pos"]),
                                emergency=r["em"], category=r["cat"], track_rate=r["tr"], source=r["pos"] or "adsb",
                                band=r["band"] or "1090", rssi=r["rssi"]))
        return Snapshot(now, tuple(planes))

    def stats(self) -> dict:
        now = self.clock()
        with self._lock:
            per_s = sum(b for t, b in self.rate) / 60.0
            return {"last": self.last, "posts": self.posts, "aircraft": len(self.recs), "bytes": self.bytes,
                    "bytes_per_s": round(per_s, 1), "bad": self.bad, "age_s": None if self.last is None else round(now - self.last, 1)}


RX_KEYS = ("sdr", "name", "state", "detail", "held_by", "present", "messages_per_s", "aircraft", "last_message_at",
           "gain", "bias_tee", "source", "cause", "holder",        # cause, holder: #262 (an older station sends neither)
           "usbfs_mb")                                             # the station's usbfs limit, MB (#269)


# How often each feed is asked (rate limits: adsb.fi's public API allows 1 request a second; adsb.lol limits by load
# and refused 1-second polling in shortfinal's tests). Someone looking at the layer: the primary API feed every
# PRIMARY_S, the other every SECONDARY_S (so its data joins and its count stays known), our receiver every
# RECEIVER_POLL_S. Nobody looking, with the emergency watch on: the primary every WATCH_S, the receiver too.
PRIMARY_S = 5.0
SECONDARY_S = 10.0
WATCH_S = 15.0
MIN_GAP_S = 1.0                    # one provider's requests never closer than this, whatever the schedule (adsb.fi's
                                   # limit: 1 a second): a feed promoted just after a read waits this out
PROBE_S = 60.0                    # nobody looking, the emergency watch on: each other API feed this often, so one that
                                   # recovered is proven back (and takes the primary back) and a dead primary's
                                   # replacement is known to answer (well inside every provider's limit)
SCORE_ALPHA = 0.3                  # the running count of aircraft with a fresh position that picks the primary
RECEIVER_LOG_EVERY_S = 300.0      # our receiver failing the same way: logged once, then at most this often (#262)
ERROR_LOG_EVERY_S = 300.0          # the poll itself failing (a bug): its traceback once per distinct error, then one
                                   # line at most this often while it goes on (#269: one line a second for 25 min)
FEED_KEEP_S = 20.0                 # an API feed's last answer joins the union this long
RECEIVER_KEEP_S = 10.0             # our receiver's: older than this, it is stale and the APIs take over
RECEIVER_LOST_S = 10.0             # an aircraft whose position from our receiver is older than this is "lost" there:
                                   # an API feed's fresher position is used (#235)
RATE_LIMITED_MIN_S = 10.0          # a 429 without Retry-After: at least this, then doubling
RETRY_AFTER_MAX_S = 3600.0         # a 429's Retry-After is never taken for longer than this
FLAKY_S = 600.0                    # an API feed that failed this recently is not made the primary while another is fine
FEED_LOG_EVERY_S = 300.0           # an API feed failing the same way: logged once, then at most this often (#542: one
                                   # line per failure, ~280 a day from adsb.lol)
DETAILS_KEEP_S = 6 * 3600.0        # an aircraft's registration / type / operator from an API feed, kept by its address
DETAILS_MAX = 5000
PREALERT_UPDATE_S = 15.0           # an open emergency's pre-alert gets its newest altitude / position this often

# The emergency watch (alarms): a squawk 7500 / 7600 / 7700 or the aircraft's own emergency status, inside the
# radius and below WATCH_CEILING_FT (or on the ground), from a message no older than STALE_S.
WATCH_CEILING_FT = 18000.0     # the default of Settings' "Squawk push ceiling" (AircraftLayer.watch_ceiling_ft; None: no limit)
CLEAR_HOLD_S = 60.0                # not seen in emergency this long: ended (a flicker in between doesn't re-alarm)
REALARM_S = 30 * 60.0              # the same aircraft and emergency again within this after it ended: no new alarm
MAX_ALARMS = 6                     # at most this many aircraft alarms ...
MAX_ALARMS_S = 3600.0              # ... an hour (more are logged, not raised)
CONFIRM_S = 30.0                   # #1070: a squawk alarms once two distinct ADS-B messages say it within this of its
                                   # first sighting (one garbled Mode-S decode never pages); none newer in that time,
                                   # nor one saying otherwise: it alarms anyway at its end (fail-safe: a lone message of
                                   # an aircraft gone silent is never lost; #1070 review)
CONFIRM_DISTINCT_S = 0.5           # two message times of one feed (its own clock: snap.now - seen) this far apart are
                                   # two messages; a cached snapshot combined again, or a skewed feed clock, is one
CONFIRM_RECHECK_S = 2.0            # the feed that reported it read again this soon while one waits (never the map's 5 s
                                   # or the watch's 15 s; a secondary too), until it confirms or CONFIRM_S ends
GOSPEL_STATUS = ("general", "nordo", "unlawful", "downed")   # ADS-B emergency statuses that are a squawk's: never capped


class AircraftLayer:
    def __init__(self, enabled: bool = True, feeds: tuple[str, ...] = ("adsblol", "adsbfi"), radius_nm: float = RADIUS_NM,
                 ceiling_ft: float = CEILING_FT, adsblol_url: str = "", adsbfi_url: str = "", receiver: bool = False,
                 receiver_1090: str = "", receiver_978: str = "", sdr: str = "", sdr_name: str = "", registry: bool = True,
                 registry_url: str = "", cache_dir: str | Path | None = None, fetch: Callable | None = None,
                 devices: Callable[[], list] | None = None, holder: Callable[[str], dict | None] | None = None,
                 log: Callable[[str], None] = print, clock: Callable[[], float] = time.time,
                 airlines: dict[str, str] | None = None, procedures: Procedures | None = None, watch: bool = True,
                 station_feed: bool = False, primary: str = "", prefer: tuple[str, ...] = ()):
        self.enabled = bool(enabled)
        self.radius_nm, self.ceiling_ft = float(radius_nm), float(ceiling_ft)
        self.watch_ceiling_ft: float | None = WATCH_CEILING_FT      # None: no limit
        self.default_area = {"radius_nm": self.radius_nm, "ceiling_ft": self.ceiling_ft, "watch_ceiling_ft": WATCH_CEILING_FT}
        self.prefer = primary if primary in API_FEEDS else ""    # [aircraft] primary; "" = auto
        # the order the primary is chosen in: [aircraft] primary, then [aircraft] prefer, then PREFERENCE, then any
        # other API feed in feeds' order (a provider added later goes last unless named)
        self.order = tuple(dict.fromkeys([*([self.prefer] if self.prefer else []), *(k for k in prefer if k in API_FEEDS),
                                          *PREFERENCE, *(k for k in feeds if k in API_FEEDS)]))
        api_fetch = fetch                        # None: each API feed its own KeepAlive connection
        self.fetch = fetch or http_get
        self.log, self.clock = log, clock
        self.sdr, self.sdr_name = sdr, sdr_name or sdr
        self.devices, self.holder = devices, holder
        self.receiver_on = bool(receiver)
        self.feeds: list[Feed] = []
        if self.enabled:
            given = {"adsblol": adsblol_url, "adsbfi": adsbfi_url}
            for key in feeds:
                if key in API_FEEDS and (given.get(key) or api_url(key)):
                    self.feeds.append(ApiFeed(key, given.get(key) or api_url(key), self.radius_nm, api_fetch))
                elif key == "receiver" and receiver and (receiver_1090 or receiver_978) and not station_feed:
                    self.feeds.append(ReceiverFeed(receiver_1090, receiver_978, self.fetch, clock))
            if station_feed:                     # the hub: our receiver is the station's, forwarded (#235): first
                self.feeds.insert(0, StationFeed(clock))
        for f in self.feeds:
            f.st = {"next": 0.0, "fails": 0, "rest_until": 0.0, "why": "", "ok": None, "at": None, "n": 0, "fresh": 0,
                    "score": None, "snap": None, "reads": 0, "failures": 0, "failed_at": None, "busy": False, "busy_since": None,
                    "down_since": None, "log_kind": "", "log_at": -1e18, "logged": False, "sent": None,
                    "slow": False}
        self._prim = ""                         # the primary's key as last chosen (kept while none is steady)
        self._prim_log = {"at": -1e18, "skipped": 0, "since": None}   # its changes logged at most every FEED_LOG_EVERY_S
        have = {f.key for f in self.feeds}
        self._prefer_missing = [k for k in prefer if k not in have]   # [aircraft] prefer naming a feed that is off
        self.down_since: float | None = None    # no source answering since (every API feed failed, no receiver)
        self._dirty = False                     # a background read answered (or failed) since the last combine
        self._refresh_asked = False             # refresh() asked the layer's thread for a read of every feed now
        self._ticks = 0                         # turns of the layer's loop done (refresh() waits on them)
        url = (registry_url or FAA_URL) if registry and self.enabled else ""
        # (its own fetch: redirects only to public https addresses, #542 review; a test's fetch as given)
        self.registry = Registry(url, cache_dir, (fetch or registry_get) if url else None, log, clock)
        self.airlines = load_airlines() if airlines is None else airlines
        self.procedures = Procedures() if procedures is None else procedures
        self.memory = PhaseMemory(self.procedures, self.ceiling_ft, self.radius_nm)
        self.tracks = Tracks(self.radius_nm)
        self.tracks.hist_nm = self.radius_nm
        self._lock = threading.Lock()
        self._fresh = threading.Condition(self._lock)
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.asked = 0.0
        self.view: list[dict] = []
        self.overhead: list[dict] = []      # inside the radius above the local ceiling: drawn small and grey, nothing more
        self.wide: list[dict] = []          # beyond the map, for NY Approach's talkers (#260: approach_phase); never drawn
        self.wide_nm, self.wide_until = 0.0, 0.0
        self.phases: dict[str, Phase] = {}
        self.st = {"at": None, "fetched": None, "error": "", "seq": 0}
        # the emergency watch: on_emergency(event) -> alarm id | None, on_clear(event, alarm id, why) (sizeup/cad/alarms.py)
        self.watch = bool(watch)
        self.on_emergency: Callable[[dict], object] | None = None
        self.on_clear: Callable[[dict, object, str], None] | None = None
        self.on_restore: Callable[[], list] | None = None      # [(event, alarm, last heard)] still on, at a start
        self.on_heard: Callable[[object, dict], None] | None = None   # (alarm, event): heard, every PREALERT_UPDATE_S
        self.on_tick: Callable[[], None] | None = None          # each turn, feeds or none: what was held back (#1467)
        self.on_again: Callable[[dict, float], object] | None = None      # (event, within s) -> the alarm reopened
        self.emerg: dict[str, dict] = {}            # key (hex:code) -> {event, alarm, since, seen}
        self.ended: dict[str, float] = {}           # key -> when it ended (no re-alarm within REALARM_S)
        self.ended_prealert: dict[str, bool] = {}   # key -> it had a pre-alert (reopened if it comes back in that time)
        self._restored = False                      # the alarms open at the start are in emerg (_restore)
        self._started = self.clock()
        self.raised: deque = deque()                # when each aircraft alarm was raised (MAX_ALARMS an hour)
        # key -> {first (hub time), msgs [(feed, message time on that feed's clock)], track, code, meaning,
        # contradicted}: a squawk seen, not confirmed yet (CONFIRM_S); recheck: the feeds to read again for them
        self.pending: dict[str, dict] = {}
        self.recheck: set[str] = set()
        # #1070: the intel airport pack's own squawk pre-alert (engine.squawk, set by the app): on_squawk(what, event,
        # push) with what start | again | update | end | show (in the radius above the push ceiling, or over the hourly
        # cap: on the map and the Intel page, never pushed); shown: key -> when last seen, of those
        self.on_squawk: Callable[..., object] | None = None
        self.shown: dict[str, dict] = {}
        # a confirmed emergency's whole history: hex -> {since, code}; kept after the squawk clears until the aircraft
        # lands, leaves the radius or is gone (_sos_update); sos_on: the confirmed ones now; sos_trails: the answer's
        self.sos: dict[str, dict] = {}
        self.sos_on: set[str] = set()
        self.sos_trails: list[dict] = []
        # its CAD pre-alert (sizeup/cad/airport_alerts.py AircraftPreAlerts, #235; one per emergency, with the alarm): set by the app
        self.prealerts = None
        # this is the CAD of record (not a station forwarding to the hub): only then the emergency watch reads the
        # API feeds while nobody looks (the hub does it; a station doing it too would double the load for nothing)
        self.active: Callable[[], bool] = lambda: True
        # type, registration, operator by ICAO address from the API feeds' records, kept so that an aircraft only our
        # receiver hears (or hears first) still has them (#235): hex -> {reg, type, desc, owner_op, year, feed, at}
        self.details: dict[str, dict] = {}
        # Who is talking on HPN Tower (#252, sizeup/atc_talkers.py), set by the app on the CAD of record: on_view(view, now)
        # gets every new picture (the transmissions are matched against what was near HPN around them), extra() -> {...} |
        # None goes in the answer as "atc" (the "talking" ring, each aircraft's recent transmissions)
        self.on_view: Callable[[list[dict], float], None] | None = None
        self.extra: Callable[[], dict | None] | None = None
        self._errors: dict[tuple, dict] = {}        # _error(): (where, type, file:line) -> {n, at, skipped}

    @classmethod
    def from_config(cls, cfg, log: Callable[[str], None] = print, devices: Callable[[], list] | None = None) -> AircraftLayer:
        state = Path(cfg.cad_db).parent if getattr(cfg, "cad_db", "") else None
        from sizeup.radio import claims
        sdr = getattr(cfg, "aircraft_sdr", "")
        hub = getattr(cfg, "cloud_role", "") == "hub"
        return cls(getattr(cfg, "aircraft_enabled", True), tuple(getattr(cfg, "aircraft_feeds", ("adsblol", "adsbfi"))),
                   getattr(cfg, "aircraft_radius_nm", RADIUS_NM), getattr(cfg, "aircraft_ceiling_ft", CEILING_FT),
                   getattr(cfg, "aircraft_adsblol_url", ""), getattr(cfg, "aircraft_adsbfi_url", ""),
                   getattr(cfg, "aircraft_receiver", False), getattr(cfg, "aircraft_receiver_1090", ""),
                   getattr(cfg, "aircraft_receiver_978", ""), sdr, (getattr(cfg, "sdr_names", {}) or {}).get(sdr, sdr),
                   getattr(cfg, "aircraft_registry", True), getattr(cfg, "aircraft_registry_url", ""),
                   (state / "aircraft") if state else None,
                   devices=None if hub else devices, holder=None if hub else claims.holder, log=log,
                   watch=getattr(cfg, "aircraft_alarms", True), station_feed=hub,
                   primary=getattr(cfg, "aircraft_primary", ""), prefer=tuple(getattr(cfg, "aircraft_prefer", ()) or ()))

    def apply_area(self, over: dict | None) -> None:
        """Settings > App > Console > General > Aircraft area, live: over = the edited values ({} / None: the config's). The feeds are asked
        again at once when the radius changed; the phase memory and the watch read the new values from the next picture."""
        over = over or {}
        v = dict(self.default_area)
        for k in AREA_KEYS:
            if k in over:
                try:
                    v[k] = area_value(k, over[k])
                except ValueError:
                    pass                         # (refused when saved; a bad stored value is the default)
        moved = v["radius_nm"] != self.radius_nm
        self.radius_nm, self.ceiling_ft = v["radius_nm"], v["ceiling_ft"]
        self.watch_ceiling_ft = v["watch_ceiling_ft"] or None
        self.memory.radius_nm, self.memory.ceiling_ft = self.radius_nm, self.ceiling_ft
        self.tracks.radius_nm = max(self.radius_nm, self.query_nm())
        self.tracks.hist_nm = self.radius_nm
        for f in self.feeds:
            if isinstance(f, ApiFeed):
                f.radius_nm = self.query_nm()
                if moved:
                    f.st["next"] = 0.0           # asked for the new radius now, not at its next turn
        if moved:
            self.log(f"aircraft: {self.radius_nm:g} nm around HPN (Settings)")
        self._wake.set()

    def area(self) -> dict:
        """What the pages are told: the radius, the local ceiling and the squawk push ceiling (0: no limit)."""
        return {"radius_nm": self.radius_nm, "ceiling_ft": self.ceiling_ft, "watch_ceiling_ft": self.watch_ceiling_ft or 0}

    @property
    def configured(self) -> bool:
        return self.enabled and bool(self.feeds)

    def why_not(self) -> str:
        if not self.enabled:
            return "off ([aircraft] enabled = false)"
        if not self.feeds:
            return "not configured (no feed)"
        return ""

    # -- the schedule ------------------------------------------------------------------------------------------------

    def start(self) -> AircraftLayer:
        if not self.configured:
            self.log(f"aircraft: {self.why_not()}")
            return self
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="aircraft", daemon=True)
            self._thread.start()
            self.log(f"aircraft: {' + '.join(FEEDS[f.key]['label'] for f in self.feeds)}, {self.radius_nm:g} nm around HPN; "
                     f"primary: the first steady of {', '.join(FEEDS[f.key]['label'] for f in self.ordered())}; "
                     f"while the layer is open the primary every {PRIMARY_S:g} s, the others every {SECONDARY_S:g} s"
                     + (f"; emergency watch every {WATCH_S:g} s, the others every {PROBE_S:g} s" if self.watching() else "")
                     + "; each feed read on its own")
            if self._prefer_missing:
                self.log(f"aircraft: [aircraft] prefer names {', '.join(self._prefer_missing)}, not in feeds: ignored")
                self._prefer_missing = []
        return self

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick(parallel=True)
            except Exception as e:  # never let one bad answer stop the layer for good
                self._error("poll", e)
            self._wake.wait(1.0)
            self._wake.clear()

    def _error(self, where: str, e: BaseException) -> None:
        """A bug in the poll (not a feed's answer: those rest the feed). The first time an error is seen (its type and
        where it was raised), its traceback; then one line, at most every ERROR_LOG_EVERY_S, with the count (#269)."""
        tb = traceback.extract_tb(e.__traceback__)
        at = f"{Path(tb[-1].filename).name}:{tb[-1].lineno}" if tb else "?"
        key = (where, type(e).__name__, at)
        now = self.clock()
        seen = self._errors.get(key)
        if seen is None:
            self._errors[key] = {"n": 1, "at": now, "skipped": 0}
            lines = "".join(traceback.format_exception(type(e), e, e.__traceback__)).rstrip()
            self.log(f"aircraft: {where}: {type(e).__name__}: {e} (at {at}; logged once, then every "
                     f"{ERROR_LOG_EVERY_S / 60:.0f} min)\n{lines}")
            return
        seen["n"] += 1
        if now - seen["at"] >= ERROR_LOG_EVERY_S:
            self.log(f"aircraft: {where}: {type(e).__name__}: {e} (at {at}; {seen['skipped'] + 1} times in the last "
                     f"{(now - seen['at']) / 60:.0f} min, {seen['n']} in all)")
            seen.update(at=now, skipped=0)
        else:
            seen["skipped"] += 1

    def demanded(self) -> bool:
        return self.clock() - self.asked <= DEMAND_S

    def watching(self) -> bool:
        """The emergency watch: reads go on (slower) while nobody looks, so an emergency still raises the alarm. Only on
        the CAD of record (active): a station forwarding to the hub leaves it to the hub."""
        return self.watch and self.on_emergency is not None and self.active()

    def api_feeds(self) -> list[Feed]:
        return [f for f in self.feeds if not f.local]

    def station_feed(self) -> StationFeed | None:
        return next((f for f in self.feeds if isinstance(f, StationFeed)), None)

    def station_ingest(self, d: dict, size: int = 0) -> dict:
        """POST /api/station/aircraft (sizeup/cloud/hub.py): the station's receiver, forwarded. The answer says how
        often to post: FORWARD_FAST_S while someone looks or an emergency is on, else FORWARD_SLOW_S."""
        f = self.station_feed()
        if f is None:
            raise ValueError("this hub has no aircraft layer ([aircraft] enabled = false)")
        out = f.ingest(d, size)
        return dict(out, every=FORWARD_FAST_S if self.demanded() or self.emerg else FORWARD_SLOW_S)

    def stuck(self, f: Feed, now: float | None = None) -> bool:
        """Its read in flight longer than a read may take (KeepAlive's whole-answer deadline, and a second): not up,
        so the primary (and the emergency watch, which reads only the primary) moves on (#542 review)."""
        now = self.clock() if now is None else now
        return bool(f.st["busy"]) and f.st["busy_since"] is not None and now - f.st["busy_since"] > CONNECT_S + READ_S + 1.0

    def flaky(self, f: Feed, now: float | None = None) -> bool:
        """Failed (timed out, refused, rate-limited) within FLAKY_S."""
        now = self.clock() if now is None else now
        return f.st["failed_at"] is not None and now - f.st["failed_at"] < FLAKY_S

    def ordered(self) -> list[Feed]:
        """The API feeds in the order the primary is chosen in (self.order: [aircraft] primary / prefer, PREFERENCE)."""
        rank = {k: i for i, k in enumerate(self.order)}
        return sorted(self.api_feeds(), key=lambda f: (rank.get(f.key, len(rank)), self.feeds.index(f)))

    def failed(self, f: Feed, now: float | None = None) -> bool:
        """Its last try failed (no good answer since), or it is resting, or its read is stuck."""
        now = self.clock() if now is None else now
        st = f.st
        return self.stuck(f, now) or st["rest_until"] > now or \
            (st["failed_at"] is not None and (st["ok"] is None or st["failed_at"] >= st["ok"]))

    def clean(self, f: Feed, now: float | None = None) -> bool:
        """Up (not resting, not stuck), no failure in FLAKY_S, and a good answer since its last failure (proven back,
        not merely quiet)."""
        now = self.clock() if now is None else now
        st = f.st
        return st["rest_until"] <= now and not self.stuck(f, now) and not self.flaky(f, now) and \
            (st["failed_at"] is None or (st["ok"] is not None and st["ok"] > st["failed_at"]))

    def primary(self) -> Feed | None:
        """The API feed asked most often (and the only one the emergency watch reads every WATCH_S): the first clean
        one in the preference order (ordered(): adsb.fi, adsb.lol by default). That is the hysteresis: a feed that
        failed takes the primary back only once it has answered since and FLAKY_S has gone by without a failure, so
        a feed that keeps failing now and then never takes it back and forth. None clean: the one chosen last while
        it is up, else the up one that answered last (the order on a tie). None up (all resting or stuck): None.
        #542: adsb.lol timed out or answered 429 ~150 times a day from the hub while adsb.fi failed none in a week;
        a busier-feed rule kept handing the primary back to adsb.lol, so the order decides, not the count.
        None clean and the one chosen last only briefly resting after a QUICK failure (its first in a row, a 429, a
        refused or reset connection, an HTTP error: back within PRIMARY_S) and not stuck: it stays (#573 review: both
        feeds failing now and then, a network wobble, flipped it ~3 times a minute). A slow failure (a stall cut at
        its deadline, a connect timeout: longer than PRIMARY_S) hands over at once: waiting out a second stall left
        the emergency watch ~44 s without an update."""
        now = self.clock()
        feeds = self.ordered()
        first = next((f for f in feeds if self.clean(f, now)), None)
        if first is not None:
            return first
        cur = next((f for f in feeds if f.key == self._prim), None)
        if cur is not None and not self.stuck(cur, now) and not cur.st["slow"] and cur.st["fails"] <= 1 \
                and cur.st["rest_until"] - now <= PRIMARY_S:
            return cur
        up = [f for f in feeds if f.st["rest_until"] <= now and not self.stuck(f, now)]
        if not up:
            return None
        return max(up, key=lambda f: (f.st["ok"] if f.st["ok"] is not None else -1e18, -up.index(f)))

    def spaced(self, f: Feed, now: float | None = None) -> bool:
        """An API feed may be asked now: its last request at least MIN_GAP_S ago (local feeds: always)."""
        now = self.clock() if now is None else now
        return f.local or f.st["sent"] is None or now - f.st["sent"] >= MIN_GAP_S

    def _note_primary(self, now: float) -> bool:
        """The primary chosen now, remembered (primary()'s fallback) and logged when it changes (then True), at most
        once every FEED_LOG_EVERY_S (with how many changes since). A feed promoted is due at once (it may have been
        read last as a slow probe), but never sooner than MIN_GAP_S after its last request (spaced())."""
        p = self.primary()
        key = p.key if p is not None else ""
        if key == self._prim:
            return False
        was, self._prim = self._prim, key
        if p is not None:                        # due now, unless its last answer is fresher than a primary's interval
            ok = p.st["ok"] if p.st["ok"] is not None else -1e18
            p.st["next"] = min(p.st["next"], max(now, ok + PRIMARY_S))
        if was and key:
            pl = self._prim_log
            if now - pl["at"] < FEED_LOG_EVERY_S:
                pl["skipped"] += 1
                return True
            old = next((f for f in self.feeds if f.key == was), None)
            why = old.st["why"] if old is not None and self.failed(old, now) else ""
            more = f"; {pl['skipped']} more change(s) since {tz.hhmmss(pl['since'])}" if pl["skipped"] else ""
            self.log(f"aircraft: primary {FEEDS[key]['label']} (was {FEEDS[was]['label']}"
                     + (f": {why}" if why else ": steady again" if self.order.index(key) < self.order.index(was) else "")
                     + more + ")")
            pl.update(at=now, skipped=0, since=now)
        return True

    def interval(self, f: Feed, demanded: bool) -> float | None:
        if isinstance(f, StationFeed):          # in memory, kept fresh by the station's posts: cheap
            return None if f.last is None else (1.0 if demanded else 2.0)
        recheck = f.key in self.recheck         # #1070: the feed that reported a squawk waiting for its second message
        if isinstance(f, ReceiverFeed):
            return RECEIVER_POLL_S if demanded or recheck else WATCH_S
        if f is self.primary():
            return CONFIRM_RECHECK_S if recheck else PRIMARY_S if demanded else WATCH_S
        if recheck:
            return CONFIRM_RECHECK_S            # (a secondary that alone reports it: read again soon, CONFIRM_S at most)
        if demanded:
            return SECONDARY_S
        return PROBE_S if self.watching() else None

    def tick(self, parallel: bool = False) -> None:
        """Read what is due and combine. parallel (the layer's own thread): each API feed is read on a thread of its
        own and this never waits for one, so a feed that hangs (adsb.lol's TLS handshakes timing out from the hub,
        #542: the whole layer stood still 10 s at a time, ~11 min in its worst hour) holds up neither the other
        feeds nor our receiver nor the map; its answer is combined on the next turn (it wakes the loop)."""
        try:
            self._tick(parallel)
            if self.on_tick is not None:
                try:
                    self.on_tick()
                except Exception as e:  # noqa: BLE001 - the layer goes on
                    self.log(f"aircraft: tick: {type(e).__name__}: {e}")
        finally:
            with self._fresh:
                self._ticks += 1
                self._fresh.notify_all()

    def _tick(self, parallel: bool) -> None:
        if not self.configured:
            return
        force, self._refresh_asked = self._refresh_asked, False     # refresh() from another thread (#542 review)
        demanded = self.demanded()
        reading = demanded or self.watching() or force
        if not reading and not self._dirty:     # (a read in flight that answered is still combined)
            return
        now = self.clock()
        if demanded and self.registry.due():      # its own thread (a large download); not again while it runs
            self.registry.st["next"] = now + REGISTRY_BACKOFF_S[0]
            threading.Thread(target=self.registry.refresh, name="aircraft-registry", daemon=True).start()
        self._note_primary(now)
        read = False
        for _turn in (0, 1):
            for f in (list(self.feeds) if reading else []):
                if f.st["busy"]:
                    continue
                iv = self.interval(f, demanded) or (SECONDARY_S if force else None)
                if iv is None or now < f.st["rest_until"] or (now < f.st["next"] and not force) or not self.spaced(f):
                    continue
                if parallel and not f.local:
                    f.st.update(busy=True, busy_since=self.clock(), sent=self.clock())
                    threading.Thread(target=self._read_behind, args=(f, iv), name=f"aircraft-feed-{f.key}", daemon=True).start()
                    continue
                read = self._try_read(f, now, iv) or read
            # the primary failed in this pass (read here, not on a thread): its successor is read in a second one; on
            # the layer's thread the failed read wakes the loop, and the next turn reads it
            if not reading or parallel or not self._note_primary(now):
                break
        if self._dirty:
            self._dirty = False
            read = True                          # (_combine says "no feed answering" when none has a fresh answer)
        if read:
            self._combine(now)
        elif (self.st["fetched"] is None or now - self.st["fetched"] > FEED_KEEP_S) \
                and not any(f.st["busy"] and not self.stuck(f, now) for f in self.feeds):   # (one in flight may yet answer)
            self._no_data(now)

    def _read_behind(self, f: Feed, iv: float) -> None:
        """One API feed's read, on its own thread (tick(parallel=True)); wakes the loop to combine its answer."""
        try:
            self._try_read(f, self.clock(), iv)
        finally:
            f.st.update(busy=False, busy_since=None)
            self._dirty = True
            self._wake.set()

    def refresh(self) -> bool:
        """Read every feed that may be asked now, and combine. True when one answered. Never raises.
        With the layer's thread running (and this called from another: Data sources' Refresh now), the reads and
        the combine (and the emergency watch after it) are done there, never beside it (#542 review: two combines at
        once could push one squawk twice); this waits for that turn."""
        if not self.configured:
            return False
        t = self._thread
        if t is not None and t.is_alive() and threading.current_thread() is not t:
            with self._fresh:
                seq, ticks = self.st["seq"], self._ticks
            self._refresh_asked = True
            self._wake.set()
            with self._fresh:
                self._fresh.wait_for(lambda: self.st["seq"] != seq or (
                    not self._refresh_asked and self._ticks > ticks + 1 and not any(f.st["busy"] for f in self.feeds)),
                    timeout=CONNECT_S + READ_S + 3.0)
                return self.st["seq"] != seq
        now = self.clock()
        read = False
        for f in self.feeds:
            if now >= f.st["rest_until"] and not f.st["busy"] and self.spaced(f, now):
                read = self._try_read(f, now, self.interval(f, True) or SECONDARY_S) or read
        if read:
            self._combine(now)
        else:
            self._no_data(now)
        return read

    def widen(self, radius_nm: float, now: float | None = None) -> None:
        """An Approach channel was heard (#260): the feeds asked for radius_nm around HPN for WIDE_HOLD_S from now, and
        the aircraft out there that may be HPN's traffic kept in self.wide (approach_phase). The map stays as it is."""
        now = self.clock() if now is None else now
        if radius_nm > self.radius_nm:
            if not self.widened(now):
                self.log(f"aircraft: {radius_nm:g} nm around HPN for NY Approach's traffic (the map stays {self.radius_nm:g} nm)")
            self.wide_nm, self.wide_until = float(radius_nm), now + WIDE_HOLD_S

    def widened(self, now: float | None = None) -> bool:
        return self.wide_nm > self.radius_nm and (self.clock() if now is None else now) < self.wide_until

    def query_nm(self, now: float | None = None) -> float:
        """How far around HPN the feeds are asked: the map's radius, or NY Approach's while widened (#260)."""
        return self.wide_nm if self.widened(now) else self.radius_nm

    def _try_read(self, f: Feed, now: float, iv: float) -> bool:
        """_read(), and a bug in it (not the feed's answer: _read rests the feed for those) rests that feed only: the
        others are still read and combined (#269: one feed's OverflowError stopped every poll)."""
        try:
            return self._read(f, now, iv)
        except Exception as e:  # noqa: BLE001
            f.st.update(rest_until=now + BACKOFF_S[0], next=now + BACKOFF_S[0], why=f"{type(e).__name__}: {e}"[:160],
                        failed_at=now)
            self._error(FEEDS[f.key]["label"], e)
            return False

    def _read(self, f: Feed, now: float, iv: float) -> bool:
        st = f.st
        if isinstance(f, ApiFeed):
            f.radius_nm = self.query_nm(now)
        self.tracks.radius_nm = max(self.radius_nm, self.query_nm(now))
        if not f.local:
            st["sent"] = self.clock()            # (spaced(): the next request to it at least MIN_GAP_S on)
        try:
            snap = f.read()
        except Exception as e:  # network, a 429, a file, JSON: this feed rests, the others carry on
            now = self.clock()                   # (when it failed: a timeout takes seconds)
            st["fails"] += 1
            st["failures"] += 1
            # (the exponent capped: 2 ** 1024 times a float is an OverflowError, and ours fails every 5 s, so after
            # 85 min of no posts every poll raised it and no feed was read: #269)
            exp = min(BACKOFF_S[1], BACKOFF_S[0] * 2 ** min(st["fails"] - 1, 30))
            if isinstance(e, RateLimited):
                # its Retry-After at least, and longer while it keeps refusing (#542: Retry-After 1-7 s, 429 again)
                wait = max(e.retry_after_s or RATE_LIMITED_MIN_S, exp if st["fails"] > 1 else 0.0)
            else:
                wait = min(exp, BACKOFF_S[0]) if f.local else exp      # ours: back the moment it is
            why = str(e) if isinstance(e, RateLimited) else f"{type(e).__name__}: {getattr(e, 'reason', e)}"[:160]
            # Logged when it starts failing or fails another way, then every RECEIVER_LOG_EVERY_S (ours: retried
            # every few seconds) or FEED_LOG_EVERY_S (an API feed) while it goes on (#262, #542); its words change
            # with the seconds ("for 35 s", "Retry-After 6 s"), so they are compared without the numbers.
            every = RECEIVER_LOG_EVERY_S if f.local else FEED_LOG_EVERY_S
            kind = re.sub(r"\d+(\.\d+)?", "#", why)
            if not st["down_since"]:
                st["down_since"] = now
            if kind != st["log_kind"] or now - st["log_at"] >= every:
                since = st["down_since"]
                again = kind == st["log_kind"] and since < now
                self.log(f"aircraft: {FEEDS[f.key]['label']}: {why}; resting {wait:.0f} s"
                         + (f" (failing since {tz.hhmmss(since)}, {st['fails']} in a row, {st['failures']} in all; "
                            f"logged every {every / 60:.0f} min)" if again else ""))
                st.update(log_kind=kind, log_at=now, logged=True)
            # slow: the failure took longer than a primary's interval (a stall cut at its deadline, a connect
            # timeout): the primary hands over at once rather than waiting out another one (primary())
            slow = st["sent"] is not None and now - st["sent"] > PRIMARY_S
            st.update(rest_until=now + wait, next=now + wait, why=why, failed_at=now, slow=slow)
            return False
        now = self.clock()                       # (when it answered)
        if st["down_since"]:
            if st["logged"]:                     # its failure was logged: its recovery too (#542)
                self.log(f"aircraft: {FEEDS[f.key]['label']} back (after {now - st['down_since']:.0f} s, "
                         f"{st['fails']} failure(s))")
            st.update(down_since=None, logged=False)
            if f.local:
                st.update(log_kind="", log_at=-1e18)
        fresh = sum(1 for p in snap.planes if p.has_position and (p.seen_pos if p.seen_pos is not None else p.seen) <= STALE_S
                    and nm(ARP[0], ARP[1], p.lat, p.lon) <= self.radius_nm)
        score = fresh if st["score"] is None else (1 - SCORE_ALPHA) * st["score"] + SCORE_ALPHA * fresh
        if not f.local:                          # its role now, not when the read began: promoted meanwhile (the
            iv = self.interval(f, self.demanded()) or iv     # primary refused while this was in flight), its rate
        st.update(fails=0, rest_until=0.0, why="", ok=now, at=snap.now, n=len(snap.planes), fresh=fresh, score=score,
                  snap=snap, next=now + iv, reads=st["reads"] + 1, slow=False)
        return True

    def receiver_healthy(self, now: float | None = None) -> bool:
        now = self.clock() if now is None else now
        return any(f.local and f.st["ok"] is not None and now - f.st["ok"] <= RECEIVER_KEEP_S for f in self.feeds)

    def _remember(self, snaps: list[tuple[str, Snapshot]], now: float) -> None:
        """The API feeds' details by ICAO address (DETAILS_KEEP_S; at most DETAILS_MAX, the oldest let go)."""
        for key, snap in snaps:
            if key == "receiver":
                continue
            for p in snap.planes:
                d = {k: getattr(p, k) for k in ("reg", "type", "desc", "owner_op", "year") if getattr(p, k)}
                if d:
                    self.details[p.hex] = dict(self.details.get(p.hex) or {}, **d, feed=key, at=now)
        if len(self.details) > DETAILS_MAX or (self.details and now - min(d["at"] for d in self.details.values()) > DETAILS_KEEP_S):
            keep = sorted(((d["at"], h) for h, d in self.details.items() if now - d["at"] <= DETAILS_KEEP_S), reverse=True)
            self.details = {h: self.details[h] for _at, h in keep[:DETAILS_MAX]}

    def _attach(self, snap: Snapshot) -> Snapshot:
        """Each aircraft's missing registration / type / owner from what an API feed said about it lately (by its ICAO
        address): a plane only our receiver has now keeps them; Plane.details names the feed they came from."""
        out = []
        for p in snap.planes:
            d = self.details.get(p.hex)
            if d:
                fill = {k: d[k] for k in ("reg", "type", "desc", "owner_op", "year") if d.get(k) and not getattr(p, k)}
                if fill:
                    p = replace(p, **fill, details=p.details or d["feed"])
            out.append(p)
        return Snapshot(snap.now, tuple(out))

    def _combine(self, now: float) -> None:
        snaps = []
        for f in self.feeds:
            keep = RECEIVER_KEEP_S if f.local else FEED_KEEP_S
            if f.st["snap"] is not None and f.st["ok"] is not None and now - f.st["ok"] <= keep:
                snaps.append((f.key, f.st["snap"]))
        if not snaps:
            self._no_data(now)
            return
        self._remember(snaps, now)
        snap = self._attach(combine(snaps))
        with self._lock:
            self.tracks.update(snap)
            view = self._view()
            wide = self.wide
        # "fetched" is when the answer came in, not when the tick began: the page reads each aircraft's age as its
        # "age" (at the feed's time) plus the time since "fetched", so stamping it before the reads (an API answer
        # takes 0.3 s to over 10 s) made every position look older than it was and the page drew the aircraft that
        # much further on, then had to bring it back at the next fix (#179)
        done = self.clock()
        with self._fresh:
            self.view = view
            self.st.update(at=snap.now, fetched=done, error="", seq=self.st["seq"] + 1)
            self._fresh.notify_all()
        if self.down_since is not None:
            self.log(f"aircraft: {' + '.join(FEEDS[k]['label'] for k, _s in snaps)} answering again after "
                     f"{done - self.down_since:.0f} s with no source")
            self.down_since = None
        if self.on_view is not None:
            try:
                self.on_view(view + wide, done)     # ... and NY Approach's wider set (#260), for the talkers only
            except Exception as e:  # noqa: BLE001 - the layer goes on
                self.log(f"aircraft: atc talkers: {type(e).__name__}: {e}")
        self._watch(now)

    def all_down(self, now: float | None = None) -> bool:
        """No source answering: our receiver not healthy, and every API feed tried and failed (resting, stuck, or no
        good answer since its last failure). A feed not tried yet (the next one after a primary that just failed)
        is not down: it is read next."""
        now = self.clock() if now is None else now
        api = self.api_feeds()
        return not self.receiver_healthy(now) and bool(api) and all(self.failed(f, now) for f in api)

    def _no_data(self, now: float) -> None:
        """Nothing fresh to combine. Said ("no feed answering", Health's row, one log line) only once every source
        was tried and failed (all_down()); until then the next feed is being tried."""
        api = self.api_feeds()
        if api and not self.all_down(now):
            return
        why = "; ".join(f"{FEEDS[f.key]['label']}: {f.st['why']}" for f in self.feeds if f.st["why"])
        with self._fresh:
            self.st["error"] = ("no feed answering: " + why if why else "no feed answering")[:300]
            self._fresh.notify_all()
        if api and self.down_since is None:
            self.down_since = now
            self.log(f"aircraft: no source answering ({why or 'no answer'}); no new positions on the map until one does")

    def ask(self) -> None:
        """A viewer looks: keep the feeds coming; wake the read now when the data is stale and wait a moment for it."""
        now = self.clock()
        self.asked = now
        stale = self.st["fetched"] is None or now - self.st["fetched"] > 2 * PRIMARY_S
        if not stale or not self.configured:
            return
        self._wake.set()
        if self._thread is not None and self._thread.is_alive():
            with self._fresh:
                self._fresh.wait_for(lambda: (self.st["fetched"] is not None and self.clock() - self.st["fetched"] <= 2 * PRIMARY_S)
                                     or bool(self.st["error"]), timeout=WAIT_FIRST_S)

    def looked(self) -> None:
        """Someone looks (the app, sizeup/api/v1/alertplane.py): the feeds are read as for a web map, for DEMAND_S.
        Nothing is woken and nothing is waited for."""
        self.asked = self.clock()

    # -- the emergency watch (alarm + push: sizeup/cad/alarms.py on_aircraft / aircraft_cleared) -------------------------

    def _event(self, t: Track, code: str, meaning: str) -> dict:
        """What the alarm, its push and the pre-alert say about an aircraft in an emergency."""
        ac = t.plane
        reg = self.registry.lookup(ac.hex) if not ac.hex.startswith("~") else None
        ph = self.phases.get(ac.hex) or Phase(OVERFLIGHT)
        model = " ".join(x for x in ((reg or {}).get("make", ""), (reg or {}).get("model", "")) if x) or ac.desc
        op, op_src = operator_for(ac, reg, self.airlines)
        return {"key": f"{ac.hex}:{code}", "hex": ac.hex, "callsign": ac.flight, "reg": ac.reg or (reg or {}).get("n", ""),
                "type": ac.type, "model": model, "code": code, "meaning": meaning, "squawk": ac.squawk,
                "alt": ac.alt_baro if ac.alt_baro is not None else _r(ac.alt_geom), "vr": _r(ac.vertical_rate), "gs": _r(ac.gs),
                "lat": round(ac.lat, 5), "lon": round(ac.lon, 5), "where": where_from_hpn(ac.lat, ac.lon),
                "runway_end": runway_relation(ac.lat, ac.lon),
                "phase": ph.kind, "runway": ph.runway, "approach": ph.approach,
                "dist_nm": _r(ph.dist_nm, 1), "feed": FEEDS.get(ac.feed, {}).get("label", ac.feed or "ADS-B"),
                "src": ac.feed, "operator": op, "operator_src": op_src,
                "details_from": FEEDS.get(ac.details, {}).get("label", "") if ac.details else "",
                "pos_at": t.pos_time, "at": self.tracks.now}

    def _prealert(self, what: str, ev: dict, aid=None, why: str = "") -> None:
        """The CAD pre-alert beside the alarm (sizeup/cad/airport_alerts.py AircraftPreAlerts): start (with the alarm's id) | again (the
        same emergency within REALARM_S: the same item, back open) | update (newer altitude / position) | end."""
        pa = self.prealerts
        if pa is None or not self.active():
            return
        try:
            if what == "start":
                pa.aircraft(ev, aid)
            elif what == "again":
                pa.aircraft_again(ev, aid)
            elif what == "update":
                pa.aircraft_update(ev)
            else:
                pa.aircraft_ended(ev, why)
        except Exception as e:  # noqa: BLE001 - the watch and the alarm go on
            self.log(f"aircraft: pre-alert ({what}): {type(e).__name__}: {e}")

    def _squawk(self, what: str, ev: dict, push: bool = False, why: str = "") -> None:
        """The intel airport pack's squawk pre-alert (#1070, engine.squawk): never stops the watch."""
        fn = self.on_squawk
        if fn is None or not self.active():
            return
        try:
            fn(what, ev, push, why)
        except Exception as e:  # noqa: BLE001 - the watch and the alarm go on
            self.log(f"aircraft: intel squawk ({what}): {type(e).__name__}: {e}")

    def _confirmed(self, key: str, t: Track, code: str, meaning: str, now: float) -> bool:
        """#1070: a squawk not yet alarmed counts once a second, distinct ADS-B message says it within CONFIRM_S of its
        first sighting. A message is its feed and its time on that feed's own clock (Track.msg_time: snap.now - seen),
        never the hub's: the same message read twice, a cached snapshot combined again, or a feed whose clock is off
        the hub's is one message. Another feed's is another message."""
        msg = (str(t.plane.feed or ""), float(t.msg_time))
        p = self.pending.get(key)
        if p is None:
            self.pending[key] = {"first": now, "msgs": [msg], "track": t, "code": code, "meaning": meaning,
                                 "contradicted": False}
            return False
        p["track"] = t
        if any(m[0] != msg[0] or abs(m[1] - msg[1]) > CONFIRM_DISTINCT_S for m in p["msgs"]):
            del self.pending[key]
            return True
        return False

    def _contradict(self, t: Track) -> None:
        """A newer message of an aircraft with a squawk waiting, from the same feed, with an ordinary code: the one
        that said the emergency was a garbled decode (never alarmed, not even by the fail-safe)."""
        ac = t.plane
        if not ac.squawk or ac.squawk in EMERGENCY_SQUAWKS or (ac.emergency and ac.emergency != "none"):
            return
        feed = str(ac.feed or "")
        for key, p in self.pending.items():
            if not key.startswith(f"{ac.hex}:"):
                continue
            mine = [m[1] for m in p["msgs"] if m[0] == feed]
            if mine and t.msg_time > max(mine) + CONFIRM_DISTINCT_S:
                p["contradicted"] = True

    def _above(self, alt) -> bool:
        return self.watch_ceiling_ft is not None and alt is not None and alt >= self.watch_ceiling_ft

    def _watch(self, now: float) -> None:
        if self.on_emergency is None:
            return
        self._restore(now)
        seen: dict[str, tuple[Track, str, str]] = {}
        above: dict[str, tuple[Track, str, str]] = {}
        for t in self.tracks.live():
            ac = t.plane
            meaning = ac.emergency_text
            if not meaning:
                if self.pending:
                    self._contradict(t)
                continue
            if ac.seen > STALE_S:
                continue
            if nm(ARP[0], ARP[1], ac.lat, ac.lon) > self.radius_nm:
                continue                         # outside the PCFD / HPN area of interest
            code = ac.squawk if ac.squawk in EMERGENCY_SQUAWKS else ac.emergency
            key = f"{ac.hex}:{code}"
            if key not in self.emerg and key not in self.shown and not self._confirmed(key, t, code, meaning, now):
                continue                         # one message so far: never an alarm on one garbled decode (#1070)
            if self._above(ac.altitude_ft) and key not in self.emerg \
                    and now - self.ended.get(key, -1e18) >= REALARM_S:      # (one alarmed and back up there: on again)
                above[key] = (t, code, meaning)  # above the push ceiling: shown (the map, the Intel page), never pushed
                continue
            seen[key] = (t, code, meaning)       # (one alarmed that climbs over the ceiling stays alarmed: never ended
                                                 # by the ceiling; #1070 review)
        for key, p in list(self.pending.items()):
            if now - p["first"] < CONFIRM_S:
                continue
            del self.pending[key]
            if p["contradicted"] or key in seen or key in above or key in self.emerg or key in self.shown:
                continue
            # one message only within CONFIRM_S and none newer saying otherwise (its only feed read slowly, or the
            # aircraft silent since: it may have gone down): alarmed anyway, never lost (#1070 review: fail-safe)
            self.log(f"aircraft: {key}: no second message in {CONFIRM_S:.0f} s and none saying otherwise: alarmed anyway")
            t = p["track"]
            (above if self._above(t.plane.altitude_ft) else seen)[key] = (t, p["code"], p["meaning"])
        # its feed read again within CONFIRM_RECHECK_S (the primary, the receiver, or a secondary that alone has it),
        # only while one waits: never more than CONFIRM_S, never after it confirmed (#1070 review)
        self.recheck = {str(p["track"].plane.feed) for p in self.pending.values()
                        if p["track"].plane.feed and not p["contradicted"]}
        for f in self.feeds:
            if f.key in self.recheck and not isinstance(f, StationFeed):
                f.st["next"] = min(f.st.get("next", now), now + CONFIRM_RECHECK_S)
        for key, (t, code, meaning) in above.items():
            ev = self._event(t, code, meaning)
            if key not in self.shown or now - self.shown[key].get("updated", 0) >= PREALERT_UPDATE_S:
                self._squawk("show", ev)
                self.shown[key] = {"event": ev, "updated": now}
            self.shown[key]["seen"] = now
        for key in [k for k, v in self.shown.items() if k not in above and now - v["seen"] > CLEAR_HOLD_S]:
            cur = self.shown.pop(key)
            if key not in seen:                  # (still in emergency, now under the ceiling: the alarm's from here)
                self._squawk("end", cur["event"], why="no longer reported")
        for key, (t, code, meaning) in seen.items():
            cur = self.emerg.get(key)
            if cur is not None:
                cur["seen"] = now
                cur.pop("quiet", None)
                cur["event"] = self._event(t, code, meaning)
                if now - cur.get("updated", 0) >= PREALERT_UPDATE_S:
                    cur["updated"] = now
                    if cur.get("prealert"):
                        self._prealert("update", cur["event"])
                    self._squawk("update", cur["event"])
                    if cur["alarm"] is not None and self.on_heard is not None:
                        try:
                            self.on_heard(cur["alarm"], cur["event"])
                        except Exception as e:  # noqa: BLE001
                            self.log(f"aircraft: last heard not kept: {type(e).__name__}: {e}")
                continue
            ev = self._event(t, code, meaning)
            again = None                     # its alarm, on again (also one that ended before a restart)
            if self.on_again is not None:
                try:
                    again = self.on_again(ev, REALARM_S)
                except Exception as e:  # noqa: BLE001 - the watch goes on: it is raised as new below, if not recent
                    self.log(f"aircraft: alarm not reopened: {type(e).__name__}: {e}")
            if again is not None or now - self.ended.get(key, -1e18) < REALARM_S:
                # the same aircraft and emergency again soon after it ended: no new alarm; its pre-alert (if it had one)
                # comes back open, with this fix
                was = self.ended_prealert.get(key, again is not None and self.prealerts is not None)
                self.emerg[key] = {"event": ev, "alarm": again, "since": now, "seen": now, "prealert": was, "updated": now}
                if was:
                    self._prealert("again", ev, again)
                self._squawk("again", ev)
                self.log(f"aircraft: {key} {meaning} again within {REALARM_S / 60:.0f} min of ending: no new alarm")
                continue
            while self.raised and now - self.raised[0] > MAX_ALARMS_S:
                self.raised.popleft()
            gospel = code in EMERGENCY_SQUAWKS or code in GOSPEL_STATUS
            if len(self.raised) >= MAX_ALARMS and not gospel:      # (a squawk is never held by the cap: #1070 review)
                self.emerg[key] = {"event": ev, "alarm": None, "since": now, "seen": now}
                self._squawk("show", ev)         # (on the map and the Intel page: the cap holds the push only)
                self.log(f"aircraft: {key} {meaning}: {MAX_ALARMS} aircraft alarms in the last hour already: logged, not raised")
                continue
            if len(self.raised) >= MAX_ALARMS:
                self.log(f"aircraft: {key} {meaning}: over {MAX_ALARMS} alarms this hour: raised anyway (a squawk)")
            self.raised.append(now)
            self._squawk("start", ev, push=True)     # first: its intel push, when that is the page, decides the alarm's
            try:
                aid = self.on_emergency(ev)
            except Exception as e:  # the watch goes on
                aid = None
                self.log(f"aircraft: alarm not raised: {type(e).__name__}: {e}")
            self.emerg[key] = {"event": ev, "alarm": aid, "since": now, "seen": now,
                               "prealert": aid is not None and self.prealerts is not None, "updated": now}
            if aid is not None:
                self._prealert("start", ev, aid)
            self.log(f"aircraft: EMERGENCY {ev['callsign'] or ev['reg'] or ev['hex']} {meaning} {ev['where']} (alarm {aid})")
        for key in [k for k, v in self.emerg.items()            # (restored: CLEAR_HOLD_S from the first good answer)
                    if k not in seen and now - max(v["seen"], v.get("from", 0.0)) > CLEAR_HOLD_S]:
            cur = self.emerg.pop(key)
            self.ended[key] = cur["seen"] if cur.get("quiet") else now
            self._end(key, cur)
        for key in [k for k, at in self.ended.items() if now - at > REALARM_S]:
            del self.ended[key]
            self.ended_prealert.pop(key, None)
        self._sos_update(now)

    def _restore(self, now: float) -> None:
        """Once, at the first good answer after a start: the alarms still on, as they were last heard, so the watch keeps
        or ends them the ordinary way. One not heard for REALARM_S is ended at once (a new squawk is a new alarm); an
        ending of one not heard since the start, and last heard over QUIET_STOP_S before it, is silent."""
        if self._restored or self.on_restore is None:
            return
        try:
            rows = self.on_restore()
        except Exception as e:  # noqa: BLE001 - tried again at the next answer
            self.log(f"aircraft: open alarms not read: {type(e).__name__}: {e}")
            return
        self._restored = True
        for ev, aid, heard in rows:
            key = f"{ev.get('hex')}:{ev.get('code')}"
            cur = {"event": ev, "alarm": aid, "since": heard, "seen": heard, "from": now,
                   "quiet": self._started - heard > QUIET_STOP_S,     # (a short stop: an ordinary ending, with sound)
                   "prealert": self.prealerts is not None, "updated": 0.0}
            if now - heard > REALARM_S:
                self._end(key, cur, why="no longer reported")
            else:
                self.emerg.setdefault(key, cur)

    def _end(self, key: str, cur: dict, why: str = "") -> None:
        """One alarmed emergency is over, or only out of hearing or the area: said to its alarm, pre-alert and intel."""
        t = None if why else self.tracks.tracks.get(cur["event"]["hex"])
        if why:
            pass
        elif t is not None and t.plane.seen <= STALE_S:
            sq, last = t.plane.squawk, cur["event"]
            if t.plane.emergency_text and nm(ARP[0], ARP[1], t.plane.lat, t.plane.lon) > self.radius_nm:
                # still an emergency, only out of the area watched: never "ended"
                code = sq if sq in EMERGENCY_SQUAWKS else t.plane.emergency
                why = "left the area, still " + (f"squawking {sq}" if sq in EMERGENCY_SQUAWKS else "reporting an emergency")
                cur["event"] = {**self._event(t, code, t.plane.emergency_text), "code": last.get("code"),
                                "key": last.get("key")}
            else:
                why = f"squawk ended (now {sq})" if sq else "emergency ended"
        else:
            why = "landed" if cur["event"].get("alt") == "ground" else "no longer reported"
        if cur["alarm"] is not None and self.on_clear is not None:
            try:
                self.on_clear(cur["event"], cur["alarm"], why, **({"quiet": True} if cur.get("quiet") else {}))
            except Exception as e:  # noqa: BLE001
                self.log(f"aircraft: alarm not cleared: {type(e).__name__}: {e}")
        if cur.get("prealert"):
            self.ended_prealert[key] = True
            self._prealert("end", cur["event"], why=why)
        self._squawk("end", cur["event"], why=why)
        self.log(f"aircraft: {key} {why}")

    def _sos_update(self, now: float) -> None:
        """The confirmed emergencies (emerg: under the push ceiling; shown: above it) and their trails. One that cleared
        keeps its trail until the aircraft lands (on the ground, not in emergency), leaves the radius (its history
        is let go there) or is gone."""
        on = {k.split(":")[0] for k in (*self.emerg, *self.shown)}
        for hx in on:
            self.sos.setdefault(hx, {"since": now})
        for hx in [h for h in self.sos if h not in on]:
            t = self.tracks.tracks.get(hx)
            if t is None or not t.plane.has_position or t.plane.alt_baro == "ground" or not t.hist:
                del self.sos[hx]
        trails = []
        for hx in sorted(self.sos):
            t = self.tracks.tracks.get(hx)
            if t is None or not t.hist:
                continue
            pts = [[round(p[2], 5), round(p[1], 5)] for p in t.hist]
            trails.append({"hex": hx, "cs": t.plane.flight or t.plane.reg or hx, "on": hx in on, "pts": pts})
        with self._lock:
            changed = on != self.sos_on
            self.sos_on = on
            self.sos_trails = trails
            if changed:                      # one more message confirmed it (or it cleared): the view says so at once
                self.view = self._view()
            for a in self.view:
                a["sos"] = a["hex"] in on

    def sos_trail(self, hex_: str) -> list[dict]:
        """The emergency trail of one aircraft (by ICAO address): [{hex, cs, on, pts: [[lon, lat], ...]}], [] for none."""
        h = str(hex_).strip().lower()
        with self._lock:
            return [dict(x) for x in self.sos_trails if x["hex"] == h]

    # -- an intel airport event's aircraft (sizeup/intel/airtrail.py): its history, where it was, where it is ------------

    def history(self, hex_: str) -> list[tuple]:
        """The aircraft's long history in the radius (Track.hist: from when it was first seen inside it, a point at most
        every HIST_SPACING_S, HIST_POINTS at most), oldest first: [(feed time, lat, lon, alt, track, gs)]; [] for one
        not tracked, or outside the radius (its history let go there)."""
        h = str(hex_ or "").strip().lower()
        with self._lock:
            t = self.tracks.tracks.get(h)
            return list(t.hist) if t is not None else []

    def position_at(self, hex_: str, at: float, within_s: float = 3 * HIST_SPACING_S) -> dict | None:
        """Where the aircraft was at `at` (its history: the nearest point, within_s of it): {lat, lon, alt, trk, gs, at},
        None when its history doesn't reach that time."""
        best = None
        for p in self.history(hex_):
            if abs(p[0] - at) <= within_s and (best is None or abs(p[0] - at) < abs(best[0] - at)):
                best = p
        return _fix(best) if best is not None else None

    def positions_at(self, at: float, within_s: float = 3 * HIST_SPACING_S) -> dict[str, dict]:
        """Every tracked aircraft's position at `at` (as position_at), by hex: the picture as it was then."""
        with self._lock:
            hists = {h: list(t.hist) for h, t in self.tracks.tracks.items() if t.hist}
        out = {}
        for h, pts in hists.items():
            near = [p for p in pts if abs(p[0] - at) <= within_s]
            if near:
                out[h] = _fix(min(near, key=lambda p: abs(p[0] - at)))
        return out

    def aircraft_now(self, hex_: str) -> dict | None:
        """The aircraft as the map draws it now (the answer's aircraft dict, or its overhead one), None when it isn't
        tracked any more; {"hex", "tracked": True} for one tracked but outside the map's set (far, no phase shown)."""
        h = str(hex_ or "").strip().lower()
        with self._lock:
            a = next((dict(x) for x in [*self.view, *self.overhead] if x.get("hex") == h), None)
            t = self.tracks.tracks.get(h)
            if a is None and t is not None and t.plane.has_position:
                a = {"hex": h, "cs": t.plane.flight or t.plane.reg or h, "lat": round(t.plane.lat, 5),
                     "lon": round(t.plane.lon, 5), "alt": t.plane.alt_baro, "gs": _r(t.plane.gs), "trk": _r(t.plane.track),
                     "phase": "", "far": True}
            if a is not None:
                a["tracked"] = t is not None
                a["in_radius"] = bool(t is not None and t.hist)
            return a

    # -- what the pages get ---------------------------------------------------------------------------------------------

    def _view(self) -> list[dict]:
        now = self.tracks.now or 0.0
        out = []
        live = set()
        phases = {}
        wide = []
        over = []
        far = self.widened(self.clock())
        for t in self.tracks.live():
            ac = t.plane
            live.add(ac.hex)
            ph = phases[ac.hex] = self.memory.phase(ac, now, t.trail)
            # red, largest and "EMERGENCY" only once confirmed (the watch's two-message rule, sos_on): one message is drawn as
            # whatever the aircraft is doing, overhead when it is above the local ceiling
            emerg = ac.emergency_text if ac.hex in self.sos_on else ""
            d = nm(ARP[0], ARP[1], ac.lat, ac.lon)
            if (ph.kind not in SHOWN and not emerg) or d > self.radius_nm * 1.5:   # the map's area, as before #260
                if far and ph.kind not in SHOWN:
                    wp = approach_phase(ac, self.memory._departed.get(ac.hex), now, self.wide_nm)
                    if wp:
                        wide.append({"hex": ac.hex, "cs": ac.flight or ac.reg, "flight": ac.flight, "reg": ac.reg,
                                     "type": ac.type, "lat": round(ac.lat, 5), "lon": round(ac.lon, 5),
                                     "alt": ac.alt_baro if ac.alt_baro is not None else _r(ac.alt_geom), "gs": _r(ac.gs),
                                     "trk": _r(ac.track), "vr": _r(ac.vertical_rate), "phase": wp, "dist": _r(d, 1),
                                     "wide": True})
                if ph.kind == OVERHEAD and not emerg:      # small and grey, no trail, no label: just where and how high
                    over.append({"hex": ac.hex, "cs": ac.flight or ac.reg, "type": ac.type, "lat": round(ac.lat, 5),
                                 "lon": round(ac.lon, 5), "alt": ac.alt_baro if ac.alt_baro is not None else _r(ac.alt_geom),
                                 "gs": _r(ac.gs), "trk": _r(ac.track), "dist": _r(d, 1),
                                 "age": round(max(0.0, now - t.pos_time), 1)})
                continue
            reg = self.registry.lookup(ac.hex) if not ac.hex.startswith("~") else None
            m = AIRLINE_CALLSIGN.match(ac.flight or "")
            model = " ".join(x for x in ((reg or {}).get("make", ""), (reg or {}).get("model", "")) if x)
            kind = "helicopter" if ac.category == "A7" else (reg or {}).get("kind", "")
            op, op_src = operator_for(ac, reg, self.airlines)
            # to 5 places (~1 m) like the position: 4 (~10 m) put kinks in the page's smoothed curve (#179)
            trail = [[round(lon, 5), round(lat, 5)] for _, lat, lon in _thin(tuple(t.trail), TRAIL_POINTS)]
            out.append({
                "hex": ac.hex, "cs": ac.flight or ac.reg or (reg or {}).get("n", ""), "flight": ac.flight,
                "reg": ac.reg or (reg or {}).get("n", ""), "reg_src": "feed" if ac.reg else ("faa" if reg else ""),
                "type": ac.type, "model": model or ac.desc, "model_src": "faa" if model else ("feed" if ac.desc else ""),
                "kind": kind, "cat": ac.category, "airline": self.airlines.get(m.group(1), "") if m else "",
                "lat": round(ac.lat, 5), "lon": round(ac.lon, 5), "alt": ac.alt_baro if ac.alt_baro is not None else _r(ac.alt_geom),
                "gs": _r(ac.gs), "trk": _r(ac.track), "tr": _r(t.turn, 1), "vr": _r(ac.vertical_rate), "sq": ac.squawk, "emerg": emerg,
                "sos": ac.hex in self.sos_on,
                "phase": ph.kind, "rwy": ph.runway, "appr": ph.approach, "dist": _r(ph.dist_nm, 1),
                "eta": _r(ph.eta_s) if now - t.pos_time <= STALE_S else None,      # never from an old position
                "age": round(max(0.0, now - t.pos_time), 1), "pos": ac.source, "band": ac.band, "src": ac.feed,
                "op": op, "op_src": op_src, "det": ac.details, "year": ac.year or (reg or {}).get("year", ""),
                "trail": trail,
            })
        self.memory.forget(live)
        self.phases = phases
        self.overhead = sorted(over, key=lambda a: (a["dist"], a["hex"]))
        self.wide = sorted(wide, key=lambda a: (a["dist"], a["hex"]))
        order = {ARRIVING: 0, DEPARTING: 1, GROUND: 2, NEAR: 3, LOW: 4}
        out.sort(key=lambda a: (not a["emerg"], order.get(a["phase"], 5), a["dist"] if a["dist"] is not None else 1e9, a["hex"]))
        return out

    def receiver_status(self) -> dict | None:
        """The receiver's sources and the dongle named for ADS-B: plugged in, held by which app. Never opens it. On the
        hub: what the station says about its receiver, and how its forwarding is doing (StationFeed)."""
        sf = self.station_feed()
        if sf is not None:
            if sf.last is None and not sf.rx:
                return None
            rx, st = sf.rx, sf.stats()
            fresh = st["age_s"] is not None and st["age_s"] <= RECEIVER_KEEP_S
            name = rx.get("name") or rx.get("sdr") or ""
            note = ("" if fresh else f"station receiver silent since {tz.hhmmss(sf.last)}"
                    if sf.last else "station receiver: nothing yet")
            if rx.get("state") and rx.get("state") != "ok":
                note = "; ".join(x for x in (note, f"decoder {rx['state']}: {rx.get('detail') or ''}".rstrip(": ")) if x)
            return {"enabled": True, "station": True, "sdr": rx.get("sdr", ""), "name": name, "present": rx.get("present"),
                    "held_by": rx.get("held_by"), "decoder": {k: rx.get(k) for k in ("state", "detail", "messages_per_s",
                                                                                         "aircraft", "last_message_at",
                                                                                         "usbfs_mb")},
                    "forwarding": st, "bands": {}, "note": note}
        if not self.receiver_on and not self.sdr:
            return None
        out = {"enabled": self.receiver_on, "sdr": self.sdr, "name": self.sdr_name, "present": None, "held_by": None,
               "bands": {}, "note": ""}
        rf = next((f for f in self.feeds if isinstance(f, ReceiverFeed)), None)
        if rf is not None:
            out["bands"] = {b: dict(st) for b, st in rf.bands.items()}
        if self.sdr:
            if self.devices is not None:
                try:
                    out["present"] = any(s == self.sdr for _i, _p, s in self.devices())
                except Exception:
                    out["present"] = None
            if self.holder is not None:
                try:
                    c = self.holder(self.sdr)
                except Exception:
                    c = None
                if c:
                    out["held_by"] = {"app": c.get("app"), "mode": c.get("mode")}
            if out["present"] is False:
                out["note"] = f"ADS-B dongle {self.sdr_name}: not plugged in"
            elif not out["held_by"] and out["present"]:
                out["note"] = f"ADS-B dongle {self.sdr_name}: idle (no app holds it)"
        elif self.receiver_on:
            out["note"] = "No ADS-B dongle set ([aircraft.receiver] sdr)"
        return out

    def feeds_public(self, view: list[dict]) -> list[dict]:
        """Each feed: its role now (receiver / primary / secondary), how many aircraft it gave last time and with a
        fresh position, how many on the map came from it, and why it is resting."""
        now = self.clock()
        prim = self.primary()
        healthy = self.receiver_healthy(now)
        out = []
        for f in self.feeds:
            st = f.st
            if isinstance(f, StationFeed) and f.last is None:
                continue                        # the hub, with no receiver on the station: not a feed to list
            role = "receiver" if f.local else ("primary" if f is prim else "secondary")
            out.append(f.meta() | {"role": role, "n": st["n"], "fresh": st["fresh"], "ok": st["ok"], "at": st["at"],
                                   "shown": sum(1 for a in view if a.get("src") == f.key),
                                   "resting": st["why"] if st["rest_until"] > now else "",
                                   "healthy": healthy if role == "receiver" else (st["ok"] is not None and now - st["ok"] <= FEED_KEEP_S)})
        return out

    def feed_health(self) -> list[dict]:
        """Settings > Station > Health's rows (#542), one per source and the FAA registry: state (ok / resting /
        idle / no data), why, the last good read; the rest (failures, back-off, role) on hover."""
        if not self.configured:
            return []
        now = self.clock()
        prim = self.primary()
        out = []
        if self.down_since is not None:          # every source tried and failed: one row, first; the reasons on hover
            reading = self.demanded() or self.watching()     # (map closed, alarms off: nothing is asked, so "idle")
            out.append({"key": "aircraft:down", "label": "Aircraft: no source answering",
                        "state": "down" if reading else "idle", "why": "", "at": self.st["fetched"], "fallback": "",
                        "title": " · ".join([f"since {tz.hhmmss(self.down_since)}",
                                             "no new positions on the map" if reading else "not reading (map closed, alarms off)"]
                                            + [f"{FEEDS[f.key]['label']}: {f.st['why'] or 'no answer'}"
                                               for f in self.feeds if not (isinstance(f, StationFeed) and f.last is None)])})
        for f in self.feeds:
            st = f.st
            others = ", ".join(FEEDS[g.key]["label"] for g in self.feeds if g is not f and not g.local)
            if isinstance(f, StationFeed) and f.last is None:
                out.append({"key": f"aircraft:{f.key}", "label": "Aircraft: our ADS-B receiver", "state": "no data",
                            "why": "", "at": None, "fallback": others,      # (terse: the reason on hover)
                            "title": "nothing from the station: no dongle named for ADS-B, or its decoder is off"})
                continue
            resting = st["rest_until"] > now
            role = "receiver" if f.local else "primary" if f is prim else "secondary"
            fresh = st["ok"] is not None and now - st["ok"] <= (RECEIVER_KEEP_S if f.local else FEED_KEEP_S)
            state = "resting" if resting else "ok" if fresh else "idle" if st["ok"] is not None else \
                ("error" if st["why"] else "idle")
            title = " · ".join(x for x in (
                role,
                f"{st['reads']} reads, {st['failures']} failures since start",
                f"{st['fails']} failure(s) in a row" if st["fails"] else "",
                f"resting until {tz.hhmmss(st['rest_until'])}" if resting else "",
                f"last failure {tz.hhmmss(st['failed_at'])}" if st["failed_at"] else "",
                f"failing since {tz.hhmmss(st['down_since'])}" if st["down_since"] else "",
                "not primary while it keeps failing" if not f.local and self.flaky(f, now) else "") if x)
            out.append({"key": f"aircraft:{f.key}", "label": f"Aircraft: {FEEDS[f.key]['label']}", "state": state,
                        "why": st["why"] if (resting or state == "error") else "", "at": st["ok"],
                        "fallback": others if f.local or f is prim else "", "title": title})
        if self.registry.url:
            out.append(self.registry.health())
        return out

    def public(self) -> dict:
        with self._lock:
            view, overhead, sos = list(self.view), list(self.overhead), list(self.sos_trails)
        counts: dict[str, int] = {}
        for a in view:
            counts[a["phase"]] = counts.get(a["phase"], 0) + 1
        counts["emergency"] = sum(1 for a in view if a["emerg"])
        feeds = self.feeds_public(view)
        used = [f for f in feeds if f["shown"]]
        prim = self.primary()
        return {"configured": self.configured, "note": self.why_not(), "feed": prim.meta() if prim else None,
                "feeds": feeds, "credit": " + ".join(f["credit"] for f in (used or feeds) if f["credit"]),
                "at": self.st["at"], "fetched": self.st["fetched"], "error": self.st["error"], "stale_s": STALE_S,
                "drop_s": DROP_S, "airport": {"icao": ICAO, "lat": ARP[0], "lon": ARP[1]}, "registry": self.registry.public(),
                "receiver": self.receiver_status(), "aircraft": view, "counts": counts, "atc": self._extra(),
                "area": self.area(), "overhead": overhead, "sos_trails": sos}

    def _extra(self) -> dict | None:
        if self.extra is None:
            return None
        try:
            return self.extra()
        except Exception as e:  # noqa: BLE001
            self.log(f"aircraft: atc talkers: {type(e).__name__}: {e}")
            return None

    def handles(self, path: str) -> bool:
        return path == PATH

    def get(self, path: str, query: str = "", headers=None) -> tuple[int, bytes, str, dict]:
        if path != PATH:
            return 404, b'{"error":"not found"}', JSON_TYPE, {}
        self.ask()
        body = json.dumps(self.public(), separators=(",", ":")).encode()
        # The same data -> the same ETag: the page's next ask (If-None-Match) gets a 304, no body.
        return 200, body, JSON_TYPE, {"ETag": '"' + hashlib.sha1(body).hexdigest()[:16] + '"', "Cache-Control": "no-cache"}


def main(argv: list[str] | None = None) -> int:
    """python -m sizeup.aircraft build-registry <ReleasableAircraft.zip> <faa_registry.sqlite> (docs/aircraft.md)."""
    import sys
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 3 or args[0] != "build-registry":
        print("usage: python -m sizeup.aircraft build-registry <ReleasableAircraft.zip> <faa_registry.sqlite>",
              file=sys.stderr)
        return 2
    try:
        n = build_registry_file(read_bounded(args[1], MAX_REGISTRY_BYTES), args[2])
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, sqlite3.Error, UnicodeDecodeError) as e:
        print(f"build-registry: {args[1]}: {type(e).__name__}: {e}", file=sys.stderr)   # one line (#542 review)
        return 1
    print(f"{args[2]}: {n} US aircraft")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
