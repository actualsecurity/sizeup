// Settings > Radios, the station's receivers (moved here from the old monitor page, user 2026-10-08:
// the console is where things are done, the monitor only shows): each receiver's state, the SDR
// switch (one dongle hears one thing at a time), the incident the station opened from the last page
// (closed by hand here), the Channels table (FG1, FG2, South 2, then every talkgroup): Record, Main (up
// front in Radio, attached to that incident), Transcribe and the speech-to-text Engine (Local =
// whisper on the station, AWS = Amazon Transcribe from the hub, Both = compare; sizeup/channels.py),
// with whether the station applied them and what AWS cost this month; the AWS custom vocabulary;
// re-running speech-to-text on every recording, and the disk. The ADS-B dongle (#235) shows as "ADS-B receiver
// (reserved)" with its decoder's state: never a radio; an admin names or releases it (with a confirm). All from the monitor state (/api/state,
// polled every 2 s while this section is open) and /api/cad/stt (the vocabulary);
// every switch is a POST the server allows admins only (sizeup/cad/api.py WRITES): for anyone else the
// controls are locked here too (cad.js roLock). Closing the paged incident is a dispatcher's.
// The reception test (#410, #436, POST /api/reception): one dongle lent to a P25 system (the county's site, or a side
// of another system) for a while; its numbers, a verdict, the calls it captured to listen to, and the past tests with
// their antenna notes. Settings > Radios > Receivers only: never another tab, never the station's own page. Its state
// is GET /api/reception, admins only (never in /api/state), fetched only while that card is shown. On the hub it is the station's
// (the hub sends the POST on, and fetches a sample as it is played). A dongle lent to a test is marked on its row
// above and its job buttons are locked; a fire dongle can't be picked at all.
//
//   RadioControls.mount(box, { reception, tab })   when Settings > Radios opens (settings.js: the reception test
//                                                   card, Receivers only); the station's page mounts it without
"use strict";

window.RadioControls = (() => {
  const POLL_MS = 2000;
  const PENDING_MS = 8000;
  const GROUP_ORDER = ["Fire/EMS", "County Police", "DOT", "Hospital", "Operations", "Interop/Events", "OEM", ""];
  const GROUP_COLORS = { "Fire/EMS": "#ff7a59", "County Police": "#6aa8ff", "DOT": "#e8d84a", "Hospital": "#f27ad1",
                         "Operations": "#7ee07e", "Interop/Events": "#B8C0CA", "OEM": "#ffcf7a", "": "#9AA3AD" };
  const RADIO_STATE = { ok: "", off: "off", absent: "absent", down: "down", starting: "starting", ambiguous: "serial shared" };
  const st = { box: null, state: null, timer: 0, pending: new Map(), cpending: new Map(), fmMain: {}, error: "", sdrBusy: false, sdrError: "",
               adsbBusy: false, adsbError: "",
               rerunBusy: false, rerunMsg: "", confirm: null, confirmTimer: 0, closing: null, closeTimer: 0, n: {},
               stt: null, sttTimer: 0, vocabMsg: "", vocabBusy: false, vocabDirty: false,
               names: null, shorts: {}, namesRev: null, namesBusy: false, renaming: "", namePending: new Map(), shortPending: new Map(),
               services: null, servicesRev: null, servicesBusy: false, svcPending: new Map(), svcWaiting: new Set(),
               models: null, modelsAt: 0, modPending: new Map() };
  // the engine selector (#875, sizeup/sttroute.py): the hub sends each option with its live state (channels.engines);
  // this list without one (a station's own page, all-in-one). "aws" is never stored since #896: shown as pinned AWS
  const ENGINES = [["auto", "Auto · priority"], ["auto_norm", "Auto · normal"], ["auto_bg", "Auto · background"], ["local", "Local"], ["pin:aws", "AWS"],
                   ["both", "Compare"]];
  const LEGACY_ENGINES = new Set();
  // Another P25 system's talkgroup has a tier instead of Record / Main / Transcribe (#409, sizeup/tiers.py)
  const TIERS = [["alert", "Alert"], ["text", "Transcribe"], ["record", "Record only"], ["off", "Off"], ["activity", "Activity only"]];
  const TIER_HELP = "Alert: recorded, transcribed, may raise a pre-alert.\nTranscribe: recorded and transcribed.\n"
    + "Record only: audio kept, no speech-to-text.\nOff: dropped.\nActivity only: encrypted, never decoded; "
    + "only when it was active and which radios.";
  const ENGINE_HELP = "Auto · priority: idle GPU worker → AWS → station whisper.\n"
    + "Auto · normal: GPU (after priority) → stations → AWS.\n"
    + "Auto · background: stations → GPU overflow → AWS (its budget).\n"
    + "Pinned (a station, a GPU worker, AWS): that engine first, then Auto · priority's order.\n"
    + "Compare: station whisper and AWS on every clip (\u21c4).\n"
    + "Grey: not available now (its fallback runs). Police: its own AWS limit.";
  // The hub's own (record, transcribe, engine, receivers, the AWS limit and push) are a platform admin's; the department's
  // (names, services, Main, the vocabulary phrases) an app admin's: the server checks each (sizeup/rbac.py)
  const ro = () => typeof canDo === "function" && !canDo("platform");
  const roApp = () => typeof canDo === "function" && !canDo("app");
  // Another P25 system's talkgroup: a tier, never Record / Main / Transcribe (#409). The hub has the station's
  // TalkgroupPrefs.state() rows, tier_set added on the way in (sizeup/cloud/hub.py); a row without it: by its tier
  const isOther = (r) => (r.tier_set !== undefined && r.tier_set !== null ? !!r.tier_set : r.tier != null);
  // A talkgroup's one key: its source, qualified by its system (sizeup/sourcekeys.py). Never its number alone: a
  // number is only unique inside its system, and a bare number is the county's
  const srcOf = (r) => r.source || `tg:${r.tg}`;
  // An FM / airband channel's source key, as the radio rail names it (sizeup/sourcekeys.py fm())
  const fmKey = (r) => `${r.kind === "airband" ? "air" : "fm"}:${r.chan}`;
  const NAME_MAX = 40;                        // a display name (sizeup/cad/radiofolders.py NAME_MAX)
  const SHORT_MAX = 24;                       // its short label for chips (sizeup/radionames.py SHORT_MAX)
  // A source's service (sizeup/sourcekeys.py SERVICES): the admins' choice over its talkgroup file's and its name's
  const SERVICES = [["fire", "Fire"], ["police", "Police"], ["ems", "EMS"], ["transit", "Transit"], ["air", "Air"], ["other", "Other"]];
  const SERVICE_NAME = Object.fromEntries(SERVICES);
  const groupName = (g) => g || "Unknown";
  const groupColor = (g) => GROUP_COLORS[g || ""] || GROUP_COLORS[""];

  // ---- the section ----------------------------------------------------------------------------------

  function card(title, help, ...body) {     // tab: Settings > Radios's tab it goes under (settings.js; the station shows all)
    const c = el("div", "card s-card");
    const h = el("div", "card-head");
    h.append(el("h2", "", title));
    if (help) h.append(Help.button(help));
    c.append(h, ...body);
    return c;
  }

  function tab(k, c) {           // k: the tabs it is on, space apart (Channels is on "channels" and "engines")
    c.dataset.rtab = k;
    return c;
  }

  // The card parts (settings.js S_NAV): Radio > Channels / Vocabulary the names, Main, service and phrases ("names"),
  // Platform > Speech-to-text > Channel engines the record / transcribe / engine controls, the AWS push and limit
  // ("engines"): one card, the other part's controls out of sight (settings.css, box[data-part]). No part: all of it.
  function mount(box, opts = {}) {
    st.tab = opts.tab || "";
    box.dataset.part = opts.part || "";
    if (st.box !== box) {
      st.box = box;
      const n = st.n;
      n.radios = el("div", "radios");
      n.storage = el("div", "dim small");
      n.sdr = el("div", "sdrs");
      n.dups = el("div", "sdr-dups");                // two dongles, one serial (#242): the fix
      n.adsb = el("div", "adsb-box");
      n.ag = el("div", "ag");                        // antenna groups: dongles locked to jobs (sizeup/radio/groups.py)
      n.tgSum = el("span", "dim small");
      n.filter = el("input", "tg-filter");
      Object.assign(n.filter, { type: "search", placeholder: "Filter", autocomplete: "off", spellcheck: false });
      n.filter.setAttribute("aria-label", "Filter channels and talkgroups");
      n.filter.addEventListener("input", renderTalkgroups);
      n.tgErr = el("div", "tg-error");
      n.tgErr.hidden = true;
      n.groups = el("div", "tg-groups rc-groups");
      n.groups.addEventListener("click", onSwitch);
      n.groups.addEventListener("click", onRename);
      n.groups.addEventListener("change", onEngine);
      n.groups.addEventListener("change", onService);
      n.groups.addEventListener("change", onModel);
      n.groups.addEventListener("change", onChallenger);
      n.groups.addEventListener("click", onPromote);
      n.groups.addEventListener("click", onShadow);
      n.systems = el("div", "dim small rc-systems");   // the other P25 systems: state, unknown talkgroups (#409)
      n.tiers = el("div", "dim small rc-tiers");       // each tier's audio retention and the expected storage
      n.sync = el("div", "small rc-sync");
      n.cost = el("div", "dim small rc-cost");
      n.limitHit = el("p", "notice rc-limit");     // the monthly AWS limit reached (#195): not just a dim line
      n.limitHit.hidden = true;
      n.rerun = el("button", "", "Re-run all");
      n.rerun.type = "button";
      n.rerun.title = "Re-transcribe every recording still on disk";
      n.rerun.addEventListener("click", rerunAll);
      n.rerunMsg = el("span", "dim small");
      const tools = el("div", "row");
      tools.append(n.filter, n.tgSum);
      if (opts.reception) {                          // the reception test (#410): Settings > Radios > Receivers only
        n.rx = el("div", "rx");
        n.rx.append(...rxBuild());
        n.rxCard = tab("receivers", card("Reception test", RX_HELP, n.rx));
        n.rxCard.hidden = true;
      } else n.rxCard = null;
      n.inc = el("div", "row");
      n.close = el("button", "ro-ok", "Close");        // a dispatcher's (ro-ok: not locked with the admin switches)
      n.close.type = "button";
      n.close.addEventListener("click", closeIncident);
      const rerunRow = el("div", "row");
      rerunRow.append(n.rerun, n.rerunMsg);
      box.replaceChildren(
        tab("receivers", card("Receivers", "Each radio, speech-to-text and the dispatch voice.\nSDR: one dongle hears one of these at a time; "
             + "pick what it listens to. Plug in another dongle to run two at once.\nADS-B receiver (reserved): the dongle "
             + "behind the 1090 MHz filter and LNA, chosen by its serial. Only its decoder (readsb) uses it; no channel and "
             + "no auto-assign ever do. Admins name it with Use for ADS-B on its row, or release it.\nTwo dongles with one serial "
             + "(a factory 00000001) can't be told apart: neither is opened by it until one is renamed; the box above the "
             + "dongles says how.\nAntenna group: dongles on one antenna feed, locked to its jobs (highest priority first). "
             + "A grouped dongle runs only those; they run only on its dongles. One gone: the rest run the higher "
             + "jobs; back: each its own again. A parked job is off on purpose: no warning, never started by a fallback.\n"
             + "Held to hh:mm: a P25 system whose dongle dropped out again soon after it came back; it starts by itself "
             + "then.", n.radios, n.dups, n.sdr, n.ag, n.adsb, n.storage)),
        ...(n.rxCard ? [n.rxCard] : []),
        tab("receivers", card("Paged incident", "The incident the station opened from the last page: Main traffic attaches to it until it "
             + "goes quiet. Close it when the call is over.", n.inc)),
        tab("channels engines", card("Channels", "Record: keeps its transmissions (off for FG1, FG2 or South 2: the receiver keeps running, squelch, "
             + "MDC IDs and Talking now stay live, nothing is kept).\nMain: up front in Radio and on our incident; "
             + "the rest are folded under Other talkgroups.\nTranscribe: speech-to-text at all.\nEngine:\n" + ENGINE_HELP,
             n.sync, n.limitHit, n.cost, n.systems, n.tiers, tools, n.tgErr, n.groups)),
        tab("vocabulary engines", card("Vocabulary", "Words Amazon Transcribe should expect: unit names, places, streets. AWS takes letters only, "
             + "so numbers go spelled out (Engine 60 \u2192 Engine-sixty) and come back as written. Saved here, sent to "
             + "AWS with Push (the hub's vocabulary sizeup-pcfd), used by new streams once it is Ready.", ...vocabCard())),
        tab("stt", card("Speech-to-text", "Runs every recording still on disk through speech-to-text again (newest first, behind live "
             + "traffic), with the local model.\n" + ENGINE_HELP, rerunRow, n.catchupRow)));
    }
    loadStt();
    st.namesApi = opts.names || null;              // Settings > Radios on the CAD (settings.js S_RC_NAMES); never the station's page
    const onCh = st.tab === "channels" || st.tab === "engines";
    if (st.namesApi && onCh) loadNames();
    st.servicesApi = opts.services || null;        // ... and the service per source (settings.js S_RC_SERVICES)
    st.mainApi = opts.main || null;                // ... and an FM channel's Main switch (settings.js S_RC_MAIN)
    if (st.servicesApi && onCh) loadServices();
    st.modelsApi = opts.models || null;            // ... and each channel's speech model, the hub's admins' (settings.js)
    if (!st.modelsApi) st.models = null;
    else if (onCh && Date.now() - st.modelsAt > 60000) loadModels();
    poll();
  }

  async function poll() {
    clearTimeout(st.timer);
    if (!st.box || !st.box.isConnected || st.box.offsetParent === null) return;   // the section closed: stop
    if (document.visibilityState === "hidden") { st.timer = setTimeout(poll, POLL_MS); return; }   // nobody looking
    try {
      // only what changed since the last answer (#137: live.js liveMerge, the server's ?since=)
      const r = await fetch("/api/state" + (st.stateId ? `?since=${encodeURIComponent(st.stateId)}` : ""), { cache: "no-store" });
      if (r.ok) {
        const s = liveMerge(st.state, await r.json());
        st.stateId = s ? r.headers.get("X-State-Id") || "" : "";
        if (s && !s.error) { st.state = s; settle(); render(); }
      }
      // an admin named a channel (here or on the radio rail): the names again (the state push carries their rev)
      const fr = typeof cad !== "undefined" && cad && cad.state && typeof cad.state.radio_folders === "string"
        ? `${cad.state.radio_folders}|${cad.state.radio_names || ""}` : null;      // (names here, shorts: sizeup/radionames.py)
      if (fr !== null && st.namesApi && st.names !== null && fr !== st.namesRev && !st.namesBusy) loadNames();
      // ... or a source's service (the rail's Edit too): their rev in the push
      const sr = typeof cad !== "undefined" && cad && cad.state && typeof cad.state.radio_services === "string" ? cad.state.radio_services : null;
      if (sr !== null && st.servicesApi && st.services !== null && sr !== st.servicesRev && !st.servicesBusy) loadServices();
      if (st.n.rxCard && st.tab === "receivers" && !ro()) {   // the reception tests (#410): admins', Receivers only
        const x = await fetch("/api/reception", { cache: "no-store" });
        st.rx = x.ok ? (await x.json()).reception : null;
      } else st.rx = null;
      renderReception();
    } catch (_) { /* the next poll tries again */ }
    st.timer = setTimeout(poll, POLL_MS);
  }

  function render() {
    renderRadios();
    renderIncident();
    renderSdr();
    renderGroups();
    renderAdsb();
    renderStorage();
    renderTalkgroups();
    renderRerun();
  }

  // ---- receivers, SDR, disk -------------------------------------------------------------------------

  // m:ss for how long a receiver's squelch has been open
  const mmss = (s) => { const n = Math.max(0, Math.floor(s || 0)); return `${Math.floor(n / 60)}:${String(n % 60).padStart(2, "0")}`; };

  function renderRadios() {
    const radios = (st.state && st.state.radios) || [];
    syncList(st.n.radios, radios, {
      key: (r) => r.label,
      sig: (r) => JSON.stringify([r.state, r.open, r.detail, r.mhz, r.quieting_db, r.restarts, r.word, r.open_s, r.stuck, r.hold_until,
                                  r.hiss_db, r.floor_db, r.open_db, r.close_db, r.now, r.tower, r.freqs]),
      make: () => el("span", "pill radio"),
      fill: (node, r) => {
        const state = r.state || "unknown";
        const on = !!r.open && state === "ok";
        // Open without a break for over 2 minutes (the station's STUCK_S): longer than any page, so most likely
        // noise holding the squelch (GitHub #116). Amber, with how long; the station logged it once.
        const stuck = on && !!r.stuck;
        node.className = `pill radio ${state}${on ? " open" : ""}${stuck ? " stuck" : ""}`;
        // (#637) another P25 system held back after dropouts (a flapping dongle): not a fault, it starts by itself then
        const held = state !== "ok" && r.hold_until ? `held to ${fmtTime(r.hold_until)}` : "";
        const word = stuck ? `open ${mmss(r.open_s)} (stuck?)` : on ? "● RX" : held || r.word || (RADIO_STATE[state] ?? state);
        // #275: what it is on now ("126.4", "118.575 CTAF + 120.8") and HPN's tower, short (#278); the rest in the title
        const live = state === "ok" && r.now;
        node.replaceChildren(el("b", null, r.label), ...(live ? [el("span", "fq", r.now)] : []),
                             ...(r.tower ? [el("span", "tw", r.tower.open ? "Tower open" : "Tower closed")] : []),
                             ...(word ? [el("span", "st", word)] : []));
        // (#637) the hold in the viewer's time, as the pill says it (the station's detail has the station's clock)
        const bits = [held ? `held back until ${fmtTime(r.hold_until)} after dropouts` : r.detail || r.label];
        if (r.mhz) bits.push(`${r.mhz} MHz`);
        if (r.restarts) bits.push(`${r.restarts} restarts`);
        const lines = [bits.join(" · ")];
        if (on && r.open_s !== null && r.open_s !== undefined) {
          lines.push(`open ${mmss(r.open_s)}` + (stuck ? " without a break: longer than any page, likely noise holding the squelch" : ""));
        }
        const has = (v) => v !== null && v !== undefined;
        if (r.am && (has(r.quieting_db) || has(r.open_db))) {
          // airband AM (#233, sizeup/radio/am.py): the carrier over the noise floor; RX opens at open_db over it
          lines.push([`carrier ${has(r.quieting_db) ? r.quieting_db : "?"} dB over the floor`,
                      `opens at ${r.open_db} dB, closes under ${r.close_db} dB`].join(" · "));
        } else if (has(r.quieting_db) || has(r.open_db)) {
          // quieting: how far a carrier pushes the hiss down from its idle level (the floor); RX opens at open_db
          const lv = [`quieting ${has(r.quieting_db) ? r.quieting_db : "?"} dB`];
          if (has(r.open_db)) lv.push(`opens at ${r.open_db} dB, closes under ${r.close_db} dB`);
          if (has(r.hiss_db)) lv.push(`idle hiss (floor) ${r.hiss_db} dB`);
          if (has(r.floor_db)) lv.push(`background carrier ${r.floor_db} dB`);
          lines.push(lv.join(" · "));
        }
        for (const f of r.freqs && r.freqs.length > 1 ? r.freqs : []) {
          lines.push(`${f.mhz} MHz${f.name ? ` ${f.name}` : ""} → ${f.label}: ${f.open ? "RX" : "idle"}`
                     + (has(f.quieting_db) ? ` · carrier ${f.quieting_db} dB` : "") + (f.elsewhere ? " · kept on another dongle" : ""));
        }
        if (r.capture) lines.push(`capture ${r.capture.rate / 1e6} MS/s at ${r.capture.centre_mhz} MHz`);
        if (r.schedule) lines.push(`schedule ${r.schedule}`);
        if (r.tower) lines.push(`HPN tower ${r.tower.hours} local: ${r.tower.open ? "open" : "closed, 118.575 is CTAF"} until ${r.tower.next}`);
        lines.push(`state: ${state}${r.open ? " · squelch open" : ""}`);
        node.title = lines.join("\n");
        // the hub's Station row: opens Settings > Station > Health (#79), an admin's only (#203)
        if (r.link && (typeof canDo !== "function" || canDo("platform"))) {
          node.classList.add("link");
          node.tabIndex = 0;
          node.setAttribute("role", "link");
          node.onclick = () => { location.hash = r.link; };
          node.onkeydown = (e) => { if (e.key === "Enter") location.hash = r.link; };
        }
      },
      empty: "No radios",
    });
  }

  // Two dongles with one serial (#242): what can't run, and the fix (sizeup-station sdr-serial, rtl_eeprom underneath).
  function renderDups(sdr) {
    const box = st.n.dups, dups = (sdr && sdr.duplicates) || [];
    const key = JSON.stringify(dups.map((d) => [d.serial, d.indexes, d.products, d.job, d.text]));
    if (box.dataset.key === key) return;
    box.dataset.key = key;
    box.replaceChildren(...dups.map((d) => {
      const p = el("div", "notice err sdr-dup");
      const idx = d.rename ?? d.indexes[d.indexes.length - 1];
      p.append(el("b", "", `Serial ${d.serial} is on ${d.indexes.length} dongles`),
        el("div", "", d.text + (d.job && d.job !== "Off" ? ` ${d.name}'s job ${d.job} doesn't (re)start until then.` : "")),
        el("div", "small", "On the station PC (it stops the radios, backs up the EEPROM, writes the serial with rtl_eeprom, "
          + "waits for you to unplug and replug that dongle, then starts them again):"),
        el("pre", "small", `sudo sizeup-station sdr-serial ${idx} <new-serial> --dry-run\nsudo sizeup-station sdr-serial ${idx} <new-serial>`),
        el("div", "dim small", "A new serial: 3-16 letters, digits or -, with a letter, e.g. hpn-twr (the airband dongle) or adsb1090 "
          + "(the ADS-B one)."),
        el("div", "dim small", "By hand: rtl_eeprom -d " + idx + " -r ~/sizeup-eeprom-backups/" + d.serial + "-backup.bin, then rtl_eeprom -d "
          + idx + " -s <new-serial> with sizeup-station and sizeup-adsb stopped (deploy/station/README.md \"Two dongles, one serial\")."
          + (d.products && d.products.length ? ` Products: ${d.indexes.map((i, k) => `#${i} ${d.products[k] || "?"}`).join(", ")}.` : "")));
      return p;
    }));
    box.hidden = !dups.length;
  }

  function renderSdr() {
    const sdr = st.state && st.state.sdr, box = st.n.sdr;
    renderDups(sdr);
    show(box, !!(sdr && sdr.shared));
    if (!sdr || !sdr.shared) return;
    const list = sdr.sdrs || [{ serial: "", mode: sdr.mode, present: true }];
    const modes = sdr.modes || [];
    const groups = sdr.groups || [];
    // antenna groups: a grouped dongle offers only its group's jobs (and Off), never a parked one (#637); another
    // dongle never a group's job
    const allowed = (x, m) => { const g = groups.find((y) => y.sdrs.includes(x.serial));
      return m === "Off" || (g ? g.jobs.includes(m) && !(g.parked || []).includes(m) : !groups.some((y) => y.jobs.includes(m))); };
    const key = list.map((x) => x.serial).join("|") + "#" + modes.join("|") + "#" + JSON.stringify(groups.map((g) => [g.sdrs, g.jobs, g.parked || []]));
    if (box.dataset.key !== key) {
      box.replaceChildren();
      for (const x of list) {
        // the label in its own column, the job buttons (and Use for ADS-B) wrapping beside it: no row runs off the card
        const row = el("div", "seg sdr-row");
        row.dataset.sdr = x.serial;
        const btns = el("div", "sdr-btns");
        for (const m of modes.filter((m) => allowed(x, m))) {
          const b = el("button", "", m);
          b.type = "button";
          b.dataset.mode = m;
          b.addEventListener("click", () => setSdrMode(m, x.serial));
          btns.append(b);
        }
        const ad = el("button", "adsb-use", "Use for ADS-B");
        ad.type = "button";
        ad.title = "Reserve this dongle for the ADS-B receiver (its filter and LNA): its decoder only, never a channel";
        ad.addEventListener("click", () => setAdsb(x.serial, x.name || x.serial));
        btns.append(ad);
        const lab = el("span", "dim sdr-label");
        lab.append(el("span", "sdr-name"), el("span", "pill sdr-grp"));
        row.append(lab, btns, el("span", "sdr-err"));
        box.append(row);
      }
      box.dataset.key = key;
    }
    for (const x of list) {
      const row = [...box.children].find((r) => r.dataset.sdr === x.serial);
      if (!row) continue;
      row.classList.toggle("absent", !x.present);
      row.classList.toggle("held", !!x.held_by);
      row.classList.toggle("ambiguous", !!x.ambiguous);
      const grp = (sdr.groups || []).find((g) => g.name === x.group) || null;
      const nameOf = (s) => { const o = list.find((d) => d.serial === s); return o ? o.name || o.serial : s; };
      const badge = row.querySelector(".sdr-grp");
      badge.hidden = !grp;
      if (grp && badge.dataset.g !== grp.name) {
        badge.dataset.g = grp.name;
        badge.replaceChildren(...(window.Icon ? [Icon("lock", "sm")] : []), grp.name);
      }
      if (grp) badge.title = `Antenna group ${grp.name}: ${grp.jobs.join(" > ")} (highest priority first)`;
      row.classList.toggle("noaudio", !!x.noaudio);
      setText(row.querySelector(".sdr-name"), (list.length > 1 ? `SDR ${x.name || x.serial}` : "SDR") + (x.present ? "" : " unplugged")
              + (x.noaudio ? " · no audio" : "")                                       // (#703) out until it streams
              + (x.ambiguous ? " · serial shared: not opened" : "")
              + (x.held_by ? `: ${x.held_by.app} ${x.held_by.mode}` : "")
              + (x.lent ? (x.lent.owed ? ` · ${x.lent.paused} NOT restored yet` : ` · lent to reception test · ${x.lent.paused === "Off" ? "was Off" : `${x.lent.paused} paused`}`) : "")
              + (x.set_by === "auto" && x.mode !== "Off" && !x.own ? ` · ${x.mode} · auto` : "")   // given by [radio] auto_assign
              + (x.own ? ` · for ${(x.for || []).map(nameOf).join(", ") || "?"}` : "")      // a group's stand-in
              + (x.on ? ` · on ${nameOf(x.on)}` : ""));
      setText(row.querySelector(".sdr-err"), st.sdrError);
      const nm = (x.name && x.name !== x.serial ? `${x.name} (serial ${x.serial})` : x.serial) + (x.product ? `, ${x.product}` : "");
      const who = x.set_by === "auto" ? `${x.mode} set automatically when it was plugged in`
                : x.set_by === "person" ? `${x.mode} picked by a person` : "";
      row.title = (x.present ? `SDR ${nm}` : `SDR ${nm}: not plugged in`) + (who ? `\n${who}` : "") + (x.ambiguous ? `\n${x.ambiguous}` : "")
        + (x.own ? `\nRuns ${x.mode} for SDR ${(x.for || []).map(nameOf).join(", ")}; back on ${x.own} when it returns` : "")
        + (x.on ? `\n${x.mode} runs on SDR ${nameOf(x.on)} until this one is back` : "")
        + (x.noaudio ? `\nOpens but streams no audio since ${fmtTime(x.noaudio.since)}: out until it streams again (tried after `
           + `${(x.noaudio.retry_min || []).join(", ")} min), it is replugged, or a job is picked for it here` : "");

      for (const b of row.querySelectorAll("button[data-mode]")) {
        const m = b.dataset.mode;
        // (an antenna group's: the gone dongle whose job a stand-in runs isn't "elsewhere")
        const there = m !== "Off" && list.find((o) => o.serial !== x.serial && o.mode === m && o.on !== x.serial && x.on !== o.serial);
        // #275: the job's frequency now on the dongle running it ("NY App 126.4/120.8 · 126.4")
        const now = m === x.mode && sdr.now && sdr.now[m];
        setText(b, now ? `${m} · ${now}` : m);
        b.classList.toggle("active", m === x.mode);
        b.classList.toggle("elsewhere", !!there);
        b.title = there ? `${m} is on SDR ${there.name || there.serial}: click to move it here` : "";
        // lent to a reception test: locked (Stop the test instead); still owed its job: only that job, "restore now"
        b.disabled = !!sdr.switching || st.sdrBusy || ro() || !!(x.lent && !(x.lent.owed && m === x.lent.paused));
        if (x.lent && x.lent.owed && m === x.lent.paused) b.title = `Restore ${m} now (not restored after the reception test: retried every few seconds)`;
      }
      row.classList.toggle("lent", !!x.lent);
      const ad = row.querySelector(".adsb-use");
      if (ad) {                                       // offered only while no dongle is reserved for ADS-B
        ad.hidden = !sdr.adsb || !!sdr.adsb.serial || !x.serial || ro() || !!x.group;   // (never a grouped one)
        ad.disabled = st.adsbBusy;
      }
    }
    // an "SDR gone" alert's link (#settings/platform/stations/receivers?sdr=<serial>): that dongle's row, marked, once per link
    const want = (location.hash.match(/[?&]sdr=([^&#]*)/) || [])[1];
    if (want && st.sdrFocus !== want) {
      const r = [...box.children].find((x) => x.dataset.sdr === decodeURIComponent(want));
      if (r) {
        st.sdrFocus = want;
        r.classList.add("focus");
        r.scrollIntoView({ block: "center" });
      }
    }
  }

  // ---- the reception test (#410, #436) ------------------------------------------------------------------------------
  // Settings > Radios > Receivers only (settings.js mounts with { reception: true, tab }); never on the station's page.
  // Every trunked P25 system is a target: the county's sites (probe-only, sizeup/radio/probes.py), then the systems
  // config's, each side and "both". On screen: data only; what each number means is in the "?" and the hovers.

  const RX_HELP = "Can this station hear a P25 system with a dongle it already has?\nTarget: the county's site (its "
    + "own probe, never the county's trunk-recorder or dongle) or another system's side (a 2.4 MHz dongle takes in one "
    + "side at a time; both: one after the other). FM and airband channels are not tested here.\nThe lent dongle's job "
    + "is paused and comes back when the test ends, is stopped or fails, and after a restart. A dongle another app "
    + "holds is never taken; fire dongles can't be lent.\nControl: the control channel, its decode rate (about 40/s is "
    + "full strength), the share of 3 s windows at 10/s or more, the longest dropout.\nTG hits/h: grants per hour on "
    + "the system's alert talkgroups (the county's: our fire alert talkgroups), either side.\nVerdict: Good = decoded "
    + "90% of the time or more at 30/s or more; None = a finished side under 5%; Marginal = between, another site, or "
    + "voice over 5 errors/s. Uncalibrated.\nStopped, failed or restored after a restart: grey, no verdict for a side "
    + "that measured nothing.\nNothing is transcribed or kept as traffic; encrypted talkgroups are counted only. "
    + "Captured calls play from the hub for the Sample minutes, then are deleted.\nSome traffic is carried over LTE, "
    + "never on the air.";
  const RX_TIMES = { 15: "15 min", 60: "1 h", 240: "4 h", 0: "Until stopped" };
  const RX_GRADE = { good: ["Good", "ok"], marginal: ["Marginal", "warn"], none: ["None", "err"] };
  const RX_ENDED = { stopped: "stopped", failed: "failed", interrupted: "interrupted" };
  const RX_WHY = { stopped: "Stopped", failed: "Failed", interrupted: "Restored after a crash or restart" };
  const rxSt = { busy: false, error: "", key: "", histKey: "", sampleKey: "", editing: "", drawnEditing: "" };
  if (window.StaleTab) StaleTab.editing("radio-notes", () => !!rxSt.editing);        // #1042
  const hms = (s) => { const n = Math.max(0, Math.floor(s || 0)); return n < 3600 ? mmss(n) : `${Math.floor(n / 3600)}:${String(Math.floor(n / 60) % 60).padStart(2, "0")}:${String(n % 60).padStart(2, "0")}`; };
  const num = (v, unit = "") => (v == null ? "—" : `${v}${unit}`);
  const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;

  // "3m", "45s", "1h05": how long a test ran, for its chip
  function rxDur(s) {
    const n = Math.max(0, Math.round(s || 0));
    if (n < 60) return `${n}s`;
    if (n < 3600) return `${Math.floor(n / 60)}m`;
    return `${Math.floor(n / 3600)}h${String(Math.floor(n / 60) % 60).padStart(2, "0")}`;
  }

  // The side a job is, as the target list names it: "770" of "MRRS 770"; "" for a system of one side
  function rxSideOf(sys, job) {
    return sys && sys.jobs.length > 1 ? String(job || "").split(" ").pop() : "";
  }

  // The target select's rows: [value "system|job,job", text, disabled, title]: each side of each system by its first
  // control channel (the others, and the dongle's centre, in the hover), then "both" for a system of two sides
  function rxTargets(systems) {
    const out = [];
    for (const s of systems || []) {
      for (const j of s.jobs) {
        const cc = j.cc && j.cc.length ? j.cc : [j.mhz];
        out.push([`${s.name}|${j.job}`, `${s.label}${rxSideOf(s, j.job) ? ` ${rxSideOf(s, j.job)}` : ""} · ${cc[0]}`, false,
                  `Control channels ${cc.join(", ")} MHz (dongle centred on ${j.mhz})`]);
      }
      if (s.jobs.length > 1) {
        out.push([`${s.name}|${s.jobs.map((j) => j.job).join(",")}`, `${s.label} both sides`, false,
                  s.jobs.map((j) => `${j.job}: ${(j.cc && j.cc.length ? j.cc : [j.mhz]).join(", ")}`).join("\n")]);
      }
    }
    return out;
  }

  function rxPill(grade, title) {
    const [word, cls] = RX_GRADE[grade] || ["—", "off"];
    const p = el("span", `pill ${cls}`, word);
    if (title) p.title = title;
    return p;
  }

  // How a past test ended, as one chip: a verdict pill per side when it ran its course; a grey chip otherwise ("stopped
  // at 3m"), with no verdict colour, whatever it measured (the reason, and what it did measure, in the hover)
  function rxResult(h) {
    const hs = h.halves || [];
    const box = el("span", "rx-result");
    if (h.status === "done") {
      for (const x of hs) box.append(rxPill(x.grade, x.hint || ""));
      if (!hs.length) box.append(rxPill(null));
    } else {
      const went = h.ended && h.started ? h.ended - h.started : hs.reduce((a, x) => a + (x.seconds || 0), 0);
      const chip = el("span", "pill rx-ended", `${RX_ENDED[h.status] || h.status || "ended"} at ${rxDur(went)}`);
      chip.title = [`${RX_WHY[h.status] || "Ended"}${h.why ? `: ${h.why}` : ""}`, ...hs.filter((x) => x.grade).map((x) => `${x.job}: ${x.grade}${x.hint ? `. ${x.hint}` : ""}`)]
        .filter(Boolean).join("\n");
      box.append(chip);
    }
    if (h.restored_ok === false) box.append(el("span", "pill err", "not restored"));
    box.title = [h.restored && `SDR ${h.sdr_name}: ${h.restored}`].filter(Boolean).join("\n");
    return box;
  }

  // The antenna note of a past test: its text with a pencil; the pencil edits it in place (Enter or leaving the field
  // saves through {"action": "note"}, Escape puts it back)
  function rxNote(h, locked) {
    const td = el("td", "rx-note-cell");
    td.dataset.id = h.id;
    if (rxSt.editing === h.id && !locked) {
      const i = el("input", "sm rx-note-edit");
      Object.assign(i, { type: "text", maxLength: 200, value: h.note || "", autocomplete: "off" });
      i.setAttribute("aria-label", "Antenna note");
      let done = false;
      const save = (keep) => {
        if (done) return;
        done = true;
        if (document.activeElement === i) i.blur();    // (the history isn't redrawn under a focused field)
        rxSt.editing = "";
        rxSt.histKey = "";
        const v = i.value.trim();
        if (keep && v !== (h.note || "")) { h.note = v; rxPost({ action: "note", id: h.id, note: v }); } else renderReception();
      };
      i.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); save(true); } else if (e.key === "Escape") { e.preventDefault(); save(false); }
      });
      i.addEventListener("blur", () => save(true));
      td.append(i);
      return td;
    }
    const box = el("div", "rx-note-box");
    box.append(el("span", h.note ? "rx-note-text" : "rx-note-text dim", h.note || "—"));
    const pen = el("button", "mini quiet rx-note-pen", "✎");
    pen.type = "button";
    pen.title = "Edit the antenna note";
    pen.setAttribute("aria-label", "Edit the antenna note");
    pen.disabled = locked;
    pen.addEventListener("click", () => {
      rxSt.editing = h.id;
      rxSt.histKey = "";
      renderReception();                             // (redrawn whatever has the focus; the field is focused there)
    });
    box.append(pen);
    td.append(box);
    return td;
  }

  function rxDecoded(hs) {                    // "61% / 0%"; "—" for a side with no decode rate; the mean rate in the hover
    const td = el("td", "num", hs.map((x) => (x.decoded_pct == null ? "—" : `${x.decoded_pct}%`)).join(" / ") || "—");
    td.title = hs.filter((x) => x.rate != null).map((x) => `${x.job}: ${x.rate}/s`).join("\n");
    return td;
  }

  function rxHistRow(h, systems, locked) {
    const sys = (systems || []).find((s) => s.name === h.system);
    const hs = h.halves || [];
    const join = (f) => hs.map(f).join(" / ") || "—";
    const tr = el("tr", h.status === "done" ? "" : "rx-unfinished");
    tr.dataset.id = h.id;
    const side = hs.length ? hs.map((x) => rxSideOf(sys || { jobs: [1, 2] }, x.job)).filter(Boolean).join("+")
      : (h.plan || []).map((j) => rxSideOf(sys || { jobs: [1, 2] }, j)).filter(Boolean).join("+");
    const hits = el("td", "num", join((x) => num(x.alert ? x.alert.per_h : null)));
    const tgs = (hs.find((x) => x.alert) || {}).alert;
    if (tgs && tgs.tgs.length) hits.title = `Grants per hour on ${tgs.tgs.map((t) => `${t.tg} ${t.name}`).join(", ")}`;
    tr.append(el("td", "t", fmtTime(h.started)),
              el("td", "", `${h.label || h.system}${side ? ` ${side}` : ""}`),
              el("td", "", h.sdr_name + (h.was && h.was !== "Off" ? ` (${h.was})` : "")),
              el("td", "num", join((x) => hms(x.seconds))));
    const res = el("td");
    res.append(rxResult(h));
    tr.append(res, el("td", "num", join((x) => num(x.cc_mhz))),
              rxDecoded(hs),
              hits, rxNote(h, locked));
    return tr;
  }

  function rxSelect(cls, label, title) {
    const s = el("select", `sm ${cls}`);
    s.setAttribute("aria-label", label);
    s.title = title;
    return s;
  }

  function rxBuild() {
    const n = st.n;
    n.rxTarget = rxSelect("rx-target", "Target", "The P25 system (or side of its span) to test");
    n.rxSdr = rxSelect("rx-sdr", "SDR", "The dongle to lend. Greyed out: held by another app, unplugged, or a fire dongle (never lent).");
    n.rxTime = rxSelect("rx-time", "Time", "How long each side is measured. Until stopped ends by itself after 24 h.");
    n.rxKeep = el("input", "sm rx-keep");
    Object.assign(n.rxKeep, { type: "number", min: 0, max: 60, step: 1, value: 10 });
    n.rxKeep.setAttribute("aria-label", "Sample minutes");
    n.rxKeep.title = "Minutes each captured call can be played from the hub, then deleted. 0: none kept.";
    const keep = el("label", "rx-keep-l small", "Sample ");
    keep.append(n.rxKeep, " min");
    n.rxNote = el("input", "sm rx-note");
    Object.assign(n.rxNote, { type: "text", maxLength: 200, placeholder: "Antenna note", autocomplete: "off" });
    n.rxNote.setAttribute("aria-label", "Antenna note");
    n.rxNote.title = "Which antenna, where, pointing where: kept with the test, to compare";
    n.rxGo = el("button", "primary sm", "Start");
    n.rxGo.type = "button";
    n.rxGo.addEventListener("click", rxStart);
    n.rxForm = el("div", "row rx-form");
    n.rxForm.append(n.rxTarget, n.rxSdr, n.rxTime, keep, n.rxNote, n.rxGo);
    for (const x of [n.rxSdr, n.rxTarget]) x.addEventListener("change", () => { rxSt.key = ""; renderReception(); });
    n.rxAlert = el("p", "notice err rx-alert");
    n.rxAlert.hidden = true;
    n.rxPause = el("div", "small rx-pause");
    n.rxErr = el("div", "sdr-err");
    n.rxLive = el("div", "rx-live");
    n.rxSamples = el("div", "rx-samples");
    n.rxHist = el("div", "rx-hist");
    return [n.rxAlert, n.rxForm, n.rxPause, n.rxErr, n.rxLive, n.rxSamples, n.rxHist];
  }

  function rxOptions(sel, rows, keep) {       // rows: [value, text, disabled]
    const key = JSON.stringify(rows);
    if (sel.dataset.key === key) return;
    const was = keep != null ? keep : sel.value;
    sel.replaceChildren(...rows.map(([v, t, off, tip]) => { const o = new Option(t, v); o.disabled = !!off; if (tip) o.title = tip; return o; }));
    sel.dataset.key = key;
    if (rows.some(([v, , off]) => String(v) === was && !off)) sel.value = was;
    else { const first = rows.find((r) => !r[2]); sel.value = first ? first[0] : ""; }
  }

  function rxSpark(series, stepS) {           // the decode rate over the side: 0 to 45 messages/s
    const ns = "http://www.w3.org/2000/svg", w = 120, h = 20;
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
    svg.setAttribute("class", "rx-spark");
    svg.setAttribute("role", "img");
    const title = document.createElementNS(ns, "title");
    title.textContent = `Decode rate over time, one point per ${Math.round(stepS / 60)} min (0 to 45 messages/s)`;
    const line = document.createElementNS(ns, "polyline");
    const pts = series.length > 1 ? series : [series[0] || 0, series[0] || 0];
    line.setAttribute("points", pts.map((v, i) => `${(i * w / (pts.length - 1)).toFixed(1)},${(h - 1 - Math.min(45, v) / 45 * (h - 2)).toFixed(1)}`).join(" "));
    svg.append(title, line);
    return svg;
  }

  function rxRow(tb, label, title, ...cells) {
    const tr = el("tr");
    const th = el("th", "", label);
    th.scope = "row";
    th.title = title;
    const td = el("td"), row = el("div", "row");
    row.append(...cells.map((c) => (typeof c === "string" ? el("span", "", c) : c)));
    td.append(row);
    tr.append(th, td);
    tb.append(tr);
  }

  const RX_TG_ROWS = 8;                       // the busiest talkgroups shown under the alert ones; the rest counted

  function rxSideBlock(h, running) {          // one side's numbers: a finished one, or the running one so far
    const box = el("div", "rx-side");
    const cc = h.cc, v = h.verdict || {}, site = h.site || {}, sig = h.signal || {};
    const head = el("div", "row");
    head.append(running && !cc.windows ? el("span", "pill rx-ended", "measuring") : rxPill(v.grade, v.hint || ""),
                el("b", "", `${h.job} · ${h.mhz} MHz`), el("span", "dim small", `${hms(h.seconds)}${running ? " so far" : ""}`));
    box.append(head);
    const t = el("table", "table rx-nums"), tb = el("tbody");
    const ctl = !cc.windows ? "no decode rate yet"
      : [cc.found ? `${cc.mhz} MHz` : "not found", num(cc.rate, "/s"), `${cc.decoded_pct}%`,
         `dropout ${hms(cc.dropout_s)}`, plural(cc.retunes, "retune")].join(" · ");
    const cells = [ctl];
    if (cc.series && cc.series.length) cells.push(rxSpark(cc.series, cc.series_step_s));
    rxRow(tb, "Control", "The control channel found, its mean decode rate (about 40 messages/s is full strength), the share of "
      + "3 s windows with 10/s or more, the longest run under that, and how often trunk-recorder moved to another "
      + "listed frequency.\n" + (cc.per_freq || []).map((f) => `${f.mhz}: ${f.rate}/s, decoded ${f.decoded_pct}% (${f.windows} windows)`).join("\n"), ...cells);
    const seen = site.seen || {};
    rxRow(tb, "Site", "What the control channel said it is, against the site as listed", Object.keys(seen).length
      ? ["sysid", "wacn", "nac", "rfss", "site"].filter((k) => seen[k] != null).map((k) => `${k.toUpperCase()} ${seen[k]}`).join(" · ")
        + (site.match === true ? " · as listed" : site.match === false ? ` · NOT as listed (${site.differs.join(", ")})` : "")
      : "—");
    const sw = sig.sweep;
    rxRow(tb, "Signal", "Control: the control channel's level over the noise floor, swept before the test (rtl_power). Voice: the "
      + "signal-to-noise ratio trunk-recorder measured on the calls it captured.\n"
      + (sw ? sw.channels.map((c) => `${c.mhz}: ${c.over_db >= 0 ? "+" : ""}${c.over_db} dB`).join("\n") : "No sweep (rtl_power not found)."),
      [sig.cc_over_db != null ? `control +${sig.cc_over_db} dB` : sw ? `best +${Math.max(...sw.channels.map((c) => c.over_db))} dB` : "",
       sig.voice_snr_db != null ? `voice SNR ${sig.voice_snr_db} dB` : ""].filter(Boolean).join(" · ") || "—");
    const al = h.alert;
    if (al && al.tgs.length) {
      rxRow(tb, "TG hits/h", `Grants per hour on ${al.tgs.map((x) => `${x.tg} ${x.name}`).join(", ")}, either side`,
        `${num(al.per_h)} · ${plural(al.grants, "grant")}`);
    }
    const vo = h.voice;
    rxRow(tb, "Voice", "Calls this dongle captured (its side only): how many, per hour, their audio, decode errors per second of audio",
      vo.calls ? `${plural(vo.calls, "call")} · ${num(vo.calls_per_h, "/h")} · ${hms(vo.audio_s)} · ${num(vo.err_per_s, " err/s")}` : "—");
    rxRow(tb, "Encrypted", "Grants on encrypted talkgroups: counted, never decoded, no radio ID kept. Unknown: talkgroups not in the system's file.",
      `${h.encrypted_grants} · unknown ${h.unknown_grants}`);
    t.append(tb);
    box.append(t);
    const alert = new Set(((al && al.tgs) || []).map((x) => x.tg));
    const rows = h.talkgroups.filter((r) => r.watch || alert.has(r.tg) || r.grants || r.calls)
      .sort((a, b) => (alert.has(b.tg) || b.watch) - (alert.has(a.tg) || a.watch) || b.grants - a.grants);
    const shown = rows.filter((r, i) => r.watch || alert.has(r.tg) || i < RX_TG_ROWS);
    if (shown.length) {
      const g = el("table", "table rx-tgs"), gh = el("tr"), gb = el("tbody");
      for (const [c, tip] of [["Talkgroup", ""], ["Grants", "Key-ups the control channel announced, on either side of the span"],
                              ["Off side", "Grants on a voice channel this dongle doesn't cover"], ["Calls", "Voice calls captured on this side"],
                              ["/h", "Calls per hour"], ["Audio", ""], ["Err/s", "Decode errors per second of audio"]]) {
        const th = el("th", "", c);
        th.title = tip;
        gh.append(th);
      }
      for (const r of shown) {
        const tr = el("tr", r.watch || alert.has(r.tg) ? "rx-watch" : "");
        tr.append(el("td", "", `${r.tg} ${r.name}`), el("td", "num", String(r.grants)), el("td", "num", String(r.uncovered)),
                  el("td", "num", String(r.calls)), el("td", "num", num(r.calls_per_h)), el("td", "num", hms(r.audio_s)), el("td", "num", num(r.err_per_s)));
        gb.append(tr);
      }
      if (rows.length > shown.length) {
        const tr = el("tr", "dim");
        const td = el("td", "", `+${rows.length - shown.length} more`);
        td.colSpan = 7;
        tr.append(td);
        gb.append(tr);
      }
      const thead = el("thead");
      thead.append(gh);
      g.append(thead, gb);
      box.append(g);
    }
    return box;
  }

  function renderReception() {
    const n = st.n, rx = st.rx;
    if (!n.rxCard) return;
    // only under Receivers (the other tabs share this box: settings.js hides the card by its data-rtab, and so does this)
    const on = !!rx && st.tab === "receivers";
    show(n.rxCard, on);
    if (!on) return;
    setText(n.rxAlert, rx.alert || "");
    show(n.rxAlert, !!rx.alert);
    const a = rx.active, locked = ro();
    // the form
    show(n.rxForm, !a);
    show(n.rxPause, !a);
    rxOptions(n.rxTarget, rxTargets(rx.systems));
    const [sysName, jobs = ""] = n.rxTarget.value.split("|");
    const both = jobs.includes(",");
    rxOptions(n.rxTime, rx.durations.map((m) => [String(m), RX_TIMES[m] || `${m} min`, m === 0 && both]));
    rxOptions(n.rxSdr, rx.dongles.map((d) => [d.serial, `SDR ${d.name} · ${d.job}${d.refuse ? ` · ${d.protected ? "fire" : d.refuse}` : ""}`, !!d.refuse]));
    const d = rx.dongles.find((x) => x.serial === n.rxSdr.value && !x.refuse);
    setText(n.rxPause, !d ? "No dongle to lend" : d.job === "Off" ? "" : `Pauses ${d.job}`);
    n.rxGo.disabled = rxSt.busy || locked || !d || !sysName;
    for (const x of [n.rxTarget, n.rxSdr, n.rxTime, n.rxKeep, n.rxNote]) x.disabled = locked;
    setText(n.rxErr, rxSt.error);
    // the running test
    const key = JSON.stringify([a && [a.id, a.step, a.phase, a.halves.length, a.running, a.note, Math.floor((a.now - (a.phase_started || a.now)) / 2)], locked, rxSt.busy]);
    if (key !== rxSt.key) {
      rxSt.key = key;
      const kids = [];
      if (a) {
        const head = el("div", "row rx-run");
        const job = a.plan[a.phase], total = a.minutes ? a.minutes * 60 : 0;
        const went = a.phase_started ? a.now - a.phase_started : 0;
        const paused = el("span", "pill warn rx-paused", a.was && a.was !== "Off" ? `${a.was} paused` : "");
        paused.title = "Off its dongle while the test runs; back when it ends, is stopped or fails";
        show(paused, !!(a.was && a.was !== "Off"));
        head.append(el("b", "", `${a.step === "stopping" ? "Stopping " : a.step === "starting" ? "Starting " : ""}${job}`
                                + (a.plan.length > 1 ? ` (${a.phase + 1}/${a.plan.length})` : "")),
                    el("span", "", `SDR ${a.sdr_name}`),
                    el("span", "num", a.step !== "running" ? "" : total ? `${hms(went)} / ${hms(total)}` : hms(went)),
                    paused);
        if (a.note) head.append(el("span", "dim", a.note));
        const stop = el("button", "sm", "Stop");
        stop.type = "button";
        stop.title = "End the test now: its numbers so far are kept, the dongle goes back to its job";
        stop.disabled = rxSt.busy || locked || a.step === "stopping";
        stop.addEventListener("click", () => rxPost({ action: "stop" }));
        head.append(stop);
        kids.push(head, ...a.halves.map((h) => rxSideBlock(h, false)));
        if (a.running) kids.push(rxSideBlock(a.running, true));
      }
      n.rxLive.replaceChildren(...kids);
    }
    // the calls it captured, while they are kept
    // (#419) where nobody is signed in (the station's own page): only how many, and where to listen
    const skey = rx.samples_at === "hub" ? `hub:${rx.samples_kept || 0}` : rx.samples.map((s) => s.id).join("|");
    if (skey !== rxSt.sampleKey) {
      rxSt.sampleKey = skey;
      const rows = rx.samples.map((s) => {
        const row = el("div", "row rx-sample");
        row.dataset.id = s.id;
        const au = el("audio");
        Object.assign(au, { controls: true, preload: "none", src: `/api/reception/sample?id=${encodeURIComponent(s.id)}` });
        row.append(el("span", "num", fmtTime(s.at, true)), el("span", "", `${s.tg} ${s.name}`),
                   el("span", "dim", `${hms(s.seconds)} · ${s.errors} err`), au, el("span", "dim small rx-left"));
        return row;
      });
      n.rxSamples.replaceChildren(...(rx.samples_at === "hub"
        ? (rx.samples_kept ? [el("div", "dim small", `${plural(rx.samples_kept, "captured call")} · listen from the hub`)] : [])
        : rows));
    }
    for (const s of rx.samples) {
      const row = [...n.rxSamples.children].find((r) => r.dataset.id === s.id);
      if (row) {
        const left = row.querySelector(".rx-left");
        setText(left, hms(s.keep_s - s.age_s));
        left.title = "Deleted in";
      }
    }
    // the past tests
    // Redrawn when it changed, but never under the note being typed (a focused .rx-note-edit); an edit started or
    // ended always redraws, whatever has the focus (a clicked pencil is focused), and the new field gets the focus
    const hkey = JSON.stringify([rx.history, locked, rxSt.editing]);
    const typing = document.activeElement && n.rxHist.contains(document.activeElement)
      && document.activeElement.classList.contains("rx-note-edit");
    if (hkey !== rxSt.histKey && (!typing || rxSt.editing !== rxSt.drawnEditing)) {
      rxSt.histKey = hkey;
      rxSt.drawnEditing = rxSt.editing;
      if (!rx.history.length) n.rxHist.replaceChildren();
      else {
        const t = el("table", "table rx-history"), hr = el("tr"), tb = el("tbody"), thead = el("thead");
        for (const [c, tip] of [["When", ""], ["Target", "The system, and the side of its span"],
                                ["SDR", "The dongle lent, and the job it paused"], ["Time", "Measured, per side"],
                                ["Verdict", "Per side; hover for the hint. Grey: stopped, failed or restored after a crash (hover for why)"],
                                ["Control", "The control channel found, MHz"],
                                ["Decoded", "Share of the time the control channel decoded, and its mean rate"],
                                ["TG hits/h", "Grants per hour on the system's alert talkgroups (hover a cell for which)"],
                                ["Antenna note", "Which antenna, where, pointing where"]]) {
          const th = el("th", "", c);
          th.title = tip;
          hr.append(th);
        }
        for (const h of rx.history) tb.append(rxHistRow(h, rx.systems, locked));
        thead.append(hr);
        t.append(thead, tb);
        n.rxHist.replaceChildren(t);
        const i = rxSt.editing ? n.rxHist.querySelector(".rx-note-edit") : null;
        if (i && document.activeElement !== i) { i.focus(); i.select(); }
      }
    }
  }

  async function rxPost(body) {
    if (rxSt.busy || ro()) return false;
    rxSt.busy = true;
    rxSt.error = "";
    renderReception();
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 20000);
    let ok = false;
    try {
      const r = await fetch("/api/reception", { method: "POST", headers: { "Content-Type": "application/json" },
                                                body: JSON.stringify(body), signal: ctl.signal });
      ok = r.ok;
      if (!r.ok) rxSt.error = ((await r.json().catch(() => ({}))).error) || `refused (${r.status})`;
    } catch (e) {
      rxSt.error = e.name === "AbortError" ? "no answer from the server, try again" : "couldn't reach the server";
    } finally {
      clearTimeout(timer);
      rxSt.busy = false;
      rxSt.key = "";
      rxSt.histKey = "";
      renderReception();
      poll();                                        // the test's new state now, not at the next poll
    }
    return ok;
  }

  async function rxStart() {
    const n = st.n, rx = st.rx;
    const d = rx && rx.dongles.find((x) => x.serial === n.rxSdr.value && !x.refuse);
    const [system, jobsText = ""] = n.rxTarget.value.split("|");
    if (!d || !system || ro()) return;
    const minutes = Number(n.rxTime.value), jobs = jobsText.split(",").filter(Boolean);
    const body = { action: "start", system, jobs, sdr: d.serial, minutes, keep_min: Number(n.rxKeep.value) || 0, note: n.rxNote.value };
    const span = (RX_TIMES[minutes] || "").toLowerCase() + (jobs.length > 1 ? " a side" : "");
    if (d.job !== "Off") {
      const yes = await UI.confirm(`Pause ${d.job} on SDR ${d.name} for the test (${span})? ${d.job} is not heard meanwhile. `
        + "It comes back when the test ends, is stopped or fails, and after a restart.",
        { ok: `Pause ${d.job}`, title: "Reception test", danger: false });
      if (!yes) return;
      body.pause = d.job;
    }
    if (await rxPost(body)) n.rxNote.value = "";
  }

  // ---- the ADS-B receiver (#235): reserved by serial, its decoder's state ------------------------------------------

  function decoderText(a) {
    const d = a.decoder || {}, f = a.forward;
    const parts = [];
    if (!a.installed) parts.push("no decoder on this station (sizeup-adsb is installed by install-linux.sh)");
    else if (!d.state) parts.push("decoder: no word yet");
    else if (d.state === "ok") parts.push(`decoding: ${d.aircraft ?? 0} aircraft, ${d.messages_per_s ?? 0} messages/s`);
    else parts.push(`decoder ${d.state}${d.detail ? `: ${d.detail}` : ""}`);
    // why it failed (#262): the decoder's detail already says the cause and who holds the dongle; an older station
    // sends neither (nothing added then)
    if (d.state !== "ok" && d.holder && !(d.detail || "").includes(d.holder)) parts.push(`held by ${d.holder}`);
    if (a.held_by && !(a.held_by.app === "sizeup" && a.held_by.mode === "adsb") && !d.holder) parts.push(`held by ${a.held_by.app} (${a.held_by.mode})`);
    // the kernel's usbfs limit (#269): 0 = none; any other number is shared by every dongle and can starve readsb
    if (typeof d.usbfs_mb === "number") parts.push(d.usbfs_mb === 0 ? "usbfs: no limit" : `usbfs_memory_mb ${d.usbfs_mb} (0 wanted)`);
    if (d.buffer_kib) parts.push(`readsb USB transfers ${d.buffer_kib} KiB`);
    if (f) parts.push(f.ok ? `to the hub every ${f.every_s} s` : f.error ? `not reaching the hub (${f.error})` : "not sent to the hub yet");
    return parts.join(" · ");
  }

  function renderAdsb() {
    const sdr = st.state && st.state.sdr, box = st.n.adsb;
    const a = sdr && sdr.adsb;
    show(box, !!a && (!!a.serial || !!st.adsbError));
    if (!a) return;
    const d = a.decoder || {};
    const key = JSON.stringify([a.serial, a.name, a.present, d.state, d.detail, d.cause, d.holder, d.tail, d.aircraft, d.messages_per_s, a.held_by,
                                a.forward && [a.forward.ok, a.forward.error, a.forward.every_s], st.adsbBusy, st.adsbError, ro()]);
    if (box.dataset.key === key) return;
    box.dataset.key = key;
    const kids = [];
    if (a.serial) {
      const row = el("div", "adsb-row");
      const who = `SDR ${a.name || a.serial}${a.name && a.name !== a.serial ? ` (serial ${a.serial})` : ""}`
        + (a.present === false ? " · unplugged" : "");
      row.append(el("b", "", "ADS-B receiver (reserved)"), el("span", "", who),
                 el("span", `adsb-state ${d.state === "ok" ? "ok" : d.state && d.state !== "off" ? "bad" : ""}`, decoderText(a)));
      if (d.state !== "ok" && Array.isArray(d.tail) && d.tail.length) row.lastChild.title = `readsb said:\n${d.tail.join("\n")}`;
      const rel = el("button", "mini", "Release");
      rel.type = "button";
      rel.title = "Stop using this dongle for ADS-B (admins)";
      rel.disabled = st.adsbBusy || ro();
      rel.addEventListener("click", () => setAdsb("", a.name || a.serial));
      row.append(rel);
      kids.push(row, el("p", "dim small", `Gain ${a.gain || "auto"}, bias-tee ${a.bias_tee ? "ON (powers the LNA up the coax)" : "off"}`
        + " ([aircraft.receiver] gain / bias_tee in the station's config). Only its decoder uses this dongle."
        + (a.source === "config" ? " Named in the station's config." : "")));
    }
    if (a.serial && d.state !== "ok" && Array.isArray(d.tail) && d.tail.length)     // readsb's last words (#262)
      kids.push(el("p", "dim small adsb-tail", `readsb: ${d.tail.join(" | ")}`));
    if (st.adsbError) kids.push(el("p", "sdr-err", st.adsbError));
    box.replaceChildren(...kids);
  }

  async function setAdsb(serial, name) {
    if (st.adsbBusy || ro()) return;
    const yes = await UI.confirm(serial
      ? `Reserve SDR ${name} for the ADS-B receiver? Whatever it runs now stops. From then on only the ADS-B decoder `
        + "(readsb) uses it: no channel and no auto-assign ever will. Check its bias-tee setting first if its LNA is powered up the coax."
      : `Release SDR ${name} from ADS-B? Its decoder stops. The dongle stays Off and is never given a job by itself `
        + "(it still has the 1090 MHz filter and LNA in front of it).",
      { ok: serial ? "Use for ADS-B" : "Release", title: "ADS-B receiver" });
    if (!yes) return;
    st.adsbBusy = true;
    st.adsbError = "";
    renderAdsb();
    renderSdr();
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 15000);
    try {
      const r = await fetch("/api/adsb-receiver", { method: "POST", headers: { "Content-Type": "application/json" },
                                                   body: JSON.stringify({ sdr: serial, confirm: true }), signal: ctl.signal });
      if (!r.ok) st.adsbError = ((await r.json().catch(() => ({}))).error) || `refused (${r.status})`;
    } catch (e) {
      st.adsbError = e.name === "AbortError" ? "no answer from the server, try again" : "couldn't reach the server";
    } finally {
      clearTimeout(timer);
      st.adsbBusy = false;
      renderAdsb();
      renderSdr();
    }
  }

  async function setSdrMode(mode, serial, confirm) {
    if (st.sdrBusy || ro()) return;
    st.sdrBusy = true;
    st.sdrError = "";
    renderSdr();
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 15000);      // never leave the switches disabled
    try {
      const r = await fetch("/api/mode", { method: "POST", headers: { "Content-Type": "application/json" },
                                           body: JSON.stringify({ mode, ...(serial ? { sdr: serial } : {}), ...(confirm ? { confirm: true } : {}) }),
                                           signal: ctl.signal });
      if (!r.ok) {
        const why = ((await r.json().catch(() => ({}))).error) || `switch refused (${r.status})`;
        // a fire job's dongle to another P25 system's job (#409): the server asks, the person says so, sent again
        if (!confirm && why.startsWith("confirm: ")) {
          clearTimeout(timer);
          st.sdrBusy = false;
          if (await UI.confirm(why.slice(9), { ok: `Give it to ${mode}`, danger: true })) return setSdrMode(mode, serial, true);
          return renderSdr();
        }
        st.sdrError = why;
      }
    } catch (e) {
      st.sdrError = e.name === "AbortError" ? "no answer from the server, try again" : "couldn't reach the server";
    } finally {
      clearTimeout(timer);
      st.sdrBusy = false;
      renderSdr();
    }
  }

  // ---- antenna groups (sizeup/radio/groups.py) --------------------------------------------------------------------
  // One line per group: its lock badge, its dongles there now, its jobs in priority order (a job without a dongle in
  // the warning colour). An admin edits one at a time inline: name, dongles, jobs ordered with the arrows. The whole
  // list goes to POST /api/antenna-groups (the hub sends it to the station, which refuses what doesn't fit now).

  const ag = { edit: null, busy: false, error: "", key: "" };
  if (window.StaleTab) StaleTab.editing("antenna-groups", () => !!ag.edit);          // #1042

  function agSdrName(sdr, s) {
    const o = ((sdr && sdr.sdrs) || []).find((d) => d.serial === s);
    return o ? o.name || o.serial : s;
  }

  function renderGroups() {
    const sdr = st.state && st.state.sdr, box = st.n.ag;
    if (!box) return;
    show(box, !!(sdr && sdr.shared));
    if (!sdr || !sdr.shared) return;
    const groups = sdr.groups || [];
    // the group being edited, by its name (the list may change under the editor: another admin, the hub)
    if (ag.edit && ag.edit.was !== null) {
      const k = groups.findIndex((g) => g.name === ag.edit.was);
      if (k < 0) { ag.edit = null; ag.error = "the group changed elsewhere: edit it again"; } else ag.edit.i = k;
    }
    const key = JSON.stringify([groups, ag.edit, ag.busy, ag.error, ro(), (sdr.sdrs || []).map((d) => [d.serial, d.name]), sdr.modes]);
    if (key === ag.key) return;
    // never rebuilt under the person's typing: the name field keeps its focus and caret
    if (ag.edit && box.contains(document.activeElement) && document.activeElement.tagName === "INPUT") return;
    ag.key = key;
    const kids = [];
    groups.forEach((g, i) => {
      if (ag.edit && ag.edit.i === i) { kids.push(agEditor(sdr, groups)); return; }
      const line = el("div", "ag-line");
      const badge = el("span", "pill sdr-grp");
      badge.append(...(window.Icon ? [Icon("lock", "sm")] : []), g.name);
      badge.title = `Antenna group ${g.name}: ${g.sdrs.map((s) => agSdrName(sdr, s)).join(", ")}`;
      const n = (g.usable || []).length;
      const sd = el("span", n < g.sdrs.length ? "ag-sdrs warn" : "ag-sdrs dim", `${n}/${g.sdrs.length} SDRs`);
      sd.title = g.sdrs.map((s) => `${agSdrName(sdr, s)}: ${(g.usable || []).includes(s) ? "running" : "gone, held or lent"}`).join("\n");
      const jobs = el("span", "ag-jobs");
      g.jobs.forEach((j, k) => {
        if (k) jobs.append(el("span", "dim", " › "));
        const off = (g.short || []).includes(j), parked = (g.parked || []).includes(j);
        const t = el("span", off ? "warn" : parked ? "dim" : "", parked ? `${j} (parked)` : j);
        if (off) t.title = `${j}: not running (its dongle is gone and no lower job's dongle could take it)`;
        if (parked) t.title = `${j}: parked (off on purpose): no warning, never started by a fallback`;
        jobs.append(t);
      });
      jobs.title = "Priority order: with a dongle gone, the higher jobs run";
      line.append(badge, sd, jobs);
      if (!ro()) {
        const ed = el("button", "sm quiet", "Edit");
        ed.type = "button";
        ed.disabled = ag.busy || !!ag.edit;
        ed.addEventListener("click", () => { ag.edit = { i, was: g.name, name: g.name, sdrs: [...g.sdrs], jobs: [...g.jobs], parked: [...(g.parked || [])] }; ag.error = ""; renderGroups(); });
        line.append(ed);
      }
      kids.push(line);
    });
    if (ag.edit && ag.edit.i === -1) kids.push(agEditor(sdr, groups));
    if (!ro() && !ag.edit) {
      const add = el("button", "sm quiet ag-add", "+ Antenna group");
      add.type = "button";
      add.title = "Lock dongles on one antenna feed to the jobs it carries";
      add.disabled = ag.busy;
      add.addEventListener("click", () => { ag.edit = { i: -1, was: null, name: "", sdrs: [], jobs: [], parked: [] }; ag.error = ""; renderGroups(); });
      kids.push(add);
    }
    if (ag.error && !ag.edit) kids.push(el("div", "sdr-err", ag.error));
    box.replaceChildren(...kids);
  }

  function agEditor(sdr, groups) {
    const e = ag.edit, others = groups.filter((_g, k) => k !== e.i);
    const takenSdr = new Set(others.flatMap((g) => g.sdrs)), takenJob = new Set(others.flatMap((g) => g.jobs));
    const form = el("div", "ag-edit");
    const name = el("input", "sm ag-name");
    Object.assign(name, { type: "text", value: e.name, maxLength: 24, placeholder: "Name (e.g. UHF)", autocomplete: "off", spellcheck: false });
    name.setAttribute("aria-label", "Group name");
    name.addEventListener("input", () => { e.name = name.value; });
    const sdrs = el("div", "ag-pick");
    sdrs.append(el("span", "dim", "SDRs"));
    const known = sdr.sdrs || [];        // (a member not shown now, unplugged and Off, can still be taken out)
    for (const d of [...known, ...e.sdrs.filter((s) => !known.some((x) => x.serial === s)).map((s) => ({ serial: s, mode: "unplugged" }))]) {
      if (takenSdr.has(d.serial)) continue;
      const l = el("label", "ag-chk");
      const c = el("input");
      c.type = "checkbox";
      c.checked = e.sdrs.includes(d.serial);
      c.addEventListener("change", () => { e.sdrs = c.checked ? [...e.sdrs, d.serial] : e.sdrs.filter((s) => s !== d.serial); });
      l.title = `${d.serial}${d.product ? `, ${d.product}` : ""} · now ${d.mode}`;
      l.append(c, ` ${d.name || d.serial}`);
      sdrs.append(l);
    }
    const jobs = el("ol", "ag-order");
    e.jobs.forEach((j, k) => {
      const li = el("li", "ag-job");
      const mv = (d) => { const t = e.jobs.slice(); [t[k], t[k + d]] = [t[k + d], t[k]]; e.jobs = t; ag.key = ""; renderGroups(); };
      const up = el("button", "sm quiet", "↑"), dn = el("button", "sm quiet", "↓"), x = el("button", "sm quiet", "✕");
      // (#637) parked: off on purpose (a fireground left off for coverage): no warning, never started by a fallback
      const parked = (e.parked || []).includes(j);
      const pk = el("button", `sm quiet ag-park${parked ? " active" : ""}`, parked ? "Parked" : "Park");
      pk.setAttribute("aria-pressed", String(parked));
      pk.title = parked ? `${j} is off on purpose: click to unpark` : `Keep ${j} off on purpose: no warning, never started by a fallback`;
      pk.addEventListener("click", () => { e.parked = parked ? e.parked.filter((y) => y !== j) : [...(e.parked || []), j]; ag.key = ""; renderGroups(); });
      for (const b of [up, dn, x, pk]) b.type = "button";
      pk.hidden = !parked && (sdr.no_park || []).includes(j);    // the county's and paging: never parked (fire coverage)
      up.disabled = k === 0;
      dn.disabled = k === e.jobs.length - 1;
      up.setAttribute("aria-label", `${j} up`);
      dn.setAttribute("aria-label", `${j} down`);
      x.setAttribute("aria-label", `Remove ${j}`);
      up.addEventListener("click", () => mv(-1));
      dn.addEventListener("click", () => mv(1));
      x.addEventListener("click", () => { e.jobs = e.jobs.filter((y) => y !== j); e.parked = (e.parked || []).filter((y) => y !== j); ag.key = ""; renderGroups(); });
      li.append(el("span", parked ? "dim" : "", `${k + 1}. ${j}`), up, dn, pk, x);
      jobs.append(li);
    });
    const add = el("select", "sm ag-addjob");
    add.setAttribute("aria-label", "Add a job");
    add.append(new Option("+ Job", ""));
    for (const m of (sdr.modes || []).filter((m) => m !== "Off" && !takenJob.has(m) && !e.jobs.includes(m))) add.append(new Option(m, m));
    add.addEventListener("change", () => { if (add.value) { e.jobs = [...e.jobs, add.value]; ag.key = ""; renderGroups(); } });
    const btns = el("div", "row");
    const save = el("button", "sm primary", "Save"), cancel = el("button", "sm quiet", "Cancel");
    for (const b of [save, cancel]) { b.type = "button"; b.disabled = ag.busy; }
    save.addEventListener("click", () => {
      const g = { name: e.name.trim(), sdrs: e.sdrs, jobs: e.jobs, parked: (e.parked || []).filter((j) => e.jobs.includes(j)) };
      const all = groups.map((x) => ({ name: x.name, sdrs: x.sdrs, jobs: x.jobs, parked: x.parked || [] }));
      if (e.i === -1) all.push(g); else all[e.i] = g;
      postGroups(all);
    });
    cancel.addEventListener("click", () => { ag.edit = null; ag.error = ""; renderGroups(); });
    btns.append(save, cancel);
    if (e.i !== -1) {
      const del = el("button", "sm danger-quiet", "Delete");
      del.type = "button";
      del.disabled = ag.busy;
      del.addEventListener("click", async () => {
        if (await UI.confirm(`Delete antenna group ${groups[e.i].name}? Its dongles and jobs are free again.`, { ok: "Delete", danger: true })) {
          postGroups(groups.filter((_g, k) => k !== e.i).map((x) => ({ name: x.name, sdrs: x.sdrs, jobs: x.jobs, parked: x.parked || [] })));
        }
      });
      btns.append(del);
    }
    form.append(name, sdrs, el("div", "dim small", "Jobs, highest priority first"), jobs, add, btns);
    if (ag.error) form.append(el("div", "sdr-err", ag.error));
    return form;
  }

  async function postGroups(groups, confirm) {    // confirm: the station's ask, word for word, as confirmed
    if (ag.busy || ro()) return;
    ag.busy = true;
    ag.error = "";
    ag.key = "";
    renderGroups();
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 15000);
    try {
      const r = await fetch("/api/antenna-groups", { method: "POST", headers: { "Content-Type": "application/json" },
                                                     body: JSON.stringify({ groups, ...(confirm ? { confirm } : {}) }),
                                                     signal: ctl.signal });
      if (r.ok) ag.edit = null;
      else {
        const why = ((await r.json().catch(() => ({}))).error) || `refused (${r.status})`;
        // a save that stops a running fire job, or ranks fire jobs against the pinned order: the person says so to
        // that very ask; if the station's ask changed meanwhile (a dongle dropped) it comes back and is asked again
        if (why.startsWith("confirm: ") && why.slice(9) !== confirm) {
          clearTimeout(timer);
          ag.busy = false;
          const ask = why.slice(9);
          if (await UI.confirm((confirm ? "Changed since: " : "") + ask, { ok: "Save anyway", danger: true })) return postGroups(groups, ask);
          ag.key = "";
          return renderGroups();
        }
        ag.error = why;
      }
    } catch (e) {
      ag.error = e.name === "AbortError" ? "no answer from the server, try again" : "couldn't reach the server";
    } finally {
      clearTimeout(timer);
      ag.busy = false;
      ag.key = "";
      renderGroups();
    }
  }

  function renderStorage() {
    const s = st.state && st.state.storage;
    if (!s) return setText(st.n.storage, "");
    const mb = s.bytes / 1e6;
    const size = mb >= 1000 ? `${(mb / 1000).toFixed(1)} GB` : `${mb < 10 ? mb.toFixed(1) : Math.round(mb)} MB`;
    const age = s.oldest_audio ? (Date.now() / 1000 - s.oldest_audio) / 3600 : null;
    const oldest = age == null ? "no audio" : `oldest ${age < 1 ? Math.round(age * 60) + " min" : age.toFixed(1) + " h"}`;
    setText(st.n.storage, `Disk: ${size}, ${oldest}, audio kept ${s.audio_hours} h, text ${s.history_hours} h`);
    st.n.storage.title = `${s.audio_files} audio files` + (s.deleted ? `, ${s.deleted} removed at the last cleanup` : "");
  }

  // ---- the paged incident: two clicks to close (a stray tap must not close a working incident) -----------

  function renderIncident() {
    const inc = ((st.state && st.state.incidents) || []).find((i) => i.status === "active");
    const n = st.n;
    if (!inc) {
      if (n.inc.dataset.id !== "") { n.inc.dataset.id = ""; n.inc.replaceChildren(el("span", "dim", "None")); }
      st.closing = null;
      return;
    }
    const g = inc.geo;               // a location the page doesn't confirm is said so (#176)
    const where = (g && g.label && (g.confirmed === false ? `${inc.location || g.label} (location unconfirmed)` : g.label))
      || inc.location || "No location";
    const sig = JSON.stringify([inc.id, inc.incident_type, where, inc.opened, st.closing === inc.id]);
    if (n.inc.dataset.id !== sig) {
      n.inc.dataset.id = sig;
      setText(n.close, st.closing === inc.id ? "Confirm close" : "Close");
      n.close.classList.toggle("danger", st.closing === inc.id);
      n.inc.replaceChildren(el("b", "", inc.incident_type || "Unknown"), el("span", "", where),
                            el("span", "dim", `since ${fmtTime(inc.opened)}`), el("span", "spacer"), n.close);
    }
    n.close.dataset.id = inc.id;
    n.close.disabled = typeof canDo === "function" && !canDo("dispatch");
  }
  async function closeIncident() {
    const id = st.n.close.dataset.id;
    if (!id || st.n.close.disabled) return;
    if (st.closing !== id) {
      st.closing = id;
      clearTimeout(st.closeTimer);
      st.closeTimer = setTimeout(() => { st.closing = null; renderIncident(); }, 5000);
      return renderIncident();
    }
    clearTimeout(st.closeTimer);
    st.closing = null;
    st.n.close.disabled = true;
    try {
      const r = await fetch(`/api/incident/${encodeURIComponent(id)}/close`, { method: "POST" });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
    } catch (err) {
      UI.toast(`Close failed: ${err.message}`, "err");
    }
    poll();
  }

  // ---- re-run speech-to-text ----------------------------------------------------------------------------

  function renderRerun() {
    const r = st.state && st.state.rerun;
    st.n.rerun.disabled = (r && r.pending > 0) || st.rerunBusy || ro();
    setText(st.n.rerunMsg, st.rerunMsg || (!r ? "" : r.pending > 0 ? `Re-run ${r.done}/${r.total}` + (r.changed ? `, ${r.changed} changed` : "")
      : r.total ? `Last: ${r.done} done, ${r.changed} changed` + (r.failed ? `, ${r.failed} failed` : "") : ""));
  }

  async function rerunAll() {
    if (ro()) return;
    const hours = (st.state && st.state.storage && st.state.storage.audio_hours) || 12;
    if (!(await UI.confirm(`Re-transcribe every recording on disk (last ${hours} h)? Live traffic goes first.`,
      { ok: "Re-run all", danger: false }))) return;
    st.rerunBusy = true;
    st.rerunMsg = "";
    renderRerun();
    let n = null;
    try {
      const r = await fetch("/api/retranscribe", { method: "POST", headers: { "Content-Type": "application/json" },
                                                   body: JSON.stringify({ all: true }) });
      n = r.ok ? (await r.json()).queued : null;
    } catch (_) { /* n stays null */ }
    st.rerunBusy = false;
    st.rerunMsg = n === null ? "Re-run failed" : n === 0 ? "Nothing to re-run" : "";
    renderRerun();
  }

  // ---- talkgroups: Record / Main, one at a time or a whole section --------------------------------------
  // state.talkgroups is the truth. A switch shows at once (pending) until a push agrees, or 8 s. Every talkgroup is
  // its source ("p25:mrrs:9211"): its row, what is pending on it, what is sent (POST /api/talkgroup {source}).

  function talkgroups() {
    const rows = ((st.state && st.state.talkgroups) || []).map((r) => {
      const other = isOther(r), c = chan(r.key || `tg:${r.tg}`);
      if (other) c.transcribe = r.tier === "alert" || r.tier === "text";      // its tier says (#409)
      // Alerts: another system's alert tier; the county's have none (null: the intel packs', sizeup/tiers.py)
      const alerts = other ? r.tier === "alert" : null;
      // Main: the county's is its own; another system's means Our calls only (the hub's `ours`)
      return { ...r, ...c, tier_set: other, src: srcOf(r), ckey: r.key || `tg:${r.tg}`, record: r.record, alerts,
               ...(other ? { main: !!r.ours } : {}) };
    });
    return st.pending.size ? rows.map((r) => (st.pending.has(r.src) ? { ...r, ...st.pending.get(r.src).vals, pending: true } : r)) : rows;
  }
  // Channel choices (sizeup/channels.py): the default (AWS for [stt] aws_channels, no text for [stt] record_only),
  // what is saved, what was just clicked.
  // A channel's default engine (sizeup/channels.py defaults, #896): the [stt] aws_channels pinned AWS, a context or
  // neighbour talkgroup (another system's, or a county one not Main) Auto · background, the rest its own station
  function dfltEngine(key) {
    const c = (st.state && st.state.channels) || {};
    if ((c.aws_channels || []).includes(key)) return "pin:aws";
    if (key.startsWith("p25:")) return "auto_bg";
    if (key.startsWith("tg:")) {
      const r = ((st.state && st.state.talkgroups) || []).find((x) => (x.key || `tg:${x.tg}`) === key);
      if (r && !r.main) return "auto_bg";
    }
    return "local";
  }
  function chan(key) {
    const c = (st.state && st.state.channels) || {};
    const p = { record: true, transcribe: !(c.record_only || []).includes(key),
                engine: dfltEngine(key),
                ...((c.prefs || {})[key] || {}) };
    const q = st.cpending.get(key);
    if (q) Object.assign(p, q.vals, { cpending: true });
    if (p.engine === "aws") p.engine = "pin:aws";              // (#896: an "aws" not migrated yet is pinned AWS)
    // past the limit: the reserve channels keep AWS; police past its own limit: Local (radio-intel PR 3)
    const aws = (c.aws_ok || (c.aws_reserve || []).includes(key)) && !(c.aws_deny || []).includes(key);
    const own = !["local", "aws", "both"].includes(p.engine);    // the selector's: their own fallbacks
    p.effective = !p.transcribe ? "off" : p.engine === "local" || own || aws ? p.engine : "local";
    return p;
  }
  function fmRows() {
    const c = (st.state && st.state.channels) || {};
    return (c.fm || []).map((f) => ({ key: `ch:${f.key}`, chan: f.key, name: f.key, kind: f.kind, mhz: f.mhz, schedule: f.schedule || "", fm: true, ...chan(f.key),
                                      // its Main switch (Our calls; the hub's settings radio_main): none without a CAD
                                      main: f.key in st.fmMain ? st.fmMain[f.key] : f.main }));
  }
  function settle() {
    const now = Date.now(), by = new Map(((st.state && st.state.talkgroups) || []).map((r) => [srcOf(r), isOther(r)
      ? { ...r, transcribe: r.tier === "alert" || r.tier === "text", alerts: r.tier === "alert", main: !!r.ours } : r]));
    for (const [src, p] of st.pending) {
      const r = by.get(src);
      if (!r || now > p.until || Object.entries(p.vals).every(([k, v]) => r[k] === v)) st.pending.delete(src);
    }
    const c = (st.state && st.state.channels) || {};
    for (const [key, p] of st.cpending) {
      const saved = { record: true, transcribe: !(c.record_only || []).includes(key),
                      engine: dfltEngine(key),
                      ...((c.prefs || {})[key] || {}) };
      if (saved.engine === "aws") saved.engine = "pin:aws";     // (#896, as chan() shows it)
      if (now > p.until || Object.entries(p.vals).every(([k, v]) => saved[k] === v)) st.cpending.delete(key);
    }
  }
  function mark(src, field, value) {
    const p = st.pending.get(src) || { vals: {} };
    p.vals[field] = value;
    p.until = Date.now() + PENDING_MS;
    st.pending.set(src, p);
  }
  function unmark(src, field) {
    const q = st.pending.get(src);
    if (q) { delete q.vals[field]; if (!Object.keys(q.vals).length) st.pending.delete(src); }
  }
  async function post(path, body) {
    const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    let j = null;
    try { j = await r.json(); } catch (_) { /* not JSON */ }
    if (!r.ok || !j || j.ok === false) throw new Error((j && j.error) || `HTTP ${r.status}`);
  }
  const FIELD_NAME = { record: "Record", main: "Main", transcribe: "Transcribe", alerts: "Alerts", tier: "Activity only" };
  async function setTalkgroup(r, field, value, also = [], extra = {}) {
    mark(r.src, field, value);
    for (const f of also) mark(r.src, f, value);         // what the chain turns on or off with it (another system's)
    st.error = "";
    renderTalkgroups();
    try {
      // by its source, never its number alone (a bare number is the county's: an "Unknown" card, #409)
      await post("/api/talkgroup", r.source ? { source: r.source, [field]: value, ...extra } : { tg: r.tg, [field]: value, ...extra });
    } catch (err) {
      for (const f of [field, ...also]) unmark(r.src, f);
      st.error = `Couldn't change ${FIELD_NAME[field] || field} for ${r.name}: ${err.message}`;
    }
    renderTalkgroups();
  }
  // Another system's talkgroup: its switches are its tier (#409, sizeup/tiers.py from_switches, on the server). The
  // chain: Alerts needs Transcribe, Transcribe needs Record; turning one on turns on what it needs, turning one off
  // turns off what needs it. Record on is Record only (`record`): sent with Transcribe off, so its file's tier
  // (TalkgroupPrefs.set restores it for Record alone: the API, a whole section) never turns on Transcribe or Alerts
  // behind the tap. Encrypted: activity only (on) or off, never recorded.
  const CHAIN_ON = { alerts: ["transcribe", "record"], transcribe: ["record"], record: [] };
  const CHAIN_OFF = { record: ["transcribe", "alerts"], transcribe: ["alerts"], alerts: [] };
  function setOther(r, field) {
    if (field === "activity") return r.encrypted ? setTalkgroup(r, "tier", r.tier === "activity" ? "off" : "activity") : null;
    if (field === "main") return r.encrypted || r.tier === "activity" ? null : setTalkgroup(r, "main", !r.main);
    if (r.encrypted || !CHAIN_ON[field]) return null;
    const next = !r[field];
    if (field === "record" && next) return setTalkgroup(r, "record", true, [], { transcribe: false });
    return setTalkgroup(r, field, next, (next ? CHAIN_ON : CHAIN_OFF)[field].filter((f) => r[f] !== next));
  }
  // An FM / airband channel's Main switch (Our calls everywhere): the hub's settings radio_main, admins, audited
  async function setFmMain(key, label) {
    const cur = fmRows().find((x) => x.chan === key);
    if (!cur || cur.main === undefined || !st.mainApi || key in st.fmMain) return;      // (one at a time)
    st.fmMain[key] = !cur.main;
    st.error = "";
    renderTalkgroups();
    try {
      await st.mainApi.save(key, !cur.main);
      await poll();
    } catch (err) {
      st.error = `Couldn't change Main for ${label}: ${err.message}`;
    }
    delete st.fmMain[key];
    renderTalkgroups();
  }
  async function setChannel(key, field, value, label) {
    const q = st.cpending.get(key) || { vals: {} };
    q.vals[field] = value;
    q.until = Date.now() + PENDING_MS;
    st.cpending.set(key, q);
    st.error = "";
    renderTalkgroups();
    try {
      await api("POST", "/api/cad/settings/channels", { action: "set", key, [field]: value,
                                                        operator: typeof operator === "function" ? operator() : "" });
      poll();
    } catch (err) {
      const p = st.cpending.get(key);
      if (p) { delete p.vals[field]; if (!Object.keys(p.vals).length) st.cpending.delete(key); }
      st.error = `Couldn't change ${field === "engine" ? "Engine" : field === "transcribe" ? "Transcribe" : "Record"} for ${label}: ${err.message}`;
    }
    renderTalkgroups();
  }
  async function setEngineMany(keys, engine, label) {
    for (const key of keys) {
      const q = st.cpending.get(key) || { vals: {} };
      q.vals.engine = engine;
      q.until = Date.now() + PENDING_MS;
      st.cpending.set(key, q);
    }
    st.error = "";
    renderTalkgroups();
    try {
      await api("POST", "/api/cad/settings/channels", { action: "set_many", keys, engine,
                                                        operator: typeof operator === "function" ? operator() : "" });
      poll();
    } catch (err) {
      for (const key of keys) st.cpending.delete(key);
      st.error = `Couldn't change Engine for ${label}: ${err.message}`;
    }
    renderTalkgroups();
  }
  function onEngine(e) {
    const g = e.target.closest("select.tg-geng");
    if (g) {
      if (!g.value || g.disabled || ro()) return;
      const keys = JSON.parse(g.dataset.keys || "[]");
      if (keys.length) setEngineMany(keys, g.value, g.dataset.group || "the group");
      g.value = "";
      return;
    }
    const s = e.target.closest("select.tg-eng");
    if (!s || s.disabled || ro()) return;
    const li = s.closest(".tg-row"), key = li.dataset.ckey;
    setChannel(key, "engine", s.value, li.dataset.label || key);
  }
  function systemLabel(name) {
    const sys = ((st.state && st.state.p25_systems) || []).find((x) => x.name === name);
    return sys ? sys.label : String(name || "").toUpperCase();
  }
  // The other P25 systems (state.p25_systems) and the tiers' retention (state.channels.tiers): one line each
  function renderSystems() {
    const n = st.n, sys = (st.state && st.state.p25_systems) || [], t = ((st.state && st.state.channels) || {}).tiers;
    const jobs = (x) => x.jobs.map((j) => `${j.job}${j.sdr ? ` on ${j.sdr}` : ""}`).join(", ");
    setText(n.systems, sys.map((x) => `${x.label}: ${x.state !== "ok" && x.hold_until ? `held to ${fmtTime(x.hold_until)}` : x.state}`
      + (x.cc && x.cc.rate != null ? ` · control ${x.cc.rate}/s` : "")
      + (x.unknown && x.unknown.length ? ` · ${x.unknown.length} unknown TG${x.unknown.length === 1 ? "" : "s"}` : "")
      + (x.encrypted && x.encrypted.length ? ` · encrypted last ${fmtTime(x.encrypted[0].at)}` : "")
      + (x.watched || []).filter((w) => w.encrypted).map((w) => ` · TG ${w.tg} encrypted ×${w.encrypted}`).join("")).join(" · "));
    // a watched talkgroup's grants by what became of them (systems.Activity): no traffic told from traffic not recorded
    const watched = (x) => (x.watched && x.watched.length ? `\nWatched since ${fmtTime(x.watched[0].since)}: ` + x.watched.map((w) => {
      const rest = w.grants - w.recording - w.encrypted;
      return `${w.tg} ${w.name}: ${w.grants} grants, ${w.recording} recorded, ${w.encrypted} encrypted${rest > 0 ? `, ${rest} not recorded` : ""}`;
    }).join("; ") : "");
    // the split patch's counts (#647, systems.Activity): would split (log) / splits (on), ID flips, aliases, of its calls
    const split = (x) => {
      const p = x.split;
      if (!p || !(p.calls || p.would || p.split || p.flip || p.alias)) return "";
      const cut = p.split ? `${p.split} splits` : `${p.would} would split`;
      return `\nSplit since ${fmtTime(p.since)}: ${cut}, ${p.flip} ID flips, ${p.alias} aliases, in ${p.calls} calls`
        + (p.calls ? ` (${Math.min(100, (100 * p.cut) / p.calls).toFixed(1)}%)` : "");
    };
    n.systems.title = sys.map((x) => `${x.title}\n${jobs(x)}\n${x.detail || ""}`
      + (x.unknown && x.unknown.length ? "\nNot in its talkgroups file: " + x.unknown.slice(0, 20).map((u) => `${u.tg} ×${u.count}`).join(", ") : "")
      + watched(x) + split(x)).join("\n\n");
    show(n.systems, sys.length > 0);
    const hours = (st.state && st.state.storage && st.state.storage.audio_hours) || 12;
    const keep = (r) => (r.keep_days ? `${r.keep_days} d` : `${hours} h`);
    setText(n.tiers, t && sys.length ? "Audio kept: " + t.storage.tiers.map((r) => `${r.label} ${keep(r)}`).join(" · ")
      + ` · ≈ ${t.storage.mb} MB ($${t.storage.usd_month.toFixed(2)}/mo)` : "");
    if (t) n.tiers.title = "Expected storage, from the last 7 days of audio per tier.\n" + t.storage.tiers.map((r) => `${r.label}: ${Math.round(r.s_per_day / 60)} min/day, ${r.mb} MB`).join("\n");
    show(n.tiers, !!(t && sys.length));
  }
  async function setGroup(group, record) {       // a county section (another system's: a tier each, no switch)
    const rows = ((st.state && st.state.talkgroups) || []).filter((r) => !isOther(r) && (r.group || "") === group
                                                                     && !(record && r.encrypted));
    for (const r of rows) mark(srcOf(r), "record", record);
    st.error = "";
    renderTalkgroups();
    try {
      await post("/api/talkgroup-group", { group: group || "Unknown", record });
    } catch (err) {
      for (const r of rows) unmark(srcOf(r), "record");
      st.error = `Couldn't change Record for ${groupName(group)}: ${err.message}`;
    }
    renderTalkgroups();
  }
  function onSwitch(e) {
    const b = e.target.closest("button.sw");
    if (!b || b.disabled || (ro() && b.dataset.field !== "main")) return;
    if (b.classList.contains("gsw")) return setGroup(b.dataset.group, !b.classList.contains("on"));
    const li = b.closest(".tg-row");
    const other = li.dataset.fm !== "1" && talkgroups().find((x) => x.src === li.dataset.source && x.tier_set);
    if (other) return setOther(other, b.dataset.field);    // another system's: the switches are its tier
    if (li.dataset.fm === "1" && b.dataset.field === "main") return setFmMain(li.dataset.ckey, li.dataset.label || li.dataset.ckey);
    if (b.dataset.field === "transcribe" || li.dataset.fm === "1") {
      const key = li.dataset.ckey, cur = li.dataset.fm === "1" ? fmRows().find((x) => x.chan === key) : chan(key);
      if (!cur) return;
      return setChannel(key, b.dataset.field, !cur[b.dataset.field], li.dataset.label || key);
    }
    const src = li.dataset.source;
    const r = talkgroups().find((x) => x.src === src);
    if (!r || r.tier_set || !["record", "main"].includes(b.dataset.field)) return;   // the county's: no Alerts of its own
    const field = b.dataset.field, next = !r[field];
    if (field === "record" && next && r.encrypted && st.confirm !== src) {   // two taps: an encrypted talkgroup records noise
      clearTimeout(st.confirmTimer);
      st.confirm = src;
      st.confirmTimer = setTimeout(() => { st.confirm = null; renderTalkgroups(); }, 6000);
      return renderTalkgroups();
    }
    clearTimeout(st.confirmTimer);
    st.confirm = null;
    setTalkgroup(r, field, next);
  }

  function heardText(r) {
    if (!r.count && !r.last) return "Not heard";
    const n = `${r.count} call${r.count === 1 ? "" : "s"}`;
    return r.last ? `${n}, last ${fmtTime(r.last)}` : n;
  }
  function setSwitch(b, on, label) {
    b.classList.toggle("on", on);
    b.setAttribute("aria-checked", String(on));
    setText(b.lastChild, label);
  }
  function switchButton(field) {
    const b = el("button", "sw");
    b.type = "button";
    if (field) b.dataset.field = field;
    b.setAttribute("role", "switch");
    b.append(el("i", "knob"), el("span", "lbl"));
    return b;
  }

  function engineSelect() {
    const sel = el("select", "tg-eng sm");
    sel.setAttribute("aria-label", "Speech-to-text engine");
    return sel;
  }
  // The options: the hub's, each with its live state ("gpu-pc · gaming", "AWS · $12 left"), else the static list.
  function engineOptions() {
    const e = ((st.state && st.state.channels) || {}).engines;
    return e && Array.isArray(e.options) && e.options.length ? e.options
      : ENGINES.map(([value, label]) => ({ value, label, state: "", ok: true, title: "", legacy: LEGACY_ENGINES.has(value) }));
  }
  // The Auto suggested for a channel (#875): priority for pages, firegrounds, the airband, Fire/EMS main talkgroups and
  // police alert talkgroups; background for the rest (context, neighbours)
  function suggestedAuto(r) {
    if (r.fm) return "auto";
    if (r.tier_set) return r.tier === "alert" ? "auto" : "auto_bg";
    const svc = chosenService(r) || autoService(r);
    return r.main || svc === "fire" || svc === "ems" ? "auto" : "auto_bg";
  }
  // One row's select: the options (legacy only on a row set to it; a pinned engine gone: kept, said so), greyed when
  // not available now (still selectable), the suggested Auto marked
  function fillEngines(sel, r) {
    const opts = engineOptions().filter((o) => !o.legacy || o.value === r.engine);
    if (!opts.some((o) => o.value === r.engine)) opts.push({ value: r.engine, label: r.engine.replace(/^pin:(station:)?/, ""), state: "gone", ok: false, title: "Not connected to the hub now" });
    const sug = suggestedAuto(r);
    const sig = JSON.stringify([opts, sug]);
    if (sel.dataset.sig !== sig) {
      sel.replaceChildren(...opts.map((o) => {
        const op = new Option(`${o.label}${o.state ? ` · ${o.state}` : ""}${o.value === sug ? " ★" : ""}`, o.value);
        op.className = o.ok === false ? "off" : "";
        op.title = (o.title || "") + (o.value === sug ? `${o.title ? "\n" : ""}Suggested for this channel` : "");
        return op;
      }));
      sel.dataset.sig = sig;
    }
    if (sel.value !== r.engine) sel.value = r.engine;
    const cur = opts.find((o) => o.value === r.engine);
    sel.classList.toggle("off", !!cur && cur.ok === false);
    return cur;
  }
  function channelNote(r) {
    const c = (st.state && st.state.channels) || {};
    if (!r.record) return "";
    if (!r.transcribe) return "not transcribed";
    if (["aws", "both"].includes(r.engine) && r.effective === "local") return `AWS off: local${c.aws_why ? ` (${c.aws_why})` : ""}`;
    const o = engineOptions().find((x) => x.value === r.engine);
    if (o && o.ok === false && r.engine !== "local") return `${o.label} ${o.state}: next in order`;
    return "";
  }

  function renderSync() {
    const c = (st.state && st.state.channels) || {}, n = st.n;
    const sy = c.sync || {}, a = c.aws || {};
    setText(n.sync, sy.detail || "");
    n.sync.className = `small rc-sync ${sy.state || ""}`;
    show(n.sync, !!sy.detail);
    let cost = "";
    if (a.enabled) {
      cost = `AWS this month: ${Math.round(a.minutes || 0)} min ≈ $${(a.usd || 0).toFixed(2)} of $${a.limit_usd} limit`;
      const pd = a.context;
      if (pd && (pd.minutes || pd.limit_usd)) cost += ` · PD ${Math.round(pd.minutes || 0)} min ≈ $${(pd.usd || 0).toFixed(2)} of $${pd.limit_usd}`;
      if (!a.ok && a.why) cost += ` · ${a.why}`;
      const per = (ch) => Object.entries(ch || {}).map(([k, v]) => `${k} ${Math.round(v.minutes)} min $${v.usd.toFixed(2)}`).join(", ");
      n.cost.title = `${a.streams || 0} streams, ${Math.round((a.audio_s || 0) / 60)} min of audio sent in ${a.month}; `
        + `billed per second at $${a.price_per_min}/min. Open now: ${a.streams_open || 0}.`
        + (per(a.channels) ? `\nBy channel: ${per(a.channels)}` : "") + (pd && per(pd.channels) ? `\nPD: ${per(pd.channels)}` : "")
        + (a.last_error ? `\nLast AWS error: ${a.last_error}` : "");
    } else if (a.where === "hub") {
      cost = "AWS runs on the hub: its cost and limit are shown there";
      n.cost.title = c.aws_ok ? "The hub can take AWS audio now" : `The hub can't take AWS audio now: ${c.aws_why || "?"}`;
    } else {
      cost = "AWS isn't set up here: every channel uses the local model";
      n.cost.title = c.aws_why || "";
    }
    setText(n.cost, cost);
    n.cost.classList.toggle("warn", !!(a.enabled && !a.ok));
    const why = a.enabled ? a.why : c.aws_why;
    const hit = !c.aws_ok && /monthly AWS limit/.test(why || "");
    setText(n.limitHit, hit ? `Monthly AWS limit reached: ${why}. The AWS channels use whisper until next month or a higher limit`
      + ((c.aws_reserve || []).length ? ` (still on AWS from the reserve: ${c.aws_reserve.join(", ")})` : "") + "." : "");
    show(n.limitHit, hit);
  }

  // ---- display names (#607 / Settings > Radios > Channels): the radio rail's own store ---------------------------
  // opts.names {load, save} from settings.js (the rail's folders: {rev, names: {source key: name}}); none (the
  // station's own page, no CAD): no names, no pencil. A name is display only: keys, recordings, transcripts, rules
  // and exports keep the real one.

  async function loadNames() {
    if (!st.namesApi) return;
    st.namesBusy = true;
    try {
      const f = await st.namesApi.load();
      st.names = (f && f.names) || {};
      st.shorts = (f && f.shorts) || {};
      st.namesRev = (f && f.rev) || "";
    } catch (_) { /* the next push asks again */ }
    st.namesBusy = false;
    renderTalkgroups();
  }
  // a row's name key: its source ("fm:FG1", "air:HPN Tower", "p25:mrrs:9211")
  const nameKey = (r) => (r.fm ? fmKey(r) : r.src);
  // its short label for chips (sizeup/radionames.py: none, the name)
  function shownShort(r) {
    const k = nameKey(r);
    if (st.shortPending.has(k)) return st.shortPending.get(k);
    return (st.shorts || {})[k] || (!r.fm && !r.tier_set ? (st.shorts || {})[`tg:${r.tg}`] : "") || "";
  }
  function shownName(r) {
    const k = nameKey(r);
    if (st.namePending.has(k)) return st.namePending.get(k) || r.name;
    const nm = st.names || {};
    // (a county talkgroup's name kept under its older key "tg:307" too)
    return nm[k] || (!r.fm && !r.tier_set ? nm[`tg:${r.tg}`] : "") || r.name;
  }
  function onRename(e) {
    const b = e.target.closest("button.tg-ren");
    if (!b || b.disabled || roApp() || st.names === null || !st.namesApi) return;
    const li = b.closest(".tg-row");
    st.renaming = li.dataset.nkey;
    renderTalkgroups();
    const i = li.querySelector("input.tg-rename");
    if (i && i.focus) { i.focus(); if (i.select) i.select(); }
  }
  async function saveName(li, keep) {
    const key = li.dataset.nkey, i = li.querySelector("input.tg-rename"), si = li.querySelector("input.tg-short");
    if (!key || st.renaming !== key || !i) return;
    st.renaming = "";
    const orig = li.dataset.label, v = keep ? i.value.replace(/\s+/g, " ").trim().slice(0, NAME_MAX) : null;
    const cur = (st.names || {})[key] || "";
    const want = v === null || v === orig ? "" : v;          // its own name typed back in: no name of its own
    // its short label for chips: blank, or the name itself typed again: none (the chips show the name)
    const sv = keep && si ? si.value.replace(/\s+/g, " ").trim().slice(0, SHORT_MAX) : null;
    const scur = (st.shorts || {})[key] || "";
    const swant = sv === null || sv === (want || orig) ? "" : sv;
    const nameMoves = v !== null && want !== cur, shortMoves = sv !== null && swant !== scur && !!(st.namesApi && st.namesApi.saveShort);
    if (!nameMoves && !shortMoves) return renderTalkgroups();
    if (nameMoves) st.namePending.set(key, want);
    if (shortMoves) st.shortPending.set(key, swant);
    st.error = "";
    renderTalkgroups();
    try {
      if (nameMoves) {
        const f = await st.namesApi.save(key, want);
        st.names = (f && f.names) || {};
      }
      if (shortMoves) st.shorts = (await st.namesApi.saveShort(key, swant)) || {};
    } catch (err) {
      st.error = `Couldn't rename ${orig}: ${err.message}`;
    }
    st.namePending.delete(key);
    st.shortPending.delete(key);
    renderTalkgroups();
  }
  // the name and its short label are edited together: Enter (either) saves both, Escape neither; the focus moving from
  // one to the other is no save
  function renameInput(short = false) {
    const i = el("input", short ? "sm tg-short" : "sm tg-rename");
    Object.assign(i, { type: "text", maxLength: short ? SHORT_MAX : NAME_MAX, autocomplete: "off", spellcheck: false });
    i.setAttribute("aria-label", short ? "Short label (chips)" : "Display name");
    if (short) i.title = "Short label on chips (blank: the name). The hover always says the system and the full name";
    i.hidden = true;
    i.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); saveName(i.closest(".tg-row"), true); }
      else if (e.key === "Escape") { e.preventDefault(); saveName(i.closest(".tg-row"), false); }
    });
    i.addEventListener("blur", (e) => {
      const to = e.relatedTarget;
      if (to && to.closest && to.closest(".tg-row") === i.closest(".tg-row") && to.matches && to.matches("input.tg-rename, input.tg-short")) return;
      saveName(i.closest(".tg-row"), true);
    });
    return i;
  }

  // ---- a source's service (fire, police, ... : the settings section radio_services) ---------------------------
  // opts.services {load, save} from settings.js: {source key: service} the admins chose; none: automatic (its
  // talkgroup file's Service column, else its name's words; an FM channel fire, an airband one air). Admins only, the
  // CAD's only (the station's own page has none). Its recent rows are re-tagged on the hub.

  async function loadServices() {
    if (!st.servicesApi) return;
    st.servicesBusy = true;
    try {
      const got = (await st.servicesApi.load()) || {};
      // {services, waiting}: the choices, and the sources whose re-tag waits for the station (a bare map: choices alone)
      st.services = got.services && typeof got.services === "object" ? got.services : got;
      st.svcWaiting = new Set(Array.isArray(got.waiting) ? got.waiting : []);
      st.servicesRev = typeof cad !== "undefined" && cad && cad.state && typeof cad.state.radio_services === "string" ? cad.state.radio_services : "";
    } catch (_) { /* the next push asks again */ }
    st.servicesBusy = false;
    renderTalkgroups();
  }
  // automatic: what the station worked out (service_auto; a station before that: service), an FM channel's kind
  const autoService = (r) => (r.fm ? (r.kind === "airband" ? "air" : "fire") : r.service_auto || r.service || "");
  function chosenService(r) {
    const k = nameKey(r);
    return st.svcPending.has(k) ? st.svcPending.get(k) : (st.services || {})[k] || "";
  }
  async function onService(e) {
    const s = e.target.closest("select.tg-svc");
    if (!s || s.disabled || roApp() || !st.servicesApi || st.services === null) return;
    const li = s.closest(".tg-row"), key = li.dataset.nkey, want = s.value;
    if (!key || want === ((st.services || {})[key] || "")) return;
    st.svcPending.set(key, want);
    st.error = "";
    renderTalkgroups();
    try {
      st.services = (await st.servicesApi.save(key, want || "automatic")) || {};
    } catch (err) {
      st.error = `Couldn't set the service of ${li.dataset.label}: ${err.message}`;
    }
    st.svcPending.delete(key);
    renderTalkgroups();
  }
  function serviceSelect() {
    const sel = el("select", "tg-svc sm");
    sel.append(new Option("Auto", ""), ...SERVICES.map(([v, label]) => new Option(label, v)));
    sel.setAttribute("aria-label", "Service");
    return sel;
  }

  // ---- a channel's speech model on the GPU workers (sizeup/sttmodels.py): the hub's admins only, else no select ----
  async function loadModels() {
    st.modelsAt = Date.now();
    try {
      st.models = (await st.modelsApi.load()) || null;     // null: not this person's or this place's (403 / 404)
    } catch (_) { st.modelsAt = 0; }                       // not reached: asked again on the next open
    renderTalkgroups();
  }
  // its model when none is chosen: its service's default (air: the ATC whisper), else the fallback
  const modelAuto = (r) => { const m = st.models || {}, svc = chosenService(r) || autoService(r);
                             return (m.defaults || {})[svc] || m.fallback || ""; };
  const modelChosen = (r) => { const k = r.fm ? r.chan : r.ckey;
                               return st.modPending.has(k) ? st.modPending.get(k) : (((st.models || {}).channels || {})[k] || {}).model || ""; };
  async function onModel(e) {
    const s = e.target.closest("select.tg-mod");
    if (!s || s.disabled || ro() || !st.models) return;
    const li = s.closest(".tg-row"), key = li.dataset.ckey;
    st.modPending.set(key, s.value);
    st.error = "";
    renderTalkgroups();
    try {
      st.models = (await st.modelsApi.save(key, { model: s.value || null })) || st.models;
    } catch (err) {
      st.error = `Couldn't set the speech model of ${li.dataset.label || key}: ${err.message}`;
    }
    st.modPending.delete(key);
    renderTalkgroups();
  }
  function modelSelect() {
    const sel = el("select", "tg-mod sm");
    sel.append(new Option("Auto", ""));
    sel.setAttribute("aria-label", "Speech model");
    return sel;
  }
  function fillModel(sel, r, lock) {
    const m = st.models, auto = modelAuto(r), chosen = modelChosen(r), k = r.fm ? r.chan : r.ckey;
    const ids = (m.catalog || []).map((c) => c.id);
    if (sel.options.length !== ids.length + 1 || ids.some((id, i) => sel.options[i + 1].value !== id)) {
      sel.replaceChildren(new Option("Auto", ""), ...ids.map((id) => new Option(id, id)));
    }
    sel.options[0].textContent = `Auto (${auto})`;
    if (sel.value !== chosen) sel.value = chosen;
    sel.disabled = lock || st.modPending.has(k);
    const c = (m.catalog || []).find((x) => x.id === (chosen || auto));
    const ch = (m.channels || {})[k] || {};
    sel.title = c ? `Speech model: ${c.id}${chosen ? "" : " (auto)"}\n${c.kind} · ${(c.vram_mb / 1024).toFixed(1)} GB VRAM`
      + `\nContext: ${ch.context || (c.context_default ? "on" : "off")}${ch.context ? "" : " (default)"}`
      + (ch.callsigns && ch.callsigns.length ? `\nCall signs: ${ch.callsigns.join(", ")}` : "")
      : "Speech model";
  }

  // ---- its challenger (#869, sizeup/sttscore.py): a model decoding a share of its clips in shadow on an idle GPU,
  // scored against the champion, never the transcript; the evidence terse on the row (details in the hover) and
  // Promote only once the evidence is there (the hub checks it again and shows it before the admin confirms)
  const boardOf = (k) => ((st.models || {}).challenges || []).find((b) => b.key === k) || null;
  // an AWS channel's GPU candidates in shadow (#878): its evidence against AWS, terse; a recommendation only
  const shadowOf = (k) => ((st.models || {}).shadows || []).find((b) => b.key === k) || null;
  async function onChallenger(e) {
    const s = e.target.closest("select.tg-chall");
    if (!s || s.disabled || ro() || !st.models) return;
    const li = s.closest(".tg-row"), key = li.dataset.ckey;
    st.error = "";
    s.disabled = true;
    try {
      st.models = (await st.modelsApi.save(key, { challenger: s.value || null })) || st.models;
    } catch (err) {
      st.error = `Couldn't set the challenger of ${li.dataset.label || key}: ${err.message}`;
    }
    renderTalkgroups();
  }
  async function onPromote(e) {
    const b = e.target.closest("button.tg-promote");
    if (!b || b.disabled || ro() || !st.models) return;
    const li = b.closest(".tg-row"), key = li.dataset.ckey;
    st.error = "";
    b.disabled = true;
    try {
      const ask = await st.modelsApi.promote(key, false);         // the evidence, as the hub sees it now
      if (ask && ask.confirm && await UI.confirm(`${li.dataset.label || key}: promote? ${ask.confirm}`,
                                                 { ok: "Promote", danger: false })) {
        const d = await st.modelsApi.promote(key, true);
        if (d && d.models) st.models = d.models;
      }
    } catch (err) {
      st.error = `Couldn't promote on ${li.dataset.label || key}: ${err.message}`;
    }
    b.disabled = false;
    renderTalkgroups();
  }
  function challengerBits() {
    const sel = el("select", "tg-chall sm");
    sel.append(new Option("vs —", ""));
    sel.setAttribute("aria-label", "Challenger");
    const ev = el("span", "tg-ev small");
    const pb = el("button", "tg-promote sm", "Promote");
    pb.type = "button";
    const sh = el("button", "tg-shadow sm");                    // (#878: an AWS channel's shadow evidence, on/off)
    sh.type = "button";
    sh.setAttribute("aria-label", "Shadow vs AWS");
    const box = el("span", "tg-challenger");
    box.append(sel, ev, pb, sh);
    return box;
  }
  function fillChallenger(box, r, lock) {
    const [sel, ev, pb, sh] = box.children;
    const m = st.models, k = r.fm ? r.chan : r.ckey, ch = (m.channels || {})[k] || {}, b = boardOf(k);
    const champ = modelChosen(r) || modelAuto(r);
    const ids = (m.catalog || []).map((c) => c.id).filter((id) => id !== champ);
    if (sel.options.length !== ids.length + 1 || ids.some((id, i) => sel.options[i + 1].value !== id)) {
      sel.replaceChildren(new Option("vs —", ""), ...ids.map((id) => new Option(`vs ${id}`, id)));
    }
    const v = ch.challenger || "";
    if (sel.value !== v) sel.value = v;
    sel.disabled = lock;
    sel.title = "Challenger: decodes a share of this channel's clips after its model (same audio, same context), only on "
      + `an idle GPU; scored, never the transcript${v ? ` · ${ch.pct || 10}% of its clips` : ""}`;
    const f = (x) => (x == null ? "—" : x.toFixed(3));
    // terse: n of the samples needed and the difference; the rest in the hover
    setText(ev, b && b.challenger ? (b.paused ? "paused" : `${b.n}/${b.min_n}${b.diff == null ? "" : ` · ${b.diff > 0 ? "+" : ""}${b.diff.toFixed(2)}`}`) : "");
    ev.className = "tg-ev small " + (b && b.verdict === "challenger better" ? "ok" : b && b.verdict === "champion better" ? "warn" : "dim");
    ev.title = b ? `${b.champion} ${f(b.champ)} vs ${b.challenger || "—"} ${f(b.chall)} over ${b.n} clips`
      + (b.diff == null ? "" : ` (Δ ${b.diff > 0 ? "+" : ""}${b.diff.toFixed(3)} ± ${(b.ci || 0).toFixed(3)})`)
      + `\n${b.verdict || ""} · ${b.min_n} needed to promote · ${b.samples} sampled, ${b.edits} corrected`
      + (b.promoted && b.promoted.at ? `\nPromoted ${fmtTime(b.promoted.at, true)}: watched, rolled back if it does worse` : "")
      + (b.rolled_back && b.rolled_back.at ? `\nRolled back ${fmtTime(b.rolled_back.at, true)}: ${b.rolled_back.why || ""}` : "")
      : "";
    show(ev, !!(b && b.challenger));
    show(pb, !!(b && b.promote_ok) && !lock);
    pb.title = b && b.promote_ok ? `Make ${b.challenger} the model: ${b.evidence}` : "";
    // #878: on an AWS channel, its GPU candidates against AWS: "vs AWS 34/40" (the best model's), ok when one matches
    const sb = shadowOf(k);
    show(sh, !!sb);
    if (sb) {
      const best = (sb.models || []).slice().sort((x, y) => (y.ok - x.ok) || (y.n - x.n))[0] || null;
      setText(sh, !sb.on ? "vs AWS off" : best ? `vs AWS ${best.n}/${sb.min_n}${best.ok ? " ✓" : ""}` : "vs AWS —");
      sh.className = "tg-shadow sm " + (best && best.ok ? "ok" : "dim");
      const pct = (x) => (x == null ? "—" : `${Math.round(x * 100)}%`);
      sh.title = (sb.on ? `GPU candidates decode ${sb.pct}% of its clips in shadow, AWS the reference (idle GPU only)`
                          + "\nOn AWS's 8 kHz input: a GPU live would get the station's 16 kHz (this understates it)"
                          + "\nAgreement 80%+ means it matches AWS, not that it beats it"
                        : "Shadow off: no GPU candidate is tried on its clips")
        + (sb.models || []).map((m) => `\n${m.model}: ${m.verdict} · ids ${pct(m.ids)} (${m.ids_n}) · agree ${pct(m.agree)}`
          + (m.time.n ? ` · time ${pct(m.time.model)} vs ${pct(m.time.aws)} (${m.time.n})` : "")
          + (m.edit.n ? ` · edits ${pct(m.edit.model)} vs ${pct(m.edit.aws)} (${m.edit.n})` : "")).join("")
        + "\nOnly an admin moves a channel off AWS. Click: shadow " + (sb.on ? "off" : "on");
      sh.disabled = lock;
    }
  }
  async function onShadow(e) {
    const b = e.target.closest("button.tg-shadow");
    if (!b || b.disabled || ro() || !st.models) return;
    const li = b.closest(".tg-row"), key = li.dataset.ckey, sb = shadowOf(key);
    st.error = "";
    b.disabled = true;
    try {
      st.models = (await st.modelsApi.save(key, { shadow: sb && sb.on ? "off" : "on" })) || st.models;
    } catch (err) {
      st.error = `Couldn't switch the shadow runs of ${li.dataset.label || key}: ${err.message}`;
    }
    renderTalkgroups();
  }

  // ---- the Channels list, by radio system ------------------------------------------------------------------------
  // Analog FM (FG1, FG2, South 2, ...), Airband, County P25, then each other P25 system by its label; under a P25
  // system its groups (the talkgroups file's Tag). [{id, label, fm, list} | {id, label, groups: [{g, group, list}]}]
  function bySystem(rows, fm) {
    const out = [];
    const analog = fm.filter((r) => r.kind !== "airband"), air = fm.filter((r) => r.kind === "airband");
    if (analog.length) out.push({ id: "analog", label: "Analog FM", fm: true, list: analog });
    if (air.length) out.push({ id: "airband", label: "Airband", fm: true, list: air });
    const rank = (g) => { const i = GROUP_ORDER.indexOf(g); return i < 0 ? GROUP_ORDER.length - 1 : i; };
    const sysOrder = ((st.state && st.state.p25_systems) || []).map((x) => x.name);
    const sys = new Map();
    for (const r of rows) {
      const id = r.tier_set ? r.system || "?" : "";       // "": the county's
      if (!sys.has(id)) sys.set(id, []);
      sys.get(id).push(r);
    }
    const ids = [...sys.keys()].sort((a, b) => (a === "" ? -1 : b === "" ? 1 : 0)
      || ((sysOrder.indexOf(a) + 1 || 1e3) - (sysOrder.indexOf(b) + 1 || 1e3)) || a.localeCompare(b));
    for (const id of ids) {
      const by = new Map();
      for (const r of sys.get(id)) {
        const g = r.group || "";
        if (!by.has(g)) by.set(g, []);
        by.get(g).push(r);
      }
      const groups = [...by.entries()].sort((a, b) => rank(a[0]) - rank(b[0]) || a[0].localeCompare(b[0]))
        .map(([g, list]) => ({ g: `${id}\u0001${g}`, group: g, other: id !== "", list: list.slice().sort((a, b) => (b.main - a.main)
          || ((b.last || 0) - (a.last || 0)) || shownName(a).localeCompare(shownName(b), "en", { numeric: true })) }));
      const label = id === "" ? "County" : systemLabel(id);
      out.push({ id: id === "" ? "county" : `p25:${id}`, label: /\bP25\b/i.test(label) ? label : `${label} P25`, groups });
    }
    return out;
  }

  function renderTalkgroups() {
    renderSystems();
    if (!st.box) return;
    renderSync();
    const n = st.n, rows = talkgroups(), lock = ro();
    const words = n.filter.value.toLowerCase().split(/\s+/).filter(Boolean);
    const sysWord = (r) => (r.fm ? (r.kind === "airband" ? "airband" : "analog fm") : r.tier_set ? `${systemLabel(r.system)} p25` : "county p25");
    const match = (r) => !words.length || words.every((w) =>
      `${shownName(r)} ${r.name} ${r.tg ?? ""} ${r.fm ? "fm channels" : groupName(r.group)} ${sysWord(r)} ${r.main ? "main" : ""} `
      .concat(`${r.encrypted ? "encrypted" : ""} ${r.engine} ${r.transcribe ? "" : "off"}`).toLowerCase().includes(w));
    const shown = rows.filter(match);
    const fm = fmRows().filter(match);
    const count = (p) => rows.filter(p).length;
    const aws = rows.concat(fmRows()).filter((r) => r.record && r.transcribe && ["aws", "pin:aws", "both"].includes(r.engine)).length;
    setText(n.tgSum, (rows.length || fm.length) ? `${fmRows().length} FM, ${rows.length} TGs, ${count((r) => r.main)} main, `
      + `${count((r) => r.record)} recording, ${aws} on AWS, ${count((r) => r.count)} heard, ${count((r) => r.encrypted)} encrypted`
      + (shown.length !== rows.length ? `, ${shown.length} shown` : "") : "");
    setText(n.tgErr, st.error);
    show(n.tgErr, !!st.error);
    // one flat list for the page: a system's heading, then its groups (an FM system: one group, no heading of its own)
    const items = [];
    for (const x of bySystem(shown, fm)) {
      const tgs = x.fm ? x.list : x.groups.flatMap((g) => g.list);
      items.push({ head: true, id: x.id, label: x.label, n: tgs.length, fm: !!x.fm, heard: tgs.filter((r) => r.count).length });
      if (x.fm) items.push({ g: x.id, fm: true, list: x.list });
      else items.push(...x.groups);
    }
    const nameable = st.names !== null && !!st.namesApi && !roApp();
    const servable = st.services !== null && !!st.servicesApi && !roApp();
    const modeled = !!st.models;
    const rowSig = (r) => JSON.stringify([shownName(r), shownShort(r), r.record, r.main, r.alerts, r.encrypted, r.count, r.last, r.dropped, !!r.pending, fmtTime(r.last),
                                         st.confirm === r.src, lock, r.transcribe, r.engine, r.effective, !!r.cpending, channelNote(r), r.tier,
                                         r.tier_set, (((st.state && st.state.channels) || {}).sync || {}).state,
                                         nameable, st.renaming === nameKey(r), servable, chosenService(r), autoService(r),
                                         st.svcWaiting.has(nameKey(r)), engineOptions(), modeled && [modelChosen(r), modelAuto(r),
                                         ((st.models.channels || {})[r.fm ? r.chan : r.ckey] || null), (st.models.catalog || []).length,
                                         boardOf(r.fm ? r.chan : r.ckey), shadowOf(r.fm ? r.chan : r.ckey)]]);
    syncList(n.groups, items, {
      key: (x) => (x.head ? `s:${x.id}` : `g:${x.g}`),
      sig: (x) => (x.head ? JSON.stringify([x.label, x.n, x.heard])
        : JSON.stringify([x.list.map(rowSig), st.confirm, lock, (((st.state && st.state.channels) || {}).sync || {}).state])),
      make: (x) => {
        if (x.head) {
          const h = el("h3", "tg-sys");
          h.append(el("span", "tg-sysname"), el("span", "dim tg-syscount"));       // "MRRS P25", "2 TGs · 1 heard"
          return h;
        }
        const sec = el("section", "tg-group");
        const h = el("h3", "tg-ghead");
        const gEng = el("select", "tg-geng sm");
        gEng.setAttribute("aria-label", "Engine for the whole group");
        h.append(el("span", "chip tg-gchip"), el("span", "dim tg-gcount"), el("span", "tg-gspacer"), gEng, switchButton(""));
        h.lastChild.classList.add("gsw");
        sec.append(h, el("ol", "tg-rows"));
        return sec;
      },
      fill: (sec, x) => {
        if (x.head) {
          const [nm, cnt] = sec.children;
          setText(nm, x.label);
          setText(cnt, x.fm ? `${x.n} ch` : `${x.n} TG${x.n === 1 ? "" : "s"}` + (x.heard ? ` · ${x.heard} heard` : ""));
          return;
        }
        const [h, ol] = sec.children;
        const [gchip, gcount, , gEng, gsw] = h.children;
        show(h, !x.fm);                                      // an FM system's heading says it all
        if (!x.fm) {
          show(gsw, !x.other);                               // another P25 system's: tiers, row by row
          const dec = x.list.filter((r) => !r.encrypted), on = dec.filter((r) => r.record).length;
          const all = dec.length > 0 && on === dec.length, mixed = on > 0 && !all;
          gsw.dataset.group = x.group;
          // the whole group's engine at once (a service group: #875), set_many on its talkgroups
          const gopts = engineOptions().filter((o) => !o.legacy), gsig = JSON.stringify(gopts.map((o) => [o.value, o.label]));
          if (gEng.dataset.sig !== gsig) {
            gEng.replaceChildren(new Option("Engine: all…", ""), ...gopts.map((o) => new Option(o.label, o.value)));
            gEng.dataset.sig = gsig;
          }
          gEng.value = "";
          gEng.dataset.keys = JSON.stringify(x.list.filter((r) => r.record).map((r) => r.ckey));
          gEng.dataset.group = groupName(x.group);
          gEng.disabled = lock || (((st.state && st.state.channels) || {}).sync || {}).state === "hub";
          gEng.title = `Set the engine of every recorded talkgroup in ${groupName(x.group)}`;
          setSwitch(gsw, all, mixed ? "Record: some" : all ? "Record: all" : "Record: none");
          gsw.classList.toggle("mixed", mixed);
          gsw.disabled = !dec.length || lock;
          gsw.title = !dec.length ? "All encrypted" : all ? `Recording all ${dec.length}: tap to stop` : `Record all ${dec.length} (encrypted stay off)`;
          setText(gchip, groupName(x.group));
          gchip.style.setProperty("--c", groupColor(x.other ? "" : x.group));
          const m = x.list.filter((r) => r.main).length, hd = x.list.filter((r) => r.count).length;
          setText(gcount, `${x.list.length} TG${x.list.length === 1 ? "" : "s"}` + (m ? `, ${m} main` : "") + (hd ? `, ${hd} heard` : ""));
        }
        syncList(ol, x.list, {
          key: (r) => (r.fm ? r.key : r.src),          // a talkgroup by its source: numbers repeat across systems
          sig: rowSig,
          make: () => {
            const li = el("li", "tg-row");
            const id = el("div", "tg-id");
            const pen = el("button", "mini quiet tg-ren", "✎");
            pen.type = "button";
            pen.setAttribute("aria-label", "Rename");
            id.append(el("span", "tg-mark"), el("b", "tg-name"), renameInput(), renameInput(true), el("span", "chip tg-shortlbl"), pen,
                      serviceSelect(), el("span", "tg-num"), el("span", "tg-badge", "MAIN"));
            const info = el("div", "tg-info");
            info.append(el("span", "tg-heard"), el("span", "tg-note"));
            const sw = el("div", "tg-sw");
            // the same switches on every row (Record, Transcribe, Alerts, Main; Activity only: another system's
            // encrypted talkgroup), then the engine: its own slot
            sw.append(switchButton("record"), switchButton("transcribe"), switchButton("alerts"), switchButton("main"),
                      switchButton("activity"), engineSelect(), modelSelect(), challengerBits());
            li.append(id, info, sw);
            return li;
          },
          fill: (li, r) => {
            const [id, info, sw] = li.children;
            const [mk, name, input, sinput, slbl, pen, svc, num, badge] = id.children;
            const [heard, note] = info.children;
            const confirming = !r.fm && st.confirm === r.src;
            const nk = nameKey(r), shownAs = shownName(r), renaming = nameable && st.renaming === nk;
            li.dataset.fm = r.fm ? "1" : "";
            li.dataset.ckey = r.fm ? r.chan : r.ckey;
            li.dataset.source = r.fm ? "" : r.src;
            li.dataset.nkey = nk;
            li.dataset.label = r.name;
            li.className = "tg-row" + (r.main ? " main" : "") + (r.encrypted ? " enc" : "") + (r.record ? "" : " norec")
              + (r.pending || r.cpending ? " pending" : "") + (confirming ? " confirm" : "") + (r.effective === "aws" || r.effective === "both" ? " aws" : "");
            setText(mk, r.encrypted ? "🔒" : "");
            show(mk, !!r.encrypted);
            setText(name, shownAs);
            // a schedule (#260, NY Approach): each frequency with its local hours, "126.4 07:00-23:00, 120.8 23:00-07:00 · AM"
            const where = r.fm ? `${r.schedule || `${r.mhz} MHz`}` : `TG ${r.tg}`;
            setText(num, r.fm ? `${where}${r.kind === "paging" ? " · paging" : r.kind === "airband" ? " · AM" : ""}` : where);
            name.title = `${r.name} · ${where}`;               // the hover: its own name and its number / frequency
            show(name, !renaming);
            if (renaming && input.hidden) { input.value = (st.names || {})[nk] || ""; input.placeholder = r.name; }
            show(input, renaming);
            // its short label (the chips'): beside the name, and edited with it
            const sh = shownShort(r);
            if (renaming && sinput.hidden) { sinput.value = sh; sinput.placeholder = "Short"; }
            show(sinput, renaming && !!(st.namesApi && st.namesApi.saveShort));
            setText(slbl, sh);
            slbl.title = `On chips: ${sh}`;
            show(slbl, !renaming && !!sh);
            show(pen, nameable && !renaming);
            pen.title = `Rename, short label (display only; blank: ${r.name})`;
            // its service: Auto (what its file or name says) or the admins' choice; the hover says what it does
            const auto = autoService(r), chosen = chosenService(r);
            show(svc, servable);
            if (servable) {
              svc.options[0].textContent = auto ? `Auto (${SERVICE_NAME[auto] || auto})` : "Auto";
              if (svc.value !== chosen) svc.value = chosen;
              svc.disabled = st.svcPending.has(nk);
              svc.title = `Service: its view, filters and intel${auto ? `\nAuto: ${SERVICE_NAME[auto] || auto} (its talkgroup file or name)` : ""}`
                + "\nA change re-tags its last 30 days" + (r.fm || !r.tier_set ? "\nFire here: never muted" : "")
                + (st.svcWaiting.has(nk) ? "\nRe-tag waits for the station" : "");
            }
            show(badge, !!r.main);
            setText(heard, r.fm ? (r.kind === "paging" ? "60 Control pages" : r.kind === "airband" ? "HPN ATC (airport pre-alerts)" : "Fireground") : heardText(r));
            heard.className = r.fm || r.count ? "tg-heard" : "tg-heard dim";
            let t = confirming ? "Encrypted: noise only. Tap Record again to record anyway." : r.encrypted ? "Encrypted" : "";
            if (r.dropped && !confirming) t += `${t ? ", " : ""}${r.dropped} dropped`;
            const cn = channelNote(r);
            if (cn && !confirming) t += `${t ? ", " : ""}${cn}`;
            setText(note, t);
            note.className = "tg-note" + (confirming ? " warn" : r.encrypted ? " enc" : "");
            show(note, !!t);
            const [recB, sttB, alrB, mainB, actB, engS, modS, chS] = sw.children;
            show(modS, modeled);                          // the hub's admins only (sttworkers.js models)
            if (modeled) fillModel(modS, r, lock);
            show(chS, modeled && !!(st.models.catalog || []).length);
            if (modeled) fillChallenger(chS, r, lock);
            // another system's talkgroup: its tier shown as the switches (sizeup/tiers.py); encrypted: activity only
            const other = !r.fm && !!r.tier_set, sealed = other && !!r.encrypted;
            const tierName = other ? (TIERS.find(([v]) => v === r.tier) || [, r.tier])[1] : "";
            setSwitch(recB, !!r.record, confirming ? "Record?" : "Record");
            recB.title = sealed ? "Encrypted: never decoded or recorded"
              : r.record ? `Recording: transmissions kept (and transcribed if Transcribe is on)${other ? "\nOff: Transcribe and Alerts too" : ""}`
              : r.fm ? "Not recording: the receiver runs (squelch, MDC IDs, Talking now), nothing is kept"
              : r.encrypted ? "Encrypted: can't be decoded" : "Not recording: calls dropped";
            if (other) recB.title += `\nTier: ${tierName}`;
            setSwitch(mainB, !!r.main, "Main");
            const noMain = sealed || (other && r.tier === "activity");      // encrypted / Activity only: never Our calls
            mainB.title = other ? (noMain ? "Encrypted or Activity only: never Our calls"
              : "Our calls only: listening and views; no transcription or alert change") : r.main ? "Main: Our calls (up front in Radio, on our incident, the player's Our calls)" : "Other: folded in Radio, not Our calls";
            show(mainB, !r.fm || (r.main !== undefined && !!st.mainApi));
            setSwitch(alrB, !!r.alerts, "Alerts");
            alrB.classList.toggle("na", !other);         // the county's: no Alerts of its own (no knob, the hover says why)
            alrB.title = !other ? "County: pre-alerts by the intel packs (Settings > System > Intel)"
              : sealed ? "Encrypted: never decoded" : r.alerts ? "May raise a pre-alert" : "No pre-alerts\nOn: Transcribe and Record too";
            show(alrB, !r.fm);
            setSwitch(actB, r.tier === "activity", "Activity only");
            actB.title = r.tier === "activity" ? "Logged: when it was active and which radios; never decoded"
              : "Off: dropped, activity not logged";
            show(actB, sealed);
            setSwitch(sttB, !!r.transcribe, "Transcribe");
            sttB.title = r.transcribe ? "Speech-to-text on" : "Kept without a transcript";
            const eo = fillEngines(engS, r);
            engS.title = `Speech-to-text engine: ${eo ? `${eo.label}${eo.state ? ` · ${eo.state}` : ""}` : r.engine}`
              + `${r.effective !== r.engine && r.transcribe ? ` (running: ${r.effective})` : ""}`
              + (eo && eo.title ? `\n${eo.title}` : "") + `\n\n${ENGINE_HELP}`;
            const onHub = (((st.state && st.state.channels) || {}).sync || {}).state === "hub";   // set on the hub, not here
            recB.disabled = sttB.disabled = engS.disabled = lock;
            mainB.disabled = roApp();             // Main: the app admins' (record, transcribe, engine: the platform's)
            if (r.fm) recB.disabled = recB.disabled || onHub;
            sttB.disabled = sttB.disabled || !r.record || onHub;
            engS.disabled = engS.disabled || !r.record || !r.transcribe || onHub;
            if (onHub) sttB.title = engS.title = "Set on the hub (the CAD of record) while this station forwards to it";
            mainB.disabled = mainB.disabled || noMain;     // another system's: only encrypted / Activity only
            alrB.disabled = lock || !other || sealed;
            actB.disabled = lock;
            if (other) {                // its tier (POST /api/talkgroup): Transcribe on turns Record on, never the hub's channels
              recB.disabled = sttB.disabled = lock || sealed;
              sttB.title = sealed ? "Encrypted: never decoded" : r.transcribe ? "Speech-to-text on\nOff: Alerts too"
                : "Kept without a transcript\nOn: Record too";
            }
          },
          empty: "",
        });
      },
      empty: rows.length ? "None" : "No channels",
    });
  }

  // ---- the AWS custom vocabulary (GET /api/cad/stt; POST /api/cad/settings/stt) ------------------------------

  function vocabCard() {
    const n = st.n;
    n.vocab = el("textarea", "vocab-text");
    Object.assign(n.vocab, { rows: 8, spellcheck: false, placeholder: "One phrase a line: Engine 60, Rye Brook, King Street" });
    n.vocab.setAttribute("aria-label", "Vocabulary phrases, one a line");
    n.vocab.addEventListener("input", () => { st.vocabDirty = true; renderVocab(); });
    const btn = (label, fn, title) => {
      const b = el("button", "", label);
      b.type = "button";
      if (title) b.title = title;
      b.addEventListener("click", fn);
      return b;
    };
    n.vocabSave = btn("Save", saveVocab, "Save the list (it goes to AWS with Push)");
    n.vocabSave.classList.add("vocab-ph-names");
    n.vocabSuggest = btn("Suggestions", () => { const v = st.stt && st.stt.vocabulary; if (!v) return;
      n.vocab.value = v.suggestions.join("\n"); st.vocabDirty = true; renderVocab(); },
    "Unit names from the boards, PCFD words and the busiest Port Chester / Rye Brook streets");
    n.vocabSuggest.classList.add("vocab-ph-names");
    n.vocabPush = btn("Push to AWS", pushVocab, "Send the saved list to Amazon Transcribe (vocabulary sizeup-pcfd)");
    n.vocabPush.classList.add("vocab-ph-engines");
    n.vocabState = el("span", "small vocab-state");
    n.vocabMsg = el("div", "dim small");
    n.vocabSkip = el("details", "small vocab-skip vocab-ph-engines");
    n.vocabSkip.append(el("summary", "", "As sent to AWS"), el("div", "dim vocab-aws"));
    n.limit = el("input", "vocab-limit");
    Object.assign(n.limit, { type: "number", min: 0, max: 10000, step: 1 });
    n.limit.setAttribute("aria-label", "Monthly AWS limit in dollars");
    n.limitSave = btn("Save limit", saveLimit, "When this month's AWS cost reaches it, AWS channels use the local model until next month");
    n.pdLimit = el("input", "vocab-limit");
    Object.assign(n.pdLimit, { type: "number", min: 0, max: 10000, step: 1 });
    n.pdLimit.setAttribute("aria-label", "Monthly police AWS limit in dollars");
    n.pdLimitSave = btn("Save", () => saveLimit("aws_context_budget_usd"),
      "Police talkgroups (another P25 system) only, never the fire limit or its reserve; reached: the local model until next month");
    const row = el("div", "row");
    row.append(n.vocabSave, n.vocabSuggest, n.vocabPush, n.vocabState);
    const lim = el("div", "row vocab-ph-engines");
    lim.append(el("span", "small", "Monthly AWS limit $"), n.limit, n.limitSave,
      el("span", "small", "PD $"), n.pdLimit, n.pdLimitSave);
    // shed clips ("Skipped: busy") re-run once whisper or their AWS channel is idle (sizeup/sttcatchup.py)
    n.catchup = el("input");
    n.catchup.type = "checkbox";
    n.catchup.setAttribute("aria-label", "Catch up skipped clips");
    n.catchup.title = "Clips skipped while speech-to-text was busy are transcribed once it is idle: fire traffic first, "
      + "never the fire AWS budget";
    n.catchup.addEventListener("change", () => saveCatchup("catchup", n.catchup.checked));
    n.catchupAge = el("input", "vocab-limit");
    Object.assign(n.catchupAge, { type: "number", min: 0.5, max: 48, step: 0.5 });
    n.catchupAge.setAttribute("aria-label", "Catch-up max age in hours");
    n.catchupAgeSave = btn("Save", () => saveCatchup("catchup_max_age_h", Number(n.catchupAge.value)),
      "Older skipped clips stay skipped");
    const cuLabel = el("label", "small");
    cuLabel.append(n.catchup, el("span", "", " Catch up skipped clips"));
    n.catchupRow = el("div", "row");          // (in the Speech-to-text card)
    n.catchupRow.append(cuLabel, el("span", "small", "max age"), n.catchupAge, el("span", "small", "h"), n.catchupAgeSave);
    return [n.vocab, row, n.vocabMsg, n.vocabSkip, lim];
  }

  async function loadStt() {
    clearTimeout(st.sttTimer);
    try {
      st.stt = await api("GET", "/api/cad/stt");
    } catch (e) {
      st.vocabMsg = `Couldn't load the vocabulary: ${e.message}`;
    }
    renderVocab(true);
    const s = st.stt && st.stt.vocabulary && st.stt.vocabulary.state;
    if (s && s.state === "PENDING" && st.box && st.box.isConnected) st.sttTimer = setTimeout(loadStt, 5000);
  }

  function renderVocab(fresh) {
    const n = st.n, d = st.stt;
    if (!d || !n.vocab) return;
    const v = d.vocabulary, lock = ro();
    if (fresh && !st.vocabDirty) n.vocab.value = v.phrases.join("\n");
    if (fresh && document.activeElement !== n.limit) n.limit.value = d.limit.value;
    if (fresh && d.context_limit && document.activeElement !== n.pdLimit) n.pdLimit.value = d.context_limit.value;
    if (fresh && d.catchup) {
      n.catchup.checked = !!d.catchup.on;
      if (document.activeElement !== n.catchupAge) n.catchupAge.value = d.catchup.max_age_h;
    }
    const s = v.state || {};
    const when = s.updated ? ` (sent ${fmtTime(s.updated)})` : "";
    const word = { READY: "Ready", PENDING: "Being built by AWS…", FAILED: "Failed", error: "Error", none: "Not on AWS yet" }[s.state] || s.state;
    setText(n.vocabState, `${s.name || "sizeup-pcfd"}: ${word}${when}` + (s.state === "READY" && s.sig && s.sig !== v.sig ? " · the saved list changed: Push again" : "")
      + (s.reason ? ` · ${s.reason}` : "")
      // HPN ATC's own vocabulary (#233, data/atc/vocabulary.json): pushed with this one, used on the airband channels
      + (s.atc ? ` · ${s.atc.name}: ${{ READY: "Ready", PENDING: "Being built by AWS…", FAILED: "Failed", error: "Error", none: "Not on AWS yet" }[s.atc.state] || s.atc.state}` : "")
      // the police sources' own (radio-intel PR 3, built from the gazetteer and data/pd_units.json): pushed with this one
      + (s.pd ? ` · ${s.pd.name}: ${{ READY: "Ready", PENDING: "Being built by AWS…", FAILED: "Failed", error: "Error", none: "Not on AWS yet" }[s.pd.state] || s.pd.state}` : ""));
    n.vocabState.className = `small vocab-state ${s.state === "READY" ? "ok" : s.state === "FAILED" || s.state === "error" ? "bad" : ""}`;
    setText(n.vocabMsg, st.vocabMsg || `${v.phrases.length} phrases${v.edited ? "" : " (the suggestions)"}`
      + (v.skipped.length ? `, ${v.skipped.length} can't go to AWS` : "") + (st.vocabDirty ? " · not saved" : ""));
    const awsBox = n.vocabSkip.lastChild;
    setText(awsBox, v.aws.join(", ") + (v.skipped.length ? `\nNot sent: ${v.skipped.map((x) => `${x.phrase} (${x.why})`).join(", ")}` : ""));
    const enabled = d.aws && d.aws.enabled;
    const lockApp = roApp();                  // the phrases: an app admin's; the push and the limits: a platform admin's
    n.vocabSave.disabled = lockApp || st.vocabBusy || !st.vocabDirty;
    n.vocabSuggest.disabled = lockApp || st.vocabBusy;
    n.vocabPush.disabled = lock || st.vocabBusy || !enabled || st.vocabDirty;
    n.vocabPush.title = !enabled ? "Amazon Transcribe runs on the hub: push from there" : st.vocabDirty ? "Save the list first" : "Send the saved list to Amazon Transcribe";
    n.vocab.disabled = lockApp;
    n.limit.disabled = n.limitSave.disabled = n.pdLimit.disabled = n.pdLimitSave.disabled = lock;
    n.catchup.disabled = n.catchupAge.disabled = n.catchupAgeSave.disabled = lock || !d.catchup;
  }

  async function saveVocab() {
    if (roApp()) return;
    st.vocabBusy = true;
    st.vocabMsg = "";
    renderVocab();
    const phrases = st.n.vocab.value.split("\n").map((x) => x.trim()).filter(Boolean);
    try {
      await api("POST", "/api/cad/settings/stt", { action: "set", key: "vocabulary", value: phrases,
                                                   operator: typeof operator === "function" ? operator() : "" });
      st.vocabDirty = false;
    } catch (e) {
      st.vocabMsg = `Not saved: ${e.message}`;
    }
    st.vocabBusy = false;
    loadStt();
  }

  async function pushVocab() {
    if (ro()) return;
    st.vocabBusy = true;
    st.vocabMsg = "Sending to AWS…";
    renderVocab();
    try {
      const r = await api("POST", "/api/cad/settings/stt", { action: "push", operator: typeof operator === "function" ? operator() : "" });
      st.vocabMsg = r.ok ? "" : `AWS: ${r.error || "refused"}`;
    } catch (e) {
      st.vocabMsg = `Not sent: ${e.message}`;
    }
    st.vocabBusy = false;
    loadStt();
  }

  async function saveCatchup(key, value) {
    if (ro()) return;
    try {
      await api("POST", "/api/cad/settings/stt", { action: "set", key, value,
                                                   operator: typeof operator === "function" ? operator() : "" });
    } catch (e) {
      UI.toast(`Catch-up not saved: ${e.message}`, "err");
    }
    loadStt();
  }

  async function saveLimit(key) {
    if (ro()) return;
    const pd = key === "aws_context_budget_usd";
    const v = Number((pd ? st.n.pdLimit : st.n.limit).value);
    try {
      await api("POST", "/api/cad/settings/stt", { action: "set", key: pd ? key : "aws_monthly_limit_usd", value: v,
                                                   operator: typeof operator === "function" ? operator() : "" });
      st.vocabMsg = "";
    } catch (e) {
      st.vocabMsg = `Limit not saved: ${e.message}`;
    }
    loadStt();
    poll();
  }

  return { mount, _rx: { rxDur, rxTargets, rxResult, rxHistRow, renderReception, st, rxSt },   // _rx, _tg: the tests
           _tg: { render: renderTalkgroups, loadNames, settle } };
})();
