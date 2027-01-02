"""The proof a heard mayday needs (#1664, sizeup/cad/proof.py): the table, and what the alarms do with it. All words,
units, ids and times here are invented."""

from __future__ import annotations

import datetime
import math
import random
import time

import numpy

import pytest

from sizeup.cad import proof
from sizeup.cad.alarms import KEYWORDS
from sizeup.tz import TZ
from tests.test_alarms import tx
from tests.test_cad import make_cad
from tests.test_cloud import HubRun, hub_cfg

END = datetime.datetime(2030, 3, 5, 14, 12, 20, tzinfo=TZ).timestamp()      # said at 14:12
INF = math.inf


def D(text, who="rig", **kw):
    return proof.decide(text, KEYWORDS, who, end=END, **kw)


@pytest.mark.parametrize("text, who, kw, want", [
    # proof with the text itself
    ("Mayday.", "rig", {"drill": True}, ("raise", "drill", True)),
    ("Mayday, 1412.", "console", {"button_near": True}, ("raise", "button", True)),
    ("Mayday, mayday, engine 1.", "rig", {}, ("raise", "repeated", True)),
    ("may day, may day", "unknown", {}, ("raise", "repeated", True)),
    ("firefighter down, emergency traffic", "rig", {}, ("raise", "repeated", True)),
    ("Mayday, 1412.", "console", {"others": 1}, ("raise", "second_transmission", True)),
    # a second model
    ("Mayday, 1412.", "console", {"second": "Mayday 1412"}, ("raise", "second_model", True)),
    ("Mayday.", "rig", {"second": "may day I'm on the second floor"}, ("raise", "second_model", True)),
    ("Mayday, 1412.", "console", {"second": "1412."}, ("quiet", "second_reads_else", False)),
    ("Mayday, 1412.", "rig", {"second": "Fourteen twelve."}, ("quiet", "second_reads_else", False)),
    ("Mayday.", "rig", {"second": "Fourteen twelve."}, ("raise", "no_answer", False)),
    ("Mayday.", "console", {"second": "Copy, received."}, ("raise", "no_answer", False)),   # (no time: no proof)
    ("Mayday.", "console", {"second": "1412."}, ("quiet", "second_reads_else", False)),
    ("Mayday.", "console", {"second": "Copy 1412"}, ("quiet", "second_reads_else", False)),
    ("Mayday, 1412.", "console", {"second": "Copy, received."}, ("quiet", "second_reads_else", False)),
    ("Mayday.", "rig", {"second": "Copy, received."}, ("raise", "no_answer", False)),
    ("Mayday.", "rig", {"second": "Engine 1 on location"}, ("raise", "no_answer", False)),
    ("Mayday.", "rig", {"second": "the of a window"}, ("raise", "no_answer", False)),
    ("Mayday.", "rig", {"second": "0312"}, ("raise", "no_answer", False)),          # (a time that doesn't fit)
    ("Mayday.", "rig", {"second": "1412 1412"}, ("raise", "no_answer", False)),
    ("Mayday, 1412.", "console", {"second": "help we are trapped"}, ("raise", "no_answer", False)),
    ("Mayday, 1412.", "console", {"second": ""}, ("wait", "asking", False)),
    ("Mayday, 1412.", "console", {"second": "", "waited_s": INF}, ("quiet", "console_time", False)),
    # waiting, then no answer
    ("Mayday.", "rig", {"waited_s": 2.9}, ("wait", "asking", False)),
    ("Mayday.", "rig", {"waited_s": proof.WAIT_S}, ("raise", "no_answer", False)),
    ("Mayday.", "unknown", {"waited_s": INF}, ("raise", "no_answer", False)),
    ("Mayday.", "console", {"waited_s": INF}, ("raise", "no_answer", False)),       # (the word alone: not bare)
    ("Mayday, 1412.", "console", {"waited_s": INF}, ("quiet", "console_time", False)),
    ("Copy, mayday, fourteen twelve hours", "console", {"waited_s": INF}, ("quiet", "console_time", False)),
    ("Mayday, 1412.", "rig", {"waited_s": INF}, ("raise", "no_answer", False)),
    ("Mayday, 1412.", "unknown", {"waited_s": INF}, ("raise", "no_answer", False)),
    ("Mayday on the roof at 1412", "console", {"waited_s": INF}, ("raise", "no_answer", False)),
    ("Emergency traffic.", "rig", {"waited_s": INF}, ("raise", "no_answer", False)),
    ("All quiet.", "rig", {}, ("quiet", "no_words", False)),
])
def test_the_table(text, who, kw, want):
    assert tuple(D(text, who, **kw)) == want


def test_who_said_it():
    assert proof.who_said("E1", "60 Control") == "rig"
    assert proof.who_said("", "60 Control") == "console"
    assert proof.who_said("", "60 Control, Sample P1") == "unknown"
    assert proof.who_said("", "") == "unknown"


# -- the alarms ------------------------------------------------------------------------------------------------------


class Clock:
    def __init__(self):
        self.t = END + 1

    def __call__(self):
        return self.t


def setup(tmp_path, ask=True):
    clock = Clock()
    cad = make_cad(tmp_path, clock=clock)
    asked, said = [], []
    if ask:
        cad.alarms.ask_second = lambda tid, info: asked.append(tid) or True
    cad.alarms.on_proof = lambda tid, how, text, model: said.append((tid, how, text))
    return cad, clock, asked, said


def one(tid="t1", text="Mayday, 1412.", unit="Sample P1", rig="E1", at=END - 2, model="small (station a)", **kw):
    return dict(tx(tid, text, unit=unit, rig=rig, at=at), end=at + 2, model=model, **kw)


def rows(cad):
    return [(a["traffic_id"], a["unconfirmed"], a["at"]) for a in cad.store.q("SELECT * FROM alarms ORDER BY id")]


def test_one_mention_waits_and_shows_nothing(tmp_path):
    cad, clock, asked, _ = setup(tmp_path)
    assert cad.alarms.on_traffic(one()) is None
    assert asked == ["t1"] and rows(cad) == [] and cad.state()["alarms"]["open"] == []
    cad.alarms.on_traffic(one())                                    # (again: asked once)
    assert asked == ["t1"]


def test_a_second_yes_raises_at_the_time_it_was_said(tmp_path):
    cad, clock, _, said = setup(tmp_path)
    cad.alarms.on_traffic(one())
    clock.t += 1
    cad.alarms.second("t1", "Mayday", "large (GPU g)")
    assert rows(cad) == [("t1", 0, END - 2)]
    assert said == [("t1", "confirmed", "")]


def test_a_second_reading_of_something_else_is_quiet_until_a_button(tmp_path):
    cad, clock, _, said = setup(tmp_path)
    cad.alarms.on_traffic(one(text="Mayday, 1412."))
    cad.alarms.second("t1", "1412.", "large (GPU g)")
    clock.t += 30
    cad.alarms.settle()
    assert rows(cad) == [] and said == [("t1", "quiet", "1412.")]
    assert cad.alarms.standing("t1") == "unconfirmed"
    cad.alarms.on_traffic(one("t2", "", at=END + 20, emergency=True))
    assert sorted(r[:2] for r in rows(cad)) == [("t1", 0), ("t2", 0)]


def test_no_answer_raises_marked_not_confirmed_then_a_late_yes_clears_it(tmp_path):
    cad, clock, _, said = setup(tmp_path)
    cad.alarms.on_traffic(one())
    clock.t += proof.WAIT_S - 0.1
    cad.alarms.settle()
    assert rows(cad) == []
    clock.t += 0.2
    cad.alarms.settle()
    assert rows(cad) == [("t1", 1, END - 2)] and said == []
    a = cad.state()["alarms"]["open"][0]
    assert a["what"] == "mayday (not confirmed)" and a["unconfirmed"] is True
    cad.alarms.second("t1", "mayday", "large (GPU g)")
    assert rows(cad) == [("t1", 0, END - 2)]


def test_nothing_to_ask_is_decided_at_once(tmp_path):
    cad, _, _, _ = setup(tmp_path, ask=False)
    a = cad.alarms.on_traffic(one())
    assert a["unconfirmed"] and a["what"] == "mayday (not confirmed)"
    assert cad.alarms.on_traffic(one("t2", "Mayday, 1412.", "60 Control", "", at=END + 100)) is None


def test_a_restart_or_new_leader_settles_a_pending_one_at_once(tmp_path):
    cad, clock, _, _ = setup(tmp_path)
    cad.alarms.on_traffic(one())
    again = make_cad(tmp_path, clock=clock)
    again.alarms.settle()
    assert rows(again) == [("t1", 1, END - 2)]


def test_the_settling_thread_never_raises_one_about_to_be_asked(tmp_path):
    """settle() (every half second, its own thread) between the check's row and the second model being asked."""
    cad, clock, _, _ = setup(tmp_path)
    ask = cad.alarms._ask

    def late_ask(tid, t):
        cad.alarms.settle()
        assert rows(cad) == []                                   # (it waits for the second model)
        ask(tid, t)
    cad.alarms._ask = late_ask
    cad.alarms.on_traffic(one())
    assert rows(cad) == []
    clock.t += 9                                                 # no answer at all: it still alarms
    cad.alarms.settle()
    assert rows(cad) == [("t1", 1, END - 2)]


def test_one_pending_through_a_long_outage_is_shown_not_lost(tmp_path):
    cad, clock, _, _ = setup(tmp_path)
    cad.alarms.on_traffic(one())
    clock.t = END + 31 * 60
    again = make_cad(tmp_path, clock=clock)
    again.alarms.settle()
    assert rows(again) == []                                     # (too late to sound)
    assert [p["traffic_id"] for p in again.alarms.possible(clock.t)] == ["t1"]


@pytest.mark.parametrize("who", ["rig", "unknown"])
def test_a_radios_at_and_a_number_may_be_a_house(who):
    assert D("Mayday at 1412", who, second="at 1412").action == "raise"
    assert D("Mayday, 1412.", who, second="at 1412").action == "raise"
    assert D("Mayday at 1412", "console", second="at 1412").action == "quiet"


def test_a_second_transmission_within_a_minute_is_proof(tmp_path):
    cad, _, _, _ = setup(tmp_path)
    cad.alarms.on_traffic(one())
    cad.alarms.on_traffic(one("t2", "mayday", at=END + 40))
    assert sorted(r[:2] for r in rows(cad)) == [("t1", 0), ("t2", 0)]


def test_the_other_engines_text_on_the_row_is_the_second_answer(tmp_path):
    cad, _, asked, _ = setup(tmp_path)
    cad.alarms.on_traffic(one(alt="1412", alt_model="large (GPU g)"))
    assert asked == [] and rows(cad) == []
    a = cad.alarms.on_traffic(one("t2", at=END + 100, alt="mayday", alt_model="large (GPU g)"))
    assert a["unconfirmed"] is False


def test_a_new_transcript_without_the_word_ends_an_unconfirmed_alarm(tmp_path):
    cad, _, _, _ = setup(tmp_path, ask=False)
    a = cad.alarms.on_traffic(one())
    cad.alarms.on_traffic(one(text="the window of it", model="large (GPU g)", replaced=True))
    assert cad.alarms.get(a["id"])["clear_at"] is None                   # (nothing to go on: stays)
    cad.alarms.on_traffic(one(text="1412.", replaced=True))              # (its own model again: nothing)
    assert cad.alarms.get(a["id"])["clear_at"] is None
    cad.alarms.on_traffic(one(text="1412.", model="large (GPU g)", replaced=True))
    got = cad.alarms.get(a["id"])
    assert got["clear_by"] == "new transcript: no mayday" and cad.state()["alarms"]["open"] == []


def test_the_intel_pre_alert_from_the_same_words_is_held_and_listed(tmp_path):
    cad, _, _, _ = setup(tmp_path)
    cad.alarms.on_proof = lambda tid, how, text, model: cad.intel.mayday(tid, how, text)
    cad.intel.proof = cad.alarms.standing
    cad.alarms.on_traffic(one("307-1-t0", "Mayday, 1412.", "60 Control", "", source="Fire/EMS 15", talkgroup=307))
    cad.alarms.second("307-1-t0", "1412.", "large (GPU g)")
    pack = cad.intel.pack("fire")
    cad.store.db.execute("CREATE TABLE IF NOT EXISTS radio_traffic (id TEXT, start REAL, end REAL, source TEXT, "
                         "system TEXT, service TEXT, dept TEXT, tier TEXT, talkgroup INTEGER, channel TEXT, talker TEXT, "
                         "rig TEXT, radio_id TEXT, text TEXT, alt_text TEXT, model TEXT, status TEXT)")
    cad.store.db.execute("INSERT INTO radio_traffic (id, start, end, source, channel, talkgroup, text, updated_at) VALUES "
                         "('307-1-t0', ?, ?, 'Fire/EMS 15', 'Fire/EMS 15', 307, 'Mayday, 1412.', ?)", (END - 2, END, END))
    cad.intel.mayday("307-1-t0", "quiet", "1412.")
    ev, = cad.intel.events.holding("307-1-t0", pack.name, "mayday")
    assert (ev.status, ev.mode, ev.suppressed, ev.pushed_at) == ("ended", "log", "unconfirmed", None)
    assert "possible mayday, not confirmed" in ev.note and "1412." in ev.note


def test_the_hub_asks_the_gpus_other_model_then_aws_beside_it(tmp_path, monkeypatch):
    from sizeup.cloud.hub import HubApp
    from sizeup.incidents import Traffic
    from tests.test_cloud import HubRun, hub_cfg
    hub = HubRun(hub_cfg(tmp_path))
    try:
        app = hub.app
        assert isinstance(app, HubApp)
        import types
        jobs, refused, got = [], [True], []
        app.sttpool.workers = {"g": types.SimpleNamespace(kind="gpu", models=["ggml-first.bin", "ggml-other.bin"])}
        app.sttpool.submit = lambda job: False if refused and refused.pop() else not jobs.append(job)
        app._find = lambda cid: (Traffic(id=cid, start=END - 2, end=END, source="Fire/EMS 15", text="Mayday"), None)
        app._catchup_pcm = lambda *a: __import__("numpy").zeros(8000, "int16")
        app.cad.alarms.second = lambda tid, text, model="": got.append((tid, text, model))
        app._set_alt = lambda *a: None
        aws = []
        app._mayday_left["t1"] = ({}, [lambda tid, info: aws.append(tid) or "aws"], set())
        info = {"model": "first (GPU g)", "source": "Fire/EMS 15", "talkgroup": 307, "key": "tg:307"}
        monkeypatch.setattr(proof, "GPU_WAIT_S", 0.05)
        assert app._mayday_gpu("t1", info) == "gpu"         # (refused once: tried again)
        for _ in range(200):                                # silent: AWS is asked beside it
            if aws:
                break
            time.sleep(0.01)
        assert aws == ["t1"]
        job, = jobs
        assert (job.model, job.cls, job.gpu_only, job.forced) == ("ggml-other.bin", -2, True, True)
        job.worker = "g"
        job.on_done(job, {"model": "ggml-other.bin", "text": "1412."})
        assert [(t, x) for t, x, _m in got] == [("t1", "1412.")]
    finally:
        hub.close()


def test_the_writers_own_model_reading_it_again_is_no_answer(tmp_path):
    cad, _, _, said = setup(tmp_path)
    cad.alarms.on_traffic(one())
    cad.alarms.second("t1", "1412.", "small (GPU g)")
    cad.alarms.on_traffic(one(text="1412.", replaced=True))
    cad.alarms.on_traffic(one(text="mayday mayday"))
    assert rows(cad) == [] and said == []


def pushed(cad):
    got = []
    cad.alarms.on_push = lambda a, d: got.append(a["id"])
    return got


def test_a_late_answer_settles_an_alarm_raised_at_eight_seconds(tmp_path):
    cad, clock, _, _ = setup(tmp_path)
    sent = pushed(cad)
    cad.alarms.on_traffic(one("t1"))
    cad.alarms.on_traffic(one("t2", "Mayday, 1415.", at=END + 200))
    clock.t += 210
    cad.alarms.settle()
    assert [r[:2] for r in rows(cad)] == [("t1", 1), ("t2", 1)] and len(sent) == 2
    cad.alarms.second("t1", "mayday", "large (GPU g)")             # confirmed, told once only
    cad.alarms.second("t2", "Let me see 1415.", "large (GPU g)")   # read as a time: ended, and says why
    a, b = cad.store.q("SELECT * FROM alarms ORDER BY id")
    assert (a["unconfirmed"], a["clear_at"]) == (0, None) and len(sent) == 2
    assert b["clear_by"] == "new transcript: no mayday"
    assert cad.alarms.possible(clock.t) == []                      # (it was an alarm: its All clear says it)


def test_a_late_answer_never_ends_an_acknowledged_one_or_a_consoles(tmp_path):
    cad, clock, _, _ = setup(tmp_path)
    cad.alarms.on_traffic(one("t1"))
    cad.alarms.on_traffic(one("t2", "Mayday.", "60 Control", "", at=END + 200))
    clock.t += 210
    cad.alarms.settle()
    cad.alarms.acknowledge(cad.store.q("SELECT id FROM alarms ORDER BY id")[0]["id"], {"operator": "Test"})
    for tid in ("t1", "t2"):
        cad.alarms.second(tid, "1412.", "large (GPU g)")
    assert [r["clear_at"] for r in cad.store.q("SELECT clear_at FROM alarms")] == [None, None]


@pytest.mark.parametrize("unit, rig, lines", [("Sample P1", "E1", 1), ("", "", 1), ("60 Control", "", 0)])
def test_a_cleared_single_mention_from_a_radio_leaves_a_silent_line(tmp_path, unit, rig, lines):
    cad, clock, _, _ = setup(tmp_path)
    sent = pushed(cad)
    changed = []
    cad.alarms.on_change = lambda: changed.append(1)
    cad.alarms.on_traffic(one(text="Mayday, 1412.", unit=unit, rig=rig))
    cad.alarms.second("t1", "1412.", "large (GPU g)")
    got = cad.state()["alarms"]
    assert got["open"] == [] and sent == [] and changed and len(got["possible"]) == lines
    if lines:
        p, = got["possible"]
        assert (p["text"], p["second"]) == ("Mayday, 1412.", "1412.")
        assert cad.alarms.possible(clock.t + 601) == []            # (some minutes)
        cad.possible_dismiss(p["id"], {})
        assert cad.state()["alarms"]["possible"] == []


# -- what may clear a mayday (the review's sentences) -----------------------------------------------------------------

MUST_ALARM = ["we're out of air, 1412", "stuck in basement 1412", "can't get out 1412", "my air is gone 1412",
              "roof collapsed 1412", "man made it 1412", "made a on the scene", "Copy.", "Okay.", "Received.",
              "Lieutenant, we can't get out of the basement, we're on location", "on location", "Copy 1412",
              "1412 help", "помогите 1412", "1412 no"]
PAIRS = [("Mayday, Engine 61 is trapped in the basement, out of air.", "in the basement on location"),
         ("Mayday, we're stuck in the basement, out of air.", "stuck in basement 1412"),
         ("Mayday, we're stuck in the basement, out of air.", "1412."), ("Mayday, Engine 61.", "1412."),
         ("Mayday, out of air, 1412", "Let me see 1412.")]
CONSOLE_QUIET = [(a, b) for a in ("Mayday, 1412.", "Mayday, fourteen twelve.")
                 for b in ("1412.", "14:12", "Time is 14 12.", "1412 hours, 60 Control.", "Copy 1412", "Let me see 1412.",
                           "Received.", "Fourteen twelve.")]


@pytest.mark.parametrize("who", ["rig", "unknown"])
@pytest.mark.parametrize("second", MUST_ALARM)
def test_a_second_text_that_is_not_bare_never_clears(who, second):
    for first in ("Mayday.", "Mayday, 1412."):
        assert D(first, who, second=second).action == "raise", (first, second)


@pytest.mark.parametrize("who", ["rig", "unknown", "console"])
@pytest.mark.parametrize("first, second", PAIRS)
def test_a_first_text_that_is_not_bare_is_never_cleared(who, first, second):
    assert D(first, who, second=second).action == "raise"


@pytest.mark.parametrize("first, second", CONSOLE_QUIET)
def test_a_consoles_read_back_is_quiet(first, second):
    assert D(first, "console", second=second).action == "quiet"


@pytest.mark.parametrize("who", ["rig", "unknown"])
@pytest.mark.parametrize("first", ["Mayday.", "mayday", "Mayday, 60 Control.", "Mayday, time is", "Sixty Control, mayday",
                                   "Mayday, received.", "Mayday, copy, 1412.", "Mayday, received, 1412."])
def test_a_radios_mayday_with_no_time_or_with_an_acknowledgement_is_never_cleared(who, first):
    for second in ("1412.", "Let me see 1412.", "Time is 14 12.", "1412 hours, 60 Control."):
        assert D(first, who, second=second).action == "raise", (first, second)


@pytest.mark.parametrize("who", ["rig", "unknown"])
@pytest.mark.parametrize("second", ["Received.", "Received 1412", "Copy 1412", "1412, copy.", "okay 1412", "10-4, 1412"])
def test_an_acknowledgement_never_clears_a_radio(who, second):
    assert D("Mayday, 1412.", who, second=second).action == "raise"
    assert D("Mayday, 1412.", "console", second=second).action == "quiet"


@pytest.mark.parametrize("who", ["rig", "unknown", "console"])
def test_any_word_added_to_either_text_never_clears(who):
    rnd = random.Random(1664)
    words = ["air", "stuck", "basement", "roof", "gone", "we", "out", "engine", "on", "location", "no", "not", "down",
             "fire", "help", "the", "a", "me", "see", "is", "sixty", "zzz", "qq", "ayuda", "floor", "lost", "go"]
    base = [("Mayday, 1412.", "1412."), ("Mayday, fourteen twelve.", "Let me see 1412."), ("Mayday, 1412.", "Time is 14 12.")]
    for _ in range(1500):
        first, second = rnd.choice(base)
        parts = [first.split(), second.split()]
        which = rnd.randrange(2)
        for _n in range(rnd.randint(1, 3)):
            parts[which].insert(rnd.randrange(len(parts[which]) + 1), rnd.choice(words))
        a, b = " ".join(parts[0]), " ".join(parts[1])
        extra = set(a.lower().split() + b.lower().split()) - set((first + " " + second).lower().split())
        v = D(a, who, second=b)
        if extra <= {"the", "a", "me", "see", "is", "sixty"} and v.action == "quiet":
            continue                               # (pieces of the closed phrases can make one up: "the time")
        assert v.action == "raise", (a, b)


@pytest.mark.parametrize("model", ["base.en (station a)", "small.en", "large (station a)", "tiny (GPU g)"])
def test_the_stations_or_a_small_models_text_only_confirms(tmp_path, model):
    cad, _, _, said = setup(tmp_path)
    cad.alarms.on_traffic(one(model="first (GPU g)"))
    assert cad.alarms.second("t1", "1412.", model) is False and said == [] and rows(cad) == []
    cad.alarms.second("t1", "mayday", model)
    assert rows(cad) == [("t1", 0, END - 2)]


def test_a_late_answer_leaves_one_on_a_call_or_with_other_proof(tmp_path):
    cad, clock, _, _ = setup(tmp_path)
    cad.alarms.on_traffic(one("t1"))
    clock.t += 10
    cad.alarms.settle()
    cad.store.db.execute("UPDATE alarms SET incident_id = 7")
    cad.alarms.second("t1", "1412.", "large (GPU g)")
    assert cad.store.q("SELECT clear_at FROM alarms")[0]["clear_at"] is None


def test_a_failure_after_the_wait_alarms(tmp_path, monkeypatch):
    cad, clock, _, _ = setup(tmp_path)
    cad.alarms.on_traffic(one())
    monkeypatch.setattr(cad.alarms, "_decide_check", lambda *a: 1 / 0)
    clock.t += proof.WAIT_S + 1
    cad.alarms.settle()
    assert rows(cad) == [("t1", 1, END - 2)]


def test_a_takeover_on_a_running_hub_settles_the_pending_one(tmp_path):
    hub = HubRun(hub_cfg(tmp_path))
    try:
        alarms = hub.app.cad.alarms
        alarms.ask_second = lambda tid, info: True
        alarms.on_traffic(dict(tx("FG1-9", "Mayday.", rig="E1"), model="first"))
        alarms._asked.clear()                              # (asked by the leader that is gone)
        store = hub.app.cad.store
        real, store.may_write = store.may_write, lambda: False
        time.sleep(1.5)
        assert store.q("SELECT * FROM alarms") == []       # (a standby: nothing)
        t0, store.may_write = time.monotonic(), real
        while not store.q("SELECT * FROM alarms") and time.monotonic() - t0 < 10:
            time.sleep(0.05)
        assert store.q("SELECT unconfirmed FROM alarms")[0]["unconfirmed"] == 1 and time.monotonic() - t0 < 5
    finally:
        hub.close()


class FakeAws:
    def __init__(self):
        self.sent = []

    def available(self, channel=None):
        return True, ""

    def submit(self, channel, job, pcm, lane=""):
        self.sent.append((job, lane))


@pytest.mark.parametrize("answer, alarmed", [("1412.", False), ("mayday", True), (None, True), ("", True)])
def test_the_aws_second_read(tmp_path, answer, alarmed):
    hub = HubRun(hub_cfg(tmp_path))
    app = hub.app
    real_aws, app.aws = app.aws, FakeAws()
    try:
        app._catchup_pcm = lambda *a: numpy.zeros(8000, "int16")
        app.sttpool.workers = {}                           # (no GPU: AWS)
        at = time.time() - 3
        said = datetime.datetime.fromtimestamp(at + 3, TZ).strftime("%H%M")     # the app's time zone, not the machine's
        app.cad.alarms.on_traffic(dict(tx("FG1-8", f"Mayday, {said}.", rig="E1", at=at), model="first (GPU g)"))
        for _ in range(500):
            if app.aws.sent:
                break
            time.sleep(0.01)
        (job, lane), = app.aws.sent
        assert (job.proof, job.id, lane) == (True, "FG1-8", "mayday")
        if answer is None:
            app._aws_failed(job, "no")
        else:
            app._aws_done(job, said if answer == "1412." else answer, None)
        assert bool(app.cad.store.q("SELECT * FROM alarms")) is alarmed
    finally:
        app.aws = real_aws
        hub.close()
