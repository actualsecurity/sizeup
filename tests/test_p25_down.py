"""A P25 system down is one Health alert (2026-12-03): after a WSL restart the kernel's usbfs limit was back at its 16 MB
default, MRRS's trunk-recorder (two dongles) exited "Source 0 has stopped receiving samples" ~6 s after every start for
two hours, then hung at 0/s with no output for two more, and nothing alerted: its jobs are "context", and Health had
no P25 condition but the county's.

The station side (sizeup/radio/trunkrecd.py): the usbfs limit looked at before each start (a fake sysfs here), a
crash loop said as one status and a summary line every few minutes, a start that hangs restarted by the watchdog, and
the P25 signal (status "p25": ok / down / hung, since, reason) from its process and control channel only. The hub
side (sizeup/cloud/health.py): every other P25 system the station runs is a dispatch job of its own,
"p25down:<label>", pushed, reminded and cleared exactly as the county's, one alert per system, muted apart. No hardware, no real data: made-up
serials, systems and times."""
from __future__ import annotations

import json

from sizeup.cloud import health as H
from sizeup.cloud.health import COVER_DOWN_S, COVER_SETTLE_S
from sizeup.radio import trunkrecd
from tests.test_dispatch_coverage import PAGING, TICK, run, titles, urgent
from tests.test_health import T0, Rig, station_status
from tests.test_p25_systems import ask_county, ask_system, service

TR_START = [
    "[2026-01-01 10:00:00.000000] (info)   Control channel warning rate: -1",
    "[2026-01-01 10:00:00.000000] (info)   Control Channels:",
    "[2026-01-01 10:00:02.000000] (info)   [east]	Started with Control Channel: 770.181250 MHz",
]
STOPPED = [
    "[2026-01-01 10:00:05.000000] (error)   Source 0 has stopped receiving samples - Terminating trunk recorder",
    "[2026-01-01 10:00:05.100000] (info)   stopping plugins",
]
RATE0 = "[2026-01-01 10:00:04.000000] (info)   [east]	 Control Channel Message Decode Rate: 0/sec, count:  0"
RATE40 = "[2026-01-01 10:00:04.000000] (info)   [east]	 Control Channel Message Decode Rate: 40/sec, count:  120"


def sysfs(tmp_path, mb, writable=False):
    d = tmp_path / "sys" / "module" / "usbcore" / "parameters"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "usbfs_memory_mb"
    f.write_text(f"{mb}\n")
    f.chmod(0o644 if writable else 0o444)
    return str(tmp_path / "sys")


def feed(sup, lines, m):
    """trunk-recorder's output, as the drain thread hands it on."""
    for x in lines:
        sup.lines.append(x)
        sup.watchdog.line(x, m)


# -- the station: the usbfs limit -----------------------------------------------------------------------------------------

def test_a_small_usbfs_limit_is_said_once_before_a_start_and_lifted_when_it_may_be(tmp_path, monkeypatch):
    monkeypatch.setattr(trunkrecd, "SYS_ROOT", sysfs(tmp_path, 16))
    county, mrrs, pop, logs, _d = service(tmp_path)
    ask_system(tmp_path, {0: "pd-a", 1: "pd-b"})
    st = mrrs.step(100.0, mono=100.0)
    assert st["state"] == "ok" and st["usbfs_mb"] == 16
    said = [x for x in logs if "usbfs_memory_mb is 16" in x]
    assert said == ["p25 mrrs: usbfs_memory_mb is 16: dongles can't stream (#269); "
                    "run: sudo systemctl restart sizeup-usbfs"]
    pop.started[-1].code = 1                                     # it exits, and starts again: said once, not per start
    mrrs.step(101.0, mono=101.0)
    mrrs.step(110.0, mono=110.0)
    assert len(pop.started) == 2 and len([x for x in logs if "usbfs_memory_mb is" in x]) == 1
    # 0 (no limit) or a big one: nothing said; a missing file (usbcore not loaded yet): nothing either
    for mb in (0, 2048):
        monkeypatch.setattr(trunkrecd, "SYS_ROOT", sysfs(tmp_path / str(mb), mb))
        assert not trunkrecd.usbfs_low(trunkrecd.usbfs_mb())
    monkeypatch.setattr(trunkrecd, "SYS_ROOT", str(tmp_path / "none"))
    assert trunkrecd.usbfs_mb() is None and not trunkrecd.usbfs_low(None)
    # a process that may write it (root): lifted, and said so
    root = sysfs(tmp_path / "root", 16, writable=True)
    monkeypatch.setattr(trunkrecd, "SYS_ROOT", root)
    county2, mrrs2, _pop2, logs2, _d2 = service(tmp_path / "b")
    ask_system(tmp_path / "b", {0: "pd-a"})
    assert mrrs2.step(100.0, mono=100.0)["usbfs_mb"] == 0
    assert "p25 mrrs: usbfs_memory_mb was 16: now 0 (#269)" in logs2 and trunkrecd.usbfs_mb() == 0


def test_the_units_set_the_limit_before_they_start_and_udev_when_usbcore_or_a_dongle_comes():
    from tests.test_trunk_recorder_unit import STATION
    for unit in ("sizeup-trunk-recorder.service", "sizeup-station.service", "sizeup-adsb.service"):
        text = (STATION / "systemd" / unit).read_text()
        assert "ExecStartPre=-+/usr/bin/python3 -I /usr/local/lib/sizeup/adsbd.py usbfs" in text, unit
    for unit in ("sizeup-trunk-recorder.service", "sizeup-station.service"):
        after = next(x for x in (STATION / "systemd" / unit).read_text().splitlines() if x.startswith("After="))
        assert "sizeup-usbfs.service" in after, unit
    rules = (STATION / "61-sizeup-usbfs.rules").read_text()
    lines = [x for x in rules.splitlines() if x and not x.startswith("#")]
    assert any('SUBSYSTEM=="module", KERNEL=="usbcore"' in x for x in lines)
    assert {p for p in ("2838", "2832") if any(f'ATTR{{idProduct}}=="{p}"' in x for x in lines)} == {"2838", "2832"}
    assert all("usbfs_memory_mb; } 2>/dev/null; true'" in x and "$" not in x for x in lines)   # (never fails; no $)
    installer = (STATION / "install-linux.sh").read_text()
    act = installer[installer.index("activate() {"):]
    assert "/etc/udev/rules.d/61-sizeup-usbfs.rules" in act[:act.index("\n}\n")]                # (every update)


# -- the station: a crash loop -----------------------------------------------------------------------------------------------

def crash_cycle(sup, pop, t, every=40.0):
    """One of 2026-12-03's: started, the control channel at 0/s, "Source 0 has stopped receiving samples" ~6 s in."""
    sup.step(t, mono=t)
    feed(sup, TR_START + [RATE0], t + 4)
    sup.step(t + 4, mono=t + 4)
    feed(sup, STOPPED, t + 6)
    pop.started[-1].code = 1
    sup.step(t + 6, mono=t + 6)


def test_todays_crash_loop_is_one_status_a_summary_line_and_the_source_said_once(tmp_path, monkeypatch):
    monkeypatch.setattr(trunkrecd, "SYS_ROOT", sysfs(tmp_path, 16))
    _county, mrrs, pop, logs, _d = service(tmp_path)
    ask_system(tmp_path, {0: "pd-a", 1: "pd-b"})
    t = 1000.0
    for _ in range(12):                                  # an exit every ~40 s for 8 min (the supervisor's backoff aside)
        mrrs.next_start = 0.0
        crash_cycle(mrrs, pop, t)
        t += 40.0
    st = json.loads(open(mrrs.status_path).read())
    assert st["state"] == "down"
    assert st["detail"].startswith("crash-looping: 12 exits in ") and st["detail"].endswith(
        "last: (error) Source 0 has stopped receiving samples - Terminating trunk recorder")
    assert st["crash"]["exits"] == 12 and st["crash"]["since"] == 1006.0 and 39 <= st["crash"]["every_s"] <= 41
    assert st["p25"] == {"state": "down", "since": st["p25"]["since"], "reason": st["detail"]}
    stopped = [x for x in logs if "stopped receiving samples;" in x]
    assert stopped == ["p25 mrrs: source 0 (SDR pd-a) stopped receiving samples; usbfs_memory_mb 16 (too small, #269: "
                       "sudo systemctl restart sizeup-usbfs)"]
    # the loop is said when it begins, then once per CRASH_SAY_S, never once per exit
    began = [x for x in logs if x.startswith("p25 mrrs: crash-looping: 3 exits")]
    summary = [x for x in logs if x.startswith("p25 mrrs: down ")]
    assert len(began) == 1 and len(summary) == 1
    assert summary[0].startswith("p25 mrrs: down ") and \
        " min: trunk-recorder exits every ~40s: (error) Source 0 has stopped receiving samples" in summary[0]
    assert summary[0].endswith("(usbfs_memory_mb 16, #269)")
    after = logs[logs.index(began[0]):]                                  # once a loop: no line per start or exit
    assert not [x for x in after if "trunk-recorder exited" in x or "trunk-recorder on" in x or ": ok:" in x]
    # it runs again (the limit lifted): 2 min without an exit ends the loop, said once; the signal says ok
    mrrs.next_start = 0.0
    mrrs.step(t, mono=t)
    feed(mrrs, TR_START + [RATE40], t + 4)
    for k in range(0, 130, 5):
        feed(mrrs, [RATE40], t + 4 + k)                                  # (every rate logged: one every few s)
        mrrs.step(t + 4 + k, mono=t + 4 + k)
    assert any(x.startswith("p25 mrrs: running again after ") and "(12 exits)" in x for x in logs)
    st = json.loads(open(mrrs.status_path).read())
    assert st["state"] == "ok" and "crash" not in st and st["p25"]["state"] == "ok" and st["p25"]["reason"] == ""


def test_a_start_that_hangs_at_0_per_s_is_hung_and_the_watchdog_restarts_it(tmp_path):
    """The 22:36 start: one 0/s line, then nothing at all. With "Control channel warning rate: -1" at its start every
    rate is logged, so the silence is a hung decoder from its start on, not only after a healthy rate was seen."""
    _county, mrrs, pop, logs, _d = service(tmp_path)
    ask_system(tmp_path, {0: "pd-a"})
    mrrs.step(1000.0, mono=1000.0)
    feed(mrrs, TR_START + [RATE0], 1004.0)
    st = mrrs.step(1010.0, mono=1010.0)
    assert st["state"] == "ok" and st["p25"] is None                     # too soon to say
    st = mrrs.step(1040.0, mono=1040.0)
    assert st["p25"]["state"] == "hung" and st["p25"]["reason"].startswith("no control channel decode for")
    assert st["p25"]["since"] == 1040.0
    st = mrrs.step(1004.0 + trunkrecd.CC_SILENT_S + 1, mono=1004.0 + trunkrecd.CC_SILENT_S + 1)
    assert pop.started[0].code is not None and any("watchdog: no control channel decode rate logged" in x for x in logs)
    assert st["p25"]["state"] == "down"


def test_the_signal_never_comes_from_traffic_only_from_the_control_channel(tmp_path):
    """A quiet system decodes its control channel all day: ok however long no call comes; a short dip under 2/s is no
    change; a minute under it is hung."""
    _county, mrrs, pop, _logs, _d = service(tmp_path)
    ask_system(tmp_path, {0: "pd-a"})
    mrrs.step(1000.0, mono=1000.0)
    feed(mrrs, TR_START, 1001.0)                         # its start's own lines: every rate logged (warn rate -1)
    t, said = 1003.0, set()
    while t < 1000.0 + 2 * 3600:                         # 2 h, no call at all: a healthy rate line every 3 s
        feed(mrrs, [RATE40], t)
        if round(t - 1003.0) % 60 == 0:                  # (a step a minute)
            said.add(mrrs.step(t, mono=t)["p25"]["state"])
        t += 3.0
    assert said == {"ok"} and len(pop.started) == 1      # never hung, never restarted by the watchdog
    assert mrrs.step(t, mono=t)["p25"]["state"] == "ok"
    for k in range(5):                                   # a 15 s dip
        mrrs.watchdog.line(RATE0, t + 3 * k)
    assert mrrs.step(t + 15, mono=t + 15)["p25"]["state"] == "ok"
    for k in range(5, 25):
        mrrs.watchdog.line(RATE0, t + 3 * k)
    st = mrrs.step(t + 72, mono=t + 72)
    assert st["p25"]["state"] == "hung" and st["p25"]["reason"] == "control channel 0/s"


# -- the hub: one alert per system, pushed like the county's ---------------------------------------------------------------

MRRS_JOBS = [{"job": "MRRS 770", "source": 0, "mhz": 770.4, "span_mhz": 2.4, "sdr": "00000201"},
             {"job": "MRRS 773", "source": 1, "mhz": 772.7, "span_mhz": 2.4, "sdr": "00000202"}]


def with_mrrs(p25=None, row_state="ok", cc=None, heard=None, **kw):
    """station_status() with the second system running on two dongles (its jobs "context"), and its signal; heard: the
    county's last call (its own "P25 trunk silent" kept out of a long run)."""
    st = station_status(**kw)
    if heard is not None:
        st["radios"][2]["last_heard"] = heard
    st["sdr"]["sdrs"] += [{"serial": "00000201", "name": "201", "mode": "MRRS 770", "present": True},
                          {"serial": "00000202", "name": "202", "mode": "MRRS 773", "present": True}]
    st["health"]["jobs"].update({j["job"]: {"state": row_state, "restarts": 0, "detail": "", "expected": True,
                                            "context": True} for j in MRRS_JOBS})
    st["p25_systems"] = [{"name": "mrrs", "label": "MRRS", "jobs": MRRS_JOBS, "state": row_state, "detail": "",
                          "hold_until": None, "cc": cc}]
    if p25 is not None:
        st["p25"] = p25
    return st


OK = {"westchester": {"state": "ok", "since": T0 - 7200, "reason": ""}}


def todays(t):
    """2026-12-03 as the station signals it: hung then down each ~40 s (0/s, then the exit), down for good once it is a
    crash loop (its third exit)."""
    if t < 120:
        state, since = ("hung", T0 + t - t % 40) if t % 40 < 6 else ("down", T0 + t - t % 40 + 6)
        return with_mrrs({**OK, "mrrs": {"state": state, "since": since, "reason": "trunk-recorder exited (1)"}})
    return with_mrrs({**OK, "mrrs": {"state": "down", "since": T0 + 120, "reason": "crash-looping: 3 exits in 2 min, "
                                     "last: (error) Source 0 has stopped receiving samples - Terminating trunk recorder"}})


def test_todays_outage_is_one_urgent_alert_within_5_min_reminded_and_cleared(tmp_path):
    r = Rig(channels=PAGING)
    run(r, 0, COVER_DOWN_S - TICK, lambda: todays(r.hub.now - T0 + TICK))
    assert urgent(r) == [] and not any(k.startswith(("cover:", "p25down:")) for k in r.keys())
    run(r, COVER_DOWN_S, COVER_DOWN_S, lambda: todays(COVER_DOWN_S))
    m = r.n.msgs[-1]
    assert m["title"] == "MRRS down 5 min: crash-looping · PCFD station" and m["priority"] == 5
    assert "MRRS (P25) down: crash-looping: 3 exits in 2 min, last: (error) Source 0 has stopped" in m["body"]
    assert "since " + H._hhmm(T0) in m["body"] and "dispatch" not in m["body"]
    (a,) = [a for a in r.h.alerts() if "MRRS" in a["key"] or "mrrs" in a["key"]]   # ONE alert for the system
    assert a["key"] == "p25down:MRRS" and a["severity"] == "critical" and a["since"] == T0
    assert r.keys() == ["p25down:MRRS"]                                    # nothing else (the county, paging: fine)
    run(r, COVER_DOWN_S + TICK, 40 * 60, lambda: todays(600))
    assert urgent(r) == ["MRRS down 5 min: crash-looping", "Still: MRRS down 35 min: crash-looping"]
    # back: "All clear" once it has decoded 2 min straight, and only then
    back = with_mrrs({**OK, "mrrs": {"state": "ok", "since": T0 + 40 * 60 + TICK, "reason": ""}})
    run(r, 40 * 60 + TICK, 40 * 60 + COVER_SETTLE_S, back)
    assert not any(t.startswith("All clear") for t in titles(r))
    run(r, 40 * 60 + COVER_SETTLE_S + TICK, 40 * 60 + COVER_SETTLE_S + TICK, back)
    assert titles(r)[-1].startswith("All clear: MRRS back") and r.keys() == []
    assert len(r.n.msgs) == 3


def test_hung_counts_as_down_and_an_idle_system_never_alerts():
    r = Rig(channels=PAGING)
    def idle():
        return with_mrrs({**OK, "mrrs": {"state": "ok", "since": T0 - 9 * 3600, "reason": ""}}, heard=r.hub.now)
    run(r, 0, 3 * 3600, idle)                             # 3 h with no call on any talkgroup: its control channel decodes
    assert r.n.msgs == [] and r.keys() == []
    def hung():
        return with_mrrs({**OK, "mrrs": {"state": "hung", "since": T0 + 3 * 3600, "reason": "control channel 0/s"}},
                         heard=r.hub.now)
    run(r, 3 * 3600 + TICK, 3 * 3600 + COVER_DOWN_S, hung)
    assert urgent(r) == ["MRRS down 5 min: control channel 0/s"] and r.keys() == ["p25down:MRRS"]


def test_a_station_before_the_signal_falls_back_to_the_systems_row():
    r = Rig(channels=PAGING)
    down = with_mrrs(row_state="down")
    run(r, 0, COVER_DOWN_S, down)
    assert urgent(r) == ["MRRS down 5 min: trunk-recorder down"] and r.keys() == ["p25down:MRRS"]
    # its control channel under 2/s: hung only after the station's own minute of grace, then the 5 min
    r = Rig(channels=PAGING)
    deaf = with_mrrs(cc={"rate": 0.0, "low_since": T0, "last_low": T0, "retunes": 9, "last_retune": T0,
                         "silent_since": None})
    run(r, 0, 55, deaf)
    assert all(s["state"] == "ok" for s in r.h.model(T0 + 55)["p25"].values())
    run(r, 60, H.CC_FALLBACK_HUNG_S + COVER_DOWN_S - TICK, deaf)
    assert urgent(r) == []
    run(r, H.CC_FALLBACK_HUNG_S + COVER_DOWN_S, H.CC_FALLBACK_HUNG_S + COVER_DOWN_S, deaf)
    assert urgent(r) == ["MRRS down 5 min: control channel not decoding"]
    r = Rig(channels=PAGING)
    run(r, 0, 3600, lambda: with_mrrs(heard=r.hub.now))   # running, decoding: never
    assert r.n.msgs == []


def test_a_system_with_no_dongle_or_off_is_no_alert_and_the_countys_signal_is_no_second_alert():
    r = Rig(channels=PAGING)
    off = with_mrrs({**OK})
    for j in off["p25_systems"][0]["jobs"]:
        j["sdr"] = None
    run(r, 0, 3600, lambda: dict(off, radios=with_mrrs(heard=r.hub.now)["radios"]))   # not run: nothing to say
    assert r.n.msgs == []
    # the county's own trunk-recorder hung: its one cover alert, never a "cover:westchester" or a second push
    r = Rig(channels=PAGING)
    hung = with_mrrs({"westchester": {"state": "hung", "since": T0, "reason": "control channel 0/s"},
                      "mrrs": {"state": "ok", "since": T0 - 60, "reason": ""}})
    run(r, 0, COVER_DOWN_S, hung)
    assert urgent(r) == ["Fire/EMS 15 down 5 min: control channel 0/s"]
    assert [k for k in r.keys() if k.startswith("cover:")] == ["cover:Fire/EMS 15"]


def test_the_station_sends_its_signal_in_the_contracts_shape(tmp_path):
    """status["p25"] as the station builds it from the service's status: what the schema says (and statusshape takes)."""
    from sizeup.cloud import statusshape
    from sizeup.radio import recorder as rec
    county, mrrs, pop, _logs, _d = service(tmp_path)
    ask_county(tmp_path)
    ask_system(tmp_path, {0: "pd-a"})
    county.step(1000.0, mono=1000.0)
    mrrs.step(1000.0, mono=1000.0)
    pop.started[-1].code = 1
    mrrs.lines.extend(STOPPED)
    mrrs.step(1001.0, mono=1001.0)
    u = rec.UnitRecorder.__new__(rec.UnitRecorder)
    u.status_path = trunkrecd.system_status_path("mrrs", str(tmp_path / "run" / "status.json"))
    sig = rec.p25_signal(u, now=1002.0)
    assert sig == {"state": "down", "since": 1001.0,
                   "reason": "trunk-recorder exited (1): (error) Source 0 has stopped receiving samples - Terminating "
                             "trunk recorder"}
    assert statusshape.problem({"p25": {"mrrs": sig}}) is None
    assert statusshape.problem({"p25": {"mrrs": dict(sig, since="later")}}) == "status.p25.*.since: a number or null"
    # the service gone quiet: down since its last report
    sig = rec.p25_signal(u, now=1001.0 + trunkrecd.STALE_S + 30)
    assert sig["state"] == "down" and sig["since"] == 1001.0 and "isn't reporting" in sig["reason"]


def test_a_dongle_held_by_another_app_is_a_handover_never_a_page():
    """The review's case: MRRS's dongle handed to shortfinal (or the ADS-B / AIS decoder). The station's signal leaves a
    held system out; its row says "held". Neither the signal's absence nor the row is an outage, with or without the
    station's "p25" key."""
    for p25 in (None, {**OK}):                           # a station before the signal; one that sends it without MRRS
        r = Rig(channels=PAGING)
        run(r, 0, 2 * 3600, lambda: with_mrrs(p25, row_state="held", heard=r.hub.now))
        assert r.n.msgs == [] and r.keys() == [], p25
    # and a row that says "down" is no outage either when the station sends its own signal (it judged MRRS off)
    r = Rig(channels=PAGING)
    run(r, 0, 3600, lambda: with_mrrs({**OK}, row_state="down", heard=r.hub.now))
    assert r.n.msgs == []


def test_a_system_under_a_reception_test_is_never_in_the_signal(tmp_path):
    """#410: a reception test gives the system a dongle job (app.assign) at a site that may decode nothing: that is the
    test's finding, never "MRRS down" for the hours it runs."""
    from types import SimpleNamespace
    import sizeup.app as appmod
    from sizeup.radio import recorder as rec
    calls = []

    def signal(r):
        calls.append(r)
        return {"state": "hung", "since": T0, "reason": "control channel 0/s"}
    rt = SimpleNamespace(probe=object(), recorder="mrrs-recorder", running=lambda assigned: [0],
                         system=SimpleNamespace(name="mrrs"))
    app = SimpleNamespace(assign={"00000201": "MRRS 770"}, recorder=None, p25=None, shared=True, systems={"mrrs": rt})
    orig = rec.p25_signal
    rec.p25_signal = signal
    try:
        assert appmod.App.p25_status(app) == {} and calls == []
        rt.probe = None                                  # the test over: judged again
        assert appmod.App.p25_status(app) == {"mrrs": signal(None)}
    finally:
        rec.p25_signal = orig


def test_muting_a_known_mrrs_outage_never_mutes_fire_ems_15_nor_the_reverse():
    from tests.test_dispatch_coverage import p25_gone
    both = lambda: dict(p25_gone(), p25={**OK, "mrrs": {"state": "down", "since": T0, "reason": "crash-looping"}},
                        **{k: v for k, v in with_mrrs().items() if k == "p25_systems"})
    assert H.alert_kind("p25down:MRRS") == "p25down" and H.alert_kind("cover:Fire/EMS 15") == "cover"
    assert "p25down" in H.MUTE_KINDS and "p25down" in H.MUTE_HINTS and "p25down" in H.MUTE_TIMED_ONLY
    r = Rig(channels=PAGING)
    r.h.mutes = lambda: {"p25down": {"until": T0 + 24 * 3600}}
    run(r, 0, COVER_DOWN_S, both)
    assert urgent(r) == ["Fire/EMS 15 down 5 min: SDR 103 gone"]          # the county still pages
    assert {"cover:Fire/EMS 15", "p25down:MRRS"} <= set(r.keys())         # (MRRS on Health, not pushed)
    r = Rig(channels=PAGING)
    r.h.mutes = lambda: {"cover": {"until": T0 + 24 * 3600}}
    run(r, 0, COVER_DOWN_S, both)
    assert urgent(r) == ["MRRS down 5 min: crash-looping"]               # MRRS still pages


def test_only_another_p25_systems_spell_is_kept_out_of_the_updates_switch():
    """The switch window (the updater's switch, then UPDATE_GRACE_S) holds every dispatch alert's start. A spell that
    BEGAN inside it: the county's cover:Fire/EMS 15 counts from when it began, as it always did (paged at its since
    + 5 min, once the window is over); another P25 system's p25down:<label> counts from the window's end."""
    from tests.test_dispatch_coverage import ver
    # the switch from T0 - 200 s; its window ends T0 + 100 s (the attempt's end + UPDATE_GRACE_S)
    done = {"state": "current", "since": T0 - 100,
            "last": {"at": T0 - 500, "staged_s": 240, "waited_s": 60, "switch_at": T0 - 200, "seconds": 300,
                     "result": "ok"}}
    hung_at = T0 + 60                                    # (inside the window)

    def county(t):
        return with_mrrs({"westchester": {"state": "hung", "since": hung_at, "reason": "control channel 0/s"},
                          "mrrs": {"state": "ok", "since": T0 - 3600, "reason": ""}}, heard=T0 + t, version=ver(done))

    def mrrs(t):
        return with_mrrs({**OK, "mrrs": {"state": "hung", "since": hung_at, "reason": "control channel 0/s"}},
                         heard=T0 + t, version=ver(done))
    r = Rig(channels=PAGING)
    run(r, 0, 355, lambda: county(r.hub.now - T0))
    assert urgent(r) == []
    run(r, 360, 360, lambda: county(360))                # its since + 5 min (as on main): not the window's end + 5
    assert urgent(r) == ["Fire/EMS 15 down 5 min: control channel 0/s"]
    r = Rig(channels=PAGING)
    run(r, 0, 395, lambda: mrrs(r.hub.now - T0))
    assert urgent(r) == []                               # (it began in the window: counted from its end, T0 + 100)
    run(r, 400, 400, lambda: mrrs(400))
    assert urgent(r) == ["MRRS down 5 min: control channel 0/s"]
