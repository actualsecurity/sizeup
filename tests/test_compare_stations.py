"""The stations compared on a running hub (#1071 H5a, sizeup/cloud/compare.py): two real station links over HTTP, one the
hub's and one that listens. Every id, sound and word here is made up."""

from __future__ import annotations

import json
import sqlite3
import threading
import time

import pytest

from sizeup import notify
from sizeup.cloud import compare
from sizeup.cloud import copies as mod
from tests.copies_synth import clip, heard, speech
from tests.test_cloud import call, station_cfg
from tests.test_listen_station import B, T, let_in, post, post_state, run, tx
from tests.test_station_state import running
from tests.test_station_view import status

FG = "fm:FG1"
URL = "/api/cad/health/copies"


def up(sid: str, **kw) -> dict:
    """A status with every receiver running, its channels named as the hub's."""
    st = {**status(id=sid), **running(), "p25": {}, "p25_systems": [], **kw}
    return json.loads(json.dumps(st).replace("Fireground 1", "FG1").replace("Paging 1", "South 2"))


def until(done, s=30.0):
    end = time.time() + s
    while not (got := done()):
        assert time.time() < end, "waited in vain"
        time.sleep(0.05)
    return got


@pytest.fixture()
def hub(tmp_path):
    h = run(tmp_path)
    yield h
    h.close()


def table_made(h) -> bool:
    db = sqlite3.connect(h.dir / "hub.sqlite")
    try:
        return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (mod.TABLE,)).fetchone())
    finally:
        db.close()


def threads() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name.startswith("copies") and t.is_alive()]


# -- made and ended ------------------------------------------------------------------------------------------------------

def test_with_one_station_nothing_is_made(hub):
    post_state(hub, token=T, sid="t")
    post(hub, [tx(1, time.time())], token=T)
    assert post_state(hub)[0] == 409
    assert hub.app.hub.copies is None and threads() == [] and not table_made(hub)
    assert call(hub.url + URL, token=None) == (200, {"on": False, "stations": [], "rows": []})


@pytest.mark.parametrize("how", ["stop", "revoke", "primary", "another process"])
def test_it_ends_when_nobody_listens(hub, how):
    h = hub.app.hub
    let_in(hub)
    assert h.copies is not None and threads() == ["copies"]
    if how == "another process":                         # (the command line: the hub's own registry isn't told)
        hub.app.mdb.put("station_listen", "")
        post(hub, [tx(1, time.time())], token=T)
    elif how == "primary":
        h.stations.revoke("t")
        h.stations.delete("t")
        post(hub, [tx(1, time.time())])
    else:
        getattr(h.stations, how)("st-b")
    assert h.copies is None
    until(lambda: threads() == [])
    let_in(hub) if how == "stop" else None
    assert (h.copies is not None) == (how == "stop")


def test_a_restarted_hub_makes_it_at_the_first_post_and_a_stopped_one_none(tmp_path):
    h = run(tmp_path)
    let_in(h)
    h.close()
    assert h.app.hub.copies is None and threads() == []
    h.app.hub.comparing.check()
    assert h.app.hub.copies is None                      # (stopped: a late post makes no other)
    h = run(tmp_path)
    try:
        assert h.app.hub.copies is None
        post_state(h)
        assert h.app.hub.copies is not None
    finally:
        h.close()


def test_one_that_cannot_be_made_is_in_nobodys_way(hub, monkeypatch):
    def no(*a, **kw):
        raise OSError("no")
    monkeypatch.setattr(compare, "Copies", no)
    let_in(hub)
    assert post_state(hub)[0] == 200 and hub.app.hub.copies is None


# -- what runs -----------------------------------------------------------------------------------------------------------

def look(hub, sid="st-b", **kw) -> dict:
    return hub.app.hub.comparing._look(sid)


def test_what_a_station_runs(hub, monkeypatch):
    h, now = hub.app.hub, time.time()
    assert h.comparing.stations() == [] and look(hub, "t") == {}
    let_in(hub)
    assert h.comparing.stations() == ["t", "st-b"] and look(hub) == {}        # (no post yet)

    def post_up(at=None, clock=None, **kw):
        body = {"at": time.time() if at is None else at, "status": up("st-b", **kw), "talking": [], "paging": []}
        assert call(hub.url + "/api/station/state", "POST", {**body, **({"clock": clock} if clock else {})}, token=B)[0] == 200
        return look(hub)
    tgs = [{"tg": 9001, "record": True}, {"tg": 9002, "record": False}]
    got = post_up(talkgroups=tgs)
    assert got[FG] is True and got["fm:South 2"] is True and got["airband:Tower"] is True
    assert got["p25:westchester:9001"] is True and got["p25:westchester:9002"] is False
    assert "p25:westchester:9003" not in got and h.comparing.running("st-b", "p25:westchester:9003") is None
    me = h.station("st-b")
    me.talkgroups_reported = False                       # (the rows kept from before the hub started)
    assert "p25:westchester:9001" not in look(hub)
    me.talkgroups_reported = True
    rec = post_up(channels={**status()["channels"], "prefs": {"FG1": {"record": False}, "Tower": {"transcribe": False}}})
    assert rec[FG] is False and rec["airband:Tower"] is True
    down = running()
    down["health"]["jobs"]["Fireground 1"]["state"] = "down"
    assert post_up(**down)[FG] is False
    ob = status()["outbox"]
    assert post_up(outbox={**ob, "pending": 3, "oldest": now - 5})[FG] is True
    assert post_up(outbox={**ob, "pending": 3, "oldest": now - 300}) == {}
    assert post_up(at=now - 1000, outbox={**ob, "pending": 3, "oldest": now - 1005})[FG] is True       # (by its own clock)
    assert post_up(clock={"synced": False, "steered": True}) == {}
    assert post_up(clock={"synced": False, "steered": False})[FG] is True
    assert post_up(clock={"synced": True, "steered": True})[FG] is True
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 60)                    # (not a word for a minute)
    assert look(hub) == {}
    monkeypatch.setattr(time, "time", real)
    assert look(hub)[FG] is True
    h.stations.stop("st-b")
    assert look(hub) == {}


def test_one_look_serves_a_whole_round(hub, monkeypatch):
    c, n = hub.app.hub.comparing, []
    monkeypatch.setattr(c, "_look", lambda sid: n.append(sid) or {FG: True})
    assert [c.running("st-b", FG) for _ in range(50)] == [True] * 50 and n == ["st-b"]
    monkeypatch.setattr(c, "_look", lambda sid: 1 / 0)
    c._snaps.clear()
    assert c.running("st-b", FG) is None


def test_the_table_names_no_station_that_is_gone(hub, monkeypatch):
    c, ids = hub.app.hub.comparing, ["t", "st-b"]
    row = {"channel": FG, "best": "st-b", "why": "st-b 9 dB ahead", "stations": [{"station": "t"}, {"station": "st-b"}]}

    class Fake:
        def report(self): return [dict(row, stations=list(row["stations"]))]
    hub.app.hub.copies = Fake()
    monkeypatch.setattr(c, "stations", lambda: list(ids))
    assert c.report()["rows"][0]["best"] == "st-b"
    ids.remove("st-b")                                   # (within the half minute the answer is kept)
    r = c.report()["rows"][0]
    assert r["best"] is None and r["why"] == "" and [s["station"] for s in r["stations"]] == ["t"]


def test_the_hub_stops_it_last(hub, monkeypatch):
    from sizeup.cloud import hub as hub_mod
    steps, real = [], hub_mod._bounded
    monkeypatch.setattr(hub_mod, "_bounded", lambda s, *a: steps.append([n for n, _f in s]) or real(s, *a))
    hub.app.stop()
    assert steps[0][-1] == "copies"


def test_the_hubs_own_text_is_handed_on(hub):
    got = []

    class Fake:
        def note(self, *a): pass
        def texted(self, *a): got.append(a)
    hub.app.hub.copies = Fake()
    hub.app._stt_ran("FG1-1", "aws", "m", "made up words", "done", None, key="FG1")
    hub.app._stt_ran("FG1-2", "gpu-worker", "m", "", "no_speech", None, key="FG1")
    hub.app._stt_ran("FG1-3", "gpu-worker", "m", "the the the the the the the the the the the the", "loop", None, key="FG1",
                     role="discarded")
    assert got[:2] == [("FG1-1", "done", True), ("FG1-2", "no_speech", False)]
    assert got[2][1] not in ("done", "no_speech")        # (not final: not known)


# -- two real stations -----------------------------------------------------------------------------------------------------

def link_of(tmp_path, h, sid, token):
    from sizeup.app import make_app
    app = make_app(station_cfg(tmp_path / sid, h.url, station_id=sid, cloud_token=token))
    app.link.log = lambda m: None
    app.link.status = lambda talkgroups=True: up(sid)
    app.link.start()
    return app


def told(h, pushed) -> dict:
    """What the hub made of it: its rows, clips and pushes."""
    h.app.sync()
    hub, audio = sqlite3.connect(h.dir / "hub.sqlite"), sqlite3.connect(h.dir / "audio.sqlite")
    try:
        return {"rows": {i: json.loads(d) for i, d in hub.execute("SELECT id, doc FROM traffic")},
                "pages": {i: json.loads(d) for i, d in hub.execute("SELECT id, doc FROM pages")},
                "clips": sorted(audio.execute("SELECT id, kind, wav FROM audio")), "pushed": sorted(map(repr, pushed))}
    finally:
        hub.close()
        audio.close()


class Paced(mod.Copies):
    """Copies, its rounds run by the test on a clock of its own, so a slow machine changes nothing. Both stations' clocks
    are this machine's: how long a post took says nothing of them, and an event came 2 s after it ended."""
    at = 0.0

    def __init__(self, mdb, log, **kw):
        super().__init__(mdb, log, clock=lambda: self.at, thread=False, **kw)
        self.events = 0
        self.step(self.at)

    def note(self, station, primary, kind, data, audio, skew, now):
        super().note(station, primary, kind, data, audio, 0.0, data.get("end", self.at) + 2.0)
        self.events += 1                                 # (queued: counted only then)

    def go(self, to: float) -> None:
        while self.at < to:
            self.at = min(to, self.at + 5.0)
            self.step(self.at)


def test_two_stations_over_http(tmp_path, monkeypatch):
    t0 = time.time() - 30.0
    monkeypatch.setattr(Paced, "at", t0 - 600.0)
    monkeypatch.setattr(compare, "Copies", Paced)
    monkeypatch.setattr(compare, "REPORT_S", 0.0)
    pushed: list = []
    for cls in (notify.Notifier, notify.KindNotifier):
        monkeypatch.setattr(cls, "send", lambda self, *a, **kw: pushed.append(a) or True)
        monkeypatch.setattr(cls, "enabled", property(lambda self: True))
    (tmp_path / "two").mkdir()
    h = run(tmp_path / "two")
    let_in(h, ago=3600)
    a, b = (link_of(tmp_path / "two", h, sid, tok) for sid, tok in (("t", T), ("st-b", B)))
    c, sent = h.app.hub.copies, []

    def say(app, i, start, secs=1.5, kind="traffic"):
        x = speech(i, secs)
        wav = clip(heard(x, 10 * i + (app is b), 20 if app is a else 6))
        level = 30.0 if app is a else 18.0
        label = "FG1" if kind == "traffic" else "South 2"
        d = {"id": f"{label.replace(' ', '')}-{int(start * 1000) + (app is b)}", "start": start, "end": start + secs, "raw": f"made up words {i}",
             "text": f"made up words {i}", "status": "done", "q": {"q20": level, "q50": level, "dropouts": 0.0, "clip": 0.0}}
        d.update({"source": label} if kind == "traffic" else {
            "label": label, "mhz": 470.2, "kind": "page", "departments": [], "quieting_db": level, "confidence": None, "voice_offset_s": 1.0,
            "tone_seq": [], "model": "", "stt": "", "vocab_v": "", "tones": [
                {"kind": "two_tone", "a_hz": 349.1, "b_hz": 311.1, "names": [], "start": 0.0, "end": 1.0}]})
        if app is a:
            sent.append((kind, d, wav))
        app.link.outbox.add(kind, d, wav)
        app.link._wake.set()

    def day(key=FG) -> dict:
        code, out = call(h.url + URL, token=None)
        assert code == 200 and out["stations"] == ["t", "st-b"]
        return next(({s["station"]: s["day"] for s in r["stations"]} for r in out["rows"] if r["channel"] == key), {})
    try:
        until(lambda: a.link.connected() and b.link.connected() and all(h.app.hub.station(s).skew_known for s in ("t", "st-b")))
        for app in (a, b):                               # (a channel is asked about once it was heard)
            say(app, 0, t0 - 400)
        until(lambda: c.events == 2)
        run_it = h.app.hub.comparing.running             # both run it, by their own statuses ...
        until(lambda: c.step() or all(run_it(s, FG) for s in ("t", "st-b")))
        monkeypatch.setattr(compare, "SNAP_S", 1e9)      # ... and that is their word for the rest
        c.go(t0 - 5)
        for i, who in enumerate(((a, b), (a,), (a, b), (b,), (a,)), start=1):
            for app in who:
                say(app, i, t0 + 3.0 * (i - 1))
        for app in (a, b):
            say(app, 9, t0 + 15, kind="page")
        now = time.time()
        for app in (b, a):                               # ... and an emergency button, the listening one's first
            d = {"id": f"FG1-{int(now * 1000) + (app is b)}", "source": "FG1", "start": now - 2, "end": now - 1, "text": "",
                 "status": "pending", "unit": "9909", "talkgroup": None, "rig": "", "radio_id": "9909", "emergency": True,
                 "emergency_via": "MDC", "pairs": []}
            app.link.outbox.add("alarm", d, None)
            app.link._wake.set()
        sent.append(("alarm", d, None))
        until(lambda: c.events == 2 + 7 + 2 and a.link.outbox.pending()[0] == b.link.outbox.pending()[0] == 0)
        c.go(t0 + 20)
        assert day()["st-b"]["missed"] == 0              # (not before its time)
        c.go(t0 + 20 + mod.WAIT_S + mod.MISS_S + 10)
        d, p = day(), day("fm:South 2")
        assert {s: (v["heard"], v["missed"], v["missed_pct"]) for s, v in d.items()} == {"t": (5, 1, 17), "st-b": (4, 2, 33)}
        assert d["t"]["unsure"] == d["st-b"]["unsure"] == 0
        assert d["t"]["better_pct"] == 100 and d["st-b"]["diff"] == pytest.approx(-12, abs=1.5)
        assert h.app.hub.errors == 0, h.app.hub.last_error
        assert [p[s]["heard"] for s in ("t", "st-b")] == [1, 1]
        two = told(h, pushed)
        assert len(two["rows"]) == 5 and len(two["pages"]) == 1 and len(two["clips"]) == 6 and two["pushed"]
        h.app.hub.stations.stop("st-b")                  # ends it all
        assert h.app.hub.copies is None and call(h.url + URL, token=None)[1]["on"] is False
        until(lambda: threads() == [])
        say(a, 20, time.time() - 1.5)
        until(lambda: a.link.outbox.pending()[0] == 0)
        sent.pop()
    finally:
        a.stop()
        b.stop()
        h.close()
    # the same from the hub's station alone
    pushed.clear()
    (tmp_path / "one").mkdir()
    h = run(tmp_path / "one")
    a = link_of(tmp_path / "one", h, "t", T)
    try:
        until(a.link.connected)
        for kind, d, wav in sent:
            a.link.outbox.add(kind, d, wav)
        a.link._wake.set()
        until(lambda: a.link.outbox.pending()[0] == 0)
        time.sleep(0.5)
        assert told(h, pushed) == two
        assert h.app.hub.copies is None and not table_made(h)
    finally:
        a.stop()
        h.close()
