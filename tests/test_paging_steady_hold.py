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
    r._pl_pool.shutdown()                                            # (the hold lines come from its worker)
    assert [s.reason for s in segs] == (["carrier"] if kept else [])
    [line] = [e for e in events if "cut at" in e]
    assert line.startswith("South 2: carrier with no tones or speech cut at 30 s (")
    assert ("kept as a recording" if kept else "dropped, not a transmission") in line
    assert any(e.startswith("South 2: the held carrier went after 0:35") for e in events)     # its real length, when it goes


# -- a page keyed on a carrier that a steady hold left up -------------------------------------------------------------
# After a steady hold the hiss reference is relearned from the carrier that held it (#116: RX must clear). Under it that
# carrier reads ~0 dB, and tones and speech add nothing at 4-7.5 kHz, so a page that then came on the same carrier
# never opened the squelch (and nor did a page just after the carrier went, until the reference came back up): lost.

rng = np.random.default_rng(1057)
PC = ["Port Chester FD"]                        # the test plan's pair, decoded from the air


def on_carrier(x, q):
    """x on a carrier that reads q dB of quieting (its noise under it, the CTCSS tone under the voice band)."""
    t = np.arange(len(x)) / RATE
    return x + 0.4 * 10 ** (-q / 20) * rng.standard_normal(len(x)) + 0.1 * np.sin(2 * np.pi * 156.7 * t)


def page_content(level=1.0):
    from tests.test_page import tone
    return level * np.concatenate([tone(349.1, 1.0), tone(311.1, 3.0), np.zeros(int(0.2 * RATE)), voice_like(6.0)])


def squelch_run(audio):
    from tests.test_squelch_stuck import trace
    return trace(audio, **PAGING)


@pytest.mark.parametrize("hold_s", [35.0, 40.0, 60.0, 95.0])   # 5 s to 65 s after the hold
@pytest.mark.parametrize("q, level", [(26.0, 1.0), (12.0, 1.0), (12.0, 0.25)])   # strong; weak; weak and quiet
def test_a_page_on_the_carrier_that_held_the_squelch_is_recorded_from_its_start(q, level, hold_s):
    from tests.test_page import held_pages
    lead = 4.0
    audio = np.concatenate([hiss(lead), on_carrier(np.zeros(int(hold_s * RATE)), q),
                            on_carrier(page_content(level), q), hiss(6.0)])
    segs, lit, sq = squelch_run(audio)
    content = lead + hold_s
    assert sq.relearned >= 1 and sq.carrier_opens == 1
    pages = held_pages(segs)
    # a strong hold is kept (its first 30 s); a weak one is not; then the page, with its tones
    assert [p.kind for p in pages] == (["voice", "page"] if q >= 14 else ["page"])
    page = pages[-1]
    assert page.departments == PC and len(page.voice) / RATE == pytest.approx(6.0, abs=0.6)
    assert content - 0.5 <= page.start <= content + 0.3
    assert not lit[-int(3 * RATE / FRAME):].any()


def test_a_page_just_after_the_held_carrier_goes_opens_as_before():
    from tests.test_page import held_pages
    audio = np.concatenate([hiss(4.0), on_carrier(np.zeros(int(40 * RATE)), 26.0), hiss(3.0), south2_page(), hiss(6.0)])
    segs, _lit, _sq = squelch_run(audio)
    pages = held_pages(segs)
    assert [p.kind for p in pages] == ["voice", "page"]
    assert pages[-1].departments == PC and pages[-1].start == pytest.approx(47.0, abs=0.3)


@pytest.mark.parametrize("q", [12.0, 26.0])
def test_a_carrier_held_for_minutes_with_nothing_on_it_makes_at_most_one_row(q):
    audio = np.concatenate([hiss(4.0), on_carrier(np.zeros(int(300 * RATE)), q), hiss(10.0)])
    segs, lit, sq = squelch_run(audio)
    assert [s.reason for s in segs] == (["carrier"] if q >= 14 else [])
    assert sq.relearned == 1 and sq.carrier_opens == 0
    assert not lit[int((4.0 + STEADY_FRAMES * FRAME / RATE + 1.0) * RATE / FRAME):].any()


def test_the_weak_periodic_990_hz_tone_is_never_gated():
    # ~4.7 s of 990 Hz from a weak transmitter (~11 dB, just over the 10 dB Open): a transmission every time, on a
    # quiet channel and on a weak carrier a steady hold left up
    from tests.test_page import tone
    burst = on_carrier(tone(990.0, 4.7, amp=0.3), 11.0)
    quiet = np.concatenate([hiss(4.0)] + [np.concatenate([burst, hiss(20.0)]) for _ in range(3)])
    segs, _lit, _sq = squelch_run(quiet)
    assert len(segs) == 3 and all(s.end - s.start == pytest.approx(4.7, abs=0.6) for s in segs)
    held = np.concatenate([hiss(4.0), on_carrier(np.zeros(int(40 * RATE)), 11.0), burst,
                           on_carrier(np.zeros(int(5 * RATE)), 11.0), hiss(6.0)])
    segs, _lit, sq = squelch_run(held)
    assert sq.relearned == 1 and sq.carrier_opens == 1
    [seg] = segs
    assert seg.start == pytest.approx(44.0, abs=0.4) and seg.end - seg.start >= 4.5


@pytest.mark.parametrize("q", [26.0, 12.0])
@pytest.mark.parametrize("hold_s", [35.0, 60.0])
@pytest.mark.parametrize("unkey_s", [0.2, 1.0, 3.0, 6.0, 11.0])
def test_the_carrier_unkeyed_and_keyed_again_with_a_page_is_recorded(q, hold_s, unkey_s):
    # A carrier held past the steady cut, then unkeyed for a moment and keyed again with a page: the page from its
    # key-up, whatever the gap (under the hang it is the same carrier, with tones on it; over it, the old reference)
    from tests.test_page import held_pages
    rekey = 4.0 + hold_s + unkey_s
    audio = np.concatenate([hiss(4.0), on_carrier(np.zeros(int(hold_s * RATE)), q), hiss(unkey_s),
                            on_carrier(page_content(), q), hiss(6.0)])
    segs, _lit, _sq = squelch_run(audio)
    page = held_pages(segs)[-1]
    assert page.kind == "page" and page.departments == PC
    assert rekey - 0.5 <= page.start <= rekey + 0.3


def test_a_page_keyed_over_the_held_carrier_12_db_stronger_is_recorded():
    from tests.test_page import held_pages
    audio = np.concatenate([hiss(4.0), on_carrier(np.zeros(int(40 * RATE)), 14.0), on_carrier(page_content(), 26.0),
                            hiss(6.0)])
    segs, _lit, _sq = squelch_run(audio)
    page = held_pages(segs)[-1]
    assert page.departments == PC and 43.5 <= page.start <= 44.3


def test_a_carrier_keyed_over_and_over_with_nothing_on_it_is_one_row_per_ten_minutes():
    # 40 s on, 15 s off, 12 times (11 min): one "carrier" row at the start and one once 10 min have passed; the rest
    # are said in the log, never rows
    events = []
    r = NfmReceiver("rtl_fm", "", None, S2, lambda c, s: None, events.append, **PAGING)
    clock = {"t": 0.0}
    r.clock = lambda: clock["t"]
    r.squelch = NoiseSquelch(clock=lambda: clock["t"], **PAGING)
    audio = np.concatenate([hiss(4.0)] + [np.concatenate([on_carrier(np.zeros(int(40 * RATE)), 26.0), hiss(15.0)])
                                          for _ in range(12)])
    segs = []
    for i in range(0, len(audio) - FRAME + 1, FRAME):
        clock["t"] += FRAME / RATE
        if (s := r.squelch.feed(audio[i:i + FRAME])) is not None:
            segs.append(s)
        r._watch_open()
    r._pl_pool.shutdown()
    assert [s.reason for s in segs] == ["carrier", "carrier"]
    assert segs[1].start - segs[0].start >= 600 - 55
    cut = [e for e in events if "cut at 30 s" in e]
    assert len(cut) == 12 and sum("kept as a recording" in e for e in cut) == 2
    assert sum("not kept (one such recording per 10 min)" in e for e in cut) == 10
    assert sum("the held carrier went after 0:40" in e for e in events) == 12


def test_a_carrier_row_is_never_transcribed_and_never_takes_a_tones_only_pages_departments(tmp_path):
    import time

    from sizeup.app import CARRIER_MODEL, App
    from sizeup.radio.fm import Segment
    from sizeup.radio.page import page_from_dict
    from tests.appcfg import cfg
    from tests.test_page import tone
    app = App(cfg(tmp_path))
    app._kind = {"South 2": "paging"}
    sent, stt = [], []
    app.events = lambda kind, data, clip=None: sent.append((kind, data))
    app._stt = lambda item, *a, **k: stt.append(item.id)
    now = time.time()
    ours = np.concatenate([tone(349.1, 1.0), tone(311.1, 3.0)]).astype(np.float32)     # tones, no message
    app._segment(S2, Segment(now, now + len(ours) / RATE, ours, 25.0))
    tones_only = app.pages[0]
    assert tones_only.status == "no_voice" and app._last_tones_only is tones_only
    dead = (0.01 * rng.standard_normal(30 * RATE)).astype(np.float32)
    seg = Segment(now + 6, now + 36, dead, 26.0)
    seg.reason = "carrier"
    app._segment(S2, seg)
    carrier_page = app.pages[0]
    assert carrier_page.carrier and carrier_page.kind == "voice" and carrier_page.departments == []
    assert carrier_page.status == "no_speech" and carrier_page.model == CARRIER_MODEL and carrier_page.raw == ""
    assert stt == []                                    # never to speech-to-text, here or (below) on the hub
    [doc] = [d for k, d in sent if k == "page" and d["id"] == carrier_page.id]
    assert doc["carrier"] is True and doc["stt"] == "" and doc["status"] == "no_speech"
    assert app._last_tones_only is tones_only           # still there for a real voice half
    # a re-transcribe that put words on it: still nobody's page and no incident
    carrier_page.raw = "Engine 61, 1 Main Street, Pearl Street and Gilbert Place, structure fire"
    carrier_page.status = "done"
    app._transcribed(carrier_page)
    assert app.store.active() is None and app.cad.store.incidents() == [] and app._last_tones_only is tones_only
    # on the hub, from the station's doc (whatever it asked for): not transcribed there either
    hub_page = page_from_dict(dict(doc, status="remote", stt="aws"))
    assert hub_page.carrier and app._page_heard(hub_page) is False and hub_page.status == "no_speech"
