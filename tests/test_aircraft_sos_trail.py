"""A confirmed emergency squawk (#1079's two-message rule) is drawn red with its label always on, and its trail is kept
for its whole history in the radius: from the first time the hub saw it (points from before the squawk too), after the
squawk clears, until it lands or leaves the radius; on the Intel event's maps by GET /api/cad/intel/squawk-trail.
Bounded: a point at most every HIST_SPACING_S, HIST_POINTS at most, let go with the track.

Invented aircraft only (hex e0e0e1, N123SA)."""

from __future__ import annotations

import json

import pytest

from sizeup import aircraft as A
from sizeup.aircraft import Plane, Snapshot
from sizeup.cad.api import CadApi
from tests.test_aircraft import T1, Clock, layer
from tests.test_aircraft_follow import LOADED, MAP, STATIC, hub_answer, map_input, needs_node, run_node
from tests.test_cad import make_cad
from tests.test_intel_page import get
from tests.test_intel_squawk import Rig
from tests.test_roles import VAL, people

HEX = "e0e0e1"


def plane(i=0, squawk="7700", alt=1500, lat=None, **kw) -> Plane:
    base = dict(hex=HEX, flight="N123SA", reg="N123SA", type="C172", alt_baro=alt, gs=95.0, track=340.0, baro_rate=-400.0,
                squawk=squawk, lat=41.03 + 0.0008 * i if lat is None else lat, lon=-73.69, seen=0.2, seen_pos=0.2,
                category="A1", source="adsb", feed="adsblol")
    return Plane(**{**base, **kw})


class Watch:
    """The layer's watch, a message at a time (5 s apart unless said)."""

    def __init__(self):
        self.clock = Clock(T1)
        self.ly = layer(self.clock)
        self.ly.on_emergency = lambda ev: 1
        self.ly.on_clear = lambda ev, aid, why: None
        self.i = 0

    def msg(self, p=None, dt=5.0, **kw):
        self.clock.t += dt
        self.i += 1
        self.ly.tracks.update(Snapshot(self.clock.t, (p if p is not None else plane(self.i, **kw),)))
        self.ly.view = self.ly._view()
        self.ly._watch(self.clock.t)

    def trail(self):
        return next((x for x in self.ly.public()["sos_trails"] if x["hex"] == HEX), None)

    def clear(self, **kw):
        for _ in range(int(A.CLEAR_HOLD_S // 5) + 3):
            self.msg(squawk="1200", **kw)


def test_the_trail_starts_before_the_squawk_and_the_aircraft_is_marked():
    w = Watch()
    for _ in range(3):
        w.msg(squawk="1200")                               # seen, not squawking: its points are kept anyway
    assert w.trail() is None and w.ly.public()["aircraft"][0]["sos"] is False
    w.msg()                                                # one message of 7700: not confirmed
    assert w.trail() is None and w.ly.public()["aircraft"][0]["sos"] is False
    w.msg()                                                # the second, within CONFIRM_S: confirmed
    t = w.trail()
    assert t["on"] is True and t["cs"] == "N123SA" and len(t["pts"]) == 5          # all five, from the first sighting
    assert t["pts"][0] == [-73.69, round(41.03 + 0.0008, 5)]
    [a] = w.ly.public()["aircraft"]
    assert a["sos"] is True and a["emerg"] and a["hex"] == HEX


def test_one_message_is_not_red_not_labelled_and_not_first_and_the_second_is():
    w = Watch()
    w.msg(squawk="1200", lat=41.02)
    w.msg()                                                # one message of 7700
    [a] = w.ly.public()["aircraft"]
    assert a["emerg"] == "" and a["sos"] is False and a["phase"] != ""
    w.msg()                                                # the second: confirmed, at once in the view
    [a] = w.ly.public()["aircraft"]
    assert a["sos"] is True and a["emerg"] == "squawk 7700 (emergency)"


def test_an_unconfirmed_squawk_above_the_ceiling_is_the_grey_overhead_mark():
    w = Watch()
    w.msg(alt=12000)
    pub = w.ly.public()
    assert pub["aircraft"] == [] and [x["hex"] for x in pub["overhead"]] == [HEX]
    w.msg(alt=12000)                                       # confirmed: drawn, red
    pub = w.ly.public()
    assert [x["sos"] for x in pub["aircraft"]] == [True] and pub["overhead"] == []


def test_the_history_follows_the_settings_radius_not_the_widened_query_range():
    w = Watch()
    w.ly.widen(40.0, w.ly.clock())                         # NY Approach heard: the feeds and the track store reach 40 nm
    w.ly.apply_area({"radius_nm": 3})
    assert w.ly.tracks.radius_nm == 40.0 and w.ly.tracks.hist_nm == 3.0
    tr = A.Tracks(40.0)                                    # the store as widened; the aircraft is 4 nm out
    tr.hist_nm = 3.0
    tr.update(Snapshot(T1, (plane(lat=41.00),)))
    assert not tr.tracks[HEX].hist                         # outside the Setting's radius: no history
    tr.hist_nm = 5.0
    tr.update(Snapshot(T1 + 6, (plane(lat=41.00),)))
    assert len(tr.tracks[HEX].hist) == 1


def test_marked_at_any_altitude_and_never_overhead():
    for alt in (1500, 12000, 25000):                       # local, overhead, and above the push ceiling (shown, not pushed)
        w = Watch()
        w.msg(alt=alt)
        w.msg(alt=alt)
        pub = w.ly.public()
        assert [a["sos"] for a in pub["aircraft"]] == [True] and pub["overhead"] == []
        assert pub["aircraft"][0]["phase"] != "" and w.trail()["on"] is True


def test_an_unconfirmed_squawk_has_no_mark_and_no_trail():
    w = Watch()
    w.msg(squawk="1200")
    w.msg()
    w.msg(squawk="1200", dt=10)                            # one garbled decode between good ones
    assert w.trail() is None and [a["sos"] for a in w.ly.public()["aircraft"]] == [False]


def test_the_trail_stays_after_the_squawk_clears_until_it_lands():
    w = Watch()
    w.msg()
    w.msg()
    w.clear()
    assert not w.ly.emerg and not w.ly.shown
    t = w.trail()
    assert t["on"] is False and len(t["pts"]) >= 5         # cleared: still drawn, no longer "on"
    assert [a["sos"] for a in w.ly.public()["aircraft"]] == [False]
    w.msg(squawk="1200", alt="ground", gs=0.0)             # landed
    assert w.trail() is None and w.ly.sos == {}


def test_the_trail_is_dropped_when_it_leaves_the_radius():
    w = Watch()
    w.msg()
    w.msg()
    assert len(w.ly.tracks.tracks[HEX].hist) == 2
    w.ly.radius_nm = w.ly.tracks.radius_nm = w.ly.tracks.hist_nm = 2.0           # the aircraft (2.4 nm out) is now outside the radius, still tracked
    w.msg()
    assert w.ly.tracks.tracks[HEX].hist.maxlen == A.HIST_POINTS and not w.ly.tracks.tracks[HEX].hist
    w.clear(lat=41.03)                                     # (the aircraft stays where it was)
    assert w.ly.sos == {} and w.trail() is None


def test_gone_for_longer_than_the_drop_time_the_trail_goes_with_the_track():
    w = Watch()
    w.msg()
    w.msg()
    w.ly.tracks.update(Snapshot(w.clock.t + A.DROP_S + 1, ()))
    w.ly._watch(w.clock.t + A.DROP_S + 1)
    assert HEX not in w.ly.tracks.tracks and w.trail() is None


def test_the_history_is_bounded_in_spacing_and_count():
    tr = A.Tracks()
    t0 = T1
    for i in range(100):                                   # a message a second for 100 s: a point each HIST_SPACING_S
        tr.update(Snapshot(t0 + i, (plane(i),)))
    h = tr.tracks[HEX].hist
    assert 19 <= len(h) <= 21 and all(b[0] - a[0] >= A.HIST_SPACING_S - 1e-6 for a, b in zip(h, list(h)[1:]))
    tr = A.Tracks()
    for i in range(A.HIST_POINTS + 80):                    # more than the cap: the oldest let go, the newest kept
        k = i % 200
        tr.update(Snapshot(t0 + A.HIST_SPACING_S * i, (plane(lat=41.03 + 0.0004 * min(k, 200 - k)),)))      # to and fro, slowly
    h = tr.tracks[HEX].hist
    assert len(h) == A.HIST_POINTS == 720 and h[-1][0] == pytest.approx(t0 + A.HIST_SPACING_S * (A.HIST_POINTS + 79) - 0.2)


def test_a_parked_one_does_not_stack_points():
    tr = A.Tracks()
    for i in range(40):
        tr.update(Snapshot(T1 + 5 * i, (plane(0, alt="ground", gs=0.0),)))
    assert len(tr.tracks[HEX].hist) == 1


# ---- the Intel event's maps: GET /api/cad/intel/squawk-trail ------------------------------------------------------------


def test_the_squawk_events_trail_by_the_endpoint(tmp_path):
    r = Rig(tmp_path, "intel")
    people(r.cad)
    r.cad.aircraft_layer = r.ly
    for i in range(4):
        r.msg(plane(i), dt=5.0)
    [e] = r.events()
    api = CadApi(r.cad)
    assert get(api, "/api/cad/intel/squawk-trail", None, f"id={e['id']}")[0] == 403          # the intel API's sign-in gate
    code, d = get(api, "/api/cad/intel/squawk-trail", VAL, f"id={e['id']}")
    assert code == 200 and [x["hex"] for x in d["trails"]] == [HEX] and len(d["trails"][0]["pts"]) == 4
    assert get(api, "/api/cad/intel/squawk-trail", VAL, "id=999999")[1] == {"trails": []}   # no such event
    assert get(api, "/api/cad/intel/squawk-trail", VAL, "id=abc")[1] == {"trails": []}
    r.cad.aircraft_layer = None
    assert get(api, "/api/cad/intel/squawk-trail", VAL, f"id={e['id']}")[1] == {"trails": []}


def test_both_event_maps_read_it_by_the_events_id():
    info = (STATIC / "prealert-info.js").read_text()
    page = (STATIC / "intel-page.js").read_text()
    imap = (STATIC / "intel-map.js").read_text()
    # (generalised to any airport event with its aircraft: sizeup/intel/airtrail.py, tests/test_intel_airport_aircraft.py)
    assert "/api/cad/intel/aircraft-trail?id=" in info and "/api/cad/intel/aircraft-trail?id=" in page
    assert 'pin.category === "squawk"' in page and "trail(trails, fix, sos)" in imap


# ---- the Aircraft map in node: red, ringed, label always on, its whole trail ----------------------------------------------


@needs_node
def test_the_map_draws_a_confirmed_emergency_red_with_its_label_and_trail(tmp_path):
    d, ly, clock = hub_answer()
    a = d["aircraft"][-1]                                   # whichever it is: marked as the hub marks a confirmed one
    a.update(sos=True, emerg="squawk 7700 (emergency)")
    d["sos_trails"] = [{"hex": a["hex"], "cs": a["cs"], "on": True, "pts": [[-73.70 + 0.001 * i, 41.0 + 0.001 * i] for i in range(60)]},
                       {"hex": "e0e0e2", "cs": "N123SB", "on": False, "pts": [[-73.7, 41.0], [-73.71, 41.01]]}]
    o = run_node(tmp_path, ["motion.js", "glide.js", "mapfollow.js", "aircraft.js"], LOADED + r"""
(async () => {
  await AircraftLayer.load();
  await flush(); m.draw(true);
  const last = (id) => { const s = rec.sets[id] || []; return s.length ? s[s.length - 1] : null; };
  out.hl = hl().find((p) => p.hex === IN.hex);
  out.plain = main();
  out.sos = last("ac-sos") ? last("ac-sos").features.map((f) => [f.geometry.type, f.geometry.coordinates.length, f.properties.opacity]) : null;
  out.over = last("ac-over") ? last("ac-over").features.map((f) => f.properties.tip) : null;
  const l = control.map.getLayer("ac-hl-label"), t = control.map.getLayer("ac-sos-trail");
  out.label = l && [l.layout["text-allow-overlap"], l.layout["text-ignore-placement"]];
  out.trailLayer = t && [t.type, t.paint["line-color"]];
  m.draw(true);                                           // the same answer again: the trail is not set again
  out.sets = (rec.sets["ac-sos"] || []).length;
  console.log(JSON.stringify(out)); process.exit(0);
})();
""", map_input(d, hex=a["hex"], layerOn=True), pre=MAP)
    assert o["hl"]["color"] == "#EE6475" and o["hl"]["ringc"] == "#EE6475" and o["hl"]["ringw"] == 3 and o["hl"]["glow"] > 0
    assert o["hl"]["cs"] == a["cs"] and o["hl"]["detail"].startswith("SQUAWK 7700 (EMERGENCY)") and o["hl"]["opacity"] == 1
    assert a["hex"] not in o["plain"] and o["label"] == [True, True]                      # in the always-labelled source
    assert o["sos"] == [["LineString", 60, 0.95], ["LineString", 2, 0.6]]                  # the cleared one fainter
    assert o["trailLayer"] == ["line", "#EE6475"] and o["sets"] == 1


@needs_node
def test_a_confirmed_emergency_stays_red_when_it_is_also_alerted_and_an_unconfirmed_one_is_not_red(tmp_path):
    d, ly, clock = hub_answer()
    a = d["aircraft"][-1]
    a.update(sos=True, emerg="squawk 7700 (emergency)")
    b = d["aircraft"][0]
    b.update(sos=False, emerg="")
    o = run_node(tmp_path, ["motion.js", "glide.js", "mapfollow.js", "aircraft.js"], LOADED + r"""
(async () => {
  await AircraftLayer.load();
  AircraftLayer.alerts([{ id: 1, level: "low", data: { aircraft: [{ hex: IN.hex }] } }]);
  await flush(); m.draw(true);
  out.alerted = hl().find((p) => p.hex === IN.hex);
  out.other = main().includes(IN.other); out.otherHl = hl().some((p) => p.hex === IN.other);
  console.log(JSON.stringify(out)); process.exit(0);
})();
""", map_input(d, hex=a["hex"], other=b["hex"], layerOn=True), pre=MAP)
    assert o["alerted"]["color"] == "#EE6475" and o["alerted"]["ringc"] == "#EE6475" and o["alerted"]["ringw"] == 3
    assert o["other"] and not o["otherHl"]                 # an unconfirmed one: an ordinary mark
