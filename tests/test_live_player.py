"""The console's live player (sizeup/web/static/live-player.js), its pure part ListenCore in node: which level a
transmission gets from a person's listen choices (the most specific rule first, the quick toggles, an emergency), and
the queue (Priority first and never dropped for age, Normal oldest first and dropped once too old or too many, interrupt / duck /
queue, an interrupted one resumed unless too old, choices changed while clips wait). Every source, talkgroup and time
here is invented."""

import json
import subprocess

import pytest

from tests.test_radio_emergency import NODE, STATIC

HARNESS = r"""
global.window = global;
global.document = { getElementById: () => null };
const [FILE, CODE] = process.argv.slice(-2);
require(FILE);
const C = window.ListenCore;
const out = (v) => process.stdout.write(JSON.stringify(v));
const p = (o) => C.norm(o);
eval(CODE);
"""

# invented rows in the hub's shape (GET /api/cad/comms?view=all)
FG1 = {"id": "a1", "source": "fm:FG1", "system": "analog", "service": "fire", "ours": 1, "start": 1000}
DISP = {"id": "a2", "source": "p25:westchester:1111", "system": "westchester", "service": "fire", "ours": 1, "start": 1001}
PD = {"id": "a3", "source": "p25:westchester:2222", "system": "westchester", "service": "police", "ours": 0, "start": 1002}
MTA = {"id": "a4", "source": "p25:metro:3333", "system": "metro", "service": "transit", "ours": 0, "start": 1003}
TWR = {"id": "a5", "source": "air:Tower", "system": "airband", "service": "air", "ours": 0, "mhz": 118.6, "start": 1004}


def run(code: str):
    if NODE is None:
        pytest.skip("node not installed")
    r = subprocess.run([NODE, "-e", HARNESS, "--", str(STATIC / "live-player.js"), code], capture_output=True, text=True,
                       timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def rows() -> str:
    return f"const FG1 = {json.dumps(FG1)}, DISP = {json.dumps(DISP)}, PD = {json.dumps(PD)}, MTA = {json.dumps(MTA)}, " \
           f"TWR = {json.dumps(TWR)};"


# the Radio rail's views as radio-views.js has them (the seeded ones; a renamed Our calls keeps its id)
VIEWS = """const V = [{ id: "ours", name: "PCFD Primary", filter: { ours: true } },
                   { id: "police", name: "Police", filter: { services: ["police"] } },
                   { id: "transit", name: "Transit", filter: { services: ["transit"] } },
                   { id: "u:k3x9q2", name: "Tower", filter: { sources: ["air:Tower"] } },
                   { id: "all", name: "All", filter: {} }];
           const OURS = V[0];"""


def test_a_new_person_hears_the_our_calls_view_as_priority_and_nothing_else():
    got = run(rows() + VIEWS + "const d = p(null); out([d, [FG1, DISP, PD, MTA, TWR].map((t) => C.level(t, d, V, OURS))]);")
    assert got[0] == {"rules": {"view:ours": "priority"}, "mode": "interrupt", "max_age": 60, "ours_only": False,
                      "live": True}
    assert got[1] == ["priority", "priority", "off", "off", "off"]


def test_a_channel_first_then_the_first_view_in_the_persons_order_then_a_system_then_all():
    got = run(rows() + VIEWS + """
      const q = p({ rules: { "view:ours": "priority", "view:police": "normal", "view:all": "off", "view:u:k3x9q2": "priority",
                             "sys:metro": "normal", "src:fm:FG1": "normal", "mhz:118.6": "normal", "view:u:pd0001": "priority" } });
      const OTHER = { id: "o1", source: "p25:westchester:5555", system: "westchester", service: "other", start: 1005 };
      const PDV = { id: "u:pd0001", name: "PD", filter: { services: ["police"] } };
      out([[FG1, DISP, PD, MTA, TWR, OTHER].map((t) => C.level(t, q, V, OURS)), C.rule(TWR, q, V), C.rule(MTA, q, V),
           C.rule(FG1, q, V), C.rule(PD, q, [PDV, ...V]), C.rule(PD, q, [...V, PDV]), C.rule(OTHER, q, V)]);
    """)
    assert got[0] == ["normal", "priority", "normal", "normal", "normal", "off"]
    assert got[1] == ["mhz:118.6", "normal"]           # a frequency's own over any view
    assert got[2] == ["sys:metro", "normal"]           # a system over a view of everything (All)
    assert got[3] == ["src:fm:FG1", "normal"]          # a channel's own over its view
    assert got[4] == ["view:u:pd0001", "priority"]     # the person's order decides between two views that hold it
    assert got[5] == ["view:police", "normal"]
    assert got[6] == ["view:all", "off"]               # nothing else for it: All's


def test_a_deleted_our_calls_view_keeps_its_level_on_main_and_a_hidden_view_still_decides():
    got = run(rows() + VIEWS + """
      const d = p(null), noOurs = V.filter((v) => v.id !== "ours");
      const q = p({ rules: { "view:police": "normal" } });
      out([C.level(FG1, d, noOurs, null), C.level(PD, d, noOurs, null),
           C.level(PD, q, [...V.filter((v) => v.id !== "police"), { ...V[1], hidden: true }], OURS)]);
    """)
    assert got == ["priority", "off", "normal"]


def test_the_our_calls_view_by_its_id_whatever_its_name_and_its_filter_is_what_counts():
    got = run(rows() + VIEWS + """
      const base = p({ rules: { "view:ours": "priority", "view:police": "priority" }, ours_only: true });
      const wider = { ...OURS, filter: { ours: true, sources: ["p25:westchester:2222"] } };
      const em = { ...MTA, emergency: 1 }, emOff = { ...TWR, emergency: 1 };
      const q2 = p({ rules: { "view:transit": "normal" } });
      out([[FG1, PD, MTA].map((t) => C.level(t, base, V, OURS)), [FG1, PD, MTA].map((t) => C.level(t, base, V, wider)),
           C.level(em, q2, V, OURS), C.level(emOff, q2, V, OURS), p({ ...base, mute_police: true })]);
    """)
    assert got[0] == ["priority", "off", "off"]        # only the view's filter (Main on)
    assert got[1] == ["priority", "priority", "off"]   # its filter widened in the view's editor: PD now in it
    assert got[2] == "priority"                         # an emergency on a channel listened to: Priority
    assert got[3] == "off"                              # ... never one you turned off
    assert "mute_police" not in got[4]                  # gone (#895's quick toggle): an old copy's is dropped


def test_our_calls_are_main_on_as_the_hub_says_and_nothing_else():
    """The Our calls item of a view's filter = Main on in Settings > Radios: the hub's `ours` on each row. A row's `main`
    (the Radio view's own section) or a fire service alone never makes it ours."""
    got = run(rows() + VIEWS + """
      const d = p(null);
      out([C.level({ ...FG1, ours: 0 }, d, V, OURS), C.level({ ...PD, main: true }, d, V, OURS),
           C.level({ ...DISP, service: "fire", ours: 0 }, d, V, OURS), C.level({ ...MTA, ours: 1 }, d, V, OURS)]);
    """)
    assert got == ["off", "off", "off", "priority"]


def test_units_and_on_an_incident_narrow_a_view():
    got = run(rows() + """
      const f = { services: ["fire"], units: ["E60"], linked: true };
      out([C.inView({ ...FG1, rig: "E60", events: [{ id: 1 }] }, f), C.inView({ ...FG1, rig: "E60" }, f),
           C.inView({ ...FG1, rig: "E61", events: [{ id: 1 }] }, f), C.inView({ ...DISP, talker: "E60", events: [{ id: 2 }] }, f)]);
    """)
    assert got == [True, False, False, True]


def test_rules_from_before_the_views_move_to_theirs_or_stay_and_still_apply():
    got = run(rows() + VIEWS + """
      const old = p({ rules: { ours: "priority", "svc:police": "normal", "svc:transit": "off", "svc:fire": "normal",
                               "svc:ems": "priority", "view:transit": "normal" } });
      const ids = V.map((v) => v.id);                    // (no EMS view: the department deleted it)
      const m = C.migrate(old, ids);
      out([m.rules, C.migrate(m, ids) === m, C.rule({ ...DISP, ours: 0 }, m, V), C.level(PD, m, V, OURS)]);
    """)
    assert got[0] == {"view:ours": "priority", "view:police": "normal", "view:transit": "normal",
                      "svc:fire": "normal", "svc:ems": "priority"}   # transit's own view rule kept, the old one dropped
    assert got[1] is True                                # once: nothing more to move
    assert got[2] == ["svc:fire", "normal"]              # a rule no view took: still applied, after the views
    assert got[3] == "normal"


def test_a_channels_own_level_and_its_default():
    got = run(VIEWS + """
      const s = { key: "p25:westchester:2222", system: "westchester", service: "police", ours: false };
      const a = p({ rules: { "view:ours": "priority", "view:police": "normal" } });
      const b = C.setRule(a, "src:" + s.key, "off");
      out([C.sourceLevel(s, a, V, OURS), C.sourceLevel(s, b, V, OURS), C.setRule(b, "src:" + s.key, "").rules]);
    """)
    assert got[0] == {"own": "", "inherited": "normal", "effective": "normal"}
    assert got[1] == {"own": "off", "inherited": "normal", "effective": "off"}
    assert got[2] == {"view:ours": "priority", "view:police": "normal"}


def test_priority_plays_first_and_normal_ones_oldest_first():
    got = run("""
      const pr = p({}), q = C.make();
      const it = (id, start, lvl) => ({ id, start, lvl, row: {} });
      const acts = [C.add(q, it("n1", 100, "normal"), 101, pr)];
      q.playing = C.next(q, 101, pr);
      acts.push(C.add(q, it("n3", 103, "normal"), 104, pr), C.add(q, it("n2", 102, "normal"), 104, pr),
                C.add(q, it("p1", 104, "priority"), 105, pr), C.add(q, it("n2", 102, "normal"), 105, pr),
                C.add(q, it("x", 105, "off"), 105, pr));
      const order = [];
      for (let x; (x = C.next(q, 106, pr)); ) order.push(x.id);
      out([acts, q.playing.id, order]);
    """)
    assert got[0] == ["play", "queue", "queue", "interrupt", "none", "none"]     # the same one twice: once
    assert got[1] == "n1"
    assert got[2] == ["p1", "n2", "n3"]


def test_normal_ones_too_old_are_dropped_priority_never():
    """As before skip to now: max_age drops a Normal one (when it comes, when it comes up to play), never a Priority one:
    a long dispatch's clip comes only after its end, and Priority ones waiting their turn must never age out."""
    got = run("""
      const pr = p({ max_age: 30 }), q = C.make();
      const it = (id, start, lvl, row = {}) => ({ id, start, lvl, row });
      q.playing = it("long", 0, "normal");
      C.add(q, it("n1", 100, "normal"), 101, pr);
      C.add(q, it("p1", 100, "priority"), 101, pr);
      const long = C.add(q, it("p-long", 10, "priority"), 101, pr);  // a 90 s dispatch: its clip comes at its end
      const late = C.add(q, it("n0", 10, "normal"), 101, pr);     // already 91 s old when it came
      const order = [];
      for (let x; (x = C.next(q, 200, pr)); ) order.push(x.id);  // 100 s later: n1 too old, p1 still played
      out([late, long, order, q.dropped, [...q.gone].sort()]);
    """)
    assert got == ["none", "interrupt", ["p-long", "p1"], 2, ["n0", "n1"]]


def test_expire_after_a_hold_ages_priority_and_normal_from_their_end():
    """On resume after a pause or a hold: a Normal one that ended more than max_age ago goes, and a Priority one too (a
    long dispatch just over stays), both aged from their end (endAt; these rows have none: their start); an emergency
    or an owed one never."""
    got = run("""
      const pr = p({ max_age: 60 }), q = C.make();
      const it = (id, start, lvl, row = {}, x = {}) => ({ id, start, lvl, row, ...x });
      const endOf = (x) => x.row.end || x.arr || x.start;
      for (const x of [it("p-long", 100, "priority", { end: 195 }), it("p-old", 100, "priority", { end: 120 }),
                       it("p-arr", 100, "priority", {}, { arr: 130 }), it("p-came", 100, "priority", {}, { arr: 150 }),
                       it("p-owed", 50, "priority", { end: 60 }, { owed: true }),
                       it("n-old", 100, "normal"), it("n-new", 150, "normal"),
                       it("e-old", 50, "priority", { emergency: true, end: 55 })]) C.add(q, x, 151, p({ max_age: 600 }));
      q.paused = it("n-int", 90, "normal");
      const gone1 = C.expire(q, 200, pr, endOf).map((x) => x.id).sort();
      out([gone1, q.pq.map((x) => x.id), q.nq.map((x) => x.id), q.paused, q.dropped, q.skipped]);
    """)
    assert got[0] == ["n-int", "n-old", "p-arr", "p-old"]
    assert got[1] == ["p-owed", "e-old", "p-long", "p-came"]
    assert got[2:] == [["n-new"], None, 4, 0]


def test_skip_to_now_keeps_fresh_priority_and_emergencies_in_order_the_rest_skipped():
    got = run("""
      const pr = p({ max_age: 60 }), q = C.make();
      const it = (id, start, lvl, row = {}) => ({ id, start, lvl, row });
      q.playing = it("x", 0, "priority");
      for (const x of [it("p-stale", 100, "priority"), it("p-fresh2", 190, "priority"), it("p-fresh1", 170, "priority"),
                       it("n1", 180, "normal"), it("e-normal", 50, "normal", { alarm_level: "alarm" }),
                       it("e-old", 40, "priority", { emergency: 1 }),
                       it("p-long", 100, "priority", { end: 190 })]) C.add(q, x, 101, p({ max_age: 600 }));   // ended 10 s ago
      q.paused = it("n-int", 175, "normal");
      const skipped = C.nowCut(q, 200, pr).map((x) => x.id).sort();
      out([skipped, q.pq.map((x) => [x.id, x.lvl]), q.nq.length, q.paused, q.skipped, q.dropped,
           [...q.gone].sort(), C.waiting(q)]);
    """)
    assert got[0] == ["n-int", "n1", "p-stale"]
    # kept: oldest first, all as Priority (an emergency of a Normal channel included; a long one aged from its end)
    assert got[1] == [["e-old", "priority"], ["e-normal", "priority"], ["p-long", "priority"], ["p-fresh1", "priority"],
                      ["p-fresh2", "priority"]]
    assert got[2:6] == [0, None, 3, 0]
    assert got[6] == ["n-int", "n1", "p-stale"]
    assert got[7] == {"priority": 5, "normal": 0}


def test_skip_to_now_on_200_queued_skips_them_all():
    got = run("""
      const pr = p({ max_age: 60 }), q = C.make();
      q.playing = { id: "x", start: 0, lvl: "priority" };
      for (let i = 0; i < 200; i++) C.add(q, { id: "t" + i, start: 1000 + i, lvl: i % 2 ? "priority" : "normal", row: {} }, 1200, p({ max_age: 600 }));
      const before = C.waiting(q), oldest = C.oldest(q);
      C.nowCut(q, 1400, pr);
      out([before, oldest, C.waiting(q), q.skipped + q.dropped, C.oldest(q)]);
    """)
    assert got[0] == {"priority": 100, "normal": 15}      # (the caps: MAX_PRIORITY, MAX_NORMAL)
    assert got[1] == 1001                                  # the oldest one waiting
    assert got[2] == {"priority": 0, "normal": 0} and got[3] == 200 and got[4] is None


def test_the_priority_cap_never_drops_an_emergency():
    got = run("""
      const pr = p({}), q = C.make();
      q.playing = { id: "x", start: 0, lvl: "priority" };
      C.add(q, { id: "em", start: 100, lvl: "priority", row: { emergency: 1 } }, 101, pr);
      for (let i = 0; i < 105; i++) C.add(q, { id: "p" + i, start: 101 + i * 0.1, lvl: "priority", row: {} }, 112, pr);
      out([q.pq.length, q.pq[0].id, q.pq[1].id, q.dropped]);
    """)
    assert got == [100, "em", "p6", 6]


def test_a_normal_clip_a_reload_cut_is_owed_never_too_old():
    """A clip a reload cut (carried into the reloaded page, played once the person taps for sound, often minutes later):
    never dropped as too old, a Normal one included; others of its age still are."""
    got = run("""
      const pr = p({ max_age: 60 }), q = C.make();
      const owed = C.add(q, { id: "cut", start: 100, lvl: "normal", row: {}, owed: true }, 230, pr);
      const old = C.add(q, { id: "old", start: 100, lvl: "normal", row: {} }, 230, pr);
      out([owed, old, C.next(q, 400, pr).id, q.dropped]);
    """)
    assert got == ["play", "none", "cut", 1]


def test_a_lost_clip_is_found_by_its_sid_or_its_source_and_start():
    got = run("""
      const losts = [{ sid: "S-1", source: "fm:PG", start: 100, played: 20 }];
      out([!!C.lostOf({ id: "S-1", source: "fm:X", start: 0 }, losts), !!C.lostOf({ id: "c9", source: "fm:PG", start: 102 }, losts),
           !!C.lostOf({ id: "c9", source: "fm:PG", start: 104 }, losts), C.lostAt({ id: "c9", source: "fm:PG", start: 100 }, losts)]);
    """)
    assert got == [True, True, False, 19.5]


def test_too_many_normal_ones_drop_the_oldest():
    got = run("""
      const pr = p({}), q = C.make();
      q.playing = { id: "x", start: 0, lvl: "priority" };
      for (let i = 0; i < C.MAX_NORMAL + 3; i++) C.add(q, { id: "n" + i, start: 100 + i, lvl: "normal", row: {} }, 120, pr);
      for (let i = 0; i < 30; i++) C.add(q, { id: "p" + i, start: 100 + i, lvl: "priority", row: {} }, 120, pr);
      out([C.waiting(q), q.nq[0].id, q.dropped]);
    """)
    assert got == [{"priority": 30, "normal": 15}, "n3", 3]


def test_interrupt_duck_or_queue_as_chosen():
    got = run("""
      const it = (id, lvl) => ({ id, start: 100, lvl, row: {} });
      const one = (mode, playing) => { const pr = p({ mode }), q = C.make(); q.playing = playing; return C.add(q, it("p", "priority"), 101, pr); };
      out([one("interrupt", it("n", "normal")), one("duck", it("n", "normal")), one("queue", it("n", "normal")),
           one("interrupt", it("p0", "priority")), one("duck", null)]);
    """)
    # a Priority one never interrupts another Priority one; nothing playing: just play
    assert got == ["interrupt", "duck", "queue", "queue", "play"]


def test_an_interrupted_one_resumes_unless_too_old():
    got = run("""
      const pr = p({ max_age: 60 }), q = C.make();
      q.paused = { id: "n", start: 100, lvl: "normal", row: {}, at: 4.2 };
      C.add(q, { id: "n2", start: 101, lvl: "normal", row: {} }, 102, pr);
      const a = C.next(q, 120, pr);
      q.paused = { id: "m", start: 100, lvl: "normal", row: {}, at: 1 };
      const b = C.next(q, 170, pr);                                    // m (70 s old) dropped, n2 (69 s) dropped too
      out([a.id, a.at, b, q.dropped]);
    """)
    assert got == ["n", 4.2, None, 2]


def test_a_changed_choice_judges_what_waits_again():
    got = run(rows() + """
      let pr = p({ rules: { ours: "priority", "svc:police": "normal", "sys:metro": "normal" } });   // (rules from before the views)
      const q = C.make();
      q.playing = { id: "x", start: 0, lvl: "priority" };
      for (const t of [PD, MTA, FG1]) C.add(q, { id: t.id, start: t.start, lvl: C.level(t, pr), row: t }, 1005, pr);
      q.paused = { id: "pp", start: 1000, lvl: "normal", row: PD };
      const before = C.waiting(q);
      pr = { ...pr, rules: { ...pr.rules, "svc:police": "off", "sys:metro": "priority" } };
      C.rejudge(q, pr, (row) => C.level(row, pr));
      out([before, C.waiting(q), q.pq.map((x) => x.id), q.paused]);
    """)
    assert got == [{"priority": 1, "normal": 3}, {"priority": 2, "normal": 0}, ["a1", "a4"], None]


def test_bad_stored_choices_fall_back_to_the_defaults():
    got = run("""out([p({ rules: { ours: "loud", "svc:fire": "normal" }, mode: "x", max_age: 5, ours_only: "yes", live: "no" }), p([]), p("x"),
                     p({ live: false }).live, p({ live: 0 }).live]);""")
    assert got[0] == {"rules": {"svc:fire": "normal"}, "mode": "interrupt", "max_age": 60, "ours_only": False,
                      "live": True}
    assert got[3] is False and got[4] is True         # Live: off only when stored false; anything else: on
    assert got[1]["rules"] == {"view:ours": "priority"} and got[2]["rules"] == {"view:ours": "priority"}


def test_the_page_loads_it_after_the_radio_scripts_and_the_board_has_none():
    html = (STATIC / "cad.html").read_text()
    order = [html.index(f'src="/static/{n}"') for n in ("me-prefs.js", "cad.js", "radio-nav.js", "live-player.js")]
    assert order == sorted(order)
    assert 'id="lp-on" class="nav live-btn console-only"' in html and 'id="lp" class="lp console-only"' in html
    js = (STATIC / "live-player.js").read_text()
    assert "if (typeof BOARD !== \"undefined\" && BOARD) return null;" in js
    # its own feed rides the state push; the only interval is the want heartbeat's, in a Worker (the page's own timers
    # are throttled while hidden), the page's own only where there is no Worker
    assert js.count("setInterval") == 2 and "new Worker(" in js


# ---- live streams from the key-up (#986): the pure part -----------------------------------------------------------------
LIVE = {"sid": "FG1-1000000", "kind": "fm", "source": "fm:FG1", "system": "analog", "channel": "FG1", "service": "fire",
        "ours": 1, "emergency": False, "start": 1000.0, "provisional": True, "ended": None}


def test_a_stream_is_a_row_listening_reads_like_any_other():
    got = run(rows() + VIEWS + f"""const L = C.liveRow({json.dumps(LIVE)}), PDL = C.liveRow({json.dumps({**LIVE, "sid": "p25:westchester:2222:1", "source": "p25:westchester:2222", "system": "westchester", "service": "police", "ours": 0})});
        const d = p(null), pol = p({{ rules: {{ "view:ours": "priority", "view:police": "normal" }} }});
        out([L.id, C.level(L, d, V, OURS), C.level(PDL, d, V, OURS), C.level(PDL, pol, V, OURS),
             C.level({{ ...PDL, emergency: true }}, pol, V, OURS), C.level(PDL, {{ ...pol, ours_only: true }}, V, OURS)]);""")
    assert got == ["live:FG1-1000000", "priority", "off", "normal", "priority", "off"]


def test_wanted_is_every_source_at_priority_or_normal_and_nothing_when_all_is_off():
    src = """const S = [{ key: "fm:FG1", system: "analog", service: "fire", ours: true },
                     { key: "p25:westchester:2222", system: "westchester", service: "police", ours: false },
                     { key: "p25:metro:3333", system: "metro", service: "transit", ours: false },
                     { key: "air:Tower", system: "airband", service: "air", ours: false, mhz: 118.6 }];"""
    got = run(rows() + VIEWS + src + """
        out([C.wanted(S, p(null), V, OURS),
             C.wanted(S, p({ rules: { "view:ours": "priority", "view:police": "normal", "mhz:118.6": "normal" } }), V, OURS),
             C.wanted(S, p({ rules: { "view:ours": "off" } }), V, OURS),
             C.wanted(S, p({ rules: { "view:ours": "priority", "sys:metro": "normal" }, ours_only: true }), V, OURS)]);""")
    assert got == [["fm:FG1"], ["air:Tower", "fm:FG1", "p25:westchester:2222"], [], ["fm:FG1"]]


def test_a_streams_end_clip_noise_or_lost():
    clips = [{"id": "FG1-1000000", "offset_s": 0, "dur_s": 4.0}]
    two = [{"id": "SOUTH2-1", "offset_s": 0, "dur_s": 30.0}, {"id": "SOUTH2-2", "offset_s": 33.0, "dur_s": 10.0}]
    got = run(f"""const clip = {{ outcome: "clip", clips: {json.dumps(clips)} }}, pages = {{ outcome: "clip", clips: {json.dumps(two)} }};
        out([
          C.handoff({{ started: true, done: true, played: 4.1 }}, clip),          // heard whole: never again
          C.handoff({{ started: true, skipped: true, played: 1 }}, clip),         // skipped: never again either
          C.handoff({{ started: true, done: true, gap: true, played: 4.1 }}, clip),   // a gap: from where live stopped
          C.handoff({{ started: true, done: true, gap: true, played: 2.5 }}, clip),
          C.handoff({{ started: true, done: true, gap: true, played: 31 }}, pages),  // several clips: the first heard
          C.handoff({{ started: true, done: true, played: 43.2 }}, pages),
          C.handoff({{ started: false }}, clip),                                   // never started: its clip as any
          C.handoff({{ started: true, played: 1 }}, {{ outcome: "dropped", clips: [] }}),   // noise: stop, no clip
          C.handoff({{ started: false }}, {{ outcome: "dropped", clips: [] }}),
          C.handoff({{ started: true, played: 2 }}, {{ outcome: "lost", clips: [] }}),     // lost: the clip when it comes
          C.lostAt({{ source: "fm:FG1", start: 1000.2 }}, [{{ source: "fm:FG1", start: 1000, played: 2.7 }}]),
          C.lostAt({{ source: "fm:FG2", start: 1000.2 }}, [{{ source: "fm:FG1", start: 1000, played: 2.7 }}]),
        ]);""")
    nothing = {"heard": [], "resume": {}, "stop": False, "dequeue": False}
    assert got[0] == {**nothing, "heard": ["FG1-1000000"]}
    assert got[1] == {**nothing, "heard": ["FG1-1000000"]}
    assert got[2] == {**nothing, "heard": ["FG1-1000000"]}
    assert got[3] == {**nothing, "resume": {"FG1-1000000": 2.0}}
    assert got[4] == {**nothing, "heard": ["SOUTH2-1"]}
    assert got[5] == {**nothing, "heard": ["SOUTH2-1", "SOUTH2-2"]}
    assert got[6] == {**nothing, "dequeue": True}
    assert got[7] == {**nothing, "stop": True, "dequeue": True}
    assert got[8] == {**nothing, "stop": True, "dequeue": True}
    assert got[9] == nothing
    assert got[10] == pytest.approx(2.0) and got[11] == 0


def test_a_row_waits_for_its_streams_end_only_when_it_may_be_its_clip():
    got = run(f"""const L = {{ sid: "FG1-1000000", row: C.liveRow({json.dumps(LIVE)}) }};
        out([C.holds({{ id: "FG1-1000000", source: "fm:FG1", start: 1000 }}, L),
             C.holds({{ id: "FG1-1003000", source: "fm:FG1", start: 1003 }}, L),
             C.holds({{ id: "FG1-0990000", source: "fm:FG1", start: 990 }}, L),
             C.holds({{ id: "FG2-1000000", source: "fm:FG2", start: 1000 }}, L)]);""")
    assert got == [True, True, False, False]


def test_a_stream_whose_start_was_never_heard_or_was_cut_short_never_marks_its_clip_heard():
    """#1006 review: a ring trimmed at its front (a late start) leaves the beginning unheard: the clip plays whole; a
    stream cut short here (its ring gone: the sink's own end "lost", whatever the push said) is a gap: the clip plays
    from where live stopped."""
    clips = [{"id": "FG1-1000000", "offset_s": 0, "dur_s": 4.0}]
    got = run(f"""const clip = {{ outcome: "clip", clips: {json.dumps(clips)} }};
        out([C.handoff({{ started: true, done: true, missedStart: true, played: 4.1 }}, clip),
             C.handoff({{ started: true, skipped: true, missedStart: true, played: 2 }}, clip),
             C.handoff({{ started: true, gap: true, played: 2.5 }}, clip)]);""")
    nothing = {"heard": [], "resume": {}, "stop": False, "dequeue": False}
    assert got[0] == nothing
    assert got[1] == {**nothing, "heard": ["FG1-1000000"]}
    assert got[2] == {**nothing, "resume": {"FG1-1000000": 2.0}}


def test_a_clip_is_heard_live_by_its_own_offset_not_the_streams_start():
    """Production, 2026-12-02: an AM stream's chunk 0 begins 0.2 s after its `start` (the squelch keeps 0.4 s before the
    open, the lane 0.2 s); its clip (offset 0) was heard whole. A clip that began well before the first sample this
    player got (a stream joined mid-transmission) was not: it plays whole."""
    one = [{"id": "HPNTower-1000000", "offset_s": 0.0, "dur_s": 2.4}]
    two = [{"id": "A-1", "offset_s": 0.0, "dur_s": 3.0}, {"id": "A-2", "offset_s": 4.0, "dur_s": 2.0}]
    got = run(f"""const one = {{ outcome: "clip", clips: {json.dumps(one)} }}, two = {{ outcome: "clip", clips: {json.dumps(two)} }};
        out([C.handoff({{ started: true, done: true, played: 2.4, firstOff: 0.2 }}, one),
             C.handoff({{ started: true, done: true, played: 6.0, firstOff: 2.0 }}, two),
             C.handoff({{ started: true, done: true, gap: true, played: 5.0, firstOff: 2.0 }}, two)]);""")
    nothing = {"heard": [], "resume": {}, "stop": False, "dequeue": False}
    assert got[0] == {**nothing, "heard": ["HPNTower-1000000"]}
    assert got[1] == {**nothing, "heard": ["A-2"]}
    assert got[2] == {**nothing, "resume": {"A-2": 0.5}}


def test_a_lost_p25_transmission_resumes_its_own_clip_not_its_neighbours():
    """Back-to-back transmissions on one talkgroup start within 3 s of each other: a clip whose id is a lost stream's
    sid (P25) takes that stream's place, never the neighbour's."""
    got = run("""const L = [{ sid: "c1-t1", source: "p25:westchester:2222", start: 1000, played: 1.0 },
                           { sid: "c1-t2", source: "p25:westchester:2222", start: 1002, played: 2.5 }];
        out([C.lostAt({ id: "c1-t2", source: "p25:westchester:2222", start: 1002 }, L),
             C.lostAt({ id: "c1-t1", source: "p25:westchester:2222", start: 1000 }, L),
             C.lostAt({ id: "FG1-1", source: "fm:FG1", start: 1000 }, L)]);""")
    assert got == [2.0, 0.5, 0]


def test_the_slack_for_a_clips_start_is_the_streams_kinds():
    """Airband 0.8 s (a weak AM carrier's sustained opening: chunk 0 0.55 s after the clip's start); FM, paging and P25
    0.3 s (FM's chunk 0 is always 0.2 s before the open, P25's at the start): a join 0.5 s in lost speech, so the clip
    plays."""
    clip = [{"id": "X-1", "offset_s": 0.0, "dur_s": 3.0}]
    got = run(f"""const e = {{ outcome: "clip", clips: {json.dumps(clip)} }};
        const L = (kind, firstOff) => ({{ started: true, done: true, played: 3.0, firstOff, row: {{ kind }} }});
        out([C.handoff(L("airband", 0.55), e).heard, C.handoff(L("fm", 0.5), e).heard, C.handoff(L("paging", 0.5), e).heard,
             C.handoff(L("p25", 0.5), e).heard, C.handoff(L("fm", -0.2), e).heard, C.handoff(L("p25", 0.0), e).heard]);""")
    assert got == [["X-1"], [], [], [], ["X-1"], ["X-1"]]


def test_a_start_the_station_called_quiet_counts_as_heard_and_nothing_past_it():
    """#1494: quiet_s in the stream's header covers that much of the start; a first sample later than it, no quiet_s (an
    older station or hub) or one that is no number: missed, as before."""
    clip = [{"id": "c1-t1", "offset_s": 0.0, "dur_s": 6.0}]
    got = run(f"""const e = {{ outcome: "clip", clips: {json.dumps(clip)} }};
        const L = (off, q) => ({{ started: true, done: true, closed: true, played: 6.0, firstOff: C.missedTo(off, q), row: {{ kind: "p25" }} }});
        out([[2.4, 2.4], [3.4, 2.4], [2.4], [2.4, "2.4"], [2.4, NaN], [2.4, -1], [0.0], [-0.2], [2.4, 9]]
          .map((a) => {{ const x = L(...a); return [C.handoff(x, e).heard.length, C.joinedLate(x), C.heardWhole(x)]; }}));""")
    heard, missed = [1, False, True], [0, True, False]
    assert got == [heard, missed, missed, missed, missed, missed, heard, heard, heard]


def test_a_closed_stream_heard_whole_that_ended_lost_counts_only_its_own_clip_heard():
    """#1035 review: a closed stream's audio was complete; heard whole, a lost end (its call's end never came) is no
    reason to play it again. Its own clip is heard: the sid, or a one-piece call's bare id within 0.5 s when no other
    stream of the call is known. Never by time alone: the turns before and after it on the talkgroup play."""
    got = run("""const L = [{ sid: "c1-t1", source: "p25:westchester:2222", start: 1000, played: 1.5, whole: true }];
        const L2 = [...L, { sid: "c1-t2", source: "p25:westchester:2222", start: 1002, played: 1.0, whole: false }];
        const P = "p25:westchester:2222";
        out([C.lostHeard({ id: "c1-t1", source: P, start: 1000.1 }, L),
             C.lostHeard({ id: "c1-t2", source: P, start: 1002 }, L),                 // the next turn
             C.lostHeard({ id: "c1-t0", source: P, start: 997.5 }, L),                // the one before
             C.lostHeard({ id: "c1", source: P, start: 1000.2 }, L),                  // a one-piece call's bare id
             C.lostHeard({ id: "c1", source: P, start: 1000.8 }, L),                  // (too far)
             C.lostHeard({ id: "c1", source: P, start: 1000.2 }, L2),                 // the call had two streams
             C.lostHeard({ id: "c1", source: P, start: 1000.2 }, L, ["c1-t1", "c1-t3"]),   // (one known live)
             C.lostHeard({ id: "c1-t1", source: P, start: 1000 }, [{ ...L[0], whole: false }])]);""")
    assert got == [True, False, False, True, False, False, False, False]


def test_only_a_closed_stream_heard_whole_counts_as_heard_whole():
    got = run("""const W = { closed: true, done: true, played: 2 };
        out([C.heardWhole(W), C.heardWhole({ ...W, closed: false }), C.heardWhole({ ...W, done: false }),
             C.heardWhole({ ...W, gap: true }), C.heardWhole({ ...W, missedStart: true }), C.heardWhole({ ...W, failed: true })]);""")
    assert got == [True, False, False, False, False, False]


# -- a live chunk's audio (2026-12-02): its codec, and one continuous resampler to the AudioContext's rate ----------
def test_a_pcm16_chunk_decodes_little_endian_and_mulaw_still_does():
    got = run("""
      const b = (a) => Buffer.from(a).toString("base64");
      out([Array.from(C.decodeChunk("pcm16_8k", b([0x01, 0x00, 0xff, 0x7f, 0x00, 0x80, 0xff, 0xff]))),
           Array.from(C.decodeChunk("mulaw8k", b([0xff, 0x00, 0x80]))), Array.from(C.decodeChunk(undefined, b([0xff]))),
           C.decodeChunk("opus", b([1, 2])), C.CODECS]);""")
    assert got[0] == [1 / 32768, 32767 / 32768, -1, -1 / 32768]
    assert got[1] == [0, -32124 / 32768, 32124 / 32768] and got[2] == [0]
    assert got[3] is None and got[4] == {"mulaw8k": 8000, "pcm16_8k": 8000}


# (WebAudio's own resampling of an 8 kHz AudioBuffer, Chromium's linear one per buffer, measured 17 dB, images 18-29 dB
# under the voice and a sample held flat at every 250 ms join)
RESAMPLE = """
  const chunked = %s, outRate = %d;
  const x = new Float32Array(8000 * 3), f = [440, 1000, 2400, 3300];
  for (let i = 0; i < x.length; i++) x[i] = f.reduce((a, hz, k) => a + 0.2 * Math.sin(2 * Math.PI * hz * i / 8000 + k), 0);
  const rs = C.Resampler(8000, outRate);
  const parts = [];
  if (chunked) for (let i = 0; i < x.length; i += 2000) parts.push(rs.push(x.subarray(i, i + 2000)));
  else parts.push(rs.push(x));
  parts.push(rs.flush());
  const y = new Float32Array(parts.reduce((a, p) => a + p.length, 0));
  let o = 0; for (const p of parts) { y.set(p, o); o += p.length; }
  // against the true signal at the output's rate (away from the edges)
  let es = 0, ss = 0, worstJoin = 0, worst = 0;
  for (let k = outRate * 0.1; k < y.length - outRate * 0.1; k++) {
    const t = k / outRate, v = f.reduce((a, hz, j) => a + 0.2 * Math.sin(2 * Math.PI * hz * t + j), 0), e = y[k] - v;
    es += e * e; ss += v * v;
    const nearJoin = Math.abs((t * 4) - Math.round(t * 4)) * 0.25 < 0.002;
    if (nearJoin) worstJoin = Math.max(worstJoin, Math.abs(e)); else worst = Math.max(worst, Math.abs(e));
  }
  out({ n: y.length, made: rs.made, snr: 10 * Math.log10(ss / es), worstJoin, worst });
"""


@pytest.mark.parametrize("rate", [48000, 44100])
def test_the_resampler_is_clean_and_its_chunks_join_without_a_trace(rate):
    whole = run(RESAMPLE % ("false", rate))
    got = run(RESAMPLE % ("true", rate))
    assert got["n"] == whole["n"] == got["made"] and abs(got["n"] - 3 * rate) <= 2
    assert got["snr"] > 55, got                         # against the true signal: no images, no droop
    assert got["worstJoin"] <= got["worst"] * 1.05 + 1e-6, got      # a join is no worse than anywhere else
    assert abs(got["snr"] - whole["snr"]) < 0.01       # chunk by chunk is the whole signal at once


# -- the adaptive lead (the admin, 2026-12-02: "the lowest possible or dynamic per type") -------------------------------
def test_a_new_source_starts_at_its_kinds_seed():
    got = run("""out(["airband", "fm", "p25", "paging", "", "nonsense"].map((k) => C.leadStart(null, k, 1e12)));""")
    assert got == [0.4] * 6


def test_an_underrun_grows_the_lead_past_the_spread_and_it_fades_back_to_the_seed_over_a_day():
    got = run("""
      const L = C.LEAD, t = 1e12;
      const a = C.leadNext(0.3, { underruns: 1, spread: 0.2, chunks: 12 });     // + step
      const b = C.leadNext(0.3, { underruns: 1, spread: 0.6, chunks: 12 });     // at least past the spread
      const rec = { lead: b, at: t };
      out([a, b, C.leadStart(rec, "airband", t), C.leadStart(rec, "airband", t + L.keepMs / 2),
           C.leadStart(rec, "airband", t + L.keepMs), C.leadStart(rec, "airband", t + 3 * L.keepMs)]);""")
    assert got[0] == pytest.approx(0.4) and got[1] == pytest.approx(0.65)
    assert got[2] == pytest.approx(0.65) and got[3] == pytest.approx(0.525) and got[4] == got[5] == pytest.approx(0.4)
    assert run("out(C.LEAD.keepMs)") == 24 * 3600 * 1000      # (a quiet channel, 8-20 min between calls, keeps it)


def test_a_steady_source_shrinks_slowly_only_with_enough_chunks_and_never_under_its_spread():
    got = run("""
      out([C.leadNext(0.3, { underruns: 0, spread: 0.02, chunks: 12 }),     // one step down
           C.leadNext(0.3, { underruns: 0, spread: 0.02, chunks: 4 }),      // too few chunks to judge
           C.leadNext(0.3, { underruns: 0, spread: 0.18, chunks: 12 }),     // 1.25 x 0.18 + 0.05 = 0.275
           C.leadNext(0.3, { underruns: 0, spread: 0.3, chunks: 12 })]);""")    # not steady: as it was
    assert got == pytest.approx([0.25, 0.3, 0.275, 0.3])


def test_the_lead_never_goes_under_its_floor_or_over_its_cap():
    got = run("""
      let l = 0.3; for (let i = 0; i < 40; i++) l = C.leadNext(l, { underruns: 0, spread: 0, chunks: 40 });
      let h = 0.3; for (let i = 0; i < 40; i++) h = C.leadNext(h, { underruns: 3, spread: 2.5, chunks: 40 });
      out([l, h, C.LEAD.floor, C.LEAD.cap, C.leadStart({ lead: 9, at: 1 }, "fm", 1), C.leadStart({ lead: 0, at: 1 }, "fm", 1)]);""")
    assert got == pytest.approx([0.15, 0.8, 0.15, 0.8, 0.8, 0.15])


def test_the_spread_is_measured_from_the_most_on_time_chunk_and_the_backlog_counts_by_its_newest():
    """ListenCore.spreadOf: each chunk's arrival less its air offset, against the most on-time one (never chunk 0's: a
    late chunk 0 made the rest look early); the ring's backlog at the GET (within 50 ms of the first) by its newest."""
    got = run("""out([
      C.spreadOf([]),
      C.spreadOf([[10.4, 0], [10.5, 0.25], [10.75, 0.5], [11.0, 0.75]]),          // chunk 0 0.15 s late, the rest on time
      C.spreadOf([[10.25, 0], [10.5, 0.25], [11.1, 0.5], [11.1, 0.75]]),          // a stall: 0.35 s
      C.spreadOf([[20.0, 0], [20.01, 0.25], [20.02, 0.5], [20.25, 0.75], [20.5, 1.0]]),   // a 0.75 s backlog, then on time
    ]);""")
    assert got == pytest.approx([0, 0.15, 0.35, 0.02], abs=1e-9)    # (the backlog: 0, 0.25 behind; counted by 0.5's)


def test_a_live_streams_talker_is_the_newest_key_up_on_its_channel_since_its_start():
    """liveTalker: the push's `talking` entry on the stream's channel (FM: its label; P25: the talkgroup on its system),
    keyed up from the stream's start on; the newest of them (a stream carries several key-ups). Another talkgroup on the
    same system, or the same talkgroup on another system, is never it."""
    got = run("""
      const fm = { channel: "FG1", source: "fm:FG1", system: "fm", start: 1000 };
      const pd = { channel: "PD Main", source: "p25:westchester:2222", system: "westchester", talkgroup: 2222, start: 1000 };
      const T = [
        { key: "fm:FG1:999.00:4100", system: "fm", channel: "FG1", radio_id: "4100", rig: "U90", talk_since: 990 },
        { key: "fm:FG1:1001.00:4242", system: "fm", channel: "FG1", radio_id: "4242", rig: "U99", talk_since: 1001 },
        { key: "fm:FG2:1003.00:4343", system: "fm", channel: "FG2", radio_id: "4343", rig: "U98", talk_since: 1003 },
        { key: "p25:metro:7:4545", system: "p25", tg: 2222, radio_id: "4545", rig: "U97", talk_since: 1004 },
        { key: "p25:westchester:8:4646", system: "p25", tg: 2222, radio_id: "4646", rig: "", talk_since: 1002 },
        { key: "p25:westchester:9:4848", system: "p25", tg: 3333, radio_id: "4848", rig: "U95", talk_since: 1006 },
      ];
      const later = T.concat([{ key: "fm:FG1:1005.00:4747", system: "fm", channel: "FG1", radio_id: "4747", rig: "U96", talk_since: 1005 }]);
      out([C.liveTalker(fm, T).radio_id, C.liveTalker(pd, T).radio_id, C.liveTalker(fm, later).rig,
           C.liveTalker(fm, T.slice(0, 1)), C.liveTalker({ channel: "Tower", system: "airband", start: 1000 }, T)]);
    """)
    assert got == ["4242", "4646", "U96", None, None]


def test_a_clip_before_the_stream_start_resumes_at_the_right_point():
    """A P25 clip may begin before its stream (negative offset_s, its silent key-up): `begun` is judged from 0 (the
    stream's first sample may sit a little after it), the resume point keeps the raw offset, never a negative seek."""
    def h(off, state):
        clip = [{"id": "P-1", "offset_s": off, "dur_s": 4.0}]
        return run(f"""out(C.handoff({json.dumps(state)}, {{ outcome: "clip", clips: {json.dumps(clip)} }}));""")

    for off in (-0.2, -0.3, -0.5):                       # heard whole, front trimmed (firstOff 0.02): no replay
        assert h(off, {"started": True, "done": True, "played": 4.0, "firstOff": 0.02})["heard"] == ["P-1"]
    cut = h(-0.3, {"started": True, "done": True, "gap": True, "played": 2.0, "firstOff": 0.02})
    assert cut["resume"] == {"P-1": pytest.approx(2.0 + 0.3 - 0.5)} and cut["heard"] == []
    assert h(-0.3, {"started": True, "done": True, "gap": True, "played": 0.3, "firstOff": 0})["resume"] == {"P-1": pytest.approx(0.1)}


def test_a_clip_starting_seconds_before_its_stream_is_not_marked_heard():
    clip = [{"id": "P-1", "offset_s": -3.0, "dur_s": 5.0}]
    got = run(f"""out(C.handoff({{ started: true, done: true, played: 5.0, firstOff: 0 }}, {{ outcome: "clip", clips: {json.dumps(clip)} }}));""")
    assert got["heard"] == [] and got["resume"] == {}


def test_a_lost_streams_own_clip_is_heard_only_when_live_covered_it_and_the_stream_is_still_known():
    """lostCovered: a clip whose id is a lost / dropped stream's sid (a P25 part's "<call>-t<k>") is that stream's clip:
    heard when what live played covers it (its row's end - start, from an offset at most 1 s before the stream, within
    0.25 s); not for another id, a late join (played 0), a part not covered, a row with no length, or a stream older
    than keepMs."""
    got = run("""
      const sid = "9999-1000.000_770000000.0-call_7-t0", NOW = 1e12;
      const l = (o) => [Object.assign({ sid, source: "p25:westchester:2222", start: 1000, played: 4.0, whole: false, at: NOW - 1000 }, o)];
      const row = (o) => Object.assign({ id: sid, source: "p25:westchester:2222", start: 1000, end: 1004 }, o);
      const K = 300000;
      out([C.lostCovered(row(), l(), NOW, K),                           // covered: heard
           C.lostCovered(row({ start: 999.8 }), l(), NOW, K),           // its key-up before the stream: still covered
           C.lostCovered(row({ id: "other-t0" }), l(), NOW, K),          // another id
           C.lostCovered(row(), l({ played: 2.0 }), NOW, K),             // heard partly: lostAt resumes it
           C.lostCovered(row(), l({ played: 0 }), NOW, K),               // joined late: whole
           C.lostCovered(row({ end: undefined }), l(), NOW, K),          // no length
           C.lostCovered(row(), l({ at: NOW - K - 1 }), NOW, K),         // stream no longer known
           C.lostCovered(row({ start: 998.5, end: 1002 }), l(), NOW, K), // speech before the stream
           C.lostCovered(row(), l({ played: 0, whole: true }), NOW, K),  // heard whole (closed)
           C.lostAt(row(), l({ played: 2.0 }))]);
    """)
    assert got == [True, True, False, False, False, False, False, False, True, 1.5]


def test_a_stream_with_a_real_chunk_gap_counts_nothing_after_its_first_gap_as_heard():
    """#1192: a chunk that never came (a seq gap) leaves a hole live never played, though `played` runs on past it
    (schedule() goes on from the next chunk's offset). holeAt: where the missing chunk would have begun (right after
    the last chunk here, else the GET's start); firstHole keeps the earliest. handoff, lostAt and lostCovered then judge
    the clip by heardTo (played, capped at the first hole): the clip plays from the hole (0.5 s before it); a gapless
    stream (hole null) is judged as before."""
    got = run("""
      const ch = [{ off: 0, dur: 0.25 }, { off: 0.25, dur: 0.25 }, { off: 0.5, dur: 0.25 }];
      const clip = { outcome: "clip", clips: [{ id: "C", offset_s: 0, dur_s: 4.0 }] };
      const sid = "9999-1000.000_770000000.0-call_7-t0";
      const row = { id: sid, source: "p25:westchester:2222", start: 1000, end: 1004 };
      const lost = (o) => [Object.assign({ sid, source: "p25:westchester:2222", start: 1000, played: 4.0, whole: false, at: 1 }, o)];
      out([C.holeAt(ch, 0), C.holeAt([], 0), C.holeAt([], 2.5),
           C.firstHole(null, 1.5), C.firstHole(1.5, 0.75), C.firstHole(0.75, 2), C.firstHole(null, undefined),
           C.heardTo({ played: 4, hole: 1.5 }), C.heardTo({ played: 1, hole: 1.5 }), C.heardTo({ played: 4, hole: null }),
           C.heardTo({ played: 4 }),
           C.handoff({ started: true, done: true, gap: true, played: 4.0, firstOff: 0, hole: 1.5 }, clip),
           C.handoff({ started: true, done: true, played: 4.0, firstOff: 0, hole: 0 }, clip),
           C.handoff({ started: true, done: true, played: 4.0, firstOff: 0, hole: null }, clip),
           C.handoff({ started: true, done: true, gap: true, played: 4.0, firstOff: 0, hole: 3.9 }, clip),
           C.lostAt(row, lost({ hole: 1.5 })), C.lostAt(row, lost({})),
           C.lostCovered(row, lost({ hole: 1.5 }), 2, 1e9), C.lostCovered(row, lost({}), 2, 1e9),
           C.heardWhole({ closed: true, done: true, firstOff: 0, hole: 1.5 }),
           C.lostCovered(row, lost({ played: 3.75, hole: 3.75 }), 2, 1e9),     // its last chunk lost: not covered
           C.lostCovered(row, lost({ played: 3.8 }), 2, 1e9)]);                // gapless, within 0.25 s: covered
    """)
    assert got[:11] == [0.75, 0, 2.5, 1.5, 0.75, 0.75, None, 1.5, 1, 4, 4]
    assert got[11] == {"heard": [], "resume": {"C": 1.0}, "stop": False, "dequeue": False}     # from the hole
    assert got[12] == {"heard": [], "resume": {}, "stop": False, "dequeue": False}             # hole at 0: whole
    assert got[13]["heard"] == ["C"]                                                           # gapless: heard, as before
    assert got[14]["resume"] == {"C": 3.4} and not got[14]["heard"]                            # its last chunk lost: no slack
    assert got[15:] == [1.0, 3.5, False, True, False, False, True]


def test_a_stream_muted_while_it_played_counts_nothing_after_the_mute_as_heard():
    """Muted while live is not heard (2026-12-14): L.mute, where the player first went silent (its mute or volume 0)
    while the stream played, caps heardTo as a hole does: the clip plays from the mute (0.5 s before it), whole when
    muted from its start; unmuting later restores nothing. A mute where nothing more played (heard to its end first)
    cuts nothing; the clip end keeps its 0.25 s of slack (the mute's point is exact). Volume 0 is under SILENT_VOL."""
    got = run("""
      const clip = { outcome: "clip", clips: [{ id: "C", offset_s: 0, dur_s: 4.0 }] };
      const sid = "9999-1000.000_770000000.0-call_7-t0";
      const row = { id: sid, source: "p25:westchester:2222", start: 1000, end: 1004 };
      const L = (o) => Object.assign({ started: true, done: true, played: 4.0, firstOff: 0 }, o);
      const lost = (m) => [{ sid, source: "p25:westchester:2222", start: 1000, at: 1,
                             played: C.heardTo(L({ mute: m })), whole: C.heardWhole(L({ closed: true, mute: m })) }];
      out([C.heardTo(L({ mute: 1.5 })), C.heardTo(L({ mute: 1.5, hole: 1.0 })), C.heardTo(L({ mute: 5 })),
           C.muteCut(L({ mute: 1.5 })), C.muteCut(L({ mute: 4.0 })), C.muteCut(L({})),
           C.handoff(L({ mute: 1.5 }), clip),                 // muted mid-stream: from the mute
           C.handoff(L({ mute: 0 }), clip),                   // muted from the start: whole
           C.handoff(L({ mute: 4.0 }), clip),                 // muted once all of it played: heard
           C.handoff(L({ mute: 3.8, played: 3.8 }), clip),    // heard to 3.8 s, then muted, nothing more: 0.25 s slack
           C.heardWhole(L({ closed: true, mute: 1.5 })), C.heardWhole(L({ closed: true, mute: 4.0 })),
           C.lostCovered(row, lost(1.5), 2, 1e9), C.lostAt(row, lost(1.5)),
           C.lostCovered(row, lost(0), 2, 1e9), C.lostCovered(row, lost(4.0), 2, 1e9),
           C.SILENT_VOL > 0 && C.SILENT_VOL < 0.01]);
    """)
    assert got[:6] == [1.5, 1.0, 4.0, True, False, False]
    assert got[6] == {"heard": [], "resume": {"C": 1.0}, "stop": False, "dequeue": False}
    assert got[7] == {"heard": [], "resume": {}, "stop": False, "dequeue": False}
    assert got[8]["heard"] == ["C"] and got[9]["heard"] == ["C"]
    assert got[10:] == [False, True, False, 1.0, False, True, True]


def test_a_clip_played_muted_replays_from_its_mute_unless_heard_to_its_end():
    """muteReplay(muteAt, dur, from): a recorded clip played muted from muteAt (s into its file) plays again from 0.5 s
    before it; muted from where it began playing (from: 0 whole, or a resume point), from there; muted in its last
    0.25 s, or never: heard (null). Its length unknown: not heard."""
    got = run("""out([C.muteReplay(2.0, 6), C.muteReplay(0, 6), C.muteReplay(0.3, 6), C.muteReplay(1.5, 6, 1.5),
                     C.muteReplay(3.0, 6, 1.5), C.muteReplay(5.8, 6), C.muteReplay(5.7, 6), C.muteReplay(null, 6),
                     C.muteReplay(2.0, NaN), C.muteReplay(1.6, 6, 1.5)]);""")
    assert got == [1.5, 0, 0, 1.5, 2.5, None, 5.2, None, 1.5, 1.5]


def test_the_normal_cap_never_trims_an_owed_one_while_others_wait():
    """An owed clip (after a mute, or a reload's) at the head of the Normal queue is the oldest, but the cap trims the
    oldest one not owed: it is never lost to the cap while there are others to go."""
    got = run("""
      const pr = p({}), q = C.make();
      q.playing = { id: "x", start: 0, lvl: "priority" };
      q.nq.unshift({ id: "owed", start: 90, lvl: "normal", row: {}, owed: true });
      for (let i = 0; i < C.MAX_NORMAL + 2; i++) C.add(q, { id: "n" + i, start: 100 + i, lvl: "normal", row: {} }, 120, pr);
      out([q.nq.length, q.nq[0].id, q.nq[1].id, q.dropped]);
    """)
    assert got == [15, "owed", "n3", 3]


def test_after_a_long_mute_an_owed_normal_one_too_old_from_its_end_goes_priority_and_emergencies_never():
    """muteStale (the admin, 2026-12-14: "same as after a pause"): an owed Normal one older than max_age, aged from its
    transmission's end (the row's end, else start + the row's seconds, else + its clip's length), is let go after a
    long mute; a Priority one, an emergency or an alarm never."""
    got = run("""
      const pr = p({}), NOW = 1000;   // max_age 60
      const it = (o, r) => Object.assign({ id: "x", start: 900, lvl: "normal", row: Object.assign({}, r) }, o);
      out([C.muteStale(it({}), NOW, pr),                                   // ended 100 s ago (no length): gone
           C.muteStale(it({ lvl: "priority" }), NOW, pr),                  // Priority: kept
           C.muteStale(it({}, { emergency: true }), NOW, pr),              // emergency: kept
           C.muteStale(it({}, { alarm_level: 2 }), NOW, pr),               // alarm: kept
           C.muteStale(it({ dur: 50 }), NOW, pr),                          // its clip 50 s: ended 50 s ago, kept
           C.muteStale(it({}, { seconds: 45 }), NOW, pr),                  // the row's length
           C.muteStale(it({ dur: 50 }, { end: 920 }), NOW, pr),            // the row's end first
           C.muteStale(it({ start: 950 }), NOW, pr)]);                     // 50 s old: kept
    """)
    assert got == [True, False, False, False, False, False, True, False]


def test_every_age_is_from_the_transmissions_end():
    """Main's ruling (2026-12-14): one measure, endAt: the row's end, else start + the row's seconds, else start + its
    clip's length here (dur), else its arrival, else its start; a stream on the air: the present. stale (Max age),
    heldStale (after a pause) and muteStale (after a long mute) all age by it."""
    got = run("""
      const pr = p({ max_age: 60 }), NOW = 1000;
      const it = (o, r) => Object.assign({ id: "x", start: 890, lvl: "normal", row: Object.assign({}, r) }, o);
      out([C.endAt(it({}, { end: 980 })), C.endAt(it({}, { seconds: 30 })), C.endAt(it({ dur: 40 })),
           C.endAt(it({ arr: 950 })), C.endAt(it({})), C.endAt(it({ live: { end: null } })),
           C.endAt(it({ live: { end: {}, endAt: 970 } })),
           C.stale(it({}, { end: 980 }), NOW, pr), C.stale(it({}), NOW, pr),            // 90 s long, ended 20 s ago
           C.heldStale(it({ lvl: "priority" }, { end: 980 }), NOW, pr), C.muteStale(it({}, { end: 980 }), NOW, pr),
           // never before its start: an end before it (such rows exist), a stream's end or an arrival before it
           C.endAt(it({}, { end: 880 })), C.endAt(it({}, { end: 880, seconds: 30 })),
           C.endAt(it({ live: { end: {}, endAt: 850 } })), C.endAt(it({ arr: 800 })),
           C.stale(it({ start: 950 }, { end: 100 }), NOW, pr),                          // 50 s old: kept, as main
           C.keepNow(it({ lvl: "priority" }, { end: 980 }), NOW, pr),                    // a long dispatch just over
           C.keepNow(it({ lvl: "priority" }), NOW, pr)]);                                // 110 s old, no end: skipped
    """)
    assert got[:7] == [980, 920, 930, 950, 890, None, 970]      # (Infinity: JSON null)
    assert got[7:11] == [False, True, False, False]
    assert got[11:] == [890, 920, 890, 890, False, True, False]
