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
  const S = { place: null, seq: 0, lists: {}, asked: {}, lseq: {} };
  const $ = (sel) => document.querySelector(sel);
  const may = (what) => !!(window.canDo && canDo(what));
  const all = () => !!($("#sv-notes-all") && $("#sv-notes-all").checked);
  const day = (t) => (window.AddrHistory ? AddrHistory.day(t) : "");

  async function restore(n) {
    try {
      await api("POST", `/api/cad/premise/${n.id}`, { action: "restore", operator: operator() });
      refresh();
    } catch (e) { UI.toast(e.message, "err"); }
  }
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
    li.append(body);
    if (may("dispatch")) li.append(UI.menu.button(`${A.title(n.category)}: ${n.label}`, () => [
      { label: "Edit", run: () => A.noteForm(host, { note: n }, refresh) },
      n.active ? { label: "Expire", hint: "no longer shown", run: () => A.expire(n, refresh) }
        : { label: "Restore", run: () => restore(n) },
    ], { key: `svn:${n.id}` }));
    return li;
  }
  const none = (text) => el("li", "empty", text);
  const notesUrl = (where) => {
    const p = new URLSearchParams();
    if (where) p.set("where", where);
    if (all()) p.set("all", "1");
    return `/api/cad/premise?${p}`;
  };

  // ---- the page -----------------------------------------------------------------------------------------------------
  async function loadNotes() {
    const place = S.place, seq = ++S.seq;
    if (!place) return;
    try {
      const d = await api("GET", notesUrl(place));
      if (seq !== S.seq) return;
      $("#si-note-n").textContent = d.notes.length ? String(d.notes.length) : "";
      $("#si-note-rows").replaceChildren(...(d.notes.length ? d.notes.map((n) => noteRow(n, $("#si-note-form"))) : [none("None")]));
    } catch (e) {
      if (seq === S.seq) $("#si-note-rows").replaceChildren(none(`Not loaded: ${e.message}`));
    }
  }
  // the address whose page is on screen, or null
  function page(place) {
    place = place || null;
    show($("#si-note-add"), may("dispatch"));
    if (place === S.place) return;
    S.place = place;
    S.seq++;
    for (const id of ["#si-note-form", "#sv-note-form"]) { $(id).replaceChildren(); show($(id), false); }
    $("#si-note-rows").replaceChildren();
    $("#si-note-n").textContent = "";
    show($("#si-more"), !!place);
    if (!place) { if (window.Preplan) Preplan.closeSearch(); return; }
    loadNotes();
    if (window.Preplan) Preplan.search(place);
  }

  // ---- the list -----------------------------------------------------------------------------------------------------
  const keyOf = (kind, q) => JSON.stringify([kind, q, kind === "notes" && all(), kind !== "notes" && may("app")]);
  async function fetchList(kind, q) {
    if (kind === "notes") return (await api("GET", notesUrl(q))).notes;
    if (!q && !may("app")) return null;                                  // (every one at once: admins)
    const where = q ? `?where=${encodeURIComponent(q)}` : "";
    if (kind === "preplan") return (await api("GET", `/api/cad/preplan${where}`)).points;
    return (await api("GET", `/api/cad/preplan/docs${where || "?all=1"}`)).docs;
  }
  async function load(kind, q) {
    const key = keyOf(kind, q), seq = S.lseq[kind] = (S.lseq[kind] || 0) + 1;
    S.asked[kind] = key;
    let got;
    try { got = { key, rows: await fetchList(kind, q) }; } catch (e) { got = { key, err: e.message }; }
    if (seq !== S.lseq[kind]) return;
    S.lists[kind] = got;
    if (window.BldgEdit) BldgEdit.redraw();
  }
  // {nodes, count} of the list; open(address, [lon, lat] | null) opens a building's page
  function list(kind, q, open) {
    const got = S.lists[kind], key = keyOf(kind, q);
    if (S.asked[kind] !== key) load(kind, q);
    const say = (cls, text) => ({ nodes: [el("div", cls, text)], count: "" });
    if (!got || got.key !== key) return say("loading", "Loading");
    if (got.err) return say("empty", got.err);
    if (!got.rows) return say("empty", "Type an address");
    const rows = got.rows, ol = el("ol", "si-list");
    for (const x of rows) {
      const at = x.lat != null && x.lon != null ? [x.lon, x.lat] : null;
      if (kind === "notes") { ol.append(noteRow(x, $("#sv-note-form"), () => open(x.label, at))); continue; }
      const li = el("li", "item si-row");
      const b = el("button", "quiet be-pick");
      b.type = "button";
      const text = kind === "docs" ? x.title : window.Preplan ? Preplan.line(x) : x.kind;
      const meta = [x.addr_label || "No address", kind === "docs" && window.PreplanDocs ? PreplanDocs.KINDS[x.kind] : "",
                    x.review_due ? "Review due" : ""].filter(Boolean).join(" · ");
      b.append(el("span", "txt", text), el("span", "dim small", meta));
      b.addEventListener("click", () => open(x.addr_label, at));
      li.append(b);
      ol.append(li);
    }
    const word = { notes: "note", preplan: "point", docs: "document" }[kind];
    return { nodes: rows.length ? [ol] : [el("div", "empty", "None")], count: `${rows.length} ${word}${rows.length === 1 ? "" : "s"}` };
  }
  // after a write: what is on screen is read again (the old rows stay until it is)
  function refresh() {
    loadNotes();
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
    show($("#sv-notes-all").closest("label"), !onPage && filter === "notes");
    show($("#sv-note-add"), !onPage && filter === "notes" && may("dispatch"));
    show($("#sv-pp-csv"), may("app") && !onPage && filter === "preplan");
  }

  if (typeof cad !== "undefined" && $("#sv-site")) {
    $("#sv-pp-csv").href = "/api/cad/preplan.csv";
    $("#sv-notes-all").addEventListener("change", refresh);
    $("#sv-note-add").addEventListener("click", () => AddrHistory.noteForm($("#sv-note-form"), { where: $("#sv-where").value.trim() }, refresh));
    $("#si-note-add").addEventListener("click", () => AddrHistory.noteForm($("#si-note-form"), { where: S.place }, refresh));
  }
  return { KINDS, page, list, refresh, stale, remap, head };
})();
