"""An incident page: Assigned rows carry the incident's next-step buttons; the right Units panel sets a status for THAT
incident with no "which call?" picker (a unit not on it yet is assigned) and has "Add to incident"; on Overview the panel
still asks which call.

In headless Chromium against a real WebServer and CAD (skipped where Playwright isn't installed). Invented data only:
made-up engines E7701 / E7702 / E7703 on a made-up board."""

import json

import pytest

import tests.test_settings_no_redraw as nr
from sizeup.cad import lists as lists_mod
from tests.test_cad import make_cad, uid
from tests.test_reminders_ui import WHO, browser, page  # noqa: F401 - the module's browser fixture


@pytest.fixture
def site(tmp_path, monkeypatch):
    from sizeup.cad.automode import AutoDispatch
    monkeypatch.setattr(AutoDispatch, "hand_dispatch", lambda self: None)
    d = json.loads(lists_mod.DEFAULT_PATH.read_text())
    for n in ("E7701", "E7702", "E7703"):
        d["units"][n] = {"kind": "engine", "spoken": f"Engine {n[1:]}"}
    d["unit_boards"].append({"id": "tst", "title": "Test board", "units": ["E7701", "E7702", "E7703"]})
    p = tmp_path / "cad_lists.json"
    p.write_text(json.dumps(d))
    monkeypatch.setattr(nr, "make_cad", lambda tmp: make_cad(tmp, lists=str(p)))
    s = nr.Site(tmp_path, monkeypatch)
    yield s
    s.ws.shutdown()


def _two(site):
    """Call A with E7701 dispatched; call B with E7703 dispatched; E7702 idle."""
    cad = site.cad
    a = cad.create({"type": "STRU", "address": "40 Example Rd", "operator": "JD"})["id"]
    cad.dispatch(a, {"unit_ids": [uid(cad, "E7701")], "operator": "JD"})
    b = cad.create({"type": "STRU", "address": "9 Sample St", "operator": "JD"})["id"]
    cad.dispatch(b, {"unit_ids": [uid(cad, "E7703")], "operator": "JD"})
    return a, b


def _open(pg, iid):
    pg.locator(f'#q-active > li[data-key="{iid}"]').click()
    pg.wait_for_function(f"cad.sel === {iid}")


def _row(pg, unit):
    row = pg.locator(f'#units li.urow[data-rem-unit="{unit}"]')
    if "open" not in (row.get_attribute("class") or ""):
        row.locator("b.un").click()
    return row


def _on(site, iid):
    return {a["name"]: a for a in site.cad.store.full(iid)["assignments"] if not a.get("cleared_at")}


def test_assigned_rows_have_their_status_buttons_back(site, browser):  # noqa: F811
    a, _ = _two(site)
    pg = page(browser, site, who=WHO)
    _open(pg, a)
    row = pg.locator("#d-units li.ou", has_text="E7701")
    row.locator('.ubtns button[title="RS"]').click()
    pg.wait_for_function("[...document.querySelectorAll('#d-units li.ou')].some(li => li.textContent.includes('E7701')"
                         " && li.querySelector('.chip.st')?.textContent === 'Responding')")
    assert _on(site, a)["E7701"]["status"] == "RS"
    titles = pg.evaluate("[...document.querySelectorAll('#d-units li.ou .ubtns button')].map(b => b.title)")
    assert "OL" in titles and "RS" not in titles            # incident-scoped next steps: not the current one
    assert pg.errors == []


def test_right_panel_sets_status_for_the_incident_page_with_no_picker(site, browser):  # noqa: F811
    a, b = _two(site)
    pg = page(browser, site, who=WHO)
    _open(pg, a)
    _row(pg, "E7702").locator('.ubtns button[title="RS"]').click()      # not on A yet: assigned to A
    pg.wait_for_function("document.querySelectorAll('#d-units li.ou').length === 2")
    assert pg.locator("#units form.pick").count() == 0
    assert _on(site, a)["E7702"]["status"] == "RS"
    _row(pg, "E7703").locator('.ubtns button[title="OL"]').click()      # on B: asks, then moved to this page's call A
    pg.locator(".dialog button.primary, [role=dialog] button.primary").first.click()
    pg.wait_for_function("document.querySelectorAll('#d-units li.ou').length === 3")
    assert "E7703" in _on(site, a) and "E7703" not in _on(site, b)
    assert pg.errors == []


def test_overview_still_asks_which_call(site, browser):  # noqa: F811
    a, b = _two(site)
    pg = page(browser, site, who=WHO)
    _row(pg, "E7702").locator('.ubtns button[title="RS"]').click()
    form = pg.locator("#units form.pick")
    form.wait_for()
    assert form.locator("option").count() == 3     # A, B, No call
    form.locator("select").select_option(str(b))
    form.locator("button[type=submit]").click()
    pg.wait_for_function(f"cad.state.incidents.find(i => i.id === {b}).assignments.some(x => x.name === 'E7702')")
    assert "E7702" in _on(site, b) and "E7702" not in _on(site, a)
    assert pg.errors == []


def test_add_to_incident_from_the_right_panel(site, browser):  # noqa: F811
    a, b = _two(site)
    pg = page(browser, site, who=WHO)
    _row(pg, "E7702").locator('.ubtns button:has-text("Add to incident")').click()     # Overview: asks which
    form = pg.locator("#units form.pick")
    form.wait_for()
    form.locator("select").select_option(str(b))
    form.locator("button[type=submit]").click()
    pg.wait_for_function(f"cad.state.incidents.find(i => i.id === {b}).assignments.some(x => x.name === 'E7702')")
    assert _on(site, b)["E7702"]["status"] == "RS"
    _open(pg, a)                                                        # an incident page: at once, no picker
    assert _row(pg, "E7701").locator('.ubtns button:has-text("Add to incident")').count() == 0    # already on A
    _row(pg, "E7702").locator('.ubtns button:has-text("Add to incident")').click()    # on B: moved to A
    pg.locator(".dialog button.primary, [role=dialog] button.primary").first.click()
    pg.wait_for_function("document.querySelectorAll('#d-units li.ou').length === 2")
    assert pg.locator("#units form.pick").count() == 0
    assert "E7702" in _on(site, a) and "E7702" not in _on(site, b)
    assert pg.errors == []


def test_other_tabs_are_not_an_incident_page(site, browser):  # noqa: F811
    a, b = _two(site)
    pg = page(browser, site, who=WHO)
    _open(pg, a)
    pg.evaluate("cad.radio = true")                       # the Radio tab: the last incident is not on screen
    assert pg.evaluate("pageInc()") is None
    pg.evaluate("cad.radio = false")
    assert pg.evaluate("pageInc().id") == a
