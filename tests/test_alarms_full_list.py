"""More unacknowledged alarms than the screens list (#1234): the newest are never the ones left off, a mayday, an
emergency button or an aircraft emergency never is, and the rest are counted ("N more"). Invented transmissions only."""
import time

from tests.test_alarm_sound_ui import siren_console
from tests.test_alarms import make_cad, tx
from tests.test_reminders_ui import browser, site  # noqa: F401  (fixtures)

T0 = time.time()


def small(cad, i, at=None):
    """A lesser alarm ("emergency traffic" alone, on a fire channel); its id."""
    return cad.alarms.on_traffic(tx(f"FG1-small-{i}", "emergency traffic", radio_id=str(7000 + i),
                                    at=time.time() - 600 + i if at is None else at))["id"]


def mayday(cad, i=0):
    return cad.alarms.on_traffic(tx(f"FG1-may-{i}", "mayday mayday mayday", rig="E64", radio_id=str(6400 + i),
                                    at=time.time() - 40 + i / 100))["id"]


def button(cad, i=0):
    return cad.alarms.on_traffic(tx(f"FG1-btn-{i}", emergency=True, rig="E62", radio_id=str(6200 + i),
                                    at=time.time() - 10))["id"]


def ids(rows):
    return [a["id"] for a in rows]


def test_a_new_mayday_and_button_are_listed_behind_many_old_small_ones(tmp_path):
    cad = make_cad(tmp_path)
    old = [small(cad, i) for i in range(25)]
    may = mayday(cad)
    st = cad.alarms.state()
    assert ids(st["open"]) == old[-19:] + [may] and st["more"] == 6        # the newest, in the order heard
    btn = button(cad)
    st = cad.alarms.state()
    assert ids(st["open"]) == old[-18:] + [may, btn] and st["more"] == 7
    assert ids(cad.alarms.unacknowledged()["open"]) == old + [may, btn]    # "N more" asks for these
    assert {may, btn} <= set(ids(cad.alarms.unresolved()))                 # the app's list, which took the newest already


def test_a_mayday_a_button_and_an_aircraft_are_never_left_out(tmp_path):
    cad = make_cad(tmp_path)
    squawk = cad.alarms.on_aircraft({"hex": "abc123", "code": "7700", "meaning": "emergency", "at": time.time() - 900})
    first = button(cad)
    maydays = [mayday(cad, i) for i in range(22)]
    later = [small(cad, i, at=time.time() - 5 + i / 100) for i in range(5)]
    st = cad.alarms.state()
    assert set(ids(st["open"])) == {squawk, first, *maydays, *later[-3:]} and st["more"] == 2   # the newest few of the rest too


def test_a_drill_never_takes_a_place_from_a_real_alarm(tmp_path):
    cad = make_cad(tmp_path)
    cad.alarms.settings_op("set", {"key": "drill", "value": True}, "Casey")
    drills = [mayday(cad, i) for i in range(22)]
    cad.alarms.settings_op("set", {"key": "drill", "value": False}, "Casey")
    real = mayday(cad, 50)
    st = cad.alarms.state()
    assert ids(st["open"]) == drills[-19:] + [real] and st["more"] == 3


def test_the_newest_notices_and_acknowledgements_are_listed(tmp_path):
    cad = make_cad(tmp_path)
    notices = [cad.alarms.on_traffic(tx(f"tg-{i}", emergency=True, source="WCPD Ch 1", talkgroup=383,
                                        radio_id=str(900 + i), at=time.time() - 100 + i))["id"] for i in range(13)]
    st = cad.alarms.state()
    assert ids(st["notices"]) == notices[-10:] and st["notices_more"] == 3
    assert ids(cad.alarms.unacknowledged()["notices"]) == notices
    acked = [small(cad, i) for i in range(12)]
    for aid in acked:
        cad.alarm_ack(aid, {"operator": "JD"})
    assert ids(cad.alarms.state()["recent"]) == acked[-10:]                # the last acknowledged, not the first


def test_the_console_shows_and_sounds_a_new_alarm_with_the_list_full(site, browser):  # noqa: F811
    for i in range(25):
        small(site.cad, i)
    pg = siren_console(browser, site)
    pg.wait_for_function("document.querySelectorAll('.alarm-card').length === 20", timeout=15000)
    assert pg.inner_text(".alarm-more") == "5 more" and pg.inner_text(".alarm-count") == "25 open"
    for new, said in ((mayday, "MAYDAY"), (button, "EMERGENCY BUTTON")):
        pg.evaluate("() => { window.__notes = []; }")
        new(site.cad)
        pg.wait_for_function("(w) => document.querySelector('.alarm-card .alarm-what').textContent.includes(w)",
                             arg=said, timeout=15000)                       # the newest card, on top
        pg.wait_for_function("window.__notes.length >= 4", timeout=8000)
    assert pg.inner_text(".alarm-more") == "7 more"
    pg.click(".alarm-more")
    pg.wait_for_function("document.querySelectorAll('.alarm-card').length === 27", timeout=15000)
    assert pg.evaluate("document.querySelector('.alarm-more') === null")
    newest = small(site.cad, 99, at=time.time() - 1)                        # the whole list stays whole
    pg.wait_for_function("document.querySelectorAll('.alarm-card').length === 28", timeout=15000)
    site.cad.alarm_ack(newest, {"operator": "JD"})
    pg.wait_for_function("document.querySelectorAll('.alarm-card').length === 27", timeout=15000)
    assert pg.errors == []


def test_older_notices_coming_into_the_list_are_not_announced_as_new(site, browser):  # noqa: F811
    def notice(i, at):
        return site.cad.alarms.on_traffic(tx(f"tg-{i}", emergency=True, source="WCPD Ch 1", talkgroup=383,
                                             radio_id=str(900 + i), at=at))["id"]
    got = [notice(i, time.time() - 100 + i) for i in range(13)]
    pg = siren_console(browser, site)
    pg.wait_for_function("document.querySelector('.alarm-more')", timeout=15000)
    pg.evaluate("() => { window.__said = []; const t = UI.toast; UI.toast = (m, ...r) => { window.__said.push(m); return t(m, ...r); }; }")
    said = "() => window.__said.filter((m) => m.startsWith('Emergency button')).length"
    site.cad.alarm_ack(got[-1], {"operator": "JD"})                         # room for an older one
    pg.wait_for_function("document.querySelector('.alarm-more').textContent === '2 more'", timeout=15000)
    pg.click(".alarm-more")
    pg.wait_for_function("document.querySelector('.alarm-more') === null", timeout=15000)
    assert pg.evaluate(said) == 0
    notice(50, time.time())
    pg.wait_for_function(f"({said})() === 1", timeout=15000)                # a new one is
    assert pg.errors == []
