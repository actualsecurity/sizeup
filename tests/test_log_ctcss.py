"""Log only (measure before a PL gate): the CTCSS estimate on every paging "recording end" line and on every steady-hold
line ("PL 156.7" / "PL none" / "PL ?"), with no change to recordings, rows, live audio or squelch decisions."""

import time

import numpy as np
import pytest

from sizeup.radio.fm import FRAME, HOLD_PL_FRAMES, RATE, Channel, NfmReceiver, NoiseSquelch, pl_tag, safe_pl_tag
from sizeup.radio.page import recording_note
from tests.test_page import PAGING, carrier, hiss, held_pages, keyed, run_squelch, south2_page, voice_like

S2 = Channel(470.2, "South 2")


def _page(ctcss):
    t = np.arange(len(south2_page())) / RATE
    body = south2_page()
    if ctcss is None:                     # the same page keyed without a PL: undo the keyed() tone
        body = body - 0.1 * np.sin(2 * np.pi * 156.7 * t)
    return np.concatenate([hiss(4.0), body, hiss(6.0)])


def test_pl_tag_tokens():
    assert pl_tag(("tone", 156.7)) == "PL 156.7" and pl_tag(("tone", 100.0)) == "PL 100"
    assert pl_tag(("none", None)) == "PL none" and pl_tag(("unsure", 88.5)) == "PL ?" and pl_tag(("unsure", None)) == "PL ?"
    assert safe_pl_tag(None) == "PL ?"


@pytest.mark.parametrize("pl, want", [(156.7, "PL 156.7"), (None, "PL none")])
def test_recording_end_line_has_the_pl(pl, want):
    (page,) = held_pages(run_squelch(_page(pl), **PAGING))
    note = recording_note(page, safe_pl_tag(page.audio))
    assert note.endswith(" · " + want), note
    assert recording_note(page) == note.rsplit(" · ", 1)[0]          # without it: the line as before


def _hold_lines(audio):
    events = []
    r = NfmReceiver("rtl_fm", "", None, S2, lambda c, s: None, events.append, **PAGING)
    clock = {"t": 0.0}
    r.clock = lambda: clock["t"]
    r.squelch = NoiseSquelch(clock=lambda: clock["t"], **PAGING)
    segs = []
    for i in range(0, len(audio) - FRAME + 1, FRAME):
        clock["t"] += FRAME / RATE
        if (s := r.squelch.feed(audio[i:i + FRAME])) is not None:
            segs.append(s)
        r._watch_open()
    r._pl_pool.shutdown()
    return events, segs, r


@pytest.mark.parametrize("pl, want", [(156.7, "PL 156.7"), (None, "PL none")])
def test_both_hold_lines_have_the_pl_of_the_carrier(pl, want):
    n = int(35 * RATE)
    dead = carrier(n, 26.0)
    if pl:
        dead = dead + 0.1 * np.sin(2 * np.pi * pl * np.arange(n) / RATE)
    events, segs, r = _hold_lines(np.concatenate([hiss(4.0), dead, hiss(4.0)]))
    [cut] = [e for e in events if "cut at 30 s" in e]
    [gone] = [e for e in events if "the held carrier went after" in e]
    assert f"; {want}; watching it for tones or speech" in cut, cut
    assert gone.endswith(f"; {want}"), gone
    assert [s.reason for s in segs] == ["carrier"]


def test_segments_are_the_same_with_and_without_the_hold_watch():
    audio = np.concatenate([hiss(4.0), keyed(voice_like(3.0)), hiss(2.0), carrier(int(35 * RATE), 26.0), hiss(4.0)])
    a = run_squelch(audio, **PAGING)
    events, b, _r = _hold_lines(audio)
    assert [(s.reason, round(s.end - s.start, 3)) for s in a] == [(s.reason, round(s.end - s.start, 3)) for s in b]
    for x, y in zip(a, b):
        assert np.array_equal(x.audio, y.audio) and x.quieting_db == y.quieting_db
    # (the same audio through the squelch alone and through the receiver's watch: identical segments; vs main, see the PR)


def test_hold_audio_is_a_bounded_copy_and_costs_little():
    audio = np.concatenate([hiss(4.0), carrier(int(35 * RATE), 26.0), hiss(4.0)])
    sq = NoiseSquelch(clock=lambda: 0.0, **PAGING)
    for i in range(0, len(audio) - FRAME + 1, FRAME):
        sq.feed(audio[i:i + FRAME])
        if sq.steady is not None:
            break
    held = sq.steady_audio
    assert held is not None and len(held) == HOLD_PL_FRAMES * FRAME == 4 * RATE and held.nbytes <= 4 * RATE * 8
    assert not np.shares_memory(held, audio)
    t0 = time.process_time()
    for _ in range(5):
        safe_pl_tag(held)
    assert (time.process_time() - t0) / 5 < 0.25          # one estimate per hold (a 30 s hold at most): far under a frame budget


def test_a_page_goes_to_the_hub_before_its_pl_is_estimated(tmp_path):
    from sizeup import app as appmod
    from sizeup.app import App
    from tests.appcfg import cfg
    app = App(cfg(tmp_path))
    app._kind = {"South 2": "paging"}
    order = []
    app.events = lambda kind, data, clip=None: order.append(kind)
    real = appmod.safe_pl_tag
    appmod.safe_pl_tag = lambda a: (order.append("pl"), real(a))[1]
    try:
        (page,) = held_pages(run_squelch(_page(156.7), **PAGING))
        app._page_done(page)
        app._keyup_pool.shutdown()                        # the PL job has run
    finally:
        appmod.safe_pl_tag = real
    assert "page" in order and "pl" in order and order.index("page") < order.index("pl")


def test_a_failed_hold_line_is_said_not_lost():
    events = []
    r = NfmReceiver("rtl_fm", "", None, S2, lambda c, s: None, events.append, **PAGING)
    r._pl_job(lambda: 1 / 0)
    r._pl_pool.shutdown()
    assert any("hold log line failed: Error: ZeroDivisionError" in e for e in events)
