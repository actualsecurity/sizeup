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


# -- words said before the tap, heard after it (the review of #1424) -----------------------------------------------


@pytest.mark.parametrize("words", ["2391 returning", "2391 available", "2391 in quarters"])
def test_free_words_said_before_the_tap_never_take_the_car_off_the_new_call(tmp_path, words):
    rig, hub, inc = start(tmp_path)
    rig.clock.t += 10

    def tap():
        rig.clock.t += 3
        hub.answer(inc)
    heard(rig, "307-i-call_i-t0", words, before=tap)
    assert hub.on(inc) and rig.status(CAR) == "RS"
    heard(rig, "307-j-call_j-t0", "2391 on location")
    assert hub.on(inc)["onscene_at"] is not None


def test_a_late_returning_never_takes_off_the_rig_a_phone_put_on(tmp_path):
    rig, hub, inc = start(tmp_path)

    def tap():
        rig.clock.t += 3
        hub.answer(inc, to="station", unit=RIG)
        hub.house()
        assert hub.on(inc, RIG)
    heard(rig, "307-k-call_k-t0", "Engine 60 returning", unit=RIG, before=tap)
    assert hub.on(inc, RIG)


def test_a_suggestion_to_free_it_made_before_the_tap_is_dropped_by_the_tap(tmp_path):
    rig, hub, inc = start(tmp_path, mode="pcfd")
    rig.cad.unit_status(rig.uid(CAR), {"status": "OL", "operator": "Lt. Test"})
    rig.cad.unit_status(rig.uid(CAR), {"status": "AV", "operator": "Lt. Test"})
    rig.cad.store.db.execute("UPDATE units SET status = 'RS' WHERE id = ?", (rig.uid(CAR),))
    rig.clock.t += 5
    heard(rig, "307-l-call_l-t0", "2391 returning")
    assert rig.cad.hints.active()
    rig.clock.t += 3
    hub.answer(inc)
    rig.cad.hints.sweep()
    assert hub.on(inc) is None or not rig.cad.hints.active()


def county_moves_it(rig, hub, inc):
    """The county lists the car on another call by mistake, then takes it off there; that call ends."""
    rig.clock.t += 60
    other = {"type": "ALARM/COMM", "location": "88 Invented Avenue"}
    rig.feed.put("B2", **other, units=(CAR,), times={"dispatched": rig.clock.t})
    rig.poll()
    second = rig.iid("B2")
    assert hub.on(inc) is None and hub.on({"id": second})
    rig.clock.t += 60
    rig.feed.put("B2", **other, units=("L31",), times={"dispatched": rig.clock.t})
    rig.poll()
    wait(rig, 120)
    assert hub.on({"id": second}) is None
    rig.cad.close(second, {"disposition": rig.cad.store.lists.disposition_codes[0], "operator": "Lt. Test"})


def test_the_county_lists_it_back_after_moving_it_by_mistake(tmp_path):
    rig, hub, inc = start(tmp_path)
    hub.answer(inc)
    county_moves_it(rig, hub, inc)
    rig.clock.t += 30
    rig.change_(units=("R40", CAR))
    assert hub.on(inc)
    rig.clock.t += 30
    heard(rig, "307-m-call_m-t0", "2391 on location")
    assert hub.on(inc)["onscene_at"] is not None


# -- said before the call was opened -------------------------------------------------------------------------------


def said_before_the_call(tmp_path, words, county_lists=(), tap=False):
    rig = R(tmp_path)
    rig.cad.auto.set_mode("60control", "x")
    hub = Hub(tmp_path, rig.cad, rig.clock)
    hub.yes()
    made = {}

    def opened():
        rig.clock.t += 30
        rig.county(units=("R40", *county_lists), kind="ALARM/COMM")
        made.update(id=rig.iid())
        if tap:
            rig.clock.t += 3
            hub.answer(made)
    rig.clock.t += 60
    t = heard(rig, "307-n-call_n-t0", words, before=opened)
    return rig, hub, made, t


def test_on_location_said_before_the_call_gives_it_no_on_scene_time(tmp_path):
    rig, hub, inc, _ = said_before_the_call(tmp_path, "2391 on location", tap=True)
    assert hub.on(inc)["onscene_at"] is None and rig.status(CAR) == "RS"


@pytest.mark.parametrize("tap", [False, True])
def test_responding_said_a_little_before_the_call_is_kept_as_before(tmp_path, tap):
    """As main has it for a unit on no call: put on, en route at the time heard."""
    rig, hub, inc, t = said_before_the_call(tmp_path, "2391 responding", tap=tap)
    assert hub.on(inc)["enroute_at"] == t


def test_the_countys_listing_stands_over_words_said_before_it(tmp_path):
    """As main: the county put it on after the words, so they change nothing."""
    rig, hub, inc, _ = said_before_the_call(tmp_path, "2391 responding", county_lists=(CAR,))
    assert hub.on(inc)["enroute_at"] is None and rig.status(CAR) == "DP"


# -- taken off or moved by automation: what brings it back ---------------------------------------------------------


SAYS = {CAR: "2391", RIG: "Engine 60"}


def tap(hub, inc, unit):
    """Their own answer that puts the unit on: a chief's car to the scene, a rig picked at the firehouse."""
    if unit == CAR:
        hub.answer(inc)
    else:
        hub.answer(inc, to="station", unit=unit)
        hub.house()


def with_rig(hub, inc, unit):
    """"Responding with the rig", their phone at the firehouse."""
    hub.r.scene = hub.f.following = True
    hub.answer(inc, unit=unit)
    hub.at(5)
    hub.turn()


def by_answer(rig, hub, inc, unit):
    hub.answer(inc, status="not_coming")


def by_apps_move(rig, hub, inc, unit):
    """The same person goes "with the rig" to another call, which moves it, then takes that answer back."""
    rig.clock.t += 60
    rig.feed.put("B2", type="ALARM/COMM", location="88 Invented Avenue", units=("L31",), times={"dispatched": rig.clock.t})
    rig.poll()
    second = {"id": rig.iid("B2")}
    hub.answer(second, unit=unit)
    hub.turn()
    assert hub.on(second, unit) and hub.on(inc, unit) is None
    hub.answer(second, status="not_coming")
    rig.cad.close(second["id"], {"disposition": rig.cad.store.lists.disposition_codes[0], "operator": "Lt. Test"})


def by_county_move(rig, hub, inc, unit):
    county_moves_it(rig, hub, inc)


def by_radio_returning(rig, hub, inc, unit):
    rig.clock.t += 60
    heard(rig, "307-o-call_o-t0", f"{SAYS[unit]} returning", unit=unit)


def by_county_in_service(rig, hub, inc, unit):
    rig.clock.t += 60
    rig.change_(units=("R40", unit), unit_times={unit: {"in_service": rig.clock.t}})


def by_a_person(rig, hub, inc, unit):
    rig.cad.unit_status(rig.uid(unit), {"status": "AV", "operator": "Lt. Test"})


def radio_brings(rig, hub, inc, unit):
    rig.clock.t += 1500                                     # long after: no call just opened
    heard(rig, "307-p-call_p-t0", f"{SAYS[unit]} responding", unit=unit)


def county_brings(rig, hub, inc, unit):
    rig.clock.t += 30
    rig.change_(units=("R40", unit), unit_times={unit: {"dispatched": rig.clock.t}})


def console_brings(rig, hub, inc, unit):
    rig.mode("pcfd")                                      # (under 60 Control the console dispatches nothing)
    rig.cad.dispatch(inc["id"], {"unit_ids": [rig.uid(unit)], "operator": "Lt. Test"})


def answer_brings(rig, hub, inc, unit):
    tap(hub, inc, unit)


BRINGS = (radio_brings, county_brings, console_brings, answer_brings)
# (what takes it off or moves it, the unit, whether each of BRINGS puts it back. The radio's "responding" long after
# never does: it may be for a call the county hasn't listed yet)
TABLE = [
    (by_answer, CAR, (False, True, True, True)),
    (by_answer, RIG, (False, True, True, True)),
    (by_apps_move, RIG, (False, True, True, True)),          # (a car is never moved by an answer: "busy")
    (by_county_move, CAR, (False, True, True, True)),
    (by_radio_returning, CAR, (False, True, True, False)),   # real news: a new answer alone does not (#1424)
    (by_county_in_service, CAR, (False, True, True, False)),
    (by_a_person, CAR, (False, True, True, False)),         # (the county sends it again: as main, for any rig)
]


@pytest.mark.parametrize("off,unit,brings,back", [(off, u, b, yes) for off, u, row in TABLE for b, yes in zip(BRINGS, row)],
                         ids=lambda x: getattr(x, "__name__", str(x)))
def test_what_brings_it_back(tmp_path, off, unit, brings, back):
    rig, hub, inc = start(tmp_path)
    (with_rig if off is by_apps_move else tap)(hub, inc, unit)        # (only a rig taken "with the rig" is moved)
    assert hub.on(inc, unit)
    off(rig, hub, inc, unit)
    assert hub.on(inc, unit) is None
    brings(rig, hub, inc, unit)
    assert (hub.on(inc, unit) is not None) is back


@pytest.mark.parametrize("brings", BRINGS, ids=lambda x: x.__name__)
def test_one_only_the_app_had_on_a_call_closed_and_reopened_comes_back(tmp_path, brings):
    rig, hub, inc = start(tmp_path)
    hub.answer(inc)
    rig.cad.close(inc["id"], {"disposition": rig.cad.store.lists.disposition_codes[0], "operator": "Lt. Test"})
    assert hub.on(inc) is None
    rig.cad.reopen(inc["id"], {"operator": "Lt. Test"})
    brings(rig, hub, inc, CAR)
    assert (hub.on(inc) is not None) is (brings is not radio_brings)


# -- its next "responding" is for the next call --------------------------------------------------------------------


def worked_and_cleared_by_county(rig, hub, inc):
    heard(rig, "307-q-call_q-t0", "2391 responding")
    rig.clock.t += 60
    rig.change_(units=("R40", CAR), unit_times={CAR: {"in_service": rig.clock.t}})


def worked_and_returning(rig, hub, inc):
    heard(rig, "307-r-call_r-t0", "2391 responding")
    rig.clock.t += 60
    heard(rig, "307-s-call_s-t0", "2391 returning")


@pytest.mark.parametrize("left", [worked_and_cleared_by_county, worked_and_returning,
                                  lambda rig, hub, inc: hub.answer(inc, status="not_coming"), county_moves_it],
                         ids=["county in service", "returning", "declined", "county move"])
def test_the_next_responding_is_the_next_calls(tmp_path, left):
    """A still open, 35 minutes on: "responding" before the county has listed the new call."""
    rig, hub, inc = start(tmp_path)
    hub.answer(inc)
    rig.clock.t += 30
    left(rig, hub, inc)
    assert hub.on(inc) is None
    had = hub.rows()
    rig.clock.t += 2100
    heard(rig, "307-t-call_t-t0", "2391 responding")
    assert hub.on(inc) is None
    rig.clock.t += 45
    rig.feed.put("C3", type="ALARM/COMM", location="9 Invented Road", units=(CAR,), times={"dispatched": rig.clock.t})
    rig.poll()
    third = {"id": rig.iid("C3")}
    assert hub.on(third)
    rig.clock.t += 120
    t = heard(rig, "307-u-call_u-t0", "2391 on location")
    assert hub.on(third)["onscene_at"] == t and hub.on(inc) is None
    assert [r for r in hub.rows() if r["incident_id"] == inc["id"]] == [r for r in had if r["incident_id"] == inc["id"]]
