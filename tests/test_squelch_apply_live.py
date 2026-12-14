"""A squelch change never cuts an open transmission (2026-12-03 23:16Z: South 2's squelch was saved in the same second a
held carrier's live stream ended "dropped"; that was the #1057 30 s steady cut, not the save, and these pin it down).

Settings > Radios > Squelch reaches the station as the hub's channel push (App.set_channel_prefs -> _apply_squelch ->
NfmReceiver.set_squelch -> NoiseSquelch.set_params): the running squelch takes the new thresholds at its next frame. No
rtl_fm restart, no new squelch, no new segmenter: an open transmission goes on and is recorded whole, and the live lane's
stream ends with its clip. A threshold that makes an open squelch close lets the normal hang close it (never an abort).

Also here: the editor's paging limits (GET /api/cad/squelch "limits": what the guard lets Open / Close be now, with why)
and the idle hiss as shown and measured: during a held carrier the one from before it (#1057 relearns its reference from
the carrier), never the relearned one, and a held carrier is never an idle sample for the guard's numbers.

Synthetic audio only; every number made up."""

from __future__ import annotations

import re

import numpy as np
import pytest

from sizeup.cad.store import CadError
from sizeup.cloud.metrics import Collector, Sampler
from sizeup.radio.fm import FRAME, RATE, STEADY_FRAMES, Channel, NfmReceiver
from sizeup.radio.liveaudio import LiveAudio, mark_clip, sid_of
from sizeup.radio.tap import LiveTap
from tests.test_live_audio import DT, Clock, Sink, frames, hiss, keyed, voice
from tests.test_paging_squelch import Levels, app, paging_suggestion, post, static, weak  # noqa: F401 (app: fixture)


class Rx:
    """A receiver as the station runs one (its squelch with the live tap and the live audio on it), fed by hand on a
    fake clock through the reader's own path (feed, then _deliver)."""

    def __init__(self, label="FG1", kind="traffic", **kw):
        self.clock = Clock()
        self.segs = []
        self.rec = NfmReceiver("rtl_fm", "0", None, Channel(453.0375, label), lambda ch, s: self.segs.append(s), **kw)
        self.rec.clock = self.clock
        self.audio = LiveAudio(lambda _l: kind, lambda _l: True, clock=self.clock)
        self.sink = Sink(self.clock)
        self.audio.sink = self.sink
        self.audio.wanted = lambda key: True
        tap = LiveTap(lambda _l: kind, None, None, clock=self.clock)
        tap.audio = self.audio
        tap.attach(self.rec)
        self.rec.squelch.clock = self.clock
        self.label = label

    def feed(self, x):
        for f in frames(np.asarray(x, np.float32)):
            self.clock.t += DT
            self.rec._deliver(self.rec.squelch.feed(f))

    def settle(self):
        for s in self.segs:
            mark_clip(s, sid_of(self.label, s.start), s.start, s.end)
            self.audio.settle(s)


def secs(seg) -> float:
    return len(seg.audio) / RATE


# -- a change applied live, mid-transmission ----------------------------------------------------------------------------

def test_a_threshold_change_mid_transmission_keeps_it_whole_and_the_live_stream_ends_with_its_clip():
    r = Rx()
    sq = r.rec.squelch
    talk = keyed(voice(4.0))
    r.feed(hiss(3.0))
    r.feed(talk[: 2 * RATE])                                        # 2 s into a 4 s transmission ...
    assert sq.open and not r.segs
    assert r.rec.set_squelch(13.0, 9.0, 0.3)                        # ... Settings saves a new squelch
    r.feed(talk[2 * RATE:])
    r.feed(hiss(2.0))
    assert r.rec.squelch is sq and r.rec.restarts == 0               # never rebuilt, never restarted
    assert sq.params == (13.0, 9.0, 6) and (sq.open_db, sq.close_db) == (13.0, 9.0)   # taken live
    [seg] = r.segs                                                   # one transmission, whole
    assert secs(seg) == pytest.approx(4.0, abs=0.6)
    r.settle()
    [meta] = r.sink.admits
    end = r.sink.ends[meta["sid"]]
    assert end["outcome"] == "clip" and [c["id"] for c in end["clips"]] == [sid_of("FG1", seg.start)]


def test_a_change_that_closes_an_open_squelch_is_a_normal_close_never_an_abort():
    """A weak carrier (~12 dB of quieting) open at 10 / 6; Close raised over it: the hang runs out and it closes as any
    transmission does ("quiet"), what was heard kept, the live stream ending with that clip."""
    r = Rx()
    sq = r.rec.squelch
    r.feed(hiss(3.0))
    r.feed(weak(voice(2.0), q=12.0))
    assert sq.open
    r.rec.set_squelch(18.0, 16.0, 0.3)                              # over the carrier now
    r.feed(weak(voice(3.0), q=12.0))
    r.feed(hiss(1.0))
    assert r.rec.squelch is sq and r.rec.restarts == 0
    [seg] = r.segs
    assert seg.reason == "quiet"
    assert secs(seg) >= 2.0                                         # the 2 s heard before the change: kept
    r.settle()
    [end] = r.sink.ends.values()
    assert end["outcome"] == "clip"


def test_the_hubs_squelch_push_applies_live_on_the_running_receiver(app, monkeypatch):  # noqa: F811
    """The whole station path (App.set_channel_prefs, the hub's channel push) mid-transmission: the running squelch
    takes it, no receiver or squelch is made, the transmission is one segment."""
    r = app._receiver("FG1")
    sq = r.squelch
    made = []
    monkeypatch.setattr(r, "new_squelch", lambda: made.append(1))
    segs = []
    talk = keyed(voice(4.0))
    for x in (hiss(3.0), talk[: 2 * RATE]):
        for f in frames(np.asarray(x, np.float32)):
            if (s := sq.feed(f)) is not None:
                segs.append(s)
    assert sq.open
    app.set_channel_prefs(app.channels_applied()["prefs"], squelch={"FG1": {"open_db": 13.0, "close_db": 9.0}})
    for x in (talk[2 * RATE:], hiss(2.0)):
        for f in frames(np.asarray(x, np.float32)):
            if (s := sq.feed(f)) is not None:
                segs.append(s)
    assert app._receiver("FG1") is r and r.squelch is sq and made == []
    assert sq.params[:2] == (13.0, 9.0)
    [seg] = segs
    assert secs(seg) == pytest.approx(4.0, abs=0.6)


# -- the idle hiss during a held carrier ----------------------------------------------------------------------------------

def held(r):
    """South 2-like: idle hiss, then a carrier with nothing on it past the 30 s steady cut (#1057): held, watched."""
    r.feed(hiss(3.0))
    idle = r.rec.squelch.hiss_db
    r.feed(static(STEADY_FRAMES * FRAME / RATE + 3.0, down_db=13.0))
    return idle


def test_a_held_carrier_never_reads_as_the_hiss_and_shows_as_a_carrier():
    r = Rx("South 2", "paging", hang_s=1.5, continue_s=3.0)
    idle = held(r)
    sq = r.rec.squelch
    assert sq.carrier_held and not sq.open
    assert sq.hiss_db < idle - 8                                    # (the reference relearned from the carrier, #1057)
    st = r.rec.status()
    assert st["hiss_db"] == pytest.approx(idle, abs=0.3)            # shown: the idle hiss from before it
    assert st["carrier_db"] == pytest.approx(13.0, abs=1.5)         # the carrier, on the Open / Close scale
    assert st["quieting_db"] < 3                                    # (against the relearned reference)
    r.feed(hiss(3.0))                                               # gone: the idle reference is back, no carrier
    st = r.rec.status()
    assert not r.rec.squelch.carrier_held and "carrier_db" not in st
    assert st["hiss_db"] == pytest.approx(idle, abs=0.5)


def test_a_held_carrier_is_never_an_idle_sample_for_the_guards_numbers():
    r = Rx("South 2", "paging", hang_s=1.5, continue_s=3.0)
    idle = held(r)
    r.rec.state = "ok"                                              # (running on its dongle)
    app_ = type("A", (), {"receivers": [r.rec], "_kind": {"South 2": "paging"}})()
    smp = Sampler(app_, Collector(), clock=lambda: r.clock.t, log=lambda m: None)
    smp.tick(r.clock.t)
    a = smp._acc["South 2"]
    assert a["q"] == [] and a["open"] == 0                          # neither idle nor open: not sampled as idle
    assert a["hiss"] == [pytest.approx(idle, abs=0.3)]
    r.feed(hiss(3.0))
    smp.tick(r.clock.t)
    assert len(smp._acc["South 2"]["q"]) == 1                       # idle again: sampled


# -- the editor's limits (GET /api/cad/squelch) and the refusals --------------------------------------------------------

def south(app):  # noqa: F811
    return next(c for c in app.cad.settings.squelch_page()["channels"] if c["key"] == "South 2")


def test_the_squelch_page_gives_a_paging_channels_limits_now_the_same_as_the_guard(app):  # noqa: F811
    app.cad.station_metrics_insight = Levels(paging_suggestion([30.0] * 6 + [18.0] * 4), idle_max=9.0)
    clock = {"t": app.cad.store.clock()}
    app.cad.store.clock = lambda: clock["t"]
    lim = south(app)["limits"]
    assert lim["open"] == [4.0, 13.0]                               # lower: always; a raise: 10 + 3 dB a day
    assert lim["open_max_why"] == "Open ≤ 13 dB now (3 dB/day)" and lim["noise_under"] == 11.0
    post(app, open_db=13)
    lim = south(app)["limits"]
    assert lim["open"][1] == 13.0 and re.fullmatch(r"Open ≤ 13 dB until \d\d:\d\d tomorrow \(3 dB/day\)",
                                                  lim["open_max_why"])
    assert lim["until"] is not None
    with pytest.raises(CadError, match=r"Open up to 13 dB until"):
        post(app, open_db=15)                                       # the guard: as before
    clock["t"] += 25 * 3600
    lim = south(app)["limits"]
    assert lim["open"][1] == 15.0                                   # the ceiling binds now (weakest page 18 - 3)
    assert lim["open_max_why"] == "Open ≤ 15 dB: weakest page 18 dB, would be missed" and lim["until"] is None


def test_without_toned_pages_no_raise_over_what_runs(app):  # noqa: F811
    app.cad.station_metrics_insight = Levels(paging_suggestion([22.0] * 3), idle_max=6.0)
    lim = south(app)["limits"]
    assert lim["open"] == [4.0, 10.0] and lim["open_max_why"] == "Open ≤ 10 dB: no raise until 10 toned pages in 7 d"


@pytest.mark.parametrize("why,says", [("untagged", "no raise until untagged page readings leave the 7 d window"),
                                      ("settling", "no raise until 24 h after the SDR / gain change"),
                                      ("held", "no raise: too many pages measured in held carriers"),
                                      ("few", "no raise until 10 toned pages in 7 d")])
def test_no_ceiling_says_why_raises_are_refused(app, why, says):  # noqa: F811
    app.cad.station_metrics_insight = Levels(paging_suggestion([30.0] * 12), idle_max=6.0, open_ceiling=None,
                                             why_none=why)
    lim = south(app)["limits"]
    assert lim["open"] == [4.0, 10.0] and lim["open_max_why"] == f"Open ≤ 10 dB: {says}"
    with pytest.raises(CadError):
        post(app, open_db=10.5)


def test_traffic_channels_have_no_guard_limits(app):  # noqa: F811
    fg1 = next(c for c in app.cad.settings.squelch_page()["channels"] if c["key"] == "FG1")
    assert "limits" not in fg1


@pytest.mark.parametrize("pages,idle,opened,why", [([30.0] * 6 + [18.0] * 4, 9.0, None, None),
                                               ([30.0] * 12, 6.0, 12.0, None),
                                               ([22.0] * 3, None, None, None), ([16.0] * 12, 4.0, None, None),
                                               ([16.0] * 12, 9.0, 7.0, None),
                                               ([30.0] * 6 + [16.0] * 4, 6.0, 12.0, None),
                                               *[([30.0] * 12, 6.0, o, w) for o in (None, 8.0)
                                                 for w in ("untagged", "settling", "held", "few")]])
def test_the_limits_are_exactly_what_the_guard_takes(app, pages, idle, opened, why):  # noqa: F811
    """Every Open and Close on the step grid: inside the GET's limits iff the guard (Settings._paging_guard, whatever
    its math) takes it. The editor only shows the guard's numbers; a change to the guard moves them with it."""
    app.cad.station_metrics_insight = Levels(paging_suggestion(pages), idle_max=idle,
                                             **({"open_ceiling": None, "why_none": why} if why else {}))
    if opened is not None:
        post(app, open_db=opened)
    s = app.cad.settings
    row = south(app)
    lim = row["limits"]
    cur = {**row["default"], **(s.squelch_overrides().get("South 2") or {})}

    def took(open_db, close_db=None):
        try:
            s._paging_guard("South 2", open_db, row["default"], close_db, cur_open=float(cur["open_db"]),
                            cur_close=float(cur["close_db"]))
            return True
        except CadError:
            return False
    grid = [float(v) for v in np.arange(4.0, 30.01, 0.5)]
    assert [v for v in grid if took(v)] == [v for v in grid if lim["open"][0] <= v <= lim["open"][1]]
    o = float(cur["open_db"])                                       # Close under the Open running
    cgrid = [v for v in np.arange(2.0, o - 0.49, 0.5)]
    assert [v for v in cgrid if took(o, float(v))] == [v for v in cgrid if lim["close"][0] <= v <= lim["close"][1]]
