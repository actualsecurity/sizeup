// Settings > Radios > Squelch: each FM channel's noise squelch (sizeup/radio/fm.py), set per channel and applied
// live on the station (sizeup/channels.py: sent with the channel choices; audited as Radios).
//   Open      quieting (dB under the idle hiss) that opens the squelch
//   Close     ... it stays open above (hysteresis)
//   Min       carrier shorter than this: nothing kept, never shown as talking
// With each: the idle hiss it is measured from ("Hiss ref": a power level, relative dB, not on the Open / Close scale;
// during a held carrier the one from before it), the quieting now (a held carrier: "carrier", against that hiss), and
// the short opens a minute (opens that closed with nothing kept, last 5 min): many means the squelch is chattering on
// noise, so raise Open.
// GET /api/cad/squelch (polled while the tab is on screen), POST /api/cad/settings/squelch: one per edit (a spinner
// held down is one save, SAVE_MS after its last step), Close kept under Open, a paging channel's fields inside the
// guard's limits now (GET "limits": the range under each, why on hover); a stop or a refusal is said under the field.
// Suggested (#606, admins: GET /api/cad/metrics?view=squelch, every SUGG_MS): the Open the station's own 7 days of
// metrics suggest (sizeup/cloud/metricsinsight.py), its numbers on hover; Apply sets Open and Close (keeping the
// hysteresis) like an edit here, audited the same. Paging: the numbers only (advisory).
// Paging (South 2): Open / Close set by admins inside a guard the hub checks (sizeup/cad/settings.py _paging_guard:
// over the idle max + 2 dB, under the pages' weak tail, +3 dB a day); Min stays the receiver's. Open within 6 dB of the
// pages: amber.
//   SquelchPanel.mount(box)   when its tab opens (settings.js)
"use strict";

window.SquelchPanel = (() => {
  const POLL_MS = 3000, SUGG_MS = 600000;
  const st = { box: null, timer: null, data: null, error: "", sig: "", sugg: null, suggAt: 0,
    inputs: {}, vals: {}, pend: {}, why: {}, sent: {} };   // the editor: its fields, values not saved yet, their
    // timers, notes, and what was saved that the GET may not show yet ({key: {vals: {field: value, null: the default},
    // polls: GETs seen since the last save was answered, inflight: saves not answered yet}})
  const FIELDS = [["open_db", "Open", "dB", "Quieting under the idle hiss that opens the squelch (dB). Higher: fewer noise opens, weak carriers missed."],
    ["close_db", "Close", "dB", "Stays open above this quieting (dB), under Open."],
    ["min_open_s", "Min", "s", "Carrier shorter than this: nothing kept, never shown as TX (s)."]];
  const ro = () => typeof canDo === "function" && !canDo("platform");
  const num = (v, d = 1) => (v === null || v === undefined ? "—" : Number(v).toFixed(d));
  const db = (v) => (v === null || v === undefined ? "—" : String(Math.round(Number(v) * 10) / 10));   // 13, 12.5

  function mount(box) {
    st.box = box;
    st.sig = "";
    poll();
  }

  async function poll() {
    clearTimeout(st.timer);
    if (!st.box || !st.box.isConnected || st.box.offsetParent === null) return;   // the tab closed: stop
    if (document.visibilityState !== "hidden") {
      try {
        st.data = await api("GET", "/api/cad/squelch");
        st.error = "";
        caught();
      } catch (e) {
        st.error = `Couldn't load: ${e.message}`;
      }
      if (!ro() && Date.now() - st.suggAt > SUGG_MS) await suggest();
      render();
    }
    st.timer = setTimeout(poll, POLL_MS);
  }

  // the suggestions (admins; the hub's): {key: suggestion}; none (not the hub, not an admin): the column stays empty
  // keyed by subject; of the stations that report one, those with floor data in its window (an old or renamed
  // station id beside the one that reports it now never blanks it); two with data: left out (which would Apply set?)
  async function suggest() {
    st.suggAt = Date.now();
    try {
      const r = await fetch("/api/cad/metrics?view=squelch", { headers: { Accept: "application/json" } });
      if (!r.ok) { st.sugg = null; return; }
      const all = {};
      for (const c of (await r.json()).channels || []) (all[c.subject] = all[c.subject] || []).push(c);
      const by = {};
      for (const [k, rows] of Object.entries(all)) {
        const live = rows.filter((c) => c.minutes > 0);
        const pick = live.length ? live : rows;
        by[k] = pick.length === 1 ? pick[0] : null;
      }
      st.sugg = by;
    } catch (_) { st.sugg = null; }
  }

  async function apply(c, s) {
    const run = c.running || {};
    // expect: the squelch the suggestion was worked out for (its own, not what the card shows running): the server
    // refuses it unless that is still what runs and the suggestion still offers Apply
    const body = { action: "set", key: c.key, open_db: s.open, close_db: s.close,
      expect: { open_db: s.cur_open, close_db: s.cur_close }, operator: typeof operator === "function" ? operator() : "" };
    const ok = !window.UI || !UI.confirm ? true : await UI.confirm(`${c.key}: Open ${db(run.open_db)} → ${db(s.open)} dB, `
      + `Close ${db(run.close_db)} → ${db(s.close)} dB? ${s.under ?? 0} of ${s.real ?? 0} real transmissions under ${db(s.open)} dB`
      + (s.cut_tails ? `, ${s.cut_tails} tails cut sooner` : ""), { ok: "Apply" });
    if (!ok) return;
    try {
      await api("POST", "/api/cad/settings/squelch", body);
      st.error = "";
    } catch (e) {
      st.error = `${c.key}: ${e.message}`;
    }
    st.sig = "";
    st.suggAt = 0;
    poll();
  }

  // "13 dB" (and Apply for a traffic channel an admin may set), the numbers it used on hover. Never offered when in
  // doubt: weak traffic in the noise, a raise that would miss transmissions, settling after a change, or a squelch
  // that runs differently from what the suggestion saw
  function suggCell(c) {
    const td = el("td", "sq-sugg");
    td.dataset.l = "Suggested";
    const s = st.sugg && st.sugg[c.key];
    if (!s) { td.textContent = "—"; return td; }
    if (s.state !== "ok") {
      td.append(el("span", "dim small", "not enough data"));
      td.title = s.why || "";
      return td;
    }
    const v = el("span", s.warn || s.capped ? "warn" : "", `${db(s.open)} dB`);
    v.title = `Suggested Open ${db(s.open)} / Close ${db(s.close)} dB\n${s.why}`;
    td.append(v);
    const run = c.running || {};
    const known = run.open_db !== null && run.open_db !== undefined;
    const near = (a, b) => a !== null && a !== undefined && b !== null && b !== undefined && Math.abs(a - b) < 0.25;
    const same = known ? near(run.open_db, s.open) && (run.close_db == null || near(run.close_db, s.close)) : s.same;
    const stale = known && !(near(run.open_db, s.cur_open) && (run.close_db == null || near(run.close_db, s.cur_close)));
    if (!c.editable || paging(c)) {        // (paging: advisory, set by hand inside the guard)
      td.append(" ", el("span", "dim small", "info"));
    } else if (s.warn) {                   // (first: "= now" would hide why the running one stays)
      const w = el("span", "warn small", s.warn.split(":")[0]);
      w.title = s.warn;
      td.append(" ", w);
    } else if (same) {
      td.append(" ", el("span", "dim small", "= now"));
    } else if (stale) {
      const w = el("span", "dim small", "settling");
      w.title = `Runs Open ${db(run.open_db)} / Close ${db(run.close_db)} now; the suggestion saw ${db(s.cur_open)} / ${db(s.cur_close)}`;
      td.append(" ", w);
    } else if (s.apply && !ro()) {
      const b = el("button", "mini", "Apply");
      b.type = "button";
      b.title = `Set ${c.key} Open ${db(s.open)} / Close ${db(s.close)} dB (audited)`;
      b.addEventListener("click", () => apply(c, s));
      td.append(" ", b);
    }
    return td;
  }

  const PAGE_GAP_DB = 6;           // sizeup/cloud/metricsinsight.py PAGE_GAP_DB
  // (a raise asked for a carrier with nothing on it holding the squelch: never needed, #1057)
  const DEAD_CARRIER = "A carrier with no tones or speech is cut at 30 s anyway: no raise needed for it";
  const paging = (c) => c.kind === "paging";

  // paging: the pages' level and the idle max (the hub's metrics, admins), for the guard's hover and the warning
  function guard(c) {
    const s = st.sugg && st.sugg[c.key];
    return s ? { idle: s.idle_max ?? null, page: s.page_db ?? null, min: s.page_min ?? null, ceil: s.open_ceiling ?? null,
      old: !!s.untagged } : { idle: null, page: null, min: null, ceil: null, old: false };
  }

  // One save per edit, never one per spinner step (23:16Z: a held arrow sent six refused saves in two seconds): a
  // change waits SAVE_MS for the next one, then the row's changed fields go in one POST. Close stays under Open (it
  // moves down with it), and a paging channel's fields stay inside the guard's limits now (GET "limits"); the server
  // still checks every save, and what it refuses is said next to the field.
  const SAVE_MS = 700;
  const ins = (key) => (st.inputs[key] = st.inputs[key] || {});
  const r2 = (v) => Math.round(v * 100) / 100;
  const has = (v) => v !== null && v !== undefined;
  // The row as the last GET says it, never the one a field was drawn from (no redraw while a field has focus, and
  // each poll answers new objects), with what was saved since over it (a save the GET doesn't show yet)
  const rowOf = (c) => ((st.data && st.data.channels) || []).find((x) => x.key === c.key) || c;
  const sentOf = (key) => (st.sent[key] || { vals: {} }).vals;
  function setOf(c) {
    const out = { ...(rowOf(c).set || {}) };
    for (const [f, v] of Object.entries(sentOf(c.key))) if (v === null) delete out[f]; else out[f] = v;
    return out;
  }
  // a field's value now: typed and not saved yet, else as set (or just saved), else as running, else the default
  function now(c, f) {
    const r = rowOf(c), sent = sentOf(c.key);
    if (sent[f] === null) return r.default[f];             // just set back to the default
    return setOf(c)[f] ?? r.running[f] ?? r.default[f];
  }
  function eff(c, f) {
    const v = (st.vals[c.key] || {})[f];
    if (v !== undefined) return v === "" ? rowOf(c).default[f] : Number(v);
    return now(c, f);
  }
  // A poll's answer: a saved value it shows is no longer carried. Shown: as set (to the step: the hub rounds), or not
  // set and the default (the hub keeps no entry for a default). Whatever happens, SENT_POLLS answers on the GET is the
  // truth again (a value the hub stored otherwise, another admin's change since)
  const SENT_POLLS = 3;
  function caught() {
    const ranges = (st.data && st.data.ranges) || {};
    for (const [key, s] of Object.entries(st.sent)) {
      const r = ((st.data && st.data.channels) || []).find((x) => x.key === key);
      if (s.inflight > 0) continue;            // a save not answered yet: the GET can't show it, nothing counts
      s.polls += 1;
      if (!r || s.polls >= SENT_POLLS) { delete st.sent[key]; continue; }
      for (const [f, v] of Object.entries(s.vals)) {
        const got = (r.set || {})[f], step = (ranges[f] || [0, 0, 0.01])[2];
        const same = (a, b) => has(a) && has(b) && Math.abs(snap(a, step) - snap(b, step)) < 1e-6;
        if (v === null ? got === undefined : same(got, v) || (got === undefined && same(r.default[f], v))) delete s.vals[f];
      }
      if (!Object.keys(s.vals).length) delete st.sent[key];
    }
  }
  const snap = (v, step) => r2(Math.round(v / step) * step);

  // {min, max, why the max, why the min} a field may take now: its range, Close under Open, a paging channel's limits
  function bounds(c, field, ranges) {
    const [lo, hi, step] = ranges[field] || [0, 100, 0.1];
    const lim = rowOf(c).limits;
    let min = lo, max = hi, why = "", whyMin = "";
    if (field === "open_db" && lim) {
      if (lim.open[0] > min) { min = lim.open[0]; whyMin = lim.open_min_why || ""; }
      if (lim.open[1] < max) { max = lim.open[1]; why = lim.open_max_why || ""; }
    }
    if (field === "close_db") {
      const o = eff(c, "open_db");
      if (has(o) && r2(o - step) < max) { max = r2(o - step); why = `Close < Open (${db(o)} dB)`; }
      if (lim && lim.close[1] < max) { max = lim.close[1]; why = lim.close_max_why || why; }
    }
    return { min, max: Math.max(min, max), why, whyMin };
  }

  // A change: the value inside its bounds now (said next to it when it stopped there), an Open set at or under Close
  // takes Close down with it, then the row's save waits SAVE_MS for the next change.
  function changed(c, f, ranges) {
    const [key, label, unit] = f;
    const i = ins(c.key)[key];
    const vals = (st.vals[c.key] = st.vals[c.key] || {});
    if (i.value.trim() !== "") {
      const b = bounds(c, key, ranges);
      const v = snap(Number(i.value), (ranges[key] || [0, 100, 0.01])[2]);   // what the hub keeps: shown as it runs
      i.value = String(v);
      if (v > b.max) { i.value = String(b.max); note(c.key, key, b.why || `${label} ≤ ${b.max} ${unit}`); }
      else if (v < b.min) { i.value = String(b.min); note(c.key, key, b.whyMin || `${label} ≥ ${b.min} ${unit}`); }
      else note(c.key, key, "");
    }
    vals[key] = i.value.trim();
    if (key === "open_db") {
      const ci = ins(c.key).close_db, step = (ranges.close_db || [2, 28, 0.5])[2];
      const o = eff(c, "open_db"), cl = eff(c, "close_db");
      if (ci && has(o) && has(cl) && cl > r2(o - step)) {
        ci.value = String(Math.max((ranges.close_db || [2])[0], r2(o - step)));
        vals.close_db = ci.value;
      }
      if (ci) ci.max = String(bounds(c, "close_db", ranges).max);
    }
    clearTimeout(st.pend[c.key]);
    st.pend[c.key] = setTimeout(() => flush(c), SAVE_MS);
  }

  // why a field stopped or was refused, next to it ("" clears a stop); kept across redraws until the next save
  function note(key, field, msg, refused = false) {
    if (msg) st.why[key] = { field, msg, refused };
    else if (st.why[key] && st.why[key].field === field && !st.why[key].refused) delete st.why[key];
    for (const [f] of FIELDS) {
      const w = ins(key)[`why_${f}`];
      const n = st.why[key];
      if (!w) continue;
      w.textContent = n && n.field === f ? n.msg : "";
      w.className = `sq-why small ${n && n.refused ? "bad" : "warn"}`;
      w.title = n && n.refused && n.field === "open_db" && f === "open_db" ? DEAD_CARRIER : "";
    }
  }

  async function flush(c) {
    const key = c.key;
    delete st.pend[key];
    const vals = st.vals[key] || {};
    delete st.vals[key];
    const body = { action: "set", key };
    for (const [f] of FIELDS) if (f in vals) body[f] = vals[f] === "" ? null : Number(vals[f]);
    if (Object.keys(body).length === 2) return;
    body.operator = typeof operator === "function" ? operator() : "";
    const r = rowOf(c);
    // paging: Close goes with the Open it is under (as set now, or just saved; none set: the running one); an Open
    // set back to the default with a Close: the default Open, so the Close is kept (null drops the whole entry)
    if (paging(c) && "close_db" in body && !("open_db" in body)) body.open_db = now(c, "open_db");
    if (paging(c) && body.open_db === null && has(body.close_db)) body.open_db = r.default.open_db;
    // never close ≥ open (the server refuses it): the clamp keeps them apart, this is the last look
    const o = "open_db" in body ? body.open_db ?? r.default.open_db : now(c, "open_db");
    const cl = "close_db" in body ? body.close_db ?? r.default.close_db : now(c, "close_db");
    if (typeof o === "number" && typeof cl === "number" && cl >= o) {
      note(key, "close_db", `Close < Open (${db(o)} dB)`);
      st.sig = "";
      return;
    }
    // carried from now (a second edit during a slow save reads it); refused: this save's fields taken back, those
    // still holding its value (never another save's)
    const s = (st.sent[key] = st.sent[key] || { vals: {}, polls: 0, inflight: 0 });
    const prev = {};
    for (const [f] of FIELDS) if (f in body) { if (f in s.vals) prev[f] = s.vals[f]; s.vals[f] = body[f]; }
    s.polls = 0;
    s.inflight += 1;
    try {
      const res = await api("POST", "/api/cad/settings/squelch", body);
      st.error = "";
      if (st.why[key] && st.why[key].refused) delete st.why[key];   // (a stop's note stays: it says why it stopped)
      const warn = (res && res.guard && res.guard.warn) || [];            // taken, with a warning (paging: the guard's)
      if (warn.length) st.why[key] = { field: "open_db" in vals ? "open_db" : Object.keys(vals)[0], msg: warn.join("; ") };
    } catch (e) {
      for (const [f] of FIELDS) {
        if (!(f in body) || s.vals[f] !== body[f]) continue;
        if (f in prev) s.vals[f] = prev[f]; else delete s.vals[f];
      }
      st.why[key] = { field: "open_db" in vals ? "open_db" : Object.keys(vals)[0], msg: e.message, refused: true };
    } finally {
      s.inflight -= 1;
      if (!s.inflight && !Object.keys(s.vals).length && st.sent[key] === s) delete st.sent[key];
    }
    st.sig = "";
    poll();
  }

  async function reset(key) {
    try {
      await api("POST", "/api/cad/settings/squelch", { action: "reset", key,
        operator: typeof operator === "function" ? operator() : "" });
      st.error = "";
    } catch (e) {
      st.error = `${key}: ${e.message}`;
    }
    st.sig = "";
    poll();
  }

  function input(c, f, ranges) {
    const [key, , unit, help] = f;
    const step = (ranges[key] || [0, 100, 0.1])[2];
    const i = el("input", "sq-in");
    const locked = !c.editable || (paging(c) && key === "min_open_s");   // paging: Min stays the receiver's
    const b = bounds(c, key, ranges);      // a spinner stops at what may be set now
    Object.assign(i, { type: "number", min: b.min, max: b.max, step, disabled: ro() || locked });
    ins(c.key)[key] = i;
    const set = setOf(c)[key];             // (with a save the GET doesn't show yet)
    const dflt = c.default[key];
    i.value = set === undefined ? "" : set;
    i.placeholder = dflt === undefined || dflt === null ? "" : String(dflt);
    const run = c.running[key];
    const g = paging(c) ? guard(c) : null;
    const near = g && key === "open_db" && g.page !== null && run !== undefined && run !== null
      && run > g.page - PAGE_GAP_DB;
    if (near) i.classList.add("warn");
    i.title = `${help}\nDefault ${dflt ?? "—"} ${unit}` + (run !== undefined && run !== null ? ` · running ${run} ${unit}` : "")
      + (locked ? (paging(c) ? "\nPaging: stays at the default" : `\nRead-only: ${c.kind || "not a traffic"} channel`)
        : "\nEmpty: the default")
      + (g && key === "open_db" ? "\nGuard: lower always; raises "
        + (g.ceil !== null ? `to ${g.ceil} dB (pages: weakest ${g.min}, median ${g.page})`
          : "refused until 10 toned pages are seen")
        + "; +3 dB a day at most"
        + (c.limits && c.limits.open_max_why ? `\nNow: ${c.limits.open_max_why}` : "")
        + (g.idle !== null ? `\nUnder idle max ${g.idle} + 2 dB: warned (static opens)` : "")
        + (g.old ? "\nFrom older readings: tightens until 10 new pages" : "")
        + `\n${DEAD_CARRIER}` : "")
      + (near ? `\nWithin ${PAGE_GAP_DB} dB of the pages: pages could be missed` : "");
    i.setAttribute("aria-label", `${c.key} ${f[1]}`);
    i.setAttribute("aria-describedby", `${fid(c.key, key)}-lim ${fid(c.key, key)}-why`);
    // empty (the default, shown as the placeholder): a step starts from the default, never from the range's bottom
    // (the field is filled only as the step happens: an arrow key, or a press on the spinner)
    const fromDefault = () => { if (i.value === "" && i.placeholder) i.value = i.placeholder; };
    i.addEventListener("keydown", (e) => { if (["ArrowUp", "ArrowDown", "PageUp", "PageDown"].includes(e.key)) fromDefault(); });
    i.addEventListener("pointerdown", (e) => { if (e.offsetX > i.clientWidth - 22) fromDefault(); });
    i.addEventListener("change", () => changed(c, f, ranges));
    return i;
  }

  const fid = (key, f) => `sq-${String(key).replace(/[^A-Za-z0-9_-]/g, "_")}-${f}`;

  // under a field: the range a paging channel's guard allows now (why on hover), and why it stopped or was refused
  function under(c, f, ranges) {
    const key = f[0], out = [];
    if (c.limits && !ro() && (key === "open_db" || key === "close_db")) {
      const b = bounds(c, key, ranges);
      const r = el("div", "sq-lim dim small", `${db(b.min)}–${db(b.max)}`);
      r.id = `${fid(c.key, key)}-lim`;
      r.title = [b.whyMin, b.why, key === "open_db" ? DEAD_CARRIER : ""].filter(Boolean).join("\n")
        || "What the guard allows now";
      out.push(r);
    }
    const n = st.why[c.key];
    const w = el("div", `sq-why small ${n && n.refused ? "bad" : "warn"}`, n && n.field === key ? n.msg : "");
    if (n && n.refused && n.field === key && key === "open_db" && paging(c)) w.title = DEAD_CARRIER;
    w.id = `${fid(c.key, key)}-why`;
    w.setAttribute("aria-live", "polite");
    ins(c.key)[`why_${key}`] = w;
    out.push(w);
    return out;
  }

  function render() {
    if (!st.box) return;
    const d = st.data || { channels: [], sync: {}, ranges: {} };
    const editing = st.box.contains(document.activeElement) && document.activeElement.tagName === "INPUT";
    const sig = JSON.stringify([d, st.error, ro(), st.sugg, st.why]);
    if (sig === st.sig || editing || Object.keys(st.pend).length) return;   // never under someone typing or saving
    st.sig = sig;
    st.inputs = {};
    const chatter = d.chatter_per_min || 2;
    const t = el("table", "evtable sq-table");
    const head = el("tr");
    for (const [h, tip] of [["Channel", ""], ...FIELDS.map((f) => [`${f[1]} ${f[2]}`, f[3]]),
      ["Hiss ref", "Idle hiss power the quieting is measured from (relative dB): a level, not on the Open / Close scale"],
      ["Now dB", "Quieting now. carrier: a held carrier with no tones or speech, closed, against the idle hiss"],
      ["Short/min", `Opens with nothing kept, per minute (last 5 min). ${chatter}+: chattering on noise, raise Open`],
      ["Key-ups 1 h", "Transmissions kept in the last hour · bare: no speech, no ID"],
      ["PL est.", "Estimated CTCSS tone per key-up (last hour). none: no tone line heard; unsure: too short, speech or hum. "
        + "FG1 runs PL 100: a key-up without it may be another user or interference"],
      ...(st.sugg ? [["Suggested", "Open suggested from 7 days of this channel's idle quieting (p90 + margin), never above "
        + "its weak real transmissions. Hover a value for the numbers. Settings > Platform > Stations > Signal: the charts"]] : []), ["", ""]]) {
      const th = el("th", "", h);
      if (tip) th.title = tip;
      head.append(th);
    }
    t.append(el("thead"), el("tbody"));
    t.tHead.append(head);
    for (const c of d.channels || []) {
      const tr = el("tr");
      const name = el("td", "", c.key);
      name.dataset.l = "Channel";
      if (c.mhz) name.title = `${c.mhz} MHz · ${c.state || ""}`;
      tr.append(name);
      for (const f of FIELDS) {
        const td = el("td");
        td.dataset.l = f[1];
        td.append(input(c, f, d.ranges || {}), ...under(c, f, d.ranges || {}));
        tr.append(td);
      }
      const short = c.short_per_min;
      const hot = typeof short === "number" && short >= chatter;
      const nowTxt = c.open ? `${num(c.quieting_db)} open` : has(c.carrier_db) ? `${num(c.carrier_db)} carrier` : num(c.quieting_db);
      for (const [l, v, cls] of [["Hiss ref", num(c.hiss_db), "dim"], ["Now dB", nowTxt, ""],
        ["Short/min", num(short), hot ? "warn" : ""]]) {
        const td = el("td", cls, v);
        td.dataset.l = l;
        if (hot && l === "Short/min") td.title = "Chattering on noise: raise Open";
        tr.append(td);
      }
      const k = c.keyups;
      const ku = el("td", "", k ? `${k.n}${k.no_speech ? ` · ${k.no_speech} bare` : ""}` : "—");
      ku.dataset.l = "Key-ups 1 h";
      if (k && k.no_speech) {
        ku.title = `Bare key-ups: ${k.bare_s.join(", ")} s · quieting ${k.bare_q.join(", ")} dB`
          + "\nLast: " + k.recent.map((r) => `${new Date(r[0] * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`
            + ` ${r[1]} s ${r[2]} dB PL est. ${r[3] === "tone" ? r[4] : r[3]}${r[5] ? " ID" : ""}${r[6] ? "" : " bare"}`).join("; ");
      }
      const pl = el("td", k && k.tones.none ? "warn" : "", k ? Object.entries(k.tones).map(([t, n]) => `${t}×${n}`).join(" · ") || "—" : "—");
      pl.dataset.l = "PL est.";
      tr.append(ku, pl);
      if (st.sugg) tr.append(suggCell(c));
      const act = el("td");
      if (!c.editable) {
        const lk = el("span", "dim small", "Read-only");
        lk.title = `${c.kind || "This"} channel: its squelch stays at the receiver's default`;
        act.append(lk);
      } else if (Object.keys(c.set || {}).length && !ro()) {
        const b = el("button", "mini", "Default");
        b.type = "button";
        b.title = `${c.key}: back to the defaults`;
        b.addEventListener("click", () => reset(c.key));
        act.append(b);
      }
      tr.append(act);
      t.tBodies[0].append(tr);
    }
    const kids = [];
    if (!(d.channels || []).length) kids.push(el("div", "empty", "No FM channels reported"));
    else kids.push(t);
    for (const c of (d.channels || []).filter((c) => paging(c) && guard(c).old)) {   // the ceiling from pre-sorting readings
      const n = el("div", "dim small", `${c.key}: Open ceiling from older readings; tightens until 10 new pages`);
      n.title = "Pages recorded before the station sorted its transmissions (unknown tones, silent carriers) still set it";
      kids.push(n);
    }
    for (const o of d.orphans || []) {     // set for a channel that is gone, renamed or paging: not applied
      const r = el("div", "row small warn");
      const what = FIELDS.filter((f) => o.set[f[0]] !== undefined).map((f) => `${f[1]} ${o.set[f[0]]}`).join(" · ");
      r.append(el("span", "", `${o.key}: ${what} · not applied`));
      r.title = "No traffic channel by this name on the station: left out of what it gets";
      if (!ro()) {
        const b = el("button", "mini", "Delete");
        b.type = "button";
        b.addEventListener("click", () => reset(o.key));
        r.append(b);
      }
      kids.push(r);
    }
    const sync = d.sync || {};
    if (sync.state && sync.state !== "local") {
      const s = el("div", `dim small${sync.state === "pending" || sync.state === "offline" ? " warn" : ""}`,
        sync.state === "applied" ? "Applied" : sync.state === "hub" ? "Set on the hub" : sync.detail || sync.state);
      s.title = sync.detail || "";
      kids.push(s);
    }
    if (st.error) kids.push(el("div", "error small", st.error));
    st.box.replaceChildren(...kids);
  }

  return { mount };
})();
