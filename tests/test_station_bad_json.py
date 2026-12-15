"""A batch the hub could not read (400 bad_json: the body was damaged on the way) is sent again whole once, at once, before
it is split (never a wait: the lane, new pages too, is behind it), and an event quarantined as bad_json (a recording
too) is sent again on the quarantine's slow schedule, never stranded
(sizeup/cloud/station.py _bad_json, sizeup/cloud/outbox.py RESEND_REASONS, #1110). A 408 (a body cut short, #1111) is
retried unchanged. Invented calls only."""

from __future__ import annotations

import base64
import json
import time
from collections import Counter

import pytest

from sizeup.cloud import outbox as outbox_mod
from sizeup.cloud import station as station_mod
from sizeup.cloud.client import Backoff, HubError, dumps
from tests.test_cloud import HubRun, all_traffic, hub_cfg
from tests.test_outbox_poison import T, FakeHub, alerts, link, page, traffic  # noqa: F401 (link: the fixture)

BAD_JSON = {"error": "bad request: not JSON (JSONDecodeError)", "reason": "bad_json"}


class Damaging(FakeHub):
    """FakeHub, and: the next `cut` posts arrive damaged (400 bad_json), a batch holding a `damaged` id always does
    (`everything`: every post, an empty one too), and the next `r408` posts are cut short (408 incomplete_body). `sent`:
    each post's seqs."""

    def __init__(self, damaged=(), cut=0, r408=0, everything=False, **kw):
        super().__init__(**kw)
        self.damaged, self.cut, self.r408, self.everything = set(damaged), cut, r408, everything
        self.sent: list[list[int]] = []
        self.audio: dict[str, bytes | None] = {}
        self.on_bad = None                  # called on each bad_json answer (a new event queued meanwhile)

    def request(self, method, path, body=None, timeout=None, **kw):
        evs = body["events"]
        self.sent.append([e["seq"] for e in evs])
        if self.r408:
            self.r408 -= 1
            self.posts += 1
            raise HubError("hub said 408: incomplete_body", 408, None, "", {"error": "incomplete_body"})
        if self.cut or self.everything or any(e["data"].get("id") in self.damaged for e in evs):
            self.cut = max(0, self.cut - 1)
            self.posts += 1
            if self.on_bad is not None:
                self.on_bad()
            raise HubError(f"hub said 400: {BAD_JSON['error']}", 400, None, "bad_json", dict(BAD_JSON))
        r = super().request(method, path, body, timeout, **kw)
        for e in evs:
            self.audio[e["data"].get("id")] = e["audio"]
        return r


def run(link, hub, now=None, steps=400) -> list[float]:
    """_forward_once until nothing waits, never sleeping: the waits it asked for (0: went on at once)."""
    backoff = Backoff(jitter=lambda a, b: 1.0)
    waits = []
    for _ in range(steps):
        w = link._forward_once(hub, backoff, now)
        if w is None:
            return waits
        waits.append(w)
    raise AssertionError(f"never drained: {waits[-10:]}")


# -- a damaged body: the whole batch again ---------------------------------------------------------------------------


class RealHub:
    """The station's posts into a real hub's events route (Hub._events), as the bytes the station's client sends:
    the next `cut` arrive cut in half (the hub answers 400 bad_json), and the next `lose` answers are lost after the hub
    applied the batch (a connection dropped on the way back)."""

    def __init__(self, h, cut=0, lose=0):
        self.h, self.cut, self.lose = h, cut, lose
        self.posts = 0
        self.sent: list[list[int]] = []

    def __call__(self, timeout):
        return self

    def close(self):
        pass

    def request(self, method, path, body=None, timeout=None, **kw):
        assert (method, path) == ("POST", "/api/station/events")
        self.posts += 1
        self.sent.append([e["seq"] for e in body["events"]])
        raw = dumps(body)
        if self.cut:
            self.cut -= 1
            raw = raw[:len(raw) // 2]
        code, out, _ = self.h._events(raw)
        doc = json.loads(out)
        if code != 200:
            raise HubError(f"hub said {code}: {doc.get('error')}", code, None, str(doc.get("reason") or ""), doc)
        if self.lose:
            self.lose -= 1
            raise HubError("hub closed the connection: Remote end closed connection without response")
        return doc


def test_a_body_damaged_on_the_way_is_sent_again_whole_and_every_event_lands_once(link, tmp_path):
    hub = HubRun(hub_cfg(tmp_path))
    try:
        now = time.time()
        ids = [traffic(k, now)["id"] for k in range(12)]
        for k in range(12):
            link.outbox.add("traffic", traffic(k, now), b"RIFF" + bytes(400))
        rh = RealHub(hub.app.hub, cut=1)
        waits = run(link, rh)
        assert waits == [0.0, 0.0]                                         # never a wait
        assert rh.sent[0] == rh.sent[1] and len(rh.sent) == 2              # whole, unchanged, never split
        got = Counter(t["id"] for t in all_traffic(hub.app.state()))
        assert set(ids) <= set(got) and all(got[i] == 1 for i in ids)      # every one, once
        assert all(hub.app.has_clip(i) for i in ids)
        assert link.outbox.pending()[0] == 0 and link.outbox.summary()["n"] == 0
        assert link._resend is None and link._isolate is None
        assert any("could not read 12 event(s)" in s for s in link.logs_said)
        assert any("took the 12 event(s) it could not read" in s for s in link.logs_said)
        # The hub applied a batch but its answer was lost on the way back: the station sends it again, the hub skips
        # what it has (its cursor), nothing twice.
        more = [traffic(k, now)["id"] for k in range(12, 18)]
        for k in range(12, 18):
            link.outbox.add("traffic", traffic(k, now), None)
        rh.lose = 1
        run(link, rh)
        got = Counter(t["id"] for t in all_traffic(hub.app.state()))
        assert all(got[i] == 1 for i in ids + more)
        assert rh.sent[-1] == rh.sent[-2] and link.outbox.pending()[0] == 0
    finally:
        hub.close()


def test_repeated_bad_json_is_sent_whole_once_then_split_and_the_innocent_events_land(link):
    ids = [traffic(k)["id"] for k in range(20)]
    for k in range(20):
        link.outbox.add("traffic", traffic(k), b"RIFF" + bytes(300))
    hub = Damaging(damaged={ids[7]})
    waits = run(link, hub, now=T)
    assert set(waits) == {0.0}                                         # never a wait
    assert hub.sent[0] == hub.sent[1] and len(hub.sent[0]) == 20       # the whole batch again, once
    assert hub.sent[2] != hub.sent[0]                                  # then split
    assert hub.got == ids[:7] + ids[8:]                                # the innocent ones, in order
    assert len(hub.sent) < 2 + 20                                      # split in halves, not one post per event
    q = link.outbox.summary()
    row = q["rows"][0]
    assert (q["n"], row["kind"], row["reason"], row["critical"]) == (1, "traffic", "bad_json", True)
    assert row["next_at"] == T + outbox_mod.RETRY_S[0] and row["state"] == "held"
    assert sum("could not read 20 event(s) (400 bad_json" in s for s in link.logs_said) == 1
    assert any("still could not read 20 event(s) after 1 resend(s)" in s for s in link.logs_said)
    assert any("could not read a traffic" in s and "sent again in 10 min" in s for s in link.logs_said)
    assert not any("CRITICAL" in s for s in link.logs_said)            # a recording sent again later: not critical yet


def test_one_event_alone_is_never_resent_whole_it_goes_to_the_quarantine_at_once(link):
    link.outbox.add("traffic", traffic(0), None)
    hub = Damaging(damaged={traffic(0)["id"]})
    assert set(run(link, hub, now=T)) == {0.0}
    assert hub.sent == [[1], []]                                       # its post, then the empty probe: no resend
    assert link.outbox.summary()["rows"][0]["reason"] == "bad_json"


def test_a_page_queued_during_a_bad_json_episode_and_beside_a_requeued_copy_goes_with_no_wait(link):
    """The lane is never held: no wait > 0 in a bad_json episode, nor when a quarantined copy is refused again."""
    for k in range(5):
        link.outbox.add("traffic", traffic(k), None)
    hub = Damaging(damaged={traffic(2)["id"]})
    queued = []

    def a_page_comes():
        if not queued:
            queued.append(link.outbox.add("page", page(9), None))
    hub.on_bad = a_page_comes
    waits = run(link, hub, now=T)
    assert set(waits) == {0.0} and queued
    assert hub.got == [traffic(k)["id"] for k in (0, 1, 3, 4)] + [page(9)["id"]]
    # Its copy goes again beside a new page: refused again, the page acked, no wait, no whole resend (a qid row).
    link.outbox.add("page", page(10), None)
    n = len(hub.sent)
    waits = run(link, hub, now=T + 601)
    assert set(waits) == {0.0}
    assert hub.got[-1] == page(10)["id"] and link.outbox.pending()[0] == 0
    assert hub.sent[n][-1] != hub.sent[n + 1][-1] or len(hub.sent[n + 1]) < len(hub.sent[n])     # split at once
    row = link.outbox.summary()["rows"][0]
    assert (row["reason"], row["tries"], row["state"]) == ("bad_json", 2, "held")


def test_a_quarantined_bad_json_recording_is_sent_again_later_and_lands_with_its_clip(link):
    clip = b"RIFF" + bytes(2000)
    link.outbox.add("traffic", traffic(0), None)
    link.outbox.add("traffic", traffic(1), clip)
    link.outbox.add("traffic", traffic(2), None)
    hub = Damaging(damaged={traffic(1)["id"]})
    run(link, hub, now=T)
    assert hub.got == [traffic(0)["id"], traffic(2)["id"]]
    assert link.outbox.summary()["critical"] == 1
    assert run(link, hub, now=T + 599) == [] and hub.got[-1] == traffic(2)["id"]       # not before its time
    # The way to the hub is fine again: the next try takes it, its clip with it, and nothing is left.
    hub.damaged.clear()
    run(link, hub, now=T + 601)
    assert hub.got == [traffic(0)["id"], traffic(2)["id"], traffic(1)["id"]]
    assert hub.audio[traffic(1)["id"]] is not None
    assert base64.b64decode(hub.audio[traffic(1)["id"]]) == clip
    assert link.outbox.summary()["n"] == 0 and link.outbox.pending()[0] == 0
    assert any("took the traffic it had refused" in s for s in link.logs_said)


def test_a_quarantined_bad_json_recording_survives_a_restart_and_is_sent_again(tmp_path):
    ob = outbox_mod.Outbox(tmp_path / "o.sqlite")
    ob.add("traffic", traffic(1), b"RIFF" + bytes(100))
    q = ob.quarantine(ob.batch(meta=True)[0], "bad_json", "bad request: not JSON", now=T)
    assert q["critical"] and q["next_at"] == T + outbox_mod.RETRY_S[0]
    ob.close()
    ob = outbox_mod.Outbox(tmp_path / "o.sqlite")
    assert [x["kind"] for x in ob.requeue_due(now=T + 601)] == ["traffic"]
    assert ob.batch(meta=True)[0]["audio"][:4] == b"RIFF"
    ob.close()


# -- 408, and a real refusal: as before -------------------------------------------------------------------------------


def test_a_408_is_retried_unchanged_never_split_nor_quarantined(link):
    for k in range(6):
        link.outbox.add("traffic", traffic(k), None)
    hub = Damaging(r408=3)
    waits = run(link, hub)
    assert waits[:3] == [1.0, 2.0, 4.0] and waits[3:] == [0.0]          # the usual backoff, then it went
    assert hub.sent == [hub.sent[0]] * 4 and len(hub.sent[0]) == 6
    assert hub.got == [traffic(k)["id"] for k in range(6)]
    assert link.outbox.summary()["n"] == 0 and link._isolate is None and link._resend is None
    assert not any("could not read" in s for s in link.logs_said)


def test_a_408_between_bad_json_resends_keeps_the_same_batch(link):
    for k in range(4):
        link.outbox.add("traffic", traffic(k), None)
    hub = Damaging(cut=1)
    backoff = Backoff(jitter=lambda a, b: 1.0)
    assert link._forward_once(hub, backoff) == 0.0
    link.outbox.add("traffic", traffic(4), None)                        # came meanwhile: not in the resent batch
    hub.r408 = 1
    assert link._forward_once(hub, backoff) == 1.0
    assert link._forward_once(hub, backoff) == 0.0
    assert hub.sent[0] == hub.sent[1] == hub.sent[2] and len(hub.sent[0]) == 4
    run(link, hub)
    assert hub.got == [traffic(k)["id"] for k in range(5)]


@pytest.mark.parametrize("doc", [{"error": "bad request: {epoch, events: [...]}", "reason": "bad_batch"},
                                 {"error": "bad request: invalid literal"}])
def test_a_real_validation_400_is_split_at_once_and_a_recording_is_kept_not_sent_again(link, doc):
    class Refusing(FakeHub):
        def request(self, method, path, body=None, timeout=None, **kw):
            if any(e["data"].get("id") == traffic(3)["id"] for e in body["events"]):
                self.posts += 1
                raise HubError("hub said 400: " + doc["error"], 400, None, doc.get("reason", ""), dict(doc))
            return super().request(method, path, body, timeout, **kw)
    for k in range(8):
        link.outbox.add("traffic", traffic(k), None)
    hub = Refusing()
    assert set(run(link, hub, now=T)) == {0.0}                          # no resend wait: split at once
    assert hub.got == [traffic(k)["id"] for k in range(8) if k != 3]
    row = link.outbox.summary()["rows"][0]
    assert row["reason"] == doc.get("reason", "http_400") and not row["critical"] and row["next_at"] is None
    assert link.outbox.requeue_due(now=T + 10 * 24 * 3600) == []        # never sent again
    assert not any("could not read" in s for s in link.logs_said)


# -- never a loop ---------------------------------------------------------------------------------------------------


def test_an_event_the_hub_never_reads_is_tried_a_bounded_number_of_times_then_stuck(link):
    link.outbox.add("traffic", traffic(0), None)
    link.outbox.add("traffic", traffic(1), b"RIFF" + bytes(100))
    hub = Damaging(damaged={traffic(1)["id"]})
    t = T
    for _ in range(40):                                                 # far past CRITICAL_TRIES and CRITICAL_FOR_S
        run(link, hub, now=t, steps=50)
        t += 3 * 3600
    q = link.outbox.summary()
    row = q["rows"][0]
    assert row["state"] == "stuck" and row["next_at"] is None and row["tries"] <= outbox_mod.CRITICAL_TRIES + 1
    assert link.outbox.pending()[0] == 0 and hub.got == [traffic(0)["id"]]
    posts = hub.posts
    assert run(link, hub, now=t + 30 * 24 * 3600) == [] and hub.posts == posts       # never sent again
    assert any("CRITICAL" in s and "not sent again" in s for s in link.logs_said)
    # each try: the copy alone (never resent whole), then the probe: a handful of posts, never unbounded
    assert posts <= (outbox_mod.CRITICAL_TRIES + 1) * 3 + 10


def test_a_hub_that_reads_nothing_holds_every_event_never_quarantines_them(link):
    for k in range(3):
        link.outbox.add("traffic", traffic(k), None)
    hub, backoff = Damaging(everything=True), Backoff(jitter=lambda a, b: 1.0)
    waits = [link._forward_once(hub, backoff) for _ in range(15)]
    assert all(w > 0 for w in waits[-5:])
    assert link.outbox.pending()[0] == 3 and link.outbox.summary()["n"] == 0
    assert sum("refuses even an empty batch" in s for s in link.logs_said) == 1
    hub.everything = False
    assert set(run(link, hub)) <= {0.0}
    assert hub.got == [traffic(k)["id"] for k in range(3)]


def test_a_page_refused_as_bad_json_is_still_critical(tmp_path):
    ob = outbox_mod.Outbox(tmp_path / "o.sqlite")
    ob.add("page", page(1), None)
    q = ob.quarantine(ob.batch(meta=True)[0], "bad_json", "x", now=T)
    assert q["critical"] and q["next_at"] == T + outbox_mod.RETRY_S[0]
    ob.close()


# -- Health, and the bound ------------------------------------------------------------------------------------------


def test_a_recording_being_sent_again_is_a_warning_with_its_next_try_and_critical_only_once_stuck(link):
    link.outbox.add("traffic", traffic(0), None)
    link.outbox.add("traffic", traffic(1), None)
    hub = Damaging(damaged={traffic(1)["id"]})
    run(link, hub, now=T)
    a = alerts(link)
    assert "rejected:traffic" not in a
    w = a["rejected_minor:traffic"]
    assert w["severity"] == "warning" and "1 sent again" in w["text"] and "bad_json" in w["text"]
    assert "next try" in w["text"]
    t = T
    for _ in range(40):
        t += 3 * 3600
        run(link, hub, now=t, steps=50)
    a = alerts(link, dt=t - T)
    assert a["rejected:traffic"]["severity"] == "critical" and a["rejected:traffic"]["dismiss"] == "traffic"
    assert "1 stuck" in a["rejected:traffic"]["text"] and "rejected_minor:traffic" not in a
    # A page refused as bad_json: critical while it is sent again, as any page.
    link.outbox.add("page", page(5), None)
    hub.damaged.add(page(5)["id"])
    run(link, hub, now=t)
    assert alerts(link, dt=t - T)["rejected:page"]["severity"] == "critical"


def test_bad_json_rows_being_sent_again_are_capped_and_the_quarantine_stays_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(outbox_mod, "RESEND_HELD", 3)
    monkeypatch.setattr(outbox_mod, "QUARANTINE_ROWS", 6)
    said = []
    ob = outbox_mod.Outbox(tmp_path / "o.sqlite", log=said.append)
    ob.add("page", page(0), None)
    for k in range(1, 12):
        ob.add("traffic", traffic(k), None)
    for row in ob.batch(meta=True):
        ob.quarantine(row, "bad_json", "bad request: not JSON", now=T)
    s = ob.summary(limit=50)
    held = [r for r in s["rows"] if r["kind"] == "traffic" and r["state"] == "held"]
    assert len(held) == 3 and all(r["next_at"] for r in held)          # the newest 3 still sent again
    assert s["n"] <= 6 and s["kinds"]["page"]["critical"] == 1         # bounded; the page never goes
    assert ob.resend_capped == 8 and any("stuck" in x for x in said)
    assert [x["kind"] for x in ob.requeue_due(now=T + 601)].count("traffic") == 3
    ob.close()


class Quoting(Damaging):
    """Refuses a batch holding a `damaged` id with a 422 whose error text quotes a field of the event (#921)."""

    def __init__(self, reason="invalid_field", **kw):
        super().__init__(**kw)
        self.why = reason

    def request(self, method, path, body=None, timeout=None, **kw):
        evs = body["events"]
        if any(e["data"].get("id") in self.damaged for e in evs):
            self.sent.append([e["seq"] for e in evs])
            self.posts += 1
            doc = {"error": "field caller = QUOTED-FIELD-VALUE is not allowed", "reason": self.why}
            raise HubError(f"hub said 422: {doc['error']}", 422, None, self.why, doc)
        return super().request(method, path, body, timeout, **kw)


@pytest.mark.parametrize("reason, said", [("invalid_field", "invalid_field"),
                                          ("caller QUOTED-FIELD-VALUE", "refused")])
def test_a_refused_event_is_logged_by_its_type_and_code_never_the_hubs_error_text(link, reason, said):
    """(#921) The hub's refusal text may quote a field of the event: the log says the type and a code only (a reason
    that is not a code is said as "refused"); the quarantine keeps the error for the station's own view."""
    ids = [traffic(k)["id"] for k in range(4)]
    for k in range(4):
        link.outbox.add("traffic", traffic(k), None)
    hub = Quoting(reason=reason, damaged={ids[2]})
    run(link, hub, now=T)
    assert hub.got == ids[:2] + ids[3:]                                # the others land
    assert link.outbox.summary()["n"] == 1                             # the refused one is quarantined
    assert not any("QUOTED-FIELD-VALUE" in s for s in link.logs_said), link.logs_said
    assert any("refused a traffic" in s and f"({said})" in s for s in link.logs_said), link.logs_said
