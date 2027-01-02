// sizeup CAD console (/cad): PCFD's own incidents, units and dispatch.
// Left: new incident, the pages from 60 Control to accept, pending / active / non-emergency
// incidents, recently closed. Middle: the selected incident (or the new-incident form), its units,
// dispatch, dispatches and timeline. Right: the units board grouped by kind, with status buttons.
// The lists (types, subtypes, dispositions, unit statuses and their colors, the boards' units and
// order) come from the server's data file (data/cad_lists.json) in every state push: codes are
// stored, readable names are shown.
//
// The server pushes the CAD state over SSE once a second (/api/cad/stream); every action is a
// POST to /api/cad/... and the next push shows its result. Nothing here invents data: empty
// lists say so, and what the server didn't say isn't shown.
//
// Transmit is off in this version: "Dispatch" assigns the units, logs the dispatch and plays
// its audio here. Nothing is keyed on a radio.
//
// Views (the header's tabs): Dispatch (the selected incident), Overview (every open call, cadmap.js),
// Radio (/cad#radio?..., radio-view.js: every transmission, which replaced the Comms page), Search (/cad#search?...,
// search-view.js: past calls and address notes, #403), Intel (/cad#intel?..., intel-page.js: every radio intel event,
// pushed or not, and why) and Settings.
// /monitor is this same page as a read-only wall board (BOARD, board.js): the Overview only, larger type,
// nothing to press but Sound and Full screen, so it never disagrees with the console.
//
// Settings (/cad#settings/<section>, settings.js) edit the lists, run cards, units and wording; the
// edits come back in the next push like everything else. Retired items stay named on old events
// but are off the pick lists. Other agencies' units (EMS, PD, utilities: response "agency") are never
// dispatched or ticked: they are attached to an event when they show up.
"use strict";

const $ = (sel) => document.querySelector(sel);
const BOARD = document.documentElement.classList.contains("board");   // /monitor (cad.html's head script)
const LOST_AFTER_MS = 6000;
// The units board: the boards of the data file in order. One with group_by "kind" (main: PCFD's and
// Rye Brook's) shows its apparatus by kind (the data file's order within each), then its code-only
// units under rest_title; every other board is one group (EMS, each mutual-aid department, the MA
// requests, agencies & resources), folded until opened when the data file says so.
const KIND_GROUPS = [
  ["Chief officers", ["chief"]], ["Engines", ["engine"]], ["Ladders & towers", ["ladder", "tower"]],
  ["Rescue", ["rescue"]], ["Utility", ["utility"]], ["Marine", ["marine"]],
];

const cad = {
  scene: null, state: null, lastMsgAt: 0, skew: 0,
  who: null,                 // signed in through Cloudflare Access (whoami): {email, name, callsign, role, may, ...}
  sel: null,                 // selected incident id
  voiceWaits: new Map(),     // dispatch id -> {at, seen}: sent from this page, its voice still rendering (#426, syncVoice)
  boxDispatch: null,         // the dispatch id the dispatch box shows (null: a preview, or hidden)
  mode: "none",              // none (Overview) | new | view | idle (Dispatch with nothing selected)
  radio: false,              // the Radio view is open (#radio)
  search: false,             // the Search view is open (#search, search-view.js, #403)
  pinfo: false,              // a pre-alert's More info is open (#prealert/<kind>/<id>, prealert-info.js)
  intelv: false,             // the Intel page is open (#intel, intel-page.js)
  extra: new Map(),          // incidents opened from Records that aren't in the live state
  rec: null,                 // {iid, units, unfilled, already, card, note, checked:Set, extra:[], error}
  hand: null,                // the Dispatch card shown at the last render (PCFD dispatching: handDispatch); null: not yet
  map: null, marker: null, mapSig: "",
  listSig: "", rcEditing: null, openUnit: null,
  closedOpen: false,         // the queue's Closed 24h section unfolded (#89; remembered: closedFold)
  timelineOpen: false,       // the incident's Timeline unfolded (#107; remembered: timelineFold)
  commentsAll: false,        // the comments box shows every Timeline entry too (#221; remembered: commentsAll)
  ask: null,                 // {uid, status, where}: asking why (out of service / unmanned)
  hooks: [],                 // more renderers (settings.js), called on every render
  forgetters: [],            // fn(otherPerson): drop what was read as someone else (accessMoved)
  txRev: 0,                  // bumped when a transmission row's own state changes (re-transcribe waiting): redraw them
  openBoards: new Set(),     // folded boards (cad_lists.json unit_boards folded) opened here
  emergTouched: false,       // the operator set Emergency on the form: the type no longer does
  dbAt: 0,
};

// ---- helpers ------------------------------------------------------------------------

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;
  return e;
}
function setText(node, text) {
  text = text ?? "";
  if (node.textContent !== text) node.textContent = text;
}
function show(node, on) {
  if (node.hidden === on) node.hidden = !on;
}
const pad = (n) => String(n).padStart(2, "0");
const serverNow = () => Date.now() / 1000 + cad.skew;
const fmts = {};
function fmt(kind) {
  if (!fmts[kind]) {
    const timeZone = (cad.scene && cad.scene.timezone) || "America/New_York";
    const opts = {
      hm: { hour: "2-digit", minute: "2-digit", hourCycle: "h23" },
      hms: { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" },
      short: { month: "short", day: "numeric" },
      day: { weekday: "short", month: "short", day: "numeric" },
      md: { month: "2-digit", day: "2-digit" },
      parts: { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" },
    }[kind];
    fmts[kind] = new Intl.DateTimeFormat("en-US", { ...opts, timeZone });
  }
  return fmts[kind];
}
function fmtTime(unix, secs = false) {
  if (!unix) return "";
  const d = new Date(unix * 1000);
  const now = new Date(serverNow() * 1000);
  const t = fmt(secs ? "hms" : "hm").format(d);
  return fmt("short").format(d) === fmt("short").format(now) ? t : `${fmt("short").format(d)} ${t}`;
}
function fmtRecv(unix) {            // the sheet's "10/07 18:58:33" (Records)
  if (!unix) return "";
  const d = new Date(unix * 1000);
  return `${fmt("md").format(d)} ${fmt("hms").format(d)}`;
}
function fmtDur(s) {
  if (s === null || s === undefined || !isFinite(s)) return "";
  s = Math.max(0, Math.floor(s));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return h ? `${h}:${pad(m)}:${pad(sec)}` : `${pad(m)}:${pad(sec)}`;
}
function fmtAge(s) {                // a unit's time in its status, compact (#209): "m:ss", then "h:mm", then "4d 6h"
  if (s === null || s === undefined || !isFinite(s)) return "";
  s = Math.max(0, Math.floor(s));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return s < 3600 ? `${m}:${pad(s % 60)}` : s < 86400 ? `${h}:${pad(m)}` : `${Math.floor(h / 24)}d ${h % 24}h`;
}
function since(node, unix, age) {   // a ticking "elapsed" (tick() updates every [data-since]); age: fmtAge, exact on the title
  if (unix) node.dataset.since = String(unix);
  else delete node.dataset.since;
  if (age) node.dataset.age = ""; else delete node.dataset.age;
  if (!unix) { setText(node, ""); if (age) node.removeAttribute("title"); return node; }
  sinceText(node, serverNow());
  return node;
}
function sinceText(node, now, hover) {  // the text only when it changes (past an hour, once a minute); the title with it
  const at = Number(node.dataset.since), s = now - at;
  if (!("age" in node.dataset)) return setText(node, fmtDur(s));
  const t = fmtAge(s);
  if (node.textContent === t && !hover) return;
  setText(node, t);
  node.title = `${fmtDur(s)} in this status, since ${fmtTime(at, true)}`;
}
// datetime-local <-> unix, in the station's time zone
function toLocalInput(unix) {
  if (!unix) return "";
  const p = Object.fromEntries(fmt("parts").formatToParts(new Date(unix * 1000)).map((x) => [x.type, x.value]));
  return `${p.year}-${p.month}-${p.day}T${p.hour === "24" ? "00" : p.hour}:${p.minute}`;
}
// An event's Until, as shown on its card and its facts: the day too when it isn't today or the day the event began;
// flagged when it is before the event was created (a wrong day) or has passed while the event is still open (a
// notice closes by itself once no unit is on it: sizeup/cad/store.py expire_until). -> {text, warn, tip} | null
function untilInfo(inc, now = serverNow()) {
  const u = inc.until_at;
  if (!u) return null;
  const day = (t) => toLocalInput(t).slice(0, 10), d = new Date(u * 1000);
  const dated = day(u) !== day(now) || (!!inc.created_at && day(u) !== day(inc.created_at));
  const text = (dated ? `${fmt("short").format(d)} ` : "") + fmt("hm").format(d);
  const before = !!inc.created_at && u < inc.created_at - 60, passed = !before && u <= now && isOpen(inc);
  const flag = before ? "before created" : passed ? "passed" : "";
  const tip = before ? `Until ${fmtRecv(u)} is before the event was created (${fmtRecv(inc.created_at)}): check the day`
    : passed ? (inc.notice ? "Until has passed: closes once no unit is on it" : "Until has passed")
    : inc.notice ? `${fmtRecv(u)}: closes by itself then (Expired)` : fmtRecv(u);
  return { text: flag ? `${text} · ${flag}` : text, warn: !!flag, tip };
}
function fromLocalInput(v) {
  if (!v) return null;
  const guess = Date.parse(v + ":00Z") / 1000;              // as if UTC, then correct by the zone's offset
  const back = toLocalInput(guess);
  const off = (Date.parse(back + ":00Z") / 1000) - guess;
  return guess - off;
}
function operator() {
  const pick = $("#operator-pick");
  return (pick.hidden ? $("#operator").value : pick.value).trim();
}
// "Casey <casey@example.org>": an operator who signed in through Cloudflare Access (the hub,
// sizeup/cloud/access.py). Shown by name with the email as the tooltip; a typed name as it is.
function opParts(s) {
  const m = /^(.*\S) <([^<>\s]+@[^<>\s]+)>$/.exec(s || "");
  return m ? [m[1], m[2]] : [s || "", /^[^<>\s]+@[^<>\s]+$/.test(s || "") ? s : ""];
}
function opSpan(s, before = "") {
  const [name, email] = opParts(s);
  const sp = el("span", "", before + name);
  if (email) sp.title = email;
  return sp;
}
function store(key, value) {
  try {
    if (value === undefined) return localStorage.getItem(key);
    localStorage.setItem(key, value);
  } catch (e) { /* private window / blocked storage: just not remembered */ }
  return null;
}

if (window.StaleTab) StaleTab.editing("response-config", () => !!cad.rcEditing);   // #1042: the run card being edited

// Every call to the server. A write marks the button that started it busy until the answer (ui.js).
// signal: a read that may be let go of (ui.js listReader); never given with a write
function api(method, path, body, signal) {
  const p = apiCall(method, path, body, signal);
  return method === "GET" ? p : UI.busy(p);
}
// A deploy hands the hub over in seconds (#247). Meanwhile a call is tried again quietly, with the "Reconnecting…"
// banner (live.js LiveConn), for up to API_RETRY_MS: a read the hub answered "updating" (503) or that didn't reach
// it (the network, Cloudflare's 502 / 530). A write the hub refused as "updating" did not happen, so it is sent
// again for the same window, and goes through once. One refused after part of it landed (409 {partial}, #1100) is
// never sent again: "Partly saved: reload", and the state is asked for at once. A write that got no answer (or a
// 502 / 530) may have been applied: never sent again by itself (a dispatch or an ACK replayed late could be wrong):
// its error is shown, the form keeps what was typed and Send is pressed again.
const API_RETRY_MS = [500, 1000, 2000, 3000, 5000, 5000, 5000, 5000, 5000];
async function apiCall(method, path, body, signal) {
  const opts = { method, headers: {} };
  if (signal && method === "GET") opts.signal = signal;
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  for (let attempt = 0; ; attempt++) {
    let r = null, data = null;
    try {
      r = await fetch(path, opts);
    } catch (e) {
      if (opts.signal && opts.signal.aborted) throw e;
      if (window.SessionWatch && SessionWatch.out) throw new Error("Signed out");   // not retried: re-sign in (#818)
      if (method !== "GET" || attempt >= API_RETRY_MS.length) {   // no answer: plain words, never "Failed to fetch"
        LiveConn.down(0, false);
        throw new Error(LiveConn.lostText);
      }
    }
    if (r) {
      try { data = await r.json(); } catch (e) { /* not JSON */ }
      const why = LiveConn.classify(r.status, data);      // "updating" | "lost" | "" (the hub answered)
      // again: "updating" (the hub refused it before doing anything: any call, once) or a read that didn't reach it
      if (!(why === "updating" || (why && method === "GET")) || attempt >= API_RETRY_MS.length) {
        if (attempt && !why) LiveConn.up();                // (given up while still down: the banner stays)
        if ((r.status === 401 || r.status === 403) && cad.who) loadWho(true);   // signed out, or the role changed: who now?
        if (!r.ok && why) throw new Error(why === "updating" ? LiveConn.text : LiveConn.lostText);
        // part of a write landed before the hub lost its lease (409 {partial}, #1100): never sent again (a second
        // dispatch); what is there now is asked for at once
        if (r.status === 409 && data && data.partial && cad.live && cad.live.refresh) cad.live.refresh();
        if (!r.ok) {                     // a question the hub asks first (409 {error, confirm: true}): e.confirm
          const err = new Error((data && data.error) || `${r.status} ${r.statusText}`);
          if (data && data.confirm) err.confirm = true;
          if (data && data.note) err.note = data.note;     // a site note changed meanwhile: what it says now
          throw err;
        }
        return data;
      }
    }
    LiveConn.down(r ? r.status : 0, r ? LiveConn.classify(r.status, data) === "updating" : false);
    await new Promise((ok) => setTimeout(ok, API_RETRY_MS[attempt]));
    if (opts.signal && opts.signal.aborted) throw new Error("No answer");
  }
}

function syncList(box, items, { key, sig, make, fill, empty, cols }) {
  if (!items.length) {
    if (box.dataset.empty !== empty || box.children.length !== 1) {
      let node;
      if (box.tagName === "TBODY") {
        node = el("tr");
        const td = el("td", "empty", empty);
        td.colSpan = cols || 1;
        node.append(td);
      } else {
        node = el(box.tagName === "OL" || box.tagName === "UL" ? "li" : "div", "empty", empty);
      }
      box.replaceChildren(node);
      box.dataset.empty = empty;
    }
    return;
  }
  delete box.dataset.empty;
  const old = new Map();
  for (const c of [...box.children]) {
    if (c.dataset.key) old.set(c.dataset.key, c);
    else c.remove();
  }
  items.forEach((it, i) => {
    const k = key(it);
    let node = old.get(k);
    if (node) old.delete(k);
    else {
      node = make(it);
      node.dataset.key = k;
    }
    const s = sig(it);
    if (node._sig !== s) {
      node._sig = s;
      fill(node, it);
    }
    if (box.children[i] !== node) box.insertBefore(node, box.children[i] || null);
  });
  for (const node of old.values()) node.remove();
}

function flash(node, msg) {
  setText(node, msg || "");
}

// ---- the lists (from the data file) ----------------------------------------------------------

function L() {
  return (cad.state && cad.state.lists) || {};
}
// Where at a location (Settings > Lists > Location qualifiers): shown by its short form in front of the address
// ("IFO 12 Sample St"), its name on hover; a retired one still on the events that have it. Never a map point.
function qualOf(code) {
  return code ? (L().location_qualifiers || []).find((q) => q.code === code) || null : null;
}
function qualText(code, text) {
  const q = qualOf(code);
  return [code ? (q ? q.short : code) : "", (text || "").trim()].filter(Boolean).join(" ");
}
function qualTitle(code, text) {
  const q = qualOf(code);
  return q ? `${q.name} ${(text || "").trim()}`.trim() : "";
}
function addrUnit(inc) {                // the address with its apartment / suite after it: "12 Sample St, Apt 3B"
  const a = (inc.address || "").trim(), u = (inc.unit || "").trim();
  const flat = (x) => x.replace(/[\s,.]+/g, " ").toLowerCase();
  return !u || !a || (" " + flat(a)).endsWith(" " + flat(u)) ? a : `${a}, ${u}`;
}
function locText(inc) {                 // an event's location as shown: "IFO 12 Sample St, Apt 3B"
  return inc.address ? qualText(inc.location_qualifier, addrUnit(inc)) : "";
}
// The qualifier picker in front of a location box: none, the active ones, the record's own even retired.
function qualSelect(sel, code) {
  const none = el("option", "", "—");
  none.value = "";
  none.title = "No qualifier: at the address";
  const opts = (L().location_qualifiers || []).filter((q) => !q.retired).map((q) => {
    const o = el("option", "", q.name);
    o.value = q.code;
    o.title = `${q.short} · said "${q.spoken}"`;
    return o;
  });
  sel.replaceChildren(none, ...opts);
  keepOption(sel, code || "", (qualOf(code) || {}).name || code);
  return sel;
}
// A qualifier typed in front of the address ("IFO ", "across from "): into the picker, off the text (the place search
// and the map read the address alone). Only while the picker says none; the hub splits a typed one the same way.
function qualSplit(text) {
  const forms = [];
  for (const q of (L().location_qualifiers || []).filter((x) => !x.retired)) {
    for (const f of [q.name, q.spoken, q.short, q.code]) forms.push([f, q.code]);
  }
  forms.sort((a, b) => b[0].length - a[0].length);
  const low = text.toLowerCase();       // "across " is the start of "across from": wait for the next word
  if (forms.some(([f]) => low.length <= f.length && `${f.toLowerCase()} `.startsWith(low))) return null;
  for (const [f, code] of forms) {
    const head = text.slice(0, f.length + 1);
    if (head.length === f.length + 1 && head.slice(0, -1).toLowerCase() === f.toLowerCase() && /[\s,:]/.test(head.slice(-1))) {
      const rest = text.slice(f.length).replace(/^[\s,:]+/, "");
      // a one-word form only before a house number or an "@" place ("Side Hill Rd", "Near Rd" are streets): as the hub
      if (f.trim().includes(" ") || /^[\d@]/.test(rest)) return { code, rest };
    }
  }
  return null;
}
function qualTyped(input, sel) {
  input.addEventListener("input", () => {
    if (sel.value) return;
    const m = qualSplit(input.value);
    if (!m) return;
    sel.value = m.code;
    input.value = m.rest;
    input.dispatchEvent(new Event("input"));
  });
}
function nameOf(list, code) {
  const x = (L()[list] || []).find((i) => i.code === code);
  return x ? x.name : code;
}
function typeLabel(t, s) {
  if (!t) return s ? `? / ${nameOf("event_subtypes", s)}` : "";
  return s ? `${nameOf("event_types", t)} / ${nameOf("event_subtypes", s)}` : nameOf("event_types", t);
}
// the type, and a notification's sub-type after it ("Notification / Fire · Hydrants OOS": notif.js)
function typeText(inc) {
  const base = typeLabel(inc.type, inc.subtype);
  return globalThis.Notif ? Notif.label(inc, base) : base;
}
function typeColor(t) {
  const x = (L().event_types || []).find((i) => i.code === t);
  return x ? x.color : "";
}
function jointOf(code) {             // Rye Brook's units: {town, tag, units, quick_add}, else null
  for (const [town, j] of Object.entries(L().joint_response || {})) if (j.units.includes(code)) return { town, ...j };
  return null;
}
function unitStatus(code) {
  return (L().unit_statuses || []).find((s) => s.code === code) || { code, name: code };
}
function roleOf(code) {
  return unitStatus(code).role || "";
}
function statusChip(code, text) {   // the old outline chip, in the data file's status color (filled on Dispatch's rigs, #205)
  const st = unitStatus(code);
  const c = el("span", "chip st", text ?? st.name);
  c.style.setProperty("--c", st.bg || "#9AA3AD");
  if (st.fg) c.style.setProperty("--fg", st.fg);
  c.title = st.code === (text ?? st.name) ? st.code : `${st.code}: ${st.name}`;
  return c;
}
// A rig only the full department rule put on its call (the hub's `assumed`, sizeup/cad/store.py): its chip drawn lighter,
// until it goes or something names it. Anything else: as it is.
const ASSUMED_TIP = "Full department: not confirmed yet";
function lighter(chip, u) {
  if (!u.assumed) return chip;
  chip.classList.add("asm");
  chip.title = `${chip.title}\n${ASSUMED_TIP}`;
  return chip;
}
function statusColors(node, st) {  // a status button (style.css .stat): its color, and its text color when filled
  node.classList.add("stat");
  node.style.setProperty("--c", st.bg || "#9AA3AD");
  if (st.fg) node.style.setProperty("--fg", st.fg);
  return node;
}
// Another agency's unit (#219): the statuses it goes through (cad_lists.json agency_status_sets, the server's
// status_set on the unit and its assignment rows), and what its set calls one (a keyholder's DP: "Notified").
function agencySet(u) {
  const id = u && u.status_set;
  return (id && ((L().agency_status_sets || {}).sets || {})[id]) || null;
}
function statusLabel(u, code) {
  const s = agencySet(u);
  return (s && s.labels && s.labels[code]) || unitStatus(code).name;
}
function eventStatus(inc) {         // Pending / Open / Active / Closed, with the data file's color
  const es = L().event_statuses || {};
  const k = inc.status === "pending" && inc.notice ? "open" : inc.status;
  if (k === "queued" && inc.feed) return { ...(es[k] || {}), name: inc.feed.label };   // a CAD feed's, not 60 Control's (#297)
  return es[k] || { name: inc.status };
}
function stBadge(node, name, color) {
  node.className = "st-badge";
  setText(node, name);
  node.style.setProperty("--c", color || "#9AA3AD");
  return node;
}
function isEmergency(t, s) {        // data file event_class: TYPE/SUBTYPE, */SUBTYPE, TYPE; default emergency
  const c = L().event_class || {};
  const keys = (s ? [`${t}/${s}`, `*/${s}`] : []).concat([t]);
  for (const k of keys) if (k in c) return c[k] === "emergency";
  return true;
}
const live = (x) => !x.retired && !x.system;     // retired, or the hub's own (Expired): named on events, off the pick lists
function subtypesFor(t) {            // the type -> subtype map: only those listed (none, or not in the map: no subtype)
  const m = (L().type_subtypes || {})[t] || [];
  return (L().event_subtypes || []).filter((s) => live(s) && m.includes(s.code));
}
function fillSelect(sel, items, blank) {
  const keep = sel.value;
  const opts = items.map(([v, t]) => { const o = el("option", "", t); o.value = v; return o; });
  if (blank !== undefined) { const o = el("option", "", blank); o.value = ""; opts.unshift(o); }
  sel.replaceChildren(...opts);
  if ([...sel.options].some((o) => o.value === keep)) sel.value = keep;
}
function fillTypes(sel, blank = "—") {
  fillSelect(sel, (L().event_types || []).filter(live).map((t) => [t.code, t.name]), blank);
}
function fillSubtypes(sel, t, blank = "—") {
  const subs = subtypesFor(t);
  fillSelect(sel, subs.map((s) => [s.code, s.name]), blank);
  for (const o of sel.options) {          // the definition (an airport alert's FAA wording, #105) on hover
    const s = subs.find((x) => x.code === o.value);
    o.title = s && s.help ? s.help : "";
  }
  sel.disabled = !subs.length;           // a type with no subtypes (BRUSH, BLS...): nothing to pick
  sel.title = t && !subs.length ? `${nameOf("event_types", t)} takes no subtype` : "";
}

// New incident's subtype: a Notification's own sub-types too (Settings > Lists), "kind:CODE" (notif.py)
function newSubtypes() {
  const sel = $("#f-subtype"), t = $("#f-type").value, keep = sel.value;
  fillSubtypes(sel, t);
  if (t !== "NOTIF") return;
  const kinds = (L().notification_kinds || []).filter((k) => !k.retired && k.code !== "OTHER");
  sel.options[0].after(...kinds.map((k) => new Option(k.name, `kind:${k.code}`)));
  sel.disabled = sel.options.length < 2;
  sel.title = "";
  if ([...sel.options].some((o) => o.value === keep)) sel.value = keep;
}

function fillListSelects() {
  const sig = JSON.stringify([L().event_types, L().event_subtypes, L().dispositions, L().received_via, L().type_subtypes]);
  if (sig === cad.listSig) return;
  cad.listSig = sig;
  for (const id of ["#f-type", "#e-type", "#d-acc-type", "#u-type"]) fillTypes($(id));
  fillTypes($("#rc-type"), undefined);
  newSubtypes();
  fillSubtypes($("#e-subtype"), $("#e-type").value);
  fillSubtypes($("#d-acc-sub"), $("#d-acc-type").value);
  fillSubtypes($("#u-subtype"), $("#u-type").value);
  fillSubtypes($("#rc-subtype"), $("#rc-type").value, "Any subtype");
  const via = (L().received_via || []).filter(live).map((v) => [v.code, v.name]);
  fillSelect($("#f-via"), via, "—");
  fillSelect($("#e-via"), via, "—");
  fillSelect($("#c-disp"), (L().dispositions || []).filter(live).map((d) => [d.code, d.name]), "Disposition");
  const fr = L().full_response || "full department response";
  const label = fr.charAt(0).toUpperCase() + fr.slice(1);
  setText($("#r-full-label"), label);
  setText($("#u-full-label"), label);
}

// ---- audio ----------------------------------------------------------------------------

// One player. A play button toggles: press it again (or another one) to stop. Rows are redrawn as the state
// changes, so the playing button is found again by its URL (playBtn) and keeps its stop icon.
const player = new Audio();
const nowPlaying = { url: "", btn: null, on: false };      // on: the clip is sounding (its buttons show stop)
// Every play button wired by playBtn carries its clip (data-clip); all of them are set from the player's state at once,
// so a second button for the same clip (the aircraft popup's, a redrawn row's) never keeps a stale stop icon.
function syncPlayBtns() {
  for (const b of document.querySelectorAll("button[data-clip]")) {
    if (b.dataset.icon === "none") continue;
    Icon.play(b, nowPlaying.on && b.dataset.clip === nowPlaying.url ? "stop" : "play");
  }
}
// sizeup:playing {url}: what plays now ("" stopped): the map rings an aircraft whose transmission it is (aircraft.js, #252)
const playing = (url) => window.dispatchEvent(new CustomEvent("sizeup:playing", { detail: { url } }));
function stopPlay() {
  if (nowPlaying.btn) Icon.play(nowPlaying.btn, "play");
  const was = nowPlaying.url;
  nowPlaying.url = "";
  nowPlaying.btn = null;
  nowPlaying.on = false;
  syncPlayBtns();
  if (was) playing("");
}
player.addEventListener("ended", stopPlay);
// a clip stopped: a card held in full while it played may now be in its call's card (isNested)
window.addEventListener("sizeup:playing", (e) => {
  if (!e.detail.url && cad.state && (cad.state.incidents || []).some((p) => p.nested_in)) render();
});
// paused from outside (a media key, the live player taking the audio): the clip is no longer playing
player.addEventListener("pause", () => { if (nowPlaying.url && !player.ended && nowPlaying.on) stopPlay(); });
// A clip that failed because the sign-in ended is played again once signed in (session.js, #818), unless something
// else was played meanwhile.
let playFailed = null;
player.addEventListener("error", () => {
  playFailed = nowPlaying.url ? { url: nowPlaying.url, btn: nowPlaying.btn } : null;
  stopPlay();
});
player.sessionRetry = () => {
  const f = playFailed;
  playFailed = null;
  if (f && !nowPlaying.url) play(f.url, f.btn && f.btn.isConnected ? f.btn : null);
};
function play(url, btn = null) {
  if (!url) return;
  if (nowPlaying.url === url && !player.paused) { player.pause(); return stopPlay(); }
  if (!player.paused) player.pause();
  stopPlay();
  nowPlaying.url = url;
  nowPlaying.btn = btn;
  player.src = url;
  playing(url);
  player.play().then(() => { if (nowPlaying.url === url) { nowPlaying.on = true; syncPlayBtns(); } })
    .catch((e) => { console.warn("audio:", e); if (nowPlaying.url === url) stopPlay(); });
}
window.play = play;
// Wire a play button for url: a click toggles it; a redrawn button for what is playing shows stop.
function playBtn(b, url) {
  b.addEventListener("click", () => play(url, b));
  b.dataset.clip = url || "";
  if (url && nowPlaying.url === url && nowPlaying.on && !player.paused) { nowPlaying.btn = b; Icon.play(b, "stop"); }
  return b;
}
window.playBtn = playBtn;

// ---- connection / clock ------------------------------------------------------------------

function renderConn() {
  const pill = $("#conn");
  const age = Date.now() - cad.lastMsgAt;
  if (!cad.lastMsgAt) { pill.className = "pill warn"; setText(pill, "Connecting"); pill.title = "Connecting"; }
  else if (age > LOST_AFTER_MS) { pill.className = "pill err"; setText(pill, "No updates"); pill.title = "No updates"; }
  else if (cad.live && cad.live.mode() === "polling") {
    pill.className = "pill ok"; setText(pill, "Polling");
    pill.title = "Stream blocked on this network: polling every 2 s";
  } else { pill.className = "pill ok"; setText(pill, "Live"); pill.title = "Live"; }   // (its words when folded to a dot)
  document.body.classList.toggle("stale", !!cad.lastMsgAt && age > LOST_AFTER_MS);
}
function renderClock() {              // the same clock on the console and the board: date, local time, Zulu
  const d = new Date(serverNow() * 1000);
  setText($("#clock-date"), fmt("day").format(d));
  setText($("#clock-local"), fmt("hms").format(d));
  setText($("#clock-z"), `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}Z`);
}

// ---- views: Overview / Incident / Radio (Settings: settings.js) ---------------------------------------
// The Incident tab (#216: it was "Dispatch") keeps its id (#dispatch-open) and its key ("dispatch": viewTab,
// body[data-view]); it never had a URL of its own, so there is no #dispatch to keep.

function leaveView() {               // an incident or the form opens: out of Radio and Settings
  if (location.hash) history.pushState(null, "", location.pathname);
  if (cad.radio || cad.search || cad.pinfo || cad.intelv || !$("#settings").hidden || !$("#styleguide").hidden) window.dispatchEvent(new HashChangeEvent("hashchange"));
}
function route() {                    // #radio?filters: the Radio view; #search?filters: Search; anything else: the console's own
  // #peek/<id>: a past call read-only over whatever is on screen (addr-history.js; History here's ⌘-click), the board too
  const peek = /^#peek\/(\d{1,9})$/.exec(location.hash);
  if (peek) {
    if (window.AddrHistory) AddrHistory.peek(Number(peek[1]));
    return;
  }
  // #prealert/<kind>/<id>: a pre-alert's More info (prealert-info.js)
  const pinfo = !BOARD && location.hash.startsWith("#prealert/");
  if (pinfo !== cad.pinfo || pinfo) {
    cad.pinfo = pinfo;
    show($("#prealert-view"), pinfo);
    if (window.PrealertInfo) { if (pinfo) PrealertInfo.open(location.hash.slice("#prealert/".length)); else PrealertInfo.close(); }
    if (cad.state) render();
  }
  // #intel?filters: every radio intel event (intel-page.js)
  const intelv = !BOARD && /^#intel(\?|$)/.test(location.hash);
  if (intelv !== cad.intelv || intelv) {
    cad.intelv = intelv;
    show($("#intel-view"), intelv);
    if (window.IntelPage) { if (intelv) IntelPage.open(location.hash.slice("#intel".length).replace(/^\?/, "")); else IntelPage.close(); }
    if (cad.state) render();
  }
  const search = !BOARD && location.hash.startsWith("#search");
  if (search !== cad.search || search) {
    cad.search = search;
    show($("#search-view"), search);
    if (window.SearchView) { if (search) SearchView.open(location.hash.slice("#search".length).replace(/^\?/, "")); else SearchView.close(); }
    if (cad.state && !location.hash.startsWith("#radio")) render();
  }
  const radio = !BOARD && location.hash.startsWith("#radio");
  const q = radio ? location.hash.slice("#radio".length).replace(/^\?/, "") : "";
  if (radio !== cad.radio || radio) {
    cad.radio = radio;
    show($("#radio-view"), radio);
    if (window.RadioView) { if (radio) RadioView.open(q); else RadioView.close(); }
    if (cad.state) render();
    if (radio && window.innerWidth <= 1100) $("#detail").scrollIntoView({ block: "start" });   // stacked: under the queue
  }
}
function viewTab() {                 // the view on screen: overview | dispatch (the Incident tab) | radio | settings
  const settings = !$("#settings").hidden || !$("#styleguide").hidden;
  return settings ? "settings" : cad.radio ? "radio" : cad.search ? "search" : cad.intelv ? "intel" : cad.pinfo ? "prealert"
    : cad.mode === "none" ? "overview" : "dispatch";
}
function renderTabs() {
  const tab = viewTab();
  // body[data-view]: Dispatch drops the 60 Control feed and shows the rigs big (#205); the board has no tabs
  if (!BOARD && document.body.dataset.view !== tab) document.body.dataset.view = tab;
  for (const [id, k] of [["#overview-open", "overview"], ["#dispatch-open", "dispatch"], ["#radio-open", "radio"], ["#search-open", "search"], ["#intel-open", "intel"], ["#settings-open", "settings"]]) {
    const b = $(id);
    b.classList.toggle("on", tab === k);
    if (tab === k) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  }
}
function openDispatch() {             // the Incident tab: the incident last open, else the oldest working one
  leaveView();
  if (cad.mode === "new" || (cad.mode === "view" && selected())) return render();
  const order = { queued: 0, active: 1, pending: 2 };
  const next = incidents().filter((i) => i.status in order).sort((a, b) => (order[a.status] - order[b.status]) || (a.created_at - b.created_at))[0];
  if (next) return selectIncident(next.id);
  cad.mode = "idle";
  cad.sel = null;
  render();
}
function tick() {
  renderClock();
  renderConn();
  const now = serverNow();
  for (const n of document.querySelectorAll("[data-since]")) sinceText(n, now);
  if (window.Reminders) Reminders.tick();          // what has been left too long (reminders.js): touched only on a change
}

// ---- incidents: queue --------------------------------------------------------------------

function incidents() {
  return (cad.state && cad.state.incidents) || [];
}
function selected() {
  return incidents().find((i) => i.id === cad.sel) || cad.extra.get(cad.sel) || null;
}
function openAssignments(inc) {
  return (inc.assignments || []).filter((a) => !a.cleared_at);
}
function isOpen(inc) {
  return ["queued", "pending", "active"].includes(inc.status);
}
function incTitle(inc) {
  return inc.number || (inc.status === "queued" ? (inc.source === "CAD feed" ? (inc.feed && inc.feed.label) || "CAD feed"
    : inc.source === "60 Control radio" ? "Alert" : "Page") : "—");      // #369: an alert level declared on the radio
}
// An open call's summary (state.overview, sizeup/cad/mapview.py overview): its units, the newest transmission and
// note, the channels its traffic comes over; null for a closed one.
function callSummary(id) {
  return ((cad.state && cad.state.overview) || []).find((o) => o.id === id) || null;
}
// Who is talking now on a call (a summary): one of its rigs, or on its channel. The queue and the wall board's cards.
function callLive(o) {
  if (!o) return [];
  const names = new Set(o.units.map((u) => u.name));
  return ((cad.state && cad.state.talking) || []).filter((e) => !e.ended && (
    (e.rig && e.rig.split(/,\s*/).some((r) => names.has(r))) || (!e.rig && o.channels.includes(e.channel))));
}
const txNow = (name) => { const t = window.Radio && Radio.talkingFor(name); return !!t && !t.ended; };

// The scope chip's hover (#370): "Paged: full department (Port Chester FD)", then where it came from ("From page",
// " · feed: units" when the county feed disagreed: the page stands)
const scopeTip = (sc) => `${sc.paged}\nFrom ${sc.source === "feed" ? "feed" : "page"}${sc.feed ? ` · feed: ${sc.feed}` : ""}`;
function queueItem() {
  const li = el("li", "qi item");
  li.tabIndex = 0;
  li.addEventListener("click", () => selectIncident(Number(li.dataset.key)));
  li.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target === li) selectIncident(Number(li.dataset.key)); });
  return li;
}
// A non-emergency call among the others (queue, wall board): marked, otherwise a call like any.
function nonEmergencyChip() {
  const c = el("span", "chip non-em", "Non-emergency");
  c.title = "A call: run card and dispatch as any. Phone alerts never critical";
  return c;
}
// The queue's card is the one list of calls on the console (#217: the Overview's own cards went; the wall board, with
// no queue, keeps them). From them: who is talking on the call now (the card lit, a TX line, the rig's chip ringed) and,
// on the Overview, its newest transmission and note (.q-last).
function fillQueueItem(li, inc) {
  const o = isOpen(inc) ? callSummary(inc.id) : null, live = callLive(o);
  li.className = `qi item ${inc.status}` + (inc.notice ? " nonemerg" : "") + (inc.id === cad.sel ? " sel" : "") + (live.length ? " live" : "")
    + (worseNew(inc) ? " worse" : "");
  if (isOpen(inc)) { li.dataset.remInc = String(inc.id); li.dataset.remChip = ""; li.dataset.remSlot = ".qtl"; }   // reminders.js
  else { delete li.dataset.remInc; delete li.dataset.remChip; delete li.dataset.rem; }
  if (inc.id === cad.sel) li.setAttribute("aria-current", "true"); else li.removeAttribute("aria-current");
  // The top row: the number and the time, the time at the end. The type on its own line under them, the card's
  // width, wrapping as text does, the town's chip after it on that line (#231: all four on one row squeezed the type
  // to a word a line, drew the chip over it and pushed the time past the card's edge).
  const head = el("div", "qh");
  const right = el("span", "qe");
  if (isOpen(inc)) since(right, inc.created_at);
  else right.textContent = fmtTime(inc.closed_at);
  head.append(el("b", "qn", incTitle(inc)), right);
  const type = el("div", "qtl");
  const t = el("span", "qt", typeText(inc) || "No type");
  if (inc.type) t.style.setProperty("--c", typeColor(inc.type) || "#9AA3AD");
  else t.classList.add("warn");
  type.append(t);
  if (!inc.emergency && !inc.notice) type.append(nonEmergencyChip());
  if (inc.joint_call) type.append(el("span", "chip joint", inc.joint_call));
  if (inc.scope) {                    // full department or specific units (#370)
    const sc = el("span", "chip scope", inc.scope.short);
    sc.title = scopeTip(inc.scope);
    type.append(sc);
  }
  const addr = el("div", "qa" + (inc.address ? "" : " dim"), locText(inc) || "No location");
  if (inc.location_qualifier) addr.title = qualTitle(inc.location_qualifier, addrUnit(inc));
  li.replaceChildren(head, type, addr);
  if (inc.worse && isOpen(inc)) li.append(el("div", "qs q-worse", worseText(inc.worse)));   // it turned worse
  li.append(...joinedRows(inc));                            // pages now on this call: how likely (#1707), and apart
  const ap = airportLine(inc);
  if (ap) li.append(el("div", "qs ap-line", ap));       // the tower's facts on an airport event (#105)
  const rl = globalThis.Responding && Responding.line(inc);   // who is coming, counted (responders.js)
  if (rl) li.append(rl);
  const nl = globalThis.Notif && Notif.line(inc);           // a notification's hydrants OOS (notif.js)
  if (nl) li.append(nl);
  const ask = globalThis.DispatchMode && isOpen(inc) && DispatchMode.closeRow(inc, autoDeps());   // County in service: close? (#311)
  if (ask) li.append(ask);
  const rel = globalThis.DispatchMode && isOpen(inc) && DispatchMode.releaseRow(inc, autoDeps());   // Mutual aid returned: release?
  if (rel) li.append(rel);
  if (globalThis.DispatchMode && isOpen(inc)) li.append(...DispatchMode.askRows(inc, autoDeps()));   // E61 responding?
  for (const p of nestedPages(inc.id)) li.append(nestedRow(p));   // a page that may be this call's second copy: "Same call?"
  if (inc.status === "queued") {
    if (inc.county_closed) li.append(el("div", "qs warn", `County closed ${fmtTime(inc.county_closed)}`));
    if (inc.type_note) li.append(el("div", "qs warn", inc.type_note));
    if (unconfirmed(inc)) li.append(el("div", "qs warn", "Location unconfirmed: pick it on the event"));   // (#176; #278: an instruction, on screen)
    if (otherHeard(inc).length) li.append(el("div", "qs warn", `Also heard: ${otherHeard(inc).map((a) => a.label).join(" · ")}`));
    const mo = inc.merge_offer;          // the CAD feed's event this page may be (sizeup/cad/pagematch.py): one tap
    if (mo && !BOARD && canDo("dispatch")) li.append(mergeRow(inc, "qs q-merge"));
    else li.append(el("div", "qs dim", mo ? offerText(mo) : "Accept or Dismiss"));
    li.append(...ratingRows(inc, "qs q-rate"));
  } else if (!inc.emergency && isOpen(inc)) {
    const u = untilInfo(inc);
    if (u && !(inc.notice && inc.notice_info)) li.append(Object.assign(el("div", u.warn ? "qs warn" : "qs dim", `Until ${u.text}`), { title: u.tip }));
  } else if (!isOpen(inc)) {
    const foot = el("div", "qs dim closed-foot");
    foot.append(el("span", "", inc.status === "dismissed" ? "Dismissed" : nameOf("dispositions", inc.disposition) || "Closed"));
    if (!BOARD && canDo("dispatch")) {      // the closed row's "⋯": Reopen (#89)
      foot.append(el("span", "spacer"), UI.menu.button(`Actions: ${incTitle(inc)}`, () => closedMenuItems(inc), { key: `inc-closed:${inc.id}` }));
    }
    li.append(foot);
  }
  if (inc.status !== "queued") li.append(...ratingRows(inc, "qs q-rate"));
  if (inc.apart && offersApart(inc)) li.append(apartRow(inc, "qs q-merge"));
  const on = openAssignments(inc);
  if (on.length) {
    const chips = el("div", "chips");
    for (const a of on) {
      const c = lighter(statusChip(a.status, `${a.name} ${a.status}`), a);
      if (txNow(a.name)) c.classList.add("talking");
      c.dataset.remUnit = a.name;                    // flashes with its reminder (reminders.js)
      chips.append(c);
    }
    li.append(chips);
  }
  if (live.length) li.append(el("div", "qs q-live", `TX ${live.map((e) => `${Radio.who(e) || "Radio"} ${chName(e)}`).join(", ")}`));
  if (o && o.radio) {
    const r = el("div", "qs q-last");
    const who = o.radio.rig || o.radio.talker || (o.radio.dispatcher ? "60 Control" : "radio");
    r.append(el("span", "t", fmtTime(o.radio.start)), el("b", "", who), el("span", "dim", ` ${chName(o.radio)}`),
             o.radio.text ? el("span", "q", ` “${o.radio.text}”`) : el("span", "dim", " —"));
    r.title = r.textContent;
    li.append(r);
  }
  if (o && o.note) {
    const n = el("div", "qs q-last");
    n.append(el("span", "t", fmtTime(o.note.at)), el("span", "k", o.note.kind === "note" ? "note" : o.note.kind), el("span", "", o.note.text));
    n.title = o.note.text;
    li.append(n);
  }
}
// The phone pre-alert (prealert.js, sizeup/prealert.py): Tapout heard the HQ phone ring.
function renderPrealert() {
  const pa = cad.state && cad.state.prealert;
  const deps = { api, operator, time: (t) => fmtTime(t, true), readonly: BOARD };
  PreAlert.column($(BOARD ? "#b-prealert" : "#q-prealert"), BOARD ? null : $("#tapout"), pa, deps);
  PreAlert.badge($("#prealert"), pa);
  PreAlert.notify(pa);
  show($("#csv-prealerts"), !!pa);
  // incident sources (incoming.js, #297): the acting primary, and possible incoming (radio pre-alerts, held reports)
  const src = cad.state && cad.state.sources;
  if (window.Incoming) {
    Incoming.pill($("#src-pill"), src);
    Incoming.column($(BOARD ? "#b-incoming" : "#q-incoming"), src, deps);
    Incoming.notify(src);
  }
  if (window.DispatchMode && !BOARD) DispatchMode.header($("#dmode"), cad.state && cad.state.dispatch_mode, autoDeps());
  if (window.DispatchMode && BOARD) DispatchMode.pill($("#dmode-pill"), cad.state && cad.state.dispatch_mode);   // the wall board
  // airport pre-alerts (airport-alerts.js, #233): HPN ATC; accept makes a pending event (never a dispatch)
  const aa = cad.state && cad.state.airport_alerts;
  if (window.AirportAlerts) {
    AirportAlerts.column($(BOARD ? "#b-airport" : "#q-airport"), aa, { ...deps, readonly: BOARD || !canDo("dispatch"), more: !BOARD, select: selectIncident, alarms: cad.state && cad.state.alarms, now: serverNow });
    AirportAlerts.notify(aa);
  }
  show($("#csv-airport-alerts"), !!aa);
  // radio pre-alerts (intel.js, sizeup/intel #411): signed-in viewers only (the state carries none otherwise)
  if (window.IntelCard && !BOARD) IntelCard.column($("#q-intel"), cad.state && cad.state.intel, { ...deps, readonly: false, more: true });
  const intelOk = !BOARD && !!(cad.state && cad.state.intel);       // the Intel page: whoever the state gives intel to
  show($("#intel-open"), intelOk);
  show($("#q-intel-all"), intelOk);
}
// The pages shown inside a county call's card (sizeup/cad/pagenest.py): a page whose address nothing proves is that
// call, and nothing says is another. Its own card is in the state as ever (its audio, its text, "Merge into #N"); the
// queue leaves it out and the call's card carries it: what it heard, its audio, Merge or Separate.
function nestedPages(id) {
  return incidents().filter((p) => isNested(p) && p.nested_in.into === id).sort((a, b) => a.created_at - b.created_at);
}
// Nothing is taken into a row under a dispatcher: a page's full card open on this screen, or whose audio is playing,
// stays a full card here until they leave it (cad.fullSeen: the cards this screen has shown in full).
function isNested(p) {
  return !!p.nested_in && !(cad.fullSeen && cad.fullSeen.has(p.id) && inUse(p));
}
function inUse(p) {
  return (cad.mode === "view" && cad.sel === p.id)
    || (!!nowPlaying.url && (p.radio || []).some((t) => [clipUrl(t, false), clipUrl(t, true)].includes(nowPlaying.url)));
}
// the page's words as heard (its card's "60 Control page 14:31: ..." remarks)
function heardWords(p) {
  return String(p.remarks || "").split("\n").filter((x) => x.startsWith("60 Control page "))
    .map((x) => x.replace(/^60 Control page \d\d:\d\d: /, "")).join(" / ");
}
function nestedSig(id) {
  return nestedPages(id).map((p) => [p.id, p.address, p.type, p.subtype, p.nested_in.why, p.nested_in.ref, heardWords(p),
    (p.radio || []).filter((t) => t.why === "page").map((t) => [t.id, t.has_audio, t.voice_at])]);
}
function nestedRow(p, cls = "") {
  const n = p.nested_in, row = el("div", `qs q-nest ${cls}`.trim());
  row.dataset.remInc = String(p.id); row.dataset.remChip = ""; row.dataset.remSlot = ".qn-h";   // "Page not accepted" (reminders.js)
  row.setAttribute("role", "group");
  row.setAttribute("aria-label", `Same call? ${locText(p) || "No location"}`);
  row.addEventListener("click", (e) => e.stopPropagation());
  const head = el("div", "qn-h");
  head.append(el("b", "", "Same call?"), el("span", "qn-t", typeText(p) || "No type"));
  const heard = el("button", "qn-a", locText(p) || "No location");
  heard.type = "button";
  heard.title = `${incTitle(p)}: open the page\n${n.why || ""}`;
  heard.addEventListener("click", (e) => { e.stopPropagation(); selectIncident(p.id); });
  const acts = el("div", "qn-b");
  const pg = (p.radio || []).filter((t) => t.why === "page").sort((a, b) => a.start - b.start)[0];
  if (pg) {                                        // the page's audio, as on its own card (from where the voice starts)
    const b = Icon.play(el("button", "play"));
    b.type = "button";
    b.disabled = pg.has_audio === false;
    b.title = pg.has_audio === false ? "Audio expired" : `Play the page (${fmtTime(pg.start, true)})`;
    playBtn(b, clipUrl(pg, false));
    acts.append(b);
  }
  if (!BOARD && canDo("dispatch")) {
    const go = (b, run) => b.addEventListener("click", (e) => { e.stopPropagation(); b.disabled = true; run().finally(() => { b.disabled = false; }); });
    const m = el("button", "sm primary", "Merge");
    m.type = "button";
    m.title = `Merge into ${n.ref}${n.address ? `: ${n.address}` : ""}`;
    go(m, () => mergeIncident(p.id, { into: n.into, nested: true }));
    const x = el("button", "sm", "Separate");
    x.type = "button";
    x.title = "Another call: its own card";
    go(x, () => separateIncident(p.id));
    acts.append(m, x);
  }
  row.append(head, heard);
  const said = heardWords(p);                       // what the page said, always: two lines; a tap (or the hover) all of it
  if (said) {
    const w = el("button", "qn-w", said);
    w.type = "button";
    w.title = said;
    const open = (cad.wordsOpen ||= new Set());
    w.classList.toggle("all", open.has(p.id));
    w.setAttribute("aria-expanded", String(open.has(p.id)));
    w.addEventListener("click", (e) => {
      e.stopPropagation();
      if (!open.delete(p.id)) open.add(p.id);
      w.classList.toggle("all", open.has(p.id));
      w.setAttribute("aria-expanded", String(open.has(p.id)));
    });
    row.append(w);
  }
  row.append(acts);
  return row;
}
// A nested page kept as its own call (POST separate): its own card from then on, remembered.
async function separateIncident(iid) {
  try {
    await api("POST", `/api/cad/incident/${iid}/separate`, { operator: operator() });
    UI.toast("Kept as its own call");
  } catch (e) {
    UI.toast(e.message, "err");
  }
}
// The attention mark on a call that just turned worse (cad/worse.py), until it is opened or WORSE_MARK_S passes.
const WORSE_MARK_S = 300;
const worseText = (w) => (/^Up(grade|date)\b/.test(w.label) ? w.label : `Now: ${w.label}`);
// A page put on this call by itself as its upgrade (#1650): one tap takes it apart (the merge's undo).
// How likely a page is a call's (#1707, laterpage.rate): "#26-000001 · likely · same address, L31 is on it". The
// level and the reasons are the hub's; they join nothing.
const ratedText = (who, r) => [who, r.level, r.reasons.join(", ")].join(" · ");
function ratedLine(text, hover) {
  const s = el("span", "", text);
  s.title = hover;
  return s;
}
// A page's own card: the best open calls, each with the same Merge as "Merge into #N" where that may be done.
function ratingRows(inc, cls) {
  return (inc.rating || []).map((r) => {
    const row = el("div", cls);
    row.append(ratedLine(ratedText(r.ref, r), "How likely this page is that call's, by fixed rules. Nothing is joined by this."));
    const offered = inc.merge_offer && inc.merge_offer.into === r.into;       // its button is on that row
    if (r.merge && !offered && !BOARD && canDo("dispatch")) {
      const b = el("button", "sm", "Merge");
      b.type = "button";
      b.title = `Merge this page into ${r.ref}`;
      b.addEventListener("click", (e) => { e.stopPropagation(); b.disabled = true; mergeIncident(inc.id, { into: r.into }).finally(() => { b.disabled = false; }); });
      row.append(" ", b);
    }
    return row;
  });
}
// A call pages are on: each page's line, the one put there by itself with its way apart beside it.
function joinedRows(inc) {
  const rated = [...(inc.page_ratings || [])];
  const line = (p) => ratedLine(ratedText(`Page ${p.at}`, p), "How likely that page is this call's, by fixed rules.");
  const rows = ((!BOARD && canDo("dispatch") && inc.upgraded_by) || []).map((u) => {
    const row = upgradeRow(u), i = rated.findIndex((p) => p.card === u.card);
    if (i >= 0) row.prepend(line(rated.splice(i, 1)[0]), " ");
    return row;
  });
  for (const p of rated) {
    const row = el("div", "qs q-rate");
    row.append(line(p));
    rows.push(row);
  }
  return rows;
}
function upgradeRow(u) {
  const row = el("div", "qs q-merge"), b = el("button", "sm", "Separate page");
  b.type = "button";
  b.title = "Another call: the upgrade page back on its own card";
  b.addEventListener("click", (e) => { e.stopPropagation(); b.disabled = true; mergeIncident(u.card, { undo: true }).finally(() => { b.disabled = false; }); });
  row.append(b);
  return row;
}
const worseNew = (inc) => !!inc.worse && isOpen(inc) && inc.id !== cad.sel && serverNow() - inc.worse.at < WORSE_MARK_S;
function queueExtra(i) {              // what the queue card shows from the call's summary (#217), for its signature
  const o = isOpen(i) ? callSummary(i.id) : null;
  const ask = i.auto && i.auto.close_pending ? i.auto.close_pending.id : null;    // County in service: close? (#311)
  const rel = i.auto && i.auto.release_pending ? i.auto.release_pending.units.join() : null;
  const said = ((i.auto && i.auto.responding_asks) || []).map((q) => q.id).join();   // "E61 responding?"
  return o ? [o.radio, o.note, callLive(o).map((e) => [e.key, e.rig, e.channel, e.alias]), ask, rel, said] : [ask, rel, said];
}
function renderQueue() {
  const all = incidents().filter((i) => !isNested(i));       // a nested page is in its call's card (nestedRow)
  const full = (cad.fullSeen ||= new Set());
  for (const i of incidents()) if (i.status === "queued" && !isNested(i)) full.add(i.id); else full.delete(i.id);
  const byAge = (a, b) => a.created_at - b.created_at;        // oldest first
  const sig = (i) => JSON.stringify([i.nested_in && i.nested_in.into, i.status, i.number, i.type, i.subtype, i.address, i.unit, i.location_qualifier, i.id === cad.sel, i.emergency, i.notice,
    i.until_at, i.county_closed, untilInfo(i)?.text, i.notice_info && i.notice_info.title, i.disposition, i.type_note, unconfirmed(i), otherHeard(i).map((a) => a.label), i.joint_call, openAssignments(i).map((a) => [a.name, a.status, txNow(a.name), a.assumed]),
    i.closed_at, cad.listSig.length, canDo("dispatch"), airportLine(i), i.scope && [i.scope.short, i.scope.label, i.scope.source, i.scope.feed],
    i.merge_offer && [i.merge_offer.into, i.merge_offer.ref, i.merge_offer.why], i.merged_into && i.merged_into.into,
    i.apart && [i.apart.into, i.apart.ref], i.upgraded_by && i.upgraded_by.map((u) => u.card), i.merge_offer && i.merge_offer.closed,
    i.rating, i.page_ratings, nestedSig(i.id), i.worse && [i.worse.at, i.worse.label], worseNew(i), globalThis.Notif ? Notif.sig(i) : "", globalThis.Responding ? Responding.sig(i.id) : "", queueExtra(i)]);
  const opts = { key: (i) => String(i.id), sig, make: queueItem, fill: fillQueueItem };
  syncList($("#q-queued"), all.filter((i) => i.status === "queued").sort(byAge), { ...opts, empty: "None" });
  syncList($("#q-pending"), all.filter((i) => i.status === "pending" && !i.notice).sort(byAge),
    { ...opts, empty: "None" });
  syncList($("#q-active"), all.filter((i) => i.status === "active" && !i.notice), { ...opts, empty: "None" });
  renderNotices(all.filter(openNotice).sort(byAge), opts);
  // Closed 24h: folded to start, the count in its header; a click unfolds it (#89). Its hours from the hub.
  const closed = all.filter((i) => i.status === "closed" || i.status === "dismissed");
  const sec = $("#q-closed-sec"), tog = $("#q-closed-toggle"), box = $("#q-closed");
  const hrs = (cad.state && cad.state.closed_hours) || 24;
  setText(tog.querySelector(".h2"), `Closed ${hrs}h`);
  if (tog.title !== `Closed in the last ${hrs} hours`) tog.title = `Closed in the last ${hrs} hours`;
  sec.classList.toggle("open", cad.closedOpen);
  tog.setAttribute("aria-expanded", String(cad.closedOpen));
  setText($("#q-closed-n"), closed.length ? `· ${closed.length}` : "");
  show(box, cad.closedOpen);
  syncList(box, closed, { ...opts, empty: "None" });
}
// The Closed 24h fold, remembered per browser (localStorage, like the operator name): "1" open, else folded.
function closedFold(open) {
  if (open === undefined) return store("sizeup.cad.closedOpen") === "1";
  cad.closedOpen = open;
  store("sizeup.cad.closedOpen", open ? "1" : "0");
  renderQueue();
}
// Notices (#1349): the events the hub marks `notice`, never worked out here from the type. Who has acknowledged each
// comes in the state (notice_acks), which a hub that keeps none leaves out.
const openNotice = (i) => i.notice === true && (i.status === "pending" || i.status === "active");
const noticeAcks = (id) => ((cad.state && cad.state.notice_acks) || {})[String(id)] || [];
// May this screen acknowledge: a signed-in, active person on a console, on a hub that keeps acknowledgements.
const mayAck = () => !BOARD && !!(cad.who && cad.who.person) && !!(cad.state && cad.state.notice_acks) && canDo("active");
// Not yet acknowledged by whoever is signed in here. Nobody signed in, a deactivated account: never "new" (no button).
const newNotice = (i) => mayAck() && !noticeAcks(i.id).some((a) => a.person === cad.who.person);
// Something on it wants a person (a page that may be this call, "County in service: close?", units on it, someone
// talking on it, a reminder due): never folded.
const noticeAsks = (i) => !!(i.notice_info && i.notice_info.ask) || nestedPages(i.id).length > 0 || !!(i.auto && i.auto.close_pending) || openAssignments(i).length > 0
  || callLive(callSummary(i.id)).length > 0 || !!(window.Reminders && Reminders.dueNow(serverNow()).has(`i:${i.id}`));
// Who has seen what can't be told (the hub couldn't read it: notice_acks null; or this page never learnt who it is):
// nothing is folded away unseen. A hub that keeps none leaves notice_acks out, and folds them all.
const acksUnknown = () => !BOARD && (!!cad.whoFailed || !!(cad.state && cad.state.notice_acks === null));
function renderNotices(all, opts) {
  const unknown = acksUnknown();
  const full = all.filter((i) => unknown || newNotice(i) || noticeAsks(i)), folded = all.filter((i) => !full.includes(i));
  const fresh = $("#q-notice-new"), box = $("#q-notices"), tog = $("#q-notice-toggle");
  const at = document.activeElement, pressed = !!at && at.classList.contains("q-ack") && fresh.contains(at);
  const was = pressed ? Number(at.closest("li").dataset.key) : 0;
  show($("#q-notice-sec"), all.length > 0);
  show(fresh, full.length > 0);
  syncList(fresh, full, { ...opts, sig: (i) => opts.sig(i) + newNotice(i), fill: fillNewNotice, empty: "" });
  const open = cad.noticesOpen && folded.length > 0;
  $("#q-notice-sec").classList.toggle("open", open);
  tog.disabled = !folded.length;
  tog.setAttribute("aria-expanded", String(open));
  // Beside a row shown in full the number isn't the total: what was folded by this person's own acknowledgement says so.
  const acked = full.length > 0 && mayAck();
  // Hydrants waiting to be marked don't disappear with their card: the head says so (the card's own count, notif.js).
  const todo = folded.reduce((n, i) => n + (globalThis.Notif ? Notif.toApply(i) : 0), 0);
  tog.title = !folded.length ? "" : todo ? "Open the notice to apply" : acked ? "Acknowledged, still open" : "Open notices";
  setText($("#q-notice-n"), !folded.length ? "" : [`· ${folded.length}${acked ? " acknowledged" : ""}`,
    ...(todo ? [`· ${Notif.toApplyText(todo)}`] : [])].join(" "));
  show(box, open);
  syncList(box, folded, { ...opts, empty: "" });
  if (pressed && document.activeElement !== at) refocusNotice(was);
}
// The keyboard's focus was on a notice's Acknowledge and the row was drawn again: on the same button if it still has
// one, else on its row; one that is a call now, on its row among the calls; on the fold's line only once this person
// has acknowledged it.
function refocusNotice(iid) {
  const row = document.querySelector(`#q-notice-new > li[data-key="${iid}"]`);
  const to = row ? row.querySelector(".q-ack") || row : null;
  if (to) return to.focus();
  const inc = incidents().find((i) => i.id === iid);
  if (inc && !inc.notice) return focusCallRow(iid);
  if (noticeAcks(iid).some((a) => a.person === (cad.who && cad.who.person))) $("#q-notice-toggle").focus();
}
function focusCallRow(iid) {
  const row = document.querySelector(["queued", "pending", "active"].map((q) => `#q-${q} > li[data-key="${iid}"]`).join(", "));
  if (row) row.focus();
}
function fillNewNotice(li, inc) {
  fillQueueItem(li, inc);
  if (newNotice(inc)) li.append(ackButton(inc, "wide q-ack"));
}
function ackButton(inc, cls) {
  const iid = inc.id, b = el("button", cls, "Acknowledge");
  b.type = "button";
  b.setAttribute("aria-label", `Acknowledge ${incTitle(inc)}`);
  b.title = "Seen: folds it for you, here and on your phone. Nobody is counted as responding";
  b.addEventListener("click", (e) => { e.stopPropagation(); acknowledgeNotice(iid, b); });
  return b;
}
async function acknowledgeNotice(iid, b) {      // (not disabled while it goes: that would drop the keyboard's focus)
  if (b.getAttribute("aria-busy")) return;
  b.setAttribute("aria-busy", "true");
  try {
    await api("POST", `/api/cad/notice/${iid}/acknowledge`, {});
  } catch (e) {
    UI.toast(e.message, "err");
  }
  b.removeAttribute("aria-busy");
}
// The fold, remembered per browser like Closed 24h: "1" open, else folded.
function noticeFold(open) {
  if (open === undefined) return store("sizeup.cad.noticesOpen") === "1";
  cad.noticesOpen = open;
  store("sizeup.cad.noticesOpen", open ? "1" : "0");
  renderQueue();
}
// A notice's card: who has acknowledged it, and when, with the button until this person has. Only for one the state
// carries (an older one: not asked); "None" only while it is open.
function noticeCard(inc) {
  const box = $("#d-acks");
  const at = document.activeElement, pressed = !!at && at.classList.contains("q-ack") && box.contains(at);
  const on = inc.notice === true && !!(cad.state && cad.state.notice_acks) && incidents().some((i) => i.id === inc.id)
    && (openNotice(inc) || noticeAcks(inc.id).length > 0);
  show(box, on);
  if (!on) {
    box._sig = "";
    if (pressed) { box.replaceChildren(); focusCallRow(inc.id); }     // it is a call now: on to its row
    return;
  }
  const acks = noticeAcks(inc.id), mine = openNotice(inc) && newNotice(inc);
  const sig = JSON.stringify([inc.id, mine, incTitle(inc), acks, acks.map((a) => fmtTime(a.at))]);
  if (box._sig === sig) return;
  box._sig = sig;
  const who = acks.map((a) => {
    const n = el("span", "d-ack");
    n.append(...Who.spaced(Who.nodes(a, { tag: "b", callsign: false })), ` ${fmtTime(a.at)}`);
    n.title = Who.hover(a).join("\n");
    return n;
  });
  box.replaceChildren(el("span", "dim", "Acknowledged"), ...(who.length ? who : [el("span", "dim", "None")]),
    ...(mine ? [ackButton(inc, "sm q-ack")] : []));
  if (pressed) (box.querySelector(".q-ack") || $("#d-edit")).focus();    // by keyboard: kept, or on once it went
}
// The closed row's "⋯" (the queue, Records): Reopen (#89)
function closedMenuItems(inc) {
  const m = inc.merged_into;           // a page merged into the feed's event by a person: undone here
  return [...(m ? [{ label: "Undo merge", hint: `out of ${m.ref}`, run: () => mergeIncident(inc.id, { undo: true }) }] : []),
    { label: "Reopen", hint: inc.status === "dismissed" ? "to 60 Control" : "", run: () => reopenIncident(inc.id) }];
}
// A page's own card merged into the CAD feed's event it is (POST merge; the card's "Merge into #N"), or undone.
async function mergeIncident(iid, body) {
  try {
    await api("POST", `/api/cad/incident/${iid}/merge`, { operator: operator(), ...body });
    UI.toast(body.undo ? "Merge undone: back in the queue" : "Merged");
  } catch (e) {
    UI.toast(e.message, "err");
  }
}
const offerText = (mo) => (mo.closed ? `${mo.ref} closed ${fmtTime(mo.closed)}. ${mo.upgrade ? "Upgrade of it?" : "Same call?"}`
  : mo.upgrade ? `Upgrade of ${mo.ref}?` : `Same call as ${mo.ref}?`);
// "Same call as #N?  [Merge into #N]": the evidence in the hover (concise on screen).
function mergeRow(inc, cls) {
  const mo = inc.merge_offer, row = el("div", cls);
  const b = el("button", "sm primary", mo.upgrade || mo.closed ? `Add to ${mo.ref}` : `Merge into ${mo.ref}`);
  b.type = "button";
  b.title = `${mo.address ? `${mo.ref}: ${mo.address}\n` : ""}${mo.why || ""}`;
  b.addEventListener("click", (e) => { e.stopPropagation(); b.disabled = true; mergeIncident(inc.id, { into: mo.into, ...(inc.nested_in ? { nested: true } : {}) }).finally(() => { b.disabled = false; }); });
  row.append(el("span", "", offerText(mo)), " ", b);
  if (inc.nested_in && inc.nested_in.into === mo.into) row.append(" ", separateButton(inc, "Another call: its own card"));   // shown inside that call's card: or another call
  else if (apartBeside(inc)) row.append(" ", separateButton(inc, apartTip(inc)));
  return row;
}
function separateButton(inc, tip) {
  const x = el("button", "sm", "Separate");
  x.type = "button";
  x.title = tip;
  x.addEventListener("click", (e) => { e.stopPropagation(); x.disabled = true; separateIncident(inc.id).finally(() => { x.disabled = false; }); });
  return x;
}
// A page taken back out of a call's card, undecided (incident.apart): "two calls" can still be said, also once
// accepted. A queued card with a "Merge into" that same call has the button beside it (mergeRow); otherwise it is on
// its own, never beside another call's Merge.
const apartTip = (inc) => `Two calls: keep apart from ${inc.apart.ref}`;
const apartBeside = (inc) => !!inc.apart && !!inc.merge_offer && inc.merge_offer.into === inc.apart.into;
function offersApart(inc) {
  return !!inc.apart && !(inc.status === "queued" && apartBeside(inc)) && !BOARD && canDo("dispatch");
}
function apartRow(inc, cls) {
  const row = el("div", cls);
  row.append(separateButton(inc, apartTip(inc)));
  return row;
}
// A closed event back on the boards (POST reopen): Pending, no unit on it (one put on: Active); a dismissed
// page back to 60 Control. The disposition goes into the chronology; the dispatcher adds units again.
async function reopenIncident(iid) {
  try {
    const inc = await api("POST", `/api/cad/incident/${iid}/reopen`, { operator: operator() });
    cad.extra.delete(iid);                 // open again: the live state carries it from here
    UI.toast(`${incTitle(inc)} reopened: ${eventStatus(inc).name || inc.status}`);
  } catch (e) {
    UI.toast(e.message, "err");
  }
}

// ---- incident detail ------------------------------------------------------------------

// Close's disposition and the upgrade form: the same two boxes for every call, so emptied as another one is opened
// (never by a redraw of the same one). The Dispatch card's remarks and ticks are the call's already (syncRemarks, rec).
function clearCallForms() {
  $("#c-disp").value = "";
  $("#upgrade-form").reset();
  fillSubtypes($("#u-subtype"), $("#u-type").value);
  $("#a-unit").value = "";              // a notice's "attach unit" pick
}

// The comment box is one too, but its words are kept per call (with their unit and place tags): each call shows its own.
const noteDrafts = new Map();          // call id -> { text, tags, places }
function swapNoteDraft(from, to) {
  const input = $("#note-text");
  if (from && input.value) noteDrafts.set(from, { text: input.value, tags: [...noteTag.tags], places: [...noteTag.places] });
  else noteDrafts.delete(from);
  const d = noteDrafts.get(to) || { text: "", tags: [], places: [] };
  input.value = d.text;
  noteTag.tags = new Set(d.tags);
  noteTag.places = [...d.places];
  noteTag.pq = "";
  noteTag.hits = [];
  clearTimeout(noteTag.timer);
  noteTag.seq++;                        // (a place search on its way was the other call's)
  renderNoteTags();
  hideSugg();
}
// A comment landed: its call's words go, the box's or the draft put by, unless more was typed since.
function noteSent(iid, typed) {
  if (cad.formsFor !== iid) {
    if ((noteDrafts.get(iid) || {}).text === typed) noteDrafts.delete(iid);
  } else if ($("#note-text").value === typed) {
    $("#note-text").value = "";
    clearNoteTags();
  }
}

function selectIncident(id) {
  if (BOARD) return;                  // the wall board only shows
  const another = cad.formsFor !== id;                 // (not the open one picked again: row, pin, notification)
  leaveView();
  cad.sel = id;
  cad.mode = "view";
  cad.rec = null;
  if (another) {                        // what was typed for another call never goes out for this one
    clearCallForms();
    swapNoteDraft(cad.formsFor, id);
  }
  cad.formsFor = id;
  cad.hand = null;                    // its run card is asked for below, once (renderDispatchCard: only on a switch)
  show($("#edit-form"), false);
  show($("#close-form"), false);
  show($("#upgrade-form"), false);
  show($("#r-preview-box"), false);
  if (another) cad.previewSeq = (cad.previewSeq || 0) + 1;     // (a preview still on its way was the other call's)
  cad.boxDispatch = null;             // (a voice still waited for plays all the same: syncVoice)
  $("#r-full").checked = false;
  flash($("#r-error"));
  flash($("#c-error"));
  render();
  recommend();
  if (window.innerWidth <= 1100) $("#detail").scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderDetail() {
  renderTabs();
  if (cad.radio || cad.search || cad.pinfo || cad.intelv) {      // Radio (radio-view.js), Search, More info, Intel: the middle column
    for (const id of ["#new-form", "#d-empty", "#d-body"]) show($(id), false);
    return;
  }
  const inc = cad.mode === "view" ? selected() : null;
  show($("#new-form"), cad.mode === "new");
  show($("#d-empty"), cad.mode === "none" || cad.mode === "idle" || (cad.mode === "view" && !inc));
  show($("#d-body"), !!inc);
  if (cad.mode === "view" && !inc) {
    setText($("#d-empty .big"), "Not listed");
    return;
  }
  setText($("#d-empty .big"), "No incident");
  if (!inc) return;
  if (window.AirportAlerts) {                    // its alert's aircraft, live (airport-alerts.js, #1463)
    AirportAlerts.event($("#d-aircraft"), cad.state && cad.state.airport_alerts, inc,
                        { api, operator, readonly: !canDo("dispatch"), now: serverNow });
  }
  const open = isOpen(inc);
  const kept = !!(inc.notice && inc.notice_info);    // a notice that stays up (notif.js): no rigs, no response times
  const dh = $("#d-card > .card-head");                // the event's reminder flashes its head, "Pending 6 min" (reminders.js)
  if (open) { if (dh.dataset.remInc !== String(inc.id)) dh.dataset.remInc = String(inc.id); } else { delete dh.dataset.remInc; delete dh.dataset.rem; $("#d-rem").replaceChildren(); }
  setText($("#d-number"), incTitle(inc));
  const es = eventStatus(inc);
  stBadge($("#d-status"), es.name, es.bg);
  stBadge($("#d-class"), inc.emergency ? "Emergency" : "Non-emergency", inc.emergency ? "#EE6475" : "#8fb8d8");
  show($("#d-joint"), !!inc.joint_call);
  if (inc.joint_call) stBadge($("#d-joint"), inc.joint_call, "#6AA6E8");
  const scope = $("#d-scope");
  show(scope, !!inc.scope);
  if (inc.scope) {                    // full department or specific units (#370, sizeup/cad/scope.py)
    stBadge(scope, inc.scope.short, "#9AA3AD");
    scope.title = scopeTip(inc.scope);
  }
  setText($("#d-source"), inc.source === "manual" ? "Manual" : inc.feed && inc.source === "CAD feed" ? inc.feed.label : inc.source);
  show($("#d-accept"), inc.status === "queued");
  show($("#d-dismiss"), inc.status === "queued");
  show($("#d-close"), inc.status === "pending" || inc.status === "active");
  show($("#d-reopen"), !open);
  // a closed event's record is edited without reopening it (Quiet edit: status unchanged, "after close" on its lines)
  show($("#d-edit"), open || inc.status === "closed");
  setText($("#d-edit"), open ? "Edit" : "Quiet edit");
  $("#d-edit").title = open ? "" : "Edit the record without reopening: marked “after close”";
  if (!(inc.status === "pending" || inc.status === "active")) show($("#close-form"), false);
  show($("#d-queued"), inc.status === "queued");
  noticeCard(inc);
  const apart = $("#d-apart"), asig = offersApart(inc) ? JSON.stringify([inc.id, inc.apart]) : "";
  if (apart._sig !== asig) {
    apart._sig = asig;
    apart.replaceChildren(...(asig ? [separateButton(inc, apartTip(inc))] : []));
  }
  show(apart, !!asig);
  const rated = $("#d-rating"), rsig = JSON.stringify([inc.id, inc.rating, inc.page_ratings, inc.upgraded_by, inc.merge_offer && inc.merge_offer.into, canDo("dispatch")]);
  if (rated._sig !== rsig) {
    rated._sig = rsig;
    rated.replaceChildren(...ratingRows(inc, "q-rate"), ...joinedRows(inc));
  }
  show(rated, rated.childElementCount > 0);
  if (inc.status === "queued") {
    const qsrc = inc.feed && inc.source === "CAD feed" ? inc.feed.label : inc.source === "60 Control radio" ? "60 Control radio" : "60 Control page";
    setText($("#d-qhead"), `${qsrc}: set type, then Accept or Dismiss`);
    setText($("#d-qnote"), inc.type_note || "");
    const mbox = $("#d-qmerge"), mo = inc.merge_offer;
    show(mbox, !!mo);
    if (mo) {
      const sig = JSON.stringify([inc.id, mo, inc.nested_in && inc.nested_in.into, inc.apart, BOARD || !canDo("dispatch")]);
      if (mbox._sig !== sig) {
        mbox._sig = sig;
        if (BOARD || !canDo("dispatch")) mbox.replaceChildren(el("span", "", offerText(mo)));
        else mbox.replaceChildren(...mergeRow(inc, "").childNodes);
      }
    }
    const ts = $("#d-acc-type");
    const key = `${inc.type || ""}/${inc.subtype || ""}`;
    // follow the incident's type (a CAD feed may change it while queued) until a person picks another one here
    if (ts._for !== inc.id || (ts._key !== key && !accPicked())) {
      ts._for = inc.id;
      ts._key = key;
      ts.value = inc.type || "";
      fillSubtypes($("#d-acc-sub"), ts.value);
      $("#d-acc-sub").value = inc.subtype || "";
      ts._shown = `${ts.value}/${$("#d-acc-sub").value}`;
    }
  }
  const type = $("#d-type");
  setText(type, typeText(inc) || "No type");
  type.style.setProperty("--c", inc.type ? typeColor(inc.type) || "#ff7a5c" : "#E0A030");
  const addr = $("#d-addr");
  addr.className = "d-addr" + (inc.address ? "" : " dim");
  setText(addr, locText(inc) || "No location");
  addr.title = inc.location_qualifier ? qualTitle(inc.location_qualifier, addrUnit(inc)) : "";
  setText($("#d-cross"), inc.cross_street ? `Cross: ${inc.cross_street}` : "");
  setText($("#d-geo"), inc.lat != null ? `Map: ${inc.geo_label || `${inc.lat.toFixed(5)}, ${inc.lon.toFixed(5)}`}`
    : unconfirmed(inc) ? "Location unconfirmed: not on the map" : "No map point");
  $("#d-geo").className = "geo" + (inc.lat != null ? "" : " warn");
  renderGeoAlts(inc);
  const rel = $("#d-release"), ma = open && window.DispatchMode && inc.auto && inc.auto.release_pending;   // Mutual aid returned: release?
  const said = (open && window.DispatchMode && inc.auto && inc.auto.responding_asks) || [];   // E61 responding?
  const relSig = ma || said.length ? `${inc.id}|${ma ? `${ma.id}|${ma.units.join()}` : ""}|${said.map((q) => q.id).join()}|${canDo("dispatch")}` : "";
  if (rel._sig !== relSig) {                       // (drawn again only when it changes: a button stays under the finger)
    rel._sig = relSig;
    rel.replaceChildren(...(ma ? [DispatchMode.releaseRow(inc, autoDeps())] : []), ...(said.length ? DispatchMode.askRows(inc, autoDeps()) : []));
  }
  setText($("#d-created"), fmtTime(inc.created_at, true));
  const elapsed = $("#d-elapsed");
  setText($("#d-elapsed-l"), open ? "Elapsed" : "Duration");
  if (open) since(elapsed, inc.created_at);
  else { since(elapsed, null); setText(elapsed, fmtDur((inc.closed_at || 0) - inc.created_at)); }
  show(elapsed.parentElement, !kept);
  if (window.Incoming) Incoming.facts($("#d-feed"), inc, { api, operator, readonly: BOARD || !canDo("dispatch") });
  if (window.AddrHistory) AddrHistory.card(inc, { readonly: BOARD || !canDo("dispatch") });   // notes, History here (#403)
  if (window.IntelNotes && !BOARD) IntelNotes.incident(inc);        // the notes on its intel events (intel-notes.js)
  const viaFeed = inc.source === "CAD feed" && inc.feed;              // received from the feed itself (#297)
  show($("#d-via-w"), !!inc.received_via || !!viaFeed);
  setText($("#d-via"), viaFeed ? inc.feed.label : inc.received_via ? nameOf("received_via", inc.received_via) : "");
  const until = untilInfo(inc);
  show($("#d-until-w"), !!until && !kept);
  setText($("#d-until"), until ? until.text : "");
  $("#d-until").classList.toggle("warn", !!until && until.warn);
  $("#d-until").title = until ? until.tip : "";
  show($("#d-disp-w"), !!inc.disposition);
  setText($("#d-disp"), inc.disposition ? nameOf("dispositions", inc.disposition) : "");
  const ph = inc.phone ? (inc.phone_shown || inc.phone) + (inc.phone_error ? " ⚠" : "") : "";     // (an old one that fails: flagged)
  const caller = [inc.caller_name, ph, inc.caller_address].filter(Boolean).join(" / ");
  setText($("#d-caller"), caller ? `Caller: ${caller}` : "");
  $("#d-caller").title = inc.phone_error ? `Stored number fails the check (${inc.phone_error}): fix it with Edit` : "";
  renderAirport(inc, open);
  if (window.Notif) Notif.card(inc, open);                 // a notification's sub-type and hydrants OOS (notif.js)
  renderNested(inc);
  renderSourcePages(inc);
  renderComments(inc);
  renderMap(inc);
  if (window.Preplan) Preplan.card(inc, { readonly: BOARD || !canDo("dispatch") });   // its building's points (#456)
  if (window.PreplanDocs) PreplanDocs.card(inc, { readonly: BOARD || !canDo("dispatch") });   // its site documents (#459)
  if (window.Hydrants) Hydrants.card(inc);                       // its nearest hydrants, the out-of-service ones (#799)
  renderOnUnits(inc);
  renderAddUnit(inc);
  // Attach: a notice's own units, no dispatch. Other agencies (EMS, PD, utilities, keyholders) are added from
  // Assigned > Add unit, on any event (PCFD, 2026-11-17): no Other agencies card; the ones on it show in Assigned.
  show($("#d-attach"), open && inc.status !== "queued" && !!inc.notice);
  if (kept) show($("#d-attach"), false);
  if (kept) show($("#d-feed"), false);                 // the feed's run numbers: folded away (the Timeline has them)
  renderAttach(inc);
  renderDispatchCard(inc, open);
  renderRadio(inc);
  renderEvents(inc);
}

// An Airport event (#105): what the tower passed, one compact row (Aircraft Boeing 737 · Nature unsafe gear · ETA 12 min ·
// RWY 16 · 140 souls (Level 5) · fuel · DG), the subtype's FAA definition behind "?"; nothing passed yet: says so while
// the event is open (Edit fills them in). Any other type: hidden.
function airportLine(inc) {
  return inc.type === "AIRPORT" ? AirportLayer.summary(inc, inc.subtype ? nameOf("event_subtypes", inc.subtype) : "") : "";
}
function subtypeHelp(t, s) {
  const x = s && (L().event_subtypes || []).find((i) => i.code === s);
  return x && x.help ? x.help : "";
}
function renderAirport(inc, open) {
  const box = $("#d-airport");
  const on = inc.type === "AIRPORT";
  show(box, on);
  if (!on) return;
  const facts = AirportLayer.facts(inc), help = subtypeHelp(inc.type, inc.subtype);
  const sig = JSON.stringify([facts, help, open]);
  if (box._sig === sig) return;
  box._sig = sig;
  box.replaceChildren();
  for (const [k, v] of facts) {
    const f = el("span", "ap-fact");
    f.append(el("span", "dim", k), el("b", "", v));
    box.append(f);
  }
  if (!facts.length) box.append(el("span", "ap-none", open ? "Tower: nothing passed yet (Edit: aircraft, nature, minutes out, runway, souls, fuel, dangerous goods)" : "Tower: nothing passed"));
  if (help) box.append(Help.button(help, `${nameOf("event_subtypes", inc.subtype)}: definition`));
}
// The fields on the new / edit forms (prefix "f" or "e"): shown for type Airport; the Level follows the souls.
function airportForm(pre, inc) {
  const on = $(`#${pre}-type`).value === "AIRPORT";
  show($(`#${pre}-airport`), on);
  if (inc) {
    for (const k of AirportLayer.FIELDS) {
      const v = inc[k];
      $(`#${pre}-${k.replace("_", "-")}`).value = v === null || v === undefined ? "" : String(v);
    }
  }
}
function airportBody(pre, body) {
  if ($(`#${pre}-type`).value !== "AIRPORT" || $(`#${pre}-airport`).hidden) return body;
  const num = (id) => { const v = $(id).value.trim(); return v === "" ? null : Number(v); };
  return Object.assign(body, {
    acft_type: $(`#${pre}-acft-type`).value.trim(), acft_nature: $(`#${pre}-acft-nature`).value.trim(),
    acft_eta: num(`#${pre}-acft-eta`), acft_runway: $(`#${pre}-acft-runway`).value, acft_souls: num(`#${pre}-acft-souls`),
    acft_level: num(`#${pre}-acft-level`), acft_fuel: $(`#${pre}-acft-fuel`).value.trim(), acft_cargo: $(`#${pre}-acft-cargo`).value.trim(),
  });
}
function airportSoulsToLevel(pre) {
  const lv = AirportLayer.level($(`#${pre}-acft-souls`).value);
  $(`#${pre}-acft-level`).value = lv ? String(lv) : "";
}

// The 60 Control page(s) an event came from (comms.py why "page", #64): play over the page's text, from the
// queue through Accept and after. An event from before the link has none: no button, nothing guessed.
// One play button (#80): it starts at the voice (the tones skipped); "Play with tones" is in the "⋯" menu.
function renderNested(inc) {
  const box = $("#d-nested"), pages = nestedPages(inc.id);
  const sig = JSON.stringify([inc.id, nestedSig(inc.id), BOARD || !canDo("dispatch")]);
  if (box._sig !== sig) {
    box._sig = sig;
    box.replaceChildren(...pages.map((p) => nestedRow(p, "d-nest")));
  }
  show(box, pages.length > 0);
}
function renderSourcePages(inc) {
  const box = $("#d-pages");
  const pages = (inc.radio || []).filter((t) => t.why === "page").sort((a, b) => a.start - b.start);
  const sig = JSON.stringify([inc.id, pages.map((t) => [t.id, t.has_audio, t.voice_at, t.tones])]);
  if (box._sig === sig) return;
  box._sig = sig;
  box.replaceChildren(...pages.map((t) => {
    const r = el("div", "d-page");
    const b = Icon.play(el("button", "play"));
    b.type = "button";
    b.disabled = t.has_audio === false;
    b.title = t.has_audio === false ? "Audio expired" : `Play the page (${fmtTime(t.start, true)})${t.voice_at > 0 ? ", tones skipped" : ""}`;
    playBtn(b, clipUrl(t, false));
    r.append(b, el("span", "dim", `Page ${fmtTime(t.start)}`), ...Radio.pageTags(t.tones));
    if (!BOARD) r.append(UI.menu.button(`Actions: page ${fmtTime(t.start, true)}`, () => pageMenuItems(t), { key: `inc-page:${t.id}` }));
    return r;
  }));
  show(box, pages.length > 0);
}
// A source's label and its hover: the one name everywhere (radio-names.js; sizeup/radionames.py): the short label on
// chips, "System · Name (TG n)" on hover; the row's real label until the names have loaded (and where radio-names.js
// isn't on the page). Display only: filters, links and comparisons keep t.channel.
function chName(t) { return typeof RadioNames !== "undefined" ? RadioNames.short(t) : String((t && t.channel) || ""); }
function chTitle(t) { return typeof RadioNames !== "undefined" ? RadioNames.title(t) : String((t && t.channel) || ""); }
// A clip's URL: a page plays from where the voice starts (voice_at, a media fragment: nothing new on the server)
// unless the tones are wanted too.
function clipUrl(t, withTones) {
  const url = `/api/audio/${encodeURIComponent(t.id)}.wav`;
  return !withTones && t.voice_at > 0 ? `${url}#t=${Number(t.voice_at).toFixed(2)}` : url;
}
function pageMenuItems(t) {
  const out = t.voice_at > 0 ? [{ label: "Play with tones", disabled: t.has_audio === false, run: () => play(clipUrl(t, true)) }] : [];
  if (t.page && canDo("app")) out.push({ label: "Re-read tones", disabled: t.has_audio === false, run: () => rereadTones(t) });
  return out;
}
// The page's recording through the tone decoder again (#115: a page decoded before a decoder fix): its pairs matched
// against the tone list as it is now, and the page read again (ours: its event is queued). Admins (a Settings POST).
async function rereadTones(t) {
  try {
    const r = await api("POST", "/api/cad/settings/tones", { action: "reread", page: t.id, operator: operator() });
    const pairs = (r.pairs || []).map((x) => `${Number(x.a_hz).toFixed(1)}/${x.b_hz ? Number(x.b_hz).toFixed(1) : "-"}`
      + ((x.names || []).length ? ` ${x.names.join(", ")}` : " unknown"));
    UI.toast(`Tones re-read: ${pairs.join("; ") || "no pair"}`, "ok", toneSeqText(r.sequence), 12000);
    txChanged();
  } catch (e) {
    UI.toast(`Re-read tones: ${e.message}`, "err");
  }
}

// ---- the incident's radio traffic (sizeup/cad/comms.py) ------------------------------------------
// Every transmission from a radio on a unit assigned to it (dispatched / attached until it cleared: the radio's
// ID named in the registry), and 60 Control's turns answering those units in the same P25 call. A radio with no
// ID never goes on an incident by itself (#163): it stays in the Radio view, saying why there is no ID.

const RADIO_WHY = { unit: "Unit", dispatcher: "60 Control", manual: "Added", page: "Page", airport: "Airport TG", mention: "Named",
                    fireground: "Fireground", opchannel: "Channel" };
const AUTO_WORDS = new Set(["mention", "fireground", "opchannel"]);    // auto links kept only once a person keeps them
// The dispatch mode's chips and undo (dispatchmode.js, #311)
function autoDeps() {
  return { api, operator, canDo, toast: UI.toast, confirm: UI.confirm, time: (t) => fmtTime(t, true), readonly: BOARD };
}
// An FG1 key-up with no radio ID (comms.py id_note, #163): what was found, never who it might be.
const NO_ID = {
  none: ["No ID sent", "No MDC-1200 or FleetSync burst at the key-up or the release, on a strong carrier: this radio didn't send an ID (PTT ID off, or a radio from elsewhere)"],
  undecoded: ["ID not decoded", "An ID burst was there (key-up or release) but didn't decode: a weak or broken signal, or a format we don't read"],
  weak: ["No ID", "No ID burst found, but the signal was too weak to tell whether the radio sent one"],
  "": ["No ID", "No radio ID decoded"],
};
function noIdChip(t) {
  const [text, why] = NO_ID[t.id_note] || NO_ID[""];
  const c = el("span", `chip noid${t.id_note ? ` noid-${t.id_note}` : ""}`, text);
  c.title = why;
  return c;
}
// 60 Control's words under a rig's radio ID (comms.py voice, #1484): who is talking, the ID's rig on hover.
function voiceTag(t) {
  const c = el("span", "rigtag");
  c.append(el("b", "unit", t.voice === "console" ? "60 Control" : "talker unsure"));
  c.title = `ID says ${t.id_says}`;
  return c;
}
// ---- who is talking on HPN Tower (#252, sizeup/atc_talkers.py) ----------------------------------------------------
// An airband row's "atc": the callsign heard (speech-derived, never a radio ID), matched to ADS-B, and who said it, as a
// chip like a unit's: "TWR → JBU1234 · A320 ✓" (the tower to it), "JBU1234 · A320 ✓" (it speaking), "probable: ..." (one
// near match, unique), "heard: N47DQ" (not on ADS-B). The statuses wear the radio IDs' colours (confirmed, guessed,
// heard). A row with no callsign heard has no record: nothing labelled. Settings > Platform > Alerts > Intel > ATC talkers turns it off.
const ATC_STATUS = { confirmed: "src-confirmed", probable: "src-guessed", heard: "src-heard" };
const ATC_WHAT = { confirmed: "Confirmed: ADS-B has this exact callsign near HPN", probable: "Probable: one near match on ADS-B "
  + "(one character off), the only one near HPN, its phase fits the words", heard: "Heard: the callsign as said, not matched on ADS-B" };
const ATC_SHUT = new Set();              // exchanges this viewer folded (kept across redraws)
const atcOn = () => !(cad.state && cad.state.atc && cad.state.atc.identify === false);
// an airband channel's row (HPN Tower): its channel in the CAD's airband list, or a row carrying ATC fields
const isAirband = (t) => !!(t && ((cad.state && cad.state.atc && (cad.state.atc.channels || []).includes(t.channel))
                                  || t.atc || t.atc_text || t.carrier_db !== undefined));
const atcMapOn = () => atcOn() && !(cad.state && cad.state.atc && cad.state.atc.map === false);
function atcAcText(a) {
  const cs = a.callsign || "?";
  if (a.status === "confirmed") return `${cs}${a.type ? ` · ${a.type}` : ""} ✓`;
  if (a.status === "probable") return `probable: ${cs}${a.type ? ` · ${a.type}` : ""}`;
  return `heard: ${cs}`;
}
function atcTitle(a, rec) {
  return [ATC_WHAT[a.status] || "", a.why || "", a.spoken && a.spoken !== a.callsign ? `Said: ${a.spoken}` : "",
          (rec.phrases || []).length ? `Phrases: ${rec.phrases.join(", ")}` : "",
          rec.carrier_db !== null && rec.carrier_db !== undefined ? `Carrier ${rec.carrier_db} dB` : "",
          "Speech-derived (the words heard), not a radio ID"].filter(Boolean).join(". ");
}
function atcAcChip(a, rec) {
  const go = a.hex && (a.status === "confirmed" || a.status === "probable") && atcMapOn() && !BOARD;
  const c = el(go ? "button" : "span", `chip atc-ac ${ATC_STATUS[a.status] || "src-heard"}`, atcAcText(a));
  if (go) {
    c.type = "button";
    c.dataset.hex = a.hex;
    c.title = `${atcTitle(a, rec)}. Click: show it on the map`;
  } else c.title = atcTitle(a, rec);
  return c;
}
function atcFacChip(f, rec) {
  const c = el("span", `chip atc-fac ${ATC_STATUS[f.status] || "src-heard"}`, f.callsign || "TWR");
  c.title = [f.status === "heard" ? "The controller (said: its own name)" : "The controller (from the word order and phrases)",
             f.why || "", (rec.phrases || []).length ? `Phrases: ${rec.phrases.join(", ")}` : "",
             "Speech-derived, not a radio ID"].filter(Boolean).join(". ");
  return c;
}
function atcChip(t) {
  const r = t.atc;
  if (!r || !atcOn() || !r.talker) return null;          // no callsign heard: nothing labelled
  const box = el("span", "atc-talk");
  const tk = r.talker, ad = r.addressed;
  const arrow = (text, title) => { const a = el("span", "atc-arrow dim", text); a.title = title; return a; };
  if (tk.kind === "aircraft") {
    box.append(atcAcChip(tk, r));
    if (ad) box.append(arrow("→", "Calling"), atcFacChip(ad, r));
  } else if (tk.kind === "unknown") {
    box.append(arrow("↔", "A callsign heard; whether the aircraft or the controller is speaking isn't clear"), atcAcChip(r.aircraft, r));
  } else {
    box.append(atcFacChip(tk, r));
    if (ad) box.append(arrow("→", "To"), atcAcChip(ad, r));
  }
  return box;
}
const atcSig = (t) => (t.atc && atcOn() ? JSON.stringify([t.atc.talker, t.atc.addressed, t.atc.exchange, atcMapOn()]) : "");
window.atcChip = atcChip;
window.atcSig = atcSig;
// Exchanges (#252): consecutive transmissions about the same aircraft, one folding group each ("JBU1234 landing 34:
// 3 TX"), where its newest is. items: what a list shows (newest first); txOf(item): its transmission (null: a note).
// A group of one is just its row.
function atcExchanges(items, txOf = (x) => x) {
  const xid = (x) => { const t = txOf(x); return atcOn() && t && t.atc && t.atc.exchange ? t.atc.exchange.id : ""; };
  const n = new Map();
  for (const x of items) { const id = xid(x); if (id) n.set(id, (n.get(id) || 0) + 1); }
  const out = [], at = new Map();
  for (const x of items) {
    const id = xid(x);
    if (id && n.get(id) >= 2) {
      if (!at.has(id)) { const g = { kind: "xch", id, items: [], ex: txOf(x).atc.exchange }; at.set(id, g); out.push(g); }
      at.get(id).items.push(x);
    } else out.push({ kind: "one", x });
  }
  return out;
}
function atcExchangeText(g) {
  const ex = g.ex || {};
  return `${ex.subject || "?"}${ex.activity ? ` ${ex.activity}` : ""}${ex.runway ? ` ${ex.runway}` : ""}: ${g.items.length} TX`;
}
// One exchange's row: its head (a fold button) over its transmissions, each drawn by opts (syncList's key / sig / fill).
function fillExchange(li, g, opts) {
  li._xch = { g, opts };
  let head = li.querySelector(":scope > .xch-head"), list = li.querySelector(":scope > .xch-calls");
  if (!head || !list) {
    head = el("button", "xch-head");
    head.type = "button";
    list = el("ol", "list xch-calls radio-log");
    li.replaceChildren(head, list);
    head.addEventListener("click", () => {
      const id = li._xch.g.id;
      if (ATC_SHUT.has(id)) ATC_SHUT.delete(id); else ATC_SHUT.add(id);
      fillExchange(li, li._xch.g, li._xch.opts);
    });
  }
  const open = !ATC_SHUT.has(g.id), ex = g.ex || {};
  li.className = `xch${open ? " open" : ""}`;
  head.setAttribute("aria-expanded", String(open));
  const subj = el("span", `chip xch-subj ${ATC_STATUS[ex.status] || "src-heard"}`, atcExchangeText(g));
  subj.title = "An exchange: consecutive transmissions about the same aircraft (speech-derived). Click to fold or open";
  const newest = opts.tx(g.items[0]), oldest = opts.tx(g.items[g.items.length - 1]);
  head.replaceChildren(el("span", "caret", open ? "▾" : "▸"), subj,
                       el("span", "xch-when dim small", `${fmtTime(oldest.start, true)}–${fmtTime(newest.start, true)}`));
  show(list, open);
  if (open) syncList(list, g.items, { key: opts.key, sig: opts.sig, make: () => el("li"), fill: opts.fill, empty: "None" });
  else if (list.children.length) list.replaceChildren();
}
const exchangeSig = (g, opts) => JSON.stringify([!ATC_SHUT.has(g.id), g.ex, g.items.map(opts.key), g.items.map(opts.sig)]);
window.atcExchanges = atcExchanges;
window.fillExchange = fillExchange;
window.exchangeSig = exchangeSig;
// An aircraft chip: that aircraft on the map (aircraft.js), the layer turned on, centred, its box open
document.addEventListener("click", (e) => {
  const c = e.target.closest && e.target.closest(".atc-ac[data-hex]");
  if (!c || !window.AircraftLayer || !AircraftLayer.focus) return;
  e.preventDefault();
  AircraftLayer.focus(c.dataset.hex);
});

// The emergency button / a mayday on a transmission (#128; sizeup/cad/comms.py with_alarms puts its alarm on the
// row): ours (the alarm, alarm_level "alarm") a red EMERGENCY chip (MAYDAY ... for words alone) and a red row;
// someone else's (a notice) amber "Emergency (not ours)" and an amber edge; then who acknowledged it and when, and
// the all clear. A flag with no alarm of its own (the same radio again, its alarm still open): amber, "Emergency button".
// Someone else's emergency on a service Settings > Radios > Emergencies doesn't list (fire, EMS and other by default:
// so a bus, DOT, transit, another town's police) is quiet: a muted "EM" chip, its detail in the hover, no row mark.
// Quiet ONLY when the service is known and not listed. Loud whenever unsure: no service on the row, ours (an alarm,
// our channel, one of our rigs keyed it, its talkgroup's window is ours), scene safety.
const EM_LOUD = ["fire", "ems", "other"];
function emLoud(t) {
  if (t.alarm_level === "alarm" || t.ours || t.em_ours || (t.safety && t.safety !== "dismissed") || !t.service) return true;
  const st = (typeof cad !== "undefined" && cad.state) || {};
  if (t.talkgroup !== null && t.talkgroup !== undefined && (!t.system || t.system === "westchester")
      && ((st.alarms && st.alarms.windows) || []).some((w) => w.ours && w.talkgroup === t.talkgroup)) return true;
  const set = st.radio_emergencies;
  return (set && Array.isArray(set.prominent) ? set.prominent : EM_LOUD).includes(t.service);
}
function emergencyChip(t) {
  if (!t.emergency && !t.alarm_id) return null;
  const ours = t.alarm_level === "alarm";
  const quiet = !ours && !emLoud(t);
  const said = (t.keywords || []).map((k) => String(k).replace(/ \.\.\. /g, " … ")).join(", ");
  const stuck = !ours && t.alarm_stuck;            // its flag turned out stuck (#190): said, and quieter
  const text = ours ? (t.emergency ? "EMERGENCY" : (said || "alarm").toUpperCase())
    : stuck ? "Emergency flag stuck" : t.alarm_level === "notice" ? "Emergency (not ours)" : "Emergency button";
  const cls = quiet ? "chip em-quiet" : `chip emergency${ours ? "" : " em-other"}${stuck ? " em-stuck" : ""}`;
  const c = el("span", cls, `${t.drill ? "DRILL · " : ""}${quiet ? "EM" : text}`);
  const how = !t.emergency ? `Heard on the radio: ${said}`
    : t.alarm_via ? `The radio's emergency button (${t.alarm_via})`
    : t.talkgroup !== null && t.talkgroup !== undefined ? "The radio's emergency button (P25: flagged by the system)"
    : "The radio's emergency button";
  const done = quiet ? alarmDoneText(t) : "";      // quiet: what it was, and who acked it, in the hover only
  c.title = (quiet ? `${text}. ` : "") + how + (t.alarm_level === "notice" ? ". Not our talkgroup or radio: a notice"
    : t.alarm_level ? "" : ". Its alarm is on an earlier transmission")
    + (stuck ? `. Emergency flag stuck on ${t.alarm_stuck}: it went on flagging routine calls, so its later flags `
      + "are not emergencies (no new alarm, the emergency window not renewed)" : "") + (done ? `. ${done}` : "");
  return c;
}
function alarmDoneText(t) {
  const who = (x) => (x || "").replace(/\s*<[^>]*>\s*$/, "");
  if (t.clear_at) return `all clear ${who(t.clear_by)} ${fmtTime(t.clear_at)}`;
  if (t.ack_at) return `acked by ${who(t.ack_by)} ${fmtTime(t.ack_at)}`;
  return "";
}
function alarmDone(t) {
  const out = alarmDoneText(t);
  return out ? el("span", "dim small em-ack", `· ${out}`) : null;
}
// What of the emergency a row's redraw depends on (every list's signature: Radio, the feed, an event's Radio card)
const emSig = (t) => [t.emergency, t.alarm_id, t.alarm_level, t.keywords, t.ack_at, t.clear_at, t.drill, t.kept, t.alarm_stuck,
                      (t.emergency || t.alarm_id || t.kept) && emLoud(t)];
// A transmission kept only because of an emergency (its talkgroup's Record is off): why it is in the log at all
function keptChip(t) {
  if (t.kept !== "emergency") return null;
  const loud = emLoud(t);
  const c = loud ? el("span", "chip kept", "kept: emergency window") : el("span", "em-dot", "•");   // quiet: a dot
  c.title = (loud ? "" : "Kept: emergency window. ")
    + "Record is off for this talkgroup: kept because of an emergency (the emergency window: its talkgroup and "
    + "the radio that pressed it, until the alarm's All clear or a few minutes after the last emergency key-up)";
  return c;
}
// One transmission: play first, then time, rig, channel, duration; the incidents it is on as chips (a click:
// that incident) and its "⋯" menu (txMenu) at the end; the transcript under it. ctx: {scope: "feed" | "rv" |
// "inc" (where it is drawn: the menu's identity across redraws), current: the incident whose list this is
// (no chip for it)}. The wall board: no chips, no menu.
// HPN's tower hours (#275, sizeup/atc_hours.py: FAA Chart Supplement, 06:00-23:00 local): 118.575 is the CTAF outside them
const HPN_TOWER_MHZ = 118.575, HPN_TOWER_OPEN = [6 * 60, 23 * 60];
const hpnClock = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", hour: "numeric", minute: "numeric", hourCycle: "h23" });
function hpnTowerOpenAt(ts) {
  const p = Object.fromEntries(hpnClock.formatToParts(new Date(ts * 1000)).map((x) => [x.type, x.value]));
  const m = (+p.hour % 24) * 60 + +p.minute;
  return m >= HPN_TOWER_OPEN[0] && m < HPN_TOWER_OPEN[1];
}

function radioRow(t, ctx = {}) {
  const li = el("li", "rt");
  const meta = el("div", "meta");
  if (t.id) meta.dataset.tx = t.id;      // which transmission (status-hints.js: "Suggests E64 on location" under it)
  const b = Icon.play(el("button", "play"), t.has_audio === false ? "none" : "play");     // expired: a dash, no play (#414)
  b.title = t.has_audio === false ? "Audio expired" : t.voice_at > 0 ? "Play (tones skipped)" : "Play";
  b.disabled = t.has_audio === false;
  playBtn(b, clipUrl(t, false));
  meta.append(b, el("span", "t", fmtTime(t.start, true)));
  const tag = t.voice ? voiceTag(t) : Radio.rigTag({ rig: t.rig, radio_id: t.radio_id, unit: t.talker });
  if (tag) meta.append(tag);
  const src = el("span", "chip src", chName(t));          // the channel once; never in the talker's place
  src.title = chTitle(t);                                 // which system and talkgroup: never ambiguous
  meta.append(src);
  if (t.mhz > 0) {                                        // the frequency it was heard on (an airband row, #260: NY
    const ctaf = +t.mhz === HPN_TOWER_MHZ && !hpnTowerOpenAt(t.start);   // Approach is 126.4 by day, 120.8 overnight)
    const f = el("span", "dim small", ctaf ? `${+t.mhz} CTAF` : `${+t.mhz}`);
    f.title = `Heard on ${+t.mhz} MHz` + (ctaf ? " (HPN tower closed: CTAF)" : "");
    meta.append(f);
  }
  const em = emergencyChip(t);                            // the emergency button / a mayday (#128): can't be missed
  if (em && em.className === "chip em-quiet") meta.append(em);       // someone else's, quiet: the chip only
  else if (em) {
    li.classList.add("emergency", t.alarm_level === "alarm" ? "em-ours" : "em-other");
    meta.append(em);
    const done = alarmDone(t);
    if (done) meta.append(done);
  }
  const kept = keptChip(t);
  if (kept) meta.append(kept);
  const atcTag = atcChip(t);                             // an airband row: who is talking, from the words (#252)
  if (atcTag) meta.append(atcTag);
  // airband (#257): no MDC / FleetSync on aviation radios, so no "No ID" chip: the ATC talker or nothing
  else if (!tag && t.kind !== "note" && !t.page && !t.dispatcher && !isAirband(t)) meta.append(noIdChip(t));
  if (t.page && t.why !== "page") {       // a page (#80): what it was, and whether it is an event or just a page
    li.classList.add(`page-${t.page}`);
    const w = el("span", "why page", "Page");
    w.title = PAGE_WHAT[t.page] || "A 60 Control page";
    meta.append(w);
  }
  if (t.tones && t.tones.length) meta.append(...Radio.pageTags(t.tones));   // a page: who it was for (#64)
  const note = pageNote(t);
  if (note) meta.append(note);
  if (t.why) {
    const w = el("span", `why ${t.why}`, RADIO_WHY[t.why] || t.why);
    w.title = t.why === "unit" ? `${t.link_unit || t.rig} was on this incident` : t.why === "manual"
      ? `Added${t.link_unit ? ` by ${t.link_unit}` : " by hand"}` : t.why === "page" ? "The 60 Control page for this event"
      : t.why === "airport" ? "On the Airport Incident talkgroup while this was the open airport event"
      : AUTO_WORDS.has(t.why) ? `Auto: ${whyText(t.why, t.link_unit)}`
      : `60 Control answering ${t.link_unit || "a unit on it"}`;
    meta.append(w);
    if (ctx.scope === "inc" && ctx.current && !BOARD && canDo("dispatch")) {   // one click off this incident (#311)
      const x = el("button", "mini auto-undo", "✕");
      x.type = "button";
      x.title = "Remove from this incident";
      x.setAttribute("aria-label", "Remove from this incident");
      x.addEventListener("click", () => unlinkTx(t, { id: ctx.current, number: (incidents().find((i) => i.id === ctx.current) || {}).number || "" }));
      if (AUTO_WORDS.has(t.why)) {   // auto from words or the channel: its recording kept only when confirmed
        const k = el("button", "mini", t.link_kept ? "Kept" : "Keep");
        k.type = "button";
        k.setAttribute("aria-pressed", String(!!t.link_kept));
        k.title = t.link_kept ? "Kept with this incident: click to stop keeping it" : "Keep its recording with this incident";
        k.addEventListener("click", () => keepTx(t, ctx.current, !!t.link_kept));
        meta.append(k);
      }
      meta.append(x);
    }
  }
  if (t.end > t.start) meta.append(el("span", "dim", `${Math.round(t.end - t.start)} s`));
  const busy = rerunWaiting(t);
  if (busy) meta.append(el("span", "dim small", "Re-transcribing…"));
  if (!BOARD) {
    const acts = el("span", "feed-acts");
    for (const e of t.events || []) if (e.id !== ctx.current) acts.append(evChip(e));
    if ((t.page === "unknown" || oursNamed(t)) && canDo("app")) acts.append(nameTonesButton(t));
    const m = txMenu(t, ctx);
    if (busy) { m.setAttribute("aria-busy", "true"); m.title = "Re-transcribing…"; }
    acts.append(m);
    meta.append(acts);
  }
  // HPN Tower (#257): the written form (sizeup/atc_normalize.py: "RNAV Yankee 34", "TWORF"), what was heard on hover
  // a unit's status words put back after its callsign (sizeup/cad/statusrepair.py: "is fine" -> en route), heard on hover
  const shown = t.atc_text || t.fixed_text || t.text;
  const txt = el("div", "txt" + (shown ? "" : " muted"), shown || sttSaid(t));
  if (t.fixed_text && !t.atc_text) {
    txt.title = `As transcribed: ${t.text}\n` + (t.fixes || []).map((x) => `“${x.heard}” → ${x.to}`).join("\n");
  }
  if (t.atc_text) {
    const fixes = (t.atc_snaps || []).map((x) => `“${x.from}” → ${x.to} (on ADS-B)`);
    txt.title = `As transcribed: ${t.text}` + (fixes.length ? `\nCallsign matched to ADS-B: ${fixes.join(", ")}` : "");
  }
  if (!shown && t.status === "unclear" && t.unclear_text) {
    const w = t.unclear_text;
    txt.title = `Heard (${t.model || "unknown"}): ${w.length > 300 ? w.slice(0, 299) + "…" : w}`;
  }
  if (!txt.title && t.model && t.status !== "off") txt.title = (shown ? "Transcribed by " : "Speech-to-text: ") + t.model;
  // the way its text went (#875, sizeup/sttroute.py): "auto·priority: gpu-pc → AWS (gpu-pc: went gaming)"
  if (t.stt_route && shown) txt.title += `${txt.title ? "\n" : ""}Route: ${t.stt_route}`;
  if (t.atc_weak) {                      // a marginal AM carrier (#257): transcribed, but the words may be wrong
    const w = el("span", "atc-weak", "weak signal");
    w.title = `Carrier ${t.carrier_db} dB over the noise floor: transcribed, but the words may be wrong`;
    txt.prepend(w, " ");
  }
  li.append(meta);
  const flag = oursNamedNote(t);
  if (flag) { li.classList.add("names-ours"); li.append(flag); }
  if ((t.tone_seq || []).length && (ctx.scope !== "feed" || t.page !== "ours")) li.append(toneSeqLine(t.tone_seq));
  li.append(txt);
  if (t.alt_model) {                     // "both": the other engine's text, to compare (Settings > Radios > Engine)
    const alt = el("div", "txt alt-txt");
    alt.append(el("span", "dim", `${t.alt_model}: `), document.createTextNode(t.alt_text || "(nothing)"));
    const tog = el("button", "mini icon alt-tog", "\u21c4");
    tog.type = "button";
    tog.setAttribute("aria-label", `Compare with ${t.alt_model}`);
    tog.title = `Compare with ${t.alt_model}`;
    const open = () => RADIO_ALT_OPEN.has(t.id);
    const paint = () => { show(alt, open()); tog.classList.toggle("active", open()); tog.setAttribute("aria-pressed", String(open())); };
    tog.addEventListener("click", () => { if (open()) RADIO_ALT_OPEN.delete(t.id); else RADIO_ALT_OPEN.add(t.id); paint(); });
    meta.insertBefore(tog, meta.children[1] || null);
    li.append(alt);
    paint();
  }
  li.classList.toggle("from-dispatch", !!t.dispatcher);
  return li;
}
const RADIO_ALT_OPEN = new Set();       // rows whose second transcript is shown (kept across redraws)

// ---- a page that isn't an event (#80: only PCFD's or Rye Brook's tones queue one) ------------------------
// t.page (sizeup/cad/comms.py page_kind): ours (the event it opened is on the row), other (another department's
// tones), unknown (tones nobody's code matches: an admin names them from the row), none (no tones decoded).
const PAGE_WHAT = { ours: "A 60 Control page with our tones: the event it opened is on this row",
                    other: "Another department's tones: not ours, whatever the address", unknown: "Tones no department's code matches",
                    none: "No tones decoded (voice only, or a missed decode): a page, not an event" };
function pageNote(t) {
  if (!t.page || t.page === "ours") return null;
  const n = el("span", "page-note dim small", t.page === "unknown" ? "unknown tones" : t.page === "none" ? "no tones" : "not ours");
  n.title = PAGE_WHAT[t.page];
  return n;
}
// #115's safety net: a page that isn't ours whose text names our units (sizeup/cad/feed.py units_named). It still
// isn't an event (ours by our tones only); the row says so loudly, with the phone pre-alert that rang before it.
function oursNamed(t) {
  return !!(t.page && t.page !== "ours" && (t.names_ours || []).length);
}
function oursNamedText(t) {
  const why = t.page === "none" ? "no tones decoded" : t.page === "unknown" ? "its tones are unknown" : "its tones aren't ours";
  return `Names PCFD/RB units (${t.names_ours.join(", ")}); ${why}`;
}
function oursNamedNote(t) {
  if (!oursNamed(t)) return null;
  const n = el("div", "names-ours-note warnbox small", oursNamedText(t));
  n.setAttribute("role", "note");
  if (t.prealert) n.append(el("span", "", ` · Phone ${fmtTime(t.prealert.at, true)} · `
    + `${t.prealert.status === "expired" ? "expired, unmatched" : "open"}`));
  n.title = "Not an event: only PCFD's or Rye Brook's tones open one. If these were our tones, Name these tones (Ours).";
  return n;
}
// Every tone heard on a page, in order (#115: the decoder pairs a short A with the long B after it; a tone in no
// pair is marked): "767.4 (1.0 s) → 928.1 (3.0 s) → ..."
function toneSeqText(seq) {
  return (seq || []).map((x) => `${Number(x.hz).toFixed(1)} (${Number(x.dur).toFixed(1)} s)${x.role ? "" : " ?"}`).join(" → ");
}
function toneSeqLine(seq) {
  const d = el("div", "tone-seq dim small mono", toneSeqText(seq));
  d.title = "Every tone heard, in order (Hz, how long). ? = in no pair: a short tone with no long one after it, or a "
    + "long one with no short one before it";
  return d;
}
function nameTonesButton(t) {
  const b = el("button", "mini", "Name these tones");
  b.type = "button";
  b.title = "Say whose tones these are: the pair goes in the tone list and this page is read again";
  b.addEventListener("click", () => nameTonesDialog(t, oursNamed(t) ? { ours: true } : {}));
  return b;
}
const TONE_TYPES = [["fire", "Fire"], ["ems", "EMS"], ["police", "Police"], ["other", "Other"]];   // the services
const toneKey = (places, service) => [...new Set(places.map((p) => p.trim().replace(/\s+/g, " ").toLowerCase()))].sort().join("+") + `|${service}`;
// An entity in the tone book (#122): its places (chips over the one canonical list; a new place allowed), its service,
// and a pair's role. Typing an entity's name or alias ("PCVAC", "Port Chester · Rye · Rye Brook · EMS") fills both.
// Ours ticks itself for an entity that is ours. known: GET /api/cad/tones (places, choices). init: {places, service,
// role, ours}. -> {box, places(), service(), role(), ours()}
function tonePicker(known, init = {}) {
  const all = known.places || [];
  const choices = known.choices || [];
  const byName = new Map();
  for (const c of choices) for (const n of [c.name, ...(c.aliases || [])]) byName.set(n.toLowerCase(), c);
  const ours = new Set(choices.filter((c) => c.ours).map((c) => c.key));
  const box = el("div", "tone-picker");
  const placesBox = el("div", "place-pick");
  const chips = el("span", "chips");
  const input = el("input");
  Object.assign(input, { type: "text", maxLength: 60, placeholder: "Place (or an agency's name)", autocomplete: "off", spellcheck: false });
  input.setAttribute("aria-label", "Places");
  const list = el("datalist");
  list.id = `tone-places-${tonePicker.n = (tonePicker.n || 0) + 1}`;
  list.append(...all.map((p) => new Option(p)), ...choices.map((c) => new Option(c.name)));
  input.setAttribute("list", list.id);
  const service = el("select");
  service.setAttribute("aria-label", "Service");
  for (const [k, label] of TONE_TYPES) service.append(new Option(label, k));
  service.value = init.service || "fire";
  const role = el("input");
  Object.assign(role, { type: "text", maxLength: 40, placeholder: "Role (optional: All call, Chiefs …)", value: init.role || "", spellcheck: false });
  role.setAttribute("aria-label", "Role");
  const oursL = el("label", "check");
  const cb = el("input");
  cb.type = "checkbox";
  oursL.append(cb, el("span", "", "Ours"));
  oursL.title = "One of ours (PCFD, Rye Brook): its pages become pending events";
  const val = [...(init.places || [])];
  let touched = false;
  cb.addEventListener("change", () => { touched = true; });
  const fit = () => { if (!touched) cb.checked = !!init.ours || (val.length > 0 && ours.has(toneKey(val, service.value))); };
  const draw = () => {
    chips.replaceChildren(...val.map((p, i) => {
      const c = el("span", "chip place-chip", p);
      const x = el("button", "mini icon quiet", "×");
      x.type = "button";
      x.setAttribute("aria-label", `Remove ${p}`);
      x.addEventListener("click", () => { val.splice(i, 1); draw(); });
      c.append(x);
      return c;
    }));
    fit();
  };
  const add = () => {
    const v = input.value.trim();
    if (!v) return;
    const ent = byName.get(v.toLowerCase());
    if (ent) {                              // an entity by its name or alias: its places and service
      val.splice(0, val.length, ...ent.places);
      service.value = ent.service;
    } else {
      const p = all.find((x) => x.toLowerCase() === v.toLowerCase()) || v;
      if (!val.some((x) => x.toLowerCase() === p.toLowerCase())) val.push(p);
    }
    input.value = "";
    draw();
  };
  input.addEventListener("change", add);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && input.value.trim()) { e.preventDefault(); add(); }
    if (e.key === "Backspace" && !input.value && val.length) { val.pop(); draw(); }
  });
  service.addEventListener("change", fit);
  placesBox.append(chips, input, list);
  box.append(placesBox, service, role, oursL);
  draw();
  return { box, input, places: () => { add(); return [...val]; }, service: () => service.value, role: () => role.value.trim(),
           ours: () => cb.checked };
}
// The small form: one row per unknown pair: its entity (places + service, picked from the tone book or new) and an
// optional role, Ours when it is PCFD's or Rye Brook's; saved to Settings (section tones, audited, exported) and the
// page re-read. opts.ours (a page naming our units, #115): every pair, pre-filled Port Chester / Rye Brook · Fire, to
// check. The tones heard in order: pick an A and a B from them to name a pair the decoder didn't make.
async function nameTonesDialog(t, opts = {}) {
  const pairs = (t.tones || []).filter((x) => opts.ours || !(x.names || []).length);
  const seq = t.tone_seq || [];
  if (!pairs.length && seq.length < 2) return;
  let known = { places: [], choices: [] };
  try { known = await api("GET", "/api/cad/tones"); } catch (e) { /* type the place */ }
  const ov = el("div", "overlay");
  const panel = el("div", "dialog narrow tone-form");
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-modal", "true");
  panel.setAttribute("aria-labelledby", "tone-form-title");
  const head = el("div", "dialog-head");
  head.append(el("h2", "dialog-title", "Name these tones"));
  head.querySelector("h2").id = "tone-form-title";
  const body = el("form", "dialog-body");
  const toneHow = "Each pair goes in the tone book under its places and service; this page is read again";
  const pageLine = el("p", "dim small", `Page ${fmtTime(t.start, true)} ${chName(t)} `);
  if (window.Help && Help.info) pageLine.append(Help.info(toneHow, "How tones are saved")); else pageLine.title = toneHow;
  body.append(pageLine);
  if (opts.ours) body.append(el("p", "warnbox small", `${oursNamedText(t)} · prefilled PC / RB: check which is whose`));
  const prefill = [["Port Chester"], ["Rye Brook"]];
  const box = el("div", "tone-pairs");
  const rows = [];
  const addRow = (x, places) => {
    const row = el("div", "tone-pair");
    const hz = `${Number(x.a_hz).toFixed(1)}/${x.b_hz ? Number(x.b_hz).toFixed(1) : "-"}`;
    const pk = tonePicker(known, { places: places || [], service: "fire", ours: !!(places && opts.ours) });
    row.append(el("span", "mono small", `${hz} Hz` + ((x.names || []).length ? ` (now: ${x.names.join(", ")})` : "")), pk.box);
    box.append(row);
    rows.push({ x, pk, row });
  };
  pairs.forEach((x, i) => addRow(x, opts.ours ? prefill[i] : null));
  body.append(box);
  if (seq.length >= 2) {                // the tones heard, in order: pick an A and a B to name a pair of your own
    const pick = el("div", "tone-seq-pick");
    const tip = el("span", "dim small", "Heard, in order: pick an A, then its B");
    let a = null;
    const btns = seq.map((x) => {
      const b = el("button", "mini mono", `${Number(x.hz).toFixed(1)} (${Number(x.dur).toFixed(1)} s)`);
      b.type = "button";
      b.title = x.role ? `${x.role === "AB" ? "A=B" : x.role} of a pair the decoder made` : "In no pair";
      b.addEventListener("click", () => {
        if (a === null) { a = x; b.setAttribute("aria-pressed", "true"); tip.textContent = `A ${Number(x.hz).toFixed(1)}: now its B`; return; }
        btns.forEach((y) => y.removeAttribute("aria-pressed"));
        addRow({ a_hz: a.hz, b_hz: x === a ? a.hz : x.hz, names: [] }, null);
        a = null;
        tip.textContent = "Added. Pick another A, then its B";
      });
      return b;
    });
    pick.append(tip, ...btns);
    body.append(pick);
  }
  const err = el("p", "error small");
  err.hidden = true;
  const foot = el("div", "dialog-foot");
  const no = el("button", "", "Cancel");
  no.type = "button";
  const yes = el("button", "primary", "Save");
  yes.type = "submit";
  foot.append(no, yes);
  body.append(err, foot);
  panel.append(head, body);
  ov.append(panel);
  document.body.append(ov);
  no.addEventListener("click", () => UI.dialog.close(ov));
  body.addEventListener("submit", async (e) => {
    e.preventDefault();
    const todo = rows.map((r) => ({ ...r, places: r.pk.places() })).filter((r) => r.places.length);
    if (!todo.length) { err.textContent = "Pick a place"; err.hidden = false; if (rows[0]) rows[0].pk.input.focus(); return; }
    try {
      for (const r of todo) {
        await api("POST", "/api/cad/settings/tones", { action: "set", a_hz: r.x.a_hz, b_hz: r.x.b_hz || null, places: r.places,
          service: r.pk.service(), role: r.pk.role(), ours: r.pk.ours(), page: t.id, operator: operator() });
      }
      UI.toast(`Named: ${todo.map((r) => `${r.places.join(" · ")} · ${TONE_TYPES.find(([k]) => k === r.pk.service())[1]}`).join(", ")}`);
      UI.dialog.close(ov);
      txChanged();
    } catch (ex) {
      err.textContent = ex.message;
      err.hidden = false;
    }
  });
  UI.dialog.open(ov, { focus: rows[0] ? rows[0].pk.input : panel.querySelector("button"), onClose: () => ov.remove() });
}

// An incident a transmission (or note) is on: a chip; a click shows that incident (the Radio view: only its
// traffic). Manual links in the warn color.
function evChip(e) {
  const b = el("button", "feed-ev" + (e.why === "manual" ? " manual" : ""), e.number || `#${e.id}`);
  b.type = "button";
  b.dataset.event = e.number || String(e.id);
  b.dataset.iid = String(e.id);
  b.title = `${typeLabel(e.type, e.subtype) || e.type || ""} ${e.address || ""}`.trim()
    + (e.why === "note" ? "" : e.why === "manual" ? `, added${e.unit ? ` by ${opParts(e.unit)[0]}` : ""}`
      : e.why ? `, auto: ${whyText(e.why, e.unit)}` : "");
  return b;
}
// Why the auto-linker put it on (sizeup/cad/comms.py why_text).
function whyText(why, unit) {
  return why === "unit" ? `${unit || "its unit"} assigned`
    : why === "dispatcher" ? `60 Control answering ${unit || "a unit on it"}` : why === "page" ? "the 60 Control page"
    : why === "airport" ? "Airport Incident talkgroup, the open airport event"
    : why === "mention" ? (unit === "address" || unit === "place" ? `names its ${unit}` : `names ${unit || "a unit on it"}`)
    : why === "fireground" ? `its fireground channel ${unit || ""}`.trim()
    : why === "opchannel" ? `on its channel ${unit || ""}`.trim() : why;
}

// ---- a transmission's "⋯" menu (ui.js UI.menu): Add to event ▸, Remove from <each>, Re-transcribe, Copy text ----
// user, 2026-10-08: "how do i remove things from an inc if it was added ... maybe a triple dot on each that lets
// you tab down to 'add it to a specific event' if it wasn't auto added". Adding and removing: dispatchers and
// admins (POST /api/cad/incident/<id>/link | unlink; an auto link removed stays off); Re-transcribe: admins.
function txMenu(t, ctx = {}) {
  return UI.menu.button(`Actions: ${fmtTime(t.start, true)} ${t.rig || t.talker || t.radio_id || "transmission"}`,
                        () => txMenuItems(t), { key: `${ctx.scope || "tx"}:${t.id}` });
}
function txMenuItems(t) {
  const items = [...pageMenuItems(t)], evs = t.events || [];     // a page: "Play with tones" (play alone skips them, #80)
  if (items.length) items.push("-");
  if (canDo("dispatch")) {
    items.push({ label: "Add to event", sub: () => addToPage(t) });
    for (const e of evs) {
      const n = e.number || `#${e.id}`;
      items.push({ label: e.why === "manual" ? `Remove from ${n}` : `Remove from ${n} (auto: ${whyText(e.why, e.unit)})`,
                   run: () => unlinkTx(t, e) });
    }
    items.push("-");
  }
  // a quiet emergency (emLoud: no strip under the header for it, alarm.js): seen / resolved from its row;
  // a mayday heard (the full alarm): resolved from its row too
  const mayday = t.alarm_level === "alarm" && (t.keywords || []).length > 0;
  if (canDo("dispatch") && t.alarm_id && !t.clear_at && (mayday || !emLoud(t))) {
    if (!t.ack_at && !emLoud(t)) items.push({ label: "Acknowledge emergency", run: () => alarmTx(t, "ack") });
    if (t.emergency || mayday) items.push({ label: "All clear", hint: t.emergency ? "ends the emergency window" : "resolved",
                                            run: () => alarmTx(t, "clear") });
    items.push("-");
  }
  if (canDo("platform")) {            // (POST /api/retranscribe: STT spend, a platform admin's)
    const waiting = rerunWaiting(t);
    items.push({ label: waiting ? "Re-transcribing…" : "Re-transcribe", disabled: t.has_audio === false || waiting,
                 hint: t.has_audio === false ? "audio expired" : "", run: () => rerunTx(t) });
  }
  if (canDo("app")) {
    if (window.SttFix) items.push({ label: "Correct transcript", run: () => SttFix.open(t) });   // stt-fix.js
  }
  items.push({ label: "Copy text", disabled: !t.text, run: () => copyText(t) });
  return items;
}
// The open incidents, newest first, the one open on the Dispatch view first ("current"); those it is on: checked.
function addToPage(t) {
  const on = new Set((t.events || []).map((e) => e.id));
  const cur = selected();
  const open = incidents().filter(isOpen).sort((a, b) => (b.created_at || 0) - (a.created_at || 0) || b.id - a.id);
  if (cur && isOpen(cur)) open.sort((a, b) => (b.id === cur.id) - (a.id === cur.id));
  if (!open.length) return [{ label: "No open incidents", disabled: true }];
  return open.map((i) => ({
    label: `${incTitle(i)} ${typeLabel(i.type, i.subtype) || i.type || "No type"}${i.address ? `, ${i.address}` : ""}`,
    hint: cur && i.id === cur.id ? "current" : "", checked: on.has(i.id), disabled: on.has(i.id),
    run: () => linkTx(t, i),
  }));
}
async function alarmTx(t, what) {       // what: "ack" | "clear" (POST /api/cad/alarm/<id>/ack | clear)
  // with more than one alarm up, All clear asks first, by name (alarm.js)
  if (what === "clear" && window.Alarm && !(await Alarm.confirmClear(t.alarm_id, { who: t.rig || t.talker || t.radio_id,
    channel: t.channel, talkgroup: t.talkgroup, at: t.start, text: t.text, drill: t.drill }))) return;
  try {
    await api("POST", `/api/cad/alarm/${t.alarm_id}/${what}`, { operator: operator() });
    UI.toast(what === "ack" ? "Acknowledged" : "All clear", "ok");
  } catch (err) {
    UI.toast(`${what === "ack" ? "Not acknowledged" : "No all clear"}: ${err.message}`, "err");
  }
  txChanged();
}
function txChanged() {                   // a link changed: the Radio view asks again now (the feed and the incident: the state push)
  window.dispatchEvent(new CustomEvent("sizeup:tx-changed"));
}
async function linkTx(t, inc) {
  try {
    await api("POST", `/api/cad/incident/${inc.id}/link`, { traffic_id: t.id, operator: operator() });
    UI.toast(`Added to ${incTitle(inc)}`, "ok");
  } catch (err) {
    UI.toast(`Add failed: ${err.message}`, "err");
  }
  txChanged();
}
async function unlinkTx(t, e) {
  const n = e.number || `#${e.id}`;
  try {
    const r = await api("POST", `/api/cad/incident/${e.id}/unlink`, { traffic_id: t.id, operator: operator() });
    UI.toast(`Removed from ${n}`, "ok", r && r.excluded ? "It won't be added back on its own" : "");
  } catch (err) {
    UI.toast(`Remove failed: ${err.message}`, "err");
  }
  txChanged();
}
async function keepTx(t, iid, undo = false) {
  try {
    await api("POST", `/api/cad/incident/${iid}/keep`, { traffic_id: t.id, undo, operator: operator() });
    UI.toast(undo ? "No longer kept" : "Kept", "ok");
  } catch (err) {
    UI.toast(`Keep failed: ${err.message}`, "err");
  }
  txChanged();
}
async function copyText(t) {
  const text = `${fmtTime(t.start, true)} ${t.rig || t.talker || ""} (${chName(t)}): ${t.text}`;
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {                            // no clipboard API (http, an old browser): a hidden field
    const ta = el("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.className = "sr-only";
    document.body.append(ta);
    ta.select();
    try { document.execCommand("copy"); } catch (_) { /* nothing more to try */ }
    ta.remove();
  }
  UI.toast("Copied", "ok", t.text.length > 80 ? `${t.text.slice(0, 80)}…` : t.text);
}
// Re-transcribe (admins): POST /api/retranscribe {ids}; the row shows busy until its rerun_at passes the time
// it was asked (the station or the hub always answers: changed, same or failed), then says how it went. No
// answer in 45 s: said so. The engine is never named (it's in the logs).
const RERUN_WAIT = new Map();            // transmission id -> {at (server time), timer}
const RERUN_WAIT_MS = 45000;
function rerunWaiting(t) {
  const w = RERUN_WAIT.get(t.id);
  if (!w) return false;
  if ((t.rerun_at || 0) < w.at) return true;
  clearTimeout(w.timer);
  RERUN_WAIT.delete(t.id);
  const res = String(t.rerun_result || "").split("; ")[0];
  setTimeout(() => {                     // after this draw
    if (res === "changed") UI.toast("Updated", "ok", t.text ? (t.text.length > 80 ? `${t.text.slice(0, 80)}…` : t.text) : "");
    else if (res === "same") UI.toast("No change", "info");
    else if (res.startsWith("failed")) UI.toast(`Failed: ${res.replace(/^failed:?\s*/, "") || "unknown"}`, "err");
    else UI.toast("Re-transcribed", "ok");
  });
  return false;
}
async function rerunTx(t) {
  const at = serverNow() - 1;
  let r;
  try {
    r = await apiCall("POST", "/api/retranscribe", { ids: [t.id] });
  } catch (e) {
    UI.toast(`Failed: ${e.message}`, "err");
    return;
  }
  if (!r || !r.queued) { UI.toast("Nothing to re-transcribe", "info", "No recording, or already queued"); return; }
  const timer = setTimeout(() => {
    if (!RERUN_WAIT.has(t.id)) return;
    RERUN_WAIT.delete(t.id);
    UI.toast("No answer from the station", "err", "Re-transcribe · 45 s timeout");
    repaintTx();
  }, RERUN_WAIT_MS);
  RERUN_WAIT.set(t.id, { at, timer });
  repaintTx();
}
function repaintTx() {                   // the rows' busy state changed: draw them again
  cad.txRev++;
  if (cad.state) render();
  txChanged();
}
// An unclear transcript's reason (sizeup/stt_quality.py LABELS): a loop, more words than the clip holds, noise.
const UNCLEAR_SAID = { repeated: "Unclear (repeated)", too_long: "Unclear (too long)", stock_phrase: "Unclear (stock phrase)",
                       filler: "Unclear (stock phrase)",
                       no_words: "Unclear (no words)", not_english: "Unclear (not English)" };
// What a transmission without text says (its status): sizeup/app.py, sizeup/channels.py.
// Pending: which engine has it (the row's model, sizeup/app.py _stt_row): AWS, or whisper after AWS failed.
function sttSaid(t) {
  const m = t.model || "";
  if (t.status === "pending" && m.startsWith("whisper")) return m.startsWith("whisper on the station")
    ? "Transcribing on the station (whisper)" : "Transcribing (whisper)";
  if (t.status === "pending" && m.startsWith("aws-transcribe")) return "Transcribing (AWS)";
  if (t.status === "pending" && m.startsWith("gpu-worker")) return "Transcribing (GPU)";
  if (t.status === "unclear") return UNCLEAR_SAID[t.quality] || "Unclear";   // sizeup/stt_quality.py: the words on hover
  return { no_speech: "Key-up, no speech", no_voice: "Tones only, no message", pending: "Transcribing", remote: "Transcribing on the hub (AWS)", off: "Not transcribed",
           skipped: "Skipped: busy", error: "Transcription failed" }[t.status] || "—";
}
// A note tagged with units ("E63 stated that ..."), as a row among the transmissions.
function noteRow(e) {
  const li = el("li", "rt note");
  const meta = el("div", "meta");
  meta.append(el("span", "t", fmtTime(e.at, true)), el("span", "ek note", "note"));
  for (const u of tagsOf(e)) meta.append(unitChip(u));
  if (e.operator) meta.append(opSpan(e.operator));
  li.append(meta, el("div", "txt", noteText(e)));
  return li;
}
const tagsOf = (e) => (e.units || "").split(",").filter(Boolean);
function unitChip(u) {
  const c = el("button", "unit-tag", u);
  c.type = "button";
  c.title = `Only ${u}`;
  c.dataset.unitFilter = u;
  if (Radio.talkingFor(u)) c.classList.add("talking");
  return c;
}
// "E63 stated that ..." tagged E63 reads "E63 · stated that ...": the tag chip, then the rest.
function noteText(e) {
  const tags = tagsOf(e), m = (e.text || "").match(/^(\S+)\s+(.*)$/s);
  return m && tags.some((u) => u.toLowerCase() === m[1].toLowerCase()) ? m[2] : e.text;
}
async function deleteAudio(inc) {
  if (!inc) return;
  const ref = inc.number || `event ${inc.id}`;
  if (!await UI.confirm(`Delete the radio audio of ${ref} for good? Transcripts stay.`, { ok: "Delete audio" })) return;
  try {
    const r = await api("POST", `/api/cad/incident/${inc.id}/audio/delete`, { operator: operator() });
    UI.toast(`${ref}: ${r.said}`, "info");
  } catch (e) {
    UI.toast(e.message, "err");
  }
}

function renderRadio(inc) {
  const rows = inc.radio;
  show($("#d-radio-card"), Array.isArray(rows));
  if (!Array.isArray(rows)) return;               // a server without the communications log
  if (cad.radioFor !== inc.id) { cad.radioFor = inc.id; cad.radioUnit = ""; }
  const notes = (inc.events || []).filter((e) => e.kind === "note" && e.units);
  const items = [...rows.map((t) => ({ kind: "radio", at: t.start, key: `r:${t.id}`, units: (t.rig || "").split(/,\s*/).filter(Boolean), t })),
                 ...notes.map((e) => ({ kind: "note", at: e.at, key: `n:${e.id}`, units: tagsOf(e), e }))]
    .sort((a, b) => b.at - a.at);
  const assigned = [...(inc.assignments || []).map((a) => a.name), ...(inc.outside || []).map((o) => o.code)];
  const all = [...new Set([...assigned, ...items.flatMap((x) => x.units)])];
  const u = cad.radioUnit;
  renderChannels(inc);
  const filtered = u ? items.filter((x) => x.units.includes(u)) : items;
  // on the incident's operating channel only (opchannel.py): folded under the channel, after the rest
  const onChan = filtered.filter((x) => x.kind === "radio" && x.t.why === "opchannel");
  const shownItems = filtered.filter((x) => !(x.kind === "radio" && x.t.why === "opchannel"));
  const nr = items.filter((x) => x.kind === "radio").length, nn = items.length - nr;
  setText($("#d-radio-sum"), [nr ? `${nr} TX` : "", nn ? `${nn} note${nn === 1 ? "" : "s"}` : ""].filter(Boolean).join(" / "));
  show($("#d-radio-del"), !BOARD && canDo("platform") && rows.some((t) => t.has_audio));
  $("#d-radio-all").href = `#radio?event=${encodeURIComponent(inc.number || inc.id)}` + (u ? `&unit=${encodeURIComponent(u)}` : "");
  const bar = $("#d-radio-units"), sig = JSON.stringify([all, u, all.map(talkSig)]);
  if (bar._sig !== sig) {
    bar._sig = sig;
    const mk = (code, text) => {
      const b = el("button", "mini uf" + (code === u ? " on" : "") + (code && Radio.talkingFor(code) ? " talking" : ""), text);
      b.type = "button";
      b.dataset.unitFilter = code;
      b.setAttribute("aria-pressed", String(code === u));
      return b;
    };
    bar.replaceChildren(mk("", "All"), ...all.map((c) => mk(c, c)));
    show(bar, all.length > 0);
  }
  const one = {
    key: (x) => x.key,
    sig: (x) => x.kind === "radio" ? JSON.stringify([x.t.text, x.t.fixed_text, x.t.atc_text, x.t.atc_weak, x.t.atc_snaps, x.t.status, x.t.rig, x.t.why, x.t.link_kept, x.t.has_audio, talkSig(x.t.rig),
                                                     x.t.talker, x.t.radio_id, x.t.voice, x.t.id_says,   // a Radio IDs label, as named now
                                                     x.t.alt_text, x.t.rerun_at, (x.t.events || []).map((e) => [e.id, e.why]), cad.txRev,
                                                     emSig(x.t), atcSig(x.t)])
      : JSON.stringify([x.e.text, x.e.units]),
    fill: (li, x) => {
      const n = x.kind === "radio" ? radioRow(x.t, { scope: "inc", current: inc.id }) : noteRow(x.e);
      li.className = n.className;
      li.replaceChildren(...n.childNodes);
    },
    tx: (x) => x.t,
  };
  // HPN Tower's exchanges (#252) fold into one row each
  syncList($("#d-radio"), atcExchanges(shownItems, (x) => (x.kind === "radio" ? x.t : null)), {
    key: (g) => (g.kind === "xch" ? `x:${g.id}` : one.key(g.x)),
    sig: (g) => (g.kind === "xch" ? exchangeSig(g, one) : one.sig(g.x)),
    make: () => el("li"),
    fill: (li, g) => (g.kind === "xch" ? fillExchange(li, g, one) : one.fill(li, g.x)),
    empty: "None",
  });
  const fold = $("#d-radio-onchan");
  if (fold._for !== inc.id) { fold._for = inc.id; fold.open = false; }
  const names = [...new Set(onChan.map((x) => x.t.link_unit).filter(Boolean))];
  setText(fold.querySelector("summary"), `On ${names.join(", ") || "its channel"} · ${onChan.length}`);
  fold.title = "Heard on this incident's channel; not tied to it by unit or words";
  syncList($("#d-radio-onchan-list"), onChan, { key: one.key, sig: one.sig, make: () => el("li"), fill: one.fill, empty: "" });
  show(fold, onChan.length > 0);
}
// The incident's operating channels (sizeup/cad/opchannel.py): the county talkgroup it is worked on, when not ours.
// One chip each (how it was found on hover), ✕ to take one off, "+ Channel" to add one (dispatchers and admins).
const CHAN_FROM = { dispatch: "said on dispatch", feed: "the CAD feed", units: "its units' radios", manual: "added" };
function renderChannels(inc) {
  const box = $("#d-radio-chan");
  const list = inc.channels || [], edit = !BOARD && canDo("dispatch") && inc.status !== "dismissed";
  const choices = ((cad.state && cad.state.op_channels) || []).filter((c) => !list.some((x) => x.tg === c.tg));
  const sig = JSON.stringify([inc.id, list, edit, choices.map((c) => c.tg)]);
  if (box._sig === sig) return;
  box._sig = sig;
  const out = [];
  for (const c of list) {
    const chip = el("span", "chip", c.name);
    chip.title = `Channel since ${fmtTime(c.since, true)}: ${CHAN_FROM[c.source] || c.source}${c.operator ? ` (${c.operator})` : ""}`;
    out.push(chip);
    if (edit) {
      const x = el("button", "mini auto-undo", "✕");
      x.type = "button";
      x.title = `Remove channel ${c.name}`;
      x.setAttribute("aria-label", x.title);
      x.addEventListener("click", () => setChannel(inc, c.tg, true));
      out.push(x);
    }
  }
  if (edit && choices.length && (inc.status !== "closed" || list.length)) {
    const b = UI.menu.button("Add a channel", () => choices.map((c) => ({ label: c.name, run: () => setChannel(inc, c.tg, false) })),
                             { key: `inc-chan:${inc.id}` });
    b.classList.remove("icon");
    b.replaceChildren("+ Channel");
    out.push(b);
  }
  box.replaceChildren(...out);
  show(box, out.length > 0);
}
async function setChannel(inc, tg, remove) {
  try {
    await api("POST", `/api/cad/incident/${inc.id}/channel`, { talkgroup: tg, remove, operator: operator() });
  } catch (err) {
    UI.toast(`Channel: ${err.message}`, "err");
  }
  txChanged();
}
// An incident chip on a transmission (the feed, an incident's radio list): that incident. (The Radio view
// filters to it instead: radio-view.js.)
document.addEventListener("click", (e) => {
  const c = e.target.closest && e.target.closest(".feed-ev[data-iid]");
  if (!c || c.closest("#radio-view") || BOARD) return;
  const id = Number(c.dataset.iid);
  if (incidents().some((i) => i.id === id)) selectIncident(id); else openFromRecords(id);
});
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-unit-filter]");
  if (!b || !b.closest("#d-body")) return;
  cad.radioUnit = cad.radioUnit === b.dataset.unitFilter ? "" : b.dataset.unitFilter;
  renderRadio(selected());
  $("#d-radio-card").scrollIntoView({ behavior: "smooth", block: "nearest" });
});

// Status buttons (the old console's): one per status in the data file; out of service and
// unmanned ask why first (optional), right there.
// On the board, a working status (dispatched, acknowledged, responding, on location...) asks which
// call: the unit's current one preselected, the other open calls, or none. Moving it takes it off
// the old call (noted on both).
// The open incident whose page is showing (the right panel's statuses and adds go on it); none on Overview
function pageInc() {
  const inc = !BOARD && viewTab() === "dispatch" && cad.sel != null && selected();   // not the Radio / Search / Intel tabs
  return inc && ["pending", "active"].includes(inc.status) ? inc : null;
}
// "Add to incident" from a unit's card: the centre "+ Add unit"'s server action (attach, first status: Responding)
async function addUnitTo(u, inc) {
  const status = (addStatuses([u])[0] || {}).code;
  const op = operator();
  if (!op) { UI.toast("Enter operator name (top right)", "err"); return; }
  if (!status) return;
  if (awayOn(u, inc.id) && !await UI.confirm(`${u.name} is on ${u.incident_number || "another call"}. Move it here?`,
    { ok: "Move", danger: false })) return;
  try {
    const r = await api("POST", `/api/cad/incident/${inc.id}/attach`, { unit_ids: [u.id], status, operator: op });
    if (r.moved && r.moved.length) UI.toast(`Moved ${r.moved.join(", ")}`, "info");
  } catch (e) { UI.toast(e.message, "err"); }
}
function callPicker(u, where, box) {
  const now = unitById(u.id) || u;
  const adding = !!cad.pick.add;
  const st = adding ? null : unitStatus(cad.pick.status);
  const form = el("form", "ask row pick");
  const sel = el("select");
  const open = incidents().filter((i) => ["pending", "active"].includes(i.status));
  let n = 0;
  const add = (value, text) => { const o = el("option", "", text); o.value = String(value); sel.append(o); n++; };
  if (adding) {     // "Add to incident" off an incident page: the open calls it isn't on
    for (const i of open) if (!onCall(now, i.id)) add(i.id, `${incTitle(i)} ${typeLabel(i.type, i.subtype) || "No type"}, ${i.address || ""}`);
  }
  const cur = !adding && !now.placeholder && open.find((i) => i.id === now.incident_id);   // a placeholder: only calls it isn't on
  // then the incident being worked (#219: a status from the right column goes on it), then the other open calls
  const sel0 = !adding && !cur && !(now.placeholder && onCall(now, cad.sel)) && open.find((i) => i.id === cad.sel);
  if (cur) add(cur.id, `${incTitle(cur)} ${typeLabel(cur.type, cur.subtype) || "No type"}, ${cur.address || ""} (current)`);
  if (sel0) add(sel0.id, `${incTitle(sel0)} ${typeLabel(sel0.type, sel0.subtype) || "No type"}, ${sel0.address || ""} (this incident)`);
  for (const i of adding ? [] : open) {
    if (i !== cur && i !== sel0 && !(now.placeholder && onCall(now, i.id))) add(i.id, `${incTitle(i)} ${typeLabel(i.type, i.subtype) || "No type"}, ${i.address || ""}`);
  }
  const agency = !!agencySet(now);
  if (!adding && !agency && !now.placeholder) add(0, "No call");   // another agency's unit or a placeholder: only ever on a call
  if (!n) {
    box.append(el("span", "dim small", "No open call"));
    return box;
  }
  const ok = el("button", "mini on", adding ? "Add" : statusLabel(now, st.code));
  ok.type = "submit";
  if (st) statusColors(ok, st);
  const cancel = el("button", "mini", "Cancel");
  cancel.type = "button";
  cancel.addEventListener("click", (e) => { e.stopPropagation(); cad.pick = null; render(); });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const status = cad.pick.status, iid = Number(sel.value);
    cad.pick = null;
    if (adding) { const inc = incidents().find((i) => i.id === iid); render(); if (inc) await addUnitTo(now, inc); return; }
    try {
      await api("POST", `/api/cad/unit/${u.id}/status`, { status, incident_id: iid, operator: operator() });
    } catch (err) { UI.toast(err.message, "err"); }
  });
  form.addEventListener("click", (e) => e.stopPropagation());
  form.append(el("span", "small", adding ? `${now.name || ""} to` : `${now.name || ""} ${agency ? statusLabel(now, st.code) : st.code} on`), sel, ok, cancel);
  box.append(form);
  setTimeout(() => { if (document.activeElement !== sel) sel.focus(); }, 0);
  return box;
}

function statusButtons(u, where) {
  const box = el("div", "ubtns");
  if (where === "board" && cad.pick && cad.pick.uid === u.id) return callPicker(u, where, box);
  if (cad.ask && cad.ask.uid === u.id && cad.ask.where === where) {
    const st = unitStatus(cad.ask.status);
    const form = el("form", "ask row");
    const input = el("input");
    input.type = "text";
    input.maxLength = 200;
    input.placeholder = "Reason (optional)";
    input.value = cad.ask.text || "";
    input.addEventListener("input", () => { cad.ask.text = input.value; });
    const ok = el("button", "mini on", st.name);
    ok.type = "submit";
    statusColors(ok, st);
    const cancel = el("button", "mini", "Cancel");
    cancel.type = "button";
    cancel.addEventListener("click", (e) => { e.stopPropagation(); cad.ask = null; render(); });
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      const status = cad.ask.status;
      cad.ask = null;
      setUnitStatus(u.id, status, input.value.trim());
    });
    form.addEventListener("click", (e) => e.stopPropagation());
    form.append(input, ok, cancel);
    box.append(form);
    setTimeout(() => { if (document.activeElement !== input) input.focus(); }, 0);
    return box;
  }
  const who = { ...(unitById(u.id) || {}), ...u };     // its status set (another agency's unit) from either
  for (const s of statusChoices(who, where)) {
    if (where === "inc" && s.code === u.status) continue;
    if (s.retired) continue;
    // Incident command is one unit's per event (the server moves it): on the event, "Take command" when another has it.
    const take = where === "inc" && u.cmd && s.code === L().command_status;
    const b = el("button", "mini" + (s.code === u.status ? " on" : ""), take ? "Take command" : statusLabel(who, s.code));
    statusColors(b, s);
    b.title = take ? `Command from ${u.cmd}` : s.code;
    b.disabled = s.code === u.status;
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      if (s.role === "oos") { cad.ask = { uid: u.id, status: s.code, where, text: "" }; render(); }
      else if (where === "board" && s.role !== "free" && pageInc()) {
        const inc = pageInc();
        (awayOn(who, inc.id) ? UI.confirm(`${who.name} is on ${who.incident_number || "another call"}. Move it here?`, { ok: "Move", danger: false }) : Promise.resolve(true))
          .then((ok) => { if (ok) setUnitStatus(u.id, s.code, "", undefined, inc.id); });
      }   // on an incident page: that call, no picker
      else if (where === "board" && s.role !== "free") { cad.pick = { uid: u.id, status: s.code }; render(); }
      else if (where === "board" && who.placeholder && (who.incident_ids || []).length) {
        const n = who.incident_ids.length;
        UI.confirm(`${who.name}: ${statusLabel(who, s.code)} clears it from ${n} call${n === 1 ? "" : "s"}.`, { ok: statusLabel(who, s.code) })
          .then((ok) => { if (ok) setUnitStatus(u.id, s.code, "", onCall(who, cad.sel) ? cad.sel : undefined); });
      } else setUnitStatus(u.id, s.code, "", where === "inc" ? u.iid : undefined);
    });
    box.append(b);
  }
  if (where === "board" && !who.placeholder && who.response !== "agency" && roleOf(who.status) !== "oos") {
    const inc = pageInc();
    if (!inc || !onCall(who, inc.id)) {
      const add = el("button", "mini", "Add to incident");
      add.type = "button";
      add.title = inc ? `Add ${who.name} to ${incTitle(inc)}` : `Add ${who.name} to an open incident`;
      add.addEventListener("click", (e) => {
        e.stopPropagation();
        if (inc) addUnitTo(who, inc);
        else { cad.pick = { uid: u.id, status: "", add: true }; render(); }
      });
      box.append(add);
    }
  }
  return box;
}

// On an incident only the next steps (cad_lists.json status_flow, sent per assignment as `next`):
// Dispatched -> Responding, On location, Available, Out of service ... The board offers every status;
// another agency's unit, its set's (#219: EMS, PD, ConEd ... like our rigs; a keyholder Notified ... Done).
function statusChoices(u, where) {
  const all = L().unit_statuses || [];
  const set = agencySet(u);
  const only = ((L().agency_status_sets || {}).third_party_only) || [];     // DO: a third party's only
  let mine = set ? set.statuses.map((c) => all.find((s) => s.code === c)).filter(Boolean) : all.filter((s) => !only.includes(s.code));
  if (u.placeholder) return mine.filter((s) => s.code === u.quarters);   // in quarters only: the county assigns it
  if (where !== "inc") return mine;
  const flow = L().status_flow || {};
  const next = u.next || (!set && (flow[u.status] || flow["*"]));
  if (!next) return mine;                              // a server without the flow: as before
  return next.map((c) => all.find((s) => s.code === c)).filter((s) => s && (set || !only.includes(s.code)));
}
// Follow a rig on the map (#358, cadmap.js): its unit-board row and its row on an incident, while it is on the map;
// hovering (or focusing) either row rings it wider there. Only on a map already on screen: never a view switch (a new
// call's draft, an edit form); no map showing it: the button flashes instead.
// a department placeholder (DPT239 ...: its unit row's placeholder flag, #400; mapview.is_placeholder) is never followed
// nor recommended (#384); it may still be on an incident's assigned list
function placeholderUnit(name) {
  const u = ((cad.state && cad.state.units) || []).find((x) => x.name === name);
  return !!(u && u.placeholder);
}
const onMap = (name) => !placeholderUnit(name) && !!(window.CadMap && CadMap.onMap && CadMap.onMap(name));
const FLASH_MS = 1200;
function followBtn(name) {
  const b = el("button", "mini quiet u-follow");
  b.type = "button";
  b.title = `Follow ${name} on the map`;
  b.setAttribute("aria-label", b.title);
  b.append(Icon("locate"));
  b.addEventListener("click", (e) => {
    e.stopPropagation();
    if (CadMap.followUnit(name)) return;
    b.classList.add("nomap");
    b.title = "No map on screen";
    setTimeout(() => { b.classList.remove("nomap"); b.title = `Follow ${name} on the map`; }, FLASH_MS);
  });
  return b;
}
let hoveredRow = null;                 // the row whose rig is ringed wider (cleared when that row goes)
function hoverRig(li) {
  const on = () => { if (li._rig && window.CadMap && CadMap.hoverUnits) { hoveredRow = li; CadMap.hoverUnits([li._rig]); } };
  const off = () => { if (hoveredRow === li) hoveredRow = null; if (window.CadMap && CadMap.hoverUnits) CadMap.hoverUnits([]); };
  li.addEventListener("mouseenter", on);
  li.addEventListener("mouseleave", off);
  li.addEventListener("focusin", on);
  li.addEventListener("focusout", (e) => { if (!e.relatedTarget || !li.contains(e.relatedTarget)) off(); });
}
function dropGoneHover() {             // after a redraw: the hovered row removed (or its rig off it): no ring left behind
  if (hoveredRow && (!hoveredRow.isConnected || !hoveredRow._rig)) {
    hoveredRow = null;
    if (window.CadMap && CadMap.hoverUnits) CadMap.hoverUnits([]);
  }
}
function talkSig(name) {
  const t = Radio.talkingFor(name);
  return t ? `${t.key}|${t.ended ? 1 : 0}` : "";
}

// Another department's unit on the call (mutual aid, sizeup/cad/outside.py), after ours: never one of ours (no status
// buttons, reminders, map or follow). "MA · <department>"; "radio" when only heard, not on the county's list.
function outsideRow(li, a) {
  li.className = "ou other" + (a.cleared_at ? " cleared" : "");
  li._rig = "";
  delete li.dataset.remUnit; delete li.dataset.remChip; delete li.dataset.rem;
  const head = el("div", "ouh");
  head.append(el("b", "", a.name));
  const ma = el("span", "chip dept", a.department ? `MA · ${a.department}` : "MA");
  ma.title = `Mutual aid${a.department ? ` · ${a.department}` : ""}${a.name !== a.code ? ` (${a.code})` : ""}: not on our boards`;
  head.append(ma);
  if (a.via === "radio") {
    const r = el("span", "chip radio", "radio");
    r.title = `From radio ${fmtTime(a.assigned_at, true)}: heard on this call, not on the county's list`;
    head.append(r);
  }
  const times = el("span", "dim small times");
  times.append(...[["Disp", a.dispatched_at], ["Resp", a.enroute_at], ["OnLoc", a.onscene_at], ["Cmd", a.command_at],
    ["Clr", a.cleared_at]].filter(([, t]) => t).map(([k, t]) => el("span", "", `${k} ${fmtTime(t, true)}`)));
  head.append(times, el("span", "spacer"));
  const talk = !a.cleared_at && Radio.talkingFor(a.code);
  if (talk) head.append(el("span", "talk-badge", `${talk.ended ? "Ended" : "TX"} ${chName(talk)}`));
  li.replaceChildren(head);
}
function renderOnUnits(inc) {
  const gone = (a, b) => (!!a.cleared_at - !!b.cleared_at);
  const rows = [...(inc.assignments || []).slice().sort(gone),
                ...(inc.outside || []).slice().sort(gone).map((o) => ({ ...o, outside: true }))];
  const cmd = rows.filter((a) => !a.outside && !a.cleared_at && a.status === L().command_status).map((a) => a.name).join(", ");
  setText($("#d-cmd"), cmd ? `Command: ${cmd}` : "");
  syncList($("#d-units"), rows, {
    key: (a) => (a.outside ? `o${a.id}` : String(a.id)),
    sig: (a) => (a.outside ? JSON.stringify(["o", a.name, a.department, a.via, a.dispatched_at, a.enroute_at, a.onscene_at,
      a.command_at, a.cleared_at, talkSig(a.code)]) : JSON.stringify([a.status, a.assumed, a.dispatched_at, a.enroute_at, a.onscene_at, a.cleared_at, cad.listSig.length, cmd,
      (a.next || []).join(), (a.return || []).join(), talkSig(a.name), window.DispatchMode ? DispatchMode.sig(inc, a) : "",
      cad.ask && cad.ask.uid === a.unit_id && cad.ask.where === "inc" ? cad.ask.status : null, !a.cleared_at && onMap(a.name)])),
    make: () => { const li = el("li", "ou"); hoverRig(li); return li; },
    fill: (li, a) => {
      if (a.outside) { outsideRow(li, a); return; }
      li.className = "ou" + (a.cleared_at ? " cleared" : a.assumed ? " asm" : "");
      li._rig = a.cleared_at ? "" : a.name;
      if (a.cleared_at) { delete li.dataset.remUnit; delete li.dataset.remChip; delete li.dataset.rem; }
      else { li.dataset.remUnit = a.name; li.dataset.remChip = ""; }     // "DP 6 min" (reminders.js)
      const head = el("div", "ouh");
      head.append(el("b", "", a.name));
      if (!a.cleared_at) head.append(lighter(statusChip(a.status, agencySet(a) ? statusLabel(a, a.status) : undefined), a), el("span", "rem-slot"));
      const ac = window.DispatchMode && DispatchMode.unitChip(inc, a, autoDeps());      // set automatically (#311)
      if (ac) head.append(ac);
      const times = el("span", "dim small times");
      times.append(...[["Disp", a.dispatched_at], ["Resp", a.enroute_at], ["OnLoc", a.onscene_at], ["Clr", a.cleared_at]]
        .filter(([, t]) => t).map(([k, t]) => el("span", "", `${k} ${fmtTime(t, true)}`)));
      head.append(times, el("span", "spacer"));
      const talk = !a.cleared_at && Radio.talkingFor(a.name);
      if (talk) head.append(el("span", "talk-badge", `${talk.ended ? "Ended" : "TX"} ${chName(talk)}`));
      if (!a.cleared_at && onMap(a.name)) head.append(followBtn(a.name));
      if (!a.cleared_at && isOpen(inc)) {
        head.append(statusButtons({ id: a.unit_id, status: a.status, next: a.next, cmd: cmd !== a.name && cmd,
          status_set: a.status_set || "", iid: inc.id }, "inc"));
      }
      else if (a.cleared_at && isOpen(inc) && (a.return || []).length) head.append(returnButtons(inc, a));
      li.replaceChildren(head);
    },
    empty: "None",
  });
  dropGoneHover();
}

function playForEvent(inc, e) {
  if (e.kind !== "dispatch") return null;
  const d = (inc.dispatches || []).find((x) => Math.abs(x.at - e.at) < 0.001);
  return d && d.has_audio ? d.id : null;
}
const EVENT_KINDS = { note: "comment", status: "status", system: "system", attach: "attached", prealert: "pre-alert", feed: "CAD feed", reopened: "reopened", alarm: "EMERGENCY", auto: "auto" };
// The latest entry, one line, for the folded Timeline's header: "19:34:21 status · 2392 on location"
function eventLine(e) {
  const text = e.kind === "note" && e.units ? noteText(e) : e.text;
  return `${fmtTime(e.at, true)} ${EVENT_KINDS[e.kind] || e.kind}${e.label ? ` (${e.label})` : ""} · ${(text || "").replace(/\s+/g, " ").trim()}`;
}
// A line recorded after the close or by a quiet edit (events.label): a muted chip, who and when in its hover; never
// read as a live change (the comments box's "New" skips it).
function labelChip(e) {
  if (!e.label) return null;
  const c = el("span", "chip ev-label", e.label);
  c.title = `${e.label === "after close" ? "Recorded after the event closed" : "Quiet edit: the record put right"}`
    + ` · ${opParts(e.operator || "")[0] || "?"} ${fmtRecv(e.at)} · not a live change`;
  return c;
}
// The Timeline fold, remembered per browser like Closed 24h (#107): "1" open, else folded.
function timelineFold(open) {
  if (open === undefined) return store("sizeup.cad.timelineOpen") === "1";
  cad.timelineOpen = open;
  store("sizeup.cad.timelineOpen", open ? "1" : "0");
  const inc = selected();
  if (inc) renderEvents(inc);
}
// An entry's text: a dispatch's play button, a note's unit tags (chips that show that unit's radio) and its "@places"
// (chips that show the spot); the Timeline's and the comments box's.
function eventTxt(inc, e) {
  const txt = el("div", "txt");
  const did = playForEvent(inc, e);
  if (did) {
    const b = Icon.play(el("button", "play mini"));
    b.title = "Play";
    playBtn(b, `/api/cad/dispatch/${did}.wav`);
    txt.append(b);
  }
  if (e.kind === "note" && e.units) {
    for (const u of tagsOf(e)) txt.append(unitChip(u), document.createTextNode(" "));
    txt.append(...noteNodes(e, noteText(e)));
  } else txt.append(...(e.kind === "note" ? noteNodes(e, e.text) : [document.createTextNode(e.text)]));
  return txt;
}
function renderEvents(inc) {
  // Folded to start: the count and the latest entry in the header, the list hidden; comments are typed up top (#221)
  const events = inc.events || [], last = events[events.length - 1], open = cad.timelineOpen;
  $("#d-timeline").classList.toggle("open", open);
  $("#d-events-toggle").setAttribute("aria-expanded", String(open));
  setText($("#d-events-n"), events.length ? `· ${events.length}` : "");
  setText($("#d-events-last"), last ? eventLine(last) : "");
  show($("#d-events-last"), !open && !!last);
  show($("#d-events"), open);
  syncList($("#d-events"), events.slice().reverse(), {
    key: (e) => String(e.id),
    sig: (e) => `${e.id}|${e.units || ""}|${e.label || ""}|${window.DispatchMode ? DispatchMode.sig(inc, e.id) : ""}|${playForEvent(inc, e) || ""}`,
    make: () => el("li", "ev"),
    fill: (li, e) => {
      const meta = el("div", "meta");
      meta.append(el("span", "t", fmtTime(e.at, true)), el("span", `ek ${e.kind}`, EVENT_KINDS[e.kind] || e.kind));
      if (e.operator) meta.append(opSpan(e.operator));
      const ac = window.DispatchMode && DispatchMode.eventChip(inc, e, autoDeps());    // automatic: its source, undo (#311)
      if (ac) meta.append(ac);
      const lc = labelChip(e);
      if (lc) meta.append(lc);
      li.classList.toggle("ev-late", !!e.label);
      li.replaceChildren(meta, eventTxt(inc, e));
    },
    empty: "None",
  });
}

// ---- the comments box (#221) ------------------------------------------------------------------
// Dispatcher, 2026-11: "move timeline up higher to see all the comments. Like where it says Zone 1 - General at the
// top ... scroll down in a box there with a typing area". Under the caller line: the event's remarks first (the
// call-taker's, or the 60 Control page's: who took it, at the call's time), then every comment (kind "note": typed
// here, or tagged with a unit, "E63 stated that ...") in time order, the newest at the bottom, each with its time
// (the console's zone), who and the text. "Everything" mixes in the Timeline's other entries (statuses, dispatches,
// system); the Timeline below stays as it was. Nothing new by the second (#146): the rows are synced on the state
// push like the Timeline's, and the box scrolls only when they change.
const CMTS_SLACK = 24;          // px from the bottom that still counts as "at the newest"
function commentsAll(on) {      // the "Comments / Everything" choice, remembered per browser like the Timeline's fold
  if (on === undefined) return store("sizeup.cad.commentsAll") === "1";
  cad.commentsAll = on;
  store("sizeup.cad.commentsAll", on ? "1" : "0");
  const inc = selected();
  if (inc) renderComments(inc);
}
function commentItems(inc, all) {
  const events = inc.events || [];
  const made = events.find((e) => e.kind === "created" || e.kind === "accepted");
  const who = (made && made.operator) || (inc.source && inc.source !== "manual" ? inc.source : "");
  const system = inc.notice && inc.notice_info && inc.source !== "manual";     // a feed's own "event ... (none)" line
  const first = inc.remarks && !system ? [{ id: "remarks", kind: "remarks", at: inc.created_at, operator: who, text: inc.remarks }] : [];
  return [...first, ...events.filter((e) => all || e.kind === "note")];
}
const cmtsAtEnd = (box) => box.scrollHeight - box.scrollTop - box.clientHeight <= CMTS_SLACK;
// After the rows change: follow the newest (a new event or choice starts there, and so does a box the reader left at
// the bottom), else stay where the reader scrolled up to and say something came in (true: show "New").
function cmtsFollow(box, fresh, grew) {
  if (fresh) box._follow = true;
  if (box._follow !== false) {
    if (!cmtsAtEnd(box)) box.scrollTop = box.scrollHeight;
    return false;
  }
  return grew;
}
function renderComments(inc) {
  const list = $("#d-cmts-list"), all = cad.commentsAll, items = commentItems(inc, all);
  const n = items.filter((e) => e.kind === "note").length;
  setText($("#d-cmts-n"), n ? `· ${n}` : "");
  $("#d-cmts-only").setAttribute("aria-pressed", String(!all));
  $("#d-cmts-all").setAttribute("aria-pressed", String(all));
  const live = items.filter((e) => !e.label);       // a labelled line (after close, quiet edit) is never "New"
  const view = `${inc.id}|${all}`, last = live.length ? String(live[live.length - 1].id) : "";
  const fresh = list._view !== view, grew = !fresh && last !== list._last;
  list._view = view;
  list._last = last;
  syncList(list, items, {
    key: (e) => String(e.id),
    sig: (e) => `${e.id}|${e.units || ""}|${e.label || ""}|${e.kind === "remarks" ? `${e.text}|${e.operator}` : ""}|${playForEvent(inc, e) || ""}`,
    make: (e) => el("li", `cm${e.kind === "remarks" ? " cm-remarks" : e.kind === "note" ? "" : " cm-sys"}${e.label ? " ev-late" : ""}`),
    fill: (li, e) => {
      const meta = el("div", "meta");
      meta.append(el("span", "t", fmtTime(e.at, true)));
      if (e.kind !== "note") meta.append(el("span", `ek ${e.kind}`, e.kind === "remarks" ? "remarks" : EVENT_KINDS[e.kind] || e.kind));
      if (e.operator) meta.append(opSpan(e.operator));
      const lc = labelChip(e);
      if (lc) meta.append(lc);
      li.replaceChildren(meta, e.kind === "remarks" ? el("div", "txt", e.text) : eventTxt(inc, e));
    },
    empty: all ? "Nothing yet" : "No comments yet",
  });
  if (cmtsFollow(list, fresh, grew)) show($("#d-cmts-new"), true);
  else if (fresh || list._follow !== false) show($("#d-cmts-new"), false);
  const ph = canDo("dispatch") ? "Comment: Enter adds, Shift+Enter a new line  (@E63 tags a unit, @ a place)"
    : "View only: comments need a dispatcher";
  if ($("#note-text").placeholder !== ph) $("#note-text").placeholder = ph;
}

const DISPATCH_KINDS = { dispatch: "dispatch", "add-on": "add-on", upgrade: "upgrade" };
function renderDispatches(inc) {
  show($("#d-dispatches-card"), (!inc.notice && handDispatch()) || (inc.dispatches || []).length > 0);
  syncList($("#d-dispatches"), (inc.dispatches || []).slice().reverse(), {
    key: (d) => String(d.id),
    sig: (d) => `${d.id}|${d.audio || ""}|${d.has_audio}|${d.audio_note || ""}|${d.transmitted}`,   // its voice comes after it (#426)
    make: () => el("li", "dp"),
    fill: (li, d) => {
      const meta = el("div", "meta");
      meta.append(el("span", "t", fmtTime(d.at, true)), el("span", `ek ${d.kind === "upgrade" ? "upgrade" : "dispatch"}`,
        DISPATCH_KINDS[d.kind] || d.kind || "dispatch"), d.operator ? opSpan(d.operator) : el("span", "", ""),
      el("span", "", d.channel ? chName({ channel: d.channel }) : ""));
      const tx = el("span", d.transmitted ? "txd" : "notx", d.transmitted ? "Transmitted" : "Not transmitted");
      if (!d.transmitted && d.tx_note) tx.title = d.tx_note;
      meta.append(tx);
      const row = el("div", "row");
      if (d.has_audio) {
        const b = Icon.play(el("button", "play"));
        b.title = "Play";
        playBtn(b, `/api/cad/dispatch/${d.id}.wav`);
        row.append(b);
      }
      row.append(el("div", "txt", d.text));
      li.replaceChildren(meta, row);
      if (d.remarks) li.append(el("div", "small", `Remarks: ${d.remarks}`));
      if (d.tones) li.append(el("div", d.tones.includes("not set") ? "warn small" : "dim small", `Tones: ${d.tones}`));
      if (d.audio === "pending") li.append(voicePending(el("div", "dim small")));
      else if (d.audio_note) li.append(el("div", "dim small", d.audio_note));
    },
    empty: "None",
  });
}

// ---- recommendation / preview / dispatch / upgrade ----------------------------------------------

// 60 Control dispatching (#311): the county dispatches. The Dispatch card (run card, Preview, Dispatch, Upgrade) shows
// only in PCFD mode, and the server refuses a dispatch otherwise (automode.hand_dispatch). No mode in the state: hidden.
function handDispatch() {
  const st = cad.state && cad.state.dispatch_mode;
  return !!st && st.mode === "pcfd";
}
// The server's refusal (the mode switched before this page heard): a toast, since the card hides with the next push.
function handRefused(msg) {
  if (/^60 Control dispatching/.test(msg || "")) UI.toast(msg, "err");
}

// The Dispatch card and the Dispatches log, on every render: they follow the mode live (the state push), no reload.
function renderDispatchCard(inc, open) {
  const hand = handDispatch();
  if (!hand) show($("#upgrade-form"), false);
  show($("#d-dispatch"), open && !inc.notice && hand);
  if (hand && cad.hand === false) setTimeout(() => recommend(), 0);   // switched to PCFD: the run card
  cad.hand = hand;
  renderDispatchBox(inc);
  renderDispatches(inc);
}

async function recommend(typ, sub) {
  // By id, not from the last push: a just-created incident isn't in the state yet.
  const iid = cad.sel, inc = selected();
  if (!handDispatch()) { cad.rec = null; return; }
  if (iid === null || (inc && (!isOpen(inc) || inc.notice))) { cad.rec = null; if (inc) renderDispatchBox(inc); return; }
  const body = typ ? { type: typ, subtype: sub || "" } : {};
  const prev = cad.rec && cad.rec.iid === iid ? cad.rec : null;
  const seq = cad.recSeq = (cad.recSeq || 0) + 1;
  try {
    const r = await api("POST", `/api/cad/incident/${iid}/recommend`, body);
    if (cad.sel !== iid || seq !== cad.recSeq) return;      // another answer is later: this one is stale
    r.units = (r.units || []).filter((u) => !placeholderUnit(u.name));    // never recommended (#384; the hub's too)
    cad.rec = { iid, ...r, checked: new Set(r.units.map((u) => u.id)), extra: [], forType: typ || "" };
    syncFull(selected() || inc, prev, cad.rec);             // the state as it is now, not as it was when asked
    if (!typ && $("#r-full").checked) fullChanged();
  } catch (e) {
    cad.rec = { iid, units: [], unfilled: [], already: [], card: null, note: "", checked: new Set(), extra: [], error: e.message };
  }
  cad.rec.sig = null;
  renderDispatchBox(selected());
}

// A card with the full department ticks "Full department response" (said instead of each unit): on a
// first dispatch, or in the upgrade for the new type's card. Only when the card changes, so an operator's
// untick sticks through a refresh.
function syncFull(inc, prev, rec) {
  const was = prev && prev.forType === rec.forType ? !!prev.full : null;
  if (was === !!rec.full) return;
  if (rec.forType) { if (rec.full) $("#u-full").checked = true; return; }
  if (!rec.full) { if (was) $("#r-full").checked = false; return; }
  if (!inc || !(inc.dispatches || []).length) $("#r-full").checked = true;
}

function units() {
  return (cad.state && cad.state.units) || [];
}
// A department placeholder (the county's "department dispatched, no unit yet") is not a rig: it may be on several calls
// at once (incident_ids), is never moved, and is only Dispatched or in quarters.
const onCall = (u, iid) => (u.incident_ids && u.incident_ids.length ? u.incident_ids.includes(iid) : u.incident_id === iid);
const awayOn = (u, iid) => !u.placeholder && u.incident_id && u.incident_id !== iid;
function unitById(id) {
  return units().find((u) => u.id === id);
}
function canDispatch(u) {                     // a department placeholder: the county's only, never sent by hand
  return roleOf(u.status) !== "oos" && u.response !== "agency" && !u.placeholder;
}

const REMARKS_LONG = 200, REMARKS_MAX = 500;
function remarksNote() {
  const n = $("#r-remarks").value.trim().length, note = $("#r-remarks-note");
  note.className = n > REMARKS_LONG ? "warn small" : "dim small";
  setText(note, n > REMARKS_MAX ? `${n}/${REMARKS_MAX}: too long`
    : n > REMARKS_LONG ? `${n}/${REMARKS_MAX}: long, read twice` : n ? `${n}/${REMARKS_MAX}` : "");
}
// The box starts from the event's remarks for its first dispatch only, and empty after each dispatch
// (an add-on shouldn't repeat what was already said) and for 60 Control pages (their remarks are the
// page transcript, not something to read out again). The operator's edits stick until they dispatch.
function remarksPrefill(inc) {
  if ((inc.dispatches || []).length) return "";
  if (/60 control/i.test(inc.source || "") || /60 control/i.test(inc.received_via || "")) return "";
  return inc.remarks || "";
}
function syncRemarks(inc) {
  const n = (inc.dispatches || []).length, base = remarksPrefill(inc);
  const r = cad.remarks;
  if (r && r.iid === inc.id && r.n === n && (r.edited || r.base === base)) return;
  cad.remarks = { iid: inc.id, n, base, edited: false };
  $("#r-remarks").value = base;
  remarksNote();
}

function renderDispatchBox(inc) {
  if (!inc || !isOpen(inc) || inc.notice || !handDispatch()) return;
  syncRemarks(inc);
  show($("#r-pending"), inc.status === "queued");
  $("#r-dispatch").disabled = inc.status === "queued";
  const addOn = (inc.dispatches || []).length > 0;
  show($("#r-kind"), addOn);
  const jq = jointQuick();
  show($("#r-joint"), !!jq);
  if (jq) { setText($("#r-joint"), `Add ${jq.town}`); $("#r-joint").title = `Tick ${jq.quick_add.join(", ")} if available`; }
  show($("#u-open"), addOn && inc.status !== "queued");
  if (!$("#r-dispatch")._busy) setText($("#r-dispatch"), addOn ? "Dispatch add-on" : "Dispatch");
  const rec = cad.rec && cad.rec.iid === inc.id ? cad.rec : null;
  setText($("#r-card"), rec && rec.card ? `Card: ${rec.card_label || rec.card}${rec.forType ? " (new type)" : ""}` : "");
  const warn = rec ? [...(rec.error ? [rec.error] : []), ...(rec.note ? [rec.note] : []), ...(rec.remarks ? [rec.remarks] : []),
                     ...rec.unfilled] : [];
  $("#r-unfilled").replaceChildren(...warn.map((w) => el("li", "", w)));
  const order = rec && rec.order;
  setText($("#r-order"), !order || !rec.units.length ? ""
    : order.by === "nearest" ? "Order: nearest first (est.)" : `Order: ${order.note}`);
  const rows = rec ? [...rec.units, ...rec.extra.map((id) => ({ ...unitById(id), slot: "added" }))] : [];
  const sig = JSON.stringify([rows.map((u) => u.id), rec && [...rec.checked], rec && rec.already,
    rows.map((u) => { const x = unitById(u.id); return x ? [x.status, x.incident_id] : null; }), cad.listSig.length]);
  if (rec && rec.sig === sig) return;
  if (rec) rec.sig = sig;
  const list = $("#r-units");
  if (!rec) { list.replaceChildren(el("li", "empty", "Loading")); return; }
  const items = rows.map((u) => {
    const now = unitById(u.id) || u;
    const li = el("li", "ru");
    const lab = el("label", "row");
    const cb = el("input");
    cb.type = "checkbox";
    cb.checked = rec.checked.has(u.id);
    cb.addEventListener("change", () => {
      if (cb.checked) rec.checked.add(u.id); else rec.checked.delete(u.id);
      rec.sig = null;
    });
    lab.append(cb, el("b", "", u.name), el("span", "dim small", u.slot || ""));
    if (u.reason) lab.append(etaHint(u));
    lab.append(el("span", "spacer"), statusChip(now.status));
    if (now.spare) lab.append(el("span", "chip spare", "spare"));
    if (awayOn(now, inc.id)) lab.append(el("span", "warn small", `On ${now.incident_number}: moves`));
    li.append(lab);
    return li;
  });
  if (!items.length) {
    items.push(el("li", "empty", rec.already.length ? `On it: ${rec.already.join(", ")}. Card filled` : "None"));
  } else if (rec.already.length) {
    items.push(el("li", "dim small", `On it: ${rec.already.join(", ")}`));
  }
  list.replaceChildren(...items);
  // Add any other unit (not out of service or unmanned, not already listed or on this incident).
  const listed = new Set(rows.map((u) => u.id));
  const others = units().filter((u) => !listed.has(u.id) && canDispatch(u) && !onCall(u, inc.id) && (u.board || u.incident_id));
  const hints = (rec && rec.others) || {};
  fillSelect($("#r-add"), others.map((u) => [String(u.id),
    `${u.name} ${u.status}${u.incident_number ? ` on ${u.incident_number}` : ""}`
    + (hints[u.id] ? `, ${etaSplit(hints[u.id]).join(" ")}` : "")]),
  others.length ? "Add unit" : "None available");
  const ch = $("#r-channel");
  const chans = (cad.state.transmit && cad.state.transmit.channels) || [];
  if (ch.options.length !== chans.length) fillSelect(ch, chans.map((c) => [c, c]));
}

// runcards.estimates' "~2 min est. · returning from 26-000004" shown as "≈2 min returning from 26-000004":
// the estimate (still marked as one) in bold, then where from.
function etaSplit(u) {
  const [t, ...why] = u.eta ? u.reason.split(" · ") : ["", u.reason];
  return [t.replace(/^~(\d+) min est\.$/, "≈$1 min"), why.join(" ")].filter(Boolean);
}
function etaHint(u) {
  const [t, why] = u.eta ? etaSplit(u) : ["", u.reason];
  const span = el("span", "eta" + (/^returning|^near/.test(why || "") ? " ret" : "") + (u.eta ? "" : " unk"));
  if (t) span.append(el("b", "", t), document.createTextNode(why ? ` ${why}` : ""));
  else span.textContent = why || "";
  span.title = !u.eta ? "No estimate" : u.how === "road" ? "Estimate: by road (OSM), road speeds × emergency factor, plus turnout"
    : "Estimate: straight line × road factor at average speed, plus turnout";
  return span;
}

function checkedIds() {
  const rec = cad.rec;
  if (!rec) return [];
  return [...rec.units.map((u) => u.id), ...rec.extra].filter((id) => rec.checked.has(id));
}

// Every available PCFD apparatus (the "All PCFD" button's set): not Rye Brook, mutual aid, PD or EMS.
function pcfdUnits() {
  const kinds = L().full_response_kinds || [];
  const free = (L().unit_statuses || []).filter((s) => s.role === "free").map((s) => s.code);
  return units().filter((u) => kinds.includes(u.kind) && u.response === "fire" && !u.mutual_aid && !jointOf(u.name)
    && free.includes(u.status) && !u.incident_id && u.board);
}
// Tick them; what this ticked (and listed) is returned, so "Full department response" can take it back.
function tickPcfd(rec) {
  const listed = new Set([...rec.units.map((u) => u.id), ...rec.extra]);
  const ticked = [], listedNew = [];
  for (const u of pcfdUnits()) {
    if (!listed.has(u.id)) { rec.extra.push(u.id); listedNew.push(u.id); }
    if (!rec.checked.has(u.id)) { rec.checked.add(u.id); ticked.push(u.id); }
  }
  return { ticked, listedNew };
}
function tickAll() {
  const inc = selected();
  if (!inc || !cad.rec) return;
  tickPcfd(cad.rec);
  cad.rec.sig = null;
  renderDispatchBox(inc);
}
// "Full department response" ticks every PCFD unit (as All PCFD); unticking takes back only those it ticked, never
// a unit the dispatcher picked.
function fullChanged() {
  const rec = cad.rec, inc = selected();
  if (!rec || !inc || rec.iid !== inc.id || rec.forType) return;
  if ($("#r-full").checked) {
    if (rec.byFull) return;
    rec.byFull = tickPcfd(rec);
  } else if (rec.byFull) {
    const { ticked, listedNew } = rec.byFull;
    ticked.forEach((id) => rec.checked.delete(id));
    rec.extra = rec.extra.filter((id) => !listedNew.includes(id));
    rec.byFull = null;
  } else return;
  rec.sig = null;
  renderDispatchBox(inc);
}

function jointQuick() {              // the first joint-response town with a quick-add list
  const e = Object.entries(L().joint_response || {}).find(([, j]) => (j.quick_add || []).length);
  return e ? { town: e[0], ...e[1] } : null;
}
function addJoint() {                 // "Add Rye Brook (E14, L30, 2662)": tick those that can go
  const inc = selected(), j = jointQuick();
  flash($("#r-error"));
  if (!inc || !cad.rec || !j) return;
  const free = (L().unit_statuses || []).filter((s) => s.role === "free").map((s) => s.code);
  const listed = new Set([...cad.rec.units.map((u) => u.id), ...cad.rec.extra]);
  const skipped = [];
  for (const code of j.quick_add) {
    const u = units().find((x) => x.name === code);
    if (!u || u.incident_id === inc.id) continue;
    if (!free.includes(u.status) || u.incident_id) { skipped.push(`${code} ${u.incident_number ? `on ${u.incident_number}` : unitStatus(u.status).name.toLowerCase()}`); continue; }
    if (!listed.has(u.id)) cad.rec.extra.push(u.id);
    cad.rec.checked.add(u.id);
  }
  if (skipped.length) flash($("#r-error"), `Not available: ${skipped.join(", ")}`);
  cad.rec.sig = null;
  renderDispatchBox(inc);
}

// A dispatch answers before its voice is rendered (#426): the box shows it at once with "Voice…", and the state
// brings the audio (the dispatch's row: audio pending -> ready | failed). Played once, by the page that sent it.
const VOICE_PENDING = "Voice…";
const VOICE_PENDING_TIP = "The voice is being rendered. It plays here when it is ready; the dispatch is already logged.";
function voicePending(node) {
  setText(node, VOICE_PENDING);
  node.title = VOICE_PENDING_TIP;
  return node;
}
const VOICE_STALE_MS = 45000;     // a voice that arrives later than this after its dispatch is never played by itself
// What the state says of dispatch id: null (not in the live state), else {pending} or {url, note}: url its audio
// (null: none, the note says why).
function voiceArrived(id, incidents) {
  for (const inc of incidents || []) {
    const d = (inc.dispatches || []).find((x) => x.id === id);
    if (!d) continue;
    if (d.audio === "pending") return { pending: true };
    return { url: d.has_audio ? `/api/cad/dispatch/${d.id}.wav` : null, note: d.audio_note || "" };
  }
  return null;
}
function showAudio(url, note, pending, autoplay = true) {
  const a = $("#r-audio"), n = $("#r-audio-note");
  show(a, !!url);
  if (url) { a.src = url; if (autoplay) a.play().catch(() => {}); }
  if (pending) voicePending(n);
  else { setText(n, note || ""); n.removeAttribute("title"); }
}
// The voices of the dispatches this page sent play by themselves, once each, one after the other in the order
// sent, whatever is selected by then: in the dispatch box's player while it shows that dispatch, else unseen.
const voiceAudio = new Audio();
let voiceChain = Promise.resolve();
function voicePlay(id, url, note) {
  voiceChain = voiceChain.then(() => new Promise((done) => {
    const inBox = cad.boxDispatch === id && !$("#r-preview-box").hidden;
    const a = inBox ? $("#r-audio") : voiceAudio;
    const ends = ["ended", "error", "pause", "emptied"];
    let timer = null;
    const over = () => { ends.forEach((e) => a.removeEventListener(e, over)); clearTimeout(timer); done(); };
    if (inBox) showAudio(url, note, false, false);       // its turn: the box's player takes it ("Voice…" until now)
    else a.src = url;
    a.play().then(() => { ends.forEach((e) => a.addEventListener(e, over)); timer = setTimeout(over, 120000); }).catch(over);
  }));
}
// Each state push, for every dispatch waited for: its voice is there (played once, if still fresh), there is none
// (the note), or its event left the live state / it never came (dropped; the box no longer says "Voice…").
function syncVoice(now = Date.now()) {
  const incidents = (cad.state && cad.state.incidents) || [];
  for (const [id, w] of [...cad.voiceWaits]) {
    const got = voiceArrived(id, incidents);
    const fresh = now - w.at <= VOICE_STALE_MS;
    if (got && got.pending) { w.seen = true; continue; }
    if (!got && !w.seen && fresh) continue;              // the push with it hasn't come yet
    cad.voiceWaits.delete(id);
    if (got && got.url && fresh) voicePlay(id, got.url, got.note);
    else if (cad.boxDispatch === id) showAudio(got ? got.url : null, got ? got.note : "", false, false);
  }
}
function showPreview(title, text, url, note, r, pending = false) {
  show($("#r-preview-box"), true);
  setText($("#r-preview-title"), title);
  setText($("#r-preview-text"), text);
  const warns = (r && r.tone_warnings) || [];
  $("#r-preview-tones").className = warns.length ? "warn small" : "dim small";
  setText($("#r-preview-tones"), r && r.tones ? `Tones: ${r.tones}${warns.length ? `. ${warns.join("; ")}` : ""}` : "");
  showAudio(url, note, pending);
}
// A dispatch or upgrade just sent: in the box at once; its voice follows with the state (syncVoice).
function showSent(title, r) {
  const pending = r.audio === "pending";
  cad.boxDispatch = r.dispatch_id;
  cad.previewSeq = (cad.previewSeq || 0) + 1;          // a preview's audio still on its way: not played over this
  showPreview(title, r.text, r.audio_url, r.audio_note, r, pending);
  if (pending) cad.voiceWaits.set(r.dispatch_id, { at: Date.now(), seen: false });
  syncVoice();
}
// One sent for a call no longer open: a toast, the box left to the call that is; its voice still plays (syncVoice).
function sentElsewhere(inc, title, r) {
  UI.toast(`${incTitle(inc)}: ${title}`, "ok");
  if (r.audio === "pending") cad.voiceWaits.set(r.dispatch_id, { at: Date.now(), seen: false });
  else if (r.audio_url) voicePlay(r.dispatch_id, r.audio_url, r.audio_note);
}
// A preview: its text at once, then its audio (a second, slower call: the voice is rendered for it). A later
// preview or dispatch takes the box: this one's audio is dropped.
async function showPreviewThenAudio(title, path, body) {
  const seq = cad.previewSeq = (cad.previewSeq || 0) + 1;
  const r = await api("POST", path, body);
  if (cad.previewSeq !== seq) return;
  cad.boxDispatch = null;                              // the box is the preview's now (a voice waited for still plays)
  showPreview(title(r), r.text, null, "", r, true);
  apiCall("POST", path, { ...body, audio: true }).then((a) => {
    if (cad.previewSeq === seq) showAudio(a.audio_url, a.audio_note, false);
  }).catch((e) => { if (cad.previewSeq === seq) showAudio(null, e.message, false); });
}

async function busy(button, label, fn) {
  const was = button.textContent;
  button.disabled = true;
  button._busy = true;
  button.setAttribute("aria-busy", "true");
  setText(button, label);
  try { await fn(); } finally {
    button.disabled = false; button._busy = false; button.removeAttribute("aria-busy"); setText(button, was); render();
  }
}

async function preview() {
  const inc = selected();
  flash($("#r-error"));
  if (!inc || !handDispatch()) return;
  const ids = checkedIds();
  if (!ids.length) return flash($("#r-error"), "Tick a unit");
  const sent = sentFrom(inc);
  await busy($("#r-preview"), "Rendering", async () => {
    try {
      await showPreviewThenAudio((r) => `Preview${r.kind === "add_on" ? " add-on" : ""}: not logged`,
        `/api/cad/incident/${inc.id}/preview`, { unit_ids: ids, full: $("#r-full").checked, remarks: $("#r-remarks").value });
    } catch (e) {
      sent.refused($("#r-error"), e.message);
    }
  });
}

function needOperator(errNode) {
  const op = operator();
  if (!op) { ($("#operator-pick").hidden ? $("#operator") : $("#operator-pick")).focus(); flash(errNode, "Enter operator name (top right)"); }
  return op;
}

async function dispatch() {
  const inc = selected();
  flash($("#r-error"));
  if (!inc || !handDispatch()) return;
  const op = needOperator($("#r-error"));
  if (!op) return;
  const ids = checkedIds();
  if (!ids.length) return flash($("#r-error"), "Tick a unit");
  const sent = sentFrom(inc);
  await busy($("#r-dispatch"), "Dispatching", async () => {
    try {
      const r = await api("POST", `/api/cad/incident/${inc.id}/dispatch`,
        { unit_ids: ids, operator: op, channel: $("#r-channel").value, full: $("#r-full").checked, remarks: $("#r-remarks").value });
      const how = r.transmitted ? `transmitted on ${chName({ channel: r.channel })}` : "logged, not transmitted";
      const said = `${r.kind === "add-on" ? "Add-on" : "Dispatch"} #${r.dispatch_id}: ${how}`
        + (r.moved.length ? `. Moved ${r.moved.join(", ")}` : "");
      if (!sent.here()) return void sentElsewhere(inc, said, r);
      showSent(said, r);
      $("#r-full").checked = false;
      if (cad.rec) cad.rec.byFull = null;
      setTimeout(() => { if (sent.here()) recommend(); }, 300);
    } catch (e) {
      sent.refused($("#r-error"), e.message);
      handRefused(e.message);
    }
  });
}

function upgradeBody() {
  const t = $("#u-type").value;
  return { type: t, subtype: t ? $("#u-subtype").value : "", info: $("#u-info").value.trim(), remarks: $("#u-remarks").value,
    full: $("#u-full").checked, unit_ids: checkedIds() };
}
async function upgrade(e, previewOnly) {
  if (e) e.preventDefault();
  const inc = selected();
  flash($("#u-error"));
  if (!inc || !handDispatch()) return;
  const body = upgradeBody();
  if (!previewOnly) {
    body.operator = needOperator($("#u-error"));
    if (!body.operator) return;
    body.channel = $("#r-channel").value;
  } else body.preview = true;
  const b = previewOnly ? $("#u-preview") : $("#u-send");
  const sent = sentFrom(inc, "upgrade"), call = sentFrom(inc);
  const words = () => JSON.stringify([...["#u-type", "#u-subtype", "#u-info", "#u-remarks"].map((f) => $(f).value), $("#u-full").checked]);
  const typed = words();
  await busy(b, previewOnly ? "Rendering" : "Sending", async () => {
    try {
      if (previewOnly) await showPreviewThenAudio(() => "Preview upgrade: not logged", `/api/cad/incident/${inc.id}/upgrade`, body);
      else {
        const r = await api("POST", `/api/cad/incident/${inc.id}/upgrade`, body);
        const how = r.transmitted ? `transmitted on ${chName({ channel: r.channel })}` : "logged, not transmitted";
        if (!call.here()) return void sentElsewhere(inc, `Upgrade #${r.dispatch_id}: ${how}`, r);
        showSent(`Upgrade #${r.dispatch_id}: ${how}`, r);
        if (words() === typed) {       // what was paged is not left to be sent again; what was typed since stays
          $("#upgrade-form").reset();
          fillSubtypes($("#u-subtype"), $("#u-type").value);
          if (sent.here()) show($("#upgrade-form"), false);
        }
        setTimeout(() => { if (call.here()) recommend(); }, 300);
      }
    } catch (err) {
      sent.refused($("#u-error"), err.message);
      handRefused(err.message);
    }
  });
}

// ---- "@" in the comment box: unit tags and places --------------------------------------------------
// "@" starts a tag (user, 2026-10-07: "the add a unit should be with an @E63 to trigger it"): "@",
// "@E6", "@e63" offer the units on this incident first, then the fire units, then the rest (the
// server's order, inc.tag_units). Tab or Enter takes the highlighted one, arrows move, Esc closes.
// A taken code is a tag: the note is stored with it (who said it). "@E63" typed out in full counts
// too; a bare "E63" is just text, and so is an address like "a@b".
//
// "@" also finds places (#67, user 2026-10-13: "@ locations for highways and common places, like names
// of things parks/etc, milemarkers on the highways"): "@Lyon Park", "@189 North Main", "@287 eb mm 10",
// "@hutch sb exit 30" ask GET /api/cad/places (addresses, intersections, named places, mile markers and
// exits; our towns first, then nearest the event). Text that looks like a unit code (E63, L31, 2398)
// lists the units first, anything else the places. A taken place is written "@<label>" and goes with
// the note (label, lat, lon): its chip shows the spot on the event's map. It never moves the event.

const noteTag = { tags: new Set(), places: [], items: [], idx: 0, tok: null, ptok: null, pq: "", hits: [], seq: 0, timer: null };
const UNITISH = /^[A-Za-z]{0,3}\d{1,4}[A-Za-z]?$/;       // E63, L31, 2398: a unit code, not a place
const PLACE_KIND = { milemarker: "mile marker", exit: "exit", address: "address", intersection: "intersection", street: "street",
                     hydrant: "hydrant" };      // #840: "@hydrant 9001", or a number or asset id typed whole
function tagOrder(inc) {
  if (inc && Array.isArray(inc.tag_units)) return inc.tag_units;
  const on = ((inc && inc.assignments) || []).map((a) => a.name);
  return [...new Set([...on, ...units().filter((u) => u.board).map((u) => u.name)])];
}
function tokenAt(input) {              // the "@code" being typed at the caret (start: the "@")
  const pos = input.selectionStart ?? input.value.length;
  const m = input.value.slice(0, pos).match(/(?:^|\s)@([A-Za-z0-9-]*)$/);
  return m ? { text: m[1], start: pos - m[1].length - 1, end: pos } : null;
}
function placeTokenAt(input) {         // the "@words" being typed at the caret, for the place search
  const pos = input.selectionStart ?? input.value.length, before = input.value.slice(0, pos);
  const at = before.lastIndexOf("@");
  if (at < 0 || (at > 0 && !/\s/.test(before[at - 1]))) return null;
  const text = before.slice(at + 1);
  if (!text.trim() || /^\s/.test(text) || text.length > 60 || /[@\n]/.test(text)) return null;
  if (noteTag.places.some((p) => text.toLowerCase().startsWith(p.label.toLowerCase()))) return null;   // taken already
  return { text, start: at, end: pos };
}
function withoutPlaces(text) {         // "@189 N Main St" is a place, not unit 189
  let t = text;
  for (const p of noteTag.places) t = t.split(`@${p.label}`).join(" ");
  const ptok = placeTokenAt($("#note-text"));
  if (ptok && /\s/.test(ptok.text) && text === $("#note-text").value) t = t.replace(`@${ptok.text}`, " ");
  return t;
}
function mentionsOf(text) {             // codes written as "@code" (upper case)
  return new Set([...withoutPlaces(text).matchAll(/(?:^|\s)@([A-Za-z0-9-]+)/g)].map((m) => m[1].toUpperCase()));
}
function hideSugg() {
  const box = $("#note-sugg");
  noteTag.items = [];
  show(box, false);
  $("#note-text").setAttribute("aria-expanded", "false");
}
function lookPlaces(q) {                // the place search for "@q", a moment after the typing stops
  if (noteTag.pq === q) return;
  noteTag.pq = q;
  noteTag.hits = [];
  clearTimeout(noteTag.timer);
  const my = ++noteTag.seq;
  noteTag.timer = setTimeout(async () => {
    const inc = selected();
    const near = inc && inc.lat != null && inc.lon != null ? `&near=${inc.lat},${inc.lon}` : "";
    try {
      const r = await api("GET", `/api/cad/places?q=${encodeURIComponent(q)}&limit=6${near}`);
      if (my !== noteTag.seq) return;
      noteTag.hits = r.places || [];
      if (document.activeElement === $("#note-text")) suggestNote();
    } catch (e) { /* no place search here: the units alone */ }
  }, 180);
}
function suggestNote() {
  const input = $("#note-text"), tok = tokenAt(input), ptok = placeTokenAt(input);
  let codes = tok ? tagOrder(selected()).filter((c) => c.toLowerCase().startsWith(tok.text.toLowerCase())).slice(0, 8) : [];
  if (codes.length === 1 && codes[0] === tok.text && noteTag.tags.has(codes[0])) codes = [];
  const q = ptok ? ptok.text.trim() : "";
  if (q.length >= 2) lookPlaces(q); else { noteTag.pq = ""; noteTag.hits = []; }
  const places = q.length >= 2 && noteTag.pq === q ? noteTag.hits : [];
  const us = codes.map((c) => ({ unit: c })), ps = places.map((x) => ({ place: x }));
  const items = !tok || !tok.text || UNITISH.test(tok.text) ? [...us, ...ps] : [...ps, ...us];
  if (!items.length) return hideSugg();
  const key = (x) => (x.unit ? `u:${x.unit}` : `p:${x.place.label}|${x.place.lat}`);
  if (noteTag.items.map(key).join() !== items.map(key).join()) noteTag.idx = 0;
  noteTag.items = items;
  noteTag.tok = tok;
  noteTag.ptok = ptok;
  const on = new Set(((selected() || {}).assignments || []).filter((a) => !a.cleared_at).map((a) => a.name));
  const ours = (L().geo_town_order || []).slice(0, 2);
  const box = $("#note-sugg");
  box.replaceChildren(...items.map((x, i) => {
    const li = el("li", i === noteTag.idx ? "on" : "");
    li.id = `note-sugg-${i}`;
    li.setAttribute("role", "option");
    li.setAttribute("aria-selected", String(i === noteTag.idx));
    if (x.unit) {
      const c = x.unit, u = units().find((y) => y.name === c);
      li.append(el("b", "", c));
      if (on.has(c)) li.append(el("span", "town ours", "Assigned"));
      else if (u && (u.title || u.department)) li.append(el("span", "dim small", u.title || u.department));
    } else {
      const p = x.place;
      if (p.kind === "hydrant" && p.hydrant && window.Hydrants) li.append(Hydrants.mark(p.hydrant.cls, p.hydrant.status, p.hydrant.cls_assumed));
      li.append(...suggestionHead(p));
      if (p.sub) li.append(el("span", "town" + (ours.includes(p.sub) ? " ours" : ""), p.sub));
      li.append(el("span", "dim small", PLACE_KIND[p.kind] || p.category || "place"));
    }
    li.addEventListener("mousedown", (e) => { e.preventDefault(); takeItem(x); });
    return li;
  }));
  box.append(el("li", "hint dim small", "Tab take · Esc close"));
  const fresh = box.hidden;
  show(box, true);
  if (fresh) box.scrollIntoView({ block: "nearest" });
  input.setAttribute("aria-expanded", "true");
  input.setAttribute("aria-activedescendant", `note-sugg-${noteTag.idx}`);
}
function takeItem(x) {
  if (x.unit) takeUnit(x.unit); else takePlace(x.place);
}
function takeUnit(code) {
  const input = $("#note-text"), tok = noteTag.tok || tokenAt(input);
  if (!tok) return;
  const after = input.value.slice(tok.end).replace(/^[A-Za-z0-9-]*/, "");
  const lead = input.value.slice(0, tok.start) + "@" + code + (after.startsWith(" ") ? "" : " ");
  input.value = lead + after;
  input.setSelectionRange(lead.length, lead.length);
  noteTag.tags.add(code);
  renderNoteTags();
  hideSugg();
}
function takePlace(p) {                 // "@lyon pa" -> "@Lyon Park ", the place kept for the note
  const input = $("#note-text"), tok = noteTag.ptok || placeTokenAt(input);
  if (!tok) return;
  const after = input.value.slice(tok.end).replace(/^[A-Za-z0-9.-]*/, "");
  const lead = input.value.slice(0, tok.start) + "@" + p.label + (after.startsWith(" ") ? "" : " ");
  input.value = lead + after;
  input.setSelectionRange(lead.length, lead.length);
  if (!noteTag.places.some((x) => x.label === p.label)) {
    noteTag.places.push({ label: p.label, lat: p.lat, lon: p.lon, kind: p.kind, sub: p.sub || "", source: p.source || "",
                          ...(p.key ? { key: p.key } : {}) });     // a hydrant's key (#840): its chip opens its card
  }
  noteTag.pq = "";
  noteTag.hits = [];
  renderNoteTags();
  hideSugg();
}
function noteKeys(e) {
  if (!noteTag.items.length) return;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    noteTag.idx = (noteTag.idx + (e.key === "ArrowDown" ? 1 : -1) + noteTag.items.length) % noteTag.items.length;
    suggestNote();
  } else if (e.key === "Tab" || e.key === "Enter") {
    e.preventDefault();
    takeItem(noteTag.items[noteTag.idx]);
  } else if (e.key === "Escape") {
    e.preventDefault();
    e.stopPropagation();
    hideSugg();
  }
}
function syncNoteTags() {               // a tag whose @code was deleted goes; an @code typed out in full comes
  const text = $("#note-text").value;
  noteTag.places = noteTag.places.filter((p) => text.includes(`@${p.label}`));   // an edited "@place" is text again
  const said = mentionsOf(text);
  for (const t of [...noteTag.tags]) if (!said.has(t.toUpperCase())) noteTag.tags.delete(t);
  const tok = tokenAt($("#note-text"));
  for (const c of tagOrder(selected())) {
    if (said.has(c.toUpperCase()) && !(tok && tok.text.toUpperCase() === c.toUpperCase())) noteTag.tags.add(c);
  }
  renderNoteTags();
}
function noteUnits(text) {
  const said = mentionsOf(text);
  return [...noteTag.tags].filter((t) => said.has(t.toUpperCase()));
}
function notePlaces(text) {
  return noteTag.places.filter((p) => text.includes(`@${p.label}`));
}
function clearNoteTags() {
  noteTag.tags.clear();
  noteTag.places = [];
  noteTag.pq = "";
  noteTag.hits = [];
  renderNoteTags();
  hideSugg();
}
function renderNoteTags() {
  const box = $("#note-tags");
  const tags = [...noteTag.tags];
  box.replaceChildren(el("span", "dim small", "Tagged"), ...tags.map((t) => {
    const b = el("button", "unit-tag on", `${t} ✕`);
    b.type = "button";
    b.title = `Untag ${t}`;
    b.addEventListener("click", () => { noteTag.tags.delete(t); renderNoteTags(); });
    return b;
  }), ...noteTag.places.map((p) => {
    const b = el("button", "chip place-tag on");
    b.type = "button";
    b.append(Icon("locate"), `${p.label} ✕`);
    b.title = `Not a place: keep "@${p.label}" as text`;
    b.addEventListener("click", () => { noteTag.places = noteTag.places.filter((x) => x !== p); renderNoteTags(); });
    return b;
  }));
  show(box, tags.length + noteTag.places.length > 0);
}

// A note's "@places" as chips in its text; a chip shows the spot on the event's map, where a dispatcher
// may make it the event's location (the usual location edit, in the chronology).
function placeChip(p) {
  const b = el("button", "chip place-tag");
  b.type = "button";
  b.append(Icon("locate"), p.label);
  b.title = `${p.label}${p.sub ? `, ${p.sub}` : ""}: show it on the map`;
  b.addEventListener("click", (e) => { e.stopPropagation(); showPlace(p); });
  return b;
}
function noteNodes(e, text) {
  const ps = (e.places || []).filter((p) => p && p.label).sort((a, b) => b.label.length - a.label.length);
  if (!ps.length) return [document.createTextNode(text)];
  const out = [];
  let rest = text;
  while (rest) {
    let best = null;
    for (const p of ps) {
      const i = rest.toLowerCase().indexOf(`@${p.label.toLowerCase()}`);
      if (i >= 0 && (!best || i < best.i)) best = { i, p };
    }
    if (!best) { out.push(document.createTextNode(rest)); break; }
    if (best.i) out.push(document.createTextNode(rest.slice(0, best.i)));
    out.push(placeChip(best.p));
    rest = rest.slice(best.i + best.p.label.length + 1);
  }
  return out;
}
function showPlace(p) {
  if (p.kind === "hydrant" && p.key && window.Hydrants) {      // #840: the hydrant's card, on the call's map if shown
    const gm = window.GisLayers && !$("#d-map").hidden && [...GisLayers.maps].find((x) => x.map.getContainer().closest("#d-map"));
    if (gm && $("#d-map").getClientRects().length) { Hydrants.focusOn(gm, p); $("#d-map").scrollIntoView({ block: "nearest", behavior: "smooth" }); }
    else Hydrants.showOnMap(p.key);
    return;
  }
  const inc = selected();
  const may = !!inc && isOpen(inc) && !BOARD && canDo("dispatch");
  const shown = window.CadMap && CadMap.place && CadMap.place(p, may ? () => placeAsLocation(inc, p) : null);
  if (!shown) return UI.toast(`${p.label}${p.sub ? `, ${p.sub}` : ""}: no map here`, "info");
  $("#d-map").scrollIntoView({ block: "nearest", behavior: "smooth" });
}
async function placeAsLocation(inc, p) {
  if (!await UI.confirm(`Make ${p.label} the event's location?`, { ok: "Set location", danger: false })) return false;
  try {
    await api("POST", `/api/cad/incident/${inc.id}`, { address: p.label, lat: p.lat, lon: p.lon, operator: operator(),
      geo_label: p.sub && !p.label.includes(p.sub) ? `${p.label}, ${p.sub}` : p.label });
    UI.toast(`Location: ${p.label}`, "info");
    return true;
  } catch (err) {
    UI.toast(err.message, "err");
    return false;
  }
}

// ---- a notice: attach units --------------------------------------------------------------------

function renderAttach(inc) {
  if (!inc || !isOpen(inc) || !inc.notice) return;
  // Our units only: other agencies' go on from Assigned > Add unit (Dispatched; a third party never Responding)
  const others = units().filter((u) => !onCall(u, inc.id) && (u.board || u.incident_id) && u.response !== "agency");
  const sig = JSON.stringify([others.map((u) => [u.id, u.status, u.incident_number])]);
  const sel = $("#a-unit");
  if (sel._sig === sig) return;
  sel._sig = sig;
  fillSelect(sel, others.map((u) => [String(u.id),
    `${u.name} ${u.status}${u.incident_number ? ` on ${u.incident_number}` : ""}`]), "Unit");
}
async function attach() {
  const inc = selected(), id = Number($("#a-unit").value);
  flash($("#a-error"));
  if (!inc || !id) return flash($("#a-error"), "Pick a unit");
  const sent = sentFrom(inc);
  try {
    await api("POST", `/api/cad/incident/${inc.id}/attach`, { unit_ids: [id], operator: operator() });
    if (sent.here() && Number($("#a-unit").value) === id) $("#a-unit").value = "";
  } catch (e) {
    sent.refused($("#a-error"), e.message);
  }
}

// ---- incident actions --------------------------------------------------------------------

// A save answers late: its form may by then be another call's, or opened anew with other words. Taken at the press,
// asked at the answer. here(): the call is still the one open (and `form`, if named, not opened since). refused():
// on its own line while that is on screen, else a toast naming the call it was.
const formOpenings = {};
function formOpened(form) { formOpenings[form] = (formOpenings[form] || 0) + 1; }
function sentFrom(inc, form = "") {
  const n = formOpenings[form] || 0;
  const here = () => cad.mode === "view" && cad.sel === inc.id && (formOpenings[form] || 0) === n;
  return { here, refused(node, msg) {
    if (here() && node && node.getClientRects().length) flash(node, msg);
    else UI.toast(`${incTitle(inc)}${inc.address ? `, ${inc.address}` : ""}: ${msg}`, "err");
  } };
}

// inc: the call it acts on, where a question was asked about it first (the view may have moved since).
async function act(action, body = {}, errNode = null, sent = null, inc = selected()) {
  if (!inc) return null;
  sent = sent || sentFrom(inc);
  try {
    const r = await api("POST", `/api/cad/incident/${inc.id}/${action}`, { operator: operator(), ...body });
    if (action === "accept") setTimeout(() => { if (sent.here()) recommend(); }, 300);
    return r;
  } catch (e) {
    sent.refused(errNode, e.message);
    return null;
  }
}

async function closeIncident(e) {
  e.preventDefault();
  flash($("#c-error"));
  const d = $("#c-disp").value;
  if (!d) return flash($("#c-error"), "Pick a disposition");
  const inc = selected();
  if (!inc) return;
  const sent = sentFrom(inc, "close");
  const ok = window.Notif ? await Notif.confirmClose(inc) : {};   // hydrants still OOS on it: asked first
  if (!ok) return;
  const r = await act("close", { disposition: d, ...ok }, $("#c-error"), sent, inc);   // the call asked about
  if (!r) return;
  if (sent.here()) { $("#c-disp").value = ""; show($("#close-form"), false); } else UI.toast(`${incTitle(inc)} closed`, "ok");
}

// A unit that cleared a call that's still open goes back to it (responding, then on location).
async function returnUnit(iid, uid, status) {
  try {
    await api("POST", `/api/cad/incident/${iid}/return`, { unit_id: uid, status, operator: operator() });
  } catch (e) {
    UI.toast(e.message, "err");
  }
}
function returnButtons(inc, a) {
  const box = el("div", "ubtns");
  for (const code of a.return || []) {
    const s = unitStatus(code);
    const b = statusColors(el("button", "mini", statusLabel(a, code)), s);
    b.title = `${a.name} back to this call: ${statusLabel(a, code)}`;
    b.addEventListener("click", (e) => { e.stopPropagation(); returnUnit(inc.id, a.unit_id, code); });
    box.append(b);
  }
  return box;
}

// ---- Assigned > Add unit: units nobody dispatched (heard responding, or on location) ---------------
// The units on this event first, then the fire units, then the rest (the server's tag order, as the note's
// @-tags and /incident/<id>/units): other agencies' units too (#220: "E60 E62 L31 RBPD"). Not the units already
// on it. Nothing is said on the air; the server logs it as "2395 added responding (not dispatched)".
// Several at once (#220): the words typed, split on spaces or commas, each matched (any case) to a unit, the
// chips under the box saying what each matched as it is typed. Enter adds every unit found; a word that
// matched nothing stays in the box, with a note, to fix or clear (the rest are added: nothing is lost, nothing
// asks); a unit already on the event, or typed twice, is skipped with a note.

// Other agencies' units are added here too (PCFD, 2026-11-17: the Other agencies card is gone). A third-party unit
// (keyholder, utility, police: its status set's third_party) goes on Dispatched whatever button is pressed, never
// Responding ("we requested them, but we don't necessarily know if they're enroute"); typed alone, the buttons are its
// own: Dispatched (Enter) or Dispatch other. EMS and the other agencies typed alone: Dispatched too, as Attach did.
const addUnit = { items: [], idx: 0, iid: null, moved: false };
function addStatuses(taken = []) {        // the buttons for the units typed; the first is Enter's
  const all = L().unit_statuses || [];
  const fire = ["enroute", "onscene"].map((r) => all.find((s) => s.role === r && !s.retired)).filter(Boolean);
  if (!taken.length || !taken.every((u) => u.response === "agency")) return fire;
  // the server's start (u.start: what each can go on as, Dispatched first; a third party's Dispatch other too)
  const start = (taken[0].start || []).filter((c) => taken.every((u) => (u.start || []).includes(c)))
    .map((c) => all.find((s) => s.code === c)).filter(Boolean);
  if (taken.every((u) => u.third_party)) return start;          // Dispatched (Enter), Dispatch other
  const sets = taken.filter((u) => !u.third_party).map(agencySet);      // (a third party typed with them: Dispatched)
  return [...fire.filter((s) => sets.every((x) => x && x.statuses.includes(s.code))), ...start];   // EMS: Enter Responding
}
function addTaken(inc) {                  // the units typed that would be added
  return inc ? addParse(inc).filter((g) => g.unit && !g.why).map((g) => g.unit) : [];
}
function addCandidates(inc) {
  const on = new Set(openAssignments(inc).map((a) => a.name));
  return tagOrder(inc).filter((c) => !on.has(c)).map((c) => units().find((u) => u.name === c))
    .filter((u) => u && !u.placeholder);       // a department placeholder: the county's only, never added by hand
}

// "E60 E62, l31  rbpd" -> ["E60", "E62", "l31", "rbpd"]
function unitWords(text) {
  return String(text || "").split(/[\s,;]+/).filter(Boolean);
}
function unitKey(s) {                     // "KNOX_BOX" "knox box" -> "knoxbox"; "Engine 60" -> "engine60"
  return String(s || "").toLowerCase().replace(/[^a-z0-9]/g, "");
}
// The ways a unit is typed: its code (any case), its code without the punctuation ("coned g1", "knoxbox"),
// its spoken name run together ("engine 60", "77 alpha 4"). A key two units share matches neither (null).
function unitIndex(list) {
  const code = new Map(), loose = new Map(), said = new Map();
  const put = (m, k, u) => { if (k) m.set(k, m.has(k) && m.get(k) !== u ? null : u); };
  for (const u of list) {
    put(code, u.name.toLowerCase(), u);
    put(loose, unitKey(u.name), u);
    if (u.spoken && u.spoken !== u.name) put(said, unitKey(u.spoken), u);
  }
  return { code, loose, said, list };
}
function matchWord(ix, w) {
  return ix.code.get(w.toLowerCase()) || ix.loose.get(unitKey(w)) || ix.said.get(unitKey(w)) || null;
}
// -> [{text, unit, why}]: why "" (to add), "here" (on this event already), "twice" (typed before), "unknown",
// "typing" (the last word, still being typed, the start of some unit's code). A word that is no unit is tried
// with the next ones ("engine 60", "23 98"); one that is a unit is taken as it is.
function parseUnitList(text, list, here = new Set()) {
  const ix = unitIndex(list), words = unitWords(text), out = [], seen = new Set();
  const open = /[^\s,;]$/.test(String(text || ""));
  for (let i = 0; i < words.length; i++) {
    let u = matchWord(ix, words[i]), n = 1;
    for (let k = Math.min(4, words.length - i); !u && k >= 2; k--) {
      const j = unitKey(words.slice(i, i + k).join(""));
      const m = ix.loose.get(j) || ix.said.get(j);
      if (m) { u = m; n = k; }
    }
    const t = words.slice(i, i + n).join(" ");
    i += n - 1;
    if (!u) {
      const last = i === words.length - 1 && open, p = t.toLowerCase();
      out.push({ text: t, unit: null, why: last && list.some((x) => x.name.toLowerCase().startsWith(p)) ? "typing" : "unknown" });
    } else if (seen.has(u.name)) out.push({ text: t, unit: u, why: "twice" });
    else {
      seen.add(u.name);
      out.push({ text: t, unit: u, why: here.has(u.name) ? "here" : "" });
    }
  }
  return out;
}
function addParse(inc) {
  const here = new Set(openAssignments(inc).map((a) => a.name));
  return parseUnitList($("#o-unit").value, units().filter((u) => (u.board || u.incident_id) && !u.placeholder), here);
}
// The preview: a chip per word, what it matched
function renderAddPreview() {
  const inc = selected(), box = $("#o-preview");
  const got = inc ? addParse(inc) : [];
  show(box, got.length > 0);
  const taken = got.filter((g) => g.unit && !g.why).map((g) => g.unit);
  const thirdAlone = taken.length && taken.every((u) => u.third_party);
  box.replaceChildren(...got.map((g) => {
    const u = g.unit, away = u && !g.why && awayOn(u, inc.id);
    const oos = u && !g.why && roleOf(u.status) === "oos" && u.response !== "agency";
    const asDisp = u && !g.why && u.third_party && !thirdAlone;    // with our units: on Dispatched, not as they are
    const c = el("span", "chip add-chip" + (g.why === "unknown" ? " nomatch" : g.why === "typing" ? " typing"
      : g.why ? " skip" : away || oos ? " moving" : ""), u ? u.name : g.text);
    c.title = g.why === "unknown" ? `No unit ${g.text}` : g.why === "typing" ? "Still typing"
      : g.why === "here" ? `${u.name}: already on this event` : g.why === "twice" ? `${u.name}: typed twice`
      : oos ? `${u.name}: ${unitStatus(u.status).name}` : away ? `${u.name}: on ${u.incident_number || "another call"} (moved here)`
      : asDisp ? `${u.name}: third party, added ${statusLabel(u, (addStatuses([u])[0] || {}).code || "")}`
      : [u.name, u.title || u.department].filter(Boolean).join(", ");
    if (asDisp) c.classList.add("third");
    if (u && u.name.toLowerCase() !== g.text.toLowerCase()) c.title += ` (typed "${g.text}")`;
    return c;
  }));
  renderAddButtons(inc, taken);
}
function renderAddButtons(inc, taken = addTaken(inc)) {
  const box = $("#o-status"), list = addStatuses(taken);
  const one = taken.length === 1 ? taken[0] : null;          // a keyholder's own names for its statuses, if any
  const sig = JSON.stringify(list.map((s) => [s.code, s.name, s.bg, one && statusLabel(one, s.code)]));
  if (box._sig === sig) return;
  box._sig = sig;
  box.replaceChildren(...list.map((s) => {
    const name = one ? statusLabel(one, s.code) : s.name;
    const b = statusColors(el("button", "", name), s);
    b.type = "button";
    b.dataset.status = s.code;
    b.title = !["enroute", "onscene"].includes(s.role) ? `On this event as ${name} (${s.code}): requested, nothing said on the air`
      : `On this event as ${name}, not dispatched` + (taken.some((u) => u.third_party) ? "; third party: Dispatched" : "");
    b.addEventListener("click", () => submitAddUnit(s.code));
    return b;
  }));
}

function renderAddUnit(inc) {
  const ok = !BOARD && isOpen(inc) && inc.status !== "queued";
  if (!$("#o-form").hidden && (!ok || addUnit.iid !== inc.id)) closeAddUnit();    // another event, or this one closed
  show($("#o-open"), ok && $("#o-form").hidden);
  if (ok) renderAddButtons(inc);
}
function openAddUnit() {
  const inc = selected();
  if (!inc) return;
  addUnit.iid = inc.id;
  formOpened("add-unit");
  show($("#o-form"), true);
  show($("#o-open"), false);
  flash($("#o-error"));
  $("#o-unit").focus();
}
function closeAddUnit(refocus = false) {
  addUnit.iid = null;
  $("#o-unit").value = "";
  hideAddSugg();
  renderAddPreview();
  show($("#o-form"), false);
  flash($("#o-error"));
  const inc = selected();
  show($("#o-open"), !BOARD && !!inc && isOpen(inc) && inc.status !== "queued");
  if (refocus && !$("#o-open").hidden) $("#o-open").focus();
}
function hideAddSugg() {
  addUnit.items = [];
  show($("#o-sugg"), false);
  $("#o-unit").setAttribute("aria-expanded", "false");
}
function addLastWord(input) {            // the word being typed: the last one, when the box doesn't end in a space or comma
  const m = input.value.match(/[^\s,;]+$/);
  return m ? { text: m[0], start: m.index } : null;
}
function suggestAddUnit() {
  const inc = selected(), input = $("#o-unit"), w = addLastWord(input), q = w ? w.text.toLowerCase() : "";
  if (!inc || !q) return hideAddSugg();
  const before = new Set(unitWords(input.value.slice(0, w.start)).map((x) => x.toLowerCase()));
  const items = addMatches(addCandidates(inc).filter((u) => !before.has(u.name.toLowerCase())), q);
  if (!items.length || (items.length === 1 && items[0].name.toLowerCase() === q)) return hideAddSugg();
  if (addUnit.items.map((u) => u.id).join() !== items.map((u) => u.id).join()) { addUnit.idx = 0; addUnit.moved = false; }
  addUnit.items = items;
  const box = $("#o-sugg"), heads = new Set(items.map(boardTitle)).size > 1, rows = [];
  items.forEach((u, i) => {
    if (heads && (i === 0 || boardTitle(items[i - 1]) !== boardTitle(u))) {
      const h = el("li", "grp dim", boardTitle(u));             // a group: "Agencies: PD"
      h.setAttribute("role", "presentation");
      rows.push(h);
    }
    rows.push(addSuggRow(inc, u, i));
  });
  box.replaceChildren(...rows);
  show(box, true);
  input.setAttribute("aria-expanded", "true");
  input.setAttribute("aria-activedescendant", `o-sugg-${addUnit.idx}`);
}
// A unit's group: its board's title (the main board: its kind's); the third parties say so on hover.
function boardTitle(u) {
  const b = (L().unit_boards || []).find((x) => x.id === u.board);
  if (!b || b.group_by === "kind") return "Fire";
  return b.title || b.id;
}
// What the box offers for the word being typed: the units whose code starts with it (what was typed, first), then other
// agencies' units found by any part of their code or their group's name ("pd", "coned", "keyholder"), grouped by board.
const ADD_SUGG_MAX = 12;
function addMatches(cands, q) {
  if (!q) return [];
  const words = (u) => boardTitle(u).toLowerCase().split(/[^a-z0-9]+/).filter((x) => x && x !== "agencies");
  const rank = (u) => {
    const n = u.name.toLowerCase();
    if (n === q) return 0;
    if (n.startsWith(q)) return 1;
    if (u.response !== "agency" || q.length < 2) return -1;
    if (unitKey(u.name).includes(unitKey(q)) && unitKey(q)) return 2;
    return words(u).some((x) => x.startsWith(q)) ? 3 : -1;
  };
  const hit = cands.map((u, i) => ({ u, i, r: rank(u) })).filter((x) => x.r >= 0)
    .sort((a, b) => a.r - b.r || a.i - b.i).slice(0, ADD_SUGG_MAX);
  const order = [];                                   // groups in the order they first come
  for (const x of hit) if (!order.includes(boardTitle(x.u))) order.push(boardTitle(x.u));
  return hit.sort((a, b) => order.indexOf(boardTitle(a.u)) - order.indexOf(boardTitle(b.u))).map((x) => x.u);
}
function addSuggRow(inc, u, i) {
  const li = el("li", i === addUnit.idx ? "on" : "");
  li.id = `o-sugg-${i}`;
  li.setAttribute("role", "option");
  li.setAttribute("aria-selected", String(i === addUnit.idx));
  li.append(el("b", "", u.name));
  if (roleOf(u.status) === "oos") li.append(el("span", "warn small", unitStatus(u.status).name));
  else if (awayOn(u, inc.id)) li.append(el("span", "warn small", `On ${u.incident_number || "another call"}`));
  else if (u.third_party) li.append(el("span", "dim small", "Third party"));
  else if (u.title || u.department) li.append(el("span", "dim small", u.title || u.department));
  li.addEventListener("mousedown", (e) => { e.preventDefault(); takeAddUnit(u.name); });
  return li;
}
function takeAddUnit(name) {             // the suggestion in place of the word being typed
  const input = $("#o-unit"), w = addLastWord(input);
  input.value = w ? input.value.slice(0, w.start) + name : name;
  hideAddSugg();
  renderAddPreview();
}
function addUnitKeys(e) {
  const input = $("#o-unit"), w = addLastWord(input);
  // Enter on a word that is a unit as typed ("RBPD", with RBPD1, RBPD2 offered) adds, unless a suggestion was picked
  const exact = !addUnit.moved && w && addUnit.items.some((u) => u.name.toLowerCase() === w.text.toLowerCase());
  if (addUnit.items.length && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
    e.preventDefault();
    addUnit.idx = (addUnit.idx + (e.key === "ArrowDown" ? 1 : -1) + addUnit.items.length) % addUnit.items.length;
    addUnit.moved = true;
    suggestAddUnit();
  } else if (addUnit.items.length && (e.key === "Tab" || (e.key === "Enter" && !exact))) {
    e.preventDefault();
    takeAddUnit(addUnit.items[addUnit.idx].name);
  } else if (e.key === "Enter") {                 // the units typed (or taken): Responding
    e.preventDefault();
    hideAddSugg();
    const first = addStatuses(addTaken(selected()))[0];
    if (first) submitAddUnit(first.code);
  } else if (e.key === "Escape") {
    e.preventDefault();
    e.stopPropagation();
    if (addUnit.items.length) hideAddSugg(); else closeAddUnit(true);
  }
}
async function submitAddUnit(status) {
  const inc = selected(), err = $("#o-error");
  flash(err);
  if (!inc) return;
  const typed = $("#o-unit").value.trim();
  if (!typed) return flash(err, "Enter a unit");
  const got = addParse(inc).map((g) => (g.why === "typing" ? { ...g, why: "unknown" } : g));
  const unknown = got.filter((g) => g.why === "unknown").map((g) => g.text);
  const here = got.filter((g) => g.why === "here").map((g) => g.unit.name);
  let take = got.filter((g) => !g.why).map((g) => g.unit);
  const notes = [];
  // several: one out of service is left out (said), not the reason none go; one alone, the server says why
  const oos = take.length > 1 ? take.filter((u) => roleOf(u.status) === "oos" && u.response !== "agency") : [];
  if (oos.length) {
    take = take.filter((u) => !oos.includes(u));
    notes.push(`Not available: ${oos.map((u) => `${u.name} ${u.status}`).join(", ")}`);
  }
  if (here.length) notes.push(`Already on this event: ${here.join(", ")}`);
  if (!take.length) {
    if (unknown.length) notes.unshift(unknown.length === 1 && got.length === 1 ? `No unit ${unknown[0]}` : `Not found: ${unknown.join(", ")}`);
    return flash(err, notes.join(". "));
  }
  const op = needOperator(err);
  if (!op) return;
  const away = take.filter((u) => awayOn(u, inc.id));
  if (away.length && !await UI.confirm(away.length === 1
    ? `${away[0].name} is on ${away[0].incident_number || "another call"}. Move it here?`
    : `${away.map((u) => `${u.name} is on ${u.incident_number || "another call"}`).join(", ")}. Move them here?`,
  { ok: "Move", danger: false })) return;
  const sent = sentFrom(inc, "add-unit");
  try {
    const r = await api("POST", `/api/cad/incident/${inc.id}/attach`, { unit_ids: take.map((u) => u.id), status, operator: op });
    if (r.moved && r.moved.length) UI.toast(`Moved ${r.moved.join(", ")}`, "info");
    if (!sent.here()) {
      const not = unknown.length ? [`Not found: ${unknown.join(", ")}`] : [];
      UI.toast(`${incTitle(inc)}: ${[`Added ${take.map((u) => u.name).join(", ")}`, ...not, ...notes].join(". ")}`, "info");
      return;
    }
    if (unknown.length) {                         // the rest stay in the box, to fix: the note says so
      $("#o-unit").value = unknown.join(" ");
      renderAddPreview();
      flash(err, [`Added ${take.map((u) => u.name).join(", ")}`, `Not found: ${unknown.join(", ")} (fix or clear)`, ...notes].join(". "));
      $("#o-unit").focus();
      return;
    }
    closeAddUnit();
    if (notes.length) UI.toast(`Added ${take.map((u) => u.name).join(", ")}. ${notes.join(". ")}`, "info");
  } catch (e) {
    sent.refused(err, e.message);
  }
}

async function setUnitStatus(uid, status, note = "", call, incident_id) {   // call: the incident row's (a placeholder: that call only)
  try {
    await api("POST", `/api/cad/unit/${uid}/status`, { status, operator: operator(), note, ...(call ? { call } : {}),
      ...(incident_id ? { incident_id } : {}) });
  } catch (e) {
    UI.toast(e.message, "err");
  }
}

// ---- location box with gazetteer suggestions -------------------------------------------------
// #204: the keys of a picker: ↑ / ↓ move the highlight, Tab takes the highlighted suggestion and goes on to the next
// field, Esc closes the list and stays, Enter does what it always did (the form's submit). A named place is shown with
// its street address ("Sample Market · 40 Example Rd") and taken as "<street address> @ <place>" ("@ <place>"
// when the data has no address: type it in front of the @); its cross streets fill the form's Cross streets (unless
// edited by hand). opts: {cross: the cross street input, map: the new call's map (newcall-map.js) follows}.

function locationText(m) {             // what the location field says for a suggestion
  if (m && m.place) return m.street_address ? `${m.street_address} @ ${m.place}` : `@ ${m.place}`;
  return (m && m.label) || "";
}
// A suggestion's words (the location box, a note's "@" list): a name at the address typed, "120 Example Ave @ Sample
// Fitness" (the server's at_address / at); a place by its name, "Sample Market · 40 Example Rd" (the address from the
// data, or none); else its label ("Example Ave & Sample St": meet, two streets typed, where they meet).
function suggestionHead(m, meet) {
  const at = m.at_address || m.at;
  if (at) return [el("b", "", m.street_address || at), el("span", "sg-at", `@ ${m.place || m.label}`)];
  if (m.place) {
    return [el("b", "", m.place),
      el("span", m.street_address ? "sg-addr" : "sg-addr dim", m.street_address ? `· ${m.street_address}` : "· no street address")];
  }
  return [el("b", "", meet ? m.name : m.label)];
}
const SURE_MIN = 0.9, SURE_LEAD = 0.3;
function sureReading(a, b) {          // the location box's best match is the one sure reading (box.suggest)
  return !!a && a.kind === "address" && a.lat != null && (a.confidence || 0) >= SURE_MIN
    && (a.confidence || 0) - ((b && b.confidence) || 0) >= SURE_LEAD;
}

function placeKept(box, value) {       // the picked place still named at the end of the field ("... @ Sample Market")?
  const p = box.picked && box.picked.place;
  return !!p && value.trim().toLowerCase().endsWith(`@ ${p}`.toLowerCase());
}

function addressBox(input, geoNote, list, opts = {}) {
  const box = { picked: null, timer: null, seq: 0, items: [], idx: 0, autoCross: "" };
  const ours = () => ((L().geo_town_order || []).slice(0, 2));
  const map = () => (opts.map && window.NewCallMap ? NewCallMap : null);
  const note = () => {
    const p = box.picked;
    geoNote.className = "geo span2" + (p ? "" : " warn");
    if (p) {
      let t = `Map: ${p.label} (${p.kind}${p.confidence != null ? `, ${Math.round(p.confidence * 100)}%` : ""})`;
      if (p.moved) t += " · point moved on the map";
      if (p.suggested) t += " · suggested: Save to place it";
      if (p.place && !p.street_address && !input.value.trim().replace(/@.*$/, "").trim()) {
        t += ` · ${p.lat.toFixed(5)}, ${p.lon.toFixed(5)} · no street address: type one before the @`;
      }
      setText(geoNote, t);
    } else if (!input.value.trim()) setText(geoNote, "");
    else if (cad.state && !cad.state.geocoder) setText(geoNote, "No geocoder: no map point");
    else setText(geoNote, "No match picked: saved as typed");
  };
  const close = () => {
    show(list, false);
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    if (map()) map().candidates([], -1);
  };
  const draw = () => {
    const ms = box.items;
    list.replaceChildren(...ms.map((m, i) => {
      const li = el("li", i === box.idx ? "on" : "");
      li.id = `${list.id}-${i}`;
      li.setAttribute("role", "option");
      li.setAttribute("aria-selected", String(i === box.idx));
      const meet = m.kind === "intersection" && m.name && m.exact != null;   // two streets typed (#213): where they meet
      li.append(...suggestionHead(m, meet));
      if (m.town) li.append(el("span", "town" + (ours().includes(m.town) ? " ours" : ""), m.town));
      li.append(el("span", "dim small", meet ? "intersection" : `${m.kind} ${Math.round(m.confidence * 100)}%`));
      if (m.cross && !meet) li.append(el("span", "dim small sg-cross", `x ${m.cross}`));
      li.addEventListener("mousedown", (e) => { e.preventDefault(); box.take(m); });
      li.addEventListener("mouseenter", () => { if (box.idx !== i) { box.idx = i; mark(); } });
      return li;
    }));
    if (!ms.length) list.replaceChildren(el("li", "dim", box.error || "No match"));
    else {
      if (box.more) list.append(el("li", "hint dim small", `+${box.more} more of ${box.total}: keep typing`));
      list.append(el("li", "hint dim small", "↑↓ choose · Tab take · Esc close"));
    }
    show(list, true);
    input.setAttribute("aria-expanded", "true");
    mark();
  };
  const mark = () => {
    [...list.children].forEach((li, i) => { li.classList.toggle("on", i === box.idx && i < box.items.length); li.setAttribute("aria-selected", String(i === box.idx)); });
    const on = list.children[box.idx];
    if (on && box.items.length && on.scrollIntoView) on.scrollIntoView({ block: "nearest" });   // a long list (#213) scrolls
    if (box.items.length) input.setAttribute("aria-activedescendant", `${list.id}-${box.idx}`);
    if (map()) map().candidates(box.items, box.idx);
  };
  const lookup = async () => {
    const q = input.value.trim();
    const my = ++box.seq;
    if (q.length < 3) { box.items = []; close(); return note(); }
    try {
      const r = await api("GET", `/api/cad/geocode?q=${encodeURIComponent(q)}`);
      if (my !== box.seq) return;
      box.items = r.matches || [];
      box.error = r.error || "";
      box.more = r.more || 0;
      box.total = r.total || box.items.length;
      box.idx = 0;
      if (document.activeElement === input) draw(); else close();
    } catch (e) {
      box.items = [];
      close();
    }
    note();
  };
  box.take = (m, how) => {              // a suggestion (or a map pick) becomes the location
    box.picked = m;
    input.value = locationText(m);
    box.items = [];
    close();
    note();
    if (opts.cross) {                   // the block's cross streets, unless the dispatcher wrote their own
      const c = opts.cross;
      if (!c.value.trim() || c.value.trim() === box.autoCross) { c.value = m.cross || ""; box.autoCross = c.value; }
    }
    if (map()) map().chosen(m, how);
  };
  input.addEventListener("input", () => {
    if (box.picked && placeKept(box, input.value)) {        // the street address typed in front of "@ <place>": still it
      note();
      return;
    }
    box.picked = null;
    note();
    if (map()) map().chosen(null);
    clearTimeout(box.timer);
    box.timer = setTimeout(lookup, 250);
  });
  input.addEventListener("keydown", (e) => {
    const open = !list.hidden && box.items.length > 0;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!open) return;
      e.preventDefault();
      box.idx = (box.idx + (e.key === "ArrowDown" ? 1 : -1) + box.items.length) % box.items.length;
      mark();
    } else if (e.key === "Tab") {        // take the highlighted one, then the browser moves on (Shift+Tab: back, nothing taken)
      if (open && !e.shiftKey) box.take(box.items[box.idx]);
      else close();
    } else if (e.key === "Escape" && !list.hidden) {
      e.preventDefault();               // ui.js: a list closes first, the field stays
      e.stopPropagation();
      close();
    }
  });
  input.addEventListener("blur", () => setTimeout(() => { if (document.activeElement !== input) close(); }, 150));
  input.addEventListener("focus", () => { if (box.items.length && !box.picked && input.value.trim()) draw(); });
  box.set = (value, picked) => {
    input.value = value || "";
    box.picked = picked;
    box.items = [];
    box.autoCross = "";
    ++box.seq;                          // (a suggestion still being looked up is for the old value)
    close();
    note();
    if (map()) map().chosen(picked && picked.lat != null ? picked : null, "set");
  };
  // An event with no map point: the gazetteer's one sure reading of its address pre-selected (an exact address, >= 90%,
  // 30 points ahead of the next), so Save places it; the address as it is. None sure: nothing picked, as before.
  box.suggest = async () => {
    const q = input.value.trim();
    const my = ++box.seq;
    if (box.picked || q.length < 3) return;
    try {
      const ms = ((await api("GET", `/api/cad/geocode?q=${encodeURIComponent(q)}`)).matches || []);
      if (my !== box.seq || box.picked || input.value.trim() !== q) return;
      const [a, b] = ms;
      if (!sureReading(a, b)) return;
      box.picked = { ...a, suggested: true };
      note();
      if (map()) map().chosen(box.picked, "set");
    } catch (e) { /* no suggestion */ }
  };
  box.move = (lat, lon) => {            // the pin dragged: the point moves, the address stays as typed
    const p = box.picked || { label: input.value.trim() || "Point on the map", kind: "point", confidence: null };
    box.picked = { ...p, lat, lon, moved: true };
    note();
  };
  box.geo = () => {
    const p = box.picked;
    if (!p) return {};
    const out = { lat: p.lat, lon: p.lon, geo_label: p.moved ? `${p.label} (moved on the map)` : p.label };
    if (p.suggested && !p.moved) out.geo_suggested = true;      // (a feed's point may still replace it)
    if (p.place && placeKept(box, input.value)) out.place = p.place;
    return out;
  };
  return box;
}

// ---- new incident / edit ----------------------------------------------------------------

function entryClass() {
  const t = $("#f-type").value, s = $("#f-subtype").value;
  const auto = !t || isEmergency(t, s);
  if (!cad.emergTouched) $("#f-emergency").checked = auto;
  setText($("#f-class"), t ? (cad.emergTouched && $("#f-emergency").checked !== auto
    ? `(type says ${auto ? "emergency" : "non-emergency"})` : "(by type)") : "");
  show($("#f-until-w"), !$("#f-emergency").checked);
}

function openNew() {
  leaveView();
  cad.mode = "new";
  cad.sel = null;
  cad.rec = null;
  formOpened("new");
  $("#new-form").reset();
  newAddr.set("", null);
  qualSelect($("#f-qual"), "");
  cad.emergTouched = false;
  fillSubtypes($("#f-subtype"), "");
  airportForm("f", Object.fromEntries(AirportLayer.FIELDS.map((k) => [k, ""])));
  entryClass();
  flash($("#f-error"));
  render();
  if (window.NewCallMap) NewCallMap.open();          // the big map beside the fields (#204): made once, reused
  if (window.innerWidth <= 1100) $("#detail").scrollIntoView({ behavior: "smooth", block: "start" });
  $("#f-address").focus();                            // the call is taken Location first (#204)
}

// The new call's fields in the order the call is taken (#204); Tab / Shift+Tab go through these and nothing between them.
const NEW_CALL_ORDER = ["#f-address", "#f-name", "#f-caddr", "#f-phone", "#f-type", "#f-subtype", "#f-remarks"];

function callerSameAsLocation() {      // the caller is at the location: its street address (not the "@ place" part)
  const p = newAddr.picked, v = $("#f-address").value.trim();
  const street = p && p.place && placeKept(newAddr, v) ? v.replace(/\s*@.*$/, "").trim() : v;
  $("#f-caddr").value = street;
}

async function createIncident(e) {
  e.preventDefault();
  flash($("#f-error"));
  const body = {
    type: $("#f-type").value, subtype: $("#f-subtype").value,
    address: $("#f-address").value.trim(), cross_street: $("#f-cross").value.trim(),
    ...($("#f-unit").value.trim() ? { unit: $("#f-unit").value.trim() } : {}),   // (none: one typed at the end of the address is taken)
    caller_name: $("#f-name").value.trim(), caller_address: $("#f-caddr").value.trim(), phone: $("#f-phone").value.trim(),
    received_via: $("#f-via").value, remarks: $("#f-remarks").value.trim(), emergency: $("#f-emergency").checked,
    until_at: $("#f-emergency").checked ? null : fromLocalInput($("#f-until").value),
    operator: operator(), ...newAddr.geo(), location_qualifier: $("#f-qual").value,
  };
  airportBody("f", body);
  if (body.subtype.startsWith("kind:")) { body.kind = body.subtype.slice(5); body.subtype = ""; }
  if (!body.type) { $("#f-type").focus(); return flash($("#f-error"), "Pick a type"); }
  if (createIncident.busy) return;
  createIncident.busy = true;
  const n = formOpenings.new, here = () => cad.mode === "new" && formOpenings.new === n;
  try {
    const inc = await api("POST", "/api/cad/incident", body);
    if (here()) selectIncident(inc.id); else UI.toast(`${incTitle(inc)} created${inc.address ? `, ${inc.address}` : ""}`, "ok");
  } catch (err) {
    if (here()) flash($("#f-error"), err.message);
    else UI.toast(`New call${body.address ? ` at ${body.address}` : ""} not created: ${err.message}`, "err");
  } finally {
    createIncident.busy = false;
  }
}

function keepOption(sel, code, label, why = "retired") {   // a retired type (or a subtype off the map) stays
  code = code || "";                                          // shown on the event that has it
  if (code && ![...sel.options].some((o) => o.value === code)) {
    const o = el("option", "", `${label} (${why})`);
    o.value = code;
    sel.append(o);
  }
  sel.value = code;
}
function keepSubtype(sel, t, s) {      // an old event's (or card's) subtype the map no longer allows: shown, not offered
  const gone = (L().event_subtypes || []).some((x) => x.code === s && x.retired);
  keepOption(sel, s, nameOf("event_subtypes", s), gone ? "retired" : `not for ${nameOf("event_types", t)}`);
  sel.disabled = sel.options.length < 2;
}

function openEdit() {
  const inc = selected();
  if (!inc) return;
  keepOption($("#e-type"), inc.type, typeLabel(inc.type));
  fillSubtypes($("#e-subtype"), inc.type);
  keepSubtype($("#e-subtype"), inc.type, inc.subtype);
  editAddr.set(inc.address, inc.lat != null ? { lat: inc.lat, lon: inc.lon, label: inc.geo_label || inc.address, kind: "current", confidence: 1,
                                                place: inc.place || "", street_address: inc.place_address || "" } : null);
  if (inc.lat == null && isOpen(inc)) editAddr.suggest();
  qualSelect($("#e-qual"), inc.location_qualifier || "");
  $("#e-cross").value = inc.cross_street || "";
  $("#e-name").value = inc.caller_name || "";
  $("#e-caddr").value = inc.caller_address || "";
  $("#e-phone").value = inc.phone ? inc.phone_shown || inc.phone : "";
  $("#e-unit").value = inc.unit || "";
  for (const id of ["#e-unit", "#e-phone"]) $(id).dispatchEvent(new Event("input"));    // (the check, for what was filled)
  $("#e-via").value = inc.received_via || "";
  $("#e-emergency").checked = !!inc.emergency;
  show($("#e-until-w"), !inc.emergency);               // non-emergency only (it closes a notice, never a call)
  $("#e-until").value = toLocalInput(inc.until_at);
  $("#e-remarks").value = inc.remarks || "";
  airportForm("e", inc);
  const closed = inc.status === "closed";          // always quiet: it stays closed (the server: quiet only)
  $("#e-quiet").checked = closed;
  show($("#e-quiet-w"), !closed);
  show($("#e-closed"), closed);
  flash($("#e-error"));
  formOpened("edit");
  show($("#edit-form"), true);
}

async function saveEdit(e) {
  e.preventDefault();
  const inc = selected();
  if (!inc) return;
  const body = { type: $("#e-type").value, subtype: $("#e-subtype").value, cross_street: $("#e-cross").value.trim(),
    caller_name: $("#e-name").value.trim(), caller_address: $("#e-caddr").value.trim(), phone: $("#e-phone").value.trim(),
    received_via: $("#e-via").value, remarks: $("#e-remarks").value.trim(), until_at: fromLocalInput($("#e-until").value),
    operator: operator() };
  if ($("#e-quiet").checked || inc.status === "closed") body.quiet = true;    // never its status either way
  airportBody("e", body);
  if ($("#e-emergency").checked !== !!inc.emergency) body.emergency = $("#e-emergency").checked;
  if ($("#e-qual").value !== (inc.location_qualifier || "")) body.location_qualifier = $("#e-qual").value;   // never the point
  if ($("#e-unit").value.trim() !== (inc.unit || "")) body.unit = $("#e-unit").value.trim();
  const addr = $("#e-address").value.trim();
  if (addr !== (inc.address || "") || (editAddr.picked && editAddr.picked.kind !== "current")) {
    body.address = addr;
    body.location_qualifier = $("#e-qual").value;      // with the address (another address without one: it goes)
    Object.assign(body, editAddr.geo());
  }
  const sent = sentFrom(inc, "edit");
  try {
    await api("POST", `/api/cad/incident/${inc.id}`, body);
    if (sent.here()) show($("#edit-form"), false);
    if (inc.status === "closed" && cad.extra.has(inc.id)) {       // a closed one opened from Records: no push carries it
      cad.extra.set(inc.id, await api("GET", `/api/cad/incident/${inc.id}`));
      render();
    }
    if (body.type !== inc.type || body.subtype !== inc.subtype || "emergency" in body) {
      setTimeout(() => { if (sent.here()) recommend(); }, 300);
    }
  } catch (err) {
    sent.refused($("#e-error"), err.message);
  }
}

// A page's location its own words don't confirm (#176: no cross street fits, another town, two readings, a sound-alike):
// not on the map; the readings to pick from, best first. Picking one places the event (an edit like any other).
function unconfirmed(inc) {
  return inc.lat == null && Array.isArray(inc.geo_alts) && inc.geo_alts.some((a) => !a.second);
}
// The page's two readings named two places: the one the card does not show, beside the address it keeps.
function otherHeard(inc) {
  return (Array.isArray(inc.geo_alts) ? inc.geo_alts : []).filter((a) => a.second);
}
function renderGeoAlts(inc) {
  const box = $("#d-geo-alts");
  const heard = isOpen(inc) ? otherHeard(inc) : [];
  const alts = !isOpen(inc) ? [] : unconfirmed(inc) ? [...inc.geo_alts.filter((a) => !a.second), ...heard] : heard;
  const can = !BOARD && canDo("dispatch");
  const sig = JSON.stringify([inc.id, alts, can]);
  show(box, alts.length > 0);
  if (box._sig === sig) return;
  box._sig = sig;
  box.replaceChildren();
  if (!alts.length) return;
  if (unconfirmed(inc)) box.append(el("div", "dim small", can ? "Which one did the page mean?" : "Readings of the page:"));
  for (const a of alts) {
    if (a === heard[0]) box.append(el("div", "dim small", "Also heard:"));
    const b = el("button", "mini geo-alt");
    b.type = "button";
    const off = a.lat == null;
    b.append(el("span", "", a.label), el("span", "dim small", [a.why, off ? "" : Number(a.confidence || 0).toFixed(2)].filter(Boolean).join(" · ")));
    if (off) b.title = "Not on the map: sets the address text only, no pin";
    b.disabled = !can;
    b.addEventListener("click", () => pickGeoAlt(inc.id, a));
    box.append(b);
  }
}
async function pickGeoAlt(id, a) {
  try {
    // (not on the map: the words only, never a pin, nor one guessed for them; geo_suggested: no person's pin)
    const at = a.lat == null ? { lat: null, lon: null, geo_label: "", geo_suggested: true }
      : { lat: a.lat, lon: a.lon, geo_label: a.label };
    await api("POST", `/api/cad/incident/${id}`, { address: a.label, ...at, operator: operator() });
  } catch (err) {
    UI.toast(err.message, "err");
  }
}

// ---- map ----------------------------------------------------------------------------------

function renderMap(inc) {               // the working event's map: cadmap.js (every call and rig, focused on this one)
  if (window.CadMap) CadMap.detail(inc);
}

// ---- unit board ---------------------------------------------------------------------------

function unitGroups() {
  // On a board (or off the boards but still committed), in the data file's order. The joint-response
  // units (Rye Brook's) are direct units: grouped by kind with PCFD's, tagged. [key, title, rows, board]
  const all = units().filter((u) => u.board || u.incident_id);
  const boards = L().unit_boards || [];
  const taken = new Set();
  const groups = [];
  const take = (key, title, pred, board) => {
    const rows = all.filter((u) => !taken.has(u.id) && pred(u));
    rows.forEach((u) => taken.add(u.id));
    if (rows.length) groups.push([key, title, rows, board]);
  };
  for (const b of boards) {
    if (b.group_by === "kind") {
      for (const [title, kinds] of KIND_GROUPS) {
        take(`${b.id}/${title}`, title, (u) => u.board === b.id && !u.mutual_aid && u.response !== "agency" && kinds.includes(u.kind), b);
      }
      take(`${b.id}/rest`, b.rest_title || b.title, (u) => u.board === b.id, b);
    } else {
      take(b.id, b.title, (u) => u.board === b.id, b);
    }
  }
  take("off", "Off board, on a call", () => true, null);
  return groups;
}

// Its status on the call is by the radio's sound alone (talking.py): the board says so too.
function unsureRig(u) {
  const inc = u.incident_id && incidents().find((i) => i.id === u.incident_id);
  return !!inc && (inc.assignments || []).some((a) => a.name === u.name && !a.cleared_at && a.unconfirmed);
}

function renderUnits() {
  const box = $("#units");
  const groups = unitGroups();
  if (!groups.length) {
    if (!box.querySelector(".empty")) box.replaceChildren(el("div", "empty", "None"));
    return;
  }
  box.querySelector(":scope > .empty")?.remove();
  const keys = groups.map(([k]) => k);
  for (const g of [...box.querySelectorAll(":scope > .ugroup")]) if (!keys.includes(g.dataset.group)) g.remove();
  groups.forEach(([key, title, all, board], i) => {
    const fold = !!(board && board.folded);
    let g = [...box.children].find((c) => c.dataset.group === key);
    if (!g) {
      g = el("section", "ugroup");
      g.dataset.group = key;
      const h = el("h3", "", title);
      if (fold) {                               // folded: shown once opened (or for the units on a call)
        h.className = "fold";
        h.tabIndex = 0;
        h.setAttribute("role", "button");
        const flip = () => {
          if (cad.openBoards.has(board.id)) cad.openBoards.delete(board.id); else cad.openBoards.add(board.id);
          renderUnits();
        };
        h.addEventListener("click", flip);
        h.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); flip(); } });
      }
      g.append(h, el("ol", "list ulist"));
    }
    let rows = all;
    if (fold) {
      const open = cad.openBoards.has(board.id);
      const on = all.filter((u) => u.incident_id);
      if (!open) rows = on;
      g.classList.toggle("folded", !open && !on.length);
      g.querySelector("h3").setAttribute("aria-expanded", String(open));
      setText(g.querySelector("h3"), `${open ? "▾" : "▸"} ${title} (${all.length}${on.length ? `, ${on.length} on calls` : ""})`);
    }
    if (box.children[i] !== g) box.insertBefore(g, box.children[i] || null);
    syncList(g.querySelector("ol"), rows, {
      key: (u) => String(u.id),
      sig: (u) => JSON.stringify([u.status, u.assumed, u.status_at, u.incident_number, u.out_of_service, u.spare, cad.openUnit === u.id,
        talkSig(u.name), window.Responding ? Responding.manSig(u.id) : "",
        cad.ask && cad.ask.uid === u.id && cad.ask.where === "board" ? cad.ask.status : null, cad.listSig.length,
        cad.pick && cad.pick.uid === u.id ? cad.pick.status : null, !BOARD && onMap(u.name),
        cad.openUnit === u.id ? [cad.sel, (u.incident_ids || []).join(), u.incident_id] : null, unsureRig(u)]),
      make: () => {
        const li = el("li", "urow item");
        hoverRig(li);
        const flip = () => {
          const id = Number(li.dataset.key);
          cad.openUnit = cad.openUnit === id ? null : id;
          if (cad.ask && cad.ask.where === "board") cad.ask = null;
          renderUnits();
        };
        if (!BOARD) {
          li.tabIndex = 0;
          li.addEventListener("keydown", (e) => {
            if (e.target === li && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); flip(); }
          });
        }
        li.addEventListener("click", (e) => {
          if (e.target.closest("button, a, input, form")) return;
          flip();
        });
        return li;
      },
      fill: (li, u) => {
        const oos = roleOf(u.status) === "oos";
        const talk = Radio.talkingFor(u.name);
        li.className = "urow item" + (cad.openUnit === u.id ? " open" : "") + (oos ? " oos" : "") + (u.assumed ? " asm" : "")
          + (talk ? (talk.ended ? " talked" : " talking") : "");
        li.style.setProperty("--st", unitStatus(u.status).bg || "#9AA3AD");     // Dispatch's rig tile: its status edge (#205)
        li._rig = u.name;
        li.dataset.remUnit = u.name;                                          // "DP 6 min" (reminders.js)
        li.dataset.remChip = "";
        li.dataset.remSlot = ".ust";                                          // the chip after its status and time
        const head = el("div", "uh");
        const name = el("b", "un", u.name);
        name.title = [u.title, u.spoken && u.spoken !== u.name ? `said "${u.spoken}"` : "", u.department, u.spare ? "spare" : ""]
          .filter(Boolean).join(", ");
        head.append(name);
        const j = jointOf(u.name);
        if (j) { const t = el("span", "chip joint", j.tag); t.title = `${j.town}, joint response`; head.append(t); }
        else if (u.mutual_aid && u.department
          && !((L().unit_boards || []).find((b) => b.id === u.board)?.title || "").includes(u.department)) {
          head.append(el("span", "chip dept", u.department));       // not already said by its group's title
        }
        if (u.title) { const t = el("span", "utitle dim small", u.title); t.title = u.title; head.append(t); }
        if (!BOARD) li.setAttribute("aria-expanded", String(cad.openUnit === u.id));
        if (u.spare) head.append(el("span", "chip spare", "spare"));
        if (talk) {
          const tb = el("span", "talk-badge", `${talk.ended ? "Ended" : "TX"} ${chName(talk)}`);
          tb.title = [talk.radio_id ? `Radio ${talk.radio_id}` : "", talk.label || talk.alias || ""].filter(Boolean).join(", ");
          head.append(tb);
        }
        if (!BOARD && onMap(u.name)) head.append(followBtn(u.name));
        const ust = el("span", "ust");                                        // the status and its time: one piece (#205)
        ust.append(lighter(statusChip(u.status, agencySet(u) ? statusLabel(u, u.status) : undefined), u), since(el("span", "ut"), u.status_at, true));   // compact, exact on hover (#209)
        if (unsureRig(u)) {
          const q = el("span", "auto-src unsure", "?");
          q.title = "Unconfirmed: talked with 60 Control, words not understood";
          ust.append(q);
        }
        head.append(el("span", "spacer"), ust);
        const man = window.Responding && Responding.mark(u);              // manned (#1441): beside the status
        if (man) ust.before(man);
        li.replaceChildren(head);
        const sub = [];
        if (u.incident_number) {
          const a = el("a", "inc-link", u.incident_number);
          a.href = "#";
          a.addEventListener("click", (e) => { e.preventDefault(); selectIncident(u.incident_id); });
          sub.push(a);
        }
        if (oos && u.out_of_service) { const w = el("span", "why", u.out_of_service); w.title = u.out_of_service; sub.push(w); }
        if (sub.length) { const d = el("div", "usub"); d.append(...sub); li.append(d); }
        if (cad.openUnit === u.id) li.append(statusButtons(u, "board"));
      },
      empty: "None",
    });
  });
  dropGoneHover();
  if (window.Reminders) Reminders.dirty();        // (drawn outside render() too: a row opened, a board folded)
}

function renderUnitLog() {
  syncList($("#unit-log"), (cad.state && cad.state.unit_log) || [], {
    key: (e) => String(e.id), sig: (e) => String(e.id), make: () => el("li", "ev"),
    fill: (li, e) => {
      const meta = el("div", "meta");
      meta.append(el("span", "t", fmtTime(e.at, true)));
      if (e.operator) meta.append(opSpan(e.operator));
      li.replaceChildren(meta, el("div", "txt", e.text));
    },
    empty: "None",
  });
}

// ---- records (incident database, CSV, counts) and lists ---------------------------------------

function openOverlay(id, on) {        // a dialog (ui.js: the focus goes in, stays in, and comes back)
  if (on) UI.dialog.open($(id)); else UI.dialog.close($(id));
}

async function renderRecords() {
  if ($("#db-overlay").hidden || Date.now() - cad.dbAt < 3000) return;
  cad.dbAt = Date.now();
  try {
    const [h, a] = await Promise.all([api("GET", "/api/cad/history"), api("GET", "/api/cad/admin")]);
    syncList($("#db-rows"), h.incidents, {
      key: (i) => String(i.id),
      sig: (i) => JSON.stringify([i.status, i.type, i.subtype, i.address, i.unit, i.location_qualifier, i.disposition, i.units, i.closed_at, cad.listSig.length,
                                  canDo("dispatch")]),
      make: () => {
        const tr = el("tr", "ev");
        tr.tabIndex = 0;
        tr.addEventListener("click", () => openFromRecords(Number(tr.dataset.key)));
        tr.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target === tr) openFromRecords(Number(tr.dataset.key)); });
        return tr;
      },
      fill: (tr, i) => {
        const type = el("td");
        const t = el("span", "qt", typeLabel(i.type, i.subtype) || "—");
        if (i.type) t.style.setProperty("--c", typeColor(i.type) || "#9AA3AD");
        type.append(t);
        const st = el("td");
        const es = eventStatus(i);
        st.append(stBadge(el("span"), es.name, es.bg));
        const act = el("td", "act");        // a closed one: "⋯" Reopen, from here too (older than the queue's 24 h, #89)
        if (!isOpen(i) && canDo("dispatch")) act.append(UI.menu.button(`Actions: ${i.number}`, () => closedMenuItems(i), { key: `db-closed:${i.id}` }));
        tr.replaceChildren(el("td", "num", i.number), type, el("td", "loc", locText(i) || "—"), el("td", "t", fmtRecv(i.created_at)),
          el("td", "t", fmtRecv(i.closed_at)), st, el("td", "", i.disposition ? nameOf("dispositions", i.disposition) : ""),
          el("td", "", (i.units || []).join(", ")), el("td", "", i.received_via ? nameOf("received_via", i.received_via) : ""), act);
      },
      empty: "None", cols: 10,
    });
    const rows = Object.entries(a.counts).map(([k, v]) => [k, String(v)]).concat([["Next number", a.next_number], ["Database", a.db]]);
    $("#admin").replaceChildren(...rows.map(([k, v]) => { const d = el("div"); d.append(el("dt", "", k), el("dd", "", v)); return d; }));
  } catch (e) {
    const tr = el("tr");
    tr.append(Object.assign(el("td", "empty", `Load failed: ${e.message}`), { colSpan: 10 }));
    $("#db-rows").replaceChildren(tr);
  }
}

// Records open an older incident that isn't in the live state.
async function openFromRecords(id) {
  if (!incidents().some((i) => i.id === id)) {
    try { cad.extra.set(id, await api("GET", `/api/cad/incident/${id}`)); } catch (e) { UI.toast(e.message, "err"); return; }
  }
  openOverlay("#db-overlay", false);
  selectIncident(id);
}

// ---- run card editor -----------------------------------------------------------------------

function describeSlot(s) {
  return s.all ? "full department" : s.unit ? s.unit : `${s.count} × ${s.kind.replace("|", "/")}`;
}

function renderRunCards() {
  if ($("#settings").hidden || $("#s-runcards").hidden) return;
  const cards = (cad.state && cad.state.run_cards) || [];
  show($("#rc-banner"), !!(cad.state && cad.state.run_cards_default));
  syncList($("#rc-list"), cards, {
    key: (c) => String(c.id),
    sig: (c) => JSON.stringify([c.type, c.slots, c.is_default, c.label, c.phrase, c.remarks, c.confirmed, cad.rcEditing === c.type, cad.listSig.length]),
    make: () => {
      const li = el("li", "rc item");
      li.tabIndex = 0;
      li.addEventListener("click", () => editCard(li._card));
      li.addEventListener("keydown", (e) => { if (e.key === "Enter") editCard(li._card); });
      return li;
    },
    fill: (li, c) => {
      li._card = c;
      li.className = "rc item" + (cad.rcEditing === c.type ? " sel" : "");
      const h = el("div", "row");
      const [t, s] = c.type.split("/");
      h.append(el("b", "", typeLabel(t, s)), el("span", "spacer"));
      const chip = c.confirmed ? el("span", "chip confirmed", "department") : c.is_default ? el("span", "chip default", "default") : el("span", "chip edited", "edited");
      if (c.confirmed) chip.title = `Confirmed: ${c.confirmed}`;      // the department's own card (#105)
      h.append(chip);
      li.replaceChildren(h, el("div", "dim small", c.slots.map(describeSlot).join(", ")), el("div", "dim small", `“…for ${c.phrase}”`));
      if (c.remarks) li.append(el("div", "small rc-remarks", c.remarks));
    },
    empty: "None",
  });
}

function homeDepartment() {
  return L().home_department || "Port Chester FD";
}
function slotRow(slot) {
  const li = el("li", "slot");
  if (slot.all !== undefined) {          // every available PCFD apparatus not already on the card
    li.dataset.all = slot.all || homeDepartment();
    li.append(el("span", "", "Full department"), el("span", "dim", `· ${li.dataset.all}`));
  } else if (slot.unit !== undefined) {
    const s = el("select", "s-unit");
    fillSelect(s, units().filter((u) => u.board && u.response !== "agency").map((u) => [u.name, u.title ? `${u.name} ${u.title}` : u.name]));
    s.value = slot.unit || (units()[0] && units()[0].name) || "";
    li.append(el("span", "dim", "Unit"), s);
  } else {
    const n = el("input", "s-count");
    n.type = "number"; n.min = "1"; n.max = "10"; n.value = String(slot.count || 1);
    const s = el("select", "s-kind");
    const kinds = (L().unit_kinds || []).filter((k) => !k.attach_only && !k.by_name).map((k) => [k.id, k.label.toLowerCase()]);
    const ladder = kinds.some(([k]) => k === "ladder") && kinds.some(([k]) => k === "tower") ? [["ladder|tower", "ladder or tower"]] : [];
    fillSelect(s, [["any", "any apparatus"], ...kinds.slice(0, 1), ...ladder, ...kinds.slice(1)]);
    s.value = slot.kind || "engine";
    li.append(n, el("span", "dim", "×"), s);
  }
  const up = el("button", "mini icon", "↑");
  up.type = "button";
  up.title = "Move up";
  up.addEventListener("click", () => { if (li.previousElementSibling) li.parentNode.insertBefore(li, li.previousElementSibling); });
  const rm = el("button", "mini icon", "✕");
  rm.type = "button";
  rm.title = "Remove";
  rm.addEventListener("click", () => { li.remove(); rcAllSync(); });
  li.append(el("span", "spacer"), up, rm);
  return li;
}
function rcAllSync() {              // one full department per card
  const b = $("#rc-add-all"), has = !!$("#rc-slots").querySelector("li[data-all]");
  b.disabled = has;
  b.title = has ? "This card already calls the full department" : `Every available ${homeDepartment()} apparatus not already on the card`;
}

function rcPlaceholder() {
  const t = $("#rc-type").value, s = $("#rc-subtype").value;
  const sp = L().spoken || {};
  $("#rc-spoken").placeholder = (s && (sp[`${t}/${s}`] || sp[`*/${s}`])) || sp[t] || "Default";
}

function editCard(c) {
  cad.rcEditing = c ? c.type : null;
  const [t, s] = c ? c.type.split("/") : [$("#rc-type").value || "", ""];
  $("#rc-type").value = t;
  fillSubtypes($("#rc-subtype"), t, "Any subtype");
  keepSubtype($("#rc-subtype"), t, s || "");
  $("#rc-spoken").value = c ? c.spoken || "" : "";
  $("#rc-remarks").value = c ? c.remarks || "" : "";
  rcPlaceholder();
  $("#rc-slots").replaceChildren(...(c ? c.slots : [{ kind: "engine", count: 1 }]).map(slotRow));
  rcAllSync();
  show($("#rc-delete"), !!c);
  flash($("#rc-error"));
  renderRunCards();
}

function slotsFromForm() {
  return [...$("#rc-slots").children].map((li) => {
    if (li.dataset.all) return { all: li.dataset.all };
    const u = li.querySelector(".s-unit");
    if (u) return { unit: u.value };
    return { kind: li.querySelector(".s-kind").value, count: Number(li.querySelector(".s-count").value) };
  });
}

async function saveCard(e) {
  e.preventDefault();
  flash($("#rc-error"));
  const t = $("#rc-type").value, s = $("#rc-subtype").value;
  const body = { type: s ? `${t}/${s}` : t, spoken: $("#rc-spoken").value.trim(), remarks: $("#rc-remarks").value.trim(),
                 slots: slotsFromForm(), operator: operator() };
  if (cad.rcEditing && cad.rcEditing !== body.type) body.rename_from = cad.rcEditing;
  try {
    const c = await api("POST", "/api/cad/runcards", body);
    cad.rcEditing = c.type;
    UI.toast("Run card saved");
  } catch (err) {
    flash($("#rc-error"), err.message);
  }
}

async function deleteCard() {
  if (!cad.rcEditing || !(await UI.confirm(`Delete run card ${typeLabel(...cad.rcEditing.split("/"))}?`, { ok: "Delete" }))) return;
  try {
    await api("POST", "/api/cad/runcards/delete", { type: cad.rcEditing, operator: operator() });
    editCard(null);
  } catch (err) {
    flash($("#rc-error"), err.message);
  }
}

function openRunCards() {           // the header button: Settings > Run cards
  location.hash = "#settings/app/runcards";
}
function showRunCards() {           // settings.js, when the Run cards section opens
  const cards = (cad.state && cad.state.run_cards) || [];
  editCard(cards.find((c) => c.type === cad.rcEditing) || cards[0] || null);
}

// ---- state ----------------------------------------------------------------------------------

// What the page holds was read as one person, with one standing, under one set of kept kinds and categories. Any of
// them changed: dropped at once (memory, what is drawn, map popups), before anything is drawn or read again
const readAs = { who: "", kept: "", email: "" };
function accessMoved() {
  const w = cad.who, s = cad.state;
  const who = w ? JSON.stringify([w.email, w.may, w.active]) : "";
  const kept = s && s.preplan ? JSON.stringify([s.preplan.levels, s.premise_levels]) : "";
  const moved = !!(who && readAs.who && who !== readAs.who) || !!(kept && readAs.kept && kept !== readAs.kept);
  const other = !!(w && readAs.email && w.email !== readAs.email);     // another person: their half-filled forms too
  Object.assign(readAs, { who: who || readAs.who, kept: kept || readAs.kept, email: (w && w.email) || readAs.email });
  if (!moved) return false;
  if (window.UI && UI.menu) UI.menu.close();
  for (const forget of cad.forgetters) forget(other);
  return true;
}

function render() {
  accessMoved();
  fillListSelects();
  renderQueue();
  if (window.Radio && Radio.feedIncidents) Radio.feedIncidents(cad.state && cad.state.incidents, serverNow());   // a new county-feed incident: its tone
  if (window.Radio && Radio.worseIncidents) Radio.worseIncidents(cad.state && cad.state.incidents, serverNow());   // one that turned worse
  renderPrealert();
  renderDetail();
  renderUnits();
  renderUnitLog();
  renderRunCards();
  renderRecords();
  renderOperators();
  syncVoice();
  for (const fn of cad.hooks) fn();
  if (window.Reminders) Reminders.apply(true);     // (after the hooks: a row they drew again gets its flash back at once)
  roLockAll();
}

// The operator field: a picker from Settings > Users once there are operators, else free text.
// Signed in through Cloudflare Access (whoami): that person, read-only (the server records them on
// every write whatever the page sends), named from Settings > Users.
function renderOperators() {
  const ops = (cad.state && cad.state.operators) || [];
  const pick = $("#operator-pick"), input = $("#operator");
  const sig = JSON.stringify(ops);
  if (cad.who) {
    show(pick, false);
    show(input, true);
    pick._sig = sig;                    // renamed in Settings: users_rev moves and onState asks whoami again
    return;
  }
  show(pick, ops.length > 0);
  show(input, ops.length === 0);
  if (pick._sig === sig) return;
  pick._sig = sig;
  const want = pick.value || store("sizeup.cad.operator") || "";
  fillSelect(pick, ops.map((n) => [n, n]), "Name");
  pick.value = ops.includes(want) ? want : "";
  pick.classList.toggle("unset", !pick.value);
}

function onState(data) {
  cad.lastMsgAt = Date.now();
  if (data.error) { console.warn("CAD state error:", data.error); renderConn(); return; }
  const changed = !cad.state || cad.state.rev !== data.rev;
  cad.state = data;
  if (window.StaleTab) StaleTab.seen(data.build);        // #1042
  if (window.UpdateNotice) UpdateNotice.seen(data.update, cad.live ? cad.live.boot() : "", data.build);   // update-notice.js
  if (typeof data.time === "number") cad.skew = data.time - Date.now() / 1000;
  const tx = data.transmit || {};
  const pill = $("#tx-pill");
  pill.className = "pill console-only " + (tx.enabled ? "tx-on" : "tx-off");
  setText(pill, tx.enabled ? "Transmit on" : "Transmit off");
  setText($("#tx-note"), tx.enabled ? "" : "Transmit off: logged only");
  $("#tx-note").title = tx.enabled ? "" : tx.note || "";
  if (changed) cad.dbAt = 0;
  if (cad.who && data.users_rev !== undefined && cad.usersRev !== undefined && data.users_rev !== cad.usersRev) loadWho(true);   // Settings > Users changed: a role?
  cad.usersRev = data.users_rev;
  if (data.trains_rev != null && data.trains_rev !== cad.trainsRev) {   // a new train read (#362): the layer reloads now
    cad.trainsRev = data.trains_rev;
    window.dispatchEvent(new CustomEvent("sizeup:trains", { detail: data.trains_rev }));
  }
  if (data.places_rev != null && data.places_rev !== cad.placesRev) {   // the place names changed: the Common places layer asks again
    if (cad.placesRev !== undefined) window.dispatchEvent(new CustomEvent("sizeup:places", { detail: data.places_rev }));
    cad.placesRev = data.places_rev;
  }
  renderConn();
  renderCloud();
  renderTalking();
  render();
}

// [cloud] (docs/cloud.md). On the hub: the station's connection, next to the connection pill (radios,
// speech-to-text and the dispatch voice are the station's). On the station: this console is not the
// CAD of record, the hub's is.
function renderCloud() {
  const c = cad.state && cad.state.cloud;
  const pill = $("#cloud-pill"), banner = $("#cloud-banner");
  show(pill, !!c);
  show(banner, !!(c && c.role === "station"));
  if (!c) return;
  if (c.role === "hub") {
    pill.className = "pill " + (c.state === "ok" ? "ok" : "err");
    setText(pill, c.state === "ok" ? "Station online" : `Station ${c.word || "offline"}`);
    pill.title = c.detail || pill.textContent;           // (all of it when the header cuts it short or makes it a dot)
    return;
  }
  // (Settings > Station > Hub link switches forwarding on and off: no cloud, no pill and no banner)
  pill.className = "pill " + (c.state === "ok" ? "ok" : "warn");
  setText(pill, c.state === "ok" ? "Hub connected" : c.state === "starting" ? "Hub connecting"
    : c.blocked ? "Hub not sending" : "Hub unreachable");
  pill.title = c.detail || pill.textContent;
  const url = c.hub_url || "the hub";
  if (banner.dataset.url !== url) {
    banner.replaceChildren("Station console · changes stay local · CAD of record: ",
      Object.assign(el("a", null, url), { href: `${url}/cad`, target: "_blank", rel: "noopener" }));
    banner.dataset.url = url;
  }
}

// Who is talking now: the header strip, the talk alerts, the unit board highlight (radio.js).
function renderTalking() {
  Radio.update((cad.state && cad.state.talking) || [], (cad.state && cad.state.paging) || []);
}

const newAddr = addressBox($("#f-address"), $("#f-geo"), $("#f-sugg"), { cross: $("#f-cross"), map: true });
const editAddr = addressBox($("#e-address"), $("#e-geo"), $("#e-sugg"), { cross: $("#e-cross") });
qualTyped($("#f-address"), $("#f-qual"));
qualTyped($("#e-address"), $("#e-qual"));
$("#f-caddr-same").addEventListener("click", () => { callerSameAsLocation(); $("#f-caddr").focus(); });
$("#f-caddr").addEventListener("keydown", (e) => {     // ↓ in the empty field: same as the location
  if (e.key === "ArrowDown" && !$("#f-caddr").value.trim() && $("#f-address").value.trim()) { e.preventDefault(); callerSameAsLocation(); }
});
$("#new-form").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.altKey) {     // Ctrl/⌘ Enter: create, from any field
    e.preventDefault();
    $("#new-form").requestSubmit();
    return;
  }
  // Tab / Shift+Tab: the next (previous) of the call's fields in NEW_CALL_ORDER, a disabled one (no subtypes) skipped;
  // past Comments (or before Location) the browser's own order (the rest of the form, then Create, then the map)
  if (e.key !== "Tab" || e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return;
  const order = NEW_CALL_ORDER.map((q) => $(q));
  const at = order.indexOf(e.target);
  if (at < 0) return;
  const step = e.shiftKey ? -1 : 1;
  for (let i = at + step; i >= 0 && i < order.length; i += step) {
    if (!order[i].disabled && order[i].getClientRects().length) {
      e.preventDefault();
      order[i].focus();
      return;
    }
  }
});

$("#new-incident").addEventListener("click", openNew);
$("#new-cancel").addEventListener("click", () => { cad.mode = cad.sel ? "view" : "none"; render(); });
$("#new-form").addEventListener("submit", createIncident);
$("#f-type").addEventListener("change", () => { newSubtypes(); airportForm("f"); entryClass(); });
$("#f-acft-souls").addEventListener("input", () => airportSoulsToLevel("f"));
$("#e-acft-souls").addEventListener("input", () => airportSoulsToLevel("e"));
$("#f-subtype").addEventListener("change", entryClass);
$("#f-emergency").addEventListener("change", () => { cad.emergTouched = true; entryClass(); });
$("#d-acc-type").addEventListener("change", () => fillSubtypes($("#d-acc-sub"), $("#d-acc-type").value));
// the type and subtype go with Accept only when a person picked them here: the same type back is not an edit, and a
// CAD feed keeps its authority over the type (#297)
function accPicked() {
  const ts = $("#d-acc-type");
  return ts._shown !== undefined && `${ts.value}/${$("#d-acc-sub").value}` !== ts._shown;
}
$("#d-accept").addEventListener("click", () => act("accept", accPicked() ? { type: $("#d-acc-type").value, subtype: $("#d-acc-sub").value } : {}));
$("#d-dismiss").addEventListener("click", () => {
  const why = prompt("Dismiss this page: why? (optional)");
  if (why === null) return;
  const inc = selected();
  if (!inc) return;
  const sent = sentFrom(inc);
  const ok = window.Notif ? Notif.confirmClose(inc) : Promise.resolve({});   // hydrants held OOS by it: asked
  ok.then((c) => { if (c) act("dismiss", { reason: why, ...c }, null, sent, inc); });
});
$("#d-close").addEventListener("click", () => {
  const f = $("#close-form");
  show(f, f.hidden);
  if (!f.hidden) formOpened("close");
  flash($("#c-error"));
  if (!f.hidden) $("#c-disp").focus();
});
$("#d-radio-del").addEventListener("click", () => deleteAudio(selected()));
$("#d-reopen").addEventListener("click", () => { const inc = selected(); if (inc) reopenIncident(inc.id); });
$("#q-closed-toggle").addEventListener("click", () => closedFold(!cad.closedOpen));
$("#q-notice-toggle").addEventListener("click", () => noticeFold(!cad.noticesOpen));
$("#d-events-toggle").addEventListener("click", () => timelineFold(!cad.timelineOpen));
$("#c-cancel").addEventListener("click", () => show($("#close-form"), false));
$("#close-form").addEventListener("submit", closeIncident);
$("#d-edit").addEventListener("click", openEdit);
$("#e-emergency").addEventListener("change", () => show($("#e-until-w"), !$("#e-emergency").checked));
$("#e-type").addEventListener("change", () => {     // a new type offers only its subtypes; back to the event's: as it was
  const inc = selected(), t = $("#e-type").value;
  fillSubtypes($("#e-subtype"), t);
  if (inc && t === inc.type) keepSubtype($("#e-subtype"), t, inc.subtype);
  airportForm("e");
});
$("#edit-cancel").addEventListener("click", () => show($("#edit-form"), false));
$("#edit-form").addEventListener("submit", saveEdit);
if (window.FieldCheck) {                              // as you type: aria-invalid, the reason on hover (the server checks again)
  FieldCheck.watch($("#f-unit"), FieldCheck.unit);
  FieldCheck.watchPhone($("#f-phone"));
  FieldCheck.watch($("#e-unit"), FieldCheck.unit);
  FieldCheck.watchPhone($("#e-phone"), () => { const i = selected(); return i ? i.phone_shown || i.phone : ""; });
}
$("#r-refresh").addEventListener("click", () => recommend());
$("#r-preview").addEventListener("click", preview);
$("#r-remarks").addEventListener("input", () => { if (cad.remarks) cad.remarks.edited = true; remarksNote(); });
$("#r-dispatch").addEventListener("click", dispatch);
$("#r-tickall").addEventListener("click", tickAll);
$("#r-full").addEventListener("change", fullChanged);
$("#r-joint").addEventListener("click", addJoint);
$("#r-add-btn").addEventListener("click", () => {
  const id = Number($("#r-add").value);
  if (!id || !cad.rec) return;
  cad.rec.extra.push(id);
  cad.rec.checked.add(id);
  cad.rec.sig = null;
  renderDispatchBox(selected());
});
$("#u-open").addEventListener("click", () => {
  const f = $("#upgrade-form");
  show(f, f.hidden);
  if (!f.hidden) formOpened("upgrade");
  flash($("#u-error"));
  if (!f.hidden) $("#u-info").focus();
});
$("#u-type").addEventListener("change", () => fillSubtypes($("#u-subtype"), $("#u-type").value));
$("#u-recommend").addEventListener("click", () => {
  const t = $("#u-type").value;
  if (!t) return flash($("#u-error"), "Pick the new type first.");
  flash($("#u-error"));
  recommend(t, $("#u-subtype").value);
});
$("#u-preview").addEventListener("click", () => upgrade(null, true));
$("#u-cancel").addEventListener("click", () => { $("#upgrade-form").reset(); show($("#upgrade-form"), false); });
$("#upgrade-form").addEventListener("submit", (e) => upgrade(e, false));
$("#a-add").addEventListener("click", attach);
$("#o-open").addEventListener("click", openAddUnit);
$("#o-cancel").addEventListener("click", () => closeAddUnit(true));
$("#o-form").addEventListener("submit", (e) => e.preventDefault());
$("#o-unit").addEventListener("input", () => { flash($("#o-error")); suggestAddUnit(); renderAddPreview(); });
$("#o-unit").addEventListener("keydown", addUnitKeys);
$("#o-unit").addEventListener("blur", () => setTimeout(hideAddSugg, 150));
$("#note-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const inc = selected(), input = $("#note-text");
  if (!inc || !input.value.trim()) return;
  $("#d-cmts-list")._follow = true;                // your own comment: to the newest, wherever the box was (before the
  try {                                            // answer: the state push with it may come first)
    const units = noteUnits(input.value), places = notePlaces(input.value), typed = input.value;
    await api("POST", `/api/cad/incident/${inc.id}/note`, Object.assign({ text: input.value.trim(), operator: operator() },
                                                                       units.length ? { units } : {}, places.length ? { places } : {}));
    noteSent(inc.id, typed);
    if (cad.extra.has(inc.id)) { cad.extra.set(inc.id, await api("GET", `/api/cad/incident/${inc.id}`)); render(); }
  } catch (err) {
    sentFrom(inc).refused(null, err.message);
  }
});
$("#note-text").addEventListener("input", () => { syncNoteTags(); suggestNote(); });
$("#note-text").addEventListener("keydown", noteKeys);
// Enter adds the comment, Shift+Enter is a new line; an open @ pick list takes Enter first (noteKeys), and so does
// an IME composing a character
$("#note-text").addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || e.shiftKey || e.isComposing || e.defaultPrevented) return;
  e.preventDefault();
  $("#note-form").requestSubmit();
});
$("#d-cmts-list").addEventListener("scroll", () => {          // the reader's place: following the newest or not
  const list = $("#d-cmts-list");
  if (!list.clientHeight) return;                            // hidden (another view): not the reader's doing
  list._follow = cmtsAtEnd(list);
  if (list._follow) show($("#d-cmts-new"), false);
}, { passive: true });
$("#d-cmts-new").addEventListener("click", () => {
  const list = $("#d-cmts-list");
  list._follow = true;
  list.scrollTop = list.scrollHeight;
  show($("#d-cmts-new"), false);
});
$("#d-cmts-only").addEventListener("click", () => commentsAll(false));
$("#d-cmts-all").addEventListener("click", () => commentsAll(true));
$("#note-text").addEventListener("blur", () => setTimeout(hideSugg, 150));
$("#note-text").addEventListener("click", suggestNote);
$("#runcards-open").addEventListener("click", openRunCards);
$("#dispatch-open").addEventListener("click", openDispatch);
window.addEventListener("hashchange", route);
$("#pi-reload").addEventListener("click", () => { if (window.PrealertInfo) PrealertInfo.reload(); });   // a pre-alert's More info
if (BOARD) setText($("#page-title"), "Monitor");
Radio.mountAlerts($("#alerts"));
CadFeed.mount($("#feed"), { state: () => cad.state, radioRow, time: (u) => fmtTime(u, true), rev: () => cad.txRev,
                            off: () => !BOARD && viewTab() === "dispatch" });     // Dispatch: no feed, the rigs (#205)
cad.hooks.push(CadFeed.render);
$("#rc-form").addEventListener("submit", saveCard);
$("#rc-type").addEventListener("change", () => {
  const t = $("#rc-type").value, [ct, cs] = (cad.rcEditing || "").split("/");
  fillSubtypes($("#rc-subtype"), t, "Any subtype");
  if (cs && t === ct) keepSubtype($("#rc-subtype"), t, cs);
  rcPlaceholder();
});
$("#rc-subtype").addEventListener("change", rcPlaceholder);
$("#rc-add-kind").addEventListener("click", () => $("#rc-slots").append(slotRow({ kind: "engine", count: 1 })));
$("#rc-add-unit").addEventListener("click", () => $("#rc-slots").append(slotRow({ unit: "" })));
$("#rc-add-all").addEventListener("click", () => {
  if (!$("#rc-slots").querySelector("li[data-all]")) $("#rc-slots").append(slotRow({ all: homeDepartment() }));
  rcAllSync();
});
$("#rc-new").addEventListener("click", () => editCard(null));
$("#rc-delete").addEventListener("click", deleteCard);
$("#db-close").addEventListener("click", () => openOverlay("#db-overlay", false));
for (const id of ["#db-overlay"]) {
  $(id).addEventListener("click", (e) => { if (e.target === e.currentTarget) openOverlay(id, false); });
}
$("#operator").value = store("sizeup.cad.operator") || "";
$("#operator").addEventListener("input", () => store("sizeup.cad.operator", operator()));
$("#operator-pick").addEventListener("change", () => {
  store("sizeup.cad.operator", operator());
  $("#operator-pick").classList.toggle("unset", !operator());
});
window.addEventListener("keydown", (e) => {        // Esc: the unit's "why?" box first (dialogs: ui.js)
  if (e.key === "Escape" && cad.ask) { cad.ask = null; render(); }
});

// ---- keyboard shortcuts (ui.js: "?" shows them; never while typing) ----------------------------------
// N new incident, / search, G then O / I / R / S a view (G D: the Incident tab too, its old letter), J / K the
// next / previous incident in the queue, Esc closes what is open (a dialog, the incident's open form, the
// new-incident form, an opened unit row).
function queueStep(dir) {
  const items = [...document.querySelectorAll(".queue .q > li.qi")].filter((n) => n.getClientRects().length);
  if (!items.length) return;
  const at = items.findIndex((n) => Number(n.dataset.key) === cad.sel);
  const next = items[at < 0 ? (dir > 0 ? 0 : items.length - 1) : Math.max(0, Math.min(items.length - 1, at + dir))];
  selectIncident(Number(next.dataset.key));
  next.focus({ preventScroll: true });
  next.scrollIntoView({ block: "nearest" });
}
function focusSearch() {
  const here = [...document.querySelectorAll("main:not([hidden]) input[type=search], main:not([hidden]) .tg-filter")]
    .find((n) => n.getClientRects().length && !n.closest("[hidden]"));
  if (here) { here.focus(); here.select(); return; }
  location.hash = "#radio";
  setTimeout(() => { const q = window.RadioNav && RadioNav.on ? $("#rn-q") : $("#rv-q"); q.focus(); q.select(); }, 0);
}
function escapeView(fromField) {
  if (fromField) return;
  for (const [form, cancel] of [["#upgrade-form", "#u-cancel"], ["#close-form", "#c-cancel"], ["#edit-form", "#edit-cancel"],
    ["#o-form", "#o-cancel"]]) {
    if (!$(form).hidden && !$("#d-body").hidden) { $(cancel).click(); return; }
  }
  if (cad.mode === "new") {
    const at = document.activeElement;            // on the new call's map (a click there): leave the map, keep the call
    if (at && at.closest && at.closest("#nc-map-pane")) { at.blur(); return; }
    $("#new-cancel").click();
    return;
  }
  if (cad.openUnit !== null) { cad.openUnit = null; renderUnits(); }
}
if (!BOARD) {
  UI.keys({
    n: () => {                       // already taking a call (the map clicked, say): back to its Location, nothing lost
      if (cad.mode === "new" && !$("#new-form").hidden) { $("#f-address").focus(); return; }
      if (!$("#new-incident").disabled) openNew();
    },
    "/": focusSearch,
    j: () => queueStep(1),
    k: () => queueStep(-1),
    go: () => $("#overview-open").click(),
    gi: () => $("#dispatch-open").click(),
    gd: () => $("#dispatch-open").click(),        // the tab was "Dispatch" (#216)
    gr: () => { location.hash = "#radio"; },
    gs: () => { location.hash = "#settings"; },
    escape: escapeView,
  });
} else UI.keys({ board: true });

// user, 2026-10-07: "can we get the auth info from the cloudflare access auth to identify email that
// was authed with one time code to set the operators name dynamically?"
// whoami (#137: it was asked on every state change, 4 at once): once per page load, one request shared by
// every caller; again (fresh) only when the page comes back into view, after a 401/403, or when
// Settings > Users changed (the state's users_rev). One of those not answered, with someone known, is asked again
// (ever further apart, 64 s at most) only while the page is visible: coming back into view asks anyway.
const whoFetch = { p: null, busy: false };
function whoami(fresh) {
  if (whoFetch.p && (whoFetch.busy || !fresh)) return whoFetch.p;
  whoFetch.busy = true;
  whoFetch.p = fetch("/api/cad/whoami", { credentials: "same-origin", cache: "no-store" })
    .then((r) => (r.ok ? r.json() : null))
    .catch(() => null)
    .finally(() => { whoFetch.busy = false; });
  return whoFetch.p;
}
async function loadWho(fresh) {
  const asked = whoami(fresh), w = await asked;
  cad.whoFailed = !w && !cad.who;                    // never learnt who this is (notices: nothing folded unseen)
  if (whoFetch.counted !== asked) {                  // once for a request, however many callers shared it
    whoFetch.counted = asked;
    clearTimeout(whoFetch.retry);
    if (w) whoFetch.tries = 0;
    else if (cad.who) {                 // asked because it may have changed, and not answered: again, ever further apart
      const wait = Math.min(64000, 2000 * 2 ** (whoFetch.tries = whoFetch.tries || 0));
      whoFetch.tries = Math.min(whoFetch.tries + 1, 5);
      whoFetch.retry = setTimeout(() => { if (!document.hidden) loadWho(true); }, wait);
    }
  }
  if (!w || w.source !== "access") return;
  cad.who = w;
  if (accessMoved()) render();
  const input = $("#operator"), tip = w.email + (w.name === w.email ? " (no name yet: Settings, Users)" : "");
  input.value = w.callsign ? `${w.name} ${w.callsign}` : w.name;
  input.readOnly = true;
  input.classList.add("access");
  input.title = tip;
  input.closest("label").title = tip;
  renderOperators();
  applyRoles();
  if (typeof window !== "undefined" && window.dispatchEvent) window.dispatchEvent(new CustomEvent("sizeup:who"));   // profile.js
}

// Roles (user, 2026-10-08: "admins should be able to set users, dispatchers should not, but first
// login should be able to set whatever i guess"). The server enforces them for whoever signed in
// through Cloudflare Access (sizeup/cad/api.py WRITES); this only shows it: Settings read-only for a
// dispatcher, every action off for a viewer or a deactivated user, each with a banner naming the
// admins. Without Access (whoami enforced: false) nothing changes.
// The roles (platform_admin > app_admin > dispatcher > viewer) and the levels they reach (sizeup/rbac.py MAY).
const CAN = { platform_admin: ["dispatch", "app", "platform"], app_admin: ["dispatch", "app"], dispatcher: ["dispatch"] };
function canDo(need) {             // "dispatch" (run calls) | "app" (the department's Settings) | "platform" (the hub: tokens,
  const w = cad.who;               // spend, retention, hardware, import) | "active" (a vote, a note); "admin" is "app"
  if (!w || !w.enforced) return true;
  if (need === "active") return w.active !== false || !!w.bootstrap;     // anyone signed in, never a deactivated account
  return (CAN[w.may] || []).includes(need === "admin" ? "app" : need);
}
function askAdmin() {
  const a = (cad.who && cad.who.admins) || [];
  return a.length ? `Ask an admin (${a.join(", ")})` : "Ask an admin";
}
// What a viewer can't press on the dispatch screen (reading, filtering, playing, the maps stay).
const RO_DISPATCH = "#new-incident, #new-form :is(input, select, textarea, #new-create), #d-accept, #d-dismiss, #d-qmerge button, #d-apart button, #d-edit, "
  + "#d-close, #d-reopen, #d-queued select, #close-form :is(select, #c-close), #edit-form :is(input, select, textarea, #edit-save), "
  + "#d-attach :is(select, button:not(.help)), #o-open, #o-form :is(input, button:not(#o-cancel)), #d-dispatch :is(input, select, textarea, button:not(#u-cancel):not(.help)), #note-text, #note-add, "
  + ".ubtns button, .pa-dismiss";        // (a transmission's menu leaves out what the role can't do: txMenuItems)
// In Settings for anyone but an admin: everything but the section tabs, filters and what only reads.
const RO_SETTINGS_KEEP = ".tab, [type=search], .ro-ok, .ro-ok *, .help";
function roLock(root, sel, keep) {
  for (const n of root.querySelectorAll(sel)) {
    if (!n.disabled && !(keep && n.matches(keep))) { n.disabled = true; n.dataset.ro = "1"; }
  }
}
function roUnlock() {
  for (const n of document.querySelectorAll("[data-ro]")) { n.disabled = false; delete n.dataset.ro; }
}
function roLockAll() {             // every render, and whatever appears later (the observer below)
  if (!cad.who || !cad.who.enforced) return;
  const main = document.querySelector(".cad-main");
  if (!canDo("dispatch")) roLock(main, RO_DISPATCH);
  if (!canDo("app")) {
    roLock($("#settings .s-content"), "button, input, select, textarea", RO_SETTINGS_KEEP);
  } else if (!canDo("platform")) {       // an app admin: what is only the platform's (data-tier="platform": an import, a platform admin's row)
    for (const n of document.querySelectorAll("#settings .s-content [data-tier=platform]")) {
      roLock(n, "button, input, select, textarea", RO_SETTINGS_KEEP);
      if (n.matches("button, input, select, textarea") && !n.disabled) { n.disabled = true; n.dataset.ro = "1"; }
    }
  }
}
function applyRoles() {
  const w = cad.who;
  if (!w || !w.enforced) return;
  const viewOnly = !canDo("dispatch"), roSettings = !canDo("app");
  document.body.classList.toggle("ro-dispatch", viewOnly);
  document.body.classList.toggle("ro-settings", roSettings);
  const banner = $("#role-banner");
  setText(banner, !w.active ? `Account deactivated: read-only. ${askAdmin()}`
    : `Read-only: viewer. ${askAdmin()}`);
  show(banner, viewOnly);
  const note = $("#s-role");
  const who = !w.active ? "account deactivated" : w.role === "viewer" ? "viewer" : "dispatcher";
  setText(note, w.bootstrap ? "No admin yet: anyone can change settings. Add one in Users."
    : roSettings ? `Read-only: ${who}. ${askAdmin()}` : "");
  show(note, w.bootstrap || roSettings);
  note.classList.toggle("boot", !!w.bootstrap);
  const sig = `${w.may}|${w.active}`;
  if (applyRoles.sig !== sig) {            // unlock what the old role locked, then lock for the new one
    applyRoles.sig = sig;
    roUnlock();
    if (cad.state) render();
    if (window.sRender) sRender(true);
  }
  roLockAll();
}
document.addEventListener("visibilitychange", () => {     // back from another tab or a sleep: who now?
  if (document.visibilityState === "visible" && cad.who) loadWho(true);
});
// Settings, the Radios editor and the feed draw on their own too: lock what appears.
new MutationObserver(() => { if (cad.who && cad.who.enforced && !canDo("platform")) roLockAll(); })
  .observe(document.body, { childList: true, subtree: true });

async function boot() {
  try {
    cad.scene = await (await fetch("/api/scene")).json();
    // The header says "Port Chester FD"; the configured station name only when it says more.
    const name = (cad.scene.station && cad.scene.station.name) || "";
    const extra = name && name !== "Port Chester FD" ? name : "";
    const page = BOARD ? "Monitor" : "CAD";
    document.title = extra ? `PCFD ${page} · ${extra}` : `PCFD ${page}`;
    setText($("#station"), extra);
  } catch (e) {
    console.warn("no scene (map off):", e);
  }
  await loadWho();
  cad.closedOpen = closedFold();
  cad.noticesOpen = noticeFold();
  cad.timelineOpen = timelineFold();
  cad.commentsAll = commentsAll();
  // The first route() opens the view a deep link names (#radio, #search, #intel, #peek): its script must have run. The
  // scripts after cad.js may still be loading (unbundled pages, a slow connection); DOMContentLoaded is after all of them.
  if (document.readyState === "loading") await new Promise((r) => document.addEventListener("DOMContentLoaded", r, { once: true }));
  route();
  cad.live = liveState("/api/cad/stream", "/api/cad/state", onState);
  tick();
  setInterval(tick, 1000);
  document.addEventListener("pointerover", (e) => {      // a unit's time: its title exact to the second when pointed at
    const n = e.target instanceof Element && e.target.closest("[data-since][data-age]");
    if (n) sinceText(n, serverNow(), true);
  });
}

boot().catch((err) => {
  const pill = $("#conn");
  pill.className = "pill err";
  pill.textContent = "Load failed: " + err.message;
  console.error(err);
});
