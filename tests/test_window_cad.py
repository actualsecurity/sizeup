"""What a page reads from cad.js once it reads it at all (#1538): its `const cad` is no property of window, so every
`window.cad && ...` was false and the pre-plan's and the documents' generations, the kinds kept to some roles, the
viewer's standing and the console's time zone were never read. Invented names."""

import re
import time

import pytest

from sizeup import docstore
from sizeup.cad.api import CadApi
from sizeup.cad.premise import may_see
from sizeup.rbac import content_may
from sizeup.web.server import WebServer
from tests.test_adapter_password import Access
from tests.test_aircraft_follow import needs_node, run_node
from tests.test_buildings_editor import Site, browser, open_page  # noqa: F401
from tests.test_preplan import LON, lat_of
from tests.test_preplan_docs import png
from tests.test_roles import AMY, CASEY, DEE, JORDAN, VAL, people, post

STATIC = __import__("pathlib").Path(__file__).resolve().parent.parent / "sizeup" / "web" / "static"
ADDRESS = "104 Example Ave"
EVERYONE = (VAL, DEE, JORDAN, AMY, CASEY)


class Hub(Site):
    """The buildings editor's hub with people signed in (X-Test-User), a call, and writes from "another console"."""

    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.ws.shutdown()
        cad = self.cad
        self.ids = people(cad)
        cad.preplan_docs.store = docstore.FsDocStore(tmp_path / "docs")
        scene = {"timezone": "America/New_York", "home": {"center": [LON, lat_of(104)], "zoom": 18.6},
                 "glyphs": "https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf"}
        self.ws = WebServer("127.0.0.1", 0, scene, self.state, lambda cid: None, cad=CadApi(cad), gis=cad.gis,
                            access=Access())
        import threading
        threading.Thread(target=self.ws.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.ws.httpd.server_address[1]}"
        cad.create({"type": "STRU", "address": ADDRESS, "lat": lat_of(104), "lon": LON, "operator": "JD"})
        cad.addrs.catch_up()

    def point(self, kind, label):
        return self.cad.preplan.create({"where": ADDRESS, "kind": kind, "label": label, "lat": lat_of(104), "lon": LON,
                                        "operator": "JD"})

    def doc(self, title, kind="preplan", **more):
        return self.cad.preplan_docs.upload({"kind": kind, "title": title, "where": ADDRESS, "operator": "JD", **more}, png())

    def keep(self, kind, who):
        post(self.cad, "premise_visibility", action="set", key=kind, value=who)

    def may(self, email):
        return content_may(self.cad.settings.standing(email)["may"])


@pytest.fixture
def hub(tmp_path):
    h = Hub(tmp_path)
    yield h
    h.ws.shutdown()


def signed(browser, hub, email, **kw):
    pg = open_page(browser, hub, who=None, extra_http_headers={"X-Test-User": email}, **kw)
    pg.wait_for_function("cad.who && cad.who.enforced")
    pg.reads = []
    pg.on("request", lambda r: pg.reads.append(r.url.split("/api/cad/")[1]) if "/api/cad/preplan" in r.url and r.method == "GET"
          else None)
    return pg


def asked(pg, start):
    """The reads of one kind since the last clear (not a picture's own)."""
    return [u for u in pg.reads if u.startswith(start) and "/thumb" not in u]


def open_call(pg, hub):
    pg.goto(hub.url + "/cad")
    pg.wait_for_selector(f"#q-pending li >> text={ADDRESS}")
    pg.locator(f"#q-pending li >> text={ADDRESS}").first.click()
    pg.wait_for_selector("#d-body")


def on_page(pg, hub):
    pg.goto(hub.url + f"/cad#search?where={ADDRESS.replace(' ', '+')}&tab=site")
    pg.wait_for_selector("#si-more")


def quiet(pg, hub, pushes=3):
    """A few pushes with something else changing in each: nothing of the pre-plan's."""
    for i in range(pushes):
        hub.cad.premise.create({"where": "102 Example Ave", "category": "other", "text": f"Elsewhere {i}", "priority": 3,
                                "operator": "JD"})
        pg.wait_for_timeout(1300)


def words(pg, sel):
    return " ".join(pg.inner_text(sel).split()) if pg.is_visible(sel) else ""


def test_a_point_and_a_document_added_elsewhere_show_on_the_open_call(browser, hub):
    pg = signed(browser, hub, JORDAN)
    open_call(pg, hub)
    pg.wait_for_timeout(2500)
    pg.reads.clear()
    hub.point("fdc", "Added elsewhere")
    pg.wait_for_selector("#d-preplan >> text=Added elsewhere", timeout=3000)
    hub.doc("Sent from elsewhere")
    pg.wait_for_selector("#d-docs >> text=Sent from elsewhere", timeout=3000)
    quiet(pg, hub)
    assert asked(pg, "preplan?") == []                        # the push carries the points
    assert len(asked(pg, "preplan/docs?")) == 1, pg.reads     # a point's change is the points' alone
    assert pg.errors == []


@pytest.mark.parametrize("email", EVERYONE)
def test_the_call_lists_what_the_hub_would_send_this_person(browser, hub, email):
    hub.keep("knox_box", "dispatcher")
    hub.keep("gate_access", "admin")
    hub.point("knox_box", "Key box one")
    hub.point("gate_access", "Gate code one")
    hub.point("fdc", "Front inlet")
    may = hub.may(email)
    pg = signed(browser, hub, email)
    open_call(pg, hub)
    pg.wait_for_selector("#d-preplan >> text=Front inlet")
    for kind, label in (("knox_box", "Key box one"), ("gate_access", "Gate code one")):
        if may_see(kind, may, hub.cad.preplan.visible()):
            pg.wait_for_selector(f"#d-preplan >> text={label}")
    pg.wait_for_timeout(1500)
    shown = words(pg, "#d-preplan")
    for kind, label in (("knox_box", "Key box one"), ("gate_access", "Gate code one")):
        assert (label in shown) == may_see(kind, may, hub.cad.preplan.visible()), (label, may, shown)
    pg.reads.clear()
    hub.point("knox_box", "Key box two")
    if may == "viewer":
        quiet(pg, hub, 2)
        assert "Key box two" not in words(pg, "#d-preplan") and asked(pg, "preplan?") == []
    else:
        pg.wait_for_selector("#d-preplan >> text=Key box two", timeout=3000)
        quiet(pg, hub)
        assert len(asked(pg, "preplan?incident=")) == 1, pg.reads
    assert pg.errors == []


@pytest.mark.parametrize("email", EVERYONE)
def test_the_point_form_offers_the_kinds_the_hub_will_take(browser, hub, email):
    hub.keep("knox_box", "dispatcher")
    hub.keep("gate_access", "admin")
    pg = signed(browser, hub, email)
    open_call(pg, hub)
    pg.wait_for_timeout(800)
    add = pg.locator("#d-preplan button >> text=+ Point")
    if hub.may(email) == "viewer":
        assert add.count() == 0
        return
    add.click()
    offered = set(pg.eval_on_selector_all("#d-preplan-form .pp-kind", "(els) => els.map((e) => e.dataset.kind)"))
    taken = {k for k in pg.evaluate("Object.keys(Preplan.KINDS)") if may_see(k, hub.may(email), hub.cad.preplan.visible())}
    assert offered == taken and pg.errors == []


def test_a_role_or_a_restriction_changed_takes_away_at_once_what_is_no_longer_theirs(browser, hub):
    hub.keep("knox_box", "dispatcher")
    hub.point("knox_box", "Key box one")
    hub.doc("Admins plan", admin_only=True, _may="admin")
    pg = signed(browser, hub, AMY)
    open_call(pg, hub)
    pg.wait_for_selector("#d-preplan >> text=Key box one")
    pg.wait_for_selector("#d-docs >> text=Admins plan")
    post(hub.cad, "users", action="edit", id=hub.ids["Amy"], role="dispatcher")
    pg.wait_for_selector("#d-docs >> text=Admins plan", state="detached")
    pg.wait_for_selector("#d-preplan >> text=Key box one")
    hub.keep("knox_box", "admin")
    pg.wait_for_selector("#d-preplan >> text=Key box one", state="detached")
    assert pg.errors == []


def test_an_open_look_up_reads_what_was_added_elsewhere(browser, hub):
    pg = signed(browser, hub, JORDAN, height=1500)
    on_page(pg, hub)
    pg.wait_for_timeout(3000)
    pg.reads.clear()
    hub.point("fdc", "Added elsewhere")
    pg.wait_for_selector("#sv-pp-rows >> text=Added elsewhere", timeout=3000)
    quiet(pg, hub)
    assert len(asked(pg, "preplan?where=")) == 1 and asked(pg, "preplan/docs?") == [], pg.reads
    pg.reads.clear()
    hub.doc("Sent from elsewhere")
    hub.doc("Front of the house", kind="photo")
    pg.wait_for_selector("#sv-pp-docs >> text=Sent from elsewhere", timeout=3000)
    pg.wait_for_selector("#sv-photo-rows >> text=Front of the house", timeout=3000)
    quiet(pg, hub)
    assert 1 <= len(asked(pg, "preplan/docs?where=")) <= 2 and asked(pg, "preplan?") == [], pg.reads     # two writes
    assert pg.errors == []


def test_the_map_layer_is_read_again_once_for_a_change(browser, hub):
    pg = signed(browser, hub, JORDAN)
    pg.evaluate("localStorage.setItem('sizeup.preplanLayer', '1')")
    open_call(pg, hub)                                     # its map is close enough in for the layer
    pg.wait_for_timeout(5000)
    assert asked(pg, "preplan?bbox="), "the layer is on"
    pg.reads.clear()
    quiet(pg, hub)
    assert asked(pg, "preplan?bbox=") == []
    hub.point("fdc", "Added elsewhere")
    pg.wait_for_timeout(2500)
    assert len(asked(pg, "preplan?bbox=")) == 1, pg.reads          # one for the one map up
    quiet(pg, hub)
    assert len(asked(pg, "preplan?bbox=")) == 1, pg.reads
    assert pg.errors == []


# a menu that is open, a form being typed in, where the page is scrolled: left alone -----------------------------------

def open_menu(pg, sel):
    """The row's menu, with the page already scrolled to it (a scroll after it opens closes it: ui.js)."""
    button = pg.locator(sel).first
    button.scroll_into_view_if_needed()
    pg.wait_for_timeout(500)
    button.click()
    pg.wait_for_selector("#ui-menu")
    pg.wait_for_timeout(500)
    assert pg.is_visible("#ui-menu")


def scrolled(pg):
    return pg.evaluate("[...document.querySelectorAll('*')].filter((e) => e.scrollTop > 0).map((e) => [e.id, e.scrollTop])")


def test_on_the_call_an_open_menu_and_a_form_being_typed_in_are_left_alone(browser, hub):
    hub.keep("knox_box", "dispatcher")
    hub.point("knox_box", "Key box one")
    hub.doc("Floor one")
    pg = signed(browser, hub, JORDAN, height=500)
    open_call(pg, hub)
    for box, row, add in (("#d-preplan", "Key box one", lambda: hub.point("knox_box", "Key box two")),
                          ("#d-docs", "Floor one", lambda: hub.doc("Floor two"))):
        new = "Key box two" if box == "#d-preplan" else "Floor two"
        pg.wait_for_selector(f"{box} >> text={row}")
        pg.wait_for_timeout(1500)
        open_menu(pg, f"{box} [aria-haspopup=menu]")
        add()
        quiet(pg, hub, 2)
        assert pg.is_visible("#ui-menu"), box
        assert pg.locator(f"{box} [aria-haspopup=menu][aria-expanded=true]").count() == 1, box     # its row is still there
        pg.keyboard.press("Escape")
        pg.wait_for_selector(f"{box} >> text={new}", timeout=4000)
    pg.locator("#d-preplan button >> text=+ Point").click()
    label = pg.locator("#d-preplan-form input").first
    label.fill("Half typ")
    before = scrolled(pg)
    hub.point("fdc", "While typing")
    hub.doc("While typing too")
    pg.wait_for_selector("#d-preplan >> text=While typing", timeout=4000)
    quiet(pg, hub, 2)
    assert label.input_value() == "Half typ" and label.evaluate("(e) => e === document.activeElement")
    assert scrolled(pg) == before and pg.errors == []


def test_on_a_look_up_an_open_menu_a_form_the_map_and_the_scroll_are_left_alone(browser, hub):
    hub.point("fdc", "Front inlet")
    pg = signed(browser, hub, JORDAN, height=500)
    on_page(pg, hub)
    pg.wait_for_selector("#sv-pp-rows >> text=Front inlet")
    pg.wait_for_timeout(3000)
    open_menu(pg, "#sv-pp-rows [aria-haspopup=menu]")
    hub.point("fdc", "Rear inlet")
    quiet(pg, hub, 2)
    assert pg.is_visible("#ui-menu") and pg.locator("#sv-pp-rows [aria-expanded=true]").count() == 1
    pg.keyboard.press("Escape")
    pg.wait_for_selector("#sv-pp-rows >> text=Rear inlet", timeout=4000)
    pg.click("#sv-pp-add")
    label = pg.locator("#sv-pp-form input").first
    label.fill("Half typ")
    pg.evaluate("BldgEdit.state.map.jumpTo({ center: [-73.6605, 41.0096], zoom: 17 })")
    pg.wait_for_timeout(500)
    at = lambda: pg.evaluate("[...BldgEdit.state.map.getCenter().toArray(), BldgEdit.state.map.getZoom()]")
    before = (at(), scrolled(pg))
    hub.point("fdc", "Side inlet")
    hub.doc("While typing")
    pg.wait_for_selector("#sv-pp-rows >> text=Side inlet", timeout=4000)
    quiet(pg, hub, 2)
    assert label.input_value() == "Half typ" and (at(), scrolled(pg)) == before and pg.errors == []


# the hub: a generation alone moves the state ----------------------------------------------------------------------------

@pytest.mark.parametrize("part", ["preplan", "preplan_docs"])
def test_a_write_generation_is_never_left_out_of_a_push(hub, part):
    """A state built between a write's commit and its gen moving must be built again (a page reads once for the gen)."""
    was = hub.cad.state()[part]["gen"]
    getattr(hub.cad, part).gen += 1
    assert hub.cad.state()[part]["gen"] == was + 1


# no more window.cad ------------------------------------------------------------------------------------------------------

def test_no_script_asks_window_for_a_global_that_is_not_on_it():
    """A top-level const, let or class is a global binding, not a property of window: `window.X` of one is undefined
    unless the script also says `window.X = X`. cad.js's `cad` is the one that bit (#1538): ask cadNow() (ui.js)."""
    sources = {p.name: p.read_text() for p in [*STATIC.glob("*.js"), *STATIC.glob("*.html")]}
    declared = {m for text in sources.values() for m in re.findall(r"^(?:const|let|class) ([A-Za-z_]\w*)", text, re.M)}
    assigned = {m for text in sources.values() for m in re.findall(r"window\.([A-Za-z_]\w*)\s*=[^=]", text)}
    assert "cad" in declared and "cad" not in assigned
    bad = []
    for name, text in sources.items():
        for i, line in enumerate(text.splitlines(), 1):
            code = re.sub(r"(^|\s)//.*$", "", line)
            for m in re.finditer(r"""window(?:\??\.|\??\.?\[["'])([A-Za-z_]\w*)""", code):
                if m.group(1) in declared - assigned:
                    bad.append(f"{name}:{i}: window.{m.group(1)}")
    assert bad == []


# the console's time zone --------------------------------------------------------------------------------------------------

@needs_node
@pytest.mark.parametrize("name,fn", [("intel-page.js", "tz"), ("prealert-info.js", "tz"), ("signal-chart.js", "TZ")])
def test_times_are_in_the_consoles_time_zone(tmp_path, name, fn):
    helper = next(x for x in (STATIC / "ui.js").read_text().splitlines() if x.startswith("function cadNow("))
    line = next(x.strip() for x in (STATIC / name).read_text().splitlines() if re.match(rf"\s*const {fn} = ", x))
    for before, want in (("const cad = { scene: { timezone: 'Asia/Tokyo' } };", "Asia/Tokyo"), ("", "America/New_York")):
        out = run_node(tmp_path, [], f"{before}\n{helper}\n{line}\nout.tz = {fn}();\n")
        assert out["tz"] == want, name


# ---- access taken away while the page is open: gone at once, whether or not the read that follows is answered ----------

class Broken:
    """The hub answering 500 to the reads matched, until mend()."""

    def __init__(self, pg, *parts):
        self.n = 0
        self.pg = pg
        self.match = lambda url: any(p in url for p in parts) and "/thumb" not in url

        def fail(route):
            self.n += 1
            route.fulfill(status=500, content_type="application/json", body='{"error": "out of order"}')
        pg.route(self.match, fail)

    def mend(self):
        self.pg.unroute(self.match)


def until(pg, met, seconds=15):
    for _ in range(seconds * 10):
        if met():
            return
        pg.wait_for_timeout(100)
    assert met()


def everywhere(pg):
    """Every word the page holds in its document and its storage."""
    return pg.evaluate("document.documentElement.textContent + JSON.stringify({...localStorage}) + JSON.stringify({...sessionStorage})")


def restricted_hub(hub):
    hub.keep("knox_box", "dispatcher")
    hub.point("knox_box", "Key box one")
    hub.point("fdc", "Front inlet")
    hub.doc("Admins plan", admin_only=True, _may="admin")
    hub.doc("Open plan")


def test_on_a_call_what_is_taken_away_goes_although_the_read_after_it_fails(browser, hub):
    restricted_hub(hub)
    pg = signed(browser, hub, AMY)
    open_call(pg, hub)
    pg.wait_for_selector("#d-preplan >> text=Key box one")
    pg.wait_for_selector("#d-docs >> text=Admins plan")
    broken = Broken(pg, "/api/cad/preplan?incident=", "/api/cad/preplan/docs?incident=")
    post(hub.cad, "users", action="edit", id=hub.ids["Amy"], role="viewer")
    pg.wait_for_selector("#d-preplan >> text=Key box one", state="detached", timeout=4000)
    pg.wait_for_selector("#d-docs >> text=Admins plan", state="detached", timeout=4000)
    assert "Key box one" not in everywhere(pg) and "Admins plan" not in everywhere(pg)
    until(pg, lambda: broken.n >= 1)
    broken.mend()
    pg.wait_for_selector("#d-docs >> text=Open plan", timeout=12000)     # read again by itself
    pg.wait_for_selector("#d-preplan >> text=Front inlet")
    assert "Key box one" not in everywhere(pg) and "Admins plan" not in everywhere(pg) and pg.errors == []


@pytest.mark.parametrize("path,box,add", [("/api/cad/preplan/docs?incident=", "#d-docs", "doc"),
                                          ("/api/cad/preplan?incident=", "#d-preplan", "point")])
def test_a_read_that_failed_is_asked_again_and_the_old_answer_stays(browser, hub, path, box, add):
    hub.keep("knox_box", "dispatcher")
    hub.point("knox_box", "Key box one")
    hub.doc("Open plan")
    pg = signed(browser, hub, JORDAN)
    open_call(pg, hub)
    old = "Open plan" if add == "doc" else "Key box one"
    pg.wait_for_selector(f"{box} >> text={old}")
    broken = Broken(pg, path)
    hub.doc("Newer plan") if add == "doc" else hub.point("knox_box", "Key box two")
    pg.wait_for_timeout(3500)
    until(pg, lambda: broken.n >= 2)                                     # again, and ever further apart
    assert old in words(pg, box) and broken.n <= 3
    broken.mend()
    pg.wait_for_selector(f"{box} >> text={'Newer plan' if add == 'doc' else 'Key box two'}", timeout=12000)
    assert pg.errors == []


def test_frequent_changes_do_not_stop_the_list_moving(browser, hub, monkeypatch):
    real = hub.cad.preplan_docs.for_incident

    def slow(inc, may):
        out = real(inc, may)
        time.sleep(1.6)
        return out
    pg = signed(browser, hub, JORDAN)
    open_call(pg, hub)
    pg.wait_for_timeout(2000)
    monkeypatch.setattr(hub.cad.preplan_docs, "for_incident", slow)
    for i in range(8):                                                   # a write a second, a read takes longer
        hub.doc(f"Sheet {i}")
        pg.wait_for_timeout(1000)
    assert "Sheet 0" in words(pg, "#d-docs") and "Sheet 3" in words(pg, "#d-docs"), words(pg, "#d-docs")
    pg.wait_for_selector("#d-docs >> text=Sheet 7", timeout=8000)
    assert pg.errors == []


def look_up(browser, hub, email):
    hub.cad.premise.create({"where": ADDRESS, "category": "other", "text": "Side bell", "priority": 2, "operator": "JD"})
    pg = signed(browser, hub, email, height=1500)
    on_page(pg, hub)
    pg.wait_for_selector("#sv-pp-rows >> text=Front inlet")
    pg.wait_for_selector("#si-note-rows >> text=Side bell")
    pg.wait_for_selector("#sv-pp-docs >> text=Open plan")
    pg.wait_for_timeout(1500)
    return pg


@pytest.mark.parametrize("role", ["dispatcher", "viewer"])
def test_a_role_lowered_on_a_look_up_keeps_the_building_with_what_is_still_theirs(browser, hub, role):
    restricted_hub(hub)
    pg = look_up(browser, hub, AMY)
    pg.wait_for_selector("#sv-pp-docs >> text=Admins plan")
    broken = Broken(pg, "/api/cad/preplan?where=", "/api/cad/preplan/docs?where=", "/api/cad/premise?where=",
                    "/api/cad/buildings/at?")
    post(hub.cad, "users", action="edit", id=hub.ids["Amy"], role=role)
    pg.wait_for_selector("#sv-pp-docs >> text=Admins plan", state="detached", timeout=4000)
    if role == "viewer":
        assert "Key box one" not in everywhere(pg)
    assert "Admins plan" not in everywhere(pg)
    pg.wait_for_timeout(1000)
    broken.mend()
    for sel, text in (("#sv-pp-rows", "Front inlet"), ("#si-note-rows", "Side bell"), ("#sv-pp-docs", "Open plan")):
        pg.wait_for_selector(f"{sel} >> text={text}", timeout=20000)
    assert ("Key box one" in words(pg, "#sv-pp-rows") + words(pg, "#si-crit-points")) == (role == "dispatcher")
    assert "Admins plan" not in everywhere(pg) and pg.errors == []


def test_another_person_on_the_same_browser_is_left_nothing_of_the_firsts(browser, hub):
    restricted_hub(hub)
    hub.cad.premise.create({"where": ADDRESS, "category": "other", "text": "Side bell", "priority": 2, "operator": "JD"})
    pg = signed(browser, hub, AMY, height=1500)
    open_call(pg, hub)
    pg.wait_for_selector("#d-preplan >> text=Key box one")
    pg.wait_for_selector("#d-docs >> text=Admins plan")
    on_page(pg, hub)
    pg.wait_for_selector("#sv-pp-docs >> text=Admins plan")
    pg.wait_for_timeout(1000)
    pg.set_extra_http_headers({"X-Test-User": VAL})
    pg.evaluate("loadWho(true)")
    pg.wait_for_function(f"cad.who.email === '{VAL}'")
    pg.wait_for_selector("#sv-pp-docs >> text=Open plan", timeout=6000)
    pg.wait_for_timeout(1500)
    assert "Admins plan" not in everywhere(pg) and "Key box one" not in everywhere(pg)
    pg.evaluate("location.hash = ''")
    pg.locator(f"#q-pending li >> text={ADDRESS}").first.click()
    pg.wait_for_selector("#d-docs >> text=Open plan")
    assert "Admins plan" not in everywhere(pg) and "Key box one" not in everywhere(pg) and pg.errors == []


def test_a_document_taken_away_closes_its_viewer_and_a_point_its_map_popup(browser, hub):
    restricted_hub(hub)
    pg = signed(browser, hub, AMY, height=1200)
    open_call(pg, hub)
    pg.wait_for_selector("#d-docs >> text=Admins plan")
    pg.locator("#d-docs .pp-go >> text=Admins plan").click()
    pg.wait_for_selector("#ppd-title >> text=Admins plan")
    post(hub.cad, "users", action="edit", id=hub.ids["Amy"], role="viewer")
    pg.wait_for_selector("#ppd-title", state="hidden", timeout=4000)
    assert "Admins plan" not in everywhere(pg) and pg.errors == []


def test_a_slider_or_a_menu_never_keeps_what_was_taken_away(browser, hub):
    restricted_hub(hub)
    pg = signed(browser, hub, AMY, height=1200)
    open_call(pg, hub)
    pg.wait_for_selector("#d-docs >> text=Admins plan")
    held = pg.evaluate("""() => { const box = document.querySelector('#d-docs'), out = {};
        for (const [k, html] of [['range', '<input type=range>'], ['checkbox', '<input type=checkbox>'], ['radio', '<input type=radio>'],
                                 ['button', '<button></button>'], ['text', '<input>'], ['area', '<textarea></textarea>'],
                                 ['rich', '<div contenteditable=true></div>']]) {
          const s = document.createElement('span'); s.innerHTML = html; box.append(s); s.firstChild.focus();
          out[k] = heldOpen(box); s.remove(); }
        return out; }""")
    assert held == {"range": False, "checkbox": False, "radio": False, "button": False, "text": True, "area": True, "rich": True}
    # deleted on another console while a row's menu is open, or a point's while its list's is: not held back
    gone = hub.doc("Deleted elsewhere")
    pg.wait_for_selector("#d-docs >> text=Deleted elsewhere")
    open_menu(pg, "#d-docs [aria-label='Document: Open plan']")
    hub.cad.preplan_docs.edit(gone["doc"]["id"], {"action": "delete", "operator": "JD", "_may": "admin"})
    pg.wait_for_selector("#d-docs >> text=Deleted elsewhere", state="detached", timeout=4000)
    assert pg.errors == []


def test_a_points_map_popup_open_during_a_demotion_is_closed_and_emptied(browser, hub):
    hub.keep("knox_box", "dispatcher")
    hub.cad.preplan.create({"where": ADDRESS, "kind": "knox_box", "label": "Key box one", "lat": lat_of(104) + 0.00012,
                            "lon": LON, "operator": "JD"})
    pg = signed(browser, hub, JORDAN, height=1500)
    pg.evaluate("localStorage.setItem('sizeup.preplanLayer', '1')")
    open_call(pg, hub)                                     # its map is close enough in for the layer
    pg.wait_for_selector("#d-map canvas")
    pg.wait_for_timeout(5000)
    r = pg.locator("#d-map canvas").first.bounding_box()
    for dy in range(0, -200, -5):                          # up from the call's mark to the point's icon
        pg.mouse.click(r["x"] + r["width"] / 2, r["y"] + r["height"] / 2 + dy)
        pg.wait_for_timeout(60)
        if pg.locator(".ml-info >> text=Key box one").count():
            break
    pg.wait_for_selector(".ml-info >> text=Key box one")
    post(hub.cad, "users", action="edit", id=hub.ids["Jordan"], role="viewer")
    pg.wait_for_selector(".ml-info >> text=Key box one", state="detached", timeout=4000)
    assert "Key box one" not in everywhere(pg) and pg.errors == []


def test_a_note_category_kept_from_them_leaves_an_open_look_up(browser, hub):
    hub.cad.premise.create({"where": ADDRESS, "category": "medical", "text": "Oxygen upstairs", "priority": 2, "operator": "JD"})
    pg = signed(browser, hub, JORDAN, height=1500)
    on_page(pg, hub)
    pg.wait_for_selector("#si-note-rows >> text=Oxygen upstairs")
    pg.wait_for_timeout(1500)
    post(hub.cad, "premise_visibility", action="set", key="medical", value="admin")
    pg.wait_for_selector("#si-note-rows >> text=Oxygen upstairs", state="detached", timeout=5000)
    assert "Oxygen upstairs" not in everywhere(pg) and pg.errors == []


# ---- the reader: closed and open calls, a read that hangs, a hub that stays broken -----------------------------------

def two_calls(hub):
    """A closed call at 104 (its points are not in the push: read) and an open one at 100 (in the push: not read)."""
    closed = hub.cad.create({"type": "STRU", "address": ADDRESS, "lat": lat_of(104), "lon": LON, "operator": "JD"})
    other = hub.cad.create({"type": "STRU", "address": "100 Example Ave", "lat": lat_of(100), "lon": LON, "operator": "JD"})
    hub.cad.addrs.catch_up()
    cid, oid = ((x.get("incident") or x)["id"] for x in (closed, other))
    hub.cad.close(cid, {"disposition": "COMPLETE", "operator": "JD"})
    return cid, oid


@pytest.mark.parametrize("email", [JORDAN, VAL])
@pytest.mark.parametrize("kind", ["point", "document"])
def test_a_closed_call_opened_again_and_again_keeps_what_it_has(browser, hub, kind, email):
    closed, other = two_calls(hub)
    box, title = ("#d-preplan", "Front inlet") if kind == "point" else ("#d-docs", "Open plan")
    hub.point("fdc", title) if kind == "point" else hub.doc(title)
    pg = signed(browser, hub, email)
    pg.goto(hub.url + "/cad")
    pg.wait_for_selector(f"#q-pending li >> text={ADDRESS}")
    for n in range(5):
        pg.evaluate(f"selectIncident({closed})")
        pg.wait_for_selector(f"{box} >> text={title}", timeout=4000)
        pg.evaluate(f"selectIncident({other})")
        pg.wait_for_selector(f"{box} >> text={title}", state="detached", timeout=4000)
    assert pg.errors == []


@pytest.mark.parametrize("kind", ["point", "document"])
def test_a_read_that_hangs_holds_up_no_other_call(browser, hub, kind):
    closed, other = two_calls(hub)
    cad = hub.cad
    cad.preplan.create({"where": "100 Example Ave", "kind": "fdc", "label": "Other inlet", "lat": lat_of(100), "lon": LON,
                        "operator": "JD"})
    cad.preplan_docs.upload({"kind": "preplan", "title": "Other plan", "where": "100 Example Ave", "operator": "JD"}, png())
    # both closed, so that the points of each are read
    cad.close(other, {"disposition": "COMPLETE", "operator": "JD"})
    hub.point("fdc", "Front inlet")
    hub.doc("Open plan")
    pg = signed(browser, hub, JORDAN)
    path = "preplan?incident=" if kind == "point" else "preplan/docs?incident="
    held = []
    pg.route(lambda url: url.endswith(f"{path}{closed}"), lambda route: held.append(route))     # no answer, ever
    pg.goto(hub.url + "/cad")
    pg.wait_for_selector(f"#q-pending li >> text={ADDRESS}")
    pg.evaluate(f"selectIncident({closed})")
    until(pg, lambda: held)
    pg.evaluate(f"selectIncident({other})")
    box, title = ("#d-preplan", "Other inlet") if kind == "point" else ("#d-docs", "Other plan")
    pg.wait_for_selector(f"{box} >> text={title}", timeout=4000)
    assert pg.errors == []


def test_a_read_with_no_answer_is_given_up_and_asked_again(browser, hub):
    hub.doc("Open plan")
    pg = signed(browser, hub, JORDAN)
    held = []
    match = lambda url: "preplan/docs?incident=" in url
    pg.route(match, lambda route: held.append(route))
    pg.goto(hub.url + "/cad")
    pg.wait_for_selector(f"#q-pending li >> text={ADDRESS}")
    pg.evaluate("listReader.limitMs = 1500")
    pg.locator(f"#q-pending li >> text={ADDRESS}").first.click()
    until(pg, lambda: len(held) >= 2)
    pg.unroute(match)
    pg.wait_for_selector("#d-docs >> text=Open plan", timeout=20000)
    assert pg.errors == []


READER = r"""
const vm = require("vm"), fs = require("fs");
let now = 0, timers = [];
const ctx = { AbortController, Promise, console, document: { hidden: false }, Date: { now: () => now },
  setTimeout: (fn, ms) => { const t = { fn, at: now + ms }; timers.push(t); return t; },
  clearTimeout: (t) => { timers = timers.filter((x) => x !== t); } };
const src = fs.readFileSync(process.argv[2], "utf8");
vm.runInNewContext(src.slice(src.indexOf("function listReader"), src.indexOf("// drawn now (not in a view")), ctx);
const tick = () => new Promise((ok) => setImmediate(ok));
async function run(ms) {                                  // the clock forward, timers in order
  const end = now + ms;
  for (;;) {
    await tick();
    const t = timers.filter((x) => x.at <= end).sort((a, b) => a.at - b.at)[0];
    if (!t) break;
    timers = timers.filter((x) => x !== t);
    now = t.at;
    t.fn();
  }
  now = end;
}
(async () => {
  let shown = true;
  const at = [], out = {};
  const reader = vm.runInNewContext("listReader", ctx)(() => { at.push(now / 1000); return Promise.reject(new Error("no")); },
                                                       () => {}, () => shown);
  reader.ask({ key: "a", subject: "a" }, false);
  await run(400000);
  out.shown = at.slice();
  shown = false;
  await run(300000);
  out.away = at.length - out.shown.length;
  shown = true;
  reader.ask({ key: "a", subject: "a" }, true);            // drawn again: read at once
  await run(0);
  out.back = at.length - out.shown.length;
  // never answered: each given twice as long to, up to four times; an answer puts it back
  const make = vm.runInNewContext("listReader", ctx);
  let answer = false;
  const gone = [];
  const slow = make((w, signal) => {
    const from = now;
    signal.addEventListener("abort", () => gone.push((now - from) / 1000));
    return answer ? Promise.resolve(1) : new Promise(() => {});
  }, () => {});
  slow.ask({ key: "s", subject: "s" }, false);
  await run(200000);
  out.limits = gone.slice(0, 4);
  answer = true;
  await run(200000);
  answer = false;
  gone.length = 0;
  slow.ask({ key: "s2", subject: "s" }, true);
  await run(20000);
  out.after = gone[0];
  // asked in turns by two callers: no flood
  let n = 0;
  const two = make(() => { n++; return new Promise(() => {}); }, () => {});
  for (let i = 0; i < 1000; i++) { two.ask({ key: "a", subject: "a" }, false); two.ask({ key: "b", subject: "b" }, false); }
  out.turns = n;
  await run(250);                                        // one comes free: the newest asked for is read, not 5 s later
  out.next = n - out.turns;
  console.log(JSON.stringify(out));
})();
"""


@needs_node
def test_a_hub_that_stays_broken_is_asked_every_64_s_while_the_list_is_on_screen(tmp_path):
    import json
    import subprocess
    from tests.test_preplan import NODE
    h = tmp_path / "h.js"
    h.write_text(READER)
    out = json.loads(subprocess.run([NODE, str(h), str(STATIC / "ui.js")], capture_output=True, text=True, check=True,
                                    timeout=30).stdout)
    assert out["shown"] == [0, 2, 6, 14, 30, 62, 126, 190, 254, 318, 382]
    assert out["away"] == 0 and out["back"] == 1
    assert out["limits"] == [15, 30, 60, 60] and out["after"] == 15 and out["turns"] <= 20 and out["next"] == 1, out


def test_a_browser_in_another_zone_keeps_the_consoles_days_and_hours(browser, hub):
    pg = signed(browser, hub, JORDAN, timezone_id="Asia/Tokyo")
    assert pg.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone") == "Asia/Tokyo"
    out = pg.evaluate("""() => { const at = (t) => new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", hour: "2-digit",
        minute: "2-digit", hourCycle: "h23" }).format(new Date(t * 1000));
        const fall = 1793509200;                                     // the clocks go back on 2026-11-01
        return { week: SignalChart.timeTicks(fall - 4 * 86400, fall + 3 * 86400, 7).map(at),
                 day: SignalChart.timeTicks(fall - 12 * 3600, fall + 12 * 3600, 8).map(at), when: fmtRecv(fall - 3600) }; }""")
    assert len(out["week"]) == 7 and set(out["week"]) == {"00:00"}, out
    assert all(x.endswith(":00") and int(x[:2]) % 3 == 0 for x in out["day"]), out
    assert out["when"].startswith("11/01 00:00") and pg.errors == []


# ---- the large map, and how often anything is asked -------------------------------------------------------------------

def counted(pg):
    """The list reads from here on: (seconds, path) each."""
    seen = []
    pg.on("request", lambda r: seen.append((time.monotonic(), r.url.split("/api/cad/")[1]))
          if r.method == "GET" and re.search(r"/api/cad/(preplan|premise|incident/\d+/here)", r.url) and "/thumb" not in r.url else None)
    return seen


def most_in_5s(seen):
    """The most one list was asked in any 5 seconds: (how often, which)."""
    return max(((sum(1 for t, v in seen if v == u and t0 <= t < t0 + 5), u) for t0, u in seen), default=(0, ""))


def two_needing_reads(hub, how):
    if how == "restricted":
        hub.keep("knox_box", "dispatcher")
        hub.cad.create({"type": "STRU", "address": "100 Example Ave", "lat": lat_of(100), "lon": LON, "operator": "JD"})
        hub.cad.addrs.catch_up()
        ids = sorted(x["id"] for x in hub.cad.state()["incidents"])
        a, b = ids[0], ids[-1]
    else:
        a, b = two_calls(hub)
        hub.cad.close(b, {"disposition": "COMPLETE", "operator": "JD"})
    for n, where in ((104, ADDRESS), (100, "100 Example Ave")):
        hub.cad.preplan.create({"where": where, "kind": "fdc", "label": f"Inlet {n}", "lat": lat_of(n), "lon": LON,
                                "operator": "JD"})
    return a, b


def expand(pg):
    pg.wait_for_selector("#d-map canvas")
    pg.locator("#d-map button >> text=Expand").click()
    pg.wait_for_selector(".cm-big canvas")
    pg.wait_for_timeout(2500)


@pytest.mark.parametrize("how", ["restricted", "closed"])
@pytest.mark.parametrize("big", ["closed again", "open"])
def test_the_large_map_never_sets_two_calls_asking_in_turns(browser, hub, how, big):
    a, b = two_needing_reads(hub, how)
    pg = signed(browser, hub, JORDAN, height=1200)
    pg.goto(hub.url + "/cad")
    pg.wait_for_selector("#q-pending")
    pg.evaluate(f"selectIncident({a})")
    pg.wait_for_selector("#d-preplan >> text=Inlet")
    expand(pg)
    if big == "closed again":
        pg.keyboard.press("Escape")
        pg.wait_for_selector(".cm-big", state="hidden")
    seen = counted(pg)
    pg.evaluate(f"selectIncident({b})")
    pg.wait_for_timeout(5000)
    assert most_in_5s(seen)[0] <= 2 and len(seen) <= 8, (most_in_5s(seen), len(seen))
    assert "Inlet" in words(pg, "#d-preplan") and pg.errors == []


def test_no_list_is_asked_more_than_a_few_times_in_5_s_on_a_walk_round_the_console(browser, hub):
    a, b = two_needing_reads(hub, "restricted")
    hub.doc("Open plan")
    pg = signed(browser, hub, JORDAN, height=1200)
    pg.evaluate("localStorage.setItem('sizeup.preplanLayer', '1')")
    pg.goto(hub.url + "/cad")
    pg.wait_for_selector("#q-pending")
    seen = counted(pg)
    for iid in (a, b):
        pg.evaluate(f"selectIncident({iid})")
        expand(pg)
        pg.keyboard.press("Escape")
        pg.wait_for_selector(".cm-big", state="hidden")
    for where in (f"#search?where={ADDRESS.replace(' ', '+')}&tab=site", "#search", "#search?tab=hydrants",
                  "#search?where=100+Example+Ave&tab=site", "#radio", ""):
        pg.evaluate(f"location.hash = '{where}'")
        pg.wait_for_timeout(1000)
    pg.evaluate(f"selectIncident({a})")
    expand(pg)
    pg.evaluate(f"selectIncident({b})")                      # switched behind the large map
    pg.wait_for_timeout(6000)
    n, url = most_in_5s(seen)
    assert seen and n <= 6, (n, url, len(seen))             # (one for each screen that shows it)
    seen.clear()
    pg.wait_for_timeout(5000)
    assert len(seen) <= 2 and pg.errors == [], seen          # left alone: quiet


def test_a_read_that_always_takes_longer_than_the_limit_finishes(browser, hub, monkeypatch):
    real = hub.cad.preplan_docs.for_incident

    def slow(inc, may):
        time.sleep(1.6)
        return real(inc, may)
    monkeypatch.setattr(hub.cad.preplan_docs, "for_incident", slow)
    hub.doc("Open plan")
    pg = signed(browser, hub, JORDAN)
    pg.goto(hub.url + "/cad")
    pg.wait_for_selector(f"#q-pending li >> text={ADDRESS}")
    pg.evaluate("listReader.limitMs = 1000")
    pg.locator(f"#q-pending li >> text={ADDRESS}").first.click()
    pg.wait_for_selector("#d-docs >> text=Open plan", timeout=15000)
    assert pg.errors == []


def test_ten_calls_clicked_through_quickly_leave_the_last_ones_lists_there_at_once(browser, hub):
    hub.keep("knox_box", "dispatcher")                       # every call's points are read, as its documents are
    for i in range(9):
        hub.cad.create({"type": "STRU", "address": f"{200 + 2 * i} Example Ave", "lat": lat_of(104) + 0.01, "lon": LON,
                        "operator": "JD"})
    hub.cad.addrs.catch_up()
    hub.point("fdc", "Tenth inlet")
    hub.doc("Tenth plan")
    calls = hub.cad.state()["incidents"]
    tenth = next(x["id"] for x in calls if x["address"].startswith("104"))
    ids = [x["id"] for x in calls if x["id"] != tenth] + [tenth]
    assert len(ids) == 10
    pg = signed(browser, hub, JORDAN, height=1200)
    pg.goto(hub.url + "/cad")
    pg.wait_for_selector(f"#q-pending li >> text={ADDRESS}")
    for iid in ids[:-1]:
        pg.evaluate(f"selectIncident({iid})")
        pg.wait_for_timeout(300)
    pg.evaluate(f"selectIncident({tenth})")
    pg.wait_for_function("""() => document.querySelector('#d-docs').innerText.includes('Tenth plan')
        && document.querySelector('#d-preplan').innerText.includes('Tenth inlet')""", timeout=1500)
    assert pg.errors == []
