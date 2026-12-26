"""Automatic duty (#1275, docs/mobile-api.md section 10.3): every row of its table, and by hand wins. Invented people,
places and calls."""
from __future__ import annotations

import json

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
        self.r.auto = True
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
            return db.execute("INSERT INTO incidents (number, type, status, created_at, source, source_ref) VALUES "
                              "('T-9', 'STRU', ?, ?, 'monitor', ?)", (status, self.clock(), f"monitor:{self.clock()}")).lastrowid


@pytest.fixture
def hub(tmp_path):
    return Auto(tmp_path)


def arrived(hub):
    start = hub.clock()
    hub.at()
    hub.wait(5 * MIN)
    assert hub.mine()["on"]
    return start


def test_on_five_minutes_after_arriving(hub):
    start = hub.clock()
    hub.at()
    hub.wait(4 * MIN)
    assert not hub.mine()["on"]
    hub.wait(MIN)
    mine = hub.mine()
    assert mine["auto"] and mine["since"] == start and mine["until"] == start + 24 * H
    assert mine["place"] == {"id": "one", "name": "Station 1"}
    items = hub.r.duty(hub.id["casey"], "c1")["items"]
    assert [x["person"]["name"] for x in items] == ["Val"] and "auto" not in items[0]


def test_a_late_report_of_an_arrival_counts_from_the_arrival(hub):
    hub.at(ago=20 * MIN)
    assert hub.mine()["since"] == hub.clock() - 20 * MIN


def test_a_short_visit_never_starts_or_ends_at_once(hub):
    hub.at()
    hub.wait(3 * MIN)
    hub.at("")
    hub.wait(10 * MIN)
    assert not hub.mine()["on"]
    arrived(hub)
    # the report of leaving comes late: it was 2 minutes after arriving
    hub.at("", ago=3 * MIN)
    assert not hub.mine()["on"]


def test_off_thirty_minutes_after_leaving_and_back_inside_carries_on(hub):
    start = arrived(hub)
    hub.wait(H)
    left = hub.clock()
    hub.at("")
    assert hub.mine()["until"] == left + 30 * MIN
    hub.wait(20 * MIN)
    hub.at()
    assert hub.mine()["until"] == start + 24 * H and hub.mine()["since"] == start
    hub.wait(H)
    hub.at("", inside=False)
    hub.wait(31 * MIN)
    assert not hub.mine()["on"]


def test_a_department_call_holds_it_and_never_past_four_hours(hub):
    arrived(hub)
    hub.wait(H)
    left = hub.clock()
    hub.at("")
    hub.wait(10 * MIN)
    iid = hub.page()
    hub.wait(MIN)
    assert hub.mine()["until"] == left + 4 * H
    hub.wait(H)
    hub.set_status(iid, "closed")
    closed = hub.clock()
    hub.wait(MIN)
    assert hub.mine()["until"] == closed + 30 * MIN
    hub.wait(30 * MIN)
    assert not hub.mine()["on"]


def test_a_call_that_is_not_the_departments_holds_nothing(hub):
    arrived(hub)
    left = hub.clock()
    hub.at("")
    hub.call()
    hub.wait(MIN)
    assert hub.mine()["until"] == left + 30 * MIN


def test_a_long_call_ends_at_four_hours(hub):
    arrived(hub)
    hub.page()
    hub.at("")
    hub.wait(4 * H + MIN)
    assert not hub.mine()["on"]


def test_another_firehouse_changes_the_place_after_five_minutes(hub):
    start = arrived(hub)
    hub.wait(H)
    hub.at("")
    hub.wait(10 * MIN)
    there = hub.clock()
    hub.at("two")
    assert hub.mine()["place"]["id"] == "one"
    hub.wait(5 * MIN)
    mine = hub.mine()
    assert mine["place"]["id"] == "two" and mine["since"] == start and mine["until"] == there + 24 * H


def test_it_ends_after_a_day_and_the_same_stay_starts_no_other(hub):
    start = arrived(hub)
    hub.wait(24 * H)
    assert not hub.mine()["on"]
    hub.at(ago=hub.clock() - start)
    hub.wait(10 * MIN)
    assert not hub.mine()["on"]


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
    hub.wait(5 * MIN)
    assert hub.mine()["auto"]


def test_on_by_hand_is_never_changed_by_arriving_or_leaving(hub):
    hub.duty(True, until=hub.clock() + 2 * H)
    until = hub.mine()["until"]
    hub.at()
    hub.wait(10 * MIN)
    hub.at("")
    hub.wait(MIN)
    assert hub.mine()["until"] == until and "auto" not in hub.mine()
    # a stay that began while that ran starts nothing after it either
    hub.at()
    hub.wait(3 * H)
    assert not hub.mine()["on"]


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
    hub.wait(5 * MIN)
    assert hub.duty(True, age=H, phone="p3")["result"] == "superseded"
    assert hub.mine()["auto"]
    # ... and one newer than it wins over the automatic duty, though that was written after the tap
    assert hub.duty(False, age=MIN, phone="p3")["result"] == "applied"
    assert not hub.mine()["on"]


def test_without_both_flags_nothing_is_set(hub):
    hub.r.auto = False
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


def test_where_a_phone_is_stays_out_of_hub_sqlite(hub):
    hub.at("two")
    dump = "\n".join(hub.mdb.db.iterdump())
    assert "Station 2" not in dump and '"two"' not in dump
    assert json.loads(hub.blob.data)["people"][hub.id["val"]]["house"] == "two"


def test_the_apps_are_told_when_who_is_in_changes(hub):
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
        if f"event: {AREA_PING}".encode() in data:
            feed.close()

    Body(plan, lambda: None, lambda: False).run(write)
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
