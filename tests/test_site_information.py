"""Search's Site information tab (#1448): one page for a building, its parts read and added by the same people as before.
The server's answers for a viewer, a dispatcher, a viewer with "Add site information" (the app's permission: nothing on
the web) and an app admin, then the page in a real browser. Invented people, addresses and documents."""

import json

import pytest

from sizeup import docstore
from sizeup.cad.api import CadApi

from tests.test_buildings_editor import VIEWER, Site, browser, mid, open_page, shot  # noqa: F401
from tests.test_preplan_docs import get, png, who
from tests.test_roles import AMY, CASEY, JORDAN, VAL, call, people
from tests.test_preplan import LON, lat_of

ADDRESS = "100 Example Ave"
SITE_HOLDER = "sam@example.org"


def seed(cad, iid=None):
    """A note, a point, a restricted point, a document and an admin-only one at the address."""
    for category, text in (("hazard", "Holes in the rear floor"), ("other", "Ring the side bell")):
        cad.premise.create({"where": ADDRESS, "category": category, "text": text, "operator": "Lt. Example"})
    for kind, label in (("fdc", "Front left"), ("knox_box", "By the side door")):
        cad.preplan.create({"where": ADDRESS, "kind": kind, "label": label, "lat": lat_of(100), "lon": LON, "operator": "JD"})
    for title, admin_only in (("Floor one", False), ("Sealed sheet", True)):
        cad.preplan_docs.upload({"kind": "preplan", "title": title, "where": ADDRESS, "admin_only": admin_only, "_may": "admin",
                                 "operator": "JD"}, png())


@pytest.fixture
def parts(tmp_path):
    s = Site(tmp_path)
    s.cad.preplan_docs.store = docstore.FsDocStore(tmp_path / "docs")
    yield s
    s.ws.shutdown()


def test_each_part_is_read_and_added_by_the_same_people_as_before(parts):
    api = CadApi(parts.cad)
    ids = people(parts.cad)
    code, _ = call(api, "/api/cad/settings/users", {"action": "add", "name": "Sam", "email": SITE_HOLDER, "role": "viewer"}, CASEY)
    assert code == 200
    sam = next(o["id"] for o in parts.cad.settings.operators() if o["email"] == SITE_HOLDER)
    parts.cad.site_info = True
    assert call(api, "/api/cad/settings/users", {"action": "edit", "id": sam, "can_site": True}, CASEY)[0] == 200
    assert parts.cad.settings.may_add_site(SITE_HOLDER) and ids
    assert call(api, "/api/cad/settings/premise_visibility", {"action": "set", "key": "knox_box", "value": "dispatcher"}, CASEY)[0] == 200
    seed(parts.cad)

    def seen(email):
        q = f"where={ADDRESS.replace(' ', '+')}"
        notes = get(api, "/api/cad/premise", q, email)[1]["notes"]
        points = get(api, "/api/cad/preplan", q, email)[1]["points"]
        docs = get(api, "/api/cad/preplan/docs", q, email)[1]["docs"]
        everything = get(api, "/api/cad/preplan/docs", "all=1", email)[0], get(api, "/api/cad/preplan", "all=1", email)[0]
        return len(notes), sorted(p["kind"] for p in points), sorted(d["title"] for d in docs), everything

    for email in (VAL, SITE_HOLDER):
        assert seen(email) == (2, ["fdc"], ["Floor one"], (403, 403)), email
    assert seen(JORDAN) == (2, ["fdc", "knox_box"], ["Floor one"], (403, 403))
    assert seen(AMY) == (2, ["fdc", "knox_box"], ["Floor one", "Sealed sheet"], (200, 200))
    # adding, on the web: dispatchers and admins; "Add site information" is the app's alone
    adds = [("/api/cad/premise", {"where": ADDRESS, "category": "other", "text": "x"}),
            ("/api/cad/preplan", {"where": ADDRESS, "kind": "fdc", "lat": lat_of(100), "lon": LON})]
    for path, body in adds:
        for email in (VAL, SITE_HOLDER):
            assert call(api, path, body, email)[0] == 403, (path, email)
        for email in (JORDAN, AMY):
            assert call(api, path, body, email)[0] == 200, (path, email)
    for email, may in ((VAL, False), (SITE_HOLDER, False), (JORDAN, False), (AMY, True)):
        code, _ = call(api, "/api/cad/buildings/preview", {"op": "edit", "ref": "buildings/7100", "name": "Sample Hall"}, email)
        assert (code == 200) is may, (email, code)
    assert who(VAL)


@pytest.mark.parametrize("role", ["viewer", "dispatcher", "admin"])
def test_the_page_offers_only_what_the_person_may_add(browser, parts, role):
    seed(parts.cad)
    as_who = None if role == "admin" else VIEWER | {"role": role, "may": role}
    pg = open_page(browser, parts, who=as_who)
    pg.goto(parts.url + f"/cad#search?where={ADDRESS.replace(' ', '+')}&tab=site")
    pg.wait_for_selector("#si-more", state="visible")
    pg.wait_for_selector("#si-note-rows .si-row")
    pg.wait_for_selector("#sv-pp-rows .pp-row")
    pg.wait_for_selector("#sv-pp-docs .pp-row")
    heads = [t.split("\n")[0].strip() for t in pg.locator("#be-side .si-head h3, #si-more h3").all_inner_texts()]
    assert [h.split(" (")[0].upper() for h in heads] == ["BUILDING", "NOTES", "PRE-PLAN", "DOCUMENTS"], heads
    assert "Hazard" in pg.inner_text("#si-note-rows") and "Site note" in pg.inner_text("#si-note-rows")
    add = [pg.is_visible(s) for s in ("#si-note-add", "#sv-pp-add", "#sv-doc-add", "#be-side [data-key='edit']")]
    assert add == {"viewer": [False] * 4, "dispatcher": [True, True, True, False], "admin": [True] * 4}[role]
    assert pg.locator("#si-more .menu-btn, #si-more [aria-haspopup]").count() == 0 if role == "viewer" else True
    assert not any(pg.is_visible(s) for s in ("#be-filter", "#sv-notes-all", "#sv-pp-csv"))    # the list's, not a building's
    shot(pg, f"40-page-{role}")
    pg.click("#be-side >> text=‹ List")
    options = pg.eval_on_selector_all("#be-filter option:not([hidden])", "(els) => els.map((e) => e.textContent)")
    assert options[:4] == ["Notes", "Pre-plan", "Documents", "Buildings"] and (len(options) > 4) is (role == "admin"), options
    for value, admins_only in (("notes", False), ("preplan", True), ("docs", True)):
        pg.select_option("#be-filter", value)
        pg.fill("#sv-where", "")
        if admins_only and role != "admin":
            pg.wait_for_function("document.querySelector('#be-side').innerText.includes('Type an address')")
        else:
            pg.wait_for_selector("#be-side .si-row")
        assert pg.is_visible("#sv-pp-csv") is (role == "admin" and value == "preplan")          # the pre-plan export
        if role == "admin":
            shot(pg, f"41-list-{value}")
    pg.select_option("#be-filter", "notes")
    pg.wait_for_selector("#be-side .si-open")
    pg.click("#be-side .si-open >> nth=0")                               # a row opens its building's page
    pg.wait_for_selector("#si-more", state="visible")
    assert pg.errors == []
    pg.context.close()


@pytest.mark.parametrize("role", ["viewer", "dispatcher", "admin"])
def test_an_address_with_none_still_has_its_sections(browser, parts, role):
    as_who = None if role == "admin" else VIEWER | {"role": role, "may": role}
    pg = open_page(browser, parts, who=as_who)
    held = []
    pg.route("**/api/cad/preplan/docs?where=*", lambda r: held.append(r))
    pg.goto(parts.url + f"/cad#search?where={ADDRESS.replace(' ', '+')}&tab=site")
    docs = pg.locator("#si-more section[aria-label='Documents']")
    docs.wait_for()
    pg.wait_for_function("document.querySelector('#sv-pp-docs').innerText === 'Loading'")          # a late answer
    assert docs.locator("h3").inner_text().upper() == "DOCUMENTS"
    for _ in range(100):
        if held:
            break
        pg.wait_for_timeout(50)
    for r in held:
        r.fulfill(status=500, json={"error": "no store"})                                          # a failed one
    pg.wait_for_function("document.querySelector('#sv-pp-docs').innerText.startsWith('Not loaded')")
    assert docs.is_visible() and pg.is_visible("#sv-doc-add") is (role != "viewer")
    pg.unroute("**/api/cad/preplan/docs?where=*")
    pg.goto(parts.url + "/cad")
    pg.goto(parts.url + f"/cad#search?where={ADDRESS.replace(' ', '+')}&tab=site")
    pg.wait_for_function("document.querySelector('#sv-pp-docs').innerText === 'None'")
    assert docs.is_visible() and pg.is_visible("#sv-doc-add") is (role != "viewer")
    for rows in ("#si-note-rows", "#sv-pp-rows"):
        pg.wait_for_function("(s) => document.querySelector(s).innerText === 'None'", arg=rows)
    assert pg.errors == []
    pg.context.close()


def test_an_old_tabs_link_opens_its_list(browser, parts):
    seed(parts.cad)
    pg = open_page(browser, parts)
    for old, value in (("notes", "notes"), ("preplan", "preplan")):
        pg.goto(parts.url + "/cad")
        pg.goto(parts.url + f"/cad#search?tab={old}")
        pg.wait_for_selector("#be-side .si-row")
        assert pg.input_value("#be-filter") == value and pg.evaluate("location.hash") == "#search?tab=site"
    pg.goto(parts.url + "/cad")
    pg.goto(parts.url + f"/cad#search?tab=notes&where={ADDRESS.replace(' ', '+')}")
    pg.wait_for_selector("#si-note-rows .si-row")
    assert pg.errors == [] and mid(100)
    pg.context.close()
