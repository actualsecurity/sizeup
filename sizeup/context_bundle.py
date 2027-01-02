"""A pre-alert's context bundle: everything known around one pre-alert, as plain data. The CAD's More info page
(/cad#prealert/<kind>/<id>, static/prealert-info.js) renders it, and the inference layer will read the very same
bundle, so what a person sees and what a model is given never drift apart. Read only: nothing here writes, captures
or fetches anything new; every list is capped.

    build(cad, kind, pid, admin=False, may="viewer")   the bundle (NotFound: no such pre-alert, or not this reader's)
    page_path(kind, pid) / page_url(public_url, kind, pid)   the page's address (the push's click link, a later PR)

Kinds (the event's stable identity is (kind, id); the id is the table's own):

    phone     prealerts (sizeup/prealert.py) with its incoming_pages press: the ring, who raised it, how it ended
    radio     incoming (sizeup/cad/sources.py, "Possible incoming"): the transmission heard, how it ended
              (both a shorter bundle: summary, open, outcome, and trigger or phone: sizeup/intel/prerows.py)

    airport   airport_alerts (sizeup/cad/airport_alerts.py): HPN ATC, ADS-B emergencies, 60 Control's airport alert
              levels. Evidence kept: the transmissions as snippets ({id, at, channel, text, hits, context}: the text
              itself, so it outlives the radio log), the aircraft named (a snapshot each, with its fix time), the
              location words and an approximate point, the ADS-B details (lines), the outcome (who, when, the note)
    intel     intel_events (sizeup/intel/events.py): radio pre-alerts. Evidence kept: the transmissions by id only
              (traffic_ids; their words are the radio log's, kept as long as it keeps them), the rules with their
              weights, the scores, the gazetteer's place, the hits per transmission (intel_hits, 30 days) and the
              verdicts (intel_feedback)

The bundle (SCHEMA_VERSION; every section says why it is empty in "empty", "" when it isn't):

    event         {kind, id}: stable; a later PR keeps an append-only log of updates per event against it
    schema, generated_at, cursor   the cursor changes whenever anything shown changes (a poll compares it)
    summary       title, source, category, when, the scores
    why           the rules / categories that fired, their weights, the words matched. Rule phrases (an intel pack's
                  patterns) only for an admin, app or platform (the rules page itself, Settings > Platform > Alerts > Intel, is a
                  platform admin's: api.py ADMIN_READS); the words heard are
                  the transcript's own and shown to every reader
    radio         what raised it and the radio after it, both kinds (radio_after's docstring)
    trigger       the evidence transmissions: time, channel, talker / unit, the full transcript, has_audio (the clip's
                  audio is played from /api/audio/<id>.wav while the hub keeps it), the words each matched
    before_after  the same and related channels (WINDOW_S each side, per source) around the trigger, oldest first: the
                  nearest CAP["before"] before the first evidence and CAP["after"] from it on
    place         the point (approximate when it is), the words or the gazetteer's label, other readings, and what is
                  near: pre-plan points (hydrants, Knox boxes ... as entered), cameras (when the app wired a lookup).
                  Only for a site (SITE_PRECISIONS): an intel place confirmed, or unconfirmed but sure with no other
                  reading ("unconfirmed": true); never ATC's approximate point. An intel event's corrected: the place a
                  note picked for it, the latest (sizeup/intel/notes.py; None: none), shown apart from the engine's
    site_history  strictly before the pre-alert: the calls at that address or site (the address key, as History here;
                  the airport: its AIRPORT events), newest first, with their comments, disposition, units and times;
                  the earlier pre-alerts there; the address notes (premise notes the reader may see). Rule hits a
                  non-admin sees: the rules the event fired on, or ones that map or push now
    now           open calls near it and the units on them; for the airport, the aircraft as recorded with the alert
                  (only those it names: the traffic around it is not kept)
    outcome       accepted / dismissed / expired / ended, by whom and when; the event it made or is near; the verdicts;
                  an intel event's handoff ([from console, to console, to town]: another department's console took the call)
    siblings      intel only: the other events on its source in its window ({items: [{id, at, category, label}],
                  calls: [{at, n, consoles}], window_s}: sizeup/intel/eventlog.py neighbours), each
                  event's own More info a link away; a call that is no event (a dispatch console's) in the Timeline

Another P25 system's transmissions (an intel pre-alert's) are in it only for a reader who may see them: the caller
sets sizeup.sourcekeys.request_context (the API does), else comms leaves them out, as everywhere."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime

from sizeup import airport_watch, radionames, sourcekeys
from sizeup.cad import addrkey
from sizeup.cad.airport import _norm as airport_norm
from sizeup.cad.store import TZ, CadError, assumed
from sizeup.intel.events import VOTE_ROWS
from sizeup.intel.model import lowest

SCHEMA_VERSION = 1
KINDS = ("airport", "intel", "phone", "radio")
OPEN = ("queued", "pending", "active")
# before / after the trigger, each side, per source (airport_alerts' source, or "intel"); a caller may pass its own
WINDOW_S = {"atc": 300.0, "radio": 300.0, "adsb": 600.0, "intel": 600.0}
# the radio after an airport pre-alert (radio_after): the channel it was heard on until this long after it ended, never
# past this long after it was raised; its event's radio while the event is open, never past RADIO_EVENT_MAX_S
RADIO_TAIL_S = 300.0
RADIO_HEAD = 20          # when more came after it than are kept: the first this many, and the newest
RADIO_SCAN = 2000        # ... and this many read, oldest first, for the switch
RADIO_MAX_S = 2 * 3600.0
RADIO_EVENT_MAX_S = 6 * 3600.0
CAP = {"radio": 60, "trigger": 12, "before": 30, "after": 30, "site_calls": 10, "comments": 5, "site_prealerts": 10, "notes": 10,
       "preplan": 12, "cameras": 3, "now_calls": 10, "feedback": 20, "related_channels": 6}
SITE_YEARS = 5                  # site history goes back this far at most
NOW_NEAR_M = 1500.0             # "now": open calls this close to the point
# an intel place good enough to be a site (address key, notes, pre-plan points, earlier calls): these precisions (a
# block or a street is a stretch, never a building), confirmed by the words; or unconfirmed but the gazetteer sure
# (where at least UNCONFIRMED_WHERE) with no other reading: police rarely say the town ("respond to 120 Example Ave"),
# and those are the addresses notes matter at. Then the bundle says "unconfirmed place". ATC's point: never a site
SITE_PRECISIONS = ("address", "intersection", "landmark")
UNCONFIRMED_WHERE = 0.75
TEXT_MAX = 600                  # a remark or a comment, clipped


class NotFound(Exception):
    """No such pre-alert (or one this reader may not see): the API's 404, never a hint that it exists."""


def page_path(kind: str, pid: int) -> str:
    """'/cad#prealert/intel/12': only the kind and the id (the page asks for the rest, signed in)."""
    if kind not in KINDS:
        raise ValueError(f"kind: one of {', '.join(KINDS)}")
    return f"/cad#prealert/{kind}/{int(pid)}"


def page_url(public_url: str, kind: str, pid: int) -> str:
    """The page's full address for a push's click ('' without a public address: no link)."""
    base = (public_url or "").rstrip("/")
    return base + page_path(kind, pid) if base else ""


def _empty(items: list, why: str) -> dict:
    return {"items": items, "empty": "" if items else why}


def _clip(v, n: int = TEXT_MAX) -> str:
    t = str(v or "")
    return t if len(t) <= n else t[:n - 1] + "…"


def _incident(cad, iid) -> dict | None:
    if not iid:
        return None
    r = cad.store.one("SELECT id, number, type, subtype, status, address, lat, lon, created_at, closed_at, disposition "
                      "FROM incidents WHERE id = ?", (int(iid),))
    return dict(r) if r else None


# -- transmissions ----------------------------------------------------------------------------------------------------

TX_KEYS = ("id", "start", "end", "channel", "source", "system", "service", "talkgroup", "talker", "radio_id", "rig",
           "dispatcher", "model", "status", "emergency", "atc_text", "fixed_text", "fixes", "atc_snaps", "atc_weak",
           "carrier_db", "mhz", "voice_at")


def _tx(cad, r: dict) -> dict:
    """A transmission as the bundle carries it: the transcript in full ("text": as transcribed, so the row's "As
    transcribed" hover has it; "shown": the written form when that differs: ATC's, the status words put back), whether
    its audio is still kept."""
    out = {k: r.get(k) for k in TX_KEYS if r.get(k) not in (None, "", [])}
    out["text"] = r.get("text") or ""
    shown = r.get("atc_text") or r.get("fixed_text") or r.get("corr_text") or out["text"]
    if shown != out["text"]:
        out["shown"] = shown
    out["transcript_kept"] = True
    out["has_audio"] = bool(cad.has_clip(r["id"]))
    return out


def _rows(cad, where: list, args: list, limit: int) -> list[dict]:
    """Radio log rows, newest first, decorated as the Radio view shows them; another system's only for a reader who
    may see them (comms._fetch)."""
    rows = cad.comms._fetch(where, args, limit)
    cad.comms._decorate(rows)
    return rows


def _by_ids(cad, ids: list[str]) -> dict[str, dict]:
    if not ids:
        return {}
    rows = _rows(cad, [f"t.id IN ({','.join('?' * len(ids))})"], list(ids), len(ids))
    return {r["id"]: r for r in rows}


def _fetch_asc(cad, where: list, args: list, limit: int) -> list[dict]:
    """_rows, oldest first (comms._fetch's own gate)."""
    rows = cad.comms._fetch(where, args, limit, order="ASC")
    cad.comms._decorate(rows)
    return rows


def _window(cad, found: list[dict], window_s: float, evidence: set[str]) -> dict:
    """The same and related channels (the same system and talkgroup group) around the trigger, oldest first: up to
    CAP["before"] before the first evidence (the nearest ones) and CAP["after"] from it on (the evidence among them)."""
    if not found:
        return {"window_s": window_s, "channels": [], "items": [], "empty": "no transmission to look around"}
    lo = min(r["start"] for r in found) - window_s
    hi = max(r.get("end") or r["start"] for r in found) + window_s
    chans = list(dict.fromkeys(r["channel"] for r in found if r.get("channel")))
    groups = list(dict.fromkeys((r.get("system") or "", r.get("group") or "") for r in found if r.get("group")))
    ors, args = [], []
    if chans:
        ors.append(f"t.channel IN ({','.join('?' * len(chans))})")
        args += chans
    for system, group in groups[:CAP["related_channels"]]:
        ors.append('(t.system = ? AND t."group" = ?)')
        args += [system, group]
    if not ors:
        return {"window_s": window_s, "channels": [], "items": [], "empty": "no channel to look on"}
    first = min(r["start"] for r in found)
    before = _rows(cad, ["t.start >= ? AND t.start < ?", " OR ".join(ors)], [lo, first, *args], CAP["before"])
    after = _fetch_asc(cad, ["t.start >= ? AND t.start <= ?", " OR ".join(ors)], [first, hi, *args],
                       CAP["after"] + len(evidence))
    rows = list(reversed(before)) + after
    items = []
    for r in rows:
        t = _tx(cad, r)
        t["evidence"] = r["id"] in evidence
        t["related"] = r.get("channel") not in chans
        items.append(t)
    # what the page says: each channel's one name (sizeup/radionames.py); the real labels stay what is matched above
    shown = list(dict.fromkeys(radionames.short(r) for r in found if r.get("channel")))
    related = list(dict.fromkeys(radionames.short(r) for r in rows if r.get("channel") and r.get("channel") not in chans))
    return {"window_s": window_s, "from": lo, "to": hi, "channels": shown, "related_channels": related,
            "capped": {"before": len(before) >= CAP["before"], "after": len(after) >= CAP["after"] + len(evidence)},
            "items": items,
            "empty": "" if items else f"nothing else heard within {window_s / 60:g} min"}


# -- the place and what is there ------------------------------------------------------------------------------------

def _corrected(cad, eid: int) -> dict | None:
    """The place a note picked for an intel event (sizeup/intel/notes.py), the latest edited: {where (as written, its
    qualifier in front), label, lat, lon, precision, place_key, heard, by, at, note_id}; None: none."""
    try:
        r = cad.store.one("SELECT id, corrected_lat, corrected_lon, corrected_precision, corrected_label, "
                          "corrected_qualifier, corrected_place, corrected_place_key, heard, author, updated_at "
                          "FROM intel_notes WHERE event_id = ? AND corrected_lat IS NOT NULL "
                          "ORDER BY updated_at DESC, id DESC LIMIT 1", (int(eid),))
    except sqlite3.OperationalError:          # (a store without the notes' columns: none)
        return None
    if r is None:
        return None
    from sizeup.intel.notes import _who
    q = r["corrected_qualifier"] or ""
    text = r["corrected_place"] or r["corrected_label"] or ""
    where = cad.lists.qualified(q, text) if hasattr(cad.lists, "qualified") else " ".join(x for x in (q, text) if x)
    return {"where": where, "label": r["corrected_label"], "lat": r["corrected_lat"], "lon": r["corrected_lon"],
            "precision": r["corrected_precision"], "qualifier": q, "place_key": r["corrected_place_key"],
            "heard": r["heard"], "by": _who(r["author"]), "at": r["updated_at"], "note_id": r["id"]}


def _site(cad, label: str, lat, lon) -> dict:
    """The address keys of a place (as an incident at it would have), for History here's lookups."""
    try:
        k = cad.addrs.key_of({"id": None, "address": label or "", "lat": lat, "lon": lon})
        return k.as_dict()
    except Exception:  # noqa: BLE001 - no key: the point alone
        return {"addr_key": "", "bldg_key": "", "addr_street": "", "addr_how": "", "addr_label": ""}


def _nearby(cad, key: dict, lat, lon, may: str, address: str = "") -> dict:
    out = {}
    pseudo = {"id": 0, "type": "", "bldg_key": key.get("bldg_key") or "", "address": address, "lat": lat, "lon": lon}
    pp = getattr(cad, "preplan", None)
    if pp is None:
        out["preplan"] = _empty([], "no pre-plan points here")
    else:
        pts = pp.for_incident(pseudo, may)[:CAP["preplan"]]
        out["preplan"] = _empty([{k: p.get(k) for k in ("id", "kind", "label", "note", "lat", "lon", "addr_label", "priority", "nearby", "at_address")}
                                 for p in pts], "no pre-plan points at this address")
    cams = getattr(cad, "cameras_near", None)
    if cams is None or lat is None:
        out["cameras"] = _empty([], "no camera lookup here" if cams is None else "no point")
    else:
        try:
            cs = cams(float(lat), float(lon))[:CAP["cameras"]]
        except Exception:  # noqa: BLE001 - the bundle never fails on a camera
            cs = []
        out["cameras"] = _empty([{k: c.get(k) for k in ("id", "name", "road", "dir", "lat", "lon", "km")} for c in cs],
                                "no camera nearby")
    out["hydrants"] = _empty([], "hydrants: on the map's GIS layer (no lookup by point)")
    return out


def _site_calls(cad, key: dict, lat, lon, airport: bool, place_name: str, at: float) -> dict:
    """The calls at the site strictly before the pre-alert (at), at most SITE_YEARS back, newest first."""
    since = at - SITE_YEARS * 365 * 86400
    rows: list[dict] = []
    basis = []
    if key.get("bldg_key") or lat is not None:
        try:
            rows = list(cad.addrs.building(key.get("bldg_key") or "", lat, lon, key.get("addr_street") or ""))
            basis.append("address" if key.get("bldg_key") else "point")
        except Exception:  # noqa: BLE001 - History here's own errors never stop the bundle
            rows = []
    if airport:
        seen = {r["id"] for r in rows}
        rows += [r for r in cad.store.q("SELECT id, number, created_at, closed_at, type, subtype, disposition, status, address, "
                                        "addr_label, lat, lon FROM incidents WHERE created_at >= ? AND created_at < ? AND type = "
                                        "'AIRPORT' AND number IS NOT NULL ORDER BY created_at DESC LIMIT ?",
                                        (since, at, CAP["site_calls"]))
                 if r["id"] not in seen]
        basis.append("airport events")
    if place_name:
        seen = {r["id"] for r in rows}
        rows += [r for r in cad.store.q("SELECT id, number, created_at, closed_at, type, subtype, disposition, status, address, "
                                        "addr_label, lat, lon FROM incidents WHERE created_at >= ? AND created_at < ? AND place = ? "
                                        "COLLATE NOCASE AND number IS NOT NULL ORDER BY created_at DESC LIMIT ?",
                                        (since, at, place_name, CAP["site_calls"])) if r["id"] not in seen]
        basis.append("common place")
    rows = sorted((r for r in rows if since <= r["created_at"] < at), key=lambda r: (-r["created_at"], -r["id"]))
    total = len(rows)
    rows = rows[:CAP["site_calls"]]
    ids = [r["id"] for r in rows]
    extra: dict[int, dict] = {}
    if ids:
        marks = ",".join("?" * len(ids))
        for r in cad.store.q(f"SELECT id, remarks FROM incidents WHERE id IN ({marks})", ids):
            extra.setdefault(r["id"], {})["remarks"] = _clip(r["remarks"])
        units: dict[int, list[str]] = {}
        for a in cad.store.q(f"SELECT a.incident_id, u.name FROM assignments a JOIN units u ON u.id = a.unit_id "
                             f"WHERE a.incident_id IN ({marks}) AND NOT (a.cleared_at IS NOT NULL AND {assumed('a')}) "
                             "ORDER BY a.id", ids):
            lst = units.setdefault(a["incident_id"], [])
            if a["name"] not in lst:
                lst.append(a["name"])
        comments: dict[int, list[dict]] = {}
        for e in cad.store.q(f"SELECT incident_id, at, kind, text, operator FROM events WHERE incident_id IN ({marks}) "
                             f"AND kind IN ('note', 'remarks', 'upgrade') ORDER BY at DESC", ids):
            lst = comments.setdefault(e["incident_id"], [])
            if len(lst) < CAP["comments"]:
                lst.append({"at": e["at"], "kind": e["kind"], "text": _clip(e["text"]), "by": e["operator"]})
    items = []
    for r in rows:
        items.append({**{k: r.get(k) for k in ("id", "number", "created_at", "closed_at", "type", "subtype", "disposition",
                                               "status", "address", "lat", "lon")},
                      "units": units.get(r["id"], []), "remarks": extra.get(r["id"], {}).get("remarks", ""),
                      "comments": comments.get(r["id"], [])})
    why = "no address or point to match on" if not basis else f"no calls here in {SITE_YEARS} years"
    return {"basis": basis, "total": total, "capped": total > len(items), **_empty(items, why)}


def site_lines(cad, label: str, lat, lon, at: float, precision: str = "address", n: int = 3) -> list[str]:
    """The site's history as at most n short lines, newest first ("2026-03-04 EMS / fall · transported"), for the local
    model's prompt (sizeup/intel/backing.py): the same calls the More info page lists (_site_calls), only for a site
    (SITE_PRECISIONS), and only the date, type, subtype and disposition (no remarks, comments or units)."""
    if precision not in SITE_PRECISIONS or (not label and lat is None):
        return []
    key = _site(cad, label, lat, lon)
    calls = _site_calls(cad, key, lat, lon, False, label if precision == "landmark" else "", at)["items"]
    out = []
    for c in calls[:n]:
        day = datetime.fromtimestamp(float(c["created_at"]), TZ).strftime("%Y-%m-%d")
        kind = " / ".join(str(x) for x in (c.get("type"), c.get("subtype")) if x)
        out.append(" · ".join(x for x in (f"{day} {kind}".strip(), _clip(c.get("disposition"), 40)) if x))
    return out


def _notes(cad, key: dict, lat, lon, may: str, address: str = "") -> dict:
    pm = getattr(cad, "premise", None)
    if pm is None:
        return _empty([], "no address notes here")
    if not key.get("bldg_key") and lat is None:
        return _empty([], "no address or point to match on")
    notes = pm.for_incident({"id": 0, "type": "", "bldg_key": key.get("bldg_key") or "",
                            "address": address, "lat": lat, "lon": lon}, may)
    return _empty([{k: n.get(k) for k in ("id", "label", "category", "priority", "text", "author_name", "updated_at",
                                          "review_at", "expires_at", "nearby", "at_address")} for n in notes[:CAP["notes"]]],
                  "no address notes here")


def _now(cad, lat, lon, airport: bool, now: float) -> dict:
    incs = cad.store.q(f"SELECT id, number, type, subtype, status, address, lat, lon, created_at FROM incidents "
                       f"WHERE status IN ({','.join('?' * len(OPEN))}) ORDER BY created_at DESC LIMIT 200", OPEN)
    near = []
    for i in incs:
        d = None
        if lat is not None and i["lat"] is not None:
            d = addrkey.meters(float(lat), float(lon), i["lat"], i["lon"])
        if (d is not None and d <= NOW_NEAR_M) or (airport and i["type"] == "AIRPORT"):
            near.append({**i, "m": None if d is None else round(d)})
    near = sorted(near, key=lambda i: (i["m"] is None, i["m"] or 0, -i["created_at"]))[:CAP["now_calls"]]
    if near:
        ids = [i["id"] for i in near]
        units: dict[int, list[dict]] = {}
        for a in cad.store.q(f"SELECT a.incident_id, u.name, u.status, a.dispatched_at, a.enroute_at, a.onscene_at FROM "
                             f"assignments a JOIN units u ON u.id = a.unit_id WHERE a.cleared_at IS NULL AND a.incident_id "
                             f"IN ({','.join('?' * len(ids))}) ORDER BY a.id", ids):
            units.setdefault(a["incident_id"], []).append({k: a[k] for k in ("name", "status", "dispatched_at", "enroute_at",
                                                                             "onscene_at")})
        for i in near:
            i["units"] = units.get(i["id"], [])
    why = "no point to measure from" if lat is None and not airport else f"no open call within {NOW_NEAR_M / 1000:g} km"
    return {"as_of": now, "near_m": NOW_NEAR_M, "calls": _empty(near, why)}


# -- the radio that belongs to a pre-alert (#1462) -------------------------------------------------------------------

# how a pre-alert ended: a fixed code and fixed words (never the operator or a note's free text)
ENDED = {"event": "Now a call", "dismissed": "Dismissed", "expired": "Expired", "landed": "Aircraft landed",
         "canceled": "Alert canceled", "misheard": "Not an alert", "left": "Left the area",
         "cleared": "Emergency cleared",
         "called_off": "Called off", "lost": "Signal lost", "ended": "Ended"}


def alert_aircraft(r: dict, level: dict) -> list[dict]:
    """The aircraft the pre-alert's title is about: the only one, or the one it names (a level's title: by its type). Two
    tower alerts made one may hold several: none rather than another's position."""
    all_ = (r.get("data") or {}).get("aircraft") or []
    if len(all_) < 2:
        return all_
    title, typ = f" {airport_norm(r.get('title'))} ", str(level.get("type") or "")
    named = [x for x in all_ if any(n and f" {n} " in title for n in (airport_norm(x.get("callsign")), airport_norm(x.get("spoken"))))]
    named = named or [x for x in all_ if typ and (typ == x.get("type") or airport_watch.type_fits(typ, x.get("type") or ""))]
    return named if len(named) == 1 else []


def _said_landed(a: dict, said: str) -> bool:
    """60 Control's words that ended it (the note keeps their start: said) tell that its own aircraft is down
    (airport_watch.landed). Read from the transmission itself when the row has it; ours: its types and callsigns."""
    try:
        data = a.get("data") or {}
        data = json.loads(data) if isinstance(data, str) else data
        level = data.get("alert_level") or {}
        full = [t for x in data.get("snippets") or [] if said and (t := " ".join(str(x.get("text") or "").split())).startswith(said)]
        mine = [x for x in alert_aircraft({"title": a.get("title") or "", "data": data}, level)
                if x.get("found") in (None, "pick")]                                  # (never a guess's, #1463)
        ours = [str(v) for x in (level, *mine)
                for v in dict.fromkeys(x.get(k) for k in ("type", "callsign", "spoken")) if str(v or "").strip()]
    except (AttributeError, TypeError, ValueError):       # (a row that can't be read: by the note alone)
        full, ours = [], []
    return airport_watch.landed(full[-1] if full else said, ours)


def ended(a: dict) -> dict | None:
    """{code (a key of ENDED), words, at}: how an airport_alerts row ended, from its status and the note end() / end_id()
    keep, whose own words never get out; None: open. The one reading of it: the page's, the app's and the push's.
    An intel event's row too (it has "pack"; {pack, category, status, note, updated_at}: the engine's own fixed notes,
    never what a person typed)."""
    st = a.get("status")
    if st == "open":
        return None
    if a.get("pack"):
        code = {"dismissed": "dismissed", "expired": "expired"}.get(st, "ended")
        note = str(a.get("note") or "")
        if code == "ended" and a.get("category") == "squawk":     # (intel/airport.py end_words: never "cleared" unsaid)
            code = "lost" if "no longer reported" in note.lower() else \
                "left" if note.lower().startswith("left the area") else \
                "cleared" if note.lower().startswith(("squawk cleared", "emergency cleared")) else "ended"
        elif code == "ended" and note in ("", "possibly cancelled"):   # ("disregard", "unfounded": intel/engine.py)
            code = "called_off"
        return {"code": code, "words": ENDED[code], "at": a.get("updated_at") or a.get("last_at")}
    if st != "ended":                                  # (a dismissal's note is what a person typed)
        code = {"accepted": "event", "dismissed": "dismissed", "expired": "expired"}.get(st, "ended")
    elif str(a.get("note") or "").startswith("60 Control:"):
        said = " ".join(str(a["note"]).removeprefix("60 Control:").split())
        code = "landed" if _said_landed(a, said) else "canceled"
    else:
        note = str(a.get("note") or "").lower()
        code = next((code for start, code in (
            ("re-heard", "misheard"), ("ads-b: landed", "landed"), ("ads-b: left the area", "left"),
            ("ads-b: squawk ended", "cleared"), ("ads-b: emergency ended", "cleared"),
            ("ads-b: no longer reported", "lost")) if note.startswith(start)), "ended")
    return {"code": code, "words": ENDED[code], "at": a.get("outcome_at")}


def _ends(xs: list) -> tuple[list, bool]:
    """(xs, oldest first, as kept: all of them, or the first RADIO_HEAD and the newest, CAP["radio"] in all; was cut)."""
    if len(xs) <= CAP["radio"]:
        return xs, False
    return xs[:RADIO_HEAD] + xs[-(CAP["radio"] - RADIO_HEAD):], True


def _channel_of(cad, snips: list[dict], found: dict) -> dict | None:
    """The channel a pre-alert was heard on: its first matched transmission's on a fire channel (60 Control's: what an
    alert level adds to a tower pre-alert), else its first matched one. {source, label, name, talkgroup}."""
    matched = [s for s in snips if not s.get("context")] or snips
    watch = getattr(cad, "airport_watch", None)
    fire = [s for s in matched if (r := found.get(s.get("id"))) is not None and watch is not None
            and watch.handles_radio(str(r.get("channel") or ""), r.get("talkgroup"))]
    for s in fire or matched:
        r = found.get(s.get("id"))
        if r is not None:
            return {"source": r.get("source") or "", "label": r.get("channel") or "", "name": radionames.short(r),
                    "talkgroup": r.get("talkgroup")}
        if s.get("channel"):
            return {"source": "", "label": s["channel"], "name": s["channel"], "talkgroup": None}
    return None


def _said_move(cad, rows: list[dict], ch: dict, evidence: set) -> dict | None:
    """The first transmission (oldest first) that says to operate on another county talkgroup (opchannel.parse), one of
    the pre-alert's own or one with the airport in it: the channel is countywide, and another call's switch is not
    this one's."""
    op = getattr(cad, "opchan", None)
    names = op.names() if op is not None else {}
    if not names:
        return None
    from sizeup import airport_watch
    from sizeup.cad import airport, opchannel
    for r in rows:
        words = r.get("corr_text") or r.get("text") or ""
        tgs = [t for t in opchannel.parse(words, names) if t != ch.get("talkgroup")]
        if tgs and (r["id"] in evidence or airport_watch.has_context(airport._norm(words))):
            return {"channel": op.name(tgs[0]), "source": sourcekeys.p25(sourcekeys.COUNTY, tgs[0]),
                    "at": float(r["start"]), "how": "said", "talkgroup": tgs[0]}
    return None


def radio_after(cad, a: dict, now: float | None = None) -> dict:
    """The radio that belongs to an airport pre-alert (an airport_alerts row as AirportAlerts.get gives it): what raised
    it and what came after. Pure reading, bounded; the CAD's More info and the app's API both use this shape (the bundle's
    "radio", for an intel pre-alert too: radio_intel).

        items      oldest first (newest last): at most CAP["trigger"] evidence and CAP["radio"] after them.
                   Each: id (the traffic id: its audio is /api/audio/<id>.wav), at (unix s), channel (the radio log's
                   label), channel_name (as shown), words (the transcript as shown), evidence (True: one of the
                   pre-alert's own; False: came after), has_audio, audio_gone (True: the audio is no longer kept),
                   phase ("heard": on the channel it was heard on; "moved": on the channel the dispatcher said to
                   switch to; "event": its event's radio), and a bundle transmission's other fields (radioRow's)
        following  {channel (name as shown), source (its source key, "p25:<system>:<tg>"; "" unknown), since}: the
                   channel followed now; None once nothing more can come
        moved      {channel (name), source (as following's), at, how: "said" | "event"} | None: where it went from the channel it was heard on
        ended      {code, words, at} | None while open. code -> words: ENDED (event, dismissed, expired, landed,
                   canceled, misheard, left, cleared, called_off, lost, ended)
        open       more may still come (read it again)
        capped     some were left out: the ones after it kept are the first RADIO_HEAD and the newest
        empty      why there are no items ("" when there are)

    Which: the channel it was heard on (_channel_of), from when it was raised until RADIO_TAIL_S after it ended (at most
    RADIO_MAX_S) or until it moved (a spoken switch: _said_move; its event's operating channel, or the event's first
    radio on another channel). An event made from it: that event's radio too, as its radio card links it (radio_links:
    unit, address and place mentions, the operating channel; not pages), while the event is open. Another system's rows
    only for a reader who may see them (comms._fetch)."""
    now = cad.clock() if now is None else float(now)
    snips = ((a.get("data") or {}).get("snippets") or [])[-CAP["trigger"]:]
    found = _by_ids(cad, [s["id"] for s in snips if s.get("id")])
    return _follow(cad, float(a["at"]), snips, found, _channel_of(cad, snips, found), ended(a), a.get("incident_id"), now)


def radio_intel(cad, e: dict, now: float | None = None) -> dict:
    """radio_after's shape for an intel pre-alert (an intel_events row: police, EMS, tower ...): evidence = the event's
    transmissions, followed on its source from its first until RADIO_TAIL_S after it was dismissed, expired or ended
    (its time: the row's last change), and its event's radio when it has one (incident_id)."""
    now = cad.clock() if now is None else float(now)
    ids = list(dict.fromkeys(e.get("traffic_ids") or []))
    found = _by_ids(cad, ids)
    ids = sorted(ids, key=lambda t: (t in found, float(found[t]["start"]) if t in found else 0.0))[-CAP["trigger"]:]
    snips = [{"id": t, "at": e["first_at"], "channel": "", "text": ""} for t in ids]
    end = ended({**e, "pack": e.get("pack") or "intel"})
    return _follow(cad, float(e["first_at"]), snips, found, _channel_of(cad, snips, found), end, e.get("incident_id"), now)


def _follow(cad, at: float, snips: list[dict], found: dict, ch: dict | None, end: dict | None, iid,
            now: float) -> dict:
    """radio_after's reading, for either kind: the evidence, its channel, how it ended and its event."""
    evidence = [s["id"] for s in snips if s.get("id")]
    end_at = None if end is None else float(end["at"] or at)
    inc = _incident(cad, iid)
    until = min(now if end_at is None else end_at + RADIO_TAIL_S, at + RADIO_MAX_S)
    capped = capped_heard = False
    moves = []

    def read(where: list, args: list) -> tuple[list[dict], bool]:
        """(Oldest first: all of them, or the first RADIO_HEAD and the newest after them; was cut)."""
        keep = CAP["radio"] + CAP["trigger"]                    # (the pre-alert's own are among them)
        rows = _rows(cad, where, args, keep + 1)                # newest first
        if len(rows) <= keep:
            return list(reversed(rows)), False
        first = _fetch_asc(cad, where, args, RADIO_HEAD + CAP["trigger"])
        have = {r["id"] for r in first}
        return first + [r for r in reversed(rows[:CAP["radio"] - RADIO_HEAD]) if r["id"] not in have], True

    heard: list[dict] = []
    if ch is not None:
        col, val = ("t.source = ?", ch["source"]) if ch["source"] else ("t.channel = ?", ch["label"])
        where, args = [col, "t.start >= ? AND t.start <= ?"], [val, at, until]
        heard, capped_heard = read(where, args)
        # the switch: oldest first over the whole window, not only what is kept
        said = _said_move(cad, _fetch_asc(cad, where, args, RADIO_SCAN) if capped_heard else heard, ch, set(evidence))
        if said:
            moves.append(said)
    event: list[dict] = []
    if inc is not None:
        stop = min(at + RADIO_EVENT_MAX_S, float(inc["closed_at"]) + RADIO_TAIL_S if inc.get("closed_at") else now)
        linked = [r["id"] for r in cad.store.q(
            "SELECT t.id FROM radio_links l JOIN radio_traffic t ON t.id = l.traffic_id WHERE l.incident_id = ? AND "
            "l.why != 'page' AND t.start >= ? AND t.start <= ? ORDER BY t.start LIMIT ?", (inc["id"], at, stop, RADIO_SCAN))]
        event = sorted(_by_ids(cad, _ends(linked)[0]).values(), key=lambda r: r["start"])
        capped = capped or _ends(linked)[1]
        op = getattr(cad, "opchan", None)
        for c in (op.of([inc["id"]])[inc["id"]] if op is not None else [])[:1]:
            moves.append({"channel": c["name"], "source": sourcekeys.p25(sourcekeys.COUNTY, c["tg"]), "at": max(at, float(c["since"])), "how": "event", "talkgroup": c["tg"]})
        if ch is not None:
            paging = set(cad.s.paging)
            other = next((r for r in event if r.get("source") != ch["source"] and r.get("channel") != ch["label"]
                          and r.get("channel") not in paging), None)
            if other is not None:
                moves.append({"channel": radionames.short(other), "source": other.get("source") or "", "at": float(other["start"]), "how": "event",
                              "talkgroup": other.get("talkgroup")})
    moved = min(moves, key=lambda m: m["at"]) if moves else None
    if moved is not None and capped_heard:                      # cut with what came after the move: only up to it
        heard, capped_heard = read(where, [val, at, min(until, moved["at"])])
    capped = capped or capped_heard
    got: dict[str, tuple[dict, str]] = {}
    for r in heard:
        if moved is None or r["start"] <= moved["at"]:
            got[r["id"]] = (r, "heard")
    if moved is not None and moved["how"] == "said":
        there, more = read(["t.talkgroup = ?", "t.system IN ('', ?)", "t.start > ? AND t.start <= ?"],
                           [moved["talkgroup"], sourcekeys.COUNTY, moved["at"], until])
        capped = capped or more
        for r in there:
            got.setdefault(r["id"], (r, "moved"))
    for r in event:
        got.setdefault(r["id"], (r, "event"))
    later = sorted((v for k, v in got.items() if k not in evidence), key=lambda v: (v[0]["start"], v[0]["id"]))
    later, cut = _ends(later)
    capped = capped or cut

    def item(t: dict, r: dict | None, when, phase: str, ev: bool) -> dict:
        label = (r or t).get("channel") or ""
        return {**t, "at": when, "channel": label, "channel_name": radionames.short(r) if r else label,
                "words": t.get("shown") or t.get("text") or "", "evidence": ev, "phase": phase,
                "has_audio": bool(t.get("has_audio")), "audio_gone": not t.get("has_audio")}

    items = []
    for s in snips:
        tid = s.get("id")
        r = found.get(tid)
        t = _tx(cad, r) if r else {"id": tid, "start": s.get("at"), "channel": s.get("channel") or "",
                                   "text": s.get("text") or "", "has_audio": bool(tid) and bool(cad.has_clip(tid))}
        items.append(item(t, r, r["start"] if r else s.get("at"), (got.get(tid) or (None, "heard"))[1], True))
    items += [item(_tx(cad, r), r, r["start"], phase, False) for r, phase in later]
    items.sort(key=lambda t: (t["at"] or 0, t["id"] or ""))
    channel_open = ch is not None and (end_at is None or now <= end_at + RADIO_TAIL_S) and now < at + RADIO_MAX_S
    event_open = inc is not None and inc["status"] in OPEN and now < at + RADIO_EVENT_MAX_S
    is_open = bool(channel_open or event_open)
    following = None
    if is_open and (moved or ch):
        following = {"channel": moved["channel"], "source": moved["source"], "since": moved["at"]} if moved \
            else {"channel": ch["name"], "source": ch["source"], "since": at}
    return {"items": items, "following": following,
            "moved": {k: moved[k] for k in ("channel", "source", "at", "how")} if moved else None, "ended": end,
            "open": is_open, "capped": capped, "empty": "" if items else "no radio: from the aircraft's own data"}


def _radio(cad, a: dict, now: float, read=None) -> dict:
    """radio_after (read: radio_intel), never failing the bundle."""
    try:
        return (read or radio_after)(cad, a, now)
    except Exception as e:  # noqa: BLE001 - the page without it
        cad.log(f"CAD: pre-alert radio: {type(e).__name__}")
        return {"items": [], "following": None, "moved": None, "ended": None, "open": False, "capped": False,
                "empty": "not read"}

# -- the two kinds ------------------------------------------------------------------------------------------------------

def _airport_aircraft(a: dict) -> dict:
    """A pre-alert's aircraft as an airport intel event's (_air): the same card, the same map mark."""
    from sizeup.intel import airrows
    from sizeup.intel.airport import line
    ac = airrows.aircraft_of(a)
    if not ac:
        return {"on": False}
    return {"on": True, "line": line(ac), "hex": ac.get("hex") or "", "fix": ac.get("fix"), "status": "", "why": "",
            "unid": False, "candidates": [], "picked": None, "live": False, "squawk": a.get("kind") == "squawk"}


def _alert_aircraft(cad, a: dict, now: float) -> dict:
    """An alert level's aircraft as it is followed (#1463: sizeup/alert_aircraft.py card); any other pre-alert's, or
    with that not read, as recorded."""
    finder = getattr(cad, "alert_aircraft", None)
    if finder is not None and (a.get("data") or {}).get("alert_level"):
        try:
            return finder.card(a, now)
        except Exception as e:  # noqa: BLE001 - the page with what was recorded
            cad.log(f"CAD: pre-alert aircraft: {type(e).__name__}")
    return _airport_aircraft(a)


def _pushed_at(a: dict) -> float | None:
    """When an airport pre-alert was pushed (airrows.py's rule): the alert level's own time, else when it was raised."""
    d = a.get("data") or {}
    level = (d.get("alert_level") or {}).get("pushed_at")
    if level:
        return float(level)
    if d.get("pushed") is not None or (a.get("source") == "adsb" and d.get("alarm_id") is not None):
        return a["at"]
    return None


def _fallback_point(pts: list[dict]) -> dict:
    """No place in the words: where an airport intel event would put it, the aircraft's position, else the airport."""
    from sizeup.cad.airport import ADDRESS_LL
    from sizeup.intel.airport import AIRCRAFT_RADIUS_M, AIRPORT_LABEL, AIRPORT_RADIUS_M
    from sizeup.intel.model import AIR_AT_AIRCRAFT
    (lat, lon), r, label = ((pts[0]["lat"], pts[0]["lon"]), AIRCRAFT_RADIUS_M, AIR_AT_AIRCRAFT) if pts \
        else (ADDRESS_LL, AIRPORT_RADIUS_M, AIRPORT_LABEL)
    return {"lat": lat, "lon": lon, "radius_m": r, "approx": True, "label": label}


def _twin(cad, a: dict) -> int | None:
    """The intel event of the same thing (intel/airrows.py twins): its votes and notes are the pre-alert's."""
    try:
        from sizeup.intel import airrows
        return next((e for pid, e, own in airrows.twins(cad.store.q, a["at"] - 3600) if pid == a["id"] and own), None)
    except Exception:  # noqa: BLE001 - the bundle never fails on it
        return None


def _airport(cad, pid: int, admin: bool, may: str, now: float, windows: dict) -> tuple[dict, list]:
    try:
        a = cad.airport_alerts.get(int(pid))
    except CadError:
        raise NotFound(f"no airport pre-alert {pid}") from None
    d = a.get("data") or {}
    snips = (d.get("snippets") or [])[-CAP["trigger"]:]
    found = _by_ids(cad, [s["id"] for s in snips if s.get("id")])
    trigger = []
    for s in snips:
        r = found.get(s.get("id"))
        t = _tx(cad, r) if r else {"id": s.get("id"), "start": s.get("at"), "channel": s.get("channel") or "",
                                   "text": s.get("text") or "", "transcript_kept": False,
                                   "has_audio": bool(s.get("id")) and bool(cad.has_clip(s["id"]))}
        if r is None:
            t["kept"] = "the pre-alert's own copy (the radio log no longer has it)"
        t["context"] = bool(s.get("context"))
        t["matched"] = list(s.get("hits") or [])
        trigger.append(t)
    window_s = float(windows.get(a["source"], windows.get("atc", 300.0)))
    evidence = {s["id"] for s in snips if s.get("id")}
    loc = d.get("location") or {}
    placed = loc.get("lat") is not None and loc.get("lon") is not None
    lat, lon = (float(loc["lat"]), float(loc["lon"])) if placed else (None, None)
    # an ATC point is a guess from the words (hundreds of metres to a mile or more): never a building. Site history is
    # the airport's own events; no address key, notes or pre-plan points from the guess (intel's exact-place gate)
    key: dict = {}
    site_lat, site_lon = lat, lon
    pts = [x for x in d.get("aircraft") or [] if x.get("lat") is not None and not x.get("found")]   # (#1463: no guess)
    if not placed and pts:                       # no point from the words: the named aircraft's fix, for "now" only
        site_lat, site_lon = pts[0]["lat"], pts[0]["lon"]
    matched = list(dict.fromkeys(h for s in snips for h in (s.get("hits") or [])))
    point = {"lat": lat, "lon": lon, "radius_m": loc.get("radius_m"), "approx": True} if placed else _fallback_point(pts)
    out = {
        "summary": {"title": a["title"], "detail": a["detail"], "source": a["source"], "source_name": a["source_name"],
                    "category": a["kind"], "categories": d.get("kinds") or [a["kind"]], "channel": a["channel"],
                    "at": a["at"], "updated_at": a["updated_at"], "level": a["level"], "confidence": a["confidence"],
                    "count": a["count"], "drill": bool(d.get("drill")), "alert_level": d.get("alert_level"),
                    "lines": d.get("lines") or []},
        "why": {"rules": [{"id": k} for k in d.get("kinds") or [a["kind"]]], "matched": matched,
                "score": {"confidence": a["confidence"], "level": a["level"], "pushed": d.get("pushed")},
                "phrases_hidden": False,
                "empty": "" if matched or d.get("lines") else "no words matched (an aircraft's own data)"},
        "trigger": _empty(trigger, "no transmissions: from the aircraft's own data"),
        "before_after": _window(cad, list(found.values()), window_s, evidence),
        "radio": _radio(cad, a, now),
        "intel_id": _twin(cad, a),
        "aircraft": _alert_aircraft(cad, a, now),
        "place": {"point": point,
                  "label": loc.get("basis") or point["label"], "basis": loc.get("basis") or "", "phrases": d.get("phrases") or [],
                  "alts": [], "key": key, "nearby": {},
                  "nearby_empty": "an approximate point: nothing looked up near it",
                  "empty": "" if placed else ("not placed: " + (loc.get("basis") or "no location words"))},
        "site_history": {
            "site": "HPN airport", "key": key,
            "calls": _site_calls(cad, key, None, None, True, "", a["at"]),
            "prealerts": _empty([{k: r.get(k) for k in ("id", "at", "title", "status", "source_name", "level")}
                                 for r in cad.airport_alerts._rows("a.at < ? AND a.at >= ? AND a.id != ?",
                                                                   (a["at"], a["at"] - SITE_YEARS * 365 * 86400, a["id"]),
                                                                   CAP["site_prealerts"])],
                                "no earlier airport pre-alerts kept (90 days)"),
            "notes": _empty([], "an approximate point: no address to match notes on"),
        },
        "now": {**_now(cad, site_lat, site_lon, True, now),
                "aircraft": {"items": d.get("aircraft") or [], "as_recorded": True,
                             "empty": "" if d.get("aircraft") else "no aircraft named",
                             "note": "As recorded with the pre-alert: only the aircraft it names, each at its fix time "
                                     "(pos_at); the traffic around it is not kept"}},
        "outcome": {"status": a["status"], "at": a["outcome_at"], "by": a["operator"], "note": a["note"],
                    "acknowledged": d.get("acknowledged"), "incident": _incident(cad, a["incident_id"]),
                    "near_incident": None, "feedback": [], "pushed": _pushed_at(a) is not None,
                    "pushed_at": _pushed_at(a)},
    }
    rev = [a["updated_at"], a["status"], a["outcome_at"], a["incident_id"]]
    return out, rev


def _matched_phrases(rule, text: str) -> list[str]:
    from sizeup.intel import rules as rules_mod
    ws = rules_mod.words(text)
    out = []
    for t, w in rules_mod.readings(text, ws, rule.norm):
        for p in rule.any:
            if p.src not in out and p.found(t, w):
                out.append(p.src)
    return out


def _intel(cad, pid: int, admin: bool, may: str, now: float, windows: dict) -> tuple[dict, list]:
    rows = cad.intel.events.rows("id = ?", (int(pid),), 1) if hasattr(cad.intel.events, "rows") else []
    if not rows:
        raise NotFound(f"no radio pre-alert {pid}")
    e = cad.intel_admin.shown(rows[0])
    # every level for anyone signed in (the Intel page's rows open here: admin, 2026-11-25, "view these intel events
    # even if they do not trigger"); the rule phrases and the hits of rules being tuned stay the admins' (shown_rule)
    raw = rows[0]
    fired = {str(r[0]) for r in e["rules"] or []}
    # the evidence in AIR-TIME order (traffic_ids is the order the transcripts were read in: a late one is last), the
    # newest CAP["trigger"] by air time; one gone from the radio log first, in the order read
    found = _by_ids(cad, list(raw["traffic_ids"]))
    ids = sorted(raw["traffic_ids"], key=lambda t: (t in found, float(found[t]["start"]) if t in found else 0.0))
    ids = list(dict.fromkeys(ids))[-CAP["trigger"]:]
    found = {t: found[t] for t in ids if t in found}
    hits: dict[str, list[dict]] = {}
    for h in (cad.store.q(f"SELECT traffic_id, rule_id, weight FROM intel_hits WHERE traffic_id IN "
                          f"({','.join('?' * len(ids))})", ids) if ids else []):
        hits.setdefault(h["traffic_id"], []).append({"id": h["rule_id"], "weight": h["weight"]})
    pack = cad.intel.pack(e["pack"])
    by_rule = {r.id: r for r in pack.rules} if pack else {}

    def shown_rule(rid: str) -> bool:
        """A hit a non-admin may see: a rule the event fired on, or one that maps or pushes now (never a shadow,
        log or below-threshold rule being tuned, nor an admin's own local.* one)."""
        if admin or rid in fired:
            return True
        r = by_rule.get(rid)
        if r is None or rid.startswith("local.") or not r.enabled:
            return False
        # the rung the engine gives it: the lowest of the pack's, its category's and its own mode
        return lowest(pack.mode, pack.category(r.category).get("mode", "push"), r.mode) in ("map", "push")
    trigger = []
    for tid in ids:
        r = found.get(tid)
        t = _tx(cad, r) if r else {"id": tid, "transcript_kept": False, "has_audio": bool(cad.has_clip(tid)), "text": "",
                                   "kept": "gone from the radio log (or another system's, not this reader's)"}
        t["rules"] = sorted((h for h in hits.get(tid, []) if shown_rule(h["id"])), key=lambda h: -h["weight"])
        if admin and r is not None:
            t["matched"] = list(dict.fromkeys(p for h in t["rules"] if h["id"] in by_rule
                                              for p in _matched_phrases(by_rule[h["id"]],
                                                                        r.get("corr_text") or r.get("text") or "")))
        trigger.append(t)
    if not found and ids:
        why = "its transmissions are gone from the radio log"
    else:
        why = "no transmissions"
    lat, lon = e["lat"], e["lon"]
    placed = lat is not None and lon is not None and e["precision"] != "none"
    # a site (SITE_PRECISIONS): else no address key, notes, pre-plan points or earlier calls
    confirmed = bool(e["confirmed"])
    exact = placed and e["precision"] in SITE_PRECISIONS and (
        confirmed or (float(e["where"] or 0) >= UNCONFIRMED_WHERE and not (e["alts"] or [])))
    unsure = exact and not confirmed
    key = _site(cad, e["place"], lat, lon) if exact else {}
    # the earlier ones at the same place, strictly before this one (intel_events has no index on first_at or the place:
    # a scan of its 90 days, bounded by the LIMIT after the filter)
    modes = "" if admin else " AND mode IN ('map', 'push')"
    prior = cad.store.q("SELECT id, first_at, category, label_full, status, level, lat, lon, mode FROM intel_events WHERE "
                        "first_at < ? AND first_at >= ? AND id != ?" + modes + " AND (label_full = ? COLLATE NOCASE OR "
                        "(lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?)) ORDER BY first_at DESC LIMIT ?",
                        (e["first_at"], e["first_at"] - SITE_YEARS * 365 * 86400, e["id"], e["place"] or "\x00",
                         *addrkey.bbox(lat, lon), CAP["site_prealerts"] * 3)) if exact else []
    prior = [p for p in prior if (e["place"] and (p["label_full"] or "").lower() == e["place"].lower())
             or (p["lat"] is not None and addrkey.meters(lat, lon, p["lat"], p["lon"]) <= addrkey.GROUP_M)]
    # people's votes only: a note's tags are its own (sizeup/intel/notes.py), never counted as votes (#913 review F1)
    feedback = cad.store.q("SELECT verdict, operator, at, corrected_category FROM intel_feedback WHERE event_id = ? "
                           f"AND {VOTE_ROWS} ORDER BY at DESC, id DESC LIMIT ?", (e["id"], CAP["feedback"]))
    note_tags: dict = {}
    for n in cad.store.q("SELECT tags FROM intel_notes WHERE event_id = ?", (e["id"],)):
        try:
            for t in json.loads(n["tags"] or "[]"):
                note_tags[t] = note_tags.get(t, 0) + 1
        except ValueError:
            pass
    votes = [dict(f) if admin else {k: f[k] for k in ("verdict", "at", "corrected_category")} for f in feedback]   # who: admins
    now_hash = cad.intel.ruleset_hash() if hasattr(cad.intel, "ruleset_hash") else ""
    status_by = e.get("dismissed_by") or ""
    out = {
        "summary": {"title": " · ".join(x for x in (e["pack_label"], e["label"], e["town"]) if x), "detail": e["note"],
                    "source": "intel", "source_name": e["pack_label"], "category": e["category"], "categories": [e["category"]],
                    "category_label": e["label"], "pack": e["pack"], "at": e["first_at"], "updated_at": raw["updated_at"],
                    "last_at": e["last_at"], "until": e["until"], "level": e["level"], "what": e["what"],
                    "where": e["where"], "mode": e["mode"], "safety": e["safety"], "count": len(raw["traffic_ids"]),
                    "suggested": e["suggested"],
                    # an airport pack's event (#1070): its aircraft, a line in the summary as an airport pre-alert's
                    "lines": [["Aircraft", e["aircraft_line"]]] if e.get("aircraft_line") else []},
        "why": {"rules": [{"id": r[0], "rev": r[1] if len(r) > 1 else None, "weight": r[2] if len(r) > 2 else None}
                          for r in e["rules"] or []],
                "matched": list(dict.fromkeys(p for t in trigger for p in t.get("matched") or [])),
                "score": {"what": e["what"], "where": e["where"], "level": e["level"], "precision": e["precision"],
                          "confirmed": e["confirmed"]},
                "ruleset_hash": raw.get("ruleset_hash") or "", "phrases_hidden": not admin,
                # the phrases are found again with the rules as they are now: the event may have fired under others
                "matched_from": "current rules",
                "rules_changed": bool(raw.get("ruleset_hash")) and raw.get("ruleset_hash") != now_hash,
                "empty": "" if e["rules"] else "no rules recorded",
                # who said it and who answered (sizeup/intel/engine.py _talkers): Settings > Radios labels
                "talkers": e.get("talkers") or {},
                # the local model's answer when it raised (or noted) the event (sizeup/intel/backing.py)
                "model": _model(cad, e["id"])},
        "trigger": _empty(trigger, why),
        "before_after": _window(cad, list(found.values()), float(windows.get("intel", 600.0)), set(ids)),
        "radio": _radio(cad, raw, now, radio_intel),
        # the other calls on its source in its window (eventlog.siblings, console_calls: More info's ±10 min)
        "siblings": _siblings(cad, raw),
        "place": {"point": ({"lat": lat, "lon": lon, "radius_m": e["radius_m"], "approx": not e["confirmed"],
                             "precision": e["precision"]} if placed else None),
                  "label": e["place"], "town": e["town"], "basis": e["basis"], "phrases": [], "alts": e["alts"] or [],
                  "key": key, "nearby": _nearby(cad, key, lat, lon, may, e["place"]) if exact else {}, "site_unconfirmed": unsure,
                  "corrected": _corrected(cad, e["id"]),
                  "empty": "" if placed else "town only" if e["precision"] == "town" else "location not heard"},
        "site_history": {
            "site": e["place"] if exact else "", "key": key, "unconfirmed": unsure,
            "calls": (_site_calls(cad, key, lat, lon, False, e["place"] if e["precision"] == "landmark" else "", e["first_at"])
                      if exact else _empty([], f"place too coarse or unsure ({e['precision']}) for a site")),
            "prealerts": _empty([dict(p) for p in prior[:CAP["site_prealerts"]]],
                                "no earlier radio pre-alerts there (kept 90 days)" if exact else "no site"),
            "notes": _notes(cad, key, lat, lon, may, e["place"]) if exact else _empty([], "no site"),
        },
        "now": {**_now(cad, lat if placed else None, lon if placed else None, False, now),
                "aircraft": {"items": [], "empty": "not an airport pre-alert"}},
        # an airport pack's event: its aircraft, where it was then, not identified (its candidates to pick), live
        "aircraft": _air(pack, e),
        "outcome": {"status": e["status"], "at": raw["updated_at"] if e["status"] != "open" else None, "by": status_by,
                    "note": e["note"], "acknowledged": None, "incident": _incident(cad, raw.get("incident_id")),
                    "near_incident": _incident(cad, e.get("near_incident")), "fd": e.get("fd_shown") or "",
                    "fd_state": e.get("fd") or "",
                    "handoff": e.get("handoff") or [],     # [from console, to console, to town]: another console took it over
                    "feedback": votes, "pushed": e["pushed_at"] is not None,
                    "pushed_at": e["pushed_at"], "suppressed": e["suppressed"], "delivery": e.get("delivery"),
                    # why it didn't push, as the Intel page says it (sizeup/intel/eventlog.py): {key, label, tip, detail}
                    "held": _held(cad, e["id"]),
                    "note_tags": note_tags},             # {tag: how many of its notes have it}
    }
    rev = [raw["updated_at"], e["status"], len(feedback), feedback[0]["at"] if feedback else 0, raw.get("delivery") or "",
           sorted(note_tags.items())]
    return out, rev


def _air(pack, e: dict) -> dict:
    """An airport pack's event's aircraft for More info (sizeup/intel/airport.py, airtrail.py): {on, line, hex, fix,
    status (probable), unid (not identified on ADS-B), candidates [{hex, callsign, type, phase, rwy, dist, alt, match,
    worked, fix}], picked {by, at, rank}, live (its trail still growing: the page follows it), squawk}. {on: false}
    for any other event."""
    if pack is None or not pack.src.get("airport"):
        return {"on": False}
    from sizeup.intel.airport import unidentified
    ac = e.get("aircraft") or {}
    return {"on": True, "line": e.get("aircraft_line") or "", "hex": ac.get("hex") or "", "fix": ac.get("fix"),
            "status": ac.get("status") or "", "why": ac.get("why") or "", "unid": unidentified(ac) or not ac,
            "candidates": ac.get("candidates") or [], "picked": ac.get("picked"),
            "live": e["status"] == "open" and bool(ac.get("hex")), "squawk": e["category"] == "squawk"}


def _siblings(cad, raw: dict) -> dict:
    """{items: [{id, at, category, label}], calls: [{at, n, consoles}], window_s, empty}: the other events on the
    event's source in its window, and the calls in it that are no event (eventlog.console_calls)."""
    try:
        log = cad.intel_admin.eventlog
        nb = log.neighbours([raw])[raw["id"]]
        items, calls, cut = nb["siblings"], nb["calls"], bool(nb.get("truncated"))
        span = log.span(raw["pack"])
    except Exception:  # noqa: BLE001 - the bundle never fails on its neighbours
        return {"items": [], "calls": [], "window_s": 0, "empty": "not read"}
    return {"items": items, "calls": calls, "window_s": span, "truncated": cut,
            "empty": "" if items or calls else "no other calls in this window"}


def _held(cad, eid) -> dict | None:
    try:
        rows = cad.intel_admin.eventlog.rows_by_id([int(eid)])
    except Exception:  # noqa: BLE001 - the bundle never fails on the label
        return None
    return rows[0]["held"] if rows else None


def _model(cad, eid) -> dict | None:
    b = getattr(cad.intel, "backing", None)
    if b is None:
        return None
    try:
        return b.shown(int(eid))
    except Exception:  # noqa: BLE001 - the bundle never fails on the model's record
        return None


def build(cad, kind: str, pid: int, *, admin: bool = False, may: str = "viewer", now: float | None = None,
          windows: dict | None = None) -> dict:
    """The bundle for one pre-alert (the module doc). admin: rule phrases and every rule's hits; may: the reader's
    standing for address notes and pre-plan points (premise.py / preplan.py visibility)."""
    if kind not in KINDS:
        raise NotFound(f"kind: one of {', '.join(KINDS)}")
    if kind == "intel" and not sourcekeys.may_see_context(cad.comms.context_broadcast):
        # fails closed for every caller (the push, inference): another system's traffic only for a reader who may see it
        raise NotFound(f"no radio pre-alert {pid}")
    now = cad.clock() if now is None else float(now)
    w = {**WINDOW_S, **(windows or {})}
    if kind in ("phone", "radio"):           # the other pre-alerts (#1624): short, signed in as the Intel page
        from sizeup.intel import prerows
        got = sourcekeys.may_see_context(cad.comms.context_broadcast) and prerows.bundle(cad, kind, int(pid))
        if not got:
            raise NotFound(f"no {kind} pre-alert {pid}")
        body, rev = got
    else:
        body, rev = (_airport if kind == "airport" else _intel)(cad, int(pid), admin, may, now, w)
    # the cursor: what is shown, hashed (the time-free parts: the "now" section's as_of is left out), so a poll can
    # tell a change without the whole bundle; a later PR's updates log appends against (kind, id)
    stable = {k: v for k, v in body.items() if k != "now"}
    stable["now"] = {k: v for k, v in body.get("now", {}).items() if k != "as_of"}
    digest = hashlib.sha256(json.dumps([rev, stable], sort_keys=True, default=str).encode()).hexdigest()[:16]
    return {"schema": SCHEMA_VERSION, "event": {"kind": kind, "id": int(pid)}, "url": page_path(kind, pid),
            "generated_at": now, "cursor": digest, **body}
