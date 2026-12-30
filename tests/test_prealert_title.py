"""What a phone pre-alert is called once somebody presses the incoming page, and when it chimes again (#1624):
static/prealert.js title() and notify(), in node, and the type's name in the console's state. Invented names."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_incoming import Hub
from tests.test_roles import JORDAN

NODE = shutil.which("node") or shutil.which("node", path="/opt/homebrew/bin:/usr/local/bin")
needs_node = pytest.mark.skipif(NODE is None, reason="node not installed")
JS = Path(__file__).resolve().parent.parent / "sizeup" / "web" / "static" / "prealert.js"

RING = {"id": 1, "source": "Tapout HQ phone"}
PAGE = {"by": "Jordan", "at": 0, "rang": True, "cancelled": False}


def pressed(**kw):
    return {**RING, "page": {**PAGE, **kw}}


def node(body: str):
    script = """
    const said = [];
    global.setInterval = () => 0;
    global.window = global;
    global.Radio = { prealert: (title, sub) => said.push([title, sub]) };
    require(process.argv[1]);
    """ + body + "\n    console.log(JSON.stringify(said));"
    out = subprocess.run([NODE, "-e", script, str(JS)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def chimes(*states) -> list:
    """The titles said over these state pushes (each the open pre-alerts), one window."""
    return [t for t, _ in node("".join(f"window.PreAlert.notify({json.dumps({'open': s})});" for s in states))]


@needs_node
@pytest.mark.parametrize("p, title", [
    (RING, "Phone ringing"),
    (pressed(type="Alarm"), "Incoming call: Alarm"),
    (pressed(), "Incoming call"),
    (pressed(type="Alarm", cancelled=True), "Phone ringing"),                    # withdrawn, the ring stands
    (pressed(type="Structure fire"), "Incoming call: Structure fire"),           # another type: follows
    ({"id": 2, "source": "Incoming page", "page": {**PAGE, "rang": False, "type": "Alarm"}}, "Incoming call: Alarm"),
    ({"id": 2, "source": "Incoming page"}, "Incoming page"),                     # (the button off since)
    ({**RING, "test": True}, "Test ring"),
])
def test_the_title(p, title):
    assert node(f"said.push(window.PreAlert.title({json.dumps(p)}));") == [title]


@needs_node
def test_the_first_press_on_a_ring_heard_chimes_once_more_with_the_new_title():
    got = node("".join(f"window.PreAlert.notify({json.dumps({'open': s})});"
                       for s in ([], [RING], [pressed(type="Alarm")])))
    assert got == [["Phone ringing", "Tapout HQ phone: possible incoming call"],
                   ["Incoming call: Alarm", "Tapout HQ phone: possible incoming call"]]


@needs_node
def test_never_again_for_a_change_a_second_press_a_withdrawal_or_the_same_state():
    again = pressed(type="Structure fire", by="Val")
    got = chimes([], [RING], [pressed(type="Alarm")], [pressed(type="Alarm")], [pressed(type="Structure fire")],
                 [pressed(type="Structure fire", cancelled=True)], [again], [again], [], [again])
    assert got == ["Phone ringing", "Incoming call: Alarm"]


@needs_node
def test_a_press_withdrawn_before_it_was_seen_does_not_chime():
    assert chimes([], [RING], [pressed(cancelled=True)], [pressed()]) == ["Phone ringing"]


@needs_node
def test_a_reload_is_silent_and_a_press_after_it_chimes():
    assert chimes([pressed(type="Alarm")], [pressed(type="Alarm")]) == []
    assert chimes([RING], [pressed()]) == ["Incoming call"]


@needs_node
def test_a_press_with_no_ring_before_it_chimes_once():
    alone = {"id": 2, "source": "Incoming page", "page": {**PAGE, "rang": False, "type": "Alarm"}}
    rang = {"id": 2, "source": "Tapout HQ phone", "page": {**PAGE, "type": "Alarm"}}       # its ring arrives later
    assert chimes([], [alone], [alone], [rang]) == ["Incoming call: Alarm"]
    assert chimes([], [pressed()]) == ["Incoming call"]               # ring and press in one push: one chime


def test_the_state_names_the_type_and_follows_another(tmp_path):
    hub = Hub(tmp_path)
    hub.allow("Jordan")
    hub.ring()
    key = "0b7e0c2e-0000-4000-8000-000000000001"
    hub.svc.raise_page(JORDAN, key, 0.0, False, "ALARM")
    name = hub.cad.lists.name("event_types", "ALARM")
    assert hub.pa.state()["open"][0]["page"]["type"] == name
    hub.svc.describe(JORDAN, key, "STRU", "")
    assert hub.pa.state()["open"][0]["page"]["type"] == hub.cad.lists.name("event_types", "STRU") != name
    hub.svc.describe(JORDAN, key, "", "smoke")
    assert "type" not in hub.pa.state()["open"][0]["page"]
