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
  const nameOfPerson = (p) => p.name || p.callsign || "Unnamed";
  const statusText = (x) => x.status === "not_coming" ? "Not coming"
    : x.status === "arrived" ? (x.to === "station" ? "At station" : x.to === "scene" ? "On scene" : "Arrived")
      : x.to === "station" ? "To station" : "To scene";
  // rank and qualifications (#1342), only where the hub sends them (profiles on): its order, the app's too
  const titlesOf = (p) => [p.rank, ...(p.quals || [])].filter(Boolean);
  const fullOf = (p) => [titlesOf(p).map((t) => t.name).join(" · "), p.company && p.company.name].filter(Boolean);
  function titles(p) {                       // the short forms after the name; null: none
    const list = titlesOf(p);
    if (!list.length) return null;
    const n = el("span", "who-titles dim");
    list.forEach((t, i) => n.append(i ? " · " : "", el("span", "who-title", t.short)));   // wraps between titles
    n.title = fullOf(p).join("\n");
    return n;
  }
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
    who.append(el("b", "", nameOfPerson(x)));
    if (x.name && x.callsign) who.append(el("span", "dim", ` ${x.callsign}`));
    const t = titles(x);
    if (t) who.append(" ", t);
    if (fullOf(x).length) who.title = [nameOfPerson(x), ...fullOf(x)].join("\n");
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
    // "None" says nobody has answered: only for a working emergency, and only from an answer that is current
    const none = !c && on() && !!data && !stale && !!inc && isOpen(inc) && inc.emergency;
    show(box, !!c || none);
    if (!c && !none) { box._sig = ""; return; }
    const s = JSON.stringify([inc.id, c, stale, c && c.items.map((x) => [fmtTime(x.at), fmtTime(x.eta_at)])]);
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
      : inc ? [inc].filter((x) => callOf(x.id) || (!stale && isOpen(x) && x.emergency))
        : cad.state.incidents.filter((x) => isOpen(x) && callOf(x.id));
    show(box, calls.length > 0);
    const s = JSON.stringify([!!inc, stale, calls.map((x) => {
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
    setText($("#duty-n"), `· ${items.length}`);
    show($("#duty-stale"), stale);
    const list = $("#duty-list");
    show(list, open);
    const s = JSON.stringify([items.map((d) => [d, fmtTime(d.until)])]);
    if (list._sig === s) return;
    list._sig = s;
    if (!items.length) return void list.replaceChildren(el("li", "empty", "None"));
    list.replaceChildren(...items.map((d) => {
      const t = titles(d);
      const li = el("li", "duty-row" + (t ? " titled" : ""));
      const who = el("span", "duty-who", nameOfPerson(d));
      who.title = [[nameOfPerson(d), d.name && d.callsign, `on since ${fmtTime(d.since)}`].filter(Boolean).join(" · "),
        ...fullOf(d)].join("\n");
      const at = el("span", "duty-at dim", d.place || "");
      at.title = d.place || "";
      const end = el("span", "duty-end", d.until === null ? "" : `to ${fmtTime(d.until)}`);
      if (d.until !== null) end.title = "On duty until";
      li.append(who, ...(t ? [t] : []), at, end);
      return li;
    }));
  }
  function setOpen(open) {
    $("#duty").classList.toggle("open", open);
    $("#duty-toggle").setAttribute("aria-expanded", String(open));
    duty();
  }

  function draw() {
    if (cad.state) renderQueue();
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

  return { sig, line };
})();
window.Responding = Responding;
