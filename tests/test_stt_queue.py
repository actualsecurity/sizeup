"""The transcript correction queue (sizeup/cad/sttfix.py, #1735): who may read it, which clips it picks (channels, age,
length, audio, random and checked halves), each action, the test / train split, police only behind a sign-in. Invented
transcripts only."""

import json

import pytest

from sizeup import sourcekeys, sttruns
from sizeup.cad import sttfix
from sizeup.cad.api import ADMIN_READS, CadApi
from sizeup.cad.store import CadError
from sizeup.cloud.access import Identity
from tests.test_cad import make_cad
from tests.test_roles import CASEY, JORDAN, people
from tests.test_stt_corrections import tx

PD = "p25:mrrs:9211"


@pytest.fixture
def cad(tmp_path):
    c = make_cad(tmp_path)
    c.has_clip = lambda cid: not cid.startswith("noaudio")
    c.source_rows = lambda: [
        {"source": PD, "system": "mrrs", "name": "PD Dispatch", "tier": "alert", "service": "police", "key": "p25:mrrs:9211"},
        {"source": "p25:mrrs:9212", "system": "mrrs", "name": "PD Tac", "tier": "text", "service": "police"},
        {"source": "p25:westchester:307", "system": "westchester", "name": "Fire/EMS 15", "tier": None, "service": "fire",
         "key": "tg:307"}]
    return c


def add(cad, tid, text="engine 97 on scene sample road", ago=3600.0, dur=4.0, **kw):
    tx(cad, tid, text, start=cad.store.clock() - ago, **kw)
    with cad.store.tx() as db:
        db.execute("UPDATE radio_traffic SET end = start + ? WHERE id = ?", (dur, tid))


def ids(pick, n, prefix="c"):
    """n clip ids of the given half."""
    out, i = [], 0
    while len(out) < n:
        i += 1
        if sttfix.pick_of(f"{prefix}{i}") == pick:
            out.append(f"{prefix}{i}")
    return out


def offered(cad, **q):
    return [c["traffic_id"] for c in cad.stt_fix.queue(q)["clips"]]


def test_which_clips(cad):
    good, *rest = ids("random", 9)
    old, short, long_, unheard, done, cant, failed, unclear = rest
    add(cad, good)
    add(cad, old, ago=15 * 86400)
    add(cad, short, dur=1.4)
    add(cad, long_, dur=20.5)
    add(cad, "noaudio" + unheard)
    add(cad, done)
    add(cad, cant)
    add(cad, failed)
    add(cad, unclear, text="")
    with cad.store.tx() as db:
        db.execute("UPDATE radio_traffic SET status = 'error' WHERE id = ?", (failed,))
        db.execute("UPDATE radio_traffic SET status = 'unclear', unclear_text = 'sample words' WHERE id = ?", (unclear,))
    cad.stt_fix.save(done, {"corrected": "Engine 97"})
    cad.stt_fix.save(cant, {"cant": True})
    # channels outside the queue
    for i, t in enumerate(ids("random", 2, "other")):
        add(cad, t, channel="FG1", talkgroup=None, system="analog")
    assert set(offered(cad)) == {good, unclear}
    assert {c["traffic_id"]: c["prefill"]["text"] for c in cad.stt_fix.queue({})["clips"]}[unclear] == "sample words"


def test_channels_in_turn_and_counts(cad):
    a, b, c = ids("random", 3)
    add(cad, a)
    add(cad, b, channel="South 2", talkgroup=None, system="analog")
    add(cad, c, channel="HPN Tower", talkgroup=None, system="airband", service="air")
    out = cad.stt_fix.queue({})
    assert [x["key"] for x in out["channels"]] == ["tg:307", "South 2", "HPN Tower"]
    assert {x["key"]: x["traffic_id"] for x in out["clips"]} == {"tg:307": a, "South 2": b, "HPN Tower": c}
    cad.stt_fix.save(a, {"corrected": "Engine 97", "queue": True})
    assert {x["key"]: (x["done"], x["target"]) for x in cad.stt_fix.queue({})["channels"]}["tg:307"] == (1, 75)


def test_a_channel_at_its_target_is_left_out(cad, monkeypatch):
    monkeypatch.setattr(sttfix, "QUEUE_TARGET", 1)
    a, b, c = ids("random", 3)
    for t in (a, b, c):
        add(cad, t)
    assert len(offered(cad)) == 1                        # never more than are still wanted
    cad.stt_fix.save(a, {"corrected": "Engine 97", "queue": True})
    assert offered(cad) == []


def test_random_half_is_stable_and_the_other_only_when_likely_wrong(cad):
    rnd = ids("random", 12)
    plain, differs, mism, runs_differ, same = ids("checked", 5)
    for t in rnd:
        add(cad, t)
    for t in (plain, mism, runs_differ, same):
        add(cad, t)
    add(cad, differs, alt_text="engine 98 on scene sample road", alt_model="m2")
    cad.stt_runs = sttruns.Runs(":memory:")
    cad.stt_runs.add(mism, "aws", text="x", done_at=cad.store.clock(), check=type("C", (), {
        "result": "time_mismatch", "said": "0100", "off_min": 5, "conf": 1.0, "text": "", "rule": "r", "flag": ""})())
    cad.stt_runs.add(runs_differ, "aws", text="engine 97 on scene", model="a")
    cad.stt_runs.add(runs_differ, "gpu-worker", text="engine 91 on scene", model="b")
    cad.stt_runs.add(same, "aws", text="Engine 97, on scene.", model="a")
    cad.stt_runs.add(same, "gpu-worker", text="engine 97 on scene", model="b")

    clips = cad.stt_fix.queue({})["clips"]
    picks = [c["pick"] for c in clips]
    assert picks[:6] == ["random", "checked"] * 3                  # half and half while there are both
    assert {c["traffic_id"] for c in clips if c["pick"] == "checked"} == {differs, mism, runs_differ}
    assert plain not in offered(cad) and same not in offered(cad)
    first = [c["traffic_id"] for c in clips if c["pick"] == "random"]
    assert offered(cad) == [c["traffic_id"] for c in clips]        # asked again: no reshuffle
    add(cad, ids("random", 1, "new")[0])
    again = [c["traffic_id"] for c in cad.stt_fix.queue({})["clips"] if c["pick"] == "random"]
    assert [t for t in again if t in first] == [t for t in first if t in again]     # a new clip moves none past another


def test_skip_is_offered_again_later(cad):
    a, b = ids("random", 2)
    add(cad, a)
    add(cad, b)
    first = offered(cad)
    assert offered(cad, skip=[first[0]]) == first[1:]
    assert offered(cad) == first


def test_each_action(cad):
    said = []
    cad.tests.said = lambda tid, text: said.append(tid)
    a, b, c = ids("random", 2) + ids("checked", 1)
    for t in (a, b, c):
        add(cad, t)
    before = cad.store.q("SELECT * FROM radio_traffic ORDER BY id")
    cad.stt_fix.save(a, {"corrected": "Engine 97 on scene, Sample Road", "reference": True, "queue": True,
                         "operator": "JD", "based_on": "aws-transcribe"})
    cad.stt_fix.save(b, {"corrected": "engine 97 on scene sample road", "reference": True, "queue": True})
    cad.stt_fix.save(c, {"cant": True, "operator": "JD"})
    assert said == [] and cad.store.q("SELECT * FROM radio_traffic ORDER BY id") == before
    marks = {r["traffic_id"]: (r["pick"], r["verdict"]) for r in cad.store.q("SELECT * FROM stt_queue")}
    assert marks == {a: ("random", "saved"), b: ("random", "asis"), c: ("checked", "cant")}
    assert cad.stt_fix.get(c)["correction"] is None and offered(cad) == []
    lines = [json.loads(x) for x in cad.stt_fix.export_jsonl({})[0].decode().splitlines()]
    assert {x["clip_id"]: (x["pick"], x["split"]) for x in lines} == {t: ("random", sttfix.split_of(t)) for t in (a, b)}
    for body in ({"corrected": "again", "queue": True}, {"cant": True}):
        with pytest.raises(CadError, match="already corrected"):
            cad.stt_fix.save(a, body)
    blob = json.dumps(cad.settings.audit_log(sttfix.SECTION)).lower()
    assert "cant_tell" in blob and "engine" not in blob and "sample" not in blob
    cad.stt_fix.save(a, {"delete": True})
    assert offered(cad) == [a]                                  # deleted: back in the queue
    with cad.store.tx() as db:                                  # a mark goes with its transmission
        db.execute("DELETE FROM radio_traffic WHERE id = ?", (c,))
    assert {r["traffic_id"] for r in cad.store.q("SELECT traffic_id FROM stt_queue")} == {b}


def test_split_is_stable_and_about_half():
    got = [sttfix.split_of(f"clip-{i}") for i in range(2000)]
    assert got == [sttfix.split_of(f"clip-{i}") for i in range(2000)]
    assert 900 < got.count("test") < 1100 and set(got) == {"test", "train"}
    assert [sttfix.split_of(f"clip-{i}") for i in (1, 3)] == ["train", "test"]                # pinned: never changes


def test_police_only_behind_a_sign_in(cad):
    p, tac = ids("random", 2, "p")
    for t, tg in ((p, 9211), (tac, 9212)):
        add(cad, t, channel="PD", talkgroup=tg, system="mrrs", service="police")
    out = cad.stt_fix.queue({})
    assert out["clips"] == [] and "PD Dispatch" not in json.dumps(out)
    with pytest.raises(CadError):
        cad.stt_fix.save(p, {"cant": True})
    with sourcekeys.request_context(Identity(email=CASEY)):
        out = cad.stt_fix.queue({})
        assert [c["traffic_id"] for c in out["clips"]] == [p] and out["channels"][-1]["label"] == "PD Dispatch"
        cad.stt_fix.save(p, {"corrected": "Car 12 at Sample Road", "queue": True})
        assert cad.stt_fix.queue({})["channels"][-1]["done"] == 1
    assert "PD Dispatch" not in json.dumps(cad.stt_fix.queue({}))


def test_the_api_is_for_admins(cad):
    people(cad)
    api = CadApi(cad)
    assert "/api/cad/stt/queue" in ADMIN_READS
    a = ids("random", 1)[0]
    add(cad, a)
    status, body, *_ = api.get("/api/cad/stt/queue", "skip=", Identity(email=JORDAN))
    assert status == 403 and a.encode() not in body
    status, body, *_ = api.get("/api/cad/stt/queue", "skip=", Identity(email=CASEY))
    assert status == 200 and [c["traffic_id"] for c in json.loads(body)["clips"]] == [a]


def test_every_turn_of_one_call_is_on_the_same_side_of_the_split():
    from sizeup.cad.sttfix import split_of
    calls = [f"307-17988276{n:02d}.886_476112500.1-call_{n}" for n in range(40)]
    assert all(len({split_of(c), *(split_of(f"{c}-t{i}") for i in range(12))}) == 1 for c in calls)
    assert {split_of(c) for c in calls} == {"test", "train"}
