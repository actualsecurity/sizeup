// Hand-corrected transcripts (sizeup/cad/sttfix.py): the private reference set for speech-to-text evaluation and #428's
// training bundles. Admins only.
//
//   SttFix.open(t)   a transmission's "Correct transcript" dialog (its "⋯" menu, cad.js): the words as said, spans tagged
//                    (address, callsign, category: select the words, then the kind), Reference, Save / Delete.
//                    GET /api/cad/stt/correction/<id>; POST the same {corrected, domain, tags, reference, based_on} |
//                    {delete}. The box starts from the text of the engine that produced the row (prefill), and the
//                    correction records which engine that was (based_on).
//   SttFix.queue()   the correction queue (#1735), from the card's "Work through": one clip at a time, played, its text
//                    to fix; Save (Enter), Right as is (Alt+A), Can't tell (Alt+C), Skip; Alt+P plays again.
//                    GET /api/cad/stt/queue?skip=; the saves are the same POST, with queue: true | {cant: true}.
//   SttFix.card()    Settings > App > Console > Records: the counts, "Keep corrected clips" (POST /api/cad/settings/stt_corrections) and
//                    the JSONL export (GET /api/cad/stt/corrections, .jsonl)
//
// Every node is built with textContent: a transcript is never parsed as markup.
"use strict";

window.SttFix = (() => {
  const KINDS = [["address", "Address"], ["callsign", "Callsign"], ["category", "Category"]];
  const engine = (m) => (/^aws/i.test(m || "") ? "AWS" : m ? "Whisper" : "STT");
  const enc = (id) => encodeURIComponent(id);

  // Tags keep their words through an edit, by offset: the edit is the one span that changed between the text before
  // and after (the common prefix and suffix stay), and its length change moves every tag behind it. A tag in front of
  // the edit stays; one whose own words were edited keeps what is left of them (dropped when nothing is). Never by
  // looking the words up: "61" is in "Engine 61 to 61 Example Ave" twice.
  function refit(tags, text, before) {
    if (before === undefined || before === text) {
      return tags.filter((g) => g.start >= 0 && g.end <= text.length && g.start < g.end)
        .map((g) => ({ ...g, text: text.slice(g.start, g.end) }));
    }
    const max = Math.min(before.length, text.length);
    let a = 0;
    while (a < max && before[a] === text[a]) a++;
    let z = 0;
    while (z < max - a && before[before.length - 1 - z] === text[text.length - 1 - z]) z++;
    const cut = before.length - z;              // the edit replaced before[a, cut) ...
    const put = text.length - z;                // ... with text[a, put)
    const delta = put - cut;
    const typed = text.slice(a, put);
    const out = [];
    for (const g of tags) {
      let s = g.start, e = g.end;
      if (e < a || (e === a && (cut > a || !typed || /\s/.test(typed)))) {
        // in front of the edit: as it was
      } else if (e === a) {
        e = put;                                 // typed on at the end of its last word: the word grew
      } else if (s >= cut) {
        s += delta;                              // behind the edit: moved by its length change
        e += delta;
      } else {                                   // the edit touched its words: what is left of them, with what was typed
        s = s <= a ? s : put;                    // in them (starting inside what was replaced: from after the new words)
        e = e >= cut ? e + delta : a;
      }
      while (s < e && /\s/.test(text[s])) s++;
      while (e > s && /\s/.test(text[e - 1])) e--;
      if (s < e) out.push({ ...g, start: s, end: e, text: text.slice(s, e) });
    }
    return out;
  }

  async function open(t) {
    let d;
    try {
      d = await api("GET", `/api/cad/stt/correction/${enc(t.id)}`);
    } catch (e) {
      UI.toast(`Can't open: ${e.message}`, "err");
      return;
    }
    const c = d.correction;
    const ov = el("div", "overlay");
    const panel = el("div", "dialog narrow");
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");
    panel.setAttribute("aria-labelledby", "sttfix-title");
    const head = el("div", "dialog-head");
    const h = el("h2", "dialog-title", "Correct transcript");
    h.id = "sttfix-title";
    head.append(h);
    const body = el("form", "dialog-body");
    body.append(el("p", "dim small", `${fmtTime(d.start, true)} · ${(typeof chName === "function" ? chName(d) : d.channel)}${d.talker ? ` · ${d.talker}` : ""}`));
    if (c && c.stale) body.append(el("p", "warnbox small", "Re-transcribed since"));
    for (const [text, model] of [[d.text, d.model], [d.alt_text, d.alt_model]]) {
      if (!text) continue;
      const p = el("p", "small");
      const tag = el("b", "", `${engine(model)} `);
      tag.title = model || "";
      p.append(tag, el("span", "dim", text));
      body.append(p);
    }
    const area = el("textarea");
    // a new correction starts from the text of the engine that produced the row, and says which engine that was
    const first = d.prefill || { text: d.text || "", engine: d.model || "" };
    Object.assign(area, { rows: 3, maxLength: 2000, value: c ? c.corrected : first.text, spellcheck: true });
    area.setAttribute("aria-label", "As said");
    let tags = ((c && c.tags) || []).map((g) => ({ ...g, text: (c.corrected || "").slice(g.start, g.end) }));
    const chips = el("div", "row");
    const drawTags = () => {
      chips.replaceChildren(...tags.map((g, i) => {
        const x = el("button", "chip", `${g.kind}${g.value ? ` (${g.value})` : ""}: ${g.text} ×`);
        x.type = "button";
        x.title = "Remove this tag";
        x.addEventListener("click", () => { tags.splice(i, 1); drawTags(); });
        return x;
      }));
    };
    let was = area.value;
    area.addEventListener("input", () => { tags = refit(tags, area.value, was); was = area.value; drawTags(); });
    const catVal = el("input");
    Object.assign(catVal, { type: "text", maxLength: 40, placeholder: "category", spellcheck: false });
    catVal.setAttribute("aria-label", "Category name for a category tag");
    const tagRow = el("div", "row");
    tagRow.append(el("span", "dim small", "Tag"));
    for (const [k, label] of KINDS) {
      const b = el("button", "mini", label);
      b.type = "button";
      b.title = `Select words above, then tag them as ${label.toLowerCase()}`;
      b.addEventListener("click", () => {
        let s = area.selectionStart, e = area.selectionEnd;
        while (s < e && /\s/.test(area.value[s])) s++;
        while (e > s && /\s/.test(area.value[e - 1])) e--;
        if (s >= e) { UI.toast("Select the words first", "info"); return; }
        const g = { kind: k, start: s, end: e, text: area.value.slice(s, e) };
        if (k === "category" && catVal.value.trim()) g.value = catVal.value.trim();
        tags = tags.filter((x) => !(x.kind === k && x.start === s && x.end === e)).concat(g)
          .sort((a, b2) => a.start - b2.start || a.end - b2.end);
        drawTags();
      });
      tagRow.append(b);
    }
    tagRow.append(catVal);
    const dom = el("select");
    dom.setAttribute("aria-label", "Domain");
    for (const k of d.domains) dom.append(new Option(k, k));
    dom.value = c ? c.domain : d.domain;
    const ref = el("input");
    ref.type = "checkbox";
    ref.checked = !!(c && c.reference);
    const refL = el("label", "inline");
    refL.append(ref, " Reference");
    refL.title = "Checked word for word: in the evaluation's reference set";
    const opts = el("div", "row");
    opts.append(dom, refL, el("span", "spacer"), el("span", "dim small", c ? `${c.by || "?"} · ${fmtTime(c.at, true)}` : ""));
    const err = el("p", "error small");
    err.hidden = true;
    const foot = el("div", "dialog-foot");
    if (c) {
      const del = el("button", "danger-quiet", "Delete");
      del.type = "button";
      del.addEventListener("click", async () => {
        if (!(await UI.confirm("Delete this correction?", { ok: "Delete" }))) return;
        try {
          await api("POST", `/api/cad/stt/correction/${enc(t.id)}`, { delete: true, operator: operator() });
          UI.toast("Correction deleted", "ok");
          UI.dialog.close(ov);
        } catch (ex) { err.textContent = ex.message; err.hidden = false; }
      });
      foot.append(del, el("span", "spacer"));
    }
    const no = el("button", "", "Cancel");
    no.type = "button";
    no.addEventListener("click", () => UI.dialog.close(ov));
    const yes = el("button", "primary", "Save");
    yes.type = "submit";
    foot.append(no, yes);
    body.append(area, tagRow, chips, opts, err, foot);
    body.addEventListener("submit", async (e) => {
      e.preventDefault();
      const text = area.value.trim();
      if (!text) { err.textContent = "Type the words as said"; err.hidden = false; return; }
      const lead = area.value.length - area.value.trimStart().length;      // the server trims: the spans move with it
      const out = refit(tags, area.value, was).map((g) => ({ kind: g.kind, start: g.start - lead, end: g.end - lead,
                                                        ...(g.value ? { value: g.value } : {}) }))
        .filter((g) => g.start >= 0 && g.end <= text.length);
      try {
        await UI.busy(api("POST", `/api/cad/stt/correction/${enc(t.id)}`, { corrected: text, domain: dom.value, tags: out,
                                                                           reference: ref.checked, operator: operator(),
                                                                           ...(c ? {} : { based_on: first.engine || "" }) }), yes);
        UI.toast(ref.checked ? "Saved · reference" : "Saved", "ok", out.length ? `${out.length} tag${out.length > 1 ? "s" : ""}` : "");
        UI.dialog.close(ov);
      } catch (ex) { err.textContent = ex.message; err.hidden = false; }
    });
    panel.append(head, body);
    ov.append(panel);
    document.body.append(ov);
    drawTags();
    UI.dialog.open(ov, { focus: area, onClose: () => ov.remove() });
  }

  // The queue. Skipped clips are left out until nothing else is left (this page's memory only).
  const skipped = [];
  async function queue(done) {
    const ov = el("div", "overlay");
    const panel = el("div", "dialog narrow");
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");
    panel.setAttribute("aria-labelledby", "sttq-title");
    const head = el("div", "dialog-head");
    const h = el("h2", "dialog-title", "Correction queue");
    h.id = "sttq-title";
    head.append(h);
    const body = el("form", "dialog-body");
    const tally = el("p", "dim small");
    const meta = el("div", "row");
    const about = el("span", "dim small");
    const playB = el("button", "mini", "Play");
    playB.type = "button";
    playB.title = "Play again (Alt+P)";
    meta.append(playB, about);
    const area = el("textarea");
    Object.assign(area, { rows: 3, maxLength: 2000, spellcheck: true });
    area.setAttribute("aria-label", "As said");
    const err = el("p", "error small");
    err.hidden = true;
    const foot = el("div", "dialog-foot");
    const button = (label, title, cls = "") => {
      const b = el("button", cls, label);
      b.type = "button";
      b.title = title;
      foot.append(b);
      return b;
    };
    const close = button("Close", "Esc");
    foot.append(el("span", "spacer"));
    const skip = button("Skip", "Offered again later");
    const cant = button("Can't tell", "Alt+C");
    const asis = button("Right as is", "Alt+A");
    const save = button("Save", "Enter", "primary");
    body.append(tally, meta, area, err, foot);
    panel.append(head, body);
    ov.append(panel);
    document.body.append(ov);

    let clips = [], cur = null, channels = [], busy = true, shut = false;
    const url = () => `/api/audio/${enc(cur.traffic_id)}.wav`;
    const quiet = () => { player.pause(); stopPlay(); };
    const replay = () => { if (cur) { quiet(); play(url()); } };
    const lock = (on) => {
      busy = on;
      for (const b of [playB, skip, cant, asis, save]) b.disabled = on || !cur;
      if (!on && cur) asis.disabled = !cur.prefill.text;
    };
    const drawTally = () => {
      tally.textContent = channels.map((c) => `${c.label} ${c.done}/${c.target}`).join(" · ");
    };
    async function next() {
      lock(true);
      quiet();
      err.hidden = true;
      try {
        if (!clips.length) {
          let d = await api("GET", `/api/cad/stt/queue?skip=${skipped.slice(-100).map(enc).join(",")}`);
          if (!d.clips.length && skipped.length) {          // only the skipped ones are left: offered again
            skipped.length = 0;
            d = await api("GET", `/api/cad/stt/queue?skip=`);
          }
          clips = d.clips;
          channels = d.channels;
        }
      } catch (ex) {
        cur = null;
        err.textContent = ex.message;
        err.hidden = false;
      }
      if (shut) return;
      cur = clips.shift() || null;
      drawTally();
      area.value = cur ? cur.prefill.text : "";
      area.disabled = !cur;
      about.textContent = cur ? [fmtTime(cur.start, true), typeof chName === "function" ? chName(cur) : cur.channel,
                                 cur.talker, `${Math.round(cur.end - cur.start)} s`].filter(Boolean).join(" · ")
        : err.hidden ? "Nothing left" : "";
      lock(false);
      if (cur) { area.focus(); play(url()); }
    }
    async function send(what, b) {
      if (busy || !cur) return;
      lock(true);
      err.hidden = true;
      const clip = cur;
      try {
        await UI.busy(api("POST", `/api/cad/stt/correction/${enc(clip.traffic_id)}`, { ...what, operator: operator() }), b);
      } catch (ex) {
        err.textContent = ex.message;
        err.hidden = false;
        lock(false);
        return;
      }
      if (!what.cant) { const c = channels.find((x) => x.key === clip.key); if (c) c.done++; }
      await next();
    }
    const words = (text) => ({ corrected: text, reference: true, based_on: cur.prefill.engine || "", queue: true });
    const doSave = () => {
      if (!area.value.trim()) { err.textContent = "Type the words as said"; err.hidden = false; return; }
      if (cur) send(words(area.value.trim()), save);
    };
    playB.addEventListener("click", replay);
    save.addEventListener("click", doSave);
    asis.addEventListener("click", () => { if (cur && cur.prefill.text) send(words(cur.prefill.text), asis); });
    cant.addEventListener("click", () => send({ cant: true }, cant));
    skip.addEventListener("click", () => { if (!busy && cur) { skipped.push(cur.traffic_id); next(); } });
    close.addEventListener("click", () => UI.dialog.close(ov));
    body.addEventListener("submit", (e) => e.preventDefault());
    panel.addEventListener("keydown", (e) => {
      if (e.isComposing) return;
      if (e.key === "Enter" && e.target === area && !e.shiftKey) { e.preventDefault(); if (!e.repeat) doSave(); return; }
      if (e.repeat) return;
      if (!e.altKey || e.ctrlKey || e.metaKey) return;
      const act = { KeyP: () => replay(), KeyA: () => asis.click(), KeyC: () => cant.click() }[e.code];
      if (act) { e.preventDefault(); act(); }
    });
    UI.dialog.open(ov, { focus: area, onClose: () => { shut = true; quiet(); ov.remove(); if (done) done(); } });
    await next();
  }

  // Settings > App > Console > Records (admins): counts and the export; the corrections themselves open from a transmission's menu
  function card() {
    const info = el("span", "dim small", "…");
    const a = el("a", "nav", "Export JSONL");
    a.href = "/api/cad/stt/corrections.jsonl";
    a.setAttribute("download", "");
    a.title = "Every corrected clip, #428's format. Private: never into the repo";
    const refOnly = el("a", "nav", "References only");
    refOnly.href = "/api/cad/stt/corrections.jsonl?reference=1";
    refOnly.setAttribute("download", "");
    const keep = el("input");
    keep.type = "checkbox";
    keep.checked = true;
    const keepL = el("label", "inline");
    keepL.append(keep, " Keep corrected clips");
    keepL.title = "A corrected transmission and its audio are never pruned (the training set). Off: they go by their channel's retention";
    let kept = 0;
    const show = (n) => {
      kept = n.kept || 0;
      const doms = Object.entries(n.domains || {}).map(([k, v]) => `${k} ${v.n}`).join(" · ");
      keep.checked = n.keep !== false;
      info.textContent = `${n.n} · ${n.reference} reference${doms ? ` · ${doms}` : ""} · ${n.kept} corrected clips kept`;
    };
    keep.addEventListener("change", async () => {
      // off: the next prune deletes the corrected clips past their retention, for good. On needs no asking
      if (!keep.checked && !(await UI.confirm(`Stop keeping ${kept} corrected clip${kept === 1 ? "" : "s"}?`,
                                              { ok: "Stop keeping" }))) {
        keep.checked = true;
        return;
      }
      try {
        const out = await UI.busy(api("POST", "/api/cad/settings/stt_corrections",
                                      { action: "set", key: "keep", value: keep.checked, operator: operator() }), keep);
        show(out.stt_corrections);
      } catch (ex) {
        keep.checked = !keep.checked;
        UI.toast(`Can't save: ${ex.message}`, "err");
      }
    });
    const row = el("div", "row");
    const work = el("button", "mini", "Work through");
    work.type = "button";
    work.addEventListener("click", () => queue(() => api("GET", "/api/cad/stt/corrections").then(show).catch(() => {})));
    row.append(info, el("span", "spacer"), keepL, work, a, refOnly);
    const box = sCard(sCardHead("Transcript corrections"), row);
    box.id = "s-stt-fix";
    api("GET", "/api/cad/stt/corrections").then(show).catch(() => { info.textContent = "—"; });
    return box;
  }

  return { open, queue, card, refit };
})();
