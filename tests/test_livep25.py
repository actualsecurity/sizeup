"""Live audio for P25 (#1036 PR 2): the station's receiver of the trunk-recorder live tap (sizeup/radio/livep25.py), its
wanted file, the supervisor's SIZEUP_TR_LIVE and the streams it puts into the live lane. Datagrams are built as the
patch writes them (deploy/trunk-recorder/README.md, "Live tap"; read back by sizeup/radio/trlive.py). Invented
talkgroups, stems and names."""

from __future__ import annotations

import base64
import json
import shutil
import socket
import struct
import tempfile
import time
import wave
from pathlib import Path

import numpy as np
import pytest

from sizeup import sourcekeys
from sizeup.cloud.livelane import LiveLane, LiveWant
from sizeup.radio import livep25, trlive, trunkrecd
from sizeup.radio.livep25 import LiveP25, SystemLive
from sizeup.radio.liveaudio import mulaw_decode
from sizeup.talkgroups import TalkgroupPrefs
from tests.test_app import wait
from tests.test_live_audio import FakeClient

COUNTY = sourcekeys.COUNTY
ROOT = Path(__file__).resolve().parent.parent
STEM = "101-1790954731.970_770181250.0-call_4"
T0_MS = 1_790_954_731_970
A_HI, B_HI = 0x1111_0001 << 32, 0xFFFF_0002 << 32       # two trunk-recorder processes' random high halves


class Clock:
    def __init__(self, t: float):
        self.t = t

    def __call__(self) -> float:
        return self.t


# -- datagrams, as the patch writes them -----------------------------------------------------------------------------

def head(kind: int, sid: int) -> bytes:
    return b"SZLV" + bytes([1, kind, 0, 0]) + struct.pack("<Q", sid)


def d_start(sid=A_HI | 1, tg=101, k=0, offset=0, ms=T0_MS, system="westchester", stem=STEM, emergency=0,
            rate=8000) -> bytes:
    s, st = system.encode(), stem.encode()
    return head(1, sid) + struct.pack("<IIIqIbBBB", tg, k, offset, ms, rate, -1, emergency, len(s), len(st)) + s + st


def d_audio(sid, offset, pcm: np.ndarray) -> bytes:
    return head(2, sid) + struct.pack("<IHH", offset, len(pcm), 0) + np.asarray(pcm, "<i2").tobytes()


def d_end(sid, samples, reason=0) -> bytes:
    return head(3, sid) + struct.pack("<IB3x", samples, reason)


def voice(n: int, amp: float = 3000.0) -> np.ndarray:
    t = np.arange(n) / 8000.0
    return (amp * (np.sin(2 * np.pi * 220 * t) + 0.5 * np.sin(2 * np.pi * 660 * t))).astype("<i2")


def blocks(sid, pcm: np.ndarray, at: int = 0, n: int = 1440) -> list[bytes]:
    """pcm as trunk-recorder sends it: one datagram per work() block (~180 ms)."""
    return [d_audio(sid, at + i, pcm[i:i + n]) for i in range(0, len(pcm), n)]


# -- the station's side ---------------------------------------------------------------------------------------------

def prefs() -> TalkgroupPrefs:
    def i(name, tier, enc=False):
        return {"name": name, "group": "", "encrypted": enc, "tier": tier}
    return TalkgroupPrefs({101: {"name": "Fire A", "encrypted": False}, 102: {"name": "Fire B", "encrypted": False},
                           103: {"name": "Sealed", "encrypted": True}}, set(),
                          others={"mrrs": {9001: i("PD A", "record"), 9002: i("PD B", "off"),
                                           9003: i("PD Sealed", "activity", True), 9004: i("PD C", "text")}})


SYSTEMS = [SystemLive(COUNTY, "westchester", "on", "on"), SystemLive("mrrs", "mrrs", "on", "on")]


def rig(run_dir, want=(), systems=SYSTEMS, enabled=True, p=None):
    """(receiver, lane, want, mono clock, wall clock): a real LiveLane and LiveWant."""
    mono, wall = Clock(100.0), Clock(1_790_954_800.0)
    p = p or prefs()
    w = LiveWant(clock=mono)
    if want:
        w.set(want, 8.0)
    ln = LiveLane(lambda t: None, lambda: "st-north", w, enabled=lambda: enabled, log=lambda m: None, clock=mono)
    rx = LiveP25(run_dir, systems, lambda s, tg: livep25.recorded(p, s, tg),
                 lambda s, tg: p.name(tg, "" if s == p.county else s), log=lambda m: None, clock=wall, mono=mono)
    rx.sink, rx.want = ln, w
    return rx, ln, w, mono, wall


@pytest.fixture
def run_dir():
    d = tempfile.mkdtemp(prefix="p25l", dir="/tmp")      # short: an AF_UNIX path is at most 104 bytes on macOS
    yield Path(d)
    shutil.rmtree(d, ignore_errors=True)


def wanted_file(d: Path) -> dict:
    return json.loads((d / livep25.WANT).read_text())


def sent(ln: LiveLane, sid: str) -> list[dict]:
    s = ln._streams.get(sid)
    return [doc for _at, doc in s.q] if s is not None else []


def feed(rx, dgs):
    for d in dgs:
        rx.feed(d)


# -- the supervisor: SIZEUP_TR_LIVE per system ---------------------------------------------------------------------

def test_live_is_per_system_off_unless_it_says_and_ships_on_for_both(tmp_path):
    from sizeup.radio import systems
    tr = ROOT / "deploy" / "trunk-recorder"
    confs = [tr / "config.json", *(tr / "systems").glob("*/config.json")]
    shipped = {tr / "config.json": "on", tr / "systems" / "mrrs" / "config.json": "on"}   # a change here is a rollout step
    assert sorted(shipped) == sorted(confs)
    for conf, mode in shipped.items():
        assert json.loads(conf.read_text())["sizeup"].get("live", "off") == mode, conf
        assert trunkrecd.live_mode(["trunk-recorder", "--config=config.json"], conf.parent) == mode
        if mode == "on":                                # live also needs per_tx on, or the station never streams it
            assert trunkrecd.per_tx_mode(["trunk-recorder", "--config=config.json"], conf.parent) == "on"
    assert systems.load(tr / "systems" / "mrrs").live == "on"
    assert systems.live_of({"live": "on"}) == "on" and systems.live_of({"live": "yes"}) == "off"
    assert systems.live_of(None) == "off" and systems.live_of({}) == "off"
    for mode, want in (("on", "on"), ("off", "off"), ("maybe", "off"), (None, "off")):
        (tmp_path / "config.json").write_text(json.dumps({"sizeup": {} if mode is None else {"live": mode}}))
        assert trunkrecd.live_mode(["t", "--config=config.json"], tmp_path) == want
        env = trunkrecd.sizeup_env({trunkrecd.LIVE_ENV: "/somewhere/else"}, ["t"], tmp_path)
        assert env.get(trunkrecd.LIVE_ENV) == (trunkrecd.LIVE_DIR if want == "on" else None)   # never inherited
    assert trunkrecd.LIVE_DIR == "/run/sizeup/p25-live"
    unit = (ROOT / "deploy" / "station" / "systemd" / "sizeup-station.service").read_text()
    assert "RuntimeDirectory=sizeup\n" in unit and "RuntimeDirectoryPreserve=yes" in unit     # the run dir's home


def test_each_system_gets_its_own_live_env_and_a_change_restarts_only_its_trunk_recorder(tmp_path):
    from tests.test_p25_systems import ask_county, ask_system, service
    county, mrrs, pop, logs, d = service(tmp_path)
    for x in (county, mrrs):
        x.live_dir = "/run/test-live"
    c = json.loads((d / "config.json").read_text())
    c["sizeup"]["live"] = "on"
    (d / "config.json").write_text(json.dumps(c))
    ask_county(tmp_path)
    county.step(100.0)
    ask_system(tmp_path, {0: "pd-a"})
    mrrs.step(101.0)
    fire, pd = pop.started
    assert fire.kw["env"][trunkrecd.LIVE_ENV] == pd.kw["env"][trunkrecd.LIVE_ENV] == "/run/test-live"     # (both ship on)
    assert "sizeup" not in json.loads((d / "config.runtime.json").read_text())       # trunk-recorder never sees it
    c["sizeup"]["live"] = "off"                                    # the rollback, as an update installs it
    (d / "config.json").write_text(json.dumps(c))
    mrrs.step(102.0)                                               # (no call open: restarted at once)
    assert pd.code is not None and any("its config changed" in x for x in logs)
    mrrs.step(103.0)
    assert trunkrecd.LIVE_ENV not in pop.started[-1].kw["env"] and fire.code is None


# -- R1: demand --------------------------------------------------------------------------------------------------------

def test_nothing_wanted_or_a_lapsed_lease_writes_nothing_and_admits_nothing(run_dir):
    rx, ln, w, mono, wall = rig(run_dir)
    assert rx.write_wanted(force=True)
    assert wanted_file(run_dir) == {"until": round(wall.t, 3), "tgs": {}}
    feed(rx, [d_start(), *blocks(A_HI | 1, voice(8000)), d_end(A_HI | 1, 8000)])
    assert ln._streams == {} and rx.counts["announced"] == 0 and rx.counts["unwanted"] == 1
    # a want added: the file lists it, until the lease's end
    w.set([sourcekeys.p25(COUNTY, 101)], 8.0)
    assert rx.write_wanted()
    assert wanted_file(run_dir) == {"until": round(wall.t + 8.0, 3), "tgs": {"westchester": [101]}}
    assert not rx.write_wanted()                                   # the same: not written again
    mono.t += 2.0
    wall.t += 2.0
    w.set([sourcekeys.p25(COUNTY, 101)], 8.0)                      # renewed: written again with the new until
    assert rx.write_wanted() and wanted_file(run_dir)["until"] == round(wall.t + 8.0, 3)
    # the lease runs out (no answer renewed it): the file says nothing, and nothing is admitted
    mono.t += 9.0
    wall.t += 9.0
    assert rx.write_wanted() and wanted_file(run_dir) == {"until": round(wall.t, 3), "tgs": {}}
    feed(rx, [d_start(sid=A_HI | 2), *blocks(A_HI | 2, voice(8000))])
    assert ln._streams == {} and rx.counts["unwanted"] == 2
    # the hub without the route: the lane is off, nothing wanted
    rx2, ln2, *_ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)], enabled=False)
    assert rx2.wanted_now() == ({}, 0.0)


def test_the_wanted_file_is_written_atomically_from_a_want_change(run_dir):
    rx, ln, w, mono, wall = rig(run_dir)
    rx.start()
    try:
        w.on_change = rx.poke
        w.set([sourcekeys.p25(COUNTY, 101), sourcekeys.p25("mrrs", 9001)], 8.0)
        assert wait(lambda: wanted_file(run_dir)["tgs"] == {"mrrs": [9001], "westchester": [101]}, 3.0)
        assert [p.name for p in run_dir.iterdir() if p.name.endswith(".tmp")] == []     # (mkstemp + os.replace)
        w.set([], 8.0)
        assert wait(lambda: wanted_file(run_dir)["tgs"] == {}, 3.0)
    finally:
        rx.stop()
    assert wanted_file(run_dir)["tgs"] == {} and not (run_dir / livep25.SOCK).exists()


# -- R2: the gate ---------------------------------------------------------------------------------------------------------

ALL = [sourcekeys.p25(COUNTY, t) for t in (101, 102, 103)] + [sourcekeys.p25("mrrs", t) for t in (9001, 9002, 9003, 9004)]


def test_only_recorded_unencrypted_talkgroups_of_live_and_per_tx_systems_are_ever_wanted(run_dir):
    p = prefs()
    p.set(102, record=False)                                           # a county talkgroup with Record off
    rx, ln, w, mono, wall = rig(run_dir, want=ALL + ["fm:FG1", "p25:other:5"], p=p)
    # 103 encrypted; 9002 tier off; 9003 encrypted (activity); 9004 text records; another system: not ours
    assert rx.wanted_now()[0] == {"westchester": [101], "mrrs": [9001, 9004]}
    for key in (sourcekeys.p25(COUNTY, 103), sourcekeys.p25("mrrs", 9002), sourcekeys.p25("mrrs", 9003)):
        assert not livep25.recorded(p, *sourcekeys.parse(key))
    p.set_tier(9004, "off", "mrrs")                                    # switched off: gone within PREF_TTL_S
    mono.t += livep25.PREF_TTL_S + 0.1
    assert rx.wanted_now()[0] == {"westchester": [101], "mrrs": [9001]}
    # live off, or per_tx not on, for a system: none of its talkgroups
    for sys_ in ([SystemLive(COUNTY, "westchester", "off", "on"), SYSTEMS[1]],
                 [SystemLive(COUNTY, "westchester", "on", "log"), SYSTEMS[1]]):
        rx2, *_ = rig(run_dir, want=ALL, systems=sys_, p=p)
        assert rx2.wanted_now()[0] == {"mrrs": [9001]}
    # a gated talkgroup's datagrams (trunk-recorder can't send them, but if it did) are never streamed
    feed(rx, [d_start(tg=102), *blocks(A_HI | 1, voice(4000)), d_start(sid=A_HI | 2, tg=9002, system="mrrs"),
              *blocks(A_HI | 2, voice(4000))])
    assert ln._streams == {} and rx.counts["unwanted"] == 2


def test_the_countys_trunk_recorder_name_maps_to_the_keys_system(run_dir):
    systems = [SystemLive(COUNTY, "county-tr", "on", "on")]
    rx, ln, w, *_ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)], systems=systems)
    assert rx.wanted_now()[0] == {"county-tr": [101]}                  # the file in trunk-recorder's names
    feed(rx, [d_start(system="county-tr"), *blocks(A_HI | 1, voice(4000))])
    [s] = ln._streams.values()
    assert (s.meta["key"], s.meta["system"], s.meta["talkgroup"]) == ("p25:westchester:101", COUNTY, 101)


def test_make_needs_live_and_per_tx_on_and_reads_the_countys_short_name(tmp_path):
    from sizeup.radio.systems import P25System
    (tmp_path / "config.json").write_text(json.dumps({"sizeup": {"live": "on", "per_tx": "log"},
                                                      "systems": [{"shortName": "county-tr"}]}))
    other = P25System("mrrs", "MRRS", "MRRS", "", "", (), (), live="on", per_tx="off")
    assert livep25.make(tmp_path, [other], prefs()) is None             # nothing to stream: no receiver at all
    (tmp_path / "config.json").write_text(json.dumps({"sizeup": {"live": "on", "per_tx": "on"},
                                                      "systems": [{"shortName": "county-tr"}]}))
    rx = livep25.make(tmp_path, [other], prefs(), run_dir=tmp_path / "run")
    assert rx is not None and rx.by_tr == {"county-tr": SystemLive(COUNTY, "county-tr", "on", "on")}
    assert str(livep25.make(tmp_path, [other], prefs()).dir) == trunkrecd.LIVE_DIR


# -- streams ----------------------------------------------------------------------------------------------------------

def test_a_transmission_from_its_start_has_no_pre_roll_and_its_parts_id(run_dir):
    rx, ln, w, *_ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    x = voice(6000)
    feed(rx, [d_start(k=2, emergency=1), *blocks(A_HI | 1, x)])
    [(sid, s)] = ln._streams.items()
    assert sid == f"{STEM}-t2" == trlive.decode(d_start(k=2)).sid and livep25.SID.fullmatch(sid)
    assert s.meta == {"sid": sid, "kind": "p25", "key": "p25:westchester:101", "source": "p25:westchester:101",
                      "system": COUNTY, "channel": "Fire A", "talkgroup": 101, "start": T0_MS / 1000,
                      "provisional": False, "emergency": True}
    docs = sent(ln, sid)
    assert [d["seq"] for d in docs] == list(range(len(docs)))
    assert docs[0]["t0"] == round(T0_MS / 1000, 3)                     # chunk 0 at the start, offset 0
    assert all(d["codec"] == "mulaw8k" and len(d["data"]) * 1000 // 8000 == d["ms"] <= 250 for d in docs)
    assert sum(len(d["data"]) for d in docs) == 6000
    assert [round(d["t0"] - T0_MS / 1000, 3) for d in docs] == [0.0, 0.18, 0.36, 0.54, 0.72]
    y = mulaw_decode(b"".join(d["data"] for d in docs))
    assert 0.03 < float(np.sqrt(np.mean(y ** 2))) < 0.5                # the AGC: a steady level, never silence


@pytest.mark.parametrize("codec,size", [("mulaw8k", 6000), ("pcm16_8k", 12000)])
def test_p25_chunks_take_the_codec_from_the_hubs_caps_fixed_per_stream(run_dir, codec, size):
    rx, ln, w, *_ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    box = [codec]
    rx.codec = lambda: box[0]
    feed(rx, [d_start(k=2), *blocks(A_HI | 1, voice(3000))])
    box[0] = "mulaw8k" if codec == "pcm16_8k" else "pcm16_8k"          # the caps change mid-stream: no effect
    feed(rx, [*blocks(A_HI | 1, voice(3000), at=3000)])
    [(sid, _s)] = ln._streams.items()
    docs = sent(ln, sid)
    assert docs and {d["codec"] for d in docs} == {codec}
    assert sum(len(d["data"]) for d in docs) == size
    if codec == "pcm16_8k":
        from tests import contracts as k
        assert all(len(d["data"]) * 1000 // 16000 == d["ms"] for d in docs)


def test_a_want_added_mid_transmission_starts_at_its_offset(run_dir):
    rx, ln, w, *_ = rig(run_dir, want=[sourcekeys.p25("mrrs", 9001)])
    feed(rx, [d_start(tg=9001, system="mrrs", offset=6000), *blocks(A_HI | 1, voice(4000), at=6000)])
    [(sid, _s)] = ln._streams.items()
    docs = sent(ln, sid)
    assert docs[0]["seq"] == 0 and docs[0]["t0"] == round(T0_MS / 1000 + 6000 / 8000, 3)


def test_a_kerchunk_or_a_silent_stream_is_never_announced(run_dir):
    rx, ln, w, *_ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    feed(rx, [d_start(sid=A_HI | 1), d_audio(A_HI | 1, 0, voice(800)), d_end(A_HI | 1, 800)])           # 100 ms
    feed(rx, [d_start(sid=A_HI | 2), *blocks(A_HI | 2, np.zeros(16000, "<i2")), d_end(A_HI | 2, 16000)])  # 2 s of none
    feed(rx, [d_start(sid=A_HI | 3, k=1), *blocks(A_HI | 3, np.full(8000, 40, "<i2")), d_end(A_HI | 3, 8000)])  # -58 dBFS
    assert ln._streams == {} and rx.counts["never_announced"] == 3 and rx.counts["announced"] == 0
    # silence then voice: announced once ANNOUNCE_S of voice came, with what came before it (HOLD_S at most)
    x = np.concatenate([np.zeros(2880, "<i2"), voice(800)])
    feed(rx, [d_start(sid=A_HI | 4, k=2), *blocks(A_HI | 4, x)])
    assert ln._streams == {}                                           # 100 ms of voice: not yet
    feed(rx, [d_audio(A_HI | 4, len(x), voice(1440))])
    [(sid, _s)] = ln._streams.items()
    docs = sent(ln, sid)
    assert docs[0]["t0"] == round(T0_MS / 1000, 3) and sum(len(d["data"]) for d in docs) == len(x) + 1440
    # 1.6 s of silence first: only the last HOLD_S of it goes
    x = np.concatenate([np.zeros(12960, "<i2"), voice(1440)])
    feed(rx, [d_start(sid=A_HI | 5, k=3), *blocks(A_HI | 5, x)])
    docs = sent(ln, f"{STEM}-t3")
    assert docs[0]["t0"] == round(T0_MS / 1000 + (len(x) - 8000) / 8000, 3)
    assert sum(len(d["data"]) for d in docs) == 8000 and rx.counts["announced"] == 2


def test_ends_closed_then_lost_encrypted_dropped_ignored_lost(run_dir):
    keys = [sourcekeys.p25(COUNTY, 101)]
    rx, ln, w, *_ = rig(run_dir, want=keys)
    feed(rx, [d_start(sid=A_HI | 1), *blocks(A_HI | 1, voice(4000)), d_end(A_HI | 1, 4000, 0)])
    feed(rx, [d_start(sid=A_HI | 2, k=1), *blocks(A_HI | 2, voice(4000)), d_end(A_HI | 2, 4200, 1)])   # encrypted
    feed(rx, [d_start(sid=A_HI | 3, k=2), *blocks(A_HI | 3, voice(4000)), d_end(A_HI | 3, 4000, 2)])   # ignored
    s1, s2, s3 = (ln._streams[f"{STEM}-t{k}"] for k in range(3))
    assert "closed" not in s2.meta and s2.end == {"outcome": "dropped", "clips": []}     # never a clip
    assert "closed" not in s3.meta and s3.end == {"outcome": "lost", "clips": []}
    assert rx.counts["gaps"] == 0                                      # 4200 > 4000 sent: not a gap
    # normal: closed now, its end (no hand-off yet, PR 3) only once a post has carried `closed` on its own
    assert s1.meta.get("closed") is True and s1.end is None
    rx.sweep()
    assert s1.end is None                                              # not posted yet: never lost before `closed` went
    c = FakeClient()
    assert ln.send_once(c) and [x.get("closed") for x in c.bodies[0]["streams"]] == [True, None, None]
    assert "end" not in c.bodies[0]["streams"][0]                      # closed alone, never with its end
    rx.mono.t += livep25.CLOSE_LOST_S - 0.1
    rx.sweep()
    assert s1.end is None
    rx.mono.t += 0.2
    rx.sweep()
    assert s1.end == {"outcome": "lost", "clips": []} and ln.send_once(c)
    assert c.bodies[1]["streams"][0]["end"] == {"outcome": "lost", "clips": []}
    assert rx.ends["normal"] == rx.ends["encrypted"] == rx.ends["ignored"] == 1
    assert rx.outcomes == {"clip": 0, "lost": 2, "dropped": 1, "cut": 0}
    # a hook (PR 3) that takes the end: held, then lost after the hub's hold if it never comes
    rx.on_closed = lambda sid, info: True
    feed(rx, [d_start(sid=A_HI | 4, k=3), *blocks(A_HI | 4, voice(4000)), d_end(A_HI | 4, 4000, 0)])
    s4 = ln._streams[f"{STEM}-t3"]
    assert s4.meta.get("closed") is True and s4.end is None
    rx.mono.t += livep25.CLOSED_HOLD_S + 1
    rx.sweep()
    assert s4.end == {"outcome": "lost", "clips": []} and rx.counts["closed_lost"] == 1


def test_a_want_gone_mid_stream_or_a_lost_end_datagram_ends_it_lost(run_dir):
    rx, ln, w, mono, _ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101), sourcekeys.p25(COUNTY, 102)])
    feed(rx, [d_start(sid=A_HI | 1), *blocks(A_HI | 1, voice(4000))])
    feed(rx, [d_start(sid=A_HI | 2, tg=102, stem=STEM.replace("101-", "102-")), *blocks(A_HI | 2, voice(4000))])
    w.set([sourcekeys.p25(COUNTY, 102)], 8.0)
    feed(rx, blocks(A_HI | 1, voice(1440), at=4000))
    s1 = ln._streams[f"{STEM}-t0"]
    assert s1.end == {"outcome": "lost", "clips": []} and rx.ends["unwanted"] == 1
    feed(rx, [d_end(A_HI | 1, 5440, 2)])                               # trunk-recorder's own end: nothing more
    assert rx.outcomes["lost"] == 1
    mono.t += livep25.IDLE_S + 1
    rx.sweep()                                                         # 102's end datagram never came
    assert ln._streams[STEM.replace("101-", "102-") + "-t0"].end["outcome"] == "lost" and rx.ends["idle"] == 1


def test_two_trunk_recorders_interleaved_stay_separate(run_dir):
    rx, ln, w, *_ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101), sourcekeys.p25("mrrs", 9001)])
    mstem = "9001-1790954732.100_770181250.1-call_7"
    a, b = A_HI | 1, B_HI | 1                                          # both processes count from 1
    xa, xb = voice(5760), voice(5760, amp=9000)
    dgs = [d_start(sid=a), d_start(sid=b, tg=9001, system="mrrs", stem=mstem, ms=T0_MS + 130)]
    for pa, pb in zip(blocks(a, xa), blocks(b, xb)):
        dgs += [pa, pb]
    feed(rx, dgs + [d_end(b, 5760), d_end(a, 5760, 2)])
    sa, sb = ln._streams[f"{STEM}-t0"], ln._streams[f"{mstem}-t0"]
    assert (sa.meta["key"], sb.meta["key"]) == ("p25:westchester:101", "p25:mrrs:9001")
    assert [d["seq"] for _t, d in sa.q] == [0, 1, 2, 3] == [d["seq"] for _t, d in sb.q]
    assert sb.meta.get("closed") and "closed" not in sa.meta and rx.counts["orphans"] == rx.counts["gaps"] == 0


def test_a_real_p25_post_validates_against_the_contract(run_dir):
    from tests import contracts as k
    rx, ln, w, *_ = rig(run_dir, want=[sourcekeys.p25("mrrs", 9001)])
    feed(rx, [d_start(tg=9001, system="mrrs", emergency=1), *blocks(A_HI | 1, voice(4000))])
    c = FakeClient()
    assert ln.send_once(c)
    feed(rx, [*blocks(A_HI | 1, voice(1000), at=4000), d_end(A_HI | 1, 5000)])
    assert ln.send_once(c)
    rx.mono.t += livep25.CLOSE_LOST_S + 0.1
    rx.sweep()
    assert ln.send_once(c)
    for body in c.bodies:
        assert k.errors("station-live", body) == [] and k.undeclared("station-live", body) == []
    first, last, end = (b["streams"][0] for b in c.bodies)
    assert first["kind"] == "p25" and first["emergency"] is True and first["talkgroup"] == 9001
    assert last["closed"] is True and "end" not in last
    assert base64.b64decode(last["chunks"][-1]["data"]) and last["chunks"][-1]["ms"] == 125
    assert end["chunks"] == [] and end["end"] == {"outcome": "lost", "clips": []}


# -- the socket and the reader thread ---------------------------------------------------------------------------------

def client() -> socket.socket:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 16)     # (macOS: a datagram over 2 KB needs it)
    return s


def test_a_bad_datagram_never_stops_the_reader(run_dir):
    rx, ln, w, *_ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    (run_dir / livep25.SOCK).write_text("stale")                       # a crashed process's: removed at the bind
    rx.start()
    try:
        c, path = client(), str(run_dir / livep25.SOCK)
        for bad in (b"", b"nope", d_start()[:-3], b"XXXX" + d_start()[4:], d_end(A_HI | 9, 1, reason=9)):
            c.sendto(bad, path)
        boom = {"n": 0}
        real = ln.admit

        def admit(meta):                                               # one failure inside the handling itself
            boom["n"] += 1
            if boom["n"] == 1:
                raise RuntimeError("a sink in a bad way")
            return real(meta)
        ln.admit = admit
        for d in [d_start(sid=A_HI | 1), *blocks(A_HI | 1, voice(4000)),
                  d_start(sid=A_HI | 2, k=1), *blocks(A_HI | 2, voice(4000)), d_end(A_HI | 2, 4000)]:
            c.sendto(d, path)
        assert wait(lambda: f"{STEM}-t1" in ln._streams and ln._streams[f"{STEM}-t1"].meta.get("closed"), 5.0)
        assert rx.counts["bad"] == 5 and rx.counts["errors"] == 1 and all(t.is_alive() for t in rx._threads)
        st = rx.stats()      # (the stream whose admit raised is announced at its next datagram)
        assert st["datagrams"] == 5 + 4 + 5 and st["announced"] == 2 and st["ends"]["normal"] == 1
    finally:
        rx.stop()


def test_a_socket_file_removed_under_it_is_bound_again(run_dir):
    rx, ln, w, *_ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    rx.start()
    try:
        (run_dir / livep25.SOCK).unlink()
        assert wait(lambda: (run_dir / livep25.SOCK).exists(), 3.0)
        c = client()
        for d in [d_start(), *blocks(A_HI | 1, voice(4000))]:
            c.sendto(d, str(run_dir / livep25.SOCK))
        assert wait(lambda: rx.counts["announced"] == 1, 3.0)
    finally:
        rx.stop()


# -- the recording path: the same with the receiver on or off -------------------------------------------------------

def _wav_pcm(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2")


def _ingest_run(base: Path, at: float, live_dir: Path | None):
    """Three transmissions of one MRRS call, handed on as parts (per_tx on), then the call's JSON; with live_dir, a
    receiver gets every transmission's datagrams over its socket meanwhile. (rows as made, live sids)"""
    from sizeup.radio.p25 import PARTS_DIR, split_call
    from tests.test_p25_per_tx import THREE, ingest, three
    from tests.test_p25_systems import PD
    from tests.test_p25_transmissions import day, tdma_call
    d = day(base)
    ing, parts, calls = ingest(base, "on")
    stem, starts = three(base, at)
    sids = []
    rx = None
    if live_dir is not None:
        systems = [SystemLive("mrrs", "mrrs", "on", "on")]
        rx, ln, w, *_ = rig(live_dir, want=[sourcekeys.p25("mrrs", PD)], systems=systems,
                            p=TalkgroupPrefs({}, set(), others={"mrrs": {PD: {"name": "PD", "encrypted": False,
                                                                              "tier": "record"}}}))
        rx.start()
        c = client()
        for k, (t, (_src, sec, _gap)) in enumerate(zip(starts, THREE)):
            pcm = _wav_pcm(base / PARTS_DIR / f"{stem}-t{k}.wav")
            sid = A_HI | (k + 1)
            for dg in [d_start(sid=sid, tg=PD, k=k, ms=int(round(t * 1000)), system="mrrs", stem=stem),
                       *blocks(sid, pcm), d_end(sid, len(pcm))]:
                c.sendto(dg, str(live_dir / livep25.SOCK))
        assert wait(lambda: rx.ends["normal"] == 3, 5.0)
        sids = sorted(ln._streams)
    try:
        ing.poll()
        tdma_call(d, stem, THREE, start=at)
        ing.poll()
    finally:
        if rx is not None:
            rx.stop()
    pieces = [split_call(p)[0] for p in parts]
    rows = [(p.id, p.turn, round(p.start, 3), round(p.end, 3), p.pairs, np.asarray(p.audio).tobytes()) for p in pieces]
    return rows, [c.id for c in calls], sorted(x.name for x in (base / PARTS_DIR).iterdir()), sids


def test_the_recordings_are_the_same_with_the_receiver_on_or_off(tmp_path, run_dir):
    at = time.time() - 10
    off = _ingest_run(tmp_path / "off", at, None)
    on = _ingest_run(tmp_path / "on", at, run_dir)
    assert off[:3] == on[:3] and len(off[0]) == 3                   # the same rows, ids, audio; the parts all taken
    assert on[3] == [r[0] for r in off[0]]                            # each live stream's sid is its part's id
    import ast
    tree = ast.parse((ROOT / "sizeup" / "radio" / "livep25.py").read_text())
    mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | {
        a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not {m for m in mods if m and ("p25" in m.split(".")[-1] or m.endswith(".app"))}   # no coupling to the ingest


# -- the hub link: the receiver runs while the link does --------------------------------------------------------------

def test_the_hub_link_wires_starts_and_stops_the_receiver(tmp_path, run_dir):
    from sizeup.app import make_app
    from sizeup.cloud.station import StationLink
    from tests.test_cloud import free_port, station_cfg
    from tests.test_link_robustness import FakeHub
    app = make_app(station_cfg(tmp_path, f"http://127.0.0.1:{free_port()}"))
    assert app.live_p25 is None                                        # not the station's service: no receiver
    p = prefs()
    app.live_p25 = rx = LiveP25(run_dir, SYSTEMS, lambda s, tg: livep25.recorded(p, s, tg), log=lambda m: None)
    link = StationLink(app, app.link.cfg, log=lambda m: None, outbox=app.link.outbox)
    link._client = link.live_lane._client = FakeHub().client
    assert rx.sink is link.live_lane and rx.want is link.live_want and link.live_want.on_change == rx.poke
    link.start()
    try:
        assert (run_dir / livep25.SOCK).exists() and wanted_file(run_dir)["tgs"] == {}
        assert link.live_stats()["p25"]["systems"] == ["mrrs", COUNTY]
    finally:
        link.stop()
        app.link.stop()
    assert rx.sink is None and not (run_dir / livep25.SOCK).exists() and wanted_file(run_dir)["tgs"] == {}


# -- review fixes ---------------------------------------------------------------------------------------------------------

def test_the_gate_holds_by_itself_encrypted_unlisted_and_the_leases_own_until(run_dir):
    p = prefs()
    p.set(103, record=True)                                            # an encrypted county talkgroup, Record forced on
    assert p.record(103) and not livep25.recorded(p, COUNTY, 103)
    assert p.record(9999, "mrrs") and not livep25.recorded(p, "mrrs", 9999)   # not in its file: never (as CallIngest)
    rx, ln, w, mono, wall = rig(run_dir, p=p)
    w.set([sourcekeys.p25(COUNTY, 103), sourcekeys.p25("mrrs", 9999), sourcekeys.p25(COUNTY, 101)], 5.5)
    assert rx.write_wanted() and wanted_file(run_dir) == {"until": round(wall.t + 5.5, 3), "tgs": {"westchester": [101]}}


def test_a_lost_datagram_skips_a_seq_number_so_the_player_sees_the_gap(run_dir):
    rx, ln, w, *_ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    x = voice(5760)
    b = blocks(A_HI | 1, x)
    feed(rx, [d_start(), b[0], b[1], b[3]])                           # the third block's datagram lost
    docs = sent(ln, f"{STEM}-t0")
    assert [d["seq"] for d in docs] == [0, 1, 3] and rx.counts["gaps"] == 1
    assert [round(d["t0"] - T0_MS / 1000, 2) for d in docs] == [0.0, 0.18, 0.54]


def test_only_8_khz_is_streamed_and_a_transmission_streamed_again_gets_its_own_sid(run_dir):
    rx, ln, w, *_ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    feed(rx, [d_start(sid=A_HI | 1, rate=16000), *blocks(A_HI | 1, voice(8000))])
    assert ln._streams == {} and rx.counts["other_rate"] == 1
    # its want gone and back mid-way: trunk-recorder's second stream of the same transmission (the same stem and k)
    feed(rx, [d_start(sid=A_HI | 2), *blocks(A_HI | 2, voice(4320)), d_end(A_HI | 2, 4320, 2)])
    feed(rx, [d_start(sid=A_HI | 3, offset=8000), *blocks(A_HI | 3, voice(4320), at=8000)])
    first, again = ln._streams[f"{STEM}-t0"], ln._streams[f"{STEM}-t0.2"]
    assert first.end == {"outcome": "lost", "clips": []} and again.end is None      # the first's end still to post
    assert livep25.SID.fullmatch(f"{STEM}-t0.2")


def _lines(got: list) -> list[dict]:
    return [json.loads(x) for x in b"".join(got).splitlines() if x.strip()]


def test_through_the_real_hub_a_transmission_heard_live_is_heard_whole_never_replayed(run_dir):
    """#1045 review F1: `closed` goes in a post of its own, the lost end only after it. The hub's GET then ends with
    {"closed": true} (never `lost`), so the player's stream is done with no gap, heard whole, and its clip (id = sid)
    counts as heard: nothing of it plays again. An end in the same post as `closed` (the old way) gives the GET `lost`:
    a gap, its clip resumed 0.5 s back."""
    import threading
    from sizeup.cloud.liveaudio import Relay, Want
    from tests.test_live_player import run as node
    r = Relay(Want(clock=time.time), clock=time.time, log=lambda m: None)
    r.want.heartbeat("tab-a", "who:a@x", ["p25:westchester:101"], True)
    rx, ln, w, mono, _ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])

    class Hub:
        def request(self, method, path, body=None, timeout=None, **kw):
            return r.ingest(json.loads(json.dumps(body)), "")
    hub, ms = Hub(), int(time.time() * 1000) - 3000

    def heard(sid: str, stem: str, sid_n: int, together: bool) -> tuple[list, dict]:
        x = voice(8640)
        feed(rx, [d_start(sid=sid_n, ms=ms, stem=stem), *blocks(sid_n, x[:4320])])
        assert ln.send_once(hub)
        got: list = []
        t = threading.Thread(target=lambda: got.extend(r.listen(sid, 0, wait=True, max_s=10)))
        t.start()
        time.sleep(0.2)
        feed(rx, [*blocks(sid_n, x[4320:], at=4320), d_end(sid_n, len(x))])
        if together:                                                   # the old way: closed and lost in one post
            ln.end(sid, {"outcome": "lost", "clips": []})
            rx._closed.pop(sid, None)
        assert ln.send_once(hub)
        time.sleep(0.3)                                                # (real time: the hub's GET wakes; CLOSE_LOST_S is 1.5 s)
        mono.t += livep25.CLOSE_LOST_S + 0.1
        rx.sweep()
        ln.send_once(hub)
        t.join(5)
        assert not t.is_alive()
        [row] = [s for s in r.state()["streams"] if s["sid"] == sid]
        return _lines(got), row

    lines, row = heard(f"{STEM}-t0", STEM, A_HI | 1, together=False)
    seqs = [m["seq"] for m in lines if "seq" in m]
    assert seqs == list(range(len(seqs))) == [0, 1, 2, 3, 4, 5] and lines[-1] == {"closed": True}
    assert not any("end" in m for m in lines)
    assert row["closed"] is True and row["ended"] == {"outcome": "lost", "clips": []}
    stem2 = STEM.replace("call_4", "call_5")
    old, row2 = heard(f"{stem2}-t0", stem2, A_HI | 2, together=True)
    # closed and lost in one post (the old way): the hub still answers closed (#1056 R1: a closed stream that ends lost
    # is complete), so even then it is heard whole
    assert old[-1] == {"closed": True} and not any("end" in m for m in old) and row2["closed"] is True

    def player(lines: list, row: dict) -> dict:
        """The player's L as its LiveSink leaves it (live-player.js ended): a seq jump is a gap, an end `lost` in the
        answer a gap too, an answer that ended at `closed` (its end from the push) done."""
        seqs = [m["seq"] for m in lines if "seq" in m]
        end = next((m["end"] for m in lines if "end" in m), None)
        lost = bool(end and end["outcome"] == "lost")
        return {"sid": row["sid"], "closed": bool(row.get("closed")), "done": not lost, "played": 1.08,
                "gap": lost or seqs != list(range(len(seqs)))}
    got = node(f"""const Ls = {json.dumps([player(lines, row), player(old, row2)])};
        const R = {json.dumps([row, row2])};
        out(Ls.map((L, i) => {{
          const losts = [{{ sid: L.sid, source: R[i].source, start: R[i].start, played: L.played, whole: C.heardWhole(L) }}];
          const clip = {{ id: L.sid, source: R[i].source, start: R[i].start }};
          return [C.heardWhole(L), C.lostHeard(clip, losts), C.lostAt(clip, losts)];
        }}));""")
    assert got[0][:2] == [True, True]                                  # heard whole: its clip never plays again
    assert got[1][:2] == [True, True]                                  # (the old way too: never its tail twice)


def test_the_state_post_with_the_receiver_built_is_the_contracts(tmp_path, run_dir):
    from sizeup.app import make_app
    from sizeup.cloud.station import StationLink
    from tests import contracts as k
    from tests.test_cloud import free_port, station_cfg
    app = make_app(station_cfg(tmp_path, f"http://127.0.0.1:{free_port()}"))
    p = prefs()
    app.live_p25 = LiveP25(run_dir, SYSTEMS, lambda s, tg: livep25.recorded(p, s, tg), log=lambda m: None)
    link = StationLink(app, app.link.cfg, log=lambda m: None, outbox=app.link.outbox)
    try:
        app.live_p25.feed(b"nope")
        la = link.status(talkgroups=False)["live_audio"]
        assert la["p25"]["bad"] == 1 and la["p25"]["systems"] == ["mrrs", COUNTY]
        post = dict(k.vectors("station-state", "valid"))["with-status-plain.json"]
        post["status"]["live_audio"] = json.loads(json.dumps(la))
        assert k.errors("station-state", post) == [] and k.undeclared("station-state", post) == []
    finally:
        link.stop()
        app.link.stop()


def test_stop_ends_a_complete_closed_stream_lost_in_the_same_post_as_closed(run_dir):
    rx, ln, w, *_ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    feed(rx, [d_start(sid=A_HI | 1), *blocks(A_HI | 1, voice(4000)), d_end(A_HI | 1, 4000, 0)])
    assert ln._streams[f"{STEM}-t0"].meta.get("closed") is True
    rx.stop()                                                          # complete audio: closed + lost together is right
    c = FakeClient()
    assert ln.send_once(c)
    [s] = c.bodies[0]["streams"]
    assert s["closed"] is True and s["end"] == {"outcome": "lost", "clips": []} and s["chunks"]
