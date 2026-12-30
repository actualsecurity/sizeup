// A pre-alert's More info page (/cad#prealert/<kind>/<id>; kind airport | intel | phone | radio): its context bundle (GET
// /api/cad/prealerts/<kind>/<id>, sizeup/context_bundle.py), the same data the inference layer reads. Why it fired,
// the transmissions with their audio (cad.js radioRow: the CAD's own row and player; "Audio expired" once the hub
// let it go), the channels around it, the place on a small map, site history, what is open near it now, the outcome.
// Terse: the reasons are in the hovers; a section with nothing says why in one line.
// phone (the ring, the incoming page) and radio (possible incoming) have a short page (#1624): what happened, what was
// heard with its audio, the outcome and its event.
//
//   PrealertInfo.href(kind, id)   "#prealert/intel/12" (the cards' More info; the push's link: context_bundle.page_url)
//   PrealertInfo.open(rest)       route() with what follows "#prealert/"; close() when the hash moves on; reload()
//                                 its Refresh (cad.js)
//   PrealertInfo.render(bundle)   idempotent: a section is redrawn only when its data changed (scroll, the map's view
//                                 and what is playing are kept), so a later PR can poll the bundle's cursor or stream
//                                 the event's updates into #pi-updates (above the bundle) and call it again
//
// Uses cad.js's helpers (el, $, show, api, radioRow, fmtTime, openFromRecords, cad.scene) and map-style.js's
// buildMapStyle: loaded after them. Its classes are .pi-* (.sv-* is Search's, .stv-* street view's).
"use strict";

window.PrealertInfo = (() => {
  const KINDS = ["airport", "intel", "phone", "radio"];
  const st = { key: "", seq: 0, data: null, sigs: {}, map: null, mapReady: false, framed: "", waiting: 0 };
  // (a negative intel id: another pre-alert's row among the intel events: an airport one's minus its own id,
  // sizeup/intel/airrows.py; a phone's and a possible incoming's in their own ranges, prerows.py PHONE and RADIO)
  const PHONE = 1e12, RADIO = 2e12;
  function href(kind, id) {
    if (kind !== "intel" || id >= 0) return `#prealert/${kind}/${id}`;
    const n = -id;
    return n > RADIO ? `#prealert/radio/${n - RADIO}` : n > PHONE ? `#prealert/phone/${n - PHONE}` : `#prealert/airport/${n}`;
  }
  function parse(rest) {
    const m = /^(airport|intel|phone|radio)\/(\d{1,9})$/.exec(String(rest || "").replace(/[?#].*$/, ""));
    return m ? { kind: m[1], id: Number(m[2]) } : null;
  }
  const tz = () => (cadNow().scene && cadNow().scene.timezone) || "America/New_York";
  const day = (unix) => (unix ? new Intl.DateTimeFormat("en-US", { timeZone: tz(), year: "2-digit", month: "2-digit",
    day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(new Date(unix * 1000)).replace(",", "") : "");
  const tm = (unix) => (typeof fmtTime === "function" ? fmtTime(unix, true) : day(unix));
  const pct = (x) => `${Math.round((x || 0) * 100)}%`;
  const STATUS = { open: "Open", accepted: "Accepted", dismissed: "Dismissed", expired: "Expired", ended: "Ended" };

  // ---- open / close (cad.js route) ---------------------------------------------------------------------------------
  async function open(rest) {
    const p = parse(rest);
    const key = p ? `${p.kind}/${p.id}` : "";
    if (key !== st.key) { stopFollow(); st.key = key; st.data = null; st.sigs = {}; st.framed = ""; st.trails = []; st.air = null; st.trailKey = ""; stopPoll(); clear(); }
    // read on a new id only; an airport pre-alert's: its twin event's, once the bundle names it (render)
    if (window.IntelNotes && !(p && p.kind === "airport" && st.data)) IntelNotes.mount($("#pi-notes"), p && p.kind === "intel" ? p.id : null);
    if (!p) return fail("No such pre-alert");
    const seq = ++st.seq;
    try {
      const d = await api("GET", `/api/cad/prealerts/${p.kind}/${p.id}`);
      if (seq === st.seq) render(d);
    } catch (e) {
      if (seq !== st.seq) return;
      fail(e.message);
      if (st.data) follow(st.data);               // a failed re-read is tried again
    }
  }
  // left: nothing of it is kept, so on return all is read again and nothing says "Live" before a fresh answer
  function close() {
    st.seq++; st.visit = (st.visit || 0) + 1; stopPoll(); stopFollow();
    st.key = ""; st.data = null;
    if (st.spot) st.spot.set(null);
    show($("#pi-mapbox"), false);
    clear();
  }
  // the radio after an airport pre-alert: read again while more may come and the page is on screen
  const FOLLOW_MS = 15000, HEAD = 20;
  function stopFollow() { if (st.follow) { clearTimeout(st.follow); st.follow = 0; } }
  function follow(d) {
    if (!(st.key && ((d.radio && d.radio.open) || d.open))) { stopFollow(); return; }   // (only the page opened on one: reload() reads it)
    if (st.follow) return;                        // one pending: a redraw (a live trail's, every 2 s) never puts it off
    st.follow = setTimeout(() => {
      st.follow = 0;
      if (document.hidden || $("#prealert-view").hidden) follow(d); else reload();
    }, FOLLOW_MS);
    if (st.follow && st.follow.unref) st.follow.unref();      // (under node: never what keeps it running)
  }
  function reload() { if (st.key) open(st.key); }

  function fail(msg) {
    const n = $("#pi-error");
    n.textContent = msg;
    show(n, true);
  }
  function clear() {
    for (const id of SECTIONS) { const n = $(`#${id}`); if (n) { n.replaceChildren(); show(n, false); } }
    setTextIf($("#pi-title"), "");
    $("#pi-chips").replaceChildren();
    show($("#pi-error"), false);
  }
  function setTextIf(n, t) { if (n && n.textContent !== t) n.textContent = t; }

  // ---- building blocks ---------------------------------------------------------------------------------------------
  function head(title, extra, tip) {
    const h = el("div", "sec-head");
    const t = el("h3", "", title);
    if (tip) t.title = tip;
    h.append(t);
    if (extra) h.append(el("span", "dim small", extra));
    return h;
  }
  const none = (why) => el("div", "pi-none dim small", why || "None");
  function dl(rows) {
    const d = el("dl", "pi-dl");
    for (const [k, v, tip] of rows) {
      if (v === "" || v === null || v === undefined) continue;
      const dt = el("dt", "", k), dd = el("dd");
      if (tip) dd.title = tip;
      if (Array.isArray(v)) dd.append(...v); else dd.append(v);
      d.append(dt, dd);
    }
    return d;
  }
  function chips(words, cls = "chip") { return words.map((w) => el("span", cls, w)); }
  function incLink(inc, tip) {
    const b = el("button", "mini pi-inc", `${inc.number || `#${inc.id}`} · ${inc.type || "?"}${inc.subtype ? `/${inc.subtype}` : ""}`);
    b.type = "button";
    b.title = tip || `${inc.address || ""}\nOpen the event`.trim();
    b.addEventListener("click", () => { if (typeof openFromRecords === "function") openFromRecords(inc.id); });
    return b;
  }
  // a transmission: the CAD's own row (play, or "Audio expired"; time, unit, channel, the whole transcript)
  // scope: the list's own ("pi-heard", "pi-around"): one transmission in both lists keeps a menu each (txMenu's key)
  function tx(t, scope) {
    const row = { kind: "radio", start: t.start, end: t.end, ...t };
    const li = typeof radioRow === "function" ? radioRow(row, { scope }) : el("li", "rt", t.shown || t.text);
    li.classList.add("pi-tx");
    if (t.evidence) li.classList.add("pi-ev");
    if (t.context) { li.classList.add("pi-ctx"); li.title = "Heard just before the one that matched"; }
    if ((t.matched || []).length) {
      const m = el("div", "pi-hit small", `Matched: ${t.matched.join(" · ")}`);
      m.title = "The words (or the rule's phrases) that matched in this transmission";
      li.append(m);
    }
    if ((t.rules || []).length) {
      const r = el("div", "pi-rules dim small", t.rules.map((x) => `${x.id} ${x.weight}`).join(" · "));
      r.title = "Rules that hit this transmission, with their weights";
      li.append(r);
    }
    if (t.kept) li.append(el("div", "pi-kept dim small", t.kept));
    return li;
  }
  // newest at the top, as every console list (the bundle's own order is oldest first): by air start; a row without
  // one (gone from the radio log) stays next to the one it followed
  function newestFirst(items) {
    let last = -Infinity;
    const keyed = items.map((t, i) => {
      if (typeof t.start === "number") last = t.start;
      return { t, i, at: last };
    });
    return keyed.sort((a, b) => b.at - a.at || b.i - a.i).map((x) => x.t);
  }
  function txList(items, scope) {
    const ol = el("ol", "list log radio-log pi-txs");
    ol.append(...newestFirst(items).map((t) => tx(t, scope)));
    return ol;
  }

  // ---- the sections ------------------------------------------------------------------------------------------------
  // what came after an airport pre-alert raised (context_bundle radio_after): its channel, where it moved, its event's
  const HOW = { said: "Said on the air", event: "Its event's radio" };
  function after(d) {
    const r = d.radio;
    if (!r) return [];
    const items = r.items.filter((t) => !t.evidence).map((t) => ({ ...t, channel: t.channel || t.channel_name }));
    const bits = [`${items.length} tx`];
    if (r.following && !r.ended) bits.push(`following ${r.following.channel}`);
    if (r.ended) bits.push(`${r.ended.words} ${tm(r.ended.at)}`);
    if (r.capped) bits.push("cut");
    const kids = [head("Since", bits.join(" · "), "Heard after it was raised: on its channel until it ended or moved, and its event's radio")];
    if (r.moved) {
      const m = el("div", "pi-sibs small", `Moved to ${r.moved.channel} ${tm(r.moved.at)}`);
      m.title = HOW[r.moved.how] || "";
      kids.push(m);
    }
    if (r.capped && items.length > HEAD) {                      // the cut, where it is (context_bundle RADIO_HEAD)
      const cut = el("div", "dim small", "… earlier ones left out …");
      cut.title = `The first ${HEAD} after it and the newest are shown`;
      kids.push(txList(items.slice(HEAD), "pi-after"), cut, txList(items.slice(0, HEAD), "pi-after-first"));
    } else kids.push(items.length ? txList(items, "pi-after") : none("Nothing since"));
    return kids;
  }
  const SECTIONS = ["pi-after", "pi-why", "pi-trigger", "pi-around", "pi-site", "pi-aircraft", "pi-place", "pi-now", "pi-outcome"];

  // the local model's answer (sizeup/intel/backing.py) when it raised or noted this event: what, how sure, why
  function localModel(m) {
    if (!m) return "";
    // the reason may be cut at its maxLength (120) mid-word by the hub: shown with an ellipsis, never parsed
    const reason = m.reason && m.reason.length >= 120 ? `${m.reason}…` : m.reason;
    return [m.category, pct(m.confidence), m.used === "evidence" ? "evidence only" : "", reason].filter((x) => x).join(" · ");
  }
  function why(d) {
    const w = d.why, s = d.summary;
    const rules = (w.rules || []).map((r) => {
      const c = el("span", "chip", r.weight !== undefined && r.weight !== null ? `${r.id} ${r.weight}` : r.id);
      if (r.rev) c.title = `Rule ${r.id}, revision ${r.rev}, weight ${r.weight}`;
      return c;
    });
    const score = d.event.kind === "intel"
      ? `what ${pct(w.score.what)} · where ${pct(w.score.where)} (${w.score.precision}${w.score.confirmed ? "" : ", unconfirmed"})`
      : `what ${pct(w.score.confidence)}` + (w.score.pushed !== undefined && w.score.pushed !== null ? ` · pushed at ${pct(w.score.pushed)}` : "");
    const kids = [head("Why"), dl([
      ["Rules", rules.length ? rules : "", w.ruleset_hash ? `Rule set ${w.ruleset_hash}` : ""],
      ["Matched", (w.matched || []).length ? [...chips(w.matched, "chip pi-word"), ...(w.rules_changed ? [el("span", "warn small", "rules changed")] : [])]
        : (w.phrases_hidden ? "rule phrases: admins" : ""),
        w.phrases_hidden ? "The rules' phrases are for admins"
          : w.matched_from ? `Phrases found again with the ${w.matched_from}` + (w.rules_changed ? `; the rules changed since it fired (rule set ${w.ruleset_hash})` : "")
          : "Words heard that the rules matched"],
      ["Score", score, d.event.kind === "intel" ? "WHAT: how sure it is this kind of call; WHERE: how sure the place is" : "The pre-alert's own confidence (not the aircraft match's)"],
      ["Talkers", (w.talkers || {}).line || "", "Who said it and the dispatch that answered (Settings > App > Radio labels); their town is the place when none was heard"],
      ["Mode", s.mode || "", "off · shadow (counted only) · log · map · push"],
      ["Model", s.suggested ? `${s.suggested}?` : "", "The model's reading, not the rules': never pushed"],
      ["Local model", localModel(w.model), w.model ? `${w.model.backend}: ${w.model.model || "?"} ${w.model.model_version || ""}`.trim()
        + (w.model.weapon && w.model.weapon !== "none" ? ` · weapon ${w.model.weapon}` : "") + (w.model.in_progress ? " · in progress" : "") : ""],
    ])];
    if (!rules.length && !(w.matched || []).length && w.empty) kids.push(none(w.empty));
    if ((s.lines || []).length) kids.push(dl(s.lines.map(([k, v]) => [k, v])));
    return kids;
  }
  function trigger(d) {
    const t = d.trigger;
    return [head("Heard", `${t.items.length} tx`, "The transmissions that raised it"), t.items.length ? txList(t.items, "pi-heard") : none(t.empty)];
  }
  function around(d) {
    const b = d.before_after;
    const span = `±${Math.round((b.window_s || 0) / 60)} min` + ((b.channels || []).length ? ` · ${b.channels.join(", ")}` : "")
      + ((b.related_channels || []).length ? ` + ${b.related_channels.join(", ")}` : "")
      + (b.capped && (b.capped.before || b.capped.after) ? " · nearest 30 each side" : "");
    return [head("Timeline", span, "Everything on the same channels (and their talkgroup group) around it; the ones that raised it marked"),
      ...others(d.siblings), b.items.length ? txList(b.items, "pi-around") : none(b.empty)];
  }
  // the other calls on its source in its window (intel: context_bundle siblings): its events, each a link to its own
  // More info, and the calls that are no event (a dispatch console's, in the Timeline below)
  function others(sb) {
    const items = (sb && sb.items) || [], calls = (sb && sb.calls) || [];
    const n = items.length + calls.length;
    if (!n) return [];
    const line = el("div", "pi-sibs small", `${n}${sb.truncated ? "+" : ""} other call${n === 1 ? "" : "s"} in this window: `);
    line.title = `Other calls on this channel within ±${Math.round((sb.window_s || 0) / 60)} min of this one`;
    const parts = [...items.map((x) => [x.at, () => {
      const a = el("a", "pi-sib", `${x.label || x.category} ${tm(x.at)}`);
      a.href = href("intel", x.id);
      a.title = `#${x.id}: its More info`;
      return a;
    }]), ...calls.map((c) => [c.at, () => {
      const t = el("span", "pi-sib", `${c.consoles.join(" · ")} ${tm(c.at)}`);
      t.title = `${c.n} console tx, no event (in the Timeline)`;
      return t;
    }])].sort((a, b) => a[0] - b[0]);
    parts.forEach(([, make], i) => { if (i) line.append(" · "); line.append(make()); });
    return [line];
  }
  function place(d) {
    const p = d.place;
    const kids = [head("Place")];
    if (p.empty) kids.push(none(p.empty));             // (a point may still show: the airport's or the aircraft's)
    const pt = p.point;
    const c = p.corrected;                            // a note's picked place (intel-notes.js): apart from the engine's
    kids.push(dl([
      ["Where", p.label ? `${p.label}${pt && pt.approx ? " ?" : ""}` : "", pt ? `${pt.lat}, ${pt.lon}${pt.radius_m ? ` within ${Math.round(pt.radius_m)} m` : ""}${pt.approx ? ": approximate" : ""}` : ""],
      ["Corrected", c ? el("span", "pi-fixed", c.where || c.label) : "", c ? [`${c.lat}, ${c.lon} · ${c.precision}`,
        c.heard ? `heard "${c.heard}"` : "", `note by ${c.by} ${tm(c.at)}`].filter(Boolean).join(" · ") : ""],
      ["Basis", p.basis && p.basis !== p.label ? p.basis : ""],
      ["Heard", (p.phrases || []).join("; ")],
      ["Or", (p.alts || []).map((a) => a.label).join("; "), "Other readings of the words"],
    ]));
    const nb = p.nearby || {};
    const pp = ((nb.preplan || {}).items || []).filter((x) => !among(x));      // (the others: among the site notes)
    if (pp.length) kids.push(dl([["Pre-plan", pp.map(pointText).join(" · "), "Pre-plan points at this building"]]));
    const cams = (nb.cameras || {}).items || [];
    if (cams.length) kids.push(dl([["Cameras", cams.map((c) => `${c.name} (${c.km} km)`).join(" · ")]]));
    return kids;
  }
  // as a call has them (#1478): a point is called what it is there; High (the address's own) is red and first, then
  // its hazard points, then the other notes, then another address's
  const high = (x) => x.priority === 1 && !x.at_address;
  const among = (x) => high(x) || x.kind === "hazard";          // listed with the notes, as on a call
  const kindWord = (k) => (window.Preplan && Preplan.KINDS[k]) || k;
  const pointText = (x) => [kindWord(x.kind), x.label, x.at_address ? `At ${x.at_address}` : ""].filter(Boolean).join(" · ");
  const noteText = (n) => [n.at_address ? `At ${n.at_address}` : "",
    `${window.AddrHistory ? AddrHistory.title(n.category) : n.category}: ${n.text}`].filter(Boolean).join(" · ");
  function siteNotes(d) {
    const notes = ((d.site_history.notes || {}).items || []);
    const points = ((((d.place || {}).nearby || {}).preplan || {}).items || []).filter(among);
    const row = (text, cls) => el("div", `pi-note small${cls}`, text);
    const note = (n) => row(noteText(n), high(n) ? " p1" : "");
    const point = (x) => row(pointText(x), high(x) ? " p1" : " plain");
    const own = (x) => !x.at_address;
    return [...notes.filter(high).map(note), ...points.filter(high).map(point),
            ...points.filter((x) => own(x) && !high(x)).map(point), ...notes.filter((n) => own(n) && !high(n)).map(note),
            ...notes.filter((n) => !own(n)).map(note), ...points.filter((x) => !own(x)).map(point)];
  }
  function site(d) {
    const s = d.site_history;
    const kids = [head("Site history", s.site ? `${s.site}${s.unconfirmed ? " · unconfirmed place" : ""}` : "",
      "Earlier calls at this address or site (5 years), its earlier pre-alerts and its site notes"
      + (s.unconfirmed ? "\nUnconfirmed place: the words didn't confirm it, but it was the only reading and a sure one" : ""))];
    const calls = s.calls || { items: [] };
    if (calls.items.length) {
      const ol = el("ol", "list pi-calls");
      for (const c of calls.items) {
        const li = el("li", "pi-call");
        const top = el("div", "pi-call-head");
        top.append(incLink(c), el("span", "dim small", [day(c.created_at), c.disposition, (c.units || []).join(" ")].filter(Boolean).join(" · ")));
        li.append(top);
        if (c.remarks) li.append(el("div", "pi-remarks small", c.remarks));
        for (const m of c.comments || []) li.append(el("div", "pi-cmt small", `${day(m.at)} ${m.by ? `${m.by}: ` : ""}${m.text}`));
        ol.append(li);
      }
      kids.push(ol);
      if (calls.capped) kids.push(el("div", "dim small", `${calls.items.length} of ${calls.total}`));
    } else kids.push(none(calls.empty));
    const pa = s.prealerts || { items: [] };
    if (pa.items.length) {
      kids.push(el("h4", "pi-sub", "Earlier pre-alerts"));
      const ol = el("ol", "list pi-prior");
      for (const x of pa.items) {
        const a = el("a", "", `${day(x.at || x.first_at)} · ${x.title || x.category} · ${x.status}`);
        a.href = href(d.event.kind, x.id);
        const li = el("li");
        li.append(a);
        ol.append(li);
      }
      kids.push(ol);
    }
    const rows = siteNotes(d);
    if (rows.length) kids.push(el("h4", "pi-sub", "Site notes"), ...rows);
    return kids;
  }
  function now(d) {
    const n = d.now;
    const kids = [head("Now", "", "What is open near it as of this page's read")];
    const calls = n.calls || { items: [] };
    if (calls.items.length) {
      for (const c of calls.items) {
        const row = el("div", "pi-now-row");
        row.append(incLink(c), el("span", "dim small", [c.status, c.m !== null && c.m !== undefined ? `${c.m} m` : "",
          (c.units || []).map((u) => `${u.name} ${u.status}`).join(", ")].filter(Boolean).join(" · ")));
        kids.push(row);
      }
    } else kids.push(none(calls.empty));
    // (an alert's followed aircraft is in its Aircraft section, live or said to be lost: never also an older fix here)
    const ac = (d.aircraft && d.aircraft.follow ? null : n.aircraft) || { items: [] };
    if (ac.items.length) {
      const h = el("h4", "pi-sub", "Aircraft");
      h.title = ac.note || "";
      kids.push(h);
      for (const x of ac.items) {
        const parts = [x.callsign || x.spoken || "aircraft", x.type || x.model, typeof x.alt === "number" ? `${x.alt.toLocaleString()} ft` : x.alt,
          x.dist !== undefined && x.dist !== null ? `${x.dist} NM` : "", x.phase, x.found === "pick" ? "picked" : x.found ? x.status : "", x.pos_at ? `fix ${tm(x.pos_at)}` : (x.hex ? "" : "heard, not on ADS-B")];
        kids.push(el("div", "pi-acft small", parts.filter(Boolean).join(" · ")));
      }
    } else if (d.event.kind === "airport" && ac.empty) kids.push(none(ac.empty));
    return kids;
  }
  // an airport event's aircraft (context_bundle _air; sizeup/intel/airport.py, airtrail.py): where it was when the call
  // came in, live while open; not identified: the aircraft near HPN then, to pick from (a labelled example for tuning)
  const TRAIL_STATE = { live: "Live", landed: "Landed", left: "Left the area", ended: "Ended", lost: "Lost" };
  const UNID_TIP = "No callsign heard matched an aircraft on ADS-B.\nThe aircraft near HPN then, most likely first: pick the one it was.";
  function fixLine(fx) {
    if (!fx) return "";
    return [typeof fx.alt === "number" ? `${fx.alt.toLocaleString()} ft` : fx.alt === "ground" ? "GND" : "",
      typeof fx.gs === "number" ? `${fx.gs} kt` : "", typeof fx.trk === "number" ? `${fx.trk}°` : "", fx.at ? tm(fx.at) : ""].filter(Boolean).join(" · ");
  }
  function candLine(c) {
    return [c.callsign || c.hex, c.type, c.phase ? `${c.phase}${c.rwy ? ` ${c.rwy}` : ""}` : "",
      typeof c.dist === "number" ? `${c.dist} NM` : "", typeof c.alt === "number" ? `${c.alt.toLocaleString()} ft` : c.alt === "ground" ? "GND" : "",
      typeof c.match === "number" ? `match ${pct(c.match)}` : "", c.note || ""].filter(Boolean).join(" · ");
  }
  async function pickAircraft(ev, hex, btn) {
    btn.disabled = true;
    try {
      if (ev.kind === "airport") await api("POST", `/api/cad/airport-alert/${ev.id}/aircraft`, { hex, operator: typeof operator === "function" ? operator() : "" });
      else await api("POST", `/api/cad/intel/${ev.id}/aircraft`, { hex });
      reload();
    } catch (e) {
      btn.disabled = false;
      btn.title = e.message;
      btn.textContent = "Failed";
    }
  }
  function candidates(d, list) {
    const ol = el("ol", "list pi-cands");
    for (const c of list) {
      const li = el("li", "pi-cand small");
      const t = el("span", "", candLine(c));
      t.title = [c.worked ? "Worked on this frequency around then" : "", c.fix ? `Then: ${fixLine(c.fix)}` : ""].filter(Boolean).join("\n");
      li.append(t);
      // an alert's: while it is followed, by who may on its card
      if (!d.aircraft.follow || (d.aircraft.pick && (typeof canDo !== "function" || canDo("dispatch")))) {
        const b = el("button", "mini", "Pick");
        b.type = "button";
        b.title = "This is the aircraft: attach it and its trail";
        b.addEventListener("click", () => pickAircraft(d.event, c.hex, b));
        li.append(" ", b);
      }
      ol.append(li);
    }
    return ol;
  }
  function aircraftSec(d) {
    const a = d.aircraft;
    if (!a || !a.on) return [];
    const tr = st.air && st.air.hex === (a.hex || a.trail_hex) ? st.air.note || TRAIL_STATE[st.air.state] || "" : "";
    const kids = [head("Aircraft", tr, "Where it was when the call came in; its path while it was in the area")];
    const others = (a.candidates || []).filter((c) => c.hex !== a.hex);
    if (a.unid) {
      const u = el("div", "pi-unid warn", "Aircraft not identified");
      u.title = a.follow ? "No one aircraft on ADS-B fits what was heard" : UNID_TIP;
      kids.push(u);
      if (a.line) kids.push(el("div", "pi-acft small", a.line));
      if (others.length) kids.push(candidates(d, others));
      else if (!a.follow || a.none) kids.push(none(a.none || "No aircraft near HPN then"));
      return kids;
    }
    kids.push(dl([
      ["Aircraft", a.line, a.status === "probable" ? a.why : ""],
      ["Then", fixLine(a.fix), a.recorded ? "Its recorded position, at the time shown (ADS-B)" : "Where it was when the call came in (ADS-B)"],
      ["Picked", a.picked ? [a.picked.by, tm(a.picked.at)].filter(Boolean).join(" · ") : "", "Picked by a person from the aircraft near HPN then"],
    ]));
    if ((a.status === "probable" || a.picked) && others.length) {
      const h = el("h4", "pi-sub", "Or");
      h.title = "The other aircraft near HPN then: pick one if it was another";
      kids.push(h, candidates(d, others));
    }
    return kids;
  }
  function outcome(d) {
    const o = d.outcome;
    const kids = [head("Outcome")];
    const fb = (o.feedback || []).map((f) => `${f.verdict}${f.operator ? ` · ${f.operator}` : ""} · ${tm(f.at)}`);
    kids.push(dl([
      ["Status", [(d.radio && d.radio.ended && d.radio.ended.words) || STATUS[o.status] || o.status, o.by ? ` · ${o.by}` : "", o.at ? ` · ${tm(o.at)}` : ""].join("")],
      ["Note", o.note || ""],
      ["Ack", o.acknowledged ? `${o.acknowledged.by || ""} · ${tm(o.acknowledged.at)}` : ""],
      ["Event", o.incident ? incLink(o.incident) : ""],
      ["Near", o.near_incident ? incLink(o.near_incident, "Our call at its place (linked, never a radio link)") : ""],
      ["Handoff", (o.handoff || []).length >= 2 ? `${o.handoff[0]} → ${o.handoff[1]}${o.handoff[2] ? ` · ${o.handoff[2]}` : ""}` : "",
        "One call another department's console took over: its town is the one that took it"],
      ["FD", o.fd || "", o.fd_state === "cleared" ? `${(o.fd || "").split(" · ")[0]} (cleared): pre-alert`
        : "The FD was already there: no pre-alert (an FYI only when the words added something)"],
      ["Push", o.pushed_at ? tm(o.pushed_at) : o.held && o.held.key ? `held: ${o.held.label}` : o.suppressed ? `held: ${o.suppressed}`
        : o.pushed ? "pushed" : "", o.held && o.held.key ? [o.held.tip, o.held.detail].filter(Boolean).join("\n")
        : o.suppressed ? "Not pushed, and why" : ""],
      // the last push at ntfy: "sent 16:21:27" / "not sent: 429" (sizeup/intel/events.py delivery)
      ["Delivery", o.pushed_at && "delivery" in o && window.IntelCard ? IntelCard.delivered(o, tm) : "",
        o.delivery ? (o.delivery.ok ? `ntfy took it (HTTP ${o.delivery.status}${o.delivery.id ? `, message ${o.delivery.id}` : ""})`
          : `ntfy didn't take it: ${o.delivery.error || o.delivery.status}`) : "Queued: no answer from ntfy yet"],
      ["Votes", fb.join("; ")],
      ["Tags", Object.entries(o.note_tags || {}).map(([t, n]) => `${(window.IntelNotes && IntelNotes.TAGS[t]) || t}${n > 1 ? ` ×${n}` : ""}`).join(" · "),
        "Its notes' tags (Notes)"],
    ]));
    return kids;
  }
  const BUILD = { "pi-after": after, "pi-why": why, "pi-trigger": trigger, "pi-around": around, "pi-site": site, "pi-place": place,
                  "pi-now": now, "pi-outcome": outcome, "pi-aircraft": aircraftSec };
  const DATA = { "pi-after": (d) => d.radio && [d.radio.items, d.radio.following, d.radio.moved, d.radio.ended], "pi-why": (d) => [d.why, d.summary], "pi-trigger": (d) => d.trigger, "pi-around": (d) => [d.before_after, d.siblings],
                 "pi-site": (d) => [d.site_history, d.place && d.place.nearby && d.place.nearby.preplan], "pi-place": (d) => d.place,
                 "pi-now": (d) => ({ ...d.now, as_of: 0 }), "pi-outcome": (d) => d.outcome,
                 "pi-aircraft": (d) => [d.aircraft, st.air && st.air.state, st.air && st.air.note] };

  // ---- a phone pre-alert's and a possible incoming's short page (sizeup/intel/prerows.py) -----------------------------
  function details(d) {
    const p = d.phone;
    if (!p) return [];
    const g = p.page;                                 // the incoming-page button on it
    return [head("Phone"), dl([
      ["Rang", p.rang_at ? tm(p.rang_at) : "No", p.message || ""],
      ["Received", p.late ? `${tm(p.late)} · late` : ""],
      ["Raised", g ? `${g.by} · ${tm(g.at)}` : "", "Incoming page: the app's button"],
      ["Said", g ? g.said || "" : ""],
      ["Cancelled", g && g.cancelled_at ? tm(g.cancelled_at) : ""],
    ])];
  }
  function result(d) {
    const o = d.outcome;
    return [head("Outcome"), dl([
      ["Status", [o.words, o.at ? tm(o.at) : ""].filter(Boolean).join(" · ")],
      ["Note", o.note || ""],
      ["Call", o.incident ? incLink(o.incident) : ""],
    ])];
  }
  const SHORT = { "pi-why": details, "pi-trigger": (d) => (d.trigger ? trigger(d) : []), "pi-outcome": result };
  const SHORT_DATA = { "pi-why": (d) => d.phone, "pi-trigger": (d) => d.trigger, "pi-outcome": (d) => d.outcome };

  // ---- the page ----------------------------------------------------------------------------------------------------
  function render(d) {
    if (!d || !d.event) return;
    st.data = d;
    show($("#pi-error"), false);
    follow(d);
    if (window.IntelNotes && d.event.kind === "airport") IntelNotes.mount($("#pi-notes"), d.intel_id || null);
    const s = d.summary;
    const short = d.event.kind === "phone" || d.event.kind === "radio";
    // (a phone's: the one title, prealert.js, so it follows the press as the card does)
    const named = d.phone && window.PreAlert ? PreAlert.title({ source: s.source_name, test: d.phone.test, page: d.phone.page }) : s.title;
    setTextIf($("#pi-title"), named || "");
    const csig = JSON.stringify([s.level, s.source_name, s.at, d.outcome.status, s.drill, d.radio && d.radio.ended]);
    const cbox = $("#pi-chips");
    if (cbox._sig !== csig) {
      cbox._sig = csig;
      const lv = el("span", `chip pi-level ${s.level || ""}`, s.level || "");
      lv.title = "The pre-alert's level";
      cbox.replaceChildren(...[s.drill ? el("span", "chip", "DRILL") : null, d.event.kind === "airport" ? el("span", "chip", "airport") : null, s.level ? lv : null,
        el("span", "chip", (d.radio && d.radio.ended && d.radio.ended.words) || d.outcome.words || STATUS[d.outcome.status] || d.outcome.status),
        el("span", "dim small", `${s.source_name || ""} · ${tm(s.at)}${s.count > 1 ? ` · ${s.count} tx` : ""}`)].filter(Boolean));
    }
    const gen = $("#pi-gen");
    setTextIf(gen, d.generated_at ? `as of ${tm(d.generated_at)}` : "");
    gen.title = `Bundle v${d.schema} · ${d.cursor}`;
    const build = short ? SHORT : BUILD, data = short ? SHORT_DATA : DATA;
    for (const id of SECTIONS) {
      const n = $(`#${id}`);
      if (!n) continue;
      const sig = JSON.stringify(data[id] ? data[id](d) : null);
      if (st.sigs[id] === sig) continue;              // unchanged: left as it is (what plays, where it's scrolled)
      st.sigs[id] = sig;
      const kids = build[id] ? build[id](d) : [];
      n.replaceChildren(...kids);
      show(n, kids.length > 0);
    }
    if (short) return void show($("#pi-mapbox"), false);       // no place was heard
    try { mapPoints(d); } catch (e) {                 // no WebGL here: the page without its map
      console.warn("pre-alert map:", e);
      show($("#pi-mapbox"), false);
    }
  }

  // ---- the map: the place (its radius when approximate), other readings, a note's corrected place, the aircraft, the
  // events ------------------------------------------------------------------------------------------------------------
  const FIX = (window.IntelMap && IntelMap.FIX) || "#3FB86B";     // a corrected place (intel-map.js: the same mark colour)
  function features(d) {
    const f = [];
    const pt = (lon, lat, k, props = {}) => f.push({ type: "Feature", properties: { k, ...props }, geometry: { type: "Point", coordinates: [lon, lat] } });
    const p = d.place.point;
    if (p) {
      if (p.radius_m) {
        const ring = [];
        for (let i = 0; i <= 32; i++) {
          const a = (i / 32) * 2 * Math.PI, dy = (p.radius_m / 111320) * Math.sin(a);
          ring.push([p.lon + (p.radius_m / (111320 * Math.cos((p.lat * Math.PI) / 180))) * Math.cos(a), p.lat + dy]);
        }
        f.push({ type: "Feature", properties: { k: "area" }, geometry: { type: "Polygon", coordinates: [ring] } });
      }
      pt(p.lon, p.lat, p.approx ? "approx" : "place");
    }
    for (const a of d.place.alts || []) if (a.lat !== undefined && a.lat !== null) pt(a.lon, a.lat, "alt");
    const c = d.place.corrected;                      // a note's picked place: its own mark
    if (c && c.lat !== null && c.lat !== undefined) pt(c.lon, c.lat, "fix");
    // (an alert's followed aircraft has its trail and its live mark: never also where it was last written)
    for (const x of (d.aircraft && d.aircraft.follow ? {} : d.now.aircraft || {}).items || []) if (x.lat !== undefined && x.lat !== null) pt(x.lon, x.lat, "acft");
    for (const i of [d.outcome.incident, d.outcome.near_incident, ...((d.now.calls || {}).items || [])]) {
      if (i && i.lat !== null && i.lat !== undefined) pt(i.lon, i.lat, "inc", { id: i.id });
    }
    return f;
  }
  // an airport event's aircraft (GET /api/cad/intel/aircraft-trail, sizeup/intel/airtrail.py): its trail (red for a
  // squawk), where it was then (hollow), and while live the aircraft now, as the main map draws it (aircraft.js Spot),
  // read again every POLL_MS until it lands, leaves or the event ends (then the trail is the history one)
  const POLL_MS = 2000;
  const LIVE_PAD = { top: 70, bottom: 30, left: 30, right: 110 };   // (room for the live aircraft's label)
  // the live aircraft is in view with room for its label (LIVE_PAD in from each edge)
  function inView(map, a) {
    const p = map.project([a.lon, a.lat]), c = map.getCanvas();
    const w = c.clientWidth || c.width, h = c.clientHeight || c.height;
    return p.x >= LIVE_PAD.left && p.x <= w - LIVE_PAD.right && p.y >= LIVE_PAD.top && p.y <= h - LIVE_PAD.bottom;
  }
  function stopPoll() { if (st.poll) { clearTimeout(st.poll); st.poll = 0; } }
  function trailRead(d) {
    const a = d.aircraft;
    const id = d.event.kind === "intel" ? d.event.id : a && a.follow ? -d.event.id : 0;     // (< 0: an alert's trail)
    const hex = a && a.on && (a.hex || a.trail_hex);       // (trail_hex: an alert's, not confirmed)
    if (!id || !hex) {
      if (st.trailKey) { st.trailKey = ""; st.air = null; st.trails = []; stopPoll(); }     // (its aircraft taken back)
      return;
    }
    const want = `${st.visit || 0}:${st.key}:${hex}:${a.hex ? "" : "unconfirmed"}`;
    if (st.trailKey === want) return;
    st.trailKey = want;
    stopPoll();
    pollTrail(id, st.key, want);
  }
  function pollTrail(id, key, want) {
    api("GET", `/api/cad/intel/aircraft-trail?id=${id}`).then((t) => {
      if (key !== st.key || st.trailKey !== want) return;
      const first = !st.air;
      st.air = t;
      st.trails = (t.trails || []).filter((x) => (x.pts || []).length >= 2);
      if (first) st.framed = "";                       // framed again with the trail (once)
      if (st.data) { render(st.data); }
      if (t.state === "live") st.poll = setTimeout(() => pollTrail(id, key, want), POLL_MS);
    }).catch(() => {                                   // (no trail: the pins alone; tried again while live)
      if (key === st.key && st.trailKey === want) st.poll = setTimeout(() => pollTrail(id, key, want), POLL_MS * 5);
    });
  }
  function mapPoints(d) {
    trailRead(d);
    const f = features(d);
    const air = d.aircraft && d.aircraft.on ? d.aircraft : null;
    show($("#pi-mapbox"), f.length > 0 || !!(air && air.fix));
    if ((!f.length && !(air && air.fix)) || !window.maplibregl || typeof buildMapStyle !== "function") return;
    if (!cad.scene || !cad.scene.home) {             // the scene not read yet (the page opened first): once it is
      if (!st.waiting) st.waiting = setTimeout(() => { st.waiting = 0; if (st.data) render(st.data); }, 500);
      return;
    }
    if (!st.map) {
      st.map = new maplibregl.Map({ container: $("#pi-map"), style: buildMapStyle(cad.scene), center: cad.scene.home.center,
                                    zoom: cad.scene.home.zoom, attributionControl: { compact: true }, maxPitch: 0, dragRotate: false });
      st.map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
      st.map.on("load", () => {
        st.map.addSource("pi", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
        st.map.addSource("pi-trail", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
        st.map.addLayer({ id: "pi-trail", type: "line", source: "pi-trail", layout: { "line-cap": "round", "line-join": "round" },
                          // red for a confirmed squawk (#1081), else the plain trail (intel-map.js TRAIL_COLOR)
                          paint: { "line-color": (window.IntelMap && IntelMap.TRAIL_COLOR) || ["case", ["to-boolean", ["get", "sos"]], "#EE6475", "#6AA6E8"],
                                   "line-width": 2.5, "line-opacity": ["case", ["to-boolean", ["get", "sos"]], 0.9, 0.75] } });
        st.map.addLayer({ id: "pi-area", type: "fill", source: "pi", filter: ["==", ["get", "k"], "area"],
                          paint: { "fill-color": "#F2B33D", "fill-opacity": 0.15, "fill-outline-color": "#F2B33D" } });
        st.map.addLayer({ id: "pi-pts", type: "circle", source: "pi", filter: ["!=", ["get", "k"], "area"], paint: {
          "circle-radius": ["match", ["get", "k"], "place", 8, "approx", 8, "inc", 7, "fix", 7, 6],
          "circle-color": ["match", ["get", "k"], "place", "#EE6475", "approx", "#F2B33D", "acft", "#6AA6E8", "inc", "#9AA3AD",
                           "fix", FIX, "rgba(0,0,0,0)"],
          "circle-stroke-width": ["match", ["get", "k"], "fix", 3, 2],
          "circle-stroke-color": ["match", ["get", "k"], "alt", "#F2B33D", "fix", "#F2F3F5", "#0B0F14"] } });
        // the aircraft: where it was then, and now while live (aircraft.js: the main map's mark)
        if (window.AircraftLayer && AircraftLayer.Spot) st.spot = new AircraftLayer.Spot(st.map, "pi-ac");
        st.map.on("click", "pi-pts", (e) => { const x = e.features && e.features[0]; if (x && x.properties.id && typeof openFromRecords === "function") openFromRecords(x.properties.id); });
        st.mapReady = true;
        if (st.data) mapPoints(st.data);
      });
      return;
    }
    if (!st.mapReady) return;
    st.map.resize();
    st.map.getSource("pi").setData({ type: "FeatureCollection", features: f });
    st.map.getSource("pi-trail").setData({ type: "FeatureCollection", features: (st.trails || []).map((x) => ({
      type: "Feature", properties: { hex: x.hex, sos: !!x.sos }, geometry: { type: "LineString", coordinates: x.pts } })) });
    const liveAc = st.air && st.air.state === "live" ? st.air.live : null;
    if (st.spot) {
      st.spot.then(air && air.fix, { cat: liveAc && liveAc.cat, kind: liveAc && liveAc.kind });
      st.spot.set(liveAc);
    }
    if (liveAc && st.framed === st.key && !inView(st.map, liveAc)) {
      const b = new maplibregl.LngLatBounds([liveAc.lon, liveAc.lat], [liveAc.lon, liveAc.lat]);   // tracked: kept in view
      for (const x of (st.trails || [])) for (const c of x.pts) b.extend(c);                       // with its whole path
      if (air && air.fix) b.extend([air.fix.lon, air.fix.lat]);
      st.map.fitBounds(b, { padding: LIVE_PAD, maxZoom: 14, duration: 600 });
    }
    if (st.framed !== st.key) {                       // framed once per pre-alert: a re-render keeps the viewer's view
      st.framed = st.key;
      const b = new maplibregl.LngLatBounds();
      for (const x of (st.trails || [])) for (const c of x.pts) b.extend(c);
      if (air && air.fix) b.extend([air.fix.lon, air.fix.lat]);
      if (liveAc) b.extend([liveAc.lon, liveAc.lat]);
      for (const x of f) for (const c of x.geometry.type === "Point" ? [x.geometry.coordinates] : x.geometry.coordinates[0]) b.extend(c);
      st.map.fitBounds(b, { padding: liveAc ? LIVE_PAD : 40, maxZoom: 16, duration: 0 });
    }
  }

  return { KINDS, href, parse, open, close, render, reload, features, newestFirst };
})();
