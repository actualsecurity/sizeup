"""Which free status a rig of ours gets off a call, and when Available turns into At quarters (#1655).

    never went (no responding or on location time,    at quarters, at the release
      nothing heard on the radio since the page)
    went                                              available; at quarters once its radio says so, its device is at its
                                                      firehouse, or by itself Settings > Dispatch's minutes after
    set Available by a person                         stays (before the call: comes back to it)

Ours: the home department's rigs on the main board. Chiefs' cars (no quarters), placeholders and other departments'
units: as before. The decisions take plain values; the reads are all from stored rows.
"""

from __future__ import annotations

from sizeup.cad import profiles
from sizeup.cad.lists import HOME_DEPARTMENT

SCHEMA = "CREATE TABLE IF NOT EXISTS unit_hand (history_id INTEGER PRIMARY KEY)"   # free statuses a person set
SINCE_KEY = "unit_hand_from"             # meta: unit_history rows from then on are in unit_hand
OP = "Back in quarters · auto"
AWAY_S = 3600.0                          # how long a rig that went is still on its way back, with the timer off
WENT_TOO = ("ST", "OA", "CE")            # staging, out at, cancelled en route (manning.py's too)
# what the radio said of a rig that is out, taken or only suggested (status_hints, statushints.py)
HEARD = ("enroute", "onscene", "staging")
CALLED = "called"                        # (statushints.CALLED: only called before another unit's status)
# how a person's answer that releases units was said, before unit_hand: a release, not their "Available"
RELEASED_SAID = (". All other units back", ". Mutual aid returned")


def left_to(went: bool, free: str, quarters: str, before: str, still_out: bool) -> tuple[str, bool]:
    """(the free status a rig gets off a call, is it a person's). free: its Available; quarters: its At quarters ('':
    none, nothing changes); before: the free status a person had set before the call ('': none); still_out: it was on
    its way back from an earlier call when it was put on this one."""
    if went or not quarters:
        return free, False
    if before:
        return before, True
    return (free if still_out else quarters), False


def due(since: float, now: float, back_s: float, arrived: bool, hand: bool, hand_later: bool) -> bool:
    """Is an Available rig of ours, off every call, at quarters now? arrived: its device brought it to its firehouse
    since that release; hand: a person set it Available; hand_later: ... after the release, not by releasing it."""
    if arrived:
        return not hand_later
    return not hand and back_s > 0 and now - since >= back_s


def ours(lists, u: dict) -> bool:
    """u: a units row."""
    row = dict(u, placeholder=lists.placeholder(u["name"]), response=lists.response(u["name"]))
    return (bool(profiles.our_units([row], lists.unit_kinds)) and u["kind"] != "chief"
            and lists.department_of(u["name"]) == HOME_DEPARTMENT)


def heard(rows, uid: int, since: float) -> float | None:
    """When its radio (or 60 Control about it) last said it was responding, on location or staging, since then, whether
    or not that became its status; a dismissed suggestion, or one the transcript no longer says, doesn't count."""
    if not rows("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'status_hints'", ()):
        return None
    return rows(f"SELECT MAX(heard_at) AS at FROM status_hints WHERE unit_id = ? AND heard_at >= ? AND intent IN "
                f"({','.join('?' * len(HEARD))}) AND who != ? AND outcome NOT IN ('dismissed', 'withdrawn')",
                (uid, since, *HEARD, CALLED))[0]["at"]


def went(rows, uid: int, iid: int) -> bool:
    """A responding or on location time on this call, from anybody (the app's answer stamps none), a status of a rig
    that has gone which stamps none, or heard out on the radio since the call was opened."""
    if rows("SELECT 1 FROM assignments WHERE unit_id = ? AND incident_id = ? AND (enroute_at IS NOT NULL OR "
            "onscene_at IS NOT NULL) UNION ALL SELECT 1 FROM unit_history WHERE unit_id = ? AND incident_id = ? "
            f"AND new_status IN ({','.join('?' * len(WENT_TOO))})", (uid, iid, uid, iid, *WENT_TOO)):
        return True
    call = rows("SELECT created_at FROM incidents WHERE id = ?", (iid,))
    return bool(call) and heard(rows, uid, call[0]["created_at"]) is not None


def out_from(rows, lists, uid: int, iid: int, app_ops: tuple) -> bool:
    """Was it already out when it was put on this call: it went to the one before (or was responding, on scene) and has
    not been free since."""
    first = rows("SELECT MIN(id) AS id FROM unit_history WHERE unit_id = ? AND incident_id = ?", (uid, iid))[0]["id"]
    for h in rows("SELECT * FROM unit_history WHERE unit_id = ? AND id < ? ORDER BY id DESC LIMIT 20",
                  (uid, first or 1 << 62)):
        role = lists.role(h["new_status"])
        if role == "free" and not lists.call_bound(h["new_status"]):
            return False
        if (role in ("enroute", "onscene") or h["new_status"] in WENT_TOO) and not h["operator"].endswith(app_ops):
            return True
        if h["incident_id"] not in (None, iid) and went(rows, uid, h["incident_id"]):
            return True
    return False


def before(rows, lists, uid: int, iid: int):
    """The unit_history row of the plain free status it had before it was first put on this call, or None."""
    first = rows("SELECT MIN(id) AS id FROM unit_history WHERE unit_id = ? AND incident_id = ?", (uid, iid))[0]["id"]
    if first is None:
        return None
    for h in rows("SELECT * FROM unit_history WHERE unit_id = ? AND id < ? ORDER BY id DESC LIMIT 20", (uid, first)):
        if lists.role(h["new_status"]) == "free" and not lists.call_bound(h["new_status"]):
            return h
    return None


def is_hand(rows, h, app_ops: tuple, known: dict) -> bool:
    """Did a person set this unit_history row's status (not a release with a close, not automation)? rows(sql, args): the
    read, on the caller's connection. known: history id -> the answer for an older row (it never changes, and finding
    its unit line reads the whole events table)."""
    since = rows("SELECT value FROM meta WHERE key = ?", (SINCE_KEY,))
    if not since or h["at"] >= float(since[0]["value"]):
        if rows("SELECT 1 FROM unit_hand WHERE history_id = ?", (h["id"],)):
            return True
        if since:
            return False
    if h["id"] not in known:
        known[h["id"]] = _said_by_person(rows, h, app_ops)
    return known[h["id"]]


def _said_by_person(rows, h, app_ops: tuple) -> bool:
    """A row from before unit_hand: a person's own status writes a unit line at the same instant; a close writes none
    for the unit."""
    op = h["operator"]
    if op in ("", "sizeup", "automation") or op.endswith(("· auto", *app_ops)):
        return False
    said = rows("SELECT text FROM events WHERE unit_id = ? AND at = ? AND kind = 'status'", (h["unit_id"], h["at"]))
    return any(not r["text"].endswith(RELEASED_SAID) for r in said)
