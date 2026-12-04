"""The paging channel's squelch: static opens are not pages (App._static_open), its Open / Close set by an admin inside
a guard (Settings._paging_guard: over the idle max, under the pages), audited, sent to a station that takes it and
applied live; the advisory suggestion may suggest a raise when static is frequent (sizeup/cloud/metricsinsight.py).

Every number is made up: static that quiets the hiss 9-13 dB for under a second or two, pages around 30 dB, an Open of
10 dB (the receiver's default). Synthetic audio only."""

from __future__ import annotations

import json
import random

import numpy as np
import pytest

from sizeup import channels
from sizeup.app import App
from sizeup.cad.store import CadError
from sizeup.cloud import metricsinsight as mi
from sizeup.radio.fm import FRAME, RATE, Channel, Segment
from tests.test_app import PAGE_TEXT, FakeWhisper, tone, voice, wait
from tests.test_cloud import HubRun, base, hub_cfg, station, station_cfg
from tests.test_signal_insight import CFG, DAY, NOW, floor_minutes, transmissions

rng = np.random.default_rng(23)
SOUTH = Channel(470.2, "South 2")
ADMIN = "admin@example.org"


def hiss(s, amp=0.4):
    """No carrier: the discriminator's wideband noise."""
    return (amp * rng.standard_normal(int(RATE * s))).astype(np.float32)


def static(s, down_db=11.5):
    """A static burst: the hiss pushed down a little (down_db of quieting), still flat noise: no tones, no speech."""
    return hiss(s, 0.4 * 10 ** (-down_db / 20))


def keyed(audio, ctcss=156.7):
    """Carrier up: quiet (about 26 dB of quieting), the sub-audible tone under the audio."""
    t = np.arange(len(audio)) / RATE
    return (audio + 0.1 * np.sin(2 * np.pi * ctcss * t) + 0.02 * rng.standard_normal(len(audio))).astype(np.float32)


def weak(audio, q=12.0):
    """audio on a weak carrier: its discriminator noise q dB under the hiss, rising with frequency as FM's does (little
    of it in the voice band), so the squelch reads about q dB of quieting."""
    x = hiss(len(audio) / RATE, 0.4 * 10 ** (-q / 20))
    F = np.fft.rfft(x)
    F *= np.clip(np.fft.rfftfreq(len(x), 1 / RATE) / 4000.0, 0, 1)
    return (np.asarray(audio, np.float32) + np.fft.irfft(F, len(x))).astype(np.float32)


def squelch_segments(app, audio, t0=2_000_000_000.0):
    """audio through a fresh copy of South 2's own squelch (its hang and continuation window): the segments."""
    sq = app._receiver("South 2").new_squelch()
    clock = {"t": t0}
    sq.clock = lambda: clock["t"]
    out = []
    for i in range(0, len(audio) - FRAME + 1, FRAME):
        clock["t"] += FRAME / RATE
        s = sq.feed(audio[i:i + FRAME])
        if s is not None:
            out.append(s)
    return out


@pytest.fixture
def app(tmp_path, monkeypatch):
    a = App(base(clips_dir=str(tmp_path / "clips")))
    a.metrics_seen = []
    monkeypatch.setattr(a, "_metric_tx", lambda label, kind, seg, **kw: a.metrics_seen.append((label, kind)))
    return a


def seg(dur, q_max, quieting=None, audio=None, **kw):
    now = 2_000_000_000.0
    a = hiss(dur, 0.01) if audio is None else audio
    s = Segment(now, now + len(a) / RATE, a, q_max - 1.0 if quieting is None else quieting, **kw)
    s.q_max = q_max
    return s


# -- static opens are not pages ----------------------------------------------------------------------------------------

def test_static_opens_through_the_real_squelch_are_dropped(app):
    audio = np.concatenate([hiss(3.0)] + [p for _ in range(4) for p in (static(0.8), hiss(2.0))])
    segs = squelch_segments(app, audio)
    assert len(segs) == 4 and all(9.0 <= s.q_max < 14.0 and s.end - s.start < 2.0 for s in segs)   # the old "pages"
    for s in segs:
        app._segment(SOUTH, s)
    assert app._static_n == {"South 2": 4}
    assert app.metrics_seen == [("South 2", "noise")] * 4          # noise, as on a traffic channel
    assert list(app.pages) == [] and app.pagehold.held == {}         # no page, no Radio row, nothing to transcribe
    assert app.state()["pages"] == [] and app.store.active() is None


def test_a_static_open_never_reaches_speech_to_text_or_an_incident(app):
    """Even if speech-to-text would hear a whole dispatch in it, a static open is never transcribed or made a call."""
    app.stt.client = FakeWhisper({1: PAGE_TEXT})
    app.stt.start()
    app._segment(SOUTH, seg(1.0, 12.0))
    app._release_pages(now=2_100_000_000.0)
    assert not app.pages and not app.store.incidents and not app.state()["loose_traffic"]


def test_a_real_tone_page_at_30_db_still_passes(app):
    tx = keyed(np.concatenate([tone(349.1, 1.0), tone(311.1, 3.0), np.zeros(int(0.2 * RATE)), voice(6.0)]))
    [s] = squelch_segments(app, np.concatenate([hiss(3.0), tx.astype(np.float32), hiss(2.0)]))
    assert s.q_max > 20
    app._segment(SOUTH, s)
    assert app.metrics_seen == [("South 2", "page")] and not app._static_n
    assert [p.kind for p in app.pages] == ["page"] and app.pages[0].tones


def test_g1_a_short_weak_spoken_disregard_is_kept(app):
    """A 1.6 s "disregard" at ~12 dB (peak ~13-14, Open 10) has speech in it: a page, never static."""
    [s1] = squelch_segments(app, np.concatenate([hiss(3.0), weak(voice(1.6)), hiss(3.0)]))
    assert s1.end - s1.start < 2.0 and s1.q_max < 14.0
    app._segment(SOUTH, s1)
    assert app.metrics_seen == [("South 2", "page")] and not app._static_n and [p.kind for p in app.pages] == ["voice"]


def test_s3_a_pages_last_weak_voice_after_a_dead_carrier_is_kept(app):
    """A dead carrier (no content: no continuation window after it), then the page's last words, weak: kept."""
    audio = np.concatenate([hiss(3.0), weak(np.zeros(int(RATE * 2.5), np.float32), 26), hiss(0.6), weak(voice(1.2)),
                            hiss(3.0)])
    segs = squelch_segments(app, audio)
    assert len(segs) == 2 and not segs[1].cont and segs[1].end - segs[1].start < 2.0
    for s1 in segs:
        app._segment(SOUTH, s1)
    assert not app._static_n and len(app.pages) == 2
    assert app.metrics_seen == [("South 2", "noise"), ("South 2", "page")]   # (the dead carrier: no page level)


def test_g2_a_lone_tone_before_a_fade_is_kept(app):
    """Tone A alone (1 s at ~12 dB, its B lost in a fade): no pair, but a tone was heard: kept, with its audio."""
    [s1] = squelch_segments(app, np.concatenate([hiss(3.0), weak(tone(349.1, 1.0)), hiss(3.0)]))
    decoded = __import__("sizeup.radio.page", fromlist=["decode_tones"]).decode_tones(s1.audio, app.plan)
    assert not decoded[0] and decoded[1]                             # no pair; a tone heard
    app._segment(SOUTH, s1)
    assert not app._static_n and len(app.pages) == 1 and app.clip(app.pages[0].id)


def test_g3_raising_the_open_never_widens_the_gate(app):
    """Open 20: the line is min(20 + 4, 15) = 15, so a silent 1.8 s carrier at ~17 dB (and any voice) is kept."""
    app._receiver("South 2").set_squelch(20.0, 16.0, None)
    assert channels.static_db(20.0) == 15.0 and channels.static_db(10.0) == 14.0
    assert not app._static_open("South 2", seg(1.8, 17.0), ([], []))
    assert app._static_open("South 2", seg(1.8, 14.5), ([], []))
    [s1] = squelch_segments(app, np.concatenate([hiss(3.0), weak(voice(1.8), 23.5), hiss(3.0)]))
    app._segment(SOUTH, s1)
    assert not app._static_n and len(app.pages) == 1


@pytest.mark.parametrize("dur, q_max, why", [(6.0, 30.0, "long voice page at 30 dB"),
                                             (5.0, 12.0, "weak 12 dB 5-s voice page"),
                                             (1.5, 20.0, "short but strongly quieted"),
                                             (2.0, 11.0, "two seconds: not short")])
def test_voice_pages_that_are_not_static_still_pass(app, dur, q_max, why):
    app._segment(SOUTH, seg(dur, q_max, audio=voice(dur)))
    assert app.metrics_seen == [("South 2", "page")], why
    assert [p.kind for p in app.pages] == ["voice"] and not app._static_n


def test_a_continuation_or_a_key_up_piece_is_never_static(app):
    for kw in ({"cont": True}, {"split": "level"}):
        assert not app._static_open("South 2", seg(0.8, 11.0, **kw), ([], []))
    burst = seg(0.8, 11.0)
    burst.bursts = [np.zeros(800, np.float32)]
    assert not app._static_open("South 2", burst, ([], []))
    assert app._static_open("South 2", seg(0.8, 11.0), ([], []))


def test_the_gate_follows_the_running_open(app):
    s1 = seg(1.0, 13.0)
    assert app._static_open("South 2", s1, ([], []))                 # 13 < 10 + 4
    app._receiver("South 2").set_squelch(8.0, 4.0, None)
    assert not app._static_open("South 2", s1, ([], []))             # 13 >= 8 + 4
    app._receiver("South 2").set_squelch(12.0, 8.0, None)
    assert app._static_open("South 2", s1, ([], []))                 # 13 < min(12 + 4, 15)
    assert not app._static_open("South 2", seg(1.0, 15.5), ([], []))


# -- #973: a tone pair none of ours, nothing said: its own kind ------------------------------------------------------------

def test_an_unknown_pair_alone_is_tones_other_kept_and_learned(app):
    """A weak transmitter's long tone (an A=B code none of ours, ~4.7 s at ~13 dB) and nothing said: never dropped, its
    clip and the unknown-pair learning kept, its metric "tones_other" (never a page's level)."""
    [s1] = squelch_segments(app, np.concatenate([hiss(3.0), weak(tone(1050.0, 4.7), 13), hiss(3.0)]))
    app._segment(SOUTH, s1)
    app._release_pages(now=2_100_000_000.0)
    assert app.metrics_seen == [("South 2", channels.TONES_OTHER)] and not app._static_n
    [p] = app.pages
    assert p.tones and not p.tones[0].names and app.clip(p.id)        # kept, unnamed: for learning


def test_our_pair_is_a_page(app):
    [s1] = squelch_segments(app, np.concatenate([hiss(3.0), weak(np.concatenate([tone(349.1, 1.0), tone(311.1, 3.0)]), 13),
                                                 hiss(3.0)]))
    app._segment(SOUTH, s1)
    assert app.metrics_seen == [("South 2", "page")]


def test_tones_other_never_sets_the_page_level():
    floor = floor_minutes(NOW - 7 * DAY, 7 * 1440, q90=lambda k, r: r.gauss(5.0, 0.4), kind="paging")
    pages = [dict(d, pc=1, tn=1) for d in transmissions(NOW - 7 * DAY, 7 * DAY, [30.0] * 12, kind="page")]
    other = [dict(d, pc=1, tn=1, dur=4.7) for d in transmissions(NOW - 7 * DAY, 7 * DAY, [13.0] * 300, kind="tones_other", seed=9)]
    out = mi.suggest(floor, pages + other, CFG, NOW)
    assert out["pages"] == 12 and out["page_db"] == 30.0 and out["page_min"] == 30.0
    assert mi.check_levels(pages, pages + other, CFG, paging=True) == []
    from sizeup.cloud.metricstore import METRICS
    assert not METRICS["tx_q_open"][1]({"kind": "tones_other"}) and METRICS["tx_q_open"][1]({"kind": "page"})


# -- the guard ---------------------------------------------------------------------------------------------------------

def paging_suggestion(qos, extra=(), idle_q90=5.0, classified=True):
    """mi.suggest over 7 days of a paging channel's floor and toned pages ("tn") at open `qos` (at close: 5 dB under)."""
    floor = floor_minutes(NOW - 7 * DAY, 7 * 1440, q90=lambda k, r: r.gauss(idle_q90, 0.3), kind="paging")
    pages = [dict(d, pc=1, tn=1) if classified else dict(d, tn=1)
             for d in transmissions(NOW - 7 * DAY, 7 * DAY, list(qos), kind="page")]
    return mi.suggest(floor, pages + list(extra), CFG, NOW)


class Levels:
    """Stands in for the hub's metric insight (Insight.paging_levels): the numbers of a suggestion."""

    def __init__(self, sugg=None, **lv):
        keys = mi.GUARD_KEYS + ("pages_held", "others", "days", "why_none")
        self.lv = {**{k: (sugg or {}).get(k) for k in keys}, "pages": (sugg or {}).get("pages", 0), **lv}
        self.forgot = []

    def paging_levels(self, key):
        return dict(self.lv) if key == "South 2" else None

    def forget(self, key):
        self.forgot.append(key)


def post(app, **body):
    return app.cad.settings.post("squelch", {"action": "set", "key": "South 2", "operator": ADMIN, **body})


def test_u1_one_strong_page_is_no_ceiling():
    """One 35 dB page: no page level (under GUARD_PAGES): no ceiling (the guard refuses raises)."""
    out = paging_suggestion([35.0])
    assert out["page_db"] is None and out["open_ceiling"] is None and out["close_ceiling"] is None
    assert paging_suggestion([30.0] * mi.GUARD_PAGES)["open_ceiling"] == 21.0      # min(30, 30 - 6) - 3


def test_u2_the_ceiling_follows_the_weak_tail_not_the_median(app):
    """6 pages at 30 and 4 at 18: the median says 30, the tail 18: Open at most 15."""
    out = paging_suggestion([30.0] * 6 + [18.0] * 4)
    assert out["page_db"] == 30.0 and out["page_min"] == 18.0 and out["open_ceiling"] == 15.0
    app.cad.station_metrics_insight = Levels(out, idle_max=9.0)
    with pytest.raises(CadError, match="pages could be missed"):
        post(app, open_db=15.5)
    post(app, open_db=13)
    assert app._receiver("South 2").squelch.params[0] == 13.0


def test_open_is_guarded_by_the_ceiling_and_warned_near_the_idle_max(app):
    app.cad.station_metrics_insight = Levels(paging_suggestion([30.0] * 12), idle_max=9.0)
    r = post(app, open_db=10.5)                                     # under 9 + 2: a warning, never a refusal
    assert any("idle max 9" in w for w in r["guard"]["warn"])
    app.cad.settings.post("squelch", {"action": "reset", "key": "South 2", "operator": ADMIN})
    with pytest.raises(CadError, match="under open"):
        post(app, open_db=12, close_db=12)
    assert app.cad.settings.squelch_overrides() == {} and app._receiver("South 2").squelch.params == (10.0, 6.0, 6)
    r = post(app, open_db=12.5)                                     # Close: Open less the default hysteresis
    assert app.cad.settings.squelch_overrides() == {"South 2": {"open_db": 12.5, "close_db": 8.5}}
    assert app._receiver("South 2").squelch.params == (12.5, 8.5, 6)    # live, the Min the receiver's
    assert r["guard"]["open_ceiling"] == 21.0 and "South 2" in app.cad.station_metrics_insight.forgot


def test_u3_a_raise_is_at_most_3_db_a_day(app):
    """The metrics only hold the pages that opened the squelch: steps a day apart, each at most 3 dB over the lowest
    Open of the last 24 h, so a raise can't hide the weak tail it would be checked against."""
    app.cad.station_metrics_insight = Levels(paging_suggestion([30.0] * 12), idle_max=6.0)
    clock = {"t": app.cad.store.clock()}
    app.cad.store.clock = lambda: clock["t"]
    with pytest.raises(CadError, match=r"^Open up to 13 dB now \(3 dB a day\)"):
        post(app, open_db=14)
    post(app, open_db=12)
    post(app, open_db=13)                                           # 13 <= 10 (the lowest today) + 3
    with pytest.raises(CadError, match=r"^Open up to 13 dB until \d\d:\d\d tomorrow \(3 dB a day\)"):
        post(app, open_db=13.5)
    post(app, open_db=11)                                           # lower: always (over the idle max)
    clock["t"] += 25 * 3600
    with pytest.raises(CadError, match="Open up to 14 dB now"):
        post(app, open_db=15)
    post(app, open_db=14)
    assert app._receiver("South 2").squelch.params[0] == 14.0


def test_u4_close_stays_under_the_pages_tails_and_is_kept_on_an_open_edit(app):
    out = paging_suggestion([30.0] * 6 + [16.0] * 4)                # at close: 25 and 11 (transmissions(): q - 5)
    assert out["close_ceiling"] == 8.0 and out["open_ceiling"] == 13.0
    app.cad.station_metrics_insight = Levels(out, idle_max=6.0)
    with pytest.raises(CadError, match="the pages' tails"):
        post(app, open_db=12, close_db=9)
    post(app, open_db=12, close_db=7)
    post(app, open_db=11.5)                                         # Open alone: the Close set stays (it still fits)
    assert app.cad.settings.squelch_overrides() == {"South 2": {"open_db": 11.5, "close_db": 7.0}}
    app.cad.settings.post("squelch", {"action": "reset", "key": "South 2", "operator": ADMIN})
    post(app, open_db=12.5)                                         # none set: Open - 4, never over the tails
    assert app.cad.settings.squelch_overrides()["South 2"]["close_db"] == 8.0


def test_u5_polluted_history_never_counts_once_the_station_sorts_its_pages():
    """Long "pages" from before the sorting (an unknown tone, a silent carrier, ~12 dB), with no tone flag, never set
    the ceiling: only toned pages do."""
    old = [dict(d, dur=4.7) for d in transmissions(NOW - 7 * DAY, 7 * DAY, [12.0] * 40, kind="page", seed=11)]
    mixed = paging_suggestion([30.0] * 12, extra=old)
    assert mixed["pages"] == 12 and mixed["page_min"] == 30.0           # never among the toned pages ...
    assert mixed["open_ceiling"] is None and mixed["why_none"] == "untagged"     # ... and no ceiling while they're there
    tagged = [dict(d, pc=1, tn=0) for d in old]                         # the same, sorted by a station that flags tones
    assert paging_suggestion([30.0] * 12, extra=tagged)["open_ceiling"] == 21.0


def test_without_numbers_a_raise_is_refused_and_a_lower_open_allowed(app):
    """No numbers (a fresh hub, too few toned pages, no station with any): fail safe, no raise at all; lower always."""
    with pytest.raises(CadError, match="^under 10 toned pages in 7 d to check a raise against: Open 10 dB at most"):
        post(app, open_db=10.5)
    post(app, open_db=8, close_db=5)
    assert app._receiver("South 2").squelch.params == (8.0, 5.0, 6)
    post(app, open_db=10, close_db=6)                               # back up to the default: allowed
    with pytest.raises(CadError, match="Open 10 dB at most"):
        post(app, open_db=11)


def test_a_change_is_audited_who_when_old_and_new_and_reset_goes_back(app):
    app.cad.station_metrics_insight = Levels(paging_suggestion([30.0] * 12), idle_max=9.0)
    post(app, open_db=12, close_db=8)
    a = app.cad.settings.audit_log("radios")[0]
    assert a["key"] == "squelch/South 2" and a["operator"] == ADMIN and a["at"]
    assert (json.loads(a["old"]), json.loads(a["new"])) == ({"open_db": 10.0, "close_db": 6.0}, {"open_db": 12.0, "close_db": 8.0})
    post(app, open_db=13, close_db=9)
    a = app.cad.settings.audit_log("radios")[0]
    assert (json.loads(a["old"]), json.loads(a["new"])) == ({"open_db": 12.0, "close_db": 8.0}, {"open_db": 13.0, "close_db": 9.0})
    app.cad.settings.post("squelch", {"action": "reset", "key": "South 2", "operator": ADMIN})
    assert app._receiver("South 2").squelch.params == (10.0, 6.0, 6) and app.cad.settings.squelch_overrides() == {}
    assert app.cad.settings.audit_log("radios")[0]["new"] == "default"
    post(app, open_db=12)
    post(app, open_db=None)                                         # null: the default too
    assert app.cad.settings.squelch_overrides() == {} and app._receiver("South 2").squelch.params[0] == 10.0


def test_only_admins_may_set_it():
    from sizeup.cad.api import needs
    assert needs("/api/cad/settings/squelch") == "platform"


def test_an_import_keeps_a_paging_squelch_only_inside_its_guard(app):
    app.cad.station_metrics_insight = Levels(paging_suggestion([30.0] * 12), idle_max=9.0)
    data = app.cad.settings.export()
    data["overrides"]["squelch"] = {"South 2": {"open_db": 22.0, "close_db": 18.0}}
    r = app.cad.settings.post("import", {"action": "apply", "settings": data, "operator": ADMIN})
    assert any("South 2" in n and "skipped (paging" in n for n in r["notes"]) and app._sq_ov == {}
    data["overrides"]["squelch"] = {"South 2": {"open_db": 13.0, "close_db": 9.0, "min_open_s": 1.0}}
    app.cad.settings.post("import", {"action": "apply", "settings": data, "operator": ADMIN})
    assert app._sq_ov == {"South 2": {"open_db": 13.0, "close_db": 9.0}}
    assert app._receiver("South 2").squelch.params == (13.0, 9.0, 6)


# -- hub -> station -----------------------------------------------------------------------------------------------------

def test_the_hub_sends_the_paging_squelch_and_the_station_applies_it_live(tmp_path):
    from tests.test_channels import hub_post
    hub = HubRun(hub_cfg(tmp_path))
    st = None
    try:
        st = station(station_cfg(tmp_path, hub.url), {})
        assert wait(lambda: hub.get("/api/state")["channels"]["sync"]["state"] == "applied", 10)
        assert wait(lambda: any(c["key"] == "South 2" and c["editable"]
                                for c in hub.get("/api/cad/squelch")["channels"]), 10)
        fg1 = st._receiver("FG1").squelch.params
        code, _ = hub_post(hub, "squelch", {"action": "set", "key": "South 2", "open_db": 9, "close_db": 5})
        assert code == 200                                          # (lower: always; no pages to check a raise)
        assert wait(lambda: st._receiver("South 2").squelch.params == (9.0, 5.0, 6), 10)
        assert st._receiver("FG1").squelch.params == fg1                # the other channels untouched
        assert st.cad.settings.audit_log("radios")[0]["operator"] == "hub"
        assert wait(lambda: hub.get("/api/state")["channels"]["sync"]["state"] == "applied", 10)
        assert hub_post(hub, "squelch", {"action": "set", "key": "South 2", "open_db": 13})[0] >= 400   # no pages: no raise
        assert hub_post(hub, "squelch", {"action": "reset", "key": "South 2"})[0] == 200
        assert wait(lambda: st._receiver("South 2").squelch.params == (10.0, 6.0, 6), 10)
    finally:
        if st is not None:
            st.link.stop()
        hub.close()


def test_an_older_station_is_never_sent_a_paging_squelch(tmp_path):
    hub = HubRun(hub_cfg(tmp_path))
    try:
        app = hub.app
        rows = [{"label": "South 2", "channel_kind": "paging", "min_open_s": 0.3,
                 "squelch_default": {"open_db": 10.0, "close_db": 6.0, "min_open_s": 0.3}},
                {"label": "FG1", "channel_kind": "traffic", "min_open_s": 0.3,
                 "squelch_default": {"open_db": 10.0, "close_db": 6.0, "min_open_s": 0.3}}]
        app._sq_ov = {"South 2": {"open_db": 14.0, "close_db": 10.0}, "FG1": {"open_db": 12.0}}
        app.hub.status = {"channels": {"sig": "x", "squelch_ok": True}, "radios": rows}       # before paging
        want = app.channel_desired()
        assert want["squelch"] == {"FG1": {"open_db": 12.0}}
        app.hub.status = {"channels": {"sig": want["sig"], "squelch_ok": True}, "radios": rows}
        assert "paging squelch" in app.channels_sync()["detail"]
        app.hub.status = {"channels": {"sig": "x", "squelch_ok": True, "squelch_paging_ok": True}, "radios": rows}
        assert app.channel_desired()["squelch"] == {"South 2": {"open_db": 14.0, "close_db": 10.0},
                                                    "FG1": {"open_db": 12.0}}
    finally:
        hub.close()


def test_fit_squelch_agrees_on_both_sides():
    kinds = {"South 2": "paging", "FG1": "traffic"}
    d = lambda k: {"open_db": 10.0, "close_db": 6.0, "min_open_s": 0.3}       # noqa: E731
    m = {"South 2": {"open_db": 14.0, "min_open_s": 1.0}, "FG1": {"open_db": 12.0}}
    assert channels.fit_squelch(m, kinds, d)[0] == {"FG1": {"open_db": 12.0}}                 # an older station's
    assert channels.fit_squelch(m, kinds, d, paging=True)[0] == {"South 2": {"open_db": 14.0}, "FG1": {"open_db": 12.0}}
    kept, why = channels.fit_squelch({"South 2": {"min_open_s": 1.0}}, kinds, d, paging=True)
    assert kept == {} and "Open / Close only" in why[0]


# -- the metrics: static is never a page; the advisory may raise ----------------------------------------------------------

def static_pages(n, q=(9.0, 13.0), seed=7):
    """What the station recorded as "page" before the gate: short static at 9-13 dB."""
    r = random.Random(seed)
    return sorted(({"k": "tx", "at": NOW - 7 * DAY + r.random() * 7 * DAY, "kind": "page", "dur": round(r.uniform(0.4, 1.6), 2),
                    "q": round(r.uniform(*q) - 0.5, 1), "qo": round(r.uniform(*q) - 1, 1), "qx": round(r.uniform(*q), 1),
                    "qc": 6.5} for _ in range(n)), key=lambda d: d["at"])


def test_real_page_tells_static_from_pages():
    assert not channels.real_page({"kind": "page", "dur": 0.8, "qx": 12.0, "q": 11.0}, 10.0)
    assert channels.real_page({"kind": "page", "dur": 0.8, "qx": 15.0}, 10.0)
    assert channels.real_page({"kind": "page", "dur": 5.0, "q": 12.0}, 10.0)
    assert channels.real_page({"kind": "page", "dur": 0.8, "q": 12.0, "cont": 1}, 10.0)
    assert not channels.real_page({"kind": "noise", "dur": 5.0, "q": 30.0})
    assert "noise" not in mi.REAL_KINDS


def test_static_never_counts_as_pages_and_frequent_static_suggests_a_raise():
    floor = floor_minutes(NOW - 7 * DAY, 7 * 1440, q90=lambda k, r: r.gauss(5.0, 0.4), kind="paging")
    pages = [dict(d, tn=1) for d in transmissions(NOW - 7 * DAY, 7 * DAY, [random.Random(k).uniform(28, 32)
                                                                          for k in range(20)], kind="page")]
    noise = static_pages(200)
    out = mi.suggest(floor, pages + noise, CFG, NOW)
    assert out["pages"] == 20 and out["static"] == 200 and 28 <= out["page_db"] <= 32
    assert out["real"] == 20                                         # the static "pages" never among the real ones
    assert out["open"] > out["cur_open"] == 10.0 and out["open"] >= 13.5     # over the static's peaks
    assert out["open"] <= out["page_db"] - mi.PAGE_GAP_DB
    assert out["info"] == "paging: advisory" and not out["apply"] and "static" in out["why"]
    # the same static recorded as "noise" (the gate, now): the same
    as_noise = [dict(d, kind="noise") for d in noise]
    assert mi.suggest(floor, pages + as_noise, CFG, NOW)["open"] == out["open"]
    # rare static: never above the running Open
    calm = mi.suggest(floor, pages + noise[:5], CFG, NOW)
    assert calm["open"] <= 10.0 and "static" not in calm["why"]


def test_the_guard_numbers_come_before_a_day_of_data():
    floor = floor_minutes(NOW - 3 * 3600, 180, q90=lambda k, r: r.gauss(9.0, 0.3), kind="paging")
    tx = [dict(d, tn=1) for d in transmissions(NOW - 3 * 3600, 3 * 3600, [30.0, 31.0, 29.0] * 4, kind="page")]
    out = mi.suggest(floor, tx, CFG, NOW)
    assert out["state"] == "short" and out["idle_max"] is not None and 9.5 <= out["idle_max"] <= 11.0
    assert out["page_db"] == 30.0 and out["open_ceiling"] == 21.0    # the pages' median at open; min(29, 24) - 3


def test_page_level_shift_ignores_static_recorded_as_pages():
    before = transmissions(NOW - 2 * DAY, DAY, [30.0] * 6, kind="page")
    after = transmissions(NOW - DAY, DAY, [30.0] * 6, kind="page", seed=4) + static_pages(40)
    assert mi.check_levels(before, after, CFG, paging=True) == []


def test_tones_other_has_its_own_colour_on_the_signal_chart():
    from pathlib import Path
    static_dir = Path(__file__).resolve().parent.parent / "sizeup" / "web" / "static"
    js = (static_dir / "signal-panel.js").read_text()
    css = (static_dir / "settings.css").read_text() + (static_dir / "style.css").read_text()
    assert '["tones_other", "Tones (not ours)", "sg-tones"]' in js
    assert ".sg-tones { fill: var(--viz-5); }" in css and "--viz-5:" in css


# -- re-review: the step limit through an import, the Open ceiling's weakest page and continuations -----------------------

def import_squelch(app, sq):
    data = app.cad.settings.export()
    data["overrides"]["squelch"] = sq
    return app.cad.settings.post("import", {"action": "apply", "settings": data, "operator": ADMIN})


def test_a1_an_import_never_bypasses_the_step_limit(app):
    """An import's audit row has no old value: it counts as the receiver's default, so 10 stays the day's lowest."""
    app.cad.station_metrics_insight = Levels(paging_suggestion([30.0] * 12), idle_max=6.0)
    import_squelch(app, {"South 2": {"open_db": 13.0, "close_db": 9.0}})
    assert app._receiver("South 2").squelch.params[0] == 13.0
    with pytest.raises(CadError, match=r"^Open up to 13 dB until \d\d:\d\d"):
        post(app, open_db=16)
    r = import_squelch(app, {"South 2": {"open_db": 16.0, "close_db": 12.0}})
    assert any("South 2" in n and "skipped (paging: Open up to 13 dB" in n for n in r["notes"])
    assert "South 2" not in app._sq_ov and app._receiver("South 2").squelch.params[0] != 16.0   # (left out of the import)


def test_a1_the_step_limit_reads_its_rows_past_other_radio_edits(app):
    """The audit is read by key: 300 other Radios rows since never hide the squelch row that started the day."""
    app.cad.station_metrics_insight = Levels(paging_suggestion([30.0] * 12), idle_max=6.0)
    post(app, open_db=13)
    with app.cad.store.tx() as db:
        for k in range(300):
            app.cad.settings._audit(db, app.cad.store.clock(), ADMIN, "radios", f"channels/FG{k}", None, {"record": True})
    with pytest.raises(CadError, match="Open up to 13 dB until"):
        post(app, open_db=16)


def test_a2_one_weak_page_in_twenty_holds_the_open_ceiling():
    out = paging_suggestion([30.0] * 19 + [14.0])
    assert out["page_min"] == 14.0 and out["open_ceiling"] == 11.0       # min(14, 30 - 6) - 3: never over the weak one


def test_a2_continuations_count_for_close_only():
    """A page back after a fade re-opens at Close: its level at open is low and says nothing about the Open."""
    conts = [dict(d, pc=1, tn=0, cont=1, qc=7.0) for d in transmissions(NOW - 7 * DAY, 7 * DAY, [8.0] * 4, kind="page", seed=13)]
    out = paging_suggestion([30.0] * 20, extra=conts)
    assert out["pages"] == 20 and out["page_min"] == 30.0 and out["open_ceiling"] == 21.0
    assert out["close_ceiling"] == 4.0                                  # the continuations' tails (7) - 3


def test_untagged_history_is_flagged_for_the_card():
    old = [dict(d, dur=4.7) for d in transmissions(NOW - 7 * DAY, 7 * DAY, [12.0] * 4, kind="page", seed=11)]
    assert paging_suggestion([30.0] * 6, extra=old, classified=True)["untagged"]
    assert paging_suggestion([30.0] * 12, extra=old)["untagged"]                         # while they're in the window
    assert not paging_suggestion([30.0] * 12)["untagged"]


def test_a_short_weak_word_is_speech():
    """A 0.6 s weak word measures ~0.26-0.28 s of speech: over PAGING_SPEECH_S (0.15); static 0.0."""
    from sizeup.radio.fm import speech_seconds
    assert channels.PAGING_SPEECH_S == 0.15
    assert speech_seconds(static(0.8)) < channels.PAGING_SPEECH_S


# -- final: a page's own weak opening always on the Open side; an Open edit never drags Close down -----------------------

def test_short_weak_toned_pages_count_on_the_open_side_and_voice_key_ups_do_not():
    """A short weak page with tones (sorted "page", "tn") at 12.5 dB sets the ceiling; a 1.6 s voice-only key-up at
    2-10 dB (kept by the station's gate, no tones: no page) never does (with them the ceiling sat under the idle max)."""
    weak_kept = [dict(d, pc=1, tn=1, dur=1.6, qx=13.5)
                 for d in transmissions(NOW - 7 * DAY, 7 * DAY, [12.5] * 3, kind="page", seed=17)]
    key_ups = [dict(d, pc=1, tn=0, dur=1.6, qx=14.5) for d in transmissions(NOW - 7 * DAY, 7 * DAY, [2.2, 5.0, 9.0], kind="page",
                                                                      seed=18)]
    assert all(channels.real_page(d, 10.0) for d in weak_kept + key_ups)
    out = paging_suggestion([30.0] * 20, extra=weak_kept + key_ups)
    assert out["pages"] == 23 and out["page_min"] == 12.5 and out["open_ceiling"] == 9.5     # min(12.5, 24) - 3


def test_a_new_page_inside_the_continuation_window_is_not_a_continuation(tmp_path):
    """A first page at ~26 dB, 2 s of hiss, then a second page WITH TONES at ~12.5 dB: the squelch marks it cont (it
    came back in the window), but its metric is a page's own opening (no "cont"), so it counts on the Open side."""
    from sizeup.cloud.metrics import Collector
    a = App(base(clips_dir=str(tmp_path / "clips")))
    a.metrics = Collector()
    first = keyed(np.concatenate([tone(349.1, 1.0), tone(311.1, 3.0), np.zeros(int(0.2 * RATE)), voice(4.0)]))
    second = weak(np.concatenate([tone(349.1, 1.0), tone(311.1, 3.0), np.zeros(int(0.2 * RATE)), voice(3.0)]), 12.5)
    segs = squelch_segments(a, np.concatenate([hiss(3.0), first, hiss(2.0), second, hiss(4.0)]))
    assert len(segs) == 2 and segs[1].cont
    for s1 in segs:
        a._segment(SOUTH, s1)
    recs = [r for r in a.metrics.batch()[1] if r.get("k") == "tx"]
    assert [(r["kind"], r.get("cont"), r.get("pc"), r.get("tn")) for r in recs] == [("page", None, 1, 1),
                                                                                    ("page", None, 1, 1)]
    assert recs[1]["qo"] < 16.0
    out = paging_suggestion([30.0] * 20, extra=[dict(recs[1], at=NOW - DAY, hiss=2.4)])     # (the synthetic floor's hiss)
    assert out["page_min"] == recs[1]["qo"]


def test_an_open_edit_never_lowers_the_running_close(app):
    """Pages that fade hard (tails low at close): an Open-only edit keeps the running Close instead of dragging it to
    the tails' ceiling, where static would hold the squelch open."""
    app.cad.station_metrics_insight = Levels(paging_suggestion([30.0] * 12), idle_max=6.0)
    post(app, open_db=13, close_db=9)                               # set while the pages were strong
    out = paging_suggestion([30.0] * 6 + [16.0] * 4)                # since: faded tails, close_ceiling 8
    assert out["close_ceiling"] == 8.0
    app.cad.station_metrics_insight = Levels(out, idle_max=6.0)
    post(app, open_db=12)
    assert app.cad.settings.squelch_overrides()["South 2"] == {"open_db": 12.0, "close_db": 9.0}
    post(app, open_db=9.5)                                          # Close never reaches the Open
    assert app.cad.settings.squelch_overrides()["South 2"] == {"open_db": 9.5, "close_db": 9.0}


# -- the Open ceiling follows the weakest real pages ----------------------------------------------------------------------
# A day like this (all numbers made up): ~60 toned pages at ~31 dB, and seven weak ones opening at 7.7-12.9 dB. An Open
# of 13 would miss them: the guard refuses it, naming the weakest and when.

WEAK_DAY = [11.6, 10.3, 9.9, 10.2, 7.7, 8.8, 12.9]


def test_todays_pattern_refuses_a_raise_to_13_naming_the_weakest_page(app):
    out = paging_suggestion([31.0] * 60 + WEAK_DAY)
    weakest = next(d for d in transmissions(NOW - 7 * DAY, 7 * DAY, [31.0] * 60 + WEAK_DAY, kind="page") if d["qo"] == 7.7)
    assert out["pages"] == 67 and out["page_min"] == 7.7 and out["page_min_at"] == weakest["at"]
    assert out["open_ceiling"] == 4.5                                   # min(7.7, 31 - 6) - 3
    app.cad.station_metrics_insight = Levels(out, idle_max=2.4)
    with pytest.raises(CadError, match=r"^Open 13 dB is over 4\.5 dB: the weakest page in 7 d opened at 7\.7 dB "
                                       r"\((\w{3} \d+ )?\d\d:\d\d\); pages could be missed$"):
        post(app, open_db=13, close_db=9)
    assert app.cad.settings.squelch_overrides() == {} and app._receiver("South 2").squelch.params[0] == 10.0


def test_lowering_is_always_allowed_even_over_the_ceiling_and_into_the_idle_max(app):
    """13 set while the numbers allowed it; now the pages say 4.5 and the idle max 12: going back down is never refused
    (a too-low Open costs static rows, a too-high one costs pages), only warned about."""
    app.cad.station_metrics_insight = Levels(paging_suggestion([30.0] * 12), idle_max=2.4)
    post(app, open_db=13, close_db=9)
    app.cad.station_metrics_insight = Levels(paging_suggestion([31.0] * 60 + WEAK_DAY), idle_max=12.0)
    r = post(app, open_db=10, close_db=6)
    assert app._receiver("South 2").squelch.params == (10.0, 6.0, 6)
    assert any("idle max 12" in w for w in r["guard"]["warn"])
    with pytest.raises(CadError, match="weakest page"):
        post(app, open_db=10.5)
    app.cad.station_metrics_insight = Levels()                          # no numbers at all: lower still
    post(app, open_db=9, close_db=5)
    assert app._receiver("South 2").squelch.params == (9.0, 5.0, 6)


def test_only_toned_pages_count_voice_key_ups_and_the_beacon_never_do():
    voice_only = [dict(d, pc=1, tn=0, dur=1.2) for d in transmissions(NOW - 7 * DAY, 7 * DAY, [2.2] * 30, kind="page", seed=5)]
    beacon = [dict(d, pc=1, tn=1, dur=4.3) for d in transmissions(NOW - 7 * DAY, 7 * DAY, [7.7, 9.6, 12.1] * 10,
                                                                   kind=channels.TONES_OTHER, seed=6)]
    out = paging_suggestion([31.0] * 20, extra=voice_only + beacon)
    assert out["pages"] == 20 and out["page_min"] == 31.0 and out["open_ceiling"] == 22.0
    assert out["others"][0] == 7.7 and len(out["others"]) == 30


def test_a_page_read_against_a_relearned_reference_with_a_strong_body_is_held():
    """A page measured against a reference relearned from a held carrier (well under the channel's own 2.4) whose body
    was strong (qx far over the others' ceiling) opened on what came before it: left out, counted as held. Either alone
    is no evidence: it counts."""
    def weak(hiss, qx, n=2, seed=8):
        return [dict(d, pc=1, tn=1, hiss=hiss, q=30.2, qx=qx, why="steady")
                for d in transmissions(NOW - 7 * DAY, 7 * DAY, [11.6, 10.2][:n], kind="page", seed=seed)]
    out = paging_suggestion([31.0] * 20, extra=weak(-5.0, 43.6))
    assert out["pages"] == 20 and out["pages_held"] == 2 and out["page_min"] == 31.0 and out["open_ceiling"] == 22.0
    assert paging_suggestion([31.0] * 20, extra=weak(14.1, 43.6))["page_min"] == 10.2    # a reference over it: counts
    assert paging_suggestion([31.0] * 20, extra=weak(-5.0, 20.0))["page_min"] == 10.2    # a weak body: counts
    lots = paging_suggestion([31.0] * 20, extra=weak(-5.0, 43.6) + weak(-5.0, 43.6, n=1, seed=9))
    assert lots["pages_held"] == 3 and lots["open_ceiling"] is None and lots["why_none"] == "held"   # 3 of 23: > 10 %


def test_a_raise_that_would_cut_the_beacon_says_so(app):
    beacon = [dict(d, pc=1, tn=1, dur=4.3) for d in transmissions(NOW - 7 * DAY, 7 * DAY, [7.7, 9.6, 10.5, 12.1, 14.0],
                                                                   kind=channels.TONES_OTHER, seed=6)]
    app.cad.station_metrics_insight = Levels(paging_suggestion([31.0] * 20, extra=beacon), idle_max=2.4)
    r = post(app, open_db=11)
    assert r["guard"]["warn"] == ["would stop recording 3 of 5 tone-only signals not ours in 7 d "
                                  "(the 990 Hz beacon; weakest 7.7 dB)"]
    assert app._receiver("South 2").squelch.params[0] == 11.0           # the admin decides: a warning, not a refusal


def test_combine_levels_pools_the_toned_pages_and_ignores_a_station_without_any():
    full = paging_suggestion([31.0] * 60 + WEAK_DAY)
    empty = {"minutes": 1, "pages": 0, "idle_max": None, "open_ceiling": None, "close_ceiling": None, "page_min": None}
    one = mi.combine_levels([full, empty])
    assert one["open_ceiling"] == 4.5 and one["page_min"] == 7.7 and one["page_min_at"] == full["page_min_at"]
    assert mi.combine_levels([]) is None and mi.combine_levels([empty])["open_ceiling"] is None


def test_a_station_with_a_few_weak_toned_pages_pulls_the_pooled_ceiling_down():
    """A: 12 toned pages at 31. B: 9 (too few alone), one of them at 7.7: the pooled 21 set's weakest is 7.7."""
    a = paging_suggestion([31.0] * 12)
    b = paging_suggestion([30.0] * 8 + [7.7], idle_q90=7.0)
    assert a["open_ceiling"] == 22.0 and b["open_ceiling"] is None and b["why_none"] == "few"
    both = mi.combine_levels([a, b])
    assert both["pages"] == 21 and both["page_min"] == 7.7 and both["open_ceiling"] == 4.5
    assert both["idle_max"] == max(a["idle_max"], b["idle_max"])
    assert b["close_ceiling"] is None and both["close_ceiling"] == a["close_ceiling"]
    old = dict(paging_suggestion([31.0] * 12, extra=[{"k": "tx", "at": NOW - DAY, "kind": "page", "qo": 30.0}]))
    assert mi.combine_levels([a, old])["why_none"] == "untagged"        # any station's untagged pages: no ceiling


def test_a_station_id_seen_once_never_blinds_the_guard(tmp_path):
    """A second station id that sent one floor record for the channel (the same dongle, a minute) used to make the
    channel "two stations": no numbers, and the guard fell back to default + 6, letting a raise over weak pages through.
    Its numbers are ignored now: the real station's ceiling holds."""
    from sizeup.cloud.metricstore import MetricStore
    store = MetricStore(tmp_path / "metrics.sqlite", clock=lambda: NOW)
    floor = [dict(d, s="South 2") for d in floor_minutes(NOW - 7 * DAY, 7 * 1440, q90=lambda k, r: r.gauss(5.0, 0.3),
                                                          kind="paging")]
    pages = [dict(d, s="South 2", pc=1, tn=1) for d in transmissions(NOW - 7 * DAY, 7 * DAY, [31.0] * 60 + WEAK_DAY,
                                                                      kind="page")]
    for i in range(0, len(floor), 2000):
        store.ingest("st-main", floor[i:i + 2000])
    store.ingest("st-main", pages)
    store.ingest("st-once", [dict(floor[-1], at=NOW - 3 * 3600)])
    ins = mi.Insight(store, clock=lambda: NOW, log=lambda s: None)
    assert {st for st, s in ins._live(NOW) if s == "South 2"} == {"st-main", "st-once"}
    lv = ins.paging_levels("South 2", NOW)
    assert lv["open_ceiling"] == 4.5 and lv["page_min"] == 7.7 and lv["pages"] == 67


def test_the_deployment_transition_never_drops_the_weeks_weak_pages(app):
    """The regression the tone flag could bring: a week of sorted pages with no "tn" (a station from before it), weak
    ones among them, then the update and a few hours of strong flagged pages. Those alone would give a 21 dB ceiling
    and let 10 -> 13 through: no ceiling until the untagged week has left the window."""
    week = [dict(d, pc=1) for d in transmissions(NOW - 7 * DAY, 7 * DAY - 4 * 3600, [31.0] * 40 + WEAK_DAY, kind="page")]
    fresh = [dict(d, pc=1, tn=1) for d in transmissions(NOW - 4 * 3600, 4 * 3600, [31.0] * 12, kind="page", seed=4)]
    floor = floor_minutes(NOW - 7 * DAY, 7 * 1440, q90=lambda k, r: r.gauss(5.0, 0.3), kind="paging")
    out = mi.suggest(floor, week + fresh, CFG, NOW)
    assert out["pages"] == 12 and out["untagged"] and out["open_ceiling"] is None and out["why_none"] == "untagged"
    app.cad.station_metrics_insight = Levels(out, idle_max=2.4)
    with pytest.raises(CadError, match="^page readings without the tone flag are still in the window: Open 10 dB at most"):
        post(app, open_db=13, close_db=9)
    post(app, open_db=9, close_db=5)                                    # lower: always
    later = mi.suggest(floor, fresh, CFG, NOW)                          # a week on: only flagged pages in the window
    assert later["open_ceiling"] == 22.0


def test_no_ceiling_for_a_day_after_an_rf_change_and_the_span_is_named(app):
    floor = floor_minutes(NOW - 7 * DAY, 7 * 1440, q90=lambda k, r: r.gauss(5.0, 0.3), kind="paging")
    pages = [dict(d, pc=1, tn=1) for d in transmissions(NOW - 6 * 3600, 6 * 3600, [31.0] * 20, kind="page")]
    fresh = mi.suggest(floor, pages, CFG, NOW, since={"at": NOW - 6 * 3600, "ev": "sdr"})
    assert fresh["open_ceiling"] is None and fresh["why_none"] == "settling" and fresh["page_min"] == 31.0
    app.cad.station_metrics_insight = Levels(fresh, idle_max=2.4)
    with pytest.raises(CadError, match="^under 24 h since the channel's SDR / gain change: Open 10 dB at most"):
        post(app, open_db=11)
    weak = [dict(d, pc=1, tn=1) for d in transmissions(NOW - 2 * DAY, 2 * DAY, [31.0] * 20 + [9.0], kind="page")]
    two = mi.suggest(floor, weak, CFG, NOW, since={"at": NOW - 2 * DAY, "ev": "sdr"})
    assert two["open_ceiling"] == 6.0 and two["days"] == 2.0
    app.cad.station_metrics_insight = Levels(two, idle_max=2.4)
    with pytest.raises(CadError, match=r"the weakest page in 2 d opened at 9\.0 dB"):
        post(app, open_db=11)


def test_a_lone_tone_marks_a_page_toned_and_a_voice_only_one_not(tmp_path):
    """A weak page that lost its B tone (a lone A, no pair decoded) is still a toned page ("tn" 1); a voice-only
    transmission is "tn" 0, never missing (no "tn" at all is a station from before the flag)."""
    from sizeup.cloud.metrics import Collector
    a = App(base(clips_dir=str(tmp_path / "clips")))
    a.metrics = Collector()
    [lone] = squelch_segments(a, np.concatenate([hiss(3.0), weak(tone(349.1, 1.0)), hiss(3.0)]))
    [spoken] = squelch_segments(a, np.concatenate([hiss(3.0), weak(voice(3.0)), hiss(3.0)]), t0=2_000_000_100.0)
    for s1 in (lone, spoken):
        a._segment(SOUTH, s1)
    recs = [r for r in a.metrics.batch()[1] if r.get("k") == "tx"]
    assert [(r["kind"], r["tn"]) for r in recs] == [("page", 1), ("page", 0)]
