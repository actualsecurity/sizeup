"""Airport pre-alerts on the Intel page (#1462, sizeup/intel/airrows.py): in the same table as the intel events, by time,
with the same paging, count, filters and map; how each ended; one row for the same thing in both. Invented aircraft,
words, numbers and places only."""

from __future__ import annotations

import json
import random

import pytest

from sizeup import context_bundle
from sizeup.cad.airport_alerts import AirportAlert
from sizeup.intel import airrows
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


def bird(cad, tid="t1", at=T0, **kw):
    base = dict(pack="airport", category="bird", subject=f"airport:bird:{at}:{kw.get('mode', '')}", source_key="air:HPN Tower",
                first_at=at, last_at=at, traffic_ids=[tid], mode="log", pushed_at=None)
    base.update(kw)
    return save(cad, **base)


def ids(cad, **q):
    return [e["id"] for e in listing(cad, **q)["events"]]


@pytest.mark.parametrize("pushed", [None, T0])
def test_a_prealert_folds_one_event_only_and_the_other_stays(site, pushed):
    cad, clock = site
    a = atc(cad, clock, tid="t1")
    one = bird(cad)
    two = bird(cad, at=T0 + 5, mode="push" if pushed else "log", pushed_at=pushed)
    got = ids(cad)
    # only intel pushed it: its row stands, not the pre-alert's; the event that isn't folded is a row of its own
    want = [two.id, one.id] if pushed else [-a["id"], two.id]
    assert sorted(got) == sorted(want) and listing(cad)["total"] == 2


def test_a_row_hides_only_behind_one_in_the_same_list(site):
    cad, clock = site
    a = atc(cad, clock, tid="t1")
    e = bird(cad, source_key="air:NY Approach", category="emergency", precision="landmark", lat=41.07, lon=-73.71)
    assert ids(cad) == [-a["id"]]
    assert ids(cad, category="emergency") == [e.id]        # the pre-alert is not of it: the event is
    assert ids(cad, source="air:NY Approach") == [e.id]
    assert ids(cad, held="card_only") == [-a["id"]]
    assert [p["id"] for p in cad.intel_admin.listing({"map": ["1"], "category": ["emergency"]})["pins"]] == [e.id]


def test_an_event_in_range_stays_when_its_prealert_is_before_it(site):
    cad, clock = site
    atc(cad, clock, tid="t1")
    e = bird(cad, at=T0 + 600)
    clock.t = T0 + 86400 + 300                             # the pre-alert is now before the 24 h, the event in them
    assert ids(cad) == [e.id]
    assert not listing(cad)["older"]                        # ... and a longer range folds them: still one row


def test_a_folded_events_corrected_place_is_still_on_the_map(site):
    cad, clock = site
    a = atc(cad, clock, tid="t1")
    e = bird(cad)
    with cad.store.tx() as db:
        db.execute("INSERT INTO intel_notes (event_id, author, created_at, updated_at, corrected_lat, corrected_lon, "
                   "corrected_label, corrected_precision) VALUES (?, 'Sample', ?, ?, 41.08, -73.72, 'Sample Rd', 'address')",
                   (e.id, T0, T0))
    assert [c["id"] for c in cad.intel_admin.listing({"map": ["1"]})["corrected"]] == [-a["id"]]


def test_the_maps_revision_moves_with_a_prealert(site):
    cad, clock = site
    a = atc(cad, clock, tid="t1")
    atc(cad, clock, tid="t2", kind="fire_off")
    seen = [listing(cad)["map_rev"]]
    cad.airport_alerts.update_id(a["id"], data={"location": {"lat": 41.07, "lon": -73.71, "radius_m": 9, "basis": "off 16"}})
    seen.append(listing(cad)["map_rev"])
    cad.airport_alerts._pushed(cad.airport_alerts.get(a["id"]))
    seen.append(listing(cad)["map_rev"])
    cad.airport_alerts.end_id(a["id"], "ADS-B: landed at HPN")
    seen.append(listing(cad)["map_rev"])
    assert len(set(seen)) == 4 and listing(cad)["map_rev"] == seen[-1]


def test_pages_of_both_kinds_interleaved_are_whole(site):
    cad, clock = site
    want = []
    for i in range(12):
        clock.t = T0 + i * 100
        if i % 3 == 0:
            want.append(save(cad, subject=f"police:x:{i}", first_at=clock.t, last_at=clock.t).id)
        else:
            a = AirportAlert(source="atc", kind="bird", subject=f"s:{i}", title="sample", confidence=0.7, channel="HPN Tower",
                             at=clock.t, push=False, limit=False)
            want.append(-cad.airport_alerts.raise_alert(a)[0]["id"])
    want.reverse()
    first = listing(cad, size=5)
    rest = [listing(cad, size=5, page=p, upto=first["upto"], upto_air=first["upto_air"]) for p in (1, 2, 3)]
    assert [e["id"] for d in [first, *rest] for e in d["events"]] == want and first["total"] == 12


def test_more_info_says_when_and_whether_it_was_pushed_and_why_it_has_no_place(site):
    cad, clock = site
    a = atc(cad, clock)
    cad.airport_alerts.update_id(a["id"], data={"alert_level": {"level": 1, "pushed_at": T0 + 30}})
    out = context_bundle.build(cad, "airport", a["id"])
    assert out["outcome"]["pushed_at"] == T0 + 30 and out["outcome"]["pushed"]
    assert listing(cad)["events"][0]["pushed_at"] == T0 + 30
    b = atc(cad, clock, tid="t2", kind="squawk")
    with cad.store.tx() as db:
        db.execute("UPDATE airport_alerts SET source = 'adsb', data = json_set(data, '$.alarm_id', 1) WHERE id = ?", (b["id"],))
    out = context_bundle.build(cad, "airport", b["id"])
    assert out["outcome"]["pushed"] and out["outcome"]["pushed_at"] == b["at"]
    assert out["place"]["point"] and out["place"]["empty"] == "not placed: no location words"


def random_twins(db, seed: int) -> None:
    """Events and pre-alerts close enough together to pair often, with what may be missing left missing."""
    r = random.Random(seed)
    maybe = lambda v: r.choice([v, v, v, None])
    db.execute("DELETE FROM intel_events")
    db.execute("DELETE FROM airport_alerts")
    for i in range(1, 301):
        t = T0 + r.randrange(0, 40_000)
        aircraft = r.choice([json.dumps({"hex": maybe(f"h{r.randrange(4)}")}), "{}", "", "not json"])
        db.execute("INSERT INTO intel_events (id, domain, pack, category, subject, first_at, last_at, until, status, "
                   "traffic_ids, pushed_at, aircraft, updated_at) VALUES (?, 'd', ?, ?, 's', ?, ?, ?, 'ended', ?, ?, ?, ?)",
                   (i, r.choice(["airport", "airport", "police"]), r.choice(["squawk", "emergency"]), t, t, t,
                    json.dumps([maybe(f"t{r.randrange(60)}") for _ in range(r.randrange(3))]), maybe(t), aircraft, t))
    for i in range(1, 61):
        t = T0 + r.randrange(0, 40_000)
        data = {"snippets": [{"id": maybe(f"t{r.randrange(60)}"), "context": r.choice([True, False, None])}
                             for _ in range(r.randrange(3))],
                "aircraft": r.choice([[], [None], [{"hex": maybe(f"h{r.randrange(4)}")}]]),
                "pushed": maybe(True), "alarm_id": maybe(7), "alert_level": r.choice([None, None, {"pushed_at": maybe(t)}])}
        db.execute("INSERT INTO airport_alerts (id, source, kind, subject, at, updated_at, title, data, status) "
                   "VALUES (?, ?, 'squawk', 's', ?, ?, 'x', ?, 'expired')",
                   (i, r.choice(["atc", "adsb"]), t, t + r.randrange(0, 600),
                    r.choice([json.dumps(data)] * 9 + ["not json"])))


@pytest.mark.parametrize("analyzed", [False, True])
def test_twins_reads_the_events_by_time_and_finds_what_it_found_without_the_index_named(site, analyzed):
    cad, _ = site
    q, plans, found = cad.store.q, [], 0

    def planned(sql, args):
        plans.append(" | ".join(x["detail"] for x in q("EXPLAIN QUERY PLAN " + sql, args)))
        return q(sql, args)

    def unnamed(sql, args):                    # the query as it was
        assert "INDEXED BY intel_events_first " in sql
        return q(sql.replace("INDEXED BY intel_events_first ", ""), args)

    for seed in range(16):
        random_twins(cad.store.db, seed)
        if analyzed:
            cad.store.db.execute("ANALYZE")
        for floor in (0, T0 + 20_000):
            got = airrows.twins(planned, floor)
            assert got == airrows.twins(unnamed, floor)
            found += len(got)
    assert found > 100
    for plan in plans:
        assert plan.count("SEARCH e USING INDEX intel_events_first (first_at>? AND first_at<?)") == 2, plan
        assert "AUTOMATIC" not in plan and "SCAN e " not in plan + " ", plan
