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
  // ticked on their drivers list: they drive no rig (#1678).
  function drivesNone(quals, held, listed, units) {
    return quals.some((q) => q.driver && (held || []).includes(q.id)) && !(listed || []).some((u) => units.includes(u));
  }

  return { noDriver, drivesNone };
})();
if (typeof window !== "undefined") window.PeopleRules = PeopleRules;
if (typeof module !== "undefined") module.exports = PeopleRules;
