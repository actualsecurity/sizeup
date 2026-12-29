"""The console's live player in a browser (sizeup/web/static/live-player.js, cad.html's #lp): one click turns it on and
allows sound, what plays goes on while the dispatcher moves between Overview, Incident, Radio, Search and Settings (the
same clip, never restarted), a Priority transmission interrupts a Normal one (which resumes after) or waits for it, as
chosen in Listening, a person's choices go to the hub (/api/me/prefs/listen) and come back from it, a channel's level is
set from the Radio rail, and M / ] mute and skip.

Headless Chromium against a real WebServer and CAD (skipped where Playwright isn't installed, as on CI). The radio log's
answers (/api/cad/comms) and the clips are this test's own: invented rows and tones, released one by one as if heard.
SIZEUP_SHOTS=<dir> saves screenshots."""
import io
import json
import math
import os
import struct
import time
import wave
from urllib.parse import parse_qs, urlparse

import pytest

from tests.test_reminders_ui import WHO, browser  # noqa: F401  (fixture)
from tests.test_settings_no_redraw import Site

SHOTS = os.environ.get("SIZEUP_SHOTS", "")


def tone(seconds: float, hz: int = 440) -> bytes:
    """A quiet sine tone as a WAV (8 kHz, 16 bit, mono)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"".join(struct.pack("<h", int(2000 * math.sin(2 * math.pi * hz * i / 8000)))
                               for i in range(int(8000 * seconds))))
    return buf.getvalue()


class Air:
    """The radio log as this test hears it: rows released by heard(), each with its clip's length."""

    def __init__(self):
        self.rows, self.pending, self.secs, self.cursor, self.puts = [], [], {}, 1, []
        self.prefs = {"signed_in": False, "id": None, "prefs": {}}

    def heard(self, rid, source, service, ours, seconds, channel, talker="", **kw):
        t = {"id": rid, "kind": "radio", "source": source, "service": service, "ours": int(ours), "main": bool(ours),
             "system": source.split(":")[1] if source.startswith("p25:") else "analog", "channel": channel,
             "talker": talker, "start": time.time(), "has_audio": True, "status": "", "text": "", **kw}
        self.secs[rid] = seconds
        self.pending.append(t)
        return t

    def comms(self, route):
        q = parse_qs(urlparse(route.request.url).query)
        if "changed" in q:
            rows, self.pending = self.pending, []
            self.rows += rows
            self.cursor += len(rows)
            body = {"rows": rows, "cursor": self.cursor, "reload": False, "gone": []}
        elif "at" in q:                                          # a page around that time on those sources
            at, srcs = float(q["at"][0]), set(",".join(q.get("source", [])).split(","))
            rows = [t for t in self.rows if t["source"] in srcs and abs(t["start"] - at) <= 60][-20:]
            body = {"rows": rows, "cursor": self.cursor, "older": False, "next": "", "reload": False, "gone": []}
        else:
            body = {"rows": self.rows[-20:], "cursor": self.cursor, "older": False, "next": "", "reload": False, "gone": []}
        route.fulfill(status=200, body=json.dumps(body), content_type="application/json")

    def audio(self, route):
        """As the hub answers (sizeup/web/server.py byte_range): the whole clip, or the byte range asked for (a browser
        seeks in a clip only when it is answered ranges)."""
        from sizeup.web.server import byte_range
        rid = urlparse(route.request.url).path.rsplit("/", 1)[-1].removesuffix(".wav")
        wav = tone(self.secs.get(rid, 1.0))
        part = byte_range((route.request.headers.get("range") or "").replace(" ", ""), len(wav))
        if not part:
            route.fulfill(status=200, body=wav, content_type="audio/wav", headers={"Accept-Ranges": "bytes"})
        else:
            lo, hi = part
            route.fulfill(status=206, body=wav[lo:hi + 1], content_type="audio/wav", headers={
                "Accept-Ranges": "bytes", "Content-Range": f"bytes {lo}-{hi}/{len(wav)}"})

    def me(self, route):
        if route.request.method == "PUT":
            ns, body = route.request.url.rsplit("/", 1)[-1], json.loads(route.request.post_data)
            self.puts.append((ns, body))
            self.prefs["prefs"][ns] = body                       # as the hub keeps it
            route.fulfill(status=200, body=json.dumps({"ok": True}), content_type="application/json")
        else:
            route.fulfill(status=200, body=json.dumps(self.prefs), content_type="application/json")


# the department's views as the tree brings them (sizeup/cad/radioviews.py SEED: none set), Our calls renamed
SEED = [{"id": "ours", "name": "PCFD Primary", "mark": "F", "color": "", "filter": {"ours": True}},
        {"id": "police", "name": "Police", "mark": "P", "color": "", "filter": {"services": ["police"]}},
        {"id": "transit", "name": "Transit", "mark": "T", "color": "", "filter": {"services": ["transit"]}},
        {"id": "all", "name": "All", "mark": "∗", "color": "", "filter": {}}]
SOURCES = {"rev": "s1", "now": 0, "live": [], "folders": None, "services": {},
           "views": {"rev": "v1", "custom": True, "views": SEED}, "sources": [
    {"key": "fm:FG1", "system": "analog", "system_label": "Analog", "group": "Analog", "name": "FG1", "service": "fire",
     "tier": "", "ours": True, "mutable": False, "last": 0, "counts": [], "mhz": 154.1},
    {"key": "p25:westchester:1111", "system": "westchester", "system_label": "County", "group": "Fire", "name": "Fire Dispatch",
     "service": "fire", "tier": "text", "ours": True, "mutable": False, "talkgroup": 1111, "last": 0, "counts": []},
    {"key": "p25:westchester:2222", "system": "westchester", "system_label": "County", "group": "Law", "name": "PD Main",
     "service": "police", "tier": "text", "ours": False, "mutable": True, "talkgroup": 2222, "last": 0, "counts": []},
]}


@pytest.fixture
def site(tmp_path, monkeypatch):
    from sizeup.cad.automode import AutoDispatch
    monkeypatch.setattr(AutoDispatch, "hand_dispatch", lambda self: None)
    s = Site(tmp_path, monkeypatch)
    yield s
    s.ws.shutdown()


def open_console(browser, site, air, path="/cad"):  # noqa: F811
    ctx = browser.new_context(viewport={"width": 1600, "height": 1000}, color_scheme="dark")
    pg = ctx.new_page()
    pg.set_default_timeout(15000)
    pg.route(lambda url: not url.startswith(site.base), lambda route: route.abort())
    pg.route(site.base + "/api/cad/whoami", lambda route: route.fulfill(status=200, body=json.dumps(WHO), content_type="application/json"))
    pg.route(lambda url: "/api/cad/comms?" in url, air.comms)
    pg.route(lambda url: "/api/cad/comms/sources" in url, lambda route: route.fulfill(
        status=200, body=json.dumps({**SOURCES, "now": time.time()}), content_type="application/json"))
    pg.route(lambda url: "/api/audio/" in url, air.audio)
    pg.route(lambda url: "/api/me/prefs" in url, air.me)
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.add_init_script("try { localStorage.setItem('sizeup.cad.operator', 'JD'); } catch (e) {}")
    pg.goto(site.base + path)
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && window.LivePlayer")
    return pg


def push(pg):
    """The state push says the radio log moved (as the hub's comms_rev does when a transmission is logged)."""
    pg.evaluate("() => { cad.state = Object.assign({}, cad.state, { comms_rev: 'r' + Math.random() }); for (const f of cad.hooks) f(); }")


def debug(pg):
    return pg.evaluate("() => LivePlayer.debug")


def wait(pg, js, timeout=10000):
    try:
        pg.wait_for_function(js, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"never true: {js}; the page: errors {getattr(pg, 'errors', None)}; #rn-tree: "
                             f"{pg.evaluate('(document.querySelector(`#rn-tree`)?.innerHTML || `none`).slice(0, 600)')}") from e


def listen_on(pg):
    pg.click("#lp-on")
    wait(pg, "() => LivePlayer.armed && LivePlayer.debug.cursor !== null")
    assert pg.is_visible("#lp")


def test_live_audio_follows_the_dispatcher_across_views(browser, site):  # noqa: F811
    air = Air()
    air.heard("old-1", "fm:FG1", "fire", True, 1, "FG1")          # heard before Listen: never played
    pg = open_console(browser, site, air)
    assert not pg.is_visible("#lp")
    listen_on(pg)
    air.heard("tx-1", "fm:FG1", "fire", True, 6, "FG1", talker="E60")
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'tx-1' && LivePlayer.debug.t > 0.3")
    assert "FG1" in pg.inner_text("#lp-now") and "E60" in pg.inner_text("#lp-now")
    last = debug(pg)["t"]
    for go in ("#overview-open", "#dispatch-open", "#radio-open", "#search-open", "#settings-open", "#overview-open"):
        pg.click(go)
        pg.wait_for_timeout(250)
        d = debug(pg)
        assert d["playing"] == "tx-1", go
        assert d["t"] >= last, f"restarted on {go}"       # the same clip, on from where it was
        last = d["t"]
        assert pg.is_visible("#lp"), go
    if SHOTS:
        pg.click("#overview-open")
        pg.screenshot(path=f"{SHOTS}/live-player-overview.png")
    assert pg.evaluate("() => document.querySelectorAll('#lp').length") == 1
    assert not pg.errors, pg.errors


def test_priority_interrupts_a_normal_one_then_it_resumes(browser, site):  # noqa: F811
    air = Air()
    air.prefs = {"signed_in": True, "id": 7, "prefs": {"listen": {"rules": {"ours": "priority", "svc:police": "normal"}}}}
    pg = open_console(browser, site, air)
    listen_on(pg)
    air.heard("pd-1", "p25:westchester:2222", "police", False, 6, "PD Main", talkgroup=2222)
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'pd-1' && LivePlayer.debug.t > 0.5")
    air.heard("fg-1", "fm:FG1", "fire", True, 1, "FG1")
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'fg-1'")
    d = debug(pg)
    assert d["paused"] == "pd-1" and d["under"] == "pd-1"          # paused where it was, on its own element
    assert pg.inner_text("#lp-queue") == "+1"
    assert pg.is_visible("#lp-now .lp-p")                         # the P badge on what plays
    wait(pg, "() => LivePlayer.debug.playing === 'pd-1'")          # FG1 done: the police one resumes ...
    assert debug(pg)["t"] > 0.4                                    # ... from where it stopped
    assert not pg.errors, pg.errors


def test_queue_mode_lets_the_normal_one_finish_and_off_is_never_played(browser, site):  # noqa: F811
    air = Air()
    air.prefs = {"signed_in": True, "id": 7, "prefs": {"listen": {"rules": {"ours": "priority", "svc:police": "normal"},
                                                                  "mode": "queue"}}}
    pg = open_console(browser, site, air)
    listen_on(pg)
    air.heard("pd-1", "p25:westchester:2222", "police", False, 2, "PD Main")
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'pd-1'")
    air.heard("tr-1", "p25:metro:3333", "transit", False, 1, "Bus Ops")     # Off: never queued
    air.heard("fg-1", "fm:FG1", "fire", True, 1, "FG1")
    push(pg)
    wait(pg, "() => LivePlayer.debug.priority === 1")
    assert debug(pg)["playing"] == "pd-1"                          # it waits for the Normal one
    wait(pg, "() => LivePlayer.debug.playing === 'fg-1'")
    wait(pg, "() => !LivePlayer.debug.playing")
    assert debug(pg)["normal"] == 0 and debug(pg)["priority"] == 0
    assert not pg.errors, pg.errors


def test_listening_choices_go_to_the_hub_and_come_back(browser, site):  # noqa: F811
    air = Air()
    air.prefs = {"signed_in": True, "id": 7, "prefs": {"listen": {"rules": {"ours": "priority", "sys:metro": "normal"},
                                                                  "max_age": 90}}}
    pg = open_console(browser, site, air)
    listen_on(pg)
    pg.click("#lp-set")
    wait(pg, "() => document.querySelector('#lp-panel [data-target=\"view:police\"]')")
    assert pg.input_value("#lp-maxage") == "90"                    # the hub's copy, not the defaults
    pg.select_option('#lp-panel [data-target="view:police"]', "normal")
    pg.click('#lp-panel [data-mode="duck"]')
    pg.click("#lp-ours")                                           # a quick toggle
    deadline = time.time() + 6
    while time.time() < deadline and not (air.puts and air.puts[-1][1].get("ours_only")):
        pg.wait_for_timeout(200)
    ns, body = air.puts[-1]
    assert ns == "listen"
    # (the rule from before the views, "ours", moved to the Our calls view's)
    assert body == {"rules": {"view:ours": "priority", "sys:metro": "normal", "view:police": "normal"}, "mode": "duck",
                    "max_age": 90, "ours_only": True, "live": True}
    assert len(air.puts) <= 2                                      # a burst of clicks: one write (two at most)
    if SHOTS:
        pg.screenshot(path=f"{SHOTS}/live-player-listening.png")
    pg.keyboard.press("Escape")
    assert pg.is_hidden("#lp-panel")
    # another browser (its own storage): the hub's copy
    pg2 = open_console(browser, site, air)
    pg2.wait_for_function("() => LivePlayer.prefs.mode === 'duck' && LivePlayer.prefs.ours_only === true")
    assert not pg.errors and not pg2.errors


def test_a_channels_level_from_the_radio_rail(browser, site):  # noqa: F811
    air = Air()
    air.prefs = {"signed_in": True, "id": 7, "prefs": {}}
    pg = open_console(browser, site, air, "/cad#radio?ui=2")
    wait(pg, "() => document.querySelector('#rn-tree [data-listen=\"p25:westchester:2222\"]')")
    b = '#rn-tree [data-listen="p25:westchester:2222"]'
    assert pg.inner_text(b).strip() == "–"                         # police: Off for a new person
    assert pg.inner_text('#rn-tree [data-listen="fm:FG1"]').strip() == "P"
    pg.click(b)
    pg.click('#ui-menu .menu-item:has-text("Priority")')
    wait(pg, f"() => document.querySelector('{b}').textContent.trim() === 'P'")
    assert pg.evaluate("() => LivePlayer.prefs.rules['src:p25:westchester:2222']") == "priority"
    if SHOTS:
        pg.screenshot(path=f"{SHOTS}/live-player-rail.png")
    deadline = time.time() + 6
    while time.time() < deadline and not air.puts:
        pg.wait_for_timeout(200)
    assert air.puts and air.puts[-1][1]["rules"]["src:p25:westchester:2222"] == "priority"
    assert not pg.errors, pg.errors


def test_keys_mute_and_skip(browser, site):  # noqa: F811
    air = Air()
    pg = open_console(browser, site, air)
    listen_on(pg)
    air.heard("fg-1", "fm:FG1", "fire", True, 5, "FG1")
    air.heard("fg-2", "fm:FG1", "fire", True, 5, "FG1")
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'fg-1'")
    pg.keyboard.press("m")
    assert pg.get_attribute("#lp-mute", "aria-pressed") == "true"
    pg.keyboard.press("]")
    wait(pg, "() => LivePlayer.debug.playing === 'fg-2'")
    pg.keyboard.press("m")
    assert pg.get_attribute("#lp-mute", "aria-pressed") == "false"
    pg.click("#lp-off")
    assert not pg.is_visible("#lp") and pg.get_attribute("#lp-on", "aria-pressed") == "false"
    assert not pg.errors, pg.errors


def test_listening_is_the_rails_views_and_a_rename_follows_at_once(browser, site):  # noqa: F811
    """Listening's groups are the person's Radio views (names, badges, order); the quick toggle is the Our calls view's
    (by its id, named as it is now); its hover lists the Main channels with where to change them. No Mute police, and
    no Listen on the Radio view (the header's is the one)."""
    air = Air()
    air.prefs = {"signed_in": True, "id": 7, "prefs": {}}
    pg = open_console(browser, site, air)
    listen_on(pg)
    wait(pg, "() => document.querySelector('#lp-ours').textContent === 'PCFD Primary only'")
    assert not pg.query_selector("#lp-police") and not pg.query_selector("#rv-live")
    tip = pg.get_attribute("#lp-ours", "title")
    assert "Main: FG1, Fire Dispatch" in tip and "Settings › App › Radio › Views" in tip and "Settings › App › Radio › Channels" in tip
    pg.click("#lp-set")
    wait(pg, "() => document.querySelector('#lp-panel [data-target=\"view:ours\"]')")
    names = pg.eval_on_selector_all("#lp-panel .lp-rule .trunc", "ns => ns.map((n) => n.textContent)")
    # the rail's views: Transit has no channel in this tree, so neither the rail nor Listening shows it
    assert names[:3] == ["PCFD Primary", "Police", "All"] and "Transit" not in names
    assert not pg.query_selector('#lp-panel [data-target^="svc:"]')                # no hard-coded service groups
    assert pg.get_attribute('#lp-panel a[href="#settings/app/radio/channels"]', "title").startswith("Which channels are Main")
    if SHOTS:
        pg.screenshot(path=f"{SHOTS}/our-calls-listening.png")
    # renamed in the rail's editor (or Settings > Radios > Views): Listening and the toggle follow, its level kept
    pg.evaluate("""() => RadioViews.setShared({ rev: "v2", custom: true, views: RadioViews.every().map((v) =>
                     v.id === "ours" ? { ...v, name: "Engine Co" } : v) })""")
    wait(pg, "() => document.querySelector('#lp-ours').textContent === 'Engine Co only'")
    wait(pg, "() => [...document.querySelectorAll('#lp-panel .lp-rule .trunc')].some((n) => n.textContent === 'Engine Co')")
    assert pg.input_value('#lp-panel [data-target="view:ours"]') == "priority"
    # a view hidden by this person: off the list; one with a level still decides, so it stays, dimmed, to change
    pg.evaluate("() => RadioViews.setMine({ ...RadioViews.mine(), hidden: ['all'] })")
    wait(pg, "() => !document.querySelector('#lp-panel [data-target=\"view:all\"]')")
    pg.select_option('#lp-panel [data-target="view:police"]', "normal")
    pg.evaluate("() => RadioViews.setMine({ ...RadioViews.mine(), hidden: ['all', 'police'] })")
    wait(pg, "() => [...document.querySelectorAll('#lp-panel .lp-hid .trunc')].some((n) => n.textContent === 'Police (hidden)')")
    assert not pg.errors, pg.errors


def test_live_is_on_by_default_kept_on_the_hub_and_follows_the_person(browser, site):  # noqa: F811
    """The dock's Live: on for a new person; off goes to the hub (listen.live) and comes back on a reload, in another
    browser, and in this browser's other tabs at once. Its explanation is the hover only: the dock's words never change."""
    air = Air()
    air.prefs = {"signed_in": True, "id": 7, "prefs": {}}
    pg = open_console(browser, site, air)
    listen_on(pg)
    assert pg.evaluate("() => LivePlayer.prefs.live") is True
    assert pg.get_attribute("#lp-live", "aria-pressed") == "true"
    assert pg.evaluate("() => document.getElementById('lp-live').tagName") == "BUTTON"
    on_title = pg.get_attribute("#lp-live", "title")
    text_on = pg.inner_text("#lp")
    tab2 = pg.context.new_page()                                  # this browser's other tab
    tab2.route(lambda url: "/api/me/prefs" in url, air.me)
    tab2.route(lambda url: "/api/cad/comms" in url, air.comms)
    tab2.route(lambda url: "/api/cad/whoami" in url, lambda route: route.fulfill(
        status=200, body=json.dumps(WHO), content_type="application/json"))
    tab2.goto(site.base + "/cad")
    tab2.wait_for_function("typeof cad !== 'undefined' && window.LivePlayer && LivePlayer.prefs.live === true")
    pg.focus("#lp-live")
    pg.keyboard.press("Enter")                                    # keyboard: a button
    wait(pg, "() => LivePlayer.prefs.live === false")
    assert pg.get_attribute("#lp-live", "aria-pressed") == "false"
    off_title = pg.get_attribute("#lp-live", "title")
    assert on_title and off_title and on_title != off_title
    assert pg.inner_text("#lp") == text_on                        # no new on-screen text: the hover says it
    assert pg.inner_text("#lp-live").strip() == "Live"
    tab2.wait_for_function("() => LivePlayer.prefs.live === false", timeout=3000)
    deadline = time.time() + 6
    while time.time() < deadline and not air.puts:
        pg.wait_for_timeout(200)
    assert air.puts and air.puts[-1][0] == "listen" and air.puts[-1][1]["live"] is False
    pg2 = open_console(browser, site, air)                         # another device: the hub's copy
    pg2.wait_for_function("() => LivePlayer.prefs.live === false")
    assert pg2.get_attribute("#lp-live", "aria-pressed") == "false"
    pg.reload()
    pg.wait_for_function("typeof cad !== 'undefined' && window.LivePlayer && LivePlayer.prefs.live === false")
    assert not pg.errors and not pg2.errors


def test_a_tab_loading_while_a_click_is_unsaved_never_undoes_it(browser, site):  # noqa: F811
    """#1044 review: tab A clicks Live; before its PUT is on the hub, tab B (this browser) loads, takes the hub's older
    copy and writes it to this browser's storage. A ignores that (its click is not saved yet), its PUT keeps the click,
    and once saved B follows A."""
    air = Air()
    air.prefs = {"signed_in": True, "id": 7, "prefs": {"listen": {"rules": {"view:ours": "priority"}}}}
    pg = open_console(browser, site, air)
    listen_on(pg)
    held = []
    pg.route(lambda url: "/api/me/prefs/" in url, lambda route: held.append(route) if route.request.method == "PUT"
             else air.me(route))
    pg.click("#lp-live")
    wait(pg, "() => LivePlayer.prefs.live === false")
    tab2 = pg.context.new_page()                                  # loads now: the hub still has the older copy
    tab2.route(lambda url: "/api/me/prefs" in url, air.me)
    tab2.route(lambda url: "/api/cad/comms" in url, air.comms)
    tab2.route(lambda url: "/api/cad/whoami" in url, lambda route: route.fulfill(
        status=200, body=json.dumps(WHO), content_type="application/json"))
    tab2.goto(site.base + "/cad")
    tab2.wait_for_function("typeof cad !== 'undefined' && window.LivePlayer && LivePlayer.prefs.live === true")
    tab2.wait_for_function("() => JSON.parse(localStorage.getItem('sizeup.cad.listen')).live === true")
    deadline = time.time() + 6
    while time.time() < deadline and not held:
        pg.wait_for_timeout(100)
    assert held, "A's PUT never went"
    assert pg.evaluate("() => LivePlayer.prefs.live") is False    # B's older copy did not undo A's click
    for r in held:
        air.me(r)
    assert air.prefs["prefs"]["listen"]["live"] is False         # the hub keeps the click
    tab2.wait_for_function("() => LivePlayer.prefs.live === false", timeout=5000)     # B follows once it is saved
    assert pg.evaluate("() => LivePlayer.prefs.live") is False
    assert not pg.errors


# -- a recorded clip played muted (or at volume 0) is not heard (2026-12-14) ------------------------------------------
def silence(pg, how, on=True):
    if how == "mute":
        if (pg.get_attribute("#lp-mute", "aria-pressed") == "true") != on:
            pg.click("#lp-mute")
    else:                                              # the volume slider at 0 % (and back to 80 %)
        pg.evaluate("""(v) => { const s = document.getElementById("lp-vol"); s.value = String(v);
            s.dispatchEvent(new Event("input", { bubbles: true })); }""", 0 if on else 80)


def watch_plays(pg, rid, muting=False):
    """Every play of rid's clip in this page: window.plays counts them, window.clip is its element; muting: muted in
    the first one's own play() call, so at its start however slow the machine (a click from here could land after a
    short clip had played out, then heard and rightly not owed)."""
    pg.evaluate("""([rid, muting]) => { window.plays = 0; const play = HTMLMediaElement.prototype.play;
        HTMLMediaElement.prototype.play = function () { const r = play.call(this);
            if (this.src.includes(rid)) { window.clip = this;
                if (!window.plays++ && muting) document.querySelector("#lp-mute").click(); }
            return r; }; }""", [rid, muting])


def silence_near_end(pg, how, left=0.1):
    """Muted with the clip left s from its end: moved there and muted in one step of the page. Waiting for that moment
    from here missed it on a loaded machine."""
    pg.evaluate("""([how, left]) => { window.clip.currentTime = window.clip.duration - left;
        if (how === "mute") document.querySelector("#lp-mute").click();
        else { const s = document.getElementById("lp-vol"); s.value = "0";
            s.dispatchEvent(new Event("input", { bubbles: true })); } }""", [how, left])


def never_plays(pg, rid, seconds=2.0):
    end = time.time() + seconds
    while time.time() < end:
        assert pg.evaluate("() => LivePlayer.debug.playing") != rid
        pg.wait_for_timeout(50)


@pytest.mark.parametrize("how", ["mute", "volume"])
def test_a_clip_muted_mid_play_goes_back_to_the_mute_on_unmute(browser, site, how):  # noqa: F811
    """Still playing when sound is back: it goes back at once to 0.5 s before where the mute began and plays on."""
    air = Air()
    pg = open_console(browser, site, air)
    listen_on(pg)
    air.heard("fg-1", "fm:FG1", "fire", True, 6, "FG1")
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'fg-1' && LivePlayer.debug.t > 1.5")
    silence(pg, how)
    m = pg.evaluate("() => LivePlayer.clipMute")
    assert 1.5 <= m < 2.2, m
    wait(pg, "() => LivePlayer.debug.t > 3.2")
    silence(pg, how, on=False)
    t = pg.evaluate("() => LivePlayer.debug.t")
    assert m - 0.6 <= t < m, (t, m)                    # from the mute less 0.5 s, never where it had got to
    assert pg.evaluate("() => LivePlayer.clipMute") is None
    wait(pg, "() => !LivePlayer.debug.playing", timeout=12000)
    never_plays(pg, "fg-1", 1.5)                       # heard from there to its end: once
    assert not pg.errors, pg.errors


@pytest.mark.parametrize("how", ["mute", "volume"])
def test_a_clip_played_all_muted_plays_whole_after_unmute_and_nothing_before(browser, site, how):  # noqa: F811
    """Muted from its start to its end: owed whole; it goes to the head of the queue once sound is back."""
    air = Air()
    pg = open_console(browser, site, air)
    listen_on(pg)
    silence(pg, how)
    air.heard("fg-1", "fm:FG1", "fire", True, 1.5, "FG1")
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'fg-1'")
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    assert pg.evaluate("() => LivePlayer.mutedOwed") == [{"id": "fg-1", "at": 0}]
    never_plays(pg, "fg-1", 1.0)                       # never again while still muted
    silence(pg, how, on=False)
    wait(pg, "() => LivePlayer.debug.playing === 'fg-1'")
    assert pg.evaluate("() => LivePlayer.debug.t") < 0.6           # whole
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    assert pg.evaluate("() => LivePlayer.mutedOwed") == []
    assert not pg.errors, pg.errors


@pytest.mark.parametrize("how", ["mute", "volume"])
@pytest.mark.parametrize("when", ["after", "end"])
def test_a_clip_heard_before_the_mute_never_plays_again(browser, site, how, when):  # noqa: F811
    """after: muted once it had ended; end: muted in its last 0.25 s. Heard either way: nothing replays on unmute."""
    air = Air()
    pg = open_console(browser, site, air)
    listen_on(pg)
    watch_plays(pg, "fg-1")
    air.heard("fg-1", "fm:FG1", "fire", True, 6.0 if when == "end" else 2.0, "FG1")
    push(pg)
    if when == "end":
        wait(pg, "() => LivePlayer.debug.playing === 'fg-1' && LivePlayer.debug.t > 0.2")
        silence_near_end(pg, how)
    else:
        wait(pg, "() => window.plays === 1 && !LivePlayer.debug.playing", timeout=8000)
        silence(pg, how)
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    assert pg.evaluate("() => LivePlayer.mutedOwed") == []
    silence(pg, how, on=False)
    never_plays(pg, "fg-1", 2.0)
    assert not pg.errors, pg.errors


def test_a_clip_that_ended_muted_is_still_owed_after_a_reload(browser, site):  # noqa: F811
    """The carry across a reload: a clip played muted and not heard yet is carried; once sound is back and the tab is
    armed again (Tap for sound), it plays, from 0.5 s before its mute."""
    air = Air()
    pg = open_console(browser, site, air)
    listen_on(pg)
    air.heard("fg-1", "fm:FG1", "fire", True, 3.0, "FG1")
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'fg-1' && LivePlayer.debug.t > 1.2")
    silence(pg, "mute")
    m = pg.evaluate("() => LivePlayer.clipMute")
    wait(pg, "() => !LivePlayer.debug.playing", timeout=8000)
    assert pg.evaluate("() => LivePlayer.mutedOwed")[0]["at"] == pytest.approx(m - 0.5, abs=0.01)
    pg.reload()
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && window.LivePlayer")
    assert pg.evaluate("() => LivePlayer.carry") == {"streams": [], "clips": ["fg-1"]}
    pg.keyboard.press("m")                             # sound back (this device's mute was kept over the reload)
    assert pg.get_attribute("#lp-mute", "aria-pressed") == "false"
    listen_on(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'fg-1' && LivePlayer.debug.t > 0")
    t = pg.evaluate("() => LivePlayer.debug.t")
    assert m - 0.6 <= t < m, (t, m)
    assert not pg.errors, pg.errors


@pytest.mark.parametrize("by", ["priority", "tone"])
def test_a_ducked_clip_still_counts_as_heard(browser, site, by):  # noqa: F811
    """Ducking is never a mute: a Normal clip under a Priority one (duck mode), or under a console tone, plays on
    quieter and is heard: never owed, never replayed."""
    air = Air()
    air.prefs = {"signed_in": True, "id": 7, "prefs": {"listen": {"rules": {"ours": "priority", "svc:police": "normal"},
                                                                  "mode": "duck"}}}
    pg = open_console(browser, site, air)
    listen_on(pg)
    air.heard("pd-1", "p25:westchester:2222", "police", False, 3, "PD Main", talkgroup=2222)
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'pd-1' && LivePlayer.debug.t > 0.5")
    if by == "priority":
        air.heard("fg-1", "fm:FG1", "fire", True, 1, "FG1")
        push(pg)
        wait(pg, "() => LivePlayer.debug.playing === 'fg-1' && LivePlayer.debug.under === 'pd-1'")
    else:
        pg.evaluate("() => LivePlayer.duck(1500)")
    assert pg.evaluate("() => LivePlayer.clipMute") is None
    wait(pg, "() => !LivePlayer.debug.playing", timeout=10000)
    assert pg.evaluate("() => LivePlayer.mutedOwed") == []
    never_plays(pg, "pd-1", 1.5)
    assert not pg.errors, pg.errors


def test_a_clip_resumed_partway_while_muted_is_owed_from_where_it_resumed(browser, site):  # noqa: F811
    """A Normal clip sent back to the queue partway (the browser refused sound for a Priority one: requeued) resumes
    from where it stopped; muted from there to its end, it is owed from that point, never from its start (what played
    before was heard)."""
    air = Air()
    air.prefs = {"signed_in": True, "id": 7, "prefs": {"listen": {"rules": {"ours": "priority", "svc:police": "normal"}}}}
    pg = open_console(browser, site, air)
    listen_on(pg)
    air.heard("pd-1", "p25:westchester:2222", "police", False, 3.5, "PD Main", talkgroup=2222)
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'pd-1' && LivePlayer.debug.t > 1.5")
    pg.evaluate("""() => { const real = HTMLMediaElement.prototype.play; let once = true;
        HTMLMediaElement.prototype.play = function () {
          if (once) { once = false; return Promise.reject(Object.assign(new Error("no"), { name: "NotAllowedError" })); }
          return real.call(this); }; }""")
    air.heard("fg-1", "fm:FG1", "fire", True, 1.0, "FG1")
    push(pg)
    wait(pg, "() => !LivePlayer.armed && LivePlayer.debug.paused === 'pd-1'")
    silence(pg, "mute")
    pg.click("#lp-on")                                 # Tap for sound: FG1, then pd-1 from where it stopped, muted
    wait(pg, "() => LivePlayer.armed")
    wait(pg, "() => LivePlayer.mutedOwed.some((x) => x.id === 'pd-1')", timeout=12000)
    at = next(x["at"] for x in pg.evaluate("() => LivePlayer.mutedOwed") if x["id"] == "pd-1")
    assert 1.4 <= at < 2.6, at                         # from where it resumed, not 0
    assert not pg.errors, pg.errors


def refuse_play_once(pg):
    pg.evaluate("""() => { const real = HTMLMediaElement.prototype.play; let once = true;
        HTMLMediaElement.prototype.play = function () {
          if (once) { once = false; return Promise.reject(Object.assign(new Error("no"), { name: "NotAllowedError" })); }
          return real.call(this); }; }""")


POLICE_NORMAL = {"ours": "priority", "svc:police": "normal"}


def test_a_muted_normal_clip_too_old_after_a_priority_one_is_owed_not_dropped(browser, site):  # noqa: F811
    """Review of #1195: a Normal clip muted partway, interrupted by a Priority one, and past Max age when that ends
    would be dropped (its muted part lost): it is owed from its mute instead, and plays from there on unmute."""
    air = Air()
    air.prefs = {"signed_in": True, "id": 7, "prefs": {"listen": {"rules": POLICE_NORMAL, "max_age": 10}}}
    pg = open_console(browser, site, air)
    listen_on(pg)
    air.heard("pd-1", "p25:westchester:2222", "police", False, 6, "PD Main", talkgroup=2222, start=time.time() - 7.5)
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'pd-1' && LivePlayer.debug.t > 1.2")
    silence(pg, "mute")
    m = pg.evaluate("() => LivePlayer.clipMute")
    air.heard("fg-1", "fm:FG1", "fire", True, 3.0, "FG1")
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'fg-1' && LivePlayer.debug.paused === 'pd-1'")
    wait(pg, "() => !LivePlayer.debug.playing", timeout=10000)         # fg-1 done; pd-1 too old now
    owed = pg.evaluate("() => LivePlayer.mutedOwed")
    assert [x["id"] for x in owed] == ["fg-1", "pd-1"], owed
    assert owed[1]["at"] == pytest.approx(m - 0.5, abs=0.01)
    silence(pg, "mute", on=False)
    wait(pg, "() => LivePlayer.debug.playing === 'pd-1' && LivePlayer.debug.t > 0", timeout=10000)   # after fg-1
    t = pg.evaluate("() => LivePlayer.debug.t")
    assert m - 0.6 <= t < m, (t, m)
    assert not pg.errors, pg.errors


def test_a_muted_clip_sent_back_to_the_queue_plays_again_from_its_mute(browser, site):  # noqa: F811
    """Review of #1195: muted partway, then sent back to the queue (the browser refused sound for a Priority one):
    it resumes from its mute (less 0.5 s), never from where it had got to under the mute."""
    air = Air()
    air.prefs = {"signed_in": True, "id": 7, "prefs": {"listen": {"rules": POLICE_NORMAL}}}
    pg = open_console(browser, site, air)
    listen_on(pg)
    air.heard("pd-1", "p25:westchester:2222", "police", False, 6, "PD Main", talkgroup=2222)
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'pd-1' && LivePlayer.debug.t > 1.2")
    silence(pg, "mute")
    m = pg.evaluate("() => LivePlayer.clipMute")
    wait(pg, "() => LivePlayer.debug.t > 3.0")
    refuse_play_once(pg)
    air.heard("fg-1", "fm:FG1", "fire", True, 1.0, "FG1")
    push(pg)
    wait(pg, "() => !LivePlayer.armed && LivePlayer.debug.paused === 'pd-1'")
    silence(pg, "mute", on=False)
    pg.click("#lp-on")                                 # Tap for sound: fg-1, then pd-1
    wait(pg, "() => LivePlayer.armed")
    wait(pg, "() => LivePlayer.debug.playing === 'pd-1' && LivePlayer.debug.t > 0", timeout=10000)
    t = pg.evaluate("() => LivePlayer.debug.t")
    assert m - 0.6 <= t < m, (t, m)
    assert not pg.errors, pg.errors


def test_an_owed_clip_follows_a_level_change_made_while_muted(browser, site):  # noqa: F811
    """Review of #1195: a clip owed after a mute is judged again with the queue: Our calls only (its channel Off now)
    drops it; it never plays on unmute."""
    air = Air()
    air.prefs = {"signed_in": True, "id": 7, "prefs": {"listen": {"rules": POLICE_NORMAL}}}
    pg = open_console(browser, site, air)
    listen_on(pg)
    silence(pg, "mute")
    air.heard("pd-1", "p25:westchester:2222", "police", False, 1.5, "PD Main", talkgroup=2222)
    push(pg)
    wait(pg, "() => LivePlayer.mutedOwed.length === 1", timeout=8000)
    pg.click("#lp-ours")                               # Our calls only: PD Main is Off
    wait(pg, "() => LivePlayer.prefs.ours_only === true")
    assert pg.evaluate("() => LivePlayer.mutedOwed") == []
    silence(pg, "mute", on=False)
    never_plays(pg, "pd-1", 2.0)
    assert not pg.errors, pg.errors


def test_an_owed_priority_clip_interrupts_a_normal_one_on_unmute(browser, site):  # noqa: F811
    """Review of #1195: a Priority clip owed after a mute goes over a Normal one playing when sound is back, as any
    Priority one does (interrupt), never waiting behind it."""
    air = Air()
    air.prefs = {"signed_in": True, "id": 7, "prefs": {"listen": {"rules": POLICE_NORMAL}}}
    pg = open_console(browser, site, air)
    listen_on(pg)
    silence(pg, "mute")
    air.heard("fg-1", "fm:FG1", "fire", True, 1.0, "FG1")
    push(pg)
    wait(pg, "() => LivePlayer.mutedOwed.length === 1", timeout=8000)
    air.heard("pd-1", "p25:westchester:2222", "police", False, 6, "PD Main", talkgroup=2222)
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'pd-1' && LivePlayer.debug.t > 1.0")
    silence(pg, "mute", on=False)
    wait(pg, "() => LivePlayer.debug.playing === 'fg-1' && LivePlayer.debug.paused === 'pd-1'", timeout=3000)
    wait(pg, "() => LivePlayer.debug.playing === 'pd-1'", timeout=8000)
    assert pg.evaluate("() => LivePlayer.debug.t") < 0.8          # pd-1 played muted from its start: whole again
    assert not pg.errors, pg.errors


def test_after_a_mute_longer_than_max_age_old_owed_normal_ones_go_and_the_rest_play(browser, site):  # noqa: F811
    """The admin, 2026-12-14 ("same as after a pause"): muted longer than Max age (10 s here), on unmute an owed Normal
    clip that ended more than Max age ago is let go; an owed Priority one, an emergency (on a Normal channel) and a
    long Normal one that ended recently (aged from its end, not its start) are kept and play."""
    air = Air()
    air.prefs = {"signed_in": True, "id": 7, "prefs": {"listen": {"rules": POLICE_NORMAL, "max_age": 10}}}
    pg = open_console(browser, site, air)
    played = []
    pg.expose_function("seen_play", lambda rid: played.append(rid))
    listen_on(pg)
    silence(pg, "mute")
    t0 = time.time()
    air.heard("pd-old", "p25:westchester:2222", "police", False, 1.0, "PD Main", talkgroup=2222)
    air.heard("fg-1", "fm:FG1", "fire", True, 1.0, "FG1")
    air.heard("pd-emg", "p25:westchester:2222", "police", False, 1.0, "PD Main", talkgroup=2222, emergency=True)
    push(pg)
    wait(pg, "() => LivePlayer.mutedOwed.length === 3", timeout=10000)
    air.heard("pd-long", "p25:westchester:2222", "police", False, 9.0, "PD Main", talkgroup=2222)
    push(pg)
    wait(pg, "() => LivePlayer.mutedOwed.length === 4", timeout=15000)
    assert time.time() - t0 < 14.0
    pg.wait_for_timeout(max(0.0, t0 + 14.5 - time.time()) * 1000)  # pd-old ended ~11 s ago; pd-long ~1-2 s ago
    pg.evaluate("""() => setInterval(() => { const p = LivePlayer.debug.playing;
        if (p && p !== window.__last) { window.__last = p; window.seen_play(p); } }, 30)""")
    silence(pg, "mute", on=False)
    wait(pg, "() => LivePlayer.debug.playing === 'pd-long'", timeout=10000)
    pg.wait_for_timeout(300)                           # (the recorder's last call in)
    assert played[:3] == ["fg-1", "pd-emg", "pd-long"], played
    assert pg.evaluate("() => LivePlayer.debug.dropped") == 1
    assert not pg.errors, pg.errors


def test_a_mute_shorter_than_max_age_lets_nothing_owed_go(browser, site):  # noqa: F811
    """Muted less than Max age: every owed clip plays on unmute, the Normal ones too, however old by then."""
    air = Air()
    air.prefs = {"signed_in": True, "id": 7, "prefs": {"listen": {"rules": POLICE_NORMAL, "max_age": 10}}}
    pg = open_console(browser, site, air)
    listen_on(pg)
    watch_plays(pg, "pd-1", muting=True)               # muted at its start: owed whole, already 8+ s old
    air.heard("pd-1", "p25:westchester:2222", "police", False, 1.0, "PD Main", talkgroup=2222, start=time.time() - 8)
    push(pg)
    wait(pg, "() => LivePlayer.mutedOwed.length === 1", timeout=8000)
    pg.wait_for_timeout(2500)                          # past Max age from its end by now; the mute ~4 s: short
    silence(pg, "mute", on=False)
    wait(pg, "() => window.plays === 2", timeout=5000)  # played again (a 1 s clip: "playing now" can be missed)
    assert pg.evaluate("() => LivePlayer.mutedOwed") == []
    assert not pg.errors, pg.errors
