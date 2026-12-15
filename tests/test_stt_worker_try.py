"""The GPU worker's try (challenger) models and challenger jobs (deploy/stt-worker/worker.py: stt_models try, job
challenger/greedy, POST jobs/{lease}/watch): a try model loads on demand only beside every planned model and the LLM's
share, never takes the LLM's room from it nor stops a planned model, and is unloaded when not wanted, idle, or its room
is needed; a challenger clip gives way to the LLM, decodes greedily on its own model only, and stops at once when the
hub preempts it. Fakes only: a fake Popen for the servers, a fake hub and whisper-server on 127.0.0.1."""

from __future__ import annotations

import json
import logging
import threading
import time

import pytest

from tests.stt_worker_module import W
from tests.test_stt_worker import (API, FakeHub, FakeWhisper, make_cfg, no_smi, running, tone_wav, wait_for,  # noqa: F401
                                   hub, no_secrets_in_logs, whisper)
from tests.test_stt_worker_models import _claim_extra, entry, ready_models, sha, two_models, HF


# --- try models (Models, fakes) --------------------------------------------------------------------------------------

def three_models() -> dict:
    cat = two_models()
    cat["stt_models"]["try-test"] = entry(files={"model": {"file": "ggml-try.bin", "url": f"{HF}/ggml-try.bin",
                                                           "bytes": 4, "sha256": sha(b"abcd")}}, vram_mb=1400)
    cat["stt_models"]["try-two"] = entry(files={"model": {"file": "ggml-try2.bin", "url": f"{HF}/ggml-try2.bin",
                                                          "bytes": 4, "sha256": sha(b"abcd")}}, vram_mb=1000)
    return cat


def rig(tmp_path, monkeypatch, llm_mb: float = 2000.0, budget: float = 10752.0):
    """10,752 MB (a 12 GB card), the primary 1000, Qwen3-ASR-like 3800 and ATC-like 2300 planned, an LLM of llm_mb;
    a try model of 1400 (and one of 1000)."""
    m, procs, clock = ready_models(tmp_path, monkeypatch, three_models())
    m.cfg.vram_budget_mb = budget
    m.cfg.llm_server, m.cfg.llm_vram_mb = ["llama-server", "-m", "llm.gguf"], llm_mb
    m.want = ["asr-test", "atc-test"]
    return m, procs, clock


def go(m, idle=True, held=False, llm_running=False):
    m.step(idle=lambda: idle, held=held, gpu=None, llm_running=llm_running, stop=lambda: held)


def answer(m, mid):
    s = m.servers[mid]
    s.ok, s.alive = True, (lambda: True)
    s.last_used = m.clock()


def champions(m):
    """Both planned models started and answering."""
    for mid in ("asr-test", "atc-test"):
        go(m)
        answer(m, mid)


def test_a_try_model_loads_only_after_the_plan_and_beside_the_llm(tmp_path, monkeypatch):
    m, procs, clock = rig(tmp_path, monkeypatch, llm_mb=2000)       # 1000 + 3800 + 2300 + 2000 = 9100: 1652 left
    m.try_ = ["try-test"]
    go(m)
    assert list(m.servers) == ["asr-test"] and not m.trial          # a planned model first
    answer(m, "asr-test")
    go(m, idle=False)
    assert list(m.servers) == ["asr-test"]                          # a clip in hand: nothing
    go(m)
    assert list(m.servers) == ["asr-test", "atc-test"] and not m.trial
    answer(m, "atc-test")
    go(m, held=True)
    assert not m.trial                                              # gaming: never
    go(m)
    assert m.trial == "try-test" and m.servers["try-test"].trial and not m.servers["try-test"].in_llm_room
    assert m.status["try-test"] == "try: loading" and "try-test" not in m.ready()
    answer(m, "try-test")
    go(m)
    assert m.ready() == ["asr-test", "atc-test", "try-test"] and m.llm_room_ok and m.plan == ["asr-test", "atc-test"]
    assert "try-test" in m.report()["stt_loaded"]
    m.make_plan(None)
    assert m.llm_room_ok                                            # never flipped by the try model


def test_a_live_served_try_id_loads_a_separate_instance_into_spare_room_only(tmp_path, monkeypatch):
    """A try id the worker also serves live (here the planned atc-test, 2300) loads a separate instance of the same
    files on its own port (atc-test@try), never its live server: into spare room only (beside the plan and the LLM,
    never stopping either), never in the plan nor stt_loaded, its state never the live model's; unloaded like any try
    model when unused."""
    m, procs, clock = rig(tmp_path, monkeypatch, llm_mb=1000)        # 1000 + 6100 + 1000: 2652 left
    m.try_ = ["atc-test"]
    champions(m)
    live = m.servers["atc-test"]
    go(m)
    slot = "atc-test" + W.TRY_SLOT
    assert m.trial == slot and m.servers["atc-test"] is live and not live.trial
    t = m.servers[slot]
    assert t.trial and t.id == "atc-test" and t.port != live.port and not m.status["atc-test"].startswith("try:")
    assert procs[-1][0][procs[-1][0].index("-m") + 1].endswith("ggml-atc.bin")        # the same files
    answer(m, slot)
    go(m)
    assert m.try_ready() == ["atc-test"] and m.ready() == ["asr-test", "atc-test"]   # (the live one, once)
    assert m.report()["stt_try"] == ["atc-test"] and m.plan == ["asr-test", "atc-test"] and m.llm_room_ok
    clock[0] += W.TRY_IDLE_S + 1
    go(m)
    assert slot in m.servers                                        # (the only try model: kept loaded, no churn)
    m.try_ = ["atc-test", "try-two"]                                # another to take its turn: now it is unloaded
    go(m)
    assert slot not in m.servers and m.servers["atc-test"] is live and not m.status["atc-test"].startswith("try:")
    (tmp_path / "tight").mkdir()
    m2, procs2, _ = rig(tmp_path / "tight", monkeypatch, llm_mb=2500)    # 1000 + 6100 + 2500: 1152 left (2300 no)
    m2.try_ = ["atc-test"]
    champions(m2)
    go(m2, llm_running=True)
    assert not m2.trial and not m2.status["atc-test"].startswith("try:")   # no room: the live state untouched


def test_no_room_beside_the_llm_no_try_model(tmp_path, monkeypatch):
    m, procs, clock = rig(tmp_path, monkeypatch, llm_mb=2500)       # 1000 + 6100 + 2500: 1152 left (1400 no)
    m.try_ = ["try-test"]
    champions(m)
    go(m)
    assert not m.trial and m.status["try-test"] == "try: no room" and m.llm_room_ok
    m.try_ = ["try-test", "try-two"]                                # one of 1000 fits
    go(m)
    assert m.trial == "try-two"
    answer(m, "try-two")
    go(m)
    assert m.trial == "try-two" and "try-test" not in m.servers     # at most one at a time


def test_into_the_llms_room_only_once_it_gave_way_and_out_before_it_comes_back(tmp_path, monkeypatch):
    m, procs, clock = rig(tmp_path, monkeypatch, llm_mb=6000)       # 7100 + 6000 > 10752: the LLM gave way (yield)
    m.try_ = ["try-test"]
    champions(m)
    go(m, llm_running=True)
    assert not m.llm_room_ok and not m.trial                        # llama-server not down yet: never into its room
    go(m)
    assert m.trial == "try-test" and m.servers["try-test"].in_llm_room and m.try_in_llm_room()
    answer(m, "try-test")
    m.want = ["atc-test"]                                           # the plan shrinks: the LLM may come back
    go(m, idle=False)
    s = m.servers["try-test"]
    assert m.llm_room_ok and s.draining and m.try_in_llm_room()    # (llama-server waits for it) ...
    assert "try-test" not in m.ready() and m.acquire("try-test") is None
    go(m)
    assert "try-test" not in m.servers and not m.trial and not m.try_in_llm_room()   # ... unloaded once idle
    assert m.status["try-test"] == "try: no room"


def test_keep_never_lends_the_llms_room(tmp_path, monkeypatch):
    m, procs, clock = rig(tmp_path, monkeypatch, llm_mb=2000)
    m.cfg.llm_priority = "keep"
    m.try_ = ["try-test"]
    champions(m)
    go(m)
    assert m.trial == "try-test" and not m.servers["try-test"].in_llm_room   # 10752 - 7100 - 2000: 1652 left
    m.stop("try-test", "test")
    m.trial = ""
    m.cfg.llm_vram_mb = 3000                                        # 652 left beside it: no room
    go(m)
    assert not m.trial and m.status["try-test"] == "try: no room" and m.llm_room_ok


def test_unused_for_try_idle_s_it_is_unloaded_never_with_a_clip_on_it(tmp_path, monkeypatch):
    m, procs, clock = rig(tmp_path, monkeypatch)
    m.try_ = ["try-test", "try-two"]                                # (a second one to take its turn)
    champions(m)
    go(m)
    answer(m, "try-test")
    s = m.acquire("try-test")                                       # a clip on it
    clock[0] += W.TRY_IDLE_S + 1
    go(m)
    assert m.servers["try-test"] is s                               # (in use: not idle)
    m.release(s)
    go(m)
    assert m.servers["try-test"] is s                               # just used
    clock[0] += W.TRY_IDLE_S - 1
    go(m)
    assert "try-test" in m.servers
    clock[0] += 2
    go(m, idle=False)
    assert "try-test" in m.servers                                  # a clip on another model: not now
    go(m)
    assert "try-test" not in m.servers and m.status["try-test"] == "try: unloaded (idle)" and not m.trial
    go(m)
    assert m.trial == "try-two"                                     # the next one's turn, the unused one rests


def test_the_plan_needs_its_room_unloaded_before_the_planned_model_starts(tmp_path, monkeypatch):
    m, procs, clock = rig(tmp_path, monkeypatch, llm_mb=0.0)
    m.cfg.llm_server = []
    m.want = ["asr-test"]                                           # 1000 + 3800: 5952 left
    m.try_ = ["try-test"]
    go(m)
    answer(m, "asr-test")
    go(m)
    answer(m, "try-test")
    m.cfg.vram_budget_mb = 7200                                     # the budget shrinks: 1000 + 3800 + 2300 = 7100
    m.want = ["asr-test", "atc-test"]
    go(m)
    assert "try-test" not in m.servers and "atc-test" not in m.servers   # the try model out first ...
    go(m)
    assert "atc-test" in m.servers                                  # ... then the planned one
    assert m.status["try-test"] == "try: no room"


def test_not_wanted_any_more_it_is_unloaded_and_said_no_more(tmp_path, monkeypatch):
    m, procs, clock = rig(tmp_path, monkeypatch)
    m.try_ = ["try-test"]
    champions(m)
    go(m)
    answer(m, "try-test")
    m.offer({"stt_models": {"want": ["asr-test", "atc-test"], "try": []}})
    go(m)
    assert "try-test" not in m.servers and "try-test" not in m.status and not m.trial
    assert "asr-test" in m.servers and "atc-test" in m.servers      # never a planned model


def test_a_try_id_the_hub_now_wants_is_a_planned_model(tmp_path, monkeypatch):
    m, procs, clock = rig(tmp_path, monkeypatch, llm_mb=0.0)
    m.cfg.llm_server = []
    m.try_ = ["try-test"]
    champions(m)
    go(m)
    answer(m, "try-test")
    s = m.servers["try-test"]
    m.offer({"stt_models": {"want": ["asr-test", "atc-test", "try-test"], "try": ["try-test"]}})
    assert m.try_ == ["try-test"]                                   # (kept: a separate instance later, when it fits)
    go(m)
    assert m.servers["try-test"] is s and not s.trial and m.trial in ("", "try-test" + W.TRY_SLOT)
    assert "try-test" in m.plan
    assert m.status["try-test"] == "ready"


def busy_try_now_wanted(tmp_path, monkeypatch, budget=10752.0):
    """try-test (1400) loaded and answering beside the plan (1000 + 3800 + 2300, no LLM), a challenger on it, then the
    hub wants try-test: 8500 planned, so 2252 left beside them (budget 10752), or none (9000)."""
    m, procs, clock = rig(tmp_path, monkeypatch, llm_mb=0.0, budget=budget)
    m.cfg.llm_server = []
    m.try_ = ["try-test"]
    champions(m)
    go(m)
    answer(m, "try-test")
    s = m.servers["try-test"]
    ch = m.acquire(m.try_slot("try-test"))                           # the challenger, mid-decode
    assert ch is s
    m.offer({"stt_models": {"want": ["asr-test", "atc-test", "try-test"], "try": ["try-test"]}})
    go(m, idle=False)                                                # (the challenger: a clip in hand)
    return m, procs, clock, s


def test_a_try_server_with_a_challenger_in_flight_is_never_made_live_in_place(tmp_path, monkeypatch):
    """The hub comes to want a try model while a challenger decodes greedily on its server: that server is never
    converted to live in place (a live clip would queue behind the rest of the greedy decode, and a preempt, which
    stops only try servers, could no longer stop it). It stays a try server, moved to try-test@try and retired: no
    live clip nor new challenger on it, not offered; its challenger runs on (room enough), it is stopped once that
    challenger ends, and a fresh live server starts for try-test."""
    m, procs, clock, s = busy_try_now_wanted(tmp_path, monkeypatch)
    slot = "try-test" + W.TRY_SLOT
    assert "try-test" not in m.servers and m.servers[slot] is s and s.slot == slot   # not converted in place
    assert s.trial and s.retire and not s.draining and m.trial == slot               # (its challenger runs on)
    assert m.acquire("try-test") is None and m.acquire(slot) is None and m.server(slot) is None   # no clip lands on it
    assert "try-test" not in m.ready() and m.try_ready() == [] and m.report()["stt_try"] == []
    assert "try-test" in m.plan and not str(m.status.get("try-test", "")).startswith("try:")
    assert s.proc.name == "model-try-test-try"                       # (the live server takes the id's own name)
    starts = len(procs)
    go(m, idle=False)
    assert m.servers[slot] is s and len(procs) == starts             # nothing starts while it decodes
    m.release(s)                                                     # its challenger ends
    go(m)
    assert slot not in m.servers and not m.trial and not s.proc.running()   # retired: stopped
    assert not m.bad(s.sha) and not m._fails and not m._retry.get("try-test")   # an unload, never a failure
    go(m)
    live = m.servers["try-test"]
    assert live is not s and not live.trial and live.slot == "try-test" and len(procs) == starts + 1
    answer(m, "try-test")
    assert "try-test" in m.ready() and m.acquire("try-test") is live


def test_a_busy_try_server_now_wanted_gives_its_room_at_once_when_the_live_server_needs_it(tmp_path, monkeypatch):
    """No room for a fresh live server beside the busy try server: it drains (its challenger ends at once: the watch
    hears "model unloading"), a whisper-ggml one is stopped by that cut (unload_try: still a try server), and only
    then does the live server start."""
    m, procs, clock, s = busy_try_now_wanted(tmp_path, monkeypatch, budget=9000.0)
    slot = "try-test" + W.TRY_SLOT
    assert m.servers[slot] is s and s.trial and s.retire and s.draining
    go(m, idle=False)
    assert "try-test" not in m.servers                               # the live server waits for its room
    assert m.unload_try(s, "model unloading") and slot not in m.servers and not m.trial
    m.release(s)
    go(m)
    assert m.servers["try-test"] is not s and not m.servers["try-test"].trial


def test_a_try_id_wanted_with_nothing_in_flight_still_runs_on_as_live(tmp_path, monkeypatch):
    m, procs, clock = rig(tmp_path, monkeypatch, llm_mb=0.0)
    m.cfg.llm_server = []
    m.try_ = ["try-test"]
    champions(m)
    go(m)
    answer(m, "try-test")
    s = m.servers["try-test"]
    starts = len(procs)
    m.offer({"stt_models": {"want": ["asr-test", "atc-test", "try-test"], "try": []}})
    go(m, idle=False)                                                # (a clip on another model: nothing on it)
    assert m.servers["try-test"] is s and not s.trial and not s.retire and len(procs) == starts
    assert m.acquire("try-test") is s


def test_gaming_stops_it_with_the_others(tmp_path, monkeypatch):
    m, procs, clock = rig(tmp_path, monkeypatch)
    m.try_ = ["try-test"]
    champions(m)
    go(m)
    m.stop_all("gaming")
    go(m, held=True)
    assert not m.trial and m.servers == {}


# --- challenger jobs (a Worker against a fake hub) -------------------------------------------------------------------

class WatchHub(FakeHub):
    """FakeHub plus POST jobs/{lease}/watch as the hub answers it: {"live": true} after the wait, at once
    {"live": false} once the lease is preempted (taken back); 409 for a lease that is gone. watch=False: an older hub
    (404)."""

    def __init__(self):
        self.watch = True
        self.preempted: set = set()
        self.watch_max = 0.3
        super().__init__()

    def preempt_all(self) -> None:
        with self.cv:
            for lease, lv in self.leases.items():
                if not lv["closed"]:
                    lv["closed"] = True
                    self.preempted.add(lease)
            self.cv.notify_all()

    def handle(self, req, method, gen):
        if not req.path.endswith("/watch"):
            return super().handle(req, method, gen)
        n = int(req.headers.get("Content-Length") or 0)
        body = json.loads(req.rfile.read(n) or b"{}")
        with self.cv:
            self.requests.append((method, req.path, dict(req.headers), body))
        if not self.watch:
            return self.send(req, 404, {"error": "not found"})
        lease = req.path.split("/")[-2]
        with self.cv:
            if lease not in self.leases:
                return self.send(req, 409, {"error": "lease lost"})
            self.cv.wait_for(lambda: lease in self.preempted or self.gen != gen,
                             timeout=min(float(body.get("wait", 0)), self.watch_max))
            live = lease not in self.preempted
        return self.send(req, 200, {"live": live})


@pytest.fixture
def whub():
    h = WatchHub()
    yield h
    h.stop()


def challenger(hub, clip="CH-1", model="", seconds=1.5, lease_s=6.0, **extra):
    hub.add_job(clip, tone_wav(seconds), cls="LOW", lease_s=lease_s, fast=False)
    hub.pending[-1]["extra"] = {"challenger": True, "greedy": True, "fast": False, **({"model": model} if model else {}),
                                **extra}


def worker(tmp_path, hub, whisper, **kw):
    _claim_extra(hub)
    return W.Worker(make_cfg(tmp_path, hub, whisper, **kw), run=no_smi)


def live_try(w, whisper, mid="atc-test"):
    """A try model's server (made up) on the fake whisper-server's port: what a challenger runs on."""
    e = W.check_catalog(two_models())[mid]
    port = int(whisper.url.split(":")[2].split("/")[0])
    s = W.ModelServer(e, {}, port, proc=None, timeout_s=10)
    s.ok, s.trial = True, True
    w.stt_models.servers[mid] = s
    return s


def released(hub) -> list:
    return [r[3]["why"] for r in hub.calls("/release")]


def test_a_challenger_decodes_greedily_on_its_try_model_and_watches(tmp_path, whub, whisper):
    w = worker(tmp_path, whub, whisper)
    live_try(w, whisper)
    challenger(whub, model="atc-test")
    with running(w):
        wait_for(lambda: whub.accepted(), what="the result")
    (req,) = whisper.jobs()
    assert req["fields"]["temperature_inc"] == b"0.0" and req["fields"]["temperature"] == b"0.0"
    assert whub.accepted()[0]["model"] == "atc-test"


def test_a_challenger_never_runs_on_a_live_server(tmp_path, whub, whisper):
    """Whatever the hub says (L1): never on a server that serves live traffic, worker.toml's whisper_server or a
    planned model's, since whisper-server can't cut a decode short. A model served live here runs a challenger only on
    its separate try instance: none loaded, "model not loaded". No model named: "model serves live traffic"."""
    w = worker(tmp_path, whub, whisper)
    w.stt_models.want = ["atc-test"]
    w.stt_models.offer = w.stt_models.forget_offer = lambda ans: None   # (this fake hub names no models)
    live = live_try(w, whisper)
    live.trial = False                                                   # atc-test's live (planned) server
    challenger(whub, clip="CH-1", model=w.cfg.model)
    challenger(whub, clip="CH-2", model="atc-test")
    challenger(whub, clip="CH-3")
    with running(w):
        wait_for(lambda: len(whub.calls("/release")) == 3, what="three handed back")
    assert released(whub) == ["model not loaded", "model not loaded", "model serves live traffic"]
    assert whisper.jobs() == [] and not whub.calls("/audio") and live.inuse == 0


def test_a_challenger_for_the_primarys_model_runs_on_its_separate_instance(tmp_path, whub, whisper):
    """The primary's model as a try id: a separate try instance of the same files on its own port (<id>@try); the
    challenger decodes there, and the live clip after it on worker.toml's whisper-server, never held up by it."""
    other = FakeWhisper()                                                # (the separate instance's server)
    try:
        w = worker(tmp_path, whub, whisper)
        w.stt_models.try_ = [w.cfg.model]
        w.stt_models.offer = w.stt_models.forget_offer = lambda ans: None
        e = dict(W.check_catalog(two_models())["atc-test"], id=w.cfg.model)
        s = W.ModelServer(e, {}, int(other.url.split(":")[2].split("/")[0]), proc=None, timeout_s=10)
        s.ok, s.trial, s.slot = True, True, w.cfg.model + W.TRY_SLOT
        w.stt_models.servers[s.slot] = s
        assert w.stt_models.try_slot(w.cfg.model) == s.slot and w.stt_models.try_ready() == [w.cfg.model]
        assert w.stt_models.ready() == []                                  # (a slot is never offered as a live model)
        challenger(whub, clip="CH-1", model=w.cfg.model)
        whub.add_job("LIVE-1", tone_wav(1.5), cls="URGENT", lease_s=4.0, fast=True)
        with running(w):
            wait_for(lambda: len(whub.accepted()) == 2, what="both results")
        assert len(other.jobs()) == 1 and len(whisper.jobs()) == 1         # each on its own server
        assert other.jobs()[0]["fields"]["temperature_inc"] == b"0.0"      # (the challenger: greedy, there)
        # (a claim cut off by the worker stopping reaches the fake hub with no body: not one the worker made whole)
        claims = [r for r in whub.calls("/claim") if r[3]]
        assert claims and all(r[3]["try_loaded"] == [w.cfg.model] for r in claims)
    finally:
        other.stop()


def test_a_challenger_gives_way_to_the_llm_and_never_preempts_it(tmp_path, whub, whisper):
    w = worker(tmp_path, whub, whisper)
    w.llm_job = {"lease": "a" * 16}                                  # an LLM job held
    w._llm_call = type("Gen", (), {"abort": lambda self: None})()  # (a generation in flight)
    live_try(w, whisper)
    challenger(whub, model="atc-test", fast=True)                  # (even if the hub said fast)
    with running(w):
        wait_for(lambda: whub.calls("/release"), what="handed back")
    assert released(whub) == ["busy: LLM"] and not w._preempt.is_set()
    assert whisper.jobs() == [] and not whub.calls("/audio")


def test_an_llm_job_that_comes_mid_decode_takes_the_gpu_back(tmp_path, whub, whisper):
    whisper.delay = 2.0
    w = worker(tmp_path, whub, whisper)
    whisper.before = lambda f: setattr(w, "llm_job", {"lease": "b" * 16}) if len(f.get("file", b"")) > 40000 else None
    live_try(w, whisper)
    challenger(whub, model="atc-test")
    with running(w):
        wait_for(lambda: whub.calls("/release"), what="handed back")
        wait_for(lambda: whisper.aborted == 1, what="the decode aborted")
    assert released(whub) == ["busy: LLM"] and not whub.accepted() and not w._preempt.is_set()


def test_a_challenger_runs_only_on_its_own_model(tmp_path, whub, whisper):
    w = worker(tmp_path, whub, whisper)
    challenger(whub, model="atc-test")                              # not loaded here
    with running(w):
        wait_for(lambda: whub.calls("/release"), what="handed back")
    assert released(whub) == ["model not loaded"] and whisper.jobs() == []       # never the primary instead


def test_a_challenger_on_a_try_model(tmp_path, whub, whisper):
    w = worker(tmp_path, whub, whisper)
    e = W.check_catalog(two_models())["atc-test"]
    port = int(whisper.url.split(":")[2].split("/")[0])
    s = W.ModelServer(e, {}, port, proc=None, timeout_s=10)
    s.ok, s.trial = True, True
    w.stt_models.servers["atc-test"] = s
    challenger(whub, model="atc-test")
    with running(w):
        wait_for(lambda: whub.accepted(), what="the result")
    assert whub.accepted()[0]["model"] == "atc-test" and s.inuse == 0
    assert whisper.jobs()[0]["fields"]["temperature_inc"] == b"0.0"


def test_a_try_model_unloading_ends_its_challenger_at_once(tmp_path, whub, whisper):
    whisper.delay = 2.0
    w = worker(tmp_path, whub, whisper)
    e = W.check_catalog(two_models())["atc-test"]
    port = int(whisper.url.split(":")[2].split("/")[0])
    s = W.ModelServer(e, {}, port, proc=None, timeout_s=10)
    s.ok, s.trial = True, True
    w.stt_models.servers["atc-test"] = s
    whisper.before = lambda f: setattr(s, "draining", True) if len(f.get("file", b"")) > 40000 else None
    challenger(whub, model="atc-test")
    with running(w):
        wait_for(lambda: whub.calls("/release"), what="handed back")
        wait_for(lambda: whisper.aborted == 1, what="the decode aborted")
    assert released(whub) == ["model unloading"] and s.inuse == 0


def test_preempted_by_the_hub_it_stops_at_once_and_says_nothing_more(tmp_path, whub, whisper, caplog):
    caplog.set_level(logging.INFO, logger="sizeup.stt_worker")
    whisper.delay = 3.0
    whub.watch_max = 5.0
    w = worker(tmp_path, whub, whisper)
    t: dict = {}

    def before(f):
        if len(f.get("file", b"")) > 40000 and "at" not in t:
            t["at"] = time.monotonic()
            threading.Timer(0.2, whub.preempt_all).start()
    whisper.before = before
    live_try(w, whisper)
    challenger(whub, model="atc-test")
    with running(w):
        wait_for(lambda: w.counts.get("preempted") == 1, what="preempted")
        gone = time.monotonic()
        wait_for(lambda: whisper.aborted == 1, what="the decode aborted")
        whisper.before, whisper.delay = None, 0.0
        whub.add_job("LIVE-1", tone_wav(1.0), cls="URGENT", lease_s=4.0, fast=True)   # then a live clip at once
        wait_for(lambda: whub.accepted(), what="the live clip")
    assert gone - t["at"] < 1.5
    assert not whub.calls("/complete")[:-1] and not whub.calls("/release")        # no complete, no release for it
    assert len(whub.calls("/complete")) == 1 and whub.accepted()[0]["text"]
    assert any(r.endswith("/watch") for _, r, _, _ in whub.requests)
    assert "preempted" in caplog.text and "Radio check" not in caplog.text


def test_an_older_hub_without_the_watch_extends_every_half_second(tmp_path, whub, whisper):
    whub.watch = False
    whisper.delay = 1.3
    w = worker(tmp_path, whub, whisper)
    live_try(w, whisper)
    challenger(whub, model="atc-test", lease_s=30.0)
    with running(w):
        wait_for(lambda: whub.accepted(), what="the result")
    assert len(whub.calls("/watch")) == 1 and len(whub.calls("/extend")) >= 2   # (a lease of 30 s: not its half)


def test_an_older_hub_that_takes_the_lease_back_preempts_it(tmp_path, whub, whisper):
    whub.watch = False
    whisper.delay = 3.0
    w = worker(tmp_path, whub, whisper)
    whisper.before = lambda f: threading.Timer(0.3, whub.expire_all).start() if len(f.get("file", b"")) > 40000 else None
    live_try(w, whisper)
    challenger(whub, model="atc-test", lease_s=30.0)
    with running(w):
        wait_for(lambda: w.counts.get("preempted") == 1, what="preempted")
        wait_for(lambda: whisper.aborted == 1, what="the decode aborted")
    assert not whub.calls("/complete") and not whub.calls("/release")


def test_gaming_ends_a_challenger_at_once(tmp_path, whub, whisper):
    whisper.delay = 3.0
    w = worker(tmp_path, whub, whisper)
    whisper.before = (lambda f: W.Control(w.cfg.control_path).set(gaming=True)
                      if len(f.get("file", b"")) > 40000 else None)
    live_try(w, whisper)
    challenger(whub, model="atc-test", lease_s=30.0)
    with running(w):
        wait_for(lambda: whub.calls("/release"), what="handed back")
        wait_for(lambda: whisper.aborted == 1, what="the decode aborted")
    assert released(whub)[0].startswith("gaming") and not whub.accepted()


def test_the_worker_says_it_takes_challenger_jobs_in_hello_state_and_claim(tmp_path):
    """caps ["challenger"]: this worker.py takes challenger / greedy jobs, their watch preemption and stt_models.try.
    The hub sends challenger jobs only to a worker whose latest hello, state or claim said so."""
    from tests.test_stt_worker import FakeWhisper
    hub, whisper = FakeHub(), FakeWhisper()
    try:
        w = W.Worker(make_cfg(tmp_path, hub, whisper), run=no_smi)
        with running(w):
            wait_for(lambda: hub.calls("/claim") and hub.calls("/state"), what="a claim and a heartbeat")
        for route in ("/hello", "/state", "/claim"):
            assert all(r[3]["caps"] == ["challenger", "challenger_same_model"] for r in hub.calls(route)), route
        assert W.CAPS == ("challenger", "challenger_same_model")
    finally:
        hub.stop()
        whisper.stop()


class StopProc:
    """A try server's process (a fake): stop() recorded."""

    def __init__(self):
        self.stopped = 0

    def running(self):
        return not self.stopped

    def stop(self):
        self.stopped += 1


def try_server(w, whisper, mid="atc-test"):
    e = W.check_catalog(two_models())[mid]
    port = int(whisper.url.split(":")[2].split("/")[0])
    s = W.ModelServer(e, {}, port, proc=StopProc(), timeout_s=10)
    s.ok, s.trial = True, True
    w.stt_models.servers[mid] = s
    w.stt_models.trial = mid
    w.stt_models.try_ = [mid]
    return s


def test_a_preempted_challenger_stops_its_whisper_try_server_as_an_unload(tmp_path, whub, whisper):
    """whisper-server never stops a decode when its client goes away: a challenger cut short on a whisper-ggml try
    model's server stops that server at once (the GPU is the live clip's), an unload: no failure, never marked bad."""
    whisper.delay = 3.0
    whub.watch_max = 5.0
    w = worker(tmp_path, whub, whisper)
    s = try_server(w, whisper)
    whisper.before = lambda f: threading.Timer(0.2, whub.preempt_all).start() if len(f.get("file", b"")) > 40000 \
        else None
    challenger(whub, model="atc-test")
    with running(w):
        wait_for(lambda: w.counts.get("preempted") == 1, what="preempted")
        wait_for(lambda: s.proc.stopped == 1, what="its server stopped")
    m = w.stt_models
    assert "atc-test" not in m.servers and m.trial == ""
    assert m.status.get("atc-test") in (None, "try: unloaded (preempted)")   # (this hub wants no try model after)
    assert not m.bad(s.sha) and not m._fails and not m._sha_retry and not m._retry.get("atc-test")


def test_a_challenger_handed_back_for_gaming_stops_its_whisper_try_server_too(tmp_path, whub, whisper):
    whisper.delay = 3.0
    w = worker(tmp_path, whub, whisper)
    s = try_server(w, whisper)
    whisper.before = lambda f: W.Control(w.cfg.control_path).set(gaming=True) if len(f.get("file", b"")) > 40000 \
        else None
    challenger(whub, model="atc-test")
    with running(w):
        wait_for(lambda: whub.calls("/release"), what="handed back")
        wait_for(lambda: s.proc.stopped == 1, what="its server stopped")
    assert released(whub)[0].startswith("gaming") and not w.stt_models.bad(s.sha)


def test_a_live_clip_never_waits_on_a_challenger_whose_model_the_hub_comes_to_want(tmp_path, whub, whisper):
    """Mid-decode the hub comes to want the challenger's model, then preempts the challenger for a live clip: its
    whisper-ggml server, still a try server (moved, never made live), is stopped at once, so the GPU is the live
    clip's; never a failure."""
    whisper.delay = 3.0
    whub.watch_max = 5.0
    w = worker(tmp_path, whub, whisper)
    s = try_server(w, whisper)
    m = w.stt_models

    def before(f):
        if len(f.get("file", b"")) > 40000:
            m.want = ["atc-test"]
            m._try_goes_live(s)                                      # (the models thread, mid-decode)
            threading.Timer(0.2, whub.preempt_all).start()
    whisper.before = before
    challenger(whub, model="atc-test")
    with running(w):
        wait_for(lambda: w.counts.get("preempted") == 1, what="preempted")
        wait_for(lambda: s.proc.stopped == 1, what="its server stopped")
    assert s.trial and s.slot == "atc-test" + W.TRY_SLOT and not m.servers and m.trial == ""
    assert not m.bad(s.sha) and not m._fails and not m._sha_retry


def test_a_llama_asr_try_server_is_left_running(tmp_path, whisper):
    w = W.Worker(make_cfg(tmp_path, FakeHub(), whisper), run=no_smi)
    s = try_server(w, whisper, "asr-test")
    assert not w.stt_models.unload_try(s, "preempted")                  # (closing the connection stops llama-server)
    assert s.proc.stopped == 0 and "asr-test" in w.stt_models.servers
    p = try_server(w, whisper)
    p.trial = False                                                     # a planned (live) model: never stopped here
    assert not w.stt_models.unload_try(p, "preempted") and p.proc.stopped == 0


def test_unused_try_models_take_turns_and_back_off_never_a_restart_loop(tmp_path, monkeypatch, caplog):
    """The first try id sat unused: unloaded, the second (never reached before) loads in its turn; neither is started
    again at once, each rests longer the more often it sat unused, and a lone try model is never unloaded for idleness."""
    caplog.set_level(logging.INFO)
    m, procs, clock = rig(tmp_path, monkeypatch)
    m.try_ = ["try-test", "try-two"]
    champions(m)
    go(m)
    answer(m, "try-test")
    go(m)
    assert m.trial == "try-test" and m.status["try-two"] == "try: waiting, try-test holds the try slot"
    assert "models: try-two: not started: try: waiting, try-test holds the try slot" in caplog.text
    clock[0] += W.TRY_IDLE_S + 1
    go(m)
    assert not m.trial and "try-test" not in m.servers
    n = len(procs)
    go(m)
    assert m.trial == "try-two" and len(procs) == n + 1             # its turn; try-test rests
    answer(m, "try-two")
    clock[0] += W.TRY_IDLE_S + 1
    go(m)
    assert not m.trial                                              # try-test's 10 min rest is over: it takes the turn
    go(m)
    assert m.trial == "try-test"
    answer(m, "try-test")
    clock[0] += W.TRY_IDLE_S + 1
    go(m)
    go(m)
    assert m.trial == "try-two"                                     # (never the same one twice in a row)
    assert "resting 20 min" in caplog.text                          # unused twice: the rest doubled
    answer(m, "try-two")
    m.try_ = ["try-two"]
    clock[0] += 10 * W.TRY_IDLE_S
    go(m)
    assert m.trial == "try-two"                                     # alone: stays loaded however long it is unused


def test_a_try_model_that_cannot_load_is_logged_once_and_never_made_to_wait_for(tmp_path, monkeypatch, caplog):
    """An unused try model unloads only for one that could load: a second left out for room is no reason to unload
    the first, and the reason it is left out is logged once."""
    caplog.set_level(logging.INFO)
    m, procs, clock = rig(tmp_path, monkeypatch, llm_mb=2500)       # 1152 left: try-test (1400) never fits
    m.try_ = ["try-test", "try-two"]
    champions(m)
    go(m)
    assert m.trial == "try-two" and m.status["try-test"] == "try: no room"
    answer(m, "try-two")
    clock[0] += W.TRY_IDLE_S + 1
    go(m)
    assert m.trial == "try-two"                                     # try-test can't load: no swap for nothing
    assert caplog.text.count("models: try-test: not started: try: no room") == 1


def test_a_wanted_model_missing_from_the_catalog_says_so_once(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    m, procs, clock = rig(tmp_path, monkeypatch)
    m.want = ["no-such-model"]
    go(m)
    go(m)
    assert m.status["no-such-model"] == "not in the catalog"
    assert caplog.text.count("models: no-such-model: not started: not in the catalog") == 1


def test_an_unused_try_model_yields_to_one_that_can_load_now_however_long_it_was_left_out(tmp_path, monkeypatch):
    """B loaded while A waited out a retry; the question is asked live, so once the retry is over an unused B yields
    to A (no stale list keeps it loaded), and an id after the loaded one that has no room never makes it unload."""
    m, procs, clock = rig(tmp_path, monkeypatch)
    m.try_ = ["try-test", "try-two"]
    m._retry["try-test"] = clock[0] + 2000
    champions(m)
    go(m)
    assert m.trial == "try-two"
    answer(m, "try-two")
    clock[0] += W.TRY_IDLE_S + 1
    go(m)
    assert m.trial == "try-two"                                     # A still waits out its retry
    clock[0] += 1500
    go(m)
    assert not m.trial
    go(m)
    assert m.trial == "try-test"
    (tmp_path / "t2").mkdir()
    m2, procs2, clock2 = rig(tmp_path / "t2", monkeypatch, llm_mb=2500)   # 1152 left: try-test (1400) never fits
    m2.try_ = ["try-two", "try-test"]
    champions(m2)
    go(m2)
    answer(m2, "try-two")
    clock2[0] += W.TRY_IDLE_S + 1
    go(m2)
    assert m2.trial == "try-two"                                    # the one after it can't load: no swap for nothing


def _idle_a(tmp_path, monkeypatch, llm_mb=2000.0):
    m, procs, clock = rig(tmp_path, monkeypatch, llm_mb=llm_mb)
    m.try_ = ["try-two", "try-test"]
    champions(m)
    go(m)
    assert m.trial == "try-two"
    answer(m, "try-two")
    clock[0] += W.TRY_IDLE_S + 1
    return m, procs, clock


def test_an_idle_try_model_stays_loaded_when_the_next_would_be_refused_for_the_llms_room(tmp_path, monkeypatch):
    m, procs, clock = _idle_a(tmp_path, monkeypatch, llm_mb=2500)   # try-test (1400) needs the LLM's room
    m.worker_llm_priority, m.llm_room_ok = "yield", False           # the room is given up, but llama-server still runs
    assert m._try_check("try-test", None, False)[2] is None
    go(m, llm_running=True)
    assert m.trial == "try-two" and "try-two" in m.servers
    assert m._try_turn(m.servers["try-two"], None, True) is False


def test_an_idle_try_model_stays_loaded_while_the_next_is_not_downloaded_then_swaps_once_cached(tmp_path, monkeypatch):
    m, procs, clock = _idle_a(tmp_path, monkeypatch)
    f = m.catalog["try-test"]["files"]["model"]
    path = m.path_of(f)
    data = path.read_bytes()
    path.unlink()
    fetched = []
    real = m.fetch_files
    monkeypatch.setattr(m, "fetch_files", lambda e, stop, status=None: fetched.append(e["id"]) or False)
    go(m)
    assert m.trial == "try-two" and fetched == ["try-test"]     # the download starts; A stays loaded
    go(m)
    assert m.trial == "try-two"
    path.write_bytes(data)                                      # cached now
    monkeypatch.setattr(m, "fetch_files", real)
    go(m)
    assert not m.trial
    go(m)
    assert m.trial == "try-test"


def test_an_idle_try_model_stays_loaded_when_the_next_ones_separate_instance_is_parked(tmp_path, monkeypatch):
    m, procs, clock = _idle_a(tmp_path, monkeypatch)
    m.want = ["asr-test", "atc-test", "try-test"]               # served live here: its try runs as try-test@try
    m._retry["try-test@try"] = clock[0] + 5000
    assert m.try_slot("try-test") == "try-test@try"
    assert m._try_turn(m.servers["try-two"]) is False
    clock[0] += 6000
    m.servers["try-two"].last_used = clock[0] - W.TRY_IDLE_S - 1
    assert m._try_turn(m.servers["try-two"]) is True


def test_state_for_ids_no_longer_try_is_forgotten(tmp_path, monkeypatch):
    m, procs, clock = rig(tmp_path, monkeypatch)
    m.try_ = ["try-two"]
    m._try_rest["gone"] = 1.0
    m._try_idle_n["gone"] = 2
    m._noted["gone"] = m._noted["gone@try"] = "x"
    m._try_rest["try-two"] = 1.0
    go(m)
    assert "gone" not in m._try_rest and "gone" not in m._try_idle_n and not any(k.startswith("gone") for k in m._noted)
    assert "try-two" in m._try_rest


def test_no_room_says_the_numbers_once_and_never_starves_the_llm_or_churns(tmp_path, monkeypatch, caplog):
    """The real PC: 10,752 MB budget, primary 1000, LLM 6179 leaves 3573: the 3800 challenger has no room (logged once
    with the numbers, llama-server untouched), the 2300 one loads and stays, never unloaded for the other."""
    caplog.set_level(logging.INFO)
    m, procs, clock = rig(tmp_path, monkeypatch, llm_mb=6179)
    m.want = []
    m.try_ = ["asr-test", "atc-test"]
    go(m, llm_running=True)
    assert m.trial == "atc-test" and not m.servers["atc-test"].in_llm_room
    answer(m, "atc-test")
    assert caplog.text.count("need 3800 MB, free 3573 of 10752 MB") == 1
    n = len(procs)
    for _ in range(3):
        clock[0] += W.TRY_IDLE_S + 1
        go(m, llm_running=True)
    assert m.trial == "atc-test" and len(procs) == n               # no churn: asr never fits beside the LLM
    assert caplog.text.count("need 3800 MB, free 3573 of 10752 MB") == 1
    assert m.llm_room_ok                                            # the LLM was never asked to give way


def test_a_swap_counts_the_try_occupant_as_reclaimable(tmp_path, monkeypatch):
    """With the LLM at 5000 MB the 3800 challenger fits beside primary + LLM only when the 2300 one is not loaded:
    it takes the slot on its turn (the occupant is not counted against it)."""
    m, procs, clock = rig(tmp_path, monkeypatch, llm_mb=5000)
    m.want = []
    m.try_ = ["atc-test", "asr-test"]
    go(m)
    assert m.trial == "atc-test"
    answer(m, "atc-test")
    clock[0] += W.TRY_IDLE_S + 1
    go(m)
    assert not m.trial and "atc-test" not in m.servers
    go(m)
    assert m.trial == "asr-test"
