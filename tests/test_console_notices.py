"""Notices on the web console (#1349): their group under the calls, and each person's acknowledgement, stored as the
app's is (sizeup/responders.py). A real hub with Cloudflare Access (made-up keys); the page half runs in headless
Chromium and Firefox (skipped where Playwright isn't installed). Everything here is invented.

SIZEUP_SHOTS=<dir>: screenshots of an invented board."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from sizeup.cad.store import CadError
from tests.test_access import hub, jwks, keys  # noqa: F401 - fixtures
from tests.test_api_v1_reads import get, v1_for
from tests.test_cad import uid
from tests.test_console_responders import Console, browser, open_page  # noqa: F401 - browser: a fixture
from tests.test_hydrants import DLAT, LAT0, LON0, fake_gis, wire
from tests.test_notif_hydrants import OOS_RULE, rules
from tests.test_roles import CASEY, DEE, JORDAN, VAL

SHOTS = os.environ.get("SIZEUP_SHOTS")


class Site(Console):
    def notice(self, address="200 Example Ave", **kw):
        return self.cad.create({"type": "NOTIF", "address": address, "operator": "JD", **kw})["id"]

    def ack(self, iid, email=VAL, body=None):
        h = {"Content-Type": "application/json", **(self.headers(email) if email else {})}
        req = urllib.request.Request(f"{self.hub.url}/api/cad/notice/{iid}/acknowledge",
                                     data=json.dumps(body or {}).encode(), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as e:
            raw = e.read()
            return e.code, json.loads(raw) if raw.startswith(b"{") else raw

    def app_ack(self, iid, who="Val"):
        self.seq += 1
        return self.r.acknowledge(self.ids[who], f"phone-{who}", iid, {"seq": self.seq, "age_s": 0},
                                  self.cad.store.notice(iid))

    def acks(self, iid):
        return [a["name"] for a in self.cad.state()["notice_acks"].get(str(iid), [])]


@pytest.fixture
def site(keys, hub, tmp_path):  # noqa: F811
    return Site(keys, hub, tmp_path)


def only_reader(site, monkeypatch):
    """Nothing but this test writes the CAD or reads its state, so "the same object" means "not made again":
    - the hub's ticker: its first pass, 5 s after the start, writes once (auto-release's start time), and the state
      is made again. A slow machine's test gets that far.
    - the hub's push thread reads the state every second: a build of its own landing between two reads here replaces
      the cached one (same rows, new object).
    - the minute turning makes it again too."""
    site.cad.sources.stop(10.0)
    push = site.hub.server.cad_broadcaster
    monkeypatch.setattr(push, "state_fn", lambda: {})
    with push._building:          # a build already under way has finished
        pass
    now = site.cad.clock()
    monkeypatch.setattr(site.cad, "clock", lambda: now)


# -- the route and the state --------------------------------------------------------------------------------------

def test_the_signed_in_persons_own_and_the_phones_see_it_at_once(site):
    a = site.notice()
    assert site.cad.state()["notice_acks"] == {}
    rev = site.r.ack_rev
    code, out = site.ack(a, VAL, {"person": site.ids["Jordan"], "operator": "Jordan"})       # a body names nobody
    assert code == 200 and out["result"] == "applied"
    assert site.r.ack_rev == rev + 1                                     # what moves the apps' list and their stream
    assert [x["person"]["id"] for x in site.r.acknowledged([a])[a]] == [site.ids["Val"]]
    (got,) = site.cad.state()["notice_acks"][str(a)]
    assert got == {"person": site.ids["Val"], "name": "Val", "callsign": got["callsign"], "at": out["at"]}
    listed = next(i for i in get(v1_for(site.cad), "/api/v1/incidents")[1]["items"] if i["id"] == str(a))
    assert [x["person"]["id"] for x in listed["acknowledged"]] == [site.ids["Val"]]           # what the phones list
    assert site.ack(a)[1]["result"] == "unchanged" and site.acks(a) == ["Val"]
    assert site.read(VAL, "/api/cad/whoami")["person"] == site.ids["Val"]


def test_the_phones_acknowledgement_is_in_the_console_state(site, monkeypatch):
    only_reader(site, monkeypatch)
    a = site.notice()
    first = site.cad.state()["notice_acks"]
    assert site.cad.state()["notice_acks"] is first                      # unchanged: the same object, not made again
    rev = site.cad.store.rev
    site.app_ack(a, "Jordan")
    assert site.cad.store.rev == rev and site.acks(a) == ["Jordan"]      # no CAD write, and it is there


def test_who_may_and_what_may_be_acknowledged(site):
    a, call = site.notice(), site.call()
    assert site.ack(a, CASEY)[0] == 200                                  # any signed-in, active person
    assert site.ack(a, DEE)[0] == 403                                    # deactivated
    assert site.ack(a, None)[0] == 401
    code, out = site.ack(call)
    assert code == 409 and "notice" in out["error"]
    assert site.ack(999999)[0] == 404
    assert site.acks(call) == []


def test_an_emergency_and_back_keeps_the_earlier_ones(site):
    a = site.notice()
    site.ack(a)
    with site.cad.store.tx() as db:
        db.execute("UPDATE incidents SET emergency = 1 WHERE id = ?", (a,))
    st = site.cad.state()
    assert not next(i for i in st["incidents"] if i["id"] == a)["notice"] and st["notice_acks"] == {}
    with site.cad.store.tx() as db:
        db.execute("UPDATE incidents SET emergency = 0 WHERE id = ?", (a,))
    assert site.acks(a) == ["Val"]


def test_the_state_is_made_again_for_a_changed_rule_or_person_with_no_new_acknowledgement(site):
    a = site.notice()
    site.ack(a)
    rev, first = site.r.ack_rev, site.cad.state()["notice_acks"]
    assert [x["name"] for x in first[str(a)]] == ["Val"]

    def users(**body):
        site.cad.settings.post("users", {"action": "edit", "id": int(site.ids["Val"]), "operator": "Casey", **body})

    users(name="Valerie")
    assert site.acks(a) == ["Valerie"]
    users(active=False)
    assert site.acks(a) == []
    users(active=True)
    site.cad.settings.post("event_notice", {"action": "set", "key": "NOTIF", "value": "call", "operator": "Casey"})
    assert site.cad.state()["notice_acks"] == {}
    site.cad.settings.post("event_notice", {"action": "reset", "key": "NOTIF", "operator": "Casey"})
    assert site.acks(a) == ["Valerie"] and site.r.ack_rev == rev


def test_without_the_feature_no_acks_and_no_route(keys, hub, tmp_path):  # noqa: F811
    site = Site(keys, hub, tmp_path, feature=False)
    a = site.notice()
    assert "notice_acks" not in site.cad.state()
    assert site.ack(a)[0] == 404
    assert "person" not in site.read(VAL, "/api/cad/whoami")


# -- the page -----------------------------------------------------------------------------------------------------

NEW, FOLDED = "#q-notice-new > li.qi", "#q-notices > li.qi"


def board(site):
    """One call, one notice nobody here has acknowledged and two this person has."""
    call = site.call("412 Sample Road")
    old = [site.notice("9 Example Lane"), site.notice("77 Sample Road")]
    new = site.notice("200 Example Ave")
    for iid in old:
        site.app_ack(iid, "Jordan")
    site.app_ack(old[0], "Val")
    return call, old, new


def keys_of(pg, sel):
    return [int(x) for x in pg.eval_on_selector_all(sel, "(n) => n.map((e) => e.dataset.key)")]


def shot(pg, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def test_a_new_notice_is_a_row_under_the_calls_and_folds_when_acknowledged(browser, site):  # noqa: F811
    call, old, new = board(site)
    pg = open_page(browser, site)                                        # Jordan
    pg.wait_for_selector(NEW)
    assert keys_of(pg, NEW) == [new] and pg.inner_text("#q-notice-n") == "· 2 acknowledged"
    assert not pg.is_visible("#q-notices")
    below = pg.locator(f"#q-pending li[data-key='{call}']").bounding_box()
    assert below["y"] + below["height"] < pg.locator("#q-notice-sec").bounding_box()["y"]
    shot(pg, f"{browser.browser_type.name}-1-new-folded")
    pg.click("#q-notice-toggle")
    pg.wait_for_selector(FOLDED)
    assert sorted(keys_of(pg, FOLDED)) == sorted(old) and pg.locator(f"#q-notices .q-ack").count() == 0
    shot(pg, f"{browser.browser_type.name}-2-new-unfolded")
    pg.reload()                                                          # as it was left
    pg.wait_for_selector(FOLDED)
    pg.click("#q-notice-toggle")
    assert not pg.is_visible("#q-notices")
    pg.focus(f"{NEW} .q-ack")                                            # by keyboard
    pg.keyboard.press("Enter")
    pg.wait_for_function("document.querySelector('#q-notice-n').textContent === '· 3'")
    assert pg.locator(NEW).count() == 0 and site.acks(new) == ["Jordan"]
    assert pg.evaluate("document.activeElement.id") == "q-notice-toggle"
    assert pg.evaluate("cad.sel") is None                                # the button, not the row under it
    shot(pg, f"{browser.browser_type.name}-3-all-folded")
    pg.keyboard.press("Enter")                                           # the line unfolds; a notice opens
    pg.click(f"#q-notices li[data-key='{old[0]}']")
    pg.wait_for_selector("#d-acks:visible .d-ack")
    text = pg.inner_text("#d-acks")
    assert "Jordan" in text and "Val" in text, text
    shot(pg, f"{browser.browser_type.name}-4-opened")
    pg.click(f"#q-pending li[data-key='{call}']")
    pg.wait_for_selector("#d-acks", state="hidden")
    assert pg.errors == []
    pg.context.close()


def test_it_is_live_and_an_emergency_is_a_call_at_once(browser, site):  # noqa: F811
    a = site.notice()
    pg = open_page(browser, site, VAL)
    pg.wait_for_selector(NEW)
    assert not pg.is_visible("#q-notice-n") or pg.inner_text("#q-notice-n") == ""
    assert pg.is_disabled("#q-notice-toggle")
    site.app_ack(a, "Val")                                               # on the phone: folded at the desk
    pg.wait_for_function("document.querySelector('#q-notice-n').textContent === '· 1'")
    assert pg.locator(NEW).count() == 0
    with site.cad.store.tx() as db:
        db.execute("UPDATE incidents SET emergency = 1 WHERE id = ?", (a,))
    pg.wait_for_selector(f"#q-pending li[data-key='{a}']")
    assert not pg.is_visible("#q-notice-sec")
    assert pg.errors == []
    pg.context.close()


def test_the_wall_board_has_the_line_and_no_button(browser, site):  # noqa: F811
    board(site)
    pg = open_page(browser, site, path="/monitor")
    pg.wait_for_selector("#ov-notices:visible")
    assert pg.inner_text("#ov-notices").lower() == "notices · 3"
    assert not pg.is_visible(".q-ack") and pg.locator("#ov-cards .ov-card").count() == 1
    shot(pg, f"{browser.browser_type.name}-5-wall-board")
    assert pg.errors == []
    pg.context.close()


def test_phone_width(browser, site):  # noqa: F811
    board(site)
    pg = open_page(browser, site, width=390, height=844)
    pg.wait_for_selector(f"{NEW} .q-ack")
    pg.click("#q-notice-toggle")
    pg.wait_for_selector(FOLDED)
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    pg.locator("#q-notice-sec").scroll_into_view_if_needed()
    shot(pg, f"{browser.browser_type.name}-6-phone")
    assert pg.errors == []
    pg.context.close()


def test_without_the_feature_all_folded_and_no_button(browser, keys, hub, tmp_path):  # noqa: F811
    site = Site(keys, hub, tmp_path, feature=False)
    site.notice()
    pg = open_page(browser, site)
    pg.wait_for_function("document.querySelector('#q-notice-n').textContent === '· 1'")
    pg.click("#q-notice-toggle")
    pg.wait_for_selector(FOLDED)
    assert pg.locator(".q-ack").count() == 0 and not pg.is_visible("#q-notice-new")
    assert pg.errors == []
    pg.context.close()


def test_the_opened_notice_has_the_button_until_this_person_has_acknowledged(browser, site):  # noqa: F811
    a = site.notice()
    pg = open_page(browser, site)
    pg.click(f"{NEW}[data-key='{a}']")
    pg.wait_for_selector("#d-acks .q-ack")
    assert "None" in pg.inner_text("#d-acks")
    site.app_ack(a, "Val")                                               # someone else's: the button stays
    pg.wait_for_selector("#d-acks .d-ack")
    assert pg.is_visible("#d-acks .q-ack")
    shot(pg, f"{browser.browser_type.name}-7-card-button")
    pg.evaluate("LiveConn.up = () => {}; LiveConn.down(0, false)")       # the connection down: held, as the row's is
    pg.wait_for_function("[...document.querySelectorAll('.q-ack')].every((b) => b.hasAttribute('data-conn-off'))")
    assert pg.locator(".q-ack").count() == 2
    pg.reload()
    pg.wait_for_selector(f"{NEW}[data-key='{a}']")
    pg.click(f"{NEW}[data-key='{a}']")
    pg.focus("#d-acks .q-ack")
    pg.keyboard.press("Enter")
    pg.wait_for_function("!document.querySelector('.q-ack')")
    assert site.acks(a) == ["Val", "Jordan"] and pg.evaluate("document.activeElement.id") == "d-edit"
    assert "Jordan" in pg.inner_text("#d-acks")
    assert pg.errors == []
    pg.context.close()


def test_hydrants_waiting_to_be_applied_stay_in_sight_on_the_head(browser, site):  # noqa: F811
    wire(site.cad, fake_gis())
    rules(site.cad, OOS_RULE)
    old = site.notice("9 Example Lane")
    water = site.notice("10 Sample St", lat=LAT0 + 0.5 * DLAT, lon=LON0, remarks="HYD 9001, 9002, 9099 OOS")
    new = site.notice("200 Example Ave")
    for iid in (old, water):
        site.app_ack(iid, "Jordan")
    pg = open_page(browser, site)
    pg.wait_for_selector(f"{NEW}[data-key='{new}']")
    head = "· 2 acknowledged · 3 hydrants OOS proposed"
    pg.wait_for_function("(t) => document.querySelector('#q-notice-n').textContent === t", arg=head)
    assert pg.get_attribute("#q-notice-toggle", "title") == "Open the notice to apply"
    assert pg.evaluate("(() => { const n = document.querySelector('#q-notice-n'); return n.scrollWidth <= n.clientWidth + 1; })()")
    shot(pg, f"{browser.browser_type.name}-8-head-hydrants")
    pg.click("#q-notice-toggle")                                         # the number is the card's own line's
    assert "3 hydrants OOS proposed" in pg.inner_text(f"#q-notices li[data-key='{water}'] .nf-line")
    pg.click(f"{NEW} .q-ack")                                            # nothing new: the plain number
    pg.wait_for_function("document.querySelector('#q-notice-n').textContent.startsWith('· 3 · 3 hydrants')")
    assert pg.errors == []
    pg.context.close()


# -- review: nothing that wants a person folds away, and nothing unseen does ---------------------------------------

def test_an_acknowledged_notice_with_something_going_on_stays_a_row_with_no_button(browser, site, monkeypatch):  # noqa: F811
    monkeypatch.setattr(site.cad.store, "expire_until", lambda *a, **k: [])     # (held open past its Until)
    staffed, talked, late, quiet = (site.notice(f"{n} Example Ave") for n in (1, 2, 3, 4))
    for iid in (staffed, talked, late, quiet):
        site.app_ack(iid, "Jordan")
    site.cad.attach(staffed, {"unit_ids": [uid(site.cad, "E60")], "operator": "JD"})
    site.cad.settings.post("reminders", {"action": "set", "key": "until_on", "value": True, "operator": "KM"})
    with site.cad.store.tx() as db:
        db.execute("UPDATE incidents SET until_at = ? WHERE id = ?", (site.cad.clock() - 120, late))
    pg = open_page(browser, site)
    pg.wait_for_selector(f"{NEW}[data-key='{staffed}']")
    pg.wait_for_selector(f"{NEW}[data-key='{late}'][data-rem='until']")                      # its reminder is due
    pg.evaluate("""(id) => { const real = callLive;                  // someone talking on this one
        callLive = (o) => (o && o.id === id ? [{ key: "t", channel: "ch", ended: false }] : real(o)); }""", talked)
    pg.wait_for_selector(f"{NEW}[data-key='{talked}']")
    assert sorted(keys_of(pg, NEW)) == sorted([staffed, talked, late]) and pg.locator(".q-ack").count() == 0
    assert pg.inner_text("#q-notice-n") == "· 1 acknowledged"
    assert pg.errors == []
    pg.context.close()


def test_a_read_that_fails_serves_the_last_answer_else_none_and_is_logged_once(site, monkeypatch):
    a = site.notice()
    site.ack(a)
    said = []
    monkeypatch.setattr(site.cad, "log", said.append)
    real = site.r.acknowledged

    def broken(iids):
        raise OSError("disk")

    good = site.cad.state()["notice_acks"]
    monkeypatch.setattr(site.r, "acknowledged", broken)
    site.r.ack_rev += 1                                                  # so it has to read again
    assert site.cad.state()["notice_acks"] == good and site.cad.state()["notice_acks"] == good
    assert len([x for x in said if "acknowledgements" in x]) == 1
    monkeypatch.setattr(site.r, "acknowledged", real)
    assert site.acks(a) == ["Val"] and len([x for x in said if "acknowledgements" in x]) == 2     # ... and that it's back
    monkeypatch.setattr(site.r, "acknowledged", broken)                  # a hub that never read them
    site.cad._acks_good = None
    site.r.ack_rev += 1
    assert site.cad.state()["notice_acks"] is None                       # not the same as a hub that keeps none


@pytest.mark.parametrize("fault", ["hub", "whoami"])
def test_when_who_has_seen_what_cannot_be_told_nothing_folds_away(browser, site, monkeypatch, fault):  # noqa: F811
    a, b = site.notice(), site.notice("9 Example Lane")
    site.app_ack(a, "Jordan")
    if fault == "hub":
        def broken(iids):
            # never read them, as far as this test goes: forgotten at every failed read, as a push's read begun before
            # the fault can still end after it and leave its answer as the last good one (then rightly served)
            site.cad._acks_good = None
            raise OSError("disk")
        monkeypatch.setattr(site.r, "acknowledged", broken)
        site.r.ack_rev += 1
    else:
        monkeypatch.setattr(site.cad.settings, "whoami", lambda email: (_ for _ in ()).throw(CadError("no")))
    ctx = browser.new_context(viewport={"width": 1600, "height": 1000}, extra_http_headers=site.headers(JORDAN))
    pg = ctx.new_page()
    pg.set_default_timeout(20000)
    pg.route(lambda url: not url.startswith(site.hub.url), lambda route: route.abort())
    pg.goto(site.hub.url + "/cad")
    # both shown in full, no button: the first draw can be from a state published before, or from before the page
    # learnt that who it is cannot be had
    pg.wait_for_function("([sel, want]) => String([...document.querySelectorAll(sel)].map((e) => +e.dataset.key).sort("
                         "(x, y) => x - y)) === want && !document.querySelector('.q-ack')",
                         arg=[NEW, f"{min(a, b)},{max(a, b)}"])
    assert not pg.is_visible("#q-notice-n") or pg.inner_text("#q-notice-n") == ""
    ctx.close()


def test_the_keyboard_stays_where_it_was(browser, site):  # noqa: F811
    a, b = site.notice(), site.notice("9 Example Lane")
    pg = open_page(browser, site)
    button = f"{NEW}[data-key='{a}'] .q-ack"
    pg.focus(button)
    site.cad.note(a, {"text": "Invented note", "operator": "JD"})        # the row is drawn again
    pg.wait_for_function("(s) => document.querySelector(s).textContent.includes('Invented note')",
                         arg=f"{NEW}[data-key='{a}']")
    assert pg.evaluate("(s) => document.activeElement === document.querySelector(s)", button)
    with site.cad.store.tx() as db:
        db.execute("UPDATE incidents SET emergency = 1 WHERE id = ?", (a,))
    pg.wait_for_selector(f"#q-pending li[data-key='{a}']")
    assert pg.evaluate("document.activeElement.closest('#q-pending li')?.dataset.key") == str(a)
    pg.focus(f"{NEW}[data-key='{b}'] .q-ack")
    site.app_ack(b, "Jordan")                                            # this person, on the phone
    pg.wait_for_function("document.querySelector('#q-notice-n').textContent === '· 1'")
    assert pg.evaluate("document.activeElement.id") == "q-notice-toggle"
    assert pg.errors == []
    pg.context.close()


def test_the_card_keeps_the_keyboard_when_it_becomes_a_call(browser, site):  # noqa: F811
    a = site.notice()
    pg = open_page(browser, site)
    pg.click(f"{NEW}[data-key='{a}']")
    pg.focus("#d-acks .q-ack")
    with site.cad.store.tx() as db:
        db.execute("UPDATE incidents SET emergency = 1 WHERE id = ?", (a,))
    pg.wait_for_selector(f"#q-pending li[data-key='{a}']")
    pg.wait_for_selector("#d-acks", state="hidden")
    assert pg.evaluate("document.activeElement.closest('#q-pending li')?.dataset.key") == str(a)
    assert pg.errors == []
    pg.context.close()


def test_no_acknowledged_none_on_a_card_that_is_not_open_and_the_button_names_the_event(browser, site):  # noqa: F811
    unseen, seen, live = site.notice(), site.notice("9 Example Lane"), site.notice("77 Sample Road")
    site.app_ack(seen, "Val")
    done = next(x["code"] for x in site.cad.store.lists.dispositions)
    for iid in (unseen, seen):
        site.cad.close(iid, {"disposition": done, "operator": "JD"})
    pg = open_page(browser, site)
    number = site.cad.store.incident(live)["number"]
    assert pg.get_attribute(f"{NEW}[data-key='{live}'] .q-ack", "aria-label") == f"Acknowledge {number}"
    pg.evaluate("(id) => selectIncident(id)", unseen)
    pg.wait_for_selector("#d-reopen")
    assert not pg.is_visible("#d-acks")
    pg.evaluate("(id) => selectIncident(id)", seen)
    pg.wait_for_selector("#d-acks .d-ack")
    assert pg.locator("#d-acks .q-ack").count() == 0
    with site.cad.store.tx() as db:                                      # queued, as a page is
        db.execute("UPDATE incidents SET status = 'queued' WHERE id = ?", (live,))
    pg.evaluate("(id) => selectIncident(id)", live)
    pg.wait_for_selector("#d-dismiss")
    assert not pg.is_visible("#d-acks")
    assert pg.errors == []
    pg.context.close()


def test_the_wall_boards_line_says_the_hydrants_held_and_proposed(browser, site):  # noqa: F811
    wire(site.cad, fake_gis())
    rules(site.cad, OOS_RULE)
    held = site.notice("10 Sample St", lat=LAT0 + 0.5 * DLAT, lon=LON0, remarks="HYD 9001, 9002 OOS")
    site.cad.notif.apply(held, {"operator": "Casey"})
    site.notice("9 Example Lane", lat=LAT0 + 0.5 * DLAT, lon=LON0, remarks="HYD 9003 OOS")
    pg = open_page(browser, site, path="/monitor")
    pg.wait_for_selector("#ov-notices:visible")
    pg.wait_for_function("document.querySelector('#ov-notices').textContent === "
                         "'Notices · 2 · 2 hydrants OOS · 1 hydrant OOS proposed'")
    shot(pg, f"{browser.browser_type.name}-9-wall-board-hydrants")
    assert pg.errors == []
    pg.context.close()


# -- calls and notices together (with "A service water call is a call") ------------------------------------------------

def everywhere(pg, iid):
    """The queue's lists a card of this event is in."""
    return pg.evaluate("(id) => [...document.querySelectorAll(`.queue .q > li.qi[data-key='${id}']`)].map((n) => n.parentElement.id)", iid)


def test_a_service_water_call_is_a_call_beside_a_notice(browser, site):  # noqa: F811
    water = site.call("5 Sample Road", type="SERVICE", subtype="WATER", emergency=False)
    note = site.notice()
    pg = open_page(browser, site)
    pg.wait_for_selector(f"{NEW}[data-key='{note}']")
    assert everywhere(pg, water) == ["q-pending"] and everywhere(pg, note) == ["q-notice-new"]
    assert "Non-emergency" in pg.inner_text(f"#q-pending li[data-key='{water}']")
    assert pg.locator("#q-nonemerg, #ov-nonemerg").count() == 0 and "Non-emerg " not in pg.inner_text("#ov-counts")
    assert "Pending 1" in pg.inner_text("#ov-counts")
    board_page = open_page(browser, site, path="/monitor")
    board_page.wait_for_selector("#ov-notices:visible")
    assert board_page.locator("#ov-cards .ov-card").count() == 1 and "5 Sample Road" in board_page.inner_text("#ov-cards")
    assert board_page.inner_text("#ov-notices").lower() == "notices · 1"
    assert pg.errors == board_page.errors == []
    pg.context.close()
    board_page.context.close()


def test_a_notice_made_a_call_and_back_with_the_page_open_is_in_one_place(browser, site):  # noqa: F811
    a = site.notice()
    site.app_ack(a, "Jordan")
    pg = open_page(browser, site)
    board_page = open_page(browser, site, path="/monitor")
    pg.wait_for_function("document.querySelector('#q-notice-n').textContent === '· 1'")

    def rule(value):
        site.cad.settings.post("event_notice", {"action": "set", "key": "NOTIF", "value": value, "operator": "Casey"})

    rule("call")
    pg.wait_for_selector(f"#q-pending li[data-key='{a}']")
    board_page.wait_for_selector("#ov-cards .ov-card")
    assert everywhere(pg, a) == ["q-pending"] and not pg.is_visible("#q-notice-sec")
    assert not board_page.is_visible("#ov-notices")
    rule("notice")
    pg.wait_for_function("document.querySelector('#q-notice-n').textContent === '· 1'")
    board_page.wait_for_selector("#ov-notices:visible")
    assert everywhere(pg, a) == ["q-notices"] and board_page.locator("#ov-cards .ov-card").count() == 0
    assert pg.errors == board_page.errors == []
    pg.context.close()
    board_page.context.close()


def test_a_notice_with_an_emergency_page_on_it_is_a_call(browser, site):  # noqa: F811
    a, b = site.notice(), site.notice("9 Example Lane")
    with site.cad.store.tx() as db:
        site.cad.store.page_emergency(db, a, "STRU", "", site.cad.clock())
    pg = open_page(browser, site)
    pg.wait_for_selector(f"{NEW}[data-key='{b}']")
    assert everywhere(pg, a) == ["q-pending"] and everywhere(pg, b) == ["q-notice-new"]
    board_page = open_page(browser, site, path="/monitor")
    board_page.wait_for_selector("#ov-notices:visible")
    assert board_page.locator("#ov-cards .ov-card").count() == 1
    assert board_page.inner_text("#ov-notices").lower() == "notices · 1"
    assert pg.errors == board_page.errors == []
    pg.context.close()
    board_page.context.close()


def test_the_keyboard_and_a_link_reach_rows_in_every_group(browser, site):  # noqa: F811
    pending = site.call()
    water = site.call("5 Sample Road", type="SERVICE", subtype="WATER", emergency=False)
    active = site.call("7 Sample Road", type="SERVICE", subtype="WATER", emergency=False)
    site.cad.attach(active, {"unit_ids": [uid(site.cad, "E60")], "operator": "JD"})
    seen, new = site.notice("9 Example Lane"), site.notice()
    site.app_ack(seen, "Jordan")
    pg = open_page(browser, site)
    pg.wait_for_selector(f"{NEW}[data-key='{new}']")
    pg.click("#q-notice-toggle")
    pg.wait_for_selector(f"#q-notices li[data-key='{seen}']")
    for want in (pending, water, active, new, seen):                     # J: down the queue, through every group
        pg.keyboard.press("j")
        pg.wait_for_function("(id) => cad.sel === id && document.activeElement.dataset.key === String(id)", arg=want)
    pg.keyboard.press("k")
    pg.wait_for_function("(id) => cad.sel === id", arg=new)
    for want in (water, seen):                                           # Enter on a row; and a link to one, read only
        pg.focus(f".queue li.qi[data-key='{want}']")
        pg.keyboard.press("Enter")
        pg.wait_for_function("(id) => cad.sel === id", arg=want)
        number = site.cad.store.incident(want)["number"]
        pg.evaluate("(id) => { location.hash = `#peek/${id}`; }", want)
        pg.wait_for_function("(n) => [...document.querySelectorAll('[role=dialog]')].some((d) => d.textContent.includes(n))",
                             arg=number)
        pg.keyboard.press("Escape")
        pg.evaluate("history.replaceState(null, '', '/cad')")
    assert pg.errors == []
    pg.context.close()


@pytest.mark.parametrize("size", [(1600, 1000), (390, 844)])
def test_pictures_of_one_of_each(browser, site, size):  # noqa: F811
    site.call()
    site.call("5 Sample Road", type="SERVICE", subtype="WATER", emergency=False)
    old = [site.notice("9 Example Lane"), site.notice("77 Sample Road")]
    new = site.notice()
    for iid in old:
        site.app_ack(iid, "Jordan")
    pg = open_page(browser, site, width=size[0], height=size[1])
    pg.wait_for_selector(f"{NEW}[data-key='{new}']")
    name = "phone" if size[0] < 500 else "queue"
    shot(pg, f"final-{browser.browser_type.name}-{name}")
    pg.click("#q-notice-toggle")
    pg.wait_for_selector(FOLDED)
    assert len(keys_of(pg, "#q-pending > li.qi")) == 2 and len(keys_of(pg, FOLDED)) == 2
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    pg.locator("#q-notice-sec").scroll_into_view_if_needed()
    shot(pg, f"final-{browser.browser_type.name}-{name}-unfolded")
    pg.context.close()
    if size[0] > 500:
        board_page = open_page(browser, site, path="/monitor")
        board_page.wait_for_selector("#ov-notices:visible")
        assert board_page.locator("#ov-cards .ov-card").count() == 2
        shot(board_page, f"final-{browser.browser_type.name}-wall-board")
        board_page.context.close()
