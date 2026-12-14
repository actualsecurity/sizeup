"""Live vs clip through the station as production wires it (#1058's silent A/B): make_app on a station config (its
StationLink, the real LiveLane and LiveWant), the App's own receiver (its TapSquelch from tap.attach, its
SegmentWorkers from _wire_receiver), frames delivered as the reader loop delivers them, the clip kept by App._segment,
the A/B line written to stdout (as journald gets it) and taken by the station's log shipper."""

from __future__ import annotations

import re
import time

import numpy as np
import pytest

from sizeup.cloud import livelane
from sizeup.radio import liveab
from sizeup.radio.fm import FRAME, RATE
from tests.test_live_ab import tx


@pytest.fixture
def station(tmp_path, monkeypatch):
    """A station linked to a FakeHub with live_audio, a listener on every channel; (app, hub)."""
    from sizeup.app import make_app
    from tests.test_cloud import free_port, station_cfg
    from tests.test_link_robustness import FakeHub
    app = make_app(station_cfg(tmp_path, f"http://127.0.0.1:{free_port()}"))
    fake = FakeHub()
    fake.answers[livelane.PATH] = {"ok": True}
    app.link._client = fake.client
    app.link.live_lane._client = fake.client
    app.link.log = lambda m: None
    app.link.hub_caps = frozenset({"live_audio"})
    app.link.live_want.update({"rev": 1, "lease_s": 600, "channels": ["fm:FG1", "fm:South 2"]})
    yield app, fake
    app.link.stop()
    for w in list(app._seg_workers.values()):
        w.close()


def _air(app, label: str, x: np.ndarray) -> None:
    """x through the App's receiver for label, frame by frame, as NfmReceiver._read delivers them."""
    r = app._receiver(label)
    r.segments = r.workers                          # (start() does this; no rtl_fm here)
    for i in range(0, len(x) - FRAME + 1, FRAME):
        r._deliver(r.squelch.feed(x[i:i + FRAME].astype(np.float64)))
    assert r.workers.drain(30.0)


def _wait(cond, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def _lines(out: str, prefix: str = "live A/B ") -> list[str]:
    return [ln.split(" ", 1)[1] for ln in out.splitlines() if ln.split(" ", 1)[-1].startswith(prefix)]


def _compared_line(capfd, timeout: float = 10.0) -> str:
    """The one comparison line (#1154 flake): the counter goes up just before the line is written, so wait for the
    line itself; other A/B lines (an hour summary, a "not compared" line) are not it, and there must be exactly one."""
    out, end = "", time.monotonic() + timeout
    while True:
        out += capfd.readouterr().out
        found = [ln for ln in _lines(out) if re.search(r" s lag [+-]", ln)]
        if found or time.monotonic() > end:
            break
        time.sleep(0.05)
    assert len(found) == 1, _lines(out)
    return found[0]


def test_a_listened_fm_stream_that_ends_in_a_clip_is_compared_once_and_shipped(station, capfd, tmp_path):
    app, _fake = station
    ab = app.live_audio.ab
    assert isinstance(ab, liveab.LiveAB)
    _air(app, "FG1", tx(4.0))
    assert _wait(lambda: ab.stats()["compared"] >= 1), ab.stats()
    st = ab.stats()
    assert st["sampled"] == 1 and st["compared"] == 1 and st["errors"] == 0, st
    line = _compared_line(capfd)
    assert line.startswith("live A/B FG1 FG1-") and " fm " in line
    assert app.link.live_stats()["ab"]["compared"] == 1
    # ... and the station's log shipper sends it as it is
    from types import SimpleNamespace

    from sizeup.cloud.logship import LogShipper
    ship = LogShipper(SimpleNamespace(station_id="t", cloud_outbox=""), client=lambda t: None, spool=tmp_path / "spool",
                      handoff=tmp_path / "handoff", markers=lambda: set())
    ship.take({"MESSAGE": f"23:03:29 {line}", "_SYSTEMD_UNIT": "sizeup-station.service", "PRIORITY": "6",
               "__REALTIME_TIMESTAMP": str(int(time.time() * 1e6))})
    assert [p[3] for p in ship.pending] == [f"23:03:29 {line}"]


def test_a_listened_page_that_ends_in_a_clip_is_compared_once(station, capfd):
    from tests.test_live_audio import hiss, keyed, tone, voice
    app, _fake = station
    ab = app.live_audio.ab
    page = np.concatenate([tone(349.1, 1.0), tone(311.1, 3.0), voice(6.0)])
    _air(app, "South 2", np.concatenate([hiss(3.0), keyed(page), hiss(40.0)]))
    assert _wait(lambda: ab.stats()["compared"] + ab.stats()["missing"] + ab.stats()["unaligned"]
                 + ab.stats()["no_clip"] + ab.stats()["errors"] >= 1, 30), (ab.stats(), app.link.live_lane.stats())
    st = ab.stats()
    assert st["sampled"] == 1 and st["compared"] == 1, st
    line = _compared_line(capfd)
    assert line.startswith("live A/B South 2 South2-") and " paging " in line
