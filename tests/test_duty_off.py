"""A dispatcher or an admin takes somebody off duty from the console (POST /api/cad/duty/off): what that person's own
"Off duty" does. A real hub with Cloudflare Access (made-up keys). Everything here is invented."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from sizeup import responders as R
from tests.test_access import hub, jwks, keys  # noqa: F401 - fixtures
from tests.test_console_responders import Console
from tests.test_roles import AMY, CASEY, DEE, JORDAN, VAL

PATH = "/api/cad/responders"


class Site(Console):
    def off(self, who, email=JORDAN, **more):
        h = {"Content-Type": "application/json", **(self.headers(email) if email else {}), **more}
        body = {"person": self.ids.get(who, who)}
        req = urllib.request.Request(f"{self.hub.url}/api/cad/duty/off", data=json.dumps(body).encode(), headers=h,
                                     method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as e:
            raw = e.read()
            return e.code, json.loads(raw) if raw.startswith(b"{") else raw

    def on_duty(self, email=JORDAN):
        return [x["name"] for x in self.read(email, PATH)["duty"]]

    def mine(self, who="Val"):
        return self.r.duty(self.ids[who], f"phone-{who}")["mine"]


@pytest.fixture
def site(keys, hub, tmp_path):  # noqa: F811
    return Site(keys, hub, tmp_path)


def test_only_dispatchers_and_admins_see_the_button_and_may_use_it(site):
    site.duty()
    for email, may in ((VAL, False), (JORDAN, True), (AMY, True), (CASEY, True)):
        (row,) = site.read(email, PATH)["duty"]
        assert (row.get("can_end"), row.get("person")) == ((True, site.ids["Val"]) if may else (None, None)), email
        assert ("person" in site.get(email, PATH)[1].decode()) is may, email        # nor from the copy kept for both
    for email in (VAL, DEE, "nobody@example.org"):
        assert site.off("Val", email)[0] == 403, email
    assert site.mine()["on"]
    for email in (JORDAN, AMY, CASEY):
        site.duty()
        code, out = site.off("Val", email)
        assert code == 200 and out["duty"] == [] and set(out) == set(site.read(email, PATH)), email
        assert not site.mine()["on"]


def test_a_page_on_another_site_cannot(site):
    site.duty()
    assert site.off("Val", Origin="https://elsewhere.example")[0] == 403
    assert site.mine()["on"]


def test_the_history_says_who_and_the_phones_count_is_not_touched(site):
    site.duty()
    seq = site.r._last_seq(site.ids["Val"], "phone-Val")
    assert site.off("Val")[0] == 200
    assert site.r._last_seq(site.ids["Val"], "phone-Val") == seq
    device, body = site.r._rows("SELECT device, body FROM responder_changes WHERE thing = 'duty' ORDER BY id DESC "
                                "LIMIT 1")[0]
    assert device == "console" and json.loads(body)["by"] == JORDAN
    # a tap the phone made before, still waiting to be sent: it does not undo it; the next one counts
    out = site.r.set_duty(site.ids["Val"], "phone-Val", {"on": True, "seq": seq + 1, "age_s": 600})
    assert out["result"] == "superseded" and not site.mine()["on"]
    out = site.r.set_duty(site.ids["Val"], "phone-Val", {"on": True, "seq": seq + 2, "age_s": 0})
    assert out["result"] == "applied" and site.mine()["on"]


def test_twice_or_nobody_on_duty_is_fine_and_writes_nothing(site):
    site.duty()
    assert site.off("Val")[0] == 200
    rows = site.r._rows("SELECT COUNT(*) FROM responder_changes")[0][0]
    assert site.off("Val")[0] == 200 and site.off("Jordan")[1]["duty"] == []
    assert site.r._rows("SELECT COUNT(*) FROM responder_changes")[0][0] == rows


@pytest.mark.parametrize("who", ["Dee", "999999", ""])
def test_an_unknown_or_deactivated_person_is_a_plain_error(site, who):
    code, out = site.off(who)
    assert code in (400, 403, 404) and out["error"]


def test_no_leader_no_write(site, monkeypatch):
    site.duty()
    monkeypatch.setattr(site.r.mdb, "may_write", lambda: False)
    assert site.off("Val")[0] == 503


def test_the_answer_lists_who_is_left_in_the_viewers_shape(site):
    site.duty()
    site.duty("Jordan")
    out = site.off("Val")[1]
    (row,) = out["duty"]
    assert row["name"] == "Jordan" and row["can_end"] is True and row["person"] == site.ids["Jordan"]
    assert site.read(VAL, PATH)["duty"][0].keys() == {"name", "callsign", "place", "since", "until"}
