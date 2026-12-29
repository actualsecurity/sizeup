"""History here's entries peek at a past call over the current view; Quiet edit and the labelled lines on the page.

The admin, 2026-11-25: "clicking an entry under 'History here' ... should open it in a separate window or overlay. You
read it and close it, and you're back on the incident you were on, without the main view switching to the closed one."

    peek        a click: the past call read-only in #peek-overlay (summary, location, units, comments, timeline); Close,
                Esc or the scrim back to the same History entry (focus), the selected call never changes; "Open" is
                the one way to switch to it
    new tab     the entry is a link to <page>#peek/<id>: ⌘ / Ctrl / middle click is the browser's (a new tab); the deep
                link opens the overlay over the console, and closing it drops the hash
    quiet edit  a closed call's Edit is "Quiet edit": saved quietly, it stays closed, its line marked "after close"

In headless Chromium against a real WebServer and CAD (skipped where Playwright isn't installed), invented calls.
History here's list (GET .../here) is routed to name the past call: the index itself is tests/test_address_history.py's.
SIZEUP_SHOTS=<dir> saves screenshots.
"""
import json
import os
from pathlib import Path

import pytest

from tests.test_cad import uid
from tests.test_prealert_action_row import browser, site  # noqa: F401  (fixtures)

SHOTS = os.environ.get("SIZEUP_SHOTS", "")
ADDRESS = "12 Example Ave"


def calls(site):
    """A past Service call at the address (closed, then a quiet edit after the close) and the call open there now."""
    cad = site.cad
    past = cad.create({"type": "SERVICE", "address": ADDRESS, "remarks": "Invented: stuck lift, one inside",
                       "operator": "Casey Example"})["id"]
    cad.dispatch(past, {"unit_ids": [uid(cad, "E60")], "operator": "Casey Example"})
    cad.note(past, {"text": "E60 on location", "operator": "Casey Example"})
    cad.close(past, {"disposition": "COMPLETE", "operator": "Casey Example"})
    cad.update(past, {"cross_street": "Sample St", "quiet": True, "operator": "Robin Example"})
    now = cad.create({"type": "ALARM", "subtype": "COMM", "address": ADDRESS, "operator": "Casey Example"})["id"]
    return past, now


def here_body(site, past):
    p = site.cad.store.incident(past)
    return {"key": {"bldg_key": "k1", "addr_key": "k1", "addr_how": "", "addr_label": ADDRESS}, "total": 1,
            "recent": [{"id": past, "number": p["number"], "created_at": p["created_at"], "type": p["type"],
                        "subtype": p["subtype"], "disposition": p["disposition"], "status": p["status"], "units": ["E60"]}],
            "year": {"n": 1, "by_type": [{"type": p["type"], "n": 1}]}, "false_alarms": {"n": 0, "calls": []}, "notes": []}


def open_page(browser, site, past, path="/cad"):
    ctx = browser.new_context(viewport={"width": 1440, "height": 1000}, color_scheme="dark")
    pg = ctx.new_page()
    pg.set_default_timeout(15000)
    pg.route(lambda url: not url.startswith(site.base), lambda route: route.abort())
    body = json.dumps(here_body(site, past))
    pg.route(lambda url: url.startswith(site.base) and "/here" in url and "/api/cad/incident/" in url,
             lambda route: route.fulfill(status=200, content_type="application/json", body=body))
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.goto(site.base + path)
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && cad.state.incidents && cad.state.incidents.length >= 2")
    return ctx, pg


def on_current_call(pg, now):
    pg.evaluate(f"selectIncident({now})")
    pg.wait_for_function("!document.querySelector('#d-here').hidden")
    if pg.get_attribute("#d-here-toggle", "aria-expanded") != "true":
        pg.click("#d-here-toggle")
    pg.wait_for_selector("#d-here-body .here-call")


def test_a_click_peeks_read_only_and_esc_comes_back_to_the_same_entry(site, browser):  # noqa: F811
    past, now = calls(site)
    number, current = site.cad.store.incident(past)["number"], site.cad.store.incident(now)["number"]
    ctx, pg = open_page(browser, site, past)
    on_current_call(pg, now)
    entry = f"#d-here-body .here-call[data-iid='{past}']"
    assert pg.get_attribute(entry, "href") == f"/cad#peek/{past}"                     # a link: ⌘-click, a new tab
    pg.focus(entry)
    pg.keyboard.press("Enter")                                                     # (a keyboard click)
    pg.wait_for_function("!document.querySelector('#peek-overlay').hidden && document.querySelector('#peek-body .pk-sec')")
    assert pg.evaluate("cad.sel") == now and pg.inner_text("#d-number") == current   # the main view never moved
    assert pg.evaluate("location.hash") == ""
    title = pg.inner_text("#peek-title")
    assert number in title and pg.inner_text("#peek-status").strip()
    body = pg.inner_text("#peek-body")
    for said in (ADDRESS, "Sample St", "E60", "Invented: stuck lift, one inside", "E60 on location", "Event closed"):
        assert said in body, said
    # read-only: no field, no action but Close / Open / New tab
    assert pg.evaluate("document.querySelectorAll('#peek-overlay :is(input, select, textarea)').length") == 0
    assert pg.evaluate("[...document.querySelectorAll('#peek-overlay :is(button, a)')].filter((n) => !n.hidden)"
                       ".map((n) => n.id)") == ["peek-new", "peek-open", "peek-close"]
    assert pg.get_attribute("#peek-new", "href") == f"/cad#peek/{past}"
    # the line made after the close: marked, muted, who in its hover
    chip = pg.locator("#peek-body .chip.ev-label").first
    assert chip.inner_text() == "after close" and "Robin Example" in chip.get_attribute("title")
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(Path(SHOTS) / "history-peek.png"))
    pg.keyboard.press("Escape")
    pg.wait_for_function("document.querySelector('#peek-overlay').hidden")
    assert pg.evaluate(f"document.activeElement === document.querySelector(\"{entry}\")")
    assert pg.evaluate("cad.sel") == now and pg.inner_text("#d-number") == current
    # the Close button and the scrim do the same
    pg.click(entry)
    pg.wait_for_function("!document.querySelector('#peek-overlay').hidden")
    pg.click("#peek-close")
    pg.wait_for_function("document.querySelector('#peek-overlay').hidden")
    assert pg.evaluate(f"document.activeElement === document.querySelector(\"{entry}\")") and pg.evaluate("cad.sel") == now
    pg.click(entry)
    pg.wait_for_function("!document.querySelector('#peek-overlay').hidden")
    pg.mouse.click(5, 500)                                                         # the scrim
    pg.wait_for_function("document.querySelector('#peek-overlay').hidden")
    assert pg.evaluate("cad.sel") == now
    assert pg.errors == []
    ctx.close()


def test_open_is_the_one_way_to_switch_and_cmd_click_is_a_new_tab(site, browser):  # noqa: F811
    past, now = calls(site)
    ctx, pg = open_page(browser, site, past)
    on_current_call(pg, now)
    entry = f"#d-here-body .here-call[data-iid='{past}']"
    with ctx.expect_page() as popup:                                               # ⌘ / Ctrl click: the browser's tab
        pg.click(entry, modifiers=["ControlOrMeta"])
    tab = popup.value
    tab.wait_for_load_state()
    assert tab.url.endswith(f"/cad#peek/{past}")
    assert pg.evaluate("document.querySelector('#peek-overlay').hidden") and pg.evaluate("cad.sel") == now
    tab.close()
    pg.click(entry)
    pg.wait_for_function("!document.querySelector('#peek-overlay').hidden && document.querySelector('#peek-body .pk-sec')")
    pg.click("#peek-open")
    pg.wait_for_function(f"document.querySelector('#peek-overlay').hidden && cad.sel === {past}")
    assert pg.errors == []
    ctx.close()


def test_the_deep_link_opens_over_the_console_and_closing_drops_it(site, browser):  # noqa: F811
    past, now = calls(site)
    ctx, pg = open_page(browser, site, past, f"/cad#peek/{past}")
    pg.wait_for_function("!document.querySelector('#peek-overlay').hidden && document.querySelector('#peek-body .pk-sec')")
    assert site.cad.store.incident(past)["number"] in pg.inner_text("#peek-title")
    pg.wait_for_function("document.querySelector('#peek-title').textContent.includes('Service')")   # drawn again, named
    pg.keyboard.press("Escape")
    pg.wait_for_function("document.querySelector('#peek-overlay').hidden")
    assert pg.evaluate("location.hash") == "" and pg.evaluate("cad.sel") is None
    assert pg.errors == []
    ctx.close()
    # the wall board too (no History list there, the link works; no Open: it only shows)
    ctx, pg = open_page(browser, site, past, f"/monitor#peek/{past}")
    pg.wait_for_function("!document.querySelector('#peek-overlay').hidden && document.querySelector('#peek-body .pk-sec')")
    assert pg.evaluate("document.querySelector('#peek-open').hidden")
    assert pg.errors == []
    ctx.close()


def save(pg, iid):
    """Save, until the console has taken the answer (it closes the form then: a late one would close the next)."""
    with pg.expect_response(lambda r: r.url.endswith(f"/api/cad/incident/{iid}") and r.request.method == "POST",
                            timeout=10000) as answer:
        pg.click("#edit-save")
    assert answer.value.ok
    pg.wait_for_selector("#edit-form", state="hidden")


def edit_line(inc, said):
    """The label of the edit's own line: others may follow it."""
    return next(e["label"] for e in inc["events"] if e["kind"] == "edit" and said in e["text"])


def test_a_closed_call_is_quiet_edited_and_stays_closed(site, browser):  # noqa: F811
    past, now = calls(site)
    ctx, pg = open_page(browser, site, past)
    pg.evaluate(f"openFromRecords({past})")
    pg.wait_for_function(f"cad.sel === {past} && !document.querySelector('#d-edit').hidden")
    assert pg.inner_text("#d-edit") == "Quiet edit" and pg.evaluate("document.querySelector('#d-reopen').hidden") is False
    pg.click("#d-edit")
    assert pg.evaluate("document.querySelector('#e-quiet-w').hidden") and not pg.evaluate("document.querySelector('#e-closed').hidden")
    pg.fill("#e-cross", "Test Pl")
    save(pg, past)
    inc = site.cad.store.full(past)
    assert inc["status"] == "closed" and inc["cross_street"] == "Test Pl"
    assert edit_line(inc, "Test Pl") == "after close"
    # an open call's form: the Quiet edit tick, unticked; ticked, its line is "quiet edit" and the status stays
    pg.evaluate(f"selectIncident({now})")
    pg.wait_for_function(f"cad.sel === {now}")
    assert pg.inner_text("#d-edit") == "Edit"
    pg.click("#d-edit")
    assert not pg.evaluate("document.querySelector('#e-quiet-w').hidden") and not pg.is_checked("#e-quiet")
    pg.check("#e-quiet")
    pg.fill("#e-cross", "Sample St")
    save(pg, now)
    inc = site.cad.store.full(now)
    assert inc["status"] == "pending" and inc["cross_street"] == "Sample St"
    assert edit_line(inc, "Sample St") == "quiet edit"
    # the comments box's Everything / the Timeline mark it, muted
    pg.wait_for_function("document.querySelector('#d-events .chip.ev-label, #d-cmts-list .chip.ev-label') || "
                         "(document.querySelector('#d-events-toggle').click(), false)", polling=500)
    if SHOTS:
        pg.locator("#d-timeline").scroll_into_view_if_needed()
        pg.screenshot(path=str(Path(SHOTS) / "quiet-edit-timeline.png"))
    assert pg.errors == []
    ctx.close()


COUNT_OPENS = """(() => {
  window.__opens = {};
  const wrap = (name, method) => {
    let v;
    Object.defineProperty(window, name, { configurable: true, get: () => v, set: (x) => {
      if (x && typeof x[method] === "function") {
        const f = x[method];
        x[method] = function (...a) { window.__opens[name] = (window.__opens[name] || 0) + 1; return f.apply(this, a); };
      }
      v = x;
    } });
  };
  wrap("IntelPage", "open"); wrap("RadioView", "open"); wrap("SearchView", "open"); wrap("AddrHistory", "peek");
})()"""


PIXEL = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63fcffff3f0300050001a5f645400000000049454e44ae426082")


@pytest.mark.parametrize("hash_,name,script", [("#intel", "IntelPage", "intel-page.js"), ("#radio", "RadioView", "radio-view.js"),
                                               ("#search", "SearchView", "search-view.js"), ("#peek/{id}", "AddrHistory", "addr-history.js")])
def test_a_deep_link_routes_exactly_once(site, browser, hash_, name, script):  # noqa: F811
    """The first route() waits for every script (so the view's open() is there to run) and runs once. Here the view's
    script, which comes after cad.js, loads late, and the page's load event comes only after boot() has routed (an image
    held until cad.state exists): with no wait the view's open() never runs (0), a re-route on load makes it 2, and
    the page as it is opens it exactly once. (A second run also refetched the view's data and rewrote what was typed
    before the page finished loading.)"""
    past, _ = calls(site)
    ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
    pg = ctx.new_page()
    pg.set_default_timeout(15000)
    pg.route(lambda url: not url.startswith(site.base), lambda route: route.abort())
    held = {"script": None, "img": None}

    def page(route):                                            # the console's page, with an image at its end
        r = route.fetch()
        route.fulfill(response=r, body=r.text().replace("</body>", '<img src="/__hold.png"></body>'))
    pg.route(lambda url: url.split("#")[0].rstrip("/").endswith("/cad"), page)
    pg.route(f"**/static/{script}*", lambda route: held.update(script=route))
    pg.route("**/__hold.png", lambda route: held.update(img=route))
    pg.add_init_script(COUNT_OPENS)
    pg.goto(site.base + "/cad" + hash_.format(id=past), wait_until="commit")
    pg.wait_for_function("() => true")
    for _ in range(50):                                         # the script is asked for, and held
        if held["script"]:
            break
        pg.wait_for_timeout(100)
    assert held["script"], "the view's script was never asked for"
    pg.wait_for_timeout(1000)                                   # (boot() has had its time to route without it)
    held["script"].continue_()
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state")      # boot() routed, and its state came
    for _ in range(50):
        if held["img"]:
            break
        pg.wait_for_timeout(100)
    assert held["img"], "the image was never asked for"
    held["img"].fulfill(status=200, content_type="image/png", body=PIXEL)     # now the page's load event
    pg.wait_for_function("document.readyState === 'complete'")
    pg.wait_for_timeout(1500)                                   # (a second route would show by now)
    assert pg.evaluate("window.__opens") == {name: 1}
    ctx.close()
