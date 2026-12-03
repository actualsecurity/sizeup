"""The station's clock report (#1071 S2): chronyc -c tracking parsed, the fallbacks, never raising, the backward-step
watch, and the installer's chrony step run against stubbed commands."""
from __future__ import annotations

import os
import re
import stat
import subprocess
import threading
import time
from pathlib import Path

import pytest

from sizeup.cloud import clockreport as cr

NOW = 1_700_000_100.0
SYNCED = "A29FC87B,ntp1.example.net,3,1700000060.123,-0.000012345,-0.000010,0.000020,1.234,0.01,0.05,0.01,0.001,64.0,Normal\n"
UNSYNCED = "00000000,,0,0.000000,0.000000,0.000000,0.000000,0.000,0.000,1000000.000,0.000,0.000,0.0,Not synchronised\n"


def test_parses_a_synced_chrony():
    c = cr.parse_chrony(SYNCED, NOW)
    assert c == {"synced": True, "method": "chrony", "source": "ntp1.example.net", "stratum": 3,
                 "offset_ms": -0.012, "last_sync_age_s": 39.9}


def test_parses_an_unsynced_chrony():
    c = cr.parse_chrony(UNSYNCED, NOW)
    assert c["synced"] is False and c["stratum"] is None and c["offset_ms"] is None and c["last_sync_age_s"] is None


def test_a_chrony_with_no_name_uses_the_ref_id():
    assert cr.parse_chrony(SYNCED.replace("ntp1.example.net", ""), NOW)["source"] == "A29FC87B"


@pytest.mark.parametrize("bad", ["", "a,b,c\n", "x,y,z,w,v,u,t,s,r,q,p,o,n,m\n"])
def test_garbage_chrony_is_an_error(bad):
    with pytest.raises((ValueError, IndexError)):
        cr.parse_chrony(bad, NOW)


def runner(answers):
    def run(argv):
        a = answers[argv[0]]
        if isinstance(a, Exception):
            raise a
        return a
    return run


def plain(**kw):
    """read_clock on a plain Linux box: no chronyd -x, not a container."""
    return dict(no_steer=lambda: False, container=lambda: False, **kw)


def kernel_ok():
    return {"synced": True, "method": "adjtimex", "source": "adjtimex", "stratum": None, "offset_ms": 1.5,
            "last_sync_age_s": None}


def test_chrony_first():
    c = cr.read_clock(NOW, runner({"chronyc": SYNCED}), kernel_ok, **plain())
    assert c["method"] == "chrony" and c["synced"] is True


def test_falls_back_to_timedatectl_then_adjtimex():
    gone = FileNotFoundError("chronyc")
    c = cr.read_clock(NOW, runner({"chronyc": gone, "timedatectl": "NTPSynchronized=yes\n"}), kernel_ok, **plain())
    assert (c["method"], c["synced"]) == ("timedatectl", True)
    c = cr.read_clock(NOW, runner({"chronyc": gone, "timedatectl": "NTPSynchronized=no\n"}), kernel_ok, **plain())
    assert (c["method"], c["synced"]) == ("timedatectl", False)
    c = cr.read_clock(NOW, runner({"chronyc": gone, "timedatectl": subprocess.TimeoutExpired("t", 2)}), kernel_ok, **plain())
    assert (c["method"], c["synced"], c["offset_ms"]) == ("adjtimex", True, 1.5)
    # chronyc up but the daemon down (non-zero exit) also falls through
    c = cr.read_clock(NOW, runner({"chronyc": subprocess.CalledProcessError(1, "chronyc"), "timedatectl": "NTPSynchronized=yes"}), kernel_ok, **plain())
    assert c["method"] == "timedatectl"


def test_nothing_answers_is_null_with_a_reason_and_never_raises():
    def boom():
        raise OSError("no")
    gone = FileNotFoundError("x")
    c = cr.read_clock(NOW, runner({"chronyc": gone, "timedatectl": gone}), boom, **plain())
    assert c["synced"] is None and "chrony" in c["reason"] and "adjtimex" in c["reason"] and len(c["reason"]) <= 200
    assert set(c) == {"synced", "reason"}


def test_adjtimex_here_never_raises():
    try:
        c = cr.adjtimex()
    except OSError:
        return                                  # not Linux
    assert isinstance(c["synced"], bool) and isinstance(c["offset_ms"], float)


def test_not_steered_is_watched_only_not_synced():
    """chronyd -x (WSL2's chronyd-starter) or a container: chrony says synced but nothing steers the clock."""
    for kw in (dict(no_steer=lambda: True, container=lambda: False), dict(no_steer=lambda: False, container=lambda: True)):
        c = cr.read_clock(NOW, runner({"chronyc": SYNCED}), kernel_ok, **kw)
        assert c["synced"] is False and c["steered"] is False
        assert c["source"] == "ntp1.example.net" and c["offset_ms"] == -0.012 and c["stratum"] == 3
    c = cr.read_clock(NOW, runner({"chronyc": SYNCED}), kernel_ok, **plain())
    assert c["synced"] is True and c["steered"] is True


def test_a_container_is_not_steered_with_the_fallbacks_too():
    gone = FileNotFoundError("x")
    c = cr.read_clock(NOW, runner({"chronyc": gone, "timedatectl": "NTPSynchronized=yes"}), kernel_ok,
                      no_steer=lambda: False, container=lambda: True)
    assert (c["method"], c["synced"], c["steered"]) == ("timedatectl", False, False)


def test_a_chronyc_timeout_skips_timedatectl():
    calls = []

    def run(argv):
        calls.append(argv[0])
        raise subprocess.TimeoutExpired(argv[0], 1)
    c = cr.read_clock(NOW, run, kernel_ok, **plain())
    assert calls == ["chronyc"] and c["method"] == "adjtimex"


def test_chronyd_dash_x_is_found_in_proc(tmp_path, monkeypatch):
    for pid, argv in (("101", b"/usr/sbin/chronyd\0-F\x001\0"), ("102", b"/usr/sbin/chronyd\0-x\0-F\x001\0"),
                      ("103", b"/usr/sbin/chronyd\0-F\x001\0-x\0")):
        d = tmp_path / pid
        d.mkdir()
        (d / "comm").write_text("chronyd\n")
        (d / "cmdline").write_bytes(argv)
    monkeypatch.setattr(cr.glob, "glob", lambda pat: [str(tmp_path / p / "comm") for p in ("101",)])
    assert cr.chronyd_no_steer() is False
    monkeypatch.setattr(cr.glob, "glob", lambda pat: [str(tmp_path / p / "comm") for p in ("101", "102")])
    assert cr.chronyd_no_steer() is True
    monkeypatch.setattr(cr.glob, "glob", lambda pat: [str(tmp_path / "103" / "comm")])
    assert cr.chronyd_no_steer() is True


def test_in_container_by_detect_virt(monkeypatch):
    monkeypatch.setattr(cr.Path, "read_text", lambda self, *a, **k: "6.6.0-generic")
    assert cr.in_container(lambda argv: "") is True
    def no(argv):
        raise subprocess.CalledProcessError(1, argv[0])
    assert cr.in_container(no) is False
    assert cr.in_container(runner({"systemd-detect-virt": FileNotFoundError()})) is False


def test_step_watch_counts_backward_steps_only():
    t = {"w": 1000.0, "b": 50.0}
    w = cr.StepWatch(lambda: t["w"], lambda: t["b"])

    def tick(dw, db):
        t["w"] += dw
        t["b"] += db
        return w.sample()
    assert tick(0, 0) == 0
    assert tick(2.0, 2.0) == 0                  # a plain interval
    assert tick(2.1, 2.0) == 0                  # a slew
    assert tick(0.0, 2.0) == 1                  # the wall clock stood still for 2 s: stepped back 2 s
    assert tick(4.0, 2.0) == 1                  # a forward step is not counted
    assert tick(2.0 - 50, 2.0 + 50) == 1        # a stall (gap over the cap) is not compared


def test_the_788_pattern_is_in_back_s_not_in_steps():
    """Frequent 0.25 s back-steps (a post every 5 s): each is under the step threshold, the hour's total is not."""
    t = {"w": 1000.0, "b": 50.0}
    w = cr.StepWatch(lambda: t["w"], lambda: t["b"])
    w.sample()
    for _ in range(720):                        # an hour of 5 s posts, each with the wall clock 0.25 s behind
        t["w"] += 4.75
        t["b"] += 5.0
        w.sample()
    assert w.sample() == 0 and w.back_s == pytest.approx(180.0, abs=0.5)


def test_back_s_forgets_after_an_hour_and_ignores_forward_moves():
    t = {"w": 1000.0, "b": 50.0}
    w = cr.StepWatch(lambda: t["w"], lambda: t["b"])
    w.sample()
    t["w"] += 5.5
    t["b"] += 5.0
    w.sample()
    assert w.back_s == 0.0
    t["w"] += 4.0
    t["b"] += 5.0
    w.sample()
    assert w.back_s == 1.0
    for _ in range(130):
        t["w"] += 28.0
        t["b"] += 28.0
        w.sample()
    assert w.back_s == 0.0


def test_step_watch_forgets_after_an_hour():
    t = {"w": 1000.0, "b": 50.0}
    w = cr.StepWatch(lambda: t["w"], lambda: t["b"])
    w.sample()
    t["w"] += 0.0
    t["b"] += 2.0
    assert w.sample() == 1
    for _ in range(130):                        # steady 28 s samples for an hour
        t["w"] += 28.0
        t["b"] += 28.0
        w.sample()
    assert w.sample() == 0


def test_report_reads_in_a_thread_and_adds_the_counts():
    n = []
    rep = cr.ClockReport(lambda: n.append(1) or {"synced": True, "last_sync_age_s": 10.0}, cr.StepWatch(), every=60.0)
    try:
        for _ in range(200):
            c = rep.get()
            if c["synced"] is True:
                break
            time.sleep(0.01)
        assert c["synced"] is True and c["back_steps_1h"] == 0 and c["back_s_1h"] == 0.0
        rep.get()
        assert len(n) == 1                      # cached
    finally:
        rep.stop()


def test_a_hung_reader_never_delays_the_post():
    release = threading.Event()
    rep = cr.ClockReport(lambda: release.wait(30) or {"synced": True}, cr.StepWatch())
    try:
        t0 = time.monotonic()
        rep.get()
        c = rep.get()
        assert time.monotonic() - t0 < 0.5
        assert c["synced"] is None and c["reason"] == "starting"
    finally:
        release.set()
        rep.stop()


def test_report_never_raises():
    class Bad:
        back_s = 0.0

        def sample(self):
            raise RuntimeError

    def read():
        raise RuntimeError("x")
    rep = cr.ClockReport(read, Bad(), every=60.0)
    try:
        for _ in range(200):
            c = rep.get()
            if c.get("reason") != "starting":
                break
            time.sleep(0.01)
        assert c["synced"] is None and c["reason"] == "RuntimeError" and "back_steps_1h" not in c
    finally:
        rep.stop()


# -- the installer's step, run in bash with stubbed systemctl / apt-get / dpkg-query ------------------------------------

INSTALLER = Path(__file__).resolve().parent.parent / "deploy" / "station" / "install-linux.sh"


def run_step(tmp_path, *, ci=0, systemd=1, wsl=False, container=False, chrony_installed=True, chrony_works=True,
             timesyncd=True, apt_ok=True):
    """time_sync() in bash with stubbed systemctl / apt-get / dpkg-query / systemd-detect-virt. The stub apt-get models
    the Ubuntu package conflict: installing chrony REMOVES systemd-timesyncd, and the other way round."""
    log = tmp_path / "calls.log"
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    if chrony_installed:
        (state / "chrony-installed").touch()
        if chrony_works:
            (state / "chrony-active").touch()
    if timesyncd:
        (state / "timesyncd-installed").touch()
        (state / "timesyncd-active").touch()
    if chrony_works:
        (state / "chrony-works").touch()
    scripts = {
        "systemctl": f'''#!/bin/bash
echo "systemctl $*" >> {log}
unit="${{@: -1}}"
case "$1 $unit" in
  "is-active chrony.service") [ -e {state}/chrony-active ];;
  "start chrony.service") [ -e {state}/chrony-installed ] && [ -e {state}/chrony-works ] && touch {state}/chrony-active;;
  "is-active systemd-timesyncd.service") [ -e {state}/timesyncd-active ];;
  "is-enabled systemd-timesyncd.service") [ -e {state}/timesyncd-active ];;
  "disable systemd-timesyncd.service") rm -f {state}/timesyncd-active;;
  "enable systemd-timesyncd.service") [ -e {state}/timesyncd-installed ] && touch {state}/timesyncd-active;;
  *) exit 0;;
esac''',
        "dpkg-query": f'#!/bin/bash\n[ -e {state}/chrony-installed ] && printf installed || printf not-installed',
        "apt-get": f'''#!/bin/bash
echo "apt-get $*" >> {log}
case "$*" in
  *update*) exit 0;;
esac
{"exit 100" if not apt_ok else ""}
case "$*" in
  *systemd-timesyncd*) touch {state}/timesyncd-installed; rm -f {state}/chrony-installed {state}/chrony-active;;
  *chrony*) touch {state}/chrony-installed; rm -f {state}/timesyncd-installed {state}/timesyncd-active;;
esac''',
        "systemd-detect-virt": f"#!/bin/bash\n{'exit 0' if container else 'exit 1'}",
    }
    for name, body in scripts.items():
        p = bin_ / name
        p.write_text(body + "\n")
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    src = INSTALLER.read_text()
    fn = re.search(r"^time_sync\(\) \{.*?^\}\n", src, re.S | re.M).group(0)
    prog = (f'say() {{ echo "$*"; }}; step() {{ say "== $*"; }}; warn() {{ say "WARNING: $*"; }}\n'
            f'is_wsl() {{ {"true" if wsl else "false"}; }}\nCI_MODE={ci}\nHAVE_SYSTEMD={systemd}\n{fn}\ntime_sync; echo rc=$?\n')
    out = subprocess.run(["bash", "-c", prog], capture_output=True, text=True, timeout=20,
                         env={"PATH": f"{bin_}:/usr/bin:/bin"}).stdout
    calls = log.read_text() if log.exists() else ""
    return out, calls, state


def test_installer_installs_chrony_after_an_update_with_the_apt_options(tmp_path):
    out, calls, state = run_step(tmp_path, chrony_installed=False)
    lines = calls.splitlines()
    assert lines[0].startswith("apt-get update -q") and "DPkg::Lock::Timeout=60" in lines[0]
    inst = next(x for x in lines if "install" in x and "chrony" in x)
    for want in ("DPkg::Lock::Timeout=60", "Dpkg::Options::=--force-confdef", "Dpkg::Options::=--force-confold", "chrony"):
        assert want in inst
    assert "rc=0" in out and (state / "chrony-active").exists()
    # the package conflict removed timesyncd: nothing left to disable, and nothing put back
    assert not (state / "timesyncd-installed").exists() and "systemd-timesyncd" not in inst


def test_installer_puts_timesyncd_back_when_chrony_will_not_run(tmp_path):
    out, calls, state = run_step(tmp_path, chrony_installed=False, chrony_works=False)
    assert (state / "timesyncd-installed").exists() and (state / "timesyncd-active").exists()   # a time daemon again
    assert "apt-get install -y -q --no-install-recommends -o DPkg::Lock::Timeout=60 -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold systemd-timesyncd" in calls
    assert "enable --now systemd-timesyncd.service" in calls and "WARNING" in out and "rc=0" in out
    assert not (state / "chrony-active").exists()


def test_installer_says_so_when_timesyncd_cannot_come_back(tmp_path):
    out, calls, state = run_step(tmp_path, chrony_installed=False, chrony_works=False, timesyncd=False)
    # (nothing was installed to remove: the stub's apt works, so it comes back; with apt failing it warns)
    out2, _, _ = run_step(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path, chrony_installed=True,
                          chrony_works=False, timesyncd=False, apt_ok=False)
    assert "could not bring systemd-timesyncd back" in out2 and "rc=0" in out2


def test_installer_is_idempotent(tmp_path):
    out, calls, _ = run_step(tmp_path, chrony_installed=True, timesyncd=False)
    assert "apt-get" not in calls and "disable" not in calls and "rc=0" in out and "chrony running" in out


def test_installer_disables_timesyncd_where_both_exist(tmp_path):
    out, calls, state = run_step(tmp_path, chrony_installed=True, timesyncd=True)
    assert "disable --now systemd-timesyncd.service" in calls and not (state / "timesyncd-active").exists()


def test_installer_survives_a_failed_apt(tmp_path):
    out, calls, state = run_step(tmp_path, chrony_installed=False, apt_ok=False)
    assert "rc=0" in out and "WARNING" in out and "disable" not in calls and (state / "timesyncd-active").exists()


@pytest.mark.parametrize("kw", [dict(wsl=True), dict(container=True)])
def test_installer_only_reports_on_wsl2_with_systemd_and_in_containers(tmp_path, kw):
    out, calls, state = run_step(tmp_path, chrony_installed=False, **kw)
    assert calls == "" and "nothing changed" in out and "#788" in out and "rc=0" in out
    assert (state / "timesyncd-active").exists() and not (state / "chrony-installed").exists()


def test_installer_is_a_noop_without_systemd_or_in_ci(tmp_path):
    out, calls, _ = run_step(tmp_path, systemd=0, wsl=True)
    assert calls == "" and "skipped" in out and "WSL2" in out and "rc=0" in out
    (tmp_path / "b").mkdir()
    out, calls, _ = run_step(tmp_path / "b", ci=1)
    assert calls == "" and "CI mode" in out


def test_installer_runs_it_once_after_packages_and_never_sets_container_sync():
    src = INSTALLER.read_text()
    assert src.count("\ntime_sync\n") == 1
    assert "packages\ntime_sync\nuser_and_dirs" in src
    body = src.split("time_sync() {")[1].split("\n}\n")[0]
    code = "\n".join(x for x in body.splitlines() if not x.lstrip().startswith("#"))
    assert "SYNC_IN_CONTAINER" not in code and "chrony.conf" not in code and "makestep" not in code
