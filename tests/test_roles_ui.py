"""The tiers on the page (static/cad.js canDo, settings.js): an app admin sees no platform-only control. Cosmetic: the
server is the check (tests/test_roles_tiers.py), this only shows it.

In headless Chromium against a real WebServer and CAD (skipped where Playwright isn't installed). The signed-in person
is the page's own whoami, made up; the people in the list are invented."""
import pytest

from tests.test_reminders_ui import browser, page, site  # noqa: F401 - the module's fixtures


def who(role, tier, **kw):
    return {"source": "access", "email": f"{role}@example.org", "name": role, "callsign": "", "role": role, "may": role,
            "tier": tier, "admin": role == "platform_admin", "enforced": True, "active": True, "bootstrap": False,
            "admins": ["Casey"], **kw}


APP = who("app_admin", "app")
PLATFORM = who("platform_admin", "platform")
DISPATCH = who("dispatcher", "dispatch")
VIEWER = who("viewer", "read")


def people(site):
    c = site.cad
    c.settings_post("users", {"action": "add", "name": "Casey", "email": "casey@example.org", "role": "platform_admin"})
    c.settings_post("users", {"action": "add", "name": "Jordan", "email": "jordan@example.org", "role": "dispatcher"})


def test_canDo_reads_the_new_roles(site, browser):  # noqa: F811
    want = {"platform_admin": [True, True, True, True, True], "app_admin": [True, True, False, True, True],
            "dispatcher": [True, False, False, False, True], "viewer": [False, False, False, False, True]}
    for w in (PLATFORM, APP, DISPATCH, VIEWER):
        pg = page(browser, site, who=w)
        got = pg.evaluate("['dispatch', 'app', 'platform', 'admin', 'active'].map((n) => canDo(n))")
        # "admin" is the old name of the app level
        assert got == [want[w["role"]][0], want[w["role"]][1], want[w["role"]][2], want[w["role"]][1], want[w["role"]][4]], (w["role"], got)
        pg.context.close()


def test_an_app_admin_is_offered_no_platform_admin_and_cant_touch_one(site, browser):  # noqa: F811
    people(site)
    pg = page(browser, site, path="/cad#settings/users", who=APP)
    pg.wait_for_selector("#settings form.s-add select")
    add = pg.eval_on_selector_all("#settings form.s-add select option", "els => els.map((e) => e.value)")
    assert add == ["app_admin", "dispatcher", "viewer"]
    pg.wait_for_function("document.querySelectorAll('#settings ol.users > li').length >= 2")
    casey = pg.locator("#settings ol.users > li[data-tier=platform]")             # (a name is an input's value, not text)
    jordan = pg.locator("#settings ol.users > li:not([data-tier])")
    assert casey.count() == 1 and jordan.count() == 1
    pg.wait_for_function("[...document.querySelectorAll('#settings ol.users > li[data-tier=platform] input')].every((n) => n.disabled)")
    assert casey.locator("input:not([disabled]), select:not([disabled]), button:not([disabled]):not(.ro-ok)").count() == 0
    assert jordan.locator("input:not([disabled])").count() > 0                           # the others are hers to edit
    assert jordan.locator("select option").evaluate_all("els => els.map((e) => e.value)") == ["app_admin", "dispatcher", "viewer"]
    # a platform admin's row shows its own role in the picker, so it reads true (but is locked)
    assert "platform_admin" in casey.locator("select option").evaluate_all("els => els.map((e) => e.value)")
    assert pg.errors == []
    pg.context.close()


def test_a_platform_admin_is_offered_every_role_and_edits_every_row(site, browser):  # noqa: F811
    people(site)
    pg = page(browser, site, path="/cad#settings/users", who=PLATFORM)
    pg.wait_for_selector("#settings form.s-add select")
    add = pg.eval_on_selector_all("#settings form.s-add select option", "els => els.map((e) => e.value)")
    assert add == ["platform_admin", "app_admin", "dispatcher", "viewer"]
    pg.wait_for_function("document.querySelectorAll('#settings ol.users > li').length >= 2")
    casey = pg.locator("#settings ol.users > li[data-tier=platform]")
    assert casey.count() == 1 and casey.locator("input:not([disabled])").count() > 0
    assert pg.errors == []
    pg.context.close()


def test_the_import_is_platform_only_on_the_page(site, browser):  # noqa: F811
    sel = '#settings input[type=file][aria-label="Settings file to import"]'
    pg = page(browser, site, path="/cad#settings/platform/access", who=PLATFORM)
    pg.wait_for_selector(sel)
    pg.wait_for_function(f"document.querySelector('{sel}').disabled === false")
    assert pg.errors == []
    pg.context.close()
    # an app admin has no Platform group: its hash (old or new) is the first App tab, and the import is nowhere
    for h in ("platform/access", "system", "platform"):
        pg = page(browser, site, path=f"/cad#settings/{h}", who=APP)
        pg.wait_for_function("() => S.data && !S.loading")
        assert pg.evaluate("location.hash") == ("#settings/app/console/general" if h == "system" else "#settings/app/lists"), h
        assert not pg.is_visible(sel)                 # (a panel drawn before whoami answered stays out of sight)
        assert pg.errors == []
        pg.context.close()


def test_an_app_admin_sees_the_app_group_only_and_the_channel_names_not_the_engines(site, browser):  # noqa: F811
    pg = page(browser, site, path="/cad#settings/app/radio/channels", who=APP)
    pg.wait_for_function("() => S.data && !S.loading")
    groups = pg.evaluate("[...document.querySelectorAll('#s-sections > li.s-grp')].filter((l) => !l.hidden).map((l) => l.textContent)")
    assert groups == ["App"]
    assert pg.evaluate("[...document.querySelectorAll('#s-sections > li[data-g=platform]')].every((l) => l.hidden)")
    assert pg.evaluate("document.querySelector('#settings-radio-controls').dataset.part") == "names"
    for h in ("platform/stt/channels", "radios/stt", "station/workers", "data"):
        pg.evaluate("(h) => { location.hash = '#settings/app/units'; }", h)
        pg.wait_for_function("location.hash === '#settings/app/units'")
        pg.evaluate("(h) => { location.hash = '#settings/' + h; }", h)
        pg.wait_for_function("location.hash === '#settings/app/lists'")
    assert pg.errors == []
    pg.context.close()
