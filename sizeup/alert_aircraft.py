"""The aircraft of an alert level declared on 60 Control, found on ADS-B (#1463), so the CAD rings it, follows it and
puts its distance, altitude and speed on the card, as for the tower's pre-alerts. A wrong aircraft is worse than none.

    heard(t, row)   every fire-radio transcript, after airport_watch.heard_radio (row: what that made of it)
    tick(planes)    every new Aircraft layer picture
    pick(id, body)  a person's choice, or "not this one"

Which transmissions count: the ones heard_radio ties to the alert, and within SEARCH_S of the last of those, ones with a
full tail or callsign, or naming the airport (never a bare type word). "identified": an exact tail or callsign only; one
off or the end of a tail: "probable", in the air and only when there is none. Else the only arriving aircraft of the type
heard, else the only one on the runway and at the distance on final both said ("probable"). Two that fit, or one of them
gone since: never a guess: data.candidates, for a person. A person's pick stands until a person changes it; one rejected is
not taken again. The search stops on a cancel, "landed", a dismissal or the event closing.

A found one is followed while the pre-alert or its event is open (AirportAlerts.levels) until it is down (landed: on the
ground near HPN and slow, or there DOWN_S) or gone (not heard for GONE_S). Its position is kept in memory (the maps draw
the Aircraft layer's own): the database is written only when the aircraft, its status, landed / down / gone changes, and
once with the last fix when it is lost.

Its trail (the Intel page, More info): intel events' own (intel/airtrail.py AirTrails), from the declaration until it
lands or leaves, also after the pre-alert is over (never after a dismissal), in airport_trails with the pre-alert's own
retention. row() and card() word it for the Intel page: never an old position as if live. A probable one that is a
candidate again (it landed, or two fit) is recorded on while it is one, and once it has landed or gone its trail is shown
as not confirmed; nothing else takes it for the alert's aircraft.

It only writes data.aircraft / candidates / said / rejected (AirportAlerts.set_data, which leaves updated_at alone):
nothing about raising, pushing, expiring or ending a pre-alert depends on it, and a landing seen on ADS-B ends nothing.
Every entry point swallows its own errors."""

from __future__ import annotations

import json
import re
import threading
from types import SimpleNamespace

from sizeup import airport_watch as W
from sizeup import atc
from sizeup.cad import airport
from sizeup.cad.airport_alerts import FOLLOW_KEEP_S
from sizeup.cad.store import CadError
from sizeup.intel import airrows, airtrail
from sizeup.logerr import kind as errkind

CANDIDATES = 3
TAIL_SURE = 1.0            # atc.attribute's: exact ...
TAIL_NEAR = 0.7            # ... one character off: "probable" at most
TAIL_PART = 0.5            # the end of a tail, of one aircraft only: "probable"
FINAL_FRESH_S = 90.0       # "five mile final" says where it was then
SEARCH_S = 600.0           # looked for this long after the alert's last transmission
LOST_S = 60.0              # not in the picture this long: its last fix written
DOWN_S = 180.0             # landed this long: down, no longer followed
SLOW_KT = 40               # ... or landed and no faster than this
GONE_S = 600.0             # not heard this long: no longer followed
# speech-to-text hearing "SR22" as "a single engine 22": 22 next to an aircraft word only. A bare number ("2", "a 22",
# a level, runway, distance, age, unit or address) never names a type
NUMBER_TYPE = re.compile(r"\b(?:cirrus|sr|s r|single engine(?: aircraft| airplane| plane)?) (?:22|twenty two|two two)\b"
                         r"(?! (?:mile|miles|soul|souls|minute|minutes|people|year|years|yr|knots|feet)\b)")
NEAR_NM, NEAR_FT = 5.0, 3000      # a one-off or partial tail: an aircraft arriving, or this near and this low
# the guesses: taken off when they land, when a second fits, or when the radio takes back what they rest on
GUESSES = ("type", "fits", "tail")
# a vehicle's make is no aircraft type ("Dodge Caravan fire at the airport")
VEHICLE = re.compile(r"\b(?:dodge|ford|chevy|chevrolet|honda|toyota|jeep|nissan|vehicle|car fire|pickup|minivan|sedan|suv)\b")
KEYS = ("type", "model", "reg", "lat", "lon", "alt", "gs", "trk", "phase", "rwy", "dist", "pos_at")


def _compact(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def of_type(said: str, planes: list[dict]) -> list[dict] | None:
    """The planes the type said fits; None when the words name no type it can tell ("business jet")."""
    tokens = airport._norm(said).split()
    exact = [p for p in planes if (c := _compact(p.get("type"))) and
             any(c == t or (len(t) == 3 and t.isdigit() and c == "c" + t) for t in [*tokens, "".join(tokens)])]
    if exact:
        return exact
    out, known = [], bool(W.family(said))
    for p in planes:
        code = str(p.get("type") or "")
        fits = W.type_fits(said, code)
        if fits is None:
            fits = bool(W.family(said) & W.family(code))
        else:
            known = True
        if fits:
            out.append(p)
    return out if known else None


def fresh_nm(said: dict, now: float):
    return said.get("final_nm") if now - float(said.get("final_at") or 0) <= FINAL_FRESH_S else None


FOUND_WHY = {"tail": "Its tail or callsign was heard", "type": "The only arriving aircraft of the type heard",
             "fits": "The only arriving aircraft that fits the runway or distance heard", "pick": "Picked by a person",
             "tower": "Heard on HPN tower"}


def _first(t: dict) -> dict | None:
    """A trail's first point as a fix: where it was at the declaration."""
    p = t["pts"][0] if t["pts"] else None
    return {"lat": p[2], "lon": p[1], "alt": p[3], "at": p[0]} if p else None


def fits_facts(said: dict, planes: list[dict], now: float) -> list[dict]:
    """The planes the runway and the distance on final (while fresh) said don't rule out."""
    rw, nm = said.get("runway"), fresh_nm(said, now)
    out = []
    for p in planes:
        if rw and p.get("rwy") and str(p["rwy"]).rstrip("LRC") != str(rw).rstrip("LRC"):
            continue
        d = p.get("dist")
        if nm and not (isinstance(d, (int, float)) and abs(d - nm) <= max(1.0, 0.25 * nm)):
            continue
        out.append(p)
    return out


def find(said: dict, planes: list[dict], now: float) -> tuple[dict | None, str, list[dict]]:
    """(the plane, "type" | "fits", []) for the only one; (None, "", candidates) for two or more; (None, "", []) else.
    said: {callsign, type, runway, final_nm, final_at, number}."""
    arriving = [p for p in planes if p.get("hex") and p.get("phase") == "arriving"]
    tail = said.get("callsign") or ""
    if tail:                                          # a tail said and not on ADS-B: never another tail's aircraft
        arriving = [p for p in arriving if not W.other_aircraft(tail, str(p.get("reg") or p.get("flight") or ""))]
    how = "type"
    fit = of_type(said["type"], arriving) if said.get("type") else None
    if fit is None and said.get("number"):
        fit = [p for p in arriving if _compact(p.get("type")).endswith(said["number"])]
        fit = fit if len(fit) == 1 else []            # (too little heard to offer candidates from)
    if fit is None:                                   # no type: the runway and a fresh distance, both
        if not (said.get("runway") and fresh_nm(said, now)):
            return None, "", []
        how, fit = "fits", fits_facts(said, [p for p in arriving if p.get("rwy")], now)
    elif len(fit) > 1:
        fit = fits_facts(said, fit, now) or fit
    if len(fit) == 1:
        return fit[0], how, []
    near = sorted(fit, key=lambda p: (p.get("dist") if isinstance(p.get("dist"), (int, float)) else 1e9, p["hex"]))
    return None, "", near[:CANDIDATES]


def guess(x: dict) -> bool:
    return x.get("found") in GUESSES and x.get("status") == "probable"


def coming_in(p: dict) -> bool:
    """One a near or partial tail may be: arriving, or near and low (never an overflight, never on the ground)."""
    if p.get("phase") in ("ground", "other_ground", "departing", "overflight") or p.get("alt") == "ground":
        return False
    d, alt = p.get("dist"), p.get("alt")
    return p.get("phase") == "arriving" or (isinstance(d, (int, float)) and d <= NEAR_NM
                                            and isinstance(alt, (int, float)) and alt <= NEAR_FT)


def on_ground(p: dict) -> bool:
    d = p.get("dist")
    return (p.get("phase") == "ground" or p.get("alt") == "ground") and (not isinstance(d, (int, float)) or d <= W.LANDED_NM)


def entry(p: dict, found: str, status: str, now: float) -> dict:
    """An aircraft of the pre-alert's data, the tower's shape (AirportWatch._acft) and how it was found."""
    cs = str(p.get("flight") or p.get("reg") or p.get("hex") or "").strip().upper()
    out = {"callsign": cs, "hex": p.get("hex"), "spoken": cs, "match": 1.0 if status == "identified" else 0.5,
           "found": found, "status": status}
    out.update({k: p[k] for k in KEYS if p.get(k) is not None})
    out.setdefault("pos_at", now)
    return out


class AlertAircraft:
    """The CAD's finder (cad.alert_aircraft)."""

    def __init__(self, cad):
        self.cad = cad
        self._lock = threading.RLock()
        self._live: dict[int, dict] = {}              # pre-alert id -> its aircraft as last seen (not written each time)
        self._unseen: dict[tuple, float] = {}         # (pre-alert id, candidate hex) -> first missing from the picture
        self._first: float | None = None              # this process's first picture (after a restart: time to be heard)
        cad.airport_alerts.overlay = self.overlay
        self.trails = airtrail.AirTrails(cad.airport_alerts, cad.log, missing_s=GONE_S)

    def heard(self, t: dict, row: dict | None = None) -> None:
        try:
            with self._lock:
                self._heard(t, row)
        except Exception as e:  # noqa: BLE001 - never in the pre-alert's way
            self.cad.log(f"CAD: alert aircraft: {errkind(e)}")

    def tick(self, planes, now: float) -> None:
        try:
            with self._lock:
                self._first = now if self._first is None else self._first
                rows = self._rows()
                if rows:
                    planes = planes() if callable(planes) else planes    # (the App's: read only when needed)
                    for row in rows:
                        self._follow(row, [p for p in planes or [] if isinstance(p, dict)], now)
                self._record(rows, now)
        except Exception as e:  # noqa: BLE001
            self.cad.log(f"CAD: alert aircraft: {errkind(e)}")

    def _record(self, rows: list[dict], now: float) -> None:
        """The trails grown and frozen: the followed alerts', and one still growing of an alert now over."""
        try:
            if not rows and self.trails.idle():
                return
            every = {r["id"]: r for r in rows}
            for pid in [p for p in self.trails.live() if p not in every]:
                try:
                    r = self.cad.airport_alerts.get(pid)
                except CadError:
                    continue
                if r["status"] != "dismissed" and r["at"] >= now - FOLLOW_KEEP_S:
                    every[pid] = r
            evs = []
            for pid, r in every.items():
                a = self._current(r)
                if a:
                    fx = {"lat": a.get("lat"), "lon": a.get("lon"), "alt": a.get("alt"), "at": a.get("pos_at")}
                    air = {"hex": a["hex"], "fix": fx}
                else:                       # one that is a candidate again: its trail goes on to the landing
                    t = self.trails.live().get(pid)
                    if not t or not self._candidate(r, t["hex"]):
                        continue
                    air = {"hex": t["hex"]}
                evs.append(SimpleNamespace(id=pid, aircraft=air, first_at=r["at"], since=r["at"]))
            self.trails.tick(evs, getattr(self.cad, "aircraft_layer", None), now)
        except Exception as e:  # noqa: BLE001 - the trail alone
            self.cad.log(f"CAD: alert aircraft: trail: {errkind(e)}")

    # -- the Intel page and More info (#1463) ---------------------------------------------------------------------------

    @staticmethod
    def _candidate(row: dict, hx: str) -> dict | None:
        data = row["data"]
        if hx in (data.get("rejected") or []):
            return None
        return next((c for c in data.get("candidates") or [] if c.get("hex") == hx), None)

    def _unconfirmed(self, row: dict) -> tuple[dict, dict, str] | None:
        """(the trail, its candidate, "landed" | "gone from ADS-B") of an alert with no aircraft now whose trail is one
        of its candidates' and is over: the trail to show, not confirmed."""
        if self._current(row):
            return None
        with self._lock:
            t = self.trails.get(row["id"])
        c = self._candidate(row, t["hex"]) if t else None
        if c is None:
            return None
        if c.get("landed_at") or t["state"] == "landed":
            return t, c, "landed"
        return (t, c, "gone from ADS-B") if t["state"] == "left" else None

    def followed(self) -> set[int]:
        return {r["id"] for r in self.cad.airport_alerts.levels()}

    def _words(self, row: dict, a: dict | None, followed: bool, now: float) -> str:
        if not a:
            u = self._unconfirmed(row)
            if u:
                c = u[1]
                name = str(c.get("callsign") or c.get("spoken") or c["hex"])
                if c.get("type") or c.get("model"):
                    name += f" ({c.get('type') or c.get('model')})"
                return f"Probable aircraft {name} · {u[2]} · not confirmed"
            n = len(row["data"].get("candidates") or [])
            if n:
                return f"{n} aircraft {'fits' if n == 1 else 'fit'}: pick one"
            x = next((x for x in row["data"].get("aircraft") or [] if x), None)
            name = str((x or {}).get("callsign") or (x or {}).get("spoken") or "")
            return f"{name} · no ADS-B" if name else "Aircraft not found on ADS-B"
        name = str(a.get("callsign") or a.get("spoken") or a["hex"])
        if a.get("type") or a.get("model"):
            name += f" ({a.get('type') or a.get('model')})"
        sure = float(a.get("match") or 0) >= TAIL_SURE
        how = "picked" if a.get("found") == "pick" else a.get("status") or ("identified" if sure else "probable")
        out = [f"Probable aircraft {name}" if how == "probable" else name, how]
        if a.get("landed_at") or a.get("down_at"):
            out.append("landed")
        elif a.get("gone_at"):
            out.append("gone from ADS-B")
        elif followed and a.get("pos_at") and now - float(a["pos_at"]) > LOST_S:
            out.append(f"last fix {int((now - float(a['pos_at'])) // 60)} min")
        return " · ".join(out)

    def row(self, row: dict, followed: set[int], now: float) -> dict:
        """An alert level's Intel page row: its aircraft's words (no position: the maps have it), not identified."""
        a = self._current(row)
        out = {"aircraft_line": self._words(row, a, row["id"] in followed, now)}
        if not a and row["data"].get("candidates"):
            out["aircraft_unid"] = True
        return out

    def card(self, row: dict, now: float) -> dict:
        """An alert level's aircraft for More info, in an intel event's shape (context_bundle._air), and "pick": it may
        still be picked, "follow": its trail is kept here."""
        a = self._current(row)
        followed = row["id"] in self.followed()
        planes = {p.get("hex"): p for p in self._planes()} if followed else {}
        cands = []
        for c in [] if a else row["data"].get("candidates") or []:
            out = {k: c.get(k) for k in ("callsign", "hex", "type")}
            p = planes.get(c.get("hex"))
            if c.get("landed_at") or (p is not None and on_ground(p)):
                out["note"] = "landed"
            elif p is not None:
                out.update({k: p.get(k) for k in ("phase", "rwy", "dist", "alt")})
            elif followed:
                out["note"] = "gone" if planes else "ADS-B stale"
            cands.append(out)
        trail = self.air_trail(row["id"], now)
        fix, recorded = trail.get("fix"), False
        if a and not trail.get("trails") and not followed:     # (from before trails were kept: where it was written)
            fix = airrows.aircraft_of(row).get("fix")
            recorded = bool(fix)
        return {"on": True, "follow": True, "line": self._words(row, a, followed, now), "hex": a["hex"] if a else "",
                "fix": fix, "recorded": recorded, "status": (a or {}).get("status") or "",
                "why": FOUND_WHY.get((a or {}).get("found"), ""), "unid": not a, "candidates": cands, "picked": None,
                "none": "" if a or cands else "Nothing on ADS-B to pick from", "pick": followed,
                "live": bool(a) and trail.get("state") == "live", "squawk": False,
                "trail_hex": "" if a else trail.get("hex", "")}       # (not confirmed: never "hex", the aircraft's)

    def air_trail(self, pid: int, now: float | None = None) -> dict:
        """GET /api/cad/intel/aircraft-trail?id=-<pid>: engine.air_trail's shape, and "note" (what the state word can't
        say: landed, a last fix, a stale picture). A position only while the picture is fresh."""
        out = {"hex": "", "state": "", "trails": [], "fix": None, "live": None, "sos": False, "note": ""}
        try:
            row = self.cad.airport_alerts.get(pid)
        except CadError:
            return out
        a = self._current(row)
        if not a:
            u = self._unconfirmed(row)
            if not u:
                return out
            t, c = u[0], u[1]
            return {**out, "hex": t["hex"], "state": t["state"], "note": "Not confirmed", "fix": _first(t),
                    "trails": airtrail.shown(t, str(c.get("callsign") or t["hex"]))}
        hx, now = a["hex"], self.cad.clock() if now is None else now
        layer = getattr(self.cad, "aircraft_layer", None)
        with self._lock:
            t = self.trails.get(pid)
        if t is not None and t["hex"] != hx:
            t = None
        followed = pid in self.followed()
        # (ended with the aircraft taken back, and it is the alert's again before the next picture: still live)
        if t is not None and t["state"] == "ended" and followed and self._flying(a, t, now):
            t = {**t, "state": "live"}
        if t is None and followed:                     # (not ticked yet: from the layer's history now)
            t = {"hex": hx, "pts": airtrail.seed(None, airtrail._history(layer, hx, row["at"])), "state": "live"}
        if t is None:
            return {**out, "hex": hx}
        live, ac, note = t["state"] == "live", None, ""
        if live:
            airtrail.grow(t["pts"], airtrail._history(layer, hx, row["at"]))
            fetched = (getattr(layer, "st", None) or {}).get("fetched", True)
            stale = fetched is not True and (not fetched or getattr(layer, "clock", self.cad.clock)() - fetched > LOST_S)
            ac = None if stale else airtrail._now(layer, hx)
            if ac is not None and float(ac.get("age") or 0) > LOST_S:
                ac = None
            if a.get("landed_at") or a.get("down_at"):
                note = "Landed"
            elif stale:
                note = "ADS-B stale"
            elif ac is None:
                seen = t["pts"][-1][0] if t["pts"] else a.get("pos_at")
                note = f"Last fix {max(1, int((now - float(seen)) // 60))} min" if seen else "No ADS-B"
        return {**out, "hex": hx, "state": t["state"], "fix": _first(t), "note": note,
                "trails": airtrail.shown(t, str(a.get("callsign") or hx), live),
                "live": ac if ac and ac.get("lat") is not None else None}

    @staticmethod
    def _flying(a: dict, t: dict, now: float) -> bool:
        """Not landed, not gone: by the alert's aircraft and by where its trail stops."""
        if a.get("landed_at") or a.get("down_at") or a.get("gone_at"):
            return False
        last = t["pts"][-1] if t["pts"] else None
        seen = max(float(a.get("pos_at") or 0), float(last[0]) if last else 0.0)
        return (not last or last[3] != "ground") and now - seen <= GONE_S

    def overlay(self, pid: int, x: dict) -> dict:
        """x (a pre-alert's stored aircraft) with where it is now, when this follows it (a push, an event's remarks)."""
        live = self._live.get(pid)
        return live if live and (live.get("hex"), live.get("found")) == (x.get("hex"), x.get("found")) else x

    def _rows(self) -> list[dict]:
        """The alert levels followed, open ones first."""
        return sorted(self.cad.airport_alerts.levels(), key=lambda r: r["status"] != "open")

    def _planes(self) -> list[dict]:
        return self.cad.airport_watch._planes()

    @staticmethod
    def _closed(row: dict) -> bool:
        """Canceled, or its event closed: nothing more is looked for."""
        return row["status"] == "ended" or bool(row.get("incident_id") and not row.get("event_id"))

    def _heard(self, t: dict, row: dict | None) -> None:
        watch = self.cad.airport_watch
        text = str(t.get("text") or "")
        if not text or not watch.handles_radio(str(t.get("channel") or ""), t.get("talkgroup")):
            return
        norm = airport._norm(text)
        if W.other_airport(norm, watch.airport_names):
            return
        every = self._rows()
        if not every:                                         # nothing declared: no aircraft read, nothing matched
            return
        if row is None or row.get("status") == "ended":      # not a declaration: it may say it is over or down
            if self._over(text, [r for r in every if row is None or r["id"] == row["id"]]):
                return
        planes = self._planes()
        att = atc.attribute(text, watch.index, planes)
        if att is not None and att.after_number:
            att = None
        norm, denied = self._takes_back(t, norm, att, row)
        if denied:
            att = None                                # "not November ...": that tail is not taken from these words
        rows = [r for r in self._rows() if not self._closed(r)]
        if not rows:
            return
        said_it = next((r for r in rows if row and r["id"] == row["id"]), None)
        at = float(t.get("start") or self.cad.clock())
        exact = bool(att and att.hex and att.confidence >= TAIL_SURE)
        tail = att.spoken if att and att.hex is None and re.fullmatch(r"N\d[0-9A-Z]{1,4}", att.spoken or "") else ""
        cur = said_it or self._whose(rows, self._recent(), att, tail, at)
        if cur is None or at < float(cur["at"]) - 5:
            return
        said = dict(cur["data"].get("said") or {})
        if said_it is None:
            # the channel is countywide: only a full tail or callsign, or the airport named, and only for a while
            cue = airport._AIRPORT.search(norm) and not VEHICLE.search(norm)
            if said.get("over") or at - float(said.get("heard_at") or cur["at"]) > SEARCH_S or not (exact or tail or cue):
                return
        else:
            said.pop("over", None)
        if said_it is not None or exact:
            said["heard_at"] = at
        facts = W.facts(norm)
        new = {}
        typ = airport._TAIL.sub("", str(facts["type"]).lower()).strip()
        if typ and not VEHICLE.search(norm):
            new["type"] = typ
        if tail:
            new["callsign"] = tail
        if facts["runway"]:
            new["runway"] = str(facts["runway"])
        if facts["final_nm"]:
            new.update(final_nm=facts["final_nm"], final_at=at)
        number = NUMBER_TYPE.search(W.ALERT_LOOSE.sub(" ", W.ALERT_LEVEL.sub(" ", norm)))
        if number:
            new["number"] = "22"
        said.update(new)
        if "final_nm" in new or "runway" in new:
            said.pop("ruled", None)                   # said anew: judged anew
        if self._by_tail(cur, said, att, exact, planes, text):
            return
        self._apply(cur, said, planes, self.cad.clock(), new)

    def _over(self, text: str, rows: list[dict]) -> bool:
        """60 Control says it is over (no more looking) or the aircraft is safely down (no more ring): airport_watch's
        own canceled() and landed() (#1471), so a question, a hope or another aircraft stops nothing."""
        over = False
        for r in rows:
            data = r["data"]
            planes = [*(data.get("aircraft") or []), *(data.get("candidates") or [])]
            ours = [(data.get("alert_level") or {}).get("type") or "", (data.get("said") or {}).get("type") or "",
                    *(x.get(k) or "" for x in planes for k in ("callsign", "type"))]
            down = W.landed(text, ours)
            if not (down or W.canceled(text, ours)):
                continue
            over = True
            self._set(r, dict(data.get("said") or {}, over=True), None, None)
            a = self._current(r)
            if down and a and guess(a):
                self._grounded(r, a, self.cad.clock())
            elif down and a and a.get("found") and not a.get("down_at"):
                now = self.cad.clock()
                a = dict(a, down_at=now, landed_at=a.get("landed_at") or now)
                self._live[r["id"]] = a
                self.cad.airport_alerts.set_data(r["id"], {"aircraft": [a, *data["aircraft"][1:]]})
        return over

    def _recent(self) -> list[dict]:
        """The alert levels of the last few hours, followed or not (canceled, expired, dismissed): whose tail is whose."""
        out = []
        for r in self.cad.store.q("SELECT id, data FROM airport_alerts WHERE at >= ? AND data LIKE '%\"alert_level\"%' "
                                  "ORDER BY id DESC LIMIT 50", (self.cad.clock() - FOLLOW_KEEP_S,)):
            try:
                out.append({"id": r["id"], "data": json.loads(r["data"] or "{}")})
            except ValueError:
                continue
        return out

    @staticmethod
    def _whose(rows: list[dict], every: list[dict], att, tail: str, at: float) -> dict | None:
        """The alert a transmission heard_radio tied to none is for. A tail or aircraft another followed alert holds or
        has said is that one's (and none's when it is no longer looked for). Else the only one still searched for; with
        two or more, never just the first."""
        live = [r for r in rows if not (r["data"].get("said") or {}).get("over")
                and at - float((r["data"].get("said") or {}).get("heard_at") or r["at"]) <= SEARCH_S]
        hx = att.hex if att else None
        said_tail = tail or (att.callsign if att and att.confidence >= TAIL_SURE else "")

        def names(r):
            d = r["data"]
            planes = [*(d.get("aircraft") or []), *(d.get("candidates") or [])]
            heard = [(d.get("said") or {}).get("callsign"), *(x.get("callsign") for x in planes)]
            return bool(hx and (any(x.get("hex") == hx for x in planes) or att.callsign in heard)) \
                or bool(said_tail and said_tail in heard)

        mine = [r for r in every if names(r)]
        if mine:
            held = [r for r in live if any(r["id"] == m["id"] for m in mine)]
            return held[0] if len(held) == 1 else None
        return live[0] if len(live) == 1 else None

    def _takes_back(self, t: dict, norm: str, att, row: dict | None) -> tuple[str, bool]:
        """"A Citation, not a Cirrus", "correction": what a probable ring rests on taken back on its alert's channel, in
        its time: the ring goes, also with nothing new in it. Returns (the words without the types denied, a tail
        was denied)."""
        denied, keep = [], norm
        for m in airport._TYPES.finditer(norm):
            if re.search(r"\b(?:not|disregard)(?: (?:a|an|the))?$", norm[:m.start()].strip()):
                denied.append(m.group(0))
                keep = keep.replace(m.group(0), " ")
        not_tail = bool(att and att.hex and re.search(r"\bnot (?:a |an |the )?(?:november|n\d)", norm))
        correction = bool(re.search(r"\bcorrection\b", norm))
        if not (denied or not_tail or correction):
            return keep, False
        said_types = [m.group(0) for m in airport._TYPES.finditer(keep)]
        at = float(t.get("start") or self.cad.clock())
        for r in self._rows():
            said = dict(r["data"].get("said") or {})
            was = self._current(r)
            if (row is None or row["id"] != r["id"]) and (str(r.get("channel") or "") not in ("", str(t.get("channel") or ""))):
                continue
            if not was or not guess(was) or self._closed(r) or said.get("over") \
                    or at - float(said.get("heard_at") or r["at"]) > SEARCH_S:
                continue
            tail = was.get("reg") or was.get("callsign") or ""
            back = any(of_type(x, [was]) for x in denied) or (not_tail and att.hex == was["hex"]) or (correction and (
                any(of_type(x, [was]) == [] for x in said_types)
                or bool(att and att.confidence >= TAIL_SURE and W.other_aircraft(att.callsign, tail))))
            if back:
                for k in ("type", "number", "callsign", "near", "ruled"):
                    said.pop(k, None)
                said["left"] = True                   # (never the same one again from what is left of it)
                self._set(r, said, False, [])
        return keep, not_tail

    def _by_tail(self, row: dict, said: dict, att, exact: bool, planes: list[dict], text: str) -> bool:
        """The aircraft the callsign heard is, when it may be taken."""
        if att is None or not att.hex or att.hex in (row["data"].get("rejected") or []):
            return False
        part = att.confidence >= TAIL_PART and att.spoken.startswith("…") and re.search(r"[A-Z]", att.spoken)
        if not (exact or att.confidence >= TAIL_NEAR or part):
            return False
        plane = next((p for p in planes if p.get("hex") == att.hex), None)
        if plane is None:
            return False
        was = self._current(row)
        if exact:                                     # never over a person's pick or the tower's own
            if was is not None and was.get("found") in (None, "pick", "tower"):
                return False
        elif was is not None or row["data"].get("candidates") or not coming_in(plane):
            return False                              # near only: never in place of anything
        if not exact:
            said["near"] = {"text": text, "conf": att.confidence}
            other = self._as_near(row, said, att.hex, planes)
            if other is not None:
                self._set(row, said, None, [entry(p, "", "", self.cad.clock()) for p in (plane, other)])
                return True
        self._set(row, said, entry(plane, "tail", "identified" if exact else "probable", self.cad.clock()), [])
        return True

    def _as_near(self, row: dict, said: dict, hx: str, planes: list[dict]) -> dict | None:
        """Another aircraft the tail heard fits as well as the one taken for it (one off, or its end)."""
        near = said.get("near") or {}
        if not near:
            return None
        skip = {hx, *(row["data"].get("rejected") or [])}
        rest = [p for p in planes if p.get("hex") not in skip and coming_in(p)]
        att = atc.attribute(str(near.get("text") or ""), self.cad.airport_watch.index, rest)
        if att is None or not att.hex or att.confidence < float(near.get("conf") or 0):
            return None
        return next((p for p in rest if p.get("hex") == att.hex), None)

    def _rivals(self, row: dict, said: dict, was: dict, planes: list[dict], now: float) -> list[dict]:
        """The other arriving aircraft that fit a guess's reason as well as the one taken: then it is no guess to show.
        One the distance or runway said ruled out stays out (said["ruled"]) until something new is said."""
        if was["found"] == "tail":
            other = self._as_near(row, said, was["hex"], planes)
            return [other] if other else []
        skip = {was["hex"], *(row["data"].get("rejected") or [])}
        rest = [p for p in planes if p.get("hex") and p["hex"] not in skip and p.get("phase") == "arriving"]
        if said.get("callsign"):
            rest = [p for p in rest if not W.other_aircraft(said["callsign"], str(p.get("reg") or p.get("flight") or ""))]
        nm = fresh_nm(said, now)
        if was["found"] == "fits":
            return fits_facts(said, [p for p in rest if p.get("rwy")], now) if nm and said.get("runway") else []
        of = of_type(said["type"], rest) if said.get("type") else None
        if of is None:
            of = [p for p in rest if said.get("number") and _compact(p.get("type")).endswith(said["number"])]
        fit = fits_facts(said, of, now)
        ruled = set(said.get("ruled") or [])
        out = {p["hex"] for p in of} - {p["hex"] for p in fit}
        if out - ruled:
            said["ruled"] = sorted(ruled | out)
        return fit if nm else [p for p in fit if p["hex"] not in ruled]

    def _current(self, row: dict) -> dict | None:
        a = (row["data"].get("aircraft") or [None])[0]
        return self.overlay(row["id"], a) if a and a.get("hex") else None

    def _apply(self, row: dict, said: dict, planes: list[dict], now: float, new: dict) -> None:
        was = self._current(row)
        cands = row["data"].get("candidates") or []
        if row["source"] != "radio" and not (was and was.get("found")) and row["data"].get("aircraft"):
            return                                    # the tower's pre-alert: its own aircraft
        if was is not None:
            if was.get("found") not in ("type", "fits"):          # identified, picked, the tower's
                self._set(row, said, None, None)
                return
            wrong = (new.get("type") and of_type(new["type"], [was]) == []) or \
                    (new.get("callsign") and W.other_aircraft(new["callsign"], was.get("reg") or was.get("callsign") or ""))
            if not wrong:
                self._set(row, said, None, None)
                return
        rejected = row["data"].get("rejected") or []
        plane, how, near = find(said, [p for p in planes if p.get("hex") not in rejected], now)
        if was is None:
            # one that fitted has gone or landed with none chosen: it may have been the alert's, so the one left is not
            # taken for it: a tail heard, another type said or a person
            here = {p.get("hex") for p in planes if p.get("phase") == "arriving"}
            if new.get("type") and new["type"] != (row["data"].get("said") or {}).get("type"):
                said.pop("left", None)
            elif any(c.get("hex") not in here for c in cands):
                said["left"] = True
            if said.get("left") and not new.get("callsign"):
                plane = None
        if plane is not None:
            found = entry(plane, how, "probable", now)
            self._rivals(row, said, found, planes, now)          # (notes what the facts said rule out)
            self._set(row, said, found, [])
        elif near and (new or not cands):
            self._set(row, said, False if was else None, [entry(p, "", "", now) for p in near])
        else:
            self._set(row, said, False if was else None, None)

    def _set(self, row: dict, said: dict, aircraft, candidates) -> None:
        """aircraft: the entry; False: none after all; None: as it is. candidates: None: as they are. said: the row's
        said as the caller now has it: only what it changed from row's is merged into what is stored, so an earlier write
        is never undone. The one place "said" is written."""
        base = row["data"].get("said") or {}
        stored = dict(self.cad.airport_alerts.get(row["id"])["data"].get("said") or {})
        for k in {*base, *said}:
            if k not in said:
                stored.pop(k, None)
            elif said[k] != base.get(k):
                stored[k] = said[k]
        patch: dict = {"said": stored}
        if aircraft is not None:
            patch["aircraft"] = [aircraft] if aircraft else []
            self._live.pop(row["id"], None)
        if candidates is not None:
            patch["candidates"] = candidates
        self.cad.airport_alerts.set_data(row["id"], patch)
        row["data"].update(patch)

    def _follow(self, row: dict, planes: list[dict], now: float) -> None:
        self._drop_gone(row, planes, now)
        was = self._current(row)
        if was is None and row["data"].get("candidates"):
            self._watch_candidates(row, planes, now)
            return
        if was is None:
            said = row["data"].get("said") or {}
            if said and self._in_time(row, said, now):
                self._apply(row, dict(said), planes, now, {})
            return
        stored = row["data"]["aircraft"][0]
        a = dict(was)
        if a.get("found") in ("type", "fits", "tail") and a.get("status") == "probable" and self._reconsider(row, a, planes, now):
            return
        if not a.get("found"):
            if row["status"] == "open":
                return                                # the tower's: AirportWatch.tick follows it
            sure = float(a.get("match") or 0) >= TAIL_SURE
            a.update(found="tower", status="identified" if sure else "probable")     # ... until its pre-alert is over
        if a.get("down_at") or a.get("gone_at"):
            return
        p = next((x for x in planes if x.get("hex") == a["hex"]), None)
        lost = False
        if p is not None:
            a.update({k: p[k] for k in KEYS if p.get(k) is not None})
            a["pos_at"] = p.get("pos_at") or now
            if on_ground(p):
                if guess(a):                          # a guess that lands is never "the aircraft landed"
                    self._grounded(row, a, now)
                    return
                a.setdefault("landed_at", now)
                gs = p.get("gs")
                if (isinstance(gs, (int, float)) and gs <= SLOW_KT) or now - a["landed_at"] >= DOWN_S:
                    a["down_at"] = now
            else:
                a.pop("landed_at", None)              # (a touch and go)
        elif a.get("pos_at"):
            if now - max(float(a["pos_at"]), self._first or now) > GONE_S:
                a["gone_at"] = now
            lost = now - float(a["pos_at"]) > LOST_S and float(stored.get("pos_at") or 0) < float(a["pos_at"])
        self._live[row["id"]] = a
        changed = any(a.get(k) != stored.get(k) for k in ("hex", "found", "status", "landed_at", "down_at", "gone_at"))
        if changed or lost:
            self.cad.airport_alerts.set_data(row["id"], {"aircraft": [a, *row["data"]["aircraft"][1:]]})

    def _in_time(self, row: dict, said: dict, now: float) -> bool:
        return not self._closed(row) and not said.get("over") and now - float(said.get("heard_at") or row["at"]) <= SEARCH_S

    def _grounded(self, row: dict, was: dict, now: float) -> None:
        """A probable one that lands: its ring goes, it is a candidate (landed), and the search goes on in its time."""
        c = dict(was, found="", status="", landed_at=was.get("landed_at") or now)
        others = [x for x in row["data"].get("candidates") or [] if x.get("hex") != c["hex"]]
        self._set(row, dict(row["data"].get("said") or {}, left=True), False, [c, *others][:CANDIDATES])

    def _watch_candidates(self, row: dict, planes: list[dict], now: float) -> None:
        """Candidates that land are marked; after one has, others that come to fit join them (never taken by itself)."""
        cands = [dict(c) for c in row["data"].get("candidates") or []]
        by = {p.get("hex"): p for p in planes}
        for c in cands:
            p = by.get(c.get("hex"))
            if p is not None and on_ground(p) and not c.get("landed_at"):
                c.update({k: p[k] for k in KEYS if p.get(k) is not None}, landed_at=now)
        said = dict(row["data"].get("said") or {})
        if any(c.get("landed_at") for c in cands) and self._in_time(row, said, now):
            skip = {*(c.get("hex") for c in cands), *(row["data"].get("rejected") or [])}
            plane, _how, near = find(said, [p for p in planes if p.get("hex") not in skip], now)
            cands += [entry(p, "", "", now) for p in ([plane] if plane else near)]
        if cands[:CANDIDATES] != row["data"].get("candidates"):
            self._set(row, said, None, cands[:CANDIDATES])

    def _reconsider(self, row: dict, was: dict, planes: list[dict], now: float) -> bool:
        """While the alert is still searched for, a guess a second aircraft fits as well: the ring goes, both become
        candidates. Only an exact tail or callsign, or a person's pick, holds."""
        said = dict(row["data"].get("said") or {})
        if self._closed(row) or said.get("over") or now - float(said.get("heard_at") or row["at"]) > SEARCH_S \
                or was.get("landed_at") or was.get("down_at") or was.get("gone_at"):
            return False
        before = said.get("ruled")
        rivals = self._rivals(row, said, was, planes, now)
        if not rivals:
            if said.get("ruled") != before:
                self._set(row, said, None, None)
            return False
        here = next((p for p in planes if p.get("hex") == was["hex"]), None) or was
        near = [entry(p, "", "", now) for p in [here, *rivals][:CANDIDATES]]
        self._set(row, said, False, near)
        return True

    def _drop_gone(self, row: dict, planes: list[dict], now: float) -> None:
        """A candidate out of the picture LOST_S is offered no longer (and so the one left is never taken by itself)."""
        cands = row["data"].get("candidates") or []
        if not cands or self._current(row) is not None:
            return
        here = {p.get("hex") for p in planes}
        keep = []
        for c in cands:
            k = (row["id"], c.get("hex"))
            if c.get("hex") in here or c.get("landed_at"):     # (a landed one stays offered)
                self._unseen.pop(k, None)
                keep.append(c)
            elif now - self._unseen.setdefault(k, now) < LOST_S:
                keep.append(c)
        if len(keep) < len(cands):
            said = dict(row["data"].get("said") or {}, left=True)
            self._set(row, said, None, keep)

    def pick(self, pid: int, body: dict) -> dict:
        """POST /api/cad/airport-alert/<id>/aircraft {hex, reject?, operator?}: one of its candidates, or an aircraft in
        the picture; reject: not this one, never taken again."""
        hx = str(body.get("hex") or "").strip().lower()
        with self._lock:
            row = self.cad.airport_alerts.get(pid)
            if row["status"] != "open" and not any(r["id"] == row["id"] for r in self.cad.airport_alerts.levels()):
                raise CadError("this airport pre-alert is over")
            data = row["data"]
            rejected = [h for h in data.get("rejected") or [] if h != hx]
            if body.get("reject"):
                mine = [x for x in data.get("aircraft") or [] if x.get("hex") != hx]
                cands = [x for x in data.get("candidates") or [] if x.get("hex") != hx]
                if not hx or (len(mine) == len(data.get("aircraft") or []) and len(cands) == len(data.get("candidates") or [])):
                    raise CadError("hex: one of its aircraft or candidates")
                self.cad.airport_alerts.set_data(pid, {"aircraft": mine, "candidates": cands, "rejected": [*rejected, hx]})
            else:
                p = next((x for x in self._planes() if x.get("hex") == hx), None) or \
                    next((x for x in data.get("candidates") or [] if x.get("hex") == hx), None)
                if not hx or p is None:
                    raise CadError("hex: one of its candidates, or an aircraft on ADS-B now")
                self.cad.airport_alerts.set_data(pid, {"aircraft": [entry(p, "pick", "identified", self.cad.clock())],
                                                       "rejected": rejected})
            self._live.pop(pid, None)
        return self.cad.airport_alerts.get(pid)
