"""A mayday first read by the quiet catch-up (#1697) needs the same proof as a live one (#1664): no second way to a
certain mayday. Every id, unit, word and time here is made up."""

from __future__ import annotations

import datetime
import time

import pytest

from sizeup.tz import TZ
from tests.test_p25_replay import Push
from tests.test_traffic_pending import fm, held, hub, made, row     # noqa: F401 - the fixtures

GPU, AWS = "large-v3-turbo-q5_0 (GPU g)", "aws-transcribe"


@pytest.fixture(params=[True, False], ids=["in memory", "in the log only"])
def shed(request, hub, made, monkeypatch):          # noqa: F811
    """A fireground transmission of `ago` seconds back, marked shed: (its id, the time said as HHMM, pushes, asked)."""
    def make(ago: float = 30.0):
        alarms = hub.app.cad.alarms
        push, asked = Push(), []
        alarms.notifier = push
        monkeypatch.setattr(alarms, "ask_second", lambda tid, info: asked.append(info["model"]) or True)
        st = made({3: "Engine 5 on location"})
        at = time.time() - ago
        tid = fm(st, at)
        st.flush(hub)
        assert hub.app._station_gave_up(tid, "the station stopped") == 1
        if not request.param:
            for t in held(hub.app, tid):
                hub.app.store.loose.remove(t)
        return tid, datetime.datetime.fromtimestamp(at + 3, TZ).strftime("%H%M"), push, asked
    return make


def catch_up(hub, tid, text, model=AWS):            # noqa: F811
    hub.app._retext(tid, text, "done", 0.9, model, why="catch-up", quiet=True)


def alarms_of(hub):                                 # noqa: F811
    return [(a["traffic_id"], a["level"], a["unconfirmed"]) for a in hub.app.cad.store.q("SELECT * FROM alarms")]


def test_one_word_by_one_engine_waits_then_says_not_confirmed(hub, shed):       # noqa: F811
    tid, _said, push, asked = shed()
    catch_up(hub, tid, "Mayday.")
    assert asked == [AWS] and alarms_of(hub) == [] and push.sent == []
    hub.app.cad.alarms.second(tid, None)                             # (nobody else could read it)
    assert alarms_of(hub) == [(tid, "alarm", 1)]
    assert "not confirmed" in hub.app.cad.state()["alarms"]["open"][0]["what"]


def test_one_word_that_a_second_engine_hears_too_is_certain(hub, shed):         # noqa: F811
    tid, _said, _push, _asked = shed()
    catch_up(hub, tid, "Mayday.")
    hub.app.cad.alarms.second(tid, "mayday", GPU)
    assert alarms_of(hub) == [(tid, "alarm", 0)]


def test_two_alarm_words_alarm_at_once(hub, shed):                              # noqa: F811
    tid, _said, _push, asked = shed()
    catch_up(hub, tid, "Mayday, mayday, engine 5.")
    assert alarms_of(hub) == [(tid, "alarm", 0)] and asked == []


def test_the_other_engines_earlier_reading_without_the_word_counts(hub, shed):  # noqa: F811
    tid, said, push, _asked = shed()
    hub.app._retext(tid, f"{said}.", "done", 0.9, GPU, why="pool worker")       # (the hand-over's reading came first)
    catch_up(hub, tid, f"Mayday, {said}.")
    time.sleep(0.2)
    assert alarms_of(hub) == [] and push.sent == []
    chk, = hub.app.cad.store.q("SELECT state, second_model FROM mayday_checks")
    assert (chk["state"], chk["second_model"]) == ("quiet", GPU)


def test_the_same_engines_earlier_reading_is_no_second_opinion(hub, shed):      # noqa: F811
    tid, said, _push, _asked = shed()
    hub.app._retext(tid, f"{said}.", "done", 0.9, AWS, why="AWS Transcribe")
    catch_up(hub, tid, f"Mayday, {said}.")
    chk, = hub.app.cad.store.q("SELECT state FROM mayday_checks")
    assert chk["state"] == "pending"


@pytest.mark.parametrize("ago, level", [(300, "alarm"), (3 * 3600, "notice")])
def test_a_late_one_says_when_it_was_said_and_how_late(hub, shed, ago, level):  # noqa: F811
    tid, _said, _push, _asked = shed(ago)
    catch_up(hub, tid, "Mayday, mayday, engine 5.")
    a, = [x for k in ("open", "notices") for x in hub.app.cad.state()["alarms"].get(k) or []]
    assert a["level"] == level and abs(a["at"] - row(hub, tid)["start"]) < 1
    assert f"raised {ago // 60} min late" in a["what"]
