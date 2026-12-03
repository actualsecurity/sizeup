"""#986: the clips' lag from their air start on the hub (sizeup/perf.py ClipLag): reaching the hub, playable, the first
browser fetch; p50 / p90 by source kind, bounded, a "lag 1h:" line next to the hourly perf line. Synthetic clips only."""

import json
import math
import re
import time
import urllib.request

import pytest

from sizeup import perf as perf_mod
from sizeup.perf import (HOUR_TICKS, LAG_CID_MAX, LAG_CLIPS, LAG_KEEP, LAG_LATE_S, LAG_LIVE_S, ClipLag, Perf, air_start, lag_kind,
                         quantile)
from sizeup.radio.page import Page
from tests.test_audio_store import tone
from tests.test_cloud import HubRun, call, hub_cfg

T0 = 1_790_000_000.0
LAG_LINE = re.compile(r"lag (?:\d+m|\d+h): (?:[a-z0-9-]+\[n=\d+ dur=\S+ air_hub=\S+ end_hub=\S+ audio=\S+ play=\S+ played=\d+"
                      r"(?: late=\d+)?\] ?)+")


# -- the maths -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("vals, q, want", [
    (list(range(1, 11)), 0.5, 5), (list(range(1, 11)), 0.9, 9), (list(range(10, 0, -1)), 0.9, 9),
    ([7.0], 0.5, 7.0), ([7.0], 0.9, 7.0), ([1, 2], 0.5, 1), ([1, 2], 0.9, 2),
    (list(range(1, 21)), 0.9, 18), (list(range(1, 101)), 0.5, 50), (list(range(1, 101)), 0.9, 90),
    ([3, 1, 2], 0.5, 2), ([5, 5, 5, 100], 0.9, 100)])
def test_nearest_rank_percentiles(vals, q, want):
    assert quantile(vals, q) == want


def test_each_stage_is_measured_from_the_clips_air_start():
    lag = ClipLag(clock=lambda: T0)
    for i in range(10):                                             # 10 county turns: on the hub i+5 s after air start
        start = T0 - 100 + i
        lag.event(f"tg-{i}", "county", start, end=start + 3, audio=True, now=start + 5 + i)
        lag.fetched(f"tg-{i}", now=start + 10 + i)
    st = lag.stats(now=T0)["county"]
    assert st["air_hub"] == {"n": 10, "late": 0, "p50": 9.0, "p90": 13.0}
    assert st["audio"] == st["air_hub"] and st["play"] == {"n": 10, "late": 0, "p50": 14.0, "p90": 18.0}
    assert st["end_hub"] == {"n": 10, "late": 0, "p50": 6.0, "p90": 10.0}          # (air_hub - length)
    assert st["dur"] == {"n": 10, "late": 0, "p50": 3.0, "p90": 3.0}


def test_a_backlog_is_late_and_never_in_the_percentiles():
    lag = ClipLag()
    lag.event("a", "fm", T0, audio=True, now=T0 + 2)
    lag.event("b", "fm", T0, audio=True, now=T0 + LAG_LATE_S + 1)       # an outbox backlog after an outage
    st = lag.stats(now=T0 + LAG_LATE_S + 2)["fm"]["air_hub"]
    assert st == {"n": 1, "late": 1, "p50": 2.0, "p90": 2.0}
    lag2 = ClipLag()
    lag2.event("c", "fm", T0, now=T0 + LAG_LATE_S + 1)
    assert lag2.stats(now=T0 + LAG_LATE_S + 2)["fm"]["air_hub"] == {"n": 0, "late": 1, "p50": None, "p90": None}


def test_the_window_rolls():
    lag = ClipLag()
    lag.event("old", "airband", T0, audio=True, now=T0 + 1)
    lag.event("new", "airband", T0 + 3000, audio=True, now=T0 + 3003)
    assert lag.stats(now=T0 + 3500)["airband"]["air_hub"]["n"] == 2
    assert lag.stats(now=T0 + 3602)["airband"]["air_hub"] == {"n": 1, "late": 0, "p50": 3.0, "p90": 3.0}
    assert lag.stats(now=T0 + 9999) == {}


# -- once per clip, the first fetch only -----------------------------------------------------------------------------------

def test_a_clip_counts_once_and_only_its_first_fetch_while_live():
    lag = ClipLag()
    lag.event("x", "paging", T0, end=T0 + 30, audio=False, now=T0 + 31)    # its event, its audio later (page_text first)
    lag.fetched("x", now=T0 + 32)                                       # not playable yet: nothing, and not "used up"
    lag.event("x", "paging", T0, end=T0 + 30, audio=True, now=T0 + 34)     # sent again, with its audio
    lag.event("x", "paging", T0, end=T0 + 30, audio=True, now=T0 + 90)     # and again (a resend): never twice
    for t in (36, 37, 50, 60):                                          # the player, then replays
        lag.fetched("x", now=T0 + t)
    lag.fetched("unknown", now=T0 + 40)                                 # a clip it never saw (another leader's, older)
    st = lag.stats(now=T0 + 100)["paging"]
    assert {k: (v["n"], v["p50"]) for k, v in st.items()} == {"dur": (1, 30.0), "end_hub": (1, 1.0), "air_hub": (1, 31.0), "audio": (1, 34.0),
                                                             "play": (1, 36.0)}
    late = ClipLag()                                                    # first fetched long after it was playable: a replay
    late.event("y", "fm", T0, audio=True, now=T0 + 1)
    late.fetched("y", now=T0 + 1 + LAG_LIVE_S + 1)
    late.fetched("y", now=T0 + 1 + LAG_LIVE_S + 2)
    assert "play" not in late.stats(now=T0 + 200)["fm"]


# -- bounded --------------------------------------------------------------------------------------------------------------

def test_memory_is_bounded_however_many_clips():
    lag = ClipLag()
    for i in range(3 * LAG_CLIPS):
        cid = f"FG1-{1790000000000 + i}"
        lag.event(cid, ("county", "fm", "mrrs")[i % 3], T0 + i, end=T0 + i + 1, audio=True, now=T0 + i + 2)
        lag.fetched(cid, now=T0 + i + 3)
    lag.event("junk", "not-a-kind", T0, now=T0)                         # an unknown kind: never a new series
    lag.event("nostart", "fm", None, now=T0)
    assert len(lag._clips) == LAG_CLIPS
    assert len(lag._s) == 3 * 5 and all(len(q) == LAG_KEEP for q in lag._s.values())
    st = lag.stats(window=10 ** 9, now=T0 + 3 * LAG_CLIPS)
    assert set(st) == {"county", "fm", "mrrs"} and st["fm"]["air_hub"]["n"] == LAG_KEEP and st["fm"]["play"]["p90"] == 3.0


# -- what a clip is, by kind only -------------------------------------------------------------------------------------------

def test_source_kinds_and_air_starts():
    assert lag_kind(True) == "paging"
    assert lag_kind(False, "", 307) == "county"
    assert lag_kind(False, "mrrs", 9212, context=True) == "mrrs"
    assert lag_kind(False, "othersys", 5, context=True) == "p25-other"
    assert lag_kind(False, "", None, "airband") == "airband" and lag_kind(False, "airband", None) == "airband"
    assert lag_kind(False, "", None, "nfm") == "fm" and lag_kind(False, "analog", None) == "fm"
    assert air_start("FG1-1790000000123") == pytest.approx(1790000000.123)
    assert air_start("FG1-1790000000123", 1790000005.0) == 1790000005.0          # the event's own start wins
    assert air_start("3f2a9c1d0e4b") is None and air_start("x", True) is None    # a page's uuid: no time in it


# -- the line -----------------------------------------------------------------------------------------------------------------

def test_the_line_says_kinds_and_numbers_only():
    lag = ClipLag()
    assert lag.line(now=T0) is None                                       # nothing heard: no line
    lag.event("SecretLabel-1790000000000", "county", T0, end=T0 + 8, audio=True, now=T0 + 9)
    lag.fetched("SecretLabel-1790000000000", now=T0 + 13.25)
    lag.event("3f2a9c1d0e4b", "paging", T0, now=T0 + 40)                  # no audio yet: n/a for audio and play
    lag.event("FG1-1790000000000", "fm", T0, audio=True, now=T0 + LAG_LATE_S + 5)
    line = lag.line(now=T0 + 60)
    assert LAG_LINE.fullmatch(line), line
    assert line == ("lag 1h: county[n=1 dur=8.0/8.0 air_hub=9.0/9.0 end_hub=1.0/1.0 audio=9.0/9.0 play=13.2/13.2 played=1] "
                    "paging[n=1 dur=n/a air_hub=40.0/40.0 end_hub=n/a audio=n/a play=n/a played=0] "
                    "fm[n=0 dur=n/a air_hub=n/a end_hub=n/a audio=n/a play=n/a played=0 late=2]")
    assert "Secret" not in line and "3f2a" not in line and "FG1" not in line and "\n" not in line
    assert lag.line(window=300, now=T0 + 60).startswith("lag 5m: ")


def test_the_lag_line_follows_the_hourly_perf_line(monkeypatch):
    lines, now = [], [0.0]
    p = Perf(log=lines.append, tick_s=3600, vcpu=0.5, mono=lambda: now[0], clock=lambda: T0)
    monkeypatch.setattr(p.threads, "read", lambda tids=None: {})
    p.start()
    try:
        p.lag.event("FG1-1790000000000", "fm", T0 - 4, audio=True, now=T0 - 2)
        for _ in range(HOUR_TICKS):
            now[0] += 60.0
            p.tick()
        assert [x.split(":")[0] for x in lines] == ["perf 5m", "lag 5m", "perf 1h", "lag 1h"]
        assert lines[-1] == "lag 1h: fm[n=1 dur=n/a air_hub=2.0/2.0 end_hub=n/a audio=2.0/2.0 play=n/a played=0]"
        assert p.snapshot()["lag"] == {"fm": {"air_hub": {"n": 1, "late": 0, "p50": 2.0, "p90": 2.0},
                                             "audio": {"n": 1, "late": 0, "p50": 2.0, "p90": 2.0}}}
    finally:
        p.stop()


# -- on a hub, end to end -----------------------------------------------------------------------------------------------------

def test_the_hub_measures_its_clips_and_counts_a_browsers_first_fetch(tmp_path):
    h = HubRun(hub_cfg(tmp_path))
    try:
        now = time.time()
        tid = f"Fire/EMS15-{int((now - 9) * 1000)}".replace("/", "")
        h.app.apply("traffic", {"id": tid, "source": "Fire/EMS 15", "talkgroup": 307, "start": now - 9, "end": now - 2,
                                "text": "", "status": "done"}, tone(0.2))
        fm = f"FG1-{int((now - 3) * 1000)}"
        h.app.apply("traffic", {"id": fm, "source": "FG1", "start": now - 3, "end": now - 1, "text": "", "status": "done"},
                    tone(0.2))
        page = Page("9c1d0e4b3f2a", "South 2", 470.2, now - 40, now - 6, "voice", [], 2.0, None, 20.0)
        h.app.apply("page", page.as_dict(), tone(0.2))
        url = f"{h.url}/api/audio/{tid}.wav"
        for method, rng in (("HEAD", None), ("GET", "bytes=0-1"), ("GET", "bytes=100-")):   # probes: never the play
            r = urllib.request.Request(url, method=method, headers={"Range": rng} if rng else {})
            with urllib.request.urlopen(r, timeout=10) as resp:
                assert resp.status == (206 if rng else 200)          # (a range: its part, fix/live-lapse)
                resp.read()
            assert "play" not in h.app.perf.lag.stats().get("county", {}), (method, rng)
        for rng in ("bytes=0-", None, None):                           # the player's fetch, then two more
            r = urllib.request.Request(url, headers={"Range": rng} if rng else {})
            with urllib.request.urlopen(r, timeout=10) as resp:
                assert resp.status in (200, 206) and resp.read()[:4] == b"RIFF"
            assert h.app.perf.lag.stats()["county"]["play"]["n"] == 1
        assert call(f"{h.url}/api/audio/{page.id}.wav", token=None)[0] == 200
        assert call(f"{h.url}/api/audio/nosuch-1790000000000.wav", token=None)[0] == 404
        st = h.app.perf.lag.stats()
        assert set(st) == {"county", "fm", "paging"}
        assert st["county"]["air_hub"]["n"] == 1 and 9 <= st["county"]["air_hub"]["p50"] < 30
        assert st["county"]["play"]["n"] == 1 and st["county"]["play"]["p50"] >= st["county"]["audio"]["p50"]
        assert st["paging"]["air_hub"]["n"] == 1 and 40 <= st["paging"]["air_hub"]["p50"] < 60
        assert st["paging"]["play"]["n"] == 1 and "play" not in st["fm"]
        line = h.app.perf.lag.line()
        assert LAG_LINE.fullmatch(line) and "307" not in line and "South" not in line and "FG1" not in line
    finally:
        h.close()


def test_a_bad_event_is_never_held_up_by_the_measurement(tmp_path, monkeypatch):
    h = HubRun(hub_cfg(tmp_path))
    try:
        monkeypatch.setattr(perf_mod.ClipLag, "event", lambda *a, **k: 1 / 0)
        now = time.time()
        h.app.apply("traffic", {"id": f"FG1-{int(now * 1000)}", "source": "FG1", "start": now - 3, "end": now - 1,
                                "text": "", "status": "done"}, tone(0.2))
        assert any(t.source == "FG1" for t in h.app.store.loose)
    finally:
        h.close()


def test_a_non_finite_time_is_never_a_sample_and_the_json_stays_valid():
    lag = ClipLag()
    for bad in (math.inf, -math.inf, math.nan):
        assert air_start("FG1-1790000000000", bad) == pytest.approx(1790000000.0)     # (the id's own time instead)
        lag.event(f"s{bad}", "fm", bad, audio=True, now=T0)
        lag.event(f"e{bad}", "county", T0 - 5, end=bad, audio=True, now=T0)
    st = lag.stats(now=T0)
    assert set(st) == {"county"} and "end_hub" not in st["county"] and "dur" not in st["county"] and st["county"]["air_hub"]["n"] == 3
    json.loads(json.dumps(st, allow_nan=False))
    assert "inf" not in lag.line(now=T0).lower() and "nan" not in lag.line(now=T0).lower()


def test_a_long_id_is_kept_cut_short_and_still_found():
    lag = ClipLag()
    cid = "x" * 5000
    lag.event(cid, "fm", T0, audio=True, now=T0 + 1)
    assert all(len(k) <= LAG_CID_MAX for k in lag._clips)
    lag.fetched(cid, now=T0 + 2)
    assert lag.stats(now=T0 + 3)["fm"]["play"]["n"] == 1


def test_a_broken_measurement_never_costs_the_audio(tmp_path, monkeypatch):
    h = HubRun(hub_cfg(tmp_path))
    try:
        now = time.time()
        cid = f"FG1-{int(now * 1000)}"
        h.app.apply("traffic", {"id": cid, "source": "FG1", "start": now - 3, "end": now - 1, "text": "",
                                "status": "done"}, tone(0.2))
        monkeypatch.setattr(perf_mod.ClipLag, "fetched", lambda *a, **k: 1 / 0)
        code, wav = call(f"{h.url}/api/audio/{cid}.wav", token=None)
        assert code == 200 and wav[:4] == b"RIFF"
    finally:
        h.close()


def test_a_clip_is_answered_by_byte_range_so_a_browser_can_seek_in_it():
    """fix/live-lapse: without ranges Chrome can't seek in a clip (its seekable range is empty), so a clip meant to play
    from where live stopped, or a page from its voice (#t=), played from its start."""
    from sizeup.web.server import byte_range
    assert byte_range("", 100) is None and byte_range("items=0-1", 100) is None and byte_range("bytes=0-1,5-6", 100) is None
    assert byte_range("bytes=0-", 100) == (0, 99) and byte_range("bytes=0-1", 100) == (0, 1)
    assert byte_range("bytes=40-500", 100) == (40, 99) and byte_range("bytes=-10", 100) == (90, 99)
    assert byte_range("bytes=100-", 100) == () and byte_range("bytes=-0", 100) == ()
    assert byte_range("bytes=5-2", 100) is None and byte_range("BYTES=0-1", 100) == (0, 1)
    assert byte_range("bytes=x-1", 100) is None and byte_range("bytes=-", 100) is None
    assert byte_range("bytes=²-", 100) is None and byte_range("bytes=" + "9" * 5000 + "-", 100) is None   # never raises
