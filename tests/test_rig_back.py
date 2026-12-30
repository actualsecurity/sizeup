"""After a department call, duty by location ends 30 minutes after its close, or sooner once the person's rig is back at
its firehouse (docs/mobile-api.md section 10.3). Invented people and calls."""
from __future__ import annotations

import pytest

from sizeup import responders as R
from tests.test_auto_duty import MIN, H, Auto, arrived
from tests.test_manning_hub import call, uid


class Back(Auto):
    """auto duty, with the rig's return as the CAD's own store tells it and the call a real one."""

    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        calls, fleet = R.CadCalls(self.cad.store), R.CadRigs(self.cad)
        self.cad.store.clock = self.cad.clock = self.clock
        self.r.department = lambda since: calls.department(since, [u["id"] for u in fleet.ours()])
        self.r.back = lambda iid, person, rig: calls.rig_back(iid, person, rig, fleet.ours(), self.cad.rigs.home_at)
        self.home = self.cad.eta.quarters_status

    def run(self, rig="E60") -> int:
        """A call of ours with this rig on it, en route."""
        iid = call(self.cad, rig)["id"]
        self.clock.t += 30
        self.cad.unit_status(uid(self.cad, rig), {"status": "RS"})
        self.clock.t += 30
        return iid

    def picks(self, iid, rig="E60", **kw):
        body = {"status": "responding", "to": "scene", "seq": self.nxt(None), "age_s": 0, **kw}
        self.r._getting = lambda person, place, unit, i=None: {"rig": {"id": unit, "name": rig}} if unit else {}
        self.r.scene = True
        if rig:
            body["rig"] = str(uid(self.cad, rig))
        return self.r.set_response(self.id["val"], "p1", iid, body)

    def status(self, status, rig="E60"):
        self.cad.unit_status(uid(self.cad, rig), {"status": status})

    def close(self, iid):
        self.cad.close(iid, {"disposition": "COMPLETE", "operator": "x"})
        return self.clock.t


@pytest.fixture
def hub(tmp_path):
    return Back(tmp_path)


def gone(hub, rig="E60", picks=True):
    """At the firehouse, a call, and away on it."""
    arrived(hub)
    hub.wait(H)
    iid = hub.run(rig)
    if picks:
        hub.picks(iid, rig)
    left = hub.clock()
    hub.at("", inside=False)
    hub.wait(10 * MIN)
    return iid, left


def test_the_rig_back_before_the_close_ends_it_two_minutes_later(hub):
    iid, left = gone(hub)
    hub.status(hub.home)
    back = hub.clock()
    hub.wait(10)
    assert hub.mine()["until"] == back + 2 * MIN
    hub.wait(2 * MIN - 10)
    assert not hub.mine()["on"]
    hub.close(iid)
    hub.wait(10)
    assert not hub.mine()["on"]


def test_the_rig_back_after_the_close_ends_the_thirty_minutes_early(hub):
    iid, left = gone(hub)
    closed = hub.close(iid)
    hub.wait(MIN)
    assert hub.mine()["until"] == closed + 30 * MIN
    hub.wait(5 * MIN)
    hub.status(hub.home)
    back = hub.clock()
    hub.wait(10)
    assert hub.mine()["until"] == back + 2 * MIN


@pytest.mark.parametrize("status", ["AV", None])
def test_in_service_or_nothing_is_not_back(hub, status):
    iid, left = gone(hub)
    if status:
        hub.status(status)
    closed = hub.close(iid)
    hub.wait(10 * MIN)
    assert hub.mine()["until"] == closed + 30 * MIN


def test_a_status_undone_afterwards_puts_them_on_again(hub):
    iid, left = gone(hub)
    hub.status(hub.home)
    hub.wait(10 * MIN)
    assert not hub.mine()["on"]
    hub.status(hub.cad.store.lists.status_for("onscene"))      # it was on scene all along
    hub.wait(10)
    assert hub.mine()["on"] and hub.mine()["until"] == left + 4 * H
    closed = hub.close(iid)
    hub.wait(10)
    assert hub.mine()["until"] == closed + 30 * MIN


def test_the_phone_home_first_wins(hub):
    iid, left = gone(hub)
    hub.at()
    hub.status(hub.home)
    hub.close(iid)
    hub.wait(H)
    assert hub.mine()["on"] and hub.mine()["until"] is None


def test_the_rig_home_first_and_the_phone_within_two_minutes(hub):
    iid, left = gone(hub)
    since = hub.mine()["since"]
    hub.status(hub.home)
    hub.wait(MIN)
    hub.at()
    assert hub.mine()["on"] and hub.mine()["since"] == since and hub.mine()["until"] is None


def test_a_phone_that_comes_much_later_arrives_anew(hub):
    gone(hub)
    hub.status(hub.home)
    hub.wait(10 * MIN)
    there = hub.clock()
    hub.at()
    assert not hub.mine()["on"]
    hub.wait(2 * MIN)
    assert hub.mine()["on"] and hub.mine()["since"] == there


def test_two_calls_one_after_the_other_each_go_by_their_own(hub):
    first, left = gone(hub)
    second = hub.run("E61")                                  # another rig's: the person is not on this one
    closed = hub.close(first)
    hub.status(hub.home)
    hub.wait(10)
    assert hub.mine()["on"] and hub.mine()["until"] == left + 4 * H
    closed = hub.close(second)
    hub.wait(10)
    assert hub.mine()["until"] == closed + 30 * MIN


def test_changed_rigs_the_one_picked_last_counts(hub):
    iid, left = gone(hub)
    hub.picks(iid, "E61")
    hub.status(hub.home, "E60")
    hub.wait(10)
    assert hub.mine()["until"] == left + 4 * H               # E61 never went: nothing is known of their rig
    hub.cad.store.assign(iid, [uid(hub.cad, "E61")], "x")
    hub.status("RS", "E61")
    hub.wait(MIN)
    hub.status(hub.home, "E61")
    back = hub.clock()
    hub.wait(10)
    assert hub.mine()["until"] == back + 2 * MIN


def test_own_car_and_nobody_answering_with_no_tie_have_the_thirty_minutes(hub):
    iid, left = gone(hub, picks=False)
    hub.picks(iid, None)
    hub.status(hub.home)
    closed = hub.close(iid)
    hub.wait(10)
    assert hub.mine()["until"] == closed + 30 * MIN


def test_the_rig_the_account_is_tied_to_counts_with_no_answer(hub):
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET rig_unit = 'E60' WHERE id = ?", (hub.id["val"],))
    iid, left = gone(hub, picks=False)
    hub.status(hub.home)
    back = hub.clock()
    hub.wait(10)
    assert hub.mine()["until"] == back + 2 * MIN


def test_left_after_the_rig_was_already_back(hub):
    arrived(hub)
    iid = hub.run()
    hub.picks(iid)
    hub.status(hub.home)
    hub.wait(5 * MIN)
    left = hub.clock()
    hub.at("")
    assert hub.mine()["until"] == left + 2 * MIN


def test_the_release_at_the_close_is_not_the_rig_back(hub):
    iid, left = gone(hub)
    closed = hub.close(iid)
    hub.wait(10 * MIN)
    assert hub.mine()["until"] == closed + 30 * MIN


def test_a_county_release_at_the_close_is_not_the_rig_back(hub):
    """In quarters set with the close itself (#453): the rig is still on the road."""
    iid, left = gone(hub)
    hub.status(hub.home)
    closed = hub.close(iid)
    hub.wait(10 * MIN)
    assert hub.mine()["until"] == closed + 30 * MIN


def test_not_in_the_rig_leaves_the_thirty_minutes(hub):
    iid, left = gone(hub)
    with hub.mdb._lock:
        hub.mdb.db.execute("CREATE TABLE IF NOT EXISTS responder_follow_no (person TEXT, unit TEXT, incident INTEGER, at REAL)")
        hub.mdb.db.execute("INSERT INTO responder_follow_no (person, unit, incident) VALUES (?, ?, ?)",
                           (hub.id["val"], str(uid(hub.cad, "E60")), iid))
    hub.status(hub.home)
    closed = hub.close(iid)
    hub.wait(10)
    assert hub.mine()["until"] == closed + 30 * MIN


def waiting_page(hub) -> int:
    """A second page's own card, nobody has accepted it."""
    return hub.page("queued")


def test_a_waiting_card_does_not_keep_the_hold_once_the_rig_is_back(hub):
    iid, left = gone(hub)
    waiting_page(hub)
    hub.wait(MIN)
    hub.status(hub.home)
    back = hub.clock()
    hub.wait(10)
    assert hub.mine()["until"] == back + 2 * MIN


def test_a_card_paged_after_the_rig_was_back_still_holds_until_thirty_minutes_after_it(hub):
    iid, left = gone(hub)
    hub.status(hub.home)
    hub.wait(MIN)
    made = hub.clock()
    waiting_page(hub)
    hub.wait(10)
    assert hub.mine()["until"] == made + 30 * MIN


@pytest.mark.parametrize("back", [False, True])
def test_a_call_everybody_cleared_and_nobody_closed_holds_until_the_rig_is_back(hub, back):
    """Without word of the rig it holds up to the 4 hours."""
    iid, left = gone(hub)
    hub.status("AV")
    if back:
        hub.status(hub.home)
        returned = hub.clock()
    hub.wait(10)
    assert hub.mine()["until"] == (returned + 2 * MIN if back else left + 4 * H)


def test_a_rig_that_was_put_on_the_call_and_never_rolled_is_not_back(hub):
    """Set in quarters, by a person or at the close, it has not come back from anywhere: its person, still out, keeps
    the thirty minutes."""
    arrived(hub)
    hub.wait(H)
    iid = call(hub.cad, "E60")["id"]
    hub.picks(iid, "E60")
    left = hub.clock()
    hub.at("", inside=False)
    hub.wait(10 * MIN)
    hub.status(hub.home)
    hub.wait(10)
    assert hub.mine()["on"] and hub.mine()["until"] == left + 4 * H
    closed = hub.close(iid)
    hub.wait(10)
    assert hub.mine()["until"] == closed + 30 * MIN


def test_a_release_made_by_a_close_is_no_return_after_a_reopening_either(hub):
    iid, left = gone(hub)
    hub.close(iid)
    hub.status(hub.home)                                        # (made with the close)
    hub.wait(5 * MIN)
    hub.cad.store.reopen(iid, "x")
    hub.wait(10)
    assert hub.mine()["on"] and hub.mine()["until"] == left + 4 * H
    hub.status("AV")
    hub.wait(MIN)
    hub.status(hub.home)                                        # a real return, after the reopening
    hub.wait(10)
    assert hub.mine()["until"] == hub.clock() - 10 + 2 * MIN


TIMER = "Back in quarters · auto"          # the hub's back-in-quarters timer (sizeup/cad/offcall.py, #1674)


def timer(hub, rig="E60"):
    hub.cad.unit_status(uid(hub.cad, rig), {"status": hub.home, "operator": TIMER})


def test_the_timer_alone_is_not_the_rig_back(hub):
    iid, left = gone(hub)
    closed = hub.close(iid)
    hub.wait(5 * MIN)
    timer(hub)
    hub.wait(5 * MIN)
    assert hub.mine()["on"] and hub.mine()["until"] == closed + 30 * MIN


@pytest.mark.parametrize("by", ["Radio · auto", "60 Control"])
@pytest.mark.parametrize("timer_first", [True, False])
def test_a_real_in_quarters_beside_the_timer_gives_its_own_time(hub, by, timer_first):
    iid, left = gone(hub)
    if timer_first:
        timer(hub)
        hub.wait(20)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": hub.home, "operator": by})
    back = hub.clock()
    hub.wait(20)
    if not timer_first:
        timer(hub)
        hub.wait(20)
    assert hub.mine()["until"] == back + 2 * MIN


def test_the_rigs_device_home_counts_beside_a_timer_row(hub):
    iid, left = gone(hub)
    closed = hub.close(iid)
    home = closed + MIN
    hub.cad.rigs.home_at = lambda unit, cleared: home
    hub.wait(2 * MIN)
    timer(hub)
    hub.wait(10)
    assert hub.mine()["until"] == home + 2 * MIN


@pytest.mark.parametrize("off_first", [True, False])
def test_a_rig_that_never_went_is_not_back_when_released_to_quarters(hub, off_first):
    """The release itself can set At quarters, under the closer's name (#1674)."""
    arrived(hub)
    hub.wait(H)
    iid = call(hub.cad, "E60")["id"]
    hub.wait(30)
    hub.picks(iid)
    hub.at("", inside=False)
    hub.wait(10 * MIN)
    if off_first:
        hub.cad.unit_status(uid(hub.cad, "E60"), {"status": hub.home, "operator": "x"})
        hub.wait(10 * MIN)
    closed = hub.close(iid)
    if not off_first:
        hub.cad.unit_status(uid(hub.cad, "E60"), {"status": hub.home, "operator": "x"})
    hub.wait(10 * MIN)
    assert hub.mine()["on"] and hub.mine()["until"] == closed + 30 * MIN
