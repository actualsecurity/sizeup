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
        assert wait(lambda: len(fed) == len(audio) // FRAME and len(got) == 2)
        assert r._thread.is_alive() and r.state == "ok"
        st = r.status()
    finally:
        r.stop()
        r.drain(10)
    first, second = got
    assert first.reason == "error" and 0.4 < first.end - first.start < 0.7   # what was heard before it: kept
    assert second.reason == "quiet" and 1.8 < second.end - second.start < 2.8
    assert r.errors.count == 1 and st["errors"] == 1 and "RuntimeError: forced in feed" in st["error"]
    assert not st["faulted"] and "word" not in st
    (line,) = [e for e in events if "processing error" in e]
    assert "RuntimeError: forced in feed" in line and "Traceback" in line and "counted_feed" in line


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
        cpu0 = resource.getrusage(resource.RUSAGE_SELF)
        n0 = len(fed)
        time.sleep(1.0)                                  # the audio all read: the reader waits on its pipe
        cpu1 = resource.getrusage(resource.RUSAGE_SELF)
        assert len(fed) == n0 == len(audio) // FRAME     # each frame fed once: never retried, nothing spins
        assert (cpu1.ru_utime - cpu0.ru_utime) + (cpu1.ru_stime - cpu0.ru_stime) < 0.5
        assert r._thread.is_alive()
        st = r.status()
    finally:
        r.stop()
        r.drain(10)
    assert st["faulted"] and st["errors"] == len(audio) // FRAME and st["word"] == "errors"
    assert "processing errors: RuntimeError: forced in feed" in st["detail"]
    assert len(events) <= 3                              # the first with its traceback, the fault: never one a frame
    assert any("faulted" in e for e in events) and not got
    # Health: the channel's fault (critical), from the station's radios row
    h = Rig()
    h.at(0, status=station_status(radios=[radio("FG1", errors=st["errors"], error=st["error"], faulted=True)]))
    assert h.keys() == ["fault:FG1"]
    a = {a["key"]: a for a in h.h.alerts()}["fault:FG1"]
    assert a["severity"] == "critical" and "RuntimeError: forced in feed" in a["text"] and "fault" in MUTE_KINDS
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
    assert any("TypeError: cc" in e and "Traceback" in e for e in events)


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
