"""An incident's Assigned rows carry no status buttons: a unit's status is set from the Units panel on the right.

In headless Chromium against a real WebServer and CAD (skipped where Playwright isn't installed). Invented data only:
made-up engines E7701 / E7702 on a made-up board."""

import json
import time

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
    d["units"]["E7701"] = {"kind": "engine", "spoken": "Engine 7701"}
    d["units"]["E7702"] = {"kind": "engine", "spoken": "Engine 7702"}
    d["unit_boards"].append({"id": "tst", "title": "Test board", "units": ["E7701", "E7702"]})
    p = tmp_path / "cad_lists.json"
    p.write_text(json.dumps(d))
    monkeypatch.setattr(nr, "make_cad", lambda tmp: make_cad(tmp, lists=str(p)))
    s = nr.Site(tmp_path, monkeypatch)
    yield s
    s.ws.shutdown()


def _incident(site):
    cad = site.cad
    iid = cad.create({"type": "STRU", "address": "40 Example Rd", "operator": "JD"})["id"]
    cad.dispatch(iid, {"unit_ids": [uid(cad, "E7701"), uid(cad, "E7702")], "operator": "JD"})
    return iid


def _set_from_panel(pg, unit, code, reason="why not"):
    row = pg.locator(f'#units li.urow[data-rem-unit="{unit}"]')
    if "open" not in (row.get_attribute("class") or ""):
        row.locator("b.un").click()
    row.locator(f'.ubtns button[title="{code}"]').click()
    if code in ("AV", "CE", "CN"):                          # a free status: no call to pick, no reason
        return
    form = row.locator(".ubtns form.ask")
    form.wait_for()
    if form.locator("select").count() == 0:               # out of service: why (optional)
        form.locator("input").fill(reason)
    form.locator("button[type=submit]").click()
    form.wait_for(state="detached")


def test_assigned_rows_have_no_status_buttons_and_the_panel_sets_every_status(site, browser):  # noqa: F811
    iid = _incident(site)
    pg = page(browser, site, who=WHO)
    pg.locator(f'#q-active > li[data-key="{iid}"]').click()
    pg.wait_for_function("document.querySelectorAll('#d-units li.ou').length === 2")
    assert pg.locator("#d-units .ubtns, #d-units button.stat").count() == 0
    names = pg.evaluate("[...document.querySelectorAll('#d-units button')].map(b => b.textContent.trim())")
    assert not set(names) & {"Available", "Staging", "Incident command", "Out of service", "Responding", "On location",
                             "Cancelled", "Cancelled enroute", "Enroute to"}
    assert pg.locator('#d-units li.ou', has_text="E7701").locator(".chip.st").count() == 1       # the read-only badge
    # every status from the panel, each shown in the Assigned badge (a free one clears the unit off the call)
    for code, label in [("ST", "Staging"), ("RS", "Responding"), ("OL", "On location"), ("IC", "Incident command"),
                        ("ET", "Enroute to")]:
        _set_from_panel(pg, "E7701", code)
        pg.wait_for_function("([n, t]) => [...document.querySelectorAll('#d-units li.ou')].some(li => li.querySelector('b')"
                             ".textContent === n && li.querySelector('.chip.st')?.textContent === t)", arg=["E7701", label])
        assert pg.locator("#d-units .ubtns").count() == 0
    for unit, code in [("E7701", "OS"), ("E7702", "RS"), ("E7702", "CE")]:      # free ones clear the unit off the call
        _set_from_panel(pg, unit, code)
        time.sleep(0.2)
    pg.wait_for_function("[...document.querySelectorAll('#d-units li.ou.cleared')].map(li => li.querySelector('b').textContent)"
                         ".sort().join() === 'E7701,E7702'")
    assert pg.errors == []


def test_overview_still_offers_every_status_on_a_unit(site, browser):  # noqa: F811
    _incident(site)
    pg = page(browser, site, who=WHO)
    row = pg.locator('#units li.urow[data-rem-unit="E7702"]')
    row.locator("b.un").click()
    codes = pg.evaluate("[...document.querySelectorAll('#units li.urow[data-rem-unit=\"E7702\"] .ubtns button')]"
                        ".map(b => b.title)")
    assert {"RS", "OL", "ST", "IC", "CE", "AV", "OS", "ET"} <= set(codes)
    assert pg.errors == []
