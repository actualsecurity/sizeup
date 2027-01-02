"""/api/v1/map/aircraft (docs/mobile-api.md section 5.9): the web map's aircraft for the app's, as the hub already
holds them (sizeup/aircraft.py). The `map_aircraft` feature, every signed-in person.

A read fetches nothing and waits for nothing. It only marks that someone is looking, as an open web map does, so the
layer keeps its own schedule (never faster, however many phones read); the mark runs out by itself (DEMAND_S). The
answer is built once for each new picture and shared by every phone.

A list with nobody in it must never pass for a quiet sky: no current data is a 503, sources that fail or say nothing are
`stale`."""
from __future__ import annotations

import json
import threading

from sizeup import aircraft as air

from . import paging
from .errors import error
from .rev import rev_of

CACHE = "private, no-cache"
MAX_AIRCRAFT = 250
LEVEL_FPM = 300                        # the web's "level" (static/aircraft.js)
RETRY_S = int(air.PRIMARY_S)


def _trend(vr) -> str | None:
    return None if vr is None else "level" if abs(vr) <= LEVEL_FPM else "climbing" if vr > 0 else "descending"


def _plane(a: dict, fetched: float, overhead: bool) -> dict:
    """One aircraft of the web's answer, only what a phone draws. Never the owner or operator."""
    alt, vr, ground = a.get("alt"), a.get("vr"), a.get("alt") == "ground"
    out = {"id": a["hex"], "callsign": a.get("cs"), "registration": a.get("reg"), "type": a.get("type"),
           "model": a.get("model"), "airline": a.get("airline"), "category": a.get("cat"),
           "helicopter": True if a.get("kind") == "helicopter" or a.get("cat") == "A7" else None,
           "phase": None if overhead else a.get("phase"), "overhead": True if overhead else None,
           "lat": a["lat"], "lon": a["lon"], "altitude_ft": None if ground or alt is None else int(alt),
           "on_ground": True if ground else None,
           "speed_kt": None if a.get("gs") is None else int(a["gs"]),
           "track_deg": None if a.get("trk") is None else int(a["trk"]),
           "turn_dps": a.get("tr"), "vertical_fpm": None if vr is None or ground else int(vr),
           "trend": None if ground else _trend(vr), "squawk": a.get("sq"), "emergency": a.get("emerg"),
           "distance_nm": a.get("dist"), "eta_s": None if a.get("eta") is None else int(a["eta"]),
           "position": a.get("pos"), "fix_at": round(fetched - (a.get("age") or 0.0), 1), "trail": a.get("trail")}
    return {k: v for k, v in out.items() if v is not None and v != "" and v != []}


def _credits(layer, view: list[dict]) -> list[dict]:
    """The sources of what is drawn (a position or a plane's details), every configured one when none is drawn."""
    used = {a.get(k) for a in view for k in ("src", "det")}
    feeds = [f for f in layer.feeds if f.key in used] or [f for f in layer.feeds if not f.local]
    out = []
    for f in feeds:
        m = air.FEEDS[f.key]
        c = {"text": m["credit"], "url": m["link"], "licence": m["licence"], "licence_url": m["terms"]}
        out.append({k: v for k, v in c.items() if v and not (k == "licence" and f.local)})
    if any(a.get("model_src") == "faa" or a.get("reg_src") == "faa" for a in view):
        out.append({"text": air.REGISTRY_CREDIT})
    return out


class Aircraft:
    """The answer, built once for each new picture of one layer."""

    def __init__(self):
        self._lock = threading.Lock()
        self._built: tuple | None = None          # (what it was built from, rev, body)

    def get(self, layer, stale: bool) -> tuple[str, bytes]:
        with self._lock:
            with layer._lock:
                made_from = (id(layer), layer.st["seq"], layer.st["fetched"], frozenset(layer.sos_on), stale)
                have = self._built
                if have is not None and have[0] == made_from:
                    return have[1], have[2]
                fetched = layer.st["fetched"]
                view, over = [dict(a) for a in layer.view], [dict(a) for a in layer.overhead]
            items = [_plane(a, fetched, False) for a in view] + [_plane(a, fetched, True) for a in over]
            obj = {"at": round(fetched, 1), "stale": stale, "stale_s": air.STALE_S, "drop_s": air.DROP_S,
                   "every_s": air.PRIMARY_S, "airport": {"icao": air.ICAO, "lat": air.ARP[0], "lon": air.ARP[1]},
                   "credits": _credits(layer, view), "aircraft": items[:MAX_AIRCRAFT]}
            rev = rev_of(obj)
            body = json.dumps({"version": rev, **obj}, separators=(",", ":")).encode()
            self._built = (made_from, rev, body)
            return rev, body


_AIRCRAFT = Aircraft()


def _heard_nothing(layer, now: float) -> bool:
    """No source that answered lately reported any aircraft at all, drawn or not: by an airport that is a source gone
    quiet (or one that stopped serving us), not an empty sky."""
    return not any(f.st["n"] for f in layer.feeds if f.st["ok"] is not None and now - f.st["ok"] <= air.FEED_KEEP_S)


def get_aircraft(ctx) -> tuple:
    if not (ctx.features or {}).get("reads"):
        return error(404, "not_found", "no such path")
    layer = None if ctx.reads is None else getattr(ctx.reads._cad, "aircraft_layer", None)
    if layer is None or not layer.configured:
        return error(503, "unavailable", "there are no aircraft here", 300)
    layer.looked()
    now = layer.clock()
    fetched, failed = layer.st["fetched"], bool(layer.st["error"])
    if fetched is None or now - fetched > air.DROP_S:
        return error(503, "unavailable", "no current aircraft data: try again", RETRY_S)
    stale = failed or now - fetched > air.STALE_S or _heard_nothing(layer, now)
    rev, body = _AIRCRAFT.get(layer, stale)
    head = {"ETag": paging.etag(rev), "Cache-Control": CACHE}
    if paging.matches(ctx.headers, rev):
        return 304, b"", "application/json", head
    return 200, body, "application/json", head
