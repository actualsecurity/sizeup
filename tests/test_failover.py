"""Each channel from the station an admin chose, on a running hub (#1071 step 3, sizeup/cloud/failover.py): two real station
links over HTTP. Every id, unit and word here is made up."""

from __future__ import annotations

import base64
import shutil
import sqlite3
import threading
import time

import pytest

from sizeup import fence, notify
from sizeup.cloud import choice as choice_mod
from sizeup.cloud import failover as mod
from sizeup.cloud.choice import TABLE
from sizeup.cloud.stations import StationError
from tests.test_cloud import call
from tests.test_compare_stations import FG, link_of, until, up
from tests.test_listen_station import B, T, let_in, post, post_state, run, swap, tx

S2, OURS = "fm:South 2", "Port Chester FD"         # (the test hub's config: tests/test_cloud.py)
URL = "/api/cad/health/carriers"


@pytest.fixture()
def hub(tmp_path):
    h = run(tmp_path)
    yield h
    h.close()


@pytest.fixture()
def pushed(monkeypatch):
    out: list = []
    for cls in (notify.Notifier, notify.KindNotifier):
        monkeypatch.setattr(cls, "send", lambda self, *a, **kw: out.append(a) or True)
        monkeypatch.setattr(cls, "enabled", property(lambda self: True))
    return out


def both_up(h, *who) -> None:
    """Both stations' state posts, every receiver of theirs running."""
    for sid, tok in who or (("t", T), ("st-b", B)):
        code, _ = call(h.url + "/api/station/state", "POST",
                       {"at": time.time(), "status": up(sid), "talking": [], "paging": []}, token=tok)
        assert code == 200


def carry(h, unit, station, **kw):
    return h.app.hub.stations.act({"action": "carry", "unit": unit, "station": station, **kw}, "Casey")


def page(app_or_sid, start, secs=6.0, words="made up words of a page", **kw) -> dict:
    sid = getattr(getattr(app_or_sid, "cfg", None), "station_id", app_or_sid)
    return {"id": f"South2-{int(start * 1000) + (sid == 'st-b')}", "label": "South 2", "start": start, "end": start + secs,
            "mhz": 470.2, "kind": "page", "departments": [OURS], "quieting_db": 20.0, "confidence": None, "voice_offset_s": 1.0,
            "tone_seq": [], "model": "", "stt": "", "vocab_v": "", "raw": words, "text": words, "status": "done",
            "tones": [{"kind": "two_tone", "a_hz": 349.1, "b_hz": 311.1, "names": [OURS], "start": 0.0, "end": 1.0}], **kw}


def button(sid, start, unit="9909") -> dict:
    return {"id": f"FG1-{int(start * 1000) + (sid == 'st-b')}", "source": "FG1", "start": start, "end": start + 1, "text": "",
            "status": "pending", "unit": unit, "talkgroup": None, "rig": "", "radio_id": unit, "emergency": True,
            "emergency_via": "MDC", "pairs": []}


def ev(seq, kind, d) -> dict:
    return {"seq": seq, "at": d["end"], "type": kind, "audio": None, "audio_dropped": False, "data": d}


def put(app, kind, d) -> None:
    app.link.outbox.add(kind, d, None)
    app.link._wake.set()


def rows(h, table) -> dict:
    db = sqlite3.connect(h.dir / "hub.sqlite")
    try:
        h.app.sync()
        return dict(db.execute(f"SELECT id, doc FROM {table}"))
    finally:
        db.close()


def made(h) -> bool:
    db = sqlite3.connect(h.dir / "hub.sqlite")
    try:
        return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (TABLE,)).fetchone())
    finally:
        db.close()


# -- nothing set ---------------------------------------------------------------------------------------------------------

def test_with_nothing_set_nothing_runs_or_is_written(hub):
    let_in(hub, ago=3600)
    both_up(hub)
    h, now = hub.app.hub, time.time()
    assert post(hub, [tx(1, now - 5)])[1]["applied"] == 0 and post(hub, [tx(1, now - 5)], token=T)[1]["applied"] == 1
    assert [m.id for m in h.taken()] == ["t"] and not h.failover.on() and not made(hub)
    assert not any(t.name == "failover" for t in threading.enumerate())
    assert all("carries" not in j for m in (h._primary, h.station("st-b")) for j in m.turn(now)["jobs"].values())
    got = call(hub.url + URL, token=None)[1]
    assert not got["on"] and {r["station"] for r in got["rows"]} == {"t"} and FG in {r["unit"] for r in got["rows"]}
    h.stations.stop("st-b")
    assert call(hub.url + URL, token=None) == (200, {"on": False, "stations": [], "rows": []})


# -- an admin's choice ---------------------------------------------------------------------------------------------------

def test_an_admin_gives_a_channel_and_takes_it_back(hub):
    let_in(hub, ago=3600)
    both_up(hub)
    h = hub.app.hub
    for bad in ({"unit": FG, "station": "nobody"}, {"unit": "fm:None such", "station": "st-b"}, {"unit": FG, "station": 1},
                {"unit": FG, "station": "st-b", "failover": "yes"}):
        with pytest.raises(StationError):
            h.stations.act({"action": "carry", **bad}, "Casey")
    assert not made(hub)
    carry(hub, FG, "st-b")
    until(lambda: h.failover.carrier(FG) == "st-b")
    assert [m.id for m in h.taken()] == ["t", "st-b"]
    assert h.station("st-b").turn(time.time())["jobs"][FG]["carries"] and not h._primary.turn(time.time())["jobs"][FG]["carries"]
    row = next(r for r in call(hub.url + URL, token=None)[1]["rows"] if r["unit"] == FG)
    assert (row["choice"], row["station"], len(row["moves"])) == ("st-b", "st-b", 1) and row["since"] and row["why"]
    now = time.time()                                    # (on the air after the move: the new carrier's)
    assert post(hub, [tx(1, now)])[1]["applied"] == 1
    assert post(hub, [dict(tx(1, now), data={**tx(1, now)["data"], "id": "FG1-7"})], token=T)[1]["applied"] == 0
    assert len(rows(hub, "traffic")) == 1
    carry(hub, FG, "")
    until(lambda: h.failover.carrier(FG) == "t")


def test_a_choice_survives_a_takeover(hub, tmp_path):
    let_in(hub, ago=3600)
    both_up(hub)
    carry(hub, FG, "st-b")
    until(lambda: hub.app.hub.failover.carrier(FG) == "st-b")
    h = swap(hub, tmp_path)
    try:
        assert h.app.hub.failover.on() and h.app.hub.failover.carrier(FG) == "st-b"
        assert post(h, [tx(5, time.time())])[0] == 503            # (its clock isn't known to this one yet)
        both_up(h)
        assert post(h, [tx(5, time.time())])[1]["applied"] == 1
    finally:
        h.close()


# -- errors ----------------------------------------------------------------------------------------------------------------

def taken(h, evs, token=B, most=5) -> tuple[dict, int]:
    """Sent again until it is acked, as the station does: the answer, and how often it wasn't."""
    for n in range(most):
        code, out = post(h, evs, token=token)
        if code == 200 and out["acked"] == evs[-1]["seq"]:
            return out, n
    raise AssertionError((code, out))


def test_what_cannot_be_decided_is_applied_as_it_came(hub, monkeypatch):
    let_in(hub, ago=3600)
    both_up(hub)
    carry(hub, FG, "t")
    monkeypatch.setattr(choice_mod.Choice, "decide", lambda *a, **kw: 1 / 0)
    now, got, apply = time.time(), [], hub.app.apply
    monkeypatch.setattr(hub.app, "apply", lambda kind, d, audio=None: got.append(d["id"]) or apply(kind, d, audio))
    evs = [ev(1, "page", page("st-b", now - 20)), ev(2, "alarm", button("st-b", now - 10))]
    code, out = post(hub, evs)
    assert code == 503 and got == [evs[0]["data"]["id"]]                            # at once, and not acked
    assert taken(hub, evs)[1] == 1 and got == [e["data"]["id"] for e in evs]        # ... not for ever: once each
    assert post(hub, [tx(3, now - 30)])[1]["applied"] == 0                          # another's ordinary traffic isn't
    assert post(hub, [tx(1, now - 30)], token=T)[1]["applied"] == 1                 # (for a minute none is held)
    assert hub.app.hub.errors == 0 and len(rows(hub, "pages")) == 1


def test_an_event_is_not_acked_before_its_done(hub, monkeypatch):
    """done() fails: applied once, sent again, acked when it is noted. What came before it is acked."""
    let_in(hub, ago=3600)
    both_up(hub)
    carry(hub, FG, "t")
    now, got, fails, apply, done = time.time(), [], [1, 1], hub.app.apply, choice_mod.Choice.done
    monkeypatch.setattr(hub.app, "apply", lambda kind, d, audio=None: got.append(d["id"]) or apply(kind, d, audio))

    def broken(self, d, *a, **kw):
        if d.data["id"] == evs[1]["data"]["id"] and fails:
            fails.pop()
            raise sqlite3.OperationalError("disk I/O error")
        return done(self, d, *a, **kw)
    monkeypatch.setattr(choice_mod.Choice, "done", broken)
    evs = [tx(1, now - 30), tx(2, now - 20), tx(3, now - 10)]
    code, out = post(hub, evs, token=T)
    assert (code, out["acked"], out.get("rejected")) == (200, 1, None)
    assert post(hub, evs, token=T)[0] == 503 and hub.app.hub._primary.seq == 1
    out, _ = taken(hub, evs, T)
    assert out["acked"] == 3 and not out.get("rejected") and got == [e["data"]["id"] for e in evs]


@pytest.mark.parametrize("stalls", ["apply", "decide"])
def test_a_stall_gives_nothing_twice(hub, monkeypatch, pushed, stalls):
    """Applying one (or deciding on a locked database) takes longer than choice.py waits for its done(), while both
    stations go on sending and every second what waits is looked at: one at a time, each with its done() before the next is
    asked for, so one alarm, one row and one push."""
    let_in(hub, ago=3600)
    both_up(hub)
    carry(hub, FG, "st-b")
    until(lambda: hub.app.hub.failover.carrier(FG) == "st-b")
    monkeypatch.setattr(choice_mod, "DONE_S", 0.5)
    choice, app, h = hub.app.hub.failover.choice, hub.app, hub.app.hub
    steps, inside, most, slow, held = [], [], [], [1], []
    apply, decide, done, nxt = app.apply, choice.decide, choice.done, choice._next

    def stall(what):
        if what == stalls and slow:
            slow.pop()
            time.sleep(4)

    def one(kind, d, audio=None):
        inside.append(1)
        most.append(len(inside))
        try:
            stall("apply")
            return apply(kind, d, audio)
        finally:
            inside.pop()

    def decided(*a, **kw):
        d = decide(*a, **kw)
        stall("decide")
        steps.append(("gave", d.act == choice_mod.APPLY and d._ev is not None))
        held.append(h._ingest.locked())
        return d

    def given(now):
        d = nxt(now)
        steps.append(("gave", d is not None and d.act == choice_mod.APPLY))
        held.append(h._ingest.locked())
        return d
    monkeypatch.setattr(app, "apply", one)
    monkeypatch.setattr(choice, "decide", decided)
    monkeypatch.setattr(choice, "_next", given)
    monkeypatch.setattr(choice, "done", lambda *a, **kw: (steps.append(("done", True)), done(*a, **kw))[1])
    now = time.time()
    a, b = button("st-b", now), button("t", now)
    both = [threading.Thread(target=post, args=(hub, [ev(1, "alarm", d), ev(2, "traffic", {**d, "status": "done"})], tok))
            for d, tok in ((a, B), (b, T), (a, B))]              # (the first asks again: no answer came in time)
    for t in both:
        t.start()
        time.sleep(0.2)
    for t in both:
        t.join()
    time.sleep(3)
    assert not slow and max(most) == 1 and all(held)
    out = [what for what, yes in steps if yes]
    assert all(out[i:i + 2] == ["gave", "done"] for i in range(0, len(out), 2)), out
    assert len(app.cad.state()["alarms"]["open"]) == 1 and len(rows(hub, "traffic")) == 1
    assert len([x for x in pushed if "9909" in repr(x)]) == 1


def test_a_done_that_always_fails_stops_nothing(hub, monkeypatch):
    let_in(hub, ago=3600)
    both_up(hub)
    carry(hub, FG, "t")
    monkeypatch.setattr(choice_mod.Choice, "done", lambda *a, **kw: 1 / 0)
    now = time.time()
    out, n = taken(hub, [tx(1, now - 30), tx(2, now - 20)], T)
    assert n == 2 and not out.get("rejected") and len(rows(hub, "traffic")) == 2


@pytest.mark.parametrize("path, at", [*((p, at) for p in ("primary", "listening", "kept") for at in ("applied", "done", "cursor")),
                                      ("rescued", "applied")])
def test_a_hub_that_dies_loses_no_words(tmp_path, monkeypatch, path, at):
    """The hub dies after the apply, after done() or after the cursor was written, before it answers. The next one gets
    what wasn't acked again, and then the words: a mayday is alarmed, a page has its card, each once."""
    h, dead, saved, noted = run(tmp_path / "one"), tmp_path / "next", [], []
    sid, tok = ("t", T) if path == "primary" else ("st-b", B)
    kept = path in ("kept", "rescued")
    done, save, carry_out = choice_mod.Choice.done, h.app.hub._save_cursor, mod.Failover._carry_out

    def die(now):
        if now and not saved:                            # (what is on the disk right now)
            saved.append(1)
            shutil.copytree(h.dir, dead / "hub", ignore=shutil.ignore_patterns("*-shm"))

    def note(self, d, *a, **kw):
        die(at == "applied")
        done(self, d, *a, **kw)
        noted.append(1)
        die(at == "done")

    def cursor(me):
        save(me)
        die(at == "cursor" and noted)
    try:
        let_in(h, ago=3600)
        both_up(h)
        for unit in (FG, S2):
            carry(h, unit, "t" if kept else sid)
        until(lambda: h.app.hub.failover.carrier(FG) == ("t" if kept else sid))
        now = time.time()                                # (on the air after the move)
        if kept:
            first = ev(1, "page", page(sid, now, 1.0, words="", status="pending"))
            words = ev(2, "page_text", {**first["data"], "raw": WORDS[1], "status": "done"})
        else:
            first = tx(1, now)
            first["data"].update(text="", status="pending")
            words = ev(2, "retext", {**first["data"], "text": "mayday mayday mayday", "status": "done"})
        if path == "rescued":
            monkeypatch.setattr(choice_mod.Choice, "due", lambda *a, **kw: 1 / 0)
            monkeypatch.setattr(mod.Failover, "_carry_out", lambda self, d: (carry_out(self, d), die(True)))
        else:
            monkeypatch.setattr(choice_mod.Choice, "done", note)
            monkeypatch.setattr(h.app.hub, "_save_cursor", cursor)
        assert post(h, [first], token=tok)[0] == 200
        if kept:
            until(lambda: noted or saved, 60)            # (it waited for the carrier's)
            post(h, [], token=tok)
        assert saved
    finally:
        h.close()
        monkeypatch.undo()
    h = run(dead)
    try:
        both_up(h)
        until(lambda: all(h.app.hub.station(s).skew_known for s in ("t", "st-b")))
        taken(h, [first], tok)
        taken(h, [first, words], tok)
        if first["type"] == "traffic":
            until(lambda: h.app.cad.state()["alarms"]["open"], 60)
            time.sleep(6)
            assert len(h.app.cad.state()["alarms"]["open"]) == 1 and len(rows(h, "traffic")) == 1
        else:
            until(lambda: cards(h), 60)
            time.sleep(6)
            assert len(cards(h)) == 1 and list(rows(h, "pages")) == [first["data"]["id"]]
    finally:
        h.close()


def test_a_refused_write_acks_nothing(hub, monkeypatch):
    let_in(hub, ago=3600)
    both_up(hub)
    carry(hub, FG, "st-b")
    until(lambda: hub.app.hub.failover.carrier(FG) == "st-b")
    said: list = []
    with monkeypatch.context() as m:
        m.setattr(choice_mod.Choice, "done", lambda self, *a, **kw: said.append(a))
        m.setattr(hub.app, "apply", lambda *a: (_ for _ in ()).throw(fence.FencedWrite("no")))
        code, out = post(hub, [tx(1, time.time())])
    assert code == 503 and "acked" not in out and said and not any(x[1] for x in said) and hub.app.hub.station("st-b").seq == 0


def test_what_waits_comes_out_though_due_fails(hub, monkeypatch, pushed):
    let_in(hub, ago=3600)
    both_up(hub)
    carry(hub, S2, "t")
    monkeypatch.setattr(choice_mod.Choice, "due", lambda *a, **kw: 1 / 0)
    wav = b"RIFF" + b"\0" * 60
    d = page("st-b", time.time(), 1.0, words="", status="pending")
    got = post(hub, [dict(ev(1, "page", d), audio=base64.b64encode(wav).decode()),
                     ev(2, "page_text", {**d, "raw": WORDS[1], "status": "done"})])[1]
    assert got["applied"] == 0 and not rows(hub, "pages")
    until(lambda: len(rows(hub, "pages")) == 1, 60)
    until(lambda: len(cards(hub)) == 1)                  # (with its words ...)
    assert hub.app.audio.get(d["id"]) == wav             # (... and its sound)


def test_another_stations_alarm_waits_for_the_first_ones_end(hub, monkeypatch):
    """The carrier's alarm can't be applied: the other station's copy of it, kept meanwhile, goes out."""
    let_in(hub, ago=3600)
    both_up(hub)
    carry(hub, FG, "t")
    now, app, apply = time.time(), hub.app, hub.app.apply
    got: list = []

    def once(kind, d, audio=None):
        if kind == "alarm" and not got:
            got.append(d["id"])
            raise RuntimeError("no")
        return apply(kind, d, audio)
    monkeypatch.setattr(app, "apply", once)
    a, b = button("t", now), button("st-b", now)
    post(hub, [ev(1, "alarm", a)], token=T)
    assert got == [a["id"]]
    post(hub, [ev(1, "alarm", b)])
    until(lambda: app.cad.state()["alarms"]["open"], 40)
    assert len(app.cad.state()["alarms"]["open"]) == 1


def test_a_maydays_words_reach_what_is_applied(hub):
    """Both heard it, only the other station's speech-to-text has the words: an alarm, once, on the applied one."""
    let_in(hub, ago=3600)
    both_up(hub)
    carry(hub, FG, "t")
    now = time.time()
    a, b = tx(1, now - 6), tx(1, now - 6)
    a["data"].update(text="", status="done")
    b["data"].update(id=a["data"]["id"] + "1", text="", status="pending")
    b2 = {**b["data"], "text": "mayday mayday mayday", "status": "done"}
    assert post(hub, [a], token=T)[1]["applied"] == 1
    post(hub, [b, ev(2, "retext", b2)])
    until(lambda: hub.app.cad.state()["alarms"]["open"], 60)
    time.sleep(3)
    got = hub.app.cad.state()["alarms"]["open"]
    assert len(got) == 1 and len(rows(hub, "traffic")) == 1


def test_a_big_backlog_holds_up_no_page(hub, monkeypatch):
    """3,000 kept transmissions come out at once: a page that comes meanwhile is through in a moment, and each talkgroup
    keeps its order."""
    let_in(hub, ago=7200)
    both_up(hub)
    unit, h, app = "p25:westchester", hub.app.hub, hub.app
    now, evs, says = time.time(), [], {}
    monkeypatch.setattr(h.failover, "views", lambda now: says)
    carry(hub, S2, "t")
    h.failover.choice.set(unit, "t", now=now - 3500)
    for i in range(3000):
        start = now - 3400 + i // 30 * 30
        tg = 9000 + i % 30
        evs.append({"seq": i + 1, "at": start + 2, "type": "traffic", "audio": None, "audio_dropped": False, "data": {
            "id": f"{tg}-{int(start)}_1.0-call_{i}", "source": "County", "start": start, "end": start + 2, "talkgroup": tg,
            "text": "made up words", "status": "done", "unit": "", "rig": "", "radio_id": "", "pairs": []}})
    for k in range(0, 3000, 500):
        assert post(hub, evs[k:k + 500])[1]["applied"] == 0
    came, apply = [], app.apply
    monkeypatch.setattr(app, "apply", lambda kind, d, audio=None: came.append(d["id"]) or apply(kind, d, audio))
    says.update({s: {"id": s, "connected": True, "jobs": {                  # it moves: the backlog comes out
        unit: {"assigned": True, "working": s == "st-b", "why": ""}, S2: {"assigned": True, "working": True, "why": ""}}}
        for s in ("t", "st-b")})
    until(lambda: len(came) > 200, 60)
    took = []
    for n in range(3):
        t0 = time.time()
        d = page("t", t0 - 20 + n * 9, 5.0)
        assert post(hub, [ev(n + 1, "page", d)], token=T)[1]["applied"] == 1
        took.append(time.time() - t0)
    left = 3003 - len(came)
    until(lambda: len(came) >= 3003, 120)
    assert left > 0 and max(took) < 5, (left, took)
    by: dict = {}
    for cid in came:
        if "-call_" in cid:
            by.setdefault(cid[:4], []).append(int(cid.rpartition("_")[2]))
    assert len(by) == 30 and all(v == sorted(v) for v in by.values())


# -- times -------------------------------------------------------------------------------------------------------------------

def test_another_stations_page_is_on_the_hubs_clock(hub):
    let_in(hub, ago=3600)
    now = time.time()
    call(hub.url + "/api/station/state", "POST", {"at": now, "status": up("t"), "talking": [], "paging": []}, token=T)
    call(hub.url + "/api/station/state", "POST", {"at": now - 500, "status": up("st-b"), "talking": [], "paging": []}, token=B)
    carry(hub, S2, "st-b")
    h = hub.app.hub
    until(lambda: h.failover.carrier(S2) == "st-b")
    now = time.time()
    d = page("st-b", now - 500)                          # (its clock is 500 s behind: now)
    asked: list = []
    h.station("st-b").cutoff.late = lambda heard, t: asked.append(heard)
    assert post(hub, [ev(1, "page", d)])[1]["applied"] == 1
    p = next(x for x in hub.app.pages if x.id == d["id"])
    assert abs(hub.app._hub_time(p.start) - now) < 10 and abs(p.end - p.start - 6) < 0.01
    h.failover.cut_off(p.start, time.time())
    assert asked and abs(asked[-1] - d["start"]) < 0.01


# -- a page's words ---------------------------------------------------------------------------------------------------------

def test_the_other_stations_words_reach_a_page_without_any(hub):
    let_in(hub, ago=3600)
    both_up(hub)
    carry(hub, S2, "t")
    now = time.time()
    a = page("t", now - 12, words="", status="no_voice")
    b = page("st-b", now - 12)
    assert post(hub, [ev(1, "page", a)], token=T)[1]["applied"] == 1
    post(hub, [ev(1, "page", b), ev(2, "page_text", {**b})])

    def words():
        return next(x for x in hub.app.pages if x.id == a["id"]).raw
    until(words, 90)
    assert words() == b["raw"] and len(rows(hub, "pages")) == 1


# -- Health -----------------------------------------------------------------------------------------------------------------

def test_health_says_when_no_station_works(hub, monkeypatch):
    let_in(hub, ago=3600)
    both_up(hub)
    carry(hub, FG, "st-b")
    h = hub.app.hub
    until(lambda: h.failover.carrier(FG) == "st-b")
    now = time.time()
    assert h.failover.uncovered(now + 90) == {}
    gone = {s: {"id": s, "connected": True, "jobs": {FG: {"assigned": True, "working": False, "why": "SDR gone"}}} for s in ("t", "st-b")}
    monkeypatch.setattr(h.failover, "views", lambda now: gone)
    until(lambda: h.failover._down)
    now = time.time()
    assert h.failover.uncovered(now) == {}
    got = h.failover.uncovered(now + 60)
    assert got[FG]["station"] == "st-b" and got[FG]["why"] == "SDR gone" and got[FG]["others"] == []
    alerts, _ = hub.app.health.conditions(hub.app.health.model(), now + 60)
    assert alerts[f"no_carrier:{FG}"]["severity"] == "critical" and "FG1" in alerts[f"no_carrier:{FG}"]["title"]


# -- two real stations -------------------------------------------------------------------------------------------------------

WORDS = {n: f"Port Chester Fire Department, {a}, commercial alarm. Time out 1431."
         for n, a in ((1, "47 Sampleford Avenue"), (2, "12 Modelton Street"), (3, "9 Specimen Place"), (4, "88 Patternwood Avenue"))}


def heard(app, sid, n, start, text=True) -> dict:
    """A page as a station sends it: the page, then its words."""
    d = page(sid, start, words="", status="pending")
    put(app, "page", d)
    if text:
        put(app, "page_text", {**d, "raw": WORDS[n], "status": "done", "model": "m.bin"})
    return d


def cards(h) -> list[str]:
    """The cards the pages made: what sounds on the console and the phones."""
    return sorted(i["address"] for i in h.app.cad.state()["incidents"])


def test_the_carrier_dies_mid_page_and_comes_back_after_a_takeover(tmp_path, pushed):
    h = run(tmp_path)
    links: list = []
    try:
        let_in(h, ago=3600)
        a, b = (link_of(tmp_path, h, sid, tok) for sid, tok in (("t", T), ("st-b", B)))
        links += [a, b]
        hub = h.app.hub
        until(lambda: a.link.connected() and b.link.connected() and all(hub.station(s).skew_known for s in ("t", "st-b")))
        for unit in (S2, FG):
            carry(h, unit, "st-b")
        until(lambda: all(hub.failover.carrier(u) == "st-b" for u in (S2, FG)))
        time.sleep(6)                                                # (past the seam around the move)
        t0 = time.time()
        for app, sid in ((a, "t"), (b, "st-b")):                     # 1: both hear a page and a button
            heard(app, sid, 1, t0)
            put(app, "alarm", button(sid, t0 + 1))
        until(lambda: len(cards(h)) == 1, 60)
        time.sleep(7)
        t1 = time.time()                                             # 2: the carrier dies before its page's words
        mid = heard(b, "st-b", 2, t1, text=False)
        until(lambda: mid["id"] in rows(h, "pages"), 60)
        b.link.stop()
        b.link.outbox.add("page_text", {**mid, "raw": WORDS[2], "status": "done", "model": "m.bin"}, None)
        heard(a, "t", 2, t1)
        until(lambda: len(cards(h)) == 2, 120)                       # ... the other's words are its words
        time.sleep(max(0.0, t1 + 16 - time.time()))
        t2 = time.time()                                             # 3: down: what the other hears is taken
        d = page("st-b", t2, words="", status="pending")
        b.link.outbox.add("page", d, None)                           # (heard, not sent)
        b.link.outbox.add("page_text", {**d, "raw": WORDS[3], "status": "done", "model": "m.bin"}, None)
        b.link.outbox.add("alarm", button("st-b", t2 + 1, "9910"), None)
        heard(a, "t", 3, t2)
        put(a, "alarm", button("t", t2 + 1, "9910"))
        until(lambda: len(cards(h)) == 3, 90)
        until(lambda: any("9910" in repr(x) for x in pushed), 60)
        until(lambda: a.link.outbox.pending()[0] == 0)
        a.link.stop()
        h = swap(h, tmp_path)                                        # 4: another hub, and both come back to it
        assert h.app.hub.failover.on()
        for app, sid, tok in ((a, "t", T), (b, "st-b", B)):
            app.stop()
            links.append(link_of(tmp_path, h, sid, tok))
        a, b = links[2:]
        until(lambda: a.link.outbox.pending()[0] == b.link.outbox.pending()[0] == 0, 120)
        time.sleep(5)
        assert len(rows(h, "pages")) == 3 and len(cards(h)) == 3
        heard(b, "st-b", 4, time.time())                             # 5: one only the other station hears still comes
        until(lambda: len(cards(h)) == 4, 90)
        assert h.app.hub.errors == 0, h.app.hub.last_error
        buttons = [x for x in pushed if "BUTTON" in repr(x)]
        assert len(buttons) == 2 and {u for u in ("9909", "9910") for x in buttons if u in repr(x)} == {"9909", "9910"}
        assert len(rows(h, "pages")) == 4
    finally:
        for app in links:
            app.stop()
        h.close()
