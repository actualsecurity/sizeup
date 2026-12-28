// Airport pre-alerts (sizeup/cad/airport_alerts.py, #233): something heard on HPN ATC (sizeup/atc.py), or seen in an
// aircraft's own data (#235), that could become a PCFD response. The server's state carries "airport_alerts":
// {open, items, expire_s}. One card per open pre-alert at the top of the 60 Control column (the wall board:
// above the feed, nothing to press):
//
//   title      "HPN ATC: possible brush fire reported off runway 16 departure", the confidence (high / medium / low)
//   heard      each transmission ("context": heard just before the one that matched), with ▶ for its audio
//   aircraft   the callsign, type, distance and phase from the Aircraft layer (or "heard, not on ADS-B"); on ADS-B, a
//              click follows it on the map (aircraft.js AircraftLayer.follow). Every aircraft an open card names is
//              ringed on the map in its colour (AircraftLayer.alerts), wider while the card is hovered or focused
//   location   the words heard, and the approximate point's reason (always marked approximate) or "not placed"
//   Accept     a new PENDING event (never a dispatch: a person dispatches from it); an alert level's own queued event
//              when it has one (#369: Alert 2 / 3); Dismiss: nothing to it
//   Acknowledge  an HPN Alert 1 (#369: a standby, never an incident): seen, no event; it stays open
//
//   details    (#235, an aircraft emergency on ADS-B) what is known: aircraft, operator, emergency, altitude,
//              position, phase, source, time; and its emergency alarm's state (open / acknowledged by): one event,
//              shown once; DRILL in drill mode
//
//   More info  a link to the pre-alert's own page (/cad#prealert/airport/<id>, prealert-info.js): the transmissions and
//              their audio, the place, site history, the outcome; every viewer (not the wall board: deps.more)
//
//   AirportAlerts.column(list, state, deps)   deps: {api, operator, time, readonly, more, select(id), alarms: the state's}
//   AirportAlerts.notify(state)               a toast (and the chime) per new pre-alert (radio.js's prealert setting)
"use strict";

window.AirportAlerts = (() => {
  const st = { seen: null, busy: new Set(), audio: null, playing: "", hovered: null };

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }
  const open = (s) => (s && s.open) || [];

  function play(id, b) {
    if (st.audio) st.audio.pause();
    if (st.playing === id) { st.playing = ""; b.textContent = "▶"; return; }
    st.audio = new Audio(`/api/audio/${encodeURIComponent(id)}.wav`);
    st.playing = id;
    b.textContent = "■";
    const done = () => { st.playing = ""; b.textContent = "▶"; };
    st.audio.addEventListener("ended", done);
    st.audio.play().catch((e) => { done(); UI.toast(`Can't play: ${e.message}`, "alert"); });
  }

  // now (unix s): an aircraft found for a 60 Control alert (#1463: x.found) whose fix is older than LOST_S is shown as
  // lost, "last fix 3 min", never its old distance, altitude and speed as live
  const LOST_S = 60;
  function aircraftLine(x, now) {
    const parts = [x.callsign || x.spoken || "aircraft"];
    if (x.type || x.model) parts[0] += ` (${x.type || x.model})`;
    const how = x.found === "pick" ? "picked" : x.status || "";
    if (x.found && x.landed_at) return [...parts, "landed", how].filter(Boolean).join(" · ");
    if (x.found && now && x.pos_at && now - x.pos_at > LOST_S) {
      return [...parts, `last fix ${Math.floor((now - x.pos_at) / 60)} min`, how].filter(Boolean).join(" · ");
    }
    if (x.dist !== undefined && x.dist !== null) parts.push(`${x.dist} NM`);
    if (typeof x.alt === "number") parts.push(`${x.alt.toLocaleString()} ft`);
    if (x.found && typeof x.gs === "number") parts.push(`${Math.round(x.gs)} kt`);
    if (x.phase) parts.push((x.phase === "near" ? "near HPN" : x.phase) + (x.rwy ? ` ${x.rwy}` : ""));
    parts.push(x.found ? how : x.hex ? `ADS-B match ${Math.round((x.match || 0) * 100)}%` : "heard, not on ADS-B");
    if (x.adsb) parts.push(x.adsb);
    return parts.join(" · ");
  }

  const MATCH_TIP = "ADS-B match: how sure the callsign heard is this aircraft (not the alert's confidence)";
  const FOUND_TIP = { tail: "Its tail or callsign was heard", type: "The only arriving aircraft of the type heard",
                      fits: "The only arriving aircraft that fits the runway or distance heard", pick: "Picked by a person",
                      tower: "Heard on HPN tower" };

  // x with where the Aircraft layer has it now (the maps' own feed: a position never rebuilds the card)
  function whereNow(x) {
    const a = !x.down_at && !x.gone_at && window.AircraftLayer && AircraftLayer.now && AircraftLayer.now(x.hex);
    if (!a) return x;
    const out = { ...x };
    for (const k of ["lat", "lon", "alt", "gs", "dist", "phase", "rwy", "pos_at"]) if (a[k] !== undefined && a[k] !== null) out[k] = a[k];
    return out;
  }

  // one timer for every found aircraft's line on the page: its words redrawn in place; it stops when none is left
  const lines = new Set();
  let ticking = 0;
  function tickLines() {
    for (const l of lines) {
      if (!l.node.isConnected) { lines.delete(l); continue; }
      const v = l.text();
      if (l.node.textContent !== v) l.node.textContent = v;
    }
    if (!lines.size) { clearInterval(ticking); ticking = 0; }
  }

  function keepFresh(node, text) {
    lines.add({ node, text });
    if (!ticking) { ticking = setInterval(tickLines, 2000); if (ticking && ticking.unref) ticking.unref(); }
  }

  // a candidate as it is now: where it is, or that it landed or is gone
  function candidateText(c, now) {
    const d = window.AircraftLayer && AircraftLayer.data && AircraftLayer.data();
    const fresh = !!(d && now && now - d.fetched < LOST_S);
    const x = whereNow(c);
    const head = [c.callsign, c.type];
    if (c.landed_at || x.phase === "ground" || x.alt === "ground") return [...head, "landed"].filter(Boolean).join(" · ");
    if (fresh && !(d.aircraft || []).some((a) => a.hex === c.hex)) return [...head, "gone"].filter(Boolean).join(" · ");
    return [...head, x.dist !== undefined && x.dist !== null ? `${x.dist} NM` : "",
            typeof x.alt === "number" ? `${x.alt.toLocaleString()} ft` : ""].filter(Boolean).join(" · ");
  }

  function liveLine(x, deps) {
    const text = () => aircraftLine(whereNow(x), deps.now && deps.now());
    const n = acftLine(x, text());
    n.title = `${FOUND_TIP[x.found] || ""}\nClick: follow it on the map`;
    if (deps.now && typeof setInterval === "function") {
      keepFresh(n, text);
    }
    return n;
  }

  // "Not this one": the found aircraft is wrong; it is not taken again
  function reject(a, x, deps) {
    const b = el("button", "mini quiet aa-reject", "Not this one");
    b.type = "button";
    b.title = "Wrong aircraft: off the map, not taken again";
    b.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      b.disabled = true;
      try { await deps.api("POST", `/api/cad/airport-alert/${a.id}/aircraft`, { hex: x.hex, reject: true, operator: deps.operator() }); }
      catch (err) { b.disabled = false; UI.toast(`Not saved: ${err.message}`, "err"); }
    });
    return b;
  }

  // two or more fit and none is chosen: each to pick (a dispatcher), never a guess
  function candidates(a, deps) {
    const d = a.data || {};
    const list = (d.aircraft || []).some((x) => x && x.hex) ? [] : d.candidates || [];
    if (!list.length) return null;
    const box = el("div", "aa-cands");
    box.append(el("div", "aa-acft", `Which aircraft? ${list.length} ${list.length === 1 ? "fits" : "fit"}`));
    for (const c of list) {
      const words = () => candidateText(c, deps.now && deps.now());
      const text = words();
      const live = (n) => { if (deps.now && typeof setInterval === "function") keepFresh(n, words); return n; };
      if (deps.readonly) { box.append(live(el("div", "aa-acft", text))); continue; }
      const b = el("button", "mini aa-pick", text);
      b.type = "button";
      b.dataset.pick = c.hex;
      b.title = "This is the aircraft";
      b.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        b.disabled = true;
        try { await deps.api("POST", `/api/cad/airport-alert/${a.id}/aircraft`, { hex: c.hex, operator: deps.operator() }); }
        catch (err) { b.disabled = false; UI.toast(`Pick failed: ${err.message}`, "err"); }
      });
      box.append(live(b));
    }
    return box;
  }
  // the aircraft line: on ADS-B (a hex), a button that follows it on the map
  function acftLine(x, text, tag) {
    if (!x.hex || !window.AircraftLayer || !AircraftLayer.follow) return el(tag || "div", tag ? "" : "aa-acft", text);
    const b = el("button", "aa-acft aa-follow", text);
    b.type = "button";
    b.dataset.hex = x.hex;
    b.title = `${MATCH_TIP}\nClick: follow it on the map`;
    b.addEventListener("click", (ev) => { ev.stopPropagation(); AircraftLayer.follow(x.hex); b.blur(); });   // (focus off: the ring follows the pointer)
    return b;
  }

  // The confidence chip's hover: what made it (the words each rule matched) and the confidence the push said.
  function why(a, d) {
    const said = [...new Set((d.snippets || []).flatMap((s) => s.hits || []))];
    const out = [`Alert confidence ${Math.round(a.confidence * 100)}%`];
    if (said.length) out.push(`matched: ${said.join(", ")}`);
    for (const x of d.aircraft || []) if (x.adsb) out.push(x.adsb);
    if (d.pushed !== undefined && d.pushed !== null && Math.round(d.pushed * 100) !== Math.round(a.confidence * 100)) {
      out.push(`pushed at ${Math.round(d.pushed * 100)}%`);
    }
    return out.join("\n");
  }

  function alarmWord(d, alarms) {
    if (!d.alarm_id || !alarms) return "";
    if ((alarms.open || []).some((x) => x.id === d.alarm_id)) return "Alarm open · ack on the alarm";
    const done = (alarms.recent || []).find((x) => x.id === d.alarm_id);
    return done && done.ack_by ? `Alarm acknowledged by ${done.ack_by}` : "Alarm acknowledged";
  }

  // the pre-alert's own page (prealert-info.js): every viewer may open it
  function moreInfo(a) {
    const m = el("a", "nav mini quiet aa-more", "More info");
    m.href = window.PrealertInfo ? PrealertInfo.href("airport", a.id) : `#prealert/airport/${a.id}`;
    m.title = "Its page: the transmissions and their audio, the place, site history, the outcome";
    m.addEventListener("click", (ev) => ev.stopPropagation());
    return m;
  }

  function card(a, deps) {
    const d = a.data || {};
    const li = el("li", `aa aa-${a.level}` + (d.drill ? " aa-drill" : ""));
    li.dataset.key = String(a.id);
    const hexes = (d.aircraft || []).map((x) => x && x.hex).filter(Boolean);
    if (hexes.length && window.AircraftLayer && AircraftLayer.hover) {     // its aircraft ringed wider on the map
      li.dataset.hex = hexes.join(" ");
      // ringed wider while the pointer is on it or it has the focus; let go when it is redrawn (column)
      const h = { inside: false, focus: false };
      const set = () => { st.hovered = h.inside || h.focus ? li : null; AircraftLayer.hover(st.hovered ? hexes : []); };
      li.addEventListener("mouseenter", () => { h.inside = true; set(); });
      li.addEventListener("mouseleave", () => { h.inside = false; set(); });
      li.addEventListener("focusin", () => { h.focus = true; set(); });
      li.addEventListener("focusout", (e) => { if (!li.contains(e.relatedTarget)) { h.focus = false; set(); } });
    }
    const head = el("div", "aa-head");
    if (window.Icon) head.append(Icon("aircraft"));
    const conf = el("span", `aa-conf ${a.level}`, a.source === "adsb" ? "ADS-B" : `${a.level} ${Math.round(a.confidence * 100)}%`);
    if (a.source !== "adsb") conf.title = why(a, d);
    head.append(el("b", "aa-title", (d.drill ? "DRILL · " : "") + a.title), conf);
    li.append(head);
    const aw = alarmWord(d, deps.alarms);
    if (aw) li.append(el("div", "aa-alarm", aw));
    if ((d.lines || []).length) {
      const dl = el("dl", "aa-lines");
      const first = (d.aircraft || [])[0];
      for (const [k, v] of d.lines) {
        const dd = el("dd");
        dd.append(k === "Aircraft" && first ? acftLine(first, v, "span") : v);
        dl.append(el("dt", "", k), dd);
      }
      li.append(dl);
    }
    li.append(el("div", "aa-src", `${a.source_name}${a.channel ? ` · ${typeof chName === "function" ? chName({ channel: a.channel, system: "airband" }) : a.channel}` : ""} · ${deps.time(a.at)}`
                 + (a.count > 1 ? ` · ${a.count} tx` : "")));
    const heard = el("ol", "aa-heard");
    for (const s of d.snippets || []) {
      const r = el("li", s.context ? "aa-snip ctx" : "aa-snip");
      if (s.id) {
        const b = el("button", "mini play", st.playing === s.id ? "■" : "▶");
        b.type = "button";
        b.title = "Play this transmission (while its audio is kept)";
        b.addEventListener("click", (ev) => { ev.stopPropagation(); play(s.id, b); });
        r.append(b);
      }
      r.append(el("span", "aa-t", deps.time(s.at)), el("q", "aa-q", s.text));
      heard.append(r);
    }
    if (heard.children.length) li.append(heard);
    const named = (d.lines || []).some(([k]) => k === "Aircraft");
    for (const x of d.aircraft || []) {
      if (x.found) { li.append(liveLine(x, deps)); if (!deps.readonly && x.hex) li.append(reject(a, x, deps)); continue; }
      if (named || (d.lines || []).length) continue;
      const n = acftLine(x, aircraftLine(x));             // on ADS-B: a button that follows it on the map
      if (x.hex && !n.title) n.title = MATCH_TIP;
      li.append(n);
    }
    const which = candidates(a, deps);
    if (which) li.append(which);
    const loc = d.location;
    if (loc && loc.basis) {
      const placed = loc.lat !== undefined && loc.lat !== null;
      const n = el("div", "aa-loc" + (placed ? " approx" : ""), (placed ? "Approximate: " : "Location: ") + loc.basis);
      n.title = placed ? `About ${loc.lat}, ${loc.lon} within ${loc.radius_m} m: from the words, not a fix` : "Not placed on the map";
      li.append(n);
    } else if ((d.phrases || []).length) {
      li.append(el("div", "aa-loc", "Heard: " + d.phrases.join("; ")));
    }
    if (deps.readonly) {
      if (deps.more) { const r = el("div", "aa-btns"); r.append(moreInfo(a)); li.append(r); }
      return li;
    }
    const row = el("div", "aa-btns");
    if (deps.more) row.append(moreInfo(a));
    const busy = st.busy.has(a.id);
    const lvl = Number((d.alert_level || {}).level || 0);
    const standby = lvl === 1 && !a.incident_id;          // an Alert 1: a standby, never an event (#369)
    const acc = el("button", standby ? "mini" : "mini primary", busy ? "…" : standby ? "Acknowledge" : "Accept");
    acc.type = "button";
    acc.title = standby ? "Seen: Alert 1 is a standby, no event is made"
      : a.incident_id ? "Take its queued event (nothing is dispatched)"
      : "Make a pending event from it (nothing is dispatched)";
    if (standby && d.acknowledged) {
      row.append(el("span", "aa-ack", `Acknowledged${d.acknowledged.by ? ` · ${d.acknowledged.by}` : ""}`));
      acc.hidden = true;
    }
    // Dismiss: the × as on the radio pre-alert cards (icons.js Icon.button: named, its hover says what it does)
    const DIS = "nothing to it, off the list (logged)";
    const dis = window.Icon ? Icon.button("x", "Dismiss", DIS, "pa-dismiss") : el("button", "mini pa-dismiss", "Dismiss");
    dis.type = "button";
    if (!window.Icon) dis.title = DIS;
    if (busy) dis.replaceChildren("…");
    acc.disabled = dis.disabled = busy;
    const act = (what) => async (ev) => {
      ev.stopPropagation();
      st.busy.add(a.id);
      acc.disabled = dis.disabled = true;
      try {
        const r = await deps.api("POST", `/api/cad/airport-alert/${a.id}/${what}`, { operator: deps.operator() });
        if (what === "accept" && r && r.acknowledged) UI.toast("Acknowledged · standby", "ok");
        else if (what === "accept" && r && r.incident) {
          UI.toast(`Event ${r.incident.number || r.incident.id} pending · not dispatched`, "ok");
          if (deps.select) deps.select(r.incident.id);
        }
      } catch (err) {
        UI.toast(`${what === "accept" ? (standby ? "Acknowledge" : "Accept") : "Dismiss"} failed: ${err.message}`, "err");
      } finally {
        st.busy.delete(a.id);
      }
    };
    acc.addEventListener("click", act("accept"));
    dis.addEventListener("click", act("dismiss"));
    const acts = el("span", "aa-acts");             // (they wrap together, under More info, in a narrow column)
    acts.append(acc, dis);
    row.append(acts);
    li.append(row);
    return li;
  }

  function column(list, s, deps) {
    if (!list) return;
    const items = open(s);
    // ringed on the map while it, or its event, is open (#1463)
    if (window.AircraftLayer && AircraftLayer.alerts) AircraftLayer.alerts([...items, ...((s && s.events) || [])]);
    list.hidden = !items.length;
    const sig = JSON.stringify(items.map((a) => [a.id, a.title, a.count, a.confidence, st.busy.has(a.id), st.playing,
                                                 (a.data || {}).lines, alarmWord(a.data || {}, deps.alarms),
                                                 a.incident_id, (a.data || {}).acknowledged,
                                                 ((a.data || {}).aircraft || []).filter((x) => x.found), (a.data || {}).candidates]));
    if (list._sig === sig) return;
    list._sig = sig;
    if (st.hovered && window.AircraftLayer && AircraftLayer.hover) AircraftLayer.hover([]);   // the hovered card is redrawn
    st.hovered = null;
    list.replaceChildren(...items.map((a) => card(a, deps)));
  }

  // an event's own page: its alert's aircraft, the card's line, and which one when two fit (#1463)
  function event(box, s, inc, deps) {
    if (!box) return;
    const items = inc ? [...open(s), ...((s && s.events) || [])].filter((a) => a.event_id === inc.id && (a.data || {}).alert_level) : [];
    const sig = JSON.stringify([inc && inc.id, deps.readonly, items.map((a) => [a.id, a.data.aircraft, a.data.candidates])]);
    if (box._sig === sig) return;
    box._sig = sig;
    const kids = [];
    for (const a of items) {
      for (const x of a.data.aircraft || []) {
        if (!x || !x.hex) continue;
        kids.push(liveLine(x, deps));
        if (x.found && !deps.readonly) kids.push(reject(a, x, deps));
      }
      const which = candidates(a, deps);
      if (which) kids.push(which);
    }
    box.hidden = !kids.length;
    box.replaceChildren(...kids);
  }

  function notify(s) {
    const items = open(s);
    const first = st.seen === null;
    if (first) st.seen = new Set();
    for (const a of items) {
      if (st.seen.has(a.id)) continue;
      st.seen.add(a.id);
      if (!first && window.Radio && Radio.prealert) Radio.prealert(a.title, "Airport pre-alert · not dispatched · Accept or Dismiss");
    }
    if (st.seen.size > 200) st.seen = new Set(items.map((a) => a.id));
  }

  return { column, event, notify };
})();
