"""An airport intel event's aircraft: where it was when the call came in, its trail kept with the event, tracked live
while open, and when it isn't identified the aircraft near HPN then, to pick from (sizeup/intel/airport.py,
sizeup/intel/airtrail.py, engine.air_tick / air_trail / pick_aircraft; sizeup/aircraft.py history readers).

Admin: "The plane incs in intel should show the location of the plane when it came in (maybe even a trail of start to
end if they land safely to show on history map?) and the incidents when they are 'live' should show the map in the more
info tab and track the plane live when we know which plane it was."

Invented aircraft only (hex e0e0e1..e0e0e4, N123SA, "Sample 45"); no real callsign, tail, transcript or time."""

from __future__ import annotations

import json

import pytest

from sizeup import aircraft as A
from sizeup.aircraft import ARP, Snapshot
from sizeup.cad.api import CadApi
from sizeup.intel import airport as air
from sizeup.intel import airtrail
from sizeup.intel.airtrail import AirTrails
from sizeup.intel.model import AIR_AT_AIRCRAFT
from tests.test_aircraft_sos_trail import Watch
from tests.test_aircraft_sos_trail import plane as adsb_plane
from tests.test_intel_airport import CALL, airband, arow, engine, pushed  # noqa: F401
from tests.test_intel_page import T0, get, site  # noqa: F401
from tests.test_prealert_info import NODE, STATIC, needs_node, run_node  # noqa: F401
from tests.test_roles import DEE, VAL, call

HX1, HX2, HX3, HX4 = "e0e0e1", "e0e0e2", "e0e0e3", "e0e0e4"
NM_LAT = 1 / 60.0
NO_CALLSIGN = "roll the trucks, emergency aircraft on final"      # an emergency, no callsign heard


def pic(hx, flight, phase, nm_north, **kw):
    """A picture's aircraft (sizeup/aircraft.py's answer) nm_north of the airport."""
    p = {"hex": hx, "flight": flight, "reg": flight, "type": "C172", "lat": round(ARP[0] + nm_north * NM_LAT, 5),
         "lon": ARP[1], "alt": 1400, "gs": 90, "trk": 340, "vr": 0, "dist": abs(nm_north), "phase": phase, "rwy": "16",
         "pos_at": T0, "cat": "A1"}
    p.update(kw)
    return p


class FakeLayer:
    """The Aircraft layer's reads (history, position_at, positions_at, aircraft_now) over set histories."""
    position_at = A.AircraftLayer.position_at

    def __init__(self):
        self.hist: dict[str, list] = {}
        self.now: dict[str, dict] = {}

    def add(self, hx, t, lat, lon=ARP[1], alt=1400, trk=340, gs=90):
        self.hist.setdefault(hx, []).append((t, lat, lon, alt, trk, gs))

    def history(self, hx):
        return list(self.hist.get(hx, []))

    def positions_at(self, at, within_s=15.0):
        out = {}
        for hx in self.hist:
            p = self.position_at(hx, at, within_s)
            if p:
                out[hx] = p
        return out

    def aircraft_now(self, hx):
        return dict(self.now[hx]) if hx in self.now else None


def flying(ly, hx, t0, t1, lat0=ARP[0] - 3 * NM_LAT, step=5.0, dlat=0.0005, alt=1400):
    """History points every step s from t0 to t1, moving north."""
    t, i = t0, 0
    while t <= t1:
        ly.add(hx, t, round(lat0 + i * dlat, 5), alt=alt)
        t += step
        i += 1


def ctx(planes, ly=None, talkers=None, clock=None):
    return air.AirportContext(aircraft=lambda: list(planes), clock=clock, layer=(lambda: ly) if ly is not None else None,
                              talkers=talkers)


def wired(planes, ly=None, talkers=None):
    e, sink, clock = engine(planes=planes)
    e.airport = ctx(planes, ly, talkers, clock)
    return e, sink, clock


def worked(*recs):
    """The tower's attribution records (sizeup/atc_talkers.py attributed): (hex, callsign, at, phase)."""
    def f(channel, t0, t1):
        return [{"hex": h, "callsign": c, "at": at, "phase": ph, "status": "confirmed"}
                for h, c, at, ph in recs if t0 <= at <= t1 and channel == "HPN Tower"]
    return f


# -- the layer's history readers (sizeup/aircraft.py) ---------------------------------------------------------------------

def test_the_layer_keeps_the_history_with_altitude_track_and_speed_and_says_where_it_was():
    w = Watch()
    for _ in range(4):
        w.msg(squawk="1200")
    hist = w.ly.history("e0e0e1")
    assert len(hist) == 4 and all(len(p) == 6 for p in hist)
    t, lat, lon, alt, trk, gs = hist[1]
    assert (alt, trk, gs) == (1500, 340.0, 95.0)
    at = w.ly.position_at("e0e0e1", t + 1.0)
    assert at == {"lat": round(lat, 5), "lon": round(lon, 5), "alt": 1500, "trk": 340, "gs": 95, "at": round(t, 1)}
    assert w.ly.position_at("e0e0e1", t - 3600) is None                    # its history doesn't reach back that far
    assert w.ly.positions_at(t)["e0e0e1"]["at"] == round(t, 1)
    now = w.ly.aircraft_now("e0e0e1")
    assert now["tracked"] is True and now["in_radius"] is True and now["cs"] == "N123SA"
    assert w.ly.aircraft_now("e0e0e9") is None
    w.ly.radius_nm = w.ly.tracks.radius_nm = w.ly.tracks.hist_nm = 2.0     # (it is 2.4 nm out: now outside the radius)
    w.msg(squawk="1200")
    assert w.ly.history("e0e0e1") == [] and w.ly.aircraft_now("e0e0e1")["in_radius"] is False


def test_a_parked_point_refreshed_in_place_keeps_its_fields():
    tr = A.Tracks()
    for i in range(3):
        tr.update(Snapshot(T0 + 6 * i, (adsb_plane(0, squawk="1200", alt="ground", gs=0.0),)))
    [p] = tr.tracks["e0e0e1"].hist
    assert p[3] == "ground" and p[5] == 0.0 and p[0] == pytest.approx(T0 + 12 - 0.2)


# -- 1. where it was when the call came in --------------------------------------------------------------------------------

def test_the_events_point_is_where_the_aircraft_was_when_the_call_came_in():
    ly = FakeLayer()
    flying(ly, HX1, T0 - 60, T0 + 60)
    now = pic(HX1, "N123SA", "arriving", 5.0)                      # the picture now: it has flown on
    e, sink, clock = wired([now], ly)
    clock.t = T0
    [ev] = e.feed(arow("a1", f"tower, {CALL}, mayday mayday, engine failure", T0 + 4))
    fx = ev.aircraft["fix"]
    assert ev.aircraft["hex"] == HX1 and fx["at"] == T0 + 5                         # the history point at its time
    assert fx["lat"] == round(ARP[0] - 3 * NM_LAT + 0.0005 * 13, 5) and fx["alt"] == 1400 and fx["trk"] == 340
    assert fx["gs"] == 90
    assert (ev.lat, ev.lon) == (fx["lat"], fx["lon"]) and ev.basis == AIR_AT_AIRCRAFT  # its map point: there, not now
    assert "S of HPN" in ev.label_full


def test_without_a_history_the_fix_is_its_position_as_matched():
    e, sink, clock = wired([pic(HX1, "N123SA", "arriving", 2.0)])
    clock.t = T0
    [ev] = e.feed(arow("a1", f"tower, {CALL}, mayday mayday, engine failure", T0 + 4))
    assert ev.aircraft["fix"]["lat"] == round(ARP[0] + 2 * NM_LAT, 5) and ev.aircraft["fix"]["at"] == T0


# -- 2. the trail, kept with the event --------------------------------------------------------------------------------

def airport_site(cad, clock, planes, ly, talkers=None):
    cad.intel.airport = ctx(planes, ly, talkers, clock)
    cad.settings._commit([("intel", "airport_prealerts", "intel")], "test", [("system", "intel/test", None, "test")])
    cad.intel.reload()


def test_the_trail_is_back_filled_persisted_grows_live_and_freezes_when_it_lands(site):  # noqa: F811
    cad, clock = site
    ly = FakeLayer()
    flying(ly, HX1, T0 - 120, T0)                                     # seen in the radius two minutes before the call
    ly.now[HX1] = {**pic(HX1, "N123SA", "arriving", 1.0), "tracked": True, "in_radius": True}
    airport_site(cad, clock, [pic(HX1, "N123SA", "arriving", 1.0)], ly)
    airband(cad, "h1-t0", f"tower, {CALL}, mayday mayday, engine failure", T0)
    [ev] = [x for x in cad.intel.events.open_events() if x.pack == "airport"]
    cad.intel.air_tick(T0 + 1)
    row = cad.store.one("SELECT * FROM intel_air_trails WHERE event_id = ?", (ev.id,))
    assert row["state"] == "live" and row["hex"] == HX1
    assert len(json.loads(row["pts"])) == 25 and json.loads(row["pts"])[0][0] == T0 - 120    # from first seen
    # live: it grows (written every TRAIL_SAVE_S), and the endpoint says where it is now
    flying(ly, HX1, T0 + 5, T0 + 60, lat0=ARP[0] - 2 * NM_LAT)
    cad.intel.air_tick(T0 + 61)
    assert len(json.loads(cad.store.one("SELECT pts FROM intel_air_trails WHERE event_id = ?", (ev.id,))["pts"])) == 37
    code, d = get(CadApi(cad), "/api/cad/intel/aircraft-trail", VAL, f"id={ev.id}")
    assert code == 200 and d["state"] == "live" and d["hex"] == HX1 and d["live"]["hex"] == HX1
    assert d["fix"]["at"] == T0 and len(d["trails"][0]["pts"]) == 37 and d["trails"][0]["on"] is True
    assert d["sos"] is False and d["trails"][0]["sos"] is False       # not a squawk: the plain trail, not #1081's red
    assert get(CadApi(cad), "/api/cad/intel/aircraft-trail", None, f"id={ev.id}")[0] == 403      # the sign-in gate
    # a restart: the live trail read back, and grown on from where it was
    again = AirTrails(cad.intel.events)
    assert again.live()[ev.id]["hex"] == HX1 and len(again.live()[ev.id]["pts"]) == 37
    # it lands: on the ground, slowed to taxi speed: the trail freezes as the history trail
    ly.add(HX1, T0 + 65, ARP[0], alt="ground", gs=60)
    ly.now[HX1] = {**ly.now[HX1], "alt": "ground", "gs": 60}
    cad.intel.air_tick(T0 + 66)                                       # (still rolling out: live)
    assert cad.intel.air_trail(ev.id)["state"] == "live"
    ly.add(HX1, T0 + 70, ARP[0] + 0.001, alt="ground", gs=20)
    ly.now[HX1] = {**ly.now[HX1], "gs": 20}
    assert cad.intel.air_tick(T0 + 71) == [ev.id]
    flying(ly, HX1, T0 + 75, T0 + 200)                                # (what comes after: never added)
    cad.intel.air_tick(T0 + 201)
    d = cad.intel.air_trail(ev.id)
    assert d["state"] == "landed" and d["live"] is None and d["trails"][0]["on"] is False and len(d["trails"][0]["pts"]) == 39
    # a past event: the whole path, from the store, after its aircraft is gone from the layer
    ly.hist.clear()
    ly.now.clear()
    cad.intel.air_trails = AirTrails(cad.intel.events)
    assert len(cad.intel.air_trail(ev.id)["trails"][0]["pts"]) == 39


def _one_flying(cad, clock, hx=HX1, phase="departing"):
    ly = FakeLayer()
    flying(ly, hx, T0 - 30, T0)
    ly.now[hx] = {"hex": hx, "tracked": True, "in_radius": True, "alt": 1400, "gs": 90}
    airport_site(cad, clock, [pic(hx, "N123SA", phase, 1.0)], ly)
    airband(cad, "h1-t0", f"tower, {CALL}, mayday mayday, engine failure", T0)
    [ev] = [x for x in cad.intel.events.open_events() if x.pack == "airport"]
    cad.intel.air_tick(T0 + 1)
    return ev, ly


def test_a_trail_freezes_when_it_leaves_the_radius(site):  # noqa: F811
    cad, clock = site
    ev, ly = _one_flying(cad, clock)
    ly.now[HX1]["in_radius"] = False                                  # out of the radius (its history let go there)
    assert cad.intel.air_tick(T0 + 20) == [ev.id] and cad.intel.air_trail(ev.id)["state"] == "left"


def test_a_trail_freezes_when_it_is_no_longer_tracked(site):  # noqa: F811
    cad, clock = site
    ev, ly = _one_flying(cad, clock)
    del ly.now[HX1]
    assert cad.intel.air_tick(T0 + 20) == []                          # (a gap: not yet)
    assert cad.intel.air_tick(T0 + 20 + airtrail.MISSING_S) == [ev.id] and cad.intel.air_trail(ev.id)["state"] == "left"


def test_a_trail_freezes_when_the_event_ends(site):  # noqa: F811
    cad, clock = site
    ev, ly = _one_flying(cad, clock, phase="arriving")
    flying(ly, HX1, T0 + 5, T0 + 100)
    cad.intel.events.dismiss(ev.id, "Val", T0 + 50)
    assert cad.intel.air_tick(T0 + 101) == [ev.id]
    d = cad.intel.air_trail(ev.id)
    assert d["state"] == "ended" and d["live"] is None


def test_the_trail_is_bounded_keeping_its_start():
    pts = [[float(i), -73.7, 41.0, 1000] for i in range(2000)]
    out = airtrail.bound(pts)
    assert len(out) <= airtrail.TRAIL_POINTS == A.HIST_POINTS and out[0] == pts[0] and out[-1] == pts[-1]
    assert out[-airtrail.TRAIL_POINTS // 2:] == pts[-airtrail.TRAIL_POINTS // 2:]      # the newest half as it was
    tr, ly = AirTrails(_Mem()), FakeLayer()

    class Ev:
        id, first_at, aircraft = 1, T0, {"hex": HX1}
    ly.now[HX1] = {"tracked": True, "in_radius": True, "alt": 1400}
    for k in range(5):                                                # an hour and more, a point each 5 s
        flying(ly, HX1, T0 + k * 1000, T0 + k * 1000 + 995)
        tr.tick([Ev], ly, T0 + k * 1000 + 999)
    assert len(tr.live()[1]["pts"]) <= airtrail.TRAIL_POINTS and tr.live()[1]["pts"][0][0] == T0


def _bundle(cad, eid):
    from sizeup import context_bundle, sourcekeys
    from sizeup.cloud.access import Identity
    with sourcekeys.request_context(Identity(email=VAL)):
        return context_bundle.build(cad, "intel", eid)


class _Mem:
    def __init__(self):
        self.t = {}

    def trail(self, eid):
        return self.t.get(eid)

    def trail_put(self, eid, hx, pts, state, now):
        self.t[eid] = {"hex": hx, "pts": list(pts), "state": state}

    def live_trails(self):
        return {}


# -- 4. not identified: the candidates, a pick ---------------------------------------------------------------------------

PLANES = [pic(HX1, "N123SA", "arriving", -2.0), pic(HX2, "N123SB", "departing", 1.0),
          pic(HX3, "N123SC", "low", 0.5, alt=900), pic(HX4, "N123SD", "overflight", 21.0, alt=9000)]


def test_no_callsign_heard_is_not_identified_with_the_aircraft_near_hpn_then():
    e, sink, clock = wired(PLANES)
    clock.t = T0
    [ev] = e.feed(arow("a1", NO_CALLSIGN, T0 + 4))
    shown = air.shown(ev)
    assert shown["aircraft_unid"] is True and shown["aircraft_line"] == "" and not ev.aircraft.get("hex")
    cands = ev.aircraft["candidates"]
    assert [c["hex"] for c in cands] == [HX2, HX1, HX3]                # arriving / departing first, then the nearest
    assert all(0 < c["match"] < 1 and c["fix"]["lat"] == c["lat"] for c in cands) and cands[0]["dist"] == 1.0
    assert cands[0]["callsign"] == "N123SB" and cands[0]["phase"] == "departing"
    # the snapshot is kept: the picture moving on changes nothing
    e.airport.planes_now = lambda: [pic(HX3, "N123SC", "arriving", 0.2)]
    e.feed(arow("a2", "copy, emergency aircraft on final, trucks rolling", T0 + 20))
    assert [c["hex"] for c in e.events.get(ev.id).aircraft["candidates"]] == [HX2, HX1, HX3]


def test_a_pick_attaches_the_aircraft_and_its_trail_and_is_a_labelled_example(site):  # noqa: F811
    cad, clock = site
    ly = FakeLayer()
    flying(ly, HX1, T0 - 60, T0 + 10, lat0=ARP[0] - 2 * NM_LAT)
    ly.now[HX1] = {**pic(HX1, "N123SA", "arriving", -1.0), "tracked": True, "in_radius": True}
    airport_site(cad, clock, PLANES, ly)
    airband(cad, "h1-t0", NO_CALLSIGN, T0)
    [ev] = [x for x in cad.intel.events.open_events() if x.pack == "airport"]
    api = CadApi(cad)
    [row] = [r for r in get(api, "/api/cad/intel/list", VAL)[1]["events"] if r["id"] == ev.id]
    assert row["aircraft_unid"] is True
    b = _bundle(cad, ev.id)["aircraft"]                               # More info's section
    assert b["on"] and b["unid"] and [c["hex"] for c in b["candidates"]] == [HX2, HX1, HX3] and not b["live"]
    # who may: as a note (anyone signed in and active); never a hex that wasn't a candidate
    assert call(api, f"/api/cad/intel/{ev.id}/aircraft", {"hex": HX1}, DEE)[0] == 403
    assert call(api, f"/api/cad/intel/{ev.id}/aircraft", {"hex": HX1})[0] == 400              # no sign-in
    assert call(api, f"/api/cad/intel/{ev.id}/aircraft", {"hex": HX4}, VAL)[0] == 400         # not a candidate
    assert cad.intel.events.get(ev.id).aircraft.get("hex") is None
    code, out = call(api, f"/api/cad/intel/{ev.id}/aircraft", {"hex": HX1}, VAL)
    assert code == 200 and out["aircraft"]["hex"] == HX1 and out["aircraft_line"].endswith("picked")
    got = cad.intel.events.get(ev.id)
    assert got.aircraft["picked"]["rank"] == 2 and got.aircraft["picked"]["by"] and got.aircraft["fix"]["lat"]
    assert (got.lat, got.lon) == (got.aircraft["fix"]["lat"], got.aircraft["fix"]["lon"])      # its point: the aircraft's then
    assert "aircraft_unid" not in air.shown(got)
    # its trail: back-filled from the layer (still in memory), live
    d = cad.intel.air_trail(ev.id)
    assert d["state"] == "live" and len(d["trails"][0]["pts"]) == 15 and d["live"]["hex"] == HX1
    # the labelled example, for tuning
    [fb] = cad.store.q("SELECT * FROM intel_feedback WHERE event_id = ? AND verdict = 'aircraft_pick'", (ev.id,))
    c = json.loads(fb["corrected"])
    assert c["hex"] == HX1 and c["rank"] == 2 and [x[0] for x in c["candidates"]] == [HX2, HX1, HX3] and fb["operator"]
    b = _bundle(cad, ev.id)["aircraft"]
    assert not b["unid"] and b["hex"] == HX1 and b["live"] and b["picked"]["rank"] == 2 and b["fix"]
    assert "aircraft_pick" not in [v["verdict"] for v in _bundle(cad, ev.id)["outcome"]["feedback"]]    # never a vote
    # audited: in their activity
    assert any("Picked the aircraft of radio pre-alert" in a["summary"] for a in cad.activity.rows(VAL))
    # the rows after it never take it away; another pick replaces it
    airband(cad, "h2-t0", "copy, emergency aircraft on final, trucks rolling", T0 + 20)
    assert cad.intel.events.get(ev.id).aircraft["hex"] == HX1
    assert call(api, f"/api/cad/intel/{ev.id}/aircraft", {"hex": HX2}, VAL)[0] == 200
    assert cad.intel.events.get(ev.id).aircraft["picked"]["was"] == HX1


def test_a_pick_on_a_past_event_whose_aircraft_is_gone_starts_from_where_it_was(site):  # noqa: F811
    cad, clock = site
    airport_site(cad, clock, PLANES, FakeLayer())
    airband(cad, "h1-t0", NO_CALLSIGN, T0)
    [ev] = [x for x in cad.intel.events.open_events() if x.pack == "airport"]
    cad.intel.events.dismiss(ev.id, "Val", T0 + 60)
    assert call(CadApi(cad), f"/api/cad/intel/{ev.id}/aircraft", {"hex": HX2}, VAL)[0] == 200
    d = cad.intel.air_trail(ev.id)
    assert d["state"] == "ended" and len(d["trails"][0]["pts"]) == 1 and d["fix"]["lat"] == round(ARP[0] + NM_LAT, 5)
    assert json.loads(cad.store.one("SELECT pts FROM intel_air_trails WHERE event_id = ?", (ev.id,))["pts"])[0][1:3] == [
        round(ARP[1], 5), round(ARP[0] + NM_LAT, 5)]                   # (one point: its fix, then)


def test_an_aircraft_heard_and_matched_is_never_replaced_by_a_pick(site):  # noqa: F811
    cad, clock = site
    airport_site(cad, clock, [pic(HX1, "N123SA", "arriving", 1.0)], FakeLayer())
    airband(cad, "h1-t0", f"tower, {CALL}, mayday mayday, engine failure", T0)
    [ev] = [x for x in cad.intel.events.open_events() if x.pack == "airport"]
    code, out = call(CadApi(cad), f"/api/cad/intel/{ev.id}/aircraft", {"hex": HX1}, VAL)
    assert code == 400 and "heard and matched" in out["error"]


# -- 5. the matching gap: the only aircraft the tower worked ---------------------------------------------------------------

def test_one_aircraft_worked_either_side_is_attributed_as_probable():
    talk = worked((HX1, "N123SA", T0 - 150, "arriving"))              # the tower worked it 2.5 min before
    e, sink, clock = wired(PLANES, None, talk)
    clock.t = T0
    [ev] = e.feed(arow("a1", NO_CALLSIGN, T0 + 4))
    ac = ev.aircraft
    assert ac["hex"] == HX1 and ac["status"] == "probable" and ac["match"] == air.PROBABLE_MATCH
    assert "only aircraft worked" in ac["why"] and ac["fix"]["lat"] == round(ARP[0] - 2 * NM_LAT, 5)
    assert air.shown(ev)["aircraft_line"].endswith("ADS-B match 50% · probable: no callsign")
    assert "aircraft_unid" not in air.shown(ev) and [c["hex"] for c in ac["candidates"]][0] == HX1
    [(_c, msg)] = pushed(sink)
    assert "probable: no callsign" in msg["body"]                      # labelled on the push too


def test_two_aircraft_worked_is_never_a_guess_both_are_the_top_candidates():
    talk = worked((HX1, "N123SA", T0 - 150, "arriving"), (HX3, "N123SC", T0 - 60, "low"))
    e, sink, clock = wired(PLANES, None, talk)
    clock.t = T0
    [ev] = e.feed(arow("a1", NO_CALLSIGN, T0 + 4))
    assert not ev.aircraft.get("hex") and air.shown(ev)["aircraft_unid"] is True
    cands = ev.aircraft["candidates"]
    assert [c["hex"] for c in cands][:2] == [HX1, HX3] and all(c["worked"] for c in cands[:2])


def test_one_aircraft_worked_but_not_arriving_or_departing_is_the_top_candidate_only():
    e, sink, clock = wired(PLANES, None, worked((HX3, "N123SC", T0 - 60, "low")))
    clock.t = T0
    [ev] = e.feed(arow("a1", NO_CALLSIGN, T0 + 4))
    assert not ev.aircraft.get("hex") and ev.aircraft["candidates"][0]["hex"] == HX3


def test_a_transmission_after_it_is_read_in_the_window_and_a_second_aircraft_takes_it_back():
    recs = []

    def talk(channel, t0, t1):
        return worked(*recs)(channel, t0, t1)
    e, sink, clock = wired(PLANES, None, talk)
    clock.t = T0
    [ev] = e.feed(arow("a1", NO_CALLSIGN, T0 + 4))
    assert not e.events.get(ev.id).aircraft.get("hex")
    recs.append((HX1, "N123SA", T0 + 94, "arriving"))                 # the tower worked it 1.5 min after
    e.air_tick(T0 + 100)
    assert e.events.get(ev.id).aircraft["hex"] == HX1 and e.events.get(ev.id).aircraft["status"] == "probable"
    recs.append((HX2, "N123SB", T0 + 120, "departing"))               # ... and then another one within the window
    e.air_tick(T0 + 125)
    got = e.events.get(ev.id).aircraft
    assert not got.get("hex") and [c["hex"] for c in got["candidates"]][:2] == [HX2, HX1]   # (the snapshot: as raised)
    # past its window it is settled: a later picture never moves it
    recs.pop()
    e.air_tick(T0 + 130)
    assert e.events.get(ev.id).aircraft["hex"] == HX1
    e.air_tick(T0 + 4 + air.PROBABLE_S + 60)
    recs.append((HX2, "N123SB", T0 + 150, "departing"))
    e.air_tick(T0 + 4 + air.PROBABLE_S + 90)
    assert e.events.get(ev.id).aircraft["hex"] == HX1


def test_the_talkers_attributed_reads_the_frequencys_records_on_adsb_only():
    from sizeup.atc_talkers import Tx

    class T:
        recent = {"HPN Tower": [Tx("t1", "HPN Tower", T0 - 100, T0 - 97, "x", record={"aircraft": {
                     "hex": HX1, "callsign": "N123SA", "status": "confirmed", "phase": "arriving"}}),
                                Tx("t2", "HPN Tower", T0 - 50, T0 - 47, "x", record={"aircraft": {
                                    "callsign": "N123SE", "status": "heard"}}),
                                Tx("t3", "HPN Tower", T0 - 40, T0 - 37, "x", record=None)]}
        import threading
        _lock = threading.RLock()
    from sizeup.atc_talkers import AtcTalkers
    got = AtcTalkers.attributed(T(), "HPN Tower", T0 - 180, T0 + 180)
    assert [(r["hex"], r["phase"]) for r in got] == [(HX1, "arriving")]
    assert AtcTalkers.attributed(T(), "HPN Ground", T0 - 180, T0 + 180) == []


# -- More info: the aircraft section, the pick, in node ---------------------------------------------------------------------

@needs_node
def test_more_info_says_not_identified_lists_the_candidates_and_picks_one():
    d = {"event": {"kind": "intel", "id": 5}, "summary": {"title": "HPN · Aircraft emergency", "lines": []},
         "why": {"rules": [], "score": {"what": 0.9, "where": 0.1, "precision": "landmark"}, "matched": []},
         "trigger": {"items": []}, "before_after": {"items": [], "window_s": 600}, "siblings": {},
         "place": {"point": None, "alts": []}, "site_history": {"calls": {"items": []}}, "now": {"calls": {"items": []}},
         "outcome": {"status": "open", "feedback": []},
         "aircraft": {"on": True, "unid": True, "line": "", "hex": "", "live": False, "candidates": [
             {"hex": HX2, "callsign": "N123SB", "type": "C172", "phase": "departing", "rwy": "16", "dist": 1.0, "alt": 1400,
              "match": 0.5, "fix": {"lat": 41.08, "lon": -73.7, "alt": 1400, "at": T0}},
             {"hex": HX1, "callsign": "N123SA", "phase": "arriving", "dist": 2.0, "alt": 1400, "match": 0.45, "worked": True}]}}
    script = f"""
{(STATIC / "prealert-info.js").read_text()}
const calls = [];
global.api = async (m, url, body) => {{ calls.push([m, url, body || null]); return m === "GET" && url.includes("/prealerts/") ? IN : {{ ok: true }}; }};
(async () => {{
  await PrealertInfo.open("intel/5");
  const sec = $("#pi-aircraft");
  const shown = !sec.hidden;
  const unid = sec.find("pi-unid")[0];
  const rows = sec.find("pi-cand").map((r) => r.textContent);
  const btn = sec.tag("button")[1];
  await btn.on.click[0]();
  await new Promise((r) => setTimeout(r, 0));
  const plain = JSON.parse(JSON.stringify(IN)); plain.aircraft = {{ on: false }};
  PrealertInfo.render(plain);
  console.log(JSON.stringify({{ err: $("#pi-error").textContent, shown, unid: unid && unid.textContent, tip: unid.title, rows, calls, after: !sec.hidden }}));
}})();
"""
    out = run_node(script, d)
    assert out["shown"], out
    assert out["unid"] == "Aircraft not identified" and "ADS-B" in out["tip"]
    assert out["rows"][0].startswith("N123SB · C172 · departing 16 · 1 NM · 1,400 ft · match 50%")
    assert ["POST", "/api/cad/intel/5/aircraft", {"hex": HX1}] in out["calls"]
    assert out["after"] is False                                       # not an airport event: no section


@needs_node
def test_the_maps_draw_a_squawks_trail_red_and_any_other_airport_trail_plain():
    script = f"""
{(STATIC / "intel-map.js").read_text()}
const layers = {{}}, data = {{}};
const map = {{ hasImage: () => true, addImage() {{}}, addSource(id) {{ data[id] = null; }},
  addLayer(l) {{ layers[l.id] = l; }}, getSource: (id) => ({{ setData: (d) => {{ data[id] = d; }} }}), on() {{}},
  getCanvas: () => ({{ style: {{}} }}), setFilter() {{}}, setPaintProperty() {{}}, setLayoutProperty() {{}} }};
const pins = IntelMap.attach(map, "t");
const line = [[-73.71, 41.05], [-73.70, 41.06]];
pins.trail([{{ hex: "{HX1}", pts: line, sos: false }}], {{ lat: 41.05, lon: -73.71 }}, false);
const plain = data["t-trail"].features.map((f) => f.properties.sos);
pins.trail([{{ hex: "{HX1}", pts: line, sos: true }}], {{ lat: 41.05, lon: -73.71 }}, true);
const red = data["t-trail"].features.map((f) => f.properties.sos);
const info = {json.dumps((STATIC / "prealert-info.js").read_text())};
console.log(JSON.stringify({{ plain, red, color: layers["t-trail"].paint["line-color"], ring: layers["t-trail-fix"].paint["circle-stroke-color"],
  TRAIL: IntelMap.TRAIL, PLAIN: IntelMap.TRAIL_PLAIN, info: info.includes("IntelMap.TRAIL_COLOR") && info.includes("sos: !!x.sos") }}));
"""
    out = run_node(script, {})
    assert out["plain"] == [False, False] and out["red"] == [True, True]
    assert out["color"] == ["case", ["to-boolean", ["get", "sos"]], out["TRAIL"], out["PLAIN"]] == out["ring"]
    assert out["TRAIL"] == "#EE6475" and out["PLAIN"] != out["TRAIL"] and out["info"]     # More info: the same rule


def test_a_confirmed_squawks_trail_is_red_on_the_events_maps(tmp_path):
    from tests.test_intel_squawk import Rig
    from tests.test_roles import people
    r = Rig(tmp_path, "intel")
    people(r.cad)
    r.cad.aircraft_layer = r.ly
    r.cad.intel.airport = air.AirportContext(layer=lambda: r.ly)          # (the app's: the layer's history)
    for i in range(4):
        r.msg(adsb_plane(i), dt=5.0)
    [e] = r.events()
    code, d = get(CadApi(r.cad), "/api/cad/intel/aircraft-trail", VAL, f"id={e['id']}")
    assert code == 200 and d["sos"] is True and d["trails"][0]["sos"] is True and len(d["trails"][0]["pts"]) == 4


# -- review fixes: a pushed probable aircraft taken back or changed is corrected once ---------------------------------------

def _probable_pushed():
    recs = [(HX1, "N123SA", T0 - 150, "arriving")]

    def talk(channel, t0, t1):
        return worked(*recs)(channel, t0, t1)
    e, sink, clock = wired(PLANES, None, talk)
    clock.t = T0
    [ev] = e.feed(arow("a1", NO_CALLSIGN, T0 + 4))
    return e, sink, clock, ev, recs


def test_a_pushed_probable_aircraft_taken_back_is_corrected_once_and_recorded():
    e, sink, clock, ev, recs = _probable_pushed()
    [(_c, first)] = pushed(sink)
    assert "probable: no callsign" in first["body"] and "N123SA" in first["body"]
    recs.append((HX2, "N123SB", T0 + 120, "departing"))               # a second aircraft worked inside the window
    clock.t = T0 + 125
    e.air_tick(T0 + 125)
    got = e.events.get(ev.id).aircraft
    assert not got.get("hex") and got["changed"] == {"at": T0 + 125, "from": HX1, "to": ""} and "told" not in got
    msgs = [m for _c, m in pushed(sink)]
    assert len(msgs) == 2 and msgs[1]["body"] == "Aircraft: not identified" and msgs[1]["title"] == first["title"]
    for t in (T0 + 130, T0 + 140):                                   # (looked at again: said once)
        clock.t = t
        e.air_tick(t)
    assert len(pushed(sink)) == 2
    # the first aircraft comes back (the second's record leaves): one more, for that change
    recs.pop()
    clock.t = T0 + 150
    e.air_tick(T0 + 150)
    assert e.events.get(ev.id).aircraft["hex"] == HX1
    msgs = [m for _c, m in pushed(sink)]
    assert len(msgs) == 2                                            # (it was never told: not identified -> probable is no wrong claim)


def test_a_probable_aircraft_changed_to_another_is_corrected_with_its_line():
    recs = [(HX1, "N123SA", T0 - 150, "arriving")]
    e, sink, clock = wired(PLANES, None, lambda ch, a, b: worked(*recs)(ch, a, b))
    clock.t = T0
    [ev] = e.feed(arow("a1", NO_CALLSIGN, T0 + 4))
    recs[:] = [(HX2, "N123SB", T0 + 60, "departing")]                # (the record that made it probable is gone)
    clock.t = T0 + 70
    e.air_tick(T0 + 70)
    got = e.events.get(ev.id).aircraft
    assert got["hex"] == HX2 and got["told"] == HX2 and got["changed"]["from"] == HX1
    msgs = [m for _c, m in pushed(sink)]
    assert len(msgs) == 2 and msgs[1]["body"].startswith("Aircraft: ") and "N123SB" in msgs[1]["body"]
    assert "probable: no callsign" in msgs[1]["body"]


def test_an_unpushed_or_unchanged_probable_aircraft_sends_no_correction():
    e, sink, clock, ev, recs = _probable_pushed()
    clock.t = T0 + 30
    e.air_tick(T0 + 30)
    assert len(pushed(sink)) == 1 and "changed" not in e.events.get(ev.id).aircraft


def test_a_late_take_back_adds_the_newly_attributed_aircraft_to_the_candidates():
    recs = []
    planes = [PLANES[0], PLANES[2]]                                  # (HX2 is not near HPN at the raise)
    e, sink, clock = wired(planes, None, lambda ch, a, b: worked(*recs)(ch, a, b))
    clock.t = T0
    [ev] = e.feed(arow("a1", NO_CALLSIGN, T0 + 4))
    assert HX2 not in [c["hex"] for c in ev.aircraft["candidates"]]
    planes.append(PLANES[1])
    recs.extend([(HX1, "N123SA", T0 + 94, "arriving"), (HX2, "N123SB", T0 + 120, "departing")])
    clock.t = T0 + 125
    e.air_tick(T0 + 125)
    got = e.events.get(ev.id).aircraft
    assert not got.get("hex") and len(got["candidates"]) <= air.CANDIDATES
    assert [c["hex"] for c in got["candidates"]][:2] == [HX2, HX1]    # (ranked as at raise: worked first, then nearest)


def test_the_trail_resumes_when_a_taken_back_aircraft_is_attributed_again(site):  # noqa: F811
    cad, clock = site
    ly = FakeLayer()
    flying(ly, HX1, T0 - 30, T0)
    ly.now[HX1] = {"hex": HX1, "tracked": True, "in_radius": True, "alt": 1400, "gs": 90}
    recs = [(HX1, "N123SA", T0 - 60, "arriving")]
    airport_site(cad, clock, [pic(HX1, "N123SA", "arriving", 1.0)], ly, lambda ch, a, b: worked(*recs)(ch, a, b))
    airband(cad, "h1-t0", NO_CALLSIGN, T0)
    [ev] = [x for x in cad.intel.events.open_events() if x.pack == "airport"]
    assert ev.aircraft["hex"] == HX1 and ev.aircraft["status"] == "probable"
    cad.intel.air_tick(T0 + 1)
    n = len(json.loads(cad.store.one("SELECT pts FROM intel_air_trails WHERE event_id = ?", (ev.id,))["pts"]))
    recs.append((HX2, "N123SB", T0 + 100, "departing"))
    cad.intel.air_tick(T0 + 105)
    assert not cad.intel.events.get(ev.id).aircraft.get("hex")
    assert cad.store.one("SELECT state FROM intel_air_trails WHERE event_id = ?", (ev.id,))["state"] == "ended"
    recs.pop()
    flying(ly, HX1, T0 + 5, T0 + 110, lat0=ARP[0] - 2 * NM_LAT)
    cad.intel.air_tick(T0 + 115)
    row = cad.store.one("SELECT state, pts FROM intel_air_trails WHERE event_id = ?", (ev.id,))
    assert row["state"] == "live" and len(json.loads(row["pts"])) > n
    assert cad.intel.air_trail(ev.id)["state"] == "live"


def test_a_frozen_trail_is_not_read_again_and_an_idle_picture_does_no_work(site):  # noqa: F811
    cad, clock = site
    ev, ly = _one_flying(cad, clock)
    ly.now[HX1] = {**ly.now[HX1], "in_radius": False}
    assert cad.intel.air_tick(T0 + 20) == [ev.id]
    reads = []
    real = cad.intel.events.trail
    cad.intel.events.trail = lambda eid: reads.append(eid) or real(eid)
    cad.intel.air_tick(T0 + 25)
    cad.intel.air_tick(T0 + 30)
    assert reads == []
    cad.intel.events.dismiss(ev.id, "Val", T0 + 40)
    cad.intel.air_tick(T0 + 41)
    calls = []
    real_open = cad.intel.events.open_events
    cad.intel.events.open_events = lambda *a, **k: calls.append(a) or real_open(*a, **k)
    assert cad.intel.air_tick(T0 + 50) == [] and calls and calls[0] and "airport" in calls[0][0]


def test_a_tick_never_saves_a_dismissed_event_back_open(site):  # noqa: F811
    cad, clock = site
    recs = []
    airport_site(cad, clock, PLANES, FakeLayer(), lambda ch, a, b: worked(*recs)(ch, a, b))
    airband(cad, "h1-t0", NO_CALLSIGN, T0)
    [stale] = [x for x in cad.intel.events.open_events() if x.pack == "airport"]
    cad.intel.events.dismiss(stale.id, "Val", T0 + 50)               # (a person dismissed it as the picture came in)
    cad.intel.events.open_events = lambda *a, **k: [stale]           # (the tick had read it open, before)
    recs.append((HX1, "N123SA", T0 + 94, "arriving"))
    cad.intel.air_tick(T0 + 100)
    ev = cad.intel.events.get(stale.id)
    assert ev.status == "dismissed" and not ev.aircraft.get("hex")


def test_a_closed_events_trail_says_ended_and_the_id_must_be_ascii_digits(site):  # noqa: F811
    cad, clock = site
    ev, ly = _one_flying(cad, clock)
    cad.intel.events.dismiss(ev.id, "Val", T0 + 10)                  # (closed before the next picture froze it)
    d = cad.intel.air_trail(ev.id)
    assert d["state"] == "ended" and d["trails"][0]["on"] is False and d["live"] is None
    api = CadApi(cad)
    assert get(api, "/api/cad/intel/aircraft-trail", VAL, "id=٣")[1] == {"trails": []}     # (an Arabic-Indic digit)
    assert get(api, "/api/cad/intel/squawk-trail", VAL, "id=٣")[1] == {"trails": []}
    assert get(api, "/api/cad/intel/aircraft-trail", VAL, f"id={ev.id}")[1]["hex"] == HX1


# -- review: a pick after a push, and `told` through the SQLite store ----------------------------------------------------

def _probable_site(cad, clock):
    recs = [(HX1, "N123SA", T0 - 150, "arriving")]
    airport_site(cad, clock, PLANES, FakeLayer(), lambda ch, a, b: worked(*recs)(ch, a, b))
    sent = []
    sink = cad.intel.sink
    real = sink.push
    sink.push = lambda ev, d: sent.append(d.message) or real(ev, d)
    airband(cad, "h1-t0", NO_CALLSIGN, T0)
    [ev] = [x for x in cad.intel.events.open_events() if x.pack == "airport"]
    assert ev.pushed_at is not None and ev.aircraft["hex"] == HX1 and ev.aircraft["told"] == HX1
    assert len(sent) == 1 and "probable: no callsign" in sent[0]["body"]
    return ev, recs, sent


def test_a_pick_replacing_a_pushed_probable_aircraft_sends_one_correction(site):  # noqa: F811
    cad, clock = site
    ev, _recs, sent = _probable_site(cad, clock)
    assert call(CadApi(cad), f"/api/cad/intel/{ev.id}/aircraft", {"hex": HX2}, VAL)[0] == 200
    assert len(sent) == 2 and sent[1]["body"].startswith("Aircraft: ") and "N123SB" in sent[1]["body"]
    assert sent[1]["body"].endswith("· picked")
    got = cad.intel.events.get(ev.id).aircraft
    assert got["hex"] == HX2 and got["changed"]["from"] == HX1 and got["changed"]["to"] == HX2 and "told" not in got
    cad.intel.air_tick(T0 + 20)
    assert len(sent) == 2


def test_picking_the_same_probable_aircraft_sends_no_correction(site):  # noqa: F811
    cad, clock = site
    ev, _recs, sent = _probable_site(cad, clock)
    assert call(CadApi(cad), f"/api/cad/intel/{ev.id}/aircraft", {"hex": HX1}, VAL)[0] == 200
    assert len(sent) == 1 and cad.intel.events.get(ev.id).aircraft["hex"] == HX1


def test_told_survives_a_reload_of_the_event_store(site):  # noqa: F811
    cad, clock = site
    ev, recs, sent = _probable_site(cad, clock)
    cad.intel.events = type(cad.intel.events)(cad.store)               # (a fresh store instance on the same DB)
    assert cad.intel.events.get(ev.id).aircraft["told"] == HX1
    recs.append((HX2, "N123SB", T0 + 120, "departing"))                # a second aircraft worked inside the window
    clock.t = T0 + 125
    cad.intel.air_tick(T0 + 125)
    assert len(sent) == 2 and sent[1]["body"] == "Aircraft: not identified"
    got = cad.intel.events.get(ev.id).aircraft
    assert not got.get("hex") and got["changed"]["from"] == HX1 and "told" not in got
    clock.t = T0 + 130
    cad.intel.air_tick(T0 + 130)
    assert len(sent) == 2
