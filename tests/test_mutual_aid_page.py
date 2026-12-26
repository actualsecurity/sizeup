"""A page asking one of ours for a rig by its kind on another town's call (#1385): the rig, the town, the run-together
house number, the other town's page for the same place, and the channel. Invented only: made-up addresses, talkgroups
and unit numbers, with the shape of what speech-to-text writes."""

from __future__ import annotations

import sqlite3

import pytest

from sizeup import dispatch
from sizeup.cad.automode import AutoDispatch
from sizeup.cad.opchannel import LEAD_S, paged
from sizeup.dispatch import doubled_candidates, parse, rejoin
from sizeup.geo.gazetteer import SCHEMA, Gazetteer
from sizeup.geo.pagegeo import house_exists, locate_page
from sizeup.incidents import IncidentStore
from tests.test_full_department import R
from tests.test_incident_sources import T0

OURS = ("Porchester, your Rescue. The hall you're fast. Mamaroneck 3003 000 Sample Avenue. Example Building between Tester "
        "Street, Example Parkway north entrance. On a possible structure fire. Porchester, you're Rescue. Hartsdale, you're fast. "
        "303,000 Sample Avenue. Example Building between Tester Street, Example Parkway north entrance. In Mamaroneck on a "
        "possible structure fire. All units finding 1919, 10:20.")
THEIRS = ("Purchase, West Harrison, one engine. Mamaroneck, your Tower Ladder. 3003-00 Sample Avenue, Example Building. "
          "Test Street, I-999. For a small fire in the facility. That's Purchase, West Harrison one engine, Mamaroneck your "
          "Tower Ladder. 3000 Sample Avenue, Example Building. For a fire in the facility at 1017.")
TG19, TG31 = 4019, 4031
ROWS = [{"tg": 307, "name": "Fire/EMS 15", "group": "Fire/EMS", "system": "westchester"},
        {"tg": TG19, "name": "Fire/EMS 19", "group": "Fire/EMS", "system": "westchester"},
        {"tg": TG31, "name": "Fire/EMS 31", "group": "Fire/EMS", "system": "westchester"}]
NAMES = {TG19: "Fire/EMS 19", TG31: "Fire/EMS 31"}
COUNTY = ({"E9901": "Sampleville", "L9902": "Sampleville"}, {})
pytestmark = pytest.mark.hand_dispatch_gate


# -- the words ------------------------------------------------------------------------------------------------------------


def test_a_rig_by_its_kind_and_the_other_town():
    d = parse(OURS)
    assert d.by_kind == [["Port Chester", "rescue"]] and d.town == "Mamaroneck" and d.units == []
    assert d.incident_type == "Structure fire"
    assert parse("Rye Brook, you are Tower Ladder and Engine to 10 Sample Road").by_kind == [
        ["Rye Brook", "tower ladder"], ["Rye Brook", "engine"]]
    assert parse("Port Chester, your FAST. In Hartsdale on a structure fire.").town == "Hartsdale"


@pytest.mark.parametrize("text", [
    "Port Chester, full response with your Rescue first, 10 Sample Road",
    "Port Chester Fire Department, your Rescue. General alarm, 10 Sample Road",
    "Port Chester, all units respond, your Rescue too, 10 Sample Road",
    "Port Chester, your department to 10 Sample Road",
    "Port Chester, respond to your neighbor's at 10 Sample Road",
    "Port Chester, we need the Rescue at 10 Sample Road",
    "Mamaroneck, your Rescue, 10 Sample Road",
])
def test_nothing_else_names_a_kind(text):
    assert parse(text).by_kind == [] and parse(text).town == ""


@pytest.mark.parametrize("text", [
    "Port Chester, your Rescue, 10 Mamaroneck Avenue, cross of Hartsdale Road",
    "Port Chester, your Rescue, 10 Sample Road, Rye",
    "Port Chester, your Rescue, 10 Sample Road, in Rye Brook.",
    "Port Chester, your Rescue. Mamaroneck 10 Sample Road. Hartsdale 10 Sample Road.",
])
def test_a_street_our_towns_or_two_towns_are_no_other_town(text):
    assert parse(text).town == ""


def test_a_number_said_twice_and_run_together():
    on = lambda num, street: num == 3000                              # noqa: E731
    text = "Port Chester, your Rescue. {} Sample Avenue. That is {} Sample Avenue."
    for a, c in (("3003 000", "303,000"), ("3003-00", "3000"), ("30003000", "3003 000")):
        assert rejoin(text.format(a, c), on) == text.format("3000", "3000" if c != "3000" else c), (a, c)
    none = text.format("303,000", "303,000")
    assert rejoin(none, lambda n, s: False) == none
    two = text.format("3003-00", "3003-00")                          # two numbers there fit: as heard
    assert rejoin(two, lambda n, s: n in (300, 3000)) == two
    for said in ("Engine 30, 3000 Sample Avenue", "Box 12 34 Sample Road", "1919 3000 Sample Avenue"):
        assert doubled_candidates(said) == set() and rejoin(f"Port Chester, your Rescue. {said}", lambda n, s: True) \
            == f"Port Chester, your Rescue. {said}", said


@pytest.fixture(scope="module")
def gaz(tmp_path_factory):
    path = tmp_path_factory.mktemp("gaz") / "g.sqlite"
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.execute("INSERT INTO meta VALUES ('sources', '[]')")
    db.execute("INSERT INTO streets VALUES (1, 'sample ave', 'Sample Ave')")
    db.executemany("INSERT INTO addresses VALUES (1, ?, '', 'Mamaroneck', ?, -73.7, 1)",
                   [(n, 41.0 + n / 1e6) for n in (2990, 3000, 3010)])
    db.commit()
    db.close()
    return Gazetteer(path)


def test_the_map_says_which_number_the_street_has(gaz):
    exists = house_exists(gaz, ("Mamaroneck",))
    assert exists(3000, "sample avenue") and not exists(300, "sample avenue")
    assert rejoin("In Mamaroneck. 3003-00 Sample Avenue, 3000 Sample Avenue", exists) \
        == "In Mamaroneck. 3000 Sample Avenue, 3000 Sample Avenue"


def test_the_pages_last_words_name_the_channel():
    assert paged(OURS, NAMES) == [TG19]
    for said in ("All units Fire 19, 19, 10:20.", "all units fire 1919", "All units fire 19 19 time 1020"):
        assert paged(said, NAMES) == [TG19], said
    for said in ("All units Fire 19, 31, 10:20.", "All units Fire 44, 44, 10:20.", "All units finding 1919 Sample Road",
                 "fire 1919", "All units Fire 19, 19, respond to 10 Sample Road"):
        assert paged(said, NAMES) == [], said


# -- on the CAD -----------------------------------------------------------------------------------------------------------


@pytest.fixture
def rig(tmp_path):
    r = R(tmp_path)
    r.cad.source_rows = lambda: ROWS
    r.cad.outside._county = COUNTY
    return r


def their_page(rig, text=THEIRS, names=("Mamaroneck · Fire",), tid="other"):
    tones = [{"a_hz": 500.0, "b_hz": 600.0, "names": list(names), "ours": False}]
    rig.cad.record_traffic({"id": tid, "start": rig.clock.t, "end": rig.clock.t + 20, "source": "South 2",
                            "talkgroup": None, "unit": "60 Control", "rig": "", "text": text, "tones": tones})


def our_page(rig, text=OURS, pid="p1", departments=("Port Chester FD",)):
    if getattr(rig, "monitor", None) is None:              # one monitor, as the hub has: its ids never repeat
        rig.monitor = IncidentStore({"Port Chester FD", "Rye Brook FD"}, geocode=lambda d: None)
    return rig.cad.from_monitor(rig.monitor.on_page(pid, list(departments), parse(text), at=rig.clock.t))


def texts(rig, iid):
    return [e["text"] for e in rig.cad.full(iid)["events"]]


def test_the_card_has_the_town_the_other_pages_address_and_a_mutual_aid_mark(rig):
    their_page(rig)
    rig.at(180)
    ev = our_page(rig)
    assert ev["address"].startswith("3000 Sample Ave") and ev["address"].endswith("Mamaroneck")
    assert ev["type"] == "STRU" and ev["type_note"] == "mutual aid: Mamaroneck"
    said = texts(rig, ev["id"])
    assert "Mutual aid: page names Mamaroneck" in said
    assert any(t.startswith("Address from Mamaroneck page ") and t.endswith(": 3000 Sample Avenue") for t in said)
    assert rig.cad.full(ev["id"])["scope"]["kind"] == "units"


@pytest.mark.parametrize("theirs", [
    "Mamaroneck, 88 Invented Road, Other Building, for a fire.",                     # another street
    "Mamaroneck, 3000 Sample Avenue. 3010 Sample Avenue. For a fire.",               # two numbers
])
def test_a_page_that_is_not_surely_the_place_changes_nothing(rig, theirs):
    their_page(rig, theirs)
    rig.at(180)
    assert not ev_has_number(our_page(rig), "3000")


def ev_has_number(ev, number):
    return str(ev["address"]).startswith(number + " ")


def test_a_number_we_heard_clearly_is_never_overwritten(rig):
    their_page(rig)
    rig.at(180)
    ev = our_page(rig, OURS.replace("3003 000", "412").replace("303,000", "412"))
    assert ev_has_number(ev, "412") and not any(t.startswith("Address ") for t in texts(rig, ev["id"]))


def test_our_own_tones_and_an_old_page_are_not_another_towns(rig):
    their_page(rig)
    rig.at(1200)
    assert not ev_has_number(our_page(rig), "3000")


def test_the_rescue_goes_on_and_the_next_one_when_it_is_out(rig):
    assert rig.cad.scope.kind_rig("Port Chester", "rescue") == "Rescue 40"
    assert rig.cad.scope.kind_rig("Port Chester", "tower ladder") == "Tower Ladder 2"
    assert rig.cad.scope.kind_rig("Rye Brook", "ladder") == "Ladder 30"
    assert rig.cad.scope.kind_rig("Port Chester", "engine") == rig.cad.scope.kind_rig("Port Chester", "fast") == ""
    rig.person("R40", "OS")
    assert rig.cad.scope.kind_rig("Port Chester", "rescue") == "Rescue 41"


def test_a_page_by_kind_never_puts_the_full_department_on(rig):
    rig.county(units=("DPT239",), location="3000 Sample Avenue Mamaroneck", kind="STRU")
    rig.at(34)
    ev = our_page(rig, OURS.replace("3003 000", "3000").replace("303,000", "3000"))     # as the map read it
    assert ev["id"] == rig.iid()
    assert rig.rigs() == ["R40"]


def chans(rig, iid):
    return [(c["tg"], c["source"], c["since"]) for c in rig.cad.opchan.of([iid])[iid]]


def mutual(rig, eid="A1", units=("E60",), outside=("E9901", "L9902"), location="412 Sample Road"):
    rig.county(units=units, eid=eid, location=location, kind="STRU",
               extra={"group_units": {"SampleVFD": list(outside)}})
    return rig.iid(eid)


def said(rig, tid, at, unit, tg=TG19):
    return rig.radio(tid, at, "", tg=tg, source=NAMES[tg], unit=unit)


def test_two_of_the_other_departments_radios_make_the_channel(rig):
    iid = mutual(rig)
    said(rig, "a", T0 + 10, "E9901")
    assert chans(rig, iid) == []
    said(rig, "b", T0 + 20, "Engine 9901")                     # the same rig again: still one
    assert chans(rig, iid) == []
    said(rig, "c", T0 + 30, "L9902")
    assert chans(rig, iid) == [(TG19, "units", T0 + 10 - LEAD_S)]
    assert {"a", "c"} <= set(rig.links(iid))


def test_what_they_said_before_the_call_listed_them_counts_within_five_minutes(rig):
    said(rig, "old", T0 - 900, "E9901", tg=TG31)
    said(rig, "old2", T0 - 890, "L9902", tg=TG31)
    said(rig, "a", T0 - 200, "E9901")
    said(rig, "b", T0 - 100, "L9902")
    iid = mutual(rig)
    assert chans(rig, iid) == [(TG19, "units", T0 - 200 - LEAD_S)]


def test_a_rig_on_two_calls_or_a_removed_channel_makes_none(rig):
    iid = mutual(rig)
    other = mutual(rig, eid="B1", units=("E61",), outside=("E9901",), location="88 Invented Avenue")
    said(rig, "a", T0 + 10, "E9901")
    said(rig, "b", T0 + 30, "L9902")
    assert chans(rig, iid) == chans(rig, other) == []


def test_a_channel_a_person_took_off_stays_off(rig):
    iid = mutual(rig)
    said(rig, "a", T0 + 10, "E9901")
    said(rig, "b", T0 + 20, "L9902")
    rig.cad.opchan.remove(iid, TG19, "Lt. Test")
    said(rig, "c", T0 + 30, "E9901")
    said(rig, "d", T0 + 40, "L9902")
    assert chans(rig, iid) == []


# -- a second reading that loses "your Rescue" ----------------------------------------------------------------------------

KIND = "Port Chester, your Rescue, 3000 Sample Avenue, for a structure fire."
SILENT = "Port Chester Fire Department, 3000 Sample Avenue, for a structure fire."
SAID = "Port Chester Fire Department, full response, 3000 Sample Avenue, for a structure fire."
GARBLED = "Port Chester Fire Department, uh, 3000 Sample Avenue."
FULL_SET = ["E58", "E60", "E61", "E62", "E63", "E64", "R40", "TL2"]


class Readings:
    """One monitor over a call's readings; the county types it a structure fire."""

    def __init__(self, rig):
        self.rig = rig
        self.monitor = IncidentStore({"Port Chester FD", "Rye Brook FD"}, geocode=lambda d: None)
        rig.county(units=("DPT239",), location="3000 Sample Avenue", kind="STRU")

    def heard(self, text, pid="p1", dt=34, tones=None):
        self.rig.at(dt)
        if tones is not None:                   # its row in the radio log, as the app records it
            self.rig.cad.record_traffic({"id": pid, "start": self.rig.clock.t, "end": self.rig.clock.t + 9,
                                         "source": "South 2", "talkgroup": None, "text": text, "tones": tones})
        inc = self.monitor.on_page(pid, ["Port Chester FD"], parse(text), at=self.rig.clock.t)
        self.rig.cad.from_monitor(inc)


def restart(rig):
    rig.cad.auto = AutoDispatch(rig.cad, clock=rig.clock, log=lambda m: None)
    rig.tick()


@pytest.mark.parametrize("again", [("p1", None), ("p2", [])], ids=["read again", "a repeat without tones"])
def test_silence_about_the_rig_never_puts_the_department_on(rig, again):
    calls = Readings(rig)
    calls.heard(KIND)
    assert rig.rigs() == ["R40"]
    restart(rig)
    calls.heard(SILENT, pid=again[0], dt=60, tones=again[1])
    restart(rig)
    assert rig.rigs() == ["R40"]


def test_the_other_order_of_the_two_readings_ends_with_the_rescue_alone(rig):
    calls = Readings(rig)
    calls.heard(SILENT)
    restart(rig)
    calls.heard(KIND, dt=60)
    restart(rig)
    assert rig.rigs() == ["R40"]


@pytest.mark.parametrize("text,pid", [(SAID, "p1"), (SAID, "p2"), (SILENT, "p2")],
                         ids=["said on a second reading", "said on a new page", "tones out again"])
def test_words_or_new_tones_still_widen_it(rig, text, pid):
    calls = Readings(rig)
    calls.heard(KIND)
    calls.heard(text, pid=pid, dt=60)
    assert sorted(rig.rigs()) == FULL_SET


def test_a_full_department_page_garbled_at_first_still_gets_the_set(rig):
    calls = Readings(rig)
    calls.heard(GARBLED)
    restart(rig)
    calls.heard(SILENT, dt=60)
    assert sorted(rig.rigs()) == FULL_SET


# -- the review of the first version ------------------------------------------------------------------------------------

PLAIN = "Port Chester Fire Department, respond to Sample Avenue cross of Model Road for an activated fire alarm."
MUTUAL = "Port Chester, your Rescue. Sample Avenue cross of Model Road. In Mamaroneck on a structure fire."


@pytest.mark.parametrize("ours,theirs,names", [
    (PLAIN, "Mamaroneck, 500 Sample Avenue cross of Model Road, for a fire", ("Mamaroneck · Fire",)),     # no mutual aid
    (MUTUAL, "Larchmont, 500 Sample Avenue, private house, parking lot, cross of Model Road", ("Larchmont · Fire",)),
    (MUTUAL, "500 Sample Avenue cross of Model Road, apartment building, for a fire", ("Hartsdale · Fire",)),
    (MUTUAL, "Mamaroneck, 500 Sample Avenue cross of Model Road, for a fire", ("Station 9 · Fire",)),   # no town in tones
], ids=["not mutual aid", "another town, generic words", "a cross road", "tones of no known town"])
def test_another_towns_page_only_for_a_mutual_aid_page_in_its_town(rig, ours, theirs, names):
    their_page(rig, theirs, names=names)
    rig.at(600)
    ev = our_page(rig, ours)
    assert "500" not in ev["address"] and not any(t.startswith("Address ") for t in texts(rig, ev["id"]))


def kind_page(*said):
    return "Port Chester, your Rescue. " + " ".join(said)


def on_street(*numbers):
    return lambda n, street: n in numbers


@pytest.mark.parametrize("text,numbers", [
    (kind_page("1,001 Sample Avenue. 1,001 Sample Avenue."), (100, 1001)),
    (kind_page("1,010 Sample Avenue. 1,010 Sample Avenue."), (100, 10, 1010)),
    (kind_page("2,020 Sample Avenue. 2,020 Sample Avenue."), (20,)),
    (kind_page("3,030 Sample Avenue. 3,030 Sample Avenue."), (300,)),
    (kind_page("11 00 Sample Avenue. 11 00 Sample Avenue."), (100, 1100)),
    (kind_page("40, 040 Sample Avenue. 40, 040 Sample Avenue."), (400, 40040)),
    (kind_page("3003 000 Sample Avenue."), (3000,)),                                  # said once
    (kind_page("3003 000 Sample Avenue. 412 Sample Avenue."), (3000, 412)),           # the other form disagrees
    ("Port Chester Fire Department, 3003 000 Sample Avenue. 303,000 Sample Avenue.", (3000,)),     # no rig by kind
])
def test_a_good_number_is_never_rewritten(text, numbers):
    assert rejoin(text, on_street(*numbers)) == text


@pytest.mark.parametrize("said", [
    "your Tower Ladder companies", "your rescue company", "your engine number 60", "your engine units", "your Tower Ladder 2", "your tower ladder number 2",
    "your engine sixty one",
])
def test_a_numbered_or_plural_rig_is_no_rig_by_kind(said):
    assert parse(f"Port Chester, {said}, for a structure fire.").by_kind == []


@pytest.mark.parametrize("kind", ["FAST"])
def test_a_kind_with_no_one_rig_narrows_only_beside_another_town(rig, kind):
    rig.county(units=("DPT239",), location="3000 Sample Avenue", kind="STRU")
    rig.at(34)
    our_page(rig, f"Port Chester Fire Department, your {kind}, 3000 Sample Avenue, for a structure fire.")
    assert sorted(rig.rigs()) == FULL_SET


@pytest.mark.parametrize("said", [
    "Port Chester, your Rescue to Purchase 100 Sample Road for a structure fire.",
    "Port Chester, your Rescue to the Purchase 100 Sample Road.",
    "Port Chester, your Rescue. Hartsdale 100 Sample Road.",               # (a street of that name in our area)
])
def test_a_street_is_not_taken_for_a_town(monkeypatch, said):
    monkeypatch.setattr(dispatch, "_our_street_names", lambda: frozenset({"hartsdale"}))
    assert parse(said).town == ""


@pytest.mark.parametrize("said", [
    "Port Chester, your Rescue to Purchase 100 Sample Road, in Purchase on a structure fire.",
    "Purchase, your engine. Port Chester, your Rescue to Purchase 100 Sample Road.",
])
def test_the_in_form_or_the_towns_department_says_it(said):
    assert parse(said).town == "Purchase"


def test_our_own_two_units_still_make_a_channel_another_call_has(rig):
    iid = mutual(rig, units=("E60", "L31"))
    other = mutual(rig, eid="B1", units=("E61",), outside=("E9901",), location="88 Invented Avenue")
    rig.cad.opchan.assign(other, TG19, "manual", T0, operator="Lt. Test")
    rig.radio("a", T0 + 10, "", tg=TG19, source=NAMES[TG19], rig="E60", unit="E60")
    rig.radio("b", T0 + 20, "", tg=TG19, source=NAMES[TG19], rig="L31", unit="L31")
    assert [c[:2] for c in chans(rig, iid)] == [(TG19, "units")]


def test_a_transmission_reads_outside_units_of_open_calls_only(rig):
    mutual(rig)
    seen = []
    db = rig.cad.store.db
    db.set_trace_callback(seen.append)
    said(rig, "a", T0 + 10, "E9901")
    db.set_trace_callback(None)
    reads = [q for q in seen if "outside_assignments" in q and q.lstrip().startswith("SELECT")]
    assert reads
    for q in reads:
        plan = " | ".join(r[3] for r in db.execute("EXPLAIN QUERY PLAN " + q))
        assert "SCAN a" not in plan and "SCAN outside_assignments" not in plan, plan


# -- an engine asked for: every engine, the chiefs pick ----------------------------------------------------------------

ENGINES = ["E58", "E60", "E61", "E62", "E63", "E64"]
ASK = "Port Chester, {}. 3000 Sample Avenue, for a structure fire."
LOST = "Port Chester. 3000 Sample Avenue, for a structure fire."


def engine_call(rig, said="your engine", location="3000 Sample Avenue", tid="p1", **kw):
    rig.county(units=("DPT239",), location=location, kind="STRU", **kw)
    rig.at(34)
    return our_page(rig, ASK.format(said), tid)


def restarted(rig):
    rig.cad.auto = AutoDispatch(rig.cad, clock=rig.clock, log=lambda m: None)


@pytest.mark.parametrize("said", [
    "your engine", "you're engine", "you are engine", "one engine", "won engine", "an engine requested",
    "your engine companies", "your engine company",
])
def test_an_engine_asked_for_puts_every_engine_on(rig, said):
    ev = engine_call(rig, said)
    assert sorted(rig.rigs()) == ENGINES
    assert [t for t in texts(rig, ev["id"]) if t.startswith("Engines (chiefs pick): E58")]
    assert not [t for t in texts(rig, ev["id"]) if t.startswith("Full department:")]


@pytest.mark.parametrize("text", [
    "One engine, Port Chester. 3000 Sample Avenue, for a structure fire.",
    "Mamaroneck requesting an engine from Port Chester, 3000 Sample Avenue.",
])
def test_the_name_may_come_after(text):
    assert parse(text).by_kind == [["Port Chester", "engine"]]


@pytest.mark.parametrize("text", [
    "Mamaroneck, one engine, Port Chester your Rescue.",
    "Purchase, West Harrison one engine, Mamaroneck your Tower Ladder.",
    "Port Chester, an engine fire at 100 Sample Road.",
    "Port Chester, full department, one engine first.",
])
def test_not_our_engine(text):
    assert [k for _d, k in parse(text).by_kind if k == "engine"] == []


@pytest.mark.parametrize("said", ["your engine number 60", "your Engine 60"])
def test_a_numbered_engine_is_that_one(rig, said):
    engine_call(rig, said)
    assert rig.rigs() == ["E60"]


@pytest.mark.parametrize("said,rigs", [("two engines", ENGINES), ("2 engines", ENGINES),
                                       ("your engine and your ladder", [*ENGINES, "TL2"])])
def test_only_a_ladder_asked_for_adds_the_ladder(rig, said, rigs):
    engine_call(rig, said)
    assert sorted(rig.rigs()) == sorted(rigs)


def test_rye_brooks_engine_is_its_only_one(rig):
    rig.county(units=("DPT266",), location="3000 Sample Avenue", kind="STRU")
    rig.at(34)
    our_page(rig, "Rye Brook, your engine. 3000 Sample Avenue, for a structure fire.", departments=("Rye Brook FD",))
    assert rig.rigs() == ["E14"]


def test_never_an_engine_out_of_service_and_the_spare_by_its_rule(rig):
    rig.person("E60", "OS")
    rig.person("E61", "UNMANNED")
    engine_call(rig)
    assert sorted(rig.rigs()) == ["E58", "E59", "E62", "E63", "E64"]


@pytest.mark.parametrize("kind", ["MUTUAL AID", "STRU"])
def test_mutual_aid_does_not_block_the_engines(rig, kind):
    rig.county(units=("DPT239",), location="3000 Sample Avenue, Mamaroneck", kind=kind)
    rig.at(34)
    our_page(rig, "Port Chester, one engine. Mutual aid to Mamaroneck, 3000 Sample Avenue, for a structure fire.")
    assert sorted(rig.rigs()) == ENGINES


def test_the_whole_department_in_words_stays_full(rig):
    engine_call(rig, "full department, one engine first")
    assert sorted(rig.rigs()) == FULL_SET


@pytest.mark.parametrize("order", [(ASK.format("your engine"), LOST), (LOST, ASK.format("your engine"))],
                         ids=["lost second", "lost first"])
def test_engine_read_twice_and_across_a_restart(rig, order):
    rig.county(units=("DPT239",), location="3000 Sample Avenue", kind="STRU")
    rig.at(34)
    our_page(rig, order[0])
    restarted(rig)
    our_page(rig, order[1])
    rig.at(200)
    rig.tick()
    assert sorted(rig.rigs()) == ENGINES


def test_a_reading_that_names_the_engine_narrows_the_set(rig):
    engine_call(rig, "your engine")
    our_page(rig, ASK.format("your Engine 60"))
    assert rig.rigs() == ["E60"]


def test_the_county_naming_an_engine_at_creation_means_that_one(rig):
    rig.county(units=("E61",), location="3000 Sample Avenue", kind="STRU")
    rig.at(34)
    our_page(rig, ASK.format("your engine"))
    assert rig.rigs() == ["E61"]


@pytest.mark.parametrize("how", ["radio", "person"])
def test_one_engine_going_takes_no_other_off(rig, how):
    engine_call(rig)
    rig.at(120)
    if how == "radio":
        rig.heard("E62", "E62 responding", rig.clock(), "r1")
    else:
        rig.person("E62", "RS")
    rig.at(500)
    rig.tick()
    assert sorted(rig.rigs()) == ENGINES


def test_one_undo_takes_the_engines_off_and_they_stay_off(rig):
    ev = engine_call(rig)
    [step] = [s for s in rig.cad.full(ev["id"])["auto"]["steps"] if s["kind"] == "full"]
    rig.cad.auto_undo(ev["id"], {"step": step["id"], "operator": "Lt. Test"})
    restarted(rig)
    our_page(rig, ASK.format("your engine"))
    rig.at(200)
    rig.tick()
    assert rig.rigs() == []


@pytest.mark.parametrize("said", ["your engine", "full department"])
def test_no_engines_and_no_full_set_on_a_non_emergency(rig, said):
    rig.county(units=("DPT239",), location="3000 Sample Avenue", kind="SERVICE CALL")
    rig.at(34)
    our_page(rig, f"Port Chester, {said}. 3000 Sample Avenue, for a water condition.")
    rig.at(200)
    rig.tick()
    assert rig.rigs() == [] and not rig.inc()["emergency"]


# -- the re-check of the engine rule ------------------------------------------------------------------------------------

ROSTER = [f"E{n}" for n in (58, 59, 60, 61, 62, 63, 64)] + ["TL2", "L31", "R40", "R41", "E14", "L30"]


@pytest.mark.parametrize("asked", ["one engine", "one engine and your Tower Ladder"])
@pytest.mark.parametrize("where", ["Mamaroneck", ""], ids=["another town", "our own second call"])
def test_an_engine_request_takes_nothing_from_an_open_call_of_ours(rig, asked, where):
    if not where and "Tower" in asked:
        pytest.skip("our own second call: a named rig moves as on main")
    rig.county(units=("DPT239",), location="88 Invented Avenue", kind="STRU")
    rig.at(34)
    our_page(rig, "Port Chester Fire Department, 88 Invented Avenue, for a structure fire.", "p1")
    assert sorted(rig.rigs()) == FULL_SET
    rig.at(600)
    at = f"{where}, 3000 Sample Avenue" if where else "3000 Sample Avenue"
    rig.county(units=("DPT239",), eid="B1", location=f"3000 Sample Avenue {where}", kind="STRU")
    rig.at(634)
    our_page(rig, f"Port Chester, {asked}. {at}, for a structure fire.", "p2")
    rig.at(800)
    rig.tick()
    assert sorted(rig.rigs()) == FULL_SET and rig.rigs("B1") == []


@pytest.mark.parametrize("said", [
    "Port Chester Fire Department. An engine smoking at 10 Sample Road, for a car fire.",
    "Port Chester, an engine is on fire in a vehicle.",
    "Port Chester, an engine that caught fire on Sample Road.",
    "Port Chester, an engine light on a bus.",
    "Port Chester, a engine oil spill at 10 Sample Road.",
    "Port Chester, two engine aircraft down.",
    "Port Chester, one engine already on scene.",
    "Port Chester, one engine company is returning.",
    "One engine, Port Chester Road, for a car fire.",
    "Port Chester, an engine. 10 Sample Road.",
])
def test_an_engine_said_that_asks_for_none(said):
    assert parse(said, ROSTER).by_kind == []


@pytest.mark.parametrize("said", [
    "Port Chester, your engine 40 Sample Road.",
    "Port Chester, one engine 40 Sample Road.",
    "Port Chester, we need one engine.",
    "Port Chester, requesting your engine to Mamaroneck.",
    "Port Chester, your one engine to Mamaroneck.",
    "Port Chester, your first due engine.",
    "Port Chester Fire Department, respond one engine to Mamaroneck.",
    "Port Chester, respond an engine to Mamaroneck.",
])
def test_an_engine_asked_for_in_other_words(said):
    d = parse(said, ROSTER)
    assert d.by_kind == [["Port Chester", "engine"]] and "Engine 40" not in d.units


@pytest.mark.parametrize("said", ["Respond one engine to Mamaroneck", "We need one engine", "Requesting your engine"])
def test_our_tones_are_the_name(rig, said):
    engine_call_text = f"{said}. 3000 Sample Avenue, for a structure fire."
    town = " Mamaroneck" if "Mamaroneck" in said else ""
    rig.county(units=("DPT239",), location=f"3000 Sample Avenue{town}", kind="STRU")
    rig.at(34)
    our_page(rig, engine_call_text)
    assert sorted(rig.rigs()) == ENGINES


def test_an_address_after_the_engine_is_no_engine_number(rig):
    rig.county(units=("DPT239",), location="40 Sample Road", kind="STRU")
    rig.at(34)
    our_page(rig, "Port Chester, your engine 40 Sample Road, for a structure fire.")
    assert sorted(rig.rigs()) == ENGINES


@pytest.mark.parametrize("first,second", [("full response", "your engine"), ("full response", "one engine"),
                                          ("your engine", "full response")])
def test_an_engine_page_after_a_full_one_takes_nothing_off(rig, first, second):
    rig.county(units=("DPT239",), location="3000 Sample Avenue", kind="STRU")
    rig.at(34)
    our_page(rig, ASK.format(first), "p1")
    rig.at(90)
    our_page(rig, ASK.format(second), "p2")
    rig.at(200)
    rig.tick()
    assert sorted(rig.rigs()) == FULL_SET


def test_the_engine_asked_of_another_of_ours_is_theirs():
    assert parse("Port Chester requesting one engine from Rye Brook.").by_kind == [["Rye Brook", "engine"]]


@pytest.mark.parametrize("word", ["cross of", "between", "off", "between Model Road and"])
def test_what_follows_a_cross_word_is_no_town(word):
    assert parse(f"Port Chester, your Rescue, {word} Byram 10 Sample Road.").town == ""


# -- the last check -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("second", ["your Rescue", "your ladder", "your Tower Ladder", "your Tower Ladder 2"])
def test_a_rig_asked_for_after_a_full_page_takes_nothing_off(rig, second):
    rig.county(units=("DPT239",), location="3000 Sample Avenue", kind="STRU")
    rig.at(34)
    our_page(rig, ASK.format("full response"), "p1")
    rig.at(90)
    our_page(rig, ASK.format(second), "p2")
    rig.at(200)
    rig.tick()
    assert sorted(rig.rigs()) == FULL_SET


@pytest.mark.parametrize("said", [
    "one engine, mutual aid to Mamaroneck", "one engine on a structure fire", "one engine into Mamaroneck",
    "one engine to Rye", "one engine at 10 Sample Road", "one engine stand by", "one engine standby in Mamaroneck",
    "one engine needed", "one engine requested", "one engine to stand by", "one engine Mamaroneck",
    "an engine company mutual aid to Mamaroneck", "an engine company to Mamaroneck", "an engine company on the fire",
])
def test_the_admins_wording_asks_for_an_engine(said):
    assert parse(f"Port Chester, {said}, for a fire.").by_kind == [["Port Chester", "engine"]]


def test_the_wording_after_the_engine_with_the_name_behind():
    assert parse("One engine, Port Chester, mutual aid to Mamaroneck.").by_kind == [["Port Chester", "engine"]]


@pytest.mark.parametrize("said", [
    "one engine on scene", "one engine, on scene", "one engine on location", "one engine on fire", "one engine already",
    "one engine, returning", "one engine in service", "one engine in quarters", "one engine at the scene",
    "one engine smoking", "one engine light", "one engine oil", "one engine is out", "one engine that",
    "one engine Mamaroneck Avenue", "an engine company in service", "an engine company is returning",
])
def test_the_admins_wording_that_asks_for_none(said):
    assert parse(f"Port Chester, {said}.").by_kind == []


def test_a_county_engine_number_of_another_department_is_the_house_number(gaz):
    d = parse("Port Chester, your engine 13 Sample Avenue, in Mamaroneck.", ["E13", "E60"])
    assert d.by_kind == [["Port Chester", "engine"]] and "Engine 13" not in d.units
    assert parse("Port Chester, your engine 60 Sample Avenue.").units == ["Engine 60"]
    assert parse("Mamaroneck, engine 13 Sample Avenue.").units == ["Engine 13"]


@pytest.mark.parametrize("said", ["your engine", "one engine"])
def test_the_map_reads_the_number_after_the_engine(gaz, said):
    got = locate_page(gaz, f"Port Chester, {said} 3000 Sample Avenue, in Mamaroneck, for a fire.", ["Port Chester FD"]).as_geo()
    assert got["label"].startswith("3000 Sample")
