"""The pass for the private storage of the NixOS builds: the hub gives it to a station against its own token (sizeup/cloud/
buildspass.py), the station keeps it for its updater (autoupdate.py Watch). Everything here is made up."""

from __future__ import annotations

import datetime
import json
import stat

import pytest

from sizeup.cloud import autoupdate
from sizeup.cloud.buildspass import BuildsPass

A, B = "a" * 40, "b" * 40


class Sts:
    def __init__(self, clock):
        self.clock, self.asked, self.down = clock, [], False

    def get_caller_identity(self):
        return {"Account": "000000000000"}

    def assume_role(self, **kw):
        if self.down:
            raise RuntimeError("AccessDenied for arn:made-up")
        self.asked.append(kw)
        end = datetime.datetime.fromtimestamp(self.clock() + kw["DurationSeconds"], datetime.UTC)
        return {"Credentials": {"AccessKeyId": f"KEY{len(self.asked)}", "SecretAccessKey": "s", "SessionToken": "t", "Expiration": end}}


def test_one_pass_for_each_station_and_a_new_one_in_time():
    t = [1000.0]
    sts = Sts(lambda: t[0])
    b = BuildsPass(role="reader", sts=sts, clock=lambda: t[0])
    assert b.give("one") == {"key": "KEY1", "secret": "s", "token": "t", "until": 4600}
    t[0] += 500
    assert b.give("one")["key"] == "KEY1" and b.give("two")["key"] == "KEY2"
    t[0] += 1000
    assert b.give("one")["key"] == "KEY3"
    sts.down = True
    t[0] += 3600
    for _ in range(3):
        with pytest.raises(RuntimeError):
            b.give("one")
    sts.down = False
    t[0] += 31
    assert b.give("one")["key"] == "KEY4"
    assert sts.asked[0]["RoleSessionName"] == "station-one" and sts.asked[0]["RoleArn"].endswith(":role/reader")


def test_the_route(tmp_path):
    from tests.test_cloud import HubRun, call, hub_cfg
    h = HubRun(hub_cfg(tmp_path))
    try:
        url, hub = h.url + "/api/station/builds", h.app.hub
        assert call(url)[0] == 404                               # no storage named
        import time
        sts = Sts(time.time)
        hub.builds_pass = BuildsPass(role="reader", sts=sts)
        code, got = call(url)
        assert code == 200 and set(got) == {"key", "secret", "token", "until"}
        from tests.test_cloud import enrol, token_for
        enrol(hub.stations, token_for("st-b"), primary=False)
        assert call(url, token=token_for("st-b"))[0] == 409      # a station this hub doesn't take
        assert call(url, token=None)[0] == 401 and call(url, token="sz1.t.wrong")[0] == 401
        hub.builds_pass, sts.down = BuildsPass(role="reader", sts=sts), True
        code, got = call(url)
        assert code == 503 and "arn" not in json.dumps(got)
    finally:
        h.close()


@pytest.fixture
def watch(tmp_path, monkeypatch):
    monkeypatch.setenv("SIZEUP_BUILDS_PASS", "1")
    w = autoupdate.Watch(own=A, run_dir=str(tmp_path), state_path=str(tmp_path / "state.json"), clock=lambda: w.t, log=print)
    w.t = 1000.0
    w.hub(B)
    w.t += autoupdate.STABLE_S
    w.hub(B)
    return w


def test_a_station_asks_only_when_there_is_something_to_fetch(watch, monkeypatch):
    assert watch.pass_wanted() and not watch.pass_wanted()       # not twice in a row
    watch.t += autoupdate.PASS_AGAIN_S
    assert watch.pass_wanted()
    watch.keep_pass({"key": "k", "secret": "s", "token": "t", "until": watch.t + 3600})
    watch.t += autoupdate.PASS_AGAIN_S
    assert not watch.pass_wanted()
    watch.t += 3600 - autoupdate.PASS_LEFT_S
    assert watch.pass_wanted()
    watch.no_pass()                                              # a hub that has none: rarely asked
    watch.t += 1800
    assert not watch.pass_wanted()
    watch.t += 1800
    assert watch.pass_wanted()
    watch.t += 3600
    monkeypatch.delenv("SIZEUP_BUILDS_PASS")                     # (not a NixOS station)
    assert not watch.pass_wanted()


def test_nothing_to_fetch_no_pass(watch, tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({"equivalent": {B: A}}))
    assert not watch.pass_wanted()
    watch.hub_build = A
    assert not watch.pass_wanted()


def test_the_pass_is_for_the_updater_alone_and_wakes_it(watch, tmp_path):
    (tmp_path / "update-wanted").unlink()
    watch.keep_pass({"key": "k", "secret": "s", "token": "t", "until": watch.t + 3600})
    f = tmp_path / "builds-pass"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600 and json.loads(f.read_text())["token"] == "t"
    watch.hub(B)
    assert (tmp_path / "update-wanted").read_text().strip() == B
    watch.keep_pass({"error": "x"})                              # not a pass: the one there stays
    assert json.loads(f.read_text())["token"] == "t"
