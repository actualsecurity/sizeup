"""When did a rig's radio key up on a call (#1482)? One indexed read of the radio log for a call, at most every
KEEP_S, only when a phone with a pick of a rig on it is at, or has just left, a firehouse."""
from __future__ import annotations

import threading

from .. import sourcekeys

KEEP_S = 2.0
MARGIN_S = 30.0          # either side of the stretch in which the phone is known to have left: a first guess
BLIND_S = 60.0           # ... that stretch with no fix near the firehouse before the first one away
LEFT_WITHIN_S = 900.0    # a departure counts at most this long after the call was made


class KeyUps:
    def __init__(self, cad):
        self.cad = cad
        self._lock = threading.Lock()
        self._kept: dict[int, tuple[float, float, list]] = {}      # call -> (read at, made, [(start, unit)])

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

    def call(self, iid: int) -> tuple[float, list]:
        """(when the call was made, its rigs' key-ups from then until the last one that could count)."""
        now = self.cad.clock()
        with self._lock:
            got = self._kept.get(iid)
            if got is None or not 0 <= now - got[0] < KEEP_S:
                made = self.cad.store.incident(iid)["created_at"]
                sql, args = self.sql()
                rows = [(r["start"], u.strip()) for r in self.cad.store.q(
                    sql, (made, made + LEFT_WITHIN_S + MARGIN_S, *args)) for u in r["rig"].split(",")]
                self._kept = {k: v for k, v in self._kept.items() if now - v[0] < KEEP_S}
                got = self._kept[iid] = (now, made, rows)
        return got[1], got[2]

    def at_departure(self, iid: int, unit: str, near: float | None, left: float) -> float | None:
        """Seconds from the departure (the first fix away) to the unit's transmission at about that moment, else None.
        near: the last fix near the firehouse before it, None when there was none."""
        made, rows = self.call(iid)
        if not made <= left <= made + LEFT_WITHIN_S:
            return None
        lo = (left - BLIND_S if near is None else near) - MARGIN_S
        hits = [start - left for start, u in rows if u == unit and lo <= start <= left + MARGIN_S]
        return min(hits, key=abs) if hits else None

    def any(self, iid: int, unit: str) -> bool:
        return any(u == unit for _, u in self.call(iid)[1])
