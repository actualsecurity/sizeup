"""The web page (static/cad.html: the console's views and the /monitor wall board) only loads what
exists, only calls what is defined, every button does something, the look comes from the tokens,
and every POST a script makes is in the permission map with the role it should need."""
import re
from pathlib import Path

from sizeup.cad.api import ADMIN_READS, needs

STATIC = Path(__file__).resolve().parent.parent / "sizeup" / "web" / "static"
PAGES = ("cad.html", "station.html")       # /cad and /monitor; the station's own page (comms.html, index.html are gone)
JS_FILES = sorted(p.name for p in STATIC.glob("*.js"))


def js(name):
    return (STATIC / name).read_text()


def test_every_function_called_on_update_is_defined():
    """An SDR rewrite once deleted functions the update loop still called, and every update threw."""
    src = js("cad.js")
    defined = set(re.findall(r"^(?:async\s+)?function\s+([A-Za-z_]\w*)\s*\(", src, re.M))
    for fn in ("onState", "render"):
        body = re.search(rf"^function {fn}\(\w*\) \{{(.*?)^\}}", src, re.S | re.M).group(1)
        called = set(re.findall(r"^\s+([A-Za-z_]\w*)\(", body, re.M))
        assert called and not (called - defined), f"{fn}: called but not defined: {sorted(called - defined)}"


def test_buttons_in_the_page_have_handlers():
    html = "".join((STATIC / page).read_text() for page in PAGES)
    scripts = "".join(js(n) for n in JS_FILES)
    for bid in re.findall(r'<button id="([\w-]+)"(?! type="submit")', html):     # a submit button: its form's handler
        assert re.search(rf'\$\("#{bid}"\)\.addEventListener|RadioLive\.button\(\$\("#{bid}"\)', scripts), f"#{bid} has no handler"


def test_pages_load_only_scripts_that_exist_and_nothing_points_at_the_old_pages():
    for gone in ("comms.html", "comms.js", "index.html", "app.js"):
        assert not (STATIC / gone).exists(), gone
    for page in PAGES:
        html = (STATIC / page).read_text()
        for src in re.findall(r'<script src="/static/([\w./-]+)"', html):
            assert (STATIC / src).is_file(), f"{page}: {src} missing"
        for href in re.findall(r'href="/static/([\w./-]+)"', html):
            assert (STATIC / href).is_file(), f"{page}: {href} missing"
        for new in (("radio-view.js", "radio-controls.js", "board.js") if page == "cad.html" else ("radio-controls.js",)):
            assert f'<script src="/static/{new}">' in html
    for name in [*JS_FILES, *PAGES]:
        text = (STATIC / name).read_text()
        assert "comms.js" not in text and "comms.html" not in text and "app.js" not in text, name
        assert not re.search(r"""["'`]/comms\b""", text), f"{name} still links to /comms (now /cad#radio)"
    # the Radios editor and the receivers / talkgroup switches live in Settings -> Radios
    html = (STATIC / "cad.html").read_text()
    assert 'id="settings-radios"' in html and 'id="settings-radio-controls"' in html
    assert 'RadiosPanel.mount($("#settings-radios")' in js("settings.js")
    assert 'const rc = $("#settings-radio-controls");' in js("settings.js") and "RadioControls.mount(rc, { reception: true, tab: S.rtab, names: S_RC_NAMES, services: S_RC_SERVICES, main: S_RC_MAIN," in js("settings.js")
    # one header: the console's tabs and the board's links on the same bar
    for tab in ("dispatch-open", "overview-open", "radio-open", "settings-open"):
        assert f'id="{tab}" class="tab' in html
    assert 'href="/monitor"' in html and 'class="nav board-only" href="/cad"' in html


def test_one_palette_from_tokens_with_readable_text():
    """The look (style.css :root): graphite, PCFD red, no leftover navy/purple/cyan; text tokens AA on every surface."""
    css = "".join((STATIC / f).read_text() for f in ("style.css", "cad.css", "cadmap.css", "settings.css"))
    for old in ("#18172e", "#141329", "#1c1b38", "#3fd0e0", "#a3a9ff", "#cfcdea", "rgba(20, 19, 40", "rgba(12, 11, 26", "gradient("):
        assert old not in css.lower(), old
    tok = dict(re.findall(r"^\s+--([\w-]+):\s*(#[0-9A-Fa-f]{6});", css, re.M))

    def lum(h):
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    for fg in ("text", "text-2", "dim", "accent-text", "ok", "ok-text", "warn", "err", "info"):
        for bg in ("bg", "panel", "raised", "hover"):
            hi, lo = sorted((lum(tok[fg]), lum(tok[bg])), reverse=True)
            assert (hi + 0.05) / (lo + 0.05) >= 4.5, (fg, bg)
    for page in PAGES:
        html = (STATIC / page).read_text()
        assert 'rel="icon" type="image/svg+xml" href="/static/brand/pcfd-mark.svg"' in html and "<title>PCFD " in html
    for f in ("brand/pcfd-mark.svg", "brand/pcfd-patch.svg", "brand/pcfd-mark-32.png", "icons.svg"):
        assert (STATIC / f).is_file(), f
    sprite = (STATIC / "icons.svg").read_text()
    used = "".join((STATIC / p).read_text() for p in PAGES) + "".join(js(n) for n in JS_FILES)
    for use in set(re.findall(r'icons\.svg#(i-[\w-]+)', used)) | {f"i-{n}" for n in re.findall(r'Icon\("([\w-]+)"', used)}:
        assert f'id="{use}"' in sprite, use


def test_one_type_scale_and_header_for_console_and_board():
    """Sizes come from style.css's tokens (tests/test_design.py has the rest); the views don't set their own
    base size or header (the old monitor scaled with the screen and its header was taller than the CAD's).
    The board is one step up, in its main area only, through one variable."""
    style, cad = (STATIC / "style.css").read_text(), (STATIC / "cad.css").read_text()
    for tok in ("--fs-md:", "--hdr-h:", "--ctl:", "--side-w:", "--rail-w:", "--fs-2xs:", "--fs-sm:", "--s-2:", "--zoom:"):
        assert tok in style, tok
    for other in ("cad.css", "cadmap.css", "settings.css"):
        text = (STATIC / other).read_text()
        assert "--fs" not in text.replace("var(--fs", "") and not re.search(r"^\s*header\s*\{", text, re.M), other
    assert "var(--side-w)" in cad and "html.board .cad-main { --zoom: 1.25; }" in cad
    assert "clamp(" not in style and "vh" not in re.sub(r"[^\n]*(block-size|height)[^\n]*", "", style)   # no screen scaling


def test_every_post_the_scripts_make_is_in_the_permission_map():
    """The POSTs the page makes (a transmission's menu: add to / remove from an event, re-transcribe; Settings > Radios' switches) need what the server enforces (sizeup/cad/api.py WRITES)."""
    scripts = "".join(js(n) for n in JS_FILES)
    for path, literal, role in (("/api/retranscribe", '"/api/retranscribe"', "platform"),
                                ("/api/talkgroup", '"/api/talkgroup"', "platform"),          # (no body: the higher; Main alone is app)
                                ("/api/talkgroup-group", '"/api/talkgroup-group"', "platform"),
                                ("/api/mode", '"/api/mode"', "platform"),
                                ("/api/cad/buildings/undo", "`/api/cad/buildings${path}`", "app"),           # bldg-edit.js (#1181)
                                ("/api/cad/incident/12/link", "`/api/cad/incident/${inc.id}/link`", "dispatch"),
                                ("/api/cad/incident/12/unlink", "`/api/cad/incident/${e.id}/unlink`", "dispatch"),
                                ("/api/cad/settings/tones", '"/api/cad/settings/tones"', "app"),
                                ("/api/cad/settings/notify", '"/api/cad/settings/notify"', "platform"),   # the push topics' test push
                                ("/api/cad/datasources/gis:hydrants/refresh",
                                 "`/api/cad/datasources/${encodeURIComponent(s.key)}/refresh`", "platform")):
        assert literal in scripts, f"no script posts to {path}"
        assert needs(path) == role, path


def test_every_admin_only_get_the_scripts_make_is_in_the_read_map():
    """The admin-only GETs (sizeup/cad/api.py ADMIN_READS, checked by CadApi.get and server.py's /api/cad/health): the push
    topics (Settings > Platform > Alerts), station health (Settings > Station > Health, #203) and the Search page's CSV (#403). A dispatcher or
    viewer gets a 403."""
    scripts = "".join(js(n) for n in JS_FILES)
    for path, literal, script in (("/api/cad/notify", '"/api/cad/notify"', "settings.js"),
                                  ("/api/cad/health", '"/api/cad/health"', "health.js"),
                                  ("/api/cad/search.csv", "`/api/cad/search.csv?", "search-view.js"),
                                  ("/api/cad/preplan.csv", '"/api/cad/preplan.csv"', "site-info.js"),   # (#456; #1448: Site information's)
                                  ("/api/cad/stt/corrections", '"/api/cad/stt/corrections"', "stt-fix.js"),   # the STT
                                  ("/api/cad/stt/corrections.jsonl", '"/api/cad/stt/corrections.jsonl"', "stt-fix.js"),
                                  ("/api/cad/intel", '"/api/cad/intel"', "intel.js"),      # the pre-alert rules (#411)
                                  ("/api/cad/hydrants", "`/api/cad/hydrants?", "hydrants.js"),            # Settings > Hydrants (#799)
                                  ("/api/cad/hydrants.csv", "`/api/cad/hydrants.csv?", "hydrants.js"),
                                  ("/api/cad/intel/export.csv", "`/api/cad/intel/export.${f}", "intel-page.js"),
                                  ("/api/cad/area/checks", "`/api/cad/area/checks?person=", "settings.js")):   # (#1680)
        assert literal in js(script), f"{script} doesn't read {path}"
        assert path in ADMIN_READS, path
    # ... and a reception test's captured audio (#410: served by server.py, played in Settings > Radios)
    assert "/api/reception/sample?id=" in js("radio-controls.js") and '"/api/reception"' in js("radio-controls.js")
    # (perf: #425; #403: the Search CSV; #456: the pre-plan CSV)
    assert set(ADMIN_READS) == {"/api/cad/notify", "/api/cad/health", "/api/cad/perf", "/api/cad/perf/profile",
                                "/api/cad/perf/mem", "/api/cad/health/copies", "/api/cad/health/carriers",
                                "/api/cad/search.csv", "/api/cad/preplan.csv", "/api/cad/intel",
                                "/api/cad/hydrants", "/api/cad/hydrants.csv",       # the hydrant list and its CSV (#799)
                                "/api/reception", "/api/reception/sample", "/api/cad/adapter-password",   # (+ #460)
                                "/api/cad/stt/corrections", "/api/cad/stt/corrections.jsonl",
                                "/api/cad/stations",         # stations and their tokens (sizeup/cloud/stations.py)
                                "/api/cad/stt-workers",      # GPU workers and their tokens (sizeup/cloud/sttworkers.py)
                                "/api/cad/tapout",           # the ring detector's key (sizeup/cloud/tapout.py)
                                "/api/cad/metrics",          # the station's signal metrics (#605; graphs: #606)
                                "/api/cad/intel/export.csv", "/api/cad/intel/export.jsonl",   # notes, transcripts at once
                                "/api/cad/area/checks"}      # a phone's automatic duty checks (#1680)
    # #606: the Signal tab, the Squelch card's suggestions and Health's sparks read it, nothing else
    assert '"/api/cad/metrics"' in js("signal-panel.js") and '"/api/cad/metrics?view=squelch"' in js("squelch-panel.js")
    assert '"/api/cad/metrics?view=spark"' in js("health.js")
    assert "/api/cad/metrics" not in "".join(js(n) for n in JS_FILES if n not in ("signal-panel.js", "squelch-panel.js",
                                                                                  "health.js"))
    assert '"/api/cad/stations"' in js("stations.js")
    assert "/api/cad/stations" not in scripts.replace(js("stations.js"), "")       # only its card reads it
    assert '"/api/cad/stt-workers"' in js("sttworkers.js")
    assert "/api/cad/stt-workers" not in scripts.replace(js("sttworkers.js"), "")   # only its card reads it (#639)
    assert '"/api/cad/tapout"' in js("tapout.js")
    assert "/api/cad/tapout" not in scripts.replace(js("tapout.js"), "")           # only its card reads it
    assert '"/api/cad/adapter-password"' in js("adapterpass.js")
    assert "/api/cad/adapter-password" not in scripts.replace(js("adapterpass.js"), "")   # only its card reads it
    assert '"/api/cad/perf"' in js("health.js") and '"/api/cad/perf/profile' in js("health.js")
    assert "/api/cad/perf" not in scripts.replace(js("health.js"), "")        # only the tab reads it
    assert "/api/cad/health" not in scripts.replace(js("health.js"), "").replace(js("stations.js"), "")     # only the tab
    assert "/api/cad/health" not in js("stations.js").replace("/api/cad/health/copies", "").replace("/api/cad/health/carriers", "")     # (the Stations card's table)


def test_no_health_banner_on_the_console_or_the_board_and_health_is_an_admins_tab():
    """#203: station health (silent, behind, update failed, a dongle or job, whisper / trunk-recorder, a stuck channel, the
    outbox, the disk, the whisper queue, Amazon Transcribe and its budget) is never a banner under the header, for anyone;
    it is Settings > Station > Health, shown to admins on the hub, polled only while open. The NWS banner and the alarms stay."""
    html = (STATIC / "cad.html").read_text()
    box = re.search(r'<div id="alert-banners"[^>]*>(.*?)\n</div>', html, re.S).group(1)
    assert 'id="wx-banner"' in box and "health" not in re.sub(r"<!--.*?-->", "", box, flags=re.S)
    assert "health-banner" not in html and "health-banner" not in "".join(js(n) for n in JS_FILES)
    assert "health-banner" not in (STATIC / "health.css").read_text() and ".hb-link" not in (STATIC / "health.css").read_text()
    health = js("health.js")
    assert "cad.hooks" not in health and "renderBanner" not in health and "alert-banners" not in health
    assert not re.search(r"cloud\)?\.alerts|cloud && c\.alerts", "".join(js(n) for n in JS_FILES))   # nothing reads it
    # the tab: Settings > Platform > Health, a platform admin's on the hub, its content refused to anyone else
    s = js("settings.js")
    assert '["health", "Health", { p: "station", stab: "health", need: "hub" }]' in s
    assert '<section id="s-station" class="s-panel" data-s="station" hidden>' in html
    assert '<div id="s-station-health" class="s-station-part" data-stab="health" hidden></div>' in html
    ok = re.search(r"^function sPlaceOk\(g, place\) \{(.*?)^\}", s, re.S | re.M).group(1)
    assert 'g === "platform" && !canDo("platform")' in ok and "sIsHub() === (place.need" in ok
    body = re.search(r"^function sHealth\(panel\) \{(.*?)^\}", s, re.S | re.M).group(1)
    assert body.index('canDo("platform")') < body.index("StationHealth.mount(panel)")
    # the old places (a push's link, a bookmark) land on the tab (S_LEGACY); the hub's state decides before anything is rewritten
    assert 'health: "platform/health/health"' in s and '"system/health": "platform/health/health"' in s
    assert 'if (place.need && cad.state) return' in s
    assert "StationHealth.mount" not in re.search(r"^function sSystem\(panel\) \{(.*?)^\}", s, re.S | re.M).group(1)
    # the links to the related Data sources row and Push notifications
    for href in ("#settings/platform/alerts", "#settings/platform/data/transcribe"):
        assert f'"{href}"' in health, href
    # the Station row (Settings > Radios > Receivers) links there for an admin only
    rc = js("radio-controls.js")
    assert 'if (r.link && (typeof canDo !== "function" || canDo("platform")))' in rc
    # the alarms keep their own on-screen alarm for everyone: alarm.js on every page of cad.html, on each state push
    assert '<script src="/static/alarm.js"></script>' in html and "cad.hooks.push(update)" in js("alarm.js")


def test_one_menu_component_with_its_keys_on_every_transmission_row():
    """A transmission's actions are one "⋯" menu (ui.js UI.menu, cad.js txMenu) wherever the row is drawn: the
    pinned feed, the Radio view (main and other talkgroups), an incident's radio list; none on the wall board.
    The old per-row "+ Event" / "Added" buttons and the separate re-transcribe button are gone."""
    ui = js("ui.js")
    for need in ('"aria-haspopup", "menu"', '"aria-expanded"', '"role", "menu"', '"menuitem"', '"menuitemcheckbox"',
                 '"aria-checked"', '"aria-disabled"', '"ArrowDown"', '"ArrowUp"', '"Home"', '"End"', '"Enter"', '" "',
                 '"ArrowRight"', '"ArrowLeft"', '"Escape"', '"Tab"', '"mousedown"', "stopImmediatePropagation",
                 "menu: { button: menuButton"):
        assert need in ui, need
    # Esc and Tab close and give the focus back to the button (or its redrawn twin)
    close = re.search(r"function menuClose\(focus\) \{(.*?)\n  \}", ui, re.S).group(1)
    assert "b.focus(" in close and "data-menu-key" in close
    cad = js("cad.js")
    row = re.search(r"^function radioRow\(t, ctx = \{\}\) \{(.*?)^\}", cad, re.S | re.M).group(1)
    assert "txMenu(t, ctx)" in row and "if (!BOARD)" in row and "evChip(e)" in row
    assert row.index('el("button", "play")') < row.index("txMenu(")                       # play stays first
    items = re.search(r"^function txMenuItems\(t\) \{(.*?)^\}", cad, re.S | re.M).group(1)
    for label in ('"Add to event"', "Remove from ${n}", "(auto: ${whyText(", '"Re-transcribe"', '"Copy text"'):
        assert label in items, label
    assert items.index('canDo("dispatch")') < items.index('"Add to event"') and 'canDo("platform")' in items and 'canDo("app")' in items
    assert 'radioRow(t, { scope: "feed" })' in js("cad-feed.js")
    assert 'radioRow(t, { scope: "rv" })' in js("radio-view.js")
    assert 'radioRow(x.t, { scope: "inc", current: inc.id })' in cad
    assert "radioRow(t)" in js("board.js")                                                  # (BOARD: no menu)
    scripts = "".join(js(n) for n in JS_FILES)
    for gone in ('"+ Event"', "feed-add", "rv-add", "rv-pick", '"rerun"', "stt-aws", '"AWS")'):
        assert gone not in scripts, gone


def test_re_transcribe_waits_for_the_answer_and_says_how_it_went():
    """The station (or the hub) always answers a re-run (rerun_at, rerun_result): the row is busy until its
    rerun_at passes the time it was asked, then "Updated" / "No change" / "Failed: ..." (the engine never
    named); nothing in 45 s: "No answer from the station". Every row's redraw signature has rerun_at."""
    cad = js("cad.js")
    assert "const RERUN_WAIT_MS = 45000;" in cad and '"No answer from the station"' in cad
    wait = re.search(r"^function rerunWaiting\(t\) \{(.*?)^\}", cad, re.S | re.M).group(1)
    assert "t.rerun_at" in wait and "t.rerun_result" in wait
    for word in ('UI.toast("Updated"', 'UI.toast("No change"', "UI.toast(`Failed: "):
        assert word in wait, word
    assert "AWS" not in wait and "whisper" not in wait
    assert '"/api/retranscribe", { ids: [t.id] }' in cad and "serverNow()" in cad
    for name, text in (("cad.js", cad), ("cad-feed.js", js("cad-feed.js")), ("radio-view.js", js("radio-view.js"))):
        assert "rerun_at" in text, name


def test_fg1_open_with_no_id_yet_says_id_on_release():
    """PCFD's APX radios send their MDC ID after the PTT is let go: while FG1's carrier is open with no ID the
    strip (and the Overview) says "FG1 · ID on release", muted; never a guessed talker; P25 never (its IDs
    come with the grant). sizeup/radio/live.py sets id_on_release (tests/test_radios.py)."""
    radio = js("radio.js")
    assert 'if (e.system === "fm" && e.id_on_release) return `${ch(e)} · ID on release`;' in radio      # (its one name: radio-names.js)
    assert radio.index("if (w) return `TX ${w} ${ch(e)}`;") < radio.index("ID on release")   # a decoded unit wins
    assert '(e.id_on_release && !e.rig ? " unid" : "")' in radio and "Radio.chipClass(e)" in js("cadmap.js")
    assert re.search(r":where\(\.talk-chip\.unid\) \{[^}]*color: var\(--text-2\)", (STATIC / "style.css").read_text())


def test_one_play_button_on_page_rows_skips_the_tones():
    """#80: a page row has one play button (it starts at the voice, voice_at / voice_offset_s); "Play with tones"
    is in the "⋯" menu. The separate Voice button is gone from Radio, the feed, the event's page row and the
    station page. A page that isn't an event says so, and an admin gets "Name these tones" on unknown ones."""
    cad = js("cad.js")
    scripts = "".join(js(n) for n in JS_FILES)
    assert "voiceButton" not in scripts and '"mini", "Voice")' not in scripts and "Voice, no tones" not in scripts
    assert "function clipUrl(t, withTones)" in cad and "#t=${Number(t.voice_at).toFixed(2)}" in cad
    row = re.search(r"^function radioRow\(t, ctx = \{\}\) \{(.*?)^\}", cad, re.S | re.M).group(1)
    assert row.count('el("button", "play")') == 1 and "playBtn(b, clipUrl(t, false))" in row
    assert "pageNote(t)" in row and 'nameTonesButton(t)' in row and 'canDo("app")' in row.split("nameTonesButton")[0]
    items = re.search(r"^function txMenuItems\(t\) \{(.*?)^\}", cad, re.S | re.M).group(1)
    assert "pageMenuItems(t)" in items and '"Play with tones"' in cad
    pages = re.search(r"^function renderSourcePages\(inc\) \{(.*?)^\}", cad, re.S | re.M).group(1)
    assert pages.count('el("button", "play")') == 1 and "playBtn(b, clipUrl(t, false))" in pages and "pageMenuItems(t)" in pages
    for note in ('"unknown tones"', '"no tones"', '"not ours"', '"Name these tones"', '"/api/cad/tones"'):
        assert note in cad, note
    station = js("station.js")
    assert "function play(btn, id, at = 0)" in station and "voice_offset_s" in station and '"Play with tones"' in station
    assert '"no tones"' in station and '"unknown tones"' in station
    assert 'id="settings-tones"' in (STATIC / "cad.html").read_text() and "function sTonePage" in js("settings.js")


def test_a_play_button_toggles_play_and_stop():
    # 2026-10-14: the CAD's play buttons started audio but couldn't stop it (the station page's already could).
    js = (STATIC / "cad.js").read_text()
    assert "function playBtn(b, url)" in js and "function syncPlayBtns()" in js and 'nowPlaying.on && b.dataset.clip === nowPlaying.url ? "stop"' in js
    assert "if (nowPlaying.url === url && !player.paused) { player.pause(); return stopPlay(); }" in js
    assert 'player.addEventListener("ended", stopPlay)' in js
    assert js.count("playBtn(b, ") >= 4                     # the page row, radio rows and both dispatch audios
    assert 'addEventListener("click", () => play(clipUrl' not in js
