"""The app's live aircraft (docs/mobile-api.md section 5.9), with invented flights."""
from __future__ import annotations

import json

import pytest
from openapi_spec_validator import validate

from sizeup import aircraft as air
from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.switches import Switches
from tests import openapi_spec as oas
from tests.test_api_v1_reads import TICK, conforms, get, resolver, seed

PATH = "/api/v1/map/aircraft"
ON = {"reads": True, "map_aircraft": True}
NOW = 1_790_000_000.0


def plane(**more) -> dict:
    return {"hex": "a00001", "cs": "EXM123", "flight": "EXM123", "reg": "", "type": "E75L", "model": "", "airline": "",
            "kind": "", "cat": "A3", "lat": 41.03, "lon": -73.68, "alt": 1900, "gs": 140, "trk": 335, "tr": None,
            "vr": -700, "sq": "1200", "emerg": "", "sos": False, "phase": "arriving", "dist": 2.5, "eta": 64,
            "age": 1.5, "pos": "adsb", "src": "adsbfi", "det": "", "op": "Pat Example", "op_src": "faa",
            "year": "2001", "trail": [[-73.67, 41.01], [-73.68, 41.03]], **more}


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


def layer(clock, view=None, overhead=(), n=3) -> air.AircraftLayer:
    def no_fetch(*a, **k):
        raise AssertionError("a read of the API fetched from a source")
    x = air.AircraftLayer(registry=False, fetch=no_fetch, adsbfi_url="http://adsbfi.invalid", adsblol_url="http://adsblol.invalid", clock=clock, log=lambda _: None, airlines={})
    x.view = [plane()] if view is None else view
    x.overhead = list(overhead)
    x.st.update(at=clock(), fetched=clock(), seq=1)
    for f in x.feeds:
        f.st.update(ok=clock(), n=n)
    return x


@pytest.fixture
def cad(tmp_path):
    c = seed(tmp_path, calls=1)[0]
    c.clock_air = Clock()
    c.aircraft_layer = layer(c.clock_air)
    return c


def read(cad, who="val", flags=ON, **headers):
    v1 = V1(switches=Switches(lambda: True, lambda: flags), resolver=resolver, cad=cad,
            limits=Limits(clock=lambda: float(next(TICK))))
    return get(v1, PATH, who=who, **headers)


def test_the_spec_has_the_path_and_its_example_fits():
    from jsonschema import Draft202012Validator
    import yaml
    doc = oas.spec()
    validate(doc)
    assert set(doc["paths"][PATH]) == {"get"}
    schema = oas.bundle(yaml.safe_load((oas.SPEC_DIR / "schemas/MapAircraft.yaml").read_text()), oas.SPEC_DIR / "schemas" / "x")
    Draft202012Validator(schema).validate(yaml.safe_load((oas.SPEC_DIR / "examples/MapAircraft.yaml").read_text()))


def test_off_by_default_and_signed_in_only(cad):
    assert read(cad, flags={"reads": True})[0] == 404
    assert read(cad, flags={"map_aircraft": True})[0] == 404
    assert read(cad, who=None)[0] == 401
    assert cad.aircraft_layer.asked == 0.0                                     # refused: nobody is looking


def test_an_aircraft_as_the_web_draws_it_and_never_its_operator(cad):
    status, body, headers = read(cad)
    assert status == 200 and headers["Cache-Control"] == "private, no-cache"
    conforms(body, "GET", PATH)
    assert body["aircraft"] == [{"id": "a00001", "callsign": "EXM123", "type": "E75L", "category": "A3",
                                 "phase": "arriving", "lat": 41.03, "lon": -73.68, "altitude_ft": 1900, "speed_kt": 140,
                                 "track_deg": 335, "vertical_fpm": -700, "trend": "descending", "squawk": "1200",
                                 "distance_nm": 2.5, "eta_s": 64, "position": "adsb", "fix_at": NOW - 1.5,
                                 "trail": [[-73.67, 41.01], [-73.68, 41.03]]}]
    assert "Pat Example" not in json.dumps(body) and not body["stale"] and body["every_s"] == air.PRIMARY_S
    fi = next(c for c in body["credits"] if c["url"] == "https://adsb.fi")
    assert "non-commercial" in fi["licence"] and len(body["credits"]) == 1


def test_overhead_ground_helicopter_emergency_and_the_other_credit(cad):
    over = {"hex": "a00002", "cs": "EXM9", "type": "B738", "lat": 41.1, "lon": -73.7, "alt": 9000, "gs": 300, "trk": 90,
            "dist": 2.0, "age": 0.0}
    cad.aircraft_layer.view = [plane(alt="ground", vr=0, src="adsblol", cat="A7", emerg="squawk 7700 (emergency)")]
    cad.aircraft_layer.overhead = [over]
    body = read(cad)[1]
    conforms(body, "GET", PATH)
    first, second = body["aircraft"]
    assert first["on_ground"] and first["helicopter"] and "altitude_ft" not in first and "trend" not in first
    assert first["emergency"] == "squawk 7700 (emergency)"
    assert second["overhead"] and "trail" not in second and "phase" not in second
    assert body["credits"][0]["licence_url"] == "https://opendatacommons.org/licenses/odbl/1-0/"


def test_one_copy_for_every_phone_until_the_picture_changes(cad):
    status, body, headers = read(cad)
    cad.aircraft_layer.view[0]["lat"] = 40.0                                   # no new picture: not built again
    assert read(cad)[1] == body
    assert read(cad, **{"If-None-Match": headers["ETag"]})[0] == 304
    cad.aircraft_layer.st["seq"] += 1
    status, again, _ = read(cad, **{"If-None-Match": headers["ETag"]})
    assert status == 200 and again["aircraft"][0]["lat"] == 40.0 and again["version"] != body["version"]


def test_a_read_marks_someone_looking_and_nothing_more(cad):
    x = cad.aircraft_layer                                                     # (its fetch raises)
    assert not x.demanded()
    read(cad)
    assert x.demanded() and not x._wake.is_set()
    primary = x.primary()
    assert x.interval(primary, True) == air.PRIMARY_S
    cad.clock_air.t += air.DEMAND_S + 1
    assert not x.demanded()                                                    # the mark runs out by itself


def test_a_source_that_fails_or_says_nothing_is_never_a_quiet_sky(cad):
    x = cad.aircraft_layer
    x.st["error"] = "no feed answering"
    assert read(cad)[1]["stale"]
    x.st["error"] = ""
    cad.clock_air.t += air.STALE_S + 1
    assert read(cad)[1]["stale"]
    x.st.update(fetched=cad.clock_air(), seq=2)
    x.view = []
    for f in x.feeds:
        f.st.update(ok=cad.clock_air(), n=0)                                   # it answers, with nobody anywhere
    body = read(cad)[1]
    assert body["stale"] and body["aircraft"] == [] and body["credits"]
    x.feeds[0].st["n"] = 4                                                     # somebody, elsewhere: a quiet field
    assert not read(cad)[1]["stale"]
    cad.clock_air.t += air.DROP_S + 1
    status, body, headers = read(cad)
    assert status == 503 and headers["Retry-After"] == "5"
    x.st["fetched"] = None
    assert read(cad)[0] == 503
    cad.aircraft_layer = None
    assert read(cad)[0] == 503
