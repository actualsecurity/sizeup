// Shared behaviour for the design system's components (style.css): the same feedback, dialogs and keys on
// every view and on the wall board.
//
//   UI.toast(text, kind, sub, ms)   short feedback, bottom right (kind: "ok" | "err" | "info"; role=status)
//   UI.confirm(text, {ok, danger})  a promise of true / false: every destructive action asks the same way
//   UI.busy(promise[, button])      the button that started a request shows busy (aria-busy) until it settles
//   UI.dialog.open(overlay, opts)   an .overlay's dialog: focus moves in, Tab stays inside, Esc and a click on
//   UI.dialog.close(overlay)        the scrim close it, the focus goes back where it was (opts: onClose, opener)
//   UI.keys(handlers)               the dispatcher's shortcuts (cad.js gives the handlers); "?" shows them
//   UI.menu.button(label, items, {key, cls, face})   a "⋯" button (aria-haspopup=menu; face: its content instead
//                                   of "⋯") whose menu lists items() (asked each time it opens):
//                                   [{label, run, disabled, checked, hint, danger, sub: () => items, info, href}, "-"]
//                                   ("-": a line; sub: "▸", a second page in the same popover, with Back; info: a
//                                   line of text, not a choice; href: a link, run(event) first: it may
//                                   preventDefault, else the link opens)
//   UI.menu.close()                 closes the open one
//
// Shortcuts never fire while typing in a field (Esc there leaves the field first), with a modifier held,
// or behind an open dialog.
"use strict";

// cad.js's state for the scripts that may run without it. Its `const cad` is a global binding, no property of window:
// `window.cad` is never there, so every script asks here.
function cadNow() { return typeof cad !== "undefined" && cad ? cad : {}; }
// Whether a list must not be drawn again just now: a row's menu is open in one of these boxes, or a field with text to
// lose has the focus (not a slider, a tick box or a button). What draws them in the background asks, and draws with a
// later push. Never asked before taking something away (a role or restriction change drops it all first: cad.js).
const TYPED_IN = 'textarea, [contenteditable]:not([contenteditable="false"]), '
  + "input:not([type=range]):not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit]):not([type=file])";
function heldOpen(...boxes) {
  const on = document.activeElement;
  const typing = !!on && (on.matches(TYPED_IN) || (on.tagName === "SELECT" && !!window.CSS && CSS.supports("selector(:open)") && on.matches(":open")));
  return boxes.some((b) => !!b && (!!b.querySelector('[aria-haspopup="menu"][aria-expanded="true"]') || (typing && b.contains(on))));
}
// One list read again as it changes. ask({key, subject, ...}, have): `have` is whether the page still holds this list's
// answer, so what was asked for and what is on screen are compared here alone, and a copy dropped by anyone is read
// again. One read at a time; asked for another of the same subject while one is out, the finished one is taken and the
// newest read after it, so the list keeps moving under frequent changes. Another subject, or forget() (access changed,
// the list closed), lets go of the one out at once: it is aborted and its answer not taken. A read with no answer in
// limitMs has failed, and the next gets twice as long (up to four times), until one is answered. However it is asked, one
// reader starts BURST reads at once and then BURST in each BURST_MS, one as each comes free: more than a person can ask
// for, and a mistake that asks in turns cannot become a flood. A failed one is never done: again after 2, 4 ... 64 s, then every 64 s while shown() and the
// page is visible (else when next asked for on screen). read(w, signal); take(data, w, err).
function listReader(read, take, shown) {
  let want = null, flight = null, timer = 0, tries = 0, idle = false, late = 0, free = listReader.BURST, at = Date.now();
  function go() {
    clearTimeout(timer);
    timer = 0;
    idle = false;
    if (flight || !want) return;
    const now = Date.now();
    const each = listReader.BURST_MS / listReader.BURST;
    free = Math.min(listReader.BURST, free + (now - at) / each);
    at = now;
    if (free < 1) { timer = setTimeout(go, Math.ceil((1 - free) * each)); return; }     // (the next one free: short)
    free -= 1;
    const ctl = new AbortController(), mine = flight = { w: want, ctl };
    const limit = setTimeout(() => { late = Math.min(late + 1, 2); ctl.abort(); }, listReader.limitMs * 2 ** late);
    const gaveUp = new Promise((_, no) => ctl.signal.addEventListener("abort", () => no(new Error("No answer"))));
    Promise.race([read(mine.w, ctl.signal), gaveUp]).then((d) => done(mine, limit, d, null), (e) => done(mine, limit, null, e));
  }
  function done(mine, limit, d, err) {
    clearTimeout(limit);
    if (flight !== mine) return;                       // let go of
    flight = null;
    if (!err) late = 0;
    if (want !== mine.w) {                             // asked for a newer one meanwhile: taken if answered, then that
      if (!err) { tries = 0; take(d, mine.w, null); }
      go();
      return;
    }
    if (err) again(); else tries = 0;                  // (set before take: what it draws may ask again)
    take(d, mine.w, err);
  }
  function again() {
    timer = setTimeout(() => {
      timer = 0;
      if (!document.hidden && (!shown || shown())) go();
      else { idle = true; again(); }                   // (not on screen: read when asked for again, or later)
    }, Math.min(64000, 2000 * 2 ** tries));
    tries = Math.min(tries + 1, 5);
  }
  function drop() {
    const was = flight;
    flight = null;
    if (was) was.ctl.abort();
    clearTimeout(timer);
    timer = 0;
    idle = false;
  }
  return {
    ask(w, have) {
      if (want && want.key === w.key && (flight || (timer ? !idle : have))) return;
      if (!want || want.subject !== w.subject) { drop(); tries = 0; }
      want = w;
      go();
    },
    forget() { drop(); want = null; tries = 0; },
  };
}
listReader.limitMs = 15000;
listReader.BURST = 20;
listReader.BURST_MS = 5000;
// drawn now (not in a view that is put away)
const onScreen = (node) => !!node && node.getClientRects().length > 0;

window.UI = (() => {
  const TOAST_MS = 3500;

  function make(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }

  // ---- toast ---------------------------------------------------------------------------------------
  let toasts = null;
  function toast(text, kind = "ok", sub = "", ms = TOAST_MS) {
    if (!toasts) {
      toasts = make("div", "toasts");
      toasts.setAttribute("role", "status");
      toasts.setAttribute("aria-live", "polite");
      document.body.append(toasts);
    }
    const t = make("div", `toast ${kind}`);
    t.append(make("b", "", text));
    if (sub) t.append(make("span", "dim", sub));
    t.title = "Click to dismiss";
    t.addEventListener("click", () => t.remove());
    toasts.prepend(t);
    while (toasts.children.length > 4) toasts.lastChild.remove();
    setTimeout(() => t.remove(), kind === "err" ? Math.max(ms, 6000) : ms);
    return t;
  }

  // ---- busy buttons ----------------------------------------------------------------------------------
  let last = null;                       // the button pressed last (a click or a form's submitter)
  document.addEventListener("click", (e) => {
    const b = e.target.closest && e.target.closest("button, .btn");
    if (b) last = { b, t: performance.now() };
  }, true);
  document.addEventListener("submit", (e) => {
    const b = e.submitter || (e.target.querySelector && e.target.querySelector("[type=submit]"));
    if (b) last = { b, t: performance.now() };
  }, true);
  function busy(promise, button) {
    const b = button || (last && performance.now() - last.t < 800 ? last.b : null);
    if (!b || !b.isConnected || !promise || typeof promise.then !== "function") return promise;
    b.setAttribute("aria-busy", "true");
    const done = () => b.removeAttribute("aria-busy");
    promise.then(done, done);
    return promise;
  }

  // ---- dialogs: focus in, kept in, back out ------------------------------------------------------------
  const FOCUSABLE = "a[href], button:not([disabled]), input:not([disabled]):not([type=hidden]), select:not([disabled]), "
    + "textarea:not([disabled]), summary, [tabindex]:not([tabindex='-1'])";
  const stack = [];
  const focusables = (root) => [...root.querySelectorAll(FOCUSABLE)].filter((n) => n.getClientRects().length && !n.closest("[hidden]"));
  const panelOf = (ov) => ov.querySelector("[role=dialog], [role=alertdialog]") || ov;

  function open(ov, opts = {}) {
    if (stack.some((r) => r.el === ov)) return;
    const rec = { el: ov, opener: opts.opener || document.activeElement, onClose: opts.onClose || null };
    stack.push(rec);
    ov.hidden = false;
    document.body.classList.add("modal");
    if (!ov._uiScrim) {                   // a click on the scrim (not the panel) closes
      ov._uiScrim = true;
      ov.addEventListener("mousedown", (e) => { if (e.target === ov) close(ov); });
    }
    const panel = panelOf(ov);
    const first = opts.focus || panel.querySelector("[autofocus]") || focusables(panel)[0] || panel;
    if (first === panel && !panel.hasAttribute("tabindex")) panel.tabIndex = -1;
    requestAnimationFrame(() => { if (!ov.hidden) first.focus({ preventScroll: true }); });
  }
  function close(ov) {
    const i = stack.findIndex((r) => r.el === ov);
    ov.hidden = true;
    if (i < 0) return;
    const [rec] = stack.splice(i, 1);
    if (!stack.length) document.body.classList.remove("modal");
    if (rec.opener && rec.opener.isConnected && rec.opener.focus) rec.opener.focus({ preventScroll: true });
    if (rec.onClose) rec.onClose();
  }
  const isOpen = () => stack.length > 0;
  document.addEventListener("keydown", (e) => {
    const top = stack[stack.length - 1];
    if (!top) return;
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopImmediatePropagation();
      close(top.el);
    } else if (e.key === "Tab") {         // keep the focus inside the dialog
      const f = focusables(panelOf(top.el));
      if (!f.length) { e.preventDefault(); return; }
      const i = f.indexOf(document.activeElement);
      if (e.shiftKey && (i <= 0)) { e.preventDefault(); f[f.length - 1].focus(); }
      else if (!e.shiftKey && (i === -1 || i === f.length - 1)) { e.preventDefault(); f[0].focus(); }
    }
  }, true);

  // ---- confirm: the destructive-action question ------------------------------------------------------
  function confirm(text, { ok = "OK", cancel = "Cancel", danger = true, title = "" } = {}) {
    return new Promise((resolve) => {
      let answer = false;
      const ov = make("div", "overlay");
      const panel = make("div", "dialog narrow");
      panel.setAttribute("role", "alertdialog");
      panel.setAttribute("aria-modal", "true");
      const id = `ui-confirm-${Date.now()}`;
      panel.setAttribute("aria-describedby", id);
      if (title) {
        const head = make("div", "dialog-head");
        head.append(make("h2", "dialog-title", title));
        panel.append(head);
      }
      const body = make("div", "dialog-body");
      const p = make("p", "", text);
      p.id = id;
      body.append(p);
      const foot = make("div", "dialog-foot");
      const no = make("button", "", cancel);
      no.type = "button";
      const yes = make("button", danger ? "danger" : "primary", ok);
      yes.type = "button";
      foot.append(no, yes);
      panel.append(body, foot);
      ov.append(panel);
      document.body.append(ov);
      no.addEventListener("click", () => close(ov));
      yes.addEventListener("click", () => { answer = true; close(ov); });
      open(ov, { focus: danger ? no : yes, onClose: () => { ov.remove(); resolve(answer); } });
    });
  }

  // ---- menu: a "⋯" button and its actions (a transmission's: cad.js txMenu) --------------------------------
  // Mouse: a click opens and closes it, a click anywhere else (or a scroll, a resize) closes it. Keys on the
  // button: Enter / Space / Down open it on the first item, Up on the last. In it: Up / Down (wrapping),
  // Home / End, Enter / Space choose, Right (or Enter) opens a "▸" page, Left / Backspace go back, Esc and Tab
  // close it and put the focus back on the button. Items are role=menuitem (menuitemcheckbox when checked
  // is given), one tab stop: the menu holds the focus while open. key: the button's identity across redraws
  // (a row redrawn while its menu is open: the focus goes back to the new button).
  const M = { el: null, btn: null, key: "", pages: [], items: [] };
  function menuButton(label, items, { key = "", cls = "", face = null } = {}) {
    const b = make("button", `menu-btn sm icon quiet${cls ? ` ${cls}` : ""}`);
    b.type = "button";
    b.setAttribute("aria-haspopup", "menu");
    b.setAttribute("aria-expanded", "false");
    b.setAttribute("aria-label", label);
    b.title = label;
    if (key) b.dataset.menuKey = key;
    b.append(face || (window.Icon ? Icon("more") : "⋯"));
    b._menu = items;
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      if (M.el && (M.btn === b || (key && M.key === key))) menuClose(false);
      else menuOpen(b, 0);
    });
    b.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); menuOpen(b, e.key === "ArrowUp" ? -1 : 0); }
    });
    return b;
  }
  function menuOpen(b, at) {
    menuClose(false);
    const el = make("div", "menu popover");
    el.id = "ui-menu";
    el.setAttribute("role", "menu");
    el.setAttribute("aria-label", b.getAttribute("aria-label") || "Actions");
    el.addEventListener("click", (e) => {
      const n = e.target.closest(".menu-item");
      if (!n) return;
      e.stopPropagation();
      const it = M.items[Number(n.dataset.i)];
      if (it && it.href) {                 // a link: its run first (it may take it over), else the link itself
        if (it.disabled) { e.preventDefault(); return; }
        if (it.run) it.run(e);
        if (e.defaultPrevented) menuClose(true);
        else setTimeout(() => menuClose(true));   // the link opens first (from the menu still in the page)
        return;
      }
      e.preventDefault();
      choose(it);
    });
    (b.closest(".overlay") || document.body).append(el);
    Object.assign(M, { el, btn: b, key: b.dataset.menuKey || "", pages: [] });
    b.setAttribute("aria-expanded", "true");
    b.setAttribute("aria-controls", "ui-menu");
    page(b._menu(), "", at);
  }
  function page(items, title, at) {
    const el = M.el;
    M.cur = { items, title };
    M.items = title ? [{ label: title, back: true }, "-", ...items] : items;
    el.replaceChildren(...M.items.map((it, i) => {
      if (it === "-") {
        const sep = make("div", "menu-sep");
        sep.setAttribute("role", "separator");
        return sep;
      }
      if (it.info) {                       // a line of text: not a choice, not a stop for the keys; the menu's
        const t = make("div", "menu-info");  // description (aria-describedby: read with the first choice)
        t.id = `ui-menu-info-${i}`;
        t.setAttribute("role", "none");
        t.append(make("span", "menu-text", it.label));
        if (it.hint) t.append(make("span", "menu-hint", it.hint));
        if (it.title) t.title = it.title;
        return t;
      }
      const n = make(it.href ? "a" : "button", "menu-item" + (it.danger ? " danger-quiet" : "") + (it.back ? " menu-back" : ""));
      if (it.href) {
        n.href = it.href;
        n.target = "_blank";
        n.rel = "noopener";
      } else n.type = "button";
      n.tabIndex = -1;
      n.dataset.i = String(i);
      n.setAttribute("role", it.checked === undefined ? "menuitem" : "menuitemcheckbox");
      if (it.checked !== undefined) n.setAttribute("aria-checked", String(!!it.checked));
      if (it.disabled) n.setAttribute("aria-disabled", "true");
      if (it.sub) n.setAttribute("aria-haspopup", "menu");
      if (it.back) n.setAttribute("aria-label", `Back from ${it.label}`);
      const mark = make("span", "menu-mark");
      if (it.back) mark.append(window.Icon ? Icon("back", "sm") : "‹");
      else if (it.checked && window.Icon) mark.append(Icon("check", "sm"));
      else if (it.checked) mark.textContent = "✓";
      n.append(mark, make("span", "menu-text", it.label));
      if (it.hint) n.append(make("span", "menu-hint", it.hint));
      if (it.sub) n.append(window.Icon ? Icon("chevron", "sm menu-hint") : make("span", "menu-hint", "▸"));
      return n;
    }));
    const info = [...el.querySelectorAll(".menu-info")].map((t) => t.id).join(" ");
    if (info) el.setAttribute("aria-describedby", info);
    else el.removeAttribute("aria-describedby");
    place();
    const f = focusItems();
    if (f.length) f[at < 0 ? f.length - 1 : Math.min(at || 0, f.length - 1)].focus({ preventScroll: true });
    else { el.tabIndex = -1; el.focus({ preventScroll: true }); }
  }
  const focusItems = () => (M.el ? [...M.el.querySelectorAll(".menu-item")] : []);
  function place() {
    const el = M.el, b = M.btn && M.btn.isConnected ? M.btn : null;
    const r = b ? b.getBoundingClientRect() : M.rect || { left: 8, right: 8, top: 8, bottom: 8 };
    M.rect = r;
    const vw = document.documentElement.clientWidth, vh = window.innerHeight, gap = 4;
    const w = el.offsetWidth, h = el.offsetHeight;
    el.style.left = `${Math.max(8, Math.min(r.right - w, vw - w - 8))}px`;
    const below = r.bottom + gap, above = r.top - gap - h;
    el.style.top = `${below + h <= vh - 8 || above < 8 ? Math.max(8, Math.min(below, vh - h - 8)) : above}px`;
  }
  function choose(it) {
    if (!it || it === "-" || it.disabled) return;
    if (it.back) {
      const prev = M.pages.pop();
      if (prev) page(prev.items, prev.title, prev.at);
      return;
    }
    if (it.sub) {
      M.pages.push({ items: M.cur.items, title: M.cur.title, at: Math.max(0, focusItems().indexOf(document.activeElement)) });
      page(it.sub(), it.label, 1);                              // past Back, on the first choice
      return;
    }
    menuClose(true);
    if (it.run) it.run();
  }
  function menuClose(focus) {
    if (!M.el) return;
    M.el.remove();
    const b = M.btn && M.btn.isConnected ? M.btn
      : M.key ? document.querySelector(`.menu-btn[data-menu-key="${CSS.escape(M.key)}"]`) : null;
    if (M.btn) M.btn.setAttribute("aria-expanded", "false");
    if (b) b.setAttribute("aria-expanded", "false");
    Object.assign(M, { el: null, btn: null, key: "", pages: [], items: [] });
    if (focus && b) b.focus({ preventScroll: true });
  }
  window.addEventListener("keydown", (e) => {       // the window, before a dialog's own keys (the document's)
    if (!M.el) return;
    const f = focusItems(), i = f.indexOf(document.activeElement);
    const move = (to) => { if (f.length) f[(to + f.length) % f.length].focus({ preventScroll: true }); };
    const cur = i >= 0 ? M.items[Number(f[i].dataset.i)] : null;
    let done = true;
    if (e.key === "ArrowDown") move(i + 1);
    else if (e.key === "ArrowUp") move(i < 0 ? -1 : i - 1);
    else if (e.key === "Home") move(0);
    else if (e.key === "End") move(-1);
    else if (e.key === "Enter" && cur && cur.href && !cur.disabled) done = false;   // a link: its own Enter (a click)
    else if (e.key === " " && cur && cur.href) f[i].click();          // Space on a link: the same click
    else if (e.key === "Enter" || e.key === " ") choose(cur);
    else if (e.key === "ArrowRight") { if (cur && cur.sub) choose(cur); }
    else if (e.key === "ArrowLeft" || e.key === "Backspace") { if (M.pages.length) choose({ back: true }); }
    else if (e.key === "Escape" || e.key === "Tab") menuClose(true);
    else done = M.el.contains(document.activeElement);   // no shortcut fires behind an open menu
    if (done) { e.preventDefault(); e.stopImmediatePropagation(); }
  }, true);
  document.addEventListener("mousedown", (e) => {
    if (M.el && !M.el.contains(e.target) && !(e.target.closest && e.target.closest(".menu-btn") === M.btn)) menuClose(false);
  }, true);
  document.addEventListener("scroll", (e) => { if (M.el && !M.el.contains(e.target)) menuClose(false); }, true);
  window.addEventListener("resize", () => menuClose(false));

  // ---- keyboard shortcuts ----------------------------------------------------------------------------
  const SHEET = [
    [["N"], "New incident"],
    [["Tab"], "New incident: the next field (Location, caller, type, subtype, comments); in a list, take the highlighted one"],
    [["Ctrl/⌘ Enter"], "New incident: create it (from any of its fields)"],
    [["/"], "Search (the Radio view, or this page's filter)"],
    [["G", "O"], "Go to Overview"],
    [["G", "I"], "Go to Incident"],
    [["G", "R"], "Go to Radio"],
    [["G", "S"], "Go to Settings"],
    [["J"], "Next incident in the queue"],
    [["K"], "Previous incident in the queue"],
    [["M"], "Live audio: mute / unmute"],
    [["]"], "Live audio: skip"],
    [["}"], "Live audio: skip to now"],
    [["Esc"], "Close or cancel; leave a field"],
    [["?"], "This sheet"],
  ];
  const BOARD_SHEET = [[["F"], "Full screen"], [["?"], "This sheet"]];
  let handlers = {}, prefix = null, prefixAt = 0, sheetOv = null;
  const typing = (n) => !!(n && n.closest && n.closest("input, textarea, select, [contenteditable=''], [contenteditable=true]"));

  function sheet() {
    if (sheetOv && !sheetOv.hidden) { close(sheetOv); return; }
    const rows = handlers.board ? BOARD_SHEET : SHEET;
    if (!sheetOv) {
      sheetOv = make("div", "overlay");
      sheetOv.id = "shortcuts";
      const panel = make("div", "dialog narrow");
      panel.setAttribute("role", "dialog");
      panel.setAttribute("aria-modal", "true");
      panel.setAttribute("aria-labelledby", "shortcuts-title");
      const head = make("div", "dialog-head");
      const h = make("h2", "dialog-title", "Keyboard shortcuts");
      h.id = "shortcuts-title";
      const x = make("button", "icon quiet");
      x.type = "button";
      x.setAttribute("aria-label", "Close");
      x.title = "Close (Esc)";
      x.append(window.Icon ? Icon("x") : "✕");
      x.addEventListener("click", () => close(sheetOv));
      head.append(h, make("span", "spacer"), x);
      const dl = make("dl", "sg-shortcuts");
      for (const [keys, what] of rows) {
        const dt = make("dt");
        keys.forEach((k, i) => { if (i) dt.append(make("span", "dim small", "then")); dt.append(make("kbd", "", k)); });
        dl.append(dt, make("dd", "", what));
      }
      const body = make("div", "dialog-body");
      body.append(dl, make("p", "dim small", "Not while typing in a field: Esc leaves the field first."));
      panel.append(head, body);
      sheetOv.append(panel);
      document.body.append(sheetOv);
    }
    open(sheetOv);
  }

  function onKey(e) {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "Escape" && typing(e.target)) {          // leave the field (a suggestion list closes itself first)
      if (!isOpen()) { e.target.blur(); if (handlers.escape) handlers.escape(true); }
      return;
    }
    if (typing(e.target)) return;
    if (e.key === "?") { e.preventDefault(); sheet(); return; }
    if (isOpen()) return;
    if (e.key === "Escape") { if (handlers.escape) handlers.escape(false); return; }
    const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
    if (prefix === "g" && performance.now() - prefixAt < 1500) {
      prefix = null;
      const fn = handlers[`g${k}`];
      if (fn) { e.preventDefault(); fn(); }
      return;
    }
    prefix = null;
    if (k === "g" && !handlers.board) { prefix = "g"; prefixAt = performance.now(); return; }
    const fn = handlers[k];
    if (fn) { e.preventDefault(); fn(e); }
  }
  document.addEventListener("keydown", onKey);
  function keys(h) { handlers = { ...handlers, ...h }; }

  return { toast, confirm, busy, dialog: { open, close, isOpen }, keys, sheet,
           menu: { button: menuButton, close: menuClose, get open() { return !!M.el; } } };
})();
