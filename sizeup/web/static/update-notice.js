// "Update coming" (sizeup/updatenotice.py): the state push's `update` says a new task is about to take over ("soon", about
// a minute ahead) or that this one is handing over now ("now", its last push). Warn only: nothing waits for it.
//   soon     "sizeup will update in about a minute ..."
//   now      "sizeup is updating — back in a few seconds" (also: "soon", then the pushes stop: the handover has begun)
//   updated  the first state after a handover (no `update` in it, or the pushes came back): "Updated", for a few
//            seconds; the new build's chip and the safe reload follow (stale-tab.js, #1042)
//   (none)   cleared: a "soon" that ends with the pushes still flowing is a deploy that didn't happen: no "Updated"
"use strict";

window.UpdateNotice = (() => {
  const num = (v, d) => (Number.isFinite(+v) && +v >= 0 && v !== undefined ? +v : d);
  const QUIET_MS = num(window.SIZEUP_UPDATE_QUIET_MS, 5000);      // no push this long after "soon": the handover began
  const DONE_MS = num(window.SIZEUP_UPDATE_DONE_MS, 5000);        // "Updated" shown this long
  const NOW_MAX_MS = num(window.SIZEUP_UPDATE_NOW_MAX_MS, 180000); // "updating" at most this long (then the connection pill speaks)
  const TEXT = {
    soon: "sizeup will update in about a minute — it only takes a few seconds; nothing you're doing will be lost",
    now: "sizeup is updating — back in a few seconds",
    updated: "Updated",
  };
  let phase = "", lastAt = 0, nowAt = 0, doneTimer = null;
  const el = () => document.getElementById("update-banner");

  function draw() {
    const b = el();
    if (!b) return;
    b.hidden = !phase;
    b.dataset.phase = phase;
    b.classList.toggle("ok", phase === "updated");
    b.classList.toggle("info", phase !== "updated");
    if (phase) b.textContent = TEXT[phase];
  }
  function set(p) {
    if (p === phase) return;
    phase = p;
    if (p === "now") nowAt = Date.now();
    if (doneTimer) { clearTimeout(doneTimer); doneTimer = null; }
    if (p === "updated") doneTimer = setTimeout(() => { doneTimer = null; set(""); }, DONE_MS);
    draw();
  }

  // every state push (cad.js onState)
  function seen(update) {
    const was = phase, gap = lastAt ? Date.now() - lastAt : 0;
    lastAt = Date.now();
    const st = update && typeof update === "object" ? update.state : "";
    if (st === "now" || st === "soon") return set(st);
    if (was === "now" || (was === "soon" && gap > QUIET_MS)) return set("updated");   // the next task's first push
    if (was === "soon") return set("");                // called off: no handover
  }

  // the pushes stopped after "soon": the handover has begun; "now" doesn't outstay NOW_MAX_MS
  setInterval(() => {
    if (phase === "soon" && lastAt && Date.now() - lastAt > QUIET_MS) set("now");
    else if (phase === "now" && Date.now() - nowAt > NOW_MAX_MS) set("");
  }, 1000);

  return { seen, get phase() { return phase; } };
})();
