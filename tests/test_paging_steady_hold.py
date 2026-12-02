"""A South 2 transmission ~48 s after a page, streamed live, ended "dropped" with no row and no log line: the squelch
held open 30 s with nothing in the voice band (NoiseSquelch._steady, #116) and threw all of it away. Synthetic audio,
through the squelch, the live tap and App._segment_live, as on the station:

- a strong keyed carrier with nothing on it (a key-up with no audio) is kept on a paging channel: its own page row,
  its clip, and the live stream ends naming that clip;
- a voice-only transmission at the same spot is its own page and its stream ends with its clip, as before;
- a weak carrier (a spur, a hiss reference learned high: #116) is still dropped, and its stream says "dropped";
- whichever it was, the receiver says so in the log."""

import numpy as np
import pytest

from sizeup.radio.fm import FRAME, RATE, STEADY_FRAMES, Channel, NfmReceiver, NoiseSquelch
from sizeup.radio.liveaudio import sid_of
from sizeup.radio.tap import TapSquelch
from tests.test_live_audio import DT, Clock, Sink, frames
from tests.test_page import PAGING, carrier, hiss, keyed, south2_page, voice_like

S2 = Channel(470.2, "South 2")
GAP_S = 48.0


def run(tmp_path, second):
    """A page, GAP_S of hiss, then `second`, then hiss, through the station's paging path with a listener on South 2.
    -> (the app, the sink, the segments, where `second` begins on the clock)."""
    from sizeup.app import App
    from tests.appcfg import cfg
    app = App(cfg(tmp_path))
    app._kind = {"South 2": "paging"}
    app.events = lambda kind, data, clip=None: None
    clock = Clock(1000.0)
    sink = Sink(clock)
    app.live_audio.sink, app.live_audio.wanted = sink, (lambda key: True)
    app.live_audio.clock = clock
    sq = TapSquelch(NoiseSquelch(clock=clock, **PAGING), app.tap, S2)
    lead = np.concatenate([hiss(4.0), south2_page(), hiss(GAP_S)])
    at = clock.t + len(frames(lead)) * DT
    segs = []
    for f in frames(np.concatenate([lead, second, hiss(6.0)])):
        clock.t += DT
        if (s := sq.feed(f)) is not None:
            segs.append(s)
            app._segment_live(S2, s)                    # (the channel's worker, in order)
    app._release_pages(now=clock.t + 60.0)              # every continuation window over
    return app, sink, segs, at


def second_stream(sink, at):
    [sid] = [m["sid"] for m in sink.admits if m["start"] >= at - 1.0]
    return sid, sink.ends.get(sid)


def test_a_dead_carrier_48_s_after_a_page_is_its_own_recording_and_the_live_end_names_it(tmp_path):
    dead = keyed(np.zeros(int(35.0 * RATE)))           # keyed at a page's strength, nothing said, longer than 30 s
    app, sink, segs, at = run(tmp_path, dead)
    assert [s.reason for s in segs] == ["quiet", "carrier"]
    first, second = segs
    assert second.start == pytest.approx(at, abs=0.3)
    assert second.end - second.start == pytest.approx(STEADY_FRAMES * FRAME / RATE, abs=0.6)   # the first 30 s
    pages = sorted(app.pages, key=lambda p: p.start)
    assert [p.kind for p in pages] == ["page", "voice"]
    page, kept = pages
    assert page.end <= second.start                    # never folded into the page before it
    assert kept.parts[-1]["reason"] == "carrier" and kept.id in app.clips
    assert len(app.clips[kept.id][0]) / RATE == pytest.approx(second.end - second.start, abs=0.1)
    sid, end = second_stream(sink, at)
    assert end is not None and end["outcome"] == "clip"
    [clip] = end["clips"]
    assert clip["id"] == kept.id
    opened = next(m["start"] for m in sink.admits if m["sid"] == sid)
    assert clip["offset_s"] == pytest.approx(kept.start - opened, abs=0.3)
    assert clip["dur_s"] == pytest.approx(kept.end - kept.start, abs=0.1)
    # the page's own stream ended with the page's clip, as before
    first_sid = sid_of("South 2", first.start)
    assert sink.ends[first_sid]["outcome"] == "clip" and [c["id"] for c in sink.ends[first_sid]["clips"]] == [page.id]


def test_a_voice_only_transmission_48_s_after_a_page_is_its_own_page_and_the_live_end_names_it(tmp_path):
    app, sink, segs, at = run(tmp_path, keyed(voice_like(30.0)))
    assert len(segs) == 2
    pages = sorted(app.pages, key=lambda p: p.start)
    assert [p.kind for p in pages] == ["page", "voice"]
    page, voice = pages
    assert page.end <= voice.start and voice.end - voice.start == pytest.approx(30.0, abs=1.0)
    assert voice.id in app.clips
    _sid, end = second_stream(sink, at)
    assert end is not None and end["outcome"] == "clip" and [c["id"] for c in end["clips"]] == [voice.id]


def test_a_weak_carrier_with_nothing_on_it_is_still_dropped_and_the_live_end_says_so(tmp_path):
    app, sink, segs, at = run(tmp_path, carrier(int(40.0 * RATE), 12.0))   # over Open (10), under the static line (14)
    assert [s.reason for s in segs] == ["quiet"]
    assert [p.kind for p in app.pages] == ["page"]
    _sid, end = second_stream(sink, at)
    assert end is not None and end["outcome"] == "dropped" and end["clips"] == []


@pytest.mark.parametrize("q, kept", [(12.0, False), (26.0, True)])
def test_every_steady_hold_is_said_in_the_log(q, kept):
    events = []
    r = NfmReceiver("rtl_fm", "", None, S2, lambda c, s: None, events.append, **PAGING)
    clock = {"t": 0.0}
    r.clock = lambda: clock["t"]
    r.squelch = NoiseSquelch(clock=lambda: clock["t"], **PAGING)
    audio = np.concatenate([hiss(4.0), carrier(int(35.0 * RATE), q), hiss(4.0)])
    segs = []
    for i in range(0, len(audio) - FRAME + 1, FRAME):
        clock["t"] += FRAME / RATE
        if (s := r.squelch.feed(audio[i:i + FRAME])) is not None:
            segs.append(s)
        r._watch_open()
    assert [s.reason for s in segs] == (["carrier"] if kept else [])
    [line] = [e for e in events if "squelch held" in e]
    assert line.startswith("South 2: squelch held 30 s at ")
    assert ("kept as a recording" if kept else "dropped, not a transmission") in line
