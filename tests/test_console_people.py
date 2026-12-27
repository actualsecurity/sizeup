"""People on the way to the firehouse on the console's maps (#1405): GET /api/cad/rigs/people, the list the app's
GET /api/v1/rigs gives (follow.Follow.people: its rules are tested in test_follow.py), and static/onway.js with
cadmap.js's mark, in a real browser (skipped where Playwright isn't installed). Invented people and places."""
import json
from types import SimpleNamespace

import pytest

from sizeup.cad.api import CadApi
from tests.test_access import hub as hub_run, jwks, jwt, keys  # noqa: F401 - fixtures
from tests.test_roles import VAL
from tests.test_follow import AVA, CY, P1, Hub, started

PATH = "/api/cad/rigs/people"


@pytest.fixture
def hub(tmp_path):
    return Hub(tmp_path)


def ask(hub, email=CY):
    who = None if email is None else SimpleNamespace(email=email)
    code, body, _, *more = CadApi(hub.cad).get(PATH, "", who)
    return code, json.loads(body), more[0] if more else {}


def people(hub, email=CY):
    code, out, _ = ask(hub, email)
    assert code == 200, out
    return out["people"]


def test_the_console_gives_the_apps_list_from_the_same_function(hub):
    started(hub)
    hub.at(800)
    (p,) = people(hub)
    assert p == hub.f.people()[0]
    assert (p["state"], p["rig"]["name"], p["person"]["name"], p["stale"]) == ("on_way", "E60", "Ava Sample", False)
    assert p["lat"] is not None and p["at"] == hub.clock.t
    assert ask(hub)[2]["Cache-Control"] == "no-store"                    # never kept by the browser


@pytest.mark.parametrize("email", [None, CY])
def test_who_may_not_see_it_in_the_app_may_not_see_it_here(hub, email):
    started(hub)
    hub.at(800)
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET active = 0 WHERE email = ?", (CY,))
    code, out, _ = ask(hub, email)
    assert code == 403 and "Ava" not in json.dumps(out) and "lat" not in out


def test_nothing_without_a_yes_and_a_no_hides_at_once(hub):
    from tests.test_follow import call
    inc = call(hub.cad, "E60")
    hub.clock.t += 5
    hub.pick(inc)
    hub.at(800)
    assert people(hub) == []
    hub.yes()
    hub.at(800)
    assert len(people(hub)) == 1
    hub.yes(on=False)
    assert people(hub) == []


def test_the_rig_location_switch_hides_them_at_once(hub):
    started(hub)
    hub.at(800)
    assert len(people(hub)) == 1
    hub.cad.rigs.enabled = lambda: False
    assert people(hub) == []


def test_at_the_firehouse_there_is_no_place(hub):
    started(hub)
    hub.house()
    (p,) = people(hub)
    assert (p["state"], p["lat"], p["lon"], p["at"]) == ("at_firehouse", None, None, None)


def test_old_then_gone(hub):
    started(hub)
    hub.at(800)
    hub.clock.t += 90
    assert people(hub)[0]["stale"] is True
    hub.clock.t += 300
    assert people(hub) == []


def test_no_place_or_name_is_in_the_state_push(hub):
    started(hub)
    hub.at(800)
    (p,) = people(hub)
    st = hub.cad.state()
    text = json.dumps(st, default=str)
    assert str(p["lat"]) not in text and not [m for m in st["map"]["markers"] if m.get("lat") == p["lat"]]
    assert st["map"]["markers"] == [m for m in st["map"]["markers"] if m["unit"] != "Ava Sample"]


def test_a_hub_without_the_feature_has_no_route_and_says_so(hub):
    who = SimpleNamespace(email=AVA)
    assert json.loads(CadApi(hub.cad).get("/api/cad/whoami", "", who)[1])["rig_people"] is True
    hub.cad.follow = None
    assert "rig_people" not in json.loads(CadApi(hub.cad).get("/api/cad/whoami", "", who)[1])
    assert CadApi(hub.cad).get(PATH, "", who)[0] == 404


def test_nobody_sharing_costs_no_read(hub, monkeypatch):
    """A map asks every few seconds: with no place held, people() reads no table."""
    monkeypatch.setattr(hub.r.people, "active", lambda: pytest.fail("read with nobody to show"))
    assert people(hub) == []


# -- the page -------------------------------------------------------------------------------------------------------

HOUSE = {"id": "st1", "name": "Sample Station", "ll": [-73.6650, 41.0020]}
# invented streets for the maps (nothing is fetched: no tiles), round the invented firehouse
STREETS = """
const plain = buildMapStyle;
buildMapStyle = (scene) => {
  const st = plain({ ...scene, tiles: null }), [x, y] = [-73.6650, 41.0020], lines = [];
  for (let i = -6; i <= 6; i++) lines.push([[x - 0.02, y + i * 0.0017], [x + 0.02, y + i * 0.0017 + 0.0006]],
                                           [[x + i * 0.0023, y - 0.012], [x + i * 0.0023 - 0.0008, y + 0.012]]);
  st.sources.invented = { type: "geojson", data: { type: "Feature", properties: {},
                                                   geometry: { type: "MultiLineString", coordinates: lines } } };
  st.layers.splice(1, 0, { id: "invented", type: "line", source: "invented",
                           paint: { "line-color": "#48505A", "line-width": 6 } });
  return st;
};
"""
WEBGL = ["--disable-audio-output", "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]


def invented(scene):
    """The scene round the invented firehouse, with no other."""
    x, y = HOUSE["ll"]
    home = {**scene["home"], "center": [x, y], "zoom": 15.5, "bounds": [x - 0.009, y - 0.0045, x + 0.009, y + 0.0045]}
    return {**scene, "firehouses": [HOUSE], "home": home}


def someone(n, rig="E60", east=0.0, north=0.0, age=5, state="on_way", call="1"):
    """One of the app's `people`, invented, `east`/`north` metres from the firehouse."""
    at_house = state == "at_firehouse"
    return {"person": {"id": str(n), "name": f"Sample Person {n}", "callsign": ""}, "rig": {"id": rig, "name": rig},
            "incident_id": call, "place": {"id": "st1", "name": "Sample Station"}, "state": state,
            "lat": None if at_house else HOUSE["ll"][1] + north / 111_000,
            "lon": None if at_house else HOUSE["ll"][0] + east / 84_000,
            "age": None if at_house else age, "stale": not at_house and age > 60}


class Screen:
    """A hub with signed-in people whose `people` list is what the test says (its rules: above), and a browser on it."""

    def __init__(self, keys, hub):
        self.keys, self.hub, self.cad, self.now, self.asked = keys, hub, hub.app.cad, [], []
        self.cad.firehouses = [HOUSE]
        self.cad.follow = SimpleNamespace(people=self.people)

    def people(self):
        t = self.cad.clock()
        return [{**{k: v for k, v in p.items() if k != "age"}, "at": None if p["age"] is None else t - p["age"]}
                for p in self.now]

    def open(self, browser, path="/cad?bundle=0", width=1280, height=800, scheme="dark"):
        ctx = browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme,
                                  extra_http_headers={"Cf-Access-Jwt-Assertion": jwt(self.keys[0], email=VAL)})
        pg = ctx.new_page()
        pg.set_default_timeout(20000)
        pg.route(lambda url: not url.startswith(self.hub.url), lambda route: route.abort())  # nothing off this machine
        for layer in ("roads", "weather"):
            pg.route(f"**/api/cad/{layer}*",
                     lambda route: route.fulfill(status=200, body="{}", content_type="application/json"))
        pg.route("**/static/map-style.js*", lambda route: route.fulfill(
            content_type="application/javascript", body=route.fetch().text() + STREETS))
        pg.route("**/api/scene", lambda route: route.fulfill(json=invented(route.fetch().json())))
        pg.errors = []
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        pg.on("request", lambda r: self.asked.append(r.url) if PATH in r.url else None)
        pg.goto(self.hub.url + path)
        pg.wait_for_function("typeof cad !== 'undefined' && cad.state && cad.who")
        if not pg.evaluate("() => !!document.createElement('canvas').getContext('webgl2')"):
            pytest.skip("no WebGL in this Chromium")
        return pg


@pytest.fixture
def screen(keys, hub_run):
    return Screen(keys, hub_run)


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright (pip install playwright)")
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch(args=WEBGL)
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no Chromium for Playwright: {str(e).splitlines()[0]}")
        yield b
        b.close()


MARK = ".cm-onway"
texts = "els => els.filter(e => !e.hidden).map(e => e.textContent)"


def test_the_maps_draw_each_person_on_the_way_as_a_person(screen, browser):
    screen.now = [someone(1, "E60", east=500), someone(2, "L31", east=-600, age=90),
                  someone(3, "E59", state="at_firehouse")]
    pg = screen.open(browser)
    pg.wait_for_function("document.querySelectorAll('.cm-onway').length === 2")    # at the firehouse: not drawn
    assert sorted(pg.eval_on_selector_all(f"{MARK} .lbl", texts)) == ["E60", "L31"]
    assert pg.locator(f"{MARK}.stale").count() == 1 and pg.locator(f"{MARK}.cm-rig").count() == 0
    mine = pg.locator(MARK, has_text="E60")
    for want in ("Sample Person 1", "E60", "To the firehouse", "ago"):
        assert want in mine.get_attribute("title"), want
    mine.click()
    box = pg.inner_text(".cm-pop:visible")
    assert "Sample Person 1" in box and "E60 · To the firehouse" in box and "ago" in box
    # never a unit: nothing of theirs in the units, the rigs' marks, the counts or what the browser keeps
    assert "Sample Person" not in pg.evaluate(
        "() => JSON.stringify(cad.state) + JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage })"
        " + document.querySelector('.cad-main').innerText.replace(/Sample Person \\d\\nE60 · .*/g, '')")
    # a new place: moved to, not jumped
    x0 = mine.bounding_box()["x"]
    screen.now = [someone(1, "E60", east=200)]
    pg.wait_for_function("document.querySelectorAll('.cm-onway').length === 1")   # the hub stopped giving one: gone
    pg.wait_for_timeout(1500)
    x1 = mine.bounding_box()["x"]
    pg.wait_for_timeout(4000)
    x2 = mine.bounding_box()["x"]
    assert x2 < x1 < x0, (x0, x1, x2)
    screen.now = []
    pg.wait_for_function("document.querySelectorAll('.cm-onway').length === 0")
    assert not pg.errors, pg.errors


def test_figures_on_top_of_each_other_share_a_label_and_a_box(screen, browser):
    screen.now = [someone(1, "E60", east=500), someone(2, "E60", east=501), someone(3, "L31", east=502)]
    pg = screen.open(browser)
    pg.wait_for_function("document.querySelectorAll('.cm-onway').length === 3")
    assert pg.eval_on_selector_all(f"{MARK} .lbl", texts) == ["E60 ×2 L31"]
    pg.locator(MARK).last.click()
    box = pg.inner_text(".cm-pop:visible")
    assert all(f"Sample Person {n}" in box for n in (1, 2, 3))


def test_the_layer_switch_is_on_hides_them_and_stops_the_asking(screen, browser):
    screen.now = [someone(1, east=500)]
    pg = screen.open(browser)
    pg.wait_for_selector(MARK)
    pg.locator(".cm-btn:visible", has_text="Layers").first.click()
    box = pg.get_by_label("People to the firehouse")
    assert box.is_checked()
    box.uncheck()
    pg.wait_for_function("document.querySelectorAll('.cm-onway').length === 0")
    n = len(screen.asked)
    pg.wait_for_timeout(11000)
    assert len(screen.asked) <= n + 1, screen.asked[n:]
    box.check()
    pg.wait_for_selector(MARK)


def test_not_asked_with_no_map_on_screen_and_the_wall_board_has_them(screen, browser):
    screen.now = [someone(1, east=500)]
    board = screen.open(browser, "/monitor?bundle=0")
    board.wait_for_selector(MARK)
    pg = screen.open(browser, "/cad?bundle=0#radio")
    screen.asked.clear()
    board.context.close()
    pg.wait_for_timeout(11000)
    assert not screen.asked, screen.asked


def test_an_unreachable_hub_leaves_nobody_drawn(screen, browser):
    screen.now = [someone(1, east=500)]
    pg = screen.open(browser)
    pg.wait_for_selector(MARK)
    pg.route(f"**{PATH}", lambda route: route.fulfill(status=500, body="no"))
    pg.wait_for_function("document.querySelectorAll('.cm-onway').length === 0", timeout=45000)


def test_a_refusal_hides_them_only_until_the_hub_gives_them_again(screen, browser):
    screen.now = [someone(1, east=500)]
    pg = screen.open(browser)
    pg.wait_for_selector(MARK)
    pg.route(f"**{PATH}", lambda route: route.fulfill(status=403, json={"error": "no"}))
    pg.wait_for_function("document.querySelectorAll('.cm-onway').length === 0")
    n = len(screen.asked)
    pg.wait_for_timeout(11000)
    assert len(screen.asked) == n                      # asked seldom now, not every few seconds
    pg.unroute(f"**{PATH}")
    pg.evaluate("() => { cad.state.settings_rev = 'other'; OnWay.want(); }")     # a setting changed: at once
    pg.wait_for_selector(MARK)
