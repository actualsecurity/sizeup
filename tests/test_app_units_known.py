"""The automation knows units the app put on a call (#1424, sizeup/chiefcars.py, "app-only": nothing but an app answer
says it is on it). Every case goes the real way: an app answer, the county's feed, the radio's words, the console.
Invented people and places."""
import pytest

from tests.test_auto_release import ma_call, status, steps, wait
from tests.test_chief_cars import CAR, RIG, Hub
from tests.test_full_department import R

pytestmark = pytest.mark.hand_dispatch_gate


def start(tmp_path, *units, mode="60control", kind="ALARM/COMM"):
    """A call of the county's with these units on it, and Ava's phone saying yes to location."""
    rig = R(tmp_path)
    rig.cad.auto.set_mode("60control", "x")
    hub = Hub(tmp_path, rig.cad, rig.clock)
    hub.yes()
    rig.county(units=units or ("R40",), kind=kind)
    if mode == "pcfd":
        rig.mode("pcfd")
    return rig, hub, {"id": rig.iid()}


def heard(rig, tid, words, unit=CAR, before=None):
    """One transmission of a unit's own radio; before(): what happens between it and its transcript."""
    t = rig.clock.t
    rig.radio(tid, t, "", tg=307, source="Fire/EMS 15", rig=unit, unit=unit)
    if before:
        before()
    rig.clock.t += 2
    rig.cad.store.db.execute("UPDATE radio_traffic SET text = ? WHERE id = ?", (words, tid))
    rig.cad._on_text(tid)
    rig.tick()
    return t


def confirmed(hub, aid) -> bool:
    return hub.mark(aid)["confirmed_at"] is not None


# -- the close -----------------------------------------------------------------------------------------------------


def test_a_car_only_the_app_put_on_holds_up_no_close_and_is_released_with_the_call(tmp_path):
    rig, hub, inc = start(tmp_path, "R40")
    hub.answer(inc)
    assert hub.on(inc)
    rig.clock.t += 100
    heard(rig, "307-a-call_a-t0", "Rescue 40 returning", unit="R40")
    rig.change_(unit_times={"R40": {"in_service": rig.clock.t}})
    wait(rig, 900)
    assert status(rig, inc["id"]) == "closed" and not steps(rig, inc["id"], "close?")
    assert hub.on(inc) is None and rig.status(CAR) in ("AQ", "AV")


@pytest.mark.parametrize("call", ["mutual aid", "full department"])
def test_a_changed_answer_never_starts_the_timed_close(tmp_path, call):
    """A mutual aid call, or a full department set nobody moved: the car that was only the app's was never there."""
    if call == "mutual aid":
        rig = R(tmp_path)
        rig.cad.auto.set_mode("60control", "x")
        hub = Hub(tmp_path, rig.cad, rig.clock)
        hub.yes()
        inc = {"id": ma_call(rig, units=())}                  # none of ours on it
    else:
        rig, hub, inc = start(tmp_path, "DPT239")
    hub.answer(inc)
    assert hub.on(inc)
    hub.answer(inc, status="not_coming")
    assert hub.on(inc) is None
    wait(rig, 1500)
    assert status(rig, inc["id"]) != "closed" and not steps(rig, inc["id"], "close?")


def test_the_countys_in_service_closes_with_the_car_on_it(tmp_path):
    rig, hub, inc = start(tmp_path, "R40")
    hub.answer(inc)
    rig.clock.t += 300
    rig.change_(times={"in_service": rig.clock.t})
    assert status(rig, inc["id"]) == "closed" and rig.status(CAR) in ("AQ", "AV")


# -- the radio's and the county's news on a unit the app moved ------------------------------------------------------


def test_the_radios_responding_after_the_apps_is_recorded_and_confirms(tmp_path):
    rig, hub, inc = start(tmp_path)
    hub.answer(inc)
    aid = hub.on(inc)["id"]
    rig.clock.t += 20
    t = heard(rig, "307-b-call_b-t0", "2391 responding")
    a = hub.on(inc)
    assert a["enroute_at"] == t and rig.status(CAR) == "RS" and confirmed(hub, aid)
    hub.answer(inc, status="not_coming")
    assert hub.on(inc)


@pytest.mark.parametrize("words,col,then", [("2391 on location", "onscene_at", "OL"), ("2391 responding", "enroute_at", "RS")])
def test_words_said_before_the_tap_and_heard_after_it_are_not_lost(tmp_path, words, col, then):
    rig, hub, inc = start(tmp_path, CAR)                      # the county has the car dispatched
    rig.clock.t += 10

    def tap():
        rig.clock.t += 3
        hub.answer(inc)
        assert rig.status(CAR) == "RS" and hub.on(inc)["enroute_at"] is None
    t = heard(rig, "307-c-call_c-t0", words, before=tap)
    assert hub.on(inc)[col] == t and rig.status(CAR) == then


def test_a_waiting_suggestion_is_not_dropped_by_the_apps_write(tmp_path):
    rig, hub, inc = start(tmp_path, mode="pcfd")
    hub.answer(inc)
    rig.clock.t += 20
    heard(rig, "307-d-call_d-t0", "2391 responding")
    [hint] = rig.cad.hints.active()
    hub.turn()
    assert [h["id"] for h in rig.cad.hints.active()] == [hint["id"]]
    rig.cad.hints.accept(hint["id"], "Lt. Test", by="person")
    assert hub.on(inc)["enroute_at"] is not None


def test_a_car_the_app_moved_forward_gets_the_radios_en_route_time(tmp_path):
    rig, hub, inc = start(tmp_path, CAR)
    assert rig.status(CAR) == "DP"
    rig.clock.t += 10
    hub.answer(inc)
    assert rig.status(CAR) == "RS" and hub.on(inc)["enroute_at"] is None
    rig.clock.t += 20
    t = heard(rig, "307-e-call_e-t0", "2391 responding")
    assert hub.on(inc)["enroute_at"] == t


def test_the_countys_en_route_time_confirms(tmp_path):
    rig, hub, inc = start(tmp_path)
    hub.answer(inc)
    aid = hub.on(inc)["id"]
    rig.clock.t += 30
    rig.change_(unit_times={CAR: {"responding": rig.clock.t}})
    assert hub.on(inc)["enroute_at"] is not None and confirmed(hub, aid)


@pytest.mark.parametrize("by", ["radio", "county"])
def test_the_radio_and_the_county_take_it_off_for_good(tmp_path, by):
    rig, hub, inc = start(tmp_path)
    hub.answer(inc)
    aid = hub.on(inc)["id"]
    rig.clock.t += 60
    if by == "radio":
        heard(rig, "307-f-call_f-t0", "2391 returning")
    else:
        rig.change_(units=("R40", CAR), unit_times={CAR: {"in_service": rig.clock.t}})
    assert hub.on(inc) is None and confirmed(hub, aid)
    hub.answer(inc)
    assert hub.on(inc) is None


# -- the dispatch time ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("by", ["console", "county", "page"])
def test_a_real_dispatch_of_a_unit_the_app_put_on_is_timed(tmp_path, by):
    rig, hub, inc = start(tmp_path, mode="pcfd" if by == "console" else "60control")
    hub.answer(inc)
    aid = hub.on(inc)["id"]
    assert hub.on(inc)["dispatched_at"] is None
    rig.clock.t += 60
    if by == "console":
        rig.cad.dispatch(inc["id"], {"unit_ids": [rig.uid(CAR)], "operator": "Lt. Test"})
    elif by == "county":
        rig.change_(units=("R40", CAR), unit_times={CAR: {"dispatched": rig.clock.t}})
    else:
        rig.cad.auto.on_page(inc["id"], [CAR], at=rig.clock.t)
    assert hub.on(inc)["dispatched_at"] == rig.clock.t and confirmed(hub, aid) and rig.status(CAR) == "RS"


# -- a row the app itself cleared never was on the call ------------------------------------------------------------


def picked_and_dropped(hub, inc):
    hub.answer(inc, to="station", unit=RIG)
    hub.house()
    assert hub.on(inc, RIG)
    hub.answer(inc, status="not_coming")
    assert hub.on(inc, RIG) is None


def test_the_county_puts_back_what_a_changed_answer_took_off(tmp_path):
    rig, hub, inc = start(tmp_path)
    picked_and_dropped(hub, inc)
    rig.change_(units=("R40", RIG))
    assert hub.on(inc, RIG)


def test_the_radio_puts_back_what_a_changed_answer_took_off(tmp_path):
    rig, hub, inc = start(tmp_path)
    hub.answer(inc)
    hub.answer(inc, status="not_coming")
    assert hub.on(inc) is None
    heard(rig, "307-g-call_g-t0", "2391 responding")
    assert hub.on(inc) and hub.on(inc)["enroute_at"] is not None


def test_a_persons_take_off_stays(tmp_path):
    rig, hub, inc = start(tmp_path)
    hub.answer(inc)
    rig.cad.unit_status(rig.uid(CAR), {"status": "AV", "operator": "Lt. Test"})
    rig.clock.t += 30
    rig.change_(units=("R40", CAR))
    heard(rig, "307-h-call_h-t0", "2391 responding")
    hub.answer(inc)
    assert hub.on(inc) is None


def full_call(tmp_path):
    rig = R(tmp_path)
    rig.cad.auto.set_mode("60control", "x")
    hub = Hub(tmp_path, rig.cad, rig.clock)
    hub.yes()
    rig.county()
    return rig, hub, {"id": rig.iid()}


def paged(rig):
    rig.clock.t += 40
    rig.paged()
    rig.clock.t += 100
    rig.tick()


def test_the_full_department_set_has_the_rig_a_changed_pick_took_off(tmp_path):
    rig, hub, inc = full_call(tmp_path)
    picked_and_dropped(hub, inc)
    paged(rig)
    assert len(rig.rigs()) > 2 and RIG in rig.rigs()


def test_a_rig_the_app_put_on_is_dispatched_with_the_set_and_stays(tmp_path):
    rig, hub, inc = full_call(tmp_path)
    hub.answer(inc, to="station", unit=RIG)
    hub.house()
    assert hub.on(inc, RIG)["dispatched_at"] is None
    paged(rig)
    assert hub.on(inc, RIG)["dispatched_at"] is not None
    hub.answer(inc, status="not_coming")
    assert RIG in rig.rigs() and hub.on(inc, RIG)["dispatched_at"] is not None
    wait(rig, 1500)
    assert status(rig, inc["id"]) != "closed" and not steps(rig, inc["id"], "close?")


def test_the_countys_call_takes_a_car_only_the_app_had_on_another(tmp_path):
    rig, hub, inc = start(tmp_path)
    hub.answer(inc)
    rig.clock.t += 60
    rig.feed.put("B2", **{"type": "ALARM/COMM", "location": "88 Invented Avenue", "units": (CAR,),
                          "times": {"dispatched": rig.clock.t}})
    rig.poll()
    assert hub.on(inc) is None and hub.on({"id": rig.iid("B2")})


# -- what stays as it was ------------------------------------------------------------------------------------------


def test_an_app_write_is_not_a_persons_work_and_times_nothing(tmp_path):
    rig, hub, inc = start(tmp_path)
    hub.answer(inc)
    assert not rig.cad.sources._worked(inc["id"])
    hub.answer(inc, status="not_coming")
    assert not rig.cad.sources._worked(inc["id"])
    assert not rig.cad.store.q("SELECT * FROM manual_edits WHERE incident_id = ?", (inc["id"],))
    [a] = hub.rows()
    assert a["dispatched_at"] is a["enroute_at"] is a["onscene_at"] is None
