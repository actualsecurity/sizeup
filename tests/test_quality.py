"""How well a station heard each copy (#1071 S1, sizeup/radio/quality.py): the optional `q` block on every FM traffic,
airband, paging and P25 transmission, measured from what the squelch or trunk-recorder already had, on the segment's
worker. One station's behaviour is unchanged: the rows, clips, speech-to-text and pushes are the same with it, and the
hub keeps it as an opaque extra. The FM audio is a real FG1 capture (tests/fixtures/fg1); its hiss and the weaker
copies' noise are synthetic. Every id, number and name is made up."""
from __future__ import annotations

import copy
import json
import wave
from pathlib import Path

import numpy as np
import pytest

from sizeup.app import App
from sizeup.radio import page as page_mod
from sizeup.radio import quality
from sizeup.radio.am import CarrierSquelch
from sizeup.radio.fm import FRAME, RATE, Channel, NoiseSquelch, Segment
from sizeup.radio.p25 import PARTS_DIR, CallIngest, split_call
from tests import contracts as c
from tests import contracts_lane as lane
from tests.test_app import tone, voice
from tests.test_cloud import base
from tests.test_contracts_events import OF_THE_ROW, changed, snapshot
from tests.test_p25 import day_dir, settled, tr_call
from tests.test_p25_per_tx import stem_of, write_part

FIXTURES = Path(__file__).resolve().parent / "fixtures"
DEFS = c.load(lane.EVENTS)["$defs"]
ANALOG = {"q20", "q50", "q_open", "q_close", "q_max", "hiss", "quieted", "dropouts", "clip", "vsnr"}
P25 = {"err", "spk", "samples", "freq", "slot", "call_num", "src", "sig", "noise"}
T0 = 2_000_000_000.0
rng = np.random.default_rng(1071)


def fg1() -> np.ndarray:
    """A real FG1 transmission as rtl_fm demodulated it (the carrier-up part: the clip's source)."""
    with wave.open(str(FIXTURES / "fg1" / "FG1-1791491541708.src.wav")) as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float64) / 32768.0


def hiss(s: float, amp: float = 0.4) -> np.ndarray:
    """No carrier: the discriminator's wideband noise."""
    return amp * rng.standard_normal(int(RATE * s))


def fainter(audio: np.ndarray, q_db: float) -> np.ndarray:
    """The same transmission heard on a weaker carrier: FM's discriminator noise (rising with frequency) q_db under the
    idle hiss added."""
    x = 0.4 * 10 ** (-q_db / 20) * rng.standard_normal(len(audio))
    f = np.fft.rfft(x) * np.fft.rfftfreq(len(x), 1 / RATE) / 6000.0
    return audio + np.fft.irfft(f, len(x))


def squelched(audio: np.ndarray, sq=None) -> list[Segment]:
    """audio after 3 s of hiss and before 2 s of it, through a real squelch, 50 ms at a time as the reader feeds it."""
    sq = sq or NoiseSquelch()
    clock = {"t": T0}
    sq.clock = lambda: clock["t"]
    a = np.concatenate([hiss(3.0), audio, hiss(2.0)])
    out = []
    for i in range(0, len(a) - FRAME + 1, FRAME):
        clock["t"] += FRAME / RATE
        s = sq.feed(a[i:i + FRAME])
        if s is not None:
            out.append(s)
    return out


def sane_analog(q: dict) -> None:
    assert set(q) <= ANALOG and {"q20", "q50", "q_open", "q_close", "q_max", "quieted", "dropouts", "clip"} <= set(q)
    assert q["q20"] <= q["q50"] <= q["q_max"] and q["q_open"] <= q["q_max"] and q["q_close"] <= q["q_max"]
    assert all(0.0 <= q[k] <= 1.0 for k in ("quieted", "dropouts", "clip"))
    assert all(isinstance(v, (int, float)) and np.isfinite(v) for v in q.values())
    assert json.loads(json.dumps(q, allow_nan=False)) == q                 # (strict JSON)


def conforms(kind_vector: str, q: dict) -> None:
    """The recorded event of that kind with this `q`: valid against station-events, no key it does not name."""
    post = copy.deepcopy(dict(c.vectors(lane.EVENTS, "valid"))[kind_vector])
    post["events"][0]["data"]["q"] = q
    lane.conforms(post)


# -- FM traffic: the real squelch, a real capture ------------------------------------------------------------------------

def test_fm_quality_comes_from_the_squelchs_own_frames_and_is_made_on_the_worker_not_the_reader():
    x = fg1()
    [seg] = squelched(x)
    assert len(seg.qs) == len(seg.audio) // FRAME and seg.q_levels == (10.0, 6.0)   # (the frames of the clip)
    assert "q_stats" not in vars(seg)                    # the reader kept its levels; nothing was measured on it
    before = seg.audio.copy()
    q = quality.block(seg)
    sane_analog(q)
    assert set(q) == ANALOG
    assert np.array_equal(seg.audio, before)            # the clip itself untouched
    assert q["q50"] == round(float(np.median(seg.qs)), 1) and abs(q["q50"] - seg.quieting_db) < 1.0
    assert q["hiss"] == round(seg.hiss_db, 1) and q["dropouts"] == 0.0 and q["quieted"] > 0.8 and q["clip"] == 0.0
    assert quality.block(seg) == q                      # (once: cached on the segment)
    conforms("traffic-fm.json", q)


def test_a_weaker_copy_of_the_same_transmission_scores_lower():
    """What a hub will compare: the same transmission on a stronger and a weaker carrier (two stations)."""
    x = fg1()
    strong = quality.block(squelched(fainter(x, 22.0))[0])
    weak = quality.block(squelched(fainter(x, 11.0))[0])
    assert weak["q20"] < strong["q20"] - 3 and weak["q50"] < strong["q50"] - 3
    assert weak["quieted"] < strong["quieted"]
    assert abs(weak["hiss"] - strong["hiss"]) < 1.0      # (the same reference: each station's own idle hiss)


def test_a_fade_inside_the_transmission_shows_as_dropouts():
    x = fg1()
    gone = slice(int(5.0 * RATE), int(5.3 * RATE))       # the carrier gone for 0.3 s, back inside the hang
    y = x.copy()
    y[gone] = hiss(0.3)
    [seg] = squelched(y)
    q = quality.block(seg)
    assert 0.0 < q["dropouts"] < 0.1 and q["q20"] < q["q50"]


def test_clipping_is_measured_as_demodulated_before_the_clips_level_is_set():
    x = np.clip(fg1() * 3.0, -1.0, 1.0)                  # an over-deviating transmitter, clipped in the demodulator
    [seg] = squelched(x)
    q = quality.block(seg)
    assert q["clip"] > 0.0
    from sizeup.stt import radio_voice
    assert np.max(np.abs(radio_voice(seg.audio))) < 0.98 # (the stored clip's level is set: no clip to see there)


def test_fm_traffic_carries_q_and_nothing_else_of_its_row_changes(tmp_path, monkeypatch):
    """App._segment: the transmission gets `q`; with the squelch's levels left off (an older squelch), the same
    transmission is the same row, the same clip and the same speech-to-text input, without `q`."""
    app = App(base(clips_dir=str(tmp_path / "clips")))
    got = []
    monkeypatch.setattr(app, "_stt", lambda item, audio, eng, key, late=False: got.append((item, audio.copy(), eng, key)))
    [seg] = squelched(fg1())
    plain = copy.copy(seg)
    plain.qs = plain.q_levels = None
    plain.start, plain.end = seg.start + 60.0, seg.end + 60.0
    app._segment(Channel(453.0375, "FG1"), seg)
    app._segment(Channel(453.0375, "FG1"), plain)
    (a, audio_a, *rest_a), (b, audio_b, *rest_b) = got
    sane_analog(a.q)
    assert not hasattr(b, "q")
    da, db = a.as_dict(), b.as_dict()
    da.pop("q")
    for d in (da, db):
        d.pop("id"), d.pop("start"), d.pop("end")
    assert da == db and np.array_equal(audio_a, audio_b) and rest_a == rest_b
    assert (tmp_path / "clips" / f"{a.id}.wav").read_bytes()[44:] == (tmp_path / "clips" / f"{b.id}.wav").read_bytes()[44:]


# -- airband (AM) --------------------------------------------------------------------------------------------------------

def envelope(carrier: float, s: float, mod: np.ndarray | None = None) -> np.ndarray:
    """An AM receiver's envelope: the noise floor, and a carrier modulated by mod."""
    x = 0.01 + 0.002 * rng.standard_normal(int(s * RATE))
    if carrier:
        x = x + carrier * (1 + (0.5 * mod / np.max(np.abs(mod)) if mod is not None else 0.0))
    return np.abs(x)


def am_segment(carrier: float, fade: bool = False) -> Segment:
    sq = CarrierSquelch()
    clock = {"t": T0}
    sq.clock = lambda: clock["t"]
    on = envelope(carrier, 4.0, voice(4.0))
    if fade:
        on[int(2.0 * RATE):int(2.3 * RATE)] = envelope(0, 0.3)   # the carrier gone for 0.3 s (inside the hang)
    a = np.concatenate([envelope(0, 4.0), on, envelope(0, 2.0)])
    out = []
    for i in range(0, len(a) - FRAME + 1, FRAME):
        clock["t"] += FRAME / RATE
        s = sq.feed(a[i:i + FRAME])
        if s is not None:
            out.append(s)
    [seg] = out
    return seg


def test_airband_quality_is_the_carrier_over_the_floor_measured_before_the_agc():
    seg = am_segment(0.1)
    q = quality.block(seg)
    sane_analog(q)
    assert set(q) == ANALOG
    assert abs(q["q50"] - seg.quieting_db) < 0.5 and q["vsnr"] == seg.snr_db and q["hiss"] == round(seg.hiss_db, 1)
    assert q["quieted"] == 1.0 and q["dropouts"] == 0.0 and q["clip"] == 0.0
    weaker, faded = quality.block(am_segment(0.03)), quality.block(am_segment(0.1, fade=True))
    assert weaker["q50"] < q["q50"] - 6 and weaker["vsnr"] < q["vsnr"]
    assert faded["dropouts"] > 0.0 and faded["quieted"] < 1.0
    conforms("traffic-airband.json", q)


def test_an_airband_transmission_carries_q(tmp_path, monkeypatch):
    app = App(base(clips_dir=str(tmp_path / "clips")))
    got = []
    monkeypatch.setattr(app, "_stt", lambda item, audio, eng, key, late=False: got.append(item))
    seg = am_segment(0.1)
    app._airband_segment(Channel(118.5, "Tower"), seg)
    [t] = got
    assert t.q == quality.block(seg) and t.carrier_db == round(seg.quieting_db, 1)


# -- paging -------------------------------------------------------------------------------------------------------------

def page_audio() -> np.ndarray:
    return np.concatenate([tone(349.1, 1.0), tone(311.1, 3.0), np.zeros(int(0.2 * RATE)), voice(6.0)])


def keyed(audio: np.ndarray) -> np.ndarray:
    """On the air: the carrier's own residual noise under it (about 26 dB of quieting)."""
    return audio + 0.02 * rng.standard_normal(len(audio))


def test_a_page_carries_q_over_its_transmissions_and_each_parts_own_with_its_place(tmp_path, monkeypatch):
    """A page that faded and came back (the continuation window, PageHold): `q` over both, and `parts` with where each
    lies in the page's clip."""
    app = App(base(clips_dir=str(tmp_path / "clips")))
    monkeypatch.setattr(app, "_stt", lambda *a, **k: None)
    sent = []
    monkeypatch.setattr(app, "_emit", lambda kind, data, clip=None: sent.append((kind, data)))
    sq = app._receiver("South 2").new_squelch()          # (South 2's own: its hang and continuation window)
    segs = squelched(np.concatenate([keyed(page_audio()), hiss(2.5), keyed(voice(3.0, seed=4))]), sq)
    assert len(segs) == 2 and segs[1].cont
    for s in segs:
        app._segment(Channel(470.2, "South 2"), s)
    for p in app.pagehold.due(T0 + 600):
        app._page_done(p)
    [(kind, d)] = [x for x in sent if x[0] == "page"]
    q = d["q"]
    sane_analog({k: v for k, v in q.items() if k != "parts"})
    assert len(q["parts"]) == 2
    (a0, a1), (b0, b1) = q["parts"][0]["span"], q["parts"][1]["span"]
    assert a0 == 0.0 and abs(a1 - (segs[0].end - segs[0].start)) < 0.01 and abs(b0 - (segs[1].start - segs[0].start)) < 0.01
    assert abs(b1 - (d["end"] - d["start"])) < 0.06
    for part in q["parts"]:
        sane_analog({k: v for k, v in part.items() if k != "span"})
    conforms("page.json", q)


def test_a_transmission_cut_into_two_pages_gives_each_its_own_frames():
    """split_pages (#183): a second page's tones after the first's message: each page's levels are its own frames."""
    audio = np.concatenate([page_audio(), tone(349.1, 1.0), tone(311.1, 3.0), np.zeros(int(0.2 * RATE)), voice(4.0)])
    seg = Segment(T0, T0 + len(audio) / RATE, audio.astype(np.float32), 25.0, hiss_db=-30.0,
                  qs=[20.0] * (len(page_audio()) // FRAME) + [30.0] * ((len(audio) - len(page_audio())) // FRAME),
                  q_levels=(10.0, 6.0))
    from sizeup.radio.tones import TonePlan
    from sizeup.config import ToneCode
    plan = TonePlan([ToneCode("Port Chester FD", 349.1, 311.1, "PCFD")])
    tones, seq = page_mod.decode_tones(seg.audio, plan)
    pieces = page_mod.split_pages(seg, tones, seq)
    assert len(pieces) == 2
    qa, qb = (quality.block(p.seg) for p in pieces)
    assert qa["q50"] == 20.0 and qb["q50"] == 30.0
    assert all(abs(len(p.seg.qs) - len(p.seg.audio) / FRAME) <= 1 for p in pieces)


# -- P25 ----------------------------------------------------------------------------------------------------------------

def test_a_p25_calls_pieces_carry_trunk_recorders_counts_for_their_own_transmissions(tmp_path):
    d = day_dir(tmp_path)
    ing = CallIngest(tmp_path, {307: "Fire/EMS 15"}, on_call=lambda c: None).prime()
    tr_call(d, "307-1790954731.970_478187500.1-call_11", [
        (41228, 2.5, 0.4, "77A4"), (-1, 1.8, 0.6, ""), (600008, 3.0, 0.0, "60 Ctrl OP 8")])
    meta = d / "307-1790954731.970_478187500.1-call_11.json"
    j = json.loads(meta.read_text())
    j.update(signal=-48.46, noise=-110.21)
    for k, f in enumerate(j["freqList"]):
        f.update(error_count=[4, 0, 17][k], spike_count=[1, 0, 2][k])
    meta.write_text(json.dumps(j))
    [call] = settled(ing)
    pieces = split_call(call)
    assert [p.q for p in pieces] == [
        {"err": 4, "spk": 1, "freq": 478187500, "slot": 1, "call_num": 11, "src": 41228, "sig": -48.5, "noise": -110.2},
        {"err": 0, "spk": 0, "freq": 478187500, "slot": 1, "call_num": 11, "sig": -48.5, "noise": -110.2},
        {"err": 17, "spk": 2, "freq": 478187500, "slot": 1, "call_num": 11, "src": 600008, "sig": -48.5, "noise": -110.2}]
    for p in pieces:
        assert set(p.q) <= P25
        conforms("traffic-p25.json", p.q)


def test_a_fragment_merged_into_a_piece_adds_its_counts_and_a_phase_1_call_has_no_slot_and_a_number_from_its_name(tmp_path):
    d = day_dir(tmp_path)
    ing = CallIngest(tmp_path, {307: "Fire/EMS 15"}, on_call=lambda c: None).prime()
    tr_call(d, "307-1790954800_478187500-call_12", [(41228, 2.0, 0.1, "77A4"), (-1, 0.2, 0.0, "", True)])
    meta = d / "307-1790954800_478187500-call_12.json"
    j = json.loads(meta.read_text())
    j.update(tdma_slot=-1, phase2_tdma=0)
    del j["call_num"]                                    # (an older trunk-recorder's JSON: its file names the number)
    j["freqList"][1]["error_count"] = 9
    meta.write_text(json.dumps(j))
    [call] = settled(ing)
    [piece] = split_call(call)                           # (0.2 s, no ID, silent: merged into the one before)
    assert piece.q == {"err": 9, "spk": 0, "freq": 478187500, "call_num": 12, "src": 41228}


def test_a_per_tx_part_carries_its_sidecars_numbers(tmp_path):
    base_dir = tmp_path / "in"
    parts = []
    ing = CallIngest(base_dir, {9211: "PD Disp"}, on_call=lambda c: None).prime()
    ing.per_tx, ing.on_part = "on", lambda c: parts.append(c) or True
    stem = stem_of(9211, T0 - 10, 9)
    write_part(base_dir, stem, 0, 2001234, T0 - 10, 2.0, tg=9211)
    sidecar = base_dir / PARTS_DIR / f"{stem}-t0.json"
    j = json.loads(sidecar.read_text())
    j.update(error_count=6, spike_count=1)
    sidecar.write_text(json.dumps(j))
    ing.poll()
    [part] = parts
    [piece] = split_call(part)
    assert piece.q == {"err": 6, "spk": 1, "samples": 16000, "freq": 770181250, "slot": 1, "call_num": 9,
                       "src": 2001234}
    conforms("traffic-p25.json", piece.q)


def test_a_talker_named_from_a_grant_is_no_decoded_src():
    from sizeup.radio.p25 import Call, Turn
    call = Call("c-call_3", 307, "Fire/EMS 15", T0, T0 + 2, ["77A4"], np.zeros(32000, np.float32), "",
                [Turn(0.0, "77A4", "41228", "77A4", 2.0, T0, 2, via="grant", freq=478187500.0)], call_num=3)
    [piece] = split_call(call)
    assert piece.q == {"err": 2, "spk": 0, "freq": 478187500, "call_num": 3}


# -- the hub: an older one, and this one, take it and change nothing ----------------------------------------------------

def test_the_hub_keeps_q_as_an_opaque_extra_and_its_rows_clips_and_speech_to_text_are_the_same(tmp_path):
    """The hub's ingest as it is (and as every hub before this was: it keeps a lower-case key it does not know on its
    copy, contracts README E4): a transmission with `q` and the same one without it make the same radio log row and the
    same speech-to-text runs; only the hub's own copy differs, by `q`. A page's `q` is not read at all."""
    lv = lane.Lane(tmp_path)
    try:
        app = lv.hub.app
        vectors = dict(c.vectors(lane.EVENTS, "valid"))
        for name in ("traffic-fm.json", "traffic-p25.json", "traffic-airband.json", "traffic-another-system.json"):
            data = vectors[name]["events"][0]["data"]
            assert "q" in data, name
            snaps = []
            for k, d in enumerate((data, {x: v for x, v in data.items() if x != "q"})):
                d = dict(d, id=f"probe-{name[:12]}-{k}")
                if "call_id" in d:
                    d["call_id"] = d["id"]
                app.apply("traffic", d, None)
                snaps.append(snapshot(lv, d["id"]))
            assert {p for p in changed(snaps[0], snaps[1]) if not OF_THE_ROW.search(p)} == {".copy[0].q"}, name
            assert snaps[0]["copy"][0]["q"] == data["q"]
        page = vectors["page.json"]["events"][0]["data"]
        for k, d in enumerate((page, {x: v for x, v in page.items() if x != "q"})):
            app.apply("page", dict(d, id=f"pg{k:08d}"), None)
        held = {p.id: p for p in app.pages}
        assert not hasattr(held["pg00000000"], "q")
        assert {k: v for k, v in vars(held["pg00000000"]).items() if k != "id"} == \
            {k: v for k, v in vars(held["pg00000001"]).items() if k != "id"}
    finally:
        lv.close()


# -- the bytes it adds ----------------------------------------------------------------------------------------------------

BYTES_MAX = {"traffic-fm.json": 170, "traffic-airband.json": 170, "page.json": 170, "traffic-p25.json": 140,
             "traffic-another-system.json": 110}


@pytest.mark.parametrize("name", sorted(BYTES_MAX))
def test_the_bytes_q_adds_to_an_event(name):
    """As the outbox stores and posts it (compact JSON): `,"q":{...}`. A page joined from two transmissions adds its
    `parts` (about 150 B each); the clip's base64 (some 20 KB a second of FLAC or WAV) dwarfs either."""
    data = dict(c.vectors(lane.EVENTS, "valid"))[name]["events"][0]["data"]
    with_q = len(json.dumps(data, separators=(",", ":")))
    without = len(json.dumps({k: v for k, v in data.items() if k != "q"}, separators=(",", ":")))
    added = with_q - without
    print(f"{name}: +{added} B per event")
    assert 40 < added <= BYTES_MAX[name]


# -- never in a recording's way (review of #1080) ---------------------------------------------------------------------------

def test_when_measuring_fails_every_copy_is_recorded_transcribed_and_sent_as_before_without_q(tmp_path, monkeypatch):
    """Any error in the quality numbers: no `q`, and the transmission is the same row, clip, text and event it is
    without them: FM traffic, a page, the airband, a P25 call. Each kind's error is logged, once here."""
    def broken(*a, **k):
        raise ValueError("synthetic")
    monkeypatch.setattr(quality, "stats", broken)
    monkeypatch.setattr(quality, "p25_block", broken)
    monkeypatch.setattr(quality, "_errors", {})
    said = []
    monkeypatch.setattr(quality, "LOG", said.append)
    from tests.test_app import wait
    lv = lane.Lane(tmp_path)
    try:
        st = lv.rich_station(monkeypatch)
        t = T0 - 3600.0
        ids = {"fm": lane.fm(st, at=t), "airband": lane.airband(st, at=t + 20)}
        lane.page(st, at=t + 40)
        st._call(lane.p25_call(st, at=t + 60))
        ids["p25"] = "4101-1794990000_476075000.0-call_1"
        assert wait(lambda: {e["data"]["id"] for e in lv.events("traffic")} >= set(ids.values())
                    and lv.events("page_text") and st.link.outbox.pending()[0] == 0, 60)
        sent = {e["data"]["id"]: e["data"] for e in lv.events("traffic")}
        for k, tid in ids.items():
            d = sent[tid]
            assert "q" not in d and d["status"] == "done" and d["text"], (k, d)
            assert lv.hub.app.clip(tid), k                                  # (its clip is on the hub)
        for kind in ("page", "page_text"):
            [p] = lv.events(kind)
            assert "q" not in p["data"] and p["audio"] or kind == "page_text"
        assert lv.events("page_text")[0]["data"]["status"] == "done"
        assert {e["data"]["id"] for e in lv.events("traffic")} <= {t.id for t in lv.hub.app.store.loose} | {
            t.id for i in lv.hub.app.store.incidents for t in i.traffic}
        assert {k for k in quality.errors()} == {"fm", "airband", "page", "p25"}
        assert all(s.startswith("quality (") and "ValueError" in s for s in said)
        assert len([s for s in said if s.startswith("quality (fm)")]) == 1
    finally:
        lv.close()


def test_the_error_log_says_the_1st_10th_and_100th(monkeypatch):
    said = []
    monkeypatch.setattr(quality, "LOG", said.append)
    monkeypatch.setattr(quality, "_errors", {})
    seg = Segment(T0, T0 + 1, np.zeros(16000, np.float32), 20.0, qs=["not a level"] * 20, q_levels=(10.0, 6.0))
    for _ in range(120):
        assert quality.segment_q(seg) is None
    assert [s.split(" so far")[0] for s in said] == [f"quality (fm): not measured ({n}" for n in (1, 10, 100)]


def test_an_am_segments_audio_is_made_even_when_its_levels_cannot_be(monkeypatch):
    """The AGC's deferred work measures the levels first: an error there leaves no `q`, never a clip without audio."""
    monkeypatch.setattr(np, "count_nonzero", lambda *a, **k: (_ for _ in ()).throw(ValueError("synthetic")))
    seg = am_segment(0.1)
    monkeypatch.undo()
    assert seg.qs is None and quality.segment_q(seg, "airband") is None and len(seg.audio) > 0


def test_a_parts_call_number_is_checked_as_the_calls_is(tmp_path):
    """The sidecar's call_num: a number is taken; anything else is no part at all (refused as it is read, its
    transmission made at its call's end), and the call's own number comes from its file's name."""
    from sizeup.radio.p25 import _call_num
    assert _call_num({"call_num": 9}, "x-call_4") == 9
    for bad in ("9", None, -1, True, 9.5):
        assert _call_num({"call_num": bad}, "x-call_4") == 4
    assert _call_num({"call_num": "x"}, "no-number") is None
    base_dir = tmp_path / "in"
    parts, said = [], []
    ing = CallIngest(base_dir, {9211: "PD Disp"}, on_call=lambda c: None, on_event=said.append).prime()
    ing.per_tx, ing.on_part = "on", lambda c: parts.append(c) or True
    stem = stem_of(9211, T0 - 10, 9)
    write_part(base_dir, stem, 0, 2001234, T0 - 10, 2.0, tg=9211)
    sidecar = base_dir / PARTS_DIR / f"{stem}-t0.json"
    sidecar.write_text(json.dumps(dict(json.loads(sidecar.read_text()), call_num="nine")))
    ing.poll()
    assert parts == [] and any("not read" in s for s in said)
