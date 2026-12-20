"""Skip to now in the console's live player (live-player.js, cad.html's #lp-tonow, the admin 2026-12-14: a paused player
"stacks up to like hundreds of plays"): one button beside Next, always there, disabled with nothing queued, a count on it
and the oldest one's age in its hover. A click (or Enter on it, or `}`) drops the backlog as skipped (never heard), all
but a Priority one newer than max_age and an emergency (they play first, in order), plays on if paused, and then the
present: a stream on the air joined live, else the next transmission. And max_age on resume after a pause or a hold
(never a re-arm alone): a Normal one older than it goes, a Priority one ended more than it ago goes, an emergency never.

Headless browsers against a real WebServer (skipped without Playwright). Rows, ids and tones are invented. The page's
clock is moved on (cad.skew) to stand for a long pause."""

from __future__ import annotations

import re
import time

import pytest

from tests.test_live_audio_ui import LiveSite, armed_and_wanting
from tests.test_live_player_ui import Air, debug, listen_on, open_console, push, wait
from tests.test_reminders_ui import browser  # noqa: F401  (fixture)
from tests.test_settings_no_redraw import Site


@pytest.fixture(autouse=True)
def _pages_closed(request):
    yield
    if "browser" in request.fixturenames:
        for c in list(request.getfixturevalue("browser").contexts):
            try:
                c.close()
            except Exception:  # noqa: BLE001 - one already gone
                pass


@pytest.fixture
def site(tmp_path, monkeypatch):
    from sizeup.cad.automode import AutoDispatch
    monkeypatch.setattr(AutoDispatch, "hand_dispatch", lambda self: None)
    s = Site(tmp_path, monkeypatch)
    yield s
    s.ws.shutdown()


@pytest.fixture
def live_site(tmp_path, monkeypatch):
    s = LiveSite(tmp_path, monkeypatch)
    yield s
    s.ws.shutdown()


def later(pg, seconds: float) -> None:
    """The page's clock (serverNow) `seconds` on from now: a long pause without the wait."""
    pg.evaluate("""(s) => {
      if (!window.__later) {
        const base = cad.skew || 0;
        Object.defineProperty(cad, "skew", { configurable: true, get: () => base + (window.__later || 0), set() {} });
      }
      window.__later = s;
    }""", seconds)


def prefs(**listen):
    return {"signed_in": True, "id": 7, "prefs": {"listen": listen}}


def paused(pg) -> bool:
    return pg.get_attribute("#lp-pp", "aria-label") == "Play"


def pause(pg):
    pg.click("#lp-pp")
    wait(pg, "() => document.getElementById('lp-pp').getAttribute('aria-label') === 'Play'")


def order(pg, ids, timeout=20.0):
    """What plays, in turn, until every one of ids has played (or the time runs out)."""
    got, end = [], time.time() + timeout
    while time.time() < end and not set(ids) <= set(got):
        p = debug(pg)["playing"]
        if p and (not got or got[-1] != p):
            got.append(p)
        pg.wait_for_timeout(50)
    return got


def never_heard(pg, ids):
    return pg.evaluate("(ids) => ids.filter((id) => LivePlayer.heard(id) || !LivePlayer.gone(id))", ids)


def test_pause_with_a_big_backlog_then_skip_to_now_plays_only_new_ones(browser, site):  # noqa: F811
    air = Air()
    air.prefs = prefs(rules={"view:ours": "normal"})
    pg = open_console(browser, site, air)
    listen_on(pg)
    # nothing queued: there, disabled, no count
    assert pg.is_visible("#lp-tonow") and pg.is_disabled("#lp-tonow")
    assert not pg.is_visible("#lp-tonow .lp-n")
    assert pg.get_attribute("#lp-tonow", "title") == "Skip to now (}) · nothing queued"
    pause(pg)
    pg.keyboard.press("}")                                         # as the button: nothing queued, nothing done
    pg.wait_for_timeout(200)
    assert paused(pg)
    ids = [f"bk-{i}" for i in range(200)]
    for rid in ids:
        air.heard(rid, "fm:FG1", "fire", True, 1, "FG1")
    push(pg)
    wait(pg, "() => LivePlayer.debug.normal === 15")             # (MAX_NORMAL: the rest dropped as too many)
    assert not debug(pg)["playing"] and paused(pg)
    assert pg.is_enabled("#lp-tonow")
    assert pg.inner_text("#lp-tonow .lp-n") == "15"
    pg.hover("#lp-tonow")
    tip = pg.get_attribute("#lp-tonow", "title")
    assert re.fullmatch(r"Skip to now \(\}\) · 15 queued · oldest 0:0\d · plays on · keeps Priority < 60 s \+ emergencies", tip), tip
    later(pg, 75)                                                 # the hover's age goes on
    pg.mouse.move(0, 0)
    pg.hover("#lp-tonow")
    assert "oldest 1:1" in pg.get_attribute("#lp-tonow", "title")
    later(pg, 0)
    pg.focus("#lp-tonow")                                          # by the keyboard: Enter on the button
    pg.keyboard.press("Enter")
    wait(pg, "() => LivePlayer.debug.normal === 0 && LivePlayer.debug.priority === 0")
    assert not paused(pg)                                           # it plays on
    d = debug(pg)
    assert d["skipped"] == 15 and d["dropped"] == 185, d
    assert never_heard(pg, ids) == []                               # every one skipped or dropped, none heard
    assert pg.is_disabled("#lp-tonow") and not pg.is_visible("#lp-tonow .lp-n")
    # clips that come after the click: one over before it (late, its audio slow) skipped; one on the air at the click
    # (its end after it) and a new one play
    t = time.time()
    air.heard("late-1", "fm:FG1", "fire", True, 1, "FG1", start=t - 5, end=t - 4)
    air.heard("onair-1", "fm:FG1", "fire", True, 1, "FG1", start=t - 3, end=t + 7)
    air.heard("new-1", "fm:FG1", "fire", True, 1, "FG1")
    push(pg)
    got = order(pg, ["onair-1", "new-1"])
    assert got == ["onair-1", "new-1"], got
    assert never_heard(pg, ids + ["late-1"]) == []
    assert not pg.errors, pg.errors


def test_skip_to_now_keeps_fresh_priority_and_emergencies_in_order(browser, site):  # noqa: F811
    air = Air()
    air.prefs = prefs(rules={"view:ours": "priority", "svc:police": "normal"})
    pg = open_console(browser, site, air)
    listen_on(pg)
    pause(pg)
    air.heard("p-old", "fm:FG1", "fire", True, 1, "FG1")
    air.heard("e-old", "p25:westchester:2222", "police", False, 1, "PD Main", talkgroup=2222, emergency=1)
    air.heard("n-1", "p25:westchester:2222", "police", False, 1, "PD Main", talkgroup=2222)
    push(pg)
    wait(pg, "() => LivePlayer.debug.priority === 2 && LivePlayer.debug.normal === 1")
    later(pg, 50)
    t = time.time() + 50
    air.heard("p-1", "fm:FG1", "fire", True, 1, "FG1", start=t)
    air.heard("p-2", "fm:FG1", "fire", True, 1, "FG1", start=t + 0.5)
    air.heard("n-2", "p25:westchester:2222", "police", False, 1, "PD Main", talkgroup=2222, start=t + 1)
    push(pg)
    wait(pg, "() => LivePlayer.debug.priority === 4 && LivePlayer.debug.normal === 2")
    later(pg, 75)                       # p-old 75 s old (dropped), e-old too but an emergency (kept), p-1 / p-2 25 s
    assert "6 queued" in pg.get_attribute("#lp-tonow", "title")
    pg.keyboard.press("}")
    got = order(pg, ["e-old", "p-1", "p-2"])
    assert got == ["e-old", "p-1", "p-2"], got                     # the kept ones first, in air-time order
    assert never_heard(pg, ["p-old", "n-1", "n-2"]) == []
    air.heard("new-1", "fm:FG1", "fire", True, 1, "FG1", start=time.time() + 75)
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'new-1'")          # then the present
    assert debug(pg)["skipped"] == 3
    assert not pg.errors, pg.errors


def test_after_a_pause_priority_ended_long_ago_goes_a_long_one_just_over_stays(browser, site):  # noqa: F811
    """The admin's "only after a pause/hold + Skip": on resume after a pause, a Priority one that ended more than max_age
    ago goes (its clip's arrival when it has no end), one that ended within it stays however long it ran, an emergency
    always stays; a Normal one older than max_age goes."""
    air = Air()
    air.prefs = prefs(rules={"view:ours": "priority", "svc:police": "normal"})
    pg = open_console(browser, site, air)
    listen_on(pg)
    air.heard("long-1", "p25:westchester:2222", "police", False, 8, "PD Main", talkgroup=2222)
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'long-1' && LivePlayer.debug.t > 0.3")
    pause(pg)
    air.heard("p-came", "fm:FG1", "fire", True, 1, "FG1")          # no end: aged from when its clip came
    push(pg)
    wait(pg, "() => LivePlayer.debug.priority === 1")
    later(pg, 100)                                                   # the page's clock: 100 s on
    t = time.time()                                                  # (the page's now: t + 100)
    air.heard("e-old", "p25:westchester:2222", "police", False, 1, "PD Main", talkgroup=2222, alarm_level="alarm",
              start=t + 1, end=t + 5)                               # ended 95 s ago: an emergency, kept
    air.heard("p-long", "fm:FG1", "fire", True, 1, "FG1", start=t + 10, end=t + 95)   # 90 s long, ended 5 s ago
    air.heard("p-old", "fm:FG1", "fire", True, 1, "FG1", start=t + 12, end=t + 20)    # ended 80 s ago
    air.heard("n-a", "p25:westchester:2222", "police", False, 1, "PD Main", talkgroup=2222, start=t + 2, end=t + 3)
    push(pg)                                                         # (n-a: 98 s old when it came, gone at once, as ever)
    wait(pg, "() => LivePlayer.debug.priority === 4 && LivePlayer.debug.dropped === 1")
    pg.click("#lp-pp")                                              # play: no skip to now
    got = order(pg, ["e-old", "p-long"])
    assert got == ["e-old", "p-long"], got
    d = debug(pg)
    assert d["dropped"] == 4 and d["priority"] == 0 and d["normal"] == 0, d   # long-1 (partway), p-came, p-old, n-a
    assert pg.evaluate("() => LivePlayer.gone('long-1')")
    assert never_heard(pg, ["p-came", "p-old", "n-a"]) == []
    assert not pg.errors, pg.errors


def test_a_re_arm_without_a_pause_drops_nothing(browser, site):  # noqa: F811
    """Not allowed sound (the browser's autoplay rule) and Tap for sound again: a re-arm, not a pause or a hold, so a
    Priority one that ended long ago still plays."""
    air = Air()
    pg = open_console(browser, site, air)
    listen_on(pg)
    later(pg, 100)
    t = time.time()
    pg.evaluate("""() => { const o = HTMLMediaElement.prototype.play;
      HTMLMediaElement.prototype.play = function () { HTMLMediaElement.prototype.play = o;
        return Promise.reject(new DOMException("not allowed", "NotAllowedError")); }; }""")
    air.heard("p-x", "fm:FG1", "fire", True, 1, "FG1", start=t, end=t + 2)       # ended 98 s ago
    push(pg)
    wait(pg, "() => !LivePlayer.armed && LivePlayer.debug.priority === 1")    # refused: back in the queue
    pg.click("#lp-on")                                                         # Tap for sound
    wait(pg, "() => LivePlayer.debug.playing === 'p-x'")
    assert debug(pg)["dropped"] == 0
    assert not pg.errors, pg.errors


def test_an_emergency_flagged_after_it_was_queued_is_kept_by_skip_to_now(browser, site):  # noqa: F811
    """A keyword alarm comes with the transcript, after the clip was queued: the row again (same id) refreshes it."""
    air = Air()
    air.prefs = prefs(rules={"view:ours": "priority", "svc:police": "normal"})
    pg = open_console(browser, site, air)
    listen_on(pg)
    pause(pg)
    row = air.heard("n-x", "p25:westchester:2222", "police", False, 1, "PD Main", talkgroup=2222)
    air.heard("n-y", "p25:westchester:2222", "police", False, 1, "PD Main", talkgroup=2222)
    push(pg)
    wait(pg, "() => LivePlayer.debug.normal === 2")
    air.pending.append({**row, "alarm_level": "alarm", "keywords": ["mayday"]})
    push(pg)
    pg.wait_for_timeout(500)
    pg.click("#lp-tonow")
    wait(pg, "() => LivePlayer.debug.playing === 'n-x'")
    assert never_heard(pg, ["n-y"]) == []
    assert not pg.errors, pg.errors


def test_skip_to_now_keeps_the_stream_on_the_air_and_its_clip_is_not_skipped(browser, live_site):  # noqa: F811
    """70 s into a long transmission (the page's clock moved on): skip to now keeps it playing live, the queued ones
    behind it skipped; its clip is decided by its own end (heard live), never skipped as from before the click nor
    played again."""
    air = Air()
    air.prefs = prefs(rules={"view:ours": "normal", "svc:police": "normal"})
    fetched = []
    pg = open_console(browser, live_site, air)
    pg.on("request", lambda r: fetched.append(r.url) if "/api/audio/" in r.url else None)
    armed_and_wanting(pg, live_site)
    sid = f"FG1-{int(time.time() * 1000)}"
    live_site.station.key_up(sid, "FG1", 5.0, end={"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 5.0}]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.live")
    for rid in ("q-1", "q-2"):
        air.heard(rid, "p25:westchester:2222", "police", False, 1, "PD Main", talkgroup=2222)
    push(pg)
    wait(pg, "() => LivePlayer.debug.normal === 2")
    later(pg, 70)
    t0 = debug(pg)["t"]
    pg.click("#lp-tonow")
    pg.wait_for_timeout(700)
    d = debug(pg)
    assert d["playing"] == f"live:{sid}" and d["t"] > t0, d       # still playing, on from where it was
    assert d["normal"] == 0 and never_heard(pg, ["q-1", "q-2"]) == []
    live_site.station.join()
    air.heard(sid, "fm:FG1", "fire", True, 5, "FG1", start=live_site.station.keyup_at)
    push(pg)
    wait(pg, f"() => LivePlayer.seen('{sid}')")
    wait(pg, "() => !LivePlayer.debug.playing", timeout=10000)
    pg.wait_for_timeout(500)
    assert not pg.evaluate(f"() => LivePlayer.gone('{sid}')")       # heard live: never counted skipped
    assert not any(sid in u for u in fetched), fetched              # nor played again
    assert not pg.errors, pg.errors


def test_skip_to_now_joins_a_stream_on_the_air_live(browser, live_site):  # noqa: F811
    other = Air()                                                   # another console, listening (the stream goes on)
    pg2 = open_console(browser, live_site, other)
    armed_and_wanting(pg2, live_site)
    air = Air()
    air.prefs = prefs(rules={"view:ours": "normal"})
    pg = open_console(browser, live_site, air)
    armed_and_wanting(pg, live_site)
    pause(pg)
    bk = [f"bk-{i}" for i in range(5)]
    for rid in bk:
        air.heard(rid, "fm:FG1", "fire", True, 1, "FG1")
    push(pg)
    wait(pg, "() => LivePlayer.debug.normal === 5")
    sid = f"FG1-{int(time.time() * 1000)}"
    live_site.station.key_up(sid, "FG1", 6.0, end={"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 6.0}]})
    wait(pg2, f"() => LivePlayer.debug.playing === 'live:{sid}'")    # on the air
    assert debug(pg)["streams"] == 0                                 # paused: not taken here
    pg.click("#lp-tonow")
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.live")
    assert pg.is_visible("#lp-now .lp-live")
    assert never_heard(pg, bk) == []
    assert debug(pg)["normal"] == 0
    live_site.station.join()
    assert not pg.errors, pg.errors


def signed_out_once(pg, rid):
    """The sign-in ends as `rid` loads (its clip refused once, SessionWatch says out) and comes back on sign_in(pg)."""
    pg.evaluate("""() => { const W = window.SessionWatch;
      W.check = () => Promise.resolve("out");
      W.whenIn = () => new Promise((r) => { window.__signIn = r; }); }""")
    n = {"left": 1}

    def refuse(route):
        if n["left"]:
            n["left"] -= 1
            route.fulfill(status=401, body="", content_type="text/plain")
        else:
            route.fallback()
    pg.route(lambda url: f"/api/audio/{rid}.wav" in url, refuse)


def sign_in(pg):
    wait(pg, "() => typeof window.__signIn === 'function'")
    pg.evaluate("() => window.__signIn('in')")


def test_a_clip_played_by_hand_is_a_hold_what_got_too_old_goes_at_its_end(browser, site):  # noqa: F811
    air = Air()
    pg = open_console(browser, site, air)
    listen_on(pg)
    air.secs["by-hand"] = 1.5
    pg.evaluate("() => { player.src = '/api/audio/by-hand.wav'; return player.play(); }")
    wait(pg, "() => LivePlayer.debug.held")                          # (manual: the hand-played clip holds it)
    later(pg, 100)
    t = time.time()
    air.heard("p-old", "fm:FG1", "fire", True, 1, "FG1", start=t, end=t + 1)          # ended 99 s ago
    air.heard("p-new", "fm:FG1", "fire", True, 1, "FG1", start=t + 97, end=t + 99)    # ended 1 s ago
    push(pg)
    wait(pg, "() => LivePlayer.debug.priority === 2")
    wait(pg, "() => !LivePlayer.debug.held", timeout=10000)          # its end
    wait(pg, "() => LivePlayer.debug.playing === 'p-new'")
    assert never_heard(pg, ["p-old"]) == []
    assert not pg.errors, pg.errors


def test_a_sign_out_is_a_hold_and_the_clip_it_held_survives_a_long_sign_in(browser, site):  # noqa: F811
    """#818: the clip the sign-in cut plays once signed in again, however long that took (owed); the sign-out was a
    hold, so a Priority one that ended long ago meanwhile goes."""
    air = Air()
    pg = open_console(browser, site, air)
    listen_on(pg)
    signed_out_once(pg, "p-cut")
    air.heard("p-cut", "fm:FG1", "fire", True, 1, "FG1")
    push(pg)
    wait(pg, "() => typeof window.__signIn === 'function' && LivePlayer.debug.priority === 1")
    later(pg, 100)                                                   # a long sign-in
    t = time.time()
    air.heard("p-old", "fm:FG1", "fire", True, 1, "FG1", start=t, end=t + 1)          # ended 99 s ago
    push(pg)
    wait(pg, "() => LivePlayer.debug.priority === 2")
    sign_in(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'p-cut'")
    assert never_heard(pg, ["p-old"]) == []
    assert not pg.evaluate("() => LivePlayer.gone('p-cut')")
    assert not pg.errors, pg.errors


def test_a_sign_out_on_the_priority_one_over_a_normal_one_applies_the_hold_at_once(browser, site):  # noqa: F811
    """Signed out while a Priority one plays over a Normal one (its second element): signed in again goes on there
    (overDone), and the hold applies then too, never left over for a later re-arm."""
    air = Air()
    air.prefs = prefs(rules={"view:ours": "priority", "svc:police": "normal"})
    pg = open_console(browser, site, air)
    listen_on(pg)
    air.heard("n-1", "p25:westchester:2222", "police", False, 8, "PD Main", talkgroup=2222)
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'n-1' && LivePlayer.debug.t > 0.3")
    signed_out_once(pg, "p-cut")
    air.heard("p-cut", "fm:FG1", "fire", True, 1, "FG1")
    push(pg)
    wait(pg, "() => typeof window.__signIn === 'function'")
    later(pg, 100)
    t = time.time()
    air.heard("p-old", "fm:FG1", "fire", True, 1, "FG1", start=t, end=t + 1)          # ended 99 s ago
    push(pg)
    wait(pg, "() => LivePlayer.debug.priority === 2")
    sign_in(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'p-cut'")
    assert never_heard(pg, ["p-old"]) == []
    assert pg.evaluate("() => LivePlayer.gone('n-1')")              # the Normal one under it: 100 s old, gone
    assert not pg.errors, pg.errors


def test_a_pause_during_an_old_normal_stream_on_the_air_keeps_it(browser, live_site):  # noqa: F811
    """The stream on the air is the present: a pause during it (its start older than max_age by now) and play again
    goes on with it, never drops it as too old."""
    air = Air()
    air.prefs = prefs(rules={"view:ours": "normal"})
    pg = open_console(browser, live_site, air)
    armed_and_wanting(pg, live_site)
    sid = f"FG1-{int(time.time() * 1000)}"
    live_site.station.key_up(sid, "FG1", 6.0, end={"outcome": "clip", "clips": [{"id": sid, "offset_s": 0.0, "dur_s": 6.0}]})
    wait(pg, f"() => LivePlayer.debug.playing === 'live:{sid}' && LivePlayer.debug.t > 0.3")
    later(pg, 70)
    pause(pg)
    pg.wait_for_timeout(300)
    pg.click("#lp-pp")
    pg.wait_for_timeout(500)
    d = debug(pg)
    assert d["playing"] == f"live:{sid}" and d["live"], d
    assert not pg.evaluate(f"() => LivePlayer.gone('live:{sid}')")
    live_site.station.join()
    assert not pg.errors, pg.errors


# -- with mute (#1195): owed after a mute meets skip to now, a long pause and the end-age rule -------------------------
def _silence(pg, on=True):
    if (pg.get_attribute("#lp-mute", "aria-pressed") == "true") != on:
        pg.click("#lp-mute")


POL = {"view:ours": "priority", "svc:police": "normal"}


def test_skip_to_now_lets_go_of_owed_muted_clips_but_what_it_keeps(browser, site):  # noqa: F811
    """A Normal clip and a fresh Priority one played muted are owed; skip to now lets the Normal one go (skipped, never
    heard) and keeps the Priority one, which plays on unmute."""
    air = Air()
    air.prefs = prefs(rules=POL)
    pg = open_console(browser, site, air)
    listen_on(pg)
    _silence(pg)
    air.heard("fg-p", "fm:FG1", "fire", True, 1, "FG1")
    air.heard("pd-n", "p25:westchester:2222", "police", False, 1, "PD Main", talkgroup=2222)
    push(pg)
    wait(pg, "() => LivePlayer.mutedOwed.length === 2", timeout=10000)
    pg.click("#lp-tonow")
    wait(pg, "() => LivePlayer.mutedOwed.length === 1")
    assert pg.evaluate("() => LivePlayer.mutedOwed.map((x) => x.id)") == ["fg-p"]
    assert pg.evaluate("() => LivePlayer.gone('pd-n')")
    _silence(pg, on=False)
    got = order(pg, ["fg-p"], timeout=6.0)
    assert got == ["fg-p"], got
    pg.wait_for_timeout(1500)
    assert debug(pg)["playing"] is None
    assert not pg.errors, pg.errors


def test_a_clip_playing_muted_through_a_long_pause_is_owed_then_the_mute_rule_decides(browser, site):  # noqa: F811
    """Muted from its start, paused, played again 300 s later still muted: too old for the pause's rule, but never
    heard, so it is owed (never dropped unheard). On unmute (a mute longer than Max age) the mute's rule decides: a
    Priority one is kept and plays (whole); a Normal one owed by then is let go (gone)."""
    air = Air()
    air.prefs = prefs(rules=POL)
    pg = open_console(browser, site, air)
    listen_on(pg)
    _silence(pg)
    air.heard("pd-n", "p25:westchester:2222", "police", False, 1.0, "PD Main", talkgroup=2222)
    push(pg)
    wait(pg, "() => LivePlayer.mutedOwed.length === 1", timeout=8000)              # pd-n played muted: owed
    air.heard("fg-p", "fm:FG1", "fire", True, 6, "FG1")
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'fg-p' && LivePlayer.debug.t > 1.0")
    m = pg.evaluate("() => LivePlayer.clipMute")
    assert m is not None and m < 0.3, m                                            # muted from its start
    pause(pg)
    later(pg, 300)
    pg.click("#lp-pp")                                                             # play, still muted
    wait(pg, "() => LivePlayer.mutedOwed.some((x) => x.id === 'fg-p')")
    assert not pg.evaluate("() => LivePlayer.gone('fg-p')")
    _silence(pg, on=False)
    got = order(pg, ["fg-p"], timeout=6.0)
    assert got == ["fg-p"], got
    assert debug(pg)["t"] < 0.8                                                    # whole: muted from its start
    assert pg.evaluate("() => LivePlayer.gone('pd-n')")                            # Normal, long mute: let go
    assert not pg.errors, pg.errors


def test_a_long_mute_lets_go_of_a_requeued_owed_normal_clip_in_the_queue(browser, site):  # noqa: F811
    """A Normal clip muted partway and sent back to the queue (sound refused for a Priority one) is owed from its mute;
    after a mute longer than Max age it is let go from the queue on unmute (gone), as an owed one."""
    air = Air()
    air.prefs = prefs(rules=POL)
    pg = open_console(browser, site, air)
    listen_on(pg)
    air.heard("pd-1", "p25:westchester:2222", "police", False, 6, "PD Main", talkgroup=2222)
    push(pg)
    wait(pg, "() => LivePlayer.debug.playing === 'pd-1' && LivePlayer.debug.t > 1.2")
    _silence(pg)
    pg.evaluate("""() => { const real = HTMLMediaElement.prototype.play; let once = true;
        HTMLMediaElement.prototype.play = function () {
          if (once) { once = false; return Promise.reject(Object.assign(new Error("no"), { name: "NotAllowedError" })); }
          return real.call(this); }; }""")
    air.heard("fg-1", "fm:FG1", "fire", True, 1.0, "FG1")
    push(pg)
    wait(pg, "() => !LivePlayer.armed && LivePlayer.debug.paused === 'pd-1'")
    later(pg, 100)
    _silence(pg, on=False)
    wait(pg, "() => LivePlayer.gone('pd-1')")
    assert debug(pg)["paused"] is None
    assert not pg.errors, pg.errors


@pytest.mark.parametrize("how", ["pause", "listening"])
def test_a_long_normal_transmission_that_ended_recently_is_aged_from_its_end(browser, site, how):  # noqa: F811
    """Main's ruling: every age from the transmission's end. A 90 s Normal one that ended 20 s ago (Max age 60) is
    kept after a pause, and on its arrival while listening (it would be 110 s old from its start)."""
    air = Air()
    air.prefs = prefs(rules=POL, max_age=60)
    pg = open_console(browser, site, air)
    listen_on(pg)
    if how == "pause":
        air.heard("pd-x", "p25:westchester:2222", "police", False, 3, "PD Main", talkgroup=2222)
        push(pg)
        wait(pg, "() => LivePlayer.debug.playing === 'pd-x'")
        pause(pg)
    later(pg, 200)                                     # the page's now 200 s on (its start after Listen was armed)
    t = time.time() + 200
    air.heard("pd-long", "p25:westchester:2222", "police", False, 1, "PD Main", talkgroup=2222,
              start=t - 110, end=t - 20)
    push(pg)
    wait(pg, "() => LivePlayer.debug.normal >= 1 || LivePlayer.debug.playing === 'pd-long'")
    if how == "pause":
        pg.click("#lp-pp")
    got = order(pg, ["pd-long"], timeout=8.0)
    assert "pd-long" in got, got
    assert not pg.evaluate("() => LivePlayer.gone('pd-long')")
    assert not pg.errors, pg.errors
