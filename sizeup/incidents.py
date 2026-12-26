"""Incidents: a page opens one; radio traffic attaches to it while it is active.

    page whose tones name one of our departments (PCFD, Rye Brook: the tone plan's names)
      -> Incident(type, location, cross street, time out, geocoded point)
    (a page with another department's tones, unknown tones, or no tones never opens one, whatever
    the address or the voice says: #80, after a Fairview page at 34 Longdale Avenue was taken as ours
    because the geocoder weakly read the street as Port Chester's)
    a repeat of the same page within REPEAT_S (dispatch reads it twice) -> merged, not a new one
    Fire/EMS 15 and Fireground 1 transmissions while an incident is active -> its traffic log
    no traffic for QUIET_CLOSE_S -> closed (kept in history)

Nothing is invented: an incident with no parsed type says "Unknown", one without a geocode
has no map point and the map stays on the home view.
"""

from __future__ import annotations

import inspect
import json
import os
import threading
import time
import uuid
from dataclasses import fields
from pathlib import Path
from collections import deque
from dataclasses import dataclass, field, replace
from typing import Callable

from sizeup.dispatch import Dispatch
from sizeup.radio.tones import base_name

SPLIT_PAGE_S = 30.0      # voice this soon after a tones-only page for us = that page's voice
REPEAT_S = 300          # same location paged again within 5 min = the repeat
QUIET_CLOSE_S = 3600    # an hour with no page or traffic -> closed
HISTORY = 50


@dataclass
class Traffic:
    id: str
    source: str             # "South 2" | "Fire/EMS 15" | "FG1" ...
    start: float
    end: float
    text: str
    status: str = "done"
    unit: str = ""          # talker (P25 radio ID / alias) when known
    talkgroup: int | None = None
    rig: str = ""           # the unit code(s) its radio is on (sizeup/cad/radios.py): "E63"
    radio_id: str = ""      # raw radio ID(s): MDC "6301", P25 "41228"

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if k != "raw_audio"}

    @classmethod
    def from_dict(cls, d: dict) -> Traffic:
        names = {f.name for f in fields(cls)}
        t = cls(**{k: v for k, v in d.items() if k in names})
        for k, v in d.items():           # extras the pipeline added (raw, confidence, ...)
            if k not in names and k != "has_audio":
                setattr(t, k, v)
        return t


@dataclass
class Incident:
    id: str
    opened: float
    updated: float
    departments: list[str]
    incident_type: str
    category: str
    location: str
    cross_street: str
    time_out: str
    geo: dict | None = None             # {lat, lon, label, kind, town, confidence, confirmed, alts, ...}: sizeup/geo/pagegeo.py
    units: list[str] = field(default_factory=list)   # dispatched apparatus, "Engine 61"
    code: str = ""                      # priority dispatch code, "69-D-6"
    status: str = "active"              # active | closed
    pages: list[str] = field(default_factory=list)
    page_text: list[str] = field(default_factory=list)
    page_starts: list[float] = field(default_factory=list)   # aligned with pages / page_text
    traffic: list[Traffic] = field(default_factory=list)
    tone_departments: list[str] = field(default_factory=list)   # whose tones opened it (what makes it ours)
    qualifier: str = ""                 # where at the location, as heard ("across from": its code, Dispatch.qualifier)

    def as_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k not in ("traffic", "page_starts")}
        d["traffic"] = [t.as_dict() for t in self.traffic[-200:]]
        d["page_entries"] = [{"id": i, "text": t, "start": s, "label": "South 2"}
                             for i, t, s in zip(self.pages, self.page_text, self.page_starts)]
        return d

    def to_json(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k != "traffic"}
        d["traffic"] = [t.as_dict() for t in self.traffic]
        return d

    @classmethod
    def from_json(cls, d: dict) -> Incident:
        names = {f.name for f in fields(cls)}
        inc = cls(**{k: v for k, v in d.items() if k in names and k != "traffic"})
        inc.traffic = [Traffic.from_dict(t) for t in d.get("traffic", [])]
        return inc


class IncidentStore:
    def __init__(self, ours: set[str], geocode: Callable[[Dispatch], dict | None] = lambda d: None,
                 clock: Callable[[], float] = time.time, path: str | Path | None = None,
                 keep_s: float = 24 * 3600):
        self.ours = ours                    # department names that are "us" (from the tone plan)
        # text -> text as shown (transcribe.Display: vocabulary phrases without AWS's hyphens); state() only, the
        # stored text is never rewritten
        self.display: Callable[[str], str] | None = None
        self.geocode, self.clock = geocode, clock
        # geocode(d) or geocode(d, tone_departments): the page's tones hold its location to their towns (#176)
        try:
            self._geo_tones = len(inspect.signature(geocode).parameters) >= 2
        except (TypeError, ValueError):
            self._geo_tones = False
        self._lock = threading.Lock()
        self.incidents: deque[Incident] = deque(maxlen=HISTORY)
        self.loose: deque[Traffic] = deque(maxlen=1000)  # traffic with no active incident / other talkgroups
        # Saved on every change and reloaded on start, so a restart doesn't wipe the screen.
        self.path, self.keep_s = (Path(path) if path else None), keep_s
        # (#927) > 0: saves coalesced, one write at most this often (a station writes each transmission twice: at its
        # close and on its text); flush() writes what waits at once
        self.save_delay = 0.0
        self._save_timer: threading.Timer | None = None
        self._save_lock = threading.Lock()
        self.writes = 0                     # how many times the file was written and in place (the coalescing's measure)
        self._load()

    def _load(self) -> None:
        if not self.path or not self.path.is_file():
            return
        try:
            d = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return
        cutoff = self.clock() - self.keep_s
        for i in d.get("incidents", []):
            if i.get("updated", 0) >= cutoff:
                self.incidents.append(Incident.from_json(i))
        for t in d.get("loose", []):
            if t.get("end", 0) >= cutoff:
                self.loose.append(Traffic.from_dict(t))

    def prune(self, cutoff: float) -> None:
        """Forget closed incidents and loose traffic older than the history limit."""
        with self._lock:
            n0 = len(self.incidents) + len(self.loose)
            keep = [i for i in self.incidents if i.status == "active" or i.updated >= cutoff]
            self.incidents.clear()
            self.incidents.extend(keep)
            loose = [t for t in self.loose if t.end >= cutoff]
            self.loose.clear()
            self.loose.extend(loose)
            changed = n0 != len(self.incidents) + len(self.loose)
        if changed:
            self.save()

    def save(self) -> None:
        if not self.path:
            return
        if self.save_delay > 0:
            with self._save_lock:
                if self._save_timer is None:
                    self._save_timer = threading.Timer(self.save_delay, self.flush)
                    self._save_timer.daemon = True
                    self._save_timer.start()
            return
        self._write()

    def flush(self) -> None:
        """What a coalesced save() still holds, written now (the timer's own call, and a stop's)."""
        with self._save_lock:
            t, self._save_timer = self._save_timer, None
        if t is not None:
            t.cancel()
            self._write()

    def _write(self) -> None:
        if not self.path:
            return
        with self._lock:
            d = {"incidents": [i.to_json() for i in self.incidents], "loose": [t.as_dict() for t in self.loose]}
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(d))
            os.replace(tmp, self.path)
        except OSError:
            return  # disk trouble must never stop the display
        self.writes += 1                    # counted once the file is in place (#967: a reader waits on it)

    def active(self) -> Incident | None:
        now = self.clock()
        with self._lock:
            for inc in reversed(self.incidents):
                if inc.status == "active" and now - inc.updated > QUIET_CLOSE_S:
                    inc.status = "closed"
            return next((i for i in reversed(self.incidents) if i.status == "active"), None)

    def is_ours(self, tone_departments: list[str]) -> bool:
        """Do these tones name one of our departments? '(est.)' / '(heard)' tags don't matter."""
        return any(base_name(x) in self.ours for x in tone_departments)

    def on_page(self, page_id: str, tone_departments: list[str], d: Dispatch, at: float | None = None) -> Incident | None:
        """A transcribed page. Opens/merges an incident only when its tones name one of our departments
        (#80). Units or departments heard in the text don't count ("60 Control, ..." was read as Engine 60
        on a Valhalla call, 2026-10-08), and neither does the address: the geocoder's town is for the map."""
        at = self.clock() if at is None else at
        if not self.is_ours(tone_departments):
            return None
        depts = list(dict.fromkeys(tone_departments + d.departments))
        with self._lock:
            for inc in reversed(self.incidents):
                if inc.status == "active" and at - inc.opened < REPEAT_S and (
                        (d.location and d.location == inc.location) or not d.location
                        or (d.incident_type == inc.incident_type and d.incident_type != "Unknown")):
                    inc.pages.append(page_id)
                    inc.page_text.append(d.text)
                    inc.page_starts.append(at)
                    inc.updated = at
                    if not inc.location and d.location:              # the place heard now: where at it too
                        inc.qualifier = getattr(d, "qualifier", "")
                    for k in ("location", "cross_street", "time_out"):
                        if not getattr(inc, k) and getattr(d, k):
                            setattr(inc, k, getattr(d, k))
                    if inc.incident_type == "Unknown" and d.incident_type != "Unknown":
                        inc.incident_type, inc.category = d.incident_type, d.category
                    inc.code = inc.code or getattr(d, "code", "")
                    for u in getattr(d, "units", []):
                        if u not in inc.units:
                            inc.units.append(u)
                    if d.location and (inc.geo is None or inc.geo.get("confirmed") is False):
                        # the repeat read too: every reading of the location competes again (#176)
                        g = self._geocode(replace(d, text=" ... ".join(inc.page_text)), tone_departments)
                        if g is not None and (inc.geo is None or g.get("confirmed") or
                                              g.get("confidence", 0) >= inc.geo.get("confidence", 0)):
                            inc.geo = g
                    for x in depts:
                        if x not in inc.departments:
                            inc.departments.append(x)
                    for x in tone_departments:
                        if x not in inc.tone_departments:
                            inc.tone_departments.append(x)
                    merged = inc
                    break
            else:
                merged = None
        if merged is not None:
            self.save()
            return merged
        inc = Incident(uuid.uuid4().hex[:10], at, at, depts, d.incident_type, d.category, d.location,
                       d.cross_street, d.time_out, self._geocode(d, tone_departments) if d.location else None,
                       pages=[page_id], page_text=[d.text], page_starts=[at],
                       units=list(getattr(d, "units", [])), code=getattr(d, "code", ""),
                       tone_departments=list(tone_departments), qualifier=getattr(d, "qualifier", ""))
        with self._lock:
            self.incidents.append(inc)
        self.save()
        return inc

    def reread(self, page_id: str, d: Dispatch, picked: str = "") -> Incident | None:
        """A page read again (a re-run of speech-to-text) with another location: that page's incident, when the new
        reading is better than the one it has, else None. Better: it had no location, or its own was never confirmed (#176)
        and this one is (or reads no less surely). Never a confirmed location for one that is not, nor for another
        confirmed one that reads less surely. The first reading's location stands when it stays (on_page).
        picked: this reading was chosen over the page's other one (sizeup/pagepick.py): the same location now confirmed
        counts, its call type fills an unknown one, and "county" (a county call agrees) beats a surer geocode score;
        still never unconfirmed for confirmed, and only an incident this page alone is on."""
        if not d.location:
            return None
        with self._lock:
            inc = next((i for i in self.incidents if page_id in i.pages), None)
            if inc is None:
                return None
            same = (inc.location or "").strip().lower() == d.location.strip().lower()
            if picked and inc.pages != [page_id]:
                return None                  # (another page is on it too: a second reading never moves it)
            if same and not picked:
                return None
            if picked and inc.incident_type == "Unknown" and d.incident_type != "Unknown":
                inc.incident_type, inc.category = d.incident_type, d.category
                inc.code = inc.code or getattr(d, "code", "")
            was = inc.geo
            g = self._geocode(replace(d, text=" ... ".join(inc.page_text)), list(inc.tone_departments))
            sure = lambda x: bool(x) and x.get("confirmed", True) is not False     # noqa: E731
            if was is not None and sure(was):
                if not sure(g) or (picked != "county" and g.get("confidence", 0) < was.get("confidence", 0)):
                    return inc if same else None
            elif not sure(g) and inc.location and (was is None or g is None or g.get("confidence", 0) < was.get("confidence", 0)):
                return inc if same and picked else None    # nothing says it is better: the first reading stands
            if same and not (sure(g) and not sure(was)):
                return inc                   # (the same place: matched again with what else it says)
            inc.location, inc.geo = d.location, g
            inc.qualifier = getattr(d, "qualifier", "") or ""
            if d.cross_street:
                inc.cross_street = d.cross_street
            for u in getattr(d, "units", []):
                if u not in inc.units:
                    inc.units.append(u)
        self.save()
        return inc

    def _geocode(self, d: Dispatch, tone_departments: list[str]) -> dict | None:
        return self.geocode(d, list(tone_departments)) if self._geo_tones else self.geocode(d)

    def on_traffic(self, t: Traffic, attach: bool = True, save: bool = True) -> Incident | None:
        """Traffic always goes to the loose list (attach is accepted and ignored: nothing files under an incident any
        more). save=False: it is written with the next save (#927: a station's row at its close, saved with its text).
        An id already here is never added twice: that row is updated in place (rows an old file filed under an incident
        too)."""
        with self._lock:                 # (one row per id: the same transmission shown again is updated in place)
            have = next(((i, x) for i in self.incidents for x in i.traffic if x.id == t.id), None) or next(
                ((None, x) for x in self.loose if x.id == t.id), None)
            if have is not None:
                if have[1] is not t:
                    have[1].__dict__.update(t.__dict__)
        if have is not None:
            if save or have[0] is not None:
                self.save()
            return have[0]
        with self._lock:
            self.loose.append(t)
        if save:
            self.save()
        return None

    def retext(self, tid: str, text: str, status: str, confidence: float | None = None,
               model: str = "", at: float | None = None, alt: dict | None = None) -> bool:
        """A re-run of speech-to-text for one transmission or page: new text in place, the old text
        kept in `history` (newest last, up to 5) so it can be compared."""
        at = self.clock() if at is None else at
        hit = False
        with self._lock:
            for t in [t for i in self.incidents for t in i.traffic] + list(self.loose):
                if t.id != tid:
                    continue
                hit = True
                if t.text != text and (t.text or t.status not in ("pending", "remote")):   # (not a first text)
                    hist = list(getattr(t, "history", None) or [])
                    # "model" = the model that wrote the text being replaced ("" = not recorded)
                    hist.append({"text": t.text, "at": at, "model": getattr(t, "model", "") or ""})
                    t.history = hist[-5:]  # type: ignore[attr-defined]
                t.text, t.status, t.model = text, status, model  # type: ignore[attr-defined]
                t.confidence, t.rerun_at = confidence, at  # type: ignore[attr-defined]
                if alt is not None:     # the other engine's text, to compare ("both")
                    t.alt_text, t.alt_model = str(alt.get("text") or ""), str(alt.get("model") or "")  # type: ignore[attr-defined]
            for inc in self.incidents:
                for k, pid in enumerate(inc.pages):
                    if pid == tid and k < len(inc.page_text):
                        inc.page_text[k], hit = text, True
        if hit:
            self.save()
        return hit

    def set_alt(self, tid: str, alt: dict) -> bool:
        """The other engine's text for a transmission ("both"), its own text left as it is."""
        hit = False
        with self._lock:
            for t in [t for i in self.incidents for t in i.traffic] + list(self.loose):
                if t.id == tid:
                    t.alt_text, t.alt_model = str(alt.get("text") or ""), str(alt.get("model") or "")  # type: ignore[attr-defined]
                    hit = True
        if hit:
            self.save()
        return hit

    def close(self, incident_id: str) -> bool:
        with self._lock:
            found = next((inc for inc in self.incidents if inc.id == incident_id), None)
            if found:
                found.status = "closed"
        if found:
            self.save()
        return found is not None

    def state(self) -> dict:
        self.active()  # age out quiet incidents
        with self._lock:
            out = {"incidents": [i.as_dict() for i in reversed(self.incidents)],
                   "loose_traffic": [t.as_dict() for t in list(self.loose)[-300:]]}
        return self._shown(out)

    def _shown(self, out: dict) -> dict:
        """The transcripts as shown (display): pages and traffic, on the copies state() made."""
        fn = self.display
        if fn is None:
            return out
        try:
            for inc in out["incidents"]:
                inc["page_text"] = [fn(t) for t in inc.get("page_text") or []]
                for row in [*inc.get("page_entries", []), *inc.get("traffic", [])]:
                    for k in ("text", "alt_text"):
                        if isinstance(row.get(k), str):
                            row[k] = fn(row[k])
            for row in out["loose_traffic"]:
                for k in ("text", "alt_text"):
                    if isinstance(row.get(k), str):
                        row[k] = fn(row[k])
        except Exception:  # noqa: BLE001 - as stored
            pass
        return out
