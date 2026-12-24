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

import pytest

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


def test_the_same_number_and_street_joins_whatever_the_heard_type(tmp_path):
    rig, a, p = scene(tmp_path, "47 Sampleford Avenue", tail="carbon monoxide alarm")
    assert p == a and len(open_incidents(rig)) == 1


# -- shapes that nest -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("where", [
    "Modelton Avenue between Specimen Place and Patternwood Avenue",   # a block on a street nobody has, not a number
    "47 Dummerford Avenue",                                            # the right number, a street nobody has
    "4747 Dummerford Avenue",                                          # the number twice, the street garbled
    "Dummerford Avenue and Sampleford Avenue",                         # an intersection
])
def test_a_page_nothing_proves_and_nothing_denies_is_nested_in_the_county_call(tmp_path, where):
    rig, a, p = scene(tmp_path, where)
    assert p != a
    assert state_inc(rig, p)["status"] == "queued"                   # the record is kept: its card, its audio
    n = nested(rig, p)
    assert n and n["into"] == a and n["ref"]
    assert "merge_offer" in state_inc(rig, p)


def test_a_page_with_no_address_is_nested(tmp_path):
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM")
    rig.at(60)
    p = rig.page("p1", "Port Chester Fire Department, commercial alarm. Time out 1431.")["id"]
    assert p != a and nested(rig, p)["into"] == a


def test_a_page_that_came_first_is_nested_when_the_county_event_arrives(tmp_path):
    rig = Rig(tmp_path)
    rig.at(0)
    p = rig.page("p1", say("Dummerford Avenue"))["id"]
    assert nested(rig, p) is None                                    # no county call yet: its own card
    rig.at(40)
    a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM", dt=30)
    assert p != a and nested(rig, p)["into"] == a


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
    b = feed_event(rig, "A2", "9 PATTERNWOOD AVE", ("PCFD",), typ="ALARM/RESD", dt=30)
    rig.at(100)
    p = rig.page("p1", say("Dummerford Avenue"))["id"]
    assert p not in (a, b) and nested(rig, p) is None


def test_a_second_county_call_takes_a_nested_page_out_again(tmp_path):
    rig, a, p = scene(tmp_path, "Dummerford Avenue")
    assert nested(rig, p)["into"] == a
    feed_event(rig, "A2", "9 PATTERNWOOD AVE", ("PCFD",), typ="ALARM/RESD", dt=75)
    assert nested(rig, p) is None                                    # two it could be now: a person picks, a full card


def test_a_call_dispatched_long_before_or_a_call_with_a_page_already_is_not_nested_in(tmp_path):
    rig, a, p = scene(tmp_path, "Dummerford Avenue", dt=7 * 60)      # 7 min after the dispatch: another call
    assert p != a and nested(rig, p) is None
    rig2 = Rig(tmp_path / "x") if (tmp_path / "x").mkdir() is None else None
    a2 = feed_event(rig2, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM")
    rig2.at(60)
    assert rig2.page("p1", say("47 Sampleford Avenue"))["id"] == a2          # joined: a page is on it
    rig2.at(120)
    q = rig2.page("p2", say("Dummerford Avenue"), fresh=True)["id"]
    assert q != a2 and nested(rig2, q) is None


# -- Merge, Separate, the call closing --------------------------------------------------------------------------------


def test_merge_from_the_nested_row_is_the_existing_merge(tmp_path):
    rig, a, p = scene(tmp_path, "Dummerford Avenue")
    rig.cad.merge(p, {"into": a, "operator": "Lt. Test"})
    assert rig.cad.store.incident(p)["status"] == "dismissed" and paging_on(rig) == a
    assert nested(rig, p) is None and state_inc(rig, p)["merged_into"]["into"] == a


def test_separate_is_its_own_card_and_remembered_across_a_reload_and_a_second_call(tmp_path):
    rig, a, p = scene(tmp_path, "Dummerford Avenue")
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


def test_separate_is_refused_for_a_card_that_is_not_nested(tmp_path):
    rig, a, p = scene(tmp_path, "88 Dummerford Avenue")             # clearly another call: never nested
    with pytest.raises(CadError, match="not shown inside"):
        rig.cad.sources.separate_page(p, "Lt. Test")


def test_the_call_closing_pops_the_page_out_as_its_own_card(tmp_path):
    rig, a, p = scene(tmp_path, "Dummerford Avenue")
    assert nested(rig, p)["into"] == a
    rig.feed.put("A1", type="ALARM/COMM", location=FEED_AT, units=("PCFD",),
                 times={"dispatched": T0, "in_service": T0 + 200})
    rig.at(200)
    rig.poll()
    st = state_inc(rig, p)
    assert st["status"] == "queued" and "nested_in" not in st        # its own card again, undecided


def test_the_separate_route_is_for_dispatchers_and_audited(tmp_path):
    from tests.test_roles import JORDAN, VAL, people
    rig, a, p = scene(tmp_path, "Dummerford Avenue")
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
    rig, a, p = scene(tmp_path, "Dummerford Avenue", tail="motor vehicle accident with entrapment")
    assert p != a and nested(rig, p) is None


def test_a_second_page_is_not_nested_in_a_call_that_has_one(tmp_path):
    rig, a, p = scene(tmp_path, "Dummerford Avenue")
    rig.at(100)
    q = rig.page("p2", say("Elmwood Lane"), fresh=True)["id"]
    assert nested(rig, p)["into"] == a and q not in (a, p) and nested(rig, q) is None


def test_a_card_already_in_the_queue_is_not_taken_out_by_a_later_county_call(tmp_path):
    rig = Rig(tmp_path)
    rig.at(0)
    p = rig.page("p1", say("Dummerford Avenue"))["id"]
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
    rig, a, p = scene(tmp_path, "Dummerford Avenue")
    rig.cad.sources.separate_page(p, "Lt. Test")
    rig.at(90)
    rig.page("p1", say("Dummerford Avenue"))
    assert nested(rig, p) is None
