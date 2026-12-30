// The phone pre-alert (sizeup/prealert.py): Tapout heard the PCFD headquarters phone ring, a
// possible incoming call. The server's state carries "prealert": {open, items, tapout, expire_s}
// (null where there is none: [prealert] off, or a station forwarding to a hub).
//
//   PreAlert.column(list, health, pa, deps)  the console: the open ones at the top of the 60 Control column,
//                                            Tapout's health in its header; the wall board (/monitor): above the
//                                            60 Control feed, no Dismiss; deps: {api, operator, time, readonly}
//   PreAlert.badge(node, pa)                 the header (console and board): "Phone ringing 0:42"
//   PreAlert.notify(pa)                      a toast and the chime per new ring (radio.js alert settings), and once more
//                                            when the first press joins a ring already heard
//   PreAlert.title(p)                        what a pre-alert is called: the card, the header, the toast with the chime,
//                                            its row on the Intel page and its page all say this
//   PreAlert.ticking(node, at)               an age that ticks (incoming.js's too)
//   PreAlert.words(li, "phone/12", readonly, ...) a card's words as the link to its page (prealert-info.js; incoming.js's too)
//
// The ages tick here (each node from ticking(), [data-pa-at]), on the server's clock.
"use strict";

window.PreAlert = (() => {
  const st = { skew: 0, seen: null, pressed: null, busy: new Set() };

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }
  function age(at) {
    const s = Math.max(0, Math.floor(Date.now() / 1000 + st.skew - at));
    const m = Math.floor(s / 60);
    return `${m}:${String(s % 60).padStart(2, "0")}`;
  }
  // the ages on the page: only the nodes made here (and by incoming.js), not a search of the whole page every second;
  // a node taken off the page is let go at the next tick
  const ages = new Set();
  function ticking(node, at) {
    node.dataset.paAt = String(at);
    node.textContent = age(at);
    ages.add(node);
    return node;
  }
  function clock(pa) {
    if (pa && typeof pa.time === "number") st.skew = pa.time - Date.now() / 1000;
  }
  setInterval(() => {
    for (const n of ages) {
      if (n.isConnected) n.textContent = age(Number(n.dataset.paAt));
      else ages.delete(n);
    }
  }, 1000);

  const open = (pa) => (pa && pa.open) || [];

  // a card's words: the link to the pre-alert's own page (/cad#prealert/<path>), kept on the Intel page after the card
  // is gone. A click anywhere on the card but its buttons follows it; the wall board's opens the console in its own tab
  // The link is inside the words' box, never the box: the card's own children stay its words, its age and its buttons
  function words(li, path, readonly, ...nodes) {
    const box = el("span", "pa-what"), a = el("a", "pa-open");
    a.href = `${readonly ? "/cad" : ""}#prealert/${path}`;
    if (readonly) { a.target = "_blank"; a.rel = "noopener"; }
    li.classList.add("pa-link");
    li.addEventListener("click", (ev) => { if (!ev.target.closest("a, button")) a.click(); });
    a.append(...nodes);
    box.append(a);
    return box;
  }

  function column(list, health, pa, deps) {
    clock(pa);
    if (health) {
      health.hidden = !pa;
      if (pa) {
        const t = pa.tapout || {};
        health.className = `tapout ${t.state || "unknown"}`;
        health.textContent = `Tapout: ${t.word || "no heartbeat yet"}`;
        health.title = [`Phone pre-alert: ${pa.source}, read from ntfy`, t.detail].filter(Boolean).join("\n");
      }
    }
    const items = open(pa);
    list.hidden = !items.length;
    const sig = JSON.stringify(items.map((p) => [p.id, p.test, st.busy.has(p.id), ...(p.page ? [p.page] : [])]));
    if (list._sig === sig) return;
    list._sig = sig;
    list.replaceChildren(...items.map((p) => row(p, deps)));
  }

  // p.page: the app's incoming-page button is on it (sizeup/incoming.py): {by, at, rang, cancelled, said?}
  const pressed = (p) => p.page && !p.page.cancelled;
  // (a row the button made says so in its source, also when the feature has been switched off since)
  // p: {source, test?, page?}; page.type: the call's type as its sender chose it. A press that stands names the call;
  // withdrawn, the ring's own words again
  function title(p) {
    if (p.test) return "Test ring";
    if (!pressed(p)) return p.source === "Incoming page" ? p.source : "Phone ringing";
    return p.page.type ? `Incoming call: ${p.page.type}` : "Incoming call";
  }
  // what happened, under the title of one with a press on it
  const how = (p) => (p.page.rang ? "Phone ringing + incoming page" : "Incoming page");

  function row(p, deps) {
    const li = el("li", "pa" + (p.test ? " test" : ""));
    li.dataset.key = String(p.id);
    li.title = [p.title, p.message, /^hub:/.test(p.ntfy_id) ? "Sent to the hub by Tapout" : `ntfy ${p.ntfy_id}`].filter(Boolean).join("\n");
    if (window.Icon) li.append(Icon("bell"));
    const src = !pressed(p) ? p.source : `${how(p)} · ${p.page.by}`;
    const said = pressed(p) && p.page.said ? [el("span", "pa-said", p.page.said)] : [];    // the sender's own words
    const text = words(li, `phone/${p.id}`, deps.readonly, el("b", "pa-t", title(p)),
                       el("span", "pa-src", `${src} · ${deps.time(p.at)}`), ...said);
    li.append(text, ticking(el("span", "pa-age"), p.at));
    if (deps.readonly) return li;
    // the × as on the other pre-alert cards (icons.js Icon.button: named, its hover says what it does)
    const DIS = "not a call, off the list (logged)";
    const b = window.Icon ? Icon.button("x", "Dismiss", DIS, "pa-dismiss") : el("button", "mini pa-dismiss", "Dismiss");
    b.type = "button";
    if (!window.Icon) b.title = DIS;
    if (st.busy.has(p.id)) b.replaceChildren("…");
    b.disabled = st.busy.has(p.id);
    b.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      st.busy.add(p.id);
      b.disabled = true;
      try {
        await deps.api("POST", `/api/cad/prealert/${p.id}/dismiss`, { operator: deps.operator() });
      } catch (err) {
        UI.toast(`Dismiss failed: ${err.message}`, "err");
      } finally {
        st.busy.delete(p.id);
      }
    });
    li.append(b);
    return li;
  }

  function badge(node, pa) {
    if (!node) return;
    clock(pa);
    const items = open(pa).filter((p) => !p.test);
    node.hidden = !items.length;
    const sig = JSON.stringify(items.map((p) => p.page ? [p.id, p.page] : p.id));
    if (node._sig === sig) return;
    node._sig = sig;
    if (!items.length) { node.replaceChildren(); return; }
    const first = items[items.length - 1];                 // the oldest open one
    const word = items.every((p) => title(p) === title(first)) ? title(first) : "Pre-alert";
    node.replaceChildren(el("b", "", items.length > 1 ? `${word} ×${items.length}` : word), " ",
                         ticking(el("span", "pa-age"), first.at));
    node.title = `${first.source}: ${first.message || first.title}`;
  }

  // Once per pre-alert, and once more when the first press joins a ring already heard. Never for another type, a second
  // press, a withdrawal or the same state again; what is there at the first state (a page reload) is silent
  function notify(pa) {
    const items = open(pa);
    const first = st.seen === null;
    if (first) { st.seen = new Set(); st.pressed = new Set(); }
    for (const p of items) {
      const fresh = !st.seen.has(p.id);
      const joins = !fresh && !st.pressed.has(p.id) && pressed(p) && p.page.rang;
      st.seen.add(p.id);
      if (p.page) st.pressed.add(p.id);
      if ((fresh || joins) && !first && !p.test && window.Radio && Radio.prealert) {
        Radio.prealert(title(p), `${pressed(p) && !p.page.rang ? p.page.by : p.source}: possible incoming call`);
      }
    }
    if (st.seen.size > 200) {
      st.seen = new Set(items.map((p) => p.id));
      st.pressed = new Set(items.filter((p) => p.page).map((p) => p.id));
    }
  }

  return { column, badge, notify, ticking, words, title, how };
})();
