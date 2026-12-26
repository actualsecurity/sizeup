"""The buttons of the automatic release and close on the web console (#1385, sizeup/cad/autorelease.py): Release and its ✕,
the undo of a release, "All units back · close?" and the undo of a timed close. A real hub with Cloudflare Access
(made-up keys), headless Chromium and Firefox (skipped where Playwright isn't installed). Everything here is invented.

SIZEUP_SHOTS=<dir>: screenshots of an invented call."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from sizeup.cad import autorelease
from tests.test_access import hub, jwks, keys  # noqa: F401 - fixtures
from tests.test_cad import uid
from tests.test_console_responders import Console, browser, open_page  # noqa: F401 - browser: a fixture

SHOTS = os.environ.get("SIZEUP_SHOTS")
pytestmark = pytest.mark.hand_dispatch_gate


class Site(Console):
    def county(self, units=("R40", "2393"), kind="MA/FIRE", comments=(), unit_times=None):
        self.t0 = getattr(self, "t0", None) or time.time() - 60
        now = time.time()
        self.cad.source_event({"source": "county", "label": "County feed", "rank": 1, "seen_at": now, "first_seen": self.t0,
                               "event": {"source": "county", "event_id": "A1", "type": kind, "location": "412 Sample Road",
                                         "units": list(units), "times": {"dispatched": self.t0}, "unit_times": unit_times or {},
                                         "comments": [list(c) for c in comments], "closed": False, "extra": {}, "aliases": []}})
        return self.cad.store.one("SELECT incident_id FROM source_reports WHERE source = 'county'")["incident_id"]

    def on(self, iid):
        return sorted(a["name"] for a in self.cad.full(iid)["assignments"] if not a["cleared_at"])

    def timer(self):
        """The ticker's turn, twice: the first after a start only begins the watch."""
        self.cad.auto.sweep()
        self.cad.auto.sweep()


@pytest.fixture
def site(keys, hub, tmp_path, monkeypatch):  # noqa: F811
    for k in ("SETTLE_S", "MA_CLOSE_S", "OWN_CLOSE_S", "CONFIRM_S"):
        monkeypatch.setattr(autorelease, k, 0.0)                         # (the waits: tests/test_auto_release.py)
    s = Site(keys, hub, tmp_path)
    s.cad.dispatch_mode({"mode": "60control", "operator": "JD"})
    return s


def shot(pg, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(Path(SHOTS) / f"{pg.context.browser.browser_type.name}-{name}.png"))


def opened(browser, site, iid, **kw):  # noqa: F811
    pg = open_page(browser, site, **kw)
    pg.click(f"li.qi[data-key='{iid}']")
    pg.wait_for_function("(id) => cad.sel === id", arg=iid)
    return pg


def sent_back(site):
    """R40 responding (off by itself), 2393 on location (asked)."""
    iid = site.county(unit_times={})
    site.county(unit_times={"2393": {"on_location": time.time()}})
    site.county(unit_times={"2393": {"on_location": time.time()}}, comments=((time.time(), "RETURN ALL MA COMPANIES"),))
    assert site.on(iid) == ["2393"]
    return iid


@pytest.mark.parametrize("button,left", [("Release", []), ("✕", ["2393"])])
def test_release_and_dismiss(browser, site, button, left):  # noqa: F811
    iid = sent_back(site)
    pg = opened(browser, site, iid)
    row = pg.locator(f"li.qi[data-key='{iid}'] .auto-close")
    row.wait_for()
    assert "Mutual aid returned: release 2393?" in row.inner_text()
    shot(pg, "1-release")
    row.get_by_role("button", name="Dismiss" if button == "✕" else "release").click()
    row.wait_for(state="detached")
    assert site.on(iid) == left
    assert pg.evaluate("cad.sel") == iid and pg.errors == []
    pg.context.close()


def test_the_undo_of_a_release_is_on_its_timeline_line(browser, site):  # noqa: F811
    iid = sent_back(site)
    pg = opened(browser, site, iid)
    pg.click("#d-events-toggle")                                         # (the timeline starts folded)
    x = pg.locator("button.auto-undo[aria-label^='Undo R40']").first
    x.wait_for()
    assert "mutual aid returned" in x.get_attribute("aria-label")
    shot(pg, "2-released")
    x.click()
    pg.wait_for_function("(id) => cad.state.incidents.find((i) => i.id === id).assignments.some("
                         "(a) => a.name === 'R40' && !a.cleared_at)", arg=iid)
    assert site.on(iid) == ["2393", "R40"] and pg.errors == []
    pg.context.close()


def test_all_units_back_close(browser, site):  # noqa: F811
    iid = site.county(kind="ALARM/COMM", units=("E60",))
    site.cad.unit_status(uid(site.cad, "E60"), {"status": "AV", "operator": "JD"})
    site.timer()
    pg = opened(browser, site, iid)
    row = pg.locator(f"li.qi[data-key='{iid}'] .auto-close")
    row.wait_for()
    assert "All units back · close?" in row.inner_text()
    shot(pg, "3-close-ask")
    row.get_by_role("button", name="Close").click()
    pg.wait_for_function("(id) => !document.querySelector(`li.qi[data-key='${id}'] .auto-close`)", arg=iid)
    inc = site.cad.store.incident(iid)
    assert inc["status"] == "closed" and inc["disposition"] == "COMPLETE" and pg.errors == []
    pg.context.close()


def test_only_assumed_rigs_left_is_asked_in_other_words(browser, site):  # noqa: F811
    iid = site.county(kind="ALARM/COMM", units=("DPT239", "E60"))
    site.cad.unit_status(uid(site.cad, "E60"), {"status": "AV", "operator": "JD"})
    assert site.on(iid) == ["DPT239"]
    site.timer()
    pg = opened(browser, site, iid)
    row = pg.locator(f"li.qi[data-key='{iid}'] .auto-close")
    row.wait_for()
    assert "Units heard are back · close?" in row.inner_text()
    shot(pg, "6-close-ask-assumed")
    assert site.on(iid) == ["DPT239"] and pg.errors == []
    pg.context.close()


def test_a_call_that_closed_itself_reopens_with_one_undo(browser, site):  # noqa: F811
    iid = site.county()
    pg = opened(browser, site, iid)
    pg.click("#d-events-toggle")                                         # (the timeline starts folded)
    for n in ("R40", "2393"):
        site.cad.unit_status(uid(site.cad, n), {"status": "AV", "operator": "JD"})
    site.county(units=("E9901",))                                        # the county has them off as well
    site.county(units=("E9901", "E9902"))
    site.timer()
    assert site.cad.store.incident(iid)["status"] == "closed"
    x = pg.locator("button.auto-undo[aria-label^='Undo Closed: all units back']").first
    x.wait_for()
    shot(pg, "4-closed")
    x.click()
    pg.wait_for_function("(id) => ['pending', 'active'].includes((cad.state.incidents.find((i) => i.id === id) || {}).status)",
                         arg=iid)
    site.timer()
    assert site.cad.store.incident(iid)["status"] == "pending" and pg.errors == []
    pg.context.close()


def test_phone_width(browser, site):  # noqa: F811
    iid = sent_back(site)
    pg = open_page(browser, site, width=390, height=844)
    pg.wait_for_selector(f"li.qi[data-key='{iid}'] .auto-close")
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    shot(pg, "5-phone")
    assert pg.errors == []
    pg.context.close()
