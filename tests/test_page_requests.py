"""A page joined to the county's event on what it asks departments for (#1444): "<town>, one engine; <town>, your tower
ladder" against the event's requirement codes and units, when its address was misread (sizeup/cad/pagerequests.py,
pagematch "asked").

Synthetic only: made-up departments, numbers, streets and words."""

from __future__ import annotations

import pytest

from sizeup.cad import pagerequests
from sizeup.cad import sources as src
from sizeup.dispatch import addresses, parse
from tests.test_incident_sources import T0, Rig
from tests.test_page_feed_score import feed_lines, paging_on, state_inc
from tests.test_street_only import feed_event, open_incidents

NUMBERS = {"901": "Sampleton", "902": "Specimen Falls", "903": "Modelville", "904": "Exampleridge",
           "239": "Port Chester"}
COUNTY = {"E9901": "Sampleton", "TL9902": "Specimen Falls", "E9903": "Modelville", "E9904": "Exampleridge"}
MAP = {"sampleton": ["Patternwood Ldg", "Modelton St"], "port chester": ["Sampleford Ave"]}
FEED_AT = "1 PATTERNWOOD LDG"
ASKED = "Sampletin, one engine. Modelville, one engine. Specimen Falls near ladder."
CODES = ("901_Eng", "902_Twl", "903_Eng")


def say(asked: str = ASKED, where: str = "One specimen landing", tail: str = "Caller reports a buzzing lamp") -> str:
    return f"Nine control, sample all response. {asked} {where}. {tail}."


@pytest.fixture(autouse=True)
def streets():
    old, unindexed = src.STREETS, src._UNINDEXED
    src.set_streets(MAP)
    yield
    src.STREETS, src._UNINDEXED = old, unindexed


def rig_of(tmp_path) -> Rig:
    rig = Rig(tmp_path)
    rig.cad.outside._county = (COUNTY, NUMBERS)
    rig.poll()                                                         # the feed's health known, as on a running hub
    return rig


def county(rig, units=CODES, eid="A1", location=FEED_AT, dt=4.0) -> int:
    return feed_event(rig, eid, location, units, typ="STRUCTURE FIRE", dt=dt)


def paged(rig, text=None, dt=0.0, pid="p1") -> int:
    rig.at(dt)
    return rig.page(pid, text or say())["id"]


def joined(rig, a: int) -> bool:
    return paging_on(rig) == a and any(" matched by: asked for " in x for x in feed_lines(rig, a))


def nested(rig, p):
    return (state_inc(rig, p).get("nested_in") or {}).get("into")


# -- what a page asks --------------------------------------------------------------------------------------------------


def read(text):
    asked, rest = pagerequests.read(text, pagerequests.Departments(NUMBERS.values()))
    return [(d[0], k) for d, k in asked], rest


def test_requests_are_read_as_speech_to_text_writes_them():
    assert read(say())[0] == [("sampleton", "engine"), ("modelville", "engine"), ("specimen falls", "ladder")]
    assert read("Modelville, your engine and tower ladder.")[0] == [("modelville", "engine"), ("modelville", "ladder")]
    assert read("Requesting a tanker from Sampleton, one rescue from Exampleridge")[0] == \
        [("sampleton", "tanker"), ("exampleridge", "rescue")]
    assert read("Specimen Falls Fire Department, a full department response.")[0] == [("specimen falls", "full")]


def test_a_rig_named_by_number_and_an_unknown_name_ask_nothing():
    assert read("Sampleton Engine 99 is out. Modelville rescue 9 responding.")[0] == []
    assert read("Somewhere Else, one engine. The engine is parked.")[0] == []


def test_the_county_list_in_pairs():
    pairs, depts = pagerequests.listed(["901_Eng", "902Fast", "9031", "DPT904A", "TL9902", "999_Eng", "UTIL-G"],
                                       NUMBERS, lambda c: COUNTY.get(c, ""))
    assert pairs == {("sampleton", "engine"), ("specimen falls", "fast"), ("modelville", "chief"),
                     ("specimen falls", "ladder")}
    assert depts == {"sampleton", "specimen falls", "modelville", "exampleridge"}


# -- the opening words and the landing ---------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "Nine control, sample all response. Modelville, one engine.",
    "Sixty kontrole, Exampleridge full response. Person on a porch.",
    "60 Control, Sampleton full response.",
])
def test_the_opening_is_never_the_location(text):
    assert parse(text).location == ""


def test_the_place_after_the_opening_is_still_read():
    assert parse("Nine control, sample all response. Person at the Example Plaza.").location.endswith("example plaza")


def test_a_house_number_said_as_a_word_before_a_landing():
    assert parse(say()).location == "1 specimen landing"
    assert addresses("One specimen landing, one specimen landing") == ["1 specimen landing"]
    assert parse("47 Sample Cove Landing").location == "47 sample cove landing"


@pytest.mark.parametrize("text", [
    "Aircraft emergency, one engine making an emergency landing",
    "2 aircraft landing gear problem",
    "3 minutes, the helicopter landing zone",
])
def test_an_aircraft_landing_is_no_street(text):
    assert "landing" not in parse(text).location and addresses(text) == []


def test_a_landing_is_a_street_type():
    assert src.same_place("1 Specimen Landing", "1 SPECIMEN LDG")
    assert src.place_key("1 Specimen Landing Rd")[3] == "rd"           # a Road that has "Landing" in its name


# -- the join ----------------------------------------------------------------------------------------------------------


def test_the_feed_first_the_page_joins_on_what_it_asks(tmp_path):
    rig = rig_of(tmp_path)
    a = county(rig)
    assert paged(rig) == a and joined(rig, a)
    assert [i["id"] for i in open_incidents(rig)] == [a]


def test_the_page_first_its_card_joins_when_the_feed_arrives(tmp_path):
    rig = rig_of(tmp_path)
    p = paged(rig)
    rig.at(94)
    a = county(rig)
    assert p != a and joined(rig, a)
    assert rig.cad.store.incident(p)["status"] == "dismissed"


def test_units_listed_later_are_looked_at_again(tmp_path):
    rig = rig_of(tmp_path)
    a = county(rig, units=("901_Eng",))
    p = paged(rig, dt=10)
    assert p != a                                                      # one of three: its own card
    rig.at(60)
    county(rig, units=CODES)
    assert joined(rig, a) and rig.cad.store.incident(p)["status"] == "dismissed"


def test_apparatus_answers_a_request(tmp_path):
    rig = rig_of(tmp_path)
    a = county(rig, units=("E9901", "E9903", "TL9902"))
    assert paged(rig) == a and joined(rig, a)


# -- what stays apart --------------------------------------------------------------------------------------------------


def test_two_county_calls_at_once_are_a_persons(tmp_path):
    rig = rig_of(tmp_path)
    a = county(rig)
    b = county(rig, units=("904_Eng",), eid="B2", location="30 SAMPLEFORD AVE", dt=8)
    assert paged(rig, dt=10) not in (a, b) and paging_on(rig) not in (a, b)


@pytest.mark.parametrize("dt", [150, 240])
def test_the_same_departments_asked_minutes_later_may_be_the_next_call(tmp_path, dt):
    rig = rig_of(tmp_path)
    a = county(rig)
    p = paged(rig, dt=dt)
    assert p != a and nested(rig, p) is None and state_inc(rig, p)["merge_offer"]["into"] == a


@pytest.mark.parametrize("where", ["47 Modelton Street", "7 Patternwood Landing", "Modelton Street and Sampleford Avenue"])
def test_another_address_clearly_said_is_another_call(tmp_path, where):
    rig = rig_of(tmp_path)
    a = county(rig)
    p = paged(rig, say(where=where), dt=10)
    assert p != a and nested(rig, p) is None and not state_inc(rig, p).get("merge_offer")


def test_a_department_asked_but_not_listed_never_joins(tmp_path):
    rig = rig_of(tmp_path)
    a = county(rig)
    p = paged(rig, say(ASKED + " Exampleridge, one engine."), dt=10)
    assert p != a and nested(rig, p) == a                              # "Same call?": a person says


def test_one_engine_asked_is_only_a_same_call_row(tmp_path):
    rig = rig_of(tmp_path)
    a = county(rig, units=("DPT239", "903_Eng"))
    p = paged(rig, say("Modelville, one engine."), dt=10)
    assert p != a and nested(rig, p) == a and paging_on(rig) == p


@pytest.mark.parametrize("tail", ["A man in cardiac arrest", "This is a second alarm"])
def test_words_of_another_call_stay_apart(tmp_path, tail):
    rig = rig_of(tmp_path)
    a = county(rig)
    p = paged(rig, say(tail=tail), dt=10)
    assert p != a and nested(rig, p) is None and not state_inc(rig, p).get("merge_offer")


def test_a_persons_separate_stands(tmp_path):
    rig = rig_of(tmp_path)
    a = county(rig, units=("903_Eng",))
    p = paged(rig, say("Modelville, one engine."), dt=10)
    assert nested(rig, p) == a
    rig.cad.sources.separate_page(p)
    rig.at(60)
    county(rig, units=CODES)
    assert paging_on(rig) == p and rig.cad.store.incident(p)["status"] == "queued"


def test_a_card_a_person_accepted_is_left_as_it_is(tmp_path):
    rig = rig_of(tmp_path)
    p = paged(rig)
    rig.cad.accept(p, {"type": "STRU", "operator": "Sample"})
    rig.at(94)
    county(rig)
    assert paging_on(rig) == p and rig.cad.store.incident(p)["status"] != "dismissed"
