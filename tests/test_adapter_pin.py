"""The adapter pin, the station's half (H3a of #1071, sizeup/sources/pin.py): the incident-source adapters run only on
the station the hub pins them to, when the hub has the cap "adapter_pin"; as before when it hasn't. A fake adapter
only: it starts a thread of its own at once, as a real one may, and makes no request (no network)."""

from __future__ import annotations

import json
import sys
import threading
import time
import uuid

import pytest

from sizeup.app import make_app
from sizeup.cloud.client import HubError
from sizeup.sources import pin as pin_mod
from sizeup.sources.pin import AdapterPin
from tests.test_app import wait
from tests.test_cloud import free_port, station_cfg
from tests.test_link_robustness import FakeHub

ADAPTER = '''
import os
import threading
import time
from sizeup.sources import Health
MADE = []
FLAGS = @FLAGS@          # a file here holds it: "slow" a poll, "slowload" the factory; "fail" makes the factory raise


def held(name):
    end = time.monotonic() + 20
    while os.path.exists(os.path.join(FLAGS, name)) and time.monotonic() < end:
        time.sleep(0.01)

class Feed:
    source, label, rank, poll_s = "fake", "Fake feed", 1, 30.0

    def __init__(self):
        self.closed = threading.Event()
        self.reads = 0          # its own thread's work (a real adapter's requests): counted, never sent anywhere
        self.polls = 0
        self.pokes = []
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self.closed.wait(0.01):
            self.reads += 1

    def poll(self):
        self.polls += 1
        held("slow")
        return []

    def health(self):
        return Health("ok")

    def poll_now(self, reason):
        self.pokes.append(reason)

    def close(self):
        self.closed.set()

def make(ctx):
    held("slowload")
    if os.path.exists(os.path.join(FLAGS, "fail")):
        raise RuntimeError("no")
    f = Feed()
    MADE.append(f)
    return f
'''

STATE = "/api/station/state"


def answer(caps=("p25_systems",), **kw) -> dict:
    return {"ok": True, "build": "", "caps": list(caps), "station": "t", **kw}


def pinned(hold) -> dict:
    a = answer(caps=("p25_systems", pin_mod.CAP))
    if hold is not None:
        a[pin_mod.FIELD] = hold
    return a


class Station:
    """A station app (role station, the link built, its threads not started) with the fake adapter installed by
    module path; the pin kept beside its outbox in tmp_path/st."""

    def __init__(self, tmp_path, monkeypatch, kept: dict | None = None):
        name = f"pinfeed_{uuid.uuid4().hex[:8]}"
        pkg = tmp_path / "adapters"
        pkg.mkdir(exist_ok=True)
        self.flags = tmp_path / "flags"
        self.flags.mkdir(exist_ok=True)
        (pkg / f"{name}.py").write_text(ADAPTER.replace("@FLAGS@", repr(str(self.flags))))
        monkeypatch.setattr(sys, "path", list(sys.path))
        monkeypatch.setenv("SIZEUP_INCIDENT_SOURCES", f"{name}:make")
        monkeypatch.setenv("SIZEUP_INCIDENT_SOURCES_PATH", str(pkg))
        self.name = name
        self.file = tmp_path / "st" / pin_mod.FILE
        if kept is not None:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            self.file.write_text(json.dumps(kept))
        self.lines: list[str] = []
        monkeypatch.setattr("sizeup.app.log", self._log)
        self.app = make_app(station_cfg(tmp_path, f"http://127.0.0.1:{free_port()}",
                                        cad_db=str(tmp_path / "st" / "cad.sqlite")))
        self.app.adapter_pin.log = self._log

    def _log(self, m):
        self.lines.append(str(m))

    @property
    def made(self) -> list:
        mod = sys.modules.get(self.name)
        return mod.MADE if mod is not None else []

    def start(self):
        self.app.start_sources()
        assert self.app.sources_loaded.wait(10)
        return self

    def runs(self) -> bool:
        return self.app.sources_runner is not None

    def answer(self, r: dict) -> None:
        self.app.link.apply_answer(r)

    def kept(self):
        return json.loads(self.file.read_text()) if self.file.is_file() else None

    def flag(self, name: str, on: bool = True) -> None:
        f = self.flags / name
        if on:
            f.write_text("x")
        else:
            f.unlink(missing_ok=True)

    def close(self):
        for f in self.flags.iterdir():
            f.unlink()
        app = self.app
        app._stopping.set()
        app._sources_wake.set()
        if app.sources_runner is not None:
            app.sources_runner.stop()
        for f in self.made:
            f.close()
        app.cad.sources.stop()
        app.cad.radiolog.stop()
        app.cad.addrs.stop()


@pytest.fixture
def mk(tmp_path, monkeypatch):
    monkeypatch.setattr("sizeup.app.SOURCES_RESTART_GAP_S", 0.0)     # (its own test below)
    monkeypatch.setattr("sizeup.app.SOURCES_JOIN_S", 0.3)
    monkeypatch.setattr("sizeup.app.SOURCES_RETRY_S", 0.05)
    made = []

    def make(kept=None) -> Station:
        st = Station(tmp_path, monkeypatch, kept)
        made.append(st)
        return st
    yield make
    for st in made:
        st.close()


def running_alone(st: Station) -> bool:
    """One runner, its adapter the newest made, every older one closed."""
    r = st.app.sources_runner
    return (r is not None and st.made and r.runs[0].a is st.made[-1] and not st.made[-1].closed.is_set()
            and all(f.closed.is_set() for f in st.made[:-1]))


def stopped(st: Station) -> bool:
    return st.app.sources_runner is None and all(f.closed.is_set() for f in st.made)


# -- the rule -------------------------------------------------------------------------------------------------------


def test_an_older_hub_without_the_cap_runs_them_as_today(mk):
    st = mk().start()
    assert wait(lambda: running_alone(st), 5) and st.app.adapter_pin.mode() == "as_today"
    first = st.made[0]
    st.answer(answer())                                    # no cap: nothing changes
    st.answer(answer(adapter_hold=False))                  # (an adapter_hold without the cap is nothing)
    time.sleep(0.2)
    assert st.app.sources_runner.runs[0].a is first and not first.closed.is_set()
    assert st.kept() is None                               # nothing kept: nothing changed


def test_a_fresh_install_with_the_hub_down_runs_them_as_today(mk):
    st = mk().start()                                      # no answer at all, nothing kept
    assert wait(lambda: running_alone(st), 5) and len(st.made) == 1


def test_the_cap_and_a_true_runs_them_and_the_runner_is_not_started_again(mk):
    st = mk().start()
    assert wait(lambda: running_alone(st), 5)
    runner = st.app.sources_runner
    st.answer(pinned(True))
    assert st.app.adapter_pin.mode() == "holder" and st.kept() == {"cap": True, "hold": True}
    time.sleep(0.2)
    assert st.app.sources_runner is runner and len(st.made) == 1 and running_alone(st)


def test_the_cap_and_a_false_never_starts_them(mk):
    st = mk()
    st.answer(pinned(False))                               # the hub's word before the load
    st.start()
    time.sleep(0.3)
    assert st.made == [] and st.app.sources_runner is None
    assert any("not started: county adapter: standby (pinned to another station)" in m for m in st.lines)


def test_the_cap_with_no_hold_never_starts_them_fresh(mk):
    st = mk()
    st.answer(pinned(None))                                # the cap, adapter_hold left out
    st.answer(pinned("yes"))                               # ... or of another type
    st.start()
    time.sleep(0.3)
    assert st.made == [] and st.app.adapter_pin.mode() == "standby"


def test_true_then_false_stops_them_and_false_then_true_starts_them_again(mk):
    st = mk()
    st.answer(pinned(True))
    st.start()
    assert wait(lambda: running_alone(st), 5)
    first = st.made[0]
    st.answer(pinned(False))
    assert wait(lambda: stopped(st), 2)                    # the gate woke at once
    reads = first.reads
    time.sleep(0.1)
    assert first.reads == reads                            # its own thread ended (close(): no request to stop)
    assert st.kept() == {"cap": True, "hold": False}
    assert sum("stopped: county adapter: standby (pinned to another station)" in m for m in st.lines) == 1
    assert sum("county adapter: holder -> standby (pinned to another station)" in m for m in st.lines) == 1
    moves = sum("->" in m for m in st.lines)
    st.answer(pinned(False))                               # said again: nothing more
    time.sleep(0.1)
    assert sum("->" in m for m in st.lines) == moves
    st.answer(pinned(True))
    assert wait(lambda: running_alone(st) and len(st.made) == 2, 5)    # a new adapter: the closed one is never reused
    assert any("started: county adapter: holder" in m for m in st.lines)


def test_an_older_hub_after_a_false_runs_them_as_today(mk):
    st = mk()
    st.answer(pinned(False))
    st.start()
    time.sleep(0.2)
    assert st.made == []
    st.answer(answer())                                    # the hub without the cap (a rollback): as today
    assert wait(lambda: running_alone(st), 5) and st.kept() == {"cap": False, "hold": None}


# -- across restarts ---------------------------------------------------------------------------------------------------


def test_a_restart_with_a_kept_true_and_the_hub_down_runs_them(mk):
    st = mk(kept={"cap": True, "hold": True}).start()
    assert wait(lambda: running_alone(st), 5) and st.app.adapter_pin.mode() == "holder"


def test_a_restart_with_a_kept_false_does_not_run_them(mk):
    st = mk(kept={"cap": True, "hold": False}).start()
    time.sleep(0.3)
    assert st.made == [] and st.app.sources_runner is None


@pytest.mark.parametrize("text", ['["adapter_pin"]', '{"cap": "yes", "hold": true}', '{"cap": true, "hold": 1}',
                                  '{"cap": tr'])
def test_a_kept_file_of_another_shape_is_as_if_none(mk, text, tmp_path):
    (tmp_path / "st").mkdir(parents=True, exist_ok=True)
    (tmp_path / "st" / pin_mod.FILE).write_text(text)
    st = mk().start()
    assert wait(lambda: running_alone(st), 5) and st.app.adapter_pin.mode() == "as_today"


def test_the_pin_is_kept_whole_beside_the_hub_caps(tmp_path):
    lines = []
    p = AdapterPin(tmp_path / pin_mod.FILE, log=lines.append)
    told = []
    p.on_change = lambda: told.append(1)
    assert p.mode() == "as_today" and p.run() and not (tmp_path / pin_mod.FILE).exists()
    assert p.take(True, True) and told == [1]
    assert json.loads((tmp_path / pin_mod.FILE).read_text()) == {"cap": True, "hold": True}
    assert not p.take(True, True) and told == [1]              # unchanged: not written, not told
    assert p.take(True, None) is False and p.hold is True      # left out: the last hold stands
    assert p.take(True, "no") is False and p.hold is True      # another type: the same
    assert p.take(True, False) and not p.run()
    assert sorted(x.name for x in tmp_path.iterdir()) == [pin_mod.FILE]     # no temporary file left
    again = AdapterPin(tmp_path / pin_mod.FILE, log=lines.append)
    assert again.mode() == "standby" and not again.run()
    assert any("as last said: county adapter: standby (pinned to another station)" in m for m in lines)
    assert p.take(False, None) and p.run() and p.mode() == "as_today"
    assert AdapterPin(tmp_path / pin_mod.FILE).mode() == "as_today"
    mem = AdapterPin(None)                                     # no outbox on disk: in memory only
    assert mem.take(True, False) and not mem.run()


# -- the real state loop: one cycle, and silence --------------------------------------------------------------------


@pytest.fixture
def linked(mk, monkeypatch):
    monkeypatch.setattr("sizeup.cloud.station.STATUS_S", 0.2)
    monkeypatch.setattr("sizeup.cloud.station.RESTART_S", (0.05, 0.2))
    st = mk()
    fake = FakeHub()
    fake.answers[STATE] = pinned(True)
    st.app.link._client = fake.client
    st.app.link.log = st.lines.append
    st.app.link.start()
    try:
        yield st, fake
    finally:
        st.app.link.stop()


def test_the_state_loop_stops_them_within_one_cycle_when_the_pin_moves(linked):
    st, fake = linked
    st.start()
    assert wait(lambda: running_alone(st), 5)
    n = fake.n(STATE)
    fake.answers[STATE] = pinned(False)
    t0 = time.monotonic()
    assert wait(lambda: stopped(st), 5)
    assert fake.n(STATE) - n <= 3 and time.monotonic() - t0 < 2.0     # the next post's answer (one 0.2 s cycle)
    fake.answers[STATE] = pinned(True)
    assert wait(lambda: running_alone(st) and len(st.made) == 2, 5)


def test_a_silent_hub_after_a_true_keeps_them_running(linked):
    st, fake = linked
    st.start()
    assert wait(lambda: running_alone(st) and st.app.adapter_pin.mode() == "holder", 5)
    runner = st.app.sources_runner

    def down(body):
        raise HubError("hub said 503: unavailable", 503)
    fake.answers[STATE] = down
    n = fake.n(STATE)
    assert wait(lambda: fake.n(STATE) - n >= 3, 20)            # several cycles of silence (backing off)
    assert st.app.sources_runner is runner and running_alone(st) and st.app.adapter_pin.mode() == "holder"


def test_a_silent_hub_after_a_false_never_starts_them(linked):
    st, fake = linked
    fake.answers[STATE] = pinned(False)
    assert wait(lambda: st.app.adapter_pin.mode() == "standby", 5)
    st.start()

    def down(body):
        raise HubError("hub said 503: unavailable", 503)
    fake.answers[STATE] = down
    n = fake.n(STATE)
    assert wait(lambda: fake.n(STATE) - n >= 3, 20)
    assert st.made == []


# -- the extra polls, the sink, the status ---------------------------------------------------------------------------


def test_the_extra_polls_respect_the_pin(mk):
    st = mk()
    st.answer(pinned(True))
    st.start()
    assert wait(lambda: running_alone(st), 5)
    app = st.app
    assert app.sources_poll_now("radio pre-alert") == 1                    # the holder: polled sooner
    r = app.sources_runner
    r.runs[0].triggered = float("-inf")                                    # (the trigger's own pacing out of the way)
    r.runs[0].triggers.clear()
    app.adapter_pin.on_change = lambda: None                               # the gate not yet run: the check holds alone
    st.answer(pinned(False))
    assert app.sources_runner is r                                         # (still there for now)
    assert app.sources_poll_now("radio pre-alert") == 0                    # the hub's job, an airport alert
    app.paging.on_ours()                                                   # paging tones of ours
    app.cad.sources.trigger("radio pre-alert")                             # a pre-alert on this CAD
    assert r.trigger("check") == 1 and r.runs[0].reason == "check"         # (only the pin held them back)
    sent = []
    app._emit = lambda kind, data: sent.append(kind)
    app.apply_source = lambda kind, data: sent.append(kind)
    app._source_out("source_health", {"source": "fake"})                   # a stopping runner's last word: dropped
    assert sent == []


def test_a_standby_station_polls_nothing_sooner(mk):
    st = mk(kept={"cap": True, "hold": False}).start()
    time.sleep(0.2)
    assert st.app.sources_poll_now("paging tones") == 0 and st.made == []


def test_the_station_status_says_the_pin(mk):
    st = mk()
    link = st.app.link
    assert link.adapter()["pin"] == "as_today"
    st.answer(pinned(False))
    ad = link.adapter()
    assert ad["pin"] == "standby" and ad["text"].endswith("county adapter: standby (pinned to another station)")
    st.answer(pinned(True))
    st.start()
    assert wait(lambda: running_alone(st), 5)
    ad = link.adapter()
    assert ad["pin"] == "holder" and "county adapter: holder" in ad["text"]


def test_the_stations_word_on_a_missing_hold_is_said_once(mk):
    st = mk()
    said = []
    st.app.link.log = said.append
    for _ in range(3):
        st.answer(pinned(None))
    assert sum("adapter_hold" in m for m in said) == 1
    st.answer(pinned(True))
    st.answer(pinned(None))
    assert sum("adapter_hold" in m for m in said) == 2 and st.app.adapter_pin.hold is True


def test_the_hub_has_no_pin_and_never_reads_one(tmp_path):
    from tests.test_cloud import hub_cfg
    app = make_app(hub_cfg(tmp_path))
    try:
        assert app.adapter_pin is None and app.sources_may_run()
    finally:
        app.stop()


def test_a_pin_change_never_blocks_the_link(mk):
    """The answer only sets the pin and wakes the gate: the stop runs on the gate's own thread."""
    st = mk()
    st.answer(pinned(True))
    st.start()
    assert wait(lambda: running_alone(st), 5)
    slow = threading.Event()
    st.made[0].close = lambda: (slow.wait(2), st.made[0].closed.set())    # an adapter slow to close
    t0 = time.monotonic()
    st.answer(pinned(False))
    assert time.monotonic() - t0 < 0.5
    slow.set()
    assert wait(lambda: stopped(st), 5)


# -- review fixes: the stop waited for, the gap, the retry, the shipper, the screen, the clear -----------------------


def test_a_slow_poll_keeps_it_stopping_and_nothing_new_starts_meanwhile(mk):
    st = mk()
    st.flag("slow")                                        # the first poll hangs (a slow request at the source)
    st.answer(pinned(True))
    st.start()
    assert wait(lambda: st.made and st.made[0].polls == 1, 5)
    st.answer(pinned(False))
    assert wait(lambda: any("STILL STOPPING" in m for m in st.lines), 5)
    assert st.app.sources_pin() == "stopping" and st.app.link.adapter()["pin"] == "stopping"
    assert "county adapter: stopping" in st.app.link.adapter()["text"]
    assert not any("stopped: county adapter" in m for m in st.lines)      # never "standby" while a poll runs
    st.answer(pinned(True))                                # false -> true while the old poll still runs
    time.sleep(0.5)
    assert len(st.made) == 1 and st.app.sources_runner is None             # no second poller meanwhile
    assert st.app.sources_pin() == "stopping"
    st.flag("slow", False)                                 # the poll returns
    assert wait(lambda: running_alone(st) and len(st.made) == 2, 5)       # then a fresh one
    assert any("stopped: county adapter: holder" in m for m in st.lines)


def test_a_slow_poll_ends_in_standby_only_once_it_returned(mk):
    st = mk()
    st.flag("slow")
    st.answer(pinned(True))
    st.start()
    assert wait(lambda: st.made and st.made[0].polls == 1, 5)
    st.answer(pinned(False))
    assert wait(lambda: any("STILL STOPPING" in m for m in st.lines), 5)
    assert st.app.sources_pin() == "stopping"
    st.flag("slow", False)
    assert wait(lambda: st.app.sources_pin() == "standby", 5) and stopped(st)
    assert sum("stopped: county adapter: standby" in m for m in st.lines) == 1


def test_a_fresh_start_waits_the_gap_after_a_stop(mk, monkeypatch):
    monkeypatch.setattr("sizeup.app.SOURCES_RESTART_GAP_S", 1.5)
    st = mk()
    st.answer(pinned(True))
    st.start()
    assert wait(lambda: running_alone(st), 5)
    st.answer(pinned(False))
    assert wait(lambda: stopped(st) and st.app.sources_pin() == "standby", 5)
    t0 = time.monotonic()
    st.answer(pinned(True))                                # a flapping pin
    assert wait(lambda: any("start held" in m for m in st.lines), 2)
    assert len(st.made) == 1 and st.app.sources_pin() == "holder_not_loaded"
    assert wait(lambda: running_alone(st) and len(st.made) == 2, 5)
    assert time.monotonic() - t0 >= 1.0
    assert sum("start held" in m for m in st.lines) == 1   # said once


def test_a_failed_load_is_tried_again_while_pinned_here(mk, monkeypatch):
    monkeypatch.setattr("sizeup.app.SOURCES_RETRY_LOAD_S", 0.2)
    st = mk()
    st.flag("fail")
    st.answer(pinned(True))
    st.start()
    assert wait(lambda: any("tried again in" in m for m in st.lines), 5)
    assert st.app.sources_pin() == "holder_not_loaded" and st.made == []
    assert "county adapter: holder (not loaded)" in st.app.link.adapter()["text"]
    st.flag("fail", False)
    assert wait(lambda: running_alone(st), 5), [m for m in st.lines if "incident sources" in m]
    assert st.app.sources_pin() == "holder"


def test_a_failed_load_with_no_pin_is_loaded_once_as_before(mk, monkeypatch):
    monkeypatch.setattr("sizeup.app.SOURCES_RETRY_LOAD_S", 0.1)
    st = mk()
    st.flag("fail")
    st.start()
    time.sleep(0.3)
    st.flag("fail", False)
    time.sleep(0.5)
    assert st.made == [] and st.app.sources_loads == 1


def test_a_later_load_holds_the_log_shipper_and_names_the_adapter_at_once(mk, tmp_path):
    """#548 with the pin: a station that started on standby has no adapter loaded, so the shipper's names lack its
    label; a later load holds the shipper until it is over and builds the names again at once (not MARKERS_S later)."""
    from sizeup.cloud.logship import LogShipper
    st = mk(kept={"cap": True, "hold": False}).start()
    sh = LogShipper(st.app.cfg, lambda t: None, log=lambda m: None, spool=tmp_path / "spool",
                    handoff=tmp_path / "handoff", app=st.app)
    assert not sh.holding() and sh._complete and "fake feed" not in sh.markers()
    assert st.app.sources_loads == 0                       # (standby: nothing loaded)
    st.flag("slowload")                                    # the factory takes its time
    st.answer(pinned(True))
    assert wait(lambda: st.app.sources_loads == 1, 5)
    assert sh.holding() and not sh._complete               # held while it loads
    st.flag("slowload", False)
    assert wait(lambda: running_alone(st), 5)
    assert wait(lambda: not sh.holding(), 5)
    assert {"fake feed", "fake"} <= sh.markers() and sh._complete


def test_the_station_screen_says_standby_even_with_forwarding_off(mk):
    st = mk(kept={"cap": True, "hold": False})
    rows = {r["label"]: r for r in st.app.radio_status()}
    assert rows["County adapter"]["detail"] == "County adapter: standby (pinned to another station)"
    st.app.station.forward = False                         # all-in-one: no Hub row, the adapter's row stays
    rows = {r["label"]: r for r in st.app.radio_status()}
    assert "Hub" not in rows and rows["County adapter"]["word"] == "standby"
    st.app.station.forward = True
    post = st.app.link.status(talkgroups=False)
    assert all(r["label"] != "County adapter" for r in post["radios"])     # never a radio at the hub
    assert post["version"]["adapter"]["pin"] == "standby"


def test_the_screen_says_nothing_for_a_holder_or_as_today(mk):
    st = mk().start()
    assert wait(lambda: running_alone(st), 5)
    assert all(r["label"] != "County adapter" for r in st.app.radio_status())
    assert "county adapter" not in st.app.link.adapter()["text"]            # as today: nothing more said
    st.answer(pinned(True))
    assert all(r["label"] != "County adapter" for r in st.app.radio_status())


def test_health_shows_a_standby_station_even_with_the_adapter_off():
    from sizeup.cloud.health import station_adapter
    h = station_adapter({"state": "off", "repo": "", "commit": "", "text": "county adapter: standby (pinned to another "
                         "station)", "health": [], "pin": "standby"})
    assert h["pin"] == "standby" and "standby" in h["text"] and h["state"] == "off"
    assert station_adapter({"state": "off", "pin": "as_today"}) is None and station_adapter({"state": "off"}) is None


def _post(url, headers, body=b"{}"):
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url + "/api/sources/pin-clear", method="POST", data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_pin_clear_on_the_station_forgets_the_hubs_word_and_starts_them(mk):
    from sizeup.app import make_server
    st = mk(kept={"cap": True, "hold": False}).start()
    time.sleep(0.2)
    assert st.made == [] and st.file.exists()
    st.station_lines = []
    st.app.station.log = st.station_lines.append
    server = make_server(st.app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.httpd.server_address[1]}"
    try:
        code, body = _post(url, {"Content-Type": "application/json"})                  # no action header
        assert code == 400 and st.file.exists()
        code, body = _post(url, {"Content-Type": "text/plain", "X-Sizeup-Action": "pin-clear"})
        assert code == 400 and st.file.exists()
        port = server.httpd.server_address[1]
        rebound = {"Content-Type": "application/json", "X-Sizeup-Action": "pin-clear", "Host": f"evil.example:{port}",
                   "Origin": f"http://evil.example:{port}", "Sec-Fetch-Site": "same-origin"}
        code, body = _post(url, rebound)                                   # DNS rebinding: same-origin to the browser
        assert code == 403 and st.file.exists() and st.app.adapter_pin.mode() == "standby"
        code, _ = _post(url, dict(rebound, Host=f"127.0.0.1:{port}"))     # this host, a foreign Origin
        assert code == 403 and st.file.exists()
        code, _ = _post(url, {"Content-Type": "application/json", "X-Sizeup-Action": "pin-clear",
                              "Host": f"127.0.0.1:{port + 1}"})
        assert code == 403 and st.file.exists()                            # another port
        assert sum("pin-clear refused" in m for m in st.station_lines) == 1     # said once
        time.sleep(0.2)
        assert st.made == []
        code, body = _post(url, {"Content-Type": "application/json", "X-Sizeup-Action": "pin-clear",
                                 "Origin": f"http://localhost:{port}", "Host": f"localhost:{port}"},
                           json.dumps({"by": "sizeup-station by tester"}).encode())
        assert code == 200 and "standby" in body["result"]
        assert not st.file.exists() and st.app.adapter_pin.mode() == "as_today"
        assert wait(lambda: running_alone(st), 5)
        assert any("adapter pin cleared by sizeup-station by tester" in m for m in st.lines)
    finally:
        server.shutdown()
    cli = (pin_mod.Path(__file__).resolve().parent.parent / "deploy" / "station" / "sizeup-station").read_text()
    assert "X-Sizeup-Action: pin-clear" in cli and "/api/sources/pin-clear" in cli and "pin clear" in cli


def test_the_local_only_check():
    from sizeup.web.server import local_only
    assert local_only("127.0.0.1:8091", None, 8091) and local_only("localhost:8091", "http://localhost:8091", 8091)
    assert local_only("[::1]:8091", None, 8091) and local_only("LOCALHOST:8091", None, 8091)
    assert not local_only("evil.example:8091", "http://evil.example:8091", 8091)
    assert not local_only("127.0.0.1:8091", "http://evil.example:8091", 8091)
    assert not local_only("127.0.0.1", None, 8091) and not local_only(None, None, 8091)
    assert not local_only("127.0.0.1:8092", None, 8091) and not local_only("127.0.0.1.evil.example:8091", None, 8091)


def test_who_cleared_the_pin_goes_in_the_log_as_one_short_printable_line(mk):
    st = mk(kept={"cap": True, "hold": False})
    out = st.app.adapter_pin_clear("ops\n12:00:00 incident sources: started: county adapter: holder\x1b[31m\x00" + "x" * 200)
    assert out["ok"]
    [line] = [m for m in st.lines if "adapter pin cleared by" in m]
    assert "\n" not in line and "\x1b" not in line and "\x00" not in line
    who = line.split("adapter pin cleared by ", 1)[1].split(" (was ")[0]
    assert who.startswith("ops 12:00:00 incident sources:") and len(who) <= 60 and who.isprintable() and who.isascii()


def test_still_stopping_is_said_once_then_at_most_every_ten_minutes(mk, monkeypatch):
    st = mk()
    st.flag("slow")
    st.answer(pinned(True))
    st.start()
    assert wait(lambda: st.made and st.made[0].polls == 1, 5)
    st.answer(pinned(False))
    assert wait(lambda: any("STILL STOPPING" in m for m in st.lines), 5)
    time.sleep(1.5)                                        # a few more retries (one every SOURCES_JOIN_S + RETRY_S)
    still = [m for m in st.lines if "STILL STOPPING" in m]
    assert len(still) == 1 and " s after the stop" in still[0]
    monkeypatch.setattr("sizeup.app.SOURCES_STILL_LOG_S", 0.5)
    assert wait(lambda: sum("STILL STOPPING" in m for m in st.lines) >= 2, 5)     # then again, with the time
    st.flag("slow", False)
    assert wait(lambda: st.app.sources_pin() == "standby", 5)
