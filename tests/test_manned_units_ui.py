"""Which rigs are manned in the website's Units column (#1441, docs/mobile-api.md 10.6): a mark and its words beside a
rig's status (the mark alone where a long one doesn't fit), who on hover and click. It draws the hub's `manning` (GET /api/cad/responders) and works nothing
out. Headless Chromium and Firefox. Everything here is invented; SIZEUP_SHOTS=<dir> writes pictures of the column."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from sizeup.api.v1.switches import Switches
from sizeup.api.v1.wire import make_responders
from sizeup.cad.store import PERSON
from tests.test_access import hub, jwks, jwt, keys  # noqa: F401 - fixtures
from tests.test_cad import uid
from tests.test_cloud import hub_cfg
from tests.test_console_responders import MAP, SITE, Console, browser, open_page  # noqa: F401 - browser: a fixture
from tests.test_settings import post

SHOTS = os.environ.get("SIZEUP_SHOTS", "")
WORDS = {"manned": "Manned", "coming": "Driver coming", "could_be": "Could be manned", "crew_coming": "Crew coming"}
UNITS = {"E99": "manned", "E98": "coming", "L99": "could_be", "R99": "crew_coming", "E97": None, "E96": None}
STATUS = {"E98": "DP", "L99": "UNMANNED", "E97": "OS", "E96": "RS"}     # beside every kind of status
JORDAN_P = {"name": "Jordan", "callsign": "", "primary_unit": "E99",
            "rank": {"short": "LT", "name": "Lieutenant"}, "quals": [{"short": "ECC", "name": "Engine Company Chauffeur"}]}
CASEY_P = {"name": "Casey", "callsign": ""}


@pytest.fixture
def site(keys, hub, tmp_path):  # noqa: F811
    s = Console(keys, hub, tmp_path)
    for code in UNITS:
        post(s.cad, "units", action="add", code=code, unit={"kind": "engine", "title": "Example Engine Company"})
    for code, st in STATUS.items():
        s.cad.store.set_unit_status(uid(s.cad, code), st, "Casey", by=PERSON)
    return s


def manning(cad) -> dict:
    objects = {"manned": {"by": [JORDAN_P], "crew": 2, "area": 1},
               "coming": {"coming": [{"person": CASEY_P, "at": 1, "eta_at": 1_800_000_000}], "crew_coming": 1},
               "could_be": {"by": [CASEY_P]}, "crew_coming": {"crew_coming": 2}}
    return {str(uid(cad, code)): {"state": state, **objects[state]} for code, state in UNITS.items() if state}


def answered(pg, give) -> None:
    """The hub's responders answer with `manning` as give() says now (None: none)."""
    def fill(route):
        r = route.fetch(headers={k: v for k, v in route.request.headers.items() if k != "if-none-match"})
        body = r.json()
        body.pop("manning", None)
        if give() is not None:
            body["manning"] = give()
        route.fulfill(status=200, body=json.dumps(body), content_type="application/json")
    pg.route(lambda url: MAP in url, fill)


def row(pg, cad, code):
    return pg.locator(f"#units li.urow[data-key='{uid(cad, code)}']")


BOXES = """() => [...document.querySelectorAll('#units li.urow')].map((li) => [li.dataset.key,
    ...[li, li.querySelector('.chip.st'), li.querySelector('.ut'), li.querySelector('.un')].map((n) => {
      const r = n.getBoundingClientRect(); return [r.x, r.width, r.height].map(Math.round).join(); })])"""


# each mark: its width, whether its words are whole on its line, and the room left to what is before and after it
MARKS = """() => Object.fromEntries([...document.querySelectorAll('#units .u-man')].map((b) => {
  const r = b.getBoundingClientRect(), w = b.querySelector('.u-man-word'), q = w.getBoundingClientRect();
  const shown = q.top < r.bottom - 2 && w.scrollWidth <= w.clientWidth + 1 && q.right <= r.right + 1;
  const near = [...b.closest('.uh').querySelectorAll(':scope > *, .ust > *')]
    .filter((n) => !n.classList.contains('spacer') && !n.contains(b) && !n.matches('.ust'))
    .map((n) => n.getBoundingClientRect()).filter((o) => o.width && o.top < r.bottom && o.bottom > r.top);
  const gaps = near.map((o) => (o.left >= r.left ? o.left - r.right : r.left - o.right));
  return [b.dataset.state, { shown, dot: parseFloat(getComputedStyle(b, '::before').width), gap: Math.min(...gaps) }];
}))"""


@pytest.mark.parametrize("width,view", [(1600, "overview"), (1101, "incident"), (390, "overview"), (1600, "incident"),
                                        (390, "incident"), (1101, "overview")])
def test_each_state_is_marked_and_nothing_else_moves(browser, site, width, view):  # noqa: F811
    call = site.call()
    pg = open_page(browser, site, width=width, height=900)
    if view == "incident":                                       # its rigs are the big tiles (#205)
        pg.click(f"#q-pending li[data-key='{call}']")
    on = {"it": None}
    answered(pg, lambda: on["it"])
    pg.wait_for_selector("#units li.urow")
    assert pg.evaluate("document.body.dataset.view") == {"overview": "overview", "incident": "dispatch"}[view]
    pg.wait_for_timeout(300)
    before = pg.evaluate(BOXES)
    assert pg.locator(".u-man").count() == 0                    # nothing known: exactly as today
    on["it"] = manning(site.cad)
    pg.wait_for_selector("#units .u-man")
    assert pg.evaluate(BOXES) == before                         # nothing pushed, wrapped or made taller
    marks = pg.evaluate(MARKS)
    for state, m in marks.items():
        assert m["dot"] >= 10 and m["gap"] >= 5.5, (state, m)
    # the tiles have the room for all four, but for the longest in the narrowest column (two on the page's side)
    always = WORDS if view == "incident" and width != 1101 else ("manned", "coming")
    assert all(marks[s]["shown"] for s in always), marks
    for code, state in UNITS.items():
        mark = row(pg, site.cad, code).locator(".u-man")
        if state is None:
            assert mark.count() == 0
            continue
        assert mark.get_attribute("data-state") == state        # (a shape each: not by colour alone)
        assert mark.get_attribute("aria-label") == f"{code}: {WORDS[state]}"
        assert mark.get_attribute("title").startswith(WORDS[state])
    shapes = pg.evaluate("""() => [...document.querySelectorAll('#units .u-man')].map((n) => {
        const s = getComputedStyle(n, '::before'); return [s.borderRadius, s.boxShadow, s.backgroundColor].join(); })""")
    assert len(set(shapes)) == 4
    colours = pg.evaluate("[...document.querySelectorAll('#units .u-man')].map((n) => getComputedStyle(n, '::before').borderTopColor)")
    assert len(set(colours)) == 3 and not any(c.startswith("rgb(2") and ", 0, 0" in c for c in colours)
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        rows = [row(pg, site.cad, c) for c in UNITS]
        rows[0].scroll_into_view_if_needed()
        boxes = [r.bounding_box() for r in rows]
        x, y = min(b["x"] for b in boxes), min(b["y"] for b in boxes)
        pg.screenshot(path=str(Path(SHOTS) / f"manned-{view}-{width}.png"), clip={
            "x": x, "y": y, "width": max(b["x"] + b["width"] for b in boxes) - x,
            "height": max(b["y"] + b["height"] for b in boxes) - y})
    on["it"] = None
    pg.wait_for_function("!document.querySelector('.u-man')")   # gone with the answer, on the page's own asking
    assert pg.evaluate(BOXES) == before
    assert pg.errors == []
    pg.context.close()


def test_a_click_shows_who_and_leaves_the_row_shut(browser, site):  # noqa: F811
    pg = open_page(browser, site)
    answered(pg, lambda: manning(site.cad))
    pg.wait_for_selector("#units .u-man")

    def said(code):
        mark = row(pg, site.cad, code).locator(".u-man")
        mark.scroll_into_view_if_needed()               # its scroll event first: an open menu closes on one
        pg.evaluate("() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")
        mark.click()
        return [" ".join(t.split()) for t in pg.locator("#ui-menu .menu-info").all_inner_texts()]

    got = said("E99")
    assert got[:2] == ["Manned", "Jordan E99 LT ECC Driver"]
    assert got[2:] == ["2 others on duty", "1 driver in the area"]
    assert row(pg, site.cad, "E99").get_attribute("aria-expanded") == "false"
    title = row(pg, site.cad, "E99").locator(".u-man").get_attribute("title")
    assert "Jordan E99 LT ECC" in title and "2 others on duty" in title
    if SHOTS:
        row(pg, site.cad, "E99").scroll_into_view_if_needed()
        a, b = row(pg, site.cad, "E99").bounding_box(), pg.locator("#ui-menu").bounding_box()
        x, y = min(a["x"], b["x"]), min(a["y"], b["y"])
        pg.screenshot(path=str(Path(SHOTS) / "manned-popover.png"), clip={
            "x": x, "y": y, "width": max(a["x"] + a["width"], b["x"] + b["width"]) - x,
            "height": max(a["y"] + a["height"], b["y"] + b["height"]) - y})
    pg.keyboard.press("Escape")
    got = said("E98")
    assert got[0] == "Driver coming" and got[1].startswith("Casey Driver · ETA ") and got[2] == "1 crew coming"
    pg.keyboard.press("Escape")
    assert said("R99") == ["Crew coming", "2 crew coming"]
    pg.keyboard.press("Escape")
    row(pg, site.cad, "L99").locator(".u-man").focus()
    pg.keyboard.press("Enter")
    assert pg.locator("#ui-menu .menu-info").count() == 2
    assert pg.errors == []
    pg.context.close()


def test_the_hubs_own_answer_is_drawn_and_the_wall_board_has_none(browser, keys, hub, tmp_path):  # noqa: F811
    site = Console(keys, hub, tmp_path, feature=False)
    cad = site.cad
    cad.driver_lists = True
    on = {"responders": True, "driver_lists": True, "manning": True}
    make_responders(hub_cfg(tmp_path), hub.app, Switches(lambda: True, lambda: on), log=lambda m: None)
    site.r = cad.responders.responders
    site.r.places = lambda: [SITE]
    post(cad, "units", action="add", code="E99", unit={"kind": "engine"})
    post(cad, "driver_lists", action="add", id=int(site.ids["Jordan"]), unit="E99")
    site.duty("Jordan")
    cad.responders.turn()
    pg = open_page(browser, site)
    mark = row(pg, cad, "E99").locator(".u-man")
    mark.wait_for()
    assert mark.get_attribute("data-state") == "could_be" and "Jordan" in mark.get_attribute("title")
    site.duty("Jordan", False)
    cad.responders.turn()
    pg.wait_for_function("!document.querySelector('.u-man')")
    assert "manning" not in json.dumps(pg.evaluate("cad.state"))        # names go where the duty list goes, only
    pg.goto(site.hub.url + "/cad?board=1")
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state")
    assert pg.locator(".u-man").count() == 0
    assert pg.errors == []
    pg.context.close()
