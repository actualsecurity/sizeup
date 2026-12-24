"""What is alert-worthy now, read from the CAD's own tables. The ONE place a phone's text is made.

A push may carry the call's type and address, unit ids for an emergency and the channel. Never comments, remarks or
notes, a caller, patient details, anyone's name, or what was heard on the radio: no column that holds those is put in a
title or a body here. An address is only one that parsed (sizeup/cad/sources.py alert_location), never free text.

Each reader returns Alerts for rows of the last LOOK_S, so a later change or ending of the same row is seen. An Alert's
`ended` says its title and body are now the closing words."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from types import SimpleNamespace

from sizeup import addrunit
from sizeup.cad.sources import alert_location

LOOK_S = 4 * 3600                       # how long after a call its changes and ending still reach phones
# kind -> seconds after which a new alert is stale: not sent, and APNs drops it
TTL = {"dispatch": 600, "prealert": 300, "emergency": 900, "aircraft": 900, "radio": 600}
CALL_SOURCES = ("CAD feed", "60 Control page")
UNIT_PART = re.compile(r"(Apt|Unit|Ste|Rm|Fl|Bldg) [A-Za-z0-9-]{1,6}|#[A-Za-z0-9-]{1,6}")
TITLE_MAX, BODY_MAX = 120, 200
NO_ADDRESS = "Location not confirmed"


@dataclass(frozen=True)
class Alert:
    id: str                             # "<kind>:<row>": also the APNs collapse id
    kind: str
    title: str
    body: str
    at: float
    ended: bool = False
    incident: str = ""
    drill: bool = False

    @property
    def expires(self) -> float:
        return self.at + TTL[self.kind]


def _line(s, limit: int) -> str:
    """One line of printable text."""
    return " ".join("".join(c if c.isprintable() else " " for c in str(s or "")).split())[:limit]


def address_of(inc: dict) -> str:
    """The incident's address as a phone may carry it, "" when nothing parsed."""
    text = str(inc.get("address_alert") or "")
    if not text:
        text = alert_location(str(inc.get("address") or "")) or alert_location(str(inc.get("geo_label") or ""))
        unit = str(inc.get("unit") or "").strip()
        if text and UNIT_PART.fullmatch(unit):
            text = addrunit.shown(text, unit)
    return _line(text, BODY_MAX)


def _type_of(cad, inc: dict) -> str:
    parts: list[str] = []
    for table, code in (("event_types", inc.get("type")), ("event_subtypes", inc.get("subtype"))):
        name = _line(cad.lists.name(table, code), 60) if code else ""
        if name and name.casefold() not in (p.casefold() for p in parts):
            parts.append(name)
    return " · ".join(parts) or "New call"


def dispatches(cad, now: float) -> list[Alert]:
    rows = cad.store.q(
        "SELECT id, type, subtype, address, address_alert, geo_label, unit, emergency, source, status, created_at, "
        "EXISTS (SELECT 1 FROM events e WHERE e.incident_id = i.id AND e.kind = 'feed' "
        "AND e.text LIKE '%first seen % after its dispatch') AS old "
        "FROM incidents i WHERE created_at >= ?", (now - LOOK_S,))
    out = []
    for r in rows:
        if not (r["source"] in CALL_SOURCES or r["emergency"]) or r["old"]:
            continue
        where = address_of(r)
        if r["source"] == "60 Control page" and not r["geo_label"]:
            where = f"{where} (unconfirmed)" if where else NO_ADDRESS
        title, ended = _type_of(cad, r), r["status"] in ("closed", "dismissed")
        if ended:
            word = "Call closed" if r["status"] == "closed" else "Cancelled"
            title, where = word, " · ".join(x for x in (title, where) if x)
        out.append(Alert(f"dispatch:{r['id']}", "dispatch", title, where or NO_ADDRESS, float(r["created_at"]),
                         ended, str(r["id"])))
    return out


PRE_ENDED = {"matched": "The call is in", "dismissed": "Dismissed: not a call", "expired": "No call came"}


def prealerts(cad, now: float) -> list[Alert]:
    if not cad.store.one("SELECT 1 AS x FROM sqlite_master WHERE name = 'prealerts'"):
        return []
    rows = cad.store.q("SELECT id, at, status, incident_id FROM prealerts WHERE at >= ? AND test = 0", (now - LOOK_S,))
    out = []
    for r in rows:
        ended = r["status"] != "open"
        out.append(Alert(f"prealert:{r['id']}", "prealert",
                         PRE_ENDED.get(r["status"], "Dismissed: not a call") if ended else "Possible call",
                         "Station phone ringing", float(r["at"]), ended, str(r["incident_id"] or "")))
    return out


def _units(cad, a: dict) -> str:
    """The alarm's units, only ones on the CAD's units list (never a radio's alias as a person typed it)."""
    codes = [c.strip() for c in str(a.get("rig") or "").split(",")] + [str(a.get("unit") or "").strip()]
    out = [c for c in dict.fromkeys(codes) if c and cad.store.one("SELECT 1 AS x FROM units WHERE name = ?", (c,))]
    return ", ".join(out[:4])


def alarms(cad, now: float) -> list[Alert]:
    """Our maydays and emergency buttons (level "alarm"), and aircraft emergency squawks."""
    rows = cad.store.q(
        "SELECT a.id, a.at, a.created_at, a.late, a.level, a.emergency, a.keywords, a.channel, a.rig, a.unit, a.drill, "
        "a.source, a.subject, a.ack_at, a.ack_by, a.clear_at, a.incident_id, i.address, i.address_alert, i.geo_label, "
        "i.unit AS place_unit FROM alarms a LEFT JOIN incidents i ON i.id = a.incident_id WHERE a.created_at >= ?",
        (now - LOOK_S,))
    out = []
    for r in rows:
        at = float(r["at"] if r["late"] else r["created_at"])
        if r["source"] == "adsb":
            ended = bool(r["ack_at"]) and str(r["ack_by"]).startswith("ADS-B")
            out.append(Alert(f"aircraft:squawk-{r['id']}", "aircraft",
                             "Aircraft emergency ended" if ended else "Aircraft emergency near HPN",
                             _line(str(r["subject"]).capitalize(), BODY_MAX) or "See the app", at, ended,
                             drill=bool(r["drill"])))
            continue
        if r["level"] != "alarm":
            continue
        words = [str(k) for k in json.loads(r["keywords"] or "[]")]
        mayday = any(w.replace(" ", "").startswith("mayday") for w in words)
        what = " · ".join(x for x in ("MAYDAY" if mayday else "", "Emergency button" if r["emergency"] else "") if x)
        what = what or _line(words[0] if words else "Emergency", 40).capitalize()
        units = _units(cad, r)
        on = f"on {_line(r['channel'], 30)}" if r["channel"] else ""
        place = address_of({"address": r["address"], "address_alert": r["address_alert"], "geo_label": r["geo_label"],
                            "unit": r["place_unit"]}) if r["incident_id"] else ""
        body = " · ".join(x for x in (" ".join(x for x in (units, on) if x), place) if x) or "See the app"
        ended = bool(r["clear_at"])
        if ended:
            what = f"All clear: {what}"
        elif r["ack_at"]:
            what = f"Acknowledged: {what}"
        if r["drill"]:
            what = f"DRILL: {what}"
        out.append(Alert(f"emergency:{r['id']}", "emergency", _line(what, TITLE_MAX), _line(body, BODY_MAX), at, ended,
                         str(r["incident_id"] or ""), bool(r["drill"])))
    return out


def airport(cad, now: float) -> list[Alert]:
    """The airport pre-alerts the alerts topic was sent (data "pushed"): their title only, never what was said."""
    if not cad.store.one("SELECT 1 AS x FROM sqlite_master WHERE name = 'airport_alerts'"):
        return []
    rows = cad.store.q("SELECT id, at, title, status, data FROM airport_alerts WHERE at >= ?", (now - LOOK_S,))
    out = []
    for r in rows:
        data = json.loads(r["data"] or "{}")
        if "pushed" not in data or data.get("alarm_id") is not None:       # (an alarm's own alert covers it)
            continue
        ended = r["status"] != "open"
        title = _line(r["title"], TITLE_MAX)
        out.append(Alert(f"aircraft:{r['id']}", "aircraft", f"Ended: {title}" if ended else title,
                         "Airport pre-alert · not dispatched", float(r["at"]), ended, drill=bool(data.get("drill"))))
    return out


def radio(cad, now: float) -> list[Alert]:
    """The radio pre-alerts the intel topic was sent (pushed_at): the pack's and category's labels, the town and the
    place. Never the transcript, a talker or who it was heard from."""
    intel = getattr(cad, "intel", None)
    if intel is None or not cad.store.one("SELECT 1 AS x FROM sqlite_master WHERE name = 'intel_events'"):
        return []
    from sizeup.intel.push import category_label, where_text
    rows = cad.store.q("SELECT id, pack, category, precision, label_full, town, basis, confirmed, pushed_at "
                       "FROM intel_events WHERE pushed_at >= ?", (now - TTL["radio"],))
    out = []
    for r in rows:
        pack = intel.pack(r["pack"])
        label = pack.label if pack else ""
        cat = category_label((pack.category(r["category"]) if pack else None) or {}, label, r["category"])
        title = " · ".join(x for x in (label, cat, r["town"]) if x)
        ev = SimpleNamespace(**{**r, "confirmed": bool(r["confirmed"])})
        where = where_text(ev) if r["precision"] != "none" else ""
        out.append(Alert(f"radio:{r['id']}", "radio", _line(title, TITLE_MAX),
                         _line(where, BODY_MAX) or "Location not heard", float(r["pushed_at"])))
    return out


READERS = (dispatches, prealerts, alarms, airport, radio)


def current(cad, now: float) -> tuple[list[Alert], list[str]]:
    """Every reader's alerts, and the ones that failed (by name and error class): one never stops another."""
    out: list[Alert] = []
    failed = []
    for read in READERS:
        try:
            out += read(cad, now)
        except Exception as e:  # noqa: BLE001
            failed.append(f"{read.__name__}: {type(e).__name__}")
    return out, failed
