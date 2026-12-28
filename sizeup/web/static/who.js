/* How a person is written wherever people are listed (#1438): name, unit, rank, qualifications ("Casey E99 LT ECC").
   p: {name, callsign, primary_unit, rank, quals, company}, as the hub sends them. A chief officer's unit: name and
   number only, the rest on hover. A callsign that says the same as the unit isn't said twice. Which units are chiefs'
   is read from the board (cad.state), or from p.chief where the caller knows; a list kept by signature adds sig(). */
"use strict";

window.Who = (() => {
  const units = () => (typeof cad !== "undefined" && cad.state && cad.state.units) || [];
  const same = (a, b) => String(a || "").trim().toLowerCase() === String(b || "").trim().toLowerCase();
  const titlesOf = (p) => [p.rank, ...(p.quals || [])].filter(Boolean);
  const sig = () => units().filter((u) => u.kind === "chief").map((u) => u.name).join();    // (the board may come last)
  function parts(p) {
    const name = p.name || p.callsign || "Unnamed", unit = p.primary_unit || "";
    const chief = !!unit && (p.chief ?? units().some((u) => u.name === unit && u.kind === "chief"));
    return { name, chief, unit: same(unit, name) ? "" : unit,
             callsign: !chief && p.name && !same(p.callsign, unit) ? p.callsign || "" : "",
             titles: chief ? [] : titlesOf(p) };
  }
  // one string (a map's label, a menu's row); callsign false: where it was never shown
  function text(p, { callsign = true } = {}) {
    const w = parts(p);
    return [w.name, w.unit, callsign && w.callsign, ...w.titles.map((t) => t.short)].filter(Boolean).join(" ");
  }
  // hover: the titles in full (a chief's too, and the callsign left off their line) and the company
  function hover(p) {
    const w = parts(p);
    return [w.chief && p.callsign && !same(p.callsign, w.unit) && p.callsign, titlesOf(p).map((t) => t.name).join(" · "),
            p.company && p.company.name].filter(Boolean);
  }

  const span = (cls, str) => {
    const n = document.createElement("span");
    n.className = cls;
    if (str !== undefined) n.textContent = str;
    return n;
  };
  // the short forms after the name, as one element that wraps between titles; null: none
  function titles(p) {
    const list = parts(p).titles;
    if (!list.length) return null;
    const n = span("who-titles dim");
    list.forEach((t, i) => n.append(i ? " " : "", span("who-title", t.short)));
    n.title = hover(p).join("\n");
    return n;
  }
  // the line as elements, the name first (tag: its element). In a row cut with an ellipsis the name goes last.
  function nodes(p, { tag = "span", callsign = true, titled = true } = {}) {
    const w = parts(p), name = document.createElement(tag);
    name.className = "who-name";
    name.textContent = w.name;
    return [name, w.unit ? span("who-unit", w.unit) : null, callsign && w.callsign ? span("who-call dim", w.callsign) : null,
            titled ? titles(p) : null].filter(Boolean);
  }
  const spaced = (list) => list.flatMap((n, i) => (i ? [" ", n] : [n]));

  return { parts, text, hover, titles, nodes, spaced, sig };
})();
