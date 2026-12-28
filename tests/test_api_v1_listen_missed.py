"""A missed transmission said early on a listen (#1509, sizeup/api/v1/missed.py): `coming` before the next one on its
channel, ended by its `recording` or `not_coming`. Invented radios; no audio is played."""
from __future__ import annotations

import base64

from jsonschema import Draft202012Validator

from sizeup.api.v1 import holdstats
from sizeup.api.v1 import listen as listen_mod
from sizeup.cloud.hub import RemoteLive
from tests import openapi_spec as oas
from tests.test_api_v1_listen_clips import COUNTY_TG, FM, Rig, cad, said  # noqa: F401 - cad: the fixture


class Air:
    """A listen open for a while, the station's talkers and streams."""

    def __init__(self, cad, **kw):
        self.cad, self.live = cad, RemoteLive(lambda *a: None)
        cad.live_talkers = self.live.heard
        cad.live_relay.want.phone("test", [COUNTY_TG])
        self.rig = Rig(cad)
        self.it = self.rig.open(keys=(COUNTY_TG, FM), **kw)
        cad.clock.t += 6
        self.now = cad.clock()

    def keyed(self, *ago):
        self.live.update([{"key": f"p25:westchester:{i}:4{i}", "system": "p25", "tg": 65001, "radio_id": "",
                           "talk_since": self.now - a, "alias": ""} for i, a in enumerate(ago)])

    def stream(self, sid, ago, emergency=False):
        start = self.now - ago
        self.cad.live_relay.ingest({"streams": [{
            "sid": sid, "key": COUNTY_TG, "kind": "p25", "start": start, "emergency": emergency,
            "chunks": [{"seq": 0, "t0": start, "ms": 250, "codec": "mulaw8k",
                        "data": base64.b64encode(b"\xff" * 2000).decode()}]}]}, "station")

    def got(self):
        return self.rig.next(self.it)


def types(lines):
    return [x["type"] for x in lines if x["type"] in ("stream", "coming", "audio", "recording", "not_coming")]


def valid(lines):
    schema = oas.bundle({"$ref": "schemas/ListenLine.yaml"}, oas.SPEC_DIR / "openapi.yaml")
    assert not [e for x in lines for e in Draft202012Validator(schema).iter_errors(x)]


def test_coming_before_the_later_ones_first_sound_then_its_recording_with_the_ref(cad):
    air = Air(cad)
    air.keyed(4.0, 1.2)
    air.stream("s2", 1.2)
    got = air.got()
    assert types(got) == ["stream", "coming", "audio"]
    line = next(x for x in got if x["type"] == "coming")
    assert line == {"type": "coming", "ref": line["ref"], "channel": COUNTY_TG, "at": round(air.now - 4.0, 3),
                    "hold_s": 2.5}
    said(cad, COUNTY_TG, "c1", start=air.now - 3.9, end=air.now - 2.0)
    rec = [x for x in air.got() if x["type"] in ("recording", "not_coming")]
    assert [(x["type"], x["id"], x["ref"]) for x in rec] == [("recording", "c1", line["ref"])]
    valid([line, *rec])
    cad.clock.t += 10
    assert types(air.got()) == []


def test_two_missing_and_time_runs_out(cad):
    air = Air(cad)
    air.keyed(5.0, 3.0, 1.2)
    air.stream("s3", 1.2)
    got = air.got()
    assert types(got) == ["stream", "coming", "coming", "audio"]
    refs = {x["ref"] for x in got if x["type"] == "coming"}
    cad.clock.t += 2
    back = [x for x in air.got() if x["type"] == "not_coming"]
    assert {x["ref"] for x in back} == refs and len(refs) == 2
    valid(back)


def test_one_keyed_just_before_the_later_one_is_still_held_for(cad):
    air = Air(cad)
    air.keyed(2.4, 1.2)                                     # within the 1.5 s the later stream could be its own
    air.stream("s2", 1.2)
    assert types(air.got()) == ["stream", "coming", "audio"]


def test_its_stream_coming_after_all_takes_it_back_after_its_sound(cad):
    air = Air(cad)
    air.keyed(3.0, 1.0)
    air.stream("s2", 1.0)
    assert "coming" in types(air.got())
    air.stream("s1", 3.0)
    assert types(air.got()) == ["stream", "audio", "not_coming"]


def test_a_row_with_no_sound_takes_it_back(cad):
    air = Air(cad)
    air.keyed(4.0, 1.2)
    air.stream("s2", 1.2)
    assert "coming" in types(air.got())
    said(cad, COUNTY_TG, "c1", start=air.now - 4.0, end=air.now - 3.5)
    del cad.audio["c1"]
    assert types(air.got()) == ["not_coming"]


def test_nothing_where_nothing_is_missing_or_nothing_may_be_held(cad):
    for keyed, streams in (((1.2,), [("s2", 1.2, False)]),                        # nothing before it
                           ((4.0, 1.2), [("s1", 4.0, False), ("s2", 1.2, False)]),  # heard
                           ((4.0, 1.2), [("s2", 1.2, True)]),                       # an emergency's
                           ((4.0,), []),                                            # nothing follows
                           ((40.0, 1.2), [("s2", 1.2, False)]),                     # long ago
                           ((5.0, 3.0), [("s2", 3.0, False)])):                     # too late to hold
        cad.live_relay.streams.clear()
        air = Air(cad)
        air.keyed(*keyed)
        for sid, ago, emergency in streams:
            air.stream(f"{sid}-{len(keyed)}-{ago}-{emergency}", ago, emergency)
        got = types(air.got())
        assert "coming" not in got and "not_coming" not in got, (keyed, streams)


def test_a_listen_that_asks_no_recordings_is_as_before(cad):
    air = Air(cad, recordings=["false"])
    air.keyed(4.0, 1.2)
    air.stream("s2", 1.2)
    assert types(air.got()) == ["stream", "audio"]


def test_a_row_handed_in_with_no_sound_takes_it_back_without_a_read(cad):
    air = Air(cad)
    air.keyed(4.0, 1.2)
    air.stream("s2", 1.2)
    assert "coming" in types(air.got())
    air.rig.listens.fresh.mono = lambda: air.rig.t
    air.rig.listens.fresh._at = air.rig.t + 1e6                 # no read
    said(cad, COUNTY_TG, "c1", start=air.now - 4.0, end=air.now - 3.5)
    del cad.audio["c1"]
    assert types(air.got()) == ["not_coming"]


def test_two_listens_of_one_device_never_share_a_ref(cad):
    refs = []
    for n in range(2):
        cad.live_relay.streams.clear()
        air = Air(cad)                                          # the same device: it supersedes the one before
        air.keyed(4.0, 1.2)
        air.stream(f"s{n}", 1.2)
        refs += [x["ref"] for x in air.got() if x["type"] == "coming"]
    assert len(refs) == 2 == len(set(refs))


def counted(listens) -> str:
    """The line the hub would log once everything said so far has settled."""
    said_ = []
    listens.tally.tick(0.0, said_.append)
    listens.tally.tick(1000.0, said_.append)
    listens.tally.tick(2000.0, said_.append)
    return "\n".join(said_)


def held(cad, **kw):
    air = Air(cad, **kw)
    air.keyed(4.0, 1.2)
    air.stream("s2", 1.2)
    assert "coming" in types(air.got())
    return air


def test_counted_once_however_many_listen(cad):
    air = Air(cad)
    other = air.rig.open(keys=(COUNTY_TG,), device="d2")
    cad.clock.t += 6
    air.now = cad.clock()
    air.keyed(4.0, 1.2)
    air.stream("s2", 1.2)
    assert "coming" in types(air.got()) and "coming" in types(air.rig.next(other))
    said(cad, COUNTY_TG, "c1", start=air.now - 4.0, end=air.now - 2.0)
    air.got(), air.rig.next(other)
    line = counted(air.rig.listens)
    assert line.count("county: 1 streams, 1 with a hold: recording named 1 (") == 2, line     # the window and since start
    assert COUNTY_TG not in line and "c1" not in line


def test_each_way_of_ending_is_counted(cad, monkeypatch):
    def ends(how, then):
        cad.live_relay.streams.clear()
        cad.clock.t += 100
        air = held(cad)
        then(air)
        line = counted(air.rig.listens)
        assert f"with a hold: {how} 1" in line, (how, line)
        return line

    def silent(air):
        said(cad, COUNTY_TG, "quiet", start=air.now - 4.0, end=air.now - 3.5)
        del cad.audio["quiet"]
        air.got()

    def out_then_recorded(air):
        cad.clock.t += 3
        air.got()
        said(cad, COUNTY_TG, "slow", start=air.now - 3.9, end=air.now - 3.0)
        air.got()

    ends("its stream came", lambda air: (air.stream("s1", 4.0), air.got()))
    ends("no audio", silent)
    assert "recording after time ran out" not in ends("out of time", lambda air: (setattr(cad.clock, "t", cad.clock.t + 3),
                                                                                  air.got()))
    assert "out of time 1 (" in (line := ends("out of time", out_then_recorded)) and \
        "recording after time ran out 1 (" in line, line
    def switched_off(air):
        monkeypatch.setattr(listen_mod.Body, "_recorded", lambda self, channel: False)
        said(cad, COUNTY_TG, "off", start=air.now - 3.9, end=air.now - 2.0)
        assert [x["type"] for x in air.got() if x["type"] in ("recording", "not_coming")] == ["not_coming"]
        monkeypatch.undo()

    ends("channel off", switched_off)
    ends("listen left", lambda air: None)


def test_a_count_that_fails_never_touches_the_listen(cad, monkeypatch):
    air = Air(cad)
    monkeypatch.setattr(air.rig.listens.tally, "tick", lambda *a: 1 / 0)
    air.keyed(4.0, 1.2)
    air.stream("s2", 1.2)
    assert types(air.got()) == ["stream", "coming", "audio"]


def test_a_renewed_listen_holds_for_nothing_keyed_before_it_opened(cad):
    first = Air(cad)
    now = first.now
    first.keyed(4.0, 1.2)                                       # the first was heard on the listen before ...
    cad.clock.t += 0.5
    again = first.rig.open(keys=(COUNTY_TG,), since=[str(int(now - 30))])    # ... which the new one can't know
    first.stream("s2", 1.2)
    got = types(first.rig.next(again))
    assert "audio" in got and "coming" not in got, got


def test_said_after_a_hold_was_counted_is_dropped():
    tally, lines = holdstats.Tally(), []
    tally.put("held", COUNTY_TG, 100.0)
    tally.put("end", COUNTY_TG, 100.0, "out of time", 2.5)
    tally.tick(0.0, lines.append)
    tally.tick(1000.0, lines.append)                            # counted
    tally.put("late", COUNTY_TG, 100.0, 95.0)
    tally.put("end", COUNTY_TG, 100.0, "recording named", 95.0)
    tally.tick(1001.0, lines.append)
    tally.tick(3000.0, lines.append)
    assert len(lines) == 1 and "out of time 1" in lines[0] and "listen left" not in lines[0], lines
