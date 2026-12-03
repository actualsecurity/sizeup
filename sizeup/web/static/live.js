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
const LIVE_STALL_MS = 5000;          // the server pushes every second: this long without one = stalled
const LIVE_PILL_MS = (typeof window !== "undefined" && window.SIZEUP_CONN_SHOW_MS) || 5000;   // out of reach this long: the banner (a blip shows nothing)
const LIVE_HINT_MS = (typeof window !== "undefined" && window.SIZEUP_CONN_HINT_MS) || 60000;  // and this long: "Check your internet connection" + Retry now
const LIVE_REOPEN_MS = [1000, 2000, 4000, 5000];   // a stream the browser gave up on (a 502 / 503 / 530): reopened

// The hub out of reach (#247: a deploy hands over from the old task to the new one in seconds; Cloudflare answers
// 502 / 530 meanwhile, the old task 503 + {updating}; or the network / a Cloudflare incident): the page keeps what it
// shows and retries by itself. A blip (< LIVE_PILL_MS) shows nothing. Longer: a calm one-line banner (no grey-out),
// the live lists tinted, the buttons that send something disabled ("Waiting for connection"); typed text is never
// touched and nothing is sent again by itself. After LIVE_HINT_MS: "Check your internet connection" + "Retry now".
// LiveConn.down(status, updating) / LiveConn.up(): live.js's own stream and polls, and cad.js's api calls.
const LiveConn = (() => {
  const UPDATING = "sizeup is updating — back in a few seconds";
  const GATED = 'form button:not([type=button]):not([type=reset]), button[type=submit], input[type=submit], [data-needs-server]';
  const WAIT = "Waiting for connection";
  let since = null, lastOk = null, bar = null, timer = null, kind = "lost", detail = "", shownAt = null, mo = null;
  const retries = new Set();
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
  function gate(on) {                                     // the buttons that send something: off while out of reach
    if (typeof document === "undefined") return;
    for (const b of document.querySelectorAll(on ? GATED : "[data-conn-off]")) {
      if (on) {
        if (b.disabled || b.closest(".conn-banner")) continue;
        b.dataset.connOff = "1";
        b.dataset.connTitle = b.getAttribute("title") || "";
        b.disabled = true;
        b.title = WAIT;
      } else {
        b.disabled = false;
        if (b.dataset.connTitle) b.title = b.dataset.connTitle; else b.removeAttribute("title");
        delete b.dataset.connOff;
        delete b.dataset.connTitle;
      }
    }
  }
  function fill() {
    const msg = bar.querySelector(".conn-msg"), hint = bar.querySelector(".conn-hint"), btn = bar.querySelector(".conn-retry");
    const long = Date.now() - since >= LIVE_HINT_MS;
    bar.dataset.kind = kind;
    msg.textContent = kind === "updating" ? UPDATING
      : "Connection lost — " + (lastOk ? `showing info from ${clock(lastOk)}. ` : "") + "Reconnecting…";
    hint.hidden = btn.hidden = !(long && kind === "lost");
    bar.title = `${kind === "updating" ? "Hub updating" : "Hub unreachable"}${detail ? ` (${detail})` : ""} since `
      + `${clock(since)}. Retrying every ${LIVE_POLL_MS / 1000} s.`;
  }
  function show() {
    if (since === null || Date.now() - since < LIVE_PILL_MS || typeof document === "undefined" || !document.body) return;
    if (signedOut()) {                                    // not out of reach: signed out, and session.js says so (#818)
      hide();
      return;
    }
    if (!bar) {
      bar = mk("div", "conn-banner");
      bar.setAttribute("role", "status");
      bar.append(mk("span", "conn-msg"), mk("span", "conn-hint", "Check your internet connection"), mk("button", "conn-retry", "Retry now"));
      bar.querySelector("button").type = "button";
      bar.querySelector("button").addEventListener("click", retry);
    }
    if (!bar.isConnected) document.body.append(bar);
    if (shownAt === null) {
      shownAt = Date.now();
      document.documentElement.classList.add("conn-lost");
      gate(true);
      if (typeof MutationObserver !== "undefined" && !mo) {
        mo = new MutationObserver(() => gate(true));
        mo.observe(document.body, { childList: true, subtree: true });
      }
    }
    fill();
  }
  function hide() {
    if (bar && bar.isConnected) bar.remove();
    if (mo) { mo.disconnect(); mo = null; }
    if (shownAt !== null && typeof document !== "undefined") {
      document.documentElement.classList.remove("conn-lost");
      gate(false);
    }
    const was = shownAt !== null;
    shownAt = null;
    return was;
  }
  // status: what the hub (or Cloudflare) answered, 0 for none; updating: it said so itself (503 {updating}).
  // down() with nothing leaves what is known as it is (a stream that dropped says no more than that).
  function down(status, updating) {
    if (status !== undefined) { kind = updating ? "updating" : "lost"; detail = status ? String(status) : "no answer"; }
    if (since === null) since = Date.now();
    if (!timer) timer = setInterval(show, 500);
    show();
  }
  function up() {
    lastOk = Date.now();
    since = null;
    kind = "lost";
    if (timer) { clearInterval(timer); timer = null; }
    if (hide() && typeof window !== "undefined") {
      if (window.UI && UI.toast) UI.toast("Reconnected", "ok", "", 2000);
      if (window.dispatchEvent) window.dispatchEvent(new Event("sizeup:reconnected"));
    }
  }
  function retry() { for (const f of [...retries]) { try { f(); } catch (e) { /* one failing doesn't stop the others */ } } }
  function onRetry(f) { retries.add(f); return () => retries.delete(f); }
  // a failure that is the hub being out of reach (not a refusal of what was asked)
  const unreachable = (status) => status === 0 || status >= 500;
  // What an answer means: "updating" (the hub's own 503 {updating}), "lost" (not reached: no answer, a Cloudflare
  // page, any other 5xx), or "" (the hub answered).
  const classify = (status, data) => (status === 503 && data && data.updating ? "updating" : unreachable(status) ? "lost" : "");
  return { down, up, unreachable, classify, retry, onRetry, lost: () => since !== null,
           shown: () => !!(bar && bar.isConnected), text: UPDATING };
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

function liveState(streamUrl, stateUrl, onState) {
  let lastAt = 0, poller = null, errors = 0, polls = 0, state = null, id = "", es = null, reopens = 0, reopenTimer = null;
  let held = false;                                         // signed out: the stream closed until signed in (#818)
  const got = (msg, newId) => {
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
    try {
      const r = await fetch(stateUrl + (id ? `?since=${encodeURIComponent(id)}` : ""), { cache: "no-store", credentials: "same-origin" });
      if (r.ok) { polls += 1; got(await r.json(), r.headers.get("X-State-Id") || ""); }
      else if (LiveConn.unreachable(r.status)) {
        let data = null;
        try { data = await r.json(); } catch (e) { /* not ours: an error page */ }
        LiveConn.down(r.status, LiveConn.classify(r.status, data) === "updating");
      }
    } catch (err) {
      LiveConn.down(0, false);                                     // the network, or Cloudflare's error page (no CORS)
      console.warn("state poll:", err);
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
  setInterval(() => { if (Date.now() - lastAt > LIVE_STALL_MS) startPolling(); }, 1000);
  // "Retry now": ask again at once, and open the stream again if it was waiting to
  LiveConn.onRetry(() => {
    if (held) return;
    poll();
    if (reopenTimer) { clearTimeout(reopenTimer); open(); }
  });
  return { mode: () => (poller ? "polling" : "stream"), polls: () => polls };
}
