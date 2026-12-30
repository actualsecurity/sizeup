"""Automatic duty (#1275, docs/mobile-api.md section 10.3): every row of its table, and by hand wins. Invented people,
places and calls."""
from __future__ import annotations

import itertools
import json
import threading
import time

import pytest

from sizeup import area_circles
from sizeup import responders as R
from tests.test_responders import Hub

SITES = [{"id": "one", "name": "Station 1", "ll": [20.000, 10.000]}, {"id": "two", "name": "Station 2", "ll": [20.010, 10.000]}]
MIN, H = 60.0, 3600.0


class Auto(Hub):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.r.places = lambda: SITES
        self.on = True
        self.r.auto = lambda: self.on
        self.r.department = lambda since: R.CadCalls(self.cad.store).department(since, [])
        self.pinged = []
        self.r.on_area = lambda: self.pinged.append(1)
        self.share()

    def at(self, house="one", ago=0.0, inside=True, **kw):
        return self.r.report_area(self.id[kw.get("who", "val")], kw.get("phone", "p1"), {
            "inside": inside, "at": house, "for_s": ago, "seq": self.nxt(kw.get("seq")), "age_s": kw.get("age", 0)})

    def wait(self, seconds):
        self.clock.t += seconds
        self.r.reconcile()

    def mine(self):
        return self.r.duty(self.id["val"], "p1")["mine"]

    def page(self, status="active") -> int:
        with self.cad.store.tx() as db:
            n = db.execute("SELECT COUNT(*) FROM incidents").fetchone()[0]
            return db.execute("INSERT INTO incidents (number, type, status, created_at, accepted_at, source, source_ref) "
                              "VALUES (?, 'STRU', ?, ?, ?, 'monitor', ?)",
                              (f"T-9{n}", status, self.clock(), None if status == "queued" else self.clock(),
                               f"monitor:{n}")).lastrowid


@pytest.fixture
def hub(tmp_path):
    return Auto(tmp_path)


def arrived(hub):
    start = hub.clock()
    hub.at()
    hub.wait(2 * MIN)
    assert hub.mine()["on"]
    return start


def test_on_two_minutes_after_arriving(hub):
    assert R.ARRIVE_S == 2 * MIN
    start = hub.clock()
    hub.at()
    hub.wait(2 * MIN - 1)
    assert not hub.mine()["on"]
    hub.wait(1)
    mine = hub.mine()
    assert mine["auto"] and mine["since"] == start and mine["until"] is None
    assert mine["place"] == {"id": "one", "name": "Station 1"}
    items = hub.r.duty(hub.id["casey"], "c1")["items"]
    assert [x["person"]["name"] for x in items] == ["Val"] and "auto" not in items[0]


def test_a_late_report_of_an_arrival_counts_from_the_arrival(hub):
    hub.at(ago=20 * MIN)
    assert hub.mine()["since"] == hub.clock() - 20 * MIN


def test_a_short_visit_never_starts_or_ends_at_once(hub):
    hub.at()
    hub.wait(MIN)
    hub.at("")
    hub.wait(10 * MIN)
    assert not hub.mine()["on"]
    arrived(hub)
    # the report of leaving comes late: it was 1 minute after arriving
    hub.at("", ago=MIN)
    assert not hub.mine()["on"]


def test_off_two_minutes_after_leaving_and_back_inside_carries_on(hub):
    assert R.LEAVE_S == 2 * MIN and R.AFTER_CALL_S == 30 * MIN and R.HOLD_S == 4 * H
    start = arrived(hub)
    hub.wait(H)
    left = hub.clock()
    hub.at("")
    assert hub.mine()["until"] == left + 2 * MIN
    hub.wait(MIN)
    hub.at()
    assert hub.mine()["until"] is None and hub.mine()["since"] == start
    hub.wait(H)
    hub.at("", inside=False)
    hub.wait(2 * MIN - 1)
    assert hub.mine()["on"]
    hub.wait(1)
    assert not hub.mine()["on"]


def test_the_two_minutes_count_from_the_leaving_not_from_the_report(hub):
    arrived(hub)
    hub.wait(H)
    left = hub.clock() - MIN
    hub.at("", ago=MIN)
    assert hub.mine()["until"] == left + 2 * MIN
    hub.at()
    hub.wait(H)
    hub.at("", ago=2 * MIN)
    assert not hub.mine()["on"]


def test_a_department_call_holds_it_and_never_past_four_hours(hub):
    arrived(hub)
    hub.wait(H)
    left = hub.clock()
    hub.at("")
    hub.wait(MIN)
    iid = hub.page()
    hub.wait(10)
    assert hub.mine()["until"] == left + 4 * H
    hub.wait(H)
    hub.set_status(iid, "closed")
    closed = hub.clock()
    hub.wait(MIN)
    assert hub.mine()["until"] == closed + 30 * MIN
    hub.wait(29 * MIN)
    assert not hub.mine()["on"]


@pytest.mark.parametrize("open_for", [1, 10 * MIN])
def test_leaving_just_before_a_call_closes_still_has_thirty_minutes_from_the_close(hub, open_for):
    arrived(hub)
    iid = hub.page()
    hub.wait(H)
    hub.at("")
    hub.wait(open_for)
    hub.set_status(iid, "closed")
    closed = hub.clock()
    hub.wait(10)
    assert hub.mine()["until"] == closed + 30 * MIN


def test_leaving_after_a_call_closed_is_two_minutes(hub):
    arrived(hub)
    iid = hub.page()
    hub.wait(H)
    hub.set_status(iid, "closed")
    hub.wait(10)
    left = hub.clock()
    hub.at("")
    assert hub.mine()["until"] == left + 2 * MIN


def test_a_call_that_is_not_the_departments_holds_nothing(hub):
    arrived(hub)
    left = hub.clock()
    hub.at("")
    hub.call()
    hub.wait(MIN)
    assert hub.mine()["until"] == left + 2 * MIN


def test_a_long_call_ends_at_four_hours(hub):
    arrived(hub)
    hub.page()
    hub.at("")
    hub.wait(4 * H + MIN)
    assert not hub.mine()["on"]


def test_another_firehouse_is_off_between_the_two_and_on_there_after_two_minutes(hub):
    arrived(hub)
    hub.wait(H)
    hub.at("")
    hub.wait(10 * MIN)
    assert not hub.mine()["on"]
    there = hub.clock()
    hub.at("two")
    hub.wait(2 * MIN)
    mine = hub.mine()
    assert mine["place"]["id"] == "two" and mine["since"] == there and mine["until"] is None


def test_during_a_call_another_firehouse_changes_the_place_and_since_stays(hub):
    start = arrived(hub)
    iid = hub.page()
    hub.wait(H)
    hub.at("")
    hub.wait(10 * MIN)
    hub.at("two")
    assert hub.mine()["place"]["id"] == "one"
    hub.wait(2 * MIN)
    mine = hub.mine()
    assert mine["place"]["id"] == "two" and mine["since"] == start and mine["until"] is None
    hub.set_status(iid, "closed")
    hub.wait(H)
    assert hub.mine()["on"]


def test_back_within_ten_minutes_with_the_same_stay_is_on_again_at_once(hub):
    """The phone counts an absence under 10 minutes as the same stay and says when that began."""
    start = arrived(hub)
    hub.wait(H)
    hub.at("")
    hub.wait(5 * MIN)
    assert not hub.mine()["on"]
    confirm(hub, start)
    assert hub.mine()["auto"] and hub.mine()["since"] == start


def confirm(hub, start, house="one"):
    """The phone says again that the same stay goes on."""
    return hub.at(house, ago=hub.clock() - start)


def heard(hub):
    return {x["person"]["name"]: x.get("heard_at") for x in hub.r.duty(hub.id["casey"], "c1")["items"]}


def test_a_silent_phone_ends_nothing(hub):
    start = arrived(hub)
    hub.wait(7 * 24 * H)
    mine = hub.mine()
    assert mine["on"] and mine["auto"] and mine["since"] == start and mine["until"] is None
    assert heard(hub) == {"Val": start}
    listed = hub.r.area(hub.id["casey"], "c1")["items"]
    assert [(x["person"]["name"], x["heard_at"], "expires_at" in x) for x in listed] == [("Val", start, False)]
    own = hub.r.area(hub.id["val"], "p1")
    assert own["mine"]["inside"] is True and own["mine"]["expires_at"] is None
    assert own["items"][0]["reported_at"] == start
    assert hub.r.counted_duty() == ({hub.id["val"]: "one"}, [])


def test_heard_at_moves_with_every_report_and_is_not_a_change_of_duty(hub):
    start = arrived(hub)
    changed = hub.mine()["updated_at"]
    hub.wait(11 * H)
    confirm(hub, start)
    assert heard(hub) == {"Val": hub.clock()}
    assert hub.mine()["updated_at"] == changed
    hub.wait(H)
    hub.r.report_area(hub.id["val"], "p1", {"inside": True, "seq": hub.nxt(None), "age_s": 0})
    assert heard(hub) == {"Val": hub.clock()} and hub.mine()["on"]


def test_a_duty_by_hand_says_no_heard_at(hub):
    hub.duty(True, who="casey", phone="c1")
    assert hub.r.duty(hub.id["casey"], "c1")["items"][0].get("heard_at") is None


def test_leaving_after_days_of_silence_still_ends_it(hub):
    arrived(hub)
    hub.wait(3 * 24 * H)
    left = hub.clock()
    hub.at("")
    assert hub.mine()["until"] == left + 2 * MIN
    hub.wait(2 * MIN)
    assert not hub.mine()["on"]


def test_an_out_that_arrives_very_late_still_counts_and_an_in_does_not(hub):
    arrived(hub)
    hub.wait(30 * H)
    assert hub.at("", ago=20 * H, age=20 * H, inside=False)["result"] == "applied"
    assert not hub.mine()["on"]
    assert hub.at(ago=13 * H, age=13 * H)["result"] == "superseded"
    assert not hub.mine()["on"]


def stored(hub):
    return json.loads(hub.blob.data)


def test_what_a_hub_from_before_this_reads(hub):
    """It drops a record by "until", which it requires to be a number."""
    arrived(hub)
    record = stored(hub)["auto"][hub.id["val"]]
    assert record["left"] is None and record["until"] == record["there"] + 12 * H


def test_a_record_of_a_hub_from_before_this_has_no_end_while_they_are_there(hub):
    start = arrived(hub)
    state = stored(hub)
    state["auto"][hub.id["val"]]["until"] = hub.clock() + MIN
    state["n"] += 1
    hub.blob.put(json.dumps(state).encode(), hub.blob.get()[1])
    hub.wait(H)
    assert hub.mine()["on"] and hub.mine()["since"] == start and hub.mine()["until"] is None


def test_a_leaving_stored_with_thirty_minutes_is_brought_to_two(hub):
    arrived(hub)
    hub.wait(H)
    left = hub.clock()
    hub.at("")
    state = stored(hub)
    state["auto"][hub.id["val"]]["until"] = left + 30 * MIN
    state["n"] += 1
    hub.blob.put(json.dumps(state).encode(), hub.blob.get()[1])
    hub.wait(10)
    assert hub.mine()["until"] == left + 2 * MIN


def test_a_duty_by_hand_that_ran_out_at_the_firehouse_is_taken_over(hub):
    start = hub.clock()
    hub.at()
    hub.duty(True, until=start + 2 * H)
    hub.wait(2 * H - 1)
    assert "auto" not in hub.mine() and hub.mine()["until"] == start + 2 * H
    hub.wait(1)
    mine = hub.mine()
    assert mine["auto"] and mine["since"] == start and mine["place"]["id"] == "one"
    assert mine["until"] is None
    assert [x["person"]["name"] for x in hub.r.duty(hub.id["casey"], "c1")["items"]] == ["Val"]


def test_taken_over_at_once_though_they_arrived_just_before_it_ran_out(hub):
    hub.duty(True, until=hub.clock() + H)
    hub.wait(H - MIN)
    hub.at()
    assert "auto" not in hub.mine()
    hub.wait(MIN)
    assert hub.mine()["auto"]


def test_arriving_after_it_ran_out_waits_the_two_minutes(hub):
    hub.duty(True, until=hub.clock() + H)
    hub.wait(H + MIN)
    hub.at()
    hub.wait(MIN)
    assert not hub.mine()["on"]
    hub.wait(MIN)
    assert hub.mine()["auto"]


def test_nothing_takes_over_for_someone_who_has_left(hub):
    hub.at()
    hub.duty(True, until=hub.clock() + H)
    hub.wait(30 * MIN)
    hub.at("")
    hub.wait(31 * MIN)
    assert not hub.mine()["on"]


def test_a_silent_phone_that_last_said_it_was_there_takes_over_however_long_ago(hub):
    start = hub.clock()
    hub.at()
    hub.duty(True, until=start + 24 * H)
    hub.wait(25 * H)
    assert hub.mine()["auto"] and hub.mine()["since"] == start


def test_silence_never_ends_a_duty_set_by_hand(hub):
    arrived(hub)
    until = hub.clock() + 3 * 24 * H
    hub.duty(True, until=until)
    hub.wait(2 * 24 * H)
    assert hub.mine()["until"] == until and "auto" not in hub.mine()


def test_off_by_hand_holds_after_a_silence_too(hub):
    start = arrived(hub)
    hub.duty(False)
    hub.wait(30 * H)
    confirm(hub, start)
    hub.wait(10 * MIN)
    assert not hub.mine()["on"]


def test_the_duty_by_location_that_took_over_survives_a_hand_over(hub, tmp_path):
    hub.at()
    hub.duty(True, until=hub.clock() + H)
    hub.wait(H)
    other = R.Responders(hub.mdb, R.CadPeople(hub.cad.store), R.CadCalls(hub.cad.store), hub.blob, hub.clock,
                         places=lambda: SITES, auto=lambda: True)
    other.reconcile()
    assert other.duty(hub.id["val"], "p1")["mine"]["auto"]


@pytest.mark.parametrize("sharing", ["paused", "off"])
def test_paused_or_off_ends_it_at_once(hub, sharing):
    arrived(hub)
    hub.share(sharing)
    assert not hub.mine()["on"]


def test_revoking_the_phone_or_deactivating_ends_it_at_once(hub):
    arrived(hub)
    hub.r.device_revoked("p1")
    assert not hub.mine()["on"]
    hub.share()
    arrived(hub)
    hub.r.forget(hub.id["val"])
    assert not hub.mine()["on"]


def test_off_by_hand_holds_until_they_have_left_and_come_back(hub):
    start = arrived(hub)
    hub.duty(False)
    hub.wait(H)
    hub.at(ago=hub.clock() - start)
    hub.wait(10 * MIN)
    assert not hub.mine()["on"]
    hub.at("")
    hub.wait(20 * MIN)
    hub.at()
    hub.wait(2 * MIN)
    assert hub.mine()["auto"]


def test_on_by_hand_is_never_changed_by_arriving_or_leaving(hub):
    hub.duty(True, until=hub.clock() + 2 * H)
    until = hub.mine()["until"]
    hub.at()
    hub.wait(10 * MIN)
    hub.at("")
    hub.wait(MIN)
    assert hub.mine()["until"] == until and "auto" not in hub.mine()
    # ... and still there when it runs out, they stay on by where they are
    hub.at()
    hub.wait(3 * H)
    assert hub.mine()["auto"]


def test_go_on_duty_over_an_automatic_one_makes_it_theirs(hub):
    arrived(hub)
    hub.at("")
    hub.duty(True)
    assert "auto" not in hub.mine() and hub.mine()["until"] == hub.clock() + 24 * H
    hub.wait(H)
    assert hub.mine()["on"]


def test_an_older_hand_tap_from_another_phone_still_loses_to_the_newer_hand(hub):
    hub.duty(False, phone="p2")
    hub.clock.t += MIN
    hub.at()
    hub.wait(2 * MIN)
    assert hub.duty(True, age=H, phone="p3")["result"] == "superseded"
    assert hub.mine()["auto"]
    # ... and one newer than it wins over the automatic duty, though that was written after the tap
    assert hub.duty(False, age=MIN, phone="p3")["result"] == "applied"
    assert not hub.mine()["on"]


def test_without_both_flags_nothing_is_set(hub):
    hub.on = False
    hub.at()
    hub.wait(H)
    assert not hub.mine()["on"]
    assert [r["kind"] for r in hub.r.regions()] == []


def test_a_report_without_a_firehouse_changes_no_duty(hub):
    hub.report()
    hub.wait(H)
    assert not hub.mine()["on"]


def test_an_unknown_firehouse_is_none_and_nothing_else_can_be_sent(hub):
    hub.at("elsewhere")
    hub.wait(10 * MIN)
    assert not hub.mine()["on"]
    for body in ({"inside": True, "at": "one"}, {"inside": True, "for_s": 1}, {"inside": True, "lat": 10},
                 {"inside": True, "at": "one", "for_s": -1}, {"inside": True, "at": 5, "for_s": 1}):
        with pytest.raises(R.Invalid):
            hub.r.report_area(hub.id["val"], "p1", {**body, "seq": 99, "age_s": 0})


def test_hub_sqlite_holds_nothing_of_anyones_comings_and_goings(hub):
    """After a day of them, and after switching off: no firehouse, no time of arriving or leaving, not one duty row."""
    for _ in range(4):
        hub.at("two")
        hub.wait(H)
        hub.at("")
        hub.wait(2 * H)
    hub.at("two")
    hub.wait(H)
    assert hub.mine()["auto"]

    def nothing():
        dump = "\n".join(hub.mdb.db.iterdump())
        assert "Station 2" not in dump and '"two"' not in dump and "arrived" not in dump
        assert hub.mdb.db.execute("SELECT COUNT(*) FROM responder_changes").fetchone()[0] == 0

    nothing()
    assert json.loads(hub.blob.data)["auto"][hub.id["val"]]["place"]["id"] == "two"
    hub.share("off")
    nothing()
    stored = json.loads(hub.blob.data)
    assert stored["auto"] == {} and stored["people"] == {} and "two" not in hub.blob.data.decode()


def test_others_are_told_neither_when_it_ends_nor_when_they_were_found(hub):
    arrived(hub)
    hub.at("")
    items = hub.r.duty(hub.id["casey"], "c1")["items"]
    assert items[0]["until"] is None and items[0]["place"]["id"] == "one" and hub.mine()["until"] == hub.clock() + 2 * MIN
    hub.at()
    assert set(hub.r.area(hub.id["casey"], "c1")["items"][0]) == {"person", "heard_at"}
    assert set(hub.r.area(hub.id["val"], "p1")["items"][0]) == {"person", "heard_at", "reported_at"}


def test_switching_area_off_hides_it_at_once_and_ends_it(hub):
    arrived(hub)
    hub.on = False
    assert not hub.mine()["on"] and hub.r.duty(hub.id["casey"], "c1")["items"] == []
    hub.wait(MIN)
    assert json.loads(hub.blob.data)["auto"] == {}


def test_out_of_the_area_ends_it_like_leaving(hub):
    arrived(hub)
    hub.report(inside=False)
    assert hub.mine()["until"] == hub.clock() + 2 * MIN


def test_a_county_call_our_page_joined_holds_it(hub):
    arrived(hub)
    iid = hub.call()
    calls = R.CadCalls(hub.cad.store)
    joined = calls._q
    calls._q = lambda sql, args: [{"incident_id": iid}] if "source_reports" in sql else joined(sql, args)
    hub.r.department = lambda since: calls.department(since, [])
    left = hub.clock()
    hub.at("")
    assert hub.mine()["until"] == left + 4 * H


def test_an_ended_duty_does_not_come_back(hub):
    arrived(hub)
    hub.at("")
    hub.page()
    hub.r.department = lambda since: []
    hub.wait(31 * MIN)
    assert not hub.mine()["on"]
    hub.r.department = lambda since: R.CadCalls(hub.cad.store).department(since, [])
    hub.wait(MIN)
    assert not hub.mine()["on"]


def test_signing_out_and_reading_wait_for_no_store(hub):
    arrived(hub)
    hub.blob.fail = True
    hub.r.device_revoked("p1")
    assert not hub.mine()["on"]


def test_the_apps_are_told_when_who_is_in_changes(hub):
    hub.pinged.clear()
    hub.at()
    hub.at()
    assert len(hub.pinged) == 1
    hub.at("", inside=False)
    hub.share("off")
    assert len(hub.pinged) == 2


def square(lat, lon, size):
    """By its south-west corner."""
    return {"type": "Polygon", "coordinates": [[[lon, lat], [lon + size, lat], [lon + size, lat + size], [lon, lat + size], [lon, lat]]]}


def test_the_circles_cover_the_district_around_the_first_firehouse_only(hub):
    home, county = square(9.99, 19.99, 0.02), square(9.0, 19.0, 3.0)
    hub.r.district = lambda: [county, home]
    assert [r["kind"] for r in hub.r.regions()] == ["firehouse", "firehouse"]      # worked out in the background
    hub.r.work_out_circles()
    regions = hub.r.regions()
    assert len(regions) <= 20 and [r["id"] for r in regions[:2]] == ["one", "two"]
    circles = [r for r in regions if r["kind"] == "area"]
    assert circles and max(r["radius_m"] for r in circles) < 2000
    covered = [(lat, lon) for i in range(10) for j in range(10) for lat, lon in [(9.991 + i * 0.002, 19.991 + j * 0.002)]
               if any(((lat - c["lat"]) * 111_320) ** 2 + ((lon - c["lon"]) * 109_600) ** 2 <= c["radius_m"] ** 2
                      for c in circles)]
    assert len(covered) >= 97
    assert hub.r.regions() == regions
    assert area_circles.around([home], 0, 0) is None


def test_only_the_apps_stream_hears_of_the_area(tmp_path):
    """The `area` event: empty, no id, nothing in the change log."""
    from sizeup.api.v1.changelog import AREA_PING, ChangeLog, Feed
    from sizeup.api.v1.stream import Body, StreamPlan
    log = ChangeLog(tmp_path / "changes.sqlite", None)
    feed = Feed(log, [], lambda: True)
    feed.visible, feed.valid = lambda p, c: True, lambda p: True
    plan = StreamPlan(feed, None, None)
    plan.allowed = lambda: True
    out = []

    def write(data):
        out.append(data)
        if b"event: hello" in data:
            feed.area_changed()

    Body(plan, lambda: None, lambda: False).run(write, lambda: any(f"event: {AREA_PING}".encode() in d for d in out))
    assert b"event: area\ndata: {}\n\n" in out
    assert log.head() == 0


def test_the_s3_object_is_written_by_compare_and_swap_and_never_in_a_versioned_bucket():
    from sizeup.area_blob import S3AreaBlob

    class Refused(Exception):
        def __init__(self, code):
            self.response = {"Error": {"Code": code}}

    class S3:
        def __init__(self, versioning=None):
            self.versioning, self.calls = versioning, []

        def get_bucket_versioning(self, Bucket):
            return {"Status": self.versioning} if self.versioning else {}

        def get_object(self, Bucket, Key):
            raise Refused("NoSuchKey")

        def put_object(self, **kw):
            self.calls.append(kw)
            if kw.get("IfMatch") == "old":
                raise Refused("PreconditionFailed")
            return {"ETag": "new"}

    s3 = S3()
    blob = S3AreaBlob("example", s3)
    assert blob.get() == (None, None) and blob.put(b"{}", None) == "new" and s3.calls[0]["IfNoneMatch"] == "*"
    with pytest.raises(R.BlobChanged):
        blob.put(b"{}", "old")
    with pytest.raises(RuntimeError):
        S3AreaBlob("example", S3("Enabled")).get()
    with pytest.raises(RuntimeError):
        S3AreaBlob("example", S3("Suspended")).get()


def test_a_store_that_is_down_holds_up_nothing_else_of_the_hubs_look(hub):
    from sizeup.api.v1.responding import ResponderService
    logs, settled = [], []
    hub.r.settle = lambda: settled.append(1)
    hub.blob.fail = True
    service = ResponderService(hub.r, hub.cad, lambda: True, logs.append)
    service.turn()
    assert settled == [1] and logs == ["responders: Unavailable"]


def test_the_change_log_follows_the_list_with_an_automatic_and_a_hand_duty(hub):
    from types import SimpleNamespace
    from sizeup.api.v1 import changelog
    said = []
    reads = SimpleNamespace(responders=lambda: SimpleNamespace(responders=hub.r))
    follow = changelog.DutyFollow(reads, lambda feature: True, said.append, hub.clock)
    none = follow({})
    arrived(hub)
    automatic = follow({})
    hub.duty(who="casey", phone="c1")
    both = follow({})
    assert not follow.failed and said == [] and len({none["roster"], automatic["roster"], both["roster"]}) == 3
    assert follow.due is not None                                    # the hand one's end is still watched
    hub.share("off")
    hand = follow({})
    hub.duty(False, who="casey", phone="c1")
    assert not follow.failed and len({both["roster"], hand["roster"], follow({})["roster"]}) == 3


def test_the_duty_rev_is_keyed_by_the_process(hub, monkeypatch):
    from types import SimpleNamespace
    from sizeup.api.v1 import changelog
    reads = SimpleNamespace(responders=lambda: SimpleNamespace(responders=hub.r))
    hub.duty()
    before = changelog.DutyFollow(reads, lambda feature: True)({})
    assert before == changelog.DutyFollow(reads, lambda feature: True)({})
    monkeypatch.setattr(changelog, "_DUTY_KEY", b"another process's")
    assert changelog.DutyFollow(reads, lambda feature: True)({}) != before       # one change: the apps read again


def test_twenty_reports_at_once_are_all_taken(hub):
    class Slow(type(hub.blob)):
        def __init__(self):
            super().__init__()
            self.mu = threading.Lock()

        def get(self):
            time.sleep(0.03)                # (a healthy store: 30 ms a call)
            with self.mu:
                return super().get()

        def put(self, data, tag):
            time.sleep(0.03)
            with self.mu:
                return super().put(data, tag)

    slow = Slow()
    slow.data, slow.tag, slow.puts = hub.blob.data, hub.blob.tag, hub.blob.puts
    hub.r.blob = slow
    refused = []

    def report(n):
        try:                                    # (once, as a phone that has no timer does)
            hub.r.report_area(hub.id["val"], "p1", {"inside": True, "seq": next(seqs), "age_s": 0})
        except R.ResponderError as e:
            refused.append(e)

    seqs = itertools.count(100)
    threads = [threading.Thread(target=report, args=(n,)) for n in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert refused == []


def test_automatic_answers_and_automatic_duty_leave_each_others_hand_alone(hub):
    """#1334 with #1275: an automatic answer never replaces one by hand, nor an automatic duty the duty set by hand."""
    hub.duty(True, until=hub.clock() + 2 * H)
    until = hub.mine()["until"]
    iid = hub.call()
    hub.r.set_response(hub.id["val"], "p1", iid, {"status": "not_coming", "seq": hub.nxt(None), "age_s": 0})
    out = hub.r.set_response(hub.id["val"], "p2", iid, {"status": "responding", "to": "station", "auto": True,
                                                        "seq": hub.nxt(None), "age_s": 0}, True)
    hub.at()
    hub.wait(10 * MIN)
    assert out["result"] == "superseded" and out["current"]["status"] == "not_coming"
    assert hub.mine()["until"] == until and "auto" not in hub.mine()


def test_an_acknowledgement_is_neither_an_answer_nor_a_word_on_duty(hub):
    """#1349 with #1275: acknowledging a notice leaves automatic duty standing and lists no answer."""
    arrived(hub)
    mine = hub.mine()
    iid = hub.call()
    hub.r.acknowledge(hub.id["val"], "p1", iid, {"seq": hub.nxt(None), "age_s": 0}, True)
    hub.wait(MIN)
    assert hub.mine() == mine and hub.listed(iid) == []
    assert hub.r.glance([iid]) == {} and not hub.r.answered()


def test_titles_go_with_the_duty_list_and_the_end_still_stays_the_persons(hub):
    """#1273 with #1275."""
    hub.r.people = type(hub.r.people)(hub.cad.store, hub.cad)
    hub.cad.profiles = True
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET rank = 'captain' WHERE id = ?", (int(hub.id["val"]),))
    arrived(hub)
    item = hub.r.duty(hub.id["casey"], "c1")["items"][0]
    assert item["until"] is None and item["person"].keys() > {"id", "name", "callsign"}


def test_a_store_that_hangs_holds_only_a_few_of_the_apps_request_slots(hub):
    hangs, inside = threading.Event(), threading.Event()
    real = hub.blob.get

    def get():
        inside.set()
        hangs.wait(30)
        return real()

    hub.blob.get = get
    answers = []
    started = time.monotonic()

    def report():
        try:
            hub.r.report_area(hub.id["val"], "p1", {"inside": True, "seq": hub.nxt(None), "age_s": 0})
            answers.append("taken")
        except R.Busy as e:
            answers.append((e.retry_after_s, time.monotonic() - started))

    threads = [threading.Thread(target=report) for _ in range(8)]
    for t in threads:
        t.start()
    inside.wait(10)
    for _ in range(300):
        if len(answers) >= 8 - R.WRITERS:
            break
        time.sleep(0.02)
    turned_away = list(answers)
    hangs.set()
    for t in threads:
        t.join(30)
    # the extra ones gave their request slots back after about PLACE_WAIT_S, while the store still hung
    assert [a for a, _ in turned_away] == [R.BUSY_RETRY_S] * (8 - R.WRITERS)
    assert all(R.PLACE_WAIT_S - 0.1 <= took < R.PLACE_WAIT_S + 2 for _, took in turned_away), turned_away


@pytest.mark.parametrize("after_leaving", [False, True])
def test_taken_off_by_somebody_else_holds_until_they_have_left_and_come_back(hub, after_leaving):
    start = arrived(hub)
    iid = hub.page()
    hub.wait(H)
    if after_leaving:
        hub.at("")                                            # held by the call
    assert hub.r.end_duty(hub.id["val"], "Jordan") is None
    assert not hub.mine()["on"]
    if not after_leaving:
        confirm(hub, start)
        hub.wait(10 * MIN)
        assert not hub.mine()["on"]
        hub.at("")
        hub.wait(20 * MIN)
    hub.wait(MIN)
    hub.at()
    hub.wait(2 * MIN)
    assert hub.mine()["on"] and hub.mine()["auto"]


def close(hub, iid, status="closed"):
    with hub.cad.store.tx() as db:
        db.execute("UPDATE incidents SET status = ?, closed_at = ? WHERE id = ?", (status, hub.clock(), iid))


@pytest.mark.parametrize("leaves", ["before both", "after both"])
def test_a_second_card_left_waiting_does_not_hold_for_hours(hub, leaves):
    """A call, a second page for it that makes its own card which nobody accepts, the call closed: left before that,
    off 30 minutes after the close; left after, no longer than 30 minutes after the second card was made."""
    arrived(hub)
    first = hub.page()
    hub.wait(10 * MIN)
    if leaves == "before both":
        hub.at("")
    second_made = hub.clock()
    hub.page("queued")
    hub.wait(5 * MIN)
    close(hub, first)
    closed = hub.clock()
    hub.wait(5 * MIN)
    if leaves == "after both":
        left = hub.clock()
        hub.at("")
        end = max(left + 2 * MIN, second_made + 30 * MIN)
    else:
        end = max(closed, second_made) + 30 * MIN
    assert hub.mine()["until"] == end
    hub.wait(end - hub.clock())
    assert not hub.mine()["on"]


def test_a_crew_that_leaves_before_the_card_is_accepted_stays_on_and_accepted_late_it_is_a_call(hub):
    arrived(hub)
    made = hub.clock()
    iid = hub.page("queued")
    hub.wait(3 * MIN)
    left = hub.clock()
    hub.at("")
    assert hub.mine()["until"] == made + 30 * MIN
    hub.wait(20 * MIN)
    with hub.cad.store.tx() as db:
        db.execute("UPDATE incidents SET status = 'pending', accepted_at = ? WHERE id = ?", (hub.clock(), iid))
    hub.wait(MIN)
    assert hub.mine()["until"] == left + 4 * H


@pytest.mark.parametrize("what", ["a unit on it", "dismissed", "joined into the call"])
def test_a_card_not_accepted_with_a_unit_on_it_or_done_away_with(hub, what):
    arrived(hub)
    first = hub.page()
    second = hub.page("queued")
    left = hub.clock()
    hub.at("")
    hub.wait(MIN)
    close(hub, first)
    closed = hub.clock()
    if what == "a unit on it":
        with hub.cad.store.tx() as db:
            db.execute("INSERT INTO assignments (incident_id, unit_id, assigned_at) VALUES (?, 1, ?)", (second, left))
        assert hub.mine()["until"] == left + 4 * H
    else:
        hub.cad.store.dismiss(second, into=first if what == "joined into the call" else None)
        hub.wait(MIN)
        assert hub.mine()["until"] == closed + 30 * MIN
