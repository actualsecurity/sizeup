"""Live audio for P25 (#1036 PR 3): the clip hand-off. A P25 live stream (sizeup/radio/livep25.py) ends with the clip
its transmission became (ClipHandoff: LiveP25.on_closed and closed_ended, fed by App._call / _call_system from the
ingest's pieces), `dropped` when nothing of it was kept, `lost` when nothing came in time; a stream the lane already
broke (close() False) is lost and never handed off. Datagrams as the patch writes them (tests/test_livep25.py);
invented talkgroups, stems and radio IDs."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from sizeup import sourcekeys
from sizeup.cloud.livelane import STREAM_CHUNKS, LiveLane, LiveWant
from sizeup.radio import livep25
from sizeup.radio.livep25 import ClipHandoff, LiveP25, SystemLive, clip_marks
from sizeup.radio.p25 import Call, CallIngest, Turn, read_wav_16k, split_call
from sizeup.talkgroups import TalkgroupPrefs
from tests.test_app import wait
from tests.test_live_audio import FakeClient
from tests.test_livep25 import A_HI, COUNTY, STEM, T0_MS, Clock, blocks, d_audio, d_end, d_start, feed, rig, voice
from tests.test_livep25 import run_dir  # noqa: F401 (fixture)
from tests.test_p25_per_tx import THREE, ingest, stem_of, three, write_part
from tests.test_p25_systems import PD, rows, two  # noqa: F401 (fixture)
from tests.test_p25_transmissions import A, B, C, LABELS, day, tdma_call

R16 = 16000


def live(app, run_dir, want) -> tuple[LiveP25, LiveLane, Clock, FakeClient]:
    """The station's receiver, lane and hand-off on the app, as make() and the hub link wire them."""
    mono = Clock(100.0)
    w = LiveWant(clock=mono)
    w.set(list(want), 60.0)
    ln = LiveLane(lambda t: None, lambda: "st-north", w, enabled=lambda: True, log=lambda m: None, clock=mono)
    systems = [SystemLive(app.tg.county, "westchester", "on", "on"), SystemLive("mrrs", "mrrs", "on", "on")]
    rx = LiveP25(run_dir, systems, lambda s, tg: livep25.recorded(app.tg, s, tg), log=lambda m: None, mono=mono)
    rx.sink, rx.want = ln, w
    app.live_p25, app.live_p25_clips = rx, ClipHandoff(rx)
    return rx, ln, mono, FakeClient()


def stream(rx, ln, c, n: int, stem: str, k: int, start: float, secs: float, *, tg=PD, system="mrrs", end=True,
           reason=0, x=None) -> str:
    """Transmission k of `stem` streamed as trunk-recorder sends it (posted as it goes), then its end datagram."""
    sid = A_HI | n
    x = voice(int(round(secs * 8000))) if x is None else x
    feed(rx, [d_start(sid=sid, tg=tg, k=k, ms=int(round(start * 1000)), system=system, stem=stem)])
    for i in range(0, len(x), 1440 * 4):
        feed(rx, blocks(sid, x[i:i + 1440 * 4], at=i))
        ln.send_once(c)
    if end:
        feed(rx, [d_end(sid, len(x), reason)])
    return f"{stem}-t{k}"


def end_of(ln, sid):
    return ln._streams[sid].end


def clip(cid, off, dur):
    return {"outcome": "clip", "clips": [{"id": cid, "offset_s": off, "dur_s": dur}]}


def valid(c: FakeClient) -> list[dict]:
    from tests import contracts as k
    assert c.bodies
    for body in c.bodies:
        assert k.errors("station-live", body) == [] and k.undeclared("station-live", body) == []
    return [s["end"] for b in c.bodies for s in b["streams"] if "end" in s]


# -- per_tx on: each transmission's part, id == sid --------------------------------------------------------------------

def test_per_tx_on_each_stream_ends_with_its_part_id_offset_0_even_a_part_read_before_its_end(two, tmp_path, run_dir):
    app, _said, _logs = two
    rt = app.systems["mrrs"]
    rx, ln, mono, c = live(app, run_dir, [sourcekeys.p25("mrrs", PD)])
    base = tmp_path / "in"
    d = day(base)
    ing = CallIngest(base, LABELS, on_call=lambda x: app._call_system(rt, x)).prime()
    ing.per_tx, ing.on_part = "on", (lambda x: app._part_system(rt, x))
    at = time.time() - 30
    stem, starts = three(base, at, upto=2)
    sids = [stream(rx, ln, c, k + 1, stem, k, starts[k], THREE[k][1]) for k in range(2)]
    assert [ln._streams[s].meta.get("closed") for s in sids] == [True, True] and len(rx._closed) == 2
    assert all(end_of(ln, s) is None for s in sids)                    # held for the hand-off, not lost
    ing.poll()                                                         # the two parts: their rows, their streams' ends
    assert [end_of(ln, s) for s in sids] == [clip(sids[0], 0.0, 2.0), clip(sids[1], 0.0, 1.4)]
    assert rx._closed == {} and app.live_p25_clips._waiting == {}
    # the third's part read before its end datagram (the reader behind): kept, and its end goes as it closes
    sid3 = stream(rx, ln, c, 3, stem, 2, starts[2], THREE[2][1], end=False)
    write_part(base, stem, 2, C, starts[2], THREE[2][1])
    ing.poll()
    assert end_of(ln, sid3) is None and (rt.system.name, stem, 2) in app.live_p25_clips._marks
    feed(rx, [d_end(A_HI | 3, int(THREE[2][1] * 8000))])
    assert end_of(ln, sid3) == clip(sid3, 0.0, 1.8) and rx._closed == {}
    assert app.live_p25_clips.counts["early"] == 1
    tdma_call(d, stem, THREE, start=at)                                # the call's end: nothing more for any of them
    ing.poll()
    assert wait(lambda: all(rows(app).get(s, {}).get("status") == "done" for s in sids + [sid3]))
    ln.send_once(c)
    assert valid(c) == [clip(sids[0], 0.0, 2.0), clip(sids[1], 0.0, 1.4), clip(sid3, 0.0, 1.8)]
    assert rx.outcomes == {"clip": 3, "lost": 0, "dropped": 0, "cut": 0}
    last = [s for b in c.bodies for s in b["streams"] if s["sid"] == sid3][-1]
    assert last["closed"] is True and last["end"]["outcome"] == "clip"   # (its end with `closed`: a clip, never lost)


def test_a_held_silent_key_up_joined_to_the_next_part_puts_that_stream_after_it(tmp_path, run_dir):
    p = TalkgroupPrefs({}, set(), others={"mrrs": {PD: {"name": "PD", "encrypted": False, "tier": "record"}}})
    rx, ln, w, mono, _ = rig(run_dir, want=[sourcekeys.p25("mrrs", PD)], p=p)
    h = ClipHandoff(rx)
    c = FakeClient()
    base = tmp_path / "in"
    d = day(base)
    ing, parts, calls = ingest(base, "on", took=lambda x: (h.call("mrrs", x, split_call(x)), True)[1])
    at = time.time() - 10
    stem = stem_of(PD, at, 9)
    s0 = stream(rx, ln, c, 1, stem, 0, at, 2.0)
    s2 = stream(rx, ln, c, 3, stem, 2, at + 3.2, 1.8)
    write_part(base, stem, 0, A, at, 2.0)
    write_part(base, stem, 1, -1, at + 2.5, 0.2, silent=True)
    write_part(base, stem, 2, C, at + 3.2, 1.8)
    ing.poll()
    assert [p.part_tx for p in parts] == [(0,), (1, 2)] and parts[1].part_lens == (0.2, 1.8)
    assert end_of(ln, s0) == clip(s0, 0.0, 2.0)
    assert end_of(ln, s2) == clip(s2, -0.2, 2.0)                       # the key-up's 0.2 s first in its clip
    # its last key-up (no ID, nothing said) dropped at the call's end: had it streamed, it ends dropped
    feed(rx, [d_start(sid=A_HI | 4, k=3, ms=int((at + 5.5) * 1000), system="mrrs", tg=PD, stem=stem),
              *blocks(A_HI | 4, voice(1600)), d_end(A_HI | 4, 1600)])
    write_part(base, stem, 3, -1, at + 5.5, 0.2, silent=True)
    ing.poll()
    assert len(parts) == 2 and end_of(ln, f"{stem}-t3") is None       # held: joined to a next part, if one comes
    tdma_call(d, stem, [(A, 2.0, 0.5), (-1, 0.2, 0.5), (C, 1.8, 0.5), (-1, 0.2, 0.0)], start=at, silent=(1, 3))
    ing.poll()
    h.call("mrrs", calls[0], [])
    assert calls[0].parts == {0, 1, 2, 3} and end_of(ln, f"{stem}-t3") == {"outcome": "dropped", "clips": []}
    ln.send_once(c)
    valid(c)


# -- per_tx log / off: the call's rows at its end ----------------------------------------------------------------------

def test_per_tx_log_the_calls_rows_give_each_stream_its_clip_and_its_offset_within_it(two, tmp_path, run_dir):
    app, _said, _logs = two
    rx, ln, mono, c = live(app, run_dir, [sourcekeys.p25(app.tg.county, 307)])
    base = tmp_path / "in"
    d = day(base, "westchester")
    ing = CallIngest(base, {307: "Fire/EMS 15", 301: "60 Control"}, on_call=app._call).prime()
    ing.per_tx, ing.on_part = "log", app._part
    at = time.time() - 30
    # a silent key-up with no ID (never streamed: never announced), then A, then B: two rows, the key-up in A's
    stem = stem_of(307, at, 3, "")
    txs = [(-1, 0.2, 0.5), (A, 1.0, 0.5), (B, 1.5, 0.0)]
    k0 = stream(rx, ln, c, 1, stem, 0, at, 0.2, tg=307, system="westchester", x=np.zeros(1600, "<i2"))
    k1 = stream(rx, ln, c, 2, stem, 1, at + 0.7, 1.0, tg=307, system="westchester")
    k2 = stream(rx, ln, c, 3, stem, 2, at + 2.2, 1.5, tg=307, system="westchester")
    assert k0 not in ln._streams and rx.counts["never_announced"] == 1
    # one transmission: the whole call is one row, its bare id
    stem2 = stem_of(307, at + 10, 4, "")
    one = stream(rx, ln, c, 4, stem2, 0, at + 10, 1.0, tg=307, system="westchester")
    assert all(end_of(ln, s) is None for s in (k1, k2, one))
    tdma_call(d, stem, txs, tg=307, system="westchester", start=at, tdma=False, silent=(0,))
    tdma_call(d, stem2, [(A, 1.0, 0.0)], tg=307, system="westchester", start=at + 10, tdma=False)
    ing.poll()
    assert wait(lambda: {f"{stem}-t0", f"{stem}-t1", stem2} <= set(rows(app)))
    assert end_of(ln, k1) == clip(f"{stem}-t0", -0.2, 1.2)             # A's row starts with the key-up's 0.2 s
    assert end_of(ln, k2) == clip(f"{stem}-t1", 0.0, 1.5)              # renumbered: the merge took t0's place
    assert end_of(ln, one) == clip(stem2, 0.0, 1.0)
    ln.send_once(c)
    assert len(valid(c)) == 3 and rx.outcomes["clip"] == 3


def test_clip_marks_places_a_cut_transmissions_pieces_and_never_guesses_without_positions():
    audio = np.zeros(int(4.0 * R16), np.float32)
    # one transmission cut in two (a grant split): both pieces its clips, the second from where it was cut
    cut = Call("c1", 307, "x", 0.0, 4.0, [], audio, "", [Turn(0.0, "a", "1", tx=0), Turn(2.5, "b", "2", tx=0),
                                                          Turn(3.0, "c", "3", tx=1)])
    pieces = split_call(cut)
    assert [p.pos for p in pieces] == [0.0, 2.5, 3.0]
    assert clip_marks(cut, pieces) == {0: [{"id": "c1-t0", "offset_s": 0.0, "dur_s": 2.5},
                                           {"id": "c1-t1", "offset_s": 2.5, "dur_s": 0.5}],
                                       1: [{"id": "c1-t2", "offset_s": 0.0, "dur_s": 1.0}]}
    # an old JSON shape (no positions): one row, nothing placed: no clip named (its streams end lost at the call's end)
    flat = Call("c2", 307, "x", 0.0, 4.0, ["a", "b"], audio, "", [Turn(0.0, "a", tx=0), Turn(0.0, "b", tx=1)])
    assert [p.pos for p in split_call(flat)] == [None] and clip_marks(flat, split_call(flat)) == {}


# -- dropped and lost --------------------------------------------------------------------------------------------------

def test_encrypted_is_dropped_at_once_and_the_calls_end_sends_nothing_more(run_dir):
    rx, ln, w, mono, _ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    h = ClipHandoff(rx)
    c = FakeClient()
    sid = stream(rx, ln, c, 1, STEM, 0, T0_MS / 1000, 0.5, tg=101, system="westchester", reason=1)
    assert end_of(ln, sid) == {"outcome": "dropped", "clips": []} and rx._closed == {} and h._waiting == {}
    call = Call(STEM, 101, "Fire A", T0_MS / 1000, T0_MS / 1000 + 0.5, [], np.zeros(8000, np.float32), "",
                [Turn(0.0, "", tx=0)])
    h.call(COUNTY, call, split_call(call))                             # (an encrypted call is never kept anyway)
    assert end_of(ln, sid) == {"outcome": "dropped", "clips": []}
    assert rx.outcomes == {"clip": 0, "lost": 0, "dropped": 1, "cut": 0}
    ln.send_once(c)
    assert valid(c) == [{"outcome": "dropped", "clips": []}]


def test_a_call_kept_nothing_of_is_dropped_and_one_with_unplaced_rows_lost(two, tmp_path, run_dir):
    app, _said, _logs = two
    rx, ln, mono, c = live(app, run_dir, [sourcekeys.p25(app.tg.county, 301), sourcekeys.p25(app.tg.county, 307)])
    at = time.time() - 30
    stem = stem_of(301, at, 5, "")
    sid = stream(rx, ln, c, 1, stem, 0, at, 1.0, tg=301, system="westchester")
    assert end_of(ln, sid) is None
    app.tg.set(301, record=False)                                     # switched off before its call's end: nothing kept
    base = tmp_path / "in"
    d = day(base, "westchester")
    ing = CallIngest(base, {307: "Fire/EMS 15", 301: "60 Control"}, on_call=app._call).prime()
    tdma_call(d, stem, [(A, 1.0, 0.0)], tg=301, system="westchester", start=at, tdma=False)
    ing.poll()
    assert end_of(ln, sid) == {"outcome": "dropped", "clips": []} and not [i for i in rows(app) if i.startswith(stem)]
    # rows, but none placed for it (no positions): lost at once (its clip plays as any)
    stem2 = stem_of(307, at + 5, 6, "")
    s2 = stream(rx, ln, c, 2, stem2, 1, at + 6, 1.0, tg=307, system="westchester")
    flat = Call(stem2, 307, "Fire/EMS 15", at + 5, at + 7, ["a", "b"], np.zeros(2 * R16, np.float32), "",
                [Turn(0.0, "a", tx=0), Turn(0.0, "b", tx=1)], system="westchester")
    app._call(flat)
    assert end_of(ln, s2) == {"outcome": "lost", "clips": []} and wait(lambda: stem2 in rows(app))
    # a stream that closes only after its call's end (its end datagram late): ended at once, not held
    s3 = stream(rx, ln, c, 3, stem2, 0, at + 5, 1.0, tg=307, system="westchester")
    assert end_of(ln, s3) == {"outcome": "lost", "clips": []} and rx._closed == {}
    ln.send_once(c)
    assert valid(c) and rx.outcomes == {"clip": 0, "lost": 2, "dropped": 1, "cut": 0}


def test_no_part_ends_lost_after_the_hold_and_a_late_one_changes_nothing(run_dir):
    rx, ln, w, mono, _ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    h = ClipHandoff(rx)
    c = FakeClient()
    sid = stream(rx, ln, c, 1, STEM, 0, T0_MS / 1000, 0.5, tg=101, system="westchester")
    assert ln.send_once(c)                                             # `closed` posted
    mono.t += livep25.CLOSE_LOST_S + 1
    rx.sweep()
    assert end_of(ln, sid) is None                                     # taken by the hand-off: held, not lost at 1.5 s
    mono.t += livep25.CLOSED_HOLD_S
    rx.sweep()
    assert end_of(ln, sid) == {"outcome": "lost", "clips": []} and rx.counts["closed_lost"] == 1
    part = Call(STEM, 101, "Fire A", T0_MS / 1000, T0_MS / 1000 + 0.5, [], np.zeros(8000, np.float32), "",
                [Turn(0.0, "", tx=0)], part=0, part_tx=(0,), part_lens=(0.5,))
    h.call(COUNTY, part, split_call(part))                             # too late: the hold ran out
    assert end_of(ln, sid) == {"outcome": "lost", "clips": []} and h._waiting == {} and rx.outcomes["clip"] == 0
    ln.send_once(c)
    assert valid(c)[-1] == {"outcome": "lost", "clips": []}


def test_a_lane_gap_at_close_is_lost_never_handed_off_or_held(run_dir):
    rx, ln, w, mono, _ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    h = ClipHandoff(rx)
    asked = []
    hook = rx.on_closed
    rx.on_closed = lambda sid, info: (asked.append(sid), hook(sid, info))[1]
    x = voice(1440 * (STREAM_CHUNKS + 2))
    feed(rx, [d_start(sid=A_HI | 1), *blocks(A_HI | 1, x)])           # never posted: the lane's queue overflows
    assert ln.counts["overflow"] == 2 and ln._streams[f"{STEM}-t0"].gap
    feed(rx, [d_end(A_HI | 1, len(x))])
    sid = f"{STEM}-t0"
    assert end_of(ln, sid) == {"outcome": "lost", "clips": []} and "closed" not in ln._streams[sid].meta
    assert asked == [] and rx._closed == {} and h._waiting == {}
    assert rx.counts["close_gap"] == 1 and rx.counts["closed"] == 0 and rx.outcomes["lost"] == 1
    part = Call(STEM, 101, "Fire A", T0_MS / 1000, T0_MS / 1000 + 2, [], np.zeros(len(x) * 2, np.float32), "",
                [Turn(0.0, "", tx=0)], part=0, part_tx=(0,), part_lens=(len(x) / 8000,))
    h.call(COUNTY, part, split_call(part))
    assert end_of(ln, sid) == {"outcome": "lost", "clips": []} and rx.outcomes["clip"] == 0
    c = FakeClient()
    ln.send_once(c)
    assert valid(c) == [{"outcome": "lost", "clips": []}]


# -- the hub: a P25 clip end relayed as the contract says --------------------------------------------------------------

def test_through_the_real_hub_the_clip_end_reaches_the_get_and_the_push(run_dir):
    from sizeup.cloud.liveaudio import Relay, Want
    r = Relay(Want(clock=time.time), clock=time.time, log=lambda m: None)
    r.want.heartbeat("tab-a", "who:a@x", ["p25:westchester:101"], True)
    rx, ln, w, mono, _ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    h = ClipHandoff(rx)

    class Hub:
        def request(self, method, path, body=None, timeout=None, **kw):
            return r.ingest(json.loads(json.dumps(body)), "")
    hub, start = Hub(), time.time() - 3
    sid = f"{STEM}-t0"
    x = voice(8640)
    feed(rx, [d_start(sid=A_HI | 1, ms=int(start * 1000)), *blocks(A_HI | 1, x[:4320])])
    assert ln.send_once(hub)
    got: list = []
    t = threading.Thread(target=lambda: got.extend(r.listen(sid, 0, wait=True, max_s=10)))
    t.start()
    time.sleep(0.2)
    feed(rx, [*blocks(A_HI | 1, x[4320:], at=4320), d_end(A_HI | 1, len(x))])
    assert ln.send_once(hub)                                           # closed: the GET ends {"closed": true}
    t.join(5)
    assert not t.is_alive()
    part = Call(STEM, 101, "Fire A", start, start + 1.08, [], np.zeros(2 * len(x), np.float32), "",
                [Turn(0.0, "", tx=0)], part=0, part_tx=(0,), part_lens=(1.08,))
    h.call(COUNTY, part, split_call(part))
    assert ln.send_once(hub)
    lines = [json.loads(z) for z in b"".join(got).splitlines() if z.strip()]
    assert [m["seq"] for m in lines if "seq" in m] == list(range(6)) and lines[-1] == {"closed": True}
    [row] = [s for s in r.state()["streams"] if s["sid"] == sid]
    assert row["closed"] is True and row["ended"] == clip(sid, 0.0, 1.08)
    # a GET after the end gets the clip end itself
    late = [json.loads(z) for z in b"".join(r.listen(sid, 6, wait=False)).splitlines() if z.strip()]
    assert late[-1] == {"end": clip(sid, 0.0, 1.08)}


# -- live off: nothing changes ----------------------------------------------------------------------------------------

def test_live_off_or_nothing_wanted_changes_no_row_and_keeps_nothing(two, tmp_path, run_dir):
    app, said, _logs = two
    assert app.live_p25 is None and app.live_p25_clips is None         # not the station's unit: no receiver
    rt = app.systems["mrrs"]

    def run(sub: str, n: int) -> list[tuple]:
        base = tmp_path / sub
        d = day(base)
        ing = CallIngest(base, LABELS, on_call=lambda x: app._call_system(rt, x)).prime()
        ing.per_tx, ing.on_part = "on", (lambda x: app._part_system(rt, x))
        at = time.time() - 30
        stem, _starts = three(base, at, upto=2, n=n)
        ing.poll()
        write_part(base, stem, 2, C, _starts[2], 1.8, n=n)
        tdma_call(d, stem, THREE, start=at)
        ing.poll()
        ids = [f"{stem}-t{k}" for k in range(3)]
        assert wait(lambda: all(rows(app).get(i, {}).get("status") == "done" for i in ids))
        r = rows(app)
        return [(r[i]["turn"], r[i]["radio_id"], round(r[i]["end"] - r[i]["start"], 3), r[i]["text"]) for i in ids]
    off = run("off", 11)
    rx, ln, mono, c = live(app, run_dir, [])                           # the receiver on, nothing wanted
    on = run("on", 12)
    assert on == off and len(off) == 3
    assert ln._streams == {} and app.live_p25_clips._marks == {} and app.live_p25_clips._waiting == {}
    assert rx.outcomes == {"clip": 0, "lost": 0, "dropped": 0, "cut": 0}


# -- review of #1146: only a transmission's own clip; fragments dropped ------------------------------------------------

def _pending(h: ClipHandoff, rx, ln, c, stem: str, ks, tg=101, system="westchester", base_n=10) -> dict[int, str]:
    """Streams of transmissions ks of `stem`, closed and waiting for the hand-off: {k: sid}."""
    return {k: stream(rx, ln, c, base_n + k, stem, k, T0_MS / 1000 + k, 0.4, tg=tg, system=system) for k in ks}


def test_a_joined_parts_clip_goes_only_to_its_own_transmission_the_held_key_up_ends_dropped(run_dir):
    rx, ln, w, mono, _ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    h = ClipHandoff(rx)
    c = FakeClient()
    sids = _pending(h, rx, ln, c, STEM, (1, 2))
    audio = np.zeros(int(2.0 * R16), np.float32)
    part = Call(STEM, 101, "Fire A", 0.0, 2.0, [], audio, "", [Turn(0.0, "", tx=2)], part=2, part_tx=(1, 2),
                part_lens=(0.2, 1.8))
    assert clip_marks(part, split_call(part)) == {2: [{"id": f"{STEM}-t2", "offset_s": -0.2, "dur_s": 2.0}], 1: []}
    h.call(COUNTY, part, split_call(part))
    assert end_of(ln, sids[2]) == clip(f"{STEM}-t2", -0.2, 2.0)
    assert end_of(ln, sids[1]) == {"outcome": "dropped", "clips": []}   # heard whole, it never marks t2's clip heard
    ln.send_once(c)
    valid(c)


def test_a_fragment_merged_into_a_neighbour_ends_dropped_and_a_leading_carry_counts_at_most_0_3_s(run_dir):
    rx, ln, w, mono, _ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    h = ClipHandoff(rx)
    c = FakeClient()
    z = lambda s: np.zeros(int(round(s * R16)), np.float32)                     # noqa: E731
    tone = lambda s: (0.3 * np.sin(2 * np.pi * 440 * np.arange(int(round(s * R16))) / R16)  # noqa: E731
                      ).astype(np.float32)
    # (an emergency call, or a part not taken: left to the call's end) A 1.0 s, B 1.5 s, then a silent no-ID 0.2 s
    stem = STEM.replace("call_4", "call_9")
    sids = _pending(h, rx, ln, c, stem, (0, 1, 2))
    tail = Call(stem, 101, "Fire A", 0.0, 2.7, ["a", "b"], np.concatenate([tone(1.0), tone(1.5), z(0.2)]), "",
                [Turn(0.0, "a", "1", tx=0), Turn(1.0, "b", "2", tx=1), Turn(2.5, "", tx=2)])
    pieces = split_call(tail)
    assert [(p.id, p.tx, p.own_tx) for p in pieces] == [(f"{stem}-t0", (0,), 0), (f"{stem}-t1", (1, 2), 1)]
    h.call(COUNTY, tail, pieces)
    assert end_of(ln, sids[0]) == clip(f"{stem}-t0", 0.0, 1.0)
    assert end_of(ln, sids[1]) == clip(f"{stem}-t1", 0.0, 1.7)
    assert end_of(ln, sids[2]) == {"outcome": "dropped", "clips": []}   # never {t1, offset -1.5}
    # two silent no-ID key-ups carried in front of A: A's clip starts 0.4 s before it, counted as 0.3 s at most
    stem2 = STEM.replace("call_4", "call_8")
    sids2 = _pending(h, rx, ln, c, stem2, (0, 1, 2), base_n=20)
    lead = Call(stem2, 101, "Fire A", 0.0, 1.4, ["a"], np.concatenate([z(0.2), z(0.2), tone(1.0)]), "",
                [Turn(0.0, "", tx=0), Turn(0.2, "", tx=1), Turn(0.4, "a", "1", tx=2)])
    pieces = split_call(lead)
    assert [(p.id, p.tx, p.own_tx, p.pos) for p in pieces] == [(stem2, (0, 1, 2), 2, 0.0)]
    h.call(COUNTY, lead, pieces)
    assert end_of(ln, sids2[2]) == clip(stem2, -0.3, 1.4)
    assert [end_of(ln, sids2[k]) for k in (0, 1)] == [{"outcome": "dropped", "clips": []}] * 2
    ln.send_once(c)
    valid(c)


def test_at_a_calls_end_with_rows_a_transmission_taken_as_a_part_with_no_clip_is_dropped_not_lost(run_dir):
    """The held key-up dropped at the call's end is in Call.parts: dropped, though the call made rows (made: else
    lost). Both ways: waiting when the end came (_take), and closing after it (closed)."""
    rx, ln, w, mono, _ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    h = ClipHandoff(rx)
    c = FakeClient()
    sids = _pending(h, rx, ln, c, STEM, (1, 3))
    end = Call(STEM, 101, "Fire A", 0.0, 2.0, ["a"], np.zeros(2 * R16, np.float32), "",
               [Turn(0.0, "a", "1", tx=0), Turn(1.0, "b", "2", tx=1), Turn(1.5, "c", "3", tx=2)], parts=frozenset({1}))
    made = [p for p in split_call(end) if p.own_tx in (0, 2)]
    h.call(COUNTY, end, made)
    assert made and end_of(ln, sids[1]) == {"outcome": "dropped", "clips": []}
    assert end_of(ln, sids[3]) == {"outcome": "lost", "clips": []}      # not a part, no row placed for it: lost
    stream(rx, ln, c, 31, STEM, 1, T0_MS / 1000 + 1, 0.4, tg=101, system="westchester")
    late1 = f"{STEM}-t1.2"                                             # (the same transmission streamed again)
    feed(rx, [d_start(sid=A_HI | 32, k=4, stem=STEM), *blocks(A_HI | 32, voice(3200)), d_end(A_HI | 32, 3200)])
    assert end_of(ln, late1) == {"outcome": "dropped", "clips": []}
    assert end_of(ln, f"{STEM}-t4") == {"outcome": "lost", "clips": []}
    ln.send_once(c)
    valid(c)


def test_a_call_json_named_otherwise_than_its_parts_ends_the_streams_under_the_parts_stem_at_once(tmp_path, run_dir):
    p = TalkgroupPrefs({}, set(), others={"mrrs": {PD: {"name": "PD", "encrypted": False, "tier": "record"}}})
    rx, ln, w, mono, _ = rig(run_dir, want=[sourcekeys.p25("mrrs", PD)], p=p)
    h = ClipHandoff(rx)
    c = FakeClient()
    base = tmp_path / "in"
    d = day(base)
    ing, parts, calls = ingest(base, "on", took=lambda x: (h.call("mrrs", x, split_call(x)), True)[1])
    at = time.time() - 10
    stem = stem_of(PD, at, 9)
    t = [at, at + 2.5, at + 4.4]
    sids = [stream(rx, ln, c, k + 1, stem, k, t[k], THREE[k][1]) for k in range(3)]
    write_part(base, stem, 0, A, at, 2.0)
    ing.poll()
    other = stem_of(PD, at + 0.002, 9)                                 # a clock step: the JSON's first start moved
    tdma_call(d, other, THREE, start=at + 0.002)
    ing.poll()
    call = calls[0]
    assert call.id == other and call.part_stem == stem and call.parts == {0}
    call.audio = read_wav_16k(Path(call.wav_path))
    h.call("mrrs", call, split_call(call))
    assert [end_of(ln, s) for s in sids] == [clip(sids[0], 0.0, 2.0), clip(f"{other}-t1", 0.0, 1.4),
                                             clip(f"{other}-t2", 0.0, 1.8)]
    ln.send_once(c)
    valid(c)


def test_a_stream_the_lane_cut_counts_as_cut_and_a_faint_fragment_is_never_announced(run_dir):
    from sizeup.radio import p25
    assert livep25.VOICE_DBFS == p25.NO_VOICE_DBFS
    rx, ln, w, mono, _ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    ClipHandoff(rx)
    feed(rx, [d_start(sid=A_HI | 1), *blocks(A_HI | 1, voice(4000))])
    ln.stop([f"{STEM}-t0"])                                            # the hub stopped it; its end datagram first
    feed(rx, [d_end(A_HI | 1, 4000)])
    assert rx.outcomes == {"clip": 0, "lost": 0, "dropped": 0, "cut": 1} and rx.counts["close_cut"] == 1
    assert rx._closed == {}
    # -48 dBFS, under has_voice's level and shorter than SHORT_TURN_S: never announced (the ingest may merge it as no voice)
    assert livep25.FAINT_S > p25.SHORT_TURN_S and livep25.FAINT_DBFS < p25.NO_VOICE_DBFS
    n = int(p25.SHORT_TURN_S * 8000)
    quiet = np.full(n, int(32768 * 10 ** (-48 / 20)), "<i2")
    feed(rx, [d_start(sid=A_HI | 2, k=1), *blocks(A_HI | 2, quiet), d_end(A_HI | 2, n)])
    assert f"{STEM}-t1" not in ln._streams and rx.counts["never_announced"] == 1


# -- a stream whose transmission got a clip ends `clip`, whatever the order (MRRS: lost / dropped with its part made) --

# The orders the station meets, its reader and its ingest on threads of their own: the part (its row), the stream as the
# receiver reads it (its start and audio; its end datagram), the call's end. "start": the stream read up to its end
# datagram; "close": that datagram; "stream": both (the reader behind the whole transmission).
ORDERS = {
    "close-part-end": ["start", "close", "part", "end"],
    "part-close-end": ["start", "part", "close", "end"],         # the reader behind its end datagram
    "part-stream-end": ["part", "stream", "end"],                # behind the whole stream: the part came first
    "part-end-stream": ["part", "end", "stream"],                # ... and the call's end too
    "part-end-close": ["start", "part", "end", "close"],         # its end datagram after the call's end
    "partend-close": ["start", "partend", "close"],              # its part and the call's JSON in one look
    "close-partend": ["start", "close", "partend"],
}


@pytest.mark.parametrize("order", list(ORDERS))
def test_a_stream_whose_part_was_made_ends_with_that_clip_in_every_order(two, tmp_path, run_dir, order):
    app, _said, _logs = two
    rt = app.systems["mrrs"]
    rx, ln, mono, c = live(app, run_dir, [sourcekeys.p25("mrrs", PD)])
    base = tmp_path / "in"
    d = day(base)
    ing = CallIngest(base, LABELS, on_call=lambda x: app._call_system(rt, x)).prime()
    ing.per_tx, ing.on_part = "on", (lambda x: app._part_system(rt, x))
    at = time.time() - 30
    stem, starts = three(base, at, upto=2)                            # t0, t1: their parts, their streams first
    sids = [stream(rx, ln, c, k + 1, stem, k, starts[k], THREE[k][1]) for k in range(2)]
    ing.poll()
    assert [end_of(ln, s) for s in sids] == [clip(sids[0], 0.0, 2.0), clip(sids[1], 0.0, 1.4)]
    sid = f"{stem}-t2"
    for step in ORDERS[order]:
        if step in ("start", "stream"):
            stream(rx, ln, c, 3, stem, 2, starts[2], THREE[2][1], end=step == "stream")
        elif step == "close":
            feed(rx, [d_end(A_HI | 3, int(THREE[2][1] * 8000))])
        if step in ("part", "partend"):
            write_part(base, stem, 2, C, starts[2], THREE[2][1])
        if step in ("end", "partend"):
            tdma_call(d, stem, THREE, start=at)
        if step in ("part", "end", "partend"):
            ing.poll()
    assert end_of(ln, sid) == clip(sid, 0.0, 1.8)                     # its own part: never lost, never dropped
    assert rx.outcomes == {"clip": 3, "lost": 0, "dropped": 0, "cut": 0} and rx._closed == {}
    assert app.live_p25_clips._waiting == {}
    # the same transmission streamed again (its want gone and back): its clip too, not dropped
    stream(rx, ln, c, 4, stem, 2, starts[2], 0.5)
    assert end_of(ln, f"{sid}.2") == clip(sid, 0.0, 1.8)
    ln.send_once(c)
    valid(c)


def test_a_part_before_its_stream_was_read_is_its_clip_and_the_calls_end_never_makes_it_lost(run_dir):
    """Its part came before the receiver had read the stream (the reader behind): kept for it, its end as it closes. The
    call's end, with rows of another transmission and a Call.parts that doesn't list it (a call JSON the ingest could
    not join to its parts), then changes nothing (before: nothing kept, the stream waited, and that end said lost)."""
    rx, ln, w, mono, _ = rig(run_dir, want=[sourcekeys.p25(COUNTY, 101)])
    h = ClipHandoff(rx)
    c = FakeClient()
    t0 = T0_MS / 1000
    part = Call(STEM, 101, "Fire A", t0, t0 + 0.5, ["a"], np.zeros(R16 // 2, np.float32), "",
                [Turn(0.0, "a", "1", tx=0)], part=0, part_tx=(0,), part_lens=(0.5,))
    h.call(COUNTY, part, split_call(part))                             # before the receiver read anything of it
    s0 = stream(rx, ln, c, 1, STEM, 0, t0, 0.5, tg=101, system="westchester")
    end = Call(STEM, 101, "Fire A", t0, t0 + 2.0, ["a", "b"], np.zeros(2 * R16, np.float32), "",
               [Turn(0.0, "a", "1", tx=0), Turn(0.5, "b", "2", tx=1)])
    made = [p for p in split_call(end) if p.own_tx == 1]
    h.call(COUNTY, end, made)
    assert made and end_of(ln, s0) == clip(s0, 0.0, 0.5)
    assert rx.outcomes == {"clip": 1, "lost": 0, "dropped": 0, "cut": 0} and h._waiting == {} and rx._closed == {}
    # nothing wanted: nothing kept (a talkgroup nobody listens to costs the hand-off nothing)
    w.set([], 60.0)
    h.call(COUNTY, Call("other", 101, "Fire A", t0, t0 + 0.5, ["a"], np.zeros(R16 // 2, np.float32), "",
                        [Turn(0.0, "a", "1", tx=0)], part=0, part_tx=(0,), part_lens=(0.5,)), [])
    assert ("westchester", "other", 0) not in h._marks
    ln.send_once(c)
    valid(c)
