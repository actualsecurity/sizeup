"""#1291: the station's 8 slots are a cap on streams with audio flowing, not on channels. Phones' channels are all asked
of the station and rank under every console's at the cap (live_want.phone); a station that can't tell them keeps the
reservation; `waiting` names only a channel that has had no slot to get for a while. The station's lane posts into the
hub's relay here, with no socket. Invented channels."""
from __future__ import annotations

import time

from sizeup.cloud import liveaudio
from sizeup.cloud.livelane import MAX_STREAMS, NORMAL, PHONE, PHONE_FIRST, PRIORITY, LiveLane, LiveWant
from tests.test_live_audio import Clock, FakeClient, chunk

WAIT = liveaudio.WAIT_ON_S + 0.1
PHONES = [f"p25:county:{n}" for n in range(201, 208)]          # a phone's 7 channels
MINE = [f"p25:county:{n}" for n in range(301, 311)]            # a console's


class Hub:
    """The relay, and a station's lane posting into it. ranks: the station says it ranks phones' keys."""

    def __init__(self, ranks=True, record_ok=lambda k: True):
        self.clock = Clock(1_800_000_000.0)
        self.relay = liveaudio.Relay(liveaudio.Want(record_ok=record_ok, clock=self.clock), clock=self.clock,
                                     log=lambda m: None)
        self.want = self.relay.want
        self.want.ranks_phones = lambda: ranks
        self.station = LiveWant(clock=self.clock)
        self.lane = LiveLane(lambda t: None, lambda: "st", self.station, enabled=lambda: True, log=lambda m: None,
                             clock=self.clock)
        self.client = FakeClient()
        self.client.request = self._request
        self.consoles, self.seqs = {}, {}

    def _request(self, method, path, body, timeout=None):
        return self.relay.ingest(body, "st")

    def phone(self, *channels, lid="p1", first=()):
        self.want.phone(lid, channels or PHONES, first=first, lease_s=3600)

    def console(self, channels, priority=(), lid="tab1"):
        self.consoles[lid] = (list(channels), list(priority))
        self.want.heartbeat(lid, "person@example.org", list(channels), True, priority=list(priority))

    def run(self, secs):
        """Time going by as it does: the consoles' heartbeats, the station's answers and its streams' next chunks."""
        while secs > 0:
            step = min(1.0, secs)
            self.clock.t, secs = self.clock.t + step, secs - step
            for lid, (channels, priority) in list(self.consoles.items()):
                self.console(channels, priority, lid)
            self.tell()
            for sid, s in list(self.lane._streams.items()):
                if s.end is None:
                    self.seqs[sid] = self.seqs.get(sid, 0) + 1
                    self.lane.chunk(sid, chunk(self.seqs[sid]))
            self.post()

    def tell(self):
        sig = self.want.signal()
        assert self.station.update(sig)
        return sig

    def key_up(self, key, kind="p25", emergency=False):
        self.clock.t += 0.01
        sid = f"s{int(self.clock.t * 100)}"
        meta = {"sid": sid, "kind": kind, "key": key, "source": key, "system": "county", "channel": key,
                "start": self.clock.t, "provisional": False, "emergency": emergency}
        if not self.lane.admit(meta):
            return None
        self.lane.chunk(sid, chunk(0))
        return sid

    def post(self):
        self.lane.send_once(self.client)

    def on_air(self):
        return sorted(s.channel for s in self.relay.streams.values() if s.end is None and not s.closed)


def test_a_console_coming_on_does_not_tell_a_phone_its_quiet_channels_are_not_heard():
    hub = Hub()
    hub.phone()
    hub.console(MINE[:6])
    sig = hub.tell()
    assert set(sig["channels"]) == set(PHONES) | set(MINE[:6])
    assert sig["phone"] == PHONES                                  # ... and the console's are not marked
    for _ in range(3):
        assert hub.relay.waiting(PHONES) == []
        hub.clock.t += 60


def test_a_station_that_cannot_rank_them_keeps_the_reservation():
    hub = Hub(ranks=False)
    hub.phone()
    hub.console(MINE[:6])
    sig = hub.tell()
    assert len(sig["channels"]) == MAX_STREAMS and "phone" not in sig and "phone_first" not in sig
    assert len(hub.relay.waiting(PHONES)) == len(PHONES) - 2


def test_the_station_saying_it_ranks_them_moves_the_rev_and_asks_for_them_all():
    said = []
    hub = Hub()
    hub.want.ranks_phones = lambda: bool(said)
    hub.phone()
    hub.console(MINE[:6])
    old = hub.tell()
    said.append(1)
    new = hub.tell()
    assert new["rev"] > old["rev"] and len(new["channels"]) == 13
    assert hub.relay.waiting(PHONES) == []


def test_a_new_station_with_a_hub_that_marks_nothing_ranks_every_key_as_a_consoles():
    w = LiveWant(clock=Clock(0.0))
    assert w.update({"rev": 1, "lease_s": 8, "channels": ["fm:FG1", "fm:FG2"], "priority": ["fm:FG2"]})
    assert (w.level("fm:FG1"), w.level("fm:FG2")) == (NORMAL, PRIORITY) and w.state()["phone"] == []


def test_the_station_reads_the_phones_keys_only_among_its_channels():
    w = LiveWant(clock=Clock(0.0))
    assert w.update({"rev": 1, "lease_s": 8, "channels": ["fm:FG1", "fm:FG2", "fm:FG3"],
                     "phone": ["fm:FG1", "fm:FG2", "fm:NOT-LISTED", 7], "phone_first": ["fm:FG2"]})
    assert [w.level(k) for k in ("fm:FG1", "fm:FG2", "fm:FG3", "fm:NOT-LISTED")] == [PHONE, PHONE_FIRST, NORMAL, 0]
    assert w.update({"rev": 2, "lease_s": 8, "channels": ["fm:FG1"], "phone": "fm:FG1"})       # malformed: ignored
    assert w.level("fm:FG1") == NORMAL


def test_consoles_filling_every_slot_beat_every_phone_stream_emergencies_too():
    hub = Hub()
    hub.phone()
    hub.console(MINE[:MAX_STREAMS], priority=MINE[:2])
    hub.tell()
    assert all(hub.key_up(k) for k in MINE[:MAX_STREAMS])
    assert hub.key_up(PHONES[0]) is None and hub.key_up(PHONES[1], emergency=True) is None
    assert hub.key_up(PHONES[2], kind="paging") is None
    hub.post()
    assert hub.on_air() == MINE[:MAX_STREAMS]
    assert {s.channel for s in hub.relay.streams.values()} == set(MINE[:MAX_STREAMS])     # (nothing left looking live)


def test_a_consoles_stream_takes_a_phones_slot_and_the_hub_has_that_one_ended():
    hub = Hub()
    hub.phone(*PHONES, first=PHONES[:1])
    hub.console(MINE[:2])
    hub.tell()
    sids = {k: hub.key_up(k) for k in MINE[:1] + PHONES}
    assert all(sids.values())
    hub.post()
    assert len(hub.on_air()) == MAX_STREAMS
    new = hub.key_up(MINE[1])
    hub.post()
    assert new and MINE[1] in hub.on_air() and len(hub.on_air()) == MAX_STREAMS
    lost = [s for s in hub.relay.streams.values() if s.end is not None]
    assert [(s.channel, s.end["outcome"]) for s in lost] == [(PHONES[-1], "lost")]     # the newest, never ours first
    assert not lost[0].closed                                    # (not sending: its recording is named at once)


def test_a_phones_stream_displaced_before_its_first_post_is_not_left_sending():
    hub = Hub()
    hub.phone()
    hub.console(MINE[:MAX_STREAMS])
    hub.tell()
    assert all(hub.key_up(k) for k in PHONES + [MINE[0]])
    assert all(hub.key_up(k) for k in MINE[1:MAX_STREAMS])
    hub.post()
    assert hub.on_air() == MINE[:MAX_STREAMS]
    assert all(s.end is not None for s in hub.relay.streams.values() if s.channel in PHONES)


def test_the_hub_ranks_phones_streams_as_the_station_does():
    hub = Hub()
    hub.phone(*PHONES, first=PHONES[:1])
    hub.console(MINE[:1])
    rank = lambda k, e=False: hub.relay._rank(k, "p25", 0.0, e)         # noqa: E731
    assert rank(PHONES[1]) < rank(PHONES[0]) < rank(PHONES[1], True) < rank(MINE[0])


def test_a_slow_uplink_still_lets_a_console_take_a_phones_place():
    hub = Hub()
    hub.phone()
    hub.console(MINE[:2])
    hub.tell()
    assert hub.key_up(PHONES[0])
    hub.lane._slow = True
    assert hub.key_up(MINE[0])                                  # (the phones' one gives way)
    assert hub.lane.counts["cut"] == 1
    assert hub.key_up(MINE[1]) is None                          # (no phones' one left to give way)
    assert hub.key_up(PHONES[1]) is None


def fill(hub, keys):
    hub.tell()
    got = [hub.key_up(k) for k in keys]
    assert all(got)
    hub.post()
    return got


def end(hub, sids):
    for s in sids:
        hub.lane.end(s, {"outcome": "dropped", "clips": []})
    hub.post()


def test_waiting_names_a_channel_only_after_every_slot_has_been_full_for_a_while():
    hub = Hub()
    hub.phone()
    hub.console(MINE[:MAX_STREAMS])
    sids = fill(hub, MINE[:MAX_STREAMS])
    assert hub.relay.waiting(PHONES) == []
    hub.run(liveaudio.WAIT_ON_S - 1)
    assert hub.relay.waiting(PHONES) == []
    hub.run(1.1)
    assert hub.relay.waiting(PHONES) == PHONES
    assert hub.relay.waiting(MINE) == []                        # a console's channel is never a phone's business
    end(hub, sids[:1])                                          # one slot free for a moment: the names stay
    hub.run(liveaudio.WAIT_OFF_S - 1)
    assert hub.relay.waiting(PHONES) == PHONES
    sids[0] = fill(hub, MINE[:1])[0]
    hub.run(60)
    assert hub.relay.waiting(PHONES) == PHONES
    end(hub, sids)
    assert hub.relay.waiting(PHONES) == PHONES
    hub.run(liveaudio.WAIT_OFF_S + 0.1)
    assert hub.relay.waiting(PHONES) == []


def test_one_transmission_after_another_never_names_a_channel():
    hub = Hub()
    hub.phone()
    hub.console(MINE[:MAX_STREAMS])
    sids = fill(hub, MINE[:MAX_STREAMS])
    for _ in range(20):
        hub.run(liveaudio.WAIT_ON_S - 2)
        assert hub.relay.waiting(PHONES) == []
        end(hub, sids[:1])
        hub.run(0.5)
        sids[0] = fill(hub, MINE[:1])[0]


def test_a_channel_that_has_a_slot_or_could_take_one_is_not_named():
    hub = Hub()
    paging = "fm:South 2"
    hub.phone(*PHONES[:3], paging)
    hub.console(MINE[:MAX_STREAMS - 1])
    fill(hub, MINE[:MAX_STREAMS - 1] + PHONES[:1])
    hub.relay._kinds[paging] = "paging"                         # (heard before as paging: it outranks a phones' P25)
    hub.run(WAIT)
    assert hub.relay.waiting(PHONES[:3] + [paging]) == PHONES[1:3]


def test_several_phones_a_lapsed_lease_and_record_off():
    off = set()
    hub = Hub(record_ok=lambda k: k not in off)
    hub.phone(*PHONES[:4], lid="a")
    hub.want.phone("b", PHONES[3:], lease_s=30)
    hub.console(MINE[:1])
    assert hub.tell()["phone"] == PHONES
    off.add(PHONES[-1])
    hub.clock.t += 1
    sig = hub.tell()
    assert PHONES[-1] not in sig["channels"] and PHONES[-1] not in sig["phone"]
    hub.clock.t += 31
    hub.console(MINE[:1])
    assert hub.tell()["phone"] == PHONES[:4]
    hub.want.phone_end("a")
    assert "phone" not in hub.tell()


def test_the_record_switch_names_nothing():
    hub = Hub(record_ok=lambda k: k != PHONES[0])
    hub.phone()
    hub.console(MINE[:MAX_STREAMS])
    fill(hub, MINE[:MAX_STREAMS])
    hub.run(WAIT)
    assert hub.relay.waiting(PHONES) == PHONES[1:]


def test_the_want_with_phones_keys_is_the_contracts():
    from tests import contracts as c
    hub = Hub()
    hub.phone(*PHONES, first=PHONES[:2])
    sig = hub.tell()
    assert sig["phone_first"] == PHONES[:2]
    assert c.errors("station-live-answer", {"ok": True, "live_want": sig}) == []


def test_the_hub_asks_by_what_the_stations_status_says(tmp_path):
    from sizeup.cloud.station import STATION_CAPS
    from tests.test_cloud import HubRun, hub_cfg
    from tests.test_live_audio_hub import _post
    h = HubRun(hub_cfg(tmp_path))
    try:
        relay = h.app.hub.relay
        relay.want.known = None
        relay.want.phone("p", PHONES[:2] + MINE, lease_s=60)
        def post(caps):
            code, got = _post(h.url, "/api/station/state", {"at": time.time(), "talking": [], "paging": [],
                                                            "status": {"caps": caps}})
            assert code == 200
            return got["live_want"]
        assert "live_phone" in STATION_CAPS
        old = post(["live_audio"])
        assert len(old["channels"]) == MAX_STREAMS and "phone" not in old
        new = post(list(STATION_CAPS))
        assert len(new["channels"]) == len(new["phone"]) == 12
    finally:
        h.close()
