"""A call the CAD folds into another incident never tells a phone "Cancelled": the CAD's own four merge paths, each
driven for real with the page first and with the feed first, and what each records (incident_merges)."""
from __future__ import annotations

import pytest

from sizeup.push import service, sns, sources
from sizeup.push.store import Store
from tests.test_dispatch_modes import AutoRig
from tests.test_incident_sources import T0, Rig
from tests.test_page_feed_score import FEED_AT, PAGE, lost_number, places
from tests.test_push import ARN, TOKEN, FakeSns, SignIn, no_street_lists  # noqa: F401 (a fixture)
from tests.test_street_only import feed_event

ELSEWHERE = "9 MODEL ST"
TONES_ONLY = "Port Chester Fire Department, full response. Inside odor of gas."     # the first reading: no place yet


class Phones:
    """One registered phone and the push service on a rig's CAD; publishes run inline."""

    def __init__(self, rig, tmp_path):
        self.rig, self.sns = rig, FakeSns()
        self.svc = service.PushService(
            Store(tmp_path / "hub.sqlite"), sns.Apps(apns=ARN), rig.cad, lambda e: {"active": True, "may": "viewer"},
            signin=SignIn(), sns=self.sns, active=lambda: True, critical_on=True, clock=rig.clock, log=lambda m: None,
            submit=lambda fn: fn())
        self.svc.register("d1", "pat@example.org", "production", TOKEN, "authorized", "authorized")

    def tick(self):
        self.rig.clock.t += 1
        self.svc.tick()

    def payloads(self):
        return [p for _, p, _ in self.sns.sent]

    def check(self, card: int, kept: int):
        """The record, then what the phone was told."""
        rows = self.rig.cad.store.q("SELECT incident_id, into_id FROM incident_merges")
        assert {"incident_id": card, "into_id": kept} in rows, rows
        self.tick()
        self.tick()
        titles = [p["aps"]["alert"]["title"] for p in self.payloads()]
        assert not {"Cancelled", "Call closed"} & set(titles), titles
        loud = [p for p in self.payloads() if "sound" in p["aps"]]
        assert loud, "the call never sounded"
        # the call that goes on is what a notification on the phone now says (or it has its own)
        assert str(kept) in {p["sizeup"].get("incident") for p in self.payloads()}
        return loud


def rig_of(tmp_path, monkeypatch, cls=Rig, number=False):
    """number: the page's house number is read (else only its street, so the feed's event isn't joined at once)."""
    if not number:
        lost_number(monkeypatch)
    rig = cls(tmp_path)
    places(rig)
    rig.poll()
    return rig, Phones(rig, tmp_path)


def status(rig, iid):
    return rig.cad.store.incident(iid)["status"]


# -- 1: a page's card matched again once it says more (rematch_page -> "attached") -----------------------------------

@pytest.mark.parametrize("first", ["page", "feed"])
def test_a_repeated_page_that_says_more_attaches_its_card(tmp_path, monkeypatch, first):
    rig, phones = rig_of(tmp_path, monkeypatch, number=True)
    if first == "feed":
        rig.at(20)
        a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="INVEST/GAS-ODOR")
        phones.tick()
        rig.at(60)
        card = rig.page("p1", TONES_ONLY)["id"]
        phones.tick()
    else:
        rig.at(30)
        card = rig.page("p1", TONES_ONLY)["id"]
        phones.tick()
        rig.at(60)
        a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="INVEST/GAS-ODOR")
        phones.tick()
    assert card != a and status(rig, card) == "queued"
    rig.at(90)
    assert rig.page("p2", PAGE)["id"] == a
    assert status(rig, card) == "dismissed"
    phones.check(card, a)


# -- 2: the feed takes a queued card (_sweep_pages) ------------------------------------------------------------------

def test_page_first_then_the_feed_sweeps_the_card(tmp_path, monkeypatch):
    rig, phones = rig_of(tmp_path, monkeypatch)
    card = rig.page("p1", PAGE)["id"]
    phones.tick()
    rig.at(40)
    a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="INVEST/GAS-ODOR", dt=-20)
    assert status(rig, card) == "dismissed"
    loud = phones.check(card, a)
    assert loud[0]["sizeup"]["id"] == f"dispatch:{card}"


def test_feed_first_then_its_update_sweeps_the_card(tmp_path, monkeypatch):
    rig, phones = rig_of(tmp_path, monkeypatch)
    rig.at(20)
    a = feed_event(rig, "A1", ELSEWHERE, ("PCFD",), typ="INVEST/GAS-ODOR")
    phones.tick()
    rig.at(60)
    card = rig.page("p1", PAGE)["id"]
    phones.tick()
    assert card != a and status(rig, card) == "queued"
    rig.at(90)
    rig.feed.change("A1", location=FEED_AT)
    rig.poll()
    assert status(rig, card) == "dismissed"
    phones.check(card, a)


# -- 3: a person merges the card (merge_page), and takes it back (unmerge_page) --------------------------------------

@pytest.mark.parametrize("first", ["page", "feed"])
def test_a_person_merges_a_card_and_undoes_it(tmp_path, monkeypatch, first):
    rig, phones = rig_of(tmp_path, monkeypatch)
    if first == "feed":
        rig.at(20)
        a = feed_event(rig, "A1", ELSEWHERE, ("PCFD",), typ="ALARM/RESD")
        phones.tick()
        rig.at(60)
        card = rig.page("p1", PAGE)["id"]
        phones.tick()
    else:
        rig.at(30)
        card = rig.page("p1", PAGE)["id"]
        phones.tick()
        rig.at(60)
        a = feed_event(rig, "A1", ELSEWHERE, ("PCFD",), typ="ALARM/RESD")
        phones.tick()
    assert card != a and status(rig, card) == "queued"
    rig.cad.merge(card, {"into": a, "operator": "Lt. Test"})
    phones.check(card, a)
    told = len(phones.sns.sent)
    rig.cad.merge(card, {"undo": True, "operator": "Lt. Test"})
    assert status(rig, card) == "queued"
    assert rig.cad.store.q("SELECT 1 FROM incident_merges") == []
    phones.tick()
    again = [p for p in phones.payloads()[told:] if p["sizeup"].get("incident") == str(card)]
    assert again and "sound" in again[0]["aps"]                     # on its own again: told as a call


# -- 4: the feed names two events one (_merge): the duplicate dismissed, or closed -----------------------------------

@pytest.mark.parametrize("first", ["page", "feed"])
def test_a_feeds_queued_duplicate_is_dismissed_into_the_other(tmp_path, monkeypatch, first):
    rig, phones = rig_of(tmp_path, monkeypatch, number=True)
    if first == "feed":
        rig.at(20)
        a = feed_event(rig, "A1", ELSEWHERE, ("E62",), typ="ALARM/RESD")
    else:                                                           # the kept one is a page's card the feed joined
        rig.at(20)
        a = rig.page("p1", PAGE)["id"]
        phones.tick()
        rig.at(30)
        assert feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="INVEST/GAS-ODOR") == a
    phones.tick()
    rig.at(60)
    b = feed_event(rig, "B2", "77 PATTERN LN", ("E60",), typ="ALARM/RESD", dt=20)
    phones.tick()
    assert a != b and status(rig, b) == "queued"
    rig.at(90)
    rig.feed.change("A1", aliases=("B2",))
    rig.poll()
    assert status(rig, b) == "dismissed"
    phones.check(b, a)


@pytest.mark.parametrize("first", ["page", "feed"])
def test_an_accepted_duplicate_closed_into_the_other_is_not_call_closed(tmp_path, monkeypatch, first):
    rig, phones = rig_of(tmp_path, monkeypatch, AutoRig)
    if first == "page":
        rig.at(5)
        a = rig.page("p1", "Engine 61, alarm, 12 Example Ave.")["id"]
        phones.tick()
    rig.feed.put("F0060001", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E61",), times={"dispatched": T0})
    rig.poll()
    phones.tick()
    rig.at(240)
    rig.feed.put("F0060555", type="ALARM/COMM", location="400 SAMPLE ST", units=("E63",),
                 times={"dispatched": T0 + 235})
    rig.poll()
    phones.tick()
    a, b = rig.iid("F0060001"), rig.iid("F0060555")
    assert a != b and status(rig, b) in ("pending", "active")
    rig.at(420)
    rig.feed.change("F0060001", aliases=("F0060555",), units=("E61", "E63"))
    rig.poll()
    gone = rig.cad.store.incident(b)
    assert (gone["status"], gone["disposition"]) == ("closed", "DUPLICATE")
    phones.check(b, a)


def test_a_dismissal_that_is_no_merge_still_says_cancelled(tmp_path, monkeypatch):
    rig, phones = rig_of(tmp_path, monkeypatch)
    card = rig.page("p1", PAGE)["id"]
    phones.tick()
    rig.clock.t += 3
    rig.cad.store.dismiss(card, operator="Lt. Test", reason="not a call")
    phones.tick()
    assert phones.payloads()[-1]["aps"]["alert"]["title"] == "Cancelled"
    assert rig.cad.store.q("SELECT 1 FROM incident_merges") == []


# -- one critical sound per call, whatever the order ------------------------------------------------------------------

ORDERS = [("county", "attached"), ("page", "swept"), ("county", "swept"), ("page", "merged"), ("county", "merged")]


@pytest.mark.parametrize("looked", [True, False], ids=["looked-between", "at-once"])
@pytest.mark.parametrize("later", [False, True], ids=["", "upgraded-later"])
@pytest.mark.parametrize("county_em", [False, True], ids=["county-quiet", "county-emergency"])
@pytest.mark.parametrize("page_em", [False, True], ids=["page-quiet", "page-emergency"])
@pytest.mark.parametrize("first, how", ORDERS, ids=[f"{f}-first-{h}" for f, h in ORDERS])
def test_exactly_one_critical_sound_when_either_side_is_an_emergency(tmp_path, monkeypatch, first, how, page_em,
                                                                     county_em, later, looked):
    if later and county_em:
        pytest.skip("it is an emergency already")
    rig, phones = rig_of(tmp_path, monkeypatch, number=how == "attached")
    # the county's "PCFD" is the whole department, as the station's data has it: the page's "full response" is no news
    monkeypatch.setattr(rig.cad.sources, "department_units", lambda: {"PCFD": "Port Chester FD"})
    # the page reads as HAZARD (odor of gas), the county's event is INVEST: each side's urgency by its type
    monkeypatch.setattr(rig.cad.lists, "is_emergency",
                        lambda typ, sub="": {"HAZARD": page_em, "INVEST": county_em}.get(typ, True))

    def look():
        if looked:
            phones.tick()

    def county(where, **kw):
        return feed_event(rig, "A1", where, ("PCFD",), typ="INVEST/GAS-ODOR", **kw)

    if first == "county":
        rig.at(20)
        a = county(FEED_AT if how == "attached" else ELSEWHERE)
        look()
        rig.at(60)
        card = rig.page("p1", PAGE)["id"]
    else:
        card = rig.page("p1", PAGE)["id"]
        look()
        rig.at(40)
        a = county(FEED_AT if how == "swept" else ELSEWHERE, dt=-20)
    if how == "attached":
        assert card == a
    elif how == "swept":
        if first == "county":
            look()
            rig.at(90)
            rig.feed.change("A1", location=FEED_AT)
            rig.poll()
        assert status(rig, card) == "dismissed"
    else:
        look()
        rig.cad.merge(card, {"into": a, "operator": "Lt. Test"})
    for _ in range(3):
        phones.tick()
    if later:
        rig.at(200)
        rig.cad.store.update_incident(a, {"emergency": True}, "Lt. Test")
        for _ in range(3):
            phones.tick()
    loud = [p for p in phones.payloads()
            if p["aps"].get("interruption-level") == "critical" and "sound" in p["aps"]]
    # both emergencies and already told as two calls before anything joined them: each sounded then
    two = page_em and county_em and looked and (how == "merged" or (first, how) == ("county", "swept"))
    assert len(loud) == 2 if two else len(loud) == int(page_em or county_em or later), [
        (p["aps"]["alert"]["title"], p["aps"]["interruption-level"], p["sizeup"]["phase"]) for p in phones.payloads()]
    rig.cad.store.close(a, rig.cad.store.lists.disposition_codes[0], operator="Lt. Test") \
        if status(rig, a) in ("pending", "active") else rig.cad.store.dismiss(a, operator="Lt. Test")
    told = len(phones.sns.sent)
    for _ in range(3):
        phones.tick()
    assert not [p for p in phones.payloads()[told:] if "sound" in p["aps"]]


def test_an_emergency_page_on_a_quiet_county_call_says_what_the_page_said(tmp_path, monkeypatch):
    rig, phones = rig_of(tmp_path, monkeypatch, number=True)
    # the county's "PCFD" is the whole department, as the station's data has it: the page's "full response" is no news
    monkeypatch.setattr(rig.cad.sources, "department_units", lambda: {"PCFD": "Port Chester FD"})
    monkeypatch.setattr(rig.cad.lists, "is_emergency", lambda typ, sub="": typ != "INVEST")
    rig.at(20)
    a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="INVEST/GAS-ODOR")
    phones.tick()
    was = rig.cad.store.incident(a)
    quiet = phones.payloads()[0]["aps"]["alert"]["title"]
    rig.at(60)
    assert rig.page("p1", PAGE)["id"] == a
    phones.tick()
    now = rig.cad.store.incident(a)
    said = phones.payloads()[-1]["aps"]
    assert said["interruption-level"] == "critical" and said["alert"]["title"] != quiet
    assert said["alert"]["title"].startswith(rig.cad.lists.name("event_types", "HAZARD"))
    assert (now["type"], now["subtype"], now["emergency"]) == (was["type"], was["subtype"], 0)


# -- an undone merge takes the page's urgency back off the call -------------------------------------------------------

@pytest.mark.parametrize("another", [False, True])
def test_an_undone_merge_takes_its_urgency_off_the_county_call(tmp_path, monkeypatch, another):
    rig, phones = rig_of(tmp_path, monkeypatch)
    monkeypatch.setattr(rig.cad.lists, "is_emergency", lambda typ, sub="": typ in ("HAZARD", "STRUCTURE"))
    rig.at(20)
    a = feed_event(rig, "A1", ELSEWHERE, ("PCFD",), typ="INVEST/GAS-ODOR")
    phones.tick()

    def titles():
        return [p["aps"]["alert"]["title"] for p in phones.payloads() if p["sizeup"].get("incident") == str(a)]

    county = titles()[-1]
    rig.at(60)
    card = rig.page("p1", PAGE)["id"]
    phones.tick()
    rig.cad.merge(card, {"into": a, "operator": "Lt. Test"})
    urgent = "SELECT type FROM incident_page_emergencies WHERE incident_id = ?"
    assert [r["type"] for r in rig.cad.store.q(urgent, (a,))] == ["HAZARD"]
    phones.tick()
    assert titles()[-1] != county
    if another:                                        # another emergency page is on the call too
        with rig.cad.store.tx() as db:
            db.execute("INSERT INTO source_reports (source, ref, rank, incident_id, first_seen, updated_at, data) SELECT source, "
                       "'other', rank, ?, first_seen, updated_at, ? FROM source_reports WHERE source = 'paging' LIMIT 1",
                       (a, '{"f": {"type": "STRUCTURE"}}'))
    rig.clock.t += 3
    rig.cad.merge(card, {"undo": True, "operator": "Lt. Test"})
    assert [r["type"] for r in rig.cad.store.q(urgent, (a,))] == (["STRUCTURE"] if another else [])
    phones.tick()
    assert (titles()[-1] == county) is not another


def test_an_undo_is_complete_when_the_urgency_record_cannot_be_updated(tmp_path, monkeypatch):
    rig, phones = rig_of(tmp_path, monkeypatch)
    monkeypatch.setattr(rig.cad.lists, "is_emergency", lambda typ, sub="": typ == "HAZARD")
    rig.at(20)
    a = feed_event(rig, "A1", ELSEWHERE, ("PCFD",), typ="INVEST/GAS-ODOR")
    rig.at(60)
    card = rig.page("p1", PAGE)["id"]
    rig.cad.merge(card, {"into": a, "operator": "Lt. Test"})

    def boom(*a, **kw):
        raise RuntimeError("disk")
    monkeypatch.setattr(rig.cad.sources, "_page_urgency_undone", boom)
    rig.cad.merge(card, {"undo": True, "operator": "Lt. Test"})
    assert status(rig, card) == "queued"
    assert rig.cad.store.q("SELECT 1 FROM page_merges WHERE undone_at IS NULL") == []
