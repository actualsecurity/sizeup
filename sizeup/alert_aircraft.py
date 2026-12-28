"""The aircraft of an alert level declared on 60 Control, found on ADS-B (#1463), so the CAD rings it, follows it and
puts its distance, altitude and speed on the card, as for the tower's pre-alerts.

    heard(t, row)   every fire-radio transcript, after airport_watch.heard_radio (row: what that made of it)
    tick(planes)    every new Aircraft layer picture
    pick(id, hex)   a person's choice

From the alert's transmissions (kept in data.said): the tail or callsign heard ("identified"); else the only aircraft of
the type heard that is arriving at HPN, else the only arriving one that fits the runway and distance on final said
("probable"). Two that fit: never a guess: up to CANDIDATES in data.candidates for a person. A person's pick stands; only
a tail heard replaces an identified or picked one, and a probable one only when later words contradict it.

It is followed while the pre-alert or its event is open (AirportAlerts.levels), until it is down: on the ground near HPN
and slow or there DOWN_S, or not heard for GONE_S (its last fix and that fix's time stay).

It only writes data.aircraft / candidates / said (AirportAlerts.set_data, which leaves updated_at alone): nothing about
raising, pushing, expiring or ending a pre-alert depends on it, and a landing seen on ADS-B (aircraft landed_at) ends
nothing. Every entry point swallows its own errors."""

from __future__ import annotations

import re
import threading

from sizeup import airport_watch as W
from sizeup import atc
from sizeup.cad import airport
from sizeup.cad.store import CadError
from sizeup.logerr import kind as errkind

CANDIDATES = 3
TAIL_SURE = 0.7            # atc.attribute's: exact, or one character off
TAIL_PART = 0.5            # the end of a tail, of one aircraft only: "probable"
FINAL_FRESH_S = 90.0       # "five mile final" says where it was then
WRITE_S = 4.0              # its position written at most this often
DOWN_S = 180.0             # landed this long: down, no longer followed
SLOW_KT = 40               # ... or landed and no faster than this
GONE_S = 600.0             # not heard this long: no longer followed
# speech-to-text hearing "SR22" as "a 22" / "a 2": the number where a type would be said
NUMBER_TYPE = re.compile(r"\b(?:a|an) (2|22|two|twenty two|two two)\b(?! (?:mile|miles|soul|souls|minute|minutes|people))")
NUMBERS = {"2": "2", "two": "2", "22": "22", "twenty two": "22", "two two": "22"}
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


def fits_facts(said: dict, planes: list[dict], now: float) -> list[dict]:
    """The planes the runway and the distance on final said don't rule out."""
    rw, nm = said.get("runway"), said.get("final_nm")
    if nm and now - float(said.get("final_at") or 0) > FINAL_FRESH_S:
        nm = None
    out = []
    for p in planes:
        if rw and p.get("rwy") and str(p["rwy"]).rstrip("LRC") != str(rw).rstrip("LRC"):
            continue
        d = p.get("dist")
        if nm and not (isinstance(d, (int, float)) and abs(d - nm) <= max(1.5, 0.4 * nm)):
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
    if fit is None:
        if not (said.get("runway") or said.get("final_nm")):
            return None, "", []
        how, fit = "fits", fits_facts(said, arriving, now)
    elif len(fit) > 1:
        fit = fits_facts(said, fit, now) or fit
    if len(fit) == 1:
        return fit[0], how, []
    near = sorted(fit, key=lambda p: (p.get("dist") if isinstance(p.get("dist"), (int, float)) else 1e9, p["hex"]))
    return None, "", near[:CANDIDATES]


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
        self._wrote: dict[int, float] = {}

    def heard(self, t: dict, row: dict | None = None) -> None:
        try:
            with self._lock:
                self._heard(t, row)
        except Exception as e:  # noqa: BLE001 - never in the pre-alert's way
            self.cad.log(f"CAD: alert aircraft: {errkind(e)}")

    def tick(self, planes, now: float) -> None:
        try:
            with self._lock:
                for row in self._rows():
                    self._follow(row, [p for p in planes or [] if isinstance(p, dict)], now)
        except Exception as e:  # noqa: BLE001
            self.cad.log(f"CAD: alert aircraft: {errkind(e)}")

    def _rows(self) -> list[dict]:
        """The alert levels followed, open ones first."""
        return sorted(self.cad.airport_alerts.levels(), key=lambda r: r["status"] != "open")

    def _planes(self) -> list[dict]:
        return self.cad.airport_watch._planes()

    def _heard(self, t: dict, row: dict | None) -> None:
        watch = self.cad.airport_watch
        text = str(t.get("text") or "")
        rows = [r for r in self._rows() if r["status"] != "ended"]      # (canceled: nothing more is found for it)
        if not text or not rows or not watch.handles_radio(str(t.get("channel") or ""), t.get("talkgroup")):
            return
        said_it = next((r for r in rows if row and r["id"] == row["id"]), None)
        cur = said_it or rows[0]
        norm = airport._norm(text)
        at = float(t.get("start") or self.cad.clock())
        if at < float(cur["at"]) - 5 or W.other_airport(norm, watch.airport_names):
            return
        planes = self._planes()
        att = atc.attribute(text, watch.index, planes)
        heard_hex, sure = None, ""
        if att is not None and not att.after_number:
            if att.hex and att.confidence >= TAIL_SURE:
                heard_hex, sure = att.hex, "identified"
            elif att.hex and att.confidence >= TAIL_PART and att.spoken.startswith("…") and re.search(r"[A-Z]", att.spoken):
                heard_hex, sure = att.hex, "probable"
        if said_it is None and not (heard_hex or W.has_context(norm)):
            return                                    # the channel is countywide: another call's words
        facts = W.facts(norm)
        new = {}
        typ = airport._TAIL.sub("", str(facts["type"]).lower()).strip()
        if typ:
            new["type"] = typ
        if att is not None and not att.after_number and att.hex is None and re.fullmatch(r"N\d[0-9A-Z]{1,4}", att.spoken or ""):
            new["callsign"] = att.spoken
        if facts["runway"]:
            new["runway"] = str(facts["runway"])
        if facts["final_nm"]:
            new.update(final_nm=facts["final_nm"], final_at=at)
        number = NUMBER_TYPE.search(W.ALERT_LOOSE.sub(" ", W.ALERT_LEVEL.sub(" ", norm)))
        if number and not typ:
            new["number"] = NUMBERS[number.group(1)]
        said = dict(cur["data"].get("said") or {}, **new)
        plane = next((p for p in planes if heard_hex and p.get("hex") == heard_hex), None)
        if plane is not None:
            was = self._current(cur)
            if was is None or sure == "identified" or (was.get("status") == "probable"):
                self._set(cur, said, entry(plane, "tail", sure, self.cad.clock()), [])
                return
        self._apply(cur, said, planes, self.cad.clock(), new)

    @staticmethod
    def _current(row: dict) -> dict | None:
        a = (row["data"].get("aircraft") or [None])[0]
        return a if a and a.get("hex") else None

    def _apply(self, row: dict, said: dict, planes: list[dict], now: float, new: dict) -> None:
        was = self._current(row)
        cands = row["data"].get("candidates") or []
        if row["source"] != "radio" and not (was and was.get("found")) and row["data"].get("aircraft"):
            return                                    # the tower's pre-alert: its own aircraft
        if was is not None:
            if was.get("found") not in ("type", "fits"):          # identified, picked (or a partial tail)
                self._set(row, said, None, None)
                return
            wrong = (new.get("type") and of_type(new["type"], [was]) == []) or \
                    (new.get("callsign") and W.other_aircraft(new["callsign"], was.get("reg") or was.get("callsign") or ""))
            if not wrong:
                self._set(row, said, None, None)
                return
        plane, how, near = find(said, planes, now)
        if was is None and cands:
            # one that fitted has gone or landed with none chosen: it may have been the alert's, so the one left is not
            # taken for it: a tail heard, another type said or a person
            here = {p.get("hex") for p in planes if p.get("phase") == "arriving"}
            if new.get("type") and new["type"] != (row["data"].get("said") or {}).get("type"):
                said.pop("left", None)
            elif any(c.get("hex") not in here for c in cands):
                said["left"] = True
        if was is None and said.get("left") and not new.get("callsign"):
            plane = None
        if plane is not None:
            self._set(row, said, entry(plane, how, "probable", now), [])
        elif near and (new or not cands):
            self._set(row, said, False if was else None, [entry(p, "", "", now) for p in near])
        else:
            self._set(row, said, False if was else None, None)

    def _set(self, row: dict, said: dict, aircraft, candidates) -> None:
        """aircraft: the entry; False: none after all; None: as it is. candidates: None: as they are."""
        patch: dict = {"said": said}
        if aircraft is not None:
            patch["aircraft"] = [aircraft] if aircraft else []
        if candidates is not None:
            patch["candidates"] = candidates
        self.cad.airport_alerts.set_data(row["id"], patch)

    def _follow(self, row: dict, planes: list[dict], now: float) -> None:
        was = self._current(row)
        if was is None:
            if row["status"] != "ended" and not row["data"].get("candidates") and row["data"].get("said"):
                self._apply(row, row["data"]["said"], planes, now, {})
            return
        a = dict(was)
        if not a.get("found"):
            if row["status"] == "open":
                return                                # the tower's: AirportWatch.tick follows it
            sure = float(a.get("match") or 0) >= TAIL_SURE
            a.update(found="tower", status="identified" if sure else "probable")     # ... until its pre-alert is over
        if a.get("down_at"):
            return
        p = next((x for x in planes if x.get("hex") == a["hex"]), None)
        down = False
        if a.get("pos_at") and now - float(a["pos_at"]) > GONE_S:
            a["down_at"], down = now, True
        elif p is not None:
            a.update({k: p[k] for k in KEYS if p.get(k) is not None})
            a["pos_at"] = p.get("pos_at") or now
            d = p.get("dist")
            if (p.get("phase") == "ground" or p.get("alt") == "ground") and (not isinstance(d, (int, float)) or d <= W.LANDED_NM):
                a.setdefault("landed_at", now)
                gs = p.get("gs")
                if (isinstance(gs, (int, float)) and gs <= SLOW_KT) or now - a["landed_at"] >= DOWN_S:
                    a["down_at"], down = now, True
            else:
                a.pop("landed_at", None)              # (a touch and go)
        if a == was or (not down and a.get("found") == was.get("found") and now - self._wrote.get(row["id"], -1e9) < WRITE_S):
            return                                    # lost: its last fix and that fix's time stay
        if self.cad.airport_alerts.set_data(row["id"], {"aircraft": [a, *row["data"]["aircraft"][1:]]}):
            self._wrote[row["id"]] = now

    def pick(self, pid: int, body: dict) -> dict:
        """POST /api/cad/airport-alert/<id>/aircraft {hex, operator?}: one of its candidates, or an aircraft in the picture."""
        hx = str(body.get("hex") or "").strip().lower()
        with self._lock:
            row = self.cad.airport_alerts.get(pid)
            if row["status"] != "open" and not any(r["id"] == row["id"] for r in self.cad.airport_alerts.levels()):
                raise CadError("this airport pre-alert is over")
            p = next((x for x in self._planes() if x.get("hex") == hx), None) or \
                next((x for x in row["data"].get("candidates") or [] if x.get("hex") == hx), None)
            if not hx or p is None:
                raise CadError("hex: one of its candidates, or an aircraft on ADS-B now")
            self.cad.airport_alerts.set_data(pid, {"aircraft": [entry(p, "pick", "identified", self.cad.clock())]})
        return self.cad.airport_alerts.get(pid)
