"""The hub's memory watchdog: a planned handover before the kernel kills the task (2026-11-30: OOM, exit -9).

Every CHECK_S on the leader it reads the container's memory (cgroup: sizeup/memdiag.py cgroup_memory(); its working set:
memory.current less inactive file cache, as ECS's MemoryUtilization counts it, so page cache never forces a handover):

- at WARN_PCT and above: a notice on the status topic (at most one per NOTICE_EVERY_S), and in the log;
- at CRIT_PCT and above, at a quiet moment (no page or transmission arrived for QUIET_S): a planned handover, the
  way a deploy does it. ECS UpdateService forceNewDeployment starts a new task, which warms up as the standby and takes
  over (sizeup/handoff.py), and this task drains. Never a kill;
- at FORCE_PCT it doesn't wait for quiet: a handover now beats the kernel's kill mid-call.

One handover per COOLDOWN_S. A refused one (the task role without ecs:UpdateService) is said in the notice: the admin
then redeploys by hand. Without a cgroup (a Mac, a test) it does nothing.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Callable

from sizeup.logerr import kind as errkind
from sizeup.memdiag import cgroup_memory

CHECK_S = 30.0
WARN_PCT, CRIT_PCT, FORCE_PCT = 85.0, 92.0, 96.0
QUIET_S = 300.0                 # no page or transmission for this long: a quiet moment
NOTICE_EVERY_S = 1800.0
COOLDOWN_S = 1800.0
ECS_TARGET = "AmazonEC2ContainerServiceV20141113.UpdateService"


def ecs_redeploy(cluster: str = "", service: str = "") -> str:
    """ECS UpdateService forceNewDeployment for this hub's service: "" when asked, else why not."""
    from sizeup import aws
    cluster = cluster or os.environ.get("SIZEUP_ECS_CLUSTER", "sizeup-hub")
    service = service or os.environ.get("SIZEUP_ECS_SERVICE", "sizeup-hub")
    try:
        aws.json_call("ecs", ECS_TARGET, {"cluster": cluster, "service": service, "forceNewDeployment": True},
                      aws.region())
        return ""
    except Exception as e:  # noqa: BLE001 - said in the notice, never raised into the watchdog
        return f"{type(e).__name__}: {str(e)[:160]}"


class MemWatch:
    def __init__(self, notify: Callable[[str, str, int], None], since_traffic: Callable[[], float | None],
                 log: Callable[[str], None], read=cgroup_memory, redeploy: Callable[[], str] = ecs_redeploy,
                 clock: Callable[[], float] = time.monotonic, warn: float = WARN_PCT, crit: float = CRIT_PCT,
                 force: float = FORCE_PCT, quiet_s: float = QUIET_S, planned: Callable[[], None] | None = None,
                 also: Callable[[], object] | None = None) -> None:
        self.notify, self.since_traffic, self.log, self.read, self.redeploy, self.clock = (
            notify, since_traffic, log, read, redeploy, clock)
        self.warn, self.crit, self.force, self.quiet_s = warn, crit, force, quiet_s
        self.planned = planned or (lambda: None)  # the consoles told "update soon" (sizeup/updatenotice.py)
        # another thread's watchdog run from this loop (StationHealth.watchdog: its heartbeat, a stalled Health monitor)
        self.also = also
        self._noticed: float | None = None
        self._handed: float | None = None
        self.last: dict | None = None

    def _ago(self, t: float | None) -> float:
        return float("inf") if t is None else self.clock() - t

    def tick(self) -> str:
        """One check: "" (nothing to do), "warn", "wait" (critical, not quiet yet), "handover" or "refused"."""
        m = self.read()
        self.last = m
        pct = (m or {}).get("pct")
        if pct is None or pct < self.warn:
            return ""
        mb = round(float(m.get("working", m["used"])) / 1e6)
        if self._ago(self._noticed) >= NOTICE_EVERY_S:
            self._noticed = self.clock()
            self.log(f"memwatch: memory at {pct:.0f}% ({mb} MB)")
            self.notify("Hub memory high", f"{pct:.0f}% of the task's memory ({mb} MB); a planned handover at "
                        f"{self.crit:.0f}% at a quiet moment", 3)
        if pct < self.crit or self._ago(self._handed) < COOLDOWN_S:
            return "warn"
        quiet = self.since_traffic()
        if pct < self.force and quiet is not None and quiet < self.quiet_s:
            return "wait"
        self._handed = self.clock()
        why = self.redeploy()
        if why:
            # (the log gets the error's type only; the notice below says all)
            self.log(f"memwatch: planned handover at {pct:.0f}% refused: {why.partition(':')[0]}")
            self.notify("Hub memory critical: redeploy now", f"{pct:.0f}% ({mb} MB). The planned handover was refused "
                        f"({why}); redeploy the hub at a quiet moment", 4)
            return "refused"
        self.log(f"memwatch: planned handover asked at {pct:.0f}% ({mb} MB)")
        self.planned()                            # the consoles: "update in about a minute"
        self.notify("Hub handing over (memory)", f"{pct:.0f}% ({mb} MB): a new task takes over in a few minutes", 3)
        return "handover"

    def run(self, stop: threading.Event) -> None:
        while not stop.wait(CHECK_S):
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - the watchdog never takes the hub down
                self.log(f"memwatch: {errkind(e)}")
            if self.also is not None:
                try:
                    self.also()
                except Exception as e:  # noqa: BLE001 - nor the Health watchdog it runs
                    self.log(f"memwatch: health watchdog: {errkind(e)}")
