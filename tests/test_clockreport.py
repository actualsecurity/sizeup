"""The station's clock report (#1071 S2): chronyc -c tracking parsed, the fallbacks, never raising, the backward-step
watch, and the installer's chrony step run against stubbed commands."""
from __future__ import annotations

import os
import re
import stat
import subprocess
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


def kernel_ok():
    return {"synced": True, "method": "adjtimex", "source": "adjtimex", "stratum": None, "offset_ms": 1.5,
            "last_sync_age_s": None}


def test_chrony_first():
    c = cr.read_clock(NOW, runner({"chronyc": SYNCED}), kernel_ok)
    assert c["method"] == "chrony" and c["synced"] is True


def test_falls_back_to_timedatectl_then_adjtimex():
    gone = FileNotFoundError("chronyc")
    c = cr.read_clock(NOW, runner({"chronyc": gone, "timedatectl": "NTPSynchronized=yes\n"}), kernel_ok)
    assert (c["method"], c["synced"]) == ("timedatectl", True)
    c = cr.read_clock(NOW, runner({"chronyc": gone, "timedatectl": "NTPSynchronized=no\n"}), kernel_ok)
    assert (c["method"], c["synced"]) == ("timedatectl", False)
    c = cr.read_clock(NOW, runner({"chronyc": gone, "timedatectl": subprocess.TimeoutExpired("t", 2)}), kernel_ok)
    assert (c["method"], c["synced"], c["offset_ms"]) == ("adjtimex", True, 1.5)
    # chronyc up but the daemon down (non-zero exit) also falls through
    c = cr.read_clock(NOW, runner({"chronyc": subprocess.CalledProcessError(1, "chronyc"), "timedatectl": "NTPSynchronized=yes"}), kernel_ok)
    assert c["method"] == "timedatectl"


def test_nothing_answers_is_null_with_a_reason_and_never_raises():
    def boom():
        raise OSError("no")
    gone = FileNotFoundError("x")
    c = cr.read_clock(NOW, runner({"chronyc": gone, "timedatectl": gone}), boom)
    assert c["synced"] is None and "chrony" in c["reason"] and "adjtimex" in c["reason"] and len(c["reason"]) <= 200
    assert set(c) == {"synced", "reason"}


def test_adjtimex_here_never_raises():
    try:
        c = cr.adjtimex()
    except OSError:
        return                                  # not Linux
    assert isinstance(c["synced"], bool) and isinstance(c["offset_ms"], float)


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


def test_report_caches_reads_and_adds_the_count(monkeypatch):
    n = []
    rep = cr.ClockReport(lambda: n.append(1) or {"synced": True, "last_sync_age_s": 10.0}, cr.StepWatch())
    a, b = rep.get(), rep.get()
    assert len(n) == 1 and a["back_steps_1h"] == 0 and b["synced"] is True


def test_report_never_raises():
    class Bad:
        def sample(self):
            raise RuntimeError

    def read():
        raise RuntimeError("x")
    c = cr.ClockReport(read, Bad()).get()
    assert c["synced"] is None and "back_steps_1h" not in c


# -- the installer's step, run in bash with stubbed systemctl / apt-get / dpkg-query ------------------------------------

INSTALLER = Path(__file__).resolve().parent.parent / "deploy" / "station" / "install-linux.sh"


def run_step(tmp_path, *, ci=0, systemd=1, wsl=False, chrony_installed=True, chrony_active=True, timesyncd=True,
             apt_ok=True):
    log = tmp_path / "calls.log"
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    if chrony_active:
        (state / "chrony-active").touch()
    if timesyncd:
        (state / "timesyncd-active").touch()
    if chrony_installed:
        (state / "chrony-installed").touch()
    scripts = {
        "systemctl": f'''#!/bin/bash
echo "systemctl $*" >> {log}
unit="${{@: -1}}"
case "$1 $unit" in
  "is-active chrony.service") [ -e {state}/chrony-active ];;
  "is-active systemd-timesyncd.service") [ -e {state}/timesyncd-active ];;
  "is-enabled systemd-timesyncd.service") [ -e {state}/timesyncd-active ];;
  "disable systemd-timesyncd.service") rm -f {state}/timesyncd-active;;
  *) exit 0;;
esac''',
        "dpkg-query": f'#!/bin/bash\n[ -e {state}/chrony-installed ] && printf installed || printf not-installed',
        "apt-get": f'#!/bin/bash\necho "apt-get $*" >> {log}\n' + ("touch " + str(state) + "/chrony-installed" if apt_ok else "exit 100"),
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


def test_installer_installs_chrony_and_disables_timesyncd(tmp_path):
    out, calls, state = run_step(tmp_path, chrony_installed=False)
    assert "apt-get install -y -q --no-install-recommends chrony" in calls
    assert "enable --quiet chrony.service" in calls and "disable --now systemd-timesyncd.service" in calls
    assert "rc=0" in out and not (state / "timesyncd-active").exists()


def test_installer_is_idempotent(tmp_path):
    out, calls, _ = run_step(tmp_path, chrony_installed=True, timesyncd=False)
    assert "apt-get" not in calls and "disable" not in calls and "rc=0" in out
    assert "chrony running" in out


def test_installer_leaves_timesyncd_when_chrony_will_not_run(tmp_path):
    out, calls, state = run_step(tmp_path, chrony_active=False)
    assert "disable" not in calls and (state / "timesyncd-active").exists() and "rc=0" in out
    assert "WARNING" in out


def test_installer_survives_a_failed_apt(tmp_path):
    out, calls, state = run_step(tmp_path, chrony_installed=False, apt_ok=False)
    assert "rc=0" in out and "WARNING" in out and "disable" not in calls


def test_installer_is_a_noop_without_systemd_or_in_ci(tmp_path):
    out, calls, _ = run_step(tmp_path, systemd=0, wsl=True)
    assert calls == "" and "skipped" in out and "WSL2" in out and "rc=0" in out
    (tmp_path / "b").mkdir()
    out, calls, _ = run_step(tmp_path / "b", ci=1)
    assert calls == "" and "CI mode" in out


def test_installer_runs_it_once_after_packages_and_not_on_stage_or_activate():
    src = INSTALLER.read_text()
    assert src.count("\ntime_sync\n") == 1
    assert "packages\ntime_sync\nuser_and_dirs" in src
    assert "chrony.conf" not in src.split("time_sync() {")[1].split("\n}\n")[0]     # an existing config is never touched
