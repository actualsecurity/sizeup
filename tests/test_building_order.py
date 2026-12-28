"""A building's information in one order, on its page in Search and on a call (#1478). Invented names. facts() (#1480) and
at_place() (#1466) are stand-ins here, in their shapes."""

from types import SimpleNamespace

import pytest

from tests.test_buildings_editor import VIEWER, browser, mid, open_page, shot  # noqa: F401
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
    monkeypatch.setattr(cad.own_buildings, "facts", lambda row: dict(OWN) if row["bldg_key"] else None, raising=False)
    monkeypatch.setattr(cad, "notices", SimpleNamespace(at_place=lambda row: [dict(NOTICE)] if row["bldg_key"] else []),
                        raising=False)
    # filed under another of the building's addresses ("sizeup mobile"'s field, put in by hand)
    for part, name in ((cad.preplan, "Front left"), (cad.preplan_docs, "Floor one"), (cad.premise, "Ring the side bell")):
        def shown(*args, _was=part.shown, _name=name):
            out = _was(*args)
            if _name in (out.get("label"), out.get("title"), out.get("text")):
                out["at_address"] = "106 Example Ave"
            return out
        monkeypatch.setattr(part, "shown", shown)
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
    assert order == ["si-crit", "si-notices-sec", "si-notes-sec", "si-pp-sec", "si-doc-sec", "si-photo-sec", "si-building-sec",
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


def test_without_those_parts_the_page_still_answers(browser, full, monkeypatch):
    monkeypatch.delattr(full.cad.own_buildings, "facts")
    monkeypatch.delattr(full.cad, "notices")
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
    """A row's box as it is drawn: its frame and its fill."""
    return pg.locator(f"{sel} >> text={text}").first.evaluate(
        """(e) => { const s = getComputedStyle(e.closest('.pn, .pp-row'));
                    return [s.borderTopStyle, s.borderTopColor, s.borderLeftWidth, s.backgroundColor]; }""")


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
