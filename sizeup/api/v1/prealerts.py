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

Reads only. The rows are read again when the CAD or intel wrote something, through an index, and a row is made (its JSON
read, its rev hashed) only when it changed itself. A detail is shared by everyone who may see it."""
from __future__ import annotations

import json
import re
import threading
from types import SimpleNamespace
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
COARSE_DECIMALS, COARSE_M = 3, 150.0   # an unconfirmed intel place: its point to about 100 m, its circle at least this wide
AIRPORT, INTEL = "aircraft", "radio"          # the id's first part, as the push's
ID = re.compile(rf"({AIRPORT}|{INTEL}):([0-9]{{1,12}})")
SQUAWK_ID = re.compile(rf"{AIRPORT}:squawk-([0-9]{{1,12}})")       # an ADS-B emergency's push: its alarm's id
LIVE_EVENT = ("queued", "pending", "active")
# the facts of an airport pre-alert the app shows, by the console's own label (sizeup/airport_watch.py,
# sizeup/cad/airport_alerts.py). A label not listed is not sent (Operator, Source, Event ...)
FACTS = ("Alert", "Status", "Emergency", "Heard", "ADS-B", "Track", "Where", "Altitude", "Position", "Phase")
# how one ended: a fixed code and fixed words. The words are the console's (context_bundle.ENDED, #1462; those here stand
# in for a hub without it: to be dropped once that is on main)
ENDS = {"event": "Now a call", "dismissed": "Dismissed", "expired": "Expired",
        "cleared": "Emergency cleared", "lost": "Signal lost", "ended": "Ended",
        "called_off": "Called off", **getattr(context_bundle, "ENDED", {})}
STATUS_ENDS = {"accepted": "event", "dismissed": "dismissed", "expired": "expired"}


# -- how it ended: a code and fixed words ----------------------------------------------------------------------------

def airport_end(status: str, note: str) -> str:
    """The ENDS code of an airport pre-alert: context_bundle.ended's (#1462), the one reading of its note. Without that,
    what the status alone says."""
    said = getattr(context_bundle, "ended", None)
    got = said({"status": status, "note": note, "outcome_at": None}) if said is not None else None
    return got["code"] if got else STATUS_ENDS.get(status, "ended")


def intel_end(status: str, note: str) -> str:
    if status in STATUS_ENDS:
        return STATUS_ENDS[status]
    if note in ("", "possibly cancelled"):               # (a disregard, "unfounded": sizeup/intel/engine.py)
        return "called_off"
    if note.startswith(("Squawk cleared", "Emergency cleared")):
        return "cleared"
    return "lost" if "no longer reported" in note else "ended"


# -- the rows ---------------------------------------------------------------------------------------------------------

def _join(*parts) -> str:
    """The parts that say something, each once."""
    return " · ".join(dict.fromkeys(p for p in (str(x or "").strip() for x in parts) if p))


def _plane(ac: dict) -> str:
    """'N100EX (C172)': never where it is, which would change the row every few seconds."""
    who, kind = ac.get("callsign") or ac.get("spoken") or "", ac.get("type") or ac.get("model") or ""
    return f"{who} ({kind})" if who and kind else str(who or kind)


def _json(raw, empty):
    try:
        got = json.loads(raw or "")
    except ValueError:
        return empty
    return got if isinstance(got, type(empty)) else empty


def _row(key: str, source: str, kind: str, source_name: str, title: str, about: str, at, status: str, ended_at,
         code: str, call, more: dict) -> dict:
    ended = {} if status == "open" else {"ended_at": ended_at, "end_code": code, "end_text": ENDS[code]}
    return with_rev({"id": key, "source": source, "kind": kind, "source_name": source_name, "title": scrub(title),
                     "about": scrub(about), "at": at, "status": status, "incident_id": sid(call), **ended, **more})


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


def airport_row(r: dict, d: dict, status: str, ended_at, call) -> dict:
    """r: AirportAlerts.recent's; d: its data; call: _call's."""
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
            **({"alarm_id": sid(d["alarm_id"])} if d.get("alarm_id") is not None else {})}
    return _row(f"{AIRPORT}:{r['id']}", "airport", r["kind"], r["source_name"], title, about, r["at"],
                status, ended_at, airport_end(status, r["note"]), call, more)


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
                _join(intel_where(r) or "Location not heard", _plane(_json(r["aircraft"], {}))), r["first_at"], status, ended_at,
                intel_end(status, r["note"]), call, {"near_incident_id": sid(near)} if near and near != call else {})


# -- the detail ---------------------------------------------------------------------------------------------------------

def _aircraft(ac: dict) -> dict:
    """An aircraft in words, as last known. No position: `aircraft`, an object with one and its time, may come later."""
    alt, dist, match = ac.get("alt"), ac.get("dist"), ac.get("match")
    out = {"callsign": str(ac.get("callsign") or ac.get("spoken") or ""), "type": str(ac.get("type") or ac.get("model") or "")}
    if isinstance(dist, (int, float)):
        out["distance"] = f"{dist} NM from HPN"
    if alt == "ground" or isinstance(alt, (int, float)):
        out["altitude"] = "On the ground" if alt == "ground" else f"{int(alt):,} ft"
    if ac.get("picked"):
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
    return {**{k: v for k, v in row.items() if k != "rev"}, "facts": facts, "place": _place(b, where, coarse),
            "aircraft_words": [w for w in (_aircraft(x) for x in planes) if w["callsign"] or w["type"]],
            "transmissions": said, **_followed(b, row, said, heard)}


class Prealerts:
    """One per Reads."""

    def __init__(self, cad, clock, log):
        self._cad, self.clock, self.log = cad, clock, log
        self._made: dict[str, tuple] = {}                 # id -> (what it was made from, its row)
        self._details: dict[str, tuple] = {}              # id -> (when, the counters, the body)
        self._mu = threading.Lock()                       # one build of the rows at a time
        self._building = threading.Lock()                 # ... and one of a detail

    # -- who ------------------------------------------------------------------------------------------------------------

    def allowed(self, standing: dict | None) -> bool:
        """May this person see radio intel: the rule of the app's `radio` alerts (PushService._radio_ok)."""
        if not standing:
            return False
        kept = (self._cad.settings.section("notify") or {}).get("devices") or {}
        return rbac.reaches(standing["may"], push_service.RADIO_ROLES[push_service.policy(kept)["radio"]["min_role"]])

    # -- the rows ---------------------------------------------------------------------------------------------------------

    def _events(self):
        """The intel store, None where there is none in the database (a replay's)."""
        events = getattr(getattr(self._cad, "intel", None), "events", None)
        return events if hasattr(events, "told") else None

    def rev(self) -> tuple:
        """Moves when a row may have changed."""
        return self._cad.store.state_rev, getattr(self._events(), "list_rev", 0)

    def _calls(self, rows: list[dict], *names: str) -> dict:
        return self._cad.airport_alerts.calls(sorted({r[n] for r in rows for n in names if r[n]}))

    def _airport(self, rows: list[dict], now: float) -> list[tuple[dict, float | None]]:
        alerts, out, todo = self._cad.airport_alerts, [], []
        for r in rows:
            quiet = r["updated_at"] + alerts.expire_s       # nobody answered by then (AirportAlerts.tick, which a GET never runs)
            status, ended_at = r["status"], r["outcome_at"]
            if status == "expired":
                ended_at = min(quiet, ended_at or quiet)    # (the same before and after a tick writes it down)
            key = f"{AIRPORT}:{r['id']}"
            hit = self._made.get(key)
            if hit is None or hit[0][0] != r:
                todo.append(r["id"])
            out.append([key, r, status, ended_at, quiet])
        data, calls = alerts.details(todo), self._calls(rows, "incident_id")
        rows_out = []
        for key, r, status, ended_at, quiet in out:
            hit = self._made.get(key)
            level = hit[2] if r["id"] not in data and hit else bool((data.get(r["id"]) or {}).get("alert_level"))
            stays = level and r["event"] in LIVE_EVENT      # (an alert level stays while its event is open)
            if status == "open" and quiet <= now and not stays:
                status, ended_at = "expired", quiet
            made_of = (r, status, call := _call(r["incident_id"], status, calls))
            if hit is None or hit[0] != made_of:
                d = data.get(r["id"]) or alerts.details([r["id"]]).get(r["id"]) or {}
                hit = self._made[key] = (made_of, airport_row(r, d, status, ended_at, call), level)
            rows_out.append((hit[1], quiet if status == "open" and not stays else None))
        return rows_out

    def _intel(self, rows: list[dict], now: float) -> list[tuple[dict, float | None]]:
        out, calls = [], self._calls(rows, "incident_id", "near_incident")
        for r in rows:
            status = "expired" if r["status"] == "open" and r["until"] <= now else r["status"]
            ended_at = min(r["updated_at"], r["until"]) if status != "expired" else r["until"]
            name, what = intel_words(self._cad.intel.pack(r["pack"]), r)
            call = _call(r["incident_id"], status, calls)
            near = _near(r["near_incident"], status, calls) if r["fd"] != "cleared" else None     # (cleared before it: not it)
            key, made_of = f"{INTEL}:{r['id']}", (r, status, name, what, call, near)
            hit = self._made.get(key)
            if hit is None or hit[0] != made_of:
                hit = self._made[key] = (made_of, intel_row(r, name, what, status, ended_at, call, near))
            out.append((hit[1], r["until"] if status == "open" else None))
        return out

    def build(self) -> tuple[list[dict], float | None]:
        """(every row, intel included: rows_for filters; when the next open one runs out), the newest first."""
        with self._mu:
            now = self.clock()
            events = self._events()
            got = self._airport(self._cad.airport_alerts.recent(now - RECENT_S, LIST_MAX), now)
            if events is not None:
                got += self._intel(events.told(now - RECENT_S, LIST_MAX), now)
            keep = {row["id"] for row, _ in got}
            for key in [k for k in self._made if k not in keep]:
                del self._made[key]
        rows = sorted((row for row, _ in got if row["status"] == "open" or row["ended_at"] >= now - RECENT_S),
                      key=lambda x: (x["status"] == "open", x["at"], x["id"]), reverse=True)
        return rows, min((t for _, t in got if t is not None), default=None)

    def rows_for(self, rows: list[dict], standing) -> list[dict]:
        """This person's rows: the open ones first, LIST_MAX at most."""
        if any(r["source"] == "intel" for r in rows) and not self.allowed(standing()):
            rows = [r for r in rows if r["source"] != "intel"]
        return rows[:LIST_MAX]

    # -- one ----------------------------------------------------------------------------------------------------------------

    def one(self, raw_id: str, standing, listed) -> dict | None:
        """The detail with its rev; None: no such pre-alert, or not this person's. An ADS-B emergency's push names its
        alarm: that id is answered too, with the pre-alert it is, while that one is in listed(), every row as kept."""
        raw_id = unquote(raw_id)
        if (alarm := SQUAWK_ID.fullmatch(raw_id)) is not None:
            raw_id = next((r["id"] for r in listed() if r.get("alarm_id") == alarm[1]), "")
        m = ID.fullmatch(raw_id)
        if m is None or (m[1] == INTEL and not self.allowed(standing())):
            return None
        key = m[0] if m[2] == str(int(m[2])) else ""
        if not key:
            return None
        with self._building:
            now, rev = self.clock(), (self._cad.store.rev, self.rev())
            hit = self._details.get(key)
            if hit is not None and 0 <= now - hit[0] < (DETAIL_AGE_S if hit[1] == rev else DETAIL_FLOOR_S):
                return hit[2]
            body = self._read(m[1], int(m[2]), now)
            self._details.pop(key, None)
            if body is not None:
                self._details[key] = (now, rev, body)
                while len(self._details) > DETAILS_KEPT:
                    del self._details[next(iter(self._details))]
            return body

    def _read(self, kind: str, n: int, now: float) -> dict | None:
        with self._mu:
            if kind == AIRPORT:
                got = self._airport(self._cad.airport_alerts.recent(0.0, 1, pid=n), now)
            else:
                events = self._events()
                raw = events.told(0.0, 1, eid=n) if events is not None else []
                got = self._intel(raw, now)
        if not got:
            return None
        with sourcekeys.request_context(True):       # (a signed-in person, as the console's gate asks; who may: one())
            try:
                b = context_bundle.build(self._cad, "airport" if kind == AIRPORT else "intel", n)
            except context_bundle.NotFound:
                return None
            planes = (b["now"]["aircraft"]["items"] if kind == AIRPORT else [p for p in [_json(raw[0]["aircraft"], {})] if p])
            return with_rev(detail(got[0][0], b, planes, audio.Heard(self._cad),
                                   *((intel_where(raw[0]), not raw[0]["confirmed"]) if kind == INTEL else ())))
