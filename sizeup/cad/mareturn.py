"""Mutual aid returned (#1385): on a call the county or a page made mutual aid for us, the feed's comments ("RETURN ALL
MA COMPANIES", "MA CO'S RETURNED") or 60 Control on the radio saying the mutual aid companies go back in service. Our
rigs still dispatched or responding are released by themselves (autorelease.py); for one on location or staging, one
click: "Mutual aid returned: release R40?".

    for us    the ruling feed's report types it mutual aid; with no county type that says otherwise, the call's type is
              MA or a page's words say mutual aid; a page read as another town's fire, or a mutual aid page on an out
              of town call. Our own call that other departments came to is none of these. Looked at again before every
              release, offer and answer: a call the county types as ours since is ours
    words     a plain order to all of them, or said of all of them, with nothing else in the sentence that places, sends
              or keeps anyone (said_returned). "Mutual aid companies are in service" is no return: they may be at work
    whose     a county comment is its own report's. 60 Control's words: the call they are linked to, or its operating
              channel's, or the call whose street they name. On our own channel with no street, for the one such call
              open: asked only. Another street named: not this call's
    units     ours on the call when it was said, not moved by a person since; never a placeholder, one out of service
              or one only assumed. One call run in two towns: only the rigs the mutual aid run alone lists
    offered   once per call (an auto_steps row of kind "release?"): dismissed or taken, never again
    click     those units back in service, a person's from then on (manual_edits)
"""

from __future__ import annotations

import json
import re
from difflib import SequenceMatcher

from sizeup import sourcekeys
from sizeup.cad.autorelease import unit_key
from sizeup.cad.grouprelease import REF
from sizeup.cad.pagematch import mutual_aid
from sizeup.cad.sources import PAGING, county_type
from sizeup.cad.store import PERSON, CadError

KIND = "release?"
_MA = r"(?:m\s?/?\s?a|mutual[\s-]+aid)"
_NOUN = r"(?:companies|co'?s|units)"
_CLOCK = r"(?:[01]?\d|2[0-3]):[0-5]\d|(?:[01]\d|2[0-3])[0-5]\d"
_WHO = r"(?:command|ic|chief|(?:(?:60|sixty)\s+)?control)"
_ALL = r"(?:all\s+)?(?:of\s+)?(?:(?:the|our|your)\s+)?"
_PRE = rf"[\s,:-]*(?:(?:{_CLOCK}|okay|ok|copy|received|roger|attention|please|and|so|to|(?:per\s+|from\s+)?{_WHO})[\s,:-]+)*"
_HOME = r"(?:\s+to\s+(?:(?:their|your|the)\s+)?(?:own\s+)?(?:quarters|stations?|headquarters|hq|service|districts?|towns?))?"
_POST = rf"(?:[\s,-]+(?:now|at\s+this\s+time|thank\s+you|thanks|(?:(?:per|by)\s+)?{_WHO}|60|sixty|{_CLOCK}))*[\s,.;!-]*"
_SAID = [re.compile(_PRE + p + _HOME + _POST, re.I) for p in (     # the whole sentence, nothing else in it
    rf"return(?:ing|ed)?\s+{_ALL}{_MA}\s+{_NOUN}(?![\w'])",
    rf"{_ALL}{_MA}\s+{_NOUN}(?:[\s,]+(?:are|is|have|has|been|being|be|now|all|you|can|may|to|and|please))*[\s,]+"
    r"(?:returned|returning|released|return|go(?:ing)?\s+(?:back\s+)?in[\s-]+service|go(?:ing)?\s+back|"
    r"back\s+in[\s-]+service)\b",
)]
# a later comment about mutual aid that is no order back: held, needed again
_TAKEN_BACK = re.compile(rf"\b{_MA}\b.*\b(?:hold|remain\w*|stay\w*|respond\w*|continue|proceed|needed|scene)\b|"
                         r"\b(?:disregard|correction)\b", re.I)
# in the other sentences: somebody stays, or it was taken back
_KEEPS = re.compile(r"\b(?:remain\w*|stay\w*|hold|holding|except|disregard|correction|stand\s?by|all\s+but|negative|"
                    r"cancel\s+that)\b", re.I)
# anywhere in the sentence: not said yet, asked, refused, or only some of them
_NOT = re.compile(r"\?|n't\b|\b(?:not|no|hold|holding|until|when|will|once|if|except|but|request\w*|need\w*|should|"
                  r"stand\s?by|negative|one|two|three|four|five|some|half|part|rest|other)\b", re.I)
# "All mutual aid companies responding to <street>, go back in service": the ones sent elsewhere turned back, the
# street between, the speech-to-text often ending a sentence there
_DIVERTED = re.compile(
    rf"\ball\s+(?:the\s+)?{_MA}\s+{_NOUN}[\s,]+(?:(?:that|who)\s+)?(?:(?:are|were)\s+)?"
    r"(?:respond(?:ing)?|en[\s-]?route|staged|staging|standing\s+by)\b(?P<where>[^.;!?,\n]{0,60}?)\s*[.,;]?\s*"
    r"(?:(?:you\s+)?(?:can|may)\s+|please\s+)?go(?:ing)?\s+back\s+in[\s-]+service\b", re.I)
# someone else named between: the "go back in service" is theirs
_THEIRS = re.compile(r"\b(?:engine|ladder|tower|rescue|truck|tanker|squad|medic|ambulance|car|chief|unit)\b", re.I)
_END = re.compile(r"[.;!?\n]")
# a street's name, without what kind of street it is or words that name no street
_PLAIN = frozenset("the to at on in of and a that this location scene fire call address area incident street st road rd "
                   "avenue ave drive dr lane ln place pl court ct boulevard blvd highway parkway route way north south east "
                   "west box alarm for your our".split())


def read(text: str) -> tuple[str, str]:
    """(the sentence or two saying all mutual aid companies go back, the place it says they were going to), else
    ("", "")."""
    text = str(text or "")
    if _KEEPS.search(text):
        return "", ""
    pre, post = re.compile(_PRE, re.I), re.compile(_POST, re.I)
    for m in _DIVERTED.finditer(text):               # refusals in either sentence count
        start = max((e.end() for e in _END.finditer(text, 0, m.start())), default=0)
        last = _END.search(text, m.end())
        region = text[start:last.end() if last else len(text)]
        if (not _NOT.search(region) and not _THEIRS.search(m["where"]) and pre.fullmatch(text[start:m.start()])
                and post.fullmatch(text[m.end():last.start() if last else len(text)])):
            return " ".join(region.split())[:120], m["where"].strip()
    for sentence in re.split(r"(?<=[.;!?])\s+|\n+", text):
        if not _NOT.search(sentence) and any(p.fullmatch(sentence.strip()) for p in _SAID):
            return " ".join(sentence.split())[:120], ""
    return "", ""


def said_returned(text: str) -> str:
    return read(text)[0]


def _names(place: str) -> list[str]:
    return [w for w in re.findall(r"[a-z]{3,}", str(place or "").lower()) if w not in _PLAIN]


def same_street(where: str, inc: dict) -> bool | None:
    """Does the place 60 Control named fit the call's (as speech-to-text writes it)? None: it named none."""
    said = _names(where)
    if not said:
        return None
    known = _names(" ".join(str(inc.get(k) or "") for k in ("address", "address_raw", "place", "place_address", "cross_street")))
    return any(a == b or (len(a) > 4 and SequenceMatcher(None, a, b).ratio() >= 0.8) for a in said for b in known)


class MaReturn:
    def __init__(self, auto):
        self.auto, self.cad, self.store, self.clock = auto, auto.cad, auto.store, auto.clock

    def reports(self, iid: int) -> list[dict]:
        """The live county reports, the ruling one first: [{source, ref, label, data, says}]."""
        out = [dict(r, data=json.loads(r["data"] or "{}"), label=r["label"] or "County feed") for r in self.store.q(
            "SELECT source, ref, data, label FROM source_reports WHERE incident_id = ? AND source != ? AND "
            "merged_into = '' ORDER BY rank, first_seen, ref", (iid, PAGING))]
        for r in out:
            r["says"] = self.county_says(r["data"], r["label"])
        return out

    def ruling(self, iid: int) -> list[dict]:
        """The reports of the feed that judges the call: the best ranked one whose type we know."""
        rows = self.reports(iid)
        src = next((r["source"] for r in rows if r["says"]), rows[0]["source"] if rows else "")
        return [r for r in rows if r["source"] == src]

    def county_says(self, data: dict, label: str) -> str:
        """The report's type as ours ("" for none we know), "MA" whenever its own words or code say mutual aid."""
        if mutual_aid(f"{data.get('type') or ''} {county_type(data)}"):
            return "MA"
        return self.cad.sources.feed_type(data, label)[0]

    def surely(self, inc: dict) -> bool:
        """Mutual aid for us with nothing saying otherwise, for what is done by itself (else: asked)."""
        says = [r["says"] for r in self.ruling(inc["id"])]
        return self.for_us(inc) and ("MA" in says or not any(says) or self.auto.full._out_of_town(inc))

    def whole(self, inc: dict) -> bool:
        """Mutual aid for us and no run of our own beside it."""
        says = [r["says"] for r in self.ruling(inc["id"])]
        return self.for_us(inc) and not ("MA" in says and any(s not in ("", "MA") for s in says))

    def _mine(self, iid: int) -> set[int] | None:
        """One call run in two towns: the rigs only its mutual aid run lists. None: every rig of ours on the call."""
        rows = self.ruling(iid)
        if "MA" not in [r["says"] for r in rows] or all(r["says"] in ("", "MA") for r in rows):
            return None
        ours = self.auto._ours()

        def listed(ma: bool) -> set[int]:
            return {ours[k]["id"] for r in rows if (r["says"] == "MA") is ma for n in r["data"].get("units") or []
                    if (k := unit_key(n)) in ours}
        return listed(True) - listed(False)

    def for_us(self, inc: dict) -> bool:
        said = [r["says"] for r in self.ruling(inc["id"])]
        if "MA" in said:
            return True
        pages = [json.loads(r["data"]) for r in self.store.q("SELECT data FROM auto_full_pages WHERE incident_id = ?",
                                                             (inc["id"],))]
        if any(p.get("other") for p in pages):
            return True
        ours = any(said)                             # the county typed it something else: its own words stand
        if not ours and inc["type"] == "MA":
            return True
        return any(p.get("mutual") for p in pages) and (not ours or self.auto.full._out_of_town(inc))

    def units(self, iid: int, at: float) -> list[dict]:
        """Ours that words said at that time are about: on the call then and since, not moved by a person after it."""
        mine, rel = self._mine(iid), self.auto.rel
        return [u for u, a in rel.on_call(iid) if (mine is None or u["id"] in mine) and rel.newer(iid, u, a, at)]

    def _offered(self, iid: int) -> bool:
        return self.store.one("SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND kind = ? AND ref NOT LIKE ?",
                              (iid, KIND, f"{REF}%")) is not None

    def _heard(self, iid: int, source: str, who: str, said: str, at: float, ref: str, sure: bool) -> None:
        """All mutual aid sent back: each time it is said, once. sure: it is this call's; else a person is asked."""
        rel, inc = self.auto.rel, self.store.incident(iid)
        if inc["status"] not in ("pending", "active") or rel.said_before(iid, ref) or not self.for_us(inc) \
                or (source == "county" and self.auto.county_never(iid)):
            return
        if sure and self.auto.tracked(iid) and self.surely(inc):
            rel.returned(iid, self.units(iid, at), source, who, said, at, whole=self.whole(inc))
        left = self.units(iid, at)
        if left and not self._offered(iid):
            self.auto._step(iid, KIND, source, f"Mutual aid returned: release {', '.join(u['name'] for u in left)}? "
                            f"({who}: “{said}”)", at, ref=ref, own_event=True, operator=f"{who} · auto")
        rel.note_said(iid, ref, at)

    def on_feed(self, iid: int) -> None:
        rows = self.reports(iid)
        if any(r["says"] == "MA" for r in self.ruling(iid)):     # its own run's comments only
            rows = [r for r in rows if r["says"] == "MA"]
        for r in rows:
            comments = [(float(c[0]), str(c[1])) for c in r["data"].get("comments") or []]
            for at, text in sorted(comments):
                said = said_returned(text)
                if said and not any(t >= at and _TAKEN_BACK.search(x) and not said_returned(x) for t, x in comments):
                    self._heard(iid, "county", r["label"], said, at, f"{r['source']}:{at}", True)

    def on_radio(self, tid: str) -> None:
        """60 Control's words: the call they were linked to, else the one whose channel carried them, else (on our own
        fire channels) the one such call open. Two or none: nothing. Sure when linked, on its channel or its street
        named; a street that isn't its: nothing on our own channel, asked on its own."""
        t = self.store.one("SELECT * FROM radio_traffic WHERE id = ?", (tid,))
        if t is None or not t["dispatcher"] or t["voice"] or sourcekeys.is_context(t):
            return
        said, where = read(t["text"])
        if not said:
            return
        sure = True
        calls = [r["id"] for r in self.store.q("SELECT id FROM incidents WHERE status IN ('pending', 'active') AND "
                                               "created_at <= ?", (t["start"],))]
        linked = {r["incident_id"] for r in self.store.q("SELECT incident_id FROM radio_links WHERE traffic_id = ?", (tid,))}
        if linked:
            calls = [c for c in calls if c in linked]
        else:
            tg = t["talkgroup"]
            on = {i for i, chans in self.cad.opchan.of(calls).items() if any(c["tg"] == tg for c in chans)}
            cfg = self.cad.hints.cfg
            if on:
                calls, sure = [c for c in calls if c in on], len(on) == 1
            elif t["channel"] in cfg.channels or (tg is not None and tg in cfg.talkgroups):
                sure = False
            else:
                return
        incs = [inc for c in calls if self.for_us(inc := self.store.incident(c)) and self.units(c, t["start"])]
        if len(incs) > 1:                                # the one whose street it names
            incs = [i for i in incs if same_street(where, i)]
        if len(incs) != 1:
            return
        street = same_street(where, incs[0])
        if street is False and not sure:
            return                                       # another call's
        self._heard(incs[0]["id"], "radio", "60 Control", said, t["start"], tid, street if street is not None else sure)

    def pending(self, inc: dict, steps: list[dict]) -> dict | None:
        """decorate(): the offer still to answer, with the units it would release now (this one, else a group
        release's: grouprelease.py). Never raises."""
        asked = [x for x in steps if x["kind"] == KIND and not x["undone"]]
        if not asked or inc["status"] not in ("pending", "active"):
            return None
        try:
            group = {r["id"] for r in self.store.q("SELECT id FROM auto_steps WHERE incident_id = ? AND kind = ? AND ref "
                                                   "LIKE ?", (inc["id"], KIND, f"{REF}%"))}
            s = next((x for x in asked if x["id"] not in group), None)
            got = self._offer(inc, s) if s else None
            return got or next((g for x in asked if x["id"] in group and (g := self.auto.group.pending(inc, x))), None)
        except Exception as e:  # noqa: BLE001 - the console is shown whatever this does
            self.auto.log(f"CAD: mutual aid returned: {type(e).__name__}")
            return None

    def _offer(self, inc: dict, s: dict) -> dict | None:
        now = self.store.incident(inc["id"])             # (as stored: our own call since, nothing to release)
        names = [u["name"] for u in self.units(inc["id"], s["at"])] if self.for_us(now) else []
        return dict(s, units=names, text=f"Mutual aid returned: release {', '.join(names)}?") if names else None

    def answer(self, iid: int, sid: int, release: bool, operator: str = "") -> dict:
        """Under AutoDispatch's lock. release: true or false; anything else is no answer."""
        if not isinstance(release, bool):
            raise CadError("release: true or false")
        s = self.store.one("SELECT * FROM auto_steps WHERE id = ? AND incident_id = ? AND kind = ?", (sid, iid, KIND))
        if s is None:
            raise CadError("nothing to release on this event")
        if s["undone_at"] is not None:
            raise CadError("already answered")
        if s["ref"].startswith(REF):
            return self.auto.group.answer(iid, s, release, operator)
        L = self.store.lists
        names = []
        if release:
            inc = self.store.incident(iid)
            if inc["status"] not in ("pending", "active"):
                raise CadError("the call is closed")
            if not self.for_us(inc):
                raise CadError("not a mutual aid call any more: set the units' status")
            units = self.units(iid, s["at"])
            if not units:
                raise CadError("those units are off the call already")
            names = [u["name"] for u in units]
            self.auto.mark_units(iid, names, operator)
            for u in units:
                self.store.set_unit_status(u["id"], L.free_for(u["name"], u["board"]), operator,
                                           why="Mutual aid returned", by=PERSON, release=True)
        with self.store.tx() as db:
            db.execute("UPDATE auto_steps SET undone_at = ?, undone_by = ? WHERE id = ?", (self.clock(), operator, sid))
            if not release:
                self.store._event(db, iid, "auto", "Mutual aid returned: release dismissed", operator, at=self.clock())
        return {"ok": True, "step": sid, "incident_id": iid, "released": names}
