"""An airport alert's aircraft on the Intel page (#1463): its row's words, More info's card, its trail from the
declaration to the landing (kept with the pre-alert), and never an old position as if live. Invented aircraft only."""

from __future__ import annotations

import json

import pytest

from sizeup import context_bundle
from sizeup.cad.airport_alerts import KEEP_S
from sizeup.intel import airtrail
from tests.test_intel_airport_aircraft import FakeLayer
from tests.test_intel_airport_list import T0, alert_level, atc, bird, ids, listing, say, site  # noqa: F401 - fixture
from tests.test_intel_page import CadApi, get


def plane(hx="a00001", tail="N123SA", typ="SR22", **kw):
    return {"hex": hx, "flight": tail, "reg": tail, "type": typ, "lat": 41.02, "lon": -73.69, "alt": 1800, "gs": 110,
            "trk": 340, "phase": "arriving", "rwy": "34", "dist": 4.0, **kw}


class Hub:
    """The CAD with a picture and a layer to fill: at(s) moves the clock, fly(s) is one picture s after T0."""

    def __init__(self, cad, clock):
        self.cad, self.clock, self.planes, self.ly = cad, clock, [], FakeLayer()
        cad.aircraft_layer = self.ly
        cad.airport_watch.aircraft = lambda: self.planes

    def at(self, s):
        self.clock.t = T0 + s
        return self.clock.t

    def fly(self, s, **kw):
        """The aircraft at s: in the picture, the layer's history and as the map draws it."""
        p = plane(**kw)
        self.planes[:] = [p]
        self.ly.add(p["hex"], T0 + s, p["lat"], p["lon"], p["alt"], p["trk"], p["gs"])
        self.ly.now[p["hex"]] = {**p, "tracked": True, "in_radius": True, "cs": p["flight"]}
        self.tick(s)

    def tick(self, s):
        self.cad.alert_aircraft.tick(self.planes, self.at(s))

    def lose(self):
        self.planes[:] = []
        self.ly.now.clear()


def declare(hub, text="Alert level one at Westchester County Airport, November one two three sierra alpha"):
    p = plane()
    hub.planes[:] = [p]
    say(hub.cad, "a1", text, hub.clock())
    hub.cad._airport_radio({"id": "a1", "channel": "Fire/EMS 15", "talkgroup": 307, "start": hub.clock(), "text": text})
    return hub.cad.airport_alerts.state()["open"][0]["id"]


@pytest.fixture
def hub(site):  # noqa: F811
    return Hub(*site)


def row(hub, pid):
    return next(e for e in listing(hub.cad)["events"] if e["id"] == -pid)


def card(hub, pid):
    return context_bundle.build(hub.cad, "airport", pid, admin=False)["aircraft"]


def test_the_trail_runs_from_the_declaration_to_the_landing_and_is_kept(hub):
    hub.ly.add("a00001", T0 - 120, 41.09, -73.69, 3000)          # seen before the declaration: not its trail
    pid = declare(hub)
    for s in (10, 20, 30):
        hub.fly(s, lat=41.02 + s / 10000)
    t = hub.cad.alert_aircraft.air_trail(pid)
    assert t["state"] == "live" and t["live"]["hex"] == "a00001" and t["note"] == ""
    assert [p[1] for p in t["trails"][0]["pts"]] == [41.021, 41.022, 41.023] and t["fix"]["at"] == T0 + 10
    hub.fly(60, alt="ground", gs=20, dist=0.3, phase="ground")
    assert hub.cad.airport_alerts.trail(pid)["state"] == "landed"
    t = hub.cad.alert_aircraft.air_trail(pid)
    assert t["state"] == "landed" and t["live"] is None and len(t["trails"][0]["pts"]) == 4
    assert hub.cad.airport_alerts.get(pid)["status"] == "open"           # landed on ADS-B ends nothing
    assert "landed" in row(hub, pid)["aircraft_line"]
    hub.ly.hist.clear()                                                  # a restart, the layer empty: the stored one
    hub.cad.alert_aircraft.trails._live = None
    assert len(hub.cad.alert_aircraft.air_trail(pid)["trails"][0]["pts"]) == 4


def test_the_trail_goes_on_after_the_alert_is_over_and_goes_with_its_retention(hub):
    pid = declare(hub)
    hub.fly(10)
    hub.cad.airport_alerts.end_id(pid, "60 Control: alert canceled")
    hub.fly(30, lat=41.03)
    t = hub.cad.alert_aircraft.air_trail(pid)
    assert t["state"] == "live" and len(t["trails"][0]["pts"]) == 2
    hub.at(KEEP_S + 100)
    hub.cad.airport_alerts.prune()
    assert hub.cad.store.q("SELECT * FROM airport_trails") == []


def test_the_trail_is_bounded(hub):
    pid = declare(hub)
    for i in range(airtrail.TRAIL_POINTS + 200):
        hub.ly.add("a00001", T0 + 1 + i, 41.02, -73.69)
    hub.fly(2000)
    assert len(hub.cad.airport_alerts.trail(pid)["pts"]) <= airtrail.TRAIL_POINTS


def test_a_lost_one_says_its_last_fix_and_is_not_drawn_live(hub):
    pid = declare(hub)
    hub.fly(10)
    hub.lose()
    hub.tick(200)
    assert row(hub, pid)["aircraft_line"] == "N123SA (SR22) · identified · last fix 3 min"
    t = hub.cad.alert_aircraft.air_trail(pid)
    assert t["live"] is None and t["note"] == "Last fix 3 min" and t["state"] == "live"
    assert card(hub, pid)["line"].endswith("last fix 3 min")
    hub.tick(900)                                                        # gone for good
    assert "gone from ADS-B" in row(hub, pid)["aircraft_line"]
    assert hub.cad.airport_alerts.trail(pid)["state"] == "left"


def test_a_stale_picture_is_said_and_nothing_is_drawn_live(hub):
    pid = declare(hub)
    hub.fly(10)
    hub.ly.st = {"fetched": T0 + 10}
    hub.ly.clock = hub.clock
    hub.at(100)
    t = hub.cad.alert_aircraft.air_trail(pid)
    assert t["live"] is None and t["note"] == "ADS-B stale"
    hub.ly.st = {"fetched": None}
    assert hub.cad.alert_aircraft.air_trail(pid)["note"] == "ADS-B stale"


def test_candidates_are_in_the_row_and_the_card_and_a_pick_starts_the_trail(hub):
    hub.planes[:] = [plane(), plane("a00002", "N202BB", dist=7.0)]
    text = "Alert level one at Westchester County Airport, a Cirrus with a gear problem"
    say(hub.cad, "a1", text, T0)
    hub.cad._airport_radio({"id": "a1", "channel": "Fire/EMS 15", "talkgroup": 307, "start": T0, "text": text})
    pid = hub.cad.airport_alerts.state()["open"][0]["id"]
    hub.tick(5)
    r = row(hub, pid)
    assert r["aircraft_line"] == "2 aircraft fit: pick one" and r["aircraft_unid"] is True
    c = card(hub, pid)
    assert c["unid"] and c["pick"] and c["follow"] and [x["hex"] for x in c["candidates"]] == ["a00001", "a00002"]
    assert c["candidates"][1]["dist"] == 7.0
    assert hub.cad.alert_aircraft.air_trail(pid)["trails"] == []
    hub.planes.pop()
    hub.tick(30)
    gone = card(hub, pid)["candidates"][1]
    assert gone["note"] == "gone" and "dist" not in gone             # never where it was as where it is
    hub.ly.add("a00001", T0 + 20, 41.02, -73.69)
    hub.cad.alert_aircraft.pick(pid, {"hex": "a00001"})
    hub.fly(40)
    c = card(hub, pid)
    assert not c["unid"] and c["hex"] == "a00001" and c["live"] and "picked" in c["line"]
    assert len(hub.cad.alert_aircraft.air_trail(pid)["trails"][0]["pts"]) == 2


def test_not_on_adsb_is_said(hub):
    text = "Alert level one at Westchester County Airport, a Cirrus"
    say(hub.cad, "a1", text, T0)
    hub.cad._airport_radio({"id": "a1", "channel": "Fire/EMS 15", "talkgroup": 307, "start": T0, "text": text})
    pid = hub.cad.airport_alerts.state()["open"][0]["id"]
    assert row(hub, pid)["aircraft_line"] == "Aircraft not found on ADS-B"
    c = card(hub, pid)
    assert c["on"] and c["unid"] and c["candidates"] == [] and c["none"]


def lands(hub):
    """A probable one (by its type) followed, then on the ground: a candidate again (part 1)."""
    pid = declare(hub, "Alert level one at Westchester County Airport, a Cirrus with a gear problem")
    for s in (10, 20):
        hub.fly(s, lat=41.02 + s / 10000)
    hub.fly(30, alt="ground", gs=60, dist=0.3, phase="ground", lat=41.067)
    assert hub.cad.airport_alerts.get(pid)["data"]["aircraft"] == []
    return pid


def test_a_probable_one_that_lands_keeps_its_trail_marked_not_confirmed(hub):
    pid = lands(hub)
    hub.fly(40, alt="ground", gs=15, dist=0.3, phase="ground", lat=41.068)       # the roll-out, to taxi speed
    assert hub.cad.airport_alerts.trail(pid)["state"] == "landed"
    line = "Probable aircraft N123SA (SR22) · landed · not confirmed"
    r = row(hub, pid)
    assert r["aircraft_line"] == line and r["aircraft_unid"] is True
    t = hub.cad.alert_aircraft.air_trail(pid)
    assert (t["hex"], t["note"], t["live"]) == ("a00001", "Not confirmed", None)
    assert len(t["trails"][0]["pts"]) == 4 and t["trails"][0]["on"] is False
    c = card(hub, pid)
    assert c["line"] == line and c["unid"] and c["hex"] == "" and c["trail_hex"] == "a00001" and not c["live"]
    assert [x["hex"] for x in c["candidates"]] == ["a00001"] and c["pick"]
    data = hub.cad.airport_alerts.get(pid)["data"]
    assert data["aircraft"] == [] and data["candidates"][0]["status"] == ""      # part 1's, unchanged


def test_picking_the_landed_one_makes_it_the_aircraft(hub):
    pid = lands(hub)
    hub.cad.alert_aircraft.pick(pid, {"hex": "a00001"})
    hub.fly(40, alt="ground", gs=15, dist=0.3, phase="ground", lat=41.068)
    assert "not confirmed" not in row(hub, pid)["aircraft_line"] and "picked" in row(hub, pid)["aircraft_line"]
    t = hub.cad.alert_aircraft.air_trail(pid)
    assert t["note"] != "Not confirmed" and len(t["trails"][0]["pts"]) == 4
    c = card(hub, pid)
    assert c["hex"] == "a00001" and c["trail_hex"] == "" and not c["unid"]


def test_a_rejected_ones_trail_is_not_shown(hub):
    pid = lands(hub)
    hub.cad.alert_aircraft.pick(pid, {"hex": "a00001", "reject": True})
    hub.tick(40)
    assert hub.cad.alert_aircraft.air_trail(pid)["trails"] == []
    assert card(hub, pid)["trail_hex"] == "" and "N123SA" not in row(hub, pid)["aircraft_line"]


def test_a_trail_of_one_no_longer_a_candidate_is_not_shown(hub):
    pid = lands(hub)
    hub.cad.airport_alerts.set_data(pid, {"candidates": []})
    assert hub.cad.alert_aircraft.air_trail(pid)["trails"] == []


def test_another_aircraft_found_has_its_own_trail_and_no_point_of_the_first(hub):
    pid = lands(hub)
    for s in (50, 60):
        hub.ly.add("a00002", T0 + s, 41.0 + s / 10000, -73.71)
    p = plane("a00002", "N202BB", lat=41.006, lon=-73.71)
    hub.planes[:], hub.ly.now["a00002"] = [p], {**p, "tracked": True, "in_radius": True}
    text = "Correction, the aircraft is November two zero two bravo bravo"         # the search's own, no pick
    hub.cad._airport_radio({"id": "a2", "channel": "Fire/EMS 15", "talkgroup": 307, "start": hub.at(55), "text": text})
    assert hub.cad.airport_alerts.get(pid)["data"]["aircraft"][0]["found"] == "tail"
    hub.tick(60)
    stored = hub.cad.airport_alerts.trail(pid)
    assert stored["hex"] == "a00002" and [p[1] for p in stored["pts"]] == [-73.71, -73.71]
    t = hub.cad.alert_aircraft.air_trail(pid)
    assert t["hex"] == "a00002" and t["note"] != "Not confirmed" and len(t["trails"]) == 1
    assert "N202BB" in row(hub, pid)["aircraft_line"]


def test_two_that_fit_and_still_flying_show_no_ones_trail(hub):
    pid = declare(hub, "Alert level one at Westchester County Airport, a Cirrus with a gear problem")
    hub.fly(10)
    hub.planes.append(plane("a00002", "N202BB", dist=7.0))
    hub.tick(20)
    assert hub.cad.airport_alerts.get(pid)["data"]["candidates"]
    assert hub.cad.alert_aircraft.air_trail(pid)["trails"] == []
    assert row(hub, pid)["aircraft_line"] == "2 aircraft fit: pick one"


def test_any_other_prealert_is_as_recorded(hub):
    a = atc(hub.cad, hub.clock, tid="t9", aircraft=[{"callsign": "N456CD", "hex": "a00009", "lat": 41.06, "lon": -73.7}])
    c = card(hub, a["id"])
    assert c["hex"] == "a00009" and "follow" not in c and c["fix"]["lat"] == 41.06
    assert hub.cad.alert_aircraft.air_trail(a["id"])["trails"] == []


def test_the_route_answers_for_an_alerts_row_with_the_pages_own_gate(hub):
    pid = declare(hub)
    hub.fly(10)
    hub.fly(20, lat=41.025)
    api = CadApi(hub.cad)
    code, t = get(api, "/api/cad/intel/aircraft-trail", query=f"id=-{pid}")
    assert code == 200 and t["hex"] == "a00001" and t["trails"]
    assert get(api, "/api/cad/intel/aircraft-trail", query="id=-999")[1]["trails"] == []
    hub.cad.comms.context_broadcast = False
    assert get(api, "/api/cad/intel/aircraft-trail", who=None, query=f"id=-{pid}")[0] == 403


def test_older_counts_nothing_the_range_already_shows(hub):
    atc(hub.cad, hub.clock, tid="t1")
    e = bird(hub.cad, at=T0 + 600)
    hub.at(86400 + 300)
    assert ids(hub.cad) == [e.id] and not listing(hub.cad)["older"]


def test_older_nor_the_event_that_would_stand_for_a_prealert_shown(hub):
    e = bird(hub.cad, at=T0, mode="push", pushed_at=T0)          # pushed: it stands for the card-only pre-alert
    hub.at(600)
    a = atc(hub.cad, hub.clock, tid="t1")
    assert ids(hub.cad) == [e.id]
    hub.at(86400 + 300)                                          # the event is now before the 24 h
    assert ids(hub.cad) == [-a["id"]] and not listing(hub.cad)["older"]


def test_the_choices_have_a_folded_events_category_and_system(hub):
    a = atc(hub.cad, hub.clock, tid="t1")
    e = bird(hub.cad, at=T0 + 5, category="smoke", system="airband")
    f = listing(hub.cad)["facets"]
    assert ids(hub.cad) == [-a["id"]]
    cats = {c["key"]: c["n"] for c in f["categories"]}
    assert cats["smoke"] == len(ids(hub.cad, category="smoke")) == 1 and ids(hub.cad, category="smoke") == [e.id]
    assert cats["bird"] == len(ids(hub.cad, category="bird")) == 1
    assert {s["key"]: s["n"] for s in f["systems"]} == {"airband": len(ids(hub.cad, system="airband"))} == {"airband": 1}


def takes_back(hub, pid):
    """The aircraft taken back (no one's now): its trail ends at the next picture."""
    hub.cad.airport_alerts.set_data(pid, {"aircraft": [], "candidates": []})
    hub.tick(30)
    assert hub.cad.airport_alerts.trail(pid)["state"] == "ended"


def test_the_same_aircraft_again_is_live_before_the_next_picture(hub):
    pid = declare(hub)
    hub.fly(10)
    hub.fly(20)
    takes_back(hub, pid)
    hub.cad.alert_aircraft.pick(pid, {"hex": "a00001"})
    t = hub.cad.alert_aircraft.air_trail(pid)
    assert t["state"] == "live" and t["live"]["hex"] == "a00001"


@pytest.mark.parametrize("how", ["on the ground", "gone", "too long ago"])
def test_an_ended_trail_of_one_landed_or_gone_is_not_live_again(hub, how):
    pid = declare(hub)
    hub.fly(10)
    hub.fly(20, **({"alt": "ground", "gs": 90, "phase": "ground", "dist": 0.3} if how == "on the ground" else {}))
    takes_back(hub, pid)
    hub.cad.alert_aircraft.pick(pid, {"hex": "a00001"})
    if how == "gone":
        a = hub.cad.airport_alerts.get(pid)["data"]["aircraft"][0]
        hub.cad.airport_alerts.set_data(pid, {"aircraft": [{**a, "gone_at": T0 + 30}]})
    if how == "too long ago":
        a = hub.cad.airport_alerts.get(pid)["data"]["aircraft"][0]
        hub.cad.airport_alerts.set_data(pid, {"aircraft": [{**a, "pos_at": T0 + 20}]})
        hub.at(2000)
    assert hub.cad.alert_aircraft.air_trail(pid)["state"] == "ended"


def test_an_alert_over_with_no_trail_keeps_its_recorded_position(hub):
    pid = declare(hub)
    hub.cad.airport_alerts.end_id(pid, "60 Control: alert canceled")       # (as one from before trails: no row)
    assert hub.cad.airport_alerts.trail(pid) is None
    c = card(hub, pid)
    assert c["recorded"] and c["fix"]["lat"] == 41.02 and c["fix"]["at"] and not c["live"]
    assert hub.cad.alert_aircraft.air_trail(pid)["live"] is None
