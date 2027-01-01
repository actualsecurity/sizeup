"""The correction queue's dialog (stt-fix.js SttFix.queue, #1735) in headless Chromium, over a stubbed api(): each
button and key, skip, and the next clip. Invented data; test browsers run audio-free (tests/browser_flags.py).
SIZEUP_SHOTS=<dir>: also writes screenshots at desktop and phone width."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "sizeup" / "web" / "static"


def clip(n, text, key="tg:307", channel="Fire/EMS 15"):
    return {"traffic_id": f"c{n}", "key": key, "start": 1_800_000_000 + n, "end": 1_800_000_006 + n, "channel": channel,
            "talkgroup": 307, "system": "westchester", "talker": "60 Control", "pick": "random",
            "prefill": {"text": text, "engine": "aws-transcribe"}}


CLIPS = [clip(1, "engine 97 respond to 12 sample road for a water condition"), clip(2, "ladder 91 on scene"),
         clip(3, ""), clip(4, "engine 98 returning", "South 2", "South 2")]
CHANNELS = [{"key": k, "label": l, "done": d, "target": 75} for k, l, d in
            (("tg:307", "Fire/EMS 15", 12), ("South 2", "South 2", 3), ("HPN Tower", "HPN Tower", 0),
             ("p25:mrrs:9211", "PD Dispatch", 0))]

STUBS = """
window.posts = []; window.gets = []; window.played = [];
window.el = (tag, c, t) => { const e = document.createElement(tag); if (c) e.className = c;
                             if (t !== undefined && t !== null) e.textContent = t; return e; };
window.operator = () => "KM";
window.fmtTime = () => "Jan 1 14:05";
window.chName = (d) => d.channel;
window.player = { pause() {} };
window.play = (u) => played.push(u);
window.stopPlay = () => {};
window.api = async (m, p, b) => {
  if (m === "POST") { posts.push([p.split("/").pop(), b]); return { ok: true }; }
  gets.push(p);
  const skip = p.split("skip=")[1].split(",");
  const used = new Set(posts.map((x) => x[0]));
  return { channels: CHANNELS, clips: CLIPS.filter((c) => !used.has(c.traffic_id) && !skip.includes(c.traffic_id)) };
};
"""


@pytest.fixture(scope="module")
def browser():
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


def open_queue(browser, width, height):
    ctx = browser.new_context(viewport={"width": width, "height": height})
    pg = ctx.new_page()
    pg.set_default_timeout(10000)
    pg.route("**/*", lambda route: route.abort())
    pg.set_content('<!DOCTYPE html><html data-theme="dark"><head><meta name="viewport" content="width=device-width">'
                   "</head><body></body></html>")
    for css in ("style.css", "cad.css"):
        pg.add_style_tag(content=(STATIC / css).read_text())
    pg.add_script_tag(content=STUBS + f"window.CLIPS = {json.dumps(CLIPS)}; window.CHANNELS = {json.dumps(CHANNELS)};")
    for js in ("icons.js", "ui.js", "stt-fix.js"):
        pg.add_script_tag(content=(STATIC / js).read_text())
    pg.evaluate("SttFix.queue()")
    pg.wait_for_selector("textarea:not([disabled])")
    return ctx, pg


def test_the_buttons_and_keys(browser):
    ctx, pg = open_queue(browser, 1366, 800)
    try:
        area = pg.locator("textarea")

        def at(text):
            pg.wait_for_function("t => document.querySelector('textarea').value === t && "
                                 "!document.querySelector('.dialog-foot .primary').disabled", arg=text)
        at(CLIPS[0]["prefill"]["text"])
        assert pg.evaluate("played") == ["/api/audio/c1.wav"]
        pg.keyboard.press("Alt+p")
        assert pg.evaluate("played.length") == 2
        area.fill("Engine 97 respond to 12 Sample Road")
        pg.keyboard.press("Enter")                                   # save
        at("ladder 91 on scene")
        pg.keyboard.press("Alt+a")                                   # right as is
        at("")
        assert pg.get_by_role("button", name="Right as is").is_disabled()
        pg.keyboard.press("Alt+c")                                   # can't tell
        at("engine 98 returning")
        pg.get_by_role("button", name="Skip").click()                # only the skipped one is left: offered again
        pg.wait_for_function("gets.length >= 3")
        at("engine 98 returning")
        posts = pg.evaluate("posts")
        assert [(i, b.get("corrected"), b.get("queue"), b.get("cant")) for i, b in posts] == [
            ("c1", "Engine 97 respond to 12 Sample Road", True, None), ("c2", "ladder 91 on scene", True, None),
            ("c3", None, None, True)]
        assert "Fire/EMS 15 14/75" in pg.locator(".dialog-body").inner_text()
        pg.keyboard.press("Escape")
        assert pg.locator(".overlay").count() == 0
    finally:
        ctx.close()


@pytest.mark.parametrize("name, width, height", [("desktop", 1366, 800), ("phone", 390, 780)])
def test_it_fits(browser, name, width, height):
    ctx, pg = open_queue(browser, width, height)
    try:
        box = pg.locator(".dialog").bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= width
        assert pg.evaluate("document.querySelector('.dialog').scrollWidth <= document.querySelector('.dialog').clientWidth")
        for b in pg.locator(".dialog-foot button").all():
            r = b.bounding_box()
            assert r["x"] >= box["x"] and r["x"] + r["width"] <= box["x"] + box["width"] + 0.5
        if shots := os.environ.get("SIZEUP_SHOTS"):
            pg.screenshot(path=str(Path(shots) / f"queue-{name}.png"))
    finally:
        ctx.close()
