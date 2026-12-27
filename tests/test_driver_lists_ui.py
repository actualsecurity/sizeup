"""Driver lists on the page (#1393): the ticks on a person's page in Settings > Users. Headless Chromium against a real
WebServer and CAD (skipped where Playwright isn't installed, as on CI). Invented data."""
from tests.test_driver_lists import add_units
from tests.test_person_page_ui import open_page
from tests.test_profiles_ui import browser, jordan, on  # noqa: F401  (fixtures)
from tests.test_reminders_ui import shot, site  # noqa: F401  (fixtures)
from tests.test_roles_ui import PLATFORM


def listed(on):  # noqa: F811
    return on.cad.settings.drivers_page()["lists"].get(str(jordan(on)), [])


def until(pg, on, want):  # noqa: F811
    for _ in range(50):
        if listed(on) == want:
            return
        pg.wait_for_timeout(100)
    assert listed(on) == want


def test_an_admin_ticks_the_rigs_a_person_drives(on, browser):  # noqa: F811
    pg = open_page(browser, on, f"/cad#settings/app/users/{jordan(on)}", PLATFORM, [])
    pg.get_by_label("Rank").wait_for()
    assert pg.locator(".s-drives").count() == 0                              # flag off: not there
    pg.context.close()
    add_units(on.cad, (("E91", "engine"), ("U93", "utility"), ("X2999", "chief")))
    on.cad.driver_lists = True
    on.cad.store.rev += 1
    pg = open_page(browser, on, f"/cad#settings/app/users/{jordan(on)}", PLATFORM, [])
    drives = pg.locator(".s-drives")
    assert drives.locator("legend").inner_text() == "Rigs this user is on the drivers list for"
    for unit in ("U93", "E91"):
        drives.get_by_label(unit, exact=True).check()
        pg.wait_for_function(f"(S.data.driver_lists.lists[{jordan(on)}] || []).includes('{unit}')")
    assert listed(on) == ["U93", "E91"]
    assert drives.get_by_label("X2999", exact=True).count() == 0
    shot(pg, "drives-desktop", ".s-person-page > :nth-child(2)")
    on.cad.settings.post("units", {"action": "retire", "code": "U93", "operator": "JD"})
    pg.evaluate("sLoad()")
    drives.get_by_label("U93 (not offered)").uncheck()                        # still listed, marked; comes off by hand
    until(pg, on, ["E91"])
    assert pg.errors == []
    pg.context.close()
