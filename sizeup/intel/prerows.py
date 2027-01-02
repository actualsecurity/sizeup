"""The other pre-alerts on the Intel page (#1624): "Possible incoming" (the `incoming` table, sizeup/cad/sources.py) and
the phone pre-alerts, rung or raised with the incoming-page button (`prealerts` and `incoming_pages`, sizeup/prealert.py
and sizeup/incoming.py; a ring and a press joined are one row). As airrows.py does for the airport: the rows read in the
shape of intel_events' listing columns, for eventlog.py to list, filter, page and count, and each one's More info
(context_bundle.py, /cad#prealert/phone|radio/<id>). Reads only: nothing here touches who pushes, chimes or shows what.

    id            phone: -(PHONE + prealerts.id); possible incoming: -(RADIO + incoming.id). An airport pre-alert's is
                  minus its own small id: the three never meet
    level         phone and incoming page: push (they alert the phones); possible incoming: map (the CAD's card only)

Commissioning test rings are not listed. Kept as long as their tables keep them: 90 days, as the events."""

from __future__ import annotations

import sqlite3

PHONE = 1_000_000_000_000           # (an airport pre-alert's own id never gets near)
RADIO = 2 * PHONE
PACK, PACK_LABEL = "prealert", "Pre-alert"
BUTTON = "Incoming page"            # prealerts.source of a row the button made and the phone never rang for
# category -> label (the filter's choices, the row's and Search's words)
LABELS = {"possible_incoming": "Possible incoming", "phone_ring": "Phone ringing", "incoming_page": BUTTON}
SOURCES = {"phone": "Station phone", "app": BUTTON}                  # a phone row's source key -> its name

_SAME = {"pack": f"'{PACK}'", "system": "''", "first_at": "a.at", "last_at": "a.at", "what_score": "NULL", "level": "''",
         "rules": "'[]'", "precision": "'none'", "label_full": "''", "town": "''", "confirmed": "0", "suppressed": "''",
         "near_incident": "NULL", "incident_id": "a.incident_id", "lat": "NULL", "lon": "NULL", "radius_m": "0",
         "stated_by": "''", "stated_town": "''", "answered_by": "''", "answered_town": "''", "talker_town": "''",
         "handoff": "''", "aircraft": "''", "concerns": "''", "concerns_why": "''", "decided": "''"}
_STATUS = "CASE a.status WHEN 'matched' THEN 'ended' WHEN 'cancelled' THEN 'dismissed' ELSE a.status END"
# table -> (every column of eventlog.COLS, then held and decided; what is never listed)
TABLES = {
    "prealerts": ({**_SAME,
                   "id": f"-({PHONE} + a.id)",
                   "category": f"CASE WHEN a.source = '{BUTTON}' THEN 'incoming_page' ELSE 'phone_ring' END",
                   "source_key": f"CASE WHEN a.source = '{BUTTON}' THEN 'app' ELSE 'phone' END",
                   "status": _STATUS, "mode": "'push'", "pushed_at": "a.at", "held": "''",
                   "traffic_ids": "'[]'"}, "a.test = 0"),
    "incoming": ({**_SAME,
                  "id": f"-({RADIO} + a.id)",
                  "category": "'possible_incoming'",
                  # the radio log's key for it, so it filters with the events of the same channel
                  "source_key": "COALESCE(NULLIF((SELECT t.source FROM radio_traffic t WHERE t.id = a.ref), ''), "
                                "'fm:' || a.source)",
                  "status": _STATUS, "mode": "'map'", "pushed_at": "NULL", "held": "'card_only'",
                  "traffic_ids": "json_array(a.ref)"}, "1"),
}
# the newest id a page may hold, per table (eventlog.py upto_pre)
UPTO = {"prealerts": "upto_ph", "incoming": "upto_in"}


def rev(store) -> dict | None:
    """What there is to list: {tables: (names), max: {table: newest id}, sig: changes when a row does}. None: nothing
    (or nothing readable): the list as it was without them."""
    try:
        have = {r["name"] for r in store.q("SELECT name FROM sqlite_master WHERE type = 'table' AND name IN "
                                           "('prealerts', 'incoming')")}
        tables, newest, sig = [], {}, []
        for t, (_cols, keep) in TABLES.items():
            if t not in have:
                continue
            r = store.one(f"SELECT TOTAL(1) AS n, MAX(a.id) AS i, TOTAL(a.incident_id) AS e, TOTAL(LENGTH(a.status)) AS s, "
                          f"TOTAL(LENGTH(a.source)) AS c FROM {t} a WHERE {keep}")
            if not r["n"]:
                continue
            tables.append(t)
            newest[t] = r["i"]
            sig.append((t, r["n"], r["i"], r["e"], r["s"], r["c"]))
    except sqlite3.Error:
        return None
    return {"tables": tuple(tables), "max": newest, "sig": tuple(sig)} if tables else None


def selects(cols: str, where: str, tables: tuple, upto: bool = False) -> list[str]:
    """One SELECT <cols, held, decided> FROM <table> a WHERE <where> per table: eventlog's columns, in its order. upto:
    none newer than the page's first answer saw (:upto_ph, :upto_in)."""
    names = [c.strip() for c in cols.split(",")] + ["held", "decided"]
    out = []
    for t in tables:
        expr, keep = TABLES[t]
        newest = f" AND a.id <= :{UPTO[t]}" if upto else ""
        out.append(f"SELECT {', '.join(f'{expr[c]} AS {c}' for c in names)} FROM {t} a WHERE {keep} AND {where}{newest}")
    return out


def split(rid: int) -> tuple[str, int] | None:
    """A listed id -> ("phone" | "radio", the table's own id); None for any other row's."""
    n = -int(rid)
    if n > RADIO:
        return "radio", n - RADIO
    if n > PHONE:
        return "phone", n - PHONE
    return None


# -- a row's own fields, and its page ----------------------------------------------------------------------------------


def _press(store, pid: int) -> dict | None:
    try:
        return store.one("SELECT * FROM incoming_pages WHERE prealert_id = ?", (pid,))
    except sqlite3.OperationalError:           # the button has never been on here
        return None


def _page(cad, r: dict | None) -> dict | None:
    """The button on a pre-alert, as the console's card has it (incoming.py decorate, prealert.py state): {by, at, rang,
    cancelled, type?, said?}."""
    if r is None:
        return None
    by = r["name"].split("@")[0] + (f" ({r['callsign']})" if r["callsign"] else "")
    out = {"by": by, "at": r["paged_at"], "rang": r["ring_at"] is not None, "cancelled": r["cancelled_at"] is not None}
    kind = cad.lists.name("event_types", r["type"]) if r.get("type") else ""
    if kind:
        out["type"] = kind
    if said := ", ".join(x for x in (kind, r.get("note") or "") if x):
        out["said"] = said
    return out


def _title(source: str) -> str:
    """The row's name here. What the console calls it, with a press on it, is static/prealert.js title(): the card's,
    the Intel page's row and the page's own, from `page`."""
    return BUTTON if source == BUTTON else LABELS["phone_ring"]


def pages(cad, ids: list[int]) -> dict[int, dict]:
    """{listed id: page} for the phone rows among these ids (Search's: their title follows the press too)."""
    return {i: _page(cad, _press(cad.store, got[1])) for i in ids if (got := split(i)) and got[0] == "phone"}


def _ended(r: dict) -> dict | None:
    """How it ended, in words; None: still open."""
    st = r["status"]
    if st == "open":
        return None
    by = str(r.get("operator") or "")
    code, words = {"matched": ("event", "Call"), "expired": ("expired", "Expired, no call"),
                   "dismissed": ("dismissed", f"Dismissed by {by}" if by else "Dismissed"),
                   "cancelled": ("cancelled", f"Cancelled by {by}" if by else "Cancelled")}.get(st, ("ended", st))
    note = str(r.get("note") or "") if st in ("dismissed", "expired") else ""
    return {"code": code, "words": words, "at": r.get("outcome_at"), "note": note}


def _read(cad, kind: str, pid: int) -> dict | None:
    table = "prealerts" if kind == "phone" else "incoming"
    try:
        return cad.store.one(f"SELECT a.*, i.number AS incident_number FROM {table} a LEFT JOIN incidents i ON i.id = "
                             "a.incident_id WHERE a.id = ?", (pid,))
    except sqlite3.OperationalError:
        return None


def extra(cad, rid: int) -> dict | None:
    """A listed row's own fields: kind, pid, label, pack_label, ended, event {id, number} | None, page (phone)."""
    got = split(rid)
    r = _read(cad, *got) if got else None
    if r is None:
        return None
    kind, pid = got
    page = _page(cad, _press(cad.store, pid)) if kind == "phone" else None
    label = _title(r["source"]) if kind == "phone" else LABELS["possible_incoming"]
    return {"kind": kind, "pid": pid, "intel_id": None, "label": label, "pack_label": PACK_LABEL,
            "n": 1 if kind == "radio" else 0, "ended": _ended(r), "page": page,
            "event": {"id": r["incident_id"], "number": r["incident_number"] or f"#{r['incident_id']}"}
            if r["incident_id"] else None}


def bundle(cad, kind: str, pid: int) -> tuple[dict, list] | None:
    """(its More info, what its cursor moves with); None: no such pre-alert."""
    from sizeup import context_bundle as cb
    r = _read(cad, kind, pid)
    if r is None:
        return None
    ended = _ended(r)
    out = {
        "open": r["status"] == "open",
        "outcome": {"status": r["status"], "at": r.get("outcome_at"), "words": ended["words"] if ended else "Open",
                    "note": ended["note"] if ended else "", "incident": cb._incident(cad, r["incident_id"])},
    }
    if kind == "radio":
        tx = cb._by_ids(cad, [r["ref"]]).get(r["ref"])
        if tx is not None:
            item = cb._tx(cad, tx)
        else:
            item = {"id": r["ref"], "start": r["at"], "channel": r["source"], "text": r["text"], "transcript_kept": False,
                    "has_audio": bool(cad.has_clip(r["ref"])), "kept": "the notice's own copy (not in the radio log)"}
        out["summary"] = {"title": LABELS["possible_incoming"], "source_name": r["source"], "at": r["at"]}
        out["trigger"] = {"items": [item], "empty": ""}
    else:
        press = _press(cad.store, pid)
        page = _page(cad, press)
        rang = (press["ring_at"] is not None) if press else r["source"] != BUTTON
        out["summary"] = {"title": "Test ring" if r["test"] else _title(r["source"]),
                          "source_name": r["source"], "at": r["at"]}
        out["phone"] = {
            "test": bool(r["test"]),
            "rang_at": (press["ring_at"] if press else r["at"]) if rang else None,
            "late": r["received_at"] if r["note"] == "received late" else None,
            "message": r["message"] if rang else "",
            "page": {**page, "cancelled_at": press["cancelled_at"]} if page else None,
        }
    return out, [r["status"], r.get("outcome_at"), r["incident_id"]]
