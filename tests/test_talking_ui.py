"""The console's side of "a rig that talks with 60 Control is responding" (sizeup/cad/talking.py, #1614): the question on
each of two calls, and the unconfirmed mark. A real hub with Cloudflare Access (made-up keys), headless Chromium and
Firefox (skipped where Playwright isn't installed). Everything here is invented.

SIZEUP_SHOTS=<dir>: screenshots of an invented call."""
from __future__ import annotations

import time

import pytest

from tests.test_access import hub, jwks, keys  # noqa: F401 - fixtures
from tests.test_auto_release_ui import shot
from tests.test_console_responders import Console, browser, open_page  # noqa: F401 - browser: a fixture
from tests.test_radios import tx

pytestmark = pytest.mark.hand_dispatch_gate


class Site(Console):
    def county(self, eid, location, units):
        now = time.time()
        self.cad.source_event({"source": "county", "label": "County feed", "rank": 1, "seen_at": now, "first_seen": now - 90,
                               "event": {"source": "county", "event_id": eid, "type": "ALARM/COMM", "location": location,
                                         "units": list(units), "times": {"dispatched": now - 90}, "unit_times": {},
                                         "comments": [], "closed": False, "extra": {}, "aliases": []}})
        return self.cad.store.one("SELECT incident_id FROM source_reports WHERE source = 'county' AND ref = ?",
                                  (eid,))["incident_id"]

    def heard(self, tid, ago, rig="", control=False):
        """One transmission whose words weren't understood."""
        self.cad.record_traffic(tx(tid, time.time() - ago, source="Fire/EMS 15", tg=307, text="", rig=rig, unit=rig))
        self.cad.store.db.execute("UPDATE radio_traffic SET text = ?, dispatcher = ?, status = '' WHERE id = ?",
                                  ("Copy that." if control else "Fifty the other one.", int(control), tid))
        self.cad._on_text(tid)

    def talk(self):
        self.heard("307-1-call_1-t0", 40, rig="E61")
        self.heard("307-2-call_2-t0", 34, control=True)


@pytest.fixture
def site(keys, hub, tmp_path):  # noqa: F811
    s = Site(keys, hub, tmp_path)
    s.cad.dispatch_mode({"mode": "60control", "operator": "JD"})
    return s


def test_asked_on_two_calls_one_tap(browser, site):  # noqa: F811
    a = site.county("A1", "12 Invented Avenue", ("E61",))
    b = site.county("B1", "800 Sample Road", ("E61", "E63"))
    site.talk()
    pg = open_page(browser, site)
    rows = [pg.locator(f"li.qi[data-key='{i}'] .auto-close", has_text="E61 responding?") for i in (a, b)]
    for row in rows:
        row.wait_for()
    pg.click(f"li.qi[data-key='{b}']", position={"x": 20, "y": 12})   # (its middle holds the answer button)
    pg.locator("#d-release", has_text="E61 responding?").wait_for()
    shot(pg, "talking-1-ask")
    rows[1].get_by_role("button", name="E61 responding to this call").click()
    for row in rows:
        row.wait_for(state="detached")
    assert site.cad.store.one("SELECT status FROM units WHERE name = 'E61'")["status"] == "RS"
    assert pg.errors == []
    pg.context.close()


def test_the_unconfirmed_mark(browser, site):  # noqa: F811
    iid = site.county("A1", "12 Invented Avenue", ("E61", "E63"))
    site.talk()
    pg = open_page(browser, site)
    pg.click(f"li.qi[data-key='{iid}']")
    mark = pg.locator(".auto-src.unsure", has_text="unconfirmed")
    mark.first.wait_for()
    assert "words not understood" in mark.first.get_attribute("title")
    board = pg.locator("#units li.urow", has_text="E61").locator(".auto-src.unsure", has_text="?")
    board.first.wait_for()                                   # the unit board says it too
    shot(pg, "talking-2-unconfirmed")
    site.cad.auto.talking.confirm(iid, site.cad.store.one("SELECT id FROM units WHERE name = 'E61'")["id"])
    site.cad.unit_status(site.cad.store.one("SELECT id FROM units WHERE name = 'E63'")["id"],
                         {"status": "RS", "operator": "JD"})          # any change sends the pages a new state
    mark.first.wait_for(state="detached")
    assert pg.errors == []
    pg.context.close()

