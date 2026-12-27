"""A processing error never ends a radio reader thread (sizeup/radio/readerguard.py): only a real EOF or a stop does.

The bug: a transmission open on an FM channel, and a squelch save raising Close over every frame of it so far (a weak
~12 dB carrier, Close set to 16). The hang closed it, NoiseSquelch._segment's span to the last frame at the NEW Close
was empty, held[-1] raised IndexError inside feed(), and NfmReceiver._pump let it end the reader thread: the
transmission lost and the channel dead until the station restarted. All synthetic audio."""

from __future__ import annotations

import io
import resource
import stat
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from sizeup.cloud.health import MUTE_KINDS
from sizeup.radio import adsbd, aisd, claims, fm, p25, readerguard, recorder, trunkrecd
from sizeup.radio.am import AM_RATE, AmReceiver
from sizeup.radio.fm import FRAME, RATE, Channel, NfmReceiver
from tests.test_health import Rig, radio, station_status
from tests.test_page import carrier, hiss

rng = np.random.default_rng(7)


def fake_rtl(tmp_path, pcm: bytes) -> str:
    """An "rtl_fm" that writes this audio and then waits (no device opened): only a stop ends it."""
    raw = tmp_path / "audio.raw"
    raw.write_bytes(pcm)
    exe = tmp_path / "rtl_fm"
    exe.write_text(f'#!/bin/sh\ncat "{raw}"\nexec sleep 60\n')
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return str(exe)


def cpu_of(seconds: float) -> float:
    """The CPU seconds this process used while so long went by."""
    a = resource.getrusage(resource.RUSAGE_SELF)
    time.sleep(seconds)
    b = resource.getrusage(resource.RUSAGE_SELF)
    return (b.ru_utime - a.ru_utime) + (b.ru_stime - a.ru_stime)


def fm_pcm(audio) -> bytes:
    return (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()


def wait(cond, s=30.0):
    end = time.monotonic() + s
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return bool(cond())


def counted(r, fed, fail=None):
    """r.new_squelch's squelches with each frame fed counted, and fail(sq) -> True to raise in that frame's feed."""
    make = r.new_squelch

    def new():
        sq = make()
        feed = sq.feed

        def counted_feed(frame):
            fed.append(1)
            if fail is not None and fail(sq):
                raise RuntimeError("forced in feed")
            return feed(frame)
        sq.feed = counted_feed
        return sq
    r.new_squelch = new


@pytest.fixture
def no_stall(monkeypatch):
    monkeypatch.setattr(fm, "STALL_S", 120.0)       # (the fake rtl_fm goes quiet at the end: never a stall and restart)


# -- the bug: a squelch save mid-transmission -----------------------------------------------------------------------

def test_a_squelch_save_raising_close_over_an_open_weak_transmission_keeps_it_and_the_reader_lives(tmp_path, no_stall):
    # hiss, a weak carrier (~12 dB: opens at Open 10), then hiss; Open/Close saved as 18/16 once it is open. Then a
    # strong one (30 dB) the new levels open on: the same reader hears it.
    audio = np.concatenate([hiss(4.0), carrier(RATE * 3, 12.0), hiss(3.0), carrier(RATE * 2, 30.0), hiss(2.0)])
    got, events, fed, saved = [], [], [], []
    r = NfmReceiver(fake_rtl(tmp_path, fm_pcm(audio)), "", None, Channel(453.0375, "FG1"),
                    lambda ch, seg: got.append(seg), events.append)
    counted(r, fed)
    watch = r._watch_open

    def save_when_open():
        if r.squelch.open and not saved:
            saved.append(r.set_squelch(18.0, 16.0, None))    # Settings > Radios > Squelch, mid-transmission
        watch()
    r._watch_open = save_when_open
    r.start()
    try:
        assert wait(lambda: len(fed) == len(audio) // FRAME and len(got) == 2)
        assert r._thread.is_alive() and r.state == "ok"
    finally:
        r.stop()
        r.drain(10)
    assert saved == [True]
    weak, strong = got
    # closed by the hang under the new Close (its open level, 10, ends the span), what was heard up to it kept
    assert weak.reason == "quiet" and 0.3 < weak.end - weak.start < 1.0
    assert 10.0 < weak.quieting_db < 14.0 and 25.0 < strong.quieting_db
    assert r.errors.count == 0 and not any("Traceback" in e for e in events)


def test_the_span_ends_at_the_open_level_when_close_was_raised_over_it():
    sq = fm.NoiseSquelch(open_db=10.0, close_db=16.0)
    frames = [np.zeros(FRAME)] * 20
    seg = sq._segment(frames, [12.0] * 20, 0.0, up_db=10.0)
    assert seg is not None and len(seg.audio) == 20 * FRAME


# -- a processing error: the reader goes on -------------------------------------------------------------------------

def test_a_forced_error_in_feed_mid_transmission_is_logged_counted_and_the_next_transmission_records(tmp_path, no_stall):
    audio = np.concatenate([hiss(4.0), carrier(RATE * 2, 30.0), hiss(4.0), carrier(RATE * 2, 30.0), hiss(2.0)])
    got, events, fed, raised = [], [], [], []

    def once_open(sq):
        if sq.open and len(sq._frames) >= 10 and not raised:
            raised.append(1)
            return True
        return False
    r = NfmReceiver(fake_rtl(tmp_path, fm_pcm(audio)), "", None, Channel(453.0375, "FG1"),
                    lambda ch, seg: got.append(seg), events.append)
    counted(r, fed, once_open)
    r.start()
    try:
        assert wait(lambda: len(fed) == len(audio) // FRAME and len(got) == 3)
        assert r._thread.is_alive() and r.state == "ok"
        st = r.status()
    finally:
        r.stop()
        r.drain(10)
    first, rest, second = got
    assert first.reason == "error" and 0.4 < first.end - first.start < 0.7   # what was heard before it: kept
    assert rest.reason == "quiet" and 1.3 < rest.end - rest.start < 2.0     # its reference kept: the rest of it too
    assert second.reason == "quiet" and 1.8 < second.end - second.start < 2.8
    assert r.errors.count == 1 and st["errors"] == 1 and st["error"].startswith("Error: RuntimeError (")
    assert "forced in feed" not in st["error"]          # (#930) its type and where, never its text
    assert not st["faulted"] and "word" not in st
    (line,) = [e for e in events if "processing error" in e]
    assert "RuntimeError" in line and "Traceback" in line and "counted_feed" in line
    assert "RuntimeError: forced in feed" not in line     # (#930) frames and the type: never the error's text


def test_repeated_errors_fault_the_channel_without_spinning(tmp_path, no_stall):
    audio = np.concatenate([hiss(4.0), carrier(RATE * 2, 30.0), hiss(4.0)])
    got, events, fed = [], [], []
    r = NfmReceiver(fake_rtl(tmp_path, fm_pcm(audio)), "", None, Channel(453.0375, "FG1"),
                    lambda ch, seg: got.append(seg), events.append)
    counted(r, fed, lambda sq: True)                     # every frame raises
    r.start()
    try:
        assert wait(lambda: len(fed) >= len(audio) // FRAME)
        time.sleep(0.2)
        n0 = len(fed)
        # the audio all read: the reader waits on its pipe. The CPU is the whole process's, so another test's thread
        # may be busy in one second; a reader that spins is busy in every one of them
        assert any(cpu_of(1.0) < 0.5 for _ in range(8))
        assert len(fed) == n0 == len(audio) // FRAME     # each frame fed once: never retried, nothing spins
        assert r._thread.is_alive()
        st = r.status()
    finally:
        r.stop()
        r.drain(10)
    assert st["faulted"] and st["errors"] == len(audio) // FRAME and st["word"] == "errors"
    assert "processing errors: Error: RuntimeError (" in st["detail"] and "forced in feed" not in st["detail"]
    assert len(events) <= 3                              # the first with its traceback, the fault: never one a frame
    assert any("faulted" in e for e in events) and not got
    # Health: the channel's fault (critical), from the station's radios row
    h = Rig()
    h.at(0, status=station_status(radios=[radio("FG1", errors=st["errors"], error=st["error"], faulted=True)]))
    assert h.keys() == ["fault:FG1"]
    a = {a["key"]: a for a in h.h.alerts()}["fault:FG1"]
    assert a["severity"] == "critical" and "RuntimeError (" in a["text"] and "fault" in MUTE_KINDS
    h.at(5, status=station_status())
    assert h.keys() == []


def boom(msg):
    raise IndexError(msg)


def test_the_fault_clears_once_the_errors_stop():
    t = [0.0]
    lines = []
    e = readerguard.ReaderErrors("X reader", lines.append, clock=lambda: t[0])
    for k in range(readerguard.FAULT_N):
        try:
            boom("list index out of range")
        except IndexError as x:
            e.hit(x)
        t[0] += 1.0
    assert e.faulted and e.count == readerguard.FAULT_N
    assert len([x for x in lines if "Traceback" in x]) == 1 and lines[-1].startswith("X reader: faulted: 5 ")
    t[0] += readerguard.FAULT_WINDOW_S + 1
    assert not e.faulted and e.status()["errors"] == readerguard.FAULT_N
    t[0] += readerguard.LOG_EVERY_S
    try:
        boom("again")
    except IndexError as x:
        e.hit(x)
    assert lines[-1].endswith(f"({readerguard.FAULT_N} since the last line, {readerguard.FAULT_N + 1} in all)")


# -- the other readers ----------------------------------------------------------------------------------------------

def am_pcm(levels_s) -> bytes:
    """rtl_fm -M am's output (12 kHz int16 envelope): (seconds, level, talk) in turn."""
    out = []
    for s, lv, talk in levels_s:
        t = np.arange(int(AM_RATE * s)) / AM_RATE
        x = lv + 0.0005 * rng.standard_normal(len(t))
        if talk:
            x = x + 0.3 * lv * np.sin(2 * np.pi * 400 * t) * (np.sin(2 * np.pi * 3 * t) > 0)
        out.append(x)
    return (np.concatenate(out) * 32767).astype("<i2").tobytes()


def test_the_airband_reader_survives_a_forced_error_and_records_the_next_transmission(tmp_path, no_stall):
    pcm = am_pcm([(5, 0.01, False), (2.0, 0.05, True), (4, 0.01, False), (2.0, 0.05, True), (3, 0.01, False)])
    got, events, fed, raised = [], [], [], []

    def once_open(sq):
        if sq.open and not raised:
            raised.append(1)
            return True
        return False
    r = AmReceiver(fake_rtl(tmp_path, pcm), "", None, Channel(118.575, "HPN Tower"), lambda ch, seg: got.append(seg),
                   events.append)
    counted(r, fed, once_open)
    r.start()
    try:
        assert wait(lambda: raised and any(s.reason != "error" for s in got))
        assert r._thread.is_alive() and r.state == "ok"
    finally:
        r.stop()
        r.drain(10)
    assert raised and r.errors.count == 1 and r.status()["errors"] == 1
    assert [s.reason for s in got][-1] != "error" and 1.5 < got[-1].end - got[-1].start < 3.5
    assert any("Traceback" in e and "forced in feed" in e for e in events)


def test_trunk_recorders_output_drain_reads_on_past_a_line_that_raises(tmp_path):
    events, seen = [], []
    r = recorder.TrunkRecorder("trunk-recorder", str(tmp_path), events.append)

    def feed(line):
        if line == "bad":
            raise KeyError("bad")
        seen.append(line)
    r.cc.feed = feed
    r._drain(SimpleNamespace(stdout=io.BytesIO(b"one\nbad\ntwo\nthree\n")))   # returns at EOF only
    assert seen == ["one", "two", "three"] and list(r.last_lines) == ["one", "two", "three"]
    assert r.errors.count == 1 and r.status()["errors"] == 1 and any("Traceback" in e for e in events)


def test_the_trunk_recorder_service_log_reader_reads_on_past_a_line_that_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(claims, "helpers", claims.helpers)          # (UnitRecorder sets it: put back after)
    events, seen = [], []
    r = recorder.UnitRecorder("trunk-recorder", str(tmp_path), events.append, state_path=str(tmp_path / "s.json"),
                              status_path=str(tmp_path / "st.json"), poll_s=0.02)

    def on_line(line):
        if line == "bad":
            raise ValueError("bad")
        seen.append(line)
    r.on_line = on_line
    r.cc.feed = lambda line: (_ for _ in ()).throw(TypeError("cc")) if line == "worse" else None
    log = tmp_path / trunkrecd.LOG
    log.write_bytes(b"")
    f = open(log, "rb")
    t = threading.Thread(target=r._tail, args=(f,), daemon=True)
    t.start()
    try:
        with open(log, "ab") as w:
            w.write(b"one\nbad\nworse\ntwo\n")
        assert wait(lambda: seen == ["one", "two"], 10)
        assert t.is_alive() and r.errors.count == 1
    finally:
        r._tail_stop.set()
        t.join(5)
    assert any("TypeError" in e and "Traceback" in e for e in events)


def test_the_p25_ingest_thread_polls_on_after_an_error(tmp_path):
    events, polls = [], []
    ci = p25.CallIngest(tmp_path, {}, lambda c: None, poll_s=0.01, on_event=events.append)

    def poll():
        polls.append(1)
        if len(polls) == 1:
            raise OSError("scandir went away")
        return []
    ci.poll = poll
    ci._save_mark = lambda force=False: None
    ci._thread = threading.Thread(target=ci._run, daemon=True)
    ci._thread.start()
    try:
        assert wait(lambda: len(polls) >= 3, 10) and ci._thread.is_alive()
    finally:
        ci._stop.set()
        ci._thread.join(5)
    assert ci.errors.count == 1 and ci.status()["errors"] == 1 and any("scandir went away" in e for e in events)


def test_the_ais_reader_reads_on_past_a_line_that_raises():
    events, kept = [], []
    d = aisd.Decoder(log=events.append)

    def line(raw, t):
        if "bad" in raw:
            raise TypeError("bad")
        kept.append(raw.strip())
    d.keeper.line = line
    d._reader(SimpleNamespace(stdout=iter(["one\n", "bad\n", "two\n"])))
    assert kept == ["one", "two"] and d.line_errors == 1 and any("Traceback" in e for e in events)


def test_the_readsb_drain_reads_on_past_a_line_that_raises():
    logged, events = [], []

    def log(m):
        if "bad" in m and not events:
            events.append(m)
            raise RuntimeError("log")
        logged.append(m)
    d = adsbd.Decoder(log=log)
    d._drain(io.BytesIO(b"one\nbad\ntwo\n"))
    assert list(d.lines) == ["one", "bad", "two"] and d.line_errors == 1
    assert logged[:1] == ["readsb: one"] and "readsb: two" in logged


# -- review: what a squelch made again keeps (its reference), and what an error inside a close keeps ----------------

def pumped(r, audio, fail):
    """r's own _pump on this audio through a pipe (tests/test_segment_workers.py), its squelch failing as fail(sq)
    says; the receiver fed by hand (no rtl_fm, no workers: on_segment at once)."""
    from tests.test_segment_workers import pump
    fed = []
    counted(r, fed, fail)
    r.squelch = r.new_squelch()
    t = pump(r, audio)
    t.join(60)
    assert not t.is_alive()
    return fed


def once(pred):
    hit = []

    def fail(sq):
        if not hit and pred(sq):
            hit.append(1)
            return True
        return False
    return fail, hit


def test_an_error_mid_transmission_keeps_the_reference_and_the_rest_of_it_and_the_next_are_recorded():
    from tests.test_page import keyed, voice_like
    audio = np.concatenate([hiss(4.0), keyed(voice_like(8.0)), hiss(3.0), keyed(voice_like(2.0)), hiss(2.0)])
    got, events = [], []
    r = NfmReceiver("rtl_fm", "", None, Channel(453.0375, "FG1"), lambda ch, seg: got.append(seg), events.append)
    fail, hit = once(lambda sq: sq.open and len(sq._frames) == 60)          # 3 s into the 8 s transmission
    pumped(r, audio, fail)
    assert hit and r.errors.count == 1
    assert [s.reason for s in got] == ["error", "quiet", "quiet"]
    first, rest, nxt = got
    assert 2.8 < first.end - first.start < 3.2 and 4.5 < rest.end - rest.start < 5.6   # the 8 s: all of it kept
    assert 1.7 < nxt.end - nxt.start < 2.6


def test_an_error_during_a_held_carrier_keeps_its_watch_and_a_page_on_it_is_recorded():
    from tests.test_page import PAGING
    from tests.test_paging_steady_hold import on_carrier, page_content
    audio = np.concatenate([hiss(4.0), on_carrier(np.zeros(int(40.0 * RATE)), 26.0), on_carrier(page_content(), 26.0),
                            hiss(6.0)])
    got = []
    r = NfmReceiver("rtl_fm", "", None, Channel(470.2, "South 2"), lambda ch, seg: got.append(seg), **PAGING)
    fail, hit = once(lambda sq: not sq.open and getattr(sq, "_carrier", None) is not None and sq._n > 40 * 20)
    pumped(r, audio, fail)
    assert hit and r.errors.count == 1 and r.squelch.carrier_opens == 1          # opened by the page on the carrier
    page = got[-1]
    assert 9.0 < page.end - page.start < 12.0                                    # tones + voice, from its start


def test_an_error_inside_the_close_keeps_the_transmission_untrimmed():
    audio = np.concatenate([hiss(4.0), carrier(RATE * 3, 30.0), hiss(3.0)])
    got = []
    r = NfmReceiver("rtl_fm", "", None, Channel(453.0375, "FG1"), lambda ch, seg: got.append(seg))
    make = r.new_squelch

    def broken():
        sq = make()
        sq._segment = lambda *a, **k: [][-1]                                     # IndexError, as the bug's
        return sq
    r.new_squelch = broken
    pumped(r, audio, None)
    assert r.errors.count == 1 and "IndexError" in r.errors.last
    (seg,) = got
    assert seg.reason == "error" and 3.0 < seg.end - seg.start < 3.6            # the carrier and the hang, untrimmed


def pump_bytes(r, data: bytes):
    """r._pump on these bytes as the channelizer writes them (float32, channels in turn), then its flush."""
    import os
    from tests.test_segment_workers import _Pipe
    rd, wr = os.pipe()
    view = memoryview(data)

    def write():
        try:
            n = 0
            while n < len(view):
                n += os.write(wr, view[n:n + 65536])
        finally:
            os.close(wr)

    def read():
        try:
            r._pump(_Pipe(rd))
            r._flush("rtl_fm ended")
        finally:
            os.close(rd)
    threading.Thread(target=write, daemon=True).start()
    t = threading.Thread(target=read, daemon=True)
    t.start()
    return t


def test_an_error_on_one_airband_frequency_never_cuts_another():
    from sizeup.radio.am import CarrierSquelch
    from tests.test_airband_multichannel import APP, APP3, approach, local
    from tests.test_atc import envelope
    erng = np.random.default_rng(11)
    clock = [local(2026, 7, 1, 12)]
    got = []
    r, events = approach(clock)
    r.on_segment = lambda ch, seg: got.append((ch.label, seg))
    assert len(r.active) == 2
    a = envelope([(3.0, 0.01, False), (4.0, 0.05, True), (2.0, 0.01, False)], erng)
    b = envelope([(3.0, 0.01, False), (4.0, 0.05, True), (2.0, 0.01, False)], erng)
    pcm = np.stack([np.concatenate(a), np.concatenate(b)])
    blocks = [pcm[:, i:i + FRAME] for i in range(0, pcm.shape[1] - FRAME + 1, FRAME)]
    raw = np.frombuffer(b"".join(x.astype("<f4").tobytes() for x in blocks), dtype="<f4")
    make, hit = r._make_subs, []

    def subs(first):
        out = make(first)
        sq = out[1].squelch
        feed = sq.feed

        def failing(frame):
            if not hit and sq.open and sq._n > 80:                             # 1 s into 124.65's transmission
                hit.append(1)
                raise RuntimeError("forced on 124.65")
            return feed(frame)
        sq.feed = failing
        return out
    r._make_subs = subs
    r.squelch = CarrierSquelch(3.5)
    t = pump_bytes(r, raw.tobytes())
    t.join(60)
    assert hit and r.errors.count == 1
    other = [s for lab, s in got if lab == APP]
    mine = [s for lab, s in got if lab == APP3]
    assert len(other) == 1 and other[0].reason != "error" and 3.8 < other[0].end - other[0].start < 5.0
    assert [s.reason for s in mine][0] == "error" and len(mine) == 2


def test_a_tap_error_after_feed_returned_a_transmission_never_loses_it():
    from sizeup.radio.tap import LiveTap, TapSquelch
    logs = []
    tap = LiveTap(lambda label: "traffic", log=logs.append)
    tap.audio = SimpleNamespace(frame=lambda *a: (_ for _ in ()).throw(RuntimeError("live audio")))
    sq = TapSquelch(fm.NoiseSquelch(), tap, Channel(453.0375, "FG1"))
    audio = np.concatenate([hiss(4.0), carrier(RATE * 2, 30.0), hiss(2.0)])
    segs = [s for i in range(0, len(audio) - FRAME + 1, FRAME) if (s := sq.feed(audio[i:i + FRAME])) is not None]
    assert len(segs) == 1 and 1.8 < segs[0].end - segs[0].start < 2.8
    assert logs[0] == "live tap error (1): Error: RuntimeError"     # (#930) its type, never its text


def test_errors_keep_the_reference_until_the_reader_is_faulted_then_it_starts_over():
    r = NfmReceiver("rtl_fm", "", None, Channel(453.0375, "FG1"), lambda ch, seg: None)
    r.squelch.hiss, r.squelch._n = 0.5, 5000
    for k in range(readerguard.FAULT_N - 1):                     # errors back to back, short of a fault: all kept
        r._processing_failed(RuntimeError(f"error {k}"))
        assert r.squelch.hiss == 0.5 and r.squelch._n == 5000 and not r.errors.faulted
    r._processing_failed(RuntimeError("faulted"))                 # faulted: made from scratch (Health's alert too)
    assert r.errors.faulted and r.squelch.hiss == 0.0 and r.squelch._n == 0


def at_frames(*ks):
    """fail(sq) raising at these frame numbers of the audio (fail is asked once a frame)."""
    n = [-1]

    def fail(sq):
        n[0] += 1
        return n[0] in ks
    return fail


def test_a_page_with_errors_2_s_apart_is_kept_whole():
    from tests.test_page import PAGING, south2_page
    page = south2_page()
    audio = np.concatenate([hiss(4.0), page, hiss(6.0)])
    got = []
    r = NfmReceiver("rtl_fm", "", None, Channel(470.2, "South 2"), lambda ch, seg: got.append(seg), **PAGING)
    pumped(r, audio, at_frames(6 * 20, 8 * 20))                  # 2 s and 4 s into the page
    assert r.errors.count == 2 and not r.errors.faulted
    assert [s.reason for s in got][:2] == ["error", "error"]
    assert sum(s.end - s.start for s in got) >= len(page) / RATE - 0.5    # (fed faster than real time: lengths only)


def test_errors_at_36_and_38_s_on_a_held_carrier_never_lose_the_page_at_44_s():
    from tests.test_page import PAGING
    from tests.test_paging_steady_hold import on_carrier, page_content
    content = page_content()
    audio = np.concatenate([hiss(4.0), on_carrier(np.zeros(int(40.0 * RATE)), 26.0), on_carrier(content, 26.0),
                            hiss(6.0)])
    got = []
    r = NfmReceiver("rtl_fm", "", None, Channel(470.2, "South 2"), lambda ch, seg: got.append(seg), **PAGING)
    pumped(r, audio, at_frames(36 * 20, 38 * 20))
    assert r.errors.count == 2 and r.squelch.carrier_opens == 1
    pages = [s for s in got if s.reason not in ("carrier", "error")]
    assert any(abs((s.end - s.start) - len(content) / RATE) < 1.0 for s in pages)   # the page, tones and voice


def test_a_close_that_fails_again_on_the_flush_still_keeps_what_was_heard():
    audio = np.concatenate([hiss(4.0), carrier(RATE * 3, 30.0), hiss(3.0)])
    got, events = [], []
    r = NfmReceiver("rtl_fm", "", None, Channel(453.0375, "FG1"), lambda ch, seg: got.append(seg), events.append)
    make = r.new_squelch

    def broken():
        sq = make()
        sq._segment = lambda *a, **k: [][-1]
        return sq
    r.new_squelch = broken
    pumped(r, audio, at_frames(4 * 20 + 30))                     # a forced error 1.5 s in: its flush's close raises
    # what the failed flush closed (1.5 s), then the rest of the carrier, whose own close fails the same way: both kept
    assert [s.reason for s in got] == ["error", "error"] and 1.4 < got[0].end - got[0].start < 1.7
    assert 3.2 < sum(s.end - s.start for s in got) < 3.7
    assert any("closing the open transmission failed" in e and "kept as heard" in e for e in events)
