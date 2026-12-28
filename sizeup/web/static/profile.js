// The profile button, top right of the header (#818; admin, 2026-11: "move Re-sign in to the top right ... next to a
// profile icon that will later hold user profile settings"). Every page with the console's header: /cad and /monitor.
//
//   the button   a round avatar: the signed-in person's initials (whoami's name), else a person icon. Its ring says
//                how the Cloudflare Access sign-in stands (session.js): amber from 10 min before the end, red once
//                it has ended; beside it then a chip, "9 min · Re-sign in" / "Signed out · Re-sign in" (a link: the
//                re-sign-in pop-up, blocked: a new tab). What it means is in the hover text only.
//   its menu     UI.menu (keys, Esc, a click outside, fits a phone): who (name, role), "Sign-in until 14:32" (not
//                without Access), Re-sign in (the same pop-up), then ITEMS: what comes later (Preferences: the
//                per-user settings, GET/PUT /api/me/prefs, not built yet: hidden).
"use strict";

window.Profile = (() => {
  const box = document.getElementById("me");
  if (!box || !window.UI || !window.SessionWatch) return null;
  // later entries, each {label, run, hidden?}: Profile.add() puts one here; hidden ones are left out
  const ITEMS = [
    { label: "Preferences", hidden: true, run: () => {} },   // the per-user settings (/api/me/prefs): not yet
  ];

  const who = () => (typeof cad !== "undefined" && cad.who) || null;
  // "Ángel Ruiz" -> "ÁR", "Mary Ann Smith" -> "MS", "casey@example.org" -> "C"
  function initials(name) {
    const n = String(name || "").trim().split("@")[0];
    const words = n.split(/[\s._-]+/).filter((w) => /^[\p{L}\p{N}]/u.test(w));
    const pick = words.length > 1 ? [words[0], words[words.length - 1]] : words;
    return pick.map((w) => [...w][0].toUpperCase()).join("");
  }

  const chip = document.createElement("a");
  chip.className = "pill me-chip";
  chip.target = "_blank";
  chip.rel = "noopener";
  chip.hidden = true;
  chip.addEventListener("click", (e) => SessionWatch.reauth(e));
  const more = document.createElement("span");     // folded on a narrow header (style.css .me-more)
  more.className = "me-more";
  more.textContent = " · Re-sign in";
  const face = document.createElement("span");
  face.className = "me-av";
  const btn = UI.menu.button("Profile", items, { key: "profile", cls: "me-btn", face });
  box.append(chip, btn);

  function items() {
    const w = who(), s = SessionWatch.state(), out = [];
    const op = document.getElementById("operator");
    const me = w ? { ...w.titles, name: w.name, callsign: w.callsign } : null;     // (titles: unit, rank, quals, #1438)
    out.push({ info: true, label: me ? Who.text(me) : (op && op.value) || "Not signed in",
               hint: w ? w.role || "" : "",
               title: w ? [w.name === w.email ? `${w.email} (no name yet: Settings, Users)` : w.email, ...Who.hover(me)].join("\n") : "" });
    if (s.level === "out") out.push({ info: true, label: "Signed out", title: SessionWatch.tip() });
    else if (s.until) out.push({ info: true, label: `Sign-in until ${SessionWatch.when(s.until)}`, title: SessionWatch.tip() });
    if (s.access) out.push({ label: "Re-sign in", href: SessionWatch.href(), run: (e) => SessionWatch.reauth(e) });
    const more = ITEMS.filter((x) => !x.hidden);
    if (w && w.profile) more.unshift({ label: "My profile", run: myProfile });     // member profiles (#1273)
    if (more.length) out.push("-", ...more);
    return out;
  }

  // My profile (#1273): my company (mine to set), its firehouse, and what an admin set: rank, qualifications, app role
  async function myProfile() {
    const load = async (body) => {
      const r = await fetch("/api/cad/profile", { credentials: "same-origin", cache: "no-store",
        ...(body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}) });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.error || "Not saved");
      return j;
    };
    let p;
    try { p = await load(); } catch (_) { UI.toast("Profile not loaded: try again"); return; }
    const node = (tag, cls, text) => {
      const n = document.createElement(tag);
      if (cls) n.className = cls;
      if (text) n.textContent = text;
      return n;
    };
    const ov = node("div", "overlay"), panel = node("div", "dialog narrow");
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");
    panel.setAttribute("aria-label", "My profile");
    const head = node("div", "dialog-head"), body = node("div", "dialog-body"), foot = node("div", "dialog-foot");
    head.append(node("h2", "dialog-title", "My profile"));
    const pick = node("select");
    for (const c of [{ id: "", name: "No company" }, ...p.companies]) {
      const o = node("option", "", c.name);
      o.value = c.id;
      pick.append(o);
    }
    pick.value = p.company;
    const label = node("label", "", "Company "), house = node("p", "dim"), said = node("p", "small");
    label.append(pick);
    said.setAttribute("role", "status");
    const home = () => (p.companies.find((c) => c.id === p.company) || {}).home || "";
    const showHome = () => { house.textContent = home() ? `Firehouse: ${home()}` : ""; };
    showHome();
    pick.addEventListener("change", async () => {
      said.textContent = "";
      try {
        p = await load({ company: pick.value });
        said.textContent = "Saved";
      } catch (e) { said.textContent = e.message; }
      pick.value = p.company;
      showHome();
      showTitles();
    });
    const titles = node("p");       // (the unit moves with their company, #1438)
    const showTitles = () => {
      titles.textContent = [p.primary_unit && `Unit ${p.primary_unit}`, p.rank && p.rank.name, ...p.quals.map((q) => q.name)]
        .filter(Boolean).join(" · ");
      titles.hidden = !titles.textContent;
    };
    showTitles();
    body.append(label, house, titles,
      node("p", "dim", `App role: ${p.app_role_name}`), said);
    const done = node("button", "primary", "Done");
    done.type = "button";
    done.addEventListener("click", () => UI.dialog.close(ov));
    foot.append(done);
    panel.append(head, body, foot);
    ov.append(panel);
    document.body.append(ov);
    UI.dialog.open(ov, { focus: pick, onClose: () => ov.remove() });
  }

  function render() {
    const w = who(), s = SessionWatch.state();
    box.hidden = !s.access && !w;          // no Access (local dev, all-in-one): nothing to show yet
    const ini = w ? initials(w.name || w.email) : "";
    const sig = ini || "?";
    if (face.dataset.sig !== sig) {
      face.dataset.sig = sig;
      face.replaceChildren(ini || (window.Icon ? Icon("user") : "?"));
    }
    btn.classList.toggle("warn", s.level === "warn");
    btn.classList.toggle("err", s.level === "out");
    const name = w ? (w.name === w.email ? w.email : `${w.name} (${w.email})`) : "Profile";
    const tip = SessionWatch.tip();
    btn.title = tip ? `${name}\n${tip}` : name;
    btn.setAttribute("aria-label", s.label ? `Profile: ${s.label}` : "Profile");
    chip.hidden = !s.level;
    if (s.level) {
      const text = s.level === "out" ? "Signed out" : `${s.left} min`;
      if (chip.firstChild?.textContent !== text) chip.replaceChildren(text, more);
      chip.setAttribute("aria-label", `${text}: Re-sign in`);
      chip.classList.toggle("err", s.level === "out");
      if (chip.getAttribute("href") !== SessionWatch.href()) chip.setAttribute("href", SessionWatch.href());
      chip.title = tip;
    }
  }
  window.addEventListener("sizeup:session", render);
  window.addEventListener("sizeup:who", render);
  render();
  return { render, add: (it) => { ITEMS.push(it); }, items };
})();
