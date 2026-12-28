"""Two pages, two addresses, end to end (#1528): the page monitor, then the CAD's queue, its cards and its pushes.
Synthetic only: made-up streets, numbers and units."""

from __future__ import annotations

import pytest

from sizeup.cad import sources as src
from sizeup.dispatch import parse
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
    assert not any("Possibly the same" in t for t in timeline(rig, two["id"]))     # clearly another call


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
