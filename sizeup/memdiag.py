"""What grows in the hub's memory: tracemalloc snapshots, each diffed against the one before (admins, the hub only).

The hub's RSS crept ~8 MB/h until the kernel killed it (2026-11-30). This says where: GET/POST /api/cad/perf/mem
(sizeup/web/server.py), admins only (sizeup/cad/api.py ADMIN_READS, WRITES).

- Off until an admin starts it: tracemalloc slows allocation and holds its own traces. One frame per allocation (the
  line that allocated), and it stops itself after MAX_ON_S.
- A snapshot is diffed against the one before: the TOP lines by bytes grown, and object types by count grown
  (gc.get_objects, by type name; not what the standby read ahead: gc.freeze in app.py). Only file:line, type names and
  numbers: never an object's contents.
- The container's memory (cgroup) with it, so a diff reads against what the kernel counts.
"""

from __future__ import annotations

import gc
import os
import threading
import time
import tracemalloc
from collections import Counter
from pathlib import Path

FRAMES = 1                 # the allocating line only: enough to find it, and the cheapest
TOP = 25                   # lines and types in a diff
MAX_ON_S = 6 * 3600.0      # tracing stops itself after this
_ROOT = str(Path(__file__).resolve().parent.parent)


def _where(filename: str) -> str:
    """A file as it reads in the repo (sizeup/...), or the stdlib module's last two parts: never a home directory."""
    f = filename.replace("\\", "/")
    if f.startswith(_ROOT + "/"):
        return f[len(_ROOT) + 1:]
    return "/".join(f.split("/")[-2:])


def cgroup_memory(root: str = "/sys/fs/cgroup") -> dict | None:
    """{"used": bytes (raw), "working": bytes, "limit": bytes or None, "pct": float or None} from cgroup v2
    (memory.current, memory.max, memory.stat inactive_file) or v1 (memory/memory.usage_in_bytes, limit_in_bytes,
    memory.stat total_inactive_file); None without a cgroup (a Mac, a test).

    pct is of the WORKING SET (used less inactive file cache), as ECS's MemoryUtilization and the kubelet count it:
    the raw figure includes page cache the kernel grows toward the limit before it reclaims any (a restore writing a
    whole file pushes it up), so a raw percentage would read "high" on a healthy task."""
    def read(p: str) -> str | None:
        try:
            return Path(root, p).read_text().strip()
        except OSError:
            return None
    used, limit, stat, key = read("memory.current"), read("memory.max"), read("memory.stat"), "inactive_file"
    if used is None:
        used, limit = read("memory/memory.usage_in_bytes"), read("memory/memory.limit_in_bytes")
        stat, key = read("memory/memory.stat"), "total_inactive_file"
    if used is None or not used.isdigit():
        return None
    inactive = 0
    for line in (stat or "").splitlines():
        k, _, v = line.partition(" ")
        if k == key and v.strip().isdigit():
            inactive = int(v)
            break
    working = max(0, int(used) - inactive)
    lim = int(limit) if limit and limit.isdigit() and int(limit) < 1 << 60 else None
    return {"used": int(used), "working": working, "limit": lim, "pct": round(100.0 * working / lim, 1) if lim else None}


class MemDiag:
    """One per process (tracemalloc is). Thread-safe; every call is short except snap(), which an admin asks for."""

    def __init__(self, clock=time.time, mono=time.monotonic, cgroup=cgroup_memory) -> None:
        self.clock, self.mono, self.cgroup = clock, mono, cgroup
        self._lock = threading.Lock()
        self._snap: tracemalloc.Snapshot | None = None
        self._types: Counter | None = None
        self._snap_at: float | None = None
        self._on_at: float | None = None
        self.last: dict | None = None

    def running(self) -> bool:
        if self._on_at is not None and self.mono() - self._on_at > MAX_ON_S:
            self.stop()
        return tracemalloc.is_tracing()

    def start(self) -> dict:
        with self._lock:
            if not tracemalloc.is_tracing():
                tracemalloc.start(FRAMES)
                self._snap = self._types = self._snap_at = None
            self._on_at = self.mono()
        return self.status()

    def stop(self) -> dict:
        with self._lock:
            if tracemalloc.is_tracing():
                tracemalloc.stop()
            self._snap = self._types = self._snap_at = self._on_at = None
        return self.status()

    def snap(self) -> dict:
        """A snapshot; with one before it, the diff (self.last). Not tracing: an error, nothing started."""
        if not self.running():
            return {"error": "not tracing: start it first"}
        with self._lock:
            snap = tracemalloc.take_snapshot().filter_traces((tracemalloc.Filter(False, tracemalloc.__file__),))
            types = Counter(type(o).__name__ for o in gc.get_objects())
            now, prev, prev_types, prev_at = self.clock(), self._snap, self._types, self._snap_at
            self._snap, self._types, self._snap_at = snap, types, now
            traced, peak = tracemalloc.get_traced_memory()
            out: dict = {"at": now, "traced": traced, "peak": peak, "memory": self.cgroup()}
            if prev is not None:
                lines = []
                for st in snap.compare_to(prev, "lineno"):
                    if st.size_diff <= 0 or len(lines) >= TOP:
                        continue
                    f = st.traceback[0]
                    lines.append({"where": f"{_where(f.filename)}:{f.lineno}", "bytes": st.size_diff,
                                  "count": st.count_diff, "total": st.size})
                grown = sorted(((n, c - prev_types.get(n, 0)) for n, c in types.items()), key=lambda x: -x[1])
                out.update(since=prev_at, seconds=round(now - prev_at, 1), lines=lines,
                           types=[{"type": n, "count": d, "total": types[n]} for n, d in grown[:TOP] if d > 0])
            self.last = out
            return out

    def status(self) -> dict:
        """GET's answer; it also enforces MAX_ON_S (tracing left on without a snapshot stops here too)."""
        return {"tracing": self.running(), "traced": tracemalloc.get_traced_memory()[0] if tracemalloc.is_tracing() else 0, "since": self._snap_at, "memory": self.cgroup(),
                "last": self.last}


DIAG = MemDiag()
