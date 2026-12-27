"""GET /api/cad/settings answers at once: what is slow to work out (the audio kept, a scan of audio.sqlite worked out
again every 5 minutes: about 20 s on the hub's disk) is served as last counted, or "counting", and refreshed behind the
answer; the Users panel asks for its own part (?part=users) and draws from that. A settings answer over 1 s names the
slow part in the log.

The browser half (skipped where Playwright isn't installed) holds the whole answer back and reads the page meanwhile.
"""
import json
import socket
import subprocess
import threading
import time
import urllib.request

import pytest

from sizeup.cad.api import CadApi
from sizeup.cloud.hubstore import AudioDb
from tests.test_cad import make_cad
from tests.test_settings_no_redraw import CLIP, Site

SOON = 1.0          # an answer that waited for the slow part would take as long as the test holds it (10 s)


class SlowAudio(AudioDb):
    """The audio kept, its scan held until released (a cold disk), or failing."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.go, self.scans, self.scanned_in, self.fail = threading.Event(), 0, [], False
        self.go.set()

    def channels(self, max_age_s: float = 300.0):
        self.scans += 1
        self.scanned_in.append(threading.current_thread())
        assert self.go.wait(10)
        if self.fail:
            raise OSError("disk")
        return super().channels(0)


@pytest.fixture
def cad(tmp_path):
    c = make_cad(tmp_path)
    c.audio_blobs = SlowAudio(str(tmp_path / "audio.sqlite"))
    c.audio_blobs.put("clip-1", CLIP, at=time.time(), channel="FG1")
    yield c
    c.audio_blobs.go.set()


def timed(fn):
    t = time.monotonic()
    out = fn()
    return out, time.monotonic() - t


def retention(c):
    return c.settings.page()["audio_retention"]


def until(check, s=5.0):
    end = time.monotonic() + s
    while not check():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_the_answer_does_not_wait_for_the_count(cad):
    cad.audio_blobs.go.clear()
    r, took = timed(lambda: retention(cad))
    assert took < SOON
    assert r["totals"]["counting"] is True and "audio" not in r["totals"] and r["rows"] == []
    assert r["default"]["value"]                                # the settings themselves are all there
    cad.audio_blobs.go.set()
    until(lambda: "audio" in retention(cad)["totals"])
    assert [(x["key"], x["clips"]) for x in retention(cad)["rows"]] == [("FG1", 1)]


def test_one_count_at_a_time(cad):
    cad.audio_blobs.go.clear()
    for _ in range(4):
        retention(cad)
    assert cad.audio_blobs.scans == 1
    assert all(t is not threading.current_thread() for t in cad.audio_blobs.scanned_in)


def test_the_last_count_is_served_while_the_next_runs_and_a_change_shows_at_once(cad):
    until(lambda: "audio" in retention(cad)["totals"])
    cad.audio_blobs.put("clip-2", CLIP, at=time.time(), channel="FG1")
    cad.audio_blobs.go.clear()
    cad.settings.post("audio_retention", {"action": "set", "key": "FG1", "value": 9, "operator": "KM"})
    r, took = timed(lambda: retention(cad))
    assert took < SOON
    assert [(x["key"], x["clips"], x["days"]) for x in r["rows"]] == [("FG1", 1, 9.0)]
    assert r["totals"]["audio"]["clips"] == 1 and r["totals"]["as_of"] <= time.time()


def test_a_failed_count_keeps_the_last_and_says_so(cad):
    until(lambda: "audio" in retention(cad)["totals"])
    said = []
    cad.log = said.append
    cad.audio_blobs.fail = True
    r = retention(cad)
    assert r["totals"]["audio"]["clips"] == 1 and r["totals"]["error"] == "OSError"
    assert any("OSError" in m for m in said)
    cad.audio_blobs.fail = False
    assert "error" not in retention(cad)["totals"]


def test_building_the_answer_calls_no_outside_service(cad, monkeypatch):
    """The guard: nothing on the request's own thread may reach the network, start a program or scan the audio."""
    me, called = threading.current_thread(), []

    def watch(owner, name):
        real = getattr(owner, name)

        def fn(*a, **k):
            if threading.current_thread() is me:
                called.append(name)
                raise OSError(f"{name} in a settings request")
            return real(*a, **k)
        monkeypatch.setattr(owner, name, fn)

    for owner, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"), (socket, "getaddrinfo"),
                        (socket, "create_connection"), (subprocess.Popen, "__init__"), (urllib.request, "urlopen"),
                        (cad.audio_blobs, "channels")):
        watch(owner, name)
    api = CadApi(cad)
    for query in ("", "part=users"):
        assert api.get("/api/cad/settings", query)[0] == 200
    assert called == []


def test_a_slow_answer_names_the_slow_part(cad, monkeypatch):
    said = []
    cad.log = said.append
    cad.settings.page()
    assert not [m for m in said if m.startswith("settings:")]
    real = cad.settings.tones_page
    monkeypatch.setattr(cad.settings, "tones_page", lambda: (time.sleep(1.05), real())[1])
    cad.settings.page()
    line = [m for m in said if m.startswith("settings:")]
    assert len(line) == 1 and "tones 1." in line[0], said


def test_the_users_part_is_only_what_users_draws(cad, monkeypatch):
    for name in ("tones_page", "retention_page", "wall_page", "_dispatch_page", "_unit_rows"):
        monkeypatch.setattr(cad.settings, name, lambda *a, **k: pytest.fail("built for Users"))
    code, body, *_ = CadApi(cad).get("/api/cad/settings", "part=users")
    out = json.loads(body)
    assert code == 200 and out["partial"] == "users"
    assert {"rev", "operators", "operator_roles", "rig_location", "tiers"} <= set(out)
    assert "audio_retention" not in out and "lists" not in out


def test_the_users_part_is_the_same_as_in_the_whole(cad):
    part, whole = cad.settings.page("users"), cad.settings.page()
    part.pop("partial")
    assert part == {k: whole[k] for k in part}


def test_warming_counts_after_a_start_and_stops_with_the_app(cad):
    stopping = threading.Event()
    stopping.set()
    cad.settings.warm(stopping, after_s=60)
    assert cad.audio_blobs.scans == 0
    cad.settings.warm(threading.Event(), after_s=0)
    until(lambda: cad.audio_blobs.scans == 1)


# ---- the page --------------------------------------------------------------------------------------------------------

@pytest.fixture
def held(tmp_path, monkeypatch):
    """A real server whose whole settings answer is held until released; ?part=users answers."""
    s = Site(tmp_path, monkeypatch)
    s.go = threading.Event()
    real = s.cad.settings.page

    def page(part=None):
        if part is None:
            assert s.go.wait(20)
        return real(part)
    monkeypatch.setattr(s.cad.settings, "page", page)
    yield s
    s.go.set()
    s.ws.shutdown()


@pytest.fixture
def chromium():
    sync = pytest.importorskip("playwright.sync_api")
    with sync.sync_playwright() as p:
        try:
            b = p.chromium.launch(args=["--disable-audio-output"])
        except Exception as e:  # noqa: BLE001 - no browser installed
            pytest.skip(f"no chromium: {e}")
        yield b
        b.close()


def test_users_draws_and_loading_shows_while_the_rest_is_slow(held, chromium):
    page = chromium.new_page()
    page.goto(held.base + "/cad#settings/app/users/people")
    page.wait_for_selector("#s-users form.s-add", timeout=5000)
    page.fill("#s-users form.s-add .s-name", "Typed Name")
    page.evaluate("location.hash = '#settings/app/lists'")
    page.wait_for_selector("#s-loading:visible", timeout=5000)
    assert page.inner_text("#s-loading") == "Loading"
    held.go.set()
    page.wait_for_selector("#s-lists input", timeout=5000)
    assert not page.is_visible("#s-loading")


def test_the_whole_answer_does_not_redraw_users(held, chromium):
    page = chromium.new_page()
    page.goto(held.base + "/cad#settings/app/users/people")
    page.wait_for_selector("#s-users form.s-add", timeout=5000)
    page.evaluate("document.querySelector('#s-users form.s-add').dataset.mine = '1'")
    held.go.set()
    page.wait_for_function("S.data && !S.data.partial", timeout=5000)
    assert page.evaluate("document.querySelector('#s-users form.s-add').dataset.mine") == "1"
