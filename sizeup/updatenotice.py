"""The "update coming" notice on every console (the admin, 2026-12-03: tell people before a deploy, don't let a dropped
connection be the news). Warn only: nothing here holds, delays or changes a handover (sizeup/handoff.py).

    soon   a new task is starting beside the leader (a deploy, a memwatch planned handover, an ECS replacement): it
           takes over in about a minute. The consoles: "sizeup will update in about a minute ..."
    now    this leader drains (SIGTERM): the last push says so before the streams end. "sizeup is updating ..."
    (none) nothing coming; after a "now" the next state (the new task's) has none: the consoles say "Updated", and the
           new build's chip and safe reload follow (sizeup/web/static/stale-tab.js, #1042)

The signal (measured 2026-11-23..12-03, 37 handovers in /ecs/sizeup-hub): a standby task's supervisor starts a median 64 s
(52-105 s) before it takes over; its app is warm a median 44 s before. So the standby announces itself from its first
second: its supervisor writes a beacon beside the lock every BEACON_S,

    s3://<LITESTREAM_BUCKET>/<LITESTREAM_PATH>/standby.json   {"holder", "build", "role", "at": <unix s>}

and the serving leader's app reads it every POLL_S (the task role's "backups" policy already allows both on the bucket's
every key: no IAM change). The beacon is never the lock and never read by the handover; the standby stops writing it
the moment it stops standing by.

Cleared, with no "Updated": a beacon not written for FRESH_S (the standby went away: a deploy rolled back or stopped), or
SOON_MAX_S after this holder was first seen with no handover (a standby that never takes over). A memwatch planned
handover (sizeup/cloud/memwatch.py) says "soon" as it asks ECS for the new task (planned()): its beacon follows ~40 s
later and speaks from then on; with none in PLANNED_MAX_S, or a "gone", it clears. Standbys are kept per holder (two
writing the one key in turn: a "gone" ends only its own).
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Callable
from sizeup.logerr import kind as errkind

KEY = "standby.json"
BEACON_S = 5.0            # the standby writes its beacon this often
POLL_S = 5.0              # the leader reads it this often
FRESH_S = 20.0            # a beacon older than this: its task is gone (no handover after all)
SOON_MAX_S = 300.0        # "soon" at most this long without a handover
PLANNED_MAX_S = 180.0     # a planned handover's "soon" with no standby beacon at all: at most this long


def _log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


class Notice:
    """What the consoles are told (current() goes into the CAD state push as "update"). Thread-safe; clock: wall
    seconds (the beacon's "at" is another task's wall clock: Amazon Time Sync keeps them well under a second apart).
    Standbys are kept per holder: two of them writing the one key in turn (ECS replacing a failed one) never flicker
    the notice, and a "gone" ends only its own holder's."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self._mu = threading.Lock()
        self._first: dict[str, float] = {}    # standby holder -> when this leader first saw it (or the planned time)
        self._seen: dict[str, float] = {}     # standby holder -> its newest fresh beacon's "at"
        self._planned: float | None = None    # a memwatch planned handover asked at, no standby seen since
        self._now: float | None = None        # draining since

    def beacon(self, doc: dict | None, me: str) -> None:
        """The standby beacon as read (None: none there). A fresh one of another task: soon (at most SOON_MAX_S after
        that holder was first seen); its "gone": that holder's ends (and a planned handover's, if no standby took it)."""
        now = self.clock()
        if not isinstance(doc, dict):
            return
        h, role = str(doc.get("holder") or ""), doc.get("role")
        try:
            at = float(doc.get("at") or 0)
        except (TypeError, ValueError):
            at = 0.0
        if not h or h == me or now - at > FRESH_S:
            return                                # ours, or old (the key keeps its last write for good): not news
        with self._mu:
            if role in ("starting", "standby"):
                self._seen[h] = at
                if h not in self._first:
                    self._first[h] = self._planned if self._planned is not None else now
                self._planned = None              # the planned handover's standby (or another): it speaks from here
            elif role == "gone":
                self._seen.pop(h, None)
                if self._planned is not None and at >= self._planned:
                    self._planned = None          # a standby went away since: nothing behind a planned "soon" either
            self._first = {k: t for k, t in self._first.items() if now - t <= 3600}

    def planned(self) -> None:
        """A planned handover was just asked for (memwatch): soon, until a standby shows (its beacon then speaks), one
        goes away, or PLANNED_MAX_S passes with none."""
        with self._mu:
            self._planned = self.clock()

    def draining(self) -> None:
        """This leader drains: now."""
        with self._mu:
            self._now = self._now or self.clock()

    def current(self) -> dict | None:
        """{"state": "soon" | "now", "since": <unix s>} or None."""
        now = self.clock()
        with self._mu:
            if self._now is not None:
                return {"state": "now", "since": round(self._now)}
            self._seen = {h: at for h, at in self._seen.items() if now - at <= FRESH_S}
            since = [self._first[h] for h in self._seen if h in self._first and now - self._first[h] <= SOON_MAX_S]
            if self._planned is not None:
                if now - self._planned <= PLANNED_MAX_S:
                    since.append(self._planned)
                else:
                    self._planned = None
            return {"state": "soon", "since": round(min(since))} if since else None


def _obj(env=None):
    """The beacon's S3 object (None without LITESTREAM_BUCKET: a station, a Mac, a test)."""
    env = os.environ if env is None else env
    bucket = env.get("LITESTREAM_BUCKET", "").strip()
    if not bucket:
        return None
    from sizeup.leaderlock import S3Object
    prefix = (env.get("LITESTREAM_PATH", "").strip() or "sizeup-hub").strip("/")
    return S3Object(bucket, f"{prefix}/{KEY}", env.get("LITESTREAM_REGION", "").strip())


def _put(obj, doc: dict) -> None:
    """An unconditional PUT (S3Object.put allows only conditional ones: the lock's)."""
    from sizeup.leaderlock import LockError
    body = json.dumps(doc, separators=(",", ":"), sort_keys=True).encode()
    status, _h, _d = obj._call("PUT", {"Content-Type": "application/json", "Content-Length": str(len(body))}, body)
    if status != 200:
        raise LockError(f"S3 PUT {obj.key}: {status}")


def run_beacon(role: Callable[[], str], holder: str, build: str, stop: threading.Event, obj=None,
               every_s: float = BEACON_S, log: Callable[[str], None] = _log) -> None:
    """The standby's side (started by sizeup/handoff.py main, reading only sup.role): the beacon every every_s while
    the role is "starting" or "standby"; the moment it is anything else, one last write saying so (the leader stops
    announcing at once, not FRESH_S later), then nothing more. Never raises."""
    obj = obj if obj is not None else _obj()
    if obj is None:
        return
    said = False
    while True:
        r = role()
        standing = r in ("starting", "standby") and not stop.is_set()
        try:
            _put(obj, {"holder": holder, "build": build, "role": r if standing else "gone", "at": round(time.time(), 3)})
        except Exception as e:  # noqa: BLE001 - a notice never touches the handover
            if not said:
                said = True
                log(f"update notice: the standby beacon wasn't written ({errkind(e)})")
        if not standing:
            return
        stop.wait(every_s)


def own_holder(env=None) -> str:
    """This task's lock holder, as its supervisor wrote it in the lease file (SIZEUP_LEASE_FILE); "" without one."""
    env = os.environ if env is None else env
    p = env.get("SIZEUP_LEASE_FILE", "").strip()
    if not p:
        return ""
    try:
        return str(json.loads(Path(p).read_text()).get("holder") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def watch(stop: threading.Event, notice: Notice, obj=None, me: Callable[[], str] = own_holder,
          every_s: float = POLL_S, log: Callable[[str], None] = _log, poke: Callable[[], None] | None = None) -> None:
    """The leader's side (the hub app, sizeup/cloud/hub.py): the beacon read every every_s into notice. poke: push the
    state now when what the consoles are told changed. Never raises."""
    obj = obj if obj is not None else _obj()
    if obj is None:
        return
    said, was = False, None
    while not stop.is_set():
        try:
            doc, _etag = obj.get()
            notice.beacon(doc, me())
            said = False
        except Exception as e:  # noqa: BLE001 - unreadable: nothing announced from it
            notice.beacon(None, me())
            if not said:
                said = True
                log(f"update notice: the standby beacon unreadable ({errkind(e)})")
        cur = (notice.current() or {}).get("state")
        if cur != was:
            if cur or was:
                log(f"update notice: {cur or 'cleared'}")
            was = cur
            if poke is not None:
                poke()
        stop.wait(every_s)
