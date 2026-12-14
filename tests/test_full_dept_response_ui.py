"""Dispatch box, "Full department response" (static/cad.js fullChanged, syncFull, recommend).

1. The wording says "full department response" only when the box is ticked for that dispatch. A run card's answer that
   comes back after the incident already has a dispatch (the state it was asked under is older) must not tick the box
   for an add-on.
2. Ticking the box ticks every available PCFD unit (the same set as "All PCFD"); unticking takes back only those it
   ticked, never a unit the dispatcher picked.

In headless Chromium against a real WebServer and CAD (skipped where Playwright isn't installed). Invented addresses."""

from __future__ import annotations

from tests.test_reminders_ui import browser, page, site  # noqa: F401 - fixtures


def open_box(pg, site, iid):
    site.j("POST", "/api/cad/dispatch-mode", {"mode": "pcfd"})
    pg.wait_for_function(f"incidents().some((i) => i.id === {iid}) && handDispatch()")
    pg.evaluate(f"selectIncident({iid})")
    pg.wait_for_function("cad.rec && cad.rec.iid === cad.sel && !!document.querySelector('#r-units li')")


def ticked(pg):
    return pg.evaluate("[...cad.rec.checked].sort((a, b) => a - b)")


def test_full_ticks_every_pcfd_unit_and_unticking_takes_back_only_those(site, browser):  # noqa: F811
    iid = site.cad.create({"type": "AIRPORT", "subtype": "ALERT-3", "address": "12 Sample St", "operator": "JD"})["id"]
    pg = page(browser, site)
    open_box(pg, site, iid)
    pg.evaluate("{ const r = cad.rec; r.checked.clear(); r.sig = null; renderDispatchBox(selected()); }")
    pg.uncheck("#r-full")
    everyone = pg.evaluate("pcfdUnits().map((u) => u.id).sort((a, b) => a - b)")
    assert len(everyone) > 3
    pick = pg.evaluate("(() => { const u = units().find((x) => !pcfdUnits().some((p) => p.id === x.id) && canDispatch(x) && x.board);"
                       " return u && u.id; })()")
    assert pick                                                    # a unit the dispatcher picks that the tick does not
    pg.evaluate(f"cad.rec.extra.push({pick}); cad.rec.checked.add({pick}); cad.rec.sig = null; renderDispatchBox(selected())")
    first = pg.evaluate("[...cad.rec.checked][0] ?? null")
    pg.check("#r-full")
    assert ticked(pg) == sorted(set(everyone) | {pick})
    pg.click("#r-tickall")                                         # All PCFD adds the same set: nothing new
    assert ticked(pg) == sorted(set(everyone) | {pick})
    pg.uncheck("#r-full")
    assert ticked(pg) == [pick] and first in (None, pick)
    assert pg.locator("#r-units li.ru input:checked").count() == 1       # the rows stay, unticked
    pg.check("#r-full")
    pg.click("#r-refresh")                                         # a new card answer keeps the box and the units agreeing
    pg.wait_for_function(f"cad.rec.checked.size >= {len(everyone)}")
    assert set(everyone) <= set(ticked(pg)) and pg.is_checked("#r-full")
    assert not pg.errors


def test_a_late_card_answer_does_not_tick_full_for_an_add_on(site, browser):  # noqa: F811
    """The card says full department; the answer to the page's question arrives after a first dispatch was logged (the
    page asked under the state without it). The box stays unticked, so the wording does not say it."""
    cad = site.cad
    iid = cad.create({"type": "AIRPORT", "subtype": "ALERT-3", "address": "12 Sample St", "operator": "JD"})["id"]
    pg = page(browser, site)
    open_box(pg, site, iid)
    assert pg.evaluate("!!cad.rec.full") is True                    # the card does call the full department
    held = []

    def hold(route):
        held.append(route)

    pg.route(f"**/api/cad/incident/{iid}/recommend", hold)
    pg.evaluate("selectIncident(selected().id)")                   # the box is reset, the card asked for again
    for _ in range(100):
        if held:
            break
        pg.wait_for_timeout(50)
    assert held
    one = [pg.evaluate("units().find((u) => u.kind === \"engine\" && u.board && !u.incident_id).id")]
    cad.dispatch(iid, {"unit_ids": one, "operator": "JD"})          # logged meanwhile; the page's state is not yet told
    pg.wait_for_function("(selected().dispatches || []).length > 0")
    held[0].continue_()
    pg.wait_for_function("cad.rec && cad.rec.iid === cad.sel && cad.rec.card !== undefined")
    pg.wait_for_timeout(300)
    assert not pg.is_checked("#r-full")
    out = pg.evaluate("""async () => (await api("POST", `/api/cad/incident/${cad.sel}/preview`,
        { unit_ids: checkedIds(), full: $("#r-full").checked, remarks: "" })).text""")
    assert "full department response" not in out
    assert not pg.errors
