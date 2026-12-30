"""On duty and In the area on the web console (static/responders.js): "Last heard" for a phone silent 6 h or more, and
"Take off duty". The fields and the route are stubbed in the browser, in place of the hub's own; without them (an older
hub) the page is as before. Headless
Chromium (skipped where Playwright isn't installed). Everything here is invented."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from tests.test_access import hub, jwks, jwt, keys  # noqa: F401 - fixtures
from tests.test_cad import uid
from tests.test_console_responders import LONG, MAP, VAL, open_page, site, titled  # noqa: F401  (site: a fixture)
from tests.test_settings import post

SHOTS = os.environ.get("SHOTS")
OFF = "/api/cad/duty/off"
HOUR = 3600


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright (pip install playwright)")
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch(args=["--disable-audio-output"])
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no chromium for Playwright: {str(e).splitlines()[0]}")
        yield b
        b.close()


def stub(pg, change=lambda body: None, etag=None):
    """The hub's responders answer without its own person, can_end and heard_at, as change(body) leaves it (with
    `etag`: the same one every time)."""
    def fill(route):
        r = route.fetch(headers={k: v for k, v in route.request.headers.items() if k != "if-none-match"})
        if r.status != 200:                                  # (a 304 or a refusal: passed on as it is)
            return route.fulfill(response=r)
        body = r.json()
        for x in [*body["duty"], *body.get("area", [])]:
            for field in ("person", "can_end", "heard_at"):
                x.pop(field, None)
        change(body)
        route.fulfill(status=200, body=json.dumps(body), content_type="application/json",
                      headers={"ETag": etag} if etag else {})
    pg.route(lambda url: MAP in url, fill)


def reload(pg):
    """What is on the page came through the stub from the start."""
    pg.reload()
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && cad.who")


def silent(hours: dict, can_end=()):
    """Rows by name get heard_at so many hours ago, and `can_end` with an id."""
    start = time.time()

    def change(body):
        for x in [*body["duty"], *body.get("area", [])]:
            if x["name"] in hours:
                x["heard_at"] = start - hours[x["name"]] * HOUR
        for x in body["duty"]:
            if x["name"] in can_end:
                x.update(can_end=True, person=f"p-{x['name']}")
    return change


def on_duty(site, *who):  # noqa: F811
    for name in who:
        site.duty(name, place="st1")


def duty_row(pg, name):
    return pg.locator("#duty-list .duty-row", has_text=name)


# no two parts of a row over each other, and nothing wider than its box
CLEAR = """() => [...document.querySelectorAll('#duty-list .duty-row, #area-list .duty-row')].every((li) => {
  const b = [...li.children].map((n) => n.getBoundingClientRect()).filter((r) => r.width && r.height);
  const out = li.getBoundingClientRect();
  return li.scrollWidth <= li.clientWidth && b.every((r, i) => r.left >= out.left - 1 && r.right <= out.right + 1
    && b.slice(i + 1).every((o) => r.right <= o.left + 1 || o.right <= r.left + 1 || r.bottom <= o.top + 1
      || o.bottom <= r.top + 1));
}) && document.documentElement.scrollWidth <= window.innerWidth"""


def test_without_the_fields_the_page_is_as_before(browser, site):  # noqa: F811
    on_duty(site, "Val", "Jordan")
    pg = open_page(browser, site)
    stub(pg)                                                 # an older hub
    reload(pg)
    pg.wait_for_selector("#duty-list .duty-row")
    assert pg.locator("#duty-list .duty-row").count() == 2
    assert pg.locator("#duty .duty-heard, #duty .duty-off, #duty .duty-row.more").count() == 0
    assert "Last heard" not in pg.inner_text("#duty")
    assert all(pg.locator("#duty-list .duty-row").nth(i).evaluate("(n) => n.children.length") == 3 for i in range(2))
    assert pg.errors == []
    pg.context.close()


def test_five_hours_says_nothing_seven_says_hours_three_days_says_days(browser, site):  # noqa: F811
    on_duty(site, "Val", "Jordan", "Casey")
    pg = open_page(browser, site)
    change = silent({"Val": 5, "Jordan": 7, "Casey": 72})

    def with_area(body):
        body["area"] = [{"name": "Robin Sample", "callsign": ""}, {"name": "Alex Example", "callsign": ""}]
        change(body)
        body["area"][0]["heard_at"] = time.time() - 47.5 * HOUR
    stub(pg, with_area)
    pg.wait_for_selector("#duty-list .duty-heard")
    assert duty_row(pg, "Val").locator(".duty-heard").count() == 0
    assert duty_row(pg, "Jordan").locator(".duty-heard").inner_text() == "Last heard 7 h ago"
    assert duty_row(pg, "Casey").locator(".duty-heard").inner_text() == "Last heard 3 days ago"
    pg.wait_for_selector("#area-list .duty-heard")
    assert pg.locator("#area-list .duty-heard").all_inner_texts() == ["Last heard 47 h ago"]
    assert pg.errors == []
    pg.context.close()


def test_it_appears_by_itself_on_the_row_and_on_the_manned_mark(browser, site):  # noqa: F811
    post(site.cad, "units", action="add", code="E99", unit={"kind": "engine", "title": "Example Engine Company"})
    on_duty(site, "Val")
    (val,) = site.read()["duty"]
    pg = open_page(browser, site)
    at = time.time() - 6 * HOUR + 10                         # six hours in ten seconds

    def change(body):
        body["duty"][0]["heard_at"] = at
        body["manning"] = {str(uid(site.cad, "E99")): {
            "state": "manned", "by": [{"name": val["name"], "callsign": val["callsign"]}]}}
    stub(pg, change, etag='"same"')                          # nothing new from the hub: the page's own clock does it
    mark = pg.locator("#units .u-man")
    mark.wait_for()
    assert "Last heard" not in mark.get_attribute("title")
    assert pg.locator("#duty-list .duty-heard").count() == 0
    pg.wait_for_selector("#duty-list .duty-heard")
    assert pg.inner_text("#duty-list .duty-heard") == "Last heard 6 h ago"
    pg.wait_for_function("document.querySelector('#units .u-man').title.includes('Last heard 6 h ago')")
    assert mark.get_attribute("title").splitlines()[1] == "Val · Driver · Last heard 6 h ago"
    assert pg.errors == []
    pg.context.close()


def test_take_off_duty_asks_sends_once_and_says_an_error(browser, site):  # noqa: F811
    on_duty(site, "Val", "Jordan")
    pg = open_page(browser, site)
    stub(pg, silent({}, can_end=("Jordan",)))
    reload(pg)
    sent = []
    pg.route("**" + OFF, lambda route: sent.append(route))
    button = pg.locator("#duty-list .duty-off")
    button.wait_for()
    assert button.count() == 1 and duty_row(pg, "Val").locator(".duty-off").count() == 0
    assert button.inner_text() == "Off"
    assert button.get_attribute("title") == ("Take off duty. They stay off until they leave the firehouse and come back, "
                                             "or go on duty themselves.")
    button.click()
    box = pg.locator(".dialog[role=alertdialog]")
    assert "Take Jordan off duty?" in box.inner_text()
    box.get_by_role("button", name="Cancel").click()
    box.wait_for(state="detached")
    assert sent == []

    button.click()                                           # an error: said, and it can be tried again
    box.get_by_role("button", name="Take off duty").click()
    pg.wait_for_timeout(300)
    button.click()                                           # still on its way: nothing asked, nothing sent
    pg.wait_for_timeout(300)
    assert box.count() == 0 and len(sent) == 1
    assert sent[0].request.method == "POST" and sent[0].request.post_data_json == {"person": "p-Jordan"}
    sent[0].fulfill(status=403, json={"error": "Not yours to do"})
    pg.wait_for_selector(".toast.err >> text=Not yours to do")
    assert duty_row(pg, "Jordan").count() == 1

    button.click()
    box.get_by_role("button", name="Take off duty").click()
    pg.wait_for_timeout(300)
    assert len(sent) == 2
    left = {**site.read(), "duty": [d for d in site.read()["duty"] if d["name"] != "Jordan"]}
    pg.route(lambda url: MAP in url, lambda route: route.abort())     # only the POST's answer can change the list
    sent[1].fulfill(json=left)
    duty_row(pg, "Jordan").wait_for(state="detached")
    assert duty_row(pg, "Val").count() == 1 and pg.inner_text("#duty-n") == "· 1"
    assert pg.errors == []
    pg.context.close()


@pytest.mark.parametrize("width", [390, 1101, 1600])
def test_nothing_overlaps(browser, site, width):  # noqa: F811
    titled(site)
    post(site.cad, "users", action="edit", id=int(site.ids["Val"]), name=LONG)
    on_duty(site, "Val", "Jordan", "Casey")
    pg = open_page(browser, site, VAL, width=width, height=900)
    change = silent({LONG: 80, "Jordan": 7}, can_end=(LONG, "Jordan", "Casey"))

    def with_area(body):
        body["area"] = [{"name": "Robin Sample", "callsign": ""}]
        change(body)
        body["area"][0]["heard_at"] = time.time() - 9 * HOUR
    stub(pg, with_area)
    pg.wait_for_selector("#area-list .duty-heard")
    pg.wait_for_selector("#duty-list .duty-off")
    assert pg.locator("#duty-list .duty-off").count() == 3
    assert pg.evaluate(CLEAR)
    assert pg.locator("#duty-list .titled .duty-who").inner_text() == LONG
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        pg.locator("#duty").screenshot(path=str(Path(SHOTS) / f"duty-last-heard-{width}.png"))
    assert pg.errors == []
    pg.context.close()
