"""One station's state on the hub (#1071 H1): everything the hub knows of a station, apart from every other's. Hub keeps
one StationState per station id (Hub.station(id), Hub.station_states()); its own status, last_seen, epoch, jobs ... are the
primary's, the one station it takes until multi-station (sizeup/cloud/stations.py). A station refused until then
(multi_station_off) has one too, from its state posts, for display only: never "seen", no cursor, no jobs.

turn(): what the update turns read (one station updates at a time, #1618), agreed on #1071. Times are the hub's clock,
epoch seconds. What isn't known is null: a reader must never take null for "working", "idle" or "not updating".

    id, primary, connected, last_seen, last_state, build, boot_id, proc
    reported    False until this hub process has had a state post from it
    jobs        {channel key: {assigned, working, why}}: fm:<label>, airband:<label>, p25:<system>:<tg>, and
                p25:<system> for a control channel. working is the decision of the coverage alerts (health.py job_lost,
                system_lost), and False while its alert is still on; a quiet channel works. Null as a whole before a
                status has come
    dongles     {name: {ok, why}}; one that is Off is null (nothing says whether it would run). Null before a status
    update      {active, state, phase, to, from, hold, failed, began, ended, result}, from the station's updater; kept in
                hub.sqlite, so a takeover in the middle of a switch still knows of it
    busy        [{what, key}] a restart would cut off now, [] nothing, null not known (an older station)

A status older than the hub's offline time says nothing about now: working, ok and busy are null then."""

from __future__ import annotations

import json
import math
import time
from collections import OrderedDict

from sizeup import sourcekeys
from sizeup.cloud import health

# the updater's states (sizeup/cloud/autoupdate.py): an attempt under way or not. "waiting" is an older updater's, which
# switches by itself; "deferred" is staged and waiting for its moment, nothing being switched. Any other: not known
ACTIVE = {"updating": True, "waiting": True, "current": False, "behind": False, "deferred": False, "failed": False,
          "paused": False, "failed-before": False}
# last.result: how the attempt went; "none": it never switched
RESULTS = {"ok": "ok", "rolled back": "rolled_back", "rolled back by hand": "rolled_back", "rollback failed": "failed",
           **dict.fromkeys(("refused", "no fetch", "preflight failed", "build failed", "build failed, will retry",
                            "adapter not built", "no runtime change"), "none")}
SAME_SWITCH_S = 5.0          # an attempt's switch_at this close to the switch seen under way: that switch


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _d(v) -> dict:
    return v if isinstance(v, dict) else {}


def _rows(v) -> list[dict]:
    return [r for r in v if isinstance(r, dict)] if isinstance(v, list) else []


def _s(v, n: int = 80) -> str | None:
    return v[:n] if isinstance(v, str) else None


class StationState:
    def __init__(self, hub, sid: str, jobs, live, cutoff):
        """jobs, live, cutoff: its own Jobs, RemoteLive (hub.py) and CutOff."""
        self.hub, self.id = hub, sid
        self.deleted = False                     # its entry deleted (#1113): in no list any more
        self.jobs, self.live, self.cutoff = jobs, live, cutoff
        self.last_seen: float | None = None
        self.last_state: float | None = None     # its last state post (station health: "silent")
        self.status_at: float | None = None      # ... the last one with its status (the catch-up's word on whisper)
        self.polling = 0
        self.status: dict | None = None          # its last report (state "status")
        self.status_refused: dict | None = None  # the latest status left out for its shape ({at, why, n, since})
        self.live_refused: dict | None = None    # ... and talker / page going out
        # its talkgroup rows; after a restart or a takeover the last ones it sent, until it reports (#1248)
        self.talkgroups: list[dict] = []
        self.talkgroups_reported = False         # it has sent its rows to this process
        self._kept = ""                          # ... the rows as written to hub.sqlite
        self.skew = 0.0                          # hub clock - station clock (s)
        self.boot_id = ""                        # its machine's boot, as its last state post said (#795, #927)
        self.proc = ""                           # its sizeup process (#927: a new one = sizeup started again)
        self.errors, self.last_error = 0, ""
        self.epoch, self.seq = "", 0             # its outbox's cursor: the events applied so far
        self._failed: tuple[str, int, int] = ("", 0, 0)   # (epoch, seq, tries) of a source_event that failed to apply
        # the events it couldn't apply lately, {(epoch, seq): {seq, type, reason, error}}: listed again on a retry
        self._rejections: OrderedDict[tuple[str, int], dict] = OrderedDict()
        self.chan_push = {"busy": False, "at": 0.0, "error": "", "again": False}     # HubApp.channels_check
        # its updater's last word: {u: the fields turn() reads as it said them, skew: the clock's then, cut: [began,
        # ended] of a switch seen under way that no attempt has reported on (hub time)}
        self.update: dict = {}
        self.update_kept = True                  # ... as written to hub.sqlite

    def connected(self, offline_s: float) -> bool:
        return self.polling > 0 or (self.last_seen is not None and time.time() - self.last_seen < offline_s)

    # -- its updater -------------------------------------------------------------------------------------------------

    def take_update(self, status: dict) -> None:
        """A status' version.update. Its times go by the skew of the post that said them first, so a clock put right
        later moves nothing."""
        raw = _d(_d(status.get("version")).get("update"))
        last, hold = _d(raw.get("last")), _d(raw.get("hold"))
        u = {"since": _num(raw.get("since")), **{k: _s(raw.get(k)) for k in ("state", "phase", "to", "from")},
             "last": {"result": _s(last.get("result")),
                      **{k: _num(last.get(k)) for k in ("at", "switch_at", "seconds", "staged_s", "waited_s")}},
             "hold": {"phase": _s(hold.get("phase")), "why": _s(hold.get("why"), 200), "since": _num(hold.get("since")),
                      "until": _num(hold.get("until"))} if hold else None,
             "failed": {str(k)[:80]: {"at": _num(v.get("at")), "why": _s(v.get("why"), 300)}
                        for k, v in list(_d(raw.get("failed")).items())[:20] if isinstance(v, dict)}}
        if u != self.update.get("u"):
            self.update, self.update_kept = {"u": u, "skew": self.skew, "cut": self._cut(u)}, False

    def _cut(self, u: dict) -> list | None:
        """A switch the hub saw under way and that the station's updater came back from without a result (its whole PC
        restarted: `last` is still the attempt before): [began, ended], until an attempt says more."""
        was, skew = _d(self.update.get("u")), float(self.update.get("skew") or 0.0)
        cut = [was["since"] + skew, None] if health.switching(was) else self.update.get("cut")
        if cut is None or health.switching(u):
            return None
        began, at = health.switch_began(u, u["last"]), u["last"]["at"]
        if (began is not None and began + self.skew >= cut[0] - SAME_SWITCH_S) or \
                (at is not None and at + self.skew > cut[0]):
            return None                          # (that attempt's own result, or a later one's)
        if cut[1] is None and u["since"] is not None and u["state"] != "updating":
            cut = [cut[0], u["since"] + self.skew]
        return cut

    def load_update(self, raw: str) -> None:
        try:
            d = json.loads(raw) if raw else {}
        except ValueError:
            return
        if isinstance(d, dict) and all(isinstance(_d(d.get("u")).get(k), dict) for k in ("last", "failed")):
            self.update = d

    def _update_view(self) -> dict:
        u, skew = _d(self.update.get("u")), float(self.update.get("skew") or 0.0)
        last, hold = _d(u.get("last")), u.get("hold")

        def at(t):
            return t + skew if t is not None else None
        state = u.get("state")
        began, ended, result = health.switch_began(u, last), None, None
        if state != "updating":
            result = RESULTS.get(last.get("result"))
            ended = health.switch_ended(last) if began is not None else None
        began, ended = at(began), at(ended)
        if (cut := self.update.get("cut")) is not None:
            (began, ended), result = cut, None
        return {"active": ACTIVE.get(state), "state": state, "phase": u.get("phase") if state == "updating" else None,
                "to": u.get("to"), "from": u.get("from"),
                "hold": dict(hold, since=at(hold["since"]), until=at(hold["until"])) if hold else None,
                "failed": {k: dict(v, at=at(v["at"])) for k, v in u["failed"].items()} if u else None,
                "began": began, "ended": ended, "result": result}

    # -- its turn ----------------------------------------------------------------------------------------------------

    def turn(self, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        st = self.status if isinstance(self.status, dict) else None
        primary = self.hub.is_primary(self)
        out = {"id": self.id, "primary": primary,
               "connected": self.connected(self.hub.offline_s), "last_seen": self.last_seen,
               "last_state": self.last_state, "build": _s(_d(_d(st).get("version")).get("build"), 40) or None,
               "boot_id": self.boot_id or None, "proc": self.proc or None, "reported": self.last_state is not None,
               "jobs": None, "dongles": None, "update": self._update_view(), "busy": None}
        if st is None:
            return out
        try:
            out["jobs"], out["dongles"] = self._jobs(st, now, primary)
            out["busy"] = self._busy(st)
        except Exception as e:  # noqa: BLE001 - a status it can't read says nothing (never "working")
            out.update(jobs=None, dongles=None, busy=None)
            self.hub.log(f"hub: station {self.id}: its turn not read: {type(e).__name__}")
            return out
        old = now - (self.status_at or 0.0)
        if old >= self.hub.offline_s:
            why = f"no report for {round(old)} s" if self.status_at else "no report"
            for j in out["jobs"].values():
                j.update(working=None, why=why)
            for d in out["dongles"].values():
                d.update(ok=None, why=why)
            out["busy"] = None
        return out

    def _jobs(self, st: dict, now: float, primary: bool) -> tuple[dict, dict]:
        snow = now - self.skew
        m = health.coverage_model(st, self.skew, snow)
        hl, rec = _d(st.get("health")), m["processes"]["recorder"]
        hl_jobs, have = _d(hl.get("jobs")), health.station_jobs(m)
        mon = self.hub.health_ if primary else None        # (Health judges the primary's; its alerts are of its jobs)
        if mon is not None:
            trunk = mon.trunk_now(st, now)
        else:                                              # (no gaps learned for it: a lost control channel only)
            up = rec and rec.get("expected") and rec.get("state") == "ok"
            trunk = health.cc_lost(health._cc_model(rec, self.skew, snow)) if up else None

        def row(assigned: bool, lost, alert: str) -> dict:
            if not assigned:
                return {"assigned": False, "working": False, "why": "off"}
            a = mon.active.get(alert) if mon is not None else None
            if lost is None and a is not None:             # (running again, its alert not cleared yet: both say down)
                lost = (f"{a.get('cause') or 'down'}: back, not settled",)
            return {"assigned": True, "working": lost is None, "why": lost[0] if lost else ""}
        out: dict[str, dict] = {}
        systems: dict[str, dict] = {}
        p25row = any(c["label"] == health.P25_JOB for c in m["channels"])
        if rec is not None or p25row or health.P25_JOB in have:
            lost = health.job_lost(m, health.P25_JOB, rec, trunk, hl_jobs)
            if lost is None and (own := m["p25"].get(sourcekeys.COUNTY)) is not None:
                lost = health.system_lost(own)
            systems[sourcekeys.COUNTY] = row(health.P25_JOB in have or bool(rec and rec.get("expected")), lost,
                                             f"cover:{health.P25_JOB}")
        for r in _rows(st.get("p25_systems")):
            name = str(r.get("name") or "")[:40]
            if not name:
                continue
            assigned, s = any(j.get("sdr") for j in _rows(r.get("jobs"))), m["p25"].get(name)
            lost = health.system_lost(s) if s else None
            if assigned and (s is None or lost is None and not s["signal"] and r.get("state") != "ok"):
                # held by another app, under a reception test, an older station that doesn't say: not judged
                systems[name] = {"assigned": True, "working": None, "why": "not said"}
            else:
                systems[name] = row(assigned, lost, f"p25down:{s['label']}" if s else "")
        out.update({f"p25:{name}": r for name, r in systems.items()})
        for t in _rows(self.talkgroups):
            name = str(t.get("system") or sourcekeys.COUNTY)[:40]
            if name in systems and isinstance(t.get("tg"), int):
                out[f"p25:{name}:{t['tg']}"] = dict(systems[name]) if t.get("record") is not False else \
                    {"assigned": False, "working": False, "why": "Record off"}
        rows = _rows(st.get("radios"))
        by = {f.get("label"): r["label"] for r in rows if r.get("am") and r.get("label") in have     # (one airband dongle
              for f in _rows(r.get("freqs")) if not f.get("elsewhere")}                         # on several channels)
        for r in rows:
            if (key := self._key(r)) and not key.startswith("p25:"):
                job = r["label"] if r["label"] in have else by.get(r["label"], r["label"])
                out[key] = row(job in have, health.job_lost(m, job, rec, None, hl_jobs), f"cover:{job}")
        return out, self._dongles(m)

    @staticmethod
    def _dongles(m: dict) -> dict:
        out: dict[str, dict] = {}
        for d in m["dongles"]:
            if not d["present"]:
                ok, why = False, "gone"
            elif d["noaudio"]:
                ok, why = False, "no audio"
            elif d["ambiguous"] or any(x["serial"] == d["serial"] for x in m["duplicates"]):
                ok, why = False, "its serial is on two dongles"
            elif d["held_by"]:
                ok, why = None, f"held by {health._app(d['held_by'])}"
            elif d["job"] == "Off" or not d["state"]:
                ok, why = None, "off" if d["job"] == "Off" else f"{d['job']}: not said"
            else:
                ok, why = d["running"], "" if d["running"] else f"{d['job']}: {d['state']}"
            name = d["name"] if d["name"] not in out else f"{d['name']} ({d['serial']})"
            out[name] = {"ok": ok, "why": why}
        return out

    @staticmethod
    def _key(r: dict) -> str:
        """A radio row's channel key; "" for a row that is no channel (STT, the voice)."""
        label = r.get("label")
        if not label or label in health.NOT_CHANNELS:
            return ""
        if r.get("system") or label == health.P25_JOB:
            return f"p25:{r.get('system') or sourcekeys.COUNTY}"
        return f"airband:{label}" if r.get("am") else f"fm:{label}" if r.get("mhz") else ""

    def _busy(self, st: dict) -> list[dict] | None:
        """status.hold.hard (stationmode.py station_hold, and a page still in its outbox), one entry per channel where it
        names some."""
        hard = _d(st.get("hold")).get("hard")
        if not isinstance(hard, list) or not all(isinstance(x, str) for x in hard):
            return None
        keys = {r["label"]: k for r in _rows(st.get("radios")) if (k := self._key(r))}
        out = []
        for text in hard:
            what = next((p for p in ("page on ", "carrier open on ") if text.startswith(p)), None)
            names = text[len(what):].split(", ") if what else []
            out += [{"what": (what + n)[:200], "key": keys.get(n)} for n in names] or [{"what": text[:200], "key": None}]
        return out
