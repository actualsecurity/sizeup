"""The app's county layers (sizeup-ios#158, docs/mobile-api.md section 5.8), with invented places and names."""
from __future__ import annotations

import json

import pytest
from openapi_spec_validator import validate

from sizeup import gis as gis_mod
from sizeup.api.v1 import maplayers
from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.switches import Switches
from tests import openapi_spec as oas
from tests.test_api_v1_reads import LAT, LON, TICK, conforms, get, resolver, seed

LIST, ONE = "/api/v1/map/layers", "/api/v1/map/layers/{key}"
ON = {"reads": True, "map_layers": True}
POINT = {"type": "Point", "coordinates": [LON, LAT]}


def square(side: float, steps: int = 40) -> dict:
    """A ring with many points along its sides, as a boundary has."""
    edge = [(i / steps * side) for i in range(steps)]
    ring = ([[LON + d, LAT] for d in edge] + [[LON + side, LAT + d] for d in edge]
            + [[LON + side - d, LAT + side] for d in edge] + [[LON, LAT + side - d] for d in edge])
    return {"type": "Polygon", "coordinates": [ring + [ring[0]]]}


def county(**layers) -> gis_mod.Gis:
    gis = gis_mod.Gis(cache_dir=None, log=lambda _: None, ours=("Example FD",))
    for key, rows in layers.items():
        gis.data[key] = [{"type": "Feature", "properties": p, "geometry": g} for p, g in rows]
        gis.status[key].update(at=1_790_000_000.5, rev=1, n=len(rows))
    return gis


def nursing(**more):
    return {"FACILITY_NAME": "Sample Care Center", "FACILITY_ADDRESS_2": "1 Example Ave", "FACILITY_CITY": "Sample",
            "PHONE": "555-0100", "AVERAGE_OCCUPIED_BEDS": 40.0, "OPERATOR": "Pat Example", **more}


@pytest.fixture
def cad(tmp_path):
    c = seed(tmp_path, calls=1)[0]
    c.gis = county(nursing_homes=[(nursing(), POINT)],
                   fire_districts=[({"FIRENAME": "Example FD", "FIREID": 7}, square(0.02)),
                                   ({"FIRENAME": "Other FD"}, square(0.01))],
                   bridges=[({"DESCRIPTION": "BRIDGE"}, square(0.001))])
    return c


def read(cad, path, who="val", flags=ON, **headers):
    v1 = V1(switches=Switches(lambda: True, lambda: flags), resolver=resolver, cad=cad,
            limits=Limits(clock=lambda: float(next(TICK))))
    return get(v1, path, who=who, **headers)


def one(cad, key, **kw):
    return read(cad, ONE.replace("{key}", key), **kw)


def test_the_spec_has_both_paths_and_its_examples_fit_it():
    from jsonschema import Draft202012Validator
    import yaml
    doc = oas.spec()
    validate(doc)
    assert set(doc["paths"][LIST]) == set(doc["paths"][ONE]) == {"get"}
    for name in ("MapLayerList", "MapLayer"):
        schema = oas.bundle(yaml.safe_load((oas.SPEC_DIR / f"schemas/{name}.yaml").read_text()), oas.SPEC_DIR / "x")
        Draft202012Validator(schema).validate(yaml.safe_load((oas.SPEC_DIR / f"examples/{name}.yaml").read_text()))


def test_off_by_default_and_signed_in_only(cad):
    for path in (LIST, ONE.replace("{key}", "nursing_homes")):
        assert read(cad, path, flags={"reads": True})[0] == 404
        assert read(cad, path, flags={"map_layers": True})[0] == 404
        assert read(cad, path, who=None)[0] == 401


def test_the_list_names_the_layers_we_show_that_have_data_and_no_other(cad):
    status, body, headers = read(cad, LIST)
    assert status == 200 and headers["Cache-Control"] == "private, max-age=3600"
    conforms(body, "GET", LIST)
    assert [x["key"] for x in body["layers"]] == ["nursing_homes", "fire_districts"]       # never the bridges
    first = body["layers"][0]
    assert first == {**first, "name": "Nursing homes", "group": "Facilities", "shape": "point", "icon": "nursing-home",
                     "color": "warn", "count": 1, "data_date": "NYS DOH, Sept 2020", "data_year": 2020,
                     "fetched_at": 1_790_000_000, "credit": "Westchester County GIS"}
    assert read(cad, LIST, **{"If-None-Match": headers["ETag"]})[0] == 304
    assert one(cad, "bridges")[0] == 404 and one(cad, "hydrants")[0] == 404 and one(cad, "schools")[0] == 404


def test_a_care_home_has_its_phone_and_beds_and_no_operator(cad):
    status, body, headers = one(cad, "nursing_homes")
    assert status == 200
    conforms(body, "GET", ONE)
    assert body["points"] == [{"lat": LAT, "lon": LON, "name": "Sample Care Center", "address": "1 Example Ave",
                               "city": "Sample", "phone": "555-0100",
                               "facts": [{"label": "Occupied beds (avg)", "value": "40"}]}]
    assert "Pat Example" not in json.dumps(body)
    assert one(cad, "nursing_homes", **{"If-None-Match": headers["ETag"]})[0] == 304
    cad.gis.data["nursing_homes"] = cad.gis.data["nursing_homes"] * 2                     # a new copy of the data
    cad.gis.status["nursing_homes"]["rev"] += 1
    status, again, h2 = one(cad, "nursing_homes", **{"If-None-Match": headers["ETag"]})
    assert status == 200 and len(again["points"]) == 2 and again["version"] != body["version"]


def test_boundaries_are_outlines_with_ours_marked_and_thinned_and_no_date_is_null(cad):
    cad.gis.data["municipalities"] = [{"type": "Feature", "properties": {"NAME": "Sample Village", "SQMILES": 2.345},
                                       "geometry": square(0.02)}]
    cad.gis.status["municipalities"].update(at=1.0, rev=1)
    body = one(cad, "fire_districts")[1]
    conforms(body, "GET", ONE)
    assert "points" not in body and body["data_year"] == 2011 and "Rye Brook" in body["note"]
    ours = {a["name"]: a for a in body["areas"]}
    assert ours["Example FD"]["ours"] and not ours["Other FD"]["ours"]
    assert ours["Example FD"]["facts"] == [{"label": "District no.", "value": "7"}]
    assert 4 <= len(ours["Example FD"]["geometry"]["coordinates"][0]) <= 6                # 161 points in the county's
    town = one(cad, "municipalities")[1]
    assert town["data_date"] is None and town["data_year"] is None
    assert town["areas"][0]["facts"] == [{"label": "Square miles", "value": "2.3"}]


ORGANISATIONS = ["Sample Oil Co Inc", "EXAMPLE SERVICE STATION", "Sample Union Free School District",
                 "Village of Sample", "Example Realty LLC", "Sample Gardens Apartments", "St. Sample's Church",
                 "Temple Beth Sample", "Example Country Club", "Sample Mobil"]
NOT_SENT = ["Pat Example", "EXAMPLE, PAT", "Example Residence", "The Example Family", "Estate of Pat Example",
            "Pat Example Trust", "Mr. Pat Example", "Pat Example c/o Sample Management", "Pat Church", "Sam Temple",
            "Example House", "Example Farm", "1 Example Ave", "Pat & Sam Example", "Example Home"]


@pytest.mark.parametrize("name", ORGANISATIONS)
def test_an_organisations_fuel_site_is_named(name):
    assert maplayers.organisation(name)


@pytest.mark.parametrize("name", NOT_SENT)
def test_in_doubt_a_fuel_sites_name_is_left_out(name):
    assert not maplayers.organisation(name)


def test_a_private_fuel_site_is_its_street_city_and_number_alone(cad):
    rows = [({"FACILITY_NAME": "Pat Example Residence", "STREET": "2 Example Ave", "CITY": "Sample",
              "PBSNUMBER": "3-000000", "PHONE": "555-0199", "OWNER": "Pat Example"}, POINT),
            ({"FACILITY_NAME": "Sample Oil Co Inc", "STREET": "4 Example Ave c/o Pat Example", "CITY": "Sample",
              "PBSNUMBER": "3-000001"}, {"type": "Point", "coordinates": [LON, LAT + 0.001]})]
    cad.gis = county(petroleum=rows)
    body = one(cad, "petroleum")[1]
    conforms(body, "GET", ONE)
    got = {p["facts"][0]["value"]: p for p in body["points"]}
    assert got["3-000000"]["name"] is None and got["3-000000"]["address"] == "2 Example Ave"
    assert got["3-000000"]["phone"] is None
    assert got["3-000001"]["name"] == "Sample Oil Co Inc" and got["3-000001"]["address"] == "4 Example Ave"
    assert "Pat" not in json.dumps(body)


def test_no_county_data_is_an_empty_list_and_still_loading_is_not_none(cad):
    cad.gis = None
    assert read(cad, LIST)[1] == {"layers": []} and one(cad, "nursing_homes")[0] == 404
    cad.gis = county(nursing_homes=[(nursing(), POINT)])
    cad.gis.cache_loaded = False
    for status, _, headers in (read(cad, LIST), one(cad, "nursing_homes")):
        assert status == 503 and headers["Retry-After"] == "30"
