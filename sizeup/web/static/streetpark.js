// Rigs on location with no real position, parked on the street (the hub's lines: sizeup/cad/streetspot.py), for
// cadmap.js. A SPOT is {ll: [lon, lat], heading, on: "street_centre" | "street_edge" | "lot", estimated}: apply()
// draws a marker at one, made up or measured alike. park() turns a call's slots into spots at this zoom: a rig's drawn
// length depends on it. Too far out (rigs drawn much longer than the street has room for): no spots, the ring stays.
"use strict";

window.StreetPark = (() => {
  // px a metre: parked from ON_PPM, until it falls below OFF_PPM (between: as it was, so no flicker at the limit)
  const ON_PPM = 1.1, OFF_PPM = 0.95;
  const GAP_PX = 3, PIN_PX = 8;        // between two rigs; the pin's own radius, kept clear
  const RIGHT_M = 1.5;                 // right of the centre line, by the way the rig faces
  const STEP_M = 1;                    // how finely a free place is looked for

  const shows = (was, ppm) => ppm >= (was ? OFF_PPM : ON_PPM);
  const apply = (m, spot) => ({ ...m, lon: spot.ll[0], lat: spot.ll[1], heading: spot.heading, spot });

  // a line in metres east / north of its first point
  function flat(line) {
    const [lon0, lat0] = line.pts[0], kx = 111320 * Math.cos((lat0 * Math.PI) / 180), ky = 110574;
    const xy = line.pts.map(([lon, lat]) => [(lon - lon0) * kx, (lat - lat0) * ky]);
    const cum = [0];
    for (let i = 1; i < xy.length; i++) cum.push(cum[i - 1] + Math.hypot(xy[i][0] - xy[i - 1][0], xy[i][1] - xy[i - 1][1]));
    return { xy, cum, len: cum[cum.length - 1], lon0, lat0, kx, ky, at: line.at, step: line.step };
  }
  function on(f, s) {
    let i = 0;
    while (i < f.xy.length - 2 && f.cum[i + 1] <= s) i++;
    const a = f.xy[i], b = f.xy[i + 1], seg = f.cum[i + 1] - f.cum[i], k = seg > 0 ? Math.max(0, Math.min(1, (s - f.cum[i]) / seg)) : 0;
    return [a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k];
  }
  // the box of a rig L by W metres centred s along the line, facing dir: {c, u (ahead), v (right), hl, hw}
  function box(f, s, L, W, dir) {
    const a = on(f, s - L / 2), b = on(f, s + L / 2), p = on(f, s);
    let ux = (b[0] - a[0]) * dir, uy = (b[1] - a[1]) * dir;
    const n = Math.hypot(ux, uy) || 1;
    ux /= n; uy /= n;
    return { c: [p[0] + uy * RIGHT_M, p[1] - ux * RIGHT_M], u: [ux, uy], v: [uy, -ux], hl: L / 2, hw: W / 2 };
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
  // the first free place on a line: from the address on in the queue's way, else the other way; null: no room
  function place(f, L, W, dir, taken, gap) {
    const start = f.len && f.at <= 0 ? f.at + L / 2 : f.at;          // (a corner: its front at the corner, not over it)
    for (const way of [f.step, -f.step]) {
      for (let s = start; s - L / 2 >= -0.5 && s + L / 2 <= f.len + 0.5; s += way * STEP_M) {
        const b = box(f, s, L, W, dir);
        const room = { ...b, hl: b.hl + gap / 2, hw: b.hw + gap / 2 };
        if (!taken.some((t) => meets(room, moved(t.box, t.f, f)))) return b;
      }
    }
    return null;
  }

  // markers with each parked rig at its spot (apply). ppm: the map's px a metre; size(icon) -> [length, width] px as
  // drawn; state: {on}, kept by the map between draws (the limit's hysteresis)
  function park(markers, M, ppm, size, state) {
    const parking = (M && M.parking) || {};
    state.on = ppm > 0 && shows(state.on, ppm);
    state.any = Object.keys(parking).length > 0;
    state.ppm = ppm;
    if (!state.on || !state.any) return markers;
    const gap = GAP_PX / ppm, spots = new Map(), taken = [];
    const pins = new Map(((M && M.incidents) || []).map((p) => [String(p.id), p]));
    for (const id of Object.keys(parking).sort((a, b) => a - b)) {       // calls in turn: the same order each draw
      const P = parking[id], lines = P.lines.filter((l) => l.pts.length > 1).map(flat), pin = pins.get(id);
      if (!lines.length) continue;
      if (pin) {
        const f = lines[0], r = PIN_PX / ppm;
        taken.push({ f, box: { c: [(pin.lon - f.lon0) * f.kx, (pin.lat - f.lat0) * f.ky], u: [0, 1], v: [1, 0], hl: r, hw: r } });
      }
      const here = new Map(markers.filter((m) => String(m.incident_id) === id && typeof m.park === "number"
                                                 && m.place === "incident" && !m.ring).map((m) => [m.park, m]));
      P.slots.forEach((icon, i) => {                                      // every slot, held or not: nobody moves
        const m = here.get(i), dir = m && m.park_dir < 0 ? -1 : m ? 1 : P.lines[i % P.lines.length].dir;
        const [L, W] = size(icon).map((v) => v / ppm);
        for (let k = 0; k < lines.length; k++) {
          const f = lines[(i + k) % lines.length], b = place(f, L, W, dir, taken, gap);
          if (!b) continue;
          taken.push({ f, box: b });
          if (m) {
            spots.set(m.unit, { ll: [f.lon0 + b.c[0] / f.kx, f.lat0 + b.c[1] / f.ky],
                                heading: (Math.atan2(b.u[0], b.u[1]) * 180 / Math.PI + 360) % 360,
                                on: P.on, estimated: P.estimated });
          }
          return;
        }
      });
    }
    return markers.map((m) => (spots.has(m.unit) ? apply(m, spots.get(m.unit)) : m));
  }
  // the zoom moved enough that the places must be worked out again
  const stale = (state, ppm) => !!state.any && (shows(state.on, ppm) !== !!state.on || (state.on && Math.abs(ppm / state.ppm - 1) > 0.02));

  return { park, apply, stale, shows, meets, ON_PPM, OFF_PPM };
})();
