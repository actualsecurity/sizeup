"""A person's line wherever the console lists people (#1438, static/who.js): name, unit, rank, qualifications, a chief by
name and number, on Responding, On duty, a notice's acknowledgements, Settings > Users and the profile menu. In headless
Chromium and Firefox against a real hub with made-up Access keys (skipped where Playwright isn't installed). Everyone,
every unit and every number is invented."""
from __future__ import annotations

from pathlib import Path

import pytest

from sizeup.cad.store import PERSON
from tests.test_access import hub, jwks, keys  # noqa: F401 - fixtures
from tests.test_cad import uid
from tests.test_console_responders import browser, open_page, site, titled  # noqa: F401  (fixtures)
from tests.test_reminders_ui import SHOTS
from tests.test_roles import CASEY, VAL
from tests.test_settings import post

LONG = "Jordan Maximilian Sample-Placeholderton the Third of Elsewhr"      # (60: the most)


def shot(pg, name: str, **kw):
    """Of a part only: the rest of the page shows the repo's own board and firehouses."""
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(Path(SHOTS) / f"{name}.png"), **kw)


def person(site, who, **kw):  # noqa: F811
    post(site.cad, "profiles", action="assign", id=int(site.ids[who]), **kw)


def crew(site, name="Jordan"):  # noqa: F811
    """Casey a chief on 9001, `name` (Jordan) a lieutenant on E99, Val with no unit."""
    for code, kind in (("E99", "engine"), ("9001", "chief")):
        post(site.cad, "units", action="add", code=code, unit={"kind": kind})
    titled(site)
    person(site, "Val", rank="", quals=[], company="")
    person(site, "Casey", primary_unit="9001", rank="chief", quals=["ecc"])
    person(site, "Jordan", primary_unit="E99", rank="lieutenant", quals=["ecc"])
    post(site.cad, "users", action="edit", id=int(site.ids["Casey"]), callsign="9001")      # (says the unit: once)
    if name != "Jordan":
        post(site.cad, "users", action="edit", id=int(site.ids["Jordan"]), name=name)


def lines(pg, rows):
    return sorted(" ".join(t.split()) for t in pg.locator(rows).all_inner_texts())


@pytest.mark.parametrize("width", [1600, 390])
def test_responding_and_on_duty_say_name_unit_rank_quals(browser, site, width):  # noqa: F811
    a = site.call()
    crew(site)
    for who in ("Casey", "Jordan", "Val"):
        site.answer(a, who)
        site.duty(who, place="st1")
    pg = open_page(browser, site, width=width, height=900)
    pg.click(f"#q-pending li[data-key='{a}']")
    box = "#coming-list" if width > 1100 else "#d-resp-list"
    pg.wait_for_selector(f"{box} .resp-who")
    pg.wait_for_selector("#duty-list .duty-row")
    assert lines(pg, f"{box} .resp-who") == ["Casey 9001", "Jordan E99 LT ECC", "Val"]
    duty = lines(pg, "#duty-list .duty-row")
    for got, want in zip(duty, ("Casey 9001", "Jordan E99 LT ECC", "Val")):
        assert got.startswith(f"{want} Sample Station"), duty
    chief = pg.locator(f"{box} .resp-who", has_text="Casey").get_attribute("title")
    assert "Chief · Engine Company Chauffeur" in chief
    assert "Chief · " in pg.locator("#duty-list .duty-who", has_text="Casey").get_attribute("title")
    if width > 1100:
        top, last = pg.locator("#coming").bounding_box(), pg.locator("#duty").bounding_box()
        shot(pg, "primary-unit-responders", clip={**top, "height": last["y"] + last["height"] - top["y"]})
    assert pg.errors == []
    pg.context.close()


def unit_whole(row) -> bool:
    """The unit is all inside its row's name cell: only the name shrinks."""
    return row.evaluate("""(n) => { const u = n.querySelector('.who-unit').getBoundingClientRect(),
        c = n.querySelector('.duty-who, .s-p-name').getBoundingClientRect();
        return u.width > 0 && u.left >= c.left - 1 && u.right <= c.right + 1; }""")


@pytest.mark.parametrize("width", [1600, 1101, 390])
@pytest.mark.parametrize("titles", [True, False])
def test_a_long_name_pushes_nothing_out_of_place(browser, site, width, titles):  # noqa: F811
    a = site.call()
    crew(site, LONG)
    if not titles:
        person(site, "Jordan", rank="", quals=[])
    site.answer(a, "Jordan")
    site.duty("Jordan", place="st1")
    pg = open_page(browser, site, email=CASEY, width=width, height=900)
    pg.click(f"#q-pending li[data-key='{a}']")
    pg.wait_for_selector("#duty-list .who-unit")
    assert pg.evaluate("[...document.querySelectorAll('#duty-list, #duty-list li')].every((n) => n.scrollWidth <= n.clientWidth)")
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert unit_whole(pg.locator("#duty-list .duty-row", has=pg.locator(".who-unit")))
    pg.evaluate("location.hash = '#settings/app/users/people'")
    row = pg.locator(f"#settings ol.users > li[data-id='{site.ids['Jordan']}']")
    row.wait_for()
    assert row.locator(".s-p-name .who-unit").inner_text() == "E99"
    assert "E99" in row.locator(".s-p-name").get_attribute("title")
    assert row.evaluate("(n) => n.scrollWidth <= n.clientWidth")
    assert unit_whole(row)
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert pg.errors == []
    pg.context.close()


def test_the_users_list_the_setting_and_the_profile_menu(browser, site):  # noqa: F811
    crew(site)
    pg = open_page(browser, site, email=CASEY, path="/cad#settings/app/users/people")
    row = lambda who: pg.locator(f"#settings ol.users > li[data-id='{site.ids[who]}']")  # noqa: E731
    row("Casey").wait_for()
    cell = lambda who, c: " ".join(row(who).locator(c).inner_text().split())  # noqa: E731
    assert (cell("Casey", ".s-p-name"), cell("Casey", ".s-p-call"), cell("Casey", ".s-p-title")) == ("Casey 9001", "", "")
    assert "Chief · " in row("Casey").locator(".s-p-name").get_attribute("title")
    assert cell("Jordan", ".s-p-name") == "Jordan E99" and cell("Jordan", ".s-p-title").startswith("LT ECC")
    assert cell("Val", ".s-p-name") == "Val"
    pg.click("#me .me-btn")
    assert pg.get_by_role("menu").get_by_text("Casey 9001", exact=True).is_visible()
    pg.keyboard.press("Escape")
    pg.evaluate(f"location.hash = '#settings/app/users/{site.ids['Val']}'")
    pick = pg.get_by_label("Primary unit")
    pick.select_option("E99")
    pg.wait_for_function("S.data.operators.some((o) => o.name === 'Val' && o.shown_unit === 'E99')")
    assert pick.input_value() == "E99"
    shot(pg, "primary-unit-setting", clip=pg.locator(".s-person-page").bounding_box())
    pick.select_option("")
    pg.wait_for_function("S.data.operators.some((o) => o.name === 'Val' && !o.primary_unit)")
    assert pg.errors == []
    pg.context.close()


def test_who_acknowledged_a_notice_and_a_different_callsign(browser, site):  # noqa: F811
    crew(site)
    a = site.cad.create({"type": "NOTIF", "address": "200 Example Ave", "operator": "JD"})["id"]
    for i, who in enumerate(("Casey", "Jordan"), 1):
        site.r.acknowledge(site.ids[who], f"phone-{who}", a, {"seq": i, "age_s": 0}, site.cad.store.notice(a))
    pg = open_page(browser, site, email=VAL)                       # (not yet seen by Val: listed with the calls)
    pg.click(f"#q-notice-new li[data-key='{a}']")
    pg.wait_for_selector("#d-acks:visible .d-ack")
    got = lines(pg, "#d-acks .d-ack")
    assert [t.rsplit(" ", 1)[0] for t in got] == ["Casey 9001", "Jordan E99 LT ECC"], got
    texts = pg.evaluate("""() => [
      Who.text({ name: "Jordan", callsign: "J7", primary_unit: "E99", rank: { short: "LT" }, quals: [] }),
      Who.text({ name: "Val", callsign: "e99", primary_unit: "E99" }),
      Who.text({ callsign: "J7" })]""")
    assert texts == ["Jordan E99 J7 LT", "Val E99", "J7"]
    assert pg.errors == []
    pg.context.close()


@pytest.mark.parametrize("width", [1280, 390])
def test_a_companys_rigs_are_picked_and_ordered_in_settings(browser, site, width):  # noqa: F811
    for code in ("E99", "E98", "L99"):
        post(site.cad, "units", action="add", code=code, unit={"kind": "engine"})
    cid = titled(site)
    pg = open_page(browser, site, email=CASEY, path="/cad#settings/app/users/titles", width=width, height=900)
    add = pg.get_by_label("Example Engine Co.: add rig")
    listed = lambda: [t.split()[0] for t in pg.locator(".s-co-rigs li .s-co-rig").all_inner_texts()]  # noqa: E731
    button = pg.get_by_role("button", name="Add rig to Example Engine Co.")
    for code in ("E98", "E99"):
        before = rigs_stored(site, cid)
        add.focus()
        add.select_option(code)                     # (arrow keys on a closed select fire change at each rig passed)
        pg.wait_for_timeout(300)
        assert rigs_stored(site, cid) == before
        button.click()
        pg.wait_for_selector(f".s-co-rigs .s-co-rig:text-is('{code}')")
    up = pg.get_by_role("button", name="Move E99 up")
    up.focus()
    pg.keyboard.press("Enter")
    pg.wait_for_function("document.querySelector('.s-co-rig')?.textContent === 'E99'")
    assert listed() == ["E99", "E98"]
    pg.wait_for_function("document.activeElement?.getAttribute('aria-label') === 'Move E99 down'")     # (with the rig)
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert pg.locator(".s-co-rigs").evaluate("(n) => n.scrollWidth <= n.clientWidth")
    if width > 1000:
        box = pg.locator("#s-users .s-card", has=pg.locator(".s-co-rigs")).bounding_box()
        shot(pg, "primary-unit-company-rigs", clip=box)
    pg.evaluate(f"location.hash = '#settings/app/users/{site.ids['Val']}'")       # Val is in that company
    pg.wait_for_selector(".s-unit")
    assert pg.inner_text(".s-unit") == "E99, from their company"
    assert pg.get_by_label("Chief car").count() == 1            # the only pick: the unit itself is said, not picked
    assert pg.locator("label", has=pg.locator(".s-unit")).inner_text().startswith("Primary unit")
    if width > 1000:
        shot(pg, "primary-unit-from-company", clip=pg.locator(".s-person-page .s-card").first.bounding_box())
    assert rigs_stored(site, cid) == ["E99", "E98"]
    assert pg.errors == []
    pg.context.close()


def test_a_rig_picked_outlives_the_last_saves_redraw(browser, site):  # noqa: F811
    for code in ("E99", "E98"):
        post(site.cad, "units", action="add", code=code, unit={"kind": "engine"})
    cid = titled(site)
    pg = open_page(browser, site, email=CASEY, path="/cad#settings/app/users/titles")
    add = pg.get_by_label("Example Engine Co.: add rig")
    button = pg.get_by_role("button", name="Add rig to Example Engine Co.")
    held = []
    pg.route("**/api/cad/settings/profiles", lambda r: held.append((r, r.fetch())))     # (saved, its answer held)
    add.select_option("E98")
    button.click()
    pg.wait_for_selector(".s-co-rigs .s-co-rig:text-is('E98')")       # drawn by the state's push, before the answer
    add.select_option("E99")
    pg.evaluate("window.before = document.querySelector('.s-co-rigs')")
    route, answer = held.pop()
    route.fulfill(response=answer)
    pg.unroute("**/api/cad/settings/profiles")
    pg.wait_for_function("document.querySelector('.s-co-rigs') !== window.before")      # the answer's redraw
    assert add.input_value() == "E99"
    button.click()
    pg.wait_for_selector(".s-co-rigs .s-co-rig:text-is('E99')", timeout=10000)
    assert rigs_stored(site, cid) == ["E98", "E99"]
    assert pg.errors == []
    pg.context.close()


def test_a_rig_saved_late_leaves_the_focus_where_the_person_put_it(browser, site):  # noqa: F811
    for code in ("E99", "E98"):
        post(site.cad, "units", action="add", code=code, unit={"kind": "engine"})
    titled(site)
    pg = open_page(browser, site, email=CASEY, path="/cad#settings/app/users/titles")
    add = pg.get_by_label("Example Engine Co.: add rig")
    held = []
    pg.route("**/api/cad/settings/profiles", lambda r: held.append((r, r.fetch())))
    add.select_option("E98")
    pg.get_by_role("button", name="Add rig to Example Engine Co.").click()
    pg.wait_for_selector(".s-co-rigs .s-co-rig:text-is('E98')")
    add.focus()                                             # on to the next one while the first is being saved
    pg.evaluate("window.before = document.querySelector('.s-co-rigs')")
    route, answer = held.pop()
    route.fulfill(response=answer)
    pg.wait_for_function("document.querySelector('.s-co-rigs') !== window.before")
    pg.wait_for_timeout(200)
    assert pg.evaluate("document.activeElement.getAttribute('aria-label')") == "Example Engine Co.: add rig"
    assert pg.errors == []
    pg.context.close()


@pytest.mark.parametrize("then", ["Shift", "another button"])
def test_a_rig_moved_late_gives_the_focus_back_where_the_person_is(browser, site, then):  # noqa: F811
    for code in ("E99", "E98", "L99"):
        post(site.cad, "units", action="add", code=code, unit={"kind": "engine"})
    cid = titled(site)
    for code in ("E99", "E98", "L99"):
        post(site.cad, "profiles", list="companies", action="add_rig", id=cid, rig=code)
    pg = open_page(browser, site, email=CASEY, path="/cad#settings/app/users/titles")
    order = lambda: pg.locator(".s-co-rigs .s-co-rig").all_inner_texts()  # noqa: E731
    up = pg.get_by_role("button", name="Move L99 up")
    held = []
    pg.route("**/api/cad/settings/profiles", lambda r: held.append((r, r.fetch())))
    up.focus()
    pg.keyboard.press("Enter")
    pg.wait_for_function("document.querySelectorAll('.s-co-rigs .s-co-rig')[1]?.textContent === 'L99'")     # (the push)
    assert order() == ["E99", "L99", "E98"]
    if then == "Shift":
        pg.keyboard.press("Shift")
        want = "Move L99 up"
    else:
        want = "Remove E98 from Example Engine Co."
        pg.get_by_role("button", name=want).focus()
    pg.evaluate("window.before = document.querySelector('.s-co-rigs')")
    route, answer = held.pop()
    route.fulfill(response=answer)
    pg.wait_for_function("document.querySelector('.s-co-rigs') !== window.before")
    pg.wait_for_timeout(200)
    assert pg.evaluate("document.activeElement.getAttribute('aria-label')") == want
    assert pg.errors == []
    pg.context.close()


def rigs_stored(site, cid):  # noqa: F811
    return next(c for c in site.cad.settings.profile_lists()["companies"] if c["id"] == cid)["rigs"]


def test_a_rig_out_of_service_moves_what_is_served_with_nothing_written_for_anyone(site):  # noqa: F811
    for code in ("E99", "E98"):
        post(site.cad, "units", action="add", code=code, unit={"kind": "engine"})
    cid = titled(site)                                                  # Val is in that company
    for code in ("E99", "E98"):
        post(site.cad, "profiles", action="add_rig", list="companies", id=cid, rig=code)
    a = site.cad.create({"type": "NOTIF", "address": "200 Example Ave", "operator": "JD"})["id"]
    site.r.acknowledge(site.ids["Val"], "phone-Val", a, {"seq": 1, "age_s": 0}, site.cad.store.notice(a))
    site.duty("Val")
    unit = lambda: (site.cad.state()["notice_acks"][str(a)][0]["primary_unit"],  # noqa: E731
                    site.read()["duty"][0]["primary_unit"])
    assert unit() == ("E99", "E99")
    audit = len(site.cad.settings.audit_log("users"))
    site.cad.store.set_unit_status(uid(site.cad, "E99"), "OS", "Casey", by=PERSON)
    assert unit() == ("E98", "E98") and len(site.cad.settings.audit_log("users")) == audit
