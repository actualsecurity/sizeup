"""#1291: a phone never costs a console anything. A transmission a phone's channel could not stream starts once a
console asks for it; a slow uplink drops phones' streams first; the hub gives their held ones up first; and `waiting`
says nothing it does not know. Station capture, lane and hub relay as built, no socket. Invented channels."""
from __future__ import annotations

import json
import os
import random
from types import SimpleNamespace

import pytest

from sizeup import sourcekeys
from sizeup.cloud import liveaudio, livelane
from sizeup.cloud.livelane import MAX_STREAMS, NORMAL, LiveLane, LiveWant
from sizeup.radio.liveaudio import FRAME, RATE, LiveAudio
from tests.test_live_audio import Clock, chunk
from tests.test_live_phone_room import MINE, PHONES, WAIT, Hub
from tests.test_livep25 import A_HI, blocks, d_start, feed, rig, run_dir, voice  # noqa: F401 - run_dir: a fixture

DT = FRAME / RATE
QUIET = [0.0] * FRAME
FILL = [f"p25:county:{n}" for n in range(401, 409)]


class Sq:
    """A keyed squelch, as much of it as the capture reads."""

    def __init__(self):
        self.open, self.keyed, self.holding, self._start, self._frames, self._levels = False, True, False, 0.0, [], []

    def up(self, at):
        self.open, self._start, self._frames = True, at, []


class Station:
    """The capture and the lane on one fake clock. kind: every channel's, or label -> kind."""

    def __init__(self, kind="traffic"):
        self.clock = Clock(1_800_000_000.0)
        self.want = LiveWant(clock=self.clock)
        self.lane = LiveLane(lambda t: None, lambda: "st", self.want, enabled=lambda: True, log=lambda m: None,
                             clock=self.clock)
        self.audio = LiveAudio(kind if callable(kind) else lambda _l: kind, lambda _l: True, clock=self.clock)
        self.audio.sink, self.audio.wanted = self.lane, self.want.wants
        self.sqs: dict[str, Sq] = {}
        self.consoles, self.phones = [], []

    def ask(self, consoles=(), phones=()):
        self.consoles, self.phones = list(consoles), [p for p in phones if p not in consoles]
        assert self.want.set(self.consoles + self.phones, 60, phone=self.phones)

    def sq(self, label):
        return self.sqs.setdefault(label, Sq())

    def step(self, frames=1):
        for _ in range(frames):
            self.clock.t += DT
            for label, sq in self.sqs.items():
                if sq.open:
                    sq._frames.append(None)
                self.audio.frame(label, __import__("numpy").zeros(FRAME), sq)

    def fill(self, keys, kind="p25"):
        for k in keys:
            self.clock.t += 0.01
            assert self.lane.admit({"sid": f"fill{int(self.clock.t * 100)}", "kind": kind, "key": k})

    def flowing(self, key):
        return [sid for sid, s in self.lane._streams.items() if s.end is None and s.meta.get("key") == key]


@pytest.mark.parametrize("kind", ["traffic", "paging"])
def test_a_console_coming_on_gets_the_transmission_a_phones_channel_could_not_stream(kind):
    st = Station(kind)
    st.ask(phones=FILL + ["fm:FG1"])
    st.fill(FILL, "paging" if kind == "paging" else "p25")
    st.sq("FG1").up(st.clock.t)
    st.step(100)
    assert st.flowing("fm:FG1") == []
    st.ask(consoles=["fm:FG1"], phones=FILL)
    st.step(25)
    [sid] = st.flowing("fm:FG1")
    assert st.lane._streams[sid].q and st.audio.stats()["streams"] == 1


def test_a_phones_stream_that_was_cut_starts_again_under_a_new_sid_for_a_console():
    st = Station()
    st.ask(phones=FILL[:7] + ["fm:FG1"], consoles=["p25:county:999"])
    st.fill(FILL[:7])
    st.sq("FG1").up(st.clock.t)
    st.step(50)
    [first] = st.flowing("fm:FG1")
    st.fill(["p25:county:999"])                                     # (a console's: it cuts the newest phones' one)
    st.step(50)
    assert st.flowing("fm:FG1") == []
    st.ask(consoles=["p25:county:999", "fm:FG1"], phones=FILL[:7])
    st.step(25)
    [again] = st.flowing("fm:FG1")
    assert again != first and st.lane._streams[again].q


def test_a_consoles_stream_cut_or_refused_is_not_tried_again():
    st = Station()
    st.ask(consoles=FILL + ["fm:FG1"])
    st.fill(FILL)
    st.sq("FG1").up(st.clock.t)
    st.step(200)
    assert st.lane.counts["refused_cap"] == 1 and st.flowing("fm:FG1") == []


@pytest.mark.parametrize("cut", [False, True])
def test_p25_starts_for_a_console_after_a_phones_stream_was_refused_or_cut(run_dir, cut):   # noqa: F811
    key = sourcekeys.p25("mrrs", 9001)
    rx, ln, w, mono, _wall = rig(run_dir)
    fill = FILL[:7] if cut else FILL
    w.set(fill + [key], 60, phone=fill + [key])
    for i, k in enumerate(fill):
        assert ln.admit({"sid": f"fill{i}", "kind": "paging", "key": k})
    pcm = voice(16000)
    feed(rx, [d_start(tg=9001, system="mrrs"), *blocks(A_HI | 1, pcm)])
    before = [sid for sid, s in ln._streams.items() if s.meta.get("key") == key and s.end is None]
    assert len(before) == int(cut)
    if cut:
        w.set(fill + [key, "fm:FG9"], 60, phone=fill + [key])
        assert ln.admit({"sid": "console", "kind": "paging", "key": "fm:FG9"})
        feed(rx, blocks(A_HI | 1, pcm, at=16000))
    mono.t += 1
    w.set(fill + [key], 60, phone=fill)
    feed(rx, blocks(A_HI | 1, pcm, at=32000))
    [sid] = [sid for sid, s in ln._streams.items() if s.meta.get("key") == key and s.end is None]
    assert sid not in before and ln._streams[sid].q


# -- a slow uplink ----------------------------------------------------------------------------------------------------

def uplink(phones: int, rate: int = 60_000, secs: float = 60.0, late: float = 5.0, console: bool = True,
           spike: float = 0.0, out: dict | None = None, rtt: float = 0.05) -> tuple[int, int, int]:
    """One console stream for `secs` beside `phones` phones' channels (a new transmission every 5 s), over an uplink of
    `rate` bytes a second: (its chunks that reached the hub after the first `late` s, of how many, POSTs that failed).
    console False: it is one more phones' channel. spike: the first POST after 20 s takes this long more. out: the
    phones' chunks that arrived ("phones"), the streams cut ("cut")."""
    clock = Clock(0.0)
    w = LiveWant(clock=clock)
    mine, theirs = "fm:FG1", [f"p25:county:{i}" for i in range(phones)]
    ln = LiveLane(lambda t: None, lambda: "st", w, enabled=lambda: True, log=lambda m: None, clock=clock)
    due, seq, made, got = [0.0], {}, [0, 0], [0, 0]
    sids, out = {}, {} if out is None else out
    out.update(phones=0, cut=0)
    spikes = [spike] if spike else []

    def want():
        w.set([mine] + theirs, 60, phone=theirs if console else [mine] + theirs)

    def capture(until):
        while due[0] <= until:
            clock.t = due[0]
            want()
            for i, key in enumerate([mine] + theirs):
                n = int((due[0] + i * 0.7) // 5.0) if i else 0
                sid = f"{key}-{n}"
                if sids.get(key) != sid:
                    if key in sids:
                        ln.end(sids[key], {"outcome": "dropped", "clips": []})
                    sids[key] = sid
                    ok = ln.admit({"sid": sid, "kind": "fm" if not i else "p25", "key": key})
                    assert ok or i or not console or due[0] < late, "the console's stream was refused"
                seq[sid] = seq.get(sid, -1) + 1
                taken = ln.chunk(sid, chunk(seq[sid], 4000))
                if not i:
                    assert taken or not console, "the console's stream was cut"
                    made[0] += due[0] >= late
            due[0] += 0.25
        clock.t = until

    def request(method, path, body, timeout=None):
        took = rtt + len(json.dumps(body)) / rate
        if spikes and clock.t >= 20:
            took += spikes.pop()
        capture(clock.t + min(took, livelane.POST_TIMEOUT_S))
        if took > livelane.POST_TIMEOUT_S:
            got[1] += 1
            raise OSError("timed out")
        out["phones"] += sum(len(s["chunks"]) for s in body["streams"] if s["sid"].startswith("p25:"))
        got[0] += sum(c["seq"] >= late * 4 for s in body["streams"] if s["sid"].startswith(mine) for c in s["chunks"])
        return {"ok": True}

    client = SimpleNamespace(request=request)
    while clock.t < secs:
        t = clock.t
        ln.send_once(client)
        capture(max(clock.t, t + livelane.POST_EVERY_S))
    out["cut"] = ln.counts["cut"]
    return got[0], made[0], got[1]


def test_on_a_slow_uplink_a_console_gets_what_it_gets_alone():
    alone, of, failed = uplink(0)
    assert failed == 0 and alone >= of - 2
    beside, of, failed = uplink(7)
    assert beside >= of - 4 and failed <= 1, (beside, of, failed)


def test_one_slow_post_with_no_console_cuts_no_phones_stream():
    calm, spiked = {}, {}
    uplink(7, rate=2_000_000, console=False, out=calm)
    uplink(7, rate=2_000_000, console=False, spike=1.5, out=spiked)
    assert spiked["cut"] == 0 and spiked["phones"] >= calm["phones"] * 0.98, (calm, spiked)


def test_one_slow_post_beside_a_console_cuts_only_the_lowest():
    calm, spiked = {}, {}
    uplink(7, rate=2_000_000, out=calm)
    got, of, failed = uplink(7, rate=2_000_000, spike=1.5, out=spiked)
    assert got >= of - 2 and not failed
    assert 1 <= spiked["cut"] <= 2 and spiked["phones"] >= calm["phones"] * 0.9, (calm, spiked)


@pytest.mark.parametrize("second, took, cut", [(True, 1.5, 3), (False, 3.5, 3), (False, 1.5, 1), (False, None, 3)])
def test_what_cuts_every_phones_stream(second, took, cut):
    st = Station()
    st.ask(consoles=["fm:FG9"], phones=FILL[:3])
    st.fill(FILL[:3])
    if second:
        st.lane._posted(1.5, False)
        st.clock.t += 2
    st.lane._posted(took or 0.1, took is None)
    assert st.lane.counts["cut"] == cut


def test_a_console_coming_on_in_a_slow_spell_cuts_every_phones_stream_at_once():
    st = Station()
    st.ask(phones=FILL[:3])
    st.fill(FILL[:3])
    st.lane._posted(1.5, False)
    assert st.lane.counts["cut"] == 0
    st.clock.t += 2
    st.ask(consoles=["fm:FG9"], phones=FILL[:3])
    assert st.lane.admit({"sid": "c", "kind": "fm", "key": "fm:FG9"}) and st.lane.counts["cut"] == 3


@pytest.mark.parametrize("rtt", [0.55, 0.7])
def test_one_spike_on_a_long_round_trip_does_not_take_the_phones_streams_away_for_good(rtt):
    calm, spiked = {}, {}
    uplink(7, rate=2_000_000, secs=120.0, rtt=rtt, out=calm)
    got, of, failed = uplink(7, rate=2_000_000, secs=120.0, rtt=rtt, spike=1.2, out=spiked)
    assert got >= of - 4 and not failed
    assert spiked["cut"] <= 2 and spiked["phones"] >= calm["phones"] * 0.9, (calm, spiked)


def test_after_one_slow_post_only_a_growing_backlog_cuts_another_and_the_mild_state_runs_out():
    st = Station()
    st.ask(consoles=["fm:FG9"], phones=FILL[:5])
    st.fill(FILL[:3])

    def posted(took):
        st.lane._posted(took, False)
        st.lane.last_post_s = took
        st.clock.t += 1
    posted(1.2)
    for _ in range(5):
        posted(0.7)
    assert st.lane.counts["cut"] == 1 and not st.lane.admit({"sid": "new", "kind": "p25", "key": FILL[3]})
    posted(0.99)                                                    # (longer than the last: the backlog grows)
    assert st.lane.counts["cut"] == 2
    st.clock.t += livelane.SLOW_AGAIN_S
    posted(0.7)
    assert st.lane.admit({"sid": "new", "kind": "p25", "key": FILL[3]}) and st.lane.counts["cut"] == 2


def test_a_quick_uplink_carries_every_phones_stream():
    got, of, failed = uplink(7, rate=2_000_000)
    assert got >= of - 2 and failed == 0


# -- the hub ------------------------------------------------------------------------------------------------------------

def post(hub, sid, key, **more):
    hub.clock.t += 0.01
    hub.relay.ingest({"streams": [{"sid": sid, "kind": "p25", "key": key, "start": hub.clock.t,
                                   "chunks": [], **more}]}, "st")


@pytest.mark.parametrize("held", [False, True])
def test_the_hub_gives_up_phones_closed_streams_before_a_consoles(monkeypatch, held):
    monkeypatch.setattr(liveaudio, "MAX_CLOSED", 100 if held else 4)
    monkeypatch.setattr(liveaudio, "MAX_HELD", 5 if held else 100)
    hub = Hub()
    hub.phone()
    hub.console(MINE[:1])
    hub.tell()
    post(hub, "mine", MINE[0], closed=True)
    for i in range(9):
        post(hub, f"theirs{i}", PHONES[i % 7], closed=True)
    assert hub.relay.streams["mine"].end is None


def test_a_full_ring_lets_phones_audio_go_first(monkeypatch):
    monkeypatch.setattr(liveaudio, "TOTAL_BYTES", 4000)
    hub = Hub()
    hub.phone()
    hub.console(MINE[:1])
    hub.tell()
    for sid, key in (("mine", MINE[0]), ("theirs", PHONES[0])):
        post(hub, sid, key, chunks=[{"seq": 0, "t0": hub.clock.t, "ms": 250, "codec": "mulaw8k",
                                     "data": "/" * 2600}])
    assert hub.relay.streams["mine"].chunks and not hub.relay.streams["theirs"].chunks


def test_an_emergency_on_a_phones_channel_is_above_every_other_phones_stream_and_under_a_consoles():
    hub = Hub()
    hub.phone(*PHONES, first=PHONES[:1])
    hub.console(MINE[:1])
    hub.tell()
    rank = lambda k, kind="p25", e=False: hub.relay._rank(k, kind, 0.0, e)[:2]          # noqa: E731
    assert rank(PHONES[0], "paging") < rank(PHONES[1], e=True) < rank(MINE[0], "airband")
    hub.station.set(PHONES + MINE[:1], 60, phone=PHONES, phone_first=PHONES[:1])
    station = lambda k, tier, e=False: hub.lane._rank({"key": k, "emergency": e}, tier)  # noqa: E731
    assert station(PHONES[0], 3) < station(PHONES[1], 2, True) < station(MINE[0], 1)


def test_nothing_is_waiting_until_the_station_has_said_what_it_is():
    known = []
    hub = Hub(ranks=False)
    hub.relay.status_known = lambda: bool(known)
    hub.phone()
    hub.console(MINE[:6])
    assert len(hub.tell()["channels"]) == MAX_STREAMS               # (the reservation meanwhile)
    assert hub.relay.waiting(PHONES) == []
    known.append(1)
    assert len(hub.relay.waiting(PHONES)) == 5


def test_the_hub_says_nothing_waits_before_the_first_status(tmp_path):
    from tests.test_cloud import HubRun, hub_cfg
    h = HubRun(hub_cfg(tmp_path))
    try:
        relay = h.app.hub.relay
        relay.want.known = None
        relay.want.phone("p", PHONES + MINE, lease_s=60)
        assert relay.waiting(PHONES + MINE) == []
    finally:
        h.close()


@pytest.mark.parametrize("configured, named", [("paging", False), (None, False), ("traffic", True)])
def test_an_fm_channel_is_named_only_by_its_configured_kind(configured, named):
    hub = Hub()
    hub.relay.kind_of = lambda c: configured
    hub.phone(*MINE[:MAX_STREAMS], "fm:South 2")                    # (phones' P25 streams hold every slot)
    hub.tell()
    assert all(hub.key_up(k) for k in MINE[:MAX_STREAMS])
    hub.post()
    hub.relay.waiting(["fm:South 2"])
    hub.run(WAIT)
    assert hub.relay.waiting(["fm:South 2"]) == (["fm:South 2"] if named else [])


# -- at random ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("seed", range(int(os.environ.get("LIVE_SEEDS", 20))))
def test_at_random_a_consoles_transmission_is_never_lost_to_a_phone(seed):
    """12 FM channels keying at random, a console's set changing and reaching the station 0 to 5 s late, POSTs slow at
    random. No console's stream is refused or cut while a phones' one holds a slot, and a console's transmission still
    on the air has its stream within a second (but while the uplink has new streams paused)."""
    r = random.Random(seed)
    st = Station(lambda label: "paging" if label in ("C0", "C1") else "traffic")
    labels = [f"C{i}" for i in range(10)]
    tgs = list(range(9001, 9007))
    p25 = [f"p25:county:{t}" for t in tgs]
    keys = [f"fm:{x}" for x in labels] + p25
    talking: dict[int, str] = {}                                    # talkgroup -> the lane's sid, while it has one
    st.ask(phones=keys)
    pending, missing, quiet_from = None, {}, 0.0

    def request(method, path, body, timeout=None):
        st.step(int((r.choice([0.05] * 8 + [0.6, 1.4])) / DT))
        return {"ok": True}

    client = SimpleNamespace(request=request)
    ln, admit, cut = st.lane, st.lane.admit, st.lane._cut

    def phones_up():
        return [s for s in ln._streams.values() if ln._holds_slot(s) and ln._is_phones(s.meta)]

    def checked_cut(s):
        assert ln._is_phones(s.meta) or not phones_up(), (seed, "a console's cut beside a phones' one")
        cut(s)

    def checked_admit(meta):
        was = ln.counts["refused_cap"]
        got = admit(meta)
        if st.want.level(meta["key"]) >= NORMAL:
            assert ln.counts["refused_cap"] == was or not phones_up(), (seed, "a console's refused at the cap")
        return got

    ln._cut, ln.admit = checked_cut, checked_admit
    for _ in range(int(os.environ.get("LIVE_STEPS", 400))):
        for x in labels:
            sq = st.sq(x)
            if r.random() < (0.02 if sq.open else 0.03):
                if sq.open:
                    sq.open = False
                    sq.holding = False
                else:
                    sq.up(st.clock.t)
        if pending is None and r.random() < 0.03:
            pending = (st.clock.t + r.uniform(0, 5), r.sample(keys, r.randrange(0, 9)))
        if pending is not None and st.clock.t >= pending[0]:
            st.ask(consoles=pending[1], phones=keys)
            pending = None
        else:
            st.ask(st.consoles, st.phones)                          # (the lease renewed)
        for tg, key in zip(tgs, p25):                              # (as livep25 offers them: admit, chunk, close)
            if tg in talking:
                if r.random() < 0.05:
                    ln.close(talking[tg])
                    ln.end(talking.pop(tg), {"outcome": "dropped", "clips": []})
                else:
                    ln.chunk(talking[tg], chunk(int(st.clock.t * 4) % 100000))
            elif r.random() < 0.04 and st.want.wants(key):
                sid = f"tg{tg}-{int(st.clock.t * 100)}"
                if ln.admit({"sid": sid, "kind": "p25", "key": key, "emergency": r.random() < 0.05}):
                    talking[tg] = sid
        if r.random() < 0.3:
            st.lane.send_once(client)
        st.step(r.randrange(1, 12))
        for s in st.audio._ch.values():
            x = s.stream
            if x is not None and (x.closed or x.final) and x.started and not x.refused and not x.ended:
                st.lane.end(x.sid, {"outcome": "dropped", "clips": []})
        held = [s for s in st.lane._streams.values() if st.lane._holds_slot(s)]
        phones = [s for s in held if st.want.level(s.meta["key"]) < NORMAL]
        if st.lane.paused() or st.lane._slow:
            quiet_from = st.clock.t + 1.0
        for x, k in zip(labels, keys[:len(labels)]):
            sq = st.sqs[x]
            if k in st.consoles and sq.open and st.clock.t >= quiet_from and not st.flowing(k):
                since = missing.setdefault(k, st.clock.t)
                x = st.audio._ch.get(k[3:]) and st.audio._ch[k[3:]].stream
                assert st.clock.t - since < 1.5 or not phones, (seed, k, len(held), len(phones), st.lane.counts,
                                                               x and (x.refused, x.again, x.phones, x.started, x.why, x.ended, x.closed))
            else:
                missing.pop(k, None)
