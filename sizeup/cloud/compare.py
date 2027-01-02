"""The comparison's place on the hub (#1071 H5a): one Copies (sizeup/cloud/copies.py) while a station listens, and what
it asks of the hub. With none let in there is nothing: no thread, no table, no write.

It is made when an admin lets a station in, or (a restart, a takeover) at such a station's first state post, and stopped
when none listens any more. Hub.compare hands it the events: Copies.note() only queues."""

from __future__ import annotations

import threading
import time

from sizeup import channels
from sizeup.cloud.copies import Copies

OUTBOX_S = 30.0              # its oldest event waiting longer: what it hears now comes late
SNAP_S = 5.0                 # one look at a station serves one round of running() (every 10 s, channel by channel)
REPORT_S = 30.0
RETRY_S = 300.0              # it couldn't be made


class Compare:
    def __init__(self, hub, log):
        self.hub, self.log = hub, log
        self._lock = threading.Lock()
        self._own: Copies | None = None          # the one made here (hub.copies: where the events go)
        self._failed: float | None = None
        self._off = False
        self._snaps: dict[str, tuple[float, dict]] = {}      # (the "copies" thread's alone)
        self._report: tuple[float, dict] | None = None
        self._reporting = threading.Lock()

    def check(self) -> None:
        """One Copies while a station listens, none else. Never waits: another look follows with the next post."""
        if not self._lock.acquire(blocking=False):
            return
        try:
            on = not self._off and bool(self.hub.stations.listening())
            if on and self.hub.copies is None and self.hub.app.mdb.may_write():
                now = time.monotonic()
                if self._failed is None or now - self._failed > RETRY_S:
                    self._failed = now
                    self._own = self.hub.copies = Copies(self.hub.app.mdb, self.log, running=self.running,
                                                         stations=self.stations)
                    self._failed = None
            elif not on and self._own is not None:
                c, self._own, self.hub.copies, self._report = self._own, None, None, None
                threading.Thread(target=c.stop, name="copies-stop", daemon=True).start()     # (it writes its counts)
        except Exception as e:  # noqa: BLE001 - a measurement: never in the way of a post or an admin's act
            self.log(f"hub: copies: {type(e).__name__}")
        finally:
            self._lock.release()

    def stop(self) -> None:
        """The hub stops: its counts are written first."""
        with self._lock:
            self._off = True
            c, self._own, self.hub.copies = self._own, None, None
        if c is not None:
            c.stop()

    # -- what Copies asks, on its own thread ---------------------------------------------------------------------------

    def stations(self) -> list[str]:
        """The hub's station and those that listen."""
        reg = self.hub.stations
        on = reg.listening()
        return [*([reg.primary_id()] if on and reg.primary_live() else []), *on]

    def running(self, sid: str, key: str) -> bool | None:
        """Would a transmission on this channel now reach the hub from this station, soon? None: not known."""
        now = time.monotonic()
        at, snap = self._snaps.get(sid, (None, {}))
        if at is None or now - at > SNAP_S:
            try:
                snap = self._look(sid)
            except Exception as e:  # noqa: BLE001 - what can't be read isn't known
                self.log(f"hub: copies: a station's state not read: {type(e).__name__}")
                snap = {}
            if len(self._snaps) > 50:
                self._snaps.clear()
            self._snaps[sid] = (now, snap)
        return snap.get(key)

    def _look(self, sid: str) -> dict[str, bool]:
        """{channel key: does it run it}, a channel it doesn't say left out; {} when its word isn't good now."""
        me, now = self.hub.station(sid), time.time()
        if me is None or sid not in self.stations() or not me.skew_known:
            return {}
        st, tgs_known = me.status, me.talkgroups_reported
        t = me.turn(now)
        if not t["connected"] or not t["jobs"] or not isinstance(st, dict):
            return {}
        ob = st.get("outbox")
        if not isinstance(ob, dict) or not isinstance(ob.get("pending"), int):
            return {}
        if ob["pending"]:
            oldest = ob.get("oldest")
            if not isinstance(oldest, (int, float)) or now - (oldest + me.skew) > OUTBOX_S:
                return {}
        clock = me.clock if isinstance(me.clock, dict) else {}
        if clock.get("synced") is False and clock.get("steered") is not False:
            return {}                            # (not steered, WSL: Copies judges it by how its posts' times move)
        prefs = st["channels"].get("prefs") if isinstance(st.get("channels"), dict) else None
        out: dict[str, bool] = {}
        for key, j in t["jobs"].items():
            runs = j["working"] if j["assigned"] else False
            if runs is None:
                continue
            if runs and key.startswith("p25:"):
                if not tgs_known:
                    continue                     # (its Record switches are from before the hub started)
            elif runs:                           # (an FM or airband channel's Record isn't in turn())
                if not isinstance(prefs, dict):
                    continue
                runs = channels.pref(key.partition(":")[2], prefs)["record"] is True
            out[key] = bool(runs)
        return out

    # -- the admins' table ---------------------------------------------------------------------------------------------

    def report(self) -> dict:
        """GET /api/cad/health/copies: {on, at, stations: [id], rows: Copies.report() of those stations,
        each with its channel's name}; kept REPORT_S."""
        c = self.hub.copies
        if c is None or not hasattr(c, "report"):
            return {"on": False, "stations": [], "rows": []}
        with self._reporting:
            now, got, ids = time.monotonic(), self._report, self.stations()
            if got is not None and now - got[0] < REPORT_S and got[1]["stations"] == ids:
                return got[1]
            rows = []
            for r in c.report():
                r["stations"] = [s for s in r["stations"] if s["station"] in ids]     # (not one that is gone)
                if r["best"] not in ids:
                    r["best"], r["why"] = None, r["why"] if r["best"] is None else ""
                if r["stations"]:
                    rows.append({"name": self.hub._live_name(r["channel"]), **r})
            out = {"on": True, "at": time.time(), "stations": ids, "rows": rows}
            self._report = (now, out)
            return out
