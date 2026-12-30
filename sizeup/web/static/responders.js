/* Who is coming to a call and who is on duty, from the phone app (GET /api/cad/responders, sizeup/cad/api.py):
   Responding (at the top of the right column; the incident's own card where the columns stack: cad.css), a line on its
   queue card, and On duty above the units. Only on a hub with responder
   status on (whoami "responders"); the wall board has none of it. An answer or duty change moves no CAD rev and is in
   no state push, so it is asked for every few seconds while the page is visible (ETag: nothing new is a 304). */
"use strict";

const Responding = (() => {
  const EVERY_MS = 4000, BACKOFF_MAX_MS = 60000, STALE_MS = 30000, TIMEOUT_MS = 10000;
  const FOLD_KEY = "sizeup.cad.dutyOpen";
  const COUNTS = [["to_station", "To station"], ["to_scene", "To scene"], ["arrived", "Arrived"], ["not_coming", "Not coming"]];
  const TIP = "Members' answers from the phone app";
  let data = null, tag = "", timer = 0, busy = false, fails = 0, okAt = 0, stale = false, refused = false, asked = null;

  const on = () => !BOARD && !refused && !!(cad.who && cad.who.responders) && canDo("active");
  function wanted() {                       // a closed call being looked at: its answers are asked for by id
    const inc = cad.mode === "view" ? selected() : null;
    return inc && !isOpen(inc) ? inc.id : null;
  }
  const callOf = (id) => (on() && data ? data.calls[String(id)] || null : null);
  const statusText = (x) => x.status === "not_coming" ? "Not coming"
    : x.status === "arrived" ? (x.to === "station" ? "At station" : x.to === "scene" ? "On scene" : "Arrived")
      : x.to === "station" ? "To station" : "To scene";
  const countText = (c) => COUNTS.filter(([k]) => c[k]).map(([k, label]) => `${label} ${c[k]}`);

  // ---- the queue card ----
  const sig = (id) => { const c = !stale && callOf(id); return c ? countText(c.counts).join() : ""; };
  function line(inc) {
    const c = !stale && isOpen(inc) && callOf(inc.id);
    if (!c) return null;
    const n = el("div", "qs resp-line");
    n.title = TIP;
    countText(c.counts).forEach((t, i) => n.append(i ? " · " : "", el("span", "resp-n", t)));   // wraps between counts
    return n;
  }

  // ---- the incident's card ----
  function row(x) {
    const li = el("li", "resp-row" + (x.status === "not_coming" ? " no" : ""));
    const who = el("span", "resp-who");
    who.append(...Who.spaced(Who.nodes(x, { tag: "b" })));       // (rank and quals only where the hub sends them)
    if (Who.hover(x).length) who.title = [Who.text(x), ...Who.hover(x)].join("\n");
    const st = el("span", `chip resp-st ${x.status}`, statusText(x));
    st.title = `Answered ${fmtTime(x.at)}`;
    li.append(who, st);
    const what = [x.station, x.rig].filter(Boolean).join(" · ");
    if (what) li.append(el("span", "resp-what", what));
    if (x.status === "responding" && x.eta_at) li.append(el("span", "resp-eta dim", `ETA ${fmtTime(x.eta_at)}`));
    return li;
  }
  function card() {
    const box = $("#d-resp");
    const inc = cad.mode === "view" ? selected() : null;
    const c = inc && callOf(inc.id);
    // "None" says nobody has answered: only for a working call, and only from an answer that is current
    const none = !c && on() && !!data && !stale && !!inc && isOpen(inc) && !inc.notice;
    show(box, !!c || none);
    if (!c && !none) { box._sig = ""; return; }
    const s = JSON.stringify([inc.id, c, stale, Who.sig(), c && c.items.map((x) => [fmtTime(x.at), fmtTime(x.eta_at)])]);
    if (box._sig === s) return;
    box._sig = s;
    setText($("#d-resp-counts"), c ? countText(c.counts).join(" · ") : "");
    show($("#d-resp-stale"), stale);
    fill($("#d-resp-list"), c);
  }
  function fill(list, c) {                   // those coming first
    const order = (x) => (x.status === "not_coming" ? 1 : 0);
    list.replaceChildren(...(c ? [...c.items].sort((a, b) => order(a) - order(b)).map(row) : [el("li", "empty", "None")]));
    return list;
  }

  // ---- the right column: the incident's, or on any other view each open call's that has answers ----
  function coming() {
    const box = $("#coming");
    const inc = cad.mode === "view" ? selected() : null;
    const calls = !on() || !data || !cad.state ? []
      : inc ? [inc].filter((x) => callOf(x.id) || (!stale && isOpen(x) && !x.notice))
        : cad.state.incidents.filter((x) => isOpen(x) && callOf(x.id));
    show(box, calls.length > 0);
    const s = JSON.stringify([!!inc, stale, Who.sig(), calls.map((x) => {
      const c = callOf(x.id);
      return [x.id, inc ? "" : [incTitle(x), locText(x)], c, c && c.items.map((i) => [fmtTime(i.at), fmtTime(i.eta_at)])];
    })]);
    if (box._sig === s) return;
    box._sig = s;
    const n = calls.flatMap((x) => (callOf(x.id) || { items: [] }).items).filter((x) => x.status !== "not_coming").length;
    setText($("#coming-n"), `· ${n}`);
    show($("#coming-stale"), stale);
    $("#coming-list").replaceChildren(...calls.flatMap((x) => [
      ...(inc ? [] : [el("div", "coming-call", [incTitle(x), locText(x)].filter(Boolean).join(" · "))]),
      fill(el("ol", "list"), callOf(x.id))]));
  }

  // ---- on duty ----
  const dutyOpen = () => store(FOLD_KEY) !== "0";
  function duty() {
    const box = $("#duty");
    show(box, on() && !!data);
    if (!on() || !data) return;
    const now = serverNow();
    const items = data.duty.filter((d) => d.until === null || d.until > now);     // (null: automatic duty)
    const open = box.classList.contains("open");
    const near = data.area || [];            // (absent: off on this hub)
    setText($("#duty-n"), `· ${items.length}` + (near.length && !open ? ` · ${near.length} in the area` : ""));
    area(near, open);
    show($("#duty-stale"), stale);
    const list = $("#duty-list");
    show(list, open);
    const s = JSON.stringify([Who.sig(), items.map((d) => [d, fmtTime(d.until)])]);
    if (list._sig === s) return;
    list._sig = s;
    if (!items.length) return void list.replaceChildren(el("li", "empty", "None"));
    list.replaceChildren(...items.map((d) => {
      const t = Who.titles(d), w = Who.parts(d);
      const li = el("li", "duty-row" + (t ? " titled" : ""));
      const who = el("span", "duty-who");
      who.append(...Who.spaced(Who.nodes(d, { callsign: false, titled: false })));      // (the callsign: on hover)
      who.title = [[w.name, w.unit, w.callsign, `on since ${fmtTime(d.since)}`].filter(Boolean).join(" · "),
        ...Who.hover(d)].join("\n");
      const at = el("span", "duty-at dim", d.place || "");
      at.title = d.place || "";
      const end = el("span", "duty-end", d.until === null ? "" : `to ${fmtTime(d.until)}`);
      if (d.until !== null) end.title = "On duty until";
      li.append(who, ...(t ? [t] : []), at, end);
      return li;
    }));
  }
  // in the area and not on duty: names only, the hub sends no place and no time
  function area(near, open) {
    show($("#area"), open && near.length > 0);
    setText($("#area-n"), ` · ${near.length}`);
    const list = $("#area-list"), s = JSON.stringify([Who.sig(), near]);
    if (list._sig === s) return;
    list._sig = s;
    list.replaceChildren(...near.map((p) => {
      const t = Who.titles(p), w = Who.parts(p);
      const li = el("li", "duty-row" + (t ? " titled" : ""));
      const who = el("span", "duty-who");
      who.append(...Who.spaced(Who.nodes(p, { callsign: false, titled: false })));
      who.title = [[w.name, w.unit, w.callsign].filter(Boolean).join(" · "), ...Who.hover(p)].join("\n");
      li.append(who, ...(t ? [t] : []));
      return li;
    }));
  }
  function setOpen(open) {
    $("#duty").classList.toggle("open", open);
    $("#duty-toggle").setAttribute("aria-expanded", String(open));
    duty();
  }

  // ---- which rigs are manned (#1441): the hub's `manning`, drawn and never worked out here ----
  const MAN = { manned: "Manned", coming: "Driver coming", could_be: "Could be manned", crew_coming: "Crew coming" };
  const manning = (id) => {                  // nothing when not known, off, or the answer is old
    const m = on() && data && !stale && data.manning && data.manning[String(id)];
    return m && MAN[m.state] ? m : null;
  };
  const manSig = (id) => {
    const m = manning(id);
    return m ? JSON.stringify([m, Who.sig(), (m.coming || []).map((c) => fmtTime(c.eta_at))]) : "";
  };
  // who and how many: [[words, what they are]]
  function manWho(m) {
    const driver = (p, eta) => [Who.text(p, { callsign: false }), eta ? `Driver · ETA ${fmtTime(eta)}` : "Driver"];
    return [...(m.by || []).map((p) => driver(p)), ...(m.coming || []).map((c) => driver(c.person, c.eta_at)),
      ...[[m.crew, m.crew === 1 ? "other on duty" : "others on duty"], [m.crew_coming, "crew coming"],
        [m.area, m.area === 1 ? "driver in the area" : "drivers in the area"]]            // (the hub counts only drivers)
        .filter(([n]) => n).map(([n, what]) => [`${n} ${what}`])];
  }
  // beside the unit's status (cad.css): a mark, a shape a state, then its words (where they fit); who on a click
  function mark(u) {
    const m = manning(u.id);
    if (!m) return null;
    const word = MAN[m.state];
    const b = UI.menu.button(`${u.name}: ${word}`, () => [{ info: true, label: word },
      ...manWho(m).map(([label, hint]) => ({ info: true, label, hint }))],
      { key: `man:${u.id}`, cls: "u-man", face: el("span", "u-man-word", word) });
    b.classList.remove("icon", "sm");
    b.dataset.state = m.state;
    b.title = [word, ...manWho(m).map((x) => x.filter(Boolean).join(" · "))].join("\n");
    const slot = el("span", "u-man-slot");      // the room it has: the button stays as small as what it says
    slot.dataset.state = m.state;
    slot.append(b);
    return slot;
  }

  function draw() {
    if (cad.state) { renderQueue(); renderUnits(); }
    card();
    coming();
    duty();
    roLockAll();
  }

  // ---- asking ----
  function later(ms) {
    clearTimeout(timer);
    timer = setTimeout(() => { timer = 0; poll(); }, ms);
  }
  async function poll() {
    if (busy) return;
    clearTimeout(timer);
    timer = 0;
    if (!on() || document.hidden) return;     // asked again by the next render, or when the page is shown
    busy = true;
    const call = wanted();
    let again = EVERY_MS;
    try {
      const r = await fetch(`/api/cad/responders${call ? `?call=${call}` : ""}`,
        { cache: "no-cache", signal: AbortSignal.timeout(TIMEOUT_MS) });
      if (r.status === 403 || r.status === 404) {       // not for this person, or off on this hub: stop asking
        refused = true;
        data = null;
        tag = "";
        draw();
        return;
      }
      if (!r.ok) throw new Error(String(r.status));
      const t = r.headers.get("ETag") || "";
      const fresh = !data || !t || t !== tag;
      if (fresh) data = await r.json();
      tag = t;
      asked = call;
      fails = 0;
      okAt = Date.now();
      const was = stale;
      stale = false;
      if (fresh || was) draw(); else { card(); coming(); duty(); }   // (unchanged: a duty that ran out still leaves)
    } catch (e) {
      fails += 1;
      again = Math.min(EVERY_MS * 2 ** fails, BACKOFF_MAX_MS);
      if (data && !stale && Date.now() - okAt > STALE_MS) { stale = true; draw(); }
    } finally {
      busy = false;
    }
    if (!fails && wanted() !== asked) again = 0;
    later(again);
  }

  function rendered() {                       // every state push and every selection
    if (on() && !document.hidden && !busy && (!timer || (!fails && wanted() !== asked))) poll();
    card();
    coming();
    duty();
  }

  if (!BOARD) {
    setOpen(dutyOpen());
    $("#duty-toggle").addEventListener("click", () => {
      const open = !$("#duty").classList.contains("open");
      store(FOLD_KEY, open ? "1" : "0");
      setOpen(open);
    });
    cad.hooks.push(rendered);
    window.addEventListener("sizeup:who", () => { refused = false; poll(); });
    document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
  }

  return { sig, line, mark, manSig };
})();
window.Responding = Responding;
