"""The radio after an airport pre-alert (#1462, context_bundle.radio_after): the channel it was heard on until it ended,
the channel it moved to, its event's radio; bounded, newest last. Invented aircraft, words and numbers only."""

from __future__ import annotations

import json

import pytest

from sizeup import context_bundle as cb
from sizeup.push import sources as push_sources
from tests.test_cad import make_cad
from tests.test_intel import Clock
from tests.test_intel_page import save
from tests.test_prealert_info import STATIC, needs_node, run_node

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
    assert r["moved"].pop("source").startswith("p25:westchester:")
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
    ("ended", "60 Control: cancel the alert", "canceled"), ("ended", "ADS-B: squawk ended (now 1200)", "cleared"),
    ("ended", "ADS-B: left the area (no longer received)", "left"), ("dismissed", "Sample words", "dismissed"),
    ("expired", "", "expired"), ("accepted", "", "event")])
def test_how_it_ended_is_fixed_words(status, note, code):
    assert cb.ended({"status": status, "note": note, "outcome_at": T0}) == {"code": code, "words": cb.ENDED[code], "at": T0}


LONG = "alert level one is canceled, alert level one is canceled, " * 2


@pytest.mark.parametrize("data,note,code", [
    # the note keeps only the start of what was said: the transmission is read
    ({"snippets": [{"text": "Alert 1"}, {"text": LONG + "the plane landed"}]}, LONG[:120], "landed"),
    ({"snippets": [{"text": LONG + "the plane has not landed"}]}, LONG[:120], "canceled"),
    # by the alert's own type and callsign, never another aircraft's
    ({"alert_level": {"type": "Citation"}}, "the Citation landed without incident", "landed"),
    ({"alert_level": {"type": "Citation"}}, "the King Air landed without incident", "canceled"),
    ({"aircraft": [{"callsign": "N123SA"}]}, "alert canceled, N123SA has landed", "landed"),
    ({"aircraft": [{"callsign": "N123SA"}]}, "alert canceled, N456CD has landed", "canceled"),
    # (one only guessed on ADS-B is not the alert's own; one a person picked is, #1463)
    ({"aircraft": [{"callsign": "N123SA", "found": "fits"}]}, "alert canceled, N123SA has landed", "canceled"),
    ({"aircraft": [{"callsign": "N123SA", "found": "pick"}]}, "alert canceled, N123SA has landed", "landed"),
    # a row that can't be read whole: by the note
    ({"aircraft": [None], "snippets": None}, "alert canceled, the aircraft landed", "landed"),
    ({"snippets": [None]}, "alert canceled", "canceled"), (None, "alert canceled, the aircraft landed", "landed")])
def test_a_landing_said_by_60_control_is_a_landing_everywhere(data, note, code):
    for raw in (data, json.dumps(data)):                       # (the app's list has the row as stored)
        got = cb.ended({"status": "ended", "note": f"60 Control: {note}", "outcome_at": T0, "title": "HPN Alert 1", "data": raw})
        assert got == {"code": code, "words": cb.ENDED[code], "at": T0}
        assert push_sources.how_ended({"status": "ended", "note": f"60 Control: {note}", "outcome_at": T0, "data": raw}
                                      ).startswith(cb.ENDED[code])


def test_the_push_has_no_table_of_its_own():
    assert not hasattr(push_sources, "ENDED") and push_sources.ended_as is cb.ended


def test_an_intel_prealert_has_the_same_shape(site):
    cad, clock = site
    cad.comms.context_broadcast = True
    say(cad, "p1", "Sample report of a thing", T0, channel="Sample Police")
    say(cad, "p2", "Sample units on scene", T0 + 40, channel="Sample Police")
    say(cad, "q1", "Elsewhere", T0 + 50, channel="Sample Channel")
    e = save(cad, source_key=cad.store.one("SELECT source FROM radio_traffic WHERE id = 'p1'")["source"],
             traffic_ids=["p1"], first_at=T0, last_at=T0, until=T0 + 3600)
    clock.t = T0 + 100
    r = cb.build(cad, "intel", e.id)["radio"]
    assert [(t["id"], t["evidence"]) for t in r["items"]] == [("p1", True), ("p2", False)]
    assert r["open"] and r["ended"] is None and r["following"]["since"] == T0
    assert set(r["following"]) == {"channel", "source", "since"} and r["following"]["source"]
    assert set(r) == set(cb.radio_after(cad, raise_alert(cad, clock, "a9")))


@pytest.mark.parametrize("note,code", [
    ("Squawk cleared (now 1200)", "cleared"), ("Emergency cleared", "cleared"), ("Ended: no longer reported", "lost"),
    ("Ended: left the area", "ended"), ("", "ended")])
def test_an_ended_squawk_never_reads_cleared_unless_it_was(site, note, code):
    cad, clock = site
    cad.comms.context_broadcast = True
    e = save(cad, pack="airport", category="squawk", subject="airport:squawk:abc123", source_key="adsb", traffic_ids=[],
             status="ended", note=note, first_at=T0, last_at=T0)
    assert cb.build(cad, "intel", e.id)["radio"]["ended"]["code"] == code


def test_a_long_run_keeps_the_first_and_the_newest(site):
    cad, clock = site
    a = raise_alert(cad, clock)
    for i in range(100):
        say(cad, f"c{i:03d}", f"Sample traffic number {i}", T0 + 1 + i)
    clock.t = T0 + 150
    r = radio(cad, a)
    later = [t["id"] for t in r["items"] if not t["evidence"]]
    assert r["capped"] and len(later) == cb.CAP["radio"]
    assert later[:2] == ["c000", "c001"] and later[cb.RADIO_HEAD - 1] == f"c{cb.RADIO_HEAD - 1:03d}" and later[-1] == "c099"


def test_an_early_switch_is_found_under_any_amount_of_traffic(site, monkeypatch):
    cad, clock = site
    monkeypatch.setattr(cad.opchan, "names", lambda: {9031: "Fire/EMS 31"})
    a = raise_alert(cad, clock)
    say(cad, "sw", "Airport units switch to fire 31", T0 + 30)
    for i in range(100):
        say(cad, f"b{i:03d}", f"Sample traffic number {i}", T0 + 40 + i)
    clock.t = T0 + 200
    r = radio(cad, a)
    assert r["moved"] and r["moved"]["channel"] == "Fire/EMS 31" and r["following"]["channel"] == "Fire/EMS 31"


@pytest.mark.parametrize("before, kept, capped", [(0, 1, False), (100, cb.CAP["radio"], True)])
def test_what_came_before_a_switch_is_kept_whatever_came_after_it(site, monkeypatch, before, kept, capped):
    cad, clock = site
    monkeypatch.setattr(cad.opchan, "names", lambda: {9031: "Fire/EMS 31"})
    a = raise_alert(cad, clock)
    for i in range(before):
        say(cad, f"n{i:03d}", f"Sample traffic number {i}", T0 + 1 + i)
    say(cad, "sw", "Airport units switch to fire 31", T0 + 110)
    for i in range(100):                                                # the old channel goes on with other calls
        say(cad, f"z{i:03d}", f"Other traffic number {i}", T0 + 120 + i)
    clock.t = T0 + 300
    r = radio(cad, a)
    later = [t["id"] for t in r["items"] if not t["evidence"]]
    assert r["moved"]["channel"] == "Fire/EMS 31" and later[-1] == "sw" and len(later) == kept
    assert r["capped"] is capped and not [t for t in later if t.startswith("z")]
    if before:
        assert later[:2] == ["n000", "n001"] and later[-2] == "n099"


# ---- More info follows ---------------------------------------------------------------------------------------------------


@needs_node
def test_the_page_reads_again_through_redraws_and_a_failed_read():
    """A live trail redraws the page every 2 s: the 15 s read must not start over each time; a failed read is tried again."""
    bundle = {"event": {"kind": "airport", "id": 1}, "radio": {"open": True, "items": []}}
    script = r"""
const timers = [];
global.setTimeout = (f, ms) => { timers.push({ f, ms, on: true }); return timers.length; };
global.clearTimeout = (i) => { if (timers[i - 1]) timers[i - 1].on = false; };
""" + (STATIC / "prealert-info.js").read_text() + r"""
let fail = false, reads = 0;
global.api = async () => { reads++; if (fail) throw new Error("no"); return IN; };
const flush = () => new Promise((r) => setImmediate(r));
const due = () => timers.filter((t) => t.on && t.ms === 15000);
(async () => {
  await PrealertInfo.open("airport/1").catch(() => {});
  const first = due().length;
  for (let i = 0; i < 5; i++) { try { PrealertInfo.render(IN); } catch (_) { /* (the stand-in DOM) */ } }
  const after = { due: due().length, made: timers.filter((t) => t.ms === 15000).length };
  fail = true;
  let t = due()[0]; t.on = false; t.f(); await flush(); await flush();
  const again = due().length;
  fail = false;
  t = due()[0]; t.on = false; t.f(); await flush(); await flush();
  console.log(JSON.stringify({ first, after, again, last: due().length, reads }));
  process.exit(0);
})();
"""
    out = run_node(script, bundle)
    assert out == {"first": 1, "after": {"due": 1, "made": 1}, "again": 1, "last": 1, "reads": 3}


@pytest.mark.parametrize("status,note,code", [
    ("ended", "", "called_off"), ("ended", "possibly cancelled", "called_off"), ("ended", "source withdrawn", "ended"),
    ("ended", "moved", "ended"), ("dismissed", "", "dismissed"), ("expired", "possibly cancelled", "expired")])
def test_an_intel_prealert_called_off_on_the_radio_says_so(site, status, note, code):
    cad, clock = site
    cad.comms.context_broadcast = True
    e = save(cad, status=status, note=note, first_at=T0, last_at=T0, updated_at=T0 + 5)
    end = cb.build(cad, "intel", e.id)["radio"]["ended"]
    assert (end["code"], end["words"]) == (code, cb.ENDED[code])
