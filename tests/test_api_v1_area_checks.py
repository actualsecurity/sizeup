"""What phones say their automatic duty checks found (#1680, sizeup/areachecks.py): the wire shape, who may send, what is
kept and for how long, and that the area's own writes are not touched. Invented people."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from sizeup.areachecks import BATCH, KEEP, KEEP_S, AreaChecks
from sizeup.cloud.hubstore import MonitorDb
from sizeup.responders import AreaOff, Invalid, OtherDevice
from tests.test_api_v1_responders_spec import errors, load


class Responders:
    """The few things AreaChecks asks of sizeup.responders.Responders."""

    def __init__(self, path):
        self.mdb, self.now, self.active = MonitorDb(path), 1_767_000_000.0, {"1", "2"}
        self.consent = {"1": {"sharing": "on", "device": "p1"}, "2": {"sharing": "on", "device": "p2"}}
        self.people = SimpleNamespace(active=lambda: self.active)

    def clock(self):
        return self.now

    def _leader(self):
        pass

    def _person(self, person):
        pass

    def _sharing(self, person):
        return self.consent.get(person)

    def _sites(self):
        return [{"id": "example-engine-1", "name": "Example Engine Co. 1"}]

    def _rows(self, sql, args=()):
        with self.mdb._lock:
            try:
                return self.mdb.db.execute(sql, args).fetchall()
            except Exception as e:  # noqa: BLE001
                if "no such table" in str(e):
                    return []
                raise


@pytest.fixture
def kept(tmp_path):
    return AreaChecks(Responders(tmp_path / "hub.sqlite"))


def check(n=1, age=10, **more):
    return {"id": n, "age_s": age, "woke": "circle", "found": "outside", "told": "taken", "app": "1.0 (7)", **more}


def send(kept, *checks, person="1", device="p1"):
    return kept.add(person, device, {"checks": list(checks)})


def test_the_examples_are_taken_and_read_back_newest_first(kept):
    body = load("examples/AreaChecksWrite.yaml")
    assert not errors(load("schemas/AreaChecksWrite.yaml"), body)
    assert kept.add("1", "p1", body) == 2
    new, old = kept.of("1")
    assert (new["event"], new["missing"], new["house"], new["place"]) == ("paused", ["precise"], None, None)
    assert (old["house"], old["place"], old["event"], old["answer"]) == ("example-engine-1", "Example Engine Co. 1",
                                                                         None, None)
    assert old["made_at"] == kept.r.now - 600 and old["received_at"] == kept.r.now


@pytest.mark.parametrize("more", [{"lat": 0.0}, {"lon": 0.0}, {"accuracy": 5}, {"woke": "other"}, {"found": "firehouse"},
                                  {"at": "example-engine-1"}, {"missing": ["gps"]}, {"event": "stopped"},
                                  {"answer": "No Such"}, {"id": 0}, {"id": True}, {"age_s": -1}, {"app": ""}])
def test_anything_else_is_refused_and_nothing_of_the_batch_is_kept(kept, more):
    with pytest.raises(Invalid):
        send(kept, check(1), {**check(2), **more})
    assert kept.of("1") == []


def test_every_missing_word_is_the_specs(kept):
    words = ["always", "precise", "off", "refresh", "low_power"]
    assert load("schemas/AreaChecksWrite.yaml")["properties"]["checks"]["items"]["properties"]["missing"]["items"][
        "enum"] == words
    assert send(kept, check(missing=words)) == 1


def test_a_paused_phone_may_send_and_off_or_another_phone_may_not(kept):
    kept.r.consent["1"]["sharing"] = "paused"
    assert send(kept, check()) == 1
    with pytest.raises(OtherDevice):
        send(kept, check(), device="p9")
    kept.r.consent["1"]["sharing"] = "off"
    with pytest.raises(AreaOff):
        send(kept, check())
    assert kept.of("1") == []


def test_the_same_id_replaces_and_a_batch_is_bounded(kept):
    send(kept, check(1, told="failed"))
    send(kept, check(1, told="taken"))
    assert [c["told"] for c in kept.of("1")] == ["taken"]
    with pytest.raises(Invalid):
        send(kept, *[check(n) for n in range(1, BATCH + 2)])


def test_old_ones_are_not_stored_and_go_after_seven_days(kept):
    assert send(kept, check(1, age=KEEP_S + 1), check(2)) == 1
    kept.r.now += KEEP_S
    assert kept.of("1") == []
    kept.sweep()
    assert kept.r._rows("SELECT 1 FROM area_checks") == []


def test_at_most_so_many_a_person(kept):
    for start in range(0, KEEP + BATCH, BATCH):
        send(kept, *[check(start + i + 1, age=10_000 - start - i) for i in range(BATCH)])
    send(kept, check(1), person="2", device="p2")
    assert len(kept.of("1")) == KEEP and len(kept.of("2")) == 1
    assert kept.r._rows("SELECT COUNT(*) FROM area_checks WHERE person = '1'") == [(KEEP,)]


@pytest.mark.parametrize("how", ["off", "deactivated"])
def test_off_for_good_or_deactivated_takes_them(kept, how):
    send(kept, check())
    if how == "off":
        kept.r.consent["1"]["sharing"] = "off"
    else:
        kept.r.active = {"2"}
    assert kept.of("1") == []
    kept.sweep()
    assert kept.r._rows("SELECT 1 FROM area_checks") == []


def test_forget_before_anything_was_written(kept):
    kept.forget("1")
    assert kept.of("1") == []
