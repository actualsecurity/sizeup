"""One station updates at a time (#1618): the hub gives out turns.

A station downloads and checks an update whenever it likes. When it is ready to switch, its updater says so (state
"deferred", hold phase "turn", in the status the station posts) and waits for the hub's word, in the answer to that post:

    "turn": {"on": false}                       no turns here (one station): it goes when it likes, as ever
            {"on": true, "for": sha, "left": s} its turn, to be begun within s seconds
            {"on": true, "why": "..."}          not yet, and why (it reaches the deploy check's public log: no station's or
                                                channel's name in it, those are in the hub's own log)

A turn is given when no other station has one, every other station reports and isn't switching, and each job this station
shares with others is being done by one of them right now. Null in StationState.turn() is "not known": wait. The least
important station goes first; the primary last. A turn ends when the station runs that build with every job back that
worked before, for WELL_S. When it went back to its old build, or isn't as it was after SWITCH_S, that build stops for all
the others until the hub moves on. Going back never needs a turn.

What must outlive this hub process (whose turn, what stopped, since when one lets others go first) is in hub.sqlite; a hub that can't write it gives none."""

from __future__ import annotations

import json
import threading
import time
from typing import Callable

from sizeup.cloud.autoupdate import FULL_SHA, equivalent_to, same_build, short

KEY = "update_turns"
TURN_S = 900.0              # a turn not begun by then is over
SWITCH_S = 1800.0           # begun: as it was before within this (a restart of the whole PC included), or it stops
WELL_S = 120.0              # ... and for this long, before the next one
SILENT_S = 180.0            # a new hub process waits this long for a station's first report before it calls it silent
FIRST_S = 2 * 3600.0        # how long a station waits for less important ones to go first
SKEW_S = 60.0
HELD, FIRST = "another station has its turn", "another station goes first"
LATE_S = 30.0               # a switch begun at the end of a turn is in the station's posts by then


def _jobs(v: dict) -> dict:
    return {k: j for k, j in (v["jobs"] or {}).items() if j.get("assigned")}


def _rank(v: dict) -> tuple:
    return bool(v["primary"]), len(_jobs(v)), v["id"]


class Turns:
    def __init__(self, db, members: Callable[[], list], log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.time):
        """members: the stations the hub takes, each a StationState (Hub.taken)."""
        self.db, self.members, self.log, self.clock = db, members, log, clock
        self.started = clock()
        self.asked: dict[str, float] = {}                    # station: since when it has let less important ones go first
        self._lock = threading.Lock()                        # (each station's post has a thread of its own)
        self._said: dict[str, tuple[str, str]] = {}
        self.held, self.stop = None, None                    # whose turn; the build that stopped
        self._loaded = False

    # -- kept in hub.sqlite ----------------------------------------------------------------------------------------

    def _load(self) -> None:
        if self._loaded:
            return
        try:
            d = json.loads(self.db.get(KEY) or "{}")
        except ValueError:
            d = {}
        d = d if isinstance(d, dict) else {}
        need = {"held": {"station", "to", "at", "until", "began", "well", "proc", "jobs"}, "stop": {"station", "to", "at", "why"}}
        for k, fields in need.items():
            setattr(self, k, d[k] if isinstance(d.get(k), dict) and fields <= set(d[k]) else None)
        asked = d.get("asked") if isinstance(d.get("asked"), dict) else {}
        self.asked = {k: float(t) for k, t in asked.items() if isinstance(t, (int, float))}
        self._loaded = True

    def _keep(self, held: dict | None, stop: dict | None, asked: dict | None = None) -> None:
        """Written first: what isn't kept isn't given."""
        asked = self.asked if asked is None else asked
        self.db.put(KEY, json.dumps({"held": held, "stop": stop, "asked": asked}, separators=(",", ":")))
        self.held, self.stop, self.asked = held, stop, asked

    # -- the word in the answer to a station's post ----------------------------------------------------------------

    def word(self, me) -> dict:
        try:
            with self._lock:                                 # (one decision at a time: never two turns)
                return self._word(me, self.clock())
        except Exception as e:  # noqa: BLE001 - never in the way of the station's post; and no turn from a hub in doubt
            self.log(f"turns: not decided: {type(e).__name__}: {str(e)[:120]}")
            return {"on": True, "why": "the hub can't tell now"}

    def _word(self, me, now: float) -> dict:
        members = self.members()
        if len(members) < 2:
            try:
                self._load()
                if self.held or self.stop or self.asked:
                    self._keep(None, None, {})
            except Exception as e:  # noqa: BLE001 - tidying up: one station never waits for it
                self.log(f"turns: not cleared: {type(e).__name__}")
            return {"on": False}
        self._load()
        views = {m.id: m.turn(now) for m in members}
        self._step(views, now)
        v = views.get(me.id)
        if v is None:
            return {"on": False}                             # (one the hub doesn't take covers nothing)
        u, h = v["update"], self.held
        if h and h["station"] == me.id:
            if h["began"] is not None:
                return {"on": True, "why": "its turn has begun"}
            if now >= h["until"]:
                return {"on": True, "why": "its turn is over"}
            why, who = self._why_not(v, h["to"], views, members, now)
            if not why:
                return {"on": True, "for": h["to"], "left": round(h["until"] - now, 1)}
            self.log(f"turns: {me.id}'s turn is taken back: {why} ({who})")      # (the one that covers it is gone, say)
            self._keep(None, self.stop)
            return {"on": True, "why": why}
        to = u["to"] or ""
        if u["state"] == "current":
            self._let_first(me.id, None)
        if u["state"] != "deferred" or (u["hold"] or {}).get("phase") != "turn" or not FULL_SHA.fullmatch(to):
            return {"on": True, "why": ""}                   # (a page came in between, say: it goes on waiting from when it did)
        why, who = self._why_not(v, to, views, members, now)
        if (why, who) != self._said.get(me.id, ("", "")):
            self._said[me.id] = (why, who)
            if why:
                self.log(f"turns: {me.id} waits with {short(to)}: {why} ({who})")
        if why:
            # (only that wait is limited, over new builds and pages in between too; one for another reason starts it anew)
            if why != HELD:
                self._let_first(me.id, self.asked.get(me.id, now) if why == FIRST else None)
            return {"on": True, "why": why}
        self._keep({"station": me.id, "to": to, "at": now, "until": now + TURN_S, "began": None, "well": None,
                    "proc": v["proc"], "jobs": sorted(k for k, j in _jobs(v).items() if j["working"])}, self.stop)
        self.log(f"turns: {me.id} may switch to {short(to)}")
        return {"on": True, "for": to, "left": TURN_S}

    def _let_first(self, sid: str, since: float | None) -> None:
        if self.asked.get(sid) != since:
            asked = {k: t for k, t in self.asked.items() if k != sid}
            self._keep(self.held, self.stop, asked if since is None else {**asked, sid: since})

    def _why_not(self, v: dict, to: str, views: dict, members: list, now: float) -> tuple[str, str]:
        """(why, which station or job)."""
        if self.held and self.held["station"] != v["id"]:
            return HELD, self.held["station"]
        if self.stop and same_build(self.stop["to"], to):
            return "this build went wrong on another station", self.stop["station"]
        if v["jobs"] is None:
            return "its own jobs aren't known yet", v["id"]
        others = [(m, views[m.id]) for m in members if m.id != v["id"]]
        for _, o in others:
            if not o["reported"] and now - self.started < SILENT_S:
                return "the hub has just started", o["id"]
            if not o["connected"] or o["jobs"] is None:
                return "another station doesn't report", o["id"]
            if o["update"]["active"] and o["update"]["began"] is not None:
                return "another station is switching", o["id"]
        for key in _jobs(v):
            share = [_jobs(o)[key] for _, o in others if key in _jobs(o)]
            if share and not any(j["working"] is True for j in share):
                return "no other station covers one of its channels now", key
        if self.held is None and now - self.asked.get(v["id"], now) < FIRST_S:
            for m, o in others:
                if _rank(o) < _rank(v) and self._still_to_go(m, o, to):
                    return FIRST, o["id"]
        return "", ""

    @staticmethod
    def _still_to_go(m, o: dict, to: str) -> bool:
        """Station o is on its way to this build too (not paused, not given up, not there already)."""
        u, build = o["update"], o["build"]
        said = ((m.status or {}).get("version") or {}).get("update")
        if build is None or same_build(build, to) or equivalent_to(said if isinstance(said, dict) else {}, to, build):
            return False
        return u["state"] not in ("paused", None) and not any(same_build(k, to) for k in u["failed"] or {})

    # -- the turn under way ----------------------------------------------------------------------------------------

    def _step(self, views: dict, now: float) -> None:
        if self.stop and not self.held and (s := views.get(self.stop["station"])) and self.stop.get("jobs") is not None \
                and not self._missing(s, self.stop["to"], self.stop["jobs"]):
            self.log(f"turns: {s['id']} is as it was after all: {short(self.stop['to'])} goes on")
            self._keep(None, None)
        h = self.held
        if h is None:
            return
        v = views.get(h["station"])
        if v is None:                                        # (deleted or revoked)
            return self._keep(None, self.stop)
        u = v["update"]
        mine = u["began"] is not None and u["began"] >= h["at"] - SKEW_S
        if h["began"] is None:
            if not mine and not (same_build(v["build"], h["to"]) and v["proc"] != h["proc"]):
                # (its updater writes down that it switches before it does: a post from well after the end that says
                # nothing of it means it didn't. No post: it may be switching right now)
                heard = v["last_state"] is not None and v["last_state"] > h["until"] + LATE_S
                elsewhere = u["state"] in ("current", "behind", "paused", "failed", "failed-before") or \
                    bool(u["to"]) and not same_build(u["to"], h["to"])
                if heard or elsewhere:
                    self.log(f"turns: {h['station']} didn't use its turn")
                    self._keep(None, self.stop)
                elif now >= h["until"] + SWITCH_S:
                    self._stopped(h, "not heard of since its turn", now, jobs=h["jobs"])
                return
            h = dict(h, began=now)
            self._keep(h, self.stop)
        if mine and u["active"] is False and u["result"] in ("rolled_back", "failed"):
            return self._stopped(h, "it went back to its old version" if u["result"] == "rolled_back" else
                                 "it failed, and so did going back", now)
        missing = self._missing(v, h["to"], h["jobs"])
        if missing:
            if h["well"] is not None:
                self._keep(dict(h, well=None), self.stop)
            if now - h["began"] >= SWITCH_S:
                self._stopped(h, f"after {SWITCH_S / 60:.0f} min: {missing}", now, jobs=h["jobs"])
        elif h["well"] is None:
            self._keep(dict(h, well=now), self.stop)
        elif now - h["well"] >= WELL_S:
            self.log(f"turns: {h['station']} runs {short(h['to'])}, everything back")
            self._keep(None, None)

    @staticmethod
    def _missing(v: dict, to: str, jobs: list) -> str:
        """What isn't as it was before the switch; "" when it is."""
        if not v["connected"] or v["build"] is None or v["jobs"] is None:
            return "it doesn't report"
        if v["update"]["active"] is not False:
            return "it is still updating"
        if not same_build(v["build"], to):
            return f"it runs {short(v['build'])}"
        # (one an admin turned off is listed so, and not missed; one the new build no longer lists is)
        out = [k for k in jobs if (j := v["jobs"].get(k)) is None or j["assigned"] and j["working"] is not True]
        return f"{', '.join(out[:3])} not back" if out else ""

    def _stopped(self, h: dict, why: str, now: float, jobs: list | None = None) -> None:
        self.log(f"turns: {short(h['to'])} stops for every other station: {h['station']}: {why}")
        self._keep(None, {"station": h["station"], "to": h["to"], "at": now, "why": why, "jobs": jobs})
