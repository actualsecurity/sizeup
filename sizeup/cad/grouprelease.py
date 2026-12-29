"""A group release with no unit named (#1613): "all other units back in service", "the remaining units are going to
service". Our units still on their way come off that call. A unit wrongly taken off is worse than one left on.

    words    group_words: "remaining / other units", "all others", "everybody else", "the rest of the units" and going
             back, returning, in service, available or 10-8. "All (the) units" only beside words that somebody waits or
             handles it ("We're going to wait here. You can have all the units go back in service"). Every other clause
             of the transmission only names, closes, reports no readings, or says who stays. Anything else (a question,
             "stand by", "not yet", "can / should", "once ... is on scene"): nothing
    who      60 Control's own line; or one of our units says it and 60 Control, within CONFIRM_S, repeats it or
             acknowledges that unit by name. A unit's word alone: nothing
    call     the call whose operating channel carried it; on our own channels the one open call with units of ours,
             narrowed by the units named, the speaker or the radio log's link. Two that may be meant: asked on each
    takes    units of ours dispatched or responding, assumed ones too; never one on location or staging, the speaker
             (whoever 60 Control then says is staying), any unit named in the words or around them, one a person moved
             since or just before, one put back after such a release, one that said it is responding or on
             location since. Another department's units outside our lists: untouched, as by any radio release
    asked    "All other units back: release E61, E62?" (the "release?" step of mareturn.py) instead, when not sure: two
             calls, not the call's own channel, a call of ours closed a moment ago, nobody known to be staying, the
             words came from a radio nobody knows, or a line just before keeps or needs someone and names nobody
    back on  a unit that says responding or on location after it goes back on; so does the speaker, when its own words
             are read after 60 Control's

Only in 60 Control mode, on a tracked call: each unit its own step with its undo, as every other release
(autorelease.py).
"""

from __future__ import annotations

import json
import re

from sizeup import sourcekeys, stt_correct
from sizeup.cad.statushints import URGENT
from sizeup.cad.store import PERSON, CadError

CONFIRM_S = 60.0                 # 60 Control confirms a unit's words within this
RECENT_S = 600.0                 # a call closed this recently may still be the one spoken of
ASK_AGAIN_S = 120.0              # the same words repeated: one question
PERSON_S = 60.0                  # a person's change to a unit this long before the words: it stays
REF = "group:"
TEXT_MAX = 240
_CLOCK = r"(?:(?:[01]?\d|2[0-3]):[0-5]\d|(?:[01]\d|2[0-3])[0-5]\d)(?!\d)"
# (@: a unit of ours, put there for its name)
_FILL = (r"(?:(?:command|chief|@)\s+(?:says|advises|advised|is\s+advising|states)(?:\s+that)?|okay|ok|copy|copies|"
         r"copied|received|roger|10-4|ten-four|affirmative|attention|please|and|so|also|thank\s+you|thanks|command|chief|"
         r"ic|(?:(?:60|sixty)\s+)?control|sixty|60|to|from|per|@|now|at\s+this\s+time|you\s+can|you\s+may|"
         rf"{_CLOCK})(?![\w'])")
_FILLS = re.compile(rf"(?:{_FILL}[\s-]*)*+", re.I)
# who stays: the speaker, a unit of ours or command handling it; or anybody said to wait
_HANDLES = (r"(?:@(?:\s+(?:and\s+)?@)*+|we|command)\s*(?:(?:'ll|will|can|is|are|'s|'re)\s+)?(?:handl(?:e|es|ing)|"
            r"hold(?:s|ing)?|has\s+it|have\s+it|got\s+it|on\s+(?:the\s+)?(?:scene|location))"
            r"(?:\s+(?:this|it|from\s+here|here|(?:the\s+)?(?:call|job)|(?:on\s+)?(?:the\s+)?(?:scene|location)))?")
_NOT_WHO = (r"(?:all|units?|companies|everybody|everyone|you|not|no|don't|can't|won't|can|should|once|when|if|until|"
            r"after|unless|before)(?![\w'])")
_WAITS = (rf"(?:(?!{_NOT_WHO})[\w'@-]+\s+){{1,4}}?(?:wait(?:s|ing)?|stay(?:s|ing)?|remain(?:s|ing)?)"
          r"(?:\s+(?!(?:units?|service|quarters|back|return\w*|released|all)(?![\w']))[\w'&.-]+){0,6}")
_STAY = re.compile(rf"(?:{_FILL}\s+)*?(?:{_HANDLES}|{_WAITS})(?:\s+{_FILL})*+", re.I)
_REPORT = re.compile(rf"(?:{_FILL}\s+)*?(?:(?:we|there)\s+(?:have|are|'ve\s+got|got)\s+)?(?:no|negative)\s+readings"
                     rf"(?:\s+(?:in|at)\s+(?:the\s+)?\w+)?(?:\s+{_FILL})*+", re.I)
_UNITS = r"(?:units|companies|apparatus)"
_OTHER = (rf"(?:(?:all\s+(?:of\s+)?)?(?:the\s+|your\s+)?(?:remaining|other)\s+{_UNITS}|all\s+others|every(?:one|body)\s+else|"
          rf"(?:all\s+(?:of\s+)?)?(?:the\s+)?rest\s+of\s+(?:the\s+)?{_UNITS})")
_ALL = rf"all\s+(?:of\s+)?(?:the\s+)?{_UNITS}"       # only where somebody is said to stay
_LINK = r"(?:[\s,]+(?:are|is|can|may|all|now|please|you|also|just|be|to\s+be))*[\s,]+"
_SERVICE = r"[\s-]+(?:service|quarters)"
_ACT = (rf"(?:(?:go(?:ing)?|head(?:ing)?)\s+back(?:\s+(?:in|into|to){_SERVICE})?|"
        rf"(?:go(?:ing)?|head(?:ing)?)\s+(?:in|into|to){_SERVICE}|(?:get|be)\s+back\s+(?:in|into|to){_SERVICE}|"
        rf"(?:return(?:ing|ed)?|released)(?:\s+(?:to|in){_SERVICE})?|(?:back\s+)?in{_SERVICE}|"
        r"(?:10|ten)[\s-]?(?:8|eight))")


def _core(subj: str) -> re.Pattern:
    subj = rf"{subj}(?![\w'])"
    return re.compile(rf"(?<![\w'@])(?:(?:return|release)\s+{subj}(?:[\s,]+{_ACT})?|"
                      rf"you\s+(?:can|may)\s+(?:have|send)\s+{subj}{_LINK}{_ACT}|"
                      rf"{subj}{_LINK}{_ACT})(?![\w'])", re.I)


_GROUP, _GROUP_ALL = _core(_OTHER), _core(rf"(?:{_OTHER}|{_ALL})")
_CLAUSE = re.compile(r"[.;!,:](?!\d)")
# words that say somebody stays (a unit merely "on scene" does not make "all units" mean the others)
_SAYS_STAYS = re.compile(r"(?<![\w'])(?:wait\w*|stay\w*|remain\w*|handl\w+|hold\w*|has\s+it|have\s+it|got\s+it)(?![\w'])", re.I)
# run straight into the release with these, the release is what is held
_HELD = re.compile(r"(?<![\w'])(?:wait\w*|stay\w*|remain\w*|hold\w*)(?![\w'])", re.I)
_ACK = re.compile(r"(?<![\w'])(?:copy|copies|copied|received|roger|10-4|ten-four|affirmative)(?![\w'])", re.I)
# said around it: somebody is kept or needed, or it is put off or taken back
_KEEPS = re.compile(r"\?|(?<![\w'])(?:remain(?!ing\s+(?:units|companies|apparatus))\w*|stay\w*|hold\w*|need\w*|keep\w*|"
                    r"wait\w*|stand(?:ing)?[\s-]?by|except|disregard|correction|negative(?!\s+readings)|not\s+yet)(?![\w'])",
                    re.I)


def _masked(text: str, named) -> str:
    """The text with each unit of ours named as "@"."""
    out, last = [], 0
    for a, b, _ in named:
        out += [text[last:a], "@"]
        last = b
    return "".join([*out, text[last:]])


def _clauses(masked: str) -> list[str]:
    return [c.strip(" -") for c in _CLAUSE.split(masked) if c.strip(" -")]


def group_words(text: str, phrases, staying: bool = False) -> str:
    """The words sending every other unit back, else "" (phrases: statushints.Phrases, for our units' names).
    staying: somebody was said to stay just before, so "all units" means the others."""
    text = " ".join(str(text or "").split())
    if not text or len(text) > TEXT_MAX or "?" in text or URGENT.search(text):
        return ""
    masked = _masked(text, phrases.named(text))
    staying = staying or any(_STAY.fullmatch(c) and _SAYS_STAYS.search(c) for c in _clauses(masked))
    m = (_GROUP_ALL if staying else _GROUP).search(masked)
    if m is None:
        return ""
    head = _CLAUSE.split(masked[:m.start()])
    if _HELD.search(head[-1]):                           # "we're holding all other units in service"
        return ""
    for c in [c.strip(" -") for c in head] + _clauses(masked[m.end():]):
        if c and not (_FILLS.fullmatch(c) or _STAY.fullmatch(c) or _REPORT.fullmatch(c)):
            return ""
    # the sentence it is in, as heard
    core = (_GROUP_ALL if staying else _GROUP).search(text)
    a = max((e.end() for e in re.finditer(r"[.;!](?!\d)", text[:core.start()])), default=0) if core else 0
    b = re.compile(r"[.;!](?!\d)").search(text, core.end()) if core else None
    return text[a:b.end() if b else len(text)].strip()[:120]


class GroupRelease:
    def __init__(self, auto):
        self.auto, self.cad, self.store, self.clock = auto, auto.cad, auto.store, auto.clock
        with self.store.lock:
            self.store.db.executescript("""
CREATE TABLE IF NOT EXISTS auto_group (        -- each time the words were acted on or asked about, once per call
  incident_id INTEGER NOT NULL,
  ref TEXT NOT NULL,                             -- group:<the transmission of 60 Control's>
  keep TEXT NOT NULL DEFAULT '[]',               -- unit codes it never takes off (joined by ref: calls get folded)
  at REAL NOT NULL,                              -- when it was said
  PRIMARY KEY (incident_id, ref)
);
""")

    # -- heard ---------------------------------------------------------------------------------------------------------

    def _text(self, t: dict) -> str:
        return stt_correct.shown_text(t)

    def _words(self, t: dict, staying: bool = False) -> str:
        return group_words(self._text(t), self.cad.hints.phrases, staying)

    def _named(self, t: dict) -> set[str]:
        return {c for _, _, c in self.cad.hints.phrases.named(self._text(t))}

    @staticmethod
    def _rigs(t: dict) -> list[str]:
        return [r.strip() for r in (t["rig"] or "").split(",") if r.strip()]

    def _speaker(self, t: dict) -> str:
        """The unit of ours talking: its radio, else the one that says it is calling."""
        P, rigs = self.cad.hints.phrases, self._rigs(t)
        if rigs:
            return rigs[0] if len(rigs) == 1 and rigs[0] in P.codes else ""
        return P.caller(self._text(t))

    def _around(self, t: dict, lo: float, hi: float) -> list[dict]:
        """The other transmissions on its channel then."""
        col = "talkgroup" if t["talkgroup"] is not None else "channel"
        return [r for r in self.store.q(f"SELECT * FROM radio_traffic WHERE {col} = ? AND start >= ? AND start <= ? AND id "
                                        "!= ? ORDER BY start", (t[col], lo, hi, t["id"]))
                if not r["voice"] and not sourcekeys.is_context(r) and (r["text"] or "").strip()]

    def on_radio(self, tid: str) -> None:
        """A transcript, in 60 Control mode, under AutoDispatch's lock."""
        hints = self.cad.hints
        hints._refresh()
        t = self.store.one("SELECT * FROM radio_traffic WHERE id = ?", (tid,))
        if not hints.cfg.enabled or t is None or t["voice"] or sourcekeys.is_context(t) or not (t["text"] or "").strip() \
                or self.clock() - t["start"] >= hints.cfg.expire_s:
            return
        if t["dispatcher"]:
            self._control(t)
            return
        self._back_on(t)
        if self._words(t):                                # read after 60 Control's confirmation of it
            for r in self._around(t, t["start"], t["start"] + CONFIRM_S):
                if r["dispatcher"]:
                    self._control(r)

    def _control(self, t: dict) -> None:
        """60 Control's words: its own group release, or its confirmation of a unit's."""
        P = self.cad.hints.phrases
        text = self._text(t)
        earlier = self._around(t, t["start"] - CONFIRM_S, t["start"])
        units = [r for r in earlier if not r["dispatcher"] and self._words(r)]
        speakers = {who for r in units if (who := self._speaker(r))}
        said = self._words(t, staying=bool(units))
        keep = self._named(t) | speakers
        for r in units:
            keep |= self._named(r)
        if not said:
            if not _ACK.search(text) or not all(_FILLS.fullmatch(c) for c in _clauses(_masked(text, P.named(text)))):
                return
            r = next((r for r in reversed(units) if self._speaker(r) in self._named(t) - {""}), None)
            if r is None:
                return
            since = [x for x in earlier if x["start"] > r["start"]]
            if any(_KEEPS.search(self._text(x)) or (not x["dispatcher"] and self._speaker(x) == self._speaker(r))
                   for x in since):
                return                                   # taken back, put off, or the unit has said more since
            said = self._words(r)
        # said by a radio nobody knows: it may be one of ours still shown on its way, and nothing keeps it
        doubt = any(not self._speaker(r) and len(self._rigs(r)) != 1 for r in units)
        for r in earlier:
            x = self._text(r)
            if r not in units and _KEEPS.search(x) and not self._words(r):
                names = self._named(r)
                keep |= names
                doubt = doubt or not names
        # another department's radio said it: it is the one staying
        theirs = any(not self._speaker(r) and len(self._rigs(r)) == 1 for r in units)
        self._apply(t, said, keep, speakers, doubt, theirs)

    # -- which call, which units ---------------------------------------------------------------------------------------

    def _units(self, iid: int) -> list[tuple[dict, dict]]:
        """Our rigs on the call now, assumed ones too: never a placeholder or one out of service."""
        L, out = self.store.lists, []
        for a in self.store.q("SELECT * FROM assignments WHERE incident_id = ? AND cleared_at IS NULL ORDER BY id", (iid,)):
            u = self.store.unit(a["unit_id"])
            if u["response"] == "fire" and u["board"] and not L.placeholder(u["name"]) and L.role(u["status"]) != "oos":
                out.append((u, a))
        return out

    def _calls(self, t: dict, names: set[str]) -> tuple[list[int], bool]:
        """(the calls the words may be about, sure it is that one)."""
        opchan, cfg = self.cad.opchan, self.cad.hints.cfg
        at, tg = t["start"], t["talkgroup"]
        live = [r["id"] for r in self.store.q("SELECT id FROM incidents WHERE status IN ('pending', 'active') AND "
                                              "created_at <= ? ORDER BY id", (at,))]
        here = [i for i in opchan.on_at(opchan.windows(at, at, int(tg)), int(tg), at) if i in live] if tg is not None else []
        if not here and not (t["channel"] in cfg.channels or (tg is not None and tg in cfg.talkgroups)):
            return [], False
        on = {i: {u["name"] for u, _ in self._units(i)} for i in live}
        calls = here or [i for i in live if on[i]]
        linked = {r["incident_id"] for r in self.store.q("SELECT incident_id FROM radio_links WHERE traffic_id = ?",
                                                         (t["id"],))}
        if linked:
            calls = [i for i in calls if i in linked]        # on another call only: not these
        narrowed = [i for i in calls if on[i] & names]
        if not narrowed and any(on[i] & names for i in live):
            return [], False                                 # said by, or of, units of another call
        calls = narrowed or calls
        if len(calls) != 1:
            return calls, False
        iid = calls[0]
        if here:
            return calls, True
        moved = any(c["tg"] not in cfg.talkgroups for c in opchan.of([iid])[iid])
        recent = self.store.one("SELECT 1 AS x FROM incidents i WHERE i.status = 'closed' AND i.closed_at >= ? AND i.id != ? "
                                "AND EXISTS (SELECT 1 FROM assignments a WHERE a.incident_id = i.id)", (at - RECENT_S, iid))
        return calls, bool(narrowed or linked) or (not moved and recent is None)

    def _said_since(self, t: dict) -> set[str]:
        """The units that said they are responding or on location after it."""
        out = {r["unit"] for r in self.store.q("SELECT unit FROM status_hints WHERE intent IN ('enroute', 'onscene') AND "
                                               "heard_at > ? AND outcome != 'dismissed'", (t["start"],))}
        hints = self.cad.hints
        for r in self.store.q("SELECT * FROM radio_traffic WHERE start > ? AND start <= ? AND voice = 0 AND text != ''",
                              (t["start"], t["start"] + RECENT_S)):
            if not sourcekeys.is_context(r):
                out |= {u for u, (f, _) in hints._read(r, hints.fine_ok, hints.going_ok).items()
                        if f.intent in ("enroute", "onscene")}
        return out

    def releasable(self, iid: int, t: dict, keep: set[str]) -> list[tuple[dict, dict]]:
        L, rel = self.store.lists, self.auto.rel
        staging, since = self.auto._code("staging"), self._said_since(t)
        back = {r["unit"] for r in self.store.q("SELECT s.unit FROM auto_steps s JOIN auto_group g ON g.ref = s.ref "
                                                "WHERE s.incident_id = ? AND s.kind = 'status' AND s.undone_at IS NOT NULL",
                                                (iid,))}             # put back since: stays
        out = []
        for u, a in self._units(iid):
            marked = self.auto._marked_at(iid, f"unit:{u['name']}")
            if marked is not None and marked >= t["start"] - PERSON_S:
                continue                                     # a person's change just before: their word
            if u["name"] in keep | since | back or a["onscene_at"] is not None or u["status"] == staging \
                    or L.role(u["status"]) not in ("dispatched", "enroute") or not rel.newer(iid, u, a, t["start"]):
                continue
            if (a["enroute_at"] or 0.0) > t["start"]:
                continue                                     # signed on after it was said
            out.append((u, a))
        return out

    def _apply(self, t: dict, said: str, keep: set[str], speakers: set[str], doubt: bool, theirs: bool) -> None:
        calls, sure = self._calls(t, self._named(t) | speakers)
        ref, L = f"{REF}{t['id']}", self.store.lists
        staging = self.auto._code("staging")
        for iid in calls:
            if not self.auto.tracked(iid) or self.store.one("SELECT 1 AS x FROM auto_group WHERE incident_id = ? AND "
                                                            "ref = ?", (iid, ref)):
                continue
            go = self.releasable(iid, t, keep)
            if not go:
                continue
            off = {u["id"] for u, _ in go}
            # "all other units": somebody is staying. Nobody known to be: asked
            stays = theirs or any(u["id"] not in off and (u["name"] in keep or u["status"] == staging
                                                          or u["status"] == L.command_status
                                                          or L.role(u["status"]) == "onscene")
                                  for u, _ in self._units(iid))
            if sure and stays and not doubt:
                self._mark(iid, ref, keep, t["start"])
                self._release(iid, t, said, go, ref)
            elif not self.store.one("SELECT 1 AS x FROM auto_group g JOIN auto_steps s ON s.incident_id = g.incident_id AND "
                                    "s.ref = g.ref AND s.kind = 'release?' WHERE g.incident_id = ? AND g.at > ?",
                                    (iid, t["start"] - ASK_AGAIN_S)):
                self._mark(iid, ref, keep, t["start"])
                names = ", ".join(u["name"] for u, _ in go)
                self.auto._step(iid, "release?", "radio", f"All other units back: release {names}? (60 Control: “{said}”)",
                                t["start"], ref=ref, own_event=True, operator="60 Control · auto")

    def _mark(self, iid: int, ref: str, keep: set[str], at: float) -> None:
        with self.store.tx() as db:
            db.execute("INSERT OR IGNORE INTO auto_group (incident_id, ref, keep, at) VALUES (?, ?, ?, ?)",
                       (iid, ref, json.dumps(sorted(keep)), at))

    def _release(self, iid: int, t: dict, said: str, go: list, ref: str) -> None:
        L, rel, op, at = self.store.lists, self.auto.rel, "60 Control · auto", t["start"]
        why = f"All other units back (60 Control {_hm(at)}: “{said}”)"
        names = []
        for u, a in go:
            if not self.store.is_assumed(iid, u["id"]):
                if rel._free(iid, u, a, at, "radio", op, why, f"“{said}”", ref):
                    names.append(u["name"])
            elif self.store.full_off(iid, u["id"], op, why, ""):
                now = self.store.unit(u["id"])["status"]
                self.auto._step(iid, "status", "radio", f"{u['name']} {L.status_phrase(now, u['name'], u['board'])}: "
                                f"“{said}”", at, unit=u, prev=u["status"], status=now, ref=ref, event_kind="status")
                names.append(u["name"])
        if names:
            with self.store.tx() as db:
                self.store._event(db, iid, "auto", f"{why}: {', '.join(names)} released", op, at=self.clock())
            rel._after(iid)

    # -- back on --------------------------------------------------------------------------------------------------------

    def _back_on(self, t: dict) -> None:
        """A unit these words took off says it is responding or on location since, or turns out to have said them."""
        hints = self.cad.hints
        heard = {u: f.intent for u, (f, _) in hints._read(t, hints.fine_ok, hints.going_ok).items()
                 if f.intent in ("enroute", "onscene")}
        speaker = self._speaker(t) if self._words(t) else ""
        for code in {*heard, speaker} - {""}:
            s = self.store.one("SELECT s.*, g.at AS said_at FROM auto_steps s JOIN auto_group g ON g.ref = s.ref "
                               "JOIN incidents i ON i.id = s.incident_id AND i.status IN "
                               "('pending', 'active') WHERE s.unit = ? AND s.kind = 'status' AND s.undone_at IS NULL "
                               "ORDER BY s.id DESC LIMIT 1", (code,))
            if s is None:
                continue
            after = code in heard and t["start"] > s["said_at"]
            if not after and not (code == speaker and s["said_at"] - CONFIRM_S <= t["start"] <= s["said_at"]):
                continue
            iid = s["incident_id"]
            if after and any(c != iid for c in self.auto._just_opened()):
                continue                                 # may be going to that one: a person's
            try:
                self.auto.undo(iid, s["id"], "Radio · auto", mark=False)
                if after:
                    status = hints.status_for(heard[code])
                    if self.auto._rank(status) > self.auto._rank(self.store.unit(s["unit_id"])["status"]):
                        self.store.set_unit_status(s["unit_id"], status, "Radio · auto", by="radio",
                                                   why=f"Status from radio (heard {_hm(t['start'])})")
            except CadError:
                continue                                 # on another call, or out of service, since
            self.auto._after_back(iid)

    # -- asked ----------------------------------------------------------------------------------------------------------

    def _asked(self, iid: int, sid: int) -> tuple[dict, set[str]] | None:
        """A question's transmission and the units it never takes off."""
        s = self.store.one("SELECT s.ref, g.keep, g.at FROM auto_steps s JOIN auto_group g ON g.ref = s.ref "
                           "WHERE s.id = ? AND s.incident_id = ?", (sid, iid))
        if s is None:
            return None
        t = self.store.one("SELECT * FROM radio_traffic WHERE id = ?", (s["ref"].removeprefix(REF),))
        return t or {"id": "", "start": s["at"]}, set(json.loads(s["keep"]))     # (gone from the log since)

    def pending(self, inc: dict, step: dict) -> dict | None:
        """The question still to answer, with the units it would release now. None: nothing to release."""
        got = self._asked(inc["id"], step["id"])
        if got is None:
            return None
        self.cad.hints._refresh()
        names = [u["name"] for u, _ in self.releasable(inc["id"], *got)]
        return dict(step, units=names, text=f"All other units back: release {', '.join(names)}?") if names else None

    def answer(self, iid: int, s: dict, release: bool, operator: str = "") -> dict:
        """Under AutoDispatch's lock. Released: the same words' question on another call is answered with it."""
        L, names = self.store.lists, []
        if release:
            if self.store.incident(iid)["status"] not in ("pending", "active"):
                raise CadError("the call is closed")
            got = self._asked(iid, s["id"])
            self.cad.hints._refresh()
            units = self.releasable(iid, *got) if got else []
            if not units:
                raise CadError("those units are off the call already")
            names = [u["name"] for u, _ in units]
            self.auto.mark_units(iid, names, operator)
            for u, _ in units:
                self.store.set_unit_status(u["id"], L.free_for(u["name"], u["board"]), operator,
                                           why="All other units back", by=PERSON)
        with self.store.tx() as db:
            db.execute("UPDATE auto_steps SET undone_at = ?, undone_by = ? WHERE id = ? OR (? AND kind = 'release?' AND "
                       "ref = ? AND undone_at IS NULL)", (self.clock(), operator, s["id"], release, s["ref"]))
            if not release:
                self.store._event(db, iid, "auto", "All other units back: release dismissed", operator, at=self.clock())
        return {"ok": True, "step": s["id"], "incident_id": iid, "released": names}


def _hm(t: float) -> str:
    from sizeup.cad.automode import _hm
    return _hm(t)
