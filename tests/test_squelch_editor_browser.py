"""Settings > Radios > Squelch's editor (squelch-panel.js) in headless Chromium (2026-12-03 23:16Z: an arrow held on
South 2's Open sent six saves in two seconds, each refused 400, and a raise the guard refuses snapped back with no
reason).

A held spinner arrow fires a change per step (Chromium: input + change for each); the editor sends one save SAVE_MS
after the last. Close never goes over Open (it moves down with an Open set under it, and stops under it), a paging
channel's fields stop at the guard's limits now (GET /api/cad/squelch "limits": the range under each field, why on
hover), and a stop or a refusal is said under the field. The server keeps checking every save.

The page is the panel's own script over a stubbed api(); test browsers run audio-free (tests/browser_flags.py, installed
by conftest.py)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sizeup import channels

STATIC = Path(__file__).resolve().parent.parent / "sizeup" / "web" / "static"
STEP_WHY = "Open ≤ 13 dB until 18:16 tomorrow (3 dB/day)"


def row(key, kind, run=(10.0, 6.0), set_=None, **kw):
    return {"key": key, "kind": kind, "editable": True, "state": "ok", "open": False, "set": set_ or {},
            "default": {"open_db": 10.0, "close_db": 6.0, "min_open_s": 0.3},
            "running": {"open_db": run[0], "close_db": run[1], "min_open_s": 0.3},
            "hiss_db": 15.7, "quieting_db": 0.5, "short_per_min": 0.0, "keyups": None, **kw}


def data():
    south = row("South 2", "paging", (13.0, 9.0), {"open_db": 13.0, "close_db": 9.0}, carrier_db=13.2,
                limits={"open": [4.0, 13.0], "close": [2.0, 12.5], "open_min_why": "", "noise_under": 11.0,
                        "open_max_why": STEP_WHY, "close_max_why": "", "until": 2_000_000_000})
    return {"channels": [row("FG1", "traffic"), south], "orphans": [], "sync": {},
            "chatter_per_min": channels.CHATTER_PER_MIN, "ranges": {f: list(v) for f, v in channels.SQUELCH.items()}}


STUBS = """
window.posts = []; window.refuse = null;
window.el = (tag, c, t) => { const e = document.createElement(tag); if (c) e.className = c;
                             if (t !== undefined && t !== null) e.textContent = t; return e; };
window.canDo = () => true;
window.operator = () => "KM";
window.applyPosts = true;           // the stub hub takes a save into what its next GET answers (off: a GET behind)
window.api = async (m, p, b) => {
  if (m === "POST") {
    posts.push(b);
    if (window.postDelay) await new Promise((ok) => setTimeout(ok, postDelay));
    if (refuse) throw new Error(refuse);
    const row = squelchData.channels.find((c) => c.key === b.key);
    // as the hub keeps it: rounded to the step, and a traffic value equal to the default not kept as an override
    if (applyPosts && row) for (const f of ["open_db", "close_db", "min_open_s"]) if (f in b) {
      const step = squelchData.ranges[f][2], v = b[f] === null ? null : Math.round(b[f] / step) * step;
      if (v === null || (row.kind === "traffic" && v === row.default[f])) delete row.set[f]; else row.set[f] = v;
      row.running[f] = v ?? row.default[f];
    }
    return window.warnNext ? { ok: true, guard: { warn: warnNext } } : { ok: true };
  }
  if (window.churn) for (const c of squelchData.channels) c.quieting_db = Math.round((c.quieting_db + 0.1) * 10) / 10;
  return JSON.parse(JSON.stringify(window.squelchData));     // new objects each poll, as the hub's are
};
"""


@pytest.fixture(scope="module")
def browser():
    """One Chromium for the file (audio-free: conftest.py installs tests/browser_flags.py), closed however it ends."""
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright (pip install playwright; playwright install chromium)")
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no Chromium for Playwright: {str(e).splitlines()[0]}")
        try:
            yield b
        finally:
            b.close()


@pytest.fixture
def page(browser):
    """The panel on a page of its own context, closed however the test ends (a failure included)."""
    ctx = browser.new_context(viewport={"width": 1366, "height": 800})
    try:
        pg = ctx.new_page()
        pg.set_default_timeout(10000)
        pg.route("**/*", lambda route: route.abort())                       # nothing off this page
        pg.errors = []
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        pg.set_content("<!DOCTYPE html><html><body><div id='box'></div></body></html>")
        pg.add_script_tag(content=STUBS + f"window.squelchData = {json.dumps(data())};")
        pg.add_script_tag(content=(STATIC / "squelch-panel.js").read_text())
        pg.evaluate("SquelchPanel.mount(document.getElementById('box'))")
        pg.wait_for_selector("input[aria-label='FG1 Open']")
        yield pg
        assert pg.errors == []
    finally:
        ctx.close()


def field(pg, key, name):
    return pg.locator(f"input[aria-label='{key} {name}']")


def note(pg, key, name):
    return pg.locator(f"td:has(input[aria-label='{key} {name}']) .sq-why")


def posts(pg, wait_ms=1200):
    pg.wait_for_timeout(wait_ms)                     # past SAVE_MS (700 ms)
    return pg.evaluate("posts")


def test_a_held_arrow_is_one_save_of_the_last_value(page):
    o = field(page, "FG1", "Open")
    o.focus()
    for _ in range(6):                               # an arrow held: six steps, a change each
        page.keyboard.press("ArrowUp")
    sent = posts(page)
    assert len(sent) == 1                            # (before: six, one a step)
    assert sent == [{"action": "set", "key": "FG1", "open_db": 13, "operator": "KM"}] and o.input_value() == "13"


def test_an_open_set_under_close_takes_close_down_with_it_never_sending_close_over_open(page):
    o, c = field(page, "FG1", "Open"), field(page, "FG1", "Close")
    o.focus()
    for _ in range(9):                               # 10 -> 5.5, through Close (6)
        page.keyboard.press("ArrowDown")
    assert o.input_value() == "5.5" and c.input_value() == "5"
    [p] = posts(page)
    assert (p["open_db"], p["close_db"]) == (5.5, 5)
    assert c.get_attribute("max") == "5"             # its spinner stops under Open


def test_close_typed_over_open_stops_under_it_and_says_why(page):
    c = field(page, "FG1", "Close")
    c.fill("12")
    c.press("Enter")
    page.locator("body").click()
    assert c.input_value() == "9.5"
    assert note(page, "FG1", "Close").inner_text() == "Close < Open (10 dB)"
    [p] = posts(page)
    assert p["close_db"] == 9.5 and p["close_db"] < 10


def test_a_paging_open_stops_at_the_guards_limit_and_says_why_without_a_refused_save(page):
    o = field(page, "South 2", "Open")
    assert (o.get_attribute("min"), o.get_attribute("max")) == ("4", "13")
    lim = page.locator("td:has(input[aria-label='South 2 Open']) .sq-lim")
    assert lim.inner_text() == "4–13" and STEP_WHY in lim.get_attribute("title")
    assert "cut at 30 s anyway" in lim.get_attribute("title")
    assert f"Now: {STEP_WHY}" in o.get_attribute("title")           # the reason a raise stops there, on the field too
    o.focus()
    for _ in range(4):                               # the arrow past 13: stays at 13
        page.keyboard.press("ArrowUp")
    assert o.input_value() == "13"
    o.fill("15")                                     # typed past it: back to 13, why under the field
    o.press("Enter")
    page.locator("body").click()
    assert o.input_value() == "13"
    assert note(page, "South 2", "Open").inner_text() == STEP_WHY
    assert all(p["open_db"] <= 13 for p in posts(page))
    page.wait_for_timeout(3500)                      # a poll redraws the table: the note stays
    assert note(page, "South 2", "Open").inner_text() == STEP_WHY


def test_a_refusal_is_said_under_the_field(page):
    page.evaluate("refuse = 'Open up to 13 dB until 18:16 tomorrow (3 dB a day)'")
    o = field(page, "South 2", "Open")
    o.fill("12")
    o.press("Enter")
    page.locator("body").click()
    assert len(posts(page)) == 1
    n = note(page, "South 2", "Open")
    assert n.inner_text() == "Open up to 13 dB until 18:16 tomorrow (3 dB a day)" and "bad" in n.get_attribute("class")
    assert "cut at 30 s anyway" in n.get_attribute("title")        # (a raise for a dead carrier: not needed)


def test_the_hiss_is_labelled_apart_from_the_quieting_and_a_held_carrier_shows_as_one(page):
    heads = page.locator("thead th").all_inner_texts()
    assert "Hiss ref" in heads and "Floor dB" not in heads
    cells = page.locator("tr:has(input[aria-label='South 2 Open']) td").all_inner_texts()
    assert "15.7" in cells and "13.2 carrier" in cells


def test_the_guards_warning_on_a_taken_save_is_said_under_the_field(page):
    """#1133: the guard takes a lower Open into the idle noise, or a raise past the beacon, with a warning: said, as a
    warning (not a refusal)."""
    page.evaluate("warnNext = ['Open 10 dB is under the idle max 9 + 2 dB: it may open on the noise']")
    o = field(page, "South 2", "Open")
    o.fill("10")
    o.press("Enter")
    page.locator("body").click()
    [p] = posts(page)
    assert p["open_db"] == 10
    n = note(page, "South 2", "Open")
    assert n.inner_text() == "Open 10 dB is under the idle max 9 + 2 dB: it may open on the noise"
    assert "warn" in n.get_attribute("class") and "bad" not in n.get_attribute("class")


@pytest.mark.parametrize("hub_behind", [False, True])
def test_a_close_edited_after_an_open_in_the_same_focus_goes_with_the_new_open(page, hub_behind):
    """Review of #1128: the row a field was drawn from is not redrawn while focus stays in the table; a Close saved
    after lowering Open carried the old Open (13), setting the Open back. Whether or not the GET shows the first save
    yet, the second carries 12.5."""
    if hub_behind:
        page.evaluate("applyPosts = false")
    o = field(page, "South 2", "Open")
    o.focus()
    page.keyboard.press("ArrowDown")                 # 13 -> 12.5
    assert posts(page) == [{"action": "set", "key": "South 2", "open_db": 12.5, "operator": "KM"}]
    page.wait_for_timeout(500)                       # (a poll's answer, the table not redrawn: focus is in it)
    page.keyboard.press("Tab")                       # to Close, focus still in the table
    page.keyboard.press("ArrowDown")                 # 9 -> 8.5
    sent = posts(page)
    assert len(sent) == 2 and (sent[1]["close_db"], sent[1]["open_db"]) == (8.5, 12.5)


def test_an_open_set_back_to_the_default_with_a_close_keeps_the_close(page):
    """Review of #1128: open_db null drops a paging channel's whole entry on the hub (the Close with it): with a Close
    in the same save, the default Open is sent instead."""
    o, c = field(page, "South 2", "Open"), field(page, "South 2", "Close")
    o.fill("")
    o.press("Tab")                                   # (the change: Open back to the default)
    c.fill("7")
    c.press("Enter")
    page.locator("body").click()
    [p] = posts(page)
    assert (p["open_db"], p["close_db"]) == (10.0, 7)


def test_an_empty_field_is_not_filled_on_focus_and_a_step_starts_from_its_default(page):
    o = field(page, "FG1", "Open")
    o.focus()
    assert o.input_value() == "" and o.get_attribute("placeholder") == "10"
    page.locator("body").click()
    assert posts(page) == []
    o.focus()
    page.keyboard.press("ArrowUp")
    assert o.input_value() == "10.5"


def test_the_notes_are_tied_to_their_field_and_announced(page):
    o = field(page, "South 2", "Open")
    ids = o.get_attribute("aria-describedby").split()
    assert [page.locator(f"#{i}").count() for i in ids] == [1, 1]
    why = page.locator(f"#{ids[1]}")
    assert "sq-why" in why.get_attribute("class") and why.get_attribute("aria-live") == "polite"
    assert "sq-lim" in page.locator(f"#{ids[0]}").get_attribute("class")


def test_a_value_off_the_step_is_shown_as_it_will_run(page):
    """Delta review of #1128: the hub rounds to the step (12.3 -> 12.5): the field shows what runs, before and after."""
    o = field(page, "FG1", "Open")
    o.fill("12.3")
    o.press("Enter")
    assert o.input_value() == "12.5"
    page.locator("body").click()
    assert posts(page)[0]["open_db"] == 12.5
    page.wait_for_timeout(3500)                      # a poll and a redraw
    assert field(page, "FG1", "Open").input_value() == "12.5"


def test_a_value_the_hub_keeps_no_entry_for_never_hides_a_later_change(page):
    """Delta review of #1128: FG1's Open set to its default (10) is no override on the hub; another admin then sets
    12: the field shows 12, not the 10 sent before."""
    o = field(page, "FG1", "Open")
    o.fill("12")
    o.press("Enter")
    page.locator("body").click()
    posts(page)
    o.fill("10")                                     # back to the default, typed
    o.press("Enter")
    page.locator("body").click()
    assert posts(page)[-1]["open_db"] == 10
    page.wait_for_timeout(3500)
    page.evaluate("() => { const r = squelchData.channels.find((c) => c.key === 'FG1'); r.set.open_db = 12; "
                  "r.running.open_db = 12; }")      # another admin
    page.wait_for_timeout(3500)
    assert field(page, "FG1", "Open").input_value() == "12"


def test_a_second_edit_during_a_slow_save_reads_the_first(page):
    """Delta review of #1128: what is being saved is carried from the start of the save, not its answer."""
    page.evaluate("postDelay = 2500")
    field(page, "South 2", "Open").focus()
    page.keyboard.press("ArrowDown")                 # 13 -> 12.5, its save slow
    page.wait_for_timeout(900)                       # (sent, not answered)
    page.keyboard.press("Tab")
    page.keyboard.press("ArrowDown")                 # Close 9 -> 8.5 while the Open's save waits
    sent = posts(page, 3500)
    assert len(sent) == 2 and (sent[1]["open_db"], sent[1]["close_db"]) == (12.5, 8.5)


def test_a_save_slower_than_the_polls_never_shows_the_old_value(page):
    """Final review of #1128: a 10 s save, the table redrawn at every poll (the GET changes each time): the field never
    shows the Open from before it (the polls don't count while a save is unanswered)."""
    page.evaluate("postDelay = 10000; churn = true")
    o = field(page, "South 2", "Open")
    o.fill("12.5")
    o.press("Enter")
    page.locator("body").click()
    seen = []
    for _ in range(11):
        page.wait_for_timeout(1000)
        seen.append(field(page, "South 2", "Open").input_value())
    assert "13" not in seen and seen[-1] == "12.5", seen
    assert len(page.evaluate("posts")) == 1


def test_two_refused_saves_on_a_channel_leave_what_runs(page):
    """Final review of #1128: two saves on one channel, both refused: each takes back only its own fields, so what
    shows after is what runs (13 / 9), never a refused value."""
    page.evaluate("postDelay = 3000; refuse = 'Open up to 13 dB now (3 dB a day): raise it in steps'")
    o, c = field(page, "South 2", "Open"), field(page, "South 2", "Close")
    o.fill("12.5")
    o.press("Enter")
    page.locator("body").click()
    page.wait_for_timeout(1500)                      # the Open's save sent, not answered
    c.fill("8.5")
    c.press("Enter")
    page.locator("body").click()
    page.wait_for_timeout(6000)                      # both refused, then a poll and a redraw
    assert len(page.evaluate("posts")) == 2
    assert (field(page, "South 2", "Open").input_value(), field(page, "South 2", "Close").input_value()) == ("13", "9")
