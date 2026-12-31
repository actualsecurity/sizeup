"""Pairing the stations' copies of one transmission and scoring them (sizeup/cloud/copies.py, #1071 H5a). Every name,
number and sound here is invented; the events have the shape the station sends (sizeup/app.py, contracts/)."""

from __future__ import annotations

import json
import random
import sqlite3
import threading
import time

import numpy as np
import pytest

from sizeup.cloud import copies as mod
from sizeup.cloud.copies import Copies, correlate, scores, signal
from sizeup.cloud.hubstore import MonitorDb
from tests.copies_synth import clip, heard, speech

T0 = 1_800_000_000.0
A, B = "st-a", "st-b"
FG = "fm:Test 1"


class Rig:
    """A Copies with a hand-moved clock and no thread."""

    def __init__(self, path=":memory:", running=lambda s, k: True, **kw):
        self.now, self.lines, self.n = T0, [], 0
        kw.setdefault("stations", lambda: [A, B])
        self.db = MonitorDb(path) if isinstance(path, str) or not hasattr(path, "db") else path
        self.c = Copies(self.db, self.lines.append, lambda: self.now, running=running, thread=False, **kw)

    def fm(self, station, at, secs, audio=None, level=20.0, skew=0.0, label="Test 1", came=2.0, **kw):
        self.n += 1
        d = {"id": f"x-{self.n}", "source": label, "start": at - skew, "end": at + secs - skew, "text": "", "raw": "",
             "status": "done", "unit": "", "talkgroup": None, "rig": "", "radio_id": "",
             "q": {"q20": level - 2, "q50": level, "dropouts": 0.0, "clip": 0.0}, **kw}
        self.send(station, "traffic", d, audio, skew, at + secs + came)

    def p25(self, station, at, secs, err=0, src=None, audio=None, tg=9001, per_tx=True, **kw):
        q = {"err": err, "spk": 0, **({"samples": int(secs * 8000)} if per_tx else {}), **({"src": src} if src else {})}
        self.fm(station, at, secs, audio, talkgroup=tg, radio_id=str(src or ""), q=q, fm=False, **kw)

    def page(self, station, at, secs, tones, audio=None, level=20.0, **kw):
        self.n += 1
        d = {"id": f"p{self.n}", "label": "Test Page", "mhz": 150.0, "start": at, "end": at + secs, "kind": "page",
             "status": "pending", "quieting_db": level, "q": {"q20": level, "q50": level},
             "tones": [{"kind": "pair", "a_hz": a, "b_hz": b, "names": [], "start": s, "end": s + 4} for a, b, s in tones], **kw}
        self.send(station, "page", d, audio, 0.0, at + secs + 4)

    def send(self, station, kind, d, audio, skew, now):
        self.now = max(self.now, now)
        self.c.note(station, station == A, kind, d, audio, skew, now)

    def settle(self, more=0.0):
        self.c.step(self.now)
        self.now += mod.WAIT_S + 10 + more
        self.c.step(self.now)
        self.now += mod.MISS_S + 10
        self.c.step(self.now)

    def day(self, key=FG):
        row = next(r for r in self.c.report(self.now) if r["channel"] == key)
        return {s["station"]: s["day"] for s in row["stations"]}


@pytest.fixture
def rig():
    return Rig()


def both(r, i, secs=3.0, la=20.0, lb=20.0, gap=30.0, audio=False, **kw):
    """One transmission at both stations."""
    at = T0 + i * gap
    x = speech(i, secs) if audio else None
    r.fm(A, at, secs, clip(heard(x, 1)) if audio else None, la, **kw)
    r.fm(B, at + 0.1, secs, clip(heard(x, 2, 8, 0.4)) if audio else None, lb, **kw)


# -- pairing -------------------------------------------------------------------------------------------------------------

def test_the_same_transmission_with_an_offset_noise_and_another_gain(rig):
    x = speech(1, 5)
    rig.fm(A, T0, 5, clip(heard(x, 1, 20)), 25)
    rig.fm(B, T0 + 0.9, 4.4, clip(heard(x, 2, 3, 0.2, late=0.6, ppm=30)), 15, came=9)    # opened 0.6 s late, 0.3 s of clock
    rig.settle()
    d = rig.day()
    assert (d[A]["heard"], d[B]["heard"], d[A]["missed"], d[B]["missed"]) == (1, 1, 0, 0)
    assert (d[A]["better_pct"], d[B]["worse_pct"]) == (100, 100)
    assert d[B]["diff"] == pytest.approx(-11, abs=0.5)          # 10 dB, and 12 % of it not heard
    assert d[B]["start_s"] == pytest.approx(0.3, abs=0.06)      # the audio says how far the clocks are apart
    assert d[A]["r"] > 0.7 and d[B]["later_s"] == pytest.approx(7.3, abs=0.5)


def test_two_transmissions_close_together_are_not_one(rig):
    """Each station heard another one (the nearer radio): neither is a pair, and neither station was deaf."""
    rig.fm(A, T0, 4, clip(heard(speech(1, 4), 1)))
    rig.fm(B, T0 + 0.4, 4, clip(heard(speech(2, 4), 2)))
    rig.settle()
    d = rig.day()
    assert d[A]["compared"] == d[B]["compared"] == 0
    assert (d[A]["missed"], d[B]["missed"], d[A]["unsure"], d[B]["unsure"]) == (0, 0, 1, 1)


def test_quick_answers_pair_each_with_its_own(rig):
    for i in range(6):
        x = speech(i, 1.2)
        rig.fm(A, T0 + i * 1.6, 1.2, clip(heard(x, 2 * i)))
        rig.fm(B, T0 + i * 1.6 + 0.5, 1.2, clip(heard(x, 2 * i + 1, 6)))
    rig.settle()
    assert rig.day()[A]["heard"] == 6 and rig.day()[A]["compared"] == 6 and rig.day()[B]["missed"] == 0
    assert rig.day()[B]["start_s"] == pytest.approx(0.5, abs=0.1)


def test_one_stations_one_is_anothers_two(rig):
    x = speech(3, 9)
    rig.fm(A, T0, 9, clip(heard(x, 1)))
    rig.fm(B, T0 + 0.1, 4, clip(heard(x, 2, cut=5)))
    rig.fm(B, T0 + 4.3, 4.8, clip(heard(x, 3, late=4.2)))
    rig.settle()
    d = rig.day()
    assert (d[A]["heard"], d[B]["heard"], d[A]["compared"], d[B]["missed"]) == (1, 1, 1, 0)
    assert abs(d[A]["diff"]) <= 1                               # only the 0.2 s between B's two is not covered


def test_a_second_talker_inside_a_run_on_copy_pairs_too(rig):
    x, y = speech(4, 4), speech(5, 4)
    rig.fm(A, T0, 8, clip(heard(np.concatenate((x, y)), 1)), radio_id="1234")
    rig.fm(B, T0, 4, clip(heard(x, 2)), radio_id="1234")
    rig.fm(B, T0 + 4, 4, clip(heard(y, 3)), radio_id="5678")
    rig.settle()
    assert rig.day()[A]["heard"] == rig.day()[B]["heard"] == rig.day()[A]["compared"] == 1


def test_without_audio_the_times_settle_it_only_with_good_clocks(rig):
    both(rig, 0)
    rig.settle()
    assert rig.day()[A]["compared"] == 1
    r = Rig()
    for i in range(6):
        r.fm(B, T0 - 20 + i, 0.5, skew=0.3 * (i % 2), label="Other", came=0)         # its skew moves by 0.3 s
    both(r, 0)
    r.settle()
    assert r.day()[A]["compared"] == 0


def test_p25_by_radio_id_needs_no_audio_and_without_one_the_audio(rig):
    key = "p25:westchester:9001"
    rig.p25(A, T0, 4, err=2, src=701)
    rig.p25(B, T0 + 0.3, 3.8, err=40, src=701)
    x, y = speech(7, 4), speech(8, 4)
    rig.p25(A, T0 + 20, 4, audio=clip(heard(x, 1), 16000))
    rig.p25(B, T0 + 20.2, 4, audio=clip(heard(x, 2)))
    rig.p25(A, T0 + 40, 4, audio=clip(heard(x, 1)))             # not one: other words
    rig.p25(B, T0 + 40.2, 4, audio=clip(heard(y, 2)))
    rig.c.step(rig.now)
    assert rig.c._hour["compared"] == 2                         # (the ids settled the first)
    rig.settle()
    d = rig.day(key)
    assert (d[A]["heard"], d[A]["compared"], d[A]["better_pct"], d[B]["better_pct"]) == (3, 2, 50, 0)


def test_p25_another_id_is_another_transmission_unless_the_audio_is_the_same(rig):
    key = "p25:westchester:9001"
    rig.p25(A, T0, 4, src=701)
    rig.p25(B, T0 + 0.1, 4, src=702)
    x = speech(9, 4)
    rig.p25(A, T0 + 60, 4, src=701, audio=clip(heard(x, 1)))
    rig.p25(B, T0 + 60, 4, src=999701, audio=clip(heard(x, 2)))     # a Phase 2 alias of it
    rig.settle()
    assert rig.day(key)[A]["compared"] == 1 and rig.day(key)[A]["heard"] == 2


def test_another_systems_talkgroup_is_another_channel(rig):
    rig.p25(A, T0, 4, src=701)
    rig.p25(B, T0, 4, src=701, system="other")
    rig.settle()
    assert {r["channel"] for r in rig.c.report(rig.now)} == {"p25:westchester:9001", "p25:other:9001"}


def test_pages_pair_by_their_tones(rig):
    rig.page(A, T0, 20, [(600.9, 799.0, 1.0)], level=20)
    rig.page(B, T0 + 1.5, 18.5, [(601.5, 798.0, 0.0)], level=30)        # opened late, inside the first tone
    rig.page(A, T0 + 100, 20, [(600.9, 799.0, 1.0)])
    rig.page(B, T0 + 100.2, 20, [(900.0, 1100.0, 1.0)])                 # another page
    rig.settle()
    d = rig.day("fm:Test Page")
    assert (d[A]["heard"], d[A]["compared"], d[B]["better_pct"]) == (2, 1, 100)
    assert rig.lines == [] and d[B]["unsure"] == 1


def test_a_page_and_a_copy_whose_tones_were_not_decoded(rig):
    x = speech(11, 12)
    rig.page(A, T0, 12, [(600.9, 799.0, 1.0)], clip(heard(x, 1)))
    rig.page(B, T0 + 0.4, 12, [], clip(heard(x, 2, 0)), kind="voice")
    rig.settle()
    assert rig.day("fm:Test Page")[B]["compared"] == 1


def test_a_shared_label_is_exact_and_report_says_when_only_one_has_it(rig):
    rig.fm(A, T0, 3, label="Test 1")
    rig.fm(B, T0, 3, label="Test1")
    rig.c.running = lambda s, k: k == ("fm:Test 1" if s == A else "fm:Test1")
    rig.settle()
    rows = {r["channel"]: r for r in rig.c.report(rig.now)}
    assert rows["fm:Test 1"]["only"] == A and rows["fm:Test1"]["only"] == B
    assert rows["fm:Test 1"]["best"] is None and rows["fm:Test 1"]["why"] == "only st-a has it"


# -- the audio itself ----------------------------------------------------------------------------------------------------

def test_a_small_sweep_of_the_threshold():
    """The PR has the larger one: no false pair, none missed down to 0 dB, and the lag to 20 ms."""
    for i, secs in enumerate((0.8, 1.5, 4)):
        for k in range(4):
            x = speech(100 * i + k, secs)
            one, two = (signal(clip(heard(x, 1, 20))), signal(clip(heard(x, 2, 0, 0.3, late=0.1 * secs, ppm=40))))
            r, dt = correlate(one, two, 0.1 * secs + 0.5)
            assert r >= mod.STRONG_R and dt == pytest.approx(-0.5, abs=0.02)
            other = signal(clip(heard(speech(9000 + 100 * i + k, secs * 0.9), 3, 20)))
            assert correlate(one, other, 0.2)[0] < mod.MIN_R


def test_signal_takes_both_rates_and_refuses_the_rest():
    x = speech(1, 2)
    assert len(signal(clip(x))) == 16000 and len(signal(clip(x[::2], 8000))) == 16000
    for bad in (b"", b"RIFF", b"\0" * 5000, clip(x[:100]), clip(np.zeros(RATE_S))):
        assert signal(bad) is None
    assert len(signal(clip(np.tile(x, 40)))) == mod.MAX_AUDIO_S * 8000


RATE_S = 16000


# -- scores --------------------------------------------------------------------------------------------------------------

def test_scores_by_the_formulas():
    fm = {"q20": 10, "q50": 20, "dropouts": 0.2, "clip": 0.1}
    assert scores("fm", {A: ([(fm, 3)], 0.5)})[A] == pytest.approx(10 + 5 - 3 - 3 - 5)
    air = {"carrier": 12, "snr": 10, "weak": False}
    assert scores("airband", {A: ([(air, 3)], 1), B: ([({**air, "weak": True}, 3)], 0.9)}) == {A: 17, B: pytest.approx(6)}
    p = {"err": 6, "spk": 4, "samples": 16000, "src": True}
    assert scores("p25", {A: ([(p, 5)], 1), B: ([({**p, "src": False}, 5)], 0.8)}) == {A: -4, B: pytest.approx(-7)}


def test_a_number_only_one_has_counts_for_neither():
    full, bare = {"q20": 10, "q50": 20, "dropouts": 0.5, "clip": 0.1}, {"q20": None, "q50": 20, "dropouts": None, "clip": None}
    assert scores("fm", {A: ([(full, 3)], 1), B: ([(bare, 3)], 1)}) == {A: 20, B: 20}
    # errors per sample only when every copy has its samples, else per second of the clip
    p = {"err": 8, "spk": 0, "src": True}
    assert scores("p25", {A: ([({**p, "samples": 8000}, 4)], 1), B: ([({**p, "samples": None}, 4)], 1)}) == {A: -2, B: -2}


def test_a_copy_without_q_is_heard_but_neither_better_nor_worse(rig):
    rig.fm(A, T0, 3)
    rig.fm(B, T0, 3, q=None)
    rig.settle()
    d = rig.day()
    assert (d[B]["heard"], d[B]["missed"], d[A]["compared"], d[B]["compared"]) == (1, 0, 0, 0)


# -- missed --------------------------------------------------------------------------------------------------------------

def test_a_station_deaf_on_one_channel(rig):
    for i in range(14):
        rig.fm(A, T0 + i * 40, 3)
        both(rig, i, gap=40, label="Test 2")
    rig.settle()
    d = rig.day()
    assert (d[A]["heard"], d[B]["heard"], d[B]["missed"], d[B]["missed_pct"]) == (14, 0, 14, 100)
    b = rig.c.best(FG, rig.now)
    assert b["best"] == A and b[B]["missed"] == 14 and "st-b missed 14" in b["why"]
    assert rig.c.best("fm:Test 2", rig.now)["best"] is None     # as good as each other there


def test_a_station_that_sends_nothing_at_all_is_seen_when_the_hub_names_it():
    """Its antenna off: it says every channel runs."""
    r = Rig()
    for i in range(12):
        r.fm(A, T0 + i * 40, 3)
    r.settle()
    assert r.day()[B]["missed"] == 12 and r.c.best(FG, r.now)["best"] == A


@pytest.mark.parametrize("running", [None, lambda s, k: None, lambda s, k: s == A, lambda s, k: 1 / 0])
def test_nothing_is_missed_by_a_station_not_known_to_run_the_channel(running):
    r = Rig(running=running)
    for i in range(12):
        r.fm(A, T0 + i * 40, 3)
    r.settle()
    assert B not in r.day() and r.c.best(FG, r.now)["best"] is None


def test_noise_openings_are_nobodys_miss(rig):
    rig.fm(B, T0 - 50, 3, label="Other")
    rig.fm(A, T0, 0.4)                                          # a click
    rig.fm(A, T0 + 20, 4, status="no_speech")
    rig.fm(A, T0 + 40, 4, level=6)
    rig.settle()
    assert B not in rig.day() and rig.day()[A]["heard"] == 3


def test_a_late_copy_is_heard_and_no_miss(rig):
    rig.fm(B, T0 - 50, 3, label="Other")
    rig.fm(A, T0, 3)
    rig.c.step(rig.now)
    rig.now += 200
    rig.c.step(rig.now)
    rig.fm(B, T0, 3, came=300)                                  # its outbox was behind
    rig.settle()
    assert (rig.day()[B]["heard"], rig.day()[B]["missed"], rig.day()[B]["unsure"]) == (1, 0, 1)


# -- clocks --------------------------------------------------------------------------------------------------------------

def test_a_clock_that_is_wrong_is_said_not_guessed(rig):
    for i in range(12):
        x = speech(i, 3)
        rig.fm(A, T0 + i * 40, 3, clip(heard(x, 1)), 30)
        rig.fm(B, T0 + i * 40 + 4, 3, clip(heard(x, 2)), 10)    # 4 s off, and the hub's skew does not know
    rig.settle()
    d = rig.day()
    assert d[A]["compared"] == 12 and d[B]["missed"] == d[A]["missed"] == 0
    assert d[B]["start_s"] == pytest.approx(4, abs=0.1)
    b = rig.c.best(FG, rig.now)
    assert b["best"] is None and b["why"].startswith("clock: ") and "4.0 s off" in b["why"]


def test_a_skew_that_moves_stops_misses_and_the_choice(rig):
    for i in range(12):
        rig.fm(A, T0 + i * 40, 3)
        rig.fm(B, T0 + i * 40 + 20, 3, skew=2.5 * (i % 2), label="Other")
        rig.c.step(rig.now)
    rig.now += mod.WAIT_S + 5
    rig.c.step(rig.now)
    for i in range(12, 34):
        rig.fm(B, T0 + i * 40 + 20, 3, skew=2.5 * (i % 2), label="Other")
        rig.c.step(rig.now)
    assert B not in rig.day() or rig.day()[B]["missed"] == 0
    assert "moves by 2.5 s" in rig.c._clocks[B][1]


def test_one_slow_post_is_not_a_wrong_clock(rig):
    for i in range(10):
        both(rig, i, skew=1.8 if i == 5 else 0.1 + 0.01 * i)
    rig.settle()
    assert rig.c._clocks[A][1] == rig.c._clocks[B][1] == ""


def test_plenty_on_both_and_nothing_the_same_is_no_verdict(rig):
    for i in range(14):
        rig.fm(A, T0 + i * 60, 3)
        rig.fm(B, T0 + i * 60 + 25, 3)
    rig.settle()
    b = rig.c.best(FG, rig.now)
    assert b["best"] is None and "do not match" in b["why"]


# -- the better one ------------------------------------------------------------------------------------------------------

def test_best_needs_enough(rig):
    for i in range(9):
        both(rig, i, la=30, lb=15, gap=60)
    rig.settle()
    b = rig.c.best(FG, rig.now)
    assert b["best"] is None and b["why"].startswith("not enough yet: 9") and b[A]["n"] == 9
    r = Rig()
    for i in range(12):                                         # twelve, all within two minutes
        both(r, i, la=30, lb=15, gap=10)
    r.settle()
    assert r.c.best(FG, r.now)["why"].startswith("not enough yet: 12")
    assert rig.c.best("fm:Nobody", rig.now) == {"best": None, "why": "nothing heard"}


def test_best_does_not_flap(rig):
    start = 0

    def talk(n, la, lb):
        nonlocal start
        for i in range(start, start + n):
            both(rig, i, la=la, lb=lb, gap=60)
            rig.c.step(rig.now)
        start += n

    talk(20, 20, 26)
    rig.settle()
    assert rig.c.best(FG, rig.now)["best"] == B
    start += 60                                                 # an hour on: A a little better, never by enough
    talk(150, 22, 20)
    rig.settle()
    b = rig.c.best(FG, rig.now)
    assert b["best"] == B and "no change" in b["why"]
    start += 60
    talk(150, 30, 20)
    rig.settle()
    assert rig.c.best(FG, rig.now)["best"] == A
    assert len(rig.c._best[FG]["changes"]) == 1


def test_a_challenger_waits_its_hold(rig):
    for i in range(12):
        both(rig, i, la=30, lb=20, gap=60)
    rig.settle()
    rig.c._best[FG] = {"best": B, "changes": []}
    rig.c._lead.clear()
    b = rig.c.best(FG, rig.now)
    assert b["best"] == B and "takes over once it has led 5 min" in b["why"]
    assert rig.c.best(FG, rig.now + 299)["best"] == B and rig.c.best(FG, rig.now + 301)["best"] == A
    # changed already: the next takes 10 min
    rig.c._best[FG]["best"] = B
    assert "10 min" in rig.c.best(FG, rig.now + 302)["why"]


def test_p25_takes_a_quarter_fewer_errors(rig):
    for i in range(12):
        rig.p25(A, T0 + i * 60, 4, err=40, src=701)             # 10/s and 12/s: two fewer, not a quarter
        rig.p25(B, T0 + i * 60, 4, err=48, src=701)
        rig.p25(A, T0 + i * 60, 4, err=4, src=701, tg=9002)
        rig.p25(B, T0 + i * 60, 4, err=12, src=701, tg=9002)
    rig.settle()
    assert rig.c.best("p25:westchester:9001", rig.now)["best"] is None
    b = rig.c.best("p25:westchester:9002", rig.now)
    assert b["best"] == A and b[A]["score"] == -1 and "errors/s" in b["why"]


# -- kept ----------------------------------------------------------------------------------------------------------------

def test_a_restart_keeps_the_buckets_and_nothing_private_is_kept(tmp_path):
    path = str(tmp_path / "hub.sqlite")
    r = Rig(path)
    for i in range(12):
        r.fm(A, T0 + i * 60, 3, level=30, radio_id="7654321", text="secret words", raw="secret words")
        r.fm(B, T0 + i * 60, 3, level=15, radio_id="7654321", id=f"clip-{i}")
    r.settle()
    was, best = r.c.report(r.now), r.c.best(FG, r.now)
    assert best["best"] == A
    r.now += 3600
    r.c.step(r.now)
    r.c.stop()
    again = Rig(path)
    again.now = r.now
    again.c.step(r.now)
    assert again.c.report(r.now) == [{**was[0], "stations": [{**s, "primary": False} for s in was[0]["stations"]]}]
    assert again.c.best(FG, r.now) == best
    db = sqlite3.connect(path)
    kept = json.dumps(db.execute("SELECT * FROM station_copies").fetchall() + db.execute("SELECT * FROM meta").fetchall())
    for word in ("7654321", "secret", "clip-", "x-1"):
        assert word not in kept and word not in "".join(r.lines)
    assert any("24 copies" in x and "12 heard by more than one station" in x for x in r.lines)
    # a new hour adds to it, and a week later it is gone
    again.fm(A, again.now, 3)
    again.settle()
    assert again.day()[A]["heard"] == 13
    again.now += 8 * 86400
    again.fm(A, again.now, 3)
    again.settle()
    again.c.stop()
    assert db.execute("SELECT COUNT(DISTINCT hour) FROM station_copies").fetchone()[0] == 1


def test_not_the_leader_writes_nothing_and_keeps_it(rig):
    ok = [False]
    rig.db.may_write = lambda: ok[0]
    both(rig, 0)
    rig.settle()
    rig.c._flush(rig.now)
    assert not rig.db.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'station_copies'").fetchall()
    ok[0] = True
    rig.c._flush(rig.now)
    assert rig.db.db.execute("SELECT COUNT(*) FROM station_copies").fetchone()[0] == 2


# -- the ingest path -----------------------------------------------------------------------------------------------------

def test_the_queue_drops_the_oldest_and_counts_them(rig):
    for i in range(mod.QUEUE_N + 50):
        rig.fm(A, T0 + i, 0.5)
    assert len(rig.c._q) == mod.QUEUE_N and rig.c._dropped == 50 and rig.c._q[0][3]["id"] == "x-51"
    big = b"\0" * (mod.QUEUE_BYTES // 3)
    for i in range(5):
        rig.fm(B, T0 + i, 0.5, big)
    assert rig.c._q_bytes <= mod.QUEUE_BYTES
    rig.settle(3600)
    assert any("dropped" in x for x in rig.lines) and rig.c._q_bytes == 0


def test_audio_held_is_bounded_and_let_go(rig, monkeypatch):
    monkeypatch.setattr(mod, "HOLD_BYTES", 300_000)
    for i in range(10):
        both(rig, i, audio=True, gap=8)
        rig.c.step(rig.now)
        assert rig.c._held_bytes <= 300_000
    rig.settle()
    assert rig.c._held_bytes == 0 and not rig.c._held and not rig.c._open


def test_past_the_cpu_budget_the_keys_decide(rig):
    both(rig, 0, audio=True)
    rig.c._cpu, rig.c._cpu_at = -1.0, rig.now
    rig.settle()
    assert rig.day()[A]["compared"] == 1 and rig.day()[A]["r"] is None


def test_a_malformed_event_never_raises(rig):
    rnd = random.Random(1)
    junk = [None, True, -1, float("nan"), float("inf"), 10 ** 400, "", "x" * 5000, [], [1], {}, {"a_hz": "x"}, b"\xff", "701, 702"]
    good = {"id": "g", "source": "Test 1", "label": "Test 1", "start": T0, "end": T0 + 2, "talkgroup": None, "q": {"q50": 3}}
    for data in (None, 5, "x", [], [1, 2]):
        rig.c.note(A, True, "traffic", data, None, 0.0, T0)
    for _ in range(600):
        d = dict(good, id=str(rnd.random()))
        for k in rnd.sample(["id", "source", "label", "start", "end", "talkgroup", "q", "tones", "radio_id", "system",
                             "status", "model", "carrier_db", "mhz", "fm", "quieting_db"], 3):
            d[k] = rnd.choice(junk)
        rig.c.note(rnd.choice([A, B]), True, rnd.choice(["traffic", "page", "retext", "new_kind"]), d,
                   rnd.choice([None, b"", b"junk", "text", 5]), rnd.choice([0.0, 0.0, None, float("nan"), "x"]), T0)
        rig.c.step(T0 + 5)
    rig.c.note(None, None, None, None, None, None, None)
    rig.now = T0 + 5
    rig.settle(3600)
    assert rig.c._hour["errors"] == 0 and not any("event not read" in x for x in rig.lines), rig.lines
    assert any("malformed" in x for x in rig.lines)
    json.dumps(rig.c.report(rig.now), allow_nan=False)


def test_the_words_events_are_only_counted(rig):
    rig.c.note(A, True, "page_text", {"id": "p1", "raw": "words"}, None, 0.0, T0)
    rig.c.note(A, True, "retext", {"id": "p1", "text": "words"}, None, 0.0, T0)
    rig.c.note(A, True, "heard", {"id": "p1"}, None, 0.0, T0)
    assert [x[3] for x in rig.c._q] == [{}, {}]
    rig.settle()
    assert rig.c._hour["texts"] == 2 and rig.c.report(rig.now) == []


def test_note_costs_the_caller_microseconds_and_the_thread_does_the_rest(tmp_path):
    c = Copies(tmp_path / "own.sqlite", lambda _x: None)
    try:
        x, now, took = speech(1, 10), time.time(), []
        one, two = clip(heard(x, 1)), clip(heard(x, 2))
        for i in range(200):
            d = {"id": f"n{i}", "source": f"Test {i // 2}", "start": now - 12, "end": now - 2, "talkgroup": None,
                 **{f"k{j}": j for j in range(40)}}
            t = time.thread_time()
            c.note(A if i % 2 else B, False, "traffic", d, one if i % 2 else two, 0.0, now)
            took.append(time.thread_time() - t)
        assert float(np.median(took)) < 200e-6, np.median(took)
        until = time.monotonic() + 60
        while c._q and time.monotonic() < until:
            time.sleep(0.05)
        assert not c._q
    finally:
        c.stop()
    assert not any(t.name == "copies" and t is c._thread for t in threading.enumerate())
