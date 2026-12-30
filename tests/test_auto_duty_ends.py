"""Nothing about duty by location ends by time (docs/mobile-api.md section 10.3), but a phone that is not signed in any
more, or whose app is gone, counts no longer; and what a feature knew before it was off does not come back with it.
Invented people and places."""
from __future__ import annotations

import pytest

from sizeup import responders as R
from tests.test_auto_duty import MIN, H, Auto, arrived, confirm, heard
from tests.test_responders import Hub


@pytest.fixture
def hub(tmp_path):
    hub = Auto(tmp_path)
    hub.gone, hub.away = set(), set()          # signed out; SNS has it as gone, for now
    hub.r.live = lambda device, said: False if device in hub.gone else None if device in hub.away else True
    return hub


def listed(hub):
    return [x["person"]["name"] for x in hub.r.area(hub.id["casey"], "c1")["items"]]


def test_a_phone_that_is_not_signed_in_any_more_counts_nowhere(hub):
    arrived(hub)
    version, pinged = hub.r.version(), len(hub.pinged)
    hub.gone.add("p1")                                        # revoked, idle, run out: no hook says so
    assert hub.mine()["on"] is False
    assert hub.r.duty(hub.id["casey"], "c1")["items"] == [] and listed(hub) == []
    assert hub.r.counted_duty() == ({}, [])
    assert hub.r.house_of(hub.id["val"]) is None
    hub.wait(10)
    assert hub.r.version() > version and len(hub.pinged) > pinged       # both lists are told
    hub.gone.clear()
    hub.wait(10)
    assert not hub.mine()["on"]                               # what it said then does not come back


def test_the_firehouse_beside_a_tap_goes_with_the_sign_in_too(hub):
    hub.r.set_duty(hub.id["val"], "p1", {"on": True, "until": hub.clock() + 5 * H, "place": "", "seq": hub.nxt(None), "age_s": 0})
    hub.at()
    hub.wait(2 * MIN)
    assert hub.r.counted_duty()[0] == {hub.id["val"]: "one"}
    hub.gone.add("p1")
    hub.wait(10)
    assert hub.r.counted_duty()[0] == {hub.id["val"]: None}


def test_after_automatic_duty_was_off_the_phone_has_to_speak_again(hub):
    start = arrived(hub)
    hub.on = False
    hub.wait(MIN)
    hub.on = True
    hub.wait(10 * MIN)
    assert not hub.mine()["on"] and listed(hub) == ["Val"]      # still in the area: that was not off
    confirm(hub, start)
    assert hub.mine()["on"]


def test_after_the_area_was_off_nothing_from_before_counts(hub):
    start = arrived(hub)
    blob, hub.r.blob = hub.r.blob, None                       # the flag off, or no bucket
    hub.r.reconcile()
    hub.clock.t += H
    hub.r.blob, hub.r.started = blob, hub.clock()             # (a restart with it on again)
    hub.wait(10)
    assert not hub.mine()["on"] and listed(hub) == []
    confirm(hub, start)
    assert hub.mine()["on"] and listed(hub) == ["Val"]


def test_nothing_is_written_of_the_area_being_off_on_a_hub_nobody_shared_with(tmp_path):
    plain = Hub(tmp_path)
    plain.r.blob = None
    plain.r.reconcile()
    assert plain.r._rows("SELECT name FROM sqlite_master WHERE name = 'responder_area_off'") == []


def test_heard_at_is_not_told_of_somebody_held_after_leaving(hub):
    arrived(hub)
    iid = hub.page()
    hub.wait(H)
    hub.at("")                                                # still in the area, at no firehouse
    assert hub.mine()["on"]
    assert heard(hub) == {"Val": None}
    assert [("heard_at" in x) for x in hub.r.area(hub.id["casey"], "c1")["items"]] == [False]


def test_heard_at_does_not_move_the_duty_rev(hub):
    from sizeup.api.v1 import changelog
    start = arrived(hub)

    class Svc:
        responders = hub.r

    follow = changelog.DutyFollow.__new__(changelog.DutyFollow)
    follow.reads = type("Reads", (), {"responders": lambda self: Svc})()
    follow.on = lambda feature: True
    before = follow.look({}, [])
    hub.wait(H)
    confirm(hub, start)
    assert heard(hub) == {"Val": hub.clock()}
    assert follow.look({}, []) == before


def test_only_a_registration_sns_has_dropped_counts_as_gone(tmp_path):
    from sizeup.push.service import PushService

    class Store:
        rows = [{"device_id": d, "disabled": None, "refused": None} for d in ("a", "b", "c")]

        def q(self, sql, args=()):
            return self.rows

    svc = PushService.__new__(PushService)
    svc.store = Store()
    assert svc.gone() == {}                                        # notifications not allowed, sends failed: not gone
    Store.rows[0].update(disabled=50.0, refused=60.0)
    assert svc.gone() == {"a": 60.0}
    Store.rows[1].update(disabled=50.0)
    assert svc.gone() == {}                                        # most of them at once: a fault of ours
    Store.rows += [{"device_id": d, "disabled": None, "refused": None} for d in "defg"]
    assert svc.gone() == {}                                        # two within minutes, of seven: a fault too
    Store.rows[1].update(disabled=5000.0)
    assert svc.gone() == {"a": 60.0, "b": 5000.0}                  # apart: each its own


@pytest.mark.parametrize("signed_in,gone_at,said,counts", [
    (True, None, 100.0, True), (False, None, 100.0, False),        # not signed in: whatever a hook did
    (True, 200.0, 100.0, None), (True, 200.0, 300.0, True),        # gone for now; the app spoke since SNS refused it
    (True, -7 * 86400.0, -8 * 86400.0, False)])                    # gone for days: gone for good
def test_what_a_phone_said_counts_while_signed_in_and_there(monkeypatch, signed_in, gone_at, said, counts):
    from sizeup.api.v1 import wire

    class Push:
        def gone(self):
            return {} if gone_at is None else {"p1": gone_at}

    class Auth:
        def session_live(self, device):
            return signed_in

    monkeypatch.setattr(wire.push_service, "installed", lambda: Push())
    monkeypatch.setattr(wire, "epoch", lambda: 1000.0)
    assert wire._live(Auth())("p1", said) is counts


def test_a_phone_gone_for_now_counts_nowhere_and_nothing_is_thrown_away(hub):
    arrived(hub)
    hub.away.add("p1")
    hub.wait(10)
    assert not hub.mine()["on"] and listed(hub) == [] and hub.r.counted_duty() == ({}, [])
    hub.wait(H)
    hub.away.clear()                                          # it registered again at its next launch
    hub.wait(10)
    assert hub.mine()["on"] and listed(hub) == ["Val"]


@pytest.mark.parametrize("silent", [7 * H, H])
def test_off_duty_by_another_takes_a_long_silent_phone_out_of_the_area_too(hub, silent):
    start = arrived(hub)
    hub.wait(silent)
    hub.r.end_duty(hub.id["val"], "Jordan")
    assert not hub.mine()["on"]
    assert listed(hub) == ([] if silent > 6 * H else ["Val"])
    hub.wait(10)
    assert listed(hub) == ([] if silent > 6 * H else ["Val"])
    confirm(hub, start)
    assert listed(hub) == ["Val"] and not hub.mine()["on"]


def test_off_duty_by_another_works_before_the_first_look_after_a_restart(hub):
    arrived(hub)
    hub.r._cache = None
    hub.r.end_duty(hub.id["val"], "Jordan")
    hub.wait(10)
    assert not hub.mine()["on"]


def test_off_duty_by_another_says_so_when_it_cannot_look(hub):
    arrived(hub)
    hub.r._cache, hub.blob.fail = None, True
    with pytest.raises(R.Unavailable):
        hub.r.end_duty(hub.id["val"], "Jordan")
