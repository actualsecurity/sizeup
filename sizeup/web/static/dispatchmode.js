// Dispatch modes (#311, sizeup/cad/automode.py). The state push carries "dispatch_mode": {mode, label, short, modes,
// at, by}; each incident "auto": {tracked, paged_at, steps: [{id, at, kind, source, unit, status, text, event_id, undone,
// undo}], close_pending, release_pending: {id, at, source, units, text}, responding_asks: [{id, unit, text}]}.
//
//   DispatchMode.header(node, st, deps)        the header's switch: 60 Control | PCFD (dispatchers and admins)
//   DispatchMode.pill(node, st)                the wall board's (/monitor) read-only pill: "60 Control dispatching"
//   DispatchMode.eventChip(inc, e, deps)       a Timeline entry an automatic step made: its source, ✕ undoes it
//   DispatchMode.unitChip(inc, a, deps)        a unit on the incident whose status automation set: the same
//   DispatchMode.closeRow(inc, deps)           the queue card's "County in service · close?", "All units back · close?" or
//                                              "Units heard are back · close?"
//                                              (one click), while pending
//   DispatchMode.releaseRow(inc, deps)         "Mutual aid returned: release R40?" (Release, ✕), while pending
//   DispatchMode.askRows(inc, deps)            "E61 responding?" (Responding, ✕), one row a rig asked about
//   DispatchMode.sig(inc, key)                 what to redraw on (the step's undo state)
"use strict";

window.DispatchMode = (() => {
  const TIPS = {
    "60control": "60 Control dispatching: County feed incidents accepted; units, statuses and closing follow the feed and the radio; no dispatch from here",
    pcfd: "PCFD dispatching: County feed incidents queued; dispatch and progress by hand",
  };

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }

  function header(node, st, deps) {
    if (!node) return;
    node.hidden = !st;
    if (!st) return;
    const may = deps.canDo("dispatch");
    const sig = JSON.stringify([st.mode, st.by, st.at, may]);
    if (node._sig === sig) return;
    node._sig = sig;
    const who = st.by ? `\nSet by ${st.by.replace(/\s*<[^<>]*>\s*$/, "")}${st.at ? ` ${deps.time(st.at)}` : ""}` : "";
    node.replaceChildren(...st.modes.map((m) => {
      const b = el("button", "", m.short);
      b.type = "button";
      b.setAttribute("aria-pressed", String(m.mode === st.mode));
      b.disabled = !may && m.mode !== st.mode;
      b.title = TIPS[m.mode] + (m.mode === st.mode ? who : "") + (may ? "" : "\nDispatchers and admins switch it");
      b.addEventListener("click", () => set(m, st, deps));
      return b;
    }));
  }

  function pill(node, st) {
    if (!node) return;
    node.hidden = !st;
    if (!st) return;
    const sig = JSON.stringify([st.mode, st.by, st.at]);
    if (node._sig === sig) return;
    node._sig = sig;
    node.textContent = st.label;
    node.title = TIPS[st.mode] || "";
  }

  async function set(m, st, deps) {
    if (m.mode === st.mode || !deps.canDo("dispatch")) return;
    if (!await deps.confirm(`Switch to ${m.label}?`, { ok: m.short, danger: false })) return;
    try {
      await deps.api("POST", "/api/cad/dispatch-mode", { mode: m.mode, operator: deps.operator() });
      deps.toast(m.label, "ok");
    } catch (err) {
      deps.toast(`Mode not changed: ${err.message}`, "err");
    }
  }

  const steps = (inc) => (inc && inc.auto && inc.auto.steps) || [];
  const FROM = { county: "County feed", radio: "radio", units: "units back" };     // a step's source, on hover

  function chip(inc, s, deps) {
    if (s.ask_close) return askClose(inc, s, deps);
    if (s.ask_release) return askRelease(inc, s, deps);
    const c = el("span", `auto-src ${s.source}${s.undone ? " undone" : ""}`, s.source);
    c.title = `${s.undone ? "Undone: " : "Automatic: "}${s.text} (${FROM[s.source] || s.source}, ${deps.time(s.at)})`;
    if (!s.undo || deps.readonly || !deps.canDo("dispatch")) return c;
    const x = el("button", "mini auto-undo", "✕");
    x.type = "button";
    x.title = `Undo: ${s.text}`;
    x.setAttribute("aria-label", `Undo ${s.text}`);
    x.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      x.disabled = true;
      try {
        await deps.api("POST", `/api/cad/incident/${inc.id}/auto-undo`, { step: s.id, operator: deps.operator() });
        deps.toast(`Undone: ${s.text}`, "ok");
      } catch (err) {
        x.disabled = false;
        deps.toast(`Not undone: ${err.message}`, "err");
      }
    });
    const w = el("span", "auto-step");
    w.append(c, x);
    return w;
  }

  // "County in service: close?" (a unit still on it), "All units back: close?": one click closes it, Complete
  function askClose(inc, s, deps) {
    const c = el("span", `auto-src ${s.source}`, s.source);
    c.title = `${s.text} (${FROM[s.source] || s.source}, ${deps.time(s.at)})`;
    const open = inc.status === "pending" || inc.status === "active";
    if (!open || deps.readonly || !deps.canDo("dispatch")) return c;
    const b = el("button", "mini", "Close");
    b.type = "button";
    b.title = "Close: Complete";
    b.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      b.disabled = true;
      try {
        const ok = window.Notif ? await Notif.confirmClose(inc) : {};       // hydrants held OOS by it: asked first
        if (!ok) { b.disabled = false; return; }
        await deps.api("POST", `/api/cad/incident/${inc.id}/close`, { disposition: "COMPLETE", operator: deps.operator(), ...ok });
        deps.toast("Closed", "ok");
      } catch (err) {
        b.disabled = false;
        deps.toast(`Not closed: ${err.message}`, "err");
      }
    });
    const w = el("span", "auto-step");
    w.append(c, b);
    return w;
  }

  // "Mutual aid returned: release R40?": Release puts those units in service, ✕ drops the question for good
  function askRelease(inc, s, deps) {
    const c = el("span", `auto-src ${s.source}`, s.source);
    c.title = `${s.text} (${deps.time(s.at)})`;
    const p = inc.auto && inc.auto.release_pending;
    if (!p || p.id !== s.id || deps.readonly || !deps.canDo("dispatch")) return c;
    const w = el("span", "auto-step");
    w.append(c, ...[[true, "Release", "mini", p.text], [false, "✕", "mini auto-undo", "Dismiss"]].map(([release, text, cls, tip]) => {
      const b = el("button", cls, text);
      b.type = "button";
      b.title = tip;
      b.setAttribute("aria-label", tip);
      b.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        b.disabled = true;
        try {
          await deps.api("POST", `/api/cad/incident/${inc.id}/ma-return`, { step: s.id, release, operator: deps.operator() });
          deps.toast(release ? `Released ${p.units.join(", ")}` : "Dismissed", "ok");
        } catch (err) {
          b.disabled = false;
          deps.toast(`Not done: ${err.message}`, "err");
        }
      });
      return b;
    }));
    return w;
  }

  function eventChip(inc, e, deps) {
    const s = steps(inc).find((x) => x.event_id === e.id);
    return s ? chip(inc, s, deps) : null;
  }

  // The step that set this unit's current status on the incident (the latest, not undone).
  function unitStep(inc, a) {
    if (a.cleared_at) return null;
    const mine = steps(inc).filter((s) => s.unit === a.name && !s.undone && (s.kind === "status" || s.kind === "assign"));
    const last = mine[mine.length - 1];
    return last && last.status === a.status ? last : null;
  }

  function unitChip(inc, a, deps) {
    const s = unitStep(inc, a);
    const c = s ? chip(inc, s, deps) : null;
    if (!a.unconfirmed) return c;                       // Responding on the sound alone (talking.py)
    const u = el("span", "auto-src unsure", "unconfirmed");
    u.title = "Talked with 60 Control, words not understood. Goes when its words, the county, a person or its location agree";
    const w = el("span", "auto-step");
    w.append(...[c, u].filter(Boolean));
    return w;
  }

  // "E61 responding?": it talked with 60 Control and which call, or whether, is not clear. One tap on the call
  function askRows(inc, deps) {
    return ((inc.auto && inc.auto.responding_asks) || []).map((q) => {
      const row = el("div", "qs warn auto-close");
      row.title = q.text;
      const what = q.scene ? "on scene" : "responding";
      row.append(el("span", "", `${q.unit} ${what}?`));
      if (deps.readonly || !deps.canDo("dispatch")) return row;
      for (const [responding, text, cls, tip] of [[true, q.scene ? "On scene" : "Responding", "mini", `${q.unit} ${what} at this call`
        .replace("responding at", "responding to")], [false, "✕", "mini auto-undo", `Dismiss: ${q.unit} ${what}?`]]) {
        const b = el("button", cls, text);
        b.type = "button";
        b.title = tip;
        b.setAttribute("aria-label", tip);
        b.addEventListener("click", async (ev) => {
          ev.stopPropagation();
          b.disabled = true;
          try {
            await deps.api("POST", `/api/cad/incident/${inc.id}/radio-responding`, { step: q.id, responding, operator: deps.operator() });
            deps.toast(responding ? `${q.unit} ${what}` : "Dismissed", "ok");
          } catch (err) {
            b.disabled = false;
            deps.toast(`Not done: ${err.message}`, "err");
          }
        });
        row.append(b);
      }
      return row;
    });
  }

  function sig(inc, key) {
    const s = typeof key === "number" ? steps(inc).find((x) => x.event_id === key) : unitStep(inc, key);
    const p = s && s.ask_release && inc.auto.release_pending;
    const u = typeof key !== "number" && key.unconfirmed ? "?" : "";
    return s ? `${s.id}${s.undone ? "u" : ""}${inc.status}${p ? p.units.join() : ""}${u}` : u;
  }

  // The queue card (console and wall board): "County in service · close?" with one click, while one is pending
  function closeRow(inc, deps) {
    const s = inc.auto && inc.auto.close_pending;
    if (!s) return null;
    const row = el("div", "qs warn auto-close");
    row.append(el("span", "", s.source === "units" ? `${s.text.startsWith("Units heard") ? "Units heard are back" : "All units back"} · close?` : "County in service · close?"));
    row.title = s.text;
    const w = askClose(inc, s, deps);
    const btn = w.querySelector && w.querySelector("button");
    if (btn) row.append(btn);
    return row;
  }

  // The queue card: the same question, while pending
  function releaseRow(inc, deps) {
    const p = inc.auto && inc.auto.release_pending;
    if (!p) return null;
    const row = el("div", "qs warn auto-close");
    row.append(el("span", "", p.text));
    const w = askRelease(inc, p, deps);
    if (w.querySelectorAll) row.append(...w.querySelectorAll("button"));
    return row;
  }

  return { header, pill, eventChip, unitChip, sig, closeRow, releaseRow, askRows };
})();
