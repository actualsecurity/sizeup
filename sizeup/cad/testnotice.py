"""A page that is only a test (#1682, the rule: sizeup/cad/testpage.py): a quiet notice, never a card.

    take(page, depts, d, locate)  a page of ours about to become a call: True when it is only a test. It is noted and goes
                               no further: no card, no alert, no push, nothing to join.
    reread(...)                the page read again (App._page_reread, the second engine, a person's correction): any
                               reading that is no test makes it a card; a card made from words that now say only a test
                               becomes the notice, unless touched.
    shown()                    the notices up now. One department's tests within NOTICE_S are one notice.
    quiet(tid)                 a test is never a "possible incoming" either.

The rows are kept (a restart, the standby taking over), so a page is taken for a test once however often it comes back."""
from __future__ import annotations

from sizeup import stt_quality
from sizeup.cad import testpage
from sizeup.dispatch import parse
from sizeup.fence import FencedWrite
from sizeup.logerr import kind as errkind
from sizeup.radio.tones import base_name

NOTICE_S = 30 * 60.0
LATE_S = 4 * 3600.0              # better words later than this make no card: the page is history (Radio has it)
KEEP_S = 7 * 86400.0
_BY = "Paging"


def _reading(words) -> bool:
    """Words that say something: not empty, not a loop or noise (stt_quality)."""
    return bool(str(words or "").strip()) and not stt_quality.assess(str(words))

SCHEMA = ("CREATE TABLE IF NOT EXISTS test_pages ("
          "page TEXT PRIMARY KEY, at REAL NOT NULL, notice TEXT NOT NULL,"    # notice: its first page
          " notice_at REAL NOT NULL, dept TEXT NOT NULL DEFAULT '', words TEXT NOT NULL DEFAULT '')")


class TestNotices:
    __test__ = False                                   # (not a test class for pytest)

    def __init__(self, cad):
        self.cad, self.store = cad, cad.store
        self._over = None                              # the notices up at the last look
        self.again = None                              # (page id, words): App, the page into the CAD from these words
        with self.store.lock:
            self.store.db.execute(SCHEMA)

    def on(self) -> bool:
        return getattr(self.cad, "test_pages_quiet", True)

    def has(self, page_id: str) -> bool:
        return self.store.one("SELECT 1 AS x FROM test_pages WHERE page = ?", (page_id,)) is not None

    # -- the rule, over a page's readings --------------------------------------------------------------------------------

    def _reads_test(self, words: str, who, d=None, place: str = "") -> bool:
        d = d or parse(words)
        return testpage.is_test(words, type_=d.incident_type, address=d.location, place=place, cross=d.cross_street,
                                units=[*d.units, *d.by_kind], who=who)

    def _others(self, page, d=None) -> list[str]:
        """Every other reading of the page there is: the other engine's, a correction (d.text). Empty and garbled words
        are no reading. Two engines' pair that a later re-read replaced (the page's words are neither) is history: better
        words may take a card back."""
        st = getattr(page, "second", None) or {}
        pair = [(st.get(k) or {}).get("text") for k in ("first", "second")]
        if st.get("first") and page.raw not in pair:
            pair = []
        got = [getattr(page, "alt_text", ""), *pair, d.text if d is not None else ""]
        return [w for w in dict.fromkeys(str(x or "").strip() for x in got) if _reading(w) and w != page.raw]

    def _page_is_test(self, page, depts, d=None) -> bool:
        """No reading of it is anything but a test. d: a parse already made (of page.raw, or of a correction)."""
        return all(self._reads_test(w, depts) for w in self._others(page, d))

    def take(self, page, depts, d, locate=lambda: None) -> bool:
        """locate(): the map's reading of the page (asked only when its words are a test's). False for a page noted
        before: it is a call now, and its notice goes."""
        try:
            noted = self.has(page.id)
            test = self.on() and _reading(page.raw) and self._reads_test(page.raw, depts) \
                and self._page_is_test(page, depts, d)
            if test and not noted:
                geo = locate()
                if geo and geo.get("confirmed", True) is not False and geo.get("label"):
                    test = self._reads_test(page.raw, depts, place=str(geo["label"]))
            if not test:
                if noted:
                    self.forget(page.id)
                return False
            self.note(page.id, page.start, depts, page.raw)
            return True
        except FencedWrite:
            raise
        except Exception as e:  # noqa: BLE001 - in doubt it is a real page
            self.cad.log(f"CAD: test page: {errkind(e)}")
            return False

    def said(self, tid: str, words: str) -> None:
        """A person's correction of a noted page's words (sttfix.py): no test, so a card."""
        try:
            if self.again is not None and self.has(tid):
                self.again(tid, words)
        except FencedWrite:
            raise
        except Exception as e:  # noqa: BLE001 - the correction is saved whatever this does
            self.cad.log(f"CAD: test page corrected: {errkind(e)}")

    def note(self, page_id: str, at: float, depts, words: str) -> None:
        names = {(base_name(x).removesuffix(" FD") + " Fire").replace(" Fire Fire", " Fire") for x in depts}
        dept = ", ".join(sorted(names))
        had = self.store.one("SELECT dept FROM test_pages WHERE page = ?", (page_id,))
        dept = had["dept"] if had else dept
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
        return bool(words) and self._reads_test(words, ())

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
        """monitor: the IncidentStore. make(words): the page into the incidents and the CAD, as a new page goes (take()
        asks again there), from those words ("": d's). True: this reading is dealt with here."""
        try:
            depts = list(page.message_departments)
            raw = str(page.raw or "")
            test = self._page_is_test(page, depts, d) and (not _reading(raw) or self._reads_test(raw, depts))
            if self.has(page.id):
                if test:
                    if _reading(raw):
                        self._words(page.id, raw)
                elif self.cad.clock() - page.start <= LATE_S:
                    other = next((w for w in self._others(page, d) if not self._reads_test(w, depts)), "")
                    make(other if _reading(raw) and self._reads_test(raw, depts) else "")
                else:
                    self.forget(page.id)
                return True
            return bool(d is not None and test and _reading(raw) and self.on()) and self._take_back(monitor, page)
        except FencedWrite:
            raise
        except Exception as e:  # noqa: BLE001 - the page stands as it was
            self.cad.log(f"CAD: test page read again: {errkind(e)}")
            return False

    def _words(self, page_id: str, words: str) -> None:
        with self.store.tx() as db:
            db.execute("UPDATE test_pages SET words = ? WHERE page = ?", (str(words or "")[:500], page_id))
        self.cad.push_now()

    def _take_back(self, monitor, page) -> bool:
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
