"""Where a rig with a live position is drawn (#1661, sizeup/cad/livespot.py): on the street, not in the building its
phone is in; only the drawing.

Synthetic street grids with made-up names and points (test_rig_routes.py's builder); every fix is made up."""

import pytest

from sizeup.cad import livespot as ls
from sizeup.cad import streetspot as sp
from sizeup.cad.routes import Routes
from sizeup.cad.service import Cad, Settings

from tests.test_rig_routes import Ways, at
from tests.test_unit_follow import NOW, STATIC, Clock, needs_node, run, with_now

# a grid step: ~84 m east (i), ~88 m north (j)
OP = {"operator": "Lt. Example"}


def town():
    """Sample Street west-east along j=0, Example Avenue north-south at i=4, Other Road beside Sample Street 35 m
    north of it (not joined to it), a service road north off Sample Street at i=7."""
    w = Ways()
    w.add([at(i, 0) for i in range(9)], name="Sample Street")
    w.add([at(4, j) for j in range(-3, 4)], name="Example Avenue")
    w.add([at(0, 0.4), at(3, 0.4)], name="Other Road")
    w.add([at(7, 0), at(7, 2)], "service")
    return w


def square(ll, m=12.0):
    dx, dy = m / 84_000, m / 111_000
    return {"type": "Polygon", "coordinates": [[[ll[0] - dx, ll[1] - dy], [ll[0] + dx, ll[1] - dy], [ll[0] + dx, ll[1] + dy],
                                                [ll[0] - dx, ll[1] + dy], [ll[0] - dx, ll[1] - dy]]]}


def fix(i, j, t=0.0, **kw):
    ll = at(i, j)
    return {"lon": ll[0], "lat": ll[1], "at": NOW + t, **kw}


def south(ll):                       # metres north of Sample Street's centre line (negative: south)
    return (ll[1] - at(0, 0)[1]) * 110_574


def east(ll):                        # metres east of Example Avenue
    return (ll[0] - at(4, 0)[0]) * 84_000


G = town().graph()


def draw(f, prev=None, **kw):
    return ls.draw(f, prev, G, **kw)


def test_a_fix_beside_the_street_is_drawn_on_its_side_of_it():
    spot, _ = draw(fix(2, -0.3, speed=0.0))                        # 26 m south
    assert spot["on"] == "street_edge" and not spot["estimated"] and -4 < south(spot["ll"]) < -1.5
    assert spot["heading"] == pytest.approx(90, abs=1)            # eastward: the fix on its right
    assert spot["off_m"] == pytest.approx(23, abs=3)


def test_in_a_building_it_is_the_street_beside_it_and_farther_away():
    f = fix(2, -0.8, speed=0.0)                                    # 70 m back
    assert draw(f)[0] is None
    spot, _ = draw(f, buildings=lambda lat, lon: [square((f["lon"], f["lat"]))])
    assert spot["on"] == "street_edge" and -4 < south(spot["ll"]) < 0


def test_a_lot_a_service_road_and_far_from_any_street_are_as_reported():
    assert draw(fix(2, -0.3, speed=0.0), lot=lambda lat, lon: True)[0] is None
    assert draw(fix(7.05, 0.8, speed=0.0))[0] is None              # on the service road
    assert draw(fix(2, -2, speed=0.0))[0] is None                  # a park: 176 m
    # driving past, it stays on the street whatever the lot's polygon says
    assert draw(fix(2, -0.1, speed=12.0, heading=90.0), lot=lambda lat, lon: True)[0] is not None


def test_in_its_own_firehouse_it_is_as_reported_and_in_another_building_not():
    home = at(2, -0.3)
    bld = [square(home)]
    f = fix(2, -0.3, speed=0.0)
    assert draw(f, buildings=lambda lat, lon: bld, station=home)[0] is None
    other = at(2.9, -0.3)                                          # 75 m along: within "in quarters", another building
    g = fix(2.9, -0.3, speed=0.0)
    assert draw(g, buildings=lambda lat, lon: [square(other)], station=home)[0]["on"] == "street_edge"


def test_moving_it_keeps_its_lane_and_the_street_ahead_follows_the_street():
    spot, _ = draw(fix(2, -0.2, speed=10.0, heading=90.0))
    assert spot["on"] == "street_centre" and spot["heading"] == pytest.approx(90, abs=1)
    assert south(spot["ll"]) == pytest.approx(-ls.LANE_M, abs=0.2)
    assert len(spot["ahead"]) > 1 and all(abs(south(p)) < 2 for p in spot["ahead"])
    assert sp.metres(spot["ahead"][0], spot["ahead"][-1]) > 100


def ahead_of(*ways):
    """The street ahead of a rig at (1, 0) heading east on Sample Street, in a town of these (points, name)."""
    w = Ways()
    for pts, name in ways:
        w.add([at(*p) for p in pts], name=name)
    spot, _ = ls.draw(fix(1.5, 0, speed=20.0, heading=90.0), None, w.graph())
    return spot["ahead"]


def reaches(line, i):
    return max(p[0] for p in line) == pytest.approx(at(i, 0)[0], abs=1e-5)


WEST = ([(0, 0), (2, 0)], "Sample Street")


def test_ahead_goes_on_over_a_crossing_on_the_same_street():
    line = ahead_of(WEST, ([(2, 0), (6, 0)], "Sample Street"), ([(2, -2), (2, 0), (2, 2)], "Example Avenue"))
    assert at(2, 0)[0] < max(p[0] for p in line) and all(abs(south(p)) < 2 for p in line)


def test_ahead_ends_at_a_t():
    assert reaches(ahead_of(WEST, ([(2, -2), (2, 0), (2, 2)], "Example Avenue")), 2)


def test_ahead_ends_at_a_fork_into_two_other_streets():
    assert reaches(ahead_of(WEST, ([(2, 0), (5, 0.6)], "Example Avenue"), ([(2, 0), (5, -0.6)], "Other Road")), 2)


def test_ahead_goes_on_where_the_street_only_changes_its_name():
    line = ahead_of(WEST, ([(2, 0), (6, 0)], "Other Road"))
    assert max(p[0] for p in line) > at(3, 0)[0]


def test_driving_it_does_not_jump_to_the_cross_street_or_the_parallel_one():
    _, st = draw(fix(3, 0, speed=12.0, heading=90.0))
    spot, st = draw(fix(3.93, 0.3, 4, speed=12.0, heading=90.0), st)     # 6 m from the avenue, 26 m from its street
    assert abs(south(spot["ll"]) + ls.LANE_M) < 0.5
    _, st = draw(fix(1, 0, speed=12.0, heading=90.0))
    spot, _ = draw(fix(1.5, 0.22, 4, speed=12.0, heading=90.0), st)      # nearer the parallel road (16 m vs 19 m)
    assert abs(south(spot["ll"]) + ls.LANE_M) < 0.5
    assert south(draw(fix(1.5, 0.22, speed=12.0, heading=90.0))[0]["ll"]) > 30     # (with nothing before it: that one)


def test_it_turns_the_corner_it_drives_round():
    _, st = draw(fix(3.5, 0, speed=8.0, heading=90.0))
    spot, _ = draw(fix(4, 0.6, 8, speed=8.0, heading=0.0), st)
    assert abs(east(spot["ll"])) < 2 and spot["heading"] == pytest.approx(0, abs=1)


def test_stopped_it_stays_while_the_phone_walks_and_moves_when_it_drives():
    _, st = draw(fix(2, 0, speed=10.0, heading=90.0))
    stopped, st = draw(fix(3, -0.05, 9, speed=0.0), st)
    held, st = draw(fix(3.5, -0.6, 60, speed=1.4), st)             # walked off, past the reach of the street
    assert held["held"] and held["ll"] == stopped["ll"] and held["off_m"] > 50
    held, st = draw(fix(5.5, -0.6, 200, speed=1.4), st)
    assert held["ll"] == stopped["ll"]
    gone, st = draw(fix(5.5, 0, 230, speed=9.0, heading=90.0), st)
    assert not gone.get("held") and gone["ll"] != stopped["ll"]


def test_a_phone_too_far_to_have_walked_takes_the_rig_with_it():
    _, st = draw(fix(0, 0, speed=10.0, heading=90.0))
    stopped, st = draw(fix(1, 0, 9, speed=0.0), st)
    spot, st = draw(fix(7.9, 0, 200), st)                          # no speed: 580 m away
    assert not (spot or {}).get("held") and east(spot["ll"]) > 250


def test_stopped_off_the_street_it_stays_where_it_stopped():
    _, st = draw(fix(2, 0, speed=10.0, heading=90.0))
    spot, st = draw(fix(2.5, -0.3, 9, speed=0.0), st, lot=lambda lat, lon: True)
    assert spot is None                                            # as reported
    held, _ = draw(fix(2.5, -0.9, 60, speed=1.3), st)
    assert held["held"] and held["ll"] == [round(v, 6) for v in at(2.5, -0.3)]


def test_a_persons_own_car_is_never_held():
    _, st = draw(fix(2, 0, speed=10.0, heading=90.0), park=False)
    _, st = draw(fix(3, 0, 9, speed=0.0), st, park=False)
    spot, _ = draw(fix(3.5, 0, 60, speed=1.4), st, park=False)
    assert not spot.get("held") and east(spot["ll"]) == pytest.approx(-42, abs=3)


def test_rigs_on_one_spot_stand_behind_one_another():
    spots = ls.Spots()
    got = spots.apply([("E60", fix(2, -0.2, speed=0.0), None, "engine"),
                       ("L31", fix(2.02, -0.2, 1, speed=0.0), None, "ladder")], G)
    a, b = got["E60"]["ll"], got["L31"]["ll"]
    assert sp.metres(a, b) >= (10.5 + 15.0) / 2 and abs(south(a) - south(b)) < 0.3
    assert b[0] < a[0]                                             # eastbound: behind is west


def test_worked_out_once_a_fix_and_forgotten_with_it(monkeypatch):
    calls = []
    real = ls.draw
    monkeypatch.setattr(ls, "draw", lambda *a: calls.append(1) or real(*a))
    spots, item = ls.Spots(), ("E60", fix(2, -0.2, speed=0.0), None, "engine")
    assert spots.apply([item], G) == spots.apply([item], G) and len(calls) == 1
    spots.apply([], G)
    assert spots.keys() == set()


# -- on the hub ----------------------------------------------------------------------------------------------------

def hub():
    c = Cad(Settings(), log=lambda m: None, clock=Clock())
    c.routes = Routes(lambda: G, lambda: c.eta, lambda: [], lambda: c.firehouses, clock=c.clock, log=lambda m: None,
                      spawn=lambda fn: fn())
    return c


def test_the_marker_keeps_the_fix_and_gains_the_spot_and_nothing_is_stored():
    c = hub()
    ll = at(2, -0.3)
    c._feed_position({"unit": "E60", "lat": ll[1], "lon": ll[0], "at": NOW, "speed": 0.0, "source": "test"})
    for markers in (c.state()["map"]["markers"], c.map_places()):
        m = next(m for m in markers if m["unit"] == "E60")
        assert [m["lon"], m["lat"]] == ll and m["spot"]["on"] == "street_edge" and m["spot"]["off_m"] > 15
    assert c.locations()["E60"]["ll"] == ll                        # what decides reads the fix
    assert str(round(m["spot"]["ll"][1], 4)) not in "\n".join(c.store.db.iterdump())


def test_a_person_on_the_way_is_drawn_on_the_street_and_is_no_rig():
    c = hub()
    ll = at(2, -0.3)
    people = [{"person": {"id": "1"}, "rig": {"id": "2", "name": "E60"}, "lat": ll[1], "lon": ll[0], "at": NOW},
              {"person": {"id": "3"}, "rig": {"id": "2", "name": "E60"}, "lat": None, "lon": None, "at": None}]
    got = c.street_people(people)
    assert (got[0]["lat"], got[0]["lon"]) == (ll[1], ll[0]) and got[0]["spot"]["on"] == "street_edge"
    assert got[1] == people[1] and "spot" not in people[0]
    assert all(m["place"] != "position" and "spot" not in m for m in c.state()["map"]["markers"])


@needs_node
def test_the_page_draws_it_at_the_spot_says_so_and_drives_it_along_the_street(tmp_path):
    c = hub()
    ll = at(2, -0.3)
    c._feed_position({"unit": "E60", "lat": ll[1], "lon": ll[0], "at": NOW - 2, "speed": 10.0, "heading": 90.0,
                      "source": "test"})
    st = c.state()
    spot = next(m for m in st["map"]["markers"] if m["unit"] == "E60")["spot"]
    o = run(tmp_path, r"""
rm.userMoved = true; rm.map.zoom = 16; rm.map.emit("zoom"); rm.map.emit("zoomend");
const p = chip("E60").marker.getLngLat(); out.at = [p.lng, p.lat]; out.title = chip("E60").el.title;
""", with_now({"map": st["map"], "lists": st["lists"], "static": str(STATIC), "hq": c.firehouses[0]["name"],
               "firehouses": c.firehouses}))
    assert abs(south(o["at"]) + ls.LANE_M) < 0.5                  # on the street, drawn on along it
    assert o["at"][0] >= spot["ll"][0] - 1e-6
    assert f"drawn on the street, {spot['off_m']} m from the fix" in o["title"]
