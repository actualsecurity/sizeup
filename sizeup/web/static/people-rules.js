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

  return { noDriver };
})();
if (typeof window !== "undefined") window.PeopleRules = PeopleRules;
if (typeof module !== "undefined") module.exports = PeopleRules;
