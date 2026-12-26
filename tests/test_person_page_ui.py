"""Settings > Users: the list and a page per person (#1305, static/settings.js).

In headless Chromium against a real WebServer and CAD (skipped where Playwright isn't installed). Every person, phone and
address here is invented. SIZEUP_SHOTS=<dir> saves screenshots."""
import json
import time

import pytest

from tests.test_reminders_ui import SHOTS, site  # noqa: F401 - the module's fixture
from tests.test_roles_ui import APP, PLATFORM, VIEWER, who

CASEY, JORDAN, RIVA, NEW = "casey@example.org", "jordan@example.org", "riva@example.org", "new.person@example.org"


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright")
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch(args=["--disable-audio-output"])
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no Chromium for Playwright: {str(e).splitlines()[0]}")
        yield b
        b.close()


def phone(did, name, email, **kw):
    now = time.time()
    return {"id": did, "email": email, "name": name, "platform": "ios", "app_version": "1.4.0", "created": now - 9999,
            "last_seen": now - 300, "revoked_at": None, "revoked_why": "", "active": True, "ends_at": now + 30 * 86400,
            "ended": False, "rig": False, **kw}


def people(site):
    c = site.cad
    for name, email, role, callsign in (("Casey Sample", CASEY, "platform_admin", "C-1"),
                                        ("Jordan Example", JORDAN, "dispatcher", "C-2"),
                                        ("Riva Placeholder", RIVA, "viewer", ""), (NEW, NEW, "viewer", "")):
        c.settings_post("users", {"action": "add", "name": name, "email": email, "role": role, "callsign": callsign})
    return {r["email"]: r["id"] for r in c.settings.operators()}


def tie(site, oid, unit="E61"):
    site.cad.settings.post("rig_location", {"action": "set", "key": "on", "value": True, "operator": "JD"})
    site.cad.settings.post("rig_location", {"action": "tie", "id": oid, "unit": unit, "operator": "JD"})


def open_page(browser, site, path, who_, devices=None, width=1400, app_signin=True, seen=None):
    """devices: what GET /api/cad/devices answers (a list: all, for an admin; one's own otherwise), and it is changed by
    a revoke. seen: activity's "seen"."""
    w = {**who_, "app_signin": app_signin}
    ctx = browser.new_context(viewport={"width": width, "height": 900}, color_scheme="dark",
                              has_touch=width < 600, is_mobile=width < 600)
    pg = ctx.new_page()
    pg.set_default_timeout(15000)
    pg.route(lambda url: not url.startswith(site.base), lambda route: route.abort())
    pg.errors, pg.revoked, pg.asked = [], [], []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("request", lambda r: pg.asked.append(r.url))

    def answer(route, body, status=200):
        route.fulfill(status=status, body=json.dumps(body), content_type="application/json")

    everyone = w["may"] in ("platform_admin", "app_admin")

    def devs(route):
        if route.request.method == "POST":
            pg.revoked.append(route.request.post_data_json["id"])
            for d in devices or []:
                if d["id"] == pg.revoked[-1]:
                    d.update(active=False, revoked_at=time.time())
            return answer(route, {"ok": True})
        rows = [d for d in devices or [] if everyone or d["email"] == w["email"]]
        answer(route, {"devices": rows, "max": 3, "all": everyone})

    def activity(route):
        now = time.time()
        email = w["email"]
        if "email=" in route.request.url:
            email = route.request.url.split("email=")[1].split("&")[0].replace("%40", "@") or w["email"]
        mine = [s for s in seen or [] if w["may"] == "platform_admin" or s["email"] == w["email"]]
        rows = [{"at": now - 600 * i, "email": email, "name": "", "kind": "action", "summary": f"Changed a sample setting {i}",
                 "route": "/api/cad/settings/dispatch", "ok": True, "ip": "192.0.2.7", "ua": "Sample Browser"} for i in range(1, 4)]
        answer(route, {"rows": rows, "seen": mine, "all": w["may"] == "platform_admin", "email": email})

    pg.route(site.base + "/api/cad/whoami", lambda r: answer(r, w))
    pg.route(site.base + "/api/cad/devices", devs)
    pg.route(lambda url: url.startswith(site.base + "/api/cad/activity"), activity)
    pg.add_init_script("try { localStorage.setItem('sizeup.cad.operator', 'JD'); } catch (e) {}")
    pg.goto(site.base + path)
    pg.wait_for_function("typeof S !== 'undefined' && S.data && !S.loading && cad.who")
    return pg


def shot(pg, name):
    if SHOTS:
        pg.screenshot(path=f"{SHOTS}/{name}.png", full_page=True)


def seen_rows():
    now = time.time()
    return [{"email": CASEY, "name": "Casey Sample", "last_seen": now - 120, "last_ip": "192.0.2.10", "last_ua": "Sample"},
            {"email": JORDAN, "name": "Jordan Example", "last_seen": now - 7200, "last_ip": "192.0.2.11", "last_ua": "Sample"}]


def sample_phones():
    return [phone("dv0000000000000001", "Jordan's iPhone", JORDAN, alerts="ok", rig=True),
            phone("dv0000000000000002", "Jordan's old iPhone", JORDAN, alerts="none", last_seen=time.time() - 90000),
            phone("dv0000000000000003", "Casey's iPhone", CASEY, alerts="denied"),
            phone("dv0000000000000004", "Spare iPad", "gone@example.org", alerts="failing")]


def row(pg, text):
    return pg.locator("#settings ol.users > li", has_text=text)


def test_the_list_is_one_line_a_person_with_no_fields_or_addresses(site, browser):  # noqa: F811
    ids = people(site)
    tie(site, ids[JORDAN])
    pg = open_page(browser, site, "/cad#settings/app/users/people", PLATFORM, sample_phones(), seen=seen_rows())
    pg.wait_for_function("document.querySelector('#settings ol.users .s-p-phones').textContent")
    shot(pg, "users-list-desktop")
    lines = pg.locator("#settings ol.users > li")
    assert lines.count() == 4 and NEW in lines.first.inner_text() and "new" in lines.first.inner_text()
    assert lines.locator("input, select, button").count() == 0
    heights = lines.evaluate_all("els => els.map((e) => e.getBoundingClientRect().height)")
    assert max(heights) - min(heights) < 2 and max(heights) < 60, heights           # (none wraps)
    text = row(pg, "Jordan Example").inner_text()
    for want in ("C-2", "Dispatcher", "Rig E61", "2 phones", "Seen 5 min ago"):
        assert want in text, (want, text)
    assert "No phone" in row(pg, "Riva Placeholder").inner_text()
    assert "192.0.2" not in pg.inner_text("#s-users")
    orphans = pg.inner_text("#s-devices")          # a phone whose sign-in is nobody listed
    assert "Spare iPad" in orphans and "gone@example.org" in orphans and "Jordan" not in orphans
    assert pg.errors == []
    pg.context.close()


def test_a_row_opens_by_keyboard_and_back_and_reload_work(site, browser):  # noqa: F811
    ids = people(site)
    pg = open_page(browser, site, "/cad#settings/app/users/people", PLATFORM, sample_phones(), seen=seen_rows())
    row(pg, "Jordan Example").locator("a").focus()
    pg.keyboard.press("Enter")
    pg.wait_for_function(f"location.hash === '#settings/app/users/{ids[JORDAN]}'")
    pg.wait_for_selector("#s-phones li.s-phone")
    assert pg.input_value("#s-users input[aria-label=Name]") == "Jordan Example"
    pg.reload()
    pg.wait_for_selector("#s-phones li.s-phone")
    assert pg.input_value("#s-users input[aria-label=Email]") == JORDAN
    pg.go_back()
    pg.wait_for_selector("#settings ol.users > li")
    pg.evaluate("location.hash = '#settings/app/users/99999'")
    pg.wait_for_selector("text=No such person")
    pg.evaluate("location.hash = '#settings/app/users/activity'")
    pg.wait_for_selector("#s-activity")
    assert pg.errors == []
    pg.context.close()


def test_a_person_page_shows_their_phones_rig_and_activity(site, browser):  # noqa: F811
    ids = people(site)
    tie(site, ids[JORDAN])
    with site.cad.store.tx() as db:
        db.execute("UPDATE operators SET rig_phone = 'dv0000000000000001' WHERE id = ?", (ids[JORDAN],))
    pg = open_page(browser, site, f"/cad#settings/app/users/{ids[JORDAN]}", PLATFORM, sample_phones(), seen=seen_rows())
    pg.wait_for_selector("#s-person-act li.s-act-row")
    pg.wait_for_selector("#s-phones li.s-phone")
    shot(pg, "users-person-desktop")
    phones = pg.inner_text("#s-phones")
    for want in ("Jordan's iPhone", "ios 1.4.0", "Seen 5 min ago", "Ends ", "Alerts set up", "Alerts not set up", "Rig phone"):
        assert want in phones, (want, phones)
    assert "Casey's" not in phones
    assert pg.inner_text("#s-rig-line") == "Rig phone: Jordan's iPhone"
    act = pg.inner_text("#s-person-act")
    assert "from 192.0.2.11" in act and "Changed a sample setting" in act
    pg.click("#s-person-act button:has-text('All activity')")
    pg.wait_for_selector("#s-activity")
    assert pg.evaluate("S.actEmail") == JORDAN
    assert pg.errors == []
    pg.context.close()


def test_rig_wording_with_and_without_a_phone_signed_in(site, browser):  # noqa: F811
    ids = people(site)
    tie(site, ids[RIVA], "E60")
    for devices, want in (([], "No phone signed in"),
                          ([phone("dv0000000000000009", "Riva's iPhone", RIVA)],
                           "Their phone isn't chosen for this rig yet. It is chosen on the phone.")):
        pg = open_page(browser, site, f"/cad#settings/app/users/{ids[RIVA]}", APP, devices)
        pg.wait_for_function("(w) => document.querySelector('#s-rig-line')?.textContent === w", arg=want)
        assert pg.locator("#s-users button:has-text('Clear phone')").count() == 0
        assert pg.locator("#s-users button:has-text('Choose')").count() == 0
        assert pg.errors == []
        pg.context.close()
    with site.cad.store.tx() as db:
        db.execute("UPDATE operators SET rig_phone = 'dv0000000000000009' WHERE id = ?", (ids[RIVA],))
    site.cad.store.rev += 1
    pg = open_page(browser, site, f"/cad#settings/app/users/{ids[RIVA]}", APP, [phone("dv0000000000000009", "Riva's iPhone", RIVA, rig=True)])
    pg.wait_for_function("document.querySelector('#s-rig-line')?.textContent === \"Rig phone: Riva's iPhone\"")
    pg.click("#s-users button:has-text('Clear phone')")
    pg.wait_for_function("!document.querySelector('#s-rig-line').textContent.startsWith('Rig phone:')")
    assert not site.cad.settings.rig_page()["phones"]
    pg.context.close()


def test_edits_are_saved_and_a_refused_one_leaves_the_saved_value(site, browser):  # noqa: F811
    ids = people(site)
    pg = open_page(browser, site, f"/cad#settings/app/users/{ids[JORDAN]}", PLATFORM, [])
    name = "#s-users input[aria-label=Name]"
    pg.fill("#s-users input[aria-label=Callsign]", "C-9")
    pg.press("#s-users input[aria-label=Callsign]", "Tab")
    pg.wait_for_function(f"S.data.operators.find((o) => o.id === {ids[JORDAN]}).callsign === 'C-9'")
    pg.select_option("#s-users select[aria-label=Role]", "app_admin")
    pg.wait_for_function(f"S.data.operators.find((o) => o.id === {ids[JORDAN]}).role === 'app_admin'")
    pg.fill(name, "Casey Sample")                       # taken: refused
    pg.press(name, "Enter")
    pg.wait_for_function("document.querySelector('#s-msg').textContent.includes('already')")
    assert pg.input_value(name) == "Jordan Example"
    pg.fill(name, "")
    pg.press(name, "Tab")
    assert pg.input_value(name) == "Jordan Example"
    pg.click("#s-users button:has-text('Deactivate')")
    pg.wait_for_selector("#s-users button:has-text('Activate')")
    # another admin's change shows without a reload
    site.cad.settings_post("users", {"action": "edit", "id": ids[JORDAN], "callsign": "C-7"})
    pg.wait_for_function("document.querySelector('#s-users input[aria-label=Callsign]').value === 'C-7'", timeout=30000)
    assert pg.errors == []
    pg.context.close()


def test_add_opens_the_new_person(site, browser):  # noqa: F811
    people(site)
    pg = open_page(browser, site, "/cad#settings/app/users/people", PLATFORM, [])
    pg.fill("#s-users form.s-add input[aria-label=Name]", "Robin Sample")
    pg.click("#s-users form.s-add button")
    pg.wait_for_function("/#settings\\/app\\/users\\/\\d+$/.test(location.hash)")
    assert pg.input_value("#s-users input[aria-label=Name]") == "Robin Sample"
    assert pg.errors == []
    pg.context.close()


def test_add_opens_the_new_person_while_the_settings_are_being_read(site, browser):  # noqa: F811
    people(site)
    pg = open_page(browser, site, "/cad#settings/app/users/people", PLATFORM, [])
    pg.wait_for_selector("#s-users form.s-add")
    pg.wait_for_function("!S.loading")
    held = []

    def hold(route):                        # the first read answers as things were before the save, and only after it
        if route.request.method == "GET" and not held:
            held.append((route, route.fetch()))
        else:
            route.continue_()
    pg.route("**/api/cad/settings", hold)
    pg.evaluate("void sLoad()")
    for _ in range(100):
        if held:
            break
        pg.wait_for_timeout(50)
    pg.fill("#s-users form.s-add input[aria-label=Name]", "Robin Sample")
    with pg.expect_response("**/api/cad/settings/users"):
        pg.click("#s-users form.s-add button")
    pg.wait_for_timeout(200)
    held[0][0].fulfill(response=held[0][1])
    pg.wait_for_function("/#settings\\/app\\/users\\/\\d+$/.test(location.hash)", timeout=10000)
    assert pg.input_value("#s-users input[aria-label=Name]") == "Robin Sample"
    assert pg.errors == []
    pg.context.close()


def test_revoke_posts_the_phone_and_reads_again(site, browser):  # noqa: F811
    ids = people(site)
    pg = open_page(browser, site, f"/cad#settings/app/users/{ids[JORDAN]}", APP, sample_phones())
    pg.wait_for_selector("#s-phones li.s-phone")
    pg.locator("#s-phones li.s-phone", has_text="Jordan's old iPhone").locator("button:has-text('Revoke')").click()
    pg.locator("[role=alertdialog] button:has-text('Revoke')").click()
    pg.wait_for_selector("#s-phones .chip:has-text('revoked just now')")
    assert pg.revoked == ["dv0000000000000002"]
    pg.context.close()


def test_an_app_admin_cannot_change_a_platform_admins_page(site, browser):  # noqa: F811
    ids = people(site)
    pg = open_page(browser, site, f"/cad#settings/app/users/{ids[CASEY]}", APP, sample_phones(), seen=seen_rows())
    pg.wait_for_selector("#s-phones li.s-phone")
    pg.wait_for_function("[...document.querySelectorAll('.s-person-page input')].every((n) => n.disabled)")
    page = pg.locator(".s-person-page")
    assert page.locator("input:not([disabled]), select:not([disabled]), button:not([disabled]):not(.ro-ok):not(.help)").count() == 0
    assert page.locator("button:has-text('Revoke')").count() == 0
    assert pg.locator("#s-users button:has-text('Deactivate')").is_disabled()
    assert not pg.is_visible("#s-person-act")           # someone else's activity: a platform admin's
    assert not [u for u in pg.asked if "activity?email=casey" in u]
    assert pg.errors == []
    pg.context.close()


def test_an_app_admin_is_offered_no_platform_admin_role(site, browser):  # noqa: F811
    ids = people(site)
    pg = open_page(browser, site, f"/cad#settings/app/users/{ids[JORDAN]}", APP, [])
    opts = pg.locator("#s-users select[aria-label=Role] option").evaluate_all("els => els.map((e) => e.value)")
    assert opts == ["app_admin", "dispatcher", "viewer"]
    add = open_page(browser, site, "/cad#settings/app/users/people", APP, [])
    assert add.locator("#s-users form.s-add select option").evaluate_all("els => els.map((e) => e.value)") == opts
    pg.context.close()
    add.context.close()


def test_anyone_else_sees_only_their_own_phones_and_can_revoke_them(site, browser):  # noqa: F811
    ids = people(site)
    mine = who("viewer", "read", email=RIVA)
    devices = sample_phones() + [phone("dv0000000000000009", "Riva's iPhone", RIVA)]
    pg = open_page(browser, site, f"/cad#settings/app/users/{ids[RIVA]}", mine, devices)
    pg.wait_for_selector("#s-phones li.s-phone")
    assert pg.locator("#s-phones button:has-text('Revoke')").is_enabled()
    pg.evaluate(f"location.hash = '#settings/app/users/{ids[JORDAN]}'")
    pg.wait_for_function("document.querySelector('#s-users input[aria-label=Name]')?.value === 'Jordan Example'")
    assert not pg.is_visible("#s-phones") and not pg.is_visible("#s-person-act")
    assert pg.locator("#s-users input[aria-label=Name]").is_disabled()
    pg.evaluate("location.hash = '#settings/app/users/people'")
    pg.wait_for_selector("#settings ol.users > li")
    assert row(pg, "Jordan Example").locator(".s-p-phones").inner_text() == ""
    assert not pg.is_visible("#s-devices")
    assert pg.errors == []
    pg.context.close()


def test_without_the_apps_sign_in_no_phones_are_asked_for(site, browser):  # noqa: F811
    ids = people(site)
    pg = open_page(browser, site, f"/cad#settings/app/users/{ids[JORDAN]}", VIEWER, sample_phones(), app_signin=False)
    assert not pg.is_visible("#s-phones") and not [u for u in pg.asked if u.endswith("/api/cad/devices")]
    pg.context.close()


def test_a_phones_name_is_text_and_a_session_that_ended_says_so(site, browser):  # noqa: F811
    ids = people(site)
    evil = "<img src=x onerror=alert(2)>"
    pg = open_page(browser, site, f"/cad#settings/app/users/{ids[JORDAN]}", PLATFORM,
                   [phone("dv0000000000000004", evil, JORDAN, ended=True, ends_at=0)])
    pg.wait_for_selector("#s-phones li.s-phone")
    text = pg.inner_text("#s-phones")
    assert evil in text and "ended" in text and "Ends " not in text and "0 signed in" in text
    assert pg.locator("#s-phones img").count() == 0 and pg.locator("#s-phones button:has-text('Revoke')").count() == 1
    pg.context.close()


@pytest.mark.parametrize("path,name", [("people", "users-list-narrow"), ("person", "users-person-narrow")])
def test_a_narrow_screen_has_no_sideways_scroll_and_large_targets(site, browser, path, name):  # noqa: F811
    ids = people(site)
    tie(site, ids[JORDAN])
    with site.cad.store.tx() as db:
        db.execute("UPDATE operators SET rig_phone = 'dv0000000000000001' WHERE id = ?", (ids[JORDAN],))
    hash_ = "people" if path == "people" else ids[JORDAN]
    pg = open_page(browser, site, f"/cad#settings/app/users/{hash_}", PLATFORM, sample_phones(), width=390, seen=seen_rows())
    pg.wait_for_selector("#settings ol.users > li" if path == "people" else "#s-phones li.s-phone")
    pg.wait_for_timeout(300)
    shot(pg, name)
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
    small = pg.evaluate("""() => [...document.querySelectorAll(
        '#s-users a, #s-users button:not(.help), #s-users select, #s-users input[type=text]')].filter((n) => n.offsetParent && n.getBoundingClientRect().height < 43).map((n) => n.outerHTML)""")
    assert small == []
    pg.context.close()


@pytest.mark.parametrize("then", ["keeps typing", "only leaves"])
def test_a_refusal_in_flight_keeps_what_is_typed_in_the_next_field(site, browser, then):  # noqa: F811
    ids = people(site)
    pg = open_page(browser, site, f"/cad#settings/app/users/{ids[JORDAN]}", PLATFORM, [])
    held = []
    pg.route(site.base + "/api/cad/settings/users", lambda route: held.append(route))
    name, call = "#s-users input[aria-label=Name]", "#s-users input[aria-label=Callsign]"
    pg.fill(name, "Casey Sample")                       # taken: refused
    pg.press(name, "Tab")                               # (to Email)
    pg.click(call)
    pg.fill(call, "C-55")
    pg.wait_for_timeout(200)
    held.pop().continue_()
    pg.wait_for_function("document.querySelector('#s-msg').textContent.includes('already')")
    pg.wait_for_timeout(300)
    assert pg.input_value(name) == "Jordan Example" and pg.input_value(call) == "C-55"
    assert pg.evaluate("document.activeElement.getAttribute('aria-label')") == "Callsign"
    assert not held                                     # (nothing redrawn: the half-typed callsign isn't sent)
    pg.unroute(site.base + "/api/cad/settings/users")
    if then == "keeps typing":
        pg.keyboard.press("End")
        pg.keyboard.type("5")
    pg.keyboard.press("Tab")
    want = "C-555" if then == "keeps typing" else "C-55"
    pg.wait_for_function(f"S.data.operators.find((o) => o.id === {ids[JORDAN]}).callsign === '{want}'")
    assert pg.input_value(call) == want and pg.input_value(name) == "Jordan Example"
    # back to the old name while the page may not have been redrawn: still sent
    for value in ("Jordan Sample", "Jordan Example"):
        pg.fill(name, value)
        pg.press(name, "Enter")
        pg.wait_for_function(f"S.data.operators.find((o) => o.id === {ids[JORDAN]}).name === '{value}'")
    assert pg.errors == []
    pg.context.close()


def test_the_list_says_who_has_no_phone_set_up_for_alerts(site, browser):  # noqa: F811
    people(site)
    phones = sample_phones() + [phone("dv0000000000000009", "Riva's iPhone", RIVA, alerts="denied")]
    pg = open_page(browser, site, "/cad#settings/app/users/people", PLATFORM, phones)
    pg.wait_for_function("document.querySelector('#settings ol.users .s-p-phones').textContent")
    said = pg.locator("#settings ol.users .s-p-alerts:visible")
    assert said.count() == 2                            # Casey and Riva: Jordan has one set up, the new one no phone
    assert row(pg, "Riva Placeholder").locator(".s-p-alerts").is_visible()
    assert row(pg, "Casey Sample").locator(".s-p-alerts").is_visible()
    shot(pg, "users-list-desktop")
    pg.context.close()
    off = [{k: v for k, v in d.items() if k != "alerts"} for d in phones]       # push off: nothing said
    pg = open_page(browser, site, "/cad#settings/app/users/people", PLATFORM, off)
    pg.wait_for_function("document.querySelector('#settings ol.users .s-p-phones').textContent")
    assert pg.locator("#settings ol.users .s-p-alerts:visible").count() == 0
    pg.context.close()
