// The incident card's address parts (#403): the premise notes at its building, at the top of the card, and History
// here, under the facts. cad.js renderDetail calls AddrHistory.card(inc, {readonly}) on every render.
//
//   Notes        an open call's come in the state push (inc.premise: ranked by priority, then how much the category
//                matters to the call type, then the newest), so they show as soon as an address is set or changed; a
//                closed one's with History here. Each: category, the note, priority / who / when, and Seen (who
//                acknowledged it on this call; an edit asks again). ⋯ Edit / Expire for dispatchers and admins.
//   History here GET /api/cad/incident/<id>/here, again when the call's building, pin, status or disposition changes:
//                the last 5 calls at the same building (date · type · disposition · units, each opens the call), the
//                last 12 months by type, the repeat false alarms. Folded or open as last left (localStorage, try/catch).
//   Note form    noteForm(host, {note | incident_id | where, text}, done): add or edit a note; also the comment box's
//                "Save as site note" (what is typed there) and Search's Site information.
//   Peek         a History here entry opens that past call read-only over the current view (#peek-overlay): its
//                summary, location, units, comments and timeline; Close / Esc / the scrim back to the same entry, the
//                main view's call never changes ("Open" switches to it, by choice). ⌘ / Ctrl / middle click: a new
//                tab at <page>#peek/<id> (the entry is a link; cad.js route() opens it, on the console and the board).
// Uses cad.js's helpers (el, setText, show, api, operator, typeLabel, nameOf, openFromRecords, UI): loaded after it.
"use strict";

window.AddrHistory = (() => {
  const OPEN_KEY = "sizeup.cad.hereOpen";
  const CATS = { hazard: "Hazard", access: "Access/Knox", medical: "Medical/O2", animals: "Animals", hoarding: "Hoarding", other: "Other" };
  const PRIO = { 1: "High", 2: "Normal", 3: "Low" };
  // a note is titled by its kind; one without ("Other") is a site note
  const title = (c) => (c && c !== "other" ? CATS[c] || c : "Site note");
  const st = { iid: null, sig: "", here: null, seq: 0, open: remembered(), notesSig: "", hereSig: "", readonly: true, inc: null };

  function remembered() {
    try { return localStorage.getItem(OPEN_KEY) === "1"; } catch (_) { return false; }
  }
  function remember(on) {
    try { localStorage.setItem(OPEN_KEY, on ? "1" : "0"); } catch (_) { /* this page view only */ }
  }
  const tz = () => (cad.scene && cad.scene.timezone) || "America/New_York";
  const dayFmt = () => new Intl.DateTimeFormat("en-US", { timeZone: tz(), year: "2-digit", month: "2-digit", day: "2-digit" });
  const isoDay = (unix) => (unix ? new Date(unix * 1000).toLocaleDateString("en-CA", { timeZone: tz() }) : "");
  const day = (unix) => (unix ? dayFmt().format(new Date(unix * 1000)) : "");
  const who = (s) => (s || "").replace(/\s*<[^<>]*>\s*$/, "");
  const located = (inc) => !!(inc && (inc.address || inc.lat != null));

  // ---- the card ---------------------------------------------------------------------------------------------------
  function card(inc, opts = {}) {
    st.inc = inc;
    st.readonly = !!opts.readonly;
    if (inc.id !== st.iid) {
      st.iid = inc.id;
      st.here = null;
      st.site = null;
      st.where = st.built = "";
      st.allNotes = false;
      closeForm($("#d-premise-form"));
    }
    const sig = JSON.stringify([inc.id, inc.bldg_key || "", inc.addr_key || "", inc.lat, inc.lon, inc.status, inc.disposition]);
    if (sig !== st.sig) {
      st.sig = sig;
      if (located(inc)) load(inc.id);
      else st.here = null;
    }
    // the building's facts are those of where the call is now: gone at once when that changes, and read again when a
    // building or a site note has been written since (state site_gen): once for each change, not for each push
    const where = JSON.stringify([inc.id, inc.bldg_key || "", inc.addr_key || "", inc.lat, inc.lon]);
    if (where !== st.where) {
      st.where = where;
      st.site = null;
      st.built = "";
    }
    const built = JSON.stringify([where, st.sig, (cad.state && cad.state.site_gen) || ""]);
    if (built !== st.built) {
      st.built = built;
      st.siteSeq = (st.siteSeq || 0) + 1;          // (an answer asked for before this is not for it)
      clearTimeout(st.retry);
      if (located(inc)) loadBuilding(inc.id, st.siteSeq, 0);
    }
    renderNotes(inc);
    renderHere(inc);
    renderBuilding();
    show($("#note-premise"), !st.readonly && located(inc));
  }

  async function load(iid, tries = 0) {
    const seq = ++st.seq;
    clearTimeout(st.hereRetry);
    try {
      const h = await api("GET", `/api/cad/incident/${iid}/here`);
      if (seq !== st.seq || st.iid !== iid) return;
      st.here = h;
    } catch (e) {
      if (seq !== st.seq) return;
      st.here = { error: e.message };
      // again, ever further apart, then every 64 s while the call is on screen and the page visible
      const again = () => {
        st.hereRetry = setTimeout(() => {
          if (seq !== st.seq || st.iid !== iid) return;
          if (document.hidden || !onScreen($("#d-body"))) again(); else load(iid, tries + 1);
        }, Math.min(64000, 2000 * 2 ** tries));
      };
      again();
    }
    if (st.inc && st.inc.id === iid) { renderNotes(st.inc); renderHere(st.inc); }
  }
  // access changed (cad.js accessMoved): every note held or drawn goes (kept categories), and is read again
  if (cadNow().forgetters) cadNow().forgetters.push((other) => {
    st.seq++;
    clearTimeout(st.hereRetry);
    Object.assign(st, { here: null, points: null, sig: "", built: "", notesSig: "", hereSig: "" });
    for (const id of ["#d-premise", "#d-here-body", ...(other ? ["#d-premise-form"] : [])]) if ($(id)) $(id).replaceChildren();
    if (other && $("#d-premise-form")) show($("#d-premise-form"), false);
  });
  function reload() {
    st.sig = st.built = "";
    if (st.inc) card(st.inc, { readonly: st.readonly });
  }

  // ---- the building: what we recorded and what the county has, here and on Site information's page (#1478) ------------
  const RETRIES = 6;                              // after 2, 4, 8 ... 64 s, then left until something changes
  async function loadBuilding(iid, seq, tries) {
    try {
      const got = await api("GET", `/api/cad/site?incident=${iid}`);
      if (seq !== st.siteSeq || st.iid !== iid) return;
      st.site = got;
      renderBuilding();
    } catch (_) {                                 // History here says when the hub can't be read
      if (seq === st.siteSeq && tries < RETRIES) st.retry = setTimeout(() => loadBuilding(iid, seq, tries + 1), 2000 * 2 ** tries);
    }
  }
  // our name, floors, height and notes, as [name, value]; own: {name, floors, height_ft, notes}
  function ownRows(own) {
    const o = own || {};
    return [["Name", o.name], ["Floors", o.floors != null ? String(o.floors) : ""],
            ["Height", o.height_ft != null ? `${o.height_ft} ft` : ""], ["Notes", o.notes]].filter((r) => r[1]);
  }
  function countyRows(c) {
    if (!c) return [];
    return [["Height", c.height_ft ? `${Math.round(c.height_ft)} ft${c.height_as_of ? ` (measured ${c.height_as_of})` : ""}` : ""],
            ["Use", c.use_code], ["Style", c.style], ["Built", c.year_built ? String(c.year_built) : ""],
            ["Living area", c.living_area_sqft ? `${c.living_area_sqft.toLocaleString("en-US")} sq ft (whole lot)` : ""],
            ["Heat", [c.fuel, c.heat].filter(Boolean).join(" · ")], ["Tax record", c.record_as_of]].filter((r) => r[1]);
  }
  function facts(rows) {
    const dl = el("dl", "be-facts");
    for (const [k, v] of rows) dl.append(el("dt", "", k), el("dd", "", v));
    return dl;
  }
  // the county's record under its own heading; [] with none
  function county(c) {
    const rows = countyRows(c);
    if (!rows.length) return [];
    const out = [el("div", "dim small", "County record")];
    if (!c.at_point) out.push(el("div", "small warn", "Nearest building. May not be this address."));
    return [...out, facts(rows)];
  }
  function renderBuilding() {
    const box = $("#d-building");
    if (!box) return;
    const own = ownRows(st.site && st.site.own), theirs = county(st.site && st.site.county);
    show(box, own.length + theirs.length > 0);
    const sig = JSON.stringify([st.iid, st.site && [st.site.own, st.site.county]]);
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    const head = el("div", "pp-head");
    head.append(el("span", "pp-title", "Building"));
    box.replaceChildren(head, ...(own.length ? [facts(own)] : []), ...theirs);
  }
  // a note or a point filed under another of the building's addresses says which
  const atAddress = (x) => {                  // in this building, filed under another of its addresses
    if (!x || !x.at_address) return "";
    const n = el("span", "dim small", `At ${x.at_address}`);
    n.title = "In this building, filed under another address";
    return n;
  };

  // ---- premise notes on the card ------------------------------------------------------------------------------------
  // An open call's notes come in the push (what everyone may see, live); History here's add any of a category kept to
  // some roles (premise.VISIBLE_TO). The push's own copy of a note wins (its acknowledgement is the newer).
  function notesOf(inc) {
    const here = (st.here && st.here.notes) || [];
    if (!Array.isArray(inc.premise)) return here;
    const ids = new Set(inc.premise.map((n) => n.id));
    return inc.premise.concat(here.filter((n) => n.restricted && !ids.has(n.id)));
  }
  const FOLD_AT = 3;                          // more notes than this: the first ones, then "N more"
  function renderNotes(inc) {
    const box = $("#d-premise");
    const notes = notesOf(inc);
    // the building's High and hazard points, listed among the notes (preplan.js hands their rows over)
    const pts = st.points && st.points.iid === inc.id && st.points.rows.length + st.points.after.length ? st.points : null;
    const sig = JSON.stringify([inc.id, notes, st.readonly, st.allNotes, pts && pts.sig]);
    show(box, notes.length > 0 || !!pts);
    if (sig === st.notesSig) return;
    st.notesSig = sig;
    const high = (n) => n.priority === 1 && !n.at_address;       // (another address's is never first nor red)
    const ranked = [...notes.filter(high), ...notes.filter((n) => !high(n))];
    const shown = st.allNotes || notes.length <= FOLD_AT + 1 ? ranked : ranked.slice(0, FOLD_AT);
    const rows = shown.map((n) => noteRow(n, inc));
    if (notes.length > shown.length || (st.allNotes && notes.length > FOLD_AT + 1)) {
      const b = el("button", "sm quiet", st.allNotes ? "Fewer" : `${notes.length - shown.length} more note${notes.length - shown.length > 1 ? "s" : ""}`);
      b.type = "button";
      b.addEventListener("click", () => { st.allNotes = !st.allNotes; renderNotes(inc); });
      rows.push(b);
    }
    if (pts) {                                   // High notes, then High points and hazards, then the other notes
      const list = el("ol", "pp-list");
      list.append(...pts.rows);
      rows.splice(shown.filter(high).length, 0, list);
      if (pts.after.length) {                    // another address's hazards: after the address's own, and its notes
        const after = el("ol", "pp-list");
        after.append(...pts.after);
        rows.splice(shown.length + 1, 0, after);             // (+1: the list above, empty when there are only these)
      }
    }
    box.replaceChildren(...rows);
  }
  function points(iid, rows, after, sig) {
    st.points = { iid, rows, after, sig };
    if (st.inc && st.inc.id === iid) renderNotes(st.inc);
  }
  // inc: the call it is shown on; page: Site information's building page instead ({host: its form's, done})
  function noteRow(n, inc, page) {
    // another address of this building: its priority is said, but never marks it (no red row)
    const row = el(page ? "li" : "div", `pn p${n.at_address || !n.active ? 2 : n.priority}` + (n.active ? "" : " retired") + (n.ack ? " seen" : "") + (page ? " si-row" : ""));
    const cat = el("span", `chip pn-cat ${n.category}`, title(n.category));
    const text = el("span", "pn-text", n.text);
    const meta = [n.priority === 1 ? "High" : "", `${n.author_name || who(n.updated_by) || "?"} ${day(n.updated_at)}`].filter(Boolean).join(" · ");
    const m = el("span", "pn-meta dim small", meta);
    m.title = `Added ${day(n.created_at)}` + (n.updated_by ? `, last changed by ${who(n.updated_by)}` : "")
      + (n.review_at ? `; review by ${day(n.review_at)}` : "") + (n.expires_at ? `; expires ${day(n.expires_at)}` : "");
    row.append(cat);
    if (n.nearby && !n.at_address) {                    // shown by its point, not this building: whose it is, visibly
      const w = el("span", "chip pn-near", `Nearby · ${n.label || "?"}`);
      w.title = "A note on another address within 20 m (this call or that note has no exact address)";
      row.append(w);
    }
    row.append(text, m, atAddress(n));
    if (n.review_due) row.append(el("span", "chip pn-due", "Review due"));
    if (page) {
      if (!n.active) row.append(el("span", "chip", "Expired"));
      if (canDo("dispatch")) row.append(UI.menu.button(`${title(n.category)}: ${n.label}`, () => [
        { label: "Edit", run: () => noteForm(page.host, { note: n }, page.done) },
        n.active ? { label: "Expire", hint: "no longer shown", run: () => expire(n, page.done) }
          : { label: "Restore", run: () => restore(n, page.done) },
      ], { key: `svn:${n.id}` }));
      return row;
    }
    if (n.ack) {
      const a = el("span", "pn-acked dim small", `✓ ${n.ack.by || "Seen"} ${fmtTime(n.ack.at)}`);
      a.title = "Acknowledged on this call";
      row.append(a);
    } else if (!st.readonly && (inc.status === "queued" || inc.status === "pending" || inc.status === "active")) {
      const b = el("button", "sm", "Seen");
      b.type = "button";
      b.title = "Acknowledge on this call";
      b.addEventListener("click", () => ack(n, inc));
      row.append(b);
    }
    if (!st.readonly) row.append(UI.menu.button(`${title(n.category)}: on this call`, () => [
      { label: "Edit", run: () => noteForm($("#d-premise-form"), { note: n }, reload) },
      { label: "Expire", hint: "no longer shown", run: () => expire(n, reload) },
    ], { key: `pn:${n.id}` }));
    return row;
  }
  async function ack(n, inc) {
    try {
      await api("POST", `/api/cad/premise/${n.id}/ack`, { incident_id: inc.id, operator: operator() });
      if (!Array.isArray(inc.premise)) reload();             // a closed call's: no push carries it
    } catch (e) { UI.toast(e.message, "err"); }
  }
  async function restore(n, done) {
    try {
      await api("POST", `/api/cad/premise/${n.id}`, { action: "restore", operator: operator() });
      if (done) done();
    } catch (e) { UI.toast(e.message, "err"); }
  }
  async function expire(n, done) {
    try {
      await api("POST", `/api/cad/premise/${n.id}`, { action: "expire", operator: operator() });
      UI.toast("Site note expired");
      if (done) done();
    } catch (e) { UI.toast(e.message, "err"); }
  }

  // ---- History here -------------------------------------------------------------------------------------------------
  function renderHere(inc) {
    const sec = $("#d-here");
    show(sec, located(inc));
    if (!located(inc)) return;
    const h = st.here;
    const tog = $("#d-here-toggle");
    tog.setAttribute("aria-expanded", String(st.open));
    show($("#d-here-body"), st.open);
    show($("#d-here-note"), !st.readonly);
    const sig = JSON.stringify([inc.id, h, st.open]);
    if (sig === st.hereSig) return;
    st.hereSig = sig;
    let sum = "…";
    if (h && h.error) sum = "· not loaded";
    else if (h && !h.key.bldg_key && !h.key.addr_how) sum = "· no address";
    else if (h) {
      sum = h.total ? `· ${h.year.n} in 12 mo` + (h.total > h.year.n ? ` · ${h.total} all` : "") : "· none";
      if (h.false_alarms.n) sum += ` · ${h.false_alarms.n} false alarm${h.false_alarms.n > 1 ? "s" : ""}`;
      sum += { geo: " · by map point, 20 m", text: " · as typed" }[h.key.addr_how] || "";    // a weak match says so
    }
    setText($("#d-here-sum"), sum);
    tog.classList.toggle("warn", !!(h && h.false_alarms && h.false_alarms.n >= 2));
    tog.title = h && h.key ? `${h.key.addr_label || ""}` + ({ geo: " (by map point: calls within 20 m)", text: " (as typed)" }[h.key.addr_how] || "") : "";
    const body = $("#d-here-body");
    if (!h || h.error || !h.total) {
      body.replaceChildren(el("div", "dim small", h && h.error ? `Not loaded: ${h.error}` : h ? "No other calls here" : "Loading"));
      return;
    }
    body.replaceChildren(...hereNodes(h));
  }
  // the last calls at a building, the year by type and the false alarms: the call's and Site information's page
  function hereNodes(h) {
    const list = el("ol", "here-list");
    for (const r of h.recent) {
      const li = el("li");
      const b = el("a", "btn here-call", day(r.created_at));     // a link: ⌘ / Ctrl / middle click, a new tab
      b.href = peekHref(r.id);
      b.dataset.iid = String(r.id);
      b.title = `${r.number}: view (⌘-click: new tab)`;
      b.addEventListener("click", (e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;     // the browser's: a new tab / window
        e.preventDefault();
        peek(r.id, b);
      });
      b.addEventListener("keydown", (e) => { if (e.key === " ") { e.preventDefault(); peek(r.id, b); } });   // as a button
      li.append(b, el("span", "", typeLabel(r.type, r.subtype) || "—"),
        el("span", r.disposition ? "" : "dim", r.disposition ? nameOf("dispositions", r.disposition) : (r.status === "closed" ? "—" : "Open")),
        el("span", "dim", (r.units || []).join(", ")));
      list.append(li);
    }
    const parts = [list];
    if (h.year.by_type.length) {
      const c = el("div", "here-counts small");
      c.append(el("span", "dim", "12 mo "), h.year.by_type.map((t) => `${nameOf("event_types", t.type)} ${t.n}`).join(" · "));
      parts.push(c);
    }
    if (h.false_alarms.n) {
      const f = el("div", "here-false small" + (h.false_alarms.n >= 2 ? " warn" : ""));
      f.append(el("span", "", `False alarms 12 mo: ${h.false_alarms.n}`), el("span", "dim", ` · ${h.false_alarms.calls.map((x) => day(x.created_at)).join(", ")}`));
      parts.push(f);
    }
    return parts;
  }

  // ---- the note form ------------------------------------------------------------------------------------------------
  function closeForm(host) {
    if (!host) return;
    host.replaceChildren();
    show(host, false);
  }
  // opts: {note} edit | {incident_id, text} from a call | {where} from the Search page (an address to type)
  function noteForm(host, opts, done) {
    let n = opts.note || null;                  // (after a refused save: as the hub has it now)
    const f = el("form", "pn-form card");
    f.autocomplete = "off";
    const head = el("div", "pn-form-head");
    head.append(el("b", "", n ? "Edit site note" : "Site note"), el("span", "dim small", n ? n.label : opts.label || ""));
    f.append(head);
    let where = null;
    if (!n && opts.incident_id == null) {
      where = el("input");
      Object.assign(where, { type: "text", maxLength: 200, placeholder: "Address (123 Example Ave)", value: opts.where || "", spellcheck: false });
      where.setAttribute("aria-label", "Address");
      f.append(where);
    }
    const row = el("div", "row pn-fields");
    const cat = el("select");
    cat.setAttribute("aria-label", "Category");
    for (const [k, v] of Object.entries(CATS)) cat.append(new Option(v, k));
    cat.value = n ? n.category : "hazard";
    const prio = el("select");
    prio.setAttribute("aria-label", "Priority");
    for (const [k, v] of Object.entries(PRIO)) prio.append(new Option(v, k));
    prio.value = String(n ? n.priority : 2);
    const review = Object.assign(el("input"), { type: "date", value: n ? isoDay(n.review_at) : "" });
    const expires = Object.assign(el("input"), { type: "date", value: n ? isoDay(n.expires_at) : "" });
    const lab = (text, input, tip) => { const l = el("label", "inline"); l.append(el("span", "dim", text), " ", input); l.title = tip; return l; };
    row.append(cat, prio, lab("Review by", review, "Shown as due from this day"), lab("Expires", expires, "Not shown from this day (optional)"));
    const text = el("textarea");
    Object.assign(text, { rows: 2, maxLength: 500, placeholder: "What crews should know", value: n ? n.text : opts.text || "" });
    text.setAttribute("aria-label", "Note");
    const err = el("span", "error");
    const theirs = el("div", "pn-theirs small");
    theirs.hidden = true;
    const save = el("button", "primary", "Save");
    save.type = "submit";
    const cancel = el("button", "", "Cancel");
    cancel.type = "button";
    cancel.addEventListener("click", () => closeForm(host));
    const foot = el("div", "row");
    foot.append(err, el("span", "spacer"), cancel, save);
    f.append(theirs, row, text, foot);
    // someone else saved first: what was typed stays; what was not touched takes theirs; their words are shown above
    function conflict(now) {
      const taken = (input, was, is) => { if (input.value === was) input.value = is; };
      taken(text, n.text, now.text);
      taken(cat, n.category, now.category);
      taken(prio, String(n.priority), String(now.priority));
      taken(review, isoDay(n.review_at), isoDay(now.review_at));
      taken(expires, isoDay(n.expires_at), isoDay(now.expires_at));
      n = now;
      const meta = [now.priority === 1 ? "High" : "", title(now.category), now.active ? "" : "Expired"].filter(Boolean).join(" · ");
      theirs.replaceChildren(el("b", "", `Changed by ${who(now.updated_by) || "someone"}`), el("span", "dim", ` ${meta}`),
                             el("div", "", now.text));
      theirs.title = "Theirs, as saved. Save again to replace it with yours; Cancel keeps theirs";
      theirs.hidden = false;
    }
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const body = { text: text.value, category: cat.value, priority: Number(prio.value), review_at: review.value || null,
                     expires_at: expires.value || null, operator: operator() };
      if (n) body.version = n.version;          // never over someone else's change made meanwhile
      try {
        if (n) await api("POST", `/api/cad/premise/${n.id}`, body);
        else await api("POST", "/api/cad/premise", { ...body, ...(where ? { where: where.value } : { incident_id: opts.incident_id }) });
        closeForm(host);
        UI.toast(n ? "Site note saved" : "Site note added");
        if (done) done();
      } catch (ex) {
        if (ex.note) conflict(ex.note);
        setText(err, ex.note ? "Not saved" : ex.message);
      }
    });
    host.replaceChildren(f);
    show(host, true);
    (where && !where.value ? where : text).focus();
  }

  // ---- peek: a past call, read-only, over whatever is on screen ------------------------------------------------------
  const pk = { id: null, seq: 0, open: false, wait: 0 };
  function peekHref(id) { return `${location.pathname}${location.search}#peek/${id}`; }
  async function peek(id, opener) {
    const ov = $("#peek-overlay");
    pk.id = id;
    pk.open = false;
    const seq = ++pk.seq;
    renderPeek({ loading: true, id });
    if (ov.hidden) UI.dialog.open(ov, { opener: opener || document.activeElement, focus: $("#peek-close"), onClose: () => peekClosed(pk.id) });
    let inc;
    try { inc = await api("GET", `/api/cad/incident/${id}`); } catch (e) { inc = { error: e.message, id }; }
    if (seq !== pk.seq) return;
    renderPeek(inc);
    clearInterval(pk.wait);                      // a deep link opens before the lists come: drawn again once they do
    if (!inc.error && !cad.state) {
      let n = 0;
      pk.wait = setInterval(() => {
        if (seq !== pk.seq || ++n > 40) clearInterval(pk.wait);
        else if (cad.state) { clearInterval(pk.wait); renderPeek(inc); }
      }, 250);
    }
  }
  function peekClose() { UI.dialog.close($("#peek-overlay")); }
  function peekClosed(id) {
    pk.seq++;
    clearInterval(pk.wait);
    if (location.hash.startsWith("#peek/")) history.replaceState(null, "", location.pathname + location.search);
    if (pk.open) return;                         // "Open": the main view goes to it
    // back to the same History entry (the list may have been drawn again while it was open)
    const n = document.querySelector(`#d-here-body .here-call[data-iid="${id}"]`);
    if (n && document.activeElement !== n) n.focus({ preventScroll: true });
  }
  function peekOpen() {
    const id = pk.id;
    if (id == null) return;
    pk.open = true;
    peekClose();
    openFromRecords(id);
  }
  const hms = (unix) => (unix ? fmtRecv(unix) : "");
  function renderPeek(inc) {
    const body = $("#peek-body"), st_ = $("#peek-status");
    $("#peek-new").href = peekHref(inc.id);
    show($("#peek-open"), !BOARD && !inc.loading && !inc.error);     // (the wall board only shows)
    if (inc.loading || inc.error) {
      setText($("#peek-title"), inc.error ? "Not loaded" : "Loading");
      show(st_, false);
      body.replaceChildren(el("div", inc.error ? "error" : "dim", inc.error || "…"));
      return;
    }
    setText($("#peek-title"), [incTitle(inc), typeLabel(inc.type, inc.subtype)].filter(Boolean).join(" · "));
    const es = eventStatus(inc);
    stBadge(st_, es.name, es.bg);
    show(st_, true);
    const facts = el("div", "pk-facts small");
    const fact = (k, v) => {
      if (!v) return;
      const g = el("span");
      g.append(el("span", "dim", `${k} `), el("b", "", v));
      facts.append(g);
    };
    fact("Received", hms(inc.created_at));
    if (inc.closed_at) {
      fact("Closed", hms(inc.closed_at));
      fact("Duration", fmtDur(inc.closed_at - inc.created_at));
    }
    fact("Disposition", inc.disposition ? nameOf("dispositions", inc.disposition) : "");
    const where = el("div", "pk-facts");
    where.append(el("b", "", locText(inc) || "No location"));
    if (inc.cross_street) where.append(el("span", "dim", ` · ${inc.cross_street}`));
    const parts = [where, facts];
    const units = inc.assignments || [];
    if (units.length) {
      const t = el("table", "pk-units small");
      const hr = el("tr");
      for (const h of ["Unit", "Disp", "Enrt", "OnSc", "Clr"]) hr.append(el("th", "", h));
      t.append(hr);
      for (const a of units) {
        const tr = el("tr");
        tr.append(el("td", "", a.name));
        for (const k of ["dispatched_at", "enroute_at", "onscene_at", "cleared_at"]) tr.append(el("td", "t", a[k] ? fmtTime(a[k], true) : "—"));
        t.append(tr);
      }
      parts.push(sec("Units", t));
    }
    const notes = (inc.events || []).filter((e) => e.kind === "note");
    if (inc.remarks || notes.length) {
      const ol = el("ol", "pk-lines");
      if (inc.remarks) ol.append(line({ at: inc.created_at, kind: "remarks", text: inc.remarks, operator: "" }));
      for (const e of notes) ol.append(line(e));
      parts.push(sec("Comments", ol));
    }
    const ev = el("ol", "pk-lines");
    for (const e of inc.events || []) ev.append(line(e));
    parts.push(sec(`Timeline · ${(inc.events || []).length}`, ev));
    body.replaceChildren(...parts);
  }
  function sec(title, node) {
    const s = el("section", "pk-sec");
    s.append(el("div", "h2", title), node);
    return s;
  }
  function line(e) {
    const li = el("li", e.label ? "ev-late" : "");
    const meta = el("div", "meta");
    meta.append(el("span", "t", fmtTime(e.at, true)), el("span", `ek ${e.kind}`, e.kind === "remarks" ? "remarks" : EVENT_KINDS[e.kind] || e.kind));
    if (e.operator) meta.append(opSpan(e.operator));
    const lc = labelChip(e);
    if (lc) meta.append(lc);
    li.append(meta, el("div", "txt", e.kind === "note" && e.units ? noteText(e) : e.text));
    return li;
  }
  $("#peek-close").addEventListener("click", peekClose);
  $("#peek-open").addEventListener("click", peekOpen);

  function forIncident(text) {
    const inc = st.inc;
    if (!inc) return;
    noteForm($("#d-premise-form"), { incident_id: inc.id, text, label: inc.address }, () => {
      if (text && $("#note-text").value === text) $("#note-text").value = "";
      reload();
    });
  }

  $("#d-here-toggle").addEventListener("click", () => {
    st.open = !st.open;
    remember(st.open);
    if (st.inc) renderHere(st.inc);
  });
  $("#d-here-note").addEventListener("click", () => forIncident(""));
  $("#note-premise").addEventListener("click", () => forIncident($("#note-text").value.trim()));

  return { card, points, noteForm, noteRow, expire, restore, atAddress, hereNodes, ownRows, county, facts, CATS, PRIO, title, day, isoDay, peek, peekClose, peekHref };
})();
