"""Intel in the CAD: Settings > Platform > Alerts > Intel (platform admins read and change it), the events API (the map
layer's, PR 5; anyone signed in), the console card's state, Dismiss and feedback.

Settings sections (audited as "system", exported like any setting):

    intel         {enabled, push (the kill switch), push_pii (no PII scrub on intel pushes), per_hour, per_day,
                   per_category_hour, repush_min, max_repush, quiet_from, quiet_to, digest_min, airport_prealerts
                   (#1070: legacy | intel, "" the config's [atc] prealerts), squawk_topic (alerts | intel)}
                   (sizeup/intel/policy.py DEFAULTS)
    intel_packs   pack -> {mode, threshold, window_s, late_s, categories: {category: {mode, priority, ttl_min}}}
    intel_rules   rule id -> {mode, w, enabled}; "local.<name>": an admin's own rule {pack, category, any, not?, w, mode}

POST /api/cad/settings/intel {action, ...}:
    set       {key: a policy key, value}                     the intel section
    pack      {pack, mode?, threshold?, window_s?, late_s?, area?: [town, ...] ([]: the pack file's own), highway?: {buffer_m?,
              merge_m?, merge_min?, link_m?, link_min?, promote_min?} (a pack with a "highway": true category;
              rules.highway_cfg), stt_high?: true | false (its sources transcribed at HIGH: engine.py push sources),
              map_only_towns?: [town, ...] ([]: off; non-safety events there stay on the map), map_only_near_m?,
              agency_towns?: {agency: town} ({}: the file's; a talker's department's town, rules.py),
              console_cue?: off | shadow | on (a labelled console's call-out as a dispatch cue, rules.py)}
    category  {pack, category, mode?, priority?, ttl_min?}
    rule      {rule, mode?, w?, enabled?}
    local     {rule: "local.x", pack, category, any: [...], not?: [...], w?, mode?}   (new rules start in shadow)
    reset     {what: set | pack | category | rule, key?, pack?, category?, rule?}
Every change compiles the packs with it first (a bad phrase, an unknown category: 400 with the reason).

Who sees intel: everyone signed in (user, 2026-11-12), never anyone else: sourcekeys.may_see_context() (the
verified sign-in gate, the same as context traffic), on the API and in the console's state. The Intel page's list
(GET /api/cad/intel/list, sizeup/intel/eventlog.py): every event at every level and status, the same gate.
"""

from __future__ import annotations

import copy
import re

from sizeup import sourcekeys
from sizeup.cad.store import CadError
from sizeup.intel import policy as policy_mod
from sizeup.intel import rules as rules_mod
from sizeup.intel.airport import shown as air_shown
from sizeup.intel.events import VERDICTS, VOTE_PAIRS
from sizeup.intel.model import MODES, shown_place, talkers_of
from sizeup.intel.push import category_label

SECTIONS = ("intel", "intel_packs", "intel_rules")
LIST_S = 24 * 3600
EVENTS_MAX = 500


def _f(v, lo: float, hi: float, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= float(v) <= hi:
        raise CadError(f"{what}: a number from {lo:g} to {hi:g}")
    return float(v)


def _mode(v, what: str) -> str:
    if v not in MODES:
        raise CadError(f"{what}: {' | '.join(MODES)}")
    return v


def clean_value(key: str, v, section: dict):
    """One key of the "intel" section as Settings > Platform > Alerts > Intel takes it (a policy key, policy.py DEFAULTS, or the
    model's, infer.py DEFAULTS): the value to store, or CadError "<key>: why". section: the rest of the section (the
    model's price is checked against its infer_usd_in / _out). The settings import checks a file's section with this
    too (sizeup/cad/settings.py _check_import): policy.settings() would otherwise read a bad value as the default
    without a word (an imported "push": "false" left the kill switch on)."""
    if key in policy_mod.DEFAULTS:
        if key in policy_mod.BOOLS:
            if not isinstance(v, bool):
                raise CadError(f"{key}: true or false")
        elif key in ("quiet_from", "quiet_to"):
            if not isinstance(v, str) or (v and policy_mod._hm(v) is None):
                raise CadError(f"{key}: HH:MM, or empty")
        elif key == "airport_prealerts":
            if v not in policy_mod.AIRPORT_PREALERTS:
                raise CadError(f"{key}: legacy or intel (or empty: the config's [atc] prealerts)")
        elif key == "squawk_topic":
            if v not in policy_mod.SQUAWK_TOPICS:
                raise CadError(f"{key}: alerts or intel")
        else:
            lo, hi = policy_mod.LIMITS[key]
            v = int(_f(v, lo, hi, key))
        return v
    from sizeup.intel import infer as infer_mod
    if key not in infer_mod.DEFAULTS:
        raise CadError(f"{key}: not an intel setting")
    if key in infer_mod.BOOLS:
        if not isinstance(v, bool):
            raise CadError(f"{key}: true or false")
    elif key == "infer_provider":
        if v not in infer_mod.PROVIDERS:
            raise CadError(f"infer_provider: {' | '.join(infer_mod.PROVIDERS)}")
    elif key in ("infer_mode", "infer_alone_mode", "infer_pd_mode"):
        v = _mode(v, key)
    elif key == "infer_pd_pack":
        if not isinstance(v, str) or not re.fullmatch(r"[a-z0-9_]{1,40}", v):
            raise CadError(f"{key}: a pack's name")
    elif key in ("infer_model", "infer_region"):
        if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9._:/-]{2,120}", v):
            raise CadError(f"{key}: letters, digits and . _ : / - (a Bedrock model id or region)")
        cur = {**infer_mod.DEFAULTS, **(section or {})}
        if key == "infer_model" and infer_mod.price({**cur, "infer_model": v}) is None:
            raise CadError(f"infer_model: no known price for {v}: set infer_usd_in and infer_usd_out first "
                           f"(known: {', '.join(sorted(infer_mod.PRICES))})")
    else:
        lo, hi = infer_mod.LIMITS[key]
        v = _f(v, lo, hi, key)
    return v


def _model_status(eng) -> dict:
    """The local model behind the police rules (sizeup/intel/backing.py): its status, never a prompt or an answer."""
    b = getattr(eng, "backing", None)
    if b is None:
        return {"on": False, "ready": False, "backend": "none", "pc": "not here"}
    try:
        return b.status()
    except Exception as e:  # noqa: BLE001 - never keeps the card from showing
        return {"on": False, "ready": False, "backend": "none", "pc": type(e).__name__}


class IntelAdmin:
    def __init__(self, cad, engine):
        from sizeup.intel.eventlog import IntelLog
        from sizeup.intel.notes import IntelNotes
        self.cad, self.engine = cad, engine
        self._state = None
        self.eventlog = IntelLog(cad, engine)
        self.notes = IntelNotes(cad, engine)            # notes and tags per event (sizeup/intel/notes.py)

    # -- reading ----------------------------------------------------------------------------------------------------

    def _ov(self) -> dict:
        s = self.cad.settings
        return {k: s.section(k) for k in SECTIONS}

    def page(self, gate: bool = True) -> dict:
        """GET /api/cad/intel: Settings > Platform > Alerts > Intel (gate: the sign-in check; a settings write is a platform admin's)."""
        if gate and not sourcekeys.may_see_context(self.cad.comms.context_broadcast):
            raise CadError("intel needs a sign-in")
        ov = self._ov()
        eng = self.engine
        now = self.cad.clock()
        stats = eng.events.stats(now - 7 * 86400) if hasattr(eng.events, "stats") else {}
        po, ro = ov["intel_packs"], ov["intel_rules"]
        packs = []
        for p in eng.packs:
            mine = po.get(p.name) or {}
            cats = [{"name": c, "label": d["label"], "mode": d["mode"], "priority": d["priority"], "ttl_min": d["ttl_min"],
                     "edited": c in (mine.get("categories") or {}), "safety": d["safety"]} for c, d in p.categories.items()]
            rules = [{"id": r.id, "v": r.v, "category": r.category, "w": r.w, "mode": r.mode, "enabled": r.enabled,
                      "any": [x.src for x in r.any], "not": [x.src for x in r.nots], "edited": r.id in ro,
                      "local": r.id.startswith("local."), **stats.get(r.id, {"hits": 0, "events": 0})} for r in p.rules]
            packs.append({"name": p.name, "label": p.label, "mode": p.mode, "threshold": p.threshold, "window_s": p.window_s, "late_s": p.late_s,
                          "accept": p.accept, "scope": p.scope, "area": list(p.area), "categories": cats, "rules": rules,
                          "agency_towns": dict(p.agency_towns), "agency_guesses": self._agency_guesses(p),
                          "console_cue": p.console_cue,
                          "edited": {k: k in mine for k in ("mode", "threshold", "window_s", "late_s", "area", "agency_towns",
                                                            "console_cue")}})
        counts = eng.events.counts(now - LIST_S) if hasattr(eng.events, "counts") else {}
        try:        # what the engine did with what it was handed, a line per pack (sizeup/intel/counters.py)
            counters = eng.counts(now)
        except Exception:  # noqa: BLE001 - the counters never keep the card from showing
            counters = None
        return {"settings": eng.policy.cfg, "defaults": policy_mod.DEFAULTS, "edited": sorted(ov["intel"]),
                # who pushes HPN ATC's pre-alerts now (#1070): the setting, else the config's [atc] prealerts
                "airport": {"mode": eng.airport_mode() if hasattr(eng, "airport_mode") else "legacy",
                            "config": getattr(eng, "airport_default", "legacy")},
                "packs": packs, "channels": self._channels(), "modes": list(MODES), "ruleset_hash": eng.ruleset_hash(), "counts_24h": counts,
                "counters": counters,
                "verdicts": list(VERDICTS), "queue": {"dropped": eng.dropped, "errors": eng.errors},
                "listen": eng.listen.status() if eng.listen is not None else {"configured": False, "why": "not here"},
                "infer": eng.infer.status() if eng.infer is not None else {"on": False, "ready": False, "why": "not here"},
                "model": _model_status(eng),
                "push_topic": self._push_topic(), "may_edit": True}

    def _channels(self) -> dict:
        """engine.channels(): what reads each channel and what it can raise (#1765, #1767); {} when not known now."""
        try:
            return self.engine.channels()
        except Exception as e:  # noqa: BLE001 - the known sources never keep the page from showing
            self.engine.log(f"intel: channels: {type(e).__name__}")
            return {}

    def _agency_guesses(self, pack) -> list[dict]:
        """Each agency Settings > Radios labels (another system's radios) -> the town the town prior would use, per
        source with several towns, and how it was found (settings | name | initials; "" none): a wrong guess is visible here
        and agency_towns corrects it."""
        from sizeup.intel import talkers as talkers_mod
        out: list[dict] = []
        seen: set = set()
        for src, towns in (pack.towns or {}).items():
            if len(towns) < 2:
                continue
            for lab in self.engine.talkers.labels():
                t = talkers_mod.parse(lab)
                k = (src, t.agency or t.label)
                if k in seen:
                    continue
                seen.add(k)
                town, how = talkers_mod.town_why(t, towns, pack.agency_towns)
                out.append({"source": src, "agency": t.agency or t.label, "town": town, "how": how})
        return out

    def _push_topic(self) -> dict | None:
        """Whether intel pushes have a topic in effect (sizeup/notify.py: their own only), never its name: {set, source}.
        None: no pushes here (no Pushes, or Settings unreadable)."""
        p = getattr(self.cad, "pushes", None)
        if p is None:
            return None
        try:
            from sizeup.notify import INTEL
            e = p.effective(INTEL)
        except Exception:  # noqa: BLE001 - never keeps the card from showing
            return None
        return {"set": bool(e["topic"]), "source": e["source"]}

    def events(self, q: dict, admin: bool = False) -> dict:
        """GET /api/cad/intel/events?since=&bbox=w,s,e,n&mode=map,push&status=open|all&limit=: the map layer's. The
        shadow and log events (rules being tuned) only for an admin."""
        if not sourcekeys.may_see_context(self.cad.comms.context_broadcast):
            raise CadError("intel needs a sign-in")
        now = self.cad.clock()

        def one(k: str, d: str = "") -> str:
            return str((q.get(k) or [d])[0])
        try:
            since = float(one("since", "0") or 0)
        except ValueError:
            raise CadError("since: unix seconds") from None
        allowed = MODES if admin else ("map", "push")
        modes = [m for m in one("mode", "map,push").split(",") if m in allowed] or ["map", "push"]
        status = one("status", "open")
        try:
            limit = max(1, min(EVENTS_MAX, int(one("limit", "200"))))
        except ValueError:
            limit = 200
        where, args = ["last_at >= ?", f"mode IN ({','.join('?' * len(modes))})"], [max(since, now - 7 * 86400), *modes]
        if status == "open":
            where.append("status = 'open'")
        bbox = one("bbox")
        if bbox:
            try:
                w, s, e, n = (float(x) for x in bbox.split(","))
            except ValueError:
                raise CadError("bbox: w,s,e,n") from None
            where.append("lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?")
            args += [s, n, w, e]
        rows = self.engine.events.rows(" AND ".join(where), args, limit) if hasattr(self.engine.events, "rows") else []
        return {"events": [self.shown(r) for r in rows], "now": now, "ruleset_hash": self.engine.ruleset_hash()}

    def listing(self, q: dict, operator: str = "") -> dict:
        """GET /api/cad/intel/list: the Intel page (sizeup/intel/eventlog.py), anyone signed in."""
        if not sourcekeys.may_see_context(self.cad.comms.context_broadcast) or not hasattr(self.engine.events, "rows"):
            raise CadError("intel needs a sign-in")
        if str((q.get("map") or [""])[0]) == "1":             # the page's map (#937): its pins, every page
            return self.eventlog.map(q)
        return self.eventlog.list(q, operator)

    def search(self, q: dict) -> dict:
        """GET /api/cad/intel/search: Search's opt-in Intel events (#937, sizeup/intel/eventlog.py), as the list."""
        if not sourcekeys.may_see_context(self.cad.comms.context_broadcast) or not hasattr(self.engine.events, "rows"):
            raise CadError("intel needs a sign-in")
        return self.eventlog.search(q)

    def shown(self, e: dict) -> dict:
        """An event as the console and the map read it (no transcript text: the rows play from their ids)."""
        p = self.engine.pack(e["pack"])
        cat = p.category(e["category"]) if p else {}
        label = category_label(cat, p.label if p else "", e["category"])     # beside its pack's label: never twice
        return {"id": e["id"], "domain": e["domain"], "pack": e["pack"], "pack_label": p.label if p else e["pack"],
                "category": e["category"], "label": label, "tag": cat.get("tag") or "",
                "safety": bool(cat.get("safety")), "subject": e["subject"], "source_key": e["source_key"],
                "first_at": e["first_at"], "last_at": e["last_at"], "until": e["until"], "status": e["status"],
                "what": e["what_score"], "level": e["level"], "where": e["where_score"], "precision": e["precision"],
                "confirmed": bool(e["confirmed"]), "lat": e["lat"], "lon": e["lon"], "radius_m": e["radius_m"],
                "place": e["label_full"], "town": e["town"], "alts": e["alts"], "basis": e["basis"], "mode": e["mode"],
                # no place heard: who said it as the coarse place ("Port Chester (talker)", precision town: model.py)
                **shown_place(e),
                # who said it and who answered (engine.py _talkers): labels, never a raw radio ID
                "talkers": talkers_of(e),
                **air_shown(e),                       # an airport pack's event (#1070): its aircraft
                "priority": e["priority"], "pushed_at": e["pushed_at"], "suppressed": e["suppressed"],
                "delivery": e.get("delivery"),        # the last push at ntfy: {ok, at, status, id | error} or None
                "traffic_ids": e["traffic_ids"][-12:], "rules": e["rules"], "accept": bool(p.accept) if p else False,
                "dismissed_by": e.get("dismissed_by", ""), "note": e.get("note", ""),
                "near_incident": e.get("near_incident"), "handoff": e.get("handoff") or [],
                "fd": e.get("fd") or "", "fd_shown": self._fd_shown(e),
                # the model's category when it is the model's alone (not pushed): "model: MVA with injuries?" on the card
                "suggested": label if any(str(r[0]).startswith("infer.") for r in e["rules"] or [])
                and e["mode"] != "push" else ""}

    def _fd_shown(self, e: dict) -> str:
        """"FD on scene · #26-000123" for an event the FD was already at (engine.py _fire, fd_shown: the number as the
        lookup last gave it, no read here); "" for none."""
        return self.engine.fd_shown(e.get("fd") or "", e.get("near_incident")) if e.get("fd") else ""

    def state(self, now: float | None = None) -> dict | None:
        """The console's card: open events at map or push, newest first; None for a viewer who may not see them."""
        if not sourcekeys.may_see_context(self.cad.comms.context_broadcast) or not hasattr(self.engine.events, "rows"):
            return None
        now = self.cad.clock() if now is None else now
        # read again only when intel wrote something (its own rev, never store.rev) or a minute passed (until)
        key = (getattr(self.engine.events, "rev", 0), int(now // 60))
        if self._state is None or self._state[0] != key:
            rows = self.engine.events.rows("status = 'open' AND mode IN ('map', 'push') AND until > ?", (now,), 20)
            self._state = (key, {"open": [self.shown(r) for r in rows]})
        return self._state[1]

    # -- a person's verdict -----------------------------------------------------------------------------------------

    def dismiss(self, eid: int, body: dict) -> dict:
        op = str(body.get("operator") or "")[:120]
        if not self.engine.events.dismiss(eid, op, self.cad.clock()):
            raise CadError(f"no open pre-alert {eid}")
        ev = self.engine.events.get(eid)
        if ev is not None:
            self.engine.dismissed(ev)             # its window spent; mute_min keeps it from coming straight back
        v = str(body.get("verdict") or "noise") if body.get("verdict") in VERDICTS else "noise"
        if v in VOTE_PAIRS and hasattr(self.engine.events, "ensure_vote"):
            self.engine.events.ensure_vote(eid, v, op, self.cad.clock())     # a Noise vote already there: not twice
        else:
            self.engine.events.feedback(eid, None, v, op, self.cad.clock())
        return {"ok": True}

    def feedback(self, eid: int, body: dict) -> dict:
        v = body.get("verdict")
        if v not in VERDICTS:
            raise CadError(f"verdict: {' | '.join(VERDICTS)}")
        if self.engine.events.get(eid) is None:
            raise CadError(f"no pre-alert {eid}")
        if v in VOTE_PAIRS and hasattr(self.engine.events, "vote"):     # a vote: one each, again takes it back
            fid, removed = self.engine.events.vote(eid, v, str(body.get("operator") or ""), self.cad.clock())
            return {"ok": True, "id": fid, "removed": removed}
        cc = str(body.get("category") or "")[:40]
        fid = self.engine.events.feedback(eid, None, v, str(body.get("operator") or ""), self.cad.clock(),
                                          corrected_category=cc)
        return {"ok": True, "id": fid}

    def pick_aircraft(self, eid: int, body: dict) -> dict:
        """POST /api/cad/intel/<id>/aircraft {hex}: a not-identified airport event's aircraft, picked from its
        candidates (engine.pick_aircraft)."""
        try:
            return self.engine.pick_aircraft(eid, str(body.get("hex") or "")[:12], str(body.get("operator") or ""))
        except ValueError as e:
            raise CadError(str(e)) from None

    # -- Settings > Platform > Alerts > Intel ----------------------------------------------------------------------------------

    def settings_op(self, action: str, body: dict, op: str) -> dict:
        from sizeup.cad.settings import REMOVE
        ov = self._ov()
        trial = copy.deepcopy(ov)
        audit_key, old, new = "", None, None
        if action == "set" and str(body.get("key") or "").startswith("infer"):
            from sizeup.intel import infer as infer_mod
            key = str(body.get("key"))
            if key not in infer_mod.DEFAULTS:
                raise CadError(f"key: {' | '.join(infer_mod.DEFAULTS)}")
            v = clean_value(key, body.get("value"), ov["intel"])
            changes = [("intel", key, REMOVE if v == infer_mod.DEFAULTS[key] else v)]
            audit_key, old, new = f"intel/{key}", ov["intel"].get(key, infer_mod.DEFAULTS[key]), v
        elif action == "set":
            key = body.get("key")
            if not isinstance(key, str) or key not in policy_mod.DEFAULTS:
                raise CadError(f"key: {' | '.join(policy_mod.DEFAULTS)}")
            v = clean_value(key, body.get("value"), ov["intel"])
            changes = [("intel", key, REMOVE if v == policy_mod.DEFAULTS[key] else v)]
            audit_key, old, new = f"intel/{key}", ov["intel"].get(key, policy_mod.DEFAULTS[key]), v
        elif action in ("pack", "category"):
            pname = str(body.get("pack") or "")
            if self.engine.pack(pname) is None:
                raise CadError(f"no pack {pname!r}")
            cur = copy.deepcopy(ov["intel_packs"].get(pname) or {})
            if action == "pack":
                for k in ("mode", "threshold", "window_s", "late_s"):
                    if k in body:
                        cur[k] = (_mode(body[k], "mode") if k == "mode" else
                                  _f(body[k], 0, 1, "threshold") if k == "threshold" else
                                  _f(body[k], 30, 3600, "late_s") if k == "late_s" else _f(body[k], 10, 1800, "window_s"))
                if "highway" in body:
                    if not self.engine.pack(pname).hw:
                        raise CadError(f"{pname} has no highway category")
                    try:
                        hw = {k: v for k, v in (body["highway"] or {}).items() if k in rules_mod.HIGHWAY}
                        rules_mod.highway_cfg({**(cur.get("highway") or {}), **hw}, pname)
                    except (ValueError, AttributeError) as e:
                        raise CadError(str(e)) from None
                    cur["highway"] = {**(cur.get("highway") or {}), **hw}
                if "stt_high" in body:
                    if not self.engine.pack(pname).hw:
                        raise CadError(f"{pname} has no highway category")
                    if not isinstance(body["stt_high"], bool):
                        raise CadError("stt_high: true or false")
                    cur["stt_high"] = body["stt_high"]
                if "area" in body:
                    try:
                        towns = list(rules_mod.area(body["area"], "area"))
                    except ValueError as e:
                        raise CadError(str(e)) from None
                    if towns:
                        cur["area"] = towns
                    else:
                        cur.pop("area", None)           # empty: the pack file's own area
                if "map_only_towns" in body:
                    try:
                        cur["map_only_towns"] = list(rules_mod.area(body["map_only_towns"], "map_only_towns"))
                    except ValueError as e:
                        raise CadError(str(e)) from None   # (kept even when empty: an empty list is off)
                if "map_only_near_m" in body:
                    cur["map_only_near_m"] = _f(body["map_only_near_m"], 0, 20000, "map_only_near_m")
                if "agency_towns" in body:
                    try:
                        at = rules_mod.agency_towns(body["agency_towns"], "agency_towns")
                    except ValueError as e:
                        raise CadError(str(e)) from None
                    if at:
                        cur["agency_towns"] = at
                    else:
                        cur.pop("agency_towns", None)   # empty: the pack file's own
                if "console_cue" in body:
                    try:
                        cur["console_cue"] = rules_mod.console_cue(body["console_cue"], "console_cue")
                    except ValueError as e:
                        raise CadError(str(e)) from None
                audit_key = f"intel_packs/{pname}"
            else:
                cat = str(body.get("category") or "")
                if cat not in self.engine.pack(pname).categories:
                    raise CadError(f"no category {cat!r} in {pname}")
                cc = cur.setdefault("categories", {}).setdefault(cat, {})
                if "mode" in body:
                    cc["mode"] = _mode(body["mode"], "mode")
                if "priority" in body:
                    cc["priority"] = int(_f(body["priority"], 1, 5, "priority"))
                if "ttl_min" in body:
                    cc["ttl_min"] = _f(body["ttl_min"], 1, 1440, "ttl_min")
                audit_key = f"intel_packs/{pname}/{cat}"
            changes = [("intel_packs", pname, cur)]
            old, new = ov["intel_packs"].get(pname), cur
        elif action in ("rule", "local"):
            rid = str(body.get("rule") or "")
            cur = copy.deepcopy(ov["intel_rules"].get(rid) or {})
            if action == "local":
                if not rid.startswith("local.") or not rid[6:].replace("_", "").isalnum() or len(rid) > 40:
                    raise CadError("rule: local.<letters, digits, _> (at most 40)")
                if not isinstance(body.get("any"), list) or not body["any"]:
                    raise CadError("any: a list of phrases")
                cur = {"pack": str(body.get("pack") or ""), "category": str(body.get("category") or ""),
                       "any": [str(x)[:rules_mod.PHRASE_MAX] for x in body["any"]][:20],
                       "not": [str(x)[:rules_mod.PHRASE_MAX] for x in body.get("not") or []][:20],
                       "w": _f(body.get("w", 0.5), -1, 1, "w"), "mode": _mode(body.get("mode", "shadow"), "mode"),
                       "v": int(cur.get("v", 0)) + 1}
                if self.engine.pack(cur["pack"]) is None or cur["category"] not in self.engine.pack(cur["pack"]).categories:
                    raise CadError("pack and category: one of the packs' categories")
            else:
                if not any(r.id == rid for p in self.engine.packs for r in p.rules):
                    raise CadError(f"no rule {rid!r}")
                if "mode" in body:
                    cur["mode"] = _mode(body["mode"], "mode")
                if "w" in body:
                    cur["w"] = _f(body["w"], -1, 1, "w")
                if "enabled" in body:
                    if not isinstance(body["enabled"], bool):
                        raise CadError("enabled: true or false")
                    cur["enabled"] = body["enabled"]
            changes = [("intel_rules", rid, cur)]
            audit_key, old, new = f"intel_rules/{rid}", ov["intel_rules"].get(rid), cur
        elif action == "reset":
            what = body.get("what")
            if what == "set":
                key = str(body.get("key") or "")
                changes, audit_key = [("intel", key, REMOVE)], f"intel/{key}"
                old = ov["intel"].get(key)
            elif what == "pack":
                key = str(body.get("pack") or "")
                changes, audit_key, old = [("intel_packs", key, REMOVE)], f"intel_packs/{key}", ov["intel_packs"].get(key)
            elif what == "category":
                pname, cat = str(body.get("pack") or ""), str(body.get("category") or "")
                cur = copy.deepcopy(ov["intel_packs"].get(pname) or {})
                (cur.get("categories") or {}).pop(cat, None)
                changes = [("intel_packs", pname, cur if cur.get("categories") or set(cur) - {"categories"} else REMOVE)]
                audit_key, old = f"intel_packs/{pname}/{cat}", ov["intel_packs"].get(pname)
            elif what == "rule":
                key = str(body.get("rule") or "")
                changes, audit_key, old = [("intel_rules", key, REMOVE)], f"intel_rules/{key}", ov["intel_rules"].get(key)
            else:
                raise CadError("what: set | pack | category | rule")
            new = "default"
        else:
            raise CadError("action: set | pack | category | rule | local | reset")
        for sec, key, val in changes:                     # compiles with the change, or says why not
            if val is REMOVE:
                trial[sec].pop(key, None)
            else:
                trial[sec][key] = val
        try:
            rules_mod.load_packs(None, trial)
        except ValueError as e:
            raise CadError(str(e)) from None
        out = self.cad.settings._commit(changes, op, [("system", audit_key, old, new)])
        self.engine.reload()
        return {**out, "intel": self.page(gate=False)}
