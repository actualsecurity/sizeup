"""The spec for how fast alerts reach the phone (#1431), ahead of its handler: the path is added to a copy of
openapi.yaml here, and moves into openapi.yaml with the handler. A body can carry times and nothing that names anyone."""
from __future__ import annotations

from openapi_spec_validator import validate

from tests import openapi_spec as oas
from tests.test_api_v1_responders_spec import errors, load

PATH = "/api/v1/me/alert-times"


def test_the_spec_is_valid_and_its_example_fits():
    doc = oas.spec()
    doc["paths"][PATH] = load("paths/me-alert-times.yaml")
    validate(doc)
    op = doc["paths"][PATH]["put"]
    assert "security" not in op                                      # a device's token
    media = op["requestBody"]["content"]["application/json"]
    assert not errors(media["schema"], media["example"])
    assert "content" not in op["responses"]["204"]
    assert {"400", "401", "403", "404", "429", "503"} <= set(op["responses"])


def test_a_phone_can_send_only_a_short_list_of_times():
    schema = load("schemas/AlertTimesWrite.yaml")
    good = load("examples/AlertTimesWrite.yaml")
    item = good["items"][0]
    assert set(item) == {"push_id", "rev", "sent_at", "received_at", "delivered_at"}
    assert not errors(schema, {**good, "items": [item] * 20})
    for items in ([], [item] * 21, [{**item, "incident": "412"}], [{k: v for k, v in item.items() if k != "sent_at"}],
                  [{**item, "sent_at": None}]):
        assert errors(schema, {**good, "items": items}), items
    assert errors(schema, {**good, "device": "x"}) and errors(schema, {"items": [item]})
