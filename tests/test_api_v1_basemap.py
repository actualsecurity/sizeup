"""/api/v1/map/base (#1709, sizeup/api/v1/basemap.py): what there is, and the file in pieces. Everything is invented."""
from __future__ import annotations

import gzip
import hashlib

import pytest
import yaml
from jsonschema import Draft202012Validator

from sizeup import basemap as bm
from sizeup.api.v1.basemap import IN_ALL, PER_DEVICE, MapFiles
from tests import openapi_spec as oas
from tests.test_api_v1_reads import cad, conforms, get, hdr, v1_for  # noqa: F401 (cad: the fixture)
from tests.test_basemap import BOX

INFO, FILE = "/api/v1/map/base", "/api/v1/map/base/{version}"


@pytest.fixture
def base_map(tmp_path):
    path = tmp_path / "base.pmtiles"
    tiles = [(i, gzip.compress(bytes(f"tile {i} " * 50, "ascii") + hashlib.sha256(bytes(str(i), "ascii")).digest() * 30,
                               mtime=0)) for i in bm.box_tiles(BOX)]
    bm.write_pmtiles(path, tiles, {"version": str(bm.FORMAT), "source_date": "2030-01-05", "built": 1}, BOX)
    return bm.BaseMap(path, BOX)


@pytest.fixture
def api(cad, base_map):  # noqa: F811
    v1 = v1_for(cad, map_base=True)
    v1.map_files = MapFiles(base_map)
    return v1


def fetch(api, version, who="val", **h):
    status, body, _, headers = api.respond("GET", FILE.replace("{version}", version), "", {**(hdr(who) if who else {}), **h})
    if isinstance(body, bytes):
        return status, body, headers
    try:
        assert len(body) == sum(map(len, pieces := list(body)))
        return status, b"".join(pieces), headers
    finally:
        body.close()


def test_what_there_is(api, base_map):
    status, body, headers = get(api, INFO)
    data = base_map.path.read_bytes()
    assert status == 200 and body == {
        "version": hashlib.sha256(data).hexdigest()[:16], "date": "2030-01-05", "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(), "credit": "© OpenMapTiles © OpenStreetMap contributors",
        "min_zoom": 0, "max_zoom": 14}
    conforms(body, "GET", INFO)
    assert headers["Cache-Control"] == "private, no-cache"
    assert get(api, INFO, **{"If-None-Match": headers["ETag"]})[0] == 304


def test_the_file_whole_and_taken_up_again(api, base_map):
    data, version = base_map.path.read_bytes(), base_map.info()["version"]
    status, body, headers = fetch(api, version)
    assert status == 200 and body == data
    assert headers["ETag"] == f'"{version}"' and headers["Accept-Ranges"] == "bytes"
    assert headers["Cache-Control"] == "private, max-age=31536000, immutable"
    status, rest, headers = fetch(api, version, Range="bytes=100-", **{"If-Range": f'"{version}"'})
    assert status == 206 and rest == data[100:] and headers["Content-Range"] == f"bytes 100-{len(data) - 1}/{len(data)}"
    assert fetch(api, version, Range="bytes=5-9", **{"If-Range": '"old"'})[:2] == (200, data)
    status, _, headers = fetch(api, version, Range=f"bytes={len(data)}-")
    assert status == 416 and headers["Cache-Control"] == "no-store"
    assert fetch(api, version, **{"If-None-Match": f'"{version}"'})[0] == 304


def test_who_and_what_is_not_there(api, cad, base_map):  # noqa: F811
    version = base_map.info()["version"]
    assert fetch(api, version, who=None)[0] == 401 and get(api, INFO, who=None)[0] == 401
    assert fetch(api, "0" * 16)[0] == 404
    off = v1_for(cad)
    off.map_files = MapFiles(base_map)
    assert get(off, INFO)[0] == 404 and fetch(off, version)[0] == 404
    base_map.path.unlink()
    assert get(api, INFO)[0] == 404 and fetch(api, version)[0] == 404
    none = v1_for(cad, map_base=True)                        # a hub with no such thing
    assert get(none, INFO)[0] == 404 and fetch(none, version)[0] == 404


def test_a_few_downloads_at_once_and_each_gives_its_slot_back(api, base_map):
    path = FILE.replace("{version}", base_map.info()["version"])
    held = [api.respond("GET", path, "", hdr("val"))[1] for _ in range(PER_DEVICE)]
    assert api.respond("GET", path, "", hdr("val"))[0] == 503 and PER_DEVICE < IN_ALL
    for body in held:
        body.close()
        body.close()                                          # twice gives back once
    assert fetch(api, base_map.info()["version"])[0] == 200 and api.map_files._sending == {}


def test_a_rebuild_during_a_download_does_not_change_it(api, base_map):
    data = base_map.path.read_bytes()
    body = api.respond("GET", FILE.replace("{version}", base_map.info()["version"]), "", hdr("val"))[1]
    new = base_map.path.with_suffix(".new")
    new.write_bytes(b"another file")
    new.replace(base_map.path)
    assert b"".join(body) == data
    body.close()


def test_the_spec(base_map):
    doc = oas.spec()
    for path in (INFO, FILE):
        assert set(doc["paths"][path]) == {"get"} and "security" not in doc["paths"][path]["get"]
    f = oas.SPEC_DIR / "examples/BaseMap.yaml"
    schema = oas.response_schema(doc, "GET", INFO, 200)
    assert not list(Draft202012Validator(schema).iter_errors(yaml.safe_load(f.read_text())))


def test_the_hub_is_wired_up(tmp_path):
    from tests.test_cloud import HubRun, call, hub_cfg
    cfg = hub_cfg(tmp_path, mobile_enabled=True, mobile_features=("auth", "map_base"), mobile_map_box=BOX)
    hub = HubRun(cfg)
    try:
        assert hub.app.base_map.enabled and hub.app.base_map.box == BOX
        assert hub.app.datasources.get("base_map") is not None and hub.app.cad.base_map is hub.app.base_map
        hub.app.datasources.stop()                               # (nothing is fetched by a test)
        assert call(hub.url + INFO, token=None)[0] == 401
    finally:
        hub.close()
