"""Airport pre-alerts on the Intel page (#1462, sizeup/intel/airrows.py): in the same table as the intel events, by time,
with the same paging, count, filters and map; how each ended; one row for the same thing in both. Invented aircraft,
words, numbers and places only."""

from __future__ import annotations

import pytest

from sizeup import context_bundle
from sizeup.cad.airport_alerts import AirportAlert
from tests.test_cad import make_cad
from tests.test_intel import Clock
from tests.test_intel_page import VAL, CadApi, get, save

T0 = 1_800_000_000.0
WORDS = "Alert level one at Westchester County Airport, a King Air with a gear problem"


@pytest.fixture
def site(tmp_path):
    clock = Clock(T0)
    cad = make_cad(tmp_path, clock=clock)
    cad.comms.context_broadcast = True           # (a reader who may see the radio pre-alerts, as a signed-in one)
    return cad, clock


def say(cad, tid, text, at, channel="60 Control"):
    cad.comms.record({"id": tid, "start": at, "end": at + 4, "source": channel, "talkgroup": None, "text": text})


def alert_level(cad, clock, tid="a1"):
    say(cad, tid, WORDS, clock())
    cad.airport_watch.heard_radio({"id": tid, "channel": "60 Control", "talkgroup": None, "start": clock(), "text": WORDS})
    return cad.airport_alerts.state()["open"][0]


def atc(cad, clock, tid="t1", push=False, kind="bird", **kw):
    a = AirportAlert(source="atc", kind=kind, subject=f"s:{tid}", title="HPN ATC: sample bird strike", confidence=0.7,
                     channel="HPN Tower", at=clock(), push=push,
                     snippets=[{"id": tid, "at": clock(), "channel": "HPN Tower", "text": "sample", "context": False}], **kw)
    return cad.airport_alerts.raise_alert(a)[0]


def listing(cad, **q):
    return cad.intel_admin.listing({k: [str(v)] for k, v in q.items()})


def test_both_kinds_in_one_table_by_time_with_one_count_and_paging(site):
    cad, clock = site
    old = save(cad, first_at=T0 - 100, last_at=T0 - 100)
    a = alert_level(cad, clock)
    clock.t = T0 + 50
    new = save(cad, first_at=T0 + 40, last_at=T0 + 40, subject="police:weapons:y")
    d = listing(cad)
    assert [e["id"] for e in d["events"]] == [new.id, -a["id"], old.id] and d["total"] == 3
    first = listing(cad, size=2)
    second = listing(cad, size=2, page=1, upto=first["upto"], upto_air=first["upto_air"])
    assert [e["id"] for e in first["events"] + second["events"]] == [new.id, -a["id"], old.id]
    row = d["events"][1]
    assert (row["kind"], row["pid"], row["label"].split(" · ")[-1], row["category"]) == ("airport", a["id"],
                                                                                        "Airport alert 1", "alert_level")
    assert row["source"] == "60 Control" and row["place"] == "HPN airport" and row["lat"] and row["intel_id"] is None
    assert row["ended"] is None and row["event"] is None
    assert any(c["key"] == "alert_level" for c in d["facets"]["categories"])


def test_the_filters_apply_or_leave_them_out(site):
    cad, clock = site
    a = atc(cad, clock)
    ids = lambda **q: [e["id"] for e in listing(cad, **q)["events"]]          # noqa: E731
    mine = [-a["id"]]
    assert ids() == ids(category="bird") == ids(level="map") == ids(status="open") == ids(decided="rules") == mine
    assert ids(range="all") == mine
    assert ids(category="fire") == ids(level="push") == ids(decided="model") == ids(held="unplaced") == []
    assert ids(q="sample") == ids(tag="wrong_place") == ids(review="1") == []
    assert ids(to="2020-01-01") == []


def test_how_it_ended_is_in_the_row_and_the_map_has_its_pin(site):
    cad, clock = site
    a = atc(cad, clock, location={"lat": 41.07, "lon": -73.71, "radius_m": 900, "basis": "off runway 16"})
    clock.t = T0 + 60
    cad.airport_alerts.end_id(a["id"], "ADS-B: landed at HPN")
    row = listing(cad)["events"][0]
    assert row["ended"] == {"code": "landed", "words": "Aircraft landed", "at": T0 + 60, "note": "ADS-B: landed at HPN"}
    assert row["status"] == "ended" and row["place"] == "off runway 16" and row["radius_m"] == 900
    pins = cad.intel_admin.listing({"map": ["1"]})
    assert [(p["id"], p["lat"], p["level"]) for p in pins["pins"]] == [(-a["id"], 41.07, "map")]


def test_an_accepted_one_links_its_event_and_has_intels_aircraft_fields(site):
    cad, clock = site
    a = atc(cad, clock, aircraft=[{"callsign": "N999ZZ", "type": "SR22", "hex": "abc123", "lat": 41.06, "lon": -73.70,
                                   "alt": 900, "gs": 100, "pos_at": T0}])
    out = cad.airport_alerts.accept(a["id"], {"operator": "Sample"})
    row = listing(cad)["events"][0]
    assert row["event"] == {"id": out["incident"]["id"], "number": out["incident"]["number"]}
    assert row["ended"]["code"] == "event"
    assert row["aircraft"]["hex"] == "abc123" and row["aircraft"]["fix"]["alt"] == 900
    assert "N999ZZ (SR22)" in row["aircraft_line"] and "aircraft_unid" not in row
    b = context_bundle.build(cad, "airport", a["id"])
    assert b["aircraft"]["on"] and b["aircraft"]["hex"] == "abc123" and b["aircraft"]["fix"]["lat"] == 41.06


def test_the_same_thing_in_both_tables_is_one_row(site):
    cad, clock = site
    a = atc(cad, clock, tid="t1")
    e = save(cad, pack="airport", category="bird", subject="airport:bird:x", source_key="air:HPN Tower",
             first_at=T0, last_at=T0, traffic_ids=["t1"], mode="log", pushed_at=None)
    d = listing(cad)
    assert [(r["id"], r["intel_id"]) for r in d["events"]] == [(-a["id"], e.id)] and d["total"] == 1
    assert [p["id"] for p in cad.intel_admin.listing({"map": ["1"]})["pins"]] == [-a["id"]]
    assert context_bundle.build(cad, "airport", a["id"])["intel_id"] == e.id


def test_intels_row_shows_when_only_intel_pushed_it(site):
    cad, clock = site
    atc(cad, clock, tid="t1")
    e = save(cad, pack="airport", category="bird", subject="airport:bird:x", source_key="air:HPN Tower",
             first_at=T0, last_at=T0, traffic_ids=["t1"], mode="push", pushed_at=T0)
    assert [r["id"] for r in listing(cad)["events"]] == [e.id]


def test_search_has_them_where_intel_events_are(site):
    cad, clock = site
    a = atc(cad, clock, location={"lat": 41.07, "lon": -73.71, "radius_m": 900, "basis": "off runway 16"})
    d = cad.intel_admin.search({"where": ["runway"]})
    assert [(r["id"], r["place"], r["level"]) for r in d["events"]] == [(-a["id"], "off runway 16", "map")]


def test_a_broken_prealert_table_leaves_the_events_listed(site):
    cad, clock = site
    e = save(cad, first_at=T0, last_at=T0)
    atc(cad, clock)
    with cad.store.lock:
        cad.store.db.execute("ALTER TABLE airport_alerts RENAME TO sample_gone")
    assert [r["id"] for r in listing(cad)["events"]] == [e.id]
    assert [r["id"] for r in cad.intel_admin.search({})["events"]] == [e.id]


def test_who_sees_the_airport_rows_and_the_mark_they_keep(site):
    """The console has one rule for both kinds: a verified sign-in (of any role) reads the whole Intel page; nobody
    else reads any of it. Airport rows say so (kind), for the app's narrower rule on radio intel."""
    cad, clock = site
    alert_level(cad, clock)
    atc(cad, clock)
    api = CadApi(cad)
    code, _ = get(api, "/api/cad/intel/list", None)
    assert code == 403
    code, d = get(api, "/api/cad/intel/list", VAL)
    assert code == 200 and {e.get("kind") for e in d["events"]} == {"airport"}
    code, info = get(api, f"/api/cad/prealerts/airport/{-d['events'][0]['id']}", VAL)
    assert code == 200 and info["event"]["kind"] == "airport"
