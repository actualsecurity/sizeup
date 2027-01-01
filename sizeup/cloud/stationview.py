"""Each station as Settings > Station > Stations shows it (#1069), the way the STT workers' rows show a worker: online or
not, its build against the hub's ("behind" with since when, like #1032), uptime, CPU / memory / disk, dongles up, outbox
backlog, the live-audio lane, error log lines in the last hour, and the token it came on (own / shared).

The hub feeds it (sizeup/cloud/hub.py): seen() on each request a station's token opened, observe() with each status
it posts, log_lines() with each batch of its logs. Everything is keyed by the AUTHENTICATED id (the token's,
sizeup/cloud/stations.py), never by an id a payload names. A second station refused until multi-station (409
multi_station_off) still gets a row: its state post's status is read for the row only (Hub.handle), nothing else of it
is applied.

In hub.sqlite's meta: since when a station's build has differed from the hub's ("station_behind", written only on a change,
so a hub deploy doesn't restart the clock), and each station's last row ("station_rows", at most every KEEP_S a station, never
at the hub's start): one that hasn't come back since the hub's restart is "offline" since then, not "never". The rest is in
memory. At most STATIONS_MAX ids (the oldest dropped).
"""

from __future__ import annotations

import json
import math
import threading
import time
from collections import deque
from typing import Callable

from sizeup.cloud.health import P25_JOB         # (the dongle job whose state is trunk-recorder's)

META_BEHIND = "station_behind"   # {id: {run, want, since}}: since when its build has differed from the hub's
META_ROWS = "station_rows"       # {id: {seen, via, accepted, at, brief}}: each station's last row, as last saved
KEEP_S = 600.0                   # ... so "last seen" after a hub restart is at most this much too early
BEHIND_AFTER_S = 3600.0          # differing this long: "behind" (the hub passes Health's behind threshold)
ERRORS_S = 3600.0                # error lines counted over this window
ERRORS_MAX = 5000                # ... at most this many kept per station
BATCHES_KEPT = 64                # log batch ids remembered per station (one sent again is counted once)
STATIONS_MAX = 32
ERROR_LEVELS = ("error",)        # logscrub.LEVELS' top level: what the station's log calls an error


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _int(v) -> int:
    return int(v) if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def _d(v) -> dict:
    return v if isinstance(v, dict) else {}


def _s(v, n: int) -> str:
    return str(v)[:n] if isinstance(v, (str, int, float)) and not isinstance(v, bool) else ""


def brief(st: dict, skew: float) -> dict:
    """What a row shows, from a station's status (station-state status; any field may be missing or of another type:
    each is checked). skew: the hub's clock minus the station's, so times come out on the hub's clock."""
    st = _d(st)
    hl, v = _d(st.get("health")), _d(st.get("version"))
    upd = _d(v.get("update"))
    started = _num(hl.get("started"))
    out: dict = {
        "name": _s(st.get("name"), 60),
        # its config's [station] id (what it sends after a restart: the id its token must be for, or one the hub takes
        # as the token's, sizeup/cloud/stations.py aliases)
        "config_id": _s(st.get("config_id"), 64),
        "build": _s(v.get("build"), 40),
        "update": {k: _s(upd.get(k), 80) for k in ("state", "phase", "to") if upd.get(k) is not None},
        "started": started + skew if started is not None else None,
        "host": _s(hl.get("host"), 64),
        **{k: _num(hl.get(k)) for k in ("cpu_pct", "mem_pct", "disk_pct", "temp_c", "load1")},
        "cpus": _int(hl.get("cpus")) or None,
    }
    jobs, rows = _d(hl.get("jobs")), [r for r in st.get("radios") or [] if isinstance(r, dict)] \
        if isinstance(st.get("radios"), list) else []
    sdrs = [d for d in _d(st.get("sdr")).get("sdrs") or [] if isinstance(d, dict)] \
        if isinstance(_d(st.get("sdr")).get("sdrs"), list) else []
    up, down, present = 0, [], 0
    for d in sdrs[:32]:
        if not d.get("present"):
            continue
        present += 1
        job = _s(d.get("mode"), 40) or "Off"
        if job == "Off":
            continue
        js = _d(jobs.get(job)) or (_d(hl.get("recorder")) if job == P25_JOB else {}) or \
            next((r for r in rows if r.get("label") == job), {})
        if js.get("state") == "ok":
            up += 1
        else:
            down.append(f"{_s(d.get('name') or d.get('serial'), 40)}: {job} {_s(js.get('state'), 20) or '?'}")
    out["dongles"] = {"total": len(sdrs), "present": present, "up": up, "down": down[:8]}
    ob, si = _d(st.get("outbox")), _d(st.get("stt_input"))
    oldest, pending = _num(ob.get("oldest")), _int(ob.get("pending"))
    out["outbox"] = {"pending": pending, "oldest": oldest + skew if oldest is not None and pending else None,
                     "stt_waiting": _int(si.get("waiting")), "stt_lag_s": _num(si.get("lag_s"))}
    la = _d(st.get("live_audio"))
    out["live"] = {"on": bool(la) and not la.get("off"), "streams": _int(la.get("streams")),
                   **{k: _int(la.get(k)) for k in ("sent", "failed", "refused_cap", "post_errors")}} if la else None
    caps = st.get("caps")
    out["caps"] = [c[:40] for c in caps if isinstance(c, str)][:16] if isinstance(caps, list) else []
    # (#1112) the incident adapter's log-ons a restart would spend, as the station counts them (None: not said)
    lo = _d(_d(v.get("adapter")).get("logons"))
    out["logons"] = ({"left": _int(lo.get("left")), "of": _int(lo.get("of")), "low": lo.get("low") is True}
                     if _int(lo.get("of")) else None)
    return out


class StationView:
    """The hub's per-station rows. mdb: the hub's MonitorDb (meta "station_behind" and "station_rows" only)."""

    def __init__(self, mdb=None, clock: Callable[[], float] = time.time,
                 behind_after: Callable[[], float] = lambda: BEHIND_AFTER_S):
        self.mdb, self.clock, self.behind_after = mdb, clock, behind_after
        self._st: dict[str, dict] = {}
        self._errs: dict[str, deque] = {}
        self._logs_at: dict[str, float] = {}
        self._batches: dict[str, deque] = {}
        self._kept_at: dict[str, float] = {}     # when each station's row was last saved (or tried)
        self._lock = threading.Lock()

    def _entry(self, sid: str) -> dict:
        e = self._st.get(sid)
        if e is None:
            if len(self._st) >= STATIONS_MAX:
                old = min(self._st, key=lambda k: self._st[k].get("seen") or 0.0)
                self._st.pop(old, None)
                self._errs.pop(old, None)
                self._logs_at.pop(old, None)
                self._batches.pop(old, None)
            e = self._st[sid] = {}
        return e

    def seen(self, sid: str, via: str, accepted: bool = True) -> None:
        """A request this station's token opened (via: "own"). accepted: False for one refused as a second
        station (multi_station_off)."""
        if not sid or via != "own":
            return
        with self._lock:
            e = self._entry(sid)
            e.update(seen=self.clock(), via=via, accepted=accepted)

    def observe(self, sid: str, status: dict, skew: float = 0.0, hub_build: str = "") -> None:
        """A status this station posted (its authenticated id): the row's numbers, and its build against the hub's."""
        if not sid or not isinstance(status, dict):
            return
        b = brief(status, skew if math.isfinite(skew) else 0.0)
        with self._lock:
            e = self._entry(sid)
            e.update(brief=b, at=self.clock())
        self.track_behind(sid, b["build"], hub_build)
        self._keep(sid)

    def _rows(self) -> dict:
        """The saved rows: {} when there are none, or none that can be read."""
        try:
            v = json.loads(self.mdb.get(META_ROWS, "") or "{}") if self.mdb is not None else {}
        except ValueError:
            return {}
        return {k: e for k, e in v.items() if isinstance(e, dict) and _num(e.get("seen")) is not None} \
            if isinstance(v, dict) else {}

    def _put_rows(self, rows: dict) -> None:
        try:
            from sizeup import fence as fence_mod
            with fence_mod.bookkeeping():
                self.mdb.put(META_ROWS, json.dumps(rows, sort_keys=True))
        except Exception:  # noqa: BLE001 - bookkeeping: an older row after a restart, never a failed post
            pass

    def _keep(self, sid: str) -> None:
        """This station's row saved, at most every KEEP_S."""
        now = self.clock()
        with self._lock:
            e = self._st.get(sid) or {}
            if self.mdb is None or not e.get("seen") or now - self._kept_at.get(sid, -1e18) < KEEP_S:
                return
            self._kept_at[sid] = now
            rows = {**self._rows(), sid: dict(e)}
            self._put_rows(dict(sorted(rows.items(), key=lambda x: x[1]["seen"])[-STATIONS_MAX:]))

    def claimed(self, sid: str, config_id: str) -> None:
        """A refused station's status named another id than its token's: only the [station] id it says goes on its row
        (the card shows it beside the token's id), nothing else of that status."""
        if not sid or not isinstance(config_id, str):
            return
        with self._lock:
            e = self._entry(sid)
            e["brief"] = dict(e.get("brief") or {}, config_id=config_id[:64])

    def log_lines(self, sid: str, lines, batch=None) -> None:
        """A batch of its logs ([[ms, unit, level, msg], ...], POST /api/station/logs): its error lines counted, once per
        batch id (a batch sent again after a failed post isn't counted twice)."""
        if not sid or not isinstance(lines, list):
            return
        now = self.clock()
        with self._lock:
            self._entry(sid)                     # (bounded with the rows: STATIONS_MAX)
            self._logs_at[sid] = now
            if isinstance(batch, (str, int)) and not isinstance(batch, bool):
                done = self._batches.setdefault(sid, deque(maxlen=BATCHES_KEPT))
                if batch in done:
                    return
                done.append(batch)
            q = self._errs.setdefault(sid, deque(maxlen=ERRORS_MAX))
            for r in lines:
                if isinstance(r, list) and len(r) == 4 and r[2] in ERROR_LEVELS:
                    t = _num(r[0])
                    if t is not None and now - t / 1000.0 < ERRORS_S:
                        q.append(t / 1000.0)

    def errors(self, sid: str) -> int | None:
        """Error lines in its logs in the last ERRORS_S; None when no logs came from it in that time (shipping off)."""
        now = self.clock()
        with self._lock:
            if now - self._logs_at.get(sid, -1e18) >= ERRORS_S:
                return None
            q = self._errs.get(sid) or deque()
            return sum(1 for t in q if now - t < ERRORS_S)

    # -- behind (#1032's, for a station's build) -------------------------------------------------------------------

    def _saved(self) -> dict:
        if self.mdb is None:
            return {}
        try:
            v = json.loads(self.mdb.get(META_BEHIND, "") or "{}")
        except ValueError:
            return {}
        return v if isinstance(v, dict) else {}

    def track_behind(self, sid: str, running: str, wanted: str) -> None:
        """Since when this station's build has differed from the hub's (kept while the hub moves on; reset when it runs
        the hub's, or another build). Written only on a change (a bookkeeping write: never in the station's way)."""
        if self.mdb is None:
            return
        with self._lock:
            saved = self._saved()
            old = saved.get(sid)
            if not (running and wanted and running != wanted):
                new = None
            elif isinstance(old, dict) and old.get("run") == running and _num(old.get("since")) is not None:
                new = {"run": running, "want": wanted, "since": old["since"]}
            else:
                new = {"run": running, "want": wanted, "since": round(self.clock(), 1)}
            if new == old or (new is None and sid not in saved):
                return
            if new is None:
                saved.pop(sid, None)
            else:
                saved[sid] = new
            saved = dict(list(saved.items())[-STATIONS_MAX:])
            try:
                from sizeup import fence as fence_mod
                with fence_mod.bookkeeping():
                    self.mdb.put(META_BEHIND, json.dumps(saved, sort_keys=True))
            except Exception:  # noqa: BLE001 - bookkeeping: the row says "behind" a little later, never a failed post
                pass

    def behind_of(self, sid: str, running: str, wanted: str) -> dict | None:
        """{running, wanted, since, for_s} once its build has differed from the hub's for over behind_after()."""
        if not (running and wanted and running != wanted):
            return None
        e = self._saved().get(sid)
        if not isinstance(e, dict) or e.get("run") != running or _num(e.get("since")) is None:
            return None
        for_s = self.clock() - e["since"]
        if for_s <= self.behind_after():
            return None
        return {"running": running, "wanted": wanted, "since": e["since"], "for_s": round(for_s)}

    # -- the row -----------------------------------------------------------------------------------------------------

    def row(self, sid: str, hub_build: str = "") -> dict:
        """What the card shows for one station: {seen, via, accepted, at, ...brief, behind, errors_1h}. Not seen since the
        hub started: its saved row, without what goes on counting (uptime, the outbox's age). {} for an id never seen."""
        with self._lock:
            e = dict(self._st.get(sid) or {})
        kept = not (e.get("seen") or e.get("at"))
        if kept:
            e = {**self._rows().get(sid, {}), **e}
        if not e:
            return {}
        b = _d(e.pop("brief", None))
        out = {**e, **b, "hub_build": hub_build, "errors_1h": self.errors(sid)}
        if b.get("started") is not None and not kept:
            out["uptime_s"] = max(0, round(self.clock() - b["started"]))
        if _d(b.get("outbox")).get("oldest") is not None and not kept:
            out["outbox"] = dict(b["outbox"], age_s=max(0, round(self.clock() - b["outbox"]["oldest"])))
        if (bh := self.behind_of(sid, b.get("build") or "", hub_build)) is not None:
            out["behind"] = bh
        return out

    def forget(self, sid: str) -> None:
        """A station deleted (#1113): its row (the saved one too), error count and behind clock gone."""
        with self._lock:
            for d in (self._st, self._errs, self._logs_at, self._batches, self._kept_at):
                d.pop(sid, None)
            rows = self._rows()
            if rows.pop(sid, None) is not None:
                self._put_rows(rows)
            saved = self._saved()
            if sid in saved:
                saved.pop(sid)
                try:
                    from sizeup import fence as fence_mod
                    with fence_mod.bookkeeping():
                        self.mdb.put(META_BEHIND, json.dumps(saved, sort_keys=True))
                except Exception:  # noqa: BLE001 - bookkeeping: an id no one posts as is never shown
                    pass
