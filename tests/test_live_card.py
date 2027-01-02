"""The lock screen card's tokens (`live_card`, `live_card_start`; docs/mobile-api.md "Lock screen card"): registered
and removed by the phone that has them, kept with its push registration, never answered."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from sizeup.config import ConfigError, _mobile_with_env
from sizeup.push import service
from tests import openapi_spec as oas
from tests import test_api_v1_push_signin as push_signin
from tests.test_api_v1_auth import CASEY, RIVA, http
from tests.test_api_v1_push_signin import admin_revokes, sign_out
from tests.test_api_v1_responders_spec import errors, load
from tests.test_push import no_street_lists  # noqa: F401

FLAGS = ("auth", "push", "live_card", "live_card_start")
CARD = {"token": "0a1b2c3d" * 16, "environment": "sandbox", "activity_id": "00000000-0000-4000-8000-000000000001",
        "incident": 412, "seq": 100}
START = {"token": "4e5f6a7b" * 16, "environment": "sandbox", "seq": 100}
OTHER = "00000000-0000-4000-8000-000000000002"


def gone(activity=CARD["activity_id"], seq=200):
    return f"card?activity_id={activity}&seq={seq}"


class Served(push_signin.Hub):
    def __init__(self, tmp_path, monkeypatch, features=FLAGS):
        real = push_signin.hub_cfg
        monkeypatch.setattr(push_signin, "hub_cfg",
                            lambda path, **kw: real(path, **{**kw, "mobile_features": features}))
        super().__init__(tmp_path, monkeypatch)

    def call(self, method, path, tok, body=None):
        s, _, got = http(self.url, f"/api/v1/me/{path}", method, {"Authorization": f"Bearer {tok['access_token']}"},
                         None if body is None else json.dumps(body).encode())
        return s, json.loads(got) if got else None


    def live(self):
        return sorted(r["what"] for r in self.all_rows() if r["token"])

    def all_rows(self):
        store = self.push.store
        return store.q("SELECT * FROM push_cards") if store.has("push_cards") else []


@pytest.fixture
def served(tmp_path, monkeypatch):
    h = Served(tmp_path, monkeypatch)
    yield h
    h.stop()


def _phone(served, who=CASEY):
    tok = served.sign_in(who)
    assert served.register(tok)[0] == 200
    return tok


def test_a_phone_registers_replaces_and_removes_its_tokens_and_none_is_answered(served):
    tok = _phone(served)
    assert served.call("PUT", "card", tok, CARD) == (204, None)
    assert served.call("PUT", "card-start", tok, START) == (204, None)
    newer = {**CARD, "token": "ff" * 80, "incident": 413, "seq": 101}
    assert served.call("PUT", "card", tok, newer) == (204, None)
    rows = {r["what"]: r for r in served.all_rows()}
    assert (rows["card"]["token"], rows["card"]["incident"], rows["start"]["token"]) == ("ff" * 80, 413, START["token"])
    assert served.call("DELETE", gone(), tok) == (204, None)
    assert served.call("DELETE", gone(), tok) == (204, None)
    assert served.live() == ["start"]
    assert served.call("DELETE", "card-start?seq=200", tok) == (204, None) and served.live() == []


def test_a_phone_that_is_not_registered_for_alerts_is_refused(served):
    tok = served.sign_in(CASEY)
    for path, body in (("card", CARD), ("card-start", START)):
        s, out = served.call("PUT", path, tok, body)
        assert s == 409 and out["error"]["code"] == "not_registered"
    assert served.all_rows() == []


def test_the_tokens_go_with_the_registration_and_a_token_is_one_phones(served):
    casey, riva = _phone(served, CASEY), served.sign_in(RIVA)
    assert served.api("PUT", "/api/v1/me/push", riva, {"token": "cd" * 32, "environment": "production",
                                                       "notifications": "authorized", "critical": "authorized"})[0] == 200
    served.call("PUT", "card-start", casey, START)
    served.call("PUT", "card-start", riva, START)                          # the same token: the newest phone has it
    assert len(served.all_rows()) == 1
    served.call("PUT", "card", riva, CARD)
    assert served.call("DELETE", "push", riva)[0] == 200                   # sign-out's removal
    assert served.all_rows() == []


def _with_tokens(served):
    tok = _phone(served)
    assert served.call("PUT", "card", tok, CARD)[0] == 204
    assert served.call("PUT", "card-start", tok, START)[0] == 204
    return tok, served.all_rows()[0]["device_id"]


def test_the_tokens_go_with_the_sign_out(served):
    tok, did = _with_tokens(served)
    sign_out(served, tok)
    assert served.all_rows() == [] and served.push.card_tokens(did) == {}


def test_the_tokens_go_with_a_revoked_device(served):
    tok, _ = _with_tokens(served)
    admin_revokes(served, tok)
    assert served.all_rows() == []


def test_the_sender_gets_nothing_for_a_sign_in_that_ran_out(served, monkeypatch):
    _, did = _with_tokens(served)
    monkeypatch.setattr(served.push.signin, "session_live", lambda _: False)
    assert served.push.card_tokens(did) == {}


def test_a_token_is_in_push_cards_and_nowhere_else(served, capsys):
    tok, did = _with_tokens(served)
    served.call("PUT", "card", tok, {**CARD, "incident": "412"})        # refused: nor in that answer or its log line
    served.ring()
    mine = (CARD["token"], START["token"])
    out = capsys.readouterr()
    assert not any(t in out.out + out.err for t in mine)
    assert not any(t in json.dumps(served.app.health.feeds(), default=str) for t in mine)
    folder = Path(served.push.store.path).parent
    found = []
    for file in folder.glob("*.sqlite"):                               # cad.sqlite holds all that exports are made of
        db = sqlite3.connect(file)
        try:
            for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
                rows = db.execute(f'SELECT * FROM "{table}"').fetchall()
                if any(t in str(rows) for t in mine):
                    found.append((file.name, table))
        finally:
            db.close()
    assert found == [("hub.sqlite", "push_cards")]
    served.call("DELETE", gone(), tok)
    served.call("DELETE", "card-start?seq=200", tok)
    assert not any(t in str(served.all_rows()) for t in mine)


def _card_now(served):
    rows = [r for r in served.all_rows() if r["what"] == "card" and r["token"]]
    return (rows[0]["activity"], rows[0]["token"]) if rows else None


A = {**CARD, "token": "aa" * 64, "seq": 10}
B = {**CARD, "activity_id": OTHER, "token": "bb" * 64, "seq": 12}
A_GONE = gone(A["activity_id"], 11)


@pytest.mark.parametrize("order, left", [
    (("A", "A_GONE", "B"), B), (("A", "B", "A_GONE"), B), (("A_GONE", "A", "B"), B),
    (("B", "A", "A_GONE"), B), (("B", "A_GONE", "A"), B), (("A_GONE", "B", "A"), B),
    (("A", "A_GONE"), None), (("A_GONE", "A"), None), (("B", "A"), B)])
def test_whatever_order_they_arrive_in_the_newest_stands(served, order, left):
    tok = _phone(served)
    for step in order:
        if step == "A_GONE":
            assert served.call("DELETE", A_GONE, tok) == (204, None)
        else:
            assert served.call("PUT", "card", tok, {"A": A, "B": B}[step]) == (204, None)
    assert _card_now(served) == (left and (left["activity_id"], left["token"]))


def test_a_removal_of_another_card_leaves_this_one_and_outdates_what_came_before(served):
    tok = _phone(served)
    served.call("PUT", "card", tok, A)
    served.call("DELETE", gone(OTHER, 13), tok)                            # B's removal, its PUT still on the way
    served.call("PUT", "card", tok, B)
    assert _card_now(served) == (A["activity_id"], A["token"])
    served.call("PUT", "card", tok, {**A, "token": "cc" * 64, "seq": 14})  # iOS changed A's
    assert _card_now(served) == (A["activity_id"], "cc" * 64)


@pytest.mark.parametrize("order, left", [(("old", "new"), "new"), (("new", "old"), "new"), (("new", "gone"), "new"),
                                         (("gone", "new"), "new"), (("old", "gone"), None), (("gone", "old"), None)])
def test_the_start_token_too(served, order, left):
    tok = _phone(served)
    bodies = {"old": {**START, "token": "aa" * 64, "seq": 10}, "new": {**START, "token": "bb" * 64, "seq": 12}}
    for step in order:
        if step == "gone":
            assert served.call("DELETE", "card-start?seq=11", tok) == (204, None)
        else:
            assert served.call("PUT", "card-start", tok, bodies[step]) == (204, None)
    assert [r["token"] for r in served.all_rows() if r["token"]] == ([bodies[left]["token"]] if left else [])


def test_a_write_meeting_a_revocation_leaves_nothing(served):
    tok = _phone(served)
    served.call("PUT", "card-start", tok, START)
    did = served.all_rows()[0]["device_id"]
    served.push.unregister(did)
    with pytest.raises(service.PushError):
        served.push.keep_card(did, "start", "sandbox", START["token"], 300)
    served.push.drop_card(did, "start", 301)
    assert served.all_rows() == []


def test_a_removal_without_its_card_or_count_is_a_400(served):
    tok = _phone(served)
    for path in ("card", "card?seq=5", f"card?activity_id={OTHER}", f"card?activity_id={OTHER}&seq=0",
                 f"card?activity_id={OTHER}&seq=x", "card-start", "card-start?seq=-1"):
        s, out = served.call("DELETE", path, tok)
        assert s == 400 and out["error"]["code"] == "bad_request", path


def test_a_card_older_than_ios_keeps_one_is_not_handed_to_the_sender(served):
    tok = _phone(served)
    served.call("PUT", "card", tok, CARD)
    served.call("PUT", "card-start", tok, START)
    did = served.all_rows()[0]["device_id"]
    assert set(served.push.card_tokens(did)) == {"card", "start"}
    served.push.store.run("UPDATE push_cards SET updated = updated - ?", (service.CARD_MAX_S + 1,))
    assert set(served.push.card_tokens(did)) == {"start"}


def test_a_body_that_is_not_the_schemas_is_a_400(served):
    tok = _phone(served)
    for body in ({**CARD, "token": "zz" * 32}, {**CARD, "token": "ab" * 257}, {**CARD, "environment": "test"},
                 {**CARD, "activity_id": "a b"}, {**CARD, "incident": True},
                 {**CARD, "extra": 1}, {k: v for k, v in CARD.items() if k != "incident"},
                 {k: v for k, v in CARD.items() if k != "seq"}):
        s, out = served.call("PUT", "card", tok, body)
        assert s == 400 and out["error"]["code"] == "bad_request", body
        assert str(body["token"]) not in json.dumps(out)
    assert served.call("PUT", "card-start", tok, {**START, "incident": 1})[0] == 400
    assert served.all_rows() == []


def test_with_the_start_flag_off_only_the_start_path_is_not_there(tmp_path, monkeypatch):
    h = Served(tmp_path, monkeypatch, features=("auth", "push", "live_card"))
    try:
        tok = _phone(h)
        assert h.call("PUT", "card-start", tok, START)[0] == 404
        assert h.call("PUT", "card", tok, CARD)[0] == 204
        features = h.api("GET", "/api/v1/meta", tok)[1]["features"]
        assert (features["live_card"], features["live_card_start"]) == (True, False)
    finally:
        h.stop()


@pytest.mark.parametrize("features, ok", [(["auth", "live_card"], False), (["auth", "push", "live_card"], True),
                                          (["auth", "push", "live_card_start"], False), (list(FLAGS), True)])
def test_what_the_flags_need(features, ok):
    data = {"mobile": {"enabled": True, "features": features}}
    if ok:
        assert _mobile_with_env(data, "all", False)["mobile_features"] == tuple(features)
    else:
        with pytest.raises(ConfigError):
            _mobile_with_env(data, "all", False)


@pytest.mark.parametrize("path, body", [("/api/v1/me/card", CARD), ("/api/v1/me/card-start", START)])
def test_the_spec_fits_what_the_hub_takes(path, body):
    op = oas.spec()["paths"][path]["put"]
    media = op["requestBody"]["content"]["application/json"]
    assert not errors(media["schema"], media["example"]) and not errors(media["schema"], body)
    assert errors(media["schema"], {**body, "extra": 1})


V1 = Path(__file__).resolve().parent.parent / "api" / "openapi" / "v1"
CARD_STATES = json.loads((V1 / "examples" / "LockScreenCard.json").read_text(encoding="utf-8"))


def test_the_cards_examples_are_the_states_schema_and_fit_apples_limit():
    schema = load("schemas/CardState.yaml")
    assert set(CARD_STATES["states"]) == {"one_call", "two_calls", "mayday", "closed", "test", "test_no_call"}
    for name, state in CARD_STATES["states"].items():
        assert not errors(schema, state), name
        assert len(json.dumps({**state, **CARD_STATES["attributes"]}, ensure_ascii=False).encode()) < 1024, name
    call = schema["properties"]["calls"]["items"]["properties"]
    longest = {"id": "9" * 20, "type": "x" * 60, "address": "x" * 80, "isEmergency": False, "opened": 1798000000.123,
               "answer": "To station", "coming": 999, "isGoing": False, "rigs": "x" * 60}
    assert set(longest) == set(call)
    full = {"calls": [longest] * 2, "more": 99, "asOf": 1798000000.123, "alarm": {"words": "x" * 40, "isDrill": False}}
    assert not errors(schema, full) and len(json.dumps(full).encode()) < 1200          # (Apple's limit is 4 KB)

