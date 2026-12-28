import pytest

from sizeup.dispatch import parse
from sizeup.incidents import IncidentStore, Traffic

PAGE = ("Port Chester Fire Department, respond to an activated fire alarm. 209 West Chester Avenue, "
        "cross of Pearl Street, Port Chester. Time out 1432.")


def store(clock, town="Port Chester"):
    return IncidentStore({"Port Chester FD", "Rye Brook FD"},
                         geocode=lambda d: {"lat": 41.0025, "lon": -73.6669, "label": d.location,
                                            "kind": "address", "town": town, "confidence": 0.9},
                         clock=lambda: clock["t"])


def test_page_opens_repeat_merges_traffic_stays_loose_then_closes():
    clock = {"t": 1000.0}
    s = store(clock)
    inc = s.on_page("p1", ["Port Chester FD"], parse(PAGE))
    assert inc.incident_type == "Fire alarm" and inc.geo["lat"] == 41.0025 and inc.status == "active"
    clock["t"] += 40
    assert s.on_page("p2", ["Port Chester FD"], parse(PAGE)) is inc and inc.pages == ["p1", "p2"]
    clock["t"] += 60
    s.on_traffic(Traffic("t1", "Fire/EMS 15", clock["t"], clock["t"] + 3, "2391 on location, nothing showing"))
    assert inc.traffic == [] and [t.id for t in s.loose] == ["t1"]      # traffic files under no incident
    clock["t"] += 3700
    assert s.active() is None and inc.status == "closed"
    s.on_traffic(Traffic("t2", "FG1", clock["t"], clock["t"] + 2, "radio check"))
    assert [t["id"] for t in s.state()["loose_traffic"]] == ["t1", "t2"]


def test_traffic_after_a_page_is_loose_whatever_attach_says_and_shows_with_the_incident(tmp_path):
    clock = {"t": 1000.0}
    s = store(clock)
    inc = s.on_page("p1", ["Port Chester FD"], parse(PAGE))
    clock["t"] += 30
    s.on_traffic(Traffic("t1", "Fire/EMS 15", clock["t"], clock["t"] + 3, "on location"))
    s.on_traffic(Traffic("t2", "FG1", clock["t"] + 5, clock["t"] + 8, "command established"), attach=True)   # accepted, ignored
    assert inc.traffic == [] and [t.id for t in s.loose] == ["t1", "t2"]
    shown = s.state()                                    # what the monitor and the station merge: loose + incident
    assert [t["id"] for t in shown["loose_traffic"]] + [t["id"] for i in shown["incidents"] for t in i["traffic"]] == ["t1", "t2"]
    assert s.on_page("p2", ["Port Chester FD"], parse(PAGE)) is inc     # a repeat page still merges


def test_an_old_file_with_traffic_filed_under_an_incident_still_loads_and_is_found(tmp_path):
    import json
    path = tmp_path / "incidents.json"
    s = IncidentStore({"Port Chester FD"}, geocode=lambda d: None, clock=lambda: 1000.0, path=path)
    inc = s.on_page("p1", ["Port Chester FD"], parse(PAGE))
    inc.traffic.append(Traffic("old1", "Fire/EMS 15", 1010.0, 1013.0, "on location"))      # as an older version filed it
    s.save()
    assert json.loads(path.read_text())["incidents"][0]["traffic"][0]["id"] == "old1"
    again = IncidentStore({"Port Chester FD"}, geocode=lambda d: None, clock=lambda: 1100.0, path=path)
    assert [t.id for t in again.incidents[0].traffic] == ["old1"]
    assert again.retext("old1", "on location, nothing showing", "done")
    assert again.incidents[0].traffic[0].text == "on location, nothing showing"
    again.on_traffic(Traffic("old1", "Fire/EMS 15", 1010.0, 1013.0, "updated"))             # the same id: updated in place
    assert list(again.loose) == [] and again.incidents[0].traffic[0].text == "updated"


def test_only_our_tones_open_an_incident():
    # #80, 2026-10-13 16:02: a page with Fairview's tones at "34 Longdale Avenue" was taken as ours because the
    # geocoder weakly read the street as Port Chester's. Only PCFD's or Rye Brook's tones open one now.
    clock = {"t": 0.0}
    assert store(clock, town="Rye").on_page("p1", ["Rye FD"], parse("Rye fire department respond to a car fire Purchase Street")) is None
    s = store(clock)                                                             # every address is in Port Chester here
    assert s.on_page("p2", ["Fairview"], parse("Fairview, 34 Longdale Avenue, smoke in the building")) is None   # another department's tones
    assert s.on_page("p3", [], parse(PAGE)) is None                              # no tones decoded: not even "Port Chester Fire Department" in the voice
    assert s.on_page("p4", [], parse("60 Control, Engine 60, 75 Grasslands Road, party passed out")) is None   # a unit named: not enough
    assert s.on_page("p5", ["Port Chester FD"], parse(PAGE)) is not None         # our tones: ours
    elsewhere = store(clock, town="Valhalla")
    assert elsewhere.on_page("p6", ["Port Chester FD"], parse(PAGE)) is not None   # our tones: ours anywhere (mutual aid)
    assert elsewhere.on_page("p7", ["Rye Brook FD (est.)"], parse(PAGE)) is not None   # an estimated code still names them
    assert elsewhere.on_page("p8", ["Fairview (heard)", "Port Chester FD"], parse(PAGE)) is not None   # stacked with ours
    assert s.is_ours(["Fairview"]) is False and s.is_ours(["Port Chester FD (heard)"]) is True




# -- two pages, two addresses: two incidents (#1528) --------------------------------------------------------------------


def said(where: str, units: str = "Engine 61", kind: str = "an activated fire alarm"):
    return parse(f"Port Chester Fire Department, {units}, respond to {kind}. {where}.")


def two(first, second, gap: float = 40, **kw):
    """(the first page's incident, the second's) from a monitor that placed nothing."""
    s = IncidentStore({"Port Chester FD", "Rye Brook FD"}, geocode=lambda d: None, clock=lambda: 1000.0)
    a = s.on_page("p1", ["Port Chester FD"], first, at=1000.0)
    return a, s.on_page("p2", ["Port Chester FD"], second, at=1000.0 + gap)


@pytest.mark.parametrize("other", ["40 Olive Street", "410 Sample Road", "12 Sample Avenue", "88 Invented Avenue"])
@pytest.mark.parametrize("units", ["Engine 61", "Engine 63"])
def test_a_clearly_different_address_is_another_incident(other, units):
    a, b = two(said("12 Sample Road"), said(other, units), gap=8)        # however soon, whatever the rigs
    assert a is not b and b.location and a.location != b.location
    assert a.pages == ["p1"] and b.pages == ["p2"] and a.also == []
    assert b.near == (a.id if other in ("410 Sample Road", "12 Sample Avenue") else "")   # a number or name in common


def test_the_other_department_to_another_street_is_another_incident():
    s = store({"t": 0.0})
    a = s.on_page("p1", ["Port Chester FD"], said("12 Sample Road"))
    assert s.on_page("p2", ["Rye Brook FD"], said("40 Olive Street")) is not a


@pytest.mark.parametrize("other", ["14 Sample Road", "12 Simple Road", "212 Sample Road"])
def test_a_misheard_looking_address_with_the_same_rigs_joins_and_is_kept(other):
    a, b = two(said("12 Sample Road"), said(other))
    assert a is b and a.location.lower() == "12 sample road"
    assert [x["location"].lower() for x in a.also] == [other.lower()]


def test_a_misheard_looking_address_seconds_after_joins():
    a, b = two(said("12 Sample Road"), said("14 Sample Road", "Engine 61, Ladder 31", "a person trapped by a fire alarm"),
               gap=10)
    assert a is b


@pytest.mark.parametrize("gap", [8, 40])
def test_when_it_cannot_be_told_they_are_two_and_noted(gap):
    a, b = two(said("12 Sample Road"), said("14 Sample Road", "Engine 63"), gap=gap)    # other rigs: never joined
    assert a is not b and b.near == a.id


def test_other_words_and_rigs_later_cannot_be_told():
    a, b = two(said("12 Sample Road"),
               parse("Port Chester Fire Department, a fire alarm again, caller now says smoke in the basement at "
                     "14 Sample Road, use caution on arrival."), gap=90)
    assert a is not b and b.near == a.id


@pytest.mark.parametrize("again", ["12 Sample Road", "1212 Sample Road", "Sample Road"])
def test_the_same_address_said_again_still_merges(again):
    a, b = two(said("12 Sample Road"), said(again, "Engine 63"), gap=90)
    assert a is b and a.also == []


def test_a_repeat_joins_the_incident_it_repeats_not_the_newest():
    s = IncidentStore({"Port Chester FD"}, geocode=lambda d: None, clock=lambda: 1000.0)
    a = s.on_page("p1", ["Port Chester FD"], said("12 Sample Road"), at=1000)
    b = s.on_page("p2", ["Port Chester FD"], said("40 Olive Street"), at=1040)
    assert s.on_page("p3", ["Port Chester FD"], said("12 Sample Road"), at=1080) is a
    # no address: the newest, as before
    assert s.on_page("p4", ["Port Chester FD"], parse("Port Chester Fire Department, respond."), at=1120) is b


def test_a_page_read_again_stays_on_its_incident():
    s = IncidentStore({"Port Chester FD"}, geocode=lambda d: None, clock=lambda: 1000.0)
    a = s.on_page("p1", ["Port Chester FD"], said("12 Sample Road"), at=1000)
    assert s.on_page("p1", ["Port Chester FD"], said("40 Olive Street"), at=1000) is a
    assert [x["location"] for x in a.also] and len(s.incidents) == 1


# -- shapes seen on real pages (invented values) -------------------------------------------------------------------------


@pytest.mark.parametrize("first, second", [("1212 Quill Haven Street", "1212, 1212 Quillhaven Street"),
                                           ("1212 Quill Haven Street", "12 Quillhaven Street"),
                                           ("12 Quillhaven Street", "1212 Quill Haven Street")])
def test_a_doubled_number_and_a_name_in_one_word_or_two_is_one_address(first, second):
    s = store({"t": 0.0})
    a = s.on_page("p1", ["Port Chester FD"], said(first, "Engine 61"), at=1000)
    assert s.on_page("p2", ["Rye Brook FD"], said(second, "Ladder 30"), at=1044) is a and a.also == []


SCRAP = "Port Chester Rescue, at the scene, reported extrication. 999, 1200 hours."
HIGHWAY = ("Port Chester Fire Department added to the assignment, I 999 northbound 3.2 for a motor vehicle accident, "
           "reported extrication.")


@pytest.mark.parametrize("order", [(SCRAP, HIGHWAY), (HIGHWAY, SCRAP)])
def test_a_scrap_of_a_sentence_never_splits_a_call(order):
    first, second = (parse(t) for t in order)
    second.incident_type = first.incident_type = "Rescue"        # (both heard as one kind)
    assert {first.location, second.location} == {"the scene, reported extrication", "I-999 NB MM 3.2"}
    a, b = two(first, second, gap=88)
    assert a is b and b.near == ""
    assert [x["location"] for x in a.also] == (["I-999 NB MM 3.2"] if second.location.startswith("I-") else [])


def test_two_places_named_only_are_as_before():
    a, b = two(said("at the Sample Plaza"), said("at the Model School", "Engine 63"))
    assert a is b and a.also == []


def test_the_first_page_read_again_after_a_second_call_stays_on_its_own():
    s = store({"t": 0.0})
    a = s.on_page("p1", ["Port Chester FD"], said("12 Sample Road"), at=1000)
    b = s.on_page("p2", ["Port Chester FD"], said("40 Olive Street"), at=1040)
    again = s.on_page("p1", ["Port Chester FD"], said("12 Sample Road"), at=1000)
    assert again is a is not b and a.also == [] and len(s.incidents) == 2
