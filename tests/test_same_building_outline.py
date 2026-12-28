"""What is in a building's outline shows for every address in it (sizeup/cad/atbuilding.py): pre-plan points, site
documents and address notes, on a call, a look-up, a typed address and the app's site. Everything is invented: Example
Ave runs north along LON with its house numbers 10 m apart; one long building holds 100 to 108 (a row of shops is the
same thing), another 110."""

from urllib.parse import urlencode

import pytest

from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.switches import Switches
from sizeup.cad.api import CadApi
from sizeup.docstore import FsDocStore
from sizeup.geo.gazetteer import Gazetteer
from sizeup.gis import DEFAULT_LAYERS, Gis
from tests.test_api_v1_places import with_places
from tests.test_api_v1_reads import LAT, LON, TICK, conforms, get, resolver, seed
from tests.test_api_v1_site import add_doc, add_point, allow, get_site
from tests.test_api_v1_size_up import put
from tests.test_preplan_docs import get as web_get, pdf, png
from tests.test_roles import CASEY, JORDAN, VAL, call as web_call

SHOWN = ("100", "102", "104", "108", "102-104")


def lat_of(n):
    return LAT + n * 0.00009


def outline(fid, south, north, half_lon=0.00006):
    s, n = lat_of(south), lat_of(north)
    return {"type": "Feature", "id": fid, "properties": {}, "geometry": {"type": "Polygon", "coordinates": [[
        [LON - half_lon, s], [LON + half_lon, s], [LON + half_lon, n], [LON - half_lon, n], [LON - half_lon, s]]]}}


def key(c, number):
    return c.premise._key_text(f"{number} Example Ave, Port Chester").bldg_key


def file_under(c, table, iid, number):
    """As found in real data: a row in the outline, filed under one of its addresses."""
    column = "label" if table == "premise_notes" else "addr_label"
    c.store.db.execute(f"UPDATE {table} SET bldg_key = ?, {column} = ? WHERE id = ?",
                       (key(c, number), f"{number} Example Ave", iid))
    for s in (c.premise, c.preplan):
        s._bump()


def point(c, number, at=None, kind="fdc", **more):
    at = at if at is not None else int(number)
    out = c.preplan.create({"kind": kind, "lat": lat_of(at), "lon": LON, "label": f"{kind} of {number}", "operator": "Casey",
                            **more})
    pid = out["point"]["id"]
    file_under(c, "preplan_points", pid, number)
    return pid


def note(c, number, text=None, category="hazard", priority=1):
    out = c.premise.create({"where": f"{number} Example Ave", "text": text or f"Hazard of {number}", "category": category,
                            "priority": priority, "operator": "Casey"})
    nid = out["note"]["id"]
    c.store.db.execute("UPDATE premise_notes SET lat = ?, lon = ? WHERE id = ?", (lat_of(int(number)), LON, nid))
    file_under(c, "premise_notes", nid, number)
    return nid


def document(c, number, admin_only=False):
    at = {"lat": lat_of(int(number)), "lon": LON}
    status, out = add_doc(c.v1, who="casey", data=pdf(extra=number.encode()), kind="floor_plan", title=f"Plan of {number}",
                          site=at, admin_only=admin_only, **at)
    assert status == 200, out
    file_under(c, "preplan_docs", int(out["document"]["id"]), number)


@pytest.fixture
def cad(tmp_path):
    c, _ = seed(tmp_path, calls=1)
    with_places(c, tmp_path / "gaz.sqlite")
    c.footprints.gaz = Gazetteer(tmp_path / "gaz.sqlite")
    g = Gis(layers=tuple(l for l in DEFAULT_LAYERS if l.key in ("buildings", "parcels")), load=False)
    g.cache_loaded = True
    c.gis = g
    put(g, "buildings", [outline(1, 99.6, 108.4), outline(2, 109.6, 114.4)])
    put(g, "parcels", [])
    c.preplan_docs.store = FsDocStore(tmp_path / "docs")
    c.site_info = True
    allow(c, CASEY)
    allow(c, JORDAN)
    c.v1 = V1(switches=Switches(lambda: True, lambda: {"reads": True, "lookup": True, "documents": True, "site_info": True}),
              resolver=resolver, cad=c, limits=Limits(clock=lambda: float(next(TICK))))
    return c


@pytest.fixture
def filled(cad):
    point(cad, "100")
    note(cad, "104")
    document(cad, "106")
    point(cad, "110", kind="knox_box")                 # the neighbour's own
    note(cad, "110")
    return cad


def call(c, number, at=None, **more):
    at = at if at is not None else int(number.split("-")[0])
    iid = c.create({"type": "STRU", "address": f"{number} Example Ave", "lat": lat_of(at), "lon": LON,
                    "operator": "Casey", **more})["id"]
    c.addrs.catch_up()
    return iid


def place_id(c, number, at=None):
    at = at if at is not None else int(number.split("-")[0])
    return c.lookup.place_id({"kind": "address", "label": f"{number} Example Ave", "detail": "", "town": "Port Chester",
                              "lat": lat_of(at), "lon": LON, "approximate": False})


def api(c, path, query="", who="val", template=None):
    code, body, _ = get(c.v1, path, query, who=who)
    assert code == 200, body
    conforms(body, "GET", template or path)
    return body


def everywhere(c, number, who="val", at=None):
    """{where it is read: (point labels -> at_address, note texts -> at_address, document titles -> at_address)}."""
    may = {"val": "viewer", "jordan": "dispatcher", "casey": "admin"}[who]
    iid = call(c, number, at)
    here = f"{number} Example Ave, Port Chester"
    card = next(i for i in c.state()["incidents"] if i["id"] == iid)
    detail = api(c, f"/api/v1/incidents/{iid}", who=who, template="/api/v1/incidents/{id}")
    size = api(c, f"/api/v1/incidents/{iid}/size-up", who=who, template="/api/v1/incidents/{id}/size-up")
    looked = api(c, "/api/v1/places/size-up", urlencode({"id": place_id(c, number, at)}), who)
    site = get_site(c.v1, who, {"lat": lat_of(104), "lon": LON})[1]           # (by a spot in the middle of the building)

    def of(rows, name):
        return None if rows is None else {r[name]: r.get("at_address") for r in rows}
    got = {
        "website ?incident": (of(c.preplan.get({"incident": [str(iid)]}, may)["points"], "label"),
                              of(c.premise.for_incident(c.store.incident(iid), may), "text"),
                              of(c.preplan_docs.get({"incident": [str(iid)]}, may)["docs"], "title")),
        "website ?where": (of(c.preplan.get({"where": [here]}, may)["points"], "label"),
                           of(c.premise.listing({"where": [here]}, may)["notes"], "text"),
                           of(c.preplan_docs.get({"where": [here]}, may)["docs"], "title")),
        "call": (of(detail["preplan"], "label"), of(detail["premise"], "text"), of(size["documents"], "title")),
        "look-up": (of(looked["preplan"], "label"), of(looked["premise"], "text"), of(looked["documents"], "title")),
    }
    if may == "viewer":                       # the state push: what everyone may see
        got["card"] = (of(card["preplan"], "label"), of(card["premise"], "text"), None)
    return got, site


@pytest.mark.parametrize("number", SHOWN)
def test_every_address_in_the_outline_is_given_all_of_it_and_never_the_neighbours(filled, number):
    got, site = everywhere(filled, number)
    mine = {int(n) for n in (number.split("-") if "-" in number else [number])}
    if "-" in number:
        mine = set(range(min(mine), max(mine) + 1, 2))

    def label(n):
        return None if n in mine else f"{n} Example Ave"
    for where, (points, notes, docs) in got.items():
        assert points == {"fdc of 100": label(100)}, where
        assert notes == {"Hazard of 104": label(104)}, where
        if docs is not None:
            assert docs == {"Plan of 106": label(106)}, where
    assert {p["label"] for p in site["points"]} == {"fdc of 100"}
    assert {d["title"] for d in site["documents"]} == {"Plan of 106"}
    assert {n["text"] for n in site["notes"]} == {"Hazard of 104"}


def test_the_neighbouring_outline_has_only_its_own(filled):
    got, _ = everywhere(filled, "110")
    for where, (points, notes, docs) in got.items():
        assert points == {"knox_box of 110": None} and notes == {"Hazard of 110": None} and not docs, where


def test_the_fdc_of_a_call(cad):
    point(cad, "100")
    iid = call(cad, "108")
    got = api(cad, f"/api/v1/incidents/{iid}", template="/api/v1/incidents/{id}")["preplan"]
    assert [(p["kind"], p["at_address"], p["nearby"]) for p in got] == [("fdc", "100 Example Ave", True)]


def test_a_photo_under_one_address_shows_at_another(cad):
    at = {"lat": lat_of(100), "lon": LON}
    status, out = add_doc(cad.v1, who="casey", data=png(), kind="photo", title="Rear door", site=at, **at)
    assert status == 200, out
    file_under(cad, "preplan_docs", int(out["document"]["id"]), "100")
    got, site = everywhere(cad, "108")
    for where, (_points, _notes, docs) in got.items():
        if docs is not None:
            assert docs == {"Rear door": "100 Example Ave"}, where
    assert [(d["kind"], d["at_address"], d["nearby"]) for d in site["documents"]] == [("photo", "100 Example Ave", True)]


def test_the_apps_site_labels_the_other_address_too(cad):
    note(cad, "100")
    point(cad, "100")
    body = get_site(cad.v1, "val", {"lat": lat_of(104), "lon": LON})[1]
    assert [(x["at_address"], x["nearby"]) for x in body["notes"] + body["points"]] == [("100 Example Ave", True)] * 2


def test_a_notice_under_one_address_shows_at_another_when_our_building_lists_both(cad):
    """Notices are matched by address (notices.py), not by the county's outline."""
    cad.own_buildings.act("edit", {"ref": "buildings/1", "addresses": [
        "100 Example Ave, Port Chester", "108 Example Ave, Port Chester"]})
    cad.create({"type": "NOTIF", "address": "100 Example Ave", "lat": lat_of(100), "lon": LON,
                "remarks": "Fire alarm offline until further notice", "operator": "Casey"})
    iid = call(cad, "108")
    assert len(api(cad, f"/api/v1/incidents/{iid}", template="/api/v1/incidents/{id}")["place_notices"]) == 1
    looked = api(cad, "/api/v1/places/size-up", urlencode({"id": place_id(cad, "108")}))
    assert len(looked["place_notices"]) == 1


def test_a_row_of_shops_reads_as_the_other_shops_and_this_one_comes_first(cad):
    note(cad, "100", "Cylinders at the welder's", priority=1)
    note(cad, "104", "Dog in this one", priority=3)
    point(cad, "100", kind="fdc", priority=1)
    point(cad, "104", kind="gas_shutoff", priority=3)
    iid = call(cad, "104")
    body = api(cad, f"/api/v1/incidents/{iid}", template="/api/v1/incidents/{id}")
    assert [(n["text"], n.get("at_address"), n["priority"]) for n in body["premise"]] == [
        ("Dog in this one", None, 3), ("Cylinders at the welder's", "100 Example Ave", 2)]
    assert [(p["kind"], p.get("at_address"), p["priority"]) for p in body["preplan"]] == [
        ("gas_shutoff", None, 3), ("fdc", "100 Example Ave", 2)]
    assert body["premise"][1]["label"] == "100 Example Ave" and body["premise"][1]["nearby"] is True


def test_restricted_notes_and_admin_only_documents_stay_so_under_another_address(cad):
    from tests.test_settings import post
    post(cad, "premise_visibility", action="set", key="medical", value="admin")
    note(cad, "100", "Invented medical note", category="medical")
    document(cad, "102", admin_only=True)
    for who, sees in (("val", False), ("jordan", False), ("casey", True)):
        got, site = everywhere(cad, "108", who)
        for where, (_points, notes, docs) in got.items():
            assert bool(notes) is sees, (who, where)
            if docs is not None:
                assert bool(docs) is sees, (who, where)
        assert bool(site["documents"]) is sees


def test_one_of_our_buildings_listing_both_addresses_makes_them_one(cad):
    point(cad, "100")
    note(cad, "100")
    cad.own_buildings.act("edit", {"ref": "buildings/1", "addresses": [
        "100 Example Ave, Port Chester", "108 Example Ave, Port Chester"], "unlink": ["104 Example Ave, Port Chester"]})
    got, _ = everywhere(cad, "108")
    for where, (points, notes, _docs) in got.items():
        assert points == {"fdc of 100": None} and notes == {"Hazard of 100": None}, where
    got, _ = everywhere(cad, "104")           # an address it does not list: still another's
    for where, (points, notes, _docs) in got.items():
        assert points == {"fdc of 100": "100 Example Ave"} and notes == {"Hazard of 100": "100 Example Ave"}, where


def test_an_outline_split_and_merged_in_the_editor_stays_so(cad):
    point(cad, "100")
    note(cad, "108")
    south, north = outline(0, 99.6, 104.4)["geometry"], outline(0, 104.6, 108.4)["geometry"]
    out = cad.own_buildings.act("split", {"source": {"ref": "buildings/1"}, "parts": [
        {"geometry": south, "addresses": ["102 Example Ave, Port Chester"]},
        {"geometry": north, "addresses": ["106 Example Ave, Port Chester"]}],
        "unlink": [f"{n} Example Ave, Port Chester" for n in (100, 104, 108)]})
    got, _ = everywhere(cad, "102")
    for where, (points, notes, _docs) in got.items():
        # (a point standing in one of ours is that building's, as before: sizeup/cad/ownbuildings.py standing())
        assert points == {"fdc of 100": None} and not notes, where
    got, _ = everywhere(cad, "106")
    for where, (points, notes, _docs) in got.items():
        assert not points and notes == {"Hazard of 108": "108 Example Ave"}, where
    cad.own_buildings.act("merge", {"sources": [{"id": b["id"], "version": b["version"]} for b in out["buildings"]
                                                 if b["state"] == "live"]})
    got, _ = everywhere(cad, "104")
    for where, (points, notes, _docs) in got.items():
        assert set(points) == {"fdc of 100"} and set(notes) == {"Hazard of 108"}, where


def test_the_address_alone_finds_the_outline_when_the_point_is_not_in_it(cad):
    point(cad, "100")
    got, _ = everywhere(cad, "104", at=98)          # a pin just off the building
    for where, (points, _notes, _docs) in got.items():
        assert points == {"fdc of 100": "100 Example Ave"}, where


def test_with_no_outlines_loaded_it_is_by_key_as_before(cad):
    point(cad, "100")
    note(cad, "100")
    cad.gis.status["buildings"]["at"] = None
    iid = call(cad, "108")
    assert cad.preplan.for_incident(cad.store.incident(iid)) == []
    assert cad.premise.for_incident(cad.store.incident(iid)) == []
    assert [p["label"] for p in cad.preplan.for_incident(cad.store.incident(call(cad, "100")))] == ["fdc of 100"]


def test_outlines_loaded_later_and_new_points_are_seen_at_once(cad):
    cad.gis.status["buildings"]["at"] = None
    point(cad, "100")
    iid = call(cad, "108")
    assert cad.preplan.for_incident(cad.store.incident(iid)) == []
    cad.gis.status["buildings"]["at"] = 1.8e9
    assert [p["label"] for p in cad.preplan.for_incident(cad.store.incident(iid))] == ["fdc of 100"]
    point(cad, "102", kind="knox_box")
    assert len(cad.preplan.for_incident(cad.store.incident(iid))) == 2


def test_a_row_of_attached_houses_labels_the_neighbours_after_its_own_and_never_critical(cad):
    for n in ("100", "102", "104"):
        note(cad, n, priority=1 if n != "102" else 3)
        point(cad, n)
    looked = api(cad, "/api/v1/places/size-up", urlencode({"id": place_id(cad, "102")}))
    called = api(cad, f"/api/v1/incidents/{call(cad, '102')}", template="/api/v1/incidents/{id}")
    for body in (looked, called):
        for rows in (body["premise"], body["preplan"]):
            assert "at_address" not in rows[0]
            assert sorted(r["at_address"] for r in rows[1:]) == ["100 Example Ave", "104 Example Ave"]
            assert all(r["priority"] == 2 and r["nearby"] for r in rows[1:])
    assert looked["premise"][0]["priority"] == 3                    # its own, as recorded
    site = get_site(cad.v1, "val", {"lat": lat_of(108), "lon": LON})[1]
    assert {n["priority"] for n in site["notes"]} == {1, 3}         # where it is edited: the recorded one


@pytest.mark.parametrize("number", ["100", "150", "100 1/2"])
def test_the_map_point_alone_never_attaches_another_buildings(filled, number):
    body = api(filled, "/api/v1/places/size-up", urlencode({"id": place_id(filled, number, 114)}))
    iid = call(filled, number, 114)
    inc = filled.store.incident(iid)
    for notes, points in ((body["premise"], body["preplan"]),
                          (filled.premise.for_incident(inc), filled.preplan.for_incident(inc))):
        assert "Hazard of 110" not in [n["text"] for n in notes]
        assert "knox_box of 110" not in [p["label"] for p in points]


def test_a_range_over_two_buildings_adds_nothing(filled):
    inc = filled.store.incident(call(filled, "108-110", 108))
    assert "fdc of 100" not in [p["label"] for p in filled.preplan.for_incident(inc)]
    assert "Hazard of 104" not in [n["text"] for n in filled.premise.for_incident(inc)]


def test_two_of_our_buildings_listing_one_address_join_nothing(cad):
    point(cad, "100")
    for ref in ("buildings/1", "buildings/2"):
        cad.own_buildings.act("edit", {"ref": ref, "addresses": ["104 Example Ave, Port Chester"],
                                       "unlink": ["100 Example Ave, Port Chester"]})
    note(cad, "100")
    from sizeup.cad import atbuilding
    assert atbuilding.outlines(cad, key(cad, "104"), lat_of(104), LON) == {}
    assert cad.premise.for_incident(cad.store.incident(call(cad, "104"))) == []


@pytest.mark.parametrize("broken", ["outlines", "_grid"])
def test_a_fault_in_the_outlines_never_costs_the_addresss_own(cad, monkeypatch, broken):
    from sizeup.cad import atbuilding
    point(cad, "100")
    note(cad, "100")
    said = []
    monkeypatch.setattr(cad, "log", said.append)
    monkeypatch.setattr(atbuilding, broken, lambda *a: 1 / 0)
    cad.premise._bump()
    cad.preplan._bump()
    inc = cad.store.incident(call(cad, "100"))
    for _ in range(2):
        assert [p["label"] for p in cad.preplan.for_incident(inc)] == ["fdc of 100"]
        assert [n["text"] for n in cad.premise.for_incident(inc)] == ["Hazard of 100"]
    assert [s for s in said if "outlines" in s] == ["CAD outlines: Error: ZeroDivisionError"]


def test_the_pre_alert_page_is_told_and_shows_the_other_address(cad):
    from pathlib import Path
    from sizeup import context_bundle
    note(cad, "100")
    got = context_bundle._notes(cad, {"bldg_key": key(cad, "104")}, lat_of(104), LON, "viewer", "104 Example Ave")
    assert [n["at_address"] for n in got["items"]] == ["100 Example Ave"]
    page = (Path(context_bundle.__file__).parent / "web" / "static" / "prealert-info.js").read_text()
    assert "At ${n.at_address}" in page and "At ${x.at_address}" in page


def test_a_call_with_no_building_key_keeps_a_note_beside_it_as_before(cad):
    note(cad, "100")
    point(cad, "100")
    inc = {"id": 0, "type": "", "bldg_key": "", "lat": lat_of(101), "lon": LON}
    for row in cad.premise.for_incident(inc) + cad.preplan.for_incident(inc):
        assert row["nearby"] and "at_address" not in row and row["priority"] == (1 if "text" in row else 2)


def test_the_etag_of_an_addresss_points_moves_when_the_gazetteer_loads(cad, tmp_path):
    query = urlencode({"where": "104 Example Ave, Port Chester"})
    gaz, cad.footprints.gaz = cad.footprints.gaz, None
    before = cad.preplan.etag(query, "viewer")
    cad.footprints.gaz = gaz
    assert cad.preplan.etag(query, "viewer") != before


def test_a_call_not_yet_keyed_is_not_read_by_its_map_point(filled):
    iid = filled.create({"type": "STRU", "address": "150 Example Ave", "lat": lat_of(114), "lon": LON,
                         "operator": "Casey"})["id"]
    filled.store.db.execute("UPDATE incidents SET bldg_key = '' WHERE id = ?", (iid,))
    filled.store.db.execute("INSERT OR IGNORE INTO addr_queue (id) VALUES (?)", (iid,))
    inc = filled.store.incident(iid)
    assert "Hazard of 110" not in [n["text"] for n in filled.premise.for_incident(inc)]
    assert "knox_box of 110" not in [p["label"] for p in filled.preplan.for_incident(inc)]


def test_a_pre_alerts_unkeyed_numbered_place_is_not_read_by_its_point(filled):
    from sizeup import context_bundle
    got = context_bundle._notes(filled, {}, lat_of(114), LON, "viewer", "150 Example Ave")
    assert "Hazard of 110" not in [n["text"] for n in got["items"]]


def test_our_buildings_list_counts_when_the_address_point_is_in_no_outline(cad):
    point(cad, "102")
    put(cad.gis, "buildings", [outline(1, 99.6, 106.4), outline(2, 109.6, 114.4)])    # 108's point: in no outline
    cad.own_buildings.act("edit", {"ref": "buildings/1", "addresses": ["108 Example Ave, Port Chester",
                                                                       "102 Example Ave, Port Chester"]})
    assert [p["label"] for p in cad.preplan.for_incident(cad.store.incident(call(cad, "108")))] == ["fdc of 102"]


# -- on the website: once, and each on its own record (#1448) -------------------------------------------------------------

def website(c, number, who=JORDAN):
    """Site information's three reads of an address: {kind: {id: at_address}}; a row listed twice fails."""
    out = {}
    for path, name in (("/api/cad/premise", "notes"), ("/api/cad/preplan", "points"), ("/api/cad/preplan/docs", "docs")):
        code, body = web_get(CadApi(c), path, f"where={number}+Example+Ave", who)[:2]
        assert code == 200, body
        ids = [r["id"] for r in body[name]]
        assert len(ids) == len(set(ids)), (number, name)
        out[name] = {r["id"]: r.get("at_address") for r in body[name]}
    return out


def test_an_item_found_both_ways_is_listed_once_as_the_addresss_own(cad):
    pid, nid = point(cad, "104"), note(cad, "104")
    document(cad, "104")
    mine = website(cad, "104")                   # (by its address, and by standing in the outline)
    assert mine["points"] == {pid: None} and mine["notes"] == {nid: None} and list(mine["docs"].values()) == [None]
    there = website(cad, "100")
    assert there["points"] == {pid: "104 Example Ave"} and there["notes"] == {nid: "104 Example Ave"}


def test_changing_an_item_of_another_address_changes_its_own_record_only(cad):
    pid, nid = point(cad, "100"), note(cad, "100")
    document(cad, "100")
    did = next(iter(website(cad, "104")["docs"]))
    keys = lambda: [cad.store.one(f"SELECT bldg_key FROM {t} WHERE id = ?", (i,))["bldg_key"]
                    for t, i in (("premise_notes", nid), ("preplan_points", pid), ("preplan_docs", did))]
    before = keys()
    api = CadApi(cad)
    for path, body in ((f"/api/cad/premise/{nid}", {"text": "Changed", "category": "hazard", "priority": 2}),
                       (f"/api/cad/preplan/{pid}", {"label": "Changed"}),
                       (f"/api/cad/preplan/docs/{did}", {"title": "Changed"})):
        code, out = web_call(api, path, body | {"operator": "JD"}, JORDAN)
        assert code == 200, (path, out)
    assert keys() == before and website(cad, "100")["notes"] == {nid: None}
    for path, action in ((f"/api/cad/premise/{nid}", "expire"), (f"/api/cad/preplan/{pid}", "delete"),
                         (f"/api/cad/preplan/docs/{did}", "delete")):
        code, out = web_call(api, path, {"action": action, "operator": "JD"}, JORDAN)
        assert code == 200, (path, out)
    for number in ("100", "104"):
        assert website(cad, number) == {"notes": {}, "points": {}, "docs": {}}, number


def test_another_address_shows_nobody_what_its_own_would_not(cad):
    document(cad, "100", admin_only=True)
    did = next(iter(website(cad, "104", CASEY)["docs"]))
    for who in (VAL, JORDAN):
        for number in ("100", "104"):
            assert website(cad, number, who)["docs"] == {}, number
        for part in ("", "/file", "/thumb"):
            assert web_get(CadApi(cad), f"/api/cad/preplan/docs/{did}{part}", "", who)[0] == 404, part
    assert website(cad, "104", CASEY)["docs"] == {did: "100 Example Ave"}
