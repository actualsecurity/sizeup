"""An emergency squawk as its own airport pre-alert (#1070; sizeup/aircraft.py's watch, engine.squawk).

Admin: "emergency squawks (7700, 7600, 7500) ... should be treated like gospel, they should be immediate prealerts with
info, not taken in as just evidence". What is held here, in both modes ([atc] prealerts / Settings' airport_prealerts):
  - one ADS-B message never pages; a second within CONFIRM_S does, once (one push per aircraft and episode);
  - "intel": the intel airport pack's squawk event pushes (PD layout, the aircraft's facts), the alarm stays on the
    consoles unpushed; "legacy": the alarm pushes as before, the squawk event is a record at log;
  - a new code (7600 then 7700) pushes again, once; its end is a "cleared" update;
  - never held by the intel policy (no threshold, rate cap or quiet hours); the kill switch still holds;
  - above the push ceiling inside the radius: shown, never pushed;
  - the aircraft's own radio rows join the squawk event as context: never a second pre-alert of it.

Invented aircraft only (hex e0e0e1, N123SA)."""

from __future__ import annotations

import pytest

from sizeup import aircraft as A
from sizeup.aircraft import Plane, Snapshot
from sizeup.intel import airport as air
from tests.test_aircraft import T1, Clock, layer
from tests.test_cad import make_cad
from tests.test_intel import FakeNotifier

HEX = "e0e0e1"


def plane(squawk="7700", alt=1500, lat=41.03, lon=-73.69, seen=0.2, **kw) -> Plane:
    return Plane(hex=HEX, flight="N123SA", reg="N123SA", type="C172", alt_baro=alt, gs=95.0, track=340.0,
                 baro_rate=-400.0, squawk=squawk, lat=lat, lon=lon, seen=seen, seen_pos=seen, category="A1",
                 source="adsb", feed="adsblol", **kw)


class Rig:
    """The watch, the CAD's alarms and the intel engine, wired as sizeup/app.py wires them."""

    def __init__(self, tmp_path, mode="intel"):
        self.clock = Clock(T1)
        self.cad = make_cad(tmp_path, clock=self.clock)
        self.alerts = FakeNotifier()
        self.alerts.enabled = True
        self.cad.alarms.notifier = self.alerts
        self.intel = FakeNotifier()
        self.intel.enabled = True
        self.cad.intel.notifier = self.intel
        self.set_mode(mode)
        self.ly = layer(self.clock)
        intel = lambda: self.cad.intel.airport_mode() == "intel"      # noqa: E731
        self.ly.on_emergency = lambda ev: self.cad.alarms.on_aircraft(ev, push=not intel())
        self.ly.on_clear = lambda ev, aid, why: self.cad.alarms.aircraft_cleared(ev, aid, why, push=not intel())
        self.ly.on_squawk = lambda what, ev, push, why: self.cad.intel.squawk(what, ev, push=push and intel(), why=why)

    def set_mode(self, mode):
        self.cad.settings._commit([("intel", "airport_prealerts", mode)], "test", [("system", "intel/test", None, "t")])
        self.cad.intel.reload()

    def msg(self, p: Plane | None, dt: float = 2.0):
        """One more ADS-B message (dt later): the aircraft as it is now, or gone (None)."""
        self.clock.t += dt
        self.ly.tracks.update(Snapshot(self.clock.t, (p,) if p is not None else ()))
        self.ly.view = self.ly._view()
        self.ly._watch(self.clock.t)

    def events(self):
        return [e for e in self.cad.intel.events.rows("pack = 'airport' AND category = 'squawk'", (), 10)]


@pytest.mark.parametrize("mode", ["intel", "legacy"])
def test_one_message_never_pages_two_within_the_window_page_once(tmp_path, mode):
    r = Rig(tmp_path, mode)
    r.msg(plane())
    assert r.alerts.sent == [] and r.intel.sent == [] and r.cad.alarms.history() == [] and r.ly.pending
    r.msg(plane(), dt=A.CONFIRM_S + 1)                     # too late for the first: this one is the first again
    assert r.cad.alarms.history() == []
    r.msg(plane(), dt=2.0)                                 # a second message within CONFIRM_S: confirmed
    for _ in range(5):
        r.msg(plane(), dt=5.0)                             # the same emergency, on and on: no more pushes
    assert len(r.cad.alarms.history()) == 1                # the console alarm in both modes
    if mode == "intel":
        assert r.alerts.sent == [] and len(r.intel.sent) == 1
        [e] = r.events()
        assert e["mode"] == "push" and e["pushed_at"] is not None and e["aircraft"]["squawk"] == "7700"
    else:
        assert len(r.alerts.sent) == 1 and r.intel.sent == []
        [e] = r.events()
        assert e["mode"] == "log" and e["pushed_at"] is None       # a record: the alarm is the push


def test_a_single_garbled_message_between_good_ones_never_pages(tmp_path):
    r = Rig(tmp_path)
    r.msg(plane(squawk="1200"))
    r.msg(plane(squawk="7700"))                            # one decode says 7700 ...
    r.msg(plane(squawk="1200"))                            # ... the next doesn't
    r.msg(plane(squawk="1200"), dt=10)
    assert r.cad.alarms.history() == [] and r.intel.sent == [] and r.events() == []


def test_the_push_is_the_pd_layout_with_the_aircrafts_facts(tmp_path):
    r = Rig(tmp_path)
    r.cad.intel.public_url = "https://hub.example"
    r.msg(plane())
    r.msg(plane())
    [m] = r.intel.sent
    assert m["title"] == "HPN · Squawk 7700 (emergency) · N123SA" and m["priority"] == 5
    where, when, acft = m["body"].split("\n")
    assert where == "2.4 NM S of HPN" and when.endswith("high")                # distance and bearing from HPN
    assert acft == "N123SA (C172) · 1,500 ft · 95 kt · arriving 34"           # who, type, altitude, speed, phase, runway
    assert m["click"].startswith("https://hub.example/radio?view=all&intel=") and "rotating_light" in m["tags"]


def test_a_new_code_pushes_again_once_and_the_end_is_a_cleared_update(tmp_path):
    r = Rig(tmp_path)
    r.msg(plane(squawk="7600"))
    r.msg(plane(squawk="7600"))
    assert [m["title"] for m in r.intel.sent] == ["HPN · Squawk 7600 (radio failure) · N123SA"]
    r.msg(plane(squawk="7700"))
    r.msg(plane(squawk="7700"))
    r.msg(plane(squawk="7700"), dt=5)
    assert [m["title"] for m in r.intel.sent][1:] == ["HPN · Now squawk 7700 (emergency) · N123SA"]
    assert len(r.events()) == 1                            # one event: the same aircraft's episode
    for _ in range(4):                                     # back to a normal code: the 7600 and 7700 keys end
        r.msg(plane(squawk="1200"), dt=25)
    assert r.intel.sent[-1]["title"] == "HPN · Squawk cleared · N123SA" and r.intel.sent[-1]["priority"] == 3
    assert len(r.intel.sent) == 3 and r.alerts.sent == []
    assert r.cad.intel.events.rows("pack = 'airport'", (), 5)[0]["status"] == "ended"


def test_never_held_by_the_intel_policy_but_the_kill_switch_holds(tmp_path):
    r = Rig(tmp_path)
    r.cad.settings._commit([("intel", "quiet_from", "00:00"), ("intel", "quiet_to", "23:59"),
                            ("intel", "per_hour", 1)], "test", [("system", "intel/test", None, "t")])
    r.cad.intel.reload()
    r.cad.intel.policy.sent = [(r.clock.t, "x")] * 5       # (the hourly cap already spent)
    r.msg(plane())
    r.msg(plane())
    assert len(r.intel.sent) == 1                          # quiet hours and the caps never hold a squawk
    r2 = Rig(tmp_path / "b")
    r2.cad.settings._commit([("intel", "push", False)], "test", [("system", "intel/test", None, "t")])
    r2.cad.intel.reload()
    r2.msg(plane())
    r2.msg(plane())
    assert r2.intel.sent == [] and r2.events()[0]["suppressed"] == "off"


def test_above_the_push_ceiling_it_is_shown_and_never_pushed(tmp_path):
    r = Rig(tmp_path)
    r.msg(plane(alt=30000))
    r.msg(plane(alt=30000))
    assert r.cad.alarms.history() == [] and r.intel.sent == [] and r.alerts.sent == []
    [e] = r.events()
    assert e["mode"] == "map" and e["aircraft"]["alt"] == 30000          # on the map and the Intel page


def test_its_own_radio_rows_are_context_never_a_second_pre_alert(tmp_path):
    r = Rig(tmp_path)
    r.msg(plane())
    r.msg(plane())
    [p] = [x for x in r.ly.view if x.get("hex") == HEX]
    r.cad.intel.airport = air.AirportContext(aircraft=lambda: [{**p, "flight": "N123SA"}], clock=r.clock)
    r.cad.comms.record({"id": "s1-t0", "start": r.clock.t, "end": r.clock.t + 3, "source": "HPN Tower",
                        "source_key": "air:HPN Tower", "system": "airband", "group": "Airband", "service": "air",
                        "unit": "", "text": "tower, November one two three Sierra Alpha, mayday mayday, engine failure",
                        "status": "done", "model": "whisper"})
    r.cad.intel.consider("s1-t0")
    r.cad.intel.drain()
    [e] = r.events()
    assert "s1-t0" in e["traffic_ids"] and len(r.intel.sent) == 1
    assert r.cad.intel.events.rows("pack = 'airport' AND category != 'squawk'", (), 5) == []
