"""An emergency squawk as its own airport pre-alert (#1070; sizeup/aircraft.py's watch, engine.squawk).

Admin: "emergency squawks (7700, 7600, 7500) ... should be treated like gospel, they should be immediate prealerts with
info, not taken in as just evidence". What is held here, in both modes ([atc] prealerts / Settings' airport_prealerts):
  - one ADS-B message never pages; a second, distinct one within CONFIRM_S does, once (one push per aircraft and
    episode); a message is its feed's own time of it (a cached snapshot or a skewed clock is no second one); none
    newer and none saying otherwise by CONFIRM_S: it pages anyway (the fail-safe);
  - "intel" with squawk_topic "intel": the intel airport pack's squawk event pushes (PD layout, the aircraft's
    facts), the alarm stays on the consoles unpushed, unless that push didn't go out (intel off, its rule off, no
    intel topic, not the leader, the kill switch, a failed delivery): then the alarm pushes. squawk_topic "alerts"
    (the default) and "legacy": the alarm pushes as before, the squawk event is a record;
  - a new code (7600 then 7700) pushes again, once; its end is an update worded by its reason, through the path that
    paged its start;
  - never held by the intel policy (no threshold, rate cap or quiet hours) nor the watch's hourly cap;
  - above the push ceiling inside the radius: shown, never pushed; one alarmed that climbs over it stays alarmed;
  - the aircraft's own radio rows join the squawk event as context once it paged: never a second pre-alert of it.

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


def plane(squawk="7700", alt=1500, lat=41.03, lon=-73.69, seen=0.2, feed="adsblol", **kw) -> Plane:
    return Plane(hex=HEX, flight="N123SA", reg="N123SA", type="C172", alt_baro=alt, gs=95.0, track=340.0,
                 baro_rate=-400.0, squawk=squawk, lat=lat, lon=lon, seen=seen, seen_pos=seen, category="A1",
                 source="adsb", feed=feed, **kw)


class Rig:
    """The watch, the CAD's alarms and the intel engine, wired as sizeup/app.py wires them (wire_squawks). mode
    "intel" routes the squawk through intel (squawk_topic "intel") unless topic says otherwise."""

    def __init__(self, tmp_path, mode="intel", topic="intel"):
        self.clock = Clock(T1)
        self.cad = make_cad(tmp_path, clock=self.clock)
        self.alerts = FakeNotifier()
        self.alerts.enabled = True
        self.cad.alarms.notifier = self.alerts
        self.intel = FakeNotifier()
        self.intel.enabled = True
        self.cad.intel.notifier = self.intel
        self.set("squawk_topic", topic)
        self.set_mode(mode)
        self.ly = layer(self.clock)
        air.wire_squawks(self.ly, self.cad.alarms, self.cad.intel)

    def set(self, key, value):
        self.cad.settings._commit([("intel", key, value)], "test", [("system", "intel/test", None, "t")])
        self.cad.intel.reload()

    def set_mode(self, mode):
        self.set("airport_prealerts", mode)

    def snap(self, snap: Snapshot, dt: float = 2.0):
        """A feed's snapshot as it is (its own clock and ages), dt later on the hub's clock."""
        self.clock.t += dt
        self.ly.tracks.update(snap)
        self.ly.view = self.ly._view()
        self.ly._watch(self.clock.t)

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
    r.msg(plane(), dt=7.0)                                 # a second message 7 s on, within CONFIRM_S: confirmed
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
        assert e["mode"] == "log" and e["pushed_at"] is not None   # a record: the alarm is the push (its page noted)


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
    assert r.intel.sent[-1]["title"] == "HPN · Squawk cleared (now 1200) · N123SA" and r.intel.sent[-1]["priority"] == 2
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
    assert len(r2.alerts.sent) == 1                        # ... and the alarm pages instead (#1070 review)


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


# -- the #1070 review ------------------------------------------------------------------------------------------------------

START = "HPN · Squawk 7700 (emergency) · N123SA"


def test_a_cached_snapshot_combined_again_is_one_message_never_a_second(tmp_path):
    """The same feed answer, combined again round after round (another feed's newer answer moving the combined
    clock, the hub's clock moving on): one message, never its own confirmation. A newer message of it confirms."""
    r = Rig(tmp_path)
    cached = Snapshot(r.clock.t, (plane(),))
    for i in range(5):
        other = Snapshot(cached.now + 2.0 * (i + 1), ())           # the receiver's newer (empty) answer
        r.snap(A.combine([("adsblol", cached), ("receiver", other)]))
    assert r.cad.alarms.history() == [] and r.intel.sent == [] and r.alerts.sent == []
    r.snap(A.combine([("adsblol", Snapshot(cached.now + 11.0, (plane(),))), ("receiver", other)]))
    assert [m["title"] for m in r.intel.sent] == [START] and len(r.cad.alarms.history()) == 1


def test_a_feed_clock_off_the_hubs_never_confirms_one_message_by_itself(tmp_path):
    r = Rig(tmp_path)
    one = Snapshot(r.clock.t - 3600.0, (plane(seen=0.2),))         # the feed's clock an hour behind the hub's
    for dt in (1.0, 1.5, 0.7, 3.0):
        r.snap(one, dt=dt)
    assert r.cad.alarms.history() == [] and r.intel.sent == []
    r.snap(Snapshot(one.now + 3.0, (plane(seen=0.4),)), dt=3.0)    # its next message, 3 s on the feed's own clock
    assert [m["title"] for m in r.intel.sent] == [START]


@pytest.mark.parametrize("gap", [7.0, 12.0, 25.0])
def test_a_squawk_heard_every_few_seconds_pages_at_its_second_message(tmp_path, gap):
    """Before the review a 7700 every 7 s for 140 s never paged (6 s window). Now: at its second message."""
    r = Rig(tmp_path)
    r.msg(plane())
    r.msg(plane(), dt=gap)
    assert [m["title"] for m in r.intel.sent] == [START]
    for _ in range(int(140 / gap)):
        r.msg(plane(), dt=gap)
    assert len(r.intel.sent) == 1 and len(r.cad.alarms.history()) == 1 and r.alerts.sent == []


def test_one_message_then_silence_pages_at_the_end_of_the_window(tmp_path):
    """The fail-safe: one message and nothing newer (it may have gone down, or only one slow feed has it): paged once
    CONFIRM_S is out, never lost. Then it is no longer reported: an end that says so, never "cleared"."""
    r = Rig(tmp_path)
    r.msg(plane())
    first = r.clock.t
    while r.clock.t - first < A.CONFIRM_S - 2:
        r.msg(None)
        assert r.intel.sent == []
    for _ in range(3):
        r.msg(None)
    assert [m["title"] for m in r.intel.sent] == [START] and len(r.cad.alarms.history()) == 1
    for _ in range(5):
        r.msg(plane(seen=40.0), dt=20)                     # its last message ages out: no longer reported
    assert r.intel.sent[-1]["title"] == "HPN · No longer heard · N123SA" and r.alerts.sent == []


def test_a_garbled_one_is_never_paged_by_the_fail_safe(tmp_path):
    r = Rig(tmp_path)
    r.msg(plane(squawk="7700"))
    r.msg(plane(squawk="1200"))                            # the next message of the same feed says otherwise
    for _ in range(20):
        r.msg(None)
    assert r.cad.alarms.history() == [] and r.intel.sent == [] and r.alerts.sent == [] and not r.ly.pending


def test_only_the_feed_that_reported_it_is_read_again_and_only_while_it_waits():
    clock = Clock(T1)
    ly = layer(clock, feeds=("adsblol", "adsbfi"), primary="adsblol",
               adsbfi_url="https://fi.example/lat/{lat}/lon/{lon}/dist/{radius}")
    ly.on_emergency = lambda ev: 1
    lol, fi = (next(f for f in ly.feeds if f.key == k) for k in ("adsblol", "adsbfi"))
    base = (ly.interval(lol, False), ly.interval(fi, False))
    ly.tracks.update(Snapshot(clock.t, (plane(feed="adsbfi"),)))      # only the secondary has it
    ly._watch(clock.t)
    assert ly.recheck == {"adsbfi"} and ly.interval(fi, False) == A.CONFIRM_RECHECK_S
    assert ly.interval(lol, False) == base[0]                         # (not the primary: it doesn't have it)
    clock.t += A.CONFIRM_S + 1
    ly._watch(clock.t)                                                # no second message: alarmed (fail-safe) ...
    assert ly.emerg and ly.recheck == set() and (ly.interval(lol, False), ly.interval(fi, False)) == base   # ... no more
    ly2 = layer(clock, feeds=("adsblol", "adsbfi"), primary="adsblol",
                adsbfi_url="https://fi.example/lat/{lat}/lon/{lon}/dist/{radius}")
    ly2.on_emergency = lambda ev: 1
    ly2.tracks.update(Snapshot(clock.t, (plane(feed="adsbfi"),)))
    ly2._watch(clock.t)
    clock.t += 3
    ly2.tracks.update(Snapshot(clock.t, (plane(feed="adsbfi"),)))
    ly2._watch(clock.t)                                               # confirmed: the fast reads stop at once
    assert ly2.emerg and ly2.recheck == set()


@pytest.mark.parametrize("why", ["intel off", "rule off", "category off", "no topic", "not the leader", "kill switch",
                                 "squawk topic alerts", "legacy"])
def test_the_alarm_pages_whenever_the_intel_push_did_not_go_out(tmp_path, why):
    """#1070 review: in intel mode the alarm was unpushed whatever intel did. Now it pushes unless the intel squawk push
    went out; and its end goes the same way."""
    r = Rig(tmp_path, mode="legacy" if why == "legacy" else "intel", topic="alerts" if why == "squawk topic alerts" else "intel")
    t = [("system", "intel/test", None, "t")]
    if why == "intel off":
        r.set("enabled", False)
    elif why == "rule off":
        r.cad.settings._commit([("intel_rules", "air.squawk", {"enabled": False})], "test", t)
        r.cad.intel.reload()
    elif why == "category off":
        r.cad.settings._commit([("intel_packs", "airport", {"categories": {"squawk": {"mode": "off"}}})], "test", t)
        r.cad.intel.reload()
    elif why == "no topic":
        r.intel.enabled = False
    elif why == "not the leader":
        r.cad.intel.leader = lambda: False
    elif why == "kill switch":
        r.set("push", False)
    r.msg(plane())
    r.msg(plane())
    assert r.intel.sent == [] and len(r.alerts.sent) == 1 and len(r.cad.alarms.history()) == 1
    for _ in range(4):
        r.msg(plane(squawk="1200"), dt=25)
    assert r.intel.sent == [] and len(r.alerts.sent) == 2              # its end: the alarm's "Ended"


def test_a_failed_delivery_pages_the_alarm_and_its_end_goes_that_way(tmp_path):
    class Failing(FakeNotifier):
        enabled = True

        def __init__(self):
            super().__init__()
            self.dones = []

        def send(self, title, body, priority=3, tags=(), click="", who=None, actions=(), done=None):
            self.dones.append(done)
            return super().send(title, body, priority, tags, click)

    r = Rig(tmp_path)
    r.intel = Failing()
    r.cad.intel.notifier = r.intel
    r.msg(plane())
    r.msg(plane())
    assert [m["title"] for m in r.intel.sent] == [START] and r.alerts.sent == []
    r.intel.dones[0]({"ok": False, "at": r.clock.t, "status": 502, "error": "bad gateway"})   # ntfy never took it
    assert len(r.alerts.sent) == 1                                    # the alarm pages it now
    for _ in range(4):
        r.msg(plane(squawk="1200"), dt=25)
    assert len(r.intel.sent) == 1 and len(r.alerts.sent) == 2         # its end: the alarm's, once


def test_a_squawk_is_never_held_by_the_watchs_hourly_cap(tmp_path):
    r = Rig(tmp_path)
    r.ly.raised.extend([r.clock.t] * A.MAX_ALARMS)                    # the hour's alarms spent
    r.msg(plane())
    r.msg(plane())
    assert [m["title"] for m in r.intel.sent] == [START] and len(r.cad.alarms.history()) == 1


def test_a_mayday_of_an_aircraft_whose_squawk_is_only_shown_is_its_own_pre_alert(tmp_path):
    """#1070 review: the squawk at map (over the push ceiling) never swallows its aircraft's MAYDAY."""
    r = Rig(tmp_path)
    r.msg(plane(alt=30000))
    r.msg(plane(alt=30000))
    [p] = [x for x in r.ly.view if x.get("hex") == HEX]
    r.cad.intel.airport = air.AirportContext(aircraft=lambda: [{**p, "flight": "N123SA"}], clock=r.clock)
    r.cad.comms.record({"id": "m1-t0", "start": r.clock.t, "end": r.clock.t + 3, "source": "HPN Tower",
                        "source_key": "air:HPN Tower", "system": "airband", "group": "Airband", "service": "air",
                        "unit": "", "text": "tower, November one two three Sierra Alpha, mayday mayday, engine failure",
                        "status": "done", "model": "whisper"})
    r.cad.intel.consider("m1-t0")
    r.cad.intel.drain()
    assert [m["title"] for m in r.intel.sent] == ["HPN · Aircraft emergency"]
    [e] = r.events()
    assert "m1-t0" not in e["traffic_ids"] and e["mode"] == "map"


@pytest.mark.parametrize("where, defers", [({"alt": 30000}, False),                      # shown only (map)
                                           ({"lat": 41.16, "lon": -73.59, "alt": 9000}, False),   # pushed, overhead 7 NM out
                                           ({}, True)])                                    # pushed, arriving 2.4 NM S
def test_roll_the_trucks_defers_only_to_a_pushed_squawk_at_hpn(tmp_path, where, defers):
    """#1070 review: an ARFF call that names no aircraft defers to a squawk only when that squawk paged and its
    aircraft is at HPN (arriving, departing, on the ground, or within 5 NM): an overflight's never takes it."""
    r = Rig(tmp_path)
    r.msg(plane(**where))
    r.msg(plane(**where))
    before = len(r.intel.sent)
    r.cad.comms.record({"id": "k1-t0", "start": r.clock.t, "end": r.clock.t + 3, "source": "HPN Tower",
                        "source_key": "air:HPN Tower", "system": "airband", "group": "Airband", "service": "air",
                        "unit": "", "text": "roll the trucks", "status": "done", "model": "whisper"})
    r.cad.intel.consider("k1-t0")
    r.cad.intel.drain()
    assert [m["title"] for m in r.intel.sent[before:]] == ([] if defers else ["HPN · ARFF / trucks rolling"])


def test_climbing_over_the_push_ceiling_while_squawking_never_ends_it(tmp_path):
    r = Rig(tmp_path)
    r.msg(plane())
    r.msg(plane())
    for _ in range(6):
        r.msg(plane(alt=30000), dt=20)                     # over the ceiling for 2 min, still squawking
    assert [m["title"] for m in r.intel.sent] == [START] and r.alerts.sent == []
    [e] = r.events()
    assert e["status"] == "open" and r.ly.emerg and r.cad.alarms.history()[0]["ack_at"] is None


def test_a_flip_mid_episode_ends_it_through_the_path_that_paged_it(tmp_path):
    r = Rig(tmp_path)                                      # intel pages it ...
    r.msg(plane())
    r.msg(plane())
    r.set_mode("legacy")                                   # ... the switch flips mid-episode
    for _ in range(4):
        r.msg(plane(squawk="1200"), dt=25)
    assert [m["title"] for m in r.intel.sent] == [START, "HPN · Squawk cleared (now 1200) · N123SA"]
    assert r.alerts.sent == []                             # one end, intel's
    r2 = Rig(tmp_path / "b", mode="legacy")                # the alarm pages it ...
    r2.msg(plane())
    r2.msg(plane())
    r2.set_mode("intel")
    for _ in range(4):
        r2.msg(plane(squawk="1200"), dt=25)
    assert r2.intel.sent == [] and len(r2.alerts.sent) == 2           # its start and its one end, the alarm's


def test_the_end_is_worded_by_its_reason():
    assert air.end_words("squawk ended (now 1200)") == "Squawk cleared (now 1200)"
    assert air.end_words("emergency ended") == "Emergency cleared"
    assert air.end_words("no longer reported") == "Ended: no longer reported"
    assert air.end_words("") == "Ended: no longer reported"


def test_lost_and_heard_again_stays_intels_and_is_never_a_second_page(tmp_path):
    """The end and "Heard again" through the path that paged, one word in ten minutes (#1467)."""
    r = Rig(tmp_path)
    r.msg(plane())
    r.msg(plane())
    for _ in range(15):                                        # 30 minutes of a lost / heard cycle
        for _ in range(3):
            r.msg(plane(), dt=5)
        for _ in range(25):
            r.msg(None, dt=5)
    titles = [m["title"] for m in r.intel.sent]
    assert titles[:3] == [START, "HPN · No longer heard · N123SA",
                          "HPN · Heard again: squawk 7700 (emergency) · N123SA"]
    assert len(titles) <= 4 and r.alerts.sent == [] and len(r.cad.alarms.history()) == 1
    assert [m["priority"] for m in r.intel.sent] == [5, 3, 5, 2][:len(titles)]
