// Shared by the CAD console (/cad, its Radio view too) and the wall board (/monitor):
// who is transmitting right now ("talking", pushed in each page's state), the talk alerts
// (a toast and an optional chime when chosen units key up), and the rig + radio ID tag on a
// transmission. The server says who is talking (sizeup/radio/live.py); nothing here guesses.
//
//   Radio.update(talking, paging)  every state push: redraws #talking (a page going out first), raises alerts
//   Radio.fillPaging(box, paging, done)  a page going out now as a row (the pinned feed, Radio, the board's
//                               Pages); `done`: finished page ids already listed there (the row hands over)
//   Radio.pageTags(tones)       one tag per tone pair: the department(s) and that pair's own tones ("Unknown" and
//                               the tones when nobody's code matches)
//   Radio.talkingFor(rig)       the entry for a rig transmitting now (unit board highlight), or null
//   Radio.rigTag(t)             "E63 · 6301" for a transmission row
//   Radio.mountAlerts(box)      the "🔔 Alerts" button + its settings (kept in this browser)
//   Radio.history()             the recent talkers (the talk alerts' units), newest first: the player bar's history
"use strict";

window.Radio = (() => {
  const ALERT_KEY = "sizeup.alerts";
  const DEFAULT_KINDS = ["engine", "rescue"];          // "all PCFD engines and rescues" when first switched on
  const TOAST_MS = 7000;
  // 10 ms of real silence (16-bit, 8 kHz): Firefox refuses a WAV with no samples (play(): NotSupportedError, whatever
  // its autoplay setting), so an empty one never unlocked sound there. tests/test_firefox_audio_ui.py
  const SILENT_WAV = "data:audio/wav;base64,UklGRsQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YaAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA";
  const st = { talking: [], paging: [], seen: null, rigs: null, alerts: loadAlerts(), panel: null, btn: null,
               chime: new Audio(), chimeOk: false, toasts: null };

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }

  // ---- what an entry says --------------------------------------------------------------------

  function who(e) {
    if (e.rig) return e.rig;
    if (e.dispatcher) return (e.alias || "").replace(/^(\d+) Ctrl\b.*$/i, "$1 Control") || "Dispatcher";
    if (e.alias) return e.alias;
    return "";
  }
  // a source's one name (cad.js chName: radio-names.js), its real label where that isn't loaded
  const ch = (e) => (typeof chName === "function" ? chName(e) : String((e && e.channel) || ""));
  function label(e) {
    const w = who(e);
    if (e.ended) return `${w || e.radio_id || "Radio"} ${ch(e)} ended`;
    if (w) return `TX ${w} ${ch(e)}`;
    if (e.system === "fm" && e.id_on_release) return `${ch(e)} · ID on release`;   // MDC post-ID: known when the PTT is let go
    if (e.system === "fm") return `${ch(e)} open`;
    return `TX ${ch(e)}` + (e.radio_id ? ` radio ${e.radio_id}` : "");
  }
  function chipClass(e) {          // the strip's and the Overview's chip: rig, 60 Control, ended, no ID yet
    return "talk-chip" + (e.ended ? " ended" : "") + (e.rig ? " rig" : "") + (e.dispatcher ? " disp" : "")
      + (e.id_on_release && !e.rig ? " unid" : "");
  }
  function shown(e) {             // the strip: our rigs, FG1 / FG2, and the Main talkgroups
    return !!e.rig || e.system === "fm" || e.main;
  }

  function talkingFor(rig) {
    return st.talking.find((e) => e.rig && e.rig.split(/,\s*/).includes(rig)) || null;
  }

  // ---- a page going out now (South 2, sizeup/radio/livepage.py) ------------------------------------
  // {channel, started, pairs: [{a, b, names, ours}], phase: "tones" | "voice", ours, ended, page_id}. A pair
  // nobody's code matches is shown as "Unknown" and its tones ("741.3/623.7"), never a guess. "(heard)" is
  // dropped (confirmed on the air); "(est.)" stays (an estimated code).

  const hz = (x) => Number(x).toFixed(1);
  // The tone book's names (#122): "Places · Service[ · Role]"; several places shortened to the first one and "+N" in a
  // tag ("Port Chester +2 · EMS"), the whole name in its title. Two names on one pair: a conflict in the tone book.
  const SERVICES = ["Fire", "EMS", "Police", "Other"];
  function shortName(n) {
    const parts = n.split(" · ");
    const i = parts.findIndex((p, k) => k > 0 && SERVICES.includes(p.replace(/ \((heard|est\.)\)$/, "")));
    return i > 1 ? [`${parts[0]} +${i - 1}`, ...parts.slice(i)].join(" · ") : n;
  }
  const pairName = (p, short = false) => (p.names || []).map((n) => n.replace(/ \(heard\)$/, ""))
    .map((n) => (short ? shortName(n) : n)).join(" / ");
  const pairTones = (p) => hz(p.a ?? p.a_hz) + ((p.b ?? p.b_hz) ? `/${hz(p.b ?? p.b_hz)}` : "");
  // A stacked page (#47: "Rye Brook with Port Chester ...", 767.4/928.1 then 903.2/810.2) is one tag per pair, each with
  // its own tones in it, so a name never sits beside another pair's tones: an unknown pair says so ("Unknown
  // 767.4/928.1") rather than a bare "767.4/928.1" that reads as the next tag's. The live chip joins pairs with " + "
  // (" · " is inside the names).
  const pairWord = (x) => pairName(x, true) || `unknown ${pairTones(x)}`;
  function pageWords(p) {
    const pairs = p.pairs || [];
    return [ch(p), p.ended ? "Paged" : "Paging", ...(pairs.length ? [pairs.map(pairWord).join(" + ")] : []),
            ...(p.phase === "voice" ? ["voice"] : [])].join(" · ");
  }
  function pageTags(tones) {
    return (tones || []).map((x) => {
      const name = pairName(x), conflict = (x.names || []).length > 1;
      const t = el("span", "page-dept" + (x.ours ? " ours" : "") + (name ? "" : " unk") + (conflict ? " conflict" : ""));
      t.append(el("span", "", name ? pairName(x, true) : "Unknown"), el("span", "mono", pairTones(x)));
      t.title = name ? `${name}: ${pairTones(x)} Hz` : `${pairTones(x)} Hz: no department has this code yet`;
      if (conflict) t.title += "\nConflict: this pair is under each of these in the tone book (Settings > App > Radio > Tones)";
      return t;
    });
  }
  function pagingChip(p) {
    const c = el("span", "talk-chip paging" + (p.ours ? " ours" : "") + (p.ended ? " ended" : ""));
    if (window.Icon) c.append(Icon("page"));
    c.append(el("span", "", pageWords(p)));
    c.title = (p.pairs || []).map((x) => `${pairName(x) || "unknown"} ${pairTones(x)} Hz`).join(", ");
    return c;
  }
  function pagingRow(p) {
    const r = el("div", "paging-row" + (p.ours ? " ours" : "") + (p.ended ? " ended" : ""));
    if (window.Icon) r.append(Icon("page"));
    r.append(el("b", "", ch(p)), el("span", "pg-what", p.ended ? "Paged" : "Paging"), ...pageTags(p.pairs));
    if (p.phase === "voice") r.append(el("span", "dim", "voice"));
    r.title = pageWords(p);
    return r;
  }
  function fillPaging(box, paging, done) {
    if (!box) return;
    const items = (Array.isArray(paging) ? paging : []).filter((p) => !(p.ended && done && done.has(p.page_id)));
    const sig = JSON.stringify(items.map((p) => [p.key, p.pairs, p.phase, p.ended]));
    if (box._sig === sig) return;
    box._sig = sig;
    box.replaceChildren(...items.map(pagingRow));
    box.hidden = !items.length;
  }

  // ---- the strip ----------------------------------------------------------------------------------

  function renderStrip() {
    const box = document.getElementById("talking");
    if (!box) return;
    const items = st.talking.filter(shown).slice(0, 6);
    const sig = JSON.stringify([st.paging.map((p) => [p.key, p.pairs, p.phase, p.ended]),
                                items.map((e) => [e.key, e.rig, e.alias, e.ended, e.channel, e.id_on_release])]);
    if (box._sig === sig) return;
    box._sig = sig;
    box.replaceChildren(...st.paging.map(pagingChip), ...items.map((e) => {
      const c = el("span", chipClass(e));
      c.append(el("span", "", label(e)));
      c.title = [e.radio_id ? `radio ${e.radio_id}` : "", e.alias && e.alias !== e.rig ? `alias ${e.alias}` : "",
                 e.label && e.label !== e.alias ? e.label : "", e.tg ? `TG ${e.tg}` : ""].filter(Boolean).join(", ")
        || "Transmitting now";
      if (e.rig) { c.dataset.rig = e.rig.split(/,\s*/)[0]; c.title += "\nClick: show on map"; }   // cadmap.js (#358): centred, ringed
      return c;
    }));
    box.hidden = !items.length && !st.paging.length;
  }

  // ---- alerts -------------------------------------------------------------------------------------

  function loadAlerts() {
    try {
      const a = JSON.parse(localStorage.getItem(ALERT_KEY) || "null");
      if (a && typeof a === "object") {
        return { on: !!a.on, chime: !!a.chime, units: Array.isArray(a.units) ? a.units : null, prealert: a.prealert !== false,
                 feedTone: a.feedTone !== false, feedSpeak: a.feedSpeak === true };
      }
    } catch (_) { /* no storage: defaults */ }
    return { on: false, chime: false, units: null, prealert: true, feedTone: true, feedSpeak: false };
  }
  function saveAlerts() {
    try { localStorage.setItem(ALERT_KEY, JSON.stringify(st.alerts)); } catch (_) { /* not remembered */ }
  }
  function defaultUnits() {
    return (st.rigs || []).filter((u) => u.pcfd && DEFAULT_KINDS.includes(u.kind)).map((u) => u.name);
  }
  function chosen() {
    return new Set(st.alerts.units || defaultUnits());
  }

  async function loadRigs() {
    if (st.rigs) return st.rigs;
    try {
      const r = await fetch("/api/cad/rigs");
      st.rigs = r.ok ? (await r.json()).units || [] : [];
    } catch (_) {
      st.rigs = [];
    }
    return st.rigs;
  }

  // A short two-note chime, made here (no file to fetch): 16-bit mono WAV.
  function chimeWav() {
    const rate = 16000, notes = [[880, 0.12], [1320, 0.2]];
    const n = notes.reduce((s, [, d]) => s + Math.round(d * rate), 0);
    const buf = new DataView(new ArrayBuffer(44 + n * 2));
    const w = (o, s) => [...s].forEach((ch, i) => buf.setUint8(o + i, ch.charCodeAt(0)));
    w(0, "RIFF"); buf.setUint32(4, 36 + n * 2, true); w(8, "WAVEfmt "); buf.setUint32(16, 16, true);
    buf.setUint16(20, 1, true); buf.setUint16(22, 1, true); buf.setUint32(24, rate, true); buf.setUint32(28, rate * 2, true);
    buf.setUint16(32, 2, true); buf.setUint16(34, 16, true); w(36, "data"); buf.setUint32(40, n * 2, true);
    let k = 0;
    for (const [hz, d] of notes) {
      const m = Math.round(d * rate);
      for (let i = 0; i < m; i++, k++) {
        const env = Math.min(1, i / 80) * Math.exp(-3 * i / m);
        buf.setInt16(44 + k * 2, Math.round(9000 * env * Math.sin(2 * Math.PI * hz * i / rate)), true);
      }
    }
    let bin = "";
    new Uint8Array(buf.buffer).forEach((b) => { bin += String.fromCharCode(b); });
    return "data:audio/wav;base64," + btoa(bin);
  }
  const CHIME = chimeWav();

  // Browsers allow sound only after a click: the click that turns the chime on unlocks it
  // (the same trick as the Live and Sound buttons, radio-view.js).
  function unlockChime() {
    st.chime.src = SILENT_WAV;
    st.chime.play().then(() => { st.chimeOk = true; renderButton(); })
      .catch(() => { st.chimeOk = false; renderButton(); });
  }
  function ring() {
    if (!st.alerts.chime) return;
    st.chime.src = CHIME;
    st.chime.play().then(() => { st.chimeOk = true; }).catch(() => { st.chimeOk = false; renderButton(); });
  }

  // ---- a new county-feed incident (the "CAD feed" source): its own tone, then optionally its type and place spoken ----
  // Once per incident id: the first state seen only seeds the set (a reload or a replay never sounds), an update to a
  // known incident never does. The tone is its own sound (a low-high warble, WebAudio), plays over the live player
  // (which is ducked a moment, never stopped), and does not depend on the talk alerts being on.
  const FEED_SOURCE = "CAD feed";                      // sizeup/cad/sources.py FEED_SOURCE
  const FEED_FRESH_S = 180;                            // an incident older than this when first seen is not "new"
  const FEED_DUCK_MS = 1400;
  const FEED_MAX_SPOKEN = 3;
  // The tone's context runs only while it sounds: FEED_IDLE_MS after its last tone (or the gesture that woke it) it is
  // suspended (a running AudioContext keeps the OS's audio engine busy however silent: the admin's Mac's coreaudiod
  // at ~216 % CPU with consoles open). Once a gesture let it run (feedOk) a tone resumes it first and plays as soon as
  // it runs, however long that takes (an audible notification: late beats never); a resume refused: the tone scheduled
  // anyway, on its clock (it sounds once the context runs)
  const FEED_IDLE_MS = 1500;
  st.feedSeen = null;
  st.feedCtx = null;
  st.feedOk = false;
  st.feedAfter = [];
  function feedCtx() {
    try {
      const C = window.AudioContext || window.webkitAudioContext;
      if (!C) return null;
      st.feedCtx = st.feedCtx || new C();
      if (st.feedCtx.state === "running") st.feedOk = true;
      return st.feedCtx;
    } catch (_) { return null; }
  }
  function feedIdle() {
    clearTimeout(st.feedIdleT);
    st.feedIdleT = setTimeout(() => {
      const c = st.feedCtx;
      if (!c || c.state !== "running" || !c.suspend || st.feedWaking) return;
      st.feedSuspending = true;
      const done = () => { st.feedSuspending = false; };
      c.suspend().then(done, done);
    }, FEED_IDLE_MS);
  }
  function feedWake() {                                // a gesture: the browser lets it run (unlocked), then it idles
    const c = feedCtx();
    if (!c) return;
    if (c.state === "suspended") c.resume().then(() => { if (c.state === "running") st.feedOk = true; feedIdle(); }, () => {});
    else feedIdle();
  }
  for (const ev of ["pointerdown", "keydown"]) {         // sound needs a gesture first: the context is woken by the first
    if (typeof document.addEventListener === "function") document.addEventListener(ev, () => { if (st.alerts.feedTone) feedWake(); }, { capture: true, passive: true });
  }
  // after(): once it sounds (the speech follows the tone). Returns true when it sounds or will (its context resuming).
  // Always asked to resume first (a no-op when it runs; it undoes a suspend still in flight: WebKit says "running"
  // until its suspend() settles); one tone waits for a resume at a time, and every caller's after() runs with it
  function feedTone(after) {
    const ctx = feedCtx();
    if (!ctx) return false;
    if (ctx.state !== "running" && !(st.feedOk && ctx.state === "suspended")) return false;   // no gesture yet: never queue a tone
    if (after) st.feedAfter.push(after);
    if (st.feedWaking) return true;
    st.feedWaking = true;
    const play = () => {
      st.feedWaking = false;
      feedWarble(ctx);
      for (const f of st.feedAfter.splice(0)) { try { f(); } catch (_) { /* the next */ } }
    };
    let p = null;
    try { p = ctx.resume(); } catch (_) { p = null; }
    if (ctx.state === "running" && !st.feedSuspending) { if (p && p.catch) p.catch(() => {}); play(); return true; }
    if (p && p.then) p.then(play, play); else play();
    return true;
  }
  // (never a second warble while one is still ahead on its clock: a refused resume freezes it, and they would all
  // play together later)
  function feedWarble(ctx) {
    if (st.feedNotesEnd && ctx.currentTime < st.feedNotesEnd) return;
    if (window.LivePlayer && LivePlayer.duck) LivePlayer.duck(FEED_DUCK_MS);
    const t0 = ctx.currentTime + 0.02;
    st.feedNotesEnd = t0 + 0.48 + 0.15;
    [[784, 0], [523, 0.16], [784, 0.32], [523, 0.48]].forEach(([hz, at]) => {        // a warble: unlike the chimes
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.type = "square";
      o.frequency.value = hz;
      g.gain.setValueAtTime(0, t0 + at);
      g.gain.linearRampToValueAtTime(0.07, t0 + at + 0.01);
      g.gain.setValueAtTime(0.07, t0 + at + 0.11);
      g.gain.linearRampToValueAtTime(0.0001, t0 + at + 0.14);
      o.connect(g).connect(ctx.destination);
      o.start(t0 + at);
      o.stop(t0 + at + 0.15);
    });
    feedIdle();
  }
  // "Notification, Fire, 12 Example St": the type, the subtype (not when it is the type again), the address; a part
  // missing is left out. The commas are speechSynthesis's pauses (never read aloud); the address goes as it is. Nothing
  // else of the incident (the county app's rule: type and address only). The address is address_alert (built on the
  // hub only from what parsed: sources.alert_location), never the address shown: a feed's free text is never spoken
  function feedWords(inc) {
    const nm = (list, c) => (c && typeof nameOf === "function" ? String(nameOf(list, c) || "").trim() : "");
    const parts = [];
    for (const p of [nm("event_types", inc.type), nm("event_subtypes", inc.subtype)]) {
      if (p && !parts.some((q) => q.toLowerCase() === p.toLowerCase())) parts.push(p);
    }
    const a = String(inc.address_alert || "").trim();
    if (a) parts.push(a);
    return parts.join(", ");
  }
  function feedSpeak(list) {
    const ss = window.speechSynthesis;
    if (!ss || typeof SpeechSynthesisUtterance === "undefined") return;
    setTimeout(() => {                                   // after the tone
      for (const inc of list.slice(0, FEED_MAX_SPOKEN)) {
        const w = feedWords(inc);
        if (w) ss.speak(new SpeechSynthesisUtterance(w));
      }
    }, 800);
  }
  // incs: the state's incidents; now: the hub's clock. Returns the incidents that sounded (for tests).
  function feedIncidents(incs, now) {
    if (!Array.isArray(incs)) return [];                  // no state yet: nothing is seeded
    const feed = (incs || []).filter((i) => i && i.source === FEED_SOURCE);
    const first = st.feedSeen === null;
    if (first) st.feedSeen = new Set();
    const fresh = [];
    for (const i of feed) {
      if (st.feedSeen.has(i.id)) continue;
      st.feedSeen.add(i.id);
      if (!first && !(now - (i.created_at || 0) > FEED_FRESH_S)) fresh.push(i);
    }
    if (!fresh.length || !st.alerts.feedTone) return [];
    feedTone(() => { if (st.alerts.feedSpeak) feedSpeak(fresh); });
    return fresh;
  }

  // An open call that turned worse (cad/worse.py: the incident's "worse" {at, label}): a banner, and the new call's
  // tone when that is on, once per announcement; the first state seen only seeds, one older than FEED_FRESH_S never sounds.
  st.worseSeen = null;
  function worseIncidents(incs, now) {
    if (!Array.isArray(incs)) return [];
    const got = incs.filter((i) => i && i.worse);
    const first = st.worseSeen === null;
    if (first) st.worseSeen = new Set();
    const fresh = [];
    for (const i of got) {
      const k = `${i.id}|${i.worse.at}`;
      if (st.worseSeen.has(k)) continue;
      st.worseSeen.add(k);
      if (!first && !(now - i.worse.at > FEED_FRESH_S)) fresh.push(i);
    }
    if (!fresh.length) return [];
    for (const i of fresh.slice(0, FEED_MAX_SPOKEN)) UI.toast(/^Up(grade|date)\b/.test(i.worse.label) ? i.worse.label : `Now: ${i.worse.label}`, "alert", i.address || "", TOAST_MS);
    if (st.alerts.feedTone) feedTone(() => { if (st.alerts.feedSpeak) feedSpeak(fresh); });
    return fresh;
  }

  function toast(text, sub) {          // ui.js's toast, held longer: a unit keyed up
    UI.toast(text, "ok", sub, TOAST_MS);
  }

  // The phone pre-alert (prealert.js): a toast, and the chime when it is on, unless turned off here.
  function prealert(text, sub) {
    if (!st.alerts.prealert) return;
    UI.toast(text, "alert", sub, TOAST_MS);
    ring();
  }

  function alertNew(entries) {
    const fresh = [];
    const now = new Set();
    for (const e of entries) {
      for (const rig of (e.rig || "").split(/,\s*/).filter(Boolean)) {
        const k = `${e.key}|${rig}`;
        now.add(k);
        if (st.seen && !st.seen.has(k)) fresh.push([rig, e]);
      }
    }
    // keep keys a little while so a flicker doesn't alert twice
    st.seen = new Set([...now, ...[...(st.seen || [])].slice(-200)]);
    if (!st.alerts.on || !fresh.length) return;
    const want = chosen();
    let rang = false;
    for (const [rig, e] of fresh) {
      if (!want.has(rig) || alerted(rig, e)) continue;
      // one first seen already over (an MDC post-ID: the ID comes on release) alerts as a key-up, only late (the
      // admin, 2026-12-03): the same TX toast and chime, never an "ended" one
      toast(`TX ${rig} ${ch(e)}`, [e.radio_id ? `radio ${e.radio_id}` : "", e.label || ""].filter(Boolean).join(", "));
      if (!rang) { ring(); rang = true; }
    }
  }
  // Once per transmission: a radio that sends its ID at key-up and again on release may come back as another entry
  // (its release's start a moment off the carrier's): the same rig on the same channel starting within SAME_TX_S of
  // one already alerted is that one
  const SAME_TX_S = 2;
  st.alerted = [];
  function alerted(rig, e) {
    const c = ch(e), at = +e.since || +e.talk_since || 0;
    if (st.alerted.some((a) => a.rig === rig && a.c === c && Math.abs(a.at - at) < SAME_TX_S)) return true;
    st.alerted = [...st.alerted.slice(-49), { rig, c, at }];
    return false;
  }

  // ---- recent talkers (the player bar's history, live-player.js): who spoke last, for a short while ------------------
  // The talk alerts' units (chosen(): the same rigs, as the hub names them), whether the alerts are on or not, newest
  // first, HIST_MAX at most, each gone HIST_MS after it was last on the air. Never a sound.
  const HIST = { max: 4, ms: 45000 };
  st.hist = [];
  function sourceKey(e) {         // the Radio view's source key (sizeup/sourcekeys.py): fm:<label>, p25:<system>:<tg>
    if (e.system === "p25") return `p25:${String(e.key || "").split(":")[1] || "westchester"}:${e.tg}`;
    return `fm:${e.channel || ""}`;
  }
  function noteHistory(entries, now = Date.now()) {
    if (!st.rigs) return;          // (chosen() needs the unit list: the next state)
    const want = chosen();
    for (const e of entries) {
      for (const rig of (e.rig || "").split(/,\s*/).filter(Boolean)) {
        if (!want.has(rig)) continue;
        const k = `${e.key}|${rig}`;
        const h = st.hist.find((x) => x.k === k);
        if (h) { h.at = now; h.ended = !!e.ended; continue; }
        st.hist.push({ k, rig, name: ch(e), radio_id: e.radio_id || "", label: e.label || "", source: sourceKey(e),
                       since: +e.talk_since || +e.since || now / 1000, at: now, first: now, ended: !!e.ended });
      }
    }
    st.hist.sort((a, b) => b.first - a.first || b.since - a.since);      // (one push's: by when each keyed up)
    st.hist = st.hist.slice(0, HIST.max);
  }
  // the talkers still shown now, newest first
  function history(now = Date.now()) {
    st.hist = st.hist.filter((h) => now - h.at < HIST.ms);
    return st.hist.slice();
  }

  function update(talking, paging) {
    st.talking = Array.isArray(talking) ? talking : [];
    st.paging = Array.isArray(paging) ? paging : [];
    renderStrip();
    if (!st.rigs && (st.alerts.on || st.talking.some((e) => e.rig))) loadRigs().then(() => { noteHistory(st.talking); histChanged(); });
    alertNew(st.talking);
    noteHistory(st.talking);
    histChanged();
  }
  function histChanged() {
    if (typeof st.onHist === "function") { try { st.onHist(); } catch (_) { /* never breaks the push */ } }
  }

  // ---- the alert settings ------------------------------------------------------------------------

  function renderButton() {
    if (!st.btn) return;
    const a = st.alerts;
    st.btn.replaceChildren(window.Icon ? Icon("bell") : "",
      el("span", "lbl", a.on ? (a.chime && !st.chimeOk ? "Alerts: tap for sound" : "Alerts on") : "Alerts"));
    st.btn.classList.toggle("active", a.on);
    st.btn.title = a.on ? `Talk alerts: ${(a.units || ["PCFD engines and rescues"]).length > 6 ? "chosen units"
      : (a.units || ["PCFD engines and rescues"]).join(", ")}${a.chime ? ", chime" : ""}`
      : "Talk alerts off";
  }

  function mountAlerts(box) {
    if (!box) return;
    st.btn = el("button", "nav alerts-btn");
    st.btn.type = "button";
    st.btn.setAttribute("aria-label", "Talk alerts");
    st.btn.setAttribute("aria-haspopup", "dialog");
    st.btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (st.alerts.on && st.alerts.chime && !st.chimeOk) unlockChime();
      togglePanel();
    });
    box.replaceChildren(st.btn);
    renderButton();
    document.addEventListener("click", (ev) => {
      if (st.panel && !st.panel.hidden && !st.panel.contains(ev.target) && ev.target !== st.btn) hidePanel();
    });
    document.addEventListener("keydown", (ev) => {         // Esc: closed, and the focus back on the button
      if (ev.key !== "Escape" || !st.panel || st.panel.hidden) return;
      const inside = st.panel.contains(document.activeElement);
      hidePanel();
      if (inside) st.btn.focus();
    });
  }

  function hidePanel() {
    st.panel.hidden = true;
    st.btn.setAttribute("aria-expanded", "false");
  }
  async function togglePanel() {
    if (st.panel && !st.panel.hidden) { hidePanel(); return; }
    st.btn.setAttribute("aria-expanded", "true");
    if (!st.panel) {
      st.panel = el("div", "alerts-panel");
      st.panel.setAttribute("role", "dialog");
      st.panel.setAttribute("aria-label", "Talk alerts");
      document.body.append(st.panel);
    }
    st.panel.hidden = false;
    st.panel.replaceChildren(el("div", "loading", "Loading"));
    await loadRigs();
    renderPanel();
    const first = st.panel.querySelector("input, button");
    if (first) first.focus();
  }

  function check(text, on, onChange, cls = "") {
    const l = el("label", "check " + cls);
    const i = el("input");
    i.type = "checkbox";
    i.checked = on;
    i.addEventListener("change", () => onChange(i.checked));
    l.append(i, el("span", "", text));
    return l;
  }

  function tip(node, text) {
    node.title = text;
    return node;
  }

  function renderPanel() {
    const p = st.panel, a = st.alerts;
    const head = el("div", "ap-head");
    head.append(el("b", "", "Talk alerts"), el("span", "spacer"));
    const x = el("button", "icon quiet sm");
    x.append(window.Icon ? Icon("x") : "✕");
    x.type = "button";
    x.setAttribute("aria-label", "Close");
    x.title = "Close (Esc)";
    x.addEventListener("click", () => { hidePanel(); st.btn.focus(); });
    head.append(x);
    const opts = el("div", "ap-opts");
    opts.append(check("Alerts on", a.on, (v) => { a.on = v; saveAlerts(); renderButton(); renderPanel(); }),
                check("Chime", a.chime, (v) => { a.chime = v; saveAlerts(); if (v) unlockChime(); renderButton(); }),
                check("Phone pre-alert", a.prealert, (v) => { a.prealert = v; saveAlerts(); }),
                tip(check("CAD Times incident: tone", a.feedTone, (v) => { a.feedTone = v; saveAlerts(); if (v) feedTone(); renderPanel(); }),
                    "A short warble when a new CAD Times incident arrives (not on updates), over the live player"),
                tip(check("Speak type and location", a.feedSpeak, (v) => { a.feedSpeak = v; saveAlerts(); }, a.feedTone ? "" : "off"),
                    "After the tone, say the new incident's type and location once (this browser's voice)"));
    const want = chosen();
    const set = (names) => { a.units = [...names]; saveAlerts(); renderButton(); renderPanel(); };
    const quick = el("div", "ap-quick");
    for (const [t, fn] of [["Engines & rescues", () => defaultUnits()],
                           ["All PCFD", () => st.rigs.filter((u) => u.pcfd).map((u) => u.name)],
                           ["None", () => []]]) {
      const b = el("button", "mini", t);
      b.type = "button";
      b.addEventListener("click", () => set(fn()));
      quick.append(b);
    }
    const grid = el("div", "ap-units");
    const groups = [["PCFD", st.rigs.filter((u) => u.pcfd)], ["Others", st.rigs.filter((u) => !u.pcfd)]];
    for (const [title, rows] of groups) {
      if (!rows.length) continue;
      grid.append(el("div", "ap-gtitle dim", title));
      const g = el("div", "ap-grid");
      for (const u of rows) {
        g.append(check(u.name, want.has(u.name), (v) => {
          const s = chosen();
          if (v) s.add(u.name); else s.delete(u.name);
          set(s);
        }, "ap-unit"));
      }
      grid.append(g);
    }
    if (!st.rigs.length) grid.append(el("div", "dim", "No unit list"));
    const note = el("div", "dim small", "This browser only");
    note.title = "A toast when a chosen unit keys up (P25: when the radio is named; FG1 / FG2: when its MDC or FleetSync ID decodes while it talks; "
      + "an ID that only comes on release: the same toast, when it decodes). "
      + "Phone pre-alert: a toast (and the chime, when on) when Tapout hears the HQ phone ring, even with talk alerts off.";
    p.replaceChildren(head, opts, quick, grid, note);
    if (!a.on) grid.classList.add("off");
  }

  // ---- transmission rows ---------------------------------------------------------------------------

  // "E63 · 6301": the rig and the raw radio ID (and the talker alias when it says more).
  function rigTag(t) {
    const box = el("span", "rigtag");
    if (t.rig) {
      const b = el("b", "unit rig", t.rig);
      if (talkingFor(t.rig.split(/,\s*/)[0])) b.classList.add("talking");
      box.append(b);
      const extra = [t.radio_id, t.unit && t.unit !== t.rig && t.unit !== t.radio_id ? t.unit : ""].filter(Boolean);
      if (extra.length) box.append(el("span", "dim rid", extra.join(" ")));
    } else if (t.unit) {
      box.append(el("b", "unit", t.unit));
      if (t.radio_id && t.radio_id !== t.unit) box.append(el("span", "dim rid", t.radio_id));
    } else if (t.radio_id) {
      box.append(el("b", "unit", t.radio_id));
    }
    return box.childNodes.length ? box : null;
  }

  return { update, feedIncidents, worseIncidents, history, HIST, talkingFor, rigTag, mountAlerts, label, chipClass, who, shown, toast, prealert, fillPaging, pageTags, shortName,
           get talking() { return st.talking; }, get paging() { return st.paging; },
           set onHistory(f) { st.onHist = f; } };
})();
