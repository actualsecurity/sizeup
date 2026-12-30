"""Possible incoming, phone ringing and incoming pages on the Intel page (#1624, sizeup/intel/prerows.py): rows of the
same list with its filters, counts, paging and Search; each with its page (/cad#prealert/phone|radio/<id>); linked to
the call that followed; signed in only. Invented names, units, addresses and words."""

from __future__ import annotations

import pytest

from sizeup import context_bundle
from sizeup.cad.api import CadApi
from sizeup.intel import prerows
from sizeup.intel.events import KEEP_EVENTS_S
from tests.test_incident_sources import traffic
from tests.test_incoming import Hub
from tests.test_intel_airport_list import atc
from tests.test_intel_page import get, save
from tests.test_roles import CASEY, JORDAN, VAL

PHONE, RADIO = prerows.PHONE, prerows.RADIO


@pytest.fixture
def hub(tmp_path):
    h = Hub(tmp_path)
    h.allow("Jordan", "Val")
    h.cad.comms.context_broadcast = True
    return h


def listing(h, **q):
    return h.cad.intel_admin.listing({k: [str(v)] for k, v in q.items()})


def ids(h, **q):
    return [e["id"] for e in listing(h, **q)["events"]]


def heard(h, tid="a-t0", text="Port Chester, 60 Control"):
    n = traffic(h.cad, tid, text, h.clock(), turn=0)
    assert n is not None
    return n["id"]


def call(h):
    return h.cad.create({"type": "STRU", "address": "12 Example Ave", "emergency": True, "operator": "Casey"})


def three(h):
    """A possible incoming, then a ring, then (later) an incoming page of its own: (incoming id, ring id, page id)."""
    n = heard(h)
    h.clock.t += 600
    h.ring()
    h.clock.t += 600
    h.press(another=True)
    rows = h.rows()
    return n, rows[0]["id"], rows[1]["id"]


def test_the_three_are_rows_in_their_own_id_ranges(hub):
    a = atc(hub.cad, hub.clock)
    hub.clock.t += 5
    n, ring, page = three(hub)
    d = listing(hub)
    assert [e["id"] for e in d["events"]] == [-(PHONE + page), -(PHONE + ring), -(RADIO + n), -a["id"]] and d["total"] == 4
    by = {e["kind"]: e for e in d["events"][1:]}
    assert [(e["kind"], e["pid"], e["label"], e["category"]) for e in d["events"][:3]] == [
        ("phone", page, "Incoming page", "incoming_page"), ("phone", ring, "Phone ringing", "phone_ring"),
        ("radio", n, "Possible incoming", "possible_incoming")]
    assert by["radio"]["level"] == "map" and by["radio"]["held"]["key"] == "card_only" and by["radio"]["n"] == 1
    assert by["phone"]["level"] == "push" and by["phone"]["held"] is None and by["phone"]["source"] == "Station phone"
    assert d["events"][0]["source"] == "Incoming page" and d["events"][0]["page"]["by"].startswith("Jordan")
    assert by["radio"]["source"] == "Fire/EMS 15" and by["radio"]["pack_label"] == "Pre-alert"
    assert all(e["what"] is None and e["votes"] == {} and e["lat"] is None for e in d["events"][:3])
    assert hub.cad.store.q("SELECT COUNT(*) AS n FROM intel_events")[0]["n"] == 0          # no copy of them


def test_a_ring_and_a_press_joined_are_one_row_and_one_page(hub):
    hub.ring()
    hub.clock.t += 10
    hub.press()
    [row] = hub.rows()
    [e] = listing(hub)["events"]
    assert (e["id"], e["kind"], e["pid"], e["label"]) == (-(PHONE + row["id"]), "phone", row["id"], "Phone ringing")
    assert e["page"]["rang"] and e["page"]["by"].startswith("Jordan")        # what the row's title is made from
    b = context_bundle.build(hub.cad, "phone", row["id"])
    assert b["phone"]["rang_at"] == row["at"] and b["phone"]["page"]["by"].startswith("Jordan")


def test_a_test_ring_is_no_row(hub):
    hub.ring(test=True)
    assert ids(hub) == [] and listing(hub)["total"] == 0


def test_filters_counts_facets_search_and_paging(hub):
    n, ring, page = three(hub)
    e = save(hub.cad, first_at=hub.clock() + 1, last_at=hub.clock() + 1)
    mine = [-(PHONE + page), -(PHONE + ring), -(RADIO + n)]
    assert ids(hub) == [e.id, *mine]
    assert ids(hub, category="phone_ring") == [mine[1]] and ids(hub, category="possible_incoming") == [mine[2]]
    assert ids(hub, level="push") == mine[:2] and ids(hub, level="map") == [mine[2]]
    assert ids(hub, held="card_only") == [mine[2]] and ids(hub, source="phone") == [mine[1]]
    assert ids(hub, q="example") == ids(hub, tag="wrong_place") == ids(hub, decided="rules", category="phone_ring") == []
    assert ids(hub, to="2020-01-01") == []
    facets = listing(hub)["facets"]
    assert {c["key"]: c["label"] for c in facets["categories"]}["possible_incoming"] == "Possible incoming"
    assert {s["key"]: s["name"] for s in facets["sources"]}["app"] == "Incoming page"
    assert hub.cad.intel_admin.listing({"map": ["1"]})["unplaced"] == 4

    first = listing(hub, size=2)
    assert first["total"] == 4
    hub.clock.t += 30
    hub.ring()                                                   # raised while paging: on no later page
    second = listing(hub, size=2, page=1, upto=first["upto"], upto_pre=first["upto_pre"])
    assert [x["id"] for x in first["events"] + second["events"]] == [e.id, *mine] and second["total"] == 4

    s = hub.cad.intel_admin.search({})
    assert {x["id"] for x in s["events"]} >= set(mine)
    s = hub.cad.intel_admin.search({"text": ["port chester"]})          # the words heard: the notice's transmission
    assert [x["id"] for x in s["events"]] == [mine[2]]
    assert [x["label"] for x in hub.cad.intel_admin.search({"text": ["phone ringing"]})["events"]] == ["Phone ringing"] * 2


def test_the_range_counts_the_older_ones(hub):
    three(hub)
    hub.clock.t += 2 * 86400
    d = listing(hub)
    assert d["events"] == [] and d["older"] == 3 and len(ids(hub, range="7d")) == 3


def test_how_each_ended_and_the_call_that_followed(hub):
    n = heard(hub)
    hub.clock.t += 20
    hub.ring()
    inc = call(hub)
    rows = {e["kind"]: e for e in listing(hub)["events"]}
    for kind, pid in (("radio", n), ("phone", hub.rows()[0]["id"])):
        assert rows[kind]["event"] == {"id": inc["id"], "number": inc["number"]} and rows[kind]["status"] == "ended"
        assert rows[kind]["ended"]["code"] == "event"
        b = context_bundle.build(hub.cad, kind, pid)
        assert b["outcome"]["incident"]["id"] == inc["id"] and b["outcome"]["words"] == "Call" and b["open"] is False


def test_dismissed_and_expired(hub):
    hub.ring()
    hub.pa.dismiss(hub.rows()[0]["id"], {"operator": "Casey", "reason": "wrong number"})
    [e] = listing(hub)["events"]
    assert e["status"] == "dismissed" and e["ended"]["words"] == "Dismissed by Casey"
    assert ids(hub, status="dismissed") == [e["id"]] and ids(hub, status="open") == []
    b = context_bundle.build(hub.cad, "phone", hub.rows()[0]["id"])
    assert b["outcome"]["note"] == "wrong number"
    hub.clock.t += 600
    hub.ring()
    hub.clock.t += 301
    hub.pa.tick()
    assert listing(hub)["events"][0]["ended"]["words"] == "Expired, no call"


def test_a_possible_incomings_page_has_what_was_heard_and_its_audio(hub):
    hub.cad.has_clip = lambda cid: cid == "a-t0"
    n = heard(hub)
    b = context_bundle.build(hub.cad, "radio", n)
    assert b["event"] == {"kind": "radio", "id": n} and b["url"] == f"/cad#prealert/radio/{n}" and b["open"]
    [tx] = b["trigger"]["items"]
    assert (tx["id"], tx["text"], tx["has_audio"]) == ("a-t0", "Port Chester, 60 Control", True)
    with hub.cad.store.tx() as db:
        db.execute("DELETE FROM radio_traffic")
    [tx] = context_bundle.build(hub.cad, "radio", n)["trigger"]["items"]
    assert tx["text"] == "Calling Port Chester: Port Chester, 60 Control" and not tx["transcript_kept"]


def test_signed_in_only_as_the_intel_page_and_every_role_that_has_it(hub):
    n, ring, _page = three(hub)
    hub.cad.comms.context_broadcast = False
    api = CadApi(hub.cad)
    paths = ["/api/cad/intel/list", f"/api/cad/prealerts/phone/{ring}", f"/api/cad/prealerts/radio/{n}"]
    from sizeup import sourcekeys
    for path in paths:
        with sourcekeys.request_context(None):                   # as the server marks a request with no sign-in
            assert get(api, path, None)[0] in (403, 404), path
        for who in (CASEY, JORDAN, VAL):                         # who sees the card today sees its page
            with sourcekeys.request_context(who):
                assert get(api, path, who)[0] == 200, (path, who)
    with sourcekeys.request_context(CASEY):
        for path in ("/api/cad/prealerts/phone/999", "/api/cad/prealerts/radio/999"):
            assert get(api, path)[0] == 404


def test_kept_as_long_as_the_events(hub):
    heard(hub)
    hub.ring()
    hub.clock.t += KEEP_EVENTS_S + 60
    hub.pa.prune()
    heard(hub, "b-t0")
    assert hub.rows() == []
    assert [r["ref"] for r in hub.cad.store.q("SELECT ref FROM incoming")] == ["b-t0"]
    assert [e["kind"] for e in listing(hub, range="all")["events"]] == ["radio"]


def test_search_carries_the_press_for_the_rows_title(hub):
    hub.ring()
    hub.press()
    [x] = hub.cad.intel_admin.search({})["events"]
    assert x["category"] == "phone_ring" and x["page"]["rang"] is True
