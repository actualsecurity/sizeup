"""The radio after an airport pre-alert (#1462, context_bundle.radio_after): the channel it was heard on until it ended,
the channel it moved to, its event's radio; bounded, newest last. Invented aircraft, words and numbers only."""

from __future__ import annotations

import pytest

from sizeup import context_bundle as cb
from tests.test_cad import make_cad
from tests.test_intel import Clock

T0 = 1_800_000_000.0
WORDS = "Alert level one at Westchester County Airport, a King Air with a gear problem"


@pytest.fixture
def site(tmp_path):
    clock = Clock(T0)
    return make_cad(tmp_path, clock=clock), clock


def say(cad, tid, text, at, channel="60 Control"):
    cad.comms.record({"id": tid, "start": at, "end": at + 4, "source": channel, "talkgroup": None, "text": text})


def raise_alert(cad, clock, tid="a1"):
    say(cad, tid, WORDS, clock())
    cad.airport_watch.heard_radio({"id": tid, "channel": "60 Control", "talkgroup": None, "start": clock(), "text": WORDS})
    return cad.airport_alerts.state()["open"][0]


def radio(cad, a):
    return cb.radio_after(cad, cad.airport_alerts.get(a["id"]))


def test_later_transmissions_until_it_ended_then_no_more(site):
    cad, clock = site
    a = raise_alert(cad, clock)
    say(cad, "x0", "Sample words before", T0 - 30)
    say(cad, "b1", "Car nine nine zero one responding", T0 + 20)
    say(cad, "o1", "Other channel words", T0 + 25, channel="Sample Channel")
    clock.t = T0 + 120
    r = radio(cad, a)
    assert [(t["id"], t["evidence"]) for t in r["items"]] == [("a1", True), ("b1", False)]
    assert r["open"] and r["following"]["since"] == T0 and r["ended"] is None
    assert r["items"][1]["audio_gone"] is True
    cad.airport_alerts.end_id(a["id"], "60 Control: alert canceled, sample words")
    say(cad, "c1", "Still on the air", T0 + 200)
    say(cad, "d1", "Long after", T0 + 120 + cb.RADIO_TAIL_S + 30)
    clock.t = T0 + 3000
    r = radio(cad, a)
    assert [t["id"] for t in r["items"]] == ["a1", "b1", "c1"]
    assert r["ended"] == {"code": "canceled", "words": "Alert canceled", "at": T0 + 120}
    assert not r["open"] and r["following"] is None


def test_bounded_newest_kept(site):
    cad, clock = site
    a = raise_alert(cad, clock)
    for i in range(cb.CAP["radio"] + 15):
        say(cad, f"n{i:03d}", "Sample words", T0 + 10 + i)
    clock.t = T0 + 600
    r = radio(cad, a)
    later = [t["id"] for t in r["items"] if not t["evidence"]]
    assert len(later) == cb.CAP["radio"] and later[-1] == f"n{cb.CAP['radio'] + 14:03d}" and r["capped"]


def test_its_events_radio_and_the_move(site):
    cad, clock = site
    a = raise_alert(cad, clock)
    iid = cad.create({"type": "AIRPORT"})["id"]
    with cad.store.tx() as db:
        db.execute("UPDATE airport_alerts SET incident_id = ? WHERE id = ?", (iid, a["id"]))
    say(cad, "e1", "Sample unit on location", T0 + 700, channel="Sample Channel")
    with cad.store.tx() as db:
        db.execute("INSERT INTO radio_links (traffic_id, incident_id, why, unit) VALUES ('e1', ?, 'manual', '')", (iid,))
    say(cad, "h1", "Left behind on sixty", T0 + 800)
    clock.t = T0 + 900
    r = radio(cad, a)
    assert r["moved"]["how"] == "event" and r["moved"]["at"] == T0 + 700
    assert [(t["id"], t["phase"]) for t in r["items"]] == [("a1", "heard"), ("e1", "event")]
    assert r["open"] and r["following"]["since"] == T0 + 700


def test_a_spoken_switch_moves_it_only_with_the_airport_in_it(site, monkeypatch):
    cad, clock = site
    monkeypatch.setattr(cad.opchan, "names", lambda: {9031: "Fire/EMS 31"})
    a = raise_alert(cad, clock)
    say(cad, "s0", "Structure units switch to fire 31", T0 + 30)         # another call's
    say(cad, "s1", "Airport units switch to fire 31", T0 + 60)
    say(cad, "s2", "Left on sixty", T0 + 90)
    cad.comms.record({"id": "t1", "start": T0 + 100, "end": T0 + 104, "source": "Fire/EMS 31", "talkgroup": 9031,
                      "text": "Sample units on the new channel"})
    clock.t = T0 + 200
    r = radio(cad, a)
    assert r["moved"] == {"channel": "Fire/EMS 31", "at": T0 + 60, "how": "said"}
    assert [(t["id"], t["phase"]) for t in r["items"]] == [("a1", "heard"), ("s0", "heard"), ("s1", "heard"), ("t1", "moved")]


def test_a_fault_leaves_the_bundle_without_it(site, monkeypatch):
    cad, clock = site
    a = raise_alert(cad, clock)
    monkeypatch.setattr(cb, "radio_after", lambda *x, **k: 1 / 0)
    out = cb.build(cad, "airport", a["id"])
    assert out["radio"]["empty"] == "not read" and out["trigger"]["items"]


@pytest.mark.parametrize("status,note,code", [
    ("ended", "ADS-B: landed at HPN", "landed"), ("ended", "60 Control: the aircraft is down safely", "landed"),
    ("ended", "60 Control: the King Air landed, cancel the alert", "landed"),
    ("ended", "60 Control: alert canceled, aircraft is on the ground", "landed"),
    ("ended", "60 Control: alert canceled, the aircraft has not landed", "canceled"),
    ("ended", "60 Control: alert canceled, it hasn't landed", "canceled"),
    ("ended", "60 Control: cancel the alert, the aircraft will be landing shortly", "canceled"),
    ("ended", "60 Control: alert canceled, he will be on the ground in ten", "canceled"),
    ("ended", "60 Control: cancel the alert, another aircraft landed", "canceled"),
    ("ended", "60 Control: cancel the alert", "canceled"), ("ended", "ADS-B: squawk ended (now 1200)", "cleared"),
    ("ended", "ADS-B: left the area (no longer received)", "left"), ("dismissed", "Sample words", "dismissed"),
    ("expired", "", "expired"), ("accepted", "", "event")])
def test_how_it_ended_is_fixed_words(status, note, code):
    assert cb.ended({"status": status, "note": note, "outcome_at": T0}) == {"code": code, "words": cb.ENDED[code], "at": T0}
