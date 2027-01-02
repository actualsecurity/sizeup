"""The app's pre-alerts (#1461, docs/mobile-api.md section 4.5): the ones open or lately ended, a row each in the
snapshot, and GET /api/v1/prealerts/{id}, one with what the console's More info shows. Airport pre-alerts (60 Control's
alert levels, HPN ATC, ADS-B: airport_alerts) and radio intel (intel_events) are one kind of thing here: the same row
and the same detail, `source` says which.

The id is the push's (sizeup/push/sources.py): aircraft:<id> an airport one, radio:<id> an intel one.

Who sees which (allowed): airport for everyone who may read calls; intel for whom the app's `radio` alerts are allowed
now (Settings, notify > devices > radio > min_role: admins unless changed), the same for the row, the detail and the
change log's entry; to anyone else it does not exist (404). An intel event nobody was told of (log, shadow, held) is
not here at all.

The detail is made field by field from context_bundle.build, asked for as a viewer: its rules, votes, notes, site
history, comments, people and other calls are never read out of it, so what the bundle gains later is not sent until it
is mapped here. Not sent: who dismissed or accepted it, any reason or note as typed, a radio ID, an aircraft's operator.

One event kept in both tables is one thing: the console's rule (sizeup/intel/airrows.py twins) says which of the two is
shown, and the other's id opens it. A person who may not see intel always has the airport one.

Reads only. One row that can't be read is left out and logged, never the list. The rows are read again when the CAD or intel wrote something, through an index, and a row is made (its JSON
read, its rev hashed) only when it changed itself. A detail is shared by everyone who may see it."""
from __future__ import annotations

import json
import re
import threading
from types import SimpleNamespace
from typing import NamedTuple
from urllib.parse import unquote

from sizeup import context_bundle, radionames, rbac, sourcekeys
from sizeup.push import service as push_service

from . import audio
from .serialize import radio_row, scrub, sid, with_rev

RECENT_S = 24 * 3600.0             # an ended one is listed this long: as the calls closed in the last day are
LIST_MAX = 50                      # rows of each source read, and rows a person is sent (the open ones first)
LIST_AGE_S = 5.0                   # the list is made again this often at least while asked for (one runs out by time)
DETAIL_FLOOR_S = 1.0               # a detail is served this long without a look, however much is written
DETAIL_AGE_S = 5.0                 # ... and at most this long when nothing was (a clip's arrival is no write)
DETAILS_KEPT = 8
SKIPPED_MAX = 200                  # rows that can't be read, remembered so that each is logged once
TWINS_BEFORE_S = 3600.0            # twins are matched from this long before the oldest listed (as context_bundle's)
COARSE_DECIMALS, COARSE_M = 3, 150.0   # an unconfirmed intel place: its point to about 100 m, its circle at least this wide
AIRPORT, INTEL = "aircraft", "radio"          # the id's first part, as the push's
ID = re.compile(rf"({AIRPORT}|{INTEL}):([0-9]{{1,12}})")
SQUAWK_ID = re.compile(rf"{AIRPORT}:squawk-([0-9]{{1,12}})")       # an ADS-B emergency's push: its alarm's id
LIVE_EVENT = ("queued", "pending", "active")
# the facts of an airport pre-alert the app shows, by the console's own label (sizeup/airport_watch.py,
# sizeup/cad/airport_alerts.py). A label not listed is not sent (Operator, Source ...; Event: the row's `dispatched`)
FACTS = ("Alert", "Status", "Emergency", "Heard", "ADS-B", "Track", "Where", "Altitude", "Position", "Phase")


# -- the rows ---------------------------------------------------------------------------------------------------------

def _join(*parts) -> str:
    """The parts that say something, each once."""
    return " · ".join(dict.fromkeys(p for p in (str(x or "").strip() for x in parts) if p))


def _plane(ac: dict) -> str:
    """'N100EX (C172)', 'Probable N100EX (C172)' for one nobody named: never where it is, which would change the row every
    few seconds."""
    who, kind = ac.get("callsign") or ac.get("spoken") or "", ac.get("type") or ac.get("model") or ""
    said = f"{who} ({kind})" if who and kind else str(who or kind)
    return f"Probable {said}" if said and ac.get("status") == "probable" and not ac.get("picked") else said


def _json(raw, empty):
    try:
        got = json.loads(raw or "")
    except ValueError:
        return empty
    return got if isinstance(got, type(empty)) else empty


def _row(key: str, source: str, kind: str, source_name: str, title: str, about: str, r: dict, at, status: str, ended_at,
         call, more: dict) -> dict:
    """r: the stored row. How it ended is context_bundle.ended's (#1462): a fixed code and fixed words. The note it reads,
    a transmission's or a person's words, goes nowhere."""
    end = context_bundle.ended({**r, "status": status})
    ended = {"ended_at": ended_at, "end_code": end["code"], "end_text": end["words"]} if end else {}
    return with_rev({"id": key, "source": source, "kind": kind, "source_name": source_name, "title": scrub(title),
                     "about": scrub(about), "at": float(at), "status": status, "incident_id": sid(call), **ended, **more})


def _call(iid, status: str, calls: dict) -> int | None:
    """The call made from a pre-alert, as it is now (AirportAlerts.calls). It has taken the pre-alert over for good, closed
    or not ("above the calls until a call comes in"), unless it was dismissed: never a real call, it takes no open
    pre-alert off the top."""
    now, was = calls.get(iid) or (iid, "dismissed")
    return now if status != "open" or was != "dismissed" else None


def _near(iid, status: str, calls: dict) -> int | None:
    """The call of ours near one: while the pre-alert is open only one still going."""
    now, was = calls.get(iid) or (iid, "")
    return now if status != "open" or was in LIVE_EVENT else None


def _named(d: dict) -> list[list[str]]:
    """What an airport pre-alert's aircraft are called, each by its callsign and type; the declared type when none is. Not
    one that is only probable and that nobody picked: a guess rules no call out."""
    planes = [[str(x[k]) for k in ("callsign", "spoken", "type", "model") if x.get(k)]
              for x in d.get("aircraft") or [] if isinstance(x, dict)
              and (x.get("status") != "probable" or x.get("picked") or x.get("found") == "pick")]
    said = (d.get("alert_level") or {}).get("type")
    return [p for p in planes if p] or ([[str(said)]] if said else [])


def airport_row(r: dict, d: dict, status: str, ended_at, call, near=None, sent: bool | None = None) -> dict:
    """r: AirportAlerts.recent's; d: its data; call: _call's; near: AirportAlerts.near_call's; sent: is anybody (None: not
    known, or it is over)."""
    from sizeup.airport_watch import level_title
    level = d.get("alert_level") or {}
    title, planes = r["title"], [x for x in d.get("aircraft") or [] if isinstance(x, dict)]
    where = (d.get("location") or {}).get("basis") or ""
    if level.get("level"):                                    # "HPN Alert 1 · standby" and what it is about, apart
        full, title = level_title(level), level_title({"level": level["level"]})
        about = _join(full[len(title):].strip(" ·"), *(_plane(x) for x in planes[:1]))
    else:
        about = _join(*(p for p in (*(_plane(x) for x in planes[:1]), where) if p and p not in title))
    more = {**({"drill": True} if d.get("drill") else {}),
            **({"alarm_id": sid(d["alarm_id"])} if d.get("alarm_id") is not None else {}),
            **({"near_incident_id": sid(near)} if near else {}), **({"dispatched": sent} if sent is not None else {})}
    return _row(f"{AIRPORT}:{r['id']}", "airport", r["kind"], r["source_name"], title, about, {**r, "data": d}, r["at"],
                status, ended_at, call, more)


def intel_words(pack, r: dict) -> tuple[str, str]:
    """(the pack's name, the category's), as its push says them."""
    from sizeup.intel.push import category_label
    name = pack.label if pack else r["pack"]
    return name, category_label((pack.category(r["category"]) if pack else None) or {}, name, r["category"])


def intel_where(r: dict) -> str:
    """The place as the push words it: the exact address only once confirmed. "": none was heard."""
    from sizeup.intel.push import where_text
    return where_text(SimpleNamespace(**{**r, "confirmed": bool(r["confirmed"])})) if r["precision"] != "none" else ""


def intel_row(r: dict, name: str, what: str, status: str, ended_at, call, near) -> dict:
    """r: SqlEvents.told's. The pack's and the category's names, the town, the place. call: the one made from it; near: ours
    at its place, which takes nothing over (_call's, _near's)."""
    return _row(f"{INTEL}:{r['id']}", "intel", r["category"], name, _join(name, what, r["town"]),
                _join(intel_where(r) or "Location not heard", _plane(_json(r["aircraft"], {}))), r, r["first_at"], status, ended_at,
                call, {"near_incident_id": sid(near)} if near and near != call else {})


# -- the detail ---------------------------------------------------------------------------------------------------------

def _aircraft(ac: dict) -> dict:
    """An aircraft in words, as last known. No position: `aircraft`, an object with one and its time, may come later."""
    alt, dist, match = ac.get("alt"), ac.get("dist"), ac.get("match")
    out = {"callsign": str(ac.get("callsign") or ac.get("spoken") or ""), "type": str(ac.get("type") or ac.get("model") or "")}
    if isinstance(dist, (int, float)):
        out["distance"] = f"{dist} NM from HPN"
    if alt == "ground" or isinstance(alt, (int, float)):
        out["altitude"] = "On the ground" if alt == "ground" else f"{int(alt):,} ft"
    if ac.get("picked") or ac.get("found") == "pick":          # an intel one; an airport one (alert_aircraft.py)
        out["match"] = "Picked by a person"
    elif ac.get("status") == "probable":
        out["match"] = "Probable: no callsign heard"
    elif not ac.get("hex"):
        out["match"] = "Heard, not on ADS-B"
    elif isinstance(match, (int, float)):
        out["match"] = f"ADS-B match {round(match * 100)}%"
    if isinstance(ac.get("pos_at"), (int, float)):
        out["as_of"] = ac["pos_at"]
    return out


def _radio(b: dict) -> list[dict]:
    """The radio that belongs to it, oldest first: the bundle's `radio` (#1462: what raised it, the radio after it on its
    channel and on the one it moved to), and without one, what raised it and what the bundle has after that on the same
    channels. {t: the transmission, at, name, words, evidence, phase}."""
    kept = (b.get("radio") or {}).get("items")
    if kept:
        return [{"t": t, "at": t.get("at"), "name": t.get("channel_name") or t.get("channel"), "words": t.get("words"),
                 "evidence": bool(t.get("evidence")), "phase": str(t.get("phase") or "heard")} for t in kept if t.get("id")]
    own = {t["id"]: t for t in b["trigger"]["items"] if t.get("id")}
    first = min((t["start"] for t in own.values() if t.get("start")), default=0.0)
    after = [t for t in b["before_after"]["items"] if t["id"] not in own and (t.get("start") or 0.0) >= first]
    return [{"t": t, "at": t.get("start"), "name": radionames.short(t) if t.get("source") else t.get("channel"),
             "words": t.get("shown") or t.get("text"), "evidence": t["id"] in own, "phase": "heard"}
            for t in sorted((*own.values(), *after), key=lambda t: (t.get("start") or 0.0, t["id"]))]


def _transmission(x: dict, heard) -> dict:
    """A radio row (serialize.radio_row, its fields only) with what it is to the pre-alert. One gone from the radio log
    has its words and no audio: the clips route serves the log's rows only."""
    t = x["t"]
    clip = bool(t.get("has_audio") and t.get("transcript_kept"))
    row = radio_row({"id": t["id"], "start": x["at"], "channel": x["name"], "text": x["words"], "talker": t.get("talker"),
                     "rig": t.get("rig"), "radio_id": t.get("radio_id"), "emergency": t.get("emergency"),
                     **audio.row_audio(t, heard, lambda _: clip)})
    return {**row, "evidence": x["evidence"], "phase": x["phase"]}


def _followed(b: dict, row: dict, said: list[dict], heard) -> dict:
    """{following, moved, radio_open, radio_capped}, each only when there is something to say. `channel_key` is what a live
    listen is opened with: the bundle's source key, left out when not known or not this reader's to hear."""
    r = b.get("radio") or {}
    if not r.get("items"):
        last = next((t for t in reversed(said) if t["evidence"]), None)
        now = {"channel": last["channel"], "source": last["channel_key"], "since": row["at"]} if last else None
        is_open = row["status"] == "open"
        r = {"following": now if is_open else None, "open": is_open}
    out: dict = {"radio_open": bool(r.get("open"))}
    if r.get("capped"):
        out["radio_capped"] = True
    for name, keys in (("following", ("channel", "since")), ("moved", ("channel", "at", "how"))):
        if x := r.get(name):
            source = x.get("source")
            out[name] = {**{k: x[k] for k in keys}, **({"channel_key": source} if source and heard.may(source) else {})}
    return out


def _place(b: dict, where: str, coarse: bool) -> dict | None:
    """where: intel's place as its row and its push say it, never the bundle's exact address before it is confirmed.
    coarse: an unconfirmed one, whose point says no more than those words."""
    p = b["place"]
    point, label = p.get("point") or {}, where or p.get("label")
    if not point and not label:
        return None
    if coarse and point:
        point = {"lat": round(point["lat"], COARSE_DECIMALS), "lon": round(point["lon"], COARSE_DECIMALS),
                 "radius_m": max(COARSE_M, point.get("radius_m") or 0.0), "approx": True}
    return {"label": scrub(label), "town": p.get("town") or "", "lat": point.get("lat"), "lon": point.get("lon"),
            "radius_m": point.get("radius_m"), "approximate": bool(point.get("approx", True))}


def detail(row: dict, b: dict, planes: list[dict], heard, where: str = "", coarse: bool = False) -> dict:
    """The bundle's parts the app shows, each named here (no rev yet: the row's is left out). How it ended is the row's:
    the bundle's words for it are the same."""
    said = [_transmission(x, heard) for x in _radio(b) if x["words"] or x["t"].get("transcript_kept")]
    facts = [{"label": k, "text": scrub(v)} for k, v in (x for x in b["summary"].get("lines") or [] if len(x) == 2)
             if k in FACTS]
    if b["outcome"].get("fd"):
        facts.append({"label": "Fire department", "text": scrub(b["outcome"]["fd"])})
    # how sure the alert itself is, as ntfy says it: airport_alerts.conf_text's level and percent, intel's level alone
    sure, level = b["summary"].get("confidence"), b["summary"].get("level")
    more = {**({"confidence": str(level)} if level else {}),
            **({"confidence_percent": round(float(sure) * 100)} if level and sure is not None else {})}
    return {**{k: v for k, v in row.items() if k != "rev"}, **more, "facts": facts, "place": _place(b, where, coarse),
            "aircraft_words": [w for w in (_aircraft(x) for x in planes) if w["callsign"] or w["type"]],
            "transmissions": said, **_followed(b, row, said, heard)}


class Listed(NamedTuple):
    """Every row, the open ones first, and the twins: {the id of a row not shown: the one shown for it}. An intel row not
    shown is left out here; an airport one only for a person who has the intel row instead (rows_for)."""
    rows: list
    covers: dict


class Prealerts:
    """One per Reads."""

    def __init__(self, cad, clock, log):
        self._cad, self.clock, self.log = cad, clock, log
        self._made: dict[str, tuple] = {}                 # id -> (what it was made from, its row)
        self._details: dict[str, tuple] = {}              # id -> (when, the counters, the body)
        self._twin_memo: tuple | None = None              # (what it was read from, airrows.twins)
        self._skipped: set = set()                        # the rows that can't be read, each logged once
        self._mu = threading.Lock()                       # one build of the rows at a time
        self._building = threading.Lock()                 # ... and one of a detail

    # -- who ------------------------------------------------------------------------------------------------------------

    def allowed(self, standing: dict | None) -> bool:
        """May this person see radio intel: the rule of the app's `radio` alerts (PushService._radio_ok)."""
        if not standing:
            return False
        kept = (self._cad.settings.section("notify") or {}).get("devices") or {}
        return rbac.reaches(standing["may"], push_service.RADIO_ROLES[push_service.policy(kept)["radio"]["min_role"]])

    def access(self) -> list:
        """What allowed() goes by, for everybody: it differs when somebody may see intel who might not, or no more."""
        kept = (self._cad.settings.section("notify") or {}).get("devices") or {}
        people = self._cad.store.q("SELECT email, role, active FROM operators ORDER BY email")
        return [push_service.policy(kept)["radio"]["min_role"], [[p["email"], p["role"], p["active"]] for p in people]]

    # -- the rows ---------------------------------------------------------------------------------------------------------

    def _events(self):
        """The intel store, None where there is none in the database (a replay's)."""
        events = getattr(getattr(self._cad, "intel", None), "events", None)
        return events if hasattr(events, "told") else None

    def rev(self) -> tuple:
        """Moves when a row may have changed."""
        return self._cad.store.state_rev, getattr(self._events(), "list_rev", 0)

    def _calls(self, rows: list[dict], *names: str) -> dict:
        return self._cad.airport_alerts.calls(sorted({r[n] for r in rows for n in names if isinstance(r[n], int) and r[n]}))

    def _each(self, kind: str, rows: list[dict], make) -> list:
        """make(row) of each; one that can't be read is left out and logged once."""
        out = []
        for r in rows:
            try:
                out.append(make(r))
            except Exception as e:  # noqa: BLE001 - this one's fault, never the list's
                said = (kind, r.get("id"), type(e).__name__)
                if said not in self._skipped:
                    if len(self._skipped) >= SKIPPED_MAX:
                        self._skipped.clear()
                    self._skipped.add(said)
                    self.log(f"api v1: pre-alert {kind}:{r.get('id')} left out: {type(e).__name__}")
        return out

    def _airport(self, rows: list[dict], now: float) -> list[tuple[dict, float | None]]:
        alerts, made = self._cad.airport_alerts, self._made
        key = lambda r: f"{AIRPORT}:{r['id']}"  # noqa: E731
        data = alerts.details([r["id"] for r in rows if (hit := made.get(key(r))) is None or hit[0][0] != r])
        calls = self._calls(rows, "incident_id")
        try:
            there = alerts.airport_calls(now) if rows else []
            sure = self._cad.sources.seen_until(now) if any(r["status"] == "open" for r in rows) else None
        except Exception as e:  # noqa: BLE001 - not known: nothing is said of it
            there, sure = [], None
            self.log(f"api v1: pre-alerts: airport calls not read: {type(e).__name__}")

        def make(r: dict) -> tuple[dict, float | None]:
            hit, status, ended_at = made.get(key(r)), r["status"], r["outcome_at"]
            quiet = r["updated_at"] + alerts.expire_s       # nobody answered by then (AirportAlerts.tick, which a GET never runs)
            level = bool(data[r["id"]].get("alert_level")) if r["id"] in data else bool(hit and hit[2])
            held = level and r["event"] is not None         # (an alert level stays while its event is open: tick ends it)
            if status == "open" and quiet <= now and not held:
                status, ended_at = "expired", quiet
            elif status == "expired" and not held:
                ended_at = min(quiet, ended_at or quiet)    # (the same before and after a tick writes it down)
            planes = _named(data[r["id"]]) if r["id"] in data else hit[3] if hit else []
            call, near, sent = _call(r["incident_id"], status, calls), None, None
            if there and call is None:
                near = alerts.near_call(r["at"], r["updated_at"], planes, there)
            if status == "open":           # (false is only said when it is known: else a phone says nothing of it)
                if call and calls[r["incident_id"]][1] == "active":
                    sent = True
                elif sure is not None and alerts.nobody_sent(r["at"], call, there):
                    sent = False
            made_of = (r, status, call, near, sent)
            if hit is None or hit[0] != made_of:
                d = data[r["id"]] if r["id"] in data else alerts.details([r["id"]]).get(r["id"], {})
                hit = made[key(r)] = (made_of, airport_row(r, d, status, ended_at, call, near, sent), level, planes)
            ends = [t for t in (quiet if status == "open" and not held else None, sure if sent is False else None) if t]
            return hit[1], min(ends, default=None)
        return self._each(AIRPORT, rows, make)

    def _intel(self, rows: list[dict], now: float) -> list[tuple[dict, float | None]]:
        calls = self._calls(rows, "incident_id", "near_incident")

        def make(r: dict) -> tuple[dict, float | None]:
            status = "expired" if r["status"] == "open" and r["until"] <= now else r["status"]
            ended_at = min(r["updated_at"], r["until"]) if status != "expired" else r["until"]
            name, what = intel_words(self._cad.intel.pack(r["pack"]), r)
            call = _call(r["incident_id"], status, calls)
            near = _near(r["near_incident"], status, calls) if r["fd"] != "cleared" else None     # (cleared before it: not it)
            key, made_of = f"{INTEL}:{r['id']}", (r, status, name, what, call, near)
            hit = self._made.get(key)
            if hit is None or hit[0] != made_of:
                hit = self._made[key] = (made_of, intel_row(r, name, what, status, ended_at, call, near))
            return hit[1], r["until"] if status == "open" else None
        return self._each(INTEL, rows, make)

    def _twins(self, airport: list[dict], intel: list[dict]) -> list[tuple[int, int, bool]]:
        """airrows.twins for these rows, read again only when one of them changed. None while no airport event is in
        both lists, and none when it can't be read: two rows, never too few."""
        if not airport or not any(r["pack"] == "airport" for r in intel):
            return []
        key = (getattr(self._events(), "list_rev", 0), tuple((r["id"], r["updated_at"], r["size"]) for r in airport))
        if self._twin_memo is None or self._twin_memo[0] != key:
            from sizeup.intel import airrows
            try:
                got = airrows.twins(self._cad.store.q, min(r["at"] for r in airport) - TWINS_BEFORE_S)
            except Exception as e:  # noqa: BLE001
                self.log(f"api v1: pre-alerts: twins not read: {type(e).__name__}")
                got = []
            self._twin_memo = (key, got)
        return self._twin_memo[1]

    def build(self) -> tuple[Listed, float | None]:
        """(the rows, the newest first, and their twins; when the next open one runs out)."""
        with self._mu:
            now = self.clock()
            events = self._events()
            airport, intel = self._cad.airport_alerts.recent(now - RECENT_S, LIST_MAX), []
            got = self._airport(airport, now)
            if events is not None:
                intel = events.told(now - RECENT_S, LIST_MAX)
                got += self._intel(intel, now)
            keep = {row["id"] for row, _ in got}
            for key in [k for k in self._made if k not in keep]:
                del self._made[key]
            twins = self._twins(airport, intel)
        rows = [row for row, _ in got if row["status"] == "open" or (row["ended_at"] or 0.0) >= now - RECENT_S]
        there, covers = {row["id"] for row in rows}, {}
        for a, e, own in twins:                       # (hidden only behind one that is there, as on the console's page)
            a, e = f"{AIRPORT}:{a}", f"{INTEL}:{e}"
            if a in there and e in there:
                covers.update({e: a} if own else {a: e})
        rows = sorted((r for r in rows if r["source"] == "airport" or r["id"] not in covers),
                      key=lambda x: (x["status"] == "open", x["at"], x["id"]), reverse=True)
        return Listed(rows, covers), min((t for _, t in got if t is not None), default=None)

    def rows_for(self, listed: Listed, standing) -> list[dict]:
        """This person's rows: the open ones first, LIST_MAX at most."""
        rows = listed.rows
        if any(r["source"] == "intel" for r in rows):
            if self.allowed(standing()):
                rows = [r for r in rows if r["id"] not in listed.covers]
            else:
                rows = [r for r in rows if r["source"] != "intel"]
        return rows[:LIST_MAX]

    # -- one ----------------------------------------------------------------------------------------------------------------

    def resolve(self, raw_id: str, standing, listed) -> "re.Match | None":
        """The id asked for as ID matches it (the pre-alert shown for it), None: no such one for this person. An ADS-B
        emergency's id names its alarm: answered with its pre-alert while that is listed."""
        raw_id = unquote(raw_id)
        try:
            kept = listed()
        except Exception as e:  # noqa: BLE001 - this one can still be read
            self.log(f"api v1: pre-alerts: {type(e).__name__}")
            kept = Listed([], {})
        if (alarm := SQUAWK_ID.fullmatch(raw_id)) is not None:
            raw_id = next((r["id"] for r in kept.rows if r.get("alarm_id") == alarm[1]), "")
        m = ID.fullmatch(raw_id)
        if m is None or m[2] != str(int(m[2])) or (m[1] == INTEL and not self.allowed(standing())):
            return None
        if (shown := kept.covers.get(m[0])) is not None and (m[1] == INTEL or self.allowed(standing())):
            m = ID.fullmatch(shown)
        return m

    def one(self, raw_id: str, standing, listed) -> dict | None:
        """The detail with its rev; None: no such pre-alert, or not this person's. listed(): the list as kept. While they
        are in it, two other ids are answered with the pre-alert they are: an ADS-B emergency's push, which names its
        alarm, and one that is not shown because its twin is."""
        if (m := self.resolve(raw_id, standing, listed)) is None:
            return None
        key, kind, n = m[0], m[1], int(m[2])
        with self._building:
            now, rev = self.clock(), (self._cad.store.rev, self.rev())
            raw, got = self._stored(kind, n, now)
            if not got:
                self._details.pop(key, None)
                return None
            row, hit = got[0][0], self._details.get(key)
            # (kept, but never past a change of its row: one just dismissed is not said to be open)
            if (hit is not None and hit[3] == row["rev"]
                    and 0 <= now - hit[0] < (DETAIL_AGE_S if hit[1] == rev else DETAIL_FLOOR_S)):
                return hit[2]
            body = self._read(kind, n, raw, row)
            self._details.pop(key, None)
            if body is not None:
                self._details[key] = (now, rev, body, row["rev"])
                while len(self._details) > DETAILS_KEPT:
                    del self._details[next(iter(self._details))]
            return body

    def _stored(self, kind: str, n: int, now: float) -> tuple[list[dict], list]:
        """(the stored row, its row as listed), each in a list, empty when there is none."""
        with self._mu:
            if kind == AIRPORT:
                raw = self._cad.airport_alerts.recent(0.0, 1, pid=n)
                return raw, self._airport(raw, now)
            events = self._events()
            raw = events.told(0.0, 1, eid=n) if events is not None else []
            return raw, self._intel(raw, now)

    def _read(self, kind: str, n: int, raw: list[dict], row: dict) -> dict | None:
        with sourcekeys.request_context(True):       # (a signed-in person, as the console's gate asks; who may: one())
            try:
                b = context_bundle.build(self._cad, "airport" if kind == AIRPORT else "intel", n)
            except context_bundle.NotFound:
                return None
            planes = (b["now"]["aircraft"]["items"] if kind == AIRPORT else [p for p in [_json(raw[0]["aircraft"], {})] if p])
            return with_rev(detail(row, b, planes, audio.Heard(self._cad),
                                   *((intel_where(raw[0]), not raw[0]["confirmed"]) if kind == INTEL else ())))
