"""The hub's memory watchdog (sizeup/cloud/memwatch.py): a notice when high, a planned handover at a quiet moment."""

from sizeup.cloud import memwatch as mw
from sizeup.cloud.memwatch import MemWatch


class Rig:
    def __init__(self, pct=50.0, quiet=None, refuse=""):
        self.pct, self.quiet, self.refuse = pct, quiet, refuse
        self.t, self.notes, self.logs, self.handovers = 1000.0, [], [], 0
        self.w = MemWatch(lambda t, b, p: self.notes.append((t, p)), lambda: self.quiet, self.logs.append,
                          read=lambda: None if self.pct is None else
                          {"used": int(self.pct * 2e7), "limit": int(2e9), "pct": self.pct},
                          redeploy=self.redeploy, clock=lambda: self.t)

    def redeploy(self):
        self.handovers += 1
        return self.refuse


def test_below_the_warning_nothing_and_without_a_cgroup_nothing():
    r = Rig(pct=80.0)
    assert r.w.tick() == "" and not r.notes
    r.pct = None
    assert r.w.tick() == "" and not r.notes and r.handovers == 0


def test_a_notice_when_high_at_most_one_per_window():
    r = Rig(pct=87.0)
    assert r.w.tick() == "warn" and len(r.notes) == 1
    r.t += 60
    assert r.w.tick() == "warn" and len(r.notes) == 1
    r.t += mw.NOTICE_EVERY_S
    r.w.tick()
    assert len(r.notes) == 2 and r.handovers == 0


def test_critical_waits_for_a_quiet_moment_then_hands_over_once():
    r = Rig(pct=93.0, quiet=30.0)                  # a transmission 30 s ago: not now
    assert r.w.tick() == "wait" and r.handovers == 0
    r.quiet = mw.QUIET_S + 1
    assert r.w.tick() == "handover" and r.handovers == 1
    assert any("handing over" in t.lower() for t, _ in r.notes)
    r.t += 60
    assert r.w.tick() == "warn" and r.handovers == 1          # the cooldown
    r.t += mw.COOLDOWN_S
    assert r.w.tick() == "handover" and r.handovers == 2


def test_never_any_traffic_counts_as_quiet():
    r = Rig(pct=93.0, quiet=None)
    assert r.w.tick() == "handover"


def test_near_the_limit_it_does_not_wait_for_quiet():
    r = Rig(pct=97.0, quiet=5.0)
    assert r.w.tick() == "handover" and r.handovers == 1


def test_a_refused_handover_says_so_and_asks_for_a_redeploy():
    r = Rig(pct=95.0, refuse="AwsError: AccessDeniedException: ecs:UpdateService")
    assert r.w.tick() == "refused"
    assert any("redeploy" in t.lower() and p == 4 for t, p in r.notes)
    assert any("refused" in line for line in r.logs)


def test_an_error_in_a_check_never_stops_the_watchdog(monkeypatch):
    import threading
    calls = []
    r = Rig()
    r.w.tick = lambda: (calls.append(1), 1 / 0)
    monkeypatch.setattr(mw, "CHECK_S", 0.01)
    stop = threading.Event()
    t = threading.Thread(target=r.w.run, args=(stop,))
    t.start()
    import time
    deadline = time.monotonic() + 5
    while len(calls) < 3 and time.monotonic() < deadline:
        time.sleep(0.005)
    stop.set()
    t.join(2)
    assert not t.is_alive() and any("ZeroDivisionError" in line for line in r.logs)


def test_the_ecs_call_asks_a_new_deployment_of_this_service(monkeypatch):
    from sizeup import aws
    seen = {}
    monkeypatch.setattr(aws, "json_call", lambda service, target, body, reg, **k: seen.update(s=service, t=target, b=body))
    monkeypatch.setenv("SIZEUP_ECS_CLUSTER", "c1")
    monkeypatch.setenv("SIZEUP_ECS_SERVICE", "s1")
    assert mw.ecs_redeploy() == ""
    assert seen == {"s": "ecs", "t": mw.ECS_TARGET, "b": {"cluster": "c1", "service": "s1", "forceNewDeployment": True}}

    def deny(*a, **k):
        raise aws.AwsError("AccessDeniedException: not allowed", "AccessDenied")
    monkeypatch.setattr(aws, "json_call", deny)
    assert "AwsError" in mw.ecs_redeploy()


def test_page_cache_never_forces_a_handover(tmp_path):
    """Raw memory.current near the limit, mostly inactive file cache (a restore writing whole files): the working
    set is what counts, so no notice and no handover (2026-12-02)."""
    from sizeup.memdiag import cgroup_memory
    (tmp_path / "memory.current").write_text("1960000000\n")          # raw 98 %
    (tmp_path / "memory.max").write_text("2000000000\n")
    (tmp_path / "memory.stat").write_text("anon 1100000000\ninactive_file 860000000\n")   # working 55 %
    r = Rig()
    r.w.read = lambda: cgroup_memory(str(tmp_path))
    assert r.w.tick() == "" and not r.notes and r.handovers == 0
    (tmp_path / "memory.stat").write_text("anon 1900000000\ninactive_file 60000000\n")    # working 95 %: real
    assert r.w.tick() in ("wait", "handover") and r.notes
