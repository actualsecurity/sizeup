/* People on their way to the firehouse in their own cars (#1405, docs/mobile-api.md section 6.2): the list the console's
   maps draw (cadmap.js), from GET /api/cad/rigs/people, the app's `people`. The hub decides who is in it and where;
   nothing is decided or worked out here, and nothing is kept (memory only). Asked every few seconds only while a map
   that draws them is on screen and the page is visible; drawn from nothing older than the last 30 seconds' answers. */
"use strict";

window.OnWay = (() => {
  const URL_ = "/api/cad/rigs/people", EVERY_MS = 5000, STALE_MS = 30000, REFUSED_MS = 60000, TIMEOUT_MS = 10000;
  let list = [], okAt = 0, timer = 0, busy = false, said = "[]", rev;
  let redraw = () => {}, shown = () => false;

  const ready = () => !!(typeof cad !== "undefined" && cad.who && cad.who.rig_people);
  const fresh = () => Date.now() - okAt <= STALE_MS;
  // everyone the hub gave a place for (someone at a firehouse has none, and is never drawn)
  const places = () => (ready() && fresh() ? list.filter((p) => typeof p.lat === "number" && typeof p.lon === "number") : []);

  function take(next) {
    const sig = JSON.stringify(next);
    list = next;
    if (sig !== said) { said = sig; redraw(); }
  }
  function later(ms = EVERY_MS) { clearTimeout(timer); timer = setTimeout(() => { timer = 0; poll(); }, ms); }
  async function poll() {
    if (busy) return;
    clearTimeout(timer);
    timer = 0;
    if (!ready() || document.hidden || !shown()) return;       // asked again when a map is drawn
    let next = EVERY_MS;
    busy = true;
    try {
      const r = await fetch(URL_, { cache: "no-store", credentials: "same-origin", signal: AbortSignal.timeout(TIMEOUT_MS) });
      if (r.status === 403 || r.status === 404) {             // not for this person, or off just now: asked seldom
        next = REFUSED_MS;
        take([]);
        return;
      }
      if (!r.ok) throw new Error(String(r.status));
      const d = await r.json();
      okAt = Date.now();
      take(Array.isArray(d.people) ? d.people : []);
    } catch (e) {
      if (!fresh()) take([]);                                  // unheard from too long: nobody left drawn
    } finally {
      busy = false;
      later(next);
    }
  }
  // a map that draws them was drawn: asking goes on; at once when a setting changed (the Rig location switch)
  function want() {
    if (!ready() || document.hidden) return;
    const now = cad.state && cad.state.settings_rev, changed = rev !== undefined && now !== rev;
    rev = now;
    if (!busy && (!timer || changed)) poll();
  }
  return { places, want, ready, note: () => "",
           // cadmap.js: what to redraw when the list changes, and whether any map showing it is on screen
           listen(onChange, onScreen) { redraw = onChange; shown = onScreen; },
           changed: () => redraw() };
})();
