"""Who is talking on a phone's listen (docs/mobile-api.md section 5.1): matched to its own transmission by channel and
time, never the next one's name. Invented radios and units."""
from __future__ import annotations

import base64
import time

from jsonschema import Draft202012Validator

from sizeup.api.v1 import talkers
from sizeup.cloud.hub import RemoteLive, TALKERS_KEPT
from sizeup.cloud.statusshape import talker_channel
from tests import openapi_spec as oas
from tests.test_api_v1_reads import seed
from tests.test_api_v1_listen import Rig, lines

CH = "p25:westchester:100"


def p25(t, rid, system="westchester", tg=100, call="1", **kw):
    return {"key": f"p25:{system}:{call}:{rid}", "system": "p25", "tg": tg, "radio_id": rid, "talk_since": t, "alias": "",
            **kw}


def fm(t, rid):
    return {"key": f"fm:FG1:{t}:{rid}", "system": "fm", "channel": "FG1", "tg": None, "radio_id": rid, "talk_since": t}


def who(heard, start, until, channel=CH, ended=False, streams=()):
    e = talkers.pick([h for h in heard if talker_channel(h) == channel], channel, start, until, ended, list(streams))
    return None if e is None else e["radio_id"]


def test_the_next_grant_before_this_stream_ends_is_not_this_streams():
    heard = [p25(99.8, "1", call="1"), p25(103.7, "2", call="2")]           # 1.3 s before the first stream ends
    assert who(heard, 100.0, 101.0) == "1" == who(heard, 100.0, 105.0)
    assert who(heard, 100.0, 105.0, streams=[(103.8, 105.0)]) == "1"
    assert who(heard, 103.8, 104.5, streams=[(100.0, 105.0)]) == "2"
    assert who(heard[:1], 103.8, 104.5, streams=[(100.0, 105.0)]) is None      # never the one before's


def test_two_talkers_in_one_stream():
    heard = [p25(100.0, "1"), p25(104.0, "2")]
    assert who(heard, 100.0, 105.0) == "1" and who(heard, 100.0, 106.0) == "2"


def test_the_same_talkgroup_number_on_two_systems():
    heard = [p25(100.0, "1"), p25(100.0, "2", system="mrrs")]
    assert who(heard, 100.0, 101.0) == "1" and who(heard, 100.0, 101.0, "p25:mrrs:100") == "2"
    assert who(heard[1:], 100.0, 101.0) is None


def test_an_analog_stream_with_two_key_ups_names_the_newest_inside_it():
    heard = [fm(100.4, "0011"), fm(104.5, "0022"), fm(130.0, "0033")]
    assert who(heard, 100.0, 100.2, "fm:FG1") is None
    assert who(heard, 100.0, 102.0, "fm:FG1") == "0011" and who(heard, 100.0, 106.0, "fm:FG1") == "0022"
    assert who([fm(100.0, "0011"), fm(104.0, "")], 100.0, 106.0, "fm:FG1") == ""
    assert who(heard, 100.0, 110.0, "airband:Example Tower") is None


def test_a_talker_nothing_names_is_nobody_and_a_call_just_opened_is_not_in_the_way():
    assert who([p25(98.8, "1", call="1"), p25(100.0, "", call="2")], 100.0, 101.0) == ""
    assert who([p25(100.0, "", call="2"), p25(100.1, "7", call="2")], 100.0, 101.0) == "7"


class Radios:
    UNITS = {"1": "E99", "2": "L99"}

    def resolve(self, system, rid, alias=""):
        return {"unit": self.UNITS[rid]} if rid in self.UNITS else None

    def shown_talker(self, system, rid, stored="", rig=""):
        return "unknown Example radio" if system == "example" and not stored else stored


def test_the_words_are_the_rows_and_never_a_bare_id(tmp_path):
    cad, _ = seed(tmp_path)
    radios = cad.radios
    radios.save({"system": "p25", "radio_id": "4101", "unit": "E60"}, "tester")
    radios.save({"system": "mrrs", "radio_id": "4102", "label": "Example Desk"}, "tester")
    radios.save({"system": "mdc", "radio_id": "0ABC", "unit": "L31"}, "tester")
    say = lambda channel, rid, alias="": talkers.of_talker(radios, channel, {"radio_id": rid, "alias": alias})
    assert say("p25:westchester:100", "4101") == "E60" and say("fm:FG1", "0ABC") == "L31"
    assert say("p25:mrrs:100", "4102") == "Example Desk"
    assert say("p25:mrrs:100", "4101") == ""                          # ours on another system names nobody there
    for channel, rid, alias in (("p25:westchester:100", "55555", ""), ("p25:westchester:100", "55555", "55555"),
                                ("p25:mrrs:100", "55555", ""), ("fm:FG1", "0DEF", "")):
        assert say(channel, rid, alias) == ""


def test_the_hub_keeps_who_has_talked_and_no_flash_of_one_over():
    t = [1000.0]
    live = RemoteLive(lambda *a: None, clock=lambda: t[0])
    live.update([p25(999.0, "1")])
    t[0] += 1
    live.update([p25(999.0, "1"), p25(1000.0, "2", ended=True)])
    live.update([])
    got = live.heard(CH)
    assert [e["radio_id"] for e in got[0]] == ["1"] and got[1] == (999.0,)
    live.update([p25(999.0, "1"), p25(1001.0, "4", system="mrrs")])
    assert live.heard(CH) is got and live.heard("p25:westchester:101") is None        # its own channel's only
    for i in range(TALKERS_KEPT + 20):
        live.update([p25(2000.0 + i, "3", call=str(i))])
    assert len(live.heard(CH)[0]) == TALKERS_KEPT and live.heard("p25:mrrs:100") is None
    t[0] += 500
    live.update([])
    assert live.heard(CH) is None


def ingest(rig, seq):
    """A quarter of a second of analog stream s1, its times as the station gives them."""
    start = rig.relay.streams["s1"].start if "s1" in rig.relay.streams else time.time()
    rig.relay.ingest({"streams": [{"sid": "s1", "key": "fm:FG1", "kind": "fm", "start": start, "chunks": [
        {"seq": seq, "t0": start + seq * 0.25, "ms": 250, "codec": "mulaw8k",
         "data": base64.b64encode(b"\xff" * 2000).decode()}]}]}, "station")


def test_the_line_comes_with_the_stream_and_again_only_when_it_changes(monkeypatch):
    rig = Rig(monkeypatch)
    live = RemoteLive(lambda *a: None)
    rig.cad.live_talkers, rig.cad.radios = live.heard, Radios()
    picked, pick = [], talkers.pick
    monkeypatch.setattr(talkers, "pick", lambda *a: picked.append(1) or pick(*a))
    it = iter(rig.open()[1])
    next(it)
    ingest(rig, 0)
    start = rig.relay.streams["s1"].start
    got = lines(next(it))
    assert "talker" not in [g["type"] for g in got]
    live.update([fm(start + 0.1, "1")])
    ingest(rig, 1)
    got = lines(next(it))
    line = next(g for g in got if g["type"] == "talker")
    assert line == {"type": "talker", "sid": "s1", "unit": "E99", "at": round(start + 0.1, 3)}
    schema = oas.bundle({"$ref": "schemas/ListenLine.yaml"}, oas.SPEC_DIR / "openapi.yaml")
    assert not list(Draft202012Validator(schema).iter_errors(line))
    ingest(rig, 2)
    before = len(picked)
    assert "talker" not in [g["type"] for g in lines(next(it))]
    assert len(picked) == before                  # nothing new on its channel: not picked again
