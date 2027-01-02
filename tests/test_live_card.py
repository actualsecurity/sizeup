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
from tests.test_api_v1_responders_spec import errors
from tests.test_push import no_street_lists  # noqa: F401

FLAGS = ("auth", "push", "live_card", "live_card_start")
CARD = {"token": "0a1b2c3d" * 16, "environment": "sandbox", "activity_id": "00000000-0000-4000-8000-000000000001",
        "incident": 412}
START = {"token": "4e5f6a7b" * 16, "environment": "sandbox"}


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
    newer = {**CARD, "token": "ff" * 80, "incident": 413}
    assert served.call("PUT", "card", tok, newer) == (204, None)
    rows = {r["what"]: r for r in served.all_rows()}
    assert (rows["card"]["token"], rows["card"]["incident"], rows["start"]["token"]) == ("ff" * 80, 413, START["token"])
    assert served.call("DELETE", "card", tok) == (204, None)
    assert served.call("DELETE", "card", tok) == (204, None)
    assert [r["what"] for r in served.all_rows()] == ["start"]
    assert served.call("DELETE", "card-start", tok) == (204, None) and served.all_rows() == []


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
    served.call("DELETE", "card", tok)
    served.call("DELETE", "card-start", tok)
    assert served.all_rows() == []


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
                 {**CARD, "extra": 1}, {k: v for k, v in CARD.items() if k != "incident"}):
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
