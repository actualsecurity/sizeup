// Settings > Platform > Stations > Tapout (sizeup/cloud/tapout.py): the ring detector's key and what it last said;
// admins, the hub only. GET /api/cad/tapout: {keys, grace_s, device}; never a token or a hash. POST {action: add |
// rename | rotate | revoke | delete}: add and rotate answer the new token, shown here ONCE (this page's memory until
// Done, never stored). Its own card and poll, so typing is never wiped by another panel's render.
"use strict";
const TapoutCard = (() => {
  const POLL_MS = 10000;
  let card = null, status = null, form = null, reveal = null, timer = null, busy = false, last = null, said = "";
  let idIn = null, nameIn = null, fresh = null, editing = "";

  const when = (t) => (t ? fmtTime(t, true) : "—");
  const isOpen = () => !!card && card.isConnected && !(card.parentNode && card.parentNode.closest("[hidden]")) && !document.hidden;

  function btn(label, cls, fn) {
    const b = el("button", cls, label);
    b.type = "button";
    b.addEventListener("click", fn);
    return b;
  }

  async function act(body, done) {
    said = "";
    let ok = false;
    try {
      const r = await fetch("/api/cad/tapout", { method: "POST", cache: "no-store",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
      if (d.token) fresh = { id: d.id, token: d.token, rotated: body.action === "rotate", grace: d.grace_s };
      said = done || "";
      ok = true;
    } catch (e) { said = e.message; }
    await poll(true);
    return ok;
  }

  function build() {
    status = el("div");
    reveal = el("div");
    form = el("div", "row");
    const l1 = el("label", "field");
    idIn = el("input");
    idIn.maxLength = 40;
    idIn.spellcheck = false;
    idIn.title = "Lower case, digits, - and _ (e.g. tapout-hq). It is part of the key";
    l1.append("Id", idIn);
    const l2 = el("label", "field");
    nameIn = el("input");
    nameIn.maxLength = 60;
    l2.append("Name", nameIn);
    form.append(l1, l2, btn("Add key", "primary", async () => {
      const id = idIn.value.trim();
      if (!id) { said = "Id?"; render(); return; }
      if (await act({ action: "add", id, name: nameIn.value.trim() })) { idIn.value = ""; nameIn.value = ""; }
    }));
  }

  function renderReveal() {
    if (!fresh) { reveal.replaceChildren(); return; }
    const f = fresh;
    const box = el("div", "notice ok");
    const head = el("p", "", `${f.id}: new key · shown once`);
    head.title = "Not stored on the hub (only its hash). Put it on the device"
      + (f.rotated && f.grace ? ". The old one works until the device uses this one (24 h at most)" : "");
    const row = el("div", "row");
    row.append(btn("Copy key", "primary", async () => {
      try { await navigator.clipboard.writeText(f.token); if (window.UI && UI.toast) UI.toast("Copied", "ok"); } catch (_) { /* select it by hand */ }
    }), btn("Done", "", () => { fresh = null; render(); }));
    box.append(head, el("p", "mono", f.token), row);
    reveal.replaceChildren(box);
  }

  function stat(label, value, cls, title) {
    const tr = el("tr");
    const td = el("td", cls || "", value);
    if (title) td.title = title;
    tr.append(el("th", "", label), td);
    return tr;
  }

  // what the device last said on the hub path, and the last ring's two arrivals
  function deviceTable(d) {
    const v = d.device || {};
    const t = el("table", "evtable");
    const body = el("tbody");
    t.append(body);
    if (v.in_use) {
      body.append(stat("State", v.word || "—", v.state === "warn" ? "hl-bad" : "hl-ok"),
        stat("Armed", v.armed === undefined ? "—" : v.armed ? (v.line === "stuck" ? "yes · line stuck" : "yes") : "no",
          v.armed === false || v.line === "stuck" ? "hl-bad" : ""),
        stat("Last heard", when(v.heard_at), "t", "A heartbeat every 5 min; 15 min of silence warns"),
        stat("Version", v.version || "—", "mono"),
        stat("Signal", v.rssi === undefined ? "—" : `${v.rssi} dBm`, "t", "Wi-Fi signal at the device"));
      if (v.ntfy) body.append(stat("ntfy", v.ntfy, v.ntfy === "refused" ? "hl-bad" : "", "The crew page, as the device sees it"));
    } else {
      body.append(stat("State", "nothing heard on this key", "dim", "Put the key on the device"));
    }
    const r = v.ring;
    if (r) {
      const gap = r.hub_at && r.ntfy_at ? Math.abs(r.hub_at - r.ntfy_at) : null;
      body.append(stat("Last ring", `${when(r.at)}${r.test ? " · test" : ""}`, "t"),
        stat("Came first", `${r.first === "hub" ? "hub" : "ntfy"}${gap === null ? " · only" : ""}`, "",
          gap === null ? "The other path's copy has not arrived" : `The other one ${gap.toFixed(1)} s later`));
    }
    return t;
  }

  function nameCell(k) {
    const td = el("td", "");
    if (editing !== k.id) { td.textContent = k.name || "—"; return td; }
    const i = el("input");
    i.value = k.name || "";
    i.maxLength = 60;
    const save = () => { editing = ""; act({ action: "rename", id: k.id, name: i.value.trim() }); };
    i.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); save(); }
      if (e.key === "Escape") { editing = ""; render(); }
    });
    td.append(i, btn("Save", "sm", save));
    setTimeout(() => i.focus(), 0);
    return td;
  }

  function keysTable(d) {
    const t = el("table", "evtable");
    const hr = el("tr");
    for (const h of ["Name", "Id", "Key", "Last used", ""]) hr.append(el("th", "", h));
    t.append(el("thead"), el("tbody"));
    t.tHead.append(hr);
    for (const k of d.keys) {
      const tr = el("tr");
      const acts = el("td", "");
      if (!k.revoked) {
        acts.append(btn("Rename", "sm", () => { editing = k.id; render(); }), btn("Rotate", "sm", async () => {
          if (await UI.confirm(`New key for ${k.id}? The old one works until the device uses the new one (24 h at most).`,
            { ok: "Rotate", danger: false })) act({ action: "rotate", id: k.id });
        }), btn("Revoke", "sm danger", async () => {
          if (await UI.confirm(`Revoke ${k.id}? Refused from its next request; rings come by ntfy only.`, { ok: "Revoke" })) {
            act({ action: "revoke", id: k.id }, `${k.id} revoked`);
          }
        }));
      } else {
        acts.append(btn("New key", "sm", () => act({ action: "rotate", id: k.id })), btn("Delete", "sm danger", async () => {
          if (await UI.confirm(`Delete ${k.id}?`, { ok: "Delete" })) act({ action: "delete", id: k.id }, `${k.id} deleted`);
        }));
      }
      const state = k.revoked ? `revoked ${when(k.revoked)}` : k.old_token_live ? `rotated · old until ${when(k.grace_until)}` : "active";
      tr.append(nameCell(k), el("td", "mono t", k.id), el("td", k.revoked ? "hl-bad" : "", state),
        el("td", "t", when(k.last_used)), acts);
      t.tBodies[0].append(tr);
    }
    return t;
  }

  function render() {
    if (!card) return;
    const d = last;
    renderReveal();
    if (!d) { status.replaceChildren(el("p", "dim small", "Loading…")); return; }
    const head = el("div", "card-head");
    head.append(el("h2", "", "Tapout"), el("span", "spacer"));
    if (window.Help && Help.info) {
      head.append(Help.info("The ring detector on the station phone line posts to the hub with its own key (tp1.<id>.…), "
        + "beside its ntfy alert. A ring heard both ways is one pre-alert. The key opens Tapout's two routes and nothing "
        + "else. docs/mobile-api.md section 4.2", "About"));
    }
    const kids = [head];
    const active = d.keys.some((k) => !k.revoked);
    if (!active) {
      const p = el("p", "dim", "Not set up");
      p.title = "No active key: rings come by ntfy only";
      kids.push(p);
    }
    if (d.keys.length) kids.push(keysTable(d));
    if (active) kids.push(el("h3", "", "Device"), deviceTable(d));
    if (said) kids.push(el("p", "dim small", said));
    kids.push(el("p", "dim small", `hub.sqlite · ${when(d.at)}`));
    status.replaceChildren(...kids);
    form.hidden = active;        // (one device: Rotate renews its key)
  }

  async function poll(now) {
    clearTimeout(timer);
    timer = null;
    if ((busy && !now) || !isOpen()) return;
    busy = true;
    let again = true;
    try {
      const r = await fetch("/api/cad/tapout", { headers: { Accept: "application/json" }, cache: "no-store" });
      if (r.status === 403 || r.status === 404 || r.status === 409) { again = false; card.hidden = true; }
      else if (r.ok) { last = await r.json(); card.hidden = false; if (!editing) render(); }
    } catch (_) { /* the next poll tries again */ }
    busy = false;
    if (again && isOpen()) timer = setTimeout(poll, POLL_MS);
  }

  // settings.js, each render of Settings > Platform > Stations > Tapout: the card (made once), then the poll.
  function mount(node) {
    if (!card || !node.contains(card)) {
      card = el("div", "card s-card");
      card.hidden = true;
      build();
      card.append(status, reveal, form);
      node.replaceChildren(card);
    }
    render();
    if (!timer) poll();
  }

  return { mount };
})();
window.TapoutCard = TapoutCard;
