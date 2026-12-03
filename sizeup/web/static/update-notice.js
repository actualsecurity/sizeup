// "Update coming" (sizeup/updatenotice.py): the state push's `update` says a new task is about to take over ("soon", about
// a minute ahead) or that this one is handing over now ("now", its last push). Warn only: nothing waits for it.
// The top banner (#update-banner) says only "soon" and "Updated"; the connection states are the bottom bar's (live.js
// LiveConn, #1092), which this tells when a handover is under way, so it says "sizeup is updating" whatever answers meanwhile.
//   soon     the top banner: "sizeup will update in about a minute — ..."
//   now      the top banner off; LiveConn.updating(true): once the pushes stop, the bar says "sizeup is updating — back in
//            a few seconds" (even while Cloudflare answers 502 / 530). Pushes lost after "soon" with no "now" stay the
//            bar's own "Connection lost".
//   updated  the first state after a handover (no `update` in it, after "now", or after a gap after "soon" from another
//            server process or build than the one that said "soon"): "Updated", for a few seconds;
//            LiveConn.updating(false); the new build's chip and the safe reload follow (stale-tab.js, #1042). The same
//            process back after a gap (a wifi blip while the deploy was called off): cleared, no "Updated".
//   (none)   cleared: a "soon" that ends with the pushes still flowing is a deploy that didn't happen: no "Updated"
"use strict";

window.UpdateNotice = (() => {
  const num = (v, d) => (Number.isFinite(+v) && +v >= 0 && v !== undefined ? +v : d);
  const QUIET_MS = num(window.SIZEUP_UPDATE_QUIET_MS, 5000);      // a gap this long after "soon": the handover happened
  const DONE_MS = num(window.SIZEUP_UPDATE_DONE_MS, 5000);        // "Updated" shown this long
  const NOW_MAX_MS = num(window.SIZEUP_UPDATE_NOW_MAX_MS, 180000); // "updating" told at most this long (then "Connection lost")
  const TEXT = {
    soon: "sizeup will update in about a minute — it only takes a few seconds; nothing you're doing will be lost",
    updated: "Updated",
  };
  let phase = "", lastAt = 0, nowAt = 0, doneTimer = null, soonBoot = "", soonBuild = "";
  const el = () => document.getElementById("update-banner");
  const tell = (on) => { if (window.LiveConn && LiveConn.updating) LiveConn.updating(on); };

  function draw() {
    const b = el();
    if (!b) return;
    const text = TEXT[phase] || "";
    b.hidden = !text;
    b.dataset.phase = phase;
    b.classList.toggle("ok", phase === "updated");
    b.classList.toggle("info", phase !== "updated");
    if (text) b.textContent = text;
  }
  function set(p) {
    if (p === phase) return;
    const was = phase;
    phase = p;
    if (p === "now") { nowAt = Date.now(); tell(true); } else if (was === "now") tell(false);
    if (doneTimer) { clearTimeout(doneTimer); doneTimer = null; }
    if (p === "updated") doneTimer = setTimeout(() => { doneTimer = null; set(""); }, DONE_MS);
    draw();
  }

  // every state push (cad.js onState): its update, the server process it came from (live.js boot()), its build
  function seen(update, boot, build) {
    const was = phase, gap = lastAt ? Date.now() - lastAt : 0;
    lastAt = Date.now();
    boot = String(boot || ""); build = String(build || "");
    const st = update && typeof update === "object" ? update.state : "";
    if (st === "soon" && was !== "soon") { soonBoot = boot; soonBuild = build; }
    if (st === "now" || st === "soon") return set(st);
    if (was === "now") return set("updated");          // the next task's first push
    if (was === "soon") {                              // a gap, then no notice: a handover only if another process said it
      const other = (boot && soonBoot && boot !== soonBoot) || (build && soonBuild && build !== soonBuild);
      return set(gap > QUIET_MS && other ? "updated" : "");   // else called off (and maybe a blip meanwhile)
    }
  }

  // "now" never outstays NOW_MAX_MS: then whatever the bar knows ("Connection lost")
  setInterval(() => { if (phase === "now" && Date.now() - nowAt > NOW_MAX_MS) set(""); }, 1000);

  return { seen, get phase() { return phase; } };
})();
