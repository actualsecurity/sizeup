"""Search's Site information tab (#1448): one page for a building, its parts read and added by the same people as before.
The server's answers for a viewer, a dispatcher, a viewer with "Add site information" (the app's permission: nothing on
the web) and an app admin, then the page in a real browser. Invented people, addresses and documents."""

import json

import pytest

from sizeup import docstore
from sizeup.cad.api import CadApi

from tests.test_buildings_editor import (ASKED, VIEWER, Site, browser, call_comes_in, mid, open_editor, open_page,  # noqa: F401
                                         shot, tap)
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
    heads = [t.split("\n")[0].strip() for t in pg.locator("#si-more h3:visible").all_inner_texts()]
    # (no photo yet: its heading only for who may add one)
    want = ["NOTES", "PRE-PLAN", "DOCUMENTS"] + ([] if role == "viewer" else ["PHOTOS"]) + ["BUILDING"]
    assert [h.upper() for h in heads] == want, heads
    assert "Hazard" in pg.inner_text("#si-note-rows") and "Site note" in pg.inner_text("#si-note-rows")
    add = [pg.is_visible(s) for s in ("#si-note-add", "#sv-pp-add", "#sv-doc-add", "#si-building [data-key='edit']")]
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
        pg.wait_for_function("BldgEdit.state.q === ''")                  # (searched a moment after typing)
        if admins_only and role != "admin":
            pg.wait_for_function("document.querySelector('#be-side').innerText.includes('Type an address')")
        else:
            pg.wait_for_selector("#be-side .si-row, #be-side .pp-row")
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
    held, down = [], []

    def late(r):                                                        # held, then failed (as is any asked later)
        if down:
            r.fulfill(status=500, json={"error": "no store"})
        else:
            held.append(r)
    pg.route("**/api/cad/preplan/docs?where=*", late)
    pg.goto(parts.url + f"/cad#search?where={ADDRESS.replace(' ', '+')}&tab=site")
    docs = pg.locator("#si-more section[aria-label='Documents']")
    docs.wait_for()
    pg.wait_for_function("document.querySelector('#sv-pp-docs').innerText === 'Loading'")          # a late answer
    assert docs.locator("h3").inner_text().upper() == "DOCUMENTS"
    for _ in range(100):
        if held:
            break
        pg.wait_for_timeout(50)
    down.append(1)
    for r in held:
        r.fulfill(status=500, json={"error": "no store"})                                          # a failed one
    pg.wait_for_function("document.querySelector('#sv-pp-docs').innerText.startsWith('Not loaded')")
    assert docs.is_visible() and pg.is_visible("#sv-doc-add") is (role != "viewer")
    pg.unroute("**/api/cad/preplan/docs?where=*")
    pg.goto(parts.url + "/cad")
    pg.goto(parts.url + f"/cad#search?where={ADDRESS.replace(' ', '+')}&tab=site")
    # nothing there: the heading and "+" for who may add, else no section (#1478)
    pg.wait_for_function("(shown) => { const s = document.querySelector('#si-doc-sec'); return !s.hidden === shown && !document.querySelector('#sv-pp-docs').innerText; }",
                         arg=role != "viewer")
    for sec in ("#si-notes-sec", "#si-pp-sec", "#si-doc-sec", "#si-photo-sec"):
        pg.wait_for_function("([s, shown]) => !document.querySelector(s).hidden === shown && !document.querySelector(s + ' li')",
                             arg=[sec, role != "viewer"])
    assert pg.errors == []
    pg.context.close()


def test_an_old_tabs_link_opens_its_list(browser, parts):
    seed(parts.cad)
    pg = open_page(browser, parts)
    for old, value in (("notes", "notes"), ("preplan", "preplan")):
        pg.goto(parts.url + "/cad")
        pg.goto(parts.url + f"/cad#search?tab={old}")
        pg.wait_for_selector("#be-side .si-row, #be-side .pp-row")
        assert pg.input_value("#be-filter") == value and pg.evaluate("location.hash") == "#search?tab=site"
    pg.goto(parts.url + "/cad")
    pg.goto(parts.url + f"/cad#search?tab=notes&where={ADDRESS.replace(' ', '+')}")
    pg.wait_for_selector("#si-note-rows .si-row")
    assert pg.errors == [] and mid(100)
    pg.context.close()


# -- the review's six (#1460) -----------------------------------------------------------------------------------------

LINK = f"/cad#search?where={ADDRESS.replace(' ', '+')}&tab=site"
TYPED = {"note": ("#si-note-add", "#si-note-form textarea"),
         "point": ("#sv-pp-add", "#sv-pp-form input[aria-label='Label']"),
         "document": ("#sv-doc-add", "#sv-pp-docs-form input[aria-label='Title']")}


def on_page(pg, url, link=LINK):
    pg.goto(url + link)
    pg.wait_for_selector("#si-note-rows .si-row")
    pg.wait_for_selector("#sv-pp-rows .pp-row")
    pg.wait_for_selector("#sv-pp-docs .pp-row")


def go(pg, hash_):
    pg.evaluate("(h) => { location.hash = h; }", hash_)


@pytest.mark.parametrize("kind", list(TYPED))
def test_typed_work_survives_every_switch(browser, parts, kind):
    seed(parts.cad)
    pg = open_page(browser, parts)
    on_page(pg, parts.url)
    add, box = TYPED[kind]
    pg.click(add)
    pg.fill(box, "Gas meter")

    def kept(after):
        pg.wait_for_selector(box, state="visible", timeout=4000)
        assert pg.input_value(box) == "Gas meter", after

    pg.click("#sv-tabs [data-tab='calls']")
    pg.click("#sv-tabs [data-tab='site']")
    kept("the Calls tab")
    go(pg, "")
    pg.wait_for_selector("#sv-site", state="hidden")
    go(pg, "#search")
    kept("Overview and back")
    pg.click(".be-col [data-key='edit']")
    pg.wait_for_selector("#be-side [data-key='f-name']")
    pg.click("#be-side [data-key='done']")
    kept("Edit and Done")
    pg.press("#sv-where", "End")
    pg.type("#sv-where", " x")
    pg.wait_for_timeout(600)
    kept("a character in the search box")
    call_comes_in(parts)
    pg.click("#q-pending li >> text=106 Example Ave")
    pg.wait_for_selector("#sv-site", state="hidden")
    go(pg, "#search?tab=site")
    kept("a call clicked in the queue")
    pg.click("#be-side >> text=‹ List")
    pg.wait_for_selector(ASKED)
    assert f"Discard {kind}?" in pg.inner_text(ASKED)
    if kind == "note":
        shot(pg, "7-discard")
    pg.click(f"{ASKED} >> text=Keep editing")
    kept("Keep editing")
    pg.click("#be-side >> text=‹ List")
    pg.click(f"{ASKED} button:text-is('Discard')")
    pg.wait_for_selector("#be-filter", state="visible")
    on_page(pg, parts.url)
    assert not pg.is_visible(box) and pg.errors == []
    pg.context.close()


def test_the_last_buildings_points_never_show_under_the_next(browser, parts):
    seed(parts.cad)
    pg = open_page(browser, parts)
    on_page(pg, parts.url)
    held = []
    pg.route("**/api/cad/preplan?where=104*", lambda r: held.append(r))
    go(pg, "#search?where=104+Example+Ave&tab=site")
    pg.wait_for_function("document.querySelector('#be-side').innerText.includes('104 Example Ave')")
    pg.wait_for_function("document.querySelector('#sv-pp-rows').innerText === 'Loading'", timeout=4000)
    assert pg.locator("#sv-pp-rows .pp-row").count() == 0 and pg.inner_text("#si-pp-n") == ""
    assert pg.evaluate("BldgEdit.state.map.getSource('pp-points')?.serialize().data.features.length || 0") == 0
    for r in held:
        r.continue_()
    pg.wait_for_function("document.querySelector('#sv-pp-rows').innerText === ''")
    pg.context.close()


def loose(cad):
    """Two points with no page: one with no address, one with an address the map doesn't know."""
    ids = []
    for label, n in (("Yard valve", 130), ("Shed panel", 140)):
        got = cad.preplan.create({"kind": "fdc", "label": label, "lat": lat_of(n), "lon": LON, "operator": "JD"})
        ids.append(got["point"]["id"])
    with cad.store.tx() as db:
        db.execute("UPDATE preplan_points SET addr_label = '', bldg_key = '' WHERE id = ?", (ids[0],))
        db.execute("UPDATE preplan_points SET addr_label = '9 Nowhere Rd', bldg_key = '9|nowhere rd|' WHERE id = ?", (ids[1],))
    return ids


def test_points_without_a_page_keep_their_menu_and_their_place_on_the_map(browser, parts):
    seed(parts.cad)
    ids = loose(parts.cad)
    pg = open_page(browser, parts)
    pg.goto(parts.url + "/cad#search?tab=site")
    pg.select_option("#be-filter", "preplan")
    for i, n in zip(ids, (130, 140)):
        row = pg.locator(f"#be-side .pp-row:has([data-key='preplan-{i}'])")
        row.wait_for(timeout=4000)
        assert row.locator(".menu-btn, [aria-haspopup]").count() == 1
        pg.locator(f"#be-side [data-key='preplan-{i}']").click()
        pg.wait_for_function("(y) => Math.abs(BldgEdit.state.map.getCenter().lat - y) < 1e-5", arg=lat_of(n), timeout=4000)
        assert pg.input_value("#be-filter") == "preplan"                 # still the list
    pg.wait_for_function("BldgEdit.state.map.getSource('pp-points')?.serialize().data.features.length === 4", timeout=4000)    # all of them
    pg.locator(f"#be-side .pp-row:has([data-key='preplan-{ids[0]}']) [aria-haspopup]").click()
    shot(pg, "5-list-row-menu")
    pg.click("[role=menu] >> text=Edit")
    pg.fill("#sv-pp-list-form input[aria-label='Label']", "Yard valve, left")
    pg.click("#sv-pp-list-form button[type=submit]")
    pg.wait_for_function("document.querySelector('#be-side').innerText.includes('Yard valve, left')")
    assert pg.errors == []
    pg.context.close()


def test_the_editor_has_a_way_back_to_the_page(browser, parts):
    seed(parts.cad)
    pg = open_page(browser, parts)
    on_page(pg, parts.url)
    open_editor(pg)
    shot(pg, "6-done-button")
    pg.click("#be-side [data-key='done']", timeout=4000)
    pg.wait_for_selector(".be-col [data-key='edit']")
    open_editor(pg)
    pg.fill("[data-key='f-name']", "Sample Annex")
    pg.click("#be-side [data-key='done']")
    pg.click(f"{ASKED} >> text=Keep editing")
    assert pg.input_value("[data-key='f-name']") == "Sample Annex"
    tap(pg, mid(102))
    pg.click(f"{ASKED} button:text-is('Discard')")
    pg.wait_for_function("document.querySelector('#be-side').innerText.includes('102 Example Ave')")
    pg.wait_for_selector(".be-col [data-key='edit']", timeout=4000)
    assert pg.locator("#be-side input").count() == 0
    open_editor(pg)
    tap(pg, mid(104))                                                    # nothing unsaved: no question
    pg.wait_for_selector(".be-col [data-key='edit']", timeout=4000)
    assert pg.errors == []
    pg.context.close()


def test_every_list_finds_by_address_name_and_words(browser, parts):
    seed(parts.cad)
    parts.act("edit", ref="buildings/7100", name="Sample Hall")
    pg = open_page(browser, parts)
    pg.goto(parts.url + "/cad#search?tab=site")
    for value, own in (("notes", "rear floor"), ("preplan", "side door"), ("docs", "floor one")):
        pg.select_option("#be-filter", value)
        for q in ("sample hall", own, ADDRESS, "zzz nothing"):
            pg.fill("#sv-where", q)
            pg.wait_for_function("(q) => BldgEdit.state.q === q", arg=q)
            want = "document.querySelector('#be-side .si-list, #be-side .pp-list')"
            pg.wait_for_function(f"!{want}" if q == "zzz nothing" else f"!!{want}", timeout=4000)
            pg.wait_for_function("!document.querySelector('#be-side .loading')")
            assert "Not an address" not in pg.inner_text("#be-side"), (value, q)
    assert pg.errors == []
    pg.context.close()


def test_add_building_on_every_list_a_failed_lookup_says_so_and_focus_stays(browser, parts):
    seed(parts.cad)
    pg = open_page(browser, parts)
    pg.goto(parts.url + "/cad#search?tab=site")
    for value in ("notes", "preplan", "docs", "ours"):
        pg.select_option("#be-filter", value)
        assert pg.is_visible("#be-add"), value
    for value in ("preplan", "docs"):
        pg.select_option("#be-filter", value)
        button = pg.locator(f"#be-side [data-key^='{value}-']").first
        button.wait_for(timeout=4000)
        key = button.get_attribute("data-key")
        button.focus()
        pg.evaluate("BldgEdit.redraw()")
        assert pg.evaluate("document.activeElement.dataset.key") == key
    pg.route("**/api/cad/buildings/at?*", lambda r: r.abort())
    pg.fill("#sv-where", "104 Example Ave")
    pg.press("#sv-where", "Enter")
    pg.wait_for_selector("#be-side [role=alert]", timeout=4000)
    assert pg.errors == []
    pg.context.close()


def test_the_lists_own_note_form_is_kept_too(browser, parts):
    seed(parts.cad)
    pg = open_page(browser, parts)
    pg.goto(parts.url + "/cad#search?tab=site")
    pg.click("#sv-note-add")
    pg.fill("#sv-note-form textarea", "Gas meter")
    pg.click("#sv-tabs [data-tab='calls']")
    pg.click("#sv-tabs [data-tab='site']")
    pg.select_option("#be-filter", "ours")
    assert not pg.is_visible("#sv-note-form")                            # the notes list's own
    pg.select_option("#be-filter", "notes")
    pg.click("#be-side .si-open >> nth=0")                               # a building's page, and back
    pg.wait_for_selector("#si-more", state="visible")
    assert not pg.is_visible("#sv-note-form")
    pg.click("#be-side >> text=‹ List")
    pg.wait_for_selector("#sv-note-form textarea", state="visible", timeout=4000)
    assert pg.input_value("#sv-note-form textarea") == "Gas meter" and pg.errors == []
    pg.context.close()
