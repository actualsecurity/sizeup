"""No alarm word is ever suggested to a speech-to-text engine (sizeup/stt_alarmwords.py, #1693). Made-up lists only."""

from types import SimpleNamespace

import pytest

from sizeup import stt_alarmwords as aw
from sizeup import sttmodels, stt_terms
from sizeup.app import App
from sizeup.cad.alarms import KEYWORDS, find
from sizeup.cloud.hub import HubApp


@pytest.mark.parametrize("term", [
    "Mayday", "MAYDAY", "may day", "Mayday mayday mayday", "emergency traffic", "Firefighter down", "member down inside",
    "lost firefighter", "lost a firefighter", "members trapped", "firefighter out of air", "PAR", "P.A.R.", "firefighter",
    "PAR is missing", "PAR one unaccounted", "emergency", "pan-pan", "declaring an emergency", "declares fuel emergency"])
def test_an_alarm_word_is_never_suggested(term):
    assert aw.alarming(term) and aw.clean_list(["Engine 60", term, "Main Street"]) == ["Engine 60", "Main Street"]


@pytest.mark.parametrize("term", [
    "Engine 60", "60 Control", "908", "Main Street", "fire", "working fire", "wires down", "person down", "roof collapse",
    "Firefighter Example", "medical emergency", "Emergency Services", "Traffic Court Road", "all members out", "Parsons Street",
    "second alarm", "", "..."])
def test_ordinary_terms_stay(term):
    assert not aw.alarming(term)


def test_the_phrases_set_in_settings_count_too_but_not_the_names_in_them():
    kws = ["code brown", "engine 60 needs help"]
    assert aw.alarming("Code Brown now", kws) and aw.alarming("brown", kws) and not aw.alarming("brown")
    assert not aw.alarming("Engine 60", kws) and not aw.alarming("60", kws)
    # the built-in ones stay out even when Settings lists others only
    assert aw.alarming("mayday", kws)


def test_neighbours_never_make_one_together():
    assert find("PAR check, Engine missing", KEYWORDS)[0]                    # (what it must not send)
    got = aw.clean_context(["Engine 60", "PAR check", "Engine missing", "Main Street"])
    assert got == ["Engine 60", "PAR check", "Main Street"] and not find(", ".join(got), KEYWORDS)[0]


def test_a_prompt_loses_only_the_piece():
    base = "Example Fire. Engine 60, Ladder 31, on scene. Main Street, 14:38."
    assert aw.clean_text(base) == base and aw.clean_text("") == ""
    assert aw.clean_text("Example Fire. Mayday, Engine 60, emergency traffic.") == "Example Fire. Engine 60."
    assert aw.clean_text("two  spaces, kept") == "two  spaces, kept"


def test_the_words_shipped_with_the_program_are_untouched():
    from sizeup import atc, stt_vocab
    texts = [atc.vocabulary()["prompt"]]
    texts += [str(p.get("prompt") or "") for p in stt_vocab.profiles()["profiles"].values()]
    assert len([t for t in texts if t]) >= 2
    for t in texts:
        assert aw.clean_text(t) == t


def test_a_list_loses_them_before_anything_uses_it(tmp_path):
    (tmp_path / "county_fire.txt").write_text("Engine sixty\nmayday\nfirefighter down\nworking fire\n")
    kws: list = []
    store = stt_terms.TermStore(stt_terms.DirFiles(tmp_path), log=lambda m: None,
                                keep=lambda t: aw.clean_list(t, kws))
    store.refresh()
    ts, v = store.get("county_fire"), store.v
    assert ts.terms == ("Engine sixty", "working fire")
    assert store.payload()["sets"]["county_fire"]["terms"] == ["Engine sixty", "working fire"]      # (the station's)
    # a phrase added in Settings: out, with a new version (the station and the AWS vocabularies follow)
    kws.append("working fire")
    store.refresh()
    store.refresh()
    assert store.get("county_fire").terms == ("Engine sixty",) and store.v != v


def _cad(*kws):
    return SimpleNamespace(alarms=SimpleNamespace(config=lambda: {"keywords": list(kws)}))


def test_the_finished_whisper_prompt_is_checked_wherever_the_word_came_from():
    ts = stt_terms.TermSet("county_fire", ("Engine 60", "mayday", "code brown"), "0" * 12)
    app = SimpleNamespace(cad=_cad("code brown"), _terms_for_item=lambda item: ts, _extra_prompt=lambda item: "Mayday, HQ.",
                          _base_prompt=lambda item, short=False: "Example Fire. Emergency traffic.")
    text, _v = App._prompt_v(app, SimpleNamespace())
    assert "HQ" in text and "Example Fire." in text
    assert not find(text, [*KEYWORDS, "code brown"])[0], text


def test_a_context_list_holds_none_from_any_of_its_sources():
    ts = stt_terms.TermSet("county_fire", ("mayday", "firefighter down", *(f"Street {c}" for c in "ABCDEFGHIJKLMNOP")), "0" * 12)
    app = SimpleNamespace(
        cad=_cad("code brown"), cfg=SimpleNamespace(stt_talker_prompt="ids"), _kind={}, hub=SimpleNamespace(log=print),
        stt_choices=SimpleNamespace(catalog={"m": {}}, model_for=lambda k, s: "m", callsigns=lambda k: ["HQ", "Code Brown"],
                                    plain=lambda k: []),
        _talker_names=lambda item: ["Engine 60", "Mayday"], _terms_for_item=lambda item: ts)
    job = SimpleNamespace(id="x", kind="page", extra={}, model="", context=[], plain=[])
    HubApp._pool_models(app, job, SimpleNamespace(source=""), "South 2")
    assert job.context[:3] == ["Engine 60", "HQ", "Street A"] and len(job.context) == sttmodels.CONTEXT_MAX
    assert not find(", ".join(job.context), [*KEYWORDS, "code brown"])[0]
    assert job.extra["ctx_names"] == ["Engine 60", "HQ"] and job.extra["list_vocab_v"]


def test_real_traffic_made_of_two_terms_is_kept():
    ctx = ["Engine 60", "shots fired", "Main Street"]
    assert not sttmodels.context_echo("Shots fired, shots fired.", ctx, 2.0)
    assert not sttmodels.context_echo("Shots fired, Main Street.", ctx, 2.0)


def test_a_long_list_is_looked_at_only_until_there_are_enough(monkeypatch):
    seen, real = [], aw.alarming
    monkeypatch.setattr(aw, "alarming", lambda x, k=(): seen.append(x) or real(x, k))
    got = aw.clean_list(["mayday", *(f"Street {i}" for i in range(5000))], cap=12)
    assert got == [f"Street {i}" for i in range(12)] and len(seen) == 13
