"""Was a rig back in quarters after it cleared a call? Read from its unit_history rows. Only reads."""
from __future__ import annotations

from sizeup.cad.mapview import QUARTERS_GRACE_S
from sizeup.cad.store import APP_OPS


def back_in_quarters(history: list[dict], call: int, cleared_at: float, closed_at: float | None, quarters: str,
                     lists) -> float | None:
    """When it was back after clearing this call; None: nothing says so. history: the unit's {new_status, at, incident_id,
    operator}, oldest first. The in-quarters status does not say it within QUARTERS_GRACE_S of the clear or of the
    call's close (the release itself: the rig is still on the road, #453), nor as the app's own word. One undone by a
    later status that has it out again was a slip; in service afterwards, another call or out of service was not."""
    back = None
    for r in history:
        if r["at"] < cleared_at:
            continue
        if r["new_status"] == quarters:
            released = r["at"] - cleared_at <= QUARTERS_GRACE_S \
                or closed_at is not None and abs(r["at"] - closed_at) <= QUARTERS_GRACE_S
            if back is None and not released and not r["operator"].endswith(APP_OPS):
                back = r["at"]
        elif back is not None:
            role = lists.role(r["new_status"])
            if role == "oos" or r["incident_id"] not in (None, call):
                break                                   # moved on from there: it was back
            if role != "free":
                back = None                             # corrected: still out
    return back
