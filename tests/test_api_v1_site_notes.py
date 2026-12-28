"""Address notes from the app (the site information routes; sizeup/cad/siteinfo.py, premise.py): the website's own
notes, read, added, changed and expired. Everything is invented."""
from __future__ import annotations

import json
import uuid

from sizeup.api.v1.principal import Principal
from sizeup.cad.api import CadApi
from sizeup.cloud.access import Identity
from sizeup.cad import siteinfo
from tests.test_api_v1_reads import LON
from tests.test_api_v1_site import AT, allow, cad, get_site, req, v1  # noqa: F401 - fixtures
from tests.test_preplan import DLAT, fake_gis, lat_of, lot, make_cad, square
from tests.test_preplan import LON as GIS_LON
from tests.test_address_history import fake_geocode
from tests.test_roles import CASEY, JORDAN, VAL, call
from tests.test_settings import post


def add(v1, who="jordan", key=None, at=AT, **body):
    key = key or str(uuid.uuid4())
    return req(v1, "PUT", f"/api/v1/me/site-notes/{key}", who, {"category": "hazard", "text": "Propane in the shed",
                                                               "site": at, **body}, template="/api/v1/me/site-notes/{key}")


def change(v1, nid, who="jordan", **body):
    return req(v1, "PUT", f"/api/v1/me/site/notes/{nid}", who, body, template="/api/v1/me/site/notes/{id}")


def remove(v1, nid, version, who="jordan"):
    return req(v1, "DELETE", f"/api/v1/me/site/notes/{nid}", who, query=f"version={version}",
               template="/api/v1/me/site/notes/{id}")


def added(v1, who="jordan", **body) -> dict:
    status, got = add(v1, who, **body)
    assert status == 200, got
    return got["note"]


def notes(v1, who="val", at=AT) -> list[dict]:
    status, got = get_site(v1, who, at)
    assert status == 200 and not got["failed"], got
    return got["notes"]


def website(cad, path, body, who=JORDAN):
    return call(CadApi(cad), f"/api/cad/premise{path}", body, who)


def listing(cad, who=VAL) -> list[dict]:
    status, raw, *_ = CadApi(cad).get("/api/cad/premise", "", Identity(email=who))
    assert status == 200
    return json.loads(raw)["notes"]


def on_call(cad, iid) -> list[str]:
    return [n["text"] for n in next(i for i in cad.state()["incidents"] if i["id"] == iid).get("premise") or []]


def open_call(cad, address, lat, lon):
    return cad.create({"type": "STRU", "address": address, "lat": lat, "lon": lon, "operator": "Casey"})["id"]


def test_a_note_added_in_the_app_is_the_websites_and_on_the_open_call_at_once(v1, cad):
    iid = cad.store.one("SELECT MIN(id) AS id FROM incidents")["id"]
    assert on_call(cad, iid) == []                                        # (the state is built and kept)
    n = added(v1, priority=1)
    assert (n["category"], n["category_label"], n["priority"], n["version"], n["can_change"]) == (
        "hazard", "Hazard", 1, 1, True)
    assert "expires_at" not in n and n["review_due"] is False
    assert on_call(cad, iid) == ["Propane in the shed"]
    (web,) = listing(cad)
    assert (web["text"], web["category"], web["version"], web["author_name"]) == ("Propane in the shed", "hazard", 1, "Jordan")
    assert web["label"]                                                    # never a row with no address at all
    assert [(x["id"], x["can_change"]) for x in notes(v1)] == [(n["id"], False)]
    assert cad.store.q("SELECT summary FROM user_activity ORDER BY id")[-1]["summary"] == (
        f"Added address note {n['id']} (hazard) in the app")
    assert len(cad.store.q("SELECT 1 FROM settings_audit WHERE section = 'premise'")) == 1


def test_a_retry_never_adds_twice_and_is_answered_after_it_is_gone(v1, cad):
    key = str(uuid.uuid4())
    first, again = added(v1, key=key), added(v1, key=key, text="Something else")
    assert first == again and len(listing(cad)) == 1
    assert len(cad.store.q("SELECT 1 FROM user_activity WHERE summary LIKE 'Added address note%'")) == 1
    assert remove(v1, first["id"], 1)[1]["result"] == "removed"
    assert add(v1, key=key)[1]["result"] == "removed" and listing(cad) == []
    added(v1, "casey", key=key)                                            # the key is each person's own
    assert len(listing(cad)) == 1


def test_a_website_edit_is_a_conflict_for_the_app_and_the_other_way_round(v1, cad):
    nid = added(v1)["id"]
    assert website(cad, f"/{nid}", {"text": "Propane moved to the yard"})[0] == 200
    for status, got in (change(v1, nid, version=1, text="Old view"), remove(v1, nid, 1)):
        assert (status, got["error"]["code"], got["error"]["version"]) == (409, "version_conflict", 2), got
    assert change(v1, nid, version=1, text="Propane moved to the yard")[0] == 200          # already so
    status, got = change(v1, nid, version=2, text="Propane gone", priority=1)
    assert status == 200 and got["note"]["version"] == 3, got
    assert listing(cad)[0]["version"] == 3
    status, out = website(cad, f"/{nid}", {"text": "Stale page", "version": 2})             # a page that names its version
    assert status == 400 and "look again" in out["error"], out
    assert listing(cad)[0]["text"] == "Propane gone"
    assert website(cad, f"/{nid}", {"action": "expire"}, CASEY)[0] == 200 and listing(cad) == []
    assert change(v1, nid, version=4, text="x")[0] == 404 and remove(v1, nid, 4)[0] == 404   # not the app's removal
    assert website(cad, f"/{nid}", {"action": "restore"})[0] == 200
    assert notes(v1)[0]["version"] == 5


def test_removing_is_the_websites_expire_and_again_is_fine(v1, cad):
    nid = added(v1)["id"]
    assert remove(v1, nid, 1)[0] == 200 and remove(v1, nid, 1)[1]["result"] == "removed"
    assert notes(v1) == [] and cad.store.one("SELECT active FROM premise_notes")["active"] == 0
    assert website(cad, f"/{nid}", {"action": "restore"})[0] == 200 and len(notes(v1)) == 1


def test_who_may_add_change_and_remove(v1, cad):
    assert add(v1, "val")[0] == 403
    theirs = added(v1, "jordan")["id"]
    allow(cad, VAL)
    mine = added(v1, "val")["id"]
    assert {n["id"]: n["can_change"] for n in notes(v1)} == {theirs: False, mine: True}
    status, got = change(v1, theirs, "val", version=1, text="Mine now")
    assert (status, got["error"]["code"]) == (403, "forbidden")
    assert remove(v1, theirs, 1, "val")[0] == 403
    assert change(v1, mine, "val", version=1, text="Dog in the yard", category="animals")[0] == 200
    assert change(v1, mine, "jordan", version=2, priority=1)[0] == 200                     # a dispatcher with it: anyone's
    status, out = website(cad, "", {"where": "102 Example Ave", "text": "From the website"}, CASEY)
    assert status == 200, out
    assert change(v1, out["note"]["id"], "val", version=1, text="x")[0] == 403             # added on the website
    allow(cad, VAL, False)
    assert change(v1, mine, "val", version=3, priority=2)[0] == 403
    assert v1.reads.site().offer(Principal("d", VAL))["note_kinds"] == []


def test_a_category_a_person_may_not_see_is_not_there_at_all(v1, cad):
    hidden = added(v1, category="medical", text="Oxygen in use")["id"]
    post(cad, "premise_visibility", action="set", key="medical", value="admin")
    for who in ("val", "jordan"):
        status, got = get_site(v1, who)
        assert got["notes"] == [] and "Oxygen" not in json.dumps(got)
        assert "medical" not in [k["kind"] for k in got["kinds"]["notes"]]
    status, got = add(v1, category="medical")
    assert status == 400 and "medical" not in got["error"]["message"], got
    status, got = add(v1, category="nonsense")
    assert "medical" not in got["error"]["message"]
    assert change(v1, hidden, version=1, text="x")[0] == 404 and remove(v1, hidden, 1)[0] == 404
    seen = added(v1)["id"]
    assert change(v1, seen, version=1, category="medical")[0] == 400
    offer = v1.reads.site().offer
    assert "medical" not in [k["kind"] for k in offer(Principal("d", JORDAN))["note_kinds"]]
    assert "medical" in [k["kind"] for k in offer(Principal("d", CASEY))["note_kinds"]]
    assert [n["category"] for n in notes(v1, "casey")] == ["hazard", "medical"]


def test_a_note_past_its_end_is_gone_and_one_due_says_so(v1, cad):
    nid = added(v1)["id"]
    assert website(cad, f"/{nid}", {"review_at": "2000-01-01", "expires_at": "2999-01-01"})[0] == 200
    (n,) = notes(v1)
    assert n["review_due"] is True and n["expires_at"] > 0
    assert website(cad, f"/{nid}", {"expires_at": "2000-01-02"})[0] == 200
    assert notes(v1) == [] and change(v1, nid, version=3, text="x")[0] == 404


def test_a_single_number_and_a_range_address(v1, cad):
    ranged = lot(108, square(lat_of(108), GIS_LON, DLAT / 2 - 0.000001, 0.0002))
    ranged["properties"]["PARCEL_ADDR"] = "108-112 EXAMPLE AVE"
    cad.gis = fake_gis(numbers=(100, 108), parcels=(100,), more_lots=(ranged,))
    calls = {n: open_call(cad, f"{n} Example Ave", lat_of(n), GIS_LON) for n in (100, 110)}
    one = added(v1, at={"lat": lat_of(100), "lon": GIS_LON}, text="Single")
    two = added(v1, at={"lat": lat_of(108), "lon": GIS_LON}, text="Range")
    keys = {str(r["id"]): r["bldg_key"] for r in cad.store.q("SELECT id, bldg_key FROM premise_notes")}
    assert keys[one["id"]].startswith("100|") and keys[two["id"]].startswith("108-112|"), keys
    assert on_call(cad, calls[100]) == ["Single"] and on_call(cad, calls[110]) == ["Range"]
    assert [(n["text"], n["nearby"]) for n in notes(v1, at={"lat": lat_of(100), "lon": GIS_LON})] == [("Single", False)]
    assert {n["label"].split()[0] for n in listing(cad)} == {"100", "108-112"}


def test_a_stale_choice_bad_bodies_and_the_limits(v1, cad, monkeypatch):
    status, got = add(v1, at={**AT, "choice": "b0000000000000000"})
    assert (status, got["error"]["code"]) == (409, "building_changed")
    for body in ({"priority": 0}, {"priority": "1"}, {"text": " "}, {"text": "x" * 501}, {"review_at": "2030-01-01"},
                 {"_author": "casey@example.org"}):
        assert add(v1, **body)[0] == 400, body
    monkeypatch.setattr(siteinfo, "NOTES_A_BUILDING", 1)
    added(v1)
    status, got = add(v1)
    assert (status, got["error"]["code"]) == (409, "site_full")
    monkeypatch.setattr(siteinfo, "NOTES_A_DAY", 1)
    status, got = add(v1)
    assert (status, got["error"]["code"]) == (429, "daily_limit")


def test_a_database_from_before_gets_the_columns_and_keeps_its_notes(tmp_path):
    c = make_cad(tmp_path, geocoder=fake_geocode)
    c.premise.create({"where": "100 Example Ave", "text": "Old note"})
    with c.store.lock:
        c.store.db.execute("DROP INDEX premise_key")
        for col in ("version", "app_author", "client_key"):
            c.store.db.execute(f"ALTER TABLE premise_notes DROP COLUMN {col}")
    c.shutdown()
    for _ in range(2):                                                     # once, and again with nothing to do
        c = make_cad(tmp_path, geocoder=fake_geocode)
        (n,) = c.premise.listing({})["notes"]
        assert (n["text"], n["version"]) == ("Old note", 1)
        c.shutdown()
