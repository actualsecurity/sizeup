"""Who is coming and who is on duty on the web console (GET /api/cad/responders, static/responders.js): a real hub with
Cloudflare Access (made-up keys), the phone app's answers written through sizeup/responders.py. The page half runs in
headless Chromium and Firefox (skipped where Playwright isn't installed). Each person's rank and
qualifications too (#1342). Everything here is invented."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from sizeup.api.v1.switches import Switches
from sizeup.api.v1.wire import make_responders
from tests.test_access import hub, jwks, jwt, keys  # noqa: F401 - fixtures
from tests.test_cad import uid
from tests.test_cloud import hub_cfg
from tests.test_reminders_ui import shot
from tests.test_roles import CASEY, DEE, JORDAN, VAL, people
from tests.test_settings import post

SITE = {"id": "st1", "name": "Sample Station", "ll": [-73.66, 41.0]}
MAP = "/api/cad/responders"


class Console:
    """The hub, signed-in people, and answers as their phones would write them."""

    def __init__(self, keys, hub, tmp_path, feature=True):  # noqa: F811
        self.keys, self.hub, self.cad, self.seq = keys, hub, hub.app.cad, 0
        self.ids = {k: str(v) for k, v in people(self.cad).items()}
        self.r = None
        if feature:
            on = {"responders": True, "rig_choice": True}
            make_responders(hub_cfg(tmp_path), hub.app, Switches(lambda: True, lambda: on), log=lambda m: None)
            self.r = self.cad.responders.responders
            self.r.places = lambda: [SITE]
            self.r.rigs.asked = lambda person: (True, None)    # an officer: asked which house and rig

    def headers(self, email):
        return {"Cf-Access-Jwt-Assertion": jwt(self.keys[0], email=email)}

    def get(self, email=VAL, path=MAP, etag=None):
        h = self.headers(email) if email else {}
        if etag:
            h["If-None-Match"] = etag
        try:
            with urllib.request.urlopen(urllib.request.Request(self.hub.url + path, headers=h), timeout=10) as res:
                return res.status, res.read(), dict(res.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    def read(self, email=VAL, path=MAP):
        code, raw, _ = self.get(email, path)
        assert code == 200, (code, raw)
        return json.loads(raw)

    def call(self, address="412 Sample Road", **kw):
        return self.cad.create({"type": "STRU", "address": address, "operator": "JD", **kw})["id"]

    def answer(self, iid, who="Val", status="responding", to="station", **kw):
        self.seq += 1
        body = {"status": status, "seq": self.seq, "age_s": 0, **kw}
        if status != "not_coming":
            body["to"] = to
        return self.r.set_response(self.ids[who], f"phone-{who}", iid, body)

    def duty(self, who="Val", on=True, **kw):
        self.seq += 1
        return self.r.set_duty(self.ids[who], f"phone-{who}", {"on": on, "seq": self.seq, "age_s": 0, **kw})


@pytest.fixture
def site(keys, hub, tmp_path):  # noqa: F811
    return Console(keys, hub, tmp_path)


# -- the route ----------------------------------------------------------------------------------------------------

def test_answers_and_duty_with_names_only(site):
    a, b = site.call(), site.call("9 Example Lane")
    rig = str(uid(site.cad, "E60"))
    site.answer(a, place="st1", rig=rig, eta_s=240)
    site.answer(a, "Jordan", to="scene")
    site.answer(a, "Casey", status="not_coming")
    site.duty(place="st1")
    out = site.read()
    assert set(out) == {"duty", "calls"} and set(out["calls"]) == {str(a)} and str(b) not in out["calls"]
    call = out["calls"][str(a)]
    assert call["counts"] == {"to_station": 1, "to_scene": 1, "arrived": 0, "not_coming": 1}
    val = next(x for x in call["items"] if x["name"] == "Val")
    assert set(val) == {"name", "callsign", "status", "to", "eta_at", "at", "station", "rig"}
    assert (val["station"], val["rig"], val["status"], val["to"]) == ("Sample Station", "E60", "responding", "station")
    assert val["eta_at"] - val["at"] == pytest.approx(240)
    (d,) = out["duty"]
    assert set(d) == {"name", "callsign", "place", "since", "until"} and (d["name"], d["place"]) == ("Val", "Sample Station")
    text = site.get()[1].decode()
    for secret in ("@", "phone-", "person", "device", "seq", "inside", "sharing", "lat", "lon"):
        assert secret not in text, secret


LONG = "Bartholomew Featherstonehaugh-Vanterpool"
ECC, RCC = ({"id": i, "short": s, "name": f"{n} Company Chauffeur"} for i, s, n in
            (("ecc", "ECC", "Engine"), ("rcc", "RCC", "Rescue")))
LT = {"id": "lieutenant", "short": "LT", "name": "Lieutenant"}


def titled(site):
    """Profiles on: Val a lieutenant with two qualifications and a company, Jordan with none."""
    site.cad.profiles = True
    post(site.cad, "profiles", action="add", list="companies", name="Example Engine Co.")
    (company,) = site.cad.settings.profile_lists()["companies"]
    post(site.cad, "profiles", action="assign", id=int(site.ids["Val"]), company=company["id"], rank="lieutenant",
         quals=["rcc", "ecc"])
    return company["id"]


def test_titles_as_the_apps_person_has_them_only_with_profiles_on(site):
    a = site.call()
    company = titled(site)
    site.cad.profiles = False
    for who in ("Val", "Jordan"):
        site.answer(a, who)
        site.duty(who)
    plain = site.read()
    assert all(set(d) == {"name", "callsign", "place", "since", "until"} for d in plain["duty"])
    assert not any({"company", "rank", "quals"} & set(x) for x in plain["calls"][str(a)]["items"])
    site.cad.profiles = True
    site.duty("Val")                                             # (the kept answer is made again)
    out = site.read()
    for rows in (out["duty"], out["calls"][str(a)]["items"]):
        val, jordan = (next(x for x in rows if x["name"] == n) for n in ("Val", "Jordan"))
        assert val["company"] == {"id": company, "name": "Example Engine Co."}
        assert val["rank"] == LT and val["quals"] == [ECC, RCC]  # the list's order, not the order given
        assert not {"company", "rank", "quals"} & set(jordan)
    assert val == {**val, **{k: v for k, v in site.r.people.active()[site.ids["Val"]].items()
                             if k in ("company", "rank", "quals")}}


def test_a_change_in_settings_and_a_removed_entry(site, monkeypatch):
    titled(site)
    site.duty()
    now = [site.r.clock()]
    monkeypatch.setattr(site.r, "clock", lambda: now[0])
    etag = site.get()[2]["ETag"]
    post(site.cad, "profiles", action="edit", list="quals", id="rcc", short="RES")
    post(site.cad, "profiles", action="remove", list="quals", id="ecc")
    post(site.cad, "profiles", action="remove", list="ranks", id="lieutenant")
    now[0] += 6                                                  # at the latest, the kept answer's age
    code, raw, _ = site.get(etag=etag)
    assert code == 200
    (d,) = json.loads(raw)["duty"]
    assert "rank" not in d and [q["short"] for q in d["quals"]] == ["RES"]


def test_who_may_read_it(site):
    for email in (CASEY, JORDAN, VAL, "newcomer@example.org"):
        assert site.get(email)[0] == 200, email
    assert site.get(DEE)[0] == 403                              # a deactivated account
    assert site.get(None)[0] == 401


def test_reading_writes_nothing_to_the_cad_or_the_answers(site):
    a = site.call()
    site.answer(a)
    site.read("newcomer@example.org")                           # (the sign-in itself may add them: before the look)
    before = (site.cad.store.rev, site.cad.settings.operators(), site.r.version())
    for _ in range(3):
        site.read("newcomer@example.org", f"{MAP}?call={a}")
    assert (site.cad.store.rev, site.cad.settings.operators(), site.r.version()) == before


def test_an_etag_until_an_answer_which_moves_no_cad_rev(site):
    a = site.call()
    code, raw, h = site.get()
    assert code == 200 and json.loads(raw)["calls"] == {} and h["Cache-Control"] == "private, no-cache"
    assert site.get(etag=h["ETag"])[0] == 304
    with site.cad.store.lock:                                  # (nobody else writes meanwhile: the incident sources settle)
        rev = site.cad.store.rev
        site.answer(a)
        assert site.cad.store.rev == rev
    code, raw, h2 = site.get(etag=h["ETag"])
    assert code == 200 and h2["ETag"] != h["ETag"] and str(a) in json.loads(raw)["calls"]
    site.duty()
    assert [d["name"] for d in site.read()["duty"]] == ["Val"]
    site.duty(on=False)
    assert site.read()["duty"] == []


def test_a_closed_call_is_asked_for_by_id(site):
    a = site.call()
    site.answer(a)
    with site.cad.store.tx() as db:
        db.execute("UPDATE incidents SET status = 'closed', closed_at = strftime('%s', 'now') + 1 WHERE id = ?", (a,))
    assert site.read()["calls"] == {}
    assert site.read(path=f"{MAP}?call={a}")["calls"][str(a)]["counts"]["to_station"] == 1
    for bad in ("999999", "x", "-1", "1" * 30):                 # no such call, or no number: not an error
        assert site.read(path=f"{MAP}?call={bad}")["calls"] == {}


def test_whoami_says_so(site):
    assert site.read(VAL, "/api/cad/whoami")["responders"] is True


def test_nothing_without_the_feature(keys, hub, tmp_path):  # noqa: F811
    site = Console(keys, hub, tmp_path, feature=False)
    assert site.get()[0] == 404
    assert "responders" not in site.read(VAL, "/api/cad/whoami")


# -- the page -----------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module", params=["chromium", "firefox"])
def browser(request):
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright (pip install playwright)")
    with sync_api.sync_playwright() as pw:
        try:
            b = getattr(pw, request.param).launch(**({"args": ["--disable-audio-output"]} if request.param == "chromium" else {}))
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no {request.param} for Playwright: {str(e).splitlines()[0]}")
        yield b
        b.close()


def open_page(browser, site, email=JORDAN, width=1600, height=1000, path="/cad", answers=None):
    """answers: serves GET /api/cad/responders in the hub's place, from the first request."""
    ctx = browser.new_context(viewport={"width": width, "height": height}, color_scheme="dark",
                              extra_http_headers=site.headers(email))
    pg = ctx.new_page()
    pg.set_default_timeout(20000)
    pg.route(lambda url: not url.startswith(site.hub.url), lambda route: route.abort())      # nothing off this machine
    pg.errors, pg.asked = [], []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("request", lambda r: pg.asked.append(r.url) if MAP in r.url else None)
    if answers:
        pg.route(lambda url: MAP in url, answers)
    pg.goto(site.hub.url + path)
    pg.wait_for_function("typeof cad !== 'undefined' && cad.state && cad.who")
    return pg


def test_an_answer_and_a_duty_made_after_the_page_loaded_appear(browser, site):
    a = site.call()
    pg = open_page(browser, site)
    pg.click(f"#q-pending li[data-key='{a}']")
    pg.wait_for_selector("#coming:visible .empty")                   # nobody yet
    pg.wait_for_selector("#duty:visible .empty")
    assert pg.locator(".resp-line").count() == 0
    site.cad.sources._full_rigs()                                    # its one write for a new call, now and not within 5 s (#1496)
    rev = site.cad.store.rev
    site.answer(a, place="st1", rig=str(uid(site.cad, "E60")), eta_s=300)
    site.duty(place="st1")
    assert site.cad.store.rev == rev                                 # no push will bring these
    pg.wait_for_selector("#coming-list .resp-row")
    row = pg.inner_text("#coming-list .resp-row")
    for want in ("Val", "To station", "Sample Station", "E60", "ETA"):
        assert want in row, (want, row)
    assert pg.inner_text("#coming-n") == "· 1"
    assert pg.inner_text(f"#q-pending li[data-key='{a}'] .resp-line") == "To station 1"
    pg.wait_for_selector("#duty-list .duty-row")
    assert "Val" in pg.inner_text("#duty-list") and "Sample Station" in pg.inner_text("#duty-list")
    assert pg.inner_text("#duty-n") == "· 1"
    site.answer(a, status="not_coming")
    pg.wait_for_function("document.querySelector('#coming-n').textContent === '· 0'")
    assert not pg.is_visible("#d-resp")                              # in one place
    pg.click("#duty-toggle")                                         # folded, and remembered
    assert not pg.is_visible("#duty-list")
    pg.reload()
    pg.wait_for_selector("#duty:visible")
    assert not pg.is_visible("#duty-list")
    assert pg.errors == []
    pg.context.close()


@pytest.mark.parametrize("width", [1600, 1101, 390])
def test_titles_after_the_name_which_stays_whole(browser, site, width):
    a = site.call()
    titled(site)
    post(site.cad, "users", action="edit", id=int(site.ids["Val"]), name=LONG)
    for who in ("Val", "Jordan"):
        site.answer(a, who)
        site.duty(who, place="st1")
    pg = open_page(browser, site, width=width, height=900)
    pg.click(f"#q-pending li[data-key='{a}']")
    box = "#coming-list" if width > 1100 else "#d-resp-list"
    pg.wait_for_selector(f"{box} .who-titles")
    pg.wait_for_selector("#duty-list .who-titles")
    full = "Lieutenant · Engine Company Chauffeur · Rescue Company Chauffeur\nExample Engine Co."
    for where in (box, "#duty-list"):
        assert pg.inner_text(f"{where} .who-titles") == "LT ECC RCC"       # Jordan has none
        assert pg.get_attribute(f"{where} .who-titles", "title") == full
    who = pg.locator("#duty-list .titled .duty-who")
    assert who.inner_text() == LONG and full in who.get_attribute("title")
    assert who.evaluate("(n) => n.scrollWidth <= n.clientWidth")
    assert pg.evaluate("[...document.querySelectorAll('#duty-list, #duty-list li')].every((n) => n.scrollWidth <= n.clientWidth)")
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    post(site.cad, "profiles", action="edit", list="ranks", id="lieutenant", short="LIEUT")   # no reload
    pg.wait_for_function("[...document.querySelectorAll('.who-title')].some((n) => n.textContent === 'LIEUT')")
    assert pg.errors == []
    pg.context.close()


def test_names_are_text_and_a_viewer_folds_on_duty(browser, site):
    a = site.call()
    post(site.cad, "users", action="edit", id=int(site.ids["Val"]), name="<img src=x onerror=alert(1)>")
    site.answer(a)
    site.duty()
    pg = open_page(browser, site, VAL, width=390, height=844)
    pg.wait_for_selector(".resp-line")
    pg.click(f"#q-pending li[data-key='{a}']")
    pg.wait_for_selector("#d-resp-list .resp-row")
    assert pg.inner_text("#d-resp-list .resp-row b") == "<img src=x onerror=alert(1)>"
    assert pg.locator("#d-resp img, #coming img, #duty img").count() == 0
    assert not pg.is_visible("#coming")                              # the columns stack: on the incident instead
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    pg.click("#duty-toggle")
    assert not pg.is_visible("#duty-list")
    assert pg.errors == []
    pg.context.close()


def test_who_is_coming_is_above_on_duty_for_any_kind_of_call(browser, site):
    a = site.call(type="SERVICE", emergency=False)                   # a non-emergency
    b, c = site.call("9 Example Lane"), site.call("77 Sample Road")
    site.answer(a, place="st1", rig=str(uid(site.cad, "E60")))
    site.answer(b, "Jordan", to="scene")
    pg = open_page(browser, site)
    pg.wait_for_selector("#coming:visible .resp-row")                # the Overview: each call that has answers
    text = pg.inner_text("#coming-list")
    for want in ("412 Sample Road", "Val", "To station", "E60", "9 Example Lane", "Jordan", "To scene"):
        assert want in text, (want, text)
    assert "77 Sample Road" not in text and pg.locator("#coming .empty").count() == 0
    top = pg.locator("#coming").bounding_box()
    assert top["y"] + top["height"] <= pg.locator("#duty").bounding_box()["y"] and top["y"] + top["height"] < 1000
    pg.evaluate("(id) => selectIncident(id)", a)
    pg.wait_for_function("document.querySelector('#coming-n').textContent === '· 1'")
    assert "Val" in pg.inner_text("#coming-list") and "Jordan" not in pg.inner_text("#coming-list")
    pg.evaluate("(id) => selectIncident(id)", c)                     # its own: nobody yet
    pg.wait_for_selector("#coming-list .empty")
    assert pg.errors == []
    pg.context.close()


def test_people_in_the_area_are_listed_under_on_duty_by_name(browser, site):
    """The hub's `area` list (people in the area who are not on duty), put into its answer here."""
    site.duty(place="st1")
    near = [{"name": LONG, "callsign": "", "rank": LT, "quals": [ECC, RCC]}, {"name": "<b>Casey</b>", "callsign": "2399"}]
    pg = open_page(browser, site, width=1101, height=900)
    pg.wait_for_selector("#duty-list .duty-row")
    assert not pg.is_visible("#area")                                # no list from the hub: nothing said
    now = {"area": near}

    def answer(route):
        route.fulfill(json={**site.read(JORDAN), **now})
    pg.route(lambda url: MAP in url, answer)
    pg.wait_for_selector("#area:visible .duty-row")
    assert pg.locator("#area-list .duty-row").count() == 2 and pg.inner_text("#area h3") == "In the area · 2"
    assert pg.inner_text("#area-list .titled .duty-who") == LONG and "LT ECC RCC" in pg.inner_text("#area-list")
    assert "<b>Casey</b>" in pg.inner_text("#area-list") and pg.locator("#area-list b b").count() == 0
    assert pg.inner_text("#duty-n") == "· 1" and pg.locator("#duty-list .duty-row").count() == 1
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    pg.click("#duty-toggle")                                         # folded with On duty, which then says how many
    assert not pg.is_visible("#area") and pg.inner_text("#duty-n") == "· 1 · 2 in the area"
    pg.click("#duty-toggle")
    now["area"] = []
    pg.wait_for_function("document.querySelector('#area').hidden")
    assert pg.errors == []
    pg.context.close()


def test_a_closed_call_shows_its_answers(browser, site):
    a = site.call()
    site.answer(a)
    site.cad.close(a, {"disposition": next(iter(x["code"] for x in site.cad.store.lists.dispositions)), "operator": "JD"})
    pg = open_page(browser, site)
    assert not pg.is_visible("#coming")                              # the Overview: open calls only
    pg.evaluate("(id) => selectIncident(id)", a)
    pg.wait_for_selector("#coming-list .resp-row")
    assert pg.errors == []
    pg.context.close()


def test_hidden_it_stops_asking_and_errors_back_off(browser, site):
    pg = open_page(browser, site)
    pg.wait_for_selector("#duty:visible")
    pg.evaluate("Object.defineProperty(document, 'hidden', {configurable: true, get: () => true})")
    pg.wait_for_timeout(4500)                    # the timer set before has run out
    n = len(pg.asked)
    pg.wait_for_timeout(9000)
    assert len(pg.asked) == n
    pg.route("**" + MAP + "*", lambda route: route.fulfill(status=500, body="no"))
    pg.evaluate("delete document.hidden; document.dispatchEvent(new Event('visibilitychange'))")
    pg.wait_for_timeout(14000)                   # asked at 0 and 8 s; the next at 24 s (every 4 s would be 4)
    assert len(pg.asked) - n == 2, pg.asked[n:]
    assert pg.errors == []
    pg.context.close()


def test_no_feature_no_panel_and_nothing_asked(browser, keys, hub, tmp_path):  # noqa: F811
    site = Console(keys, hub, tmp_path, feature=False)
    a = site.call()
    pg = open_page(browser, site)
    pg.click(f"#q-pending li[data-key='{a}']")
    pg.wait_for_selector("#d-card:visible")
    pg.wait_for_timeout(1500)
    assert not any(map(pg.is_visible, ("#d-resp", "#coming", "#duty"))) and pg.asked == []
    assert pg.errors == []
    pg.context.close()


@pytest.mark.parametrize("width", [1600, 390])
def test_crew_and_a_rig_with_no_driver(browser, site, width):
    """`crew` (#1678) put into the hub's answer here."""
    a = site.call()
    rig = str(uid(site.cad, "E60"))
    site.answer(a, place="st1", rig=rig)
    site.answer(a, "Jordan", place="st1", rig=rig)
    crew = {"Val", "Jordan"}

    def answer(route):
        out = site.read(JORDAN)
        for x in out["calls"][str(a)]["items"]:
            x.pop("crew", None)
            if x["name"] in crew:
                x["crew"] = True
        route.fulfill(json=out)
    pg = open_page(browser, site, width=width, height=900, answers=answer)
    pg.click(f"#q-pending li[data-key='{a}']")
    box = "#coming-list" if width > 1100 else "#d-resp-list"
    pg.wait_for_selector(f"{box} .resp-crew")
    assert pg.locator(f"{box} .resp-crew").all_inner_texts() == ["crew", "crew"]
    assert pg.locator(f"{box} .resp-nodriver").all_inner_texts() == ["no driver yet"] * 2
    shot(pg, f"crew-no-driver-{width}", box)
    crew.discard("Val")
    site.answer(a, place="st1", rig=rig, eta_s=60)                 # (something new: asked again)
    pg.wait_for_function(f"document.querySelectorAll('{box} .resp-crew').length === 1")
    assert pg.locator(f"{box} .resp-nodriver").count() == 0
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert pg.errors == []
    pg.context.close()


def test_a_closed_call_says_neither_crew_nor_no_driver(browser, site):
    """The hub works `crew` out from today's drivers lists: it says nothing true of an old call."""
    a = site.call()
    site.answer(a, place="st1", rig=str(uid(site.cad, "E60")))

    def answer(route):
        out = site.read(JORDAN, route.request.url[len(site.hub.url):])
        for c in out["calls"].values():
            for x in c["items"]:
                x["crew"] = True
        route.fulfill(json=out)
    pg = open_page(browser, site, answers=answer)
    pg.click(f"#q-pending li[data-key='{a}']")
    pg.wait_for_selector("#coming-list .resp-crew")
    assert pg.locator("#coming-list .resp-nodriver").count() == 1
    site.cad.close(a, {"disposition": next(iter(x["code"] for x in site.cad.store.lists.dispositions)), "operator": "JD"})
    pg.wait_for_function("(id) => !(cad.state.incidents.some((i) => i.id === id && isOpen(i)))", arg=a)
    pg.evaluate("(id) => selectIncident(id)", a)
    pg.wait_for_function("document.querySelector('#coming-list .resp-row') && !document.querySelector('#coming-list .resp-crew')")
    assert pg.locator("#coming-list .resp-nodriver").count() == 0
    assert "E60" in pg.inner_text("#coming-list .resp-row")
    assert pg.errors == []
    pg.context.close()
