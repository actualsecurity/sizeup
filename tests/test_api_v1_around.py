"""The size-up's `around` (#1262): weather, alerts, road closures, rail and highways around a call. Everything is
invented. The call is on Example Ave (running north); the one firehouse is on Station Rd, which meets the avenue 500 m
south of the call."""

from types import SimpleNamespace

import pytest

from sizeup import roadgraph, weather
from sizeup.cad.routes import Routes
from sizeup.gis import DEFAULT_LAYERS, Gis
from sizeup.roadprojects import RoadProjects
from sizeup.roads import BasicAuth, Roads
from tests.test_api_v1_reads import conforms, get, seed, v1_for
from tests.test_api_v1_size_up import PATH, at, put, square

NOW = 1_767_225_600.0


def no_network(*a, **kw):
    raise AssertionError("a phone asking must not reach outside the hub")


def line(c, *points):
    return {"type": "LineString", "coordinates": [[at(c.lat, c.lon, n, e)[1], at(c.lat, c.lon, n, e)[0]] for n, e in points]}


def event(c, eid, north, east, road, *, layer="roadwork", closure="full", start=NOW - 3600, end=NOW + 3600,
          along="north", **more):
    pts = [(north - 40, east), (north + 40, east)] if along == "north" else [(north, east - 40), (north, east + 40)]
    lat, lon = at(c.lat, c.lon, north, east)
    return {"id": eid, "layer": layer, "road": road, "description": "", "closure": closure, "closed": True,
            "start": start, "end": end, "updated": NOW - 600, "lat": lat, "lon": lon, "source": "511NY",
            "line": line(c, *pts)["coordinates"], **more}


@pytest.fixture
def cad(tmp_path):
    c, ids = seed(tmp_path)
    c.ids = ids
    inc = c.store.incident(ids[0])
    c.lat, c.lon = inc["lat"], inc["lon"]

    g = Gis(layers=tuple(l for l in DEFAULT_LAYERS if l.key in ("municipalities", "rail")), load=False)
    g.cache_loaded = True
    c.gis = g
    put(g, "municipalities", [square(c.lat, c.lon, 5000, NAME="Exampleton")])
    put(g, "rail", [{"type": "Feature", "id": 1, "properties": {"NAME": "EXAMPLE RAIL"},
                     "geometry": line(c, (-200, 60), (200, 60))}])

    def way(wid, name, kind, *points):
        ids_ = [{(0, 0): 1, (-500, 0): 2}.get(p, wid * 100 + i) for i, p in enumerate(points)]
        return {"type": "way", "id": wid, "tags": {"highway": kind, "name": name}, "nodes": ids_,
                "geometry": [dict(zip(("lat", "lon"), at(c.lat, c.lon, *p))) for p in points]}
    c.graph = roadgraph.Graph(roadgraph.build({"elements": [
        way(1, "Example Avenue", "residential", (-900, 0), (-500, 0), (0, 0), (300, 0)),
        way(2, "Station Road", "residential", (-500, 700), (-500, 0)),
        way(3, "Example Thruway", "motorway", (-300, -80), (0, -80), (300, -80))]}))
    c.graph.meta.update(bbox=[c.lon - 0.1, c.lat - 0.1, c.lon + 0.1, c.lat + 0.1], osm_base="2026-01-01T00:00:00Z")
    c.firehouses = [{"name": "Station 1", "short": "Sta 1", "address": "1 Station Rd",
                     "ll": [at(c.lat, c.lon, -500, 650)[1], at(c.lat, c.lon, -500, 650)[0]]}]
    c.routes = Routes(lambda: c.graph, lambda: c.eta, firehouses=lambda: c.firehouses, log=c.log)

    w = weather.Weather(fetch=no_network, log=c.log, clock=lambda: NOW)
    w.conditions = {"at": NOW - 600, "station": "KHPN", "text": "Light Snow", "temp_f": 29, "wind_mph": 14,
                    "gust_mph": 27, "wind_deg": 315}
    w.alerts = [{"id": "a", "event": "Winter Storm Warning", "level": "warning", "until": NOW + 3600, "onset": NOW - 60,
                 "marine": False},
                {"id": "b", "event": "Gale Warning", "level": "warning", "until": NOW + 3600, "onset": None,
                 "marine": True},
                {"id": "c", "event": "Flood Watch", "level": "watch", "until": NOW + 90000, "onset": NOW + 7200,
                 "marine": False}]
    for feed in ("alerts", "conditions"):
        w.status[feed]["at"] = NOW - 60

    roads = Roads(urls={"events": "https://events.invalid/x"}, thruway_urls={"events": "https://events.invalid/t"},
                  auth=BasicAuth("u", "p"), auth_feeds=("events",),
                  fetch=no_network, log=c.log, clock=lambda: NOW)
    for name in ("511ny", "thruway"):
        roads.provider(name).status["events"]["at"] = NOW - 60
    works = RoadProjects([], roads=roads, fetch=no_network, log=c.log, clock=lambda: NOW)
    works.ask = no_network                                  # waking a source read on demand is a request too
    c.spawned = []
    c.around.clock = lambda: NOW
    c.around.spawn = c.spawned.append
    c.around.connect(w, roads, works)
    c.w, c.r = w, roads
    c.v1 = v1_for(c, around=True)
    c.addrs.catch_up()
    return c


def events(c, *rows, source="511ny"):
    c.r.provider(source).data["events"] = list(rows)
    c.r.rev += 1


def read(c, settle=True):
    code, body, _ = get(c.v1, PATH.replace("{id}", str(c.ids[0])))
    assert code == 200
    conforms(body, "GET", PATH)
    if settle and c.spawned:                # (the drive in, then the closures matched to it: a read each)
        while c.spawned:
            c.spawned.pop()()
        return read(c, settle)
    return body


def around(c):
    return read(c)["around"]


def test_everything_that_is_there(cad):
    events(cad, event(cad, "e1", 100, 0, "Example Ave"))
    got = around(cad)
    assert got["weather"] == {"observed_at": NOW - 600, "station": "KHPN", "temp_f": 29, "temp_concern": "freezing",
                              "wind": {"mph": 14, "gust_mph": 27, "from_deg": 315, "from": "NW"},
                              "precipitation": "Light Snow"}
    assert [a["event"] for a in got["alerts"]["items"]] == ["Winter Storm Warning", "Flood Watch"]     # not marine
    [road] = got["roads"]["items"]
    assert road["where"] == "near" and road["closure"] == "full" and road["text"].startswith("Road closed: Example Ave")
    assert got["roads"]["sources"] == ["511NY", "Thruway"] and got["roads"]["way_in_checked"]
    assert got["rail"]["items"] == [{"name": "Example Rail", "distance_ft": 200, "note": "Treat any wires as live"}]
    assert got["highways"] == {"as_of": "2026-01-01", "items": [{"name": "Example Thruway", "distance_ft": 260}]}


def test_with_the_flag_off_the_answer_is_as_before_and_nothing_is_worked_out(cad):
    cad.v1 = v1_for(cad)
    cad.around.read = no_network
    body = read(cad)
    assert "around" not in body and body["failed"] == [] and not cad.spawned


def test_nothing_there_is_an_empty_list(cad):
    put(cad.gis, "rail", [])
    cad.w.alerts = []
    cad.w.conditions.update(text="Clear", temp_f=60)
    got = around(cad)
    assert got["alerts"]["items"] == got["roads"]["items"] == got["rail"]["items"] == []
    assert got["weather"]["precipitation"] == "" and got["weather"]["temp_concern"] == ""


def test_not_known_is_null_never_empty(cad):
    cad.w.alerts = []
    cad.w.status["alerts"]["at"] = NOW - 3600
    cad.w.conditions["at"] = NOW - 3 * 3600
    cad.r.provider("511ny").status["events"]["at"] = NOW - 7200     # the Thruway alone says nothing of a local street
    cad.gis.status["rail"]["at"] = None
    cad.routes = None
    assert around(cad) == dict.fromkeys(("weather", "alerts", "roads", "rail", "highways"))


def test_a_station_that_left_something_out(cad):
    cad.w.conditions.update(wind_mph=None, wind_deg=None, temp_f=None, text="")
    got = around(cad)["weather"]
    assert got["wind"] == {"mph": None, "gust_mph": 27, "from_deg": None, "from": ""}
    assert got["temp_concern"] is None and got["precipitation"] is None


def test_a_call_outside_the_county_is_told_no_none(cad):
    put(cad.gis, "municipalities", [square(cad.lat + 1, cad.lon, 100, NAME="Elsewhere")])
    put(cad.gis, "rail", [])
    got = around(cad)
    assert got["alerts"] is None and got["roads"] is None and got["rail"] is None


def test_an_alert_still_in_force_stands_when_the_reads_stop(cad):
    cad.w.status["alerts"]["at"] = NOW - 3600
    assert [a["event"] for a in around(cad)["alerts"]["items"]] == ["Winter Storm Warning", "Flood Watch"]


def test_the_drive_in(cad):
    events(cad, event(cad, "way", -500, 350, "Station Rd", along="east"),
           event(cad, "off", -500, -400, "Other Rd", along="east"),
           event(cad, "lane", -500, 500, "Station Rd", closure="lanes", along="east"))
    first = read(cad, settle=False)["around"]["roads"]
    assert first is not None and not first["way_in_checked"] and first["items"] == [] and len(cad.spawned) == 1
    roads = around(cad)["roads"]
    assert roads["way_in_checked"]
    assert [(r["road"], r["where"], r["stations"]) for r in roads["items"]] == [("Station Rd", "way_in", ["Sta 1"])]


def test_an_incident_that_closes_the_road_and_what_does_not_count(cad):
    events(cad, event(cad, "flood", 50, 0, "Example Ave", layer="incidents"),
           event(cad, "shoulder", 60, 0, "Example Ave", closure="shoulder"),
           event(cad, "over", 70, 0, "Example Ave", end=NOW - 1),
           event(cad, "later", 80, 0, "Example Ave", start=NOW + 3600, end=NOW + 7200),
           event(cad, "far", 4000, 4000, "Far Rd"))
    assert [r["closure"] for r in around(cad)["roads"]["items"]] == ["full"]


def test_at_most_three_full_closures_first(cad):
    events(cad, *(event(cad, f"l{n}", 40 * n, 0, "Example Ave", closure="lanes") for n in range(1, 4)),
           event(cad, "f", 250, 0, "Example Ave"))
    assert [r["closure"] for r in around(cad)["roads"]["items"]] == ["full", "lanes", "lanes"]


def test_a_fault_in_one_part_keeps_the_others(cad):
    cad.w.status = None
    got = around(cad)
    assert got["alerts"] is None and got["rail"]["items"] and got["weather"]
    assert any("alerts" in s for s in cad.logged)


def test_an_unchanged_answer_is_a_304(cad):
    events(cad, event(cad, "e1", 100, 0, "Example Ave"))
    cad.w.status["alerts"]["at"] = NOW - 800
    read(cad)
    path = PATH.replace("{id}", str(cad.ids[0]))
    _, _, headers = get(cad.v1, path)
    cad.w.status["alerts"]["at"] += 120                       # read again, nothing new
    assert get(cad.v1, path, **{"If-None-Match": headers["ETag"]})[0] == 304


def test_items_kept_from_another_feed_still_say_how_old(cad):
    for name in ("511ny", "thruway"):
        cad.r.provider(name).status["events"]["at"] = None
    lat, lon = at(cad.lat, cad.lon, 100, 0)
    feed = SimpleNamespace(name="wzdx", on=True, status={"at": NOW - 3000})
    item = {"id": "wzdx:1", "source": "WZDx", "kind": "roadwork", "closure": "full", "road": "Example Ave", "start": NOW - 60,
            "end": None, "geometry": {"type": "Point", "coordinates": [lon, lat]}}
    cad.around.roadwork = SimpleNamespace(items=lambda: [item], feeds=[feed])
    roads = around(cad)["roads"]
    assert roads["sources"] == [] and len(roads["items"]) == 1
    assert roads["checked_at"] == (NOW - 3000) // 900 * 900


def test_an_alert_that_starts_within_six_hours_says_when(cad):
    def alert(event, onset):
        return {"id": event, "event": event, "level": "warning", "until": NOW + 90000, "onset": onset, "marine": False}
    cad.w.alerts = [alert("Now Warning", NOW - 60), alert("Soon Warning", NOW + 1800),
                    alert("Later Warning", NOW + 6 * 3600 + 60)]
    assert [(a["event"], a["starts"]) for a in around(cad)["alerts"]["items"]] == \
        [("Now Warning", None), ("Soon Warning", NOW + 1800)]


@pytest.mark.parametrize("how", ["raises", "no route", "no gate"])
def test_a_drive_that_missed_a_firehouse_is_not_checked_and_is_tried_again(cad, how):
    events(cad, event(cad, "way", -500, 350, "Station Rd", along="east"))
    second = dict(cad.firehouses[0], name="Station 2", short="Sta 2", address="2 Station Rd")
    if how == "no gate":
        second.pop("ll")
    cad.firehouses.append(second)
    real, calls = cad.graph.route, []

    def route(*args, **kwargs):
        calls.append(1)
        if how != "no gate" and len(calls) == 2:
            if how == "raises":
                raise ValueError("x")
            return None
        return real(*args, **kwargs)
    cad.graph.route = route
    roads = around(cad)["roads"]
    assert not roads["way_in_checked"] and [r["stations"] for r in roads["items"]] == [["Sta 1"]]     # what is known stays
    assert not cad.spawned                                                              # not again at once
    if how == "no gate":
        second["ll"] = cad.firehouses[0]["ll"]
    cad.around.clock = lambda: NOW + 61
    roads = around(cad)["roads"]
    assert roads["way_in_checked"] and [r["stations"] for r in roads["items"]] == [["Sta 1", "Sta 2"]]


def test_an_alert_in_effect_is_never_pushed_out_by_ones_still_ahead(cad):
    def alert(event, level, onset):
        return {"id": event, "event": event, "level": level, "until": NOW + 90000, "onset": onset, "marine": False}
    cad.w.alerts = [alert(f"Warning {n}", "warning", NOW + 1800) for n in range(3)] + [alert("Now Advisory", "advisory", NOW - 60)]
    assert [a["event"] for a in around(cad)["alerts"]["items"]] == ["Now Advisory", "Warning 0", "Warning 1"]
