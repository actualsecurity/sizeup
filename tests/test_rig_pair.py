""""Responding with the rig" moves a rig only together with that rig's radio (#1656). One of the two alone sets
nothing. Invented people and places."""
import pytest

from sizeup.cad.store import app_only, assumed
from sizeup.chiefcars import ChiefCars
from sizeup.follow import Follow
from tests.test_chief_cars import a_call
from tests.test_rig_follow import CY, DEE, PC, PD, All, tied
from tests.test_rig_location import CALL, add, person, post, status_of, uid
from tests.test_rig_responding import county, key_up

FAR = 40_000.0


class Silent(All):
    heard = False                                   # the radio is only what a test says
    there_first = False                             # ... and where the phone was


@pytest.fixture
def hub(tmp_path):
    return Silent(tmp_path)


def silent(tmp_path):
    hub = tied(tmp_path)
    hub.heard = hub.there_first = False
    return hub


def status(hub, unit="E60"):
    return hub.cad.store.lists.role(status_of(hub.cad, unit))


def on(hub, inc, unit="E60"):
    return hub.cad.store.one("SELECT * FROM assignments WHERE incident_id = ? AND unit_id = ? AND cleared_at IS NULL",
                             (inc["id"], uid(hub.cad, unit)))


def flag(hub, inc, sql, unit="E60"):
    return bool(hub.cad.store.one(f"SELECT 1 AS x FROM assignments a WHERE a.id = ? AND {sql}",
                                  (on(hub, inc, unit)["id"],)))


def whys(hub, inc):
    return [r["text"] for r in hub.cad.store.q("SELECT text FROM events WHERE incident_id = ? AND kind = 'status'",
                                               (inc["id"],))]


def history(hub, unit="E60"):
    return len(hub.cad.store.q("SELECT id FROM unit_history WHERE unit_id = ?", (uid(hub.cad, unit),)))


def tap(hub, inc, north=20.0, who=None, phone=PC, unit="E60"):
    """The answer, the yes to sharing, and the phone's first place."""
    hub.yes(who or hub.cy, phone)
    hub.with_rig(inc, who=who, phone=phone, unit=unit)
    said = hub.clock.t
    if north is not None:
        hub.near_call(who, phone, north)
    return said


def radio(hub, after=15, **row):
    key_up(hub, after=after, **row)
    at = hub.clock.t
    hub.turn()
    return at


def nothing(hub, inc):
    assert on(hub, inc) is None and status(hub) == "free" and not hub.f.positions()


def mine(hub, who=None, phone=PC):
    return hub.f.my_rig(who or hub.cy, phone)


def confirmed_responding(hub, inc, at):
    assert status(hub) == "enroute" and on(hub, inc)["enroute_at"] == at
    assert not flag(hub, inc, app_only("a")) and not flag(hub, inc, assumed("a"))


# -- one of the two ------------------------------------------------------------------------------------------------

def test_a_tap_alone_from_near_moves_nothing_and_the_phone_keeps_sending(hub):
    inc = a_call(hub)
    tap(hub, inc)
    nothing(hub, inc)
    got = mine(hub)
    assert got["share"] and got["reason"] == "on_call" and "phase" not in got and not got.get("ask")
    assert hub.cars.my_unit(hub.cy, inc["id"])["state"] == "waiting"
    hub.clock.t += 600
    sent = hub.near_call(north=600.0)
    assert sent["share"] and sent["kept"] and "phase" not in sent
    nothing(hub, inc)


@pytest.mark.parametrize("north, why", [(FAR, "too_far"), (None, "no_place")])
def test_a_tap_from_far_or_with_no_place_is_refused_with_the_radio_or_without(hub, north, why):
    inc = a_call(hub)
    tap(hub, inc, north)
    hub.clock.t += 200
    radio(hub)
    nothing(hub, inc)
    assert (mine(hub)["share"], mine(hub)["reason"]) == (False, why)


def test_the_radio_alone_moves_nothing(hub):
    inc = a_call(hub)
    radio(hub)
    nothing(hub, inc)


def test_without_the_yes_to_sharing_the_pair_moves_nothing(hub):
    inc = a_call(hub)
    hub.with_rig(inc)
    radio(hub)
    nothing(hub, inc)


# -- the two, either way round -------------------------------------------------------------------------------------

def test_the_radio_then_the_tap(hub):
    inc = a_call(hub)
    radio(hub)
    at = radio(hub, after=20)                       # the latest one before the tap
    hub.clock.t += 40
    tap(hub, inc)
    confirmed_responding(hub, inc, at)
    assert mine(hub)["phase"] == "in_rig"
    hub.near_call(north=550.0)                      # its next place is the rig's
    assert "E60" in hub.f.positions()
    assert any("App and radio" in t for t in whys(hub, inc))


@pytest.mark.parametrize("later", [5, 1500])
def test_the_tap_then_the_radio_with_no_further_place(hub, later):
    inc = a_call(hub)
    tap(hub, inc)
    at = radio(hub, after=later)
    confirmed_responding(hub, inc, at)
    assert mine(hub)["phase"] == "in_rig"
    radio(hub, after=30)                            # the first one after it: a later one moves nothing
    assert on(hub, inc)["enroute_at"] == at


def test_past_an_hour_the_phone_is_let_go_and_the_radio_still_counts(hub):
    inc = a_call(hub)
    tap(hub, inc)
    hub.clock.t += 3700
    assert not mine(hub)["share"] and mine(hub)["reason"] not in ("no_place", "too_far")
    at = radio(hub)
    confirmed_responding(hub, inc, at)


def test_while_pcfd_dispatches_it_is_the_same(hub, monkeypatch):
    monkeypatch.setattr(hub.cad.auto, "mode", lambda: "pcfd")
    inc = a_call(hub)
    tap(hub, inc)
    nothing(hub, inc)
    confirmed_responding(hub, inc, radio(hub))


# -- what does not count -------------------------------------------------------------------------------------------

def test_a_transmission_from_before_the_call(hub):
    hub.clock.t += 100
    key_up(hub)
    hub.clock.t += 60
    inc = a_call(hub)
    tap(hub, inc)
    hub.turn()
    nothing(hub, inc)


@pytest.mark.parametrize("row", [{"rig": "E61"}, {"dispatcher": 1}, {"tones": "page"}, {"turn": 2}])
def test_another_rig_a_dispatcher_a_page_or_a_later_turn(hub, row):
    inc = a_call(hub)
    tap(hub, inc)
    radio(hub, **row)
    nothing(hub, inc)


@pytest.mark.parametrize("change", ["not_coming", "to_station", "not_in_the_rig"])
def test_a_changed_answer_or_not_in_the_rig_between_the_two(hub, change):
    inc = a_call(hub)
    tap(hub, inc)
    if change == "not_in_the_rig":
        hub.f.say(hub.cy, PC, False)
    elif change == "not_coming":
        hub.answer(inc, status="not_coming", who=hub.cy, phone=PC)
    else:
        hub.answer(inc, to="station", who=hub.cy, phone=PC)
    radio(hub)
    nothing(hub, inc)


def test_the_call_closed_between_the_two(hub):
    inc = a_call(hub)
    tap(hub, inc)
    hub.cad.close(inc["id"], {"operator": "x", "disposition": "COMPLETE"})
    radio(hub)
    assert status(hub) == "free" and not hub.f.positions()


def test_two_people_tapping_one_rig(hub):
    inc = a_call(hub)
    tap(hub, inc)
    tap(hub, inc, who=hub.ben, phone=PD)
    nothing(hub, inc)
    at = radio(hub)
    confirmed_responding(hub, inc, at)
    moved = history(hub)
    hub.turn()
    assert history(hub) == moved and mine(hub, hub.ben, PD)["phase"] == "in_rig"


def test_the_hub_restarting_between_the_two(hub):
    inc = a_call(hub)
    tap(hub, inc)
    cad = hub.cad
    hub.f = cad.follow = cad.rigs.choice = Follow(hub.r, cad)
    hub.f.following = True
    hub.cars = hub.service.cars = hub.f.cars = cad.rigs.car = ChiefCars(hub.r, cad, hub.f, hub.log.append)
    hub.f.put_on = hub.cars.put
    hub.clock.t += 400
    confirmed_responding(hub, inc, radio(hub))


def test_a_rig_out_on_another_call_is_not_moved(hub):
    first = a_call(hub)
    county(hub, first, "E60")
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.clock.t += 60
    second = a_call(hub)
    tap(hub, second)
    radio(hub)
    assert on(hub, second) is None and on(hub, first) is not None and not hub.f.positions()


def test_a_rig_out_of_service(hub):
    inc = a_call(hub)
    tap(hub, inc)
    out = next(s for s in hub.cad.store.lists.status_ids if hub.cad.store.lists.role(s) == "oos")
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": out, "note": "pump"})
    radio(hub)
    assert on(hub, inc) is None and status(hub) == "oos" and not hub.f.positions()


# -- a rig already on the call -------------------------------------------------------------------------------------

def test_the_countys_dispatched_rig_goes_on_by_the_pair_never_before_it_was_put_on(hub):
    inc = a_call(hub)
    radio(hub)                                      # keyed up before the county put it on
    hub.clock.t += 30
    county(hub, inc, "E60")
    put = on(hub, inc)["assigned_at"]
    hub.clock.t += 5
    tap(hub, inc, None)
    assert status(hub) == "dispatched"
    hub.near_call(north=20.0)
    confirmed_responding(hub, inc, put)
    hub.f.say(hub.cy, PC, False)                    # only what the pair wrote comes off
    assert on(hub, inc)["enroute_at"] is None and status(hub) == "dispatched"


def test_an_assumed_rig_is_made_firm_by_the_pair_not_by_the_tap(hub):
    inc = a_call(hub)
    hub.cad.store.assign(inc["id"], [uid(hub.cad, "E60")], "Full department · auto",
                         rule={"at": {uid(hub.cad, "E60"): hub.clock.t}})
    tap(hub, inc)
    assert flag(hub, inc, assumed("a")) and status(hub) == "dispatched"
    at = radio(hub)
    confirmed_responding(hub, inc, at)
    hub.f.say(hub.cy, PC, False)
    assert flag(hub, inc, assumed("a")) and status(hub) == "dispatched"


def test_a_rig_the_county_has_en_route_keeps_its_time_and_is_not_written_again(hub):
    inc = a_call(hub)
    county(hub, inc, "E60")
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    when, moved = on(hub, inc)["enroute_at"], history(hub)
    hub.clock.t += 60
    tap(hub, inc)
    radio(hub)
    assert on(hub, inc)["enroute_at"] == when and history(hub) == moved
    hub.f.say(hub.cy, PC, False)
    assert on(hub, inc)["enroute_at"] == when and status(hub) == "enroute" and history(hub) == moved


def test_not_in_the_rig_takes_off_what_the_pair_put_on(hub):
    inc = a_call(hub)
    tap(hub, inc)
    radio(hub)
    hub.f.say(hub.cy, PC, False)
    assert on(hub, inc) is None and status(hub) != "enroute"
    radio(hub)
    assert on(hub, inc) is None


def test_not_in_the_rig_leaves_it_for_the_other_and_the_last_takes_it(hub):
    inc = a_call(hub)
    tap(hub, inc)
    tap(hub, inc, who=hub.ben, phone=PD)
    at = radio(hub)
    hub.f.say(hub.cy, PC, False)
    confirmed_responding(hub, inc, at)
    hub.f.say(hub.ben, PD, False)
    assert on(hub, inc) is None


def test_a_console_undo_is_not_written_again(hub):
    inc = a_call(hub)
    county(hub, inc, "E60")
    tap(hub, inc)
    radio(hub)
    step = hub.cad.store.one("SELECT id FROM auto_steps WHERE source = 'rig' AND kind = 'status'")
    hub.cad.auto.undo(inc["id"], step["id"], "Dispatcher")
    tap(hub, inc, who=hub.ben, phone=PD)
    radio(hub)
    assert status(hub) == "dispatched" and on(hub, inc)["enroute_at"] is None


# -- a tied phone --------------------------------------------------------------------------------------------------

def tied_tap(hub, inc, north=20.0):
    hub.with_rig(inc, who=hub.dee, phone=PD)
    lat, lon = hub.home
    hub.clock.t += 10
    try:
        hub.cad.rigs.take({"lat": lat + north / 111_000, "lon": lon, "at": hub.clock.t}, DEE, PD)
    except Exception:  # noqa: BLE001 - "not sent" is an answer here
        pass
    hub.turn()


def test_a_tied_phones_tap_alone_moves_nothing_and_it_goes_on_sending(tmp_path):
    hub = silent(tmp_path)
    inc = a_call(hub)
    tied_tap(hub, inc)
    nothing(hub, inc)
    hub.clock.t += 600
    assert hub.cad.rigs.sharing("E60").on


def test_a_tied_phones_tap_then_the_radio_and_not_in_the_rig(tmp_path):
    hub = silent(tmp_path)
    inc = a_call(hub)
    tied_tap(hub, inc)
    hub.clock.t += 600
    at = radio(hub)
    confirmed_responding(hub, inc, at)
    assert hub.cad.rigs._counting("E60", DEE, PD)
    hub.cad.rigs.not_in_rig(DEE, PD)
    hub.f.tied_out(DEE, "E60")
    assert on(hub, inc) is None


def test_a_tied_phone_the_radio_then_the_tap_and_from_far(tmp_path):
    hub = silent(tmp_path)
    inc = a_call(hub)
    at = radio(hub)
    hub.clock.t += 5
    tied_tap(hub, inc, FAR)
    nothing(hub, inc)
    tied_tap(hub, inc)
    confirmed_responding(hub, inc, at)


# -- is the phone the rig's: only if it was also seen at that rig's firehouse for this call (#1482's proofs) -------

def station_places(hub):
    return "E60" in hub.f.positions()


def apart(hub, inc, at, who=None, phone=PC):
    """Responding, and nothing of this phone's is the rig's."""
    confirmed_responding(hub, inc, at)
    got = mine(hub, who, phone)
    assert not got["share"] and got["reason"] == "not_at_station" and "phase" not in got and "waits" not in got
    assert not station_places(hub)


def test_tapped_in_their_own_car_far_from_the_firehouse_while_the_crew_keys_up(hub):
    inc = a_call(hub)
    tap(hub, inc, 5000.0)
    at = radio(hub)
    apart(hub, inc, at)
    hub.near_call(north=5100.0)
    hub.near_call(north=20.0)                       # getting there afterwards lends it nothing
    apart(hub, inc, at)
    assert hub.cars.my_unit(hub.cy, inc["id"])["state"] == "on"
    hub.f.say(hub.cy, PC, False)                    # their "no" still takes back what the pair wrote
    assert on(hub, inc) is None


def test_the_radio_first_then_a_tap_from_their_own_car(hub):
    inc = a_call(hub)
    at = radio(hub)
    tap(hub, inc, 5000.0)
    apart(hub, inc, at)


def test_tapped_at_the_firehouse(hub):
    inc = a_call(hub)
    tap(hub, inc, 20.0)
    at = radio(hub)
    confirmed_responding(hub, inc, at)
    assert mine(hub)["phase"] == "in_rig"
    hub.near_call(north=500.0)
    assert station_places(hub)


@pytest.mark.parametrize("ago, lent", [(120, True), (3600, False)])
def test_tapped_on_the_road_after_leaving_the_firehouse_with_it(hub, ago, lent):
    hub.yes(hub.cy, PC)
    hub.clock.t += 4000
    inc = a_call(hub)
    hub.clock.t += 180
    hub.with_rig(inc)
    lat, lon = hub.home                             # the phone's last known place, taken at the firehouse
    hub.f.take(hub.cy, PC, {"lat": lat, "lon": lon, "at": hub.clock.t - ago, "accuracy": 10.0})
    hub.near_call(north=1500.0)
    at = radio(hub)
    confirmed_responding(hub, inc, at)
    assert (mine(hub).get("phase") == "in_rig") is lent


def test_automatic_duty_at_the_firehouse_is_a_sighting_too(hub, monkeypatch):
    house = next(f for f in hub.cad.firehouses)
    monkeypatch.setattr(hub.r, "house_of", lambda person: house.get("id") or house["name"])
    inc = a_call(hub)
    tap(hub, inc, 400.0)
    at = radio(hub)
    confirmed_responding(hub, inc, at)
    assert mine(hub)["phase"] == "in_rig"


@pytest.mark.parametrize("north, lent", [(20.0, True), (5000.0, False)])
def test_a_tied_phone_is_the_rig_only_if_seen_at_its_firehouse(tmp_path, north, lent):
    hub = silent(tmp_path)
    inc = a_call(hub)
    tied_tap(hub, inc, north)
    at = radio(hub)
    confirmed_responding(hub, inc, at)
    assert bool(hub.cad.rigs._counting("E60", DEE, PD)) is lent
    assert hub.cars.my_unit(hub.dee, inc["id"])["state"] == "on"


# -- what the app is told while only the radio is missing ----------------------------------------------------------

def test_waits_radio_only_while_the_radio_is_all_that_is_missing(hub):
    inc = a_call(hub)
    hub.yes(hub.cy, PC)
    hub.with_rig(inc)
    assert "waits" not in mine(hub)                  # no place yet either
    hub.near_call(north=20.0)
    assert mine(hub)["waits"] == "radio"
    radio(hub)
    assert "waits" not in mine(hub)


@pytest.mark.parametrize("why", ["not_in_the_rig", "out_of_service", "too_far", "busy"])
def test_no_waits_when_more_than_the_radio_is_missing(hub, why):
    if why == "busy":
        first = a_call(hub)
        county(hub, first, "E60")
        hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
        hub.clock.t += 60
    inc = a_call(hub)
    tap(hub, inc, FAR if why == "too_far" else 20.0)
    if why == "not_in_the_rig":
        hub.f.say(hub.cy, PC, False)
    if why == "out_of_service":
        out = next(s for s in hub.cad.store.lists.status_ids if hub.cad.store.lists.role(s) == "oos")
        hub.cad.unit_status(uid(hub.cad, "E60"), {"status": out, "note": "pump"})
        hub.turn()
    assert "waits" not in (mine(hub) or {})


@pytest.mark.parametrize("north", [20.0, 5000.0])
def test_manning_reads_what_the_pair_wrote_as_a_rig_that_went(hub, north):
    inc = a_call(hub)
    tap(hub, inc, north)
    radio(hub)
    hub.clock.t += 60
    hub.cad.close(inc["id"], {"operator": "x", "disposition": "COMPLETE"})
    rows = hub.cad.store.manning_clears(0.0, [], 900.0)
    assert [r["went"] for r in rows if r["unit_id"] == uid(hub.cad, "E60")] == [1]


# -- a tap waiting for the radio dies once the rig has been elsewhere ----------------------------------------------


def elsewhere(hub, inc_first, silent_clear=True):
    """The county sends E60 to a second call after the tap, and clears it before any key-up."""
    hub.clock.t += 60
    second = a_call(hub)
    county(hub, second, "E60")
    if silent_clear:
        hub.clock.t += 60
        hub.cad.close(second["id"], {"operator": "x", "disposition": "COMPLETE"})
    hub.turn()
    return second


@pytest.mark.parametrize("cleared", [True, False])
def test_a_waiting_tap_is_dead_once_the_rig_has_been_on_another_call(hub, cleared):
    inc = a_call(hub)
    tap(hub, inc)
    elsewhere(hub, inc, cleared)
    radio(hub)
    assert on(hub, inc) is None and (cleared is False or status(hub) != "enroute")
    assert "waits" not in (mine(hub) or {}) and not hub.f.positions()


def test_a_tied_waiting_tap_dies_the_same_way(tmp_path):
    hub = silent(tmp_path)
    inc = a_call(hub)
    tied_tap(hub, inc)
    elsewhere(hub, inc)
    radio(hub)
    assert on(hub, inc) is None and status(hub) != "enroute"


def test_a_rig_already_on_the_call_is_not_moved_to_responding_by_a_dead_tap(hub):
    inc = a_call(hub)
    county(hub, inc, "E60")
    tap(hub, inc)
    elsewhere(hub, inc)
    radio(hub)
    assert not [x for x in whys(hub, inc) if "App and radio" in x]


def test_an_assumed_rig_elsewhere_does_not_kill_the_tap(hub):
    inc = a_call(hub)
    tap(hub, inc)
    hub.clock.t += 60
    second = a_call(hub)
    hub.cad.store.assign(second["id"], [uid(hub.cad, "E60")], "Full department · auto",
                         rule={"at": {uid(hub.cad, "E60"): hub.clock.t}})
    at = radio(hub)
    confirmed_responding(hub, inc, at)


def test_another_phones_sighting_does_not_erase_a_waiting_ones(hub):
    inc = a_call(hub)
    tap(hub, inc)
    hub.clock.t += 2 * 3600
    lat, lon = hub.home
    hub.f.sighted((hub.ben, PD), hub.f._unit(str(uid(hub.cad, "E60"))),
                  {"lat": lat, "lon": lon, "at": hub.clock.t, "accuracy": 10.0})
    at = radio(hub)
    confirmed_responding(hub, inc, at)
    assert mine(hub)["phase"] == "in_rig"


def test_a_card_merged_into_this_one_is_the_same_call(hub, monkeypatch):
    inc = a_call(hub)
    tap(hub, inc)
    hub.clock.t += 60
    other_card = a_call(hub)
    county(hub, other_card, "E60")
    monkeypatch.setattr(hub.f, "_family", lambda iid: {inc["id"], other_card["id"]})
    assert not hub.f.moved_on(inc["id"], uid(hub.cad, "E60"), 0.0)
