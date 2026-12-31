// On a call's rig rows: what the rig did (left, arrived, drive beside the estimate), its route on the map on demand, and
// who the app saw on it (#1643, #1669). Officers and admins: whoami says crew_records, the hub checks every request.
(() => {
  "use strict";
  const EVERY_MS = 15000, LINE = "trip-route";
  const HEADING = "Seen on the rig by the app";
  const NOTE = "Only those the app could confirm. Others may have been on the rig too.";
  let data = null, forId = null, at = 0, busy = false, shown = null;       // shown: {id, unit}, the route on the map

  const may = () => !!(cad.who && cad.who.crew_records);
  const url = (id, tail) => `/api/cad/incident/${id}/${tail}`;
  const mins = (s) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;

  async function load(id) {
    if (busy) return;
    busy = true;
    try {
      const got = await api("GET", url(id, "trips"));
      const changed = forId !== id || JSON.stringify(got) !== JSON.stringify(data);
      data = got;
      forId = id;
      at = Date.now();
      if (changed && selected() && selected().id === id) renderDetail();
    } catch (_) { at = Date.now(); forId = id; data = null; }
    busy = false;
  }

  const mine = (unit) => data && forId === (selected() || {}).id
    ? { trip: data.trips.find((t) => t.unit === unit), crew: data.crew.filter((c) => c.unit === unit) } : null;

  // called while a rig row is drawn: what of ours it shows (and asks the hub when that is old)
  function sig(inc, unit) {
    if (!may()) return "";
    if (forId !== inc.id || Date.now() - at > EVERY_MS) load(inc.id);
    if (shown && shown.id !== inc.id) hide();
    const m = mine(unit);
    return m ? JSON.stringify([m, !!shown && shown.unit === unit]) : "";
  }

  function fill(li, inc, unit) {
    const m = may() && mine(unit);
    if (!m) return;
    const t = m.trip;
    if (t) {
      const line = el("div", "trip dim small");
      if (t.left_at || t.arrived_at || t.scene_left_at || t.back_at) {
        const by = el("span", "", "By location");
        by.title = "Times from the place of the rig's phone. The row above is what the county wrote.";
        line.append(by);
      }
      for (const [k, v] of [["Left", t.left_at], ["Arrived", t.arrived_at], ["Left scene", t.scene_left_at], ["Back", t.back_at]]) {
        if (v) line.append(el("span", "", `${k} ${fmtTime(v, true)}`));
      }
      if (t.drive_s != null) {
        const d = el("span", "", `Drive ${mins(t.drive_s)}${t.estimate_s != null ? ` · est ${mins(t.estimate_s)}` : ""}`);
        d.title = "Drive: left to arrived, by location" + (t.estimate_s != null ? ". est: the road estimate, firehouse to the call, without turnout" : "");
        line.append(d);
      }
      if (t.route) {
        const on = !!shown && shown.unit === unit;
        const b = el("button", "mini ro-ok", on ? "Hide route" : "Route");
        b.type = "button";
        b.addEventListener("click", (e) => { e.stopPropagation(); if (on) { hide(); renderDetail(); } else draw(inc.id, unit); });
        line.append(b);
      }
      li.append(line);
    }
    if (!m.crew.length) return;
    const list = el("div", "crew small");
    const sure = m.crew.filter((c) => !c.maybe), unsure = m.crew.filter((c) => c.maybe);
    if (sure.length) {
      const head = el("span", "dim", HEADING);
      head.title = NOTE;
      list.append(head);
    }
    for (const c of sure) {
      const one = el("span", c.removed_at ? "crew-one off" : "crew-one");
      one.title = c.confirmed_by ? `${c.why}, confirmed by ${c.confirmed_by}` : c.why;
      const name = el(c.removed_at ? "s" : "span", "", c.name);
      one.append(name, el("span", "dim", `${fmtTime(c.since)}${c.until ? `–${fmtTime(c.until)}` : ""}`));
      if (c.removed_at) one.append(el("span", "dim", `taken off by ${c.removed_by}`));
      else {
        one.append(offButton(inc.id, c, `Take ${c.name} off`));
      }
      list.append(one);
    }
    for (const c of unsure) {
      const one = el("span", "crew-one maybe dim");
      one.title = `Not sure: ${c.why}`;
      const yes = el("button", "mini ro-ok", "Confirm");
      yes.type = "button";
      yes.addEventListener("click", (e) => { e.stopPropagation(); say(inc.id, c, "confirm"); });
      one.append(el("span", "", `Maybe: ${c.name}`), el("span", "", fmtTime(c.since)), yes,
                 offButton(inc.id, c, `Not ${c.name}`));
      list.append(one);
    }
    const csv = el("a", "dim", "CSV");
    csv.href = url(inc.id, "crew.csv");
    csv.setAttribute("download", "");
    if (sure.length) list.append(csv);
    li.append(list);
  }

  function offButton(id, c, title) {
    const x = el("button", "mini ro-ok crew-off", "×");
    x.type = "button";
    x.title = title;
    x.setAttribute("aria-label", title);
    x.addEventListener("click", (e) => {
      e.stopPropagation();
      if (confirm(c.maybe ? `${c.name} was not on ${c.unit}?` : `Take ${c.name} off ${c.unit}'s list?`)) say(id, c, "remove");
    });
    return x;
  }

  async function say(id, c, action) {
    try {
      await api("POST", url(id, "crew"), { action, id: c.id, operator: operator() });
      await load(id);
    } catch (e) { UI.toast(e.message, "err"); }
  }

  const theMap = () => { const v = window.CadMap && CadMap.detailMap(); return v && v.map; };

  function hide() {
    shown = null;
    const map = theMap();
    if (!map) return;
    for (const leg of ["out", "back"]) {
      if (map.getLayer(`${LINE}-${leg}`)) map.removeLayer(`${LINE}-${leg}`);
      if (map.getSource(`${LINE}-${leg}`)) map.removeSource(`${LINE}-${leg}`);
    }
  }

  async function draw(id, unit) {
    let path;
    try { path = await api("GET", url(id, `trips/route?unit=${encodeURIComponent(unit)}`)); }
    catch (e) { UI.toast(e.message, "err"); return; }
    const map = theMap();
    if (!map || (selected() || {}).id !== id) return;
    hide();
    const all = [];
    for (const leg of ["out", "back"]) {
      const pts = path[leg].map((p) => [p[0], p[1]]);
      if (pts.length < 2) continue;
      all.push(...pts);
      map.addSource(`${LINE}-${leg}`, { type: "geojson", data: { type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: pts } } });
      map.addLayer({ id: `${LINE}-${leg}`, type: "line", source: `${LINE}-${leg}`,
                     layout: { "line-cap": "round", "line-join": "round" },
                     paint: { "line-color": "#B48CF2", "line-width": 4, ...(leg === "back" ? { "line-dasharray": [1, 2] } : {}) } });
    }
    shown = { id, unit };
    if (all.length) {
      const box = all.reduce((b, p) => b.extend(p), new maplibregl.LngLatBounds(all[0], all[0]));
      map.fitBounds(box, { padding: 40, maxZoom: 16, duration: 0 });
      $("#d-map").scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
    renderDetail();
  }

  window.Trips = { sig, fill };
})();
