"""A notice about a street (a road closed, a water main, work in the road) on the open calls on that street
(sizeup/cad/notices.py, GitHub #1437): same street and town, a crossing for both its streets. Invented streets."""
from __future__ import annotations

import pytest

from sizeup.cad import streetnotices
from tests.test_dispatch_modes import AutoRig
from tests.test_notice_until import answers, by_hand, choose, county_close, hm, inc, later, put, say, tick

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


@pytest.mark.parametrize("joined", ["and", "&", "/"])
def test_a_block_written_between_with_any_joiner_is_its_own_street_alone(rig, joined):
    closure(rig, f"Sample Rd between Example Ave {joined} Model St" + PC)
    got = told(rig, call(rig, "40 Sample Rd" + PC))
    assert [x["place"] for x in got] == ["Sample Rd between Example Ave and Model St"]
    assert got[0]["title"].endswith(", Sample Rd between Example Ave and Model St")
    assert told(rig, call(rig, "7 Model St" + PC, "C2")) == []


@pytest.mark.parametrize("first, second", [(10, 1), (1, 10), (None, 2), (2, None)])
def test_two_for_one_spot_the_later_end_is_said(rig, first, second):
    made = {h: closure(rig, "Sample Rd" + PC, hours=h)[0] for h in (first, second)}
    keep = max((first, second), key=lambda h: 0 if h is None else h)         # a given time over none (_lines)
    assert [x["incident_id"] for x in told(rig, call(rig, "40 Sample Rd" + PC))] == [made[keep]]


def test_two_of_one_kind_at_the_calls_building_are_one_line(rig):
    closure(rig, "40 Sample Rd" + PC, hours=1)
    n, _ = closure(rig, "40 Sample Rd" + PC, hours=5)
    assert [(x["incident_id"], x["why"]) for x in told(rig, call(rig, "40 Sample Rd" + PC))] == [(n, "building")]


def test_an_unsure_map_points_town_is_not_taken():
    row = {"address": "40 Sample Rd", "address_raw": "40 SAMPLE RD", "geo_label": "40 Sample Road, Rye Brook"}
    assert streetnotices.town(dict(row, geo_alts='[{"town": "Port Chester"}]')) == ""


@pytest.mark.parametrize("where", ["Sample Rd & Example Ave", "Sample Rd", "40 Sample Rd"])
def test_the_look_ups_have_it_at_a_crossing_and_a_bare_street(rig, where):
    n, _ = closure(rig, "Sample Rd" + PC)
    assert [x["incident_id"] for x in rig.cad.notices.at_address(where + PC)] == [n]
    assert [x["incident_id"] for x in rig.cad.notices.at_place({"bldg_key": "", "address": where + PC})] == [n]


def test_a_house_numbers_closure_takes_no_cross_street(rig):
    n, _ = closure(rig, "40 Sample Rd" + PC)
    rig.cad.update(n, {"cross_street": "Example Ave", "operator": "Lt. Test"})
    assert [x["place"] for x in told(rig, call(rig, "44 Sample Rd" + PC))] == ["40 Sample Rd"]


@pytest.mark.parametrize("a, b", [("Route 1", "US 1"), ("US Route 1", "Rt 1"), ("Rte 1", "Route 1")])
def test_a_numbered_route_by_either_name(rig, a, b):
    n, _ = closure(rig, a + PC)
    assert [x["incident_id"] for x in told(rig, call(rig, "40 " + b + PC))] == [n]
    assert told(rig, call(rig, "40 Route 2" + PC, "C2")) == []


# -- "road reopened" ------------------------------------------------------------------------------------------------------

def county_road(rig, eid="N1", street="SAMPLE RD PORT_CHESTER", hours=3):
    n = put(rig, eid, street, typ="NOTIF/FIRE", comments=(f"ROAD CLOSED UNTIL {later(rig, hours)[1]}",))
    county_close(rig, eid)
    return n


def up(rig, n):
    tick(rig)
    return n in rig.cad.notices.up()


@pytest.mark.parametrize("words", ["ROAD REOPENED", "REOPENED", "ROAD RE-OPENED", "BACK OPEN", "ROAD BACK OPEN",
                                   "ROAD IS NOW OPEN", "SAMPLE RD IS NOW OPEN", "ROAD OPEN", "~ROAD OPEN."])
def test_the_county_says_the_road_is_open(rig, words):
    n = county_road(rig)
    put(rig, "N2", "SAMPLE RD PORT_CHESTER", typ="NOTIF/FIRE", comments=(words,))
    assert not up(rig, n) and rig.cad.store.incident(n)["status"] not in ("queued", "pending", "active")


def test_said_on_the_closure_itself(rig):
    n = put(rig, location="SAMPLE RD PORT_CHESTER", typ="NOTIF/FIRE", comments=(f"ROAD CLOSED UNTIL {later(rig, 3)[1]}",))
    assert up(rig, n)
    say(rig, "ROAD REOPENED")
    assert not up(rig, n)


@pytest.mark.parametrize("words", ["ROAD TO BE REOPENED AT 1800", "ROAD NOT REOPENED", "ROAD NOT OPEN", "IS THE ROAD OPEN?",
                                   "ROAD WILL BE OPEN BY 1800", "ROAD OPEN ONE LANE ONLY", "ONE LANE OF THE ROAD OPEN",
                                   "ROAD OPEN TO LOCAL TRAFFIC", "ALARM BACK ONLINE", "HYDRANT OPEN",
                                   "ROAD OPEN AT 1800", "ETA ROAD OPEN 1800", "ROAD REOPENED AT 1800", "ROAD REOPENED BY 1800",
                                   "EXPECT ROAD REOPENED", "ROAD REOPENED UNTIL 1800", "ALL OTHER ROADS OPEN",
                                   "ALL OTHER ROADS REOPENED", "IS THE ROAD REOPENED", "UNABLE TO GET ROAD REOPENED",
                                   "PD ASKING ROAD REOPENED", "KEEPING ONE ROAD OPEN", "ROAD OPEN WITH ALTERNATING TRAFFIC",
                                   "ROAD REOPENED, ALTERNATING TRAFFIC", "ROAD OPEN, LOCAL TRAFFIC ONLY",
                                   "ROAD REOPENED PARTIALLY", "ROAD REOPENED, DETOUR REMOVED AT MODEL ST",
                                   "ROAD CLOSED UNTIL 1800. EXAMPLE ST IS OPEN", "EXAMPLE ST OPEN", "STORE REOPENED"])
def test_words_that_do_not_open_it(rig, words):
    n = county_road(rig)
    put(rig, "N2", "SAMPLE RD PORT_CHESTER", typ="NOTIF/FIRE", comments=(words,))
    assert up(rig, n)


@pytest.mark.parametrize("where", ["SAMPLE RD RYE_BROOK", "EXAMPLE AVE PORT_CHESTER", "SAMPLE RD & EXAMPLE AVE PORT_CHESTER"])
def test_another_town_street_or_crossing_opens_nothing(rig, where):
    n = county_road(rig)
    put(rig, "N2", where, typ="NOTIF/FIRE", comments=("ROAD REOPENED",))
    assert up(rig, n)


def test_an_open_road_ends_no_other_kind(rig):
    n = put(rig, location="SAMPLE RD PORT_CHESTER", typ="NOTIF/FIRE", comments=(f"WATER MAIN BREAK UNTIL {later(rig, 3)[1]}",))
    say(rig, "ROAD OPEN")
    assert up(rig, n)
    m, _ = closure(rig, "Sample Rd" + PC, kind="UTILITY")
    put(rig, "N2", "SAMPLE RD PORT_CHESTER", typ="NOTIF/FIRE", comments=("ROAD REOPENED",))
    assert up(rig, m) and up(rig, n)


@pytest.mark.parametrize("words", ["SAMPLE RD CLOSED UNTIL {t}, MODEL ST OPEN AS DETOUR",
                                   "ROAD CLOSED UNTIL {t}. EXAMPLE ST IS OPEN", "ROAD CLOSED UNTIL {t}, ALL OTHER ROADS OPEN"])
def test_a_closure_naming_an_open_road_is_a_closure_with_its_time(rig, words):
    until, hhmm = later(rig, 3)
    n = put(rig, location="SAMPLE RD PORT_CHESTER", typ="NOTIF/FIRE", comments=(words.format(t=hhmm),))
    county_close(rig)
    assert up(rig, n) and rig.cad.store.incident(n)["until_at"] == until


@pytest.mark.parametrize("words", ["CLOSED AGAIN UNTIL {t}", "CLOSURE EXTENDED UNTIL {t}"])
def test_closed_again_after_a_reopening(rig, words):
    n = put(rig, location="SAMPLE RD PORT_CHESTER", typ="NOTIF/FIRE", comments=(f"ROAD CLOSED UNTIL {later(rig, 2)[1]}",))
    say(rig, "ROAD REOPENED")
    until, hhmm = later(rig, 4)
    say(rig, words.format(t=hhmm))
    assert up(rig, n) and rig.cad.store.incident(n)["until_at"] == until


BLOCK = "SAMPLE RD BETWEEN EXAMPLE AVE AND MODEL ST PORT_CHESTER"


@pytest.mark.parametrize("closed, opened, ends", [
    (BLOCK, "SAMPLE RD BETWEEN MODEL ST AND EXAMPLE AVE PORT_CHESTER", True),
    (BLOCK, "SAMPLE RD PORT_CHESTER", True),
    (BLOCK, "SAMPLE RD BETWEEN EXAMPLE AVE AND OTHER ST PORT_CHESTER", False),
    (BLOCK, "SAMPLE RD & EXAMPLE AVE PORT_CHESTER", False),
    ("SAMPLE RD PORT_CHESTER", BLOCK, False),
    ("SAMPLE RD PORT_CHESTER", "SAMPLE RD & EXAMPLE AVE PORT_CHESTER", False),
    ("SAMPLE RD & EXAMPLE AVE PORT_CHESTER", "EXAMPLE AVE & SAMPLE RD PORT_CHESTER", True)])
def test_only_the_same_block_or_the_whole_street_opens_it(rig, closed, opened, ends):
    n = county_road(rig, street=closed)
    put(rig, "N2", opened, typ="NOTIF/FIRE", comments=("ROAD REOPENED",))
    assert up(rig, n) is not ends


@pytest.mark.parametrize("closed, opened, ends", [
    ({}, {"cross_street": "Example Ave"}, False),
    ({"cross_street": "Example Ave & Model St"}, {"cross_street": "Model St & Example Ave"}, True),
    ({"cross_street": "Example Ave & Model St"}, {"cross_street": "Example Ave & Other St"}, False),
    ({"cross_street": "Example Ave & Model St"}, {}, True)])
def test_the_cross_streets_say_which_block_is_open(closed, opened, ends):
    row = {"address": "Sample Rd" + PC, "address_raw": "SAMPLE RD PORT_CHESTER"}
    assert streetnotices.opens(dict(row, **opened), dict(row, **closed)) is ends


@pytest.mark.parametrize("a, b, same", [("US 9", "NY 9", False), ("US Route 9", "NYS Route 9", False),
                                        ("Route 9", "US 9", True), ("Route 9", "NY 9", True), ("Rt 9", "SR 9", True),
                                        ("NY 9", "NYS 9", True)])
def test_a_us_road_is_not_the_state_road_of_that_number(rig, a, b, same):
    n, _ = closure(rig, a + PC)
    assert bool(told(rig, call(rig, "40 " + b + PC))) is same
