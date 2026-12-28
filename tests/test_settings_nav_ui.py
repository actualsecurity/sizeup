"""Settings in two groups, App and Platform, each section with sub-tabs (static/settings.js S_NAV, S_LEGACY), in Chromium
and WebKit against a real hub: the nav, every old hash landing on its new place with its query, the sub-tab hash and its
memory, Platform hidden from anyone who is not a platform admin (until the roles land: an admin), and every card still
on some page. Invented people only."""

from __future__ import annotations

import threading

import pytest

from sizeup.cad.api import CadApi
from sizeup.cloud.access import Identity
from sizeup.cloud.hubstore import MonitorDb
from sizeup.cloud.stations import StationRegistry
from sizeup.web.server import WebServer
from tests.test_cad import make_cad
from tests.test_roles import AMY, CASEY, JORDAN, people
from tests.test_settings_no_redraw import OUR_ALERTS, OUR_STATUS, READ_RING, READ_STATUS

SHARED = "shared-station-token-0123456789"

APP = ["Lists", "Run cards", "Units", "Dispatch", "Hydrants", "Radio", "Console", "Users"]
PLATFORM = ["Health", "Stations", "Speech-to-text", "Storage", "Alerts", "Data sources", "Access"]
SUBS = {
    "app/radio": ["Channels", "Tones", "Radio IDs", "Vocabulary", "Emergencies", "Views"],
    "app/console": ["General", "Alerts", "Records"],
    "app/users": ["People", "Activity"],
    "platform/health": ["Health", "Logs"],
    "platform/stations": ["Stations", "Adapter", "Receivers", "Squelch", "Signal"],      # (Hub link: not on the hub)
    "platform/stt": ["Workers", "Engines and re-run", "Channel engines"],
    "platform/alerts": ["Pushes", "Intel"],
}

# every old hash and its new place (the PR's table)
LEGACY = {
    "lists": "app/lists", "runcards": "app/runcards", "units": "app/units", "dispatch": "app/dispatch", "hydrants": "app/hydrants",
    "users": "app/users/people", "data": "platform/data", "data/transcribe": "platform/data/transcribe",
    "system": "app/console/general", "system/pushes": "platform/alerts/pushes", "system/health": "platform/health/health",
    "health": "platform/health/health", "tones": "app/radio/tones",
    "station": "platform/health/health", "station/health": "platform/health/health", "station/logs": "platform/health/logs",
    "station/stations": "platform/stations/stations", "station/adapter": "platform/stations/adapter",
    "station/workers": "platform/stt/workers",
    "radios": "app/radio/channels", "radios/channels": "app/radio/channels", "radios/tones": "app/radio/tones",
    "radios/ids": "app/radio/ids", "radios/vocabulary": "app/radio/vocabulary", "radios/emergencies": "app/radio/emergencies",
    "radios/views": "app/radio/views", "radios/receivers": "platform/stations/receivers", "radios/squelch": "platform/stations/squelch",
    "radios/signal": "platform/stations/signal", "radios/stt": "platform/stt/engines",
}

# a card title and where it is now (each existed on the old pages)
CARDS = {
    "Push notifications": "platform/alerts/pushes", "Hub error alerts": "platform/alerts/pushes", "Audio retention": "platform/storage",
    "Data file": "platform/storage", "Backup": "platform/access", "Audit log": "app/console/records",
    "Records": "app/console/records", "Style guide": "platform/access", "Map display": "app/console/general",
    "Camera wall": "app/console/general", "Aircraft area": "app/console/general", "Site notes": "app/console/general", "Emergency alarms": "app/console/alerts",
    "Transcript corrections": "app/console/records", "Reception test": "platform/stations/receivers",
    "Intel": "platform/alerts/intel",
    "ATC talkers": "platform/alerts/intel", "Operators": "app/users/people", "Receivers": "platform/stations/receivers",
    "Channels": "app/radio/channels", "Vocabulary": "app/radio/vocabulary", "Speech-to-text": "platform/stt/engines",
    "Squelch": "platform/stations/squelch", "Radio IDs": "app/radio/ids", "Views": "app/radio/views",
    "Emergencies": "app/radio/emergencies",
}


class Access:
    def identify(self, headers):
        e = headers.get("X-Test-User")
        return Identity(email=e) if e else None


@pytest.fixture
def site(tmp_path):
    cad = make_cad(tmp_path)
    people(cad)
    reg = StationRegistry(MonitorDb(tmp_path / "hub.sqlite"), shared=SHARED, log=lambda m: None)
    cad.stations = reg
    from sizeup import notify
    from sizeup.cloud.hubstore import AudioDb
    cad.audio_blobs = AudioDb(str(tmp_path / "audio.sqlite"))
    from sizeup.notify import ALERTS, STATUS, Pushes
    cad.pushes = Pushes("http://127.0.0.1:9", OUR_ALERTS, OUR_STATUS, sources={ALERTS: "ssm", STATUS: "ssm"},
                        settings=lambda: cad.settings.section(notify.SECTION), log=lambda m: None,
                        prealert={"ring": (READ_RING, "config"), "status": (READ_STATUS, "config")})
    from sizeup.cloud.sttworkers import WorkerRegistry
    cad.stt_workers = WorkerRegistry(reg.mdb, log=lambda m: None)
    cad.cloud = lambda: {"role": "hub", "state": "ok", "word": "", "detail": "connected"}
    ws = WebServer("127.0.0.1", 0, {"timezone": "America/New_York"}, lambda: {"time": 0}, lambda cid: None,
                   lambda iid: False, cad=CadApi(cad), access=Access(), role="hub")
    threading.Thread(target=ws.serve_forever, daemon=True).start()
    yield type("Site", (), {"base": f"http://127.0.0.1:{ws.httpd.server_address[1]}", "cad": cad})()
    ws.shutdown()


@pytest.fixture(params=["chromium", "webkit"])
def engine(request):
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright")
    pw = sync_api.sync_playwright().start()
    try:
        browser = getattr(pw, request.param).launch()
    except Exception as e:  # noqa: BLE001
        pw.stop()
        pytest.skip(f"no {request.param} for Playwright: {str(e).splitlines()[0]}")
    yield browser
    browser.close()
    pw.stop()


def open_as(browser, site, who, path="/cad#settings/app/lists"):
    ctx = browser.new_context(viewport={"width": 1400, "height": 900}, extra_http_headers={"X-Test-User": who})
    pg = ctx.new_page()
    pg.set_default_timeout(15000)
    pg.route(lambda url: not url.startswith(site.base), lambda route: route.abort())
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.goto(site.base + path)
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && cad.who && !S.loading && S.data")
    return pg


def go(pg, h):
    pg.evaluate("(h) => { location.hash = h; }", h)


def nav(pg):
    """[(group label, [section names shown])] as on screen."""
    return pg.evaluate("""() => { const out = []; for (const li of document.querySelectorAll('#s-sections > li')) {
        if (li.hidden || getComputedStyle(li).display === 'none') continue;
        if (li.classList.contains('s-grp')) out.push([li.textContent, []]); else out[out.length - 1][1].push(li.textContent); }
      return out; }""")


def subtabs(pg):
    return pg.evaluate("() => { const b = document.querySelector('#s-subtabs'); "
                       "return b.hidden ? [] : [...b.querySelectorAll('a')].map((a) => a.textContent); }")


def test_the_nav_shows_two_groups_and_each_sections_sub_tabs(site, engine):
    pg = open_as(engine, site, CASEY)
    assert nav(pg) == [["App", APP], ["Platform", PLATFORM]]
    for path, want in SUBS.items():
        go(pg, f"#settings/{path}")
        pg.wait_for_function(f"location.hash.startsWith('#settings/{path}/')")
        assert subtabs(pg) == want, path
    go(pg, "#settings/app/lists")
    pg.wait_for_function("document.querySelector('#s-subtabs').hidden")
    assert pg.errors == []


def test_each_old_hash_lands_on_its_new_place_with_its_query(site, engine):
    pg = open_as(engine, site, CASEY)
    for old, new in LEGACY.items():
        go(pg, "#settings/app/lists")
        pg.wait_for_function("location.hash === '#settings/app/lists'")
        go(pg, f"#settings/{old}?s=FG1&at=1799989200")
        pg.wait_for_function("(w) => location.hash === w", arg=f"#settings/{new}?s=FG1&at=1799989200")
        # (the panel is the place's: the section shown, never a blank page)
        assert pg.evaluate("() => document.querySelectorAll('#settings .s-panel:not([hidden])').length") == 1, old
    assert pg.errors == []


def test_a_sub_tab_click_sets_the_hash_and_is_remembered(site, engine):
    pg = open_as(engine, site, CASEY, "/cad#settings/app/console")
    pg.wait_for_function("location.hash === '#settings/app/console/general'")
    pg.click("#s-subtabs a:text-is('Alerts')")
    pg.wait_for_function("location.hash === '#settings/app/console/alerts'")
    pg.wait_for_selector("#s-alarms")
    assert pg.evaluate("() => localStorage.getItem('sizeup.cad.settings.sub.app.console')") == "alerts"
    pg.click("#s-sections a:text-is('Lists')")
    pg.wait_for_function("location.hash === '#settings/app/lists'")
    pg.click("#s-sections a:text-is('Console')")                      # the section again: the sub-tab it was on
    pg.wait_for_function("location.hash === '#settings/app/console/alerts'")
    pg.click("#s-subtabs a:text-is('Records')")
    pg.wait_for_function("location.hash === '#settings/app/console/records'")
    pg.wait_for_selector("#s-audit", state="attached")
    assert not pg.query_selector("#s-alarms")
    assert pg.errors == []
    pg.reload()                                       # (what a reload cuts off may throw in WebKit: not asserted after it)
    pg.wait_for_function("location.hash === '#settings/app/console/records'")


def test_platform_is_hidden_from_a_dispatcher_and_its_hashes_fall_back(site, engine):
    pg = open_as(engine, site, JORDAN)
    assert nav(pg) == [["App", APP]]
    for h in ("platform/alerts", "platform/alerts/intel", "platform/stations/receivers", "platform/health/logs", "platform/data/transcribe",
              "system/pushes", "station/health", "data", "radios/receivers", "radios/stt", "platform/nowhere"):
        go(pg, "#settings/app/units")
        pg.wait_for_function("location.hash === '#settings/app/units'")
        go(pg, f"#settings/{h}?s=FG1")
        pg.wait_for_function("location.hash === '#settings/app/lists'")
        assert pg.evaluate("() => document.querySelectorAll('#settings .s-panel:not([hidden])').length") == 1, h
    assert pg.errors == []


def cards_shown(pg, path):
    go(pg, f"#settings/{path}")
    pg.wait_for_function("(p) => location.hash === '#settings/' + p && !S.loading", arg=path)
    pg.wait_for_timeout(300)                                          # (the cards that read for themselves)
    return pg.evaluate("""() => [...document.querySelectorAll('#settings .s-panel:not([hidden]) .s-card')]
      .filter((c) => !c.hidden).map((c) => (c.querySelector('h2') || {}).textContent || '')""")


@pytest.mark.parametrize("who", [CASEY, AMY, JORDAN])
def test_the_intel_and_atc_cards_are_platform_alerts_and_the_old_link_keeps_the_alarms(site, engine, who):
    pg = open_as(engine, site, who)
    assert cards_shown(pg, "app/console/alerts") == ["Emergency alarms"]      # no empty card: just the one
    if who == CASEY:
        pg.goto(site.base + "/cad#settings/platform/alerts")               # the bare link: Pushes
        pg.wait_for_function("location.hash === '#settings/platform/alerts/pushes'")
        pg.wait_for_selector("#s-pushes h2")
        assert not pg.query_selector("#s-intel") and not pg.query_selector("#s-atc")
        pg.click("#s-subtabs a:text-is('Intel')")
        pg.wait_for_selector("#s-intel h2")
        pg.wait_for_selector("#s-atc h2")
        assert cards_shown(pg, "platform/alerts/intel") == ["Intel", "ATC talkers"]
        assert not pg.is_disabled("#s-intel input[aria-label='Pushes an hour']")
        go(pg, "#settings/platform/alerts")                                # ... still Pushes, after Intel
        pg.wait_for_function("location.hash === '#settings/platform/alerts/pushes'")
        for width in (1280, 390):                                          # both sub-tabs on screen
            pg.set_viewport_size({"width": width, "height": 800})
            boxes = pg.eval_on_selector_all("#s-subtabs a", "(a) => a.map((n) => { const r = n.getBoundingClientRect(); "
                                            "return [n.textContent, r.width > 0 && r.left >= 0 && r.right <= innerWidth]; })")
            assert boxes == [["Pushes", True], ["Intel", True]], width
    else:
        assert nav(pg) == [["App", APP]]
        go(pg, "#settings/platform/alerts/intel")
        pg.wait_for_function("location.hash === '#settings/app/lists'")
        assert not pg.query_selector("#s-intel") and not pg.query_selector("#s-atc")
    assert pg.errors == []


def test_every_card_is_still_on_some_page(site, engine):
    pg = open_as(engine, site, CASEY)
    found = {}
    for title, path in CARDS.items():
        if path not in found:
            go(pg, f"#settings/{path}")
            pg.wait_for_function("(p) => location.hash.startsWith('#settings/' + p) && !S.loading", arg=path)
            pg.wait_for_timeout(300)
            if path == "platform/alerts/pushes":
                pg.wait_for_selector("#s-pushes h2")
            if path == "platform/alerts/intel":
                pg.wait_for_selector("#s-intel h2")
            found[path] = pg.evaluate("() => [...document.querySelectorAll('#settings .s-panel:not([hidden]) h2')]"
                                      ".map((h) => h.textContent.trim())")
        assert title in found[path], (title, path, found[path])
    assert pg.errors == []


def test_a_bare_group_lands_on_its_first_place_and_old_remembered_values_still_work(site, engine):
    pg = open_as(engine, site, CASEY)
    pg.evaluate("() => { for (const k of Object.keys(localStorage)) if (k.startsWith('sizeup.cad.settings')) localStorage.removeItem(k); }")
    go(pg, "#settings/platform")
    pg.wait_for_function("location.hash === '#settings/platform/health/health'")
    go(pg, "#settings/app")
    pg.wait_for_function("location.hash === '#settings/app/lists'")
    # a value stored by the old page (a section key) opens where it now is
    for old, new in (("radios", "app/radio/channels"), ("station", "platform/health/health"), ("system", "app/console/general")):
        pg.evaluate("(v) => localStorage.setItem('sizeup.cad.settings', v)", old)
        pg.evaluate("() => { history.pushState(null, '', location.pathname); window.dispatchEvent(new HashChangeEvent('hashchange')); }")
        pg.wait_for_function("document.querySelector('#settings').hidden")
        go(pg, "#settings")
        pg.wait_for_function("(w) => location.hash.startsWith('#settings/' + w)", arg=new)
    other = open_as(engine, site, JORDAN)
    go(other, "#settings/platform")
    other.wait_for_function("location.hash === '#settings/app/lists'")


def test_channels_and_vocabulary_parts_show_the_names_or_the_engines(site, engine):
    """The parts are CSS on box[data-part] (settings.css): the hub here has no channels, so the controls are stood in by
    bare elements of the classes radio-controls.js gives them; the vocabulary card's own parts are the real ones."""
    pg = open_as(engine, site, CASEY)
    stand_in = """() => { const b = document.querySelector('#settings-radio-controls'); document.querySelectorAll('#standin').forEach((n) => n.remove());
      const d = document.createElement('div'); d.id = 'standin';
      d.innerHTML = '<select class="tg-eng"></select><select class="tg-mod"></select><button data-field="record"></button>'
        + '<button data-field="transcribe"></button><div class="rc-sync">sync</div><div class="rc-cost">cost</div><p class="rc-limit">limit</p>'
        + '<button data-field="main"></button><select class="tg-svc"></select>';
      b.append(d); }"""

    def shown(sel):
        return pg.evaluate("(s) => [...document.querySelectorAll('#settings-radio-controls ' + s)]"
                           ".filter((n) => getComputedStyle(n).display !== 'none').length", sel)
    for h in ("app/radio/channels", "app/radio/vocabulary"):
        go(pg, f"#settings/{h}")
        pg.wait_for_function("(h) => location.hash === '#settings/' + h && document.querySelector('#settings-radio-controls').dataset.part === 'names'", arg=h)
        pg.wait_for_selector("#settings-radio-controls .vocab-text", state="attached")
        pg.evaluate(stand_in)
        assert shown("#standin :is(.tg-eng, .tg-mod, [data-field=record], [data-field=transcribe], .rc-sync, .rc-cost, .rc-limit)") == 0, h
        assert shown("#standin :is([data-field=main], .tg-svc)") == 2 and shown(".vocab-ph-engines") == 0, h
    go(pg, "#settings/platform/stt/channels")
    pg.wait_for_function("document.querySelector('#settings-radio-controls').dataset.part === 'engines'")
    pg.evaluate(stand_in)
    assert shown("#standin :is(.tg-eng, .tg-mod, [data-field=record], [data-field=transcribe], .rc-sync, .rc-cost, .rc-limit)") == 7
    assert shown("#standin :is([data-field=main], .tg-svc)") == 0
    assert shown(".vocab-ph-engines") > 0 and shown(".vocab-text") == 0 and shown(".vocab-ph-names") == 0
    assert pg.errors == []
