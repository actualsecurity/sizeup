// Search's Site information tab (#1181, #1448): a building's page, or the list, on one map. Here: the tab, its map, the
// list's filter, the Building section and the editor of the county's buildings and ours over them; site-info.js has the
// page's Notes, Pre-plan and Documents. Everyone signed in looks; app admins add, outline, merge, split, retire and
// undo. Its markup is in cad.html (#sv-site), search-view.js opens and closes it; the API: docs/buildings-api.md; the
// geometry and the words: bldg-geom.js.
//
//   Open      Search, Site information (/cad#search?tab=site). The one place.
//   Page      an address searched, a row, or a building on the map: Building, Notes, Pre-plan, Documents. Edit (admins)
//             opens the editor in the page's place.
//   List      nothing picked: the filter's (Notes, Pre-plan, Documents, Buildings; admins also Not on map, Retired,
//             County changed, History), by the Search page's box.
//   Never in  nothing modal. A new call, a new alarm or a page on an open one, with a building open for editing,
//   the way   leaves Search for the view that was under it: the console is as it always is, with a bar to Resume. What
//             is unsaved is kept (also over a reload: sessionStorage) and asked about before it is dropped, and the
//             editor's questions are closed ("Keep editing"). Leaving the tab by hand with work unsaved shows the bar.
//   Late      what the hub answers late, or never, changes nothing the person can't see: editing waits while a request
//   answers   is out, an older map click's answer is left, what is saved is what was previewed, and work is not dropped
//             because a re-read failed.
//   Saving    every change shows the hub's preview first, then Save. Nothing is written by drawing.
//   409       who changed it, the building read again, and what was done here kept: "Put mine back".
//
// Also here, for every console: when buildings change (state preplan.gen moves with each) the map layers are asked for
// again, so 2D and 3D show it at once (gislayers.js reloads a tiled layer whose rev moved).
"use strict";

window.BldgEdit = (() => {
  const G = window.BldgGeom;
  const KEY = "sizeup.bldgEdit";
  const MIN_ZOOM = 15;
  const OPEN = ["queued", "pending", "active"];
  const TIMEOUT_MS = 20000;
  const FIELDS = [["name", "Name"], ["height_ft", "Height ft"], ["floors", "Floors"], ["notes", "Notes"], ["addresses", "Addresses"]];
  // the list's filter (the first four everyone's; the rest admins')
  const FILTERS = [["notes", "Notes"], ["preplan", "Pre-plan"], ["docs", "Documents"], ["ours", "Buildings"], ["provisional", "Not on map"], ["retired", "Retired"], ["decision", "County changed"], ["history", "History"]];
  const SHARED = ["notes", "preplan", "docs", "ours"];
  const FORMS = ["#sv-pp-form", "#sv-pp-docs-form", "#si-note-form", "#sv-pp-list-form", "#sv-docs-list-form"];
  // active: opened or restored; paused: not on the screen. panel: "b" a building's page (place, work) or its editor,
  // "list" the list (work kept).
  const S = { active: false, paused: true, news: false, panel: "list", filter: "notes", place: "", editing: false, opened: "", asked: false, q: "", qseq: 0, found: null, flown: "",
              work: null, preview: null, done: null, conflict: null, err: "",
              busy: false, lists: {}, decisions: 0, map: null, ready: false, box: null, seq: 0, markers: [], labels: [], corner: null,
              view: null, seen: null, gen: null, restored: false, admin: false, pressed: false, released: false,
              ask: null, drop: null, focus: "", picking: 0, loads: {} };
  // the building on the screen
  const cur = () => (S.panel === "b" ? S.work : null);
  const onPage = () => S.panel === "b" && !!(S.work || S.place);
  // the editor is in the page's place
  const editing = () => { const w = cur(); return !!w && w.type !== "empty" && (S.editing || w.type === "add") && admin(); };
  const placeOf = (w) => (w && w.info && (w.info.addresses || [])[0]) || "";
  // a form of the page's (a point, a document, a note): the map's clicks and Escape are its own
  const formOpen = () => FORMS.some((f) => { const n = $(f); return !!n && !n.hidden && n.getClientRects().length > 0; });
  const $ = (sel) => document.querySelector(sel);

  function h(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }
  // local: nothing is sent, so a lost connection leaves it on (live.js LiveConn)
  function button(text, cls, fn, { key = "", title = "", local = true, off = false } = {}) {
    const b = h("button", cls, text);
    b.type = "button";
    if (local) b.setAttribute("data-local", "");
    b.dataset.key = key || text;
    if (title) b.title = title;
    b.disabled = !!off;
    b.addEventListener("click", (e) => { e.stopPropagation(); fn(); });
    return b;
  }
  const admin = () => { try { return !!(window.canDo && canDo("app")) && !BOARD; } catch (_) { return false; } };
  const copy = (x) => (x === undefined ? x : JSON.parse(JSON.stringify(x)));
  const eq = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const hhmm = (t) => (t ? new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }) : "");
  const lines = (s) => String(s || "").split("\n").map((x) => x.trim()).filter(Boolean);
  const who = () => (typeof operator === "function" ? operator() : "");
  const newKey = () => `web-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

  // ---- the hub ------------------------------------------------------------------------------------------------------
  async function call(path, body) {
    const writes = body !== undefined && path !== "/preview";
    try {
      const r = await fetch(`/api/cad/buildings${path}`, { credentials: "same-origin", signal: AbortSignal.timeout(TIMEOUT_MS),
        ...(body === undefined ? { cache: "no-store" }
          : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...body, operator: who() }) }) });
      let data = null;
      try { data = await r.json(); } catch (_) { /* not JSON */ }
      // lost: a write that may or may not have happened
      return { ok: r.ok && !!data, status: r.status, data: data || {}, error: (data && data.error) || `${r.status} ${r.statusText}`,
               lost: writes && !(data && data.error) && (r.ok || r.status >= 500) };
    } catch (_) {
      return { ok: false, status: 0, data: {}, lost: writes, error: writes ? "No answer: check History before saving again" : "No connection" };
    }
  }
  const at = (ll) => call(`/at?lat=${ll[1].toFixed(7)}&lon=${ll[0].toFixed(7)}`);

  // ---- what is being worked on --------------------------------------------------------------------------------------
  function fieldsOf(b) {
    return { name: b.name || "", height_ft: b.height_ft == null ? "" : String(b.height_ft), floors: b.floors == null ? "" : String(b.floors),
             notes: b.notes || "", addresses: (b.addresses || []).join("\n") };
  }
  function work(type, info, extra) {
    const fields = fieldsOf(info);
    const geom = info.geometry ? copy(info.geometry) : null;
    return { type, info, target: null, orig: fields, fields: { ...fields }, unlink: [], geom0: geom, geom: copy(geom), undo: [],
             tool: "", draw: [], sources: [], cut: [], parts: [], mode: "line", assign: [], choice: {}, auto: null, ...extra };
  }
  const ofBuilding = (b) => work("building", b, { target: { id: b.id, version: b.version } });
  const ofCounty = (c) => work("county", c, { target: { ref: c.ref } });
  function fromAnswer(data, ll) {
    const b = data.building;
    if (b) return { ...ofBuilding(b), at: ll };
    if (data.county) return { ...ofCounty(data.county), at: ll };
    return work("empty", {}, { at: ll });
  }
  const dirty = (w = S.work) => !!w && (!eq(w.fields, w.orig) || !eq(w.geom, w.geom0) || w.unlink.length > 0 || w.draw.length > 0
    || w.cut.length > 0 || w.parts.length > 0 || w.sources.length > 1);
  const unsaved = () => dirty() || !!(S.conflict && S.conflict.mine && dirty(S.conflict.mine));
  function title(w) {
    const b = w.info;
    if (w.type === "add") return "New building";
    if (w.type === "empty") return "No building here";
    return b.name || (b.addresses || [])[0] || (w.type === "county" ? "County building" : `Building ${b.id}`);
  }
  const sourceOf = (w) => ({ key: w.info.ref, target: w.target, info: w.info });

  // only what was changed is sent (a county building's own addresses and height stay the county's otherwise)
  function changed(w) {
    const out = {};
    for (const [k] of FIELDS) {
      if (w.fields[k] === w.orig[k]) continue;
      const v = w.fields[k];
      if (k === "addresses") out[k] = lines(v);
      else if (k === "height_ft" || k === "floors") out[k] = String(v).trim() === "" ? null : Number(v);
      else out[k] = v.trim();
    }
    const listed = new Set(lines(w.fields.addresses));
    const unlink = w.unlink.filter((a) => !listed.has(a));                 // (not one that is back on the list)
    if (unlink.length) out.unlink = unlink;
    return out;
  }
  function body(w) {
    if (w.sources.length > 1) return { op: "merge", sources: w.sources.map((s) => s.target), ...changed(w) };
    if (w.parts.length) {
      const chosen = (i) => w.assign.filter((a) => w.choice[a] === String(i));
      const parts = w.parts.map((p, i) => ({
        geometry: p.geometry, ...(p.name.trim() ? { name: p.name.trim() } : {}),
        ...(w.auto && chosen(i).length ? { addresses: [...(w.auto[i] || []), ...chosen(i)] } : {}),
      }));
      const unlink = w.assign.filter((a) => w.choice[a] === "unlink");
      return { op: "split", source: w.target, parts, ...(unlink.length ? { unlink } : {}) };
    }
    if (w.type === "add") {
      const f = Object.fromEntries(Object.entries(changed(w)).filter(([, v]) => v !== null && v !== "" && !(Array.isArray(v) && !v.length)));
      return { op: "add", key: w.key, ...f, ...(w.geom ? { geometry: w.geom } : { lat: w.at[1], lon: w.at[0] }) };
    }
    return { op: "edit", ...w.target, ...changed(w), ...(eq(w.geom, w.geom0) || !w.geom ? {} : { geometry: w.geom }) };
  }
  const ready = (w) => {
    if (!w) return false;
    if (w.draw.length || w.cut.length) return false;                        // something half drawn
    if (w.tool === "merge") return w.sources.length > 1;
    if (w.tool === "split") return w.parts.length > 1 && w.assign.every((a) => w.choice[a]);
    if (w.type === "add") return !!(w.geom || w.fields.name.trim() || lines(w.fields.addresses).length);
    return dirty(w);
  };

  // ---- questions ----------------------------------------------------------------------------------------------------
  // The editor's own yes / no. Its buttons work with no connection, and a call or an alarm closes it as "no".
  async function ask(text, opts) {
    closeAsk();
    const answer = UI.confirm(text, opts);
    const box = S.ask = document.body.lastElementChild;      // (the dialog it just added)
    for (const b of box.querySelectorAll("button")) b.setAttribute("data-local", "");
    const yes = await answer;
    if (S.ask === box) S.ask = null;
    return yes;
  }
  function closeAsk() {
    if (S.ask) UI.dialog.close(S.ask);
    S.ask = null;
  }

  // ---- preview, save, undo ------------------------------------------------------------------------------------------
  // One request at a time: while it is out nothing is edited (render()), so its answer is about what is on the screen.
  async function send(fn) {
    if (S.busy) return;
    const a = document.activeElement;
    S.focus = a && $("#be-root") && $("#be-root").contains(a) ? a.dataset.key || "" : "";
    S.busy = true;
    S.err = "";
    S.done = null;
    render();
    try { await fn(); } finally { S.busy = false; render(); }
  }
  const review = (b) => send(async () => {
    const w = S.work;
    if (b.op === "add" && w.lost) {                  // a Save got no answer: did it happen?
      const found = await added(w.lost);
      if (S.work !== w) return;
      if (found === null) { S.err = "No connection"; return; }
      if (found) return adopt(w, found, {});
    }
    const r = await call("/preview", b);
    if (S.work !== w) return;                        // left meanwhile (Exit)
    if (r.ok) {
      S.preview = { op: b.op, body: b, result: r.data };
      S.conflict = null;
      // where Save takes something off the map, Enter pressed again goes Back instead
      S.focus = b.op === "retire" || (b.op === "decide" && b.take === "theirs") ? "Back" : "Save";
      return;
    }
    if (r.status === 409) return conflict(r);
    if (r.data.assign && b.op === "split") return askParts(w, b, r.data.assign);
    // "Keep ours" would hide what the county has beyond ours: the box says what to do instead
    if (r.data.disappear && b.op === "decide") { w.refused = true; w.info.decision.disappear = r.data.disappear; return; }
    S.err = r.error;
  });
  // A split that can't tell whose an address is: ask. A second preview with those left out says what each part gets
  // by itself, which the part has to keep listing once it is told any.
  async function askParts(w, b, labels) {
    const probe = await call("/preview", { op: "split", source: b.source, unlink: labels,
                                           parts: b.parts.map(({ addresses, ...p }) => p) });
    if (S.work !== w) return;
    if (probe.status === 409) return conflict(probe);
    if (!probe.ok) { S.err = probe.error; return; }
    w.auto = probe.data.buildings.filter((x) => x.state === "live").map((x) => x.addresses);
    w.assign = [...new Set([...w.assign, ...labels])];
  }

  // The building an add with no answer made, if it made one: false when none, null when that can't be told.
  async function added(sent) {
    const r = await call("?state=all");
    if (!r.ok) return null;
    const near = (a, b) => Math.abs(a - b) < 2e-6;
    const box = (g) => { const p = G.polysOf(g).flat(2); return [0, 1].flatMap((i) => [Math.min(...p.map((x) => x[i])), Math.max(...p.map((x) => x[i]))]); };
    return r.data.buildings.find((b) => (b.state === "live" || b.state === "provisional")
      && b.name === sent.fields.name.trim()
      && (sent.geom ? !!b.geometry && box(b.geometry).every((v, i) => near(v, box(sent.geom)[i]))
                    : !b.geometry && near(b.lat, sent.at[1]) && near(b.lon, sent.at[0]))) || false;
  }
  // An add that had been saved already: the building as saved, with what was changed since that send as an edit of it.
  function adopt(w, made, extra) {
    const sent = w.lost || { fields: w.fields, geom: w.geom };
    const next = ofBuilding(made);
    for (const [k] of FIELDS) if (w.fields[k] !== sent.fields[k]) next.fields[k] = w.fields[k];
    if (w.geom && !eq(w.geom, sent.geom)) next.geom = copy(w.geom);
    S.work = next;
    S.preview = null;
    S.done = { ...extra, text: dirty(next) ? "Already saved · your changes are not in it yet" : "Already saved" };
    reload();
  }
  const save = () => send(async () => {
    const w = S.work;
    const { op, body: b } = S.preview;
    const { op: _drop, ...rest } = b;
    const sent = { fields: copy(w.fields), geom: copy(w.geom), at: w.at };
    const r = await call(`/${op}`, rest);
    if (S.work !== w) return reload();               // left meanwhile (Exit): nothing of it is brought back
    if (r.status === 409) return conflict(r);
    if (!r.ok) {
      if (r.lost && op === "add") w.lost = w.lost || sent;
      S.err = r.error;
      return;
    }
    const made = (r.data.buildings || []).filter((x) => x.state === "live" || x.state === "provisional");
    S.conflict = null;
    if (r.data.repeat && made.length === 1) return adopt(w, made[0], { change: r.data.change });
    S.preview = null;
    S.work = made.length === 1 ? ofBuilding(made[0]) : null;
    if (!S.work) S.place = "";                          // (retired, split: the list, with what was saved)
    const moved = G.counts(r.data.moved || {});
    S.done = { change: r.data.change, text: moved ? `Saved · ${moved} moved` : "Saved" };
    S.focus = "done";                                   // (the words "Saved", not the Undo beside them)
    reload();
  });
  const undo = (change) => send(async () => {
    const r = await call("/undo", { change });
    if (!r.ok) { S.err = r.error; reload(); return; }
    S.preview = null;
    S.work = dirty() ? S.work : null;
    if (!S.work) S.place = "";
    S.done = { text: r.data.left ? `Undone · ${r.data.left} left as changed since` : "Undone" };
    reload();
  });

  // The same building read again: {target, info, type}, or null. It is found by the id the hub names, by its own id, or
  // by a point really inside it, and it has to be the same outline (or a building of ours over that county one).
  async function fresh(target, info, id) {
    const ours = (b) => ({ target: { id: b.id, version: b.version }, info: b, type: "building" });
    if (target.id) {
      const r = await call(`/${target.id}`);
      return r.ok ? ours(r.data.building) : null;
    }
    const same = (b) => !!b && ((b.county || []).includes(target.ref) || eq(b.geometry, info.geometry));
    if (id) {
      const r = await call(`/${id}`);
      if (r.ok && same(r.data.building)) return ours(r.data.building);
    }
    const r = await at(G.within(info.geometry));
    if (r.ok && same(r.data.building)) return ours(r.data.building);
    const c = r.ok ? r.data.county : null;
    return c && eq(c.geometry, info.geometry) ? { target: { ref: c.ref }, info: c, type: "county" } : null;
  }
  // Changed by someone else. The work stays as it is until the building has been read again.
  async function conflict(r) {
    const w = S.work;
    S.preview = null;
    if (!w || w.type === "add") { S.err = r.error; return; }
    const olds = w.sources.length ? w.sources : [sourceOf(w)];
    const got = await Promise.all(olds.map((s) => fresh(s.target, s.info, r.data.id)));
    if (S.work !== w) return;
    if (olds.length > 1) {
      const whole = await merged(olds, got);
      if (S.work !== w) return;
      if (whole) return alreadyMerged(w, whole);
    }
    const i = olds.findIndex((s, k) => got[k] && (!eq(got[k].target, s.target) || got[k].info.id === r.data.id));
    const moved = got[Math.max(0, i)];
    const by = moved && moved.info.updated_by;
    const note = by ? `Changed by ${by} · ${hhmm(moved.info.updated_at)}` : "Changed since it was read";
    // gone, or no longer something this can be done to (merged, retired ...)
    const off = got.find((g, k) => g && g.info.state && !["live", "provisional"].includes(g.info.state)
      && g.info.state !== olds[k].info.state);
    if (got.some((g) => !g) || off) {
      S.conflict = { note: `${note} · ${off ? `now ${off.info.state}` : "not read again"}`, mine: null, again: r.data.id || 0 };
      return;
    }
    const mine = copy(w);
    mine.sources = mine.sources.map((s, k) => ({ key: got[k].info.ref, target: got[k].target, info: got[k].info }));
    const own = got[Math.max(0, olds.findIndex((s) => eq(s.target, mine.target)))];
    S.conflict = { note, mine, now: { target: own.target, info: own.info, type: own.type } };
    S.work = own.type === "building" ? ofBuilding(own.info) : ofCounty(own.info);
    reload();
  }
  // The building a merge's sources are already part of, if any are: read twice over, or listed by another, or merged
  // away (then it is the one standing where that source was).
  async function merged(olds, got) {
    const live = got.filter((g) => g && g.type === "building" && ["live", "provisional"].includes(g.info.state));
    const holds = live.find((g) => got.filter((x) => x && x.info.id === g.info.id).length > 1
      || olds.some((s, k) => got[k] !== g && s.target.ref && (g.info.county || []).includes(s.target.ref)));
    if (holds) return holds.info;
    const k = got.findIndex((g) => g && g.info.state === "merged");
    if (k < 0 || !olds[k].info.geometry) return null;
    const r = await at(G.within(olds[k].info.geometry));
    return r.ok && r.data.building && r.data.building.state === "live" ? r.data.building : null;
  }
  // out of the merge, on the merged building; what was typed and isn't in it stays, as an edit
  function alreadyMerged(w, made) {
    const next = ofBuilding(made);
    for (const [k] of FIELDS) if (k !== "addresses" && w.fields[k] !== w.orig[k]) next.fields[k] = w.fields[k];
    S.work = next;
    S.conflict = null;
    S.done = { text: dirty(next) ? "Already merged · your changes are not in it yet" : "Already merged" };
    S.focus = "done";
    reload();
  }
  // what was done here, over the building as it is now: what I did not change takes the new value
  function putBack() {
    const { mine, now } = S.conflict;
    const since = S.work;                                                       // what was typed after the answer stays
    const base = now.type === "building" ? ofBuilding(now.info) : ofCounty(now.info);
    const fields = { ...base.fields };
    for (const [k] of FIELDS) {
      if (mine.fields[k] !== mine.orig[k]) fields[k] = mine.fields[k];
      if (since && since.fields[k] !== since.orig[k]) fields[k] = since.fields[k];
    }
    const geom = since && !eq(since.geom, since.geom0) ? since.geom : eq(mine.geom, mine.geom0) ? base.geom : mine.geom;
    S.work = { ...base, fields, unlink: mine.unlink, geom, undo: mine.undo, tool: mine.tool, sources: mine.sources,
               parts: mine.parts, mode: mine.mode, assign: mine.assign, choice: mine.choice, auto: mine.auto, at: mine.at };
    S.conflict = null;
    render();
  }

  // ---- choosing -----------------------------------------------------------------------------------------------------
  async function letGo(text = "Discard unsaved changes?") {
    if (!unsaved()) return true;
    return ask(text, { ok: "Discard", cancel: "Keep editing" });
  }
  async function choose(w, mine = ++S.picking, edit = editing()) {
    if (S.busy || !(await letGo()) || S.busy || mine !== S.picking) return false;
    if (!(await SiteInfo.leave(placeOf(w))) || S.busy || mine !== S.picking) return false;
    S.work = w;
    S.preview = S.conflict = S.done = null;
    S.err = "";
    S.corner = null;
    S.panel = w ? "b" : "list";
    S.editing = !!w && edit;
    S.place = placeOf(w);
    S.found = null;
    render();
    return true;
  }
  async function pick(ll) {
    if (formOpen()) return;
    const mine = ++S.picking;                          // a later click's answer wins, however they arrive
    const r = await at(ll);
    if (mine !== S.picking || S.busy || !S.active || S.paused) return;
    if (!r.ok) { S.err = r.error; render(); return; }
    const w = cur();
    if (w && w.tool === "merge") {
      const got = fromAnswer(r.data, ll);
      if (got.type === "empty" || got.info.state === "retired" || !got.info.geometry) return;
      const i = w.sources.findIndex((s) => s.key === got.info.ref);
      if (i > 0) w.sources.splice(i, 1);                                     // the first stays: it is the one selected
      else if (i < 0 && w.sources.length < 16) w.sources.push(sourceOf(got));
      S.preview = null;
      render();
      return;
    }
    const got = fromAnswer(r.data, ll);
    if (got.type === "empty" && !admin()) return choose(null, mine);
    await choose(got, mine, false);                    // the page; editing is asked for
  }
  // the editor, left for the building's page
  async function done() {
    if (S.busy || !(await letGo())) return;
    const w = cur();
    if (!w) return;
    if (w.type === "add") { S.work = null; back(); return; }
    const at = w.at;
    S.work = w.type === "county" ? ofCounty(w.info) : w.type === "building" ? ofBuilding(w.info) : w;
    S.work.at = at;
    S.preview = S.conflict = null;
    S.corner = null;
    S.err = "";
    S.editing = false;
    render();
  }
  async function toList() {
    if (await SiteInfo.leave(null)) back();
  }
  // back to the list: what is unsaved stays, and is the list's first row
  function back() {
    if (S.busy) return;
    S.picking++;
    if (!unsaved() && !(S.work && S.work.tool)) S.work = S.preview = S.conflict = null;
    S.panel = "list";
    S.editing = false;
    S.place = "";
    S.found = null;
    S.corner = null;
    S.err = "";
    SiteInfo.stale();
    render();
    reload();
  }
  function edit() {
    S.editing = true;
    S.done = null;
    render();
    toMap();
  }

  // ---- the tools ----------------------------------------------------------------------------------------------------
  function step(w) {
    w.undo.push(copy({ geom: w.geom, draw: w.draw, cut: w.cut, parts: w.parts, tool: w.tool }));
    if (w.undo.length > 60) w.undo.shift();
    S.preview = null;
  }
  function undoStep() {
    const w = cur();
    if (S.busy || !w || !w.undo.length) return;
    const was = w.parts.length;
    Object.assign(w, w.undo.pop());
    if (w.parts.length !== was) { w.assign = []; w.choice = {}; w.auto = null; }
    S.preview = null;
    S.corner = null;
    render();
  }
  function tool(name) {
    const w = S.work;
    S.picking++;
    S.preview = null;
    S.err = "";
    S.corner = null;
    w.undo = [];
    w.tool = name === "outline" && !w.geom ? "draw" : name;
    w.draw = [];
    w.cut = [];
    w.parts = [];
    w.assign = [];
    w.choice = {};
    w.auto = null;
    w.sources = name === "merge" ? [sourceOf(w)] : [];
    render();
    toMap();
  }
  function toMap() {
    const box = $("#be-root .be-mapbox");
    if (box && window.matchMedia("(max-width: 1100px)").matches) box.scrollIntoView({ block: "start" });
  }
  // what a tool holds that nothing else does: a line or an outline being drawn, parts, the others of a merge
  const drawn = (w) => w.draw.length > 0 || w.cut.length > 0 || w.parts.length > 0 || w.sources.length > 1;
  async function switchTool(name, after) {
    const w = S.work;
    if (S.busy || (drawn(w) && !(await ask("Drop what is drawn?", { ok: "Discard", cancel: "Keep editing" })))) return;
    if (S.work !== w) return;
    tool(name);
    if (after) after();
  }
  const endTool = () => switchTool("");
  function deleteCorner() {
    const w = cur(), c = S.corner;
    if (S.busy || !w || !c || w.tool !== "outline") return;
    const polys = G.polysOf(w.geom);
    const ring = polys[c.poly][c.ring];
    if (ring.length <= 3) return;
    step(w);
    ring.splice(c.i, 1);
    w.geom = G.geomOf(polys);
    S.corner = null;
    render();
  }
  function closeDraw() {
    const w = S.work;
    if (w.draw.length < 3) return;
    const geometry = G.geomOf([[w.draw]]);
    step(w);
    w.draw = [];
    if (w.tool === "split") {
      w.parts.push({ geometry, name: "" });
      w.assign = [];
      w.choice = {};
      w.auto = null;
    } else {
      w.geom = geometry;
      w.tool = "outline";
    }
    render();
  }
  function cut() {
    const w = S.work;
    const out = G.splitByLine(w.geom0, w.cut);
    if (out.error) { S.err = out.error; render(); return; }
    step(w);
    w.parts = out.parts.map((geometry) => ({ geometry, name: "" }));
    w.cut = [];
    S.err = "";
    render();
  }
  function mapClick(e) {
    if (S.busy || S.released || formOpen()) return;
    if (e.point && S.map.getLayer("pp-icons") && S.map.queryRenderedFeatures(e.point, { layers: ["pp-icons"] }).length) return;
    const t = e.originalEvent && e.originalEvent.target;
    if (t && t.closest && t.closest(".be-corner")) return;
    const ll = G.round([e.lngLat.lng, e.lngLat.lat]);
    const w = cur(), tol = window.matchMedia("(pointer: coarse)").matches ? 22 : 10;
    if (w && (w.tool === "draw" || (w.tool === "split" && w.mode === "parts"))) {
      if (w.draw.length >= 3) {
        const p = S.map.project(w.draw[0]);
        if (Math.hypot(p.x - e.point.x, p.y - e.point.y) <= tol * 1.4) return closeDraw();
      }
      step(w);
      w.draw.push(ll);
      return render();
    }
    if (w && w.tool === "split") {
      if (w.parts.length) return;
      step(w);
      w.cut.push(ll);
      return render();
    }
    if (w && w.tool === "outline") {
      const polys = G.polysOf(w.geom);
      const hit = G.nearestEdge(polys, e.point, (x) => S.map.project(x), (p) => S.map.unproject(p).toArray(), tol);
      if (!hit) return;
      step(w);
      polys[hit.poly][hit.ring].splice(hit.edge + 1, 0, hit.ll);
      w.geom = G.geomOf(polys);
      S.corner = { poly: hit.poly, ring: hit.ring, i: hit.edge + 1 };
      return render();
    }
    pick(ll);
  }

  // ---- the map ------------------------------------------------------------------------------------------------------
  const fc = (features) => ({ type: "FeatureCollection", features });
  const feat = (geometry, props = {}) => ({ type: "Feature", geometry, properties: props });
  function token(name, fallback) {
    try { return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback; } catch (_) { return fallback; }
  }
  function makeMap(box) {
    const sc = cad.scene;
    const view = S.view || { center: sc.home.center, zoom: 17 };
    const map = new maplibregl.Map({ container: box, style: buildMapStyle(sc), center: view.center, zoom: Math.max(view.zoom, 18),
                                     attributionControl: { compact: true }, maxPitch: 0, dragRotate: false, fadeDuration: 0 });
    map.touchZoomRotate.disableRotation();
    map.doubleClickZoom.disable();
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    S.map = map;
    S.ready = false;
    S.box = null;
    map.on("load", () => {
      if (map !== S.map) return;
      if (map.getLayer("building")) map.setLayoutProperty("building", "visibility", "none");   // OpenStreetMap's: not ours to edit
      const own = token("--info", "#6AA6E8"), county = token("--dim", "#9AA3AD"), sel = token("--accent-text", "#EE6475");
      const warn = token("--warn", "#E0A030"), ok = token("--ok", "#3FB86B");
      const paint = (id, color, { fill = 0, width = 1.5, dash = null, filter = null } = {}) => {
        map.addSource(id, { type: "geojson", data: fc([]), ...(id === "be-bldg" ? { attribution: "Westchester County GIS" } : {}) });
        if (fill) map.addLayer({ id: `${id}-fill`, type: "fill", source: id, paint: { "fill-color": color, "fill-opacity": fill } });
        map.addLayer({ id: `${id}-line`, type: "line", source: id, ...(filter ? { filter } : {}), layout: { "line-join": "round" },
                       paint: { "line-color": color, "line-width": width, ...(dash ? { "line-dasharray": dash } : {}) } });
      };
      paint("be-bldg", ["case", ["boolean", ["get", "own"], false], own, county], { fill: 0.22 });
      paint("be-sel", sel, { width: 3 });
      paint("be-county", warn, { width: 3, dash: [2, 1.5] });
      paint("be-part", ok, { fill: 0.18, width: 2.5 });
      paint("be-draft", ok, { fill: 0.25, width: 2.5 });
      paint("be-pen", warn, { width: 2.5, dash: [2, 1.5] });
      map.addLayer({ id: "be-pen-pt", type: "circle", source: "be-pen", filter: ["==", ["geometry-type"], "Point"],
                     paint: { "circle-color": warn, "circle-radius": 5, "circle-stroke-color": "#15181B", "circle-stroke-width": 1.5 } });
      S.ready = true;
      tiles();
      draw();
      SiteInfo.remap();
    });
    map.on("click", mapClick);
    map.on("moveend", () => tiles());
    const canvas = map.getCanvas();
    canvas.setAttribute("aria-label", "Buildings map. Enter: the building at the centre");
    canvas.addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      e.preventDefault();
      const c = map.getCenter();
      mapClick({ lngLat: c, point: map.project(c), originalEvent: e });
    });
  }
  // the buildings in view (the merged layer), asked for again when the map leaves the box or something was changed
  function tiles(again) {
    const map = S.map;
    if (!map || !S.ready) return;
    const zoomed = map.getZoom() >= MIN_ZOOM;
    const zoom = $("#be-zoom");
    if (zoom) { zoom.textContent = "Zoom in"; zoom.hidden = zoomed; }
    if (!zoomed) return;
    const b = map.getBounds();
    const [w, s, e, n] = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()];
    if (!again && S.box && w >= S.box[0] && s >= S.box[1] && e <= S.box[2] && n <= S.box[3]) return;
    const dx = (e - w) * 0.35, dy = (n - s) * 0.35;
    const box = [w - dx, s - dy, e + dx, n + dy].map((x) => Math.round(x * 1e5) / 1e5);
    const seq = ++S.seq;
    fetch(`/api/cad/gis/buildings?bbox=${box.join(",")}`, { credentials: "same-origin", cache: "no-cache" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`${r.status}`))))
      .then((d) => {
        if (seq !== S.seq || map !== S.map) return;
        S.box = box;
        const src = map.getSource("be-bldg");
        if (src) src.setData(fc(d.features.map((f) => feat(f.geometry, { own: String(f.id).startsWith("own-") }))));
      })
      .catch((e2) => {
        console.error("buildings", e2);
        if (seq !== S.seq || map !== S.map) return;
        S.box = null;                                      // asked again at the next move
        if (zoom) { zoom.textContent = "Map not current"; zoom.hidden = false; }
      });
  }
  function draw() {
    const map = S.map;
    if (!map || !S.ready) return;
    const set = (id, features) => { const src = map.getSource(id); if (src) src.setData(fc(features)); };
    const w = cur(), p = w && S.preview;
    const geoms = (list) => list.filter((x) => x && x.geometry).map((x) => feat(x.geometry));
    set("be-sel", w ? (w.sources.length ? geoms(w.sources.map((s) => s.info)) : w.geom0 ? [feat(w.geom0)] : [])
      : geoms(S.found ? S.found.county : []));
    set("be-county", w && w.info.decision ? geoms(w.info.decision.now) : []);
    set("be-part", p ? geoms(p.result.buildings.filter((x) => x.state === "live")) : w ? geoms(w.parts) : []);
    set("be-draft", w && w.geom && !p && (w.tool === "outline" || !eq(w.geom, w.geom0)) ? [feat(w.geom)] : []);
    const pen = w ? (w.draw.length ? w.draw : w.cut) : [];
    numbers(p ? (p.op === "split" ? p.result.buildings.filter((x) => x.state === "live") : []) : w ? w.parts : []);
    set("be-pen", [...(pen.length > 1 ? [feat({ type: "LineString", coordinates: pen })] : []),
                   ...pen.map((c) => feat({ type: "Point", coordinates: c }))]);
    corners();
  }
  function numbers(parts) {
    for (const m of S.labels) m.remove();
    S.labels = parts.map((x, i) => new maplibregl.Marker({ element: h("div", "be-num", String(i + 1)) })
      .setLngLat(G.centre(G.polysOf(x.geometry)[0][0])).addTo(S.map));
  }
  function corners() {
    const focused = document.activeElement && document.activeElement.classList.contains("be-corner");
    for (const m of S.markers) m.remove();
    S.markers = [];
    const w = cur();
    if (!S.map || !w || w.tool !== "outline" || S.preview) return;
    let n = 0;
    G.polysOf(w.geom).forEach((poly, p) => poly.forEach((ring, r) => ring.forEach((ll, i) => {
      const on = !!S.corner && S.corner.poly === p && S.corner.ring === r && S.corner.i === i;
      const el = h("button", "be-corner" + (on ? " sel" : ""));
      el.type = "button";
      el.setAttribute("data-local", "");
      el.setAttribute("aria-pressed", String(on));
      const label = `Corner ${++n}`;
      const marker = new maplibregl.Marker({ element: el }).setLngLat(ll).addTo(S.map);
      el.setAttribute("aria-label", label);                                   // (after addTo, which names it itself)
      marker.corner = { poly: p, ring: r, i };
      el.addEventListener("pointerdown", grab);
      el.addEventListener("keydown", (ev) => nudge(ev, marker));
      el.addEventListener("click", (ev) => { ev.stopPropagation(); if (!ev.detail) select(marker); });   // the keyboard
      el.addEventListener("focus", () => { if (!S.pressed) select(marker); });
      S.markers.push(marker);
      if (on && focused) el.focus({ preventScroll: true });
    })));
  }
  function select(marker) {
    S.corner = { ...marker.corner };
    for (const m of S.markers) {
      m.getElement().classList.toggle("sel", m === marker);
      m.getElement().setAttribute("aria-pressed", String(m === marker));
    }
    const del = $("#be-del");
    if (del) del.disabled = G.polysOf(S.work.geom)[marker.corner.poly][marker.corner.ring].length <= 3;
  }
  // the arrow keys move the focused corner a pixel (with Shift, ten)
  function nudge(e, marker) {
    const by = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (!by || S.busy) return;
    e.preventDefault();
    e.stopPropagation();                                 // (not a pan of the map)
    const w = S.work, { poly, ring, i } = marker.corner, far = e.shiftKey ? 10 : 1;
    if (!e.repeat) step(w);
    select(marker);
    const polys = G.polysOf(w.geom), p = S.map.project(polys[poly][ring][i]);
    polys[poly][ring][i] = G.round(S.map.unproject([p.x + by[0] * far, p.y + by[1] * far]).toArray());
    w.geom = G.geomOf(polys);
    render();
  }
  // Where corners stand closer than their targets the targets overlap, and whichever was drawn last is on top: the one
  // taken is the one nearest the pointer. Zooming in sets them apart.
  function grab(e) {
    if (e.button > 0 || S.pressed || S.busy) return;
    e.preventDefault();
    e.stopPropagation();
    const map = S.map, w = S.work, box = map.getCanvasContainer().getBoundingClientRect();
    const down = { x: e.clientX - box.left, y: e.clientY - box.top };
    let at = 0, best = Infinity, from = null;
    S.markers.forEach((m, k) => {
      const p = map.project(m.getLngLat()), d = Math.hypot(p.x - down.x, p.y - down.y);
      if (d < best) { best = d; at = k; from = p; }
    });
    S.pressed = true;
    map.dragPan.disable();                              // (before the map hears of the touch)
    select(S.markers[at]);
    S.markers[at].getElement().focus({ preventScroll: true });
    let moved = false;
    const move = (ev) => {
      if (ev.pointerId !== e.pointerId || S.work !== w || !S.markers[at]) return;
      const dx = ev.clientX - box.left - down.x, dy = ev.clientY - box.top - down.y;
      if (!moved && Math.hypot(dx, dy) < 4) return;
      const { poly, ring, i } = S.markers[at].corner;
      if (!moved) { step(w); moved = true; }
      const polys = G.polysOf(w.geom);
      polys[poly][ring][i] = G.round(map.unproject([from.x + dx, from.y + dy]).toArray());
      w.geom = G.geomOf(polys);
      S.markers[at].setLngLat(polys[poly][ring][i]);
      const src = map.getSource("be-draft");
      if (src) src.setData(fc([feat(w.geom)]));
    };
    const up = (ev) => {
      if (ev && ev.pointerId !== e.pointerId) return;
      S.drop = null;
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", up);
      S.pressed = false;
      map.dragPan.enable();
      // the click that follows is the corner's: the map never heard the press (preventDefault), and once the camera has
      // moved it no longer tells a drag from a click, so a drag would end by adding a corner
      S.released = true;
      setTimeout(() => { S.released = false; }, 0);
      if (moved) setTimeout(render, 0);                 // (after the click, which belongs to the corner pressed)
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", up);
    S.drop = () => up();
  }
  function fly(ll, zoom = 18) {
    if (S.map) S.map.jumpTo({ center: ll, zoom: Math.max(S.map.getZoom(), zoom) });
  }

  // ---- the page -----------------------------------------------------------------------------------------------------
  const narrow = () => window.matchMedia("(max-width: 1100px)").matches;
  // the tab is on the screen (search-view.js)
  function show(filter) {
    if (!S.active || S.paused) S.picking++;
    if (FILTERS.some((f) => f[0] === filter) && !SiteInfo.typed()) {        // an old tab's link: its list
      if (!unsaved()) S.work = null;
      S.filter = filter;
      S.panel = "list";
      S.place = "";
    }
    S.active = true;
    S.paused = S.news = false;
    ensureMap();
    render();
    reload();
  }
  function ensureMap() {
    if (!S.map && window.maplibregl && cad.scene && cad.scene.home) makeMap($("#be-root .be-map"));
    else if (S.map) { S.map.resize(); tiles(true); }
  }
  // it is not: another tab or view
  function hide() {
    if (!S.active || S.paused) return;
    closeAsk();
    if (S.drop) S.drop();
    S.picking++;
    S.paused = true;
    SiteInfo.page(null);
    SiteInfo.sync(false);
    SiteInfo.stale();
    render();
  }
  // a call, a page or an alarm: the editor is put aside, and the console is what was under Search
  function aside() {
    closeAsk();
    // (no editor open: nothing to put aside, the console stays where it is)
    if (S.paused || !S.work || !admin() || !(editing() || unsaved())) return;
    if (narrow()) window.scrollTo(0, 0);               // on a stacked page: up to the queue
    S.news = true;
    leaveView();
    hide();                                            // (leaveView has, by way of search-view.js)
  }
  const tabHash = () => "#search?" + new URLSearchParams(S.q ? { where: S.q, tab: "site" } : { tab: "site" });
  function resume() {
    S.panel = "b";
    S.editing = true;
    S.place = placeOf(S.work);
    S.opened = S.q;
    S.focus = "back";
    if (location.hash === tabHash()) window.dispatchEvent(new HashChangeEvent("hashchange"));
    else location.hash = tabHash();                    // cad.js route() -> search-view.js -> show()
  }
  async function exit() {
    if (!(await letGo())) return;
    closeAsk();
    S.picking++;
    S.work = S.preview = S.conflict = S.done = null;
    S.err = "";
    S.panel = "list";
    S.place = "";
    S.editing = false;
    S.news = false;
    persist();
    render();
  }

  function persist() {
    if (!S.restored) return;                           // (not over the draft before it is read back)
    try {
      if (unsaved()) {
        const view = S.map ? { center: S.map.getCenter().toArray(), zoom: S.map.getZoom() } : S.view;
        sessionStorage.setItem(KEY, JSON.stringify({ work: S.work, conflict: S.conflict, view }));
      } else sessionStorage.removeItem(KEY);
    } catch (_) { /* not kept over a reload */ }
  }
  function restore() {
    let saved = null;
    try { saved = JSON.parse(sessionStorage.getItem(KEY) || "null"); } catch (_) { /* none */ }
    if (!saved || !saved.work || !saved.work.fields) return;
    S.picking++;
    S.work = saved.work;
    S.panel = "b";
    S.editing = true;
    S.place = placeOf(S.work);
    S.conflict = saved.conflict || null;
    S.view = saved.view;
    S.active = true;
    if (!S.paused && S.map && S.view) S.map.jumpTo(S.view);
    render();
  }

  // ---- the panel ----------------------------------------------------------------------------------------------------
  function renderBar() {
    const bar = $("#be-bar");
    const on = S.paused && !!S.work && admin() && (S.news || unsaved());
    bar.hidden = !on;
    const sig = on ? String(unsaved()) : "";
    if (bar.dataset.sig === sig) return;
    bar.dataset.sig = sig;
    bar.replaceChildren(...(on ? [h("span", "", unsaved() ? "Editing buildings paused · unsaved" : "Editing buildings paused"), h("span", "spacer"),
                                  button("Resume", "sm", resume), button("Exit", "sm quiet", exit)] : []));
  }
  function renderHead() {
    const sel = $("#be-filter"), adm = admin();
    for (const o of [...sel.options]) o.hidden = o.disabled = !adm && !SHARED.includes(o.value);
    $("#be-add").hidden = !adm || onPage();
    $("#be-add").disabled = S.busy;
    renderCounts();
    sel.value = S.filter;
    sel.hidden = onPage();                              // a building open: the list's controls are not its
    SiteInfo.head(S.filter, onPage());
  }
  function render() {
    if (!S.active) return;
    persist();
    renderBar();
    if (S.paused) return;
    if (!admin() && !SHARED.includes(S.filter)) S.filter = "ours";
    renderHead();
    const root = $("#be-root"), side = $("#be-side"), tools = $("#be-tools"), col = side.parentNode;
    if (editing() && placeOf(cur()) && placeOf(cur()) !== S.place) {        // (its address may have been saved anew)
      SiteInfo.moved(S.place, placeOf(cur()));
      S.place = placeOf(cur());
    }
    const page = onPage(), edits = editing();
    root.classList.toggle("be-editing", edits);
    const a = document.activeElement;
    const inside = a && (side.contains(a) || tools.contains(a) || $("#si-building").contains(a));
    const key = inside ? a.dataset.key || "" : "";
    const caret = key && typeof a.selectionStart === "number" ? [a.selectionStart, a.selectionEnd] : null;
    const scroll = col.scrollTop;
    const kids = [];
    if (page) {
      const top = h("div", "be-actions");
      top.append(button("‹ List", "sm quiet be-back", toList, { key: "back" }));
      // (a tool's own Done is on the map)
      if (edits && !cur().tool && !S.preview) {
        top.append(h("span", "spacer"), button("Done", "sm", done, { key: "done", title: "Back to the building's page" }));
      }
      kids.push(top);
    }
    if (S.err) { const e = h("div", "error", S.err); e.setAttribute("role", "alert"); kids.push(e); }
    if (S.conflict) kids.push(conflictBox());
    if (S.done) kids.push(doneBox());
    kids.push(...(!page ? listPanel() : edits ? buildingPanel() : sitePanel()));
    if (page) setText($("#sv-count"), "");
    side.replaceChildren(...kids);
    SiteInfo.page(page && !edits ? S.place : null, page && !edits);
    if (page && !edits) SiteInfo.layout();              // (the Building section just written)
    SiteInfo.sync(true);
    tools.replaceChildren(...toolbar());
    if (!page || edits) $("#si-building").replaceChildren();
    if (S.busy) for (const n of [...side.querySelectorAll("button, input, select, textarea"), ...$("#si-building").querySelectorAll("button"), ...tools.querySelectorAll("button")]) n.disabled = true;
    col.scrollTop = scroll;
    // where a finished request puts the focus (the button that comes next); else where it was
    const free = !a || a === document.body || root.contains(a);
    const want = !S.busy && S.focus && free ? S.focus : key;
    if (!S.busy) S.focus = "";
    if (want) {
      const el = root.querySelector(`[data-key="${CSS.escape(want)}"]`);
      if (el && !el.disabled) {
        el.focus({ preventScroll: true });
        if (caret) { try { el.setSelectionRange(...caret); } catch (_) { /* a number field */ } }
      }
    }
    draw();
  }
  function conflictBox() {
    const box = h("div", "notice be-conflict");
    box.setAttribute("role", "alert");
    box.append(h("div", "", S.conflict.note));
    if (!S.conflict.mine && S.conflict.again !== undefined) {
      box.append(button("Read again", "sm", () => send(() => conflict({ data: { id: S.conflict.again }, error: "" })),
                        { local: false, off: S.busy }));
    }
    if (S.conflict.mine) {
      const row = h("div", "row");
      row.append(button("Put mine back", "sm", putBack, { title: "Your changes over the building as it is now" }),
                 button("Drop mine", "sm quiet", () => { S.conflict = null; render(); }));
      box.append(row);
    }
    return box;
  }
  function doneBox() {
    const box = h("div", "be-done");
    const said = h("span", "", S.done.text);
    said.tabIndex = -1;
    said.dataset.key = "done";
    box.append(said, h("span", "spacer"));
    const change = S.done.change;                   // (typing in a field clears S.done under the button)
    if (change) box.append(button("Undo", "sm", () => undo(change), { local: false, off: S.busy }));
    return box;
  }

  function toolbar() {
    const w = cur();
    if (!editing() || !w.tool || S.preview) return [];
    const step1 = () => button("Undo step", "sm", undoStep, { off: !w.undo.length, title: "Ctrl / ⌘ Z" });
    if (w.tool === "outline") {
      const c = S.corner, polys = G.polysOf(w.geom);
      const del = button("Delete corner", "sm", deleteCorner, { off: !c || !polys[c.poly] || polys[c.poly][c.ring].length <= 3, title: "Delete key" });
      del.id = "be-del";
      return [del, step1(), button("Redraw", "sm", () => { step(w); w.tool = "draw"; S.corner = null; render(); },
                                   { title: "A new outline in place of this one" }),
              button("Done", "sm primary", () => { w.tool = ""; S.corner = null; render(); },
                                   { title: "Drag a corner; click an edge to add one" })];
    }
    if (w.tool === "draw") {
      return [step1(), button("Close outline", "sm primary", closeDraw, { off: w.draw.length < 3, title: "Or click the first corner" }),
              button("Cancel", "sm", endTool)];
    }
    if (w.tool === "merge") return [h("span", "be-hint", `Merge ${w.sources.length}`), button("Cancel", "sm", endTool)];
    const modes = h("div", "seg");
    for (const [k, label, tip] of [["line", "Line", "Draw a line across it"], ["parts", "Parts", "Draw each part's outline"]]) {
      const b = button(label, "sm", () => { if (w.mode !== k) switchTool("split", () => { S.work.mode = k; render(); }); },
                       { key: `mode-${k}`, title: tip });
      b.setAttribute("aria-pressed", String(w.mode === k));
      modes.append(b);
    }
    const act = w.mode === "parts"
      ? button("Add part", "sm primary", closeDraw, { off: w.draw.length < 3, title: "Or click the first corner" })
      : button("Cut", "sm primary", cut, { off: w.cut.length < 2 });
    return [modes, step1(), act, button("Cancel", "sm", endTool)];
  }

  function field(w, k, label) {
    const lab = h("label", "field");
    const many = k === "notes" || k === "addresses";
    const input = h(many ? "textarea" : "input");
    if (many) input.rows = k === "notes" ? 2 : 3;
    else input.type = k === "name" ? "text" : "number";
    if (k === "floors") input.step = "1";
    input.value = w.fields[k];
    input.dataset.key = `f-${k}`;
    if (k === "addresses") input.title = "One a line, the first is the building's: 12 Example Ave, Town";
    input.addEventListener("input", () => {
      w.fields[k] = input.value;
      S.done = null;
      if (S.preview) { S.preview = null; render(); return; }
      persist();
      // the old addresses follow the list as it is typed (in place: a redraw would take the button being clicked)
      const gone = k === "addresses" && $("#be-unlinks");
      if (gone) gone.replaceChildren(...unlinks(w));
      const go = $("#be-review");
      if (go) go.disabled = !ready(w) || S.busy;
      for (const b of document.querySelectorAll("#be-side [data-alone]")) b.disabled = dirty(w);
    });
    lab.append(label, input);
    return lab;
  }
  function facts(rows) {
    const dl = h("dl", "be-facts");
    for (const [k, v] of rows) dl.append(h("dt", "", k), h("dd", "", v));
    return dl;
  }
  function headRow(w) {
    const row = h("div", "be-title");
    const b = w.info;
    const kind = w.type === "county" ? "County" : w.type !== "building" ? "" : b.state === "provisional" ? "Not on map"
      : b.state === "retired" ? "Retired" : "Ours";
    row.append(h("h3", "", title(w)));
    if (kind) row.append(h("span", "chip", kind));
    return row;
  }

  // the page's Building section: what anyone sees, and for an admin the way into the editor
  function sitePanel() {
    const w = S.work, below = $("#si-building");         // (after Photos, the page's order: #1478)
    below.replaceChildren();
    const head = h("div", "si-head");
    head.append(h("h3", "", "Building"), h("span", "spacer"));
    if (!w) {                                           // an address with no one building
      const list = h("ul", "be-list");
      const found = S.found;
      if (found) {
        for (const b of found.buildings) list.append(row(`b-${b.id}`, label(b), "Ours", () => open(b, false)));
        for (const c of found.county) list.append(row(`county-${c.ref}`, c.addresses[0] || S.place, "County", () => openCounty(c)));
      }
      const out = [h("div", "be-title", S.place), head, list.children.length ? list : h("div", "empty", "No building")];
      if (admin() && !list.children.length) out.push(button("Add building", "sm", addNew));
      return out;
    }
    if (w.type === "empty") return [headRow(w), ...(admin() ? [button("Add building", "primary", addHere)] : [])];
    const b = w.info;
    if (admin()) head.append(button("Edit", "sm", edit, { key: "edit", title: "Name, height, floors, notes, addresses, outline" }));
    const rows = [...AddrHistory.ownRows(b), ["Addresses", (b.addresses || []).join(" · ") || "none"]];
    if (!b.geometry) rows.push(["Outline", "none"]);
    below.replaceChildren(head, facts(rows));
    return [headRow(w)];
  }
  function buildingPanel() {
    const w = S.work;
    if (S.preview) return previewPanel(w);
    const out = [headRow(w)];
    const b = w.info;
    if (b.state === "retired") {
      const row = h("div", "be-actions");
      row.append(button("Restore", "primary", () => review({ op: "restore", ...w.target }), { local: false, off: S.busy }),
                 button("Add building", "", addHere, { title: "A new one where it stood" }));
      out.push(facts([["Addresses", (b.addresses || []).join(" · ") || "none"]]), row);
      return out;
    }
    if (b.decision) out.push(decisionBox(w));
    if (w.tool === "merge") {
      const list = h("ul", "be-list");
      for (const [i, s] of w.sources.entries()) {
        const li = h("li", "item");
        li.append(h("span", "txt", title({ type: s.info.id ? "building" : "county", info: s.info })), h("span", "spacer"));
        if (i) li.append(button("Remove", "sm quiet", () => { w.sources.splice(i, 1); render(); }, { key: `rm-${s.key}` }));
        list.append(li);
      }
      out.push(list);
    }
    if (w.tool === "split") return [...out, ...splitPanel(w)];
    for (const [k, label] of FIELDS) {
      if (w.tool === "merge" && k === "addresses") continue;           // the hub's preview lists what they make together
      out.push(field(w, k, label));
    }
    if (w.tool !== "merge") {
      const gone = h("div");
      gone.id = "be-unlinks";
      gone.append(...unlinks(w));
      out.push(gone);
    }
    if (!w.tool || w.tool === "outline") {
      const row = h("div", "be-actions");
      if (!w.tool) row.append(button(w.geom ? "Outline" : "Draw outline", "sm", () => tool("outline")));
      if (!w.tool && w.type !== "add" && b.geometry) {
        row.append(button("Merge", "sm", () => tool("merge"), { title: "Then click the others", off: dirty(w) }),
                   button("Split", "sm", () => tool("split"), { off: dirty(w) }));
      }
      if (!w.tool && w.type !== "add") {
        row.append(button("Retire", "sm danger-quiet", () => review({ op: "retire", ...w.target }),
                          { local: false, off: S.busy || dirty(w), title: "Gone: hidden, kept in History" }));
      }
      for (const x of row.children) if (["Merge", "Split", "Retire"].includes(x.textContent)) x.setAttribute("data-alone", "");
      if (row.children.length) out.push(row);
    }
    out.push(footer(w));
    return out;
  }
  function footer(w) {
    const row = h("div", "be-actions");
    const go = button("Review", "primary", () => { w.listed = null; review(body(w)); }, { local: false, off: !ready(w) || S.busy, title: "What it moves, before Save" });
    go.id = "be-review";
    row.append(go);
    if (dirty(w) || w.tool) {
      row.append(button("Discard", "quiet", () => {
        S.work = w.type === "county" ? ofCounty(w.info) : w.type === "building" ? ofBuilding(w.info) : null;
        S.corner = null;
        S.err = "";
        render();
      }));
    }
    return row;
  }
  // addresses no longer listed still lead here unless unlinked
  function unlinks(w) {
    const listed = new Set(lines(w.fields.addresses));
    const gone = [...new Set([...(w.info.former || []), ...(w.info.addresses || []).filter((a) => !listed.has(a))])]
      .filter((a) => !listed.has(a));
    if (!gone.length) return [];
    const box = h("fieldset", "be-former");
    box.append(h("legend", "dim small", "Also leads here"));
    box.title = "Old addresses still find this building. Unlink: they no longer do";
    for (const a of gone) {
      const lab = h("label", "check");
      const cb = h("input");
      cb.type = "checkbox";
      cb.checked = w.unlink.includes(a);
      cb.dataset.key = `un-${a}`;
      cb.addEventListener("change", () => { w.unlink = cb.checked ? [...w.unlink, a] : w.unlink.filter((x) => x !== a); S.preview = null; render(); });
      lab.append(cb, h("span", "", `Unlink ${a}`));
      box.append(lab);
    }
    return [box];
  }
  function splitPanel(w) {
    const out = [];
    if (!w.parts.length) out.push(h("div", "dim small", w.mode === "line" ? "Line across the building" : "Parts 0"));
    for (const [i, p] of w.parts.entries()) {
      const lab = h("label", "field");
      const input = h("input");
      input.type = "text";
      input.value = p.name;
      input.placeholder = w.info.name || "Name";
      input.dataset.key = `part-${i}`;
      input.addEventListener("input", () => { p.name = input.value; persist(); });
      lab.append(`Part ${i + 1} name`, input);
      out.push(lab);
    }
    for (const a of w.assign) {
      const lab = h("label", "field");
      const sel = h("select");
      sel.dataset.key = `as-${a}`;
      for (const [v, t] of [["", "Which part?"], ...w.parts.map((_p, i) => [String(i), `Part ${i + 1}`]), ["unlink", "Unlink"]]) {
        const o = h("option", "", t);
        o.value = v;
        sel.append(o);
      }
      sel.value = w.choice[a] || "";
      sel.addEventListener("change", () => { w.choice[a] = sel.value; render(); });
      lab.append(a, sel);
      out.push(lab);
    }
    out.push(footer(w));
    return out;
  }
  function decisionBox(w) {
    const box = h("div", "notice be-decision");
    const d = w.info.decision;
    box.append(h("div", "", `County changed: ${G.many(d.now.length, "outline")} now`));
    // (no list where what would go has no address the hub knows: the refusal is still explained)
    const hidden = d.disappear.length ? d.disappear.join(" · ") : w.refused ? "county ground beyond ours" : "";
    if (hidden) box.append(h("div", "be-hides small", `Keep ours would hide: ${hidden}`));
    const row = h("div", "be-actions");
    for (const [take, label, tip] of [["ours", "Keep ours", "Ours stays; the county's outlines there are hidden"],
                                       ["theirs", "Take county's", "Ours is put away; the county's are shown"]]) {
      const b = button(label, "sm", () => review({ op: "decide", ...w.target, take }), { local: false, off: S.busy || dirty(w), title: tip });
      b.setAttribute("data-alone", "");                 // (it would drop what is typed)
      row.append(b);
    }
    box.append(row);
    if (w.refused && !w.tool) {
      const instead = h("div", "be-actions");
      instead.append(button("Merge", "sm", () => tool("merge"), { key: "instead-merge", title: "Then click the county's outline", off: dirty(w) }),
                     button("Draw out", "sm", () => tool("outline"), { title: "Take ours out to the county's edge" }));
      box.append(h("div", "be-refused", "Not kept: merge or draw out first"), instead);
    }
    return box;
  }
  function previewPanel(w) {
    const p = S.preview;
    const out = [headRow(w)];
    const verb = { add: "Add", edit: "Change", retire: "Retire", restore: "Restore", merge: "Merge", split: "Split",
                   decide: p.body.take === "ours" ? "Keep ours" : "Take county's" }[p.op];
    out.push(h("h3", "", verb));
    const made = p.result.buildings.filter((x) => x.state === "live" || x.state === "provisional");
    for (const [i, b] of made.entries()) {
      const cleared = (k) => (k in p.body && (p.body[k] === null || p.body[k] === ""));
      const rows = [["Addresses", b.addresses.join(" · ") || "none"]];
      if (b.name || cleared("name")) rows.unshift(["Name", b.name || "cleared"]);
      if (cleared("height_ft")) rows.push(["Height", b.height_ft == null ? "cleared" : `cleared · county ${b.height_ft} ft`]);
      else if (b.height_ft != null) rows.push(["Height", `${b.height_ft} ft`]);
      if (b.floors != null || cleared("floors")) rows.push(["Floors", b.floors == null ? "cleared" : String(b.floors)]);
      if (b.notes || cleared("notes")) rows.push(["Notes", b.notes || "cleared"]);
      if (b.state === "provisional") rows.push(["Map", "no outline"]);
      if (made.length > 1) out.push(h("div", "dim small", `Part ${i + 1}`));
      out.push(facts(rows));
      if (p.op === "merge" && (b.addresses.length > 1 || (w.listed || []).length > 1)) out.push(...mergeAddresses(w, b));
    }
    const also = [];
    if (p.body.geometry) also.push(["Outline", p.op === "add" ? "drawn" : "redrawn"]);
    if (p.body.unlink) also.push(["Unlink", p.body.unlink.join(" · ")]);
    if (also.length) out.push(facts(also));
    const moves = facts(G.moveWords(p.result));
    moves.classList.add("be-moves");
    moves.title = "Move: points and documents re-pointed. At its addresses: notes and earlier calls read from them";
    out.push(moves);
    const row = h("div", "be-actions");
    row.append(button("Save", "primary", save, { local: false, off: S.busy }),
               button("Back", "quiet", () => { S.preview = null; render(); }));
    out.push(row);
    return out;
  }
  // a merge's address list: what the hub says they make together, each one kept on the list or not
  function mergeAddresses(w, b) {
    const all = w.listed && w.listed.length >= b.addresses.length ? w.listed : (w.listed = b.addresses.slice());
    const box = h("fieldset", "be-former");
    box.append(h("legend", "dim small", "Address list"));
    box.title = "Unticked addresses still lead here";
    for (const a of all) {
      const lab = h("label", "check");
      const cb = h("input");
      cb.type = "checkbox";
      cb.checked = b.addresses.includes(a);
      cb.dataset.key = `ma-${a}`;
      // the preview stays as it is until the hub answers with a new one: Save sends what was last previewed
      cb.addEventListener("change", () => review({ ...S.preview.body, addresses: all.filter((x) => (x === a ? cb.checked : b.addresses.includes(x))) }));
      lab.append(cb, h("span", "", a));
      box.append(lab);
    }
    return [box];
  }
  function addHere() {
    if (S.busy) return;
    if (SiteInfo.typed()) { SiteInfo.leave("").then((yes) => { if (yes) addHere(); }); return; }
    S.picking++;
    const ll = S.work.at;
    S.work = work("add", {}, { at: ll, key: newKey(), tool: "draw" });
    S.editing = true;
    S.place = "";
    S.done = null;
    render();
    toMap();
  }

  // ---- the lists ----------------------------------------------------------------------------------------------------
  async function reload() {
    if (!S.active || S.paused) return;
    tiles(true);
    const filter = S.filter, adm = admin(), n = S.loads[filter] = (S.loads[filter] || 0) + 1;
    const [ours, unmapped, more] = await Promise.all([
      call(""), adm ? call("?state=provisional") : null,
      filter === "history" ? call("/history") : filter === "retired" || filter === "decision" ? call(`?state=${filter}`) : null]);
    const all = filter === "history" && more.ok ? await call("?state=all") : null;
    if (!S.active || n !== S.loads[filter]) return;                        // a later read of this list is out
    S.lists.ours = ours.ok ? ours.data : null;                             // (null: not read, rather than an old list)
    if (ours.ok) S.decisions = ours.data.decisions;
    if (unmapped) S.lists.provisional = unmapped.ok ? unmapped.data : null;
    if (filter === "history") {
      S.lists.history = more.ok ? { changes: more.data.changes, names: Object.fromEntries(((all.data || {}).buildings || []).map((b) => [b.id, b])) } : null;
    } else if (more) S.lists[filter] = more.ok ? more.data : null;
    if (!cur()) render();
    else renderCounts();
  }
  function renderCounts() {                        // the filter's numbers
    const p = S.lists.provisional;
    for (const o of $("#be-filter").options) {
      const n = o.value === "decision" ? S.decisions : o.value === "provisional" && p ? p.buildings.length + p.spots.length : 0;
      const text = FILTERS.find((f) => f[0] === o.value)[1];
      o.textContent = n ? `${text} ${n}` : text;
    }
  }
  // the Search page's box: every word in the name, the notes or an address
  const words = () => S.q.toLowerCase().split(/\s+/).filter(Boolean);
  function matches(text) {
    return SiteInfo.has(text.toLowerCase(), words(), /^\d+\S*\s+\S{2}/.test(S.q));
  }
  const textOf = (b) => [b.name, b.notes, ...(b.addresses || []), ...(b.former || [])].join(" ");
  const label = (b) => b.name || (b.addresses || [])[0] || `Building ${b.id}`;
  // the box's words. open: a link or Search (not typing): an address opens its building's page
  async function search(q, open = false) {
    q = (q || "").trim();
    const address = /^\d+\S*\s+\S{2}/.test(q);
    const named = !address && q.length >= 3;          // a place's name: the hub's place search has it
    const wants = open && (address || named) && (q !== S.q || q !== S.opened);      // (a link to it after ‹ List too)
    if (q === S.q && !wants) return;
    const changed = q !== S.q;
    S.q = q;
    S.flown = "";
    if (wants) S.opened = q;
    const mine = ++S.qseq;
    const asked = S.asked;
    S.asked = false;
    // something typed on a building's page: typing in the box, and coming back to the tab, leave it there
    if (SiteInfo.typed() && !asked && (!open || !q)) { if (address) S.opened = q; return; }
    if (changed && !S.busy) {                      // what was asked for is the list's
      if (!(await SiteInfo.leave(wants ? q : null)) || mine !== S.qseq) return;
      back();
    }
    if (wants && address && (asked || !unsaved())) await openPlace(q);
    else if ((address && changed) || (named && (changed || wants))) {      // (what is there, for the list)
      const r = await call(`/at?where=${encodeURIComponent(q)}`);
      if (mine !== S.qseq) return;
      S.found = r.ok ? r.data : null;
      S.err = r.ok ? "" : `Not looked up: ${r.error}`;
      const hits = (S.found && S.found.places) || [];
      // one place, and no other building of ours under those words: its page. Else the short list to pick from
      const another = () => ((S.lists.ours && S.lists.ours.buildings) || []).some((b) => b.state !== "retired"
        && matches(textOf(b)) && !hits[0].buildings.some((x) => x.id === b.id));
      if (wants && hits.length === 1 && !S.found.street && (asked || !unsaved()) && !another()) await openHit(hits[0]);
      else if (!onPage()) render();
    }
  }
  const openHit = (p) => openPlace(p.address || null, p.point);
  function placeRows() {
    const hits = (S.q && S.found && S.found.places) || [];
    if (!hits.length) return [];
    const list = h("ul", "be-list");
    for (const [i, p] of hits.entries()) list.append(row(`place-${i}`, p.label, p.address || p.town, () => openHit(p)));
    return [list];
  }
  function forget() { S.opened = ""; S.asked = true; }   // Search pressed: the same address opens again
  // a building's page by address: what a call there would light; ll: where, for a row with no address
  async function openPlace(address, ll = null) {
    const mine = ++S.picking;
    const r = address ? await call(`/at?where=${encodeURIComponent(address)}`) : ll ? await at(ll) : null;
    if (!r || mine !== S.picking || S.busy) return false;
    if (!r.ok) { S.err = `Not looked up: ${r.error}`; render(); return false; }
    if (!address) {
      const chosen = await choose(fromAnswer(r.data, ll), mine, false);
      if (chosen) fly(ll);
      return chosen;
    }
    if (!r.data.label) return null;                // not an address the map knows: the list has it
    const ours = r.data.buildings.filter((b) => b.state === "live" || b.state === "provisional");
    const one = ours.length + r.data.county.length === 1;
    const w = !one ? null : ours.length ? ofBuilding(ours[0]) : ofCounty(r.data.county[0]);
    if (!(await letGo()) || mine !== S.picking) return false;
    if (!(await SiteInfo.leave(address)) || mine !== S.picking) return false;
    const to = w && w.info.geometry ? G.within(w.info.geometry) : r.data.point || ll;
    if (w) w.at = to;
    S.work = w;
    S.preview = S.conflict = S.done = null;
    S.err = "";
    S.panel = "b";
    S.editing = false;
    S.place = address;
    S.found = one ? null : r.data;
    S.flown = S.q;
    render();
    if (to) fly(to);
    return true;
  }
  // once for each search, the map goes to the first it found
  function flyFound(ours) {
    if (!S.q || S.flown === S.q || !S.map) return;
    const c = S.found && S.found.county[0];
    const b = ours[0];
    if (c) fly(G.within(c.geometry));
    else if (b) fly([b.lon, b.lat]);
    else return;
    S.flown = S.q;
  }
  function row(key, text, meta, fn, extra) {
    const li = h("li", "item be-row");
    const b = button("", "quiet be-pick", fn, { key });
    b.append(h("span", "txt", text), h("span", "dim small", meta));
    li.append(b);
    if (extra) li.append(extra);
    return li;
  }
  async function open(b, editor = S.filter !== "ours") {       // (the admins' lists are the editor's)
    if (!(await choose(ofBuilding(b), undefined, editor))) return;
    fly([b.lon, b.lat]);
    if (S.work) S.work.at = [b.lon, b.lat];
  }
  async function openCounty(c) {
    const ll = G.within(c.geometry);
    if (await choose({ ...ofCounty(c), at: ll }, undefined, false)) fly(ll);
  }
  function unsavedRow() {
    return row("open", title(S.work), "Unsaved", () => { S.panel = "b"; S.editing = true; S.place = placeOf(S.work); render(); });
  }
  function listPanel() {
    const filter = S.filter, d = S.lists[filter];
    if (SiteInfo.KINDS.includes(filter)) {
      const got = SiteInfo.list(filter, S.q, openPlace);
      setText($("#sv-count"), got.count);
      if (!(S.work && unsaved())) return [...placeRows(), ...got.nodes];
      const kept = h("ul", "be-list");
      kept.append(unsavedRow());
      return [kept, ...placeRows(), ...got.nodes];
    }
    const count = (n) => setText($("#sv-count"), `${n} ${filter === "history" ? "change" : "building"}${n === 1 ? "" : "s"}`);
    const list = h("ul", "be-list");
    if (S.work && unsaved()) list.append(unsavedRow());
    const kept = list.children.length;
    if (d === null) { setText($("#sv-count"), ""); return [list, h("div", "empty", "Not loaded"), button("Try again", "sm", reload, { local: false })]; }
    if (!d) { setText($("#sv-count"), ""); return [list, h("div", "loading", "Loading")]; }
    if (filter === "history") {
      for (const c of d.changes) {
        const names = c.buildings.map((id) => (d.names[id] ? label(d.names[id]) : `Building ${id}`));
        const meta = [c.by, hhmm(c.at), G.counts(c.moved) && `${G.counts(c.moved)} moved`, c.undone_at && "undone"].filter(Boolean).join(" · ");
        if (!matches([c.op, ...names, ...c.buildings.map((id) => (d.names[id] ? textOf(d.names[id]) : ""))].join(" "))) continue;
        const li = h("li", "item be-row");
        const text = h("div", "be-pick");
        text.append(h("span", "txt", `${c.op[0].toUpperCase()}${c.op.slice(1)} · ${names.join(", ")}`), h("span", "dim small", meta));
        li.append(text);
        const once = async () => {
          if (await ask(`Undo ${c.op} · ${names.join(", ")}?`, { ok: "Undo", cancel: "Keep" })) undo(c.id);
        };
        if (c.can_undo) li.append(button("Undo", "sm", once, { key: `undo-${c.id}`, local: false, off: S.busy }));
        list.append(li);
      }
      count(list.children.length - kept);
    } else {
      const meta = (b) => [b.name ? b.addresses[0] : "", ...(admin() ? [b.updated_by, hhmm(b.updated_at)] : [])].filter(Boolean).join(" · ");
      // (retired ones are the Retired list's)
      const ours = d.buildings.filter((b) => (filter !== "ours" || b.state !== "retired") && matches(textOf(b)));
      const found = filter === "ours" && S.found;
      if (found) {                                       // ours at that address, however it was typed
        for (const b of found.buildings) if (!ours.some((x) => x.id === b.id) && b.state !== "retired") ours.push(b);
      }
      for (const b of ours) list.append(row(`b-${b.id}`, label(b), meta(b), () => open(b)));
      for (const c of found ? found.county : []) {
        list.append(row(`county-${c.ref}`, c.addresses[0] || S.q, found.how === "nearest" ? "County · nearest" : "County", () => openCounty(c)));
      }
      for (const [i, s] of (filter === "provisional" ? d.spots : []).entries()) {
        const ll = [s.lon, s.lat];
        if (S.q) continue;
        list.append(row(`spot-${i}`, "Added in the app", G.counts({ points: s.points, documents: s.documents }), async () => {
          if (await choose(work("empty", {}, { at: ll }), undefined, false)) fly(ll);
        }));
      }
      count(list.children.length - kept);
      flyFound(ours);
    }
    const named = placeRows();
    return list.children.length > kept || named.length ? [...named, list] : [list, h("div", "empty", "None")];
  }
  // a new one, not from a spot on the map: drawn from where the map is
  async function addNew() {
    if (S.busy || !admin()) return;
    const w = cur();
    if (w && w.type === "empty") return addHere();
    const c = S.map ? S.map.getCenter() : null;
    const at = c ? G.round([c.lng, c.lat]) : G.round(cad.scene.home.center);
    if (await choose(work("add", {}, { at, key: newKey(), tool: "draw" }), undefined, true)) toMap();
  }

  // ---- with the console ---------------------------------------------------------------------------------------------
  // every push: buildings changed (the maps ask again), and whether something needs the screen
  function watch() {
    const st = typeof cad !== "undefined" && cad.state;
    if (!st) return;
    const gen = st.preplan ? st.preplan.gen : null;
    const moved = S.gen !== null && gen !== S.gen;
    S.gen = gen;
    if (moved) {
      if (window.GisLayers) GisLayers.load(true);
      if (S.active && !S.paused && !S.busy) reload();
    }
    // what takes the screen: a call (new or reopened), a page on an open one, an alarm (the button, a mayday)
    // (not a notice: nobody goes to one. One that turns into a call is news then)
    const open = (st.incidents || []).filter((i) => OPEN.includes(i.status) && !i.notice);
    const now = [...open.map((i) => `i${i.id}`),
                 ...open.flatMap((i) => (i.radio || []).filter((t) => t.why === "page").map((t) => `p${i.id}:${t.id}`)),
                 ...((st.alarms && st.alarms.open) || []).map((a) => `a${a.id}`)];
    const news = !!S.seen && now.some((k) => !S.seen.has(k));
    // (a call that closed is forgotten, so that reopening it is news)
    const shut = new Set((st.incidents || []).filter((i) => !OPEN.includes(i.status)).map((i) => `i${i.id}`));
    S.seen = new Set([...[...(S.seen || [])].filter((k) => !shut.has(k)), ...now]);
    const adm = admin();
    if (adm !== S.admin) {                               // who may edit: now known, or changed
      if (S.admin) {
        if (onPage() && S.place) S.reopen = S.place;         // the building they were reading: opened again, as they are now
        S.work = S.preview = S.conflict = S.done = null; S.panel = "list"; S.lists = {};
      }
      S.admin = adm;
      if (!S.restored && adm) { S.restored = true; restore(); }
      render();
      reload();
    }
    if (S.reopen && S.active && !S.paused && !S.busy) reopen();
    if (!S.active) return;
    if (news) closeAsk();                             // (a question in the call's way: "Keep editing", anyone's)
    if (news && adm) aside();
    else if (!S.paused && !$("#be-root").getClientRects().length) hide();
    else if (!S.paused && !S.map) ensureMap();
  }

  async function reopen(tries = 0) {
    const at = S.reopen;
    S.reopen = "";
    if (!at || S.panel !== "list" || (await openPlace(at)) !== false) return;
    if (tries < 6) setTimeout(() => { if (S.panel === "list") { S.err = ""; S.reopen = at; reopen(tries + 1); } }, 2000 * 2 ** tries);
  }

  function keys(e) {
    if (!S.active || S.paused || e.defaultPrevented || S.busy) return;
    if ((window.UI && UI.dialog.isOpen()) || $(".alarm-overlay:not([hidden])")) return;
    // where the key came from (ui.js has already left a field by now), and only the editor's or nobody's
    const t = e.target;
    const typing = !!(t && t.closest && t.closest("input, textarea, select"));
    if (t !== document.body && !$("#be-root").contains(t)) return;
    const w = cur();
    if (e.key === "Escape") {
      if (typing || formOpen()) return;
      if (S.preview) { S.preview = null; render(); } else if (w && w.tool === "outline") { w.tool = ""; S.corner = null; render(); }
      else if (w && w.tool) endTool();
      else if (onPage()) toList();
      else return;
      e.preventDefault();
    } else if (!typing && (e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === "z") {
      e.preventDefault();
      undoStep();
    } else if (!typing && (e.key === "Delete" || e.key === "Backspace") && S.corner) {
      e.preventDefault();
      deleteCorner();
    }
  }

  if (typeof cad !== "undefined" && cad.hooks && $("#sv-site")) {
    $("#be-add").addEventListener("click", addNew);
    $("#be-filter").append(...FILTERS.map(([v, t]) => new Option(t, v)));
    $("#be-filter").addEventListener("change", () => { S.filter = $("#be-filter").value; back(); });
    cad.hooks.push(watch);
    document.addEventListener("keydown", keys);
    window.addEventListener("beforeunload", (e) => { if (S.active && unsaved()) { e.preventDefault(); e.returnValue = ""; } });
    if (window.StaleTab) StaleTab.editing("buildings", () => S.active && (unsaved() || SiteInfo.dirty()));
  }

  return { show, hide, search, forget, exit, redraw: render, ask, state: S };
})();
