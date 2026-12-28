"""A transmission that missed live, said early on a phone's listen (#1509, docs/mobile-api.md section 5.1): when the next
one on its channel is about to be sent, `coming` names what was keyed before it and has no stream, so the app can hold
that channel and play them in order. Each is ended by its `recording` line or `not_coming`, at the latest HOLD_S after
the later one's key-up.

Nothing is delayed here: the lines go out with the later transmission's. Times are the station's clock but `deadline`
(the hub's). All in the listen's memory, on its own thread."""
from __future__ import annotations

import secrets

from sizeup.sourcekeys import COUNTY

from .talkers import AFTER_S, BEFORE_S

HOLD_S = {COUNTY: 2.5, "mrrs": 8.0}   # per P25 system: from the later one's key-up (no line on any other channel)
MISSED_S = 30.0       # keyed longer before the later one than this: not held for
SAME_S = 1.0          # key-ups closer than this are one
ROW_S = 1.5           # a row keyed this near a key-up is its recording
KEPT = 64             # holds and recordings remembered


def _covers(start: float, until: float, at: float) -> bool:
    return start - BEFORE_S <= at <= max(until, start + AFTER_S)


class Hold:
    __slots__ = ("ref", "channel", "at", "radio_id", "later", "deadline", "open", "keyed", "how")

    def __init__(self, ref: str, channel: str, at: float, radio_id: str, later: str, deadline: float):
        self.ref, self.channel, self.at, self.radio_id, self.later = ref, channel, at, radio_id, later
        self.deadline, self.open = deadline, True
        self.keyed, self.how = 0.0, ""           # the later one's key-up (the hub's clock), how this ended (holdstats.py)


class Holds:
    """One listen's."""

    def __init__(self):
        self.judged: set[str] = set()                  # streams already looked before
        self.held: list[Hold] = []
        self.named: list[tuple] = []                   # (channel, keyed) of the recording lines sent
        self._n = 0
        self._of = secrets.token_hex(6)                # so no two listens share a ref (the phone keeps them over one)

    def open(self) -> list[Hold]:
        return [h for h in self.held if h.open]

    def judge(self, sid: str, st, entries: tuple, streams: list, now: float, after: float, skew: float) -> list[Hold]:
        """The key-ups before stream `sid` that have no stream, when it is first sent: now held. entries: its channel's
        talkers (RemoteLive.heard); streams: (sid, channel, start, until) of every stream known of, sent or not; after:
        nothing over before the listen (the hub's clock)."""
        if sid in self.judged or not st.start:
            return []
        self.judged.add(sid)
        parts = st.channel.split(":")
        hold = HOLD_S.get(parts[1]) if parts[0] == "p25" else None
        if hold is None or st.emergency or now >= st.start + skew + hold:
            return []
        turns = sorted((float(e["talk_since"]), str(e.get("radio_id") or "")) for e in entries
                       if isinstance(e.get("talk_since"), (int, float)))
        own = min((t for t, _ in turns if st.start - BEFORE_S <= t <= st.start + AFTER_S),
                  key=lambda t: abs(t - st.start), default=None)
        before = st.start - BEFORE_S if own is None else own - SAME_S
        others = [(start, until) for other, channel, start, until in streams if other != sid and channel == st.channel]
        previous = max((start for start, _ in others if start < st.start - SAME_S), default=0.0)
        out, last = [], None
        for at, rid in turns:
            if not (max(previous, st.start - MISSED_S) < at < before) or at + skew < after:
                continue
            if last is not None and at - last < SAME_S:
                if out and rid and not out[-1].radio_id:
                    out[-1].radio_id = rid
                continue
            last = at
            if any(_covers(s, u, at) for s, u in others) \
                    or any(h.channel == st.channel and abs(h.at - at) < SAME_S for h in self.held) \
                    or any(c == st.channel and abs(t - at) <= ROW_S for c, t in self.named):
                continue
            self._n += 1
            out.append(Hold(f"{self._of}-{self._n}", st.channel, at, rid, sid, st.start + skew + hold))
            out[-1].keyed = st.start + skew
        self.held = (self.held + out)[-KEPT:]
        return out

    def of_row(self, channel: str, row: dict) -> Hold | None:
        """The hold this row of `channel` is the recording of (over or not)."""
        ids = {x.strip() for x in str(row.get("radio_id") or "").split(",") if x.strip()}
        near = [h for h in self.held if h.channel == channel and abs(row["start"] - h.at) <= ROW_S
                and (not h.radio_id or not ids or h.radio_id in ids)]
        return min(near, key=lambda h: abs(row["start"] - h.at), default=None)

    def recorded(self, channel: str, start: float) -> None:
        self.named = (self.named + [(channel, start)])[-KEPT:]

    def lapsed(self, channels, streams: list, now: float) -> list[Hold]:
        """The open ones to take back now, closed: the channel off the listen, out of time, or its stream came."""
        out = []
        for h in self.open():
            if h.channel not in channels:
                h.how = "channel off"
            elif now >= h.deadline:
                h.how = "out of time"
            elif any(sid != h.later and channel == h.channel and _covers(start, until, h.at)
                     for sid, channel, start, until in streams):
                h.how = "its stream came"
            else:
                continue
            h.open = False
            out.append(h)
        return out

    def next_deadline(self) -> float | None:
        return min((h.deadline for h in self.open()), default=None)

    def forget(self, sids: set) -> None:
        self.judged &= sids
