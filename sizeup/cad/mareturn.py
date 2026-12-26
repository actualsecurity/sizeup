"""Mutual aid returned (#1385): on a call the county or a page made mutual aid for us, the feed's comments ("RETURN ALL
MA COMPANIES", "MA CO'S RETURNED") or 60 Control on the call's channels saying the mutual aid companies go back in
service offer one click: "Mutual aid returned: release R40?". Never by itself.

    for us    a county report types it mutual aid; with no county type that says otherwise, the call's type is MA or a
              page's words say mutual aid; a page read as another town's fire, or a mutual aid page on an out of town
              call. Our own call that other departments came to is none of these
    offered   once per call (an auto_steps row of kind "release?"): dismissed or taken, never again
    units     ours that are on the call now and were when it was offered (never a placeholder, never one out of
              service). One the radio already freed ("Rescue 40 returning") is off the list; none left, no offer
    click     those units back in service, a person's from then on (manual_edits)
"""

from __future__ import annotations

import json
import re

from sizeup import sourcekeys
from sizeup.cad.pagematch import mutual_aid
from sizeup.cad.sources import PAGING, county_type
from sizeup.cad.store import PERSON, CadError

KIND = "release?"
_MA = r"(?:m\s?/?\s?a|mutual[\s-]+aid)"
_NOUN = r"(?:companies|co'?s|units)"
_SAID = [re.compile(p, re.I) for p in (
    rf"\breturn(?:ing|ed)?\s+(?:all\s+)?(?:of\s+)?(?:the\s+)?{_MA}\s+{_NOUN}(?![\w'])",
    rf"\b{_MA}\s+{_NOUN}(?:[\s,]+(?:are|is|have|has|been|being|now|all|you|can|may|to|and))*[\s,]+"
    r"(?:returned|returning|released|return|go(?:ing)?\s+(?:back\s+)?in[\s-]+service|go(?:ing)?\s+back|"
    r"(?:back\s+)?in[\s-]+service)\b(?!\s+to\s+(?:the\s+)?(?:scene|location|fire|call)\b)",
)]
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
_COUNT = re.compile(r"(?<![\d:])\d{1,2}\s*$")         # "2 MA companies returned": some (a time before it: not)


def said_returned(text: str) -> str:
    """The sentence (or two) saying all mutual aid companies go back, else ""."""
    text = str(text or "")
    for m in _DIVERTED.finditer(text):               # refusals in either sentence count
        start = max((e.end() for e in _END.finditer(text, 0, m.start())), default=0)
        last = _END.search(text, m.end())
        region = text[start:last.end() if last else len(text)]
        if not _NOT.search(region) and not _THEIRS.search(m["where"]):
            return " ".join(region.split())[:120]
    for sentence in re.split(r"(?<=[.;!?])\s+|\n+", text):
        if _NOT.search(sentence):
            continue
        for p in _SAID:
            m = p.search(sentence)
            if m and not _COUNT.search(sentence[:m.start()]):
                return " ".join(sentence.split())[:120]
    return ""


class MaReturn:
    def __init__(self, auto):
        self.auto, self.cad, self.store, self.clock = auto, auto.cad, auto.store, auto.clock

    def reports(self, iid: int) -> list[tuple[dict, str]]:
        return [(json.loads(r["data"] or "{}"), r["label"] or "County feed") for r in self.store.q(
            "SELECT data, label FROM source_reports WHERE incident_id = ? AND source != ? AND merged_into = '' "
            "ORDER BY rank, first_seen", (iid, PAGING))]

    def county_says(self, data: dict, label: str) -> str:
        """The report's type as ours ("" for none we know), "MA" whenever its own words or code say mutual aid."""
        if mutual_aid(f"{data.get('type') or ''} {county_type(data)}"):
            return "MA"
        return self.cad.sources.feed_type(data, label)[0]

    def for_us(self, inc: dict) -> bool:
        said = [self.county_says(d, label) for d, label in self.reports(inc["id"])]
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

    def units(self, iid: int, before: float | None = None) -> list[dict]:
        L = self.store.lists
        rows = self.store.q("SELECT a.unit_id, a.assigned_at FROM assignments a WHERE a.incident_id = ? AND "
                            "a.cleared_at IS NULL ORDER BY a.id", (iid,))
        out = []
        for r in rows:
            u = self.store.unit(r["unit_id"])
            if u["response"] == "fire" and u["board"] and not L.placeholder(u["name"]) and L.role(u["status"]) != "oos" \
                    and (before is None or r["assigned_at"] <= before):
                out.append(u)
        return out

    def _offered(self, iid: int) -> bool:
        return self.store.one("SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND kind = ?", (iid, KIND)) is not None

    def _may(self, iid: int) -> dict | None:
        inc = self.store.incident(iid)
        if inc["status"] not in ("pending", "active") or self._offered(iid) or not self.units(iid) or not self.for_us(inc):
            return None
        return inc

    def _offer(self, iid: int, source: str, who: str, said: str, at: float, ref: str) -> None:
        names = ", ".join(u["name"] for u in self.units(iid))
        self.auto._step(iid, KIND, source, f"Mutual aid returned: release {names}? ({who}: “{said}”)", at, ref=ref,
                        own_event=True, operator=f"{who} · auto")

    def on_feed(self, iid: int) -> None:
        for data, label in self.reports(iid):
            for c in data.get("comments") or []:
                said = said_returned(c[1])
                if said:
                    if self._may(iid) is not None:
                        self._offer(iid, "county", label, said, float(c[0]), "comment")
                    return

    def on_radio(self, tid: str) -> None:
        """60 Control's words: the call they were linked to, else the one whose channel carried them, else (on our own
        fire channels) the one such call open. Two or none: no offer."""
        t = self.store.one("SELECT * FROM radio_traffic WHERE id = ?", (tid,))
        if t is None or not t["dispatcher"] or sourcekeys.is_context(t):
            return
        said = said_returned(t["text"])
        if not said:
            return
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
                calls = [c for c in calls if c in on]
            elif not (t["channel"] in cfg.channels or (tg is not None and tg in cfg.talkgroups)):
                return
        calls = [c for c in calls if (inc := self.store.incident(c)) and self.for_us(inc) and self.units(c)]
        if len(calls) == 1 and self._may(calls[0]) is not None:
            self._offer(calls[0], "radio", "60 Control", said, t["start"], tid)

    def pending(self, inc: dict, steps: list[dict]) -> dict | None:
        """decorate(): the offer still to answer, with the units it would release now. Never raises."""
        s = next((x for x in steps if x["kind"] == KIND and not x["undone"]), None)
        if s is None or inc["status"] not in ("pending", "active"):
            return None
        try:
            row = self.store.one("SELECT made_at FROM auto_steps WHERE id = ?", (s["id"],))
            names = [u["name"] for u in self.units(inc["id"], row["made_at"])]
        except Exception as e:  # noqa: BLE001 - the console is shown whatever this does
            self.auto.log(f"CAD: mutual aid returned: {type(e).__name__}")
            return None
        return dict(s, units=names, text=f"Mutual aid returned: release {', '.join(names)}?") if names else None

    def answer(self, iid: int, sid: int, release: bool, operator: str = "") -> dict:
        """Under AutoDispatch's lock."""
        s = self.store.one("SELECT * FROM auto_steps WHERE id = ? AND incident_id = ? AND kind = ?", (sid, iid, KIND))
        if s is None:
            raise CadError("nothing to release on this event")
        if s["undone_at"] is not None:
            raise CadError("already answered")
        L = self.store.lists
        names = []
        if release:
            if self.store.incident(iid)["status"] not in ("pending", "active"):
                raise CadError("the call is closed")
            units = self.units(iid, s["made_at"])
            if not units:
                raise CadError("those units are off the call already")
            names = [u["name"] for u in units]
            self.auto.mark_units(iid, names, operator)
            for u in units:
                self.store.set_unit_status(u["id"], L.free_for(u["name"], u["board"]), operator,
                                           why="Mutual aid returned", by=PERSON)
        with self.store.tx() as db:
            db.execute("UPDATE auto_steps SET undone_at = ?, undone_by = ? WHERE id = ?", (self.clock(), operator, sid))
            if not release:
                self.store._event(db, iid, "auto", "Mutual aid returned: release dismissed", operator, at=self.clock())
        return {"ok": True, "step": sid, "incident_id": iid, "released": names}
