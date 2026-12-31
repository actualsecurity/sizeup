"""`run` and `spot` on a place of GET /api/v1/rigs (#1661): the console map's own, beside the reported place, which they
never replace, and gone when the place is. Synthetic only."""
import pytest

from sizeup.api.v1.reads import _drawn
from tests.test_api_v1_rigs import PHONE_TAP, SPOT, Api, call, fits
from tests.test_rig_location import no_slack, seen_at_the_firehouse  # noqa: F401 (autouse)

DRAWN = {"ll": [-73.6702, 41.0052], "heading": 90.0, "on": "street_edge", "off_m": 28, "estimated": False}


@pytest.fixture
def api(tmp_path, monkeypatch):
    api = Api(tmp_path)
    monkeypatch.setattr(api.cad.livespots, "apply", lambda items, *a: {i[0]: DRAWN for i in items})
    return api


def rigs(api):
    places = api.call("GET", "/api/v1/rigs", "other")[1]
    fits("RigPlaces", places)
    return {p["name"]: p for p in places["items"]}


def test_a_live_rig_says_where_to_draw_it_and_keeps_its_place(api):
    call(api.cad, "E60")
    api.send()
    got = rigs(api)
    assert got["E60"]["spot"] == {k: v for k, v in DRAWN.items() if k != "estimated"}
    assert (got["E60"]["lat"], got["E60"]["lon"]) == (SPOT["lat"], SPOT["lon"])
    drawn = {m["unit"]: (m.get("spot"), m.get("run")) for m in api.cad.state()["map"]["markers"]}
    assert (DRAWN, got["E60"].get("run")) == drawn["E60"]                         # the console's own, both
    assert "spot" not in got["E61"] and "run" not in got["E61"]                  # an estimated place


def test_a_share_that_ended_has_no_spot_either(api):
    call(api.cad, "E60")
    api.send()
    api.call("PUT", PHONE_TAP, body={"in_rig": False})
    assert not [p for p in rigs(api).values() if "spot" in p or "run" in p or p["live"]]


def test_no_place_no_spot():
    assert _drawn({"lat": None, "spot": DRAWN}) == {} and _drawn({"lat": 41.0}) == {}
