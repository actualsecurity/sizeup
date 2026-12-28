// The console's live player: live radio that follows you (admin, 2026-11-25: "bring it up to the general window not just
// the radio window so the live play out follows you"). One player for the whole console (Overview, Incident, Radio,
// Search, Settings): the page never reloads between views, so the audio is never restarted by a view change. /monitor
// (the wall board) keeps its own Sound (RadioLive, radio-view.js): a shared screen, not a person's.
//
//   Listen     the header's Listen button (the only one): one click turns it on and unlocks sound (the browser's
//              autoplay rule); a reload remembers it was on and waits for one click (Tap for sound) before it plays anything.
//   What       each person's own choices, kept on the hub (/api/me/prefs/listen, sizeup/cad/prefs.py; me-prefs.js):
//              a level per target: a channel or talkgroup's own (src:<key>) or a frequency's (mhz:<MHz>) first, then
//              the person's Radio views (view:<id>: the rail's VIEWS, radio-views.js, in their order, the hidden ones
//              left out; the first that holds it and has a level decides), then a system's (sys:), then a rule from
//              before the views (ours, svc:, kept where no view took it); none: Off. A new person: the Our calls view
//              Priority, the rest Off. Listening's groups are those views: rename one and Listening says so at once.
//   Our calls  the seeded view "ours", by its id (its name whatever it is now: the toggle says "<name> only"): its
//              filter. Its "Our calls" item is the channels and talkgroups with Main on in Settings > App > Radio >
//              Channels, and nothing else (the hub says so on each row: `ours`, Cad.row_ours); the hovers list them
//              by their one name (RadioNames) with where to change the view and the Main switches.
//   Levels     Priority plays first, is never dropped for age and, as chosen (mode): interrupts a Normal one (which
//              resumes after, unless it got too old), ducks it (plays over it, the Normal one quieter), or waits for it.
//              Normal ones queue, oldest first, and are dropped once older than max_age (60 s: when queued, when they
//              come up to play) or when more than MAX_NORMAL wait. On resume after a pause or a hold (Pause, the sign-in
//              hold, a clip played by hand; never a re-arm or a sign-in alone), a Normal one older than max_age and a
//              Priority one that ended more than max_age ago are dropped (an emergency never). An emergency
//              (the row's emergency flag or an alarm) on a channel you listen to plays as Priority. Key-ups never play.
//   Now        the dock's skip to now (⏭⏭, }): the backlog is dropped as skipped (never heard), all but a Priority one
//              newer than max_age and an emergency, which play first, in order; then the present (a stream on the air,
//              joined live, else the next transmission). Paused: it plays on. The only way a Priority one goes for age.
//   Live       a stream plays live only when it can start at once (the player idle, or Priority over a Normal one);
//              any other waits for its finished clip, whole, in air-time order: never live late (LIVE_ONLY_WHEN_FREE).
//              The want heartbeat rides the push and a Worker's timer (a hidden tab's own timers are throttled).
//   Feed       the transmissions come from the state push, never a timer of its own: when the push's comms_rev moves,
//              one GET /api/cad/comms?view=all&type=radio&changed=<cursor> (only what changed since; the hub decides
//              what this person may hear, #419), only while it is on and armed. Nothing from before it was armed.
//   Dock       a strip under the console while on: now playing (service, channel, the talking unit as the talk alerts
//              name it: a live stream's per key-up, retalk; an unknown radio only in the hover; elapsed), the recent
//              talkers (radio.js history; with Listen off the dock holds only them, while any), the queue,
//              play/pause, skip, mute, volume, the quick toggles, Listening (the choices) and Go to (the Radio view's
//              row). Keys: M mute, ] skip. Elapsed is drawn from the audio's own timeupdate (no ticking timer), and a
//              state push redraws nothing unless what it shows changed.
//   A clip played by hand (any row's ▶) holds the player until it ends or is paused. Signed out (#818): the clip
//   waits and plays once signed in again (as RadioLive did). Not allowed sound (autoplay): back in the queue, and the
//   header says Tap for sound.
//
// ListenCore is the pure part (levels and the queue), tested in node (tests/test_live_player.py).
"use strict";

window.ListenCore = (() => {
  const LEVELS = ["priority", "normal", "off"];
  const MODES = ["interrupt", "duck", "queue"];
  const SERVICES = ["fire", "police", "ems", "transit", "air", "other"];
  // a new person: the Our calls view (the seeded "ours": its id never changes, whatever its name now) Priority
  // live: streams from the key-up (#986); off: finished clips only (the dock's Live)
  const DEFAULTS = Object.freeze({ rules: Object.freeze({ "view:ours": "priority" }), mode: "interrupt", max_age: 60,
                                   ours_only: false, live: true });
  const MAX_NORMAL = 15;              // Normal ones waiting: more, and the oldest goes
  const MAX_PRIORITY = 100;           // (this only bounds a runaway)
  const AGE = [10, 600];
  // volume 0: the slider at 0 % (its steps are 1 %, so under half a step); 1 % is quiet but heard. Never the duck
  const SILENT_VOL = 0.005;
  const SEEDED = ["ours", "police", "ems", "transit", "air", "all"];     // (sizeup/cad/radioviews.py SEED_IDS)

  // The choices as stored, every field there (a missing or bad one: the default)
  function norm(v) {
    const o = v && typeof v === "object" && !Array.isArray(v) ? v : {};
    const rules = {};
    const src = o.rules && typeof o.rules === "object" && !Array.isArray(o.rules) ? o.rules : DEFAULTS.rules;
    for (const [k, lvl] of Object.entries(src)) if (typeof k === "string" && LEVELS.includes(lvl)) rules[k] = lvl;
    const age = Number.isInteger(o.max_age) && o.max_age >= AGE[0] && o.max_age <= AGE[1] ? o.max_age : DEFAULTS.max_age;
    return { rules, mode: MODES.includes(o.mode) ? o.mode : DEFAULTS.mode, max_age: age,
             ours_only: o.ours_only === true, live: o.live !== false };     // (an old copy's mute_police: dropped)
  }
  // Rules from before the views (#895: "ours", "svc:<service>") moved to the view they were: the seeded view of that
  // id where it still exists (Our calls, Police, EMS, Transit, Air). One without (svc:fire, svc:other, a seeded view
  // the department deleted) stays: still applied, after the views and systems, never shown. ids: every view's id
  function migrate(p, ids) {
    const rules = { ...p.rules }, have = new Set(ids);
    let moved = false;
    const move = (from, id) => {
      if (!rules[from] || !have.has(id)) return;
      if (!rules[`view:${id}`]) rules[`view:${id}`] = rules[from];
      delete rules[from];
      moved = true;
    };
    move("ours", "ours");
    for (const svc of ["police", "ems", "transit", "air"]) move(`svc:${svc}`, svc);
    return moved ? { ...p, rules } : p;
  }
  // A row's source key (the hub's; an older row without one: from its channel / talkgroup, as sizeup/sourcekeys.py)
  function sourceOf(t) {
    if (t.source) return String(t.source);
    if (t.talkgroup !== undefined && t.talkgroup !== null) return `p25:${t.system || "westchester"}:${t.talkgroup}`;
    return (t.service === "air" || t.system === "airband" ? "air:" : "fm:") + String(t.channel || "");   // a key, not a label
  }
  const isOurs = (t) => !!t.ours;                  // Main on in Settings > App > Radio (the hub's, as of now)
  const mhzKey = (t) => (+t.mhz > 0 ? `mhz:${+t.mhz}` : "");
  const sysOf = (t) => String(t.system || (sourceOf(t).startsWith("air:") ? "airband" : sourceOf(t).startsWith("fm:") ? "analog" : "westchester"));
  const len = (x) => (Array.isArray(x) ? x.length : 0);
  // A row in a view's filter (as radio-views.js matches a source, with its units and "on an incident" too): any within
  // a dimension, all across; ours = Main on (the hub's `ours` on the row)
  function inView(t, f) {
    f = f || {};
    if (len(f.units) && ![t.rig, t.talker, t.unit].some((u) => u && f.units.includes(String(u)))) return false;
    if (f.linked && !len(t.events)) return false;
    if (!(f.ours || len(f.services) || len(f.systems) || len(f.sources))) return true;
    if (f.ours && isOurs(t)) return true;
    if (len(f.sources) && f.sources.includes(sourceOf(t))) return true;
    const sv = f.services || [], sy = f.systems || [];
    if (!sv.length && !sy.length) return false;
    return (!sv.length || sv.includes(t.service)) && (!sy.length || sy.includes(sysOf(t)));
  }
  // The rule that decides a row: its channel's or frequency's own, else the first of this person's views (in their
  // order, the hidden ones after: hiding a view takes it off the rail and the list, not its level) that holds it and
  // has a level, else its system's, else a view of everything's, else a rule from before the views; [target, level]
  // (none: ["", "off"]). views: [{id, filter}]
  // A view of everything (no channel in its filter: All) is the least specific: after the systems
  const catchAll = (f) => !(f && (f.ours || len(f.services) || len(f.systems) || len(f.sources)));
  function rule(t, p, views = []) {
    const r = p.rules;
    for (const k of [`src:${sourceOf(t)}`, mhzKey(t)]) if (k && r[k]) return [k, r[k]];
    for (const v of views) if (!catchAll(v.filter) && r[`view:${v.id}`] && inView(t, v.filter)) return [`view:${v.id}`, r[`view:${v.id}`]];
    // the Our calls view deleted by the department: its level is Main on's (as before the views), never nobody's
    if (r["view:ours"] && isOurs(t) && !views.some((v) => v.id === "ours")) return ["view:ours", r["view:ours"]];
    if (r[`sys:${sysOf(t)}`]) return [`sys:${sysOf(t)}`, r[`sys:${sysOf(t)}`]];
    for (const v of views) if (catchAll(v.filter) && r[`view:${v.id}`] && inView(t, v.filter)) return [`view:${v.id}`, r[`view:${v.id}`]];
    for (const k of [isOurs(t) ? "ours" : "", t.service ? `svc:${t.service}` : ""]) if (k && r[k]) return [k, r[k]];
    return ["", "off"];
  }
  // priority | normal | off for a row: the quick toggle (only the Our calls view's: ours, its filter now; without the
  // view, Main on) and an emergency included
  function level(t, p, views = [], ours = null) {
    if (p.ours_only && !(ours ? inView(t, ours.filter) : isOurs(t))) return "off";
    const lvl = rule(t, p, views)[1];
    if (lvl === "normal" && (t.emergency || t.alarm_level)) return "priority";
    return lvl;
  }
  // A channel's own level (src:) and what it gets without one (a source from GET /api/cad/comms/sources)
  function sourceLevel(s, p, views = [], ours = null) {
    const row = { source: s.key, system: s.system, service: s.service, ours: s.ours, mhz: s.mhz };
    const own = p.rules[`src:${s.key}`] || "";
    const without = { ...p, rules: { ...p.rules } };
    delete without.rules[`src:${s.key}`];
    return { own, inherited: rule(row, without, views)[1], effective: level(row, p, views, ours) };
  }
  // A new rules object with target set to level ("" removes it)
  function setRule(p, target, lvl) {
    const rules = { ...p.rules };
    if (lvl) rules[target] = lvl; else delete rules[target];
    return { ...p, rules };
  }

  // ---- the queue (q: make()): pure, the clock given ----------------------------------------------------------------
  // dropped: too old or too many; skipped: by skip to now (nowCut); gone: the ids of both (never heard), the newest kept
  function make() {
    return { pq: [], nq: [], playing: null, paused: null, dropped: 0, skipped: 0, gone: new Set(), seen: new Set() };
  }
  const byStart = (a, b) => a.start - b.start;
  function gone(q, it, how = "dropped") {
    if (!it) return;
    q[how]++;
    q.gone.add(it.id);
    if (q.gone.size > 4000) q.gone = new Set([...q.gone].slice(-2000));
  }
  // an emergency: the row's emergency flag (P25's, an emergency talkgroup's, an MDC emergency) or an alarm on it
  const urgent = (it) => !!(it && it.row && (it.row.emergency || it.row.alarm_level));
  // A transmission's end, the one measure of its age (main's ruling, 2026-12-14: Max age, after a pause, after a long
  // mute): the row's end, else its start + its length (the row's seconds, else its clip's as played here, dur), else
  // when it came here (arr), else its start. A stream: its end's arrival; still on the air: the present (Infinity).
  // Never before its start (a row whose end is before its start, as some are: its start)
  function endAt(it) {
    if (!it) return 0;
    const s0 = +it.start || 0;
    if (it.live) return it.live.end ? Math.max(s0, +it.live.endAt || +it.arr || s0) : Infinity;
    const r = it.row || {};
    if (+r.end > s0) return +r.end;
    if (+r.seconds > 0) return s0 + +r.seconds;
    if (+it.dur > 0) return s0 + +it.dur;
    return Math.max(s0, +it.arr || 0);
  }
  // (owed: a clip a reload cut, carried into the reloaded page: never too old, as a Priority one)
  const stale = (it, now, p) => it.lvl !== "priority" && !it.owed && now - endAt(it) > p.max_age;
  // what skip to now keeps: an emergency, a Priority one not too old (aged from its end: a long dispatch just over stays)
  const keepNow = (it, now, p) => urgent(it) || (it.lvl === "priority" && now - endAt(it) <= p.max_age);   // (from its end)
  // A new transmission: queued by its level. What the player should do now: play (nothing playing), interrupt (a
  // Normal one is playing: pause it for this), duck (play this over it), queue (it waits) or none (not played).
  function add(q, it, now, p) {
    if (q.seen.has(it.id)) return "none";
    q.seen.add(it.id);
    if (q.seen.size > 4000) q.seen = new Set([...q.seen].slice(-2000));
    if (!it.lvl || it.lvl === "off") return "none";
    if (stale(it, now, p)) { gone(q, it); return "none"; }
    const into = it.lvl === "priority" ? q.pq : q.nq;
    into.push(it);
    into.sort(byStart);
    while (q.nq.length > MAX_NORMAL) {             // the oldest goes, never one owed (a reload's, a mute's) while others wait
      const k = q.nq.findIndex((x) => !x.owed);
      gone(q, q.nq.splice(k < 0 ? 0 : k, 1)[0]);
    }
    while (q.pq.length > MAX_PRIORITY) {                         // (the oldest not an emergency)
      const i = q.pq.findIndex((x) => !urgent(x));
      if (i < 0) break;
      gone(q, q.pq.splice(i, 1)[0]);
    }
    if (!q.playing) return "play";
    if (it.lvl === "priority" && q.playing.lvl !== "priority") return p.mode === "queue" ? "queue" : p.mode;
    return "queue";
  }
  // The next to play: Priority first, then a Normal one that was interrupted (unless too old now), then the oldest
  // Normal one that isn't too old (the too old ones dropped on the way)
  function next(q, now, p) {
    const it = nextP(q);
    if (it) return it;
    if (q.paused) {
      const it = q.paused;
      q.paused = null;
      if (!stale(it, now, p)) return it;
      gone(q, it);
    }
    while (q.nq.length) {
      const it = q.nq.shift();
      if (!stale(it, now, p)) return it;
      gone(q, it);
    }
    return null;
  }
  // the next Priority one (never too old); null: none
  const nextP = (q) => q.pq.shift() || null;
  // After a pause or a hold (the admin, 2026-12-14: "only after a pause/hold + Skip"), a Priority one too old too: aged
  // from its end (endAt, as every age), so a long dispatch just over is kept; never an emergency, never one owed (a
  // reload cut it, the sign-in held it)
  const heldStale = (it, now, p, endOf = endAt) => it.lvl === "priority" && !urgent(it) && !it.owed && now - endOf(it) > p.max_age;
  // On resume after a pause or a hold, before anything plays: every Normal one too old now (stale) dropped, and every
  // Priority one ended more than max_age ago (heldStale)
  function expire(q, now, p, endOf = endAt) {
    const old = (it) => stale(it, now, p) || heldStale(it, now, p, endOf);
    const out = [];
    for (const k of ["pq", "nq"]) q[k] = q[k].filter((it) => { if (!old(it)) return true; gone(q, it); out.push(it); return false; });
    if (q.paused && old(q.paused)) { gone(q, q.paused); out.push(q.paused); q.paused = null; }
    return out;
  }
  // Skip to now: what waits leaves as skipped (never heard), all but an emergency and a Priority one not too old, which
  // stay, in air-time order, as Priority. The ones skipped are returned (a stream's: settled by the player)
  function nowCut(q, now, p) {
    const all = [...q.pq, ...q.nq, ...(q.paused ? [q.paused] : [])];
    const kept = [], out = [];
    for (const it of all) {
      if (keepNow(it, now, p)) kept.push(it);
      else { gone(q, it, "skipped"); out.push(it); }
    }
    for (const it of kept) it.lvl = "priority";
    q.pq = kept.sort(byStart);
    q.nq = [];
    q.paused = null;
    return out;
  }
  // the oldest waiting one's start (null: none)
  const oldest = (q) => [...q.pq, ...q.nq, ...(q.paused ? [q.paused] : [])].reduce((m, it) => (m === null || it.start < m ? it.start : m), null);
  // The level changed (a choice, a quick toggle): what waits is judged again; off now: out of the queue
  function rejudge(q, p, levelOf) {
    const all = [...q.pq, ...q.nq];
    q.pq = [];
    q.nq = [];
    for (const it of all) {
      it.lvl = levelOf(it.row);
      if (it.lvl === "priority") q.pq.push(it); else if (it.lvl === "normal") q.nq.push(it);
    }
    q.pq.sort(byStart);
    q.nq.sort(byStart);
    if (q.paused) {
      q.paused.lvl = levelOf(q.paused.row);
      if (q.paused.lvl === "off") q.paused = null;
    }
  }
  const waiting = (q) => ({ priority: q.pq.length, normal: q.nq.length + (q.paused ? 1 : 0) });

  // ---- live streams from the key-up (#986): pure ---------------------------------------------------------------------
  // A stream of the push's live_audio as a row that level() reads (its id never a clip's: "live:<sid>")
  function liveRow(s) {
    return { id: `live:${s.sid}`, sid: s.sid, live: true, kind: s.kind, source: s.source, system: s.system,
             channel: s.channel, talkgroup: s.talkgroup, service: s.service, ours: s.ours, emergency: !!s.emergency,
             start: +s.start || 0 };
  }
  // Who is talking on a live stream now: the push's newest `talking` entry (sizeup/radio/live.py: the radio ID and the
  // rig the hub names it, the same as the talk alerts) on its channel (FM: the label; P25: the talkgroup on its system),
  // keyed up from the stream's start on (slack s before it). A stream carries several key-ups (FM: one carrier, its
  // MDC IDs; P25: a call's turns): the newest wins. null: none heard yet
  function liveTalker(row, talking, slack = 1.5) {
    let best = null, bestAt = -Infinity;
    for (const e of talking || []) {
      if (!e || !row) continue;
      if (row.talkgroup !== undefined && row.talkgroup !== null && row.talkgroup !== "") {
        const sys = String(e.key || "").split(":")[1];
        if (e.system !== "p25" || +e.tg !== +row.talkgroup || (sys && row.system && sys !== row.system)) continue;
      } else if (e.system !== "fm" || e.channel !== row.channel) continue;
      const at = +e.talk_since || +e.since || 0;
      if (at < +row.start - slack || at <= bestAt) continue;
      best = e;
      bestAt = at;
    }
    return best;
  }
  // The sources this person hears now (Priority or Normal): what the hub asks the station to stream (sources: GET
  // /api/cad/comms/sources)
  // at: "priority" for only the Priority ones (they win at the hub's stream cap)
  function wanted(sources, p, views = [], ours = null, at = "") {
    return (sources || []).filter((s) => {
      if (!s || !s.key) return false;
      const lv = level({ source: s.key, system: s.system, service: s.service, ours: s.ours, mhz: s.mhz }, p, views, ours);
      return at ? lv === at : lv !== "off";
    }).map((s) => s.key).sort();
  }
  // A radio log row that waits for a live stream's end (it may be that stream's own clip): the same source, heard from
  // the stream's start on. Never by the sid: the clips a stream became are its end.clips (an MDC burst trimmed off an
  // FM clip's front gives it another id)
  function holds(row, L) {
    return sourceOf(row) === L.row.source && +row.start >= L.row.start - 2.5;
  }
  // What a stream's end means. L: {started, played (s of air from the stream's start), gap, missedStart (the ring's
  // front was trimmed), firstOff (the first sample this player got, s from the stream's start, a quiet start taken off:
  // missedTo), failed, skipped, done}.
  // heard: clip ids never to play (heard live); resume: {clip id: s into it} (live stopped there); dequeue: out of the
  // queue (it never started: its clip, if any, is played as any other); stop: playing now and must stop (dropped)
  const slackOf = (L) => (L.row && L.row.kind === "airband" ? 0.8 : 0.3);
  // The first sample's place (off, s from the stream's start) as judged against what was missed (firstOff): a start the
  // station left out because nothing was said in it (quiet, the header's quiet_s, #1494) counts as heard; what lies past
  // it doesn't. None, or not a number: every second before the first sample was missed, as before
  const missedTo = (off, quiet) => (typeof quiet === "number" && quiet > 0 && Number.isFinite(quiet) ? Math.max(0, off - quiet) : off);
  // its beginning never played here: the ring's front trimmed, or joined mid-transmission (its first sample later than
  // its kind's slack after `start`): its clip plays whole
  const joinedLate = (L) => !!(L && (L.missedStart || +L.firstOff > slackOf(L)));
  // A real hole in what live played (#1192): a chunk that never came (a seq gap, a chunk this player couldn't decode,
  // a resume whose ring starts later): `played` runs on past it (schedule() goes on from the next chunk's offset), so
  // nothing after the stream's FIRST hole counts as heard: its clips play from there (handoff, lostAt, lostCovered).
  // hole: s from the stream's start where the first missing chunk's audio would have begun (holeAt); none: no change.
  // (L.gap can't say this: every lost end sets it)
  // Muted while live is not heard (2026-12-14): L.mute, s from the stream's start where the player first went silent
  // (its mute or volume 0, SILENT_VOL) while the stream played: `played` runs on under the mute, so nothing after it
  // counts as heard, unmuted again or not (its clip plays from there, as from a hole). The OS's own volume or mute and
  // the output device can't be seen from a page: not counted. Unlike a hole, the clip end keeps its 0.25 s of slack
  // (the mute's point is exact, nothing was lost) and a mute where nothing more played (all of it heard) cuts nothing
  // A recorded clip played muted is not heard either: muteAt, s into its file where the player went silent; from: where
  // it started playing (a resume). Back to sound: from 0.5 s before the mute, from `from` when muted from there (whole
  // at 0); null: heard (the mute within 0.25 s of its end, dur its length, unknown: not heard)
  function muteReplay(muteAt, dur, from = 0) {
    if (!Number.isFinite(muteAt)) return null;
    if (Number.isFinite(dur) && dur > 0 && muteAt >= dur - 0.25) return null;
    return Math.max(Math.max(0, +from || 0), muteAt - 0.5);
  }
  // After a mute longer than max_age (the admin, 2026-12-14: "same as after a pause"): an owed Normal one older than
  // max_age is let go, aged from its transmission's end (the row's end, else its start + its length, the row's or its
  // clip's, dur), so a long one just over is kept. A Priority one and an emergency (the row's flag, an alarm): always
  function muteStale(it, now, p) {
    if (!it || it.lvl === "priority" || urgent(it)) return false;
    return now - endAt(it) > p.max_age;
  }
  const muteCut = (L) => Number.isFinite(L && L.mute) && (+L.played || 0) > L.mute + 0.05;
  const heardTo = (L) => {
    const p = +(L && L.played) || 0, h = L && L.hole, m = L && L.mute;
    const cap = Math.min(Number.isFinite(h) ? h : Infinity, Number.isFinite(m) ? m : Infinity);
    return cap < Infinity ? Math.max(0, Math.min(p, cap)) : p;
  };
  // where a chunk that never came would have begun: right after the last one here (chunks: {off, dur}), else where
  // this GET was to start from (at: a resume; 0: the stream's start)
  function holeAt(chunks, at) {
    const last = chunks && chunks.length ? chunks[chunks.length - 1] : null;
    return last ? Math.max(0, +last.off + +last.dur) : Math.max(0, +at || 0);
  }
  // a clip's end against what live played: 0.25 s of slack, none past a hole (a lost last chunk is speech missed)
  const endSlack = (L) => (Number.isFinite(L && L.hole) ? 0 : 0.25);
  const firstHole = (a, b) => (Number.isFinite(a) ? (Number.isFinite(b) ? Math.min(a, b) : a) : (Number.isFinite(b) ? b : null));
  function handoff(L, end) {
    const out = { heard: [], resume: {}, stop: false, dequeue: false };
    const o = end && end.outcome;
    if (o === "dropped") { out.stop = out.dequeue = true; return out; }
    if (!L.started) { out.dequeue = true; return out; }
    if (o !== "clip") return out;                  // lost: its clip plays when it comes (lostAt)
    if (L.missedStart && !L.skipped) return out;   // its beginning never played here: the clip, whole
    const clips = (end.clips || []).filter((c) => c && c.id);
    // a clip that began before the first sample this player got was not heard from its start: it plays whole. The
    // stream's first chunk may begin after its `start` (an AM opening: chunk 0 is where the carrier was taken from), so
    // this is judged per clip, from its own offset, never from `start` (production, 2026-12-02: every AM stream's clip
    // played again after it, its chunk 0 0.2 s after `start`)
    // airband, 0.8 s of slack: an AM clip starts with its squelch's 0.4 s pre-roll, the stream's chunk 0 0.2 s before the open
    // (0.2 s after start); a weak carrier's "sustained" opening (am.py _open, #270: weak aircraft, common at HPN) starts
    // the clip up to 0.75 s before the open, chunk 0 at 0.55 s. Later: the station could say in the stream's header that it
    // joined mid-carrier (#1026)
    // FM and paging: chunk 0 sits 0.2 s before the open, P25 at its start (no pre-roll): 0.3 s, so a real mid-carrier
    // join (speech lost, no clip) is never taken as heard
    const slack = slackOf(L);
    // a negative offset_s is the clip's silent key-up before the stream began: never in the stream, so `begun` is judged
    // from 0 (the resume point below keeps the raw offset)
    // (more than 1 s before the stream: speech the stream never carried, so not begun: it plays whole)
    const begun = (c) => +c.offset_s >= -1 && !(+L.firstOff > Math.max(0, +c.offset_s) + slack);
    if (L.skipped) { out.heard = clips.map((c) => c.id); return out; }
    if (L.done && !L.gap && !L.failed && !Number.isFinite(L.hole) && !muteCut(L)) { out.heard = clips.filter(begun).map((c) => c.id); return out; }
    const at = heardTo(L), tol = endSlack(L);
    for (const c of clips.filter(begun)) {
      if (+c.offset_s + +c.dur_s <= at + tol) out.heard.push(c.id);
      else if (+c.offset_s < at) out.resume[c.id] = Math.max(0, at - c.offset_s - 0.5);
    }
    return out;
  }
  // A clip after a lost stream: from where live stopped (its source, heard within 3 s of the stream's start); 0: whole
  // (a clip whose id is the stream's, as a P25 transmission's, matches it exactly: back-to-back transmissions on one
  // talkgroup start within 3 s of each other)
  function lostOf(row, losts) {
    return (losts || []).find((l) => l.sid && l.sid === row.id)
      || (losts || []).find((l) => sourceOf(row) === l.source && Math.abs(+row.start - l.start) <= 3);
  }
  function lostAt(row, losts) {
    const by = lostOf(row, losts);
    return by ? Math.max(0, heardTo(by) - (+row.start - by.start) - 0.5) : 0;
  }
  // A clip of a closed stream heard whole that then ended lost (its end never came: a P25 emergency call's): its audio
  // was complete and played, so its own clip is heard. Never guessed by time alone (back-to-back turns on a talkgroup
  // start within seconds; a wrong guess loses a clip): only (a) the clip whose id is the stream's sid, or (b) a one-piece
  // call's bare call id (the sid's part before "-t<k>"), starting within 0.5 s of the stream, when no other stream of
  // that call is known (sids: every stream sid this player knows). A merge-renumbered id plays (a rare double play
  // beats a lost clip)
  // A clip whose id is the sid of a stream that ended lost or dropped here (a P25 transmission's "<call>-t<k>" part,
  // id == sid), the stream known still (keepMs): judged as that stream's clip end is (handoff: heard when what live
  // played covers it, from an offset at most 1 s before the stream to its end within 0.25 s), never as a new clip.
  // Not covered: lostAt (from where live stopped; a late join's played 0: whole). Its length: the row's end - start
  // (production, 2026-12: ~7% of P25 streams ended "lost" though their own -t<k> clip was made; heard live to the end,
  // the clip still went out again from 0.5 s before where live stopped)
  function lostCovered(row, losts, nowMs, keepMs) {
    const l = (losts || []).find((x) => x && x.sid && x.sid === row.id && !(nowMs - (+x.at || 0) > keepMs));
    if (!l) return false;
    if (l.whole) return true;
    const off = +row.start - +l.start, dur = +row.end - +row.start;
    if (!Number.isFinite(off) || !(dur > 0) || off < -1) return false;
    return off + dur <= heardTo(l) + endSlack(l);
  }
  // A stream heard whole here whose audio was complete before its end (closed): only such a one, ending lost, still
  // counts as heard (lostHeard). A stream not closed that ends lost was cut short: its clip plays
  function heardWhole(L) {
    return !!(L && L.closed && L.done && !L.gap && !L.failed && !Number.isFinite(L.hole) && !muteCut(L) && !joinedLate(L));
  }
  function lostHeard(row, losts, sids = []) {
    return (losts || []).some((l) => {
      if (!l.whole || !l.sid) return false;
      if (row.id === l.sid) return true;
      const m = /^(.+)-t\d+$/.exec(l.sid);
      if (!m || row.id !== m[1] || sourceOf(row) !== l.source || Math.abs(+row.start - l.start) > 0.5) return false;
      const call = m[1] + "-t";
      return ![...(sids || []), ...(losts || []).map((x) => x.sid)].some((x) => x && x !== l.sid && x.startsWith(call));
    });
  }
  // ---- a live chunk's audio (#986): its samples, and one continuous resampler to the AudioContext's rate -----------
  // The codecs the hub relays (contracts/schemas/station-live): "mulaw8k" (G.711 mu-law, the first) and "pcm16_8k"
  // (int16 little-endian, the clip's own format: /api/audio serves 8 kHz 16-bit PCM). Anything else: null
  const CODECS = { mulaw8k: 8000, pcm16_8k: 8000 };
  const ULAW = (() => {
    const t = new Float32Array(256);
    for (let i = 0; i < 256; i++) {
      const u = ~i & 0xff, exp = (u >> 4) & 7, mant = u & 0x0f;
      const v = (((mant << 3) + 0x84) << exp) - 0x84;
      t[i] = (u & 0x80 ? -v : v) / 32768;
    }
    return t;
  })();
  function decodeChunk(codec, b64) {
    const raw = atob(b64 || "");
    if (!codec || codec === "mulaw8k") {
      const pcm = new Float32Array(raw.length);
      for (let i = 0; i < raw.length; i++) pcm[i] = ULAW[raw.charCodeAt(i)];
      return pcm;
    }
    if (codec === "pcm16_8k") {
      const pcm = new Float32Array(raw.length >> 1);
      for (let i = 0; i < pcm.length; i++) {
        const v = raw.charCodeAt(2 * i) | (raw.charCodeAt(2 * i + 1) << 8);     // little-endian
        pcm[i] = (v & 0x8000 ? v - 0x10000 : v) / 32768;
      }
      return pcm;
    }
    return null;
  }
  // The stream's samples to the AudioContext's rate as ONE signal (state carried from chunk to chunk): a Kaiser-windowed
  // sinc, HALF taps a side (flat to ~3.4 kHz, the voice band's top 3.3; the cutoff 0.95 of the lower Nyquist), its
  // PHASES fractional phases interpolated linearly. Not WebAudio's own: an AudioBuffer at 8 kHz is resampled per
  // buffer, linearly in Chromium (2026-12-02 measurements: 17 dB SNR, images 18-29 dB under the voice, and the last
  // 125 us of every buffer held flat: a click at every 250 ms join); this one: no images to speak of, nothing at the
  // joins, a few ms of CPU per second of audio. push(Float32Array) -> the output ready so far (the last HALF input
  // samples wait for what follows: 3 ms at 8 kHz); flush() -> the rest. Output k is input k * inRate / outRate
  function Resampler(inRate, outRate, HALF = 24, PHASES = 128) {
    const step = inRate / outRate, fc = Math.min(1, outRate / inRate) * 0.95, W = 2 * HALF, beta = 7;
    const I0 = (v) => { let s = 1, t = 1; for (let k = 1; k < 30; k++) { t *= (v / (2 * k)) ** 2; s += t; } return s; };
    const tab = new Float32Array((PHASES + 1) * W), dif = new Float32Array(PHASES * W);
    for (let p = 0; p <= PHASES; p++) {
      for (let j = 0; j < W; j++) {
        const d = j - HALF + 1 - p / PHASES;              // input tap j's distance from the output point
        const s = d === 0 ? 1 : Math.sin(Math.PI * fc * d) / (Math.PI * fc * d);
        tab[p * W + j] = fc * s * I0(beta * Math.sqrt(Math.max(0, 1 - (d / HALF) ** 2))) / I0(beta);
      }
    }
    for (let i = 0; i < PHASES * W; i++) dif[i] = tab[i + W] - tab[i];
    let buf = new Float32Array(4096), n = HALF - 1, pos = HALF - 1, made = 0;
    function push(x) {
      if (n + x.length > buf.length) { const b = new Float32Array(Math.max(2 * buf.length, n + x.length)); b.set(buf.subarray(0, n)); buf = b; }
      buf.set(x, n);
      n += x.length;
      const out = new Float32Array(Math.max(0, Math.ceil((n - HALF - pos) / step) + 1));
      let k = 0;
      while (Math.floor(pos) + HALF < n) {
        const i = Math.floor(pos), ph = (pos - i) * PHASES, p0 = Math.min(PHASES - 1, Math.floor(ph)), fr = ph - p0;
        const base = p0 * W, o = i - HALF + 1;
        let acc = 0;
        for (let j = 0; j < W; j++) acc += buf[o + j] * (tab[base + j] + fr * dif[base + j]);
        out[k++] = acc;
        pos += step;
      }
      const drop = Math.max(0, Math.floor(pos) - HALF);
      if (drop > 0) { buf.copyWithin(0, drop, n); n -= drop; pos -= drop; }
      made += k;
      return out.subarray(0, k);
    }
    return { push, flush: () => push(new Float32Array(HALF)), get made() { return made; }, step };
  }
  // ---- the live lead (the admin, 2026-12-02: "the lowest possible or dynamic per type"): how long after its first chunk
  // a stream's first sample plays, per source, learned from how its streams arrived. A new source starts at its kind's
  // seed; an underrun grows it (STEP, and at least past the stream's measured spread), a steady stream with enough
  // chunks shrinks it (SHRINK at a time, never under 1.25 x its spread + 50 ms); what was learned fades back to the seed
  // over KEEP_MS (a day: a quiet fire channel, 8-20 min between transmissions, keeps what it learned; a fade of 10
  // minutes put it back on the seed each time, more cuts than a fixed lead). Changed only between streams: a playing
  // one is never rescheduled for it. FLOOR: 150 ms, what the
  // player itself needs (a 250 ms chunk is scheduled when it arrives, so the lead is the only margin for the browser's
  // main thread: a long task, a GC, the push's work run 50-100 ms; the resampler holds back 3 ms). CAP: 0.8 s (2026-12-
  // 02 model: 0.5 underruns a minute at 0.8, the first sample ~1.4 s after the key-up). The seeds: 0.4 s for every kind
  // (the lane is the same for all; a review's Monte Carlo of leadStart / leadNext: 7.3 cuts a minute at 0.3, 5.1 at
  // 0.4); the players' qos (lead0_ms, sp_ms, underruns) is what may lower them later
  const LEAD = { seed: { airband: 0.4, fm: 0.4, p25: 0.4, paging: 0.4 }, floor: 0.15, cap: 0.8, step: 0.1, shrink: 0.05,
                 keepMs: 24 * 3600 * 1000, minChunks: 8 };
  const clampLead = (v) => Math.min(LEAD.cap, Math.max(LEAD.floor, v));
  function leadSeed(kind) { return LEAD.seed[kind] || LEAD.seed.fm; }
  // the lead a stream of this kind starts at, from its source's record {lead, at} (none: the seed)
  function leadStart(rec, kind, now) {
    const seed = leadSeed(kind);
    if (!rec || !Number.isFinite(rec.lead) || !Number.isFinite(rec.at)) return seed;
    const age = Math.max(0, now - rec.at);
    return clampLead(rec.lead + (seed - rec.lead) * Math.min(1, age / LEAD.keepMs));
  }
  // the source's lead after a stream that started at `lead`: {underruns, spread (s: its chunks' worst lateness against
  // the first one's pace), chunks}
  function leadNext(lead, got) {
    const spread = Math.max(0, +got.spread || 0);
    if (got.underruns > 0) return clampLead(Math.max(lead + LEAD.step, spread + 0.05));
    if ((got.chunks || 0) >= LEAD.minChunks) {
      const target = clampLead(spread * 1.25 + 0.05);
      if (target < lead) return clampLead(Math.max(target, lead - LEAD.shrink));
    }
    return clampLead(lead);
  }
  // How far a stream's chunks' lateness spread (the uplink's jitter, as the player saw it): lags [[arrival s, air
  // offset s], ...] in arrival order; each chunk's arrival less its air offset, the most on time of them the baseline
  // (never chunk 0's: a late chunk 0 made the rest look early). The ring's backlog at the GET (chunks that came within
  // 50 ms of the first one) counts only by its newest
  function spreadOf(lags) {
    const L = lags || [];
    if (!L.length) return 0;
    let k = 0;
    while (k + 1 < L.length && L[k + 1][0] - L[0][0] < 0.05) k++;
    let lo = Infinity, hi = -Infinity;
    for (let i = k; i < L.length; i++) { const lag = L[i][0] - L[i][1]; lo = Math.min(lo, lag); hi = Math.max(hi, lag); }
    return Math.max(0, hi - lo);
  }
  return { LEVELS, MODES, SERVICES, SEEDED, DEFAULTS, MAX_NORMAL, AGE, norm, migrate, sourceOf, inView, rule, level, sourceLevel, setRule,
           make, add, next, nextP, gone, expire, nowCut, stale, heldStale, keepNow, urgent, oldest, endAt, rejudge, waiting, liveRow, liveTalker, wanted, holds, handoff, lostOf, lostAt, lostHeard, lostCovered, heardWhole, joinedLate, missedTo,
           heardTo, holeAt, firstHole, muteCut, muteReplay, muteStale, SILENT_VOL,
           CODECS, decodeChunk, Resampler, LEAD, leadStart, leadNext, spreadOf };
})();

window.LivePlayer = (() => {
  if (typeof document === "undefined" || !document.getElementById("lp")) return null;
  if (typeof BOARD !== "undefined" && BOARD) return null;          // the wall board: its own Sound
  const C = ListenCore;
  const NS = "listen";
  const LKEY = "sizeup.cad.listen";               // this browser's copy of the choices (me-prefs.js syncs it)
  const DKEY = "sizeup.cad.listen.device";        // this device's own: on, volume, muted (never on the hub)
  const DUCK = 0.25;                              // a Normal one under a Priority one (duck): this share of the volume
  const NEW_SLACK_S = 10;                         // a row this much older than when it was armed still counts as new
  // 10 ms of real silence (16-bit, 8 kHz): Firefox refuses a WAV with no samples (play(): NotSupportedError, whatever
  // its autoplay setting), so an empty one never unlocked sound there. tests/test_firefox_audio_ui.py
  const SILENT = "data:audio/wav;base64,UklGRsQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YaAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA";
  const LVL_TEXT = { priority: "Priority", normal: "Normal", off: "Off" };
  const LVL_MARK = { priority: "P", normal: "N", off: "–" };
  const SVC = { fire: "Fire", police: "Police", ems: "EMS", transit: "Transit", air: "Air", other: "Other" };
  const MARK = { fire: "F", police: "P", ems: "E", transit: "T", air: "A" };

  const read = (k) => { try { return JSON.parse(localStorage.getItem(k) || "null"); } catch (_) { return null; } };
  const write = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch (_) { /* this page only */ } };
  const local = read(LKEY);
  const dev = read(DKEY) || {};
  const st = {
    p: C.norm(local), on: dev.on === true, armed: false, blocked: false, held: false, manual: false, paused: false,
    volume: Number.isFinite(dev.volume) ? Math.min(1, Math.max(0, dev.volume)) : 1, muted: dev.muted === true,
    q: C.make(), cur: null, over: null,              // cur: on the main element; over: a Priority one ducking it
    oursSig: "", mainRev: undefined, viewsKnown: false, since: 0, cursor: null, rev: "", busy: false, again: false, gen: 0, sig: "", elapsed: "", sources: null, srcAt: 0, arming: false,
    panel: false,
    // live streams (#986): sid -> L {sid, row, started, played, gap, failed, skipped, done, finished, end, settled, at};
    // waits: radio log rows waiting for a stream's end; resumeAt: {clip id: s} (live stopped there); losts: streams lost
    // after they played some; firstAudible: {sid: ms}, the first sample out (the measurements)
    live: new Map(), ticks: new Set(), waits: [], pend: [], clipsMissed: 0, mutedOwed: [], cut: 0, cutOk: new Set(), hadHold: false, resumeAt: {}, losts: [], firstAudible: {}, hubLive: false, played: [],
    wantSig: "", wantAt: 0, wantSent: false, wantSeq: 0,   // wantSeq: the heartbeat's count (the hub drops one overtaken)
    liveWas: true, liveSince: 0,                   // Live (st.p.live) as last applied; on again: streams from then only
  };
  st.liveWas = st.p.live;
  // ---- a reload with Listen on: what this tab owed ------------------------------------------------------------------
  // A reload (the browser's, or a new build's, #1042) cuts what plays or waits: a stream partway, a stream waiting for
  // its clip, a clip playing or queued. The reloaded page waits for one click (Tap for sound) and then takes only what
  // is new (prime: from then on), so those clips were lost (2026-12-03: a page cut live by a reload never played,
  // live or after). The tab carries them over the reload (sessionStorage: this tab only; at most CARRY_MAX, for
  // CARRY_MS) and offers them once armed, as a lost stream's clip: from where live stopped, whole when its start was
  // never heard here (joinedLate), never dropped as too old. One offered is let go: nothing plays twice.
  // Each item keeps the time it was first owed (t): carried again by another reload, it still goes CARRY_MS after that.
  // Only a reload of this page takes it (not a tab duplicated or reopened, which copy sessionStorage, nor a page come
  // back by Back: their navigation is not "reload"); a page restored from the back/forward cache drops it
  const CARRY_KEY = "sizeup.cad.listen.carry", CARRY_MAX = 20;
  const CARRY_MS = +window.SIZEUP_LISTEN_CARRY_MS > 0 ? +window.SIZEUP_LISTEN_CARRY_MS : 300000;
  const fresh = (x) => Date.now() - (+x.t || 0) < CARRY_MS;
  function reloaded() {
    try {
      const nav = performance.getEntriesByType && performance.getEntriesByType("navigation")[0];
      if (nav) return nav.type === "reload";
      return !!(performance.navigation && performance.navigation.type === 1);
    } catch (_) { return false; }
  }
  function carryLoad() {
    let v = null;
    try { v = JSON.parse(sessionStorage.getItem(CARRY_KEY) || "null"); sessionStorage.removeItem(CARRY_KEY); } catch (_) { v = null; }
    if (!st.on || !v || typeof v !== "object" || !reloaded()) return null;
    const ok = (x) => !!x && typeof x === "object" && fresh(x);
    const streams = (Array.isArray(v.streams) ? v.streams : []).filter((l) => ok(l) && l.source && Number.isFinite(+l.start))
      .slice(0, CARRY_MAX).map((l) => ({ sid: String(l.sid || ""), source: String(l.source), start: +l.start, t: +l.t,
                                         played: Math.max(0, +l.played || 0), whole: l.whole === true, carried: true, at: +l.t,
                                         hole: typeof l.hole === "number" ? C.firstHole(l.hole) : null }));
    const clips = (Array.isArray(v.clips) ? v.clips : []).filter((c) => ok(c) && c.id).slice(0, CARRY_MAX)
      .map((c) => ({ id: String(c.id), source: String(c.source || ""), start: +c.start || 0, at: Math.max(0, +c.at || 0), t: +c.t }));
    return streams.length || clips.length ? { streams, clips } : null;
  }
  st.carry = carryLoad();
  st.cutSids = new Set(st.carry ? st.carry.streams.map((l) => l.sid).filter(Boolean) : []);   // (onLive)
  if (st.carry) {
    st.losts.push(...st.carry.streams);            // (lostAt: from where live stopped)
    for (const c of st.carry.clips) if (c.at > 0) st.resumeAt[c.id] = c.at;
  }
  // ---- live audio from the key-up (#986): WebAudio, an adaptive lead per source -----------------------------------
  // A stream plays from the hub's ring (GET /api/live/<sid>: NDJSON, 8 kHz chunks, mu-law or 16-bit PCM) as it comes,
  // resampled to the AudioContext's rate as one signal (ListenCore.Resampler) and scheduled sample after sample: the
  // first sample its source's lead after it arrives (ListenCore.leadStart: a seed per kind, learned per source, kept in
  // this browser's localStorage for a day); ran dry (an underrun: a chunk late), again REANCHOR_S after the late one
  // comes (a second time in the stream: its lead, grown), so the
  // cut is only as long as the chunk was late (built again on a whole lead, each cut was 0.8-1.1 s; at REANCHOR_S
  // 0.26 s: 2026-12-02, the real relay and player in Chromium and a model of the uplink, chunk lateness p50 0.21 /
  // p95 0.44 / p99 0.77 s). Each stream's numbers go to the hub with the heartbeat (qos), to tune it on real arrivals.
  // Without WebAudio, a hub or station without live audio, or a stream the hub can't give (a cap, a handover): the
  // clip, as before.
  const AC = window.AudioContext || window.webkitAudioContext;
  const REANCHOR_S = 0.1, HORIZON_S = 3, STALL_MS = 2000, WANT_EVERY_MS = 2000;
  const LKEY_LEAD = "sizeup.cad.listen.lead";      // {source: {lead, at}}: this browser's learned leads (ListenCore.leadStart)
  const LEADS_MAX = 64;
  let leadsMem = {};                               // (no localStorage: this page's own)
  // the records as stored now (every tab of this browser shares them: read at each stream's start, never mid-stream)
  function leadsNow() {
    try { const v = JSON.parse(localStorage.getItem(LKEY_LEAD) || "null"); if (v && typeof v === "object") return v; } catch (_) { /* below */ }
    return leadsMem;
  }
  function learned(source, lead) {
    if (!source) return;
    const leads = leadsNow();
    leads[source] = { lead: Math.round(lead * 1000) / 1000, at: Date.now() };
    const keys = Object.keys(leads);
    if (keys.length > LEADS_MAX) {
      keys.sort((p, q) => leads[p].at - leads[q].at).slice(0, keys.length - LEADS_MAX).forEach((k) => delete leads[k]);
    }
    leadsMem = leads;
    try { localStorage.setItem(LKEY_LEAD, JSON.stringify(leads)); } catch (_) { /* in memory, then */ }
  }
  const QOS_MAX = 20;                              // streams' reports waiting for the next heartbeat, at most
  const qos = [];
  // a stream's GET that brings nothing for this long (none at all, or nothing more, its audio played out) is given up:
  // lost here, the player moves on and its clip plays from where live stopped (the hub ends one quiet for 10 s, its
  // IDLE_LOST_S). A stream the push says ended (or gone) still playing here END_WAIT_MS past its buffered audio: the same
  const GIVEUP_MS = +window.SIZEUP_LIVE_GIVEUP_MS > 0 ? +window.SIZEUP_LIVE_GIVEUP_MS : 12000;
  const END_WAIT_MS = 3000;
  // a stream that ended lost or dropped here: its own clip (its sid) judged against what live played this long (lostCovered)
  const LOST_KEEP_MS = +window.SIZEUP_LIVE_LOST_KEEP_MS > 0 ? +window.SIZEUP_LIVE_LOST_KEEP_MS : 300000;
  // Live only for a stream that can start now: the player idle, or a Priority one over a Normal one (interrupt or
  // duck). Any other stream waits for its finished clip, which plays whole in air-time order: a stream is never played
  // late from the hub's ring (the admin, 2026-12-02: "the second should play the recorded/posted/finished audio clip
  // not the live"). false: such a stream waits in the queue and plays from its ring if still on air at its turn
  const LIVE_ONLY_WHEN_FREE = true;
  // a radio log row waits for its stream's end at most this long (tests may shorten them); a closed stream's rows wait
  // CLOSED_WAIT_S (the hub's CLOSED_HOLD_S, 180 s, and a margin)
  const HELD_MAX_S = +window.SIZEUP_LIVE_HELD_MAX_S > 0 ? +window.SIZEUP_LIVE_HELD_MAX_S : 30;
  const CLOSED_WAIT_S = +window.SIZEUP_LIVE_CLOSED_WAIT_S > 0 ? +window.SIZEUP_LIVE_CLOSED_WAIT_S : 195;
  const TAB = Math.random().toString(36).slice(2, 12).padEnd(8, "0");   // this tab, as a listener (its heartbeat)
  let actx = null;
  // The context runs only while a stream plays: with nothing live here for CTX_IDLE_MS it is suspended (a running
  // AudioContext keeps the OS's audio engine busy however silent: the admin's Mac's coreaudiod at ~216 % CPU with an idle
  // console open), and a stream resumes it before it schedules (LiveSink.resume: its lead counts from then). Once a
  // click has let it run (ctxOk), resuming it later needs no click (the page's activation stays)
  const CTX_IDLE_MS = 2000;
  function audioCtx() {
    if (!AC) return null;
    if (!actx) {
      try { actx = new AC(); } catch (_) { actx = null; }
      if (actx) {
        const seen = () => { if (actx.state === "running") st.ctxOk = true; };
        actx.addEventListener("statechange", seen);
        seen();
      }
    }
    return actx;
  }
  // (each beat) nothing live here: the context suspended once idle CTX_IDLE_MS
  // (a stream attached to a context that got suspended under it, a suspend in flight when it came: running again)
  function ctxIdle() {
    if (actx && (a.sink || b.sink) && actx.state === "suspended" && st.ctxOk && !st.ctxSuspending) {
      actx.resume().catch(() => null);
    }
    if (!actx || actx.state !== "running" || a.sink || b.sink || st.ctxSuspending) { st.ctxIdleAt = 0; return; }
    if (!st.ctxIdleAt) { st.ctxIdleAt = Date.now(); return; }
    if (Date.now() - st.ctxIdleAt >= CTX_IDLE_MS) {
      st.ctxIdleAt = 0;
      st.ctxSuspending = true;
      const done = () => { st.ctxSuspending = false; };
      actx.suspend().then(done, done);
    }
  }
  // One stream's playback. cb: {notify(ev), ended(info), first(atMs)}; at: s of air into the stream to start from;
  // kind, source: the stream's (its lead: ListenCore.leadStart, learned per source)
  function LiveSink(sid, at, cb, kind = "", source = "") {
    const lead0 = C.leadStart(leadsNow()[source], kind, Date.now());
    const x = actx, g = x.createGain();
    g.connect(x.destination);
    const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    const S = { chunks: [], end: null, stopped: false, paused: true, sources: [], idx: 0, next: 0, fresh: true,
                underruns: 0, arrived: 0, gap: false, started: false, first: 0, skip: at || 0,
                start: 0, expect: null, prev: null, played: at || 0, timer: 0, fin: 0, done: false, failed: false,
                rs: null, rsOff: 0, silence: 0, seqGaps: 0, hole: null, bad: 0, lags: [], spread: 0, born: Date.now() };
    function position() {
      const now = x.currentTime;
      for (const s of S.sources) if (now >= s.at && now < s.at + s.dur) return (S.played = Math.max(S.played, s.off + (now - s.at)));
      const past = S.sources.filter((s) => s.at + s.dur <= now);
      if (past.length) { const l = past[past.length - 1]; S.played = Math.max(S.played, l.off + l.dur); }
      return S.played;
    }
    // a block of output (at the context's rate) from the stream's resampler rs, right after the last one: sample-
    // continuous, so the joins are inaudible. The first (or a resume): the lead on; ran dry: REANCHOR_S on
    // tail: the resampler's last 3 ms (a flush: the stream's end, a jump): dropped when the audio already ran out (its
    // end or the jump came late), never counted as an underrun
    function put(y, rs, tail = false) {
      if (!y.length) return;
      const now = x.currentTime;
      if (tail && !S.fresh && S.next < now + 0.02) return;
      if (S.next < now + 0.02) {
        if (S.fresh) S.next = now + lead0;
        else {                                     // an underrun: the first, again REANCHOR_S on (the cut is the
          S.underruns++;                           // lateness); another, at the lead grown a STEP an underrun
          const at = now + (S.underruns === 1 ? REANCHOR_S : Math.min(C.LEAD.cap, lead0 + C.LEAD.step * (S.underruns - 1)));
          S.silence += at - S.next;
          S.next = at;
        }
        S.fresh = false;
      }
      const buf = x.createBuffer(1, y.length, x.sampleRate);
      buf.getChannelData(0).set(y);
      const src = x.createBufferSource();
      src.buffer = buf;
      src.connect(g);
      src.start(S.next);
      const dur = y.length / x.sampleRate;
      S.sources.push({ src, at: S.next, dur, off: S.rsOff + (rs.made - y.length) / x.sampleRate });
      if (!S.started) {
        S.started = true;
        S.first = Date.now() + (S.next - now + (x.outputLatency || x.baseLatency || 0)) * 1000;
        if (cb.first) cb.first(S.first);
      }
      S.next += dur;
    }
    function schedule() {
      if (S.paused || S.stopped) return;
      while (S.idx < S.chunks.length) {
        // only HORIZON_S ahead (a join from 0 of a long stream: never the whole ring at once; tick() goes on)
        if (!S.fresh && S.next > x.currentTime + HORIZON_S) break;
        const c = S.chunks[S.idx];
        if (S.skip > 0 && c.off + c.dur <= S.skip) { S.idx++; continue; }
        const jump = S.prev ? c.t0 - (S.prev.t0 + S.prev.dur) : 0;
        if (jump > 0.05 && S.rs) {                 // a jump in air time (a page's continuation): its own signal
          const rs = S.rs;
          put(rs.flush(), rs, true);
          S.rs = null;
          if (S.next >= x.currentTime + 0.02) S.next += Math.min(0.5, jump);
        }
        const lead = S.skip > c.off ? Math.min(c.dur, S.skip - c.off) : 0;
        S.skip = 0;
        if (!S.rs || S.rs.rate !== c.rate) {
          S.rs = Object.assign(C.Resampler(c.rate, x.sampleRate), { rate: c.rate });
          S.rsOff = c.off + lead;
        }
        put(S.rs.push(lead ? c.pcm.subarray(Math.round(lead * c.rate)) : c.pcm), S.rs);
        S.prev = c;
        S.idx++;
      }
      const now = x.currentTime;
      S.sources = S.sources.filter((s) => s.at + s.dur > now - 2);
      if ((S.end || S.closed) && S.idx >= S.chunks.length && !S.fin) {
        if (S.rs) { const rs = S.rs; put(rs.flush(), rs, true); S.rs = null; }
        S.fin = setTimeout(finish, Math.max(0, (S.next - x.currentTime) * 1000) + 60);
      }
    }
    function finish() {
      if (S.stopped || S.done) return;
      if (S.paused) { S.fin = 0; return; }
      S.done = true;
      position();
      stop(!S.end);                                 // closed, its end pending: its GET (a listener slot) let go now
      cb.ended({ played: S.played, gap: S.gap, failed: S.failed, outcome: S.end && S.end.outcome, end: S.end });
    }
    function take(m) {
      if (S.stopped) return;
      if (m.sid !== undefined) {                    // the header: the stream's start and the ring's first seq
        if (S.expect !== null) return;               // (the poll fallback sends it with every answer: the first counts)
        S.start = +m.start || 0;
        S.quiet = m.quiet_s;
        S.expect = Number.isInteger(m.first) && m.first > 0 ? m.first : 0;
        return;
      }
      if (m.seq !== undefined) {
        if (S.expect !== null && m.seq !== S.expect) { S.gap = true; S.seqGaps++; S.hole = C.firstHole(S.hole, C.holeAt(S.chunks, at)); }
        S.expect = m.seq + 1;
        let pcm = null;
        try { pcm = C.decodeChunk(m.codec, m.data); } catch (_) { S.bad++; }        // (bad base64: skipped, counted)
        const rate = C.CODECS[m.codec || "mulaw8k"];
        if (!pcm || !rate) {                                           // a codec this player doesn't know: a gap
          S.gap = true; S.seqGaps++; S.hole = C.firstHole(S.hole, C.holeAt(S.chunks, at)); return;
        }
        if (!S.start) S.start = +m.t0 || 0;
        const off = (+m.t0 || 0) - S.start;
        if (!S.chunks.length) {
          // the ring's front was trimmed: from the start, the beginning was never heard (its clip plays whole); from a
          // resume, what lies between is a gap. Where the first sample sits against the clips is the handoff's (firstOff)
          if (!(at > 0) && m.seq > 0) S.missedStart = true;
          else if (at > 0 && off > at + 0.3) { S.gap = true; S.hole = C.firstHole(S.hole, at); }
          if (!(at > 0)) S.firstOff = C.missedTo(off, S.quiet);
        }
        S.chunks.push({ seq: m.seq, t0: +m.t0, pcm, rate, dur: pcm.length / rate, off });
        S.lags.push([Date.now() / 1000, off]);      // (spread())
        S.arrived = Date.now();
        schedule();
        return;
      }
      if (m.closed) { S.closed = true; schedule(); return; }     // its audio complete, its end later (P25 emergencies)
      if (m.end) { S.end = m.end; if (cb.endInfo) cb.endInfo(m.end); schedule(); }
    }
    // (a closed stream's answer ends after {"closed": true}: its end comes in the push, never "lost" here)
    function lost() { if (!S.end && !S.stopped && !S.closed) take({ end: { outcome: "lost", clips: [] } }); }
    function fail(code) {
      if (S.stopped) return;
      S.failed = true;
      if (!S.started) { stop(false); cb.ended({ played: 0, failed: true, code, outcome: "", end: null }); return; }
      lost();
    }
    // one NDJSON line: a line that isn't JSON is skipped and counted (its chunk missing: the next one's seq says so),
    // never the end of the stream
    function line1(line) {
      let m;
      try { m = JSON.parse(line); } catch (_) { S.bad++; return null; }
      if (m && typeof m === "object") take(m);
      return m;
    }
    async function read() {
      let res;
      try {
        res = await fetch(`/api/live/${encodeURIComponent(sid)}?from=0&codecs=pcm16_8k`, { credentials: "same-origin", cache: "no-store",
                                                                           signal: ctrl ? ctrl.signal : undefined });
      } catch (_) { fail(0); return; }
      if (!res.ok) { fail(res.status); return; }
      if (!res.body || !res.body.getReader || typeof TextDecoder === "undefined") { poll(); return; }
      const rd = res.body.getReader(), dec = new TextDecoder();
      let buf = "";
      try {
        for (;;) {
          const { value, done } = await rd.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          let i;
          while ((i = buf.indexOf("\n")) >= 0) {
            const line = buf.slice(0, i);
            buf = buf.slice(i + 1);
            if (line.trim()) line1(line);
          }
        }
      } catch (_) { /* aborted, or the connection dropped */ }
      lost();                                       // closed without its end (a handover, a drain): lost
    }
    async function poll() {                         // no streaming fetch: what there is, every 300 ms
      let from = 0;
      while (!S.stopped && !S.end) {
        try {
          const r = await fetch(`/api/live/${encodeURIComponent(sid)}?from=${from}&wait=0&codecs=pcm16_8k`, { credentials: "same-origin", cache: "no-store" });
          if (!r.ok) { fail(r.status); return; }
          for (const line of (await r.text()).split("\n")) {
            if (!line.trim()) continue;
            const m = line1(line);
            if (m && m.seq !== undefined) from = m.seq + 1;
          }
        } catch (_) { fail(0); return; }
        await new Promise((ok) => setTimeout(ok, 300));
      }
    }
    // how it played here, for the hub's live lines, once (its stop, or the page leaving while it plays)
    function report() {
      if (!S.started || S.reported) return;
      S.reported = true;
      {
        S.spread = C.spreadOf(S.lags);
        const lead = C.leadNext(lead0, { underruns: S.underruns, spread: S.spread, chunks: S.chunks.length });
        learned(source, lead);
        // how it played here, for the hub's live lines (no person, no page: the stream's id and a few numbers; lead0_ms
        // the lead it started at, lead_ms the source's after it)
        qos.push({ sid, u: S.underruns, gap_ms: Math.round(S.silence * 1000), sg: S.seqGaps, bad: S.bad,
                   lead0_ms: Math.round(lead0 * 1000), lead_ms: Math.round(lead * 1000),
                   sp_ms: Math.round((S.spread || 0) * 1000), s: Math.round(position() * 10) / 10,
                   // ended here by a watchdog (#1051: a stuck stream rescued): "get" (its GET quiet GIVEUP_MS), "end"
                   // (its end known, END_WAIT_MS past its audio), "gone" (gone from the push, the same wait)
                   ...(S.gaveUp ? { gu: 1, why: S.gaveUp } : {}) });
        if (qos.length > QOS_MAX) qos.splice(0, qos.length - QOS_MAX);
      }
    }
    function stop(abort = true) {
      if (S.stopped) return;
      report();
      S.stopped = true;
      st.ticks.delete(tick);
      clearTimeout(S.fin);
      for (const s of S.sources) { try { s.src.stop(); } catch (_) { /* not started */ } }
      S.sources = [];
      if (abort && ctrl) ctrl.abort();
      try { g.disconnect(); } catch (_) { /* gone */ }
    }
    // while it plays (as an <audio>'s own timeupdate), ticked with the heartbeat's Worker timer (a hidden page's own
    // timers are throttled, up to once a minute): the elapsed time, a stall over STALL_MS (the clip covers it), a GET
    // given up, and its end once its audio has played out
    function tick() {
      if (S.stopped) return;
      if (!S.paused) {
        if (!S.end && !S.closed && S.chunks.length && S.idx >= S.chunks.length && x.currentTime >= S.next
            && Date.now() - S.arrived > STALL_MS) S.gap = true;      // ran dry for STALL_MS (never while audio is still buffered)
        schedule();
        // a dead or stalled GET (a half-open connection, a proxy that stopped passing it on): given up
        const dry = S.idx >= S.chunks.length && x.currentTime >= S.next;
        if (!S.end && !S.closed && dry && Date.now() - (S.arrived || S.born) > GIVEUP_MS) {
          S.gap = true;
          S.gaveUp = S.gaveUp || "get";
          if (ctrl) ctrl.abort();
          if (!S.chunks.length) { fail(0); return; }
          lost();
        }
        if ((S.end || S.closed) && S.idx >= S.chunks.length && !S.done && x.currentTime > S.next + 0.06) finish();
        if (S.stopped) return;
        cb.notify("timeupdate");
      }
    }
    st.ticks.add(tick);
    read();
    return {
      get state() { return S; },
      report,
      // s of audio it has and has not played yet: what is scheduled, and the chunks not resampled yet (HORIZON_S)
      ahead() {
        let n = Math.max(0, S.next - x.currentTime);
        for (let i = S.idx; i < S.chunks.length; i++) n += S.chunks[i].dur;
        return n;
      },
      position,
      gain(v) { g.gain.value = v; },
      pause() {
        if (S.paused || S.stopped) return;
        const at = position();
        for (const s of S.sources) { try { s.src.stop(); } catch (_) { /* not started */ } }
        S.sources = [];
        clearTimeout(S.fin);
        S.fin = 0;
        S.paused = true;
        S.skip = Math.max(at, 0.0001);
        S.idx = Math.max(0, S.chunks.findIndex((c) => c.off + c.dur > at));
        if (S.idx < 0) S.idx = S.chunks.length;
        S.next = 0;
        S.fresh = true;
        S.prev = null;
        S.rs = null;
      },
      resume() {
        if (S.stopped) return Promise.resolve();
        const go = () => { S.paused = false; S.fresh = true; schedule(); };
        // always asked to resume: a no-op when it runs, and it undoes a suspend still in flight (WebKit says
        // "running" until its suspend() settles: a stream scheduled then would be frozen under it)
        let p = null;
        try { p = x.resume(); } catch (_) { p = null; }
        if (x.state === "running" && !st.ctxSuspending) { if (p && p.catch) p.catch(() => null); go(); return Promise.resolve(); }
        return (p || Promise.reject(Object.assign(new Error("not allowed"), { name: "NotAllowedError" }))).then(() => {
          if (x.state !== "running") throw Object.assign(new Error("not allowed"), { name: "NotAllowedError" });
          go();
        });
      },
      stop,
    };
  }
  // One player's output: an <audio> element for a clip, or a LiveSink for a stream; the same events either way
  function Slot() {
    const el = new Audio(), hs = {};
    let sink = null, vol = 1, mut = false;
    const fire = (ev) => { for (const f of hs[ev] || []) f(); };
    for (const ev of ["ended", "error", "timeupdate"]) el.addEventListener(ev, () => { if (!sink) fire(ev); });
    const drop = () => { if (sink) { const s = sink; sink = null; s.stop(); } };
    return {
      el, fire,
      addEventListener(ev, f) { (hs[ev] = hs[ev] || []).push(f); },
      get sink() { return sink; },
      get currentTime() { return sink ? sink.position() : el.currentTime; },
      get volume() { return vol; },
      set volume(v) { vol = v; el.volume = v; if (sink) sink.gain(mut ? 0 : v); },
      get muted() { return mut; },
      set muted(m) { mut = m; el.muted = m; if (sink) sink.gain(m ? 0 : vol); },
      play() { return sink ? sink.resume() : el.play(); },
      pause() { if (sink) sink.pause(); else el.pause(); },
      loaded() { return !!sink || (!!el.getAttribute("src") && !el.src.startsWith("data:")); },
      setSrc(u) { drop(); el.src = u; },
      unlock() { drop(); el.src = SILENT; return el.play(); },
      clear() { drop(); el.pause(); el.removeAttribute("src"); el.load(); },
      attach(s) { drop(); el.pause(); sink = s; s.gain(mut ? 0 : vol); },
      detach() { drop(); },
    };
  }
  const a = Slot(), b = Slot();                    // a: the queue; b: a Priority one over a ducked Normal one
  const $id = (id) => document.getElementById(id);
  const now = () => (typeof serverNow === "function" ? serverNow() : Date.now() / 1000);

  function saveDevice() { write(DKEY, { on: st.on, volume: st.volume, muted: st.muted }); }
  // The Radio views (radio-views.js: the department's and this person's, in their order, the hidden ones left out):
  // Listening's groups are these, one thing with the rail's VIEWS. ourView: the seeded Our calls view (id "ours", its
  // name whatever it is now), shown or hidden; none (the department deleted it): Our calls only does nothing
  const RV = () => window.RadioViews || null;
  // Listening's list: the views the rail shows (a coded one with no channel in the tree: not there either)
  const views = () => (RV() ? RV().views().filter((v) => !RV().shows || !st.sources || RV().shows(v, st.sources)) : []);
  // what decides: every view, the shown ones in this person's order, then the hidden ones (hiding is display only)
  const ruleViews = () => {
    if (!RV()) return [];
    const a = RV().every();
    return [...a.filter((v) => !v.hidden), ...a.filter((v) => v.hidden)];
  };
  const ourView = () => (RV() ? RV().every().find((v) => v.id === "ours") || null : null);
  const choices = () => (ourView() ? st.p : { ...st.p, ours_only: false });
  const levelOf = (row) => C.level(row, choices(), ruleViews(), ourView());
  // what waits and what plays judged again, the dock, the panel and the rail's marks drawn again
  function rejudged() {
    if (st.p.live !== st.liveWas) {               // Live switched (here, the hub, another tab)
      st.liveWas = st.p.live;
      if (st.p.live) st.liveSince = now();         // from the next key-up: never one already on the air
      else liveCut();
    }
    C.rejudge(st.q, st.p, levelOf);
    st.mutedOwed = st.mutedOwed.filter((it) => (it.lvl = levelOf(it.row)) !== "off");   // (owed after a mute: as the queue)
    wantTick(true);
    if (st.cur && levelOf(st.cur.row) === "off") skip();     // what plays now was just turned off
    paint(true);
    if (st.panel) renderPanel();
    window.dispatchEvent(new CustomEvent("sizeup:listen-changed"));
  }
  function choicesChanged() {
    write(LKEY, st.p);
    if (window.MePrefs) MePrefs.changed(NS);
    rejudged();
  }
  // rules from before the views moved to theirs, once the department's views are known (the tree's)
  function migrated() {
    if (!RV() || !st.viewsKnown) return false;
    const m = C.migrate(st.p, RV().every().map((v) => v.id));
    if (m === st.p) return false;
    st.p = m;
    choicesChanged();
    return true;
  }
  if (window.MePrefs) {
    MePrefs.register(NS, {
      get: () => st.p,
      apply: (v) => { st.p = C.norm(v); write(LKEY, st.p); if (!migrated()) rejudged(); },
      // on the hub: this browser's copy is ours again (another tab may have written an older one meanwhile, ignored
      // here: its storage event then brings ours to it)
      saved: () => write(LKEY, st.p),
      hadLocal: !!local,
    });
  }
  // this browser's other tabs: a change there (a click, the hub's copy loaded) applies here at once, unless a change
  // of this tab's is not on the hub yet (a tab loading meanwhile writes the hub's older copy: never over this click)
  window.addEventListener("storage", (e) => {
    if (e.key !== LKEY || !e.newValue) return;
    if (window.MePrefs && MePrefs.pending && MePrefs.pending(NS)) return;
    let v;
    try { v = JSON.parse(e.newValue); } catch (_) { return; }
    const p = C.norm(v);
    if (JSON.stringify(p) === JSON.stringify(st.p)) return;
    st.p = p;
    rejudged();
  });
  // a view renamed, added, reordered, hidden (the rail's ✎, Settings > App > Radio > Views): Listening follows at once
  if (RV()) RV().onChange(() => { if (!migrated()) rejudged(); });

  // ---- playing -----------------------------------------------------------------------------------------------------
  function levels() {
    a.muted = b.muted = st.muted;
    const d = Date.now() < (st.duckUntil || 0) ? DUCK : 1;          // duck(): a console tone is sounding
    b.volume = st.volume * d;
    a.volume = (st.over ? st.volume * DUCK : st.volume) * d;
    const was = st.wasSilent;
    st.wasSilent = silent();                       // (first: unmuted() starts what is owed, which comes back here)
    if (st.wasSilent && !was) st.silentSince = now();   // (the page's clock: as every age here)
    if (st.wasSilent) { muteMark(a); muteMark(b); } else if (was) unmuted();
  }
  // muted or at volume 0 (never the duck): what plays is not heard
  const silent = () => st.muted || !(st.volume >= C.SILENT_VOL);
  // muted or at volume 0 while a stream or a clip plays (or as it starts playing: go): from here on it is not heard,
  // its first mute kept (a stream: L.mute, C.muteCut; a clip: it.muteAt, C.muteReplay). One paused (an interrupt, the
  // player's pause) is not playing: nothing yet
  function muteMark(el, go = false) {
    if (!silent()) return;
    const it = el === b ? st.over : st.cur, L = it && it.live;
    if (!it) return;
    if (L) {
      if (!el.sink || Number.isFinite(L.mute) || (!go && (el.sink.state.paused || it.stopped))) return;
      L.mute = Math.max(0, +el.currentTime || 0);
    } else if (!Number.isFinite(it.muteAt) && (go || (!el.el.paused && !it.stopped))) {
      it.muteAt = Math.max(0, +el.el.currentTime || 0);       // (before a resume's seek: 0; muteReplay floors at from)
    }
  }
  // sound back: a clip still here goes back to 0.5 s before its mute (whole when muted from its start) and plays on
  // from there at once; one that ended muted goes to the head of its queue (owed: never too old), earliest first
  function unmuted() {
    for (const [el, it] of [[a, st.cur], [b, st.over]]) {
      if (!it || it.live || !Number.isFinite(it.muteAt)) continue;
      const r = C.muteReplay(it.muteAt, el.el.duration, it.from);
      delete it.muteAt;
      if (r !== null) { try { el.el.currentTime = r; } catch (_) { /* not loaded: from where it is */ } }
    }
    // a mute longer than max_age: the owed Normal ones too old let go first, as after a pause (C.muteStale)
    if (now() - (st.silentSince || now()) > st.p.max_age) {
      const t = now(), old = (it) => !!(it && it.muteOwed && C.muteStale(it, t, st.p));
      const keep = (it) => { if (!old(it)) return true; C.gone(st.q, it); return false; };
      st.mutedOwed = st.mutedOwed.filter(keep);
      st.q.nq = st.q.nq.filter(keep);
      if (st.q.paused && !keep(st.q.paused)) st.q.paused = null;
    }
    const owed = st.mutedOwed.splice(0).sort((x, y) => y.start - x.start);
    for (const it of owed) {
      it.owed = true;
      (it.lvl === "priority" ? st.q.pq : st.q.nq).unshift(it);
    }
    if (owed.length && !st.cur && !st.over) pump();
    else if (owed.length) priorityOver();          // an owed Priority one over a Normal one, as any Priority one
  }
  // a clip that ended, or is dropped (too old after an interrupt), while muted, its mute before its last 0.25 s: owed
  // from there once sound is back (true). A skip never comes here: a skipped one is never owed
  function mutedEnd(el, it) {
    if (!it || it.live || !Number.isFinite(it.muteAt)) return false;
    const r = C.muteReplay(it.muteAt, el.el.duration, it.from);
    delete it.muteAt;
    if (r === null) return false;
    it.at = r;
    it.dur = el.el.duration;
    it.muteOwed = true;
    st.mutedOwed.push(it);
    return true;
  }
  // a clip played muted going back to the queue (sound refused, a sign-in lost): it plays again from its mute, never
  // from where it got to under it, and is never too old meanwhile (owed)
  function muteFold(el, it) {
    if (!it || it.live || !Number.isFinite(it.muteAt)) return;
    const r = C.muteReplay(it.muteAt, el.el.duration, it.from);
    delete it.muteAt;
    if (r === null) return;
    it.at = Math.min(+it.at || 0, r);
    it.dur = el.el.duration;
    it.owed = it.muteOwed = true;
  }
  // The console's own tone (a new county-feed incident, radio.js): the player stays on, quieter for ms, then back.
  function duck(ms) {
    st.duckUntil = Date.now() + ms;
    levels();
    setTimeout(levels, ms + 30);
  }
  function url(t) {
    const u = `/api/audio/${encodeURIComponent(t.id)}.wav`;
    return t.voice_at > 0 ? `${u}#t=${Number(t.voice_at).toFixed(2)}` : u;      // a page: from where the voice starts
  }
  const loaded = (el) => el.loaded();             // a clip or a stream (not the unlock, not none)
  const free = () => st.on && st.armed && !st.held && !st.manual && !st.paused;
  // Not allowed sound (a browser's autoplay rule, Safari after a long idle): what plays goes back in the queue where it
  // was (a Priority one first, a Normal one to resume), and it waits for the click (Tap for sound)
  function requeue() {
    if (st.over) { const it = st.over; it.at = b.currentTime || 0; muteFold(b, it); b.pause(); b.detach(); st.over = null; st.q.pq.unshift(it); }
    if (st.cur) {
      const it = st.cur;
      it.at = a.currentTime || 0;
      muteFold(a, it);
      it.stopped = false;
      a.pause();
      a.detach();
      st.cur = null;
      st.q.playing = null;
      if (it.lvl === "priority") st.q.pq.unshift(it);
      else {
        if (st.q.paused) { st.q.nq.push(st.q.paused); st.q.nq.sort((x, y) => x.start - y.start); }
        st.q.paused = it;
      }
    }
    levels();
  }
  function block() {
    st.blocked = true;
    st.armed = false;
    requeue();
    paint();
  }
  // every play: a refusal that isn't the clip replaced (AbortError) or not loading (its error event) is the browser's
  function play(el) {
    const it = el === b ? st.over : st.cur;
    if (it && it.live && it.live.end && !it.live.finished) endWatch(it.live);
    muteMark(el, true);
    const p = el.play();
    if (p && p.then) p.then(() => { if (st.blocked) { st.blocked = false; paint(); } }).catch((e) => {
      if (e && (e.name === "AbortError" || e.name === "NotSupportedError")) return;
      block();
    });
  }
  function start(el, it, at = 0) {
    if (it.live) {
      const L = it.live;
      L.started = true;
      const s = LiveSink(L.sid, at, {
        notify: (ev) => { if (el.sink === s) el.fire(ev); },
        first: (ms) => { if (!st.firstAudible[L.sid]) st.firstAudible[L.sid] = ms; },
        endInfo: (end) => { if (!L.end) L.end = end; settle(L); },   // dropped: stopped now; else the watch
        ended: (info) => {
          if (el.sink !== s) return;
          L.played = Math.max(L.played || 0, info.played || 0);
          L.gap = L.gap || !!s.state.gap;
          L.hole = C.firstHole(L.hole, s.state.hole);
          L.missedStart = L.missedStart || !!s.state.missedStart;
          if (s.state.firstOff !== undefined && L.firstOff === undefined) L.firstOff = s.state.firstOff;
          if (info.failed && !s.state.started) L.failed = true;
          else if (info.outcome === "lost") L.gap = true;    // cut short here (its ring gone): never "heard whole"
          else L.done = true;
          el.fire("ended");
        },
      }, L.row.kind, L.row.source);
      el.attach(s);
      it.at = 0;
      levels();
      play(el);
      return;
    }
    st.played.push({ row: it.row, at: now() });   // (a stream that comes after its clip never plays it again)
    if (st.played.length > 50) st.played.shift();
    el.setSrc(url(it.row));
    it.from = at;                                  // (muteReplay: muted from here, it plays from here again)
    if (at > 0) el.el.addEventListener("loadedmetadata", () => { try { el.el.currentTime = at; } catch (_) { /* from the start */ } }, { once: true });
    it.at = 0;
    levels();
    play(el);
  }
  // A stream that stopped playing here (its end, a skip, a stop): what it covered, then its clips decided once its end
  // is known (settle)
  function liveStopped(el, it, how) {
    const L = it && it.live;
    if (!L) return;
    if (el.sink) {
      const S = el.sink.state;
      L.played = Math.max(L.played || 0, el.currentTime || 0);
      L.gap = L.gap || !!S.gap;
      L.hole = C.firstHole(L.hole, S.hole);
      L.missedStart = L.missedStart || !!S.missedStart;
      if (S.firstOff !== undefined && L.firstOff === undefined) L.firstOff = S.firstOff;
    }
    if (how === "skip") L.skipped = true;
    if (how === "cut") L.gap = true;               // Live off: cut short here, its clips from where it stopped
    el.detach();
    L.finished = true;
    settle(L);
  }
  function pump() {
    if (!free() || st.cur || st.over) return paint();
    if (pendBlocks()) return paint();
    const it = C.next(st.q, now(), st.p);
    if (!it) { st.q.playing = null; return paint(); }
    st.cur = it;
    st.q.playing = it;
    start(a, it, it.at || 0);
    return paint();
  }
  // A Priority one waiting while a Normal one plays: over it on the second element, the Normal one paused where it is
  // (interrupt) or on, quieter (duck); queue: it waits its turn
  function priorityOver() {
    if (!free() || !st.cur || st.cur.lvl === "priority" || st.over || !st.q.pq.length || st.p.mode === "queue") return false;
    const it = C.nextP(st.q);
    if (!it) { paint(); return false; }
    if (st.p.mode === "interrupt") { a.pause(); st.cur.stopped = true; }
    st.over = it;
    start(b, st.over, st.over.at || 0);
    paint();
    return true;
  }
  function ended(el) {
    if (!loaded(el)) return;
    const was = el === b ? st.over : st.cur;
    if (was && was.live) liveStopped(el, was, "end");
    else mutedEnd(el, was);
    if (el === b) return overDone();
    st.cur = null;
    st.q.playing = null;
    if (st.over) return paint();                  // the Priority one over it finishes first
    return pump();
  }
  // The Priority one over a Normal one is done (or skipped): the next Priority one over it, else the Normal one again
  // (an interrupted one resumes where it stopped, unless too old). Held, paused or signed out: nothing starts
  function overDone() {
    st.over = null;
    levels();
    if (!free()) return paint();
    const nx = st.cur && C.nextP(st.q);
    if (nx) { st.over = nx; start(b, st.over, st.over.at || 0); return paint(); }
    if (!st.cur) return pump();
    if (st.cur.stopped) {
      st.cur.stopped = false;
      if (C.stale(st.cur, now(), st.p)) {                                        // too old now: dropped
        a.pause();
        liveStopped(a, st.cur, "skip");
        if (!mutedEnd(a, st.cur)) C.gone(st.q, st.cur);   // (played muted partway: owed from its mute, never lost)
        st.cur = null;
        st.q.playing = null;
        return pump();
      }
      play(a);
    }
    return paint();
  }
  // After a hold, a pause or a sign-in: what was playing goes on (a Priority one that came meanwhile first, as chosen).
  // After a pause or a hold (st.hadHold; not a re-arm or a sign-in alone) what got too old meanwhile is dropped first
  // (C.expire): what plays, what waits. Never a stream still on the air (the present)
  function resume() {
    if (!free()) return paint();
    const held = st.hadHold;
    st.hadHold = false;
    if (held) expireHeld();
    if (st.over) { play(b); if (st.cur && !st.cur.stopped) play(a); return paint(); }
    if (st.cur && st.cur.stopped) return overDone();
    if (st.cur) { if (!priorityOver()) play(a); return paint(); }
    return pump();
  }
  function expireHeld() {
    const t = now(), p = st.p, onAir = (it) => !!(it.live && !it.live.end);
    const old = (it) => !onAir(it) && (C.stale(it, t, p) || C.heldStale(it, t, p));
    dropLive(C.expire(st.q, t, p), "dropped");
    // (one playing muted when the pause came: owed from its mute, the mute's rule decides it on unmute, mutedEnd)
    if (st.over && old(st.over)) { b.pause(); liveStopped(b, st.over, "skip"); if (!mutedEnd(b, st.over)) C.gone(st.q, st.over); st.over = null; }
    if (st.cur && old(st.cur)) {
      a.pause();
      liveStopped(a, st.cur, "skip");
      if (!mutedEnd(a, st.cur)) C.gone(st.q, st.cur);
      st.cur = null;
      st.q.playing = null;
    }
  }
  a.addEventListener("ended", () => ended(a));
  b.addEventListener("ended", () => ended(b));
  // A clip that won't load: the next one, unless the sign-in ended (#818): then it waits, first, until signed in again
  function failed(el) {
    if (!loaded(el)) return;
    const it = el === a ? st.cur : st.over, gen = st.gen;
    if (!it) return;
    if (!window.SessionWatch) { ended(el); return; }
    muteFold(el, it);
    if (el === a) { st.cur = null; st.q.playing = null; } else st.over = null;
    st.held = true;
    wantTick(true);                                // held: no live demand (the admin, #986 option b)
    paint();
    SessionWatch.check()
      .then((s) => {
        if (s !== "out") return null;
        st.hadHold = true;                         // signed out: a hold (what got too old meanwhile goes on resume)
        const back = it.lvl === "priority" ? it : { ...it, lvl: "priority" };
        back.owed = true;                          // (#818: the clip the sign-in held plays once signed in again)
        if (st.gen === gen && st.on) st.q.pq.unshift(back);
        return SessionWatch.whenIn();
      })
      .catch(() => null)
      .then(() => {
        st.held = false;
        wantTick(true);
        levels();
        if (el !== b) return resume();
        // (the second element's: overDone, not resume; the hold applies here too, never left for a later re-arm)
        if (free() && st.hadHold) { st.hadHold = false; expireHeld(); }
        return overDone();
      });
  }
  a.addEventListener("error", () => failed(a));
  b.addEventListener("error", () => failed(b));
  // elapsed: from the audio's own clock, drawn only when the second changes (no timer of our own)
  function tick() {
    const el = st.over ? b : a, it = st.over || st.cur;
    const t = it ? fmtS(el.currentTime - (it.row.voice_at > 0 ? +it.row.voice_at : 0)) : "";
    if (t === st.elapsed) return;
    st.elapsed = t;
    const n = $id("lp-elapsed");
    if (n) n.textContent = t;
  }
  a.addEventListener("timeupdate", tick);
  b.addEventListener("timeupdate", tick);
  const fmtS = (s) => { s = Math.max(0, Math.floor(s || 0)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };

  // A clip played by hand (cad.js's player, any row's ▶): the live one holds until it ends or is paused
  function manualHold(on) {
    if (on === st.manual) return;
    st.manual = on;
    wantTick(true);
    if (on) {                                     // both paused where they are
      st.hadHold = true;
      if (st.cur) a.pause();
      if (st.over) b.pause();
      paint();
      return;
    }
    resume();
  }
  if (typeof player !== "undefined" && player && player.addEventListener) {
    player.addEventListener("play", () => manualHold(true));
    for (const ev of ["pause", "ended", "error", "emptied"]) player.addEventListener(ev, () => manualHold(false));
  }

  // ---- what arrives ------------------------------------------------------------------------------------------------
  function offer(rows) {
    const t0 = now();
    let act = "none";
    for (const t of [...rows].sort((x, y) => x.start - y.start)) {
      if (t.kind === "note" || !t.id) continue;
      const owe = carried(t);                                                    // a reload cut it: it plays
      if (t.start < st.since - NEW_SLACK_S && !owe) { st.q.seen.add(t.id); continue; }    // from before it was armed: never
      if (t.status === "no_speech") { st.q.seen.add(t.id); continue; }            // a key-up
      if (t.has_audio === false) continue;                                       // its audio isn't here yet: next time
      if (st.q.seen.has(t.id)) continue;
      if (C.lostHeard(t, st.losts, [...st.live.keys()]) || C.lostCovered(t, st.losts, Date.now(), LOST_KEEP_MS)) {
        // its closed stream was heard whole, or its stream (its sid) ended lost here after live covered it
        st.q.seen.add(t.id);
        const lost = C.lostOf(t, st.losts);
        if (lost) lost.used = true;
        if (owe) carryDone(owe);
        continue;
      }
      const pend = pendOf(t);
      if (pend) st.pend = st.pend.filter((x) => x !== pend);
      if (beforeNow(t, t0)) { st.q.seen.add(t.id); C.gone(st.q, t, "skipped"); if (owe) carryDone(owe); continue; }
      const L = holder(t);
      if (L) { if (!st.waits.some((h) => h.row.id === t.id)) st.waits.push({ row: t, L, at: t0 }); continue; }
      const at = st.resumeAt[t.id] || C.lostAt(t, st.losts);
      delete st.resumeAt[t.id];
      const lost = C.lostOf(t, st.losts);
      if (lost) lost.used = true;                   // its clip came (a reload doesn't carry it again)
      if (owe) carryDone(owe);
      const r = C.add(st.q, { id: t.id, start: t.start, lvl: levelOf(t), row: t, at, owed: !!owe, arr: t0 }, t0, st.p);
      if (r === "interrupt" || r === "duck" || (r === "play" && act === "none")) act = r;
    }
    if (act === "interrupt" || act === "duck") priorityOver();
    pump();
  }
  // a row a reload cut (st.carry): {clip} or {stream}; null: none (or the carry too old)
  function carried(t) {
    const c = carryNow();
    if (!c) return null;
    const clip = c.clips.find((x) => x.id === t.id);
    if (clip) return { clip };
    const stream = C.lostOf(t, c.streams);
    return stream ? { stream } : null;
  }
  // the carry, its items older than CARRY_MS let go
  function carryNow() {
    const c = st.carry;
    if (!c) return null;
    c.streams = c.streams.filter(fresh);
    c.clips = c.clips.filter(fresh);
    if (!c.streams.length && !c.clips.length) st.carry = null;
    return st.carry;
  }
  function carryDone(k) {
    if (!st.carry) return;
    st.carry.clips = st.carry.clips.filter((x) => x !== k.clip);
    st.carry.streams = st.carry.streams.filter((x) => x !== k.stream);
    if (!st.carry.clips.length && !st.carry.streams.length) st.carry = null;
  }
  // Leaving (a reload, a new build's reload): what this tab owes, for the page that comes next (st.carry)
  function carrySave() {
    try {
      if (!st.on) { sessionStorage.removeItem(CARRY_KEY); return; }
      const streams = [], clips = [], at = Date.now(), t0 = now();
      const c = carryNow();                         // (first: their own first time kept)
      if (c) { streams.push(...c.streams); clips.push(...c.clips); }
      const elOf = (L) => (st.over && st.over.live === L ? b : st.cur && st.cur.live === L ? a : null);
      for (const L of st.live.values()) {           // taken here (playing, queued, clip only) and not decided yet
        if (L.settled || (L.off && !L.clipOnly)) continue;
        // clip only: owed only while its clip is still on its way (one come is queued, playing or played: a clip)
        if (L.clipOnly && (!st.pend.some((x) => x.L === L) || clipHere(L, t0))) continue;
        const el = elOf(L);
        let played = L.played || 0;
        if (el && el.sink) {
          const S = el.sink.state;
          played = Math.max(played, el.currentTime || 0);
          L.gap = L.gap || !!S.gap;
          L.hole = C.firstHole(L.hole, S.hole);
          L.missedStart = L.missedStart || !!S.missedStart;
          if (S.firstOff !== undefined && L.firstOff === undefined) L.firstOff = S.firstOff;
        }
        // heard live to its end, its end not here yet (closed): heard whole, its clip never played again
        streams.push({ sid: L.sid, source: L.row.source, start: L.row.start, t: at, whole: C.heardWhole(L),
                       played: L.started && !C.joinedLate(L) ? C.heardTo({ played, hole: L.hole, mute: L.mute }) : 0, hole: C.firstHole(L.hole) });
      }
      for (const l of st.losts) {                   // lost here, its clip not come yet
        if (l.used || l.carried || l.whole || l.o === "dropped" || !(at - (l.at || 0) < CARRY_MS)) continue;
        streams.push({ sid: l.sid, source: l.source, start: l.start, played: C.heardTo(l), hole: C.firstHole(l.hole), t: l.at });
      }
      const clip = (it, t) => {
        if (it && !it.live && it.id && it.row) clips.push({ id: it.id, source: C.sourceOf(it.row), start: +it.row.start || 0, at: t || 0, t: at });
      };
      // (a clip played muted: from where its mute says, muteReplay; heard to its end: as before)
      const from = (it, el) => {
        const r = it && !it.live ? C.muteReplay(it.muteAt, el.el.duration, it.from) : null;
        return r === null ? el.currentTime : r;
      };
      if (!st.manual) { clip(st.cur, from(st.cur, a)); clip(st.over, from(st.over, b)); }
      for (const it of [st.q.paused, ...st.q.pq, ...st.q.nq, ...st.mutedOwed]) clip(it, it && it.at);
      const uniq = (xs, k) => xs.filter((x, i) => xs.findIndex((y) => k(y) === k(x)) === i).slice(0, CARRY_MAX);
      const out = { streams: uniq(streams, (x) => x.sid || `${x.source}@${x.start}`), clips: uniq(clips, (x) => x.id) };
      if (out.streams.length || out.clips.length) sessionStorage.setItem(CARRY_KEY, JSON.stringify(out));
      else sessionStorage.removeItem(CARRY_KEY);
    } catch (_) { /* no sessionStorage: nothing carried */ }
  }
  window.addEventListener("pagehide", carrySave);
  window.addEventListener("pageshow", (e) => {      // back from the back/forward cache: this page goes on, nothing to take
    if (e.persisted) { try { sessionStorage.removeItem(CARRY_KEY); } catch (_) { /* none */ } }
  });
  // A stream on the air on a channel this tab hears (on, allowed sound): its clip is owed even when not taken live here
  function onAir() {
    if (!st.on || !st.armed) return false;
    const la = (typeof cad !== "undefined" && cad.state && cad.state.live_audio) || null;
    return ((la && la.streams) || []).some((s) => s && s.sid && !s.ended && levelOf(C.liveRow(s)) !== "off");
  }
  // A new stream whose clip is already here: one playing (or played in the last minute) means the stream is not played
  // (the clip is what was heard); one waiting in the queue moves to the stream's waits (its end decides it)
  const sameTx = (L, row) => row.id === L.sid
    || (C.sourceOf(row) === L.row.source && +row.start >= L.row.start - 0.05 && +row.start <= L.row.start + 1.3);
  // its clip is here already (playing, paused, waiting, or played in the last minute): no place to keep for it
  const clipHere = (L, t0) => [st.cur, st.over, st.q.paused, ...st.q.pq, ...st.q.nq]
    .some((it) => it && !it.live && it.row && sameTx(L, it.row)) || st.played.some((p) => t0 - p.at < 60 && sameTx(L, p.row));
  function clipFirst(L, t0) {
    // this transmission's own clip: its id is the stream's (airband, an FM clip with nothing cut), or, an MDC burst
    // trimmed off an FM clip's front, it starts just after the stream on its source (fm.py: an APX pre-ID 0.3-0.8 s in,
    // a ~0.18 s burst and a frame: up to ~1.1 s). An earlier exchange on the channel (a fast reply) started before the
    // stream: never it
    const same = (row) => sameTx(L, row);
    const mine = (it) => it && !it.live && it.row && same(it.row);
    // playing, paused partway (a Normal one a Priority one interrupted) or played: it was heard, the stream is not played
    if (mine(st.cur) || mine(st.over) || mine(st.q.paused)
        || st.played.some((p) => t0 - p.at < 60 && same(p.row))) return true;
    const moved = [...st.q.pq, ...st.q.nq].filter(mine);
    if (!moved.length) return false;
    st.q.pq = st.q.pq.filter((it) => !moved.includes(it));
    st.q.nq = st.q.nq.filter((it) => !moved.includes(it));
    for (const it of moved) {
      st.q.seen.delete(it.id);                     // (offered again at the stream's end)
      st.waits.push({ row: it.row, L, at: t0 });
    }
    return false;
  }
  // the live stream a radio log row waits for (it may be its clip): one this tab plays or queued, not settled yet
  function holder(t) {
    // (its own stream, by its sid, before any other on its source: a P25 part's clip may come before its end)
    for (const L of st.live.values()) if (!L.settled && !L.off && L.sid === t.id) return L;
    for (const L of st.live.values()) if (!L.settled && !L.off && C.holds(t, L)) return L;
    return null;
  }

  // ---- live streams (#986) ---------------------------------------------------------------------------------------------
  // (a context suspended while idle still counts: a stream resumes it)
  const liveOk = () => !!(st.hubLive && actx && (actx.state === "running" || (st.ctxOk && actx.state === "suspended"))
                          && window.fetch && typeof atob === "function");
  // The push's live_audio: a new stream is a queue item at its key-up (Listening's levels as any row's); its end decides
  // its clips (settle); one gone from the push without an end (a hub handover) is lost
  function onLive() {
    const la = (typeof cad !== "undefined" && cad.state && cad.state.live_audio) || null;
    const was = st.hubLive;
    st.hubLive = !!(la && la.on);
    if (was !== st.hubLive) wantTick(true);
    if (!st.on || !st.armed) return;
    const t0 = now(), here = new Set();
    let act = "none";
    for (const s of (la && la.streams) || []) {
      if (!s || !s.sid) continue;
      here.add(s.sid);
      let L = st.live.get(s.sid);
      if (!L) {
        // its clip, as before; paused or held here: clips until the next transmission after it goes on again
        // Live off: clips only; on again: from the next key-up
        if (s.ended || +s.start < st.since - NEW_SLACK_S || !liveOk() || st.paused || st.held || st.manual
            || !st.p.live || +s.start < st.liveSince) continue;
        // heard (or cut) on this tab before a reload: its clip is owed (st.carry), never its ring again from the start
        if (st.cutSids.has(s.sid)) continue;
        L = { sid: s.sid, row: C.liveRow(s), started: false, played: 0, at: t0 };
        st.live.set(s.sid, L);
        const lvl = levelOf(L.row);
        if (lvl === "off") { L.off = true; continue; }
        // the player busy at its level: its clip, never the stream late (LIVE_ONLY_WHEN_FREE)
        if (LIVE_ONLY_WHEN_FREE && !liveNow(lvl, act)) {
          L.off = L.clipOnly = true;
          if (!clipHere(L, t0)) st.pend.push({ L, lvl, start: L.row.start });   // its clip's place, until it comes
          continue;
        }
        // its clip came first (a short transmission: the events lane goes before the live lane): playing or played,
        // the stream is not played too; waiting in the queue, the clip waits for the stream's end instead
        if (clipFirst(L, t0)) { L.off = true; continue; }
        const r = C.add(st.q, { id: L.row.id, start: L.row.start, lvl, row: L.row, live: L, arr: t0 }, t0, st.p);
        if (r === "none") { L.off = true; continue; }
        if (r === "interrupt" || r === "duck" || (r === "play" && act === "none")) act = r;
      }
      if (s.closed) L.closed = true;
      if (s.ended && !L.settled) {                  // (the hub's word beats a "lost" guessed here)
        if (!L.end || (L.end.outcome === "lost" && s.ended.outcome !== "lost")) L.end = s.ended;
        if (!L.endAt) L.endAt = t0;
        settle(L);
      }
    }
    for (const L of st.live.values()) {
      if (!here.has(L.sid) && !L.end) { L.end = { outcome: "lost", clips: [] }; L.gone = true; settle(L); }
      if (L.settled && t0 - L.at > 180) st.live.delete(L.sid);
    }
    pendSweep(t0);
    // rows held too long (a stream whose end never came here): offered as any other, and their stream, if it hasn't
    // started, leaves the queue (only one of the two plays). One playing now keeps its rows waiting for its end.
    // (a closed stream's rows wait for its end as long as the hub does: CLOSED_HOLD_S, 180 s, and a margin)
    const playingNow = (L) => L.started && !L.finished;
    const old = st.waits.filter((h) => t0 - h.at > (h.L.closed ? CLOSED_WAIT_S : HELD_MAX_S) && !playingNow(h.L));
    if (old.length) {
      st.waits = st.waits.filter((h) => !old.includes(h));
      for (const L of new Set(old.map((h) => h.L))) {
        L.settled = true;
        cutOk(L, old.filter((h) => h.L === L).map((h) => h.row));
        const keep = (it) => !(it && it.live === L);
        st.q.pq = st.q.pq.filter(keep);
        st.q.nq = st.q.nq.filter(keep);
        if (st.q.paused && !keep(st.q.paused)) st.q.paused = null;
      }
      offer(old.map((h) => h.row));
    }
    if (act === "interrupt" || act === "duck") priorityOver();
    pump();
  }
  // A new stream of this level can play at once: nothing playing or waiting (nor a stream just taken in this push,
  // act), or a Priority one over a Normal one as chosen (interrupt / duck), nothing over it already
  // A clip still on its way (a clip-only stream's, st.pend) counts as waiting: a Priority one's for every stream, a
  // Normal one's for a Normal stream (a Priority stream goes ahead of Normal traffic)
  function liveNow(lvl, act) {
    const pendP = st.pend.some((x) => x.lvl === "priority"), pendN = st.pend.length > 0;
    const waiting = st.q.pq.length || st.q.nq.length || st.q.paused || pendP || (lvl !== "priority" && pendN);
    if (!st.cur && !st.over) return !waiting && act === "none";
    return lvl === "priority" && !st.over && st.cur && st.cur.lvl !== "priority" && st.p.mode !== "queue"
      && !st.q.pq.length && !pendP && act === "none";
  }
  // A clip-only stream's clip came (named by the stream's sid, as a P25 clip is; its id among the stream's end.clips;
  // or, its end not known yet, a row on its source starting with it: clipFirst's window), or none ever will (its end
  // was noise): its place is let go. One that never comes is let go HELD_MAX_S after the stream's end (CLOSED_WAIT_S
  // after its start without one: the station gone), counted (clipsMissed) and said in the console, so nothing waits
  // for ever and nothing goes unnoticed
  function pendOf(t) {
    return st.pend.find((x) => {
      const L = x.L, ids = L.end && (L.end.clips || []).map((c) => c && c.id);
      if (t.id === L.sid) return true;                                       // a P25 clip is named by its stream's sid
      if (ids && ids.length) return ids.includes(t.id);
      return C.sourceOf(t) === L.row.source && +t.start >= L.row.start - 2.5 && +t.start <= L.row.start + 1.3;
    }) || null;
  }
  function pendSweep(t0) {
    const n = st.pend.length;
    st.pend = st.pend.filter((x) => {
      const L = x.L;
      if (L.end && L.end.outcome === "dropped") return false;                // noise: no clip comes
      const late = L.end ? t0 - (L.endAt || t0) > HELD_MAX_S : t0 - L.at > CLOSED_WAIT_S;
      if (late) {
        st.clipsMissed++;
        console.info(`live: no clip came for ${L.sid} (${L.end ? L.end.outcome : "no end"}); its place let go`);
      }
      return !late;
    });
    if (st.pend.length !== n) pump();
  }
  // the queue's next waits for a clip on its way that came on air before it, at its level (air-time order)
  function pendBlocks() {
    if (!st.pend.length) return false;
    const first = (lvl) => st.pend.filter((x) => x.lvl === lvl).reduce((m, x) => Math.min(m, x.start), Infinity);
    if (st.q.pq.length) return first("priority") < st.q.pq[0].start;
    if (st.q.paused) return false;                                             // (begun: it goes on)
    return st.q.nq.length > 0 && first("normal") < st.q.nq[0].start;
  }
  // The push says this stream ended (or it is gone) while it plays here: its GET should bring the end; if it hasn't
  // finished END_WAIT_MS past what it has buffered (its GET dead or stalled), it is ended here, as cut short (lost):
  // the player moves on, and its clip, if one comes, plays from where live stopped. A GET that brought more chunks
  // since the watch was set is neither (#1250: a stream resumed, or queued, whose end is known already has nothing
  // buffered until its GET answers; judged then, it was cut END_WAIT_MS in): judged again from what it has now
  function endWatch(L) {
    if (L.watch) return;
    const el = st.over && st.over.live === L ? b : a;
    const left = el.sink && actx ? el.sink.ahead() : 0;
    const sink = el.sink, had = sink ? sink.state.chunks.length : 0;
    L.watch = setTimeout(() => {
      const on = st.over && st.over.live === L ? b : st.cur && st.cur.live === L ? a : null;
      if (L.finished || L.settled) return;
      if (!on) { L.watch = 0; return; }           // back in the queue: judged again when it plays on (play)
      // under a Priority one, or paused (held, a hand play): judged again when it plays on (play)
      if ((st.over && on === a) || (on.sink && on.sink.state.paused)) { L.watch = 0; return; }
      // (resumed since, its GET a new one: what was measured is gone)
      if (on.sink && (on.sink !== sink || on.sink.state.chunks.length > had)) { L.watch = 0; endWatch(L); return; }
      L.gap = true;
      if (on.sink) on.sink.state.gaveUp = on.sink.state.gaveUp || (L.gone ? "gone" : "end");
      ended(on);
    }, left * 1000 + END_WAIT_MS);
  }
  // A stream's clips decided, once its end is known and it is not playing here any more: heard live (never played
  // again), from where live stopped, or as any clip; dropped: out of the queue (and stopped), no clip
  function settle(L) {
    if (L.settled || !L.end) return;
    const playing = !L.finished && ((st.cur && st.cur.live === L) || (st.over && st.over.live === L));
    if (playing) {                                            // what it covered so far (a stop below: from there)
      const el = st.over && st.over.live === L ? b : a;
      if (el.sink) L.played = Math.max(L.played || 0, el.currentTime || 0);
    }
    if (playing && L.end.outcome !== "dropped") { endWatch(L); return; }   // its own end comes through the stream
    //                                                                          (liveStopped), or the watch ends it
    if (L.started && !L.finished && !playing && L.end.outcome !== "dropped") {
      // queued after it started (interrupted, signed out): it resumes from the ring while that is kept
      const waiting = [...st.q.pq, ...st.q.nq, st.q.paused].some((it) => it && it.live === L);
      if (waiting) return;
    }
    const h = C.handoff(L, L.end);
    L.settled = true;
    for (const id of h.heard) st.q.seen.add(id);
    Object.assign(st.resumeAt, h.resume);
    if ((L.end.outcome === "lost" || L.end.outcome === "dropped") && L.started && L.played > 0) {
      // (its beginning never played here: the clip whole, lostAt 0)
      st.losts.push({ sid: L.sid, source: L.row.source, start: L.row.start, played: C.joinedLate(L) ? 0 : C.heardTo(L),
                      hole: C.firstHole(L.hole), whole: C.heardWhole(L), o: L.end.outcome, at: Date.now() });
      if (st.losts.length > 20) st.losts.shift();
    }
    if (h.dequeue) {
      const keep = (it) => !(it && it.live === L);
      st.q.pq = st.q.pq.filter(keep);
      st.q.nq = st.q.nq.filter(keep);
      if (st.q.paused && !keep(st.q.paused)) st.q.paused = null;
    }
    const mine = st.waits.filter((x) => x.L === L);
    st.waits = st.waits.filter((x) => x.L !== L);
    if (h.stop && st.over && st.over.live === L) { b.clear(); overDone(); }
    else if (h.stop && st.cur && st.cur.live === L) { a.clear(); st.cur = null; st.q.playing = null; if (!st.over) pump(); }
    if (mine.length) { cutOk(L, mine.map((x) => x.row)); offer(mine.map((x) => x.row)); }
    else paint();
  }
  // Live off: every stream here stops at once; its clips play from where live stopped (settle: its end's clips, or
  // lostAt when it ends lost), one never started leaves the queue (its clip plays whole). Nothing more is fetched live
  function liveCut() {
    const isLive = (it) => !!(it && it.live);
    const q = st.q, queued = [...q.pq, ...q.nq, q.paused].filter(isLive);
    q.pq = q.pq.filter((it) => !isLive(it));
    q.nq = q.nq.filter((it) => !isLive(it));
    if (isLive(q.paused)) q.paused = null;
    let cur = false, over = false;
    if (isLive(st.cur)) { a.pause(); liveStopped(a, st.cur, "cut"); st.cur = null; st.q.playing = null; cur = true; }
    if (isLive(st.over)) { b.pause(); liveStopped(b, st.over, "cut"); over = true; }
    const rows = [];
    for (const it of queued) {
      const L = it.live;
      if (L.started) {                               // interrupted partway: cut where it stopped
        L.played = Math.max(L.played || 0, it.at || 0);
        L.gap = true;
        L.finished = true;
        settle(L);
      } else {
        L.off = L.settled = true;
        rows.push(...st.waits.filter((h) => h.L === L).map((h) => h.row));
        st.waits = st.waits.filter((h) => h.L !== L);
      }
    }
    if (rows.length) offer(rows);
    if (over) overDone();
    else if (cur) pump();
  }
  // The heartbeat: what this tab hears now (Priority or Normal), while Listen is on and live audio can play here; at once
  // on a change, else every WANT_EVERY_MS; [] once when it stops. The hub asks the station for the union
  function wantTick(force) {
    // paused, held for a clip played by hand, or signed out: no live demand (the admin, #986 option b)
    const chosen = st.on && st.armed && st.p.live && !st.paused && !st.held && !st.manual;     // (Live off: none)
    const on = chosen && liveOk();
    const keys = on ? C.wanted(st.sources || [], choices(), ruleViews(), ourView()) : [];
    const prio = on ? C.wanted(st.sources || [], choices(), ruleViews(), ourView(), "priority") : [];
    // (#1184) a stop this person (or this tab) chose goes at once; one the page only sees for a moment (a push with
    // live_audio missing or off, the context not running, the channels' list not there) sends nothing: the hub keeps
    // the tab for its lease (LISTENER_LEASE_S), so a stream playing is never ended lost by one push, and the want
    // lapses there by itself if it lasts
    if (chosen && st.wantSent && !keys.length && (!on || !(st.sources && st.sources.length))) return;
    const sig = keys.join("\n") + "|" + prio.join("\n");
    if (!keys.length && !st.wantSent && !qos.length) { st.wantSig = sig; st.wantKeys = keys; st.wantPrio = prio; return; }
    if (sig === st.wantSig && Date.now() - st.wantAt < WANT_EVERY_MS && !force) return;
    st.wantSig = sig;
    st.wantKeys = keys;
    st.wantPrio = prio;
    st.wantAt = Date.now();
    st.wantSent = keys.length > 0;
    try {
      fetch("/api/live/want", { method: "POST", credentials: "same-origin", keepalive: true,
                                headers: { "Content-Type": "application/json" },
                                body: JSON.stringify({ id: TAB, seq: ++st.wantSeq, sources: keys, priority: prio,
                                                       ...(qos.length ? { qos: qos.splice(0) } : {}) }) }).catch(() => null);
    } catch (_) { /* the next tick */ }
  }
  // Every push ticks it, and so does a timer in a Worker: a page's own timers are throttled while its window is hidden
  // or covered (Chrome: 1/s, then 1/min after 5 min with no sound), a Worker's are not, so the lease holds between
  // transmissions however the state arrives (the stream, or the polling fallback). No Worker: the page's own timer
  // each beat: the streams playing (their LiveSink tick), and the heartbeat about once a second (wantTick sends it
  // every WANT_EVERY_MS)
  const BEAT_MS = 250;
  function beat() {
    for (const f of [...st.ticks]) { try { f(); } catch (e) { console.warn("live:", e); } }
    ctxIdle();
    if (Date.now() - (st.beatAt || 0) >= 1000) { st.beatAt = Date.now(); wantTick(false); }
  }
  st.wantTimer = (() => {
    const fallback = () => setInterval(beat, BEAT_MS);
    try {
      const u = URL.createObjectURL(new Blob([`setInterval(() => postMessage(0), ${BEAT_MS});`],
                                             { type: "text/javascript" }));
      const w = new Worker(u);
      let ok = false;
      w.onmessage = () => { ok = true; beat(); };
      w.onerror = () => { if (!ok) { w.terminate(); st.wantTimer = fallback(); } };
      return w;
    } catch (_) { return fallback(); }
  })();
  // A closed (or reloaded) tab: out of the set now, not at the end of its lease, and the qos of its streams with it: the
  // ones that ended since the last heartbeat, and one still playing (reported as it stands: the page is going; a page
  // kept for the back button plays on and reports at its end)
  window.addEventListener("pagehide", (e) => {
    if (!(e && e.persisted)) for (const el of [a, b]) if (el.sink) el.sink.report();   // (the page is going)
    if (!st.wantSent && !qos.length) return;
    st.wantSent = false;
    try {
      fetch("/api/live/want", { method: "POST", credentials: "same-origin", keepalive: true,
                                headers: { "Content-Type": "application/json" },
                                body: JSON.stringify({ id: TAB, seq: ++st.wantSeq, sources: [], ...(qos.length ? { qos: qos.splice(0) } : {}) }) });
    } catch (_) { /* its lease runs out */ }
  });

  // A clip playing or waiting, come again (a label changed in Settings > App > Radio > Radio IDs: the hub's rows reload):
  // its talker as the hub names it now, on the now-playing line too
  function relabel(rows) {
    const by = new Map(rows.filter((t) => t && t.id).map((t) => [t.id, t]));
    let hit = false;
    for (const it of [st.cur, st.over, st.q.paused, ...st.q.pq, ...st.q.nq]) {
      const t = it && it.row && by.get(it.id);
      // (an emergency can come later: a keyword alarm from the transcript; skip to now keeps it then)
      if (t && (t.talker !== it.row.talker || t.rig !== it.row.rig || !!t.emergency !== !!it.row.emergency
                || (t.alarm_level || "") !== (it.row.alarm_level || ""))) {
        it.row = Object.assign({}, it.row, { talker: t.talker, rig: t.rig, emergency: t.emergency, alarm_level: t.alarm_level });
        hit = true;
      }
    }
    if (hit) paint(true);
  }
  async function get(path) {
    const r = await fetch(path, { credentials: "same-origin", cache: "no-store", redirect: "manual" });
    if (!r.ok) throw new Error(String(r.status || r.type));
    return r.json();
  }
  // From now on: the cursor of the newest page; what is on it is not new
  async function prime() {
    const gen = st.gen;
    st.since = now();
    st.cursor = null;
    try {
      const d = await get("/api/cad/comms?view=all&type=radio&limit=20");
      if (gen !== st.gen) return;
      // what a reload cut: a page around each one on its source (newer traffic may have pushed it off the newest page)
      const rows = [...(d.rows || [])], c = carryNow();
      const where = c ? [...c.streams.filter((l) => !l.whole), ...c.clips].filter((x) => x.source && x.start > 0) : [];
      const asked = new Set();
      for (const x of where) {
        const k = `${x.source}@${Math.round(x.start)}`;
        if (asked.has(k)) continue;
        asked.add(k);
        try {
          const r = await get(`/api/cad/comms?view=all&type=radio&limit=20&source=${encodeURIComponent(x.source)}&at=${encodeURIComponent(x.start)}`);
          rows.push(...(r.rows || []));
        } catch (_) { /* the push brings it if it comes later */ }
        if (gen !== st.gen) return;
      }
      const owed = rows.filter((t, i) => t && t.id && rows.findIndex((u) => u && u.id === t.id) === i && carried(t));
      for (const t of d.rows || []) if (!owed.some((o) => o.id === t.id)) st.q.seen.add(t.id);
      st.cursor = d.cursor || 0;
      st.rev = (typeof cad !== "undefined" && cad.state && cad.state.comms_rev) || "";
      if (owed.length) offer(owed);                // a reload cut them: now, from where live stopped
    } catch (_) { /* the next push asks again */ }
  }
  async function pull() {
    if (!st.on || !st.armed) return;
    if (st.busy) { st.again = true; return; }
    st.busy = true;
    const gen = st.gen;
    try {
      if (st.cursor === null) await prime();
      else {
        const d = await get(`/api/cad/comms?view=all&type=radio&limit=200&changed=${encodeURIComponent(st.cursor)}`);
        if (gen === st.gen) {
          if (d.reload) {                          // too much changed, or a new hub: the newest page, only what is new
            const f = await get("/api/cad/comms?view=all&type=radio&limit=50");
            if (gen === st.gen) { st.cursor = f.cursor || 0; relabel(f.rows || []); offer(f.rows || []); }
          } else {
            st.cursor = d.cursor || st.cursor;
            relabel(d.rows || []);
            offer(d.rows || []);
          }
        }
      }
    } catch (_) { /* the next push */ }
    st.busy = false;
    if (st.again) { st.again = false; pull(); }
  }
  // A live stream playing: its talker now (per key-up, as the push names it), on the now-playing line
  function retalk() {
    const talking = (typeof cad !== "undefined" && cad.state && cad.state.talking) || [];
    let hit = false;
    for (const it of [st.over, st.cur]) {
      if (!it || !it.live) continue;
      const e = C.liveTalker(it.row, talking);
      if (!e) continue;
      const tx = { key: e.key, rig: e.rig || "", radio_id: e.radio_id || "", alias: e.alias || "" };
      if (it.tx && it.tx.key === tx.key && it.tx.rig === tx.rig && it.tx.radio_id === tx.radio_id) continue;
      it.tx = tx;
      hit = true;
    }
    if (hit) paint(true);
  }
  function onPush() {
    onLive();
    retalk();
    paintHist();
    wantTick(false);
    if (!st.on || !st.armed) return;
    const rev = (cad.state && cad.state.comms_rev) || "";
    if (rev && rev !== st.rev) { st.rev = rev; pull(); }
    // Main switched in Settings, or a name changed: Our calls' list again (its hover)
    const mr = `${(cad.state && cad.state.radio_main) || ""}|${(cad.state && cad.state.radio_names) || ""}`;
    if (mr !== st.mainRev) { const first = st.mainRev === undefined; st.mainRev = mr; if (!first || !st.sources) loadSources(true); }
  }

  // ---- on, off, the controls ---------------------------------------------------------------------------------------
  // This click allows sound: both elements play the unlock in the click itself (Safari allows each element on its own);
  // armed only once it did. What was playing (a reload, a refusal) waits in the queue meanwhile
  function arm() {
    if (st.arming) return;
    if (!st.sources) loadSources();                // Our calls' list (the hovers)
    requeue();
    st.arming = true;
    st.blocked = false;
    const x = audioCtx();                          // WebAudio for live streams: allowed by this click too
    if (x && x.state !== "running") x.resume().catch(() => null);
    Promise.all([a.unlock(), b.unlock()]).then(() => {
      st.arming = false;
      if (!st.on) return;
      st.armed = true;
      wantTick(true);
      if (st.cursor === null) { st.gen++; prime().then(pump); } else resume();
    }).catch(() => { st.arming = false; st.blocked = true; st.armed = false; paint(); });
    paint();
  }
  function setOn(on) {
    st.on = on;
    saveDevice();
    if (on) return arm();
    st.armed = false;
    st.gen++;
    for (const el of [a, b]) el.clear();          // (let go of the clip, the stream)
    st.q = C.make();
    st.live = new Map();
    st.waits = [];
    st.pend = [];
    st.mutedOwed = [];
    wantTick(true);                                // nothing wanted from this tab now
    st.cur = st.over = null;
    st.cursor = null;                              // on again: from then, never what was heard while it was off
    st.carry = null;                               // (nor what a reload cut)
    st.paused = false;
    st.hadHold = false;
    closePanel();
    paint(true);
    return null;
  }
  function toggleOn() {
    if (st.on && (st.blocked || !st.armed)) return arm();         // on but not allowed sound yet: this click allows it
    return setOn(!st.on);
  }
  function skip() {
    if (st.over) { b.pause(); liveStopped(b, st.over, "skip"); return overDone(); }
    if (st.cur) { a.pause(); liveStopped(a, st.cur, "skip"); st.cur = null; st.q.playing = null; }
    return pump();
  }
  // Queue items that left it (too old: "dropped"; skip to now: "skipped") and were streams: a stream begun here is cut
  // where it stopped (its clips decided by its end: skipped, never played); one never begun lets go of its rows
  // (skipped: never played; too old: offered, judged as any clip)
  function dropLive(items, how) {
    const rows = [];
    for (const it of items) {
      const L = it && it.live;
      if (!L || L.settled) continue;
      if (L.started) {
        L.played = Math.max(L.played || 0, it.at || 0);
        L.gap = true;
        if (how === "skipped") L.skipped = true;
        L.finished = true;
        settle(L);
        continue;
      }
      L.off = L.settled = true;
      const mine = st.waits.filter((h) => h.L === L).map((h) => h.row);
      st.waits = st.waits.filter((h) => h.L !== L);
      if (how === "skipped") for (const r of mine) { st.q.seen.add(r.id); C.gone(st.q, r, "skipped"); }
      else rows.push(...mine);
    }
    if (rows.length) offer(rows);
  }
  // Skip to now (the dock's ⏭⏭, }): the backlog leaves as skipped (never heard), all but an emergency and a Priority
  // one newer than max_age (they play first, in order); what plays now too, unless kept or a stream still on the air.
  // Then the present: a stream on the air (joined live), else the next transmission. Paused: it plays on. A clip of a
  // transmission over before now that comes later is skipped as well (st.cut)
  function skipNow() {
    if (!st.on || !st.armed || !queued()) return paint();      // (as the button: nothing queued, nothing to do)
    const t = now(), p = st.p;
    const keep = (it) => C.keepNow(it, t, p) || (it.live && !it.live.end);
    st.cut = t;
    st.cutOk = new Set();
    if (st.over && !keep(st.over)) { b.pause(); liveStopped(b, st.over, "skip"); C.gone(st.q, st.over, "skipped"); st.over = null; }
    if (st.cur && !keep(st.cur)) {
      a.pause();
      liveStopped(a, st.cur, "skip");
      C.gone(st.q, st.cur, "skipped");
      st.cur = null;
      st.q.playing = null;
    }
    dropLive(C.nowCut(st.q, t, p), "skipped");
    // owed after a mute: as the queue, only what skip to now keeps (an emergency, a Priority one newer than max_age)
    st.mutedOwed = st.mutedOwed.filter((it) => { if (C.keepNow(it, t, p)) return true; C.gone(st.q, it, "skipped"); return false; });
    // a clip still on its way for a stream over before now: let go (one still on the air keeps its place)
    st.pend = st.pend.filter((x) => !x.L.end || C.keepNow({ lvl: x.lvl, start: x.start, row: x.L.row }, t, p));
    const was = st.paused;
    st.paused = false;
    if (was) wantTick(true);
    resume();
    onLive();                                      // a stream on the air: joined live (the player idle)
    return paint();
  }
  // what waits (the Normal one under a Priority one too): skip to now's count
  function queued() { const w = C.waiting(st.q); return w.priority + w.normal + (st.over && st.cur ? 1 : 0) + st.mutedOwed.length; }
  // a row from before skip to now (over by then: its end, else its start), not one it keeps: skipped
  const rowEnd = (t) => (+t.end > 0 ? +t.end : +t.start + (+t.seconds > 0 ? +t.seconds : 0));
  function beforeNow(t, t0) {
    if (!st.cut || rowEnd(t) >= st.cut - 0.5 || st.cutOk.has(t.id)) return false;
    const lvl = levelOf(t);
    if (lvl === "off" || C.keepNow({ lvl, start: +t.start, row: t }, t0, st.p)) return false;
    return !ownEnd(holder(t));
  }
  // a stream whose own end decides its rows (heard live, from where it stopped, whole): one taken after skip to now, or
  // one that played here and was not skipped (the stream on the air skip to now kept)
  const ownEnd = (L) => !!(L && (L.at >= st.cut || (L.started && !L.skipped)));
  // rows such a stream held: offered as any (never skipped as from before skip to now)
  function cutOk(L, rows) { if (st.cut && ownEnd(L)) for (const r of rows) st.cutOk.add(r.id); }
  function playPause() {
    if (!st.on) return setOn(true);
    if (!st.armed) return arm();
    st.paused = !st.paused;
    wantTick(true);
    if (!st.paused) return resume();
    st.hadHold = true;                             // a pause: on resume, what got too old meanwhile goes
    if (st.cur) a.pause();
    if (st.over) b.pause();
    return paint();
  }
  function mute(on = !st.muted) {
    st.muted = on;
    levels();
    saveDevice();
    paint();
  }

  // ---- drawing (only what changed) ---------------------------------------------------------------------------------
  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }
  function btn(cls, text, label, data) {
    const n = el("button", cls, text);
    n.type = "button";
    if (label) { n.title = label; n.setAttribute("aria-label", label); }
    Object.assign(n.dataset, data || {});
    return n;
  }
  function mark(service) {
    const m = el("span", `rn-svc rn-${service || "any"}`, MARK[service] || "·");
    m.title = SVC[service] || "Other";
    return m;
  }
  // the unit a transmission is from, as the talk alerts name it (a live one: its key-up now, retalk; a clip: its row's
  // rig, else the talker heard): "" unknown (its radio ID only in the hover)
  const unitOf = (it) => (it.live ? (it.tx && it.tx.rig) || "" : it.row.rig || it.row.talker || "");
  const ridOf = (it) => String((it.live ? it.tx && it.tx.radio_id : it.row.radio_id) || "");
  // the channel's name: the one the admins set (RadioNames, when the page has it), else the row's own
  const chName = (t) => (window.RadioNames && RadioNames.short(t)) || t.channel || C.sourceOf(t);
  const chTitle = (t) => (window.RadioNames && RadioNames.title(t)) || t.channel || "";
  function paint(force = false) {
    const dock = $id("lp");
    if (!dock) return;
    const it = st.over || st.cur;
    const w = C.waiting(st.q);
    if (st.over && st.cur) w.normal++;             // the Normal one under a Priority one waits too
    const sig = JSON.stringify([st.on, st.armed, st.blocked, st.held, st.manual, st.paused, st.muted, st.volume, it && it.id,
                                it && it.tx, it && it.row.rig, it && it.row.talker,
                                it && it.lvl, w, st.mutedOwed.length, st.q.dropped, st.q.skipped, st.p.ours_only, st.p.live, st.panel, st.oursSig]);
    if (!force && sig === st.sig) return;
    st.sig = sig;
    for (const head of [$id("lp-on")]) {                          // the header's: the one Listen
      if (!head) continue;
      head.classList.toggle("active", st.on && st.armed);
      head.classList.toggle("blocked", st.on && !st.armed);
      head.setAttribute("aria-pressed", String(st.on));
      head.title = !st.on ? "Live audio: what you listen to (Listening), on every view"
        : !st.armed ? "Tap for sound (the browser needs a click)" + (st.carry ? ": what the reload cut plays then" : "")
          : "Live audio on: click to stop";
      const lbl = head.querySelector(".lbl");      // the header's: an icon, words only while it needs the click
      if (lbl) { lbl.textContent = st.on && !st.armed ? "Tap for sound" : ""; lbl.hidden = !lbl.textContent; }
      else head.textContent = st.on && !st.armed ? "Tap for sound" : "Listen";
    }
    const lv = $id("lp-live");                         // Live: streams from the key-up, or finished clips only
    if (lv) {
      lv.setAttribute("aria-pressed", String(st.p.live));
      lv.title = st.p.live ? "Live: plays from the key-up, before the clip is done. Click for finished clips only"
        : "Live off: finished clips only. Click to play from the key-up (from the next transmission)";
    }
    dockShown();
    if (!st.on) { closePanel(); return; }
    // now playing
    const np = $id("lp-now");
    if (it) {
      const t = it.row, who = unitOf(it), rid = ridOf(it);
      np.replaceChildren(mark(t.service), el("span", "lp-ch trunc", chName(t)),
                         ...(who ? [el("span", "chip lp-who trunc", who)] : []),
                         el("span", "lp-t", st.elapsed || "0:00"));
      np.lastChild.id = "lp-elapsed";
      if (it.lvl === "priority") np.prepend(el("span", "badge lp-p", "P"));
      if (it.live) { const m = el("span", "badge lp-live", "Live"); m.title = "From the key-up"; np.prepend(m); }
      np.title = `${chTitle(t)}${who ? ` · ${who}` : ""}${rid && rid !== who ? ` · radio ${rid}` : ""}`
        + ` · ${typeof fmtTime === "function" ? fmtTime(t.start, true) : ""}`
        + (it.lvl === "priority" ? " · Priority" : "")
        + (st.over && st.cur ? (st.cur.stopped ? " · a Normal one paused under it" : " · over a Normal one, quieter") : "");
    } else {
      st.elapsed = "";
      np.replaceChildren(el("span", "dim", !st.armed ? "Tap for sound" : st.held ? "Signed out: waiting" : st.manual
        ? "Held: a clip is playing" : st.paused ? "Paused" : "Listening"));
      np.title = "";
    }
    const qn = $id("lp-queue");
    const n = w.priority + w.normal;
    qn.textContent = n ? `+${n}` : "";
    qn.hidden = !n;
    qn.title = `${w.priority} Priority, ${w.normal} Normal waiting` + (st.q.dropped ? ` · ${st.q.dropped} dropped (too old)` : "")
      + (st.q.skipped ? ` · ${st.q.skipped} skipped` : "");
    const tn = $id("lp-tonow"), nn = n + st.mutedOwed.length;     // (owed after a mute: waiting too)
    tn.disabled = !nn || !st.armed;
    const badge = tn.querySelector(".lp-n");
    setLabel(badge, nn ? String(nn) : "");
    badge.hidden = !nn;
    nowTitle();
    const go = $id("lp-go");
    go.hidden = !it;
    if (it) go.href = `#radio?source=${encodeURIComponent(C.sourceOf(it.row))}`;
    const pp = $id("lp-pp"), resume = st.paused || !st.armed;
    if (pp.dataset.face !== String(resume)) {
      pp.dataset.face = String(resume);
      pp.replaceChildren(resume ? Icon("play") : el("span", "lp-pause"));
    }
    pp.setAttribute("aria-label", resume ? "Play" : "Pause");
    pp.title = resume ? "Play" : "Pause";
    $id("lp-skip").disabled = !it;
    const m = $id("lp-mute");
    m.setAttribute("aria-pressed", String(st.muted));
    m.textContent = st.muted ? "🔇" : "🔊";
    m.title = st.muted ? "Unmute (M)" : "Mute (M)";
    m.setAttribute("aria-label", st.muted ? "Unmute" : "Mute");
    const v = $id("lp-vol");
    if (+v.value !== Math.round(st.volume * 100)) v.value = String(Math.round(st.volume * 100));
    const ov = ourView(), q = $id("lp-ours");          // the Our calls view's quick toggle, by its name now
    q.hidden = !ov;
    if (q.parentElement) q.parentElement.hidden = !ov;   // (its group: none left without it)
    q.setAttribute("aria-pressed", String(!!ov && st.p.ours_only));
    if (ov) { setLabel(q, `${ov.name} only`); q.title = viewTitle(ov, `Only ${ov.name}`); }
    $id("lp-set").setAttribute("aria-expanded", String(st.panel));
  }

  // skip to now's hover: what it would skip, the oldest one's age (drawn again on hover: the age goes on)
  function nowTitle() {
    const tn = $id("lp-tonow");
    if (!tn) return;
    const n = queued(), o = C.oldest(st.q);
    const t = !n ? "Skip to now (}) · nothing queued"
      : `Skip to now (}) · ${n} queued` + (o !== null ? ` · oldest ${fmtS(now() - o)}` : "")
        + (st.paused ? " · plays on" : "") + ` · keeps Priority < ${st.p.max_age} s + emergencies`;
    if (tn.title !== t) tn.title = t;
    tn.setAttribute("aria-label", n ? `Skip to now, ${n} queued` : "Skip to now");
  }
  // The dock: shown while on, and while off only for the recent talkers (nothing else of it: .lp-idle)
  function dockShown() {
    const dock = $id("lp");
    if (!dock) return;
    const hist = !!st.histN;
    if (dock.hidden !== (!st.on && !hist)) dock.hidden = !st.on && !hist;
    dock.classList.toggle("lp-idle", !st.on);
  }
  // ---- recent talkers (Radio.history, radio.js): who spoke last, dimmed, each fading out; a click: its channel's rows -
  function paintHist() {
    const box = $id("lp-hist");
    if (!box || !window.Radio || !Radio.history) return;
    const now = Date.now(), ms = Radio.HIST.ms, hs = Radio.history(now);
    st.histNodes = st.histNodes || new Map();
    const keep = new Map();
    const nodes = hs.map((h) => {
      let b = st.histNodes.get(h.k);
      if (!b) {
        b = btn("lp-h quiet sm", "", "", { k: h.k });
        b.append(el("span", "chip lp-hu", h.rig), el("span", "lp-hc trunc", h.name));
        b.addEventListener("click", () => { location.hash = `#radio?source=${encodeURIComponent(h.source)}`; });
      }
      const when = typeof fmtTime === "function" ? fmtTime(h.since, true) : "";
      b.title = [when, h.radio_id ? `radio ${h.radio_id}` : "", h.name].filter(Boolean).join(" · ");
      b.setAttribute("aria-label", `${h.rig} ${h.name}`);
      b.style.animationDuration = `${ms}ms`;
      b.style.animationDelay = `${-(now - h.at)}ms`;
      keep.set(h.k, b);
      return b;
    });
    st.histNodes = keep;
    if (nodes.length !== box.children.length || nodes.some((n, i) => box.children[i] !== n)) box.replaceChildren(...nodes);
    box.hidden = !nodes.length;
    st.histN = nodes.length;
    clearTimeout(st.histT);
    if (hs.length) st.histT = setTimeout(paintHist, Math.max(50, Math.min(...hs.map((h) => h.at + ms - now)) + 20));
    dockShown();
  }
  if (window.Radio) Radio.onHistory = paintHist;

  // ---- Listening: the choices ----------------------------------------------------------------------------------------
  async function loadSources(force) {
    if (!force && st.sources && Date.now() - st.srcAt < 60000) return;
    try {
      const d = await get("/api/cad/comms/sources");
      st.sources = d.sources || [];
      st.srcAt = Date.now();
      if (RV() && d.views) { RV().setShared(d.views, st.sources); st.viewsKnown = true; migrated(); }
    } catch (_) { st.sources = st.sources || []; }
    const sig = oursNames().join("\n");
    if (sig !== st.oursSig) { st.oursSig = sig; paint(true); if (st.panel) renderPanel(); }
    wantTick(false);
  }
  function setLabel(n, text) { if (n.textContent !== text) n.textContent = text; }
  // A view's hover: what it holds; with Our calls in its filter, which channels those are (Main on) and where to change
  // either (the view: ✎ on the Radio rail or Settings › Radios › Views; Main: Settings › App › Radio › Channels)
  function viewTitle(v, head) {
    const f = v.filter || {}, parts = [];
    if (f.ours) parts.push(`Main: ${oursNames().join(", ") || "none"}`);
    for (const [k, w] of [["services", ""], ["systems", ""], ["units", "Units "]]) if ((f[k] || []).length) parts.push(w + f[k].join(", "));
    if ((f.sources || []).length) parts.push(`${f.sources.length} channel${f.sources.length === 1 ? "" : "s"}`);
    if (f.linked) parts.push("On an incident");
    return [`${head}: ${parts.join(" · ") || "everything"}`, "Edit: ✎ on the Radio rail, or Settings › App › Radio › Views",
            ...(f.ours ? ["Main: Settings › App › Radio › Channels"] : [])].join("\n");
  }
  // Our calls as they are now: the sources with Main on, by their one name (radio-names.js when the page has it)
  function oursNames() {
    return (st.sources || []).filter((x) => x.ours)
      .map((x) => (window.RadioNames && RadioNames.name ? RadioNames.name({ source: x.key, channel: x.name }) : "") || x.name || x.key);
  }
  function lvlSelect(target, cur, label, inherit = true) {
    const s = el("select", "lp-lvl");
    s.dataset.target = target;
    s.setAttribute("aria-label", label);
    if (inherit) s.append(new Option("—", ""));
    for (const l of C.LEVELS) s.append(new Option(LVL_TEXT[l], l));
    s.value = cur || "";
    s.title = inherit ? "— : as a broader rule says" : "";
    return s;
  }
  function row(label, target, ...extra) {
    const r = el("div", "lp-rule");
    const name = el("span", "trunc", label);
    name.title = label;
    r.append(name, el("span", "spacer"), ...extra, lvlSelect(target, st.p.rules[target] || "", `${label}: level`));
    return r;
  }
  // a control's selector, to find it again after a redraw
  function focusKey(n) {
    for (const k of ["target", "mode", "drop", "act"]) {
      if (n.dataset && n.dataset[k] !== undefined) return `[data-${k}="${CSS.escape(n.dataset[k])}"]`;
    }
    return n.id ? `#${CSS.escape(n.id)}` : "";
  }
  function renderPanel() {
    const box = $id("lp-panel");
    if (!box) return;
    const p = st.p, out = [];
    const head = el("div", "lp-phead");
    const h = el("h2", "", "Listening");
    h.id = "lp-panel-title";
    const x = btn("icon quiet sm", "✕", "Close", { act: "close" });
    head.append(h, el("span", "spacer"), x);
    out.push(head);
    // how a Priority one meets a Normal one; how old a Normal one may be
    const how = el("div", "lp-how");
    const seg = el("span", "seg");
    seg.setAttribute("role", "group");
    seg.setAttribute("aria-label", "Priority over Normal");
    const tips = { interrupt: "Priority stops a Normal one; it resumes after", duck: "Priority plays over a Normal one, quieter",
                   queue: "Priority waits for a Normal one to end" };
    for (const m of C.MODES) {
      const o = btn("sm", m[0].toUpperCase() + m.slice(1), "", { mode: m });
      o.title = tips[m];
      o.setAttribute("aria-pressed", String(p.mode === m));
      seg.append(o);
    }
    const age = el("label", "inline lp-age");
    age.title = "A Normal one older than this is dropped (Priority: never)";
    const ai = el("input");
    ai.type = "number";
    ai.min = String(C.AGE[0]);
    ai.max = String(C.AGE[1]);
    ai.step = "5";
    ai.value = String(p.max_age);
    ai.id = "lp-maxage";
    age.append(el("span", "dim", "Max age"), ai, el("span", "dim", "s"));
    how.append(seg, age);
    out.push(how);
    // the person's views (the rail's VIEWS: their names, badges and order, the hidden ones left out); the first that
    // holds a transmission and has a level decides it
    const vs = views();
    const vh = el("h3", "lp-sub", "Views");
    vh.title = "The Radio rail's views, in your order: the first that holds it and has a level decides";
    out.push(vh);
    if (!vs.length) out.push(el("div", "dim small", "None shown"));
    for (const v of vs) {
      const links = [];
      const edit = el("a", "btn sm quiet", "Edit");
      edit.href = "#settings/app/radio/views";
      edit.dataset.act = "edit-views";
      edit.title = "Edit views (✎ on the Radio rail, or Settings › App › Radio › Views)";
      edit.setAttribute("aria-label", `Edit views (${v.name})`);
      links.push(edit);
      if ((v.filter || {}).ours) {
        const main = el("a", "btn sm quiet", "Main");
        main.href = "#settings/app/radio/channels";
        main.dataset.act = "edit-main";
        main.title = "Which channels are Main: Settings › App › Radio › Channels";
        main.setAttribute("aria-label", "Which channels are Main");
        links.push(main);
      }
      const r = row(v.name, `view:${v.id}`, ...(v.id === "ours" ? links : []));
      if (RV() && RV().badge) { const b = RV().badge(v); b.setAttribute("aria-hidden", "true"); r.prepend(b); }
      r.querySelector(".trunc").title = viewTitle(v, v.name);
      out.push(r);
    }
    // a view this person hid that still has a level (it still decides): shown here, dimmed, to change or clear
    const shown = new Set(vs.map((v) => v.id));
    for (const v of ruleViews().filter((x) => !shown.has(x.id) && st.p.rules[`view:${x.id}`])) {
      const r = row(`${v.name} (hidden)`, `view:${v.id}`);
      r.classList.add("lp-hid");
      r.querySelector(".trunc").title = viewTitle(v, `${v.name}, hidden on the rail`);
      out.push(r);
    }
    const srcs = st.sources || [];
    const systems = new Map();
    for (const s of srcs) if (!systems.has(s.system)) systems.set(s.system, s.system_label || s.system);
    for (const k of Object.keys(p.rules)) if (k.startsWith("sys:") && !systems.has(k.slice(4))) systems.set(k.slice(4), k.slice(4));
    if (systems.size) {
      out.push(el("h3", "lp-sub", "Systems"));
      for (const [k, label] of systems) out.push(row(label, `sys:${k}`));
    }
    // each channel / talkgroup / frequency with its own level
    out.push(el("h3", "lp-sub", "Channels"));
    const by = new Map(srcs.map((s) => [s.key, s]));
    const own = Object.keys(p.rules).filter((k) => k.startsWith("src:") || k.startsWith("mhz:")).sort();
    if (!own.length) out.push(el("div", "dim small", "None"));
    for (const k of own) {
      const s = k.startsWith("src:") && by.get(k.slice(4));
      const label = s ? `${s.name}${s.talkgroup !== undefined && s.talkgroup !== null ? ` (TG ${s.talkgroup})` : s.mhz ? ` (${s.mhz})` : ""}`
        : k.startsWith("mhz:") ? `${k.slice(4)} MHz` : k.slice(4);
      out.push(row(label, k, btn("icon quiet sm", "✕", `Remove ${label}`, { drop: k })));
    }
    const add = el("div", "lp-add");
    const pick = el("select", "lp-pick");
    pick.id = "lp-pick";
    pick.setAttribute("aria-label", "Add a channel or talkgroup");
    pick.append(new Option("+ Channel / talkgroup", ""));
    const groups = new Map();
    for (const s of srcs) {
      if (p.rules[`src:${s.key}`]) continue;
      const g = s.system_label || s.system || "";
      if (!groups.has(g)) { const og = document.createElement("optgroup"); og.label = g; groups.set(g, og); }
      groups.get(g).append(new Option(`${s.name}${s.talkgroup !== undefined && s.talkgroup !== null ? ` (TG ${s.talkgroup})` : ""}`, s.key));
    }
    pick.append(...groups.values());
    const mhz = el("input", "lp-mhz");
    mhz.id = "lp-mhz";
    mhz.type = "text";
    mhz.inputMode = "decimal";
    mhz.placeholder = "MHz";
    mhz.maxLength = 9;
    mhz.setAttribute("aria-label", "Add a frequency (MHz)");
    mhz.title = "A frequency (airband / FM), e.g. 118.6";
    add.append(pick, mhz, btn("sm", "Add", "Add the frequency", { act: "mhz" }));
    out.push(add);
    const foot = el("div", "lp-pfoot");
    foot.append(btn("sm quiet", "Reset", `${(ourView() || { name: "Our calls" }).name} Priority, the rest Off`, { act: "reset" }), el("span", "spacer"),
                el("span", "dim small", window.MePrefs && MePrefs._st && MePrefs._st.mode === "hub" ? "Yours, on every device" : "This browser"));
    out.push(foot);
    // drawn again on each change: the focus stays on the same control (a keyboard user is never dropped to the page)
    const at = document.activeElement, keep = at && box.contains(at) ? focusKey(at) : "";
    box.replaceChildren(...out);
    if (keep) {
      const n = box.querySelector(keep) || box.querySelector('[data-act="close"]');
      if (n && n.focus) n.focus();
    }
  }
  function openPanel() {
    st.panel = true;
    const box = $id("lp-panel");
    box.hidden = false;
    renderPanel();
    paint(true);
    loadSources().then(() => { if (st.panel) renderPanel(); });
    const f = box.querySelector("select, button");
    if (f && f.focus) f.focus();
  }
  function closePanel(refocus = false) {
    if (!st.panel && $id("lp-panel") && $id("lp-panel").hidden) return;
    st.panel = false;
    const box = $id("lp-panel");
    if (box) box.hidden = true;
    if (refocus && $id("lp-set")) $id("lp-set").focus();
  }

  // ---- the Radio rail's per-channel control (radio-nav.js asks for it) -----------------------------------------------
  // A source's level: its own (src:) or, dimmed, what it gets from a broader rule; a menu to set it
  function sourceControl(s) {
    const lv = C.sourceLevel(s, choices(), ruleViews(), ourView());
    const face = el("span", `lp-lv lp-${lv.effective}${lv.own ? " own" : ""}`, LVL_MARK[lv.effective]);
    const label = `Listen ${LVL_TEXT[lv.effective]}${lv.own ? "" : " (default)"}`;
    const items = () => {
      const cur = C.sourceLevel(s, choices(), views(), ourView());
      return [...C.LEVELS.map((l) => ({ label: LVL_TEXT[l], checked: cur.own === l, run: () => setSource(s.key, l) })), "-",
              { label: "Default", checked: !cur.own, hint: LVL_TEXT[cur.inherited], run: () => setSource(s.key, "") }];
    };
    const b = UI.menu.button(`${s.name}: ${label.toLowerCase()}`, items, { cls: "rn-act lp-src", face });
    b.title = label;
    b.dataset.listen = s.key;
    return b;
  }
  function setSource(key, lvl) {
    st.p = C.setRule(st.p, `src:${key}`, lvl);
    choicesChanged();
  }

  // ---- wiring --------------------------------------------------------------------------------------------------------
  // each control of its own (cad.js's $)
  $("#lp-on").addEventListener("click", toggleOn);
  $("#lp-pp").addEventListener("click", playPause);
  $("#lp-skip").addEventListener("click", skip);
  $("#lp-tonow").addEventListener("click", skipNow);
  for (const ev of ["pointerenter", "focus"]) $("#lp-tonow").addEventListener(ev, nowTitle);
  $("#lp-mute").addEventListener("click", () => mute());
  $("#lp-ours").addEventListener("click", () => { st.p = { ...st.p, ours_only: !st.p.ours_only }; choicesChanged(); });
  $("#lp-live").addEventListener("click", () => { st.p = { ...st.p, live: !st.p.live }; choicesChanged(); });
  $("#lp-set").addEventListener("click", () => { if (st.panel) closePanel(); else openPanel(); });
  $("#lp-off").addEventListener("click", () => setOn(false));
  $("#lp-go").addEventListener("click", goToRow);
  // the Listening panel's controls (drawn again on a change): one handler for them all
  $id("lp-panel").addEventListener("click", (e) => {
    const t = e.target.closest("button, a");
    if (!t) return;
    if (t.dataset.mode) { st.p = { ...st.p, mode: t.dataset.mode }; choicesChanged(); }
    else if (t.dataset.drop) { st.p = C.setRule(st.p, t.dataset.drop, ""); choicesChanged(); }
    else if (t.dataset.act === "close") closePanel(true);
    else if (t.dataset.act === "reset") { st.p = C.norm(null); choicesChanged(); }
    else if (t.dataset.act === "mhz") {
      const v = $id("lp-mhz").value.trim();
      if (!/^\d{2,4}(\.\d{1,4})?$/.test(v)) { $id("lp-mhz").setCustomValidity("MHz, e.g. 118.6"); $id("lp-mhz").reportValidity(); return; }
      st.p = C.setRule(st.p, `mhz:${+v}`, "normal");
      choicesChanged();
    }
  });
  $id("lp").addEventListener("change", (e) => {
    const t = e.target;
    if (t.dataset.target !== undefined) { st.p = C.setRule(st.p, t.dataset.target, t.value); choicesChanged(); }
    else if (t.id === "lp-pick" && t.value) { st.p = C.setRule(st.p, `src:${t.value}`, "normal"); choicesChanged(); }
    else if (t.id === "lp-maxage") {
      const v = Math.round(+t.value);
      if (v >= C.AGE[0] && v <= C.AGE[1]) { st.p = { ...st.p, max_age: v }; choicesChanged(); } else t.value = String(st.p.max_age);
    }
  });
  $id("lp").addEventListener("input", (e) => {
    if (e.target.id === "lp-mhz") e.target.setCustomValidity("");
    if (e.target.id !== "lp-vol") return;
    st.volume = Math.min(1, Math.max(0, +e.target.value / 100));
    if (st.muted && st.volume > 0) st.muted = false;
    levels();
    saveDevice();
    paint();
  });
  // the Listening panel: Escape (from anywhere while it is open) and a click outside it close it
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || !st.panel || (UI.dialog && UI.dialog.isOpen && UI.dialog.isOpen())) return;
    e.stopPropagation();
    e.preventDefault();
    closePanel($id("lp-panel").contains(document.activeElement) || document.activeElement === document.body);
  }, true);
  document.addEventListener("mousedown", (e) => {
    if (st.panel && !e.target.closest("#lp-panel, #lp-set")) closePanel();
  }, true);
  // Go to: the Radio view on that channel, its row brought into view once it is drawn
  function goToRow() {
    const it = st.over || st.cur;
    if (!it) return;
    const id = it.row.id;
    let tries = 0;
    const find = () => {
      const n = document.querySelector(`#radio-view [data-tx="${CSS.escape(id)}"]`);
      if (n) {
        const li = n.closest("li") || n;
        li.scrollIntoView({ block: "center" });
        li.classList.add("lp-flash");
        setTimeout(() => li.classList.remove("lp-flash"), 2500);
      } else if (++tries < 20) setTimeout(find, 150);
    };
    setTimeout(find, 0);
  }
  if (window.UI && UI.keys) {
    UI.keys({
      m: () => { if (st.on) mute(); },
      "]": () => { if (st.on) skip(); },
      "}": () => { if (st.on) skipNow(); },
    });
  }
  if (typeof cad !== "undefined" && cad.hooks) cad.hooks.push(onPush);
  paint(true);

  return {
    sourceControl, paintHist, get on() { return st.on; }, get armed() { return st.armed; }, get prefs() { return st.p; },
    toggle: toggleOn, setOn, duck,
    // for tests/test_live_player_ui.py: the queue's state as numbers
    get debug() { const w = C.waiting(st.q); return { ...w, playing: (st.over || st.cur || {}).id || null, under: st.over && st.cur ? st.cur.id : null, paused: (st.cur && st.cur.stopped && st.cur.id) || (st.q.paused && st.q.paused.id), dropped: st.q.dropped, skipped: st.q.skipped, armed: st.armed, pending: st.pend.length, clipsMissed: st.clipsMissed, cursor: st.cursor, held: st.manual,
                       t: st.over ? b.currentTime : a.currentTime, under_t: a.currentTime,
                       live: !!((st.over || st.cur || {}).live), streams: st.live.size, waits: st.waits.length,
                       gap: !!((((st.over ? b : a).sink) || {}).state || {}).gap,
                       firstAudible: { ...st.firstAudible }, wanted: [...(st.wantKeys || [])], wantedPriority: [...(st.wantPrio || [])] }; },
    seen: (id) => st.q.seen.has(id),
    // never heard: dropped (too old, too many) or skipped (skip to now); heard: began to play here (a clip)
    gone: (id) => st.q.gone.has(id), heard: (id) => st.played.some((x) => x.row.id === id),
    // (tests, #1192) a stream's first hole here: s from its start; null: none
    hole: (sid) => { const L = st.live.get(sid); return L && Number.isFinite(L.hole) ? L.hole : null; },
    // (tests) the clip playing: where it was first muted (or at volume 0), s into it; the clips owed after a mute
    get clipMute() { const it = st.over || st.cur; return it && !it.live && Number.isFinite(it.muteAt) ? it.muteAt : null; },
    get mutedOwed() { return st.mutedOwed.map((it) => ({ id: it.id, at: it.at })); },
    // (tests) where a stream here was first muted (or at volume 0) while it played: s from its start; null: never
    muteAt: (sid) => { const L = st.live.get(sid); return L && Number.isFinite(L.mute) ? L.mute : null; },
    // read-only (#1042, stale-tab.js): sound is playing, streaming, held or waiting: a reload would cut it
    // also a clip on its way (clip only), rows waiting for a stream's end, a stream on the air it hears (2026-12-03)
    busy: () => !!(st.cur || st.over || st.live.size || st.held || st.paused || st.manual || st.q.pq.length || st.q.nq.length
                   || st.pend.length || st.waits.length || onAir()),
    get owed() { const c = carryNow(); return c ? c.streams.length + c.clips.length : 0; },
    get carry() { const c = carryNow(); return c ? { streams: c.streams.map((l) => ({ sid: l.sid, whole: l.whole })), clips: c.clips.map((x) => x.id) } : null; },
  };
})();
