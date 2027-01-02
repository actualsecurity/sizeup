"""Another station becomes the hub's (#1071): what its outbox holds from before the old one's Revoke (or, if that was
silent by then, from before it was last heard) is acked and dropped, never applied as new. Every id and channel here is made up."""

from __future__ import annotations

import base64
import json
import random
import time

import numpy as np
import pytest

from sizeup.app import make_app
from sizeup.cloud.hub import CLOCK_WAIT_S
from sizeup.cloud.stations import BEFORE_MAX_S, META_BEFORE, META_UNTIL, OVERLAP_S, SILENT_MAX_S
from sizeup.radio.fm import RATE, Channel, Segment
from tests.test_app import PAGE_TEXT, FakeWhisper, tone, voice, wait
from tests.test_cloud import HubRun, bare, call, enrol, hub_cfg, station_cfg, token_for
from sizeup.dispatch import parse
from sizeup.incidents import IncidentStore
from tests.test_page_nest import say, streets  # noqa: F401 - the invented street map
from tests.test_push import sounds
from tests.test_push_nested import WHERE, Nest
from tests.test_station_state import in_flight
from tests.test_station_view import status

STATE, EVENTS = "/api/station/state", "/api/station/events"
B, T = token_for("st-b"), token_for("t")


def run(tmp_path) -> HubRun:
    """A hub that records what it applies instead."""
    h = HubRun(hub_cfg(tmp_path))
    enrol(h.app.hub.stations, B, primary=False)
    h.applied = []
    h.app.apply = lambda kind, data, audio=None: h.applied.append(data["n"])
    return h


@pytest.fixture()
def hub(tmp_path):
    h = run(tmp_path)
    yield h
    h.close()


def ev(n: int, start: float | None, **kw) -> dict:
    data = {"n": n, **({"id": f"FG1-{int(start * 1000)}", "start": start} if start is not None else {})}
    return {"seq": n, "at": None if start is None else start + 3, "type": "page", "data": data, **kw}


def post(h, evs, token=B):
    code, out = call(h.url + EVENTS, "POST", {"epoch": "e1", "events": evs}, token=token)
    return code, bare(out)


def post_state(h, token=B, sid="st-b", clock=0.0, pending=5) -> int:
    st = status(id=sid)
    st["outbox"] = {**(st.get("outbox") or {}), "pending": pending}
    return call(h.url + STATE, "POST", {"at": time.time() + clock, "status": st}, token=token)[0]


def swap(h, old="t", ago=0.0, silent=0.0) -> float:
    """The old station revoked `ago` s ago, last heard `silent` s before that, and deleted. Returns OVERLAP_S before the
    revoke: from when on the new one's events count."""
    reg, at = h.app.hub.stations, time.time() - ago
    h.app.hub._take(old).last_seen = at - silent
    clock, reg.clock = reg.clock, lambda: at
    reg.revoke(old)
    reg.clock = clock
    reg.delete(old)
    return at - OVERLAP_S


def refused(h, clock=0.0):
    assert post(h, [ev(1, time.time() - 7200)])[0] == 409


def listening(h, clock=0.0):
    h.app.hub.stations.listen("st-b")
    assert post_state(h, clock=clock) == 200


def stopped(h, clock=0.0):
    listening(h, clock)
    h.app.hub.stations.stop("st-b")


@pytest.mark.parametrize("route", [refused, listening, stopped])
@pytest.mark.parametrize("clock", [0.0, 7200.0, -7200.0])
def test_what_it_heard_before_is_dropped(hub, route, clock):
    """clock: how far its own is ahead. (A slow post reads as skew: no event just before the revoke here.)"""
    route(hub, clock)
    at = swap(hub, ago=60)
    assert post_state(hub, clock=clock) == 200
    its = at + clock
    evs = [ev(1, its - 7200), ev(2, its - 90), ev(3, its + 5), ev(4, its - 300), ev(5, None), ev(6, its + 20)]
    assert post(hub, evs) == (200, {"ok": True, "acked": 6, "applied": 3})
    assert hub.applied == [3, 5, 6] and hub.app.hub.station("st-b").old == 3
    assert post(hub, evs)[1] == {"ok": True, "acked": 6, "applied": 0}


@pytest.mark.parametrize("silent, limit", [(0, 0), (180, 180), (3 * 3600, 600)])
def test_an_old_station_that_was_silent_counts_until_it_was_last_heard(hub, silent, limit):
    """What only the new one heard since is applied, and nothing from hours ago."""
    at = swap(hub, ago=60, silent=silent)
    assert hub.app.hub.stations.primary_since("st-b") == pytest.approx(at - limit)
    post_state(hub)
    post(hub, [ev(1, at - 7200), ev(2, at - limit - 90), ev(3, at - limit + 5), ev(4, at + 5)])
    assert hub.applied == [3, 4]


def test_connected_or_never_heard(hub):
    reg = hub.app.hub.stations
    assert reg._until("t", 5000.0) == (5000.0 - SILENT_MAX_S, 0.0)
    assert post_state(hub, token=T, sid="t") == 200
    now = time.time()
    assert reg._until("t", now)[0] == now


@pytest.mark.parametrize("ago", [1, 180, 3 * 3600])
def test_a_hub_restart_after_it_went_silent(tmp_path, ago):
    """This process never heard it: its token's last use (its logs move that too) doesn't count. And what the Revoke wrote
    down holds over a restart before the Delete."""
    h = run(tmp_path)
    assert post_state(h, token=T, sid="t") == 200
    h.app.hub.stations._w("UPDATE stations SET last_used = ? WHERE id = 't'", (time.time() - ago,))
    h.close()
    h = run(tmp_path)
    h.app.hub.stations.revoke("t")
    at = h.app.hub.stations.row("t")["revoked"]
    h.close()
    h = run(tmp_path)
    h.app.hub.stations.delete("t")
    assert h.app.hub.stations.primary_since("st-b") == pytest.approx(at - SILENT_MAX_S - OVERLAP_S, abs=0.1)
    h.close()


def test_revoked_by_an_older_build(hub):
    reg = hub.app.hub.stations
    reg.revoke("t")
    at = reg.row("t")["revoked"]
    reg.forget_meta(META_UNTIL)
    reg.delete("t")
    assert reg.primary_since("st-b") == at - SILENT_MAX_S - OVERLAP_S


def test_a_page_on_the_air_at_the_revoke_is_applied(hub):
    """The old one's copy is refused (it ends after), so the new one's is the only one."""
    now = time.time()
    swap(hub)
    post_state(hub)
    assert post(hub, [ev(1, now - 20), ev(2, now - 7200)])[1] == {"ok": True, "acked": 2, "applied": 1}
    assert hub.applied == [1]


def heard_page(tmp_path, url) -> list[dict]:
    """The events a real station makes of a page just heard, as it would send them."""
    app = make_app(station_cfg(tmp_path, url, station_id="st-b", cloud_token=B))
    app.stt.client = FakeWhisper({6: PAGE_TEXT})
    app.stt.start()
    try:
        now = time.time() - 20
        audio = np.concatenate([tone(349.1, 1.0), tone(311.1, 3.0), np.zeros(int(0.2 * RATE)), voice(6.0)]).astype(np.float32)
        app._segment(Channel(470.2, "South 2"), Segment(now, now + len(audio) / RATE, audio, 25.0))
        assert wait(lambda: any(e["type"] == "page_text" for e in app.link.outbox.batch()), 60)
        return [e for e in app.link.outbox.batch() if e["type"] in ("page", "page_text")]
    finally:
        app.stop()


def copied(evs, pid: str, later: float) -> list[dict]:
    """Another station's copy: its own id, started a moment apart."""
    return [{**e, "audio": base64.b64encode(e["audio"]).decode() if e["audio"] else None, "data": {**e["data"], "id": pid, "start": e["data"]["start"] + later, "end": e["data"]["end"] + later}}
            for e in evs]


@pytest.mark.parametrize("read", [True, False])
def test_a_page_both_heard(tmp_path, read):
    """read: the old one's copy was read and made the call: the second adds nothing. Else the second is the one read."""
    h = HubRun(hub_cfg(tmp_path))
    enrol(h.app.hub.stations, B, primary=False)
    try:
        evs = heard_page(tmp_path, h.url)
        assert [e["type"] for e in evs] == ["page", "page_text"]
        assert post_state(h, token=T, sid="t") == 200
        assert post(h, copied(evs, "South2-1", 0.0) if read else copied(evs, "South2-1", 0.0)[:1], token=T)[0] == 200
        queued = lambda: [i for i in h.app.cad.state()["incidents"] if i["status"] == "queued"]     # noqa: E731
        assert wait(lambda: len(queued()) == int(read), 20)
        swap(h)
        post_state(h)
        assert post(h, copied(evs, "South2-2", 0.4))[1]["applied"] == (0 if read else 2)
        assert wait(lambda: len(queued()) == 1, 20)
        (inc,) = h.app.store.incidents
        assert inc.pages == ["South2-1" if read else "South2-2"]
    finally:
        h.close()


def test_a_button_both_heard_raises_one_alarm(tmp_path):
    """Also once the first was acknowledged, when the same radio's button would be a new alarm."""
    h = HubRun(hub_cfg(tmp_path))
    enrol(h.app.hub.stations, B, primary=False)
    try:
        now = time.time()

        def press(tid, start):
            return {"seq": 1, "at": now, "type": "alarm", "data": {
                "id": tid, "source": "FG1", "start": start, "end": start + 2, "text": "", "emergency": True, "radio_id": "6301",
                "unit": "Made up"}}
        alarms = lambda: h.app.cad.store.q("SELECT * FROM alarms")     # noqa: E731
        post_state(h, token=T, sid="t")
        assert post(h, [press("FG1-1", now - 20)], token=T)[1]["applied"] == 1 and len(alarms()) == 1
        h.app.cad.store.db.execute("UPDATE alarms SET ack_at = ?", (now,))
        swap(h)
        post_state(h)
        assert post(h, [press("FG1-2", now - 19.6)])[1]["applied"] == 0 and len(alarms()) == 1
        assert post(h, [{**press("FG1-3", now - 5), "seq": 2}])[1]["applied"] == 1 and len(alarms()) == 2     # (pressed again)
    finally:
        h.close()


MAYDAY = "Mayday mayday mayday, trapped on the second floor"


@pytest.fixture()
def real(tmp_path):
    """A hub that applies, its first station heard; the second one waits."""
    h = HubRun(hub_cfg(tmp_path))
    enrol(h.app.hub.stations, B, primary=False)
    assert post_state(h, token=T, sid="t") == 200
    yield h
    h.close()


def tx(seq, kind, tid, start, radio="6301", text="", button=True) -> dict:
    return {"seq": seq, "at": start + 3, "type": kind, "data": {
        "id": tid, "source": "FG1", "start": start, "end": start + 2, "text": text, "raw": text, "status": "done", "emergency": button,
        "radio_id": radio, "unit": ""}}


def rows(h, table="alarms") -> list[dict]:
    return h.app.cad.store.q(f"SELECT * FROM {table}")


@pytest.mark.parametrize("state", ["", "ack_at", "clear_at"])
@pytest.mark.parametrize("sent", [False, True])
def test_the_words_of_a_button_the_old_one_alarmed(real, state, sent):
    """sent: the old one's words came too: nothing is missing. Else they are on its alarm, or on a second one when that was
    cleared."""
    now = time.time()
    post(real, [tx(1, "alarm", "FG1-1", now - 20), *([tx(2, "traffic", "FG1-1", now - 20, text=MAYDAY)] if sent else [])],
         token=T)
    assert len(rows(real)) == 1
    if state:
        real.app.cad.store.db.execute(f"UPDATE alarms SET {state} = ?", (now,))
    swap(real)
    post_state(real)
    evs = [tx(1, "alarm", "FG1-2", now - 19.6), tx(2, "traffic", "FG1-2", now - 19.6, text=MAYDAY)]
    assert post(real, evs)[1]["applied"] == (0 if sent else 1)
    got = rows(real)
    assert len(got) == (2 if state == "clear_at" and not sent else 1)
    assert got[-1]["text"] == MAYDAY and "mayday" in got[-1]["keywords"].lower()
    assert [r["text"] for r in rows(real, "radio_traffic")] == [MAYDAY]


def test_words_that_say_more_than_the_old_ones(real):
    """The old one's clip was cut short, or read without the mayday."""
    now = time.time()
    post(real, [tx(1, "alarm", "FG1-1", now - 20), tx(2, "traffic", "FG1-1", now - 20, text="Engine to command")], token=T)
    swap(real)
    post_state(real)
    assert post(real, [tx(1, "alarm", "FG1-2", now - 20), tx(2, "traffic", "FG1-2", now - 20, text=MAYDAY)])[1]["applied"] == 1
    (a,) = rows(real)
    assert a["text"] == MAYDAY and len(rows(real, "radio_traffic")) == 2


@pytest.mark.parametrize("old, new", [("6301", "6302"), ("", "6302"), ("6301", ""), ("", "")])
@pytest.mark.parametrize("words", [False, True])
def test_two_people_within_a_second(real, old, new, words):
    """Two known radios are two people, and a radio not known may be another."""
    now = time.time()
    post(real, [tx(1, "alarm", "FG1-1", now - 20, old), tx(2, "traffic", "FG1-1", now - 20, old, "Made up words")], token=T)
    swap(real)
    post_state(real)
    second = tx(1, "traffic", "FG1-2", now - 18.9, new, MAYDAY, False) if words else tx(1, "alarm", "FG1-2", now - 18.9, new)
    assert post(real, [second])[1]["applied"] == 1
    assert [a["radio_id"] for a in rows(real)] == [old, new]


@pytest.mark.parametrize("restart", [False, True])
def test_two_that_only_the_new_one_heard(tmp_path, restart):
    """Its own first is not the old one's, in one batch or the next, also over a hub restart."""
    h = HubRun(hub_cfg(tmp_path))
    enrol(h.app.hub.stations, B, primary=False)
    post_state(h, token=T, sid="t")
    swap(h)
    post_state(h)
    now = time.time()
    d = json.loads(h.app.mdb.get(META_BEFORE))
    h.app.mdb.put(META_BEFORE, json.dumps({**d, "deleted": now + 60}))        # (told apart by their ids alone)
    assert post(h, [tx(1, "alarm", "FG1-1", now - 20), tx(2, "traffic", "FG1-1", now - 20, text=MAYDAY)])[1]["applied"] == 2
    if restart:
        h.close()
        h = HubRun(hub_cfg(tmp_path))
        post_state(h)
    h.app.cad.store.db.execute("UPDATE alarms SET ack_at = ?", (now,))
    assert post(h, [tx(3, "alarm", "FG1-2", now - 19)])[1]["applied"] == 1 and len(rows(h)) == 2
    h.close()


def test_one_of_the_old_ones_is_one_copy(real):
    """Pressed twice in a second, and the old one heard the first."""
    now = time.time()
    post(real, [tx(1, "alarm", "FG1-1", now - 20)], token=T)
    real.app.cad.store.db.execute("UPDATE alarms SET ack_at = ?", (now,))
    swap(real)
    post_state(real)
    assert post(real, [tx(1, "alarm", "FG1-2", now - 20), tx(2, "alarm", "FG1-3", now - 18.8)])[1]["applied"] == 1
    assert len(rows(real)) == 2


def page_of(evs, pid, start, dept, street) -> list[dict]:
    """A heard page, made another one: to this department, at this address."""
    out = []
    for e in evs:
        d = json.loads(json.dumps(e["data"]))
        d.update(id=pid, start=start, end=start + e["data"]["end"] - e["data"]["start"], raw=d["raw"].replace(STREET, street))
        for t in d["tones"]:
            t["names"] = [dept]
        d["dispatch"] = None
        out.append({"at": start + 10, "type": e["type"], "data": d, "audio": None})
    return out


STREET = "209 West Chester Avenue"


@pytest.mark.parametrize("first", ["new", "old"])
def test_two_pages_within_five_seconds(real, tmp_path, first):
    """Both only from the new one; or the first, to another department, from the old one."""
    evs, now = heard_page(tmp_path, real.url), time.time()
    a = page_of(evs, "South2-1", now - 20, "Port Chester FD" if first == "new" else "Rye Brook FD", "12 West Chester Avenue")
    b = page_of(evs, "South2-2", now - 17, "Port Chester FD", "300 West Chester Avenue")
    on = lambda: {p for i in real.app.store.incidents for p in i.pages}     # noqa: E731
    if first == "old":
        post(real, [{**e, "seq": k + 1} for k, e in enumerate(a)], token=T)
        assert on() == {"South2-1"}
    swap(real)
    post_state(real)
    if first == "new":
        post(real, [{**e, "seq": k + 1} for k, e in enumerate(a)])
    assert post(real, [{**e, "seq": k + 3} for k, e in enumerate(b)])[1]["applied"] == 2
    assert on() == {"South2-1", "South2-2"}


BAD = {"none": "", "number": "20 West Chester Avenue"}      # how the old one read 200 West Chester Avenue


@pytest.mark.parametrize("read", BAD)
@pytest.mark.parametrize("stt", ["", "aws"])
def test_a_page_the_old_one_misread(real, tmp_path, read, stt):
    """The new one's good reading is applied, with its clip. stt aws: the hub reads the new one's, so its page stays."""
    evs, now = heard_page(tmp_path, real.url), time.time()
    old = page_of(evs, "South2-1", now - 20, "Port Chester FD", BAD[read])
    new = page_of(evs, "South2-2", now - 19.6, "Port Chester FD", "200 West Chester Avenue")
    new[0]["audio"] = base64.b64encode(evs[0]["audio"]).decode()
    post(real, [{**e, "seq": k + 1} for k, e in enumerate(old)], token=T)
    assert real.app.store.incidents[0].pages == ["South2-1"]
    swap(real)
    post_state(real)
    if stt:
        new = new[:1]
        new[0]["data"]["stt"], new[0]["data"]["status"] = "aws", "remote"
    for k, e in enumerate(new):
        assert post(real, [{**e, "seq": k + 1}])[0] == 200
    assert real.app.audio.has("South2-2")
    assert any(p.id == "South2-2" for p in real.app.pages)
    if not stt:
        cards = real.app.store.incidents
        assert {p for i in cards for p in i.pages} == {"South2-1", "South2-2"}
        assert any("200 West Chester Avenue" in t for i in cards for t in i.page_text)


@pytest.mark.parametrize("first, cards", [("", 1), ("4 Dummerford Avenue", 1)])
def test_phones_after_a_misread_page_read_right(tmp_path, first, cards):
    """No address, or a wrong number, and then the right one."""
    n = Nest(tmp_path)
    store = IncidentStore({"Port Chester FD"}, geocode=lambda d: None, clock=n.rig.clock)
    at = n.rig.clock.t
    for k, where in enumerate((first, WHERE)):
        n.rig.cad.from_monitor(store.on_page(f"p{k}", ["Port Chester FD"], parse(say(where)), at=at + 0.4 * k))
        for _ in range(3):
            n.look()
    assert len(store.incidents) == cards and sounds(n.hub).count(True) == cards, (store.incidents, sounds(n.hub))


@pytest.fixture(scope="module")
def page_events(tmp_path_factory):
    return heard_page(tmp_path_factory.mktemp("page"), "http://127.0.0.1:9")


@pytest.mark.parametrize("seed", range(12))
def test_nothing_anyone_heard_is_missing(real, page_events, seed):
    """Pages, buttons and maydays of several radios in the overlap, heard by the old one, the new one or both, delivered by
    the old one or not (its button may be in and its words refused). Repeats are only counted, but never of a page that the
    old one delivered."""
    rng, until = random.Random(seed), time.time()
    olds, news, heard, last, bad = [], [], [], {}, set()
    t = until - 90
    while t < until - 12:
        t += rng.choice([0.3, 1.1, 3.0, 6.0])
        n, by = len(heard), rng.choice(["old", "new", "both"])
        what = rng.choice(["page", "button", "mayday", "both"])
        radio, dept, word = rng.choice(["6301", "6302", "6303", ""]), rng.choice(["Port Chester FD", "Rye Brook FD"]), f"word{n}x"
        who, apart = (dept, 8.0) if what == "page" else (radio, 2.7)       # (one's next comes after its last is over)
        if who and t - last.get(who, 0.0) < apart:
            continue
        last[who] = t
        arrived = []
        for who, box in (("o", olds), ("n", news)):
            if by not in ("both", "old" if who == "o" else "new"):
                continue
            at, rid = t + (rng.uniform(-0.3, 0.3) if who == "n" else 0), radio if rng.random() < 0.9 else ""
            if what == "page":
                evs = page_of(page_events, f"South2-{n}{who}", at, dept, f"{300 + n} West Chester Avenue")
            else:
                text = f"{MAYDAY} {word}" if what != "button" else f"Command {word}"
                evs = [tx(0, "alarm", f"FG1-{n}{who}", at, rid)] if what != "mayday" else []
                evs.append(tx(0, "traffic", f"FG1-{n}{who}", at, rid, text, what != "mayday"))
            if what == "page" and who == "o" and rng.random() < 0.3:       # (misread)
                bad.add(n)
                wrong = rng.choice(["", f"{30 + n} West Chester Avenue"])
                evs = page_of(page_events, f"South2-{n}o", at, dept, wrong)
            got = evs if who == "n" else evs[:rng.choice([0, 1, 2, 2])]
            box.extend(got)
            arrived.append((who, rid, got, len(got) == len(evs)))
        heard.append((n, what, word, arrived))
    for k, box in ((T, olds), (B, news)):
        if k == B:
            swap(real)
            post_state(real)
        box.sort(key=lambda e: e["at"])
        evs, size = [{**e, "seq": i + 1} for i, e in enumerate(box)], rng.choice([1, 3, 50])
        for i in range(0, len(evs), size):
            code, out = post(real, evs[i:i + size], token=k)
            assert code == 200 and not out.get("rejected")
    pages = [p for i in real.app.store.incidents for p in i.pages]
    alarms, words, repeats = rows(real), " ".join(r["text"] for r in rows(real, "radio_traffic")), 0
    for n, what, word, arrived in heard:
        sent = [a for a in arrived if a[2]]
        if not sent:
            continue
        if what == "page":
            mine = [p for p in pages if p in (f"South2-{n}o", f"South2-{n}n")]
            if n in bad and any(who == "n" for who, *_ in sent):
                assert f"South2-{n}n" in mine, (n, sent)
                continue
            whole = any(who == "o" and every for who, _, _, every in sent)
            assert mine == [f"South2-{n}o"] if whole else mine or not any(every for *_, every in sent), (n, sent)
            continue
        if any(e["type"] == "traffic" for a in sent for e in a[2]):
            assert word in words, (n, sent)
            if what != "button":
                assert any(word in a["text"] for a in alarms), (n, sent)
        repeats += words.count(word) > 1
        for _, rid, evs, _ in sent:
            if evs[0]["type"] == "alarm":
                assert any(a["emergency"] and a["radio_id"] in {r for _, r, _, _ in sent} for a in alarms), (n, rid)
    people = len([1 for h in heard if h[1] != "page"])
    print(f"seed {seed}: {len(heard)} heard, {len(alarms)} alarms of {people} transmissions, {repeats} repeated")


def test_a_second_copy_that_is_applied_alerts_no_phone_again(tmp_path):
    """One whose first copy wasn't on a call yet when it came: both end on the one call."""
    n = Nest(tmp_path)
    words, at = say(WHERE), n.rig.clock.t
    store = IncidentStore({"Port Chester FD"}, geocode=lambda d: None, clock=n.rig.clock)
    for k, pid in enumerate(("p1", "p2")):
        n.rig.cad.from_monitor(store.on_page(pid, ["Port Chester FD"], parse(words), at=at + 0.4 * k))
        for _ in range(3):
            n.look()
    assert store.incidents[0].pages == ["p1", "p2"] and len(store.incidents) == 1
    assert sounds(n.hub) == [True]


def test_a_page_only_the_new_one_heard_makes_its_card(tmp_path):
    """The old one dead for three minutes: a real station, its outbox, and the hub's own matching."""
    h = HubRun(hub_cfg(tmp_path))
    enrol(h.app.hub.stations, B, primary=False)
    app = make_app(station_cfg(tmp_path, h.url, station_id="st-b", cloud_token=B))
    app.stt.client = FakeWhisper({6: PAGE_TEXT})
    app.stt.start()

    def queued(cad):
        return [i for i in cad.state()["incidents"] if i["status"] == "queued"]
    try:
        now = time.time()
        app.link.outbox.add("page", {"id": "old", "label": "South 2", "start": now - 7200, "end": now - 7190, "raw": PAGE_TEXT,
                                     "status": "done"}, None, at=now - 7190)
        audio = np.concatenate([tone(349.1, 1.0), tone(311.1, 3.0), np.zeros(int(0.2 * RATE)), voice(6.0)]).astype(np.float32)
        app._segment(Channel(470.2, "South 2"), Segment(now, now + len(audio) / RATE, audio, 25.0))
        assert wait(lambda: queued(app.cad), 60)
        swap(h, silent=180)
        app.link.start()
        assert wait(lambda: app.link.outbox.pending()[0] == 0, 90)
        assert wait(lambda: queued(h.app.cad), 30)
        (card,) = queued(h.app.cad)
        assert card["address"] == queued(app.cad)[0]["address"] and h.app.hub.station("st-b").old == 1
        assert abs(card["created_at"] - now) < 120
    finally:
        app.stop()
        h.close()


def test_exactly_at_the_revoke_it_is_applied(hub):
    refused(hub)
    at = swap(hub, ago=60)
    post_state(hub)
    me = hub.app.hub.station("st-b")
    me.skew = 0.0
    at = hub.app.hub.stations.primary_since("st-b")
    post(hub, [ev(1, at - 0.01), ev(2, at), ev(3, at + 0.01)])
    assert hub.applied == [2, 3]


def test_its_events_wait_for_its_clock(tmp_path):
    """Also after a takeover: the new process hasn't heard of its clock."""
    h = run(tmp_path)
    at = swap(h, ago=60)
    assert post(h, [ev(1, at - 90)])[0] == 503 and h.app.hub.station("st-b").seq == 0
    post_state(h)
    assert post(h, [ev(1, at - 90)])[1] == {"ok": True, "acked": 1, "applied": 0}
    h.close()
    h = run(tmp_path)
    assert post(h, [ev(2, at - 80)])[0] == 503
    assert post_state(h) == 200
    assert post(h, [ev(2, at - 80), ev(3, at + 8)])[1] == {"ok": True, "acked": 3, "applied": 1} and h.applied == [3]
    h.close()


def test_it_waits_for_a_state_post_a_minute_at_most(hub):
    """Its state thread is dead and the other one isn't: applied, with no clock to tell what is old."""
    cut = swap(hub, ago=60)
    assert post(hub, [ev(1, cut + 5)])[0] == 503
    hub.app.hub.station("st-b").unheard_since -= CLOCK_WAIT_S - 20
    assert post(hub, [ev(1, cut + 5)])[0] == 503
    hub.app.hub.station("st-b").unheard_since -= 21
    assert post(hub, [ev(1, cut + 5)]) == (200, {"ok": True, "acked": 1, "applied": 1})


def clock_post(h, ahead=0.0, boot="b1", steps=0) -> None:
    st = status(id="st-b")
    st["outbox"] = {**(st.get("outbox") or {}), "pending": 5}
    assert call(h.url + STATE, "POST", {"at": time.time() + ahead, "boot_id": boot, "wall_steps": steps, "status": st},
                token=B)[0] in (200, 409)


@pytest.mark.parametrize("before", [True, False])
@pytest.mark.parametrize("change, over", [({"ahead": 0.0}, True), ({"ahead": -7200.0, "boot": "b2", "steps": 1}, True),
                                          ({"ahead": -7200.0, "steps": 1}, False), ({"ahead": -7200.0, "boot": "b2"}, False),
                                          ({"ahead": -7194.0, "steps": 1}, False)])
def test_a_clock_that_was_set_ends_it(tmp_path, before, change, over):
    """A page queued under the old clock can't be dated any more. A reboot or a small step alone ends nothing: a page of
    two hours ago makes no card. before: the post before was ahead of the swap; else a takeover is between the two."""
    h = run(tmp_path)
    if before:
        clock_post(h, ahead=-7200.0)
    cut = swap(h, ago=60)
    if not before:
        clock_post(h, ahead=-7200.0)
        h.close()
        h = run(tmp_path)
    clock_post(h, **change)
    assert (h.app.hub.stations.primary_since("st-b") is None) == over
    post(h, [ev(1, cut - 7200 - 7200), ev(2, cut + 30 - 7200)])
    assert h.applied == ([1, 2] if over else [2])
    h.close()


def test_steps_after_a_reboot_end_nothing(hub):
    """A new boot that had stepped at its first post ends it, not one that steps a little later on."""
    swap(hub, ago=60)
    for boot, steps in (("b1", 0), ("b2", 0), ("b2", 1), ("b2", 2)):
        clock_post(hub, boot=boot, steps=steps)
        assert hub.app.hub.stations.primary_since("st-b") is not None
    clock_post(hub, boot="b3", steps=1)
    assert hub.app.hub.stations.primary_since("st-b") is None


def test_it_ends_an_hour_after_its_first_state_post(hub):
    """Not after the Delete: a station that comes online a day later brings its whole backlog."""
    reg = hub.app.hub.stations
    at = swap(hub, ago=60)
    now = time.time()
    reg.clock = lambda: now + 86400
    post_state(hub)
    post(hub, [ev(1, at - 7200)])
    assert hub.applied == []
    reg.clock = lambda: now + 86400 + BEFORE_MAX_S - 30
    post_state(hub)
    assert reg.primary_since("st-b") is not None
    reg.clock = lambda: now + 86400 + BEFORE_MAX_S + 30
    assert reg.primary_since("st-b") is None


def test_a_state_post_without_a_time_keeps_nothing_waiting(hub):
    at = swap(hub, ago=60)
    assert call(hub.url + STATE, "POST", {"status": status(id="st-b")}, token=B)[0] == 200
    assert post(hub, [ev(1, at - 7200)])[1]["applied"] == 1


def test_once_its_outbox_is_empty_all_it_hears_is_new(hub):
    """Its clock may be wrong later on (a PC that boots without the time): never dropped for that."""
    at = swap(hub, ago=60)
    post_state(hub)
    post(hub, [ev(1, at - 90)])
    assert hub.app.hub.stations.primary_since("st-b") is not None and hub.applied == []
    post_state(hub, pending=0)
    assert hub.app.hub.stations.primary_since("st-b") is None and hub.app.mdb.get(META_BEFORE, "") == ""
    assert post(hub, [ev(2, 1000.0)])[1]["applied"] == 1


def test_a_listeners_empty_outbox_says_nothing_before_it_is_the_primary(hub):
    hub.app.hub.stations.listen("st-b")
    post_state(hub, pending=0)
    at = swap(hub, ago=60)
    assert post(hub, [ev(1, at - 90)])[1]["applied"] == 0


def test_the_same_station_keeps_all_of_its_outbox(hub):
    """Renamed, on a new token, or added again after a delete."""
    reg, now = hub.app.hub.stations, time.time()
    reg.rename("t", "Elsewhere")
    reg.rotate("t")
    enrol(reg, T)
    reg._w("UPDATE stations SET hash = prev_hash WHERE id = 't'", ())
    assert post(hub, [ev(1, now - 7200)], token=T)[1]["applied"] == 1
    reg.revoke("st-b")
    swap(hub)
    enrol(reg, T)
    assert reg.primary_since("t") is None
    assert post(hub, [ev(1, now - 7200), ev(2, now - 7100)], token=T)[1] == {"ok": True, "acked": 2, "applied": 1}
    assert hub.applied == [1, 2]


def test_back_to_the_first_one_by_way_of_another(hub):
    """Each change counts from the revoke of the one before it."""
    reg = hub.app.hub.stations
    swap(hub, ago=600)
    post_state(hub)
    enrol(reg, T, primary=False)
    at = swap(hub, old="st-b", ago=60)
    post_state(hub, token=T, sid="t")
    assert post(hub, [ev(1, at - 300), ev(2, at + 5)], token=T)[1]["applied"] == 1 and hub.applied == [2]
    assert json.loads(hub.app.mdb.get(META_BEFORE))["was"] == ["st-b"]


def test_a_batch_under_way_at_the_delete(hub):
    """Let in as a listener's, and the hub's station by the time its body is read."""
    listening(hub)
    at = time.time()
    body = {"epoch": "e1", "events": [ev(1, at - 7200), ev(2, at + 5)]}
    code, out = in_flight(hub, "st-b", EVENTS, body, lambda: swap(hub))
    assert code == 200 and bare(out) == {"ok": True, "acked": 2, "applied": 1} and hub.applied == [2]
