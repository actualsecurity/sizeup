"""/api/v1 and profiles (#1273, docs/mobile-api.md section 10.5): my profile, the company as my only write, titles
beside people, the chauffeur counts, and nothing of any of it with `profiles` off. Every name and company is invented."""
from __future__ import annotations

import json

import pytest

from sizeup.api.v1 import changelog
from sizeup.api.v1.switches import Switches
from sizeup.cad import mapview
from sizeup.cad import settings as settings_module
from tests.test_api_v1_responders import JORDAN, VAL, Api, answer, fits
from tests.test_incoming import JORDAN as JORDAN_EMAIL
from tests.test_incoming import Hub as Pages
from tests.test_settings import post

HOUSES = [{"id": "example-1", "name": "Example Firehouse 1", "ll": [20.0, 10.0]}]
ADMIN, INACTIVE = {"Authorization": "Bearer t-admin"}, {"Authorization": "Bearer t-inactive"}
MINE = "/api/v1/me/profile"


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(mapview, "load_firehouses", lambda *a: HOUSES)
    a = Api(tmp_path)
    flags = {"responders": True, "profiles": True, "auth": True}
    a.v1.switches = Switches(lambda: True, lambda: flags)
    a.flags, a.cad.profiles = flags, True
    a.hub.r.people.cad = a.cad
    post(a.cad, "profiles", action="add", list="companies", name="Example Engine Co.", firehouse="example-1")
    post(a.cad, "profiles", action="add", list="companies", name="Example Ladder Co.")
    a.company = a.cad.settings.profile_lists()["companies"][0]["id"]
    return a


def assign(api, who, **titles):
    post(api.cad, "profiles", action="assign", id=int(api.hub.id[who]), **titles)


def row(api, who):
    return api.cad.store.one("SELECT company, rank, quals, app_role, role FROM operators WHERE id = ?", (api.hub.id[who],))


def test_my_profile_and_the_companies(api):
    assign(api, "val", company=api.company, rank="captain", quals=["ecc"], app_role="officer")
    status, got, extra = api.call("GET", MINE)
    assert status == 200 and extra["ETag"] == f'"{got["rev"]}"'
    fits("MyProfile", got)
    assert got["person"]["company"] == {"id": api.company, "name": "Example Engine Co."}
    assert got["person"]["rank"]["short"] == "CPT" and [q["short"] for q in got["person"]["quals"]] == ["ECC"]
    assert "app_role" not in got["person"] and "email" not in got["person"]
    assert [c["home"] and c["home"]["id"] for c in got["companies"]] == ["example-1", None]
    assert api.call("GET", MINE, headers={"If-None-Match": extra["ETag"]})[0] == 304


def test_i_set_my_company_and_nothing_else(api):
    before = row(api, "jordan")
    status, got, _ = api.call("PUT", MINE, body={"company": api.company, "rank": "chief", "app_role": "officer",
                                                  "quals": ["ecc"], "id": str(api.hub.id["jordan"])})
    assert status == 200 and got["person"]["company"]["id"] == api.company
    assert row(api, "val") == {"company": api.company, "rank": "", "quals": "", "app_role": "firefighter", "role": "viewer"}
    assert row(api, "jordan") == before
    assert api.cad.settings.audit_log("users")[0]["key"] == "Val"
    n = len(api.cad.settings.audit_log("users"))
    assert api.call("PUT", MINE, body={"company": api.company})[0] == 200                      # the same again
    assert len(api.cad.settings.audit_log("users")) == n
    assert "company" not in api.call("PUT", MINE, body={"company": None})[1]["person"]
    assert row(api, "val")["company"] == ""


def test_a_body_that_is_not_the_schemas_and_a_company_that_is_not_listed(api):
    api.call("PUT", MINE, body={"company": api.company})
    for body in ({}, {"company": 3}, {"company": "x" * 41}, [], b"not json", None):
        status, got, _ = api.call("PUT", MINE, body=body)
        assert status == 400 and got["error"]["code"] == "bad_request", body
    status, got, _ = api.call("PUT", MINE, body={"company": "nowhere"})
    assert status == 422 and got["error"]["code"] == "unknown_company"
    assert row(api, "val")["company"] == api.company


def test_a_deactivated_account_and_one_not_on_the_list(api):
    with api.cad.store.tx() as db:
        db.execute("UPDATE operators SET active = 0 WHERE id = ?", (api.hub.id["val"],))
    for who in (VAL, INACTIVE):
        assert api.call("GET", MINE, who)[0] == 403
    for method, body in (("GET", None), ("PUT", {"company": api.company})):
        status, got, _ = api.call(method, MINE, VAL, body)
        assert status == 403 and got["error"]["code"] == "user_inactive"


def test_the_app_role_is_said_to_the_person_alone(api):
    assign(api, "val", app_role="chauffeur")
    mine = api.call("GET", "/api/v1/me")[1]
    assert (mine["app_role"], mine["app_role_name"]) == ("chauffeur", "Chauffeur")
    assert api.call("GET", "/api/v1/me", JORDAN)[1]["app_role"] == "firefighter"
    fits("Me", api.call("GET", "/api/v1/me")[1])
    iid = api.hub.call()
    api.call("PUT", f"/api/v1/me/incidents/{iid}/response", body=answer())
    for who in (JORDAN, ADMIN):
        for path in (f"/api/v1/incidents/{iid}/responders", "/api/v1/duty", MINE):
            assert "app_role" not in json.dumps(api.call("GET", path, who)[1])


def test_titles_beside_people_and_the_chauffeurs_coming(api):
    assign(api, "val", company=api.company, quals=["ecc", "lcc"])
    assign(api, "jordan", rank="lieutenant", quals=["ecc"])
    iid = api.hub.call()
    api.call("PUT", f"/api/v1/me/incidents/{iid}/response", body=answer())
    api.call("PUT", f"/api/v1/me/incidents/{iid}/response", JORDAN, answer(to="scene"))
    api.call("PUT", "/api/v1/me/duty", JORDAN, {"on": True, "seq": 1, "age_s": 0})
    got = api.call("GET", f"/api/v1/incidents/{iid}/responders")[1]
    fits("ResponseList", got)
    assert got["mine"]["person"]["company"]["name"] == "Example Engine Co."
    assert [(q["short"], q["coming"], q["to_station"]) for q in got["qual_counts"]] == [("ECC", 2, 1), ("LCC", 1, 1)]
    duty = api.call("GET", "/api/v1/duty")[1]
    fits("DutyRoster", duty)
    assert duty["items"][0]["person"]["rank"]["short"] == "LT"
    api.call("PUT", f"/api/v1/me/incidents/{iid}/response", body=answer(2, status="not_coming", to=None))
    got = api.call("GET", f"/api/v1/incidents/{iid}/responders")[1]
    assert [(q["coming"], q["to_station"]) for q in got["qual_counts"]] == [(1, 0), (0, 0)]


def test_nobody_qualified_no_counts(api):
    iid = api.hub.call()
    api.call("PUT", f"/api/v1/me/incidents/{iid}/response", body=answer())
    got = api.call("GET", f"/api/v1/incidents/{iid}/responders")[1]
    assert "qual_counts" not in got and set(got["mine"]["person"]) == {"id", "name", "callsign"}


def test_off_there_is_nothing_of_it(api):
    assign(api, "val", company=api.company, rank="captain", quals=["ecc"])
    iid = api.hub.call()
    api.call("PUT", f"/api/v1/me/incidents/{iid}/response", body=answer())
    api.flags["profiles"] = False
    api.cad.profiles = False
    for method, body in (("GET", None), ("PUT", {"company": None})):
        assert api.call(method, MINE, body=body)[0] == 404
    assert "app_role" not in api.call("GET", "/api/v1/me")[1]
    got = api.call("GET", f"/api/v1/incidents/{iid}/responders")[1]
    assert "qual_counts" not in got and set(got["mine"]["person"]) == {"id", "name", "callsign"}
    assert row(api, "val")["company"] == api.company


def test_who_sent_an_incoming_page_has_their_titles(tmp_path):
    hub = Pages(tmp_path)
    hub.allow("Jordan")
    hub.cad.profiles = True
    post(hub.cad, "profiles", action="assign", id=hub.ids["Jordan"], rank="captain")
    hub.press()

    def sender():
        status, got = hub.req("GET", "/api/v1/incoming-page", JORDAN_EMAIL)
        assert status == 200
        return next(s for p in got["items"] for s in p["sources"] if s["kind"] == "button")["by"]

    assert sender()["rank"]["short"] == "CPT"
    hub.cad.profiles = False
    assert set(sender()) == {"id", "name", "callsign"}


def test_the_audit_names_me_as_the_website_does(api):
    api.call("PUT", MINE, body={"company": api.company})
    got = api.cad.store.one("SELECT key, operator FROM settings_audit WHERE section = 'users' ORDER BY id DESC LIMIT 1")
    email = api.cad.store.one("SELECT email FROM operators WHERE id = ?", (api.hub.id["val"],))["email"]
    assert got["operator"] == api.cad.settings.recorded(got["key"], email) and email in got["operator"]


def test_so_many_changes_a_day_and_no_more(api, monkeypatch):
    monkeypatch.setattr(settings_module, "COMPANY_CHANGES_A_DAY", 2)
    other = api.cad.settings.profile_lists()["companies"][1]["id"]
    put = lambda company, who=VAL: api.call("PUT", MINE, who, {"company": company})
    assert put(api.company)[0] == put(other)[0] == 200
    status, got, extra = put(api.company)
    assert status == 429 and got["error"]["code"] == "rate_limited" and 0 < int(extra["Retry-After"]) <= 86400
    assert row(api, "val")["company"] == other
    assert put(other)[0] == 200                          # nothing changes: nothing to stop
    assert put(api.company, JORDAN)[0] == 200            # each person their own
    with api.cad.store.tx() as db:
        db.execute("UPDATE settings_audit SET at = at - 86401")
    assert put(api.company)[0] == 200


def test_deactivated_between_the_check_and_the_write(api, monkeypatch):
    real = api.cad.settings.set_my_company

    def off_first(email, body):
        with api.cad.store.tx() as db:
            db.execute("UPDATE operators SET active = 0 WHERE id = ?", (api.hub.id["val"],))
        return real(email, body)

    monkeypatch.setattr(api.cad.settings, "set_my_company", off_first)
    status, got, _ = api.call("PUT", MINE, body={"company": api.company})
    assert status == 403 and got["error"]["code"] == "user_inactive" and row(api, "val")["company"] == ""


def test_the_follower_reads_the_people_once_and_hears_a_renamed_qualification(api, monkeypatch):
    assign(api, "val", quals=["ecc"])
    assign(api, "jordan", quals=["lcc"])                 # (held, and not coming: in the counts only)
    for n in (1, 2):
        iid = api.hub.call(n)
        api.call("PUT", f"/api/v1/me/incidents/{iid}/response", body=answer())
    follow = changelog.RespondersFollow(api.v1.reads, lambda f: True)
    asked, real = [], api.hub.r.people.active
    monkeypatch.setattr(api.hub.r.people, "active", lambda: asked.append(1) or real())
    before = follow({})
    assert len(before) == 2 and len(asked) == 1
    post(api.cad, "profiles", action="edit", list="quals", id="lcc", short="LAD")
    after = follow(before)
    assert after.keys() == before.keys() and all(after[i] != before[i] for i in before)
