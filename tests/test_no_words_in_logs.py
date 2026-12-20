"""No transcript, page text or call detail in a log line. The hub's stdout goes to CloudWatch (/ecs/sizeup-hub) and the
station's journal to /sizeup/station; the words stay in the hub's database, behind sign-in (sizeup/logscrub.py said()).

A marker word is put in every text, and each path that handles words is run with it: the station's whisper
(_transcribed_one on the station and the hub), Amazon Transcribe, the GPU worker pool (a transmission, a page, a shed
clip caught up), a re-run, every _retext, a page with our tones (the INCIDENT line), the CAD's alarms, status hints,
possible incoming and the dispatch voice with transmit off. Everything written while it runs is read through the shared
log sentinel (tests/log_sentinel.py: stdout and stderr at the file-descriptor level, so every thread's log(), print
and traceback, the logging module, a thread's uncaught exception) and the log hooks handed to the CAD. The marker
must be in none of it.

A guard for any new log line: a path that logs its words fails here. Invented words and places only."""

import logging
import time

import numpy as np
import pytest

from sizeup.cad import dispatcher
from sizeup.cad.service import Cad, Settings
from sizeup.radio.fm import RATE, Channel, Segment
from sizeup.stt import CATCHUP, LIVE, URGENT
from tests.fake_transcribe import FakeTranscribe
from tests.log_sentinel import Captured, assert_no_sensitive
from tests.test_app import tone, voice, wait
from tests.test_channels import aws_cfg, fake_aws  # noqa: F401 (the fixture: test credentials, 127.0.0.1 only)
from tests.test_cloud import HubRun, fm_segment, hub_cfg, station, station_cfg
from tests.test_incident_sources import traffic as feed_traffic
from tests.test_alarms import tx as radio_tx
from tests.test_radios import Clock, uid
from tests.test_stt_pool import FakeWorker, auto, pending_event, row, send

MARK = "Quillfeather"            # an invented word, nowhere in sizeup: in a log line it is a leak
PAGE = ("Port Chester Fire Department, respond to a reported structure fire. 12 Quillfeather Road, cross of Pearl "
        "Street, Port Chester. Time out 1432.")


class Logs:
    """Everything logged while a test runs: the shared log sentinel's capture (tests/log_sentinel.py) and the log hooks
    a test hands out (hook)."""

    def __init__(self, captured: Captured):
        self.captured = captured
        self.hooked: list[str] = []
        self.forbidden = [MARK]

    def hook(self, msg) -> None:
        self.hooked.append(str(msg))

    def forbid(self, *words: str) -> None:
        """More words that must never be logged (a status hint's phrase: the transmission's words, not the marker)."""
        self.forbidden += [w for w in words if w]

    def lines(self) -> list[str]:
        return [*self.captured.lines(), *self.hooked]

    def text(self) -> str:
        return "\n".join(self.lines())

    def leaks(self) -> list[str]:
        words = [w.casefold() for w in self.forbidden]
        return [line for line in self.lines() if any(w in line.casefold() for w in words)]

    def check(self) -> None:
        assert_no_sensitive(self.lines(), self.forbidden)


@pytest.fixture
def logs(log_sentinel):
    g = Logs(log_sentinel)
    yield g
    g.check()                       # and what came after the test's own check (threads finishing, a close)


def test_the_guard_sees_a_leak_in_the_output_the_logging_module_and_the_hooks():
    class Fd:                                       # (its own capture: the fixture's would fail this test at teardown)
        text = ""

        @staticmethod
        def readouterr():
            out, Fd.text = Fd.text, ""
            return out, ""

    class Caplog:
        records: list = []

        @staticmethod
        def clear():
            Caplog.records = []
    g = Logs(Captured(Fd, Caplog))
    assert g.leaks() == []
    Fd.text = "12:00:00 FG1: transmission FG1-1 (done, 4 words)\n"
    assert g.leaks() == []
    Fd.text = f"12:00:01 FG1: Engine 64 {MARK.lower()} on location\n"
    assert len(g.leaks()) == 1                      # (any case)
    g.hook(f"alarms: {MARK}")
    Caplog.records = [logging.makeLogRecord({"msg": f"x: {MARK}", "levelname": "WARNING", "name": "x"})]
    assert len(g.leaks()) == 3
    g.forbid("transmission")
    assert len(g.leaks()) == 4
    with pytest.raises(AssertionError, match="reached a log line"):
        g.check()


def test_a_thread_writing_through_log_is_captured(logs):
    import threading

    from sizeup.app import log
    t = threading.Thread(target=log, args=("transmission FG1-9 (done, 2 words)",))
    t.start()
    t.join()
    assert "transmission FG1-9 (done, 2 words)" in logs.text()
    logs.check()


def test_the_stations_whisper_a_rerun_every_retext_and_a_page_with_our_tones(tmp_path, logs):
    hub = HubRun(hub_cfg(tmp_path))
    st = None
    first, second = f"Engine 64 {MARK} on location", f"Engine 64 {MARK} second try"
    try:
        st = station(station_cfg(tmp_path, hub.url), {3: first, 6: PAGE})
        st._hub_aws = {"ok": False}                              # (no AWS: FG1 runs the station's whisper)
        tid = fm_segment(st)
        assert wait(lambda: row(hub, tid).get("text") == first, 20), row(hub, tid)
        # a re-run that changes the words: the station's whisper again, its retext on both
        st.stt.client.texts[3] = second
        assert hub.app.retranscribe([tid]) == 1
        assert wait(lambda: row(hub, tid).get("text") == second, 20), row(hub, tid)
        # every way new words reach _retext (pool worker, AWS, a re-run, the station's), with and without a change
        for i, why in enumerate(("gpu worker", "aws", "re-run", "station re-run", "catch-up")):
            hub.app._retext(tid, f"{MARK} words {i}", "done", 0.9, "m.bin", why=why)
            st._retext(tid, f"{MARK} words {i}", "done", 0.9, "m.bin", why=why)
        # a page with our tones: the station's whisper, the incident on both (the INCIDENT line)
        audio = np.concatenate([tone(349.1, 1.0), tone(311.1, 3.0), np.zeros(int(0.2 * RATE)), voice(6.0)]).astype(np.float32)
        now = time.time()
        st._segment(Channel(470.2, "South 2"), Segment(now, now + len(audio) / RATE, audio, 25.0))
        queued = lambda cad: [i for i in cad.state()["incidents"] if i["status"] == "queued"]  # noqa: E731
        assert wait(lambda: queued(st.cad) and queued(hub.app.cad), 20)
        assert wait(lambda: any(p.raw == PAGE for p in hub.app.pages), 10)
        logs.forbid("structure fire")                            # the nature: never in the INCIDENT line either
        seen = logs.text()
        assert f"transmission {tid}" in seen and "INCIDENT" in seen and "text changed" in seen   # (the paths ran)
    finally:
        if st is not None:
            st.link.stop()
        hub.close()
    logs.check()


def test_amazon_transcribe_and_the_gpu_pool_a_transmission_and_a_page(tmp_path, logs):
    from tests.test_transcribe_watchdog import _page_event
    aws_text = f"Engine 63 {MARK} per AWS"
    fake = FakeTranscribe(phrases={500: aws_text})
    hub = HubRun(hub_cfg(tmp_path, **aws_cfg(fake)))
    w = None
    try:
        send(hub, pending_event("FG1-1"))                         # no worker: Amazon Transcribe
        assert wait(lambda: row(hub, "FG1-1").get("text") == aws_text + ".", 20), row(hub, "FG1-1")
        token = hub.app.hub.workers.add("gpu-1")
        w = FakeWorker(hub.url, token, text=f"Port Chester engine 99 respond to {MARK} Road").start()
        auto(hub, "FG1", "South 2")                               # (a GPU worker first: Auto, #896)
        assert wait(lambda: hub.app.sttpool.ready_forced(URGENT)[0], 5)
        send(hub, pending_event("FG1-2", seq=2))                  # the pool: a transmission
        assert wait(lambda: row(hub, "FG1-2").get("text") == w.text, 30), row(hub, "FG1-2")
        send(hub, _page_event("South_2-900", seq=3))              # the pool: a page
        page = lambda: next((p for p in hub.app.pages if p.id == "South_2-900"), None)   # noqa: E731
        assert wait(lambda: page() is not None and page().status == "done" and MARK in page().raw, 20)
        assert wait(lambda: len(w.answers) == 2, 5)
        assert "FG1-2" in logs.text()
    finally:
        if w is not None:
            w.close()
        hub.close()
        fake.close()
    logs.check()


def test_a_shed_clip_caught_up_on_the_gpu_pool(tmp_path, logs):
    from tests.test_stt_catchup import PD, pd_alert, pd_event
    hub = HubRun(hub_cfg(tmp_path))
    token = hub.app.hub.workers.add("gpu-1")
    w = FakeWorker(hub.url, token, text=f"car 12 {MARK} on the scene").start()
    try:
        app, now, tid = hub.app, time.time(), "9211-1794-call_9"
        pd_alert(app)
        send(hub, pd_event(tid, now))
        assert wait(lambda: [r["id"] for r in app.cad.comms.shed_clips(now - 3600)[0]] == [tid], 10)
        assert wait(lambda: app.sttpool.ready(CATCHUP)[0], 5)
        assert app._catchup_route(PD) == "pool"
        app.catchup.pause = lambda: ""
        assert app.catchup.tick() == 1
        res = lambda: app.cad.store.one("SELECT text, rerun_result FROM radio_traffic WHERE id = ?", (tid,)) or {}  # noqa: E731
        assert wait(lambda: res().get("rerun_result"), 10), res()
        assert res()["text"] == w.text
    finally:
        w.close()
        hub.close()
    logs.check()


def test_the_cads_alarms_status_hints_possible_incoming_and_transmit_off(tmp_path, logs, monkeypatch):
    monkeypatch.setattr(dispatcher, "tts", lambda text, voice="", rate_wpm=0: np.full(8000, 0.1, np.float32))
    clock = Clock(time.time())
    c = Cad(Settings(db=str(tmp_path / "cad.sqlite")), log=logs.hook, clock=clock)
    c.s.tones = ()
    # the dispatch voice with transmit off: an address and a nature
    inc = c.create({"type": "STRU", "address": f"12 {MARK} Road", "operator": "Lt. Ruiz"})
    r = c.dispatch(inc["id"], {"unit_ids": [uid(c, "E64"), uid(c, "E62")], "operator": "Lt. Ruiz"})
    assert c.voice.wait(60) and MARK.lower() in c.transmitter.sent[-1][1].lower(), r
    clock.t += 30
    now = clock.t
    # an alarm: a mayday on FG1
    a = c.alarms.on_traffic(radio_tx(text=f"Engine 64 mayday mayday {MARK}", rig="E64", radio_id="6401", at=now - 5))
    assert a and a["level"] == "alarm"
    # a status hint: a unit on the call on location
    c.record_traffic({"id": "FG1-7", "start": now - 2, "end": now - 1, "source": "FG1", "talkgroup": None, "unit": "",
                      "rig": "", "radio_id": "", "text": f"Engine 64 on location, {MARK} showing", "status": "done"})
    [h] = c.state()["status_hints"]
    assert h["unit"] == "E64"
    logs.forbid(h["said"])                                       # its phrase: the words, not the marker
    # possible incoming: dispatch opening a call to us on the feed's talkgroup
    n = feed_traffic(c, "a-t0", f"Port Chester, incoming additional alarm, {MARK}", now)
    assert n and n["status"] == "open"
    seen = logs.text()
    assert "TRANSMIT OFF" in seen and "alarms:" in seen and "radio suggests" in seen and "possible incoming" in seen
    logs.check()


def test_a_late_aws_answer_kept_as_the_alternative(tmp_path, logs):
    """AWS's answer after the fallback already gave the clip its text: kept as the alternative, its words never logged."""
    import time
    from sizeup.app import App, AwsJob
    from sizeup.incidents import Traffic
    from tests.test_app import cfg
    app = App(cfg(tmp_path))
    t = Traffic("fg1-late", "FG1", time.time() - 5, time.time() - 2, "Engine 60 on location", status="done")
    app.store.on_traffic(t)
    app._aws_late(AwsJob("traffic", "fg1-late", "FG1"), f"{MARK} on location", 0.8)
    assert "a late answer, kept as the alternative" in logs.text()
    logs.check()


def test_the_models_context_routing_and_discard_paths(tmp_path, logs):
    """A channel's model and context (its call signs, a dispatch console's name: sizeup/sttmodels.py), the route, and a
    GPU worker's text discarded (its context read back, a repetition loop): none of the words, the context or the call
    signs in a log line, and a failure building the context says its type only."""
    from sizeup import sttmodels
    from tests.test_channels import AWS_TEXT
    from tests.test_cloud import call
    from tests.test_stt_engine_select import _set
    qwen = "qwen3-asr-1.7b-q8_0"
    fake = FakeTranscribe(phrases={500: AWS_TEXT})
    hub = HubRun(hub_cfg(tmp_path, **aws_cfg(fake)))
    calls = [f"{MARK} Base", f"{MARK} Two", f"{MARK} Three"]

    class ModelWorker(FakeWorker):
        def post(self, path, body):
            if path.endswith(("/claim", "/hello", "/state")):
                body = dict(body, models=["large-v3-turbo-q5_0", qwen] if path.endswith("/claim")
                            else body.get("models"), caps=["challenger"])
            return call(self.url + path, "POST", body, token=self.token)

    w = None
    try:
        _set(hub, "FG1", "auto")
        hub.app.stt_choices.set("FG1", {"callsigns": calls, "model": qwen})
        hub.app._pool_class = lambda item, key: LIVE      # (an urgent clip's words are never discarded: a live one's)
        token = hub.app.hub.workers.add("gpu-1")
        # the model reads its context back (three of the call signs): discarded, AWS writes the text
        w = ModelWorker(hub.url, token, text=", ".join(calls) + ".").start()
        w.extra = {"context": "list"}
        assert wait(lambda: hub.app.sttpool.ready_forced(URGENT)[0], 5)
        send(hub, pending_event("FG1-31"))
        assert wait(lambda: row(hub, "FG1-31").get("text") == AWS_TEXT + ".", 30), row(hub, "FG1-31")
        assert wait(lambda: any(r["role"] == "discarded" for r in hub.app.stt_runs.of("FG1-31")), 5)
        # a repetition loop with the marker in it: discarded too
        w.text = " ".join([f"Engine {MARK}"] * 8)
        send(hub, pending_event("FG1-32", seq=2))
        assert wait(lambda: row(hub, "FG1-32").get("text") == AWS_TEXT + ".", 30), row(hub, "FG1-32")
        # the context can't be built (its error carries words): the type only, the clip goes on without it
        real = hub.app.stt_choices.callsigns
        hub.app.stt_choices.callsigns = lambda key: (_ for _ in ()).throw(ValueError(f"{MARK} Base"))
        w.text, w.extra = f"Engine 61 {MARK} on location", {}
        send(hub, pending_event("FG1-33", seq=3))
        assert wait(lambda: row(hub, "FG1-33").get("text") == w.text, 30), row(hub, "FG1-33")
        hub.app.stt_choices.callsigns = real
        seen = logs.text()
        assert "its context read back" in seen and "a repetition loop" in seen and "ValueError" in seen
        assert sttmodels.context_echo(", ".join(calls), calls)
    finally:
        if w is not None:
            w.close()
        hub.close()
        fake.close()
    logs.check()


def test_the_challenger_path(tmp_path, logs, monkeypatch):
    """A challenger's run (#869): the champion's and the challenger's words, the context, its scoring and a failure on
    its thread: none of it in a log line (the error's type only)."""
    from sizeup import sttpool
    from tests.test_channels import AWS_TEXT
    from tests.test_cloud import call
    from tests.test_stt_engine_select import _set
    q8, qwen = "large-v3-turbo-q8_0", "qwen3-asr-1.7b-q8_0"
    monkeypatch.setattr(sttpool, "CHALL_QUIET_S", 0.0)

    class ModelWorker(FakeWorker):
        def post(self, path, body):
            if path.endswith(("/claim", "/hello", "/state")):
                body = dict(body, models=["large-v3-turbo-q5_0", qwen, q8] if path.endswith("/claim")
                            else body.get("models"), caps=["challenger"])
                if path.endswith("/claim"):
                    body["try_loaded"] = [q8]                       # (its try server for the challenger)
            elif path.endswith("/complete") and self.jobs:
                job = self.jobs[-1]
                body = dict(body, model=job.get("model") or "large-v3-turbo-q5_0")
                if job.get("challenger"):
                    body["text"] = f"Ladder 31 {MARK} challenger words"
            return call(self.url + path, "POST", body, token=self.token)

    fake = FakeTranscribe(phrases={500: AWS_TEXT})
    hub = HubRun(hub_cfg(tmp_path, **aws_cfg(fake)))
    w = None
    try:
        app = hub.app
        _set(hub, "FG1", "auto")
        app._pool_class = lambda item, key: LIVE
        app.stt_choices.set("FG1", {"model": qwen, "challenger": q8, "pct": 100, "callsigns": [f"{MARK} Base"]})
        token = app.hub.workers.add("gpu-1")
        w = ModelWorker(hub.url, token, text=f"Engine 61 {MARK} on location").start()
        assert wait(lambda: app.sttpool.ready_forced(URGENT)[0], 5)
        send(hub, pending_event("FG1-41"))
        assert wait(lambda: any(r["role"] == "challenger" for r in app.stt_runs.of("FG1-41")), 30)
        import threading
        ran = threading.Event()
        app._chall_exec(lambda: (_ for _ in ()).throw(ValueError(f"{MARK} in an error")))
        app._chall_exec(ran.set)                  # (the challenger thread runs them in turn)
        assert ran.wait(10)
        assert wait(lambda: "stt challenger: ValueError" in logs.text(), 10)
    finally:
        if w is not None:
            w.close()
        hub.close()
        fake.close()
    logs.check()


def test_the_shadow_path_against_aws(tmp_path, logs, monkeypatch):
    """An AWS channel's GPU candidate in shadow (#878): AWS's words and the candidate's never in a log line."""
    from sizeup import sttpool, sttscore
    from tests.test_cloud import call
    monkeypatch.setattr(sttpool, "CHALL_QUIET_S", 0.0)
    monkeypatch.setattr(sttscore, "SHADOW_PCT", 100.0)
    qwen = "qwen3-asr-1.7b-q8_0"

    class ModelWorker(FakeWorker):
        def post(self, path, body):
            if path.endswith(("/claim", "/hello", "/state")):
                body = dict(body, models=["large-v3-turbo-q5_0", qwen] if path.endswith("/claim")
                            else body.get("models"), caps=["challenger"])
                if path.endswith("/claim"):
                    body["try_loaded"] = [qwen]                     # (its try server for the candidate)
            elif path.endswith("/complete") and self.jobs:
                body = dict(body, model=self.jobs[-1].get("model") or "large-v3-turbo-q5_0")
            return call(self.url + path, "POST", body, token=self.token)

    aws_text = f"Engine 63 {MARK} per AWS"
    fake = FakeTranscribe(phrases={500: aws_text})
    hub = HubRun(hub_cfg(tmp_path, **aws_cfg(fake)))
    w = None
    try:
        app = hub.app
        app._pool_class = lambda item, key: LIVE
        app.stt_choices.set("FG1", {"model": qwen, "callsigns": [f"{MARK} Base"]})
        w = ModelWorker(hub.url, app.hub.workers.add("gpu-1"), text=f"Engine 63 {MARK} shadow words").start()
        send(hub, pending_event("FG1-61"))
        assert wait(lambda: any(r["role"] == "shadow" for r in app.stt_runs.of("FG1-61")), 30)
    finally:
        if w is not None:
            w.close()
        hub.close()
        fake.close()
    logs.check()


# -- failure-only paths: the exception's own text carries the marker (STT vocabulary, term push, the ntfy feed) ---------

def test_a_failing_transcribe_vocabulary_logs_the_name_state_and_error_class_only(logs):
    from sizeup import aws
    from sizeup.transcribe import Vocabulary

    def refuse(*a, **k):
        raise aws.AwsError(f"BadRequestException: invalid phrase {MARK} Road", "BadRequestException", 400)

    kv = {}
    v = Vocabulary("us-east-1", kv.get, kv.__setitem__, call=refuse, log=logs.hook)
    st = v.push(["Engine 60"])
    assert st["state"] == "error"
    assert any("sizeup-pcfd" in x and "AwsError" in x and "400" in x for x in logs.hooked)

    def failed(action, *a, **k):                         # AWS accepts it, then FAILs it with a reason quoting a phrase
        return {"VocabularyState": "FAILED", "FailureReason": f"phrase {MARK} Road is not valid"}
    v2 = Vocabulary("us-east-1", kv.get, kv.__setitem__, call=failed, log=logs.hook, poll_s=0.01)
    v2.push(["Engine 60"])
    assert wait(lambda: any("FAILED" in x for x in logs.hooked))
    time.sleep(0.1)


def test_a_term_push_that_the_station_refuses_logs_the_error_class_only(logs):
    from sizeup.stt_terms import StationPush

    def send(payload):
        raise RuntimeError(f"not allowed: {MARK} Road")

    p = StationPush(lambda: {"v": "1"}, send, log=logs.hook)
    p.check({"v": "0"})
    assert wait(lambda: logs.hooked)
    assert any("RuntimeError" in x for x in logs.hooked)


def test_a_bad_ntfy_message_and_a_failing_stream_log_the_error_class_only(logs, monkeypatch):
    import sizeup.prealert as pa
    n = {"get": 0}

    class Resp:
        fp = None

        def __init__(self, lines):
            self.lines = list(lines)

        def readline(self):
            if self.lines:
                return self.lines.pop(0)
            raise OSError(111, f"connection to {MARK}.example refused")

        def close(self):
            pass

    def get(url, timeout):
        n["get"] += 1
        return Resp([b'{"event":"message","id":"m1","message":"x"}\n'] if n["get"] == 1 else [])

    def on_message(msg):
        raise ValueError(f"cannot read {MARK} Road")

    monkeypatch.setattr(pa, "_get", get)
    monkeypatch.setattr(pa.NtfyStream, "BACKOFF_START", 0.01)
    monkeypatch.setattr(pa.NtfyStream, "BACKOFF_MAX", 0.01)
    s = pa.NtfyStream("https://ntfy.example", "pcfd-test", on_message, logs.hook, label="ring").start()
    try:
        assert wait(lambda: any("message m1" in x for x in logs.hooked) and any("errno 111" in x for x in logs.hooked))
    finally:
        s.stop()
    assert any("ValueError" in x for x in logs.hooked)


def test_no_in_scope_stt_or_prealert_log_call_carries_an_exceptions_text():
    from pathlib import Path

    from tests.log_sentinel import exception_text_in_logs
    root = Path(__file__).resolve().parent.parent / "sizeup"
    files = sorted({*root.glob("stt*.py"), root / "transcribe.py", root / "prealert.py", root / "logerr.py"})
    assert len(files) >= 8
    assert exception_text_in_logs(files) == []


def test_errkind_gives_the_type_and_a_status_or_errno_never_the_text():
    from urllib.error import HTTPError

    from sizeup.logerr import kind
    assert kind(ValueError(f"{MARK} Road")) == "Error: ValueError"
    assert kind(OSError(5, MARK)) == "Error: OSError errno 5"
    assert kind(HTTPError("http://x", 503, MARK, {}, None)) == "Error: HTTPError 503"
    assert kind(None) == "Error: none"
    aws = ValueError(MARK)
    aws.code = "AccessDeniedException"
    assert kind(aws) == "Error: ValueError AccessDeniedException"
    aws.code = f"{MARK} Road is on fire"       # prose with spaces is not a code
    assert kind(aws) == "Error: ValueError"


def test_errkind_always_carries_the_error_marker_the_hub_error_metric_filter_matches():
    import re
    from urllib.error import HTTPError

    from sizeup.logerr import kind
    for e in (ValueError("x"), OSError(111, "x"), HTTPError("http://x", 503, "x", {}, None), KeyError("k"), None):
        assert re.search(r"Error:", kind(e)), kind(e)

    class Bad(Exception):
        @property
        def code(self):
            raise RuntimeError

    assert re.search(r"Error:", kind(Bad()))


def test_unreadable_term_lists_and_a_failing_catch_up_tick_log_no_exception_text(logs):
    from sizeup.stt_terms import TermStore

    class Files:
        @staticmethod
        def fetch(name, tag):
            raise OSError(f"cannot read {MARK} Road")

        @staticmethod
        def where():
            return "dir"

    store = TermStore(Files(), log=logs.hook)
    store.refresh()
    assert any("not read" in x for x in logs.hooked)
    from sizeup.sttcatchup import CatchUp
    cu = CatchUp(settings=lambda: (True, 1), may_run=lambda: True, pause=lambda: False, scan=lambda *a: [],
                 caught=lambda s: 0, route=lambda k: "whisper", whisper_ready=lambda a: True, aws_idle=lambda k: True,
                 to_whisper=lambda *a: 0, to_aws=lambda *a: 0, give_up=lambda *a: None, log=logs.hook)

    def boom(now=None):
        cu._stop.set()
        raise ValueError(f"bad {MARK} Road")
    cu.tick = boom
    cu._run(0)
    assert any("ValueError" in x for x in logs.hooked)


def test_a_crashed_stream_and_an_open_breaker_log_no_exception_text(logs):
    from sizeup.transcribe import ChannelWorker
    seen = []
    w = ChannelWorker.__new__(ChannelWorker)
    w.channel, w.session, w.pending, w.fed, w.q = "FG1", None, [], [], []
    w.o = type("O", (), {"log": staticmethod(seen.append), "pace": 1.0, "_fail": staticmethod(lambda *a: None),
                         "_bill": staticmethod(lambda *a: None)})()
    w._retry = lambda *a: None
    w._crashed(ValueError(f"bad {MARK} Road"), None)
    logs.hooked += seen
    assert any("ValueError" in x for x in seen)


# -- sizeup/cloud/ (#930): the exception's message never reaches a log line ---------------------------------------------

ADDR = "88 Zephyrwind Lane"         # invented: an address an exception's message might quote


# the few lines that are no log: an interactive command's own answer to the terminal, and a fixed refusal code (e.reason)
CLOUD_OK = (("autoupdate.py", "print(u.adapter_fail("), ("autoupdate.py", "print(e, file=sys.stderr)"),
            ("configupdate.py", "print(f\"couldn't update"), ("stations.py", "print(f\"stations: {e}"),
            ("hub.py", "self.log(f\"hub: station request refused:"), ("sttworkers.py", "self.log(f\"stt workers: refused"))


def _cloud_hits(params: bool) -> list[str]:
    from pathlib import Path

    from tests.log_sentinel import exception_text_in_logs
    root = Path(__file__).resolve().parent.parent / "sizeup" / "cloud"
    files = sorted(p for p in root.glob("*.py") if p.name != "station.py")        # (station.py: its own PR)
    assert len(files) >= 30
    out = []
    for h in exception_text_in_logs(files, params=params):
        name, line = h.split(":")[0], int(h.split(":")[1])
        src = (root / name).read_text().splitlines()[line - 1]
        if not any(name == n and frag in src for n, frag in CLOUD_OK):           # (by the line, not the file)
            out.append(h)
    return out


def test_no_cloud_log_call_carries_an_exceptions_text():
    assert _cloud_hits(False) == []


def test_no_cloud_helper_logs_the_exception_its_caller_handed_it():
    """params=True: a parameter named or annotated as an exception (_said(what, e), _unreadable(seq, kind, e)) is tainted."""
    assert _cloud_hits(True) == []


def test_the_scanner_finds_an_exception_passed_to_a_helper_that_logs_it():
    from tests.log_sentinel import exception_text_in_logs
    bad = ("class A:\n    def said(self, what, e):\n        self.log(f'x {what}: {e}')\n"
           "    def kept(self, why: BaseException):\n        msg = str(why)\n        self._note('s', msg)\n"
           "    def fine(self, e):\n        self.log(f'x {errkind(e)} {type(e).__name__}')\n")
    assert exception_text_in_logs([("m.py", bad)]) == []                              # (off by default)
    assert [h.split(":")[1] for h in exception_text_in_logs([("m.py", bad)], params=True)] == ["3", "6"]


def test_a_refused_planned_handover_logs_the_error_type_not_its_message(logs):
    from tests.test_memwatch import Rig
    r = Rig(pct=93.0, quiet=None, refuse=f"ClientError: no service at {ADDR}")
    assert r.w.tick() == "refused"
    assert any("refused: ClientError" in x for x in r.logs)
    assert not [x for x in r.logs if ADDR in x]
    logs.forbid(ADDR)


def test_the_hubs_refused_stt_input_logs_the_error_type_not_its_message(tmp_path, logs):
    hub = HubRun(hub_cfg(tmp_path))
    logs.forbid(ADDR)
    try:
        assert hub.app.put_stt_input({"id": "FG1-1", "kind": ADDR, "stt": {}}, "FG1") is False
        assert "speech-to-text input refused: Error: ValueError" in logs.text()
    finally:
        hub.close()
    logs.check()


def test_the_dongle_swaps_failing_tick_logs_the_error_type_not_its_message(logs, monkeypatch):
    import threading

    from sizeup.cloud import dongleswap
    said: list[str] = []
    stop = threading.Event()

    class Boom:
        def sdr(self):
            raise ValueError(f"unreadable: {ADDR}")

    swap = dongleswap.AutoReplace(Boom(), None, None, lambda m: (said.append(m), stop.set()), public_url="")
    monkeypatch.setattr(dongleswap, "TICK_S", 0.01)
    monkeypatch.setattr(swap, "tick", lambda *a: (_ for _ in ()).throw(ValueError(f"unreadable: {ADDR}")))
    swap.run(stop)
    assert said == ["dongle swap: Error: ValueError"]
    logs.forbid(ADDR)


def test_an_outbox_row_it_cannot_read_and_a_metrics_or_stt_input_error_say_the_type_only(tmp_path, logs):
    from types import SimpleNamespace

    from sizeup.cloud import metrics as metrics_mod
    from sizeup.cloud.outbox import Outbox
    from sizeup.cloud.sttinput import Encoder
    said: list[str] = []
    ob = Outbox(tmp_path / "o.sqlite", log=said.append)
    ob._unreadable(1, "heard", ValueError(f"bad row at {ADDR}"))
    ob.close()
    metrics_mod.Sampler._said(SimpleNamespace(_errors=set(), log=said.append), "floor", OSError(f"{ADDR} gone"))
    Encoder._failed_once(SimpleNamespace(_said="", log=said.append), RuntimeError(f"cannot make {ADDR}"))
    assert len(said) == 3 and not [m for m in said if ADDR in m]
    assert "ValueError" in said[0] and "OSError" in said[1] and "RuntimeError" in said[2]
    logs.forbid(ADDR)


def test_a_health_alert_is_logged_by_its_title_never_its_text():
    from tests.test_health import Rig
    r = Rig()
    r.at(0, post=False)
    r.at(181, post=False)
    (a,) = r.h.alerts()
    assert any(m.startswith(f"health: ALERT {a['title']} (since") for m in r.logs)
    assert not [m for m in r.logs if a["text"] in m]
