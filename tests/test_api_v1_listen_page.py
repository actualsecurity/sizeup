"""Who is being paged, on a phone's listen (docs/mobile-api.md section 5.1): the console's live strip's facts and words.
Invented departments and tones."""
from __future__ import annotations

import ast
from pathlib import Path

from jsonschema import Draft202012Validator

from sizeup.api.v1 import listenpage
from sizeup.cloud.hub import RemoteLive
from tests import openapi_spec as oas
from tests.test_api_v1_listen import Rig, lines

CH = "fm:FG1"


def pair(*names, ours=False, a=741.3, b=623.7):
    return {"a": a, "b": b, "names": list(names), "ours": ours}


def page(*pairs, key="page:FG1:100.00", ended=False, until=None, channel="FG1", phase="tones"):
    return {"key": key, "channel": channel, "started": 100.0, "pairs": list(pairs), "phase": phase,
            "ours": any(p["ours"] for p in pairs), "ended": ended, "until": until, "page_id": ""}


ALPHA = pair("Example Alpha (heard)", ours=True)
BRAVO = pair("Example Bravo (est.)", a=767.4, b=928.1)


def valid(line):
    schema = oas.bundle({"$ref": "schemas/ListenLine.yaml"}, oas.SPEC_DIR / "openapi.yaml")
    assert not list(Draft202012Validator(schema).iter_errors(line))
    return True


def test_the_names_are_the_consoles():
    assert listenpage.word(ALPHA) == "Example Alpha"
    assert listenpage.word(BRAVO) == "Example Bravo (est.)"
    assert listenpage.word(pair()) == "unknown 741.3/623.7"
    assert listenpage.word(pair(a=903.0, b=None)) == "unknown 903.0"
    assert listenpage.word(pair("One · Two · Three · Fire", "Four · EMS")) == "One +2 · Fire / Four · EMS"


def rig_with_pages(monkeypatch):
    rig = Rig(monkeypatch)
    now = [1000.0]
    live = RemoteLive(lambda *a: None, clock=lambda: now[0])
    rig.cad.paging = live.paging_state
    return rig, live, now


def step(rig, it):
    """The listen's next turn that says something."""
    rig.t += 1.0
    return [g for g in lines(next(it)) if g["type"] == "page"]


def say(rig, it, live, *pages):
    """The station's post, then what the listen says of it (with a stream's sound, so the turn has something)."""
    live.update([], paging=list(pages))
    return step(rig, it)


def test_a_page_is_told_as_it_grows_and_at_its_end(monkeypatch):
    rig, live, now = rig_with_pages(monkeypatch)
    it = iter(rig.open()[1])
    next(it)
    one, = say(rig, it, live, page(ALPHA))
    assert one == {"type": "page", "id": "page:FG1:100.00", "channel": CH,
                   "departments": [{"name": "Example Alpha", "ours": True}], "ours": True, "ended": False}
    assert valid(one)
    two, = say(rig, it, live, page(ALPHA, BRAVO, ALPHA))
    assert two["departments"] == [{"name": "Example Alpha", "ours": True},
                                  {"name": "Example Bravo (est.)", "ours": False}]
    pages = rig.listens._open[next(iter(rig.listens._open))].pages
    live.update([], paging=[page(ALPHA, BRAVO, phase="voice")])            # the voice: nothing more to say
    assert pages.due(live.paging_state(), {CH: {"key": CH}}) == []
    end, = say(rig, it, live, page(ALPHA, BRAVO, ended=True, until=1004.0))
    assert end["ended"] is True and end["departments"] == two["departments"] and valid(end)
    live.update([])
    assert pages.due(live.paging_state(), {CH: {"key": CH}}) == [] and pages.told == {}


def test_a_listen_opened_in_the_middle_is_told_at_once_and_not_of_one_already_over(monkeypatch):
    rig, live, now = rig_with_pages(monkeypatch)
    live.update([], paging=[page(pair()), page(BRAVO, key="page:FG1:50.00", ended=True, until=1003.0)])
    it = iter(rig.open()[1])
    next(it)
    got = [g for g in lines(next(it)) if g["type"] == "page"]
    assert [g["departments"] for g in got] == [[{"name": "unknown 741.3/623.7", "ours": False}]]
    assert rig.t == 100.0                                   # on the turn after the first line: nothing waited for


def test_only_a_listen_with_that_channel_hears_of_it(monkeypatch):
    pages = listenpage.Pages()
    assert pages.due([page(ALPHA, channel="FG2")], {CH: {"key": CH}}) == [] and pages.told == {}


def test_a_page_that_goes_without_an_end_is_closed_and_a_channel_taken_off_names_nothing():
    pages, mine = listenpage.Pages(), {CH: {"key": CH}}
    pages.due([page(ALPHA)], mine)
    (channel, line), = pages.due([], mine)
    assert channel == CH and line["ended"] and line["departments"] and valid(line)
    pages.due([page(ALPHA)], mine)
    (channel, line), = pages.due([page(ALPHA)], {})
    assert channel is None and line["ended"] and line["departments"] == [] and not line["ours"] and valid(line)
    assert pages.due([page(ALPHA)], {}) == []


def test_record_turned_off_closes_it_with_no_names(monkeypatch):
    rig, live, now = rig_with_pages(monkeypatch)
    it = iter(rig.open()[1])
    next(it)
    say(rig, it, live, page(ALPHA))
    rig.relay.want.record_ok = lambda key: False
    end, = step(rig, it)
    assert end["ended"] and end["departments"] == []


def test_a_page_state_that_fails_takes_no_sound_away_and_is_logged_once(monkeypatch):
    rig, said = Rig(monkeypatch), []
    rig.reads.log = said.append

    def broken():
        raise KeyError("Example")
    rig.cad.paging = broken
    it = iter(rig.open()[1])
    next(it)
    for seq, sid in enumerate(("s1", "s2")):
        rig.t += 1.0
        rig.ingest(sid, "fm:FG1", end="dropped")
        assert "audio" in [g["type"] for g in lines(next(it))]
    assert [m for m in said if "page" in m] == ["api v1: listen page not said: KeyError"]


def test_the_listen_needs_nothing_of_the_cad_package():
    tree = ast.parse(Path(listenpage.__file__).read_text())
    names = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert not any("cad" in n for n in names)
