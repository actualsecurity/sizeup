// The emergency alarm (GitHub #128, sizeup/cad/alarms.py): the P25 emergency button, or a mayday / "emergency
// traffic" / "firefighter down" heard on our fire channels. The CAD state carries "alarms": {open, notices,
// recent, drill}; nothing here decides what is an emergency, it only shows what the server raised.
//
//   On /cad and /monitor: a full-screen red overlay over everything, large type, one card per open alarm
//   (further alarms stack): what (the button, the words), who (talker alias, rig, radio ID), the channel, the
//   time, the transcript with the words marked, the units it names, the event it is on, Replay (the clip), and
//   Acknowledge (dispatchers and admins: who and when go on record and into the event's chronology; a viewer
//   sees it and can't). It stays until acknowledged. A drill (Settings > App > Console > Alerts > Emergency alarms) says DRILL, in amber.
//   A distinct repeating two-tone sound plays while one is open, whatever the talk alerts' chime is set to.
//   Browsers play sound only after a click or key on the page: any one unlocks it, and until then the header
//   and the overlay say "Tap to enable alarm sound".
//   Notices (the button on someone else's talkgroup): a strip under the header, no sound, until acknowledged.
//   A quiet one (a service Settings > Radios > Emergencies doesn't list: a bus, DOT): no strip, no toast.
//   The emergency window ("windows": the button's talkgroup and radio kept, Record on or off, until
//   [p25] emergency_window_min after its last key-up): "Recording until 20:09" on the card, the notice, and
//   after the acknowledgement its own line in the strip, each with All clear (dispatchers and admins: resolved,
//   not just seen; the window closes, here and on the station). Acknowledge leaves the window running.
//   A mayday heard in the words has All clear too ("held"): after the acknowledgement it stays on the strip,
//   through reloads and restarts, until someone gives it.
//
//   Alarm.mountSettings(card)   Settings > App > Console > Alerts: the keywords, the fire channels, other talkgroups, drill
"use strict";

window.Alarm = (() => {
  const st = { possible: [], put: new Set(), lapse: 0, ctx: null, timer: null, open: [], notices: [], windows: [], held: [], top: 0, more: 0, noticesMore: 0, all: null, allSig: "", gone: new Map(), known: new Map(), asking: null, loaded: false, acked: new Set(), cleared: new Set(), seen: null,
               busy: new Set(), playing: null, audio: null, overlay: null, strip: null, pill: null };

  function mk(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }
  function btn(text, cls, fn) {
    const b = mk("button", cls, text);
    b.type = "button";
    b.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); fn(b); });
    return b;
  }
  const hms = (t) => (t ? new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }) : "");
  const hm = (t) => (t ? new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false }) : "");
  // the emergency window an alarm opened (its talkgroup's), and how it reads: "Recording until 20:09 (emergency)"
  const windowOf = (a) => st.windows.find((w) => w.alarm_id === a.id)
    || (a.emergency && a.talkgroup !== null && a.talkgroup !== undefined ? st.windows.find((w) => w.talkgroup === a.talkgroup) : null);
  // resolved by All clear: the button, or a mayday heard at the full alarm level (alarms.held_until_clear)
  const heard = (a) => a.source !== "adsb" && a.level === "alarm" && (a.keywords || []).length > 0;
  const resolvable = (a) => !!a.emergency || heard(a);
  const untilText = (w) => `Recording until ${hm(w.until)} (emergency)`;
  // a channel's one name (cad.js chName: radio-names.js), its real label (or its talkgroup) where that isn't loaded
  const ch = (a) => (typeof chName === "function" && (a.channel || (a.talkgroup !== null && a.talkgroup !== undefined))
    ? chName(a) : a.channel || `TG ${a.talkgroup}`);
  const windowTitle = (w) => `Everything on ${ch(w)}${(w.radios || []).length ? `, and radio `
    + `${w.radios.join(", ")} on any talkgroup,` : ""} is kept until ${hm(w.until)}, even with Record off: the emergency `
    + "window. All clear ends it now; Acknowledge doesn't.";
  const dispatcher = () => (typeof canDo === "function" ? canDo("dispatch") : true);
  const signedIn = () => !!(typeof cad !== "undefined" && cad.who && cad.who.email);
  const opName = () => (typeof operator === "function" ? operator() : "");

  // ---- the sound: Web Audio, a two-tone siren (high-low), repeating; unlocked by any click or key ----------

  // The context runs while an alarm is open, and IDLE_MS after the last one closed (or the click that unlocked it) it
  // is suspended: a running AudioContext keeps the OS's audio engine busy however silent (the admin's Mac's coreaudiod
  // at ~216 % CPU with consoles open). Once a click let it run (unlocked), a suspended one still counts as able to
  // sound: every burst asks it to resume (a no-op when it runs; it also undoes a suspend still in flight: WebKit says
  // "running" until its suspend() settles) and is scheduled at once on its clock, so it sounds the moment it runs
  // again. Not running WAKE_MS after a burst asked (a resume held or refused): sound is not OK (stuck), and the header
  // and the overlay ask for a tap again. Never more than one burst's notes ahead on the clock (a frozen one: they wait
  // and play once, never a pile)
  const IDLE_MS = 3000;
  const WAKE_MS = 1000;
  function ctx() {
    if (!st.ctx) {
      const C = window.AudioContext || window.webkitAudioContext;
      if (C) { try { st.ctx = new C(); } catch (_) { st.ctx = null; } }
      if (st.ctx) {
        const seen = () => {
          if (st.ctx.state !== "running") return;
          st.unlocked = true;
          if (st.stuck) { st.stuck = false; draw(); }
        };
        if (st.ctx.addEventListener) st.ctx.addEventListener("statechange", seen);
        seen();
      }
    }
    return st.ctx;
  }
  // it can sound (a suspended one too, once unlocked): what the siren goes by
  const canSound = () => !!(st.ctx && (st.ctx.state === "running" || (st.unlocked && st.ctx.state === "suspended")));
  // ... and nothing says otherwise: what the header and the overlay go by
  const soundOk = () => canSound() && !st.stuck;
  function unlock() {
    const c = ctx();
    if (!c || (c.state === "running" && !st.stuck && !st.suspending)) return;
    c.resume().then(() => { st.unlocked = true; st.stuck = false; draw(); sound(); }).catch(() => {});
  }
  // nothing open: suspended IDLE_MS on (never while an alarm is open or its siren repeats)
  // (called with every state push: armed once, from when it fell idle)
  function idle() {
    if (st.open.length || st.timer) { clearTimeout(st.idleT); st.idleT = 0; return; }
    if (st.idleT || !st.ctx || st.ctx.state !== "running") return;
    st.idleT = setTimeout(() => {
      st.idleT = 0;
      const c = st.ctx;
      if (!c || c.state !== "running" || st.open.length || st.timer || !c.suspend) return;
      st.suspending = true;
      const done = () => { st.suspending = false; };
      c.suspend().then(done, done);
    }, IDLE_MS);
  }
  document.addEventListener("pointerdown", unlock, true);
  document.addEventListener("keydown", unlock, true);

  function wake(c) {
    try { const p = c.resume(); if (p && p.catch) p.catch(() => {}); } catch (_) { /* refused: judged below */ }
    clearTimeout(st.wakeT);
    st.wakeT = setTimeout(() => {
      if (c.state === "running" && !st.suspending) return;
      if (!st.stuck) { st.stuck = true; draw(); }
    }, WAKE_MS);
  }
  function burst() {
    const c = st.ctx;
    if (!c) return;
    if (c.state !== "running" && !(st.unlocked && c.state === "suspended")) return;   // never unlocked: no sound
    if (st.unlocked) wake(c);
    if (st.notesEnd && c.currentTime < st.notesEnd) return;     // the last burst's notes still ahead: never a pile
    const t0 = c.currentTime + 0.02;
    for (let i = 0; i < 4; i++) {
      const o = c.createOscillator(), g = c.createGain();
      o.type = "square";
      o.frequency.value = i % 2 ? 740 : 1180;
      const a = t0 + i * 0.32;
      g.gain.setValueAtTime(0, a);
      g.gain.linearRampToValueAtTime(0.18, a + 0.02);
      g.gain.setValueAtTime(0.18, a + 0.27);
      g.gain.linearRampToValueAtTime(0, a + 0.3);
      o.connect(g).connect(c.destination);
      o.start(a);
      o.stop(a + 0.31);
    }
    st.notesEnd = t0 + 3 * 0.32 + 0.31;
  }
  function sound() {
    const want = st.open.length > 0 && canSound();               // (stuck too: its burst waits on the clock)
    if (want && !st.timer) {
      burst();
      st.timer = setInterval(burst, 2000);
    } else if (!want && st.timer) {
      clearInterval(st.timer);
      st.timer = null;
    }
    idle();
  }

  // ---- the overlay ----------------------------------------------------------------------------------------

  function marked(text, spans) {
    const p = mk("p", "alarm-text");
    if (!text) { p.append(mk("span", "dim", "Transcript not in yet")); return p; }
    let k = 0;
    for (const [a, b] of spans || []) {
      if (a < k || b > text.length) continue;
      if (a > k) p.append(text.slice(k, a));
      p.append(mk("mark", "alarm-mark", text.slice(a, b)));
      k = b;
    }
    if (k < text.length) p.append(text.slice(k));
    return p;
  }

  async function ack(a, b) {
    if (!signedIn() && !opName()) {
      UI.toast("Name needed: Operator, top right", "alert", "To acknowledge");
      return;
    }
    st.busy.add(a.id);
    b.disabled = true;
    try {
      await api("POST", `/api/cad/alarm/${a.id}/ack`, { operator: opName() });
      st.acked.add(a.id);
      st.open = st.open.filter((x) => x.id !== a.id);
      st.notices = st.notices.filter((x) => x.id !== a.id);
      // on the strip at once, not only from the next state push
      if (heard(a) && !st.held.some((x) => x.id === a.id)) st.held = [...st.held, { ...a, ack_by: opName() }];
      draw();
      sound();
    } catch (e) {
      UI.toast(`Not acknowledged: ${e.message}`, "alert");
      b.disabled = false;
    } finally {
      st.busy.delete(a.id);
    }
  }

  // All clear: resolved ("things are ok"), not just seen: the emergency window closes (acknowledged too)
  async function allClear(a, b) {
    if (!signedIn() && !opName()) {
      UI.toast("Name needed: Operator, top right", "alert", "To give the all clear");
      return;
    }
    st.busy.add(a.id);
    b.disabled = true;
    try {
      await api("POST", `/api/cad/alarm/${a.id}/clear`, { operator: opName() });
      st.acked.add(a.id);
      st.cleared.add(a.id);
      st.gone.set(a.id, Date.now());
      st.open = st.open.filter((x) => x.id !== a.id);
      st.notices = st.notices.filter((x) => x.id !== a.id);
      st.windows = st.windows.filter((w) => w.alarm_id !== a.id);
      st.held = st.held.filter((x) => x.id !== a.id);
      draw();
      sound();
    } catch (e) {
      UI.toast(`No all clear: ${e.message}`, "alert");
      b.disabled = false;
    } finally {
      st.busy.delete(a.id);
    }
  }
  // never a tap onto another alarm: when any All clear appears, moves or changes its alarm by itself, every one waits
  // SETTLE_MS (a person's own scrolling is not that)
  const SETTLE_MS = 900;
  function spots() {
    const got = [];
    for (const b of (document.querySelectorAll ? document.querySelectorAll(".alarm-allclear:not(.alarm-confirm-yes)") : [])) {
      if (!b.getClientRects().length) continue;
      const r = b.getBoundingClientRect();
      got.push(`${b.dataset.aid}@${Math.round(r.left)},${Math.round(r.top)}`);
    }
    return got.join(" ");
  }
  function hold() {
    st.settleAt = Date.now() + SETTLE_MS;
    clearTimeout(st.settleT);
    st.settleT = setTimeout(arm, SETTLE_MS + 20);
    arm();
  }
  // moved from outside a draw (the window's size, the header's)
  function moved() {
    const now = spots();
    if (st.loaded && now !== st.spots) hold();
    st.spots = now;
  }
  document.addEventListener("scroll", () => { st.spots = spots(); }, true);
  function arm() {
    const wait = Date.now() < (st.settleAt || 0);
    for (const b of (document.querySelectorAll ? document.querySelectorAll(".alarm-allclear") : [])) {
      if (wait) b.setAttribute("aria-disabled", "true");
      else b.removeAttribute("aria-disabled");
    }
  }
  const inert = (b) => b.getAttribute("aria-disabled") === "true";

  // the alarms an All clear could mean just now: more than one, and it asks which by name
  function several(id) {
    const ids = new Set([...st.open, ...st.held, ...st.notices.filter((a) => a.emergency)].map((a) => a.id));
    for (const w of st.windows) if (w.alarm_id) ids.add(w.alarm_id);
    ids.add(id);
    return ids.size > 1;
  }
  const onScreen = (id) => [...st.open, ...st.held, ...st.notices].some((a) => a.id === id)
    || st.windows.some((w) => w.alarm_id === id);
  // true: go ahead (only one alarm: the tap is enough), or the person said so to this alarm's name
  function confirmClear(id, hint) {
    if (!several(id)) return Promise.resolve(true);
    if (st.asking) UI.dialog.close(st.asking.el);
    const a = st.known.get(id) || { ...hint, id };
    return new Promise((resolve) => {
      let yes = false;
      const ov = mk("div", "overlay alarm-confirm");
      const panel = mk("div", "dialog narrow");
      panel.setAttribute("role", "alertdialog");
      panel.setAttribute("aria-modal", "true");
      panel.setAttribute("aria-label", "All clear");
      const head = mk("div", "dialog-head");
      head.append(mk("h2", "dialog-title", "All clear?"));
      const body = mk("div", "dialog-body");
      const what = `${a.drill ? "DRILL · " : ""}${String(a.what || "emergency").toUpperCase()}`;
      body.append(mk("b", "", what), mk("p", "alarm-confirm-who", `${a.who || "unidentified radio"} on ${ch(a)} at ${hms(a.at)}`));
      if (a.text) body.append(mk("p", "dim", `“${a.text}”`));
      const foot = mk("div", "dialog-foot");
      const no = btn("Cancel", "", () => UI.dialog.close(ov));
      const ok = btn(`All clear: ${a.who || "this alarm"}`, "primary alarm-allclear alarm-confirm-yes", (b) => {
        if (inert(b)) return;
        yes = true;
        UI.dialog.close(ov);
      });
      foot.append(no, ok);
      panel.append(head, body, foot);
      ov.append(panel);
      document.body.append(ov);
      ov._uiScrim = true;                                  // (a stray tap beside it, a double one, dismisses nothing)
      st.asking = { id, el: ov, listed: onScreen(id) };
      UI.dialog.open(ov, { focus: no, onClose: () => { if (st.asking && st.asking.el === ov) st.asking = null; ov.remove(); resolve(yes); } });
      hold();                                             // (not by the second tap of a double one)
    });
  }
  function clearButton(a, cls) {
    const b = btn("All clear", `${cls} alarm-allclear`, async (x) => {
      if (!inert(x) && await confirmClear(a.id, a)) allClear(a, x);
    });
    b.dataset.aid = a.id;
    b.title = (a.emergency === false ? "Resolved. " : "Resolved: ends the emergency window now "
      + "(its talkgroup and radio are no longer kept with Record off). ") + "Acknowledge only says it was seen.";
    b.disabled = st.busy.has(a.id);
    return b;
  }

  function replay(a, b) {
    if (st.playing === a.id && st.audio) {
      st.audio.pause();
      st.playing = null;
      b.textContent = b.dataset.label || "Replay";
      return;
    }
    if (st.audio) st.audio.pause();
    st.audio = new Audio(`/api/audio/${encodeURIComponent(a.traffic_id)}.wav`);
    st.playing = a.id;
    b.textContent = "Stop";
    const label = b.dataset.label || "Replay";
    st.audio.addEventListener("ended", () => { st.playing = null; b.textContent = label; });
    st.audio.play().catch((e) => { st.playing = null; b.textContent = label; UI.toast(`Can't play: ${e.message}`, "alert"); });
  }

  // a mayday one model heard and a second read as something else (#1664): a silent line, no alarm
  async function dismiss(p) {
    st.put.add(p.id);
    try {
      await api("POST", `/api/cad/possible-mayday/${p.id}/dismiss`, {});
    } catch (e) {
      st.put.delete(p.id);
      UI.toast(`Not dismissed: ${e.message}`, "alert");
    }
    update();
  }
  function possibleRow(p) {
    const r = mk("div", "alarm-notice alarm-possible");
    r.append(mk("b", "", "Possible mayday, not confirmed"), mk("span", "", ` ${p.who} on ${ch(p)} at ${hms(p.at)}`),
      mk("span", "dim", `“${p.text}” · ` + (p.second ? `2nd: “${p.second}”` : "no second reading")), mk("span", "spacer"));
    if (p.has_clip) {
      const key = `p${p.id}`;
      const b = btn(st.playing === key ? "Stop" : "Play", "sm", (x) => replay({ id: key, traffic_id: p.traffic_id }, x));
      b.dataset.label = "Play";
      r.append(b);
    }
    if (dispatcher()) r.append(btn("Dismiss", "sm", () => dismiss(p)));
    return r;
  }

  // "N more": the state lists only so many; every unacknowledged one is asked for, and again as the list changes
  async function showAll() {
    try {
      st.all = (await api("GET", "/api/cad/alarms")).all || null;
      st.asked = true;
      update();
    } catch (e) {
      UI.toast(`Not listed: ${e.message}`, "alert");
    }
  }
  function moreButton(n, cls) {
    const b = btn(`${n} more`, `${cls} alarm-more`, showAll);
    b.title = "Show every unacknowledged one";
    return b;
  }
  // the state's list and, once "N more" was pressed, the rest, in the order heard
  function whole(listed, all, more) {
    if (!all || !more) return listed || [];
    const got = new Map([...all, ...(listed || [])].map((a) => [a.id, a]));
    return [...got.values()].sort((x, y) => x.at - y.at || x.id - y.id);
  }

  function card(a) {
    const c = mk("article", `alarm-card${a.drill ? " drill" : ""}`);
    c.setAttribute("aria-label", `${a.drill ? "Drill: " : ""}${a.what} ${a.who} on ${ch(a)}`);
    const head = mk("div", "alarm-what");
    if (a.drill) head.append(mk("span", "alarm-drill", "DRILL"));
    head.append(mk("span", "", a.what.toUpperCase()));
    c.append(head);
    const who = mk("div", "alarm-who");
    who.append(mk("b", "", a.who));
    const tk = a.talker || {};
    const unit = (tk.units || [])[0];
    if (unit && unit[1]) who.append(mk("span", "", ` · ${unit[1]}`));
    if (a.radio_id) who.append(mk("span", "", ` · radio ${a.radio_id}`));
    c.append(who);
    c.append(mk("div", "alarm-where", `${ch(a)}${a.talkgroup !== null && a.talkgroup !== undefined ? ` (TG ${a.talkgroup})` : ""} · ${hms(a.at)}`));
    const w = windowOf(a);
    if (w) {
      const r = mk("div", "alarm-meta alarm-window", untilText(w));
      r.title = windowTitle(w);
      c.append(r);
    }
    c.append(marked(a.text, a.spans));
    if ((a.named || []).length) c.append(mk("div", "alarm-meta", `Units named: ${a.named.join(", ")}`));
    if (a.incident_id) {
      const ev = `${a.incident_number || `Event ${a.incident_id}`}${a.incident_address ? ` · ${a.incident_address}` : ""}`;
      if (!BOARD && typeof selectIncident === "function") {
        c.append(btn(`On ${ev}`, "nav alarm-ev", () => selectIncident(a.incident_id)));
      } else {
        c.append(mk("div", "alarm-meta", `On ${ev}`));
      }
    } else {
      c.append(mk("div", "alarm-meta", "Not on an open event"));
    }
    if (a.push_why) {                                     // the console is the same; only the phones weren't told
      const r = mk("div", "alarm-meta alarm-nopush", "No push: not ours");
      r.title = a.push_why;
      c.append(r);
    }
    const row = mk("div", "alarm-btns");
    if (a.has_clip) row.append(btn(st.playing === a.id ? "Stop" : "Replay", "lg", (b) => replay(a, b)));
    if (dispatcher()) {
      const b = btn("Acknowledge", "lg primary alarm-ack", (x) => ack(a, x));
      b.disabled = st.busy.has(a.id);
      row.append(b);
      if (resolvable(a)) row.append(clearButton(a, "lg alarm-clear"));
    } else {
      row.append(mk("span", "alarm-meta", "Dispatchers acknowledge it (you can't: viewer)"));
    }
    c.append(row);
    return c;
  }

  function soundButton() {
    const b = btn("Tap to enable alarm sound", "lg alarm-unlock", () => { unlock(); });
    b.setAttribute("data-local", "");                     // needs no server (LiveConn keeps it on)
    return b;
  }

  // a held mayday's row can stay for hours (a "possible mayday" line for minutes): the page moves down by the strip's height while one is there, so it covers
  // nothing (the New call button is right under the header)
  function fit() {
    if (!document.documentElement) return;                      // (a test's stand-in document)
    const hdr = document.querySelector("body > header");         // under the header as tall as it is (a phone's wraps)
    if (hdr) document.documentElement.style.setProperty("--alarm-top", `${hdr.offsetHeight}px`);
    const h = st.strip && !st.strip.hidden && st.strip.querySelector(".alarm-held, .alarm-possible")
      ? st.strip.offsetHeight : 0;
    document.documentElement.style.setProperty("--alarm-held-h", `${h}px`);
  }

  // the children of parent as items say ({key, sig, make}), in that order: a child whose sig is unchanged is left as it
  // is (its button, the scroll), a changed one is replaced where it was
  function sync(parent, items) {
    const have = new Map([...parent.children].map((n) => [n.dataset.key, n]));
    items.forEach((it, i) => {
      let n = have.get(it.key);
      have.delete(it.key);
      const sig = it.sig || "";
      if (!n || n._sig !== sig) {
        const m = it.make();
        m.dataset.key = it.key;
        m._sig = sig;
        if (n) n.replaceWith(m);
        n = m;
      }
      if (parent.children[i] !== n) parent.insertBefore(n, parent.children[i] || null);
    });
    for (const n of have.values()) n.remove();
  }

  function draw() {
    const before = st.loaded ? spots() : null;
    if (!st.overlay) {
      st.overlay = mk("div", "alarm-overlay");
      st.overlay.setAttribute("role", "alertdialog");
      st.overlay.setAttribute("aria-modal", "true");
      st.overlay.setAttribute("aria-label", "Emergency alarm");
      st.overlay.hidden = true;
      document.body.append(st.overlay);
    }
    const open = st.open;
    st.overlay.hidden = !open.length;
    st.overlay.classList.toggle("drill", open.length > 0 && open.every((a) => a.drill));
    if (open.length) {
      const allDrill = open.every((a) => a.drill);
      sync(st.overlay, [
        { key: "head", sig: JSON.stringify([open.length, st.more, allDrill, soundOk()]), make: () => {
          const top = mk("div", "alarm-head");
          top.append(mk("h1", "alarm-title", allDrill ? "DRILL — EMERGENCY" : "EMERGENCY"));
          if (open.length > 1) top.append(mk("span", "alarm-count", `${open.length + st.more} open`));
          if (st.more) top.append(moreButton(st.more, "lg"));
          if (allDrill) top.append(mk("span", "alarm-meta", "Training: not a real emergency"));
          if (!soundOk()) top.append(soundButton());
          return top;
        } },
        { key: "list", make: () => mk("div", "alarm-list") }]);
      sync(st.overlay.children[1], open.slice().reverse().map((a) => ({       // the newest on top
        key: `c${a.id}`,
        sig: JSON.stringify([a, ch(a), (windowOf(a) || {}).until, st.busy.has(a.id), st.playing === a.id, dispatcher()]),
        make: () => card(a) })));
    }
    // the notices: a strip, no sound
    if (!st.strip) {
      st.strip = mk("div", "alarm-notices");
      st.strip.setAttribute("role", "status");
      st.strip.hidden = true;
      document.body.append(st.strip);
      if (window.ResizeObserver) {
        const ro = new ResizeObserver(() => { fit(); moved(); });
        for (const n of [st.strip, document.querySelector("body > header")]) if (n) ro.observe(n);
      }
    }
    const ns = st.notices;
    // windows still running whose alarm isn't on screen any more (acknowledged): a line of their own
    const held = st.held.filter((a) => !open.some((x) => x.id === a.id)).reverse();      // the newest on top
    const shownIds = new Set([...open, ...ns, ...held].map((a) => a.id));
    const ws = st.windows.filter((w) => !shownIds.has(w.alarm_id) && !ns.some((a) => windowOf(a) === w));
    st.strip.hidden = (!ns.length && !ws.length && !held.length && !st.possible.length) || open.length > 0;
    const heldRow = (a) => {
      const r = mk("div", "alarm-notice alarm-held");
      if (a.text) r.title = `“${a.text}”`;
      r.append(mk("b", "", `${a.drill ? "DRILL · " : ""}${String(a.what || "mayday").toUpperCase()}`),
        mk("span", "", ` ${a.who} on ${ch(a)} at ${hms(a.at)}`));
      const by = (a.ack_by || "").replace(/\s*<[^>]*>\s*$/, "");
      if (by) r.append(mk("span", "dim", ` · acked ${by}`));
      // its own window only (never windowOf's talkgroup match: that could be a later emergency's)
      const w = st.windows.find((x) => x.alarm_id === a.id);
      if (w) {
        const u = mk("span", "alarm-window", ` · ${untilText(w)}`);
        u.title = windowTitle(w);
        r.append(u);
      }
      r.append(mk("span", "spacer"));
      if (dispatcher()) r.append(clearButton(a, "sm"));
      return r;
    };
    const noticeRow = (a) => {
      const r = mk("div", "alarm-notice");
      r.append(mk("b", "", `${a.drill ? "DRILL · " : ""}Emergency button (not ours)`),
        mk("span", "", ` ${a.who} on ${ch(a)} at ${hms(a.at)}${a.text ? `: “${a.text}”` : ""}`));
      if (a.stuck) {                // #190: it went on flagging routine calls: said once, its later flags not alarms
        const s = mk("span", "alarm-stuck", ` · flag stuck: ${a.stuck}`);
        s.title = "The same flag on call after call of routine traffic: a radio left in emergency mode, or a talkgroup "
          + "the system holds in emergency. Its later flags are not emergencies: no new alarm, the window not renewed.";
        r.append(s);
      }
      const w = windowOf(a);
      if (w) {
        const u = mk("span", "alarm-window", ` · ${untilText(w)}`);
        u.title = windowTitle(w);
        r.append(u);
      }
      r.append(mk("span", "spacer"));
      if (dispatcher()) {
        r.append(btn("Acknowledge", "sm", (b) => ack(a, b)));
        if (a.emergency) r.append(clearButton(a, "sm"));
      }
      return r;
    };
    const windowRow = (w) => {
      const r = mk("div", "alarm-notice alarm-window-row");
      r.title = windowTitle(w);
      r.append(mk("b", "alarm-window", "Emergency window"),
        mk("span", "", ` ${ch(w)}${w.radios && w.radios.length ? ` · radio ${w.radios.join(", ")}` : ""}`
          + ` · ${untilText(w)}`), mk("span", "spacer"));
      if (dispatcher() && w.alarm_id) {
        r.append(clearButton({ id: w.alarm_id, who: (w.radios || []).length ? `radio ${w.radios.join(", ")}` : "",
          channel: w.channel, talkgroup: w.talkgroup, at: w.since, what: "emergency window" }, "sm"));
      }
      return r;
    };
    const rows = [
      ...st.possible.map((p) => ({ key: `p${p.id}`, make: () => possibleRow(p),
        sig: JSON.stringify([p, ch(p), st.playing === `p${p.id}`, dispatcher()]) })),
      ...ns.map((a) => ({ key: `n${a.id}`, make: () => noticeRow(a),
        sig: JSON.stringify([a, ch(a), (windowOf(a) || {}).until, st.busy.has(a.id), dispatcher()]) })),
      ...ws.map((w) => ({ key: `w${w.talkgroup}`, make: () => windowRow(w),
        sig: JSON.stringify([w, ch(w), st.busy.has(w.alarm_id), dispatcher()]) }))];
    if (st.noticesMore) {
      rows.push({ key: "more", sig: String(st.noticesMore), make: () => {
        const r = mk("div", "alarm-notice");
        r.append(moreButton(st.noticesMore, "sm"));
        return r;
      } });
    }
    if (held.length > 2) {                       // many waiting scroll among themselves: the count says how many
      rows.push({ key: "count", sig: String(held.length),
        make: () => mk("div", "alarm-notice alarm-held-count", `${held.length} not cleared`) });
    }
    if (held.length) rows.push({ key: "held", make: () => mk("div", "alarm-held-list") });
    sync(st.strip, rows);
    if (held.length) {
      sync(st.strip.children[rows.length - 1], held.map((a) => ({ key: `h${a.id}`, make: () => heldRow(a),
        sig: JSON.stringify([a, ch(a), (st.windows.find((w) => w.alarm_id === a.id) || {}).until, st.busy.has(a.id),
          dispatcher()]) })));
    }
    fit();
    if (before !== null && spots() !== before) hold();
    else arm();
    st.spots = spots();
    st.loaded = st.loaded || st.seen !== null;
    // cleared elsewhere while being asked about: nothing left to confirm
    if (st.asking && st.asking.listed && !st.busy.has(st.asking.id) && !onScreen(st.asking.id)) UI.dialog.close(st.asking.el);
    // the header: sound not unlocked yet (the wall board especially: nobody has touched it)
    const hdr = document.querySelector("body > header");
    if (hdr && !st.pill) {
      st.pill = btn("Tap for alarm sound", "pill warn alarm-pill", () => unlock());
      st.pill.setAttribute("data-local", "");             // the sound unlock needs no server (LiveConn keeps it on)
      st.pill.title = "Browsers play sound only after a click: this enables the emergency alarm's sound on this screen";
      const conn = hdr.querySelector("#conn");
      if (conn) conn.after(st.pill); else hdr.append(st.pill);
    }
    if (st.pill) st.pill.hidden = soundOk() || !ctx();
  }

  function update() {
    const s = typeof cad !== "undefined" && cad.state && cad.state.alarms;
    if (!s) return;
    const left = (s.more || 0) + (s.notices_more || 0);
    const sig = JSON.stringify([left, (s.open || []).map((a) => a.id), (s.notices || []).map((a) => a.id)]);
    if (!left) { st.all = null; st.asked = false; }
    else if (st.asked && st.allSig && st.allSig !== sig) { st.allSig = sig; showAll(); }   // one came or went
    st.allSig = sig;
    const listed = whole(s.open, st.all && st.all.open, s.more);
    const noted = whole(s.notices, st.all && st.all.notices, s.notices_more);
    const open = listed.filter((a) => !st.acked.has(a.id));
    st.more = Math.max(0, (s.more || 0) - (listed.length - (s.open || []).length));
    st.noticesMore = Math.max(0, (s.notices_more || 0) - (noted.length - (s.notices || []).length));
    // a new alarm while being asked: the question goes, the new one is not left under it
    if (st.asking && st.seen && open.some((a) => !st.seen.has(a.id))) UI.dialog.close(st.asking.el);
    st.open = open;
    // quiet (the hub's word: someone else's, on a service Settings > Radios > Emergencies doesn't list): no strip, no
    // toast, on any page; its row in Radio has the muted EM, and Acknowledge / All clear in its menu
    st.notices = noted.filter((a) => !st.acked.has(a.id) && !a.quiet);
    st.windows = (s.windows || []).filter((w) => !st.cleared.has(w.alarm_id) && !w.quiet);
    // (only briefly: a state from before the All clear; should the hub ever lose it, the row comes back)
    st.held = (s.held || []).filter((a) => Date.now() - (st.gone.get(a.id) || 0) > 15000);
    const now = typeof serverNow === "function" ? serverNow() : Date.now() / 1000;
    st.possible = (s.possible || []).filter((p) => !st.put.has(p.id) && p.until > now);
    clearTimeout(st.lapse);                              // (the state isn't pushed for a line's time running out)
    if (st.possible.length) st.lapse = setTimeout(update, (Math.min(...st.possible.map((p) => p.until)) - now) * 1000 + 500);
    st.known = new Map([...(s.recent || []), ...st.notices, ...st.held, ...st.open].map((a) => [a.id, a]));
    for (const a of s.recent || []) {
      if (st.seen && st.seen.has(a.id) && !st.acked.has(a.id)) {
        UI.toast(`Alarm acknowledged by ${(a.ack_by || "").replace(/\s*<[^>]*>\s*$/, "")}`, "ok",
          `${a.what} · ${a.who} on ${ch(a)} at ${hms(a.at)}`);
      }
      st.acked.add(a.id);
    }
    // new = later than any seen: "N more", or room made by an acknowledgement, lists older ones
    for (const a of st.notices) {
      if (st.seen && a.id > st.top) UI.toast(`Emergency button: ${a.who} on ${ch(a)}`, "alert", "Not ours · notice");
    }
    st.seen = new Set([...open, ...st.notices, ...(s.recent || [])].map((a) => a.id));
    st.top = Math.max(st.top, ...st.seen);
    draw();
    sound();
  }

  if (typeof cad !== "undefined" && Array.isArray(cad.hooks)) cad.hooks.push(update);

  // ---- Settings > App > Console > Alerts > Emergency alarms -------------------------------------------------------------------------

  async function mountSettings(card) {
    if (!card) return;
    let d;
    try {
      d = (await api("GET", "/api/cad/alarms")).settings;
    } catch (e) {
      card.replaceChildren(mk("p", "error", `Alarms: ${e.message}`));
      return;
    }
    // sPost (settings.js): the operator, the audit, then Settings reloads (and mounts this card again)
    const save = (key, value) => sPost("alarms", { action: "set", key, value }, "Saved: emergency alarms");
    const reset = (key) => sPost("alarms", { action: "reset", key }, "Emergency alarms: back to the default");
    const edited = (k) => (d.edited || []).includes(k);
    const head = mk("div", "card-head");
    head.append(mk("h2", "", "Emergency alarms"),
      ...(window.Help ? [Help.button("The P25 emergency button and the words below on our fire channels raise a full-screen "
        + "alarm with sound on every console and wall board until a dispatcher acknowledges it (who and when go on the "
        + "event's chronology). The button on another agency's talkgroup, by a radio not ours, is a notice. "
        + "A button with no alarm words is pushed only when it is ours: our unit; a unit or radio on an open call; "
        + "an unidentified radio on our own fireground channel, or on a shared channel an open call is using. "
        + "Aircraft, drills and maydays heard on our own channels are always pushed; a mayday on a shared channel as "
        + "set below. "
        + "\"...\" in a phrase: up to " + d.gap_words + " words in between that don't say no.")] : []),
      Object.assign(mk("span", "dim small", d.push ? "Push: alerts topic" : "No push topic"),
        { title: d.push ? "ntfy alerts topic. A button alone is pushed only when ours (the card says No push)"
        : "[alerts] ntfy_topic / status_topic" }));
    // drill
    const drill = mk("label", "check");
    const dIn = mk("input");
    dIn.type = "checkbox";
    dIn.checked = !!d.drill;
    dIn.addEventListener("change", () => save("drill", dIn.checked));
    drill.append(dIn, mk("span", "", "Drill mode"));
    const drillWhat = "Alarms say DRILL (training); pushes at normal priority";
    drill.title = drillWhat;
    if (window.Help && Help.info) drill.append(" ", Help.info(drillWhat, "Drill mode"));
    // another department's mayday on a shared channel
    const shared = mk("label", "check");
    const sIn = mk("input");
    sIn.type = "checkbox";
    sIn.checked = d.shared_mayday_ours_only !== false;
    sIn.addEventListener("change", () => save("shared_mayday_ours_only", sIn.checked));
    shared.append(sIn, mk("span", "", "Shared-channel maydays: push only ours"));
    const sharedWhat = "Pushed when our unit or a unit on our call, when the words name us, or with an open call "
      + "of ours. Off: every heard mayday. Our own channels and the screens: always all";
    shared.title = sharedWhat;
    if (window.Help && Help.info) shared.append(" ", Help.info(sharedWhat, "Shared-channel maydays"));
    // other talkgroups
    const other = mk("select", "field");
    other.setAttribute("aria-label", "Emergency button on other talkgroups");
    for (const [v, t] of [["notice", "A notice (no sound)"], ["alarm", "The full alarm"], ["off", "Nothing"]]) {
      const o = mk("option", "", t);
      o.value = v;
      other.append(o);
    }
    other.value = d.other;
    other.addEventListener("change", () => save("other", other.value));
    const oRow = mk("div", "row");
    oRow.append(Object.assign(mk("span", "", "Other agency's button:"),
      { title: "The emergency button on another agency's talkgroup, by a radio not ours. On screen only: "
        + "pushed only if it turns out ours" }), other);
    // channels
    const ch = mk("input", "field alarm-chans");
    ch.type = "text";
    ch.value = (d.channels || []).join(", ");
    ch.setAttribute("aria-label", "Fire channels");
    const chRow = mk("div", "row");
    chRow.append(Object.assign(mk("span", "", "Fire channels:"), { title: "Where the alarm words are checked" }), ch,
      btn("Save", "sm", () => save("channels", ch.value.split(",").map((x) => x.trim()).filter(Boolean))),
      ...(edited("channels") ? [btn("Default", "sm quiet", () => reset("channels"))] : []),
      mk("span", "dim small", `Default ${(d.defaults.channels || []).join(", ")}`));
    // keywords
    const kw = mk("textarea", "field alarm-kw");
    kw.rows = 10;
    kw.value = (d.keywords || []).join("\n");
    kw.setAttribute("aria-label", "Alarm words, one phrase a line");
    const kRow = mk("div", "row");
    kRow.append(btn("Save words", "sm", () => save("keywords", kw.value.split("\n").map((x) => x.trim()).filter(Boolean))),
      ...(edited("keywords") ? [btn("Default", "sm quiet", () => reset("keywords"))] : []),
      Object.assign(mk("span", "dim small", "One phrase a line"), { title: "Whole words, any case" }));
    card.replaceChildren(head, drill, shared, oRow, chRow, kw, kRow);
  }

  return { mountSettings, update, confirmClear };
})();
