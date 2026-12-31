"""A page that may be the county call's second copy shows inside that call's card ("Same call?": what it heard, its
audio, Merge, Separate) on the Overview and queue (static/cad.js nestedRow) and on the call's own page (#d-nested), in
Chromium and Firefox, by mouse, keyboard and touch (sizeup/cad/pagenest.py).

In a real WebServer over a real CAD with invented streets and times. Skipped where Playwright (or the browser) isn't
installed; where SIZEUP_NEED_FIREFOX is set (CI's ui-firefox job) a missing Firefox fails."""
from __future__ import annotations

import os
import time

import pytest

from sizeup.cad import automode
from sizeup.cad import sources as src
from sizeup.dispatch import parse
from sizeup.incidents import IncidentStore
from tests.test_settings_no_redraw import CLIP, Site

MAP = {"port chester": ["Sampleford Ave", "Modelton St"]}
PAGE = ("Port Chester Fire Department, full response, 47 Dummerford Avenue, Example Bistro, commercial alarm. "
        "Time out 1431.")


@pytest.fixture(autouse=True)
def asking(monkeypatch):
    """PCFD dispatching: in 60 Control dispatching a page at a county call's place is that call's (#1665). Not part of
    `site`, which other files' tests use."""
    monkeypatch.setattr(automode, "DEFAULT", "pcfd")


@pytest.fixture
def site(tmp_path, monkeypatch):
    old, unindexed = src.STREETS, src._UNINDEXED
    src.set_streets(MAP)
    s = Site(tmp_path, monkeypatch)
    s.cad.has_clip = lambda cid: s.audio.has(cid)
    yield s
    s.ws.shutdown()
    src.STREETS, src._UNINDEXED = old, unindexed


@pytest.fixture(scope="module", params=["chromium", "firefox"])
def browser(request):
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright (pip install playwright; playwright install)")
    with sync_api.sync_playwright() as pw:
        try:
            b = getattr(pw, request.param).launch()
        except Exception as e:  # noqa: BLE001
            if request.param == "firefox" and os.environ.get("SIZEUP_NEED_FIREFOX"):
                raise
            pytest.skip(f"no {request.param} for Playwright: {str(e).splitlines()[0]}")
        yield b
        b.close()


def county(site, eid="A1", where="47 SAMPLEFORD AVE : @EXAMPLE BISTRO", closed=False):
    now = time.time()
    times = {"dispatched": now - 30, **({"in_service": now} if closed else {})}
    site.cad.sources.on_health({"source": "county", "state": "ok", "at": now, "rank": 1, "label": "County"})
    site.cad.sources.on_event({"event": {"source": "county", "event_id": eid, "type": "ALARM/COMM", "location": where,
                                         "units": ["PCFD"], "times": times, "unit_times": {}, "comments": [],
                                         "closed": closed, "extra": {}, "aliases": []},
                               "rank": 1, "label": "County", "first_seen": now - 30})


def page(site, pid="pg1", text=PAGE):
    site.cad.record_traffic({"id": pid, "start": time.time() - 20, "end": time.time() - 8, "source": "South 2", "talkgroup": None,
                             "unit": "60 Control", "text": text, "status": "done",
                             "tones": [{"a_hz": 349.1, "b_hz": 311.1, "names": ["Port Chester FD"]}], "voice_at": 2.0})
    site.audio.put(pid, CLIP, at=time.time(), channel="South 2")
    mon = IncidentStore({"Port Chester FD"}, geocode=lambda d: None)
    inc = mon.on_page(pid, ["Port Chester FD"], parse(text), at=time.time() - 20)
    return site.cad.from_monitor(inc)["id"]


def console(browser, site, **ctx):
    c = browser.new_context(viewport={"width": 1440, "height": 900}, **ctx)
    pg = c.new_page()
    pg.set_default_timeout(15000)
    pg.route(lambda url: not url.startswith(site.base), lambda route: route.abort())
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.add_init_script("try { localStorage.setItem('sizeup.cad.operator', 'JD'); } catch (e) {}")
    pg.goto(site.base + "/cad")
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && cad.state.incidents")
    return pg


def cards(pg):
    return pg.evaluate("() => [...document.querySelectorAll('#q-queued > li')].map((li) => li.dataset.key)")


def wait_nested(pg, n=1):
    pg.wait_for_function(f"document.querySelectorAll('#q-queued .q-nest').length === {n}")


def test_the_nested_page_is_in_the_calls_card_on_the_overview_and_the_queue(browser, site):
    county(site)
    p = page(site)
    pg = console(browser, site)
    wait_nested(pg)
    assert len(cards(pg)) == 1                                        # one card: the county call's; no card for the page
    row = pg.locator("#q-queued .q-nest")
    assert "Same call?" in row.inner_text() and "Dummerford" in row.inner_text()
    assert row.locator("button.play").count() == 1 and not row.locator("button.play").is_disabled()   # its audio
    assert row.locator("button", has_text="Merge").is_visible() and row.locator("button", has_text="Separate").is_visible()
    assert pg.evaluate("document.querySelector('#overview') && !document.querySelector('#overview').hidden")   # the Overview
    assert pg.locator("#ov-pages button").count() == 1 and "Dummerford" not in pg.inner_text("#ov-pages")   # ... its strip too
    pg.click("#q-queued > li .qh")                                      # the call's own page carries it too
    pg.wait_for_function("!document.querySelector('#d-nested').hidden")
    assert "Same call?" in pg.inner_text("#d-nested") and pg.locator("#d-nested button", has_text="Separate").is_visible()
    assert pg.errors == [] and p


def test_separate_by_keyboard_is_its_own_card_and_stays_so_after_a_reload(browser, site):
    county(site)
    p = page(site)
    pg = console(browser, site)
    wait_nested(pg)
    pg.locator("#q-queued .q-nest button", has_text="Separate").focus()
    pg.keyboard.press("Enter")
    pg.wait_for_function("document.querySelectorAll('#q-queued .q-nest').length === 0 && document.querySelectorAll('#q-queued > li').length === 2")
    assert str(p) in cards(pg)
    pg.reload()
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && cad.state.incidents && document.querySelectorAll('#q-queued > li').length === 2")
    assert pg.locator("#q-queued .q-nest").count() == 0 and pg.errors == []


def test_merge_by_mouse_takes_the_page_into_the_call(browser, site):
    county(site)
    p = page(site)
    pg = console(browser, site)
    wait_nested(pg)
    pg.locator("#q-queued .q-nest button", has_text="Merge").click()
    pg.wait_for_function("document.querySelectorAll('#q-queued .q-nest').length === 0")
    assert cards(pg) != [] and str(p) not in cards(pg) and site.cad.store.incident(p)["status"] == "dismissed"


def test_touch_taps_separate_and_the_controls_are_big_enough(browser, site):
    county(site)
    p = page(site)
    pg = console(browser, site, has_touch=True)
    wait_nested(pg)
    for b in pg.locator("#q-queued .q-nest button").all():
        box = b.bounding_box()
        coarse = pg.evaluate("matchMedia('(pointer: coarse)').matches")
        assert box["height"] >= (44 if coarse else 30) and box["width"] >= (44 if coarse else 30)
    pg.locator("#q-queued .q-nest button", has_text="Separate").tap()
    pg.wait_for_function("document.querySelectorAll('#q-queued .q-nest').length === 0 && document.querySelectorAll('#q-queued > li').length === 2")
    assert str(p) in cards(pg)


def test_the_call_closing_pops_the_page_out(browser, site):
    county(site)
    p = page(site)
    pg = console(browser, site)
    wait_nested(pg)
    county(site, closed=True)
    site.cad.store.rev += 1
    pg.wait_for_function("document.querySelectorAll('#q-queued .q-nest').length === 0", timeout=20000)
    assert str(p) in cards(pg)


def test_the_not_accepted_reminder_flashes_on_the_nested_row(browser, site):
    county(site)
    page(site)
    pg = console(browser, site)
    wait_nested(pg)
    anim = """() => { const r = document.querySelector('#q-queued .q-nest'); r.dataset.rem = 'page';
                      return getComputedStyle(r).animationName; }"""
    assert pg.evaluate(anim) == "rempulse"
    pg.emulate_media(reduced_motion="reduce")
    still = pg.evaluate("""() => { const r = document.querySelector('#q-queued .q-nest'), x = r.cloneNode(true);
                                   delete x.dataset.rem; r.after(x); r.dataset.rem = 'page';
                                   const out = [getComputedStyle(r).animationName, getComputedStyle(r).backgroundColor,
                                                getComputedStyle(x).backgroundColor]; x.remove(); return out; }""")
    assert still[0] == "none" and still[1] != still[2]                 # a steady highlight instead


def test_a_stale_screens_row_merge_after_separate_is_refused(browser, site):
    county(site)
    p = page(site)
    pg = console(browser, site)
    wait_nested(pg)
    sent = []
    pg.on("request", lambda r: sent.append(r.post_data_json) if r.url.endswith(f"/incident/{p}/merge") else None)
    pg.route(f"**/incident/{p}/merge", lambda route: (site.cad.sources.separate_page(p, "Capt. Other"), route.fallback()))
    pg.locator("#q-queued .q-nest button", has_text="Merge").click()     # another's Separate lands first
    pg.wait_for_function("document.body.innerText.includes('Kept as its own call')")
    assert sent and sent[0]["nested"] is True and site.cad.store.incident(p)["status"] == "queued"


def test_the_row_shows_what_was_heard_as_text_two_lines_and_all_of_it_on_a_tap(browser, site):
    county(site)
    long = PAGE.replace("commercial alarm", "commercial alarm <alarm> " + "automatic fire alarm, " * 12)
    page(site, text=long)
    pg = console(browser, site)
    wait_nested(pg)
    w = pg.locator("#q-queued .q-nest .qn-w")
    assert "Example Bistro" in w.inner_text() and "60 Control page" not in w.inner_text()
    assert "<alarm>" in w.get_attribute("title") and pg.locator("#q-queued .q-nest .qn-w *").count() == 0
    two = w.bounding_box()["height"]
    w.click()
    pg.wait_for_function("document.querySelector('#q-queued .q-nest .qn-w.all')")
    assert w.bounding_box()["height"] > two and w.get_attribute("aria-expanded") == "true"


@pytest.mark.parametrize("how", ["open", "playing"])
def test_a_card_in_use_is_not_taken_into_a_row_until_it_is_left(browser, site, how):
    p = page(site)                                                     # its own card: no county call yet
    pg = console(browser, site)
    pg.wait_for_function(f"document.querySelector('#q-queued > li[data-key=\"{p}\"]')")
    if how == "open":
        pg.click(f"#q-queued > li[data-key='{p}'] .qh")
        pg.wait_for_function(f"cad.sel === {p}")
    else:
        # (no audio device in a test, and no real clip: the player is told it has one and plays it)
        pg.evaluate("() => { player.play = () => Promise.resolve(); Object.defineProperty(player, 'src', { set() {} }); }")
        pg.evaluate(f"() => {{ const i = cad.state.incidents.find((x) => x.id === {p}); play(clipUrl(i.radio.find((t) => t.why === 'page'), false)); }}")
    county(site)                                                       # the county's call arrives
    pg.wait_for_function(f"(cad.state.incidents.find((x) => x.id === {p}) || {{}}).nested_in", timeout=20000)
    assert str(p) in cards(pg) and pg.locator("#q-queued .q-nest").count() == 0
    if how == "open":
        pg.evaluate("() => { cad.sel = null; cad.mode = 'none'; render(); }")
    else:
        pg.evaluate("() => stopPlay()")
    wait_nested(pg)
    assert str(p) not in cards(pg)


def test_a_card_held_open_drops_the_nested_buttons_when_the_page_comes_out(browser, site):
    p = page(site)
    pg = console(browser, site)
    pg.wait_for_function("document.querySelectorAll('#q-queued > li').length === 1")
    pg.click("#q-queued > li .qh")                                      # open: kept as a full card
    county(site)
    pg.wait_for_function("cad.state.incidents.some((i) => i.nested_in)")
    pg.wait_for_function("document.querySelectorAll('#q-queued > li').length === 2")
    county(site, eid="A2", where="47 MODELTON ST")                      # two calls it could be: the page is out
    pg.wait_for_function("!cad.state.incidents.some((i) => i.nested_in)")
    pg.wait_for_function("![...document.querySelectorAll('button')].some((b) => b.offsetParent && b.textContent === 'Separate' "
                         "&& !b.title.startsWith('Two calls:'))")      # (the row's own, not "two calls": below)
    assert pg.errors == [] and p


def came_out(site):
    """A page shown in the county call's card, then out of it: a second county call it could be."""
    county(site)
    p = page(site)
    a = site.cad.store.one("SELECT into_id FROM page_merges WHERE card_id = ? AND nested = 1", (p,))["into_id"]
    county(site, "A2", "47 PATTERNWOOD AVE")
    assert site.cad.store.one("SELECT why FROM page_full WHERE card_id = ?", (p,))["why"] == "maybe_other"
    return a, p


def why(site, p):
    return site.cad.store.one("SELECT why FROM page_full WHERE card_id = ?", (p,))["why"]


def card(pg, p):
    return pg.locator(f'#q-queued > li[data-key="{p}"], #q-pending > li[data-key="{p}"], '
                      f'#q-notices > li[data-key="{p}"], #q-active > li[data-key="{p}"]')


@pytest.mark.parametrize("how", ["keyboard", "touch"])
def test_a_card_that_came_out_has_separate_beside_merge_into(browser, site, how):
    a, p = came_out(site)
    pg = console(browser, site, has_touch=how == "touch")
    x = card(pg, p).locator(".q-merge button", has_text="Separate")
    x.wait_for()
    merge = card(pg, p).locator(".q-merge button", has_text="Merge into")
    assert merge.is_visible()
    assert x.get_attribute("title") == "Two calls: keep apart from " + merge.inner_text().split()[-1]
    assert pg.locator("#q-queued > li button", has_text="Separate").count() == 1        # that card only
    box = x.bounding_box()
    least = 44 if pg.evaluate("matchMedia('(pointer: coarse)').matches") else 24
    assert round(box["height"], 1) >= least and round(box["width"], 1) >= least
    if how == "touch":
        x.tap()
    else:
        x.focus()
        pg.keyboard.press("Enter")
    x.wait_for(state="detached")
    assert why(site, p) == "separated" and card(pg, p).locator("button", has_text="Merge into").is_visible()
    assert pg.errors == []


def test_an_accepted_card_that_came_out_keeps_separate_on_its_card_and_its_page(browser, site):
    a, p = came_out(site)
    site.cad.accept(p, {"type": "ALARM", "subtype": "COMM"})
    pg = console(browser, site)
    card(pg, p).locator("button", has_text="Separate").wait_for()
    card(pg, p).locator(".qh").click()
    x = pg.locator("#d-apart button", has_text="Separate")
    x.wait_for()
    assert x.get_attribute("title").startswith("Two calls: keep apart from ")
    x.click()
    x.wait_for(state="detached")
    card(pg, p).locator("button", has_text="Separate").wait_for(state="detached")
    assert why(site, p) == "separated" and site.cad.store.incident(p)["status"] == "pending" and pg.errors == []


def test_a_card_never_nested_has_no_separate(browser, site):
    county(site)
    p = page(site, text=PAGE.replace("47 Dummerford", "88 Dummerford"))
    pg = console(browser, site)
    card(pg, p).wait_for()
    assert pg.locator("button", has_text="Separate").count() == 0
    card(pg, p).locator(".qh").click()
    pg.wait_for_function("!document.querySelector('#d-queued').hidden")
    assert pg.locator("button", has_text="Separate").count() == 0 and not pg.locator("#d-apart").is_visible()


def test_separate_is_not_put_beside_another_calls_merge(browser, site):
    a, p = came_out(site)
    b = next(r["id"] for r in site.cad.store.q("SELECT id FROM incidents WHERE source = 'CAD feed'") if r["id"] != a)
    with site.cad.store.tx() as db:                                   # an earlier offer of another call
        db.execute("INSERT INTO page_merges (card_id, into_id, ref, why, offered_at) VALUES (?, ?, 'x', 'near', 0)", (p, b))
    pg = console(browser, site)
    x = card(pg, p).locator("button", has_text="Separate")
    x.wait_for()
    assert card(pg, p).locator(".q-merge", has_text="Merge into").locator("button", has_text="Separate").count() == 0
    assert x.count() == 1
