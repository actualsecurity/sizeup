"""A dongle missing from librtlsdr's list for a moment isn't unplugged (#1633): the hub raised "SDR gone" for the South 2
dongle for 5 s while its receiver ran on. The station as tests/test_antenna_groups.py fakes it; made-up serials."""

from __future__ import annotations

import pytest

import sizeup.app as appmod
from tests.test_antenna_groups import P25, grouped, rig  # noqa: F401 - rig: the fixture


RATE = "[2030-01-01 00:00:00.000000] (info)   [county] Control Channel Message Decode Rate: {}/sec"


@pytest.fixture
def st(rig, monkeypatch):  # noqa: F811
    """The station with its dongles' jobs up; kernel: what /sys has."""
    plugged, _logs, make = rig
    app = grouped(make)
    kernel = {sd: "1-1" for sd in ("uhf-a", "uhf-b", "uhf-c")}
    monkeypatch.setattr(appmod.usbreset, "ports", lambda: dict(kernel))
    app._receiver("South 2").state = "ok"
    return app, plugged, kernel


def here(app, sd):
    return next(r["present"] for r in app.sdr()["sdrs"] if r["serial"] == sd)


def drop(plugged, sd):
    plugged[:] = [d for d in plugged if sd not in (d, *(d if isinstance(d, tuple) else ()))]


def test_a_dongle_the_kernel_has_and_whose_receiver_runs_is_not_gone(st):
    app, plugged, _kernel = st
    assert app.assign["uhf-b"] == "South 2" and here(app, "uhf-b")
    drop(plugged, "uhf-b")
    assert here(app, "uhf-b")


def test_a_dongle_pulled_out_is_gone_at_once_though_its_receiver_has_not_stalled_yet(st):
    app, plugged, kernel = st
    drop(plugged, "uhf-b")
    del kernel["uhf-b"]
    assert not here(app, "uhf-b")


def test_a_dongle_the_kernel_has_but_whose_receiver_is_down_is_reported_at_once(st):
    app, plugged, _kernel = st
    drop(plugged, "uhf-b")
    app._receiver("South 2").state = "down"
    assert not here(app, "uhf-b")


def test_the_countys_dongle_goes_by_its_recorder(st, monkeypatch):
    app, plugged, _kernel = st
    assert app.assign["uhf-a"] == P25
    drop(plugged, "uhf-a")
    state = {"state": "ok"}
    monkeypatch.setattr(app.recorder, "status", lambda: dict(state))
    monkeypatch.setattr(app.recorder, "on", lambda: "uhf-a")
    app.recorder.cc.feed(RATE.format(40))
    assert here(app, "uhf-a")
    state["state"] = "absent"
    assert not here(app, "uhf-a")
    state["state"] = "ok"
    monkeypatch.setattr(app.recorder, "on", lambda: "uhf-c")        # its recorder runs, but on another dongle
    assert not here(app, "uhf-a")


def test_without_the_kernels_list_it_is_as_before(st, monkeypatch):
    app, plugged, _kernel = st
    monkeypatch.setattr(appmod.usbreset, "ports", lambda: {})       # (not Linux)
    drop(plugged, "uhf-b")
    assert not here(app, "uhf-b")


def test_an_idle_dongle_the_kernel_has_is_not_gone(st):
    app, plugged, _kernel = st
    app.assign["uhf-c"] = "Off"
    drop(plugged, "uhf-c")
    assert app._still_here("uhf-c")                 # (listed in the config: a row of its own in the status)
    del _kernel["uhf-c"]
    assert not app._still_here("uhf-c")


def test_a_recorder_that_is_up_but_decodes_nothing_does_not_hide_its_dongle(st, monkeypatch):
    app, plugged, _kernel = st
    drop(plugged, "uhf-a")
    monkeypatch.setattr(app.recorder, "status", lambda: {"state": "ok"})
    monkeypatch.setattr(app.recorder, "on", lambda: "uhf-a")
    cc, t = app.recorder.cc, [1000.0]
    monkeypatch.setattr(cc, "clock", lambda: t[0])
    monkeypatch.setattr(cc, "mono", lambda: t[0])

    def lines(rate, secs):
        """Its rate lines, one every 3 s; the seconds until the dongle counted as gone (None: it never did)."""
        for i in range(0, secs, 3):
            t[0] += 3.0
            if rate is not None:
                cc.feed(RATE.format(rate))
            if not here(app, "uhf-a"):
                return i + 3
        return None

    assert not here(app, "uhf-a")                   # nothing logged since this process started: not known to decode
    assert lines(40, 30) is None
    assert lines(0, 12) is None and lines(40, 6) is None            # a short dip
    assert lines(0, 60) in (18, 21)                                 # 0/s for longer: stuck
    assert lines(40, 9) is None
    assert lines(None, 60) == 18                                    # no line at all any more
    assert lines(None, 60) == 3                                     # and it stays so


def test_another_p25_systems_dongle_is_reported_as_before(rig, monkeypatch):  # noqa: F811
    plugged, _logs, make = rig
    app = grouped(make)
    sd = app._program_on("MRRS 770") or next(s for s, j in app.assign.items() if j == "MRRS 770")
    monkeypatch.setattr(appmod.usbreset, "ports", lambda: {sd: "1-1"})
    monkeypatch.setattr(app, "_program_on", lambda job: sd)
    monkeypatch.setattr(app._sys_jobs["MRRS 770"][0].recorder, "status", lambda: {"state": "ok"})
    drop(plugged, sd)
    assert not app._still_here(sd)


def test_two_dongles_that_did_not_answer_are_not_two_without_a_serial(st):
    app, plugged, kernel = st
    plugged[:] = [(i, p, "" if s in ("uhf-b", "uhf-c") else s) for i, p, s in plugged]
    assert app.sdr()["duplicates"] == [] and app.usb()["duplicates"] == []
    assert app._watch_ambiguous(list(plugged)) == [] and not app._ambiguous      # nor logged as such
    del kernel["uhf-b"], kernel["uhf-c"]                            # two that really have none
    kernel["net-adapter"] = "1-2"                                   # another device of that maker says nothing about them
    assert [d["serial"] for d in app.sdr()["duplicates"]] == [""]


def test_two_dongles_with_one_real_serial_are_still_reported(st):
    app, plugged, _kernel = st
    plugged[:] = [(i, p, "uhf-b" if s == "uhf-c" else s) for i, p, s in plugged]
    assert [d["serial"] for d in app.sdr()["duplicates"]] == ["uhf-b"]
