// Rigs on location with no real position, parked on the street (the hub's lines: sizeup/cad/streetspot.py), for
// cadmap.js. A SPOT is {ll: [lon, lat], heading, on: "street_centre" | "street_edge" | "lot", estimated}: apply()
// draws a marker at one, made up or measured alike. park() turns a call's slots into spots at this zoom: a rig's drawn
// length depends on it. Further out than MIN_PPM the places stay those of MIN_PPM, so a rig never moves aside on a
// zoom out (cadmap.js makes one mark of those that then cover each other). A rig at a call with lines and no place of
// its own (no room, not there yet) is at the call's spot: on the street at the address. With no lines: the call's point.
"use strict";

window.StreetPark = (() => {
  const MIN_PPM = 1.1;                 // px a metre: the places are never worked out for a map further out than this
  const GAP_PX = 3, PIN_PX = 8;        // between two rigs; the pin's own radius, kept clear
  const RIGHT_M = 1.5;                 // right of the centre line, by the way the rig faces
  const STEP_M = 1;                    // how finely a free place is looked for
  const INSET_PX = 2;                  // a code may touch a parked vehicle's corner by this
  const BEND_M = 4;                    // a road bending more than this under a rig: no place there
  const STILL_MS = 2;                  // a live fix slower than this is standing: its stretch is left free

  const apply = (m, spot) => ({ ...m, lon: spot.ll[0], lat: spot.ll[1], heading: spot.heading, spot });

  // a line in metres east / north of its first point
  function flat(line) {
    const [lon0, lat0] = line.pts[0], kx = 111320 * Math.cos((lat0 * Math.PI) / 180), ky = 110574;
    const xy = line.pts.map(([lon, lat]) => [(lon - lon0) * kx, (lat - lat0) * ky]);
    const cum = [0];
    for (let i = 1; i < xy.length; i++) cum.push(cum[i - 1] + Math.hypot(xy[i][0] - xy[i - 1][0], xy[i][1] - xy[i - 1][1]));
    return { xy, cum, len: cum[cum.length - 1], lon0, lat0, kx, ky, at: line.at, step: line.step, dir: line.dir,
             gaps: line.gaps || [], next: {} };
  }
  function on(f, s) {
    let i = 0;
    while (i < f.xy.length - 2 && f.cum[i + 1] <= s) i++;
    const a = f.xy[i], b = f.xy[i + 1], seg = f.cum[i + 1] - f.cum[i], k = seg > 0 ? Math.max(0, Math.min(1, (s - f.cum[i]) / seg)) : 0;
    return [a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k];
  }
  // the box of a rig L by W metres centred s along the line, facing dir: {c, u (ahead), v (right), hl, hw}; on a bend,
  // midway between the road and its chord; null: bending too much
  function box(f, s, L, W, dir) {
    const a = on(f, s - L / 2), b = on(f, s + L / 2), p = on(f, s);
    let ux = (b[0] - a[0]) * dir, uy = (b[1] - a[1]) * dir;
    const n = Math.hypot(ux, uy) || 1;
    ux /= n; uy /= n;
    const mid = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
    if (Math.hypot(p[0] - mid[0], p[1] - mid[1]) > BEND_M) return null;
    const c = [(p[0] + mid[0]) / 2 + uy * RIGHT_M, (p[1] + mid[1]) / 2 - ux * RIGHT_M];
    return { c, u: [ux, uy], v: [uy, -ux], hl: L / 2, hw: W / 2 };
  }
  // two boxes overlap (separating axes)
  function meets(a, b) {
    const dx = b.c[0] - a.c[0], dy = b.c[1] - a.c[1];
    for (const [x, y] of [a.u, a.v, b.u, b.v]) {
      const r = (o) => o.hl * Math.abs(o.u[0] * x + o.u[1] * y) + o.hw * Math.abs(o.v[0] * x + o.v[1] * y);
      if (Math.abs(dx * x + dy * y) >= r(a) + r(b)) return false;
    }
    return true;
  }
  // a box of one line in another's metres
  function moved(o, from, to) {
    const lon = from.lon0 + o.c[0] / from.kx, lat = from.lat0 + o.c[1] / from.ky;
    return { ...o, c: [(lon - to.lon0) * to.kx, (lat - to.lat0) * to.ky] };
  }
  // a box of line f as a SPOT
  const spotOf = (f, b, on_, estimated) => ({ ll: [f.lon0 + b.c[0] / f.kx, f.lat0 + b.c[1] / f.ky],
    heading: (Math.atan2(b.u[0], b.u[1]) * 180 / Math.PI + 360) % 360, on: on_, estimated });

  // the next free place on a line: from the address on in the queue's way, beyond the rig before it, else the other
  // way; null: no room. f.next: how far each way is taken
  function place(f, L, W, dir, taken, gap) {
    // (the address at an end of the line, a corner or a dead end: the rig's end there, not over it)
    const start = Math.max(L / 2, Math.min(f.at, f.len - L / 2));
    for (const way of [f.step, -f.step]) {
      for (let s = f.next[way] ?? start; s - L / 2 >= -0.5 && s + L / 2 <= f.len + 0.5; s += way * STEP_M) {
        if (f.gaps.some(([g0, g1]) => s - L / 2 < g1 && s + L / 2 > g0)) continue;          // never across a junction
        const b = box(f, s, L, W, dir);
        if (!b) continue;
        const room = { ...b, hl: b.hl + gap / 2, hw: b.hw + gap / 2 };
        if (!taken.some((t) => meets(room, moved(t.box, t.f, f)))) { f.next[way] = s; return b; }
      }
    }
    return null;
  }

  // the call's own spot on a line: at the address, right of the centre line by the line's way
  function callSpot(f) {
    const s = Math.max(0, Math.min(f.at, f.len)), p = on(f, s), a = on(f, Math.max(0, s - 2)), b = on(f, Math.min(f.len, s + 2));
    let ux = (b[0] - a[0]) * f.dir, uy = (b[1] - a[1]) * f.dir;
    const n = Math.hypot(ux, uy) || 1;
    ux /= n; uy /= n;
    return { c: [p[0] + uy * RIGHT_M, p[1] - ux * RIGHT_M], u: [ux, uy] };
  }

  // markers with each rig at a call at its spot (apply). ppm: the map's px a metre; size(icon, ppm) -> [length, width]
  // px as drawn; state: kept by the map between draws (stale)
  function park(markers, M, ppm, size, state) {
    const parking = (M && M.parking) || {};
    state.any = Object.keys(parking).length > 0;
    ppm = state.ppm = Math.max(ppm || 0, MIN_PPM);
    if (!state.any) return markers;
    const gap = GAP_PX / ppm, spots = new Map(), taken = [], own = new Map();
    const pins = new Map(((M && M.incidents) || []).map((p) => [String(p.id), p]));
    // rigs with a real position, standing: their stretch of road is theirs (they are never moved)
    const first = Object.values(parking).flatMap((P) => P.lines).find((l) => l.pts.length > 1);
    if (first) {
      const f = flat(first);
      for (const m of markers) {
        if (m.place !== "position" || (m.speed || 0) >= STILL_MS) continue;
        const [L, W] = size(m.icon, ppm).map((v) => v / ppm);
        const known = typeof m.heading === "number", h = known ? (m.heading * Math.PI) / 180 : 0;
        const u = [Math.sin(h), Math.cos(h)];
        taken.push({ f, box: { c: [(m.lon - f.lon0) * f.kx, (m.lat - f.lat0) * f.ky], u, v: [u[1], -u[0]],
                               hl: L / 2, hw: (known ? W : L) / 2 } });
      }
    }
    for (const id of Object.keys(parking).sort((a, b) => a - b)) {       // calls in turn: the same order each draw
      const P = parking[id], lines = P.lines.filter((l) => l.pts.length > 1).map(flat), pin = pins.get(id);
      if (!lines.length) continue;
      own.set(id, { f: lines[0], ...callSpot(lines[0]), on: P.on, estimated: P.estimated });
      if (pin) {
        const f = lines[0], r = PIN_PX / ppm;
        taken.push({ f, box: { c: [(pin.lon - f.lon0) * f.kx, (pin.lat - f.lat0) * f.ky], u: [0, 1], v: [1, 0], hl: r, hw: r } });
      }
      const here = new Map(markers.filter((m) => String(m.incident_id) === id && typeof m.park === "number"
                                                 && m.place === "incident" && !m.ring).map((m) => [m.park, m]));
      P.slots.forEach((icon, i) => {                                      // every slot, held or not: nobody moves
        const m = here.get(i);
        const [L, W] = size(icon, ppm).map((v) => v / ppm);
        for (let k = 0; k < lines.length; k++) {
          const f = lines[(i + k) % lines.length];
          const b = place(f, L, W, (k === 0 && m && m.park_dir) || f.dir, taken, gap);      // the way it came, if known
          if (!b) continue;
          taken.push({ f, box: b });
          if (m) spots.set(m.unit, spotOf(f, b, P.on, P.estimated));
          return;
        }
      });
    }
    return markers.map((m) => {
      if (spots.has(m.unit)) return apply(m, spots.get(m.unit));
      const c = m.place === "incident" ? own.get(String(m.incident_id)) : null;      // no place of its own
      return c ? apply(m, spotOf(c.f, c, c.on, c.estimated)) : m;
    });
  }
  // the zoom moved enough that the places must be worked out again
  const stale = (state, ppm) => !!state.any && Math.abs(Math.max(ppm || 0, MIN_PPM) / state.ppm - 1) > 0.02;

  // for the codes' placing (cadmap.js placeLabels): a parked rig L by W px at x, y turned rot degrees, as three boxes
  // (a long vehicle on a slant fills little of its own bounding box, and the line's neighbours need the rest)
  function boxes(x, y, L, W, rot) {
    const a = ((rot || 0) * Math.PI) / 180, dx = Math.sin(a), dy = -Math.cos(a);
    const hx = Math.max(1, ((L / 3) * Math.abs(dx) + W * Math.abs(dy)) / 2 - INSET_PX);       // (its corners are round)
    const hy = Math.max(1, ((L / 3) * Math.abs(dy) + W * Math.abs(dx)) / 2 - INSET_PX);
    return [-1, 0, 1].map((k) => {
      const cx = x + (dx * L * k) / 3, cy = y + (dy * L * k) / 3;
      return [cx - hx, cy - hy, cx + hx, cy + hy];
    });
  }

  return { park, apply, stale, meets, boxes, MIN_PPM };
})();
