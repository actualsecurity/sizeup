"""Two readings of one of our pages: the cases a review added (the county call that is another call, the stranded and
failing second reading, its priority, and a replay of misheard pairs). Invented streets and numbers."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from sizeup import pagepick, sttpool
from sizeup.app import AwsJob
from sizeup.sources.runner import SourceRunner
from sizeup.stt import LIVE
from sizeup.transcribe import ChannelWorker, Job
from tests.fake_feed import FakeFeed
from tests.test_app import wait
from tests.test_channels import fake_aws  # noqa: F401 (a fixture)
from tests.test_page_second_reading import LOOP, NOWHERE, RIGHT, WRONG, hubs  # noqa: F401 (hubs: a fixture)
from tests.test_stt_pool import LONG_POLL_S, FakeWorker


def _county(h, location, typ, eid="E1"):
    feed = FakeFeed()
    runner = SourceRunner([feed], lambda k, d: h.app.cad.sources.apply(k, d), log=lambda m: None)
    feed.put(eid, type=typ, location=location, units=("E60",), times={"dispatched": time.time() - 30})
    for r in runner.runs:
        runner.step(r)
    return h.app.cad.store.one("SELECT incident_id FROM source_reports WHERE source = 'county' AND ref = ?",
                               (eid,))["incident_id"]


def _held(h, monkeypatch):
    held = []
    monkeypatch.setattr(h.app.aws, "submit", lambda ch, job, pcm, lane="": held.append(job))
    return held


def test_another_kind_of_county_call_at_the_misheard_number_decides_nothing(hubs, monkeypatch):
    h = hubs()
    held = _held(h, monkeypatch)
    # PCFD dispatching: in 60 Control dispatching a page close by the only open call is that call's (#1665)
    h.app.cad.auto.set_mode("pcfd", "test")
    other = _county(h, "419 SAMPLE ROAD", "ALS")
    typ = h.app.cad.store.incident(other)["type"]
    assert typ in ("ALS", "BLS"), typ
    h.page()
    h.whisper(RIGHT)                                          # a fire alarm at 412
    assert wait(lambda: len(h.cards()) == 2, 5)
    h.app._aws_done(held[0], WRONG, 0.9)                      # "419", where an ambulance call is open
    assert h.settled()
    mine = next(c for c in h.cards() if c["id"] != other)
    assert mine["address"].startswith("412 Sample Rd") and h.the_page().raw == RIGHT


def test_a_corrected_card_drops_the_wrong_readings_apartment(hubs):
    h = hubs()
    h.page()
    assert h.second_in()
    h.whisper("Port Chester Fire Department, respond to 9 Nowhere Lane apartment 3B for an activated fire alarm.")
    assert h.settled()
    (card,) = h.cards()
    assert card["address"].startswith("412 Sample Rd") and not card["unit"]


def test_the_station_fallback_failing_leaves_no_second_reading_stranded(hubs, monkeypatch):
    h = hubs()
    held = _held(h, monkeypatch)
    monkeypatch.setattr(h.app.hub, "remote", lambda fn, *a, **k: 0)        # the station takes nothing
    monkeypatch.setattr(h.app.hub, "connected", lambda: True)
    w = FakeWorker(h.run.url, h.app.hub.workers.add("gpu-1"), text=RIGHT, wait_s=LONG_POLL_S)
    monkeypatch.setattr(h.app, "_pool_first", lambda *a, **k: False)       # (the first is AWS's, the GPU the second's)
    w.start()
    try:
        assert wait(lambda: h.app.sttpool.norm_place(3.0)[0], 5)
        h.page(stt="aws")
        assert h.second_in() and h.cards() == []
        h.app._aws_failed(held[0], "AWS Transcribe: InternalFailure: x")
        assert h.settled()
        (card,) = h.cards()
        assert card["address"].startswith("412 Sample Rd") and h.the_page().raw == RIGHT
    finally:
        w.close()


def test_a_failing_second_request_never_counts_toward_the_breaker(hubs, monkeypatch):
    h = hubs()
    aws = h.app.aws
    monkeypatch.setattr(aws, "on_fail", lambda *a: None)

    def job(second):
        j = Job("South 2", AwsJob("page", "x", "South 2", second=second), None, submitted=aws.clock())
        j.deadline = aws.clock()
        aws._open.add(j)
        return j

    for _ in range(10):
        aws._timeout(job(True), "AWS timed out")
        ChannelWorker(aws, "South 2")._retry([job(True)], "InternalFailureException", "x")
    assert not aws.recent and aws.failing_since is None and aws.breaker["state"] == "closed"
    aws._timeout(job(False), "AWS timed out")                  # (a page's own reading still counts)
    assert len(aws.recent) == 1


def test_the_gpus_second_reading_is_below_every_pages_first(hubs, monkeypatch):
    h = hubs(said=NOWHERE)
    jobs = []
    monkeypatch.setattr(h.app.sttpool, "norm_place", lambda *a, **k: (True, ""))
    monkeypatch.setattr(h.app.sttpool, "submit", lambda j: jobs.append(j) or True)
    monkeypatch.setattr(h.app, "_pool_first", lambda *a, **k: False)
    _held(h, monkeypatch)
    h.page(stt="aws")
    (j,) = jobs
    assert j.id == "pg1~2nd" and j.cls == LIVE and j.norm and j.gpu_only and not sttpool.priority(j)


def test_a_persons_both_rerun_is_not_taken_for_a_second_reading_nobody_asked_for(hubs):
    h = hubs()
    h.page()
    assert h.second_in()
    h.whisper(RIGHT)
    assert h.settled()
    page = h.the_page()
    page.second.update(done=False, second=None, want="station")        # (wanted, the station never asked)
    assert h.app._second_station_text("pg1", WRONG, "m.bin") is False


def test_an_unclear_first_is_asked_again_when_the_gpus_second_never_comes(hubs, monkeypatch):
    h = hubs()
    jobs, again = [], []
    monkeypatch.setattr(h.app.sttpool, "norm_place", lambda *a, **k: (True, ""))
    monkeypatch.setattr(h.app.sttpool, "submit", lambda j: jobs.append(j) or True)
    monkeypatch.setattr(h.app, "_pool_first", lambda *a, **k: False)
    monkeypatch.setattr(h.app.aws, "submit", lambda ch, job, pcm, lane="": again.append(job))
    monkeypatch.setattr(h.app.sttpool, "has", lambda pid: pid == "pg1")    # (the first is the GPU's)
    h.page()
    assert jobs == [] and again[0].second                                 # (so AWS was the second)
    page = h.the_page()
    page.second.update(want="gpu")
    again.clear()
    h.whisper(LOOP)
    assert again == []                                                     # (the other reading is on its way)
    h.app._second_pool_fell(SimpleNamespace(extra={"clip": "pg1"}), "no worker")
    assert [j.requeue for j in again] == [True]


def test_a_late_first_reading_never_undoes_a_second_with_no_address(hubs):
    said = "Port Chester Fire Department, this is a test of the paging system."
    h = hubs(said=said)
    h.page()
    assert h.second_in()
    h.app._aws_give_up(h.the_page(), "page", "no text from the station", model="speech-to-text")
    assert h.settled()
    h.event("retext", {"id": "pg1", "text": WRONG, "status": "done", "model": "m.bin", "confidence": None})
    assert wait(lambda: any(r["role"] == "late" for r in h.app.stt_runs.of("pg1")), 10)
    assert h.the_page().raw.rstrip(".") == said.rstrip(".")


# -- a replay of misheard pairs ----------------------------------------------------------------------------------------

_MAP = {"412 sample road", "419 sample road", "12 sample road", "88 specimen street", "412 simple road", "sample road"}
_AT = "Port Chester Fire Department, respond to {} for an activated fire alarm. Time out 1431."
# (the address said, what the other engine heard: "" nothing, a whole text in <>)
PAIRS = [
    ("12 Sample Road", "1212 Sample Road"),                 # the number said twice, run together
    ("412 Sample Road", "412 Sampel Road"),                 # the street one letter off
    ("412 Sample Road", "412 Sam Pull Road"),               # words split
    ("412 Sample Road", "Sample Road"),                     # the street only
    ("412 Sample Road", "Sample Road and Specimen Street"),  # cross streets
    ("412 Sample Road", "<%s>" % LOOP),                     # noise: a loop
    ("412 Sample Road", ""),                                # nothing
    ("412 Sample Road", "419 Sample Road"),                 # a digit wrong, on the map too
    ("412 Sample Road", "417 Sample Road"),                 # a digit wrong, not on the map
    ("412 Sample Road", "9 Nowhere Lane"),
    ("412 Sample Road", "<copy that, activated fire alarm>"),
    ("412 Sample Road", "412 Simple Road"),                 # a sound-alike street that exists
    ("88 Specimen Street", "8 Specimen Street"),
    ("88 Specimen Street", "88 Specimens Treat"),
]


def _geocode(d, towns=()):
    if not d.location:
        return None
    return {"lat": 41.0, "lon": -73.6, "label": f"{d.location.title()}, Port Chester", "kind": "address",
            "town": "Port Chester", "confidence": 0.9, "confirmed": d.location.lower() in _MAP, "alts": []}


def test_replay_the_choice_is_never_worse_than_the_first_reading_alone(hubs, monkeypatch):
    h = hubs()
    monkeypatch.setattr(h.app.store, "geocode", _geocode)
    _held(h, monkeypatch)
    h.page()
    page, depts = h.the_page(), ["Port Chester FD"]

    def read(heard, engine):
        text = heard[1:-1] if heard.startswith("<") else _AT.format(heard) if heard else ""
        usable = bool(text) and text != LOOP
        one = {"status": "done" if usable else "no_speech", "text": text if usable else "", "engine": engine}
        return h.app._second_reading_of(page, {"depts": depts}, one)[0]

    n = first_ok = chosen_ok = better = 0
    worse = []
    for truth, heard in PAIRS:
        for a_said, b_said in ((truth, heard), (heard, truth)):
            for e1, e2 in (("gpu-worker", "aws"), ("aws", "gpu-worker")):
                a, b = read(a_said, e1), read(b_said, e2)
                got = b if pagepick.choose(a, b).second else a
                ok = lambda r: r.location.lower() == truth.lower()           # noqa: E731
                n, first_ok, chosen_ok = n + 1, first_ok + ok(a), chosen_ok + ok(got)
                better += ok(got) and not ok(a)
                if ok(a) and not ok(got):
                    worse.append((truth, a_said, b_said, e1))
    print(f"\nreplay: {n} pairings, first alone right {first_ok}, chosen right {chosen_ok}, better {better}")
    assert not worse


# -- the reading not used is still on the card -------------------------------------------------------------------------

NEW = RIGHT.replace("412 Sample Road", "450 Sample Road")       # a right address the map doesn't have yet
BARE = RIGHT.replace("412 Sample Road", "Sample Road")


def _alts(card):
    a = card["geo_alts"] or []
    return [x for x in (a if isinstance(a, list) else json.loads(a)) if x.get("second")]


@pytest.mark.parametrize("first", [NEW, WRONG])
def test_a_right_address_the_map_lacks_is_on_the_card_whichever_reading_wins(hubs, first):
    h = hubs(said=WRONG if first == NEW else NEW)
    h.page()
    assert h.second_in()
    h.whisper(first)
    assert h.settled()
    (card,) = h.cards()
    assert card["address"].startswith("419 Sample Rd") and card["lat"] is not None
    (other,) = _alts(card)
    assert other["label"].startswith("450 Sample") and other["lat"] is None
    h.app.cad.from_monitor(h.app.store.incidents[-1])           # a repeat of the page keeps it
    assert _alts(h.cards()[0]) == [other]


def test_a_street_only_reading_replaced_by_another_street_says_nothing_it_did_not_hear(hubs):
    h = hubs(said=RIGHT.replace("412 Sample Road", "88 Specimen Street"))
    h.page()
    assert h.second_in()
    h.whisper(BARE)                                              # no number: not an address to offer
    assert h.settled()
    assert not _alts(h.cards()[0])


def test_an_accepted_card_offers_the_reading_it_did_not_take(hubs, monkeypatch):
    h = hubs()
    held = _held(h, monkeypatch)
    h.page()
    h.whisper(NEW)
    assert wait(lambda: len(h.cards()) == 1, 5)
    (card,) = h.cards()
    with h.app.cad.store.tx() as db:
        db.execute("UPDATE incidents SET status = 'active', type = 'ALARM', subtype = 'COMM' WHERE id = ?", (card["id"],))
    h.app._aws_done(held[0], RIGHT, 0.9)
    assert h.settled()
    (after,) = h.cards()
    assert after["address"] == card["address"] and [a["label"][:10] for a in _alts(after)] == ["412 Sample"]


def test_an_address_a_person_set_gets_nothing(hubs, monkeypatch):
    h = hubs()
    held = _held(h, monkeypatch)
    h.page()
    h.whisper(NEW)
    assert wait(lambda: len(h.cards()) == 1, 5)
    h.app.cad.sources.mark_manual(h.cards()[0]["id"], ["location"], "t")
    h.app._aws_done(held[0], RIGHT, 0.9)
    assert h.settled()
    assert not h.cards()[0]["geo_alts"]


def test_two_entries_at_most(hubs):
    h = hubs(said=NOWHERE)
    h.page()
    assert h.second_in()
    h.whisper(RIGHT)
    assert h.settled()
    card = h.app.cad.store.incident(h.cards()[0]["id"])
    for n in ("1 Specimen Lane", "2 Specimen Lane"):
        h.app.cad.page_other_address(h.app.cad.store.incident(card["id"]), {"label": n, "lat": None, "lon": None})
    assert [a["label"][:1] for a in _alts(h.cards()[0])] == ["9", "1"]


@pytest.mark.parametrize(("a", "b", "real", "told"), [
    ("412 sample road", "412412 sample road", False, False),      # the number read twice
    ("412 sample road", "412 sampel road", False, False),         # one street, two spellings
    ("412 sample road", "412 sam ple road", False, False),
    ("412 sample road", "412 simple road", True, True),           # two streets the map has
    ("412 sample road", "419 sample road", False, True),
    ("412 sample road", "412 specimen road", False, True),
    ("412 sample road", "412 sample street", False, True),
])
def test_which_differences_a_person_is_told(a, b, real, told):
    def r(loc):
        return pagepick.Reading("aws", True, loc, {"label": loc.title(), "confirmed": real})
    assert pagepick.another_place(r(a), r(b)) is told and pagepick.another_place(r(b), r(a)) is told


def test_the_county_call_that_decided_it_offers_nothing(hubs, monkeypatch):
    h = hubs()
    held = _held(h, monkeypatch)
    call = _county(h, "412 SAMPLE ROAD", "ALARM/COMM")
    h.page()
    h.whisper(NEW)
    assert wait(lambda: len(h.cards()) == 2, 5)
    h.app._aws_done(held[0], RIGHT, 0.9)
    assert h.settled()
    assert [c["id"] for c in h.cards()] == [call] and not h.cards()[0]["geo_alts"]
