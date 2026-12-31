"""What phones say their automatic duty checks found (#1680, sizeup/areachecks.py): the wire shape, who may send, what is
kept and for how long, and that the area's own writes are not touched. Invented people."""
from __future__ import annotations

import itertools
import json
from types import SimpleNamespace

import pytest

from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.switches import Switches
from sizeup.api.v1.wire import make_responders
from sizeup.areachecks import BATCH, KEEP, KEEP_S, AreaChecks
from sizeup.cloud.hubstore import MonitorDb
from sizeup.responders import AreaOff, Invalid, OtherDevice
from tests.test_access import hub, jwks, keys  # noqa: F401 - fixtures
from tests.test_api_v1_responders_spec import errors, load
from tests.test_cloud import hub_cfg
from tests.test_console_responders import Console
from tests.test_responders import Blob
from tests.test_roles import AMY, CASEY, DEE, JORDAN, VAL


class Responders:
    """The few things AreaChecks asks of sizeup.responders.Responders."""

    def __init__(self, path):
        self.mdb, self.now, self.active = MonitorDb(path), 1_767_000_000.0, {"1", "2"}
        self.mdb.db.execute("CREATE TABLE responder_sharing (person TEXT PRIMARY KEY, sharing TEXT, device TEXT)")
        self.share("1", "on", "p1")
        self.share("2", "on", "p2")
        self.people = SimpleNamespace(active=lambda: self.active)

    def clock(self):
        return self.now

    def _leader(self):
        pass

    def _person(self, person):
        pass

    def share(self, person, sharing, device):
        with self.mdb._lock:
            self.mdb.db.execute("INSERT OR REPLACE INTO responder_sharing VALUES (?, ?, ?)", (person, sharing, device))

    def _sharing(self, person):
        rows = self._rows("SELECT sharing, device FROM responder_sharing WHERE person = ?", (person,))
        return dict(zip(("sharing", "device"), rows[0])) if rows else None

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
                                  {"answer": "No Such"}, {"id": 0}, {"id": True}, {"age_s": -1}, {"app": ""},
                                  {"app": "41.00,-73.66"}, {"app": "41.00 -73.66"}, {"app": "-73.66"},
                                  {"app": "41.00 (73.66)"}, {"app": "1.0 (7) 41.0"}])
def test_anything_else_is_refused_and_nothing_of_the_batch_is_kept(kept, more):
    with pytest.raises(Invalid):
        send(kept, check(1), {**check(2), **more})
    assert kept.of("1") == []


@pytest.mark.parametrize("version", ["0.1.0 (3)", "1.0 (7)", "2.4.1", "1.0 ()", "0.1.0 (202612301200)", "1.0-beta"])
def test_versions_are_taken_by_the_hub_and_the_spec_alike(kept, version):
    assert send(kept, check(app=version)) == 1
    assert not errors(load("schemas/AreaChecksWrite.yaml"), {"checks": [check(app=version)]})


def test_only_a_firehouse_of_ours_is_stored(kept):
    send(kept, check(1, found="firehouse", at="41.00,-73.66"), check(2, found="firehouse", at="example-engine-1"))
    stored = "".join(raw for (raw,) in kept.r._rows("SELECT body FROM area_checks"))
    assert "73.66" not in stored
    got = {c["house"]: c["place"] for c in kept.of("1")}
    assert got == {None: None, "example-engine-1": "Example Engine Co. 1"}


@pytest.mark.parametrize("meanwhile", ["off", "other phone"])
def test_consent_is_asked_again_inside_the_write(kept, meanwhile):
    """A sign-out, "off" or another phone between the first look and the write leaves no row."""
    real = kept.r._sites

    def changed():                                             # (read between the two)
        kept.r.share("1", "off" if meanwhile == "off" else "on", "p1" if meanwhile == "off" else "p9")
        return real()
    kept.r._sites = changed
    with pytest.raises(AreaOff if meanwhile == "off" else OtherDevice):
        send(kept, check())
    assert kept.r._rows("SELECT 1 FROM area_checks") == []


def test_every_missing_word_is_the_specs(kept):
    words = ["always", "precise", "off", "refresh", "low_power"]
    assert load("schemas/AreaChecksWrite.yaml")["properties"]["checks"]["items"]["properties"]["missing"]["items"][
        "enum"] == words
    assert send(kept, check(missing=words)) == 1


def test_a_paused_phone_may_send_and_off_or_another_phone_may_not(kept):
    kept.r.share("1", "paused", "p1")
    assert send(kept, check()) == 1
    with pytest.raises(OtherDevice):
        send(kept, check(), device="p9")
    kept.r.share("1", "off", "p1")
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
        kept.r.share("1", "off", "p1")
    else:
        kept.r.active = {"2"}
    assert kept.of("1") == []
    kept.sweep()
    assert kept.r._rows("SELECT 1 FROM area_checks") == []


def test_forget_before_anything_was_written(kept):
    kept.forget("1")
    assert kept.of("1") == []


# -- through the real hub: the v1 write, turning sharing off, and the website's read --------------------------------


class SignIn:
    """The sign-in's revoke hooks, fired as a sign-out, a revoke and people_changed (a deactivation) fire them."""

    def __init__(self):
        self.hooks = []

    def add_revoke_hook(self, fn):
        self.hooks.append(fn)

    def session_live(self, device):
        return True

    def revoke(self, device):
        for fn in self.hooks:
            fn({"id": device, "email": VAL})


class Hub(Console):
    """A real hub with `area` on; the phone's requests go through /api/v1."""

    def __init__(self, keys, hub, tmp_path, also=()):
        super().__init__(keys, hub, tmp_path, feature=False)
        self.flags = {"reads": True, "responders": True, "area": True, **dict.fromkeys(also, True)}
        self.signin, self.said = SignIn(), []
        make_responders(hub_cfg(tmp_path), hub.app, Switches(lambda: True, lambda: self.flags), auth=self.signin,
                        log=self.said.append)
        self.service = self.cad.responders
        self.service.responders.blob = Blob()
        self.ticks = itertools.count(1, 100)

    def phone(self, method, path, body):
        v1 = V1(switches=Switches(lambda: True, lambda: self.flags), cad=self.cad,
                resolver=lambda h: Principal("phone-Val", VAL), limits=Limits(clock=lambda: float(next(self.ticks))))
        raw = json.dumps(body).encode()
        status, out, _, _ = v1.respond(method, path, "", {}, read=lambda n: raw if len(raw) <= n else None)
        return status, json.loads(out)

    def share(self, sharing):
        status, out = self.phone("PUT", "/api/v1/me/area/sharing",
                                 {"sharing": sharing, "seq": next(self.ticks), "age_s": 0})
        assert status == 200, out

    def checks(self, email):
        return self.get(email, f"/api/cad/area/checks?person={self.ids['Val']}")


@pytest.fixture
def real(keys, hub, tmp_path):  # noqa: F811
    return Hub(keys, hub, tmp_path)


def test_admins_read_them_others_do_not_and_the_reading_is_in_their_activity(real):
    real.share("on")
    assert real.phone("PUT", "/api/v1/me/area/checks", {"checks": [check()]})[0] == 200
    for email in (VAL, JORDAN, DEE, "nobody@example.org", None):
        code, raw, _ = real.checks(email)
        assert code in (401, 403) and b"circle" not in raw, email
    for email in (AMY, CASEY):
        code, raw, headers = real.checks(email)
        assert code == 200 and headers["Cache-Control"] == "no-store", email
        out = json.loads(raw)
        assert out["person"] == real.ids["Val"] and [c["woke"] for c in out["checks"]] == ["circle"]
    seen = real.read(AMY, "/api/cad/activity?kind=search")
    assert f"Automatic duty checks of person {real.ids['Val']}: 1" in json.dumps(seen)
    assert real.get(AMY, "/api/cad/area/checks?person=x")[0] == 400


def test_turning_sharing_off_through_the_hub_deletes_the_persons_checks(real):
    real.share("on")
    real.phone("PUT", "/api/v1/me/area/checks", {"checks": [check()]})
    real.share("paused")
    assert real.phone("PUT", "/api/v1/me/area/checks", {"checks": [check(2)]})[0] == 200
    rows = lambda: real.service.responders._rows("SELECT id FROM area_checks ORDER BY id")   # noqa: E731
    assert rows() == [(1,), (2,)]
    real.share("off")
    assert rows() == []                                           # at once, not at the hourly sweep
    status, out = real.phone("PUT", "/api/v1/me/area/checks", {"checks": [check(3)]})
    assert (status, out["error"]["code"]) == (409, "area_off")


def test_a_sign_out_or_a_revoke_deletes_them_at_once(real):
    real.share("on")
    real.phone("PUT", "/api/v1/me/area/checks", {"checks": [check()]})
    rows = lambda: real.service.responders._rows("SELECT id FROM area_checks")   # noqa: E731
    real.signin.revoke("phone-Jordan")                            # somebody else's phone: nothing of hers
    assert rows() == [(1,)]
    real.signin.revoke("phone-Val")
    assert rows() == [] and not [m for m in real.said if "hook" in m]
    status, out = real.phone("PUT", "/api/v1/me/area/checks", {"checks": [check(2)]})
    assert (status, out["error"]["code"]) == (409, "area_off")
