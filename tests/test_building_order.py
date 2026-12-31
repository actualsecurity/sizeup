"""A building's information in one order, on its page in Search and on a call (#1478). Invented names. facts() (#1480) and
at_place() (#1466) answer fixed things here, in their shapes."""

import pytest

from sizeup import context_bundle
from tests.test_buildings_editor import VIEWER, browser, mid, open_page, shot  # noqa: F401
from tests.test_prealert_info import bundle_for_page, intel
from tests.test_preplan import LON, lat_of
from tests.test_preplan_docs import png
from tests.test_site_names import Named

ADDRESS = "104 Example Ave"
OWN = {"name": "Sample Hall", "notes": "Standpipe in the rear", "floors": 2, "height_ft": 44, "height_at": 1.0,
       "ref": "buildings/own-1", "outline": True, "inside": True}
NOTICE = {"incident_id": 999999, "title": "Alarm offline until 18:00", "until_at": None, "open_ended": True}


@pytest.fixture
def full(tmp_path, monkeypatch):
    s = Named(tmp_path)
    cad = s.cad
    ours = next(b for b in s.ours() if b["addresses"][0].startswith("104"))
    s.act("edit", id=ours["id"], version=ours["version"], name=OWN["name"], floors=2, height_ft=44, notes=OWN["notes"])
    for text, category, priority in (("Hole in the rear floor", "hazard", 1), ("Ring the side bell", "other", 2)):
        cad.premise.create({"where": ADDRESS, "category": category, "text": text, "priority": priority, "operator": "JD"})
    for kind, label, priority in (("hazard", "Roof tank", 2), ("fdc", "Front left", 2), ("knox_box", "Rear key box", 1)):
        cad.preplan.create({"where": ADDRESS, "kind": kind, "label": label, "priority": priority, "lat": lat_of(104), "lon": LON,
                            "operator": "JD"})
    for kind, title in (("preplan", "Floor one"), ("photo", "Front of the house")):
        cad.preplan_docs.upload({"kind": kind, "title": title, "where": ADDRESS, "operator": "JD"}, png())
    cad.create({"type": "STRU", "address": ADDRESS, "lat": lat_of(104), "lon": LON, "operator": "JD"})
    s.call = cad.create({"type": "STRU", "address": ADDRESS, "lat": lat_of(104), "lon": LON, "operator": "JD"})
    monkeypatch.setattr(cad.own_buildings, "facts", lambda row: dict(OWN) if row["bldg_key"] else None)
    monkeypatch.setattr(cad.notices, "at_place", lambda row: [dict(NOTICE)] if row["bldg_key"] else [])
    # filed under another of the building's addresses ("sizeup mobile"'s field, put in by hand)
    for part, name in ((cad.preplan, "Front left"), (cad.preplan_docs, "Floor one"), (cad.premise, "Ring the side bell")):
        def shown(*args, _was=part.shown, _name=name):
            out = _was(*args)
            if _name in (out.get("label"), out.get("title"), out.get("text")):
                out["at_address"] = "106 Example Ave"
            return out
        monkeypatch.setattr(part, "shown", shown)
    was = cad.notices.decorate

    def decorate(incs):                              # the same notice on the calls' pages
        was(incs)
        for i in incs:
            i["place_notices"] = [{"incident_id": NOTICE["incident_id"], "title": NOTICE["title"], "why": "place"}]

    monkeypatch.setattr(cad.notices, "decorate", decorate)
    yield s
    s.ws.shutdown()


def texts(pg, sel):
    return " ".join(pg.inner_text(sel).split())


def test_the_buildings_page_has_everything_in_one_order(browser, full):
    pg = open_page(browser, full, height=1500)
    pg.goto(full.url + f"/cad#search?where={ADDRESS.replace(' ', '+')}&tab=site")
    for sel in ("#si-crit .si-row", "#si-notices button", "#si-haz-rows .pp-row", "#si-note-rows .si-row", "#sv-pp-rows .pp-row",
                "#sv-pp-docs .pp-row", "#sv-photo-rows .pp-row img", "#si-building .be-facts", "#si-here .here-list li"):
        pg.wait_for_selector(sel)
    order = pg.eval_on_selector_all("#si-more > section:not([hidden])", "(els) => els.map((e) => e.id)")
    assert order == ["si-notices-sec", "si-crit", "si-notes-sec", "si-pp-sec", "si-doc-sec", "si-photo-sec", "si-building-sec",
                     "si-here-sec"]
    assert "Hole in the rear floor" in texts(pg, "#si-crit") and "Hole in the rear" not in texts(pg, "#si-notes-sec")
    assert "Roof tank" in texts(pg, "#si-haz-rows") and "on the map" in texts(pg, "#si-haz-rows")
    assert "Roof tank" not in texts(pg, "#si-pp-sec") and pg.locator("#si-haz-rows [aria-haspopup]").count() == 1
    assert [pg.inner_text(f"#si-{x}-n") for x in ("note", "pp", "doc", "photo")] == ["2", "1", "1", "1"]
    assert "Front of the house" not in texts(pg, "#si-doc-sec")
    for sec in ("#si-notes-sec", "#si-pp-sec", "#si-doc-sec"):
        assert "At 106 Example Ave" in texts(pg, sec), sec
    assert "Sample Hall" in texts(pg, "#si-building") and "Standpipe in the rear" in texts(pg, "#si-building")
    assert "Alarm offline until 18:00" in texts(pg, "#si-notices")
    assert pg.locator("#si-notices.nf-places button.nf-place").count() == 1      # (as a call and a calls search draw it)
    assert pg.errors == []
    shot(pg, "70-site-information")


def test_a_call_shows_the_same(browser, full):
    pg = open_page(browser, full, height=1500)
    pg.goto(full.url + "/cad")
    pg.wait_for_selector(f"#q-pending li >> text={ADDRESS}")
    pg.locator(f"#q-pending li >> text={ADDRESS}").last.click()
    for sel in ("#d-premise .pp-row", "#d-premise .pn", "#d-preplan .pp-row", "#d-docs .pp-row img", "#d-building .be-facts"):
        pg.wait_for_selector(sel)
    assert "Roof tank" in texts(pg, "#d-premise") and "on the map" in texts(pg, "#d-premise") and "Roof tank" not in texts(pg, "#d-preplan")
    assert "Pre-plan 1" in texts(pg, "#d-preplan")
    docs = texts(pg, "#d-docs")
    assert docs.index("Floor one") < docs.index("Photos (1)") < docs.index("Front of the house")
    box = texts(pg, "#d-building")
    assert "Sample Hall" in box and "Floors 2" in box and "Height 44 ft" in box and "Standpipe in the rear" in box
    assert "At 106 Example Ave" in texts(pg, "#d-premise") and "At 106 Example Ave" in docs
    assert pg.errors == []
    pg.click("#d-here-toggle")
    shot(pg, "71-call")


def test_when_those_parts_fail_the_page_still_answers(browser, full, monkeypatch):
    def broken(row):
        raise RuntimeError("not read")

    monkeypatch.setattr(full.cad.own_buildings, "facts", broken)
    monkeypatch.setattr(full.cad.notices, "at_place", broken)
    pg = open_page(browser, full, who=VIEWER | {"role": "viewer", "may": "viewer"})
    pg.goto(full.url + "/cad#search?where=100+Example+Ave&tab=site")
    pg.wait_for_selector("#si-building .be-facts")
    pg.wait_for_timeout(800)
    assert pg.eval_on_selector_all("#si-more > section:not([hidden])", "(els) => els.map((e) => e.id)") == ["si-building-sec"]
    assert pg.errors == []


# High notes and High points, then hazard points, then the other notes
TOP = ["Hole in the rear floor", "Rear key box", "Roof tank", "Ring the side bell"]


@pytest.mark.parametrize("width", [1400, 390])
def test_the_call_lists_high_first_then_hazards_then_notes(browser, full, width):
    pg = open_page(browser, full, width=width, height=1500 if width > 600 else 780)
    pg.goto(full.url + "/cad")
    pg.wait_for_selector(f"#q-pending li >> text={ADDRESS}")
    pg.locator(f"#q-pending li >> text={ADDRESS}").last.click()
    for text in TOP:
        pg.wait_for_selector(f"#d-card :is(.pn, .pp-row) >> text={text}")
    pg.wait_for_timeout(500)
    rows = pg.eval_on_selector_all("#d-card .pn, #d-card .pp-row",
                                   "(els) => els.map((e) => [e.innerText, e.getBoundingClientRect().top])")
    in_page = [t for text, _ in rows for t in TOP if t in text]                                 # (what a reader hears)
    on_screen = [t for text, _ in sorted(rows, key=lambda r: r[1]) for t in TOP if t in text]
    assert in_page == TOP and on_screen == TOP
    assert "Rear key box" not in texts(pg, "#d-preplan") and "Pre-plan 1" in texts(pg, "#d-preplan")
    assert pg.errors == []
    shot(pg, f"72-call-order-{width}")


def looks(pg, sel, text):
    """A row's box as it is drawn: its frame and its fill. A list drawn again just then leaves a row that is no longer on
    the page, whose every look is empty: the new one is asked for."""
    for _ in range(50):
        look = pg.locator(f"{sel} >> text={text}").first.evaluate(
            """(e) => { const r = e.closest('.pn, .pp-row'); if (!r || !r.isConnected) return null;
                        const s = getComputedStyle(r);
                        return [s.borderTopStyle, s.borderTopColor, s.borderLeftWidth, s.backgroundColor]; }""")
        if look:
            return look
        pg.wait_for_timeout(50)
    raise AssertionError(f"{text}: never on the page")


@pytest.mark.parametrize("width", [1400, 390])
def test_a_high_point_is_the_same_red_row_as_a_high_note(browser, full, width):
    pg = open_page(browser, full, width=width, height=1500 if width > 600 else 780)
    pg.goto(full.url + "/cad")
    pg.wait_for_selector(f"#q-pending li >> text={ADDRESS}")
    pg.locator(f"#q-pending li >> text={ADDRESS}").last.click()
    pg.wait_for_selector("#d-premise .pp-row >> text=Rear key box")
    for where in ("call", "page"):
        if where == "page":
            pg.goto(full.url + f"/cad#search?where={ADDRESS.replace(' ', '+')}&tab=site")
            pg.wait_for_selector("#si-crit-points >> text=Rear key box")
        box = "#d-premise" if where == "call" else "#si-crit"
        high = looks(pg, box, "Hole in the rear floor")
        assert high[0] == "solid" and looks(pg, box, "Rear key box") == high, where
        assert looks(pg, "#d-premise" if where == "call" else "#si-haz-rows", "Roof tank")[0] == "none", where
        shot(pg, f"73-high-{where}-{width}")
    assert pg.errors == []


# another address's (#1491): after the address's own, "At <address>", never red -----------------------------------------

THERE = "At 106 Example Ave"
THEIRS = ["Gas meter outside", "Side key box", "Old oil tank"]


@pytest.fixture
def next_door(full, monkeypatch):
    cad = full.cad
    cad.premise.create({"where": ADDRESS, "category": "hazard", "text": THEIRS[0], "priority": 1, "operator": "JD"})
    for kind, label, priority in (("knox_box", THEIRS[1], 1), ("hazard", THEIRS[2], 1)):
        cad.preplan.create({"where": ADDRESS, "kind": kind, "label": label, "priority": priority, "lat": lat_of(104), "lon": LON,
                            "operator": "JD"})
    for part in (cad.premise, cad.preplan):
        def shown(*args, _was=part.shown):
            out = _was(*args)
            if out.get("label") in THEIRS or out.get("text") in THEIRS:
                out["at_address"] = "106 Example Ave"
            return out
        monkeypatch.setattr(part, "shown", shown)
    return full


def red(pg, sel, text):
    return pg.locator(f"{sel} >> text={text}").first.evaluate(
        "(e) => e.closest('.pn, .pp-row').matches('.p1, .high')")


@pytest.mark.parametrize("width", [1400, 390])
def test_another_addresss_come_after_and_are_never_red(browser, next_door, width):
    pg = open_page(browser, next_door, width=width, height=1500 if width > 600 else 780)
    pg.goto(next_door.url + "/cad")
    pg.wait_for_selector(f"#q-pending li >> text={ADDRESS}")
    pg.locator(f"#q-pending li >> text={ADDRESS}").last.click()
    for text in THEIRS[::2]:
        pg.wait_for_selector(f"#d-card >> text={text}")
    pg.wait_for_timeout(500)
    more = pg.locator("#d-premise button >> text=/more note/")
    if more.count():
        more.click()
    block = texts(pg, "#d-premise")
    own = max(block.index(t) for t in ("Hole in the rear floor", "Rear key box", "Roof tank"))
    assert own < block.index(THEIRS[0]) and own < block.index(THEIRS[2]), block
    assert not red(pg, "#d-premise", THEIRS[0]) and not red(pg, "#d-premise", THEIRS[2]) and not red(pg, "#d-preplan", THEIRS[1])
    points = texts(pg, "#d-preplan")
    assert THEIRS[1] in points and THERE in points and "nearby" not in points
    spilled = pg.eval_on_selector_all("#d-premise .pp-go, #d-preplan .pp-go",       # ("on the map" under "At ...")
                                      "(els) => els.filter((e) => e.scrollWidth > e.clientWidth + 1).map((e) => e.innerText)")
    assert spilled == []
    shot(pg, f"74-next-door-call-{width}")

    pg.goto(next_door.url + f"/cad#search?where={ADDRESS.replace(' ', '+')}&tab=site")
    pg.wait_for_selector(f"#si-haz-after >> text={THEIRS[2]}")
    pg.wait_for_selector(f"#si-note-rows >> text={THEIRS[0]}")
    critical = texts(pg, "#si-crit")
    assert not any(t in critical for t in THEIRS), critical
    pg.wait_for_selector("#si-haz-rows >> text=Roof tank")
    notes = texts(pg, "#si-notes-sec")
    assert notes.index("Roof tank") < notes.index("Ring the side bell") and notes.index("Roof tank") < notes.index(THEIRS[0])
    assert notes.index(THEIRS[0]) < notes.index(THEIRS[2])
    assert not red(pg, "#si-note-rows", THEIRS[0]) and not red(pg, "#si-haz-after", THEIRS[2])
    assert not red(pg, "#sv-pp-rows", THEIRS[1]) and pg.errors == []
    shot(pg, f"75-next-door-page-{width}")


# an edit of a note says which version it saw (#1486) -------------------------------------------------------------------

def note_of(cad, text):
    return dict(cad.store.one("SELECT * FROM premise_notes WHERE text = ?", (text,)))


def test_a_note_changed_meanwhile_is_not_written_over(browser, full):
    cad = full.cad
    pg = open_page(browser, full)
    pg.goto(full.url + f"/cad#search?where={ADDRESS.replace(' ', '+')}&tab=site")
    row = pg.locator("#si-note-rows .si-row", has_text="Ring the side bell")
    row.locator("[aria-haspopup]").click()
    pg.click("[role=menuitem] >> text=Edit")
    pg.fill("#si-note-form textarea", "Ring the front bell")
    nid = note_of(cad, "Ring the side bell")["id"]
    cad.premise.edit(nid, {"text": "Bell is broken, knock", "priority": 3, "operator": "Sam Sample <sam@example.org>"})
    pg.click("#si-note-form button[type=submit]")
    pg.wait_for_selector("#si-note-form .pn-theirs", state="visible")
    said = texts(pg, "#si-note-form .pn-theirs")
    assert "Changed by Sam Sample" in said and "Bell is broken, knock" in said
    assert pg.input_value("#si-note-form textarea") == "Ring the front bell"
    assert pg.input_value("#si-note-form select[aria-label=Priority]") == "3"       # (not touched here: theirs)
    assert note_of(cad, "Bell is broken, knock")["id"] == nid
    shot(pg, "76-note-conflict")
    pg.click("#si-note-form button[type=submit]")                                    # seen: saved over it
    pg.wait_for_selector("#si-note-form form", state="detached")
    saved = note_of(cad, "Ring the front bell")
    assert saved["id"] == nid and saved["priority"] == 3 and pg.errors == []


def test_a_note_at_a_place_with_no_address_is_labelled_by_its_coordinates(full):
    cad = full.cad
    got = cad.premise.create({"lat": lat_of(150), "lon": LON, "text": "Gate", "operator": "JD"})["note"]
    assert got["label"] == f"{lat_of(150):.5f}, {LON:.5f}"


# the call is the model: its page and the building's list the same things in the same order ------------------------------

SHARED = [NOTICE["title"], *TOP, "Front left", "Floor one", "Front of the house"]


def down_the_page(pg, root):
    """SHARED as it reads from top to bottom under root."""
    for text in SHARED:
        pg.wait_for_selector(f"{root} >> text={text}")
    pg.wait_for_timeout(500)
    tops = {t: pg.locator(f"{root} >> text={t}").first.bounding_box()["y"] for t in SHARED}
    return sorted(SHARED, key=tops.get)


@pytest.mark.parametrize("width", [1400, 390])
def test_the_building_page_reads_in_the_calls_order(browser, full, width):
    pg = open_page(browser, full, width=width, height=1500 if width > 600 else 780)
    pg.goto(full.url + "/cad")
    pg.wait_for_selector(f"#q-pending li >> text={ADDRESS}")
    pg.locator(f"#q-pending li >> text={ADDRESS}").last.click()
    call = down_the_page(pg, "#d-card")
    pg.goto(full.url + f"/cad#search?where={ADDRESS.replace(' ', '+')}&tab=site")
    page = down_the_page(pg, "#si-more")
    assert call == page == SHARED and pg.errors == []


# a pre-alert's page: the same words, High and hazards as a call has them ----------------------------------------------

@pytest.mark.parametrize("width", [1400, 390])
def test_a_prealert_names_and_ranks_them_as_a_call_does(browser, next_door, tmp_path, width):
    other = tmp_path / "intel"
    other.mkdir()
    bundle = bundle_for_page(intel.__wrapped__(other))        # (a test pre-alert, given this building's notes and points)
    cad = next_door.cad
    key = context_bundle._site(cad, ADDRESS, lat_of(104), LON)
    bundle["place"] = {"label": ADDRESS, "point": {"lat": lat_of(104), "lon": LON},
                       "nearby": context_bundle._nearby(cad, key, lat_of(104), LON, "viewer", ADDRESS)}
    bundle["site_history"]["notes"] = context_bundle._notes(cad, key, lat_of(104), LON, "viewer", ADDRESS)
    pg = open_page(browser, next_door, width=width, height=1500 if width > 600 else 780)
    pg.route("**/api/cad/prealerts/**", lambda r: r.fulfill(json=bundle))
    pg.goto(next_door.url + "/cad#prealert/intel/1")
    pg.wait_for_selector("#pi-site .pi-note")
    pg.wait_for_selector("#pi-place >> text=Pre-plan")
    rows = pg.eval_on_selector_all("#pi-site .pi-note", "(els) => els.map((e) => [e.innerText, e.matches('.p1')])")
    assert [text for text, _ in rows] == [
        "Hazard: Hole in the rear floor", "Knox box · Rear key box", "Hazard · Roof tank",                   # (the other address's)
        "At 106 Example Ave · Hazard: Gas meter outside", "At 106 Example Ave · Site note: Ring the side bell",
        "Hazard · Old oil tank · At 106 Example Ave"]
    assert [red for _, red in rows] == [True, True, False, False, False, False]
    place = texts(pg, "#pi-place")
    assert "FDC · Front left" in place and "Knox box · Side key box · At 106 Example Ave" in place
    assert "Rear key box" not in place and "knox_box" not in texts(pg, "#prealert-view") and pg.errors == []
    pg.locator("#pi-site").scroll_into_view_if_needed()
    shot(pg, f"81-prealert-{width}")


# only another address's, and everything exactly once ------------------------------------------------------------------

def open_call(pg, site, address):
    pg.goto(site.url + "/cad")
    pg.wait_for_selector(f"#q-pending li >> text={address}")
    pg.locator(f"#q-pending li >> text={address}").last.click()


def on_page(pg, site, address):
    pg.goto(site.url + f"/cad#search?where={address.replace(' ', '+')}&tab=site")


def settled(pg):
    """The building's page has stopped loading (it may draw itself again as the look-up names the building)."""
    pg.wait_for_timeout(1000)
    pg.wait_for_function("() => !document.querySelector('#si-more').innerText.includes('Loading')")


@pytest.fixture
def quiet(tmp_path, monkeypatch):
    """A building with nothing on it yet, and a call there."""
    s = Named(tmp_path)
    s.call = s.cad.create({"type": "STRU", "address": ADDRESS, "lat": lat_of(104), "lon": LON, "operator": "JD"})
    for part in (s.cad.premise, s.cad.preplan):
        def shown(*args, _was=part.shown):
            out = _was(*args)
            if "next door" in (out.get("label") or "") + (out.get("text") or ""):
                out["at_address"] = "106 Example Ave"
            return out
        monkeypatch.setattr(part, "shown", shown)
    yield s
    s.ws.shutdown()


@pytest.mark.parametrize("what", ["hazard point", "note", "point"])
def test_only_another_addresss_item_is_still_drawn(browser, quiet, what):
    cad, text = quiet.cad, "Tank next door"
    if what == "note":
        cad.premise.create({"where": ADDRESS, "category": "hazard", "text": text, "priority": 1, "operator": "JD"})
    else:
        cad.preplan.create({"where": ADDRESS, "kind": "hazard" if what == "hazard point" else "knox_box", "label": text,
                            "priority": 1, "lat": lat_of(104), "lon": LON, "operator": "JD"})
    pg = open_page(browser, quiet, height=1500)
    open_call(pg, quiet, ADDRESS)
    pg.wait_for_selector(f"#d-card >> text={text}")
    pg.wait_for_timeout(500)
    assert texts(pg, "#d-card").count(text) == 1
    on_page(pg, quiet, ADDRESS)
    pg.wait_for_selector(f"#si-more >> text={text}")
    settled(pg)
    assert texts(pg, "#si-more").count(text) == 1 and pg.errors == []


def test_every_item_the_hub_sends_is_drawn_exactly_once(browser, next_door):
    """Notes and points of every kind and priority, the address's own and another's, documents, a photo, a notice."""
    cad = next_door.cad
    for text, category, priority in (("Dog in the yard", "animals", 3), ("Oxygen upstairs", "medical", 2)):
        cad.premise.create({"where": ADDRESS, "category": category, "text": text, "priority": priority, "operator": "JD"})
    cad.preplan.create({"where": ADDRESS, "kind": "gas_shutoff", "label": "Meter by the door", "priority": 3,
                        "lat": lat_of(104), "lon": LON, "operator": "JD"})
    pg = open_page(browser, next_door, height=3000)
    on_page(pg, next_door, ADDRESS)
    where = ADDRESS.replace(" ", "+")
    sent = pg.evaluate("""async (w) => {
        const read = async (u) => (await (await fetch(u)).json());
        const n = await read(`/api/cad/premise?where=${w}`), p = await read(`/api/cad/preplan?where=${w}`);
        const d = await read(`/api/cad/preplan/docs?where=${w}`), s = await read(`/api/cad/site?where=${w}`);
        return [...n.notes.map((x) => x.text), ...p.points.map((x) => x.label), ...d.docs.map((x) => x.title),
                ...s.notices.map((x) => x.title)];
    }""", where)
    assert len(sent) == 14 and set(THEIRS) <= set(sent), sent
    for root in ("#si-more", "#d-card"):
        if root == "#d-card":
            open_call(pg, next_door, ADDRESS)
        # counted only once every list has come (the page reads them again when its map is made: a slow machine sees it
        # emptied a moment), and the text taken in the same look that finds them all
        drawn = lambda: pg.wait_for_function("""([root, sent]) => {
            const more = [...document.querySelectorAll('#d-premise button')].find((b) => /more note/.test(b.textContent));
            if (root === '#d-card' && more && more.getClientRects().length) more.click();
            const t = document.querySelector(root).innerText.split(/\\s+/).join(' ');
            return sent.every((s) => t.includes(s)) && t; }""", arg=[root, sent]).json_value()
        drawn()
        pg.wait_for_timeout(800)                             # (anything drawn twice has had time to be)
        drawn = drawn()
        assert {t: drawn.count(t) for t in sent} == {t: 1 for t in sent}, root
    assert pg.errors == []


def test_the_map_made_late_takes_nothing_off_the_buildings_page(browser, quiet):
    """The page is up before its map: when the map comes, what is drawn stays drawn, also with the hub not answering."""
    cad, sent = quiet.cad, ["Tank next door", "Key box next door", "Panel next door"]
    for kind, label, priority in (("hazard", sent[0], 1), ("knox_box", sent[1], 2), ("alarm_panel", sent[2], 3)):
        cad.preplan.create({"where": ADDRESS, "kind": kind, "label": label, "priority": priority, "lat": lat_of(104), "lon": LON,
                            "operator": "JD"})
    pg = open_page(browser, quiet, height=2500)
    on_page(pg, quiet, ADDRESS)
    for text in sent:
        pg.wait_for_selector(f"#si-more >> text={text}")
    settled(pg)
    pg.route("**/api/cad/preplan?*", lambda r: r.abort())               # nothing more is read from here
    pg.evaluate("SiteInfo.remap()")                                     # what the map's load does (bldg-edit.js)
    drawn = texts(pg, "#si-more")                                       # at once: never emptied meanwhile
    assert {t: drawn.count(t) for t in sent} == {t: 1 for t in sent}
    assert pg.errors == []


def test_every_item_is_drawn_once_when_all_are_another_addresss(browser, quiet):
    cad, sent = quiet.cad, ["Gate code next door", "Tank next door", "Key box next door", "Panel next door"]
    cad.premise.create({"where": ADDRESS, "category": "access", "text": sent[0], "priority": 2, "operator": "JD"})
    for kind, label, priority in (("hazard", sent[1], 1), ("knox_box", sent[2], 1), ("alarm_panel", sent[3], 3)):
        cad.preplan.create({"where": ADDRESS, "kind": kind, "label": label, "priority": priority, "lat": lat_of(104), "lon": LON,
                            "operator": "JD"})
    pg = open_page(browser, quiet, height=2500)
    for root, go in (("#d-card", open_call), ("#si-more", on_page)):
        go(pg, quiet, ADDRESS)
        pg.wait_for_selector(f"{root} >> text={sent[2]}")
        pg.wait_for_timeout(1500)
        drawn = texts(pg, root)
        assert {t: drawn.count(t) for t in sent} == {t: 1 for t in sent}, root
    assert pg.errors == []


# the county's record is the county's own -----------------------------------------------------------------------------

def test_the_county_record_is_the_countys_own_values(browser, quiet):
    ours = next(b for b in quiet.ours() if b["addresses"][0].startswith("104"))
    quiet.act("edit", id=ours["id"], version=ours["version"], height_ft=44)
    cad = quiet.cad
    county = cad.surroundings.county_only(cad.store.incident(quiet.call["id"]))
    assert county and county["height_ft"] == 30 and county["at_point"], county
    pg = open_page(browser, quiet, height=1500)
    open_call(pg, quiet, ADDRESS)
    pg.wait_for_selector("#d-building >> text=County record")
    said = texts(pg, "#d-building")
    assert "Height 44 ft" in said and "Height 30 ft" in said and "Nearest building" not in said and pg.errors == []


def test_our_own_outline_has_no_county_record(quiet):
    cad = quiet.cad
    north = lat_of(130)                                    # no county footprint anywhere near
    ring = [[LON + a, north + b] for a, b in ((-4e-5, -3e-5), (4e-5, -3e-5), (4e-5, 3e-5), (-4e-5, 3e-5), (-4e-5, -3e-5))]
    quiet.act("add", geometry={"type": "Polygon", "coordinates": [ring]}, name="Shed", height_ft=12,
              addresses=["130 Example Ave"])
    row = {"id": None, "bldg_key": "", "lat": north, "lon": LON}
    assert cad.surroundings.county_only(row) is None
    assert cad.surroundings.building(row)["height_ft"] == 12


# facts on an open call ------------------------------------------------------------------------------------------------

def named(quiet, name):
    ours = next(b for b in quiet.ours() if b["addresses"][0].startswith("104"))
    quiet.act("edit", id=ours["id"], version=ours["version"], name=name)


def test_a_changed_address_never_keeps_the_last_buildings_facts(browser, quiet):
    named(quiet, "Sample Hall")
    pg = open_page(browser, quiet, height=1500)
    open_call(pg, quiet, ADDRESS)
    pg.wait_for_selector("#d-building >> text=Sample Hall")
    pg.route("**/api/cad/site?*", lambda r: r.abort())
    quiet.cad.update(quiet.call["id"], {"address": "900 Nowhere Rd", "lat": None, "lon": None, "operator": "JD"})
    pg.wait_for_selector("#d-building", state="hidden")
    assert "Sample Hall" not in texts(pg, "#d-card")


def test_the_facts_are_asked_again_after_a_failure(browser, quiet):
    named(quiet, "Sample Hall")
    pg = open_page(browser, quiet, height=1500)
    asked, down = [], [True]

    def flaky(route):
        asked.append(1)
        if down:                                            # (an error the page's own api() does not try again)
            route.fulfill(status=500, json={"error": "broken"})
        else:
            route.continue_()

    pg.route("**/api/cad/site?*", flaky)
    open_call(pg, quiet, ADDRESS)
    pg.wait_for_timeout(3500)                               # (nothing else about the call changes from here)
    down.clear()
    pg.wait_for_selector("#d-building >> text=Sample Hall")
    pg.wait_for_timeout(1000)
    assert 2 <= len(asked) <= 5, asked                      # backed off: not a loop


def test_facts_added_while_the_call_is_open_show_on_it(browser, quiet):
    pg = open_page(browser, quiet, height=1500)
    asked = []
    pg.on("request", lambda r: asked.append(r.url) if "/api/cad/site?" in r.url else None)
    logs = []
    pg.on("console", lambda m: logs.append(m.text) if "DBGC" in m.text else None)
    open_call(pg, quiet, ADDRESS)
    pg.wait_for_selector("#d-building >> text=County record")
    pg.wait_for_timeout(2500)
    before = len(asked)
    named(quiet, "Sample Hall")
    pg.wait_for_selector("#d-building >> text=Sample Hall")
    pg.wait_for_timeout(2500)
    assert len(asked) == before + 1, asked                  # once for the change, not for each push


# the building's page --------------------------------------------------------------------------------------------------

def test_no_part_of_a_building_page_stays_on_one_with_no_address(browser, next_door):
    pg = open_page(browser, next_door, height=1500)
    on_page(pg, next_door, ADDRESS)
    pg.wait_for_selector(f"#si-haz-after >> text={THEIRS[2]}")
    pg.wait_for_selector("#sv-pp-rows .pp-row")
    for leave in ("SiteInfo.page(null, true)", "Preplan.closeSearch()"):
        on_page(pg, next_door, "100 Example Ave")
        pg.wait_for_selector(f"#si-haz-after >> text={THEIRS[2]}", state="detached")
        on_page(pg, next_door, ADDRESS)
        pg.wait_for_selector(f"#si-haz-after >> text={THEIRS[2]}")
        pg.wait_for_selector("#sv-pp-rows .pp-row")
        pg.evaluate(leave)
        left = pg.eval_on_selector_all(
            "#si-crit-points, #si-haz-rows, #si-haz-after, #sv-pp-rows", "(els) => els.map((e) => [e.id, e.childElementCount])")
        assert [n for _, n in left] == [0, 0, 0, 0], (leave, left)
        if leave.startswith("SiteInfo"):
            assert pg.eval_on_selector_all("#si-more > section:not([hidden])", "(els) => els.map((e) => e.id)") in (
                [], ["si-building-sec"])
    assert pg.errors == []


def test_a_tapped_photo_does_not_scroll_to_the_map(browser, full):
    pg = open_page(browser, full, width=390, height=780)
    on_page(pg, full, ADDRESS)
    pg.wait_for_selector("#sv-photo-rows .pp-go")
    pg.evaluate("""() => { window.toMap = 0;
        document.querySelector("#sv-site .be-mapbox").scrollIntoView = () => { window.toMap++; }; }""")
    pg.locator("#sv-photo-rows .pp-go").first.click()
    assert pg.evaluate("window.toMap") == 0
    pg.keyboard.press("Escape")
    pg.locator("#sv-pp-rows .pp-go").first.click()
    assert pg.evaluate("window.toMap") == 1


def test_earlier_calls_that_cannot_be_read_are_not_none(browser, full, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("not read")

    monkeypatch.setattr(full.cad.addrs, "past", broken)
    pg = open_page(browser, full, height=1500)
    on_page(pg, full, ADDRESS)
    pg.wait_for_selector("#si-here-sec >> text=Not loaded")
    assert pg.errors == []


def test_an_expired_high_note_does_not_look_live(browser, full):
    cad = full.cad
    cad.premise.edit(note_of(cad, "Hole in the rear floor")["id"], {"action": "expire", "operator": "JD"})
    pg = open_page(browser, full, height=1500)
    on_page(pg, full, ADDRESS)
    pg.wait_for_selector("#si-note-rows >> text=Ring the side bell")
    pg.evaluate("""() => { const c = document.querySelector("#sv-notes-all");        // (ticked on the Notes list)
        c.checked = true; c.dispatchEvent(new Event("change")); }""")
    row = pg.locator("#si-more .pn", has_text="Hole in the rear floor")
    row.wait_for()
    assert row.evaluate("(e) => [e.matches('.p1'), e.matches('.retired'), e.closest('section').id]") == [
        False, True, "si-notes-sec"]
