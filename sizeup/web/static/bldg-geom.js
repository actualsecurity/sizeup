// The buildings editor's geometry and words (bldg-edit.js, #1181): pure, no page, run in node by
// tests/test_buildings_editor.py. An outline here is polys = [[outer, hole...], ...], each ring open (the first point
// not repeated), points [lon, lat]; the hub's is a GeoJSON Polygon / MultiPolygon.
"use strict";

(() => {
  const round = (p) => [Math.round(p[0] * 1e7) / 1e7, Math.round(p[1] * 1e7) / 1e7];
  const same = (a, b) => a[0] === b[0] && a[1] === b[1];
  const openRing = (r) => (r.length > 1 && same(r[0], r[r.length - 1]) ? r.slice(0, -1) : r).map((p) => [p[0], p[1]]);

  function polysOf(g) {
    if (!g) return [];
    return (g.type === "Polygon" ? [g.coordinates] : g.coordinates).map((poly) => poly.map(openRing));
  }
  function geomOf(polys) {
    const all = polys.map((poly) => poly.map((r) => [...r, r[0]].map(round)));
    if (!all.length) return null;
    return all.length === 1 ? { type: "Polygon", coordinates: all[0] } : { type: "MultiPolygon", coordinates: all };
  }

  // the edge nearest a point in screen pixels: {poly, ring, edge, d, ll} (ll: the point on the edge) or null
  function nearestEdge(polys, at, project, unproject, tol) {
    let best = null;
    polys.forEach((poly, p) => poly.forEach((ring, r) => ring.forEach((a, e) => {
      const A = project(a), B = project(ring[(e + 1) % ring.length]);
      const dx = B.x - A.x, dy = B.y - A.y, len = dx * dx + dy * dy;
      const t = len ? Math.max(0, Math.min(1, ((at.x - A.x) * dx + (at.y - A.y) * dy) / len)) : 0;
      const x = A.x + t * dx, y = A.y + t * dy, d = Math.hypot(at.x - x, at.y - y);
      if (d <= tol && (!best || d < best.d)) best = { poly: p, ring: r, edge: e, d, at: { x, y } };
    })));
    if (best) best.ll = round(unproject(best.at));
    return best;
  }

  function insideRing(ring, p) {
    let inside = false;
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const a = ring[i], b = ring[j];
      if ((a[1] > p[1]) !== (b[1] > p[1]) && p[0] < ((b[0] - a[0]) * (p[1] - a[1])) / (b[1] - a[1]) + a[0]) inside = !inside;
    }
    return inside;
  }
  const inside = (polys, p) => polys.some((poly) => insideRing(poly[0], p) && !poly.slice(1).some((h) => insideRing(h, p)));
  const centre = (ring) => ring.reduce((c, p) => [c[0] + p[0] / ring.length, c[1] + p[1] / ring.length], [0, 0]);

  // where segment a-b crosses segment c-d: {t (along a-b), u (along c-d), pt} or null
  function crossing(a, b, c, d) {
    const rx = b[0] - a[0], ry = b[1] - a[1], sx = d[0] - c[0], sy = d[1] - c[1];
    const den = rx * sy - ry * sx;
    if (!den) return null;
    const t = ((c[0] - a[0]) * sy - (c[1] - a[1]) * sx) / den, u = ((c[0] - a[0]) * ry - (c[1] - a[1]) * rx) / den;
    return t >= 0 && t <= 1 && u >= 0 && u < 1 ? { t, u, pt: [a[0] + t * rx, a[1] + t * ry] } : null;
  }

  const ACROSS = "Draw the line across: in one side, out the other";
  // Cut an outline along a drawn line: {parts: [geometry, geometry]} or {error}. The line goes in and out of one of
  // its polygons once; its other polygons go with the nearer half.
  function splitByLine(geometry, line) {
    const polys = polysOf(geometry);
    if (line.length < 2 || inside(polys, line[0]) || inside(polys, line[line.length - 1])) return { error: ACROSS };
    const hits = [];
    polys.forEach((poly, p) => poly.forEach((ring, r) => ring.forEach((a, e) => {
      for (let s = 0; s + 1 < line.length; s++) {
        const x = crossing(line[s], line[s + 1], a, ring[(e + 1) % ring.length]);
        if (x) hits.push({ p, r, at: e + x.u, along: s + x.t, pt: x.pt });
      }
    })));
    if (hits.some((x) => x.r)) return { error: "The line crosses a courtyard: draw the parts" };
    if (hits.length !== 2 || hits[0].p !== hits[1].p) return { error: ACROSS };
    const [one, two] = hits.sort((a, b) => a.along - b.along);
    const ring = polys[one.p][0], n = ring.length;
    const forward = (from, to) => {                     // the ring's corners after `from`, up to `to`
      const out = [], span = (to - from + n) % n;
      for (let k = Math.floor(from) + 1; (k - from + n * 2) % n < span && out.length < n; k++) out.push(ring[k % n]);
      return out;
    };
    const via = line.slice(Math.floor(one.along) + 1, Math.floor(two.along) + 1);   // the line's own points inside
    const halves = [[one.pt, ...forward(one.at, two.at), two.pt, ...via.slice().reverse()],
                    [two.pt, ...forward(two.at, one.at), one.pt, ...via]].map((r) => [r.map(round)]);
    if (halves.some((h) => h[0].length < 3)) return { error: ACROSS };
    for (const hole of polys[one.p].slice(1)) halves[insideRing(halves[0][0], hole[0]) ? 0 : 1].push(hole);
    const parts = halves.map((h) => [h]);
    const mids = halves.map((h) => centre(h[0]));
    polys.forEach((poly, p) => {
      if (p === one.p) return;
      const c = centre(poly[0]);
      const d = mids.map((m) => Math.hypot(m[0] - c[0], m[1] - c[1]));
      parts[d[0] <= d[1] ? 0 : 1].push(poly);
    });
    return { parts: parts.map(geomOf) };
  }

  const many = (n, one) => `${n} ${one}${n === 1 ? "" : "s"}`;
  const NOUNS = { points: "point", documents: "document", notes: "note", calls: "call" };
  const counts = (o) => Object.entries(NOUNS).filter(([k]) => o[k]).map(([k, w]) => many(o[k], w)).join(" · ");
  // the hub's preview (or an answer's "moved") in a few words
  function moveWords(preview) {
    const moved = {};
    for (const m of preview.moves || []) moved[m.kind] = (moved[m.kind] || 0) + 1;
    const out = [["Move", counts(moved) || "none"]];
    const stay = counts(preview.follows || {});
    if (stay) out.push(["At its addresses", stay]);
    return out;
  }

  // a point really inside an outline (the average of its corners is not, for an L or a U): the widest stretch of a line
  // across its first polygon, taken between two of its corners' latitudes
  function within(g) {
    const rings = polysOf(g)[0];
    const lats = [...new Set(rings[0].map((p) => p[1]))].sort((a, b) => a - b);
    let best = null;
    for (let k = 0; k + 1 < lats.length; k++) {
      const y = (lats[k] + lats[k + 1]) / 2, xs = [];
      for (const ring of rings) {
        ring.forEach((a, i) => {
          const b = ring[(i + 1) % ring.length];
          if ((a[1] > y) !== (b[1] > y)) xs.push(a[0] + ((y - a[1]) * (b[0] - a[0])) / (b[1] - a[1]));
        });
      }
      xs.sort((a, b) => a - b);
      for (let i = 0; i + 1 < xs.length; i += 2) {
        const size = Math.min(xs[i + 1] - xs[i], (lats[k + 1] - lats[k]) * 2);
        if (!best || size > best.size) best = { size, p: [(xs[i] + xs[i + 1]) / 2, y] };
      }
    }
    return best ? best.p : centre(rings[0]);
  }

  const api = { within, polysOf, geomOf, nearestEdge, inside, insideRing, centre, splitByLine, moveWords, counts, many, round };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else window.BldgGeom = api;
})();
