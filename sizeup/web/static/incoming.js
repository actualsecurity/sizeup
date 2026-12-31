// Incident sources (#297, sizeup/cad/sources.py). The state push carries "sources": {tiers, acting, feeds, incoming}.
//
//   Incoming.pill(node, s)          the header: the primary feed's health and the acting primary when it isn't it
//                                   ("County feed · backing off · Paging primary"); hidden with no feed
//   Incoming.column(list, s, deps)  "Possible incoming" at the top of the 60 Control column (the board: above its feed):
//                                   radio pre-alerts. Never an incident. A card opens
//                                   its page (/cad#prealert/radio/<id>). Below them, s.tests: test pages, quiet
//   Incoming.notify(s)              the pre-alert chime per new notice (radio.js alert settings)
//   Incoming.facts(node, inc, deps) the incident view: its feed event, jurisdiction and run numbers (inc.feed), and
//                                   "Use <feed>'s type / location" where a person set it and the feed says otherwise
"use strict";

window.Incoming = (() => {
  const st = { seen: null };

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }
  const word = (s) => String(s || "").replace(/_/g, " ");
  const ago = (s) => (s < 90 ? `${s} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${Math.round(s / 3600)} h`) + " ago";

  function pill(node, s) {
    if (!node) return;
    const tiers = (s && s.tiers) || [];
    const first = tiers[0];
    node.hidden = !s || !s.feeds || !first;
    if (node.hidden) return;
    const acting = tiers.find((t) => t.acting);
    const bad = !first.acting;
    const text = [first.label, word(first.state), bad ? (acting ? `${acting.label} primary` : "no source") : ""].filter(Boolean).join(" · ");
    if (node.textContent !== text) node.textContent = text;
    node.className = `pill ${bad ? "err" : "ok"}`;
    node.title = tiers.map((t) => `${t.rank >= 1000 ? "backup" : `tier ${t.rank}`}: ${t.label} · ${word(t.state)}`
      + (t.reason ? ` (${t.reason})` : "") + (t.acting ? " · primary" : "")
      + (t.rank < 1000 && t.ok_s != null ? ` · last ok ${ago(t.ok_s)}` : "")).join("\n");
  }

  function column(list, s, deps) {
    if (!list) return;
    const items = (s && s.incoming) || [];
    const tests = (s && s.tests) || [];
    list.hidden = !items.length && !tests.length;
    const sig = JSON.stringify([...items, ...tests].map((x) => [x.id, x.text, x.until, x.page]));
    if (list._sig === sig) return;
    list._sig = sig;
    list.replaceChildren(...items.map((x) => {
      const li = el("li", "pa");
      li.dataset.key = x.id;
      li.title = `${x.source}: ${x.text}`;
      if (window.Icon) li.append(Icon("bell"));
      // the link to its page (prealert.js): the notice's own number, after the state's "r"
      const said = [el("b", "pa-t", "Possible incoming"), el("span", "pa-src", `${x.source} · ${deps.time(x.at)} · ${x.text}`)];
      let what;
      if (window.PreAlert) what = PreAlert.words(li, `radio/${x.id.slice(1)}`, deps.readonly, ...said);
      else { what = el("span", "pa-what"); what.append(...said); }
      const age = el("span", "pa-age");
      if (window.PreAlert) PreAlert.ticking(age, x.at);          // prealert.js ticks it
      li.append(what, age);
      return li;
    }), ...tests.map((x) => testNotice(x, deps)));
  }

  // a page that was only a test (sizeup/cad/testnotice.py): quiet, no sound, gone by itself after 30 minutes
  function testNotice(x, deps) {
    const li = el("li", "pa test-page");
    li.dataset.key = x.id;
    li.title = x.text;
    const what = el("span", "pa-what");
    what.append(el("b", "pa-t", ["Test page", x.dept, window.fmtTime ? fmtTime(x.at) : deps.time(x.at)].filter(Boolean).join(" · ")),
      el("span", "pa-src", x.text));
    li.append(what);
    if (window.Icon && window.playBtn) {
      const b = Icon.play(el("button", "play"));
      b.type = "button";
      b.title = "Play the page";
      playBtn(b, `/api/audio/${encodeURIComponent(x.page)}.wav`);
      li.append(b);
    }
    return li;
  }

  function notify(s) {
    const items = (s && s.incoming) || [];
    const first = st.seen === null;
    if (first) st.seen = new Set();
    for (const x of items) {
      if (st.seen.has(x.id)) continue;
      st.seen.add(x.id);
      if (!first && window.Radio && Radio.prealert) Radio.prealert("Possible incoming", `${x.source}: ${x.text}`);
    }
    if (st.seen.size > 200) st.seen = new Set(items.map((x) => x.id));
  }

  const flat = (v) => (v && typeof v === "object"
    ? (Array.isArray(v) ? v.join(", ") : Object.entries(v).map(([k, x]) => `${k} ${flat(x)}`).join(", ")) : String(v ?? ""));

  function facts(node, inc, deps) {
    if (!node) return;
    const f = inc && inc.feed;
    node.hidden = !f;
    if (!f) return;
    const text = [`${f.label} ${f.event_id}`, f.jurisdiction ? flat(f.jurisdiction) : "",
      f.run_numbers && Object.keys(f.run_numbers).length ? `Run ${flat(f.run_numbers)}` : ""].filter(Boolean).join(" · ");
    const use = f.use || {};
    const sig = JSON.stringify([inc.id, text, use, deps && deps.readonly]);
    node.title = f.group_units ? Object.entries(f.group_units).map(([g, u]) => `${g}: ${flat(u)}`).join("\n") : "";
    if (node._sig === sig) return;
    node._sig = sig;
    const kids = [el("span", "", text)];
    for (const [field, value] of Object.entries(use)) {
      if (!deps || deps.readonly) break;
      const b = el("button", "mini", `Use ${f.label}'s ${field}`);
      b.type = "button";
      b.title = `${f.label}: ${value}`;
      b.addEventListener("click", async () => {
        b.disabled = true;
        try { await deps.api("POST", `/api/cad/incident/${inc.id}/feed-use`, { field, operator: deps.operator() }); }
        catch (err) { UI.toast(`Failed: ${err.message}`, "err"); b.disabled = false; }
      });
      kids.push(" ", b);
    }
    node.replaceChildren(...kids);
  }

  return { pill, column, notify, facts };
})();
