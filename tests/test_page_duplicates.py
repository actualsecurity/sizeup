"""One call, one card: a page against the county call it is, when speech-to-text garbles its address. Synthetic only:
made-up streets, numbers, places and units."""

from __future__ import annotations

import json
import sqlite3

import pytest

from sizeup.cad import pagenest
from sizeup.cad import sources as src
from sizeup.dispatch import parse
from sizeup.geo.gazetteer import SCHEMA, Gazetteer
from sizeup.geo.pagegeo import locate_page
from sizeup.incidents import IncidentStore
from tests.test_feed_place_name_pin import as_geocoder
from tests.test_full_department import R

PC, RB = "Port Chester", "Rye Brook"
STREETS = ["Sample Rd", "Other Rd", "Sample Ave", "First St", "N Second St", "S Sampel St", "Olive St", "West St",
           "Sample St", "Model St"]
pytestmark = pytest.mark.hand_dispatch_gate


@pytest.fixture(scope="module")
def gaz(tmp_path_factory):
    path = tmp_path_factory.mktemp("gaz") / "synthetic.sqlite"
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.execute("INSERT INTO meta VALUES ('sources', '[]')")
    for i, name in enumerate(STREETS, 1):
        db.execute("INSERT INTO streets VALUES (?,?,?)", (i, name.lower(), name))
        lat, lon = 41.0 + i * 0.004, -73.68
        for muni in (PC, RB):
            db.executemany("INSERT INTO addresses VALUES (?,?,?,?,?,?,?)",
                           [(i, n, "", muni, lat, lon + n * 0.000002, 1) for n in (2, 12, 40, 205, 281, 410, 430)])
            db.execute("INSERT INTO lines VALUES (?,?,?)", (i, muni, json.dumps([[lon, lat], [lon + 0.002, lat]])))
    db.execute("INSERT INTO intersections VALUES (?,?,?,?,?)", (1, 2, 41.004, -73.679, RB))
    db.commit()
    db.close()
    return Gazetteer(path)


class Dup(R):
    def __init__(self, tmp_path, gaz):
        super().__init__(tmp_path)
        self.cad.street_source = gaz.streets_by_town
        self.cad.geocoder = as_geocoder(gaz)
        self.monitor = IncidentStore(
            {"Port Chester FD", "Rye Brook FD"},
            geocode=lambda d, tones=(): locate_page(gaz, d.text, tones).as_geo())

    def page(self, text, pid="p1", depts=("Port Chester FD",)):
        return self.cad.from_monitor(self.monitor.on_page(pid, list(depts), parse(text), at=self.clock.t))

    def cards(self):
        """(cards on the board, the page's card when it is one of its own, how it is shown)."""
        return self.cad.store.q("SELECT * FROM incidents WHERE status IN ('queued', 'active')")

    def outcome(self, pid="p1"):
        """"joined", "nested" (in the county's card, with Merge) or "apart"."""
        call = self.iid()
        rep = self.cad.store.one("SELECT incident_id AS i FROM source_reports WHERE source = 'paging'")
        if rep["i"] == call:
            return "joined"
        m = self.cad.store.one("SELECT 1 AS x FROM page_merges WHERE card_id = ? AND into_id = ? AND nested = 1",
                               (rep["i"], call))
        full = self.cad.store.one("SELECT 1 AS x FROM page_full WHERE card_id = ?", (rep["i"],))
        return "nested" if m and not full else "apart"


@pytest.fixture
def rig(tmp_path, gaz, monkeypatch):
    monkeypatch.setattr(src, "STREETS", src.STREETS)
    return Dup(tmp_path, gaz)


def asking(rig):
    """PCFD dispatching: the matching rules ask. In 60 Control dispatching a page at a county call's place is that
    call's (#1665, tests/test_page_later.py)."""
    rig.cad.auto.set_mode("pcfd", "test")


def run(rig, county, text, depts, page_first=False, gap=40):
    if page_first:
        rig.page(text, depts=depts)
        rig.at(gap)
        rig.county(**county)
    else:
        rig.county(**county)
        rig.at(gap)
        rig.page(text, depts=depts)
    return rig.outcome()


A = (dict(units=("DPT266", "E14", "E64", "TL2", "R40"), location="12 SAMPLE RD : @SAMPLEFAIR COMPLEX RYE_BROOK",
          kind="INVEST/CO-NO"),
     "Rye Brook with engine 64 Tile Ladder 2 rescue 40 1212 Sample Road in the Samplfair Complex. Between Other Road "
     "and the Dead End, a CO investigation, no symptoms. Rye Brook with engine 64 Tile Ladder 2 rescue 40 1212 Sample "
     "Road in the Samplfair Complex, a CO investigation, no symptoms.", ("Rye Brook FD",))
D = (dict(units=("2393", "E14", "E59", "E60", "E63", "R30", "R41", "TL2", "DPT239A", "DPT266"),
          location=": @SLRR - SHORE BRANCH - SAMPLE BRIDGE - 1", kind="RESCUE"),
     " ".join(["6th Control Engine 59, Engine 63, Talata 2, Rescue 41, Port chester EMS, Rybrook Fire, Sampler Your "
               "Rescue. It's going to be on the Sample Line Railroad tracks in the area of Sample Street for a mail down "
               "on the tracks with body pain, requesting EMS and FD for lifting."] * 2),
     ("Port Chester FD", "Rye Brook FD"))
E = (dict(units=("DPT239", "E62", "E64", "TL2"), location="281 SAMPLE RD WHITE_PLAINS", kind="ALARM"),
     "6462 Tower 2 Rescue 41 281281 Sample Road, County Airport parking garage, commercial alarm",
     ("Port Chester FD",))
CASES = {"A": (A, "joined"), "D": (D, "nested"), "E": (E, "joined")}


@pytest.mark.parametrize("page_first", [False, True])
@pytest.mark.parametrize("case", list(CASES))
def test_one_call_one_card(rig, case, page_first):
    (county, text, depts), expected = CASES[case]
    assert run(rig, county, text, depts, page_first) == expected


# -- the opposite error: two calls never silently joined --------------------------------------------------------------


def call(rig, eid="A1", location="12 SAMPLE RD RYE_BROOK", kind="ALARM/COMM", units=("DPT266",)):
    rig.county(eid=eid, location=location, kind=kind, units=units)


def where(rig, pid="p1"):
    """(the county call the page is on or nested in, how), (None, "apart") for its own card."""
    rep = rig.cad.store.one("SELECT r.incident_id AS i FROM source_reports r WHERE r.source = 'paging'")["i"]
    for eid in ("A1", "B1"):
        r = rig.cad.store.one("SELECT 1 AS x FROM source_reports WHERE source = 'county' AND ref = ?", (eid,))
        if r is None:
            continue
        iid = rig.iid(eid)
        if rep == iid:
            return eid, "joined"
        nested = rig.cad.store.one("SELECT 1 AS x FROM page_merges WHERE card_id = ? AND into_id = ? AND nested = 1",
                                   (rep, iid))
        if nested and not rig.cad.store.one("SELECT 1 AS x FROM page_full WHERE card_id = ?", (rep,)):
            return eid, "nested"
    return None, "apart"


CORNER = "Rye Brook, engine 64, {said} between Other Road and the Dead End, a commercial alarm"
RBD = ("Rye Brook FD",)


def test_a_corner_reading_takes_the_number_said_on_that_call_only(rig):
    call(rig)
    rig.at(60)
    call(rig, eid="B1", location="40 SAMPLE RD RYE_BROOK")
    rig.at(30)
    rig.page(CORNER.format(said="4040 Sample Road"), depts=RBD)
    assert where(rig) == ("B1", "joined")


@pytest.mark.parametrize("said", ["4040 Sample Road", "1414 Sample Road", "1212 Olive Street"])
def test_same_cross_streets_another_address_never_joins(rig, said):
    call(rig)
    rig.at(60)
    rig.page(CORNER.format(said=said), depts=RBD)
    assert where(rig)[1] != "joined"


def test_two_calls_on_the_street_and_no_number_said(rig):
    call(rig)
    rig.at(60)
    call(rig, eid="B1", location="40 SAMPLE RD RYE_BROOK")
    rig.at(30)
    rig.page(CORNER.format(said="Sample Road"), depts=RBD)
    assert where(rig)[1] == "apart"


def test_the_corner_reading_never_reaches_a_neighbouring_towns_same_address(rig):
    county, text, depts = A
    rig.county(**dict(county, location="12 SAMPLE RD HARRISON : @SAMPLEFAIR COMPLEX"))
    rig.at(50)
    rig.page(text, depts=depts)
    assert where(rig)[1] != "joined"


def test_mutual_aid_elsewhere_with_the_same_rigs_never_joins(rig):
    call(rig, units=("E64", "TL2", "R40"))
    rig.at(60)
    rig.page("Engine 64, Tower Ladder 2, Rescue 40, mutual aid to the City of Yonkers, 40 Olive Street, commercial alarm",
             depts=RBD)
    assert where(rig)[1] != "joined"


@pytest.mark.parametrize("page_first", [False, True])
def test_a_direction_before_the_street_is_no_part_of_a_number(rig, page_first):
    """"1 N Sample St" is its own call: never in the calls at 120 and 150 N Sample St."""
    calls = [dict(eid=e, location=f"{n} N SAMPLE ST PORT_CHESTER", kind="ALARM/COMM", units=("E60",))
             for e, n in (("A1", "120"), ("B1", "150"))]
    text = "Engine 61, 1 N Sample Street, commercial alarm"
    if page_first:
        rig.page(text)
        rig.at(30)
    for c in calls:
        rig.county(**c)
    if not page_first:
        rig.at(40)
        rig.page(text)
    assert where(rig)[1] == "apart"


RIGS = "Engine 59, Engine 63, Tower Ladder 2, Rescue 41, {said} for a man down, requesting EMS"
BRIDGE = ": @SAMPLE LINE - SAMPLE BRIDGE - 1"
CREW = ("E59", "E60", "E63", "TL2", "R41")


def bridge(rig, eid="A1", location=BRIDGE, kind="RESCUE", units=CREW):
    call(rig, eid=eid, location=location, kind=kind, units=units)


def test_the_same_rigs_at_a_numbered_address_are_another_call(rig):
    bridge(rig)
    rig.at(60)
    rig.page(RIGS.format(said="12 Model Street"))
    assert where(rig)[1] == "apart"


def test_the_same_rigs_named_for_a_second_call_elsewhere_stay_apart(rig):
    call(rig, units=("E64", "TL2", "R40"))
    rig.at(60)
    rig.page("Engine 64, Tower Ladder 2, Rescue 40, 40 Model Street, commercial alarm", depts=RBD)
    assert where(rig)[1] == "apart"


@pytest.mark.parametrize("kw", [dict(location="12 SAMPLE AVE PORT_CHESTER"), dict(kind="ALARM/COMM"),
                                dict(units=("E59", "E63"))])
def test_the_units_tie_only_a_call_with_no_street_that_has_them_all(rig, kw):
    bridge(rig, **kw)
    rig.at(83)
    rig.page(RIGS.format(said="in the area of Sample Street"))
    assert where(rig)[1] == "apart"


def test_the_same_rigs_and_two_calls_without_a_street_stay_apart(rig):
    bridge(rig)
    rig.at(30)
    bridge(rig, eid="B1", location=": @SAMPLE LINE - OTHER BRIDGE - 2")
    rig.at(60)
    rig.page(RIGS.format(said="in the area of Sample Street"))
    assert where(rig)[1] == "apart"


@pytest.mark.parametrize("said", ["brush fire", "Sample Brush Fire", "Rybrook, house fire"])
def test_a_fire_said_is_still_another_call(rig, said):
    bridge(rig)
    rig.at(83)
    rig.page(RIGS.format(said=f"{said}, in the area of Sample Street"))
    assert where(rig)[1] == "apart"


@pytest.mark.parametrize("said, expected", [("", "nested"), ("Rybrook Fire, ", "apart")])
def test_a_call_with_a_street_keeps_the_word_check_as_it_was(rig, said, expected):
    bridge(rig, location="12 SAMPLE ST : @BRIDGEWORKS PORT_CHESTER", kind="ALARM/COMM", units=("E60",))
    rig.at(60)
    rig.page(f"Engine 59, {said}at the Bridgeworks, commercial alarm")
    assert where(rig)[1] == expected


def test_a_mayday_is_never_nested_by_the_units(rig):
    bridge(rig)
    rig.at(83)
    rig.page(RIGS.format(said="mayday, firefighter down in the area of Sample Street"))
    assert where(rig)[1] == "apart"


def test_the_airport_named_is_a_place_and_other_rigs_only_nest(rig):
    asking(rig)
    call(rig, location="281 SAMPLE RD WHITE_PLAINS", kind="ALARM", units=("E60", "L31"))
    rig.at(40)
    rig.page("Engine 61, Rescue 41, 281281 Sample Road, County Airport parking garage, commercial alarm")
    assert where(rig) == ("A1", "nested")


def test_tower_2_is_tower_ladder_2_only_without_a_tower_2(monkeypatch):
    monkeypatch.setattr(src, "APPARATUS", {"TL2", "L31"})
    assert src.tower_ladder(["Tower 2", "Ladder 2", "Ladder 31"]) == ["TL2", "TL2", "Ladder 31"]
    assert not src.units_match(["Tower 2"], ["TL2"])                  # never by itself
    monkeypatch.setattr(src, "APPARATUS", {"TL2", "L2"})
    assert src.tower_ladder(["Ladder 2"]) == ["Ladder 2"]


# -- units alone, another number or another emergency ------------------------------------------------------------------


def both(rig, county, text, page_first, depts=("Port Chester FD",), gap=60):
    """(the county call's and the page's outcome, whether a merge is offered). Page first, the county's next report
    follows (its units changed): the sweep that may take the page's card."""
    out = run(rig, county, text, depts, page_first, gap)
    if page_first:
        rig.at(10)
        rig.change_(units=(*county["units"], "E62"))
        out = rig.outcome()
    offered = rig.cad.store.one("SELECT 1 AS x FROM page_merges") is not None
    return out, offered


HOUSE = dict(location="12 SAMPLE RD PORT_CHESTER", kind="ALARM/COMM", units=("E60", "R41", "TL2"))
CREW3 = "Engine 60, Rescue 41, Tower 2, "
ORDERS = pytest.mark.parametrize("page_first", [False, True])


@ORDERS
@pytest.mark.parametrize("tower", ["Tower 2", "Tower Ladder 2", "Ladder 2"])
@pytest.mark.parametrize("said", ["40 Sample Road, cardiac arrest", "40 Sample Road, kitchen fire",
                                  "410 Sample Road, Sample Towers, odor of gas", "Sample Road, cardiac arrest",
                                  "40 Sample Road, apartment 3, kitchen fire"])
def test_another_emergency_on_the_same_rigs_stays_apart(rig, said, tower, page_first):
    asking(rig)
    assert both(rig, HOUSE, CREW3.replace("Tower 2", tower) + said, page_first)[0] == "apart"    # a Merge at most


@ORDERS
@pytest.mark.parametrize("said", ["205 Sample Road, water condition", "40 Sample Road, commercial alarm"])
def test_another_number_said_is_offered_never_joined(rig, said, page_first):
    out, offered = both(rig, HOUSE, CREW3.replace("Tower 2", "Tower Ladder 2") + said, page_first)
    assert out != "joined" and offered


@ORDERS
def test_a_cover_assignment_with_another_towns_ladder_never_joins(rig, page_first):
    said = "cover assignment with Harrison Ladder 2, 40 Sample Road, commercial alarm"
    assert both(rig, HOUSE, CREW3.replace("Tower 2, ", "") + said, page_first)[0] != "joined"


@ORDERS
@pytest.mark.parametrize("number", ["1212", "120", "Sample"])
def test_a_garbled_number_still_joins_on_the_units(rig, number, page_first):
    said = "Sample Road" if number == "Sample" else f"{number} Sample Road"
    crew = CREW3.replace("Tower 2", "Tower Ladder 2")
    text = f"Port Chester Fire, Port Chester EMS, {crew}{said}, commercial alarm"
    assert both(rig, HOUSE, text, page_first)[0] == "joined"


def test_another_towns_or_a_buildings_tower_2_is_not_ours(monkeypatch, rig):
    monkeypatch.setattr(src, "APPARATUS", {"TL2"})
    rig.cad.sources._towns()
    data = dict(towns=["Port Chester"])
    for line in ("Harrison Ladder 2, 12 Sample Road", "Sample Towers, Tower 2, odor of gas"):
        unit = "Ladder 2" if "Ladder" in line else "Tower 2"
        assert src.tower_ladder([unit], dict(data, lines=[line])) == [unit]
    assert src.tower_ladder(["Tower 2"], dict(data, lines=["Port Chester Tower 2"])) == ["TL2"]


# -- the units tie says the place's name --------------------------------------------------------------------------------


MALL = dict(location=": @SAMPLE MALL", kind="ALARM/COMM", units=CREW)


@ORDERS
@pytest.mark.parametrize("said", [
    "Olive Street, cardiac arrest", "Olive Street, male stabbed", "Olive Street, male shot",
    "Olive Street, overdose, not breathing", "Olive Street", "Sample Line Railroad, male stabbed",
    "Sample Line Railroad, man down, cardiac arrest"])
def test_the_units_tie_never_takes_another_emergency(rig, said, page_first):
    county = dict(location=": @SLRR - SIGNAL BRIDGE - 1", kind="RESCUE", units=CREW)
    text = f"Engine 59, Engine 63, Tower Ladder 2, Rescue 41, {said}"
    assert both(rig, county, text, page_first)[0] == "apart"


@ORDERS
@pytest.mark.parametrize("said, expected", [("Olive Street, commercial alarm", "apart"),
                                            ("Sample Mall, commercial alarm", "nested"),
                                            ("Sample Mall, male down", "apart")])
def test_a_call_with_no_street_needs_its_name_said(rig, said, expected, page_first):
    asking(rig)
    text = f"Engine 59, Engine 63, Tower Ladder 2, Rescue 41, {said}"
    assert both(rig, MALL, text, page_first)[0] == expected


@ORDERS
@pytest.mark.parametrize("said, expected", [
    ("Sample Line Railroad for a man down with body pain, requesting EMS", "nested"),
    ("Sample Line Railroad for a man down with chest pain", "apart"),
    ("Sample Line Railroad for a man with body pain", "apart"),                   # nobody down
    ("Sample Line Railroad for a man with back pain", "apart"),
    ("Sample Line Railroad for a man down, another with back pain", "apart"),     # pain in another phrase
    ("Sample Line Railroad for a man down with body pain, not breathing", "apart"),
    ("Sample Line Railroad for a man down with body pain and bleeding", "apart"),
    ("Olive Street for a man down with body pain", "apart"),                      # the line not said
])
def test_pain_is_the_rescues_own_word_only_beside_a_person_down(rig, said, expected, page_first):
    county = dict(location=": @SLRR - SIGNAL BRIDGE - 1", kind="RESCUE", units=CREW)
    text = f"Engine 59, Engine 63, Tower Ladder 2, Rescue 41, {said}"
    assert both(rig, county, text, page_first)[0] == expected


@ORDERS
def test_pain_beside_a_person_down_is_no_word_of_an_alarm(rig, page_first):
    asking(rig)
    text = "Engine 59, Engine 63, Tower Ladder 2, Rescue 41, Sample Mall for a man down with body pain"
    assert both(rig, MALL, text, page_first)[0] == "apart"


# -- the airport and parking ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("said, kind", [("commercial alarm", ("", "")),
                                        ("commercial alarm, jet with hot brakes", ("AIRPORT", ""))])
def test_an_aircraft_named_keeps_the_airport_type(said, kind):
    data = dict(f=dict(type="AIRPORT", subtype="", type_note="airport named on the page: alert level not stated"),
                type_heard="Fire alarm", lines=[f"Tower 2, 281 Sample Road, County Airport, {said}"])
    assert src.page_kind(data) == kind


@ORDERS
def test_a_jet_at_the_airport_is_not_the_buildings_alarm(rig, page_first):
    asking(rig)
    county = dict(location="281 SAMPLE RD WHITE_PLAINS", kind="ALARM", units=("E60", "L31"))
    text = "Engine 61, Rescue 41, 281 Sample Road, County Airport, commercial alarm, jet with hot brakes"
    assert both(rig, county, text, page_first)[0] == "apart"


@pytest.mark.parametrize("said, heard", [("outlet parking", "electrical"), ("airport parking garage", ""),
                                         ("the parking lot", ""), ("parking", "electrical")])
def test_parking_is_plain_only_as_a_garage_or_lot(said, heard):
    assert pagenest.emergency(f"Engine 60, {said}, commercial alarm", "ALARM", "", lambda u: True) == heard


@ORDERS
def test_outlet_parking_is_not_nested_as_plain_words(rig, page_first):
    asking(rig)
    text = "Engine 59, Engine 63, Tower Ladder 2, Rescue 41, Sample Mall, outlet parking, commercial alarm"
    assert both(rig, MALL, text, page_first)[0] == "apart"


@ORDERS
@pytest.mark.parametrize("said, joins", [("cardiac arrest", False), ("kitchen fire", True), ("gas leak", True)])
def test_a_call_of_unknown_type_is_still_kept_from_a_patient(rig, said, joins, page_first):
    asking(rig)
    crew = CREW3.replace("Tower 2", "Tower Ladder 2")
    out = both(rig, dict(HOUSE, kind="ODOR/OUTSIDE"), f"{crew}Sample Road, {said}", page_first)[0]
    assert (out == "joined") is joins


# -- one call, more detail: only a phrase plainly another call keeps it from joining --------------------------------------

FULL = "Port Chester Fire, Engine 60, Rescue 41, Tower Ladder 2, "


def at410(kind):
    return dict(location="410 SAMPLE RD PORT_CHESTER", kind=kind, units=("E60", "R41", "TL2"))


@ORDERS
@pytest.mark.parametrize("kind, said", [
    ("STRU", "smoke showing, kitchen fire"), ("ALARM/COMM", "commercial alarm, nothing showing"),
    ("ALARM/COMM", "no smoke or fire"), ("ALARM/COMM", "burnt food"), ("ALARM/COMM", "smoke from cooking"),
    ("ALARM/COMM", "EMS is on scene"), ("ALARM/COMM", "panel showing trouble, electrical"),
    ("ALARM/COMM", "elevator alarm activation"), ("RESCUE", "people stuck in the elevator"),
    ("HAZARD/GAS", "gas line struck, odor of gas"), ("HAZARD/WIRES", "wires down, pole on fire"),
    ("HAZARD/TREE", "tree down, wires down"), ("MVA", "car accident, fluids leaking"),
    ("INVEST/CO-YES", "resident feeling sick"), ("INVEST/CO-NO", "ambulance is responding")])
def test_the_same_call_with_more_detail_joins(rig, kind, said, page_first):
    assert both(rig, at410(kind), f"{FULL}Sample Road, {said}", page_first)[0] == "joined"


@ORDERS
def test_a_digit_lost_still_joins(rig, page_first):
    assert both(rig, at410("STRU"), f"{FULL}40 Sample Road, smoke showing", page_first)[0] == "joined"


@pytest.mark.parametrize("said", [
    "cardiac arrest", "party not breathing", "male unconscious", "female unresponsive", "male stabbed", "a stabbing",
    "male shot", "party has been shot", "shots fired", "shooting", "a shooting", "overdose", "drowning", "childbirth", "motor vehicle accident", "car accident", "MVA"])
def test_a_phrase_plainly_another_call(said):
    assert pagenest.another_call([f"Engine 60, Sample Road, {said}"], "ALARM", "COMM")


@pytest.mark.parametrize("said, typ", [
    ("no one unconscious", "ALARM"), ("not shot", "ALARM"), ("negative overdose", "ALARM"), ("flames shooting", "STRU"),
    ("cardiac arrest", "ALS"), ("male shot", "BLS"), ("drowning", "RESCUE"), ("car accident", "MVA"),
    ("kitchen fire, smoke, odor of gas, wires down, stuck in the elevator, EMS on scene", "ALARM"),
    ("flames are shooting from the roof", "STRU"), ("water shooting out of a pipe", "SERVICE"), ("transformer shooting sparks", "HAZARD"),
    ("sprinkler head shot off", "ALARM"), ("cross of Shot Rock Road", "ALARM"), ("no one is unresponsive", "INVEST"),
    ("no one was shot", "ALARM"), ("nobody unconscious", "INVEST"), ("alarm panel unresponsive", "ALARM"),
    ("prior MVA", "ALARM"), ("victim unconscious", "STRU"), ("occupant unresponsive", "RESCUE"),
    ("car accident, wires down", "HAZARD"), ("car accident, car on fire", "MVF"), ("MVA with entrapment", "RESCUE"),
    ("car accident, vehicle into the building", "STRU")])
def test_a_phrase_negated_covered_or_not_listed(said, typ):
    assert not pagenest.another_call([f"Engine 60, Sample Road, {said}"], typ, "")


def test_a_patient_belongs_to_a_carbon_monoxide_call_not_to_a_plain_alarm():
    said = ["Engine 60, Sample Road, one unconscious"]
    assert not pagenest.another_call(said, "INVEST", "CO-YES") and not pagenest.another_call(said, "ALARM", "CO-COMM")
    assert pagenest.another_call(said, "ALARM", "COMM") and pagenest.another_call(said, "SERVICE", "")
