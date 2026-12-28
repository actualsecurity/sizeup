"""GET /api/v1/places and /api/v1/places/size-up (#1257): look up an address or a named place and get its size-up with no
call. A small invented gazetteer whose "Example Ave" is the one the calls of test_api_v1_reads.seed are on."""
from __future__ import annotations

import base64
import json
import sqlite3
import threading
from urllib.parse import urlencode

import pytest

from sizeup.api.v1 import limits, reads as v1_reads
from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Lookups
from sizeup.api.v1.switches import Switches
from sizeup.api.v1.tokens import Keys
from sizeup.cad import lookup
from sizeup.geo import spelling
from sizeup.geo.gazetteer import SCHEMA, Gazetteer
from sizeup.geo.places import PlaceIndex
from tests.test_api_v1_reads import LAT, LON, conforms, get, hdr, resolver, seed, v1_for
from tests.test_api_v1_readonly import fingerprint
from tests.test_settings import post

SEARCH, SIZE_UP = "/api/v1/places", "/api/v1/places/size-up"
ON = {"lookup": True}
SECRET = "an-invented-test-secret-0123456789-abcdefgh"


def gazetteer(path) -> Gazetteer:
    """Example Ave in Port Chester (100-110, each number 10 m further north) and in Greenwich, Specimen Rd in Rye Brook,
    a school at 104 Example Ave, and Sample St crossing the avenue."""
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.execute("INSERT INTO meta VALUES ('sources', '[]')")
    db.executemany("INSERT INTO streets VALUES (?,?,?)", [(1, "example ave", "Example Ave"), (2, "specimen rd", "Specimen Rd"),
                                                          (3, "sample st", "Sample St")])
    rows = [(1, n, "Port Chester", LAT + n * 0.00009, LON) for n in range(100, 111, 2)]
    rows += [(1, 100, "Greenwich", 41.04, -73.62), (2, 7, "Rye Brook", 41.02, -73.68), (3, 12, "Port Chester", 41.01, -73.67)]
    db.executemany("INSERT INTO addresses VALUES (?,?,'',?,?,?,1)", rows)
    db.execute("INSERT INTO intersections VALUES (1, 3, ?, ?, 'Port Chester')", (LAT + 0.02, LON))
    db.execute("INSERT INTO landmarks (name, category, address, muni, lat, lon, source, aliases) VALUES "
               "('Example School', 'school', '104 Example Ave', 'Port Chester', ?, ?, 'westchester-county', 'example school')",
               (LAT + 104 * 0.00009, LON))
    db.commit()
    db.close()
    return Gazetteer(path)


def with_places(c, path):
    ix = PlaceIndex(gazetteer(path))
    c.place_source = lambda: ix
    c.lookup.keys = Keys({"t": SECRET})
    return c


@pytest.fixture
def cad(tmp_path):
    c, ids = seed(tmp_path)
    c.ids = ids
    with_places(c, tmp_path / "gaz.sqlite")
    c.addrs.catch_up()
    c.v1 = v1_for(c, **ON)
    return c


def search(c, q, who="val", **more):
    code, body, _ = get(c.v1, SEARCH, urlencode({"q": q, **more}), who=who)
    assert code == 200, body
    conforms(body, "GET", SEARCH)
    return body


def first(c, q, who="val"):
    return search(c, q, who)["items"][0]


def size_up(c, place, who="val"):
    code, body, _ = get(c.v1, SIZE_UP, urlencode({"id": place["id"]}), who=who)
    assert code == 200, body
    conforms(body, "GET", SIZE_UP)
    return body


def looked(c):
    return c.store.q("SELECT kind, summary, ok FROM user_activity WHERE route = ? ORDER BY id", (f"GET {SIZE_UP}",))


# -- searching --------------------------------------------------------------------------------------------------------------

def test_an_address_as_it_is_typed_with_our_district_first(cad):
    found = search(cad, "100 exam")["items"]
    assert [(p["kind"], p["label"], p["town"]) for p in found] == [
        ("address", "100 Example Ave", "Port Chester"), ("address", "100 Example Ave", "Greenwich")]
    assert found[0]["approximate"] is False and found[0]["lat"] == pytest.approx(LAT + 0.009)
    assert first(cad, "101 example ave")["approximate"] is True              # between two house numbers
    assert [p["town"] for p in search(cad, "100 example ave, greenwich")["items"]] == ["Greenwich"]
    assert [p["town"] for p in search(cad, "102 example ave, rye brook")["items"]] == ["Port Chester", "Greenwich"]     # wrong town
    assert len(search(cad, "100 example", limit=1)["items"]) == 1


def test_places_and_crossings_and_a_street_alone(cad):
    school = first(cad, "example sch")
    assert (school["kind"], school["label"], school["detail"]) == ("place", "Example School", "104 Example Ave")
    assert first(cad, "example ave & sample")["kind"] == "intersection"
    body = search(cad, "specimen")
    assert body["items"] == [] and body["number_needed"] is True
    assert search(cad, "zzzzqq") == {"items": [], "number_needed": False, "server_time": pytest.approx(cad.clock())}


def test_a_misspelt_word_is_put_right_only_when_nothing_matches(cad):
    assert first(cad, "100 exmaple ave")["label"] == "100 Example Ave"          # two letters swapped
    assert first(cad, "7 specimin")["label"] == "7 Specimen Rd"                 # one wrong
    assert first(cad, "exampel scho")["label"] == "Example School"             # and the rest still being typed
    assert search(cad, "100 qqqqqq ave")["items"] == []


def test_the_words_readings():
    vocab = ["ave", "example", "school", "specimen"]
    assert spelling.readings(["100", "exmaple", "ave"], vocab) == ["100 example ave"]
    assert spelling.readings(["exam"], vocab) == []                              # the start of a word: not misspelt
    assert spelling.readings(["sc"], vocab) == [] and spelling.readings(["qqqqq"], vocab) == []
    assert spelling.distances("exmap", "example")[0] == 1


@pytest.mark.parametrize("query", ["", "q=ab", "q=" + "x" * 81, "q=example&limit=0", "q=example&near=1", "q=example&near=0,0"])
def test_a_wrong_query_is_a_400(cad, query):
    assert get(cad.v1, SEARCH, query)[0] == 400


def test_with_no_gazetteer_the_search_is_unavailable(cad):
    cad.place_source = None
    cad._place_ix = None
    code, body, _ = get(cad.v1, SEARCH, "q=example")
    assert (code, body["error"]["code"]) == (503, "unavailable")


def test_searching_records_nothing_and_logs_nothing_typed(cad):
    before = fingerprint(cad)
    search(cad, "100 example ave")
    assert fingerprint(cad) == before and not any("Example" in line for line in cad.logged)


def test_the_lookup_flag_is_its_own_and_off_by_default(cad):
    for v1 in (v1_for(cad), V1(switches=Switches(lambda: False, lambda: ON), resolver=resolver, cad=cad)):
        assert get(v1, SEARCH, "q=example")[0] == 404 and get(v1, SIZE_UP, "id=x")[0] == 404
    assert get(cad.v1, SEARCH, "q=example", who=None)[0] == 401


# -- the size-up ------------------------------------------------------------------------------------------------------------

def test_a_places_history_is_every_call_there_open_ones_too(cad):
    body = size_up(cad, first(cad, "100 example ave"))
    assert body["history"]["total"] == 1 and body["history"]["recent"][0]["incident_id"] == str(cad.ids[0])
    assert body["place"]["label"] == "100 Example Ave" and body["failed"] == []
    assert body["hydrants"] is None and body["building"] is None            # no county layers here: not known
    assert "Smoke showing" not in json.dumps(body) and "casey@" not in json.dumps(body)


def test_the_building_of_a_named_place_has_its_notes_and_its_calls(cad):
    cad.create({"type": "ALARM", "address": "104 Example Ave", "lat": LAT + 104 * 0.00009, "lon": LON, "operator": "Casey"})
    cad.addrs.catch_up()
    cad.premise.create({"where": "104 Example Ave", "text": "Invented hazard", "category": "hazard", "operator": "Casey"})
    body = size_up(cad, first(cad, "example school"))
    assert [n["text"] for n in body["premise"]] == ["Invented hazard"]
    assert body["history"]["total"] >= 1


def test_notes_follow_the_readers_role_as_on_an_incident(cad):
    post(cad, "premise_visibility", action="set", key="medical", value="admin")
    for category, text in (("access", "Box at the side door"), ("medical", "Invented medical note")):
        cad.premise.create({"incident_id": cad.ids[0], "text": text, "category": category, "operator": "Casey"})
    place = first(cad, "100 example ave")
    for who, sees in (("val", {"access"}), ("jordan", {"access"}), ("casey", {"access", "medical"})):
        got = size_up(cad, place, who)["premise"]
        code, call, _ = get(cad.v1, f"/api/v1/incidents/{cad.ids[0]}", who=who)
        assert code == 404 or got == call["premise"]
        assert {n["category"] for n in got} == sees, who
    assert size_up(cad, place, "val")["rev"] != size_up(cad, place, "casey")["rev"]


def test_notes_that_cannot_be_read_are_null_never_none(cad, monkeypatch):
    monkeypatch.setattr(cad.premise, "for_incident", lambda *a: 1 / 0)
    body = size_up(cad, first(cad, "100 example ave"))
    assert body["premise"] is None and body["failed"] == ["premise"] and body["preplan"] == []


def test_with_the_address_not_keyed_nothing_of_the_building_is_said_to_be_none(cad, monkeypatch):
    place = first(cad, "100 example ave")
    monkeypatch.setattr(cad.addrs, "key_of", lambda *a, **k: 1 / 0)
    body = size_up(cad, place)
    assert (body["premise"], body["preplan"], body["history"]) == (None, None, None)
    assert [x for x in body["failed"] if x != "notices"] == ["premise", "preplan", "history"]      # (notices: a hub that keeps them)


def test_a_size_up_is_a_304_until_it_changes(cad):
    place = first(cad, "100 example ave")
    rev = size_up(cad, place)["rev"]
    query = urlencode({"id": place["id"]})
    assert get(cad.v1, SIZE_UP, query, **{"If-None-Match": f'"{rev}"'})[0] == 304
    cad.premise.create({"incident_id": cad.ids[0], "text": "New", "category": "hazard", "operator": "Casey"})
    assert get(cad.v1, SIZE_UP, query, **{"If-None-Match": f'"{rev}"'})[0] == 200


KEYS = Keys({"t": SECRET})
MADE = {"kind": "address", "label": "100 Example Ave", "detail": "", "town": "Port Chester", "lat": LAT, "lon": LON,
        "approximate": False}


def unsigned(**more) -> str:
    """The body of an id, with no signature."""
    values = [1, *({**MADE, **more}[k] for k in MADE)]
    return base64.urlsafe_b64encode(json.dumps(values).encode()).decode().rstrip("=")


def altered(part: int) -> str:
    bits = lookup.place_id(MADE, KEYS).split(".")
    bits[part] = unsigned(label="102 Example Ave") if part == 0 else bits[part][:-2] + ("AA" if bits[part][-2:] != "AA" else "BB")
    return ".".join(bits)


@pytest.mark.parametrize("pid", [
    "", "abc", "!!", "W10", "A" * 700, "a.b.c", "a..", unsigned(), unsigned() + ".t.abc", altered(0), altered(1), altered(2),
    lookup.place_id(MADE, Keys({"t": "another-invented-secret-9876543210-zyxwvuts"})),
    lookup.place_id(MADE, Keys({"other": SECRET})),
    unsigned(label="\ud800"), unsigned(label="100 Example Ave\r\nsecond\x1b line"),
    lookup.place_id({**MADE, "kind": "street"}, KEYS),
    lookup.place_id({**MADE, "lat": 0.0, "lon": 0.0}, KEYS),
])
def test_only_an_id_the_hub_gave_out_is_read_and_any_other_is_a_404_that_counts_for_nothing(cad, pid):
    code, body, _ = get(cad.v1, SIZE_UP, urlencode({"id": pid}))
    assert (code, body["error"]["code"]) == (404, "not_found")
    assert looked(cad) == [] and cad.v1.reads.lookups._opened == {}
    assert not any("api v1" in line for line in cad.logged)


def test_an_id_still_reads_after_a_restart_and_a_change_of_key(cad):
    place = first(cad, "100 example ave")
    cad.lookup.keys = Keys({"t": SECRET})                                   # a restart, or the other hub of a hand-over
    size_up(cad, place)
    cad.lookup.keys = Keys({"new": "a-newer-invented-secret-0123456789-qrstuv", "t": SECRET})      # rotating
    size_up(cad, place)
    assert first(cad, "100 example ave")["id"].split(".")[1] == "new"
    cad.lookup.keys = None                                                  # no key: nothing is searched or read
    assert get(cad.v1, SEARCH, urlencode({"q": "100 exam"}))[0] == 503
    assert get(cad.v1, SIZE_UP, urlencode({"id": place["id"]}))[0] == 404


def test_the_sign_in_hands_its_keys_to_the_look_up(cad, tmp_path):
    from tools import mobile_hub
    cad.lookup.keys = None
    assert mobile_hub.sign_in(cad, tmp_path / "signin", mobile_hub.mobile()) is not None
    assert first(cad, "100 example ave")["id"]


def test_the_limit_and_the_activity_line_go_by_the_building_that_is_read(cad, monkeypatch):
    school = first(cad, "example school")
    size_up(cad, school)
    size_up(cad, first(cad, "104 example ave"))                             # the same building: one place, one line
    assert [r["summary"] for r in looked(cad)] == ["App look-up: 104 Example Ave, Port Chester"]
    # two results alike in name and map point, at different buildings, are two places
    alike = [{"id": lookup.place_id({**MADE, "kind": "place", "label": "Example Annex", "detail": f"{n} Example Ave",
                                     "lat": LAT + 101 * 0.00009}, KEYS)}
             for n in (100, 102)]
    monkeypatch.setattr(limits, "PLACES_SHORT", 2)
    size_up(cad, alike[0])
    assert get(cad.v1, SIZE_UP, urlencode({"id": alike[1]["id"]}))[0] == 429
    assert [r["summary"] for r in looked(cad)][1] == "App look-up: 100 Example Ave, Port Chester"


# -- what is recorded, and the limits ---------------------------------------------------------------------------------------

def test_a_look_up_is_a_line_in_the_persons_activity_and_the_only_write(cad):
    place = first(cad, "100 example ave")
    before = fingerprint(cad)
    size_up(cad, place)
    size_up(cad, place)                                                             # a refresh: not again
    after = fingerprint(cad)
    assert {k for k in after if after[k] != before[k]} <= {"user_activity", "sqlite_sequence"}
    assert looked(cad) == [{"kind": "search", "summary": "App look-up: 100 Example Ave, Port Chester", "ok": 1}]
    assert not any("Example" in line for line in cad.logged)


def test_past_the_limit_of_places_is_a_429_and_a_place_opened_stays_open(cad, monkeypatch):
    monkeypatch.setattr(limits, "PLACES_SHORT", 2)
    a, b, c = (first(cad, f"{n} example ave") for n in (100, 102, 104))
    size_up(cad, a), size_up(cad, b)
    code, body, headers = get(cad.v1, SIZE_UP, urlencode({"id": c["id"]}))
    assert (code, body["error"]["code"]) == (429, "rate_limited") and int(headers["Retry-After"]) > 0
    get(cad.v1, SIZE_UP, urlencode({"id": c["id"]}))
    size_up(cad, a)                                                                  # already open: free
    size_up(cad, c, "jordan")                                                        # another person's own limit
    assert [r["kind"] for r in looked(cad)] == ["search", "search", "refused", "search"]
    assert get(cad.v1, f"/api/v1/incidents/{cad.ids[0]}/size-up")[0] in (200, 404)   # incidents are not affected


def test_the_limits_over_time():
    now = [0.0]
    lk = Lookups(lambda: now[0])
    for n in range(limits.PLACES_SHORT):
        assert lk.open("v", f"p{n}") == (0, True)
    assert lk.open("v", "p0") == (0, False) and lk.open("v", "new")[0] == limits.SHORT_S
    now[0] = limits.SHORT_S
    assert lk.open("v", "p0") == (0, True)                          # recorded again after 10 minutes, still free
    day = 0
    for day in range(1, 10):
        now[0] = day * limits.SHORT_S
        for n in range(limits.PLACES_SHORT):
            lk.open("v", f"d{day}-{n}")
    wait, _ = lk.open("v", "one more")
    assert wait > limits.SHORT_S and sum(1 for _ in lk._opened["v"]) == limits.PLACES_DAY
    now[0] = limits.DAY_S + 9 * limits.SHORT_S
    assert lk.open("v", "one more") == (0, True)
    assert [lk.search("v") for _ in range(int(limits.SEARCH_BURST) + 1)][-1] > 0


def test_a_fault_in_recording_never_costs_the_answer(cad, monkeypatch):
    monkeypatch.setattr(cad.activity, "record", lambda *a, **k: 1 / 0)
    size_up(cad, first(cad, "100 example ave"), "casey")


def stand_in_around(cad, read):
    """What Cad.around is to the look-up (#1262): a reader built as Around(cad, clock, spawn), with one job at a time."""
    class Stand:
        def __init__(self, cad, clock=lambda: 0.0, spawn=None):
            self.clock, self.spawn, self._working = clock, spawn, set()
            self.weather = self.roads = self.roadwork = None

        def connect(self, weather=None, roads=None, roadwork=None):
            self.weather, self.roads, self.roadwork = weather, roads, roadwork

        def read(self, inc):
            return read(self, inc)
    return Stand(cad)


def test_around_and_documents_go_with_it_when_the_hub_sends_them(cad, monkeypatch):
    """The two parts whose own handlers are #1262's and #1256's, stood in for here: asked about the place's map point and
    building, sent as they come, and named in `failed` when they cannot be read."""
    asked = []
    place = first(cad, "100 example ave")
    reads, val = cad.v1.reads, resolver(hdr("val"))
    monkeypatch.setattr(cad, "around", stand_in_around(cad, lambda _, inc: asked.append(inc) or {"weather": None}),
                        raising=False)
    monkeypatch.setattr(reads, "_documents", lambda inc, may, placed: asked.append((inc["bldg_key"], may)) or [], raising=False)

    def ask(**on):
        return reads.place_size_up({"id": [place["id"]]}, val, {}, **on)[1]
    assert not {"around", "documents"} & set(ask())
    body = ask(with_around=True, with_documents=True)
    assert body["around"] == {"weather": None} and body["documents"] == [] and body["failed"] == []
    assert (asked[0]["lat"], asked[1]) == (place["lat"], ("100|example ave|port chester", "viewer"))
    monkeypatch.setattr(reads, "_documents", lambda *a: 1 / 0)
    body = ask(with_documents=True)
    assert body["documents"] is None and body["failed"] == ["documents"]


def test_a_look_ups_drive_in_has_a_worker_of_its_own_and_lets_a_live_calls_go_first(cad, monkeypatch):
    began, ran = [], threading.Event()

    def read(reader, inc):
        if "drive" not in reader._working:                  # as Around does: one job of a kind at a time
            reader._working.add("drive")
            began.append(reader)
            reader.spawn(ran.set)
        return {"weather": reader.weather}
    live = stand_in_around(cad, read)
    live.weather = "the hub's"
    monkeypatch.setattr(cad, "around", live, raising=False)
    live._working.add("drive")                              # a live call's is being worked out
    assert cad.lookup.around({}) == {"weather": "the hub's"}           # answered, and its own job taken on all the same
    assert began and began[0] is not live
    assert not ran.wait(0.2)                                # not while the call's is running
    live._working.clear()
    assert ran.wait(5)
    cad.lookup.around({})
    assert len(began) == 1                                  # one reader, kept


def test_one_line_decides_whether_look_ups_are_written_to_the_activity_log(cad, monkeypatch):
    def lines():
        return sqlite3.connect(cad.store.path).execute("SELECT COUNT(*) FROM user_activity").fetchone()[0]
    assert v1_reads.RECORD_LOOKUPS is True
    before = lines()
    monkeypatch.setattr(v1_reads, "RECORD_LOOKUPS", False)
    size_up(cad, first(cad, "100 example ave"), "casey")
    assert lines() == before
    monkeypatch.setattr(v1_reads, "RECORD_LOOKUPS", True)
    size_up(cad, first(cad, "example school"), "casey")
    assert lines() == before + 1


def test_only_two_places_are_sized_up_at_once_and_a_refusal_counts_for_nothing(cad):
    place = first(cad, "100 example ave")
    reads = cad.v1.reads
    before = len(looked(cad))
    assert reads._looking.acquire(blocking=False) and reads._looking.acquire(blocking=False)
    try:
        code, body, headers = get(cad.v1, SIZE_UP, urlencode({"id": place["id"]}), who="casey")
        assert code == 503 and body["error"]["code"] == "unavailable" and len(looked(cad)) == before
        conforms(body, "GET", SIZE_UP, status=503)
        assert get(cad.v1, SEARCH, urlencode({"q": "100 exam"}), who="casey")[0] == 200     # searching goes on
    finally:
        reads._looking.release()
        reads._looking.release()
    size_up(cad, place, "casey")
    assert len(looked(cad)) == before + 1
