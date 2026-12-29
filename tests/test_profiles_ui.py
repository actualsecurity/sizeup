"""Member profiles on the page (#1273): Settings > Users (the Companies and titles
lists, a person's page and list line), and the profile menu's My profile. In
headless Chromium against a real WebServer and CAD (skipped where Playwright isn't installed, as on CI). Invented data."""
import json

import pytest

from sizeup.cad import mapview
from tests.test_person_page_ui import open_page
from tests.test_reminders_ui import SHOTS, page, shot, site  # noqa: F401  (fixtures)
from tests.test_roles_ui import APP, PLATFORM

WHO = {"source": "access", "email": "casey@example.org", "name": "Casey", "callsign": "", "role": "platform_admin",
       "may": "platform_admin", "enforced": True, "active": True, "admins": ["Casey"], "bootstrap": False, "profile": True}


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright")
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch(args=["--disable-audio-output"])
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no Chromium for Playwright: {str(e).splitlines()[0]}")
        yield b
        b.close()


@pytest.fixture
def on(site, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mapview, "load_firehouses", lambda *a: [{"id": "example-1", "name": "Example Firehouse 1",
                                                                  "ll": [20.0, 10.0]}])
    site.cad.profiles = True
    site.cad.settings_post("users", {"action": "add", "name": "Jordan Sample", "email": "jordan@example.org"})
    return site


def jordan(on):
    return next(o["id"] for o in on.cad.settings.operators() if o["name"] == "Jordan Sample")


def stored(on, name="Jordan Sample"):
    return next(o for o in on.cad.settings.page()["operators"] if o["name"] == name)


def test_an_admin_adds_a_company_and_gives_titles_on_the_persons_page(on, browser):
    pg = open_page(browser, on, "/cad#settings/app/users/titles", PLATFORM, [])
    form = pg.locator("#settings form.s-add").first
    form.locator("input").fill("Example Engine Co.")
    form.locator("select").select_option("example-1")
    form.locator("button").click()
    pg.wait_for_function("S.data.profiles.companies.length === 1")
    assert "Jordan" not in pg.inner_text("#s-users")           # who has what is on their page only
    pg.evaluate(f"location.hash = '#settings/app/users/{jordan(on)}'")
    pg.get_by_label("Company", exact=True).select_option(label="Example Engine Co.")
    pg.wait_for_function("document.querySelector('.s-home')?.textContent === 'Example Firehouse 1'")
    pg.get_by_label("Rank").select_option("lieutenant")
    pg.get_by_role("button", name="Officer", exact=True).click()           # the suggestion, confirmed
    pg.wait_for_function("S.data.operators.some((o) => o.app_role === 'officer')")
    pg.get_by_label("Engine Company Chauffeur").check()                    # no suggestion: already higher
    pg.get_by_label("Ladder Company Chauffeur").check()
    pg.wait_for_function("S.data.operators.some((o) => o.quals.join() === 'ecc,lcc')")
    assert pg.get_by_role("alertdialog").count() == 0
    got = stored(on)
    assert (got["rank"], got["quals"], got["app_role"], got["role"]) == ("lieutenant", ["ecc", "lcc"], "officer", "dispatcher")
    assert pg.get_by_label("Website role").input_value() == "dispatcher"
    shot(pg, "profiles-person-desktop")
    pg.evaluate("location.hash = '#settings/app/users/people'")
    pg.wait_for_selector("#settings ol.users .s-p-title")
    line = pg.locator("#settings ol.users > li", has_text="Jordan Sample")
    assert line.locator(".s-p-title").inner_text() == "LT ECC LCC · Example Engine Co."
    assert line.locator("input, select").count() == 0 and line.bounding_box()["height"] < 60
    assert pg.errors == []
    pg.context.close()


def test_an_admin_keeps_app_roles_and_ticks_drivers(on, browser):
    pg = open_page(browser, on, "/cad#settings/app/users/titles", PLATFORM, [])
    cards = pg.locator("#s-users .s-card")
    roles = cards.filter(has=pg.locator("form[data-list=app_roles]"))
    roles.locator("form input").fill("Probationary")
    roles.locator("form button").click()
    pg.wait_for_function("S.data.profiles.app_roles.length === 4")
    assert roles.locator("li").first.get_by_role("button", name="Remove").count() == 0         # the default
    pg.get_by_label("ECC: counts as a driver").uncheck()
    pg.wait_for_function("S.data.profiles.quals[0].driver === false")
    pg.get_by_label("LCC: suggested app role").select_option("added-probationary")
    pg.wait_for_function("S.data.profiles.quals[1].suggest === 'added-probationary'")
    shot(pg, "profiles-lists-desktop")
    on.cad.settings.post("profiles", {"action": "assign", "id": jordan(on), "app_role": "added-probationary", "operator": "JD"})
    pg.evaluate("sLoad()")
    pg.wait_for_function("S.data.operators.some((o) => o.app_role === 'added-probationary')")
    roles.locator("li").last.get_by_role("button", name="Remove").click()
    ask = pg.get_by_role("alertdialog")
    assert "1 person becomes Firefighter." in ask.inner_text()
    ask.get_by_role("button", name="Remove").click()
    pg.wait_for_function("S.data.profiles.app_roles.length === 3")
    assert stored(on)["app_role"] == "firefighter" and pg.errors == []
    pg.context.close()
    pg = open_page(browser, on, "/cad#settings/app/users/titles", PLATFORM, [], width=390)
    pg.wait_for_selector("#s-users form[data-list=app_roles]")
    shot(pg, "profiles-lists-narrow")
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
    pg.context.close()


def test_a_qualification_covers_the_kinds_of_rig_ticked(on, browser):
    """#1475: ticks from the hub's own kinds, none is every rig, two quick ones are both kept, a refusal puts them back."""
    def kinds(qual="ecc"):
        return next(q["kinds"] for q in on.cad.settings.profile_lists()["quals"] if q["id"] == qual)

    pg = open_page(browser, on, "/cad#settings/app/users/titles", PLATFORM, [])
    ecc = pg.locator("#s-users li", has=pg.get_by_label("ECC: counts as a driver"))
    offered = [k["name"] for k in on.cad.settings.page()["profiles"]["unit_kinds"]]
    assert ecc.locator(".s-kinds .check").all_inner_texts() == offered and "Chief" not in " ".join(offered)
    assert ecc.locator("legend").inner_text() == "Rigs · every rig" and kinds() == []
    ids = [k["id"] for k in on.cad.settings.page()["profiles"]["unit_kinds"]][:2]
    ecc.locator(f"input[value='{ids[1]}']").check()
    ecc.locator(f"input[value='{ids[0]}']").check()                    # at once: the first may still be on its way
    pg.wait_for_function("(ids) => S.data.profiles.quals[0].kinds.join() === ids.join()", arg=ids)
    pg.wait_for_function("(id) => document.querySelector(`[data-key='qual-ecc-${id}']`).checked", arg=ids[1])
    assert kinds() == ids and kinds("lcc") == []
    shot(pg, "profiles-kinds-desktop")
    pg.get_by_label("LCC: counts as a driver").uncheck()               # not a driver's: nothing to cover
    pg.wait_for_function("document.querySelectorAll('.s-kinds').length === S.data.profiles.quals.filter((q) => q.driver).length")
    pg.route("**/api/cad/settings/profiles", lambda r: r.fulfill(status=400, content_type="application/json",
                                                                 body='{"error": "kinds: not unit kinds of ours"}'))
    ecc.locator(f"input[value='{ids[0]}']").click()
    pg.wait_for_function("(id) => document.querySelector(`[data-key='qual-ecc-${id}']`).checked", arg=ids[0])
    pg.unroute("**/api/cad/settings/profiles")
    assert kinds() == ids and [e for e in pg.errors if "400" not in e] == []
    for i in ids:
        ecc.locator(f"input[value='{i}']").uncheck()
    pg.wait_for_function("S.data.profiles.quals[0].kinds.length === 0")
    pg.evaluate("document.activeElement.blur()")
    pg.wait_for_function("document.querySelector('.s-kinds legend').textContent === 'Rigs · every rig'")
    pg.context.close()
    pg = open_page(browser, on, "/cad#settings/app/users/titles", PLATFORM, [], width=390)
    pg.wait_for_selector("#s-users .s-kinds")
    shot(pg, "profiles-kinds-narrow")
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
    pg.context.close()


def test_the_last_of_two_quick_ticks_is_what_is_saved(on, browser):
    """Each save says every kind: a first one slow on its way must not land after the second."""
    pg = open_page(browser, on, "/cad#settings/app/users/titles", PLATFORM, [])
    held = []
    pg.route("**/api/cad/settings/profiles", lambda r: r.continue_() if held else held.append(r))
    ids = [k["id"] for k in on.cad.settings.page()["profiles"]["unit_kinds"]][:3]
    ecc = pg.locator("#s-users li", has=pg.get_by_label("ECC: counts as a driver"))
    for i in ids:
        ecc.locator(f"input[value='{i}']").check()
    pg.wait_for_timeout(700)                                           # (time for a second save to overtake the first)
    held[0].continue_()
    pg.wait_for_function("(ids) => S.data.profiles.quals[0].kinds.join() === ids.join()", arg=ids, timeout=10000)
    pg.wait_for_timeout(500)
    assert next(q["kinds"] for q in on.cad.settings.profile_lists()["quals"] if q["id"] == "ecc") == ids
    assert ecc.locator("input:checked[data-key^='qual-ecc-']").count() == 3 and pg.errors == []
    pg.context.close()


def test_a_tick_never_takes_off_one_the_page_has_not_heard_of(on, browser):
    pg = open_page(browser, on, f"/cad#settings/app/users/{jordan(on)}", PLATFORM, [])
    held = []

    def hold_first(route):
        if held:
            return route.continue_()
        held.append((route, route.fetch()))               # the hub has it; the page isn't told

    pg.route(on.base + "/api/cad/settings/profiles", hold_first)
    ecc, lcc = pg.get_by_label("Engine Company Chauffeur"), pg.get_by_label("Ladder Company Chauffeur")
    ecc.check()
    pg.wait_for_timeout(500)
    assert stored(on)["quals"] == ["ecc"]
    pg.evaluate("document.querySelector('[aria-label=\\'Engine Company Chauffeur\\']').checked = false")   # (drawn from before)
    lcc.check()
    for _ in range(50):
        if "lcc" in stored(on)["quals"]:
            break
        pg.wait_for_timeout(100)
    assert stored(on)["quals"] == ["ecc", "lcc"]
    route, response = held[0]
    route.fulfill(response=response)
    pg.wait_for_function("S.data.operators.some((o) => o.quals.join() === 'ecc,lcc')")
    assert pg.errors == []
    pg.context.close()


def test_a_refused_title_puts_the_control_back(on, browser):
    pg = open_page(browser, on, f"/cad#settings/app/users/{jordan(on)}", PLATFORM, [])
    pg.route(on.base + "/api/cad/settings/profiles",
             lambda r: r.fulfill(status=403, body='{"error": "Admins only"}', content_type="application/json"))
    pg.get_by_label("Rank").select_option("captain")
    pg.wait_for_function("document.querySelector('#s-msg').textContent.includes('Admins only')")
    assert pg.get_by_label("Rank").input_value() == ""
    pg.get_by_label("Rescue Company Chauffeur").click()
    pg.wait_for_function("!document.querySelector('[aria-label=\\'Rescue Company Chauffeur\\']').checked")
    assert pg.get_by_role("alertdialog").count() == 0 and pg.errors == []
    pg.context.close()


def test_an_app_admin_sets_nothing_on_a_platform_admins_page(on, browser):
    on.cad.settings_post("users", {"action": "add", "name": "Casey Sample", "email": "casey@example.org",
                                   "role": "platform_admin"})
    casey = next(o["id"] for o in on.cad.settings.operators() if o["name"] == "Casey Sample")
    pg = open_page(browser, on, f"/cad#settings/app/users/{casey}", APP, [])
    pg.wait_for_function("[...document.querySelectorAll('.s-person-page :is(input, select)')].every((n) => n.disabled)")
    assert pg.get_by_label("Company", exact=True).is_disabled() and pg.get_by_label("App role").is_disabled()
    pg.context.close()


def test_a_narrow_screen_fits_the_titles(on, browser):
    cad = on.cad
    cad.settings.post("profiles", {"action": "add", "list": "companies", "name": "Example Engine Co.",
                                   "firehouse": "example-1", "operator": "JD"})
    cid = cad.settings.profile_lists()["companies"][0]["id"]
    cad.settings.post("profiles", {"action": "assign", "id": jordan(on), "company": cid, "rank": "captain",
                                   "quals": ["rcc"], "operator": "JD"})
    for name_, rank in (("Riva Placeholder", "lieutenant"), ("Robin Example", "")):
        cad.settings_post("users", {"action": "add", "name": name_, "email": f"{name_.split()[0].lower()}@example.org",
                                    "role": "viewer", "callsign": "C-7"})
        cad.settings.post("profiles", {"action": "assign", "id": next(o["id"] for o in cad.settings.operators()
                                                                       if o["name"] == name_),
                                       "company": cid if rank else "", "rank": rank, "operator": "JD"})
    pg = open_page(browser, on, "/cad#settings/app/users/people", PLATFORM, [])
    pg.wait_for_selector("#settings ol.users .s-p-title")
    shot(pg, "profiles-list-desktop")
    assert max(pg.locator("#settings ol.users > li").evaluate_all("els => els.map((e) => e.offsetHeight)")) < 60
    pg.context.close()
    for hash_, name, sel in (("people", "profiles-list-narrow", "#settings ol.users .s-p-title"),
                             (str(jordan(on)), "profiles-person-narrow", ".s-person-page .s-quals")):
        pg = open_page(browser, on, f"/cad#settings/app/users/{hash_}", PLATFORM, [], width=390)
        pg.wait_for_selector(sel)
        pg.wait_for_timeout(300)
        shot(pg, name)
        if hash_ != "people" and SHOTS:
            pg.locator(".s-person-page > .s-card").nth(1).screenshot(path=f"{SHOTS}/{name}-access.png")
        assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert pg.evaluate("""() => [...document.querySelectorAll('#s-users a, #s-users select, #s-users .check')]
            .every((n) => !n.offsetParent || n.getBoundingClientRect().height >= 43)""")
        pg.context.close()


def test_the_add_forms_empty_after_an_add_and_keep_the_text_after_a_refusal(on, browser):
    pg = open_page(browser, on, "/cad#settings/app/users/titles", PLATFORM, [])
    for n, (short, name) in enumerate(((None, "Example Engine Co."), ("SGT", "Sergeant"), ("DRV", "Driver"))):
        form = pg.locator("#s-users form.s-add").nth(n)
        boxes = form.locator("input")
        if short:
            boxes.first.fill(short)
        boxes.last.fill(name)
        if n % 2:
            boxes.last.press("Enter")                       # (the field keeps the focus: the redraw waits)
        else:
            form.locator("button").click()
        pg.wait_for_function("""([n, text]) => S.data.profiles[["companies", "ranks", "quals"][n]]
            .some((x) => x.name === text)""", arg=[n, name])
        pg.wait_for_function("""(n) => [...document.querySelectorAll('#s-users form.s-add')[n].querySelectorAll('input, select')]
            .every((x) => !x.value)""", arg=n, timeout=5000)
        pg.wait_for_function("(name) => [...document.querySelectorAll('#s-users .s-rows input')].some((x) => x.value === name)",
                             arg=name, timeout=5000)
    form = pg.locator("#s-users form.s-add").first
    form.locator("input").fill("Example Engine Co.")          # already there: refused
    form.locator("button").click()
    pg.wait_for_function("document.querySelector('#s-msg').textContent.includes('already')")
    assert form.locator("input").input_value() == "Example Engine Co."
    assert pg.errors == []
    pg.context.close()


def test_no_app_role_field_where_the_hub_tells_none(on, browser):
    def without(route):
        got = route.fetch().json()
        for o in got["operators"]:
            o.pop("app_role", None)
        route.fulfill(json=got)

    pg = open_page(browser, on, "/cad#settings/app/users/people", PLATFORM, [])
    pg.route(on.base + "/api/cad/settings", without)
    pg.evaluate(f"sLoad().then(() => {{ location.hash = '#settings/app/users/{jordan(on)}'; }})")
    pg.get_by_label("Rank").wait_for()
    assert pg.get_by_label("App role").count() == 0 and pg.errors == []
    pg.unroute_all(behavior="ignoreErrors")
    pg.context.close()


@pytest.mark.parametrize("profiles_on", [True, False])
def test_the_list_stays_readable_between_phone_and_desktop(site, on, browser, profiles_on):  # noqa: F811
    cad = on.cad
    cad.settings.post("profiles", {"action": "add", "list": "companies", "name": "Example Engine Co.", "operator": "JD"})
    cid = cad.settings.profile_lists()["companies"][0]["id"]
    cad.settings_post("users", {"action": "edit", "id": jordan(on), "callsign": "C-123"})
    cad.settings.post("profiles", {"action": "assign", "id": jordan(on), "company": cid, "rank": "captain", "operator": "JD"})
    cad.profiles = profiles_on
    for width in (700, 800, 900, 1024, 1200, 1280, 1400):
        pg = open_page(browser, on, "/cad#settings/app/users/people", PLATFORM, [], width=width)
        pg.wait_for_selector("#s-users ol.users .s-p-call", state="attached")
        pg.wait_for_timeout(300)
        shot(pg, f"profiles-list-{width}-{'on' if profiles_on else 'off'}")
        got = pg.evaluate("""() => [...document.querySelectorAll('#s-users ol.users > li span:is(.s-p-call, .s-p-title)')]
            .filter((n) => n.textContent).map((n) => [n.className, n.textContent, n.clientWidth, n.scrollWidth])""")
        assert got and all(w >= s for _, _, w, s in got), (width, got)        # nothing cut off
        assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
        pg.context.close()


def test_off_there_is_nothing_of_it(site, browser):  # noqa: F811
    site.cad.settings_post("users", {"action": "add", "name": "Jordan Sample", "email": "jordan@example.org"})
    pg = open_page(browser, site, f"/cad#settings/app/users/{jordan(site)}", PLATFORM, [])
    pg.get_by_label("Role").wait_for()
    assert pg.locator("#s-users >> text=Company").count() == 0 and pg.locator(".s-quals").count() == 0
    assert not pg.locator("#s-subtabs a", has_text="Companies and titles").count()
    pg.context.close()


def test_my_profile_picks_a_company(on, browser):
    mine = {"company": "", "rank": {"id": "captain", "short": "CPT", "name": "Captain"}, "quals": [], "app_role": "firefighter", "app_role_name": "Firefighter",
            "companies": [{"id": "example", "name": "Example Engine Co.", "home": "Example Firehouse 1"}]}
    sent = []
    pg = page(browser, on, who=WHO)

    def profile(route):
        if route.request.method == "POST":
            sent.append(route.request.post_data_json)
            mine["company"] = sent[-1]["company"]
        route.fulfill(status=200, body=json.dumps(mine), content_type="application/json")

    pg.route(on.base + "/api/cad/profile", profile)
    pg.locator("#me .me-btn").click()
    pg.get_by_role("menuitem", name="My profile").click()
    dialog = pg.get_by_role("dialog", name="My profile")
    dialog.locator("select").select_option("example")
    dialog.get_by_text("Firehouse: Example Firehouse 1").wait_for()
    assert sent == [{"company": "example"}]
    shot(pg, "my-profile")
    assert pg.errors == []
    pg.context.close()
