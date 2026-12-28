"""60 Control's alert level: its aircraft found on ADS-B (#1463, sizeup/alert_aircraft.py). The tail or callsign heard,
else the only arriving one of the type, else the only arriving one that fits; never a guess between two; a person's pick
stands. Nothing about the pre-alert's raising, pushing or ending changes. Invented aircraft, words and numbers only."""

from __future__ import annotations

import json

import pytest

from sizeup.cad.api import DOES, CadApi
from sizeup.cad.store import CadError
from tests.test_aircraft_follow import LOADED, MAP, STATIC, hub_answer, map_input, needs_node, run_node
from tests.test_airport_watch import World

AT = "Alert level one at Westchester County Airport, "


def plane(hx, tail, typ, **kw):
    return {"hex": hx, "flight": tail, "reg": tail, "type": typ, "lat": 41.02, "lon": -73.69, "alt": 1800, "gs": 110,
            "trk": 340, "vr": -600, "phase": "arriving", "rwy": "34", "dist": 4.0, **kw}


@pytest.fixture
def world():
    w = World()
    w.planes[:] = []
    return w


def say(w, s, text):
    w.n += 1
    t = w.at(s)
    w.cad._airport_radio({"id": f"r{w.n}", "channel": "Fire/EMS 15", "talkgroup": 307, "start": t, "text": text})


def data(w):
    return w.open()[0]["data"]


def found(w):
    a = data(w).get("aircraft") or []
    return (a[0].get("hex"), a[0].get("found"), a[0].get("status")) if a else None


def cands(w):
    return [c["hex"] for c in data(w).get("candidates") or []]


def tick(w, s):
    w.cad.alert_aircraft.tick(w.planes, w.at(s))


def test_the_tail_heard_is_identified_whatever_else_is_arriving(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22", phase="near"), plane("a00002", "N456CD", "SR22")]
    say(world, 0, AT + "November one two three sierra alpha with a rough running engine")
    assert found(world) == ("a00001", "tail", "identified")
    a = data(world)["aircraft"][0]
    assert (a["lat"], a["alt"], a["gs"], a["dist"]) == (41.02, 1800, 110, 4.0) and a["pos_at"]


def test_the_only_arriving_one_of_the_type_is_probable(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22"), plane("a00002", "N456CD", "C68A"),
                       plane("a00003", "N202BB", "SR22", phase="departing")]
    say(world, 0, AT + "a Cirrus with a rough running engine")
    assert found(world) == ("a00001", "type", "probable") and not cands(world)


def test_two_of_the_type_are_candidates_never_a_guess(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22"), plane("a00002", "N202BB", "SR22", dist=7.0)]
    say(world, 0, AT + "a Cirrus with a gear problem")
    tick(world, 10)
    assert found(world) is None and cands(world) == ["a00001", "a00002"]
    world.planes.pop()                                   # one gone: still no guess
    tick(world, 30)
    assert found(world) is None
    say(world, 40, "The aircraft is November two zero two bravo bravo")   # ... until the radio says which (gone: heard)
    assert found(world) is None
    say(world, 50, "Correction, the aircraft is November one two three sierra alpha")
    assert found(world) == ("a00001", "tail", "identified")


def test_a_number_heard_for_an_sr22(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22"), plane("a00002", "N456CD", "C68A")]
    say(world, 0, AT + "a single-engine 22 with a rough running engine")
    assert found(world) == ("a00001", "type", "probable")


def test_a_number_two_planes_end_in_is_not_taken(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22"), plane("a00002", "N456CD", "SR22")]
    say(world, 0, AT + "a single-engine 22 with a rough running engine")
    assert found(world) is None and not cands(world)


def test_the_only_arriving_one_that_fits_the_runway_and_distance(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22", rwy="16"), plane("a00002", "N456CD", "C68A", dist=5.2),
                       plane("a00003", "N202BB", "BE20", dist=14.0)]
    say(world, 0, AT + "aircraft with a flap problem, five mile final runway three four")
    assert found(world) == ("a00002", "fits", "probable")


def test_nothing_said_about_it_takes_nothing(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "standby")
    tick(world, 10)
    assert found(world) is None and not cands(world)


def test_it_arrives_after_the_declaration(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22", phase="near")]
    say(world, 0, AT + "a Cirrus")
    assert found(world) is None
    world.planes[0]["phase"] = "arriving"
    tick(world, 60)
    assert found(world) == ("a00001", "type", "probable")


def test_followed_live_then_lost_keeps_its_time_and_landed_ends_nothing(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "November one two three sierra alpha, a Cirrus")
    before = world.open()[0]
    world.planes[0].update(dist=2.0, alt=900)
    tick(world, 30)
    assert kept(world, before["id"])["alt"] == 900
    seen = kept(world, before["id"])["pos_at"]
    gone = world.planes.pop()
    tick(world, 300)
    assert kept(world, before["id"])["pos_at"] == seen
    world.planes[:] = [dict(gone, phase="ground", alt="ground", dist=0.4)]
    tick(world, 330)
    row = world.open()[0]
    assert row["status"] == "open" and row["data"]["aircraft"][0]["landed_at"] == world.t0 + 330
    assert row["updated_at"] == before["updated_at"] and len(world.push.sent) == 1     # expiry and pushes as before


def test_a_pick_stands_until_a_person_changes_it(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22"), plane("a00002", "N202BB", "SR22"),
                       plane("a00003", "N456CD", "C68A")]
    say(world, 0, AT + "a Cirrus")
    pid = world.open()[0]["id"]
    with pytest.raises(CadError):
        world.cad.alert_aircraft.pick(pid, {"hex": "ffffff"})
    world.cad.alert_aircraft.pick(pid, {"hex": "a00002", "operator": "Sam"})
    assert found(world) == ("a00002", "pick", "identified")
    say(world, 20, "Aircraft is a Citation on final at the airport")
    tick(world, 30)
    assert found(world) == ("a00002", "pick", "identified")
    say(world, 40, "The aircraft is November four five six charlie delta")
    assert found(world) == ("a00002", "pick", "identified")      # ... an exact tail too: until a person changes it


def test_a_probable_one_the_radio_then_contradicts_is_found_again(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22"), plane("a00002", "N456CD", "C68A", phase="near")]
    say(world, 0, AT + "a Cirrus")
    world.planes[1]["phase"] = "arriving"
    say(world, 30, "Correction, the aircraft at the airport is a Citation")
    assert found(world) == ("a00002", "type", "probable")


def test_the_found_type_never_enters_the_alerts_title_or_event(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "five mile final runway three four")
    say(world, 30, "Upgrade to an alert level two at the airport")
    assert "SR22" not in world.open()[0]["title"]
    assert not world.incidents()[0]["acft_type"]


def test_a_fault_never_touches_the_alert(world, monkeypatch):
    monkeypatch.setattr(world.cad.alert_aircraft, "_heard", lambda *a: 1 / 0)
    say(world, 0, AT + "a Cirrus")
    assert world.open()[0]["status"] == "open" and len(world.push.sent) == 1


# ---- the page, in node -------------------------------------------------------------------------------------------------


@needs_node
def test_the_card_says_how_sure_shows_it_live_or_its_last_fix_and_offers_the_candidates(tmp_path):
    a = {"callsign": "N123SA", "type": "SR22", "hex": "a00001", "found": "type", "status": "probable", "dist": 4.0,
         "alt": 1800, "gs": 110, "pos_at": 1000.0, "phase": "arriving"}
    base = {"level": "high", "title": "HPN Alert 1", "source": "radio", "source_name": "60 Control", "confidence": 1.0,
            "at": 1.0, "count": 1}
    lines = [["Alert", "declared"]]
    items = [{**base, "id": 1, "data": {"lines": lines, "aircraft": [a]}},
             {**base, "id": 2, "data": {"lines": lines, "aircraft": [dict(a, pos_at=700.0)]}},
             {**base, "id": 3, "data": {"lines": lines, "candidates": [a, dict(a, hex="a00002", callsign="N202BB")]}}]
    o = run_node(tmp_path, ["airport-alerts.js"], r"""
window.AircraftLayer = { alerts() {}, hover() {}, follow() {} };
const sent = [];
const list = new El("ol");
AirportAlerts.column(list, { open: IN.items }, { api: async (...x) => sent.push(x), operator: () => "Sam", time: () => "",
                                                 readonly: false, now: () => 1010 });
out.lines = list.children.map((li) => li.find("aa-acft").map((e) => e.textContent));
list.children[2].find("aa-pick")[1].fire("click");
out.sent = sent;
""", {"items": items})
    assert o["lines"][0] == ["N123SA (SR22) · 4 NM · 1,800 ft · 110 kt · arriving · probable"]
    assert o["lines"][1] == ["N123SA (SR22) · last fix 5 min · probable"]
    assert o["lines"][2][0] == "Which aircraft? 2 fit"
    assert o["sent"] == [["POST", "/api/cad/airport-alert/3/aircraft", {"hex": "a00002", "operator": "Sam"}]]


@needs_node
@pytest.mark.parametrize("who,goes", [("free", 1), ("call open", 0), ("moving the map", 0), ("an event's map", 0)])
def test_the_overview_goes_to_it_once_unless_a_person_is_busy(tmp_path, who, goes):
    d, _ly, _clock = hub_answer()
    items = [{"id": 1, "level": "high", "data": {"alert_level": {"level": 1}, "aircraft": [
        {"hex": "a00001", "callsign": "N123SA", "lat": 41.02, "lon": -73.69, "found": "tail"}]}}]
    setup = {"call open": 'global.cad = { mode: "view" };', "moving the map": 'control.map.emit("movestart", { originalEvent: {} });'}
    o = run_node(tmp_path, ["motion.js", "glide.js", "mapfollow.js", "aircraft.js"], LOADED + setup.get(who, "") + r"""
(async () => {
  await AircraftLayer.load();
  AircraftLayer.alerts(IN.items);
  IN.items[0].data.aircraft[0].lat = 41.03;
  AircraftLayer.alerts(IN.items);                            // followed on: gone to once only
  await flush();
  out.eases = rec.eases.map((e) => e.center);
  console.log(JSON.stringify(out)); process.exit(0);
})();
""", map_input(d, items=items, profile="incident" if who == "an event's map" else "overview"), pre=MAP)
    assert o["eases"] == [[-73.69, 41.02]] * goes


@needs_node
def test_the_overview_map_goes_to_it_even_when_it_is_made_after_the_alert_came(tmp_path):
    """The page's first state can come before its map: the next one, the same, still takes the map there (once)."""
    d, _ly, _clock = hub_answer()
    items = [{"id": 7, "level": "high", "at": 1.0, "data": {"alert_level": {"level": 1},
              "aircraft": [{"hex": "a00001", "callsign": "N123SA", "lat": 41.02, "lon": -73.69}]}}]
    body = """
window.AircraftLayer.alerts(IN.items);                    // no map yet
const m = group.attach(control);
window.AircraftLayer.alerts(IN.items);
window.AircraftLayer.alerts(IN.items);
out.eases = rec.eases.map((e) => e.center);
setTimeout(() => process.exit(0), 0);                    // (the layer polls on: the answer is printed first)
"""
    got = run_node(tmp_path, ["motion.js", "glide.js", "mapfollow.js", "aircraft.js"], body, {**map_input(d), "items": items}, pre=MAP)
    assert got["eases"] == [[-73.69, 41.02]]


# ---- followed once it is a call ---------------------------------------------------------------------------------------


def events(w):
    return w.cad.airport_alerts.state(w.clock.t)["events"]


def accepted(w, level="two"):
    """An alert level with its aircraft found, accepted: (pre-alert id, its event)."""
    w.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(w, 0, f"Alert level {level} at Westchester County Airport, November one two three sierra alpha, a Cirrus")
    pid = w.open()[0]["id"]
    out = w.cad.airport_alert(pid, "accept", {"operator": "Sam"})
    return pid, w.cad.store.incident(out["incident"]["id"])


def stored(w, pid):
    return w.cad.airport_alerts.get(pid)["data"]["aircraft"][0]


def kept(w, pid):
    """Where it is: the stored entry, with where the finder last saw it."""
    return w.cad.alert_aircraft.overlay(pid, stored(w, pid))


def unchanged(w, inc):
    now = w.cad.store.incident(inc["id"])
    return all(now[k] == inc[k] for k in ("status", "address", "lat", "lon", "type", "subtype"))


def test_an_accepted_prealert_keeps_its_aircraft_live(world):
    pid, inc = accepted(world)
    pushes = len(world.push.sent)
    world.planes[0].update(dist=2.0, alt=900, lat=41.04)
    tick(world, 30)
    assert (kept(world, pid)["dist"], kept(world, pid)["alt"]) == (2.0, 900)
    [e] = events(world)
    assert (e["id"], e["event_id"], e["data"]["aircraft"][0]["hex"]) == (pid, inc["id"], "a00001")
    assert not world.open() and unchanged(world, inc) and len(world.push.sent) == pushes


def test_an_expired_one_and_one_merged_into_another_call_are_followed_until_that_closes(world):
    pid, inc = accepted(world)
    with world.cad.store.tx() as db:
        db.execute("UPDATE airport_alerts SET status = 'expired' WHERE id = ?", (pid,))
    county = world.cad.create({"type": "AIRPORT", "operator": "Sam"})
    world.cad.store.dismiss(inc["id"], operator="Sam", reason="same call")
    with world.cad.store.tx() as db:                       # (as a merge records it: Store._merged)
        world.cad.store._merged(db, inc["id"], county["id"], world.clock.t)
    world.planes[0].update(dist=1.5)
    tick(world, 30)
    assert kept(world, pid)["dist"] == 1.5 and events(world)[0]["event_id"] == county["id"]
    world.cad.store.close(county["id"], "COMPLETE", "Sam")
    world.planes[0].update(dist=0.5)
    tick(world, 60)
    assert kept(world, pid)["dist"] == 1.5 and not events(world)


def test_landed_and_slow_it_is_followed_no_longer(world):
    pid, _inc = accepted(world)
    world.planes[0].update(phase="ground", alt="ground", gs=70, dist=0.2)
    tick(world, 30)
    assert kept(world, pid)["landed_at"] and not kept(world, pid).get("down_at")
    world.planes[0].update(gs=15)
    tick(world, 40)
    assert kept(world, pid)["down_at"]
    world.planes[0].update(phase="departing", alt=900, gs=120, dist=2.0)
    tick(world, 900)
    assert kept(world, pid)["alt"] == "ground"


def test_not_heard_for_long_its_last_fix_stays_and_it_is_not_taken_up_again(world):
    pid, _inc = accepted(world)
    tick(world, 10)
    fix = kept(world, pid)
    gone = world.planes.pop()
    tick(world, 300)
    assert kept(world, pid) == fix
    tick(world, 700)
    world.planes[:] = [dict(gone, dist=9.0, pos_at=world.clock.t + 1)]
    tick(world, 800)
    assert (kept(world, pid)["dist"], kept(world, pid)["pos_at"]) == (fix["dist"], fix["pos_at"])


def test_a_pick_stands_and_can_be_made_once_it_is_a_call(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22"), plane("a00002", "N202BB", "SR22", dist=7.0)]
    say(world, 0, "Alert level two at Westchester County Airport, a Cirrus with a gear problem")
    pid = world.open()[0]["id"]
    world.cad.airport_alert(pid, "accept", {"operator": "Sam"})
    world.cad.alert_aircraft.pick(pid, {"hex": "a00002", "operator": "Sam"})
    say(world, 60, "Alert level two, the Cirrus is on a five mile final")
    world.planes[1].update(dist=3.0)
    tick(world, 90)
    a = kept(world, pid)
    assert (a["hex"], a["found"], a["dist"]) == ("a00002", "pick", 3.0)


def test_a_dismissed_one_is_not_followed(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "a Cirrus with a rough running engine")
    pid = world.open()[0]["id"]
    world.cad.airport_alert(pid, "dismiss", {"operator": "Sam"})
    world.planes[0].update(dist=1.0)
    tick(world, 30)
    assert kept(world, pid)["dist"] == 4.0 and not events(world)


# ---- the push ---------------------------------------------------------------------------------------------------------


def test_the_push_is_sent_before_adsb_is_asked_and_a_broken_picture_never_stops_it(world):
    before = []
    heard = world.cad.alert_aircraft.heard
    world.cad.alert_aircraft.heard = lambda t, row: (before.append(len(world.push.sent)), heard(t, row))
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "a Cirrus with a rough running engine")
    assert before == [1] and "N123SA" not in str(world.push.sent[0]) and found(world)[0] == "a00001"


def test_no_picture_at_all_and_the_push_still_goes(world):
    def broken():
        raise RuntimeError("no ADS-B")
    world.w._planes = broken
    say(world, 0, AT + "a Cirrus with a rough running engine")
    assert len(world.push.sent) == 1


def test_a_probable_aircraft_reads_as_probable_in_the_next_push(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "a Cirrus with a rough running engine")
    say(world, 120, "Upgrading to an alert level two at Westchester County Airport")
    last = world.push.sent[-1]
    title, body = last[0], last[1]
    assert len(world.push.sent) == 2 and "N123SA" not in title
    assert "Probable aircraft N123SA (SR22)" in body and body.count("N123SA") == 1


# ---- the wrong plane --------------------------------------------------------------------------------------------------


def test_the_tail_named_is_not_on_adsb_no_similar_one_is_ringed_until_it_is_named_right(world):
    world.planes[:] = [plane("a00001", "N456CD", "SR22"), plane("a00002", "N202BB", "SR22", dist=7.0)]
    say(world, 0, AT + "a Cirrus, November one two three sierra alpha, rough running engine")
    assert found(world) is None and not cands(world)
    world.planes[0].update(phase="ground", alt="ground", dist=0.1)          # one lands before the alert's aircraft
    say(world, 60, "Alert level one, the Cirrus is still inbound")
    tick(world, 70)
    assert found(world) is None
    world.planes.append(plane("a00003", "N123SA", "SR22", dist=9.0))
    say(world, 120, "The aircraft is November one two three sierra alpha")
    assert found(world) == ("a00003", "tail", "identified")


def test_a_probable_ring_goes_when_the_tail_named_is_another(world):
    world.planes[:] = [plane("a00001", "N456CD", "SR22")]
    say(world, 0, AT + "a Cirrus with a rough running engine")
    assert found(world) == ("a00001", "type", "probable")
    say(world, 60, "The aircraft is November one two three sierra alpha")
    assert found(world) is None


def test_one_of_two_that_fitted_lands_and_the_other_is_not_taken_for_it(world):
    world.planes[:] = [plane("a00001", "N456CD", "SR22"), plane("a00002", "N202BB", "SR22", dist=7.0)]
    say(world, 0, AT + "a Cirrus with a gear problem")
    world.planes[0].update(phase="ground", alt="ground", dist=0.1)
    say(world, 60, "Alert level one, the Cirrus is still inbound")
    say(world, 90, "Alert level one, standing by for the Cirrus")
    tick(world, 100)
    assert found(world) is None
    say(world, 120, "The aircraft is November two zero two bravo bravo")
    assert found(world) == ("a00002", "tail", "identified")


@needs_node
def test_an_events_map_and_page_show_its_alerts_aircraft(tmp_path):
    d, _ly, _clock = hub_answer()
    a = {"id": 7, "level": "high", "status": "accepted", "event_id": 41, "at": 1.0, "data": {"alert_level": {"level": 2},
         "aircraft": [{"hex": "a00001", "callsign": "N123SA", "lat": 41.02, "lon": -73.69, "dist": 3.4, "alt": 1800,
                       "found": "tail", "status": "identified"}]}}
    body = """
const m = group.attach(control);
const A = window.AircraftLayer;
const inst = [...A.maps][0];
A.alerts(IN.items);
out.none = inst.isOn();
control.focused = { id: 40 }; out.other = inst.isOn();
control.focused = { id: 41, lat: 41.07, lon: -73.71 }; out.mine = inst.isOn();
out.eases = rec.eases.length;
out.frame = A.framePoints(control.focused);
inst.sync(); inst.sync();
out.asked = rec.fired.filter((t) => t === "sizeup:aircraft").length;
setTimeout(() => process.exit(0), 0);
"""
    got = run_node(tmp_path, ["motion.js", "glide.js", "mapfollow.js", "aircraft.js"], body,
                   {**map_input(d, profile="incident"), "items": [a]}, pre=MAP)
    assert got == {"none": False, "other": False, "mine": True, "eases": 0, "frame": [[-73.69, 41.02]], "asked": 1}
    page = run_node(tmp_path, ["airport-alerts.js"], """
const box = new El("div");
const deps = { readonly: false, operator: () => "Sam", now: () => 2 };
window.AirportAlerts.event(box, { open: [], events: IN.items }, { id: 41 }, deps);
out.text = box.textContent; out.hidden = box.hidden;
window.AirportAlerts.event(box, { open: [], events: IN.items }, { id: 40 }, deps);
out.other = box.hidden;
""", {"items": [a]})
    assert "N123SA" in page["text"] and "3.4 NM · 1,800 ft" in page["text"] and not page["hidden"] and page["other"]


# ---- #1477's review ---------------------------------------------------------------------------------------------------


def test_the_tower_hearing_it_later_joins_the_same_row_and_pushes_once(world):
    world.planes[:] = [dict(world.plane, flight="N123AB")]
    say(world, 0, AT + "a Citation")
    assert found(world) == ("a0b1c2", "type", "probable") and len(world.push.sent) == 1
    world.atc(20, "November one two three alpha bravo going around, we have smoke in the cockpit")
    assert len(world.alerts.state(world.clock.t)["items"]) == 1 and len(world.push.sent) == 1
    [a] = data(world)["aircraft"]
    assert a["callsign"] == "N123AB" and "found" not in a          # the tower's replaced the guess


def test_a_pick_is_kept_when_the_tower_joins(world):
    world.planes[:] = [world.plane, plane("a00002", "N456CD", "C68A")]
    say(world, 0, AT + "a Citation")
    pid = world.open()[0]["id"]
    world.cad.alert_aircraft.pick(pid, {"hex": "a00002"})
    world.atc(20, "November one two three alpha bravo going around, we have smoke in the cockpit")
    world.w.tick(world.planes, world.at(30))
    assert data(world)["aircraft"][0]["hex"] == "a00002" and len(world.open()) == 1


def test_the_search_ends_ten_minutes_after_the_alerts_last_word(world):
    say(world, 0, AT + "a Cirrus with a rough running engine")
    say(world, 300, "Alert level one at Westchester County Airport, still waiting on the Cirrus")
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    tick(world, 950)
    say(world, 960, "The Cirrus at the airport is on approach")
    assert found(world) is None


@pytest.mark.parametrize("words", ["Alert canceled, landed without incident", "The aircraft landed safely at the airport",
                                   "Cancel the alert, he is on the ground safely"])
def test_a_cancel_or_a_landing_stops_the_search_also_once_it_is_a_call(world, words):
    say(world, 0, "Alert level two at Westchester County Airport, a Cirrus with a gear problem")
    pid = world.open()[0]["id"]
    world.cad.airport_alert(pid, "accept", {"operator": "Sam"})
    say(world, 60, words)
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    tick(world, 90)
    say(world, 100, "The Cirrus is back at the airport")
    assert not world.cad.airport_alerts.get(pid)["data"]["aircraft"]


def test_a_closed_event_stops_the_search(world):
    say(world, 0, "Alert level two at Westchester County Airport, a Cirrus with a gear problem")
    row = world.open()[0]
    world.cad.store.dismiss(row["incident_id"], operator="Sam", reason="nothing")
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    tick(world, 60)
    assert not world.cad.airport_alerts.get(row["id"])["data"]["aircraft"]


@pytest.mark.parametrize("words,age", [("landing runway three four", 0), ("on a five mile final", 0),
                                       ("runway three four, five mile final", 200)])
def test_a_runway_alone_or_without_a_fresh_distance_identifies_nothing(world, words, age):
    say(world, 0, AT + words)
    world.planes[:] = [plane("a00001", "N123SA", "SR22", dist=5.0)]
    tick(world, 1 + age)
    assert found(world) is None


def test_the_runway_and_a_fresh_distance_must_be_believable(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22", dist=7.0)]
    say(world, 0, AT + "five mile final runway three four")
    assert found(world) is None                          # two miles off what was said
    world.planes[0]["dist"] = 5.4
    say(world, 20, "Alert level one, five mile final runway three four")
    assert found(world) == ("a00001", "fits", "probable")


@pytest.mark.parametrize("phase,alt", [("ground", "ground"), ("departing", 900)])
def test_one_character_off_is_never_taken_on_the_ground_or_departing(world, phase, alt):
    world.planes[:] = [plane("a00001", "N123SA", "SR22", phase=phase, alt=alt)]
    say(world, 0, AT + "November one two three sierra bravo")
    assert found(world) is None


def test_one_character_off_is_probable_at_most_and_replaces_nothing(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "November one two three sierra bravo")
    assert found(world) == ("a00001", "tail", "probable")
    world.planes.append(plane("a00002", "N456CD", "C68A"))
    say(world, 20, "Alert level one, November four five six charlie echo")
    assert found(world) == ("a00001", "tail", "probable")
    say(world, 40, "November four five six charlie delta")              # exact: it may
    assert found(world) == ("a00002", "tail", "identified")
    say(world, 60, "Alert level one, November one two three sierra bravo")
    assert found(world) == ("a00002", "tail", "identified")


def test_a_pick_that_drops_off_adsb_stays(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22"), plane("a00002", "N456CD", "C68A")]
    say(world, 0, AT + "a Cirrus")
    world.cad.alert_aircraft.pick(world.open()[0]["id"], {"hex": "a00002"})
    world.planes.pop()
    tick(world, 100)
    say(world, 120, "Alert level one, the Cirrus at the airport")
    assert found(world) == ("a00002", "pick", "identified")


@pytest.mark.parametrize("words", [
    "Engine sixty, a Dodge Caravan fire on the parkway", "Medic one inbound with a 22 year old male",
    "Ambulance to 12 Sample Road, a Challenger in the driveway", "Subaru Legacy into a pole",
    "Helicopter requested to the parkway for a rollover", "Dodge Caravan fire at the airport parking garage"])
def test_other_calls_words_on_the_channel_ring_nothing(world, words):
    say(world, 0, AT + "standing by")
    world.planes[:] = [plane("a00001", "N123SA", "SR22"), plane("a00002", "N456CD", "C208"),
                       plane("a00003", "N202BB", "CL35"), plane("a00004", "N789EF", "E545"),
                       plane("a00005", "N303CC", "EC35")]
    say(world, 30, words)
    assert found(world) is None and not cands(world)


def test_positions_write_nothing_only_changes_and_the_last_fix(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "a Cirrus")
    pid = world.open()[0]["id"]
    tick(world, 5)
    rev = world.cad.store.rev
    for i in range(2, 12):
        world.planes[0].update(dist=4.0 - i / 10, alt=1800 - i * 10)
        tick(world, 5 * i)
    assert world.cad.store.rev == rev and kept(world, pid)["dist"] == pytest.approx(2.9)
    assert stored(world, pid)["dist"] == 4.0
    world.planes.pop()
    tick(world, 130)                                     # lost: the last fix, once
    assert stored(world, pid)["dist"] == pytest.approx(2.9) and world.cad.store.rev > rev
    rev = world.cad.store.rev
    tick(world, 140)
    assert world.cad.store.rev == rev


def test_not_this_one_takes_it_off_and_it_is_not_taken_again(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "a Cirrus")
    pid = world.open()[0]["id"]
    world.cad.alert_aircraft.pick(pid, {"hex": "a00001", "reject": True, "operator": "Sam"})
    tick(world, 30)
    say(world, 40, "Alert level one, the Cirrus, November one two three sierra alpha")
    assert found(world) is None
    world.cad.alert_aircraft.pick(pid, {"hex": "a00001", "operator": "Sam"})     # ... unless a person says so
    assert found(world) == ("a00001", "pick", "identified")
    with pytest.raises(CadError):
        world.cad.alert_aircraft.pick(pid, {"hex": "a0ffff", "reject": True})


def test_a_candidate_gone_from_adsb_is_dropped_and_the_other_not_taken(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22"), plane("a00002", "N202BB", "SR22", dist=7.0)]
    say(world, 0, AT + "a Cirrus")
    tick(world, 10)
    world.planes.pop()
    tick(world, 20)
    assert cands(world) == ["a00001", "a00002"]
    tick(world, 90)
    assert cands(world) == ["a00001"] and found(world) is None
    say(world, 100, "Alert level one, the Cirrus")
    assert found(world) is None


# -- the page

SR = {"hex": "a00001", "callsign": "N123SA", "lat": 41.02, "lon": -73.69, "dist": 3.4, "alt": 1800, "found": "type",
      "status": "probable"}


def alert(**kw):
    return {"id": 7, "level": "high", "status": "open", "event_id": 41, "at": 1.0,
            "data": {"alert_level": {"level": 2}, "aircraft": [dict(SR, **kw)]}}


def on_map(tmp_path, body, profile="overview", **kw):
    d, _ly, _clock = hub_answer()
    start = """
const m = group.attach(control);
const A = window.AircraftLayer;
const inst = [...A.maps][0];
global.cad = { mode: "idle" };
"""
    return run_node(tmp_path, ["motion.js", "glide.js", "mapfollow.js", "aircraft.js"],
                    start + body + "\nsetTimeout(() => process.exit(0), 0);", {**map_input(d, profile=profile), **kw}, pre=MAP)


@needs_node
def test_landed_takes_the_ring_off(tmp_path):
    got = on_map(tmp_path, """
A.alerts(IN.up); out.up = inst.isOn(); out.ring = A.ringFor ? 1 : 0;
A.alerts(IN.down); out.down = inst.isOn(); out.frame = A.framePoints({ id: 41, lat: 41.07, lon: -73.71 });
""", up=[alert()], down=[alert(down_at=5.0, landed_at=5.0)])
    assert got["up"] is True and got["down"] is False and got["frame"] == []


@needs_node
def test_the_map_label_says_probable(tmp_path):
    got = on_map(tmp_path, """
A.alerts(IN.items);
const f = inst.lit({ properties: { cs: "N123SA", scale: 1 } }, "a00001", false);
out.cs = f.properties.cs;
""", items=[alert()])
    assert got["cs"] == "Probable N123SA"


@needs_node
def test_the_map_is_not_moved_during_a_new_call_a_rig_follow_or_after_a_zoom(tmp_path):
    got = on_map(tmp_path, """
A.alerts([]);
const go = () => { const n = rec.eases.length; inst.goTo([-73.69, 41.02]); return rec.eases.length - n; };
A.alerts(IN.items);
out.normal = go() || rec.eases.length;
cad.mode = "new"; out.newCall = go(); cad.mode = "idle";
inst.map.sizeupRig = () => true; out.rig = go(); inst.map.sizeupRig = () => false;
inst.map.sizeupHeld = Date.now(); out.zoomed = go();
""", items=[dict(alert(), data={"aircraft": [SR]})])
    assert got["normal"] >= 1 and (got["newCall"], got["rig"], got["zoomed"]) == (0, 0, 0)


@needs_node
def test_an_events_map_frames_the_aircraft_only_within_reach(tmp_path):
    got = on_map(tmp_path, """
const inc = { id: 41, lat: 41.07, lon: -73.71 };
A.alerts(IN.near); out.near = A.framePoints(inc).length;
A.alerts(IN.far); out.far = A.framePoints(inc).length;
""", near=[alert()], far=[alert(lat=41.3)])
    assert (got["near"], got["far"]) == (1, 0)


def test_an_events_map_keeps_it_in_its_frame_after_a_rig_change():
    js = (STATIC / "cadmap.js").read_text()
    fit = js[js.index("    fit(animate) {"):]
    assert "const air = this.alertPoints();" in fit[:2000] and "pts.concat(air)" in fit[:2000]
    assert "AircraftLayer.framePoints(this.focus)" in js[js.index("    alertPoints() {"):][:400]


@needs_node
def test_one_timer_for_every_live_line(tmp_path):
    got = run_node(tmp_path, ["airport-alerts.js"], """
let timers = 0;
global.setInterval = () => { timers++; return { unref() {} }; };
const deps = { readonly: false, operator: () => "Sam", now: () => 2 };
for (let i = 0; i < 5; i++) {
  const box = new El("div");
  window.AirportAlerts.event(box, { open: IN.items }, { id: 41 }, deps);
}
out.timers = timers;
const box = new El("div");
window.AirportAlerts.event(box, { open: IN.items }, { id: 41 }, deps);
out.text = box.textContent;
""", {"items": [alert()]})
    assert got["timers"] == 1 and "Not this one" in got["text"]


# ---- #1477, what was left --------------------------------------------------------------------------------------------


def test_a_type_guess_goes_when_a_second_comes_to_fit(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "a Cirrus")
    assert found(world) == ("a00001", "type", "probable")
    world.planes.append(plane("a00002", "N202BB", "SR22", dist=7.0))
    tick(world, 30)
    assert found(world) is None and cands(world) == ["a00001", "a00002"]


def test_after_the_search_window_a_second_changes_nothing(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "a Cirrus")
    world.planes.append(plane("a00002", "N202BB", "SR22", dist=7.0))
    tick(world, 700)
    assert found(world) == ("a00001", "type", "probable")


def test_a_runway_and_distance_guess_goes_when_a_second_fits(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22", dist=5.0)]
    say(world, 0, AT + "five mile final runway three four")
    assert found(world) == ("a00001", "fits", "probable")
    world.planes.append(plane("a00002", "N202BB", "C68A", dist=5.2))
    tick(world, 30)
    assert found(world) is None and cands(world) == ["a00001", "a00002"]


def test_one_ruled_out_by_the_distance_said_stays_ruled_out(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22", dist=5.0), plane("a00002", "N202BB", "SR22", dist=11.0)]
    say(world, 0, AT + "a Cirrus on a five mile final")
    assert found(world) == ("a00001", "type", "probable")
    tick(world, 30)
    tick(world, 200)                                     # the distance is stale by now
    assert found(world) == ("a00001", "type", "probable")


@pytest.mark.parametrize("how", ["exact", "pick"])
def test_an_exact_tail_and_a_pick_hold_when_a_second_fits(world, how):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + ("November one two three sierra alpha, a Cirrus" if how == "exact" else "a Cirrus"))
    if how == "pick":
        world.cad.alert_aircraft.pick(world.open()[0]["id"], {"hex": "a00001"})
    world.planes.append(plane("a00002", "N202BB", "SR22", dist=7.0))
    tick(world, 30)
    assert found(world)[0] == "a00001"


def test_a_near_tail_guess_goes_when_a_second_is_as_near(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "November one two three sierra bravo")
    assert found(world) == ("a00001", "tail", "probable")
    world.planes.append(plane("a00002", "N123SC", "C68A", dist=7.0))
    tick(world, 30)
    assert found(world) is None and cands(world) == ["a00001", "a00002"]


@pytest.mark.parametrize("words", [
    "a 2", "a 22", "a two", "a twenty two", "alert level two", "souls on board a 2", "runway two two",
    "a 22 mile final", "with a 22 year old pilot", "Engine 22 responding", "respond to a 22 Sample Road",
    "single engine, 22 year old pilot", "single engine 2", "a Cessna, 2 souls"])
def test_a_bare_number_names_no_type(world, words):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + words)
    assert found(world) is None


@pytest.mark.parametrize("words", ["a single-engine 22", "an SR22", "an SR 22", "a Cirrus 22"])
def test_22_next_to_an_aircraft_word_is_the_type(world, words):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + words)
    assert found(world) == ("a00001", "type", "probable")


def two_alerts(world):
    """One accepted and still a call, and a second declared after it."""
    say(world, 0, "Alert level two at Westchester County Airport, November one two three sierra alpha, a Cirrus")
    one = world.open()[0]["id"]
    world.cad.airport_alert(one, "accept", {"operator": "Sam"})
    say(world, 20, AT + "November four five six charlie delta, a Citation")
    two = world.open()[0]["id"]
    assert one != two
    return one, two


def datas(world, ids):
    return [world.cad.airport_alerts.get(i)["data"] for i in ids]


def test_a_tail_on_neither_of_two_alerts_goes_to_neither(world):
    ids = two_alerts(world)
    before = datas(world, ids)
    world.planes[:] = [plane("a00003", "N202BB", "C208")]
    say(world, 40, "November two zero two bravo bravo holding short")
    assert datas(world, ids) == before


def test_a_tail_on_one_of_two_alerts_goes_to_that_one(world):
    ids = two_alerts(world)
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 40, "November one two three sierra alpha holding short")
    assert [[x["hex"] for x in d.get("aircraft") or []] for d in datas(world, ids)] == [["a00001"], []]


# -- "over" and "down" are airport_watch's (#1471): canceled() and landed()


def accepted_cirrus(world):
    say(world, 0, "Alert level two at Westchester County Airport, a Cirrus with a gear problem")
    pid = world.open()[0]["id"]
    world.cad.airport_alert(pid, "accept", {"operator": "Sam"})
    return pid


@pytest.mark.parametrize("words", ["Has the Cirrus at the airport landed safely?", "The Cirrus at the airport has not landed",
                                   "Another aircraft landed at the airport", "Is the alert canceled?"])
def test_talk_of_a_landing_or_a_cancel_stops_nothing(world, words):
    accepted_cirrus(world)
    say(world, 30, words)
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    tick(world, 60)
    assert stored(world, 1)["hex"] == "a00001" and "down_at" not in stored(world, 1)


@pytest.mark.parametrize("words", ["The Cirrus landed safely", "November one two three sierra alpha is down safe",
                                   "Alert canceled, landed without incident"])
def test_the_radio_saying_it_landed_takes_it_down(world, words):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, "Alert level two at Westchester County Airport, November one two three sierra alpha, a Cirrus")
    pid = world.open()[0]["id"]
    world.cad.airport_alert(pid, "accept", {"operator": "Sam"})
    tick(world, 10)
    assert stored(world, pid)["hex"] == "a00001"
    say(world, 60, words)
    assert stored(world, pid)["down_at"]
    tick(world, 70)
    assert stored(world, pid)["down_at"]


def test_a_cancel_alone_stops_the_search_and_downs_nothing(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    pid = accepted_cirrus(world)
    say(world, 60, "Cancel the alert")
    assert stored(world, pid)["hex"] == "a00001" and "down_at" not in stored(world, pid)


# -- the pushes: a found aircraft never adds, repeats or ends one


def app_alert(world):
    from sizeup.push import sources
    [a] = sources.airport(world.cad, world.clock.t, 0)
    return a


def test_one_found_after_the_push_sends_nothing_by_itself(world):
    say(world, 0, AT + "a Cirrus with a rough running engine")
    before = app_alert(world)
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    tick(world, 5)
    after = app_alert(world)
    assert found(world) and "Probable" in after.body and after.matter == before.matter
    assert len(world.push.sent) == 1


def test_a_lost_ones_position_is_never_told_as_now(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "a Cirrus")
    world.planes.clear()
    tick(world, 300)
    assert "last fix 5 min ago" in app_alert(world).body


def test_a_guess_never_ends_the_alert(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "a Cirrus")
    say(world, 60, "November one two three sierra alpha is down safe")
    assert len(world.open()) == 1


def test_the_intel_page_never_shows_a_guess_as_the_aircraft(world):
    from sizeup.intel import airport as intel_air, airrows
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "a Cirrus")
    ac = airrows.aircraft_of(world.open()[0])
    assert intel_air.line(ac).startswith("Probable aircraft N123SA")
    assert "no callsign" not in intel_air.line(ac)


# ---- the second review of #1477 -------------------------------------------------------------------------------------


def test_one_alerts_tail_never_goes_to_the_other(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, "Alert level two at Westchester County Airport, November one two three sierra alpha, a Cirrus")
    one = world.open()[0]["id"]
    world.cad.airport_alert(one, "accept", {"operator": "Sam"})
    world.planes.append(plane("a00002", "N456CD", "C68A"))
    say(world, 700, AT + "a Citation")
    assert found(world) == ("a00002", "type", "probable")
    say(world, 760, "November one two three sierra alpha is at the ramp")
    assert found(world) == ("a00002", "type", "probable")


GROUND = {"phase": "ground", "alt": "ground", "dist": 0.4, "gs": 30}


@pytest.mark.parametrize("how", ["adsb", "radio"])
def test_a_probable_one_that_lands_is_a_candidate_not_the_aircraft(world, how):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    accepted_cirrus(world)
    if how == "adsb":
        world.planes[0].update(GROUND)
        tick(world, 30)
    else:
        say(world, 30, "The Cirrus landed safely")
    pid = 1
    d = world.cad.airport_alerts.get(pid)["data"]
    assert d["aircraft"] == [] and [(c["hex"], bool(c["landed_at"])) for c in d["candidates"]] == [("a00001", True)]


def test_the_search_goes_on_after_a_probable_one_lands(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "a Cirrus")
    world.planes[0].update(GROUND)
    tick(world, 30)
    world.planes.append(plane("a00002", "N202BB", "SR22", dist=7.0))
    tick(world, 60)
    assert found(world) is None and cands(world) == ["a00001", "a00002"]
    world.planes.pop(0)
    tick(world, 200)                                     # the landed one is off ADS-B: still offered, the other not taken
    assert found(world) is None and cands(world) == ["a00001", "a00002"]


def test_an_identified_one_that_lands_shows_landed(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "November one two three sierra alpha, a Cirrus")
    world.planes[0].update(GROUND)
    tick(world, 30)
    assert found(world) == ("a00001", "tail", "identified") and data(world)["aircraft"][0]["landed_at"]


@pytest.mark.parametrize("words", ["November one two three sierra bravo", "three sierra alpha"])
@pytest.mark.parametrize("where,taken", [
    ({"phase": "", "alt": 6500, "dist": 14.0, "rwy": ""}, False), ({"phase": "near", "alt": 6500, "dist": 3.0}, False),
    ({"phase": "arriving", "alt": 6500, "dist": 14.0}, True), ({"phase": "near", "alt": 1200, "dist": 3.0}, True)])
def test_a_near_or_partial_tail_never_rings_an_overflight(world, words, where, taken):
    world.planes[:] = [plane("a00001", "N123SA", "SR22", **where)]
    say(world, 0, AT + words)
    assert bool(found(world)) is taken


@pytest.mark.parametrize("words", [
    "Correction, the aircraft is a Citation, not a Cirrus", "That is not a Cirrus",
    "Disregard the Cirrus, it is not November one two three sierra alpha"])
def test_a_correction_takes_the_probable_ring_off(world, words):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "a Cirrus")
    say(world, 30, words)
    assert found(world) is None
    tick(world, 40)
    assert found(world) is None


def test_after_a_restart_one_missing_from_the_first_picture_has_the_usual_time(world):
    from sizeup.alert_aircraft import GONE_S, AlertAircraft
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 0, AT + "November one two three sierra alpha")
    world.cad.alert_aircraft = AlertAircraft(world.cad)
    world.planes.clear()
    tick(world, GONE_S + 100)
    assert "gone_at" not in data(world)["aircraft"][0]
    tick(world, 2 * GONE_S + 200)
    assert data(world)["aircraft"][0]["gone_at"]


def test_the_apps_push_keeps_an_airlines_callsign(world):
    world.planes[:] = [plane("a00001", "JBU1234", "A320")]
    say(world, 0, AT + "an Airbus A320 with a hydraulic problem")
    assert found(world) == ("a00001", "type", "probable") and "Probable aircraft JBU1234" in app_alert(world).body


@needs_node
def test_the_follow_chip_and_the_hover_say_probable(tmp_path):
    d, _ly, _clock = hub_answer()
    got = run_node(tmp_path, ["motion.js", "glide.js", "mapfollow.js", "aircraft.js"], """
const m = group.attach(control);
const A = window.AircraftLayer;
const flush = () => new Promise((r) => setTimeout(r, 0));
(async () => {
  await A.load();
  const hex = A.data().aircraft.find((a) => a.alt !== "ground").hex;
  A.alerts([{ id: 7, level: "high", status: "open", at: 1, data: { alert_level: {}, aircraft: [
    { hex, callsign: "N123SA", found: "type", status: "probable" }] } }]);
  await flush();
  A.follow(hex);
  await flush();
  out.chip = host.find("ac-follow-t")[0].textContent;
  out.title = host.find("ac-follow")[0].title;
  console.log(JSON.stringify(out)); process.exit(0);
})();
""", map_input(d), pre=MAP)
    assert "Probable" in got["chip"] and got["title"].startswith("Probable")


@needs_node
def test_a_line_replaced_before_its_first_tick_is_dropped(tmp_path):
    got = run_node(tmp_path, ["airport-alerts.js"], """
let tick = null; out.cleared = 0;
global.setInterval = (f) => { tick = f; return 1; };
global.clearInterval = () => { out.cleared++; };
window.AirportAlerts.event(new El("div"), { open: IN.items }, { id: 41 }, { readonly: true, now: () => 2 });
tick();
""", {"items": [alert()]})
    assert got["cleared"] == 1


@needs_node
def test_a_candidates_button_says_where_it_is_now_and_when_it_landed_or_is_gone(tmp_path):
    got = run_node(tmp_path, ["airport-alerts.js"], """
let tick = null;
global.setInterval = (f) => { tick = f; return 1; };
let d = { fetched: 100, aircraft: [] };
window.AircraftLayer = { data: () => d, now: (h) => { const a = d.aircraft.find((x) => x.hex === h); return a ? { ...a, pos_at: d.fetched } : null; } };
const box = new El("div");
window.AirportAlerts.event(box, { open: IN.items }, { id: 41 }, { api() {}, operator: () => "", readonly: false, now: () => 100 });
const picks = box.find("aa-pick");
for (const b of picks) b.isConnected = true;
d = { fetched: 100, aircraft: [{ hex: "a00001", dist: 1.2, alt: 700 }] };
tick();
out.text = picks.map((b) => b.textContent);
""", {"items": [{"id": 7, "level": "high", "status": "open", "event_id": 41, "at": 1.0, "data": {"alert_level": {}, "aircraft": [],
      "candidates": [{"hex": "a00001", "callsign": "N123SA", "dist": 4.0, "alt": 1800, "pos_at": 90},
                     {"hex": "a00002", "callsign": "N202BB", "dist": 7.0, "alt": 2400, "pos_at": 90},
                     {"hex": "a00003", "callsign": "N456CD", "dist": 0.4, "alt": "ground", "landed_at": 95}]}}]})
    one, two, three = got["text"]
    assert "1.2 NM" in one and "700 ft" in one and "4 NM" not in one
    assert "gone" in two and "7 NM" not in two and "landed" in three


# ---- the third look ------------------------------------------------------------------------------------------------


def test_over_is_kept_when_the_same_words_ground_a_probable_one(world):
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    pid = accepted_cirrus(world)
    say(world, 30, "The Cirrus landed without incident")
    assert world.cad.airport_alerts.get(pid)["data"]["said"]["over"] is True
    world.planes.append(plane("a00002", "N456CD", "C68A"))
    say(world, 90, "A Citation is inbound to the airport")
    tick(world, 100)
    d = world.cad.airport_alerts.get(pid)["data"]
    assert not d["aircraft"] and [c["hex"] for c in d["candidates"]] == ["a00001"]


def test_a_canceled_alerts_tail_never_goes_to_the_next_one(world):
    say(world, 0, AT + "November one two three sierra alpha, a Cirrus")
    say(world, 60, "Cancel the alert at the airport")
    assert not world.open()
    say(world, 200, AT + "a Citation")
    world.planes[:] = [plane("a00001", "N123SA", "SR22")]
    say(world, 260, "November one two three sierra alpha is at the ramp")
    assert len(world.open()) == 1 and found(world) is None


@pytest.mark.parametrize("words", ["November one two three sierra bravo", "three sierra alpha"])
def test_a_near_tail_never_rings_one_overflying_low(world, words):
    world.planes[:] = [plane("a00001", "N123SA", "SR22", phase="overflight", alt=1500, dist=3.0)]
    say(world, 0, AT + words)
    assert found(world) is None


def test_with_no_alert_followed_no_aircraft_is_read(world):
    read = []
    world.cad.alert_aircraft._planes = lambda: read.append(1) or []
    say(world, 0, "November one two three sierra alpha is at the ramp")
    world.cad.alert_aircraft.tick(lambda: read.append(2) or [], world.at(10))
    assert read == []


def test_the_route_picks_and_rules_out_and_never_ends_the_alert(world):
    """Its own route beside accept / dismiss: a pick must never be read as either."""
    world.planes[:] = [plane("a00001", "N123SA", "SR22"), plane("a00002", "N202BB", "SR22")]
    say(world, 0, AT + "a Cirrus")
    pid = world.open()[0]["id"]
    path = f"/api/cad/airport-alert/{pid}/aircraft"
    does = next(f for rx, f in DOES if rx.fullmatch(path))
    for body, words in (({"hex": "a00002"}, "Picked the aircraft of"), ({"hex": "a00002", "reject": True}, "Ruled out an aircraft for")):
        code, raw, _ = CadApi(world.cad).post(path, json.dumps(body).encode())
        out = json.loads(raw)
        assert code == 200 and out["status"] == "open", out
        assert does(None, body, out, None)[0].startswith(words)
        assert (found(world) == ("a00002", "pick", "identified")) is not body.get("reject", False)
    assert (found(world) or ("",))[0] != "a00002" and len(world.open()) == 1
    code, raw, _ = CadApi(world.cad).post(path, b"{}")
    assert code == 400 and len(world.open()) == 1
