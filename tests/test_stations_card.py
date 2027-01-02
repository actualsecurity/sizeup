"""Settings > Station > Stations in a browser (sizeup/web/static/stations.js): an admin adds a station and sees its token
once with Copy buttons, Done forgets it, Rotate and Revoke ask first, and nothing of a token is left on the page or in
storage afterwards. Playwright + Chromium; skipped without them. Every id and name is made up.

SIZEUP_SHOTS=<dir> also saves screenshots there (the PR's)."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from sizeup.cad.api import CadApi
from sizeup.cloud.access import Identity
from sizeup.cloud.hubstore import MonitorDb
from sizeup.cloud.stations import META_LEGACY, StationRegistry
from sizeup.web.server import WebServer
from tests.test_cad import make_cad
from tests.test_roles import CASEY, JORDAN, people
from tests.test_station_rename import old_rename

SHOTS = os.environ.get("SIZEUP_SHOTS", "")


class Access:
    def identify(self, headers):
        e = headers.get("X-Test-User")
        return Identity(email=e) if e else None


def _row(channel, name, best, why, unit="dB", **stations):
    def got(h, m, b, diff):
        return {"heard": h, "missed": m, "missed_pct": round(100 * m / (h + m)), "unsure": 2, "compared": h - 3,
                "better_pct": b, "worse_pct": 100 - b, "same_pct": 0, "score": 20.0, "diff": diff, "later_s": 0.1,
                "start_s": 0.0, "r": 0.9}
    return {"channel": channel, "name": name, "unit": unit, "best": best, "why": why, "only": None, "stations": [
        {"station": s.replace("_", "-"), "primary": s == "st_hq", "running": True, "clock": "", "day": got(*v), "week": got(*v)}
        for s, v in stations.items()]}


HEARD = {"on": True, "at": 1_800_000_000.0, "stations": ["st-hq", "st-north"], "rows": [       # (all invented)
    _row("fm:Paging 1", "Paging 1", None, "about the same: 0.4 dB apart, 31 transmissions", st_hq=(31, 0, 42, -0.5),
         st_north=(31, 0, 48, 0.5)),
    _row("fm:Fireground 1", "Fireground 1", "st-north", "6.5 dB ahead, 212 transmissions, st-hq missed 41",
         st_hq=(171, 41, 12, -6.5), st_north=(209, 3, 81, 6.5)),
    _row("p25:countynet:4101", "Fire Dispatch 1", "st-hq", "1.5 errors/s ahead, 402 transmissions", unit="errors/s",
         st_hq=(402, 2, 71, 1.5), st_north=(380, 24, 14, -1.5)),
    _row("airband:Tower", "Tower", None, "only st-hq has it", st_hq=(88, 0, 0, None)),
]}


def _carry(unit, name, choice="", station="st-hq", since=None, why="", moves=(), **states):
    return {"unit": unit, "name": name, "choice": choice, "failover": True, "station": station, "since": since, "why": why,
            "kept": 0, "states": {k.replace("_", "-"): list(v) for k, v in states.items()}, "moves": list(moves)}


CARRIERS = {"on": True, "at": 1_800_000_000.0, "stations": ["st-hq", "st-north"], "rows": [
    _carry("fm:Fireground 1", "Fireground 1", "st-north", "st-north", 1_799_990_000.0, "set by an admin",
           [{"at": 1_799_990_000.0, "from": "st-hq", "to": "st-north", "why": "set by an admin"}],
           st_hq=(True, ""), st_north=(True, "")),
    _carry("fm:Paging 1", "Paging 1", "auto", "st-north", 1_799_996_000.0, "SDR gone",
           [{"at": 1_799_996_000.0, "from": "st-hq", "to": "st-north", "why": "SDR gone"}],
           st_hq=(False, "SDR gone"), st_north=(True, "")),
    _carry("p25:countynet", "County P25"),
]}


@pytest.fixture
def site(tmp_path):
    cad = make_cad(tmp_path)
    people(cad)
    reg = StationRegistry(MonitorDb(tmp_path / "hub.sqlite"), log=lambda m: None)
    reg.mdb.put(META_LEGACY, "st-hq")                  # the hub's station, as recorded
    cad.stations = reg
    from sizeup.cloud.sttworkers import WorkerRegistry
    cad.stt_workers = WorkerRegistry(reg.mdb, log=lambda m: None)    # (each station's whisper in the STT pool, #639)
    cad.cloud = lambda: {"role": "hub", "state": "ok", "word": "", "detail": "connected"}
    health = type("Health", (), {"copies": lambda self: HEARD, "carriers": lambda self: self.taken, "taken": {"on": False, "stations": [], "rows": []}})()     # (the station health, its one route)
    ws = WebServer("127.0.0.1", 0, {"timezone": "America/New_York"}, lambda: {"time": 0}, lambda cid: None,
                   cad=CadApi(cad), access=Access(), role="hub", station_health=health)
    threading.Thread(target=ws.serve_forever, daemon=True).start()
    yield type("Site", (), {"base": f"http://127.0.0.1:{ws.httpd.server_address[1]}", "reg": reg, "cad": cad, "health": health})()
    ws.shutdown()


def browser_page(site, who):
    sync_api = pytest.importorskip("playwright.sync_api", reason="needs Playwright")
    pw = sync_api.sync_playwright().start()
    try:
        browser = pw.chromium.launch()
    except Exception as e:  # noqa: BLE001
        pw.stop()
        pytest.skip(f"no Chromium for Playwright: {str(e).splitlines()[0]}")
    ctx = browser.new_context(viewport={"width": 1280, "height": 760}, extra_http_headers={"X-Test-User": who})
    pg = ctx.new_page()
    pg.set_default_timeout(15000)
    pg.route(lambda url: not url.startswith(site.base), lambda route: route.abort())
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    return pw, browser, pg


def shot(pg, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        pg.locator("#s-station-stations").screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def test_an_admin_adds_a_station_sees_the_token_once_then_rotates_and_revokes(site):
    pw, browser, pg = browser_page(site, CASEY)
    try:
        pg.goto(site.base + "/cad#settings/station/stations")
        card = pg.locator("#s-station-stations .card")
        card.wait_for()
        assert card.get_by_text("No station added").is_visible()
        assert card.get_by_text("Another station is refused until you let it listen").is_visible()
        assert card.locator("label", has_text="Id").locator("input").get_attribute("placeholder") == "st-hq"
        shot(pg, "stations-none")
        card.locator("label", has_text="Id").locator("input").fill("st-hq")
        card.locator("label", has_text="Name").locator("input").fill("Headquarters")
        card.get_by_role("button", name="Add").click()
        tok = card.locator(".notice.ok p.mono").first
        tok.wait_for()
        token = tok.inner_text()
        assert token.startswith("sz1.st-hq.") and site.reg.resolve(token).id == "st-hq"
        assert card.get_by_role("button", name="Copy token").is_visible()
        shot(pg, "stations-new-token")
        card.get_by_role("button", name="Done").click()
        pg.wait_for_function("!document.querySelector('#s-station-stations .notice.ok')")
        assert token not in pg.content()
        row = card.locator("tr", has_text="Headquarters")
        row.get_by_role("button", name="Actions: st-hq").click()
        pg.get_by_role("menuitem", name="Rotate").click()
        pg.get_by_role("alertdialog").get_by_role("button", name="Rotate").click()
        card.locator(".notice.ok p.mono").first.wait_for()
        rotated = card.locator(".notice.ok p.mono").first.inner_text()
        assert rotated != token and site.reg.resolve(rotated).id == "st-hq"
        assert card.get_by_text("update GitHub SIZEUP_STATUS_TOKEN within 24 h").is_visible()   # a new status token too
        shot(pg, "stations-rotated")
        card.get_by_role("button", name="Done").click()
        row.get_by_role("button", name="Actions: st-hq").click()
        pg.get_by_role("menuitem", name="Revoke").click()
        dlg = pg.get_by_role("alertdialog")
        assert "the only station with a token: radio, paging and CAD stop reaching the hub" in dlg.inner_text()
        dlg.get_by_role("button", name="Revoke").click()
        card.locator("td", has_text="revoked").wait_for()
        row.get_by_role("button", name="Actions: st-hq").click()
        pg.get_by_role("menuitem", name="Delete").click()
        assert "No station has a token left" in pg.get_by_role("alertdialog").inner_text()
        pg.get_by_role("alertdialog").get_by_role("button", name="Cancel").click()
        shot(pg, "stations-revoked")
        assert pg.evaluate("() => JSON.stringify(localStorage) + JSON.stringify(sessionStorage)").count("sz1.") == 0
        assert rotated not in pg.content() and token not in pg.content()
        assert pg.errors == []
    finally:
        browser.close()
        pw.stop()


def test_a_dispatcher_never_sees_the_tab(site):
    pw, browser, pg = browser_page(site, JORDAN)
    try:
        pg.goto(site.base + "/cad#settings/station/stations")
        pg.wait_for_function("typeof cad !== 'undefined' && !!cad.state && !!cad.who")
        pg.wait_for_timeout(1000)
        assert not pg.locator("#s-station-stations .card").is_visible()
        assert pg.errors == []
    finally:
        browser.close()
        pw.stop()


def test_an_admin_puts_a_stations_whisper_in_the_stt_pool_from_its_row(site):
    """#639 phase 2: off by default, the hub's station only; the button flips it and the Settings audit says so."""
    pw, browser, pg = browser_page(site, CASEY)
    try:
        site.reg.add("st-hq", "Headquarters")
        site.reg.add("st-north", "North")
        pg.goto(site.base + "/cad#settings/station/stations")
        card = pg.locator("#s-station-stations .card")
        card.wait_for()
        card.get_by_role("button", name="Actions: st-north").click()
        pg.get_by_role("menuitem", name="Rename").wait_for()
        assert not pg.get_by_role("menuitemcheckbox").count()          # (not the hub's station: it gets no clips)
        pg.keyboard.press("Escape")
        row = card.locator("tr", has_text="Headquarters")
        row.get_by_role("button", name="Actions: st-hq").click()
        item = pg.get_by_role("menuitemcheckbox", name="Whisper in pool")
        item.wait_for()
        assert item.get_attribute("aria-checked") == "false"
        item.click()
        pg.wait_for_function("() => !document.querySelector('#ui-menu')")
        for _ in range(20):          # the table redraws on its own poll, which can close a menu opened just before it
            row.get_by_role("button", name="Actions: st-hq").click()
            try:
                pg.wait_for_function("document.querySelector('[role=menuitemcheckbox]')?.getAttribute('aria-checked') === 'true'",
                                     timeout=1500)
                break
            except Exception:  # noqa: BLE001
                pg.keyboard.press("Escape")
        pg.wait_for_function("document.querySelector('[role=menuitemcheckbox]')?.getAttribute('aria-checked') === 'true'")
        assert site.cad.stt_workers.stations_on("st-hq")
        shot(pg, "stations-whisper-in-pool")
        assert pg.errors == []
    finally:
        browser.close()
        pw.stop()


def test_each_station_shows_its_state_build_and_health_like_the_stt_workers(site):
    """#1069: per station, the hub's row (Hub.station_live): state, build vs the hub's with "behind", uptime, CPU · mem ·
    disk, dongles, outbox, live lane, error lines, the token it came on; the details on hover. Here the hub's station
    is online and a second one is refused until multi-station."""
    import copy
    import json as _json
    from sizeup.cloud.stationview import StationView
    root = Path(__file__).resolve().parent.parent
    st = _json.loads((root / "contracts/vectors/station-state/valid/with-status.json").read_text())["status"]
    hub_build, old = "a1b2c3d" + "0" * 33, "9f8e7d6" + "0" * 33
    clock = type("C", (), {"t": 1_800_000_000.0, "__call__": lambda self: self.t})()
    view = StationView(site.reg.mdb, clock=clock, behind_after=lambda: 900.0)
    hq = copy.deepcopy(st)
    hq["version"]["build"] = hub_build
    hq["id"] = hq["config_id"] = "st-hq"                      # (its [station] id: the chip by its name)
    for j in ("Paging 1", "Fireground 1", "Tower"):
        hq["health"]["jobs"][j]["state"] = "ok"
    hq["outbox"] = dict(hq["outbox"], pending=3, oldest=clock.t - 42)
    hq["health"]["started"] = clock.t - 5 * 3600 - 12 * 60
    view.observe("st-hq", hq, hub_build=hub_build)
    view.seen("st-hq", "own")
    view.log_lines("st-hq", [[int(clock.t * 1000), "sizeup", "error", "x"]], "b1")
    north = copy.deepcopy(st)
    north["version"]["build"] = old
    view.observe("st-north", north, hub_build=hub_build)
    view.seen("st-north", "own", accepted=False)
    clock.t += 1000                                       # st-north on its old build past the threshold: behind
    view.seen("st-hq", "own")
    view.seen("st-north", "own", accepted=False)

    def live(sid):
        out = view.row(sid, hub_build)
        out["state"] = {"st-hq": "online", "st-north": "refused"}.get(sid, "never")
        return out
    site.cad.stations_live = live
    site.reg.add("st-hq", "Headquarters")
    site.reg.add("st-north", "North")
    pw, browser, pg = browser_page(site, CASEY)
    try:
        pg.goto(site.base + "/cad#settings/station/stations")
        card = pg.locator("#s-station-stations .card")
        card.wait_for()
        heads = [h.text_content() for h in card.locator("thead th").all()]
        assert heads == ["Name", "Id", "State", "Version", "Up", "CPU · mem · disk", "Dongles", "Outbox", "Live",
                         "Errors 1h", "Token", ""]
        hq_row = card.locator("tr", has_text="Headquarters")
        cells = hq_row.locator("td").all_inner_texts()
        assert cells[2:11] == ["online", "a1b2c3d", "5h 28m", "38% · 44% · 13%", "3/5", "3 · 17m", "on", "1", "own"]
        assert "Hub a1b2c3d" in hq_row.locator("td").nth(3).get_attribute("title")
        assert hq_row.locator(".st-cfg").inner_text() == "st-hq"            # its token's id: not red
        assert "hl-bad" not in hq_row.locator(".st-cfg").get_attribute("class")
        n_row = card.locator("tr", has_text="North")
        ncells = n_row.locator("td").all_inner_texts()
        assert ncells[2] == "refused" and ncells[3] == "9f8e7d6 · behind" and ncells[9] == "—"
        assert "Behind since" in n_row.locator("td").nth(3).get_attribute("title")
        assert "Multi-station" in n_row.locator("td").nth(2).get_attribute("title")
        assert not card.locator("tr", has_text="Other station").count()     # (its own row says refused)
        shot(pg, "stations-view")
        assert pg.errors == []
    finally:
        browser.close()
        pw.stop()


def test_an_admin_lets_a_second_station_listen_and_stops_it(site):
    """#1071 H3b: "Let it listen" and "Stop listening" in its row's menu; the hub's own station has neither."""
    site.reg.add("st-hq", "Headquarters")
    site.reg.add("st-north", "North")

    def live(sid):
        on = site.reg.listening().get(sid)
        out = {"state": "online" if on or sid == "st-hq" else "refused", "seen": 1_800_000_000.0}
        return {**out, "listening": {**on, "events": {"traffic": 12, "page": 1}, "old": 40}} if on else out
    site.cad.stations_live = live
    pw, browser, pg = browser_page(site, CASEY)

    def pick(sid, name):
        for _ in range(20):          # (the table redraws on its own poll, which can close a menu opened just before it)
            card.get_by_role("button", name=f"Actions: {sid}").click()
            try:
                return pg.get_by_role("menuitem", name=name).click(timeout=1500)
            except Exception:  # noqa: BLE001
                pg.keyboard.press("Escape")
        raise AssertionError(f"no {name} for {sid}")
    try:
        pg.goto(site.base + "/cad#settings/station/stations")
        card = pg.locator("#s-station-stations .card")
        card.wait_for()
        assert card.get_by_text("multi-station isn't on yet").is_visible()
        card.get_by_role("button", name="Actions: st-hq").click()
        pg.get_by_role("menuitem", name="Rename").wait_for()
        assert not pg.get_by_role("menuitem", name="Let it listen").count()
        pg.keyboard.press("Escape")
        pick("st-north", "Let it listen")
        cell = card.locator("tr", has_text="North").locator("td", has_text="online · listening")
        cell.wait_for()
        assert site.reg.listening()["st-north"]["by"]
        assert "nothing it hears is applied" in cell.get_attribute("title") and "traffic 12 · page 1" in cell.get_attribute("title")
        assert not card.get_by_text("multi-station isn't on yet").count()
        table = card.locator("table.st-heard")                     # what each heard, the busiest first
        table.wait_for()
        rows = [r.locator("td").all_inner_texts() for r in table.locator("tbody tr").all()]
        assert rows == [["Fire Dispatch 1", "402 · 0% · 71%", "380 · 6% · 14%", "-1.5 errors/s", "Headquarters"],
                        ["Fireground 1", "171 · 19% · 12%", "209 · 1% · 81%", "+6.5 dB", "North"],
                        ["Tower", "88 · 0% · 0%", "—", "—", "—"], ["Paging 1", "31 · 0% · 42%", "31 · 0% · 48%", "+0.5 dB", "—"]]
        assert "st-hq missed 41" in table.locator("tr", has_text="Fireground 1").locator("td").last.get_attribute("title")
        shot(pg, "stations-listening")
        pick("st-north", "Stop listening")
        card.locator("tr", has_text="North").locator("td", has_text="refused").wait_for()
        assert not table.count()
        assert site.reg.listening() == {} and pg.errors == []
    finally:
        browser.close()
        pw.stop()


def test_the_id_to_enrol_is_unambiguous_a_wrong_one_is_warned_and_a_refused_token_is_loud(site):
    """The trap: the hub's station (the slot) was once renamed, so its config's [station] id (st-hq) is a former id,
    and an admin enrolled a token under another id. The slot's row shows the config's id as a red chip, the form warns
    before a token for another id is made, the refused token's row has an alarm line (why, both ids, how many, the fix),
    and revoking it from its row leaves the slot as it was."""
    reg = site.reg
    old_rename(reg, "st-hq", "st-slot")
    assert reg.aliases() == ["st-hq"]
    reg.add("st-slot")
    reg.add("st-wrong", "Station A display")
    now = reg.clock()
    rows = {
        "st-slot": {"state": "offline", "seen": now - 600, "name": "Station A display", "config_id": "st-hq"},
        "st-wrong": {"state": "refused", "seen": now - 2, "accepted": False, "name": "Station A display",
                     "config_id": "st-hq", "refusal": {"reason": "id_mismatch", "said": "st-hq", "at": now - 2,
                                                       "since": now - 900, "n": 7, "total": 7}},
    }
    site.cad.stations_live = lambda sid: dict(rows.get(sid, {}))
    pw, browser, pg = browser_page(site, CASEY)
    try:
        pg.goto(site.base + "/cad#settings/station/stations")
        card = pg.locator("#s-station-stations .card")
        card.wait_for()
        slot_row = card.locator("tr", has_text="Station A display").first
        assert "was st-hq" in slot_row.inner_text()
        chip = slot_row.locator(".st-cfg")
        assert chip.inner_text() == "st-hq" and "hl-bad" in chip.get_attribute("class")
        assert "enrol st-slot and set [station] id = st-slot" in chip.get_attribute("title")
        wrong = card.locator("tr", has_text="st-wrong").first
        assert wrong.locator(".st-cfg").inner_text() == "st-hq"
        alarm = card.locator("tr.st-refused")
        assert alarm.count() == 1
        text = alarm.inner_text()
        assert "Refused: id mismatch (station says st-hq, token is st-wrong)" in text and "7 since" in text
        assert "Enrol st-slot and set [station] id = st-slot on the station" in text
        assert not card.get_by_text("Id mismatch", exact=True).count()         # (said on its row instead)
        idin = card.locator("label", has_text="Id").locator("input")
        assert idin.input_value() == ""                                         # the slot is added: nothing to prefill
        assert not card.locator(".st-warn").is_visible()
        idin.fill("st-hq")
        warn = card.locator(".st-warn")
        assert warn.inner_text() == ("This station reports id st-hq but is st-slot on the hub: enrol st-slot; a token for "
                                     "st-hq will be refused")
        shot(pg, "stations-id-mismatch")
        card.get_by_role("button", name="Add").click()
        dlg = pg.get_by_role("alertdialog")
        assert "a token for st-hq will be refused. Add anyway?" in dlg.inner_text()
        dlg.get_by_role("button", name="Cancel").click()
        pg.wait_for_timeout(300)
        assert reg.row("st-hq") is None                                         # nothing made
        idin.fill("")
        # the stray token revoked from its row: nothing of the slot changes
        wrong.get_by_role("button", name="Actions: st-wrong").click()
        pg.get_by_role("menuitem", name="Revoke").click()
        pg.get_by_role("alertdialog").get_by_role("button", name="Revoke").click()
        card.locator("tr", has_text="st-wrong").locator("td", has_text="revoked").wait_for()
        assert reg.row("st-wrong")["revoked"] is not None
        assert reg.primary_id() == "st-slot" and reg.aliases() == ["st-hq"] and set(reg.moves()) == {"st-hq"}
        slot = reg.resolve(reg.rotate("st-slot"))
        assert reg.claim(slot, "st-hq") == "st-slot" and reg.record_primary() == "st-slot"
        assert pg.errors == []
    finally:
        browser.close()
        pw.stop()


def test_revoking_or_deleting_the_hubs_station_says_what_it_does(site):
    """Every row has the same actions (but "Let it listen", for a second station: #1071); the hub's station's say what happens to what the hub takes."""
    reg = site.reg
    reg.add("st-hq", "Headquarters")
    reg.add("st-north", "North")
    pw, browser, pg = browser_page(site, CASEY)
    try:
        pg.goto(site.base + "/cad#settings/station/stations")
        card = pg.locator("#s-station-stations .card")
        card.wait_for()
        dlg = pg.get_by_role("alertdialog")
        for sid, says in (("st-hq", "Paging stops, from every station, until you delete it or give it a new token."),
                          ("st-north", "")):
            card.get_by_role("button", name=f"Actions: {sid}").click()
            assert [i.inner_text().split("\n")[0] for i in pg.get_by_role("menuitem").all()] == \
                (["Let it listen"] if sid != "st-hq" else []) + ["Rename", "Rotate", "Revoke"]
            pg.get_by_role("menuitem", name="Revoke").click()
            text = dlg.inner_text()
            assert f"Revoke {sid}? Refused from its next request." in text and says in text
            assert "only station" not in text
            dlg.get_by_role("button", name="Cancel").click()
        reg.revoke("st-hq")
        pg.reload()
        card.wait_for()
        card.get_by_role("button", name="Actions: st-hq").click()
        pg.get_by_role("menuitem", name="Delete").click()
        assert "The hub then takes another station." in dlg.inner_text()
        dlg.get_by_role("button", name="Delete").click()
        card.get_by_text("st-hq deleted").wait_for()
        assert reg.row("st-hq") is None and reg.primary_id() == "st-north"
        assert pg.errors == []
    finally:
        browser.close()
        pw.stop()


def test_an_admin_gives_a_channel_to_a_station(site):
    asked: list = []
    site.health.taken = CARRIERS
    site.reg.on_carry = lambda unit, station, failover: asked.append((unit, station, failover)) or ("the hub's station", station)
    site.reg.add("st-hq", "Headquarters")
    site.reg.add("st-north", "North")
    pw, browser, pg = browser_page(site, CASEY)
    try:
        pg.goto(site.base + "/cad#settings/station/stations")
        t = pg.locator("#s-station-stations table.st-carry")
        t.wait_for()
        rows = t.locator("tbody tr")
        assert rows.count() == 3
        cells = rows.nth(1).locator("td")
        assert cells.nth(0).inner_text() == "Paging 1" and cells.nth(1).locator("select").input_value() == "auto"
        assert cells.nth(2).inner_text() == "North" and cells.nth(4).inner_text() == "SDR gone"
        assert "Headquarters → North: SDR gone" in cells.nth(4).get_attribute("title")
        assert rows.nth(2).locator("td").nth(1).locator("select").input_value() == ""
        shot(pg, "stations-taken-from")
        with pg.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/cad/stations")) as got:
            rows.nth(2).locator("select").select_option("st-north")
        assert got.value.status == 200 and asked == [("p25:countynet", "st-north", True)]
        assert pg.errors == []
    finally:
        browser.close()
        pw.stop()
