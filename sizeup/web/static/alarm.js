// The emergency alarm (GitHub #128, sizeup/cad/alarms.py): the P25 emergency button, or a mayday / "emergency
// traffic" / "firefighter down" heard on our fire channels. The CAD state carries "alarms": {open, notices,
// recent, drill}; nothing here decides what is an emergency, it only shows what the server raised.
//
//   On /cad and /monitor: a full-screen red overlay over everything, large type, one card per open alarm
//   (further alarms stack): what (the button, the words), who (talker alias, rig, radio ID), the channel, the
//   time, the transcript with the words marked, the units it names, the event it is on, Replay (the clip), and
//   Acknowledge (dispatchers and admins: who and when go on record and into the event's chronology; a viewer
//   sees it and can't). It stays until acknowledged. A drill (Settings > System > Alarms) says DRILL, in amber.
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
//   Alarm.mountSettings(card)   Settings > System: the keywords, the fire channels, other talkgroups, drill
"use strict";

window.Alarm = (() => {
  const st = { ctx: null, timer: null, open: [], notices: [], windows: [], held: [], gone: new Map(), acked: new Set(), cleared: new Set(), seen: null,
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
  // resolved by All clear: the button, or a mayday heard at the full alarm level (alarms.heard_alarm)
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
  // never a second tap onto another alarm: when rows or cards move, every All clear waits SETTLE_MS
  const SETTLE_MS = 900;
  function settle(layout) {
    if (st.layout !== undefined && st.layout !== layout) {
      st.settleAt = Date.now() + SETTLE_MS;
      clearTimeout(st.settleT);
      st.settleT = setTimeout(arm, SETTLE_MS + 20);
    }
    st.layout = layout;
    arm();
  }
  function arm() {
    const wait = Date.now() < (st.settleAt || 0);
    for (const b of (document.querySelectorAll ? document.querySelectorAll(".alarm-allclear") : [])) {
      if (wait) b.setAttribute("aria-disabled", "true");
      else b.removeAttribute("aria-disabled");
    }
  }
  function clearButton(a, cls) {
    const b = btn("All clear", `${cls} alarm-allclear`, (x) => {
      if (x.getAttribute("aria-disabled") !== "true") allClear(a, x);
    });
    b.title = (a.emergency === false ? "Resolved (recorded and pushed). " : "Resolved: ends the emergency window now "
      + "(its talkgroup and radio are no longer kept with Record off). ") + "Acknowledge only says it was seen.";
    b.disabled = st.busy.has(a.id);
    return b;
  }

  function replay(a, b) {
    if (st.playing === a.id && st.audio) {
      st.audio.pause();
      st.playing = null;
      b.textContent = "Replay";
      return;
    }
    if (st.audio) st.audio.pause();
    st.audio = new Audio(`/api/audio/${encodeURIComponent(a.traffic_id)}.wav`);
    st.playing = a.id;
    b.textContent = "Stop";
    st.audio.addEventListener("ended", () => { st.playing = null; b.textContent = "Replay"; });
    st.audio.play().catch((e) => { st.playing = null; b.textContent = "Replay"; UI.toast(`Can't play: ${e.message}`, "alert"); });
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

  // a held mayday's row can stay for hours: the page moves down by the strip's height while one is there, so it covers
  // nothing (the New call button is right under the header)
  function fit() {
    if (!document.documentElement) return;                      // (a test's stand-in document)
    const hdr = document.querySelector("body > header");         // under the header as tall as it is (a phone's wraps)
    if (hdr) document.documentElement.style.setProperty("--alarm-top", `${hdr.offsetHeight}px`);
    const h = st.strip && !st.strip.hidden && st.strip.querySelector(".alarm-held") ? st.strip.offsetHeight : 0;
    document.documentElement.style.setProperty("--alarm-held-h", `${h}px`);
  }

  function draw() {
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
      const sig = JSON.stringify([open.map((a) => [a.id, a.text, a.incident_id, a.has_clip, a.what, a.named, st.busy.has(a.id),
        (windowOf(a) || {}).until]), soundOk(), dispatcher(), st.playing]);
      if (st.overlay._sig !== sig) {
        st.overlay._sig = sig;
        const top = mk("div", "alarm-head");
        const allDrill = open.every((a) => a.drill);
        top.append(mk("h1", "alarm-title", allDrill ? "DRILL — EMERGENCY" : "EMERGENCY"));
        if (open.length > 1) top.append(mk("span", "alarm-count", `${open.length} open`));
        if (allDrill) top.append(mk("span", "alarm-meta", "Training: not a real emergency"));
        if (!soundOk()) top.append(soundButton());
        const list = mk("div", "alarm-list");
        list.append(...open.slice().reverse().map(card));        // the newest on top
        st.overlay.replaceChildren(top, list);
      }
    }
    // the notices: a strip, no sound
    if (!st.strip) {
      st.strip = mk("div", "alarm-notices");
      st.strip.setAttribute("role", "status");
      st.strip.hidden = true;
      document.body.append(st.strip);
      if (window.ResizeObserver) {
        const ro = new ResizeObserver(fit);
        for (const n of [st.strip, document.querySelector("body > header")]) if (n) ro.observe(n);
      }
    }
    const ns = st.notices;
    // windows still running whose alarm isn't on screen any more (acknowledged): a line of their own
    const held = st.held.filter((a) => !open.some((x) => x.id === a.id)).reverse();      // the newest on top
    const shownIds = new Set([...open, ...ns, ...held].map((a) => a.id));
    const ws = st.windows.filter((w) => !shownIds.has(w.alarm_id) && !ns.some((a) => windowOf(a) === w));
    st.strip.hidden = (!ns.length && !ws.length && !held.length) || open.length > 0;
    const nsig = JSON.stringify([ns.map((a) => [a.id, a.text, a.stuck, st.busy.has(a.id), (windowOf(a) || {}).until]),
      ws.map((w) => [w.talkgroup, w.until, w.alarm_id, st.busy.has(w.alarm_id)]), dispatcher(),
      held.map((a) => [a.id, a.what, a.who, ch(a), a.text, a.ack_by, st.busy.has(a.id),
        (st.windows.find((w) => w.alarm_id === a.id) || {}).until])]);
    if (st.strip._sig !== nsig) {
      st.strip._sig = nsig;
      const heldRows = held.map((a) => {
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
      });
      const rows = [...ns.map((a) => {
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
      }), ...ws.map((w) => {
        const r = mk("div", "alarm-notice alarm-window-row");
        r.title = windowTitle(w);
        r.append(mk("b", "alarm-window", "Emergency window"),
          mk("span", "", ` ${ch(w)}${w.radios && w.radios.length ? ` · radio ${w.radios.join(", ")}` : ""}`
            + ` · ${untilText(w)}`), mk("span", "spacer"));
        if (dispatcher() && w.alarm_id) r.append(clearButton({ id: w.alarm_id }, "sm"));
        return r;
      })];
      if (heldRows.length) {                       // many waiting scroll among themselves: the count says how many
        if (heldRows.length > 2) rows.push(mk("div", "alarm-notice alarm-held-count", `${heldRows.length} not cleared`));
        const list = mk("div", "alarm-held-list");
        list.append(...heldRows);
        rows.push(list);
      }
      st.strip.replaceChildren(...rows);
    }
    settle(JSON.stringify([open.map((a) => a.id), st.strip.hidden, ns.map((a) => a.id), ws.map((w) => w.talkgroup),
      held.map((a) => a.id)]));
    fit();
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
    const open = (s.open || []).filter((a) => !st.acked.has(a.id));
    const fresh = st.seen ? open.filter((a) => !st.seen.has(a.id)) : [];
    st.open = open;
    // quiet (the hub's word: someone else's, on a service Settings > Radios > Emergencies doesn't list): no strip, no
    // toast, on any page; its row in Radio has the muted EM, and Acknowledge / All clear in its menu
    st.notices = (s.notices || []).filter((a) => !st.acked.has(a.id) && !a.quiet);
    st.windows = (s.windows || []).filter((w) => !st.cleared.has(w.alarm_id) && !w.quiet);
    // (only briefly: a state from before the All clear; should the hub ever lose it, the row comes back)
    st.held = (s.held || []).filter((a) => Date.now() - (st.gone.get(a.id) || 0) > 15000);
    for (const a of s.recent || []) {
      if (st.seen && st.seen.has(a.id) && !st.acked.has(a.id)) {
        UI.toast(`Alarm acknowledged by ${(a.ack_by || "").replace(/\s*<[^>]*>\s*$/, "")}`, "ok",
          `${a.what} · ${a.who} on ${ch(a)} at ${hms(a.at)}`);
      }
      st.acked.add(a.id);
    }
    for (const a of st.notices) {
      if (st.seen && !st.seen.has(a.id)) UI.toast(`Emergency button: ${a.who} on ${ch(a)}`, "alert", "Not ours · notice");
    }
    st.seen = new Set([...open, ...st.notices, ...(s.recent || [])].map((a) => a.id));
    if (fresh.length && st.overlay) st.overlay._sig = "";
    draw();
    sound();
  }

  if (typeof cad !== "undefined" && Array.isArray(cad.hooks)) cad.hooks.push(update);

  // ---- Settings > System > Alarms -------------------------------------------------------------------------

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
        + "\"...\" in a phrase: up to " + d.gap_words + " words in between that don't say no.")] : []),
      Object.assign(mk("span", "dim small", d.push ? "Push: alerts topic" : "No push topic"),
        { title: d.push ? "ntfy alerts topic" : "[alerts] ntfy_topic / status_topic" }));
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
      { title: "The emergency button on another agency's talkgroup, by a radio not ours" }), other);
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
    card.replaceChildren(head, drill, oRow, chRow, kw, kRow);
  }

  return { mountSettings, update };
})();
