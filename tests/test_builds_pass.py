"""The pass for the private storage of the NixOS builds: the hub gives it to a station against its own token (sizeup/cloud/
buildspass.py), the station keeps it for its updater (autoupdate.py Watch). Everything here is made up."""

from __future__ import annotations

import datetime
import json
import stat
import time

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
        assert call(url, token=token_for("st-b"))[0] == 200      # one this hub doesn't take keeps up to date too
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


def test_a_station_the_hub_does_not_take_keeps_up_to_date_too(tmp_path, monkeypatch):
    from sizeup.cloud.client import HubClient, HubError
    from sizeup.cloud.station import StationLink
    from tests.test_cloud import HubRun, enrol, hub_cfg, token_for
    from tests.test_station_view import status
    monkeypatch.setenv("SIZEUP_BUILDS_PASS", "1")
    h = HubRun(hub_cfg(tmp_path))
    try:
        hub = h.app.hub
        hub.build, hub.builds_pass = B, BuildsPass(role="reader", sts=Sts(time.time))
        enrol(hub.stations, token_for("st-b"), primary=False)
        client = HubClient(h.url, token_for("st-b"))
        run = tmp_path / "run"
        run.mkdir()
        link = object.__new__(StationLink)
        link.log, link._client = print, lambda timeout: client
        link.updates = autoupdate.Watch(own=A, run_dir=str(run), state_path=str(run / "state.json"), clock=lambda: link.t, log=print)
        link.t = time.time()
        monkeypatch.setattr(link, "_ask_pass", lambda: link.updates.pass_wanted() and link._builds_pass(), raising=False)
        for _ in range(2):
            with pytest.raises(HubError) as e:
                client.request("POST", "/api/station/state", {"at": 1.0, "status": status(id="st-b")})
            link._not_taken(e.value)
            link.t += autoupdate.STABLE_S + 1
        assert link.not_taken and (run / "update-wanted").read_text().strip() == B
        assert json.loads((run / "builds-pass").read_text())["key"] == "KEY1"
        assert json.loads((run / "update-turn").read_text())["on"] is False
        with pytest.raises(HubError) as e:                       # a token under the wrong id: a mistake, nothing for it
            client.request("POST", "/api/station/state", {"at": 1.0, "status": status(id="st-c")})
        assert "build" not in e.value.body
    finally:
        h.close()


def test_other_refusals_say_nothing_about_a_build(monkeypatch):
    from sizeup.cloud.client import HubError
    from sizeup.cloud.station import StationLink
    link = object.__new__(StationLink)
    link.not_taken = False
    monkeypatch.delenv("SIZEUP_BUILDS_PASS", raising=False)      # today's station: as ever, whatever the hub says
    link._not_taken(HubError("no", 409, reason="multi_station_off", body={"build": B}))
    assert not link.not_taken
    monkeypatch.setenv("SIZEUP_BUILDS_PASS", "1")
    for e in (HubError("no", 0), HubError("no", 401, reason="token_revoked", body={"build": B}), HubError("no", 503, body={"build": B})):
        link._not_taken(e)                                       # (no Watch here: touching it would raise)
    assert not link.not_taken
