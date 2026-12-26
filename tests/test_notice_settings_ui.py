"""Settings > Lists > Emergency rules: the Notice tick beside each rule's class (#1349, static/settings.js sClassRules).

In headless Chromium against a real WebServer and CAD (skipped where Playwright isn't installed). Invented people only.
SIZEUP_SHOTS=<dir> saves a screenshot.
"""
from tests.test_reminders_ui import SHOTS, browser, page, site  # noqa: F401 - the module's fixtures
from tests.test_roles_ui import DISPATCH

ROW = "#settings .s-rows .s-row"


def rules(browser, site, **kw):  # noqa: F811
    pg = page(browser, site, path="/cad#settings/app/lists", **kw)
    pg.locator("#settings .s-tabs button", has_text="Emergency rules").click()
    pg.wait_for_selector(ROW)
    return pg


def row(pg, key):
    return pg.locator(ROW).filter(has=pg.locator(f'code.s-code:text-is("{key}")'))


def tick(pg, key):
    return row(pg, key).get_by_role("checkbox", name="Notice")


def saved(pg, key, checked=None, chip=None):
    """The page drawn again with what the hub now has."""
    pg.wait_for_function("""([key, checked, chip]) => {
        const li = [...document.querySelectorAll('#settings .s-rows .s-row')].find((l) => l.querySelector('.s-code').textContent === key);
        if (!li) return false;
        const cb = li.querySelector('input[type=checkbox]'), st = li.querySelector('.s-state');
        return (checked === null || (cb && cb.checked === checked)) && (chip === null || st.textContent === chip);
    }""", arg=[key, checked, chip])


def test_the_tick_is_saved_on_the_hub_and_reset(site, browser):  # noqa: F811
    pg, lists = rules(browser, site), lambda: site.cad.lists
    assert tick(pg, "NOTIF").is_checked() and tick(pg, "NOTIF").is_enabled()
    assert tick(pg, "*/CAD").evaluate("(c) => c.indeterminate")            # no rule of its own: the type's decides

    tick(pg, "NOTIF").click()
    saved(pg, "NOTIF", False, "edited")
    assert lists().event_notice["NOTIF"] == "call" and not lists().is_notice("NOTIF")
    assert lists().event_class["NOTIF"] == "non-emergency"
    row(pg, "NOTIF").get_by_role("button", name="Reset", exact=True).click()
    saved(pg, "NOTIF", True, "default")
    assert lists().is_notice("NOTIF")

    tick(pg, "*/CAD").click()
    saved(pg, "*/CAD", True, "edited")
    assert lists().event_notice["*/CAD"] == "notice"
    pg.locator("#settings .card-head button", has_text="Reset to default").click()
    pg.get_by_role("button", name="Reset", exact=True).last.click()
    saved(pg, "*/CAD", False, "default")
    assert "*/CAD" not in lists().event_notice
    assert {"event_notice/NOTIF", "event_notice/*/CAD"} <= {r["key"] for r in site.cad.settings.audit_log("lists")}
    assert pg.errors == []
    pg.context.close()


def test_remove_and_restore_take_both_of_a_rules_choices(site, browser):  # noqa: F811
    pg, lists = rules(browser, site), lambda: site.cad.lists
    row(pg, "NOTIF").get_by_role("button", name="Remove").click()
    pg.wait_for_selector(f'{ROW}.deleted')
    assert "NOTIF" not in lists().event_class and "NOTIF" not in lists().event_notice
    row(pg, "NOTIF").get_by_role("button", name="Restore").click()
    saved(pg, "NOTIF", True, "default")
    assert lists().is_notice("NOTIF") and not lists().is_emergency("NOTIF")
    assert pg.errors == []
    pg.context.close()


def test_an_emergency_cannot_be_a_notice(site, browser):  # noqa: F811
    pg = rules(browser, site)
    assert tick(pg, "RESCUE/WATER").is_disabled() and not tick(pg, "RESCUE/WATER").is_checked()
    row(pg, "NOTIF").get_by_role("combobox", name="Class").select_option("emergency")
    saved(pg, "NOTIF", False, "edited")
    assert tick(pg, "NOTIF").is_disabled()
    assert row(pg, "NOTIF").locator("label.check").get_attribute("title") == "An emergency is never a notice"
    assert pg.errors == []
    pg.context.close()


def test_who_may_not_edit_the_lists_cannot_tick_it(site, browser):  # noqa: F811
    pg = rules(browser, site, who=DISPATCH)
    pg.wait_for_function("document.body.classList.contains('ro-settings')")
    assert tick(pg, "NOTIF").is_checked() and tick(pg, "NOTIF").is_disabled()
    assert tick(pg, "*/CAD").is_disabled()
    if SHOTS:
        pg.locator("#settings .s-card").first.screenshot(path=f"{SHOTS}/notice-read-only.png")
    assert pg.errors == [] and not [u for u in pg.posts if "/settings/" in u]
    pg.context.close()


def test_screenshot(site, browser):  # noqa: F811
    pg = rules(browser, site)
    tick(pg, "*/CAD").click()
    saved(pg, "*/CAD", True, "edited")
    if SHOTS:
        pg.locator("#settings .s-card").first.screenshot(path=f"{SHOTS}/notice.png")
    pg.context.close()
