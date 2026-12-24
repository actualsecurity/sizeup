"""sizeup/hoselay.py: estimated hose lays along the streets (#797). An invented grid of streets, and the real South End
graph the firehouse gates are tested on."""

import math

import pytest

from sizeup import hoselay
from sizeup.hoselay import Lay, lays
from sizeup.roadgraph import Graph, build
from tests.test_firehouse_gates import south_end_graph

LAT0, LON0 = 41.0, -73.7
KX, KY = 111_320.0 * math.cos(math.radians(LAT0)), 110_574.0


def at(x, y):
    """Metres east and north of the grid's corner -> (lon, lat)."""
    return LON0 + x / KX, LAT0 + y / KY


def way(n, name, pts, cls="residential", **tags):
    """pts: [(node id, x, y)]; a node id used by two ways is a junction."""
    return {"type": "way", "id": n, "tags": {"highway": cls, "name": name, **tags}, "nodes": [p[0] for p in pts],
            "geometry": [dict(zip(("lon", "lat"), at(*p[1:]))) for p in pts]}


def grid(*more):
    """Main St along y = 0 and Back St along y = 100, joined by West St (x = 0) and East St (x = 400, one way north)."""
    return Graph(build({"elements": [
        way(1, "Main Street", [(1, 0, 0), (2, 400, 0)]), way(2, "Back Street", [(3, 0, 100), (4, 400, 100)]),
        way(3, "West Street", [(1, 0, 0), (3, 0, 100)]), way(4, "East Street", [(2, 400, 0), (4, 400, 100)], oneway="yes"),
        *more]}))


def lay(g, call, hydrant, street="") -> Lay | None:
    return lays(g, at(*call), [("h", *at(*hydrant))], street).get("h")


def test_on_the_same_block_it_is_out_to_the_street_along_it_and_in():
    got = lay(grid(), (200, 20), (100, -5))
    assert got.length_m == pytest.approx(5 + 100 + 20, abs=0.5) and got.length_ft == 420
    assert [pytest.approx(p, abs=2e-6) for p in got.path] == [list(at(*p)) for p in ((100, -5), (100, 0), (200, 0), (200, 20))]


def test_round_the_block_it_takes_the_shorter_way_whatever_the_one_way():
    # from Back St by East St, against its one-way: 100 + 100 + 100, not 300 + 100 + 300 by West St
    got = lay(grid(), (300, -10), (300, 105))
    assert got.length_m == pytest.approx(5 + 100 + 100 + 100 + 10, abs=1)
    assert list(at(400, 100)) in [pytest.approx(p, abs=2e-6) for p in got.path]


def test_a_bent_street_is_measured_along_its_bends():
    g = Graph(build({"elements": [way(1, "Bend Road", [(1, 0, 0), (2, 100, 0), (3, 100, 100)]), way(2, "Far Road", [(3, 100, 100), (4, 300, 100)])]}))
    got = lay(g, (300, 100), (0, 0))
    assert got.length_m == pytest.approx(400, abs=1) and len(got.path) == 4


def test_into_and_out_of_a_loop_it_takes_the_nearer_side():
    """Loop Court: a square off (400, 0) and back to it, 400 m round."""
    g = grid(way(5, "Loop Court", [(2, 400, 0), (31, 500, 0), (32, 500, -100), (33, 400, -100), (2, 400, 0)]))
    assert lay(g, (400, -50), (350, 0)).length_m == pytest.approx(50 + 50, abs=1)          # the call on its far end
    assert lay(g, (350, 0), (400, -50)).length_m == pytest.approx(50 + 50, abs=1)          # the hydrant there
    assert lay(g, (450, 0), (400, -50)).length_m == pytest.approx(50 + 50, abs=1)          # both on it: over the junction


def test_the_call_is_measured_from_the_street_its_address_names():
    near_back = (200, 55)                                    # 45 m from Back St, 55 m from Main St
    assert lay(grid(), near_back, (200, 100)).length_m == pytest.approx(45, abs=1)
    assert lay(grid(), near_back, (200, 100), "Main St").length_m == pytest.approx(200 + 100 + 200 + 55, abs=1)
    assert lay(grid(), near_back, (200, 0), "Main St").length_m == pytest.approx(55, abs=1)


def test_a_hydrant_across_a_highway_is_measured_by_the_way_round_never_across_or_along_it():
    g = grid(way(9, "I 95", [(20, 0, 50), (21, 400, 50)], cls="motorway"), way(10, "Ramp", [(1, 0, 0), (4, 400, 100)], cls="motorway_link"))
    got = lay(g, (200, 10), (200, 90))
    assert got.length_m == pytest.approx(10 + 200 + 100 + 200 + 10, abs=1)       # 80 m apart, 520 m of hose


def test_no_lay_runs_along_a_highway_even_when_it_is_the_shorter_way():
    """A motorway cuts the corner from (0, 0) to (400, 100), joined to the streets at both ends."""
    g = grid(way(9, "I 95", [(1, 0, 0), (4, 400, 100)], cls="motorway"))
    assert lay(g, (0, -5), (400, 105)).length_m == pytest.approx(5 + 400 + 100 + 5, abs=1)       # 412 m by the motorway


@pytest.mark.parametrize("call, hydrant", [((200, 0), (200, 70)), ((200, 70), (200, 0))])
def test_the_stretch_at_either_end_never_crosses_a_highway(call, hydrant):
    """Main St at y = 0; at y = 70 no street, only the far side of a motorway at y = 40."""
    g = Graph(build({"elements": [way(1, "Main Street", [(1, 0, 0), (2, 400, 0)]), way(2, "West Street", [(1, 0, 0), (3, 0, 300)]),
                                  way(9, "I 95", [(20, -50, 40), (21, 450, 40)], cls="motorway")]}))
    assert lay(g, call, hydrant) is None
    assert lay(g, (200, 30), (300, -5)).length_m == pytest.approx(30 + 100 + 5, abs=1)           # this side of it: as ever


def test_the_street_an_address_names_across_a_highway_is_not_the_way_in():
    g = grid(way(9, "I 95", [(20, -50, 80), (21, 450, 80)], cls="motorway"))
    assert lay(g, (200, 60), (100, 0), "Back St").length_m == pytest.approx(60 + 100, abs=1)     # in from Main St


@pytest.mark.parametrize("ends", [((200, 0), (200, 60)), ((200, 60), (200, 0))])
def test_a_service_road_is_a_way_and_what_stands_on_it_is_measured_along_it(ends):
    g = Graph(build({"elements": [way(1, "Main Street", [(1, 0, 0), (2, 400, 0)]),
                                  way(2, "", [(1, 0, 0), (5, 0, 200), (6, 200, 200), (7, 200, 60)], cls="service")]}))
    assert lay(g, *ends).length_m == pytest.approx(200 + 200 + 200 + 140, abs=1)


def test_a_street_that_joins_nothing_has_no_lay_from_the_others_and_a_lots_aisle_is_no_street():
    g = grid(way(5, "Apart Lane", [(40, 200, 170), (41, 300, 170)]), way(6, "", [(50, 100, 20), (51, 200, 20)], cls="service"))
    assert lay(g, (250, 170), (100, 0)) is None
    assert lay(g, (210, 170), (290, 170)).length_m == pytest.approx(80, abs=1)                   # both on it
    assert lay(g, (150, 25), (150, 0)).length_m == pytest.approx(25, abs=1)                      # Main St, past the aisle


def test_a_main_road_with_houses_on_it_is_a_street():
    g = grid(way(5, "Post Road; US 1", [(1, 0, 0), (60, 0, -200), (61, 400, -200)], cls="trunk"))
    assert lay(g, (200, -190), (300, -205), "Post Rd").length_m == pytest.approx(10 + 100 + 5, abs=1)


@pytest.mark.parametrize("pts", [[(1, 0, 0), (3, 0, 100)], [(3, 0, 100), (1, 0, 0)]])
def test_a_street_is_travelled_both_ways_however_it_was_drawn(pts):
    g = Graph(build({"elements": [way(1, "Main Street", [(1, 0, 0), (2, 400, 0)]), way(2, "Back Street", [(3, 0, 100), (4, 400, 100)]),
                                  way(3, "West Street", pts, oneway="yes")]}))
    for call, hydrant in (((50, 0), (50, 100)), ((50, 100), (50, 0))):
        assert lay(g, call, hydrant).length_m == pytest.approx(50 + 100 + 50, abs=1)


@pytest.mark.parametrize("hydrant", [(100, -200), (2000, 0)])
def test_no_street_within_reach_is_no_lay(hydrant):
    assert lay(grid(), (200, 0), hydrant) is None


def test_no_graph_no_street_at_the_call_and_no_way_are_no_lays():
    assert lays(None, at(0, 0), [("h", *at(0, 0))]) == {}
    assert lay(grid(), (200, 300), (100, 0)) is None
    only_highway = Graph(build({"elements": [way(1, "I 95", [(1, 0, 0), (2, 400, 0)], cls="motorway")]}))
    assert lay(only_highway, (200, 5), (100, 5)) is None


def test_past_the_longest_lay_there_is_none(monkeypatch):
    monkeypatch.setattr(hoselay, "MAX_M", 200.0)
    assert lay(grid(), (300, 0), (150, 0)) is not None and lay(grid(), (300, 0), (50, 0)) is None
    assert lay(grid(), (200, 0), (200, 100)) is None


def test_feet_are_rounded_up_to_ten_never_down():
    assert [Lay(m, []).length_ft for m in (0, 0.1, 30.48, 30.5, 61)] == [0, 10, 100, 110, 210]


def test_many_hydrants_in_one_search_are_each_the_same_as_alone():
    g, call = grid(), (210, 12)
    spots = {f"h{i}": (x, y) for i, (x, y) in enumerate([(0, 3), (90, -4), (205, 103), (398, 50), (402, 101), (210, 0)])}
    together = lays(g, at(*call), [(k, *at(*p)) for k, p in spots.items()])
    assert together == {k: lay(g, call, p) for k, p in spots.items()}


def test_on_the_real_streets_no_lay_is_shorter_than_the_straight_line():
    g = south_end_graph()
    lon0, lon1, lat0, lat1 = min(g.lon), max(g.lon), min(g.lat), max(g.lat)
    spots = [(lon0 + (lon1 - lon0) * i / 9, lat0 + (lat1 - lat0) * j / 9) for i in range(10) for j in range(10)]
    seen = 0
    for call in spots[::7]:
        for key, got in lays(g, call, [(s, *s) for s in spots]).items():
            straight = hoselay._metres([list(key), list(call)])
            assert got.length_m >= straight - 0.5
            assert got.path[0] == [round(v, 6) for v in key] and got.path[-1] == [round(v, 6) for v in call]
            seen += 1
    assert seen > 50
