"""GET /api/cad/devices as Settings > Users reads it (#1305): who gets which rows, and what each row says.

Every person and phone here is invented."""
import json

import pytest

from sizeup.api.v1 import devadmin
from sizeup.cad.api import CadApi
from sizeup.push import service as push
from sizeup.cloud.access import Identity
from tests.test_cad import make_cad

PEOPLE = {"casey@example.org": "platform_admin", "lee@example.org": "app_admin", "riva@example.org": "viewer"}


def did(email):
    return "dv-" + email.split("@")[0]


class Devices:
    """The sign-in's side of the list: one phone a person."""

    def list_devices(self, email=""):
        return [{"id": did(e), "email": e, "name": "Sample phone", "platform": "ios", "app_version": "1.0",
                 "created": 1.0, "last_seen": 2.0, "revoked_at": None, "revoked_why": "", "active": True,
                 "operator_id": 9, "secret": "never"} for e in PEOPLE if not email or e == email]

    def session_end(self, _did):
        return 9e12

    def clock(self):
        return 3.0


class Push:
    def __init__(self, got):
        self.got, self.asked = got, 0

    def setups(self):
        self.asked += 1
        if isinstance(self.got, Exception):
            raise self.got
        return self.got


@pytest.fixture
def hub(monkeypatch):
    cad = make_cad()
    for email, role in PEOPLE.items():
        cad.settings_post("users", {"action": "add", "name": email.split("@")[0], "email": email, "role": role})
    cad.devices = Devices()
    with cad.store.tx() as db:
        db.execute("UPDATE operators SET rig_unit = 'E61', rig_phone = ? WHERE email = 'riva@example.org'",
                   (did("riva@example.org"),))
    monkeypatch.setattr(push, "_SERVICE", None, raising=False)
    return cad


def rows(cad, email):
    r = CadApi(cad).get("/api/cad/devices", "", Identity(email=email))
    assert r[0] == 200
    return json.loads(r[1])


@pytest.mark.parametrize("who,sees", [("casey@example.org", list(PEOPLE)), ("lee@example.org", list(PEOPLE)),
                                      ("riva@example.org", ["riva@example.org"])])
def test_each_viewer_gets_the_rows_they_got_before_with_two_facts_added(hub, monkeypatch, who, sees):
    phones = Push({did("casey@example.org"): "ok", did("riva@example.org"): "denied"})
    monkeypatch.setattr(push, "installed", lambda: phones)
    out = rows(hub, who)
    assert [d["email"] for d in out["devices"]] == sees and out["all"] == (len(sees) > 1) and out["max"] == 3
    for d in out["devices"]:
        assert set(d) == set(devadmin.PUBLIC) | {"rig", "alerts"}       # nothing of the push address or a token
        assert d["rig"] == (d["email"] == "riva@example.org")
        assert d["alerts"] == {"casey@example.org": "ok", "riva@example.org": "denied"}.get(d["email"], "none")
    assert phones.asked == 1


@pytest.mark.parametrize("got", [None, OSError("unreadable")])
def test_no_alerts_word_where_the_hub_cant_say(hub, monkeypatch, got):
    for service in (None, Push(got)):
        monkeypatch.setattr(push, "installed", lambda: service)
        out = rows(hub, "lee@example.org")
        assert len(out["devices"]) == 3 and not any("alerts" in d for d in out["devices"])
