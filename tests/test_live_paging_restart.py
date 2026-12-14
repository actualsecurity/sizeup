"""South 2's live audio after a station restart (2026-12-03): a page recorded normally after the station's self-update
with a listener on South 2 and no live stream, and nothing in either log said why. Through the real App wiring (the
receiver's live tap, App._segment_live), synthetic audio only:

- a restarted station (a GainBook file with South 2's page and voice history on disk) streams the next page from its
  key-up, and Settings' squelch saves during the page (five, Open 12.5 -> 10.5) leave the stream as it was;
- a transmission the hub wants that makes no stream says so, once, with the reason (the lane's refusal, the station's
  own Record, a stream the lane had cut): "<label>: live wanted, no stream: <reason>", counted in stats()["missed"];
- a lane whose last POST was slow and then went idle takes the next stream (nothing would ever lift that pause)."""

from __future__ import annotations

import time
from dataclasses import replace

import numpy as np
import pytest

from sizeup.cloud import livelane
from sizeup.cloud.livelane import LiveLane, LiveWant
from sizeup.radio import liveaudio
from sizeup.radio.fm import RATE
from tests.test_live_audio import DT, Clock, Rig, Sink, frames, hiss, keyed, tone, voice

S2_SQUELCH = {"open_db": 12.5, "close_db": 9.0, "min_open_s": 0.3}     # South 2's on the station that day


def page(voice_s=12.0):
    """A two-tone page, a long tone, the dispatcher: one keyed transmission (~30 dB of quieting)."""
    return keyed(np.concatenate([tone(496.8, 1.0), tone(767.4, 3.0), tone(767.4, 6.0), voice(voice_s)]))


def station(tmp_path, want=("fm:South 2", "fm:FG1")):
    """A station App on the deploy's channels, its live capture on a fake lane; -> (app, sink, clock, lines)."""
    from sizeup.app import App
    from tests.test_app import cfg
    from tests.test_atc import FIVE
    app = App(replace(cfg(tmp_path), channels=FIVE))
    app.events = lambda kind, data, clip=None: None
    clock = Clock(time.time())
    sink = Sink(clock)
    lines: list[str] = []
    app.live_audio.sink, app.live_audio.clock, app.live_audio.log = sink, clock, lines.append
    app.live_audio.wanted = lambda key: key in want
    app._sq_ov = {"South 2": dict(S2_SQUELCH)}
    app._apply_squelch()
    return app, sink, clock, lines


def run(app, label, clock, audio, each=None):
    """Audio through the channel's receiver as rtl_fm's start makes it (a fresh squelch, with the tap), each finished
    transmission handled as the channel's worker does. -> the segments."""
    r = app._receiver(label)
    r.squelch = r.new_squelch()                     # (fm.py _run: a new one on every rtl_fm start)
    r.squelch.clock = clock
    segs = []
    for n, f in enumerate(frames(audio)):
        clock.t += DT
        if each is not None:
            each(n, r)
        if (s := r.squelch.feed(f)) is not None:
            segs.append(s)
            app._segment_live(r.channel, s)
    return segs


def test_a_restarted_station_streams_the_next_page_and_squelch_saves_leave_it_alone(tmp_path):
    first, *_ = station(tmp_path)
    assert type(first._receiver("South 2").squelch).__name__ == "TapSquelch"
    for k in range(4):                              # South 2's history: pages and voice-only transmissions
        first._keep_clip(f"South2-{k}000", page(4.0).astype(np.float32), live="South 2")
        first._keep_clip(f"South2-{k}500", keyed(voice(4.0)).astype(np.float32), live="South 2", voice_only=True)
    first.live_audio.gains.flush()
    first.stop()
    path = tmp_path / "live_gains.json"
    assert path.exists() and {"South 2", "South 2#voice"} <= set(liveaudio.GainBook(path)._h)

    app, sink, clock, lines = station(tmp_path)     # the restart: a new process, the same disk
    assert app.live_audio.gains.seed("South 2", "paging") != liveaudio.GainBook(None).seed("South 2", "paging")
    # a carrier up while the new squelch learns its hiss (as on the station: 3.8 dB, 15.7 before), then the page
    from tests.test_page import carrier
    lead = np.concatenate([carrier(int(40 * RATE), 13.0), hiss(3.0)])
    opened = []

    def saves(n, r):
        if r.squelch.open and not opened:
            opened.append(n)
        if opened and n == opened[0] + 280:         # 14 s into the page: Open 12.5 -> 10.5 in five saves
            for o in (12.5, 12.0, 11.5, 11.0, 10.5):
                app._sq_ov = {"South 2": dict(S2_SQUELCH, open_db=o)}
                app._apply_squelch()
    segs = run(app, "South 2", clock, np.concatenate([lead, page(20.0), hiss(6.0)]), saves)
    assert [s.reason for s in segs] == ["quiet"]
    assert app._receiver("South 2").squelch.open_db == 10.5
    [meta] = sink.admits
    assert meta["kind"] == "paging" and meta["key"] == "fm:South 2"
    assert meta["start"] == pytest.approx(segs[0].start, abs=0.06)
    assert sink.when[meta["sid"]] - meta["start"] < 0.6          # from the key-up, not later
    docs = [d for _t, d in sink.chunks[meta["sid"]]]
    assert [d["seq"] for d in docs] == list(range(len(docs)))   # one stream, contiguous, through the saves
    dur = sum(d["ms"] for d in docs) / 1000                    # the whole page (with the pre-roll and the hang)
    assert segs[0].end - segs[0].start <= dur <= segs[0].end - segs[0].start + 2.5
    end = sink.ends[meta["sid"]]
    assert end["outcome"] == "clip" and len(end["clips"]) == 1
    assert not lines and not app.live_audio.missed
    app.stop()


def test_a_wanted_page_the_lane_refuses_is_said_once_with_why(tmp_path):
    app, sink, clock, lines = station(tmp_path)
    sink.refuse = True
    sink.last_refusal = "the stream cap: 4 streams up"
    run(app, "South 2", clock, np.concatenate([hiss(3.0), page(), hiss(6.0)]))
    assert not sink.admits
    assert lines == ["South 2: live wanted, no stream: the lane refused it (the stream cap: 4 streams up)"]
    run(app, "South 2", clock, np.concatenate([hiss(3.0), page(), hiss(6.0)]))    # the next one: counted, not said
    assert len(lines) == 1 and app.live_audio.stats()["missed"] == {"refused": 2}
    clock.t += liveaudio.MISS_LOG_S
    run(app, "South 2", clock, np.concatenate([hiss(3.0), page(), hiss(6.0)]))
    assert lines[-1].endswith("(+1 more since the last line)")
    app.stop()


def test_a_page_the_hub_wants_but_this_station_records_off_is_said(tmp_path, monkeypatch):
    app, sink, clock, lines = station(tmp_path)
    monkeypatch.setattr(app, "channel_pref", lambda key: {"record": False, "transcribe": True, "engine": "auto"})
    run(app, "South 2", clock, np.concatenate([hiss(3.0), page(), hiss(6.0)]))
    assert not sink.admits
    assert lines == ["South 2: live wanted, no stream: Record is off on this station"]
    app.stop()


def test_nothing_is_said_for_a_channel_nobody_wants_or_without_a_hub(tmp_path):
    app, sink, clock, lines = station(tmp_path, want=("fm:FG1",))
    run(app, "South 2", clock, np.concatenate([hiss(3.0), page(), hiss(6.0)]))
    app.live_audio.sink = None
    run(app, "South 2", clock, np.concatenate([hiss(3.0), page(), hiss(6.0)]))
    assert not sink.admits and not lines and not app.live_audio.missed
    app.stop()


def test_a_noise_opening_is_never_said():
    r = Rig("South 2", "paging", hang_s=1.5, continue_s=3.0)
    lines = []
    r.audio.log = lines.append
    r.sink.refuse = True
    r.feed(np.concatenate([hiss(3.0), keyed(np.zeros(int(0.15 * RATE))), hiss(3.0)]))   # under min_open_s
    assert not lines


def test_a_page_folded_into_a_stream_the_lane_cut_is_said():
    """A stream the lane cut (its chunk refused) carries on, refused, through the page's continuation window: the
    page that comes back in it makes no stream of its own, and says so."""
    r = Rig("South 2", "paging", hang_s=1.5, continue_s=3.0)
    lines = []
    r.audio.log = lines.append
    first = keyed(np.concatenate([tone(349.1, 1.0), tone(311.1, 3.0), voice(2.0)]))
    r.feed(np.concatenate([hiss(3.0), first[:int(2.0 * RATE)]]))
    [meta] = r.sink.admits
    r.sink.ends[meta["sid"]] = {"outcome": "lost", "clips": []}     # the lane cuts it: chunk() says no from now on
    r.feed(np.concatenate([first[int(2.0 * RATE):], hiss(2.2), keyed(voice(2.0)), hiss(2.0)]))
    assert len(r.segs) == 2 and r.segs[1].cont
    assert lines == [f"South 2: live wanted, no stream: folded into a stream the lane or the hub cut ({meta['sid']})"]
    assert r.audio.stats()["missed"] == {"folded": 1}         # (the reason's key: never the sid, a fixed set)


def test_a_slow_last_post_never_pauses_the_idle_lane_for_good():
    clock = Clock(1000.0)
    want = LiveWant(clock=clock)
    want.set(["fm:South 2", "fm:FG1"], 30.0)        # (#1036 PR 4: the lane admits only wanted keys)
    lane = LiveLane(lambda t: None, lambda: "s", want, enabled=lambda: True, clock=clock)
    lane._slow = True                               # the last POST, before the lane went idle, took over SLOW_POST_S
    assert lane.admit({"sid": "South2-1", "kind": "paging", "key": "fm:South 2"})
    lane._slow = True                               # with a stream up a POST will come: the pause holds till then
    assert not lane.admit({"sid": "FG1-1", "kind": "fm", "key": "fm:FG1"})
    assert lane.last_refusal == "a slow uplink: new streams paused"
    want.set([], 30.0)
    assert not lane.on() and lane.why_off() == "the want lapsed"


def test_the_missed_counts_have_a_fixed_set_of_keys():
    r = Rig("South 2", "paging", hang_s=1.5, continue_s=3.0)
    r.audio.log = lambda _m: None
    for k, detail in enumerate(["South2-1", "South2-2", "x" * 40]):
        r.audio._missed("South 2", float(k), "folded", detail)
        r.audio._missed("South 2", float(k), "refused", detail)      # (the same transmission: once)
    r.audio._missed("South 2", 9.0, "made-up", "")
    r.audio._flush_miss("South 2")
    assert set(r.audio.stats()["missed"]) <= set(liveaudio.MISS_WHY) and r.audio.stats()["missed"] == {"folded": 3}
    assert {k for _l, k in r.audio._miss_log} == {"folded"}


def test_a_page_already_up_when_the_lane_comes_on_says_late_not_missed():
    r = Rig("South 2", "paging", hang_s=1.5, continue_s=3.0)
    lines = []
    r.audio.log = lines.append
    r.sink.open = False                                             # the lane off at the key-up ...
    def each(rig):
        if rig.sq.open and rig.clock.t - rig.sq._start > 2.0:
            rig.sink.open = True                                    # ... and on 2 s into the page
    r.feed(np.concatenate([hiss(3.0), page(4.0), hiss(4.0)]), each)
    [meta] = r.sink.admits                                          # a partial stream: from where it came on
    assert len(lines) == 1 and lines[0].startswith("South 2: live started 2.")
    assert lines[0].endswith("late: the live lane is off (?)") and "no stream" not in lines[0]
    assert r.audio.stats()["missed"] == {"late": 1}


def test_an_airband_noise_opening_is_never_a_miss_but_a_held_carrier_is():
    clock = Clock(1000.0)
    lines = []
    audio = liveaudio.LiveAudio(lambda _l: "airband", lambda _l: False, clock=clock, log=lines.append)
    audio.sink, audio.wanted = Sink(clock), (lambda key: True)     # the hub asks; Record is off here

    class Sq:                                                       # an AM squelch: open, no `keyed`
        open, _start = True, 1000.0
        _levels = [0.0] * 4                                         # 0.2 s of carrier: a noise opening

    for _ in range(4):
        clock.t += DT
        audio.frame("HPN Tower", np.zeros(320), Sq)
    Sq._levels = [0.0] * 12                                         # 0.6 s: a transmission
    audio.frame("HPN Tower", np.zeros(320), Sq)
    Sq.open = False
    audio.frame("HPN Tower", np.zeros(320), Sq)
    assert lines == ["HPN Tower: live wanted, no stream: Record is off on this station"]


def test_a_transmission_while_the_last_stream_settles_is_still_said():
    """The lock path (the channel's earlier stream still settling, or its pre-roll kept): a transmission the hub wants
    that this station won't stream is said there too."""
    r = Rig("South 2", "paging", hang_s=1.5, continue_s=3.0)
    lines = []
    r.audio.log = lines.append
    r.feed(np.concatenate([hiss(3.0), page(4.0), hiss(0.5)]))       # a stream, its transmission not handled yet
    assert r.sink.admits and r.audio._ch["South 2"].stream is not None
    r.record = False                                                # Record off on this station from here on
    r.clock.t += 2.0
    r.feed(np.concatenate([hiss(4.0), page(4.0), hiss(4.0)]))
    assert "South 2: live wanted, no stream: Record is off on this station" in lines


def test_the_held_want_says_its_changes_and_stale_answers():
    clock = Clock(1000.0)
    lines = []
    want = LiveWant(clock=clock)
    want.log = lines.append
    assert want.update({"rev": 5, "lease_s": 8, "channels": ["fm:FG1", "fm:South 2"]})
    assert want.update({"rev": 5, "lease_s": 8, "channels": ["fm:FG1", "fm:South 2"]})     # a renewal: nothing said
    assert want.update({"rev": 6, "lease_s": 8, "channels": ["fm:FG1", "airband:HPN Tower"]})
    assert not want.update({"rev": 4, "lease_s": 8, "channels": ["fm:South 2"]})
    assert lines == ["live want: +fm:FG1 +fm:South 2 -> 2 channel(s), rev 5",
                     "live want: +airband:HPN Tower -fm:South 2 -> 2 channel(s), rev 6",
                     "live want: an answer's want ignored (rev 4 under the held 6)"]
    for k in range(20):                                             # a flood: a few lines a minute, the rest counted
        want.update({"rev": 7 + k, "lease_s": 8, "channels": [f"fm:C{k}"]})
    assert len(lines) == 3 + 4                                       # (6 changes a minute, the stale one apart)
    clock.t += 61
    want.update({"rev": 99, "lease_s": 8, "channels": []})
    assert lines[-1].endswith("(+16 not said)")


def test_the_lane_forgets_its_last_refusal():
    clock = Clock(1000.0)
    want = LiveWant(clock=clock)
    want.set(["fm:South 2"], 30.0)
    lane = LiveLane(lambda t: None, lambda: "s", want, enabled=lambda: True, clock=clock)
    lane._slow, lane._streams["x"] = True, livelane._S({"sid": "x"}, 3, clock())   # (a stream up: the pause holds)
    assert not lane.admit({"sid": "South2-1", "kind": "paging", "key": "fm:South 2"}) and lane.last_refusal
    lane._slow = False
    del lane._streams["x"]
    assert lane.admit({"sid": "South2-2", "kind": "paging", "key": "fm:South 2"}) and lane.last_refusal == ""


def test_a_streamed_transmission_cut_by_record_off_midway_is_never_called_missed():
    r = Rig("South 2", "paging", hang_s=1.5, continue_s=3.0)
    lines = []
    r.audio.log = lines.append
    def each(rig):
        if rig.sq.open and rig.clock.t - rig.sq._start > 2.0:
            rig.record = False                                      # Record off 2 s into a streamed page
    r.feed(np.concatenate([hiss(3.0), page(4.0), hiss(4.0)]), each)
    [meta] = r.sink.admits
    assert r.sink.ends[meta["sid"]]["outcome"] == "dropped" and not lines and not r.audio.missed
