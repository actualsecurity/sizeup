"""A GPU worker's settings from the hub (#968): the hub's desired-config document per worker (sizeup/cloud/workerconfig.py,
sizeup/cloud/sttworkers.py) and the worker's side of it (deploy/stt-worker/worker.py HubConfig): the same rules on both
sides, precedence over worker.toml, applying at once / when idle / by a server restart and its self-test, the rollback
to the last good values and their keeping over a restart, older hubs and workers, the standby fence, the audit and
Health's label; the merge with #871 (the one idle-switch lock, its test of a restarted server) and #964 (one argv
builder: the runtime's program, the flags, the catalog LLM's model args) and llm_priority's precedence. No GPU and no
network beyond 127.0.0.1: whisper-server and llama-server are the fakes of tests/test_stt_worker*.py, their processes
fakes of Popen. Every id, name and path is made up."""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path

import pytest

from sizeup.cloud import workerconfig as wc
from sizeup.cloud.sttworkers import WorkerApi, WorkerError, WorkerRegistry
from tests.stt_worker_module import W
from tests.test_stt_worker import FakeHub, FakeSmi, FakeWhisper, TOKEN, make_cfg, no_smi

FLAG_PATH = "models/made-up-vad-model-7c1e.bin"     # a value that must never reach the log


@pytest.fixture(autouse=True)
def no_values_in_logs(caplog):
    """Every test: the worker logs at DEBUG, and no value the hub sent (only key names) reaches its log."""
    caplog.set_level(logging.DEBUG, logger="sizeup.stt_worker")
    level = W.log.level
    yield
    W.log.setLevel(level)
    assert FLAG_PATH not in caplog.text and "-61.5" not in caplog.text and TOKEN not in caplog.text


@pytest.fixture
def hub():
    h = FakeHub()
    yield h
    h.stop()


@pytest.fixture
def whisper():
    w = FakeWhisper()
    yield w
    w.stop()


def doc(values: dict) -> dict:
    """values as the hub keeps them (a number as a float, ...); a key it wouldn't keep as it is (what a newer or a
    broken hub might send)."""
    out = {}
    for k, v in values.items():
        try:
            out[k] = wc.check_value(k, v)
        except wc.ConfigValueError:
            out[k] = v
    return out


def offer(values: dict) -> dict:
    """A hello or state answer with the hub's settings, as WorkerApi sends them."""
    return {"ok": True, "pool_on": True, "config": wc.desired(doc(values))}


class Proc:
    """A server process (Popen): exits at once with 1 when told to (a flag the server refuses)."""
    n = 0

    def __init__(self, argv, exits: bool):
        Proc.n += 1
        self.argv, self.pid, self.code, self.stdout = list(argv), 7000 + Proc.n, (1 if exits else None), None

    def poll(self):
        return self.code

    def terminate(self):
        self.code = -15 if self.code is None else self.code

    def kill(self):
        self.code = -9

    def wait(self, timeout=None):
        return self.code


class Popen:
    """Popen for the servers: a command line with `bad` in it exits at once (or, decode_fail, starts but whisper-server
    answers no decode)."""

    def __init__(self, whisper: FakeWhisper | None = None, bad: str = "99", decode_fail: bool = False):
        self.whisper, self.bad, self.decode_fail, self.started = whisper, bad, decode_fail, []

    def __call__(self, argv, **kw):
        bad = self.bad in argv
        if self.whisper is not None and self.decode_fail:
            self.whisper.fail = 500 if bad else None
        p = Proc(argv, exits=bad and not self.decode_fail)
        self.started.append(p)
        return p


SERVER = ["whisper-server", "-m", "models/ggml-large-v3-turbo-q5_0.bin", "--port", "8179", "-t", "4", "-sns"]


def server_worker(tmp_path, hub, whisper, popen, **kw) -> W.Worker:
    """A worker that runs its own whisper-server (a fake process; the fake whisper-server answers on its port),
    started."""
    cfg = make_cfg(tmp_path, hub, whisper, whisper_server=list(SERVER), local_keys=["whisper_server", "gate_dbfs"],
                   gate_dbfs=-60.0, **kw)
    w = W.Worker(cfg, run=no_smi, popen=popen)
    w.proc.ensure(False)
    assert w.proc.running()
    return w


@pytest.fixture(autouse=True)
def no_quiet_wait(monkeypatch):
    """idle_switch's "just started" / "gaming just ended" wait (UPDATE_QUIET_S) off: a worker made now may switch."""
    monkeypatch.setattr(W, "UPDATE_QUIET_S", 0.0)
    monkeypatch.setattr(W, "RUNTIME_TEST_S", 5.0)


# --- the same rules on both sides -------------------------------------------------------------------------------

def test_the_hub_and_the_worker_have_the_same_keys_and_rules():
    assert wc.KEYS == W.HUB_KEYS
    assert wc.SERVER_OWNED == W.SERVER_OWNED and wc.STT_LANGUAGE == W.STT_LANGUAGE
    assert wc.FLAG_VALUES == W.HUB_FLAG_VALUES
    assert wc.FLAGS["whisper"] == W.hub_flags_allowed("whisper") and wc.FLAGS["llm"] == W.hub_flags_allowed("llm")
    assert wc.LOG_LEVELS == tuple(W.LOG_LEVEL_NAMES) and wc.LLM_PRIORITIES == W.LLM_PRIORITIES
    assert wc.VRAM_KEYS == W.HUB_VRAM_KEYS and wc.FLAGS_MAX == W.HUB_FLAGS_MAX
    # every option that takes a value has its value's pattern; the model, where it listens, --reasoning and -vm are the
    # worker's own
    for server in ("whisper", "llm"):
        assert {k for k, takes in wc.FLAGS[server].items() if takes} <= set(wc.FLAG_VALUES), server
    assert {"-vm", "--vad-model"} & set(wc.FLAGS["whisper"]) == set()
    assert {"--reasoning", "-rea", "-m", "--model"} & set(wc.FLAGS["llm"]) == set()
    # every hub key is a worker.toml key too (worker.toml's value: the fallback), but a server's flags (its argv's)
    fields = {f.name for f in __import__("dataclasses").fields(W.Config)}
    assert {k for k in wc.KEYS if not k.endswith("_flags")} <= fields
    # the bootstrap is never the hub's (#968's audit)
    for local in ("hub_url", "token", "token_file", "cf_client_id", "cf_client_secret", "state_dir", "log_file",
                  "models_dir", "base_dir", "nvidia_smi", "catalog_file", "whisper_url", "llm_url", "whisper_server",
                  "llm_server", "llm_model", "llm_model_sha256", "heartbeat_s", "claim_wait_s", "tick_s"):
        assert local not in wc.KEYS


CASES = [
    ("gate_dbfs", -50, -50.0), ("gate_dbfs", -90, -90.0), ("gate_dbfs", -20, -20.0), ("gate_dbfs", -120, None),
    ("gate_dbfs", -91, None), ("gate_dbfs", -10, None), ("gate_dbfs", "x", None),
    ("gate_dbfs", True, None), ("gate_dbfs", math.inf, None), ("gaming_samples", 3, 3), ("gaming_samples", 3.0, 3),
    ("gaming_samples", 2.5, None), ("gaming_samples", 0, None), ("keep_awake", False, False), ("keep_awake", 0, None),
    ("keep_awake", "false", None), ("log_level", "debug", "debug"), ("log_level", "trace", None),
    ("llm_priority", "keep", "keep"), ("llm_priority", "Keep", None), ("llm_stop_gaming_s", -1, -1.0),
    ("vram_budget_mb", 10752, 10752.0), ("vram_budget_mb", 999999, None),
    ("whisper_flags", ["-t", "6", "--vad", "-nth", "0.6"], ["-t", "6", "--vad", "-nth", "0.6"]),
    ("whisper_flags", ["-lpt", "-1.0", "--entropy-thold=2.4"], ["-lpt", "-1.0", "--entropy-thold=2.4"]),
    ("whisper_flags", ["-l", "en"], ["-l", "en"]), ("whisper_flags", ["--language=en"], ["--language=en"]),
    ("whisper_flags", ["-l", "de"], None), ("whisper_flags", ["-l", "en", "-l", "fr"], None),   # (every -l)
    ("whisper_flags", ["-m", "other.bin"], None), ("whisper_flags", ["--host", "0.0.0.0"], None),
    ("whisper_flags", ["--port", "9000"], None), ("whisper_flags", ["-dl"], None), ("whisper_flags", ["-t"], None),
    ("whisper_flags", ["--vad=1"], None), ("whisper_flags", "-t 6", None), ("whisper_flags", ["-t", 6], None),
    ("whisper_flags", ["-sns"] * 41, None),
    # a file path from the hub (a network share's): -vm is the worker's own, and no value is ever a path
    ("whisper_flags", ["--vad", "-vm", FLAG_PATH], None), ("whisper_flags", ["--vad-model=silero.bin"], None),
    ("whisper_flags", ["-t", "\\\\files.example.org\\share"], None), ("whisper_flags", ["-t", "../4"], None),
    ("whisper_flags", ["-t", "c:4"], None), ("whisper_flags", ["-t", "six"], None),
    ("whisper_flags", ["-t", "-sns"], None), ("whisper_flags", ["-t", "4", "-t", "-1"], None),
    ("llm_flags", ["-c", "4096", "-ngl", "99", "--jinja"], ["-c", "4096", "-ngl", "99", "--jinja"]),
    ("llm_flags", ["-ngl", "auto", "-fa", "on", "-ctk", "q8_0"], ["-ngl", "auto", "-fa", "on", "-ctk", "q8_0"]),
    ("llm_flags", ["--api-key", "k"], None), ("llm_flags", ["-m", "x.gguf"], None), ("llm_flags", ["-hf", "o/m"], None),
    ("llm_flags", ["--host=0.0.0.0"], None), ("llm_flags", ["--mmproj", "p.gguf"], None),
    ("llm_flags", ["--reasoning", "on"], None), ("llm_flags", ["-rea", "off"], None),       # (the model's: #964)
    ("llm_flags", ["-fa", "maybe"], None), ("llm_flags", ["-c", "4096", "-c", "big"], None),
    ("llm_flags", ["-ctk", "--jinja"], None),
]


@pytest.mark.parametrize("key, value, want", CASES)
def test_a_value_is_taken_or_refused_alike_on_the_hub_and_the_worker(key, value, want):
    if want is None:
        with pytest.raises(wc.ConfigValueError) as hub_err:
            wc.check_value(key, value)
        with pytest.raises(W.ConfigError) as worker_err:
            W.check_hub_value(key, value)
        assert str(hub_err.value) == str(worker_err.value) or key not in str(hub_err.value)   # (the same words)
        assert FLAG_PATH not in str(hub_err.value) and "files.example.org" not in str(hub_err.value)
    else:
        assert wc.check_value(key, value) == want == W.check_hub_value(key, value)
        assert type(wc.check_value(key, value)) is type(want)


def test_a_flags_words_say_why_it_was_refused():
    for key, value, why in (("whisper_flags", ["--vad", "-vm", FLAG_PATH], "-vm the worker's own"),
                            ("llm_flags", ["-rea", "off"], "-rea the worker's own"),
                            ("whisper_flags", ["-t", "../4"], "-t: no paths"),
                            ("whisper_flags", ["-t", "-sns"], "-t: a value, not an option"),
                            ("whisper_flags", ["-t", "six"], "-t: a whole number"),
                            ("whisper_flags", ["-l", "en", "-l", "fr"], "-l: en")):
        with pytest.raises(W.ConfigError, match=why):
            W.check_hub_value(key, value)
        with pytest.raises(wc.ConfigValueError, match=why):
            wc.check_value(key, value)


def test_the_vram_settings_stay_within_the_gpus_memory_on_both_sides():
    assert wc.check_value("vram_budget_mb", 12000, gpu_total=12282) == 12000.0
    with pytest.raises(wc.ConfigValueError, match="GPU's 12282 MB"):
        wc.check_value("vram_budget_mb", 16000, gpu_total=12282)
    with pytest.raises(W.ConfigError, match="GPU's 12282 MB"):
        W.check_hub_value("vram_budget_mb", 16000, 12282.0)
    assert W.check_hub_value("vram_budget_mb", 16000) == 16000.0         # (no GPU reading: the range only)
    # the reserve is less than the whole GPU; a budget holds at least the primary model
    with pytest.raises(wc.ConfigValueError, match="all of the GPU's"):
        wc.check_value("vram_reserve_mb", 12282, gpu_total=12282)
    with pytest.raises(W.ConfigError, match="all of the GPU's"):
        W.check_hub_value("vram_reserve_mb", 12282, 12282.0)
    with pytest.raises(wc.ConfigValueError, match="under primary_vram_mb"):
        wc.changes({}, {"vram_budget_mb": 800, "primary_vram_mb": 1000})
    assert wc.changes({}, {"vram_budget_mb": 0, "primary_vram_mb": 1000})["vram_budget_mb"] == 0.0   # (0: the GPU's)
    clean, errors = W.check_hub_config({"vram_budget_mb": 800, "primary_vram_mb": 1000})
    assert clean == {"primary_vram_mb": 1000.0} and errors == {"vram_budget_mb": "under primary_vram_mb"}


def test_off_switches_that_can_lose_the_worker_are_warned_about():
    assert wc.warnings({"keep_awake": True, "managed_models": True}) == []
    w = wc.warnings({"keep_awake": False, "managed_models": False})
    assert len(w) == 2 and w[0].startswith("keep_awake off") and w[1].startswith("managed_models off")


def test_a_key_the_worker_owns_or_doesnt_know_is_never_taken():
    clean, errors = W.check_hub_config({"hub_url": "https://elsewhere.example.org", "token": "x", "state_dir": "/tmp",
                                        "from_a_newer_hub": 1, "gate_dbfs": -50, "gaming_samples": "two"})
    assert clean == {"gate_dbfs": -50.0}
    assert errors == {"hub_url": "worker.toml only", "token": "worker.toml only", "state_dir": "worker.toml only",
                      "from_a_newer_hub": "unknown", "gaming_samples": "a whole number from 1 to 60"}


def test_the_rev_is_a_hash_of_the_values_and_the_schema_lists_every_key():
    from tests import contracts as c
    a = wc.rev({"gate_dbfs": -50.0, "keep_awake": True})
    assert a == wc.rev({"keep_awake": True, "gate_dbfs": -50.0}) and wc.REV.fullmatch(a) and a != wc.rev({})
    for name in ("stt-worker-hello-answer", "stt-worker-state-answer"):
        props = c.load(name)["properties"]["config"]["properties"]["values"]["properties"]
        assert list(props) == list(wc.KEYS), name
        for k, (kind, lo, hi, _when) in wc.KEYS.items():
            p = props[k]
            assert p["type"] == {"bool": "boolean", "int": "integer", "float": "number", "choice": "string",
                                 "flags": "array"}[kind], k
            if kind in ("int", "float"):
                assert (p["minimum"], p["maximum"]) == (lo, hi), k
            if kind == "choice":
                assert p["x-known"] == list(lo), k
    for name in ("stt-worker-hello", "stt-worker-state"):
        assert c.load(name)["properties"]["config"]["properties"]["state"]["x-known"] == list(wc.STATES), name
    body = c.vector(Path(c.ROOT) / "vectors" / "stt-worker-state-answer" / "valid" / "with-settings.json")
    assert body["config"]["rev"] == wc.rev(body["config"]["values"])


# --- the worker: precedence, applying, the test and the rollback -------------------------------------------------

def test_the_hub_wins_worker_toml_is_the_fallback_and_the_bootstrap_stays_local(tmp_path, hub, whisper, caplog):
    w = server_worker(tmp_path, hub, whisper, Popen())
    hc = w.hub_config
    assert hc.local["gate_dbfs"] == -60.0 and hc.local["whisper_flags"] == ["-t", "4", "-sns"]
    hc.offer(offer({"gate_dbfs": -61.5, "hub_url": "https://elsewhere.example.org"}), w)
    assert w.cfg.gate_dbfs == -60.0 and hc.state == "pending"            # (an "idle" key: the config thread's)
    assert hc.step(w) is True
    assert w.cfg.gate_dbfs == -61.5 and w.cfg.hub_url == hub.url and hc.applied_rev == wc.rev(
        doc({"gate_dbfs": -61.5, "hub_url": "https://elsewhere.example.org"}))
    assert hc.report()["keys"] == {"gate_dbfs": "ok", "hub_url": "worker.toml only"}
    assert caplog.text.count("worker.toml: gate_dbfs is set on the hub") == 1
    hc.offer(offer({"gate_dbfs": -50.0}), w)                            # another value: no second warning
    hc.step(w)
    assert w.cfg.gate_dbfs == -50.0 and caplog.text.count("worker.toml: gate_dbfs is set on the hub") == 1
    hc.offer(offer({}), w)                                               # the admin cleared it: worker.toml's again
    hc.step(w)
    assert w.cfg.gate_dbfs == -60.0 and hc.report() == {"applied_rev": wc.rev({}), "state": "applied",
                                                        "rev": wc.rev({})}


def test_safe_keys_apply_at_once_even_with_a_clip_in_hand(tmp_path, hub, whisper):
    w = W.Worker(make_cfg(tmp_path, hub, whisper), run=FakeSmi())
    w.job = {"lease": "a" * 16}
    vals = {"gaming_mem_mb": 2048, "gaming_util_pct": 70, "keep_awake": False, "log_level": "warning",
            "whisper_timeout_s": 90, "auto_update": False}
    w.hub_config.offer(offer(vals), w)
    assert w.hub_config.applied_rev == wc.rev(doc(vals)) and w.hub_config.state == "applied"
    assert (w.cfg.gaming_mem_mb, w.cfg.gaming_util_pct, w.gpu.cfg.gaming_mem_mb) == (2048.0, 70.0, 2048.0)
    assert w.keep_awake.on is False and W.log.level == logging.WARNING and w.whisper.timeout_s == 90.0
    assert w.updater.cfg.auto_update is False


def test_now_keys_go_first_whatever_the_rest_waits_for(tmp_path, hub, whisper):
    """Review #3: a rev's "now" keys are applied at once, on their own; its idle keys and flags wait for idle."""
    w = server_worker(tmp_path, hub, whisper, Popen())
    w.job = {"lease": "a" * 16}
    vals = {"gaming_samples": 4, "gate_dbfs": -50, "whisper_flags": ["-t", "6"]}
    w.hub_config.offer(offer(vals), w)
    r = w.hub_config.report()
    assert w.cfg.gaming_samples == 4 and w.cfg.gate_dbfs == -60.0 and w.proc.argv == SERVER
    assert r["state"] == "pending" and r["applied_rev"] == ""
    assert r["keys"] == {"gaming_samples": "ok", "gate_dbfs": "pending", "whisper_flags": "pending"}
    kept = json.loads((Path(w.cfg.state_dir) / W.HUB_CONFIG_FILE).read_text())
    assert kept["last_good"] == {"rev": "", "values": {"gaming_samples": 4}}    # (kept for the next start)
    assert w.hub_config.step(w) is False and w.hub_config.why == "a clip"
    w.job = None
    assert w.hub_config.step(w) is True and w.cfg.gate_dbfs == -50.0 and w.proc.argv[-2:] == ["-t", "6"]
    assert w.hub_config.report()["state"] == "applied"


def test_idle_keys_wait_for_the_clip_the_llm_call_and_the_claims(tmp_path, hub, whisper, monkeypatch):
    """Review #8: no idle key or restart while a claim is in flight either: idle_switch drains them (it stops new ones,
    and waits UPDATE_DRAIN_S at most for the ones out)."""
    monkeypatch.setattr(W, "UPDATE_DRAIN_S", 0.3)
    w = W.Worker(make_cfg(tmp_path, hub, whisper), run=FakeSmi())
    w.job = {"lease": "a" * 16}
    w.hub_config.offer(offer({"gate_dbfs": -50}), w)
    assert w.hub_config.step(w) is False and w.cfg.gate_dbfs == -55.0
    assert w.hub_config.report()["state"] == "pending" and w.hub_config.report()["why"] == "a clip"
    w.job, w.llm_job = None, {"lease": "b" * 16}
    assert w.hub_config.step(w) is False and w.hub_config.why == "an LLM job"
    w.llm_job, w._claiming = None, True
    assert w.hub_config.step(w) is False and w.hub_config.why == "busy" and w.cfg.gate_dbfs == -55.0
    w._claiming, w._llm_claiming = False, True
    assert w.hub_config.step(w) is False and w.hub_config.why == "busy"
    w._llm_claiming = False
    assert w.hub_config.step(w) is True and w.cfg.gate_dbfs == -50.0
    assert w.hub_config.report()["keys"] == {"gate_dbfs": "ok"}


def test_new_flags_restart_whisper_server_when_idle_then_its_test(tmp_path, hub, whisper):
    popen = Popen()
    w = server_worker(tmp_path, hub, whisper, popen)
    first = w.proc.proc
    w.control.set(gaming=True)
    w.hub_config.offer(offer({"whisper_flags": ["-t", "6", "-nth", "0.6"]}), w)
    assert w.hub_config.step(w) is False and w.hub_config.why == "gaming" and w.proc.proc is first
    w.control.set(gaming=False)
    seen = []
    w.check_whisper = (lambda real: lambda: (seen.append((w.state(), w.switch_owner)), real())[1])(w.check_whisper)
    assert w.hub_config.step(w) is True
    want = ["whisper-server", "-m", "models/ggml-large-v3-turbo-q5_0.bin", "--port", "8179", "-t", "6", "-nth", "0.6"]
    assert w.proc.argv == want and first.code == -15 and popen.started[-1].argv[:len(want)] == want
    assert w.cfg.whisper_server == SERVER                                  # (worker.toml's: never rewritten)
    # under the one idle-switch lock: no new jobs while it restarted
    assert seen and all(s == (("paused", "applying settings"), W.HUB_CONFIG_OWNER) for s in seen)
    assert w.whisper_ok and w.switching == "" and w.state() == ("online", "")
    assert w.hub_config.report()["keys"] == {"whisper_flags": "ok"}


@pytest.mark.parametrize("decode_fail", [False, True])
def test_a_failed_test_puts_only_that_keys_value_back(tmp_path, hub, whisper, decode_fail):
    w = server_worker(tmp_path, hub, whisper, Popen(whisper, decode_fail=decode_fail))
    good = {"gate_dbfs": -50}
    w.hub_config.offer(offer(good), w)
    w.hub_config.step(w)
    bad = {"gate_dbfs": -45, "gaming_samples": 5, "whisper_flags": ["-t", "99"]}
    w.hub_config.offer(offer(bad), w)
    assert w.hub_config.step(w) is True
    # the flags back (whisper-server answering on them), the rev's other keys kept: each part on its own
    assert w.proc.argv == SERVER and (w.cfg.gate_dbfs, w.cfg.gaming_samples) == (-45.0, 5)
    assert w.proc.running() and w.whisper_ok
    r = w.hub_config.report()
    assert r["applied_rev"] == wc.rev(doc(good)) and r["rev"] == wc.rev(doc(bad))
    assert r["state"] == "rolled back"
    assert r["keys"] == {"gate_dbfs": "ok", "gaming_samples": "ok", "whisper_flags": "failed"}
    assert r["errors"]["whisper_flags"].startswith("self-test: whisper-server")
    kept = json.loads((Path(w.cfg.state_dir) / W.HUB_CONFIG_FILE).read_text())
    assert kept["last_good"] == {"rev": r["applied_rev"], "values": {"gate_dbfs": -45.0, "gaming_samples": 5}}
    assert kept["failed"]["key"] == "whisper_flags" and kept["failed"]["n"] == 1
    # the hub sends it again with every answer: not tried again yet; a new rev is
    w.hub_config.offer(offer(doc(bad)), w)
    assert w.hub_config.offered is None and w.hub_config.report()["state"] == "rolled back"
    w.hub_config.offer(offer({"gate_dbfs": -45, "gaming_samples": 5}), w)
    assert w.hub_config.report()["state"] == "applied"                    # (all of it in effect already)


def test_a_failing_rev_backs_off_then_is_bad_until_the_admin_changes_it(tmp_path, hub, whisper):
    """Review #2: tried again after 30 min, then 60 (retry_wait), then bad: never again for that rev; Health says so."""
    w = server_worker(tmp_path, hub, whisper, Popen())
    hc = w.hub_config
    bad = offer({"whisper_flags": ["-t", "99"]})
    rev = bad["config"]["rev"]
    hc.offer(bad, w)
    assert hc.step(w) is True and hc.failed[rev]["n"] == 1 and hc.state == "rolled back"
    hc.failed[rev]["at"] -= W.HUB_CONFIG_RETRY_S - 5                       # not yet
    hc.offer(bad, w)
    assert hc.offered is None
    hc.failed[rev]["at"] -= 10                                             # 30 min on: tried again
    hc.offer(bad, w)
    assert hc.offered is not None and hc.step(w) is True and hc.failed[rev]["n"] == 2
    hc.failed[rev]["at"] -= W.HUB_CONFIG_RETRY_S + 5                       # 30 min isn't enough now: 60
    hc.offer(bad, w)
    assert hc.offered is None
    hc.failed[rev]["at"] -= W.HUB_CONFIG_RETRY_S
    hc.offer(bad, w)
    assert hc.step(w) is True and hc.failed[rev]["n"] == W.HUB_CONFIG_BAD_TRIES == 3
    assert hc.state == "bad" and hc.report()["keys"] == {"whisper_flags": "failed"}
    hc.failed[rev]["at"] -= 10 ** 6                                        # never again
    hc.offer(bad, w)
    assert hc.offered is None and hc.report()["state"] == "bad" and w.proc.argv == SERVER
    v = wc.view(wc.desired(doc({"whisper_flags": ["-t", "99"]})), wc.clean_report(hc.report()))
    assert v["label"] == "✗ whisper_flags" and v["tone"] == "warn" and "not tried again" in v["title"]
    # over a restart too
    w2 = W.Worker(make_cfg(tmp_path, hub, whisper, whisper_server=list(SERVER)), run=no_smi, popen=Popen())
    w2.hub_config.offer(bad, w2)
    assert w2.hub_config.report()["state"] == "bad"
    # the admin changes it: a new rev, tried at once
    w.hub_config.offer(offer({"whisper_flags": ["-t", "8"]}), w)
    assert hc.step(w) is True and hc.state == "applied" and w.proc.argv[-2:] == ["-t", "8"]


def test_the_values_in_effect_hold_over_a_restart(tmp_path, hub, whisper):
    w = server_worker(tmp_path, hub, whisper, Popen())
    vals = {"gate_dbfs": -48, "keep_awake": False, "whisper_flags": ["-t", "8"], "managed_models": False}
    w.hub_config.offer(offer(vals), w)
    assert w.hub_config.step(w) is True
    rev = w.hub_config.applied_rev
    assert w.stt_models.enabled is False
    # the next start: worker.toml's values, then the kept ones before anything is built on them
    cfg = make_cfg(tmp_path, hub, whisper, whisper_server=list(SERVER), local_keys=["whisper_server"], gate_dbfs=-60.0)
    w2 = W.Worker(cfg, run=no_smi, popen=Popen())
    assert (cfg.gate_dbfs, cfg.keep_awake, w2.keep_awake.on, w2.stt_models.enabled) == (-48.0, False, False, False)
    assert w2.proc.argv[-2:] == ["-t", "8"] and w2.hub_config.local["whisper_flags"] == ["-t", "4", "-sns"]
    assert w2._state_body()["config"] == {"applied_rev": rev, "state": "applied", "rev": rev,
                                          "keys": {k: "ok" for k in vals}}
    # the same rev again from the hub: nothing to do; worker.toml's value comes back when the hub drops the key
    w2.hub_config.offer(offer(doc(vals)), w2)
    assert w2.hub_config.offered is None
    w2.hub_config.offer(offer({"keep_awake": False}), w2)
    w2.hub_config.step(w2)
    assert cfg.gate_dbfs == -60.0 and w2.proc.argv == SERVER and w2.stt_models.enabled is True


def test_a_failed_rev_isnt_tried_again_at_once_after_a_restart(tmp_path, hub, whisper):
    w = server_worker(tmp_path, hub, whisper, Popen())
    w.hub_config.offer(offer({"whisper_flags": ["-t", "99"]}), w)
    w.hub_config.step(w)
    assert w.hub_config.state == "rolled back"
    w2 = W.Worker(make_cfg(tmp_path, hub, whisper, whisper_server=list(SERVER)), run=no_smi, popen=Popen())
    w2.hub_config.offer(offer({"whisper_flags": ["-t", "99"]}), w2)
    assert w2.hub_config.offered is None


LLAMA = "llama/llama-server.exe"
GGUF = {"sha256": "c" * 64, "file": "made-up-llm-q4.gguf", "url": "https://example.org/x.gguf", "bytes": 1}
CATALOG_LLM = {"id": "made-up-catalog-llm", "files": {"model": GGUF}, "vram_mb": 4000, "reasoning_off": True,
               "sha256": GGUF["sha256"]}


@pytest.fixture
def llama():
    from tests.test_stt_worker_llm import FakeLlama
    s = FakeLlama()
    s.answer = {"ok": True}                                                # (what the worker's test answer asks for)
    yield s
    s.stop()


def llm_worker(tmp_path, hub, whisper, llama, popen=None, **kw):
    server = [LLAMA, "-m", "m.gguf", "--port", str(llama.port), "-c", "4096", "--reasoning", "on"]
    cfg = make_cfg(tmp_path, hub, whisper, llm_url=llama.url, llm_model="made-up-llm", llm_server=server,
                   llm_model_sha256="a" * 64, **kw)
    w = W.Worker(cfg, run=no_smi, popen=popen or Popen())
    w.llm_verified = True
    w.llm_proc.ensure(False)
    return w


def test_llama_servers_flags_restart_it_and_its_test_answer_is_the_check(tmp_path, hub, whisper, llama):
    w = llm_worker(tmp_path, hub, whisper, llama)
    w.hub_config.offer(offer({"llm_flags": ["-c", "8192", "--jinja"]}), w)
    assert w.hub_config.step(w) is True
    # worker.toml's program, its -m / --port and its --reasoning (the model's), then the hub's flags
    want = [LLAMA, "-m", "m.gguf", "--port", str(llama.port), "--reasoning", "on", "-c", "8192", "--jinja"]
    assert w.llm_proc.argv == want and w.hub_config.report()["keys"] == {"llm_flags": "ok"}
    assert llama.requests and llama.requests[-1]["body"]["response_format"]["type"] == "json_schema"
    # the LLM's own switch builds the same argv: it sees nothing to switch
    assert w._llm_wanted()[1] == want and w._llm_switch(w.clock(), None) is False


def test_one_argv_builder_the_runtimes_program_the_flags_and_the_models_args(tmp_path, hub, whisper, llama):
    """The merge design (#871 x #964 x #976): every start goes through Worker.server_argv: the runtime's active build
    (Runtimes.program, at each start), the flags (the hub's, else worker.toml's) and a catalog LLM's GGUF and
    --reasoning."""
    w = llm_worker(tmp_path, hub, whisper, llama)
    w.hub_config._put(w, "llm_flags", ["-c", "8192"])
    path = str(w.stt_models.path_of(GGUF))
    assert w.server_argv("llm", CATALOG_LLM) == [LLAMA, "-m", path, "--port", str(llama.port), "-c", "8192",
                                                  "--reasoning", "off"]
    assert w.server_argv("llm") == [LLAMA, "-m", "m.gguf", "--port", str(llama.port), "--reasoning", "on", "-c", "8192"]
    w.stt_models.llm_choice = lambda: CATALOG_LLM
    assert w._llm_wanted() == (CATALOG_LLM, w.server_argv("llm", CATALOG_LLM), GGUF["sha256"])
    w.llm_proc.program = lambda prog: "runtimes/llama/b9999/llama-server.exe" if prog == LLAMA else prog
    assert w.llm_proc.command()[0] == "runtimes/llama/b9999/llama-server.exe"   # (the runtime's, at the start)
    w.hub_config._put(w, "llm_flags", W._UNSET)                            # worker.toml's argv as written again
    assert w.server_argv("llm") == [str(a) for a in w.cfg.llm_server]


def test_a_rollback_restores_only_its_own_layer(tmp_path, hub, whisper, llama):
    """Flags that fail on a catalog LLM: the flags before, rebuilt with the model llama-server runs now (its GGUF and
    --reasoning: #964's layer), never worker.toml's model."""
    w = llm_worker(tmp_path, hub, whisper, llama, popen=Popen(bad="666"))
    w.llm_entry = CATALOG_LLM
    w.llm_proc.argv = w.server_argv("llm", CATALOG_LLM)
    on_model = list(w.llm_proc.argv)
    w.hub_config.offer(offer({"llm_flags": ["-c", "666"]}), w)
    assert w.hub_config.step(w) is True and w.hub_config.state == "rolled back"
    assert w.llm_proc.argv == on_model and str(w.stt_models.path_of(GGUF)) in w.llm_proc.argv
    assert w.llm_proc.running() and w.llm_entry is CATALOG_LLM


def test_another_switch_holds_the_lock_and_the_settings_wait(tmp_path, hub, whisper):
    """One idle-switch lock (#871): while a runtime's switch holds it the settings say what they wait for, and while
    they hold it no claim starts, and neither the self-update nor a runtime may switch."""
    w = server_worker(tmp_path, hub, whisper, Popen())
    w.hub_config.offer(offer({"whisper_flags": ["-t", "6"]}), w)
    with w.idle_switch("whisper"):
        assert w.hub_config.step(w) is False and w.hub_config.why == "whisper under way"
    assert w.hub_config.report()["why"] == "whisper under way" and w.proc.argv == SERVER
    v = wc.view(wc.desired(doc({"whisper_flags": ["-t", "6"]})), wc.clean_report(w.hub_config.report()))
    assert v["label"] == "pending" and "Waiting: whisper under way" in v["title"]
    w.connected, w.whisper_ok = True, True
    with w.idle_switch(W.HUB_CONFIG_OWNER):
        assert w.state() == ("paused", "applying settings") and w.update_busy()
        with pytest.raises(W.NotIdle, match=W.HUB_CONFIG_OWNER):
            with w.idle_switch("self-update", force=True):
                pass
        w.step()
        w.llm_step()
    assert not hub.calls("/claim")
    assert w.hub_config.step(w) is True and w.proc.argv[-2:] == ["-t", "6"]


def test_a_server_the_worker_doesnt_run_takes_no_flags(tmp_path, hub, whisper):
    w = W.Worker(make_cfg(tmp_path, hub, whisper), run=FakeSmi())          # whisper-server started by someone else
    w.hub_config.offer(offer({"whisper_flags": ["-t", "6"]}), w)
    assert w.hub_config.step(w) is True and w.cfg.whisper_server == [] and w.proc is None
    assert w.hub_config.report()["keys"] == {"whisper_flags": "unused"}


def test_auto_update_off_never_stops_the_settings(tmp_path, hub, whisper):
    """#968's guard: auto_update off (a code update) still takes the hub's settings, auto_update back on included."""
    w = W.Worker(make_cfg(tmp_path, hub, whisper), run=FakeSmi())
    w.hub_config.offer(offer({"auto_update": False}), w)
    assert w.cfg.auto_update is False
    w.hub_config.offer(offer({"auto_update": True, "gaming_samples": 5}), w)
    assert (w.cfg.auto_update, w.cfg.gaming_samples) == (True, 5)


def test_log_ship_and_level_from_the_hub(tmp_path, hub, whisper):
    w = W.Worker(make_cfg(tmp_path, hub, whisper, log_ship=False), run=FakeSmi())
    assert w.logship is None
    w.hub_config.offer(offer({"log_ship": True, "log_level": "debug"}), w)
    try:
        assert w.logship is not None and w.logship in W.log.handlers and W.log.level == logging.DEBUG
        w.hub_config.offer(offer({"log_ship": False}), w)
        assert w.logship not in W.log.handlers and W.log.level == logging.INFO     # (worker.toml's level again)
    finally:
        w.stop()
        if w.logship in W.log.handlers:
            W.log.removeHandler(w.logship)


def test_worker_toml_says_its_keys_and_a_log_level(tmp_path):
    p = tmp_path / "worker.json"
    p.write_text(json.dumps({"hub_url": "https://hub.example.org", "gate_dbfs": -60, "log_level": "Debug",
                             "whisper_server": "whisper-server -m m.bin -t 4"}))
    cfg = W.load_config(p, env={})
    assert cfg.local_keys == ["gate_dbfs", "hub_url", "log_level", "whisper_server"] and cfg.log_level == "debug"
    p.write_text(json.dumps({"log_level": "loud"}))
    with pytest.raises(W.ConfigError, match="log_level"):
        W.load_config(p, env={})


def test_an_older_hub_sends_none_and_nothing_changes(tmp_path, hub, whisper):
    w = W.Worker(make_cfg(tmp_path, hub, whisper, gate_dbfs=-60.0), run=FakeSmi())
    for ans in ({"ok": True, "pool_on": True}, {"ok": True, "config": "x"}, {"ok": True, "config": {"rev": "short"}},
                {"ok": True, "config": {"rev": "a" * 16, "values": []}}):
        w.hub_config.offer(ans, w)
    assert w.hub_config.offered is None and w.cfg.gate_dbfs == -60.0
    assert w.hub_config.report() == {"applied_rev": "", "state": "none"}


# --- llm_priority: this worker's own > the hub-wide default > worker.toml ----------------------------------------

def test_llm_priority_worker_toml_alone(tmp_path, hub, whisper):
    w = W.Worker(make_cfg(tmp_path, hub, whisper, llm_priority="keep"), run=FakeSmi())
    assert w.stt_models.llm_priority() == "keep"


def test_llm_priority_the_hub_wide_default_beats_worker_toml(tmp_path, hub, whisper):
    w = W.Worker(make_cfg(tmp_path, hub, whisper, llm_priority="keep"), run=FakeSmi())
    w.stt_models.offer({"stt_models": {"llm_priority": "yield"}})
    assert w.stt_models.hub_llm_priority == "yield" and w.stt_models.llm_priority() == "yield"


def test_llm_priority_this_workers_own_beats_the_hub_wide_default(tmp_path, hub, whisper):
    w = W.Worker(make_cfg(tmp_path, hub, whisper, llm_priority="yield"), run=FakeSmi())
    w.stt_models.offer({"stt_models": {"llm_priority": "yield"}})
    w.hub_config.offer(offer({"llm_priority": "keep"}), w)
    assert w.stt_models.llm_priority() == "yield"                         # (an "idle" key: not yet)
    assert w.hub_config.step(w) is True
    assert w.stt_models.llm_priority() == "keep" and w.cfg.llm_priority == "yield"   # (worker.toml's untouched)
    # the same word as worker.toml's still outranks the hub-wide default
    w.cfg.llm_priority, w.stt_models.hub_llm_priority = "keep", "yield"
    w.hub_config.offer(offer({"llm_priority": "keep", "gate_dbfs": -50}), w)
    w.hub_config.step(w)
    assert w.stt_models.llm_priority() == "keep"
    # and it holds over a restart (the values kept), before the hub's first answer
    w2 = W.Worker(make_cfg(tmp_path, hub, whisper, llm_priority="yield"), run=FakeSmi())
    w2.stt_models.offer({"stt_models": {"llm_priority": "yield"}})
    assert w2.stt_models.worker_llm_priority == "keep" and w2.stt_models.llm_priority() == "keep"


def test_llm_priority_cleared_on_the_worker_falls_back_to_the_hub_wide_default(tmp_path, hub, whisper):
    w = W.Worker(make_cfg(tmp_path, hub, whisper, llm_priority="keep"), run=FakeSmi())
    w.stt_models.offer({"stt_models": {"llm_priority": "yield"}})
    w.hub_config.offer(offer({"llm_priority": "keep"}), w)
    w.hub_config.step(w)
    assert w.stt_models.llm_priority() == "keep"
    w.hub_config.offer(offer({}), w)                                       # the admin clears this worker's
    w.hub_config.step(w)
    assert w.stt_models.worker_llm_priority == "" and w.stt_models.llm_priority() == "yield"
    w.stt_models.offer({"stt_models": {}})                                 # and the hub-wide default: worker.toml's
    assert w.stt_models.llm_priority() == "keep"


def test_llm_priority_a_rollback_restores_the_level_before(tmp_path, hub, whisper, monkeypatch):
    """An idle key that fails puts every idle key of its batch back: llm_priority's own slot too (the hub-wide default
    in effect again)."""
    w = W.Worker(make_cfg(tmp_path, hub, whisper, llm_priority="keep"), run=FakeSmi())
    w.stt_models.offer({"stt_models": {"llm_priority": "yield"}})
    monkeypatch.setattr(w.stt_models, "stop_all", lambda *a, **k: 1 / 0)  # (managed_models off fails)
    w.hub_config.offer(offer({"llm_priority": "keep", "managed_models": False}), w)
    assert w.hub_config.step(w) is True
    assert w.stt_models.worker_llm_priority == "" and w.stt_models.llm_priority() == "yield"
    assert w.stt_models.enabled is True and w.hub_config.state == "rolled back"
    assert w.hub_config.report()["errors"] == {"managed_models": "self-test: error: ZeroDivisionError"}


# --- review fixes -----------------------------------------------------------------------------------------------

def test_a_rev_reverted_while_it_waited_is_never_applied(tmp_path, hub, whisper):
    """A applied; B waits for the clip in hand; the admin goes back to A: B is dropped, and the hub tells the worker A
    again although A is what it applied (it said it waits for another rev)."""
    w = W.Worker(make_cfg(tmp_path, hub, whisper), run=FakeSmi())
    a, b = {"gate_dbfs": -50}, {"gate_dbfs": -40}
    w.hub_config.offer(offer(a), w)
    w.hub_config.step(w)
    w.job = {"lease": "a" * 16}
    w.hub_config.offer(offer(b), w)
    assert w.hub_config.step(w) is False
    rep = w.hub_config.report()
    assert rep["state"] == "pending" and rep["rev"] == wc.rev(doc(b)) and rep["applied_rev"] == wc.rev(doc(a))
    want = wc.desired(doc(a))
    assert wc.view(want, wc.clean_report(rep))["label"] == "pending"          # never "✓" while B waits
    w.hub_config.offer({"config": want}, w)
    w.job = None
    assert w.hub_config.step(w) is False and w.cfg.gate_dbfs == -50.0
    assert w.hub_config.report() == {"applied_rev": want["rev"], "state": "applied", "rev": want["rev"],
                                     "keys": {"gate_dbfs": "ok"}}
    # the hub's side: told again while it waits for another rev
    from tests.test_stt_pool import Clock, pool
    reg = registry(tmp_path)
    token = reg.rotate("gpu-1")
    wa = WorkerApi(reg, pool(Clock()), log=lambda s: None)
    reg.set_config("gpu-1", a)
    body = {"state": "online", "model": "m", "config": rep}
    assert post(wa, "/api/station/stt/state", body, token)[1]["config"] == reg.config_of("gpu-1")


def test_a_rev_that_comes_while_another_is_applied_is_the_one_applied(tmp_path, hub, whisper):
    """Review #4: B's flags under test when the admin goes back to A (worker.toml's): B never says applied (another rev
    came: _newer), and A is offered again (the flags in effect aren't A's) and applied next."""
    w = server_worker(tmp_path, hub, whisper, Popen())
    hc = w.hub_config
    a, b = offer({}), offer({"whisper_flags": ["-t", "6"]})
    real = w.check_whisper
    w.check_whisper = lambda: (hc.offer(a, w), real())[1]                  # A arrives during B's test
    hc.offer(b, w)
    assert hc.step(w) is True
    w.check_whisper = real
    r = hc.report()
    assert r["applied_rev"] != b["config"]["rev"] and r["rev"] == a["config"]["rev"] and r["state"] == "pending"
    assert hc.offered is not None and hc.offered[0] == a["config"]["rev"]
    assert hc.step(w) is True and w.proc.argv == SERVER
    assert hc.report() == {"applied_rev": a["config"]["rev"], "state": "applied", "rev": a["config"]["rev"]}


def test_flags_for_a_stopped_server_are_tested_too(tmp_path, hub, whisper):
    w = server_worker(tmp_path, hub, whisper, Popen())
    w.proc.stop()                                     # (stopped while gaming, or crash-looping)
    w.control.set(gaming=True)
    w.hub_config.offer(offer({"whisper_flags": ["-t", "99"]}), w)
    assert w.hub_config.step(w) is False and w.hub_config.why == "gaming" and w.proc.argv == SERVER
    w.control.set(gaming=False)
    assert w.hub_config.step(w) is True
    assert w.hub_config.report()["state"] == "rolled back" and w.proc.argv == SERVER and w.proc.running()


def test_a_stop_or_gaming_during_the_test_is_no_verdict(tmp_path, hub, whisper):
    w = server_worker(tmp_path, hub, whisper, Popen())
    real = w.check_whisper
    w.check_whisper = lambda: (w.control.set(gaming=True), False)[1]        # a game starts while it loads
    w.hub_config.offer(offer({"whisper_flags": ["-t", "6"]}), w)
    assert w.hub_config.step(w) is False
    assert w.proc.argv == SERVER and not w.proc.running() and w.switching == ""
    assert w.hub_config.offered is not None and w.hub_config.failed == {}
    assert w.hub_config.why == "gaming or paused during the test"
    w.control.set(gaming=False)
    w.check_whisper = lambda: (w.stop(), False)[1]                          # the worker stops (Ctrl-C, a swap)
    assert w.hub_config.step(w) is False and w.hub_config.why == "stopping"
    assert w.proc.argv == SERVER and w.hub_config.failed == {}
    kept = Path(w.cfg.state_dir) / W.HUB_CONFIG_FILE
    assert not kept.exists() or "failed" not in json.loads(kept.read_text())
    w.check_whisper = real


def test_a_failed_rev_after_a_restart_says_rolled_back_with_its_key(tmp_path, hub, whisper):
    w = server_worker(tmp_path, hub, whisper, Popen())
    bad = {"whisper_flags": ["-t", "99"], "gate_dbfs": "loud"}
    w.hub_config.offer(offer(bad), w)
    w.hub_config.step(w)
    r = w.hub_config.report()
    assert r["keys"] == {"whisper_flags": "failed", "gate_dbfs": "invalid"} and set(r["errors"]) == {"whisper_flags",
                                                                                                      "gate_dbfs"}
    w2 = W.Worker(make_cfg(tmp_path, hub, whisper, whisper_server=list(SERVER)), run=no_smi, popen=Popen())
    w2.hub_config.offer(offer(bad), w2)
    r2 = w2.hub_config.report()
    assert (r2["state"], r2["rev"], r2["keys"]) == ("rolled back", r["rev"], r["keys"])
    assert wc.view(wc.desired(doc(bad)), wc.clean_report(r2))["label"] == "✗ gate_dbfs"


def test_an_error_while_applying_a_now_key_puts_its_value_back(tmp_path, hub, whisper, monkeypatch):
    w = W.Worker(make_cfg(tmp_path, hub, whisper, gate_dbfs=-60.0, log_ship=False), run=FakeSmi())
    monkeypatch.setattr(W, "LogShip", lambda cfg: 1 / 0)                  # (the log shipper can't be made)
    w.hub_config.offer(offer({"gate_dbfs": -50, "log_ship": True, "gaming_samples": 3}), w)
    assert (w.cfg.gate_dbfs, w.cfg.log_ship) == (-60.0, False) and w.cfg.gaming_samples == 3   # (a now key before it)
    r = w.hub_config.report()
    assert r["state"] == "rolled back" and r["errors"] == {"log_ship": "self-test: error: ZeroDivisionError"}
    assert w.hub_config.step(w) is False                                   # (it waits: nothing offered)


def test_keep_awake_off_from_the_hub_holds(tmp_path, hub, whisper):
    w = W.Worker(make_cfg(tmp_path, hub, whisper), run=FakeSmi(), keep_awake=W.KeepAwake(True, windows=True,
                                                                                         kernel32=object()))
    w.keep_awake._want = True
    w.hub_config.offer(offer({"keep_awake": False}), w)
    w.keep_awake.want(True)                                                   # a heartbeat after it: nothing
    assert w.keep_awake.on is False and w.keep_awake._want is False


def test_whisper_timeout_reaches_the_catalogs_running_servers(tmp_path, hub, whisper):
    """Review #9: whisper_timeout_s reaches worker.toml's server and each catalog model's server running now (a new
    one starts with the config's)."""
    w = W.Worker(make_cfg(tmp_path, hub, whisper), run=FakeSmi())
    entry = {"id": "made-up-model", "kind": "whisper-ggml", "sha256": "d" * 64, "vram_mb": 900, "files": {}}
    s = W.ModelServer(entry, {}, 18301, None, 60.0)
    w.stt_models.servers["made-up-model"] = s
    w.hub_config.offer(offer({"whisper_timeout_s": 120}), w)
    assert (w.whisper.timeout_s, s.timeout_s, s.whisper.timeout_s, w.cfg.whisper_timeout_s) == (120.0,) * 4


# --- the hub ----------------------------------------------------------------------------------------------------

def registry(tmp_path):
    from sizeup.cloud.hubstore import MonitorDb
    reg = WorkerRegistry(MonitorDb(tmp_path / "hub.sqlite"), log=lambda s: None)
    reg.add("gpu-1", "GPU box")
    return reg


def post(wa, path, body, token):
    raw = json.dumps(body).encode()
    code, data, _ctype = wa.handle("POST", path, {"Authorization": f"Bearer {token}"}, lambda n: raw)
    return code, json.loads(data)


def test_an_admins_settings_are_checked_kept_and_audited_a_line_per_key(tmp_path):
    reg = registry(tmp_path)
    reg.gpu_total = lambda wid: 12282.0
    notes = []
    note = lambda k, o, n: notes.append((k, o, n))                       # noqa: E731
    out = reg.act({"action": "config", "id": "gpu-1", "set": {"gate_dbfs": -50, "whisper_flags": ["-t", "6"]}},
                  "casey", note)
    assert out["config"] == {"rev": wc.rev({"gate_dbfs": -50.0, "whisper_flags": ["-t", "6"]}),
                             "values": {"gate_dbfs": -50.0, "whisper_flags": ["-t", "6"]}}
    assert out["warnings"] == []
    assert reg.config_of("gpu-1") == out["config"] and reg.config_of("gpu-2") == {"rev": wc.rev({}), "values": {}}
    out = reg.act({"action": "config", "id": "gpu-1", "set": {"gate_dbfs": None, "keep_awake": False}}, "casey", note)
    assert [x.split(":")[0] for x in out["warnings"]] == ["keep_awake off"]       # (kept; the admin is told)
    assert reg.config_of("gpu-1")["values"] == {"keep_awake": False, "whisper_flags": ["-t", "6"]}
    assert notes == [("stt workers/gpu-1/config/gate_dbfs", "worker.toml's", "-50.0"),
                     ("stt workers/gpu-1/config/whisper_flags", "worker.toml's", "-t 6"),
                     ("stt workers/gpu-1/config/gate_dbfs", "-50.0", "worker.toml's"),
                     ("stt workers/gpu-1/config/keep_awake", "worker.toml's", "false")]
    for bad, why in (({"gate_dbfs": 3}, "gate_dbfs: a number"), ({"hub_url": "https://x.example.org"}, "worker.toml keeps"),
                     ({"vram_budget_mb": 16000}, "GPU's 12282 MB"), ({"whisper_flags": ["--host", "0.0.0.0"]}, "^whisper_flags: --host the worker's own"),
                     ({}, "set:"), ({"keep_awake": True, "gaming_samples": 0}, "gaming_samples"),
                     ({"whisper_flags": ["-vm", "x.bin"]}, "the worker's own"), ({"llm_flags": ["-rea", "on"]}, "own"),
                     ({"vram_reserve_mb": 12282}, "all of the GPU's"),
                     ({"vram_budget_mb": 500, "primary_vram_mb": 1000}, "under primary_vram_mb")):
        with pytest.raises(WorkerError, match=why):
            reg.act({"action": "config", "id": "gpu-1", "set": bad}, "casey", note)
    assert reg.config_of("gpu-1")["values"] == {"keep_awake": False, "whisper_flags": ["-t", "6"]}   # nothing changed
    with pytest.raises(WorkerError, match="no worker"):
        reg.act({"action": "config", "id": "gpu-9", "set": {"keep_awake": True}}, "casey", note)
    assert len(notes) == 4
    reg.act({"action": "config", "id": "gpu-1", "set": {"keep_awake": None, "whisper_flags": None}}, "casey", note)
    assert json.loads(reg.mdb.get(wc.META)) == {} and reg.panel()["workers"][0]["config"]["values"] == {}
    assert set(reg.panel()["config_keys"]) == set(wc.KEYS)


def test_the_answer_carries_the_settings_only_to_a_worker_that_says_it_hasnt_them(tmp_path):
    from tests.test_stt_pool import Clock, pool
    reg = registry(tmp_path)
    token = reg.rotate("gpu-1")
    wa = WorkerApi(reg, pool(Clock()), log=lambda s: None)
    reg.set_config("gpu-1", {"gate_dbfs": -50})
    want = reg.config_of("gpu-1")
    old = {"state": "online", "model": "m"}                              # a worker from before: never told
    for path in ("hello", "state"):
        assert "config" not in post(wa, f"/api/station/stt/{path}", old, token)[1]
    mine = {"applied_rev": "", "state": "none"}
    for path in ("hello", "state"):
        assert post(wa, f"/api/station/stt/{path}", {**old, "config": mine}, token)[1]["config"] == want
    applied = {"applied_rev": want["rev"], "state": "applied", "rev": want["rev"], "keys": {"gate_dbfs": "ok"}}
    assert "config" not in post(wa, "/api/station/stt/state", {**old, "config": applied}, token)[1]
    assert wa.config_view("gpu-1")["config_view"]["label"] == f"{want['rev'][:7]} ✓"
    # a claim never carries them
    assert "config" not in post(wa, "/api/station/stt/claim", {**old, "config": mine, "wait": 0}, token)[1]


def test_a_standby_hub_answers_no_worker_and_keeps_no_setting(tmp_path):
    from sizeup.fence import FencedWrite
    from tests.test_stt_pool import Clock, pool
    reg = registry(tmp_path)
    token = reg.rotate("gpu-1")
    wa = WorkerApi(reg, pool(Clock()), may_write=lambda: False, log=lambda s: None)
    with pytest.raises(FencedWrite):
        post(wa, "/api/station/stt/state", {"state": "online", "model": "m",
                                            "config": {"applied_rev": "", "state": "none"}}, token)
    assert wa.config_seen == {}
    reg.mdb.may_write = lambda: False
    with pytest.raises(FencedWrite):
        reg.set_config("gpu-1", {"gate_dbfs": -50})
    reg.mdb.may_write = lambda: True
    assert reg.config_of("gpu-1")["values"] == {}


R = "35bd305b272cee4a"
OLD = "44136fa355b3678a"


@pytest.mark.parametrize("rep, label, tone", [
    (None, None, None),
    ({"applied_rev": R, "state": "applied", "rev": R, "keys": {"gate_dbfs": "ok"}}, f"{R[:7]} ✓", "ok"),
    ({"applied_rev": OLD, "state": "pending", "rev": R, "why": "a clip"}, "pending", "dim"),
    ({"applied_rev": OLD, "state": "applied", "rev": OLD}, "pending", "dim"),
    ({"applied_rev": R, "state": "applied", "rev": R, "keys": {"gate_dbfs": "ok", "whisper_flags": "invalid"},
      "errors": {"whisper_flags": "whisper_flags: -dl not allowed"}}, "✗ whisper_flags", "warn"),
    ({"applied_rev": R, "state": "applied", "rev": R, "keys": {"from_a_newer_hub": "unknown"}}, "✗ from_a_newer_hub",
     "warn"),
    ({"applied_rev": OLD, "state": "rolled back", "rev": R, "keys": {"whisper_flags": "failed"},
      "errors": {"whisper_flags": "self-test: whisper-server exited (1)"}}, "✗ whisper_flags", "warn"),
    ({"applied_rev": OLD, "state": "bad", "rev": R, "keys": {"whisper_flags": "failed"},
      "errors": {"whisper_flags": "self-test: whisper-server exited (1)"}}, "✗ whisper_flags", "warn"),
    # the rev it failed was another one: what the hub wants now (the last good) is applied
    ({"applied_rev": R, "state": "rolled back", "rev": OLD, "keys": {"whisper_flags": "failed"}}, f"{R[:7]} ✓", "ok"),
])
def test_healths_config_label(rep, label, tone):
    want = {"rev": R, "values": {"gate_dbfs": -50.0, "whisper_flags": ["-t", "6"]}}
    v = wc.view(want, wc.clean_report(rep))
    if label is None:
        assert v == {}
        return
    assert (v["label"], v["tone"]) == (label, tone)
    assert v["title"].startswith(f"Hub {R[:7]} · applied ") and "gate_dbfs = -50.0" in v["title"]
    if rep.get("errors") and rep.get("rev") == R:
        assert next(iter(rep["errors"].values())) in v["title"]


def test_health_reads_the_workers_settings_end_to_end(tmp_path):
    """The real worker client and a real hub: an admin's settings reach the worker in its next answer, the "now" ones
    are applied there and then, the next answer carries none, and Health and Settings show the rev ✓."""
    from tests import contracts as c
    lv = c.Live(tmp_path)
    try:
        reg = lv.hub.app.hub.workers
        cfg = W.Config(hub_url=lv.url, token=lv.worker, whisper_url="http://127.0.0.1:9", state_dir=str(tmp_path / "w"),
                       log_file="-")
        w = W.Worker(cfg, run=FakeSmi())
        w.hello()
        reg.act({"action": "config", "id": c.WORKER, "set": {"gaming_mem_mb": 3000, "gate_dbfs": -50}}, "casey",
                lambda *a: None)
        want = reg.config_of(c.WORKER)
        w.heartbeat()                                     # told; gate_dbfs is an "idle" key: the config thread's
        assert cfg.gaming_mem_mb == 3000.0 and cfg.gate_dbfs != -50.0 and w.hub_config.state == "pending"   # (now first)
        w.heartbeat()
        (h,) = [x for x in lv.hub.app.pool_health()["workers"] if x["id"] == c.WORKER]
        assert h["config_view"]["label"] == "pending"
        assert w.hub_config.step(w) is True and cfg.gate_dbfs == -50.0
        w.heartbeat()
        assert json.loads(lv.worker_seen[-1][3]).get("config") is None
        (h,) = [x for x in lv.hub.app.pool_health()["workers"] if x["id"] == c.WORKER]
        assert h["config_view"]["label"] == f"{want['rev'][:7]} ✓"
        assert lv.hub.app._worker_live(c.WORKER)["config_view"]["label"] == f"{want['rev'][:7]} ✓"
        panel = reg.panel(lv.hub.app._worker_live)["workers"][0]
        assert panel["config"] == want and panel["config_view"]["applied_rev"] == want["rev"]
        # a station's whisper is never told
        reg.set_pool(stations={c.STATION: True})
        code, ans = lv.call("POST", "/api/station/stt/state", {"state": "paused", "model": "m", "config": {
            "applied_rev": "", "state": "none"}}, token="sz1")
        assert code == 200 and "config" not in ans
    finally:
        lv.close()


def test_health_shows_a_config_column_for_gpu_workers():
    js = (Path(__file__).resolve().parents[1] / "sizeup" / "web" / "static" / "health.js").read_text()
    assert '"Version", "Runtimes", "Config", "Load"' in js and "w.config_view" in js and 'w.kind === "station" ? "" : conf(w)' in js
