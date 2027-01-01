// Station health (GitHub #79, sizeup/cloud/health.py) on the hub: Settings > Platform > Health, an admins' tab (#203: no banner
// under the header for anyone, nothing of it in the state push). GET /api/cad/health (admins only: sizeup/cad/api.py
// ADMIN_READS) has the station's health, the alerts now and 24 h of their history; polled every POLL_MS while the tab is
// on screen, and not at all otherwise. Self-contained: settings.js mounts it on the section (sHealth).
"use strict";
const StationHealth = (() => {
  // shed clips caught up (Settings > Platform > Speech-to-text, Catch up): "4 waiting · 12 caught up (24 h) · 1 gave up · paused: an event is open"
  function catchupLine(cu, sq) {
    if (!cu || cu.on === null || cu.on === undefined) return "";
    if (!cu.on) return "Off";
    return `${cu.waiting ?? 0} waiting · ${cu.caught_24h ?? 0} caught up (24 h)` + (cu.gave_up ? ` · ${cu.gave_up} gave up` : "")
      + (sq && sq.catchup ? ` · ${sq.catchup} queued` : "") + (cu.why && cu.why.startsWith("paused") ? ` · ${cu.why}` : "");
  }
  // The workers' local LLM, the admin's choice (sizeup/sttmodels.py llm_panel; saved through sttworkers.js setLlm:
  // action llm_model, audited as System): which model the hub names (the worker downloads, checks and swaps it) and who gives way on VRAM
  let llmBusy = false;
  function llmSetting(set) {
    const row = el("div", "hl-llm-set");
    if (!set || !(set.catalog || []).length) return row;
    const pick = el("select", "sm");
    pick.setAttribute("aria-label", "LLM model");
    pick.title = "The model the GPU workers' LLM runs: the worker downloads it, checks its SHA-256 and restarts llama-server";
    for (const c of set.catalog) pick.append(new Option(c.id + (c.id === set.default ? " (default)" : ""), c.id));
    pick.value = set.model;
    const prio = el("select", "sm");
    prio.setAttribute("aria-label", "LLM VRAM priority");
    prio.title = "All workers' default: each worker's own setting wins over it (else its worker.toml: speech first). "
      + "Speech first: the LLM gives its VRAM to the speech models that need it. LLM first: a speech model that doesn't fit beside it isn't loaded";
    prio.append(new Option("Each worker's", ""), new Option("Speech first", "yield"), new Option("LLM first", "keep"));
    prio.value = set.priority;
    const save = async (body) => {
      if (llmBusy) return;
      llmBusy = pick.disabled = prio.disabled = true;
      try {
        if (!window.SttWorkersCard) throw new Error("not loaded");
        await SttWorkersCard.models.setLlm(body);
      } catch (e) { row.title = `Not saved: ${e.message}`; }
      llmBusy = false;
      poll();
    };
    pick.addEventListener("change", () => save({ model: pick.value === set.default ? "" : pick.value }));
    prio.addEventListener("change", () => save({ priority: prio.value }));
    row.append(el("span", "dim small", "LLM "), pick, " ", prio);
    return row;
  }
  const POLL_MS = 5000;
  let panel = null, card = null, timer = null, last = null, busy = false;
  // #606: 24 h of each channel's idle quieting and noise opens, each P25 system's decode rate, in half hours
  // (GET /api/cad/metrics?view=spark, the hub's, admins): a spark on its row, a click to its charts. Every SPARK_MS.
  const SPARK_MS = 60000;
  let sparks = null, sparkAt = 0;
  async function loadSparks() {
    if (Date.now() - sparkAt < SPARK_MS) return;
    sparkAt = Date.now();
    try {
      const r = await fetch("/api/cad/metrics?view=spark", { headers: { Accept: "application/json" } });
      sparks = r.ok ? Object.fromEntries(((await r.json()).subjects || []).map((x) => [x.subject, x])) : null;
    } catch (_) { /* the next turn */ }
  }
  const sparkLink = (subject, ...svgs) => {
    const a = el("a", "hl-spark");
    a.href = `#settings/platform/stations/signal?s=${encodeURIComponent(subject)}`;
    a.title = `${subject}: the charts (Settings > Platform > Stations > Signal)`;
    a.append(...svgs);
    return a;
  };
  function chanSpark(label) {
    const x = sparks && sparks[label];
    if (!x || !window.SignalChart || !(x.level || x.opens)) return "";
    const lastOf = (v) => [...(v || [])].reverse().find((y) => y !== null && y !== undefined);
    const q = SignalChart.spark(x.level, { title: `${x.am ? "Floor" : "Idle q90"} 24 h · now ${lastOf(x.level) ?? "—"} ${x.am ? "dBFS" : "dB"}` });
    const o = SignalChart.spark(x.opens, { w: 60, lo: 0, cls: "sg-sp-noise", title: `Noise opens/min 24 h · now ${lastOf(x.opens) ?? "—"}` });
    return sparkLink(label, q, o);
  }

  const when = (t) => (t ? fmtTime(t, true) : "—");
  const longDur = (s) => {
    if (s === null || s === undefined || !isFinite(s)) return "—";
    s = Math.max(0, Math.round(s));
    if (s < 90) return `${s} s`;
    if (s < 5400) return `${Math.round(s / 60)} min`;
    if (s < 172800) return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
    return `${Math.floor(s / 86400)} d ${Math.floor((s % 86400) / 3600)} h`;
  };
  const short = (b) => (b ? String(b).slice(0, 7) : "?");
  const gb = (n) => (n ? `${(n / 1e9).toFixed(1)} GB` : "—");
  const pct = (v) => (v === null || v === undefined ? "—" : `${Math.round(v)}%`);
  const isOpen = () => !!panel && panel.isConnected && !panel.closest("[hidden]") && !document.hidden;

// ---- the panel ---------------------------------------------------------------------------------------

  function dl(pairs) {
    const d = el("dl", "admin");
    for (const [k, v, cls, hover] of pairs) {
      const w = el("div");
      const dd = el("dd", cls || "", v === null || v === undefined || v === "" ? "—" : String(v));
      if (hover) dd.title = hover;
      w.append(el("dt", "", k), dd);
      d.append(w);
    }
    return d;
  }

  function table(head, rows, empty) {
    const t = el("table", "evtable hl-table");
    t.append(el("thead"), el("tbody"));
    const tr = el("tr");
    for (const h of head) tr.append(el("th", "", h));
    t.tHead.append(tr);
    for (const r of rows) {
      const row = el("tr");
      for (const c of r) {
        if (c instanceof Node) { const td = el("td"); td.append(c); row.append(td); }
        else if (Array.isArray(c)) {   // [text, class, hover]
          const td = el("td", c[1] || "", c[0] ?? "—");
          if (c[2]) td.title = c[2];
          row.append(td);
        }
        else row.append(el("td", "", c === null || c === undefined || c === "" ? "—" : String(c)));
      }
      t.tBodies[0].append(row);
    }
    if (!rows.length) {
      const row = el("tr");
      row.append(Object.assign(el("td", "empty", empty || "None"), { colSpan: head.length }));
      t.tBodies[0].append(row);
    }
    const wrap = el("div", "tscroll");
    wrap.append(t);
    return wrap;
  }

  const stateCls = (s) => (s === "ok" ? "hl-ok" : s === "off" || s === null || s === undefined ? "dim" : "hl-bad");
  const whoText = (w) => (w ? [w.channel, w.dongle, w.detail].filter(Boolean).join(" · ") : "");

  const sevChip = (s) => el("span", `chip ${s === "critical" ? "hl-bad" : "hl-warn"}`, s === "critical" ? "Critical" : "Warning");

  // The alerts now: severity, what, since when (and how long), where, and what happens at recovery.
  function alertRows(alerts, n, th = {}) {
    return alerts.map((a) => {
      const r = el("div", `hb-row ${a.severity === "critical" ? "critical" : "warning"}`);
      const where = whoText(a.who);
      const rec = a.muted ? (a.muted_until ? `Muted until ${when(a.muted_until)}` : "Muted")
        : String(a.key || "").startsWith("replica:") ? "Pushed by the supervisor"   // (sizeup/replicawatch.py, at once)
        : !n.on ? "Not pushed (push off)" : a.pushed ? "Pushed" : "Not pushed yet";
      const flap = th.flap_n && a.flaps >= th.flap_n ? `flapping, back ${a.flaps}× in 1 h` : "";
      const det = el("span", "hb-detail dim small", [where, rec, flap].filter(Boolean).join(" · "));
      det.title = a.muted ? "Muted: shown here, not pushed; \"Recovered\" only if pushed before the mute (Settings > Platform > Alerts)"
        : n.on ? `Pushed to the status topic; "Recovered" once clear ${th.settle_min || 15} min` : "Push off: it clears here and in the log only";
      r.append(sevChip(a.severity), el("b", "hb-title", a.title), el("span", "hb-text", a.text),
        el("span", "hb-when dim", `since ${when(a.since)} · ${longDur(serverNow() - a.since)}`), det);
      if (a.dismiss) r.append(dismissBtn(a));
      if (a.who && a.who.link) {              // an "SDR gone": its row in Settings > Platform > Stations > Receivers, to reassign it
        const l = el("a", "nav", "Reassign");
        l.href = a.who.link;
        l.title = "Settings > Platform > Stations > Receivers, this dongle's row";
        r.append(l);
      }
      return r;
    });
  }

  function render(d) {
    if (!card) return;
    const h = d.health || {}, st = h.station || {}, b = h.build || {}, ob = h.outbox || {}, sys = h.system || {};
    const pr = h.processes || {}, n = d.notify || {}, th = d.thresholds || {};
    const last = b.last || null;
    const push = n.on ? `Push on · ${(n.server || "").replace(/^https?:\/\//, "")}` + (n.failed ? ` · ${n.failed} failed: ${n.last_error}` : "")
      : "Push off";
    const pushEl = el("span", "dim small", push);
    const muted = n.muted || [];                // alert kinds muted (#340): not pushed until unmuted or the time is up
    const mutedEl = muted.length ? el("span", "chip hl-warn", `Muted: ${muted.map((x) => x.label + (x.until ? ` until ${when(x.until)}` : "")).join(", ")}`) : null;
    if (mutedEl) mutedEl.title = "Shown here, not pushed (Settings > Platform > Alerts)";
    // #278: why it is off and where to set it, behind an "i" (a tap on a tablet; a title alone never shows there)
    if (!n.on && window.Help && Help.info) pushEl.append(" ", Help.info("No status topic in effect. Set one in Settings > Platform > Alerts, SSM /sizeup-hub/status-topic or [alerts]"));
    // sizeup/outbound.py: a hub not under its supervisor (a restored copy run by hand) pushes nothing and reaches no AWS
    const out = d.outbound || {};
    const obEl = out.on === false ? el("span", "chip hl-warn", "Outbound off") : null;
    if (obEl) obEl.title = `${out.why}: no push, no AWS, no Polly, no Bedrock. SIZEUP_ALLOW_OUTBOUND=1 allows it`;
    const head = el("div", "card-head");
    head.append(el("h2", "", "Now"),
      el("span", `chip ${d.alerts.length ? "hl-bad" : "hl-ok"}`, d.alerts.length ? `${d.alerts.length} alert${d.alerts.length === 1 ? "" : "s"}` : "No alerts"),
      el("span", "spacer"), ...(obEl ? [obEl] : []), ...(mutedEl ? [mutedEl] : []), pushEl);
    const kids = [head];
    if (!h.reported) kids.push(el("p", "notice", "No station report yet"));
    else if (!h.health_reported) {
      const old = el("p", "notice", "Station on an older sizeup: no CPU, memory, disk or programs");
      old.title = "They show once the station updates";
      kids.push(old);
    }
    if ((h.swaps || []).length) kids.push(el("h3", "hl-sub", "New dongles"), swapRows(h.swaps));
    kids.push(el("h3", "hl-sub", "Alerts now"),
      ...(d.alerts.length ? [el("div", "hl-alerts")] : [el("p", "dim small", "None")]));
    if (d.alerts.length) kids[kids.length - 1].append(...alertRows(d.alerts, n, th));
    if ((h.hints || []).length) {
      const box = el("div", "hl-hints");
      for (const x of h.hints) {
        const p = el("p", x.level === "warn" ? "notice" : "notice info", `${x.channel}: ${x.text}`);
        if (x.title) p.title = x.title;   // (#686: why a level wasn't checked)
        if (x.action && x.action.do === "drop") p.append(" ", swapBtn(x.action.label || "Remove",
          { missing: x.action.missing, action: "drop" }, `Take ${x.action.missing} out of its antenna group`));
        if (x.link) {                  // a signal shift (#606): the chart at that time
          const a = el("a", "nav", "Chart");
          a.href = x.link;
          a.title = "Settings > Platform > Stations > Signal, the 24 h around it";
          p.append(" ", a);
        }
        box.append(p);
      }
      kids.push(el("h3", "hl-sub", "Hints"), box);
    }
    const so = d.sources;
    if (so && so.tiers) {   // incident sources (#297, sizeup/cad/sources.py): tiers, the acting primary, the lead over paging
      const lead = (v) => (v === null || v === undefined ? "—" : `${v >= 0 ? "+" : "−"}${longDur(Math.abs(v))}`);
      kids.push(el("h3", "hl-sub", "Incident sources"), table(["Tier", "Source", "State", "Reason", "Last report", "Primary"],
        so.tiers.map((t) => [t.rank >= 1000 ? "backup" : t.rank, t.label, [t.state.replace(/_/g, " "), stateCls(t.state)],
          // (#1112) a stop with an end the adapter knows: "log-on limit: back about 14:05"
          t.until ? `${t.reason || "stopped"}: back about ${fmtTime(t.until)}` : t.reason,
          t.source === "paging" ? "" : `${when(t.at)} (${longDur(serverNow() - t.at)} ago)`, [t.acting ? "acting" : "", t.acting ? "hl-ok" : ""]]),
        "None"));
      if ((so.lead || []).length) kids.push(table(["Source", "Lead over paging (median)", "Range", "Incidents"],
        so.lead.map((x) => [x.label, lead(x.median_s), `${lead(x.min_s)} … ${lead(x.max_s)}`, x.n]), ""));
      if ((so.incidents || []).length) kids.push(table(["Event", "Location", "First seen", "Lead over paging"],
        so.incidents.slice(0, 20).map((i) => [i.number || `#${i.id}`, i.address,
          i.seen.map((x) => `${x.label} ${when(x.first_seen)}` + (x.gone_at ? " · no longer listed" : "")).join(" · "),
          i.seen.filter((x) => x.lead_s !== null && x.lead_s !== undefined).map((x) => `${x.label} ${lead(x.lead_s)}`).join(" · ")]), ""));
    }
    if ((d.feeds || []).length) {   // map feeds with a fallback (#362: MTA TrainTime, else GTFS-realtime; #542 aircraft)
      const feedCls = (s) => (s === "ok" ? "hl-ok" : s === "fallback" || s === "error" || s === "down" ? "hl-bad" : s === "resting" ? "hl-warn" : "dim");
      kids.push(el("h3", "hl-sub", "Feeds"), table(["Feed", "State", "Reason", "Last read", "Fallback"],
        d.feeds.map((f) => [f.label, [f.state, feedCls(f.state), f.title || ""], f.why || "",
          f.untimed ? [""] : f.at ? `${when(f.at)} (${longDur(serverNow() - f.at)} ago)` : "never",     // (untimed: no read to date)
          f.fallback || ""]), ""));
    }
    const dv = d.dvr;
    if (dv && !dv.error) {          // the camera DVR (#550, sizeup/dvr.py panel()): its slots, and the cameras parked
      const hm = (t) => (t ? fmtTime(t) : "—");
      // over 24 h ago: always with its date ("11/08 20:01"; fmtTime leaves it out only for today)
      const day = (t) => (t && serverNow() - t > 86400 && typeof fmtRecv === "function" ? fmtRecv(t).slice(0, 11) : hm(t));
      const hd = el("h3", "hl-sub", "Camera DVR");
      hd.title = `A camera failing ${dv.park_min} min without a break (${dv.park_404_min} min of master-playlist 404s) is `
        + `parked (only while other cameras record): no recording, its slot goes to the next camera. Looked at after `
        + `${dv.first_check_min} min, then less often up to every ${dv.check_min} min, and a real recording round once a day; back on its own when it answers`;
      const rows = [["Recording", `${dv.recording} of ${dv.max}` + (dv.stopped ? ` · ${dv.stopped}` : ""), dv.stopped ? "hl-bad" : ""]];
      for (const p of dv.parked || []) rows.push(["Parked", `${p.id} · ${p.why} since ${day(p.since)} · next check ${hm(p.next)}`, "hl-warn"]);
      if ((dv.lost || []).length) rows.push([`Lost since ${day(dv.lost_since)}`, dv.lost.map((x) => `${x.id} ${x.min} min`).join(" · "), ""]);
      const box = dl(rows);
      box.querySelectorAll("dd.hl-warn").forEach((x, i) => {
        const p = dv.parked[i];
        x.title = `Parked ${hm(p.at)}, last looked at ${hm(p.checked)}. ${hd.title}`;
      });
      kids.push(hd, box);
    }
    if ((d.intel || []).length) {   // radio pre-alerts (sizeup/intel/counters.py): in scope / considered, a line per pack
      const box = el("div", "hl-hints");
      for (const x of d.intel) {
        const p = el("p", x.level === "warn" ? "notice" : "dim small", `${x.label}: ${x.text}`);
        p.title = x.title || "";
        box.append(p);
      }
      kids.push(el("h3", "hl-sub", "Intel"), box);
    }
    kids.push(el("h3", "hl-sub", "Station"), dl([
      ["Station", st.name || st.id],
      ["Connection", st.connected ? "Connected" : st.last_state ? `Offline · ${longDur(serverNow() - st.last_state)}` : "Offline",
        st.connected ? "hl-ok" : "hl-bad"],
      ["Last state post", st.last_state ? `${when(st.last_state)} · ${longDur(serverNow() - st.last_state)} ago` : "never"],
      ["Clock skew", st.skew_s !== undefined ? `${st.skew_s} s` : ""],
      ["sizeup up", sys.started ? `${longDur(sys.uptime_s)} · since ${when(sys.started)}` : ""],
      ["Machine up", sys.boot ? `${longDur(serverNow() - sys.boot)} · since ${when(sys.boot)}` : ""],
      ["Host", sys.host],
    ]));
    kids.push(el("h3", "hl-sub", "Version"), dl([
      ["Station build", short(b.station)], ["Hub build", short(b.hub)],
      ["State", b.text, b.state === "deferred" ? "hl-warn" : stateCls(b.state === "ok" ? "ok" : b.state === "unknown" ? null : "bad")],
      ["Update", b.waiting || ""],
      ["Behind since", b.behind_since ? when(b.behind_since) : ""],
      ["Last update", last ? `${when(last.at)} ${short(last.from)} → ${short(last.to)}: ${last.result || "?"}${last.why ? ` (${last.why})` : ""}` : ""],
      ["Timings", last && last.seconds !== undefined && last.seconds !== null ? [`${last.seconds} s total`,
        last.staged_s !== undefined && last.staged_s !== null ? `built ${last.staged_s} s` : "",
        last.waited_s !== undefined && last.waited_s !== null ? `waited ${last.waited_s} s` : "",
        last.up_s !== undefined && last.up_s !== null ? `web back ${last.up_s} s` : "",
        last.radios_s !== undefined && last.radios_s !== null ? `radios ${last.radios_s} s` : ""].filter(Boolean).join(" · ") : ""],
      ["Update log", last && last.line ? last.line : ""],
      ["Failed builds", Object.entries(b.failed || {}).map(([k, v]) => `${short(k)}: ${(v && v.why) || "?"}`).join("; ")],
      // the station's incident-source adapter (#301): what runs, and each source's own health
      // (#1112) a start held after restarts, or few log-ons left: a warning, not a failure
      ...(b.adapter ? [["Adapter", b.adapter.text, !["running", "installed"].includes(b.adapter.state) ? stateCls("bad")
        : b.adapter.start_hold || (b.adapter.logons && b.adapter.logons.low) ? "hl-warn" : stateCls("ok")]] : []),
    ]));
    const failing = ((b.adapter && b.adapter.health) || []).filter((x) => x.state === "failing");
    if (failing.length) kids.push(resetRow(failing));
    kids.push(el("h3", "hl-sub", "Outbox and system"), dl([
      ["Events waiting", ob.pending || 0, ob.age_s >= (th.outbox_min || 5) * 60 ? "hl-bad" : ""],
      ["Oldest waiting", ob.oldest ? `${when(ob.oldest)} · ${longDur(ob.age_s)}` : ""],
      ["Clips dropped", ob.dropped_audio || 0],
      ["STT inputs dropped", (ob.dropped_stt || 0) + (ob.dropped_stt ? ` (${Object.entries(ob.dropped_stt_why || {}).map(([k, v]) => `${k.replace("_", " ")} ${v}`).join(" · ")})` : "")
        + (ob.dropped_stt_pre ? ` · ${ob.dropped_stt_pre} pre-alert` : "") + (ob.dropped_stt_fire ? ` · ${ob.dropped_stt_fire} fire` : ""),
        ob.dropped_stt_pre || ob.dropped_stt_fire ? "hl-warn" : ""],
      // (#986) the oldest STT input waiting to go up: shown from 10 s, a warning past 60 s
      ...(ob.stt_lag_s >= 10 ? [["STT lag", `${Math.round(ob.stt_lag_s)} s`, ob.stt_lag_s > 60 ? "hl-warn" : ""]] : []),
      // (#677) where the station's STT inputs are made, and the encoder service's state (a wedged one is seen here)
      ...(ob.stt_worker ? [["STT encoder", [ob.stt_worker.where.split(" (")[0], ob.stt_worker.state,
        ob.stt_worker.held ? "held" : ""].filter((x, i, a) => x && a.indexOf(x) === i).join(" · "),
        ["unhealthy", "slow", "dead"].includes(ob.stt_worker.state) ? "hl-warn" : "",
        [ob.stt_worker.where, ob.stt_worker.detail].filter(Boolean).join("\n")]] : []),
      ["CPU", sys.cpu_pct !== null && sys.cpu_pct !== undefined ? `${sys.cpu_pct}%` : (sys.load1 !== null && sys.load1 !== undefined ? `load ${sys.load1}` : "")],
      ["Load (1 min)", sys.load1 !== null && sys.load1 !== undefined ? `${sys.load1}${sys.cpus ? ` / ${sys.cpus} CPUs` : ""}` : ""],
      ["Memory", pct(sys.mem_pct)],
      ["Disk", sys.disk_pct !== null && sys.disk_pct !== undefined ? `${pct(sys.disk_pct)} · ${gb(sys.disk_free)} free` : "",
        sys.disk_pct >= (th.disk_pct || 90) ? "hl-bad" : ""],
      ["Temperature", sys.temp_c !== null && sys.temp_c !== undefined ? `${sys.temp_c} °C` : ""],
    ]));
    kids.push(el("h3", "hl-sub", "Programs"), table(["Program", "State", "Restarts", "Down since", "Detail"],
      [["whisper", pr.whisper], ["trunk-recorder", pr.recorder]].filter(([, p]) => p).map(([k, p]) => [
        k, [p.state || "?", stateCls(p.state)], p.restarts ?? "", p.down_since ? when(p.down_since) : "", p.detail || ""]),
      "Not reported"));
    const ad = h.adsb;
    if (ad) {             // our ADS-B receiver on the station (#235): its decoder, and its aircraft reaching the hub
      const fw = ad.forward || {}, hb = ad.hub || {};
      kids.push(el("h3", "hl-sub", "ADS-B receiver (station)"), dl([
        ["Dongle", `${ad.name || ad.sdr}${ad.name && ad.name !== ad.sdr ? ` (serial ${ad.sdr})` : ""}`
          + (ad.present === false ? " · unplugged" : ""), ad.present === false ? "hl-bad" : ""],
        ["Decoder", `${ad.state || "?"}${ad.detail ? `: ${ad.detail}` : ""}`, stateCls(ad.state === "ok" ? "ok" : ad.state === "off" ? "off" : "bad")],
        ["Cause", ad.cause && ad.state !== "ok" ? ad.cause.replace("_", " ") + (ad.recovery ? ` (${ad.recovery}, retrying)` : "") : "",
          ad.cause && ad.state !== "ok" ? "hl-bad" : ""],
        ["Held by", ad.holder || (ad.held_by ? `${ad.held_by.app} (${ad.held_by.mode})` : "")],
        ["readsb said", ad.state !== "ok" && Array.isArray(ad.tail) ? ad.tail.join(" | ") : ""],
        ["Messages", ad.messages_per_s !== null && ad.messages_per_s !== undefined ? `${ad.messages_per_s} msg/s` : ""],
        ["Aircraft", ad.aircraft !== null && ad.aircraft !== undefined ? `${ad.aircraft} · ${ad.with_pos ?? 0} with position` : ""],
        ["Last message", ad.last_message_at ? `${when(ad.last_message_at)} · ${longDur(serverNow() - ad.last_message_at)} ago` : "none yet"],
        ["Gain, bias-tee", `${ad.gain || "auto"} · bias-tee ${ad.bias_tee ? "ON" : "off"}`],
        ["USB memory", ad.usbfs_mb === null || ad.usbfs_mb === undefined ? "" : (ad.usbfs_mb === 0 ? "usbfs_memory_mb 0 (no limit)"
          : `usbfs_memory_mb ${ad.usbfs_mb} MB (shared by all dongles; want 0)`) + (ad.buffer_kib ? ` · readsb ${ad.buffer_kib} KiB transfers` : ""),
          ad.usbfs_mb ? "hl-bad" : ""],
        ["To the hub", fw.posts !== undefined ? `${fw.ok ? "OK" : "Not reaching it"}${fw.error ? ` (${fw.error})` : ""} · every ${fw.every_s} s · `
          + `${fw.posts} posts · ${((fw.bytes || 0) / 1e6).toFixed(1)} MB` : "", fw.ok === false ? "hl-bad" : ""],
        ["On the hub", hb.last ? `${hb.aircraft} aircraft · ${longDur(hb.age_s)} ago · ${hb.bytes_per_s} B/s` : "none yet"],
      ]));
    }
    const sq = h.stt_queue;
    if (sq) {             // the station's whisper queue (#195): depth, the oldest live clip's wait, what was dropped
      kids.push(el("h3", "hl-sub", "Speech-to-text queue (station)"), dl([
        ["Waiting", `${sq.queued}/${sq.max} · ${sq.urgent} urgent · ${sq.live - sq.urgent - (sq.high || 0)} other live`
          + `${sq.high ? ` · ${sq.high} airband` : ""} · ${sq.rerun} re-runs${sq.low !== undefined ? ` · ${sq.low} context talkgroups` : ""}`],
        ["Oldest live clip", sq.oldest_s !== null && sq.oldest_s !== undefined ? longDur(sq.oldest_s) : "none",
          (sq.oldest_s || 0) >= 600 ? "hl-bad" : ""],
        ["Pace", sq.service_s ? `${sq.service_s} s/clip (${Math.round(3600 / sq.service_s)}/h) · ${sq.in_h || 0}/h in`
          + (sq.in_fallback_h ? ` · ${sq.in_fallback_h}/h AWS fallback` : "") : "", sq.service_s && sq.in_h > 3600 / sq.service_s ? "hl-warn" : ""],
        ["Dropped / skipped / shed", `${sq.dropped || 0} / ${sq.skipped || 0} / ${sq.shed || 0}` + (sq.last_drop ? ` · last: ${sq.last_drop.why}` : ""),
          sq.dropped || sq.skipped ? "hl-warn" : ""],
        // shed clips re-run once whisper is idle (sizeup/sttcatchup.py): the backlog, and caught up in the last 24 h
        ["Catch-up", catchupLine(h.stt_catchup, sq)],
      ]));
    }
    const tr = h.transcribe;
    if (tr) {             // Amazon Transcribe on the hub (#195): its health, AWS's reason, the breaker
      const br = tr.breaker || {};
      kids.push(el("h3", "hl-sub", "Amazon Transcribe (hub)"), dl([
        ["State", tr.text || tr.state, stateCls(tr.state === "ok" ? "ok" : "bad")],
        ["Last answer", tr.last_ok ? `${when(tr.last_ok)} · ${longDur(serverNow() - tr.last_ok)} ago` : "none yet"],
        ["Failing since", tr.failing_since ? `${when(tr.failing_since)} · ${tr.failures} failure(s) · ${tr.reason_text || tr.reason}` : ""],
        // open: new clips go to the station's whisper until the retry; half-open: AWS tried with the next clips
        ["Breaker", br.state === "open" ? `Open · whisper until ${when(br.retry_at)} · since ${when(br.since)}`
          : br.state === "half-open" ? "Half-open · trying AWS" : "Closed", br.state && br.state !== "closed" ? "hl-bad" : ""],
        ["Waiting for AWS", tr.open_jobs ? `${tr.open_jobs} · oldest ${longDur(tr.oldest_s)}` : "none"],
        ["Counts", `${tr.done} answered · ${tr.timeouts} timed out · ${tr.late} late · ${tr.failed} failed over`],
        ["This month", tr.budget && tr.budget.limit_usd !== undefined ? `$${(tr.budget.usd || 0).toFixed(2)} / $${tr.budget.limit_usd} (${tr.budget.pct}%)`
          + (tr.budget.reserve_text ? ` · ${tr.budget.reserve_text}` : "") : "", tr.budget && tr.budget.pct >= 80 ? "hl-bad" : ""],
      ]));
      if ((tr.recent || []).length) kids.push(table(["When", "Channel", "Reason", "AWS said"],
        tr.recent.map((r) => [when(r.at), r.channel, r.reason, r.why]), ""));
    }
    const sa = h.stt_arrival;
    if (sa) {             // #677: each STT input's arrival on the hub after its event (sizeup/cloud/sttarrival.py)
      const q = (w) => (w ? `${w.p50} / ${w.p95} s` : "");
      const n = (w) => [String(w ? w.n : 0), "", w && w.early ? `${w.early} before their event` : ""];
      const hd = el("h3", "hl-sub", "STT input arrival (hub)");
      hd.title = "Event applied → its STT input stored, p50 / p95. Negative: the STT input came first";
      kids.push(hd, table(["Channel", "Kind", "1 h", "24 h", "n 24 h"], [
        ...Object.entries(sa.kinds || {}).map(([k, w]) => [["All", "dim"], k, q(w.h1), q(w.d1), n(w.d1)]),
        ...(sa.channels || []).map((c) => [c.channel, c.kind, q(c.h1), q(c.d1), n(c.d1)]),
      ], ""));
      if (sa.more) kids.push(el("p", "dim small", `+${sa.more} more channels`));
    }
    const mc = h.mayday_check;
    if (mc) {  // a heard mayday's second model (#1664): what it added before the alarm
      const hd = el("h3", "hl-sub", "Mayday second look (30 d)");
      hd.title = "A mayday heard once by one model is checked by a second before it alarms. Time from the text to the decision";
      kids.push(hd, dl([
        ["Checked", `${mc.n} · ${mc.quiet} quiet · ${mc.no_answer} no answer`],
        ["Added", mc.p50_s === null ? "" : `p50 ${mc.p50_s} s · max ${mc.max_s} s`],
      ]));
    }
    const sp = h.stt_pool;
    if (sp && !sp.error) {  // the GPU worker pool (#639, sizeup/sttpool.py): workers, queue, fallbacks, latency by channel
      const fb = sp.fallbacks || {}, fbn = Object.values(fb).reduce((a, b) => a + (b || 0), 0);
      const sec = (v) => (v === null || v === undefined ? "—" : `${v} s`);
      const hd = el("h3", "hl-sub", "GPU workers (hub)");
      hd.title = "Clips go to a ready worker first, else AWS, else the station's whisper. A worker offline is never an alert";
      kids.push(hd, dl([
        ["Pool", !sp.active ? "No worker" : sp.settings && !sp.settings.on ? "Off" : `On · ${sp.ready || 0} ready`,
          sp.active && sp.settings && sp.settings.on && !sp.ready ? "hl-warn" : ""],
        ["Queue", `${sp.queued || 0} waiting · ${sp.leased || 0} out`
          + Object.entries(sp.queued_by_class || {}).map(([k, n]) => ` · ${n} ${k}`).join("")],
        ["Done (queued → text)", `${sp.done_h || 0}/h · p50 ${sec(sp.p50_s)} · p90 ${sec(sp.p90_s)}`],
        ["Transcript copies", !sp.copies ? "" : sp.copies.settled
          ? (sp.copies.copy_at ? `${when(sp.copies.copy_at)} · ${longDur(serverNow() - sp.copies.copy_at)} ago` : "none yet")
          : `unsettled since ${when(sp.copies.unsettled_since)}`, sp.copies && sp.copies.warn ? "hl-warn" : ""],
        ["Fallbacks", fbn ? Object.entries(fb).filter(([, n]) => n).map(([k, n]) => `${n} ${k.replace("_", " ")}`).join(" · ")
          + (sp.refused_late ? ` · ${sp.refused_late} late refused` : "") : "none", fbn ? "hl-warn" : ""],
      ]));
      // a GPU worker's self-update (deploy/stt-worker/worker.py): the worker.py it runs, against the one the hub wants
      const ver = (w) => {
        const u = w.update;
        if (!u || !u.sha256) return "—";
        const bad = /^(refused|rolled back)/.test(u.state || "");
        const b = w.update_behind;      // differing from the hub's target for over an hour (#1019)
        const f = w.update_failing;     // failing / behind for over 24 h (#1019): the warning
        return [u.sha256.slice(0, 12) + (f ? ` · ${f.what === "catalog" ? "catalog failing" : f.what === "behind" ? "behind" : "update failing"} since ${when(f.since)}` : b ? " · behind" : ""),
          f || b || bad || u.error || w.update_current === false ? "mono hl-warn" : w.update_current ? "mono hl-ok" : "mono",
          [f && f.error ? `Failing for ${longDur(f.for_s)}: ${f.error}` : "", u.catalog_error ? `Catalog error: ${u.catalog_error}${u.catalog_error_at ? ` (${when(u.catalog_error_at)})` : ""}` : "",
            u.ok_at ? `Last good check ${when(u.ok_at)}` : "", u.commit ? `Commit ${u.commit.slice(0, 12)}` : "", u.state || "", w.update_wanted && !w.update_current
            ? `Hub: ${w.update_wanted.slice(0, 12)}` : "", b ? `Behind since ${when(b.since)} (${longDur(serverNow() - b.since)})` : "",
          u.error ? `Update error: ${u.error}${u.error_at ? ` (${when(u.error_at)})` : ""}` : "",
          u.auto === false ? "auto_update off" : ""].filter(Boolean).join("\n")];
      };
      // a GPU worker's settings from the hub (#968, sizeup/cloud/workerconfig.py view): "<rev> ✓", pending, "✗ <key>"
      const conf = (w) => {
        const v = w.config_view;
        if (!v) return "—";
        return [v.label, v.tone === "ok" ? "hl-ok" : v.tone === "warn" ? "hl-warn" : "dim", v.title];
      };
      // a GPU worker's llama.cpp / whisper.cpp builds (deploy/stt-worker/worker.py Runtimes: it updates them itself):
      // the builds, the update's state in the hover
      const rts = (w) => {
        const r = w.runtimes || {};
        const names = Object.keys(r);
        if (!names.length) return "—";
        const st = (k) => r[k].state || "";
        const bad = names.some((k) => /^(rolled back|bad|failed)|no disk space|download failed|unpack failed/.test(st(k)));
        const busy = names.some((k) => st(k) && st(k) !== "ok" && !/^(not managed|off )/.test(st(k)));
        return [names.map((k) => `${k} ${r[k].build || "?"}`).join(" · "), bad ? "mono hl-warn" : busy ? "mono dim" : "mono",
          names.map((k) => `${k}: ${st(k) || "?"}`).join("\n")];
      };
      // a GPU worker's own log (deploy/stt-worker/worker.py LogShip → CloudWatch /sizeup/stt-worker): its last batch
      const logs = (w) => {
        const l = w.logs;
        if (!l) return "";
        if (l.error) return [`not shipped: ${l.error}`, "hl-warn", `Logs not shipped: ${l.error}. Kept on the PC (worker.log, logspool)`];
        return l.at ? [`${longDur(serverNow() - l.at)} ago`, "", `Last batch ${when(l.at)} · ${l.lines} lines today · /sizeup/stt-worker`]
          : ["none yet", "dim"];
      };
      // a GPU worker's state; keep_awake (deploy/stt-worker/worker.py KeepAwake, Windows): "keeps PC awake" while held;
      // gone silent: "offline since HH:MM", "(asleep?)" when it looks like the PC slept (sttpool.Pool.asleep)
      const gpuState = (w) => {
        const ka = w.keep_awake || {};
        const kaWhy = ka.on === false ? "keep_awake off in worker.toml: Windows may sleep the PC"
          : ka.on && !ka.held ? `keep_awake on, not held${ka.why ? ` (${ka.why})` : ""}: Windows may sleep the PC`
          : ka.held ? "Windows won't idle-sleep the PC (the screen may still turn off)" : "";
        if (w.state === "offline") {
          const why = w.asleep ? (ka.on === false || ka.held === false ? kaWhy
            : "Heartbeats stopped while online, with no pause, gaming or stop first") : "";
          return [`offline since ${fmtTime(w.seen)}` + (w.asleep ? " (asleep?)" : ""), "hl-bad", why];
        }
        return [w.state + (ka.held ? " · keeps PC awake" : ""), w.state === "online" ? "hl-ok" : w.state === "cooling" ? "hl-bad" : "dim", kaWhy];
      };
      if ((sp.workers || []).length) kids.push(table(["Worker", "State", "Model", "Version", "Runtimes", "Config", "Load", "Jobs/h", "Lost", "Last seen", "Logs"],
        sp.workers.map((w) => {
          const g = w.gpu || {}, l = w.load || {};
          // a GPU worker's GPU; a station's whisper (#639 phase 2): its own clips waiting, its CPU, its pace
          const load = w.kind === "station"
            ? [`${l.own ?? 0} own`, l.cpu_pct !== undefined ? `CPU ${Math.round(l.cpu_pct)}%` : "", l.service_s ? `${l.service_s} s/clip` : ""].filter(Boolean).join(" · ")
            : g.util_pct !== undefined ? `GPU ${g.util_pct}%` + (g.mem_used_mb !== undefined ? ` · ${g.mem_used_mb}/${g.mem_total_mb} MB` : "") : "";
          const st = w.kind === "station" ? [w.state, w.state === "online" ? "hl-ok" : w.state === "offline" || w.state === "cooling" ? "hl-bad" : "dim", l.why || ""]
            : gpuState(w);
          return [w.kind === "station" ? `${w.id.replace(/^station:/, "")} (station)` : w.id, st, w.model, ver(w),
            w.kind === "station" ? "" : rts(w), w.kind === "station" ? "" : conf(w), load,
            w.jobs_h, w.lost, `${when(w.seen)} · ${longDur(w.seen_s)} ago`, logs(w)];
        }), ""));
      const inf = sp.infer;
      if (inf || sp.llm_setting) kids.push(llmSetting(sp.llm_setting));
      if (inf) {  // the workers' local LLM (sizeup/cloud/infer.py): its own lane after the pre-alert clips; tasks, times, counts only
        const ms = (v) => (v === null || v === undefined ? "—" : `${v} s`);
        const bad = Object.entries(inf.why_h || {}).filter(([k, n]) => k !== "ok" && n);
        const ih = el("h3", "hl-sub", "GPU workers: LLM");
        ih.title = "Classifications for the intel engine on a worker's local model. Pre-alert clips always first; a gaming worker stops its LLM. Prompts and answers are never kept";
        kids.push(ih, dl([
          ["LLM", inf.available ? `On · ${inf.ready} ready` : "None ready", inf.available ? "" : "dim"],
          ["Done", `${inf.ok_h || 0}/h · p50 ${ms(inf.p50_s)} · p95 ${ms(inf.p95_s)}` + (inf.queued || inf.leased ? ` · ${inf.queued} waiting · ${inf.leased} out` : "")],
          ["Failed", bad.length ? bad.map(([k, n]) => `${n} ${k.replace("_", " ")}`).join(" · ") : "none", bad.length ? "hl-warn" : ""],
        ]));
        kids.push(table(["Worker", "State", "STT", "LLM", "Jobs/h", "Failed"], (inf.workers || []).map((w) => [
          w.id, [w.state, w.state === "online" ? "hl-ok" : w.state === "offline" || w.state === "cooling" ? "hl-bad" : "dim"],
          w.stt, w.llm ? [w.llm, "", w.llm_version ? `Version ${w.llm_version}` : ""]
            : [w.llm_state && w.llm_state !== "ok" ? w.llm_state : "none", w.llm_state && w.llm_state !== "ok" ? "hl-warn" : "dim"],
          w.jobs_h, w.fails_h]), ""));
        const tasks = Object.entries(inf.tasks || {});
        if (tasks.length) kids.push(table(["Task", "Jobs/h", "p50", "p95", "Tokens in/out", "Failed"], tasks.map(([k, t]) => [
          k, t.n, ms(t.p50_s), ms(t.p95_s), t.tokens_in === null ? "—" : `${t.tokens_in}/${t.tokens_out}`,
          [Object.entries(t.why || {}).map(([w, n]) => `${n} ${w.replace("_", " ")}`).join(" · ") || "0", Object.keys(t.why || {}).length ? "hl-warn" : ""]]), ""));
      }
      const bg = sp.bg;                     // Auto · background (#896): where its hand-overs went, the stations' waits
      if (bg && (Object.keys(bg.h || {}).length || Object.keys(bg.stations || {}).length)) {
        const h = bg.h || {}, n = Object.values(h).reduce((a, b) => a + b, 0);
        const over = (h.gpu || 0) + (h.aws || 0);
        const bh = el("h3", "hl-sub", "Background overflow");
        bh.title = `Auto · background clips a station couldn't start within ${bg.budget_s} s, last hour: to another station, `
          + "a GPU (overflow), AWS, or back to its station. Overflow often: more stations needed";
        kids.push(bh, dl([
          ["Handed over 1 h", n ? `${h.station || 0} station · ${h.gpu || 0} GPU · ${h.aws || 0} AWS · ${h.back || 0} back` : "none",
            n && over / n > 0.5 ? "hl-warn" : ""],
          ...Object.entries(bg.stations || {}).map(([sid, s]) => [`${sid} wait`, `${Math.round(s)} s`,
            s > bg.budget_s ? "hl-warn" : ""]),
        ]));
      }
      const nh = bg && bg.norm_h;           // Auto · normal: where its clips went (a GPU first, after priority)
      if (nh && Object.keys(nh).length) {
        const nn = Object.values(nh).reduce((a, b) => a + b, 0), off = nn - (nh.gpu || 0);
        const t = el("h3", "hl-sub", "Auto · normal");
        t.title = `Auto · normal clips, last hour: a GPU when one could start it within ${bg.norm_gpu_budget_s} s, `
          + "else a station, AWS, or back to its station. Off the GPU often: the GPU is busy with priority work";
        kids.push(t, dl([["Clips 1 h", `${nh.gpu || 0} GPU · ${nh.station || 0} station · ${nh.aws || 0} AWS · ${nh.back || 0} back`,
          nn && off / nn > 0.5 ? "hl-warn" : ""]]));
      }
      const two = sp.second || {};          // our pages' two readings (sizeup/pagepick.py)
      if (Object.keys(two).length) {
        const t = el("h3", "hl-sub", "Second reading");
        t.title = "Our pages read by two engines, last 7 days: the same address, or which reading stayed";
        kids.push(t, dl([["Pages 7 d", `${two.agree || 0} agree · ${two.kept || 0} first kept · ${two.used || 0} second used · `
          + `${two.undecided || 0} undecided`, ""]]));
      }
      const lat = sp.latency || [];
      if (lat.length) {
        const lh = el("h3", "hl-sub", "Speech-to-text latency");
        lh.title = `Transmission end → text on the hub, last 2 h. Pre-alert channels' target: p50 ≤ ${sp.target.p50_s} s, p95 ≤ ${sp.target.p95_s} s`;
        kids.push(lh, table(["Channel", "Clips", "p50", "p95", "Engines"], lat.map((r) => [
          [r.channel, r.target ? "" : "dim", r.target ? "Pre-alert channel" : ""], r.n,
          [sec(r.p50_s), r.over ? "hl-bad" : ""], [sec(r.p95_s), r.over ? "hl-bad" : ""],
          Object.entries(r.engines || {}).map(([k, n]) => `${k} ${n}`).join(" · ")]), ""));
      }
    }
    const tt = h.stt_time;
    if (tt && !tt.error && (tt.rows || []).length) {  // the dispatcher's trailing time (#727, sizeup/stt_time.py)
      const rate = (v) => (v === null || v === undefined ? "—" : `${Math.round(v)}%`);
      const voc = tt.rows.some((r) => r.vocab_v);
      const th = el("h3", "hl-sub", "Trailing time");
      th.title = `The dispatcher's closing HHMM against the clip's air time (${tt.window_min[0]}…+${tt.window_min[1]} min), `
        + `first passes only. Match: matched / time said; a clip with no time is not a failure; a run whose prompt `
        + `carried the time is not counted. Rule ${tt.rule}`;
      kids.push(th, table(["Channel", "Engine", "Model", ...(voc ? ["Vocab"] : []), "Clips 24 h", "Said", "Match 24 h", `Match ${tt.days} d`, `${tt.days} d`],
        tt.rows.map((r) => [[r.name || r.channel, "", r.channel], r.engine, r.model, ...(voc ? [r.vocab_v] : []), r.n_24h,
          [r.n_24h ? `${Math.round((100 * r.said_24h) / r.n_24h)}%` : "—", "", `${r.said_24h} of ${r.n_24h} ended with a time`],
          [rate(r.rate_24h), "", `${r.match_24h} of ${r.said_24h}`], [rate(r.rate), "", `${r.match} of ${r.said} · ${r.n} clips`],
          window.SignalChart ? SignalChart.spark(r.daily, { w: 60, lo: 0, hi: 100, title: `Match by day, ${tt.days} d: ${r.daily.map(rate).join(" · ")}` }) : ""]), ""));
    }
    const er = d.errors;
    if (er) {             // the hub's own error lines (#285, sizeup/errwatch.py): the rate and the top errors
      kids.push(el("h3", "hl-sub", "Hub errors"), dl([
        ["Rate", `${er.last5} in the last ${er.window_min} min (${er.per_min}/min)`,
          er.last5 > er.total_limit ? "hl-bad" : er.last5 ? "hl-warn" : "hl-ok"],
        ["Since the hub started", `${er.total} since ${when(er.since)}, ${er.signatures} kind${er.signatures === 1 ? "" : "s"}`
          + (er.dropped ? ` (${er.dropped} lines not read: too many at once)` : "")],
        ["Push", (er.on ? `on: one error over ${er.per_signature} or all over ${er.total_limit} in ${er.window_min} min`
          : "off (Settings > Platform > Alerts)") + (er.alerting ? "; alerting now" : ""), er.alerting ? "hl-bad" : ""],
        ["Last notices", (er.pushes || []).slice(0, 3).map((p) => `${when(p.at)} ${p.title}`).join("; ")],
      ]));
      if ((er.top || []).length) kids.push(table(["Source", "Type", "Last message (digits stripped)", "Last 5 min", "This spike", "Since", "Last", "Total"],
        er.top.map((s) => [s.source, s.type, s.message, [s.last5, s.last5 > er.per_signature ? "hl-bad" : ""], s.count,
          when(s.first), when(s.last), s.total]), ""));
    }
    const rp = d.replicas;
    if (rp) {             // the replicas as the supervisor last verified them (sizeup/replicawatch.py)
      const rcls = (s) => (s === "ok" ? "hl-ok" : s === "stale" || s === "none" || s === "skipped" ? "dim" : "hl-bad");
      const word = { ok: "ok", corrupt: "corrupt", error: "not verifiable", stale: "stale", skipped: "skipped (busy)", none: "not checked", suspect: "unverified" };
      const hd = el("h3", "hl-sub", "Replicas");
      hd.title = "Litestream's S3 copies, read-only: the standby checks a copy of what it follows; else the leader restores "
        + "one from S3 and checks it. quick_check, integrity_check (full) now and then. A failing check copy is checked "
        + "again from a fresh restore: fresh ok = the copy drifted (re-seeded, no push); fresh bad = corrupt, pushed at once";
      kids.push(hd, table(["Database", "Result", "Verified", "By"], rp.rows.map((r) => {
        const res = el("span", rcls(r.state), (word[r.state] || r.state) + (r.reseeds && r.state === "ok" ? " · re-seeded" : ""));
        res.title = [r.state !== "ok" && r.result ? r.result : "", r.confirmed ? "a fresh restore from S3 failed it too" : "",
          r.reseeds ? `check copy drifted, re-seeded from a fresh restore (ok): ${r.reseeds.n}×, last ${when(r.reseeds.at)}: ${r.reseeds.why}` : "",
          r.error ? `last error ${when(r.error_at)}: ${r.error}` : "",
          r.txid ? `txid ${r.txid}` : "", r.secs !== null && r.secs !== undefined ? `${r.secs} s` : ""].filter(Boolean).join("\n");
        return [r.db, res, r.at ? `${when(r.at)} (${longDur(serverNow() - r.at)} ago)` : "—",
          r.by ? `${r.by} · ${r.mode === "integrity_check" ? "full" : "quick"}` : ""];
      }), ""));
      if ((rp.events || []).length) kids.push(table(["Task event", "Why", "Exit"],
        rp.events.map((e) => [when(e.at), [e.why || e.kind, e.kind === "litestream_restarted" ? "" : "hl-bad"],
          e.code === null || e.code === undefined ? "" : e.code]), ""));
    }
    kids.push(el("h3", "hl-sub", "Dongles"));
    for (const x of h.duplicates || []) {        // two dongles, one serial (#242): neither is opened by it
      const dupe = el("p", "notice err", `${x.text} · fix: sudo sizeup-station sdr-serial <index> <new-serial> --dry-run, then without --dry-run`);
      dupe.title = "deploy/station/README.md \"Two dongles, one serial\"";
      kids.push(dupe);
    }
    kids.push(table(["SDR", "Serial", "Plugged in", "Group", "Job", "Running", "Restarts", "Detail"],
      (h.dongles || []).map((x) => [x.name, x.serial, [x.present ? "yes" : "no", x.present ? "" : "hl-bad"], x.group || "",
        x.own ? `${x.job} (own ${x.own})` : x.on ? `${x.job} → ${(h.dongles.find((d) => d.serial === x.on) || {}).name || x.on}` : x.job,
        // (#637) a P25 system held back after dropouts: no fault, until when
        // (#703) out: it opens but streams no audio
        x.noaudio ? ["no audio", "hl-bad", `Opens but streams no audio since ${fmtTime(x.noaudio.since)} (${x.noaudio.job}); replug it, or pick its job once fixed`]
          : x.hold_until && !x.running && x.present ? [`held to ${fmtTime(x.hold_until)}`, "hl-warn", "Held back after dropouts (a flapping dongle); starts by itself then"]
          : [x.job === "Off" ? "—" : x.running ? "yes" : (x.state || "no"), x.job === "Off" ? "dim" : x.running ? "hl-ok" : "hl-bad"],
        x.restarts || 0, [x.ambiguous || (x.held_by ? `held by ${x.held_by.app} (${x.held_by.mode})`
          : x.hold_until && !x.running ? `held back until ${fmtTime(x.hold_until)} after dropouts` : x.detail), x.ambiguous ? "hl-bad" : ""]]),
      h.shared ? "No dongles" : "One per channel (see Channels)"));
    if ((h.groups || []).length) {       // antenna groups (sizeup/radio/groups.py): short of dongles, what doesn't run
      kids.push(table(["Antenna group", "SDRs", "Jobs (priority)", "Not running"], h.groups.map((g) => [g.name,
        [`${g.usable}/${g.sdrs.length}`, g.usable < g.sdrs.length ? "hl-bad" : ""],
        // (#637) a parked job: off on purpose, never "not running"
        [g.jobs.map((j) => ((g.parked || []).includes(j) ? `${j} (parked)` : j)).join(" › "), "",
         (g.parked || []).length ? `Parked (off on purpose): ${g.parked.join(", ")}` : ""],
        [g.short.join(", ") || "—", g.short.length ? "hl-bad" : "dim"]]), ""));
    }
    if ((h.usb || []).length) {
      const dup = new Set((h.duplicates || []).map((x) => x.serial));
      kids.push(table(["Index", "Serial", "Product"], h.usb.map((u) => [`#${u.index}`, [u.serial || "(none)", dup.has(u.serial) ? "hl-bad" : ""],
        u.product || ""]), ""));
    }
    const tk = h.trunk;
    if (tk) {             // the P25 system as a whole (#258): its silence is the alert, one talkgroup's only a hint
      const cc = tk.cc || null;
      kids.push(el("h3", "hl-sub", "P25 trunk"), dl([
        ["Last call (any talkgroup)", tk.last_call ? `${when(tk.last_call)} · ${longDur(tk.quiet_s)} ago` : "none yet",
          tk.quiet_s > tk.window_s ? "hl-bad" : ""],
        ["Alert after", `${longDur(tk.window_s)} silent`
          + (tk.usual_s ? ` · usual gap now ${longDur(tk.usual_s)}` : ` · default (learning: ${tk.gaps} gaps)`)],
        ["Control channel", !cc ? "not reported" : cc.low_since ? `Lost · ${cc.rate ?? 0} msg/s since ${when(cc.low_since)}`
          : cc.rate !== null && cc.rate !== undefined ? `Low · ${cc.rate} msg/s` : "Decoding",
          cc && cc.low_since ? "hl-bad" : cc && cc.rate !== null && cc.rate !== undefined ? "hl-warn" : ""],
        ["Retunes", cc && cc.retunes ? `${cc.retunes} · last ${when(cc.last_retune)}` : ""],
      ]));
      const ps = Object.values(sparks || {}).filter((x) => x.rate && x.rate.some((v) => v !== null));
      if (ps.length && window.SignalChart) {
        const row = el("div", "row hl-sparks");
        for (const x of ps) {
          const now = [...x.rate].reverse().find((v) => v !== null);
          row.append(el("span", "dim small", x.subject), sparkLink(x.subject, SignalChart.spark(x.rate, { lo: 0, title: `${x.subject} decode rate 24 h · now ${now} msg/s` })));
        }
        kids.push(row);
      }
    }
    kids.push(el("h3", "hl-sub", "Channels"), table(["Channel", "MHz", "State", "Last heard", "Quiet for", "Usually within", "Squelch", "Quieting", "24 h", "Restarts", "Hint"],
      (h.channels || []).map((c) => [c.name || c.label, c.mhz || "", [c.word || c.state || "?", stateCls(c.state)],
        c.last_heard ? when(c.last_heard) : "never", c.quiet_s !== null && c.quiet_s !== undefined ? longDur(c.quiet_s) : "",
        c.usual_now_s ? longDur(c.usual_now_s) : c.typical_gap_s ? longDur(c.typical_gap_s) : (c.gaps ? `learning (${c.gaps})` : ""),
        [c.stuck ? `stuck open ${fmtDur(c.open_s)}` : c.open ? `open ${fmtDur(c.open_s)}` : "closed", c.stuck ? "hl-bad" : ""],
        c.quieting_db !== null && c.quieting_db !== undefined ? `${c.quieting_db} dB` : "", chanSpark(c.label), c.restarts || 0, [c.hint || "", c.hint ? "dim" : ""]]),
      "No channels reported"));
    kids.push(el("h3", "hl-sub", "Alert history (24 h)"), table(["Started", "Recovered", "Lasted", "Severity", "Alert", "Where", "Pushed"],
      [...d.alerts.map((a) => [when(a.since), ["not yet", "hl-bad"], longDur(serverNow() - a.since), [a.severity, a.severity === "critical" ? "hl-bad" : "hl-warn"],
        `${a.title}: ${a.text}`, whoText(a.who), a.pushed ? "yes" : "no"]),
      ...(d.history || []).map((a) => [when(a.since), when(a.cleared), longDur((a.cleared || 0) - (a.since || 0)),
        [a.severity, a.severity === "critical" ? "hl-bad" : "hl-warn"], `${a.title}: ${a.text}`, whoText(a.who), a.pushed ? "yes" : "no"])],
      "None in 24 h"));
    // the thresholds, one line; how the trunk's and a channel's silence are judged, in its title
    const thr = el("p", "dim small", `Alert at: silent ${th.silent_min} min · behind ${th.behind_min} min · whisper / trunk-recorder down ${th.down_min} min · `
      + `dongle job down ${Math.round(th.job_grace_s || 60)} s · outbox ${th.outbox_min} min · disk ${th.disk_pct}%`
      + (th.trunk ? ` · P25 silent ${th.trunk.day_min} min (night ${th.trunk.night_min})` : "") + ` · 1 push / ${th.repeat_min} min`);
    const rules = "Each alert is pushed at most once per interval, plus its recovery"
      + (th.settle_min ? ` once clear ${th.settle_min} min (${th.settle_flapping_min} min if back ${th.flap_n}× in 1 h; back sooner: one episode, no push).` : ".")
      + (th.trunk ? ` P25 trunk silent (critical): no call on any talkgroup for ${th.trunk.day_min} min (${th.trunk.night_min} min into the night, 00-06), `
        + `longer when ${th.trunk.factor}× the system's usual gap for that time of day is (learned from ${th.trunk.gaps_min}+ gaps), `
        + `or the control channel lost ${th.trunk.cc_lost_min} min. One channel or talkgroup silent is only a hint` : "")
      + (th.hint ? ` (${th.hint.factor}× its usual gap, at least ${th.hint.min_min} min).` : ".")
      + " A serial two dongles share is critical.";
    if (window.Help && Help.info) thr.append(" ", Help.info(rules, "Alert rules")); else thr.title = rules;
    kids.push(thr);
    card.replaceChildren(...kids);
  }

  // A dongle swapped for a new one (sizeup/radio/replace.py): "New dongle <serial> seen — use it for <jobs>?". Use it
  // moves the gone dongle's jobs (and its place in its antenna group) there; Not now: asked again in 6 h. Several new
  // ones fit and the pairing can't tell: a Use button per new dongle. POST /api/sdr-replace (admins, audited).
  function swapRows(swaps) {
    const box = el("div", "hl-hints");
    for (const o of swaps) {
      const jobs = (o.jobs || []).join(", ") || (o.group ? `group ${o.group}` : "its place");
      const pick = o.pick && o.choices.find((c) => c.serial === o.pick);
      const p = el("p", "notice", pick ? `New dongle ${pick.name || pick.serial} seen — use it for ${jobs}?` : `SDR ${o.name} gone: new dongle for ${jobs}?`);
      p.title = `Replaces SDR ${o.name}` + (o.absent_s ? ` (gone ${longDur(o.absent_s)})` : "") + (o.group ? ` in group ${o.group}` : "")
        + "\n" + o.choices.map((c) => `${c.name && c.name !== c.serial ? `${c.name} (${c.serial})` : c.serial}: ${c.product || "?"}${c.tuner ? `, ${c.tuner}` : ""}`).join("\n");
      for (const c of pick ? [pick] : o.choices) {
        p.append(" ", swapBtn(pick ? "Use it" : `Use ${c.name || c.serial}`, { missing: o.missing, new: c.serial },
          `${jobs} to SDR ${c.name || c.serial}`));
      }
      p.append(" ", swapBtn("Not now", { missing: o.missing, action: "not_now" }, "Asked again in 6 h"));
      box.append(p);
    }
    return box;
  }

  function swapBtn(label, body, title) {
    const btn = el("button", "", label);
    btn.type = "button";
    btn.title = title;
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        const res = await fetch("/api/sdr-replace", { method: "POST", headers: { "Content-Type": "application/json" },
                                                       body: JSON.stringify(body) });
        const d = await res.json().catch(() => ({}));
        btn.title = res.ok ? "Done" : (d.error || `HTTP ${res.status}`);
        if (res.ok) { btn.textContent = "Done"; poll(); } else {
          btn.disabled = false;
          if (window.UI && UI.toast) UI.toast(btn.title, "err");
        }
      } catch (e) { btn.title = String(e); btn.disabled = false; }
    });
    return btn;
  }

  // A station event the hub refused for good, stuck (no more tries) or an alarm delivered too late: the station drops
  // them (POST /api/cad/health/dismiss: a quarantine_dismiss call; who pressed it is audited on the hub). Admins only.
  function dismissBtn(a) {
    const btn = el("button", "", "Dismiss");
    btn.title = `Drop the station's stuck / late ${a.dismiss} event(s) (sizeup-station quarantine shows them)`;
    btn.addEventListener("click", async () => {
      if (!confirm(`Dismiss ${a.title}?\nThe station drops these ${a.dismiss} event(s); the hub never gets them.`)) return;
      btn.disabled = true;
      try {
        const res = await fetch("/api/cad/health/dismiss", { method: "POST",
          headers: { "Content-Type": "application/json", "X-Sizeup-Action": "dismiss" },
          body: JSON.stringify({ kind: a.dismiss }) });
        const d = await res.json().catch(() => ({}));
        btn.title = res.ok ? `Dismissed ${d.dismissed || 0}` : (d.error || `HTTP ${res.status}`);
        if (res.ok) btn.textContent = "Dismissed";
        else btn.disabled = false;
      } catch (e) { btn.title = String(e); btn.disabled = false; }
    });
    return btn;
  }

  // An incident source stopped itself (#301, e.g. a login it won't retry): its reset() on the station, admins only
  // (POST /api/sources/reset: a sources_reset job; who pressed it is logged on the hub). Only while it is failing.
  function resetRow(failing) {
    const r = el("div", "row");
    for (const x of failing) {
      const name = x.label || x.source;
      const btn = el("button", "", `Reset ${name}`);
      btn.title = (x.reason || "failing") + (/refused versions 24 h/.test(x.reason || "")
        ? ". A reset from the hub keeps the refused versions and never resends a refused password; it lifts other "
          + "stops, or tries a new version once. 3 refused in 24 h: only a reset at the station clears them" : "");
      btn.addEventListener("click", async () => {
        // versions the county refused in 24 h (the adapter's Health): a Reset from here keeps them, and is one more
        // log-on on the shared account: said, and confirmed explicitly (the server asks for it too)
        const m = /refused versions 24 h: (\d+)/.exec(x.reason || "");
        const refused = m ? Number(m[1]) : 0;
        const ask = refused ? `Reset ${name}?\n${refused} refused in 24 h: a refused password isn't resent. Save a new one first.`
          : `Reset ${name} on the station?\n${x.reason || "failing"}`;
        if (!confirm(ask)) return;
        btn.disabled = true;
        let msg;
        try {
          const res = await fetch("/api/sources/reset", { method: "POST",
                                                           headers: { "Content-Type": "application/json", "X-Sizeup-Action": "reset" },
                                                           body: JSON.stringify({ source: x.source, confirm_refused: refused > 0 }) });
          const d = await res.json().catch(() => ({}));
          msg = res.ok ? (d.result || "Reset asked") : (d.error || `HTTP ${res.status}`);
        } catch (e) { msg = String(e); }
        btn.disabled = false;
        btn.title = msg;
        r.append(el("span", "dim small", msg));
      });
      r.append(btn);
    }
    return r;
  }

  function say(text) {               // not the hub, or not an admin: one line, no poll
    if (card) card.replaceChildren(el("p", "empty", text));
  }

  async function poll() {
    clearTimeout(timer);
    timer = null;
    if (busy || !isOpen()) return;         // (one in flight schedules the next)
    busy = true;
    let again = true;
    try {
      const r = await fetch("/api/cad/health", { headers: { Accept: "application/json" } });
      if (r.status === 403) { again = false; say("Admins only"); }
      else if (r.status === 404 || r.status === 409) { again = false; say("On the hub only"); }
      else if (r.ok) { last = await r.json(); await loadSparks(); render(last); }
    } catch (_) { /* the next poll tries again */ }
    busy = false;
    if (again && isOpen()) timer = setTimeout(poll, POLL_MS);
  }

  // The links to what goes with it: the push topics, Amazon Transcribe's row in Data sources, the receivers.
  function links() {
    const r = el("div", "row");
    for (const [text, href, title] of [
      ["Push notifications", "#settings/platform/alerts", "Where these alerts are pushed: the status topic (Settings > Platform > Alerts)"],
      ["Amazon Transcribe", "#settings/platform/data/transcribe", "Its row in Data sources: the last answer, the breaker, Try AWS now"],
      ["Data sources", "#settings/platform/data", "Every data pull the hub keeps"],
      ["Receivers", "#settings/platform/stations/receivers", "The Station row and the station's radios (Settings > Platform > Stations)"]]) {
      const a = el("a", "nav", text);
      a.href = href;
      a.title = title;
      r.append(a);
    }
    return r;
  }

// ---- the hub's own CPU (#425, sizeup/perf.py) ---------------------------------------------------------
  // GET /api/cad/perf (admins): CPU by thread over the last minute, 1 h and since the start, as shares of the task's
  // CPU; "Profile 30 s" (POST /api/cad/perf/profile) samples every thread's stack and lists the functions the CPU
  // went to. Its own card and poll (the numbers change once a minute), so a profile's answer stays on screen.
  const PERF_POLL_MS = 20000, PERF_ROWS = 12, PERF_FNS = 15;
  let perfCard = null, perfTimer = null, perfLast = null, perfBusy = false, profile = null, profiling = false, profileSaid = "";

  function renderPerf() {
    if (!perfCard || !perfLast) return;
    const d = perfLast, w = d.windows || {}, p = d.process || {}, v = d.vcpu, k = v ? 1 / v : 1;
    const share = (x) => (x === null || x === undefined ? "—" : `${(x * k).toFixed(1)}%`);
    const cell = (x) => { const td = el("td", `num${x * k >= 10 ? " hl-warn" : x ? "" : " dim"}`, share(x)); td.title = `${x}% of one core`; return td; };
    const now = w.now || {}, mb = (n) => (n ? `${Math.round(n / 1048576)} MB` : "—");
    const head = el("div", "card-head");
    const chip = el("span", `chip ${now.core * k >= 90 ? "hl-bad" : now.core * k >= 60 ? "hl-warn" : "hl-ok"}`, d.ticks ? share(now.core) : "—");
    chip.title = v ? `Last minute, of the task's ${v} vCPU (${now.core}% of one core)` : "Last minute, of one core";
    const facts = el("span", "dim small", [`up ${longDur(d.uptime_s)}`, mb(p.rss || p.rss_peak), `${p.threads} threads`,
      p.fds !== null && p.fds !== undefined ? `${p.fds} files` : "", `GC ${share((w.h1 || {}).gc)}`].filter(Boolean).join(" · "));
    facts.title = `Memory: resident${p.rss ? "" : " (peak)"}. Files: open descriptors. GC: the collector's share over 1 h `
      + `(${(p.gc || {}).collections || []} collections, longest ${(p.gc || {}).max_ms} ms)`;
    const btn = el("button", "", profiling ? "Profiling…" : "Profile 30 s");
    btn.disabled = profiling;
    btn.title = "Sample every thread's stack for 30 s, 25 times a second, weighted by the CPU each used. "
      + "Costs about a tenth of the task's CPU while it runs. One at a time";
    btn.addEventListener("click", runProfile);
    head.append(el("h2", "", "Hub CPU"), chip, el("span", "spacer"), facts, btn);
    const kids = [head];
    const t = table(["Thread", "Now", "1 h", "Since start"], [], d.ticks ? "No CPU used" : "First reading in a minute");
    const th = t.querySelectorAll("th");
    th[0].title = "Threads by name; request threads together as http, the state streams as http-stream";
    th[1].title = `Last minute. Share of ${v ? `the task's ${v} vCPU` : "one core"}; hover a value for its share of one core`;
    th[2].title = "Last hour";
    th[3].title = `Since the hub started (${when(d.started)}). Higher now than since the start: it grew with uptime`;
    const rows = (d.threads || []).filter((r) => r.now || r.h1 || r.boot >= 0.05).slice(0, PERF_ROWS);
    if (rows.length) {
      const body = t.querySelector("tbody");
      body.replaceChildren();
      const all = el("tr");
      all.append(el("td", "", "All"), cell(now.core), cell((w.h1 || {}).core), cell((w.boot || {}).core));
      body.append(all);
      for (const r of rows) {
        const tr = el("tr");
        tr.append(el("td", "mono", r.live > 1 ? `${r.name} ×${r.live}` : r.name), cell(r.now), cell(r.h1), cell(r.boot));
        body.append(tr);
      }
    }
    kids.push(t);
    const lag = Object.entries(d.lag || {});     // #986: the clips' lag from their air start, last hour, by source kind
    if (lag.length) {
      const cell2 = (x) => (x && x.p50 !== null ? [`${x.p50} / ${x.p90}`, "num", `${x.n} clips${x.late ? `, ${x.late} late` : ""}`]
        : ["—", "num dim", x && x.late ? `${x.late} late` : ""]);
      const lt = table(["Audio lag 1 h", "Length", "Air→hub", "End→hub", "Air→playable", "Air→first play"],
        lag.map(([kind, r]) => [[kind, "mono"], cell2(r.dur), cell2(r.air_hub), cell2(r.end_hub), cell2(r.audio), cell2(r.play)]), "");
      const lth = lt.querySelectorAll("th");
      lth[0].title = "Seconds, median / p90, over the last hour, by source. Over 10 min (a backlog): late, left out";
      lth[1].title = "Clip length (end − air start): why Air→hub exceeds End→hub by about this";
      lth[2].title = "From air start → its event applied on the hub";
      lth[3].title = "From clip end (close on the station) → its event applied on the hub: the upload itself";
      lth[4].title = "From air start → its audio stored (playable)";
      lth[5].title = "From air start → the first browser fetch of its audio, within 2 min of playable (includes the player's queue)";
      kids.push(lt);
    }
    const lv = d.live;       // #1027: the live-audio relay (sizeup/cloud/liveaudio.py): posts, chunks, streams, stops
    if (lv && (lv.wanted || lv.listeners || lv.gets_open || Object.keys(lv.stations || {}).length)) {
      const sum = (o, ks) => ks.reduce((n, k) => n + ((o || {})[k] || 0), 0);
      const drops = ["unwanted", "record_off", "cap", "after_end", "bad", "other"].map((k) => "drop_" + k);
      const stops = ["unwanted", "record_off", "cap", "after_end", "bad", "other"].map((k) => "stop_" + k);
      const ago = (x) => (x === null || x === undefined ? "—" : longDur(Math.round(x)));
      const lrows = Object.entries(lv.stations || {}).map(([name, r]) => {
        const h = r.h1 || {}, last = r.posts_per_min[r.posts_per_min.length - 1];
        const hot = r.last_post_age_s !== null && r.last_post_age_s < 15 && !lv.wanted;     // posting with nobody listening
        return [[name, "mono"], [String(last), hot ? "num hl-warn" : "num", `Posts per minute, last 5: ${r.posts_per_min.join(", ")}`],
          [ago(r.last_post_age_s), hot ? "num hl-warn" : "num dim", ""],
          [String(h.relayed || 0), "num", ""],
          [String(sum(h, drops)), "num dim", drops.map((k) => `${k.slice(5)} ${h[k] || 0}`).join(", ")],
          [`${h.created || 0} / ${h.end_clip || 0}·${h.end_dropped || 0}·${h.end_lost || 0}`, "num", "Created / ended: clip · dropped · lost"],
          [String(sum(h, stops)), "num dim", stops.map((k) => `${k.slice(5)} ${h[k] || 0}`).join(", ")]];
      });
      const ltab = table(["Live 1 h", "Posts/min", "Last post", "Relayed", "Dropped", "Streams", "Stop"], lrows, "No live posts");
      const lth = ltab.querySelectorAll("th");
      lth[0].title = `Wanted channels ${lv.wanted}${lv.wanted_changed_age_s === null ? "" : `, changed ${ago(lv.wanted_changed_age_s)} ago`}; `
        + `${lv.listeners} listening, ${lv.gets_open} streams open. With none wanted a station should post nothing`;
      lth[1].title = "POST /api/station/live in the last minute (amber: posting with no channel wanted)";
      lth[2].title = "Since the station's last live post";
      lth[3].title = "Chunks relayed, last hour";
      lth[4].title = "Chunks dropped, last hour; hover a value for the reasons";
      lth[5].title = "Streams created / ended as clip · dropped · lost, last hour";
      lth[6].title = "Streams the hub told the station to stop, last hour";
      kids.push(el("p", "dim small", `Live: ${lv.wanted} wanted · ${lv.listeners} listening · ${lv.gets_open} open`), ltab);
    }
    if (profileSaid) kids.push(el("p", "notice", profileSaid));
    if (profile && !profile.error) {
      const o = profile.overhead || {};
      const sub = el("h3", "hl-sub", `Profile ${when(profile.started)} · ${Math.round(profile.seconds)} s · ${Math.round(profile.cpu_ms)} ms CPU`);
      sub.title = `${profile.samples} samples at ${profile.hz} Hz; the profiler itself used ${o.core_pct}% of one core`
        + (d.vcpu ? ` (${(o.core_pct / d.vcpu).toFixed(1)}% of the task's ${d.vcpu} vCPU)` : "");
      const fold = el("a", "nav", "Folded stacks");
      fold.href = "/api/cad/perf/profile?format=folded";
      fold.target = "_blank";
      fold.rel = "noopener";
      fold.title = "For a flame graph (flamegraph.pl, speedscope): thread;caller;…;function microseconds";
      const ft = table(["Function", "Self ms", "Self", "With callees"], [], "No CPU used");
      const cum = new Map((profile.cumulative || []).map((x) => [x.fn, x.pct]));
      const fr = (profile.self || []).slice(0, PERF_FNS);
      if (fr.length) {
        const body = ft.querySelector("tbody");
        body.replaceChildren();
        for (const x of fr) {
          const tr = el("tr");
          tr.append(el("td", "mono", x.fn), el("td", "num", x.ms.toFixed(0)), el("td", "num", `${x.pct}%`),
            el("td", "num dim", cum.has(x.fn) ? `${cum.get(x.fn)}%` : "—"));
          body.append(tr);
        }
      }
      const fth = ft.querySelectorAll("th");
      fth[1].title = "CPU in the function itself (and the C code it calls)";
      fth[3].title = "CPU in the function and everything it calls, of the profile's CPU";
      const by = el("p", "dim small", (profile.threads || []).slice(0, 8).map((x) => `${x.thread} ${x.pct}%`).join(" · "));
      by.title = "The profile's CPU by thread";
      kids.push(sub, by, ft, fold);
    }
    perfCard.replaceChildren(...kids);
  }

  async function runProfile() {
    if (profiling) return;
    profiling = true;
    profileSaid = "";
    renderPerf();
    try {
      const r = await fetch("/api/cad/perf/profile", { method: "POST", headers: { "Content-Type": "application/json" },
                                                       body: JSON.stringify({ seconds: 30 }) });
      const d = await r.json().catch(() => ({}));
      if (r.ok && r.status === 200 && !d.error) profile = d;
      else profileSaid = d.error || (d.running ? "Still running" : `HTTP ${r.status}`);
    } catch (e) { profileSaid = String(e); }
    profiling = false;
    renderPerf();
  }

  async function pollPerf() {
    clearTimeout(perfTimer);
    perfTimer = null;
    if (perfBusy || !isOpen()) return;
    perfBusy = true;
    let again = true;
    try {
      const r = await fetch("/api/cad/perf", { headers: { Accept: "application/json" } });
      if (r.status === 403 || r.status === 404 || r.status === 409) { again = false; if (perfCard) perfCard.hidden = true; }
      else if (r.ok) { perfLast = await r.json(); renderPerf(); }
    } catch (_) { /* the next poll tries again */ }
    perfBusy = false;
    if (again && isOpen()) perfTimer = setTimeout(pollPerf, PERF_POLL_MS);
  }

  // settings.js, every render of Settings > Platform > Health (admins): the section in place (once), then the poll.
  function mount(node) {
    if (panel !== node || !card || !node.contains(card)) {
      panel = node;
      card = el("div", "card s-card hl-card");
      card.append(el("div", "loading", "Loading…"));
      node.replaceChildren(...sHead("Health", "The station's health and the hub's own checks (Amazon Transcribe and its "
        + "monthly limit): what is wrong now, since when and where, then the station, its programs, dongles and channels, "
        + "and 24 h of alerts with when each recovered. Each alert and its recovery are pushed to the status topic "
        + "(Push notifications). Admins only: nobody else sees these, on the console or the wall board."), links(), card);
      perfCard = el("div", "card s-card hl-card");
      node.append(perfCard);
    }
    if (last) render(last);
    renderPerf();
    poll();
    pollPerf();
  }

  document.addEventListener("visibilitychange", () => { if (isOpen() && !timer) poll(); if (isOpen() && !perfTimer) pollPerf(); });
  return { mount, render };
})();
window.StationHealth = StationHealth;
