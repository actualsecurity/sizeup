"""Site information found by a place's name (#1448): every name the location box's place search finds a building by, what
Search > Calls says about an address or place, and a photo added in the phone app on the website. Invented names."""

import sqlite3
import threading
import time

import pytest

from sizeup import docfiles, docstore
from sizeup.cad import atbuilding, lookup, preplan_docs
from sizeup.cad.api import CadApi
from sizeup.geo.gazetteer import Gazetteer
from sizeup.geo.places import PlaceIndex

from tests.test_api_v1_reads import TICK, resolver
from tests.test_api_v1_site import add_doc, allow
from tests.test_buildings_editor import VIEWER, Site, browser, mid, open_page, shot  # noqa: F401
from tests.test_places import fixture_gazetteer
from tests.test_preplan import LON, lat_of
from tests.test_preplan_docs import get, png
from tests.test_roles import CASEY, VAL, call, people
from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.switches import Switches

NAME = "Sample Firehouse"


class Named(Site):
    """The buildings editor's hub, with a place search, one of our buildings at a range, and department places."""

    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.gaz_path = fixture_gazetteer(tmp_path / "gaz.sqlite")
        gaz = Gazetteer(self.gaz_path)
        self.cad.place_source = lambda: PlaceIndex(gaz)
        self.cad.preplan_docs.store = docstore.FsDocStore(tmp_path / "docs")
        self.cad.site_info = True
        people(self.cad)
        for email in ("jordan@example.org", CASEY):     # (adding from the app is a person's own permission)
            allow(self.cad, email)
        self.act("edit", ref="buildings/7104", addresses=["104-106 Example Ave"])
        self.place(NAME, 104, aliases=["Company Nine"])
        self.api = CadApi(self.cad)
        self.v1 = V1(switches=Switches(lambda: True, lambda: {"reads": True, "site_info": True}), resolver=resolver,
                     cad=self.cad, limits=Limits(clock=lambda: float(next(TICK))))

    def place(self, name, number, aliases=()):
        code, out = call(CadApi(self.cad), "/api/cad/settings/places",
                         {"action": "set", "name": name, "aliases": list(aliases),
                          "place": {"label": f"{number} Example Ave", "lat": lat_of(number), "lon": LON, "sub": "Port Chester"}}, None)
        assert code == 200, out

    def read(self, path, where, email=None):
        code, out = get(self.api, path, f"where={where.replace(' ', '+')}", email)[:2]
        return code, out

    def titles(self, where, email=None):
        code, out = self.read("/api/cad/preplan/docs", where, email)
        assert code == 200, (where, out)
        return sorted(d["title"] for d in out["docs"])


@pytest.fixture
def named(tmp_path):
    s = Named(tmp_path)
    yield s
    s.ws.shutdown()


def app_photo(s, title="Front of the house", number=104, **meta):
    code, out = add_doc(s.v1, meta.pop("who", "jordan"), data=png(), title=title, site={"lat": lat_of(number), "lon": LON}, **meta)
    assert code == 200, out
    return out["document"]


def test_an_apps_photo_is_found_by_the_range_either_number_and_the_places_names(named):
    app_photo(named)
    app_photo(named, title="Alarm codes", who="casey", admin_only=True)
    for where in ("104-106 Example Ave", "104 Example Ave", "106 Example Ave", NAME, "sample fire", "Company Nine"):
        assert named.titles(where, VAL) == ["Front of the house"], where
        assert named.titles(where, CASEY) == ["Alarm codes", "Front of the house"], where


def test_a_name_answers_the_building_and_its_address(named):
    r = named.read("/api/cad/buildings/at", NAME)[1]
    assert not r["label"] and len(r["places"]) == 1, r
    p = r["places"][0]
    assert p["label"] == NAME and p["address"].startswith("104") and [b["addresses"] for b in p["buildings"]] == [["104-106 Example Ave, Port Chester"]]
    assert named.read("/api/cad/buildings/at", "Nowhere at all")[1]["places"] == []
    named.place("Sample Annex", 100)
    assert sorted(p["label"] for p in named.read("/api/cad/buildings/at", "Sample")[1]["places"]) == ["Sample Annex", NAME]
    # two places of that word: neither one's documents
    assert named.read("/api/cad/preplan/docs", "Sample")[0] == 400


def test_notes_and_points_are_found_by_the_name_too(named):
    named.cad.premise.create({"where": "106 Example Ave", "category": "other", "text": "Side bell", "operator": "JD"})
    named.cad.preplan.create({"where": "104 Example Ave", "kind": "fdc", "lat": lat_of(104), "lon": LON, "operator": "JD"})
    assert [n["text"] for n in named.read("/api/cad/premise", NAME)[1]["notes"]] == ["Side bell"]
    assert len(named.read("/api/cad/preplan", NAME)[1]["points"]) == 1


def test_a_house_number_does_not_bring_the_notes_of_a_longer_one(named):
    named.cad.premise.create({"where": "106 Example Ave", "category": "other", "text": "Side bell", "operator": "JD"})
    assert named.read("/api/cad/premise", "6 Example Ave")[1]["notes"] == []


def test_a_photo_has_a_small_preview_for_whoever_may_see_it(named):
    seen = app_photo(named)["id"]
    hidden = app_photo(named, title="Alarm codes", who="casey", admin_only=True)["id"]
    code, body, ctype = named.api.get(f"/api/cad/preplan/docs/{seen}/thumb", "", _who(VAL))[:3]
    assert code == 200 and ctype == "image/jpeg" and body.startswith(b"\xff\xd8\xff")
    assert named.api.get(f"/api/cad/preplan/docs/{hidden}/thumb", "", _who(VAL))[0] == 404
    assert named.api.get(f"/api/cad/preplan/docs/{hidden}/thumb", "", _who(CASEY))[0] == 200


def _who(email):
    from tests.test_preplan_docs import who
    return who(email)


# -- in the browser ------------------------------------------------------------------------------------------------------

def site_tab(pg, named, q=""):
    pg.goto(named.url + "/cad#search?tab=site")
    pg.wait_for_selector("#sv-where")
    pg.fill("#sv-where", q)


def test_search_opens_the_buildings_page_by_its_name_with_the_photo(browser, named):
    app_photo(named)
    pg = open_page(browser, named)
    site_tab(pg, named, NAME)
    pg.wait_for_selector(f"#be-side .be-row >> text={NAME}")          # typing: listed
    pg.press("#sv-where", "Enter")
    pg.wait_for_selector("#si-more", state="visible")
    pg.wait_for_selector("#sv-photo-rows .pp-row >> text=Front of the house")
    pg.wait_for_function("() => { const i = document.querySelector('#sv-photo-rows .pp-row img'); return !!i && i.naturalWidth > 0; }")
    assert "104-106 Example Ave" in pg.inner_text("#be-side")
    shot(pg, "60-by-name")


def test_two_hits_are_a_short_list_to_pick_from(browser, named):
    named.place("Sample Annex", 100)
    pg = open_page(browser, named)
    site_tab(pg, named, "Sample")
    pg.press("#sv-where", "Enter")
    pg.wait_for_selector(f"#be-side .be-row >> text={NAME}")
    pg.wait_for_selector("#be-side .be-row >> text=Sample Annex")
    assert not pg.is_visible("#si-more")
    pg.click("#be-side .be-row >> text=Sample Annex")
    pg.wait_for_selector("#si-more", state="visible")
    assert "100 Example Ave" in pg.inner_text("#be-side")


def test_the_calls_search_says_what_site_information_there_is(browser, named):
    for text in ("Side bell", "Rear gate"):
        named.cad.premise.create({"where": "104 Example Ave", "category": "other", "text": text, "operator": "JD"})
    named.cad.preplan.create({"where": "104 Example Ave", "kind": "fdc", "lat": lat_of(104), "lon": LON, "operator": "JD"})
    app_photo(named)
    app_photo(named, title="Alarm codes", who="casey", admin_only=True)
    pg = open_page(browser, named, who=VIEWER | {"role": "viewer", "may": "viewer"})
    for where in ("104 Example Ave", NAME):
        pg.goto(named.url + f"/cad#search?where={where.replace(' ', '+')}&tab=calls")
        pg.wait_for_selector("#sv-site-line", state="visible")
        # (no sign-in here: the hub shows no admin-only document, so it isn't counted)
        assert " ".join(pg.inner_text("#sv-site-line").split()) == f"{'104-106' if where == NAME else '104'} Example Ave: 2 notes · 1 pre-plan · 1 photo", where
    pg.click("#sv-site-line a")
    pg.wait_for_selector("#si-more", state="visible")
    for where in ("100 Example Ave", "Example", ""):
        pg.goto(named.url + f"/cad#search?where={where.replace(' ', '+')}&tab=calls")
        pg.click("#sv-tabs button[data-tab=calls]")
        pg.wait_for_selector("#sv-calls", state="visible")
        pg.wait_for_timeout(800)
        assert not pg.is_visible("#sv-site-line"), where


# -- what is typed is never saved to another building, and a phone shows what was tapped ---------------------------------

def note_typed(pg, named, at):
    pg.goto(named.url + f"/cad#search?where={at.replace(' ', '+')}&tab=site")
    pg.wait_for_selector("#si-more", state="visible")
    pg.click("#si-note-add")
    pg.fill("#si-note-form textarea", "Side bell")


def go(pg, at):
    pg.fill("#sv-where", at)
    pg.press("#sv-where", "Enter")


def test_the_same_street_in_another_town_is_another_building(browser, named):
    pg = open_page(browser, named)
    note_typed(pg, named, "104 Example Ave, Port Chester")
    go(pg, "104 Example Ave, Rye Brook")
    pg.wait_for_selector(".dialog[role=alertdialog] >> text=Discard note?")
    pg.click("button:text-is('Keep editing')")
    assert pg.input_value("#si-note-form textarea") == "Side bell"
    # the same building written another way: no question
    go(pg, "104 Example Ave")
    pg.wait_for_timeout(800)
    assert not pg.is_visible(".dialog[role=alertdialog]") and pg.input_value("#si-note-form textarea") == "Side bell"


def test_a_call_closes_the_question_for_a_dispatcher_too(browser, named):
    from tests.test_buildings_editor import call_comes_in
    pg = open_page(browser, named, who=VIEWER | {"role": "dispatcher", "may": "dispatcher"})
    note_typed(pg, named, "104 Example Ave")
    go(pg, "100 Example Ave")
    pg.wait_for_selector(".dialog[role=alertdialog]")
    call_comes_in(named)
    pg.wait_for_selector(".dialog[role=alertdialog]", state="detached")


def test_a_phone_shows_the_form_and_the_map_that_a_row_opens(browser, named):
    for n in range(14):
        named.cad.preplan.create({"where": "104 Example Ave", "kind": "fdc", "label": f"Inlet {n}", "lat": lat_of(104), "lon": LON,
                                  "operator": "JD"})
    pg = open_page(browser, named, width=390, height=780)
    pg.goto(named.url + "/cad#search?where=104+Example+Ave&tab=site")
    pg.wait_for_selector("#sv-pp-rows .pp-row")

    def seen(sel):
        return pg.eval_on_selector(sel, "(e) => { const r = e.getBoundingClientRect(); return r.bottom > 0 && r.top < innerHeight; }")

    pg.wait_for_timeout(1500)                                             # (the map made: the rows drawn again)
    last = pg.locator("#sv-pp-rows .pp-row").last
    last.scroll_into_view_if_needed()
    last.locator(".pp-go").click()
    pg.wait_for_timeout(500)
    assert seen("#sv-site .be-mapbox")
    last.scroll_into_view_if_needed()
    last.locator("[aria-haspopup]").click()
    pg.click("[role=menu] >> text=Edit")
    pg.wait_for_selector("#sv-pp-form form")
    pg.wait_for_timeout(500)
    assert seen("#sv-pp-form form")


def test_a_row_picked_before_the_words_search_stands(browser, named):
    named.cad.premise.create({"where": "104 Example Ave", "category": "other", "text": "Side bell", "operator": "JD"})
    pg = open_page(browser, named)
    site_tab(pg, named)
    pg.select_option("#be-filter", "notes")
    pg.wait_for_selector("#be-side .si-open")
    pg.evaluate("""() => { const w = document.querySelector('#sv-where'); w.value = '999 Nowhere';
                   w.dispatchEvent(new Event('input', { bubbles: true })); document.querySelector('#be-side .si-open').click(); }""")
    pg.wait_for_selector("#si-more", state="visible")
    pg.wait_for_timeout(600)
    assert pg.is_visible("#si-more")


def test_small_things(browser, named):
    named.cad.premise.create({"where": "104 Example Ave", "category": "other", "text": "Side bell", "operator": "JD"})
    named.cad.preplan.create({"where": "104 Example Ave", "kind": "fdc", "label": "Inlet", "lat": lat_of(104), "lon": LON,
                              "operator": "JD"})
    pg = open_page(browser, named)
    site_tab(pg, named)
    assert pg.evaluate("() => [SiteInfo.has('100 example ave', ['10'], true), SiteInfo.has('10 example ave', ['10'], true)]") == [False, True]
    # a note at an address the map doesn't know says so
    named.cad.store.q("SELECT 1")
    with named.cad.store.tx() as db:
        db.execute("UPDATE premise_notes SET label = 'Old barn'")
    pg.select_option("#be-filter", "notes")
    pg.click("#be-side .si-open")
    pg.wait_for_selector("text=Not an address the map knows")
    # a point typed into on the list: something to lose, and "+ Point" asks first
    pg.select_option("#be-filter", "preplan")
    pg.click("#be-side .pp-row [aria-haspopup]")
    pg.click("[role=menu] >> text=Edit")
    pg.wait_for_selector("#sv-pp-list-form form")
    pg.fill("#sv-pp-list-form input[type=text] >> nth=0", "Rear inlet")
    assert pg.evaluate("() => [SiteInfo.dirty(), SiteInfo.typed()]") == [True, ""]
    go(pg, "104 Example Ave")
    pg.wait_for_selector("#sv-pp-add", state="visible")
    pg.click("#sv-pp-add")
    pg.wait_for_selector(".dialog[role=alertdialog] >> text=Discard point?")


# -- previews: a long list of photos, and what one costs ----------------------------------------------------------------

def preview(named, did):
    return named.api.get(f"/api/cad/preplan/docs/{did}/thumb", "", _who(VAL))[0]


def test_twelve_photos_all_show(browser, named):
    for n in range(12):
        named.cad.preplan_docs.upload({"kind": "photo", "title": f"Side {n}", "where": "104 Example Ave", "operator": "JD"},
                                      png(300 + n, 300))
    pg = open_page(browser, named, height=1400)
    pg.goto(named.url + "/cad#search?where=104+Example+Ave&tab=site")
    pg.wait_for_function("() => { const i = [...document.querySelectorAll('#sv-site .pp-thumb')];"
                         " return i.length === 12 && i.every((x) => x.naturalWidth > 0); }", timeout=30000)


def test_a_preview_is_drawn_in_its_own_slot_and_a_broken_picture_once(named, monkeypatch):
    did = app_photo(named)["id"]
    docs, read = named.cad.preplan_docs, []
    real = docs.original

    def original(d):
        read.append(docfiles.PREVIEW.acquire(blocking=False))       # (False: the slot was taken before the read)
        return real(d)

    monkeypatch.setattr(docs, "original", original)
    assert docfiles._RENDER.acquire(timeout=5)                      # an upload or the app's page being drawn
    try:
        assert preview(named, did) == 200 and read == [False]
    finally:
        docfiles._RENDER.release()
    docs._thumbs.clear()
    drawn = []
    def broken(*a, **k):
        drawn.append(1)
        raise docfiles.Refused("the file couldn't be read")
    monkeypatch.setattr(docfiles, "page_image", broken)
    assert [preview(named, did), preview(named, did)] == [404, 404] and len(drawn) == 1


def test_a_store_that_cannot_be_read_is_busy_not_gone(named, monkeypatch):
    did = app_photo(named)["id"]

    def down(d):
        raise OSError("store")

    monkeypatch.setattr(named.cad.preplan_docs, "original", down)
    assert preview(named, did) == 503


# -- a street's name is no business's -------------------------------------------------------------------------------

def deli(named):
    db = sqlite3.connect(named.gaz_path)
    with db:
        db.execute("INSERT INTO streets VALUES (9, 'example ave', 'Example Ave')")
        db.executemany("INSERT INTO addresses VALUES (9,?,'','Port Chester',?,?,1)", [(n, lat_of(n), LON) for n in range(100, 111, 2)])
    db.close()
    gaz = Gazetteer(named.gaz_path)
    named.cad.place_source = lambda: PlaceIndex(gaz)
    named.place("Example Ave Deli", 100)
    named.cad.premise.create({"where": "100 Example Ave", "category": "other", "text": "Gas in the back", "operator": "JD"})
    named.cad.preplan_docs.upload({"kind": "photo", "title": "Deli door", "where": "100 Example Ave", "operator": "JD"}, png())


def test_a_streets_name_never_picks_one_place(named):
    deli(named)
    for where in ("Example Ave", "example ave, Port Chester"):
        assert named.read("/api/cad/preplan/docs", where)[0] == 400, where
        assert named.read("/api/cad/preplan", where)[0] == 400, where
        assert named.read("/api/cad/buildings/at", where)[1].get("street") is True, where
    assert named.titles("Example Ave Deli") == ["Deli door"]


def test_a_streets_name_says_nothing_above_its_calls_and_opens_no_page(browser, named):
    deli(named)
    pg = open_page(browser, named)
    pg.goto(named.url + "/cad#search?where=Example+Ave")
    pg.click("#sv-tabs button[data-tab=calls]")
    pg.wait_for_timeout(1200)
    assert not pg.is_visible("#sv-site-line")
    site_tab(pg, named, "Example Ave")
    pg.press("#sv-where", "Enter")
    pg.wait_for_selector("#be-side .be-row >> text=Example Ave Deli")
    pg.wait_for_timeout(800)
    assert not pg.is_visible("#si-more")


def test_a_note_typed_stays_when_the_same_building_is_searched_by_name(browser, named):
    pg = open_page(browser, named)
    note_typed(pg, named, "104 Example Ave")
    go(pg, NAME)
    # The list shows while the name is looked up (several reads), then the building's page again, under the address the
    # place has: wait for that, however long the reads take, the note on it
    pg.wait_for_function("BldgEdit.state.place.startsWith('104-106') && "
                         "!!document.querySelector('#si-note-form textarea')?.offsetParent")
    assert not pg.is_visible(".dialog[role=alertdialog]")
    assert pg.input_value("#si-note-form textarea") == "Side bell"


def test_a_place_at_an_address_the_map_does_not_know_is_looked_up_once(named, monkeypatch):
    code, out = call(CadApi(named.cad), "/api/cad/settings/places",
                     {"action": "set", "name": "Sample Barn", "place": {"label": "999 Nowhere Rd", "lat": lat_of(100),
                                                                        "lon": LON, "sub": "Port Chester"}}, None)
    assert code == 200, out
    own, calls = named.cad.own_buildings, []
    real = own.places
    monkeypatch.setattr(own, "places", lambda text: calls.append(text) or real(text))
    own.find("Sample Barn")
    assert calls == ["Sample Barn"]


def test_a_typed_range_finds_the_same_building_as_the_apps_look_up(named):
    deli(named)
    typed = "104-106 Example Ave"
    app = lookup.search(named.cad, typed)[0][0]
    lit = named.cad.footprints.for_incident(lookup.subject(named.cad, app))
    web = named.read("/api/cad/buildings/at", typed)[1]["buildings"]
    assert [f["ref"] for f in lit["footprints"]] == [b["ref"] for b in web] and len(web) == 1


# -- a long list of pictures ----------------------------------------------------------------------------------------------

def thumbs_asked(pg):
    asked = []
    pg.on("request", lambda r: asked.append(r.url) if r.url.endswith("/thumb") else None)
    return asked


def photos(named, n):
    for i in range(n):
        named.cad.preplan_docs.upload({"kind": "photo", "title": f"Side {i}", "where": "104 Example Ave", "operator": "JD"},
                                      png(300 + i, 300))


def test_pictures_are_loaded_in_view_and_kept_across_a_redraw(browser, named):
    photos(named, 30)
    pg = open_page(browser, named, height=700)
    asked = []                             # answered ("busy", on a loaded machine, is asked again as it should be)
    pg.on("response", lambda r: asked.append(r.url) if r.url.endswith("/thumb") and r.ok else None)
    pg.goto(named.url + "/cad#search?where=104+Example+Ave&tab=site")
    pg.wait_for_selector("#sv-photo-rows .pp-thumb >> nth=29", state="attached")
    pg.locator("#sv-photo-rows .pp-thumb").first.scroll_into_view_if_needed()
    pg.wait_for_function("() => document.querySelector('#sv-photo-rows .pp-thumb').naturalWidth > 0")
    pg.wait_for_timeout(1500)
    assert 0 < len(asked) < 30
    pg.locator("#sv-photo-rows .pp-thumb").last.scroll_into_view_if_needed()
    pg.wait_for_function("() => [...document.querySelectorAll('#sv-photo-rows .pp-thumb')].at(-1).naturalWidth > 0")
    pg.goto(named.url + "/cad#search?where=100+Example+Ave&tab=site")
    pg.wait_for_function("() => !document.querySelector('#sv-photo-rows .pp-thumb')")
    pg.goto(named.url + "/cad#search?where=104+Example+Ave&tab=site")
    pg.wait_for_selector("#sv-photo-rows .pp-thumb >> nth=29", state="attached")
    for i in (0, 29):
        pg.locator("#sv-photo-rows .pp-thumb").nth(i).scroll_into_view_if_needed()
        pg.wait_for_function(f"() => document.querySelectorAll('#sv-photo-rows .pp-thumb')[{i}].naturalWidth > 0")
    pg.wait_for_timeout(800)
    assert len(asked) == len(set(asked)) and pg.errors == []


def test_a_busy_pictures_retries_stop_when_search_is_left(browser, named, monkeypatch):
    photos(named, 1)

    def busy(did, may):
        raise preplan_docs.Busy("busy")

    monkeypatch.setattr(named.cad.preplan_docs, "thumb", busy)
    pg = open_page(browser, named)
    asked = thumbs_asked(pg)
    pg.goto(named.url + "/cad#search?where=104+Example+Ave&tab=site")
    pg.wait_for_selector("#sv-photo-rows .pp-thumb", state="attached")
    pg.locator("#sv-photo-rows .pp-thumb").scroll_into_view_if_needed()
    pg.wait_for_timeout(1200)
    assert len(asked) >= 2
    for leave in (lambda: pg.click("#sv-tabs button[data-tab=calls]"), lambda: pg.evaluate("() => { location.hash = '#overview'; }")):
        leave()
        pg.wait_for_timeout(1000)
        before = len(asked)
        pg.wait_for_timeout(4000)
        assert len(asked) == before


def test_a_missing_file_is_gone_a_failing_store_is_busy_and_said_once(named, monkeypatch):
    did = app_photo(named)["id"]
    docs, said = named.cad.preplan_docs, []
    monkeypatch.setattr(named.cad, "log", said.append)
    for reason, answers in (("missing", [404, 404]), ("S3 GET: 404", [404, 404]), ("S3 GET: 500", [503, 503, 503])):
        def down(d, reason=reason):
            raise docstore.DocStoreError(reason)

        monkeypatch.setattr(docs, "original", down)
        docs._unread.clear()
        said.clear()
        assert [preview(named, did) for _ in answers] == answers, reason
        assert len([m for m in said if "preview" in m]) == 1, reason


def test_a_picture_too_slow_to_read_is_tried_again(named, monkeypatch):
    did = app_photo(named)["id"]
    run = docfiles.subprocess.run

    def slow(*a, **k):
        raise docfiles.subprocess.TimeoutExpired("draw", 1)

    monkeypatch.setattr(docfiles.subprocess, "run", slow)
    assert preview(named, did) == 404
    monkeypatch.setattr(docfiles.subprocess, "run", run)
    assert preview(named, did) == 200


def test_a_picture_found_broken_while_waiting_is_not_read(named, monkeypatch):
    did = app_photo(named)["id"]
    docs, read, got = named.cad.preplan_docs, [], []
    monkeypatch.setattr(docs, "original", lambda d: read.append(1))
    assert docfiles.PREVIEW.acquire(timeout=5)
    try:
        t = threading.Thread(target=lambda: got.append(preview(named, did)))
        t.start()
        time.sleep(0.5)
        docs._broken[docs._row(did, "admin")["sha256"]] = time.monotonic()
    finally:
        docfiles.PREVIEW.release()
    t.join(10)
    assert got == [404] and read == []


def test_a_picture_found_broken_is_tried_again_after_a_while(named):
    did = app_photo(named)["id"]
    docs = named.cad.preplan_docs
    sha = docs._row(did, "admin")["sha256"]
    docs._broken[sha] = time.monotonic()
    assert preview(named, did) == 404
    docs._broken[sha] = time.monotonic() - preplan_docs.BROKEN_S - 1
    assert preview(named, did) == 200


# -- notices of a calls search ----------------------------------------------------------------------------------------

def test_notices_of_a_calls_search_stay_with_the_calls(browser, named, monkeypatch):
    monkeypatch.setattr(named.cad.notices, "at_place",
                        lambda row: [{"incident_id": 999999, "title": "Alarm offline until 18:00", "why": "place"}])
    pg = open_page(browser, named)
    pg.goto(named.url + "/cad#search?where=104+Example+Ave&tab=calls")
    pg.wait_for_selector("#sv-notices button", state="visible")
    for tab in ("site", "hydrants"):
        pg.click(f"#sv-tabs button[data-tab={tab}]")
        assert not pg.is_visible("#sv-notices"), tab
    pg.click("#sv-tabs button[data-tab=calls]")
    pg.wait_for_selector("#sv-notices button", state="visible")


def test_a_note_of_another_address_says_it_on_the_buildings_page_and_is_counted(browser, named, monkeypatch):
    named.cad.premise.create({"where": "104 Example Ave", "category": "hazard", "text": "Gas in the back", "priority": 1,
                              "operator": "JD"})
    real = atbuilding.at_building

    def elsewhere(cad, table, *a, **k):
        rows = real(cad, table, *a, **k)
        return [dict(r, at_address="100 Example Ave", nearby=True) for r in rows] if table == "premise_notes" else rows

    monkeypatch.setattr(atbuilding, "at_building", elsewhere)
    pg = open_page(browser, named)
    pg.goto(named.url + "/cad#search?where=104+Example+Ave&tab=site")
    pg.wait_for_selector("#si-note-rows >> text=At 100 Example Ave")
    pg.click("#sv-tabs button[data-tab=calls]")
    pg.wait_for_selector("#sv-site-line", state="visible")
    assert "1 note" in pg.inner_text("#sv-site-line")
