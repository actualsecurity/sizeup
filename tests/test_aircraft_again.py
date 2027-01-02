"""An emergency that is not heard for a while and comes back (#1467): the same alarm is on again, on the screens, the
app's API and the phones, also after a restart. An ending only for want of hearing says no more than that."""
from __future__ import annotations

import pytest

from sizeup import aircraft as A
from sizeup.cad.airport_alerts import AircraftPreAlerts
from sizeup.push import rule, service, sources
from tests.test_aircraft import layer, squawking
from tests.test_push import Hub, alert_of, sounds

NEAR, GONE = "Aircraft emergency near HPN", "Aircraft emergency: no longer heard"


class Sky:
    """The watch of one run of the hub, over the push tests' CAD and clock."""

    def __init__(self, hub):
        self.hub, cad = hub, hub.cad
        self.ly = layer(hub.clock)
        self.ly.on_emergency = lambda ev: cad.alarms.on_aircraft(ev, push=False)
        self.ly.on_clear = lambda ev, aid, why, **kw: cad.alarms.aircraft_cleared(ev, aid, why, push=False, **kw)
        self.ly.on_restore, self.ly.on_heard = cad.alarms.aircraft_open, cad.alarms.aircraft_heard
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
    assert last(hub) == (GONE, True, "active")                   # the first loss sounds, never critically
    assert alert_of(hub)[1].startswith("Last heard ") and "900 ft" in alert_of(hub)[1]
    sky.heard()                                                  # within 10 minutes of its sound: silent
    a = alarm(hub)
    assert a["ended_at"] is None and a["ended_why"] == "" and prealert(hub)["status"] == "open"
    assert (a["ack_by"], bool(a["ack_at"])) == (("Lt. Example", True) if acked else ("", False))
    assert last(hub) == (NEAR, False, "active") and f'"alarm_id": {aid}' in prealert(hub)["data"]
    sky.silent()
    assert alarm(hub)["ended_at"] and prealert(hub)["status"] == "ended"
    assert last(hub) == (GONE, False, "passive") and sum(sounds(hub)) == 2     # one alarm, one sounding loss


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


ON, AGAIN, LOST = ("AIRCRAFT EMERGENCY", 5), ("Heard again", 5), ("No longer heard", 3)
LOST_AGAIN = ("No longer heard", 2)                              # one alarm, one sounding loss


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
    assert sky.words() == [ON, LOST, AGAIN, LOST_AGAIN]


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
    assert sum(sounds(hub)) <= 4          # the app's: the alert, the first loss, then heard again once in ten minutes
    print("ntfy", got, "app", len(hub.sns.sent), "sounds", sum(sounds(hub)))
    sky.silent(rule.RESOUND_S + 60)
    assert sky.words()[-1] == LOST_AGAIN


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
    assert sky.words()[-1] == ("Left the area, still squawking 7700", 3)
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
    assert sky.words()[-1] == ("Ended", 2)


def test_back_above_the_push_ceiling_is_on_again(hub):
    sky = Loud(hub)
    sky.heard()
    sky.silent()
    sky.ly.watch_ceiling_ft = 10000
    sky.heard(30, alt=30000)
    assert alarm(hub)["ended_at"] is None


# -- a start: the alarms still on are the watch's again --------------------------------------------------------------------

@pytest.mark.parametrize("down", [60, 5400])
def test_landed_while_the_hub_was_down_and_the_next_squawk_is_a_new_loud_alarm(hub, down):
    """7700 at ten, a restart, it lands meanwhile, 7700 again an hour and a half later: told, and the first is over."""
    hub.phone()
    sky = Loud(hub)
    sky.heard()
    first = alarm(hub)["id"]
    hub.clock.t += down
    after = Loud(hub, sky.push)
    after.silent(5400 - down if down < 5400 else 90)
    a = hub.cad.alarms.get(first)
    assert a["ended_at"] and a["ended_at"] < hub.clock.t - down + 30          # when it was heard, not now
    quiet = down > A.QUIET_STOP_S
    assert [p for _, p in after.words()[1:]] == [2 if quiet else 3] and sum(sounds(hub)) == (1 if quiet else 2)
    n = len(sky.push.got)
    after.heard(30)
    assert len(hub.cad.alarms.history()) == 2 and after.words()[n:] == [ON] and sum(sounds(hub)) == (2 if quiet else 3)


def test_the_new_squawk_is_the_first_answer_after_a_long_stop(hub):
    hub.phone()
    sky = Loud(hub)
    sky.heard()
    hub.clock.t += 5400
    after = Loud(hub, sky.push)
    after.heard(30)
    assert len(hub.cad.alarms.history()) == 2 and after.words() == [ON, ("No longer heard", 2), ON]


def test_still_squawking_after_a_restart_is_kept_and_its_later_loss_sounds(hub):
    hub.phone()
    sky = Loud(hub)
    sky.heard(60)
    after = Loud(hub, sky.push)
    after.heard()
    assert len(hub.cad.alarms.history()) == 1 and after.words() == [ON]
    after.silent()
    assert after.words() == [ON, LOST] and sum(sounds(hub)) == 2


def test_a_feed_down_at_the_start_is_not_silence(hub):
    hub.phone()
    sky = Loud(hub)
    sky.heard()
    after = Loud(hub, sky.push)
    hub.clock.t += 300                                          # five minutes with no good answer: nothing looked
    hub.cad.alarms.aircraft_due()
    assert alarm(hub)["ended_at"] is None and after.words() == [ON]
    after.heard()
    assert len(hub.cad.alarms.history()) == 1 and alarm(hub)["ended_at"] is None and after.words() == [ON]


def test_an_open_alarm_from_before_this_version_says_nothing_at_a_start(hub):
    hub.phone()
    sky = Loud(hub)
    sky.heard()
    hub.cad.store.db.execute("UPDATE alarms SET acft = '', heard_at = NULL")
    n, m = len(hub.sns.sent), len(sky.push.got)
    after = Loud(hub, sky.push)
    after.silent(600)
    assert (len(hub.sns.sent), len(sky.push.got)) == (n, m) and alarm(hub)["ended_at"] is None


def test_a_real_end_and_heard_again_just_after_a_loss_does_not_keep_ended(hub):
    sky = Loud(hub)
    sky.heard()
    sky.silent()
    sky.heard(30)
    for _ in range(20):
        sky.feed(squawking(squawk="1200", t=hub.clock.t + 5).planes, 5)
    assert sky.words()[-1] == ("Ended", 2)
    sky.heard(30)
    assert sky.words()[-1] == AGAIN


# -- the one loss that sounds ---------------------------------------------------------------------------------------------

def to(hub, device):
    """(title, sound?, level) of each send to one phone."""
    return [(p["aps"]["alert"]["title"], "sound" in p["aps"], p["aps"]["interruption-level"])
            for e, p, _ in hub.sns.sent if e.endswith(device)]


@pytest.mark.parametrize("critical", ["authorized", "denied"])
def test_the_first_loss_sounds_once_never_critically_and_only_where_the_alert_was(hub, critical):
    hub.phone("d1", critical=critical)
    sky = Sky(hub)
    sky.heard()
    hub.phone("d2", critical=critical)                           # registered since: it never had the alert
    sky.silent()
    hub.tick(60)
    assert to(hub, "d1")[1:] == [(GONE, True, "active")] and not any(sound for _, sound, _ in to(hub, "d2"))
    sky.heard()
    sky.silent()
    assert sum(sound for _, sound, _ in to(hub, "d1")) == 2       # the alert and that one loss


def test_left_the_area_then_lost_only_the_first_sounds(hub):
    hub.phone()
    sky = Loud(hub)
    sky.heard()
    for _ in range(30):
        sky.feed(squawking(lat=41.35, t=hub.clock.t + 5).planes, 5)
    sky.heard(rule.RESOUND_S)
    sky.silent()
    sky.silent(rule.RESOUND_S)
    assert [p for t, p in sky.words() if t.startswith(("Left", "No longer"))] == [3, 2]
    assert [sound for title, sound, _ in to(hub, "") if title != NEAR] == [True, False]


def test_the_loss_does_not_sound_where_the_kind_is_off(hub):
    hub.phone()
    sky = Sky(hub)
    sky.heard()
    hub.svc.set_choices("pat@example.org", {**service.DEFAULT_CHOICES, "aircraft": "off"})
    sky.silent()
    assert len(hub.sns.sent) == 1


def test_lost_during_a_short_restart_is_an_ordinary_first_loss_with_sound(hub):
    hub.phone()
    sky = Loud(hub)
    sky.heard()
    hub.clock.t += 30
    after = Loud(hub, sky.push)
    after.silent()
    assert after.words() == [ON, LOST] and sum(sounds(hub)) == 2 and last(hub) == (GONE, True, "active")


def test_a_silent_ending_at_a_start_uses_up_no_sound(hub):
    """A partial feed at the first answer after a long stop: ended silently, heard again, and then really lost."""
    hub.phone()
    sky = Loud(hub)
    sky.heard()
    hub.clock.t += 400
    after = Loud(hub, sky.push)
    after.silent(90)
    assert after.words() == [ON, ("No longer heard", 2)] and sum(sounds(hub)) == 1
    after.heard(rule.RESOUND_S)
    n = sum(sounds(hub))
    after.silent(rule.RESOUND_S)
    assert after.words()[-1] == LOST and sum(sounds(hub)) == n + 1 and last(hub) == (GONE, True, "active")


def test_a_failed_write_of_the_heard_time_holds_no_alert_up(hub):
    hub.phone()
    hub.cad.store.db.execute("CREATE TRIGGER nope BEFORE UPDATE OF heard_at ON alarms BEGIN SELECT RAISE(ABORT, 'no'); END")
    sky = Loud(hub)
    sky.heard()
    assert sky.words() == [ON] and sounds(hub) == [True]


def test_the_heard_time_is_no_change_of_the_consoles_state(hub):
    sky = Loud(hub)
    sky.heard()
    before = hub.cad.store.state_rev
    hub.cad.alarms.aircraft_heard(alarm(hub)["id"], {"hex": "a5bf1b"})
    assert hub.cad.store.state_rev == before


def test_each_change_of_an_aircraft_alarm_is_whole_in_one_commit(hub):
    """The app's alert may go right after a commit (#1764): raised, ended and on again, no commit shows half a state."""
    store, cad, states = hub.cad.store, hub.cad, []

    def look():
        got = tuple((a.title, a.body, a.kind, a.ended, a.drill, a.loss, a.born)
                    for a in sources.alarms(cad, hub.clock.t, hub.clock.t - 900))
        if got and (not states or states[-1] != got):
            states.append(got)

    store.commit_listeners.append(look)
    sky = Loud(hub)
    sky.heard()
    assert len(states) == 1 and not states[0][0][3]                         # raised: as it stays
    sky.silent()
    assert len(states) == 2 and states[1][0][3] and states[1][0][5]         # lost: words and its one sound together
    sky.heard()
    assert states[2:] == [states[0]]                                        # on again
    for _ in range(20):
        sky.feed(squawking(squawk="1200", t=hub.clock.t + 5).planes, 5)
    assert len(states) == 4 and states[3][0][3] and not states[3][0][5]
