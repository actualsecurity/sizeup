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

Where it was, and who it may have been (the admin, after #1070: "The plane incs in intel should show the location of
the plane when it came in ... and track the plane live when we know which plane it was"):

    fix(ac, at) -> {}             the aircraft's position at the event's time {lat, lon, alt, trk, gs, at}: the Aircraft
                                  layer's history (sizeup/aircraft.py position_at), else its fix as matched. On the event
                                  (aircraft["fix"]): its map point when no place was heard, and More info's plane mark
    probable(channel, at) -> {}   no callsign heard: the ONLY aircraft the frequency worked (an attribution record of
                                  sizeup/atc_talkers.py, confirmed or probable on ADS-B) within PROBABLE_S either side,
                                  when it is arriving or departing HPN: that aircraft, "status": "probable", match
                                  PROBABLE_MATCH (labelled on the line). Two aircraft worked in that time: none (never a
                                  guess between two); they are the top candidates instead
    candidates(channel, at) -> [] not identified: the CANDIDATES aircraft the frequency could have been talking to then
                                  (worked on it in that window first, then arriving / departing, then the nearest), each
                                  with its position at the event's time and a match (how likely, as the push's "ADS-B
                                  match" reads). Kept with the event once, at raise (the picture moves on): a person picks
                                  one in More info (engine.pick_aircraft), a labelled example for tuning

The trail (sizeup/intel/airtrail.py) follows the event's aircraft from when it was first seen in the radius to the
event's end.

The switch (#1070): [atc] prealerts ("legacy", the default) with Settings > Platform > Alerts > Intel's "airport_prealerts" over it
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
PROBABLE_S = 180.0           # no callsign heard: the aircraft the frequency worked this close either side ...
PROBABLE_PHASES = ("arriving", "departing")     # ... arriving or departing HPN, the only one: "probable"
PROBABLE_MATCH = 0.5         # its match (a callsign heard and matched exactly is 1.0)
CANDIDATES = 3               # not identified: this many aircraft to pick from, kept with the event
CANDIDATE_NM = 10.0          # ... within this of HPN (one the frequency worked: wherever it was)
PHASE_SCORE = {"arriving": 0.4, "departing": 0.4, "ground": 0.25, "near": 0.25, "low": 0.1}
CANDIDATE_KEYS = ("callsign", "hex", "type", "model", "reg", "alt", "gs", "dist", "phase", "rwy", "lat", "lon", "pos_at")
WORDS_SCORE = 0.5            # a place from the words beats ...
FALLBACK_SCORE = 0.1         # ... the aircraft's or the airport's point (engine: the higher where_score wins)
KEYS = ("type", "model", "reg", "lat", "lon", "alt", "gs", "trk", "phase", "rwy", "dist", "airline", "pos_at", "sq")
SHOWN = ("callsign", "spoken", "hex", "type", "model", "reg", "alt", "gs", "dist", "phase", "rwy", "match", "adsb", "lat",
         "lon", "pos_at", "fix", "status", "why")
KEPT = ("candidates", "picked", "told", "changed")    # an event's own (never a row's): the candidates snapshot, a
                                                       # person's pick, the probable aircraft a push named (told: its
                                                       # hex), the last change of it after that push (changed)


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
                 index=None, rules=None, log: Callable[[str], None] = print, layer: Callable[[], object] | None = None,
                 talkers: Callable[[str, float, float], list] | None = None):
        """layer(): the Aircraft layer (history, position_at, positions_at, aircraft_now), None: no history (replay);
        talkers(channel, t0, t1): the attribution records on a frequency then (sizeup/atc_talkers.py attributed)."""
        self.planes_now, self.clock, self.log = aircraft, clock, log
        self._index, self._rules = index, rules
        self.layer, self.talkers = layer, talkers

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
        if out.get("hex"):
            fx = self.fix(out, float(row.get("start") or at))
            if fx:
                out["fix"] = fx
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

    # -- where it was, and who it may have been ------------------------------------------------------------------------

    def _layer(self):
        try:
            return self.layer() if callable(self.layer) else self.layer
        except Exception:  # noqa: BLE001 - no layer: no history
            return None

    def fix(self, ac: dict | None, at: float) -> dict:
        """The aircraft's position at `at`: its history (the layer), else its fix as matched; {} for none."""
        ac = ac or {}
        ly = self._layer()
        if ac.get("hex") and ly is not None:
            try:
                p = ly.position_at(ac["hex"], at)
            except Exception as e:  # noqa: BLE001 - its fix as matched instead
                self.log(f"intel: airport: history: {type(e).__name__}")
                p = None
            if p:
                return p
        if isinstance(ac.get("lat"), (int, float)) and isinstance(ac.get("lon"), (int, float)):
            return {"lat": round(float(ac["lat"]), 5), "lon": round(float(ac["lon"]), 5), "alt": ac.get("alt"),
                    "trk": ac.get("trk"), "gs": ac.get("gs"),
                    "at": round(float(ac.get("pos_at") or at), 1)}
        return {}

    def worked(self, channel: str, at: float) -> list[dict]:
        """The aircraft the frequency worked within PROBABLE_S of `at`: the attribution records on ADS-B (confirmed or
        probable), [{hex, callsign, at, phase}], oldest first."""
        if self.talkers is None or not channel:
            return []
        try:
            recs = self.talkers(channel, at - PROBABLE_S, at + PROBABLE_S) or []
        except Exception as e:  # noqa: BLE001 - none known: no probable, candidates by position only
            self.log(f"intel: airport: talkers: {type(e).__name__}")
            return []
        return [r for r in recs if r.get("hex")]

    def probable(self, channel: str, at: float) -> dict:
        """No callsign heard: the only aircraft the frequency worked within PROBABLE_S either side, when it is arriving
        or departing HPN (now, else as its record says): {callsign, hex, ..., match PROBABLE_MATCH, status "probable",
        why}. {} when none, or two or more (never a pick between two)."""
        worked = self.worked(channel, at)
        hexes = {w["hex"] for w in worked}
        if len(hexes) != 1:
            return {}
        hx = hexes.pop()
        p = next((a for a in self._planes(channel) if a.get("hex") == hx), None) or {}
        rec = worked[-1]
        phases = [str(p.get("phase") or ""), *(str(w.get("phase") or "") for w in reversed(worked))]
        phase = next((x for x in phases if x in PROBABLE_PHASES), "")      # (then, as its records say; or now)
        if not phase:
            return {}
        ac = _plane_ac(p) if p else {"callsign": rec.get("callsign") or hx.upper(), "hex": hx}
        ac["phase"] = phase
        fx = self.fix(ac, at)
        ac.update({"match": PROBABLE_MATCH, "status": "probable",
                   "why": f"no callsign heard; the only aircraft worked on the frequency within {PROBABLE_S / 60:.0f} min"})
        if fx:
            ac["fix"] = fx
        return ac

    def candidates(self, channel: str, at: float) -> list[dict]:
        """Not identified: the CANDIDATES aircraft it may have been, each with its position at `at` and a match: worked on
        the frequency within PROBABLE_S first, then arriving / departing HPN, then the nearest (within CANDIDATE_NM)."""
        from sizeup import atc
        from sizeup.aircraft import nm
        ly = self._layer()
        try:
            then = ly.positions_at(at) if ly is not None else {}
        except Exception as e:  # noqa: BLE001 - the picture now instead
            self.log(f"intel: airport: history: {type(e).__name__}")
            then = {}
        worked = {w["hex"] for w in self.worked(channel, at)}
        out = []
        for a in self._planes(channel):
            hx = a.get("hex")
            if not hx:
                continue
            fx = then.get(hx) or self.fix(a, at)
            if not fx:
                continue
            d = nm(atc.ARP[0], atc.ARP[1], fx["lat"], fx["lon"])
            if d > CANDIDATE_NM and hx not in worked:
                continue
            phase = str(a.get("phase") or "")
            score = PHASE_SCORE.get(phase, 0.05) + (0.35 if hx in worked else 0.0) + 0.15 * max(0.0, 1 - d / CANDIDATE_NM)
            c = {**_plane_ac(a), "lat": fx["lat"], "lon": fx["lon"], "dist": round(d, 1), "fix": fx,
                 "match": round(min(0.9, score), 2)}
            if hx in worked:
                c["worked"] = True
            out.append(c)
        return rank_candidates(out)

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
        """No place heard: where the aircraft was at the event's time (its fix), else its position as matched, else
        the airport."""
        from sizeup import atc
        fx = (ac or {}).get("fix")
        if isinstance(fx, dict) and isinstance(fx.get("lat"), (int, float)) and isinstance(fx.get("lon"), (int, float)):
            ac = fx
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


def _plane_ac(a: dict) -> dict:
    """A picture's aircraft (sizeup/aircraft.py's answer, as AirportContext reads it) as an event's aircraft."""
    cs = str(a.get("flight") or a.get("cs") or a.get("reg") or a.get("hex") or "").strip()
    out = {"callsign": cs.upper() if cs == a.get("hex") else cs}
    for k in CANDIDATE_KEYS[1:]:
        if a.get(k) is not None and a.get(k) != "":
            out[k] = a[k]
    return out


def unidentified(ac: dict | None) -> bool:
    """An airport event's aircraft not identified on ADS-B: its candidates were taken (so it was looked for) and no
    aircraft is attached (none heard and matched, no probable one, none picked)."""
    return isinstance(ac, dict) and "candidates" in ac and not ac.get("hex")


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


def rank_candidates(cands: list[dict]) -> list[dict]:
    """The candidates ranked (worked on the frequency first, then arriving / departing, then the nearest), CANDIDATES at most."""
    return sorted(cands, key=lambda c: (not c.get("worked"), c.get("phase") not in PROBABLE_PHASES,
                                        c.get("dist", 0), c["hex"]))[:CANDIDATES]


def merge_candidates(cur: list[dict], fresh: list[dict]) -> list[dict]:
    """The snapshot taken at raise, with the aircraft worked on the frequency since (a late transmission in the window)
    added, ranked as at raise, CANDIDATES at most; the snapshot's own entries are never replaced."""
    have = {c.get("hex") for c in cur}
    return rank_candidates([*cur, *(c for c in fresh if c.get("worked") and c.get("hex") not in have)])


def line(ac: dict | None) -> str:
    """The aircraft as one line (the push, the console, the Intel page): cad.airport_alerts.aircraft_line's; a
    probable one says so ("probable: no callsign"), a picked one "picked"."""
    if not ac or not (ac.get("callsign") or ac.get("spoken")):
        return ""
    from sizeup.cad.airport_alerts import aircraft_line
    out = aircraft_line(ac)
    if ac.get("picked"):
        out += " · picked"
    elif ac.get("status") == "probable" and not ac.get("found"):     # (a found one's line says it, #1463)
        out += " · probable: no callsign"
    return out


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
    out = {"aircraft": ac, "aircraft_line": line(ac)}
    if unidentified(ac):
        out["aircraft_unid"] = True           # "Aircraft not identified" (its candidates in More info)
    return out


def end_words(why: str) -> str:
    """An emergency squawk's end, worded by its reason (sizeup/aircraft.py's watch; #1070 review): only a squawk that
    changed back, or an emergency status turned off, is "cleared"; anything else (no longer reported: it may have
    crashed, or left reception) says so as the alarm's "Ended: <reason>" does, never "cleared"."""
    why = str(why or "").strip() or "no longer reported"
    if why.startswith("squawk ended"):
        return "Squawk cleared" + why[len("squawk ended"):]          # "Squawk cleared (now 1200)"
    if why == "emergency ended":
        return "Emergency cleared"
    if why.startswith("left the area"):
        return "L" + why[1:]                                          # (still an emergency: never "ended")
    return f"Ended: {why}"


def squawk_message(e, pack_label: str, public_url: str = "", tz=None, changed: bool = False, ended: str = "",
                   again: bool = False, first: bool = False) -> dict:
    """An emergency squawk's push (#1070, engine.squawk), the PD layout: the title says what (the squawk's meaning) and
    who; line 1 where (its fix from HPN), line 2 the time and level, line 3 the aircraft: callsign (type) · altitude ·
    speed · distance from HPN · phase and runway. Changed: "now <code>" (re-pushed once per change); ended (the watch's
    reason): the end's update at a lower priority, worded by its reason (end_words). The click: the Intel page."""
    cleared = bool(ended)
    from datetime import datetime
    from urllib.parse import quote
    ac = e.aircraft or {}
    who = str(ac.get("callsign") or ac.get("reg") or ac.get("hex") or "aircraft")
    meaning = str(ac.get("meaning") or "emergency")
    lost, left = ended == "no longer reported", ended.startswith("left the area")      # (never "ended"; the first of them sounds)
    what = ("No longer heard" if lost else end_words(ended) if cleared else
            f"Heard again: {meaning}" if again else ("now " if changed else "") + meaning)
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
    body = "\n".join(x for x in (where, " · ".join(x for x in (when, "not heard" if lost else "left the area" if left else
                                                        "ended" if cleared else e.level) if x),
                                 " · ".join(bits)) if x)
    click = f"{public_url.rstrip('/')}/radio?view=all&intel={quote(str(e.id))}" if public_url and e.id is not None else ""
    return {"title": title, "body": body, "tags": ["rotating_light", "airplane"], "priority": (3 if first else 2) if cleared else 5,
            "click": click}


def wire_squawks(layer, alarms, intel, forwarding=lambda: False) -> None:
    """The emergency watch's hooks (sizeup/aircraft.py) to the console alarm (sizeup/cad/alarms.py) and the intel
    squawk event (engine.squawk), as the app wires them (#1070 review). An emergency squawk is "gospel": it ALWAYS pages
    by some path, at once:
      - the intel push first, when it is the push (engine.squawk_to_intel: "intel" mode and squawk_topic "intel");
      - the alarm pushes (the alerts topic) unless that intel push went out (engine.squawk_paged): intel off, its pack,
        category or rule off, no intel topic, not the leader, the kill switch, "legacy" mode: the alarm pages;
      - an intel push whose delivery failed later: the alarm pushes then (engine.on_squawk_unsent);
      - the end, and "heard again" after it, go through the path that paged the start (alarms._aircraft_word holds
        back what would repeat).
    forwarding(): a station forwarding to the hub raises nothing (the hub does)."""
    def on_squawk(what, ev, push, why):
        if forwarding():
            return None
        return intel.squawk(what, ev, push=push and intel.squawk_to_intel(), why=why)

    def on_emergency(ev):
        if forwarding():
            return None
        paged = intel.squawk_paged(ev)
        aid = alarms.on_aircraft(ev, push=not paged)
        if not paged:
            intel.squawk_alarm_paged(ev)
        return aid

    def on_clear(ev, aid, why, quiet=False):
        intel.squawk_take_end(ev)              # (paged by intel: the alarm decides when its end is said there)
        return alarms.aircraft_cleared(ev, aid, why, quiet=quiet)

    def on_again(ev, within):
        if forwarding():
            return None
        aid = alarms.aircraft_again(ev, within)
        if aid is not None:
            intel.squawk_heard(ev)             # (no second intel push of it)
        return aid

    def unsent(ev):
        cur = (getattr(layer, "emerg", None) or {}).get(ev.get("key") or "")
        aid = (cur or {}).get("alarm")
        if aid is not None:
            alarms.aircraft_push(aid, ev)
            intel.squawk_alarm_paged(ev)

    layer.on_squawk, layer.on_emergency, layer.on_clear = on_squawk, on_emergency, on_clear
    layer.on_again = on_again
    layer.on_restore = lambda: [] if forwarding() else alarms.aircraft_open()
    layer.on_heard = lambda aid, ev: None if forwarding() else alarms.aircraft_heard(aid, ev)
    layer.on_tick = lambda: None if forwarding() else alarms.aircraft_due()
    alarms.aircraft_say = lambda ev, again, why, first: intel.squawk_say(ev, again, why, first)
    intel.on_squawk_unsent = unsent
