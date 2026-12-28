"""A road closed on a rig's likely route to a call (route_notices: sizeup/cad/routenotices.py, GitHub #1437). A
made-up street grid and invented names."""
from __future__ import annotations

import pytest

from sizeup.cad import routenotices, streetnotices
from sizeup.cad.routes import Routes
from tests.test_dispatch_modes import AutoRig
from tests.test_notice_until import answers, by_hand, county_close, inc, later, put, tick
from tests.test_rig_routes import Ways, at

pytestmark = pytest.mark.hand_dispatch_gate
PC = ", Port Chester"


def grid():
    """Sample Rd along j=0 (i = 0..6), crossed by Alpha, Bravo, Cedar and Delta Ave at i = 1, 2, 3, 6; Example Ave
    along j=2, joined at i = 0 and 6."""
    w = Ways()
    w.add([at(i, 0) for i in range(7)], name="Sample Road")
    w.add([at(i, 2) for i in range(7)], name="Example Avenue")
    w.add([at(0, 0), at(0, 2)], name="West Street")
    for i, name in ((1, "Alpha Avenue"), (2, "Bravo Avenue"), (3, "Cedar Avenue")):
        w.add([at(i, -1), at(i, 0)], name=name)
    w.add([at(6, 0), at(6, 2)], name="Delta Avenue")
    return w.graph()


class Roads(AutoRig):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        g = grid()
        self.cad.routes = Routes(lambda: g, lambda: self.cad.eta, clock=self.cad.clock, spawn=lambda fn: fn())
        self.g = g

    def unit(self, name):
        return next(u["id"] for u in self.cad.store.units() if u["name"] == name)

    def fix(self, name, i, j=0):
        lon, lat = at(i, j)
        self.clock.t += 1
        self.cad._feed_position({"unit": name, "lat": lat, "lon": lon, "at": self.clock.t, "source": "test"})

    def call(self, i=6, j=0, address="99 Sample Rd" + PC, eid="C1", units=("E60",)):
        c = put(self, eid, address, typ="ALARM/COMM")
        lon, lat = at(i, j)
        self.cad.update(c, {"lat": lat, "lon": lon, "operator": "Lt. Test"})
        for name in units:
            self.cad.store.assign(c, [self.unit(name)], "Lt. Test")
        return c

    def closed(self, address, i, j=0, kind="ROAD", label=None, **kw):
        n, _ = by_hand(self, "pcfd", kind=kind, address=address, **kw)
        lon, lat = at(i, j)
        self.cad.store.update_incident(n, {"lat": lat, "lon": lon, "geo_label": label or address}, "Lt. Test")
        return n

    def look(self):
        self.cad.state()
        return self

    def ahead(self, iid):
        self.look()
        return [(x["incident_id"], x["units"]) for x in inc(self, iid).get("route_notices", [])]


@pytest.fixture
def rig(tmp_path):
    return Roads(tmp_path)


def test_one_already_said_for_the_street_is_not_said_again(rig):
    n = rig.closed("Sample Rd & Bravo Ave" + PC, 2)
    rig.fix("E60", 0)
    d = rig.call(6, 0, "Sample Rd & Delta Ave" + PC)
    rig.look()
    on = inc(rig, d)
    assert [x["incident_id"] for x in on["place_notices"]] == [n] and "route_notices" not in on


def test_on_the_way_to_a_call_off_that_street(rig):
    n = rig.closed("Sample Rd & Bravo Ave" + PC, 2)
    rig.fix("E60", 0)
    c = rig.call(6, 1, "3 Delta Ave" + PC)
    rig.look()
    got = inc(rig, c)["route_notices"]
    assert [(x["incident_id"], x["units"], x["place"]) for x in got] == [(n, ["E60"], "Sample Rd at Bravo Ave")]
    assert got[0]["title"].startswith("Road closure until ") and got[0]["title"].endswith(", Sample Rd at Bravo Ave")
    assert "place_notices" not in inc(rig, c)
    for listed in answers(rig, c)[c]:
        if listed:
            assert [(x["incident_id"], x["units"]) for x in listed["route_notices"]] == [(str(n), ["E60"])]


@pytest.mark.parametrize("address", ["Sample Rd between Alpha Ave and Cedar Ave", "150 Sample Rd"])
def test_a_block_and_a_house_number(rig, address):
    n = rig.closed(address + PC, 2)
    rig.fix("E60", 0)
    assert rig.ahead(rig.call(6, 1, "3 Delta Ave" + PC)) == [(n, ["E60"])]


def test_a_block_is_not_passed_by_a_route_that_only_crosses_it(rig):
    rig.closed("Sample Rd between Alpha Ave and Cedar Ave" + PC, 2)
    rig.fix("E60", 3, -1)                                    # up Cedar Ave to the block's end, and on east
    assert rig.ahead(rig.call(6, 1, "3 Delta Ave" + PC)) == []


@pytest.mark.parametrize("address, i, label", [
    ("Sample Rd", 2, None),                                  # a street, nowhere on it
    ("Sample Rd & Bravo Ave", 2, "Sample Road & Bravo Avenue, Rye Brook"),       # its map point is in another town
    ("Sample Rd & Nowhere St", 2, None),
    ("150 Sample Rd", 2, "Sample Road, Port Chester"),       # a map point of the street, not of the house
])
def test_no_sure_place_is_on_no_route(rig, address, i, label):
    rig.closed(address + PC, i, label=label)
    rig.fix("E60", 0)
    assert rig.ahead(rig.call(6, 1, "3 Delta Ave" + PC)) == []


def test_with_no_map_point_it_is_on_no_route(rig):
    by_hand(rig, "pcfd", kind="ROAD", address="Sample Rd & Bravo Ave" + PC)
    rig.fix("E60", 0)
    assert rig.ahead(rig.call(6, 1, "3 Delta Ave" + PC)) == []


def test_a_building_notice_is_never_on_a_route(rig):
    rig.closed("150 Sample Rd" + PC, 2, kind="ALARM-OFF")
    rig.fix("E60", 0)
    assert rig.ahead(rig.call(6, 1, "3 Delta Ave" + PC)) == []


def test_passed_it_goes_once_and_stays_gone(rig):
    n = rig.closed("Sample Rd & Bravo Ave" + PC, 2)
    rig.fix("E60", 0)
    c = rig.call(6, 1, "3 Delta Ave" + PC)
    assert rig.ahead(c) == [(n, ["E60"])]
    before = rig.cad.store.state_rev
    rig.fix("E60", 1)
    assert rig.ahead(c) == [(n, ["E60"])] and rig.cad.store.state_rev == before      # moving alone changes nothing
    rig.fix("E60", 4)
    assert rig.ahead(c) == [] and rig.cad.store.state_rev != before
    rig.fix("E60", 0, 2)                                     # sent round again on the same trip
    rig.fix("E60", 0)
    assert rig.ahead(c) == []


def test_each_rig_by_its_own_route_and_on_location_takes_it_off(rig):
    n = rig.closed("Sample Rd & Bravo Ave" + PC, 2)
    rig.fix("E60", 0)
    rig.fix("E61", 4)                                        # beyond it already
    c = rig.call(6, 1, "3 Delta Ave" + PC, units=("E60", "E61"))
    assert rig.ahead(c) == [(n, ["E60"])]
    rig.cad.unit_status(rig.unit("E60"), {"status": "OS", "operator": "Lt. Test"})
    assert rig.ahead(c) == []


def test_a_chiefs_car_counts_from_where_it_is_and_never_from_a_guess(rig):
    n = rig.closed("Sample Rd & Bravo Ave" + PC, 2)
    chief = next(u["name"] for u in rig.cad.store.units() if u["kind"] == "chief")
    c = rig.call(6, 1, "3 Delta Ave" + PC, units=(chief,))
    assert rig.ahead(c) == []                                # no fix: its start is not known
    rig.fix(chief, 0)
    assert rig.ahead(c) == [(n, [chief])]


def test_the_notice_closed_leaves_and_it_is_matched_once(rig, monkeypatch):
    n = rig.closed("Sample Rd & Bravo Ave" + PC, 2)
    rig.fix("E60", 0)
    c = rig.call(6, 1, "3 Delta Ave" + PC)
    seen = []
    real = routenotices.passes
    monkeypatch.setattr(routenotices, "passes", lambda *a: (seen.append(1), real(*a))[1])
    assert rig.ahead(c) == [(n, ["E60"])]
    for _ in range(5):
        rig.clock.t += 1
        rig.look()
    assert len(seen) == 1                                    # kept until the route or the notices change
    rig.cad.close(n, {"disposition": rig.cad.lists.dispositions[0]["code"], "operator": "Lt. Test"})
    assert rig.ahead(c) == []


def test_with_no_console_the_sweep_looks(rig):
    n = rig.closed("Sample Rd & Bravo Ave" + PC, 2)
    rig.fix("E60", 0)
    c = rig.call(6, 1, "3 Delta Ave" + PC)
    tick(rig)
    assert [x["incident_id"] for x in inc(rig, c)["route_notices"]] == [n]


def test_a_block_written_with_an_ampersand(rig):
    n = rig.closed("Sample Rd between Alpha Ave & Cedar Ave" + PC, 2)
    rig.fix("E60", 0)
    assert rig.ahead(rig.call(6, 1, "3 Delta Ave" + PC)) == [(n, ["E60"])]


def test_an_unsure_map_point_is_on_no_route(rig):
    n = rig.closed("Sample Rd & Bravo Ave" + PC, 2)
    rig.cad.store.update_incident(n, {"geo_alts": '[{"label": "Sample Road"}]'}, "Lt. Test")
    rig.fix("E60", 0)
    assert rig.ahead(rig.call(6, 1, "3 Delta Ave" + PC)) == []


def test_two_for_one_spot_on_the_way_are_one_with_the_later_end(rig):
    rig.closed("Sample Rd & Bravo Ave" + PC, 2, hours=1)
    later_ = rig.closed("Sample Rd & Bravo Ave" + PC, 2, hours=9)
    rig.fix("E60", 0)
    assert rig.ahead(rig.call(6, 1, "3 Delta Ave" + PC)) == [(later_, ["E60"])]


def test_one_the_street_line_stands_for_is_not_said_again_on_the_way(rig):
    rig.closed("Sample Rd" + PC, 2, hours=1)
    rig.closed("Sample Rd" + PC, 2, hours=9)
    first = rig.closed("Sample Rd & Bravo Ave" + PC, 2, hours=1)
    last = rig.closed("Sample Rd & Bravo Ave" + PC, 2, hours=9)
    rig.fix("E60", 0)
    c = rig.call(6, 0, "Sample Rd & Delta Ave" + PC)
    rig.look()
    got = inc(rig, c)
    assert first not in [x["incident_id"] for x in got["place_notices"]]
    assert last in [x["incident_id"] for x in got["place_notices"]] and "route_notices" not in got


BLOCK_ = "Sample Rd between Alpha Ave and Cedar Ave" + PC


@pytest.mark.parametrize("start, turn", [(5, 3), (0, 1)])
def test_a_route_that_turns_off_at_the_blocks_end_has_not_gone_along_it(rig, start, turn):
    rig.closed(BLOCK_, 2)
    rig.fix("E60", start)
    assert rig.ahead(rig.call(turn, -1, "3 Elm Ct" + PC)) == []


def short_block():
    """Sample Rd with Fox Ave 21 m east of Alpha Ave: a short block between them."""
    w = Ways()
    w.add([at(i, 0) for i in (0, 1, 1.25, 2, 3, 4)], name="Sample Road")
    for i, name in ((1, "Alpha Avenue"), (1.25, "Fox Avenue"), (3, "Cedar Avenue")):
        w.add([at(i, -1), at(i, 0)], name=name)
    return w.graph()


@pytest.mark.parametrize("start, to, hit", [((0, 0), (3, -1), True), ((4, 0), (0, 0), True), ((0, 0), (1, -1), False),
                                            ((4, 0), (1.25, -1), False)])
def test_a_short_block_needs_both_its_ends(rig, start, to, hit):
    g = short_block()
    rig.cad.routes = Routes(lambda: g, lambda: rig.cad.eta, clock=rig.cad.clock, spawn=lambda fn: fn())
    n = rig.closed("Sample Rd between Alpha Ave and Fox Ave" + PC, 1)
    rig.fix("E60", *start)
    assert rig.ahead(rig.call(*to, "3 Elm Ct" + PC)) == ([(n, ["E60"])] if hit else [])


def test_a_route_around_a_short_block_has_not_gone_along_it():
    g, mark = short_block(), routenotices._samples([(0.0, 0.0), (21.0, 0.0)])
    assert routenotices.passes(g, [(-80, 0), (0, 0), (21, 0), (100, 0)], mark) is not None
    assert routenotices.passes(g, [(-80, 0), (0, 0), (0, 60), (21, 60), (21, 0), (100, 0)], mark) is None


def test_the_ends_of_a_block_are_left_out_further_than_a_route_reaches():
    assert routenotices.END_M > routenotices.ON_M


def test_a_house_number_is_at_the_house_not_the_countys_corner(rig):
    n = rig.closed("150 Sample Rd" + PC, 2)
    rig.cad.update(n, {"cross_street": "Cedar Ave", "operator": "Lt. Test"})
    rig.fix("E60", 5)
    assert rig.ahead(rig.call(3, -1, "3 Elm Ct" + PC)) == []
    rig.fix("E61", 0)
    assert rig.ahead(rig.call(6, 1, "3 Delta Ave" + PC, eid="C2", units=("E61",))) == [(n, ["E61"])]


def test_a_crossing_counts_only_for_a_route_on_one_of_its_streets():
    g = grid()
    lon, lat = at(2, 0)
    row = {"address": "Sample Rd & Bravo Ave" + PC, "lat": lat, "lon": lon, "geo_label": "Sample Road, Port Chester"}
    spot = routenotices.spot(g, routenotices.streets_of(g), row)
    x, y = g.to_xy(lon, lat)
    along = lambda dx, dy, off=0.0: [(x - dx, y - dy + off), (x, y + off), (x + dx, y + dy + off)]
    assert routenotices.passes(g, along(60, 0), spot) == pytest.approx(60, abs=1)         # on Sample Rd
    assert routenotices.passes(g, [(x, y - 60), (x, y)], spot) is not None                # up Bravo Ave to the corner
    assert routenotices.passes(g, along(40, 40), spot) is None                            # over it, another way
    assert routenotices.passes(g, along(60, 0, off=8), spot) is None                      # a road beside it


@pytest.mark.parametrize("now, shown", [(4, False), (1, True)])
def test_after_a_restart_a_rig_past_it_is_not_told_again(rig, now, shown):
    n = rig.closed("Sample Rd & Bravo Ave" + PC, 2)
    rig.fix("E60", 0)
    c = rig.call(6, 1, "3 Delta Ave" + PC)
    assert rig.ahead(c) == [(n, ["E60"])]
    rig.fix("E60", now)
    rig.look()
    g = rig.g
    rig.cad.routes = Routes(lambda: g, lambda: rig.cad.eta, clock=rig.cad.clock, spawn=lambda fn: fn())     # memory only
    rig.cad.route_notices = routenotices.RouteNotices(rig.cad)
    rig.fix("E60", now)
    assert rig.ahead(c) == ([(n, ["E60"])] if shown else [])


def test_the_route_notices_never_stop_the_sweep(rig, monkeypatch):
    until, hhmm = later(rig, 3)
    road = put(rig, "N1", "SAMPLE RD PORT_CHESTER", typ="NOTIF/FIRE", comments=(f"ROAD CLOSED UNTIL {hhmm}",))
    county_close(rig, "N1")
    put(rig, "N2", "SAMPLE RD PORT_CHESTER", typ="NOTIF/FIRE", comments=("ROAD REOPENED",))
    said: list = []
    monkeypatch.setattr(rig.cad, "log", said.append)

    def broken():
        raise RuntimeError("no")
    monkeypatch.setattr(rig.cad.route_notices, "ways", broken)
    tick(rig)
    tick(rig)
    assert rig.cad.store.incident(road)["status"] not in ("queued", "pending", "active")
    got = [s for s in said if "route notices" in s]
    assert len(got) == 1 and got[0].endswith("RuntimeError")


@pytest.mark.parametrize("alts, sure", [
    ("", True), ('[{"label": "14 Sample Rd", "second": true, "kept": true}]', True),
    ('[{"label": "14 Sample Rd", "second": true}]', False), ('[{"label": "14 Sample Rd"}]', False)])
def test_what_a_joined_page_also_said_leaves_a_confirmed_spot_on_the_route(alts, sure):
    """A corrected read-back leaves the first hearing on the card (#1528): the map's place is as sure as it was."""
    g = grid()
    lon, lat = at(2, 0)
    row = {"address": "Sample Rd & Bravo Ave" + PC, "lat": lat, "lon": lon, "geo_label": "Sample Road, Port Chester",
           "geo_alts": alts}
    assert (routenotices.spot(g, routenotices.streets_of(g), row) is not None) is sure
    assert streetnotices.town(dict(row, address="Nowhere Ln", address_raw="Nowhere Ln", geo_label="Nowhere Ln, Rye Brook",
                                   place_address="", cross_street="")) == ("rye brook" if sure else "")
