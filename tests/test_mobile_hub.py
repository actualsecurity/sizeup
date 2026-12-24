"""tools/mobile_hub.py: a local all-in-one that answers the phone app's API with one made-up device, on this machine
only; and tools/dev_seed.py --building, the size-up it serves. Everything is invented."""

import importlib.util
import json
import re
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest

from sizeup import app as app_mod
from sizeup.api.v1.principal import person
from sizeup.cad import dispatcher
from tests.test_dev_seed import dev_seed

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("mobile_hub", ROOT / "tools" / "mobile_hub.py")
mobile_hub = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mobile_hub)


def get(url: str, token: str = ""):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_only_the_dev_token_is_a_device():
    assert person(mobile_hub.resolver({"Authorization": f"Bearer {mobile_hub.TOKEN}"}))
    for h in ({}, {"Authorization": mobile_hub.TOKEN}, {"Authorization": "Bearer "}, {"Authorization": "Bearer other"},
              {"Cookie": f"CF_Authorization={mobile_hub.TOKEN}"}):
        assert mobile_hub.resolver(h) is None, h


def test_reads_are_the_only_feature_on():
    assert {k for k, v in mobile_hub.mobile().features().items() if v} == {"reads"}


def test_it_always_binds_to_this_machine():
    got = {}
    make = mobile_hub.local_only(lambda host, port, *a, **kw: got.update(host=host, port=port, a=a, **kw))
    make("0.0.0.0", 8090, "scene", cad="cad", mobile="the config's", mobile_resolver=None)
    assert (got["host"], got["port"], got["a"], got["cad"]) == ("127.0.0.1", 8090, ("scene",), "cad")
    assert got["mobile_resolver"] is mobile_hub.resolver and got["mobile"].allows("reads")


def test_its_config_opens_no_radio_and_leaves_no_file(tmp_path, monkeypatch):
    monkeypatch.setenv("SIZEUP_STATE_DIR", str(tmp_path))
    before = set(ROOT.glob(".mobile-dev-*"))
    cfg = mobile_hub.load()
    assert cfg.cloud_role == "" and not cfg.mobile_enabled
    assert re.search(r"^auto_assign = false", mobile_hub.config_text(), re.M)
    assert not re.search(r"^auto_assign = true", mobile_hub.config_text(), re.M)
    assert set(ROOT.glob(".mobile-dev-*")) == before


def test_a_cloud_config_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("SIZEUP_STATE_DIR", str(tmp_path))
    hub = type("Cfg", (), {"cloud_role": "hub"})()
    monkeypatch.setattr(app_mod, "load", lambda path: hub)
    with pytest.raises(SystemExit, match="all-in-one only"):
        mobile_hub.load()


def test_nothing_deployed_knows_the_dev_token():
    for p in [*(ROOT / "sizeup").rglob("*.py"), *(ROOT / "deploy").rglob("*.toml")]:
        t = p.read_text(errors="replace")
        assert "mobile_hub" not in t and mobile_hub.TOKEN not in t, p


@pytest.mark.hand_dispatch_gate
def test_the_app_reads_a_size_up_from_it(tmp_path, monkeypatch):
    from sizeup.web.server import WebServer
    from tests.test_cloud import HubRun, hub_cfg
    from tests.test_hydrants import fake_gis, wire
    monkeypatch.setattr(dispatcher, "tts", lambda text, voice="", rate_wpm=0: np.full(8000, 0.1, np.float32))
    monkeypatch.setattr(app_mod, "WebServer", mobile_hub.local_only(WebServer))
    hub = HubRun(hub_cfg(tmp_path))
    wire(hub.app.cad, fake_gis())                 # the county's hydrant layer (none near the invented building)
    try:
        for _ in range(2):                        # a second run stacks nothing on the first's
            assert dev_seed.main(["--base", hub.url, "--building"]) == 0
        api = f"{hub.url}/api/v1"
        assert get(f"{api}/snapshot")[0] == 401 and get(f"{api}/snapshot", "other")[0] == 401
        code, snap = get(f"{api}/snapshot", mobile_hub.TOKEN)
        fire = [i for i in snap["incidents"] if i["address"] == dev_seed.CALLS[0]["address"]]
        assert code == 200 and fire and len(fire[0]["units"]) == 3 and fire[0]["lat"]
        code, d = get(f"{api}/incidents/{fire[0]['id']}", mobile_hub.TOKEN)
        assert code == 200
        assert sorted(n["category"] for n in d["premise"]) == sorted(c for c, *_ in dev_seed.BUILDING["notes"])
        assert sorted(p["kind"] for p in d["preplan"]) == sorted(k for k, *_ in dev_seed.BUILDING["points"])
        near = hub.app.cad.hydrants.near(fire[0]["lat"], fire[0]["lon"])
        assert sorted(h["number"] for h in near) == ["EX-1", "EX-2", "EX-3"]
    finally:
        hub.close()


@pytest.mark.hand_dispatch_gate
def test_a_building_without_a_hydrant_layer_is_seeded_all_the_same(tmp_path, monkeypatch, capsys):
    from tests.test_cloud import HubRun, hub_cfg
    monkeypatch.setattr(dispatcher, "tts", lambda text, voice="", rate_wpm=0: np.full(8000, 0.1, np.float32))
    hub = HubRun(hub_cfg(tmp_path))
    try:
        assert dev_seed.main(["--base", hub.url, "--building"]) == 0
        assert "no hydrants (no hydrant layer here" in capsys.readouterr().out
    finally:
        hub.close()
