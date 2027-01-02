"""Which rigs are manned (#1441, docs/mobile-api.md section 10.6): the pure function, one case per row of the section's
two tables and per rule under them, then what the hub does with it. Invented units, people and firehouses."""
import threading
from types import SimpleNamespace

import pytest

from sizeup.api.v1.switches import Switches
from sizeup.api.v1.wire import make_responders
from sizeup.cloud.hubstore import MonitorDb
from sizeup.config import ConfigError, load
from sizeup.manning import manning

H1, H2, H3 = "house-1", "house-2", "house-3"


def unit(name, house=H1, **kw):
    return {"name": name, "car": False, "house": house, "left": False, "oos": False, **kw}


def car(name="99X", **kw):
    return unit(name, None, car=True, **kw)


def who(counts=None, drives=(), home=None, tie=None):
    return {"counts": counts, "drives": set(drives), "home": home, "tie": tie}


def answer(to="station", rig=None, place=None, status="responding", at=100.0, **kw):
    return {"status": status, "to": to, "rig": rig, "place": place, "at": at, "eta_at": None, **kw}


def run(people, units=None, duty=None, area=(), answers=None):
    units = units if units is not None else [unit("E99"), unit("E98"), car()]
    return manning(units, people, duty or {}, set(area), answers or {}, 1000.0)


AVA = who("E99", ["E99", "E98"], home=H2)


# -- the person's table ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("house", [H1, H2], ids=["the rig's own firehouse", "their company's home"])
def test_on_duty_where_the_rig_or_the_company_is(house):
    got = run({"a": AVA}, duty={"a": house})
    assert got["E99"] == {"state": "manned", "by": ["a"]}
    assert got["E98"] == {"state": "could_be", "by": ["a"]}


@pytest.mark.parametrize("house", [H1, H3], ids=["the rig's own", "another"])
def test_on_duty_at_any_firehouse_mans_the_primary_unit_only(house):
    got = run({"a": AVA}, duty={"a": house})
    assert got["E99"] == {"state": "manned", "by": ["a"]}
    assert got["E98"] == {"state": "could_be", "by": ["a"]}                   # drives it, not theirs


def test_on_duty_at_no_firehouse_and_in_the_area_mans_the_primary_unit():
    got = run({"a": AVA}, duty={"a": None}, area=["a"])
    assert got["E99"] == {"state": "manned", "by": ["a"]}                     # named: it rests on their duty
    assert got["E98"] == {"state": "could_be", "by": ["a"]}                   # and no area number


def test_on_duty_at_no_firehouse_and_not_known_to_be_in_the_area():
    got = run({"a": AVA}, duty={"a": None})
    assert got["E99"] == got["E98"] == {"state": "could_be", "by": ["a"]}


def test_a_primary_unit_they_do_not_drive_is_not_manned_by_them():
    got = run({"a": who("E99", ["E98"])}, duty={"a": H1})
    assert "E99" not in got and got["E98"] == {"state": "could_be", "by": ["a"]}


@pytest.mark.parametrize("why", ["another rig picked", "not in the rig", "to the scene", "it has left", "out of service"])
def test_what_wins_over_a_driver_on_duty_and_near(why):
    units = [unit("E99", left=why == "it has left", oos=why == "out of service"), unit("E98")]
    ava = who("E99", ["E99", "E98"])
    if why == "not in the rig":
        ava["not_in"] = {"E99"}
    answers = {"another rig picked": answer(rig="E98"), "to the scene": answer(to="scene")}
    got = run({"a": ava}, units, duty={"a": None}, area=["a"], answers={"a": answers[why]} if why in answers else {})
    assert got.get("E99", {}).get("state") != "manned"


@pytest.mark.parametrize("house,crew", [(H1, 1), (None, 2)], ids=["the rig's own", "none on record"])
def test_the_crew_of_a_rig_manned_from_another_firehouse(house, crew):
    people = {"a": who("E99", ["E99"]), "x": who(), "y": who(), "z": who()}
    got = run(people, [unit("E99", house)], duty={"a": H2, "x": H1, "y": H2, "z": H2})
    assert got["E99"]["by"] == ["a"] and got["E99"]["crew"] == crew         # x at its house; else y and z, with a


def test_in_the_area_not_on_duty():
    got = run({"a": AVA}, area=["a"])
    assert got["E99"] == got["E98"] == {"state": "could_be", "area": 1}


@pytest.mark.parametrize("house", [H3, None])
def test_a_chief_on_duty_mans_their_car_wherever_they_are(house):
    got = run({"c": who("99X", ["99X", "E98"])}, duty={"c": house})
    assert got["99X"] == {"state": "manned", "by": ["c"]} and got["E98"]["state"] == "could_be"


CHIEF = who("99X", ["99X", "E98"])


def test_a_chief_only_in_the_area_mans_their_car():
    got = run({"c": CHIEF}, area=["c"])
    assert got["99X"] == {"state": "manned"}                          # no name, no number
    assert got["E98"] == {"state": "could_be", "area": 1}             # a rig: as before


def test_a_chief_on_duty_and_in_the_area_is_named_as_before():
    assert run({"c": CHIEF}, duty={"c": H3}, area=["c"])["99X"] == {"state": "manned", "by": ["c"]}


@pytest.mark.parametrize("answered", [answer(rig="99X"), answer(place=H2)], ids=["the car picked", "a firehouse, no rig"])
def test_a_chief_in_the_area_on_the_way_for_their_car_mans_it(answered):
    chief = who("99X", ["99X"], home=H2)
    assert run({"c": chief}, area=["c"], answers={"c": answered})["99X"] == {"state": "manned"}


def test_a_chief_an_answer_put_at_a_firehouse_still_mans_their_car():
    at = answer(place=H1, status="arrived")
    assert run({"c": CHIEF}, area=["c"], answers={"c": at})["99X"] == {"state": "manned"}


@pytest.mark.parametrize("why", ["not in the rig", "to the scene", "arrived at the scene", "in a rig", "another rig",
                                 "their tied rig left", "the car left", "the car out of service"])
def test_what_takes_a_chief_in_the_area_off_their_car(why):
    units = [unit("E98"), unit("R99", left=why == "their tied rig left"),
             car(left=why == "the car left", oos=why == "the car out of service")]
    chief = who("99X", ["99X", "E98"], tie="R99")
    if why == "not in the rig":
        chief["not_in"] = {"99X"}
    answers = {"to the scene": answer(to="scene"), "arrived at the scene": answer(to=None, status="arrived"),
               "in a rig": {"in_rig": "E98"}, "another rig": answer(rig="E98")}
    got = run({"c": chief}, units, area=["c"], answers={"c": answers[why]} if why in answers else {})
    assert got.get("99X", {}).get("state") != "manned"


def test_a_car_that_is_not_theirs_is_not_manned_from_the_area():
    got = run({"a": who("E99", ["E99", "99X"])}, area=["a"])
    assert got["99X"] == {"state": "could_be", "area": 1}


def test_the_cars_other_drivers_in_the_area_are_not_counted_on_it():
    got = run({"c": CHIEF, "a": who("E99", ["99X"])}, area=["a", "c"])
    assert got["99X"] == {"state": "manned"}


@pytest.mark.parametrize("why", ["to the scene", "in a rig", "their rig has left"])
def test_on_a_call_or_left_mans_nothing(why):
    units = [unit("E99", left=why == "their rig has left"), unit("E98"), unit("R99")]
    answers = {"to the scene": {"a": answer("scene")}, "in a rig": {"a": {"at": 0.0, "in_rig": "R99"}}}.get(why, {})
    got = run({"a": AVA}, units, duty={"a": H1}, area=["a"], answers=answers)
    assert got == {}


# -- an answer to an open call ---------------------------------------------------------------------------------------


def test_a_picked_rig_is_that_rig_only_and_coming():
    got = run({"a": AVA}, duty={"a": H3}, answers={"a": answer(rig="E98", place=H1, eta_at=None)})
    assert got == {"E98": {"state": "coming", "coming": [{"person": "a", "at": 100.0}]}}


@pytest.mark.parametrize("how", [dict(status="arrived"), dict(seen=True), "duty"])
def test_there_makes_it_manned(how):
    duty = {"a": H1} if how == "duty" else {}
    said = answer(rig="E98", place=H1, **({} if how == "duty" else how))
    assert run({"a": AVA}, duty=duty, answers={"a": said})["E98"] == {"state": "manned", "by": ["a"]}


def test_an_eta_that_has_passed_changes_nothing():
    got = run({"a": AVA}, answers={"a": answer(rig="E98", place=H1) | {"eta_at": 1.0}})
    assert got["E98"]["state"] == "coming" and got["E98"]["coming"][0]["eta_at"] == 1.0


@pytest.mark.parametrize("place", [H1, H2], ids=["the rig's own firehouse", "their company's home"])
def test_to_a_firehouse_with_no_rig_counts_for_nothing_on_the_way(place):
    assert run({"a": AVA}, answers={"a": answer(place=place)}) == {}           # no rig taken: nothing is "coming"


@pytest.mark.parametrize("how", [{"status": "arrived"}, {"seen": True}, "duty"],
                         ids=["said arrived", "their phone seen there", "on duty there"])
def test_there_with_no_rig_they_man_their_unit_as_anybody_present(how):
    said = answer(place=H1, **({} if how == "duty" else how))
    got = run({"a": AVA}, duty={"a": H1} if how == "duty" else {}, answers={"a": said})
    assert got["E99"] == {"state": "manned", "by": ["a"]}


@pytest.mark.parametrize("duty,area", [({}, ()), ({"a": H1}, ()), ({"a": H3}, ()), ({}, ("a",))],
                         ids=["nothing else known", "on duty at the rig", "on duty elsewhere", "in the area"])
def test_a_station_picked_on_the_way_changes_nothing(duty, area):
    said = answer(place=H2)
    assert run({"a": AVA}, duty=duty, area=area, answers={"a": said}) == \
        run({"a": AVA}, duty=duty, area=area, answers={"a": answer()})


@pytest.mark.parametrize("person,place", [(AVA, H3), (who("E99", ["E98"]), H1), (who(None, ["E99"]), H1)],
                         ids=["not kept there", "does not drive it", "no unit to count for"])
def test_to_a_firehouse_with_no_rig_and_nothing_to_count(person, place):
    assert run({"a": person}, answers={"a": answer(place=place)}) == {}


def test_to_the_scene_counts_for_nothing():
    assert run({"a": AVA}, answers={"a": answer("scene")}) == {}


def test_the_companys_rig_out_of_service_and_its_backup_kept_elsewhere():
    """The user's case: E99 is out, the spare E98 is kept at another firehouse, "to station" there with no rig."""
    units = [unit("E99", H1, oos=True), unit("E98", H2)]
    ava = who("E98", ["E99", "E98"], home=H1)                   # what she counts for is the backup now
    assert run({"a": ava}, units, answers={"a": answer(place=H2)}) == {}
    there = run({"a": ava}, units, answers={"a": answer(place=H2, status="arrived")})
    assert there == {"E98": {"state": "manned", "by": ["a"]}}


# -- the rules under the tables ---------------------------------------------------------------------------------------


def test_a_unit_they_do_not_drive_is_not_manned_by_them():
    got = run({"a": who("E99", ["E98"])}, duty={"a": H1})
    assert got == {"E98": {"state": "could_be", "by": ["a"]}}


def test_with_no_unit_to_count_for_the_only_rig_there_is_theirs():
    one = [unit("E99"), unit("E98", H2), unit("R99", oos=True)]
    got = run({"a": who(None, ["E99", "E98", "R99"])}, one, duty={"a": H1})
    assert got["E99"]["state"] == "manned" and got["E98"]["state"] == "could_be"
    two = [unit("E99"), unit("E98")]
    got = run({"a": who(None, ["E99", "E98"])}, two, duty={"a": H1})
    assert {m["state"] for m in got.values()} == {"could_be"}


def test_the_unit_they_count_for_makes_nobody_its_driver():
    assert run({"a": who("E99")}, duty={"a": H1}) == {}


def test_one_backup_for_two_companies_has_the_drivers_of_both():
    units = [unit("E99", oos=True), unit("E97", H2, oos=True), unit("E98", H3)]
    people = {"a": who("E98", ["E98"], home=H1), "b": who("E98", ["E98"], home=H2)}
    assert run(people, units, duty={"a": H1, "b": H2})["E98"] == {"state": "manned", "by": ["a", "b"]}


def test_manned_wins_and_names_only_those_who_man_it():
    people = {"a": AVA, "b": who("E98", ["E99", "E98"]), "d": who("E98", ["E99"])}
    got = run(people, duty={"a": H1, "b": H3}, answers={"d": answer(rig="E99", place=H1)})
    assert got["E99"]["state"] == "manned" and got["E99"]["by"] == ["a"] and "coming" not in got["E99"]


def test_coming_wins_over_could_be():
    got = run({"a": who("E98", ["E99"]), "b": who("E98", ["E99"])}, duty={"a": H3}, answers={"b": answer(rig="E99", place=H1)})
    assert got["E99"]["state"] == "coming" and "by" not in got["E99"]


def test_an_officers_pick_is_crew_coming_never_a_driver():
    officer = who("E99", [])
    said = {"o": answer(rig="E98", place=H1)}
    assert run({"o": officer}, duty={"o": H3}, answers=said) == {"E98": {"state": "crew_coming", "crew_coming": 1}}
    beside = run({"o": officer, "a": who("E98", ["E98"])}, duty={"a": H1}, answers=said)["E98"]
    assert beside == {"state": "manned", "by": ["a"], "crew_coming": 1}
    there = {"o": answer(rig="E98", place=H1, status="arrived")}
    assert run({"o": officer}, answers=there) == {}


def test_crew_is_the_others_on_duty_where_the_named_are_and_a_car_has_none():
    duty = {"a": H1, "x": H1, "y": H1, "z": H2, "c": H1}
    people = {"a": who("E99", ["E99"]), "c": who("99X", ["99X"]), "x": who(), "y": who(), "z": who()}
    got = run(people, duty=duty)
    assert got["E99"]["crew"] == 3 and "crew" not in got["99X"]


@pytest.mark.parametrize("kw", [dict(left=True), dict(oos=True)])
def test_a_rig_that_has_left_or_is_out_of_service_shows_its_status_only(kw):
    assert run({"a": AVA}, [unit("E99", **kw)], duty={"a": H1}) == {}


def test_a_rig_somebody_is_in_has_left_with_them():
    got = run({"a": AVA, "b": who("E99", ["E99"])}, duty={"a": H1}, answers={"b": {"at": 0.0, "in_rig": "E99"}})
    assert "E99" not in got


def test_the_tied_rig_having_left_takes_them_too():
    """Their company's rig is in quarters; the one their phone is tied to has gone, and may have them."""
    got = run({"a": who("E99", ["E99", "E98"], tie="E98")}, units=[unit("E99"), unit("E98", left=True)],
              duty={"a": H1})
    assert got == {}


def test_their_companys_home_is_not_where_another_rig_is_kept():
    pick = {"a": answer(rig="E98")}
    got = run({"a": AVA}, duty={"a": H2}, answers=pick)          # on duty at home; E98, picked, is kept at H1
    assert got["E98"]["state"] == "coming"
    assert run({"a": AVA}, duty={"a": H2}, answers={"a": answer(rig="E99")})["E99"]["state"] == "manned"


def test_somebody_coming_is_not_in_the_area_or_could_be_as_well():
    got = run({"a": AVA}, area={"a"}, answers={"a": answer(rig="E99", place=H1)})
    assert got == {"E99": {"state": "coming", "coming": [{"person": "a", "at": 100.0}]}}


def test_crew_is_where_they_answered_for_before_where_they_are_on_duty():
    got = run({"a": AVA, "b": who(), "c": who(), "d": who()}, duty={"a": H2, "b": H1, "c": H2, "d": H2},
              answers={"a": answer(rig="E99", place=H1, status="arrived")})
    assert got["E99"]["state"] == "manned" and got["E99"]["crew"] == 1        # b, at H1; not c or d, at H2


def test_their_only_rig_there_having_left_they_count_for_none_elsewhere_nor_as_crew():
    units = [unit("E99", H1, left=True), unit("E98", H2)]
    got = run({"a": who(None, ["E99", "E98"]), "b": who("E98", ["E98"])}, units=units, duty={"a": H1, "b": H2})
    assert got == {"E98": {"state": "manned", "by": ["b"]}}
    assert run({"a": who(None, ["E99", "E98"])}, units=units, duty={"a": H1}) == {}


def test_arrived_that_says_neither_station_nor_firehouse_counts_for_nothing():
    assert run({"a": AVA}, duty={"a": H1}, answers={"a": answer(None, status="arrived")}) == {}


def test_to_the_station_then_arrived_stays_counted_there():
    assert run({"a": AVA}, answers={"a": answer(rig="E99", status="arrived")})["E99"]["state"] == "manned"


def test_somebody_an_answer_put_at_a_firehouse_is_not_in_the_area_too():
    got = run({"a": AVA}, area={"a"}, answers={"a": answer(rig="E99", place=H1, status="arrived")})
    assert got == {"E99": {"state": "manned", "by": ["a"]}}
    officer = {"a": who("E99", home=H2), "b": AVA}
    got = run(officer, area={"a"}, duty={"b": H1}, answers={"a": answer(rig="E99", place=H1, status="arrived")})
    assert "area" not in got["E99"]


def test_an_officer_who_arrived_at_another_house_is_crew_there():
    got = run({"a": who("E99", home=H2), "b": AVA, "c": who("E98", ["E98"])},
              units=[unit("E99"), unit("E98", H2)], duty={"a": H2, "b": H1, "c": H2},
              answers={"a": answer(rig="E99", place=H1, status="arrived")})
    assert got["E99"]["crew"] == 1 and "crew" not in got["E98"]


def test_not_in_a_unit_takes_them_off_it_and_gives_them_no_other():
    units = [unit("E99"), unit("E98")]
    said = {**who("E99", ["E99", "E98"]), "not_in": {"E99"}}
    assert run({"a": said}, units=units, duty={"a": H1}) == {"E98": {"state": "could_be", "by": ["a"]}}
    assert "E99" not in run({"a": said}, units=units, duty={"a": H1}, answers={"a": answer(rig="E99")})
    assert run({"a": {**who(None, ["E99", "E98"]), "not_in": {"E99"}}}, units=units,
               duty={"a": H1})["E98"]["state"] == "could_be"                   # not "the only rig listed there"
    left = [unit("E99", left=True), unit("E98")]
    assert run({"a": said}, units=left, duty={"a": H1}) == {}               # a rig that left still takes its people


def test_on_duty_having_arrived_at_a_third_house_still_mans_the_primary_unit():
    got = run({"a": who("E99", ["E99"], home=H2)}, units=[unit("E99", H3)], duty={"a": H2},
              answers={"a": answer(place=H1, status="arrived")})
    assert got["E99"] == {"state": "manned", "by": ["a"]}


# -- what the hub does with it -----------------------------------------------------------------------------------------


def built(tmp_path, on=True):
    from tests.test_rig_location import make
    cad, clock = make(tmp_path, tie=False)
    stop = threading.Event()
    stop.set()
    app = SimpleNamespace(mdb=MonitorDb(tmp_path / "hub.sqlite"), cad=cad, _stopping=stop)
    flags = {"responders": True, "manning": on}
    service = make_responders(SimpleNamespace(cloud_role="hub"), app, Switches(lambda: True, lambda: flags),
                              log=lambda m: None)
    return cad, service


def test_off_builds_nothing(tmp_path):
    cad, service = built(tmp_path, on=False)
    assert service.manning is None and getattr(cad, "manning", None) is None
    assert "manning" not in service.console()


def test_the_change_is_told_at_once_then_once_per_ten_seconds(tmp_path):
    cad, service = built(tmp_path)
    kept, told, now = service.manning, [], [1000.0]
    kept.responders.clock = lambda: now[0]
    kept.on_change = lambda: told.append(now[0])
    results = [({"1": {"state": "could_be"}}, {}), ({}, {}), ({"1": {"state": "manned"}}, {})]
    stamp = [0]
    kept._stamp = lambda: stamp[0]
    kept._work = lambda t: results[stamp[0]]
    for stamp[0], at in ((0, 1000.0), (1, 1001.5), (2, 1003.0)):
        now[0] = at
        kept.turn()
    assert told == [1000.0]
    now[0] = 1009.9
    kept.turn()
    assert told == [1000.0]
    now[0] = 1010.0
    kept.turn()
    assert told == [1000.0, 1010.0]


def test_the_feature_needs_responders(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text('[cloud]\nrole = "hub"\n\n[mobile]\nenabled = true\nfeatures = ["auth", "manning"]\n')
    with pytest.raises(ConfigError, match="responders"):
        load(path)


def test_only_the_wiring_reads_it():
    """It only informs: nothing that recommends, dispatches, automates or writes a status imports it or reads what it
    keeps (cad.manning, service.manning)."""
    import re
    from pathlib import Path

    import sizeup
    reads = re.compile(r"sizeup\.manning|from sizeup import [^\n]*\bmanning\b|\.manning\b|getattr\([^)\n]*[\"']manning[\"']")
    users = sorted(p.name for p in Path(sizeup.__file__).parent.rglob("*.py")
                   if p.name != "manning.py" and reads.search(p.read_text()))
    # (follow.py and rigs.py only tell it "Not in the rig")
    assert users == ["follow.py", "reads.py", "responding.py", "rigs.py", "server.py", "wire.py"]
