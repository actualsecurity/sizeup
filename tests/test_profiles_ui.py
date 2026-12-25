"""Member profiles on the page (#1273): Settings > Users > Companies and titles, and the profile menu's My profile. In
headless Chromium against a real WebServer and CAD (skipped where Playwright isn't installed, as on CI). Invented data."""
import json

import pytest

from sizeup.cad import mapview
from tests.test_reminders_ui import page, shot, site  # noqa: F401  (fixtures)

WHO = {"source": "access", "email": "casey@example.org", "name": "Casey", "callsign": "", "role": "platform_admin",
       "may": "platform_admin", "enforced": True, "active": True, "admins": ["Casey"], "bootstrap": False, "profile": True}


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


@pytest.fixture
def on(site, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mapview, "load_firehouses", lambda *a: [{"id": "example-1", "name": "Example Firehouse 1",
                                                                  "ll": [20.0, 10.0]}])
    site.cad.profiles = True
    site.cad.settings_post("users", {"action": "add", "name": "Jordan Sample", "email": "jordan@example.org"})
    return site


def test_an_admin_adds_a_company_and_gives_a_title(on, browser):
    pg = page(browser, on, path="/cad#settings/app/users/titles", who=WHO)
    form = pg.locator("#settings form.s-add").first
    form.locator("input").fill("Example Engine Co.")
    form.locator("select").select_option("example-1")
    form.locator("button").click()
    company = pg.get_by_label("Jordan Sample: company")
    company.select_option(label="Example Engine Co.")
    pg.get_by_label("Jordan Sample: rank").select_option("lieutenant")
    pg.get_by_role("button", name="Officer", exact=True).click()           # the suggestion, confirmed
    pg.wait_for_function("S.data.profiles.people.some((p) => p.app_role === 'officer')")
    pg.get_by_label("Jordan Sample: Engine Company Chauffeur").check()      # no suggestion: already higher
    pg.wait_for_function("S.data.profiles.people.some((p) => p.quals.includes('ecc'))")
    assert pg.get_by_role("alertdialog").count() == 0
    shot(pg, "titles")
    assert pg.errors == []
    pg.context.close()


def test_my_profile_picks_a_company(on, browser):
    mine = {"company": "", "rank": {"id": "captain", "short": "CPT", "name": "Captain"}, "quals": [], "app_role": "firefighter",
            "companies": [{"id": "example", "name": "Example Engine Co.", "home": "Example Firehouse 1"}]}
    sent = []
    pg = page(browser, on, who=WHO)

    def profile(route):
        if route.request.method == "POST":
            sent.append(route.request.post_data_json)
            mine["company"] = sent[-1]["company"]
        route.fulfill(status=200, body=json.dumps(mine), content_type="application/json")

    pg.route(on.base + "/api/cad/profile", profile)
    pg.locator("#me .me-btn").click()
    pg.get_by_role("menuitem", name="My profile").click()
    dialog = pg.get_by_role("dialog", name="My profile")
    dialog.locator("select").select_option("example")
    dialog.get_by_text("Firehouse: Example Firehouse 1").wait_for()
    assert sent == [{"company": "example"}]
    shot(pg, "my-profile")
    assert pg.errors == []
    pg.context.close()
