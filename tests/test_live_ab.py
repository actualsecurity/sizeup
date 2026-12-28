"""Live vs clip on the station (sizeup/radio/liveab.py): a sampled live stream, through the real squelch, LiveAudio and
Voice, measured against the real clip path (stt.radio_voice, as App._keep_clip stores it). Synthetic audio only: hiss
for the idle channel, a keyed carrier with a voice-like signal."""

from __future__ import annotations

import builtins
import dataclasses
import json
import pathlib
import time

import numpy as np
import pytest

from sizeup.radio import liveab, liveaudio
from sizeup.radio.fm import FRAME, RATE, Channel, NoiseSquelch
from sizeup.radio.liveab import LiveAB
from sizeup.radio.liveaudio import OUT_RATE, LiveAudio, mark_clip, mulaw_decode, mulaw_encode
from sizeup.radio.tap import LiveTap, TapSquelch
from sizeup.stt import radio_voice, radio_voice_gain

DT = FRAME / RATE


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def speech(seconds, seed=1):
    """Voice-like: a gliding pitch's harmonics in 300-3000 Hz, a syllabic envelope (tests/test_live_voice.py's)."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * RATE)) / RATE
    f0 = 135 + 25 * np.sin(2 * np.pi * 0.7 * t) + 10 * np.sin(2 * np.pi * 2.3 * t)
    ph = 2 * np.pi * np.cumsum(f0) / RATE
    x = np.zeros(len(t))
    for k in range(1, 40):
        x += np.where((k * f0 >= 300) & (k * f0 <= 3000), 1.0, 0.0) / np.sqrt(k) * np.sin(k * ph + rng.uniform(0, 6.3))
    x *= np.clip(np.sin(2 * np.pi * 3.5 * t), 0, None) ** 0.7 * (0.6 + 0.4 * np.sin(2 * np.pi * 0.4 * t) ** 2)
    return 0.3 * x / np.abs(x).max()


def tx(seconds=5.0, whine=0.0, seed=1):
    """Hiss, a keyed carrier (CTCSS, a little noise) with speech for `seconds`, hiss: one FM transmission."""
    rng = np.random.default_rng(seed)
    v = speech(seconds, seed)
    t = np.arange(len(v)) / RATE
    keyed = v + 0.1 * np.sin(2 * np.pi * 156.7 * t) + 0.01 * rng.standard_normal(len(v)) \
        + whine * np.sin(2 * np.pi * 2870.0 * t)
    return np.concatenate([0.4 * rng.standard_normal(3 * RATE), keyed, 0.4 * rng.standard_normal(int(1.5 * RATE))])


class Sink:
    def __init__(self):
        self.admits, self.ends, self.n, self.refuse_after, self.codecs = [], {}, 0, None, set()

    def on(self):
        return True

    def admit(self, meta):
        self.admits.append(meta)
        return True

    def chunk(self, sid, doc):
        self.n += 1
        self.codecs.add(doc.get("codec"))
        return self.refuse_after is None or self.n <= self.refuse_after

    def end(self, sid, doc):
        self.ends[sid] = doc


class Rig:
    """One FM channel: its squelch, the live tap and LiveAudio with a LiveAB, the clip made as App._keep_clip makes it.
    history: the channel has had clips (three other transmissions of the talker, learnt as App does, #1059), so a
    stream starts at the gain its clips were given, not at the kind's default."""

    def __init__(self, label="FG1", kind="traffic", ab=None, clock=None, want=True, history=True, **kw):
        self.clock = clock or Clock()
        self.label, self.want = label, want
        self.lines: list[str] = []
        self.clips: dict[str, np.ndarray] = {}
        self.audio = LiveAudio(lambda _l: kind, lambda _l: True, clock=self.clock)
        for k in range(3 if history else 0):
            z, g = radio_voice_gain(tx(5.0, seed=11 + k)[3 * RATE:8 * RATE].astype(np.float32))
            self.audio.learn(label, f"{label}-t{k}", g, z)
        self.sink = Sink()
        self.audio.sink = self.sink
        self.audio.wanted = lambda key: self.want
        self.ab = ab if ab is not None else LiveAB(self.clips.get, log=self.lines.append, clock=self.clock, sync=True, **kw)
        self.audio.ab = self.ab
        self.tap = LiveTap(lambda _l: kind, None, None, clock=self.clock)
        self.tap.audio = self.audio
        self.sq = TapSquelch(NoiseSquelch(clock=self.clock), self.tap, Channel(453.0375, label))

    def run(self, x, clip=True, each=None):
        """Feed x frame by frame; each transmission's clip kept (radio_voice, int16 as App stores it) and settled."""
        segs = []
        for i in range(0, len(x) - FRAME + 1, FRAME):
            self.clock.t += DT
            s = self.sq.feed(x[i:i + FRAME])
            if s is not None:
                segs.append(s)
            if each is not None:
                each()
        for s in segs:
            if clip:
                cid = f"{self.label}-{int(s.start * 1000)}"
                mark_clip(s, cid, s.start, s.end)
                self.clips[cid] = (np.clip(radio_voice(s.audio), -1, 1) * 32767).astype(np.int16)
            self.audio.settle(s)
        return segs


def numbers(line):
    """The log line's fields, for the asserts."""
    m = {}
    m["level_d"] = float(line.split("dBFS (")[1].split(")")[0])
    m["gain_std"] = float(line.split("gain std ")[1].split()[0])
    m["lsd"] = float(line.split("lsd ")[1].split()[0])
    m["lag"] = float(line.split(" lag ")[1].split()[0])
    m["r"] = float(line.split(" r ")[1].split(":")[0])
    m["tones"] = line.split("tones ")[1].split(";")[0]
    e = line.split("edges ")[1].split()[0].split("/")
    m["edges"] = (int(e[0]), int(e[1]), int(line.split("(clip ")[1].split(")")[0]))
    return m


# -- the measurements on their own --------------------------------------------------------------------------------------

def test_identical_audio_measures_no_difference():
    c = radio_voice(tx(4.0))[::2].astype(np.float64)
    m = liveab.compare(c, c, edges=list(range(2000, len(c), 2000)))
    assert m["level_d"] == 0.0 and m["gain_std"] == 0.0 and m["gain_range"] == 0.0 and m["attack"] == 0.0
    assert all(v == 0.0 for v in m["tilt"].values()) and m["lsd"] == 0.0
    assert m["tones"] == [] and m["edges"][0] == m["edges"][2] and m["knee"][0] == m["knee"][1]
    assert m["floor"][0] == m["floor"][1] and m["snr"][0] == m["snr"][1]


def test_identical_audio_through_mu_law_is_aligned_to_the_sample_and_near_zero():
    c = radio_voice(tx(4.0))[::2].astype(np.float64)
    shift = 173                                                     # live trails by 21.6 ms (its FIRs' delay is ~21)
    live = mulaw_decode(mulaw_encode(np.concatenate([np.zeros(800 + shift), c]))).astype(np.float64)
    m = LiveAB._measure(live, [], c, 0.1)
    assert m["lag_ms"] == pytest.approx(shift / 8, abs=0.06) and m["r"] > 0.99
    assert abs(m["level_d"]) < 0.1 and m["gain_std"] < 0.3 and m["lsd"] < 1.0
    assert all(abs(v) < 0.3 for v in m["tilt"].values()) and m["tones"] == []


# -- through the real capture and the real clip path ---------------------------------------------------------------------

def test_a_listened_stream_is_compared_with_its_clip_and_freed():
    r = Rig()
    [seg] = r.run(tx(5.0))
    assert r.sink.ends and list(r.sink.ends.values())[0]["outcome"] == "clip"
    [line] = r.lines
    assert line.startswith(f"live A/B FG1 {r.sink.admits[0]['sid']} fm ")
    m = numbers(line)
    # the live voice is the clip's band and de-emphasis at the gain the channel's clips were given (#1059), drifting
    # slowly: close, never the same
    assert m["r"] > 0.8 and 15 < m["lag"] < 30                     # aligned: the FIRs' ~21 ms
    assert abs(m["level_d"]) < 3.0 and m["gain_std"] < 2.5 and m["lsd"] < 3.0
    assert m["tones"] == "none"
    assert r.ab.stats()["compared"] == 1 and r.ab.held() == (0, 0)
    assert r.ab.stats()["sampled"] == 1 and r.ab.stats()["cpu_ms"] > 0


def test_a_pcm16_stream_is_compared_with_its_clip_not_counted_missing():
    r = Rig()
    r.audio.codec = lambda: "pcm16_8k"                             # the hub has live_pcm16
    r.run(tx(5.0))
    assert r.sink.codecs == {"pcm16_8k"}
    [line] = r.lines
    m = numbers(line)
    assert m["r"] > 0.8 and abs(m["level_d"]) < 3.0
    st = r.ab.stats()
    assert st["compared"] == 1 and st["missing"] == 0 and r.ab.held() == (0, 0)


def test_a_pumping_live_gain_shows_as_a_high_gain_std(monkeypatch):
    base = Rig()
    base.run(tx(5.0))
    calm = numbers(base.lines[0])["gain_std"]
    real = liveaudio.Voice.__call__
    pos = {}

    def pumping(self, x):
        z = real(self, x)
        n0 = pos.get(id(self), 0)
        pos[id(self)] = n0 + len(z)
        t = (n0 + np.arange(len(z))) / OUT_RATE
        return z * 10 ** (6.0 * np.sin(2 * np.pi * 1.3 * t) / 20)        # +/-6 dB at 1.3 Hz
    monkeypatch.setattr(liveaudio.Voice, "__call__", pumping)
    r = Rig()
    r.run(tx(5.0))
    m = numbers(r.lines[0])
    assert m["gain_std"] > 3.0 and m["gain_std"] > calm + 2.0
    assert float(r.lines[0].split(" range ")[1].split()[0]) > 9.0


def test_a_steady_whine_the_clip_notched_is_cut_live_too():
    """The live voice's notch (radio/livenotch.py, FM traffic: stt.notch_lines' rule): the A/B finds no tone left."""
    r = Rig()
    r.run(tx(5.0, whine=0.02))
    assert numbers(r.lines[0])["tones"] == "none"


def test_a_steady_whine_the_clip_notched_is_reported_in_live(monkeypatch):
    """A tone live keeps and the clip notched (here: the live notch off) is what the A/B reports."""
    monkeypatch.setattr(liveaudio, "NOTCH_RULE", {})
    r = Rig()
    r.run(tx(5.0, whine=0.02))
    m = numbers(r.lines[0])
    assert m["tones"] != "none"
    hz = float(m["tones"].split(" Hz")[0])
    assert abs(hz - 2870.0) < 2.0
    assert float(m["tones"].split("+")[1].split()[0]) >= 15


def test_a_step_at_the_chunk_edges_is_counted(monkeypatch):
    real = liveaudio.Voice.__call__
    flip = {}

    def stepping(self, x):
        z = real(self, x)
        flip[id(self)] = -flip.get(id(self), -1)
        return z + 0.15 * flip[id(self)]                               # each chunk 0.3 off the one before
    monkeypatch.setattr(liveaudio.Voice, "__call__", stepping)
    r = Rig()
    r.run(tx(5.0))
    over, seen, clip = numbers(r.lines[0])["edges"]
    assert seen >= 15 and over >= 0.8 * seen and clip <= 1


def test_without_steps_few_chunk_edges_are_counted():
    r = Rig()
    r.run(tx(5.0))
    over, seen, _clip = numbers(r.lines[0])["edges"]
    assert seen >= 15 and over <= 2


def test_nothing_is_written_to_disk(monkeypatch, tmp_path):
    wrote = []
    real_open = builtins.open

    def watch_open(file, mode="r", *a, **k):
        if any(c in mode for c in "wax+"):
            wrote.append(str(file))
        return real_open(file, mode, *a, **k)
    monkeypatch.setattr(builtins, "open", watch_open)
    for name in ("write_bytes", "write_text", "touch", "mkdir"):
        monkeypatch.setattr(pathlib.Path, name, lambda self, *a, **k: wrote.append(str(self)))
    monkeypatch.setattr(np, "save", lambda *a, **k: wrote.append("np.save"))
    monkeypatch.chdir(tmp_path)
    r = Rig()
    r.run(tx(4.0))
    assert len(r.lines) == 1 and wrote == [] and list(tmp_path.iterdir()) == []


def test_the_buffer_is_bounded_and_freed():
    r = Rig(cap_s=3.0)
    peak = []
    r.run(tx(8.0), each=lambda: peak.append(r.ab.held()[1]))
    assert max(peak) == 3 * OUT_RATE                                # the first 3 s only, held to the end
    assert r.ab.held() == (0, 0) and not r.ab._bufs
    assert "live A/B FG1" in r.lines[0]                            # ... and compared over what was held


def test_a_stream_with_no_clip_frees_its_buffer_and_gives_its_slot_back():
    r = Rig()
    r.run(tx(3.0), clip=False)
    assert list(r.sink.ends.values())[0]["outcome"] == "dropped"
    [ln] = r.lines
    assert ln.startswith("live A/B FG1 FG1-") and ln.endswith(" fm: not compared: ended dropped")
    assert r.ab.held() == (0, 0) and r.ab.stats()["no_clip"] == 1
    r.clock.t += 5.0
    r.run(tx(3.0, seed=2))                                          # within 2 min, but the slot was given back
    assert len(r.lines) == 2 and " r " in r.lines[1] and r.ab.stats()["sampled"] == 2


def test_a_lost_stream_frees_its_buffer():
    r = Rig()
    x = tx(4.0)
    r.run(x[:int(4.5 * RATE)])                                      # keyed, mid-transmission
    assert r.ab.held()[0] == 1 and r.ab.held()[1] > 0
    r.sq.flush()                                                    # the receiver stopped
    assert r.ab.held() == (0, 0) and r.ab.stats()["no_clip"] == 1 and r.lines[0].endswith("not compared: ended lost")


def test_a_stream_the_lane_cut_is_not_compared():
    r = Rig()
    r.sink.refuse_after = 4                                         # the lane took 4 chunks, then cut it
    r.run(tx(4.0))
    [ln] = r.lines
    assert ln.endswith("not compared: ended lost") and r.ab.held() == (0, 0) and r.ab.stats()["no_clip"] == 1


def test_sampling_is_one_per_channel_per_two_minutes_and_only_what_was_listened_to():
    clock = Clock()
    lines = []
    clips = {}
    ab = LiveAB(lambda cid: clips.get(cid), log=lines.append, clock=clock, sync=True)
    a = Rig("FG1", ab=ab, clock=clock)
    b = Rig("Tac", ab=ab, clock=clock)
    a.clips = b.clips = clips
    a.run(tx(3.0))
    b.run(tx(3.0, seed=2))                                          # another channel: its own slot
    clock.t += 10.0
    a.run(tx(3.0, seed=3))                                          # FG1 again 10 s later: not sampled
    assert [ln.split()[2] for ln in lines] == ["FG1", "Tac"] and ab.stats()["sampled"] == 2
    clock.t += 50.0
    a.run(tx(3.0, seed=6))                                          # 1 min later: still not (one per 2 min)
    assert len(lines) == 2
    clock.t += 60.0
    a.run(tx(3.0, seed=4))
    assert len(lines) == 3 and lines[-1].split()[2] == "FG1"
    clock.t += 120.0
    a.want = False                                                  # nobody listening: nothing streamed, nothing held
    a.run(tx(3.0, seed=5))
    assert len(lines) == 3 and ab.stats()["sampled"] == 3 and ab.held() == (0, 0)


def test_at_most_held_streams_at_once(monkeypatch):
    monkeypatch.setattr(liveab, "HELD", 1)
    ab = LiveAB(lambda cid: None, clock=Clock())
    assert ab.begin("FG1", "fm", "a") and not ab.begin("Tac", "fm", "b")
    assert ab.stats()["busy"] == 1
    ab.end("a", "lost", [])
    assert ab.begin("Tac", "fm", "b")


def test_a_buffer_whose_end_never_came_goes_stale():
    clock = Clock()
    ab = LiveAB(lambda cid: None, clock=clock)
    assert ab.begin("FG1", "fm", "a")
    ab.add("a", clock.t, b"\xff" * 2000)
    clock.t += liveab.STALE_S + 1
    ab.begin("FG2", "fm", "b")
    assert ab.held() == (1, 0)                                      # only the new one


def test_the_worker_compares_off_the_capture_thread_and_logs_the_hourly_medians():
    clock = Clock()
    lines = []
    clips = {}
    ab = LiveAB(lambda cid: clips.get(cid), log=lines.append, clock=clock, every_s=0.0)
    r = Rig(ab=ab, clock=clock)
    r.clips = clips
    for k in range(3):
        r.run(tx(3.0, seed=10 + k))
        t = time.time()
        while ab.stats()["compared"] < k + 1 and time.time() - t < 20:
            time.sleep(0.02)
    assert ab.stats()["compared"] == 3 and ab._thread is not None and ab._thread.name == "live-ab"
    assert ab.held() == (0, 0) and not any(ln.startswith("live A/B hour") for ln in lines)
    clock.t += liveab.SUMMARY_S
    ab._summaries()
    [hour] = [ln for ln in lines if ln.startswith("live A/B hour FG1")]
    assert [ln for ln in lines if ln.startswith("live A/B hour:")] == [
        "live A/B hour: 3 sampled, 3 compared in 60 min"]                   # (the hour's counts: nothing skipped)
    assert hour.startswith("live A/B hour FG1: 3 tx, level ") and " lsd " in hour and " edges " in hour


def test_the_comparison_is_cheap():
    """CPU on the worker: a 30 s transmission (the worst the cap allows is 60 s)."""
    c = radio_voice(tx(30.0))[::2].astype(np.float64)
    live = mulaw_decode(mulaw_encode(np.concatenate([np.zeros(1000), c]))).astype(np.float64)
    edges = list(range(2000, len(live), 2000))
    LiveAB._measure(live[:20000], edges, c[:20000], 0.1)            # (warm)
    a = time.thread_time()
    LiveAB._measure(live, edges, c, 0.1)
    assert time.thread_time() - a < 0.5                            # (about 40 ms on the dev Mac)


# -- the switch, the stats, the contract ---------------------------------------------------------------------------------

def test_the_switch_is_on_by_default_and_can_be_turned_off(tmp_path):
    from sizeup.config import ConfigError, load
    p = tmp_path / "c.toml"
    chan = '[[radio.channels]]\nlabel = "HPN Tower"\nmhz = 118.575\nkind = "airband"\n'
    p.write_text("[radio]\n" + chan)
    assert load(p).live_ab is True
    p.write_text("[radio]\nlive_ab = false\n" + chan)
    assert load(p).live_ab is False
    p.write_text("[radio]\nlive_ab = 1\n" + chan)
    with pytest.raises(ConfigError):
        load(p)


def test_the_app_wires_it_and_the_live_stats_validate(tmp_path):
    from sizeup.app import App
    from tests import contracts as c
    from tests.appcfg import cfg
    app = App(cfg(tmp_path))
    assert isinstance(app.live_audio.ab, LiveAB) and app.live_audio.ab.clip == app._clip_pcm
    schema = c.load("station-state")["$defs"]["status"]["properties"]["live_audio"]["properties"]["ab"]
    import jsonschema
    stats = json.loads(json.dumps(app.live_audio.ab.stats()))
    jsonschema.validate(stats, schema)
    assert set(stats) == set(schema["properties"])
    jsonschema.validate({"on": False}, schema)
    off = App(dataclasses.replace(cfg(tmp_path / "off"), live_ab=False))
    assert off.live_audio.ab is None


def test_end_to_end_in_the_app_the_clip_it_stores_is_what_is_compared(tmp_path, monkeypatch):
    from sizeup import app as app_mod
    from sizeup.app import App
    from tests.appcfg import cfg
    from tests.test_app import FakeWhisper, wait
    lines = []
    monkeypatch.setattr(app_mod, "log", lines.append)
    app = App(cfg(tmp_path))
    app._kind = {"FG1": "traffic"}
    app.stt.client = FakeWhisper({k: "Engine 63 to command" for k in range(0, 8)})
    app.stt.start()
    app.events = lambda *a, **k: None
    sink = Sink()
    app.live_audio.sink, app.live_audio.wanted = sink, (lambda key: True)
    clock = Clock()
    sq = TapSquelch(NoiseSquelch(clock=clock), app.tap, Channel(453.0375, "FG1"))
    segs = []
    x = tx(4.0)
    for i in range(0, len(x) - FRAME + 1, FRAME):
        clock.t += DT
        s = sq.feed(x[i:i + FRAME])
        if s is not None:
            segs.append(s)
    app._segment_live(Channel(453.0375, "FG1"), segs[0])
    assert wait(lambda: any(ln.startswith("live A/B ") for ln in list(lines)))      # (counted just before it is written)
    assert app.live_audio.ab.stats()["compared"] == 1
    [line] = [ln for ln in lines if ln.startswith("live A/B ")]
    assert line.startswith(f"live A/B FG1 {sink.admits[0]['sid']} fm ") and numbers(line)["r"] > 0.8
    assert app.live_audio.ab.held() == (0, 0)
    app.stt.stop() if hasattr(app.stt, "stop") else None


def test_airband_through_the_carrier_squelch_is_compared_with_its_am_clip():
    from sizeup.radio.am import CarrierSquelch
    rng = np.random.default_rng(233)
    clock, lines, clips = Clock(), [], {}
    audio = LiveAudio(lambda _l: "airband", lambda _l: True, clock=clock)
    from sizeup.radio.am import agc
    for k in range(3):                                              # (the channel's clips so far, learnt as App does)
        e = 0.4 * (1 + 1.3 * speech(4.0, 20 + k)) + 0.005 * rng.standard_normal(RATE * 4)
        z, g = radio_voice_gain(agc(e, 0.4), deemph=False)
        audio.learn("HPN Tower", f"HPNTower-t{k}", g, z, carrier_dbfs=20 * np.log10(0.4))
    audio.sink, audio.wanted = Sink(), (lambda key: True)
    audio.ab = LiveAB(clips.get, log=lines.append, clock=clock, sync=True)
    tap = LiveTap(lambda _l: "airband", None, None, clock=clock)
    tap.audio = audio
    sq = TapSquelch(CarrierSquelch(clock=clock), tap, Channel(118.575, "HPN Tower"))
    env = np.concatenate([0.05 + 0.005 * rng.standard_normal(RATE * 3),
                          0.4 * (1 + 1.3 * speech(4.0)) + 0.005 * rng.standard_normal(RATE * 4),
                          0.05 + 0.005 * rng.standard_normal(RATE * 2)])
    segs = []
    for i in range(0, len(env) - FRAME + 1, FRAME):
        clock.t += DT
        s = sq.feed(env[i:i + FRAME])
        if s is not None:
            segs.append(s)
    [s] = segs
    mark_clip(s, "HPNTower-1", s.start, s.end)
    clips["HPNTower-1"] = (np.clip(radio_voice(s.audio, deemph=False), -1, 1) * 32767).astype(np.int16)   # App's airband
    audio.settle(s)
    [line] = lines
    assert line.startswith("live A/B HPN Tower HPNTower-") and " airband " in line
    m = numbers(line)
    assert m["r"] > 0.5 and 15 < m["lag"] < 30 and abs(m["level_d"]) < 4.0 and m["lsd"] < 3.0
    assert audio.ab.held() == (0, 0)


def test_a_continuation_after_a_gap_is_compared_only_up_to_the_gap():
    ab = LiveAB(lambda cid: None, clock=Clock())
    assert ab.begin("South 2", "paging", "s")
    ab.add("s", 100.0, b"\xff" * 2000)
    ab.add("s", 100.25, b"\xff" * 2000)
    ab.add("s", 103.0, b"\xff" * 2000)                              # back after a fade: the audio jumped
    b = ab._bufs["s"]
    assert b.run_end == 4000 and b.edges == [2000, 4000] and len(b.data) == 6000


def test_one_line_per_stream_for_its_longest_clip_and_within_the_logs_repeat_limit():
    from sizeup.logscrub import Repeats
    asked = []
    ab = LiveAB(lambda cid: asked.append(cid), clock=Clock(), sync=True)
    assert ab.begin("FG1", "fm", "s")
    ab.add("s", 100.0, b"\xff" * 2000)
    ab.end("s", "clip", [("a", 100.0, 101.0), ("b", 101.0, 104.0), ("c", 104.0, 104.5)])     # key-up cuts
    assert asked == ["b"] and ab.held() == (0, 0)
    rp = Repeats()
    assert liveab.EVERY_S * rp.burst >= rp.window_s                 # a channel's lines are never folded on the way out


def test_channels_whose_labels_differ_only_in_digits_share_a_slot_and_no_line_is_folded_on_the_way_out():
    """The log shipper (sizeup/cloud/logship.py) passes 5 lines of one shape per 10 min per unit, digits folded: FG1's
    and FG2's lines are one shape, so they share the 2 min slot, and a busy 10 min of both never loses a line."""
    from sizeup.logscrub import Repeats, shape
    clock = Clock()
    lines, clips = [], {}
    ab = LiveAB(lambda cid: clips.get(cid), log=lines.append, clock=clock, sync=True)
    rigs = [Rig(label, ab=ab, clock=clock) for label in ("FG1", "FG2", "HPN Tower")]
    for r in rigs:
        r.clips = clips
    for k in range(10):                                             # 10 min, every channel keyed every minute
        for i, r in enumerate(rigs):
            r.run(tx(2.0, seed=100 + 10 * k + i))
        clock.t += 60.0 - 3 * 6.5
    fg = [ln for ln in lines if " FG" in ln]
    hpn = [ln for ln in lines if "HPN Tower" in ln]
    assert {ln.split()[2] for ln in fg} == {"FG1", "FG2"} and 3 <= len(fg) <= 5 and 3 <= len(hpn) <= 5
    assert shape(fg[0]).split()[2] == "FG#"                         # (what the shipper sees: FG1 and FG2 alike)
    rp, out = Repeats(), []
    for i, ln in enumerate(lines):
        out += rp.allow("sizeup", ln, "info", 1000.0 + i)
    assert len(out) == len(lines)                                   # every line shipped, none folded


def test_a_pcm16_stream_is_decoded_as_pcm16(monkeypatch):
    if hasattr(liveaudio, "CODEC_PCM16"):                          # (#1060: the hub's live_pcm16)
        r = Rig()
        r.audio.codec = lambda: liveaudio.CODEC_PCM16
    else:
        monkeypatch.setattr(liveaudio, "CODEC", "pcm16_8k")
        monkeypatch.setattr(liveaudio, "mulaw_encode",
                            lambda x: (np.clip(np.round(np.asarray(x) * 32767), -32768, 32767).astype("<i2")).tobytes())
        r = Rig()
    peak = []
    r.run(tx(5.0), each=lambda: peak.append(r.ab.held()[1]))
    assert max(peak) > 2 * 4 * OUT_RATE                             # 2 bytes a sample
    [line] = r.lines
    m = numbers(line)
    assert r.ab.stats()["compared"] == 1 and r.ab.stats()["missing"] == 0
    assert m["r"] > 0.8 and 15 < m["lag"] < 30 and abs(m["level_d"]) < 3.0 and m["lsd"] < 3.0
    assert r.ab.held() == (0, 0)


def test_the_pcm16_buffer_is_capped_in_samples():
    ab = LiveAB(lambda cid: None, clock=Clock(), cap_s=1.0)
    assert ab.begin("FG1", "fm", "s", "pcm16_8k")
    for k in range(6):
        ab.add("s", 100.0 + 0.25 * k, b"\x00\x01" * 2000, "pcm16_8k")
    b = ab._bufs["s"]
    assert len(b.data) == 2 * OUT_RATE and b.edges == [2000, 4000, 6000] and b.codec == "pcm16_8k"
    np.testing.assert_allclose(liveab.decode(b"\x00\x40\x00\xc0", "pcm16_8k"), [0.5, -0.5])


def test_audio_that_does_not_correlate_is_counted_unaligned_and_left_out():
    rng = np.random.default_rng(7)
    lines = []
    clips = {"x": (0.1 * rng.standard_normal(5 * RATE) * 32767).astype(np.int16)}   # not this transmission at all
    ab = LiveAB(clips.get, log=lines.append, clock=Clock(), sync=True)
    assert ab.begin("FG1", "fm", "s")
    live = speech(5.0)[::2]
    for k in range(0, len(live), 2000):
        ab.add("s", 100.0 + k / OUT_RATE, mulaw_encode(live[k:k + 2000]))
    ab.end("s", "clip", [("x", 100.0, 105.0)])
    [ln] = lines                                                    # (a line saying so, no measurement, no median)
    assert ln.startswith("live A/B FG1 s fm: not compared: unaligned (r 0.") and " clip 5.00 s)" in ln
    assert ab.stats()["unaligned"] == 1 and ab.stats()["compared"] == 0 and not ab._hour
    assert ab.held() == (0, 0)


def test_the_lsd_is_not_a_notchs_depth():
    c = radio_voice(tx(4.0))[::2].astype(np.float64)
    f = np.fft.rfftfreq(len(c), 1 / OUT_RATE)
    X = np.fft.rfft(c)
    holes = np.zeros(len(f), bool)
    for hz in np.arange(1500.0, 3300.0, 100.0):                   # a comb of notches (the whine's), deep
        holes |= np.abs(f - hz) <= 20.0
    notched = np.fft.irfft(np.where(holes, 0, X), len(c))
    m = liveab.compare(c, notched)
    assert m["lsd"] < 2 * liveab.LSD_CLAMP_DB / 3


def test_only_the_overlap_of_a_long_clip_is_taken():
    """Live heard 5 s from 10 s into a 30 s clip: aligned there, and the clip copied only round that."""
    clip = (np.clip(radio_voice(tx(26.0)), -1, 1) * 32767).astype(np.int16)
    taken = []

    class Spy(np.ndarray):
        def __getitem__(self, k):
            taken.append(k)
            return np.ndarray.__getitem__(self, k)
    lines = []
    ab = LiveAB(lambda cid: clip.view(Spy), log=lines.append, clock=Clock(), sync=True)
    assert ab.begin("FG1", "fm", "s")
    live = clip[10 * RATE:15 * RATE:2] / 32767.0
    live = np.concatenate([np.zeros(166), live])                    # (the live FIRs' delay)
    for k in range(0, len(live), 2000):
        ab.add("s", 110.0 + k / OUT_RATE, mulaw_encode(live[k:k + 2000]))
    ab.end("s", "clip", [("x", 100.0, 130.0)])
    [line] = lines
    m = numbers(line)
    assert m["r"] > 0.95 and abs(m["lag"] - 166 / 8) < 0.2 and abs(m["level_d"]) < 0.5
    assert " 30.5 s " in line                                       # (the clip's own length, as before)
    [k] = [k for k in taken if isinstance(k, slice)]
    assert (k.stop - k.start) / RATE < 5.5                          # 5 s of 30, and a little either side


def test_a_clock_that_went_back_starts_a_new_slot():
    clock = Clock(5000.0)
    ab = LiveAB(lambda cid: None, clock=clock)
    assert ab.begin("FG1", "fm", "a")
    ab.end("a", "clip", [])                                         # (no data: freed, its slot back)
    assert ab.begin("FG1", "fm", "b")
    clock.t -= 3600.0                                               # the wall clock stepped back an hour
    assert ab.begin("FG1", "fm", "c")


def test_the_station_status_survives_a_failing_stats():
    from sizeup.cloud.station import StationLink
    class Cap:
        def stats(self):
            return {}
        class ab:                                                    # noqa: N801
            @staticmethod
            def stats():
                raise RuntimeError("boom")
    link = StationLink.__new__(StationLink)
    link.app = type("A", (), {"live_audio": Cap()})()
    assert link.live_stats()["ab"] == {"on": True}


def test_sampled_but_none_compared_in_an_hour_says_why_once():
    clock, lines = Clock(), []
    ab = LiveAB(lambda cid: None, log=lines.append, clock=clock, sync=True)
    assert ab.begin("South 2", "paging", "a")
    ab.add("a", 100.0, b"\xff" * 16000)
    ab.end("a", "clip", [("South2-1", 100.0, 102.0)])               # (its clip not in memory: missing)
    assert lines == ["live A/B South 2 a paging: not compared: clip missing (not in memory)"]
    assert not ab.begin("South 2", "paging", "a2")                  # (within its 2 minutes: not sampled)
    clock.t += 130
    assert ab.begin("FG1", "fm", "b")
    ab.end("b", "dropped", [])
    assert lines[-1] == "live A/B FG1 b fm: not compared: ended dropped"
    clock.t += liveab.SUMMARY_S
    ab._summaries()
    [why] = [ln for ln in lines if ln.startswith("live A/B warning")]
    assert why == ("live A/B warning: none of 2 sampled stream(s) compared in 62 min: ended without a clip 1, "
                   "clip missing 1; not sampled 1 (the channel's 2 min slot)")
    from sizeup import logscrub
    assert logscrub.level(6, why) == "warning"
    clock.t += liveab.SUMMARY_S
    ab._summaries()
    assert len([ln for ln in lines if ln.startswith("live A/B warning")]) == 1   # (once: a new hour starts at a stream)


def test_a_clip_under_a_second_of_overlap_is_counted_short_and_said():
    lines, clips = [], {}
    ab = LiveAB(clips.get, log=lines.append, clock=Clock(), sync=True)
    x = speech(3.0)
    clips["c"] = (np.clip(x, -1, 1) * 32767).astype(np.int16)
    assert ab.begin("FG1", "fm", "s")
    ab.add("s", 100.0, mulaw_encode(x[::2][:int(0.6 * OUT_RATE)]))   # (0.6 s of live: the lane cut it short)
    ab.end("s", "clip", [("c", 100.0, 103.0)])
    [ln] = lines
    assert ln.startswith("live A/B FG1 s fm: not compared: short (0.") and "live 0.60 s, clip 3.00 s" in ln
    assert ab.stats()["short"] == 1 and ab.stats()["missing"] == 0 and ab.stats()["compared"] == 0


def test_an_hour_with_a_comparison_counts_every_reason_and_an_idle_hour_says_nothing():
    r = Rig()
    r.run(tx(4.0))
    r.clock.t += 5.0
    r.run(tx(3.0, seed=2))                                          # (the channel's slot: not sampled)
    r.clock.t += 130.0
    r.run(tx(3.0, seed=3), clip=False)                              # (sampled, no clip)
    assert r.ab.stats()["compared"] == 1
    r.clock.t += liveab.SUMMARY_S
    r.ab._summaries()
    [hour] = [ln for ln in r.lines if ln.startswith("live A/B hour:")]
    assert hour.startswith("live A/B hour: 2 sampled, 1 compared in 6") and hour.endswith(
        " min; not compared: ended without a clip 1; not sampled 1 (the channel's 2 min slot)")
    assert not [ln for ln in r.lines if "warning" in ln]
    n = len(r.lines)
    idle = LiveAB(lambda cid: None, log=r.lines.append, clock=Clock(), sync=True)
    idle._summaries(force=True)
    assert len(r.lines) == n


def test_the_worker_starts_with_the_first_sample_so_its_hourly_lines_come_without_a_clip():
    ab = LiveAB(lambda cid: None, clock=Clock())
    assert ab._thread is None
    assert ab.begin("FG1", "fm", "a")
    assert ab._thread is not None and ab._thread.is_alive()


def test_a_begin_that_raises_is_counted():
    ab = LiveAB(lambda cid: None, clock=lambda: 1 / 0, sync=True)
    assert not ab.begin("FG1", "fm", "a") and ab.n["errors"] == 1
