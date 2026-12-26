"""#1181, the third round. Rule D, above the others when they pull apart: a hazard hidden from a call is worse than one
shown at two, so whatever is shown at a call without our buildings stays shown unless an admin knowingly moved it.
Invented addresses and names."""
from __future__ import annotations

import uuid

import pytest

from sizeup.cad import addrkey, buildings, ownbuildings
from sizeup.cad.store import CadError
from tests.test_api_v1_site import add_doc, add_point, get_site, v1  # noqa: F401 - fixtures
from tests.test_own_buildings import act, big, cad, labels, live, spot, target, town  # noqa: F401
from tests.test_own_buildings_review import Gaz, bldg, county, key, linked, point, refresh, row, settle, shared_lot_town
from tests.test_preplan import DLAT, LON, fake_gis, lat_of, lot, square


def at(c, n, **inc):
    """The labels a call at N Example Ave shows."""
    got = c.preplan.for_incident({"bldg_key": key(n), "lat": lat_of(n), "lon": LON, **inc}, "admin")
    return sorted(p["label"] for p in got)


def keyed(c, n):
    """... by the address alone (the pin far away)."""
    return at(c, n, lat=None, lon=None)


# -- speed, and answers that don't lean on a rebuild ----------------------------------------------------------------------

def test_a_large_buildings_addresses_are_joined_once_a_snapshot(town, monkeypatch):
    act(town, "add", geometry=big(150, 0.0003), addresses=[f"{n} Example Ave" for n in range(100, 500, 2)])
    for n in range(200):
        town.preplan.create({"kind": "fdc", "lat": lat_of(150), "lon": LON, "where": f"{100 + 2 * n} Example Ave"})
    calls, real = [], addrkey.same_building
    monkeypatch.setattr(addrkey, "same_building", lambda a, b: calls.append(1) or real(a, b))
    town.preplan._bump()
    assert len(at(town, 100)) == 200
    assert len(calls) < 5000, len(calls)


def test_a_change_is_answered_from_what_was_committed_when_the_rebuild_fails(town, monkeypatch):
    first = act(town, "add", geometry=big(120), name="A", operator="a")
    monkeypatch.setattr(ownbuildings, "feature", lambda *a: 1 / 0)
    k = str(uuid.uuid4())
    out = act(town, "add", geometry=big(130), name="B", operator="a", key=k)
    assert [b["name"] for b in out["buildings"]] == ["B"]
    again = act(town, "add", geometry=big(130), name="B", operator="a", key=k)
    assert again["repeat"] and [b["name"] for b in again["buildings"]] == ["B"]
    edited = act(town, "edit", **target(first), name="A2")["buildings"][0]
    assert (edited["name"], edited["version"]) == ("A2", 2)


@pytest.mark.parametrize("bad", ['{', '[{}]', '[1]', '{"a": 1}', 'null'])
def test_one_bad_record_of_a_change_blocks_no_other_undo(town, bad):
    one = act(town, "add", geometry=big(120), name="A")
    two = act(town, "add", geometry=big(130), name="B")
    with town.store.tx() as db:
        db.execute("UPDATE own_building_changes SET buildings = ? WHERE id = ?", (bad, two["change"]))
    assert [c["id"] for c in town.own_buildings.history({})["changes"]] in ([one["change"]], [two["change"], one["change"]])
    assert act(town, "undo", change=one["change"])["ok"]
    with pytest.raises(CadError):
        act(town, "undo", change=two["change"])


# -- a retired building's site -------------------------------------------------------------------------------------------

def test_a_console_point_on_a_retired_site_is_not_the_neighbours(town):
    at_ = lat_of(100) + 0.000045                                  # 100's outline, widened: the site reaches past it
    gone = act(town, "edit", **county(100), geometry=big(100, 0.00006))
    out = act(town, "retire", **target(gone))
    spot_ = at_
    pid = town.preplan.create({"kind": "fdc", "label": "there", "lat": spot_, "lon": LON})["point"]["id"]
    assert row(town, pid)["bldg_key"] == key(100) and linked(town, pid) is None
    assert buildings.find(town, spot_, LON)["ref"] is None
    act(town, "undo", change=out["change"])
    assert linked(town, pid) == gone["buildings"][0]["ref"] and "there" in keyed(town, 100)


def test_a_point_on_a_retired_site_without_an_address_is_not_the_neighbours(town):
    made = act(town, "add", geometry=big(101, 0.00002), name="Shed")
    act(town, "retire", **target(made))
    pid = point(town, 101)
    assert row(town, pid)["bldg_key"] == ""


def test_a_retired_building_with_no_address_is_not_lit_as_the_neighbour(town):
    town.footprints.gaz = Gaz({104: lat_of(104)})
    made = act(town, "add", geometry=big(104), name="Gone")
    act(town, "edit", **target(made), unlink=["104 Example Ave"], addresses=[])
    act(town, "retire", id=made["buildings"][0]["id"], version=2)
    got = town.footprints.for_incident({"address": "104 Example Ave", "lat": lat_of(104), "lon": LON})
    assert got is None or not got["footprints"], got


def test_ours_is_called_by_its_own_address_while_its_points_keep_the_lots_key(town):
    act(town, "edit", **county(100), addresses=["104 Example Ave", "100 Example Ave"])
    found = buildings.find(town, lat_of(100), LON)
    assert found["label"].startswith("104 ") and found["bldg_key"] == key(100)


# -- A: keep ours ---------------------------------------------------------------------------------------------------------

def test_keeping_ours_never_hides_the_neighbours_the_county_fused(town):
    town.footprints.gaz = Gaz({n: lat_of(n) for n in (100, 101, 102)})
    b = act(town, "edit", **county(100), name="Ours")["buildings"][0]
    fused = square(lat_of(101), LON, DLAT * 1.5, 0.00004)
    refresh(town, [bldg(fused, fid=9)])
    asked = town.own_buildings.listing("decision")["buildings"][0]["decision"]
    assert [a.split(",")[0] for a in asked["disappear"]] == ["101 Example Ave", "102 Example Ave"]
    with pytest.raises(CadError, match="merge") as e:
        act(town, "decide", id=b["id"], version=1, take="ours")
    assert e.value.disappear == asked["disappear"]
    assert any(f["geometry"] == fused for f in town.gis.features("buildings"))
    act(town, "merge", sources=[{"id": b["id"], "version": 1}, {"ref": "buildings/9"}])     # the way out


# -- B, C, D: addresses ---------------------------------------------------------------------------------------------------

def test_a_retired_building_does_not_count_as_listing_an_address(town):
    town.preplan.create({"kind": "fdc", "label": "hazard", "lat": lat_of(100), "lon": LON})
    old = act(town, "edit", **county(100), name="Old")
    act(town, "retire", **target(old))
    act(town, "add", geometry=big(108), addresses=["100 Example Ave", "108 Example Ave"])
    assert "hazard" in keyed(town, 108)


def test_both_halves_of_a_split_see_what_stands_in_them(town):
    town.gis = fake_gis(numbers=(), parcels=False, more_buildings=[bldg(big(100, 0.0001), fid=1)],
                        more_lots=[lot(100, big(100, 0.0002, 0.0003))])
    south, north = square(lat_of(100) - 0.00005, LON), square(lat_of(100) + 0.00005, LON)
    act(town, "split", source={"ref": "buildings/1"},
        parts=[{"geometry": south, "addresses": ["100 Example Ave"]},
               {"geometry": north, "addresses": ["100 Example Ave", "104 Example Ave"]}])
    town.preplan.create({"kind": "fdc", "label": "new", "lat": lat_of(100) + 0.00005, "lon": LON})
    assert "new" in keyed(town, 100) and "new" in keyed(town, 104)


def test_a_split_takes_no_point_from_the_address_it_was_at(town):
    town.preplan.create({"kind": "fdc", "label": "north", "lat": lat_of(100) + 0.000005, "lon": LON})
    act(town, "split", source=county(100), parts=[
        {"geometry": square(lat_of(100) - 0.000015, LON, 0.000012, 0.00004), "addresses": ["100 Example Ave"]},
        {"geometry": square(lat_of(100) + 0.000015, LON, 0.000012, 0.00004), "addresses": []}])
    assert "north" in keyed(town, 100)


def test_a_new_point_on_a_shared_lot_is_still_at_the_lots_address():
    c = shared_lot_town()
    act(c, "edit", ref="buildings/2", name="Garage")
    point(c, 102, "new")
    assert "new" in keyed(c, 100) and "new" in keyed(c, 102)


# -- old 5: undo and theirs after a merge ---------------------------------------------------------------------------------

@pytest.mark.parametrize("how", ["undo", "theirs"])
def test_a_point_added_in_the_other_half_of_a_merge_goes_back_to_it(town, how):
    out = act(town, "merge", sources=[county(100), county(102)])
    b = live(out)[0]
    pid = town.preplan.create({"kind": "fdc", "label": "in102", "lat": lat_of(102), "lon": LON,
                               "where": "100 Example Ave"})["point"]["id"]
    if how == "undo":
        act(town, "undo", change=out["change"])
    else:
        refresh(town, [bldg(square(lat_of(100), LON), 55, fid=7100), bldg(square(lat_of(102), LON), 55, fid=7102)])
        act(town, "decide", id=b["id"], version=1, take="theirs")
    assert row(town, pid)["bldg_key"] == key(102) and "in102" in keyed(town, 102)


# -- the smaller ones -----------------------------------------------------------------------------------------------------

def test_a_re_used_county_number_near_by_is_not_ours(town):
    mine = town.gis.county("buildings")[0]["geometry"]
    act(town, "edit", **county(100), name="Ours")
    beside = square(lat_of(100) + 0.0003, LON)                     # 33 m north, under the old number
    refresh(town, [bldg(mine, fid=8100), bldg(beside, fid=7100)])
    pid = town.preplan.create({"kind": "fdc", "lat": lat_of(100) + 0.0003, "lon": LON})["point"]["id"]
    assert linked(town, pid) == "buildings/7100"


def test_a_pending_decision_does_not_change_which_building_a_spot_is(town):
    from sizeup.cad.preplan import footprint
    b = act(town, "edit", **county(100), name="Ours")["buildings"][0]
    refresh(town, [bldg(square(lat_of(100), LON, 0.000033, 0.00004), 55, fid=1),
                   bldg(square(lat_of(100), LON, 0.00006, 0.00007), 55, fid=2),
                   bldg(square(lat_of(102), LON), fid=7102)])
    assert footprint(town.gis, lat_of(100), LON)["ref"] == b["ref"]


# -- the app: an addition that waits on a phone with the building's choice ----------------------------------------------

def choice(v1, n=100):
    got = get_site(v1, "jordan", spot(n))[1]["building"]["choices"]
    return next(c["id"] for c in got if not c["spot"])


def send(v1, ch, n=100, label="late", key_=None, doc=False):
    site = {**spot(n), "choice": ch}
    got = add_doc(v1, key=key_, title=label, site=site) if doc else add_point(v1, key=key_, label=label, site=site, **spot(n))
    return got[0], got[1]["error"]["code"] if got[0] >= 400 else None


def app(cad):
    cad.addrs.cad.geocoder = ownbuildings_geocode
    cad.gis = fake_gis()


from tests.test_address_history import fake_geocode as ownbuildings_geocode  # noqa: E402


@pytest.mark.parametrize("doc", [False, True])
def test_a_waiting_addition_follows_an_edit_and_its_undo(v1, cad, doc):
    app(cad)
    before = choice(v1)
    out = act(cad, "edit", **county(100), geometry=big(100), name="Hall", addresses=["104 Example Ave"])
    assert send(v1, before, doc=doc)[0] == 200
    middle = choice(v1)
    out2 = act(cad, "edit", **target(out), addresses=["106 Example Ave", "104 Example Ave"])
    assert send(v1, middle, label="later", doc=doc)[0] == 200
    act(cad, "undo", change=out2["change"])
    act(cad, "undo", change=out["change"])
    assert send(v1, middle, label="last", doc=doc)[0] == 200
    assert labels(v1, spot(100))[1 if doc else 0] == ["last", "late", "later"]


def test_a_waiting_addition_goes_to_the_merged_building(v1, cad):
    app(cad)
    a, b = choice(v1, 100), choice(v1, 102)
    act(cad, "merge", sources=[county(100), county(102)])
    assert send(v1, a)[0] == 200 and send(v1, b, 102, "other")[0] == 200
    assert labels(v1, spot(100))[0] == ["late", "other"]


@pytest.mark.parametrize("doc", [False, True])
def test_a_waiting_addition_for_a_split_or_retired_building_is_refused(v1, cad, doc):
    app(cad)
    a, b = choice(v1, 100), choice(v1, 102)
    act(cad, "split", source=county(100), parts=[
        {"geometry": square(lat_of(100) - 0.000015, LON, 0.000012, 0.00004), "addresses": ["100 Example Ave"]},
        {"geometry": square(lat_of(100) + 0.000015, LON, 0.000012, 0.00004), "addresses": ["104 Example Ave"]}])
    assert send(v1, a, doc=doc) == (409, "building_changed")
    act(cad, "retire", **county(102))
    assert send(v1, b, 102, doc=doc) == (409, "building_changed")


def test_a_sent_upload_retried_after_a_retire_is_still_filed(v1, cad):
    app(cad)
    k, ch = str(uuid.uuid4()), choice(v1)
    assert send(v1, ch, key_=k, doc=True)[0] == 200
    act(cad, "retire", **county(100))
    assert send(v1, ch, key_=k, doc=True)[0] == 200
