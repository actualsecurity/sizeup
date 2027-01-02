// Settings > Station > Stations (sizeup/cloud/stations.py): each station's own token, admins, the hub only.
// GET /api/cad/stations: the stations (id, name, last used, revoked) and which is the hub's ("primary"); never a token or
// a hash. POST /api/cad/stations {action: add | rename | rotate | revoke | delete | listen | stop | carry}. The primary's former ids
// ("aliases") are still taken from it. add and rotate answer the new token and its status token, shown here ONCE (kept
// in this page's memory until Done, never stored) with a copy button. Its own card and poll, so typing is never wiped
// by another panel's render.
// Each row also shows the station as the STT workers' rows show a worker (#1069, the hub's Hub.station_live under
// "live"): state, build vs the hub's (behind), uptime, CPU · mem · disk, dongles, outbox, live lane, error lines in
// the last hour, and the token it came on. One fact per cell; the details on hover.
// While a second station listens, a table of what each heard (GET /api/cad/health/copies), and which one each channel is
// taken from, an admin's choice (GET /api/cad/health/carriers; POST {action: carry, unit, station}).
// The id to enrol is the hub's (until multi-station: the primary, "the slot"), never the station's
// display name: each row shows the [station] id the station's config says (a chip, red when it isn't the slot's), the
// Add form starts from the slot's id and warns before a token for another id is made, and a station whose requests are
// being refused gets an alarm line under its row (why, both ids, how many) with the fix.
"use strict";
const StationsCard = (() => {
  const POLL_MS = 15000;
  const LIVE_S = 30;                       // used this recently: "now"
  let carry = null;                        // GET /api/cad/health/carriers: which station each channel is taken from
  let heard = null;                        // GET /api/cad/health/copies, while a second station listens
  let card = null, status = null, form = null, reveal = null, timer = null, busy = false, last = null, said = "";
  let idIn = null, nameIn = null, addBtn = null, hint = null, warnP = null, fresh = null, editing = "", prefilled = "";
  const ID_RE = /^[a-z0-9][a-z0-9_-]{0,39}$/;
  const REASON = {
    id_mismatch: "id mismatch", multi_station_off: "not the hub's station", token_revoked: "token revoked",
    token_unknown: "token unknown", read_only: "status token",
  };

  const when = (t) => (t ? fmtTime(t, true) : "—");
  const isOpen = () => !!card && card.isConnected && !(card.parentNode && card.parentNode.closest("[hidden]")) && !document.hidden;
  const ago = (t) => (t && last && last.at - t < LIVE_S ? "now" : when(t));
  const graceWords = (s) => (s >= 3600 ? `${Math.round(s / 3600)} h` : `${Math.round(s / 60)} min`);
  const num = (v) => typeof v === "number" && isFinite(v);
  const pct = (v) => (num(v) ? `${Math.round(v)}%` : "—");
  const short = (b) => (b ? b.slice(0, 7) : "");
  function dur(s) {                       // uptime / age, compact: "14m", "5h 12m", "3d 4h"
    if (!num(s)) return "—";
    s = Math.max(0, Math.floor(s));
    const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
    return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : m ? `${m}m` : `${s}s`;
  }
  function cell(text, cls, title) {
    const td = el("td", cls || "", text);
    if (title) td.title = title;
    return td;
  }
  // the hub's station (the slot) and what its station's config says: {slot, cfg}
  function slotOf(d) {
    const slot = (d && d.primary) || "";
    const row = ((d && d.stations) || []).find((s) => s.id === slot) || {};
    return { slot, cfg: (row.live || {}).config_id || "" };
  }
  // what a token for `id` would meet ("" when nothing to say): the warning before Add
  function warnFor(id) {
    const { slot, cfg } = slotOf(last);
    if (!id || !slot) return "";
    if (id !== slot) {
      return cfg && cfg !== slot ? `This station reports id ${cfg} but is ${slot} on the hub: enrol ${slot}; a token for ${id} will be refused`
        : cfg ? `This station reports id ${cfg}; a token for a different id will be refused`
          : `The hub takes one station, ${slot}; a token for ${id} will be refused`;
    }
    return "";
  }
  // the station's [station] id, as a chip next to its name; red when it isn't the id its token must be for
  function idChip(cfg, want) {
    const bad = !!want && cfg !== want;
    const c = el("span", "chip mono st-cfg" + (bad ? " hl-bad" : ""), cfg);
    c.title = `[station] id in this station's config: ${cfg}` + (bad
      ? `\nIts token is for ${want}: enrol ${want} and set [station] id = ${want} on the station`
      : "\nIts token must be for this id");
    return c;
  }
  // a station whose requests are being refused: an alarm line under its row (why, both ids, how many) and the fix
  function refusedRow(rf, tokenId) {
    const { slot } = slotOf(last);
    const tr = el("tr", "st-refused");
    const td = el("td", "");
    td.colSpan = COLS.length;
    const box = el("div", "notice err");
    const why = REASON[rf.reason] || rf.reason;
    const said = rf.said ? ` (station says ${rf.said}, token is ${tokenId})` : "";
    box.append(el("strong", "hl-bad", `Refused: ${why}${said}`), ` · ${rf.n} since ${when(rf.since)}`);
    const fix = rf.reason === "id_mismatch" || rf.reason === "multi_station_off"
      ? (slot && tokenId !== slot ? `Enrol ${slot} and set [station] id = ${slot} on the station`
        : slot && rf.said && rf.said !== slot ? `Set [station] id = ${slot} on the station` : "")
      : rf.reason === "token_revoked" ? "Rotate issues it a new token" : "";
    if (fix) box.append(el("div", "small", fix));
    box.title = `Every request of this token is refused (${rf.total} since the hub started); nothing it sends is taken. `
      + "Its outbox keeps everything and sends it once the token and id match (nothing lost, nothing twice).";
    td.append(box);
    tr.append(td);
    return tr;
  }
  const COLS = ["Name", "Id", "State", "Version", "Up", "CPU · mem · disk", "Dongles", "Outbox", "Live", "Errors 1h",
    "Token", ""];
  const LIVE_N = 8;                       // the live cells: State .. Errors 1h
  const blanks = (n) => Array.from({ length: n }, () => cell("—", "dim"));

  // a station's live cells (State .. Errors 1h) from the hub's row; "—" where it hasn't said
  function liveCells(lv) {
    if (!lv) return blanks(LIVE_N);                // (a hub without the rows: nothing to say)
    if (!lv.state) return [cell("never", "dim", "Not seen since the hub started"), ...blanks(LIVE_N - 1)];
    const out = [];
    const st = lv.state;
    // (offline: since when, in the cell: "offline 14:02")
    const rf = lv.refusal;
    const on = lv.listening;                // (a second station let in: its posts taken, nothing applied)
    const heard = on ? Object.entries(on.events || {}).map(([k, n]) => `${k} ${n}`).join(" · ") : "";
    out.push(cell((st === "offline" && lv.seen ? `${st} ${ago(lv.seen)}` : st) + (on ? " · listening" : ""), "t " + (st === "online" ? "hl-ok" : st === "never" ? "dim" : "hl-bad"), [
      lv.seen ? `Last seen ${when(lv.seen)}` : "", lv.host ? `Host ${lv.host}` : "",
      st === "refused" ? (rf && rf.reason !== "multi_station_off" ? `Refused: ${REASON[rf.reason] || rf.reason}`
        : "Multi-station isn't on yet: this hub takes one station; its posts are refused (409)") : "",
      on ? `Listening since ${when(on.at)}: nothing it hears is applied` : "", heard ? `Events: ${heard}` : "",
      on && on.old ? `${on.old} from before that dropped` : "",
    ].filter(Boolean).join("\n")));
    const bh = lv.behind, cur = lv.build && lv.hub_build && lv.build === lv.hub_build;
    const u = lv.update || {};
    out.push(cell(lv.build ? short(lv.build) + (bh ? " · behind" : "") : "—",
      "mono t " + (cur ? "hl-ok" : bh || /fail/.test(u.state || "") ? "hl-warn" : lv.build ? "" : "dim"), [
        lv.build ? `Build ${lv.build.slice(0, 12)}` : "", lv.hub_build ? `Hub ${lv.hub_build.slice(0, 12)}` : "",
        bh ? `Behind since ${when(bh.since)}` : "", u.state ? `Update: ${u.state}${u.to ? " → " + short(u.to) : ""}` : "",
      ].filter(Boolean).join("\n")));
    out.push(cell(dur(lv.uptime_s), "t", lv.started ? `sizeup started ${when(lv.started)}` : ""));
    const hot = [lv.mem_pct, lv.disk_pct].some((v) => num(v) && v >= 90);
    out.push(cell(num(lv.cpu_pct) || num(lv.mem_pct) || num(lv.disk_pct)
      ? `${pct(lv.cpu_pct)} · ${pct(lv.mem_pct)} · ${pct(lv.disk_pct)}` : "—", "t" + (hot ? " hl-warn" : ""), [
      num(lv.cpu_pct) ? `CPU ${pct(lv.cpu_pct)}${lv.cpus ? ` of ${lv.cpus}` : ""}${num(lv.load1) ? `, load ${lv.load1}` : ""}` : "",
      num(lv.mem_pct) ? `Memory ${pct(lv.mem_pct)}` : "", num(lv.disk_pct) ? `Disk ${pct(lv.disk_pct)}` : "",
      num(lv.temp_c) ? `${Math.round(lv.temp_c)} °C` : "",
    ].filter(Boolean).join("\n")));
    const dg = lv.dongles;
    out.push(dg && dg.total ? cell(`${dg.up}/${dg.present}`, "t" + ((dg.down || []).length || dg.present < dg.total ? " hl-warn" : ""), [
      `${dg.up} running · ${dg.present} present · ${dg.total} known`, ...(dg.down || []),
    ].join("\n")) : cell("—", "dim"));
    const ob = lv.outbox;
    out.push(ob ? cell(ob.pending ? `${ob.pending}${num(ob.age_s) ? " · " + dur(ob.age_s) : ""}` : "0",
      "t" + (ob.pending && num(ob.age_s) && ob.age_s >= 60 ? " hl-warn" : ""), [
        `${ob.pending} event(s) waiting to go up` + (num(ob.age_s) ? `, oldest ${dur(ob.age_s)}` : ""),
        `${ob.stt_waiting || 0} STT input(s) waiting` + (num(ob.stt_lag_s) ? `, lag ${dur(ob.stt_lag_s)}` : ""),
      ].join("\n")) : cell("—", "dim"));
    const la = lv.live;
    out.push(la ? cell(!la.on ? "off" : la.streams ? `${la.streams} live` : "on", la.on ? "" : "dim", [
      `Sent ${la.sent} · failed ${la.failed} · post errors ${la.post_errors} · at cap ${la.refused_cap}`,
      (lv.caps || []).length ? `Caps: ${lv.caps.join(", ")}` : "",
    ].filter(Boolean).join("\n")) : cell("—", "dim", (lv.caps || []).length ? `Caps: ${lv.caps.join(", ")}` : ""));
    out.push(lv.errors_1h === null || lv.errors_1h === undefined
      ? cell("—", "dim", "No logs from it in the last hour (shipping off?)")
      : cell(String(lv.errors_1h), "t" + (lv.errors_1h ? " hl-warn" : ""), "Error lines in its logs, last hour (Settings > Platform > Health > Logs)"));
    return out;
  }

  // While a second station listens: what each heard of each channel in 24 h (sizeup/cloud/compare.py), busiest first.
  function heardTable(d) {
    const box = el("div", "");
    box.append(el("h3", "hl-sub", "Heard by each · 24 h"));
    const nameOf = (id) => {
      const s = (d.stations || []).find((x) => x.id === id) || {};
      return s.name || (s.live || {}).name || id;
    };
    const n = (r) => r.stations.reduce((t, s) => t + s.day.heard + s.day.missed, 0);
    const rows = heard.rows.filter(n).sort((a, b) => n(b) - n(a));
    if (!rows.length) { box.append(el("p", "dim small", "Nothing yet")); return box; }
    const t = el("table", "evtable st-heard");
    const hr = el("tr");
    hr.append(el("th", "", "Channel"));
    for (const id of heard.stations) {
      const th = el("th", "", nameOf(id));
      th.append(el("div", "dim small", "heard · missed · better"));
      th.title = "Transmissions heard · missed while another station heard them · of those both heard, received better here";
      hr.append(th);
    }
    hr.append(el("th", "", "Difference"), el("th", "", "Best"));
    t.append(el("thead"), el("tbody"));
    t.tHead.append(hr);
    const of = (v) => (num(v) ? `${v}%` : "—");
    const line = (w, v) => `${w}: ${v.heard} heard · ${v.missed} missed · ${v.unsure} unsure · ${v.compared} compared`;
    for (const r of rows) {
      const tr = el("tr");
      tr.append(cell(r.name || r.channel, "", r.channel));
      for (const id of heard.stations) {
        const s = r.stations.find((x) => x.station === id);
        if (!s) { tr.append(cell("—", "dim", "Nothing from it on this channel")); continue; }
        tr.append(cell(`${s.day.heard} · ${of(s.day.missed_pct)} · ${of(s.day.better_pct)}`,
          "t" + (s.day.missed_pct >= 10 ? " hl-warn" : ""), [line("24 h", s.day), line("7 days", s.week),
            s.running === false ? "Not run there now" : "", s.clock ? `Clock: ${s.clock}` : ""].filter(Boolean).join("\n")));
      }
      const others = r.stations.filter((s) => !s.primary && num(s.day.diff));
      tr.append(cell(others.map((s) => `${s.day.diff > 0 ? "+" : ""}${s.day.diff} ${r.unit}`).join(" / ") || "—",
        others.length ? "t" : "dim", others.map((s) => `${nameOf(s.station)} against the best other: + is better`).join("\n")));
      tr.append(cell(r.best ? nameOf(r.best) : "—", r.best ? "" : "dim", r.why));
      t.tBodies[0].append(tr);
    }
    const wrap = el("div", "tscroll");
    wrap.append(t);
    box.append(wrap);
    return box;
  }

  // which station each channel is taken from (GET /api/cad/health/carriers): an admin's choice per row
  function carryTable(d) {
    const box = el("div", "");
    box.append(el("h3", "hl-sub", "Taken from"));
    const nameOf = (id) => {
      const s = (d.stations || []).find((x) => x.id === id) || {};
      return s.name || (s.live || {}).name || id;
    };
    const t = el("table", "evtable st-carry");
    const hr = el("tr");
    for (const h of ["Channel", "Station", "Now", "Since", "Why"]) hr.append(el("th", "", h));
    t.append(el("thead"), el("tbody"));
    t.tHead.append(hr);
    for (const r of carry.rows) {
      const tr = el("tr");
      const pick = el("select");
      pick.setAttribute("aria-label", `Station: ${r.name}`);
      pick.title = "Auto: the better one, and another while that is down. A station: that one, another only while it is down";
      const opts = [["", `${nameOf(carry.stations[0])} (default)`], ["auto", "Auto"], ...carry.stations.map((id) => [id, nameOf(id)])];
      if (r.choice && !opts.some(([v]) => v === r.choice)) opts.push([r.choice, r.choice]);
      for (const [v, label] of opts) {
        const o = el("option", "", label);
        o.value = v;
        pick.append(o);
      }
      pick.value = r.choice;
      pick.addEventListener("change", () => act({ action: "carry", unit: r.unit, station: pick.value }, ""));
      const td = el("td", "");
      td.append(pick);
      const st = Object.entries(r.states).map(([id, [ok, why]]) => `${nameOf(id)}: ${ok ? "works" : why || "not known"}`);
      const bad = r.states[r.station] && r.states[r.station][0] === false;
      const moved = r.moves.map((m) => `${when(m.at)} ${nameOf(m.from)} → ${nameOf(m.to)}: ${m.why}`).join("\n");
      tr.append(cell(r.name, "", r.unit), td, cell(nameOf(r.station), bad ? "hl-bad" : "", st.join("\n")),
        cell(r.since ? when(r.since) : "—", r.since ? "t" : "dim", moved), cell(r.why || "—", r.why ? "" : "dim", moved));
      t.tBodies[0].append(tr);
    }
    const wrap = el("div", "tscroll");
    wrap.append(t);
    box.append(wrap);
    return box;
  }

  async function post(body) {
    const r = await fetch("/api/cad/stations", { method: "POST", cache: "no-store",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
    return d;
  }

  async function copy(text) {
    try { await navigator.clipboard.writeText(text); } catch (_) {
      const ta = el("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.className = "sr-only";
      document.body.append(ta);
      ta.select();
      try { document.execCommand("copy"); } catch (__) { /* nothing more to try */ }
      ta.remove();
    }
    if (window.UI && UI.toast) UI.toast("Copied", "ok");
  }

  function btn(label, cls, fn) {
    const b = el("button", cls, label);
    b.type = "button";
    b.addEventListener("click", fn);
    return b;
  }

  async function act(body, done) {
    said = "";
    try {
      const d = await post(body);
      if (d.token) fresh = { id: d.id, token: d.token, status: d.status_token, rotated: body.action === "rotate", grace: d.grace_s };
      if (done) said = done;
    } catch (e) { said = e.message; }
    poll(true);
  }

  function build() {
    status = el("div");
    reveal = el("div");
    form = el("div", "row");
    const l1 = el("label", "field");
    idIn = el("input");
    idIn.maxLength = 40;
    idIn.spellcheck = false;
    idIn.title = "[station] id in the station's config: lower case, digits, - and _. Until multi-station, the hub takes "
      + "one station: add its id; another station shows here but its posts are refused";
    l1.append("Id", idIn);
    const l2 = el("label", "field");
    nameIn = el("input");
    nameIn.maxLength = 60;
    l2.append("Name", nameIn);
    addBtn = btn("Add", "primary", async () => {
      const id = idIn.value.trim();
      if (!id) { said = "Id?"; render(); return; }
      const w = warnFor(id);
      if (w && !await UI.confirm(`${w}. Add anyway?`, { ok: "Add", danger: true })) return;
      act({ action: "add", id, name: nameIn.value.trim() }, "");
      idIn.value = ""; nameIn.value = "";
      showWarn();
    });
    idIn.addEventListener("input", showWarn);
    warnP = el("p", "small hl-bad st-warn");
    warnP.hidden = true;
    form.append(l1, l2, addBtn);
    hint = el("p", "dim small", "Another station is refused until you let it listen");
    hint.title = "The hub uses one station. Another may listen: its posts are taken, nothing it hears changes anything";
  }

  function showWarn() {
    if (!warnP) return;
    const w = warnFor(idIn.value.trim());
    warnP.textContent = w;
    warnP.hidden = !w;
  }

  function renderReveal() {
    if (!fresh) { reveal.replaceChildren(); return; }
    const f = fresh;
    const box = el("div", "notice ok");
    const head = el("p", "", `${f.id}: new token · shown once`);
    head.title = "Not stored on the hub (only its hash). Put it in the station's /etc/sizeup/station.env as SIZEUP_STATION_TOKEN"
      + " (sudo sizeup-station secrets), then restart the station" + (f.rotated && f.grace ? `. The old one works until the station uses this one (${graceWords(f.grace)} at most)` : "");
    const tok = el("p", "mono", f.token);
    const st = el("p", "mono dim small", f.status);
    st.title = "Status token: read only (GET /api/station/status, the deploy check's SIZEUP_STATUS_TOKEN)";
    const row = el("div", "row");
    row.append(btn("Copy token", "primary", () => copy(f.token)), btn("Copy status token", "", () => copy(f.status)),
      btn("Done", "", () => { fresh = null; render(); }));
    box.append(head, tok, st);
    // (#1112) putting it on the station restarts it: one incident-adapter log-on, and what is left when it says
    const lo = (((last && last.stations) || []).find((s) => s.id === f.id) || {}).live || {};
    const lg = lo.logons;
    const spend = el("p", "small" + (lg && lg.low ? " hl-warn" : ""),
      "Station restart spends an adapter log-on" + (lg ? ` · ${lg.left}/${lg.of} left` : ""));
    spend.title = "Each sizeup restart logs the incident adapter on again; too many in an hour stop the feed until its limit lifts";
    box.append(spend);
    if (f.rotated && f.grace) {
      box.append(el("p", "small", `New status token too: update GitHub SIZEUP_STATUS_TOKEN within ${graceWords(f.grace)}`));
    }
    box.append(row);
    reveal.replaceChildren(box);
  }

  function menuCell(label, items, key) {
    const td = el("td", "");
    td.append(UI.menu.button(label, items, { key }));
    return td;
  }

  function nameCell(s) {
    const td = el("td", "");
    if (editing !== s.id) {
      const lv = s.live || {};
      td.textContent = s.name || lv.name || "—";
      if (lv.config_id) td.append(" ", idChip(lv.config_id, s.id));
      return td;
    }
    const i = el("input");
    i.value = s.name || "";
    i.maxLength = 60;
    const save = () => { editing = ""; act({ action: "rename", id: s.id, name: i.value.trim() }, ""); };
    i.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); save(); }
      if (e.key === "Escape") { editing = ""; render(); }
    });
    td.append(i, btn("Save", "sm", save));
    setTimeout(() => i.focus(), 0);
    return td;
  }

  function render() {
    if (!card) return;
    const d = last;
    renderReveal();
    if (!d) { status.replaceChildren(el("p", "dim small", "Loading…")); return; }
    const head = el("div", "card-head");
    head.append(el("h2", "", "Stations"));
    head.append(el("span", "spacer"));
    if (window.Help && Help.info) {
      head.append(Help.info("Each station has its own token (sz1.<id>.…); the hub keeps only its hash. Rotate: a new token, "
        + `the old one works until the station uses it (${graceWords(d.grace_s || 86400)} at most). Revoke: refused from its next request. `
        + "docs/cloud.md: How station authentication works", "About"));
    }
    const t = el("table", "evtable");
    const hr = el("tr");
    for (const h of COLS) hr.append(el("th", "", h));
    t.append(el("thead"), el("tbody"));
    t.tHead.append(hr);
    const shown = new Set();               // token ids whose refusal has its alarm line
    for (const s of d.stations || []) {
      const tr = el("tr");
      const lv = s.live || {};
      const tokenWord = s.revoked ? `revoked ${when(s.revoked)}` : s.old_token_live ? `rotated · old until ${when(s.grace_until)}` : "own";
      const isHubs = s.id === d.primary;
      const lastLive = !s.revoked && (d.stations || []).filter((x) => !x.revoked).length === 1;
      const anyLive = (d.stations || []).some((x) => !x.revoked);
      // its actions in a "⋯" menu (13 columns: buttons would push the table off the card)
      const acts = menuCell(`Actions: ${s.id}`, () => {
        if (s.revoked) return [{ label: "New token", run: () => act({ action: "rotate", id: s.id }, "") },
          { label: "Delete", danger: true, run: async () => {
            const more = !anyLive ? " No station has a token left: nothing reaches the hub until one is added."
              : isHubs ? " The hub then takes another station." : "";
            if (await UI.confirm(`Delete ${s.id}? Its entry and its signal metrics go; its token stays refused.${more}`, { ok: "Delete" })) act({ action: "delete", id: s.id }, `${s.id} deleted`);
          } }];
        const items = [];
        if (s.pool_whisper !== undefined && (isHubs || s.pool_whisper)) {     // its whisper in the STT pool
          // (#639 phase 2), off by default; on another station only to take it out again
          items.push({ label: "Whisper in pool", checked: !!s.pool_whisper,
            hint: "Its whisper takes other stations' clips while it has none of its own",
            run: () => act({ action: "pool_whisper", id: s.id, on: !s.pool_whisper }, "") }, "-");
        }
        if (lv.listening) items.push({ label: "Stop listening", hint: "Its posts are refused again", run: () => act({ action: "stop", id: s.id }, "") });
        else if (d.primary && !isHubs) items.push({ label: "Let it listen", hint: "Takes its posts; nothing it hears changes anything",
          run: () => act({ action: "listen", id: s.id }, "") });
        items.push({ label: "Rename", run: () => { editing = s.id; render(); } },
          { label: "Rotate", run: async () => {
            if (await UI.confirm(`New token and status token for ${s.id}? The old token works until the station uses the new one (${graceWords(d.grace_s || 86400)} at most). A leaked token: Revoke.`,
              { ok: "Rotate", danger: false })) act({ action: "rotate", id: s.id }, "");
          } },
          { label: "Revoke", danger: true, run: async () => {
            const more = lastLive ? " It is the only station with a token: radio, paging and CAD stop reaching the hub until a station has one."
              : isHubs ? " It is the hub's station: nothing reaches the hub until it has a new token, or it is deleted and another takes over." : "";
            if (await UI.confirm(`Revoke ${s.id}? Refused from its next request.${more}`, { ok: "Revoke" })) act({ action: "revoke", id: s.id }, `${s.id} revoked`);
          } });
        return items;
      }, `st:${s.id}`);
      const tw = cell(tokenWord, s.revoked ? "hl-bad" : "", lv.via === "own" ? "On its own token" : "");
      if (!lv.seen && s.last_used) tw.title = [tw.title, `Token last used ${when(s.last_used)}`].filter(Boolean).join("\n");
      const idCell = el("td", "mono t", s.id);
      if (isHubs && (d.aliases || []).length) {
        const al = el("span", "dim small", ` · was ${d.aliases.join(", ")}`);
        al.title = "Former ids, still taken from this station as this one (until it is reconfigured)";
        idCell.append(al);
      }
      tr.append(nameCell(s), idCell, ...(s.revoked ? blanks(LIVE_N) : liveCells(s.live)), tw, acts);
      t.tBodies[0].append(tr);
      const rf = lv.refusal || (d.refusals || {})[s.id];
      if (rf) { t.tBodies[0].append(refusedRow(rf, s.id)); shown.add(s.id); }
    }
    if (d.mismatch && !shown.has(d.mismatch.token)) {
      const m = d.mismatch;
      const tr = el("tr");
      const w = el("td", "hl-bad", "rejected");
      w.title = `id mismatch: the station says ${m.said || "?"}, its token is ${m.token}. set [station] id = ${m.token} on the station`;
      w.textContent = `rejected · ${ago(m.at)}`;
      tr.append(el("td", "dim", "Id mismatch"), el("td", "mono", m.said || "?"), ...blanks(LIVE_N), w, el("td", ""));
      t.tBodies[0].append(tr);
    }
    for (const [id, at] of Object.entries(d.others || {})) {
      if ((d.stations || []).some((s) => s.id === id)) continue;    // (its own row says "refused")
      const tr = el("tr");
      const w = el("td", "hl-bad", "refused");
      w.title = "Multi-station isn't on yet: this hub takes one station";
      w.textContent = `refused · ${ago(at)}`;
      tr.append(el("td", "dim", "Other station"), el("td", "mono", id), ...blanks(LIVE_N), w, el("td", ""));
      t.tBodies[0].append(tr);
    }
    if (!(d.stations || []).length) {
      const tr = el("tr");
      tr.append(Object.assign(el("td", "empty", "No station added"), { colSpan: COLS.length }));
      t.tBodies[0].append(tr);
    }
    const wrap = el("div", "tscroll");          // (13 columns: scrolls sideways on a narrow screen, never cut off)
    wrap.append(t);
    const kids = [head, wrap];
    if (d.primary && !(carry && carry.on) && (d.stations || []).filter((s) => !s.revoked && !(s.live || {}).listening).length > 1)
      kids.push(el("p", "dim small", `The hub takes ${d.primary} only: multi-station isn't on yet`));
    if (said) kids.push(el("p", "dim small", said));
    if (heard && heard.on && (d.stations || []).some((s) => (s.live || {}).listening)) kids.push(heardTable(d));
    // (not while a choice is open: the poll would close it)
    const open = document.activeElement && document.activeElement.closest && document.activeElement.closest(".st-carry");
    if (carry && carry.rows.length) kids.push(open && status.contains(open) ? open.parentNode.parentNode : carryTable(d));
    kids.push(el("p", "dim small", `hub.sqlite · ${when(d.at)}`));
    status.replaceChildren(...kids);
    // the hub's station isn't on the list yet: its id is the one to add (it must be exactly that); until
    // multi-station another id is refused, so nothing else is suggested
    const { slot } = slotOf(d);
    const want = slot && !(d.stations || []).some((s) => s.id === slot) && ID_RE.test(slot) ? slot : "";
    idIn.placeholder = want;
    // filled once with that id (the hub's for it: never its display name), unless someone is typing there
    if (want && prefilled !== want && !idIn.value && document.activeElement !== idIn) { idIn.value = want; prefilled = want; }
    showWarn();
  }

  async function poll(now) {
    clearTimeout(timer);
    timer = null;
    if ((busy && !now) || !isOpen()) return;
    busy = true;
    let again = true;
    try {
      const r = await fetch("/api/cad/stations", { headers: { Accept: "application/json" }, cache: "no-store" });
      if (r.status === 403 || r.status === 404 || r.status === 409) { again = false; card.hidden = true; }
      else if (r.ok) {
        last = await r.json();
        const on = (last.stations || []).some((s) => (s.live || {}).listening);
        const h = on ? await fetch("/api/cad/health/copies", { headers: { Accept: "application/json" }, cache: "no-store" })
          .catch(() => null) : null;
        heard = h && h.ok ? await h.json() : on ? heard : null;
        const c = await fetch("/api/cad/health/carriers", { headers: { Accept: "application/json" }, cache: "no-store" }).catch(() => null);
        carry = c && c.ok ? await c.json() : null;
        card.hidden = false;
        if (!editing) render();
      }
    } catch (_) { /* the next poll tries again */ }
    busy = false;
    if (again && isOpen()) timer = setTimeout(poll, POLL_MS);
  }

  // settings.js, each render of Settings > Station > Stations: the card (made once), then the poll.
  function mount(node) {
    if (!card || !node.contains(card)) {
      card = el("div", "card s-card");
      card.hidden = true;                    // until the hub answers (not the hub, not an admin: stays hidden)
      build();
      card.append(status, reveal, form, warnP, hint);
      node.replaceChildren(card);
    }
    render();
    poll();
  }

  document.addEventListener("visibilitychange", () => { if (isOpen() && !timer) poll(); });
  return { mount };
})();
window.StationsCard = StationsCard;
