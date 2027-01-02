"""/api/v1 map layers (#565): the two reads over the real handler, with invented points."""
import json
import sqlite3
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from sizeup import roads as roads_mod
from sizeup.api.v1.handler import V1
from sizeup.api.v1.layers import MAX_POINTS, Layers
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.switches import Switches
from tests.test_api_v1_change_kinds import Real
from tests.test_api_v1_layers_spec import load as spec_of
from tests.test_rig_location import RIG, TAB, make

LIST = "/api/v1/layers"
RAIL = {"at": 1_800_000_000.0, "poles": [{"id": "243A", "lon": 20.0, "lat": 10.0}, {"id": "9", "lon": 20.1, "lat": 10.1}],
        "mileposts": [{"mp": 3.1, "lon": 20.0, "lat": 10.0}, {"mp": 3.0, "lon": 20.0, "lat": 10.0}]}


def marker(value, lat=10.0, route="I-0", d="NB"):
    return {"label": f"{route} {d} MM {value}", "route": route, "dir": d, "value": value, "lat": lat, "lon": 20.0}


def fits(name, value):
    schema = spec_of(f"schemas/{name}.yaml")
    assert not [e.message for e in Draft202012Validator(schema).iter_errors(value)], (name, value)


@pytest.fixture(autouse=True)
def cad(tmp_path):
    """The CAD that says what the signed-in person may do; the layers come from none of it."""
    CAD[:] = [make(tmp_path)[0]]


CAD: list = []


def hub(rail=RAIL, markers=(marker("10.0"), marker("9.9")), on=True, log=None):
    trains = SimpleNamespace(assets=SimpleNamespace(doc=rail))
    roads = SimpleNamespace(places={"mileposts": list(markers), "exits": []} if markers else {}, places_built="2026-01-02")
    ticks = iter(range(1, 10_000))
    v1 = V1(switches=Switches(lambda: True, lambda: {"reads": on}), cad=CAD[0],
            resolver=lambda h: Principal(TAB, RIG) if "Authorization" in h else None,
            limits=Limits(clock=lambda: float(next(ticks))))
    v1.layers = Layers(trains, roads, log=log)
    return v1, trains, roads


def get(v1, path, etag=None, who=True):
    h = {**({"Authorization": "x"} if who else {}), **({"If-None-Match": etag} if etag else {})}
    status, body, _, extra = v1.respond("GET", path, "", h)
    return status, json.loads(body) if body else None, extra


def listed(v1) -> dict:
    return {x["key"]: x for x in get(v1, LIST)[1]["layers"]}


def test_the_list_and_each_layer_fit_the_spec_and_agree():
    v1, _, _ = hub()
    status, got, extra = get(v1, LIST)
    assert status == 200 and extra["Cache-Control"] == "private, max-age=3600"
    fits("LayerList", got)
    assert [x["key"] for x in got["layers"]] == ["rail-poles", "rail-mileposts", "highway-mileposts"]
    for x in got["layers"]:
        status, layer, head = get(v1, f"{LIST}/{x['key']}")
        assert status == 200 and head["ETag"] == f'"{x["version"]}"' and head["Cache-Control"] == extra["Cache-Control"]
        fits("LayerPoints", layer)
        assert layer["version"] == x["version"] and len(layer["points"]) == x["count"] == 2
    poles = get(v1, f"{LIST}/rail-poles")[1]["points"]
    assert [p["label"] for p in poles] == ["9", "243A"] and set(poles[0]) == {"lat", "lon", "kind", "label"}
    rail = get(v1, f"{LIST}/rail-mileposts")[1]["points"]
    assert [(p["label"], p["kind"]) for p in rail] == [("3", "milepost"), ("3.1", "tenth")]
    road = get(v1, f"{LIST}/highway-mileposts")[1]["points"]
    assert [(p["label"], p["kind"], p["route"], p["dir"]) for p in road] == [
        ("9.9", "tenth", "I-0", "NB"), ("10.0", "milepost", "I-0", "NB")]


def test_an_unchanged_answer_is_a_304():
    v1, _, _ = hub()
    for path in (LIST, f"{LIST}/rail-poles"):
        etag = get(v1, path)[2]["ETag"]
        status, body, extra = get(v1, path, etag)
        assert status == 304 and body is None and extra["ETag"] == etag


def test_the_version_is_the_points_alone_whatever_their_order_or_when_read():
    v1, trains, roads = hub()
    before = listed(v1)
    trains.assets.doc = {**RAIL, "at": RAIL["at"] + 40 * 86400, "poles": RAIL["poles"][::-1]}     # read again, same data
    roads.places = {"mileposts": [marker("9.9"), marker("10.0")], "exits": []}
    after = listed(v1)
    assert {k: x["version"] for k, x in after.items()} == {k: x["version"] for k, x in before.items()}
    assert after["rail-poles"]["date"] > before["rail-poles"]["date"]
    assert listed(hub()[0]) == before                                    # another task, a restart
    trains.assets.doc = {**RAIL, "poles": RAIL["poles"][:1]}
    assert listed(v1)["rail-poles"]["version"] != before["rail-poles"]["version"]


def test_no_data_is_not_listed_and_reads_as_not_found():
    v1, trains, _ = hub(rail=None, markers=())
    assert get(v1, LIST)[1] == {"layers": []}
    assert get(v1, f"{LIST}/rail-poles")[0] == 404 and get(v1, f"{LIST}/nothing")[0] == 404
    trains.assets.doc = RAIL                                             # it arrives: listed with no restart
    assert "rail-poles" in listed(v1)
    v1.layers = Layers(None, None)
    assert get(v1, LIST)[1] == {"layers": []}


def test_bad_or_oversized_data_costs_its_own_layer_only():
    said = []
    many = [marker(f"{i / 10:.1f}", lat=10 + i / 1e5) for i in range(MAX_POINTS + 1)]
    v1, _, _ = hub(rail={**RAIL, "mileposts": [{"lat": 1}]}, markers=many, log=said.append)
    assert set(listed(v1)) == {"rail-poles"} and len(said) == 2
    listed(v1)
    assert len(said) == 2                                                # built once for each copy of the data


def test_signed_in_only_and_off_with_reads():
    assert get(hub()[0], LIST, who=False)[0] == 401
    assert get(hub(on=False)[0], LIST)[0] == 404


def test_the_gazetteers_own_date(tmp_path):
    p = tmp_path / "g.sqlite"
    db = sqlite3.connect(p)
    db.executescript("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
                     "INSERT INTO meta VALUES ('built', '2026-01-02T03:04:05+00:00'),"
                     "('places_built', '2026-02-03T03:04:05+00:00')")
    db.close()
    assert roads_mod.places_date(p) == "2026-02-03" and roads_mod.places_date(tmp_path / "none") == ""


def test_the_hubs_server_gives_its_own_data_to_a_signed_in_phone(tmp_path, monkeypatch):
    real = Real(tmp_path, monkeypatch, ("auth", "reads"))
    try:
        real.app.trains.assets.doc = RAIL
        tok = real.sign_in("riva@example.org")
        status, got = real.api("GET", LIST, tok)
        assert status == 200 and {"rail-poles", "rail-mileposts"} <= {x["key"] for x in got["layers"]}, got
        status, layer = real.api("GET", f"{LIST}/rail-poles", tok)
        assert status == 200 and [p["label"] for p in layer["points"]] == ["9", "243A"]
    finally:
        real.stop()


TICK = [[20.0, 10.0], [20.0, 10.0001234567]]          # [[lon, lat] x2], as railassets.RailRef.ticks has them


def with_line(trains, ticks):
    trains.model = SimpleNamespace(ref=SimpleNamespace(ticks=ticks))


def test_a_structure_has_its_line_across_the_tracks_where_the_hub_has_one():
    v1, trains, _ = hub()
    bare = listed(v1)
    with_line(trains, {"243A": TICK})                   # the line loaded: "9" is away from it
    status, _, _, _ = v1.respond("GET", f"{LIST}/rail-poles", "", {"Authorization": "x"})
    body = get(v1, f"{LIST}/rail-poles")[1]
    fits("LayerPoints", body)
    nine, other = body["points"]
    assert status == 200 and "tick" not in nine
    assert other["tick"] == [{"lat": 10.0, "lon": 20.0}, {"lat": 10.000123, "lon": 20.0}]
    now = listed(v1)
    assert now["rail-poles"]["version"] != bare["rail-poles"]["version"]
    assert now["rail-mileposts"]["version"] == bare["rail-mileposts"]["version"]
    with_line(trains, {"243A": TICK})                   # built again from the same data: the same version
    assert listed(v1) == now
    with_line(trains, {"243A": [TICK[0], [20.0, 10.0002]]})
    assert listed(v1)["rail-poles"]["version"] != now["rail-poles"]["version"]


@pytest.mark.parametrize("bad", [[[20.0, 10.0]], [[20.0, 10.0], [20.0]], [[20.0, 10.0], ["x", 10.0]],
                                 [[20.0, 10.0], [20.0, float("nan")]], [[20.0, 10.0], [200.0, 95.0]], None])
def test_a_line_that_cant_be_read_leaves_the_point(bad):
    v1, trains, _ = hub()
    with_line(trains, {"243A": bad, "9": TICK})
    nine, other = get(v1, f"{LIST}/rail-poles")[1]["points"]
    assert "tick" in nine and "tick" not in other and other["label"] == "243A"
