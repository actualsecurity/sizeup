"""What the department adds to a building shows on a call and in the app's look-up alike (#1478): its own name, floors,
notes and height in the size-up's `building`, and the notices up there in a look-up. Everything is invented: Example Ave
runs north along LON, its house numbers 10 m apart (test_api_v1_reads.seed), a county footprint at 100 to 110."""

from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.switches import Switches
from sizeup.docstore import FsDocStore
from sizeup.gis import DEFAULT_LAYERS, Gis
from tests.test_api_v1_places import with_places
from tests.test_api_v1_reads import LAT, LON, TICK, conforms, get, resolver, seed
from tests.test_api_v1_site import add_doc, add_point, allow
from tests.test_api_v1_size_up import put, square
from tests.test_preplan_docs import pdf, png
from tests.test_roles import JORDAN

CALL, PLACE = "/api/v1/incidents/{id}/size-up", "/api/v1/places/size-up"
OURS = ("name", "floors", "notes")


def lat_of(n):
    return LAT + n * 0.00009


def county(n):
    return square(lat_of(n), LON, 4, fid=n, ACTUAL_HEIGHT=31, PHOTO_DATE=1364774400000)


@pytest.fixture
def cad(tmp_path):
    c, _ = seed(tmp_path, calls=1)
    with_places(c, tmp_path / "gaz.sqlite")
    g = Gis(layers=tuple(l for l in DEFAULT_LAYERS if l.key in ("buildings", "parcels")), load=False)
    g.cache_loaded = True
    c.gis = g
    put(g, "buildings", [county(n) for n in (100, 102, 104, 106, 108, 110)])
    put(g, "parcels", [])
    c.preplan_docs.store = FsDocStore(tmp_path / "docs")
    c.site_info = True
    allow(c, JORDAN)
    c.v1 = V1(switches=Switches(lambda: True, lambda: {"reads": True, "lookup": True, "documents": True, "site_info": True}),
              resolver=resolver, cad=c, limits=Limits(clock=lambda: float(next(TICK))))
    return c


def act(c, op, **body):
    return c.own_buildings.act(op, body)["buildings"][-1]


def ours(c, n=104, **fields):
    return act(c, "edit", ref=f"buildings/{n}", **{"name": "Example Hall", "floors": 3, "notes": "Invented note\nRoof door",
                                                   "addresses": [f"{n} Example Ave, Port Chester"], **fields})


def call(c, number, north=None, **more):
    """A call at `number` Example Ave (its point: north's footprint)."""
    n = north if north is not None else int(str(number).split("-")[0])
    iid = c.create({"type": "STRU", "address": f"{number} Example Ave", "lat": lat_of(n), "lon": LON, "operator": "Casey", **more})["id"]
    c.addrs.catch_up()
    return iid


def on_call(c, iid):
    code, body, _ = get(c.v1, CALL.replace("{id}", str(iid)))
    assert code == 200, body
    conforms(body, "GET", CALL)
    return body


def place_id(c, number, north=None):
    n = north if north is not None else int(str(number).split("-")[0])
    return c.lookup.place_id({"kind": "address", "label": f"{number} Example Ave", "detail": "", "town": "Port Chester",
                              "lat": lat_of(n), "lon": LON, "approximate": False})


def looked(c, number, north=None, **h):
    code, body, _ = get(c.v1, PLACE, urlencode({"id": place_id(c, number, north)}), **h)
    assert code == 200, body
    conforms(body, "GET", PLACE)
    return body


NOTICE = {"incident_id": 77, "title": "Alarm offline, no end time given", "until_at": None, "open_ended": True}
SENT = [{**NOTICE, "incident_id": "77"}]


def stand_in(c, monkeypatch, at_place):
    """cad.notices.at_place(row) (#1466): the notices up at the row's building, as a call there has them."""
    if getattr(c, "notices", None) is None:
        monkeypatch.setattr(c, "notices", SimpleNamespace(), raising=False)
    monkeypatch.setattr(c.notices, "at_place", at_place, raising=False)


def at_104(row):
    return [dict(NOTICE)] if row["bldg_key"].startswith("104|") else []


def both(c, number, north=None):
    return [on_call(c, call(c, number, north))["building"], looked(c, number, north)["building"]]


def test_each_field_is_on_a_call_and_on_a_place_with_our_height_first(cad):
    assert not set(OURS) & set(both(cad, 104)[0])
    ours(cad, height_ft=44)
    for b in both(cad, 104):
        assert [b[k] for k in OURS] == ["Example Hall", 3, "Invented note\nRoof door"]
        assert b["height_ft"] == 44 and b["at_point"] is True and b["height_as_of"] == "2026-01-01"


def test_the_countys_height_stands_when_we_set_none_and_empty_fields_are_left_out(cad):
    ours(cad, floors=None, notes="")
    for b in both(cad, 104):
        assert b["name"] == "Example Hall" and "floors" not in b and "notes" not in b
        assert (b["height_ft"], b["height_as_of"]) == (31, "2013-04-01")


def test_a_neighbour_is_never_given_ours(cad):
    ours(cad, height_ft=44)
    for n in (102, 106):
        for b in both(cad, n):
            assert not set(OURS) & set(b) and b["height_ft"] == 31
    # between the footprints: the nearest one is ours, and it is still not said to be this place
    for b in both(cad, 105):
        assert not set(OURS) & set(b) and b["at_point"] is False


def test_by_its_address_ours_is_found_with_the_point_outside_it_and_never_with_a_neighbours_facts(cad):
    ours(cad)
    for b in both(cad, 104, north=105):           # between footprints, nearest: ours own, or the other one
        assert b["name"] == "Example Hall" and b["at_point"] is False
    for b in both(cad, 104, north=106):           # the point lands in the neighbour
        assert b["name"] == "Example Hall" and b["at_point"] is False and b["height_ft"] is None


def test_the_point_finds_ours_when_the_address_is_one_it_does_not_list(cad):
    ours(cad)
    for b in both(cad, "900", north=104):
        assert b["name"] == "Example Hall" and b["at_point"] is True


def test_a_range_and_a_single_number_of_it_are_one_building(cad):
    ours(cad, addresses=["104-108 Example Ave, Port Chester"])
    for number in ("104", "106", "104-108"):
        for b in both(cad, number, north=104):
            assert b["name"] == "Example Hall", number


def test_an_address_two_of_ours_list_is_the_one_the_point_is_in_or_neither(cad):
    ours(cad, 104, name="Front", addresses=["104 Example Ave, Port Chester"])
    ours(cad, 106, name="Rear", addresses=["104 Example Ave, Port Chester"])
    assert [b["name"] for b in both(cad, 104, north=106)] == ["Rear", "Rear"]
    assert all("name" not in b for b in both(cad, 104, north=105))


@pytest.mark.parametrize("how", ["retired", "released"])
def test_a_retired_or_undone_one_says_nothing(cad, how):
    out = cad.own_buildings.act("edit", {"ref": "buildings/104", "name": "Example Hall"})
    assert looked(cad, 104)["building"]["name"] == "Example Hall"
    if how == "retired":
        b = out["buildings"][0]
        act(cad, "retire", id=b["id"], version=b["version"])
    else:
        cad.own_buildings.act("undo", {"change": out["change"]})
    for b in both(cad, 104):
        assert b is None or "name" not in b


def test_a_merged_one_speaks_for_both_and_its_parts_no_longer(cad):
    a, b = ours(cad, 104, name="Old A"), ours(cad, 106, name="Old B")
    act(cad, "merge", sources=[{"id": x["id"], "version": x["version"]} for x in (a, b)], name="Joined Hall")
    for n in (104, 106):
        assert [x["name"] for x in both(cad, n)] == ["Joined Hall", "Joined Hall"]


def test_a_provisional_one_with_no_outline_is_found_by_its_address(cad):
    act(cad, "add", lat=lat_of(140), lon=LON, name="New Build", floors=5, height_ft=60,
        addresses=["140 Example Ave, Port Chester"])
    for b in both(cad, 140):                      # the county has nothing here
        assert (b["name"], b["floors"], b["height_ft"], b["at_point"], b["year_built"], b["use_code"]) == \
            ("New Build", 5, 60, False, None, "")
    assert looked(cad, 142)["building"] is None


@pytest.mark.parametrize("gone", ["not loaded", "no such layer"])
def test_ours_is_there_without_the_countys_layer(cad, gone):
    ours(cad, height_ft=44)
    if gone == "not loaded":
        cad.gis.status["buildings"]["at"] = None
    else:
        cad.gis.layers.pop("buildings")
    iid = call(cad, 104)
    for body in (on_call(cad, iid), looked(cad, 104)):
        assert body["building"]["name"] == "Example Hall" and body["building"]["height_ft"] == 44
        assert "building" not in body["failed"]


def test_a_call_not_yet_keyed_has_ours_and_nothing_is_written(cad):
    ours(cad)
    iid = cad.create({"type": "STRU", "address": "104 Example Ave", "lat": lat_of(105), "lon": LON, "operator": "Casey"})["id"]
    cad.store.db.execute("UPDATE incidents SET bldg_key = '' WHERE id = ?", (iid,))
    cad.store.db.execute("INSERT OR IGNORE INTO addr_queue (id) VALUES (?)", (iid,))
    assert on_call(cad, iid)["building"]["name"] == "Example Hall"
    assert cad.store.one("SELECT bldg_key FROM incidents WHERE id = ?", (iid,))["bldg_key"] == ""


def test_an_edit_is_seen_at_once_and_moves_the_rev(cad):
    b = ours(cad)
    iid = call(cad, 104)
    before = [on_call(cad, iid), looked(cad, 104)]
    act(cad, "edit", id=b["id"], version=b["version"], notes="Changed")
    after = [on_call(cad, iid), looked(cad, 104)]
    for was, now in zip(before, after):
        assert now["building"]["notes"] == "Changed" and now["rev"] != was["rev"]


def test_one_of_every_kind_is_found_by_a_call_and_by_a_look_up_by_range_and_by_number(cad, monkeypatch):
    ours(cad, height_ft=44, addresses=["104-106 Example Ave, Port Chester"])
    cad.premise.create({"where": "104 Example Ave", "text": "Invented hazard", "category": "hazard", "operator": "Casey"})
    at = {"lat": lat_of(104), "lon": LON}
    assert add_point(cad.v1, label="Rear stairs", site=at, **at)[0] == 200
    for data, kind, title in ((pdf(), "floor_plan", "Invented plan"), (png(), "photo", "Rear door")):
        status, out = add_doc(cad.v1, data=data, kind=kind, title=title, site=at, **at)
        assert status == 200, out
    real = hasattr(getattr(cad, "notices", None), "at_place")
    if real:
        cad.create({"type": "NOTIF", "address": "104 Example Ave", "lat": lat_of(104), "lon": LON,
                    "remarks": "Fire alarm offline until further notice", "operator": "Casey"})
        cad.addrs.catch_up()
    else:
        stand_in(cad, monkeypatch, lambda row: [dict(NOTICE)] if row["bldg_key"].startswith(("104|", "104-106|")) else [])

    def found(body, premise, preplan):
        assert [n["text"] for n in premise] == ["Invented hazard"]
        assert [p["label"] for p in preplan] == ["Rear stairs"]
        assert sorted(d["title"] for d in body["documents"]) == ["Invented plan", "Rear door"]
        assert sorted(d["content_type"] for d in body["documents"]) == ["application/pdf", "image/png"]
        b = body["building"]
        assert (b["name"], b["floors"], b["height_ft"], b["notes"]) == ("Example Hall", 3, 44, "Invented note\nRoof door")

    for number in ("104", "104-106"):
        iid = call(cad, number, north=104)
        code, detail, _ = get(cad.v1, f"/api/v1/incidents/{iid}")
        assert code == 200
        size, place = on_call(cad, iid), looked(cad, number, north=104)
        found(size, detail["premise"], detail["preplan"])
        found(place, place["premise"], place["preplan"])
        if real:
            assert detail["place_notices"] == place["place_notices"] and place["place_notices"]
        else:
            assert place["place_notices"] == SENT


def test_a_places_notices_are_those_at_its_building_and_a_hub_with_none_sends_none(cad, monkeypatch):
    if not hasattr(getattr(cad, "notices", None), "at_place"):
        assert "place_notices" not in looked(cad, 104) and "notices" not in looked(cad, 104)["failed"]
    stand_in(cad, monkeypatch, at_104)
    body = looked(cad, 104)
    assert body["place_notices"] == SENT and body["failed"] == []
    other = looked(cad, 106)
    assert "place_notices" not in other and "notices" not in other["failed"]
    assert body["rev"] != other["rev"]


def test_with_no_key_read_the_notices_of_a_place_are_not_known(cad, monkeypatch):
    stand_in(cad, monkeypatch, at_104)
    monkeypatch.setattr(cad.addrs, "key_of", lambda *a, **k: 1 / 0)
    body = looked(cad, 104)
    assert "notices" in body["failed"] and "place_notices" not in body
