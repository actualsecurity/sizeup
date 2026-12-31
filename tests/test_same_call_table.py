"""Every way the hub decides "are these two reports one call?", as it answers today (#1528, step 1). The deciding is
about to move into one function: this table is what proves nothing changed. No answer here is a wish. Where the orders,
paths or dispatch modes of one pair answer differently, the row says which (but=says(...)) and is a disagreement to
settle later (tests/samecall.py paths(), afterwards() for what each path is called; :closed is only joined or apart).

Outcomes: joined (one event), nested (the page shown inside the call's card), offered (its own card with "Merge
into"), noted (its own card, "possibly the same" on both timelines), new (two events, nothing said), none (one report
is on no event: a phone ring no call answered). Synthetic only: made-up streets, numbers, places, units and ids."""

from __future__ import annotations

import pytest

from sizeup.cad import sources as src
from tests.samecall import MINUTE, MODES, County, Page, Radio, Ring, Row, afterwards, outcomes, paths
from tests.test_airport_watch import ALERT2, PAGE2
from tests.test_page_duplicates import A, gaz  # noqa: F401 - a corner reading; the made-up street map

pytestmark = pytest.mark.hand_dispatch_gate

AT, RB_AT = "12 SAMPLE RD PORT_CHESTER", "12 SAMPLE RD RYE_BROOK"
PLAZA = "12 SAMPLE RD PORT_CHESTER : @SAMPLE PLAZA"
UNITS = ("E62", "E64")


def c(where: str = AT, kind: str = "ALARM/COMM", units=UNITS, eid: str = "", ago: float = 0,
      **extra) -> County:
    return County(where, kind, units, eid, tuple(extra.items()), ago)


def pg(where: str, what: str = "a fire alarm", units: str = "Engine 62, Engine 64", to: str = "pc") -> Page:
    dept = {"pc": "Port Chester", "rb": "Rye Brook"}[to]
    return Page(f"{dept} Fire Department, {units}, respond to {what}, {where}.", to)


def says(**answers: str) -> dict:
    """{"<mode> <path>": outcome} from outcome="paths that answer it": a path of 60 Control mode, or pcfd:<path>."""
    return {(f"pcfd {p[5:]}" if p.startswith("pcfd:") else f"60control {p}"): word
            for word, listed in answers.items() for p in listed.split()}


CALL, PAGE = c(), pg("12 Sample Road")
TOWN_PC, TOWN_RB = c(AT), c(RB_AT)
AIR_CALL = County("WESTCHESTER COUNTY AIRPORT", "AIRPORT ALERT 2", ("E64",))
AIR_PAGE, DECLARED = Page(PAGE2), Radio(ALERT2)

# 60 Control dispatching (#1665): the county still lists a call at the page's place, so the page is that call's. These are
# the paths where the page comes second (page first then county, and PCFD dispatching, answer as before)
HERE = "ab ab:changed ab:closed ab:partial ba:repeat"

ROWS = [
    # -- one call, said two ways
    Row("same_address", "the plain case: the county's address and the page's words for it", CALL, PAGE, "joined"),
    Row("same_address_suffix_said_long", "Road for RD, an apartment on one side", c("12 SAMPLE RD APT 2 PORT_CHESTER"),
        c("12 SAMPLE ROAD PORT_CHESTER"), "noted",
        but=says(new="ab:update ba:update")),
    Row("same_address_cross_street_said", "the page adds its cross street", CALL,
        pg("12 Sample Road, cross of Other Road"), "joined"),
    Row("same_address_no_units_shared", "the page names other rigs than the county lists", c(units=("E60",)),
        pg("12 Sample Road", units="Engine 63"), "joined"),
    Row("same_address_no_units_listed", "the county's first report lists only the department", c(units=("DPT239",)), PAGE,
        "joined"),
    Row("same_address_other_kind", "the page's type disagrees with the county's", CALL,
        pg("12 Sample Road", what="a brush fire"), "joined"),
    Row("same_address_other_kind_no_units_shared", "another type and other rigs at the number", c(units=("E60",)),
        pg("12 Sample Road", what="a brush fire", units="Engine 63"), "noted",
        but=says(new="ba:update", joined=HERE)),        # (60 Control: the same address, whatever the type)
    # -- range, doubled and misheard numbers and streets
    Row("range_vs_number", "the county gives a range, the page one number in it", c("10-14 SAMPLE RD PORT_CHESTER"), PAGE,
        "joined"),
    Row("range_vs_number_county_twice", "two county ids, a range and a number in it", c("10-14 SAMPLE RD PORT_CHESTER"),
        CALL, "noted",
        but=says(new="ab:update ba:update")),
    # -- a direction: before the name and after the type are one street's two writings
    Row("direction_after_county_before_page", "the county writes it after the type, the page before the name",
        c("12 INSTANCE ST N PORT_CHESTER"), pg("12 North Instance Street"), "joined"),
    Row("direction_before_county_after_page", "the other way round",
        c("12 N INSTANCE ST PORT_CHESTER"), pg("12 Instance Street North"), "joined"),
    Row("direction_only_page_after", "the county leaves the direction out",
        c("12 INSTANCE ST PORT_CHESTER"), pg("12 Instance Street North"), "joined"),
    Row("direction_only_county_after", "the page leaves the direction out",
        c("12 INSTANCE ST N PORT_CHESTER"), pg("12 Instance Street"), "joined"),
    Row("direction_opposite_after", "North and South after the type",
        c("12 INSTANCE ST N PORT_CHESTER"), pg("12 Instance Street South"), "nested",
        but=says(noted="ab:partial", new="ba:update")),
    Row("direction_opposite_either_end", "North before the name, South after the type",
        c("12 N INSTANCE ST PORT_CHESTER"), pg("12 Instance Street South"), "nested",
        but=says(noted="ab:partial", new="ba:update")),
    Row("number_doubled", "speech-to-text writes the house number twice", CALL, pg("1212 Sample Road"), "joined"),
    Row("number_misheard", "another house number on the street, the same rigs", CALL, pg("14 Sample Road"), "noted",
        but=says(new="ba:update", joined=HERE)),        # (60 Control: close by, one kind, its rigs on the call)
    Row("number_far_off", "a number far along the street: another house", CALL, pg("410 Sample Road"), "noted",
        but=says(new="ba:update")),
    Row("street_misheard", "a street on no list, one letter off", CALL, pg("12 Sampler Road"), "joined"),
    Row("street_misheard_no_units_shared", "the same, and nothing else to go on", c(units=("E60",)),
        pg("12 Sampler Road", units="Engine 63"), "nested",
        but=says(offered="ab:partial ba:update")),
    Row("street_other_suffix", "Sample Ave is not Sample Rd", CALL, pg("12 Sample Avenue"), "noted",
        but=says(new="ba:update")),
    # -- the same building under other words
    Row("building_other_address", "one named building, the county's number and the page's other street", c(PLAZA),
        pg("40 Other Road, Sample Plaza"), "noted",
        but=says(new="ba:update")),
    Row("building_other_address_county_twice", "the same, both from the county", c(PLAZA),
        c("40 OTHER RD PORT_CHESTER : @SAMPLE PLAZA"), "new"),
    Row("county_corner_page_number", "the county gives the corner, the page a number on it",
        c("SAMPLE RD & OTHER RD PORT_CHESTER"), PAGE, "noted",
        but=says(new="ba:update")),
    Row("county_number_page_corner", "the page gives only the corner", CALL,
        pg("Sample Road and Other Road"), "noted",
        but=says(new="ba:update")),
    Row("county_street_only", "the county gives the street with no number", c("SAMPLE RD PORT_CHESTER"), PAGE, "joined"),
    Row("county_street_only_two_ids", "a street alone and a number on it, both from the county",
        c("SAMPLE RD PORT_CHESTER"), CALL, "new"),
    Row("place_name_only", "neither says more than the place's name", c("@SAMPLE PLAZA PORT_CHESTER"),
        pg("at the Sample Plaza"), "noted",
        but=says(new="ba:update", joined=HERE)),        # (60 Control: the same named place)
    Row("place_name_against_address", "the county has number and name, the page the name", c(PLAZA),
        pg("at the Sample Plaza"), "noted",
        but=says(new="ba:update", joined=HERE)),        # (60 Control: the same named place)
    Row("highway_marker", "a highway call by its mile marker", c("I-999 SB MM 12.6 PORT_CHESTER"),
        pg("I 999 southbound mile marker 12.6"), "joined"),
    # -- the two towns
    Row("two_towns_one_call", "our two towns each run the one call under their own id", TOWN_PC, TOWN_RB, "joined",
        but=says(new="ab:update ba:update pcfd:ab pcfd:ba")),
    Row("two_towns_no_units_shared", "the same, each town listing its own rigs", c(AT, units=("E62",)),
        c(RB_AT, units=("E64",)), "noted",
        but=says(new="ab:update ba:update pcfd:ab pcfd:ba")),
    Row("two_towns_other_kind", "one number in both towns, two kinds of call", TOWN_PC, c(RB_AT, "BRUSH FIRE"), "new"),
    Row("two_towns_eight_minutes", "the second town's run is listed 8 min later", TOWN_PC, TOWN_RB, "joined",
        gap=8 * MINUTE,
        but=says(new="ab:update ba:update pcfd:ab pcfd:ba")),
    Row("two_towns_twelve_minutes", "and 12 min later", TOWN_PC, TOWN_RB, "new", gap=12 * MINUTE),
    Row("page_for_our_other_town", "the county's town is Rye Brook, the tones are Port Chester's", TOWN_RB, PAGE, "joined",
        but=says(noted="ba pcfd:ba")),
    # -- another town, mutual aid, an unknown town
    Row("mutual_aid_shared_rigs", "our rigs sent to another city while our own call runs", CALL,
        pg("40 Olive Street", what="mutual aid to the City of Yonkers, a fire alarm"), "noted",
        but=says(new="ba:update")),
    Row("mutual_aid_same_address", "mutual aid page whose address reads as our open call's", CALL,
        pg("12 Sample Road", what="mutual aid to the City of Yonkers, a fire alarm"), "joined"),
    Row("mutual_aid_county_events", "the county's two events: ours, and another city's with our rigs", CALL,
        c("40 OLIVE ST YONKERS"), "new"),
    Row("other_town_same_address", "the same number and street in a neighbouring town", CALL,
        c("12 SAMPLE RD HARRISON"), "new",
        but=says(noted="ba pcfd:ba")),
    Row("unknown_town", "a town on no list", CALL, c("12 SAMPLE RD NOWHEREVILLE"), "noted",
        but=says(new="ab:update ba:update")),
    Row("unknown_town_page", "the county's town is on no list, then our page",
        c("12 SAMPLE RD NOWHEREVILLE"), PAGE, "joined"),
    Row("other_town_page", "the county's call is in a neighbouring town, our page says no town",
        c("12 SAMPLE RD HARRISON"), PAGE, "noted",
        but=says(joined="ab:changed ab:closed ba ba:changed ba:closed ba:update ba:repeat "
                        "pcfd:ab:changed pcfd:ab:closed pcfd:ba pcfd:ba:changed pcfd:ba:closed")),
    # -- the same rigs, another address: two calls
    Row("same_rigs_other_address", "a page for another street: never hidden in the open call", CALL,
        pg("40 Olive Street"), "noted",
        but=says(new="ba:update")),
    Row("same_rigs_other_address_county", "two county events", CALL, c("40 OLIVE ST PORT_CHESTER"), "new"),
    Row("same_rigs_other_address_pages", "two pages 40 s apart, one kind of call, two streets", PAGE,
        pg("40 Olive Street"), "new"),
    Row("other_rigs_other_address_pages", "two pages, other rigs, other street", pg("12 Sample Road", units="Engine 60"),
        pg("40 Olive Street", units="Engine 63"), "new"),
    Row("other_kind_other_address_pages", "two pages of two kinds", PAGE,
        pg("40 Olive Street", what="a brush fire"), "new"),
    Row("same_rigs_same_street_pages", "two pages, two numbers on one street", PAGE, pg("410 Sample Road"), "noted",
        but=says(new="ab:restart ba:restart")),
    Row("two_departments_pages", "Port Chester paged, then Rye Brook to another street, one kind of call", PAGE,
        pg("40 Olive Street", units="Engine 64", to="rb"), "new"),
    # -- two real calls in one building
    Row("one_building_two_kinds", "an alarm, then a rescue at the same number with other rigs", c(units=("E62",)),
        c(kind="RESCUE", units=("R40",)), "noted",
        but=says(new="ab:update ba:update")),
    Row("one_building_two_kinds_page", "an alarm, then a page for a person trapped there", c(units=("E62",)),
        pg("12 Sample Road", what="a person trapped in an elevator", units="Rescue 40"), "offered",
        but=says(joined=HERE)),                         # (60 Control: the same address, whatever the type)
    Row("one_building_same_kind_other_rigs", "two alarms, two ids, no rig on both", c(units=("E62",)),
        c(units=("E64",)), "noted",
        but=says(new="ab:update ba:update")),
    Row("one_building_second_alarm_later", "the same building alarms again 8 min on", CALL, CALL, "noted", gap=8 * MINUTE,
        but=says(new="ab:update ba:update")),
    Row("one_building_two_county_ids", "two ids for one address and kind 40 s apart", CALL, CALL, "noted",
        but=says(new="ab:update ba:update")),
    Row("county_redispatch", "the county runs one event again under a suffixed id", c(eid="F0000001"),
        c(eid="F0000001-2"), "joined"),
    Row("county_merged_events", "the county folds one of its events into another", c(eid="A1"),
        c(eid="B1", aliases=("A1",)), "joined", swap=False),
    Row("corner_read_number_said", "the page reads as the cross streets, and says the number in its words",
        County(A[0]["location"], A[0]["kind"], A[0]["units"]), Page(A[1], "rb"), "joined"),
    # -- how late
    Row("page_6_min_after_dispatch", "past the 5-minute join window", CALL, PAGE, "offered", gap=6 * MINUTE,
        but=says(joined="ba ba:changed ba:closed pcfd:ba pcfd:ba:changed pcfd:ba:closed", new="ba:update")),
    Row("page_12_min_after_dispatch", "past the scorer's window", CALL, PAGE, "noted", gap=12 * MINUTE,
        but=says(joined="pcfd:ba pcfd:ba:changed pcfd:ba:closed ba ba:changed ba:closed", new="ba:update")),
    Row("page_25_min_after_dispatch", "past the match window", CALL, PAGE, "new", gap=25 * MINUTE),
    Row("county_event_older_than_the_page", "an event the county dispatched 8 min before, listed only now",
        c(ago=8 * MINUTE), PAGE, "offered",
        but=says(noted="ba ba:changed pcfd:ba pcfd:ba:changed", new="ba:update",
                 joined=HERE)),                         # (60 Control: however long the call has run)
    # -- page then page
    Row("page_repeated", "60 Control says it again", PAGE, PAGE, "joined",
        but=says(noted="ab:restart ba:restart")),
    Row("page_repeated_6_min", "the same words 6 min later", PAGE, PAGE, "noted", gap=6 * MINUTE),
    Row("page_then_other_kind", "the same number, then another emergency there", PAGE,
        pg("12 Sample Road", what="a person trapped in an elevator", units="Rescue 40"), "joined",
        but=says(noted="ab:restart ba:restart")),
    # -- a finished call
    Row("closed_then_page_soon", "the county closed the call; a page airs after that", CALL, PAGE, "new", gap=3 * MINUTE,
        close=2 * MINUTE, swap=False),
    Row("closed_then_page_later", "and one 15 min on", CALL, PAGE, "new", gap=15 * MINUTE, close=2 * MINUTE, swap=False),
    Row("page_aired_before_close_heard_after", "the call's own page, processed after it closed", CALL, PAGE, "joined",
        gap=4 * MINUTE, close=2 * MINUTE, aired=40, swap=False),
    Row("closed_then_county_soon", "a new county id at the address just after the close", CALL, CALL, "new",
        gap=3 * MINUTE, close=2 * MINUTE, swap=False),
    Row("closed_then_county_later", "and one 15 min on", CALL, CALL, "new", gap=15 * MINUTE, close=2 * MINUTE, swap=False),
    # -- the airport
    Row("airport_alert_and_county", "60 Control declares an alert on the radio; the county lists it", DECLARED, AIR_CALL,
        "joined", gap=60),
    Row("airport_alert_and_page", "the declaration and the page", DECLARED, AIR_PAGE, "joined", gap=60),
    Row("airport_county_and_page", "the county's event and the page, no declaration", AIR_CALL, AIR_PAGE, "joined"),
    Row("airport_alert_and_ems_at_terminal", "a medical call at the airport is not the aircraft", DECLARED,
        County("WESTCHESTER COUNTY AIRPORT", "RESCUE", ("R40",)), "new", gap=60),
    Row("airport_alert_and_county_15_min", "the county lists the alert 15 min late", DECLARED, AIR_CALL, "joined",
        gap=15 * MINUTE),
    Row("airport_alert_and_page_15_min", "the page 15 min after the declaration", DECLARED, AIR_PAGE, "joined",
        gap=15 * MINUTE),
    # -- the station phone (no address: by time alone)
    Row("ring_and_page", "the station phone rings for the call the page says", Ring(), PAGE, "joined"),
    Row("ring_and_county", "and for the county's", Ring(), CALL, "joined"),
    Row("ring_5_min_and_county", "the call shows up 5 min after the ring", Ring(), CALL, "joined", gap=5 * MINUTE,
        but=says(none="ba pcfd:ba")),
    Row("ring_closed_call", "a ring just after a call closed", CALL, Ring(), "none", gap=3 * MINUTE, close=2 * MINUTE,
        swap=False),
    # -- which of the open calls (two already open, one page)
    Row("page_two_calls_at_address", "two calls open at one number: the page names neither's rigs", None, PAGE,
        "joined:C1 noted:D1",
        swap=False, before=(("C1", c(units=("E60",)), -90), ("D1", c(kind="INVEST/CO-NO", units=("E63",)), -30))),
    Row("page_names_the_second_number", "two calls on one street, the page says the second's number", None,
        pg("40 Sample Road"), "joined:D1", swap=False,
        before=(("C1", c(), -90), ("D1", c("40 SAMPLE RD PORT_CHESTER"), -30))),
    Row("page_no_number_two_calls_on_street", "two calls on one street, the page says no number", None,
        pg("Sample Road"), "noted:C1 offered:D1", swap=False,
        before=(("C1", c(), -90), ("D1", c("40 SAMPLE RD PORT_CHESTER"), -30))),
]


@pytest.fixture(autouse=True)
def _streets(monkeypatch):
    monkeypatch.setattr(src, "STREETS", src.STREETS)        # (the rig loads the made-up map into it: put back after)


def pinned(row: Row, mode: str, path: str) -> str:
    """The answer the table holds for a path."""
    want = row.want if not path.endswith(":closed") or row.want == "joined" else "apart"
    return row.but.get(f"{mode} {path}", want)


def looked(row: Row, mode: str) -> list[str]:
    return [x for p in paths(row, mode) for x in (p, *afterwards(row, p))]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("row", ROWS, ids=lambda r: r.name)
def test_same_call(gaz, row, mode):  # noqa: F811
    got = {}
    for path in paths(row, mode):
        got.update(outcomes(gaz, row, mode, path))
    assert got == {p: pinned(row, mode, p) for p in looked(row, mode)}, row.why


def test_the_table_names_only_paths_that_exist():
    assert len({r.name for r in ROWS}) == len(ROWS)
    for r in ROWS:
        assert set(r.but) <= {f"{m} {p}" for m in MODES for p in looked(r, m)}, r.name
        for key, got in r.but.items():
            mode, path = key.split(" ")
            assert got != pinned(Row(r.name, r.why, r.a, r.b, r.want), mode, path), f"{r.name}: {key} says nothing"
