// sizeup CAD maps: the working event's map (bigger, with an Expand overlay), the Overview page
// (every open call: a large map, a card each, who is talking), which is also the whole wall board (/monitor).
//
// Every map shows everything (the open incidents' pins, every rig the server placed) and focuses on
// the current call. Where a rig goes is decided on the server (sizeup/cad/mapview.py, state.map):
//
//   available / out of service      at its home firehouse (greyed when out of service)
//   dispatched / responding         at its firehouse, with a dashed line to its call
//   on location                     on the street at the call (the hub's spot), else at its point
//   on a call, no home station      there too (outlined: not there yet)
//   live position (future AVL)      where the feed says (state.map marker place "position")
//   cleared a call, on its way home  faded, part way from the call to its firehouse (an estimate: place
//                                    "returning"), with a thin line home
//   no home station, not on a call  not drawn: listed in "Station not set" (click one to set it)
//
// This file only lays the server's markers out, the dashed lines, the pins, the station picker. A live AVL
// position arrives as a marker with place "position" (its fix's at, heading, speed, source).
//
// Never a ring or an arc of rigs (#1752), round a firehouse or round a call:
//
//   at a call     no pixel offset at any zoom. A live fix exactly there, else the hub's spot on the street
//                 (streetpark.js; the places of MIN_PPM further out than that), else the call's point. Standing rigs
//                 whose centres are closer than GROUP_PX are ONE mark at the first one's place, in board order:
//                 "E1 · L1", from three "E1 +2", in the most urgent status' colour (URGENCY); a followed, picked,
//                 transmitting or hovered rig's code first. A click: their list, as a firehouse's. A rig on the move
//                 (a live fix moving, an estimate on its way) is never in one, and a live fix is never in one with an
//                 estimated place (a rig really seen is drawn over such a mark). A stale fix is never in any mark: it
//                 keeps its own age, and lying on another rig it is drawn full with its code and age beside it. A mark
//                 covers another, a drawn rig or a call's pin: set below what it would touch (MARK_GAP; PIN_GAP under a pin),
//                 live marks placed first; no drawn rig is moved, and a moving one pushes nothing. A firehouse's mark
//                 stays beside its icon (HOUSE_PX; the pin's words give way). Set TETHER_PX off: a thin line to its place.
//                 Worked out on a new state and on
//                 zoomend, never on the frames.
//   in quarters   (the firehouse's own point, or a live fix the hub says is in quarters: the marker's "quarters", only
//                 an available or out of service rig standing there; a sent rig with a fix is always drawn) a rig is NOT drawn
//                 (QUARTERS "onTap"): the firehouse shows its icon, its name and the count of those that can be sent,
//                 even one. A click or Enter on it opens its list, and close in (detail_zoom, not the wall board) also
//                 draws its row until the list is closed or another opened. "always": every firehouse's row, close in.
//                 A row: side by side as in the bays, ONE row however many, centred on the firehouse, tails on one line,
//                 noses the way out (the hub's "out" for the firehouse; none: north); each home rig has its place by the
//                 board order, kept while it is away, so nobody changes places; the code written along the vehicle, ahead
//                 of its nose; the firehouse's icon and name behind the tails. A rig not drawn in a row that is sent but
//                 not gone, picked, followed, transmitting or hovered: its code in one mark left of the icon. A rig
//                 arriving goes from the map where it is, with no glide.
//   Live fixes   glide.js's follower with motion.js's Motion.arc, as for aircraft: drawn on between fixes along its
//                heading and speed, eased onto each new fix. Older than the hub's avl.stale_s: hollow, faded, its
//                age on the chip; older than avl.max_age_s the hub places it by status again (mapview.py).
//
// The probable path (#360): a rig going to a call with a route from the hub (state.map.routes, sizeup/cad/routes.py: by
// road, from its fix or its station, re-routed there as it moves) is drawn dashed in its status colour along that route
// from where its mark is drawn now (the glided mark), instead of the straight line; the follow chip adds "~3 min ·
// 1.2 mi". A followed rig with fixes also shows its faint trail (state.map.trails). No route (no graph yet, no road
// near): the straight line, as before. Redrawn with the call line, on the frames that move a mark: nothing here keeps
// the frame loop running.
//
// Estimated motion (#453): a rig with no live fix moves along its route by the hub's `move` (routes.py: the route's
// average speed from its en-route time, from rest; held just short of the call until on location; released, home along
// its route): drawn at alongAt(move, now), turned to the road, translucent with "~" before its status (the tooltip says
// it is an estimate). Its route ahead of it replaces the straight line (the passed part gone; the way home thin and grey,
// only while it is drawn full). On location, released or home it glides to its new place (SETTLE_MS). A live fix always
// wins at once. tick() moves it and turns it (position and --rot only) at most every EST_MS, while it is moving and the
// tab is shown; held, or home, it asks for no frames.
//
// Decluttered by zoom (#376; the zooms: state.map.display, Settings > App > Console > General > Map display, mapview.py DISPLAY_DEFAULTS):
//
//   idle (available, in quarters, returning)   below detail_zoom a dot (on the road or at a call); at a firehouse one
//                                              count chip on top of its icon, "6" (#384: its tooltip lists them; the
//                                              style's "firehouse-badge" mark keeps the firehouse's name clear of it)
//   active (on a call: dispatched, responding, on location, staging ...)   full chips down to active_zoom (never
//                                              above detail_zoom nor ACTIVE_MAX), drawn over the rest; below it a
//                                              strong dot (a stale fix's dot not faded); on the map's automatic frame
//                                              (the area or the call, not moved by hand: RigMap.userMoved), and for
//                                              FRESH_S after its status changed (newly dispatched ...), a full chip
//   out of service                             below detail_zoom not drawn at a firehouse (in its tooltip and list),
//                                              else the smallest, faintest dot
//   followed, picked, transmitting, its row hovered   always the full chip (at a firehouse below detail_zoom: first in
//                                              its mark); a dot under the pointer opens to its chip
//
// The wall board has its own pair (board_*). Laid out again only on zoomend (the band crossed) and on a new state,
// never on the frames: tick() moves marks, it never re-sizes or re-places them. Markers are kept and re-used: a rig in a
// badge keeps its marker, hidden (folded), so a Follow or a pick still finds it.
//
// A firehouse clicked (#384: its icon, its name or its count chip): its rigs in the map's box, active first, each with
// its type icon and status; a click on one follows it (#358), or rings it where the map follows nothing (the wall
// board); Zoom to: the firehouse at detail_zoom, its rigs drawn one by one.
//
// Rigs by apparatus type (#384; the hub's marker "icon", mapview.icon_of): engine, ladder, tower (aerial platform),
// rescue, suv (chiefs', duty and utility cars), arff (the airport's crash trucks), other. #427: each drawn as the
// vehicle from overhead (V: original simplified drawings), the marker itself: on the rig's place, turned to its
// heading (rotOf: a live fix's or its spot's; else in quarters the way out, else north), its body in its status
// colour, its code in a small label beside it (placeLabels). Its least size keeps it legible; close in it is drawn to
// its real length (--ppm on the map, set on zoom: the CSS sizes it; tick() never does). Not in the dots (8-12 px: too
// small to read); a dot under the pointer opens to its vehicle and code.
//
// Highway layers (cameras, incidents, signs, mileposts, exits) and their Layers button: maplayers.js,
// attached to every RigMap; the event's "Cameras nearby" row from detail().
//
// RigLayer and RigMap use nothing from cad.js; the CAD glue at the
// bottom (CadMap.detail, CadMap.overview) uses cad.js's helpers and state.
"use strict";

window.CadMap = (() => {
  // #1752, the admin "at the moment": rigs in quarters drawn only on a tap on their firehouse ("onTap"), or its row
  // always drawn close in ("always")
  const QUARTERS = "onTap";
  // px (the iPhone app matches these): a row of rigs in quarters, and one mark for rigs on top of one another
  const ROW_GAP = 4;                   // between two vehicles abreast (their drawn widths)
  const ROW_PITCH = 16;                // the least from centre to centre abreast: a line of code written along each
  const ICON_CLEAR = 22;               // the firehouse icon's centre this far behind the line of the tails
  const GROUP_PX = 32;  // centres closer than this cover each other (an engine is drawn 32 px long at least): one mark
  const MARK_AT = [-18, 0];            // the mark of the rigs still in quarters, its right end left of the firehouse's icon
  const PIN_R = 8, PIN_GAP = 6;        // a call's pin: its dot's radius, and a mark that would touch it this far under it
  const MARK_GAP = 4;                  // a mark set below what it would touch, this far under it
  const HOUSE_PX = 40;                 // a firehouse's mark never farther than this from its icon
  const TETHER_PX = 24;                // a mark set farther than this from its place gets a thin line to it
  const STILL_MS = 2;                  // a live fix this slow is standing (else never in a mark)
  // which status a mark takes: by the hub's look, the most urgent first
  const URGENCY = { dispatched: 0, responding: 1, onscene: 2, available: 3, oos: 4 };
  const BADGE_AT = [0, -13];           // px: a firehouse's count chip on top of its icon (#384; map-style.js reserves it)
  const FAR_ZOOM = 13.6;               // below this: smaller chips
  const FOCUS_MAX_ZOOM = 16.3;
  const LINE = "#E0A030", HOME_LINE = "#AEB6C0";      // to a call | a returning rig's way home (thin)
  const LOOK_NAMES = { available: "available", oos: "out of service", dispatched: "dispatched",
                       responding: "responding", onscene: "on location" };
  // No call open: a call farther than this from home is not framed (#218). Our mutual-aid neighbours (Rye, Harrison,
  // Greenwich, Mamaroneck, White Plains, Stamford, the airport) are within it; Long Island's shore (14 km and more,
  // across the Sound: a bad pick or geocode) is not.
  const AREA_KM = 12;
  const HOME_PAD = 0.02;               // no home bounds in the scene (an older hub): this much around its centre, degrees

  function h(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }
  const statusOf = (lists, code) => ((lists && lists.unit_statuses) || []).find((s) => s.code === code) || { code, name: code };
  const typeOf = (lists, code) => ((lists && lists.event_types) || []).find((t) => t.code === code) || null;
  function talkState(name) {
    const t = window.Radio && Radio.talkingFor(name);
    return t ? (t.ended ? "talked" : "talking") : "";
  }

  // ---- decluttered by zoom (#376) ----------------------------------------------------------------------------------
  const ZOOMS = { detail_zoom: 15, active_zoom: 10, board_detail_zoom: 16, board_active_zoom: 10 };   // mapview.py's
  const ACTIVE_MAX = 12;               // mapview.ACTIVE_MAX: an active rig full from this zoom at the latest
  const FRESH_S = 60;                  // s: a rig just made active (dispatched, responding, on location) full this long
  // by the hub's look (mapview.look_of): idle "available", out of service "oos", every other look (dispatched,
  // responding, onscene: committed to a call) active: drawn over the rest, chips longest
  const rigClass = (m) => (m.look === "available" ? "idle" : m.look === "oos" ? "oos" : "act");
  // {detail, active}: this map's zooms (the wall board's own pair); active never above detail
  function zoomsOf(M, board) {
    const d = (M && M.display) || {}, p = board ? "board_" : "";
    const z = (k) => (typeof d[p + k] === "number" && Number.isFinite(d[p + k]) ? d[p + k] : ZOOMS[p + k]);
    const detail = z("detail_zoom");
    return { detail, active: Math.min(z("active_zoom"), detail, ACTIVE_MAX) };
  }
  // the band a zoom is in: {detail: chips for all, active: chips for the active}; auto: the map on its automatic frame
  // (the area or the call, not moved by hand): the active rigs full at any zoom
  const bandOf = (zoom, Z, auto) => ({ detail: zoom >= Z.detail, active: !!auto || zoom >= Z.active });
  // Each marker's size in this band: "full" | "dot" | "folded". A rig in quarters is full in a firehouse whose row is
  // drawn (row(name)), else folded (not drawn): in the mark beside the icon (waiting) if sent and not gone, or lit.
  // badges: every home firehouse -> its rigs that can be sent, in quarters (its count). Elsewhere full or a dot.
  // lit(m): followed, picked, transmitting or its row hovered.
  function declutter(markers, band, lit, row) {
    const size = new Map(), badges = new Map(), waiting = new Map();
    const into = (map, m) => { if (!map.has(m.station)) map.set(m.station, []); map.get(m.station).push(m); };
    for (const m of markers) {
      const c = rigClass(m), on = !!(lit && lit(m));
      if (m.station && !badges.has(m.station)) badges.set(m.station, []);
      if (m.place === "station" && m.station) {
        const drawn = !!(row && row(m.station));
        size.set(m.unit, drawn ? "full" : "folded");
        if (c === "idle") into(badges, m);
        if (!drawn && (on || c === "act")) into(waiting, m);
      } else size.set(m.unit, on || (c === "act" ? band.active : band.detail) ? "full" : "dot");
    }
    return { size, badges, waiting };
  }
  // #1752: rigs in quarters, their drawn sizes [[len, wid], ...] px in board order, noses the way out (degrees true):
  // {at: [[x, y]] of each centre from the firehouse's point, icon: how far behind that point the firehouse's icon goes,
  // back: the way that is on screen}. One row at right angles to the way out, the first at the rigs' left as they face
  // out, ROW_GAP between two (ROW_PITCH from centre to centre at least), the row centred on the point, tails on one line.
  function rowLayout(sizes, out) {
    const a = (out * Math.PI) / 180, side = [Math.cos(a), Math.sin(a)], back = [-Math.sin(a), Math.cos(a)];
    const xs = [];
    sizes.forEach(([, w], i) => xs.push(i ? xs[i - 1] + Math.max(Math.round((sizes[i - 1][1] + w) / 2) + ROW_GAP, ROW_PITCH) : 0));
    const mid = sizes.length ? xs[xs.length - 1] / 2 : 0, long = Math.max(0, ...sizes.map((v) => v[0]));
    const at = sizes.map(([len], i) => {
      const x = xs[i] - mid, y = (long - len) / 2;                          // a shorter one back: its tail on the line
      return [0, 1].map((j) => Math.round(x * side[j] + y * back[j]) || 0);
    });
    return { at, back, icon: sizes.length ? Math.round(long / 2) + ICON_CLEAR : 0 };
  }
  // its status not confirmed: by the full department rule only, or by the radio's sound alone (cad.js unsureRig)
  function unsure(m) {
    if (m.assumed) return true;
    const incs = (typeof cad !== "undefined" && cad && cad.state && cad.state.incidents) || [];
    return incs.some((i) => i.id === m.incident_id && (i.assignments || []).some((a) => a.name === m.unit && !a.cleared_at && a.unconfirmed));
  }
  // a rig drawn on the move: a live fix with speed (an old one stands still, whatever its last speed), an estimate on
  // its way (never pushes a mark: it passes)
  const moving = (rec) => (rec.m.place === "position" ? rec.m.speed >= STILL_MS && !rec.el.classList.contains("stale")
    : !!(rec.m.est && rec.moving));
  // the words of a mark for these codes, the first the one to show: "E1", "E1 · L1", from three "E1 +2"
  const markWords = (codes) => (codes.length < 3 ? codes.join(" · ") : `${codes[0]} +${codes.length - 1}`);
  // s left of an active rig's FRESH_S since its status changed (0: not fresh); the hub's status_at, on the hub's clock
  const freshLeft = (m) => (rigClass(m) === "act" && typeof m.status_at === "number"
    ? Math.max(0, FRESH_S - Math.max(0, nowS() - m.status_at)) : 0);
  // a rig's icon by apparatus type (#384; the hub's mapview.icon_of), else the generic one
  const ICONS = new Set(["engine", "ladder", "tower", "rescue", "suv", "arff", "other"]);
  const iconOf = (m) => (m && ICONS.has(m.icon) ? m.icon : "other");
  // ---- the rigs as the vehicles, from overhead (#427) ----------------------------------------------------------------
  // Original simplified drawings, front (the cab) up, in decimetres: the body in the status colour (.b), glass (.g), the
  // light bar (.lt, red ends .rd), steel (.m: ladder, boom, turrets), the turntable (.k), hose (.h), roof panels (.p),
  // recesses (.d) and seams (.ln). The aerial's full detail (.hi: rails, rungs, the boom) only on a map close in
  // (cm-near); smaller, a thin line (.lo), so the status-tinted body is most of what shows. len, wid: the drawn outline in metres (the class's typical size: an engine 10.5 m, a
  // rear-mount ladder 13 m plus its fly over the cab, a mid-mount tower ladder 13.7 m with its platform over the back, a
  // heavy rescue 11.5 m, a Tahoe 5.3 m, a 6x6 crash truck 12.2 x 3.1 m); minl, minw: px at the least (legible at any zoom).
  const R = (c, x, y, w, ht, rx) => `<rect class="${c}" x="${x}" y="${y}" width="${w}" height="${ht}"${rx ? ` rx="${rx}"` : ""}/>`;
  const C = (c, cx, cy, r) => `<circle class="${c}" cx="${cx}" cy="${cy}" r="${r}"/>`;
  const P = (c, d) => `<path class="${c}" d="${d}"/>`;
  const bar = (y, x0, x1) => R("lt", x0, y, x1 - x0, 2.2, 0.8) + R("rd", x0, y, 3.5, 2.2, 0.8) + R("rd", x1 - 3.5, y, 3.5, 2.2, 0.8);
  const steps = (y0, y1, dy, x0, x1) => { let d = ""; for (let y = y0; y <= y1; y += dy) d += `M${x0} ${y}H${x1}`; return d; };
  const V = {
    engine: { len: 10.5, wid: 2.5, minl: 32, minw: 12, art:          // cab, crosslays behind it, ground ladders, hose bed
      R("d", 1.5, 0, 22, 3, 1) + R("b", 0.5, 1.5, 24, 102, 2.5) + R("g", 2, 4, 21, 5, 1.5) + bar(10.5, 3, 22) + P("ln", "M1 28H24")
      + R("h", 2, 30.5, 21, 2) + R("h", 2, 33.5, 21, 2) + R("h", 2, 36.5, 21, 2) + R("p", 2, 41, 13.5, 18, 1)
      + R("m", 17.5, 41, 5, 56, 1) + P("ln", steps(45, 93, 4, 17.5, 22.5)) + R("d", 2.5, 62, 13.5, 38, 1)
      + R("h", 3.5, 63, 3.4, 36) + R("h", 7.6, 63, 3.4, 36) + R("h", 11.7, 63, 3.4, 36) + R("d", 1, 101, 23, 3, 1) },
    ladder: { len: 15, wid: 2.5, minl: 40, minw: 12, art:            // rear turntable, the ladder bedded over the cab
      R("d", 1.5, 19, 22, 3, 1) + R("b", 0.5, 20.5, 24, 129, 2.5) + R("g", 2, 23, 21, 5, 1.5) + bar(29.5, 3, 22)
      + P("ln", "M1 46H24") + R("d", 0, 47, 2.5, 4) + R("d", 22.5, 47, 2.5, 4) + R("d", 0, 141, 2.5, 4) + R("d", 22.5, 141, 2.5, 4)
      + R("p", 1.5, 50, 4, 78, 1) + R("p", 19.5, 50, 4, 78, 1) + C("k hi", 12.5, 135, 9) + C("d hi", 12.5, 135, 4.5)
      + R("mf hi", 8.4, 0, 8.2, 132) + R("m hi", 6, 0, 2.4, 132, 0.6) + R("m hi", 16.6, 0, 2.4, 132, 0.6)
      + P("rg hi", steps(3, 129, 4, 8.4, 16.6)) + C("k lo", 12.5, 135, 5) + R("m lo", 11.2, 0, 2.6, 132, 0.6) },   // small: a thin line
    tower: { len: 14.2, wid: 2.5, minl: 38, minw: 12, art:           // turntable behind the cab, the boom back to the platform
      R("d", 1.5, 0, 22, 3, 1) + R("b", 0.5, 1.5, 24, 135.5, 2.5) + R("g", 2, 4, 21, 5, 1.5) + bar(10.5, 3, 22)
      + P("ln", "M1 30H24") + R("d", 0, 33, 2.5, 4) + R("d", 22.5, 33, 2.5, 4) + R("d", 0, 118, 2.5, 4) + R("d", 22.5, 118, 2.5, 4)
      + R("p", 1.5, 52, 4, 64, 1) + R("p", 19.5, 52, 4, 64, 1) + C("k hi", 12.5, 41, 9.5) + R("m hi", 6.5, 36, 12, 96, 1.5)
      + R("mi hi", 8.7, 50, 7.6, 80, 1) + C("d hi", 12.5, 41, 3) + C("k lo", 12.5, 41, 5.5) + R("m lo", 11, 41, 3, 90, 0.8)
      + R("bk", 4, 131, 17, 11, 1.5) + R("d", 6, 133, 13, 7, 1) },
    rescue: { len: 11.5, wid: 2.5, minl: 34, minw: 13, art:          // box body, roof compartments, light tower, generator
      R("d", 1.5, 0, 22, 3, 1) + R("b", 0.5, 1.5, 24, 112.5, 2.5) + R("g", 2, 4, 21, 5, 1.5) + bar(10.5, 3, 22)
      + P("ln", "M1 30H24") + R("d", 1.5, 32, 22, 80, 1) + [34, 53, 72, 91].map((y) => R("p", 2, y, 6.5, 17, 1) + R("p", 16.5, y, 6.5, 17, 1)).join("")
      + C("lt", 12.5, 40, 2.6) + R("k", 10, 56, 5, 10, 1) + C("k", 12.5, 100, 2.2) + R("d", 1, 111, 23, 3, 1) },
    suv: { len: 5.3, wid: 2.05, minl: 20, minw: 10, art:              // hood, windshield, roof light bar, rear glass
      R("d", -0.8, 16, 1.6, 2.4, 0.5) + R("d", 19.7, 16, 1.6, 2.4, 0.5) + R("b", 0.5, 0.5, 19.5, 52, 4.5)
      + P("ln", "M3 13.5Q10.25 11.8 17.5 13.5") + P("g", "M2.5 15Q10.25 13 18 15L17 20.5Q10.25 19.5 3.5 20.5Z")
      + R("p", 3.5, 21.5, 13.5, 23, 1.5) + R("lt", 3, 23, 14.5, 2.6, 1) + R("rd", 3, 23, 4, 2.6, 1) + R("rd", 13.5, 23, 4, 2.6, 1)
      + R("g", 3.5, 46, 13.5, 4, 1.2) },
    arff: { len: 12.2, wid: 3.1, minl: 36, minw: 15, art:            // bumper and roof turrets, wraparound glass, tanks, engine aft
      R("m", 14.4, 0, 2.2, 4.5, 0.6) + R("b", 0.5, 3, 30, 118.5, 5) + C("m", 15.5, 5, 2.6)
      + P("g", "M3 9Q15.5 5.5 28 9L27 16Q15.5 14 4 16Z") + bar(17.5, 5, 26) + C("m", 15.5, 28, 4.2) + R("m", 14.6, 19.5, 1.8, 8.5, 0.6)
      + P("ln", "M1 36H30") + R("p", 3, 39, 11, 58, 2) + R("p", 17, 39, 11, 58, 2) + R("d", 4, 102, 23, 16, 1.5)
      + P("ln", steps(105, 115, 3.3, 6, 25)) },
    other: { len: 5.5, wid: 2.0, minl: 20, minw: 10, art:             // a plain vehicle, its front glass
      R("b", 0.5, 0.5, 19, 54, 5) + R("g", 2.5, 9, 15, 4.5, 1.5) + R("g", 3, 46, 14, 3, 1) },
  };
  // its drawing: front up (on the map, turned to its heading), or front to the right (the station list's rows)
  const vehSvg = (icon, side) => {
    const v = V[icon] || V.other, w = v.wid * 10, l = v.len * 10;
    return `<svg viewBox="0 0 ${side ? `${l} ${w}` : `${w} ${l}`}" preserveAspectRatio="none" aria-hidden="true">`
      + (side ? `<g transform="translate(${l} 0) rotate(90)">${v.art}</g>` : v.art) + "</svg>";
  };
  function vehEl(icon, side) {
    const e = h("i", `${side ? "cm-vs" : "cm-veh"} v-${icon}`);
    e.innerHTML = vehSvg(icon, side);                     // our own drawing (V), never data
    return e;
  }
  // px a metre on this map now (the maps never tilt or turn)
  function pxPerM(map) {
    try { return (512 * 2 ** map.getZoom()) / (40075016.686 * Math.cos(map.getCenter().lat * Math.PI / 180)); } catch (_) { return 0; }
  }
  // below this a metre is too few px for any vehicle to reach its least size: no scale on the page (one less restyle)
  const SCALE_PPM = Math.min(...Object.values(V).map((v) => v.minl / v.len)) * 0.9;
  // its size in px at ppm (a far map's least size smaller: FAR_K)
  const FAR_K = 0.85;
  const vehPx = (icon, ppm, far) => {
    const v = V[icon] || V.other, k = far ? FAR_K : 1;
    return [Math.max(v.minl * k, v.len * ppm), Math.max(v.minw * k, v.wid * ppm)];
  };
  // which way it points, degrees clockwise from north: its heading when its fix or its spot has one; else in quarters
  // the way out of its firehouse (the hub's "out"); else north
  const headingOf = (m) => (typeof m.heading === "number" && Number.isFinite(m.heading) ? ((m.heading % 360) + 360) % 360 : null);
  // a rig's status as words beside its code (#427: not by colour alone): its status code, at most 3 letters
  const statusCue = (st, m) => String((st && st.code) || m.status || "").slice(0, 3);
  function rotOf(m, out) {
    const hd = headingOf(m);
    return hd !== null ? hd : out || 0;                   // in quarters: the way out; else north
  }
  // #1661: a live rig drawn where the hub says (spot: on the street, not in the building its phone is in); held: its
  // phone has left it, so it is not drawn on
  const onStreet = (m) => (m.place !== "position" || !m.spot ? m
    : { ...m, lon: m.spot.ll[0], lat: m.spot.ll[1], heading: m.spot.heading, ...(m.spot.held ? { speed: 0 } : {}) });
  // a department placeholder (DPT239 ...: its unit row's placeholder flag, #400; mapview.is_placeholder), not apparatus:
  // the hub never sends one; if one comes (flagged on its marker or its unit row), it is never drawn, counted, listed or
  // followed
  function drawable(M) {
    const ms = (M && M.markers) || [];
    const units = typeof cad !== "undefined" && cad && cad.state && cad.state.units;
    const ph = new Set((units || []).filter((u) => u.placeholder).map((u) => u.name));
    return (ph.size || ms.some((m) => m.placeholder) ? ms.filter((m) => !m.placeholder && !ph.has(m.unit)) : ms).map(onStreet);
  }
  const ICON_NAMES = { engine: "engine", ladder: "ladder", tower: "tower ladder", rescue: "rescue", suv: "car", arff: "crash truck",
                       other: "" };
  const CLASS_ORDER = { act: 0, idle: 1, oos: 2 };
  // the numbers of the open calls a rig is on (#384: the hub's incident_numbers; an older hub: its one call)
  const callsOf = (m) => (Array.isArray(m.incident_numbers) && m.incident_numbers.length ? m.incident_numbers
    : m.incident_number ? [m.incident_number] : []);
  // a firehouse's list's head (#384): "11 rigs · 7 in quarters · 2 on calls · 2 OOS", the parts that are not 0
  function stationCounts(rigs) {
    if (!rigs.length) return "No rigs";
    const n = (c) => rigs.filter((m) => rigClass(m) === c).length;
    return [`${rigs.length} rig${rigs.length === 1 ? "" : "s"}`, n("idle") && `${n("idle")} in quarters`,
            n("act") && `${n("act")} on call${n("act") === 1 ? "" : "s"}`, n("oos") && `${n("oos")} OOS`]
      .filter(Boolean).map((t) => t.replace(/ /g, "\u00a0")).join(" · ");                // a part never split across lines
  }

  // ---- our units followed and lit up (#358): one state for every map ----------------------------------------------
  const UNIT_ZOOM = 15;                // a rig followed or picked: centred at least this close
  const FOLLOW_MIN_ZOOM = 13;          // #473: a rig followed from a click: zoomed in (to UNIT_ZOOM) only from below this
  // the words for a rig's status on its chip and in its box: an estimate on its way home "Returning", else its status
  const SOLO = new Set(["position", "returning", "route", "enroute"]);   // places a rig is drawn on its own (a full target)
  const statusWords = (m, st) => (m.est && m.home_line ? "Returning" : st.name);
  const KT_MS = 1852 / 3600;           // m/s in a knot (glide.js reads kt; the ingest shape's speed is m/s)
  const STALE_S = 60, MAX_AGE_S = 300, HORIZON_S = 8;   // an older hub: mapview.py's POSITION_STALE_S / _MAX_AGE_S / _HORIZON_S
  const MIN_MS = 2;                    // slower than this a rig is stopped: drawn at its fix, never drawn on
  const HOLD_M = 30;                   // a stopped rig's fix this close to where it is drawn: held there (never eased back)
  const PAN_MS = (window.MapFollow && MapFollow.PAN_MS) || 250;   // a followed rig standing still: looked at this often
  const LINE_MS = 250;                 // the lines from moving marks (to the call, the routes) re-set at most ~4 Hz
  const FRAME_MS = 50, MAX_FRAME_MS = 250, STEP_PX = 0.75;   // as aircraft.js: redrawn as often as the fastest moves STEP_PX
  const AGE_MS = 1000;                 // the chips' ages and the follow chip's words: once a second (a timer, not frames)
  const rigMaps = new Set(), rigLayers = new Set();
  const lights = window.MapFollow ? new MapFollow.Lights(() => redrawRigs()) : null;
  const skew = () => (typeof cad !== "undefined" && cad && cad.skew) || 0;
  const nowS = () => Date.now() / 1000 + skew();
  const agoS = (s) => (window.MapFollow ? MapFollow.ago(s * 1000) : `${Math.round(s)} s`);
  function redrawRigs() { for (const l of rigLayers) l.draw(); }
  function relabel() { for (const l of rigLayers) l.placeLabels(); }   // a reminder's minutes added (reminders.js)
  if (window.OnWay) OnWay.listen(redrawRigs, () => [...rigLayers].some((l) => l.shown() && l.peopleOn()));
  const avlOf = (M) => ({ stale_s: (M && M.avl && M.avl.stale_s) || STALE_S, max_age_s: (M && M.avl && M.avl.max_age_s) || MAX_AGE_S,
                          horizon_s: (M && M.avl && M.avl.horizon_s) || HORIZON_S });
  // a live fix: how old (s), stale, and how faded (full until stale, down to 0.35 by the time the hub drops it)
  function fixAge(m, M) {
    if (m.place !== "position" || typeof m.at !== "number") return null;
    const a = avlOf(M), age = Math.max(0, nowS() - m.at), stale = age > a.stale_s;
    return { age, stale, fade: stale ? Math.max(0.35, 1 - 0.65 * (age - a.stale_s) / Math.max(1, a.max_age_s - a.stale_s)) : 1 };
  }
  // A rig between fixes (not Motion.arc: that is aircraft's, still below 30 kt): on in a straight line along its heading
  // at the fix's speed; slower than MIN_MS, or no heading: stopped, at its fix. glide.js holds it at horizon_s.
  function straight(fix, dt) {
    const v = (fix.gs || 0) * KT_MS;
    if (!(v >= MIN_MS) || typeof fix.trk !== "number") return null;
    if (fix.path) return alongPath(fix, v * dt);              // #1661: along the street, not off it
    const d = v * dt, h = fix.trk * Math.PI / 180, R = 6371008.8;
    return { lon: fix.lon + (d * Math.sin(h)) / (R * Math.cos(fix.lat * Math.PI / 180)) * 180 / Math.PI,
             lat: fix.lat + (d * Math.cos(h)) / R * 180 / Math.PI, rot: fix.trk };
  }
  // d metres along the street ahead (held at its end), turned to it
  function alongPath(fix, d) {
    if (fix.path.length < 2) return null;                     // nowhere clear to go: held
    const g = geoOf({ coords: fix.path }), p = pointAt(g, Math.min(d, g.cum[g.cum.length - 1]));
    return { lon: p.ll[0], lat: p.ll[1], rot: p.brg === null ? fix.trk : p.brg };
  }
  // SNAP_S 10: a miss up to 10 s of its travel is closed by slowing or speeding it, not jumped (a rig's fixes are sparse)
  const glide = window.Glide ? Glide.follower(straight, { horizonS: HORIZON_S, staleS: STALE_S, SNAP_S: 10 }) : null;
  const drawn = new Map();             // unit -> [lon, lat] where its live fix was last drawn (held when stale or stopped)
  let fastest = 0;                     // m/s, the fastest moving rig (as it may be drawn catching up: x1.5)
  let fresh = 0;                       // frames still owed after a new state (a fix set this millisecond reads as settled)
  // each live fix handed to the follower once a state (the fix as it was when it was true, on this browser's clock)
  let fedFor = null;
  function feedGlide(M) {
    if (!glide || !M || M === fedFor) return;
    fedFor = M;
    const a = avlOf(M);
    glide.staleS = a.stale_s;
    glide.horizonS = a.horizon_s;
    const keep = new Set();
    fastest = 0;
    for (const m of drawable(M)) {
      if (m.place !== "position" || typeof m.at !== "number") continue;
      keep.add(m.unit);
      const hd = typeof m.heading === "number" ? m.heading : null, v = typeof m.speed === "number" ? m.speed : 0;
      if (v >= MIN_MS) fastest = Math.max(fastest, v * 1.5);
      glide.set(m.unit, { lon: m.lon, lat: m.lat, rot: hd || 0, at: (m.at - skew()) * 1000, trk: hd, gs: v / KT_MS,
                          path: m.spot && m.spot.ahead });
    }
    glide.forget(keep);
    for (const k of [...drawn.keys()]) if (!keep.has(k)) drawn.delete(k);
    fresh = 2;
  }
  // where a live fix's rig is drawn now: drawn on by the follower; never stepped back for going stale (held where it
  // was drawn, hollow) or for a stopped fix just behind where it was drawn (held, < HOLD_M)
  function fixWhere(m, M) {
    const fx = fixAge(m, M), last = drawn.get(m.unit);
    const g = glide ? glide.where(m.unit, Date.now()) : null;
    let at = g ? [g.lon, g.lat] : [m.lon, m.lat];
    if (last && fx && fx.stale) at = last;
    else if (last && !m.spot && !((m.speed || 0) >= MIN_MS) && Glide.metres({ lon: last[0], lat: last[1] }, { lon: m.lon, lat: m.lat }) < HOLD_M) at = last;
    drawn.set(m.unit, at);
    return at;
  }
  // Frames only while something moves on a map on screen: a rig drawn on or catching up (glide.busy: parked and stale
  // ones settle and stop), a rig followed, or the frames owed after a new state; each map redrawn once its fastest rig
  // has moved STEP_PX there. The ages tick on a one-second timer while any live fix is drawn.
  // #453: only rigs moved by the estimate (ticked a few times a second): the loop sleeps between ticks (a timer), no
  // frames in between. #887: live fixes, a follow and a glide to a new place too: ticked each time the fastest rig moves
  // STEP_PX at the map's zoom (a followed one too; a glide FRAME_MS), and no frame asked for on the vsyncs between (once
  // AVL fixes are live that was a frame on every vsync for as long as a rig drove). The frames owed after a new state
  // (fresh) still run on the next vsyncs. A zoom, or a map coming on screen, wakes it.
  let raf = 0, ageTimer = 0, sleepT = 0;
  const visible = () => typeof document === "undefined" || document.visibilityState !== "hidden";
  const wanted = () => visible() && [...rigLayers].some((l) => l.moving());
  function animate() {
    if (!raf && !sleepT && typeof requestAnimationFrame === "function" && wanted()) raf = requestAnimationFrame(frame);
    if (fixesShown() && !ageTimer) ageTimer = setInterval(ageTick, AGE_MS);
    else if (!fixesShown() && ageTimer) { clearInterval(ageTimer); ageTimer = 0; }
  }
  const aged = (l) => (l.hasFix || l.people.size > 0) && l.shown();     // something here whose age is told
  const fixesShown = () => visible() && [...rigLayers].some(aged);
  // the ages, once a second; no live fix on a map on screen any more (the Radio or Settings view): the timer stops itself
  function ageTick() {
    if (!fixesShown()) { clearInterval(ageTimer); ageTimer = 0; return; }
    for (const l of rigLayers) if (aged(l)) l.draw();
  }
  function wake() {
    if (sleepT) { clearTimeout(sleepT); sleepT = 0; }
    animate();
  }
  function frame(ts) {
    raf = 0;
    if (!wanted()) return;
    let wait = Infinity;
    for (const l of rigLayers) {
      if (!l.moving()) continue;
      const ms = l.frameMs();
      if (ts - (l.tickedAt || 0) >= ms - 2) { l.tickedAt = ts; l.tick(); }
      wait = Math.min(wait, (l.tickedAt || 0) + ms - ts);
    }
    const owed = fresh > 0;
    if (fresh > 0) fresh -= 1;
    if (owed || !(wait < Infinity) || typeof setTimeout !== "function") raf = requestAnimationFrame(frame);
    else sleepT = setTimeout(() => { sleepT = 0; if (!raf) raf = requestAnimationFrame(frame); }, Math.max(0, wait - 8));
  }
  if (typeof document !== "undefined" && document.addEventListener) {
    document.addEventListener("visibilitychange", animate);
    // a talker chip (radio.js's strip, the Overview's): that rig centred on a map, ringed for a while
    document.addEventListener("click", (e) => {
      const c = e.target && e.target.closest && e.target.closest(".talk-chip[data-rig]");
      if (c) focusUnit(c.dataset.rig);
    });
  }
  const onMap = (name) => !!(typeof cad !== "undefined" && cad && cad.state && cad.state.map
                             && drawable(cad.state.map).some((m) => m.unit === name));
  // the map to show a rig on: the large one if open, else the first on screen that follows (never the new call's or
  // the wall board's)
  function shownRigMap() {
    if (views.bigOpen && views.big) return views.big;
    return window.MapFollow ? MapFollow.shownMap([...rigMaps].filter((r) => r.fol)) : null;
  }
  // A row's Follow or a talker chip: only on a map already on screen that shows the rig. Never a view switch (a new
  // call's draft, an edit form, an incident with no map shown stay as they are): false, and the caller flashes its row.
  function pickUnit(name, follow) {
    if (!name || !onMap(name)) return false;
    const rm = shownRigMap();
    if (!rm || !rm.layer.chips.has(name)) return false;
    return follow ? rm.followUnit(name) : rm.focusUnit(name);
  }
  const followUnit = (name) => pickUnit(name, true);     // a unit-board or incident row's Follow
  const focusUnit = (name) => pickUnit(name, false);     // a talker chip: centred and ringed, not followed
  function hoverUnits(names) { if (lights && lights.hover(names)) redrawRigs(); }   // a row hovered: its rig ringed wider

  // where a rig's mark is drawn now, for the lines from it (the call line, its route): a live fix where it was last
  // drawn on (fixWhere, on the frames), else where the hub put it
  const markAt = (m) => (m.place === "position" ? (drawn.get(m.unit) || [m.lon, m.lat]) : [m.lon, m.lat]);
  // ---- the probable path (#360) ----------------------------------------------------------------------------------
  const routeOf = (M, m) => ((M && M.routes) || []).find((r) => r.kind !== "back" && r.unit === m.unit && r.incident_id === m.incident_id) || null;
  // ---- estimated motion along the route (#453) ----------------------------------------------------------------------
  const EST_MS = 125;                  // an estimated rig moved and turned at most ~8 Hz
  const SETTLE_MS = 1200;              // a rig taking a new place (on location, released, home) glides there this long
  const TOAST_MS = 3000;               // a follow ended at quarters: its word shown this long
  const backOf = (M, m) => ((M && M.routes) || []).find((r) => r.kind === "back" && r.unit === m.unit) || null;
  const geos = new WeakMap();          // a route (one state's object) -> its points and metres along (once)
  function geoOf(r) {
    let g = geos.get(r);
    if (g) return g;
    const c = r.coords, cum = [0];
    for (let i = 1; i < c.length; i++) cum.push(cum[i - 1] + km(c[i - 1], c[i]) * 1000);
    g = { c, cum };
    geos.set(r, g);
    return g;
  }
  // routes.py along_at: metres along at t (hub epoch s): from rest over ease_s up to mps, never past hold_m, held at stop
  function alongAt(mv, t) {
    if (typeof mv.stop === "number") t = Math.min(t, mv.stop);
    const dt = t - mv.t0, v = mv.mps || 0, e = mv.ease_s || 0;
    if (!(dt > 0)) return 0;
    const d = e > 0 ? v * (dt - e * (1 - Math.exp(-dt / e))) : v * dt;
    return Math.min(mv.hold_m, Math.max(0, d));
  }
  // {ll, brg (degrees, the road's way there), i (its segment)} d metres along
  function pointAt(g, d) {
    const { c, cum } = g;
    let i = 0;
    while (i < c.length - 2 && cum[i + 1] <= d) i++;
    while (i < c.length - 2 && cum[i + 1] - cum[i] <= 0) i++;
    const a = c[i], b = c[i + 1], seg = cum[i + 1] - cum[i], k = seg > 0 ? Math.max(0, Math.min(1, (d - cum[i]) / seg)) : 0;
    const kx = Math.cos((a[1] * Math.PI) / 180);
    const brg = seg > 0 ? ((Math.atan2((b[0] - a[0]) * kx, b[1] - a[1]) * 180) / Math.PI + 360) % 360 : null;
    return { ll: [a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k], brg, i };
  }
  // A rig moved by the estimate (no live fix, not at a call), on its way to a call or home: {r, g, d, ll, brg, moving}
  // or null. moving: not yet held short of the call, not stopped, not home: it wants frames.
  // overdue: held short of the call OVERDUE_S past its estimated arrival, still not on location (faded, "overdue")
  const OVERDUE_S = 120;
  function motionOf(m, M) {
    if (m.place === "position" || m.place === "incident") return null;
    const r = m.home_line ? (m.place === "returning" ? backOf(M, m) : null) : m.line_to ? routeOf(M, m) : null;
    if (!r || !r.move || !Array.isArray(r.coords) || r.coords.length < 2) return null;
    const g = geoOf(r), t = nowS(), d = alongAt(r.move, t), p = pointAt(g, d), held = typeof r.move.stop === "number";
    return { r, g, d, ll: p.ll, brg: p.brg, i: p.i, moving: !held && d < r.move.hold_m && t < r.move.done_at,
             overdue: r.kind !== "back" && !held && t > r.move.done_at + OVERDUE_S };
  }
  // the hub's markers as drawn: a rig moved by the estimate is its own group at its estimate (place "route" on its way to a
  // call from its firehouse), marked est; one the hub placed by an estimate (est: started away from its firehouse) stays
  // marked est while it waits there
  function withEst(ms, M) {
    return ms.map((m) => {
      const mo = motionOf(m, M);
      // #1752: not started yet (turnout): its estimated place is still its own firehouse
      if (mo && m.place === "station" && !(mo.d > 0)) return { ...m, est: true };
      if (mo) return { ...m, est: true, place: m.place === "station" ? "route" : m.place, group: `unit:${m.unit}`, ring: 0 };
      if (m.est) return m.place === "position" || m.place === "incident" ? { ...m, est: false } : m;
      return m;
    });
  }
  // the route ahead of an estimated rig: from its estimate on
  // its route ahead from a point at most ROUTE_STEP_M behind it (under the vehicle): the line is made again only when it
  // has gone that far or passed a bend, not on every tick
  const ROUTE_STEP_M = 20;
  function restOf(e) {
    const p = pointAt(e.g, Math.floor(e.d / ROUTE_STEP_M) * ROUTE_STEP_M);
    return [p.ll, ...e.g.c.slice(p.i + 1)];
  }
  let routeIds = 0;
  const routeId = (g) => g.id || (g.id = ++routeIds);
  // the route's points from the mark on: [mark, ...the rest]. The nearest segment to the mark, looked for near where the
  // hub last had the rig along it (along_m: from a little behind to ALONG_AHEAD_M ahead, as the mark is drawn on
  // between fixes), a tie going to the EARLIER segment: a route that doubles back on a street keeps its first leg.
  const ALONG_BACK_M = 100, ALONG_AHEAD_M = 1000;
  function routeFrom(coords, at, alongM) {
    if (!Array.isArray(coords) || coords.length < 2) return null;
    const kx = Math.cos((at[1] * Math.PI) / 180), M_DEG = 111320;
    const near = (lo, hi) => {
      let best = Infinity, bi = -1, run = 0;
      for (let i = 0; i < coords.length - 1; i++) {
        const [x1, y1] = coords[i], [x2, y2] = coords[i + 1];
        const dx = (x2 - x1) * kx, dy = y2 - y1, ll = dx * dx + dy * dy, seg = Math.sqrt(ll) * M_DEG;
        if (run + seg >= lo && run <= hi) {
          const t = ll ? Math.max(0, Math.min(1, (((at[0] - x1) * kx) * dx + (at[1] - y1) * dy) / ll)) : 0;
          const ex = (x1 + (x2 - x1) * t - at[0]) * kx, ey = y1 + (y2 - y1) * t - at[1], d = ex * ex + ey * ey;
          if (d < best) { best = d; bi = i; }
        }
        run += seg;
      }
      return bi;
    };
    let bi = typeof alongM === "number" ? near(alongM - ALONG_BACK_M, alongM + ALONG_AHEAD_M) : -1;
    if (bi < 0) bi = near(-Infinity, Infinity);
    const rest = coords.slice(bi + 1);
    if (rest.length > 1 && Math.abs(rest[0][0] - at[0]) < 1e-9 && Math.abs(rest[0][1] - at[1]) < 1e-9) rest.shift();
    return [at, ...rest];
  }

  // ---- the area's frame (#218): what a map with no call open (the Overview, the wall board) looks at ---------------
  // Our area (scene.home.bounds: Port Chester and Rye Brook, roads.AREA_BBOX) and every open call with a real point
  // within AREA_KM of home. Never a layer's features (a district's polygon runs out over the Sound), a far point (a
  // pick or a geocode across the water had the Overview showing Long Island) or a missing one read as 0.
  function goodLL(lon, lat) {          // a point that can be on our map: numbers, in range, neither one 0
    return typeof lon === "number" && typeof lat === "number" && Number.isFinite(lon) && Number.isFinite(lat)
      && Math.abs(lon) <= 180 && Math.abs(lat) <= 90 && lon !== 0 && lat !== 0;
  }
  function km([lon1, lat1], [lon2, lat2]) {
    const r = Math.PI / 180, a = Math.sin(((lat2 - lat1) * r) / 2) ** 2
      + Math.cos(lat1 * r) * Math.cos(lat2 * r) * Math.sin(((lon2 - lon1) * r) / 2) ** 2;
    return 12742 * Math.asin(Math.min(1, Math.sqrt(a)));
  }
  function homeBox(home) {             // [w, s, e, n]: the scene's bounds, else a box around its centre
    const b = home && home.bounds, c = home && home.center;
    if (Array.isArray(b) && b.length === 4 && goodLL(b[0], b[1]) && goodLL(b[2], b[3]) && b[0] < b[2] && b[1] < b[3]) return b.slice();
    if (Array.isArray(c) && goodLL(c[0], c[1])) return [c[0] - HOME_PAD, c[1] - HOME_PAD, c[0] + HOME_PAD, c[1] + HOME_PAD];
    return null;
  }
  // [[lon, lat], ...] of the calls that count: a real point within `within` km of home (its centre, else its box's)
  function areaCalls(home, calls, within = AREA_KM) {
    const box = homeBox(home);
    if (!box) return [];
    const c = home.center && goodLL(home.center[0], home.center[1]) ? home.center : [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2];
    return (calls || []).filter((p) => p && goodLL(p.lon, p.lat) && km(c, [p.lon, p.lat]) <= within).map((p) => [p.lon, p.lat]);
  }
  // [[w, s], [e, n]]: our area and the calls in it; null with no home at all
  function areaBounds(home, calls, within = AREA_KM) {
    const box = homeBox(home);
    if (!box) return null;
    let [w, s, e, n] = box;
    for (const [lon, lat] of areaCalls(home, calls, within)) {
      w = Math.min(w, lon); e = Math.max(e, lon); s = Math.min(s, lat); n = Math.max(n, lat);
    }
    return [[w, s], [e, n]];
  }

  // ---- people on their way to the firehouse in their own cars (#1405, onway.js) ----------------------------------
  // A person, never a unit: a small figure of its own, the rig they said beside it. No line, no distance, never framed.
  const MOVE_MS = 4000;                // a new place is moved to over about the time between two asks
  const JUMP_M = 556;                  // farther than this is not a drive between two asks: put there (glide.js SNAP_M)
  const SAME_PX = 10;                  // figures this close on screen: one label and one box for them all
  const PERSON = '<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="4.2" r="3.2"/>'
    + '<path d="M2.2 15c0-4.2 2.4-6.6 5.8-6.6s5.8 2.4 5.8 6.6z"/></svg>';
  const personName = (p) => Who.text(p.person, { callsign: false });
  const rigsOf = (ps) => [...new Set(ps.map((p) => p.rig.name))]
    .map((r) => { const n = ps.filter((p) => p.rig.name === r).length; return n > 1 ? `${r} ×${n}` : r; }).join(" ");

  // ---- RigLayer: pins, rig chips, lines and the station box on a MapLibre map -------------------

  class RigLayer {
    // opts: {host (the map's box, for the overlays), pins, unset, editable, operator(), onPick(id)}
    constructor(map, opts) {
      this.map = map;
      this.opts = opts;
      this.pins = new Map();
      this.chips = new Map();
      this.badges = new Map();         // station name -> its badge (#376): {marker, el, sig}
      this.marks = new Map();          // #1752: rigs on top of one another, or still in quarters: key -> {marker, el, sig, rigs}
      this.groups = new Map();         // the first rig of a mark at a call -> its units (cluster)
      this.rows = new Map();           // unit -> {out} for a rig in its firehouse's row
      this.houses = new Map();         // firehouse name -> how the style draws it (badge, moved behind its row)
      this.markOpen = null;            // the mark whose list the box shows
      this.band = null;                // the zoom band the rigs are laid out for (#376): set on zoomend and a new state
      this.auto = () => false;         // RigMap: on its automatic frame (not moved by hand)
      this.data = null;
      this.focus = null;
      this.lineSig = "";
      this.routeSig = "";
      this.far = false;
      this.unsetOpen = false;
      this.people = new Map();         // person id -> their figure (#1405): {marker, el, lbl, p, from, to, t0}
      this.peopleOn = () => true;      // RigMap: the map's "People to the firehouse" layer
      this.fol = null;                 // the map's follower (RigMap: mapfollow.js), none on a manual map
      this.onFollow = null;            // RigMap: follow a rig (the picker's or the box's Follow)
      rigLayers.add(this);
      if (opts.unset) {
        this.unsetBox = h("div", "cm-unset");
        this.unsetBox.hidden = true;
        opts.host.append(this.unsetBox);
      }
      this.pop = h("div", "cm-pop");
      this.pop.hidden = true;
      this.pop.addEventListener("keydown", (e) => { if (e.key === "Escape") { e.stopPropagation(); this.closePicker(); } });
      opts.host.append(this.pop);
      const init = () => {
        if (!map.getSource("cm-lines")) {
          map.addSource("cm-lines", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
          map.addLayer({
            id: "cm-lines", type: "line", source: "cm-lines",
            layout: { "line-cap": "round", "line-join": "round" },
            paint: { "line-color": ["get", "color"], "line-width": ["case", ["get", "home"], 1.6, 2.5],
                     "line-opacity": ["case", ["get", "home"], 0.7, 0.9], "line-dasharray": [1.6, 1.6] },
          }, map.getLayer("firehouse") ? "firehouse" : undefined);
        }
        if (!map.getSource("cm-routes")) {            // the probable paths (#360) and a followed rig's trail
          map.addSource("cm-routes", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
          map.addLayer({
            id: "cm-trail", type: "line", source: "cm-routes", filter: ["==", ["get", "trail"], true],
            layout: { "line-cap": "round", "line-join": "round" },
            paint: { "line-color": ["get", "color"], "line-width": 3, "line-opacity": 0.3 },
          }, map.getLayer("firehouse") ? "firehouse" : undefined);
          map.addLayer({
            id: "cm-routes", type: "line", source: "cm-routes", filter: ["!=", ["get", "trail"], true],
            layout: { "line-cap": "round", "line-join": "round" },
            paint: { "line-color": ["get", "color"], "line-width": ["case", ["to-boolean", ["get", "home"]], 1.6, 2.5],
                     "line-opacity": ["case", ["to-boolean", ["get", "home"]], 0.7, 0.85], "line-dasharray": [1.4, 1.2] },
          }, map.getLayer("firehouse") ? "firehouse" : undefined);
        }
        this.ready = true;
        this.draw();
      };
      // A map created here waits for its style; one already up (the monitor's) may be busy loading
      // tiles (isStyleLoaded() false, "load" long gone): try now, else when it's idle.
      const tryInit = () => {
        if (this.ready) return;
        try { init(); } catch (e) { map.once("idle", tryInit); }
      };
      if (map.isStyleLoaded() || map.loaded()) tryInit();
      else { map.once("load", tryInit); map.once("idle", tryInit); }
      map.on("zoom", () => {
        if (this.ready && this.shown()) wake();         // closer in, the rigs move faster on screen: ticked more often
        this.setScale();                                // #427: the vehicles to scale close in (one style property)
        const far = map.getZoom() < FAR_ZOOM;
        if (far !== this.far) { this.far = far; opts.host.classList.toggle("cm-far", far); this.setBand(); this.draw(); }
      });
      // #376: laid out again only if the band changed; moveend too: a drag takes the map off its automatic frame
      const settle = () => { this.scaleNow(); if (this.setBand() | this.parkStale() | this.relayStale()) this.draw(); else this.placeLabels(); };
      map.on("zoomend", settle);
      map.on("moveend", settle);
    }

    // #427: px a metre on the page (--ppm on the map: each vehicle's CSS size), 0 while every one is at its least size
    // once a frame at most while zooming (scaleNow on zoomend); cm-near on the map: the full detail (the ladder's rungs,
    // the boom) only once an engine is drawn twice its least length, else the status-tinted body stays the most of it
    setScale() {
      if (this.scaleRaf) return;
      if (typeof requestAnimationFrame !== "function") { this.scaleNow(); return; }
      this.scaleRaf = requestAnimationFrame(() => { this.scaleRaf = 0; this.scaleNow(); });
    }
    scaleNow() {
      const ppm = pxPerM(this.map), v = ppm >= SCALE_PPM ? Math.round(ppm * 100) / 100 : 0;
      if (v === this.ppm) return;
      this.ppm = v;
      try {
        const c = this.map.getContainer();
        c.style.setProperty("--ppm", String(v));
        c.classList.toggle("cm-near", v * V.engine.len >= 2 * V.engine.minl);
      } catch (_) { /* */ }
    }
    // #1752: zoomed far enough that the rows or the marks must be worked out again (on zoomend, never on a frame)
    relayStale() {
      if (this.rowPpm && Math.abs(pxPerM(this.map) / this.rowPpm - 1) > 0.02) return true;
      if (!this.drawn) return false;
      const groups = this.cluster(this.drawn);
      return JSON.stringify([...groups]) !== JSON.stringify([...this.groups])
        || JSON.stringify([...this.lyingOn(this.drawn, groups)]) !== JSON.stringify([...this.over]);
    }
    // the zoom band for the rigs' sizes (#376), from the map's zoom now and this map's zooms; true if it changed
    setBand() {
      let zoom;
      try { zoom = this.map.getZoom(); } catch (_) { return false; }
      const b = bandOf(zoom, zoomsOf(this.data && this.data.map, this.opts.board), this.auto());
      const changed = !this.band || b.detail !== this.band.detail || b.active !== this.band.active;
      this.band = b;
      return changed;
    }

    // opt.draw false: the data only (RigMap.update draws once, after it has framed the map)
    update(data, focus, opt) {
      this.data = data;
      this.focus = focus || null;
      feedGlide(data && data.map);
      if (opt && opt.draw === false) return;
      this.setBand();                  // the zooms may have changed (Settings > App > Console > General > Map display)
      this.draw();
    }

    draw() {
      if (!this.ready || !this.data || !this.data.map) return;
      const M = this.data.map, lists = this.data.lists;
      if (this.opts.pins) this.drawPins(M.incidents || [], lists);
      const ms = this.parked(withEst(drawable(M), M).map((m) => this.atHome(m)), M);   // #453: the rigs moved by the estimate; on location: parked
      this.drawPeople(M);              // before the rigs: their labels are placed with the rigs'
      this.drawChips(ms, lists);
      this.drawLines(ms, lists);
      if (this.unsetBox) this.drawUnset(M.unset || []);
      this.followTick(true);
      animate();
    }

    // #1752: a fix the hub says is in quarters: the firehouse's point, no fix drawn. A sent rig we see is always drawn.
    atHome(m) {
      if (m.place !== "position" || !m.quarters || rigClass(m) === "act") return m;
      const f = this.house(m.station);
      if (!f || !f.ll) return m;
      return { ...m, place: "station", group: `station:${m.station}`, lon: f.ll[0], lat: f.ll[1], heading: undefined,
               speed: undefined, at: undefined };
    }
    // #1752: whether this firehouse's row is drawn now
    rowsAt(name) {
      return !!(this.band && this.band.detail)
        && ((this.opts.quarters || QUARTERS) === "always" || (!this.opts.board && this.stationOpen === name));
    }
    // the list opened or closed: its firehouse's row drawn or taken away
    syncRow() {
      if ((this.rowOpen || null) !== (this.stationOpen || null)) this.draw();
    }

    drawPeople(M) {
      const on = !!window.OnWay && this.peopleOn();
      if (on && this.shown()) OnWay.want();
      const now = Date.now(), seen = new Set();
      for (const p of on ? OnWay.places() : []) {
        const fx = fixAge({ place: "position", at: p.at }, M);
        if (fx && fx.age > avlOf(M).max_age_s) continue;
        const id = p.person.id, at = p.spot ? p.spot.ll : [p.lon, p.lat];          // #1661: on the street
        let rec = this.people.get(id);
        if (!rec) {
          const e = h("button", "cm-onway"), fig = h("span", "fig"), lbl = h("span", "lbl");
          e.type = "button";
          fig.innerHTML = PERSON;
          e.append(fig, lbl);
          e.addEventListener("click", (ev) => { ev.stopPropagation(); this.openPerson(id); });
          rec = { el: e, lbl, lblAt: "", to: at, at, t0: 0,
                  marker: new maplibregl.Marker({ element: e, anchor: "center" }).setLngLat(at).addTo(this.map) };
          this.people.set(id, rec);
        } else if (rec.to[0] !== at[0] || rec.to[1] !== at[1]) {
          rec.from = rec.at;
          rec.to = at;
          rec.t0 = km(rec.from, rec.to) * 1000 > JUMP_M ? now - MOVE_MS : now;
        }
        seen.add(id);
        rec.p = p;
        this.move(rec, now);
        const stale = p.stale || !!(fx && fx.stale);
        const cls = [...rec.el.classList].filter((c) => c.startsWith("maplibregl-")).join(" ");
        rec.el.className = `${cls} cm-onway` + (stale ? " stale" : "")
          + (this.focus && String(this.focus.id) !== p.incident_id ? " other" : "");
        rec.el.style.opacity = stale && fx ? String(Math.round(fx.fade * 100) / 100) : "";
      }
      for (const [id, rec] of this.people) if (!seen.has(id)) { rec.marker.remove(); this.people.delete(id); }
      this.peopleWords();
    }
    // where a figure is now, on the way from where it was to its newest place
    move(rec, now) {
      if (!rec.t0) return;
      const k = Math.min(1, (now - rec.t0) / MOVE_MS);
      rec.at = k < 1 ? [0, 1].map((i) => rec.from[i] + (rec.to[i] - rec.from[i]) * k) : rec.to;
      if (k >= 1) rec.t0 = 0;
      rec.marker.setLngLat(rec.at);
    }
    walking() { return [...this.people.values()].some((r) => r.t0); }
    // those whose figures are on top of this one (itself too)
    together(rec) {
      let at;
      try { at = this.map.project(rec.at); } catch (_) { return [rec]; }
      return [...this.people.values()].filter((r) => {
        const q = this.map.project(r.at);
        return r === rec || Math.hypot(q.x - at.x, q.y - at.y) < SAME_PX;
      });
    }
    personLines(p) {
      const fx = fixAge({ place: "position", at: p.at }, this.data && this.data.map);
      return [personName(p), p.rig.name, "To the firehouse", fx ? `${agoS(fx.age)} ago` : ""].filter(Boolean);
    }
    // each figure's hover and label: figures on top of one another share one label, on the first of them
    peopleWords() {
      const told = new Set();
      for (const rec of this.people.values()) {
        const near = this.together(rec);
        rec.el.title = near.map((r) => [...this.personLines(r.p),             // (a chief's rank and quals: on hover)
          ...(Who.parts(r.p.person).chief ? Who.hover(r.p.person) : [])].join(", ")).join("\n");
        rec.el.setAttribute("aria-label", rec.el.title);
        rec.text = told.has(rec) ? "" : rigsOf(near.map((r) => r.p));
        rec.lbl.textContent = rec.text;
        rec.lbl.hidden = !rec.text;
        for (const r of near) told.add(r);
      }
      if (this.box && this.pop.contains(this.box.body) && !this.pop.hidden) {      // the open box kept to the list
        if (this.people.has(this.box.id)) this.fillPerson(); else this.closePicker();
      }
    }
    openPerson(id) {
      if (!this.people.has(id)) return;
      this.stationOpen = this.markOpen = null;         // the box is theirs now
      this.syncRow();
      this.box = { id, body: h("div", "cm-who") };
      const close = h("button", "mini quiet", "Close");
      close.type = "button";
      close.setAttribute("data-local", "");
      close.addEventListener("click", (e) => { e.stopPropagation(); this.closePicker(); });
      const row = h("div", "row");
      row.append(close);
      this.pop.replaceChildren(this.box.body, row);
      this.pop.hidden = false;
      this.fillPerson();
    }
    fillPerson() {
      const blocks = this.together(this.people.get(this.box.id)).map((r) => {
        const [name, rig, to, age] = this.personLines(r.p), b = h("div");
        const head = h("div", "cm-pop-head");
        head.append(h("b", "", name));
        head.title = Who.hover(r.p.person).join("\n");
        b.append(head, h("div", "small", `${rig} · ${to}`), h("div", "dim small", age || ""));
        return b;
      });
      this.box.body.replaceChildren(...blocks);
    }

    // the rigs on location parked on the street (streetpark.js), sized as drawn here
    parked(ms, M) {
      if (!window.StreetPark) return ms;
      const ppm = pxPerM(this.map);
      try {
        return StreetPark.park(ms, M, ppm, (icon, p) => vehPx(icon, p, false), this.park || (this.park = {}));
      } catch (e) {                                       // at the calls' points then: the rigs are always drawn
        console.warn("parking:", e);
        return ms;
      }
    }
    parkStale() { return !!(window.StreetPark && this.park && StreetPark.stale(this.park, pxPerM(this.map))); }

    // where a rig's chip goes now: a live fix drawn on by the follower (fixWhere), else where the hub put it
    where(m) {
      if (m.place === "position" && typeof m.at === "number") return fixWhere(m, this.data && this.data.map);
      const e = m.est ? motionOf(m, this.data && this.data.map) : null;     // #453: the estimate now
      return e ? e.ll : [m.lon, m.lat];
    }
    // #453: a rig not on a live fix put where it is drawn now: its estimate (turned to the road), gliding to a new place
    // (SETTLE_MS: from where it was drawn, and its place in a row with it); position, offset and --rot only
    put(rec) {
      const m = rec.m, M = this.data && this.data.map, now = Date.now();
      const e = m.est ? motionOf(m, M) : null, live = m.place === "position" && typeof m.at === "number";
      let ll = live ? fixWhere(m, M) : e && m.place !== "station" ? e.ll : [m.lon, m.lat], off = rec.off || [0, 0];
      const s = rec.settle;
      if (s) {
        const k = Math.min(1, (now - s.t0) / SETTLE_MS), q = k * k * (3 - 2 * k);
        ll = [s.ll[0] + (ll[0] - s.ll[0]) * q, s.ll[1] + (ll[1] - s.ll[1]) * q];
        off = [Math.round(s.off[0] + (off[0] - s.off[0]) * q), Math.round(s.off[1] + (off[1] - s.off[1]) * q)];
        if (k >= 1) rec.settle = null;
      }
      rec.marker.setLngLat(ll);
      if (off[0] !== (rec.offAt || [0, 0])[0] || off[1] !== (rec.offAt || [0, 0])[1]) { rec.marker.setOffset(off); rec.offAt = off; }
      if (e && e.brg !== null && m.place !== "station") this.turn(rec, e.brg);   // (in quarters: by "out", never the route)
      return e;
    }
    // the vehicle turned to rot (degrees), the shorter way round from where it pointed (eased by CSS); only on a change
    turn(rec, rot) {
      const r = typeof rec.rot === "number" ? rec.rot + ((((rot - rec.rot) % 360) + 540) % 360 - 180) : rot;
      if (typeof rec.rot === "number" && Math.abs(r - rec.rot) < 1) return;
      rec.el.style.setProperty("--rot", `${r}deg`);
      rec.rot = r;
      rec.as = Math.abs(Math.sin(rot * Math.PI / 180));
      rec.ac = Math.abs(Math.cos(rot * Math.PI / 180));
      rec.el.style.setProperty("--as", rec.as.toFixed(3));
      rec.el.style.setProperty("--ac", rec.ac.toFixed(3));
    }
    // on screen: kept (MapFollow.screen: read on a resize or a change in view), not read on every frame (#887)
    shown() {
      if (!this.screen) {
        if (!window.MapFollow || !MapFollow.screen) { try { return !!this.map.getContainer().offsetParent; } catch (_) { return false; } }
        this.screen = MapFollow.screen(this.map, () => { this.tickedAt = 0; wake(); });   // shown again: ticked at once
      }
      return this.screen.shown();
    }
    // anything to animate here: a live fix moving or catching up (not a parked or a stale one: they settle), a rig
    // followed, or the frames owed after a new state
    moving() {
      return !!(this.ready && this.shown() && ((this.fol && this.fol.id) || this.estBusy || this.walking()
                                               || (this.hasFix && (fresh > 0 || (glide && glide.busy())))));
    }
    fixMoving() { return !!(this.hasFix && (fresh > 0 || (glide && glide.busy()))); }
    // a live fix, a follow or a glide to a new place: ticked by its pace on screen (frameMs); else the estimate's (#453)
    smooth() { return !!(this.fixMoving() || this.settling || this.folBusy()); }
    // #473: the rig followed is moving (an estimate on its way, a glide, a live fix drawn on): ticked each time it moves
    // STEP_PX (#887; the camera eases between: mapfollow.js); a followed rig standing still is looked at again only every PAN_MS (the loop sleeps between)
    folBusy() {
      const rec = this.fol && this.fol.id ? this.chips.get(this.fol.id) : null;
      return !!(rec && (rec.settle || (rec.m.est && rec.moving) || (rec.m.place === "position" && this.fixMoving())));
    }
    // how often to tick this map: each time the fastest rig has moved STEP_PX on it at its zoom (aircraft.js frameMs)
    // #453: rigs moved only by the estimate: at most every EST_MS (FRAME_MS while one glides to a new place)
    frameMs() {
      if (this.walking()) return FRAME_MS;
      const fix = this.fixMoving(), v = Math.max(fix ? fastest : 0, this.estBusy ? this.estV || 0 : 0);
      let ms;
      try {
        const metresPerPx = 40075016.686 * Math.cos(this.map.getCenter().lat * Math.PI / 180) / (512 * 2 ** this.map.getZoom());
        const pxPerS = v / metresPerPx;
        ms = Math.max(FRAME_MS, Math.min(MAX_FRAME_MS, pxPerS > 0 ? 1000 * STEP_PX / pxPerS : MAX_FRAME_MS));
      } catch (_) { ms = FRAME_MS; }
      // followed: while it moves as often as it moves STEP_PX (FRAME_MS for a glide, its speed unknown); still, PAN_MS
      if (this.fol && this.fol.id) return this.folBusy() ? (v > 0 && !this.settling ? ms : FRAME_MS) : PAN_MS;
      return fix || this.settling ? ms : Math.max(EST_MS, ms);
    }
    // #453: whether any rig here moves by the estimate or glides to a new place now (frames wanted), and the fastest
    estScan() {
      let busy = false, settling = false, v = 0;
      for (const rec of this.chips.values()) {
        if (rec.settle) settling = true;
        if (rec.m.est && rec.moving) { busy = true; v = Math.max(v, rec.mps || 0); }
      }
      this.estBusy = busy || settling;
      this.settling = settling;
      this.estV = v;
    }
    // a frame: the live fixes moved on, their lines to the call with them, the follow kept centred
    tick() {
      let moved = false, left = false;
      for (const rec of this.people.values()) this.move(rec, Date.now());
      for (const rec of this.chips.values()) {
        if (rec.m.place === "position") {                    // a live fix (handed over from an estimate: glided)
          if (rec.settle) this.put(rec); else rec.marker.setLngLat(this.where(rec.m));
          moved = true;
        }
        else if (rec.m.est || rec.settle) {                 // #453: the estimate on, a glide to a new place
          if (!rec.moving && !rec.settle) continue;
          const e = this.put(rec);
          rec.moving = !!(e && e.moving);
          moved = true;
          if (e && rec.m.place === "station" && e.d > 0) left = true;   // #1752: gone from its firehouse: drawn
        }
      }
      if (left) return this.draw();
      this.estScan();
      // the call lines and routes with them, at most LINE_MS apart (setData re-tiles the source; the age timer's
      // redraw puts them on the settled marks)
      if (moved && this.data && this.data.map && Date.now() - (this.linesAt || 0) >= LINE_MS) {
        this.drawLines(withEst(drawable(this.data.map), this.data.map), this.data.lists);
      }
      this.followTick(false);
    }
    // following: the map kept on the rig, and the chip's words; gone from the map: let go
    followTick(force) {
      const f = this.fol;
      if (!f || !f.id) return;
      const rec = this.chips.get(f.id);
      if (!rec) { f.stop(); return; }
      const m = rec.m;
      // an estimate on its way home, followed: once home (in quarters, reported in quarters, out of service) the follow
      // ends where the camera is, with a word (no jump to its place at the firehouse)
      if (!this.folTrip || this.folTrip.unit !== m.unit) this.folTrip = { unit: m.unit, back: false };
      if (m.est) this.folTrip.back = !!m.home_line;
      else if (this.folTrip.back && m.place === "station") {
        this.folTrip = null;
        f.stop();
        this.toast(`${m.unit} ${m.look === "oos" ? "out of service" : "in quarters"}`);
        return;
      }
      const ll = rec.marker.getLngLat();
      f.pan([ll.lng, ll.lat]);
      if (!force && f.chipShown()) return;
      const st = statusOf(this.data && this.data.lists, m.status), fx = fixAge(m, this.data && this.data.map);
      const r = routeOf(this.data && this.data.map, m);      // by road (#360): "~3 min · 1.2 mi"
      const what = statusWords(m, st);
      const text = [`Following ${m.unit}`, what, m.est ? "est." : "", r ? r.text : "", fx ? `${agoS(fx.age)} ago` : ""]
        .filter(Boolean).join(" · ");                       // #453: an estimate says so in words
      f.chip(text, r ? `${rec.el.title}, ${r.text} ${r.by === "line" ? "straight line" : "by road"} (est.)` : rec.el.title,
             { stale: !!(fx && fx.stale) });
    }

    // a short word at the foot of the map (a follow ended at quarters), gone after TOAST_MS
    toast(text) {
      if (!this.toastEl) {
        this.toastEl = h("div", "cm-toast");
        this.toastEl.setAttribute("role", "status");
        this.opts.host.append(this.toastEl);
      }
      this.toastEl.textContent = text;
      this.toastEl.hidden = false;
      clearTimeout(this.toastT);
      this.toastT = setTimeout(() => { this.toastEl.hidden = true; }, TOAST_MS);
    }

    drawPins(incidents, lists) {
      const want = new Map(incidents.map((p) => [p.id, p]));
      const f = this.focus;
      if (f && f.lat != null && f.lon != null) want.set(f.id, f);
      for (const [id, p] of want) {
        const isFocus = !!f && f.id === id;
        const t = typeOf(lists, p.type);
        const color = t ? t.color : "#ff4d3d";
        const label = [p.number || (p.status === "queued" ? "Page" : ""), t ? t.name : ""].filter(Boolean).join(" ");
        const sig = JSON.stringify([p.lat, p.lon, color, label, isFocus, !!f, p.status, p.address]);
        let rec = this.pins.get(id);
        if (rec && rec.sig === sig) continue;
        if (rec) rec.marker.remove();
        let e;
        if (isFocus) {                                  // the open call: the pulsing pin
          e = h("div", "inc-marker cm-focus");
          e.title = label;
          e.append(h("i", "ring"), h("i", "ring r2"), h("i", "dot"));
        } else {
          e = h("button", "cm-pin" + (f ? " dim" : "") + (p.status === "queued" ? " queued" : ""));
          e.type = "button";
          e.append(h("i", "dot"), h("span", "lbl", label || "Incident"));
          e.title = `${label}${p.address ? ", " + p.address : ""}`;
          e.addEventListener("click", (ev) => { ev.stopPropagation(); if (this.opts.onPick) this.opts.onPick(id); });
        }
        e.style.setProperty("--c", color);
        const marker = new maplibregl.Marker({ element: e, anchor: "center" }).setLngLat([p.lon, p.lat]).addTo(this.map);
        this.pins.set(id, { marker, sig, el: e });
      }
      for (const [id, rec] of this.pins) if (!want.has(id)) { rec.marker.remove(); this.pins.delete(id); }
    }

    // a firehouse as the maps have it: the hub's state (with "out" once it knows it), else the scene
    house(name) {
      const M = (this.data && this.data.map) || {}, by = (l) => (l || []).find((s) => s.name === name);
      return by(M.stations) || by(this.opts.scene && this.opts.scene.firehouses) || null;
    }
    outOf(name) {
      const f = this.house(name);
      return f && typeof f.out === "number" && Number.isFinite(f.out) ? f.out : 0;
    }

    // Pixel offsets: only rigs in quarters, drawn close in, have one (#1752: never one at a call). Each home rig of a
    // firehouse has a place in its rows by the board order, there or away. Also sets this.rows (who is in one) and
    // this.houses (the icon behind the rows).
    offsets(markers, sizes) {
      const out = new Map(), homes = new Map(), ppm = pxPerM(this.map);
      this.rows = new Map();
      this.houses = new Map();
      this.rowPpm = 0;
      for (const m of markers) if (m.station) {
        if (!homes.has(m.station)) homes.set(m.station, []);
        homes.get(m.station).push(m);
      }
      for (const [name, rigs] of homes) {
        if (!this.rowsAt(name)) continue;
        const px = rigs.map((m) => vehPx(iconOf(m), ppm, this.far)), way = this.outOf(name);
        const lay = rowLayout(px, way);
        this.rowPpm = ppm;                                  // the icon moved for the row: worked out again on a zoom
        rigs.forEach((m, i) => {
          if (m.place !== "station") return;
          out.set(m.unit, lay.at[i]);
          this.rows.set(m.unit, { out: way, size: px[i] });
        });
        const f = this.house(name);
        if (f && f.ll && ppm > 0) {                       // the icon and name behind the tails, away from the street
          const [bx, by] = lay.back, x = (bx * lay.icon) / ppm, y = (by * lay.icon) / ppm;
          const side = Math.abs(bx) > Math.abs(by) ? (bx > 0 ? "left" : "right") : (by > 0 ? "top" : "bottom");
          this.houses.set(name, { side, ll: [f.ll[0] + x / (111320 * Math.cos((f.ll[1] * Math.PI) / 180)), f.ll[1] - y / 110574] });
        }
      }
      for (const [name, list] of sizes.badges) if (list.length) this.houses.set(name, { ...this.houses.get(name), badge: 1 });
      for (const name of sizes.waiting.keys()) this.houses.set(name, { ...this.houses.get(name), side: "left" });   // name right of the icon
      return out;
    }

    // the units lying on another rig (drawn, or in a mark) that are on a call or have a stale fix, and in no mark themselves:
    // each drawn full, its code (and a stale one's age) beside it
    lyingOn(markers, groups) {
      const M = this.data && this.data.map, out = new Set(), at = [];
      for (const m of markers) {
        if (m.place === "station") continue;                  // in quarters: at the firehouse, not on the map
        try { at.push([m, this.map.project([m.lon, m.lat])]); } catch (_) { /* */ }
      }
      const grouped = new Set([...groups.values()].flat());
      for (const [m, p] of at) {
        const fx = fixAge(m, M);
        if (grouped.has(m.unit) || !((fx && fx.stale) || m.incident_id)) continue;
        if (at.some(([o, q]) => o !== m && Math.hypot(q.x - p.x, q.y - p.y) < GROUP_PX)) out.add(m.unit);
      }
      return out;
    }

    // Standing rigs on top of one another: Map(first unit -> units), in board order; each rig joins the first mark
    // whose first rig is within GROUP_PX of it and is as it is: really seen (a live fix, not stale) or not. Only two or more.
    cluster(markers) {
      const marks = [], out = new Map();
      for (const m of markers) {
        const fx = fixAge(m, this.data && this.data.map);
        if (fx && fx.stale) continue;                         // a stale fix keeps its own mark of itself
        const standing = m.place === "incident"
          || (m.place === "position" && m.look === "onscene" && !!m.incident_id && !(m.speed >= STILL_MS));
        if (!standing) continue;
        let p;
        try { p = this.map.project([m.lon, m.lat]); } catch (_) { continue; }
        const seen = m.place === "position";
        const to = marks.find((g) => g.seen === seen && Math.hypot(g.x - p.x, g.y - p.y) < GROUP_PX);
        if (to) to.units.push(m.unit); else marks.push({ x: p.x, y: p.y, seen, units: [m.unit] });
      }
      for (const g of marks) if (g.units.length > 1) out.set(g.units[0], g.units);
      return out;
    }

    drawChips(markers, lists) {
      // lit up (#358): picked (for a while), its row hovered (wider), followed (plain); transmitting: talk
      const lits = new Map(markers.map((m) => [m.unit, [...(lights ? [lights.isPicked(m.unit), lights.hovered(m.unit)] : [false, false]),
                                                         !!this.fol && this.fol.id === m.unit, talkState(m.unit)]]));
      if (!this.band) this.setBand();
      if (this.ppm === undefined) this.scaleNow();
      // #376: lit ones full; so is a rig just made active (FRESH_S), laid out again when the last of those runs out
      let soonest = 0;
      const sizes = declutter(markers, this.band, (m) => {
        const left = freshLeft(m);
        if (left > 0) soonest = soonest ? Math.min(soonest, left) : left;
        return left > 0 || lits.get(m.unit).some(Boolean);
      }, (name) => this.rowsAt(name));
      this.rowOpen = this.stationOpen || null;
      clearTimeout(this.freshT);
      this.freshT = soonest ? setTimeout(() => this.draw(), Math.ceil(soonest * 1000) + 50) : 0;
      const offs = this.offsets(markers, sizes);
      this.drawn = markers;
      this.groups = this.cluster(markers);
      for (const units of this.groups.values()) for (const u of units) sizes.size.set(u, "folded");
      this.over = this.lyingOn(markers, this.groups);
      for (const u of this.over) sizes.size.set(u, "full");
      const seen = new Set();
      const M = this.data && this.data.map;
      this.hasFix = false;
      for (const m of markers) {
        seen.add(m.unit);
        const st = statusOf(lists, m.status);
        const [picked, hot, followed, talk] = lits.get(m.unit), lit = [picked, hot, followed];
        const sz = sizes.size.get(m.unit), cl = rigClass(m);
        const off = offs.get(m.unit) || [0, 0];
        const onFocus = !!this.focus && m.incident_id === this.focus.id;
        const row = this.rows.get(m.unit);                     // #1752: in its firehouse's row
        const fx = fixAge(m, M);                               // a live fix: its age, stale (hollow, faded, aged)
        const mo = m.est ? motionOf(m, M) : null, late = !!(mo && mo.overdue);   // #453
        if (fx) this.hasFix = true;
        const age = fx && fx.stale ? agoS(fx.age) : "";
        const sig = JSON.stringify([m.est ? 0 : m.lon, m.est ? 0 : m.lat, off, m.look, m.ring, m.place, st.bg, talk, m.tag, m.station,
          m.incident_number, m.returning_from, onFocus, !!this.focus, this.far, age, fx && Math.round(fx.fade * 20), lit, m.source, sz,
          cl, m.icon, m.heading, !!m.est, late, !!m.spot, !!m.run, row && row.out, this.over.has(m.unit)]);
        let rec = this.chips.get(m.unit);
        if (!rec) {
          const e = h("button", "cm-rig");
          e.type = "button";
          e.addEventListener("click", (ev) => { ev.stopPropagation(); this.chipClick(this.chips.get(m.unit).m); });
          const marker = new maplibregl.Marker({ element: e, anchor: "center" }).setLngLat(this.where(m)).addTo(this.map);
          // #427: its label made once and kept (its words updated in place); its vehicle made again only for a new icon
          const lbl = h("span", "lbl rem-slot"), parts = { n: h("span", "n"), st: h("span", "st") };   // a tag, an age: when it has one
          lbl.append(parts.n, parts.st);
          e.dataset.remUnit = m.unit;                     // a reminder: the label flashes, "6 min" after its status (reminders.js)
          e.dataset.remChip = "age";
          if (window.Reminders) Reminders.dirty();
          rec = { marker, el: e, sig: "", lbl, parts, lblAt: "" };
          this.chips.set(m.unit, rec);
        }
        // #453: a new place (not a live fix's: that is at once) glides there from where it was drawn
        const pk = `${m.place}|${m.group}${m.spot ? "|parked" : ""}`;
        // (a live fix taking over from an estimate glides too; a live fix to another live fix: glide.js)
        if (m.place === "station" && m.station) rec.settle = null;        // #1752: arrived: gone from where it was, no glide
        else if (rec.pk && rec.pk !== pk && !rec.pk.startsWith("position|")) {
          const ll = rec.marker.getLngLat();
          if (ll) rec.settle = { ll: [ll.lng, ll.lat], off: rec.offAt || rec.off || [0, 0], t0: Date.now() };
        } else if (m.place === "position" && rec.pk && rec.pk.startsWith("position|")) rec.settle = null;
        rec.pk = pk;
        rec.m = m;
        rec.size = sz;
        rec.off = off;
        rec.row = row || null;
        rec.over = this.over.has(m.unit);                       // lying on another rig: its code always shown
        rec.pri = lit.some(Boolean) || talk ? 0 : cl === "act" ? 1 : cl === "idle" ? 2 : 3;   // its code placed in this order
        if (fx && !rec.settle) rec.marker.setLngLat(this.where(m));   // drawn on between fixes (glide.js), every draw
        else {                                                  // #453: its estimate (or its place), every draw
          const est = this.put(rec);
          rec.moving = !!(est && est.moving);
          rec.mps = est ? est.r.move.mps : 0;
        }
        if (rec.sig === sig) continue;
        rec.sig = sig;
        const e = rec.el;
        const keep = [...e.classList].filter((c) => c.startsWith("maplibregl-")).join(" ");   // the marker's own
        e.className = `${keep} cm-rig rv look-${m.look} at-${m.place}` + (m.ring ? " notyet" : "") + (talk ? ` ${talk}` : "")
          + (row ? " row" : "")
          + (m.look === "dispatched" || m.look === "responding" ? " enroute" : "")      // #427: not there yet, at any place
          + (cl === "act" ? " act" : "") + (sz === "dot" ? " rig-dot" : sz === "folded" ? " folded" : "")
          + (this.focus && m.incident_id && !onFocus ? " other" : "") + (onFocus ? " mine" : "")
          + (SOLO.has(m.place) || m.spot ? " solo" : "")                             // #473: on its own: a full target
          + (fx && m.run && !fx.stale ? " run" : "")                               // #1661: red
          + (fx && fx.stale ? " stale" : "") + (lit[0] ? " hl" : "") + (lit[1] ? " hot" : "") + (lit[2] ? " followed" : "")
          + (m.est ? " est" : "") + (late ? " overdue" : "");                        // #453: an estimate, not a fix
        e.style.setProperty("--c", st.bg || "#9AA3AD");
        // a stale fix fades; not an active rig's dot (#376: it stays plain to see)
        e.style.opacity = fx && fx.stale && !rec.over && !(sz === "dot" && cl === "act") ? String(Math.round(fx.fade * 100) / 100) : "";
        // #427: the vehicle from overhead, turned to its heading (the shorter way round from where it pointed: eased by
        // CSS), its code beside it (placeLabels: the side clear of the others)
        // Kept across redraws (a new fix, the age timer): only custom properties and words change, so a turn eases.
        const icon = iconOf(m), v = V[icon];
        if (m.place === "station") this.turn(rec, this.outOf(m.station));
        else if (!m.est || typeof rec.rot !== "number") this.turn(rec, rotOf(m, 0));   // (an estimate: to the road, put())
        if (rec.icon !== icon) {                                // a new class: its drawing and its sizes (rare)
          rec.icon = icon;
          rec.veh = vehEl(icon);
          for (const [k, x] of [["--len", v.len], ["--wid", v.wid], ["--minl", v.minl], ["--minw", v.minw]]) e.style.setProperty(k, String(x));
          e.replaceChildren(rec.veh, rec.lbl);
        }
        // its code, then its status code (not colour alone: AQ, DP, RS, OL, OS ...), then any tag and a stale fix's age
        const P = rec.parts, cue = (m.est ? "~" : "") + statusCue(st, m) + (late ? " overdue" : "");   // #453: "~": an estimate
        P.n.textContent = m.unit;
        P.st.textContent = cue;
        for (const [k, t] of [["tag", m.tag || ""], ["age", age]]) {
          if (t && !P[k]) { P[k] = h("span", k); rec.lbl.append(P[k]); }
          if (P[k]) { P[k].textContent = t; P[k].hidden = !t; }
        }
        rec.chars = m.unit.length + (cue.length + 0.5) * 0.75 + (m.tag ? m.tag.length * 0.7 + 0.5 : 0) + (age ? age.length * 0.7 + 0.5 : 0)
          + (age ? 2.5 : (fx || m.est) ? 3.5 : 0);                 // (cadmap.css's "LIVE" / "EST" / "old")
        e.title = [m.unit + (ICON_NAMES[iconOf(m)] ? ` (${ICON_NAMES[iconOf(m)]})` : ""), st.name,
                   fx ? `${fx.stale ? "last fix" : "live"} ${agoS(fx.age)} ago${m.source ? ` (${m.source === "rig-login" ? "rig's device" : m.source})` : ""}` : "",
                   fx && m.spot ? `${m.spot.held ? "drawn where it stopped" : "drawn on the street"}, ${m.spot.off_m} m from the fix` : "",
                   m.place === "returning" ? (m.returning_from ? `returning from ${m.returning_from}` : "returning") + (m.est ? "" : " (est. position)") : "",
                   m.est ? "Estimated from the route and status times, not a real position" : "",
                   m.spot && m.spot.estimated ? "Parking spot estimated, not a real position" : "",
                   late ? "overdue: past its estimated arrival, not on location yet" : "",
                   m.station ? `home ${m.station}` : (m.fire ? "no home station" : ""),
                   m.incident_number ? `on ${m.incident_number}` : "",
                   talk === "talking" ? "TX now" : talk ? "TX ended" : ""].filter(Boolean).join(", ");
        e.setAttribute("aria-label", e.title);
        if (m.place === "position" && !rec.settle) { rec.marker.setLngLat(this.where(m)).setOffset(off); rec.offAt = off; }
      }
      for (const [name, rec] of this.chips) if (!seen.has(name)) { rec.marker.remove(); this.chips.delete(name); }
      this.estScan();
      this.drawGroups(sizes.waiting, lits, lists);
      this.placeLabels();
      // a glide to a parking spot: the codes were placed where it started, so once more when it has landed
      if ([...this.chips.values()].some((r) => r.settle && r.m.spot)) {
        clearTimeout(this.landT);
        this.landT = setTimeout(() => this.placeLabels(), SETTLE_MS + 100);
      }
      this.drawBadges(sizes.badges, M, lists);
      if (this.stationOpen && !this.pop.hidden) {          // #384: the open list kept to the state (a status, a call)
        if (this.listSig(this.stationRigs(this.stationOpen)) !== this.stationSig) this.openStation(this.stationOpen, true);
      }
      if (this.markOpen && !this.pop.hidden) {             // a mark's list: gone with its mark
        if (!this.marks.has(this.markOpen)) this.closePicker();
        else if (this.listSig(this.markRigs(this.markOpen)) !== this.stationSig) this.openMark(this.markOpen, true);
      }
    }

    // #1752: one mark for rigs on top of one another at a call ("call:<first unit>", at that one's place) and for those
    // dispatched but still in quarters, zoomed out ("station:<name>", beside the icon)
    drawGroups(waiting, lits, lists) {
      const byUnit = new Map(this.drawn.map((m) => [m.unit, m]));
      const want = new Map();
      for (const [first, units] of this.groups) want.set(`call:${first}`, { rigs: units.map((u) => byUnit.get(u)), off: [0, 0] });
      for (const [name, rigs] of waiting) want.set(`station:${name}`, { rigs, off: MARK_AT });
      let redrawn = false;
      for (const [key, { rigs, off }] of want) {
        // the code shown first: the hovered rig's, then a followed, picked, transmitting one's, then the board order
        const rank = (m) => { const [picked, hot, followed, talk] = lits.get(m.unit); return hot ? 0 : followed ? 1 : picked ? 2 : talk ? 3 : 4; };
        const order = [...rigs].sort((a, b) => rank(a) - rank(b));
        const urgent = rigs.reduce((a, b) => ((URGENCY[b.look] ?? 1) < (URGENCY[a.look] ?? 1) ? b : a));
        const st = statusOf(lists, urgent.status);
        const any = (i) => rigs.some((m) => lits.get(m.unit)[i]);
        const talk = rigs.map((m) => lits.get(m.unit)[3]).sort().pop();       // "talking" over "talked" over ""
        const station = key.startsWith("station:");
        const other = !!this.focus && !rigs.some((m) => m.incident_id === this.focus.id) && rigs.some((m) => m.incident_id);
        const cls = "cm-group" + (station ? " at-station" : "") + (any(0) ? " hl" : "") + (any(1) ? " hot" : "")
          + (any(2) ? " followed" : "") + (talk ? ` ${talk}` : "") + (other ? " other" : "");
        const title = order.map((m) => [m.unit, statusOf(lists, m.status).name, m.est ? "est." : "",
                                        unsure(m) ? "unconfirmed" : "",
                                        m.incident_number ? `on ${m.incident_number}` : ""].filter(Boolean).join(" ")).join("\n");
        const house = station && this.houses.get(key.slice(8));               // beside the icon, where it is drawn
        const at = (house && house.ll) || [rigs[0].lon, rigs[0].lat];
        const sig = JSON.stringify([order.map((m) => m.unit), cls, st.bg, st.fg, title, at]);
        let rec = this.marks.get(key);
        if (!rec) {
          const e = h("button", "cm-group");
          e.type = "button";
          e.addEventListener("click", (ev) => { ev.stopPropagation(); this.openMark(key); });
          rec = { el: e, sig: "", rigs: [],
                  marker: new maplibregl.Marker({ element: e, anchor: station ? "right" : "center" }).setLngLat(at).setOffset(off).addTo(this.map), off };
          this.marks.set(key, rec);
        }
        rec.rigs = rigs;
        if (rec.sig === sig) continue;
        rec.sig = sig;
        redrawn = true;
        const e = rec.el, keep = [...e.classList].filter((c) => c.startsWith("maplibregl-")).join(" ");
        e.className = `${keep} ${cls}`;
        e.style.setProperty("--c", st.bg || "#9AA3AD");
        // a span a rig (a reminder flashes the mark whichever it is for: reminders.js), the words on the first one or two
        const words = markWords(order.map((m) => m.unit));
        // each span ends with its own rig's code (reminders.js adds "6 min" at its end): from three, "+2" after the
        // first's, and the others' codes shown only with their minutes (cadmap.css .who)
        const codes = order.map((m, i) => {
          const named = i === 0 || order.length === 2;
          const n = h("span", "code", named ? `${i ? " · " : ""}${m.unit}` : "");
          if (!named) n.append(h("span", "who", ` · ${m.unit}`));
          n.dataset.remUnit = m.unit;
          n.dataset.remChip = "age";
          return n;
        });
        if (order.length > 2) codes.splice(1, 0, h("span", "more", ` +${order.length - 1}`));
        e.replaceChildren(...codes);
        e.title = title;
        e.setAttribute("aria-label", title.replace(/\n/g, ", "));
        rec.words = words;
        rec.marker.setLngLat(at);
      }
      for (const [key, rec] of this.marks) if (!want.has(key)) { rec.marker.remove(); this.marks.delete(key); }
      if (redrawn && window.Reminders) Reminders.dirty();
    }

    // #427: each drawn vehicle's code on the first side (right, left, below, above) clear of every vehicle and the codes
    // placed before it: lit and active rigs first; an idle or out-of-service rig's code with nowhere to go left out (on
    // its tooltip), never a lit or active one's (on the right). On each draw and once a move or zoom ends, never per frame.
    placeLabels() {
      if (!this.chips.size && !this.people.size) return;
      const ppm = this.ppm || 0, far = this.far, CH = far ? 5.6 : 6.6, LH = far ? 12 : 15, GAP = 2;
      const items = [];
      for (const rec of this.chips.values()) {
        if (rec.size === "folded" || !rec.icon) continue;
        let p;
        try { p = this.map.project(rec.marker.getLngLat()); } catch (_) { continue; }
        const off = rec.off || [0, 0], x = p.x + off[0], y = p.y + off[1];
        if (rec.row) {                                        // in quarters: its code written along it
          this.rowLabel(rec, x, y, rec.chars * CH + 8, LH, items);
          continue;
        }
        if (rec.size === "dot") {                             // an obstacle; its code to the right when it opens
          items.push({ box: [x - 6, y - 6, x + 6, y + 6], moving: moving(rec) });
          if (rec.lblAt !== "r") { rec.lblAt = "r"; rec.lbl.className = "lbl"; rec.lbl.style.setProperty("--dy", "0px"); }
          continue;
        }
        const [L, W] = vehPx(rec.icon, ppm, far);
        if (rec.lblAt === "none") { rec.lblAt = ""; rec.lbl.className = "lbl"; }   // shown while it is measured
        const hx = (L * rec.as + W * rec.ac) / 2, hy = (L * rec.ac + W * rec.as) / 2;
        items.push({ rec, x, y, hx, hy, box: [x - hx, y - hy, x + hx, y + hy], moving: moving(rec), w: rec.lbl.offsetWidth || rec.chars * CH + 8, ht: rec.lbl.offsetHeight || LH,
                     pri: rec.over ? -1 : rec.pri, must: rec.over || rec.pri < 2,
                     parts: rec.m.spot && window.StreetPark ? StreetPark.boxes(x, y, L, W, rec.rot) : null });
      }
      for (const rec of this.people.values()) {           // #1405: after the lit and active rigs, before the idle ones
        let p;
        try { p = this.map.project(rec.marker.getLngLat()); } catch (_) { continue; }
        const box = [p.x - 8, p.y - 8, p.x + 8, p.y + 8];
        items.push(rec.text ? { rec, x: p.x, y: p.y, hx: 8, hy: 8, box, w: rec.text.length * CH + 8, pri: 1.5 } : { box });
      }
      // the call's pin (its words too) kept clear: by a line of parked rigs' codes, by marks and by codes stacked where
      // rigs lie on each other
      if (items.some((i) => i.parts) || this.marks.size || (this.over && this.over.size)) {
        for (const p of (this.data && this.data.map && this.data.map.incidents) || []) {
          const at = this.map.project([p.lon, p.lat]);
          items.push({ box: [at.x - 9, at.y - 9, at.x + 9, at.y + 9] });
        }
        for (const rec of this.pins.values()) {
          const box = this.pinWords(rec);
          if (box) items.push({ box, words: true });
        }
      }
      items.push(...this.placeMarks(items, CH, LH));          // the marks: clear of all that, then obstacles for the codes
      const meets = (a, b) => a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3];
      const placed = [];
      for (const it of items.filter((i) => i.rec).sort((a, b) => a.pri - b.pri)) {
        const { x, y, hx, hy, w } = it, h = it.ht || LH;
        const at = { r: [x + hx + GAP, y - h / 2, x + hx + GAP + w, y + h / 2], l: [x - hx - GAP - w, y - h / 2, x - hx - GAP, y + h / 2],
                     b: [x - w / 2, y + hy + GAP, x + w / 2, y + hy + GAP + h], t: [x - w / 2, y - hy - GAP - h, x + w / 2, y - hy - GAP] };
        let pick = Object.keys(at).find((k) => !items.some((o) => o !== it && (o.parts || [o.box]).some((b) => meets(b, at[k])))
                                               && !placed.some((b) => meets(b, at[k])));
        let dy = 0;
        if (!pick && it.must) {                               // #1752: stacked clear of the rest, right or left
          search: for (let n = 1; n <= 12; n++) {
            for (const [side, step] of [["r", n], ["r", -n], ["l", n], ["l", -n]]) {
              const b = [at[side][0], at[side][1] + step * (h + 1), at[side][2], at[side][3] + step * (h + 1)];
              if (items.some((o) => o !== it && (o.parts || [o.box]).some((x2) => meets(x2, b))) || placed.some((x2) => meets(x2, b))) continue;
              pick = side; dy = step * (h + 1); at[side] = b;
              break search;
            }
          }
        }
        if (!pick && it.must) pick = "r";
        if (pick) placed.push(at[pick]);
        const want = pick ? pick + (dy || "") : "none";
        if (it.rec.lblAt !== want) {
          it.rec.lblAt = want;
          it.rec.lbl.className = !pick ? "lbl lbl-none" : pick === "r" ? "lbl" : `lbl lbl-${pick}`;
          it.rec.lbl.style.setProperty("--dy", `${dy}px`);
        }
      }
    }

    // the box of a pin's words, from where its dot is drawn (null: none, or not laid out)
    pinWords(rec) {
      const kids = [...rec.el.children], lbl = kids.find((c) => c.className === "lbl"), dot = kids.find((c) => c.className === "dot");
      if (!lbl || !dot || !lbl.getBoundingClientRect || !lbl.offsetWidth) return null;
      const r = lbl.getBoundingClientRect(), d = dot.getBoundingClientRect(), at = this.map.project(rec.marker.getLngLat());
      const x = at.x + r.left - (d.left + d.width / 2), y = at.y + r.top - (d.top + d.height / 2);
      return [x, y, x + r.width, y + r.height];
    }

    // #1752: no mark covers another, a standing rig or a call's pin (a moving rig passes under: it pushes nothing). Each at
    // its place; one that would touch something is set below it, then below the next (MARK_GAP), live ones placed first,
    // then the others in board order. A call's mark under a pin: centred on it, PIN_GAP under its dot. A firehouse's
    // mark stays with its firehouse: only straight down or further left, within HOUSE_PX of the icon, and if the pins'
    // words leave no such place, they are not shown. Farther than TETHER_PX from its place: a thin line to it. A label
    // moves, never a vehicle. taken: what is drawn. The boxes the marks take.
    placeMarks(taken, CH, LH) {
      const pins = [], boxes = [], words = [], tethered = [];
      for (const rec of this.pins.values()) {
        const kids = [...rec.el.children], dot = kids.find((c) => c.className === "dot"), lbl = kids.find((c) => c.className === "lbl");
        if (lbl) lbl.style.visibility = "";
        try {
          const at = this.map.project(rec.marker.getLngLat());
          pins.push({ x: at.x, y: at.y, r: (dot && dot.offsetHeight / 2) || PIN_R });
          const box = this.pinWords(rec);
          if (box) words.push({ box, lbl });
        } catch (_) { /* */ }
      }
      const order = new Map((this.drawn || []).map((m, i) => [m.unit, i]));
      const seen = (rec) => (rec.rigs[0].place === "position" ? 0 : 1), first = (rec) => order.get(rec.rigs[0].unit) ?? 0;
      for (const rec of [...this.marks.values()].sort((a, b) => seen(a) - seen(b) || first(a) - first(b))) {
        let p;
        try { p = this.map.project(rec.marker.getLngLat()); } catch (_) { continue; }
        const w = rec.el.offsetWidth || (rec.words || "").length * CH + 10, ht = rec.el.offsetHeight || LH + 4;
        const station = rec.el.classList.contains("at-station");
        const x0 = p.x + (station ? MARK_AT[0] - w : -w / 2), y0 = p.y - ht / 2;
        const meets = (x, y, b) => x < b[2] && b[0] < x + w && y < b[3] && b[1] < y + ht;
        const drawn = [...boxes, ...taken.filter((t) => !t.moving && !t.words)].flatMap((t) => t.parts || [t.box]);
        const pinBoxes = pins.map((q) => [q.x - q.r, q.y - q.r, q.x + q.r, q.y + q.r]);
        let x = x0, y = y0;
        if (station) {
          const near = (ax, ay) => Math.hypot(Math.max(ax - p.x, 0, p.x - ax - w), Math.max(ay - p.y, 0, p.y - ay - ht)) <= HOUSE_PX;
          const spot = (blocks) => {                       // the nearest free place: its own, straight down, or further left
            const free = ([ax, ay]) => near(ax, ay) && !blocks.some((b) => meets(ax, ay, b));
            return [[x0, y0], ...blocks.map((b) => [x0, b[3] + MARK_GAP]), ...blocks.map((b) => [b[0] - MARK_GAP - w, y0])]
              .filter(([ax, ay]) => ax <= x0 && ay >= y0 && free([ax, ay]))
              .sort((a, b) => Math.hypot(a[0] - x0, a[1] - y0) - Math.hypot(b[0] - x0, b[1] - y0))[0];
          };
          const blocks = [...drawn, ...pinBoxes];
          [x, y] = spot([...blocks, ...words.map((t) => t.box)]) || spot(blocks) || [x0, y0];
        } else {
          for (let n = 0; n < 40; n++) {
            const pin = pins.find((q) => Math.hypot(Math.max(x - q.x, 0, q.x - x - w), Math.max(y - q.y, 0, q.y - y - ht)) <= q.r);
            if (pin) { x = pin.x - w / 2; y = pin.y + pin.r + PIN_GAP; continue; }
            const hit = [...drawn, ...words.map((t) => t.box)].find((b) => meets(x, y, b));
            if (!hit) break;
            y = hit[3] + MARK_GAP;
          }
        }
        for (const t of words) if (t.lbl && meets(x, y, t.box)) t.lbl.style.visibility = "hidden";   // they give way
        const moved = x !== x0 || y !== y0;
        const off = moved ? [Math.round(x + (station ? w : w / 2) - p.x), Math.round(y + ht / 2 - p.y)] : station ? MARK_AT : [0, 0];
        if (String(rec.off) !== String(off)) { rec.off = off; rec.marker.setOffset(off); }
        const far = Math.hypot(x0 - x, y0 - y);
        this.tether(rec, w, ht, x0 - x, y0 - y);
        if (far > TETHER_PX) tethered.push({ far, el: rec.el });
        boxes.push({ box: [x, y, x + w, y + ht] });
      }
      // a farther mark's line passes under a nearer mark: the nearer one above it (cadmap.css --z)
      tethered.sort((a, b) => a.far - b.far).forEach((t, i) => t.el.style.setProperty("--z", Math.max(1, 3 - i)));
      return boxes;
    }
    // the thin line from a mark set far from its place (dx, dy: from where it is to where it was), in its border's color
    tether(rec, w, ht, dx, dy) {
      const dist = Math.hypot(dx, dy), old = [...rec.el.children].find((c) => c.className === "tether");
      if (dist <= TETHER_PX) { if (old) old.remove(); return; }
      const line = old || h("i", "tether"), t = Math.min(1, w / 2 / (Math.abs(dx) || 1e-9), ht / 2 / (Math.abs(dy) || 1e-9));
      line.style.setProperty("--x", `${Math.round(w / 2 + t * dx)}px`);
      line.style.setProperty("--y", `${Math.round(ht / 2 + t * dy)}px`);
      line.style.setProperty("--len", `${Math.round(dist * (1 - t))}px`);
      line.style.setProperty("--turn", `${Math.round((Math.atan2(dy, dx) * 180) / Math.PI)}deg`);
      if (!old) rec.el.append(line);
    }

    // #1752: a rig in a row has its code written along the vehicle, ahead of its nose, read left to right or bottom to
    // top. Its vehicle and code are obstacles for the others.
    rowLabel(rec, x, y, w, ht, items) {
      const [len, wid] = rec.row.size, way = rec.row.out;
      let deg = ((way - 90) % 360 + 360) % 360;                                 // on screen, clockwise from east
      if (deg >= 180) deg -= 360;
      const flip = deg >= 90 ? -180 : deg < -90 ? 180 : 0, turn = Math.round((deg + flip) * 10) / 10, side = flip ? -1 : 1;
      const r = (deg * Math.PI) / 180, dx = Math.cos(r), dy = Math.sin(r);
      const aabb = (cx, cy, l, t) => {
        const hx = (Math.abs(dx) * l + Math.abs(dy) * t) / 2, hy = (Math.abs(dy) * l + Math.abs(dx) * t) / 2;
        return [cx - hx, cy - hy, cx + hx, cy + hy];
      };
      const d = len / 2 + 2 + w / 2;
      items.push({ box: aabb(x, y, len, wid) }, { box: aabb(x + dx * d, y + dy * d, w, ht) });
      const want = `row ${turn} ${side}`;
      if (rec.lblAt === want) return;
      rec.lblAt = want;
      rec.lbl.className = "lbl lbl-row" + (side < 0 ? " lbl-back" : "");
      rec.lbl.style.setProperty("--lr", `${turn}deg`);
      rec.lbl.style.setProperty("--side", String(side));
    }

    // #376: a firehouse's rigs in quarters that can be sent as one count chip, at every zoom (#1752; #384: on top of its
    // icon, "6", the size of a rig's mark); its tooltip lists them, a click or Enter lists the firehouse's rigs
    // (openStation). None: no count, the button unseen over the icon (for the keyboard).
    drawBadges(badges, M, lists) {
      for (const [name, list] of badges) {
        const units = list.map((m) => m.unit);
        const f = this.house(name), house = this.houses.get(name);
        const at = (house && house.ll) || (f && f.ll);
        if (!at) continue;
        const sig = JSON.stringify([units, at]);
        let rec = this.badges.get(name);
        if (!rec) {
          const e = h("button", "cm-badge");
          e.type = "button";
          e.addEventListener("click", (ev) => { ev.stopPropagation(); this.openStation(name); });
          rec = { marker: new maplibregl.Marker({ element: e, anchor: "center" }).setLngLat(at).addTo(this.map), el: e, sig: "" };
          this.badges.set(name, rec);
        }
        if (rec.sig === sig) continue;
        rec.sig = sig;
        const e = rec.el, keep = [...e.classList].filter((c) => c.startsWith("maplibregl-")).join(" ");
        e.className = `${keep} cm-badge` + (units.length ? "" : " none");
        e.replaceChildren(units.length ? String(units.length) : "");     // neutral: its units' statuses may differ
        e.title = units.length ? `${name}\n${units.length} in quarters: ${units.join(", ")}` : name;
        e.setAttribute("aria-label", units.length ? `${name}, ${units.length} in quarters` : name);
        rec.marker.setOffset(units.length ? BADGE_AT : [0, 0]);
        rec.marker.setLngLat(at);
      }
      for (const [name, rec] of this.badges) if (!badges.has(name)) { rec.marker.remove(); this.badges.delete(name); }
      this.syncFirehouses();
    }

    // The firehouses' source, each as this.houses has it: its badge flag (#384: the style's "firehouse-badge" mark,
    // map-style.js, holds the count chip's corner in MapLibre's label placement, so the name is placed clear of it) and,
    // with its rigs in rows or a mark beside it (#1752), where the icon goes and which side its name is on ("side").
    // Set again only when one of those changes.
    syncFirehouses() {
      const fhs = (this.opts.scene && this.opts.scene.firehouses) || [];
      const features = fhs.map((f) => {
        const as = this.houses.get(f.name) || {};
        return { type: "Feature", properties: { name: f.name, address: f.address, badge: as.badge ? 1 : 0,
                                                ...(as.side ? { side: as.side } : {}) },
                 geometry: { type: "Point", coordinates: as.ll || f.ll } };
      });
      const sig = JSON.stringify(features);
      if (sig === this.fhSig) return;
      let src = null;
      try { src = this.map.getSource("firehouses"); } catch (_) { /* style not up yet */ }
      if (!src) return;
      this.fhSig = sig;
      src.setData({ type: "FeatureCollection", features });
    }

    // #384: a firehouse's rigs (home station), active first, then idle, then out of service, each in the hub's order
    stationRigs(name) {
      const M = this.data && this.data.map, ms = withEst(drawable(M), M);     // #453: an estimate marked in the list too
      return ms.map((m, i) => [m, i]).filter(([m]) => m.station === name)
        .sort((a, b) => CLASS_ORDER[rigClass(a[0])] - CLASS_ORDER[rigClass(b[0])] || a[1] - b[1]).map(([m]) => m);
    }

    listSig(rigs) { return JSON.stringify(rigs.map((m) => [m.unit, m.status, m.icon, callsOf(m), this.chips.has(m.unit), !!m.est, unsure(m)])); }

    // #384: a firehouse clicked (its icon or its count chip): its rigs in the map's box, each with its type and status;
    // a click on one follows it (#358) or, where the map follows nothing, centres and rings it; hovered: ringed wider.
    // Zoom to: the firehouse at detail_zoom (its rigs drawn one by one).
    // refresh: the list open, laid out again on a new state that changes its rows (the focus left where it is)
    openStation(name, refresh) {
      if (!this.data || !this.data.map) return;
      this.markOpen = null;
      const z = h("button", "mini", "Zoom to");
      z.type = "button";
      z.title = `${name}: its rigs one by one`;
      z.addEventListener("click", (e) => { e.stopPropagation(); this.zoomStation(name); });   // (the list kept: its row)
      this.openList(name, this.stationRigs(name), [z], refresh);
      this.stationOpen = name;
      this.syncRow();
    }
    // a mark's rigs, sorted as a firehouse's
    markRigs(key) {
      const rec = this.marks.get(key);
      return rec ? rec.rigs.map((m, i) => [m, i]).sort((a, b) => CLASS_ORDER[rigClass(a[0])] - CLASS_ORDER[rigClass(b[0])] || a[1] - b[1])
        .map(([m]) => m) : [];
    }
    // #1752: a mark clicked: its rigs, each as in a firehouse's list; and the calls they are on, to open one
    openMark(key, refresh) {
      if (!this.data || !this.data.map || !this.marks.has(key)) return;
      this.stationOpen = null;
      const rigs = this.markRigs(key), calls = new Map();
      for (const m of rigs) {
        if (m.incident_id && this.opts.onPick && (!this.focus || this.focus.id !== m.incident_id)) calls.set(m.incident_id, m.incident_number);
      }
      const open = [...calls].map(([id, number]) => {
        const b = h("button", "mini", `Open ${number || "call"}`);
        b.type = "button";
        b.setAttribute("data-local", "");
        b.addEventListener("click", (e) => { e.stopPropagation(); this.closePicker(); this.opts.onPick(id); });
        return b;
      });
      const name = key.startsWith("station:") ? key.slice(8) : `${rigs.length} rigs`;
      this.openList(name, rigs, open, refresh);
      this.markOpen = key;
      this.syncRow();
    }
    openList(title, rigs, buttons, refresh) {
      const lists = this.data.lists;
      // a refresh: the row focused (by its unit) focused again; the row hovered: its ring kept, or cleared if it went
      const act = typeof document !== "undefined" ? document.activeElement : null;
      const focusUnit_ = refresh && act && this.pop.contains(act) && act.dataset ? act.dataset.unit || "" : "";
      if (!refresh) this.hoverRow = "";
      else if (this.hoverRow && !rigs.some((m) => m.unit === this.hoverRow)) { this.hoverRow = ""; hoverUnits([]); }
      this.stationSig = this.listSig(rigs);
      const go = this.onFollow || this.onFocus;
      const head = h("div", "cm-pop-head");
      head.append(h("b", "", title), " ", h("span", "dim small", stationCounts(rigs)));
      const list = h("div", "cm-st-list");
      for (const m of rigs) {
        const st = statusOf(lists, m.status);
        const b = h("button", "cm-st-row" + (rigClass(m) === "oos" ? " oos" : ""));
        b.type = "button";
        b.dataset.unit = m.unit;
        b.style.setProperty("--c", st.bg || "#9AA3AD");
        b.append(vehEl(iconOf(m), true), h("b", "n", m.unit), h("span", "s", st.name));   // #427: its vehicle, front right
        if (m.est) b.append(h("span", "dim est", "est."));                              // #453: not a real position
        if (unsure(m)) b.append(h("span", "dim unsure", "unconfirmed"));               // #1752: as the board says
        if (callsOf(m).length) b.append(h("span", "dim", callsOf(m).join(", ")));       // every call it is on
        b.title = [m.unit + (ICON_NAMES[iconOf(m)] ? ` (${ICON_NAMES[iconOf(m)]})` : ""), st.name,
                   go ? (this.onFollow ? "click: follow" : "click: show") : ""].filter(Boolean).join(", ");
        b.disabled = !go || !this.chips.has(m.unit);
        b.addEventListener("click", (e) => { e.stopPropagation(); this.closePicker(); go(m.unit); });
        b.addEventListener("mouseenter", () => { this.hoverRow = m.unit; hoverUnits([m.unit]); });
        b.addEventListener("mouseleave", () => { this.hoverRow = ""; hoverUnits([]); });
        list.append(b);
      }
      const row = h("div", "row");
      const x = h("button", "mini quiet", "Close");
      x.type = "button";
      x.addEventListener("click", (e) => { e.stopPropagation(); this.closePicker(); });
      row.append(...buttons, x);
      this.pop.replaceChildren(head, list, row);
      this.pop.hidden = false;
      if (refresh) {
        const again = focusUnit_ && [...list.children].find((r) => r.dataset.unit === focusUnit_);
        if (again && !again.disabled) again.focus({ preventScroll: true });
        else if (focusUnit_) this.pop.focus({ preventScroll: true });           // its row went: Escape still works
        return;
      }
      this.pop.tabIndex = -1;
      this.pop.focus({ preventScroll: true });          // Escape closes it (the pop's keydown); Tab: its rows
    }

    // #384: the firehouse centred at detail_zoom at least: its rigs at home drawn one by one (those out on calls are
    // where they are, drawn as ever). A move by hand as far as the frame goes (stays until Recenter); a follow let go.
    zoomStation(name) {
      const M = (this.data && this.data.map) || {};
      const fh = (M.stations || []).find((s) => s.name === name) || ((this.opts.scene && this.opts.scene.firehouses) || []).find((s) => s.name === name);
      const ll = fh ? fh.ll : null;
      if (!ll) return false;
      if (window.MapFollow) MapFollow.takeMap(this.map);
      if (this.onMoved) this.onMoved();
      const z = zoomsOf(M, this.opts.board).detail;
      try { this.map.easeTo({ center: ll, zoom: Math.max(this.map.getZoom(), z), duration: 500 }); } catch (_) { /* */ }
      return true;
    }

    drawLines(markers, lists) {
      this.linesAt = Date.now();
      const feats = new Map();
      const M = this.data && this.data.map;
      this.drawRoutes(markers, lists, M);
      for (const m of markers) {
        if (!m.line_to || (!m.home_line && routeOf(M, m)) || (m.est && m.home_line && backOf(M, m))) continue;   // its route drawn instead (#360, #453)
        const from = markAt(m);                                             // a live fix: from its mark
        const k = JSON.stringify([from, m.line_to]);
        const color = m.home_line ? HOME_LINE : statusOf(lists, m.status).bg || LINE;
        if (!feats.has(k)) feats.set(k, { type: "Feature", properties: { color, home: !!m.home_line },
          geometry: { type: "LineString", coordinates: [from, m.line_to] } });
      }
      const fc = { type: "FeatureCollection", features: [...feats.values()] };
      const sig = JSON.stringify(fc);
      if (sig === this.lineSig) return;
      this.lineSig = sig;
      const src = this.map.getSource("cm-lines");
      if (src) src.setData(fc);
    }

    // each route from the rig's mark as drawn now (a live fix: glided) on; the followed rig's trail up to its mark
    drawRoutes(markers, lists, M) {
      const src = this.map.getSource("cm-routes");
      if (!src) return;
      const feats = [], keys = [];
      const trails = (M && M.trails) || {};
      for (const m of markers) {
        const color = statusOf(lists, m.status).bg || LINE;
        const e = m.est ? motionOf(m, M) : null;              // #453: the route ahead of the estimate (the passed part gone)
        const r = !e && m.line_to && !m.home_line ? routeOf(M, m) : null;
        const here = e ? e.ll : markAt(m);
        const rec = this.chips.get(m.unit);
        // the way home: thin and grey, only while its rig is drawn full (#376: a dot's or a folded one's not)
        const home = !!(e && m.home_line), hide = home && rec && rec.size !== "full";
        // an estimate's line: made again only when its rig has gone ROUTE_STEP_M or its route changed (#453)
        if (e && !hide) {
          const k = `${m.unit}|${routeId(e.g)}|${Math.floor(e.d / ROUTE_STEP_M)}|${color}|${home}`;
          keys.push(k);
          const c = rec && rec.lineKey === k ? rec.lineFeat : null;
          const f = c || { type: "Feature", properties: { color: home ? HOME_LINE : color, unit: m.unit, home },
                           geometry: { type: "LineString", coordinates: restOf(e) } };
          if (rec) { rec.lineKey = k; rec.lineFeat = f; }
          if (f.geometry.coordinates.length >= 2) feats.push(f);
        }
        const path = !e && r ? routeFrom(r.coords, here, r.along_m) : null;
        if (path && path.length >= 2) {
          const f = { type: "Feature", properties: { color, unit: m.unit, home: false }, geometry: { type: "LineString", coordinates: path } };
          keys.push(JSON.stringify(f));
          feats.push(f);
        }
        const t = this.fol && this.fol.id === m.unit ? trails[m.unit] : null;
        if (Array.isArray(t) && t.length >= 2) {
          const f = { type: "Feature", properties: { color, trail: true, unit: m.unit }, geometry: { type: "LineString", coordinates: [...t, here] } };
          keys.push(JSON.stringify(f));
          feats.push(f);
        }
      }
      const sig = keys.join("\n");
      if (sig === this.routeSig) return;
      this.routeSig = sig;
      src.setData({ type: "FeatureCollection", features: feats });
    }

    drawUnset(unset) {
      const box = this.unsetBox;
      const sig = JSON.stringify([unset, this.unsetOpen, !!this.editable()]);
      if (box._sig === sig) return;
      box._sig = sig;
      box.hidden = !unset.length;
      if (!unset.length) return;
      const names = unset.map((u) => u.unit);
      const head = h("button", "cm-unset-head");
      head.type = "button";
      head.setAttribute("aria-expanded", String(this.unsetOpen));
      const shown = names.slice(0, 4).join(", ") + (names.length > 4 ? ` +${names.length - 4}` : "");
      head.append(h("b", "", "No station "), h("span", "", this.unsetOpen ? `${names.length} rigs` : shown),
                  h("span", "car", this.unsetOpen ? "▾" : "▸"));
      head.title = "Rigs with no home firehouse: not drawn until on a call";
      head.addEventListener("click", (e) => { e.stopPropagation(); this.unsetOpen = !this.unsetOpen; this.draw(); });
      box.replaceChildren(head);
      if (!this.unsetOpen) return;
      const list = h("div", "cm-unset-list");
      for (const u of unset) {
        const b = h("button", "cm-rig look-unset", u.unit);
        b.type = "button";
        b.title = (u.station ? `"${u.station}" not on the map. ` : "") + (u.on ? `On ${u.on}. ` : "")
          + (this.editable() ? "Set home station" : "");
        b.disabled = !this.editable();
        b.addEventListener("click", (e) => { e.stopPropagation(); this.openPicker(u.id, u.unit, ""); });
        list.append(b);
      }
      
      box.append(list);
    }

    editable() {             // opts.editable: true, or a function (cad.js canDo: only an admin sets a home station)
      const e = this.opts.editable;
      return typeof e === "function" ? !!e() : !!e;
    }

    // A map that follows (#473): a click follows the rig, as a plane's does, whatever drew it (a live fix, an estimate
    // on its way to a call or home, held, overdue, at its firehouse or at a call), and opens its box: its call and (an
    // admin) its home station one click away. A map that follows nothing (the wall board, the new call's): as before.
    chipClick(m) {
      if (this.onFollow) {
        if (!(this.fol && this.fol.id === m.unit)) this.onFollow(m.unit, true);
        return this.openInfo(m, true);
      }
      if (this.editable() && m.fire && m.id != null) return this.openPicker(m.id, m.unit, m.station, m);
      if (m.incident_id && this.opts.onPick) return this.opts.onPick(m.incident_id);
    }
    followButton(m) {
      const f = h("button", "mini", "Follow");
      f.type = "button";
      f.title = `Follow ${m.unit} on the map`;
      f.addEventListener("click", (e) => { e.stopPropagation(); this.closePicker(); this.onFollow(m.unit); });
      return f;
    }

    // its box; actions: only when it has something besides Close (its call, its home station: the follow chip says
    // the rest), else none
    openInfo(m, actions) {
      this.stationOpen = this.markOpen = null;         // the box is this rig's now (#384)
      this.syncRow();
      const st = statusOf(this.data && this.data.lists, m.status);
      const head = h("div", "cm-pop-head");
      head.append(h("b", "", m.unit));
      const line = h("div", "dim small", [statusWords(m, st), m.est ? "est." : "", m.incident_number ? `on ${m.incident_number}` : ""]
        .filter(Boolean).join(" · "));
      const row = h("div", "row");
      const btn = (text, fn) => {
        const b = h("button", "mini", text);
        b.type = "button";
        b.setAttribute("data-local", "");              // follow / open / home-station picker / close: all on this page
        b.addEventListener("click", (e) => { e.stopPropagation(); fn(); });
        row.append(b);
        return b;
      };
      if (!(this.fol && this.fol.id === m.unit) && this.onFollow) btn("Follow", () => { this.closePicker(); this.onFollow(m.unit); });
      if (m.incident_id && this.opts.onPick && (!this.focus || this.focus.id !== m.incident_id)) {
        btn(`Open ${m.incident_number || "call"}`, () => { this.closePicker(); this.opts.onPick(m.incident_id); });
      }
      if (this.editable() && m.fire && m.id != null) btn("Home station", () => this.openPicker(m.id, m.unit, m.station, m));
      if (actions && !row.children.length) { this.closePicker(); return; }
      const x = btn("Close", () => this.closePicker());
      x.className = "mini quiet";
      this.pop.replaceChildren(head, line, row);
      this.pop.hidden = false;
      row.children[0].focus();                         // Escape closes it (the pop's keydown)
    }

    openPicker(id, name, current, m) {
      this.stationOpen = this.markOpen = null;         // the box is the picker's now (#384)
      this.syncRow();
      const stations = (this.data && this.data.map && this.data.map.stations) || [];
      const pop = this.pop;
      const sel = h("select");
      const none = h("option", "", "Not set");
      none.value = "";
      sel.append(none, ...stations.map((s) => { const o = h("option", "", s.name); o.value = s.name; return o; }));
      sel.value = current || "";
      const save = h("button", "primary", "Save");
      const cancel = h("button", "", "Cancel");
      const err = h("div", "error");
      save.type = cancel.type = "button";
      const head = h("div", "cm-pop-head");
      head.append(h("b", "", `${name} home station`));
      pop.replaceChildren(head);
      if (m) {
        const st = statusOf(this.data.lists, m.status);
        const line = h("div", "dim small", [st.name, m.incident_number ? `on ${m.incident_number}` : ""].filter(Boolean).join(" "));
        pop.append(line);
        if (m.incident_id && this.opts.onPick && (!this.focus || this.focus.id !== m.incident_id)) {
          const go = h("button", "mini", `Open ${m.incident_number || "call"}`);
          go.type = "button";
          go.addEventListener("click", () => { this.closePicker(); this.opts.onPick(m.incident_id); });
          line.append(" ", go);
        }
        if (this.onFollow && this.chips.has(m.unit) && !(this.fol && this.fol.id === m.unit)) line.append(" ", this.followButton(m));   // #358
      }
      const row = h("div", "row");
      row.append(sel, save, cancel);
      pop.append(row, err);
      pop.hidden = false;
      sel.focus();
      cancel.addEventListener("click", () => this.closePicker());
      save.addEventListener("click", async () => {
        save.disabled = true;
        err.textContent = "";
        try {
          const r = await fetch(`/api/cad/unit/${id}/station`, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ station: sel.value, operator: this.opts.operator ? this.opts.operator() : "" }),
          });
          const d = await r.json().catch(() => null);
          if (!r.ok) throw new Error((d && d.error) || `${r.status} ${r.statusText}`);
          this.closePicker();
        } catch (e) {
          err.textContent = e.message;
          save.disabled = false;
        }
      });
    }

    closePicker() {
      if (this.stationOpen || this.markOpen) hoverUnits([]);
      this.stationOpen = this.markOpen = null;
      this.hoverRow = "";
      this.pop.hidden = true;
      this.pop.replaceChildren();
      this.syncRow();
    }

    // Where a map with a call open should look: the call and the stations its rigs come from (live positions
    // too), the firehouses when it has none of those; points that can't be on the map left out. No call open: the
    // area (RigMap.framePoints, areaBounds).
    focusPoints() {
      const M = (this.data && this.data.map) || {};
      const f = this.focus, pts = [];
      if (!f) return pts;
      if (goodLL(f.lon, f.lat)) pts.push([f.lon, f.lat]);
      for (const m of M.markers || []) if (m.incident_id === f.id && m.place !== "incident" && goodLL(m.lon, m.lat)) pts.push([m.lon, m.lat]);
      if (!pts.length) for (const s of M.stations || []) pts.push(s.ll);
      return pts;
    }
    // what decides a refit: focusPoints, with a rig on a live fix by name, not where it is (#358: not on every fix)
    focusKey() {
      const M = (this.data && this.data.map) || {};
      const live = new Set((M.markers || []).filter((m) => m.place === "position" && this.focus && m.incident_id === this.focus.id)
        .map((m) => JSON.stringify([m.lon, m.lat])));
      return [...this.focusPoints().map((p) => (live.has(JSON.stringify(p)) ? "live" : p)),
              ...(M.markers || []).filter((m) => m.place === "position" && this.focus && m.incident_id === this.focus.id).map((m) => `rig:${m.unit}`)];
    }
  }

  // ---- RigMap: a map of its own with the layer, Recenter / Expand / Close and a note ---------------

  class RigMap {
    // opts: {scene, pins, unset, editable, operator, onPick, onExpand, onClose, manual, onRecenter}; manual: the owner
    // moves the camera (the new call's map, newcall-map.js: #204), update() never fits; Recenter asks onRecenter
    constructor(host, opts) {
      this.host = host;
      this.opts = opts;
      host.classList.add("cm-host");
      this.canvas = h("div", "cm-canvas");
      this.note = h("div", "cm-note");
      this.note.hidden = true;
      const ctrls = h("div", "cm-ctrls");
      const btn = (text, title, fn, icon) => {
        const b = h("button", "cm-btn sm");
        b.setAttribute("data-local", "");              // recenter / expand / close the map: on this page
        if (icon && window.Icon) b.append(Icon(icon));
        b.append(text);
        b.type = "button";
        b.title = title;
        b.addEventListener("click", (e) => { e.stopPropagation(); fn(); });
        ctrls.append(b);
        return b;
      };
      btn("Recenter", opts.manual ? "Back to the location" : "Back to the call and its rigs", () => {
        this.userMoved = false;
        this.held = false;
        if (this.layer.setBand && this.layer.setBand()) this.layer.draw();  // #376: the automatic frame again: active rigs full
        this.map.fire("sizeup:recenter");             // an aircraft being followed (aircraft.js) is let go
        if (opts.onRecenter) opts.onRecenter(); else this.fit(true);
      }, "locate");
      if (opts.onExpand) btn("Expand", "Large map (Esc closes)", opts.onExpand, "expand");
      if (opts.onClose) btn("Close", "Esc", opts.onClose, "x");
      host.append(this.canvas, ctrls, this.note);
      const sc = opts.scene;
      this.map = new maplibregl.Map({
        container: this.canvas, style: buildMapStyle(sc), center: sc.home.center, zoom: sc.home.zoom,
        attributionControl: { compact: true }, maxPitch: 0, dragRotate: false, fadeDuration: 0,
      });
      this.map.touchZoomRotate.disableRotation();
      this.map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
      this.map.on("load", () => {
        this.map.addImage("firehouse", firehouseIcon(), { pixelRatio: 2 });
        if (typeof badgeSpaceIcon === "function") this.map.addImage("firehouse-badge", badgeSpaceIcon());   // #384
        this.layer.fhSig = null;
        this.layer.syncFirehouses();
      });
      // #384: a click on the map (not a pan or a zoom: MapLibre's click), off a firehouse, closes a firehouse's list
      this.map.on("click", (e) => {
        if (!this.layer.stationOpen && !this.layer.markOpen) return;
        let hit = e && e.features ? e.features.length : 0;
        if (!hit && e && e.point) {
          try { hit = this.map.queryRenderedFeatures(e.point, { layers: ["firehouse", "firehouse-row"] }).length; } catch (_) { /* */ }
        }
        if (!hit) this.layer.closePicker();
      });
      // #384: a firehouse (its icon or its name) clicked: its rigs
      const cursor = (c) => () => { try { this.map.getCanvas().style.cursor = c; } catch (_) { /* */ } };
      for (const layer of ["firehouse", "firehouse-row"]) {       // (the second: its icon moved behind its rigs, #1752)
        this.map.on("click", layer, (e) => {
          const f = e && e.features && e.features[0];
          if (f && f.properties && f.properties.name) this.layer.openStation(f.properties.name);
        });
        this.map.on("mouseenter", layer, cursor("pointer"));
        this.map.on("mouseleave", layer, cursor(""));
      }
      this.map.on("movestart", (e) => { if (e.originalEvent) this.userMoved = true; });
      this.map.on("sizeup:follow", () => { this.userMoved = true; });   // following an aircraft: no refit until Recenter
      this.layer = new RigLayer(this.map, { ...opts, host });
      this.layer.auto = () => !this.userMoved;        // #376: on the automatic frame, every active rig a full chip
      this.layer.peopleOn = () => !this.roads || this.roads.on("onway");       // #1405: its layer switch
      // following a rig (#358, mapfollow.js): not on the new call's map (its owner moves it), nor the wall board's
      this.fol = !opts.manual && opts.follow !== false && window.MapFollow
        ? new MapFollow.Follower(this.map, host, { cls: "ac-follow cm-follow", textCls: "ac-follow-t", icon: "locate",
                                                   onStop: () => { this.layer.folTrip = null; this.layer.draw(); } })
        : null;
      this.layer.fol = this.fol;
      if (this.fol) this.layer.onFollow = (name, near) => this.followUnit(name, near);
      this.map.sizeupRig = () => !!(this.fol && this.fol.id);          // (aircraft.js: never moved under a follow)
      this.map.on("sizeup:aircraft", () => {          // an event's alert aircraft appeared (aircraft.js, #1463)
        if (this.focus && !this.userMoved && !this.opts.manual && !this.map.sizeupRig()) this.fit(true);
      });
      if (!opts.manual) this.layer.onFocus = (name) => this.focusUnit(name);     // #384: the station list, no follower
      this.layer.onMoved = () => { this.userMoved = true; this.map.sizeupHeld = Date.now(); };   // #384: Zoom to
      rigMaps.add(this);
      // Cameras, incidents, roadwork, signs, mileposts, exits and their Layers button (maplayers.js, #73)
      this.roads = window.MapLayers ? MapLayers.attach(this.map, host, ctrls, { layers: opts.layers }) : null;   // its set: "overview" | "incident" (#111)
      this.focusId = undefined;
      this.fitKey = null;
      this.userMoved = false;
      this.size = "";
    }

    update(data, focus, note) {
      const size = `${this.canvas.clientWidth}x${this.canvas.clientHeight}`;
      if (size !== this.size) {                       // shown, or the box changed size
        this.size = size;
        this.map.resize();
        if (this.canvas.clientWidth) this.fitKey = null;
      }
      this.layer.update(data, focus, { draw: false });  // #376: drawn once below, in the band of the frame it ends on
      this.focus = focus || null;
      if (this.roads && this.roads.focus) this.roads.focus(this.focus);     // an event at the airport: its layer on (#87)
      this.note.textContent = note || "";
      this.note.hidden = !note;
      const fid = focus ? focus.id : null;
      if (fid !== this.focusId) {                     // another call (or none): look at it whatever was done before
        this.focusId = fid;
        this.userMoved = false;
        if (this.fitKey !== null) this.map.fire("sizeup:recenter");   // framed again: a followed aircraft let go
        this.fitKey = null;
        this.layer.closePicker();
        this.clearPlace();
      }
      const key = JSON.stringify(this.focus ? this.layer.focusKey() : this.framePoints());
      if (!this.focus) {                              // no call open: the calls changed, so all of them again, as
        if (this.callsKey !== undefined && key !== this.callsKey && !this.held) {   // (held: a hydrant shown, #840)
          this.userMoved = false;                     // Recenter does (#218)
          if (this.layer.stationOpen || this.layer.markOpen) this.layer.closePicker();   // #384: a list never left over the calls
        }
        this.callsKey = key;                          // (a view switch or a resize leaves a map the viewer moved)
      } else this.callsKey = undefined;
      if (key !== this.fitKey && this.canvas.clientWidth) {
        const first = this.fitKey === null;
        this.fitKey = key;
        const following = !!(this.fol && this.fol.id);   // #358: never refit under a follow
        if (!following) { if (!this.userMoved && !this.opts.manual) this.fit(!first); }
      }
      if (this.layer.setBand) { this.layer.setBand(); this.layer.draw(); }   // #376: framed again (another call, the calls changed)
    }

    // a rig followed (centred, zoomed in, kept centred; ringed for a while) or only picked (centred, ringed)
    // near: from a click on the rig itself (#473: it is on screen): centred, zoomed in only from below FOLLOW_MIN_ZOOM;
    // else (a row's Follow, a firehouse's list) centred at UNIT_ZOOM at least, as before
    followUnit(name, near) {
      const rec = this.fol && this.layer.chips.get(name);
      if (!rec) return false;
      const ll = rec.marker.getLngLat();
      let z = UNIT_ZOOM;
      try { if (near && this.map.getZoom() >= FOLLOW_MIN_ZOOM) z = this.map.getZoom(); } catch (_) { /* */ }
      this.layer.folTrip = null;                      // a new follow: nothing carried over from the last one
      this.fol.start(name, { lon: ll.lng, lat: ll.lat }, z);   // #473: centred; zoomed in only from far out
      if (lights) lights.pick(name);
      this.layer.draw();
      return true;
    }
    focusUnit(name) {
      const rec = this.layer.chips.get(name);
      if (!rec) return false;
      if (window.MapFollow) MapFollow.takeMap(this.map);   // a rig's follower or an aircraft's: let go (#358)
      const ll = rec.marker.getLngLat();
      this.userMoved = true;                           // stay on it until Recenter
      this.map.sizeupHeld = Date.now();
      try { this.map.easeTo({ center: [ll.lng, ll.lat], zoom: Math.max(this.map.getZoom(), UNIT_ZOOM), duration: 600 }); } catch (_) { /* */ }
      if (lights) lights.pick(name);
      this.layer.draw();
      return true;
    }

    alertPoints() {                  // an event's alert aircraft, kept in its frame while near (aircraft.js, #1463)
      return window.AircraftLayer && AircraftLayer.framePoints ? AircraftLayer.framePoints(this.focus) : [];
    }

    framePoints() {                  // what the frame is made of: the call's points, or the open calls in our area
      if (this.focus) return this.layer.focusPoints();
      return areaCalls(this.opts.scene.home, ((this.layer.data && this.layer.data.map) || {}).incidents);
    }

    // A place named in a note ("@Lyon Park", #67): a pin, the map moved to it, its name in a box at the
    // top (where the station picker opens). onSet (a dispatcher, an open call): "Set as location" makes it
    // the event's location. One at a time; another call, or Close, takes it away.
    showPlace(p, onSet) {
      this.clearPlace();
      const pin = h("div", "cm-place");
      pin.append(h("span", "dot"));
      pin.title = p.label;
      const box = h("div", "cm-pop cm-place-pop");
      const head = h("div", "row");
      head.append(h("b", "", p.label));
      if (p.sub) head.append(h("span", "town", p.sub));
      const btns = h("div", "row");
      if (onSet) {
        const b = h("button", "mini", "Set as location");
        b.type = "button";
        b.title = "Make this the event's location (in the chronology)";
        b.addEventListener("click", async (e) => { e.stopPropagation(); if (await onSet()) this.clearPlace(); });
        btns.append(b);
      }
      const x = h("button", "mini quiet", "Close");
      x.type = "button";
      x.addEventListener("click", (e) => { e.stopPropagation(); this.clearPlace(); });
      btns.append(x);
      box.append(head, h("div", "dim small", "Named in a note: the event stays where it is"), btns);
      box.addEventListener("keydown", (e) => { if (e.key === "Escape") { e.stopPropagation(); this.clearPlace(); } });
      this.host.append(box);
      this.place = [new maplibregl.Marker({ element: pin, anchor: "center" }).setLngLat([p.lon, p.lat]).addTo(this.map), box];
      this.userMoved = true;                           // stay on the place until Recenter
      this.map.sizeupHeld = Date.now();
      this.map.easeTo({ center: [p.lon, p.lat], zoom: Math.max(this.map.getZoom(), 15.5), duration: 500 });
    }

    clearPlace() {
      if (this.place) { this.place[0].remove(); this.place[1].remove(); }
      this.place = null;
    }

    fit(animate) {
      const pts = this.layer.focusPoints();
      const sc = this.opts.scene;
      const w = this.canvas.clientWidth, ht = this.canvas.clientHeight;
      if (!w || !ht) return;
      const dur = animate ? 600 : 0;
      if (!this.focus) {                               // no call open: our area and the open calls in it (#218)
        const area = areaBounds(sc.home, ((this.layer.data && this.layer.data.map) || {}).incidents);
        if (!area) return this.map.jumpTo({ center: sc.home.center, zoom: sc.home.zoom });
        const p = Math.max(8, Math.min(40, Math.floor(Math.min(w, ht) / 10)));     // the buttons above, a pin's label below
        return this.map.fitBounds(area, { padding: { top: Math.min(p + 34, Math.floor(ht / 3)), bottom: Math.min(p + 28, Math.floor(ht / 3)),
                                                     left: p, right: p }, maxZoom: FOCUS_MAX_ZOOM, duration: dur });
      }
      if (!pts.length) return this.map.jumpTo({ center: sc.home.center, zoom: sc.home.zoom });
      const air = this.alertPoints();
      const b = new maplibregl.LngLatBounds(pts[0], pts[0]);
      pts.concat(air).forEach((p) => b.extend(p));
      const field = window.AirportLayer ? AirportLayer.focusBounds(this.focus) : null;   // at the airport: the whole field (#87)
      if (field) { b.extend(field[0]); b.extend(field[1]); }
      const pad = Math.max(10, Math.min(90, Math.floor(Math.min(w, ht) / 3.5)));   // room for the rigs at the edge
      if (!field && !air.length && (pts.length === 1 || (b.getEast() - b.getWest() < 1e-4 && b.getNorth() - b.getSouth() < 1e-4))) {
        return this.map.easeTo({ center: b.getCenter(), zoom: 16, duration: dur });
      }
      const top = Math.min(pad + 34, Math.floor(ht / 2.5));        // below the Recenter / Expand buttons
      this.map.fitBounds(b, { padding: { top, bottom: pad, left: pad, right: pad }, maxZoom: FOCUS_MAX_ZOOM, duration: dur });
    }
  }

  // ---- the CAD console's maps (uses cad.js: cad, $, el, show, setText, selectIncident, ...) ----------

  const views = { detail: null, big: null, overview: null, bigOpen: false, bigOnClose: null };
  const mapData = () => ({ map: cad.state && cad.state.map, lists: cad.state && cad.state.lists });
  const mapsOk = () => !!(window.maplibregl && cad.scene && cad.scene.home);
  const noPoint = (inc) => (inc && (inc.lat == null || inc.lon == null) ? "No map point" : "");

  function detail(inc) {
    const box = $("#d-map"), nomap = $("#d-nomap");
    if (window.TrainLayer) TrainLayer.panel(inc, $("#d-trains"));      // "Trains approaching" near the tracks (#131)
    if (window.VesselLayer) VesselLayer.panel(inc, $("#d-vessels"));   // a marine call's "Vessels nearby" (vessels.js)
    if (!mapsOk()) {
      show(box, false);
      show(nomap, true);
      setText(nomap, "No map");
      if (window.MapLayers) MapLayers.cameras(inc, $("#d-cams"));
      return;
    }
    show(nomap, false);
    show(box, true);
    if (window.MapLayers) MapLayers.cameras(inc, $("#d-cams"));          // the Cameras panel under the map (#73, #95)
    if (!views.detail) {
      views.detail = new RigMap(box, { scene: cad.scene, pins: true, unset: true, editable: () => canDo("app"), operator,
                                       onPick: (id) => selectIncident(id), onExpand: openBig, layers: "incident" });
    }
    views.detail.update(mapData(), inc, noPoint(inc));
    if (views.bigOpen) views.big.update(mapData(), inc, noPoint(inc));
  }

  function place(p, onSet) {           // a note's "@place" on the working event's map (cad.js showPlace)
    if (!views.detail || !mapsOk() || $("#d-map").hidden) return false;
    views.detail.showPlace(p, onSet);
    return true;
  }

  function openBig() {
    let ov = $("#cm-overlay");
    if (!ov) {
      ov = el("div", "overlay cm-overlay");
      ov.id = "cm-overlay";
      const panel = el("div", "cm-big");
      panel.setAttribute("role", "dialog");
      panel.setAttribute("aria-modal", "true");
      panel.setAttribute("aria-label", "Map");
      ov.append(panel);
      document.body.append(ov);
      ov.hidden = false;
      views.big = new RigMap(panel, { scene: cad.scene, pins: true, unset: true, editable: () => canDo("app"), operator,
                                      onPick: (id) => {        // (a Show on map's close told it was a pick, #840)
                                        const f = views.bigOnClose;
                                        views.bigOnClose = null;
                                        closeBig();
                                        if (f) f({ picked: true });
                                        selectIncident(id);
                                      }, onClose: closeBig, layers: "overview" });
    }
    UI.dialog.open(ov, { onClose: () => {                // focus in, Esc / the scrim close (ui.js)
      views.bigOpen = false;
      views.big.held = false;
      const f = views.bigOnClose;
      views.bigOnClose = null;
      if (f) f();
    } });
    views.bigOpen = true;
    const inc = cad.mode === "view" ? selected() : null;
    views.big.size = "";
    views.big.focusId = undefined;                     // look at the call again
    views.big.update(mapData(), inc, noPoint(inc));
  }
  // Show on map (#840, hydrants.js): the large map on a point, held there (the calls changing never move it; Recenter
  // does); opts.onClose: called once when it closes. The map, or null with no map here.
  function showAt(center, zoom, opts = {}) {
    if (!mapsOk()) return null;
    views.bigOnClose = null;                           // (a Show on map before this one, replaced: not a close)
    if (!views.bigOpen) openBig();
    views.bigOnClose = opts.onClose || null;
    const rm = views.big;
    rm.userMoved = true;
    rm.held = true;
    if (window.MapFollow) MapFollow.takeMap(rm.map);   // a follow lets go
    rm.map.jumpTo({ center, zoom });
    return rm;
  }
  function closeBig() {
    const ov = $("#cm-overlay");
    if (ov) UI.dialog.close(ov);
    views.bigOpen = false;
  }

  // ---- Overview: every open call at once ---------------------------------------------------------
  // The console's Overview is the map (or the cameras) beside the queue, which lists the calls (#217: its own cards
  // repeated them); the wall board, with no queue, keeps a card per call and the Notices line (.ov-side).

  const ACTIVE_FIRST = { active: 0, pending: 1, queued: 2 };

  function cardFill(li, o) {
    const live = callLive(o);
    const color = typeColor(o.type) || "#9AA3AD";
    li.className = `ov-card item ${o.status}` + (live.length ? " live" : "");
    li.style.setProperty("--c", color);
    const head = el("div", "ov-h");
    const es = eventStatus(o);
    head.append(el("b", "ov-n", incTitle(o)), stBadge(el("span"), es.name, es.bg), el("span", "rem-slot"));
    if (!o.emergency && !o.notice) head.append(nonEmergencyChip());
    li.dataset.remInc = String(o.id);                   // the wall board's card: a reminder's flash and chip (reminders.js)
    li.dataset.remChip = "";
    if (o.joint_call) head.append(el("span", "chip joint", o.joint_call));
    head.append(el("span", "spacer"), since(el("span", "ov-el", ""), o.created_at));
    const type = el("div", "ov-type", typeLabel(o.type, o.subtype) || "No type");
    const addr = el("div", "ov-addr" + (o.address ? "" : " dim"), locText(o) || "No location");
    if (o.location_qualifier) addr.title = qualTitle(o.location_qualifier, o.address);
    li.replaceChildren(head, type, addr);
    if (o.worse) li.append(el("div", "ov-worse", /^Up(grade|date)\b/.test(o.worse.label) ? o.worse.label : `Now: ${o.worse.label}`));
    const ap = o.type === "AIRPORT" ? AirportLayer.summary(o, o.subtype ? nameOf("event_subtypes", o.subtype) : "") : "";
    if (ap) li.append(el("div", "ov-airport", ap));       // "Alert 2 · B737 · unsafe gear · 12 min · RWY 16 · 140 souls (Level 5)" (#105)
    const chips = el("div", "chips ov-units");
    if (o.units.length) {
      for (const u of o.units) {
        const c = lighter(statusChip(u.status, `${u.name} ${u.status}`), u);
        c.dataset.remUnit = u.name;                       // flashes with its reminder (reminders.js)
        const t = Radio.talkingFor(u.name);
        if (t && !t.ended) c.classList.add("talking");
        chips.append(c);
      }
    } else chips.append(el("span", "dim small", o.status === "queued" ? "Page: accept" : "No units"));
    li.append(chips);
    if (live.length) {
      const l = el("div", "ov-live");
      l.append(el("b", "", "TX "),
               el("span", "", live.map((e) => `${Radio.who(e) || "Radio"} ${chName(e)}`).join(", ")));
      li.append(l);
    }
    if (o.radio) {
      const r = el("div", "ov-radio");
      const who = o.radio.rig || o.radio.talker || (o.radio.dispatcher ? "60 Control" : "radio");
      r.append(el("span", "t", fmtTime(o.radio.start)), el("b", "", who), el("span", "dim", ` ${chName(o.radio)}`));
      if (o.radio.text) r.append(el("span", "q", ` “${o.radio.text}”`));
      else r.append(el("span", "dim", " —"));
      li.append(r);
    }
    if (o.note) {
      const n = el("div", "ov-note");
      n.append(el("span", "t", fmtTime(o.note.at)), el("span", "k", o.note.kind === "note" ? "note" : o.note.kind),
               el("span", "", o.note.text));
      li.append(n);
    }
  }

  function overview(on) {
    const box = $("#overview");
    show(box, on);
    if (on) show($("#d-empty"), false);             // the overview is the landing view (and all of the wall board)
    if (!on || !cad.state) return;
    const ov = cad.state.overview || [];
    const calls = ov.filter((o) => !o.notice && o.status !== "queued")   // emergency or not
      .sort((a, b) => (ACTIVE_FIRST[a.status] - ACTIVE_FIRST[b.status]) || (a.created_at - b.created_at));
    const pages = ov.filter((o) => o.status === "queued" && (BOARD || !o.nested || (cad.fullSeen && cad.fullSeen.has(o.id))));   // (the board has no queue: it lists them)
    const notices = ov.filter((o) => o.notice && o.status !== "queued").length;   // (#1349: a line of their own)
    const n = (k) => calls.filter((o) => o.status === k).length;
    const counts = [["Active", n("active")], ["Pending", n("pending")], ...(pages.length ? [["Pages", pages.length]] : [])];
    const csig = JSON.stringify(counts), cbox = $("#ov-counts");
    if (cbox._sig !== csig) { cbox._sig = csig; cbox.replaceChildren(...counts.map(([k, v]) => el("span", "", `${k} ${v}`))); }
    // talking now, with the call each one belongs to
    const talk = ((cad.state.talking || []).filter((e) => Radio.shown(e))).slice(0, 8);
    const tbox = $("#ov-talk");
    const tsig = JSON.stringify(talk.map((e) => [e.key, e.rig, e.ended, e.channel, e.alias, e.id_on_release]).concat(ov.map((o) => [o.id, o.units.length])));
    if (tbox._sig !== tsig) {
      tbox._sig = tsig;
      tbox.replaceChildren(el("span", "dim small", talk.length ? "TX" : "No TX"));
      for (const e of talk) {
        const c = el("span", Radio.chipClass(e));
        c.append(el("span", "", Radio.label(e)));
        if (e.rig) { c.dataset.rig = e.rig.split(/,\s*/)[0]; c.title = "Click: show on map"; }   // #358: centred, ringed
        const on = ov.filter((o) => callLive(o).includes(e) || (e.rig && o.units.some((u) => e.rig.split(/,\s*/).includes(u.name))));
        if (on.length) c.append(el("span", "on", on.map((o) => incTitle(o)).join(", ")));
        tbox.append(c);
      }
    }
    // pages from 60 Control
    const pbox = $("#ov-pages");
    show(pbox, !!pages.length);
    syncList(pbox, pages, {
      key: (o) => String(o.id), sig: (o) => JSON.stringify([o.type, o.subtype, o.address, o.location_qualifier]),
      make: () => { const b = el("button", "ov-page"); b.type = "button"; b.addEventListener("click", () => selectIncident(Number(b.dataset.key))); return b; },
      fill: (b, o) => b.replaceChildren(el("b", "", "60 Control "), el("span", "", `${typeLabel(o.type, o.subtype) || "No type"}, ${locText(o) || "No location"}`),
                                        el("span", "dim", " Accept / Dismiss")),
      empty: "",
    });
    if (BOARD) syncList($("#ov-cards"), calls, {
      key: (o) => String(o.id),
      sig: (o) => JSON.stringify([o, callLive(o).map((e) => [e.key, e.rig]), o.units.map((u) => talkState(u.name)), cad.listSig.length]),
      make: () => {
        const li = el("li", "ov-card item");
        li.tabIndex = 0;
        li.setAttribute("role", "button");
        li.addEventListener("click", () => selectIncident(Number(li.dataset.key)));
        li.addEventListener("keydown", (e) => { if (e.key === "Enter") selectIncident(Number(li.dataset.key)); });
        return li;
      },
      fill: cardFill,
      empty: "None",
    });
    show($("#ov-notices"), BOARD && notices > 0);
    const theirs = incidents().filter(openNotice);                      // their hydrants aren't lost with their cards
    const sum = (count) => (window.Notif ? theirs.reduce((n, i) => n + count(i), 0) : 0);
    const held = sum((i) => Notif.held(i)), todo = sum((i) => Notif.toApply(i));
    setText($("#ov-notices"), [`Notices · ${notices}`, held && Notif.heldText(held), todo && Notif.toApplyText(todo)]
      .filter(Boolean).join(" · "));
    if (BOARD && window.MapLayers) {        // the wall board: the active highway event's two cameras, small (#95)
      const first = [...calls].sort((a, b) => !!b.emergency - !!a.emergency);   // an emergency's cameras first
      const act = first.find((o) => o.status === "active" && o.lat != null) || first.find((o) => o.lat != null) || null;
      MapLayers.cameras(act, $("#ov-cams"), { small: true });
    }
    if (mapsOk()) {
      if (!views.overview) {
        views.overview = new RigMap($("#ov-map"), { scene: cad.scene, pins: true, unset: !BOARD, editable: () => canDo("app") && !BOARD, operator,
                                                    onPick: (id) => selectIncident(id), layers: "overview", follow: !BOARD,
                                                    board: BOARD });       // the wall board's own zooms (#376)
      }
      views.overview.update(mapData(), null, "");
    } else setText($("#ov-map"), "No map");
  }

  function goOverview() {
    cad.mode = "none";
    cad.sel = null;
    cad.rec = null;
    render();
    if (window.innerWidth <= 1100) $("#detail").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  if (document.getElementById("overview") && typeof cad !== "undefined") {    // the CAD console (loaded after cad.js)
    cad.hooks.push(() => overview(cad.mode === "none" && !cad.radio));
    $("#overview-open").addEventListener("click", () => {
      if (location.hash) history.pushState(null, "", location.pathname);     // out of Settings / Radio
      window.dispatchEvent(new HashChangeEvent("hashchange"));
      goOverview();
    });
    $("#d-back").addEventListener("click", goOverview);
  }

  const detailMap = () => views.detail;   // the working event's map, for its resize handles (incident-map.js, #210)
  return { RigLayer, RigMap, detail, detailMap, place, overview, goOverview, openBig, closeBig, showAt, areaBounds, areaCalls, AREA_KM,
           followUnit, focusUnit, hoverUnits, onMap, lights, routeFrom, declutter, zoomsOf, rigClass, iconOf, vehicles: V, vehSvg,
           rowLayout, markWords, GROUP_PX, relabel };
})();
