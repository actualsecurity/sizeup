"""The live-audio relay is observable (#1027): its counters per station, the app-log lines (stream start / end, `stop`,
the wanted set going empty and back, unwanted chunks, rate-limited), the "live 1h:" line next to "perf 1h:", and
GET /api/cad/perf's "live". Enough to prove from the hub alone that with no listener nothing is relayed and a station
following live_want stops within its lease. Synthetic ids only; nothing about a person or the audio in any of it."""

from __future__ import annotations

import json
import re

from sizeup import perf as perfmod
from sizeup.cloud import liveaudio
from sizeup.cloud.liveaudio import Relay, Want
from tests.live_fake_station import chunk, stream
from tests.test_live_audio_hub import Clock, body

PERSON = "who:maria.example@example.org"
LINES_OK = re.compile(r"[A-Za-z0-9 _:.=,;()+/\[\]>-]*")


def make(clock=None):
    clock = clock or Clock()
    lines: list[str] = []
    return Relay(Want(clock=clock), clock=clock, log=lines.append), clock, lines


def clip_end(sid):
    return {"outcome": "clip", "clips": [{"id": sid, "offset_s": 0, "dur_s": 0.25}]}


def test_no_listener_chunks_are_dropped_counted_and_logged_once():
    r, clock, lines = make()
    for _ in range(5):                                           # a station that keeps posting (it never heard live_want)
        r.ingest(body(seqs=range(4)), "home")
        clock.t += 1
    t = r.stats.totals()["home"]
    assert t["posts"] == 5 and t["relayed"] == 0 and t["drop_unwanted"] == 20 and t["created"] == 0
    assert t["stop_unwanted"] == 5                               # told to stop in every answer
    assert [x for x in lines if "unwanted" in x and "dropped" in x] == [
        "live: station=home chunks dropped as unwanted n=4 (no listener wants the channel)"]
    assert sum("stop sent" in x for x in lines) == 1             # one line per sid, not one per answer
    clock.t += 61                                                # a minute on: said again, with what piled up since
    r.ingest(body(sid="FG1-1800000099000", seqs=[0, 1]), "home")
    assert lines[-1] == "live: station=home chunks dropped as unwanted n=18 (no listener wants the channel)"   # (what piled up, and these)


def test_after_the_last_listener_leaves_the_set_empties_within_the_lease_and_the_posts_stop():
    r, clock, lines = make()
    r.want.heartbeat("tab-a", PERSON, ["fm:FG1"], True)
    known, seq, last_answer = r.want.signal()["channels"], 0, clock.t
    assert known == ["fm:FG1"]
    left_at = None
    for second in range(40):
        if second == 10:                                         # Listen off (or the tab closed): no more heartbeats
            r.want.heartbeat("tab-a", PERSON, [], True)
            left_at = clock.t
        if left_at is None:
            r.want.heartbeat("tab-a", PERSON, ["fm:FG1"], True)
        # the station: posts while its last answer's live_want (held for lease_s) names the channel
        if known and clock.t - last_answer <= liveaudio.LEASE_S:
            ans = r.ingest(body(sid=f"FG1-{1_800_000_000_000 + seq // 8 * 1000}", seqs=[seq % 8]), "home")
            seq += 1
            known, last_answer = r.want.signal()["channels"], clock.t
        clock.t += 1
    assert left_at is not None
    assert r.want.size() == 0 and r.want.changed_at > 0
    window = r.stats.posts_per_min("home", 1)[0] + r.stats.posts_per_min("home", 2)[0]
    posts_after = r.stats.totals()["home"]["posts"]
    assert posts_after < 40 and window == posts_after            # (all of it in the last two minutes)
    # the last post came within the lease (+ the grace) of the last listener leaving
    last_post = r.stats.last_post("home")
    assert last_post - left_at <= liveaudio.WANT_GRACE_S + 1.5
    assert any("wanted set empty -> 1 channel" in x for x in lines) and any("wanted set -> empty" in x for x in lines)
    snap = r.live_snapshot()
    assert snap["wanted"] == 0 and snap["listeners"] == 0 and snap["stations"]["home"]["last_post_age_s"] > 10


def test_stream_start_and_end_lines_carry_the_outcome_duration_and_chunks():
    r, clock, lines = make()
    r.want.heartbeat("tab-a", PERSON, ["fm:FG1", "fm:FG2", "fm:FG3"], True)
    r.ingest(body(seqs=[0, 1, 2]), "home")
    clock.t += 2
    r.ingest(body(seqs=[3], end=clip_end("FG1-1800000000000")), "home")
    r.ingest(body(sid="FG2-1800000000500", label="FG2", seqs=[0], end={"outcome": "dropped", "clips": []}), "home")
    r.ingest(body(sid="FG3-1800000001000", label="FG3", seqs=[0]), "home")
    clock.t += liveaudio.IDLE_LOST_S + 1
    r.want.heartbeat("tab-a", PERSON, ["fm:FG1", "fm:FG2", "fm:FG3"], True)
    r.sweep()
    assert "live: stream start sid=FG1-1800000000000 kind=fm" in lines
    assert "live: stream end sid=FG1-1800000000000 kind=fm outcome=clip dur=2.0s chunks=4" in lines
    assert any(x.startswith("live: stream end sid=FG2-1800000000500 kind=fm outcome=dropped") for x in lines)
    assert any(x.startswith("live: stream end sid=FG3-1800000001000 kind=fm outcome=lost") and x.endswith("chunks=1 reason=idle") for x in lines)
    t = r.stats.totals()["home"]
    assert (t["created"], t["end_clip"], t["end_dropped"], t["end_lost"], t["relayed"]) == (3, 1, 1, 1, 6)
    line = r.live_line(300)
    assert line.startswith("live 5m: wanted=3 listeners=1 gets=0 home[posts=4 last=") and "streams=3 ended[clip=1 dropped=1 lost=1]" in line


def test_a_stop_for_record_off_after_end_and_the_cap_is_counted_by_reason(monkeypatch):
    r, clock, lines = make()
    r.want.record_ok = lambda k: k != "FG2"
    r.want.heartbeat("tab-a", PERSON, ["fm:FG1", "fm:FG2"], True)
    r.ingest(body(seqs=[0], end=clip_end("FG1-1800000000000")), "home")
    r.ingest(body(seqs=[1]), "home")                             # after its end
    r.ingest(body(sid="FG2-1800000000500", label="FG2", seqs=[0]), "home")
    t = r.stats.totals()["home"]
    assert t["stop_after_end"] == 1 and t["stop_record_off"] == 1 and t["drop_after_end"] == 1 and t["drop_record_off"] == 1
    assert "live: stop sent sid=FG1-1800000000000 reason=after_end" in lines
    assert "live: stop sent sid=FG2-1800000000500 reason=record_off" in lines


def test_the_counters_and_the_log_stay_bounded(monkeypatch):
    r, clock, lines = make()
    r.want.heartbeat("tab-a", PERSON, ["fm:FG1"], True)
    r.ingest(body(seqs=[0]), "home")
    for i in range(100):                                         # many stations (a runaway or a hostile name)
        r.ingest(body(seqs=[0]), f"st{i}")
    r.ingest(body(seqs=[0]), PERSON)
    assert len(r.stats.stations) <= liveaudio.STAT_MAX_STATIONS + 1
    assert "other" in r.stats.stations and "home" in r.stats.stations
    for m in range(liveaudio.STAT_MINUTES * 2):                  # a long run
        clock.t += 60
        r.ingest(body(seqs=[0]), "home")
    assert all(len(row["min"]) <= liveaudio.STAT_MINUTES for row in r.stats.stations.values())
    assert set(r.stats.totals()["home"]) == set(liveaudio.STAT_KEYS)
    # a flood of streams: at most LOG_BURST start lines and stop lines in a minute, the rest counted
    r2, clock2, lines2 = make()
    r2.want.heartbeat("tab-a", PERSON, ["fm:FG1"], True)
    monkeypatch.setattr(liveaudio, "MAX_STREAMS", 10_000)
    monkeypatch.setattr(liveaudio, "MAX_HELD", 10_000)
    for i in range(200):
        r2.ingest(body(sid=f"FG1-18000000{i:05d}", seqs=[0], end=clip_end(f"FG1-18000000{i:05d}")), "home")
    assert sum("stream start" in x for x in lines2) == liveaudio.LOG_BURST
    assert sum("stream end" in x for x in lines2) == liveaudio.LOG_BURST
    assert r2.stats.totals()["home"]["created"] == 200 and r2.stats.totals()["home"]["end_clip"] == 200
    clock2.t += 61
    r2.ingest(body(sid="FG1-1800099999999", seqs=[0]), "home")
    assert any("stream start" in x and "(+180 suppressed)" in x for x in lines2)
    assert len(r2._stop_logged) <= liveaudio.STOP_LOGGED and len(r2._lw) <= liveaudio.LOG_KEYS
    r3, clock3, _ = make()
    for i in range(liveaudio.MAX_REFUSED + 50):
        r3.ingest(body(sid=f"FG1-17{i:08d}", seqs=[0]), "home")
    assert len(r3.refused) <= liveaudio.MAX_REFUSED and len(r3.refused_why) <= liveaudio.MAX_REFUSED
    assert len(r3._stop_logged) <= liveaudio.STOP_LOGGED


def test_nothing_sensitive_in_the_lines_the_api_or_the_card():
    r, clock, lines = make()
    r.want.heartbeat("tab-a", PERSON, ["fm:FG1"], True)
    r.ingest(body(seqs=[0, 1], end=clip_end("FG1-1800000000000")), "home")
    r.ingest(body(sid="FG2-1800000000500", label="FG2", seqs=[0]), "maria.example@example.org")
    r.want.heartbeat("tab-a", PERSON, [], True)
    clock.t += 30
    r.sweep()
    r.admit(PERSON)
    texts = lines + [r.live_line(300) or "", r.live_line(3600) or "", json.dumps(r.live_snapshot())]
    for x in texts:
        assert "maria" not in x and "example.org" not in x and "who:" not in x and "ip:" not in x and "@" not in x, x
        assert "data" not in x.lower().split() and "\n" not in x
    for x in lines:
        assert LINES_OK.fullmatch(x), x
    js = open("sizeup/web/static/health.js").read()
    card = js[js.index("const lv = d.live;"):js.index('if (profileSaid) kids.push')]
    assert "email" not in card and "who" not in card and ".data" not in card


def test_the_live_line_follows_the_perf_lines_and_the_api_has_a_live_field(monkeypatch):
    r, clock, lines = make()
    lines_perf, now = [], [0.0]
    p = perfmod.Perf(log=lines_perf.append, tick_s=3600, vcpu=0.5, mono=lambda: now[0], clock=lambda: 1_800_000_000.0)
    monkeypatch.setattr(p.threads, "read", lambda tids=None: {})
    p.start()
    try:
        for _ in range(perfmod.HOUR_TICKS):                      # nothing live, nothing wanted: no live line at all
            now[0] += 60.0
            p.tick()
        assert not any(x.startswith("live ") for x in lines_perf) and p.snapshot()["live"] is None
        p.live_src = r
        r.want.heartbeat("tab-a", PERSON, ["fm:FG1"], True)
        r.ingest(body(seqs=[0, 1]), "home")
        lines_perf.clear()
        for _ in range(perfmod.HOUR_TICKS):
            now[0] += 60.0
            p.tick()
        assert [x.split(":")[0] for x in lines_perf] == ["perf 1h", "live 1h"]
        assert lines_perf[-1].startswith("live 1h: wanted=1 listeners=1 gets=0 home[posts=1 last=")
        live = p.snapshot()["live"]
        assert live["wanted"] == 1 and live["stations"]["home"]["total"]["relayed"] == 2
        json.dumps(live)
    finally:
        p.stop()


def test_a_lease_running_out_with_a_stream_on_air_is_counted_and_logged_an_explicit_leave_is_not():
    """fix/live-lapse: a listener whose heartbeat stopped (its lease ran out) while a stream was on air on its channel
    is a want lapse: counted (want_lapsed) and logged, in the "live" line too. Listen off ([]) is not a lapse."""
    r, clock, lines = make()
    r.want.heartbeat("tab-a", PERSON, ["fm:FG1"], True)
    r.ingest(body(seqs=[0, 1]), "home")                          # a stream on air on FG1
    clock.t += liveaudio.LISTENER_LEASE_S + 0.5                  # no heartbeat for the lease
    assert r.want.size() == 0
    assert r.stats.totals()["home"]["want_lapsed"] == 1
    assert any("listener lease ran out with a stream on air sid=" in x for x in lines), lines
    assert "want_lapsed=1" in r.live_line(300)
    r2, clock2, _ = make()                                       # Listen off mid-stream: said, not lapsed
    r2.want.heartbeat("tab-a", PERSON, ["fm:FG1"], True)
    r2.ingest(body(seqs=[0, 1]), "home")
    r2.want.heartbeat("tab-a", PERSON, [], True)
    clock2.t += liveaudio.LISTENER_LEASE_S + 0.5
    assert r2.want.size() == 0 and r2.stats.totals()["home"]["want_lapsed"] == 0
    r3, clock3, _ = make()                                       # a lapse with nothing on air: not counted
    r3.want.heartbeat("tab-a", PERSON, ["fm:FG1"], True)
    clock3.t += liveaudio.LISTENER_LEASE_S + 0.5
    assert r3.want.size() == 0 and not r3.stats.totals().get("home")


def test_a_lapse_is_counted_only_when_nobody_else_wants_the_channel_and_its_stream_is_on_air(monkeypatch):
    """want_lapsed is judged against what any listener still wants (before Record off and the cap) and only for a
    stream still on air."""
    r, clock, _ = make()
    r.want.heartbeat("tab-a", PERSON, ["fm:FG1"], True)
    r.want.heartbeat("tab-b", "who:other.example@example.org", ["fm:FG1"], True)
    r.ingest(body(seqs=[0, 1]), "home")
    clock.t += liveaudio.LISTENER_LEASE_S - 1
    r.want.heartbeat("tab-b", "who:other.example@example.org", ["fm:FG1"], True)      # b goes on, a lapses
    clock.t += 1.5
    assert r.want.size() == 1 and r.want.listeners() == 1
    assert r.stats.totals()["home"]["want_lapsed"] == 0
    r2, clock2, _ = make()                                       # its stream already ended (clip): not a lapse
    r2.want.heartbeat("tab-a", PERSON, ["fm:FG1"], True)
    r2.ingest(body(seqs=[0, 1], end={"outcome": "clip", "clips": [{"id": "FG1-1800000000000", "offset_s": 0, "dur_s": 0.5}]}),
              "home")
    clock2.t += liveaudio.LISTENER_LEASE_S + 0.5
    assert r2.want.size() == 0 and r2.stats.totals()["home"]["want_lapsed"] == 0
    # judged before the cap: b still wants FG1, which the cap (1 channel, b's Priority FG2 first) leaves out of the set
    r3, clock3, _ = make()
    other = "who:other.example@example.org"
    r3.want.heartbeat("tab-a", PERSON, ["fm:FG1"], True)
    r3.want.heartbeat("tab-b", other, ["fm:FG1", "fm:FG2"], True, priority=["fm:FG2"])
    r3.ingest(body(seqs=[0, 1]), "home")
    clock3.t += liveaudio.LISTENER_LEASE_S - 1
    r3.want.heartbeat("tab-b", other, ["fm:FG1", "fm:FG2"], True, priority=["fm:FG2"])
    monkeypatch.setattr(liveaudio, "MAX_WANT_CHANNELS", 1)
    clock3.t += 1.5                                              # a lapses
    assert r3.want.signal()["channels"] == ["fm:FG2"] and r3.want.listeners() == 1
    assert r3.stats.totals()["home"]["want_lapsed"] == 0


def diff_lines(lines):
    return [x for x in lines if x.startswith("live: wanted set") and "->" in x and "(" in x and "empty" not in x]


def test_wanted_set_diff_lines_name_added_removed_and_level_changes():
    r, clock, lines = make()
    r.want.heartbeat("tab-a", PERSON, ["fm:FG1", "fm:South 2"], True)
    r.want.heartbeat("tab-b", "who:other.example@example.org", ["fm:FG2"], True)
    assert "live: wanted set 0 -> 2 (+FG1, +South 2)" in lines and "live: wanted set 2 -> 3 (+FG2)" in lines
    r.want.heartbeat("tab-a", PERSON, ["fm:FG1", "fm:South 2"], True, priority=["fm:South 2"])
    assert lines[-1] == "live: wanted set 3 -> 3 (South 2 normal->priority)"
    r.want.heartbeat("tab-a", PERSON, ["fm:FG1"], True)
    assert lines[-1] == "live: wanted set 3 -> 2 (-South 2)"
    assert any("empty ->" in x for x in lines)                   # the edge lines stay
    clock.t += 1
    r.want.heartbeat("tab-a", PERSON, [], True)
    r.want.heartbeat("tab-b", "who:other.example@example.org", [], True)
    assert "live: wanted set 2 -> 1 (-FG1)" in lines and "live: wanted set 1 -> 0 (-FG2)" in lines and any("-> empty" in x for x in lines)


def test_wanted_set_diff_uses_the_hub_resolver_and_falls_back_to_the_key():
    r, clock, lines = make()
    r.name_of = lambda k: {"p25:mrrs:9": "Dispatch A"}.get(k, "")
    r.want.heartbeat("t", PERSON, ["p25:mrrs:9", "fm:FG1"], True)
    assert lines[0] == "live: wanted set 0 -> 2 (+fm:FG1, +Dispatch A)"
    r2, _, l2 = make()
    r2.name_of = lambda k: 1 / 0
    r2.want.heartbeat("t", PERSON, ["fm:FG1"], True)
    assert l2[0] == "live: wanted set 0 -> 1 (+fm:FG1)"


def test_wanted_set_diff_lines_are_rate_limited_with_a_suppressed_count():
    r, clock, lines = make()
    for i in range(30):
        r.want.heartbeat("t", PERSON, ["fm:FG1"] if i % 2 == 0 else ["fm:FG2"], True)
    assert len(diff_lines(lines)) == liveaudio.LOG_BURST
    clock.t += liveaudio.LOG_WINDOW_S + 1
    r.want.heartbeat("t", PERSON, ["fm:FG1"], True)
    assert diff_lines(lines)[-1].endswith("(+10 suppressed)"), lines[-3:]


def test_the_debug_read_lists_each_listeners_wants_without_a_person():
    r, clock, lines = make()
    r.want.heartbeat("tab-a", PERSON, ["fm:FG1", "fm:South 2"], True, priority=["fm:South 2"])
    r.want.heartbeat("tab-b", "who:other.example@example.org", ["fm:FG1"], True)
    r.ingest(body(seqs=[0]), "home")
    w = r.live_snapshot()["want"]
    assert len(w["listeners"]) == 2 and len({x["listener"] for x in w["listeners"]}) == 2
    a = next(x for x in w["listeners"] if len(x["channels"]) == 2)
    assert a["channels"] == [{"key": "fm:FG1", "level": "normal"}, {"key": "fm:South 2", "level": "priority"}]
    assert a["lease_left_s"] == liveaudio.LISTENER_LEASE_S
    sent = w["sent"]["home"]
    assert sent["rev"] == r.want.signal()["rev"] and [c["name"] for c in sent["channels"]] == ["FG1", "South 2"]
    assert sent["priority"] == ["fm:South 2"]
    dump = json.dumps(w)
    assert "example" not in dump and "who:" not in dump and "tab-a" not in dump and "tab-b" not in dump
