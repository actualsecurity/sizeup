"""A receiver that logged "down" says once when its audio is back: "<label> running again after M:SS (n restarts)".
Never on a normal start, never at a scheduled retune. A fake rtl_fm, as tests/test_reader_survives.py."""

from __future__ import annotations

import stat
from types import SimpleNamespace

import numpy as np
import pytest

from sizeup.radio import am, fm
from sizeup.radio.am import AmReceiver
from sizeup.radio.fm import Channel, NfmReceiver
from tests.test_reader_survives import fm_pcm, wait
from tests.test_page import hiss


def script(tmp_path, quiet_starts: int) -> tuple[str, "object"]:
    """An rtl_fm that sends nothing (stalls) on its first quiet_starts starts, then streams audio; one line per start."""
    raw = tmp_path / "audio.raw"
    raw.write_bytes(fm_pcm(hiss(1.0)))
    log = tmp_path / "starts"
    exe = tmp_path / "rtl_fm"
    exe.write_text(f'#!/bin/sh\necho x >> "{log}"\nn=$(wc -l < "{log}")\n'
                   f'if [ "$n" -le {quiet_starts} ]; then exec sleep 60; fi\ncat "{raw}"\nexec sleep 60\n')
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return str(exe), log


def starts(log) -> int:
    return len(log.read_text().split()) if log.exists() else 0


def lines(events) -> list[str]:
    return [e for e in events if "running again" in e]


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(fm, "STALL_S", 1.5)
    monkeypatch.setattr(am, "STALL_S", 1.5, raising=False)


def run(r, until):
    r.start()
    try:
        assert wait(until, 60)
    finally:
        r.stop()
        r.drain(10)


def test_two_stalls_then_audio_says_running_again_once_with_the_restarts(tmp_path, quick):
    exe, log = script(tmp_path, 2)
    events = []
    r = NfmReceiver(exe, "", None, Channel(453.0375, "FG1"), lambda ch, seg: None, events.append)
    run(r, lambda: r.state == "ok" and r._down_since is None and starts(log) >= 3)
    assert sum("rtl_fm stalled" in e and " down: " in e for e in events) == 2
    [line] = lines(events)
    assert line.startswith("FG1 running again after 0:") and line.endswith("(2 restarts)")


def test_a_normal_start_says_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(fm, "STALL_S", 120.0)     # (the fake goes quiet after its audio: no stall here)
    exe, log = script(tmp_path, 0)
    events = []
    r = NfmReceiver(exe, "", None, Channel(453.0375, "FG1"), lambda ch, seg: None, events.append)
    r.start()
    try:
        assert wait(lambda: starts(log) >= 1 and r.state == "ok")
        wait(lambda: False, 3)
    finally:
        r.stop()
        r.drain(10)
    assert lines(events) == [] and r.restarts == 0


def test_an_airband_receiver_says_it_too_after_a_down(tmp_path, quick):
    exe, log = script(tmp_path, 1)
    events = []
    r = AmReceiver(exe, "", None, Channel(118.575, "HPN Tower"), lambda ch, seg: None, events.append)
    run(r, lambda: lines(events))
    assert len(lines(events)) == 1 and lines(events)[0].endswith("(1 restarts)")


def test_a_scheduled_retune_says_nothing(tmp_path, quick, monkeypatch):
    exe, log = script(tmp_path, 0)
    events = []
    r = AmReceiver(exe, "", None, Channel(118.575, "HPN Tower"), lambda ch, seg: None, events.append)
    r.schedule = SimpleNamespace(mhz_at=lambda t: 118.575)                      # (retune_due is the test's: a retune after the first audio)
    monkeypatch.setattr(am, "RETUNE_CHECK_S", 0.0)
    asked = []
    monkeypatch.setattr(r, "retune_due", lambda: asked.append(1) or ((118.575,) if len(asked) == 1 else None))
    run(r, lambda: starts(log) >= 2 and r.state == "ok")
    assert starts(log) >= 2 and lines(events) == [] and r.restarts == 0
