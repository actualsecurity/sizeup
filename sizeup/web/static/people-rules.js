// Who drives, who is crew, and what a phone's duty checks say, as the console words them: no page and no requests
// (responders.js and settings.js draw them; tests/test_people_rules.py runs this file with node).
"use strict";

const PeopleRules = (() => {
  // GET /api/cad/responders items of one call -> the rigs on it (by name) with nobody driving (#1678): every answer for
  // it that is still coming is `crew`. A hub from before `crew` marks none, so there is none.
  function noDriver(items) {
    const coming = items.filter((x) => x.rig && x.status !== "not_coming");
    const driven = new Set(coming.filter((x) => !x.crew).map((x) => x.rig));
    return new Set(coming.map((x) => x.rig).filter((r) => !driven.has(r)));
  }

  // A driving qualification (quals: the settings' list, `driver` true) and none of the rigs that can be given (units)
  // ticked on their drivers list: they drive no rig (#1678). Not who is tied to a chief's own car (tie, one of cars):
  // they drive that.
  function drivesNone(quals, held, listed, units, tie, cars) {
    return !(cars || []).includes(tie) && quals.some((q) => q.driver && (held || []).includes(q.id)) && !(listed || []).some((u) => units.includes(u));
  }

  // What a phone's duty check found (#1680, GET /api/cad/area/checks) in the phone's own setting names. A value this
  // page doesn't know is shown as it came.
  const WORDS = {
    missing: { always: "Location not set to Always", precise: "Precise Location off", off: "Location off",
               refresh: "Background App Refresh off", low_power: "Low Power Mode on" },
    woke: { circle: "Firehouse circle", record: "Visit record", moved: "Moved", alert: "Alert",
            refresh: "Background refresh", opened: "App opened" },
    found: { area: "In the area", outside: "Outside", unknown: "Not known" },
    told: { taken: "Sent", unchanged: "No change", failed: "Failed", refused: "Refused", not_sent: "Not sent" },
  };
  const word = (kind, v) => WORDS[kind][v] || String(v).replace(/_/g, " ");
  const missingWords = (c) => (c.missing || []).map((m) => word("missing", m)).join(", ");
  const foundWords = (c) => (c.found === "firehouse" ? c.place || c.house || "Firehouse" : word("found", c.found));
  const toldWords = (c) => word("told", c.told) + (c.answer ? `: ${c.answer.replace(/_/g, " ")}` : "");
  // checks, newest first -> {paused: the last check that paused automatic duty, resumed: the first after it that put it
  // on again, or null}, or null where none paused
  function lastPause(checks) {
    const i = checks.findIndex((c) => c.event === "paused");
    if (i < 0) return null;
    return { paused: checks[i], resumed: checks.slice(0, i).reverse().find((c) => c.event === "resumed") || null };
  }

  return { noDriver, drivesNone, word, missingWords, foundWords, toldWords, lastPause };
})();
if (typeof window !== "undefined") window.PeopleRules = PeopleRules;
if (typeof module !== "undefined") module.exports = PeopleRules;
