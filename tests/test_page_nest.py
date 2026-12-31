"""One card per call: a page that may be the county call's second copy shows inside that call's card ("Same call?":
Merge or Separate) instead of as a card of its own (sizeup/cad/pagenest.py, Sources._nest_target), and the shapes a
misread address takes that are the same place for certain now join (pagematch.exact_street).

The scenario: the county feed made the incident first, an alarm at a business; a minute or so later 60 Control's page,
read by speech-to-text, said the address wrong. Before: a full card of its own to find and dismiss. Now, when nothing
proves the place and nothing says another call: nested. Clearly another call (another number AND street, another town,
mutual aid, a second alarm, two open county calls it could be): its own card as ever.

Synthetic only: made-up streets, businesses, numbers and times."""

from __future__ import annotations

import json
import random

import pytest

from sizeup.cad import automode
from sizeup.cad import pagenest
from sizeup.cad import sources as src
from sizeup.cad.api import CadApi, needs
from sizeup.cad.service import Cad, Settings
from sizeup.cad.store import CadError
from sizeup.cloud.access import Identity
from tests.test_incident_sources import T0, Rig
from tests.test_page_feed_score import feed_lines, paging_on, state_inc
from tests.test_street_only import feed_event, open_incidents

FEED_AT = "47 SAMPLEFORD AVE : @EXAMPLE BISTRO"
MAP = {"port chester": ["Sampleford Ave", "Modelton St", "Specimen Pl", "Patternwood Ave", "Westford Ave", "Ellerby Dr N",
                        "Dover Ct W"],
       "rye brook": ["Exampleridge Rd", "Sampleford Ave"]}


def say(where: str, tail: str = "commercial alarm") -> str:
    return f"Port Chester Fire Department, full response, {where}, {tail}. Time out 1431."


@pytest.fixture(autouse=True)
def streets():
    old, unindexed = src.STREETS, src._UNINDEXED
    src.set_streets(MAP)
    yield src.set_streets
    src.STREETS, src._UNINDEXED = old, unindexed


@pytest.fixture(autouse=True)
def asking(monkeypatch):
    """PCFD dispatching: a page not proven to be a county call asks. In 60 Control dispatching a page at its place is
    that call's (#1665, tests/test_page_later.py)."""
    monkeypatch.setattr(automode, "DEFAULT", "pcfd")


def scene(tmp_path, where: str, tail: str = "commercial alarm", feed=FEED_AT, typ="ALARM/COMM", dt=70, units=("PCFD",)):
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", feed, units, typ=typ)
    rig.at(dt)
    p = rig.page("p1", say(where, tail))["id"]
    return rig, a, p


def nested(rig, p):
    return state_inc(rig, p).get("nested_in")


# -- the pieces ------------------------------------------------------------------------------------------------------


def test_exact_street_ignores_a_direction_at_the_other_end_and_a_name_split_or_joined():
    k = src.place_key
    ex = lambda a, b: pagematch_exact(k(a), k(b))
    assert ex("30 Ellerby Dr N", "30 N ELLERBY DR") and ex("30 N Ellerby Dr", "30 ELLERBY DR N")
    assert ex("12 Park View Rd", "12 PARKVIEW RD") and ex("12 View Park Rd", "12 PARKVIEW RD")
    assert not ex("30 Ellerby Dr S", "30 N ELLERBY DR")                  # another direction
    assert not ex("30 Ellerby Dr", "30 N ELLERBY DR")                    # a direction missing: unsure
    assert not ex("30 Ellerby Rd", "30 N ELLERBY DR")                    # another suffix
    assert not ex("30 Ellerby", "30 ELLERBY DR")                         # no suffix said


def pagematch_exact(a, b):
    from sizeup.cad import pagematch
    return pagematch.exact_street(a[2:], b[2:])


def test_second_alarm_words():
    assert pagenest.second_alarm("responding to a second alarm") and pagenest.second_alarm("2nd alarm, 47 Sample")
    assert pagenest.second_alarm("alarm two") and not pagenest.second_alarm("commercial alarm") and not pagenest.second_alarm("")


def test_the_street_only_on_the_county_street_still_joins(tmp_path):
    rig, a, p = scene(tmp_path, "Sampleford Avenue between Modelton Street and Specimen Place")
    assert p == a                                                      # #365, unchanged


# -- shapes that now join (the place is proven) ------------------------------------------------------------------------


@pytest.mark.parametrize("feed, said", [
    ("30 N ELLERBY DR", "30 Ellerby Drive North"),                       # a direction moved to the other end
    ("30 ELLERBY DR N", "30 North Ellerby Drive"),
    ("12 PARKVIEW RD", "12 Park View Road"),                           # the name split by speech-to-text
])
def test_a_direction_moved_or_a_name_split_joins_on_the_number(tmp_path, feed, said):
    rig, a, p = scene(tmp_path, said, feed=feed)
    assert p == a and paging_on(rig) == a and len(open_incidents(rig)) == 1


STORAGE = "473 SAMPLEFORD AVE : @EXAMPLE STORAGE"
# 60 Control says the address twice; speech-to-text garbled the first ("47, 473" run together, the street's name split)
TWICE = ("47473 Sample Ford Avenue between So Modelton Drive and Speck Street, commercial alarm, "
         "473 Sampleford Avenue between Modelton Street and Specimen Place")


def test_every_address_a_page_says():
    from sizeup.dispatch import addresses
    assert addresses(say(TWICE)) == ["47473 sample ford avenue", "473 sampleford avenue"]
    assert addresses(say("473, 473 Sampleford Avenue")) == ["473 sampleford avenue"]
    assert addresses("Engine 60, respond to a commercial alarm. Time out 1431.") == []


def test_a_page_whose_first_reading_is_garbled_joins_on_its_second(tmp_path):
    rig, a, p = scene(tmp_path, TWICE, feed=STORAGE, dt=5)
    assert p == a and paging_on(rig) == a and len(open_incidents(rig)) == 1
    assert state_inc(rig, a)["address"].startswith("473 Sampleford Ave")


def test_a_page_that_came_first_joins_the_county_call_on_its_second_reading(tmp_path):
    rig = Rig(tmp_path)
    rig.page("p1", say(TWICE))
    rig.at(40)
    a = feed_event(rig, "A1", STORAGE, ("PCFD",), typ="ALARM/COMM", dt=30)
    assert paging_on(rig) == a and [i["id"] for i in open_incidents(rig)] == [a]


def test_the_page_read_again_joins_on_its_second_reading(tmp_path):
    rig, a, p = scene(tmp_path, "47473 Sample Ford Avenue", feed=STORAGE, dt=5)
    assert p != a                                                      # one reading, garbled: its own card
    rig.at(20)
    rig.page("p1", say(TWICE))
    assert paging_on(rig) == a and len(open_incidents(rig)) == 1


@pytest.mark.parametrize("feed, said, tail", [
    (STORAGE, "475 Sampleford Avenue, commercial alarm, 475 Sampleford Avenue", "commercial alarm"),   # the house next door
    (STORAGE, "47473 Sampleford Avenue", "commercial alarm"),            # one reading only: not proven
    (STORAGE, "475 Sampleford Avenue, commercial alarm, 477 Sampleford Avenue", "commercial alarm"),   # neither is the call's
    (STORAGE, "12 Modelton Street, commercial alarm, 473 Sampleford Avenue", "commercial alarm"),      # two places, not one read twice
    (STORAGE, TWICE.replace("commercial alarm", "motor vehicle accident"), "motor vehicle accident"),   # another kind of call
])
def test_a_page_for_another_house_keeps_its_own_card(tmp_path, feed, said, tail):
    rig, a, p = scene(tmp_path, said, tail=tail, feed=feed, dt=5)
    assert p != a and nested(rig, p) is None and len(open_incidents(rig)) == 2


def test_two_county_calls_the_readings_name_leave_the_page_as_read(tmp_path):
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", STORAGE, ("PCFD",), typ="ALARM/COMM")
    b = feed_event(rig, "A2", "47473 SAMPLEFORD AVE", ("PCFD",), typ="ALARM/COMM", dt=5)
    rig.at(20)
    assert rig.page("p1", say("47473 Sampleford Avenue, commercial alarm, 473 Sampleford Avenue"))["id"] == b != a


def test_a_second_reading_never_puts_a_page_on_a_call_that_has_one(tmp_path):
    rig, a, p = scene(tmp_path, "473 Sampleford Avenue", feed=STORAGE, dt=5)
    assert p == a
    rig.at(400)
    q = rig.page("p2", say(TWICE), fresh=True)["id"]
    assert q != a


def test_the_same_number_and_street_joins_whatever_the_heard_type(tmp_path):
    rig, a, p = scene(tmp_path, "47 Sampleford Avenue", tail="carbon monoxide alarm")
    assert p == a and len(open_incidents(rig)) == 1


# -- shapes that nest -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("where", [
    "47 Dummerford Avenue",                                            # the right number, a street nobody has
    "4747 Dummerford Avenue",                                          # the number twice, the street garbled
    "Dummerford Avenue and Sampleford Avenue",                         # an intersection with the call's street
])
def test_a_page_tied_to_the_call_and_nothing_against_it_is_nested_in_the_county_call(tmp_path, where):
    rig, a, p = scene(tmp_path, where)
    assert p != a
    assert state_inc(rig, p)["status"] == "queued"                   # the record is kept: its card, its audio
    n = nested(rig, p)
    assert n and n["into"] == a and n["ref"]
    assert "merge_offer" in state_inc(rig, p)


def test_a_page_that_came_first_is_nested_when_the_county_event_arrives(tmp_path):
    rig = Rig(tmp_path)
    rig.at(0)
    p = rig.page("p1", say("47 Dummerford Avenue"))["id"]
    assert nested(rig, p) is None                                    # no county call yet: its own card
    rig.at(40)
    a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM", dt=30)
    assert p != a and nested(rig, p)["into"] == a                     # within ARRIVE_S of its card


# -- clearly another call: its own full card, as before ------------------------------------------------------------------


@pytest.mark.parametrize("where, tail", [
    ("88 Dummerford Avenue", "commercial alarm"),                    # another number AND another street
    ("49 Sampleford Avenue", "commercial alarm"),                    # the house next door
    ("47 Modelton Street", "commercial alarm"),                      # a street of ours, said exactly, not the county's
    ("47 Dummerford Avenue in Rye Brook", "commercial alarm"),       # another town
    ("47 Dummerford Avenue", "second alarm"),                        # a second alarm named
    ("47 Dummerford Avenue", "mutual aid to the City of Sample"),    # mutual aid
])
def test_clearly_another_call_keeps_its_own_full_card(tmp_path, where, tail):
    rig, a, p = scene(tmp_path, where, tail, feed="47 SAMPLEFORD AVE PORT_CHESTER : @EXAMPLE BISTRO")
    assert p != a and nested(rig, p) is None and state_inc(rig, p)["status"] == "queued"
    assert len(open_incidents(rig)) == 2


def test_two_open_county_calls_it_could_be_make_its_own_card(tmp_path):
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM")
    b = feed_event(rig, "A2", "47 PATTERNWOOD AVE", ("PCFD",), typ="ALARM/RESD", dt=30)
    rig.at(100)
    p = rig.page("p1", say("47 Dummerford Avenue"))["id"]
    assert p not in (a, b) and nested(rig, p) is None


def test_a_second_county_call_takes_a_nested_page_out_again(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    assert nested(rig, p)["into"] == a
    feed_event(rig, "A2", "47 PATTERNWOOD AVE", ("PCFD",), typ="ALARM/RESD", dt=75)
    assert nested(rig, p) is None                                    # two it could be now: a person picks, a full card


def test_a_call_dispatched_long_before_or_a_call_with_a_page_already_is_not_nested_in(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue", dt=7 * 60)      # 7 min after the dispatch: another call
    assert p != a and nested(rig, p) is None
    rig2 = Rig(tmp_path / "x") if (tmp_path / "x").mkdir() is None else None
    a2 = feed_event(rig2, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM")
    rig2.at(60)
    assert rig2.page("p1", say("47 Sampleford Avenue"))["id"] == a2          # joined: a page is on it
    rig2.at(120)
    q = rig2.page("p2", say("47 Dummerford Avenue"), fresh=True)["id"]
    assert q != a2 and nested(rig2, q) is None


# -- Merge, Separate, the call closing --------------------------------------------------------------------------------


def test_merge_from_the_nested_row_is_the_existing_merge(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rig.cad.merge(p, {"into": a, "operator": "Lt. Test"})
    assert rig.cad.store.incident(p)["status"] == "dismissed" and paging_on(rig) == a
    assert nested(rig, p) is None and state_inc(rig, p)["merged_into"]["into"] == a


def test_separate_is_its_own_card_and_remembered_across_a_reload_and_a_second_call(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    out = rig.cad.sources.separate_page(p, "Lt. Test")
    assert out["status"] == "queued" and nested(rig, p) is None
    assert any(x.startswith("Kept as its own call") for x in feed_lines(rig, p))
    assert state_inc(rig, p)["merge_offer"]["into"] == a             # its "Merge into" stays
    assert rig.cad.store.one("SELECT separate_at FROM page_merges WHERE card_id = ?", (p,))["separate_at"] is not None
    again = Cad(Settings(db=str(tmp_path / "cad.sqlite")), log=lambda m: None, clock=rig.clock)   # a restart
    again.sources.on_event({"event": {"source": "county", "event_id": "A9", "type": "ALARM/RESD", "location": "9 PATTERNWOOD AVE",
                                      "units": ["PCFD"], "times": {"dispatched": T0 + 80}, "unit_times": {}, "comments": [],
                                      "closed": False, "extra": {}, "aliases": []}, "rank": 1, "label": "County",
                            "first_seen": T0 + 80})
    again.sources._nest_late(rig.cad.store.one("SELECT id FROM incidents WHERE source = 'CAD feed' ORDER BY id DESC")["id"])
    assert "nested_in" not in next(i for i in again.state()["incidents"] if i["id"] == p)
    with pytest.raises(CadError):
        again.sources.separate_page(a, "Lt. Test")                   # not a page's card


def test_separate_is_refused_for_a_card_never_nested(tmp_path):
    rig, a, p = scene(tmp_path, "88 Dummerford Avenue")             # clearly another call: never nested
    with pytest.raises(CadError, match="never shown inside"):
        rig.cad.sources.separate_page(p, "Lt. Test")


def test_the_call_closing_pops_the_page_out_as_its_own_card(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    assert nested(rig, p)["into"] == a
    rig.feed.put("A1", type="ALARM/COMM", location=FEED_AT, units=("PCFD",),
                 times={"dispatched": T0, "in_service": T0 + 200})
    rig.at(200)
    rig.poll()
    st = state_inc(rig, p)
    assert st["status"] == "queued" and "nested_in" not in st        # its own card again, undecided


def test_the_separate_route_is_for_dispatchers_and_audited(tmp_path):
    from tests.test_roles import JORDAN, VAL, people
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    api = CadApi(rig.cad)
    people(rig.cad)
    assert needs(f"/api/cad/incident/{p}/separate") == "dispatch"

    def post(email):
        code, raw, _ = api.post(f"/api/cad/incident/{p}/separate", json.dumps({}).encode(), Identity(email=email))
        return code, json.loads(raw)
    assert post(VAL)[0] == 403 and nested(rig, p)["into"] == a
    code, out = post(JORDAN)
    assert code == 200 and nested(rig, p) is None
    assert any(r["summary"].startswith("Kept a 60 Control page as its own call") for r in rig.cad.activity.rows(email=JORDAN))


# -- the review's findings ----------------------------------------------------------------------------------------------


def test_another_kind_of_call_is_never_nested(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue", tail="motor vehicle accident with entrapment")
    assert p != a and nested(rig, p) is None


def test_a_second_page_is_not_nested_in_a_call_that_has_one(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rig.at(100)
    q = rig.page("p2", say("Elmwood Lane"), fresh=True)["id"]
    assert nested(rig, p)["into"] == a and q not in (a, p) and nested(rig, q) is None


def test_a_card_already_in_the_queue_is_not_taken_out_by_a_later_county_call(tmp_path):
    rig = Rig(tmp_path)
    rig.at(0)
    p = rig.page("p1", say("47 Dummerford Avenue"))["id"]
    rig.at(200)
    feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM", dt=190)
    assert nested(rig, p) is None


def test_a_county_correction_takes_a_nested_page_out(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    assert nested(rig, p)["into"] == a
    rig.feed.put("A1", type="ALARM/COMM", location="88 MODELTON ST", units=("PCFD",), times={"dispatched": T0})
    rig.poll()
    assert nested(rig, p) is None


def test_separate_holds_when_the_page_is_read_again(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rig.cad.sources.separate_page(p, "Lt. Test")
    rig.at(90)
    rig.page("p1", say("47 Dummerford Avenue"))
    assert nested(rig, p) is None


# -- the second review's findings ------------------------------------------------------------------------------------------


def test_the_call_getting_a_page_of_its_own_pops_the_nested_one_out(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    assert nested(rig, p)["into"] == a
    rig.at(100)
    assert rig.page("p2", say("47 Sampleford Avenue"), fresh=True)["id"] == a    # another page, proven: joined
    assert nested(rig, p) is None and state_inc(rig, p)["status"] == "queued"


def places(rig, *names_at):
    rig.cad.local_places = lambda: [{"key": f"cp:{i}", "address": addr, "muni": "port chester", "name": n, "label": n,
                                     "aliases": []} for i, (n, addr) in enumerate(names_at)]


@pytest.mark.parametrize("where", [
    "Dummerford Avenue, Specimen Diner",                # another business, the street garbled
    "the Specimen Diner",                               # ... and no address at all
])
def test_a_page_naming_another_known_business_is_not_nested(tmp_path, where):
    rig = Rig(tmp_path)
    places(rig, ("Example Bistro", "47 SAMPLEFORD AVE"), ("Specimen Diner", "9 PATTERNWOOD AVE"))
    a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM")
    rig.at(70)
    p = rig.page("p1", say(where))["id"]
    assert p != a and nested(rig, p) is None


def test_a_page_naming_the_calls_own_business_is_still_nested(tmp_path):
    rig = Rig(tmp_path)
    places(rig, ("Example Bistro", "47 SAMPLEFORD AVE"), ("Specimen Diner", "9 PATTERNWOOD AVE"))
    a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM")
    rig.at(70)
    p = rig.page("p1", say("Dummerford Avenue, Example Bistro"))["id"]
    assert nested(rig, p)["into"] == a


HEARD = [
    "structure fire", "structural fire", "dwelling fire", "residence fire", "house fire", "a working fire", "10 75",
    "house a fire", "structure far", "the house is on fire", "fire in the basement", "fire on the second floor",
    "smoke in the building", "smoke showing", "electrical fire", "flames from the roof", "something burning",
    "car fire", "vehicle on fire", "person trapped", "entrapment", "pin job", "an explosion", "exploded", "mayday",
    "may day", "firefighter down", "member missing", "pedestrian struck", "motor vehicle accident", "a crash",
    "collision", "rollover", "person in the water", "drowning", "water rescue", "man down", "heart attack",
    "cardiac arrest", "unconscious person", "difficulty breathing", "shortness of breath", "seizure", "overdose",
    "a fall victim", "person bleeding", "wires down", "arcing", "odor of gas", "fuel spill", "building collapse",
    "with injuries", "tree down",
]


@pytest.mark.parametrize("words", HEARD)
def test_an_emergency_word_the_call_does_not_cover_is_a_full_card(tmp_path, words):
    # "commercial alarm" first: the parsed type agrees with the county's, only the words say more
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM")
    rig.at(70)
    said = f"Port Chester Fire Department, full response, 47 Dummerford Avenue, commercial alarm, {words}. Time out 1431."
    p = rig.page("p1", said)["id"]
    assert p != a and nested(rig, p) is None


@pytest.mark.parametrize("words", HEARD)
def test_the_words_alone_against_an_alarm(words):
    assert pagenest.emergency(f"60 Control page 14:31: {words}", "ALARM", "COMM", lambda u: False)


@pytest.mark.parametrize("words", [
    "commercial alarm", "residential fire alarm", "automatic fire alarm", "smoke detector activation",
    "smoke and carbon monoxide detectors", "carbon monoxide alarm", "water flow alarm",
    "Port Chester Fire Department full response", "Rescue 41 and Rescue forty, commercial alarm",
    "Rescue forty one, Rescue Company, Engine 60, Ambulance 41, commercial alarm",
])
def test_known_alarm_phrases_and_unit_names_are_no_emergency(words):
    assert pagenest.emergency(words, "ALARM", "COMM", lambda u: u in ("Rescue 41", "Rescue 40")) == ""


@pytest.mark.parametrize("words, typ, sub, covered", [
    ("structure fire", "STRU", "COMM", True), ("structure fire", "ALARM", "COMM", False),
    ("car fire", "MVF", "CAR", True), ("structure fire", "MVF", "CAR", False),
    ("motor vehicle accident with injuries", "MVA", "", True), ("entrapment", "MVA", "NOINJ", False),
    ("entrapment", "MVA", "EXTRI", True), ("cardiac arrest", "ALS", "", True), ("unconscious", "ALARM", "MED", True),
    ("cardiac arrest", "", "", False), ("wires down", "HAZARD", "WIRES", True),
    ("mayday", "STRU", "COMM", False), ("firefighter down", "ALS", "", False),
    ("a rescue, 47 Sampleford Avenue", "ALARM", "COMM", False),       # no rig 47: a rescue
    ("water rescue 41 Sampleford Avenue", "ALARM", "COMM", False),
])
def test_what_the_countys_type_covers(words, typ, sub, covered):
    assert (pagenest.emergency(words, typ, sub, lambda u: u == "Rescue 41") == "") is covered


def test_a_serious_call_is_nested_in_a_call_of_its_family(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue", tail="structure fire", typ="STRU/COMM")
    assert nested(rig, p)["into"] == a


@pytest.mark.parametrize("unit", ["Rescue forty one", "Rescue number 41", "Rescue Company"])
def test_a_rescue_rig_said_as_a_unit_is_not_a_rescue(tmp_path, unit):
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM")
    rig.at(70)
    p = rig.page("p1", f"Port Chester Fire Department, {unit}, 47 Dummerford Avenue, commercial alarm. Time out 1431.")["id"]
    assert nested(rig, p)["into"] == a


def test_a_county_type_change_takes_a_serious_page_out(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue", tail="structure fire", typ="STRU/COMM")
    assert nested(rig, p)["into"] == a
    rig.feed.put("A1", type="ALARM/COMM", location=FEED_AT, units=("PCFD",), times={"dispatched": T0})
    rig.poll()
    assert nested(rig, p) is None


BARE = "Port Chester Fire Department, Example Bistro, commercial alarm. Time out 1431."


def bare_scene(tmp_path):
    """A first reading with no address, only the call's business named: nested. A repeat then says the county call's very place."""
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM")
    rig.at(60)
    p = rig.page("p1", BARE)["id"]
    assert nested(rig, p)["into"] == a
    return rig, a, p


def test_a_separated_page_is_never_joined_into_that_call(tmp_path):
    rig, a, p = bare_scene(tmp_path)
    rig.cad.sources.separate_page(p, "Lt. Test")
    rig.at(90)
    rig.page("p1", say("47 Sampleford Avenue"))                       # read again, now proving that very place
    assert state_inc(rig, p)["status"] == "queued" and paging_on(rig) == p
    assert rig.cad.sources._sweepable(a) == []
    rig.feed.put("A1", type="ALARM/COMM", location=FEED_AT, units=("PCFD", "E60"), times={"dispatched": T0})
    rig.poll()
    assert state_inc(rig, p)["status"] == "queued" and paging_on(rig) == p


def test_the_same_reading_joins_a_card_that_was_not_separated(tmp_path):
    rig, a, p = bare_scene(tmp_path)
    rig.at(90)
    rig.page("p1", say("47 Sampleford Avenue"))
    assert paging_on(rig) == a                                        # (the control for the test above)


def test_a_separation_follows_the_call_the_county_folds_into_another(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rig.cad.sources.separate_page(p, "Lt. Test")
    kept = feed_event(rig, "A2", "9 PATTERNWOOD AVE", ("PCFD",), typ="ALARM/RESD", dt=75)
    rig.feed.put("A2", type="ALARM/RESD", location="9 PATTERNWOOD AVE", units=("PCFD",), times={"dispatched": T0 + 75},
                 aliases=("A1",))
    rig.poll()                                                        # the county folds A1 into A2
    assert rig.cad.store.incident(a)["status"] == "dismissed" and rig.cad.sources._separated(p) == {a, kept}


def test_a_stale_screens_merge_after_separate_is_refused_until_merged_from_its_own_card(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rig.cad.sources.separate_page(p, "Capt. Other")
    with pytest.raises(CadError, match="Kept as its own call.*own card"):
        rig.cad.merge(p, {"into": a, "nested": True, "operator": "Lt. Test"})
    assert rig.cad.store.incident(p)["status"] == "queued"
    rig.cad.merge(p, {"into": a, "operator": "Lt. Test"})             # its own card's button: explicit
    assert rig.cad.store.incident(p)["status"] == "dismissed"


def test_undo_merge_brings_the_page_back_as_a_full_card_for_good(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rig.cad.merge(p, {"into": a, "nested": True, "operator": "Lt. Test"})
    rig.cad.merge(p, {"undo": True, "operator": "Lt. Test"})
    assert state_inc(rig, p)["status"] == "queued" and nested(rig, p) is None
    rig.at(90)
    rig.page("p1", say("47 Sampleford Avenue"))
    assert nested(rig, p) is None and paging_on(rig) == p             # nor joined by itself


def test_dismiss_then_reopen_brings_the_page_back_as_a_full_card(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rig.cad.dismiss(p, {"operator": "Lt. Test"})
    rig.cad.reopen(p, {"operator": "Lt. Test"})
    assert state_inc(rig, p)["status"] == "queued" and nested(rig, p) is None
    rig.at(90)
    rig.page("p1", say("47 Dummerford Avenue"))
    assert nested(rig, p) is None


def test_a_county_run_dropped_off_the_list_takes_the_page_out(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rig.cad.sources.on_seen({"source": "county", "ids": [], "label": "County", "complete": True})
    assert nested(rig, p) is None and state_inc(rig, p)["status"] == "queued"
    rig.cad.sources.on_seen({"source": "county", "ids": ["A1"], "label": "County", "complete": True})
    assert nested(rig, p) is None                                     # listed again: still its own card


@pytest.mark.parametrize("feed, said, both", [
    ("30 ELLERBY DR N", "30 North Ellerby Drive", ["N Ellerby Dr", "Ellerby Dr N"]),
    ("12 PARKVIEW RD", "12 Park View Road", ["Parkview Rd", "Park View Rd"]),
])
def test_two_streets_the_list_both_has_are_never_one(tmp_path, streets, feed, said, both):
    streets({"port chester": [*both, "Modelton St"]})
    rig, a, p = scene(tmp_path, said, feed=feed)
    assert p != a and paging_on(rig) == p and nested(rig, p) is None


def test_a_nested_page_with_its_own_point_away_keeps_its_pin():
    from sizeup.cad import mapview
    def inc(i, lat, **kw):
        return {"id": i, "status": "queued", "lat": lat, "lon": -73.6, "number": "", "type": "", "subtype": "",
                "address": "", "unit": "", **kw}
    call = inc(1, 41.0, status="pending")
    near = inc(2, 41.0005, nested_in={"into": 1})                     # 56 m
    far = inc(3, 41.002, nested_in={"into": 1})                       # 220 m
    def pins(*incs):
        return [p["id"] for p in mapview.map_slice([], list(incs), lambda s: "", [])["incidents"]]
    assert pins(call, near, far) == [1, 3]
    assert pins(dict(call, lat=None), near) == [2]                    # the call has no point: the page's stays


# -- the rules: a tie, decided once, one way ------------------------------------------------------------------------------


def say_bare(words: str) -> str:
    return f"Port Chester Fire Department, full response, {words}, commercial alarm. Time out 1431."


@pytest.mark.parametrize("where, tie", [
    ("47 Dummerford Avenue", "the house number"),                       # exact, the street garbled
    ("4747 Dummerford Avenue", "the house number"),                     # said twice
    ("Sampleford Avenue between Elmwood Lane and Oakmont Lane", "the street"),    # no number: joins or is tied
    ("Sampelford Avenue and Dummerford Lane", "a cross street is the call's street"),   # similar, in an intersection
    ("Sampelford Avenue", "the street"),                                # similar
    ("Dummerford Avenue and Sampleford Avenue", "a cross street is the call's street"),
    ("Example Bistro", "the place named"),
])
def test_each_kind_of_tie(tmp_path, where, tie):
    rig, a, p = scene(tmp_path, "88 Dummerford Avenue")                 # (a card to read the record off: never nested)
    inc = rig.cad.store.incident(a)
    d = json.loads(rig.cad.sources._best_feed(a)["data"])
    location = "" if tie == "the place named" else where.replace(" between Elmwood Lane and Oakmont Lane", "")
    location = location.replace(" and ", " & ")
    assert rig.cad.sources._nest_tie(inc, d, location, {"lines": [say_bare(where)]}) == tie


def test_a_tie_by_cross_streets_or_a_point_near_the_call(tmp_path):
    rig, a, p = scene(tmp_path, "88 Dummerford Avenue")
    s, inc = rig.cad.sources, dict(rig.cad.store.incident(a), cross_street="Modelton St and Specimen Pl", lat=41.0, lon=-73.66)
    d = json.loads(s._best_feed(a)["data"])
    tie = lambda f, loc="": s._nest_tie(inc, d, loc, {"f": f, "lines": []})
    assert tie({"cross_street": "Modelton Street and Elmwood Lane"}) == "a cross street of the call's"
    assert tie({"cross_street": "Elmwood Lane", "lat": 41.001, "lon": -73.66}) == "by the call's place"       # 110 m
    assert tie({"cross_street": "Elmwood Lane", "lat": 41.01, "lon": -73.66}) == ""                           # 1.1 km
    assert tie({}, "Elmwood Lane & Oakmont Lane") == "" and tie({}) == ""


@pytest.mark.parametrize("where", [
    None,                                                               # no address at all
    "Dummerford Avenue",                                                # a street nothing like the call's
    "Modelton Avenue between Specimen Place and Patternwood Avenue",
])
def test_the_only_open_county_call_is_never_enough(tmp_path, where):
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM")
    rig.at(60)
    p = rig.page("p1", say_bare(where) if where else "Port Chester Fire Department, commercial alarm. Time out 1431.")["id"]
    assert p != a and nested(rig, p) is None


def test_a_full_card_is_not_taken_in_by_a_units_update_long_after(tmp_path):
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM")
    feed_event(rig, "A2", "47 PATTERNWOOD AVE", ("PCFD",), typ="ALARM/COMM", dt=30)
    rig.at(60)
    p = rig.page("p1", say("47 Dummerford Avenue"))["id"]             # two calls it could be: its own card
    assert nested(rig, p) is None
    rig.at(14 * 60)
    rig.feed.put("A2", type="ALARM/COMM", location="47 PATTERNWOOD AVE", units=("PCFD",),
                 times={"dispatched": T0 + 30, "in_service": T0 + 13 * 60})
    rig.feed.put("A1", type="ALARM/COMM", location=FEED_AT, units=("PCFD", "E60"), times={"dispatched": T0})
    rig.poll()
    assert nested(rig, p) is None and state_inc(rig, a)["status"] != "dismissed"


def test_a_full_card_is_not_taken_in_when_the_county_moves_the_call_to_its_number_long_after(tmp_path):
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", "88 MODELTON ST", ("PCFD",), typ="ALARM/COMM")
    rig.at(60)
    p = rig.page("p1", say("47 Dummerford Avenue"))["id"]             # nothing ties it to that call: its own card
    assert p != a and nested(rig, p) is None
    rig.at(14 * 60)
    rig.feed.put("A1", type="ALARM/COMM", location=FEED_AT, units=("PCFD", "E60"), times={"dispatched": T0})
    rig.poll()
    assert nested(rig, p) is None and state_inc(rig, p)["status"] == "queued"


@pytest.mark.parametrize("act", ["note", "county_closed_reopened", "dropped"])
def test_once_full_nothing_brings_it_back(tmp_path, act):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    ids = lambda: rig.cad.sources.on_seen({"source": "county", "ids": ["A1"], "label": "County", "complete": True})
    gone = lambda: rig.cad.sources.on_seen({"source": "county", "ids": [], "label": "County", "complete": True})
    if act == "note":
        rig.cad.note(p, {"text": "looking", "operator": "Lt. Test"})
    elif act == "dropped":
        gone()
    else:
        rig.cad.accept(a, {})
        rig.cad.close(a, {"disposition": rig.cad.store.lists.disposition_codes[0], "operator": "Lt. Test"})
        rig.cad.reopen(a, {"operator": "Lt. Test"})
    for step in (ids, gone, ids):
        assert nested(rig, p) is None
        step()
    assert nested(rig, p) is None and state_inc(rig, p)["status"] == "queued"


def test_a_touched_page_stays_full_when_the_county_corrects_the_call(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rig.cad.note(p, {"text": "looking", "operator": "Lt. Test"})
    assert nested(rig, p) is None
    rig.feed.put("A1", type="ALARM/COMM", location="88 MODELTON ST", units=("PCFD",), times={"dispatched": T0})
    rig.poll()
    assert nested(rig, p) is None


@pytest.mark.parametrize("pid", ["p1", "p2"])                           # the same page again, or a further one
def test_new_serious_words_under_a_new_monitor_id_after_a_restart_un_nest(tmp_path, pid):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rig.at(100)
    inc = rig.page(pid, "Port Chester Fire Department, 47 Dummerford Avenue, structure fire. Time out 1431.", fresh=True)
    assert nested(rig, p) is None and state_inc(rig, p)["status"] == "queued"
    assert inc["id"] == p if pid == "p1" else inc["id"] != p


# -- whatever order things come in ------------------------------------------------------------------------------------------


PAGE_WORDS = [say("47 Dummerford Avenue"), say("47 Sampleford Avenue"), say("47 Dummerford Avenue", "structure fire"),
              say_bare("Example Bistro"), "Port Chester Fire Department, commercial alarm. Time out 1431."]


@pytest.mark.parametrize("seed", range(120))
def test_in_any_order_a_full_card_is_never_hidden_and_no_page_is_lost(tmp_path, seed):
    rnd = random.Random(seed)
    rig = Rig(tmp_path)
    cad, src_ = rig.cad, rig.cad.sources
    now, full, shown, pages, cards = 0, set(), set(), {}, set()

    def event(eid, **kw):
        kw = {"type": "ALARM/COMM", "location": FEED_AT, "units": ("PCFD",), "times": {"dispatched": T0}, **kw}
        rig.feed.put(eid, **kw)
        rig.poll()

    def card():
        return rnd.choice(list(pages.values()))

    def person(fn):
        try:
            fn()
        except CadError:
            pass                                                        # refused in that state: nothing happens

    def call():
        ids = [i["id"] for i in cad.store.q("SELECT id FROM incidents WHERE source = 'CAD feed'")]
        return rnd.choice(ids) if ids else 0

    steps = {
        "page": lambda: pages.__setitem__(pid, rig.page(pid, rnd.choice(PAGE_WORDS), fresh=rnd.random() < .5)["id"]),
        "county": lambda: event("A1"),
        "county2": lambda: event("A2", location="47 PATTERNWOOD AVE", times={"dispatched": T0 + 20}),
        "correct": lambda: event("A1", location=rnd.choice([FEED_AT, "88 MODELTON ST"])),
        "units": lambda: event("A1", units=rnd.choice([("PCFD",), ("PCFD", "E60")])),
        "closed": lambda: event("A1", times={"dispatched": T0, "in_service": T0 + now}),
        "seen": lambda: src_.on_seen({"source": "county", "ids": rnd.choice([[], ["A1"], ["A1", "A2"]]),
                                      "label": "County", "complete": True}),
        "tick": lambda: src_.tick(),
        "separate": lambda: pages and person(lambda: src_.separate_page(card(), "Lt. Test")),
        "merge": lambda: pages and call() and person(lambda: cad.merge(card(), {"into": call(), "nested": rnd.random() < .5})),
        "unmerge": lambda: pages and person(lambda: cad.merge(card(), {"undo": True})),
        "dismiss": lambda: pages and person(lambda: cad.dismiss(card(), {"operator": "Lt. Test"})),
        "reopen": lambda: pages and person(lambda: cad.reopen(rnd.choice([card(), call() or card()]), {})),
        "note": lambda: pages and person(lambda: cad.note(card(), {"text": "x", "operator": "Lt. Test"})),
        "accept_call": lambda: call() and person(lambda: cad.accept(call(), {})),
        "close_call": lambda: call() and person(lambda: cad.close(call(), {"disposition": cad.store.lists.disposition_codes[0]})),
    }
    trail = []
    for _ in range(25):
        name = rnd.choice(["page", "page", "county", *steps])
        now += rnd.choice([1, 5, 30, 90])
        rig.at(now)
        pid = rnd.choice(["p1", "p2", "p3"])
        steps[name]()
        trail.append(name)
        state = {i["id"]: i for i in cad.state()["incidents"]}
        queued = {i["id"] for i in cad.store.q("SELECT id FROM incidents WHERE status = 'queued' AND source = ?",
                                               (src.PAGE_SOURCE,))}
        for i in queued:                                                # judged by what the screen showed, only
            n = state[i].get("nested_in")
            assert not (n and i in full), f"seed {seed}: card {i} hidden again after {trail}"
            if n:
                assert state[n["into"]]["status"] in ("queued", "pending", "active"), trail
                shown.add(i)
            elif i in shown or rig.clock.t - cad.store.incident(i)["created_at"] > pagenest.ARRIVE_S:
                full.add(i)                                             # popped out, or too old to be taken in
        full |= {i for i in shown if i not in queued}                   # merged, dismissed, accepted: and back, full
        cards.update(pages.values())
        for i in cards:                                                 # every page's card: there to see, or decided
            row = cad.store.incident(i)
            if row["status"] not in ("closed", "dismissed"):
                assert i in state, f"seed {seed}: card {i} lost after {trail}"
            else:
                assert cad.store.q("SELECT 1 AS x FROM events WHERE incident_id = ? AND kind IN ('dismissed', 'closed')",
                                   (i,)), trail
        for r in cad.store.q("SELECT incident_id FROM source_reports WHERE source = 'paging'"):
            assert r["incident_id"] is not None and cad.store.incident(r["incident_id"]), trail


# -- the third review: the words, on a weak and on a strong tie -----------------------------------------------------------

# Emergencies as speech-to-text may write them. Each against a weak tie: the call's number, another street.
EMERGENCIES = """
gunshot wound|active shooter|shots fired|man with a gun|a stabbing|person with a knife|assault in progress|a fight
bomb threat|hostage situation|domestic disturbance|electrocution|electricuted worker|c p r in progress|cpr in progress
not breathin|not breathing|trouble breathin|cant breathe|difficulty breething|chocking victim|choking child
persons trapt inside|persons trapped inside|people traped|child trapped|man pinned under a car|extrication needed
child locked in the vehicle|baby locked in a car|dog locked in a hot car|locked out with stove on|tree on a house
tree on a car|large limb on the roof|power lines on the street|power line down|lines down across the road|woman in labor
baby being born|imminent delivery|structure fyre|structure fier|house fyre|fier in the kitchen|fire in the kitchen
smoak in the apartment|smoke in the apartment|smoke filling the hallway|smok in the basement|flames from the window
flams showing|something is burning|burnning smell|the roof is on fire|grease fire on the stove|fire extinguished
oven fire|chimney fire|dryer fire|electrical fire|outlet sparking|sparks from the panel|an explosion|explosian
loud boom|transformer blew|car into a building|vehicle into a pole|pedestrian struck|pedestrian strick by a bus
bicyclist hit|motor vehicle accident|motor vehical acident|accidant with injuries|head on colision|car rollover
vehicle over turned|train strike|person in the water|persons in the wader|kayaker overturned|swimmer missing
ice rescue|child missing|jumper on the overpass|person on the ledge|suicidal subject|overdose|over dose|narcan given
heart attack|hart attack|cardiac arrest|cardiak arrest|chest pains|stroke symptoms|seizure|seizing child|unconscious male
unconcious female|unresponsive party|not responding|passed out|fainted|fell from a ladder|fall victim|fallen and cant get up
man down|party down|bleeding badly|severe laceration|amputation|broken leg|head injury|allergic reaction|diabetic emergency
sick person|abdominal pain|burns to the face|drowning|drownding|building collapse|porch colapsed|ceiling fell in
trench cave in|confined space|stuck in a machine|hand caught in equipment|impaled|hanging|carbon monoxide poisoning
people overcome by fumes|chemical spill|acid leak|hazmat incident|fuel leaking|propane tank venting|gas main break
water main break flooding cars|sinkhole|aircraft down|helicopter landing|suspicious package|white powder|mayday
may day mayday|maday|firefighter down|fire fighter trapped|member missing|evacuate the building|everyone get out
medical alarm|panic alarm|police alarm|hold up alarm|holdup alarm|burglar alarm|pool alarm|lifeline alarm|personal alarm
radiation detector|apartment alarm woman screaming|elevator alarm people stuck|asthma attack|anaphylaxis|vomiting and dizzy
altered mental status|syncope|head trauma|dog bite|man with a machete|threatening to jump|odor of chlorine
kid stuck in a swing|finger stuck in a ring|horse in a pool|snake in the house
""".strip().replace("\n", "|").split("|")

ALSO_AN_ALARM = {"persons in the wader"}
ORDINARY = [
    "commercial alarm", "commercial fire alarm", "residential alarm", "residential fire alarm", "fire alarm",
    "automatic alarm", "automatic fire alarm", "general alarm", "general fire alarm", "alarm activation",
    "activated fire alarm", "fire alarm activation", "smoke detector", "smoke detector activation", "smoke alarm",
    "water flow alarm", "waterflow alarm", "sprinkler alarm", "pull station activation", "commercial line",
    "smoke and carbon monoxide detectors sounding", "commercial arm", "residential arms",
    "commercial alarm, dead end, the sample line to follow", "general station chatter, a commercial alarm, order seven",
]
ORDINARY_OTHER = [
    ("ALARM/CO-RESD", "carbon monoxide alarm"), ("ALARM/CO-RESD", "carbon monoxide detector activation"),
    ("ALARM/CO-RESD", "residential co"), ("ALARM/CO-COMM", "co detector activation"), ("ALARM/MED", "medical alarm"), ("HAZARD/GAS", "odor of gas"),
    ("HAZARD/GAS", "inside odor of gas"), ("HAZARD/GAS", "smell of natural gas"), ("HAZARD/GAS", "gas leak"),
    ("HAZARD/GAS", "inside order gas"), ("INVEST/OUTSIDE", "odor of smoke"), ("INVEST/OUTSIDE", "smoke condition"),
    ("INVEST/OUTSIDE", "outside order of gas by the site"),
]


def test_there_are_enough_phrasings():
    assert len(set(EMERGENCIES)) >= 128 and len(ORDINARY) + len(ORDINARY_OTHER) >= 19


def weak(tmp_path, words, typ="ALARM/COMM", where="47 Dummerford Avenue"):
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ=typ)
    rig.at(70)
    p = rig.page("p1", f"Port Chester Fire Department, full response, {where}, {words}. Time out 1431.")["id"]
    assert p != a
    return rig, a, p


@pytest.mark.parametrize("words", EMERGENCIES)
def test_on_a_weak_tie_every_emergency_is_a_full_card(tmp_path, words):
    """A page that says only the emergency: always a full card. One that also says the call's own "commercial alarm" at
    its house number: too, for every word the veto knows (ALSO_AN_ALARM: the ones it doesn't)."""
    also = () if words in ALSO_AN_ALARM else (f"commercial alarm, {words}", f"{words}, automatic fire alarm")
    for i, said in enumerate((words, *also)):
        (tmp_path / str(i)).mkdir()
        rig, a, p = weak(tmp_path / str(i), said)
        assert nested(rig, p) is None, said


@pytest.mark.parametrize("words", ["asthma attack", "anaphylaxis", "syncope", "dog bite", "man with a machete", "odor of chlorine",
                                   "medical alarm", "panic alarm", "threatening to jump"])
def test_on_a_strong_tie_another_emergency_is_a_full_card(tmp_path, words):
    rig, a, p = weak(tmp_path, words, where="47 Samplefort Avenue")
    assert nested(rig, p) is None


@pytest.mark.parametrize("words", ORDINARY)
def test_on_a_weak_tie_an_ordinary_alarm_still_nests(tmp_path, words):
    rig, a, p = weak(tmp_path, words)
    assert nested(rig, p)["into"] == a


@pytest.mark.parametrize("typ, words", ORDINARY_OTHER)
def test_on_a_weak_tie_the_calls_own_words_still_nest(tmp_path, typ, words):
    rig, a, p = weak(tmp_path, words, typ=typ)
    assert nested(rig, p)["into"] == a


@pytest.mark.parametrize("words, into", [
    ("commercial alarm, at the sample thing", True),                  # unknown words: the strong tie carries them
    ("commercial alarm, structure fyre", False), ("commercial alarm, fier in the kitchen", False),
    ("commercial alarm, smoak in the apartment", False), ("commercial alarm, gunshot wound", False),
    ("commercial alarm, persons trapt inside", False), ("commercial alarm, not breathin", False),
    ("commercial alarm, c p r in progress", False), ("commercial alarm, maday maday", False),
])
def test_on_a_strong_tie_only_an_emergency_word_keeps_it_out(tmp_path, words, into):
    rig, a, p = weak(tmp_path, words, where="477 Sampelford Avenue")
    assert state_inc(rig, p)["status"] == "queued" and (nested(rig, p) is not None) is into


def test_no_transcript_is_a_full_card(tmp_path):
    rig, a, p = scene(tmp_path, "88 Dummerford Avenue")
    inc, d = rig.cad.store.incident(a), json.loads(rig.cad.sources._best_feed(a)["data"])
    for lines in ([], ["60 Control page 14:31: "], None):
        assert rig.cad.sources._words_against(inc, d, "47 Sampleford Avenue", {"lines": lines}) == "no words"


def test_a_repeat_naming_another_address_takes_it_out(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    assert nested(rig, p)["into"] == a
    rig.at(100)
    rig.page("p1", say("15 Modelton Street"))
    assert nested(rig, p) is None and state_inc(rig, p)["status"] == "queued"


def test_a_write_that_fails_leaves_the_card_full(tmp_path, monkeypatch):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    real = rig.cad.store.tx

    def broken():
        raise OSError("disk")
    monkeypatch.setattr(rig.cad.store, "tx", broken)
    rig.cad.sources._pop(p, pagenest.MAYBE_OTHER)
    monkeypatch.setattr(rig.cad.store, "tx", real)
    assert nested(rig, p) is None


def test_a_call_closed_and_reopened_in_the_store_takes_nothing_back(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rig.cad.accept(a, {})
    rig.cad.store.close(a, rig.cad.store.lists.disposition_codes[0], "Lt. Test")
    rig.cad.store.reopen(a, "Lt. Test")
    assert nested(rig, p) is None


# -- why a card is full (page_full, for #1239) -----------------------------------------------------------------------------


def why(rig, p):
    r = rig.cad.store.one("SELECT into_id, why FROM page_full WHERE card_id = ?", (p,))
    return (r["why"], r["into_id"]) if r else None


def test_why_never(tmp_path):
    rig = Rig(tmp_path)
    feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM")
    feed_event(rig, "A2", "47 PATTERNWOOD AVE", ("PCFD",), typ="ALARM/COMM", dt=30)
    rig.at(60)
    p = rig.page("p1", say("47 Dummerford Avenue"))["id"]
    assert why(rig, p) == ("never", None)


def test_why_maybe_other_and_a_later_separate_or_reason(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    assert why(rig, p) is None
    feed_event(rig, "A2", "47 PATTERNWOOD AVE", ("PCFD",), typ="ALARM/COMM", dt=75)
    assert why(rig, p) == ("maybe_other", a)
    rig.cad.note(p, {"text": "looking", "operator": "Lt. Test"})
    rig.cad.sources._pop(p, pagenest.PERSON)
    assert why(rig, p) == ("maybe_other", a)                          # the first reason stands
    rig.cad.sources._pop(p, pagenest.SEPARATED)
    assert why(rig, p) == ("separated", a)


def test_why_call_over(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rig.cad.sources.on_seen({"source": "county", "ids": [], "label": "County", "complete": True})
    assert why(rig, p) == ("call_over", a)


def test_why_person(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rig.cad.note(p, {"text": "looking", "operator": "Lt. Test"})
    rig.cad.sources.settle_nested()
    assert why(rig, p) == ("person", a)
    (tmp_path / "x").mkdir()
    rig, a, p = scene(tmp_path / "x", "47 Dummerford Avenue")
    rig.cad.dismiss(p, {"operator": "Lt. Test"})
    rig.cad.reopen(p, {"operator": "Lt. Test"})
    assert why(rig, p) == ("person", a)


def test_why_separated(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rig.cad.sources.separate_page(p, "Lt. Test")
    assert why(rig, p) == ("separated", a)


def test_why_an_undone_merge_is_separated(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rig.cad.merge(p, {"into": a, "operator": "Lt. Test"})
    assert why(rig, p)[0] == "person"
    rig.cad.merge(p, {"undo": True, "operator": "Lt. Test"})
    assert why(rig, p) == ("separated", a)


# -- "two calls", said after the card came back out --------------------------------------------------------------------


def second_call(rig, dt=75):
    """Another county call the page could be: the nested card comes out (maybe_other)."""
    return feed_event(rig, "A2", "47 PATTERNWOOD AVE", ("PCFD",), typ="ALARM/COMM", dt=dt)


def came_out(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    second_call(rig)
    assert nested(rig, p) is None and why(rig, p) == ("maybe_other", a)
    return rig, a, p


def kept(rig, p):
    return [x for x in feed_lines(rig, p) if x.startswith("Kept as its own call")]


def named_out(tmp_path):
    """Nested on the call's business alone, then out: a second call at that business."""
    rig, a, p = bare_scene(tmp_path)
    feed_event(rig, "A2", "9 PATTERNWOOD AVE : @EXAMPLE BISTRO", ("PCFD",), typ="ALARM/COMM", dt=75)
    assert nested(rig, p) is None and why(rig, p) == ("maybe_other", a)
    return rig, a, p


def test_separate_after_the_page_came_out_is_recorded_and_no_automatic_step_joins_it(tmp_path):
    rig, a, p = named_out(tmp_path)
    assert state_inc(rig, p)["apart"]["into"] == a
    assert rig.cad.sources.separate_page(p, "Lt. Test")["status"] == "queued"
    assert why(rig, p) == ("separated", a) and kept(rig, p) == ["Kept as its own call by Lt. Test"]
    assert rig.cad.sources._separated(p) == {a} and "apart" not in state_inc(rig, p)
    rig.at(90)
    rig.page("p1", say("47 Sampleford Avenue"))                       # read again, proving that very place
    assert state_inc(rig, p)["status"] == "queued" and paging_on(rig) == p and rig.cad.sources._sweepable(a) == []


def test_the_same_reading_joins_a_card_that_came_out_and_was_not_separated(tmp_path):
    rig, a, p = named_out(tmp_path)
    rig.at(90)
    rig.page("p1", say("47 Sampleford Avenue"))
    assert paging_on(rig) == a                                        # (the control for the test above)


def test_separate_after_the_call_closed_or_a_person_worked_on_the_card(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rig.cad.note(p, {"text": "looking", "operator": "Lt. Test"})
    rig.cad.sources.settle_nested()
    rig.cad.sources.separate_page(p, "Lt. Test")
    assert why(rig, p) == ("separated", a)
    (tmp_path / "x").mkdir()
    rig, a, p = scene(tmp_path / "x", "47 Dummerford Avenue")
    rig.cad.sources.on_seen({"source": "county", "ids": [], "label": "County", "complete": True})
    rig.cad.accept(a, {})
    rig.cad.close(a, {"disposition": rig.cad.store.lists.disposition_codes[0]})
    assert "apart" not in state_inc(rig, p)                           # no open call to name
    rig.cad.sources.separate_page(p, "Lt. Test")
    assert why(rig, p) == ("separated", a)


def test_separate_twice_or_by_two_dispatchers_changes_nothing_the_second_time(tmp_path):
    for i, make in enumerate((came_out, bare_scene)):   # out already, or still nested
        (tmp_path / str(i)).mkdir()
        rig, a, p = make(tmp_path / str(i))
        rig.cad.sources.separate_page(p, "Lt. Test")
        first = rig.cad.store.q("SELECT * FROM page_merges WHERE card_id = ?", (p,))
        rig.at(200)
        assert rig.cad.sources.separate_page(p, "Capt. Other")["id"] == p
        assert rig.cad.store.q("SELECT * FROM page_merges WHERE card_id = ?", (p,)) == first
        assert kept(rig, p) == ["Kept as its own call by Lt. Test"]


@pytest.mark.parametrize("active", [False, True])
def test_separate_an_accepted_card_touches_no_unit_status_or_address(tmp_path, active):
    rig, a, p = came_out(tmp_path)
    rig.cad.accept(p, {"type": "ALARM", "subtype": "COMM", "operator": "Lt. Test"})
    if active:
        rig.cad.dispatch(p, {"unit_ids": [rig.uid("E60")], "operator": "Lt. Test"})
    before = rig.cad.store.incident(p)
    assert before["status"] == ("active" if active else "pending") and state_inc(rig, p)["apart"]["into"] == a
    out = rig.cad.sources.separate_page(p, "Lt. Test")
    assert why(rig, p) == ("separated", a) and kept(rig, p) and "apart" not in state_inc(rig, p)
    same = lambda i: {k: v for k, v in i.items() if k not in ("updated_at", "rev")}
    assert same(out) == same(before)


def test_separate_is_refused_from_a_screen_behind_a_dismiss_or_a_merge(tmp_path):
    rig, a, p = came_out(tmp_path)
    rig.cad.merge(p, {"into": a, "operator": "Capt. Other"})
    with pytest.raises(CadError, match="dismissed: nothing changed"):
        rig.cad.sources.separate_page(p, "Lt. Test")
    assert not kept(rig, p) and rig.cad.sources._separated(p) == set()
    rig.cad.merge(p, {"undo": True, "operator": "Capt. Other"})       # undone: said already, two calls
    rig.cad.sources.separate_page(p, "Lt. Test")
    assert not kept(rig, p) and "apart" not in state_inc(rig, p)


def test_separate_follows_a_call_folded_before_it_was_said(tmp_path):
    rig, a, p = came_out(tmp_path)
    kept_call = feed_event(rig, "A3", "9 PATTERNWOOD AVE", ("PCFD",), typ="ALARM/RESD", dt=80)
    rig.feed.put("A3", type="ALARM/RESD", location="9 PATTERNWOOD AVE", units=("PCFD",), times={"dispatched": T0 + 80},
                 aliases=("A1",))
    rig.poll()
    assert rig.cad.store.incident(a)["status"] == "dismissed" and state_inc(rig, p)["apart"]["into"] == kept_call
    rig.cad.sources.separate_page(p, "Lt. Test")
    assert rig.cad.sources._separated(p) == {a, kept_call}
    assert "merge_offer" not in state_inc(rig, p)                     # no new "Merge into" the call just ruled out


def test_a_card_never_nested_is_as_it_was(tmp_path):
    rig, a, p = scene(tmp_path, "88 Dummerford Avenue")
    assert "apart" not in state_inc(rig, p)
    rig.cad.accept(p, {"type": "ALARM", "subtype": "COMM"})
    with pytest.raises(CadError, match="never shown inside"):
        rig.cad.sources.separate_page(p, "Lt. Test")
    assert "apart" not in state_inc(rig, p) and not kept(rig, p)
    with pytest.raises(CadError, match="Not a page's own card"):
        rig.cad.sources.separate_page(a, "Lt. Test")


def test_separate_is_a_dispatchers_and_parts_the_responder_answers(tmp_path):
    from sizeup.responders import CadCalls
    rig, a, p = came_out(tmp_path)
    assert needs(f"/api/cad/incident/{p}/separate") == "dispatch"
    calls = CadCalls(rig.cad.store)
    assert not calls.parted(p, [a])
    rig.cad.sources.separate_page(p, "Lt. Test")
    assert calls.parted(p, [a])


# -- merging never flashes the page as a card of its own --------------------------------------------------------------


def watched(rig, p, out):
    """What a screen could be sent after every write (each is a rev, and a push): (its status, the call it is inside)."""
    store, tx = rig.cad.store, rig.cad.store.tx
    state = {"in": False}

    class Seen:
        def __init__(self):
            self.t = tx()

        def __enter__(self):
            return self.t.__enter__()

        def __exit__(self, *e):
            r = self.t.__exit__(*e)
            if not state["in"] and not e[0]:
                state["in"] = True
                try:
                    look(rig, p, out)
                finally:
                    state["in"] = False
            return r
    store.tx = Seen


def look(rig, p, out):
    i = next((x for x in rig.cad.state()["incidents"] if x["id"] == p), None)
    out.append((i["status"], (i.get("nested_in") or {}).get("into")) if i else ("gone", None))


def test_a_merge_shows_the_page_inside_until_it_is_gone(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    out = []
    watched(rig, p, out)
    rig.cad.sources.merge_page(p, a, "Lt. Test", nested=True)
    assert out and ("queued", None) not in out and rig.cad.store.incident(p)["status"] == "dismissed"


def test_a_reading_that_joins_shows_the_page_inside_until_it_is_gone(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    out = []
    watched(rig, p, out)
    src_ = rig.cad.sources
    rep = rig.cad.store.one("SELECT * FROM source_reports WHERE source = 'paging' AND incident_id = ?", (p,))
    data = json.loads(rep["data"])
    how, got = src_.rematch_page(rep["ref"], p, data["at"], "47 Sampleford Avenue", data["units"], data)    # read again: proven
    assert (how, got) == ("attached", a) and rig.cad.store.incident(p)["status"] == "dismissed"
    assert out and ("queued", None) not in out


@pytest.mark.parametrize("how", ["merge", "reading"])
def test_a_state_read_just_before_the_join_was_done_shows_the_page_inside(tmp_path, how):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    src_, before = rig.cad.sources, [rig.cad.store.incident(p), rig.cad.store.incident(a)]    # the cards, read ...
    if how == "merge":
        src_.merge_page(p, a, "Lt. Test", nested=True)
    else:
        rep = rig.cad.store.one("SELECT * FROM source_reports WHERE source = 'paging' AND incident_id = ?", (p,))
        data = json.loads(rep["data"])
        src_.rematch_page(rep["ref"], p, data["at"], "47 Sampleford Avenue", data["units"], data)
    assert before[0]["status"] == "queued" and rig.cad.store.incident(p)["status"] == "dismissed"
    src_.merge_state(before)                                                                  # ... then decorated
    assert before[0]["nested_in"]["into"] == a


def test_a_separated_page_dismissed_meanwhile_is_never_shown_inside(tmp_path):
    rig, a, p = came_out(tmp_path)
    rig.cad.sources.separate_page(p, "Lt. Test")
    before = [rig.cad.store.incident(p), rig.cad.store.incident(a)]
    rig.cad.store.dismiss(p, operator="Lt. Test")
    rig.cad.sources.merge_state(before)
    assert "nested_in" not in before[0]


def test_a_merge_that_fails_part_way_is_a_full_card_again(tmp_path, monkeypatch):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    rev = None

    def fails(*x, **k):
        nonlocal rev
        rev = rig.cad.store.rev
        raise RuntimeError("disk")
    monkeypatch.setattr(rig.cad.store, "dismiss", fails)
    with pytest.raises(RuntimeError):
        rig.cad.sources.merge_page(p, a, "Lt. Test", nested=True)
    assert nested(rig, p) is None and state_inc(rig, p)["status"] == "queued"
    assert rig.cad.store.rev > rev                                   # ... and the screens are told
