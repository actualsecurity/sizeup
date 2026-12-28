// Search's Site information tab (#1448): what the department keeps about a building. bldg-edit.js runs the tab (its map,
// the list's filter, the building and its editor); here are its other parts.
//
//   The page   an address or a building picked: under Building, its Notes (premise notes, addr-history.js's form),
//              Pre-plan (preplan.js) and Documents (preplan-docs.js), on the tab's one map.
//   The list   nothing picked: Notes (all=1: expired too), Pre-plan, Documents, by the Search page's box. A row opens
//              that building's page. Every pre-plan point or document at once, and the CSV: app admins.
//
// Who reads and adds each is the hub's, as ever: notes and points by category and kind (filtered there), documents
// marked Admin only for admins; adding and changing for dispatchers and admins.
"use strict";

window.SiteInfo = (() => {
  const KINDS = ["notes", "preplan", "docs"];
  const S = { place: null, bound: null, seq: 0, lists: {}, asked: {}, lseq: {}, names: [] };
  const $ = (sel) => document.querySelector(sel);
  const may = (what) => !!(window.canDo && canDo(what));
  const all = () => !!($("#sv-notes-all") && $("#sv-notes-all").checked);
  const day = (t) => (window.AddrHistory ? AddrHistory.day(t) : "");

  // one note: its kind first, then the words, priority, review date, who; the menu for those who may change it
  function noteRow(n, host, open) {
    const A = window.AddrHistory;
    const li = el("li", "item si-row" + (n.active ? "" : " retired"));
    const body = el("div", "si-body");
    const text = el("div", "si-text");
    text.append(el("span", `chip pn-cat ${n.category}`, A.title(n.category)), " ", n.text);
    const meta = el("div", "dim small");
    meta.append([A.PRIO[n.priority] || "", n.review_at ? `Review by ${day(n.review_at)}` : "", n.active ? "" : "Expired",
                 `${n.author_name || ""} ${day(n.updated_at)}`.trim()].filter(Boolean).join(" · "));
    if (n.review_due) meta.append(" ", el("span", "chip warn", "Review due"));
    body.append(text);
    if (open) {
      const b = el("button", "quiet si-open", n.label);
      b.type = "button";
      b.addEventListener("click", open);
      body.append(b);
    }
    body.append(meta);
    if (window.AddrHistory) body.append(AddrHistory.atAddress(n));
    li.append(body);
    if (may("dispatch")) li.append(UI.menu.button(`${A.title(n.category)}: ${n.label}`, () => [
      { label: "Edit", run: () => A.noteForm(host, { note: n }, refresh) },
      n.active ? { label: "Expire", hint: "no longer shown", run: () => A.expire(n, refresh) }
        : { label: "Restore", run: () => AddrHistory.restore(n, refresh) },
    ], { key: `svn:${n.id}` }));
    return li;
  }
  const none = (text) => el("li", "empty", text);

  // ---- what is typed on a building's page: the building's until saved, dropped only when asked -----------------------
  const FORMS = { "#si-note-form": "note", "#sv-pp-form": "point", "#sv-pp-docs-form": "document" };
  const LIST_FORMS = ["#sv-note-form", "#sv-pp-list-form", "#sv-docs-list-form"];
  const same = (a, b) => [a, b].map((x) => String(x || "").trim().replace(/\s+/g, " ").toLowerCase())
    .reduce((x, y) => x === y);
  // one building, however its address is written (the town counts: the hub's key has it)
  async function sameBuilding(a, b) {
    if (!a || !b) return false;
    if (same(a, b)) return true;
    // by the address's key, or by the building it lights (a place's name: the one place's)
    const [x, y] = await Promise.all([a, b].map(async (w) => {
      try {
        const r = await api("GET", `/api/cad/buildings/at?where=${encodeURIComponent(w)}`);
        const at = r.label ? r : !r.street && r.places && r.places.length === 1 ? r.places[0] : null;
        return { key: r.key || "", refs: at ? [...at.buildings, ...at.county].map((v) => v.ref) : [] };
      } catch (_) { return { key: "", refs: [] }; }
    }));
    return (!!x.key && x.key === y.key) || x.refs.some((v) => y.refs.includes(v));
  }
  // something typed anywhere here, the lists' own forms too (a reload for a new version waits for it)
  const dirty = () => !!typed() || LIST_FORMS.some((id) => $(`${id} form[data-typed]`));
  // every word in the text; for an address, a number is a whole number ("10" is not "100")
  const has = (text, words, address) => words.every((w) => (address && /^\d+$/.test(w)
    ? new RegExp(`(^|\\D)${w}(\\D|$)`).test(text) : text.includes(w)));
  const typed = () => {
    const at = Object.keys(FORMS).find((id) => $(`${id} form[data-typed]`));
    return at ? FORMS[at] : "";
  };
  function drop() {
    $("#si-note-form").replaceChildren();
    show($("#si-note-form"), false);
    if (window.Preplan) Preplan.cancelSite();
    if (window.PreplanDocs) PreplanDocs.cancelSite();
    S.bound = null;
  }
  // may the tab go to `to` (an address; null: the list)? asked once, only when something is typed
  async function leave(to) {
    const what = typed();
    if (!what) return true;
    if (to && await sameBuilding(to, S.bound)) { S.bound = to; return true; }
    if (!(await BldgEdit.ask(`Discard ${what}?`, { ok: "Discard", cancel: "Keep editing" }))) return false;
    drop();
    return true;
  }
  function moved(from, to) { if (S.bound && same(S.bound, from)) S.bound = to; }
  // forms off the map while not on screen, and back
  function sync(on) {
    if (window.Preplan) Preplan.syncSite(on);
    if (window.PreplanDocs) PreplanDocs.syncSite(on);
  }
  const notesUrl = (where) => {
    const p = new URLSearchParams();
    if (where) p.set("where", where);
    if (all()) p.set("all", "1");
    return `/api/cad/premise?${p}`;
  };

  // ---- the page -----------------------------------------------------------------------------------------------------
  async function loadNotes(tries = 0) {
    const place = S.place, seq = ++S.seq;
    clearTimeout(S.retry);
    if (!place) return;
    try {
      const d = await api("GET", notesUrl(place));
      if (seq !== S.seq) return;
      const form = { host: $("#si-note-form"), done: refresh };
      const rows = (critical) => d.notes.filter((n) => (n.priority === 1 && n.active && !n.at_address) === critical).map((n) => AddrHistory.noteRow(n, null, form));
      $("#si-crit-notes").replaceChildren(...rows(true));
      $("#si-note-rows").replaceChildren(...rows(false));
    } catch (e) {
      if (seq === S.seq) {
        $("#si-note-rows").replaceChildren(none(`Not loaded: ${e.message}`));
        const again = () => {
          S.retry = setTimeout(() => {
            if (seq !== S.seq) return;
            if (document.hidden || !onScreen($("#si-more"))) again(); else loadNotes(tries + 1);
          }, Math.min(64000, 2000 * 2 ** tries));
        };
        again();
      }
    }
    layout();
  }
  // the notices up there, the county's record and the earlier calls
  async function loadSite() {
    const place = S.place, seq = S.seq;
    if (!place) return;
    let d;
    try { d = await api("GET", `/api/cad/site?where=${encodeURIComponent(place)}`); } catch (e) {
      if (place === S.place) $("#si-here").replaceChildren(el("div", "empty", `Not loaded: ${e.message}`));
      layout();
      return;
    }
    if (place !== S.place || seq > S.seq) return;
    $("#si-notices").replaceChildren(...d.notices.map((n) => {
      const b = el("button", "nf-place", `${n.title} ›`);     // (as a call's page and a calls search draw it)
      b.type = "button";
      b.title = n.why === "street" ? "On this street: open the notice" : "At this address: open the notice";
      b.addEventListener("click", () => openFromRecords(n.incident_id));
      return b;
    }));
    $("#si-county").replaceChildren(...AddrHistory.county(d.county));
    const h = d.history;                                  // not read says so: nothing there reads as "none"
    $("#si-here").replaceChildren(...(h && h.error ? [el("div", "empty", "Not loaded")] : h && h.total ? AddrHistory.hereNodes(h) : []));
    layout();
  }
  // A section with nothing in it is its heading and "+" for who may add, else not there; each count is what it lists
  const SECTIONS = [["#si-notices-sec"], ["#si-crit"], ["#si-notes-sec", "#si-note-add", "#si-note-n"], ["#si-pp-sec", "#sv-pp-add", "#si-pp-n"],
                    ["#si-doc-sec", "#sv-doc-add", "#si-doc-n"], ["#si-photo-sec", "#sv-photo-add", "#si-photo-n"], ["#si-building-sec"],
                    ["#si-here-sec"]];
  function layout() {
    for (const [id, add, count] of SECTIONS) {
      const sec = $(id), n = sec.querySelectorAll("li.si-row, li.pp-row").length;
      if (count) $(count).textContent = n ? String(n) : "";
      const filled = [...sec.querySelectorAll("ol, div:not(.si-head)")].some((x) => x.childElementCount > 0);
      show(sec, filled || !!(add && !$(add).hidden));
    }
  }
  // access changed (cad.js accessMoved): the lists and the page's notes go and are read again (the points and documents
  // are preplan.js's and preplan-docs.js's own to drop). Another person: what was typed goes too
  if (typeof cad !== "undefined" && cad.forgetters) cad.forgetters.push((other) => {
    S.lists = {};
    S.asked = {};
    for (const id of ["#si-crit-notes", "#si-note-rows"]) if ($(id)) $(id).replaceChildren();
    if (other) { drop(); for (const id of LIST_FORMS) $(id).replaceChildren(); }
    if ($("#sv-site-line")) show($("#sv-site-line"), false);
    if (window.BldgEdit) BldgEdit.redraw();
    loadNotes();
  });
  // every part of a building's page emptied, in one place: whatever carries data-part in #si-more (cad.html). Not
  // #si-building: bldg-edit.js writes it just before page(), and empties it itself
  function clear() {
    for (const x of document.querySelectorAll("#si-more [data-part]")) {
      x.replaceChildren();
      delete x.dataset.sig;
    }
    layout();
  }
  // the address whose page is on screen, or null; here: a building's page without one (its Building section alone)
  function page(place, here) {
    place = place || null;
    show($("#si-note-add"), !!place && may("dispatch"));
    show($("#si-more"), !!(place || here));
    if (place === S.place) return;
    S.place = place;
    S.seq++;
    if (place && !same(place, S.bound)) { drop(); S.bound = place; }       // (asked before it came to this)
    clear();
    if (!place) {
      for (const id of ["#sv-pp-add", "#sv-doc-add", "#sv-photo-add"]) show($(id), false);
      if (window.Preplan) Preplan.closeSearch();
      return;
    }
    layout();
    loadNotes();
    loadSite();
    if (window.Preplan) Preplan.search(place);
  }

  // ---- the list -----------------------------------------------------------------------------------------------------
  const keyOf = (kind, q) => JSON.stringify([kind, q, kind === "notes" && all(), kind !== "notes" && may("app")]);
  const rowsOf = async (kind, where) => {
    if (kind === "notes") return (await api("GET", notesUrl(where))).notes;
    const at = where ? `?where=${encodeURIComponent(where)}` : "";
    if (kind === "preplan") return (await api("GET", `/api/cad/preplan${at}`)).points;
    return (await api("GET", `/api/cad/preplan/docs${at || "?all=1"}`)).docs;
  };
  const lower = (t) => String(t || "").toLowerCase();
  const street = (a) => lower(a).split(",")[0].trim().replace(/\s+/g, " ");
  // the box's words find by address, building name or the row's own words. The hub finds an address as a call there
  // would; names and words are matched here, in what the person may read all at once (points and documents: admins)
  async function fetchList(kind, q) {
    if (!q) return kind !== "notes" && !may("app") ? null : rowsOf(kind, "");
    const address = /^\d+\S*\s+\S{2}/.test(q), words = lower(q).split(/\s+/);
    const every = kind === "notes" || may("app");
    let buildings = [];
    try { buildings = (await api("GET", "/api/cad/buildings")).buildings; } catch (_) { /* by name: not this time */ }
    const nameAt = new Map();
    for (const b of buildings) for (const a of b.addresses || []) if (b.name) nameAt.set(street(a), b.name);
    let direct = [], err = null;
    if (address) { try { direct = await rowsOf(kind, q); } catch (e) { err = e; } }
    const textOf = (x) => {
      const at = x.addr_label || x.label;
      return lower([x.addr_label, x.title, x.text, x.note, x.label, x.level, A(x.category), nameAt.get(street(at)),
                    kind === "preplan" && window.Preplan ? Preplan.line(x) : "",
                    kind === "docs" && window.PreplanDocs ? PreplanDocs.KINDS[x.kind] : ""].join(" "));
    };
    let pool = [];
    if (every) pool = await rowsOf(kind, "");
    else {                                               // at the addresses of the buildings so named
      const named = buildings.filter((b) => b.name && words.every((w) => lower(b.name).includes(w))).slice(0, 5);
      for (const b of named) {
        if (!(b.addresses || []).length) continue;
        try { direct = direct.concat(await rowsOf(kind, b.addresses[0])); } catch (e) { err = e; }
      }
      if (!named.length && !address) return null;
    }
    const rows = new Map(direct.map((x) => [x.id, x]));
    for (const x of pool) if (has(textOf(x), words, address)) rows.set(x.id, x);
    if (!rows.size && err) throw err;
    return [...rows.values()];
  }
  const A = (category) => (category && window.AddrHistory ? AddrHistory.title(category) : "");
  async function load(kind, q) {
    const key = keyOf(kind, q), seq = S.lseq[kind] = (S.lseq[kind] || 0) + 1;
    S.asked[kind] = key;
    let got;
    try { got = { key, rows: await fetchList(kind, q) }; } catch (e) { got = { key, err: e.message }; }
    if (seq !== S.lseq[kind]) return;
    S.lists[kind] = got;
    if (window.BldgEdit) BldgEdit.redraw();
  }
  const flyTo = (x) => {
    const map = window.BldgEdit && BldgEdit.state.map;
    if (map && x.lat != null && x.lon != null) map.jumpTo({ center: [x.lon, x.lat], zoom: Math.max(map.getZoom(), 18) });
  };
  // {nodes, count} of the list; open(address, [lon, lat] | null) opens a building's page (false: it has none)
  function list(kind, q, open) {
    const got = S.lists[kind], key = keyOf(kind, q);
    if (S.asked[kind] !== key) load(kind, q);
    const say = (cls, text) => ({ nodes: [el("div", cls, text)], count: "" });
    if (!got || got.key !== key) return say("loading", "Loading");
    if (got.err) return say("empty", got.err);
    if (!got.rows) return say("empty", "Type an address");
    const rows = got.rows, ol = el("ol", kind === "notes" ? "si-list" : "pp-list");
    const readonly = !may("dispatch");
    if (kind === "preplan" && window.Preplan) Preplan.listPoints(rows, key);
    for (const x of rows) {
      const at = x.lat != null && x.lon != null ? [x.lon, x.lat] : null;
      const where = kind === "notes" ? x.label : x.addr_label;
      const go = async () => {
        flyTo(x);
        const page = where ? await open(where, at) : false;
        if (!page && kind === "docs") PreplanDocs.view(x);
        else if (page === null) UI.toast("Not an address the map knows", "err");
      };
      let li, button;
      if (kind === "notes") {
        li = noteRow(x, $("#sv-note-form"), go);
        button = li.querySelector(".si-open");
      } else {
        li = kind === "preplan" ? Preplan.listRow(x, $("#sv-pp-list-form"), readonly, where ? async () => {
          if ((await open(where, at)) === null) UI.toast("Not an address the map knows", "err");
        } : null)
          : PreplanDocs.listRow(x, $("#sv-docs-list-form"), readonly, go);
        button = li.querySelector(".pp-go");
        if (kind === "preplan") button.addEventListener("click", () => flyTo(x));
        const meta = [where || "No address", kind === "docs" ? PreplanDocs.KINDS[x.kind] : "", x.review_due && kind === "docs" ? "Review due" : ""]
          .filter(Boolean).join(" · ");
        button.after(el("span", "dim small", meta));
      }
      if (button) button.dataset.key = `${kind}-${x.id}`;
      ol.append(li);
    }
    const word = { notes: "note", preplan: "point", docs: "document" }[kind];
    return { nodes: rows.length ? [ol] : [el("div", "empty", "None")], count: `${rows.length} ${word}${rows.length === 1 ? "" : "s"}` };
  }
  // after a write: what is on screen is read again (the old rows stay until it is)
  function refresh() {
    loadNotes();
    loadSite();
    for (const kind of KINDS) S.asked[kind] = null;
    if (window.BldgEdit) BldgEdit.redraw();
  }
  // the lists are read again when next shown (left, or something may have changed)
  function stale() {
    for (const kind of KINDS) S.asked[kind] = null;
  }
  // the map was made after the page: its points and documents go on it
  function remap() {
    if (S.place && window.Preplan) Preplan.search(S.place);
  }
  // the list's controls, by its filter; a building's page has none ("Expired too" as set still holds there)
  function head(filter, onPage) {
    // the list's own forms: theirs while the list and its filter are on screen, kept as typed otherwise
    for (const [id, kind] of [["#sv-note-form", "notes"], ["#sv-pp-list-form", "preplan"], ["#sv-docs-list-form", "docs"]]) {
      show($(id), !!$(id).firstChild && !onPage && filter === kind);
    }
    if (window.Preplan && (onPage || filter !== "preplan")) Preplan.listPoints(null);
    show($("#sv-notes-all").closest("label"), !onPage && filter === "notes");
    show($("#sv-note-add"), !onPage && filter === "notes" && may("dispatch"));
    show($("#sv-pp-csv"), may("app") && !onPage && filter === "preplan");
  }

  if (typeof cad !== "undefined" && $("#sv-site")) {
    // typed into: what leaving the building would lose (a point's or a photo's place on the map counts too)
    for (const id of [...Object.keys(FORMS), ...LIST_FORMS]) {
      for (const type of ["input", "change"]) {
        $(id).addEventListener(type, (e) => { const f = e.target.closest("form"); if (f) f.dataset.typed = "1"; });
      }
    }
    // a form opened, or a point tapped: brought to the screen (a phone's is above, or below, what was tapped)
    for (const id of [...Object.keys(FORMS), ...LIST_FORMS]) {
      new MutationObserver((seen) => {
        if (seen.some((m) => m.addedNodes.length)) requestAnimationFrame(() => $(id).scrollIntoView({ block: "nearest" }));
      }).observe($(id), { childList: true });
    }
    $("#sv-site").addEventListener("click", (e) => {
      if (e.target.closest("#sv-pp-rows .pp-go, ol.pp-list .pp-go") && !e.target.closest("#sv-pp-docs, #sv-photo-rows")) {
        $("#sv-site .be-mapbox").scrollIntoView({ block: "nearest" });
      }
    });
    $("#sv-pp-csv").href = "/api/cad/preplan.csv";
    $("#sv-notes-all").addEventListener("change", refresh);
    $("#sv-note-add").addEventListener("click", () => AddrHistory.noteForm($("#sv-note-form"), { where: $("#sv-where").value.trim() }, refresh));
    $("#si-note-add").addEventListener("click", () => AddrHistory.noteForm($("#si-note-form"), { where: S.place }, refresh));
  }
  return { KINDS, page, list, refresh, stale, remap, head, typed, dirty, has, leave, moved, sync, layout };
})();
