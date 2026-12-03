"""The airport pack's aircraft and place (#1070): an HPN ATC transmission's aircraft context for the intel engine, so an
airport pre-alert is an intel event like a PD one with the aircraft as extra fields.

Admin (#1070): "Airport prealerts should come in as intel, just like PD and others do ... bake it into intel." A pack
whose file says "airport": true (data/intel/airport.json) reads the airband sources (air:*), and for each of its rows the
engine (engine.airport, set by the app) asks:

    aircraft(row, text) -> {}     the aircraft the transmission names (sizeup/atc.py who(): the callsign heard, matched to
                                  the Aircraft layer near HPN as AtcWatch matches it, on the frequency's own scope,
                                  sizeup/atc_scope.py): callsign, spoken, hex, type, model, reg, alt, gs, dist, phase,
                                  rwy, match, lat, lon, pos_at; adsb: ADS-B's verdict ("ADS-B: descending 3,500 fpm at
                                  900 ft") and flags: ["worse"] (a fast drop or a lost track low: the pack's "adsb":
                                  "worse" rule) or ["normal"] (it flies on normally after the words: the pack's accident
                                  rules count less, as AtcWatch.confidence does). {} when no callsign was heard
    where(texts, ac) -> Place     the location words (sizeup/atc.py where / place: a runway end and its heading, a compass
                                  direction and a distance, a landmark), an approximate point (precision "landmark",
                                  never confirmed: the push says "(unconfirmed)"); words without a point: the aircraft's
                                  or the airport's point under the words' label; None: no location words
    fallback(ac) -> Place         no place heard: the aircraft's ADS-B position, else the airport (model.AIR_FALLBACK:
                                  the basis says which; never a split of the call, any heard place replaces it)

The event (model.Event.aircraft) carries the newest matched aircraft of its rows (else the newest heard callsign): the
push's third line, the Intel page's row and More info, the console's card (cad.airport_alerts.aircraft_line's format).
Pure reads: the Aircraft layer's picture (aircraft(), the app's _atc_aircraft), the telephony index, the ATC rules file's
landmarks. Never writes anything. Replay passes no picture: callsigns as heard, no ADS-B.

The switch (#1070): [atc] prealerts ("legacy", the default) with Settings > System > Intel's "airport_prealerts" over it
(engine.airport_mode()): "legacy" keeps the airport pack at log (the old ATC pre-alert pushes, sizeup/atc.py); "intel"
lets it push on the intel topic and the old one raises its 60 Control pre-alert unpushed. 60 Control's alert levels
(sizeup/airport_watch.py) are incident logic: the same in both.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from sizeup.intel.model import AIR_AT_AIRCRAFT, AIR_AT_AIRPORT, Place

MODES = ("legacy", "intel")
AIRPORT_LABEL = "HPN airport"
POINTS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
AIRPORT_RADIUS_M = 1500.0
AIRCRAFT_RADIUS_M = 500.0
WORDS_SCORE = 0.5            # a place from the words beats ...
FALLBACK_SCORE = 0.1         # ... the aircraft's or the airport's point (engine: the higher where_score wins)
KEYS = ("type", "model", "reg", "lat", "lon", "alt", "gs", "trk", "phase", "rwy", "dist", "airline", "pos_at", "sq")
SHOWN = ("callsign", "spoken", "hex", "type", "model", "reg", "alt", "gs", "dist", "phase", "rwy", "match", "adsb", "lat",
         "lon", "pos_at")


def mode_of(v, default: str = "legacy") -> str:
    """The switch's value: "legacy" | "intel" (anything else: the default)."""
    return v if v in MODES else (default if default in MODES else "legacy")


def channel_of(row: dict) -> str:
    """The airband channel's label of a row ("HPN Tower"): its channel, else its source key without "air:"."""
    ch = str(row.get("channel") or "")
    if ch:
        return ch
    key = str(row.get("source") or row.get("source_key") or "")
    return key.split(":", 1)[1] if key.startswith("air:") else key


class AirportContext:
    def __init__(self, aircraft: Callable[[], list] = list, clock: Callable[[], float] = time.time,
                 index=None, rules=None, log: Callable[[str], None] = print):
        self.planes_now, self.clock, self.log = aircraft, clock, log
        self._index, self._rules = index, rules

    def index(self):
        if self._index is None:
            from sizeup import atc
            self._index = atc.TelephonyIndex.load()
        return self._index

    def rules(self):
        if self._rules is None:
            from sizeup import atc
            self._rules = atc.Rules.load()       # (the location words' landmarks and cues only)
        return self._rules

    def _planes(self, channel: str) -> list[dict]:
        from sizeup.atc_scope import planes_for
        try:
            planes = [a for a in (self.planes_now() or []) if isinstance(a, dict)]
        except Exception as e:  # noqa: BLE001 - no picture: callsigns as heard
            self.log(f"intel: airport: aircraft: {type(e).__name__}")
            return []
        return planes_for(channel, planes)

    def aircraft(self, row: dict, text: str) -> dict:
        from sizeup import atc
        if not text:
            return {}
        ch = channel_of(row)
        planes = self._planes(ch)
        ac = atc.who([text], self.index(), planes, keys=KEYS) or {}
        if not ac:
            return {}
        at = float(row.get("end") or row.get("start") or self.clock())
        v = atc.adsb_of(text, self.index(), planes, at, self.clock()) if planes else None
        out = {k: ac[k] for k in (*SHOWN, "sq") if ac.get(k) is not None}
        if v:
            # a squawk is no word evidence here: it is its own pre-alert (sizeup/aircraft.py); "worse" only for the
            # track (a fast drop, lost low)
            sq = str(ac.get("sq") or "")
            kind = v[0]
            if kind == "worse" and sq in atc.EMERGENCY_SQ:
                kind = ""
            out["adsb"] = v[1]
            if kind:
                out["flags"] = [kind]
        return out

    def where(self, texts: list[str], ac: dict | None = None) -> Place | None:
        from sizeup import atc
        rules = self.rules()
        departing = ""
        norms = [atc.normalize(t) for t in texts if t]
        for n in reversed(norms):
            departing = atc.departure_runway(n)
            if departing:
                break
        if not departing and ac and ac.get("phase") == "departing" and ac.get("rwy"):
            departing = str(ac["rwy"])
        w = None
        for n in reversed(norms):                 # the newest that says a place
            got = atc.where(n, rules, departing)
            if got.phrases:
                w = got
                break
        if w is None:
            return None
        if not w.runway and departing:
            w.runway = departing
        loc = atc.place(w)
        if not loc:
            return None
        label = f"HPN{atc.where_text(w)}".strip()
        if loc.get("lat") is not None:
            return Place("landmark", float(loc["lat"]), float(loc["lon"]), float(loc.get("radius_m") or 1000.0), label,
                         "", False, WORDS_SCORE, [], str(loc.get("basis") or "")[:200])
        base = self.fallback(ac)               # words, no point: the aircraft's or the airport's point under them
        return Place("landmark", base.lat, base.lon, base.radius_m, label, "", False, WORDS_SCORE * 0.6, [],
                     (str(loc.get("basis") or "") + f"; point: {base.basis}")[:200])

    @staticmethod
    def fallback(ac: dict | None) -> Place:
        from sizeup import atc
        if ac and isinstance(ac.get("lat"), (int, float)) and isinstance(ac.get("lon"), (int, float)):
            return Place("landmark", float(ac["lat"]), float(ac["lon"]), AIRCRAFT_RADIUS_M,
                         from_field(float(ac["lat"]), float(ac["lon"])), "", False, FALLBACK_SCORE, [], AIR_AT_AIRCRAFT)
        return Place("landmark", atc.ARP[0], atc.ARP[1], AIRPORT_RADIUS_M, AIRPORT_LABEL, "", False, FALLBACK_SCORE / 2,
                     [], AIR_AT_AIRPORT)


def from_field(lat: float, lon: float) -> str:
    """An aircraft's fix as a place: "2.1 NM SE of HPN" (from the airport's reference point), "over HPN" within 0.3 NM."""
    import math

    from sizeup import atc
    d = math.hypot((lat - atc.ARP[0]) * 60.0, (lon - atc.ARP[1]) * 60.0 * math.cos(math.radians(lat)))
    if d < 0.3:
        return "over HPN"
    brg = atc.bearing(atc.ARP[0], atc.ARP[1], lat, lon)
    return f"{d:.1f} NM {POINTS[int((brg + 22.5) % 360 // 45)]} of HPN"


def pick(entries) -> dict:
    """The event's aircraft from its rows' (oldest first): the newest matched to ADS-B, else the newest heard."""
    acs = [e for e in entries if e]
    for ac in reversed(acs):
        if ac.get("hex"):
            return {k: ac[k] for k in SHOWN if ac.get(k) is not None}
    for ac in reversed(acs):
        if ac.get("callsign"):
            return {k: ac[k] for k in SHOWN if ac.get(k) is not None}
    return {}


def line(ac: dict | None) -> str:
    """The aircraft as one line (the push, the console, the Intel page): cad.airport_alerts.aircraft_line's."""
    if not ac or not (ac.get("callsign") or ac.get("spoken")):
        return ""
    from sizeup.cad.airport_alerts import aircraft_line
    return aircraft_line(ac)


def shown(e) -> dict:
    """An event's aircraft as the API gives it (the Intel page's row, the console's card): {"aircraft": {...},
    "aircraft_line": "..."} for an airport pack's event with one, else {} (no key: every other event as before). e: an
    Event's dict or a stored row (its column JSON text)."""
    import json
    ac = e.get("aircraft") if isinstance(e, dict) else getattr(e, "aircraft", None)
    if isinstance(ac, str):
        try:
            ac = json.loads(ac or "{}")
        except ValueError:
            ac = {}
    if not isinstance(ac, dict) or not ac:
        return {}
    return {"aircraft": ac, "aircraft_line": line(ac)}


def squawk_message(e, pack_label: str, public_url: str = "", tz=None, changed: bool = False, cleared: bool = False) -> dict:
    """An emergency squawk's push (#1070, engine.squawk), the PD layout: the title says what (the squawk's meaning) and
    who; line 1 where (its fix from HPN), line 2 the time and level, line 3 the aircraft: callsign (type) · altitude ·
    speed · distance from HPN · phase and runway. Changed: "now <code>" (re-pushed once per change); cleared: the
    "cleared" update at a lower priority. The click: the Intel page with its map."""
    from datetime import datetime
    from urllib.parse import quote
    ac = e.aircraft or {}
    who = str(ac.get("callsign") or ac.get("reg") or ac.get("hex") or "aircraft")
    meaning = str(ac.get("meaning") or "emergency")
    what = ("Squawk cleared" if cleared else ("now " if changed else "") + meaning)
    title = " · ".join(x for x in (pack_label, what[:1].upper() + what[1:], who) if x)
    bits = [who + (f" ({ac['type']})" if ac.get("type") else "")]
    if isinstance(ac.get("alt"), (int, float)):
        bits.append(f"{int(ac['alt']):,} ft")
    elif ac.get("alt") == "ground":
        bits.append("GND")
    if isinstance(ac.get("gs"), (int, float)):
        bits.append(f"{int(ac['gs'])} kt")
    if ac.get("phase"):
        bits.append(str(ac["phase"]) + (f" {ac['rwy']}" if ac.get("rwy") else ""))
    when = datetime.fromtimestamp(e.first_at, tz).strftime("%H:%M") if e.first_at else ""
    where = e.label_full or AIRPORT_LABEL
    body = "\n".join(x for x in (where, " · ".join(x for x in (when, "cleared" if cleared else e.level) if x),
                                 " · ".join(bits)) if x)
    click = f"{public_url.rstrip('/')}/radio?view=all&intel={quote(str(e.id))}" if public_url and e.id is not None else ""
    return {"title": title, "body": body, "tags": ["rotating_light", "airplane"], "priority": 3 if cleared else 5,
            "click": click}
