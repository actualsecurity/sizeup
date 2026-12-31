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
from tests.test_push import Hub, sounds, titles
from tests.test_street_only import feed_event, open_incidents

NUMBERS = {"901": "Sampleton", "902": "Specimen Falls", "903": "Modelville", "904": "Exampleridge",
           "239": "Port Chester"}
COUNTY = {"E9901": "Sampleton", "TL9902": "Specimen Falls", "E9903": "Modelville", "E9904": "Exampleridge"}
MAP = {"sampleton": ["Patternwood Ldg", "Modelton St"], "port chester": ["Sampleford Ave"]}
FEED_AT = "1 PATTERNWOOD LDG"
ASKED = "Sampletin, one engine. Modelville, one engine. Specimen Falls near ladder."
CODES = ("901_Eng", "902_Twl", "903_Eng")


def say(asked: str = ASKED, where: str = "", tail: str = "Activated smoke alarm") -> str:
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
    assert parse(say(where="One specimen landing")).location == "1 specimen landing"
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
    # PCFD dispatching; in 60 Control dispatching a number close by with no other call open is this one (#1665)
    rig.cad.auto.set_mode("pcfd", "test")
    a = county(rig)
    p = paged(rig, say(where=where), dt=10)
    assert p != a and nested(rig, p) is None and not state_inc(rig, p).get("merge_offer")


def test_a_department_asked_but_not_listed_never_joins(tmp_path):
    rig = rig_of(tmp_path)
    a = county(rig)
    p = paged(rig, say(ASKED + " Exampleridge, one engine.", tail="Activated smoke alarm"), dt=10)
    assert p != a and nested(rig, p) == a                              # "Same call?": a person says


def test_one_engine_asked_is_only_a_same_call_row(tmp_path):
    rig = rig_of(tmp_path)
    a = county(rig, units=("DPT239", "903_Eng"))
    p = paged(rig, say("Modelville, one engine.", tail="Activated smoke alarm"), dt=10)
    assert p != a and nested(rig, p) == a and paging_on(rig) == p


def test_a_full_response_never_counts_toward_the_two(tmp_path):
    rig = rig_of(tmp_path)
    a = county(rig, units=("DPT239", "903_Eng"))
    p = paged(rig, say("Port Chester full response. Modelville, one engine.", tail="Activated smoke alarm"), dt=10)
    assert p != a and nested(rig, p) == a and paging_on(rig) == p      # "Same call?": a person says


@pytest.mark.parametrize("tail", ["A man in cardiac arrest", "This is a second alarm"])
def test_words_of_another_call_stay_apart(tmp_path, tail):
    rig = rig_of(tmp_path)
    a = county(rig)
    p = paged(rig, say(tail=tail), dt=10)
    assert p != a and nested(rig, p) is None and not state_inc(rig, p).get("merge_offer")


def test_a_persons_separate_stands(tmp_path):
    rig = rig_of(tmp_path)
    a = county(rig, units=("903_Eng",))
    p = paged(rig, say("Modelville, one engine.", tail="Activated smoke alarm"), dt=10)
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


# -- a place the page states is never outvoted by what it asks ----------------------------------------------------------


ELSEWHERE = [
    "22 Nowhere Avenue. Activated fire alarm.",
    "Nowhere Avenue and Elsewhere Road. Activated alarm.",
    "At the Sample Nursing Home. Activated fire alarm.",
    "In Modelville, 22 Nowhere Avenue.",
    "22 Nowhere Avenue. Working structure fire.",
    "At Sample's. Activated fire alarm.",
    "On Broadmodel. Activated fire alarm.",
    "Sample Towers. Activated fire alarm.",
]


class Phones:
    """What the phones are sent (tests/test_push's phone and fake SNS) on the county feed and page decoder."""

    def __init__(self, tmp_path):
        self.rig = Rig(tmp_path / "rig")
        self.rig.cad.outside._county = (COUNTY, NUMBERS)
        self.rig.poll()
        self.hub = Hub(tmp_path / "push", cad=self.rig.cad, clock=self.rig.clock)
        self.hub.phone()
        self.rig.clock.t += 1

    def look(self):
        for _ in range(3):
            self.rig.clock.t += 1
            self.hub.tick()

    def own_alert(self, a: int, p: int) -> None:
        card = self.rig.cad.store.incident(p)
        assert p != a and card["status"] == "queued" and paging_on(self.rig) == p
        assert nested(self.rig, p) is None
        assert sounds(self.hub).count(True) == 2, titles(self.hub)      # the county's call and the page's own
        assert "Cancelled" not in titles(self.hub)


@pytest.mark.parametrize("where", ELSEWHERE)
def test_another_place_stated_has_its_own_card_and_alert(tmp_path, where):
    n = Phones(tmp_path)
    a = county(n.rig)
    n.look()
    p = paged(n.rig, f"{ASKED} {where}", dt=60)
    n.look()
    n.own_alert(a, p)


@pytest.mark.parametrize("where", ELSEWHERE)
def test_another_place_stated_stays_its_own_when_the_call_arrives_after(tmp_path, where):
    n = Phones(tmp_path)
    p = paged(n.rig, f"{ASKED} {where}")
    n.look()
    n.rig.at(80)
    a = county(n.rig, dt=80)
    n.look()
    n.own_alert(a, p)


def test_another_place_with_one_of_two_listed_has_its_own_alert(tmp_path):
    n = Phones(tmp_path)
    a = county(n.rig, units=("901_Eng",))
    n.look()
    p = paged(n.rig, "Sampletin, one engine. Exampleridge, one engine. 22 Nowhere Avenue. Activated fire alarm.", dt=60)
    n.look()
    n.own_alert(a, p)


@pytest.mark.parametrize("where", ["", "Patternwood Landing."])
def test_no_place_or_one_that_agrees_still_joins(tmp_path, where):
    rig = rig_of(tmp_path)
    a = county(rig)
    assert paged(rig, f"Nine control, sample all response. {ASKED} {where}") == a and joined(rig, a)


def test_a_request_tie_needs_the_calls_own_words(tmp_path):
    rig = rig_of(tmp_path)
    a = county(rig, units=("DPT239", "903_Eng"))
    p = paged(rig, "Modelville, one engine. Caller reports a buzzing lamp.", dt=10)
    assert p != a and nested(rig, p) is None


@pytest.mark.parametrize("asked", [
    "Disregard. " + ASKED,
    ASKED + " You can return.",
    ASKED + " Stand by at your headquarters.",
    "Sampletin, one engine, go on standby. In your quarters.",
    ASKED + " Relocate.",
])
def test_taken_back_or_a_cover_asks_nothing(asked):
    assert read(asked)[0] == []


# -- the parser only takes away what is surely an opening --------------------------------------------------------------


@pytest.mark.parametrize("text, has", [
    ("Sample Gardens, the man is not responding.", "sample gardens"),
    ("Fall at Sample Manor. Person not responding.", "sample manor"),
    ("Sample Towers, 2nd floor, not responding. Time out 1432.", "sample towers"),
    ("At Sample Commons, elderly female not responding, engines requested.", "sample commons"),
    ("At the Sample Marina, police are responding. Boat smoking.", "sample marina"),
    ("Sample Elementary School, odor in the boiler room, custodian responding.", "sample elementary school"),
    ("Sample Control Systems, the building at the rear.", "sample control"),
])
def test_a_place_before_somebody_responding_is_kept(text, has):
    from sizeup.dispatch import _after_opening, _norm
    assert has in _after_opening(_norm(text))


@pytest.mark.parametrize("text, where", [
    ("Male fell on the 2 floor landing, 47 Sample Road.", "47 sample road"),
    ("Fall victim, 1 stair landing at 47 Sample Road.", "47 sample road"),
    ("Medevac, 60 stat flight landing at Sample Field, 47 Sample Road.", "47 sample road"),
    ("Male fell on the 2 floor landing.", ""),
    ("20 minutes until landing.", ""),
    ("Flight 1234 requesting priority landing.", ""),
    ("One stair landing, the man fell.", ""),
])
def test_a_landing_that_is_no_street(text, where):
    got = parse(text).location
    assert (got == where) if where else "landing" not in got
    assert not any("landing" in x for x in addresses(text))


# -- an address that contradicts the call's is another place -----------------------------------------------------------


@pytest.mark.parametrize("fed, where", [
    (FEED_AT, "1 Nowhere Avenue."),                      # the house number alone
    (FEED_AT, "1 Nowhere Landing."),
    (FEED_AT, "1 Specimen Landing."),                    # the same suffix too: still the number alone
    (FEED_AT, "47 Patternwood Way."),                    # a like street, another number
    (FEED_AT, "Patternwood Avenue."),                    # another suffix
    ("1 MYSTERY RD", "47 Mystery Road."),                # another number on an unlisted street
    ("1 PATTERNWOOD RD", "1 Patternwood Avenue."),
    (FEED_AT, "At the Port Chester Fire Headquarters. Activated alarm."),
    (FEED_AT, "At headquarters. Activated alarm."),
    (FEED_AT, "Activated alarm at the firehouse."),
    (FEED_AT, "At the station. Activated alarm."),
])
def test_a_contradicting_address_is_not_joined_by_its_requests(tmp_path, fed, where):
    rig = rig_of(tmp_path)
    units = ("901_Eng", "902_Twl", "903_Eng")
    a = county(rig, units=units, location=fed)
    p = paged(rig, f"{ASKED} {where}", dt=60)
    assert p != a and not joined(rig, a) and paging_on(rig) == p
    e = rig.cad.sources._asked(rig.cad.store.incident(a), {"location": fed, "units": list(units)},
                               parse(f"{ASKED} {where}").location, {"lines": [f"{ASKED} {where}"]})
    assert e is None


def test_an_address_that_agrees_still_joins(tmp_path):
    rig = rig_of(tmp_path)
    a = county(rig)
    assert paged(rig, f"{ASKED} 1 Patternwood Landing.", dt=60) == a and paging_on(rig) == a


@pytest.mark.parametrize("text, has", [
    ("Sample Towers, full response", "sample towers"),
    ("At Sample Towers, full response", "sample towers"),
    ("Sample Manor, full response. Person on the floor.", "sample manor"),
    ("Sample Towers, respond", "sample towers"),
    ("Sample Gardens, full assignment respond", "sample gardens"),
    ("At Sample Towers full response.", "sample towers"),
    ("Sample Towers full response.", "sample towers"),
])
def test_a_place_said_before_response_is_still_read(text, has):
    assert has in parse(text).location


def test_a_buildings_landing_is_no_address():
    assert not addresses("3 story building landing")


# -- a street's name misheard: everything else must say it is the same place --------------------------------------------


COURT = "58 PATTERNWOOD CT, Port Chester"
HEARD = "58 Wattlewick Court."                           # a street on no list, the county's number and suffix
LISTS = {**MAP, "port chester": ["Sampleford Ave", "Patternwood Ct", "Nowhere Ct"], "rye brook": ["Specimen Pl"]}


def on_court(n, where=HEARD, asked=ASKED, fed=COURT, dt=4.0, lag=0.0, lists=LISTS, first="call", units=CODES):
    """(the county's card, the page's card), the call at dt and the page lag later; or the page first."""
    src.set_streets(lists)
    if first == "call":
        a = county(n.rig, units, location=fed, dt=dt)
        n.look()
        p = paged(n.rig, say(asked, where), dt=dt + lag)
    else:
        p = paged(n.rig, say(asked, where))
        n.look()
        n.rig.at(dt)
        a = county(n.rig, units, location=fed, dt=dt)
    n.look()
    return a, p


@pytest.mark.parametrize("first", ["call", "page"])
def test_a_misheard_street_joins_when_all_else_agrees(tmp_path, first):
    n = Phones(tmp_path)
    a, p = on_court(n, dt=4 if first == "call" else 10, first=first)
    assert paging_on(n.rig) == a and any(" matched by: asked for " in x for x in feed_lines(n.rig, a))
    assert sounds(n.hub).count(True) == 1, titles(n.hub)


def test_a_misheard_street_joins_up_to_two_minutes_after(tmp_path):
    n = Phones(tmp_path)
    a, p = on_court(n, lag=110)
    assert p == a and paging_on(n.rig) == a


@pytest.mark.parametrize("first", ["call", "page"])
@pytest.mark.parametrize("case", [
    dict(where="58 Nowhere Court."),                                     # a real street, listed
    dict(where="58 Specimen Place.", fed="58 PATTERNWOOD PL, Port Chester",
         lists={**LISTS, "port chester": ["Patternwood Pl", "Specimen Pl"]}),
    dict(where="60 Wattlewick Court."),                                  # another number
    dict(where="58 Wattlewick Place."),                                  # another suffix
    dict(where="58 Wattlewick Court.", fed="58 PATTERNWOOD, Port Chester"),  # the county states none
    dict(lists={"port chester": LISTS["port chester"]}, fed="58 PATTERNWOOD CT, Rye Brook"),  # no list: not known
    dict(fed="58 PATTERNWOOD CT"),                                       # the call's town not known
    dict(asked="Sampletin, one engine."),                                # one rig
    dict(asked=ASKED + " Exampleridge, one engine."),                    # one not on the call
    dict(asked="Sampletin, one engine. Modelville, your rescue."),       # not that kind
])
def test_a_misheard_street_stays_apart_on_anything_less(tmp_path, case, first):
    n = Phones(tmp_path)
    a, p = on_court(n, dt=4 if first == "call" else 10, first=first, **case)
    assert p != a and not joined(n.rig, a) and paging_on(n.rig) == p       # (the house number may still nest it)


def test_a_misheard_street_heard_too_late_stays_apart(tmp_path):
    n = Phones(tmp_path)
    a, p = on_court(n, lag=130)
    assert p != a and not joined(n.rig, a) and paging_on(n.rig) == p


@pytest.mark.parametrize("first", ["call", "page"])
def test_a_listed_street_keeps_its_own_card_and_sound(tmp_path, first):
    n = Phones(tmp_path)
    a, p = on_court(n, where="58 Nowhere Court.", dt=4 if first == "call" else 10, first=first)
    n.own_alert(a, p)


def test_a_misheard_street_stays_apart_when_another_card_fits(tmp_path):
    n = Phones(tmp_path)
    src.set_streets(LISTS)
    feed_event(n.rig, "B1", "58 MODELTON CT, Port Chester", ("E9904",), typ="ALARM/RESD", dt=-600)
    a = county(n.rig, location=COURT, dt=4)
    n.look()
    p = paged(n.rig, say(ASKED, HEARD), dt=10)
    assert p != a and not joined(n.rig, a) and paging_on(n.rig) == p


@pytest.mark.parametrize("lists", [MAP, {}])
@pytest.mark.parametrize("where", ["Patternwood Avenue.", "On Patternwood Avenue."])
def test_another_suffix_is_no_street_tie(tmp_path, where, lists):
    n = Phones(tmp_path)
    src.set_streets(lists)
    a = county(n.rig)
    n.look()
    p = paged(n.rig, say("", where), dt=60)
    n.look()
    n.own_alert(a, p)


# -- ... but a name like a listed street's is that street, unless the evidence is strong ----------------------------------


NEAR = {**LISTS, "port chester": ["Sampleford Ave", "Patternwood Ct", "Nowhere Ct", "Modelton St"],
        "othertown": ["Farfield Pl"]}
OTHER_SUFFIX = ["58 Modelton Court.", "58 Sampleford Court.", "58 Farfield Court."]
TWO_DEPARTMENTS = dict(asked="Sampletin, one engine, your rescue. Modelville, one engine.", units=(*CODES, "901_Res"))


def apart(n, a, p):
    assert p != a and not joined(n.rig, a) and paging_on(n.rig) == p


@pytest.mark.parametrize("first", ["call", "page"])
@pytest.mark.parametrize("where", ["58 Nowere Court.", "58 Nowhear Court.", "58 Nowheres Court."])
def test_like_a_listed_street_of_the_same_suffix_never_joins(tmp_path, where, first):
    n = Phones(tmp_path)
    apart(n, *on_court(n, where=where, lists=NEAR, dt=4 if first == "call" else 10, first=first))


@pytest.mark.parametrize("first", ["call", "page"])
@pytest.mark.parametrize("where", OTHER_SUFFIX)
def test_like_a_listed_street_of_another_suffix_joins_on_strong_evidence(tmp_path, where, first):
    n = Phones(tmp_path)
    a, p = on_court(n, where=where, lists=NEAR, dt=4 if first == "call" else 10, first=first)
    assert paging_on(n.rig) == a and any(" matched by: asked for " in x for x in feed_lines(n.rig, a))
    assert sounds(n.hub).count(True) == 1, titles(n.hub)


@pytest.mark.parametrize("weak", [dict(asked="Sampletin, one engine. Modelville, one engine."), TWO_DEPARTMENTS,
                                  dict(lag=40.0)])
@pytest.mark.parametrize("where", OTHER_SUFFIX)
def test_like_a_listed_street_of_another_suffix_needs_all_of_it(tmp_path, where, weak):
    n = Phones(tmp_path)
    apart(n, *on_court(n, where=where, lists=NEAR, **weak))


@pytest.mark.parametrize("weak", [dict(asked="Sampletin, one engine. Modelville, one engine."), TWO_DEPARTMENTS,
                                  dict(lag=40.0)])
def test_like_no_listed_street_needs_no_more(tmp_path, weak):
    n = Phones(tmp_path)
    a, p = on_court(n, lists=NEAR, **weak)
    assert p == a and paging_on(n.rig) == a


@pytest.mark.parametrize("where", ["At the Alarm Company.", "At 22.", "Activated alarm at the Alarm Company."])
def test_an_at_clause_is_a_stated_place(tmp_path, where):
    n = Phones(tmp_path)
    a = county(n.rig)
    n.look()
    p = paged(n.rig, say(ASKED, where), dt=60)
    n.look()
    n.own_alert(a, p)
