// A tab on an old build (#1042). An open console never reloads, so after a deploy it kept running the old scripts for
// hours. The page is rendered with its build (<meta name="sizeup-build">); every state push carries the hub's. When
// they differ: the header's "New version · Reload" chip (a click reloads now), and the tab reloads itself at the first
// safe moment after a grace period. Safe is: no sound playing, streaming, held or waiting (LivePlayer.busy), no other
// media playing, no dialog or modal open, no focus in a field, no write in flight. The URL and hash come back by
// themselves, and the view, the incident and the map position are kept in the hash and localStorage.
// Loop guard: one automatic reload per build (sessionStorage), and none within MIN_GAP_MS of the last; a chip click is
// always honoured. A rolling deploy (the old task still pushing for a while) is not a new build: only a build seen
// steadily for STABLE_MS (no push of this page's own build between) counts, and never one this tab reloaded away from.
// Unsaved edits: modules register what they hold open (StaleTab.editing(name, () => bool)); open call/edit forms are
// found in the page. A write that hasn't settled in WRITE_MS no longer blocks (the chip stays clickable).
"use strict";

window.StaleTab = (() => {
  const KEY = "sizeup.stale-tab.reload";
  const num = (v, d) => (Number.isFinite(+v) && +v >= 0 && v !== undefined ? +v : d);
  const GRACE_MS = num(window.SIZEUP_STALE_GRACE_MS, 60000);   // after the chip appears
  const EVERY_MS = num(window.SIZEUP_STALE_EVERY_MS, 15000);   // how often the safe moment is looked for
  const MIN_GAP_MS = num(window.SIZEUP_STALE_GAP_MS, 120000);  // between two automatic reloads, whatever the build
  const meta = document.querySelector('meta[name="sizeup-build"]');
  const mine = meta ? (meta.content || "").trim() : "";
  const STABLE_MS = num(window.SIZEUP_STALE_STABLE_MS, 30000); // a differing build seen this long before the chip
  const LEFT_MS = num(window.SIZEUP_STALE_LEFT_MS, 3600000);   // how long a left build stays ignored
  const WRITE_MS = num(window.SIZEUP_STALE_WRITE_MS, 60000);   // a write counts as in flight at most this long
  let target = "", since = 0, timer = null, cand = "", candAt = 0;
  const flights = new Set();                                   // start times of the writes in flight
  const editors = new Map();                                   // name -> () => bool

  // writes in flight: any fetch that isn't a read, until it settles
  const realFetch = window.fetch;
  if (typeof realFetch === "function") {
    window.fetch = function (input, init) {
      const m = String((init && init.method) || (input && input.method) || "GET").toUpperCase();
      const p = realFetch.apply(this, arguments);
      if (m === "GET" || m === "HEAD") return p;
      const t = { at: Date.now() };
      flights.add(t);
      const done = () => flights.delete(t);
      p.then(done, done);
      return p;
    };
  }

  // builds this tab reloaded away from, for LEFT_MS (a deliberate rollback to one is offered again later): [{b, at}]
  const lefts = () => { const r = read(); return ((r && r.left) || []).filter((x) => x && x.b && Date.now() - x.at < LEFT_MS); };
  const left = () => lefts().map((x) => x.b);
  const read = () => { try { return JSON.parse(sessionStorage.getItem(KEY) || "null"); } catch (_) { return null; } };
  const remember = (v) => { try { sessionStorage.setItem(KEY, JSON.stringify(v)); } catch (_) { /* no guard: see allowed() */ } };
  const $ = (sel) => document.querySelector(sel);
  const chip = () => $("#new-ver");

  function typing() {
    const a = document.activeElement;
    return !!(a && a !== document.body && (/^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName) || a.isContentEditable));
  }
  function dialogOpen() {
    if (window.UI && UI.dialog && UI.dialog.isOpen()) return true;
    if (document.body.classList.contains("modal")) return true;
    return [...document.querySelectorAll('.overlay, [role="dialog"], [role="alertdialog"], dialog[open], [aria-modal="true"]')]
      .some((n) => !n.hidden && !n.closest("[hidden]") && n.getClientRects().length > 0);
  }
  function mediaPlaying() {
    return [...document.querySelectorAll("audio, video")].some((m) => !m.paused && !m.ended);
  }
  const writing = () => [...flights].some((t) => Date.now() - t.at < WRITE_MS);
  function anyEditing() {
    for (const f of editors.values()) { try { if (f()) return true; } catch (_) { /* a broken one doesn't block */ } }
    const open = ["#new-form", "#edit-form", "#close-form", "#o-form", "#upgrade-form"].some((q) => {
      const n = $(q);
      return !!(n && !n.hidden && n.getClientRects().length);
    });
    const host = [...document.querySelectorAll(".pp-formhost, #d-premise-form")].some((n) => !n.hidden && n.childElementCount > 0);
    const note = $("#note-form textarea, #note-form input[type=text]");
    return open || host || !!(note && note.value.trim());
  }
  function safe() {
    if (window.LivePlayer && LivePlayer.busy && LivePlayer.busy()) return false;
    return !(mediaPlaying() || dialogOpen() || typing() || writing() || anyEditing());
  }
  // at most one automatic reload per build, and not again at once
  function allowed(build) {
    const r = read();
    if (!r) return true;
    if (r.build === build) return false;
    return Date.now() - (r.at || 0) >= MIN_GAP_MS;
  }

  // what this tab leaves is remembered: a push from a task of that build (a rolling deploy) is not news
  function leave(extra) {
    const r = read() || {};
    remember({ ...r, ...extra, left: [...lefts().filter((x) => x.b !== mine), { b: mine, at: Date.now() }].slice(-10) });
  }
  function reload() { leave({}); location.reload(); }

  function check() {
    if (!target || Date.now() - since < GRACE_MS) return;
    if (window.LiveConn && LiveConn.lost()) return;     // no reload into a connection that is down: the page wouldn't load
    if (!allowed(target) || !safe()) return;
    leave({ build: target, at: Date.now() });         // before: a reload that fails or lands on the old build is not tried again
    location.reload();
  }

  function show(on) {
    const c = chip();
    if (!c) return;
    c.hidden = !on;
    if (on) {
      c.title = "A new version is ready. Reload now, or this tab reloads itself when nothing is playing or open. "
        + "Listen stays on; sound needs one tap again.";
    }
  }

  if ($("#new-ver")) $("#new-ver").addEventListener("click", reload);

  function seen(build) {
    build = String(build || "").trim();
    if (!mine || !build || build === mine) {            // this page's own build: whatever was building up is gone
      cand = ""; target = ""; show(false);
      if (timer) { clearInterval(timer); timer = null; }
      return;
    }
    if (left().includes(build)) return;                 // a build this tab reloaded away from: an old task still pushing
    if (build !== cand) { cand = build; candAt = Date.now(); target = ""; show(false); }
    if (Date.now() - candAt < STABLE_MS) return;        // not yet seen steadily
    if (build !== target) { target = build; since = Date.now(); }
    show(true);
    if (!timer) timer = setInterval(check, EVERY_MS);
  }

  function editing(name, fn) { editors.set(name, fn); }   // (what a module holds open)

  return { seen, safe, check, editing, get writes() { return flights.size; }, get mine() { return mine; } };
})();
