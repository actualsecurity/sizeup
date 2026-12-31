"""When did a rig's radio key up on a call (#1482)? One indexed read of the radio log for a call, at most every
KEEP_S, only when a phone with a pick of a rig on it is at, or has just left, a firehouse."""
from __future__ import annotations

import threading

from .. import sourcekeys

KEEP_S = 2.0
BEFORE_S = 90.0          # a transmission this long before the last fix near counts (a crew says so, then rolls)
NEAR_S = 120.0           # ... that fix at most this long before the first one away, else counted from the latter
MARGIN_S = 30.0          # ... and this long after it: first guesses
LEFT_WITHIN_S = 900.0    # a departure counts at most this long after the rig was put on the call


class KeyUps:
    def __init__(self, cad):
        self.cad = cad
        self._lock = threading.Lock()
        self._kept: dict[tuple, tuple[float, float, list]] = {}    # (call, put on) -> (read at, made, [(start, unit)])

    def sql(self) -> tuple[str, list]:
        """A transmission in a radio call the unit opened, on a county fire talkgroup or a fireground channel, not a
        dispatcher's and not a page. `+rig`: by the time, never a walk of every row that has a rig."""
        tgs, fm = self.cad.radiolog._channels()
        tgs, fm = sorted(tgs), sorted(fm - set(self.cad.s.paging))
        sql = ("SELECT start, rig FROM radio_traffic WHERE start >= ? AND start <= ? AND +rig != '' "
               "AND COALESCE(turn, 0) = 0 AND dispatcher = 0 AND tones = '' AND "
               f"((talkgroup IN ({','.join('?' * len(tgs)) or 'NULL'}) AND system IN ('', ?)) "
               f"OR (talkgroup IS NULL AND channel IN ({','.join('?' * len(fm)) or 'NULL'})))")
        return sql, [*tgs, sourcekeys.COUNTY, *fm]

    def call(self, iid: int, assigned: float) -> tuple[float, list]:
        """(when the call was made, its rigs' key-ups until the last one that could count for a rig put on at
        `assigned`)."""
        now, key = self.cad.clock(), (iid, assigned)
        with self._lock:
            got = self._kept.get(key)
            if got is None or not 0 <= now - got[0] < KEEP_S:
                made = self.cad.store.incident(iid)["created_at"]
                sql, args = self.sql()
                rows = [(r["start"], u.strip()) for r in self.cad.store.q(
                    sql, (max(made, assigned - LEFT_WITHIN_S), assigned + LEFT_WITHIN_S + MARGIN_S, *args))
                    for u in r["rig"].split(",")]
                self._kept = {k: v for k, v in self._kept.items() if now - v[0] < KEEP_S}
                got = self._kept[key] = (now, made, rows)
        return got[1], got[2]

    def for_tap(self, made: float, unit: str, tapped: float) -> float | None:
        """For "Responding with the rig" (#1656): the unit's latest transmission from when the call was made up to the
        tap, else its first after it; the same kind of transmission as at a departure. None: none yet."""
        now = self.cad.clock()
        with self._lock:
            got = self._kept.get(("tap", made))
            if got is None or not 0 <= now - got[0] < KEEP_S:
                sql, args = self.sql()
                rows = [(r["start"], u.strip()) for r in self.cad.store.q(sql, (made, now + MARGIN_S, *args))
                        for u in r["rig"].split(",")]
                self._kept = {k: v for k, v in self._kept.items() if now - v[0] < KEEP_S}
                got = self._kept[("tap", made)] = (now, made, rows)
        starts = [start for start, u in got[2] if u == unit]
        return max((s for s in starts if s <= tapped), default=None) or min(starts, default=None)

    def at_departure(self, iid: int, assigned: float, unit: str, left: float,
                     near_at: float | None = None) -> tuple[float | None, float | None]:
        """(seconds from the departure, the first fix away, to the unit's transmission at about that moment, or None;
        the same to its nearest transmission at any time, for the log)."""
        made, rows = self.call(iid, assigned)
        gaps = [start - left for start, u in rows if u == unit]
        near = min(gaps, key=abs) if gaps else None
        since = left - near_at if near_at is not None and 0 <= left - near_at <= NEAR_S else 0.0
        if not made <= left <= assigned + LEFT_WITHIN_S:
            return None, near
        hits = [g for g in gaps if -since - BEFORE_S <= g <= MARGIN_S]
        return (min(hits, key=abs) if hits else None), near

    def any(self, iid: int, assigned: float, unit: str) -> bool:
        return any(u == unit for _, u in self.call(iid, assigned)[1])
