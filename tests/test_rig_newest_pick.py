"""A person's word that they are in a rig confirms it only on the call of their newest answer with that rig (#1584,
docs/mobile-api.md section 10.3). Invented people and places."""
import pytest

from tests.test_chief_cars import P1, PB, RIG, RIG_B, Hub, a_call
from tests.test_rig_follow import PC, All, empty
from tests.test_rig_location import status_of, uid


def picked_on(tmp_path):
    """Ava, a chief, answered A "to station" with E60 and is at the firehouse: E60 is on A, only by the app."""
    hub = All(tmp_path)
    a, b = empty(hub), empty(hub)
    hub.yes()
    hub.answer(a, to="station", unit=RIG)
    hub.house()
    row = hub.on(a, RIG)
    assert row and hub.only(row["id"]) and status_of(hub.cad, RIG) == "DP"
    return hub, a, b


def look_between(hub):
    """The hub's look runs after the phone is found to be in the rig and before the newer answer has moved it."""
    real = hub.f.put_on

    def put(*args):
        hub.turn()
        return real(*args)
    hub.f.put_on = put


def with_rig(hub, inc, **kw):
    hub.answer(inc, unit=RIG, **kw)
    hub.at(5)
    hub.turn()


def unmoved(hub, a, b):
    row = hub.on(a, RIG)
    assert row and hub.only(row["id"]) and status_of(hub.cad, RIG) == "DP" and hub.on(b, RIG) is None


def moved(hub, a, b):
    row = hub.on(b, RIG)
    assert hub.on(a, RIG) is None and row and hub.only(row["id"]) and status_of(hub.cad, RIG) == "RS"
    assert hub.mine(b)["state"] == "on"


def test_the_newer_answer_moves_the_rig_though_the_hub_looks_first(tmp_path):
    hub, a, b = picked_on(tmp_path)
    look_between(hub)
    with_rig(hub, b)
    moved(hub, a, b)


@pytest.mark.parametrize("when", ["before", "after"])
def test_the_ride_starting_either_side_of_the_second_answer(tmp_path, when):
    hub, a, b = picked_on(tmp_path)
    look_between(hub)
    if when == "before":
        hub.leave()                                  # away from the firehouse, nothing says they are in it
        hub.answer(b, unit=RIG)
        hub.at(900)
        hub.turn()
    else:
        with_rig(hub, b)
        hub.leave()
    moved(hub, a, b)


def test_a_rig_their_word_confirmed_before_the_second_answer_stays(tmp_path):
    hub, a, b = picked_on(tmp_path)
    hub.leave()
    hub.f.say(hub.ava, P1, True)
    hub.turn()
    row = hub.on(a, RIG)
    assert row and not hub.only(row["id"])
    with_rig(hub, b)
    assert hub.on(a, RIG)["id"] == row["id"] and hub.on(b, RIG) is None


def turns(hub, n=4):
    for _ in range(n):
        hub.clock.t += 5
        hub.f.turn()
        hub.turn()


def open_row(hub, a, b):
    """The rig's one open row: which call it is on."""
    got = [r for r in hub.rows(RIG) if r["cleared_at"] is None]
    assert len(got) == 1
    return {a["id"]: "a", b["id"]: "b"}[got[0]["incident_id"]]


def station(hub, inc, **kw):
    hub.answer(inc, to="station", unit=RIG, **kw)


def test_a_newer_pick_to_the_station_moves_the_rig_as_dispatched(tmp_path):
    hub, a, b = picked_on(tmp_path)
    station(hub, b)
    assert open_row(hub, a, b) == "a"                # not yet seen at the firehouse for this pick
    hub.house()
    assert open_row(hub, a, b) == "b" and status_of(hub.cad, RIG) == "DP" and hub.only(hub.on(b, RIG)["id"])
    assert hub.mine(b)["state"] == "on"
    turns(hub)
    assert open_row(hub, a, b) == "b" and len(hub.rows(RIG)) == 2
    hub.leave()
    hub.f.say(hub.ava, P1, True)
    hub.turn()
    assert status_of(hub.cad, RIG) == "RS" and open_row(hub, a, b) == "b" and not hub.only(hub.on(b, RIG)["id"])


def test_both_picks_before_the_firehouse_put_only_the_newer_one_on(tmp_path):
    hub = All(tmp_path)
    a, b = empty(hub), empty(hub)
    hub.yes()
    station(hub, a)
    station(hub, b)
    hub.house()
    turns(hub)
    assert hub.on(b, RIG) and [r["incident_id"] for r in hub.rows(RIG)] == [b["id"]]


def test_picking_the_first_call_again_moves_it_back_once(tmp_path):
    hub, a, b = picked_on(tmp_path)
    station(hub, b)
    hub.house()
    station(hub, a)
    hub.house()
    assert open_row(hub, a, b) == "a" and status_of(hub.cad, RIG) == "DP"
    turns(hub)
    hub.house()
    turns(hub)
    assert open_row(hub, a, b) == "a" and len(hub.rows(RIG)) == 3 and hub.mine(a)["state"] == "on"


@pytest.mark.parametrize("how", ["their word", "county", "radio", "console"])
def test_a_confirmed_rig_stays_and_the_newer_station_pick_says_busy(tmp_path, how):
    hub, a, b = picked_on(tmp_path)
    if how == "their word":
        hub.leave()
        hub.f.say(hub.ava, P1, True)
        hub.turn()
    elif how == "county":
        hub.cad.store.full_firm(a["id"], uid(hub.cad, RIG))          # the county's listing of the unit
    elif how == "radio":
        hub.cad.store.set_unit_status(uid(hub.cad, RIG), "RS", "x", by="radio")
    else:
        hub.cad.unit_status(uid(hub.cad, RIG), {"status": "RS", "operator": "x"})
    row = hub.on(a, RIG)
    assert not hub.only(row["id"])
    station(hub, b)
    hub.house()
    turns(hub)
    assert hub.on(a, RIG)["id"] == row["id"] and hub.on(b, RIG) is None
    # (their word puts them in the rig on the first call, so the newer pick has ended for it: no reason is given)
    assert hub.mine(b).get("why") == (None if how == "their word" else "busy")


def test_somebody_elses_answer_holds_it_against_a_newer_station_pick(tmp_path):
    hub, a, b = picked_on(tmp_path)
    hub.yes(hub.ben, PB)
    station(hub, a, who=hub.ben, phone=PB)
    station(hub, b)
    hub.house()
    turns(hub)
    assert open_row(hub, a, b) == "a" and hub.only(hub.on(a, RIG)["id"]) and hub.mine(b)["why"] == "busy"


def test_another_persons_station_pick_never_moves_it(tmp_path):
    hub, a, b = picked_on(tmp_path)
    hub.yes(hub.ben, PB)
    station(hub, b, who=hub.ben, phone=PB)
    for _ in range(2):
        hub.clock.t += 60
        for _ in range(2):
            hub.clock.t += 10
            lat, lon = hub.home
            hub.f.take(hub.ben, PB, {"lat": lat, "lon": lon, "at": hub.clock.t})
        hub.turn()
    assert open_row(hub, a, b) == "a" and hub.mine(b, hub.ben)["why"] == "busy"


@pytest.mark.parametrize("to", ["station", "scene"])
def test_a_chiefs_own_car_is_not_moved_by_this(tmp_path, to):
    hub = All(tmp_path)
    a, b = empty(hub), empty(hub)
    hub.yes()
    hub.answer(a)                                    # "to the scene": their car
    assert hub.on(a)
    hub.answer(b, to=to)
    hub.house()
    turns(hub)
    assert hub.on(b) is None
    if to == "scene":
        assert hub.on(a) and hub.mine(b)["why"] == "busy"


def test_without_rig_follow_a_newer_station_pick_moves_nothing(tmp_path):
    hub = Hub(tmp_path)
    a, b = a_call(hub), a_call(hub)
    hub.yes()
    station(hub, a)
    hub.house()
    station(hub, b)
    hub.house()
    turns(hub)
    assert open_row(hub, a, b) == "a" and hub.mine(b)["why"] == "busy"


@pytest.mark.parametrize("how", ["dispatcher", "radio"])
def test_a_row_the_board_has_is_never_moved(tmp_path, how):
    hub, a, b = picked_on(tmp_path)
    if how == "dispatcher":
        hub.cad.unit_status(uid(hub.cad, RIG), {"status": "RS", "operator": "x"})
    else:
        hub.cad.unit_status(uid(hub.cad, RIG), {"status": "RS", "operator": "radio"})
    row = hub.on(a, RIG)
    look_between(hub)
    with_rig(hub, b)
    assert hub.on(a, RIG)["id"] == row["id"] and hub.on(b, RIG) is None and hub.mine(b)["why"] == "busy"


def test_the_other_order_leaves_it_on_the_call_picked_last(tmp_path):
    hub = All(tmp_path)
    a, b = empty(hub), empty(hub)
    hub.yes()
    hub.answer(b, unit=RIG)                          # "with the rig", no place yet
    hub.answer(a, to="station", unit=RIG)
    hub.house()
    hub.leave()
    hub.f.say(hub.ava, P1, True)
    hub.turn()
    assert status_of(hub.cad, RIG) == "RS" and not hub.only(hub.on(a, RIG)["id"]) and hub.on(b, RIG) is None


def test_the_second_answer_taken_back_before_it_moved_the_rig(tmp_path):
    """The first pick stands again, as for any answer: their word then counts for it."""
    hub, a, b = picked_on(tmp_path)
    hub.answer(b, unit=RIG)
    hub.answer(b, status="not_coming")
    hub.house()
    hub.leave()
    hub.f.say(hub.ava, P1, True)
    hub.turn()
    assert status_of(hub.cad, RIG) == "RS" and not hub.only(hub.on(a, RIG)["id"]) and hub.on(b, RIG) is None


def test_the_second_answer_taken_back_after_it_moved_the_rig(tmp_path):
    """It comes off B as what the app put on does, and nothing puts it back on A."""
    hub, a, b = picked_on(tmp_path)
    with_rig(hub, b)
    hub.answer(b, status="not_coming")
    hub.turn()
    assert hub.on(a, RIG) is None and hub.on(b, RIG) is None


def test_a_newer_answer_with_another_rig_never_confirms_the_first(tmp_path):
    hub, a, b = picked_on(tmp_path)
    hub.answer(b, unit=RIG_B)
    hub.at(5)
    hub.turn()
    hub.leave()
    assert hub.on(b, RIG_B) and hub.on(b, RIG) is None
    row = hub.on(a, RIG)
    assert row is None or hub.only(row["id"])


def test_cards_joined_into_one_call_count_as_the_same_call(tmp_path, monkeypatch):
    """A's card is folded into K after the pick: their word still counts for the rig, now on K."""
    hub = All(tmp_path)
    a, kept = empty(hub), empty(hub)
    hub.yes()
    hub.answer(a, to="station", unit=RIG)
    hub.house()
    cards = [kept["id"], a["id"]]
    real = hub.r.calls.family
    monkeypatch.setattr(hub.r.calls, "family", lambda i: (kept["id"], cards) if i in cards else real(i))
    with hub.cad.store.tx() as db:
        hub.cad.sources._move_units(db, a["id"], kept["id"], "x", hub.clock.t)
        db.execute("UPDATE incidents SET status = 'dismissed' WHERE id = ?", (a["id"],))
    hub.leave()
    hub.f.say(hub.ava, P1, True)
    hub.turn()
    assert not hub.only(hub.on(kept, RIG)["id"])                      # confirmed, on the kept card


# -- two people, one rig ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["chief", "driver"])
def test_another_persons_answer_never_moves_the_rig_and_the_first_still_confirms_it(tmp_path, who):
    hub, a, b = picked_on(tmp_path)
    other, phone = (hub.ben, PB) if who == "chief" else (hub.cy, PC)
    look_between(hub)
    hub.yes(other, phone)
    hub.answer(b, who=other, phone=phone, unit=RIG)
    hub.near_call(other, phone)
    unmoved(hub, a, b)
    assert hub.mine(b, other)["why"] == "busy"
    hub.leave()
    hub.f.say(hub.ava, P1, True)
    hub.turn()
    for _ in range(3):
        hub.clock.t += 5
        hub.f.turn()
        hub.turn()
    assert not hub.only(hub.on(a, RIG)["id"]) and hub.on(b, RIG) is None


def test_the_other_ones_pick_holds_it_and_the_movers_word_confirms_nothing_there(tmp_path):
    hub, a, b = picked_on(tmp_path)
    hub.yes(hub.ben, PB)
    hub.answer(a, who=hub.ben, phone=PB, to="station", unit=RIG)
    look_between(hub)
    with_rig(hub, b)
    for _ in range(3):
        hub.clock.t += 5
        hub.f.turn()
        hub.turn()
    unmoved(hub, a, b)
    assert hub.mine(b)["why"] == "busy"
