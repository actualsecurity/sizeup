// Live state for a page: the server-sent event stream when it works, polling when it doesn't.
// Some networks cut or hold event streams: an ECC workstation behind browser isolation (2026-10-07)
// sat on "connecting…" with empty lists while the hub saw each /api/cad/stream cancelled after a
// few seconds. So the page paints from a plain GET first, then follows the stream; if the stream
// errors or goes quiet it polls the same state every POLL_MS until the stream delivers again.
//
// Only what changed (#137): the server sends the whole state once, then each push only the sections
// (top-level keys) that changed, {"_delta": 1, ...those, "_gone": [keys]?}; idle, that is the clock alone.
// They are merged here, so onState always gets the whole state (a new object; a section that didn't
// change is the same object as before). Each push has an id: the stream's SSE id (EventSource sends it
// back when it reconnects, so a reconnect costs only what changed meanwhile) and X-State-Id on a GET,
// which the next poll, and the stream when it opens, send as ?since=.
"use strict";

const LIVE_POLL_MS = 2000;
const LIVE_POLL_CUT_MS = 5000;       // a poll with no answer by now is given up
const LIVE_ASLEEP_MS = 3000;         // two 1 s checks this far apart: the page slept
const LIVE_STALL_MS = 5000;          // the server pushes every second: this long without one = stalled
const LIVE_PILL_MS = (typeof window !== "undefined" && window.SIZEUP_CONN_SHOW_MS) || 5000;   // out of reach this long: the banner (a blip shows nothing)
const LIVE_HINT_MS = (typeof window !== "undefined" && window.SIZEUP_CONN_HINT_MS) || 60000;  // and this long: "Check your internet connection" + Retry now
const LIVE_REOPEN_MS = [1000, 2000, 4000, 5000];   // a stream the browser gave up on (a 502 / 503 / 530): reopened

// The hub out of reach (#247: a deploy hands over from the old task to the new one in seconds; Cloudflare answers
// 502 / 530 meanwhile, the old task 503 + {updating}; or the network / a Cloudflare incident): the page keeps what it
// shows and retries by itself. A blip (< LIVE_PILL_MS) shows nothing. Longer: a calm one-line banner (no grey-out),
// the live lists tinted, the buttons that ask the server for something held ("Waiting for connection"); typed text is
// never touched and nothing is sent again by itself. After LIVE_HINT_MS: "Check your internet connection" + "Retry now".
// The banner stays until news has kept arriving for BACK_MS (a flapping link is one outage, not a toast each time).
// LiveConn.down(status, updating, at) / LiveConn.up(): live.js's own stream and polls, and cad.js's api calls;
// LiveConn.clear(): signed out (nothing to say); LiveConn.updating(on): a notice that a deploy is under way.
const LiveConn = (() => {
  const UPDATING = "sizeup is updating — back in a few seconds";
  const WAIT = "Waiting for connection";
  const BACK_MS = (typeof window !== "undefined" && window.SIZEUP_CONN_BACK_MS) || 3000;   // back this long: the banner goes
  const TOAST_MIN_MS = 5000;                              // "Reconnected" only after an outage at least this long
  // Held while out of reach: every button / submit, but what is local to the page (tabs, toggles, filters, folds, the
  // map, the live player, Cancel / Back / Close). [data-local] and [data-needs-server] settle a case either way.
  const BTN = "button, input[type=submit], input[type=button]";
  const LOCAL = "[data-local], [aria-pressed], [aria-expanded], [aria-haspopup], [role=tab], [role=switch], [role=menuitem], .tab, .help, "
    + ".sec-toggle, .nav, [data-tab], [data-layout], [data-range], [data-help], [id^=lp-], [id$=-cancel], [id$=-back], [id$=-close-x], "
    + "#peek-close, #db-close, #new-incident, #d-edit, #o-open, #u-open, #f-caddr-same, #r-tickall, #r-joint, #r-add-btn, #rc-new, "
    + "#rc-add-kind, #rc-add-unit, #rc-add-all, #peek-open, #d-cmts-new, #sv-clear, #il-clear, #rv-clear, #sv-prev, #sv-next, #il-prev, #il-next, [id^=rn-], .maplibregl-ctrl button, "
    + ".conn-banner button, .toast button, .live-player button";
  // Cancel / ✕ / × (and a dialog's Close) only close something on this page
  const localLabel = (b) => {
    const t = ((b.getAttribute("aria-label") || b.textContent || "").trim()).toLowerCase();
    if (t === "cancel" || t === "\u2715" || t === "\u00d7" || t === "\u2716") return true;
    return t === "close" && b.getAttribute("type") !== "submit" && !!b.closest(".dialog, [role=dialog], [role=alertdialog], .overlay, .sheet");
  };
  const isGated = (b) => b.matches("[data-needs-server]") || !(b.matches(LOCAL) || localLabel(b));
  let since = null, lastOk = null, backSince = null, bar = null, timer = null, kind = "lost", detail = "", shownAt = null;
  let mo = null, told = false, moTimer = null, lastToast = 0;
  const retries = new Set();
  const held = new Set();                                 // every button held now (one removed meanwhile is still lifted)
  const clock = (ms) => {
    if (typeof fmtTime === "function") { try { return fmtTime(ms / 1000); } catch (e) { /* the formatter isn't ready */ } }
    return new Date(ms).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  };
  const mk = (tag, cls, text) => {
    const n = document.createElement(tag);
    n.className = cls;
    if (text) n.textContent = text;
    return n;
  };
  const setText = (n, t) => { if (n.textContent !== t) n.textContent = t; };   // (a status region: only when it changes)
  // The hold is its own mark (data-conn-off + aria-disabled), never the button's own `disabled`: what the page sets
  // meanwhile (busy, a render) is kept, and what it wanted off stays off when this lifts.
  function gate(on) {
    if (typeof document === "undefined") return;
    if (!on) {
      for (const b of new Set([...held, ...document.querySelectorAll("[data-conn-off]")])) {
        b.removeAttribute("aria-disabled");
        b.removeAttribute("data-conn-off");
        if (b.dataset.connTitle !== undefined) { if (b.dataset.connTitle) b.title = b.dataset.connTitle; else b.removeAttribute("title"); }
        delete b.dataset.connTitle;
      }
      held.clear();
      return;
    }
    for (const b of document.querySelectorAll(BTN)) {
      if (b.hasAttribute("data-conn-off") || b.closest(".conn-banner") || !isGated(b)) continue;
      held.add(b);
      b.setAttribute("data-conn-off", "");
      b.setAttribute("aria-disabled", "true");
      b.dataset.connTitle = b.getAttribute("title") || "";
      b.title = WAIT;
    }
  }
  // a click on a held button does nothing (and says why, for a finger: no hover)
  function block(e) {
    let t = e.target && e.target.closest ? e.target.closest("[data-conn-off]") : null;
    if (!t && e.type === "submit" && e.target && e.target.querySelectorAll) {   // a form sent by Enter / requestSubmit()
      t = e.submitter && e.submitter.hasAttribute("data-conn-off") ? e.submitter
        : [...e.target.querySelectorAll("button, input[type=submit]")].find((b) => b.hasAttribute("data-conn-off") && (b.type === "submit" || !b.hasAttribute("type"))) || null;
    }
    if (!t) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    if (e.type === "click" && Date.now() - lastToast > 2500 && window.UI && UI.toast) { lastToast = Date.now(); UI.toast(WAIT, "info", "", 1800); }
  }
  if (typeof document !== "undefined" && document.addEventListener) {
    for (const t of ["click", "submit", "keydown", "keyup", "pointerdown"]) {
      document.addEventListener(t, (e) => {
        if (t === "keydown" || t === "keyup") { if (e.key !== "Enter" && e.key !== " ") return; }
        block(e);
      }, true);
    }
  }
  function fill() {
    const msg = bar.querySelector(".conn-msg"), hint = bar.querySelector(".conn-hint"), btn = bar.querySelector(".conn-retry");
    const k = told || kind === "updating" ? "updating" : "lost";
    const long = Date.now() - since >= LIVE_HINT_MS;
    if (bar.dataset.kind !== k) bar.dataset.kind = k;
    setText(msg, k === "updating" ? UPDATING
      : "Connection lost — " + (lastOk ? `showing info from ${clock(lastOk)}. ` : "") + "Reconnecting…");
    const showHint = long && k === "lost";
    if (hint.hidden === showHint) hint.hidden = btn.hidden = !showHint;
    const title = `${k === "updating" ? "Hub updating" : "Hub unreachable"}${detail ? ` (${detail})` : ""} since `
      + `${clock(since)}. Retrying every ${LIVE_POLL_MS / 1000} s.`;
    if (bar.title !== title) bar.title = title;
  }
  function watch() {                                      // buttons the page makes while it is held
    if (typeof MutationObserver === "undefined" || mo) return;
    mo = new MutationObserver(() => {
      if (moTimer) return;
      moTimer = setTimeout(() => { moTimer = null; if (shownAt !== null) gate(true); }, 150);
    });
    mo.observe(document.body, { childList: true, subtree: true });
  }
  function show() {
    if (since === null || typeof document === "undefined" || !document.body) return;
    if (backSince !== null && lastOk - backSince >= BACK_MS) { finish(); return; }   // news kept arriving for BACK_MS
    if (Date.now() - since < LIVE_PILL_MS) return;
    if (signedOut()) {                                    // not out of reach: signed out, and session.js says so (#818)
      clear();
      return;
    }
    if (!bar) {
      bar = mk("div", "conn-banner");
      bar.setAttribute("role", "status");
      bar.append(mk("span", "conn-msg"), mk("span", "conn-hint", "Check your internet connection"), mk("button", "conn-retry", "Retry now"));
      bar.querySelector("button").type = "button";
      bar.querySelector("button").addEventListener("click", retry);
      bar.querySelector(".conn-hint").hidden = bar.querySelector(".conn-retry").hidden = true;
    }
    if (!bar.isConnected) document.body.append(bar);
    if (shownAt === null) {
      shownAt = Date.now();
      document.documentElement.classList.add("conn-lost");
      watch();
    }
    gate(true);
    fill();
  }
  function hide() {                                       // the banner, the tint and the hold off; whether it was shown
    if (bar && bar.isConnected) bar.remove();
    if (mo) { mo.disconnect(); mo = null; }
    if (moTimer) { clearTimeout(moTimer); moTimer = null; }
    const was = shownAt !== null;
    if (was && typeof document !== "undefined") {
      document.documentElement.classList.remove("conn-lost");
      gate(false);
    }
    shownAt = null;
    return was;
  }
  function stop() {
    since = null;
    backSince = null;
    kind = "lost";
    told = false;
    if (timer) { clearInterval(timer); timer = null; }
  }
  function finish() {                                     // back for long enough
    const long = since !== null && backSince !== null && backSince - since >= TOAST_MIN_MS;
    stop();
    if (hide() && long && typeof window !== "undefined") {
      if (window.UI && UI.toast) UI.toast("Reconnected", "ok", "", 2000);
      if (window.dispatchEvent) window.dispatchEvent(new Event("sizeup:reconnected"));
    }
  }
  // status: what the hub (or Cloudflare) answered, 0 for none; updating: it said so itself (503 {updating});
  // at: when the trouble began, if earlier than now (a stall noticed late). down() with nothing leaves what is known.
  function down(status, updating, at) {
    if (status !== undefined) { kind = updating ? "updating" : "lost"; detail = status ? String(status) : "no answer"; }
    if (since === null) since = at || Date.now(); else if (at && at < since) since = at;
    backSince = null;                                     // still the same outage: the clock to clear starts over
    if (!timer) timer = setInterval(show, 500);
    show();
  }
  function up() {
    lastOk = Date.now();
    if (since === null) return;
    if (shownAt === null) { stop(); return; }             // a blip: nothing was shown, nothing to undo
    if (backSince === null) backSince = Date.now();       // shown: gone only after BACK_MS of being back
  }
  function clear() { stop(); hide(); }                    // signed out: no "Reconnected", the time of the last news stays
  function updating(on) { told = !!on; if (bar && bar.isConnected) fill(); }
  function retry() { for (const f of [...retries]) { try { f(); } catch (e) { /* one failing doesn't stop the others */ } } }
  function onRetry(f) { retries.add(f); return () => retries.delete(f); }
  // a failure that is the hub being out of reach (not a refusal of what was asked)
  const unreachable = (status) => status === 0 || status >= 500;
  // What an answer means: "updating" (the hub's own 503 {updating}), "lost" (not reached: no answer, or a 5xx that
  // is not the hub's own JSON: a Cloudflare page, a plain 502 / 503 / 504 / 530), or "" (the hub answered, 5xx with
  // its {error} included: that message is shown as it is).
  const classify = (status, data) => (status === 503 && data && data.updating ? "updating"
    : !unreachable(status) ? "" : status > 0 && data && typeof data === "object" && !Array.isArray(data) ? "" : "lost");
  return { down, up, clear, updating, unreachable, classify, retry, onRetry, lost: () => since !== null, lastOk: () => lastOk,
           shown: () => !!(bar && bar.isConnected), text: UPDATING, lostText: "Connection lost. Try again when it is back.", isGated };
})();
if (typeof window !== "undefined") window.LiveConn = LiveConn;

// The console's sign-in ended (session.js, #818): nothing is asked of the hub until it is signed in again (every
// request would only be redirected to the Access login).
function signedOut() {
  return typeof window !== "undefined" && !!window.SessionWatch && window.SessionWatch.out;
}

// liveMerge(have, msg): the whole state after msg (a whole state, or a delta onto have); null when
// msg is a delta and there is nothing to put it on (ask for the whole state again).
function liveMerge(have, msg) {
  if (!msg || !msg._delta) return msg;
  if (!have) return null;
  const out = Object.assign({}, have, msg);
  delete out._delta;
  delete out._gone;
  for (const k of msg._gone || []) delete out[k];
  return out;
}

// liveBehind(have, got, delta): an answer that would take the page back (#1096): a push older than the one it has (a
// poll answered after the stream moved on, or the first GET after the stream's first push), or a delta onto another
// boot's state. Its sections would overwrite newer ones that no later delta carries again. Ids: "<boot>.<seq>".
function liveBehind(have, got, delta) {
  const a = /^(.+)\.(\d+)$/.exec(have || ""), b = /^(.+)\.(\d+)$/.exec(got || "");
  if (!a || !b) return false;
  return a[1] === b[1] ? Number(b[2]) < Number(a[2]) : !!delta;
}

function liveState(streamUrl, stateUrl, onState) {
  let lastAt = 0, poller = null, errors = 0, polls = 0, state = null, id = "", es = null, reopens = 0, reopenTimer = null;
  const t0 = Date.now();
  let held = false;                                         // signed out: the stream closed until signed in (#818)
  const got = (msg, newId) => {
    if (liveBehind(id, newId, msg && msg._delta)) return;  // older than what is on screen: dropped
    const next = liveMerge(state, msg);
    if (next === null) { id = ""; return; }                // a delta with nothing under it: ask for the whole state
    state = next;
    if (newId) id = newId;
    lastAt = Date.now();
    LiveConn.up();
    onState(state);
  };
  const poll = async () => {
    if (signedOut()) return;
    const ac = typeof AbortController !== "undefined" ? new AbortController() : null;
    const cut = ac ? setTimeout(() => ac.abort(), LIVE_POLL_CUT_MS) : null;   // a request that hangs is a failure, not a wait
    try {
      const r = await fetch(stateUrl + (id ? `?since=${encodeURIComponent(id)}` : ""), { cache: "no-store", credentials: "same-origin", signal: ac ? ac.signal : undefined });
      if (r.ok) { polls += 1; got(await r.json(), r.headers.get("X-State-Id") || ""); }
      else if (LiveConn.unreachable(r.status)) {
        let data = null;
        try { data = await r.json(); } catch (e) { /* not ours: an error page */ }
        const why = LiveConn.classify(r.status, data);
        if (why) LiveConn.down(r.status, why === "updating");
      }
    } catch (err) {
      LiveConn.down(0, false);                                     // the network, or Cloudflare's error page (no CORS)
      console.warn("state poll:", err);
    } finally {
      if (cut) clearTimeout(cut);
    }
  };
  const startPolling = () => { if (!poller) poller = setInterval(poll, LIVE_POLL_MS); };
  const stopPolling = () => { if (poller) { clearInterval(poller); poller = null; } };
  const open = () => {
    if (held) return;                                       // hold() opens it once signed in again
    reopenTimer = null;
    if (signedOut()) return hold();
    const src = new EventSource(streamUrl + (id ? `?since=${encodeURIComponent(id)}` : ""));
    es = src;
    src.onmessage = (ev) => {
      let data;
      try { data = JSON.parse(ev.data); } catch (err) { console.warn("bad state push:", err); return; }
      errors = 0;
      reopens = 0;
      stopPolling();
      got(data, ev.lastEventId || "");
    };
    src.onerror = () => {
      if (es !== src) return;                               // closed by hold()
      errors += 1;
      if (window.SessionWatch) window.SessionWatch.suspect();     // a stream dropped: the sign-in may have ended
      if (errors >= 2) startPolling();
      // EventSource retries a dropped stream by itself, but gives up for good on an answer that isn't the stream
      // (a 502 / 503 / 530 while a deploy hands over): open it again, soon.
      if (src.readyState === 2 && !reopenTimer) {
        startPolling();
        LiveConn.down();
        reopenTimer = setTimeout(open, LIVE_REOPEN_MS[Math.min(reopens++, LIVE_REOPEN_MS.length - 1)]);
      }
    };
  };

  // Signed out (#818): the stream closed (the browser would reopen it into the Access login again and again) and
  // opened again, after a poll, once signed in.
  const hold = () => {
    if (held) return;
    held = true;
    if (es) { const old = es; es = null; old.close(); }
    if (reopenTimer) { clearTimeout(reopenTimer); reopenTimer = null; }
    window.SessionWatch.whenIn().then(() => { held = false; poll(); open(); });
  };
  if (typeof window !== "undefined" && window.addEventListener) window.addEventListener("sizeup:signed-out", hold);

  // First paint from a GET without waiting for the stream; the stream then starts from what that had
  // (?since=: not the whole state a second time), or after 3 s whatever the GET is doing.
  Promise.race([poll(), new Promise((ok) => setTimeout(ok, 3000))]).then(open);
  let tick = Date.now(), floor = 0;
  setInterval(() => {
    const now = Date.now();
    if (now - tick > LIVE_ASLEEP_MS) {                    // the page was frozen / asleep: its news is old for that reason
      floor = now;                                        // not news lost: one fresh ask, and no dating the trouble across the sleep
      if (!held && !signedOut()) poll();
    }
    tick = now;
    const at = Math.max(lastAt, t0, floor);
    if (Date.now() - at <= LIVE_STALL_MS) return;
    if (!poller) { startPolling(); poll(); return; }              // first ask now (a quiet push stream is not a lost link)
    if (!held && !signedOut()) LiveConn.down(undefined, undefined, at);   // still no news: say so, from when it began
  }, 1000);
  // "Retry now": ask again at once, and open the stream again if it was waiting to
  LiveConn.onRetry(() => {
    if (held) return;
    poll();
    if (reopenTimer) { clearTimeout(reopenTimer); open(); }
  });
  // boot: the server process the state on screen came from (its push ids are "<boot>.<seq>"; update-notice.js)
  // refresh: ask for the state now (a write that partly landed, #1100)
  return { mode: () => (poller ? "polling" : "stream"), polls: () => polls, boot: () => id.split(".")[0],
           refresh: () => { if (!held && !signedOut()) poll(); } };
}
