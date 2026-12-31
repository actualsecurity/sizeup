"""A person's word that they are in a rig confirms it only on the call of their newest answer with that rig (#1584,
docs/mobile-api.md section 10.3). Invented people and places."""
import pytest

from tests.test_chief_cars import P1, PB, RIG, RIG_B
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
    """To B, and confirmed there by the pair (#1656)."""
    row = hub.on(b, RIG)
    assert hub.on(a, RIG) is None and row and not hub.only(row["id"]) and status_of(hub.cad, RIG) == "RS"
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


def test_a_newer_pick_to_the_station_moves_nothing_and_the_radio_confirms_the_first(tmp_path):
    """E60 has left with others before anything says so; Ava, still at the house, picks it for a second call."""
    hub, a, b = picked_on(tmp_path)
    hub.answer(b, to="station", unit=RIG)
    hub.house()
    hub.turn()
    unmoved(hub, a, b)
    assert hub.mine(b)["why"] == "busy"
    hub.cad.store.set_unit_status(uid(hub.cad, RIG), "RS", "x", by="radio")
    hub.turn()
    row = hub.on(a, RIG)
    assert row and not hub.only(row["id"]) and status_of(hub.cad, RIG) == "RS" and hub.on(b, RIG) is None


def test_their_word_for_a_newer_pick_to_the_station_confirms_nothing_on_the_first(tmp_path):
    """Seen at the firehouse again for the second pick, the phone is in the rig for that call, not the first."""
    hub, a, b = picked_on(tmp_path)
    hub.answer(b, to="station", unit=RIG)
    hub.house()
    hub.leave()
    hub.f.say(hub.ava, P1, True)
    hub.turn()
    unmoved(hub, a, b)


def test_a_newer_answer_that_was_not_put_on_leaves_their_word_to_the_first(tmp_path):
    """In the rig for A, then a pick for B before the hub has looked: B gets nothing, and A has their word."""
    hub, a, b = picked_on(tmp_path)
    hub.leave()
    hub.f.say(hub.ava, P1, True)
    hub.answer(b, to="station", unit=RIG)
    hub.turn()
    row = hub.on(a, RIG)
    assert hub.mine(b)["state"] == "not_put" and hub.on(b, RIG) is None
    assert row and not hub.only(row["id"]) and status_of(hub.cad, RIG) == "RS"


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
    """The radio confirmed it on B (#1656): a changed answer takes nothing off, and nothing puts it back on A."""
    hub, a, b = picked_on(tmp_path)
    with_rig(hub, b)
    hub.answer(b, status="not_coming")
    hub.turn()
    assert hub.on(a, RIG) is None and hub.on(b, RIG)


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
