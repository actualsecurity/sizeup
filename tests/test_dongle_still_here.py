"""A dongle missing from librtlsdr's list for a moment isn't unplugged (#1633): the hub raised "SDR gone" for the South 2
dongle for 5 s while its receiver ran on. The station as tests/test_antenna_groups.py fakes it; made-up serials."""

from __future__ import annotations

import pytest

import sizeup.app as appmod
from tests.test_antenna_groups import P25, grouped, rig  # noqa: F401 - rig: the fixture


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
