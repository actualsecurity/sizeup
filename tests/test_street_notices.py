"""A notice about a street (a road closed, a water main, work in the road) on the open calls on that street
(sizeup/cad/notices.py, GitHub #1437): same street and town, a crossing for both its streets. Invented streets."""
from __future__ import annotations

import pytest

from sizeup.cad import streetnotices
from tests.test_dispatch_modes import AutoRig
from tests.test_notice_until import answers, by_hand, choose, county_close, hm, inc, later, put, tick

pytestmark = pytest.mark.hand_dispatch_gate
PC, RB = ", Port Chester", ", Rye Brook"


@pytest.fixture
def rig(tmp_path):
    return AutoRig(tmp_path)


def call(rig, address, eid="C1"):
    return put(rig, eid, address, typ="ALARM/COMM")


def told(rig, iid):
    return inc(rig, iid).get("place_notices", [])


def closure(rig, address, mode="pcfd", kind="ROAD", **kw):
    return by_hand(rig, mode, kind=kind, address=address, **kw)


@pytest.mark.parametrize("mode", ["60control", "pcfd"])
def test_a_road_closed_is_on_each_open_call_on_that_street(rig, mode):
    n, until = closure(rig, "Sample Rd" + PC, mode)
    there = call(rig, "40 Sample Rd" + PC)
    assert told(rig, there) == [{"incident_id": n, "title": f"Road closure until {hm(rig, until)}, Sample Rd",
                                 "until_at": until, "open_ended": False, "why": "street", "place": "Sample Rd"}]
    assert rig.cad.full(there)["place_notices"] == told(rig, there)
    rig.clock.t = until
    tick(rig)
    assert told(rig, there) == []


@pytest.mark.parametrize("address", ["40 Sample Rd" + RB, "40 Sample St" + PC, "40 Other Rd" + PC, "@ Sample School" + PC,
                                     "40 N Sample Rd Ext" + PC])
def test_another_town_or_street_never(rig, address):
    closure(rig, "N Sample Rd" + PC)
    assert told(rig, call(rig, address)) == []


def test_a_crossing_counts_for_both_its_streets(rig):
    n, until = closure(rig, "Sample Rd & Example Ave" + PC)
    a, b = call(rig, "40 Sample Rd" + PC), call(rig, "7 Example Ave" + PC, "C2")
    for iid in (a, b):
        assert [(x["incident_id"], x["place"]) for x in told(rig, iid)] == [(n, "Sample Rd at Example Ave")]
    assert told(rig, a)[0]["title"] == f"Road closure until {hm(rig, until)}, Sample Rd at Example Ave"


def test_a_call_at_a_crossing_is_on_both(rig):
    n, _ = closure(rig, "Example Ave" + PC)
    assert [x["incident_id"] for x in told(rig, call(rig, "Sample Rd & Example Ave" + PC))] == [n]


def test_the_cross_streets_say_which_block(rig):
    n, _ = closure(rig, "Sample Rd" + PC)
    rig.cad.update(n, {"cross_street": "Example Ave & Model St", "operator": "Lt. Test"})
    got = told(rig, call(rig, "40 Sample Rd" + PC))
    assert got[0]["place"] == "Sample Rd between Example Ave and Model St"


def test_a_block_written_between_is_that_street_alone(rig):
    n, _ = closure(rig, "Sample Rd between Example Ave and Model St" + PC)
    got = told(rig, call(rig, "40 Sample Rd" + PC))
    assert [(x["incident_id"], x["place"]) for x in got] == [(n, "Sample Rd between Example Ave and Model St")]
    assert told(rig, call(rig, "7 Example Ave" + PC, "C2")) == []


def test_two_closures_on_one_street_are_two_lines(rig):
    a, _ = closure(rig, "Sample Rd & Example Ave" + PC)
    b, _ = closure(rig, "Sample Rd & Model St" + PC)
    assert [x["incident_id"] for x in told(rig, call(rig, "40 Sample Rd" + PC))] == [a, b]


def test_at_the_same_building_it_says_building(rig):
    n, until = closure(rig, "40 Sample Rd" + PC)
    got = told(rig, call(rig, "40 Sample Rd" + PC))
    assert [(x["incident_id"], x["why"], "place" in x) for x in got] == [(n, "building", False)]
    next_door = told(rig, call(rig, "44 Sample Rd" + PC, "C2"))
    assert [(x["why"], x["place"]) for x in next_door] == [("street", "40 Sample Rd")]


def test_an_alarm_notice_is_about_its_building_alone(rig):
    closure(rig, "40 Sample Rd" + PC, kind="ALARM-OFF")
    assert told(rig, call(rig, "44 Sample Rd" + PC)) == []


def test_settings_say_which_kinds_are_about_the_street(rig):
    for kind in ("ROAD", "WATER-MAIN", "UTILITY"):
        assert rig.cad.lists.notice_choice(f"kind:{kind}")["about"] == "street", kind
    n, _ = closure(rig, "Sample Rd" + PC)
    c = call(rig, "40 Sample Rd" + PC)
    choose(rig, "kind:ROAD", about="building")
    assert told(rig, c) == []
    choose(rig, "kind:ROAD", about="street")
    assert [x["incident_id"] for x in told(rig, c)] == [n]


def test_the_countys_closure_from_its_comment(rig):
    until, words = later(rig, 3)
    n = put(rig, location="SAMPLE RD PORT_CHESTER", typ="NOTIF/FIRE", comments=(f"ROAD CLOSED UNTIL {words}",))
    county_close(rig)
    c = call(rig, "40 SAMPLE RD PORT_CHESTER")
    assert [(x["incident_id"], x["why"]) for x in told(rig, c)] == [(n, "street")]
    assert [x["incident_id"] for x in rig.cad.notices.at_address("40 Sample Rd" + PC)] == [n]


def test_the_app_is_told_why_and_where(rig):
    n, _ = closure(rig, "Sample Rd" + PC)
    c = call(rig, "40 Sample Rd" + PC)
    for x in answers(rig, c)[c]:
        if x:
            assert [(p["incident_id"], p["why"], p["place"]) for p in x["place_notices"]] == [(str(n), "street", "Sample Rd")]


def test_a_town_the_stored_address_only_shows_is_not_taken():
    """A jurisdiction's or a street list's guess (sources.normal_location) is not where the call is known to be."""
    row = {"address": "40 Sample Rd, Port Chester", "address_raw": "40 SAMPLE RD"}
    assert streetnotices.town(row) == ""
    assert streetnotices.town(dict(row, lat=1.0, geo_label="40 Sample Road, Rye Brook")) == streetnotices.town(
        {"address": "40 Sample Rd" + RB})
