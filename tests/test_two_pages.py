"""Two pages, two addresses, end to end (#1528): the page monitor, then the CAD's queue, its cards and its pushes.
Synthetic only: made-up streets, numbers and units."""

from __future__ import annotations

import itertools
import json

import pytest

from sizeup.cad import sources as src
from sizeup.cad import streetnotices
from sizeup.dispatch import parse
from sizeup.incidents import IncidentStore
from sizeup.pagepick import alike_other
from tests.test_page_duplicates import Dup, gaz  # noqa: F401 - the made-up street map
from tests.test_push_merges import Phones

pytestmark = pytest.mark.hand_dispatch_gate


@pytest.fixture
def rig(tmp_path, gaz, monkeypatch):  # noqa: F811
    monkeypatch.setattr(src, "STREETS", src.STREETS)
    r = Dup(None, gaz)
    r.phones = Phones(r, tmp_path)
    r.pid = 0
    return r


def page(rig, where: str, units: str = "Engine 62", dept: str = "Port Chester", after: float = 40):
    rig.pid += 1
    rig.clock.t += after
    inc = rig.monitor.on_page(f"p{rig.pid}", [f"{dept} FD"], parse(
        f"{dept} Fire Department, {units}, respond to a fire alarm, {where}."), at=rig.clock.t)
    card = rig.cad.from_monitor(inc)
    rig.phones.tick()
    return card


def cards(rig) -> list[dict]:
    return rig.cad.store.q("SELECT * FROM incidents WHERE status IN ('queued', 'pending', 'active') ORDER BY id")


def timeline(rig, iid: int) -> list[str]:
    return [e["text"] for e in rig.cad.store.q("SELECT text FROM events WHERE incident_id = ? ORDER BY id", (iid,))]


def alerts(rig) -> list[str]:
    """The call each notification with a sound was about, in order."""
    return [str(p["sizeup"].get("incident")) for p in rig.phones.payloads() if "sound" in p["aps"]]


@pytest.mark.parametrize("where, units, dept", [
    ("40 Olive Street", "Engine 62", "Port Chester"), ("40 Olive Street", "Engine 60", "Port Chester"),
    ("410 Sample Road", "Engine 62", "Port Chester"), ("40 Olive Street", "Engine 64", "Rye Brook")])
def test_a_second_address_is_its_own_card_and_push(rig, where, units, dept):
    one = page(rig, "12 Sample Road")
    two = page(rig, where, units, dept)
    assert one["id"] != two["id"] and [c["id"] for c in cards(rig)] == [one["id"], two["id"]]
    assert one["address"].startswith("12 Sample") and two["address"].split()[0] == where.split()[0]
    assert alerts(rig) == [str(one["id"]), str(two["id"])]
    noted = any(t.startswith("Possibly the same") for t in timeline(rig, two["id"]))
    assert noted == ("Sample" in where)                                            # one street: it could be misheard


def test_when_it_cannot_be_told_two_cards_noted_on_both(rig):
    one = page(rig, "12 Sample Road")
    two = page(rig, "14 Sample Road", "Engine 60")
    assert one["id"] != two["id"]
    for card in (one, two):
        assert any(t.startswith("Possibly the same as") for t in timeline(rig, card["id"]))
    assert alerts(rig) == [str(one["id"]), str(two["id"])]


def test_a_joined_second_address_stays_on_the_card_with_one_push(rig):
    one = page(rig, "12 Sample Road")
    two = page(rig, "14 Sample Road")
    assert one["id"] == two["id"] and len(cards(rig)) == 1 and two["address"].startswith("12 Sample")
    assert "14 Sample" in two["geo_alts"] and '"second": true' in two["geo_alts"]
    assert any(t.startswith("Second reading heard: 14 Sample") for t in timeline(rig, two["id"]))
    assert alerts(rig) == [str(one["id"])]
    page(rig, "14 Sample Road", after=30)                                         # said again: not noted again
    assert sum(t.startswith("Second reading heard") for t in timeline(rig, one["id"])) == 1


def test_a_joined_second_address_is_on_a_county_calls_timeline(rig):
    rig.county(units=("E62",), location="12 SAMPLE RD PORT_CHESTER")
    one = page(rig, "12 Sample Road")
    two = page(rig, "14 Sample Road")
    assert one["id"] == two["id"] == rig.iid("A1") and two["address"].startswith("12 Sample")
    assert sum(t.startswith("Also heard on a page: 14 Sample") for t in timeline(rig, two["id"])) == 1
    page(rig, "14 Sample Road", after=20)
    assert sum(t.startswith("Also heard on a page") for t in timeline(rig, two["id"])) == 1


def test_a_repeat_of_the_first_after_a_second_call_goes_to_the_first(rig):
    one = page(rig, "12 Sample Road")
    two = page(rig, "40 Olive Street")
    again = page(rig, "12 Sample Road")
    assert again["id"] == one["id"] != two["id"] and len(cards(rig)) == 2
    assert alerts(rig) == [str(one["id"]), str(two["id"])]


def test_a_highway_position_said_after_a_scrap_is_on_the_one_card(rig):
    texts = ("Port Chester Rescue, at the scene, reported extrication. 999, 1200 hours.",
             "Port Chester Fire Department added to the assignment, I 999 northbound 3.2 for a motor vehicle accident, "
             "reported extrication.")
    got = []
    for i, text in enumerate(texts):
        rig.clock.t += 88
        d = parse(text)
        d.incident_type = "Rescue"
        got.append(rig.cad.from_monitor(rig.monitor.on_page(f"s{i}", ["Port Chester FD"], d, at=rig.clock.t)))
    assert got[0]["id"] == got[1]["id"] and len(cards(rig)) == 1
    assert "I-999 NB MM 3.2" in got[1]["geo_alts"] or "I-999 NB MM 3.2" in got[1]["address"]


def test_one_address_written_two_ways_for_both_departments_is_one_card(rig):
    one = page(rig, "1212 Quill Haven Street")
    two = page(rig, "1212, 1212 Quillhaven Street", "Engine 64", "Rye Brook", after=44)
    assert one["id"] == two["id"] and len(cards(rig)) == 1 and not two["geo_alts"]


# -- whatever is joined stays seen ----------------------------------------------------------------------------------

def seen(rig, card: dict, address: str) -> bool:
    """The address can be read on the card: its own, the map's, a second reading, or a line saying it was heard."""
    card = rig.cad.store.incident(card["id"])
    shown = [card["address"], card["geo_label"], *(a["label"] for a in json.loads(card["geo_alts"] or "[]"))]
    shown += [t.split(": ", 1)[1].replace(" (not on the map)", "") for t in timeline(rig, card["id"])
              if t.startswith(("Second reading heard: ", "Also heard on a page: "))]
    return any(x and src.same_place(x, address) for x in shown)


ADDRESSES = ("12 Sample Road", "14 Sample Road", "15 Sample Road", "50 Sample Road", "105 Sample Road",
             "150 Sample Road", "12 Sample Court", "12 Sample Avenue", "12 Sampler Road", "12 Other Road",
             "40 Olive Street", "12 Quillmere Road", "12 Twillmere Road", "14 Twillmere Road")


@pytest.mark.parametrize("units, gap", [("Engine 62", 8), ("Engine 62", 120), ("Engine 60", 8), ("Engine 60", 120)])
def test_two_addresses_are_two_cards_or_both_seen_on_one(tmp_path, gaz, monkeypatch, units, gap):  # noqa: F811
    monkeypatch.setattr(src, "STREETS", src.STREETS)
    lost = []
    r = Dup(None, gaz)
    r.phones, r.pid = Phones(r, tmp_path), 0
    for first, second in itertools.permutations(ADDRESSES, 2):
        r.clock.t += 3600                                           # past every window: a pair of its own
        one = page(r, first)
        two = page(r, second, units, after=gap)
        if one["id"] == two["id"] and not (seen(r, one, first) and seen(r, one, second)):
            lost.append((first, second))
    assert not lost


@pytest.mark.parametrize("other, units", [("12 Sample Court", "Engine 60"), ("12 Sample Avenue", "Engine 62")])
def test_an_offered_reading_keeps_both_addresses(tmp_path, gaz, monkeypatch, other, units):  # noqa: F811
    """The map couldn't confirm the first and offers the second as what it may have been: units that contradict make two
    cards; else one, with both on it."""
    monkeypatch.setattr(src, "STREETS", src.STREETS)

    def geo(d, departments=()):
        first = "road" in d.location.lower()
        return {"label": d.location.title(), "confirmed": not first, "lat": 41.0, "lon": -73.6, "town": "Port Chester",
                "kind": "address", "confidence": 0.5 if first else 0.9,
                "alts": [{"label": other, "lat": 41.0, "lon": -73.6, "town": "Port Chester"}] if first else []}
    r = Dup(None, gaz)
    r.phones, r.pid = Phones(r, tmp_path), 0
    r.monitor = IncidentStore({"Port Chester FD"}, geocode=geo, clock=r.clock)
    one = page(r, "12 Sample Road")
    two = page(r, other, units, after=120)
    if units == "Engine 62":
        assert one["id"] == two["id"] and seen(r, two, "12 Sample Road") and seen(r, two, other)
    else:
        assert one["id"] != two["id"]
        assert any(t.startswith("Possibly the same") for t in timeline(r, two["id"]))


def test_a_join_that_moves_the_maps_place_keeps_the_first_address(tmp_path, gaz, monkeypatch):  # noqa: F811
    monkeypatch.setattr(src, "STREETS", src.STREETS)

    def geo(d, departments=()):
        later = "17 " in d.text
        number = "17" if later else "15"
        return {"label": f"{number} Tamarind Avenue", "confirmed": later, "lat": 41.0, "lon": -73.6, "town": "Port Chester",
                "kind": "address", "confidence": 0.9 if later else 0.4,
                "alts": [] if later else [{"label": "15 Tamarind Court", "lat": 41.0, "lon": -73.6, "town": "Port Chester"}]}
    r = Dup(None, gaz)
    r.phones, r.pid = Phones(r, tmp_path), 0
    r.monitor = IncidentStore({"Port Chester FD"}, geocode=geo, clock=r.clock)
    one = page(r, "15 Tamarind Avenue")
    two = page(r, "17 Tamarind Avenue")
    assert one["id"] == two["id"] and two["address"].startswith("17 Tamarind")
    assert seen(r, two, "15 Tamarind Avenue") and seen(r, two, "17 Tamarind Avenue")


def test_the_note_is_made_when_the_first_call_is_already_closed(rig):
    one = page(rig, "12 Sample Road")
    rig.cad.store.accept(one["id"], operator="JD")
    rig.cad.store.close(one["id"], "COMPLETE", operator="JD")
    assert rig.cad.store.incident(one["id"])["status"] == "closed"
    two = page(rig, "14 Sample Road", "Engine 60")
    assert one["id"] != two["id"]
    for card in (one, two):
        assert any(t.startswith("Possibly the same as") for t in timeline(rig, card["id"]))


@pytest.mark.parametrize("first, second, noted", [
    ("15 Sample Road", "50 Sample Road", True), ("105 Sample Road", "150 Sample Road", True),
    ("12 Sample Road", "12 Sample Court", True), ("12 Quillmere Road", "12 Twillmere Road", True),
    ("12 Sample Road", "40 Olive Street", False)])
def test_clearly_another_but_alike_is_noted_never_joined(rig, first, second, noted):
    one = page(rig, first)
    two = page(rig, second, "Engine 60", after=8)
    assert one["id"] != two["id"]
    for card in (one, two):
        assert any(t.startswith("Possibly the same as") for t in timeline(rig, card["id"])) == noted

    assert not alike_other("12 Sample Road, Port Chester", "12 Sample Road, Rye Brook")      # towns known to differ
    assert not alike_other("12 Sample Road", "12 Sample Road", ("Port Chester", "Rye Brook"))


# -- streets that differ only by a direction -----------------------------------------------------------------------

def direction_streets(monkeypatch, *names):
    monkeypatch.setattr(src, "STREETS", src.STREETS)
    monkeypatch.setattr(src, "TWINS", src.TWINS)
    src.set_streets({"Port Chester": list(names)})


@pytest.mark.parametrize("units, joined", [("Engine 62", True), ("Engine 60", False)])
@pytest.mark.parametrize("first, second", [("12 Quill Street", "12 North Quill Street"),
                                           ("12 North Quill Street", "12 Quill Street")])
def test_two_streets_a_direction_apart_are_both_seen(rig, monkeypatch, first, second, units, joined):
    direction_streets(monkeypatch, "Quill Street", "North Quill Street")
    rig.cad.street_source = None                                  # (keep this street list)
    one = page(rig, first)
    two = page(rig, second, units, after=120)
    assert (one["id"] == two["id"]) is joined
    if joined:
        row = rig.cad.store.incident(two["id"])
        shown = [row["address"], *(x["label"] for x in json.loads(row["geo_alts"] or "[]"))]
        assert {bool({"N", "North"} & set(x.split())) for x in shown} == {True, False}, shown     # both streets read
    else:
        for card in (one, two):
            assert any(t.startswith("Possibly the same as") for t in timeline(rig, card["id"]))


@pytest.mark.parametrize("units, joined", [("Engine 62", True), ("Engine 60", False)])
@pytest.mark.parametrize("mapped, first, second", [
    ("Quill Street North", "12 Quill Street", "12 Quill Street North"),
    ("Quill Street North", "12 Quill Street North", "12 Quill Street"),
    ("Quill Street North", "12 Quill Street", "12 North Quill Street"),          # said at the other end of the map's
    ("North Quill Street", "12 Quill Street North", "12 Quill Street")])
def test_two_streets_with_the_direction_after_the_type(rig, monkeypatch, mapped, first, second, units, joined):
    direction_streets(monkeypatch, "Quill Street", mapped)
    rig.cad.street_source = None
    one = page(rig, first)
    two = page(rig, second, units, after=120)
    assert (one["id"] == two["id"]) is joined
    if joined:
        row = rig.cad.store.incident(two["id"])
        shown = [row["address"], *(x["label"] for x in json.loads(row["geo_alts"] or "[]"))]
        assert {bool({"N", "North"} & set(x.split())) for x in shown} == {True, False}, shown     # both streets read
    else:
        for card in (one, two):
            assert any(t.startswith("Possibly the same as") for t in timeline(rig, card["id"]))


def test_one_street_said_with_and_without_its_direction_is_one(rig, monkeypatch):
    direction_streets(monkeypatch, "North Quill Street")
    rig.cad.street_source = None
    one = page(rig, "12 Quill Street")
    two = page(rig, "12 North Quill Street", "Engine 60", after=120)
    assert one["id"] == two["id"] and not two["geo_alts"]


# -- the card's second readings full --------------------------------------------------------------------------------

def test_a_third_address_is_a_timeline_line_once(rig):
    card = page(rig, "12 Sample Road")
    for name in ("14 Sample Road", "16 Sample Road", "18 Sample Road", "18 Sample Road"):
        alt = {"label": name, "lat": None, "lon": None, "town": "", "why": "the other reading"}
        rig.cad.page_other_address(rig.cad.store.incident(card["id"]), alt, name)
    assert len(json.loads(rig.cad.store.incident(card["id"])["geo_alts"])) == 2
    assert timeline(rig, card["id"]).count("Also heard on a page: 18 Sample Road") == 1


# -- a second reading a joined page left takes nothing from a confirmed address ---------------------------------------

def test_a_joined_pages_other_address_leaves_the_place_sure(rig):
    page(rig, "12 Sample Road")
    card = page(rig, "14 Sample Road")
    row = rig.cad.store.incident(card["id"])
    assert all(a["kept"] for a in json.loads(row["geo_alts"])) and not streetnotices.doubted(row["geo_alts"])
