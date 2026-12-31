"""A notice that stays up: what its comments say is out and until when (sizeup/cad/noticeread.py), applied.

    scan(iid)    a notice's comments read again (Notif.scan calls it: every comment, note and edit). The end time goes
                 to the incident's Until, with one timeline line; an Until a person set or took off stands.
                 A notice is never a call: nothing here touches anything that is not a notice.
    up           while it is out (its Until ahead, or no end given) it stays open though the county closed it
                 (automode, stays), says what it is about (notice_info) and is on every open event at its building
                 (place_notices, by the building key: addrkey, ownbuildings). A street or a crossing has no building key
                 and is tied to nothing; nor is coverage, which is about the department.
    sweep()      (with Cad.expire_until) closes one that "back online" ended, and takes off the queue one nobody
                 accepted that is over and closed in the feed.
    answer()     "Still offline?", asked ASK_AFTER_S after one with no end time: close it or keep it.

The rows (notice_reads) are what was last read, so a replay or a restart writes nothing."""
from __future__ import annotations

import json
import re
import threading
from dataclasses import replace
from datetime import datetime

from sizeup.cad import noticeread, streetnotices
from sizeup.cad.lists import DEFAULT_NOTIF_KINDS
from sizeup.cad.store import OPEN, TZ, CadError
from sizeup.fence import FencedWrite
from sizeup.logerr import kind as errkind

ASK_AFTER_S = 12 * 3600.0
ASK_AGAIN_S = 24 * 3600.0                # after "Keep"
AUTO = "Notice · auto"
OFFLINE_KINDS = ("ALARM-OFF", "ALARM-TEST", "SPRINKLER")   # what "back online" is said of
# the kind the reader's words name (noticeread.py): its name and choices are the list's
SAID_KINDS = {"Alarm offline": "ALARM-OFF", "System offline": "ALARM-OFF", "Offline": "ALARM-OFF",
              "Alarm on test": "ALARM-TEST", "System on test": "ALARM-TEST", "On test": "ALARM-TEST",
              "Sprinkler offline": "SPRINKLER", "Sprinkler on test": "SPRINKLER", "Hydrants OOS": "HYD-OOS",
              "Road closure": "ROAD", "Water main": "WATER-MAIN", "Gas / utility work": "UTILITY",
              "Drill / training": "TRAINING", "Coverage": "COVERAGE"}
BUILT_IN = {k["code"]: k["name"] for k in DEFAULT_NOTIF_KINDS}
# the county's categories and the general type: never a title unless Settings gave them a choice
BARE = ("NOTIF", "NOTIF-PD", "FIRE", "CAD", "DRILL", "POLICE", "WATER")
OFFLINE_NAME = re.compile(r"^(?:(?:Alarm|System|Sprinkler) (?:offline|on test)|Offline|On test)$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS notice_held (     -- the feed's close left it up (hold)
  incident_id INTEGER PRIMARY KEY,
  after_event INTEGER NOT NULL            -- the last timeline entry then: a reopen after it is a person's say
);
CREATE TABLE IF NOT EXISTS notice_waits (    -- queued while PCFD dispatched: only a person takes it off the queue
  incident_id INTEGER PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS notice_reads (
  incident_id INTEGER PRIMARY KEY,
  what TEXT NOT NULL DEFAULT '',          -- "Alarm offline" ('' : only an end was read)
  code TEXT NOT NULL DEFAULT '',          -- the listed kind the words name, '' none
  tied INTEGER NOT NULL DEFAULT 1,        -- 0: about the department (coverage), not the building
  until REAL,                             -- as read
  open_ended INTEGER NOT NULL DEFAULT 0,  -- as read: out, no end time given
  ended INTEGER NOT NULL DEFAULT 0,
  since REAL,                             -- first said to be out
  said REAL,                              -- the comment that last changed the end
  set_until REAL,                         -- the Until written on the incident from here (another one is a person's)
  kept_by TEXT NOT NULL DEFAULT '',       -- "Still offline?" answered: keep
  kept_at REAL,                           -- when "Keep" was last answered
  closing INTEGER NOT NULL DEFAULT 0,     -- ended while up: sweep() closes it
  told REAL,                              -- another notice said it was over: when (its own comments don't undo it)
  reopened REAL,                          -- a person reopened it: nothing said before then ends it
  by_county INTEGER NOT NULL DEFAULT 0,   -- set_until is from the feed's comments (not a person's words)
  end_county INTEGER NOT NULL DEFAULT 0   -- ... and so is the end
);
"""


def day_time(at: float, now: float) -> str:
    """An end as a title says it: "08:00" on its day, "Mon 08:00" within the week, "01/04 08:00" further off."""
    d, today = datetime.fromtimestamp(at, TZ), datetime.fromtimestamp(now, TZ).date()
    days = (d.date() - today).days
    return d.strftime("%H:%M" if days == 0 else "%a %H:%M" if 0 < days < 7 else "%m/%d %H:%M")


def _offline(r: dict) -> bool:
    return r["code"] in OFFLINE_KINDS or bool(OFFLINE_NAME.match(r["what"]))


def _sprinkler(r: dict) -> bool:
    return r["code"] == "SPRINKLER" or r["what"].startswith("Sprinkler")


def _end(x: dict) -> float:
    return 0.0 if x["until_at"] is None else x["until_at"]     # of two that say the same: a given time over none


def _still(r: dict) -> str:
    return "Still offline" if _offline(r) else "Still on"


class Notices:
    """One per Cad (sizeup/cad/service.py)."""

    def __init__(self, cad):
        self.cad, self.store = cad, cad.store
        self._lock = threading.Lock()
        self._said_up = None              # the notices up and their titles at the last look (_turn)
        self._route_failed = False        # sweep(): the routes' look failed, and said so
        with self.store.lock:
            if self.store.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'incidents'").fetchone():
                self.store.db.executescript(SCHEMA)
        self.store.clock_keeps = self.county_time          # (Store.expire_until)

    # -- reading -----------------------------------------------------------------------------------------------------

    def texts(self, inc: dict) -> list[tuple[float, str, str]]:
        """(when, the words, where from) of each comment a feed sent and each note; a typed notice's remarks."""
        out = [(inc["created_at"], inc["remarks"], "the remarks")] if inc["source"] == "manual" else []
        for e in self.store.q("SELECT at, kind, text FROM events WHERE incident_id = ? AND kind IN ('feed', 'note') "
                              "ORDER BY at, id", (inc["id"],)):
            if e["kind"] == "note":
                out.append((e["at"], e["text"], "a note"))
            elif " comment: " in e["text"]:
                label, words = e["text"].split(" comment: ", 1)
                out.append((e["at"], words, f"{label} comment"))
        return out

    def scan(self, iid: int) -> None:
        """Never raises (a feed report, a note)."""
        try:
            self._scan(iid)
        except FencedWrite:
            raise
        except Exception as e:  # noqa: BLE001 - never the caller's write
            self.cad.log(f"CAD: notice comments: {errkind(e)}")

    def _scan(self, iid: int) -> None:
        inc = self.store.incident(iid)
        if inc["status"] not in OPEN or not self.store.notice(iid):
            return
        got = self.texts(inc)
        r = noticeread.read([(at, words) for at, words, _ in got], TZ)
        code = SAID_KINDS.get(r.what, "") if r else ""
        if not code and (r is None or r.what in ("", "Notice")):       # a kind an admin added, said by its name
            said_in = " ".join(noticeread.normal(words) for _, words, _ in got)
            mine = [k for k in self.cad.lists.notification_kinds if k["code"] not in BUILT_IN and not k.get("retired")
                    and re.search(rf"\b{re.escape(k['name'].upper())}\b", said_in)]
            if len(mine) == 1:
                code = mine[0]["code"]
                r = replace(r or noticeread.Read(), what=mine[0]["name"])
        if r is None:
            return
        src = got[r.by][2] if r.by >= 0 else ""
        fed = r.by >= 0 and src.endswith(" comment")       # the feed's own words
        if r.ended:
            self.cad.addrs.key_open()                      # its building and the others', to end one there
        now = self.cad.clock()
        others = self.up() if r.ended else {}
        up = self.up(iid).get(iid)                         # up now, by anything: a later "back online" closes it
        if r.alarm == "Road":
            if up is not None and up["code"] not in ("", "ROAD"):
                return                                     # "road open" ends a road closure alone
        elif r.alarm and up is not None and up["what"] not in ("Notice", "Coverage") and not _offline(up):
            return                                         # "alarm back online" ends no road closure or the like
        with self._lock:
            with self.store.tx() as db:
                row = db.execute("SELECT * FROM notice_reads WHERE incident_id = ?", (iid,)).fetchone()
                if row is not None and row["told"] is not None:
                    later = noticeread.read([(at, words) for at, words, _ in got if at > row["told"]], TZ)
                    if later is None or later.ended or not (later.open_ended or later.until):
                        return                             # said over elsewhere, and nothing since says out again
                # a person's Keep or Reopen wins over an end said before it
                by_hand = max((row["kept_at"] or 0, row["reopened"] or 0)) if row else 0
                if r.ended and r.said <= by_hand:
                    r = replace(r, ended=False, alarm="")
                what = r.what or (row["what"] if row else "")
                new = (what, int(r.tied), r.until, int(r.open_ended), int(r.ended), r.since, r.said)
                if row is not None and new == tuple(row[k] for k in
                                                    ("what", "tied", "until", "open_ended", "ended", "since", "said")):
                    return
                cur = db.execute("SELECT until_at FROM incidents WHERE id = ?", (iid,)).fetchone()[0]
                set_until = row["set_until"] if row else None
                ours = cur == set_until                    # else a person's Until, or one a person took off
                closing = row["closing"] if row else 0
                by_county, end_county = (row["by_county"], row["end_county"]) if row else (0, 0)
                if r.ended:
                    if up is not None and ours and not (row and row["ended"]):
                        closing, end_county = 1, int(fed)
                        self.store._event(db, iid, "system", f"Ended: from {src}", AUTO, at=now)
                else:
                    closing = 0
                    was = (row["until"], bool(row["open_ended"])) if row else (None, False)
                    # the county's own later time on one made by hand: the later end
                    longer = (inc["source"] == "manual" and fed and cur is not None and r.until is not None
                              and r.until > cur)
                    if (ours or longer) and (r.until, r.open_ended) != was and (r.until is not None or r.open_ended):
                        if cur != r.until:
                            db.execute("UPDATE incidents SET until_at = ? WHERE id = ?", (r.until, iid))
                        set_until, by_county = r.until, int(fed)
                        said = f"Until {day_time(r.until, now)}" if r.until is not None else "No end time given"
                        self.store._event(db, iid, "system", f"{said}: from {src}", AUTO, at=now)
                db.execute("INSERT OR REPLACE INTO notice_reads (incident_id, what, tied, until, open_ended, ended, since, "
                           "said, set_until, kept_by, kept_at, closing, reopened, by_county, end_county) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (iid, *new, set_until, row["kept_by"] if row else "", row["kept_at"] if row else None, closing,
                            row["reopened"] if row else None, by_county, end_county))
                db.execute("UPDATE notice_reads SET code = ? WHERE incident_id = ?", (code, iid))
                if r.ended and (row is None or not row["ended"] or row["said"] != r.said):       # a new end
                    own = up if up is not None and _offline(up) else {"code": code, "what": what}
                    self._end_others(db, inc, r, own if _offline(own) else None, src, now, others)

    def _end_others(self, db, inc: dict, r, own: dict | None, src: str, now: float, up: dict) -> None:
        """"Back online" in another notice for the same place ends what is offline or on test there, only when the words
        name the alarm, system or sprinkler, or that notice is itself an offline one of the kind (own)."""
        said = r.said
        if r.alarm == "Road":
            self._open_road(db, inc, said, src, now, up)
            return
        if not r.alarm and own is None:
            return
        # the sprinkler's words end no alarm notice, nor the alarm's a sprinkler one ("system": either)
        sprinkler = {"Sprinkler": True, "Alarm": False}.get(r.alarm) if r.alarm else _sprinkler(own)
        here = db.execute("SELECT bldg_key FROM incidents WHERE id = ?", (inc["id"],)).fetchone()[0]
        if not here:
            return
        for iid, n in up.items():
            if iid == inc["id"] or not n["tied"] or not _offline(n) or not n["bldg_key"] \
                    or n["until_at"] not in (None, n["set_until"]) or (n["since"] or 0) > said \
                    or sprinkler not in (None, _sprinkler(n)) or max(n["kept_at"] or 0, n["reopened"] or 0) >= said \
                    or not self.cad.own_buildings.same(here, n["bldg_key"]):
                continue
            self._ended_by(db, iid, inc, said, src, now)

    def _open_road(self, db, inc: dict, said: float, src: str, now: float, up: dict) -> None:
        """"Road reopened" in another notice for the street ends the road closures there (streetnotices.opens), by
        _end_others' rules: never one said or kept since, nor over a person's Until."""
        for iid, n in up.items():
            if iid == inc["id"] or n["code"] != "ROAD" or n["until_at"] not in (None, n["set_until"]) \
                    or (n["since"] or 0) > said or max(n["kept_at"] or 0, n["reopened"] or 0) >= said \
                    or not streetnotices.opens(inc, n):
                continue
            self._ended_by(db, iid, inc, said, src, now)

    def _ended_by(self, db, iid: int, inc: dict, said: float, src: str, now: float) -> None:
        db.execute("INSERT OR IGNORE INTO notice_reads (incident_id) VALUES (?)", (iid,))
        db.execute("UPDATE notice_reads SET ended = 1, closing = 1, told = ?, end_county = ? WHERE incident_id = ?",
                   (said, int(src.endswith(" comment")), iid))
        self.store._event(db, iid, "system", f"Ended: from {src} on {inc['number'] or '#' + str(inc['id'])}", AUTO, at=now)

    # -- what is up ----------------------------------------------------------------------------------------------------

    def up(self, iid: int | None = None) -> dict[int, dict]:
        """{id: what is known of it} of the notices up now (iid: that one alone): every notice with its Until ahead,
        whoever set it; with no Until, one whose kind stays up until closed (or that its words say is out, where they
        name no kind) and one a dispatcher made by hand. A later "back online" ends it, never over a person's Until."""
        now = self.cad.clock()
        rows = self.store.q(
            "SELECT i.id AS incident_id, i.type, i.subtype, i.emergency, i.until_at, i.bldg_key, i.source, i.created_at, "
            "r.what AS said_what, r.code, r.tied, r.until AS said_until, r.open_ended, r.ended, r.since, r.set_until, "
            "r.kept_at, r.reopened, k.kind, k.kind_by, i.address, i.address_raw, i.place_address, i.geo_label, i.cross_street, "
            "i.geo_alts, i.lat, i.lon "
            "FROM incidents i LEFT JOIN notice_reads r ON r.incident_id = i.id LEFT JOIN "
            "notif_incidents k ON k.incident_id = i.id WHERE i.status IN ('queued', 'pending', 'active') AND "
            "(i.until_at IS NULL OR i.until_at > ?)" + (" AND i.id = ?" if iid is not None else ""),
            (now, *(() if iid is None else (iid,))))
        rows = [r for r in rows if not r["ended"] or r["until_at"] not in (None, r["set_until"])]
        marks = [{"id": r["incident_id"], "type": r["type"], "subtype": r["subtype"], "emergency": r["emergency"]}
                 for r in rows]
        self.store._mark_notices(marks)                    # one that became a call, or whose type no longer is one
        are = {m["id"] for m in marks if m["notice"]}
        out = {}
        for r in rows:
            if r["incident_id"] not in are:
                continue
            code, what = self._named(r)
            L = self.cad.lists
            choice = L.notice_choice(f"kind:{code}") if code else L.event_choice(r["type"], r["subtype"] or "")
            shown = False
            if r["until_at"] is None:
                by_hand = choice["stays"] or not code.startswith("HYD")     # hydrants have their own hold
                if r["source"] == "manual":                # theirs to close
                    keep = by_hand
                else:                                      # (a time read and then taken off is not "none given")
                    keep = (choice["stays"] and r["said_until"] is None) or (not code and bool(r["open_ended"]))
                # a reopened one keeps its title and building line, never a hold against the county's next close
                shown = not keep and bool(r["reopened"]) and by_hand
                if not (keep or shown):
                    continue
            tied = choice["about"] == "building" and (bool(code) or r["tied"] != 0)
            out[r["incident_id"]] = dict(r, code=code, what=what, since=r["since"] or r["created_at"], tied=tied,
                                         street=choice["about"] == "street", shown_only=shown)
        return out

    def _named(self, r: dict) -> tuple[str, str]:
        """(the listed kind, the words to show). Never a guess, never the county's category: a person's sub-type, then
        what the comments say, then a rule's sub-type, then the type's or sub-type's own name, else "Notice"."""
        L = self.cad.lists
        listed = {k["code"]: k["name"] for k in L.notification_kinds}
        kind = r["kind"] if r["kind"] and r["kind"] != "OTHER" and r["kind"] in listed else ""
        if kind and r["kind_by"]:
            return kind, listed[kind]
        said = r["said_what"] or ""
        if said and said != "Notice":
            code = (r["code"] or "") if (r["code"] or "") in listed else ""
            own = code and (code not in BUILT_IN or said == BUILT_IN[code])     # else a narrower wording of it
            return code, listed[code] if own else said
        if kind:
            return kind, listed[kind]
        t, s = r["type"], r["subtype"] or ""
        if s and (s not in BARE or f"{t}/{s}" in L.notice_choices or f"*/{s}" in L.notice_choices):
            return "", L.name("event_subtypes", s)
        return "", "Notice" if t in BARE and t not in L.notice_choices else L.name("event_types", t)

    def why_held(self, iid: int, at: float | None = None) -> str:
        """Why the county's close leaves it open ("until 18:00", "(no end time given)"), '' when nothing does. The one
        rule for it (automode._hold_reason, Sources._feed_closed)."""
        r = self.up(iid).get(iid)
        if r is None or r["shown_only"]:
            return ""
        now = self.cad.clock() if at is None else at        # at: the timeline line's own time, said the same again
        return "(no end time given)" if r["until_at"] is None else f"until {day_time(r['until_at'], now)}"

    def _info(self, r: dict, now: float) -> dict:
        until, what = r["until_at"], r["what"]
        return {"what": what, "until_at": until, "open_ended": until is None,
                "title": f"{what}, no end time given" if until is None else f"{what} until {day_time(until, now)}"}

    def decorate(self, incs: list[dict]) -> None:
        """notice_info on each notice that is up (ask: "Still offline?" is due), place_notices on each other open event
        at its building or, for one about a street, on its street. Never raises (the state push, the app's lists)."""
        try:
            self._decorate(incs)
        except Exception as e:  # noqa: BLE001 - never the push
            self.cad.log(f"CAD: notices: {errkind(e)}")

    def _decorate(self, incs: list[dict]) -> None:
        up, over, now = self.up(), self.over(), self.cad.clock()
        for inc in incs:
            if inc["id"] in over:
                inc["notice_info"] = self._ended_info(over[inc["id"]], now)
        if not up:
            return
        going = self.cad.route_notices.shown
        self.cad.addrs.key_open()                          # a call just made: its building now
        up = self.up()
        opened = [i for i in incs if i.get("status") in OPEN]
        rows = {r["id"]: r for r in self.store.q(
            f"SELECT id, bldg_key, {', '.join(streetnotices.FIELDS)} FROM incidents WHERE id IN (SELECT value FROM "
            "json_each(?))", (json.dumps([i["id"] for i in opened]),))}
        ways = self._streets(up)
        for inc in opened:
            mine = up.get(inc["id"])
            if mine is not None:
                inc["notice_info"] = self._info(mine, now)
                asked, wait = (mine["kept_at"], ASK_AGAIN_S) if mine["kept_at"] else (mine["since"], ASK_AFTER_S)
                if mine["until_at"] is None and now - asked >= wait:
                    inc["notice_info"]["ask"] = _still(mine) + "?"
            row = rows.get(inc["id"])
            if row is None:
                continue
            here: set = {inc["id"]}                        # itself, and what is on its street or building already
            others = self._there({n: r for n, r in up.items() if n != inc["id"]}, row, now, ways, here)
            if others:
                inc["place_notices"] = others
            if ahead := self._ahead(up, going.get(inc["id"]) or {},
                                    here | {x["incident_id"] for x in others}, now):
                inc["route_notices"] = ahead

    def _ahead(self, up: dict[int, dict], on: dict, said: set, now: float) -> list[dict]:
        """route_notices: the notices on the way there (routenotices.py) not said already, each with its rigs."""
        best: dict = {}                                    # two that say the same of one spot: the later end
        for n, units in sorted(on.items()):
            r = up.get(n)
            if r is None or n in said or not r["street"]:
                continue
            info = {k: v for k, v in self._info(r, now).items() if k != "what"}
            if place := streetnotices.where(r):
                info = dict(info, title=f"{info['title']}, {place}", place=place)
            what = r["code"] or r["what"]
            key = (n if what == "Notice" else what, info.get("place", n))
            line = {"incident_id": n, **info, "units": list(units)}
            if (was := best.get(key)) is not None:
                line, other = (line, was) if _end(line) > _end(was) else (was, line)
                line["units"] = sorted({*line["units"], *other["units"]})
            best[key] = line
        return sorted(best.values(), key=lambda x: x["incident_id"])

    def _streets(self, up: dict[int, dict]) -> dict[int, tuple]:
        """{id: (town, streets)} of the notices up that are about a street."""
        return {n: streetnotices.of(r) for n, r in up.items() if r["street"]}

    def _there(self, up: dict[int, dict], row, now: float, ways: dict[int, tuple] | None = None,
               matched: set | None = None) -> list[dict]:
        """The notices of `up` a call at `row` is told of (place_notices): at its building, and on its street those
        about a street (why "street", with where on it)."""
        here = row.get("bldg_key")
        out = [{"incident_id": n, **{k: v for k, v in self._info(r, now).items() if k != "what"}}
               for n, r in self._lines(up, here)]
        ways = self._streets(up) if ways is None else ways
        if not ways:
            return out
        mine = streetnotices.of(row)
        said: dict = {}                                    # one line for two that say the same of the same spot
        for n, theirs in sorted(ways.items()):
            r = up.get(n)
            if r is None:
                continue
            same = bool(here and r["bldg_key"] and self.cad.own_buildings.same(here, r["bldg_key"]))
            if not (same or streetnotices.on(mine, theirs)):
                continue
            info = {k: v for k, v in self._info(r, now).items() if k != "what"}
            place = "" if same else streetnotices.where(r)
            if place:
                info = dict(info, title=f"{info['title']}, {place}", place=place)
            if matched is not None:
                matched.add(n)
            what = r["code"] or r["what"]
            key = (n if what == "Notice" else what, place)
            line = {"incident_id": n, **info, "why": "building" if same else "street"}
            if key not in said or _end(line) > _end(said[key]):
                said[key] = line
        return sorted(out + list(said.values()), key=lambda x: x["incident_id"])

    def at_place(self, row) -> list[dict]:
        """The notices up at row["bldg_key"] (an address looked up: the app's API), and on its street those about one,
        in the shape of a call's place_notices. A street needs no building key. Never raises."""
        try:
            self.cad.addrs.key_open()                      # as decorate: one just made has its building now
            return self._there(self.up(), row, self.cad.clock())
        except Exception as e:  # noqa: BLE001 - never the caller's answer
            self.cad.log(f"CAD: notices: {errkind(e)}")
            return []

    def in_force(self) -> list[dict]:
        """Every notice up now, for the app's map with no call (#1709): a line worded as a call is told it
        (place_notices: a street notice says where on its street), with since when and the notice's own place."""
        now = self.cad.clock()
        out = []
        for n, r in sorted(self.up().items()):
            info = self._info(r, now)
            place = streetnotices.where(r) if r["street"] else ""
            if place:
                info = dict(info, title=f"{info['title']}, {place}", place=place)
            out.append({"incident_id": n, **info, "from_at": r["since"], "code": r["code"] or "",
                        "address": r["address"] or "", "lat": r["lat"], "lon": r["lon"],
                        # a point is the notice's place only when it is confirmed and the words name a spot
                        "spot": not (streetnotices.doubted(r["geo_alts"]) or streetnotices.whole_street(r))})
        return out

    def at_address(self, where: str) -> list[dict]:
        """The notices up at an address typed in Search (its building's, and its street's)."""
        key = self.cad.premise._key_text(where).bldg_key
        return [{"incident_id": x["incident_id"], "title": x["title"]}
                for x in self.at_place({"bldg_key": key, "address": where})]

    def _lines(self, up: dict[int, dict], here) -> list[tuple[int, dict]]:
        """The notices up at the building `here`, one line for two that say the same thing: the later end given."""
        best: dict = {}
        for n, r in sorted(up.items()):
            if not (here and r["tied"] and r["bldg_key"] and self.cad.own_buildings.same(here, r["bldg_key"])):
                continue
            what = r["what"]
            same = (n if what == "Notice" else "sprinkler" if r["code"] == "SPRINKLER" or what.startswith("Sprinkler")
                    else "alarm" if _offline(r) else r["code"] or what)
            if same not in best or _end(r) > _end(best[same][1]):
                best[same] = (n, r)
        return sorted(best.values())

    def hold(self, iid: int) -> None:
        """Remembered: the feed closed it and it stayed up (sweep lets it go once nothing keeps it)."""
        if self.held(iid):
            return
        with self.store.tx() as db:
            db.execute("INSERT OR IGNORE INTO notice_held (incident_id, after_event) SELECT ?, COALESCE(MAX(id), 0) "
                       "FROM events", (iid,))

    def held(self, iid: int) -> bool:
        """The county closed it, or said it would, and it stayed up (hold)."""
        return self.store.one("SELECT 1 AS x FROM notice_held WHERE incident_id = ?", (iid,)) is not None

    def county_time(self, iid: int) -> bool:
        """A call begun under PCFD dispatching whose Until is the county's words: no clock closes it (a person does)."""
        r = self.store.one("SELECT 1 AS x FROM notice_reads r JOIN incidents i ON i.id = r.incident_id WHERE "
                           "r.incident_id = ? AND r.by_county AND r.set_until IS NOT NULL AND i.until_at = r.set_until", (iid,))
        return r is not None and self.cad.auto.county_never(iid)

    def waits(self, iid: int) -> bool:
        """This queued one was here while PCFD dispatched, or began under it (noted now): no time, feed or sweep
        dismisses it."""
        if self.store.one("SELECT 1 AS x FROM notice_waits WHERE incident_id = ?", (iid,)):
            return True
        if not self.store.notice(iid) or self.cad.auto.mode() == "60control" and not self.cad.auto.county_never(iid):
            return False
        with self.store.tx() as db:
            db.execute("INSERT OR IGNORE INTO notice_waits (incident_id) VALUES (?)", (iid,))
        return True

    def over(self) -> dict[int, dict]:
        """{id: what is known of it} of the queued ones that wait though their time has passed."""
        rows = self.store.q(
            "SELECT i.id AS incident_id, i.type, i.subtype, i.until_at, r.what AS said_what, r.code, k.kind, k.kind_by "
            "FROM notice_waits w JOIN "
            "incidents i ON i.id = w.incident_id LEFT JOIN notice_reads r ON r.incident_id = i.id LEFT JOIN "
            "notif_incidents k ON k.incident_id = i.id WHERE i.status = 'queued' AND i.until_at <= ?", (self.cad.clock(),))
        return {r["incident_id"]: dict(r, what=self._named(r)[1]) for r in rows if self.store.notice(r["incident_id"])}

    def _ended_info(self, r: dict, now: float) -> dict:
        return {"what": r["what"], "until_at": r["until_at"], "open_ended": False,
                "title": f"{r['what']}, ended {day_time(r['until_at'], now)}"}

    def holds_queued(self, iid: int) -> str:
        """Why a queued notice the feed closed is not dismissed: it is out (why_held), or its Until, a person's too, is
        ahead. '' when neither."""
        why = self.why_held(iid)
        if why or not self.store.notice(iid):
            return why
        until, now = self.store.incident(iid)["until_at"], self.cad.clock()
        return f"until {day_time(until, now)}" if until and until > now else ""

    def stays(self, iid: int, label: str) -> None:
        """The feed closed a queued notice that is still out: in 60 Control mode taken in (Notices), in PCFD mode left in
        the queue for the dispatcher. Never dismissed."""
        if self.cad.auto.mode() != "60control":
            return
        why, op = self.holds_queued(iid), f"{label} · auto"
        self.hold(iid)
        self.store.accept(iid, op)
        with self.store.tx() as db:
            self.store._event(db, iid, "auto", f"{label} closed it: kept open {why}", op, at=self.cad.clock())

    # -- closing -------------------------------------------------------------------------------------------------------

    def _closed_in_feed(self, iid: int) -> bool:
        if not self.store.one("SELECT 1 AS x FROM sqlite_master WHERE name = 'source_reports'"):
            return False
        got = [json.loads(r["data"] or "{}") for r in self.store.q(
            "SELECT data FROM source_reports WHERE incident_id = ? AND merged_into = ''", (iid,))]
        return bool(got) and all(d.get("closed") or (d.get("times") or {}).get("in_service") is not None for d in got)

    def sweep(self) -> None:
        """The leader only; reads decide, so a quiet look writes nothing."""
        if not self.store.may_write():
            return
        now = self.cad.clock()
        self._turn(now)
        try:                                               # (never in the way of the closing below)
            if self.cad.route_notices.ways() or self.cad.route_notices.shown:
                self.cad.look_routes()
            self._route_failed = False
        except FencedWrite:
            raise
        except Exception as e:  # noqa: BLE001
            if not self._route_failed:                     # once, until it works again
                self.cad.log(f"CAD: route notices: {errkind(e)}")
            self._route_failed = True
        for r in self.store.q("SELECT i.id, i.status, i.source, i.until_at, r.ended, r.closing, r.set_until, r.end_county, "
                              "r.what FROM incidents i LEFT JOIN notice_reads r ON r.incident_id = i.id WHERE i.status IN ('queued', 'pending', 'active') "
                              "AND (r.incident_id IS NOT NULL OR i.until_at IS NOT NULL)"):
            iid = r["id"]
            passed = r["until_at"] is not None and r["until_at"] <= now
            if r["status"] == "queued":
                if not self.waits(iid) and (r["ended"] or passed) and self._closed_in_feed(iid) and self.store.notice(iid):
                    self.store.dismiss(iid, AUTO, "back online" if r["ended"] else "until passed")
                continue
            closing = r["closing"]
            if closing and r["until_at"] not in (None, r["set_until"]):      # a person's Until since: it wins
                closing = 0
                with self.store.tx() as db:
                    db.execute("UPDATE notice_reads SET closing = 0, ended = 0, told = NULL, reopened = ? "
                               "WHERE incident_id = ?", (now, iid))
            # the county's words close no call begun under PCFD dispatching (automode.county_never): a person does
            if (closing and r["end_county"] and r["source"] != "manual" and self.cad.auto.county_never(iid)
                    or passed and self.county_time(iid)):
                continue
            # (its time closes it in Store.expire_until: one once worked only when the county closed it, held())
            if closing or (r["until_at"] is None and self._let_go(iid)):
                self._close(iid)

    def _turn(self, now: float) -> None:
        """A notice's time comes, or at midnight "until Mon 08:00" becomes "until 08:00", with nothing written: when what
        is up or what it is called changed, the change counter is moved, so the console's state is built again and the
        phones hear of it (the change log follows store.state_rev)."""
        up = sorted([(n, self._info(r, now)["title"]) for n, r in self.up().items()]
                    + [(n, self._ended_info(r, now)["title"]) for n, r in self.over().items()])
        was, self._said_up = self._said_up, up
        if was is not None and was != up:
            with self.store.lock:
                self.store.rev += 1

    def _let_go(self, iid: int) -> bool:
        """60 Control: the feed closed it, it was kept up (hold), and nothing keeps it now (a person took its Until off):
        the feed may never report it again. Not one a person reopened since."""
        held = self.store.one("SELECT after_event AS x FROM notice_held WHERE incident_id = ?", (iid,))
        return (held is not None and self.cad.auto.mode() == "60control" and not self.why_held(iid)
                and not self.cad.auto.county_never(iid)
                and self._closed_in_feed(iid)
                and not self.store.one("SELECT 1 AS x FROM events WHERE incident_id = ? AND kind = 'reopened' AND id > ?",
                                       (iid, held["x"])))

    def _close(self, iid: int) -> None:
        if not self.store.notice(iid) or self.cad.notif.held(iid):
            return
        with self.store.lock:
            if self.store._on_it(self.store.db, iid):
                return                                     # a unit on it: a person's to close
        codes = self.store.lists.disposition_codes
        self.store.close(iid, "COMPLETE" if "COMPLETE" in codes else codes[0], AUTO)
        if self.store.one("SELECT 1 AS x FROM notice_reads WHERE incident_id = ? AND closing", (iid,)):
            with self.store.tx() as db:                    # done: one a person reopens stays open
                db.execute("UPDATE notice_reads SET closing = 0 WHERE incident_id = ?", (iid,))

    def reopened(self, iid: int) -> None:
        """A person put it back on the boards: still on. Nothing read before now ends it (title, building line)."""
        if not self.store.notice(iid):
            return
        with self.store.tx() as db:
            db.execute("INSERT OR IGNORE INTO notice_reads (incident_id) VALUES (?)", (iid,))
            db.execute("UPDATE notice_reads SET ended = 0, closing = 0, told = NULL, reopened = ?, set_until = CASE WHEN "
                       "(SELECT until_at FROM incidents WHERE id = incident_id) IS NULL THEN NULL ELSE set_until END "
                       "WHERE incident_id = ?", (self.cad.clock(), iid))   # (a passed Until, taken off by the reopen: not a person's)

    def answer(self, iid: int, body: dict) -> dict:
        """POST /api/cad/incident/<id>/still-offline {action: keep | close}: "Still offline?" answered."""
        act = str(body.get("action") or "")
        if act not in ("keep", "close"):
            raise CadError("action: keep or close")
        op = str(body.get("operator") or "")[:320]
        r = self.up(iid).get(iid)
        if r is None or r["until_at"] is not None:
            raise CadError("not an open notice with no end time")
        if act == "keep":
            with self.store.tx() as db:
                db.execute("INSERT OR IGNORE INTO notice_reads (incident_id) VALUES (?)", (iid,))
                db.execute("UPDATE notice_reads SET kept_by = ?, kept_at = ? WHERE incident_id = ?",
                           (op or "?", self.cad.clock(), iid))
                self.store._event(db, iid, "edit", f"{_still(r)}: kept", op, at=self.cad.clock())
        elif self.store.incident(iid)["status"] == "queued":
            self.cad.dismiss(iid, {"operator": op, "reason": "no longer offline"})
        else:
            codes = self.store.lists.disposition_codes
            self.cad.close(iid, {"disposition": "COMPLETE" if "COMPLETE" in codes else codes[0], "operator": op,
                                 "confirm": body.get("confirm")})
        return {"ok": True}
