"""A page that is only a test (#1682, the rule: sizeup/cad/testpage.py): a quiet notice, never a card.

    take(page, depts, d, geo)  a page of ours about to become a call: True when it is only a test. It is noted and goes
                               no further: no card, no alert, no push, nothing to join.
    reread(...)                the page read again (App._page_reread): better words that name something make it a card;
                               a card made from words that now say only a test becomes the notice, unless touched.
    shown()                    the notices up now. One department's tests within NOTICE_S are one notice.
    quiet(tid)                 a test is never a "possible incoming" either.

The rows are kept (a restart, the standby taking over), so a page is taken for a test once however often it comes back."""
from __future__ import annotations

from sizeup.cad import testpage
from sizeup.dispatch import parse
from sizeup.fence import FencedWrite
from sizeup.logerr import kind as errkind
from sizeup.radio.tones import base_name

NOTICE_S = 30 * 60.0
LATE_S = 4 * 3600.0              # better words later than this make no card: the page is history (Radio has it)
KEEP_S = 7 * 86400.0
_BY = "Paging"

SCHEMA = ("CREATE TABLE IF NOT EXISTS test_pages ("
          "page TEXT PRIMARY KEY, at REAL NOT NULL, notice TEXT NOT NULL,"    # notice: its first page
          " notice_at REAL NOT NULL, dept TEXT NOT NULL DEFAULT '', words TEXT NOT NULL DEFAULT '')")


class TestNotices:
    __test__ = False                                   # (not a test class for pytest)

    def __init__(self, cad):
        self.cad, self.store = cad, cad.store
        self._over = None                              # the notices up at the last look
        with self.store.lock:
            self.store.db.execute(SCHEMA)

    def on(self) -> bool:
        return getattr(self.cad, "test_pages_quiet", True)

    def has(self, page_id: str) -> bool:
        return self.store.one("SELECT 1 AS x FROM test_pages WHERE page = ?", (page_id,)) is not None

    # -- the rule, over a page's readings --------------------------------------------------------------------------------

    def is_test(self, words: str, d, place: str = "", other: str = "") -> bool:
        """words / d: the page's reading and its parse. place: the map's sure reading. other: a second engine's words,
        which count against when they name a type, an address or a rig."""
        if d is None or not testpage.is_test(words, type_=d.incident_type, address=d.location, place=place,
                                             cross=d.cross_street, units=[*d.units, *d.by_kind]):
            return False
        if other:
            o = parse(other)
            if testpage.names_something(type_=o.incident_type, address=o.location, cross=o.cross_street,
                                        units=[*o.units, *o.by_kind]):
                return False
        return True

    def _better(self, page, d) -> bool:
        """Does either engine's reading of a noted page name something now?"""
        for words, read in ((page.raw, d), (str(getattr(page, "alt_text", "") or ""), None)):
            if not words:
                continue
            read = read or parse(words)
            if testpage.better(words, type_=read.incident_type, address=read.location, cross=read.cross_street,
                               units=[*read.units, *read.by_kind]):
                return True
        return False

    def take(self, page, depts, d, locate=lambda: None) -> bool:
        """locate(): the map's reading of the page (asked only when its words are a test's)."""
        try:
            if not self.on():
                return False
            alt = str(getattr(page, "alt_text", "") or "")
            if self.has(page.id):                          # noted: it stays one until a reading names something
                return not self._better(page, d)
            if not self.is_test(page.raw, d, other=alt):
                return False
            geo = locate()
            if geo and geo.get("confirmed", True) is not False and geo.get("label") \
                    and not self.is_test(page.raw, d, str(geo["label"]), alt):
                return False
            self.note(page.id, page.start, depts, page.raw)
            return True
        except FencedWrite:
            raise
        except Exception as e:  # noqa: BLE001 - in doubt it is a real page
            self.cad.log(f"CAD: test page: {errkind(e)}")
            return False

    def note(self, page_id: str, at: float, depts, words: str) -> None:
        dept = base_name(depts[0]).removesuffix(" FD") + " Fire" if depts else ""
        dept = dept.replace(" Fire Fire", " Fire")
        first = self.store.one("SELECT notice, notice_at FROM test_pages WHERE dept = ? AND ? - notice_at BETWEEN ? AND ? "
                               "ORDER BY notice_at DESC LIMIT 1", (dept, at, -NOTICE_S, NOTICE_S))
        notice, since = (first["notice"], first["notice_at"]) if first else (page_id, at)
        with self.store.tx() as db:
            db.execute("DELETE FROM test_pages WHERE at < ?", (at - KEEP_S,))
            db.execute("INSERT INTO test_pages (page, at, notice, notice_at, dept, words) VALUES (?, ?, ?, ?, ?, ?) "
                       "ON CONFLICT(page) DO UPDATE SET words = excluded.words",
                       (page_id, at, notice, since, dept, str(words or "")[:500]))
        self.cad.log(f"CAD: page {page_id}: a test: notice, no card")     # (never its words)
        self.cad.push_now()

    def forget(self, page_id: str) -> None:
        with self.store.tx() as db:
            db.execute("DELETE FROM test_pages WHERE page = ?", (page_id,))
        self.cad.push_now()

    def quiet(self, tid: str) -> bool:
        """A transcript that is only a test (a page's row or 60 Control saying it): no "possible incoming" for it."""
        if not self.on():
            return False
        t = self.store.one("SELECT text FROM radio_traffic WHERE id = ?", (tid,))
        words = str(t["text"] or "") if t else ""
        return bool(words) and self.is_test(words, parse(words))

    # -- what the screens show -------------------------------------------------------------------------------------------

    def shown(self, now: float | None = None) -> list[dict]:
        now = self.cad.clock() if now is None else now
        out: dict[str, dict] = {}
        for r in self.store.q("SELECT * FROM test_pages WHERE notice_at > ? AND notice_at <= ? ORDER BY at",
                              (now - NOTICE_S, now + 60)):
            out[r["notice"]] = {"id": r["notice"], "at": r["notice_at"], "until": r["notice_at"] + NOTICE_S,
                                "dept": r["dept"], "page": r["page"], "text": r["words"]}
        return sorted(out.values(), key=lambda x: -x["at"])

    def sweep(self, now: float | None = None) -> None:
        """A notice whose time passed goes off the screens at once (Cad.expire_until, every few seconds)."""
        up = {x["id"] for x in self.shown(now)}
        if self._over is not None and self._over - up:
            self.cad.push_now()
        self._over = up

    # -- read again ------------------------------------------------------------------------------------------------------

    def reread(self, monitor, page, d, make) -> bool:
        """monitor: the IncidentStore. make(): the page into the incidents and the CAD, as a new page goes. True: this
        reading is dealt with here."""
        if d is None:
            return False
        try:
            alt = str(getattr(page, "alt_text", "") or "")
            test = self.is_test(page.raw, d, other=alt)
            if self.has(page.id):
                if test or not self._better(page, d):
                    if test:
                        self._words(page.id, page.raw)
                    return True
                self.forget(page.id)
                if self.cad.clock() - page.start <= LATE_S:
                    make()
                return True
            return test and self.on() and self._take_back(monitor, page, d)
        except FencedWrite:
            raise
        except Exception as e:  # noqa: BLE001 - the page stands as it was
            self.cad.log(f"CAD: test page read again: {errkind(e)}")
            return False

    def _words(self, page_id: str, words: str) -> None:
        with self.store.tx() as db:
            db.execute("UPDATE test_pages SET words = ? WHERE page = ?", (str(words or "")[:500], page_id))
        self.cad.push_now()

    def _take_back(self, monitor, page, d) -> bool:
        """The card this page made, off the queue and a notice instead: only its own page on it, still queued, nothing
        done on it by anyone (a person's touch wins) and no feed's."""
        with monitor._lock:
            inc = next((i for i in monitor.incidents if page.id in i.pages), None)
        if inc is None or list(inc.pages) != [page.id]:
            return False
        sources, ref = self.cad.sources, f"monitor:{inc.id}"
        with sources._lock:
            card = self.store.by_source_ref(ref)
            if card is None or card["status"] != "queued" or sources._has_feed(card["id"]) \
                    or sources._touched_page(card["id"], ref):
                return False
            depts = list(page.message_departments)
            self.cad.dismiss(card["id"], {"operator": _BY, "reason": "test page"})   # as a person's: screens, phones
        monitor.close(inc.id)                          # nothing joins it from here
        self.note(page.id, page.start, depts, page.raw)
        return True
