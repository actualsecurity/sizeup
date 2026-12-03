"""#1096: a field that changed between two pushes and changed back must still reach a page. The page's state is the
whole state once, then deltas since the push it has (Broadcaster, live.js): any answer whose body is not exactly the
push its id names, or any older answer merged over a newer one, leaves a section stale until it changes again (the
build, but as well the incidents, units, alarms...). The page's own merge code runs under node, else Chromium."""
import http.client
import json
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from sizeup.cad.api import CadApi
from sizeup.cad.service import Cad, Settings
from sizeup.web.server import Broadcaster, WebServer

STATIC = Path(__file__).resolve().parent.parent / "sizeup" / "web" / "static"
NODE = shutil.which("node")


# ---- the server: the GET's body is the push its id names --------------------------------------------------------


@pytest.fixture
def hub(monkeypatch):
    """A hub whose pushes are made by the test alone (the broadcast thread not started): deterministic."""
    monkeypatch.setenv("SIZEUP_BUILD", "old")
    cad = Cad(Settings(), log=lambda m: None)
    ws = WebServer("127.0.0.1", 0, {"timezone": "America/New_York"}, lambda: {"time": time.time()},
                   lambda cid: None, lambda iid: False, cad=CadApi(cad))
    threading.Thread(target=ws.httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
    port = ws.httpd.server_address[1]

    def get(path):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("GET", path)
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.getheader("X-State-Id"), json.loads(body)

    def first_event(path):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("GET", path)
        r = c.getresponse()
        buf = b""
        while True:
            chunk = r.read1(65536)
            assert chunk, "the stream ended"
            buf += chunk
            while b"\n\n" in buf:
                ev, buf = buf.split(b"\n\n", 1)
                f = dict(x.split(b": ", 1) for x in ev.split(b"\n") if b": " in x and not x.startswith(b":"))
                if b"data" in f:
                    c.close()
                    return f[b"id"].decode(), json.loads(f[b"data"])

    yield type("H", (), {"get": staticmethod(get), "event": staticmethod(first_event), "ws": ws,
                         "setenv": staticmethod(monkeypatch.setenv)})
    ws.httpd.shutdown()
    ws.cad_broadcaster.stop()


def merge(have: dict, msg: dict) -> dict:
    """live.js liveMerge."""
    if not msg.get("_delta"):
        return dict(msg)
    out = {**have, **msg}
    out.pop("_delta", None)
    out.pop("_gone", None)
    for k in msg.get("_gone", []):
        out.pop(k, None)
    return out


def test_a_page_opened_between_a_change_and_its_revert_gets_the_revert(hub):
    """The #1096 sequence: push N says "old"; the build becomes "new"; a page loads (its GET built the state then);
    the build goes back to "old"; the next push. Before the fix the GET's body said "new" under push N's id, push N+1
    said "old" as N did, so its delta left "build" out and the page kept "new" for good."""
    b = hub.ws.cad_broadcaster
    b.publish()                                                   # push N: old
    hub.setenv("SIZEUP_BUILD", "new")
    ident, page = hub.get("/api/cad/state")                       # the page's first paint
    assert page["build"] == "new" and "_delta" not in page        # a GET is still built now (read after write)
    hub.setenv("SIZEUP_BUILD", "old")
    b.publish()                                                   # push N+1
    _, ev = hub.event(f"/api/cad/stream?since={ident}")           # the stream from what the page has
    assert merge(page, ev)["build"] == "old"
    _, polled = hub.get(f"/api/cad/state?since={ident}")          # and the polling fallback, the same
    assert merge(page, polled)["build"] == "old"


@pytest.mark.parametrize("key", ["incidents", "units", "alarms", "transmit", "live_audio"])
def test_every_section_not_only_the_build(hub, key):
    """Any section the same way: one that is X at push N, Y when the page loads, X again at push N+1."""
    b = hub.ws.cad_broadcaster
    base, over = b.state_fn, {}
    b.state_fn = lambda: {**base(), **over}
    over[key] = ["x"]
    b.publish()
    over[key] = ["y"]
    ident, page = hub.get("/api/cad/state")
    assert page[key] == ["y"]
    over[key] = ["x"]
    b.publish()
    _, ev = hub.event(f"/api/cad/stream?since={ident}")
    assert merge(page, ev)[key] == ["x"]


def test_publishes_land_in_the_order_they_were_built():
    """A GET's publish and the broadcast thread's at once: the state built later is the newest push, never one
    built before it that finished after."""
    state = {"v": 0}
    gate, entered = threading.Event(), threading.Event()

    def state_fn():
        v = state["v"]
        if v == 1:                      # the first build is slow: it read v = 1, then the world moved on to 2
            entered.set()
            gate.wait(5)
        return {"v": v}
    b = Broadcaster(state_fn)
    state["v"] = 1
    slow = threading.Thread(target=b.publish)
    slow.start()
    entered.wait(5)
    state["v"] = 2
    fast = threading.Thread(target=b.publish)
    fast.start()
    time.sleep(0.2)
    gate.set()
    slow.join(5)
    fast.join(5)
    _, sections, _ = b.snapshot()
    assert json.loads(sections["v"][0]) == 2


# ---- the page: an older answer never goes over a newer one ------------------------------------------------------

# live.js as the page runs it, with fetch and EventSource stubbed: the test hands out answers in the order it likes.
HARNESS = r"""
var out = {}, polls = [], streams = [], shown = [];
var window = { addEventListener() {} }, document = undefined;
var fetch = (url) => new Promise((ok) => polls.push({ url, ok }));
function EventSource(url) { this.url = url; this.readyState = 1; streams.push(this); }
EventSource.prototype.close = function () {};
var setInterval = () => 0, clearInterval = () => {};
var reply = (p, id, body) => p.ok({ ok: true, status: 200, headers: { get: () => id }, json: async () => body });
var push = (s, id, body) => s.onmessage({ data: JSON.stringify(body), lastEventId: id });
var tick = () => new Promise((r) => setTimeout(r, 0));
async function run() {
  if (typeof liveBehind === "function") out.behind = [liveBehind("a.5", "a.4", 1), liveBehind("a.5", "a.4", 0), liveBehind("a.5", "a.5", 1),
                liveBehind("a.5", "a.6", 1), liveBehind("a.5", "b.1", 0), liveBehind("a.5", "b.1", 1),
                liveBehind("", "a.1", 1), liveBehind("a.5", "", 1)];
  liveState("/s", "/g", (st) => shown.push(st.build));
  // the first GET is slow (more than 3 s): the stream opens without an id and its first push is the whole state
  await new Promise((r) => setTimeout(r, 3100));
  const s = streams[0];
  push(s, "a.7", { build: "new", time: 7 });
  push(s, "a.8", { _delta: 1, time: 8 });
  reply(polls[0], "a.6", { build: "old", time: 6 });   // ... and then the GET answers: an older push
  await tick();
  out.afterSlowGet = shown[shown.length - 1];
  push(s, "a.9", { _delta: 1, time: 9 });             // the hub's build is still "new": nothing more to say
  out.final = shown[shown.length - 1];
  out.shown = shown;
}
"""


def run_js(src: str) -> dict:
    """The page's code with src under node, else in Chromium (Playwright); skipped with neither."""
    live = (STATIC / "live.js").read_text()
    script = live + "\n" + src + "\n"
    if NODE is not None:
        with subprocess.Popen([NODE, "-"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as p:
            res, _ = p.communicate(script + "run().then(() => console.log(JSON.stringify(out)));", timeout=30)
        return json.loads(res)
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs node or Playwright")
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            pg = browser.new_page()
            # in a page, the harness's own window/document would shadow the real ones only inside a function
            return pg.evaluate("(src) => { const f = new Function(src + '; return run().then(() => out);'); return f(); }",
                               script)
        finally:
            browser.close()


def test_an_older_answer_never_goes_over_a_newer_push():
    out = run_js(HARNESS)
    # the slow first GET (push 6) did not put "old" back over push 7, where no later delta would correct it
    assert out["afterSlowGet"] == "new" and out["final"] == "new", out["shown"]
    assert out["behind"] == [True, True, False, False, False, True, False, False]
