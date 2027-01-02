"""Airport pre-alerts on the Intel page (#1462): the rows of airport_alerts (sizeup/cad/airport_alerts.py: HPN ATC,
ADS-B, 60 Control's alert levels) read in the shape of intel_events' listing columns, so eventlog.py lists, filters,
pages, counts and maps both as one table. Reads only: nothing here touches how a pre-alert is raised, pushed or ended.

    id            minus the pre-alert's id (intel events are positive: one id space on the page)
    category      the airport pack's (60 Control's levels: "alert_level")
    level         push (pushed, or an ADS-B emergency whose alarm pushed) | map (on the CAD's card only)
    place         the words' point, else the aircraft's position, else the airport (as an airport intel event's)
    aircraft      its first aircraft, in intel/airport.py's SHOWN fields (and "fix": where it was)

One thing in both tables is one row: an intel event of the airport pack sharing a matched transmission (a squawk: the
aircraft, within TWIN_S) may be a pre-alert's "twin": at most one per pre-alert, and no event twice; every other event
is a row of its own. The pre-alert's row shows, with the twin's votes and notes; only when the pre-alert never pushed
and the twin did does the intel row show instead. A row is left out only while the one standing for it is in the same
filtered list (eventlog.py)."""

from __future__ import annotations

import json

from sizeup.cad.airport import ADDRESS_LL
from sizeup.intel.airport import AIRCRAFT_RADIUS_M, AIRPORT_LABEL, AIRPORT_RADIUS_M, SHOWN
from sizeup.intel.model import AIR_AT_AIRCRAFT

TWIN_S = 30 * 60.0          # a twin's first word at most this far from the pre-alert's
CATEGORY = "alert_level"    # 60 Control's alert levels (no category of the pack's)

_J = "json_extract(a.data, '$.{}')".format
_PUSHED = (f"({_J('pushed')} IS NOT NULL OR {_J('alert_level.pushed_at')} IS NOT NULL OR "
           f"(a.source = 'adsb' AND {_J('alarm_id')} IS NOT NULL))")
_WORDS = f"{_J('location.lat')} IS NOT NULL"
_ACFT = f"{_J('aircraft[0].lat')} IS NOT NULL"
_SNIP = "(SELECT t.source FROM radio_traffic t WHERE t.id = json_extract(a.data, '$.snippets[0].id'))"

# every column of eventlog.COLS, then held and decided (HELD_SQL's and DECIDED_SQL's twins)
EXPR = {
    "id": "-a.id",
    "pack": "'airport'",
    "category": (f"CASE WHEN {_J('alert_level')} IS NOT NULL THEN '{CATEGORY}' "
                 "WHEN a.source = 'adsb' THEN CASE a.kind WHEN 'squawk' THEN 'squawk' ELSE 'emergency' END "
                 "WHEN a.kind IN ('fire_off', 'fire_acft', 'fire_field') THEN 'fire' "
                 "WHEN a.kind = 'abnormal' THEN 'emergency' ELSE a.kind END"),
    "source_key": (f"CASE WHEN a.source = 'adsb' THEN 'adsb' ELSE COALESCE({_SNIP}, "
                   "CASE a.source WHEN 'atc' THEN 'air:' ELSE 'fm:' END || a.channel) END"),
    "system": "''",
    "first_at": "a.at",
    "last_at": "a.updated_at",
    "status": "CASE a.status WHEN 'accepted' THEN 'ended' ELSE a.status END",
    "what_score": "a.confidence",
    "level": "CASE WHEN a.confidence >= 0.8 THEN 'high' WHEN a.confidence >= 0.6 THEN 'medium' ELSE 'low' END",
    "rules": "'[]'",
    "precision": "'landmark'",
    "label_full": (f"CASE WHEN {_WORDS} THEN COALESCE({_J('location.basis')}, '') WHEN {_ACFT} THEN "
                   f"'{AIR_AT_AIRCRAFT}' ELSE '{AIRPORT_LABEL}' END"),
    "town": "''",
    "confirmed": "0",
    "mode": f"CASE WHEN {_PUSHED} THEN 'push' ELSE 'map' END",
    "pushed_at": f"CASE WHEN {_PUSHED} THEN COALESCE({_J('alert_level.pushed_at')}, a.at) END",
    "suppressed": "''",
    "near_incident": "NULL",
    "incident_id": "a.incident_id",
    "traffic_ids": ("(SELECT json_group_array(json_extract(j.value, '$.id')) FROM json_each(a.data, '$.snippets') j)"),
    "lat": f"CASE WHEN {_WORDS} THEN {_J('location.lat')} WHEN {_ACFT} THEN {_J('aircraft[0].lat')} ELSE {ADDRESS_LL[0]!r} END",
    "lon": f"CASE WHEN {_WORDS} THEN {_J('location.lon')} WHEN {_ACFT} THEN {_J('aircraft[0].lon')} ELSE {ADDRESS_LL[1]!r} END",
    "radius_m": (f"CASE WHEN {_WORDS} THEN COALESCE({_J('location.radius_m')}, 0) WHEN {_ACFT} THEN {AIRCRAFT_RADIUS_M!r} "
                 f"ELSE {AIRPORT_RADIUS_M!r} END"),
    "stated_by": "''", "stated_town": "''", "answered_by": "''", "answered_town": "''", "talker_town": "''",
    "handoff": "''",
    "concerns": "''",
    "concerns_why": "''",
    "aircraft": f"COALESCE({_J('aircraft[0]')}, '')",
    "held": f"CASE WHEN {_PUSHED} THEN '' ELSE 'card_only' END",
    "decided": "CASE a.source WHEN 'adsb' THEN '' ELSE 'rules' END",
}


def select(cols: str, where: str) -> str:
    """SELECT <cols, held, decided> FROM airport_alerts a WHERE <where>: eventlog's columns, in its order."""
    names = [c.strip() for c in cols.split(",")] + ["held", "decided"]
    return (f"SELECT {', '.join(f'{EXPR[c]} AS {c}' for c in names)} FROM airport_alerts a WHERE json_valid(a.data) "
            f"AND {where}")


def aircraft_of(a: dict) -> dict:
    """A pre-alert's aircraft in an airport intel event's fields (SHOWN, "fix" where it was); {} for none."""
    x = next((x for x in (a.get("data") or {}).get("aircraft") or [] if x), None)
    if not x:
        return {}
    out = {k: v for k, v in x.items() if k in SHOWN and v is not None}
    if x.get("found"):                      # (#1463: found for a 60 Control alert: its line says "Probable aircraft")
        out["found"] = x["found"]
    if x.get("lat") is not None and "fix" not in out:
        out["fix"] = {k: v for k, v in (("lat", x.get("lat")), ("lon", x.get("lon")), ("alt", x.get("alt")),
                                        ("gs", x.get("gs")), ("trk", x.get("trk")), ("at", x.get("pos_at"))) if v is not None}
    return out


def twins(q, floor: float) -> list[tuple[int, int, bool]]:
    """[(pre-alert id, intel event id, the pre-alert's row is the one shown)] for pre-alerts raised since floor, one to
    one: each pre-alert's twin is a pushed event before an unpushed one, then the nearest in time. q: the store's read.
    CROSS JOIN: the pre-alerts first (a few), each one's events by intel_events_first. INDEXED BY: left to choose,
    SQLite indexes the events by pack afresh at every read (#1517), holding the store's lock."""
    join = (f"FROM airport_alerts a CROSS JOIN intel_events e INDEXED BY intel_events_first ON e.first_at BETWEEN "
            f"a.at - {TWIN_S!r} AND a.updated_at + {TWIN_S!r} AND e.pack = 'airport' "
            "WHERE a.at >= :floor AND json_valid(a.data) AND ")
    cols = (f"SELECT a.id AS a, e.id AS e, ({_PUSHED} OR {_J('alert_level')} IS NOT NULL OR e.pushed_at IS NULL) AS own, "
            "e.pushed_at IS NULL AS quiet, ABS(e.first_at - a.at) AS gap ")
    rows = q(cols + join + "EXISTS (SELECT 1 FROM json_each(a.data, '$.snippets') s, json_each(e.traffic_ids) t WHERE "
             "t.value = json_extract(s.value, '$.id') AND NOT COALESCE(json_extract(s.value, '$.context'), 0)) "
             "UNION " + cols + join + "a.source = 'adsb' AND e.category = 'squawk' AND json_valid(e.aircraft) AND "
             f"json_extract(e.aircraft, '$.hex') = {_J('aircraft[0].hex')}", {"floor": floor})
    out, alerts, events = [], set(), set()
    for r in sorted(rows, key=lambda r: (r["a"], r["quiet"], r["gap"], r["e"])):
        if r["a"] not in alerts and r["e"] not in events:
            alerts.add(r["a"])
            events.add(r["e"])
            out.append((r["a"], r["e"], bool(r["own"])))
    return out


def rows(q, ids: list[int]) -> dict[int, dict]:
    """{pre-alert id: the row (data parsed)} for the listed ones, with its event's number."""
    if not ids:
        return {}
    out = {}
    for r in q("SELECT a.*, i.number AS incident_number FROM airport_alerts a LEFT JOIN incidents i ON i.id = "
               "a.incident_id WHERE a.id IN (SELECT value FROM json_each(:ids))", {"ids": json.dumps(ids)}):
        r = dict(r)
        try:
            r["data"] = json.loads(r["data"] or "{}")
        except ValueError:
            r["data"] = {}
        out[r["id"]] = r
    return out
