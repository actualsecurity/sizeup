"""tools/mobile_hub.py: a local all-in-one that answers the phone app's API with one made-up device, on this machine
only; and tools/dev_seed.py --building, the size-up it serves. Everything is invented."""

import base64
import dataclasses
import hashlib
import html
import importlib.util
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from sizeup import app as app_mod
from sizeup import outbound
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


def test_reads_the_sign_in_the_stream_and_the_new_reads_are_the_only_features_on():
    assert {k for k, v in mobile_hub.mobile().features().items() if v} == {"reads", "auth", "stream", "around", "lookup",
                                                                          "documents"}


def fake_server():
    """What local_only needs of a WebServer: the handler class that holds /api/v1 and its change feed."""
    feed = SimpleNamespace(visible=None, valid=None)
    handler = SimpleNamespace(v1=SimpleNamespace(changes=feed))
    return SimpleNamespace(httpd=SimpleNamespace(RequestHandlerClass=handler)), feed


def test_the_change_log_is_opened_to_the_made_up_device_and_no_other_without_the_sign_in():
    server, feed = fake_server()
    mobile_hub.fake_device_too(server)
    ours = mobile_hub.resolver({"Authorization": f"Bearer {mobile_hub.TOKEN}"})
    other = ours._replace(device="another-phone")
    assert feed.valid(ours) and feed.visible(ours, None)
    assert not feed.valid(other) and not feed.visible(other, None)


def test_it_always_binds_to_this_machine():
    got = {}
    server, _ = fake_server()
    make = mobile_hub.local_only(lambda host, port, *a, **kw: got.update(host=host, port=port, a=a, **kw) or server)
    make("0.0.0.0", 8090, "scene", cad="cad", mobile="the config's", mobile_resolver=None)
    assert (got["host"], got["port"], got["a"], got["cad"]) == ("127.0.0.1", 8090, ("scene",), "cad")
    assert got["mobile_resolver"] is mobile_hub.resolver and got["mobile"].allows("reads")


HOSTILE = {"SIZEUP_INCIDENT_SOURCES": "real_adapter", "SIZEUP_ALLOW_OUTBOUND": "1", "SIZEUP_LEASE_FILE": "/tmp/lease",
           "SIZEUP_ALERT_TOPIC": "a-long-invented-topic", "SIZEUP_STATION_TOKEN": "t", "SIZEUP_HOST": "0.0.0.0",
           "SIZEUP_PREPLAN_DOCS_DIR": "/tmp/docs", "SIZEUP_AUDIO_DIR": "/tmp/audio", "SIZEUP_STATE_DIR": "/tmp/other",
           "AWS_PROFILE": "real", "AWS_ACCESS_KEY_ID": "AKIA", "LITESTREAM_BUCKET": "b"}


@pytest.fixture
def ran(tmp_path, monkeypatch):
    """main() run in a shell that exports a real deployment's settings, serve() stubbed: what it would have served."""
    monkeypatch.setattr(os, "environ", os.environ.copy())
    os.environ.update(HOSTILE)
    monkeypatch.setattr(sys, "path", list(sys.path))
    served, armed = [], []
    def server_stub(host, port, *a, **kw):
        server, _ = fake_server()
        server.host, server.port, server.kw = host, port, kw
        return server
    monkeypatch.setattr(app_mod, "WebServer", server_stub)
    monkeypatch.setattr(outbound, "arm", lambda role: armed.append(role) or "")
    monkeypatch.setattr(app_mod, "serve", lambda cfg: served.append((cfg, app_mod.WebServer("0.0.0.0", cfg.port))) or 0)
    read, real = [], app_mod.load
    monkeypatch.setattr(app_mod, "load", lambda path: read.append(Path(path)) or real(path))
    assert mobile_hub.main(["--port", "8123", "--state", str(tmp_path / "s")]) == 0
    assert armed == [""] and read[0].parent == ROOT and not read[0].exists()      # its config file is gone again
    (cfg, server), = served
    return SimpleNamespace(cfg=cfg, server={"host": server.host, "port": server.port, **server.kw}, state=(tmp_path / "s").resolve(), env=dict(os.environ))


def test_main_serves_this_machine_only_with_the_dev_device(ran):
    assert (ran.server["host"], ran.server["port"]) == ("127.0.0.1", 8123) and ran.cfg.host == "127.0.0.1"
    assert ran.server["mobile_resolver"] is mobile_hub.resolver and ran.server["mobile"].allows("reads")


def test_nothing_the_shell_exports_gets_in(ran):
    left = {k: v for k, v in ran.env.items() if k.startswith(("SIZEUP_", "AWS_", "LITESTREAM_"))}
    assert left == {"SIZEUP_STATE_DIR": str(ran.state), "SIZEUP_HOST": "127.0.0.1", "SIZEUP_PORT": "8123",
                    "SIZEUP_CACHE_S3": "off"}


def test_it_opens_no_radio(ran):
    c = ran.cfg
    assert (c.channels, c.sdrs, c.p25_systems, c.p25_recorder, c.cloud_role) == ((), (), (), "", "")
    assert not c.sdr_auto and not c.sdr_auto_assign               # nor one plugged in later
    assert re.search(r"^auto_assign = false", mobile_hub.config_text(), re.M)


def test_every_folder_it_writes_is_its_own(ran):
    """The app prunes the P25 captures at start: pointed at the checkout's, it would delete real recordings."""
    for name in ("p25_dir", "clips_dir", "cad_db", "cloud_state"):
        assert Path(getattr(ran.cfg, name)).is_relative_to(ran.state), name
    outside = {f.name: v for f in dataclasses.fields(ran.cfg)
               if isinstance(v := getattr(ran.cfg, f.name), (str, Path)) and str(v).startswith(str(ROOT))
               and not Path(v).is_relative_to(ran.state)}
    # read, never written: the repo's own data, whisper's model, the recorder's folder (no recorder runs)
    assert set(outside) <= {"stt_model", "tones_file", "p25_recorder_dir", "apparatus_path", "cad_lists"}, outside


def test_a_cloud_config_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "load", lambda path: SimpleNamespace(cloud_role="hub"))
    with pytest.raises(SystemExit, match="all-in-one only"):
        mobile_hub.load(tmp_path)


@pytest.mark.hand_dispatch_gate
def test_a_seed_that_fails_halfway_leaves_no_earlier_call_open(tmp_path, monkeypatch):
    from tests.test_cloud import HubRun, hub_cfg
    hub = HubRun(hub_cfg(tmp_path))
    real = dev_seed.call

    def failing(base, path, body=None, token=""):
        if path == "/api/cad/preplan" and body:
            raise SystemExit("the hub said no")
        return real(base, path, body, token)
    monkeypatch.setattr(dev_seed, "call", failing)
    try:
        with pytest.raises(SystemExit):
            dev_seed.main(["--base", hub.url, "--building"])
        assert [i["status"] for i in hub.app.cad.state()["incidents"]] == ["closed"]
        assert hub.app.cad.auto.mode() == "60control"
        monkeypatch.setattr(dev_seed, "call", real)          # run again: the notes are there, the points still come
        dev_seed.building(hub.url)
        inc = hub.app.cad.state()["incidents"][0]
        assert len(hub.app.cad.preplan.for_incident(inc)) == len(dev_seed.BUILDING["points"])
        assert len(hub.app.cad.premise.for_incident(inc)) == len(dev_seed.BUILDING["notes"])
    finally:
        hub.close()


def test_nothing_deployed_knows_the_dev_token():
    for p in [*(ROOT / "sizeup").rglob("*.py"), *(ROOT / "deploy").rglob("*.toml")]:
        t = p.read_text(errors="replace")
        assert "mobile_hub" not in t and mobile_hub.TOKEN not in t, p


@pytest.mark.hand_dispatch_gate
def test_the_app_follows_its_stream(tmp_path, monkeypatch):
    from sizeup.web.server import WebServer
    from tests.test_cloud import HubRun, hub_cfg
    monkeypatch.setattr(app_mod, "WebServer", mobile_hub.local_only(WebServer))
    hub = HubRun(hub_cfg(tmp_path))
    try:
        api = f"{hub.url}/api/v1"
        for _ in range(100):                      # 503 until the recorder has made its baseline
            code, start = get(f"{api}/changes", mobile_hub.TOKEN)
            if code == 200:
                break
            time.sleep(0.1)
        assert code == 200 and get(f"{api}/changes", "other")[0] == 401
        hub.app.cad.create({"type": "STRU", "address": "1 Example Rd", "operator": "Casey"})
        url = f"{api}/stream?after={start['cursor']}&epoch={start['epoch']}"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {mobile_hub.TOKEN}"})
        with urllib.request.urlopen(req, timeout=10) as r:
            assert r.headers["Content-Type"] == "text/event-stream"
            while (line := r.readline()) != b"event: change\n":
                assert line
            assert json.loads(r.readline()[len(b"data: "):])["kind"] in ("incident", "unit")
    finally:
        hub.close()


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


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


def test_the_real_sign_in_works_against_it_as_the_made_up_person(tmp_path, monkeypatch):
    """What the app does, over HTTP: authorize (Access stood in for), the code for tokens with its PKCE verifier, the
    API with the access token, a refresh, a sign-out."""
    from sizeup.web.server import WebServer
    from tests.test_cloud import base

    monkeypatch.setattr(app_mod, "WebServer", mobile_hub.local_only(WebServer, tmp_path / "dev"))
    app = app_mod.make_app(base(cad_db=str(tmp_path / "cad.sqlite"))).start()        # all-in-one, as the tool runs
    server = app_mod.make_server(app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.httpd.server_address[1]}"
    try:
        verifier = "v" * 64
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        q = urllib.parse.urlencode({"response_type": "code", "client_id": mobile_hub.CLIENT, "state": "s1",
                                    "redirect_uri": mobile_hub.REDIRECT, "code_challenge": challenge,
                                    "code_challenge_method": "S256"})
        with urllib.request.urlopen(f"{url}/auth/v1/authorize?{q}", timeout=10) as r:
            page = r.read().decode()
        press = {k: html.unescape(v) for k, v in re.findall(r'<input type=hidden name="(\w+)" value="([^"]*)">', page)}
        try:
            urllib.request.build_opener(NoRedirect).open(urllib.request.Request(
                f"{url}/auth/v1/authorize", urllib.parse.urlencode(press).encode(), {"Origin": url}), timeout=10)
            raise AssertionError("no redirect")
        except urllib.error.HTTPError as e:
            assert e.code == 302
            back = urllib.parse.parse_qs(urllib.parse.urlsplit(e.headers["Location"]).query)

        def post(path, **form):
            data = urllib.parse.urlencode(form).encode()
            with urllib.request.urlopen(f"{url}{path}", data=data, timeout=10) as r:
                return json.loads(r.read())

        tok = post("/auth/v1/token", grant_type="authorization_code", code=back["code"][0], code_verifier=verifier,
                   client_id=mobile_hub.CLIENT, redirect_uri=mobile_hub.REDIRECT)
        status, me = get(f"{url}/api/v1/me", tok["access_token"])
        assert status == 200 and me["email"] == mobile_hub.EMAIL
        assert get(f"{url}/api/v1/snapshot", tok["access_token"])[0] == 200
        assert get(f"{url}/api/v1/snapshot", mobile_hub.TOKEN)[0] == 200         # the dev token still works
        new = post("/auth/v1/token", grant_type="refresh_token", refresh_token=tok["refresh_token"],
                   client_id=mobile_hub.CLIENT)
        post("/auth/v1/revoke", token=new["refresh_token"])
        assert get(f"{url}/api/v1/me", new["access_token"])[1]["error"]["code"] == "device_revoked"
    finally:
        server.shutdown()
        app.stop()
