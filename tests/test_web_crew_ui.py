"""Settings > Users with drivers lists alone deciding who drives (#1678, #1503): the chief's own car, the drivers
list's words, "Drives no rig yet", no rig ticks on a qualification, and a person's recent duty checks (#1680). Headless
Chromium against a real WebServer and CAD, the newer hub's answers put into its own here (skipped where Playwright isn't
installed, as on CI). Invented data."""
import time

import pytest

from tests.test_driver_lists import add_units
from tests.test_person_page_ui import open_page
from tests.test_profiles_ui import browser, jordan, on  # noqa: F401  (fixtures)
from tests.test_reminders_ui import shot, site  # noqa: F401  (fixtures)
from tests.test_roles_ui import PLATFORM

WIDTHS = [1400, 390]


def newer(pg, ties, sent):
    """The settings page as a hub with #1503 sends it: `cars`, and these ties. A POST to rig_location is kept here."""
    ties = {str(k): v for k, v in ties.items()}

    def rig(body):
        return {**body, "cars": ["X2999"], "ties": ties, "phones": {k: True for k in ties}, "on": True}

    def page(route):
        out = route.fetch().json()
        out["rig_location"] = rig(out["rig_location"])
        route.fulfill(json=out)

    def post(route):
        body = route.request.post_data_json
        sent.append(body)
        if body["action"] == "untie":
            ties.pop(str(body["id"]), None)
        if body["action"] == "tie":
            ties[str(body["id"])] = body["unit"]
        route.fulfill(json={"ok": True, "rig_location": rig({"units": ["E91", "X2999"]})})
    pg.route(lambda url: url.split("?")[0].endswith("/api/cad/settings"), page)
    pg.route(lambda url: url.endswith("/api/cad/settings/rig_location"), post)
    pg.evaluate("sLoad()")


def units(on):  # noqa: F811
    add_units(on.cad, (("E91", "engine"), ("U93", "utility"), ("X2999", "chief")))
    on.cad.driver_lists = True
    on.cad.store.rev += 1


def fits(pg):
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def done(pg):
    assert pg.errors == []
    pg.unroute_all(behavior="ignoreErrors")                       # (a settings read may still be on its way)
    pg.context.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_the_rig_box_is_the_chiefs_own_car(on, browser, width):  # noqa: F811
    units(on)
    me, sent = jordan(on), []
    pg = open_page(browser, on, f"/cad#settings/app/users/{me}", PLATFORM, [], width=width)
    pg.get_by_label("Rank").wait_for()
    newer(pg, {me: "E91"}, sent)                                  # a rig still tied from before
    card = pg.locator(".s-card", has=pg.get_by_role("heading", name="Chief's own car"))
    card.locator(".s-tied").wait_for()
    assert card.locator(".s-tied").inner_text() == "Tied to E91" and card.locator("select").count() == 0
    shot(pg, f"car-stale-{width}", ".s-card:has(.s-rig)")
    card.get_by_role("button", name="Clear phone").click()
    card.get_by_role("button", name="Remove rig").click()
    pick = card.get_by_label("Chief's own car")
    pick.wait_for()
    assert pick.locator("option").all_inner_texts() == ["No car", "X2999"]
    pick.select_option("X2999")
    card.get_by_role("button", name="Remove car").wait_for()
    assert [(b["action"], b.get("unit")) for b in sent] == [("clear_phone", None), ("untie", None), ("tie", "X2999")]
    pg.wait_for_timeout(500)                                      # (the redraw after the save)
    shot(pg, f"car-{width}", ".s-card:has(.s-rig)")
    fits(pg)
    pg.goto(on.base + "/cad#settings/app/users/people")
    pg.wait_for_function("document.querySelector('.s-p-rig') !== null")
    assert "Car X2999" in pg.locator(f"ol.users li[data-id='{me}'] .s-p-rig").inner_text()
    done(pg)


def test_without_drivers_lists_a_rig_is_still_tied(on, browser):  # noqa: F811
    add_units(on.cad, (("E91", "engine"), ("X2999", "chief")))
    on.cad.store.rev += 1
    me = jordan(on)
    pg = open_page(browser, on, f"/cad#settings/app/users/{me}", PLATFORM, [])
    pg.get_by_label("Rank").wait_for()
    newer(pg, {me: "E91"}, [])
    pg.get_by_label("Rig", exact=True).wait_for()
    assert "E91" in pg.get_by_label("Rig", exact=True).locator("option").all_inner_texts()
    done(pg)


@pytest.mark.parametrize("width", WIDTHS)
def test_the_drivers_lists_words(on, browser, width):  # noqa: F811
    units(on)
    me = jordan(on)
    pg = open_page(browser, on, f"/cad#settings/app/users/{me}", PLATFORM, [], width=width)
    legend = pg.locator(".s-drives legend")
    assert "with none selected, all of them" in legend.get_attribute("title")        # a hub from before: as it was
    newer(pg, {}, [])
    pg.wait_for_function("document.querySelector('.s-drives legend').title.includes('Other rigs')")
    assert legend.inner_text() == "Rigs this user is on the drivers list for"
    assert legend.get_attribute("title").startswith("Only the ticked rigs make them a driver")
    pg.locator(".s-drives").get_by_label("E91", exact=True).check()
    pg.wait_for_function(f"(S.data.driver_lists.lists[{me}] || []).includes('E91')")
    pg.wait_for_timeout(500)
    shot(pg, f"drives-{width}", ".s-person-page > :nth-child(2)")
    fits(pg)
    done(pg)


@pytest.mark.parametrize("width", WIDTHS)
def test_a_driving_qualification_with_no_rig_is_marked_on_the_row(on, browser, width):  # noqa: F811
    units(on)
    me = jordan(on)
    ecc = next(q["id"] for q in on.cad.settings.profile_lists()["quals"] if q["short"] == "ECC")      # (a driver's)
    on.cad.settings_post("profiles", {"action": "assign", "id": me, "quals": [ecc]})
    pg = open_page(browser, on, "/cad#settings/app/users/people", PLATFORM, [], width=width)
    row = pg.locator(f"ol.users li[data-id='{me}']")
    row.wait_for()
    assert pg.locator(".s-p-norig").count() == 0                              # a hub from before: nothing
    newer(pg, {}, [])
    row.locator(".s-p-norig").wait_for()
    assert row.locator(".s-p-norig").inner_text() == "Drives no rig yet" and pg.locator(".s-p-norig").count() == 1
    shot(pg, f"no-rig-{width}", "#s-users")
    fits(pg)
    newer(pg, {me: "X2999"}, [])                                  # their own car: they drive that
    pg.wait_for_function("!document.querySelector('.s-p-norig')")
    newer(pg, {me: "E91"}, [])                                    # a rig still tied from before is no car
    row.locator(".s-p-norig").wait_for()
    on.cad.settings_post("driver_lists", {"action": "add", "id": me, "unit": "E91"})
    pg.evaluate("sLoad()")
    pg.wait_for_function("!document.querySelector('.s-p-norig')")
    done(pg)


@pytest.mark.parametrize("width", WIDTHS)
def test_a_qualification_has_no_rig_ticks(on, browser, width):  # noqa: F811
    units(on)
    pg = open_page(browser, on, "/cad#settings/app/users/titles", PLATFORM, [], width=width)
    pg.locator(".s-kinds").first.wait_for()                                   # a hub from before: as it was
    posted = []
    pg.on("request", lambda r: posted.append(r.url) if r.method == "POST" else None)
    newer(pg, {}, [])
    pg.wait_for_function("!document.querySelector('.s-kinds') && S.data.rig_location.cars")
    assert pg.get_by_label("ECC: counts as a driver").is_checked() and posted == []
    shot(pg, f"quals-{width}", "#s-users")
    fits(pg)
    done(pg)


def check(ago, **kw):
    now = time.time()
    return {"made_at": now - ago, "received_at": now - ago + 5, "woke": "circle", "found": "firehouse", "house": "example-1",
            "place": "Example Firehouse 1", "told": "taken", "answer": None, "missing": [], "event": None,
            "app": "1.0 (7)", **kw}


CHECKS = [check(60, woke="opened", found="area", house=None, place=None),
          check(3600, woke="opened", found="unknown", house=None, place=None, told="not_sent", event="paused",
                missing=["always", "precise"]),
          check(7200, woke="refresh", found="outside", house=None, place=None, told="failed", answer="offline"),
          check(9000)]


def checks_route(pg, asked, status=200, checks=CHECKS):
    def answer(route):
        asked.append(route.request.url)
        route.fulfill(status=status, json={"person": "1", "checks": checks} if status == 200 else {"error": "not found"})
    pg.route(lambda url: "/api/cad/area/checks" in url, answer)


@pytest.mark.parametrize("width", WIDTHS)
def test_recent_checks_are_asked_for_only_when_opened(on, browser, width):  # noqa: F811
    me, asked = jordan(on), []
    pg = open_page(browser, on, f"/cad#settings/app/users/{me}", PLATFORM, [], width=width)
    checks_route(pg, asked)
    card = pg.locator("#s-recent")
    card.wait_for()
    pg.wait_for_timeout(500)
    assert asked == [] and card.get_attribute("open") is None
    card.locator("summary").click()
    card.locator("tbody tr").first.wait_for()
    assert asked[0].endswith(f"/api/cad/area/checks?person={me}") and card.locator("tbody tr").count() == 4
    top = card.locator(".s-pause").inner_text()
    assert top.startswith("Paused ") and "Location not set to Always, Precise Location off" in top
    assert "on again" not in top
    text = card.locator("tbody").inner_text()
    for want in ("Example Firehouse 1", "In the area", "Outside", "Background refresh", "Failed: offline", "Not sent"):
        assert want in text, want
    pg.evaluate("sRender(true, true)")                             # a redraw: still open, not asked again
    pg.locator("#s-recent tbody tr").first.wait_for()
    assert len(asked) == 1
    shot(pg, f"checks-{width}", "#s-recent")
    fits(pg)
    assert pg.evaluate("[...document.querySelectorAll('.s-recent-scroll')].every((n) => n.scrollWidth <= n.clientWidth)")
    done(pg)


def test_recent_checks_are_gone_where_the_hub_has_none(on, browser):  # noqa: F811
    asked = []
    pg = open_page(browser, on, f"/cad#settings/app/users/{jordan(on)}", PLATFORM, [])
    checks_route(pg, asked, status=404)
    pg.locator("#s-recent summary").click()
    pg.wait_for_function("!document.querySelector('#s-recent')")
    pg.evaluate("sRender(true, true)")
    assert pg.locator("#s-recent").count() == 0 and len(asked) == 1
    done(pg)


def test_recent_checks_are_for_app_admins(on, browser):  # noqa: F811
    pg = open_page(browser, on, f"/cad#settings/app/users/{jordan(on)}", {**PLATFORM, "may": "dispatcher",
                   "role": "dispatcher"}, [])
    pg.locator(".s-person-page").wait_for()
    assert pg.locator("#s-recent").count() == 0
    done(pg)


def test_the_rig_location_switch_says_what_is_shown(on, browser):  # noqa: F811
    units(on)
    pg = open_page(browser, on, "/cad#settings/app/users/people", PLATFORM, [])
    switch = pg.locator("#s-users label.check", has_text="Rig location")
    switch.wait_for()
    assert switch.get_attribute("title").startswith("A rig tied to a person's device")      # a hub from before
    newer(pg, {}, [])
    pg.wait_for_function("[...document.querySelectorAll('#s-users label')].some((l) => l.title.includes(\"chief's car\"))")
    assert "a rig where a phone that left with it is" in switch.get_attribute("title")
    done(pg)


@pytest.mark.parametrize("away", ["#settings/app/dispatch", "#"])             # another section; out of Settings
def test_recent_checks_are_closed_and_read_again_at_the_next_visit(on, browser, away):  # noqa: F811
    me, asked = jordan(on), []
    pg = open_page(browser, on, f"/cad#settings/app/users/{me}", PLATFORM, [])
    checks_route(pg, asked)
    pg.locator("#s-recent summary").click()
    pg.locator("#s-recent tbody tr").first.wait_for()
    for hop in (away, f"#settings/app/users/{me}"):
        pg.evaluate("(h) => new Promise((done) => { addEventListener('hashchange', () => done(), {once: true}); "
                    "location.hash = h; })", hop)
    pg.locator("#s-recent summary").wait_for()
    assert pg.locator("#s-recent").get_attribute("open") is None and len(asked) == 1
    pg.locator("#s-recent summary").click()
    pg.locator("#s-recent tbody tr").first.wait_for()
    assert len(asked) == 2
    done(pg)
