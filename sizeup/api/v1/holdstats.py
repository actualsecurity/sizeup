"""How the holds said on listens (missed.py) end, counted for the hub log (#1509): whether a channel is held for
nothing, and how long. Once per transmission, however many listen: counted by channel and time, never logged by them.

The listens only add to a list (put); the rest happens in tick(), on the listens' own housekeeping."""
from __future__ import annotations

from collections import deque

from sizeup.sourcekeys import COUNTY

from .missed import SAME_S

WINDOW_S = 900.0                  # a log line at most this often
SETTLE_S = 90.0                   # a transmission is counted when no listen can still say anything of it
ENDS = ("recording named", "its stream came", "no audio", "out of time", "channel off", "listen left")   # the best one first
KEPT = 2000                       # seconds kept for the median and 95 % of each; streams and holds remembered as counted


def _name(system: str) -> str:
    return "county" if system == COUNTY else system


class _Sum:
    """Counts and seconds: of one window, or since the start."""

    def __init__(self):
        self.streams: dict[str, list] = {}              # system -> [streams first sent, of which with a hold]
        self.ends: dict[tuple, list] = {}               # (system, end) -> [count, the last KEPT seconds, max]

    def stream(self, system: str, held: bool) -> None:
        got = self.streams.setdefault(system, [0, 0])
        got[0] += 1
        got[1] += held

    def end(self, system: str, how: str, seconds: float | None) -> None:
        got = self.ends.setdefault((system, how), [0, deque(maxlen=KEPT), 0.0])
        got[0] += 1
        if seconds is not None:
            got[1].append(seconds)
            got[2] = max(got[2], seconds)

    def text(self) -> str:
        def said(system: str, how: str) -> str:
            got = self.ends.get((system, how))
            if not got:
                return ""
            s = sorted(got[1])
            if not s:
                return f"{how} {got[0]}"
            return f"{how} {got[0]} ({s[len(s) // 2]:.1f}/{s[min(len(s) - 1, int(len(s) * .95))]:.1f}/{got[2]:.1f} s)"
        out = []
        for system in sorted({*self.streams, *(k[0] for k in self.ends)}):
            streams, held = self.streams.get(system, (0, 0))
            ends = [x for how in (*ENDS, "recording after time ran out") if (x := said(system, how))]
            out.append(f"{_name(system)}: {streams} streams, {held} with a hold" + (": " + ", ".join(ends) if ends else ""))
        return "; ".join(out)


class Tally:
    def __init__(self):
        self._in: deque = deque(maxlen=20000)
        self._streams: dict[str, list] = {}             # sid -> [system, held, first told]
        self._holds: list[dict] = []
        self._counted: deque = deque(maxlen=KEPT)       # sids already counted
        self._done: deque = deque(maxlen=KEPT)          # (channel, at) of the holds already counted
        self.total, self._window = _Sum(), _Sum()
        self._logged: float | None = None

    def put(self, *event) -> None:
        """("stream", system, sid, held) | ("held", channel, at) | ("end", channel, at, how, seconds) |
        ("late", channel, at, seconds): safe from any thread, and nothing is worked out here."""
        self._in.append(event)

    def _hold(self, channel: str, at: float, now: float) -> dict | None:
        """Its entry, else a new one; None: counted already, what is said of it now is dropped."""
        if any(c == channel and abs(t - at) < SAME_S for c, t in self._done):
            return None
        for h in self._holds:
            if h["channel"] == channel and abs(h["at"] - at) < SAME_S:
                return h
        h = {"channel": channel, "at": at, "how": "listen left", "seconds": None, "late": None, "told": now}
        self._holds.append(h)
        return h

    def tick(self, now: float, log) -> None:
        while self._in:
            kind, *event = self._in.popleft()
            if kind == "stream":
                system, sid, held = event
                if sid not in self._counted:
                    got = self._streams.setdefault(sid, [system, False, now])
                    got[1] = got[1] or held
            elif kind == "held":
                self._hold(*event, now)
            elif kind == "late":
                channel, at, seconds = event
                if h := self._hold(channel, at, now):
                    h["late"] = seconds if h["late"] is None else min(h["late"], seconds)
            else:
                channel, at, how, seconds = event
                h = self._hold(channel, at, now)
                if h and ENDS.index(how) < ENDS.index(h["how"]):    # the listen that fared best speaks for it
                    h["how"], h["seconds"] = how, seconds
        for sid in [s for s, v in self._streams.items() if now - v[2] >= SETTLE_S]:
            system, held, _ = self._streams.pop(sid)
            self._counted.append(sid)
            for s in (self.total, self._window):
                s.stream(system, held)
        for h in [h for h in self._holds if now - h["told"] >= SETTLE_S]:
            self._holds.remove(h)
            self._done.append((h["channel"], h["at"]))
            system = h["channel"].split(":")[1]
            for s in (self.total, self._window):
                s.end(system, h["how"], h["seconds"])
                if h["how"] == "out of time" and h["late"] is not None:
                    s.end(system, "recording after time ran out", h["late"])
        if self._logged is None:
            self._logged = now
        elif now - self._logged >= WINDOW_S and (self._window.streams or self._window.ends):
            log(f"api v1: listen holds, last {round((now - self._logged) / 60)} min: {self._window.text()} | "
                f"since start: {self.total.text()}")
            self._window, self._logged = _Sum(), now
