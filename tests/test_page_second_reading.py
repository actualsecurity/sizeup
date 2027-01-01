"""Two readings of one of our pages (sizeup/cloud/secondread.py, sizeup/pagepick.py): the channel's engine first, as
ever; the other one (Amazon Transcribe, else a GPU worker or the station) beside it; the better reading by evidence,
through the re-read path. Invented streets, numbers and times; fakes on 127.0.0.1 only."""

from __future__ import annotations

import base64
import json
import time

import numpy as np
import pytest

from sizeup import pagepick, sttpool
from sizeup.cad.dispatcher import wav_bytes
from sizeup.radio.page import Page
from sizeup.radio.tones import ToneEvent
from sizeup.sources.runner import SourceRunner
from tests.fake_feed import FakeFeed
from tests.fake_transcribe import FakeTranscribe
from tests.test_app import wait
from tests.test_channels import aws_cfg, fake_aws, hub_post  # noqa: F401 (fake_aws: a fixture)
from tests.test_cloud import HubRun, hub_cfg
from tests.test_stt_pool import LONG_POLL_S, FakeWorker, send, voice

OURS = "Port Chester FD"
WRONG = "Port Chester Fire Department, respond to 419 Sample Road for an activated fire alarm. Time out 1431."
RIGHT = "Port Chester Fire Department, respond to 412 Sample Road for an activated fire alarm. Time out 1431."
NOWHERE = "Port Chester Fire Department, respond to 9 Nowhere Lane for an activated fire alarm. Time out 1431."
LOOP = " ".join(["on the road"] * 30)
PLACES = {"412 sample road": 0.9, "419 sample road": 0.85, "88 specimen street": 0.95}   # the streets the map has


def fake_geocode(d, towns=()):
    conf = PLACES.get((d.location or "").lower())
    label = f"{d.location.title()}, Port Chester" if d.location else ""
    if not d.location:
        return None
    return {"lat": 41.0 + len(label) / 1000, "lon": -73.6, "label": label, "kind": "address", "town": "Port Chester",
            "confidence": conf or 0.3, "confirmed": conf is not None, "alts": []}


class Hub:
    def __init__(self, tmp_path, monkeypatch, said: str, setup=None, **kw):
        self.fake = FakeTranscribe(phrases={500: said.rstrip(".")})
        self.cfg = hub_cfg(tmp_path, **aws_cfg(self.fake, **kw))
        self.mp, self.seq, self.run = monkeypatch, 0, HubRun(self.cfg)
        self._patch()

    def _patch(self):
        self.mp.setattr(self.app.store, "geocode", fake_geocode)
        self.mp.setattr(self.app.store, "_geo_tones", True)

    @property
    def app(self):
        return self.run.app

    def restart(self):
        self.run.close()
        self.run = HubRun(self.cfg)
        self._patch()

    def event(self, kind, data, audio=None):
        self.seq += 1
        ev = {"seq": self.seq, "at": time.time(), "type": kind, "data": data}
        if audio is not None:
            ev["audio"] = base64.b64encode(audio).decode()
        send(self.run, ev)

    def page(self, pid="pg1", stt="", names=(OURS,), **kw):
        now = time.time()
        p = Page(pid, "South 2", 470.2, now - 4, now, "page", [ToneEvent("two_tone", 349.1, 311.1, 0, 4, names)], 0.0,
                 None, 25.0, "remote" if stt == "aws" else "pending", "")
        p.stt = stt
        self.doc = self.app._page_doc(p)
        self.event("page", self.doc, wav_bytes((voice(3.0)[::2] * 32767).astype(np.int16), 8000))

    def whisper(self, text, status="done"):
        self.event("page_text", dict(self.doc, raw=text, status=status, model="ggml-small.en.bin"))

    def the_page(self, pid="pg1"):
        return next(p for p in self.app.pages if p.id == pid)

    def cards(self):
        return [i for i in self.app.cad.store.q("SELECT * FROM incidents ORDER BY id") if i["status"] != "dismissed"]

    def row(self, pid="pg1"):
        return self.app.cad.store.one("SELECT text, stt_route FROM radio_traffic WHERE id = ?", (pid,)) or {}

    def second_in(self, pid="pg1"):
        return wait(lambda: (getattr(self.the_page(pid), "second", None) or {}).get("second") is not None, 20)

    def settled(self, pid="pg1"):
        return wait(lambda: (getattr(self.the_page(pid), "second", None) or {}).get("done"), 20) and \
            wait(lambda: any(r["role"] == "second" for r in self.app.stt_runs.of(pid)), 10)

    def county(self, location, eid="A1", closed=False):
        feed = FakeFeed()
        runner = SourceRunner([feed], lambda k, d: self.app.cad.sources.apply(k, d), log=lambda m: None)
        now = time.time()
        for times in [{"dispatched": now - 30}] + ([{"dispatched": now - 30, "in_service": now + 60}] if closed else []):
            feed.put(eid, type="ALARM/COMM", location=location, units=("E60",), times=times)
            for r in runner.runs:
                runner.step(r)
            if not closed or "in_service" not in times:
                iid = self.app.cad.store.one("SELECT incident_id FROM source_reports WHERE source = 'county' AND ref = ?",
                                             (eid,))["incident_id"]
        if closed:
            with self.app.cad.store.tx() as db:
                db.execute("UPDATE incidents SET status = 'closed', closed_at = ? WHERE id = ?", (now + 90, iid))
        return iid

    def close(self):
        self.run.close()
        self.fake.close()


@pytest.fixture
def hubs(tmp_path, monkeypatch, fake_aws):
    made = []

    def make(said=RIGHT, **kw):
        made.append(Hub(tmp_path, monkeypatch, said, **kw))
        return made[-1]
    yield make
    for h in made:
        h.close()


# -- the rules on their own ------------------------------------------------------------------------------------------


def _r(engine, location="412 sample road", sure=True, county=False, typed=True, usable=True):
    geo = {"label": location.title(), "confirmed": sure} if location else None
    return pagepick.Reading(engine, usable, location, geo, county, typed)


def test_the_better_reading_is_chosen_by_evidence_not_by_engine():
    gpu, aws = _r("gpu-worker"), _r("aws", "419 sample road", sure=False)
    assert pagepick.choose(gpu, aws).second is False                                  # a confirmed place wins
    assert pagepick.choose(aws, gpu).second is True
    c = pagepick.choose(_r("aws"), _r("gpu-worker", "88 specimen street", county=True))
    assert (c.second, c.outcome, c.on) == (True, "used", "county")                    # the county call agrees
    c = pagepick.choose(_r("aws", "sample road", sure=False), _r("gpu-worker", "419 sample road", sure=False))
    assert (c.second, c.on) == (True, "heard")                                        # number and street heard
    c = pagepick.choose(_r("gpu-worker", usable=False), _r("aws"))
    assert (c.second, c.on) == (True, "unclear")
    assert pagepick.choose(_r("aws"), _r("gpu-worker", usable=False)).second is False


def test_a_tie_is_amazon_transcribes_and_two_real_addresses_stay_as_first():
    assert pagepick.choose(_r("gpu-worker"), _r("aws")).second is True
    assert pagepick.choose(_r("aws"), _r("gpu-worker")).second is False
    assert pagepick.choose(_r("gpu-worker"), _r("aws")).outcome == "agree"
    c = pagepick.choose(_r("gpu-worker"), _r("aws", "419 sample road"))
    assert (c.second, c.outcome) == (False, "undecided")
    # (the call type alone never decides between two real addresses)
    assert pagepick.choose(_r("gpu-worker", typed=False), _r("aws", "419 sample road")).outcome == "undecided"


# -- on the hub ------------------------------------------------------------------------------------------------------


def test_the_first_text_is_shown_at_once_and_the_confirmed_second_reading_corrects_the_queued_card(hubs):
    h = hubs()
    h.page()
    assert h.second_in()                                    # AWS was asked with the page, before any first text
    assert h.cards() == []
    h.whisper("Port Chester Fire Department, respond to 412 Sampler Rode for an activated fire alarm.")
    assert h.settled()
    (card,) = h.cards()
    assert card["address"].startswith("412 Sample Rd") and card["lat"] is not None and card["status"] == "queued"
    assert h.the_page().raw.startswith("Port Chester Fire Department, respond to 412 Sample Road")
    assert "2nd reading: AWS used: address confirmed" in h.row()["stt_route"] \
        or h.row()["stt_route"] == "second reading: AWS used: address confirmed"
    runs = h.app.stt_runs.of("pg1")
    assert {r["role"] for r in runs} >= {"text", "second"}
    assert h.app.stt_runs.picks(0) == {"used": 1}
    assert [x["text"] for x in h.the_page().history] == [
        "Port Chester Fire Department, respond to 412 Sampler Rode for an activated fire alarm."]


def test_the_first_text_never_waits_for_the_second(hubs, monkeypatch):
    h = hubs()
    monkeypatch.setattr(h.app.aws, "submit", lambda *a, **k: None)        # AWS never answers
    h.page()
    h.whisper(RIGHT)
    assert wait(lambda: len(h.cards()) == 1, 5) and h.row()["text"] == RIGHT


def test_a_second_reading_after_the_card_was_accepted_leaves_its_address(hubs, monkeypatch):
    h = hubs()
    held = []
    monkeypatch.setattr(h.app.aws, "submit", lambda ch, job, pcm, lane="": held.append(job))
    h.page()
    h.whisper(NOWHERE)
    assert wait(lambda: len(h.cards()) == 1, 5)
    (card,) = h.cards()
    h.app.cad.store.update_incident(card["id"], {"type": "ALARM", "subtype": "COMM"}, log=False)
    with h.app.cad.store.tx() as db:
        db.execute("UPDATE incidents SET status = 'active' WHERE id = ?", (card["id"],))
    h.app._aws_done(held[0], RIGHT, 0.9)
    assert h.settled()
    (after,) = h.cards()
    assert after["address"] == card["address"] and after["lat"] == card["lat"] and h.row()["text"] == RIGHT


def test_the_reading_that_agrees_with_the_county_call_joins_it(hubs, monkeypatch):
    h = hubs()
    held = []
    monkeypatch.setattr(h.app.aws, "submit", lambda ch, job, pcm, lane="": held.append(job))
    call = h.county("412 SAMPLE ROAD")
    h.page()
    h.whisper(NOWHERE)
    assert wait(lambda: len(h.cards()) == 2, 5)
    h.app._aws_done(held[0], RIGHT, 0.9)
    assert h.settled()
    assert [c["id"] for c in h.cards()] == [call]
    assert h.the_page().second["why"] == "AWS used: address confirmed"


def test_a_second_reading_after_the_county_call_closed_joins_it_and_reopens_nothing(hubs, monkeypatch):
    h = hubs()
    held = []
    monkeypatch.setattr(h.app.aws, "submit", lambda ch, job, pcm, lane="": held.append(job))
    call = h.county("412 SAMPLE ROAD", closed=True)
    h.page()
    h.whisper(NOWHERE)
    assert wait(lambda: len(h.cards()) == 2, 5)
    h.app._aws_done(held[0], RIGHT, 0.9)
    assert h.settled()
    assert [(c["id"], c["status"]) for c in h.cards()] == [(call, "closed")]


def test_two_confirmed_addresses_with_nothing_to_decide_keep_the_first_and_show_both(hubs):
    h = hubs(said=RIGHT)
    h.page()
    assert h.second_in()
    h.whisper(WRONG)
    assert h.settled()
    (card,) = h.cards()
    assert card["address"].startswith("419 Sample Rd") and h.the_page().raw == WRONG
    (other,) = json.loads(card["geo_alts"])
    assert other["label"].startswith("412 Sample") and other["second"] is True
    assert h.app.stt_runs.picks(0) == {"undecided": 1}
    # a repeat of the page never takes the mark for an unconfirmed location
    h.app.cad.from_monitor(h.app.store.incidents[-1])
    (again,) = h.cards()
    assert again["address"] == card["address"] and json.loads(again["geo_alts"]) == [other]


def test_a_worse_second_reading_changes_nothing(hubs):
    h = hubs(said=NOWHERE)
    h.page()
    assert h.second_in()
    h.whisper(RIGHT)
    assert h.settled()
    (card,) = h.cards()
    assert card["address"].startswith("412 Sample Rd") and h.the_page().raw == RIGHT
    (other,) = card["geo_alts"] if isinstance(card["geo_alts"], list) else json.loads(card["geo_alts"])
    assert other["label"].startswith("9 Nowhere") and other["lat"] is None and other["second"] is True
    assert h.app.stt_runs.picks(0) == {"kept": 1}


@pytest.mark.parametrize("first", ["", LOOP])
def test_an_unclear_first_reading_takes_the_clean_one_and_makes_the_card(hubs, first):
    h = hubs()
    h.page()
    assert h.second_in()
    h.whisper(first, "done" if first else "no_speech")
    assert h.settled()
    (card,) = h.cards()
    assert card["address"].startswith("412 Sample Rd") and h.the_page().raw == RIGHT + ""
    assert len(h.app.store.incidents) == 1


def test_two_readings_of_a_test_page_are_one_card(hubs):
    said = "Port Chester Fire Department, this is a test of the paging system."
    h = hubs(said=said)
    h.page()
    assert h.second_in()
    h.whisper(said)
    assert h.settled()
    assert len(h.cards()) == 1 and len(h.app.store.incidents) == 1 and h.app.stt_runs.picks(0) == {"agree": 1}


def test_over_the_aws_budget_is_one_reading(hubs, monkeypatch):
    h = hubs()
    monkeypatch.setattr(h.app.aws, "budget_ok", lambda extra=0.0, channel=None: (channel == "South 2", "over"))
    h.page()
    h.whisper(NOWHERE)
    assert wait(lambda: len(h.cards()) == 1, 5)
    time.sleep(0.5)
    assert h.fake.handshakes == 0 and h.the_page().raw == NOWHERE


def test_a_page_not_ours_and_the_setting_off_are_one_engine(hubs):
    h = hubs()
    h.page("other", names=("Neighbor FD",))
    assert hub_post(h.run, "channels", {"action": "set", "key": "South 2", "second": False})[0] == 200
    assert h.app.channel_pref("South 2")["second"] is False
    h.page("off")
    time.sleep(0.5)
    assert h.fake.handshakes == 0 and not getattr(h.the_page("off"), "second", None)
    assert not getattr(h.the_page("other"), "second", None)
    assert hub_post(h.run, "channels", {"action": "set", "key": "South 2", "second": True})[0] == 200
    assert "second" not in h.app.channel_pref("South 2") and "South 2" not in h.app.channel_desired()["prefs"]


def test_the_second_reading_never_queues_ahead_of_the_channels_own(hubs, monkeypatch):
    h = hubs()
    seen = []
    real = h.app.aws.submit
    monkeypatch.setattr(h.app.aws, "submit", lambda ch, job, pcm, lane="": seen.append((ch, lane)) or
                        real(ch, job, pcm, lane=lane))
    h.page()
    assert h.second_in()
    assert seen == [("South 2", "second")] and "South 2" not in h.app.aws._workers


def test_a_hub_restart_between_the_two_asks_again(hubs, monkeypatch):
    h = hubs()
    monkeypatch.setattr(h.app.aws, "submit", lambda *a, **k: None)        # lost with the restart
    h.page()
    h.whisper(NOWHERE)
    assert wait(lambda: len(h.cards()) == 1, 5)
    h.restart()
    assert h.settled()
    (card,) = h.cards()
    assert card["address"].startswith("412 Sample Rd") and h.the_page().raw == RIGHT


def test_amazon_transcribe_first_asks_a_gpu_for_the_second(hubs):
    h = hubs(said=NOWHERE)
    w = None
    try:
        token = h.app.hub.workers.add("gpu-1")
        w = FakeWorker(h.run.url, token, text=RIGHT, wait_s=LONG_POLL_S).start()
        assert wait(lambda: h.app.sttpool.norm_place(3.0)[0], 5)
        h.page(stt="aws")
        assert h.settled()
        (card,) = h.cards()
        assert card["address"].startswith("412 Sample Rd") and h.the_page().raw == RIGHT
        # (the first reading's run is written after its text is on the page, so it can land after the second's)
        def runs():
            return {(r["role"], r["engine"]) for r in h.app.stt_runs.of("pg1")}
        assert wait(lambda: runs() >= {("text", "aws"), ("second", "gpu-worker")}, 10), runs()
    finally:
        if w is not None:
            w.close()


def test_amazon_transcribe_first_and_no_gpu_asks_the_station_after(hubs, monkeypatch):
    h = hubs(said=NOWHERE)
    asked = []
    monkeypatch.setattr(h.app.hub, "remote", lambda fn, *a, **k: asked.append((fn, *a)) or 1)
    monkeypatch.setattr(h.app.hub, "connected", lambda: True)
    h.page(stt="aws")
    assert wait(lambda: ("retranscribe", ["pg1"], True) in asked, 20), asked
    assert len(h.cards()) == 1                             # AWS's text is on it already
    h.event("alt_text", {"id": "pg1", "text": RIGHT, "model": "ggml-small.en.bin"})
    assert h.settled()
    (card,) = h.cards()
    assert card["address"].startswith("412 Sample Rd") and not getattr(h.the_page(), "alt_model", "")


def test_review_a_later_pages_other_address_never_moves_the_first_card(hubs):
    h = hubs(said=RIGHT.replace("412 Sample Road", "88 Specimen Street"))
    assert hub_post(h.run, "channels", {"action": "set", "key": "South 2", "second": False})[0] == 200
    h.page("pg0")
    h.whisper(RIGHT)
    assert wait(lambda: len(h.cards()) == 1, 5)
    assert hub_post(h.run, "channels", {"action": "set", "key": "South 2", "second": True})[0] == 200
    h.page("pg1")
    assert h.second_in()
    h.whisper(RIGHT.replace("412 Sample Road", "88 Specimen Street"))
    assert h.settled()
    card, other = sorted(h.cards(), key=lambda c: c["id"])             # another address: its own call (#1528)
    assert card["address"].startswith("412 Sample Rd") and not card["geo_alts"]
    assert other["address"].startswith("88 Specimen") and "412" not in other["geo_alts"]


@pytest.mark.parametrize("how", ["page_text", "retext"])
def test_review_the_first_reading_arriving_after_it_was_given_up_on_changes_nothing(hubs, how):
    h = hubs()
    h.page()
    assert h.second_in()
    h.app._aws_give_up(h.the_page(), "page", "no text from the station", model="speech-to-text")
    assert h.settled()
    (card,) = h.cards()
    h.app.cad.store.dismiss(card["id"], operator="t", reason="t")
    if how == "page_text":
        h.whisper(WRONG)
    else:
        h.event("retext", {"id": "pg1", "text": WRONG, "status": "done", "model": "m.bin", "confidence": None})
    assert wait(lambda: any(r["role"] == "late" for r in h.app.stt_runs.of("pg1")), 10)
    assert h.cards() == [] and h.the_page().raw == RIGHT


def test_review_the_chosen_readings_type_reaches_an_untyped_card(hubs):
    h = hubs()
    h.page()
    assert h.second_in()
    h.whisper("Port Chester Fire Department, respond to 9 Nowhere Lane.")
    assert h.settled()
    (card,) = h.cards()
    assert card["address"].startswith("412 Sample Rd") and card["type"]


def test_review_an_old_page_from_a_backlog_is_not_read_twice(hubs, monkeypatch):
    h = hubs()
    real = h.app._hub_time
    monkeypatch.setattr(h.app, "_hub_time", lambda t: None if t is None else real(t) - 3600)
    h.page()
    time.sleep(0.5)
    assert h.fake.handshakes == 0 and not getattr(h.the_page(), "second", None)


def test_a_gpu_second_reading_without_the_prompt_says_no_term_list():
    """(#1730) the worker's whisper never got the prompt: the reading is not recorded as made with its terms."""
    from types import SimpleNamespace as NS

    from sizeup.cloud.secondread import SecondReading
    got = []
    me = NS(_second_got=lambda *a: got.append(a), sync=lambda: None)
    for ctx, v in (("none", ""), ("prompt", "fire-1")):
        job = sttpool.Job("P1~2", sttpool.URGENT, "FG1", "page", 4.0, audio=b"", on_done=None, on_fallback=None,
                          prompt="60 Control.", extra={"clip": "P1", "vocab_v": "fire-1"})
        job.worker = "gpu-1"
        SecondReading._second_pool_done(me, job, {"text": "Engine 61 on location.", "context": ctx, "model": "large-v3-turbo-q5_0"})
        assert got[-1][0] == "P1" and got[-1][1] and got[-1][-1] == v, ctx
