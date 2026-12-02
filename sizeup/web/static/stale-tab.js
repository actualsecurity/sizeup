// A tab on an old build (#1042). An open console never reloads, so after a deploy it kept running the old scripts for
// hours. The page is rendered with its build (<meta name="sizeup-build">); every state push carries the hub's. When
// they differ: the header's "New version · Reload" chip (a click reloads now), and the tab reloads itself at the first
// safe moment after a grace period. Safe is: no sound playing, streaming, held or waiting (LivePlayer.busy), no other
// media playing, no dialog or modal open, no focus in a field, no write in flight. The URL and hash come back by
// themselves, and the view, the incident and the map position are kept in the hash and localStorage.
// Loop guard: one automatic reload per build (sessionStorage), and none within MIN_GAP_MS of the last; a chip click is
// always honoured.
"use strict";

window.StaleTab = (() => {
  const KEY = "sizeup.stale-tab.reload";
  const num = (v, d) => (Number.isFinite(+v) && +v >= 0 && v !== undefined ? +v : d);
  const GRACE_MS = num(window.SIZEUP_STALE_GRACE_MS, 60000);   // after the chip appears
  const EVERY_MS = num(window.SIZEUP_STALE_EVERY_MS, 15000);   // how often the safe moment is looked for
  const MIN_GAP_MS = num(window.SIZEUP_STALE_GAP_MS, 120000);  // between two automatic reloads, whatever the build
  const meta = document.querySelector('meta[name="sizeup-build"]');
  const mine = meta ? (meta.content || "").trim() : "";
  let target = "", since = 0, timer = null, writes = 0;

  // writes in flight: any fetch that isn't a read, until it settles
  const realFetch = window.fetch;
  if (typeof realFetch === "function") {
    window.fetch = function (input, init) {
      const m = String((init && init.method) || (input && input.method) || "GET").toUpperCase();
      const p = realFetch.apply(this, arguments);
      if (m === "GET" || m === "HEAD") return p;
      writes++;
      const done = () => { writes = Math.max(0, writes - 1); };
      p.then(done, done);
      return p;
    };
  }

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
  function safe() {
    if (window.LivePlayer && LivePlayer.busy && LivePlayer.busy()) return false;
    return !(mediaPlaying() || dialogOpen() || typing() || writes > 0);
  }
  // at most one automatic reload per build, and not again at once
  function allowed(build) {
    const r = read();
    if (!r) return true;
    if (r.build === build) return false;
    return Date.now() - (r.at || 0) >= MIN_GAP_MS;
  }

  function reload() { location.reload(); }

  function check() {
    if (!target || Date.now() - since < GRACE_MS) return;
    if (!allowed(target) || !safe()) return;
    remember({ build: target, at: Date.now() });      // before: a reload that fails or lands on the old build is not tried again
    reload();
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
    if (!mine || !build || build === mine) {
      target = ""; show(false);
      if (timer) { clearInterval(timer); timer = null; }
      return;
    }
    if (build !== target) { target = build; since = Date.now(); }
    show(true);
    if (!timer) timer = setInterval(check, EVERY_MS);
  }

  return { seen, safe, check, get writes() { return writes; }, get mine() { return mine; } };
})();
