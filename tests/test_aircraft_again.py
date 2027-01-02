"""An emergency that is not heard for a while and comes back (#1467): the same alarm is on again, on the screens, the
app's API and the phones, also after a restart. An ending only for want of hearing says no more than that."""
from __future__ import annotations

import pytest

from sizeup import aircraft as A
from sizeup.cad.airport_alerts import AircraftPreAlerts
from sizeup.push import rule
from tests.test_aircraft import layer, squawking
from tests.test_push import Hub, alert_of, sounds

NEAR, GONE = "Aircraft emergency near HPN", "Aircraft emergency: no longer heard"


class Sky:
    """The watch of one run of the hub, over the push tests' CAD and clock."""

    def __init__(self, hub):
        self.hub, cad = hub, hub.cad
        self.ly = layer(hub.clock)
        self.ly.on_emergency = lambda ev: cad.alarms.on_aircraft(ev, push=False)
        self.ly.on_clear = lambda ev, aid, why: cad.alarms.aircraft_cleared(ev, aid, why, push=False)
        self.ly.on_again = cad.alarms.aircraft_again
        self.ly.prealerts = AircraftPreAlerts(cad.airport_alerts, cad)

    def feed(self, planes, s: float):
        """`planes` for s seconds, a message every 5 s, the push service looking as often."""
        for _ in range(int(s // 5)):
            self.hub.clock.t += 5
            self.ly.tracks.update(A.Snapshot(self.hub.clock.t, planes))
            self.ly.view = self.ly._view()
            self.ly._watch(self.hub.clock.t)
            self.hub.svc.tick()

    def heard(self, s=15, **kw):
        self.feed(squawking(t=self.hub.clock.t, **kw).planes, s)

    def silent(self, s=150):
        self.feed((), s)


@pytest.fixture
def hub(tmp_path):
    return Hub(tmp_path)


def alarm(hub) -> dict:
    [a] = hub.cad.alarms.history()                               # never a second one
    return hub.cad.alarms.get(a["id"])


def prealert(hub) -> dict:
    [r] = hub.cad.store.q("SELECT status, data FROM airport_alerts")
    return r


def last(hub):
    p = hub.sns.sent[-1][1]["aps"]
    return p["alert"]["title"], "sound" in p, p["interruption-level"]


@pytest.mark.parametrize("acked", [False, True])
def test_ended_for_want_of_hearing_back_on_and_ended_again(hub, acked):
    hub.phone()
    sky = Sky(hub)
    sky.heard()
    aid = alarm(hub)["id"]
    assert titles_of(hub) == [NEAR] and sounds(hub) == [True]
    if acked:
        hub.cad.alarms.acknowledge(aid, {"operator": "Lt. Example"})
    sky.silent()
    a = alarm(hub)
    assert a["ended_at"] and a["ended_why"].startswith("ADS-B: no longer reported · last heard ")
    assert last(hub) == (GONE, False, "passive")
    assert alert_of(hub)[1].startswith("Last heard ") and "900 ft" in alert_of(hub)[1]
    sky.heard()                                                  # within 10 minutes of its sound: silent
    a = alarm(hub)
    assert a["ended_at"] is None and a["ended_why"] == "" and prealert(hub)["status"] == "open"
    assert (a["ack_by"], bool(a["ack_at"])) == (("Lt. Example", True) if acked else ("", False))
    assert last(hub) == (NEAR, False, "active") and f'"alarm_id": {aid}' in prealert(hub)["data"]
    sky.silent()
    assert alarm(hub)["ended_at"] and prealert(hub)["status"] == "ended"
    assert last(hub) == (GONE, False, "passive") and sum(sounds(hub)) == 1


def titles_of(hub):
    return [p["aps"]["alert"]["title"] for _, p, _ in hub.sns.sent]


def test_back_more_than_ten_minutes_after_it_last_sounded_it_sounds_again(hub):
    hub.phone()
    sky = Sky(hub)
    sky.heard()
    sky.silent()
    hub.clock.t += rule.RESOUND_S
    n = len(hub.sns.sent)
    sky.heard(30)
    assert [(p["aps"]["alert"]["title"], "sound" in p["aps"]) for _, p, _ in hub.sns.sent[n:]] == [(NEAR, True)]


@pytest.mark.parametrize("acked", [False, True])
def test_back_after_a_restart_it_is_the_same_alarm(hub, acked):
    hub.phone()
    sky = Sky(hub)
    sky.heard()
    aid = alarm(hub)["id"]
    if acked:
        hub.cad.alarms.acknowledge(aid, {"operator": "Lt. Example"})
    sky.silent()
    hub.svc.store.close()
    hub.svc = hub.make()
    after = Sky(hub)                                             # a new process: nothing in memory
    after.heard()
    assert alarm(hub)["ended_at"] is None and prealert(hub)["status"] == "open" and last(hub)[0] == NEAR
    assert after.ly.emerg[f"a5bf1b:7700"]["alarm"] == aid
    after.silent()
    assert alarm(hub)["ended_at"] and last(hub) == (GONE, False, "passive")


def test_a_phone_still_waiting_for_the_first_one_gets_it_loud_when_it_is_back(hub):
    hub.phone()
    real = hub.svc._may
    hub.svc._may = lambda *a: (None, "")                         # the person can't be checked: queued, nothing gets out ...
    sky = Sky(hub)
    sky.heard()
    assert hub.rows() and hub.sns.sent == []
    sky.silent()                                                 # ... until it is over
    hub.svc._may = real
    sky.silent(60)
    assert hub.sns.sent == []
    sky.heard(30)
    assert last(hub)[:2] == (NEAR, True)


def test_ended_is_said_only_for_a_squawk_changed_or_a_landing(hub):
    hub.phone()
    sky = Sky(hub)
    sky.heard()
    sky.feed(squawking(squawk="1200", t=hub.clock.t).planes, 5)
    for _ in range(30):
        sky.feed(squawking(squawk="1200", t=hub.clock.t + 5).planes, 5)
    assert alarm(hub)["ended_why"].startswith("ADS-B: squawk ended") and last(hub)[0] == "Aircraft emergency ended"


def test_seen_down_and_then_silent_is_landed(hub):
    hub.phone()
    sky = Sky(hub)
    sky.heard(alt="ground")
    sky.silent()
    assert alarm(hub)["ended_why"] == "ADS-B: landed" and alert_of(hub)[1].startswith("Aircraft landed ")
    assert last(hub)[0] == "Aircraft emergency ended"


def test_an_acknowledgement_left_by_the_old_ending_is_taken_back_too(hub):
    """A row from before ended_at: ADS-B's ending is only its ack_by."""
    hub.phone()
    sky = Sky(hub)
    sky.heard()
    sky.silent()
    hub.cad.store.db.execute("UPDATE alarms SET ended_at = NULL, ended_why = ''")
    sky.heard()
    assert (alarm(hub)["ack_by"], alarm(hub)["ack_at"]) == ("", None) and last(hub)[0] == NEAR


def test_past_the_realarm_time_it_is_a_new_alarm(hub):
    hub.phone()
    sky = Sky(hub)
    sky.heard()
    sky.silent()
    hub.clock.t += A.REALARM_S
    sky.heard()
    assert len(hub.cad.alarms.history()) == 2


# -- ntfy: one word in ten minutes, and the last one is right -----------------------------------------------------------

class Push:
    """The alarm's notifier, kept: (when, title, priority)."""
    enabled = True

    def __init__(self, clock):
        self.clock, self.got = clock, []

    def send(self, title, body, priority=3, tags=(), click="", who=None, actions=(), done=None):
        self.got.append((self.clock.t, title, priority, body, who))
        return True


class Loud(Sky):
    """The watch with ntfy's alarm push on, and what was held back looked at each time."""

    def __init__(self, hub, push=None):
        super().__init__(hub)
        self.push = push or Push(hub.clock)
        cad = hub.cad
        cad.alarms.notifier = self.push
        self.ly.on_emergency = cad.alarms.on_aircraft
        self.ly.on_clear = cad.alarms.aircraft_cleared

    def feed(self, planes, s):
        for _ in range(int(s // 5)):
            super().feed(planes, 5)
            self.hub.cad.alarms.aircraft_due()

    def words(self):
        """(ntfy's first word of each title, priority)."""
        return [(t.split(":")[0], p) for _, t, p, _, _ in self.push.got]


ON, AGAIN, LOST = ("AIRCRAFT EMERGENCY", 5), ("Heard again", 5), ("No longer heard", 2)


def test_ntfy_says_heard_again_ten_minutes_on_with_sound_and_the_same_aircraft(hub):
    sky = Loud(hub)
    sky.heard()
    sky.silent()
    assert sky.words() == [ON, LOST]
    sky.heard(30)                                                 # just told it was lost: held
    assert sky.words() == [ON, LOST]
    sky.heard(rule.RESOUND_S)
    assert sky.words() == [ON, LOST, AGAIN]
    (_, first, _, _, who), (_, again, _, body, who2) = sky.push.got[0], sky.push.got[-1]
    assert again == f"Heard again: {first}" and who2["units"] == who["units"] and body.startswith("heard again, as of ")


def test_ntfy_what_was_held_and_is_no_longer_true_is_never_said(hub):
    sky = Loud(hub)
    sky.heard()
    sky.silent()
    sky.heard(rule.RESOUND_S)                                     # ... "heard again" said: the clock starts over
    sky.silent(90)
    sky.heard(rule.RESOUND_S)
    assert sky.words() == [ON, LOST, AGAIN]


def test_ntfy_the_last_word_is_right_when_it_stays_lost(hub):
    sky = Loud(hub)
    sky.heard()
    sky.silent()
    sky.heard(rule.RESOUND_S)
    sky.silent(90)
    assert sky.words() == [ON, LOST, AGAIN]
    sky.silent(rule.RESOUND_S)
    assert sky.words() == [ON, LOST, AGAIN, LOST]


def test_ntfy_over_thirty_minutes_of_a_two_minute_cycle(hub):
    hub.phone()
    sky = Loud(hub)
    start = hub.clock.t
    while hub.clock.t - start < 1800:                             # (lost takes 120 s of silence)
        sky.heard(15)
        sky.silent(125)
    got = [(t - start, w) for (t, *_), w in zip(sky.push.got, sky.words())]
    assert len(got) <= 4 and [w for _, w in got][:2] == [ON, LOST]
    assert all(b - a >= rule.RESOUND_S for (a, _), (b, _) in zip(got[1:], got[2:]))
    assert sum(sounds(hub)) <= 3                                  # the app's: one in ten minutes
    print("ntfy", got, "app", len(hub.sns.sent), "sounds", sum(sounds(hub)))
    sky.silent(rule.RESOUND_S + 60)
    assert sky.words()[-1] == LOST


def test_ntfy_restart_between_lost_and_heard_again(hub):
    hub.phone()
    sky = Loud(hub)
    sky.heard()
    sky.silent()
    hub.svc.store.close()
    hub.svc = hub.make()
    after = Loud(hub, sky.push)
    after.heard(30)
    assert after.words() == [ON, LOST]                            # still held, across the restart
    after.heard(rule.RESOUND_S)
    assert after.words() == [ON, LOST, AGAIN] and len(hub.cad.alarms.history()) == 1


def test_a_restart_while_it_is_still_on_raises_no_second_alarm(hub):
    sky = Loud(hub)
    sky.heard()
    after = Loud(hub, sky.push)
    after.heard()
    assert after.words() == [ON] and alarm(hub)["ended_at"] is None


def test_a_failing_ntfy_holds_nothing_up(hub):
    hub.phone()
    sky = Loud(hub)
    sky.heard()
    sky.push.send = lambda *a, **kw: (_ for _ in ()).throw(OSError("down"))
    sky.silent()
    assert alarm(hub)["ended_at"] and last(hub)[0] == GONE
    sky.heard()
    assert alarm(hub)["ended_at"] is None and last(hub)[0] == NEAR


def test_out_of_the_area_and_still_squawking_is_never_ended(hub):
    hub.phone()
    sky = Loud(hub)
    sky.heard()
    for _ in range(30):
        sky.feed(squawking(lat=41.35, t=hub.clock.t + 5).planes, 5)
    a = alarm(hub)
    assert a["ended_why"].startswith("ADS-B: left the area, still squawking 7700 · ") and "900 ft" in a["ended_why"]
    assert sky.words()[-1] == ("Left the area, still squawking 7700", 2)
    assert alert_of(hub)[0] == "Aircraft emergency: left the area" and alert_of(hub)[1].startswith("Still squawking 7700 · ")
    said = " ".join([*sky.push.got[-1][1:4:2], *alert_of(hub), prealert(hub)["status"] and ""])
    assert "ended" not in said.lower()
    sky.heard(rule.RESOUND_S)
    assert alarm(hub)["ended_at"] is None and sky.words()[-1] == AGAIN and len(sky.words()) == 3


def test_a_squawk_changed_is_said_at_once_even_just_after_lost_and_heard_again(hub):
    sky = Loud(hub)
    sky.heard()
    sky.silent()
    sky.heard(rule.RESOUND_S)
    for _ in range(20):
        sky.feed(squawking(squawk="1200", t=hub.clock.t + 5).planes, 5)
    assert sky.words()[-1] == ("Ended", 3)


def test_back_above_the_push_ceiling_is_on_again(hub):
    sky = Loud(hub)
    sky.heard()
    sky.silent()
    sky.ly.watch_ceiling_ft = 10000
    sky.heard(30, alt=30000)
    assert alarm(hub)["ended_at"] is None
