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
const LIVE_PILL_MS = 1500;           // out of reach this long: the "Reconnecting…" pill (a blip shows nothing)
const LIVE_REOPEN_MS = [1000, 2000, 4000, 5000];   // a stream the browser gave up on (a 502 / 503 / 530): reopened

// The hub out of reach for a moment (#247: a deploy hands over from the old task to the new one in seconds;
// Cloudflare answers 502 / 530 meanwhile, the old task 503 + Retry-After): the page keeps what it shows, retries
// by itself, and says so in a small pill instead of an error. LiveConn.down(why) / LiveConn.up(): live.js's
// own stream and polls, and cad.js's api calls.
const LiveConn = (() => {
  let since = null, pill = null, timer = null;          // since: when it went out of reach (null: it is in reach)
  const TEXT = "Reconnecting\u2026 (update in progress)";
  function show() {
    if (since === null || Date.now() - since < LIVE_PILL_MS || typeof document === "undefined" || !document.body) return;
    if (signedOut()) {                                    // not out of reach: signed out, and session.js says so (#818)
      if (pill && pill.isConnected) pill.remove();
      return;
    }
    if (!pill) {
      pill = document.createElement("div");
      pill.className = "pill reconnect-pill";
      pill.setAttribute("role", "status");
      pill.textContent = TEXT;
    }
    if (!pill.isConnected) document.body.append(pill);
  }
  function down() {
    if (since === null) since = Date.now();
    if (!timer) timer = setInterval(show, 500);
    show();
  }
  function up() {
    since = null;
    if (timer) { clearInterval(timer); timer = null; }
    if (pill && pill.isConnected) pill.remove();
  }
  // a failure that is the hub being out of reach (not a refusal of what was asked)
  const unreachable = (status) => status === 0 || status >= 500;
  return { down, up, unreachable, shown: () => !!(pill && pill.isConnected), text: TEXT };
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
    try {
      const r = await fetch(stateUrl + (id ? `?since=${encodeURIComponent(id)}` : ""), { cache: "no-store", credentials: "same-origin" });
      if (r.ok) { polls += 1; got(await r.json(), r.headers.get("X-State-Id") || ""); }
      else if (LiveConn.unreachable(r.status)) LiveConn.down(r.status);
    } catch (err) {
      LiveConn.down(0);                                     // the network, or Cloudflare's error page (no CORS)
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
        LiveConn.down(0);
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
  return { mode: () => (poller ? "polling" : "stream"), polls: () => polls };
}
