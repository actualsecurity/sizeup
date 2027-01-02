"""GET /api/v1/prealerts/{id}/aircraft (#1464, docs/mobile-api.md section 4.5): an airport alert's own aircraft, live,
the same one with the same "probable" as the console's (#1463). The `alert_aircraft` feature.

Nothing is found or decided here: the alert's aircraft, how sure it is and its words are what the console's card says
(context_bundle, alert_aircraft.py, the intel engine), its trail the one the console draws (intel/airtrail.py). A read
fetches nothing; while the alert is open it marks that someone is looking, as an open web page does. Nothing is written.

A position is `live` only while the picture is fresh. Otherwise it is the last one known, with its own time."""
from __future__ import annotations

import re

from sizeup import aircraft as air
from sizeup import alert_aircraft, context_bundle, sourcekeys
from sizeup.intel import airrows, airtrail

from . import paging
from .errors import error
from .prealerts import AIRPORT, SQUAWK_ID
from .rev import rev_of

CACHE = "private, no-cache"
TRAIL_MAX = 300                        # points sent: the older half thinned past that, the start kept
LEVEL_FPM = 300                        # the web's "level"


def answer(reads, raw_id: str, principal, headers, missing: type[Exception]) -> tuple:
    """missing: the CAD's error for no such row (reads.py hands it in: nothing here imports the CAD)."""
    cad = reads._cad
    m = reads.prealerts.resolve(raw_id, lambda: reads.standing(principal), reads._prealerts_all)
    with sourcekeys.request_context(True):           # (a signed-in person, as the console's gate asks; who may: resolve)
        if m is not None:
            got = _airport(cad, int(m[2]), missing) if m[1] == AIRPORT else _intel(cad, int(m[2]))
        else:                                        # an emergency's alarm whose pre-alert is no longer listed
            squawk = SQUAWK_ID.fullmatch(raw_id.replace("%3A", ":"))
            got = _alarm(cad, int(squawk[1])) if squawk else None
        if got is None:
            return error(404, "not_found", "no such pre-alert")
        obj = _answer(getattr(cad, "aircraft_layer", None), got)
    rev = rev_of(obj)
    head = {"ETag": paging.etag(rev), "Cache-Control": CACHE}
    if paging.matches(headers, rev):
        return 304, b"", "application/json", head
    status, body, more = paging.answer({}, {"version": rev, **obj}, rev)
    return status, body, {**more, **head}


# -- the alert's aircraft, as the console has it: {open, line, hex, status, rec, trail, fix, since} -----------------

def _airport(cad, pid: int, missing: type[Exception]) -> dict | None:
    try:
        a = cad.airport_alerts.get(pid)
    except missing:
        return None
    card = context_bundle._alert_aircraft(cad, a, cad.clock())
    hx = str(card.get("hex") or card.get("trail_hex") or "")
    rec, stored, since = airrows.aircraft_of(a), None, a["at"]
    finder = getattr(cad, "alert_aircraft", None)
    level = finder is not None and bool((a.get("data") or {}).get("alert_level"))
    is_open = a["status"] == "open"
    if level:
        is_open = pid in finder.followed()
        with finder._lock:
            stored = finder.trails.get(pid)
            rec = (finder._current(a) if card.get("hex") else finder._candidate(a, hx)) or {}
    status = ""
    if hx:
        if not card.get("hex"):
            status = "unconfirmed"
        elif rec.get("picked") or rec.get("found") == "pick":
            status = "picked"
        elif level:
            sure = float(rec.get("match") or 0) >= alert_aircraft.TAIL_SURE
            status = rec.get("status") or ("identified" if sure else "probable")
        else:
            status = rec.get("status") or "identified"
    return {"open": is_open, "line": card.get("line") or "", "hex": hx, "status": status, "rec": rec,
            "trail": stored, "fix": card.get("fix") or rec.get("fix"), "since": since}


def _intel(cad, eid: int) -> dict | None:
    from sizeup.intel.airport import line
    engine = cad.intel
    ev = engine.events.get(eid)
    if ev is None:
        return None
    pack = engine.pack(ev.pack)
    rec = (ev.aircraft or {}) if pack is not None and pack.src.get("airport") else {}
    hx, stored = str(rec.get("hex") or ""), None
    if hx:
        with engine._lock:
            stored = engine.air_trails.get(ev.id)
    status = "" if not hx else "picked" if rec.get("picked") else rec.get("status") or "identified"
    return {"open": ev.status == "open", "line": line(rec), "hex": hx, "status": status, "rec": rec, "trail": stored,
            "fix": rec.get("fix"), "since": None}


def _alarm(cad, aid: int) -> dict | None:
    r = cad.store.one("SELECT traffic_id, subject, created_at, ended_at, ack_by FROM alarms WHERE id = ? "
                      "AND source = 'adsb'", (aid,))
    m = re.fullmatch(r"adsb:([0-9a-f~]{1,8}):.*", str(r["traffic_id"])) if r else None
    if m is None:
        return None
    over = r["ended_at"] is not None or str(r["ack_by"]).startswith("ADS-B")
    return {"open": not over, "line": str(r["subject"]), "hex": m[1], "status": "identified", "rec": {}, "trail": None,
            "fix": None, "since": r["created_at"]}


# -- where it is ------------------------------------------------------------------------------------------------------

def _seen(layer, hx: str) -> tuple[dict, float] | None:
    """(the aircraft as the layer has it now, the time of its position on the hub's clock); None: not tracked."""
    if layer is None:
        return None
    ac = layer.aircraft_now(hx)
    if ac is None or ac.get("lat") is None:
        return None
    with layer._lock:
        t, fetched, now = layer.tracks.tracks.get(hx), layer.st["fetched"], layer.tracks.now
        if t is None or fetched is None or now is None:
            return None
        return ac, fetched - max(0.0, now - t.pos_time)


def _trail(layer, got: dict) -> list:
    """The console's trail: the stored one, else from the fix and the layer's history; growing while the alert is open.
    [[t, lon, lat, alt]]."""
    hx, stored = got["hex"], got["trail"]
    pts = list(stored["pts"]) if stored and stored["hex"] == hx else []
    frozen = bool(pts) and (stored["state"] != "live" or not got["open"])
    if not frozen and got["open"]:
        history = airtrail._history(layer, hx, got["since"])
        if pts:
            airtrail.grow(pts, history)
        else:
            pts = airtrail.seed(got["fix"], history)
    return airtrail.bound(pts, TRAIL_MAX)


def _position(layer, got: dict, pts: list, fresh: bool) -> dict:
    """{lat, lon, altitude_ft | on_ground, speed_kt, track_deg, vertical_fpm, fix_at, live}; {} when none is known."""
    seen = _seen(layer, got["hex"]) if got["open"] and got["status"] != "unconfirmed" else None
    speed = track = vr = None
    live = False
    if seen is not None:
        ac, at = seen
        lat, lon, alt, speed, track, vr = (ac.get(k) for k in ("lat", "lon", "alt", "gs", "trk", "vr"))
        live = fresh and layer.clock() - at <= air.STALE_S
    elif pts:
        at, lon, lat, alt = pts[-1]
    elif got["fix"] and got["fix"].get("lat") is not None:
        fx = got["fix"]
        lat, lon, alt, speed, track, at = (fx.get(k) for k in ("lat", "lon", "alt", "gs", "trk", "at"))
    else:
        return {}
    ground = alt == "ground"
    out = {"lat": round(float(lat), 5), "lon": round(float(lon), 5),
           "altitude_ft": None if ground or alt is None else int(alt), "on_ground": True if ground else None,
           "speed_kt": None if speed is None else int(speed), "track_deg": None if track is None else int(track),
           "vertical_fpm": None if vr is None or ground else int(vr),
           "trend": None if vr is None or ground else
           "level" if abs(vr) <= LEVEL_FPM else "climbing" if vr > 0 else "descending",
           "fix_at": round(float(at), 1) if at else None}
    return {**{k: v for k, v in out.items() if v is not None}, "live": live}


def _credits(layer, hx: str) -> list[dict]:
    """The sources of the position shown."""
    if layer is None or not hx:
        return []
    src = (layer.aircraft_now(hx) or {}).get("src")
    feeds = [f for f in layer.feeds if f.key == src] or [f for f in layer.feeds if not f.local]
    out = []
    for f in feeds:
        m = air.FEEDS[f.key]
        c = {"text": m["credit"], "url": m["link"], "licence": m["licence"], "licence_url": m["terms"]}
        out.append({k: v for k, v in c.items() if v and not (k == "licence" and f.local)})
    return out


def _answer(layer, got: dict) -> dict:
    fetched = None if layer is None else layer.st["fetched"]
    stale = fetched is None or bool(layer.st["error"]) or layer.clock() - fetched > air.STALE_S
    if layer is not None and got["open"]:
        layer.looked()                                # (also with none found yet: one may turn up)
    obj = {"open": got["open"], "stale": stale, "every_s": air.PRIMARY_S, "line": got["line"], "aircraft": None,
           "credits": _credits(layer, got["hex"])}
    if not got["hex"]:
        return obj
    rec, pts = got["rec"], _trail(layer, got)
    shown = (layer.aircraft_now(got["hex"]) or {}) if layer is not None else {}
    ac = {"id": got["hex"], "callsign": rec.get("callsign") or rec.get("spoken") or shown.get("cs"),
          "type": rec.get("type") or shown.get("type"), "model": rec.get("model") or shown.get("model"),
          "status": got["status"], **_position(layer, got, pts, not stale)}
    landed = rec.get("landed_at") or rec.get("down_at") or (got["trail"] or {}).get("state") == "landed"
    ac = {k: v for k, v in ac.items() if v is not None and v != ""}
    if landed:
        ac["landed"] = True
        ac["live"] = False
    ac.setdefault("live", False)
    ac["trail"] = [[p[1], p[2]] for p in pts]
    return {**obj, "aircraft": ac}
